"""rules 模块的加载与合并测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from layer_guard.rules import PROJECT_RULES, RuleError, load_rules

GLOBAL = """version = 1

[defaults]
mode = "enforce"
unknown_category = "deny"
missing_category = "deny"
deny_globs = [".git/**"]

[categories.source]
description = "源码"
allowed = ["src/**"]
preferred = "src"

[categories.docs]
description = "文档"
allowed = ["docs/**"]
preferred = "docs"
"""

PROJECT = """version = 1

[defaults]
mode = "warn"

[categories.docs]
description = "项目文档"
allowed = ["notes/**"]
preferred = "notes"
"""


class LoadRulesTest(unittest.TestCase):
    """全局规则与项目覆盖的合并测试。"""

    def test_global_rules_only(self) -> None:
        """只有全局文件时加载全部类别和默认值。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            rules = load_rules(Path("global.toml"), Path("project"))
            ```
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            global_path = root / "global.toml"
            global_path.write_text(GLOBAL, encoding="utf-8")
            rules = load_rules(global_path, root / "project")
        self.assertEqual(set(rules.categories), {"source", "docs"})
        self.assertEqual(rules.mode, "enforce")
        self.assertEqual(rules.deny_globs, (".git/**",))
        self.assertEqual(rules.sources, (global_path,))

    def test_project_replaces_category_and_merges_defaults(self) -> None:
        """项目同名类别整体替换，未声明的 defaults 键从全局继承。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            rules = load_rules(Path("global.toml"), Path("project"))
            ```
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            global_path = root / "global.toml"
            global_path.write_text(GLOBAL, encoding="utf-8")
            project = root / "project"
            (project / PROJECT_RULES).parent.mkdir(parents=True)
            (project / PROJECT_RULES).write_text(PROJECT, encoding="utf-8")
            rules = load_rules(global_path, project)
        self.assertEqual(rules.mode, "warn")
        self.assertEqual(rules.unknown_category, "deny")
        self.assertEqual(rules.deny_globs, (".git/**",))
        self.assertEqual(rules.categories["docs"].allowed, ("notes/**",))
        self.assertEqual(rules.categories["docs"].preferred, "notes")
        self.assertIn("source", rules.categories)
        self.assertEqual(rules.sources, (global_path, (project / PROJECT_RULES).resolve()))

    def test_project_keeps_global_denials(self) -> None:
        """项目只能追加禁止路径，不能清空全局禁止目录。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            load_rules(Path("global.toml"), Path("project"))
            ```
        """
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            global_path = root / "global.toml"
            global_path.write_text(GLOBAL, encoding="utf-8")
            project = root / PROJECT_RULES
            project.parent.mkdir(parents=True)
            project.write_text('version=1\n[defaults]\ndeny_globs=["build/**"]', encoding="utf-8")
            self.assertEqual(load_rules(global_path, root).deny_globs, (".git/**", "build/**"))

    def test_missing_project_file_keeps_global(self) -> None:
        """项目没有规则文件时只使用全局规则。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            rules = load_rules(Path("global.toml"), Path("empty"))
            ```
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            global_path = root / "global.toml"
            global_path.write_text(GLOBAL, encoding="utf-8")
            rules = load_rules(global_path, root / "empty")
        self.assertEqual(rules.sources, (global_path,))

    def test_invalid_project_rules_fail_closed(self) -> None:
        """项目规则非法时直接报错，而不是静默退回全局规则。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            with self.assertRaises(RuleError):
                load_rules(Path("global.toml"), Path("broken"))
            ```
        """
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            global_path = root / "global.toml"
            global_path.write_text(GLOBAL, encoding="utf-8")
            project = root / "broken"
            (project / PROJECT_RULES).parent.mkdir(parents=True)
            (project / PROJECT_RULES).write_text("version = 1\nbogus = true\n", encoding="utf-8")
            with self.assertRaises(RuleError):
                load_rules(global_path, project)

    def test_missing_global_rules_raise(self) -> None:
        """全局规则文件缺失时报错，不产生空规则。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            with self.assertRaises(RuleError):
                load_rules(Path("missing.toml"), Path("project"))
            ```
        """
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuleError):
                load_rules(Path(directory) / "missing.toml", Path(directory))

    def test_wrong_field_types_raise_rule_error(self) -> None:
        """取值类型错误时报规则错误，而不是未捕获的 TypeError。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            with self.assertRaises(RuleError):
                load_rules(global_path, project)
            ```
        """
        cases = (
            "version = 1\n[defaults]\nmode = []\n",
            "version = 1\n[defaults]\nunknown_category = []\n",
            'version = 1\n[categories.docs]\nallowed = ["docs/**"]\nseverity = []\n',
        )
        for content in cases:
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                global_path = root / "global.toml"
                global_path.write_text(content, encoding="utf-8")
                with self.assertRaises(RuleError):
                    load_rules(global_path, root / "project")
