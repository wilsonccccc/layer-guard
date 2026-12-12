"""回归检查启动参数、策略生成与会话网关。"""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from layer_guard import cli, dsh_runner, sandbox
from layer_guard.gateway import _Gateway, gateway
from layer_guard.rules import RuleError


class SandboxTest(unittest.TestCase):
    """检查启动失败时的行为和工作目录约束。"""

    def test_argv_and_exit_code(self) -> None:
        """保留空格、选项分隔符和子命令退出码。

        Returns:
            None: 断言失败时抛出异常。

        Examples:
            ```python
            main(["run", "--", "pi", "-p", "one argument"])
            ```
        """
        args = ["pi", "-p", "one argument", "--", "$(false)"]
        with patch.object(sandbox, "run", return_value=23) as run:
            self.assertEqual(cli.main(["run", "--", *args]), 23)
        run.assert_called_once_with(args)

    def test_shortcuts(self) -> None:
        """确认四个快捷入口使用相同的沙箱启动命令。

        Returns:
            None: 断言失败时抛出异常。

        Examples:
            ```python
            cli.launch_agent()
            ```
        """
        for name in ("pi", "codex", "dsh", "claude"):
            argv = ["/bin/lg-" + name, "--version"]
            with (
                patch.object(cli.sys, "argv", argv),
                patch.object(sandbox, "run", return_value=9) as run,
            ):
                self.assertEqual(cli.launch_agent(), 9)
                run.assert_called_once_with([name, "--version"])

    def test_dsh_requires_inherited_policy(self) -> None:
        """缺少外层策略、只读请求和额外写入根均不得执行命令。

        Returns:
            None: 断言失败时抛出异常。

        Examples:
            ```python
            dsh_runner.main(["/project", "--", "pwd"])
            ```
        """
        root = str(Path.cwd())
        base = [
            root,
            "--ro-bind",
            "/",
            "/",
            "--dev",
            "/dev",
            "--unshare-pid",
            "--proc",
            "/proc",
            "--die-with-parent",
        ]
        write = ["--tmpfs", "/tmp", "--bind", root, root]
        with (
            patch.object(dsh_runner, "_confined", return_value=False) as confined,
            patch.object(os, "execvp") as execute,
            contextlib.redirect_stderr(io.StringIO()),
        ):
            for policy in (write, [], [*write, "--bind", "/", "/"]):
                self.assertEqual(dsh_runner.main([*base, *policy, "--", "pwd"]), 126)
            confined.assert_called_once_with(Path.cwd())
            execute.assert_not_called()

    def test_fail_closed(self) -> None:
        """缺少平台支持时不启动宿主进程。

        Returns:
            None: 断言失败时抛出异常。

        Examples:
            ```python
            main(["run", "--", "pi"])
            ```
        """
        with (
            patch.object(sandbox.sys, "platform", "linux"),
            patch.object(subprocess, "Popen") as spawn,
            contextlib.redirect_stderr(io.StringIO()) as error,
        ):
            self.assertEqual(cli.main(["run", "--", "pi"]), 1)
            self.assertIn("macOS", error.getvalue())
            spawn.assert_not_called()

    def test_policy_inputs(self) -> None:
        """校验发行文件、项目范围、禁止路径及命令的网络授权。

        Returns:
            None: 断言失败时抛出异常。

        Examples:
            ```python
            sandbox.run(["/bin/sh", "-c", "pwd"])
            ```
        """
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {"HOME": folder}):
            home = Path(folder).resolve()
            root, scratch = home / '项目 "A"', home / "state"
            (root / "nested/.git").mkdir(parents=True)
            (root / ".agents/layer-guard").mkdir(parents=True)
            scratch.mkdir()
            engine = home / ".local/bin/safehouse"
            engine.parent.mkdir(parents=True)
            engine.write_bytes(b"fake")
            rules = home / "rules.toml"
            rules.write_text(
                'version = 1\n[defaults]\ndeny_globs = ["build/**"]\n'
                '[categories.docs]\nallowed = ["docs/**"]\n'
            )
            os.environ["LAYER_GUARD_HOME"] = str(home)
            command = Path("/bin/sh")
            with patch.object(subprocess, "run") as generate:
                with self.assertRaises(RuleError):
                    sandbox._policy(root, scratch, command, None)
                generate.assert_not_called()
                generate.return_value.stdout = "(version 1)\n(deny default)\n(allow file-write*)"
                with patch.object(
                    sandbox, "_SAFEHOUSE_SHA256", hashlib.sha256(b"fake").hexdigest()
                ):
                    policy = sandbox._policy(root, scratch, command, None)
                    self.assertNotIn("(allow network-outbound", policy)
                    self.assertIn('(deny file-write* (subpath "/"))', policy)
                    nested = sandbox._quote(root / "nested")
                    build = sandbox._quote(root / "build")
                    self.assertIn(f"(deny file-read-data file-write* (subpath {nested}))", policy)
                    self.assertIn(f"(deny file-write* (subpath {build}))", policy)
                    self.assertIn("--trust-workdir-config=false", generate.call_args.args[0])
                    self.assertEqual(generate.call_args.kwargs["cwd"], scratch)
                    extra = root / ".agents/layer-guard/rules.toml"
                    extra.write_text('version = 1\n[defaults]\ndeny_globs = ["src/?/x"]\n')
                    with self.assertRaises(RuleError):
                        sandbox._policy(root, scratch, command, None)

    def test_dsh_runner_resource(self) -> None:
        """确认包资源可用且缺少受管配置时拒绝启动。

        Returns:
            None: 断言失败时抛出异常。

        Examples:
            ```python
            sandbox.run(["dsh", "headless"])
            ```
        """
        self.assertTrue(Path(sandbox.__file__).with_name("dsh_runner.py").is_file())
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(RuleError):
                sandbox._install_dsh_runner(Path(folder), "profiles/headless")


