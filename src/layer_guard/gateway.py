"""沙箱会话专用的本机 Magpie 转发入口。"""

from __future__ import annotations

import http.client
import json
import secrets
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import mcp

_MODEL_PATHS = {
    "/v1/responses",
    "/v1/responses/compact",
    "/v1/chat/completions",
    "/v1/messages",
    "/v1/messages/count_tokens",
}


class _Gateway(BaseHTTPRequestHandler):
    """只转发模型请求和当前项目的位置声明，不记录请求路径、正文或凭据。"""

    def log_message(self, format: str, *args: object) -> None:
        """禁用默认访问日志，避免记录会话地址。

        Args:
            format: HTTP 服务提供的格式串。
            *args: 格式化参数。

        Returns:
            None: 不输出日志。

        Examples:
            ```python
            handler.log_message("%s", "POST")
            ```
        """

    def do_POST(self) -> None:
        """检查请求路径和大小，以固定上游地址转发允许的请求。

        Returns:
            None: 响应写入当前 HTTP 连接。

        Examples:
            ```python
            handler.do_POST()
            ```
        """
        url = urlsplit(self.path)
        prefix = self.server.prefix
        if not url.path.startswith(prefix) or url.scheme or url.netloc:
            self.send_error(403)
            return
        path = url.path[len(prefix) :]
        try:
            length = int(self.headers.get("Content-Length", "-1"))
        except ValueError:
            length = -1
        if not 0 <= length <= 64 * 1024 * 1024 or self.headers.get("Transfer-Encoding"):
            self.send_error(413)
            return
        body = self.rfile.read(length)
        if path == self.server.mcp_path:
            self._mcp(body)
        elif path in _MODEL_PATHS:
            self._forward(path + ("?" + url.query if url.query else ""), body)
        else:
            self.send_error(403)

    def _mcp(self, body: bytes) -> None:
        """限定工具及项目，向 Magpie 提交重建后的参数。

        Args:
            body: 客户端 JSON-RPC 请求的 UTF-8 字节。

        Returns:
            None: 输出本地协议响应或转发工具结果。

        Examples:
            ```python
            handler._mcp(b'{"id":1,"method":"tools/list"}')
            ```
        """
        try:
            request = json.loads(body)
        except (ValueError, RecursionError):
            self.send_error(400)
            return
        if not isinstance(request, dict):
            self.send_error(400)
            return
        method = request.get("method")
        if method == "tools/call":
            params = request.get("params")
            if not isinstance(params, dict):
                self.send_error(400)
                return
            name = params.get("name")
            args = params.get("arguments", {})
            root = self.server.root
            if (
                name not in ("layer-guard__check_file_creation", "layer-guard__list_categories")
                or not isinstance(args, dict)
                or args.get("root", str(root)) != str(root)
            ):
                self.send_error(403)
                return
            call = {"name": name, "arguments": {**args, "root": str(root)}}
            if self.server.mcp_path.endswith("/dsh"):
                call = {"name": "call_tool", "arguments": call}
            data = {"jsonrpc": "2.0", "id": request.get("id"), "method": method, "params": call}
            self._forward(self.server.mcp_path, json.dumps(data).encode(), model=False)
            return
        if method not in (
            "initialize",
            "notifications/initialized",
            "tools/list",
            "ping",
            "server/discover",
        ):
            self.send_error(403)
            return
        response = mcp.handle_request(request)
        if response is None:
            self.send_response(202)
            self.end_headers()
            return
        if method == "tools/list":
            for tool in response["result"]["tools"]:
                tool["name"] = "layer-guard__" + tool["name"]
                tool["inputSchema"]["properties"].pop("root")
                required = tool["inputSchema"]["required"]
                if "root" in required:
                    required.remove("root")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(response).encode())

    def _forward(self, path: str, body: bytes, *, model: bool = True) -> None:
        """向本机 Magpie 转发固定路由的请求，逐块回送流式响应。

        Args:
            path: 已检查的上游请求路径。
            body: 请求正文。
            model: True 转发模型请求头（默认），False 使用 MCP 请求头。

        Returns:
            None: 本次请求结束后关闭上游连接。

        Examples:
            ```python
            handler._forward("/v1/responses", b"{}")
            ```
        """
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if model:
            for key in (
                "Authorization",
                "X-Api-Key",
                "Anthropic-Version",
                "Anthropic-Beta",
                "Accept",
            ):
                if key in self.headers:
                    headers[key] = self.headers[key]
        conn = http.client.HTTPConnection("127.0.0.1", 3425, timeout=300)
        try:
            conn.request("POST", path, body=body, headers=headers)
            result = conn.getresponse()
            self.send_response(result.status)
            self.send_header("Content-Type", result.getheader("Content-Type", "application/json"))
            self.end_headers()
            while block := result.read1(65536):
                self.wfile.write(block)
        except (OSError, http.client.HTTPException):
            self.close_connection = True
        finally:
            conn.close()


@contextmanager
def gateway(root: Path, agent: str) -> Iterator[tuple[str, int]]:
    """为本次会话分配独占的回环入口，结束时释放端口。

    Args:
        root: 本次会话的真实项目根目录。
        agent: Magpie 目标名，支持 pi、codex、claude、dsh。

    Yields:
        tuple[str, int]: 带随机路径前缀的本机地址和端口。

    Returns:
        None: 退出上下文时停止接收请求。

    Examples:
        ```python
        with gateway(Path.cwd(), "pi") as (url, port):
            assert port > 1024
        ```
    """
    with ThreadingHTTPServer(("127.0.0.1", 0), _Gateway) as server:
        server.prefix = "/" + secrets.token_urlsafe(32)
        server.root = root
        server.mcp_path = "/mcp/magpie/hub/" + agent
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{server.prefix}", server.server_port
        finally:
            server.shutdown()
            thread.join()
