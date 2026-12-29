# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

import time
from collections.abc import Collection
from datetime import datetime

import logfire
from flask import request
from flask_restx import Resource, reqparse

import horde.apis.limiter_api as lim
from horde import exceptions as e
from horde.apis.models.video_v2 import VideoModels, VideoParsers
from horde.apis.v2.base import (
    GenerateTemplate,
    JobPopTemplate,
    JobSubmitTemplate,
    api,
    commit_request_cancellation,
)
from horde.classes.base import settings
from horde.classes.stable.video_waiting_prompt import VideoWaitingPrompt
from horde.classes.stable.video_worker import VideoWorker
from horde.countermeasures import CounterMeasures
from horde.database import functions as database
from horde.enums import RequestTerminalOutcome
from horde.flask import db
from horde.limiter import limiter
from horde.metrics import check_duration, check_outcomes, status_duration
from horde.request_scheduling import record_request_cancellation_forecast
from horde.telemetry import get_traceparent, pyroscope_tag
from horde.video import (
    DEFAULT_VIDEO_MODELS,
    is_allowed_video_model,
    load_video_model_allowlist,
    normalize_video_negative_prompt,
    normalize_video_params,
    validate_video_params,
)

models = VideoModels(api)
parsers = VideoParsers()


class VideoAsyncGenerate(GenerateTemplate):
    gentype = "video"

    decorators = [
        limiter.limit(
            limit_value=lim.get_request_90min_limit_per_ip,
            key_func=lim.get_request_path,
        ),
        limiter.limit(limit_value=lim.get_request_2sec_limit_per_ip, key_func=lim.get_request_path),
        limiter.limit(
            limit_value=lim.get_request_limit_per_apikey,
            key_func=lim.get_request_api_key,
        ),
    ]

    @api.expect(parsers.generate_parser)
    @api.marshal_with(
        models.response_model_async,
        code=202,
        description="Video Generation Queued",
        skip_none=True,
    )
    @api.response(400, "Validation Error", models.response_model_validation_errors)
    @api.response(401, "Invalid API Key", models.response_model_error)
    @api.response(503, "Maintenance Mode", models.response_model_error)
    @api.response(429, "Too Many Prompts", models.response_model_error)
    def post(self):
        """Initiate an asynchronous request to generate a video."""
        self.args = parsers.generate_parser.parse_args()
        super().post()
        if self.args.dry_run:
            return {"kudos": round(self.kudos), "resolved": self.get_resolved_request()}, 200
        ret_dict = {
            "id": self.wp.id,
            "kudos": round(self.kudos),
        }
        if not database.wp_has_valid_workers(self.wp) and not settings.mode_raid():
            ret_dict["message"] = (
                "Warning: No available video workers can fulfill this request. It will expire unless a video worker appears."
            )
        return ret_dict, 202

    def validate(self):
        self.prompt = self.args.prompt
        self.apikey = self.args.apikey
        if not self.models:
            self.models = list(DEFAULT_VIDEO_MODELS)
        unknown_models = [model_name for model_name in self.models if not is_allowed_video_model(model_name)]
        if unknown_models:
            raise e.BadRequest(
                "These video models are not on the local allowlist: "
                + ", ".join(unknown_models)
                + ". Allowed models: "
                + ", ".join(load_video_model_allowlist()),
            )
        negative_prompt = normalize_video_negative_prompt(self.args.negative_prompt)
        if negative_prompt is not None:
            self.params["negative_prompt"] = negative_prompt
        try:
            self.params = normalize_video_params(self.params)
            validate_video_params(self.params)
        except (TypeError, ValueError) as err:
            raise e.BadRequest(str(err)) from err
        self.params["r2"] = bool(self.args.r2)
        super().validate()

    def initiate_waiting_prompt(self):
        self.wp = VideoWaitingPrompt(
            worker_ids=self.workers,
            models=self.models,
            prompt=self.prompt,
            submitted_prompt=self.submitted_prompt,
            user_id=self.user.id,
            params=self.params,
            nsfw=self.args.nsfw,
            trusted_workers=self.args.trusted_workers,
            validated_backends=self.args.validated_backends,
            worker_blacklist=self.worker_blacklist,
            slow_workers=self.args.slow_workers,
            extra_slow_workers=self.args.extra_slow_workers,
            ipaddr=self.user_ip,
            safe_ip=self.safe_ip,
            client_agent=self.args["Client-Agent"],
            sharedkey_id=self.sharedkey.id if self.sharedkey else None,
            proxied_account=self.args["proxied_account"],
            service_user_id=self.service_user_id,
            disable_batching=self.args["disable_batching"],
            webhook=self.args.webhook,
            traceparent=get_traceparent(),
        )
        db.session.commit()


