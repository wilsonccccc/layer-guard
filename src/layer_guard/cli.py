"""命令行入口：按规则检查文件创建位置。"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .check import check
from .rules import RuleError, find_project_root, global_rules_path, load_rules


def _parser() -> argparse.ArgumentParser:
    """构造命令行解析器。

    Returns:
        argparse.ArgumentParser: 带 ``check`` 子命令的解析器。

    Examples:
        ```python
        _parser().parse_args(["check", "--category", "docs", "--path", "docs/a.md"])
        ```
    """
    parser = argparse.ArgumentParser(prog="layer-guard", description="按规则校验文件创建位置。")
    sub = parser.add_subparsers(dest="command", required=True)
    launch = sub.add_parser("run", help="在 macOS 项目沙箱内执行命令")
    launch.add_argument("argv", nargs=argparse.REMAINDER, help="-- 后跟要执行的命令和参数")
    command = sub.add_parser("check", help="检查一个文件创建请求")
    command.add_argument("--category", help="文件类别；省略时按 missing_category 规则处理")
    command.add_argument("--path", required=True, help="声明的目标路径")
    command.add_argument("--root", help="项目根目录；默认从当前目录向上发现")
    command.add_argument("--rules", help="全局规则文件；默认 ~/.agents/layer-guard/rules.toml")
    command.add_argument("--json", action="store_true", help="输出 JSON")
    return parser


def launch_agent() -> int:
    """从已安装的快捷命令启动对应的受管 CLI，原样传递参数。

    Returns:
        int: 子进程的退出码，启动失败返回 1。

    Examples:
        ```python
        # 通过 lg-pi --version 启动时读取 sys.argv。
        status = launch_agent()
        ```
    """
    agent = Path(sys.argv[0]).name.removeprefix("lg-")
    if agent not in ("pi", "claude", "codex", "dsh"):
        return 1
    return main(["run", "--", agent, *sys.argv[1:]])


def main(argv: list[str] | None = None) -> int:
    """执行命令行入口。

    Args:
        argv: 参数列表；``None`` 时使用 ``sys.argv[1:]``。

    Returns:
        int: run 传回子进程退出码，启动错误为 1。check 的允许、错误、拒绝分别为 0、1、2。

    Examples:
        ```python
        main(["check", "--category", "docs", "--path", "docs/a.md"])
        ```
    """
    args = _parser().parse_args(argv)
    if args.command == "run":
        from .sandbox import run

        try:
            return run(args.argv[1:] if args.argv[:1] == ["--"] else args.argv)
        except (RuleError, OSError, subprocess.SubprocessError) as exc:
            print(f"layer-guard: {exc}", file=sys.stderr)
            return 1
        except (ValueError, KeyError, TypeError):
            print(
                "layer-guard: 无法解析受管配置，请检查 Magpie Library 和 CLI 配置。",
                file=sys.stderr,
            )
            return 1
    root = Path(args.root).expanduser().resolve() if args.root else find_project_root(Path.cwd())
    rules_path = Path(args.rules).expanduser() if args.rules else global_rules_path()
    try:
        rules = load_rules(rules_path, root)
    except (RuleError, OSError) as exc:
        print(f"layer-guard: {exc}", file=sys.stderr)
        return 1
    decision = check(rules, args.category, args.path, root)
    if args.json:
        print(json.dumps(decision.as_dict(), ensure_ascii=False))
    else:
        label = "允许" if decision.allowed else ("警告" if not decision.blocked else "拒绝")
        print(f"{label}：{decision.reason}")
        if decision.suggested_path is not None:
            print(f"建议位置：{decision.suggested_path}")
        print(f"规则文件：{'、'.join(str(item) for item in rules.sources)}")
    return 2 if decision.blocked else 0
