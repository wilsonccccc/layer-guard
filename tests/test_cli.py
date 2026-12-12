"""cli 模块的端到端测试。"""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from layer_guard.cli import main

RULES = """version = 1

[categories.docs]
allowed = ["docs/**"]
preferred = "docs"
"""


class MainTest(unittest.TestCase):
    """命令行退出码与输出测试。"""

    def test_allow_exits_zero(self) -> None:
        """允许的路径返回 0 并输出中文说明。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            code = main(["check", "--path", "docs/a.md"])
            ```
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rules = root / "rules.toml"
            rules.write_text(RULES, encoding="utf-8")
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                code = main(
                    [
                        "check",
                        "--rules",
                        str(rules),
                        "--root",
                        str(root),
                        "--category",
                        "docs",
                        "--path",
                        "docs/a.md",
                    ]
                )
        self.assertEqual(code, 0)
        self.assertIn("允许", stream.getvalue())

    def test_deny_exits_two_with_json(self) -> None:
        """拒绝时返回 2，JSON 含建议位置和 blocked 标记。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            code = main(["check", "--path", "notes/a.md", "--json"])
            ```
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rules = root / "rules.toml"
            rules.write_text(RULES, encoding="utf-8")
            stream = io.StringIO()
            with contextlib.redirect_stdout(stream):
                code = main(
                    [
                        "check",
                        "--rules",
                        str(rules),
                        "--root",
                        str(root),
                        "--category",
                        "docs",
                        "--path",
                        "notes/a.md",
                        "--json",
                    ]
                )
        payload = json.loads(stream.getvalue())
        self.assertEqual(code, 2)
        self.assertTrue(payload["blocked"])
        self.assertEqual(payload["suggested_path"], "docs/a.md")

    def test_bad_rules_exit_one(self) -> None:
        """规则文件缺失时返回 1 并把错误写到标准错误。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            code = main(["check", "--rules", "missing.toml", "--path", "a.md"])
            ```
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                code = main(
                    [
                        "check",
                        "--rules",
                        str(root / "missing.toml"),
                        "--root",
                        str(root),
                        "--path",
                        "a.md",
                    ]
                )
        self.assertEqual(code, 1)
        self.assertIn("layer-guard", errors.getvalue())
