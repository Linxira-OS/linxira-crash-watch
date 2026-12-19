# linxira-crash-watch · Agent 开发规范

> **档位**:A · 系统源仓
> **本仓职责**:崩溃捕获、分级/分流、以及**经用户许可**的 agent 唤醒。
> 通用约束见工作区总纲 `f:\Linxira-OS\AGENTS.md` 与发布规范 `linxira-os/docs/RELEASE_STANDARD.md`;
> 本文只写本仓特有内容。设计依据见 `document/crash-watch-design.md`。

## 职责与边界

- 监视 `systemd-coredump`(经 `coredumpctl`),把崩溃落成**纯文本**事件、弹桌面通知,
  并在通知长时间无人处理时**按级别自动分流**。捕获 / 通知 / 分流全程 **0 token**。
- **只有用户显式触发**才唤醒 agent;唤醒一律 exec **`zetacode`**(系统注册名,由
  `packages/packages/linxira-zeta-c-bin` 的 `provides=('zetacode')` 提供),**绝不写 `zeta`/`omp`**。
- 运行身份是 **systemd 用户服务**(`systemctl --user`),**不是 root 系统服务**;无特权、无网络、无任意 shell。
- 采集服务本身不启动 agent;通知动作或 `investigate`/`open` 通过 systemd 用户管理器创建独立的
  transient unit 来运行 `zetacode`,避免继承采集服务单元的加固限制(Zeta 本身没有 Linxira 沙箱)。
- 与 agent 的唯一契约是 **debug 工作区目录**(默认 `~/Linxira/debug`,git 仓、只存文本);
  两端无 socket、无 HTTP、离线安全。
- 崩溃捕获时把纯文本证据落到批次目录:`backtrace.txt`、`logs/journal-<id>.txt`、
  `logs/pacman-<id>.txt`、带 YAML frontmatter(`tags: []`/`status: open`)的 `notes.md`;
  事件 JSON 用 `logs[]` 记录 `source`/`path`/`tags`/`since`/`until`(不用布尔字段)。
- 通知按钮文案:**立即解决**(当前直接排查)、**积攒**(进 backlog,0 token)、
  **统一处理**(先把当前项积攒再启动 `batch` 单会话处理全部 backlog)、**复制提示词**、**静音**。
- 已关闭批次(事件全部 `ignored`/`investigated`、不在 backlog 且超过保留期)由周期归档或
  `linxira-crash archive` 移到 `archive/<YYYY-MM>/<批次名>/`,改写 `logs[].path` 并更新
  `archive/INDEX.md`;永不删除日志、笔记、backtrace 或批次文件。
- 原始 core dump **不进工作区、不入 git**,只留 `dumpRef`;分析全程本地,不上传、不自动上报上游。

## 目录布局

- `src/linxira_crash_watch/`:`about.py`(注册名/版本)、`config.py`(TOML 配置与时长解析,含
  `[logs]` 窗口与 `[archive]` 保留期)、`events.py`(事件模型 + `logs[]` + 事件库)、
  `triage.py`(S0/S1/S2 分级与分流,纯函数)、`workspace.py`(debug 工作区管理器、backlog、
  `archive/` 移动与索引)、`notify.py`(桌面通知 + 按钮)、`launch.py`(transient user unit 包装)、
  `watcher.py`(`coredumpctl` 采集、日志/backtrace/notes 证据落盘 + 超时分流 + 周期归档)、
  `lanes.py`(三条通道的 argv 构造)、`prompts.py`(direct/open/batch 提示词)、`cli.py`。
- `src/linxira_crash_watch/skills/diagnose-crash/SKILL.md` —— 内置诊断技能(随包);
  `workspace.ensure()` 首次创建时物化到 `<ws>/.agents/skills/`(零安装,agent 标准路径发现)。
- `data/`:`linxira-crash-watch.service`(用户服务单元)、`linxira-crash-watch.preset`
  (安装为 `lib/systemd/user-preset/90-linxira-crash-watch.preset`;首启 `systemctl preset-all`
  按 preset 自启用户服务,同 org 既有 `linxira-update` 模式)、`org.linxira.CrashWatch.desktop`、`.metainfo.xml`。
