"""Debug workspace manager.

The workspace (default ``~/Linxira/debug``) is a git repository holding only
text: crash events, backtraces, notes, and patches. It is the sole contract
between the watcher and the agent — no socket, no HTTP, offline-safe.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from dataclasses import dataclass
from datetime import timedelta, timezone
from pathlib import Path

from .events import (
    STATE_IGNORED,
    STATE_INVESTIGATED,
    CrashEvent,
    EventStore,
    iso,
    parse_time,
    utcnow,
)

GITIGNORE = """\
# Raw core dumps never enter the workspace — they stay in systemd-coredump's
# store and are referenced by dumpRef. Only text evidence is committed.
*.core
core.*
*.zst
*.dmp
*.tar
*.tar.*

# The built-in crash-diagnosis skill is materialized tooling, not crash evidence.
.agents/skills/

# Agent session transcripts are tool state, not crash evidence.
.zeta/sessions/
"""

# The built-in diagnose-crash skill ships inside the package; the workspace
# manager materializes it under the standard agent path on first creation.
SKILL_NAME = "diagnose-crash"
SKILL_SOURCE = Path(__file__).parent / "skills" / SKILL_NAME / "SKILL.md"
# Bundled skill revisions that may be replaced on the next workspace ensure.
# A workspace whose built-in skill is still byte-identical to an older bundled
# revision gets the archive/log-aware revision; any local edit is preserved.
# Normalize CRLF before hashing so Windows checkouts match the same revision.
LEGACY_SKILL_HASHES = (
    "fee3dc6e3aeecc7cb4802983813b9b58a411b9e74bd32b79c1f99b05bac96498",
)

INDEX_HEADER = """\
# Linxira debug workspace

Text-only crash evidence for agent-assisted diagnosis. Raw core dumps are never
stored here; each event keeps a `dumpRef` into systemd-coredump's own store.

"""

# How long a previous Pin keeps future crashes of the same program de-duplicated.
DEDUPE_WINDOW = timedelta(hours=24)

ARCHIVE_DIR = "archive"
TERMINAL_STATES = (STATE_IGNORED, STATE_INVESTIGATED)

NOTES_TEMPLATE = """\
---
tags: []
status: open
---

# Notes

