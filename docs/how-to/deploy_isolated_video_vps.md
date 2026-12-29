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

<!-- BEGIN GENERATED: topics (gen_doc_index.py) -->
Topics: [operations](../topics.md#operations)
<!-- END GENERATED: topics -->

This stack is a private Horde for video generation. It is separate from `aihorde.net`. Image, text, and interrogation routes keep their existing behaviour. Video jobs use `/api/v2/generate/video/*` and the local model allowlist, which defaults to `Wan 2.1 14B Alpha`.

Workers such as ComfyUI-Horde-Bridge and RunPod pods need a public HTTPS URL on port 443. Object storage is Cloudflare R2 or MinIO. Isolated mode never falls back to Haidra's R2 buckets.

The isolated overlay publishes only Caddy on ports 80 and 443. The Horde, chat front, Postgres, Redis, and MinIO stay on the compose network.

## Choose Cloudflare R2 or MinIO

Both options speak the S3 API. The Horde stores video objects, returns a SigV4 presigned PUT URL from `/api/v2/generate/video/pop`, and later reads the object back. After this stack is configured, either store can serve remote workers.

| | Cloudflare R2 | MinIO on this VPS |
| --- | --- | --- |
| Where the bytes live | Cloudflare's managed object storage | A disk volume on this VPS |
| Public HTTPS for workers | The R2 endpoint, or a public bucket hostname | A second DNS name such as `s3.horde.example.com`, proxied by Caddy |
| Extra host ports | None | None. Ports 9000 and 9001 stay unpublished |
| What you operate | Bucket, API token, and public access or custom domain | Disk, backups, credentials, DNS, and the Silo/MinIO process |
| Cost | Cloudflare storage and egress | VPS disk and your own operations time |
| Fit | Remote RunPod workers, less to run yourself | Data stays on the VPS, no Cloudflare account |

Use R2 if you want a managed HTTPS endpoint and do not want to run object storage. Use MinIO if the video objects must stay on this machine. The rest of this guide has a full path for each choice.

The MinIO service uses [PGSTY Silo](https://silo.pgsty.com/), a maintained AGPL fork of MinIO. Upstream MinIO stopped publishing community Docker images in October 2025 and archived the project in February 2026, so `minio/minio` is no longer a reliable pull. Silo keeps the S3 API, `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD`, and the `server /data` command. The Compose service is still named `minio`.

## What you need

- A VPS with Docker and a DNS name pointing at it
- Docker Compose v2.24 or later (`ports: !reset` is required to drop the base file's published ports)
- Host firewall rules that allow inbound 22, 80, and 443 only
- Either a Cloudflare R2 bucket or the optional MinIO service
- An `.env_docker` file copied from `.env_template`
- An untracked Compose `.env` file for `HORDE_DOMAIN`, `POSTGRES_PASSWORD`, and optional MinIO settings

Do not commit `.env`, `.env_docker`, or real passwords.

## Shared Compose secrets

Create the Compose `.env` in the repository root. Compose reads this file for interpolation. Use a unique Postgres password; isolated mode refuses `changeme`.

```bash
# .env  (Compose interpolation; do not commit)
HORDE_DOMAIN="horde.example.com"
POSTGRES_PASSWORD="replace-with-a-long-unique-secret"
```

Set these shared values in `.env_docker`. The overlay sets `POSTGRES_PASS` from `POSTGRES_PASSWORD`, so the Horde and Postgres use the same value even if `.env_docker` still has the template placeholder.

```bash
HORDE_ISOLATED=1
HORDE_URL="https://horde.example.com"
HORDE_DOMAIN="horde.example.com"
USE_SQLITE=0
REDIS_IP="redis"
REDIS_SERVERS='["redis"]'
POSTGRES_URL="postgres/postgres"
POSTGRES_USER="postgres"

HORDE_VIDEO_MODELS='["Wan 2.1 14B Alpha"]'
VIDEO_JOB_TTL_FLOOR_SECONDS=600
VIDEO_REQUEST_LIFETIME_SECONDS=3600
```

`HORDE_ISOLATED=1` requires an explicit endpoint, bucket, and credentials. Startup fails if those are missing or if the endpoint is Haidra's public R2 account. Startup also fails if `POSTGRES_PASS` is empty or `changeme`.

Redis has no password in this stack. The Horde Redis client does not take one, so Redis stays reachable only on the compose network.

## Restrict the firewall

Allow SSH plus HTTP and HTTPS. Leave 7001, 7002, 5432, 6379, 9000, and 9001 closed. MinIO's public S3 API uses the same 80 and 443 that Caddy already publishes.

```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw enable
```

Use the equivalent rules if the VPS is filtered by a cloud security group instead of UFW.

## Path A: Cloudflare R2

Point `HORDE_DOMAIN` at the VPS. Create an R2 bucket and an API token that can read and write that bucket. Put the R2 values in `.env_docker`:

```bash
S3_ENDPOINT_URL="https://<accountid>.r2.cloudflarestorage.com"
S3_BUCKET="horde-video"
AWS_ACCESS_KEY_ID="replace-with-the-r2-access-key-id"
AWS_SECRET_ACCESS_KEY="replace-with-the-r2-secret-access-key"
AWS_DEFAULT_REGION="auto"
R2_PUBLIC_BASE_URL="https://<public-bucket-host>"
```

Leave `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`, and `MINIO_DOMAIN` unset. Leave `S3_PUBLIC_ENDPOINT_URL` unset so signing stays on the R2 endpoint.

Start the stack:

```bash
docker compose -f docker-compose.yaml -f docker-compose.vps-isolated.yaml up -d
```

Caddy obtains a certificate for `HORDE_DOMAIN` and proxies HTTPS on port 443 to the Horde. Postgres and Redis stay on the compose network because the overlay resets their published ports.

Workers upload with the presigned URL returned by `/api/v2/generate/video/pop`. That URL is signed for the R2 endpoint, which remote workers can already reach. If `R2_PUBLIC_BASE_URL` is set, video status returns that public download URL. If it is unset, status returns a presigned GET URL.

## Path B: MinIO on this VPS

Create two DNS names that point at the VPS:

- `horde.example.com` for the Horde API
- `s3.horde.example.com` for the MinIO S3 API

Add the MinIO values to the Compose `.env`:

```bash
# .env  (Compose interpolation; do not commit)
HORDE_DOMAIN="horde.example.com"
POSTGRES_PASSWORD="replace-with-a-long-unique-secret"
MINIO_DOMAIN="s3.horde.example.com"
MINIO_ROOT_USER="horde"
MINIO_ROOT_PASSWORD="replace-with-a-long-secret"
```

Put the matching storage values in `.env_docker`. Use the same MinIO root user and password as literal strings. Do not write `${MINIO_ROOT_USER}` unless those variables are present in the Horde container. The overlay copies `MINIO_ROOT_USER` and `MINIO_ROOT_PASSWORD` into the Horde, and isolated mode accepts them when the AWS keys are empty, but literal `.env_docker` values are the reliable path.

```bash
# Horde I/O stays on the compose network.
S3_ENDPOINT_URL="http://minio:9000"
S3_BUCKET="horde-video"
AWS_ACCESS_KEY_ID="horde"
AWS_SECRET_ACCESS_KEY="replace-with-a-long-secret"
AWS_DEFAULT_REGION="us-east-1"
S3_ADDRESSING_STYLE="path"
# Workers and browsers use this public host. Presigned URLs are signed for it.
S3_PUBLIC_ENDPOINT_URL="https://s3.horde.example.com"
# Optional public download base. Path-style URLs include the bucket name.
# Leave this unset to return a presigned GET on S3_PUBLIC_ENDPOINT_URL instead.
# R2_PUBLIC_BASE_URL="https://s3.horde.example.com/horde-video"
```

`S3_ENDPOINT_URL` is the internal address the Horde uses for `put_object` and `get_object`. `S3_PUBLIC_ENDPOINT_URL` is the host Caddy serves on 443. The Horde signs upload and download URLs for that public host, with path addressing and no `/minio` prefix. Caddy proxies `s3.horde.example.com` to `minio:9000` and keeps the original Host and path, so MinIO can verify the signature.

Start MinIO with the Horde:

```bash
docker compose -f docker-compose.yaml -f docker-compose.vps-isolated.yaml --profile minio up -d
```

Create the bucket before the first video job. The Silo image includes `mc`:

```bash
docker compose -f docker-compose.yaml -f docker-compose.vps-isolated.yaml --profile minio exec minio \
  mc alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"
docker compose -f docker-compose.yaml -f docker-compose.vps-isolated.yaml --profile minio exec minio \
  mc mb --ignore-existing local/horde-video
```

If the shell running `docker compose exec` does not have those variables, substitute the same literal user and password from `.env`.

MinIO ports 9000 and 9001 stay unpublished. Caddy obtains a certificate for `MINIO_DOMAIN` as well as `HORDE_DOMAIN`. The MinIO console is not proxied. From the Horde container, `http://minio:9000` is reachable on the compose network, so server-side uploads do not need to hairpin through the public HTTPS name.

A remote RunPod worker cannot use `http://minio:9000`. It uses the presigned URL, which must be `https://s3.horde.example.com/...`.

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

For MinIO, also confirm that `https://s3.horde.example.com` answers on 443 and that 9000 is still closed.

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
