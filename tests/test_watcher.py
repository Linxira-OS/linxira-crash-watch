from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from linxira_crash_watch import notify as notify_mod
from linxira_crash_watch import watcher as watcher_mod
from linxira_crash_watch.config import ArchiveConfig, Config, LaneConfig, LogsConfig
from linxira_crash_watch.events import (
    STATE_IGNORED,
    STATE_PENDING,
    STATE_PINNED,
    CrashEvent,
    iso,
    utcnow,
)
from linxira_crash_watch.watcher import (
    Watcher,
    filter_pacman_lines,
    normalize_repo,
    parse_coredumpctl_json,
    parse_pacman_qi,
    parse_pacman_timestamp,
    signal_name,
)
from linxira_crash_watch.workspace import Workspace

LIST_JSON = (
    '[{"pid": 4321, "exe": "/usr/bin/foo", "signal": 11, '
    '"timestamp": "2026-10-10T12:31:02Z", "coredump": "abc"}]'
)


@pytest.fixture(autouse=True)
def _disable_notifications(monkeypatch):
    """Never pop a real desktop notification during tests."""
    monkeypatch.setattr(notify_mod, "available", lambda: False)


class Completed:
    def __init__(self, stdout: str = "", returncode: int = 0):
        self.stdout = stdout
        self.returncode = returncode


def fake_runner(responses: dict[str, tuple[str, int]]):
    def runner(argv, **_kwargs):
        key = " ".join(argv)
        for prefix, (out, code) in responses.items():
            if key.startswith(prefix):
                return Completed(out, code)
        return Completed("", 1)

    return runner


def build_watcher(tmp_path: Path, monkeypatch, responses: dict) -> Watcher:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config = Config(workspace_path=tmp_path, unattended=LaneConfig())
    workspace = Workspace(tmp_path).ensure()
    return Watcher(config, workspace, runner=fake_runner(responses))


def test_parse_coredumpctl_json():
    records = parse_coredumpctl_json(LIST_JSON)
    assert len(records) == 1
    record = records[0]
    assert record.pid == 4321
    assert record.signal == "SIGSEGV"
    assert record.exe == "/usr/bin/foo"
    assert record.dump_ref == "abc"


def test_parse_coredumpctl_json_tolerates_garbage():
    assert parse_coredumpctl_json("") == []
    assert parse_coredumpctl_json("not json") == []


def test_signal_name():
    assert signal_name(6) == "SIGABRT"
    assert signal_name("SIGSEGV") == "SIGSEGV"
    assert signal_name("11") == "SIGSEGV"


def test_parse_pacman_qi():
    repo, groups = parse_pacman_qi("Repository : extra\nGroups : plasma\n")
    assert repo == "extra"
    assert groups == ("plasma",)
    repo2, groups2 = parse_pacman_qi("Repository : core\nGroups : None\n")
    assert repo2 == "core"
    assert groups2 == ()


def test_normalize_repo():
    assert normalize_repo("Linxira") == "linxira"
    assert normalize_repo("EXTRA") == "extra"
    assert normalize_repo(None) is None


def test_build_event_classifies_core(tmp_path, monkeypatch):
    responses = {
        "coredumpctl list": (LIST_JSON, 0),
        "pacman -Qoq": ("systemd\n", 0),
        "pacman -Qi": ("Repository : core\nGroups : None\n", 0),
        "coredumpctl info": ("stack: systemd_crash\n", 0),
    }
    watcher = build_watcher(tmp_path, monkeypatch, responses)
    records = watcher.collect()
    event = watcher.build_event(records[0])
    assert event.severity == "S0"
    assert event.pkg == "systemd"
    assert event.pkg_repo == "core"


def test_build_event_driver_related(tmp_path, monkeypatch):
    responses = {
        "coredumpctl list": ('[{"pid": 7, "exe": "/usr/bin/game", "signal": 11, "timestamp": "t"}]', 0),
        "pacman -Qoq": ("game\n", 0),
        "pacman -Qi": ("Repository : extra\nGroups : None\n", 0),
        "coredumpctl info": ("... libEGL.so.1 ...\n", 0),
    }
    watcher = build_watcher(tmp_path, monkeypatch, responses)
    event = watcher.build_event(watcher.collect()[0])
    assert event.driver_related is True
    assert event.driver_hint == "libEGL"
    assert event.severity == "S0"


def test_poll_once_dedupes(tmp_path, monkeypatch):
    responses = {
        "coredumpctl list": (LIST_JSON, 0),
        "pacman -Qoq": ("foo\n", 0),
        "pacman -Qi": ("Repository : extra\nGroups : None\n", 0),
        "coredumpctl info": ("", 0),
    }
    watcher = build_watcher(tmp_path, monkeypatch, responses)
    first = watcher.poll_once()
    assert len(first) == 1
    assert first[0].triage_state == STATE_PENDING
    assert watcher.poll_once() == []


