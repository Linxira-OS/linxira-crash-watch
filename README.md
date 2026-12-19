# Linxira Crash Watch

Linxira Crash Watch watches `systemd-coredump`, records text-only crash events,
shows an actionable notification, and — only when the user asks — hands a crash
to the Zeta agent (`zetacode`) inside a local debug workspace.

Capture, notification, and timeout triage all cost **zero tokens**. The agent is
never launched automatically.

## How it works

```
crash → [user service linxira-crash-watch]
          → writes batches/<date>-<slug>/events/<id>.json
            (+ backtrace.txt, logs/journal-<id>.txt, logs/pacman-<id>.txt, notes.md)
          → notification [立即解决 / 积攒 / 统一处理 / 复制提示词 / 静音]
          → after the timeout (default 6h), auto-triage by severity (0 token)
                       ↓ user action
             exec zetacode --cwd <debug workspace> "<prompt> @<event file|batch manifest>"
```

Notification actions: **立即解决** investigates the current crash directly;
**积攒** adds it to `backlog.json` at 0 token cost; **统一处理** pins the
current crash and opens one batch session for all accumulated backlog items;
**复制提示词** copies the ready-to-paste command; **静音** mutes the program.

The watcher and the agent share only the debug workspace directory — no socket,
no HTTP, offline-safe.

## Logs, notes, and archive

- Each event keeps `logs[]` refs (no boolean): every ref records `source`
  (`journal` or `pacman`), a workspace-relative `path`, `tags`, `since`, and
  `until`. `journalctl` and `/var/log/pacman.log` excerpts are captured at
  crash time around a configurable window (default 15m before / 2m after) and
  written as text-only files under `batches/<date>-<slug>/logs/`. Unavailable
  or empty sources still produce a file with a metadata header explaining why.
- `backtrace.txt` stores the `coredumpctl info` text (or a header note when
  empty); `notes.md` is created on first evidence write with YAML frontmatter
  (`tags: []`, `status: open`) and is never overwritten.
- `linxira-crash resolve <id> [--reason TEXT]` marks an event investigated,
  removes it from the backlog, and writes `INDEX.md`.
- Closed, old, non-backlog batches are moved by the periodic archive mechanism
  (or `linxira-crash archive [--dry-run]`) to
  `archive/<YYYY-MM>/<batch-name>/`; `logs[].path` refs are rewritten and
  `archive/INDEX.md` lists archived events with tags from log refs and notes
  frontmatter. Logs, notes, and backtraces are never deleted.

## Severity and triage

- **S0** — core component (systemd, dbus, X, desktop shell/compositor, mesa,
  pipewire, NetworkManager, display manager, polkit, pacman, btrfs-progs) or a
  driver-related crash → pinned.
- **S1** — a Linxira-authored component → pinned.
- **S2** — ordinary third-party/user software → ignored by default, but escalated
  to pinned when driver-related, high-frequency, on a critical path, or the
  program was pinned before.

Auto-triage only changes state; it never wakes the agent. Every decision records
a `triage.reason` and is reversible with `restore`.

## Safety boundary

- The crash-watch service is an unprivileged systemd user service: no root, no
  network, no arbitrary shell. The service itself never runs the agent. System
  paths stay read-only (`ProtectSystem=strict`); the user's home remains
  writable so the workspace and state directories can be created on first run.
- On an explicit user action (notification button or CLI), it asks the systemd
  user manager for a transient user unit, so `zetacode` runs as the normal user
  with full user permissions — no sandbox is inherited from the crash-watch
  service.
- Raw core dumps stay in systemd-coredump's store; only a `dumpRef` is recorded;
  agent session transcripts under `.zeta/sessions/` are gitignored tool state.
- Analysis is local; nothing is uploaded and no upstream report is filed.
- The unattended lane is off by default and, when enabled, uses a read-only tool
  set (`read,grep,glob,lsp`).
- On COSMIC, clicking the notification card only triggers the first action; use
  the CLI (`linxira-crash open` or `linxira-crash investigate <id>`) to pick an
  explicit action.