Update `tags`, facts, evidence paths/tags, and the cause/fix recommendation here.
When the event is resolved, update `status: resolved` and run
`linxira-crash resolve <id>`; closed batches are moved under
`archive/<YYYY-MM>/` by the archive mechanism.
"""

_FRONTMATTER_RE = re.compile(
    r"\A---[ \t]*\r?\n(?P<body>.*?)\r?\n---[ \t]*(?:\r?\n|\Z)",
    re.DOTALL,
)


def _yaml_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return value


def parse_notes_frontmatter(text: str) -> dict:
    """Parse the small YAML frontmatter used by batch ``notes.md`` files.

    Supports ``tags: []``, ``tags: [a, b]``, a block ``tags:`` list, and scalar
    keys such as ``status: open``. Files without frontmatter yield ``{}`` and
    are left untouched by the archive code.
    """
    match = _FRONTMATTER_RE.match((text or "").lstrip("\ufeff"))
    if not match:
        return {}
    result: dict = {}
    current_key: str | None = None
    for raw_line in match.group("body").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("- ") and current_key == "tags":
            result.setdefault("tags", []).append(_yaml_scalar(line[2:]))
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        current_key = key
        if key == "tags":
            if value.startswith("[") and value.endswith("]"):
                inner = value[1:-1].strip()
                result["tags"] = (
                    [_yaml_scalar(part) for part in inner.split(",") if part.strip()]
                    if inner
                    else []
                )
            elif value:
                result["tags"] = [_yaml_scalar(value)]
            else:
                result["tags"] = []
        else:
            result[key] = _yaml_scalar(value)
    return result


@dataclass
class ArchiveMove:
    """One closed batch moved (or planned to move) into ``archive/``."""

    batch: str
    source: Path
    destination: Path
    event_ids: list[str]
    moved: bool = False


@dataclass
class Workspace:
    path: Path
    store: EventStore

    def __init__(self, path: Path):
        self.path = Path(path)
        self.store = EventStore(self.path)

    # -- lifecycle ---------------------------------------------------------
    def ensure(self) -> "Workspace":
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / "batches").mkdir(exist_ok=True)
        (self.path / ARCHIVE_DIR).mkdir(exist_ok=True)
        gitignore = self.path / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(GITIGNORE, encoding="utf-8")
        if not (self.path / "backlog.json").exists():
            self._write_backlog({"items": []})
        if not (self.path / "mute.json").exists():
            self._write_json(self.path / "mute.json", {"programs": []})
        self._materialize_skill()
        self._git_init()
        self.write_index()
        self.write_archive_index()
        return self

    def is_initialized(self) -> bool:
        return (self.path / ".git").exists() and (self.path / "backlog.json").exists()

    def _git_init(self) -> None:
        if (self.path / ".git").exists():
            return
        try:
            subprocess.run(
                ["git", "init", "-q", str(self.path)],
                check=False,
                capture_output=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError):
            pass

    def _materialize_skill(self) -> None:
        """Write the built-in crash-diagnosis skill under the standard agent path.

        Zero-install: crash-watch ships ``diagnose-crash``, so any agent opening
        the workspace discovers it under ``.agents/skills/``. System-wide skills
        (e.g. ``linxira-config``) stay in ``/usr/share/linxira/agent/skills`` and
        are not copied into the crash workspace. Existing content is preserved;
        only an unmodified older bundled revision is refreshed so existing
        workspaces receive the log/archive-aware skill.
        """
        self._materialize_one(SKILL_NAME, SKILL_SOURCE)

    def _materialize_one(self, name: str, source: Path) -> None:
        target = self.path / ".agents" / "skills" / name / "SKILL.md"
        if target.exists():
            try:
                current = target.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return
            normalized = current.replace("\r\n", "\n")
            digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
            if digest not in LEGACY_SKILL_HASHES:
                return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")

    # -- backlog -----------------------------------------------------------
    def _write_json(self, path: Path, payload: dict) -> None:
        path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def _write_backlog(self, payload: dict) -> None:
        self._write_json(self.path / "backlog.json", payload)

    def backlog(self) -> dict:
        path = self.path / "backlog.json"
        if not path.is_file():
            return {"items": []}
        return json.loads(path.read_text(encoding="utf-8"))

    def backlog_items(self) -> list[dict]:
        return list(self.backlog().get("items", []))

    def pin_to_backlog(self, event: CrashEvent) -> None:
        payload = self.backlog()
        items = [item for item in payload.get("items", []) if item.get("id") != event.id]
        items.append(
            {
                "id": event.id,
                "exe": event.exe,
                "pkg": event.pkg,
                "severity": event.severity,
                "reason": event.triage_reason,
                "time": event.time,
                "dumpRef": event.dump_ref,
            }
        )
        payload["items"] = sorted(items, key=lambda item: item.get("time", ""))
        self._write_backlog(payload)

    def remove_from_backlog(self, event_id: str) -> None:
        payload = self.backlog()
        payload["items"] = [item for item in payload.get("items", []) if item.get("id") != event_id]
        self._write_backlog(payload)

    def backlog_has_exe(
        self,
        exe: str,
        within: timedelta | None = None,
        now=None,
    ) -> bool:
        """True when ``exe`` is already in the backlog (optionally recently)."""
        now = now or utcnow()
        for item in self.backlog_items():
            if item.get("exe") != exe:
                continue
            if within is None:
                return True
            try:
                when = parse_time(item.get("time", ""))
            except (ValueError, TypeError):
                return True
            if now - when <= within:
                return True
        return False

    # -- mute list ---------------------------------------------------------
    def mute_list(self) -> list[str]:
        path = self.path / "mute.json"
        if not path.is_file():
            return []
        return list(json.loads(path.read_text(encoding="utf-8")).get("programs", []))

    def is_muted(self, exe: str) -> bool:
        name = Path(exe).name
        muted = self.mute_list()
        return name in muted or exe in muted

    def add_mute(self, program: str) -> list[str]:
        programs = self.mute_list()
        if program not in programs:
            programs.append(program)
            self._write_json(self.path / "mute.json", {"programs": sorted(programs)})
        return self.mute_list()

    def remove_mute(self, program: str) -> list[str]:
        programs = [p for p in self.mute_list() if p != program]
        self._write_json(self.path / "mute.json", {"programs": sorted(programs)})
        return self.mute_list()

    # -- repeat counting ---------------------------------------------------
    def repeat_count(self, exe: str, window: timedelta = timedelta(days=7), now=None) -> int:
        now = now or utcnow()
        count = 0
        for event in self.store.iter_events():
            if event.exe != exe:
                continue
            try:
                when = parse_time(event.time)
            except (ValueError, TypeError):
                continue
            if timedelta(0) <= (now - when) <= window:
                count += 1
        return count + 1  # include the current crash

    # -- index -------------------------------------------------------------
    def write_index(self) -> Path:
        pending: list[CrashEvent] = []
        for event in self.store.iter_events():
            if event.triage_state == "pending":
                pending.append(event)
        lines = [INDEX_HEADER]
        lines.append("## Backlog (pinned)\n")
        items = self.backlog_items()
        if not items:
            lines.append("_empty_\n")
        for item in items:
            lines.append(f"- `{item.get('id')}` {item.get('exe')} ({item.get('severity')}) — {item.get('reason')}")
        lines.append("")
        lines.append("## Pending\n")
        if not pending:
            lines.append("_empty_\n")
        for event in pending:
            lines.append(f"- `{event.id}` {event.exe} ({event.severity}) at {event.time}")
        lines.append("")
        lines.append("## Archive\n")
        archived = len(self._archive_batch_dirs())
        lines.append(
            f"Closed batches are moved to `archive/<YYYY-MM>/` after retention; "
            f"see `archive/INDEX.md` ({archived} archived).\n"
        )
        index = self.path / "INDEX.md"
        index.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return index

    # -- batch helper ------------------------------------------------------
    def batch_dir_for(self, event: CrashEvent) -> Path:
        date_str = parse_time(event.time).strftime("%Y-%m-%d")
        return self.store.batch_dir(date_str, Path(event.exe).name or "crash")

    def notes_path_for(self, event: CrashEvent) -> Path:
        return self.batch_dir_for(event) / "notes.md"

    def ensure_notes_template(self, batch_dir: Path) -> Path:
        """Create ``notes.md`` with YAML frontmatter once; never overwrite."""
        path = Path(batch_dir) / "notes.md"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(NOTES_TEMPLATE, encoding="utf-8")
        return path

    def note_marker(self, event: CrashEvent) -> str:
        """A stable, timestamped marker used in notes/agent prompts."""
        return f"{event.id} @ {iso(utcnow())}"

    # -- archive -----------------------------------------------------------
    @property
    def archive_dir(self) -> Path:
        return self.path / ARCHIVE_DIR

    def _archive_batch_dirs(self) -> list[Path]:
        root = self.archive_dir
        if not root.is_dir():
            return []
        return sorted(path for path in root.glob("*/*") if path.is_dir())

    def _read_batch_events(self, batch_dir: Path) -> list[tuple[CrashEvent, Path]] | None:
        """Read all events in a batch; ``None`` if any file is unreadable/corrupt."""
        event_dir = batch_dir / "events"
        if not event_dir.is_dir():
            return []
        events: list[tuple[CrashEvent, Path]] = []
        for path in sorted(event_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                events.append((CrashEvent.from_dict(data), path))
            except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                return None
        return events

    def _rewrite_archived_log_paths(self, batch_dir: Path, month: str) -> None:
        """Rewrite ``logs[].path`` from ``batches/...`` to ``archive/<month>/...``."""
        for event_path in sorted((batch_dir / "events").glob("*.json")):
            try:
                data = json.loads(event_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            logs = data.get("logs")
            if not isinstance(logs, list):
                continue
            changed = False
            for entry in logs:
                if not isinstance(entry, dict):
                    continue
                rel = entry.get("path")
                if isinstance(rel, str) and rel.startswith("batches/"):
                    entry["path"] = f"{ARCHIVE_DIR}/{month}/" + rel[len("batches/") :]
                    changed = True
            if changed:
                event_path.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )

    def archive_closed(
        self,
        older_than_seconds: int,
        now=None,
        dry_run: bool = False,
    ) -> list[ArchiveMove]:
        """Move closed, old, non-backlog batches under ``archive/<YYYY-MM>/``.

        A batch is eligible when it has at least one event, every event is in a
        terminal state (``ignored`` or ``investigated``), no event id is in
        ``backlog.json``, and its newest event time is older than the cutoff.
        Existing evidence is never deleted; log paths in moved event JSON are
        rewritten to the archive location and ``archive/INDEX.md`` is refreshed.
        """
        now = now or utcnow()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        cutoff = now - timedelta(seconds=max(0, int(older_than_seconds)))
        backlog_ids = {
            str(item.get("id"))
            for item in self.backlog_items()
            if item.get("id") is not None
        }
        moves: list[ArchiveMove] = []
        batches_dir = self.path / "batches"
        if not batches_dir.is_dir():
            return moves
        month = now.strftime("%Y-%m")
        for batch_dir in sorted(p for p in batches_dir.iterdir() if p.is_dir()):
            events = self._read_batch_events(batch_dir)
            if not events:
                continue
            if any(event.id in backlog_ids for event, _ in events):
                continue
            if not all(event.triage_state in TERMINAL_STATES for event, _ in events):
                continue
            newest = None
            for event, _ in events:
                try:
                    when = parse_time(event.time)
                except (ValueError, TypeError):
                    newest = None
                    break
                if newest is None or when > newest:
                    newest = when
            if newest is None or newest >= cutoff:
                continue
            destination = self.archive_dir / month / batch_dir.name
            if destination.exists():
                continue
            move = ArchiveMove(
                batch=batch_dir.name,
                source=batch_dir,
                destination=destination,
                event_ids=[event.id for event, _ in events],
            )
            if dry_run:
                moves.append(move)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(batch_dir), str(destination))
            self._rewrite_archived_log_paths(destination, month)
            move.moved = True
            moves.append(move)
        if moves and not dry_run:
            self.write_archive_index()
            self.write_index()
        return moves

    def write_archive_index(self) -> Path:
        """Rebuild ``archive/INDEX.md`` from archived batches and their notes."""
        lines = [
            "# Linxira crash archive",
            "",
            "Closed batches moved out of `batches/` by the archive mechanism.",
            "Logs, notes, and backtraces are preserved; tags stay meaningful for retrieval.",
            "",
        ]
        batch_dirs = self._archive_batch_dirs()
        if not batch_dirs:
            lines.append("_empty_")
            lines.append("")
        for batch_dir in batch_dirs:
            rel_batch = batch_dir.relative_to(self.path).as_posix()
            events = self._read_batch_events(batch_dir) or []
            event_parts: list[str] = []
            all_tags: list[str] = []
            log_lines: list[str] = []
            for event, _ in events:
                name = Path(event.exe).name or event.exe
                event_parts.append(
                    f"`{event.id}` ({name}, {event.severity}, {event.triage_state})"
                )
                for entry in event.logs:
                    if not isinstance(entry, dict):
                        continue
                    tags = [str(tag) for tag in (entry.get("tags") or [])]
                    for tag in tags:
                        if tag not in all_tags:
                            all_tags.append(tag)
                    source = entry.get("source", "")
                    path = entry.get("path", "")
                    log_lines.append(
                        f"- `{path}` ({source}; tags: {', '.join(tags) if tags else '_none_'})"
                    )
            notes_path = batch_dir / "notes.md"
            notes_tags: list[str] = []
            notes_status = None
            if notes_path.is_file():
                try:
                    meta = parse_notes_frontmatter(
                        notes_path.read_text(encoding="utf-8", errors="replace")
                    )
                except OSError:
                    meta = {}
                notes_tags = [str(tag) for tag in meta.get("tags", []) if str(tag).strip()]
                notes_status = meta.get("status")
                for tag in notes_tags:
                    if tag not in all_tags:
                        all_tags.append(tag)
            lines.append(f"## `{rel_batch}`")
            lines.append(f"- path: `{rel_batch}`")
            lines.append(
                f"- events: {', '.join(event_parts) if event_parts else '_none_'}"
            )
            if notes_status:
                lines.append(f"- notes status: {notes_status}")
            lines.append(
                f"- tags: {', '.join(all_tags) if all_tags else '_none_'}"
            )
            if notes_tags:
                lines.append(f"- notes tags: {', '.join(notes_tags)}")
            if log_lines:
                lines.append("- logs:")
                lines.extend(f"  {line}" for line in log_lines)
            else:
                lines.append("- logs: _none_")
            lines.append("")
        index = self.archive_dir / "INDEX.md"
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return index