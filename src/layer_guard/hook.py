"""写入前 hook：新建文件必须已有 layer-guard 回执。

适配 Claude Code ``PreToolUse`` 的 stdin/stdout JSON 协议；DeepSeek Harness 等
通过 Claude Code hook 适配层调用时同样适用。所有目标都必须在项目内，
已有文件编辑保留目录限制，新建文件还要核对回执及当前规则。
"""

from __future__ import annotations

import json
import re
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from .check import check
from .receipts import ReceiptError, lookup
from .rules import RuleSet, find_project_root, load_rules

_WRITE_TOOLS = frozenset({"write", "edit", "multiedit", "notebookedit", "apply_patch"})
_PATH_KEYS = ("file_path", "path", "notebook_path")
# apply_patch 补丁里的目标声明行。更新和删除的是已存在文件，hook 会直接放行；
# 列出它们是为了不把纯编辑补丁误判成「认不出目标」。
_PATCH_TARGET = re.compile(
    r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.MULTILINE
)


@dataclass(frozen=True)
class Verdict:
    """hook 对一次写入的结论。

    Attributes:
        allow: 是否放行本次写入。
        reason: 拒绝时返回给模型的原因。

    Examples:
        ```python
        Verdict(True).allow
        ```
    """

    allow: bool
    reason: str = ""


def _tool_name(payload: dict[str, object]) -> str:
    """读取工具名并统一为小写。

    Args:
        payload: hook 收到的工具调用数据。

    Returns:
        str: 小写工具名；缺失时为空字符串。

    Examples:
        ```python
        _tool_name({"tool_name": "Write"})
        ```
    """
    for key in ("tool_name", "tool", "name"):
        value = payload.get(key)
        if isinstance(value, str):
            return value.lower()
    return ""


def _target_paths(payload: dict[str, object], tool: str) -> list[str]:
    """从工具参数中取本次写入涉及的目标文件路径。

    除常见路径字段外，``apply_patch`` 还会解析补丁文本里的 ``*** Add File:``、
    ``*** Update File:``、``*** Delete File:`` 与 ``*** Move to:`` 行；其他工具不
    解析文本，避免把文件内容误当成路径。

    Args:
        payload: hook 收到的工具调用数据。
        tool: 已统一为小写的工具名。

    Returns:
        list[str]: 原始路径字符串列表；无法识别时为空列表。

    Examples:
        ```python
        _target_paths({"tool_input": {"file_path": "docs/a.md"}}, "write")
        ```
    """
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = payload
    paths: list[str] = []
    for key in _PATH_KEYS:
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            paths.append(value)
    if tool == "apply_patch":
        for value in tool_input.values():
            if isinstance(value, str):
                paths.extend(line.strip() for line in _PATCH_TARGET.findall(value))
    return paths


def _payload_cwd(payload: dict[str, object]) -> Path:
    """读取调用方工作目录。

    Args:
        payload: hook 收到的工具调用数据。

    Returns:
        Path: 写入工具载荷中的绝对工作目录。

    Raises:
        ValueError: 缺少绝对工作目录。

    Examples:
        ```python
        _payload_cwd({"cwd": "/tmp"})
        ```
    """
    raw = payload.get("cwd")
    if not isinstance(raw, str) or not Path(raw).is_absolute():
        raise ValueError("写入事件需要绝对工作目录 cwd。")
    return Path(raw)


def evaluate(
    payload: dict[str, object],
    cwd: Path,
    now: float | None = None,
) -> Verdict:
    """判断一次工具调用是否放行。

    非写入工具直接放行。写入时逐项检查真实路径、当前规则及新建文件的回执。
    无法确认写入目标或项目边界时拒绝本次调用。

    Args:
        payload: hook 收到的工具调用数据。
        cwd: 调用方工作目录，用于定位项目根。
        now: 当前时间；省略时使用系统时间。

    Returns:
        Verdict: 放行结论与拒绝原因。

    Examples:
        ```python
        evaluate({"tool_name": "Read"}, Path("/repo")).allow
        ```
    """
    tool = _tool_name(payload)
    if tool not in _WRITE_TOOLS:
        return Verdict(True)
    raws = _target_paths(payload, tool)
    if not raws:
        return Verdict(
            False,
            "无法识别本次写入的目标文件，layer-guard 无法校验。\n"
            "请让宿主适配器在 tool_input 中提供 file_path 或 path；"
            "apply_patch 需要保留补丁原文。",
        )
    try:
        if not cwd.is_absolute() or not cwd.is_dir():
            return Verdict(False, "无法确定有效的项目工作目录。")
        root = find_project_root(cwd)
        rules = load_rules(project_root=root)
        for raw in raws:
            verdict = _evaluate_path(raw, cwd, root, rules, now)
            if not verdict.allow:
                return verdict
    except (OSError, RuntimeError, ValueError, ReceiptError) as exc:
        return Verdict(False, f"layer-guard 无法确认写入范围：{exc}")
    return Verdict(True)


def _evaluate_path(raw: str, cwd: Path, root: Path, rules: RuleSet, now: float | None) -> Verdict:
    """判断单个目标路径是否放行。

    Args:
        raw: 工具参数中的原始路径。
        cwd: 工具调用的工作目录。
        root: 已解析的项目根目录。
        rules: 本次工具调用使用的合并规则。
        now: 当前时间；省略时使用系统时间。

    Returns:
        Verdict: 放行结论与拒绝原因。

    Examples:
        ```python
        _evaluate_path("docs/a.md", root, root, load_rules(project_root=root), None).allow
        ```
    """
    candidate = cwd / Path(raw).expanduser()
    decision = check(rules, None, str(candidate), root)
    if decision.rule in {"path", "deny_globs"}:
        return Verdict(False, decision.reason)
    relative = decision.path
    target = root / relative
    try:
        info = target.stat()
    except FileNotFoundError:
        pass
    else:
        if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
            return Verdict(False, f"「{relative}」不是独立的普通文件，无法确认写入范围。")
        return Verdict(True)
    found = lookup(target, now)
    if found is not None and found.root == str(root) and found.path == str(target):
        current = check(rules, found.category, str(target), root)
        if current.path == relative and not current.blocked:
            return Verdict(True)
        return Verdict(False, f"回执不符合当前项目规则：{current.reason}")
    if decision.allowed:
        return Verdict(True)
    reason = (
        f"新建文件「{relative}」尚未声明类别和位置。\n"
        f"{decision.reason}\n"
        "先调用 layer-guard MCP 的 check_file_creation，传入 category、path 和项目绝对目录 root，"
        "通过后重试本次写入。"
    )
    return Verdict(False, reason)


def main(argv: list[str] | None = None) -> int:
    """读取 stdin 的 hook 载荷并输出放行或拒绝结论。

    Args:
        argv: 命令行参数；当前未使用。

    Returns:
        int: 始终为 ``0``，拒绝时通过 JSON 表达。

    Examples:
        ```python
        main([])
        ```
    """
    del argv
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or not _tool_name(payload):
            raise ValueError("缺少工具名。")
        if _tool_name(payload) not in _WRITE_TOOLS:
            return 0
        verdict = evaluate(payload, _payload_cwd(payload))
    except (ValueError, OSError, RecursionError) as exc:
        verdict = Verdict(False, f"layer-guard 无法解析工具事件：{exc}")
    if verdict.allow:
        return 0
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": verdict.reason,
        }
    }
    print(json.dumps(output, ensure_ascii=False))
    return 0
