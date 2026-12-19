"""Configuration loading for linxira-crash-watch.

Config lives at ``~/.config/linxira/crash-watch.toml`` (see the design draft,
section 12). Every field has a safe default so the daemon runs before the user
ever writes a config file.
"""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_WORKSPACE = "~/Linxira/debug"
DEFAULT_TIMEOUT = "6h"
DEFAULT_REPEAT_THRESHOLD = 3
DEFAULT_UNATTENDED_TOOLS = "read,grep,glob,lsp"
DEFAULT_UNATTENDED_SCHEDULE = "04:00"
DEFAULT_LOG_BEFORE = "15m"
DEFAULT_LOG_AFTER = "2m"
DEFAULT_ARCHIVE_AFTER = "30d"
CONFIG_RELATIVE = ".config/linxira/crash-watch.toml"

_DURATION_RE = re.compile(r"^\s*(?P<num>\d+)\s*(?P<unit>[smhd])\s*$")
_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def parse_duration(text: str) -> int:
    """Parse a compact duration such as ``6h``, ``30m`` or ``7d`` into seconds."""
    match = _DURATION_RE.match(str(text))
    if not match:
        raise ValueError(f"invalid duration: {text!r} (expected e.g. '6h', '30m', '7d')")
    return int(match.group("num")) * _UNITS[match.group("unit")]


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser()


def state_home() -> Path:
    """Runtime state (seen-crash ledger) — not part of the debug workspace."""
    return Path(os.environ.get("XDG_STATE_HOME", "~/.local/state")).expanduser()


def state_dir() -> Path:
    return state_home() / "linxira-crash-watch"


def default_config_path() -> Path:
    return config_home() / "linxira" / "crash-watch.toml"


@dataclass(frozen=True)
class LaneConfig:
    enabled: bool = False
    schedule: str = DEFAULT_UNATTENDED_SCHEDULE
    tools: str = DEFAULT_UNATTENDED_TOOLS


@dataclass(frozen=True)
class LogsConfig:
    before_seconds: int = 15 * 60
    after_seconds: int = 2 * 60


@dataclass(frozen=True)
class ArchiveConfig:
    enabled: bool = True
    after_seconds: int = 30 * 86400


@dataclass(frozen=True)
class Config:
    workspace_path: Path
    timeout_seconds: int = 6 * 3600
    repeat_threshold: int = DEFAULT_REPEAT_THRESHOLD
    driver_related_escalation: bool = True
    unattended: LaneConfig = LaneConfig()
    logs: LogsConfig = LogsConfig()
    archive: ArchiveConfig = ArchiveConfig()

    @property
    def timeout(self) -> str:
        return self.timeout_seconds

    @property
    def log_before_seconds(self) -> int:
        return self.logs.before_seconds

    @property
    def log_after_seconds(self) -> int:
        return self.logs.after_seconds

    @property
    def archive_enabled(self) -> bool:
        return self.archive.enabled

    @property
    def archive_after_seconds(self) -> int:
        return self.archive.after_seconds


def _as_bool(value: object, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    return default


def _duration_or_default(raw: object, default_text: str) -> int:
    try:
        return parse_duration(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return parse_duration(default_text)


def load_config(path: Path | None = None) -> Config:
    """Load config, falling back to defaults for any missing field or file."""
    path = path or default_config_path()
    data: dict = {}
    if path.is_file():
        data = tomllib.loads(path.read_text(encoding="utf-8"))

    workspace = data.get("workspace", {}) or {}
    triage = data.get("triage", {}) or {}
    escalate = data.get("escalate", {}) or {}
    lane = (data.get("lane", {}) or {}).get("unattended", {}) or {}
    logs = data.get("logs", {}) or {}
    archive = data.get("archive", {}) or {}

    timeout_seconds = _duration_or_default(triage.get("timeout", DEFAULT_TIMEOUT), DEFAULT_TIMEOUT)

    repeat_threshold = triage.get("repeat_threshold", DEFAULT_REPEAT_THRESHOLD)
    if not isinstance(repeat_threshold, int) or repeat_threshold < 1:
        repeat_threshold = DEFAULT_REPEAT_THRESHOLD

    log_before_seconds = _duration_or_default(logs.get("before", DEFAULT_LOG_BEFORE), DEFAULT_LOG_BEFORE)
    log_after_seconds = _duration_or_default(logs.get("after", DEFAULT_LOG_AFTER), DEFAULT_LOG_AFTER)
    archive_after_seconds = _duration_or_default(
        archive.get("after", DEFAULT_ARCHIVE_AFTER), DEFAULT_ARCHIVE_AFTER
    )

    return Config(
        workspace_path=Path(workspace.get("path", DEFAULT_WORKSPACE)).expanduser(),
        timeout_seconds=timeout_seconds,
        repeat_threshold=repeat_threshold,
        driver_related_escalation=_as_bool(escalate.get("driver_related"), True),
        unattended=LaneConfig(
            enabled=_as_bool(lane.get("enabled"), False),
            schedule=str(lane.get("schedule", DEFAULT_UNATTENDED_SCHEDULE)),
            tools=str(lane.get("tools", DEFAULT_UNATTENDED_TOOLS)),
        ),
        logs=LogsConfig(
            before_seconds=log_before_seconds,
            after_seconds=log_after_seconds,
        ),
        archive=ArchiveConfig(
            enabled=_as_bool(archive.get("enabled"), True),
            after_seconds=archive_after_seconds,
        ),
    )