"""按合并后的规则集校验文件创建位置。"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .rules import PROJECT_RULES, Category, RuleSet


class PathError(ValueError):
    """路径为空、包含上跳段或落在项目根之外。"""


@dataclass(frozen=True)
class Decision:
    """一次文件创建位置检查的结论。

    Attributes:
        decision: ``allow`` 或 ``deny``。
        category: 声明的类别名；未声明时为 ``None``。
        path: 规范化后的项目相对路径。
        reason: 面向模型或用户的中文说明。
        suggested_path: 拒绝时建议改用的位置；没有建议时为 ``None``。
        rule: 命中的规则来源，例如 ``docs`` 或 ``deny_globs``。
        severity: ``block`` 或 ``warn``；``warn`` 不阻止写入。

    Examples:
        ```python
        decision = Decision("allow", "docs", "docs/a.md", "符合规则")
        ```
    """

    decision: str
    category: str | None
    path: str
    reason: str
    suggested_path: str | None = None
    rule: str | None = None
    severity: str = "block"

    @property
    def allowed(self) -> bool:
        """判断结论是否为允许。

        Returns:
            bool: ``decision`` 为 ``allow`` 时返回 ``True``。

        Examples:
            ```python
            Decision("allow", None, "a.txt", "").allowed
            ```
        """
        return self.decision == "allow"

    @property
    def blocked(self) -> bool:
        """判断是否应阻止本次写入。

        Returns:
            bool: 拒绝且严重级别为 ``block`` 时返回 ``True``。

        Examples:
            ```python
            Decision("deny", None, "a.txt", "", severity="warn").blocked
            ```
        """
        return self.decision == "deny" and self.severity == "block"

    def as_dict(self) -> dict[str, object]:
        """把结论转换为可序列化的字典。

        Returns:
            dict[str, object]: 含全部字段与派生值 ``allowed``、``blocked`` 的映射。

        Examples:
            ```python
            Decision("allow", "docs", "docs/a.md", "符合").as_dict()["allowed"]
            ```
        """
        return {
            "decision": self.decision,
            "category": self.category,
            "path": self.path,
            "reason": self.reason,
            "suggested_path": self.suggested_path,
            "rule": self.rule,
            "severity": self.severity,
            "allowed": self.allowed,
            "blocked": self.blocked,
        }


def normalize_path(raw: str, root: Path) -> str:
    """把声明路径规范化为项目根内的 POSIX 相对路径。

    Args:
        raw: 用户或模型声明的路径，可为绝对路径或项目相对路径。
        root: 项目根目录。

    Returns:
        str: 以 ``/`` 分隔、不含 ``.`` 与 ``..`` 段的项目相对路径。相对路径会先解析
            符号链接，因此返回的是真实落点，规则按真实路径判定。

    Raises:
        PathError: 路径为空、含空字节、含 ``..`` 段、解析后落在项目根外或没有文件名。

    Examples:
        ```python
        normalize_path("docs/a.md", Path("/repo"))
        ```
    """
    if not isinstance(raw, str) or not raw.strip():
        raise PathError("路径不能为空")
    if "\x00" in raw:
        raise PathError("路径不能包含空字节")
    if raw.endswith("/") or Path(raw).name in {"", ".."}:
        raise PathError(f"路径「{raw}」没有文件名")
    try:
        root_path = Path(root).expanduser().resolve()
        candidate = Path(raw).expanduser()
        if ".." in candidate.parts:
            raise PathError(f"路径「{raw}」包含上跳段「..」")
        target = (root_path / candidate).resolve()
        if not target.is_relative_to(root_path) or target == root_path:
            raise PathError(f"路径「{raw}」不在项目根「{root_path}」内")
        for parent in target.parents:
            if parent == root_path:
                break
            if (parent / ".git").exists() or (parent / PROJECT_RULES).is_file():
                raise PathError(f"路径「{raw}」属于嵌套项目「{parent}」，请在该项目中操作。")
        # 非严格解析可能保留循环链接；逐层确认实际存在的前缀可访问。
        current = target
        while current != root_path:
            try:
                current.stat()
            except FileNotFoundError:
                current = current.parent
            else:
                break
    except (OSError, RuntimeError) as exc:
        raise PathError(f"路径「{raw}」无法解析：{exc}") from exc
    return target.relative_to(root_path).as_posix()


def matches_any(path: str, patterns: tuple[str, ...], *, case_sensitive: bool = True) -> str | None:
    """返回第一个匹配目标路径的 glob。

    Args:
        path: 项目相对 POSIX 路径。
        patterns: 规则中的 glob 列表。
        case_sensitive: True 按大小写匹配（默认），False 忽略大小写。

    Returns:
        str | None: 命中的 glob；都不匹配时返回 ``None``。

    Examples:
        ```python
        matches_any("docs/a.md", ("docs/**",))
        ```
    """
    target = PurePosixPath(path)
    for pattern in patterns:
        if target.full_match(pattern, case_sensitive=case_sensitive):
            return pattern
    return None


def suggest_path(category: Category, path: str) -> str | None:
    """按类别的首选目录给出建议位置。

    Args:
        category: 命中的类别。
        path: 当前声明的项目相对路径。

    Returns:
        str | None: 建议路径；类别未设置 ``preferred`` 时返回 ``None``。

    Examples:
        ```python
        suggest_path(Category("docs", "", ("docs/**",), "docs"), "notes/a.md")
        ```
    """
    preferred = category.preferred.strip()
    if not preferred:
        return None
    return (PurePosixPath(preferred) / PurePosixPath(path).name).as_posix()


def _decide(
    rules: RuleSet,
    decision: str,
    category: str | None,
    path: str,
    reason: str,
    suggested: str | None,
    rule: str,
    severity: str,
) -> Decision:
    """构造结论，并在全局警告模式下把阻止降级为警告。

    Args:
        rules: 合并后的规则集。
        decision: ``allow`` 或 ``deny``。
        category: 声明的类别名。
        path: 规范化后的路径。
        reason: 中文说明。
        suggested: 建议位置。
        rule: 规则来源。
        severity: ``block`` 或 ``warn``。

    Returns:
        Decision: 构造好的检查结论。

    Examples:
        ```python
        _decide(rules, "allow", "docs", "docs/a.md", "符合", None, "docs", "block")
        ```
    """
    if decision == "deny" and rules.mode == "warn":
        severity = "warn"
    return Decision(decision, category, path, reason, suggested, rule, severity)


def check(rules: RuleSet, category: str | None, raw_path: str, root: Path) -> Decision:
    """按合并后的规则检查一次文件创建。

    Args:
        rules: 合并后的规则集。
        category: 声明的文件类别；``None`` 或空串表示未声明。
        raw_path: 声明的目标路径。
        root: 项目根目录。

    Returns:
        Decision: 允许或拒绝结论。路径错误与禁止目录始终阻止，其余拒绝可按规则降为警告。

    Examples:
        ```python
        check(rules, "docs", "docs/a.md", Path("/repo"))
        ```
    """
    try:
        path = normalize_path(raw_path, root)
    except PathError as exc:
        return Decision("deny", category or None, raw_path.strip(), str(exc), rule="path")

    # 同时检查请求路径和真实落点，防止在禁止目录与允许目录之间借用链接。
    base = Path(root).expanduser().resolve()
    requested = base / Path(raw_path).expanduser()
    paths = [path]
    if requested.is_relative_to(base):
        paths.append(requested.relative_to(base).as_posix())
    for location in dict.fromkeys(paths):
        denied = matches_any(location, rules.deny_globs, case_sensitive=sys.platform != "darwin")
        if denied is not None:
            reason = f"路径「{location}」命中禁止写入的规则「{denied}」。"
            return Decision("deny", category or None, path, reason, rule="deny_globs")

    name = (category or "").strip() or None
    available = "、".join(sorted(rules.categories))
    if name is None:
        reason = f"创建文件必须声明类别。可用类别：{available}。"
        if rules.missing_category == "allow":
            return _decide(
                rules,
                "allow",
                None,
                path,
                "未声明类别，当前规则允许。",
                None,
                "missing_category",
                "warn",
            )
        return _decide(rules, "deny", None, path, reason, None, "missing_category", "block")

    found = rules.categories.get(name)
    if found is None:
        if rules.unknown_category == "allow":
            return _decide(
                rules,
                "allow",
                name,
                path,
                "未知类别，当前规则允许。",
                None,
                "unknown_category",
                "warn",
            )
        reason = f"未知类别「{name}」。可用类别：{available}。"
        return _decide(rules, "deny", name, path, reason, None, "unknown_category", "block")

    if matches_any(path, found.allowed) is not None:
        reason = f"「{path}」符合类别「{name}」的允许位置。"
        return _decide(rules, "allow", name, path, reason, None, name, found.severity)

    suggestion = suggest_path(found, path)
    allowed = "、".join(found.allowed) or "（未配置）"
    reason = f"类别「{name}」不允许「{path}」。允许的位置：{allowed}。"
    if suggestion is not None:
        reason += f"建议改放到「{suggestion}」。"
    return _decide(rules, "deny", name, path, reason, suggestion, name, found.severity)
