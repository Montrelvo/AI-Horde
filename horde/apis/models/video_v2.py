# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

from flask_restx import fields

from horde.apis.models import v2 as v2
from horde.video import DEFAULT_VIDEO_MODELS, DEFAULT_VIDEO_PARAMS


class VideoParsers(v2.Parsers):
    def __init__(self):
        super().__init__()
        self.generate_parser.add_argument(
            "negative_prompt",
            type=str,
            required=False,
            help="The negative prompt to keep away from.",
            location="json",
        )
        self.generate_parser.add_argument(
            "models",
            type=list,
            required=False,
            default=list(DEFAULT_VIDEO_MODELS),
            help="The acceptable video models with which to generate.",
            location="json",
        )
        self.generate_parser.add_argument(
            "r2",
            type=bool,
            default=True,
            required=False,
            help="If True, the video is returned as a download URL.",
            location="json",
        )
        self.generate_parser.add_argument(
            "replacement_filter",
            type=bool,
            default=True,
            required=False,
            help="If enabled, suspicious prompts are sanitized through a string replacement filter.",
            location="json",
        )
        self.job_pop_parser.add_argument(
            "blacklist",
            type=list,
            required=False,
            help="Words which, when detected, will refuse to pick up any jobs.",
            location="json",
        )
        self.job_submit_parser.add_argument(
            "seed",
            type=int,
            required=False,
            default=0,
            help="The seed used to generate this video.",
            location="json",
        )


class VideoModels(v2.Models):
    def __init__(self, api):
        super().__init__(api)
        self.response_model_video_generation = api.model(
            "VideoGeneration",
            {
                "worker_id": fields.String(description="The UUID of the worker which generated this video."),
                "worker_name": fields.String(description="The name of the worker which generated this video."),
                "model": fields.String(description="The model which generated this video."),
                "id": fields.String(description="The UUID of this generation."),
                "video": fields.String(description="The download URL or base64 payload of the generated video."),
                "url": fields.String(description="The download URL of the generated video, when one is available."),
                "seed": fields.Integer(description="The seed used to generate this video."),
                "output_format": fields.String(description="The output format of this video."),
                "fps": fields.Integer(description="The frames per second of this video."),
                "frames": fields.Integer(description="The frame count of this video."),
                "width": fields.Integer(description="The width of this video."),
                "height": fields.Integer(description="The height of this video."),
                "gen_metadata": fields.List(fields.Raw, description="Metadata about this generation."),
            },
        )
        self.response_model_video_status_lite = api.model(
            "VideoRequestStatusCheck",
            {
                "finished": fields.Integer(description="The amount of finished jobs in this request."),
                "processing": fields.Integer(description="The amount of still processing jobs in this request."),
                "restarted": fields.Integer(description="The amount of jobs that timed out and had to be restarted."),
                "waiting": fields.Integer(description="The amount of jobs waiting to be picked up by a worker."),
                "done": fields.Boolean(description="True when all jobs in this request are done."),
                "faulted": fields.Boolean(description="True when this request could not be completed."),
                "wait_time": fields.Integer(description="An estimate of the seconds needed to generate this request."),
                "queue_position": fields.Integer(description="The position in the request queue."),
                "kudos": fields.Float(description="The amount of total Kudos this request has consumed until now."),
                "is_possible": fields.Boolean(description="If False, this request currently has no eligible workers."),
                "output_format": fields.String(description="The output format requested for this video."),
            },
        )
        self.response_model_video_status_full = api.inherit(
            "VideoRequestStatus",
            self.response_model_video_status_lite,
            {
                "generations": fields.List(fields.Nested(self.response_model_video_generation)),
            },
        )
        self.response_model_video_job_pop = api.model(
            "VideoGenerationPayload",
            {
                "payload": fields.Raw(description="The video generation parameters for the worker."),
                "id": fields.String(description="The UUID for this video generation."),
                "ids": fields.List(fields.String(description="The UUIDs for the assigned video generations.")),
                "ttl": fields.Integer(description="The seconds before this job is considered stale."),
                "model": fields.String(description="Which of the available models to use for this request."),
                "r2_upload": fields.String(description="The presigned upload URL for this video."),
                "r2_uploads": fields.List(fields.String(description="The presigned upload URLs for the assigned videos.")),
                "output_format": fields.String(
                    description="The requested output format.",
                    example=DEFAULT_VIDEO_PARAMS["output_format"],
                ),
                "source_processing": fields.String(description="The video workflow, typically txt2vid."),
                "skipped": fields.Raw(description="Why queued requests were skipped."),
                "messages": fields.List(fields.Raw, description="Worker messages."),
            },
        )
