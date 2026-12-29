# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Video generation policy for an isolated Horde: model allowlist, defaults, TTL, and kudos.

The public image model reference is not consulted. A private deployment names the video
models it will register and dispatch, defaulting to Wan 2.1 14B Alpha.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

DEFAULT_VIDEO_MODELS: tuple[str, ...] = ("Wan 2.1 14B Alpha",)
"""The video models an isolated deployment accepts when no allowlist is configured."""

DEFAULT_VIDEO_PARAMS: dict[str, Any] = {
    "width": 832,
    "height": 480,
    "frames": 33,
    "fps": 16,
    "steps": 20,
    "cfg_scale": 6.0,
    "sampler_name": "uni_pc",
    "shift": 5.0,
    "output_format": "animated_webp",
}
"""Wan 2.1 defaults used when a request omits a parameter."""

VIDEO_OUTPUT_FORMATS: dict[str, str] = {
    "animated_webp": "webp",
    "webp": "webp",
    "mp4": "mp4",
    "webm": "webm",
}
"""Accepted ``output_format`` values mapped to the object-storage file extension."""

VIDEO_CONTENT_TYPES: dict[str, str] = {
    "webp": "image/webp",
    "mp4": "video/mp4",
    "webm": "video/webm",
}

MAX_VIDEO_WIDTH = 1280
MAX_VIDEO_HEIGHT = 1280
MAX_VIDEO_FRAMES = 81
MAX_VIDEO_STEPS = 50
MIN_VIDEO_DIMENSION = 16
MAX_VIDEO_NEGATIVE_PROMPT_CHARS = 7000
"""Character cap for a video ``negative_prompt``, matching the image replacement-filter prompt limit."""


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def video_job_ttl_floor_seconds() -> int:
    """Return the shortest video job lease, higher than the still-image floor."""
    return _env_int("VIDEO_JOB_TTL_FLOOR_SECONDS", 600)


def video_job_ttl_ceiling_seconds() -> int:
    """Return the longest video job lease."""
    return _env_int("VIDEO_JOB_TTL_CEILING_SECONDS", 3600)


def video_request_lifetime_seconds() -> int:
    """Return how long a video request stays queued or in flight."""
    return _env_int("VIDEO_REQUEST_LIFETIME_SECONDS", 3600)


def video_seconds_per_frame_step() -> float:
    """Return the lease seconds granted per frame-step at the default resolution."""
    return _env_float("VIDEO_SECONDS_PER_FRAME_STEP", 1.5)


def video_kudos_divisor() -> float:
    """Return the pixel-frame-step divisor that converts video work into kudos."""
    return _env_float("VIDEO_KUDOS_DIVISOR", 10_000_000.0)


def video_kudos_floor() -> float:
    """Return the minimum kudos charged for one video job."""
    return _env_float("VIDEO_KUDOS_FLOOR", 10.0)


def video_presign_seconds() -> int:
    """Return how long a video upload or download URL stays valid."""
    return max(_env_int("VIDEO_PRESIGN_SECONDS", 3600), video_job_ttl_ceiling_seconds())


def _parse_model_list(raw: str) -> list[str]:
    parsed = json.loads(raw)
    if not isinstance(parsed, list) or not all(isinstance(item, str) and item.strip() for item in parsed):
        raise ValueError("Video model allowlist must be a JSON array of non-empty strings")
    return [item.strip() for item in parsed]


def load_video_model_allowlist(environ: Mapping[str, str] | None = None) -> tuple[str, ...]:
    """Return the configured video model allowlist.

    ``HORDE_VIDEO_MODELS`` is a JSON array. ``HORDE_VIDEO_MODELS_FILE`` is a path to a
    JSON array, used when the environment variable is unset. An empty configuration
    falls back to [`DEFAULT_VIDEO_MODELS`][horde.video.DEFAULT_VIDEO_MODELS].
    """
    env = os.environ if environ is None else environ
    raw = env.get("HORDE_VIDEO_MODELS", "").strip()
    if raw:
        return tuple(_parse_model_list(raw))
    path_value = env.get("HORDE_VIDEO_MODELS_FILE", "").strip()
    if path_value:
        file_contents = Path(path_value).read_text(encoding="utf-8")
        return tuple(_parse_model_list(file_contents))
    return DEFAULT_VIDEO_MODELS


def is_allowed_video_model(model_name: str, allowlist: Sequence[str] | None = None) -> bool:
    """Return whether ``model_name`` is on the local video allowlist."""
    allowed = load_video_model_allowlist() if allowlist is None else allowlist
    return model_name in allowed


def output_extension(output_format: str | None) -> str:
    """Return the storage extension for a requested video output format."""
    key = (output_format or DEFAULT_VIDEO_PARAMS["output_format"]).strip().lower()
    if key not in VIDEO_OUTPUT_FORMATS:
        raise ValueError(f"Unsupported video output_format '{output_format}'")
    return VIDEO_OUTPUT_FORMATS[key]


def content_type_for_extension(extension: str) -> str:
    """Return the Content-Type stored with a video object of ``extension``."""
    return VIDEO_CONTENT_TYPES.get(extension, "application/octet-stream")


