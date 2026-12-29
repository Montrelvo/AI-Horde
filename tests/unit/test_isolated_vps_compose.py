# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""The isolated VPS Compose overlay keeps internal services unpublished."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_COMPOSE = REPO_ROOT / "docker-compose.yaml"
ISOLATED_OVERLAY = REPO_ROOT / "docker-compose.vps-isolated.yaml"
CADDYFILE = REPO_ROOT / "deploy" / "Caddyfile"
INTERNAL_SERVICES = ("aihorde", "aihorde_oai", "postgres", "redis")
SILO_IMAGE = "pgsty/silo:RELEASE.2026-12-26T00-00-00Z"


class _ComposeLoader(yaml.SafeLoader):
    """SafeLoader that records Compose `!reset` so overlay ports can be asserted."""


def _construct_reset(loader: yaml.SafeLoader, node: yaml.Node) -> dict[str, Any]:
    if isinstance(node, yaml.SequenceNode):
        value: Any = loader.construct_sequence(node)
    elif isinstance(node, yaml.MappingNode):
        value = loader.construct_mapping(node)
    else:
        value = loader.construct_scalar(node)
    return {"__compose_reset__": value}


_ComposeLoader.add_constructor("!reset", _construct_reset)


def _load_compose(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        loaded = yaml.load(handle, Loader=_ComposeLoader)
    assert isinstance(loaded, dict)
    return loaded


def _is_reset(value: Any) -> bool:
    return isinstance(value, dict) and "__compose_reset__" in value


def _published_ports(service: dict[str, Any]) -> list[Any]:
    ports = service.get("ports")
    if ports is None or _is_reset(ports):
        return []
    return list(ports)


def test_isolated_overlay_resets_internal_published_ports() -> None:
    overlay = _load_compose(ISOLATED_OVERLAY)
    services = overlay["services"]
    for name in INTERNAL_SERVICES:
        ports = services[name]["ports"]
        assert _is_reset(ports), f"{name} must use ports: !reset so Compose drops the base publish list"
        assert ports["__compose_reset__"] == []
        assert _published_ports(services[name]) == []

    minio = services["minio"]
    assert "ports" not in minio
    assert minio.get("expose") == ["9000", "9001"]

    caddy_ports = services["caddy"]["ports"]
    assert caddy_ports == ["80:80", "443:443"]


def test_isolated_overlay_requires_unique_postgres_password() -> None:
    overlay_text = ISOLATED_OVERLAY.read_text(encoding="utf-8")
    overlay = _load_compose(ISOLATED_OVERLAY)
    postgres_password = overlay["services"]["postgres"]["environment"]["POSTGRES_PASSWORD"]
    assert postgres_password == "${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD}"
    assert "changeme" not in overlay_text

    horde_env = overlay["services"]["aihorde"]["environment"]
    assert "POSTGRES_PASS=${POSTGRES_PASSWORD:?set POSTGRES_PASSWORD}" in horde_env
    assert "HORDE_ISOLATED=1" in horde_env
    assert "MINIO_ROOT_USER=${MINIO_ROOT_USER:-}" in horde_env
    assert "MINIO_ROOT_PASSWORD=${MINIO_ROOT_PASSWORD:-}" in horde_env
    assert not any(item.startswith("AWS_ACCESS_KEY_ID=") for item in horde_env)
    overlay_text = ISOLATED_OVERLAY.read_text(encoding="utf-8")
    assert "MINIO_ROOT_USER:?" not in overlay_text
    assert "MINIO_ROOT_PASSWORD:?" not in overlay_text
    assert "MINIO_DOMAIN:?" not in overlay_text


def test_base_compose_still_publishes_development_ports() -> None:
    base = _load_compose(BASE_COMPOSE)
    services = base["services"]
    assert services["aihorde"]["ports"] == ["7001:7001"]
    assert services["aihorde_oai"]["ports"] == ["7002:7002"]
    assert services["postgres"]["ports"] == ["5432:5432"]
    assert services["redis"]["ports"] == ["6379:6379"]
    assert services["postgres"]["environment"]["POSTGRES_PASSWORD"] == "changeme"


def test_merged_isolated_publish_list_is_caddy_only() -> None:
    """Apply the overlay reset the same way Compose v2.24+ does: reset replaces the sequence."""
    base = _load_compose(BASE_COMPOSE)
    overlay = _load_compose(ISOLATED_OVERLAY)
    published: dict[str, list[Any]] = {}
    for name, service in base["services"].items():
        published[name] = list(service.get("ports") or [])
    for name, service in overlay["services"].items():
        if "ports" not in service:
            published.setdefault(name, [])
            continue
        ports = service["ports"]
        if _is_reset(ports):
            published[name] = list(ports["__compose_reset__"])
        else:
            published[name] = published.get(name, []) + list(ports)

    assert published["caddy"] == ["80:80", "443:443"]
    for name in INTERNAL_SERVICES:
        assert published[name] == []
    assert published.get("minio", []) == []


def test_minio_image_is_a_pinned_silo_release() -> None:
    overlay = _load_compose(ISOLATED_OVERLAY)
    minio = overlay["services"]["minio"]
    assert minio["image"] == SILO_IMAGE
    assert "minio/minio" not in ISOLATED_OVERLAY.read_text(encoding="utf-8")
    assert minio["command"] == ["server", "/data", "--console-address", ":9001"]
    assert minio["environment"]["MINIO_ROOT_USER"] == "${MINIO_ROOT_USER:-}"
    assert minio["environment"]["MINIO_ROOT_PASSWORD"] == "${MINIO_ROOT_PASSWORD:-}"


def test_caddy_serves_minio_on_a_dedicated_host_without_stripping_a_prefix() -> None:
    caddyfile = CADDYFILE.read_text(encoding="utf-8")
    overlay = _load_compose(ISOLATED_OVERLAY)
    caddy_env = overlay["services"]["caddy"]["environment"]

    assert "handle_path" not in caddyfile
    assert "/minio" not in caddyfile
    assert "{$MINIO_CADDY_SITE:http://127.0.0.1}" in caddyfile
    assert "reverse_proxy minio:9000" in caddyfile
    assert "header_up Host {host}" in caddyfile
    assert "MINIO_CADDY_SITE=${MINIO_DOMAIN:-http://127.0.0.1}" in caddy_env
    aliases = overlay["services"]["caddy"]["networks"]["aihorde_network"]["aliases"]
    assert aliases == ["${MINIO_DOMAIN:-minio.localhost}"]
