# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Video generation policy, isolated storage settings, and the /v2/generate/video routes."""

from __future__ import annotations

import base64
import json
import uuid
from typing import Any
from unittest.mock import Mock

import pytest

from horde import r2
from horde.classes.base.settings import HordeSettings
from horde.classes.base.user import UserRoleTypes
from horde.flask import db
from horde.utils import hash_api_key
from horde.video import (
    DEFAULT_VIDEO_MODELS,
    MAX_VIDEO_NEGATIVE_PROMPT_CHARS,
    calculate_video_job_ttl,
    calculate_video_kudos,
    decode_video_generation_bytes,
    is_allowed_video_model,
    load_video_model_allowlist,
    looks_like_animated_webp,
    normalize_video_negative_prompt,
    normalize_video_params,
    output_extension,
    validate_video_params,
    video_job_ttl_floor_seconds,
)

pytestmark = pytest.mark.unit

ANIMATED_WEBP_BYTES = b"RIFF" + (32).to_bytes(4, "little") + b"WEBP" + b"ANIM" + b"\x00" * 20
"""A WebP container that carries an ANIM chunk. The horde stores these bytes without decoding frames."""


def _headers(api_key: str) -> dict[str, str]:
    return {"apikey": api_key, "Client-Agent": "video-unit-tests:1.0:test@example.com"}


def _ensure_settings() -> None:
    if db.session.query(HordeSettings).first() is None:
        db.session.add(HordeSettings())
        db.session.commit()


def _user_with_key(make_user: Any, make_user_role: Any) -> tuple[Any, str]:
    raw_key = uuid.uuid4().hex
    user = make_user(api_key=hash_api_key(raw_key), kudos=100000)
    make_user_role(user, UserRoleTypes.TRUSTED)
    db.session.commit()
    return user, raw_key


class TestVideoAllowlist:
    def test_default_allowlist_is_wan_21(self) -> None:
        assert load_video_model_allowlist({}) == DEFAULT_VIDEO_MODELS
        assert is_allowed_video_model("Wan 2.1 14B Alpha", DEFAULT_VIDEO_MODELS)
        assert not is_allowed_video_model("stable_diffusion", DEFAULT_VIDEO_MODELS)

    def test_env_json_overrides_default(self) -> None:
        allowlist = load_video_model_allowlist({"HORDE_VIDEO_MODELS": json.dumps(["Custom Wan"])})
        assert allowlist == ("Custom Wan",)

    def test_file_allowlist_is_used_when_env_is_unset(self, tmp_path) -> None:
        path = tmp_path / "video_models.json"
        path.write_text(json.dumps(["File Wan"]), encoding="utf-8")
        allowlist = load_video_model_allowlist({"HORDE_VIDEO_MODELS_FILE": str(path)})
        assert allowlist == ("File Wan",)


class TestVideoParamsAndTtl:
    def test_defaults_and_length_alias(self) -> None:
        params = normalize_video_params({"length": 17, "seed": 42})
        assert params["width"] == 832
        assert params["height"] == 480
        assert params["frames"] == 17
        assert params["length"] == 17
        assert params["fps"] == 16
        assert params["steps"] == 20
        assert params["cfg_scale"] == 6.0
        assert params["sampler_name"] == "uni_pc"
        assert params["shift"] == 5.0
        assert params["output_format"] == "animated_webp"
        assert params["seed"] == 42
        assert "negative_prompt" not in params
        validate_video_params(params)

    def test_keeps_stripped_negative_prompt(self) -> None:
        params = normalize_video_params({"negative_prompt": "  blurry, watermark  "})
        assert params["negative_prompt"] == "blurry, watermark"
        assert isinstance(params["negative_prompt"], str)

    def test_omits_empty_negative_prompt(self) -> None:
        assert "negative_prompt" not in normalize_video_params({"negative_prompt": ""})
        assert "negative_prompt" not in normalize_video_params({"negative_prompt": "   "})
        assert normalize_video_negative_prompt(None) is None

    def test_caps_negative_prompt_length(self) -> None:
        oversized = "n" * (MAX_VIDEO_NEGATIVE_PROMPT_CHARS + 25)
        params = normalize_video_params({"negative_prompt": oversized})
        assert params["negative_prompt"] == "n" * MAX_VIDEO_NEGATIVE_PROMPT_CHARS

    def test_rejects_unsupported_format(self) -> None:
        with pytest.raises(ValueError, match="output_format"):
            normalize_video_params({"output_format": "gif"})

    def test_ttl_has_higher_floor_than_still_images(self) -> None:
        params = normalize_video_params({})
        ttl = calculate_video_job_ttl(params)
        assert ttl >= video_job_ttl_floor_seconds()
        assert ttl >= 600
        longer = calculate_video_job_ttl(normalize_video_params({"frames": 81, "steps": 40}))
        assert longer >= ttl

    def test_kudos_respects_floor(self) -> None:
        assert calculate_video_kudos(normalize_video_params({})) >= 10

    def test_output_extension_for_animated_webp(self) -> None:
        assert output_extension("animated_webp") == "webp"
        assert output_extension("mp4") == "mp4"


