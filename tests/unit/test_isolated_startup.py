# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Isolated-mode startup refuses a placeholder or empty Postgres password."""

from __future__ import annotations

import pytest

from horde.isolated import require_isolated_postgres_password

pytestmark = pytest.mark.unit


def test_non_isolated_mode_allows_placeholder_password() -> None:
    require_isolated_postgres_password({"POSTGRES_PASS": "changeme"})


def test_isolated_sqlite_skips_postgres_password_check() -> None:
    require_isolated_postgres_password(
        {"HORDE_ISOLATED": "1", "USE_SQLITE": "1", "POSTGRES_PASS": "changeme"},
    )


@pytest.mark.parametrize("password", ["", "   ", "changeme"])
def test_isolated_mode_refuses_placeholder_or_empty_password(password: str) -> None:
    with pytest.raises(RuntimeError, match="unique POSTGRES_PASS"):
        require_isolated_postgres_password({"HORDE_ISOLATED": "1", "POSTGRES_PASS": password})


def test_isolated_mode_refuses_missing_password() -> None:
    with pytest.raises(RuntimeError, match="unique POSTGRES_PASS"):
        require_isolated_postgres_password({"HORDE_ISOLATED": "true"})


def test_isolated_mode_accepts_unique_password() -> None:
    require_isolated_postgres_password({"HORDE_ISOLATED": "yes", "POSTGRES_PASS": "unique-db-secret"})
