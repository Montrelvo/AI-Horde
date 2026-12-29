# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

import copy
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Mapped, relationship

from horde import vars as hv
from horde.classes.base.waiting_prompt import WaitingPrompt
from horde.flask import db
from horde.r2 import generate_video_upload_url
from horde.utils import get_random_seed
from horde.video import (
    calculate_video_kudos,
    normalize_video_negative_prompt,
    normalize_video_params,
    output_extension,
    video_request_lifetime_seconds,
    video_work_units,
)

if TYPE_CHECKING:
    from horde.classes.stable.video_processing_generation import VideoProcessingGeneration


class VideoWaitingPrompt(WaitingPrompt):
    """A queued video generation request."""

    __mapper_args__ = {
        "polymorphic_identity": "video",
    }
    processing_gens: Mapped[list[VideoProcessingGeneration]] = relationship(
        "VideoProcessingGeneration",
        back_populates="wp",
        passive_deletes=True,
        cascade="all, delete-orphan",
    )

    def extract_params(self) -> None:
        if self.user.education:
            self.nsfw = False
        r2_requested = bool(self.params.get("r2", True))
        self.params = normalize_video_params(self.params)
        self.params["r2"] = r2_requested
        self.n = int(self.params.pop("n", 1) or 1)
        self.jobs = self.n
        seed = self.params.get("seed")
        if seed in ("", None):
            self.params.pop("seed", None)
        self.things = video_work_units(self.params)
        self.total_usage = round(self.things * self.n / hv.thing_divisors["video"], 2)
        self.kudos = self.calculate_kudos()
        self.expiry = datetime.utcnow() + timedelta(seconds=video_request_lifetime_seconds())
        self.prepare_job_payload(self.params)

    def prepare_job_payload(self, initial_dict: dict[str, Any] | None = None) -> None:
        payload = dict(initial_dict or {})
        payload["prompt"] = self.prompt
        negative_prompt = normalize_video_negative_prompt(payload.pop("negative_prompt", None))
        if negative_prompt is not None:
            payload["negative_prompt"] = negative_prompt
        self.gen_payload = payload

    def get_job_payload(self, current_n: int) -> dict[str, Any]:
        ret_payload = copy.deepcopy(self.gen_payload)
        seed = ret_payload.get("seed")
        if seed in ("", None):
            ret_payload["seed"] = get_random_seed()
        else:
            ret_payload["seed"] = int(seed)
        return ret_payload

    def get_pop_payload(self, procgen_list: list[VideoProcessingGeneration], payload: dict[str, Any]) -> dict[str, Any]:
        prompt_payload = super().get_pop_payload(procgen_list, payload)
        if not procgen_list:
            return prompt_payload
        procgen = procgen_list[0]
        extension = output_extension(self.params.get("output_format"))
        prompt_payload["r2_upload"] = generate_video_upload_url(str(procgen.id), extension=extension)
        prompt_payload["r2_uploads"] = [generate_video_upload_url(str(item.id), extension=extension) for item in procgen_list]
        prompt_payload["output_format"] = self.params.get("output_format")
        prompt_payload["source_processing"] = "txt2vid"
        return prompt_payload

    def calculate_kudos(self) -> float:
        return calculate_video_kudos(self.params)

    def record_usage(self, **kwargs: Any):
        kwargs["usage_type"] = "video"
        return super().record_usage(**kwargs)

    def refresh(self, worker: Any = None, commit: bool = True) -> None:
        lifetime = video_request_lifetime_seconds()
        if worker is not None and getattr(worker, "extra_slow_worker", False):
            lifetime = max(lifetime, video_request_lifetime_seconds() * 2)
        new_expiry = datetime.utcnow() + timedelta(seconds=lifetime)
        if self.expiry is None or self.expiry < new_expiry:
            self.expiry = new_expiry
        if commit:
            db.session.commit()

    def get_status(self, **kwargs: Any) -> dict[str, Any]:
        ret_dict = super().get_status(**kwargs)
        ret_dict["output_format"] = self.params.get("output_format")
        return ret_dict
