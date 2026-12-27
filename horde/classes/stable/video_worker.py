# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from horde import exceptions as e
from horde.classes.base.worker import Worker
from horde.flask import db
from horde.logger import logger
from horde.video import is_allowed_video_model, load_video_model_allowlist

if TYPE_CHECKING:
    from horde.classes.stable.video_waiting_prompt import VideoWaitingPrompt  # noqa: F401


class VideoWorker(Worker["VideoWaitingPrompt"]):
    """A worker that pops and submits video generation jobs."""

    __mapper_args__ = {
        "polymorphic_identity": "video_worker",
    }
    wtype = "video"
    processing_gens = db.relationship("VideoProcessingGeneration", back_populates="worker", lazy="raise")

    def check_in(self, **kwargs: Any) -> bool:
        if not super().check_in(**kwargs):
            return False
        paused_string = "(Paused) " if self.paused else ""
        db.session.commit()
        logger.trace(f"{paused_string}Video Worker {self.name} checked-in, offering models {self.get_model_names()}")
        return True

    def parse_models(self, models: list[str]) -> set[str]:
        """Keep only models on the local video allowlist."""
        sanitized = super().parse_models(models)
        allowed = {model_name for model_name in sanitized if is_allowed_video_model(model_name)}
        rejected = sanitized - allowed
        for model_name in sorted(rejected):
            logger.debug(f"Rejecting unknown video model '{model_name}' from {self.name} ({self.id})")
        if len(allowed) == 0:
            raise e.BadRequest(
                "This video worker must advertise at least one model from the local video allowlist: "
                + ", ".join(load_video_model_allowlist()),
            )
        return allowed

    def get_details(self, details_privilege: int = 0) -> dict[str, Any]:
        ret_dict = super().get_details(details_privilege)
        ret_dict["max_power"] = self.max_power
        return ret_dict
