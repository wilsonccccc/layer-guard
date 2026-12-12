"""加载全局与项目文件放置规则，并按项目优先合并。"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

PROJECT_RULES = Path(".agents/layer-guard/rules.toml")
SUPPORTED_VERSION = 1
_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")

_ALLOWED_ROOT = frozenset({"version", "defaults", "categories"})
_ALLOWED_DEFAULTS = frozenset({"mode", "unknown_category", "missing_category", "deny_globs"})
_ALLOWED_CATEGORY = frozenset({"description", "allowed", "preferred", "severity"})
_SEVERITIES = frozenset({"block", "warn"})
_DECISIONS = frozenset({"deny", "allow"})


class RuleError(ValueError):
    """规则文件缺失、格式错误或取值非法。"""


@dataclass(frozen=True)
class Category:
    """一个文件类别的放置规则。

    Attributes:
        name: 类别标识，例如 ``docs``。
        description: 面向用户的中文说明。
        allowed: 相对于项目根目录的 glob 列表。
        preferred: 建议目录；可以是绝对路径，例如 ``/tmp``。
        severity: ``block`` 表示拒绝，``warn`` 表示只提示。
    """

    name: str
    description: str
    allowed: tuple[str, ...]
    preferred: str
    severity: str = "block"


@dataclass(frozen=True)
class RuleSet:
    """合并后的规则集合。

    Attributes:
        categories: 类别名到类别规则的映射。
        deny_globs: 任何类别都不能写入的路径。
        unknown_category: 未知类别的处理方式，``deny`` 或 ``allow``。
        missing_category: 未声明类别的处理方式，``deny`` 或 ``allow``。
        mode: 全局模式，``enforce`` 或 ``warn``。
        sources: 实际读取的规则文件，按优先级从低到高排列。
    """

    categories: dict[str, Category]
    deny_globs: tuple[str, ...]
    unknown_category: str
    missing_category: str
    mode: str
    sources: tuple[Path, ...]


def global_rules_path() -> Path:
    """返回全局规则文件路径。

    ``LAYER_GUARD_HOME`` 存在时，以其指向的目录作为规则目录。

    Returns:
        Path: 默认是 ``~/.agents/layer-guard/rules.toml``。

    Examples:
        >>> global_rules_path().name
        'rules.toml'
    """
    override = os.environ.get("LAYER_GUARD_HOME")
    base = Path(override).expanduser() if override else Path.home() / ".agents" / "layer-guard"
    return base / "rules.toml"


def find_project_root(start: Path) -> Path:
    """从起始目录向上查找项目根。

    优先返回包含项目规则文件的目录，其次返回包含 ``.git`` 的目录；
    两者都不存在时返回起始目录本身。

    Args:
        start: 起始路径，通常是当前工作目录或待检查文件所在目录。

    Returns:
        Path: 解析后的绝对路径。

    Examples:
        >>> find_project_root(Path.cwd()).is_absolute()
        True
    """
    current = start.expanduser().resolve()
    if current.is_file():
        current = current.parent
    global_file = global_rules_path().resolve()
    for candidate in (current, *current.parents):
        marker = candidate / PROJECT_RULES
        if marker.is_file() and marker.resolve() != global_file:
            return candidate
        if (candidate / ".git").exists():
            return candidate
    return current


def _read_toml(path: Path) -> dict[str, Any]:
    """读取并校验规则文件的顶层结构。

    Args:
        path: 规则文件路径。

    Returns:
        dict[str, Any]: 解析后的 TOML 数据。

    Raises:
        RuleError: 文件不存在、不是合法 TOML、版本不支持或含未知顶层键。

    Examples:
        ```python
        data = _read_toml(Path("rules.toml"))
        ```
    """
    try:
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except FileNotFoundError as exc:
        raise RuleError(f"规则文件不存在：{path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise RuleError(f"规则文件不是合法 TOML：{path}：{exc}") from exc

    unknown = set(data) - _ALLOWED_ROOT
    if unknown:
        raise RuleError(f"{path}：未知顶层键 {', '.join(sorted(unknown))}")
    version = data.get("version")
    if version != SUPPORTED_VERSION:
        raise RuleError(f"{path}：不支持的规则版本 {version!r}，需要 {SUPPORTED_VERSION}")
    return data


def _validate_glob(value: object, path: Path, field: str) -> str:
    """校验项目相对 glob 并返回其字符串形式。

    Args:
        value: 待校验的 glob。
        path: 规则文件路径，用于错误信息。
        field: 字段位置，用于错误信息。

    Returns:
        str: 合法的 glob。

    Raises:
        RuleError: glob 不是非空字符串、使用绝对路径、包含 ``..`` 或语法非法。

    Examples:
        ```python
        _validate_glob("src/**", Path("rules.toml"), "allowed")
        ```
    """
    if not isinstance(value, str) or not value:
        raise RuleError(f"{path}：{field} 必须是非空字符串")
    pure = PurePosixPath(value)
    if pure.is_absolute():
        raise RuleError(f"{path}：{field} 必须是项目相对路径：{value!r}")
    if ".." in pure.parts:
        raise RuleError(f"{path}：{field} 不能包含 ..：{value!r}")
    try:
        PurePosixPath("probe").full_match(value)
    except ValueError as exc:
        raise RuleError(f"{path}：{field} 不是合法 glob：{value!r}：{exc}") from exc
    return value


def _parse_defaults(raw: object, path: Path) -> dict[str, object]:
    """解析只包含显式键的 defaults 段。

    Args:
        raw: TOML 中的 ``defaults`` 表；缺省时传 ``None``。
        path: 规则文件路径，用于错误信息。

    Returns:
        dict[str, object]: 仅包含文件中实际出现的键。

    Raises:
        RuleError: 结构或取值非法。

    Examples:
        ```python
        _parse_defaults({"mode": "warn"}, Path("rules.toml"))
        ```
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RuleError(f"{path}：defaults 必须是表")
    unknown = set(raw) - _ALLOWED_DEFAULTS
    if unknown:
        raise RuleError(f"{path}：defaults 含未知键 {', '.join(sorted(unknown))}")

    parsed: dict[str, object] = {}
    for key in ("mode", "unknown_category", "missing_category"):
        if key not in raw:
            continue
        value = raw[key]
        allowed = {"enforce", "warn"} if key == "mode" else _DECISIONS
        if not isinstance(value, str) or value not in allowed:
            raise RuleError(f"{path}：defaults.{key} 只能是 {' 或 '.join(sorted(allowed))}")
        parsed[key] = value

    if "deny_globs" in raw:
        globs = raw["deny_globs"]
        if not isinstance(globs, list):
            raise RuleError(f"{path}：defaults.deny_globs 必须是数组")
        parsed["deny_globs"] = tuple(
            _validate_glob(glob, path, "defaults.deny_globs") for glob in globs
        )
    return parsed