def test_poll_once_respects_mute(tmp_path, monkeypatch):
    responses = {
        "coredumpctl list": (LIST_JSON, 0),
        "pacman -Qoq": ("foo\n", 0),
        "pacman -Qi": ("Repository : extra\nGroups : None\n", 0),
        "coredumpctl info": ("", 0),
    }
    watcher = build_watcher(tmp_path, monkeypatch, responses)
    watcher.workspace.add_mute("foo")
    event = watcher.poll_once()[0]
    assert event.triage_state == STATE_IGNORED
    assert event.triage_reason == "mute"


def test_sweep_timeouts_pins_and_ignores(tmp_path, monkeypatch):
    watcher = build_watcher(tmp_path, monkeypatch, {})
    old = iso(utcnow() - timedelta(hours=7))
    core = CrashEvent(id="e-0001", time=old, exe="/usr/bin/kwin_wayland", pkg="kwin", severity="S0")
    plain = CrashEvent(id="e-0002", time=old, exe="/usr/bin/foo", pkg="foo", pkg_repo="extra", severity="S2")
    fresh = CrashEvent(id="e-0003", time=iso(utcnow()), exe="/usr/bin/bar", pkg="bar", severity="S2")
    for event in (core, plain, fresh):
        watcher.workspace.store.save(event)

    acted = watcher.sweep_timeouts()
    states = {event.id: (event.triage_state, event.triage_reason) for event in acted}
    assert states["e-0001"] == (STATE_PINNED, "auto-core")
    assert states["e-0002"] == (STATE_IGNORED, "auto-user")
    assert "e-0003" not in states
    assert [item["id"] for item in watcher.workspace.backlog_items()] == ["e-0001"]


def test_check_arg_rejects_option_like():
    from linxira_crash_watch.watcher import _check_arg

    with pytest.raises(ValueError):
        _check_arg("--evil")
    assert _check_arg("/usr/bin/foo") == "/usr/bin/foo"

def _saved_event(tmp_path, monkeypatch):
    responses = {
        "coredumpctl list": (LIST_JSON, 0),
        "pacman -Qoq": ("foo\n", 0),
        "pacman -Qi": ("Repository : extra\nGroups : None\n", 0),
        "coredumpctl info": ("", 0),
    }
    watcher = build_watcher(tmp_path, monkeypatch, responses)
    event = watcher.build_event(watcher.collect()[0])
    watcher.workspace.store.save(event)
    return watcher, event


def test_notification_pin_updates_backlog(tmp_path, monkeypatch):
    watcher, event = _saved_event(tmp_path, monkeypatch)
    watcher._apply_notification_action(event, notify_mod.ACTION_PIN)
    saved, _ = watcher.workspace.store.find(event.id)
    assert saved.triage_state == STATE_PINNED
    assert [item["id"] for item in watcher.workspace.backlog_items()] == [event.id]


def test_notification_mute_updates_state(tmp_path, monkeypatch):
    watcher, event = _saved_event(tmp_path, monkeypatch)
    watcher._apply_notification_action(event, notify_mod.ACTION_MUTE)
    saved, _ = watcher.workspace.store.find(event.id)
    assert saved.triage_state == STATE_IGNORED
    assert watcher.workspace.is_muted(event.exe)


def test_notification_copy_writes_command(tmp_path, monkeypatch):
    watcher, event = _saved_event(tmp_path, monkeypatch)
    copied = []
    monkeypatch.setattr(notify_mod, "copy_to_clipboard", lambda text: copied.append(text) or True)
    watcher._apply_notification_action(event, notify_mod.ACTION_COPY)
    assert copied and "zetacode" in copied[0]
    assert "linxira-config capabilities" in copied[0]


def test_notification_investigate_launches_cli(tmp_path, monkeypatch):
    watcher, event = _saved_event(tmp_path, monkeypatch)
    launched = []
    monkeypatch.setattr(watcher, "_launch_investigate", lambda ev: launched.append(ev.id))
    watcher._apply_notification_action(event, notify_mod.ACTION_INVESTIGATE)
    assert launched == [event.id]


