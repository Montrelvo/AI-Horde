# SPDX-FileCopyrightText: 2026 Joseph Wilson
#
# SPDX-License-Identifier: AGPL-3.0-or-later

"""Startup checks for an isolated Horde."""

from __future__ import annotations

import os
from collections.abc import Mapping

PLACEHOLDER_POSTGRES_PASSWORDS: frozenset[str] = frozenset({"", "changeme"})
"""Postgres passwords that isolated mode refuses: empty and the published Compose placeholder."""


def horde_isolated_mode(environ: Mapping[str, str] | None = None) -> bool:
    """Return whether this process is an isolated Horde that must not use Haidra storage defaults."""
    env = os.environ if environ is None else environ
    return env.get("HORDE_ISOLATED", "").strip().lower() in {"1", "true", "yes", "on"}


def require_isolated_postgres_password(environ: Mapping[str, str] | None = None) -> None:
    """Refuse to start an isolated Horde that still uses an empty or placeholder Postgres password.

    Isolated mode is ``HORDE_ISOLATED``. SQLite deployments skip the check because they do not
    open Postgres. The Horde reads the password from ``POSTGRES_PASS``.

    Args:
        environ: Variables to read; the process environment by default.

    Raises:
        RuntimeError: Isolated mode is on, SQLite is off, and ``POSTGRES_PASS`` is empty or ``changeme``.
    """
    env = os.environ if environ is None else environ
    if not horde_isolated_mode(env):
        return
    if env.get("USE_SQLITE", "0") == "1":
        return
    password = env.get("POSTGRES_PASS", "").strip()
    if password in PLACEHOLDER_POSTGRES_PASSWORDS:
        raise RuntimeError(
            "Isolated Horde requires a unique POSTGRES_PASS. Refusing to start with an empty password or the placeholder 'changeme'.",
        )
