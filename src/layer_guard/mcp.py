"""最小 MCP stdio 服务：文件创建审批与类别查询。

实现 JSON-RPC 2.0 换行分隔传输，暴露 ``check_file_creation`` 与
``list_categories`` 两个工具。校验通过时登记短期回执，供写入前 hook 放行。
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import TextIO

from . import __version__
from .check import check
from .receipts import ReceiptError, issue
from .rules import RuleError, find_project_root, load_rules

PROTOCOL_VERSION = "2025-06-18"


def tool_definitions() -> list[dict[str, object]]:
    """返回对外暴露的 MCP 工具定义。

    Returns:
        list[dict[str, object]]: 工具名、说明与输入 schema。

    Examples:
        ```python
        [tool["name"] for tool in tool_definitions()]
        ```
    """
    shared = os.environ.get("LAYER_GUARD_REQUIRE_ROOT") == "1"
    root_schema = {
        "type": "string",
        "description": "项目根目录的绝对路径。"
        if shared
        else "项目根目录；省略时从当前工作目录向上查找。",
    }
    return [
        {
            "name": "check_file_creation",
            "description": (
                "新建文件前声明类别与目标路径，按全局和项目规则校验。"
                "允许时登记短期回执，写入 hook 凭回执放行；"
                "拒绝时返回原因和建议位置。"
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "category": {
                        "type": "string",
                        "description": (
                            "文件类别，如 source、test、docs、config；可先用 list_categories 查看。"
                        ),
                    },
                    "path": {
                        "type": "string",
                        "description": "目标文件路径，项目相对路径或绝对路径。",
                    },
                    "root": root_schema,
                },
                "required": ["category", "path", "root"] if shared else ["category", "path"],
            },
        },
        {
            "name": "list_categories",
            "description": "列出当前项目可用的文件类别、允许位置和建议目录。",
            "inputSchema": {
                "type": "object",
                "properties": {"root": root_schema},
                "required": ["root"] if shared else [],
            },
        },
    ]


def _project_root(arguments: dict[str, object]) -> Path:
    """解析工具参数中的项目根。

    Args:
        arguments: 工具调用参数。

    Returns:
        Path: 项目根目录。

    Examples:
        ```python
        _project_root({"root": "/tmp"})
        ```
    """
    raw = arguments.get("root")
    if raw is None and os.environ.get("LAYER_GUARD_REQUIRE_ROOT") != "1":
        return find_project_root(Path.cwd())
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise RuleError("需要 root，请传入已存在的项目目录。")
    base = Path(raw)
    if os.environ.get("LAYER_GUARD_REQUIRE_ROOT") == "1" and not base.is_absolute():
        raise RuleError("共享 MCP 服务需要绝对路径 root。")
    try:
        base = base.expanduser()
    except RuntimeError as exc:
        raise RuleError("无法解析项目根目录 root。") from exc
    if not base.is_dir():
        raise RuleError("root 必须是已存在的目录。")
    return find_project_root(base)


def _text_result(payload: dict[str, object], is_error: bool) -> dict[str, object]:
    """把结构化结果包装成 MCP 工具返回值。

    Args:
        payload: 业务结果。
        is_error: 为 ``True`` 时标记为工具错误，为 ``False`` 时视为正常结果。

    Returns:
        dict[str, object]: 带单个文本内容块的结果。

    Examples:
        ```python
        _text_result({"ok": True}, False)["isError"]
        ```
    """
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def check_file_creation(arguments: dict[str, object]) -> dict[str, object]:
    """校验新建文件的类别与位置，通过时登记回执。

    Args:
        arguments: 含 ``category``、``path``，开启共享服务根目录校验时必填 ``root``。

    Returns:
        dict[str, object]: MCP 工具结果；拒绝时 ``isError`` 为 ``True``。

    Examples:
        ```python
        check_file_creation({"category": "docs", "path": "docs/a.md"})
        ```
    """
    path = arguments.get("path")
    if not isinstance(path, str) or not path.strip():
        return _text_result({"error": "必须提供 path"}, True)
    raw_category = arguments.get("category")
    if not isinstance(raw_category, str) or not raw_category.strip():
        return _text_result({"error": "必须提供 category"}, True)
    category = raw_category.strip()
    try:
        root = _project_root(arguments)
        decision = check(load_rules(project_root=root), category, path, root)
    except (RuleError, OSError) as exc:
        return _text_result({"error": f"规则不可用：{exc}"}, True)
    payload = decision.as_dict()
    payload["root"] = str(root)
    if decision.blocked:
        payload["message"] = "拒绝：请改放到建议位置，或先调整规则。"
        return _text_result(payload, True)
    target = root / decision.path
    try:
        receipt = issue(target, category, root=root)
        payload["receipt"] = {"expires_at": receipt.expires_at}
    except (ReceiptError, OSError) as exc:
        return _text_result({"error": f"回执不可用：{exc}"}, True)
    payload["message"] = (
        "已登记回执，写入该路径时 hook 会放行。"
        if decision.allowed
        else "规则给出警告，已登记回执；建议改放到建议位置。"
    )
    return _text_result(payload, False)


def list_categories(arguments: dict[str, object]) -> dict[str, object]:
    """列出可用类别及其允许位置。

    Args:
        arguments: 可含 ``root``，开启共享服务根目录校验时必填。

    Returns:
        dict[str, object]: MCP 工具结果。

    Examples:
        ```python
        list_categories({})
        ```
    """
    try:
        root = _project_root(arguments)
        rules = load_rules(project_root=root)
    except (RuleError, OSError) as exc:
        return _text_result({"error": f"规则不可用：{exc}"}, True)
    categories = [
        {
            "name": category.name,
            "description": category.description,
            "allowed": list(category.allowed),
            "preferred": category.preferred,
            "severity": category.severity,
        }
        for category in sorted(rules.categories.values(), key=lambda item: item.name)
    ]
    return _text_result(
        {
            "root": str(root),
            "mode": rules.mode,
            "sources": [str(path) for path in rules.sources],
            "categories": categories,
        },
        False,
    )


def _ok(identifier: object, result: dict[str, object]) -> dict[str, object]:
    """构造 JSON-RPC 成功响应。

    Args:
        identifier: 请求 id。
        result: 响应结果。

    Returns:
        dict[str, object]: JSON-RPC 2.0 响应。

    Examples:
        ```python
        _ok(1, {})["id"]
        ```
    """
    return {"jsonrpc": "2.0", "id": identifier, "result": result}


def _error(identifier: object, code: int, message: str) -> dict[str, object]:
    """构造 JSON-RPC 错误响应。

    Args:
        identifier: 请求 id。
        code: 错误码。
        message: 错误说明。

    Returns:
        dict[str, object]: JSON-RPC 2.0 响应。

    Examples:
        ```python
        _error(1, -32601, "不支持")["error"]["code"]
        ```
    """
    return {
        "jsonrpc": "2.0",
        "id": identifier,
        "error": {"code": code, "message": message},
    }


def handle_request(message: dict[str, object]) -> dict[str, object] | None:
    """处理一条 JSON-RPC 消息。

    Args:
        message: 解析后的 JSON-RPC 消息。

    Returns:
        dict[str, object] | None: 响应；通知类消息返回 ``None``。

    Examples:
        ```python
        handle_request({"jsonrpc": "2.0", "id": 1, "method": "ping"})["result"]
        ```
    """
    if "id" not in message:
        return None
    identifier = message.get("id")
    method = message.get("method")
    if method == "initialize":
        params = message.get("params")
        requested = params.get("protocolVersion") if isinstance(params, dict) else None
        version = requested if isinstance(requested, str) and requested else PROTOCOL_VERSION
        return _ok(
            identifier,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "layer-guard", "version": __version__},
            },
        )
    if method == "ping":
        return _ok(identifier, {})
    if method == "tools/list":
        return _ok(identifier, {"tools": tool_definitions()})
    if method == "tools/call":
        params = message.get("params")
        if not isinstance(params, dict):
            return _error(identifier, -32602, "tools/call 需要 params 对象")
        name = params.get("name")
        arguments = params.get("arguments", {})
        handlers = {
            "check_file_creation": check_file_creation,
            "list_categories": list_categories,
        }
        handler = handlers.get(name) if isinstance(name, str) else None
        if handler is None:
            return _error(identifier, -32602, f"未知工具：{name}")
        if not isinstance(arguments, dict):
            return _error(identifier, -32602, "arguments 必须是对象")
        return _ok(identifier, handler(arguments))
    return _error(identifier, -32601, f"不支持的方法：{method}")


def serve(stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
    """循环读取换行分隔的 JSON-RPC 消息并写回响应。

    Args:
        stdin: 输入流；省略时使用 ``sys.stdin``。
        stdout: 输出流；省略时使用 ``sys.stdout``。

    Returns:
        None: 无返回值。

    Examples:
        ```python
        serve(io.StringIO(""), io.StringIO())
        ```
    """
    source = stdin if stdin is not None else sys.stdin
    sink = stdout if stdout is not None else sys.stdout
    for line in source:
        text = line.strip()
        if not text:
            continue
        try:
            message = json.loads(text)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        response = handle_request(message)
        if response is not None:
            sink.write(json.dumps(response, ensure_ascii=False) + "\n")
            sink.flush()


def main() -> int:
    """启动 stdio 服务。

    Returns:
        int: 进程退出码，正常结束为 ``0``。

    Examples:
        ```python
        main()
        ```
    """
    serve()
    return 0