def test_notification_batch_pins_current_and_launches_batch(tmp_path, monkeypatch):
    watcher, event = _saved_event(tmp_path, monkeypatch)
    launched = []
    monkeypatch.setattr(watcher, "_launch_batch", lambda: launched.append("batch"))
    watcher._apply_notification_action(event, notify_mod.ACTION_BATCH)
    saved, _ = watcher.workspace.store.find(event.id)
    assert saved.triage_state == STATE_PINNED
    assert saved.triage_reason == "user-pin"
    assert [item["id"] for item in watcher.workspace.backlog_items()] == [event.id]
    assert launched == ["batch"]
    index = (watcher.workspace.path / "INDEX.md").read_text(encoding="utf-8")
    assert event.id in index


def test_pacman_timestamp_and_filter():
    line = "[2026-10-10T12:31:02+0000] [ALPM] upgraded foo"
    parsed = parse_pacman_timestamp(line)
    assert parsed == datetime(2026, 10, 10, 12, 31, 2, tzinfo=timezone.utc)
    assert parse_pacman_timestamp("continuation line without timestamp") is None

    # +0800 local time converts to UTC for window comparison.
    offset_line = "[2026-10-10T20:31:02+0800] [ALPM] upgraded bar"
    assert parse_pacman_timestamp(offset_line) == parsed

    text = "\n".join(
        [
            "[2026-10-10T12:00:00+0000] [PACMAN] before window",
            "[2026-10-10T12:31:02+0000] [ALPM] upgraded foo",
            offset_line,
            "[2026-10-10T13:00:00+0000] [PACMAN] after window",
            "unstructured continuation",
        ]
    )
    since = datetime(2026, 10, 10, 12, 30, tzinfo=timezone.utc)
    until = datetime(2026, 10, 10, 12, 45, tzinfo=timezone.utc)
    assert filter_pacman_lines(text, since, until) == [
        "[2026-10-10T12:31:02+0000] [ALPM] upgraded foo",
        offset_line,
    ]


