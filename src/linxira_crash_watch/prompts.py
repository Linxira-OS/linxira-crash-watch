"""Shared agent prompts and command rendering for crash-watch."""

from __future__ import annotations

import shlex
from pathlib import Path

from .lanes import LANE_INTERACTIVE, build_agent_argv

PROMPT = (
    "排查这批崩溃:先读事件与 backtrace,并读取事件 logs[] 引用的日志片段"
    "(journal / pacman 摘录,含时间窗口与 tags),把同一时段的变化与崩溃关联起来;"
    "再建立事实(复现条件、是否驱动相关),判断是否值得上报上游;"
    "把带 YAML frontmatter(tags/status)的结论写入批次 notes.md;"
    "修复后运行 linxira-crash resolve <id>,归档交给 linxira-crash archive,不要手工删除日志或批次。"
    "系统配置能力若已安装见 /usr/share/linxira/agent/skills/linxira-config/SKILL.md;"
    "需要机器可读清单时运行 linxira-config capabilities --json。"
)

OPEN_PROMPT = (
    "这里是 Linxira 调试工作区,用于修复系统/崩溃问题。"
    "先读 INDEX.md、backlog.json 与 archive/INDEX.md,并参考 diagnose-crash 技能;"
    "读取事件 logs[] 引用(含时间窗口与 tags),对比多个崩溃是否由同一时段的变化引起;"
    "把事实、证据路径/tags 与结论写入带 YAML frontmatter(tags/status)的批次 notes.md;"
    "先建立事实,除非用户明确要求,否则只出结论、不改系统;"
    "修复后运行 linxira-crash resolve <id>,归档交给 linxira-crash archive。"
    "系统配置能力若已安装见 /usr/share/linxira/agent/skills/linxira-config/SKILL.md;"
    "需要机器可读清单时运行 linxira-config capabilities --json。"
)

BATCH_PROMPT = (
    "统一处理 backlog 中积攒的全部崩溃:阅读清单与每个事件及其 logs[] 日志片段"
    "(journal / pacman,注意时间窗口与 tags),跨批次比较时间戳与标签,"
    "判断是否同一时段的变化导致连续问题;逐个批次建立事实并把结论写入带 YAML "
    "frontmatter(tags/status)的 notes.md;每个修复后运行 linxira-crash resolve <id>;"
    "归档交给 linxira-crash archive 机制,不要手工删除日志或批次文件。"
    "系统配置能力若已安装见 /usr/share/linxira/agent/skills/linxira-config/SKILL.md;"
    "需要机器可读清单时运行 linxira-config capabilities --json。"
)


def agent_argv(workspace: str | Path, evidence: str | Path) -> list[str]:
    return build_agent_argv(
        LANE_INTERACTIVE,
        str(workspace),
        PROMPT,
        evidence=str(evidence),
    )


def command_text(workspace: str | Path, evidence: str | Path) -> str:
    """A copy-pasteable zetacode command for notifications/clipboard."""
    return shlex.join(agent_argv(workspace, evidence))
