"""Command-line interface: ``linxira-crash``.

Subcommands: ``status``, ``list``, ``pin``, ``ignore``, ``restore``, ``mute``,
``investigate``, ``batch``, ``resolve``, ``archive``, ``ensure``, ``open``, and
``daemon``. Everything except ``investigate``, ``batch``, and ``open`` is
zero-token and works offline; those three are the only paths that launch
``zetacode``. The crash-watch service itself has no root and no network; on an
explicit user action it asks the systemd user manager for a transient user
unit, so ``zetacode`` runs as the normal user with full user permissions and
inherits no sandbox from the service.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from .about import CLI_NAME, version
from .config import Config, load_config
from .events import STATE_IGNORED, STATE_INVESTIGATED, STATE_PENDING, STATE_PINNED, iso, utcnow
from .lanes import LANE_INTERACTIVE, build_agent_argv, plan_lane
from .prompts import BATCH_PROMPT, OPEN_PROMPT, PROMPT
from .triage import REASON_USER_PIN
from .watcher import Watcher
from .workspace import Workspace



def _workspace(config: Config) -> Workspace:
    return Workspace(config.workspace_path).ensure()


def _find(workspace: Workspace, event_id: str):
    found = workspace.store.find(event_id)
    if not found:
        print(f"error: no such event: {event_id}", file=sys.stderr)
        return None
    return found


def _is_tty() -> bool:
    try:
        return bool(sys.stdin.isatty() and sys.stdout.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def _launch_interactive(
    workspace: Workspace,
    config: Config,
    prompt: str,
    evidence: str | None = None,
    dry_run: bool = False,
    before_exec=None,
) -> int:
    """Launch an interactive zetacode session.

    On a TTY (for example inside a Welcome-launched terminal) zetacode runs
    directly in the current terminal via ``os.execvp`` — no nested terminal.
    Non-TTY callers (notification transient units) and dry-runs keep the
    terminal-wrapped ``plan_lane`` behavior.
    """
    if not dry_run and _is_tty():
        argv = build_agent_argv(LANE_INTERACTIVE, str(workspace.path), prompt, evidence=evidence)
        print(f"launching: {' '.join(argv)}")
        if before_exec is not None:
            before_exec()
        try:
            os.execvp(argv[0], argv)
        except OSError as exc:
            print(f"error: could not launch agent: {exc}", file=sys.stderr)
            return 1
        return 0
    command = plan_lane(
        LANE_INTERACTIVE,
        str(workspace.path),
        prompt,
        evidence=evidence,
        unattended_enabled=config.unattended.enabled,
    )
    print(f"launching: {command.display}")
    if dry_run:
        return 0
    try:
        subprocess.Popen(command.argv)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"error: could not launch agent: {exc}", file=sys.stderr)
        return 1
    if before_exec is not None:
        before_exec()
    return 0


# -- commands -------------------------------------------------------------
def cmd_status(config: Config) -> int:
    workspace = _workspace(config)
    counts = workspace.store.counts()
    print(f"workspace: {workspace.path}")
    print(f"timeout:   {config.timeout_seconds}s")
    print(f"unattended lane: {'on' if config.unattended.enabled else 'off'}")
    print(
        "events: pending={pending} pinned={pinned} ignored={ignored} investigated={investigated}".format(
            **counts
        )
    )
    return 0


def cmd_list(config: Config, state: str | None) -> int:
    workspace = _workspace(config)
    events = [e for e in workspace.store.iter_events() if state is None or e.triage_state == state]
    if not events:
        print("(no events)")
        return 0
    for event in events:
        name = Path(event.exe).name or event.exe
        print(f"{event.id}  {event.severity}  {event.triage_state:<12} {name}  {event.time}")
    return 0


def cmd_pin(config: Config, event_id: str) -> int:
    workspace = _workspace(config)
    found = _find(workspace, event_id)
    if not found:
        return 1
    event = workspace.store.update_triage(event_id, STATE_PINNED, REASON_USER_PIN, iso(utcnow()))
    workspace.pin_to_backlog(event)
    workspace.write_index()
    print(f"pinned {event_id} -> backlog")
    return 0


def cmd_ignore(config: Config, event_id: str, reason: str | None) -> int:
    workspace = _workspace(config)
    if not _find(workspace, event_id):
        return 1
    workspace.store.update_triage(event_id, STATE_IGNORED, reason or "auto-user", iso(utcnow()))
    workspace.remove_from_backlog(event_id)
    workspace.write_index()
    print(f"ignored {event_id}")
    return 0


def cmd_restore(config: Config, event_id: str) -> int:
    workspace = _workspace(config)
    if not _find(workspace, event_id):
        return 1
    workspace.store.update_triage(event_id, STATE_PENDING, None, None)
    workspace.remove_from_backlog(event_id)
    workspace.write_index()
    print(f"restored {event_id} -> pending")
    return 0


def cmd_mute(config: Config, program: str | None, off: bool, list_only: bool) -> int:
    workspace = _workspace(config)
    if list_only:
        for name in workspace.mute_list():
            print(name)
        return 0
    if not program:
        print("error: mute requires a program name (or --list)", file=sys.stderr)
        return 2
    if off:
        workspace.remove_mute(program)
        print(f"unmuted {program}")
    else:
        workspace.add_mute(program)
        print(f"muted {program}")
    return 0


def cmd_investigate(config: Config, event_id: str, dry_run: bool) -> int:
    workspace = _workspace(config)
    found = _find(workspace, event_id)
    if not found:
        return 1
    _, path = found

    def mark_investigated() -> None:
        workspace.store.update_triage(
            event_id, STATE_INVESTIGATED, "user-investigate", iso(utcnow())
        )

    return _launch_interactive(
        workspace,
        config,
        PROMPT,
        evidence=str(path),
        dry_run=dry_run,
        before_exec=mark_investigated,
    )


def _write_batch_manifest(workspace: Workspace, now=None) -> tuple[Path, str]:
    now = now or utcnow()
    items = workspace.backlog_items()
    batches_dir = workspace.path / "batches"
    batches_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    manifest = batches_dir / f"backlog-{stamp}.md"
    suffix = 2
    while manifest.exists():
        manifest = batches_dir / f"backlog-{stamp}-{suffix}.md"
        suffix += 1

    lines = [
        "# Crash backlog batch manifest",
        "",
        f"- generated: {iso(now)}",
        f"- workspace: `{workspace.path}`",
        f"- items: {len(items)}",
        "",
        "Process all accumulated crashes together in one session. Read each event's",
        "`logs[]` refs (journal/pacman excerpts with time windows and tags), compare",
        "timestamps and tags across batches for a shared cause, write/update each",
        "batch's `notes.md` (YAML frontmatter `tags`/`status`), then run",
        "`linxira-crash resolve <id>` for each fixed event. Leave archiving to",
        "`linxira-crash archive` / the periodic archive mechanism.",
        "",
    ]
    for index, item in enumerate(items, 1):
        event_id = str(item.get("id", ""))
        lines.append(f"## {index}. `{event_id}`")
        lines.append(f"- event id: `{event_id}`")
        lines.append(f"- exe: `{item.get('exe')}`")
        lines.append(f"- severity: {item.get('severity')}")
        lines.append(f"- reason: {item.get('reason')}")
        found = workspace.store.find(event_id) if event_id else None
        if found:
            event, event_path = found
            batch_dir = event_path.parent.parent
            try:
                rel_event = event_path.relative_to(workspace.path).as_posix()
            except ValueError:
                rel_event = event_path.as_posix()
            try:
                rel_batch = batch_dir.relative_to(workspace.path).as_posix()
            except ValueError:
                rel_batch = batch_dir.as_posix()
            lines.append(f"- event file: `{rel_event}`")
            lines.append(f"- batch: `{rel_batch}`")
            lines.append(f"- notes: `{rel_batch}/notes.md`")
            lines.append(f"- backtrace: `{rel_batch}/backtrace.txt`")
            if event.logs:
                lines.append("- logs:")
                for entry in event.logs:
                    if not isinstance(entry, dict):
                        continue
                    source = entry.get("source", "")
                    path = entry.get("path", "")
                    tags = ", ".join(str(tag) for tag in (entry.get("tags") or []))
                    since = entry.get("since", "")
                    until = entry.get("until", "")
                    lines.append(
                        f"  - [{source}] `{path}` tags=[{tags}] window={since}..{until}"
                    )
            else:
                lines.append("- logs: _none_ (no log refs recorded)")
        else:
            lines.append("- event file: _missing_")
        lines.append("")
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    relative = manifest.relative_to(workspace.path).as_posix()
    return manifest, relative


def cmd_batch(config: Config, dry_run: bool) -> int:
    workspace = _workspace(config)
    if not workspace.backlog_items():
        print("no backlog items")
        return 1
    manifest, relative = _write_batch_manifest(workspace)
    print(f"manifest: {manifest}")
    return _launch_interactive(
        workspace,
        config,
        BATCH_PROMPT,
        evidence=relative,
        dry_run=dry_run,
    )


def cmd_resolve(config: Config, event_id: str, reason: str | None) -> int:
    workspace = _workspace(config)
    if not _find(workspace, event_id):
        return 1
    reason_text = reason.strip() if isinstance(reason, str) and reason.strip() else "resolved"
    workspace.store.update_triage(
        event_id, STATE_INVESTIGATED, reason_text, iso(utcnow())
    )
    workspace.remove_from_backlog(event_id)
    workspace.write_index()
    print(f"resolved {event_id} ({reason_text})")
    return 0


def cmd_archive(config: Config, dry_run: bool) -> int:
    workspace = _workspace(config)
    moves = workspace.archive_closed(config.archive_after_seconds, dry_run=dry_run)
    if not moves:
        print("nothing to archive")
        return 0
    verb = "would archive" if dry_run else "archived"
    for move in moves:
        source = move.source.relative_to(workspace.path).as_posix()
        destination = move.destination.relative_to(workspace.path).as_posix()
        print(f"{verb}: {source} -> {destination}")
    return 0


def cmd_ensure(config: Config) -> int:
    workspace = _workspace(config)
    print(workspace.path)
    return 0


def cmd_open(config: Config, dry_run: bool) -> int:
    workspace = _workspace(config)
    return _launch_interactive(
        workspace,
        config,
        OPEN_PROMPT,
        evidence=None,
        dry_run=dry_run,
    )


def cmd_daemon(config: Config, interval: int, once: bool) -> int:
    Watcher(config, _workspace(config)).run(interval=interval, once=once)
    return 0


# -- parser ---------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=CLI_NAME,
        description=(
            "Crash capture, triage, and user-approved agent wake-up. The "
            "crash-watch service itself has no root or network; on an explicit "
            "user action it starts a transient systemd user unit so zetacode "
            "runs as the normal user with full user permissions."
        ),
    )
    parser.add_argument("--version", action="version", version=f"{CLI_NAME} {version()}")
    parser.add_argument("--config", type=Path, default=None, help="path to crash-watch.toml")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("status", help="show workspace, config, and event counts")

    p_list = sub.add_parser("list", help="list crash events")
    p_list.add_argument("--state", choices=[STATE_PENDING, STATE_PINNED, STATE_IGNORED, STATE_INVESTIGATED])

    p_pin = sub.add_parser("pin", help="pin an event into the backlog (0 token)")
    p_pin.add_argument("id")

    p_ignore = sub.add_parser("ignore", help="ignore an event (0 token)")
    p_ignore.add_argument("id")
    p_ignore.add_argument("--reason", default=None)

    p_restore = sub.add_parser("restore", help="restore an ignored/pinned event to pending")
    p_restore.add_argument("id")

    p_mute = sub.add_parser("mute", help="mute/unmute a program, or list muted programs")
    p_mute.add_argument("program", nargs="?")
    p_mute.add_argument("--off", action="store_true", help="unmute the program")
    p_mute.add_argument("--list", action="store_true", dest="list_only")

    p_inv = sub.add_parser("investigate", help="launch zetacode on an event (spends tokens)")
    p_inv.add_argument("id")
    p_inv.add_argument("--dry-run", action="store_true")

    p_batch = sub.add_parser(
        "batch", help="process all backlog items in one zetacode session (spends tokens)"
    )
    p_batch.add_argument("--dry-run", action="store_true")

    p_resolve = sub.add_parser(
        "resolve", help="mark an event resolved and remove it from the backlog (0 token)"
    )
    p_resolve.add_argument("id")
    p_resolve.add_argument("--reason", default=None)

    p_archive = sub.add_parser(
        "archive", help="move closed, old batches into archive/ (0 token)"
    )
    p_archive.add_argument("--dry-run", action="store_true")

    sub.add_parser("ensure", help="ensure the debug workspace exists and print its path")

    p_open = sub.add_parser("open", help="open zetacode in the debug workspace (spends tokens)")
    p_open.add_argument("--dry-run", action="store_true")

    p_daemon = sub.add_parser("daemon", help="run the watcher loop")
    p_daemon.add_argument("--interval", type=int, default=60)
    p_daemon.add_argument("--once", action="store_true")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_config(args.config)

    if args.command == "status":
        return cmd_status(config)
    if args.command == "list":
        return cmd_list(config, args.state)
    if args.command == "pin":
        return cmd_pin(config, args.id)
    if args.command == "ignore":
        return cmd_ignore(config, args.id, args.reason)
    if args.command == "restore":
        return cmd_restore(config, args.id)
    if args.command == "mute":
        return cmd_mute(config, args.program, args.off, args.list_only)
    if args.command == "investigate":
        return cmd_investigate(config, args.id, args.dry_run)
    if args.command == "batch":
        return cmd_batch(config, args.dry_run)
    if args.command == "resolve":
        return cmd_resolve(config, args.id, args.reason)
    if args.command == "archive":
        return cmd_archive(config, args.dry_run)
    if args.command == "ensure":
        return cmd_ensure(config)
    if args.command == "open":
        return cmd_open(config, args.dry_run)
    if args.command == "daemon":
        return cmd_daemon(config, args.interval, args.once)

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())