def _parse_category(name: str, raw: object, path: Path) -> Category:
    """解析单个类别。

    Args:
        name: 类别名。
        raw: 类别对应的 TOML 表。
        path: 规则文件路径，用于错误信息。

    Returns:
        Category: 解析后的类别。

    Raises:
        RuleError: 类别名或字段非法。

    Examples:
        ```python
        _parse_category("docs", {"allowed": ["docs/**"]}, Path("rules.toml"))
        ```
    """
    if not _NAME_PATTERN.fullmatch(name):
        raise RuleError(f"{path}：类别名只能包含字母、数字、下划线和连字符：{name!r}")
    if not isinstance(raw, dict):
        raise RuleError(f"{path}：categories.{name} 必须是表")
    unknown = set(raw) - _ALLOWED_CATEGORY
    if unknown:
        raise RuleError(f"{path}：categories.{name} 含未知键 {', '.join(sorted(unknown))}")

    description = raw.get("description", "")
    if not isinstance(description, str):
        raise RuleError(f"{path}：categories.{name}.description 必须是字符串")

    allowed_raw = raw.get("allowed", [])
    if not isinstance(allowed_raw, list):
        raise RuleError(f"{path}：categories.{name}.allowed 必须是数组")
    allowed = tuple(
        _validate_glob(glob, path, f"categories.{name}.allowed") for glob in allowed_raw
    )

    preferred = raw.get("preferred", "")
    if not isinstance(preferred, str):
        raise RuleError(f"{path}：categories.{name}.preferred 必须是字符串")
    if preferred:
        pure = PurePosixPath(preferred)
        if not pure.is_absolute() and ".." in pure.parts:
            raise RuleError(f"{path}：categories.{name}.preferred 不能包含 ..")

    severity = raw.get("severity", "block")
    if not isinstance(severity, str) or severity not in _SEVERITIES:
        raise RuleError(f"{path}：categories.{name}.severity 只能是 block 或 warn")

    return Category(
        name=name,
        description=description,
        allowed=allowed,
        preferred=preferred,
        severity=severity,
    )