## Usage

```bash
linxira-crash status                       # workspace, config, event counts
linxira-crash list --state pending
linxira-crash pin <id>                     # backlog only, 0 token
linxira-crash ignore <id>
linxira-crash restore <id>
linxira-crash mute <program> | --list | --off <program>
linxira-crash investigate <id>             # launches zetacode on one event (spends tokens)
linxira-crash batch [--dry-run]            # one session for all backlog items (spends tokens)
linxira-crash resolve <id> [--reason TEXT] # mark resolved + remove from backlog (0 token)
linxira-crash archive [--dry-run]          # move closed old batches to archive/ (0 token)
linxira-crash ensure                       # ensure workspace and print its path (0 token)
linxira-crash open                         # open zetacode in the debug workspace (spends tokens)
linxira-crash daemon --interval 60         # what the user service runs
```

On a TTY (for example a Welcome-launched terminal), `open`, `investigate`, and
`batch` exec `zetacode` directly in the current terminal; non-TTY and
`--dry-run` invocations keep the terminal-wrapped `plan_lane` behavior used by
notification transient units.

## Configuration

`~/.config/linxira/crash-watch.toml`:

```toml
[workspace]
path = "~/Linxira/debug"

[triage]
timeout          = "6h"
repeat_threshold = 3

[escalate]
driver_related = true

[logs]
before = "15m"
after  = "2m"

[archive]
enabled = true
after   = "30d"

[lane.unattended]
enabled  = false
schedule = "04:00"
tools    = "read,grep,glob,lsp"
```

See [`document/crash-watch-design.md`](document/crash-watch-design.md) for the
full design.

## Development

Python 3.11 or newer is required.

```bash
python -m pip install -e ".[test]"
pytest
python -m compileall -q src
python -m build
```

---

## 简体中文

Linxira Crash Watch 监视 `systemd-coredump`,把崩溃记录为纯文本事件、弹出带按钮的通知,
并且**只在用户主动触发时**才把崩溃交给 Zeta agent(`zetacode`)在本地 debug 工作区里排查。

捕获、通知、超时自动分流全程 **0 token**;agent 绝不会被自动启动。

## 工作原理

```
崩溃 → [用户服务 linxira-crash-watch]
        → 写 batches/<日期>-<slug>/events/<id>.json
          (+ backtrace.txt、logs/journal-<id>.txt、logs/pacman-<id>.txt、notes.md)
        → 通知 [立即解决 / 积攒 / 统一处理 / 复制提示词 / 静音]
        → 超时(默认 6h)后按级别自动分流(0 token)
                     ↓ 用户操作
        exec zetacode --cwd <debug 工作区> "<提示词> @<事件文件|批次清单>"
```

通知动作:**立即解决**直接处理当前崩溃;**积攒**把当前崩溃加入 `backlog.json`(0 token);
**统一处理**先把当前崩溃积攒起来,再用一个会话处理全部积攒项;**复制提示词**复制可直接粘贴的命令;
**静音**静音该程序。

监视端与 agent 只通过 debug 工作区目录解耦 —— 无 socket、无 HTTP、离线安全。

## 日志、笔记与归档

- 每个事件用 `logs[]` 记录日志引用(不是布尔字段):每条含 `source`(`journal` 或 `pacman`)、
  工作区相对 `path`、`tags`、`since`、`until`。崩溃发生时按可配置窗口(默认前 15m / 后 2m)
  采集 `journalctl` 与 `/var/log/pacman.log` 摘录,以纯文本写入
  `batches/<日期>-<slug>/logs/`;来源缺失或为空也会写文件,并在头部说明原因。
- `backtrace.txt` 保存 `coredumpctl info` 文本(为空时写头部说明);首次写证据时创建带 YAML
  frontmatter(`tags: []`、`status: open`)的 `notes.md`,之后绝不覆盖既有笔记。
- `linxira-crash resolve <id> [--reason TEXT]` 把事件标记为 investigated(默认原因
  `resolved`)、移出 backlog 并写 `INDEX.md`。
