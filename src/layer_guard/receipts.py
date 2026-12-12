"""文件创建审批回执的存取。

回执按目标文件的绝对路径登记，默认有效期 10 分钟。MCP 校验通过时写入回执，
写入前 hook 核对项目、路径、时效和当前规则。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import secrets
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .rules import find_project_root

DEFAULT_TTL_SECONDS = 600.0
_TEMP_ATTEMPTS = 100


class ReceiptError(Exception):
    """回执目录不可信或不可用。

    回执目录被别人可写时，其他用户可以伪造或替换回执，所以签发和查询都会拒绝。

    Examples:
        ```python
        ReceiptError("回执目录对其他用户可写")
        ```
    """


def _default_receipts_dir() -> Path:
    """返回默认回执目录。

    Returns:
        Path: ``~/.local/state/layer-guard/receipts``。

    Examples:
        ```python
        _default_receipts_dir().name
        ```
    """
    return Path.home() / ".local" / "state" / "layer-guard" / "receipts"


def receipts_dir() -> Path:
    """返回回执目录。

    固定为 ``~/.local/state/layer-guard/receipts``，不接受环境变量覆盖：回执只能
    放在一个能证明只属于当前用户的目录里，共享目录无法给出这种保证。

    Returns:
        Path: 存放回执 JSON 的目录。

    Examples:
        ```python
        receipts_dir().name
        ```
    """
    return _default_receipts_dir()


def _require_permitted(info: os.stat_result, path: Path) -> None:
    """判断一个目录的属主和权限是否可接受。

    Args:
        info: 该目录的 ``stat`` 结果，可来自 ``stat`` 或 ``fstat``。
        path: 用于错误信息的路径。

    Returns:
        None: 可接受时无返回值。

    Raises:
        ReceiptError: 目录不属于当前用户或 root，或是可写且没有 sticky 位。

    Examples:
        ```python
        _require_permitted(os.stat(Path.home()), Path.home())
        ```
    """
    if info.st_uid not in (0, os.getuid()):
        raise ReceiptError(f"回执路径「{path}」不属于当前用户")
    writable = info.st_mode & 0o022
    sticky = info.st_mode & stat.S_ISVTX
    if writable and not sticky:
        # 带 sticky 位的目录（如 /tmp）别人不能删除或重命名我们的条目，
        # 只有不带 sticky 的可写目录才能被用来替换路径。
        raise ReceiptError(
            f"回执路径「{path}」的权限是 {stat.S_IMODE(info.st_mode):o}，"
            "对组或其他用户可写且没有 sticky 位，别人可以替换目录或伪造回执；"
            "请修正这一权限"
        )


def _trust_chain(directory: Path) -> list[Path]:
    """列出回执目录到文件系统根之间需要检查的路径。

    Args:
        directory: 回执目录。

    Returns:
        list[Path]: 从回执目录向上直到根目录（包含两端）的路径。

    Examples:
        ```python
        _trust_chain(Path.home() / ".local" / "state")
        ```
    """
    chain: list[Path] = []
    current = directory.resolve()
    while True:
        chain.append(current)
        if current == current.parent:
            break
        current = current.parent
    return chain


def _open_directory(directory: Path) -> int:
    """打开回执目录，并校验打开的这个目录本身。

    校验用的是描述符上取到的信息，不再按路径重新解析：即使请求的路径在校验之后
    被换成别的目录或符号链接，通过这道检查的也只是实际打开的那个目录。后续读写
    都使用这个描述符，不会落到别处。

    Args:
        directory: 回执目录。

    Returns:
        int: 目录描述符，调用方负责关闭。

    Raises:
        ReceiptError: 目录不可信（不是目录、不属于当前用户、可写且无 sticky 位）。
        OSError: 目录无法打开。

    Examples:
        ```python
        descriptor = _open_directory(Path.home() / ".local" / "state")
        os.close(descriptor)
        ```
    """
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _verify_directory(descriptor)
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def _verify_directory(descriptor: int) -> None:
    """校验已打开的目录描述符及其上级。

    目录本身按 ``fstat`` 判断，上级按描述符反查到的真实路径逐层判断；反查不到
    真实路径时拒绝，不跳过上级校验。

    Args:
        descriptor: 已打开的目录描述符。

    Returns:
        None: 校验通过时无返回值。

    Raises:
        ReceiptError: 目录或某个上级不可信。

    Examples:
        ```python
        _verify_directory(os.open(Path.home(), os.O_RDONLY))
        ```
    """
    info = os.fstat(descriptor)
    if not stat.S_ISDIR(info.st_mode):
        raise ReceiptError("回执路径不是目录")
    path = _descriptor_path(descriptor)
    if path is None:
        # 拿不到描述符的真实路径就无法确认上级，不能跳过这一步直接信任。
        raise ReceiptError("无法确认回执目录的真实路径，拒绝签发或读取回执")
    _require_permitted(info, path)
    for parent in _trust_chain(path)[1:]:
        try:
            info = parent.stat()
        except OSError as exc:
            raise ReceiptError(f"回执路径「{parent}」不可用：{exc}") from exc
        if not stat.S_ISDIR(info.st_mode):
            raise ReceiptError(f"回执路径「{parent}」不是目录")
        _require_permitted(info, parent)


def _descriptor_path(descriptor: int) -> Path | None:
    """取描述符对应的绝对路径。

    Args:
        descriptor: 已打开的描述符。

    Returns:
        Path | None: 真实路径；平台不支持时返回 ``None``。

    Examples:
        ```python
        _descriptor_path(os.open(Path.home(), os.O_RDONLY))
        ```
    """
    try:
        if sys.platform == "darwin":
            import fcntl

            # Python 3.13 的 fcntl 只接受整数、bytes 或 str；bytes 会被复制到
            # 可写缓冲区，返回值同样是 bytes。
            raw = fcntl.fcntl(descriptor, 50, b"\x00" * 1024)  # F_GETPATH
            return Path(os.fsdecode(raw.rstrip(b"\x00")))
        return Path(os.readlink(f"/proc/self/fd/{descriptor}"))
    except (OSError, ValueError):
        return None


def _receipt_path(target: Path) -> Path:
    """按目标绝对路径计算回执文件位置。

    Args:
        target: 目标文件的绝对路径。

    Returns:
        Path: 以路径哈希命名的回执文件。

    Examples:
        ```python
        _receipt_path(Path("/tmp/a.md")).name
        ```
    """
    digest = hashlib.sha256(str(target).encode("utf-8", "surrogatepass")).hexdigest()
    return receipts_dir() / f"{digest[:32]}.json"


@dataclass(frozen=True)
class Receipt:
    """一条文件创建回执。

    Attributes:
        path: 目标文件绝对路径。
        category: 声明的类别；未声明时为空字符串。
        created_at: 登记时间，Unix 时间戳。
        expires_at: 失效时间，Unix 时间戳。
        root: 签发回执时使用的项目根目录。

    Examples:
        ```python
        Receipt("/tmp/a.md", "docs", 0.0, 600.0, "/tmp").path
        ```
    """

    path: str
    category: str
    created_at: float
    expires_at: float
    root: str


def issue(
    target: Path,
    category: str,
    ttl: float = DEFAULT_TTL_SECONDS,
    now: float | None = None,
    *,
    root: Path | None = None,
) -> Receipt:
    """登记一条回执。

    Args:
        target: 目标文件绝对路径。
        category: 声明的类别。
        ttl: 有效期秒数。
        now: 当前时间；省略时使用系统时间。
        root: 已完成规则校验的项目根；省略时从目标的父目录发现。

    Returns:
        Receipt: 已写入的回执。

    Raises:
        ReceiptError: 回执目录不可信，或已校验的目标发生变化或越界。
        OSError: 创建目录、临时文件或替换回执失败；已有回执不被破坏。

    Examples:
        ```python
        issue(Path("/tmp/a.md"), "docs", ttl=60)
        ```
    """
    current = time.time() if now is None else now
    resolved = target.expanduser().resolve()
    project = find_project_root(resolved.parent) if root is None else root.resolve()
    if not resolved.is_relative_to(project) or (root is not None and target != resolved):
        raise ReceiptError("目标路径已改变或不在签发项目内，请重新声明。")
    receipt = Receipt(str(resolved), category, current, current + ttl, str(project))
    path = _receipt_path(resolved)
    directory = path.parent
    _ensure_directory(directory)
    data = json.dumps(
        {
            "path": receipt.path,
            "root": receipt.root,
            "category": receipt.category,
            "created_at": receipt.created_at,
            "expires_at": receipt.expires_at,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    descriptor = _open_directory(directory)
    try:
        temporary = _create_private_temp(descriptor, data)
        try:
            os.replace(temporary, path.name, src_dir_fd=descriptor, dst_dir_fd=descriptor)
        except BaseException:
            # 替换失败时不留下临时文件，也不覆盖已有的有效回执。
            with contextlib.suppress(OSError):
                os.unlink(temporary, dir_fd=descriptor)
            raise
    finally:
        os.close(descriptor)
    return receipt


def _ensure_directory(directory: Path) -> None:
    """确保回执目录存在且可信。

    目录不存在时以 ``0700`` 创建。已存在的目录不会被改权限：改权限无法证明里面
    已经放着的回执不是别人写的，所以不可信就拒绝，让使用者自己处理。

    Args:
        directory: 回执目录。

    Returns:
        None: 目录已存在且可信，或刚刚创建成功时无返回值。

    Raises:
        ReceiptError: 目录已存在但不可信。
        OSError: 创建目录失败。

    Examples:
        ```python
        _ensure_directory(Path.home() / ".local" / "state" / "layer-guard" / "receipts")
        ```
    """
    created = _create_missing(directory)
    descriptor = _open_directory(directory)
    try:
        if created:
            # 新建的目录统一按描述符再定一次 0700；已存在的目录不改权限，
            # 交给校验决定能否使用。
            os.fchmod(descriptor, 0o700)
            _require_permitted(os.fstat(descriptor), directory)
    finally:
        os.close(descriptor)


def _create_missing(directory: Path) -> bool:
    """自顶向下创建缺失的目录，并逐层设成 0700。

    不用 ``mkdir(parents=True)``：进程 umask 过严时它会把每层都建成 ``0000``，
    之后连自己都打不开。这里每建一层就补回 ``0700``，再继续下一层。

    Args:
        directory: 目标目录。

    Returns:
        bool: 本次调用是否创建了 ``directory`` 这一层。

    Raises:
        OSError: 某层无法创建或无法改权限。

    Examples:
        ```python
        _create_missing(Path.home() / ".local" / "state" / "layer-guard" / "receipts")
        ```
    """
    missing: list[Path] = []
    current = directory
    while not current.exists() and current != current.parent:
        missing.append(current)
        current = current.parent
    # 建之前先确认最近的已存在上级可信：不要在别人能写的目录里创建任何东西。
    _close(_open_directory(current))
    created = False
    for path in reversed(missing):
        try:
            _mkdir_private(path)
        except FileExistsError:
            # 别人抢先建了这一层：照样要校验，不合格就拒绝，不能当作没发生。
            _close(_open_directory(path))
            continue
        created = created or path == directory
        _tighten(path)
    return created


def _mkdir_private(path: Path) -> None:
    """以精确的 ``0700`` 创建一个目录。

    ``os.mkdir`` 的 mode 会被进程 umask 削减，``umask 0777`` 会建出 ``0000``，
    之后连属主都打不开。这里在创建期间把 umask 临时置零，权限不经过削减，也
    就不需要事后按路径补 ``chmod``。

    ``os.umask`` 是进程级状态。创建期间同进程的其他线程会看到临时值：它们此刻
    新建文件时用的也是这个临时 umask。本工具的 CLI 和 MCP 服务都是单线程同步执行，
    不受影响；以库的形式嵌进多线程进程时，需要把目录创建与同进程的其他文件创建、
    以及任何改写 umask 的代码串行化。

    Args:
        path: 要创建的目录。

    Returns:
        None: 创建成功时无返回值。

    Raises:
        FileExistsError: 目录已存在。
        OSError: 创建失败。

    Examples:
        ```python
        _mkdir_private(Path.home() / ".local" / "state" / "layer-guard" / "receipts")
        ```
    """
    previous = os.umask(0)
    try:
        os.mkdir(path, 0o700)
    finally:
        os.umask(previous)


def _tighten(directory: Path) -> None:
    """把一个刚创建的目录补成 0700。

    用 ``O_NOFOLLOW`` 打开描述符再 ``fchmod``：如果创建之后路径被换成符号链接，
    打开会失败，而不是顺着链接改掉别的文件的权限。生产代码里只按描述符改权限，
    没有任何按路径的 ``chmod``。

    Args:
        directory: 刚创建的目录。

    Returns:
        None: 权限已经补好时无返回值。

    Raises:
        ReceiptError: 打开的目录不属于当前用户。
        OSError: 目录无法打开或无法改权限。

    Examples:
        ```python
        _tighten(Path.home() / ".local" / "state" / "layer-guard" / "receipts")
        ```
    """
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ReceiptError(f"回执路径「{directory}」创建后不属于当前用户")
        # 本进程刚建的目录，权限就该是 0700；顺手抹平任何残留差异。
        if stat.S_IMODE(info.st_mode) != 0o700:
            os.fchmod(descriptor, 0o700)
    finally:
        os.close(descriptor)


def _close(descriptor: int) -> None:
    """关闭描述符，供一行式调用使用。

    Args:
        descriptor: 要关闭的描述符。

    Returns:
        None: 无返回值。

    Examples:
        ```python
        _close(os.open(Path.home(), os.O_RDONLY))
        ```
    """
    os.close(descriptor)


def _create_private_temp(descriptor: int, data: bytes) -> str:
    """在回执目录里独占创建临时文件并完整写入数据。

    临时文件名不可预测，并用 ``O_EXCL`` 在给定的目录描述符上创建：目录里已存在
    的同名文件或符号链接不会被打开或覆盖。写入失败时清理临时文件并关闭描述符。

    Args:
        descriptor: 回执目录的描述符。
        data: 要写入的字节。

    Returns:
        str: 写入完成的临时文件名（不含目录），权限为 0600。

    Raises:
        OSError: 创建或写入失败；此时临时文件已清理。

    Examples:
        ```python
        _create_private_temp(os.open(Path.home(), os.O_RDONLY), b"{}")
        ```
    """
    for _ in range(_TEMP_ATTEMPTS):
        name = f"{secrets.token_hex(16)}.tmp"
        try:
            file = os.open(
                name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
                dir_fd=descriptor,
            )
        except FileExistsError:
            continue
        try:
            # umask 可能把 0600 削掉，用描述符补回，避免自己都读不了。
            os.fchmod(file, 0o600)
        except BaseException:
            os.close(file)
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=descriptor)
            raise
        break
    else:
        raise OSError(f"回执目录里连续 {_TEMP_ATTEMPTS} 次无法创建临时文件")
    try:
        try:
            handle = os.fdopen(file, "wb")
        except BaseException:
            # fdopen 没接管描述符时必须自己关，否则每失败一次泄漏一个。
            os.close(file)
            raise
        with handle:
            handle.write(data)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(name, dir_fd=descriptor)
        raise
    return name


def lookup(target: Path, now: float | None = None) -> Receipt | None:
    """查询目标文件的有效回执。

    回执文件必须由当前用户拥有、是普通文件，且不对组或其他用户可写；不跟随
    符号链接。读取通过已校验目录的描述符进行，路径在校验之后被替换不影响结果。

    Args:
        target: 目标文件绝对路径。
        now: 当前时间；省略时使用系统时间。

    Returns:
        Receipt | None: 有效回执；不存在、过期或内容损坏时返回 ``None``。

    Raises:
        ReceiptError: 回执目录不可信，或回执文件本身不可信。

    Examples:
        ```python
        lookup(Path("/tmp/a.md"))
        ```
    """
    # 查询只读：过期或内容不符的回执直接当作不存在，不删除文件。按读到的旧
    # 快照去删，会和另一个进程刚签发的新回执竞争，误删刚生效的回执。过期文件
    # 在下次声明同一路径时被覆盖。
    current = time.time() if now is None else now
    resolved = target.expanduser().resolve()
    path = _receipt_path(resolved)
    if not path.parent.exists():
        return None
    descriptor = _open_directory(path.parent)
    try:
        raw = _read_receipt(descriptor, path.name)
    finally:
        os.close(descriptor)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    try:
        stored = data["path"]
        root = data["root"]
        category = data["category"]
        created_at = float(data["created_at"])
        expires_at = float(data["expires_at"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if (
        stored != str(resolved)
        or not isinstance(root, str)
        or not isinstance(category, str)
        or not math.isfinite(created_at)
        or not math.isfinite(expires_at)
        or not created_at <= current < expires_at
    ):
        return None
    return Receipt(stored, category, created_at, expires_at, root)


def _read_receipt(descriptor: int, name: str) -> str | None:
    """从回执目录读取一个回执文件，并校验文件本身可信。

    Args:
        descriptor: 已校验回执目录的描述符。
        name: 回执文件名。

    Returns:
        str | None: 文件内容；回执不存在、不是普通文件或读取失败时返回 ``None``。

    Raises:
        ReceiptError: 回执文件属于其他用户，或对组与其他用户可写。

    Examples:
        ```python
        _read_receipt(os.open(Path.home(), os.O_RDONLY), "a.json")
        ```
    """
    try:
        # O_NONBLOCK：名字被换成 FIFO 时不会被阻塞在 open 上，普通文件不受影响。
        file = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=descriptor)
    except OSError:
        return None
    try:
        info = os.fstat(file)
        if not stat.S_ISREG(info.st_mode):
            return None
        if info.st_uid != os.getuid():
            raise ReceiptError(f"回执文件「{name}」不属于当前用户")
        if info.st_mode & 0o077:
            raise ReceiptError(
                f"回执文件「{name}」的权限是 {stat.S_IMODE(info.st_mode):o}，"
                "对组或其他用户可读写，别人可以伪造回执"
            )
        chunks = []
        while True:
            chunk = os.read(file, 65536)
            if not chunk:
                break
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        os.close(file)
    try:
        return b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError:
        return None
