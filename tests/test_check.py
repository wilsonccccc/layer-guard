"""check 模块的行为契约测试。"""

from __future__ import annotations

import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from layer_guard.check import PathError, check, normalize_path
from layer_guard.rules import Category, RuleSet

RULES = RuleSet(
    categories={
        "source": Category("source", "源码", ("src/**",), "src"),
        "docs": Category("docs", "文档", ("docs/**", "*.md"), "docs"),
    },
    deny_globs=(".git/**",),
    unknown_category="deny",
    missing_category="deny",
    mode="enforce",
    sources=(),
)


class NormalizePathTest(unittest.TestCase):
    """路径规范化测试。"""

    def test_relative_and_absolute_paths(self) -> None:
        """相对路径原样规范化，项目内的绝对路径转为相对路径。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            assert normalize_path("docs/./a.md", Path("/repo")) == "docs/a.md"
            ```
        """
        self.assertEqual(normalize_path("docs/./a.md", Path("/repo")), "docs/a.md")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            absolute = root / "docs" / "a.md"
            self.assertEqual(normalize_path(str(absolute), root), "docs/a.md")

    def test_rejects_escaping_paths(self) -> None:
        """上跳段、空路径和项目根外的绝对路径都被拒绝。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            assert normalize_path("docs/a.md", Path("/repo")) == "docs/a.md"
            ```
        """
        with self.assertRaises(PathError):
            normalize_path("../outside.md", Path("/repo"))
        with self.assertRaises(PathError):
            normalize_path("   ", Path("/repo"))
        with self.assertRaises(PathError):
            normalize_path("/definitely/outside.md", Path("/repo"))

    def test_symlinked_relative_path_uses_real_location(self) -> None:
        """相对路径经符号链接时按真实落点判定，指向项目根外则拒绝。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            assert normalize_path("docs/alias/a.md", root) == "private/a.md"
            ```
        """
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory).resolve()
            root = base / "project"
            (root / "docs").mkdir(parents=True)
            (root / "private").mkdir()
            (root / "docs/alias").symlink_to(root / "private")
            self.assertEqual(normalize_path("docs/alias/a.md", root), "private/a.md")
            decision = check(RULES, "docs", "docs/alias/a.md", root)
            self.assertTrue(decision.blocked)
            self.assertEqual(decision.path, "private/a.md")
            (root / "docs/escape").symlink_to(base)
            with self.assertRaises(PathError):
                normalize_path("docs/escape/a.md", root)


class CheckTest(unittest.TestCase):
    """规则检查测试。"""

    def test_allows_matching_category(self) -> None:
        """命中允许 glob 时放行，并记录命中的类别。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            assert check(RULES, "docs", "docs/a.md", Path("/repo")).allowed
            ```
        """
        decision = check(RULES, "docs", "docs/a.md", Path("/repo"))
        self.assertTrue(decision.allowed)
        self.assertFalse(decision.blocked)
        self.assertEqual(decision.category, "docs")

    def test_denies_misplaced_file_with_suggestion(self) -> None:
        """类别存在但路径不合规时拒绝，并给出首选目录下的建议位置。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            assert check(RULES, "source", "docs/design.md", Path("/repo")).blocked
            ```
        """
        decision = check(RULES, "source", "docs/design.md", Path("/repo"))
        self.assertTrue(decision.blocked)
        self.assertEqual(decision.suggested_path, "src/design.md")
        self.assertIn("src/**", decision.reason)

    def test_deny_globs_wins_over_category(self) -> None:
        """禁止路径优先于类别允许规则。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            assert check(RULES, "docs", ".git/config", Path("/repo")).rule == "deny_globs"
            ```
        """
        decision = check(RULES, "docs", ".git/config", Path("/repo"))
        self.assertTrue(decision.blocked)
        self.assertEqual(decision.rule, "deny_globs")

    def test_missing_and_unknown_categories(self) -> None:
        """未声明类别和未知类别按 defaults 拒绝并列出可用类别。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            assert check(RULES, None, "a.md", Path("/repo")).rule == "missing_category"
            ```
        """
        missing = check(RULES, None, "a.md", Path("/repo"))
        self.assertTrue(missing.blocked)
        self.assertIn("docs", missing.reason)
        unknown = check(RULES, "bogus", "src/a.py", Path("/repo"))
        self.assertTrue(unknown.blocked)
        self.assertEqual(unknown.rule, "unknown_category")

    def test_warn_mode_never_blocks(self) -> None:
        """全局 warn 模式下拒绝降级为警告。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            rules = replace(RULES, mode="warn")
            assert not check(rules, "source", "docs/a.py", Path("/repo")).blocked
            ```
        """
        decision = check(replace(RULES, mode="warn"), "source", "docs/a.py", Path("/repo"))
        self.assertEqual(decision.decision, "deny")
        self.assertEqual(decision.severity, "warn")
        self.assertFalse(decision.blocked)

    def test_boundary_checks_are_not_warnings(self) -> None:
        """禁止路径和嵌套项目边界在警告模式下也必须阻止。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            check(RULES, "docs", ".git/config", Path("/repo"))
            ```
        """
        rules = replace(RULES, mode="warn")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root / ".git").mkdir()
            (root / "docs/inner/.git").mkdir(parents=True)
            (root / "docs/loop").symlink_to("loop")
            (root / ".git/alias").symlink_to(root / "docs")
            for path in (
                ".git/config",
                ".git/alias/a.md",
                "docs/inner/a.md",
                "docs/loop/a.md",
                str(root / "docs/../a.md"),
            ):
                with self.subTest(path=path):
                    self.assertTrue(check(rules, "docs", path, root).blocked)

    def test_category_allow_switches(self) -> None:
        """defaults 允许时，未声明或未知类别直接放行。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            rules = replace(RULES, missing_category="allow", unknown_category="allow")
            ```
        """
        rules = replace(RULES, missing_category="allow", unknown_category="allow")
        self.assertTrue(check(rules, None, "a.md", Path("/repo")).allowed)
        self.assertTrue(check(rules, "bogus", "a.md", Path("/repo")).allowed)