- 已关闭(全部 ignored/investigated)、不在 backlog 且超过保留期的批次,由守护进程周期归档或
  `linxira-crash archive [--dry-run]` 移到 `archive/<YYYY-MM>/<批次名>/`,同时改写
  `logs[].path` 并更新 `archive/INDEX.md`(汇总事件、日志 tags 与 notes frontmatter tags)。
  日志、笔记与 backtrace 永不删除。

## 分级与分流

- **S0** —— 核心组件(systemd、dbus、X、桌面 shell/合成器、mesa、pipewire、
  NetworkManager、显示管理器、polkit、pacman、btrfs-progs)或驱动相关崩溃 → Pin。
- **S1** —— Linxira 自研组件 → Pin。
- **S2** —— 普通第三方/用户软件 → 默认忽略;但驱动相关、高频、关键路径、或曾被 Pin
  时升级为 Pin。

自动分流只改状态,绝不唤醒 agent;每条决策写入 `triage.reason`,可用 `restore` 撤销。

## 安全边界

- crash-watch 服务是无特权的 systemd 用户服务:无 root、无网络、无任意 shell;
  服务自身绝不运行 agent。系统路径保持只读(`ProtectSystem=strict`),用户 home
  保持可写,以便首次运行时创建 workspace 与 state 目录。
- 仅在用户显式操作(通知按钮或 CLI)时,向 systemd 用户管理器申请一个临时用户单元,
  让 `zetacode` 以普通用户身份运行并拥有完整用户权限 —— 不继承 crash-watch 服务的沙箱。
- 原始 core dump 留在 systemd-coredump 的 store 里,只记录 `dumpRef`;
  `.zeta/sessions/` 下的 agent 会话记录属于工具状态,已加入 gitignore。
- 分析全程本地;不上传、不自动上报上游。
- 无人值守通道默认关闭;开启后也只使用只读工具集(`read,grep,glob,lsp`)。
- 在 COSMIC 上点击通知卡片只会触发第一个动作;需要选择其他动作时请用 CLI
  (`linxira-crash open` 或 `linxira-crash investigate <id>`)。

## 用法

```bash
linxira-crash status                       # 工作区、配置、事件计数
linxira-crash list --state pending
linxira-crash pin <id>                     # 只进 backlog,0 token
linxira-crash ignore <id>
linxira-crash restore <id>
linxira-crash mute <program> | --list | --off <program>
linxira-crash investigate <id>             # 对单个事件启动 zetacode(花 token)
linxira-crash batch [--dry-run]            # 一个会话统一处理 backlog(花 token)
linxira-crash resolve <id> [--reason TEXT] # 标记已解决并移出 backlog(0 token)
linxira-crash archive [--dry-run]          # 把已关闭旧批次移入 archive/(0 token)
linxira-crash ensure                       # 确保工作区存在并打印路径(0 token)
linxira-crash open                         # 在调试工作区打开 zetacode(花 token)
linxira-crash daemon --interval 60         # 用户服务实际运行的命令
```

在 TTY 中(例如 Welcome 启动的终端),`open`、`investigate`、`batch` 会直接在当前终端
`exec zetacode`;非 TTY 与 `--dry-run` 仍使用 `plan_lane` 的终端包装行为(供通知的
transient unit 使用)。

## 配置

`~/.config/linxira/crash-watch.toml`:

```toml
[workspace]
path = "~/Linxira/debug"

[triage]
timeout          = "6h"
repeat_threshold = 3

[escalate]
driver_related = true

[logs]
before = "15m"
after  = "2m"

[archive]
enabled = true
after   = "30d"

[lane.unattended]
enabled  = false
schedule = "04:00"
tools    = "read,grep,glob,lsp"
```

完整设计见 [`document/crash-watch-design.md`](document/crash-watch-design.md)。

## 开发

需要 Python 3.11 或更新版本。

```bash
python -m pip install -e ".[test]"
pytest
python -m compileall -q src
python -m build
```