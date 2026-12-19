from __future__ import annotations

from pathlib import Path

from linxira_crash_watch import watcher as watcher_mod
from linxira_crash_watch.events import CrashEvent
from linxira_crash_watch.launch import build_launch_argv

ROOT = Path(__file__).resolve().parent.parent


def test_transient_unit_argv_whitelists_env_and_appends_command():
    env = {
        "DISPLAY": ":0",
        "WAYLAND_DISPLAY": "",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "HOME": "/home/user",
        "SECRET_TOKEN": "should-not-leak",
    }
    original = ["zetacode", "--cwd", "/home/user/Linxira/debug", "hello"]
    argv = build_launch_argv(original, env=env, systemd_run="/usr/bin/systemd-run")

    assert argv[0] == "/usr/bin/systemd-run"
    assert "--user" in argv
    assert "--quiet" in argv
    assert "--collect" in argv
    assert "--scope" not in " ".join(argv)
    assert "--setenv=DISPLAY=:0" in argv
    assert "--setenv=XDG_RUNTIME_DIR=/run/user/1000" in argv
    assert "--setenv=HOME=/home/user" in argv
    assert not any("WAYLAND_DISPLAY" in arg for arg in argv)
    assert not any("SECRET_TOKEN" in arg for arg in argv)
    assert sum(arg.startswith("--setenv=") for arg in argv) == 3

    separator = argv.index("--")
    assert argv[separator + 1 :] == original


def test_fallback_returns_original_argv_without_systemd_run(monkeypatch):
    monkeypatch.setattr("linxira_crash_watch.launch.shutil.which", lambda name: None)
    original = ["zetacode", "--cwd", "/ws", "hello"]
    result = build_launch_argv(original)
    assert result == original
    assert result is not original


def test_watcher_launch_investigate_uses_helper(tmp_path, monkeypatch):
    seen: list[tuple[list[str], dict]] = []
    helper_calls: list[list[str]] = []

    def fake_helper(argv, env=None, systemd_run=None):
        helper_calls.append(list(argv))
        return ["/usr/bin/systemd-run", "--user", "--", *argv]

    def fake_popen(argv, **kwargs):
        seen.append((argv, kwargs))

    monkeypatch.setattr(watcher_mod.shutil, "which", lambda name: None)
    monkeypatch.setattr(watcher_mod, "build_launch_argv", fake_helper)
    monkeypatch.setattr(watcher_mod.subprocess, "Popen", fake_popen)

    event = CrashEvent(id="e-0001", time="2026-10-10T12:31:02Z", exe="/usr/bin/foo", pkg="foo")
    watcher = watcher_mod.Watcher.__new__(watcher_mod.Watcher)
    watcher._launch_investigate(event)

    assert len(helper_calls) == 1
    assert helper_calls[0][-2:] == ["investigate", event.id]
    assert len(seen) == 1
    launched_argv, kwargs = seen[0]
    assert launched_argv == ["/usr/bin/systemd-run", "--user", "--", *helper_calls[0]]
    assert kwargs.get("start_new_session") is True


def test_watcher_launch_investigate_swallows_popen_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(watcher_mod.shutil, "which", lambda name: None)
    monkeypatch.setattr(watcher_mod, "build_launch_argv", lambda argv, **kw: list(argv))

    def failing_popen(argv, **kwargs):
        raise OSError("no systemd")

    monkeypatch.setattr(watcher_mod.subprocess, "Popen", failing_popen)

    event = CrashEvent(id="e-0002", time="2026-10-10T12:31:02Z", exe="/usr/bin/foo", pkg="foo")
    watcher = watcher_mod.Watcher.__new__(watcher_mod.Watcher)
    watcher._launch_investigate(event)  # must not raise


def test_watcher_launch_batch_uses_transient_helper(tmp_path, monkeypatch):
    seen: list[tuple[list[str], dict]] = []
    helper_calls: list[list[str]] = []

    def fake_helper(argv, env=None, systemd_run=None):
        helper_calls.append(list(argv))
        return ["/usr/bin/systemd-run", "--user", "--", *argv]

    def fake_popen(argv, **kwargs):
        seen.append((argv, kwargs))

    monkeypatch.setattr(watcher_mod.shutil, "which", lambda name: None)
    monkeypatch.setattr(watcher_mod, "build_launch_argv", fake_helper)
    monkeypatch.setattr(watcher_mod.subprocess, "Popen", fake_popen)

    watcher = watcher_mod.Watcher.__new__(watcher_mod.Watcher)
    watcher._launch_batch()

    assert len(helper_calls) == 1
    assert helper_calls[0][-1] == "batch"
    assert len(seen) == 1
    launched_argv, kwargs = seen[0]
    assert launched_argv == ["/usr/bin/systemd-run", "--user", "--", *helper_calls[0]]
    assert kwargs.get("start_new_session") is True


def test_watcher_launch_batch_swallows_popen_errors(monkeypatch):
    monkeypatch.setattr(watcher_mod.shutil, "which", lambda name: None)
    monkeypatch.setattr(watcher_mod, "build_launch_argv", lambda argv, **kw: list(argv))

    def failing_popen(argv, **kwargs):
        raise OSError("no systemd")

    monkeypatch.setattr(watcher_mod.subprocess, "Popen", failing_popen)
    watcher = watcher_mod.Watcher.__new__(watcher_mod.Watcher)
    watcher._launch_batch()  # must not raise


def test_service_unit_keeps_home_writable_for_first_run():
    service = (ROOT / "data" / "linxira-crash-watch.service").read_text(encoding="utf-8")
    assert "ReadWritePaths=%h" in service
    assert "ReadWritePaths=-" not in service
    assert "ProtectHome" not in service
    assert "ProtectSystem=strict" in service
    assert "NoNewPrivileges=true" in service
    assert "PrivateTmp=true" in service
    assert "RestrictNamespaces=true" in service
    assert "RestrictAddressFamilies=AF_UNIX" in service
    assert "MemoryDenyWriteExecute=true" in service
