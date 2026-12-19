"""Launch commands outside the crash-watch service unit.

The crash-watch user service runs hardened (no network, read-only system paths,
``RestrictAddressFamilies=AF_UNIX``, ...). Any child it spawns inherits those
restrictions, so an interactive agent must be started by the systemd user
manager as a transient unit instead.

A transient *service* (not ``--scope``) is deliberate: a scope stays inside the
caller's mount/namespace restrictions, while a service is started by the user
manager outside them. When ``systemd-run`` is unavailable the plain argv is
returned so local/test environments still work.
"""
from __future__ import annotations

import os
import shutil
from collections.abc import Mapping, Sequence

# Environment variables needed to attach to the user's graphical session.
SESSION_ENV_KEYS = (
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XAUTHORITY",
    "DBUS_SESSION_BUS_ADDRESS",
    "XDG_RUNTIME_DIR",
    "XDG_CURRENT_DESKTOP",
    "XDG_SESSION_TYPE",
    "XDG_SESSION_DESKTOP",
    "HOME",
    "USER",
    "LOGNAME",
    "PATH",
    "XDG_DATA_HOME",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_STATE_HOME",
)


def session_env(env: Mapping[str, str] | None = None) -> list[tuple[str, str]]:
    """Return the whitelisted session environment entries with non-empty values."""
    source = os.environ if env is None else env
    pairs: list[tuple[str, str]] = []
    for key in SESSION_ENV_KEYS:
        value = source.get(key)
        if value:
            pairs.append((key, value))
    return pairs


def build_launch_argv(
    argv: Sequence[str],
    env: Mapping[str, str] | None = None,
    systemd_run: str | None = None,
) -> list[str]:
    """Wrap ``argv`` in a transient systemd user service when possible.

    ``systemd_run`` accepts an explicit path for tests; it defaults to
    ``shutil.which("systemd-run")``. Without ``systemd-run`` the original
    argv is returned unchanged.
    """
    tool = systemd_run if systemd_run is not None else shutil.which("systemd-run")
    if not tool:
        return list(argv)
    setenv = [f"--setenv={key}={value}" for key, value in session_env(env)]
    return [tool, "--user", "--quiet", "--collect", *setenv, "--", *argv]