class TestRawAnimatedWebp:
    def test_detects_anim_chunk_without_decoding(self) -> None:
        assert looks_like_animated_webp(ANIMATED_WEBP_BYTES)
        assert not looks_like_animated_webp(b"RIFF" + b"\x00" * 4 + b"WEBPVP8 ")

    def test_base64_decode_preserves_bytes(self) -> None:
        encoded = base64.b64encode(ANIMATED_WEBP_BYTES).decode("ascii")
        assert decode_video_generation_bytes(encoded) == ANIMATED_WEBP_BYTES


class TestIsolatedStorageSettings:
    def test_isolated_mode_requires_explicit_endpoint(self) -> None:
        with pytest.raises(RuntimeError, match="never falls back"):
            r2.resolve_object_storage_settings({"HORDE_ISOLATED": "1"})

    def test_isolated_mode_refuses_haidra_account(self) -> None:
        with pytest.raises(RuntimeError, match="Haidra"):
            r2.resolve_object_storage_settings(
                {
                    "HORDE_ISOLATED": "1",
                    "S3_ENDPOINT_URL": r2.HAIDRA_R2_ACCOUNT,
                    "S3_BUCKET": "private-bucket",
                    "AWS_ACCESS_KEY_ID": "id",
                    "AWS_SECRET_ACCESS_KEY": "secret",
                },
            )

    def test_minio_settings_are_accepted(self) -> None:
        settings = r2.resolve_object_storage_settings(
            {
                "HORDE_ISOLATED": "1",
                "S3_ENDPOINT_URL": "http://minio:9000",
                "S3_BUCKET": "horde-video",
                "AWS_ACCESS_KEY_ID": "minio",
                "AWS_SECRET_ACCESS_KEY": "minio-secret",
                "AWS_DEFAULT_REGION": "us-east-1",
                "R2_PUBLIC_BASE_URL": "https://cdn.example.com",
            },
        )
        assert settings["endpoint"] == "http://minio:9000"
        assert settings["bucket"] == "horde-video"
        assert settings["addressing_style"] == "path"
        assert settings["public_base_url"] == "https://cdn.example.com"
        assert settings["public_endpoint"] is None

    def test_isolated_mode_accepts_minio_root_credentials(self) -> None:
        settings = r2.resolve_object_storage_settings(
            {
                "HORDE_ISOLATED": "1",
                "S3_ENDPOINT_URL": "http://minio:9000",
                "S3_BUCKET": "horde-video",
                "AWS_ACCESS_KEY_ID": "",
                "AWS_SECRET_ACCESS_KEY": "",
                "MINIO_ROOT_USER": "horde",
                "MINIO_ROOT_PASSWORD": "minio-secret",
                "S3_PUBLIC_ENDPOINT_URL": "https://s3.horde.example.com",
            },
        )
        assert settings["access_key"] == "horde"
        assert settings["secret_key"] == "minio-secret"
        assert settings["public_endpoint"] == "https://s3.horde.example.com"

    def test_r2_keys_win_over_minio_root_credentials(self) -> None:
        settings = r2.resolve_object_storage_settings(
            {
                "HORDE_ISOLATED": "1",
                "S3_ENDPOINT_URL": "https://example.r2.cloudflarestorage.com",
                "S3_BUCKET": "horde-video",
                "AWS_ACCESS_KEY_ID": "r2-id",
                "AWS_SECRET_ACCESS_KEY": "r2-secret",
                "MINIO_ROOT_USER": "horde",
                "MINIO_ROOT_PASSWORD": "minio-secret",
            },
        )
        assert settings["access_key"] == "r2-id"
        assert settings["secret_key"] == "r2-secret"
        assert settings["endpoint"] == "https://example.r2.cloudflarestorage.com"

    def test_empty_interpolated_minio_placeholders_are_rejected(self) -> None:
        with pytest.raises(RuntimeError, match="AWS_ACCESS_KEY_ID or MINIO_ROOT_USER"):
            r2.resolve_object_storage_settings(
                {
                    "HORDE_ISOLATED": "1",
                    "S3_ENDPOINT_URL": "http://minio:9000",
                    "S3_BUCKET": "horde-video",
                    "AWS_ACCESS_KEY_ID": "",
                    "AWS_SECRET_ACCESS_KEY": "",
                    "MINIO_ROOT_USER": "",
                    "MINIO_ROOT_PASSWORD": "",
                },
            )

    def test_video_upload_url_uses_procgen_extension(self, monkeypatch: pytest.MonkeyPatch) -> None:
        recorded: dict[str, Any] = {}

        def fake_presign(client, client_method, method_parameters, expires_in=1800):
            recorded.update(method_parameters)
            recorded["expires_in"] = expires_in
            return "https://storage.example/upload"

        monkeypatch.setattr(r2, "generate_presigned_url", fake_presign)
        url = r2.generate_video_upload_url("abc123", extension="webp")
        assert url == "https://storage.example/upload"
        assert recorded["Key"] == "abc123.webp"
        assert recorded["ContentType"] == "image/webp"