class GatewayTest(unittest.TestCase):
    """通过真实回环连接检查会话地址、MCP 发现和项目绑定。"""

    def post(self, address: str, path: str, request: object) -> tuple[int, bytes]:
        """向会话网关提交一次请求。

        Args:
            address: 当前会话的回环地址。
            path: 网关下的路径。
            request: 可序列化为 JSON 的请求。

        Returns:
            tuple[int, bytes]: HTTP 状态码和响应体。

        Examples:
            ```python
            self.post(address, "/unknown", {})
            ```
        """
        url = urlsplit(address)
        conn = http.client.HTTPConnection(url.netloc, timeout=3)
        try:
            conn.request("POST", url.path + path, json.dumps(request))
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def test_tool_discovery(self) -> None:
        """仅提供两个工具且移除调用方的根目录参数。

        Returns:
            None: 断言失败时抛出异常。

        Examples:
            ```python
            self.post(address, path, {"id": 1, "method": "tools/list"})
            ```
        """
        path = "/mcp/magpie/hub/pi"
        with gateway(Path.cwd(), "pi") as (address, port):
            query = {"id": 1, "method": "tools/list"}
            self.assertEqual(self.post(f"http://127.0.0.1:{port}", path, query)[0], 403)
            self.assertEqual(self.post(address, "/mcp/magpie/hub/claude", query)[0], 403)
            status, data = self.post(address, path, query)
            self.assertEqual(status, 200)
            tools = json.loads(data)["result"]["tools"]
            self.assertEqual(
                {tool["name"] for tool in tools},
                {"layer-guard__check_file_creation", "layer-guard__list_categories"},
            )
            for tool in tools:
                for field in ("properties", "required"):
                    self.assertNotIn("root", tool["inputSchema"][field])
            self.assertEqual(
                self.post(address, path, {"id": 2, "method": "server/discover"})[0], 200
            )
        with self.assertRaises(OSError):
            self.post(address, path, query)

    def test_rejects_cross_project_and_unregistered_calls(self) -> None:
        """拒绝跨项目、共享工具和管理请求，确保没有转发。

        Returns:
            None: 断言失败时抛出异常。

        Examples:
            ```python
            self.post(address, "/admin", {})
            ```
        """
        with gateway(Path.cwd(), "pi") as (address, _), patch.object(_Gateway, "_forward") as send:
            path = "/mcp/magpie/hub/pi"
            for params in [
                {"name": "call_tool"},
                {"name": "layer-guard__list_categories", "arguments": {"root": "/"}},
                {"name": "layer-guard__check_file_creation", "arguments": []},
            ]:
                query = {"id": 1, "method": "tools/call", "params": params}
                self.assertEqual(self.post(address, path, query)[0], 403)
            self.assertEqual(self.post(address, "/admin", {})[0], 403)
            self.assertEqual(self.post(address, path, [query])[0], 400)
            send.assert_not_called()

    def test_forward_project_and_dsh(self) -> None:
        """使用固定项目，只有 DSH 路由加上工具包装。

        Returns:
            None: 断言失败时抛出异常。

        Examples:
            ```python
            self.post(address, path, query)
            ```
        """
        root = Path.cwd()
        params = {"name": "layer-guard__list_categories", "arguments": {}}
        query = {"id": 1, "method": "tools/call", "params": params}
        for agent in ("dsh", "pi"):
            handler = object.__new__(_Gateway)
            handler.server = Mock(root=root, mcp_path="/mcp/magpie/hub/" + agent)
            with patch.object(handler, "_forward") as forward:
                handler._mcp(json.dumps(query).encode())
            data = json.loads(forward.call_args.args[1])["params"]
            if agent == "dsh":
                self.assertEqual(data["name"], "call_tool")
                data = data["arguments"]
            self.assertEqual(data["arguments"], {"root": str(root)})
            self.assertEqual(data["name"], params["name"])
            self.assertFalse(forward.call_args.kwargs["model"])