- `document/crash-watch-design.md` —— 定稿设计稿(权威)。
- `tests/` —— pytest;纯函数策略在无 systemd / 无桌面会话下即可测。

## 关键契约(勿破坏)

- 事件 schema 恒为 `org.linxira.crash-event.v1`(`about.SCHEMA` / `events.SCHEMA`),字段名见设计稿 §6;
  扩展字段 `logs[]`(source/path/tags/since/until)读写向后兼容,不新增 `has_logs` 布尔字段。
- 严重性/分流规则集中在 `triage.py`(纯函数);`watcher.py` 只调用,不得内联另一套判定。
- 唤醒命令只经 `lanes.py` 构造;**无人值守通道默认关**(`[lane.unattended].enabled = false`),
  开启后也只读(`--tools=read,grep,glob,lsp`)。
- 交互式 `open`/`investigate`/`batch`:TTY 中 `os.execvp` 直接运行 `zetacode`(不嵌套终端),
  非 TTY / `--dry-run` 仍用 `plan_lane` 包装;`investigate` 在 TTY exec 前写 investigated 状态。
- 外部命令一律**固定 argv 允许列表**(`coredumpctl`、`pacman -Qoq`/`-Qi`、`journalctl` 固定窗口参数、
  `notify-send`、`git init`、终端 `konsole`/`cosmic-terminal`/`xterm`),**无 shell**;位置参数经
  `_check_arg` 拒绝 `-` 开头的注入;`/var/log/pacman.log` 直接读取并过滤时间戳。
- 运行态去重账本(`seen.json`)写 `$XDG_STATE_HOME/linxira-crash-watch/`,**不写进工作区**。
- 内置技能的物化位置固定为 `<ws>/.agents/skills/diagnose-crash/SKILL.md`(标准 agent 路径);
  只在首次创建时写入,不覆盖既有内容。`notes.md` 首次写证据时创建 frontmatter 模板,之后不覆盖。
- `workspace.archive_closed(...)` 只移动符合条件批次,保留全部文本证据并重写 `logs[].path`;
  守护进程在 `[archive].enabled=true` 时周期调用,`linxira-crash archive [--dry-run]` 显式触发。

## 本地校验

CI(矩阵 python 3.11/3.12/3.13)执行:

```sh
python -m pip install ".[test]"
pytest
python -m compileall -q src
python -m build
python -c "import xml.etree.ElementTree as E; E.parse('data/org.linxira.CrashWatch.metainfo.xml')"
```

CLI 自检:

```sh
linxira-crash status
linxira-crash list --state pending
linxira-crash investigate <id> --dry-run
linxira-crash batch --dry-run
linxira-crash resolve <id> --reason resolved
linxira-crash archive --dry-run
linxira-crash ensure
linxira-crash daemon --once
```

## 版本与发布

- 版本唯一来源是本仓根 `VERSION`(当前 `0.1.0`);`pyproject.toml` 的 `version` 必须同步。
- 改 `VERSION` 触发 `.github/workflows/release.yml`(分支 `main`)自动建 Release,进入 `[linxira]` 全自动链。**禁止手工 bump**。

## 禁区

- 不得让捕获 / 通知 / 自动分流唤醒 agent —— 只有用户显式操作才花 token。
- 不得新增 shell 执行、任意路径/任意 argv 输入;不得删除 core dump;不得让无人值守通道写系统或联网。
- 不得把原始 core dump / 大二进制写入 debug 工作区(工作区只存文本)。
- 不得手工删除日志、笔记、backtrace 或批次文件;归档只能通过 archive 机制移动。
- 不引入 `cachyos` / `aur` / `seafoam`;不直接 `sudo`/`su`/`doas`/`run0`。
- 不 `git add -A`(勿带入 `dist/`、`.pytest_cache/` 等产物)。

## 关联文档

- `README.md`、`document/crash-watch-design.md`。
- 工作区总纲;发布规范;`packages/docs/AGENT-GUIDELINES.md`。