class VideoAsyncStatus(Resource):
    get_parser = reqparse.RequestParser()
    get_parser.add_argument(
        "Client-Agent",
        default="unknown:0:unknown",
        type=str,
        required=False,
        help="The client name and version",
        location="headers",
    )

    decorators = [limiter.limit("10/minute", key_func=lim.get_request_path)]

    @api.expect(get_parser)
    @api.marshal_with(
        models.response_model_video_status_full,
        code=200,
        description="Video Request Full Status",
    )
    @api.response(404, "Request Not found", models.response_model_error)
    def get(self, id=""):
        """Retrieve the full status of an asynchronous video generation request."""
        t0 = time.monotonic()
        outcome = "ok"
        with pyroscope_tag(endpoint="status", gentype="video"), logfire.span("horde.generate.status", gentype="video", wp_id=id):
            try:
                self.args = self.get_parser.parse_args()
                wp = database.get_video_wp_by_id(id)
                if not wp:
                    outcome = "not_found"
                    raise e.RequestNotFound(
                        id,
                        request_type="Video Waiting Prompt (Status)",
                        client_agent=self.args["Client-Agent"],
                        ipaddr=request.remote_addr,
                    )
                worker_availability = database.get_worker_availability_for_request(wp)
                wp_status = wp.get_status(
                    request_avg=database.get_request_avg("video"),
                    has_valid_workers=worker_availability.is_possible,
                    wp_queue_stats=database.get_wp_queue_stats(wp),
                    active_worker_count=database.count_active_workers("video"),
                    eligible_workers=worker_availability.worker_count,
                    eligible_worker_threads=worker_availability.thread_count,
                    might_stall=worker_availability.might_stall,
                )
                db.session.remove()
                return (wp_status, 200)
            except Exception:
                if outcome == "ok":
                    outcome = "error"
                raise
            finally:
                status_duration.record(
                    time.monotonic() - t0,
                    {"horde.gentype": "video", "horde.outcome": outcome},
                )

    @api.expect(get_parser)
    @api.marshal_with(
        models.response_model_video_status_full,
        code=200,
        description="Video Request Full Status",
    )
    @api.response(404, "Request Not found", models.response_model_error)
    def delete(self, id=""):
        """Cancel an unfinished video request."""
        self.args = self.get_parser.parse_args()
        wp = database.get_video_wp_by_id(id)
        if not wp:
            raise e.RequestNotFound(
                id,
                request_type="Video Waiting Prompt (Delete)",
                client_agent=self.args["Client-Agent"],
                ipaddr=request.remote_addr,
            )
        worker_availability = database.get_worker_availability_for_request(wp)
        wp_status = wp.get_status(
            request_avg=database.get_request_avg("video"),
            has_valid_workers=worker_availability.is_possible,
            wp_queue_stats=database.get_wp_queue_stats(wp),
            active_worker_count=database.count_active_workers("video"),
            eligible_workers=worker_availability.worker_count,
            eligible_worker_threads=worker_availability.thread_count,
            might_stall=worker_availability.might_stall,
        )
        cancelled_at = datetime.utcnow()
        cancellation_claimed = wp.claim_terminal_outcome(
            RequestTerminalOutcome.CANCELLED,
            recorded_at=cancelled_at,
            commit=False,
        )
        wp.n = 0
        wp.jobs = wp_status["finished"]
        if not commit_request_cancellation(wp):
            return (wp_status, 200)
        if cancellation_claimed:
            record_request_cancellation_forecast(request_id=str(wp.id), cancelled_at=cancelled_at)
        wp.release_upfront_hold()
        db.session.commit()
        return (wp_status, 200)