def _parse_categories(raw: object, path: Path) -> dict[str, Category]:
    """解析 ``categories`` 表。

    Args:
        raw: TOML 中的 ``categories`` 表；缺省时传 ``None``。
        path: 规则文件路径，用于错误信息。

    Returns:
        dict[str, Category]: 类别映射。

    Raises:
        RuleError: 结构或某个类别非法。

    Examples:
        ```python
        _parse_categories({"docs": {"allowed": ["docs/**"]}}, Path("rules.toml"))
        ```
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise RuleError(f"{path}：categories 必须是表")
    return {name: _parse_category(name, value, path) for name, value in raw.items()}


def load_rules(
    global_path: Path | None = None,
    project_root: Path | None = None,
) -> RuleSet:
    """加载并合并全局规则与项目规则。

    同名类别由项目文件整体替换。禁止路径取并集，其他默认值按键覆盖。
    项目规则文件不存在时只使用全局规则；全局规则文件必须存在。

    Args:
        global_path: 全局规则文件； ``None`` 时使用 :func:`global_rules_path`。
        project_root: 项目根目录； ``None`` 时不加载项目规则。

    Returns:
        RuleSet: 合并后的规则。

    Raises:
        RuleError: 全局规则缺失、任一文件非法，或最终没有任何类别。

    Examples:
        ```python
        rules = load_rules(project_root=Path("/repo"))
        ```
    """
    resolved_global = (global_path or global_rules_path()).expanduser()
    global_data = _read_toml(resolved_global)
    categories = _parse_categories(global_data.get("categories"), resolved_global)
    defaults = _parse_defaults(global_data.get("defaults"), resolved_global)
    sources = [resolved_global]

    if project_root is not None:
        project_file = Path(project_root).expanduser().resolve() / PROJECT_RULES
        if project_file.is_file() and project_file.resolve() != resolved_global.resolve():
            project_data = _read_toml(project_file)
            categories.update(_parse_categories(project_data.get("categories"), project_file))
            overrides = _parse_defaults(project_data.get("defaults"), project_file)
            if "deny_globs" in overrides:
                combined = (*defaults.get("deny_globs", ()), *overrides["deny_globs"])
                overrides["deny_globs"] = tuple(dict.fromkeys(combined))
            defaults.update(overrides)
            sources.append(project_file)

    if not categories:
        raise RuleError("规则没有定义任何类别")

    return RuleSet(
        categories=categories,
        deny_globs=tuple(defaults.get("deny_globs", ())),
        unknown_category=str(defaults.get("unknown_category", "deny")),
        missing_category=str(defaults.get("missing_category", "deny")),
        mode=str(defaults.get("mode", "enforce")),
        sources=tuple(sources),
    )
