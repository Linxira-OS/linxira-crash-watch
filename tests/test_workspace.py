from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from linxira_crash_watch import workspace as workspace_mod
from linxira_crash_watch.events import (
    STATE_IGNORED,
    STATE_INVESTIGATED,
    STATE_PENDING,
    CrashEvent,
    iso,
    utcnow,
)
from linxira_crash_watch.workspace import DEDUPE_WINDOW, Workspace, parse_notes_frontmatter


def make_event(event_id: str, exe: str = "/usr/bin/foo", when=None) -> CrashEvent:
    return CrashEvent(
        id=event_id,
        time=iso(when or utcnow()),
        exe=exe,
        pkg="foo",
        pkg_repo="extra",
        severity="S2",
    )


def test_ensure_creates_repo_files(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    assert (tmp_path / ".gitignore").is_file()
    assert ".zeta/sessions/" in (tmp_path / ".gitignore").read_text(encoding="utf-8")
    assert (tmp_path / "backlog.json").is_file()
    assert (tmp_path / "mute.json").is_file()
    assert (tmp_path / "INDEX.md").is_file()
    assert ws.is_initialized()


def test_backlog_pin_and_remove(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    event = make_event("e-2026-10-10-0001")
    ws.pin_to_backlog(event)
    assert [item["id"] for item in ws.backlog_items()] == ["e-2026-10-10-0001"]
    assert ws.backlog_has_exe("/usr/bin/foo")
    ws.remove_from_backlog("e-2026-10-10-0001")
    assert ws.backlog_items() == []


def test_backlog_window(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    old = make_event("e-0001", when=utcnow() - timedelta(days=2))
    ws.pin_to_backlog(old)
    assert ws.backlog_has_exe("/usr/bin/foo")
    assert not ws.backlog_has_exe("/usr/bin/foo", within=DEDUPE_WINDOW)


def test_mute_roundtrip(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    assert ws.mute_list() == []
    ws.add_mute("foo")
    assert ws.is_muted("/usr/bin/foo")
    assert ws.mute_list() == ["foo"]
    ws.remove_mute("foo")
    assert ws.mute_list() == []


def test_repeat_count_includes_current(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    ws.store.save(make_event("e-0001"))
    ws.store.save(make_event("e-0002"))
    assert ws.repeat_count("/usr/bin/foo") == 3  # 2 stored + current
    assert ws.repeat_count("/usr/bin/other") == 1


def test_write_index_lists_pending(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    ws.store.save(make_event("e-0001"))
    index = ws.write_index().read_text(encoding="utf-8")
    assert "e-0001" in index
    assert "Pending" in index


def test_ensure_materializes_builtin_skill(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    skill = tmp_path / ".agents" / "skills" / "diagnose-crash" / "SKILL.md"
    assert skill.is_file()
    assert "name: diagnose-crash" in skill.read_text(encoding="utf-8")
    assert ".agents/skills/" in (tmp_path / ".gitignore").read_text(encoding="utf-8")
    # Materialization happens on first creation only; local edits are preserved.
    skill.write_text("# local edit\n", encoding="utf-8")
    ws.ensure()
    assert skill.read_text(encoding="utf-8") == "# local edit\n"


def test_ensure_refreshes_unmodified_legacy_builtin_skill(tmp_path: Path, monkeypatch):
    import hashlib
    from linxira_crash_watch import workspace as workspace_mod

    legacy = "# old bundled diagnose-crash skill\n"
    target = tmp_path / ".agents" / "skills" / "diagnose-crash" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text(legacy, encoding="utf-8")
    monkeypatch.setattr(
        workspace_mod,
        "LEGACY_SKILL_HASHES",
        (hashlib.sha256(legacy.encode("utf-8")).hexdigest(),),
    )
    Workspace(tmp_path).ensure()
    refreshed = target.read_text(encoding="utf-8")
    assert "日志" in refreshed or "logs[]" in refreshed
    assert "archive" in refreshed

def test_workspace_contains_only_crash_skills(tmp_path: Path, monkeypatch):
    """System skills stay system-wide; the crash workspace copies none of them."""
    assert not hasattr(workspace_mod, "SYSTEM_SKILLS_DIR")
    assert not hasattr(workspace_mod, "CONFIG_SKILL_NAME")

    # Simulate an installed system skill dir; nothing should be picked from it.
    fake_system = tmp_path / "system-skills"
    (fake_system / "linxira-config").mkdir(parents=True)
    (fake_system / "linxira-config" / "SKILL.md").write_text(
        "name: linxira-config\n", encoding="utf-8"
    )
    monkeypatch.setattr(workspace_mod, "SYSTEM_SKILLS_DIR", fake_system, raising=False)
    monkeypatch.setattr(workspace_mod, "CONFIG_SKILL_NAME", "linxira-config", raising=False)

    ws_root = tmp_path / "ws"
    Workspace(ws_root).ensure()

    skills = ws_root / ".agents" / "skills"
    assert (skills / "diagnose-crash" / "SKILL.md").is_file()
    assert not (skills / "linxira-config").exists()
    assert sorted(p.name for p in skills.iterdir()) == ["diagnose-crash"]


def test_ensure_creates_archive_and_notes_template(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    assert (tmp_path / "archive" / "INDEX.md").is_file()
    index = (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    assert "archive/INDEX.md" in index

    event = make_event("e-notes-1", when=datetime(2026, 10, 10, 12, 31, 2, tzinfo=timezone.utc))
    batch_dir = ws.batch_dir_for(event)
    notes = ws.ensure_notes_template(batch_dir)
    content = notes.read_text(encoding="utf-8")
    assert content.startswith("---\n")
    assert "tags: []" in content
    assert "status: open" in content

    # Existing notes (with or without frontmatter) are never overwritten.
    notes.write_text("legacy notes without frontmatter\n", encoding="utf-8")
    ws.ensure_notes_template(batch_dir)
    assert notes.read_text(encoding="utf-8") == "legacy notes without frontmatter\n"


def test_parse_notes_frontmatter():
    assert parse_notes_frontmatter("plain notes") == {}
    meta = parse_notes_frontmatter(
        "---\ntags: [journal, exe:foo, \"shared cause\"]\nstatus: resolved\n---\nbody\n"
    )
    assert meta["tags"] == ["journal", "exe:foo", "shared cause"]
    assert meta["status"] == "resolved"
    block = parse_notes_frontmatter("---\ntags:\n  - pacman\n  - kwin\nstatus: open\n---\n")
    assert block["tags"] == ["pacman", "kwin"]
    assert block["status"] == "open"


def _archive_event(
    event_id: str,
    exe: str,
    when: datetime,
    state: str,
    log_path: str | None = None,
) -> CrashEvent:
    logs = []
    if log_path:
        logs.append(
            {
                "source": "journal",
                "path": log_path,
                "tags": ["journal", "time-window", "severity:S2", "exe:foo"],
                "since": iso(when - timedelta(minutes=15)),
                "until": iso(when + timedelta(minutes=2)),
            }
        )
    return CrashEvent(
        id=event_id,
        time=iso(when),
        exe=exe,
        pkg="foo",
        pkg_repo="extra",
        severity="S2",
        triage_state=state,
        logs=logs,
    )


def test_archive_eligibility_move_path_rewrite_and_index(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    old_time = datetime(2026, 10, 10, 12, 31, 2, tzinfo=timezone.utc)
    fresh_time = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)

    # Eligible: both events terminal, old, not in backlog.
    old_log_rel = "batches/2026-10-10-foo/logs/journal-e-old-1.txt"
    old_event = _archive_event(
        "e-old-1", "/usr/bin/foo", old_time, STATE_INVESTIGATED, old_log_rel
    )
    old_event2 = _archive_event("e-old-2", "/usr/bin/foo", old_time, STATE_IGNORED)
    ws.store.save(old_event)
    ws.store.save(old_event2)
    batch_dir = ws.batch_dir_for(old_event)
    (batch_dir / "logs").mkdir(parents=True, exist_ok=True)
    log_file = ws.path / old_log_rel
    log_file.write_text("journal header\nmatching line\n", encoding="utf-8")
    backtrace_file = batch_dir / "backtrace.txt"
    backtrace_file.write_text("backtrace evidence\n", encoding="utf-8")
    notes_file = batch_dir / "notes.md"
    notes_content = "---\ntags: [shared-cause, kwin]\nstatus: resolved\n---\n\n# Notes\nfixed\n"
    notes_file.write_text(notes_content, encoding="utf-8")

    # Not eligible: pending state.
    pending_ev = _archive_event("e-pending", "/usr/bin/bar", old_time, STATE_PENDING)
    ws.store.save(pending_ev)

    # Not eligible: investigated but still in backlog.json.
    backlog_ev = _archive_event(
        "e-backlog", "/usr/bin/baz", old_time, STATE_INVESTIGATED
    )
    ws.store.save(backlog_ev)
    ws.pin_to_backlog(backlog_ev)

    # Not eligible: terminal but newer than the retention cutoff.
    fresh_ev = _archive_event("e-fresh", "/usr/bin/qux", fresh_time, STATE_IGNORED)
    ws.store.save(fresh_ev)

    dry = ws.archive_closed(30 * 86400, now=now, dry_run=True)
    assert [move.batch for move in dry] == ["2026-10-10-foo"]
    assert dry[0].moved is False
    assert dry[0].event_ids == ["e-old-1", "e-old-2"]
    assert dry[0].destination == tmp_path / "archive" / "2026-12" / "2026-10-10-foo"
    assert batch_dir.is_dir()
    assert not dry[0].destination.exists()

    moves = ws.archive_closed(30 * 86400, now=now)
    assert [move.batch for move in moves] == ["2026-10-10-foo"]
    assert moves[0].moved is True
    assert not batch_dir.exists()
    archived = tmp_path / "archive" / "2026-12" / "2026-10-10-foo"
    assert archived.is_dir()
    assert (archived / "events" / "e-old-1.json").is_file()
    assert (archived / "events" / "e-old-2.json").is_file()
    assert (archived / "backtrace.txt").read_text(encoding="utf-8") == "backtrace evidence\n"
    assert (archived / "notes.md").read_text(encoding="utf-8") == notes_content
    assert (archived / "logs" / "journal-e-old-1.txt").read_text(
        encoding="utf-8"
    ) == "journal header\nmatching line\n"

    # logs[].path rewritten from batches/... to archive/<YYYY-MM>/...
    data = json.loads((archived / "events" / "e-old-1.json").read_text(encoding="utf-8"))
    assert (
        data["logs"][0]["path"]
        == "archive/2026-12/2026-10-10-foo/logs/journal-e-old-1.txt"
    )
    assert data["logs"][0]["tags"] == ["journal", "time-window", "severity:S2", "exe:foo"]
    assert data["logs"][0]["source"] == "journal"

    # Other batches stay in place.
    assert (tmp_path / "batches" / ws.batch_dir_for(pending_ev).name).is_dir()
    assert (tmp_path / "batches" / ws.batch_dir_for(backlog_ev).name).is_dir()
    assert (tmp_path / "batches" / ws.batch_dir_for(fresh_ev).name).is_dir()

    archive_index = (tmp_path / "archive" / "INDEX.md").read_text(encoding="utf-8")
    assert "archive/2026-12/2026-10-10-foo" in archive_index
    assert "e-old-1" in archive_index
    assert "foo" in archive_index
    assert "S2" in archive_index
    assert "journal" in archive_index
    assert "time-window" in archive_index
    assert "shared-cause" in archive_index
    assert "notes status: resolved" in archive_index
    assert "logs/journal-e-old-1.txt" in archive_index
    assert "archive/2026-12/2026-10-10-foo/logs/journal-e-old-1.txt" in archive_index

    active_index = (tmp_path / "INDEX.md").read_text(encoding="utf-8")
    assert "archive/INDEX.md" in active_index
    assert "(1 archived)" in active_index


def test_archive_leaves_notes_without_frontmatter_untouched(tmp_path: Path):
    ws = Workspace(tmp_path).ensure()
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    old_time = datetime(2026, 10, 10, 12, 31, 2, tzinfo=timezone.utc)
    event = _archive_event("e-plain", "/usr/bin/foo", old_time, STATE_IGNORED)
    ws.store.save(event)
    batch_dir = ws.batch_dir_for(event)
    (batch_dir / "notes.md").write_text("legacy notes\n", encoding="utf-8")

    moves = ws.archive_closed(30 * 86400, now=now)
    assert len(moves) == 1
    dest = moves[0].destination
    assert (dest / "notes.md").read_text(encoding="utf-8") == "legacy notes\n"
    index = (tmp_path / "archive" / "INDEX.md").read_text(encoding="utf-8")
    assert "archive/2026-12/2026-10-10-foo" in index
    assert "e-plain" in index
    assert "journal" not in index
