---
name: diagnose-crash
description: "Diagnose captured crashes from a Linxira crash-watch debug workspace. Read the text-only evidence (crash event JSON, backtrace, journal/pacman excerpts with tags and time windows), reconstruct facts, correlate crashes, write notes.md with YAML frontmatter, and resolve/archive through the CLI. Use when asked to investigate a crash, work a crash-watch backlog batch, or explain a systemd-coredump entry."
skill_class: workflow
load_policy: conditional
risk_tags: []
---

# Crash diagnosis (crash-watch)

Linxira `crash-watch` captures crashes into a **text-only** debug workspace and
notifies the user. The agent is only woken on **explicit request** — nothing in
this flow wakes an agent on its own. This skill is the agent-side SOP for both a
direct crash session and an accumulated-batch session.

## Notification choices (what woke you)

The crash notification offers:

- **立即解决** (`investigate`) — process the current crash directly in its own
  session.
- **积攒** (`pin`) — add the current crash to `backlog.json` at 0 token cost.
- **统一处理** (`batch`) — pin the current crash and open one batch session for
  all accumulated backlog items in one conversation.
- **复制提示词** (`copy`) — copy a ready-to-paste `zetacode` command.
- **静音** (`mute`) — ignore future crashes of that program.

## Where the evidence is

The debug workspace (default `~/Linxira/debug`) is a git repo of text only:

```text
<ws>/
├── INDEX.md                    # generated overview: pinned / pending / archive pointer
├── backlog.json                # pinned items with severity + reason
├── mute.json                   # per-program mute list
├── archive/
│   ├── INDEX.md                # generated archive index (batches, tags, log paths)
│   └── <YYYY-MM>/
│       └── <date>-<slug>/      # closed batch moved out of batches/
│           ├── events/*.json
│           ├── backtrace.txt
│           ├── logs/           # journal / pacman excerpts (text-only, dated)
│           └── notes.md
└── batches/
    └── <date>-<slug>/
        ├── events/*.json       # org.linxira.crash-event.v1 records (with logs[])
        ├── backtrace.txt       # text evidence (no raw dump)
        ├── logs/
        │   ├── journal-<event-id>.txt
        │   └── pacman-<event-id>.txt
        ├── notes.md            # ← your conclusion goes here (YAML frontmatter)
        └── patch/
```

- Raw core dumps are **not** here. `dumpRef` (e.g. `coredumpctl:abcd1234`)
  points at systemd-coredump's own store. Never copy a raw dump into the
  workspace or into git.
- Severity: `S0` system core / driver, `S1` Linxira component, `S2` other.
  `triage.reason` records why the state changed (`auto-core` / `auto-driver` /
  `auto-linxira` / `auto-user` / `user-pin` / `mute` / `dedupe`). Read it before
  re-deciding anything — the state may already be deliberate.
- One batch is one program. If a program crashed several times, the batch holds
  several `events/*.json`; reconcile them together.
- Each event has a `logs[]` list of refs, not a boolean. Every ref records
  `source` (`journal` or `pacman`), workspace-relative `path`, `tags`,
  `since`, and `until`. Read every ref's file: the header repeats the event id,
  exe, source, time window, and tags, followed by the excerpt or an explicit
  unavailable/empty note. Cite the log path **and** its tags in your notes; never
  reduce evidence to "has log".

## Route

1. **Read the batch** — every `events/*.json` for `exe`, `signal`, `pkg`,
   `pkgRepo`, `driverRelated`/`driverHint`, `repeat`, `severity`, `triage`,
   and `logs[]`; then `backtrace.txt` and every referenced log file under
   `logs/`.
2. **Read the log time windows** — for each `logs[]` ref, open the journal
   excerpt (`journal-<event-id>.txt`) and pacman excerpt
   (`pacman-<event-id>.txt`), note their `since`..`until` window and tags
   (`journal`, `pacman`, `changes`, `time-window`, `severity:*`, `exe:*`), and
   check whether package changes in that period line up with the crash. If a
   file says journalctl was unavailable/empty (for example missing
   `systemd-journal` group) or no pacman lines matched, say so explicitly.
3. **Correlate across batches** — in an accumulated-batch session (or when
   `INDEX.md`/`backlog.json` shows several recent events), compare timestamps
   and tags across the involved batches. Overlapping windows, shared
   `exe:*`/`severity:*` tags, or package changes in the same period can reveal
   that one period of changes caused several consecutive problems. Treat that
   as a hypothesis backed by the log paths and tags you cite.
4. **Establish facts, do not guess** — if a shell tool is available, read the
   dump's text form with read-only `coredumpctl` (for example
   `coredumpctl info <dumpRef>`); if you are in the read-only lane (no shell),
   work from `backtrace.txt` and the captured log excerpts alone and say so.
   Never copy the raw dump into the workspace or into git.
5. **Locate the frame** — map the crashing frame to its package and file.
   - A **driver** frame (`libGL*` / `libEGL*` / `libvulkan*` / `nvidia*` /
     `amdgpu*` / `i915*` / `libdrm*`) is actionable even inside a user program —
     call it out.
   - If `pkgRepo == linxira`, the fix belongs to a Linxira repo — name which one.
6. **Decide** — for each crash decide whether it is (a) a known/upstream-tracked
   bug, (b) a Linxira-side bug, (c) a local/environment issue, or (d) a duplicate
   of an already-pinned `exe` (or part of a shared-cause cluster). Prefer "not
   worth escalating" over a speculative report.
7. **Write `notes.md`** in each batch dir. It must start with YAML frontmatter:
   ```yaml
   ---
   tags: [kwin, journal, time-window, exe:kwin_wayland]
   status: open
   ---
   ```
   Keep `tags` meaningful for retrieval (program, subsystem, source tags, shared
   cause, related event ids). Keep `status: open` until fixed, then change it to
   `resolved`. Below the frontmatter write: facts (exe / signal / pkg / frame),
   evidence log paths **and tags** (and backtrace path), the likely cause with
   the supporting evidence, and a recommendation/fix (fix / pin / ignore /
   report / needs-repro). Keep it short. If a batch already has `notes.md`
   without frontmatter, leave that file untouched and write your notes in a new
   file or update only if explicitly asked — the archive code never rewrites
   notes.
8. **Resolve and archive** — after fixing or deciding an event is resolved, run
   `linxira-crash resolve <id>` (it marks the event investigated, removes it
   from `backlog.json`, and writes `INDEX.md`). Do **not** move or delete batch
   directories by hand: the periodic archive mechanism (and
   `linxira-crash archive`) moves batches whose events are all closed and older
   than the retention window into `archive/<YYYY-MM>/<batch-name>/`, rewrites
   `logs[].path`, and updates `archive/INDEX.md`. Never delete logs, notes,
   backtraces, or batch files.

## Discipline

- **Read-only by default.** Do not modify the system, install packages, or edit
  anything outside the workspace. Run only the documented `linxira-crash`
  commands when asked to resolve/archive.
- **No uploads.** Analysis is local; never file an upstream report or send crash
  content anywhere without the user's explicit approval — and check for a
  duplicate first.
- **No shell gymnastics.** Use the file-read / grep / glob tools and the fixed
  read-only `coredumpctl` commands; never build arbitrary shell.
- **Insufficient evidence is a valid answer.** If the backtrace is missing, the
  binary is stripped, or symbols/logs are unavailable, state exactly what is
  missing instead of inventing a cause.