def normalize_video_negative_prompt(value: Any) -> str | None:
    """Return a stripped video negative prompt, or ``None`` when the worker should use its default.

    Empty and whitespace-only values are omitted. The result is always a string and is capped at
    [`MAX_VIDEO_NEGATIVE_PROMPT_CHARS`][horde.video.MAX_VIDEO_NEGATIVE_PROMPT_CHARS].
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    if len(text) > MAX_VIDEO_NEGATIVE_PROMPT_CHARS:
        return text[:MAX_VIDEO_NEGATIVE_PROMPT_CHARS]
    return text


def normalize_video_params(params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return video params with defaults filled and aliases resolved.

    ``length`` is accepted as an alias of ``frames``. ``seed`` is kept when present.
    A non-empty ``negative_prompt`` is kept as a stripped, length-capped string.
    """
    incoming = dict(params or {})
    if "frames" not in incoming and "length" in incoming:
        incoming["frames"] = incoming["length"]
    normalized = dict(DEFAULT_VIDEO_PARAMS)
    for key in (
        "width",
        "height",
        "frames",
        "fps",
        "steps",
        "cfg_scale",
        "sampler_name",
        "shift",
        "seed",
        "use_lightx2v_lora",
        "output_format",
        "n",
    ):
        if key in incoming and incoming[key] is not None:
            normalized[key] = incoming[key]
    normalized["width"] = int(normalized["width"])
    normalized["height"] = int(normalized["height"])
    normalized["frames"] = int(normalized["frames"])
    normalized["fps"] = int(normalized["fps"])
    normalized["steps"] = int(normalized["steps"])
    normalized["cfg_scale"] = float(normalized["cfg_scale"])
    normalized["shift"] = float(normalized["shift"])
    normalized["sampler_name"] = str(normalized["sampler_name"])
    normalized["output_format"] = str(normalized["output_format"]).strip().lower()
    if "use_lightx2v_lora" in normalized:
        normalized["use_lightx2v_lora"] = bool(normalized["use_lightx2v_lora"])
    if "n" in normalized:
        normalized["n"] = int(normalized["n"])
    negative_prompt = normalize_video_negative_prompt(incoming.get("negative_prompt"))
    if negative_prompt is not None:
        normalized["negative_prompt"] = negative_prompt
    # Keep length as a synonym so workers that read either field see the same count.
    normalized["length"] = normalized["frames"]
    output_extension(normalized["output_format"])
    return normalized


def validate_video_params(params: Mapping[str, Any]) -> None:
    """Raise ``ValueError`` when normalized video params are outside the accepted range."""
    width = int(params["width"])
    height = int(params["height"])
    frames = int(params["frames"])
    steps = int(params["steps"])
    fps = int(params["fps"])
    if width < MIN_VIDEO_DIMENSION or height < MIN_VIDEO_DIMENSION:
        raise ValueError("Video width and height must be at least 16 pixels")
    if width > MAX_VIDEO_WIDTH or height > MAX_VIDEO_HEIGHT:
        raise ValueError(f"Video width and height cannot exceed {MAX_VIDEO_WIDTH}x{MAX_VIDEO_HEIGHT}")
    if width % 16 or height % 16:
        raise ValueError("Video width and height must be multiples of 16")
    if frames < 1 or frames > MAX_VIDEO_FRAMES:
        raise ValueError(f"Video frames must be between 1 and {MAX_VIDEO_FRAMES}")
    if steps < 1 or steps > MAX_VIDEO_STEPS:
        raise ValueError(f"Video steps must be between 1 and {MAX_VIDEO_STEPS}")
    if fps < 1 or fps > 30:
        raise ValueError("Video fps must be between 1 and 30")
    output_extension(str(params.get("output_format")))


def video_work_units(params: Mapping[str, Any]) -> int:
    """Return pixel-frame-steps for one video job."""
    return int(params["width"]) * int(params["height"]) * int(params["frames"]) * int(params["steps"])


def calculate_video_kudos(params: Mapping[str, Any]) -> float:
    """Return the kudos cost of one video job from its normalized params."""
    kudos = video_work_units(params) / video_kudos_divisor()
    return max(video_kudos_floor(), round(kudos, 2))


def calculate_video_job_ttl(params: Mapping[str, Any], *, extra_slow_worker: bool = False) -> int:
    """Return the frame- and step-aware lease for one video assignment.

    The lease scales with frames, steps, and resolution, then is clamped to a floor
    higher than still-image jobs and a ceiling that matches the video request lifetime.
    """
    default_pixels = DEFAULT_VIDEO_PARAMS["width"] * DEFAULT_VIDEO_PARAMS["height"]
    pixels = int(params["width"]) * int(params["height"])
    resolution_scale = pixels / default_pixels
    work = int(params["frames"]) * int(params["steps"]) * resolution_scale
    ttl = 60 + (work * video_seconds_per_frame_step())
    ttl = max(ttl, float(video_job_ttl_floor_seconds()))
    if extra_slow_worker:
        ttl *= 2
    ttl = min(ttl, float(video_job_ttl_ceiling_seconds()))
    return math.ceil(ttl)


def looks_like_animated_webp(payload: bytes) -> bool:
    """Return whether ``payload`` is a WebP container that carries an ANIM chunk.

    The check reads container markers only. It does not decode frames.
    """
    if len(payload) < 16 or payload[0:4] != b"RIFF" or payload[8:12] != b"WEBP":
        return False
    return b"ANIM" in payload


def decode_video_generation_bytes(generation: str) -> bytes:
    """Decode a worker's base64 video payload to raw bytes without opening it as an image."""
    import base64
    import binascii

    try:
        return base64.b64decode(generation.encode("utf-8"), validate=False)
    except (binascii.Error, ValueError) as err:
        raise ValueError("Video generation payload is not valid base64") from err