class TestVideoRoutes:
    def test_unknown_model_is_rejected(self, client, fake_redis, make_user, make_user_role) -> None:
        _ensure_settings()
        _, api_key = _user_with_key(make_user, make_user_role)
        response = client.post(
            "/api/v2/generate/video/async",
            json={"prompt": "a kite over a lake", "models": ["stable_diffusion"]},
            headers=_headers(api_key),
        )
        assert response.status_code == 400
        assert "allowlist" in response.get_data(as_text=True)

    def test_video_round_trip_preserves_animated_webp(
        self,
        client,
        fake_redis,
        make_user,
        make_user_role,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _ensure_settings()
        _, api_key = _user_with_key(make_user, make_user_role)
        uploaded: dict[str, bytes] = {}

        def fake_upload(payload: bytes, filename: str, *, extension: str = "webp") -> bool:
            uploaded[filename] = payload
            return True

        monkeypatch.setattr("horde.classes.stable.video_processing_generation.upload_generated_video_bytes", fake_upload)
        monkeypatch.setattr(
            "horde.classes.stable.video_waiting_prompt.generate_video_upload_url",
            lambda procgen_id, extension="webp": f"https://storage.example/{procgen_id}.{extension}",
        )
        monkeypatch.setattr(
            "horde.classes.stable.video_processing_generation.generate_video_download_url",
            lambda procgen_id, extension="webp": f"https://storage.example/{procgen_id}.{extension}",
        )
        monkeypatch.setattr(
            "horde.apis.v2.base.CounterMeasures.is_ip_safe",
            staticmethod(lambda ipaddr: True),
        )
        convert_spy = Mock(side_effect=AssertionError("video submit must not convert through PIL"))
        monkeypatch.setattr("horde.image.convert_b64_to_pil", convert_spy)

        async_response = client.post(
            "/api/v2/generate/video/async",
            json={
                "prompt": "a paper boat drifting down a rain-soaked street",
                "negative_prompt": "blurry",
                "models": ["Wan 2.1 14B Alpha"],
                "params": {"frames": 33, "steps": 20},
                "r2": True,
            },
            headers=_headers(api_key),
        )
        assert async_response.status_code == 202, async_response.get_data(as_text=True)
        request_id = async_response.get_json()["id"]

        check_response = client.get(f"/api/v2/generate/video/check/{request_id}", headers=_headers(api_key))
        assert check_response.status_code == 200
        assert check_response.get_json()["done"] is False

        pop_response = client.post(
            "/api/v2/generate/video/pop",
            json={"name": "video-unit-worker", "models": ["Wan 2.1 14B Alpha"], "bridge_agent": "video-unit-tests:1.0:test"},
            headers=_headers(api_key),
        )
        assert pop_response.status_code == 200, pop_response.get_data(as_text=True)
        pop_payload = pop_response.get_json()
        assert pop_payload["id"] is not None, pop_payload
        assert pop_payload["r2_upload"].endswith(".webp")
        assert pop_payload["ttl"] >= 600
        assert pop_payload["payload"]["prompt"] == "a paper boat drifting down a rain-soaked street"
        assert pop_payload["payload"]["negative_prompt"] == "blurry"
        assert pop_payload["payload"]["output_format"] == "animated_webp"

        encoded = base64.b64encode(ANIMATED_WEBP_BYTES).decode("ascii")
        submit_response = client.post(
            "/api/v2/generate/video/submit",
            json={"id": pop_payload["id"], "generation": encoded, "seed": 7},
            headers=_headers(api_key),
        )
        assert submit_response.status_code == 200, submit_response.get_data(as_text=True)
        assert uploaded[f"{pop_payload['id']}.webp"] == ANIMATED_WEBP_BYTES
        convert_spy.assert_not_called()

        status_response = client.get(f"/api/v2/generate/video/status/{request_id}", headers=_headers(api_key))
        assert status_response.status_code == 200, status_response.get_data(as_text=True)
        status_payload = status_response.get_json()
        assert status_payload["done"] is True
        assert status_payload["generations"][0]["video"].endswith(".webp")

        workers_response = client.get("/api/v2/workers?type=video", headers=_headers(api_key))
        assert workers_response.status_code == 200
        worker_types = {worker["type"] for worker in workers_response.get_json()}
        assert "video" in worker_types

    def test_r2_submit_does_not_reencode(
        self,
        client,
        fake_redis,
        make_user,
        make_user_role,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _ensure_settings()
        _, api_key = _user_with_key(make_user, make_user_role)
        monkeypatch.setattr(
            "horde.classes.stable.video_waiting_prompt.generate_video_upload_url",
            lambda procgen_id, extension="webp": f"https://storage.example/{procgen_id}.{extension}",
        )
        monkeypatch.setattr(
            "horde.classes.stable.video_processing_generation.generate_video_download_url",
            lambda procgen_id, extension="webp": f"https://storage.example/{procgen_id}.{extension}",
        )
        monkeypatch.setattr(
            "horde.apis.v2.base.CounterMeasures.is_ip_safe",
            staticmethod(lambda ipaddr: True),
        )
        upload_spy = Mock(side_effect=AssertionError("R2 submit must not upload again"))
        monkeypatch.setattr("horde.classes.stable.video_processing_generation.upload_generated_video_bytes", upload_spy)

        async_response = client.post(
            "/api/v2/generate/video/async",
            json={"prompt": "lanterns over a quiet canal", "models": ["Wan 2.1 14B Alpha"], "r2": True},
            headers=_headers(api_key),
        )
        assert async_response.status_code == 202, async_response.get_data(as_text=True)
        pop_response = client.post(
            "/api/v2/generate/video/pop",
            json={"name": "video-r2-worker", "models": ["Wan 2.1 14B Alpha"]},
            headers=_headers(api_key),
        )
        job_id = pop_response.get_json()["id"]
        assert job_id is not None, pop_response.get_json()
        submit_response = client.post(
            "/api/v2/generate/video/submit",
            json={"id": job_id, "generation": "R2"},
            headers=_headers(api_key),
        )
        assert submit_response.status_code == 200, submit_response.get_data(as_text=True)
        upload_spy.assert_not_called()

    def _queue_and_pop_video(
        self,
        client,
        api_key: str,
        monkeypatch: pytest.MonkeyPatch,
        *,
        worker_name: str,
        body: dict[str, Any],
    ) -> dict[str, Any]:
        monkeypatch.setattr(
            "horde.classes.stable.video_waiting_prompt.generate_video_upload_url",
            lambda procgen_id, extension="webp": f"https://storage.example/{procgen_id}.{extension}",
        )
        monkeypatch.setattr(
            "horde.apis.v2.base.CounterMeasures.is_ip_safe",
            staticmethod(lambda ipaddr: True),
        )
        async_response = client.post(
            "/api/v2/generate/video/async",
            json=body,
            headers=_headers(api_key),
        )
        assert async_response.status_code == 202, async_response.get_data(as_text=True)
        pop_response = client.post(
            "/api/v2/generate/video/pop",
            json={"name": worker_name, "models": ["Wan 2.1 14B Alpha"]},
            headers=_headers(api_key),
        )
        assert pop_response.status_code == 200, pop_response.get_data(as_text=True)
        pop_payload = pop_response.get_json()
        assert pop_payload["id"] is not None, pop_payload
        return pop_payload

    def test_negative_prompt_reaches_worker_pop_payload(
        self,
        client,
        fake_redis,
        make_user,
        make_user_role,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _ensure_settings()
        _, api_key = _user_with_key(make_user, make_user_role)
        pop_payload = self._queue_and_pop_video(
            client,
            api_key,
            monkeypatch,
            worker_name="video-negative-worker",
            body={
                "prompt": "a kite over a lake",
                "negative_prompt": "  blurry, watermark  ",
                "models": ["Wan 2.1 14B Alpha"],
                "r2": True,
            },
        )
        assert pop_payload["payload"]["negative_prompt"] == "blurry, watermark"

    def test_empty_negative_prompt_is_omitted_from_pop_payload(
        self,
        client,
        fake_redis,
        make_user,
        make_user_role,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _ensure_settings()
        _, api_key = _user_with_key(make_user, make_user_role)
        pop_payload = self._queue_and_pop_video(
            client,
            api_key,
            monkeypatch,
            worker_name="video-empty-negative-worker",
            body={
                "prompt": "a kite over a lake",
                "negative_prompt": "   ",
                "models": ["Wan 2.1 14B Alpha"],
                "r2": True,
            },
        )
        assert "negative_prompt" not in pop_payload["payload"]