class VideoAsyncCheck(Resource):
    get_parser = reqparse.RequestParser()
    get_parser.add_argument(
        "Client-Agent",
        default="unknown:0:unknown",
        type=str,
        required=False,
        help="The client name and version",
        location="headers",
    )

    decorators = [limiter.limit("10/second", key_func=lim.get_request_path)]

    @api.expect(get_parser)
    @api.marshal_with(
        models.response_model_video_status_lite,
        code=200,
        description="Video Request Status Check",
    )
    @api.response(404, "Request Not found", models.response_model_error)
    def get(self, id):
        """Retrieve the status of an asynchronous video request without the video payload."""
        t0 = time.monotonic()
        outcome = "found"
        with pyroscope_tag(endpoint="check", gentype="video"), logfire.span("horde.generate.check", gentype="video", wp_id=id):
            try:
                self.args = self.get_parser.parse_args()
                ip_timeout = CounterMeasures.retrieve_timeout(request.remote_addr)
                if ip_timeout and self.args["Client-Agent"] == "unknown:0:unknown":
                    outcome = "blocked"
                    raise e.Forbidden(
                        message="Your IP address has been blocked due to using an unknown client "
                        "which is sending too many garbage requests. Please contact us on discord.",
                    )
                wp = database.get_video_wp_by_id(id, lite=True)
                if not wp:
                    outcome = "not_found"
                    raise e.RequestNotFound(
                        id,
                        request_type="Video Waiting Prompt (Check)",
                        client_agent=self.args["Client-Agent"],
                        ipaddr=request.remote_addr,
                    )
                worker_availability = database.get_worker_availability_for_request(wp)
                lite_status = wp.get_lite_status(
                    request_avg=database.get_request_avg("video"),
                    has_valid_workers=worker_availability.is_possible,
                    wp_queue_stats=database.get_wp_queue_stats(wp),
                    active_worker_count=database.count_active_workers("video"),
                    eligible_workers=worker_availability.worker_count,
                    eligible_worker_threads=worker_availability.thread_count,
                    might_stall=worker_availability.might_stall,
                )
                return (lite_status, 200)
            except Exception:
                if outcome == "found":
                    outcome = "error"
                raise
            finally:
                check_duration.record(
                    time.monotonic() - t0,
                    {"horde.gentype": "video", "horde.outcome": outcome},
                )
                check_outcomes.add(1, {"horde.gentype": "video", "horde.outcome": outcome})


class VideoJobPop(JobPopTemplate):
    worker_class = VideoWorker
    gentype = "video"

    decorators = [limiter.limit("60/second")]

    @api.expect(parsers.job_pop_parser)
    @api.marshal_with(models.response_model_video_job_pop, code=200, description="Video Generation Popped")
    @api.response(400, "Validation Error", models.response_model_error)
    @api.response(401, "Invalid API Key", models.response_model_error)
    @api.response(403, "Access Denied", models.response_model_error)
    def post(self):
        """Check if there are video generation requests queued for fulfillment."""
        self.args = parsers.job_pop_parser.parse_args()
        self.blacklist = []
        if self.args.blacklist:
            self.blacklist = self.args.blacklist
        return super().post()

    def check_in(self):
        self.worker.check_in(
            nsfw=self.args.nsfw,
            require_upfront_kudos=self.args.require_upfront_kudos,
            blacklist=self.blacklist,
            models=self.models,
            safe_ip=self.safe_ip,
            ipaddr=self.worker_ip,
            threads=self.args.threads,
            bridge_agent=self.args.bridge_agent,
            extra_slow_worker=self.args.extra_slow_worker,
            priority_usernames=self.priority_usernames,
        )

    def get_sorted_wp(self, priority_user_ids: Collection[int] | None = None, *, page_size: int | None = None):
        return database.get_sorted_video_wp_filtered_to_worker(
            self.worker,
            self.models,
            priority_user_ids=priority_user_ids,
            page=self.wp_page,
            excluded_ids=self.read_wp_ids,
            page_size=page_size or self.scan_page_sizes[0],
        )


class VideoJobSubmit(JobSubmitTemplate):
    gentype = "video"
    decorators = [limiter.limit("60/second")]

    @api.expect(parsers.job_submit_parser)
    @api.marshal_with(models.response_model_job_submit, code=200, description="Video Generation Submitted")
    @api.response(400, "Generation Already Submitted", models.response_model_error)
    @api.response(401, "Invalid API Key", models.response_model_error)
    @api.response(403, "Access Denied", models.response_model_error)
    @api.response(404, "Request Not Found", models.response_model_error)
    def post(self):
        """Submit a generated video."""
        self.args = parsers.job_submit_parser.parse_args()
        return super().post()

    def get_progen(self):
        return database.get_video_progen_by_id(self.args["id"])
