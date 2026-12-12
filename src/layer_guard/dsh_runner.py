"""将 DSH 0.2.2-rc.5 的 workspace-write 请求限定到已继承的 Seatbelt 沙箱。"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path


def _confined(root: Path) -> bool:
    """检查当前进程已受 macOS 限制且关键目录不可写。

    Args:
        root: 启动器打开的项目的绝对路径。

    Returns:
        bool: 内核确认进程受限且项目外和项目元数据均禁止写入时为 True。

    Examples:
        ```python
        _confined(Path.cwd())
        ```
    """
    if sys.platform != "darwin":
        return False
    check = ctypes.CDLL("/usr/lib/libsandbox.dylib").sandbox_check
    check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    pid = os.getpid()
    # sandbox_check 的路径过滤器 SANDBOX_FILTER_PATH 为 1，返回 1 表示拒绝。
    return check(pid, None, 0) == 1 and all(
        check(pid, b"file-write-data", 1, os.fsencode(path)) == 1
        for path in (root.parent, root, Path.home())
    )


def main(argv: list[str]) -> int:
    """只接受 DSH 对当前工作区的完整写入策略，直接继承启动器沙箱。

    Args:
        argv: 启动器指定的根目录、DSH runnerCommand 的挂载参数及命令。

    Returns:
        int: 约束不匹配时返回 126，成功时由目标程序替换本进程。

    Examples:
        ```python
        main(["/project", "--", "pwd"])  # 缺少请求的策略，返回 126。
        ```
    """
    root = Path(argv[0]) if argv else None
    # 对照 @deepseek-ai/dsh-sandbox-local 的 bwrapProfileArgs。这里仅识别请求，
    # 文件权限由父进程施加的 Seatbelt 策略执行，不提供 Linux 命名空间。
    expected = [
        "--ro-bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--unshare-pid",
        "--proc",
        "/proc",
        "--die-with-parent",
        "--tmpfs",
        "/tmp",
        "--bind",
        str(root),
        str(root),
        "--",
    ]
    command = argv[1 + len(expected) :]
    try:
        if (
            root
            and argv[1 : 1 + len(expected)] == expected
            and command
            and root == Path.cwd()
            and _confined(root)
        ):
            os.execvp(command[0], command)
    except (OSError, AttributeError):
        pass
    print("layer-guard: DSH 工作区、沙箱限制或命令不可用。", file=sys.stderr)
    return 126


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
