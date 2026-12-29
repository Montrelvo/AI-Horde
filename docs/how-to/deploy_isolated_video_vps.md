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

The isolated overlay publishes only Caddy on ports 80 and 443. The Horde, chat front, Postgres, Redis, and MinIO stay on the compose network.

## What you need

- A VPS with Docker and a DNS name pointing at it
- Docker Compose v2.24 or later (`ports: !reset` is required to drop the base file's published ports)
- Host firewall rules that allow inbound 22, 80, and 443 only
- Either a Cloudflare R2 bucket or the optional MinIO service
- An `.env_docker` file copied from `.env_template`
- An untracked Compose `.env` file for `HORDE_DOMAIN`, `POSTGRES_PASSWORD`, and optional MinIO credentials

Do not commit `.env`, `.env_docker`, or real passwords.

## Configure secrets and storage

Create the Compose `.env` in the repository root. Compose reads this file for interpolation. Use a unique Postgres password; isolated mode refuses `changeme`.

```bash
# .env  (Compose interpolation; do not commit)
HORDE_DOMAIN="horde.example.com"
POSTGRES_PASSWORD="replace-with-a-long-unique-secret"

# Only when starting MinIO with --profile minio
# MINIO_ROOT_USER="horde"
# MINIO_ROOT_PASSWORD="replace-with-a-long-secret"
```

Set these in `.env_docker`. The overlay sets `POSTGRES_PASS` from `POSTGRES_PASSWORD`, so the Horde and Postgres use the same value even if `.env_docker` still has the template placeholder.

```bash
HORDE_ISOLATED=1
HORDE_URL="https://horde.example.com"
HORDE_DOMAIN="horde.example.com"
USE_SQLITE=0
REDIS_IP="redis"
REDIS_SERVERS='["redis"]'
POSTGRES_URL="postgres/postgres"
POSTGRES_USER="postgres"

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
# R2_PUBLIC_BASE_URL="https://horde.example.com/minio/horde-video"

HORDE_VIDEO_MODELS='["Wan 2.1 14B Alpha"]'
VIDEO_JOB_TTL_FLOOR_SECONDS=600
VIDEO_REQUEST_LIFETIME_SECONDS=3600
```

`HORDE_ISOLATED=1` requires an explicit endpoint, bucket, and credentials. Startup fails if those are missing or if the endpoint is Haidra's public R2 account. Startup also fails if `POSTGRES_PASS` is empty or `changeme`.

Redis has no password in this stack. The Horde Redis client does not take one, so Redis stays reachable only on the compose network.

## Restrict the firewall

Allow SSH plus HTTP and HTTPS. Leave 7001, 7002, 5432, 6379, 9000, and 9001 closed.

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```

Use the equivalent rules if the VPS is filtered by a cloud security group instead of UFW.

## Start the stack

```bash
docker compose -f docker-compose.yaml -f docker-compose.vps-isolated.yaml up -d
```

Caddy obtains a certificate for `HORDE_DOMAIN` and proxies HTTPS on port 443 to the Horde. Postgres and Redis stay on the compose network because the overlay resets their published ports.

To run MinIO beside the Horde, set `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` in `.env`, then:

```bash
docker compose -f docker-compose.yaml -f docker-compose.vps-isolated.yaml --profile minio up -d
```

Create the bucket in MinIO before the first video job. Point `S3_ENDPOINT_URL` at `http://minio:9000` from the Horde container. MinIO ports 9000 and 9001 stay unpublished. Caddy proxies the S3 API at `https://horde.example.com/minio/` on the same HTTPS host. The MinIO console is not proxied.

Workers upload with the presigned URL returned by `/api/v2/generate/video/pop`, so that URL must be reachable from the worker. The Horde signs that URL for `S3_ENDPOINT_URL`. A remote RunPod worker cannot use `http://minio:9000`. Prefer Cloudflare R2 for workers that are not on this VPS. If those workers must use this MinIO, set `S3_ENDPOINT_URL` to `https://horde.example.com/minio` and `S3_ADDRESSING_STYLE=path` so the presigned URL is public; the Horde container must be able to reach that HTTPS URL.

## Verify only HTTPS is public

Render the merged Compose config and confirm that only Caddy publishes host ports:

```bash
docker compose -f docker-compose.yaml -f docker-compose.vps-isolated.yaml config
```

The `caddy` service should list `80` and `443`. `aihorde`, `aihorde_oai`, `postgres`, and `redis` should have no `published` ports. After `up -d`, check the host:

```bash
docker ps --format 'table {{.Names}}\t{{.Ports}}'
ss -tlnp
```

`docker ps` should show published ports only for `horde_caddy` (`80` and `443`). `ss -tlnp` should show listeners on 22, 80, and 443. Postgres, Redis, the Horde API, and MinIO should not appear as `0.0.0.0` listeners.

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