def test_build_event_captures_logs_backtrace_and_notes(tmp_path, monkeypatch):
    pacman_log = tmp_path / "pacman.log"
    pacman_log.write_text(
        "\n".join(
            [
                "[2026-10-10T12:00:00+0000] [PACMAN] before window",
                "[2026-10-10T12:31:02+0000] [ALPM] upgraded foo",
                "[2026-10-10T13:00:00+0000] [PACMAN] after window",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(watcher_mod, "PACMAN_LOG", pacman_log)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    responses = {
        "coredumpctl list": (LIST_JSON, 0),
        "pacman -Qoq": ("foo\n", 0),
        "pacman -Qi": ("Repository : extra\nGroups : None\n", 0),
        "coredumpctl info": ("stack: foo_crash\n", 0),
    }
    inner = fake_runner(responses)
    calls: list[list[str]] = []

    def runner(argv, **kwargs):
        calls.append(list(argv))
        if argv[0] == "journalctl":
            return Completed("2026-10-10T12:31:00+0000 host kernel: boom\n", 0)
        return inner(argv, **kwargs)

    config = Config(
        workspace_path=tmp_path,
        unattended=LaneConfig(),
        logs=LogsConfig(before_seconds=15 * 60, after_seconds=2 * 60),
    )
    workspace = Workspace(tmp_path).ensure()
    watcher = Watcher(config, workspace, runner=runner)
    now = datetime(2026, 10, 10, 12, 31, 2, tzinfo=timezone.utc)
    event = watcher.build_event(watcher.collect()[0], now=now)

    assert [entry["source"] for entry in event.logs] == ["journal", "pacman"]
    for entry in event.logs:
        assert set(entry) == {"source", "path", "tags", "since", "until"}
        assert entry["path"].startswith("batches/2026-10-10-foo/logs/")
    journal_ref, pacman_ref = event.logs
    assert journal_ref["tags"] == ["journal", "time-window", "severity:S2", "exe:foo"]
    assert pacman_ref["tags"] == ["pacman", "changes", "time-window", "severity:S2"]
    assert journal_ref["since"] == iso(now - timedelta(minutes=15))
    assert journal_ref["until"] == iso(now + timedelta(minutes=2))

    journal_argv = next(argv for argv in calls if argv[0] == "journalctl")
    assert journal_argv[:4] == ["journalctl", "--no-pager", "-o", "short-iso"]
    assert f"--since=@{int((now - timedelta(minutes=15)).timestamp())}" in journal_argv
    assert f"--until=@{int((now + timedelta(minutes=2)).timestamp())}" in journal_argv
    assert journal_argv[-2:] == ["-n", "2000"]

    journal_file = workspace.path / journal_ref["path"]
    pacman_file = workspace.path / pacman_ref["path"]
    backtrace_file = workspace.batch_dir_for(event) / "backtrace.txt"
    notes_file = workspace.batch_dir_for(event) / "notes.md"

    journal_text = journal_file.read_text(encoding="utf-8")
    assert f"event: {event.id}" in journal_text
    assert "source: journal" in journal_text
    assert "tags: journal, time-window, severity:S2, exe:foo" in journal_text
    assert "boom" in journal_text

    pacman_text = pacman_file.read_text(encoding="utf-8")
    assert f"event: {event.id}" in pacman_text
    assert "source: pacman" in pacman_text
    assert "tags: pacman, changes, time-window, severity:S2" in pacman_text
    assert "upgraded foo" in pacman_text
    assert "before window" not in pacman_text
    assert "after window" not in pacman_text

    backtrace_text = backtrace_file.read_text(encoding="utf-8")
    assert "stack: foo_crash" in backtrace_text
    assert event.id in backtrace_text

    notes_text = notes_file.read_text(encoding="utf-8")
    assert notes_text.startswith("---\n")
    assert "tags: []" in notes_text
    assert "status: open" in notes_text

    # Save/load roundtrip keeps logs[] refs.
    saved_path = workspace.store.save(event)
    loaded, found_path = workspace.store.find(event.id)
    assert found_path == saved_path
    assert loaded.logs == event.logs

    # Evidence writes are idempotent per event and never overwrite existing notes.
    notes_file.write_text("custom notes without frontmatter\n", encoding="utf-8")
    before_backtrace = backtrace_file.read_text(encoding="utf-8")
    before_journal = journal_file.read_text(encoding="utf-8")
    watcher._capture_evidence(event, "stack: foo_crash\n", now)
    assert backtrace_file.read_text(encoding="utf-8") == before_backtrace
    assert journal_file.read_text(encoding="utf-8") == before_journal
    assert notes_file.read_text(encoding="utf-8") == "custom notes without frontmatter\n"


def test_capture_evidence_writes_headers_when_sources_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(watcher_mod, "PACMAN_LOG", tmp_path / "missing-pacman.log")
    responses = {
        "coredumpctl list": (LIST_JSON, 0),
        "pacman -Qoq": ("foo\n", 0),
        "pacman -Qi": ("Repository : extra\nGroups : None\n", 0),
        "coredumpctl info": ("", 0),
    }
    watcher = build_watcher(tmp_path, monkeypatch, responses)
    now = datetime(2026, 10, 10, 12, 31, 2, tzinfo=timezone.utc)
    event = watcher.build_event(watcher.collect()[0], now=now)
    assert len(event.logs) == 2
    journal_text = (watcher.workspace.path / event.logs[0]["path"]).read_text(encoding="utf-8")
    pacman_text = (watcher.workspace.path / event.logs[1]["path"]).read_text(encoding="utf-8")
    backtrace_text = (watcher.workspace.batch_dir_for(event) / "backtrace.txt").read_text(
        encoding="utf-8"
    )
    assert "journalctl unavailable or failed" in journal_text
    assert "pacman log unavailable or unreadable" in pacman_text
    assert "backtrace unavailable/empty" in backtrace_text
    assert f"event: {event.id}" in journal_text
    assert f"event: {event.id}" in pacman_text


def test_run_once_archives_closed_old_batches(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    config = Config(
        workspace_path=tmp_path,
        unattended=LaneConfig(),
        archive=ArchiveConfig(enabled=True, after_seconds=30 * 86400),
    )
    workspace = Workspace(tmp_path).ensure()
    old_time = utcnow().replace(microsecond=0) - timedelta(days=40)
    event_id = f"e-{old_time.strftime('%Y-%m-%d')}-0001"
    batch_name = f"{old_time.strftime('%Y-%m-%d')}-foo"
    event = CrashEvent(
        id=event_id,
        time=iso(old_time),
        exe="/usr/bin/foo",
        pkg="foo",
        severity="S2",
        triage_state=STATE_IGNORED,
        triage_reason="auto-user",
        logs=[
            {
                "source": "journal",
                "path": f"batches/{batch_name}/logs/journal-{event_id}.txt",
                "tags": ["journal", "time-window"],
                "since": iso(old_time - timedelta(minutes=15)),
                "until": iso(old_time + timedelta(minutes=2)),
            }
        ],
    )
    workspace.store.save(event)
    watcher = Watcher(config, workspace, runner=fake_runner({}))
    watcher.run(once=True)
    assert not (tmp_path / "batches" / batch_name).exists()
    # Archive month is the current month (now), while the batch name keeps its date.
    archived_dirs = list((tmp_path / "archive").glob(f"*/{batch_name}"))
    assert archived_dirs
    assert (archived_dirs[0] / "events" / f"{event.id}.json").is_file()
