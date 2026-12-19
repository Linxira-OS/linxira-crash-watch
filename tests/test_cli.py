from __future__ import annotations

from datetime import timedelta
from pathlib import Path

from linxira_crash_watch import cli as cli_mod
from linxira_crash_watch.cli import main
from linxira_crash_watch.events import (
    STATE_IGNORED,
    STATE_INVESTIGATED,
    STATE_PENDING,
    STATE_PINNED,
    CrashEvent,
    iso,
    utcnow,
)
from linxira_crash_watch.workspace import Workspace


def make_config(tmp_path: Path) -> Path:
    cfg = tmp_path / "crash-watch.toml"
    workspace = (tmp_path / "debug").as_posix()
    cfg.write_text(f'[workspace]\npath = "{workspace}"\n', encoding="utf-8")
    return cfg


def seed_event(tmp_path: Path) -> str:
    workspace = Workspace(tmp_path / "debug").ensure()
    event = CrashEvent(
        id="e-2026-10-10-0001",
        time="2026-10-10T12:31:02Z",
        exe="/usr/bin/foo",
        pkg="foo",
        pkg_repo="extra",
        severity="S2",
    )
    workspace.store.save(event)
    return event.id


def test_status(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    assert main(["--config", str(cfg), "status"]) == 0
    out = capsys.readouterr().out
    assert "workspace:" in out
    assert "pending=0" in out


def test_pin_then_list(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    event_id = seed_event(tmp_path)
    capsys.readouterr()
    assert main(["--config", str(cfg), "pin", event_id]) == 0
    assert main(["--config", str(cfg), "list", "--state", "pinned"]) == 0
    out = capsys.readouterr().out
    assert event_id in out

    workspace = Workspace(tmp_path / "debug")
    assert [item["id"] for item in workspace.backlog_items()] == [event_id]


def test_ignore_then_restore(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    event_id = seed_event(tmp_path)
    assert main(["--config", str(cfg), "ignore", event_id]) == 0
    workspace = Workspace(tmp_path / "debug")
    assert workspace.store.find(event_id)[0].triage_state == STATE_IGNORED

    assert main(["--config", str(cfg), "restore", event_id]) == 0
    assert workspace.store.find(event_id)[0].triage_state == STATE_PENDING


def test_mute_cli(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    assert main(["--config", str(cfg), "mute", "foo"]) == 0
    assert main(["--config", str(cfg), "mute", "--list"]) == 0
    out = capsys.readouterr().out
    assert "foo" in out
    assert main(["--config", str(cfg), "mute", "--off", "foo"]) == 0


def test_missing_event_exits_nonzero(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    assert main(["--config", str(cfg), "pin", "nope"]) == 1


def test_investigate_dry_run(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    event_id = seed_event(tmp_path)
    assert main(["--config", str(cfg), "investigate", event_id, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "zetacode" in out


def test_open_dry_run(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    assert main(["--config", str(cfg), "open", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "zetacode" in out
    assert str(tmp_path / "debug") in out


def test_no_command_prints_help(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    assert main(["--config", str(cfg)]) == 0
    assert "usage" in capsys.readouterr().out.lower()


def seed_backlog_event(tmp_path: Path) -> str:
    workspace = Workspace(tmp_path / "debug").ensure()
    event = CrashEvent(
        id="e-2026-10-10-0001",
        time="2026-10-10T12:31:02Z",
        exe="/usr/bin/foo",
        pkg="foo",
        pkg_repo="extra",
        severity="S2",
        triage_state=STATE_PINNED,
        triage_reason="user-pin",
        logs=[
            {
                "source": "journal",
                "path": "batches/2026-10-10-foo/logs/journal-e-2026-10-10-0001.txt",
                "tags": ["journal", "time-window", "severity:S2", "exe:foo"],
                "since": "2026-10-10T12:16:02Z",
                "until": "2026-10-10T12:33:02Z",
            }
        ],
    )
    workspace.store.save(event)
    workspace.pin_to_backlog(event)
    return event.id


def test_batch_dry_run_writes_manifest_with_backlog(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    event_id = seed_backlog_event(tmp_path)
    capsys.readouterr()
    assert main(["--config", str(cfg), "batch", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "manifest:" in out
    assert "zetacode" in out
    assert "@batches/backlog-" in out

    manifests = list((tmp_path / "debug" / "batches").glob("backlog-*.md"))
    assert len(manifests) == 1
    manifest = manifests[0].read_text(encoding="utf-8")
    assert event_id in manifest
    assert "/usr/bin/foo" in manifest
    assert "severity: S2" in manifest
    assert "reason: user-pin" in manifest
    assert f"batches/2026-10-10-foo/events/{event_id}.json" in manifest
    assert "batches/2026-10-10-foo/logs/journal-e-2026-10-10-0001.txt" in manifest
    assert "journal" in manifest
    assert "time-window" in manifest
    assert "resolve" in manifest
    assert "archive" in manifest


def test_batch_empty_backlog_returns_one(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    assert main(["--config", str(cfg), "batch", "--dry-run"]) == 1
    assert "no backlog items" in capsys.readouterr().out
    assert main(["--config", str(cfg), "batch"]) == 1
    assert "no backlog items" in capsys.readouterr().out
    assert not list((tmp_path / "debug" / "batches").glob("backlog-*.md"))


def test_resolve_marks_investigated_removes_backlog_and_prints(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    event_id = seed_backlog_event(tmp_path)
    capsys.readouterr()
    assert main(["--config", str(cfg), "resolve", event_id]) == 0
    out = capsys.readouterr().out
    assert event_id in out
    workspace = Workspace(tmp_path / "debug")
    event, _ = workspace.store.find(event_id)
    assert event.triage_state == STATE_INVESTIGATED
    assert event.triage_reason == "resolved"
    assert workspace.backlog_items() == []
    assert workspace.store.counts()[STATE_INVESTIGATED] == 1


def test_resolve_custom_reason_and_missing_event(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    event_id = seed_backlog_event(tmp_path)
    assert main(["--config", str(cfg), "resolve", event_id, "--reason", "fixed upstream"]) == 0
    assert "fixed upstream" in capsys.readouterr().out
    workspace = Workspace(tmp_path / "debug")
    assert workspace.store.find(event_id)[0].triage_reason == "fixed upstream"

    assert main(["--config", str(cfg), "resolve", "nope"]) == 1
    assert "no such event" in capsys.readouterr().err


def test_archive_dry_run_and_actual(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    workspace = Workspace(tmp_path / "debug").ensure()
    old_time = utcnow().replace(microsecond=0) - timedelta(days=40)
    batch_name = f"{old_time.strftime('%Y-%m-%d')}-foo"
    event = CrashEvent(
        id=f"e-{old_time.strftime('%Y-%m-%d')}-0001",
        time=iso(old_time),
        exe="/usr/bin/foo",
        severity="S2",
        triage_state=STATE_IGNORED,
    )
    workspace.store.save(event)
    capsys.readouterr()
    assert main(["--config", str(cfg), "archive", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would archive:" in out
    assert f"batches/{batch_name}" in out
    assert "archive/" in out
    assert (tmp_path / "debug" / "batches" / batch_name).is_dir()
    assert not list((tmp_path / "debug" / "archive").glob("*/*"))

    assert main(["--config", str(cfg), "archive"]) == 0
    out = capsys.readouterr().out
    assert "archived:" in out
    assert not (tmp_path / "debug" / "batches" / batch_name).exists()
    assert list((tmp_path / "debug" / "archive").glob(f"*/{batch_name}"))
    assert "archive/INDEX.md" in (tmp_path / "debug" / "INDEX.md").read_text(encoding="utf-8")


def test_archive_nothing_to_archive(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    assert main(["--config", str(cfg), "archive", "--dry-run"]) == 0
    assert "nothing to archive" in capsys.readouterr().out


def test_ensure_prints_workspace_path(tmp_path: Path, capsys):
    cfg = make_config(tmp_path)
    target = tmp_path / "debug"
    assert not target.exists()
    assert main(["--config", str(cfg), "ensure"]) == 0
    out = capsys.readouterr().out.strip()
    assert out == str(target)
    assert (target / "backlog.json").is_file()
    assert (target / "archive" / "INDEX.md").is_file()


def test_tty_investigate_updates_state_before_direct_exec(tmp_path: Path, capsys, monkeypatch):
    cfg = make_config(tmp_path)
    event_id = seed_event(tmp_path)
    monkeypatch.setattr(cli_mod, "_is_tty", lambda: True)
    exec_calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(
        cli_mod.os, "execvp", lambda file, args: exec_calls.append((file, list(args)))
    )
    popen_calls = []
    monkeypatch.setattr(
        cli_mod.subprocess, "Popen", lambda *a, **k: popen_calls.append((a, k))
    )

    assert main(["--config", str(cfg), "investigate", event_id]) == 0
    assert popen_calls == []
    assert len(exec_calls) == 1
    file, argv = exec_calls[0]
    assert file == "zetacode"
    assert argv[0] == "zetacode"
    assert "--cwd" in argv
    assert str(tmp_path / "debug") in argv
    assert "--session-dir" in argv
    assert argv[-1].endswith(f"@{tmp_path / 'debug' / 'batches' / '2026-10-10-foo' / 'events' / (event_id + '.json')}") or event_id in argv[-1]

    workspace = Workspace(tmp_path / "debug")
    saved, _ = workspace.store.find(event_id)
    assert saved.triage_state == STATE_INVESTIGATED
    assert saved.triage_reason == "user-investigate"
    assert "launching:" in capsys.readouterr().out


def test_tty_open_execs_directly_without_terminal_wrapper(tmp_path: Path, capsys, monkeypatch):
    cfg = make_config(tmp_path)
    monkeypatch.setattr(cli_mod, "_is_tty", lambda: True)
    exec_calls: list[list[str]] = []
    monkeypatch.setattr(
        cli_mod.os, "execvp", lambda file, args: exec_calls.append(list(args))
    )
    assert main(["--config", str(cfg), "open"]) == 0
    assert len(exec_calls) == 1
    argv = exec_calls[0]
    assert argv[0] == "zetacode"
    assert "--cwd" in argv
    assert "--session-dir" in argv


def test_tty_batch_writes_manifest_and_execs_directly(tmp_path: Path, capsys, monkeypatch):
    cfg = make_config(tmp_path)
    event_id = seed_backlog_event(tmp_path)
    monkeypatch.setattr(cli_mod, "_is_tty", lambda: True)
    exec_calls: list[list[str]] = []
    monkeypatch.setattr(
        cli_mod.os, "execvp", lambda file, args: exec_calls.append(list(args))
    )
    assert main(["--config", str(cfg), "batch"]) == 0
    assert len(exec_calls) == 1
    argv = exec_calls[0]
    assert argv[0] == "zetacode"
    assert "--session-dir" in argv
    assert "@batches/backlog-" in argv[-1]
    assert list((tmp_path / "debug" / "batches").glob("backlog-*.md"))
    workspace = Workspace(tmp_path / "debug")
    assert [item["id"] for item in workspace.backlog_items()] == [event_id]


def test_non_tty_investigate_uses_popen_and_marks_after_launch(tmp_path: Path, monkeypatch):
    cfg = make_config(tmp_path)
    event_id = seed_event(tmp_path)
    monkeypatch.setattr(cli_mod, "_is_tty", lambda: False)
    popen_calls: list[list[str]] = []
    monkeypatch.setattr(
        cli_mod.subprocess, "Popen", lambda argv, *a, **k: popen_calls.append(list(argv))
    )
    assert main(["--config", str(cfg), "investigate", event_id]) == 0
    assert len(popen_calls) == 1
    workspace = Workspace(tmp_path / "debug")
    saved, _ = workspace.store.find(event_id)
    assert saved.triage_state == STATE_INVESTIGATED
    assert saved.triage_reason == "user-investigate"