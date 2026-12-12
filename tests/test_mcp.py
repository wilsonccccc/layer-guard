"""MCP 工具与 JSON-RPC 处理的测试。"""

from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from contextlib import chdir
from pathlib import Path
from unittest import mock

from layer_guard.mcp import (
    check_file_creation,
    handle_request,
    list_categories,
    serve,
    tool_definitions,
)
from layer_guard.receipts import lookup

RULES = """version = 1

[categories.docs]
allowed = ["docs/**"]
preferred = "docs"

[categories.source]
allowed = ["src/**"]
preferred = "src"
"""


def payload_of(result: dict[str, object]) -> dict[str, object]:
    """取出 MCP 工具结果中的结构化载荷。

    Args:
        result: MCP 工具返回值。

    Returns:
        dict[str, object]: 文本内容块解析后的 JSON。

    Examples:
        ```python
        payload_of({"content": [{"type": "text", "text": "{}"}], "isError": False})
        ```
    """
    content = result["content"]
    assert isinstance(content, list) and content
    return json.loads(content[0]["text"])


class McpTest(unittest.TestCase):
    """工具调用与协议方法测试。"""

    def setUp(self) -> None:
        """创建临时项目与规则目录。

        Returns:
            None: 无返回值。

        Examples:
            ```python
            McpTest("test").setUp()
            ```
        """
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        base = Path(self._temp.name)
        (base / "home").mkdir()
        self.root = base / "project"
        (self.root / ".git").mkdir(parents=True)
        (self.root / "docs").mkdir()
        rules_dir = base / "rules"
        rules_dir.mkdir()
        (rules_dir / "rules.toml").write_text(RULES, encoding="utf-8")
        patcher = mock.patch.dict(
            os.environ,
            {
                "LAYER_GUARD_HOME": str(rules_dir),
                "HOME": str(base / "home"),
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_shared_server_requires_absolute_root(self) -> None:
        """共享进程不能把自己的工作目录当作客户端项目。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            check_file_creation({"root": "/tmp", "category": "docs", "path": "docs/a.md"})
            ```
        """
        with mock.patch.dict(os.environ, {"LAYER_GUARD_REQUIRE_ROOT": "1"}), chdir(self.root):
            for tool in tool_definitions():
                self.assertIn("root", tool["inputSchema"]["required"])
            for root in (None, ".", "", str(self.root / "missing")):
                args = {} if root is None else {"root": root}
                self.assertTrue(list_categories(args)["isError"])
                result = check_file_creation({**args, "category": "docs", "path": "docs/a.md"})
                self.assertTrue(result["isError"])
                self.assertIsNone(lookup(self.root / "docs/a.md"))
            valid = {"root": str(self.root), "category": "docs", "path": "docs/a.md"}
            self.assertFalse(check_file_creation(valid)["isError"])
            self.assertIsNotNone(lookup(self.root / "docs/a.md"))

    def test_home_rules_are_not_a_project_marker(self) -> None:
        """无 Git 项目沿用自己的目录，全局规则只读一次。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            list_categories({"root": "/tmp"})
            ```
        """
        home = Path.home()
        rules = home / ".agents/layer-guard/rules.toml"
        rules.parent.mkdir(parents=True)
        rules.write_text(RULES, encoding="utf-8")
        project = home / "notes"
        project.mkdir()
        with mock.patch.dict(os.environ, {"LAYER_GUARD_HOME": ""}), chdir(project):
            self.assertEqual(payload_of(list_categories({}))["root"], str(project.resolve()))
            result = list_categories({"root": str(home)})
            self.assertEqual(len(payload_of(result)["sources"]), 1)

    def test_check_allows_and_issues_receipt(self) -> None:
        """允许的创建登记回执。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            check_file_creation({"category": "docs", "path": "docs/a.md"})
            ```
        """
        result = check_file_creation(
            {
                "category": "docs",
                "path": "docs/a.md",
                "root": str(self.root),
            }
        )
        self.assertFalse(result["isError"])
        self.assertIsNotNone(lookup(self.root / "docs/a.md"))

    def test_check_rejects_wrong_location(self) -> None:
        """错放路径返回拒绝与建议位置。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            check_file_creation({"category": "docs", "path": "src/a.py"})
            ```
        """
        result = check_file_creation(
            {
                "category": "docs",
                "path": "src/a.py",
                "root": str(self.root),
            }
        )
        self.assertTrue(result["isError"])
        payload = payload_of(result)
        self.assertEqual(payload["suggested_path"], "docs/a.py")
        self.assertIsNone(lookup(self.root / "src/a.py"))

    def test_list_categories_returns_rules(self) -> None:
        """类别列表包含从全局继承的类别。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            list_categories({"root": "/tmp"})
            ```
        """
        result = list_categories({"root": str(self.root)})
        self.assertFalse(result["isError"])
        names = {item["name"] for item in payload_of(result)["categories"]}
        self.assertEqual(names, {"docs", "source"})

    def test_initialize_returns_server_info(self) -> None:
        """initialize 返回协议版本与服务器信息。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            ```
        """
        response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-06-18"},
            }
        )
        assert response is not None
        self.assertEqual(response["result"]["serverInfo"]["name"], "layer-guard")

    def test_unknown_tool_returns_error(self) -> None:
        """未知工具返回 JSON-RPC 错误。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/call"})
            ```
        """
        response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "nope", "arguments": {}},
            }
        )
        assert response is not None
        self.assertEqual(response["error"]["code"], -32602)

    def test_serve_answers_requests_only(self) -> None:
        """serve 只对带 id 的请求写回响应。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            serve(io.StringIO(""), io.StringIO())
            ```
        """
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        source = io.StringIO("\n".join(json.dumps(item) for item in requests) + "\n")
        sink = io.StringIO()
        serve(source, sink)
        lines = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual([line["id"] for line in lines], [1, 2])
