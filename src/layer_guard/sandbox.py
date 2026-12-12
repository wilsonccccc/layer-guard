"""使用 Agent Safehouse 0.14.0 生成策略，在 macOS 上启动受限进程。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import tomllib
from contextlib import nullcontext
from pathlib import Path

from .gateway import gateway
from .rules import RuleError, find_project_root, load_rules

# https://github.com/eugene1g/agent-safehouse/releases/tag/v0.14.0 的独立发行文件。
_SAFEHOUSE_SHA256 = "523df1f541b880c09a5464d01462f120516a593165528ded839f7dcfeee913c9"
_AGENTS = {"pi": ".pi/agent", "codex": ".codex", "claude": ".claude", "dsh": ".dsh"}
_GATEWAY = "http://127.0.0.1:3425"


def _quote(path: Path) -> str:
    """将路径编码成一个 Seatbelt 字符串字面量。

    Args:
        path: 已确定范围的文件系统路径。

    Returns:
        str: 带引号的路径。

    Raises:
        RuleError: 路径含控制字符。

    Examples:
        >>> _quote(Path('/project/a b'))
        '"/project/a b"'
    """
    if not str(path).isprintable():
        raise RuleError("沙箱路径含不可打印字符。")
    return json.dumps(str(path), ensure_ascii=False)


def _policy(
    root: Path, scratch: Path, binary: Path, port: int | None, git_hooks: Path | None = None
) -> str:
    """在 Safehouse 基础策略之后收紧文件和网络权限。

    Args:
        root: 真实项目根目录。
        scratch: 本次独占的临时目录。
        binary: 目标命令的绝对路径。
        port: 会话网关端口，None 表示禁止联网。
        git_hooks: 已从全局 Git 设置读取的 Hook 目录，默认无额外授权。

    Returns:
        str: 交给 sandbox-exec 的完整策略。

    Raises:
        RuleError: 工具不匹配或规则无法安全翻译。
        OSError: 无法读取文件或运行策略生成器。
        subprocess.SubprocessError: 策略生成失败或超时。

    Examples:
        ```python
        _policy(Path.cwd(), scratch, Path('/bin/sh'), None)
        ```
    """
    home = Path.home().resolve()
    engine = home / ".local/bin/safehouse"
    if hashlib.sha256(engine.read_bytes()).hexdigest() != _SAFEHOUSE_SHA256:
        raise RuleError("需要官方 Agent Safehouse 0.14.0 独立发行版。")
    base = subprocess.run(
        [engine, "--workdir=", "--trust-workdir-config=false", "--stdout"],
        env={"HOME": str(scratch), "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "TMPDIR": str(scratch)},
        cwd=scratch,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    ).stdout
    if not base.startswith("(version 1)") or "(deny default)" not in base:
        raise RuleError("Safehouse 返回的策略不完整。")
    lines = [
        base,
        # Seatbelt 的默认拒绝不会覆盖 Safehouse 已给出的带路径或地址条件的授权。
        "(deny network-outbound (remote ip))",
        "(deny network-bind (local ip))",
        "(deny network-inbound (local ip))",
        '(deny network-outbound (remote unix-socket (path-regex #"^/")))',
        '(deny file-write* (subpath "/"))',
        '(allow file-write* (literal "/dev/null") (literal "/dev/tty") (subpath "/dev/fd"))',
        f"(deny file-read* (subpath {_quote(home)}))",
        '(deny file-read* (subpath "/private/tmp") (subpath "/private/var/folders"))',
        f"(allow file-read* file-write* (subpath {_quote(root)}) (subpath {_quote(scratch)}))",
        f"(deny file-write* (literal {_quote(root)}) (literal {_quote(scratch)}))",
        f"(allow file-read* (literal {_quote(binary)}) (literal {_quote(binary.resolve())}))",
    ]
    if git_hooks is not None and git_hooks.is_absolute():
        for parent in (git_hooks, *git_hooks.parents):
            lines.append(f"(allow file-read-metadata (literal {_quote(parent)}))")
        for hook in ("pre-commit", "pre-push", "post-checkout", "post-merge", "post-commit"):
            lines.append(f"(allow file-read* (literal {_quote(git_hooks / hook)}))")
    if port is not None:
        lines.append(f'(allow network-outbound (remote tcp "localhost:{port}"))')
    # 沙箱内只读取共享工具、规则与回执。运行状态写到会话目录。
    reads = [".config/git/ignore"]
    if binary.name in _AGENTS:
        reads.extend(
            [
                ".local/bin/layer-guard-hook",
                ".local/share/uv/python",
                ".local/share/uv/tools/layer-guard",
                ".local/state/layer-guard/receipts",
                ".agents/layer-guard",
                ".agents/skills",
                ".config/magpie/library.json",
                ".config/magpie/library/hooks",
                ".config/magpie/library/plugins",
                ".config/magpie/library/skills",
                ".config/magpie/skill-router",
            ]
        )
        reads.extend([_AGENTS[binary.name] + "/skills", _AGENTS[binary.name] + "/bin"])
        if binary.name == "pi":
            reads.extend([".pi/agent/extensions", ".pi/agent/npm"])
        if binary.name == "dsh":
            reads.append(".dsh/magpie-hooks.json")
            lines.append('(allow file-read* (subpath "/Applications/DeepSeek Harness.app"))')
        if binary.name == "codex":
            reads.extend(
                [
                    ".codex/packages",
                    ".codex/magpie-models.json",
                    ".codex/magpie-models-fixed.json",
                    ".codex/hooks.json",
                    ".codex/.hook-trust",
                ]
            )
    for item in reads:
        allowed = home / item
        lines.append(f"(allow file-read* (subpath {_quote(allowed)}))")
        for parent in allowed.parents:
            lines.append(f"(allow file-read-metadata (literal {_quote(parent)}))")
    for directory in (root, scratch, home, binary.parent, binary.resolve().parent):
        for parent in (directory, *directory.parents):
            lines.append(f"(allow file-read-metadata (literal {_quote(parent)}))")
    # 规则只接受可精确表达的目录或文件名。无法表达的模式不静默放过。
    rules = load_rules(project_root=root)
    protected = (".git", ".agents", ".safehouse", ".claude", ".codex", ".pi", ".dsh", ".env")
    for name in protected:
        lines.append(
            f"(deny file-write* (require-all (subpath {_quote(root)}) "
            f'(regex #"/[.]{name[1:]}(/|$)")))'
        )
    lines.append(f"(deny file-write* (literal {_quote(scratch / 'gitconfig')}))")
    lines.append('(deny file-read-data file-write* (regex #"/[.]env([.][^/]*)?(/|$)"))')
    if binary.name == "dsh":
        lines.append(f"(allow file-read-data (literal {_quote(scratch / '.dsh/.env')}))")
        lines.append(f"(deny file-write* (literal {_quote(scratch / 'dsh_runner.py')}))")
        lines.append(f"(allow file-read* (literal {_quote(Path(sys.executable))}))")
    for glob in rules.deny_globs:
        pattern = glob.removesuffix("/**")
        if not re.fullmatch(r"(?:\*\*/)?[a-zA-Z0-9_.*/-]+", pattern):
            raise RuleError(f"沙箱无法转换禁止路径 {glob!r}。")
        if not pattern or pattern.startswith("/") or ".." in Path(pattern).parts:
            raise RuleError(f"沙箱无法转换禁止路径 {glob!r}。")
        if "*" not in pattern:
            lines.append(f"(deny file-write* (subpath {_quote(root / pattern)}))")
            continue
        if not pattern.startswith("**/") or "/" in pattern[3:]:
            raise RuleError(f"沙箱无法转换禁止路径 {glob!r}。")
        segment = pattern[3:].replace(".", "[.]").replace("*", "[^/]*")
        lines.append(
            f'(deny file-write* (require-all (subpath {_quote(root)}) (regex #"/{segment}(/|$)")))'
        )
    # 预先封住现存的嵌套项目和多名硬链接。拒绝穿过目录链接扫描。
    pending = [root]
    while pending:
        folder = pending.pop()
        if folder != root and (
            (folder / ".git").exists() or (folder / ".agents/layer-guard/rules.toml").exists()
        ):
            lines.append(f"(deny file-read-data file-write* (subpath {_quote(folder)}))")
            continue
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in protected and not any(
                        Path(entry.path).relative_to(root).full_match(g) for g in rules.deny_globs
                    ):
                        pending.append(Path(entry.path))
                elif entry.stat(follow_symlinks=False).st_nlink > 1:
                    lines.append(f"(deny file-write* (literal {_quote(Path(entry.path))}))")
    return "\n".join(lines) + "\n"


def _configure(agent: str, scratch: Path, address: str, arguments: list[str]) -> dict[str, str]:
    """为受管 CLI 准备临时配置，保留原有 Hook 和模型选择。

    Args:
        agent: pi、claude、codex 或 dsh。
        scratch: 当前会话专用的私有目录。
        address: 仅本次运行有效的回环地址。
        arguments: 原始命令参数，用于定位所选 DSH 配置。

    Returns:
        dict[str, str]: CLI 定位本次配置所需的环境变量。

    Examples:
        ```python
        _configure("pi", scratch, address, [])
        ```
    """
    source = Path.home() / _AGENTS[agent]
    library = json.loads((Path.home() / ".config/magpie/library.json").read_text(encoding="utf-8"))
    if not any(
        item.get("name") == "layer-guard" and agent in item.get("agents", [])
        for item in library.get("mcp", [])
    ):
        raise RuleError(f"Magpie 未向 {agent} 分配 Layer Guard，无法启用写入前检查。")
    hook_config = {
        "pi": "settings.json",
        "claude": "settings.json",
        "codex": "hooks.json",
        "dsh": "magpie-hooks.json",
    }
    hook = (source / hook_config[agent]).read_text(encoding="utf-8")
    required = "magpie-global-hooks" if agent == "pi" else "before-tool"
    if required not in hook:
        raise RuleError(f"{agent} 缺少受管的 Magpie Hook。")
    dest = scratch / _AGENTS[agent]
    dest.mkdir(parents=True)
    files = {
        "pi": ["settings.json", "models.json", "mcp.json"],
        "claude": ["settings.json", "../.claude.json"],
        "codex": ["config.toml"],
        "dsh": ["settings.yaml", "cordis.patch.yml", "magpie-hooks.json"],
    }[agent]
    links = ["skills"]
    if agent == "codex":
        # 仅链接原 Hook 及其现存的信任记录，不生成或替换任何信任摘要。
        links.extend(["hooks.json", ".hook-trust"])
    if agent == "pi":
        links.extend(["extensions", "npm"])
        (scratch / ".config").mkdir(exist_ok=True)
        (scratch / ".config/magpie").symlink_to(Path.home() / ".config/magpie")
    if agent == "dsh":
        if Path.cwd() != find_project_root(Path.cwd()):
            raise RuleError("请从项目根目录启动 DSH，以便与 workspace-write 范围保持一致。")
        # 只向 DSH 提供 Magpie 的本地占位符，不复制其他供应商凭据。
        (dest / ".env").write_text("MAGPIE_GATEWAY_KEY=magpie\n", encoding="utf-8")
        selected = arguments[1:] if arguments[:1] == ["--profile"] else arguments
        profile = selected[0] if selected else "dsh-tui"
        if profile in ("tui", "--version", "-V", "--help", "-h"):
            profile = "dsh-tui"
        if profile not in ("dsh-tui", "headless"):
            raise RuleError("受管 DSH 只支持 headless 和 tui，请明确指定 profile。")
        folder = "profiles/" + profile
        if (source / folder).is_dir():
            (dest / folder).mkdir(parents=True)
            files.extend(
                f"{folder}/{name}" for name in ("cordis.yml", "cordis.patch.yml", "package.json")
            )
            # DSH 按插件的真实路径判断是否使用内置依赖，链接回原目录会丢失依赖。
            modules = Path(folder) / "node_modules"
            if (source / modules).is_dir():
                shutil.copytree(source / modules, dest / modules, symlinks=True)
    for name in links:
        if (source / name).exists():
            (dest / name).symlink_to(source / name)
    for name in files:
        origin = source / name
        if not origin.is_file():
            if agent == "dsh" and name == "cordis.patch.yml":
                continue
            raise RuleError(f"缺少 {agent} 配置文件 {name}。")
        data = origin.read_text(encoding="utf-8").replace(_GATEWAY, address)
        if agent == "codex" and name == "config.toml":
            # 保留 Hook 信任记录，剔除其他模型服务的密钥和无关的 MCP 启动项。
            data = re.sub(
                r"(?ms)^\[(?:model_providers|mcp_servers)\.(?!magpie(?:\]|\.))[^\n]*\n.*?(?=^\[|\Z)",
                "",
                data,
            )
            config = tomllib.loads(data)
            if any(
                set(config.get(section, {})) - {"magpie"}
                for section in ("model_providers", "mcp_servers")
            ):
                raise RuleError("无法隔离 Codex 的其他模型或 MCP 配置。")
            data = data.replace(str(source / "hooks.json") + ":", str(dest / "hooks.json") + ":")
        target = dest / name
        if name == "../.claude.json":
            config = json.loads(data)
            data = json.dumps(
                {
                    "hasCompletedOnboarding": config.get("hasCompletedOnboarding", False),
                    "mcpServers": {"magpie": config["mcpServers"]["magpie"]},
                }
            )
            target = dest / ".claude.json"
        target.write_text(data, encoding="utf-8")
        target.chmod(0o600)
    if agent == "dsh":
        _install_dsh_runner(dest, folder)
    variable = {
        "codex": "CODEX_HOME",
        "pi": "PI_CODING_AGENT_DIR",
        "claude": "CLAUDE_CONFIG_DIR",
        "dsh": "DSH_HOME",
    }[agent]
    return {variable: str(dest)}


def _install_dsh_runner(dest: Path, folder: str) -> None:
    """在私有配置中接入 DSH 的 runnerCommand，避免重复初始化 Seatbelt。

    Args:
        dest: 当前会话的 DSH 配置目录。
        folder: 已选择的相对 profile 路径。

    Returns:
        None: 仅追加沙箱执行器设置，保留 DSH 的命令 Hook 和权限判断。

    Raises:
        RuleError: 未找到项目对应的受管配置。
        OSError: 读写会话目录失败。

    Examples:
        ```python
        _install_dsh_runner(dest, "profiles/headless")
        ```
    """
    patch_file = dest / folder / "cordis.patch.yml"
    if not patch_file.is_file() or "magpie-hooks.json" not in patch_file.read_text(
        encoding="utf-8"
    ):
        raise RuleError("找不到 DSH 的 Magpie Hook 配置。")
    runner = dest.parent / "dsh_runner.py"
    shutil.copyfile(Path(__file__).with_name("dsh_runner.py"), runner)
    argv = [sys.executable, "-I", "-B", str(runner), str(find_project_root(Path.cwd()))]
    with patch_file.open("a", encoding="utf-8") as patch:
        patch.write(
            "\n- id: sandbox\n  config:\n"
            f"    runnerCommand: {json.dumps(argv, ensure_ascii=False)}\n"
            '    runnerFailureSignatures: ["layer-guard:"]\n'
        )


def run(command: list[str]) -> int:
    """使用 macOS 沙箱运行命令，保留终端及退出码。

    Args:
        command: 非空命令和参数，按原样传给子进程，不经 shell 拼接。

    Returns:
        int: 命令退出码；启动失败时抛出异常，不在宿主直接重试。

    Raises:
        RuleError: 平台、项目、依赖或规则不满足运行条件。
        OSError: 安装、网络绑定或启动失败。

    Examples:
        ```python
        run(["pi", "--version"])
        ```
    """
    if sys.platform != "darwin":
        raise RuleError("layer-guard run 目前需要 macOS 和 Agent Safehouse 0.14.0。")
    root = find_project_root(Path.cwd())
    if not ((root / ".git").exists() or (root / ".agents/layer-guard/rules.toml").is_file()):
        raise RuleError("请在 Git 项目或含项目规则的目录内运行。")
    home = Path.home().resolve()
    if home.is_relative_to(root) or Path("/private/tmp").is_relative_to(root):
        raise RuleError("不能将用户主目录、系统临时目录或其上级作为可写项目。")
    if root.is_relative_to(home) and root.relative_to(home).parts[0].casefold() in {
        ".agents",
        ".config",
        ".ssh",
        ".gnupg",
        ".aws",
        ".local",
        ".claude",
        ".codex",
        ".dsh",
        ".pi",
        ".orca",
        "library",
    }:
        raise RuleError("不能将受保护的用户配置目录作为可写项目。")
    program = shutil.which(command[0]) if command else None
    if not program:
        raise RuleError("请提供可执行的命令，例如 layer-guard run -- pi。")
    binary = Path(program).absolute()
    agent = binary.name
    with tempfile.TemporaryDirectory(prefix="layer-guard-", dir="/tmp") as tmp:
        scratch = Path(tmp).resolve()
        if scratch.is_relative_to(root):
            raise RuleError("会话目录与项目范围重叠。")
        env = {
            key: os.environ[key]
            for key in ("USER", "HOME", "TERM", "LANG", "LC_ALL", "COLORTERM", "SHELL")
            if key in os.environ
        }
        (scratch / "tmp").mkdir()
        env.update(
            PATH=os.environ.get("PATH", os.defpath),
            TMPDIR=str(scratch / "tmp"),
            CLAUDE_CODE_TMPDIR=str(scratch / "tmp"),
            XDG_CACHE_HOME=str(scratch / "cache"),
            XDG_STATE_HOME=str(scratch / "state"),
            ZTXTECH_HOOK_STATE_DIR=str(scratch / "hooks"),
            GIT_OPTIONAL_LOCKS="0",
            PYTHONDONTWRITEBYTECODE="1",
        )
        # 只继承宿主 Git 的 Hook 路径，保持项目元数据只读，不复制凭据。
        git = subprocess.run(
            ["/usr/bin/git", "config", "--global", "--path", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if git.returncode not in (0, 1):
            raise RuleError("无法确认全局 Git Hook 设置。")
        git_config = scratch / "gitconfig"
        hooks = Path(git.stdout.rstrip("\n")) if git.returncode == 0 else None
        content = "[core]\n\thooksPath = " + _quote(hooks) if hooks else ""
        git_config.write_text(content, encoding="utf-8")
        env["GIT_CONFIG_GLOBAL"] = str(git_config)
        scope = gateway(root, agent) if agent in _AGENTS else nullcontext(("", None))
        with scope as (address, port):
            if agent in _AGENTS:
                env.update(_configure(agent, scratch, address, command[1:]))
            profile = scratch / "sandbox.sb"
            profile.write_text(_policy(root, scratch, binary, port, hooks), encoding="utf-8")
            argv = [
                "/usr/bin/sandbox-exec",
                "-f",
                str(profile),
                "--",
                str(binary.resolve() if agent == "dsh" else binary),
                *command[1:],
            ]
            with subprocess.Popen(argv, env=env, close_fds=True) as process:
                try:
                    code = process.wait()
                except KeyboardInterrupt:
                    process.send_signal(signal.SIGINT)
                    code = process.wait()
                return code if code >= 0 else 128 - code
