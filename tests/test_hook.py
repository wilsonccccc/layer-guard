"""写入前 hook 的判定测试。"""

from __future__ import annotations

import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from layer_guard.hook import evaluate, main
from layer_guard.receipts import issue

RULES = """version = 1

[categories.docs]
allowed = ["docs/**"]
preferred = "docs"
"""


class HookTest(unittest.TestCase):
    """放行与拒绝分支测试。"""

    def setUp(self) -> None:
        """创建临时项目与规则目录。

        Returns:
            None: 无返回值。

        Examples:
            ```python
            HookTest("test").setUp()
            ```
        """
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        base = Path(self._temp.name)
        (base / "home").mkdir()
        self.base = base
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

    def test_non_write_tool_allowed(self) -> None:
        """非写入工具直接放行。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "Read"}, Path("/repo"))
            ```
        """
        payload = {"tool_name": "Read", "tool_input": {"file_path": "docs/a.md"}}
        self.assertTrue(evaluate(payload, self.root).allow)

    def test_new_file_without_receipt_denied(self) -> None:
        """未声明类别的新建文件被拒绝并提示类别。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "Write"}, Path("/repo"))
            ```
        """
        payload = {
            "tool_name": "Write",
            "tool_input": {"file_path": "docs/new.md"},
        }
        verdict = evaluate(payload, self.root)
        self.assertFalse(verdict.allow)
        self.assertIn("类别", verdict.reason)

    def test_new_file_with_receipt_allowed(self) -> None:
        """有有效回执的新建文件放行。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/repo/docs/a.md"), "docs")
            ```
        """
        issue(self.root / "docs/new.md", "docs")
        payload = {
            "tool_name": "Write",
            "tool_input": {"file_path": "docs/new.md"},
        }
        self.assertTrue(evaluate(payload, self.root).allow)

    def test_apply_patch_new_file_requires_receipt(self) -> None:
        """apply_patch 补丁里声明的新文件同样需要回执。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "apply_patch"}, Path("/repo"))
            ```
        """
        patch = "*** Begin Patch\n*** Add File: docs/new.md\n+正文\n*** End Patch\n"
        payload = {"tool_name": "apply_patch", "tool_input": {"input": patch}}
        verdict = evaluate(payload, self.root)
        self.assertFalse(verdict.allow)
        self.assertIn("docs/new.md", verdict.reason)
        issue(self.root / "docs/new.md", "docs")
        self.assertTrue(evaluate(payload, self.root).allow)

    def test_apply_patch_edit_and_delete_allowed(self) -> None:
        """只更新或删除已存在文件的补丁直接放行。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "apply_patch"}, Path("/repo"))
            ```
        """
        (self.root / "docs/old.md").write_text("旧内容", encoding="utf-8")
        patch = (
            "*** Begin Patch\n*** Update File: docs/old.md\n@@\n-旧内容\n+新内容\n*** End Patch\n"
        )
        payload = {"tool_name": "apply_patch", "tool_input": {"input": patch}}
        self.assertTrue(evaluate(payload, self.root).allow)
        delete = "*** Begin Patch\n*** Delete File: docs/old.md\n*** End Patch\n"
        payload = {"tool_name": "apply_patch", "tool_input": {"input": delete}}
        self.assertTrue(evaluate(payload, self.root).allow)

    def test_unidentifiable_write_denied(self) -> None:
        """写入工具的目标文件无法识别时拒绝。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "Write", "tool_input": {}}, Path("/repo"))
            ```
        """
        verdict = evaluate({"tool_name": "Write", "tool_input": {}}, self.root)
        self.assertFalse(verdict.allow)
        self.assertIn("无法识别", verdict.reason)

    def test_write_content_is_not_parsed_as_patch(self) -> None:
        """普通写入的正文不会被当成补丁路径。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "Write"}, Path("/repo"))
            ```
        """
        payload = {
            "tool_name": "Write",
            "tool_input": {
                "file_path": "docs/new.md",
                "content": "*** Add File: docs/other.md\n",
            },
        }
        verdict = evaluate(payload, self.root)
        self.assertFalse(verdict.allow)
        self.assertIn("docs/new.md", verdict.reason)
        self.assertNotIn("docs/other.md", verdict.reason)

    def test_untrusted_receipt_directory_denied(self) -> None:
        """回执目录对其他用户可写时拒绝写入并说明原因。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "Write"}, Path("/repo"))
            ```
        """
        state = self.base / "home" / ".local" / "state" / "layer-guard" / "receipts"
        state.mkdir(parents=True)
        os.chmod(state, 0o777)
        payload = {
            "tool_name": "Write",
            "tool_input": {"file_path": "docs/new.md"},
        }
        verdict = evaluate(payload, self.root)
        self.assertFalse(verdict.allow)
        self.assertIn("回执路径", verdict.reason)

    def test_existing_file_allowed(self) -> None:
        """编辑已存在文件不要求回执。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "Edit"}, Path("/repo"))
            ```
        """
        (self.root / "docs/old.md").write_text("旧内容", encoding="utf-8")
        payload = {
            "tool_name": "Edit",
            "tool_input": {"file_path": "docs/old.md"},
        }
        self.assertTrue(evaluate(payload, self.root).allow)

    def test_outside_project_denied(self) -> None:
        """项目外的新建、编辑和符号链接写入均被拒绝。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "Write"}, Path("/repo"))
            ```
        """
        outside = self.base / "outside.md"
        outside.touch()
        (self.root / "docs/link").symlink_to(self.base, target_is_directory=True)
        for path in (str(outside), "../new.md", "docs/link/outside.md", "docs/link/new.md"):
            with self.subTest(path=path):
                payload = {"tool_name": "Write", "tool_input": {"file_path": path}}
                self.assertFalse(evaluate(payload, self.root).allow)

    def test_patch_move_must_stay_in_project(self) -> None:
        """整份补丁中只要有一个移动目标越界就拒绝。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "apply_patch"}, Path("/repo"))
            ```
        """
        (self.root / "old.md").touch()
        patch = "*** Begin Patch\n*** Update File: old.md\n*** Move to: ../other.md\n*** End Patch"
        payload = {"tool_name": "apply_patch", "tool_input": {"patch": patch}}
        self.assertFalse(evaluate(payload, self.root).allow)

    def test_receipt_must_match_project_and_current_rules(self) -> None:
        """同一目标只有在签发项目和当前规则都匹配时才能创建。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/repo/docs/a.md"), "docs")
            ```
        """
        target = self.root / "docs/new.md"
        payload = {"tool_name": "Write", "tool_input": {"path": str(target)}}
        issue(target, "docs")
        self.assertTrue(evaluate(payload, self.root).allow)
        self.assertFalse(evaluate(payload, self.base).allow)
        rules = self.base / "rules/rules.toml"
        rules.write_text(RULES.replace("docs/**", "notes/**"), encoding="utf-8")
        self.assertFalse(evaluate(payload, self.root).allow)
        rules.write_text("[", encoding="utf-8")
        self.assertFalse(evaluate(payload, self.root).allow)
        rules.unlink()
        self.assertFalse(evaluate(payload, self.root).allow)

    def test_denied_location_includes_existing_files_and_aliases(self) -> None:
        """禁止目录中的已有文件不能通过直接路径或别名编辑。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "Edit", "path": ".git/config"}, Path("/repo"))
            ```
        """
        (self.base / "rules/rules.toml").write_text(
            RULES + '\n[defaults]\ndeny_globs = [".git/**"]\n', encoding="utf-8"
        )
        (self.root / ".git/config").touch()
        (self.root / "docs/alias").symlink_to(self.root / ".git")
        for path in (".git/config", "docs/alias/config"):
            self.assertFalse(evaluate({"tool_name": "Edit", "path": path}, self.root).allow)

    def test_invalid_hook_input_is_denied(self) -> None:
        """写入事件缺少可靠工作目录或无法解析时明确拒绝。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            main([])
            ```
        """
        for source in ("{", "[]", "{}", '{"tool_name":"Write","path":"README.md"}'):
            with self.subTest(source=source):
                sink = io.StringIO()
                with mock.patch("sys.stdin", io.StringIO(source)), contextlib.redirect_stdout(sink):
                    main([])
                detail = json.loads(sink.getvalue())["hookSpecificOutput"]
                self.assertEqual(detail["permissionDecision"], "deny")

    def test_receipt_time_and_link_limits(self) -> None:
        """回执限于有效时段，指向同一文件的硬链接不作普通编辑处理。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            evaluate({"tool_name": "Write", "path": "docs/new.md"}, Path("/repo"))
            ```
        """
        target = self.root / "docs/new.md"
        payload = {"tool_name": "Write", "path": "docs/new.md"}
        issue(target, "docs", ttl=10, now=100)
        for moment, expected in ((99, False), (100, True), (109, True), (110, False)):
            self.assertEqual(evaluate(payload, self.root, now=moment).allow, expected)
        target.touch()
        os.link(target, self.base / "outside.md")
        self.assertFalse(evaluate(payload, self.root, now=105).allow)

    def test_main_outputs_deny_json(self) -> None:
        """main 对拒绝输出 PreToolUse deny JSON。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            main([])
            ```
        """
        payload = {
            "tool_name": "Write",
            "tool_input": {"file_path": "docs/new.md"},
            "cwd": str(self.root),
        }
        source = io.StringIO(json.dumps(payload))
        sink = io.StringIO()
        with mock.patch("sys.stdin", source), contextlib.redirect_stdout(sink):
            code = main([])
        self.assertEqual(code, 0)
        output = json.loads(sink.getvalue())
        self.assertEqual(
            output["hookSpecificOutput"]["permissionDecision"],
            "deny",
        )
