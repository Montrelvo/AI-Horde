# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.orm import Mapped, relationship

from horde.classes.base.processing_generation import ProcessingGeneration
from horde.logger import logger
from horde.r2 import (
    download_procgen_bytes,
    generate_video_download_url,
    upload_generated_video_bytes,
)
from horde.video import (
    calculate_video_job_ttl,
    decode_video_generation_bytes,
    looks_like_animated_webp,
    output_extension,
)

if TYPE_CHECKING:
    from horde.classes.stable.video_waiting_prompt import VideoWaitingPrompt
    from horde.classes.stable.video_worker import VideoWorker


class VideoProcessingGeneration(ProcessingGeneration):
    """One assigned video job. Submitted bytes are stored as-is."""

    __mapper_args__ = {
        "polymorphic_identity": "video",
    }
    wp: Mapped[VideoWaitingPrompt] = relationship("VideoWaitingPrompt", back_populates="processing_gens")
    worker: Mapped[VideoWorker] = relationship("VideoWorker", back_populates="processing_gens")

    def _output_extension(self) -> str:
        return output_extension(self.wp.params.get("output_format"))

    def get_details(self) -> dict[str, object]:
        """Return the completed video as a download URL or the original base64 payload."""
        generation = self.generation
        extension = self._output_extension()
        download_url = None
        if generation == "R2":
            download_url = generate_video_download_url(str(self.id), extension=extension)
            if not self.wp.params.get("r2", True):
                raw = download_procgen_bytes(str(self.id), extension=extension)
                if raw is None:
                    generation = "N/A"
                else:
                    import base64

                    generation = base64.b64encode(raw).decode("utf-8")
            else:
                generation = download_url
        return {
            "video": generation,
            "url": download_url or (generation if isinstance(generation, str) and generation.startswith("http") else None),
            "seed": self.seed,
            "worker_id": self.worker.id,
            "worker_name": self.worker.name,
            "model": self.model,
            "id": self.id,
            "output_format": self.wp.params.get("output_format"),
            "fps": self.wp.params.get("fps"),
            "frames": self.wp.params.get("frames"),
            "width": self.wp.params.get("width"),
            "height": self.wp.params.get("height"),
            "gen_metadata": self.gen_metadata if self.gen_metadata is not None else [],
        }

    def get_gen_kudos(self) -> float:
        return self.wp.kudos

    def set_job_ttl(self) -> None:
        extra_slow = bool(getattr(self.worker, "extra_slow_worker", False))
        self.job_ttl = calculate_video_job_ttl(self.wp.params, extra_slow_worker=extra_slow)

    def set_generation(self, generation: str, things_per_sec: float, **kwargs: object) -> float | int:
        """Store a completed video without decoding or re-encoding frames.

        A worker may upload through the presigned URL and submit ``R2``, or send the
        file as base64. Base64 payloads are decoded to bytes and uploaded unchanged.
        """
        state = kwargs.get("state", "ok")
        if state == "faulted":
            self.fault_and_restart()
        if self.is_completed():
            return 0
        if self.is_faulted():
            return -1
        if kwargs.get("seed") is None:
            payload_seed = self.wp.gen_payload.get("seed") if self.wp.gen_payload else None
            kwargs["seed"] = int(payload_seed) if payload_seed not in (None, "") else (self.seed or 0)
        if generation != "R2":
            raw_bytes = decode_video_generation_bytes(generation)
            if not raw_bytes:
                logger.error(f"Video worker {self.worker.name} submitted an empty generation for {self.id}")
                self.fault_and_restart()
                return -1
            extension = self._output_extension()
            if extension == "webp" and not looks_like_animated_webp(raw_bytes):
                logger.warning(
                    f"Video generation {self.id} is not an animated WebP container; storing the submitted bytes unchanged",
                )
            uploaded = upload_generated_video_bytes(raw_bytes, f"{self.id}.{extension}", extension=extension)
            if not uploaded:
                logger.error(f"Could not upload raw video bytes for generation {self.id}")
                self.fault_and_restart()
                return -1
            generation = "R2"
        return super().set_generation(generation, things_per_sec, **kwargs)
