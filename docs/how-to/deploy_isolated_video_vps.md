---
title: "Deploy an isolated video Horde on a VPS"
summary: "Run a private video-capable Horde behind HTTPS with Cloudflare R2 or MinIO, separate from aihorde.net."
topics: [operations]
order: 20
audience: operators
---

<!--
SPDX-FileCopyrightText: 2026 Joseph Wilson

SPDX-License-Identifier: AGPL-3.0-or-later
-->

# Deploy an isolated video Horde on a VPS

This stack is a private Horde for video generation. It is separate from `aihorde.net`. Image, text, and interrogation routes keep their existing behaviour. Video jobs use `/api/v2/generate/video/*` and the local model allowlist, which defaults to `Wan 2.1 14B Alpha`.

Workers such as ComfyUI-Horde-Bridge and RunPod pods need a public HTTPS URL on port 443. Object storage is Cloudflare R2 or MinIO. Isolated mode never falls back to Haidra's R2 buckets.

## What you need

- A VPS with Docker and a DNS name pointing at it
- Ports 80 and 443 open
- Either a Cloudflare R2 bucket or the optional MinIO service
- An `.env_docker` file copied from `.env_template`

## Configure storage and video models

Set these in `.env_docker`. Do not commit secrets.

```bash
HORDE_ISOLATED=1
HORDE_URL="https://horde.example.com"
HORDE_DOMAIN="horde.example.com"

# Cloudflare R2
S3_ENDPOINT_URL="https://<accountid>.r2.cloudflarestorage.com"
S3_BUCKET="horde-video"
AWS_ACCESS_KEY_ID="..."
AWS_SECRET_ACCESS_KEY="..."
AWS_DEFAULT_REGION="auto"
R2_PUBLIC_BASE_URL="https://<public-bucket-host>"

# Or MinIO on the same compose network
# S3_ENDPOINT_URL="http://minio:9000"
# S3_BUCKET="horde-video"
# AWS_ACCESS_KEY_ID="${MINIO_ROOT_USER}"
# AWS_SECRET_ACCESS_KEY="${MINIO_ROOT_PASSWORD}"
# AWS_DEFAULT_REGION="us-east-1"
# S3_ADDRESSING_STYLE="path"
# R2_PUBLIC_BASE_URL="https://horde.example.com/minio"

HORDE_VIDEO_MODELS='["Wan 2.1 14B Alpha"]'
VIDEO_JOB_TTL_FLOOR_SECONDS=600
VIDEO_REQUEST_LIFETIME_SECONDS=3600
```

`HORDE_ISOLATED=1` requires an explicit endpoint, bucket, and credentials. Startup fails if those are missing or if the endpoint is Haidra's public R2 account.

## Start the stack

```bash
docker compose -f docker-compose.yaml -f docker-compose.vps-isolated.yaml up -d
```

Caddy obtains a certificate for `HORDE_DOMAIN` and proxies HTTPS on port 443 to the Horde. Postgres and Redis stay on the compose network.

To run MinIO beside the Horde:

```bash
export MINIO_ROOT_USER=horde
export MINIO_ROOT_PASSWORD='replace-with-a-long-secret'
docker compose -f docker-compose.yaml -f docker-compose.vps-isolated.yaml --profile minio up -d
```

Create the bucket in MinIO before the first video job. Point `S3_ENDPOINT_URL` at `http://minio:9000` from the Horde container. Workers upload with the presigned URL returned by `/api/v2/generate/video/pop`, so that URL must be reachable from the worker. For RunPod workers, publish MinIO or put it behind the same HTTPS hostname.

## Point workers at the isolated Horde

Configure each video worker with:

- API URL: `https://horde.example.com/api`
- Worker type / pop route: `/v2/generate/video/pop`
- Submit route: `/v2/generate/video/submit`
- Model: `Wan 2.1 14B Alpha`

A pop returns the job payload and a presigned upload URL keyed `{procgen_id}.webp` for animated WebP. The worker should PUT the raw file to that URL and submit `generation: "R2"`. A base64 fallback is accepted; the Horde stores those bytes as-is and does not re-encode frames.

## Request a video

```bash
curl -X POST "https://horde.example.com/api/v2/generate/video/async" \
  -H "apikey: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "prompt": "a paper boat drifting down a rain-soaked street",
    "models": ["Wan 2.1 14B Alpha"],
    "params": {
      "width": 832,
      "height": 480,
      "frames": 33,
      "fps": 16,
      "steps": 20,
      "cfg_scale": 6.0,
      "sampler_name": "uni_pc",
      "shift": 5.0,
      "output_format": "animated_webp"
    },
    "r2": true
  }'
```

Poll `/api/v2/generate/video/check/<id>` and read `/api/v2/generate/video/status/<id>` for the download URL.
