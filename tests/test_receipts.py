"""回执存取的单元测试。"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from layer_guard.receipts import (
    ReceiptError,
    _create_private_temp,
    _open_directory,
    _trust_chain,
    issue,
    lookup,
    receipts_dir,
)


class ReceiptTest(unittest.TestCase):
    """回执登记、过期与损坏处理。"""

    def setUp(self) -> None:
        """创建临时 HOME，把回执目录隔离在临时目录里。

        Returns:
            None: 无返回值。

        Examples:
            ```python
            ReceiptTest("test").setUp()
            ```
        """
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        base = Path(self._temp.name)
        self.home = base / "home"
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.target = base / "docs" / "a.md"

    def test_issue_then_lookup(self) -> None:
        """登记后可在有效期内查到回执。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        receipt = issue(self.target, "docs", ttl=60, now=100.0)
        found = lookup(self.target, now=120.0)
        self.assertIsNotNone(found)
        self.assertEqual(found.category, "docs")
        self.assertEqual(receipt.expires_at, 160.0)

    def test_expired_receipt_is_ignored_without_deletion(self) -> None:
        """过期回执查不到，查询不会删除文件。

        查询只读：按读到的旧快照删除会误删另一个进程刚签发的新回执。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs", ttl=10, now=0.0)
            ```
        """
        issue(self.target, "docs", ttl=10, now=100.0)
        self.assertIsNone(lookup(self.target, now=200.0))
        self.assertEqual(len(list(receipts_dir().glob("*.json"))), 1)
        issue(self.target, "docs", now=300.0)
        self.assertIsNotNone(lookup(self.target, now=310.0))

    def test_planted_symlink_target_is_not_overwritten(self) -> None:
        """回执路径被预先放成符号链接时，链接指向的文件不被改写。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        victim = Path(self._temp.name) / "victim.txt"
        victim.write_text("原始内容", encoding="utf-8")
        issue(self.target, "docs", now=100.0)
        receipt_path = next(receipts_dir().glob("*.json"))
        receipt_path.unlink()
        receipt_path.symlink_to(victim)
        issue(self.target, "docs", now=200.0)
        self.assertEqual(victim.read_text(encoding="utf-8"), "原始内容")
        self.assertFalse(receipt_path.is_symlink())
        self.assertIsNotNone(lookup(self.target, now=210.0))

    def test_concurrently_created_directory_is_checked_not_chmoded(self) -> None:
        """目录在本次调用之前被别的进程建好时，权限不被改动，且必须本来就可信。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        real_mkdir = os.mkdir

        def racing_mkdir(
            path: str | bytes, mode: int = 0o777, *args: object, **kwargs: object
        ) -> None:
            """模拟另一个进程抢先建好回执目录。

            Args:
                path: 被创建的目标路径。
                mode: 创建模式。
                *args: 其余位置参数，例如 ``dir_fd``。
                **kwargs: 其余关键字参数。

            Returns:
                None: 回执目录由「别的进程」建好后抛出 ``FileExistsError``；
                    其他路径照常创建。

            Raises:
                FileExistsError: 目标是回执目录时抛出。

            Examples:
                ```python
                racing_mkdir("/tmp/state")
                ```
            """
            if Path(path) == receipts_dir():
                real_mkdir(path, mode, *args, **kwargs)
                os.chmod(path, 0o777)
                raise FileExistsError(path)
            return real_mkdir(path, mode, *args, **kwargs)

        with mock.patch("layer_guard.receipts.os.mkdir", racing_mkdir):
            with self.assertRaises(ReceiptError):
                issue(self.target, "docs", now=100.0)
        self.assertEqual(stat.S_IMODE(receipts_dir().stat().st_mode), 0o777)
        self.assertEqual(list(receipts_dir().glob("*")), [])

    def test_corrupted_receipt_is_ignored(self) -> None:
        """内容损坏的回执视为不存在。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        issue(self.target, "docs", now=100.0)
        path = next(receipts_dir().glob("*.json"))
        path.write_text("not json", encoding="utf-8")
        self.assertIsNone(lookup(self.target, now=110.0))

    def test_receipt_is_private_to_owner(self) -> None:
        """回执目录与文件只对属主可读写。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        issue(self.target, "docs", now=100.0)
        path = next(receipts_dir().glob("*.json"))
        self.assertEqual(stat.S_IMODE(receipts_dir().stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_existing_open_directory_is_refused(self) -> None:
        """已存在的过宽目录直接拒绝，不靠改权限继续信任里面的旧内容。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        receipts_dir().mkdir(parents=True)
        os.chmod(receipts_dir(), 0o777)
        with self.assertRaises(ReceiptError):
            issue(self.target, "docs", now=100.0)
        self.assertEqual(stat.S_IMODE(receipts_dir().stat().st_mode), 0o777)
        self.assertEqual(list(receipts_dir().glob("*")), [])

    def test_readable_directory_is_accepted_unchanged(self) -> None:
        """别人只能读、不能写的已有目录可用，且权限不被改动。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        receipts_dir().mkdir(parents=True)
        os.chmod(receipts_dir(), 0o755)
        issue(self.target, "docs", now=100.0)
        self.assertEqual(stat.S_IMODE(receipts_dir().stat().st_mode), 0o755)
        path = next(receipts_dir().glob("*.json"))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_preplanted_receipt_does_not_survive(self) -> None:
        """宽权限目录里预先放好的伪造回执，在目录被拒绝后不再生效。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        receipts_dir().mkdir(parents=True)
        os.chmod(receipts_dir(), 0o777)
        forged = receipts_dir() / "forged.json"
        payload = {
            "path": str(self.target),
            "category": "docs",
            "created_at": 0,
            "expires_at": 1e18,
        }
        forged.write_text(json.dumps(payload), encoding="utf-8")
        with self.assertRaises(ReceiptError):
            lookup(self.target, now=100.0)
        with self.assertRaises(ReceiptError):
            issue(self.target, "docs", now=100.0)

    def test_parent_directory_must_be_trusted(self) -> None:
        """上级目录对别人可写时同样拒绝。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        receipts_dir().mkdir(parents=True)
        os.chmod(receipts_dir().parent, 0o777)
        with self.assertRaises(ReceiptError):
            issue(self.target, "docs", now=100.0)

    def test_failed_write_keeps_previous_receipt(self) -> None:
        """写入失败时抛错、不留临时文件，也不破坏已有回执。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        issue(self.target, "docs", now=100.0)
        original = next(receipts_dir().glob("*.json")).read_bytes()
        with mock.patch("layer_guard.receipts.os.replace", side_effect=OSError("替换失败")):
            with self.assertRaises(OSError):
                issue(self.target, "docs", now=200.0)
        self.assertEqual(list(receipts_dir().glob("*.tmp")), [])
        self.assertEqual(next(receipts_dir().glob("*.json")).read_bytes(), original)
        self.assertIsNotNone(lookup(self.target, now=210.0))

    def test_world_writable_directory_is_refused(self) -> None:
        """对其他用户可写的回执目录拒绝签发和查询。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        receipts_dir().mkdir(parents=True)
        os.chmod(receipts_dir(), 0o777)
        with self.assertRaises(ReceiptError):
            issue(self.target, "docs", now=100.0)
        with self.assertRaises(ReceiptError):
            lookup(self.target, now=110.0)
        self.assertEqual(list(receipts_dir().glob("*")), [])

    def test_group_writable_directory_is_refused(self) -> None:
        """对同组用户可写的回执目录同样拒绝。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        receipts_dir().mkdir(parents=True)
        os.chmod(receipts_dir(), 0o770)
        with self.assertRaises(ReceiptError):
            issue(self.target, "docs", now=100.0)

    def test_world_writable_receipt_file_is_refused(self) -> None:
        """回执文件本身对别人可写时拒绝，不能只靠目录权限保证。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        issue(self.target, "docs", now=100.0)
        receipt = next(receipts_dir().glob("*.json"))
        os.chmod(receipt, 0o666)
        with self.assertRaises(ReceiptError):
            lookup(self.target, now=110.0)

    def test_symlinked_receipt_is_not_followed(self) -> None:
        """回执路径是指向别处的符号链接时按不存在处理。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        issue(self.target, "docs", now=100.0)
        receipt = next(receipts_dir().glob("*.json"))
        content = receipt.read_text(encoding="utf-8")
        receipt.unlink()
        outside = Path(self._temp.name) / "outside.json"
        outside.write_text(content, encoding="utf-8")
        os.chmod(outside, 0o600)
        receipt.symlink_to(outside)
        self.assertIsNone(lookup(self.target, now=110.0))

    def test_trust_chain_reaches_filesystem_root(self) -> None:
        """信任链一直检查到根目录，不只停在 $HOME。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            _trust_chain(Path.home())
            ```
        """
        chain = _trust_chain(receipts_dir())
        self.assertEqual(chain[-1], Path("/"))
        self.assertIn(self.home.resolve(), chain)

    def test_sticky_writable_ancestor_is_accepted(self) -> None:
        """带 sticky 位的可写上级目录（如 /tmp）仍然可用。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        shared = Path(self._temp.name) / "share"
        shared.mkdir()
        os.chmod(shared, 0o1777)
        home = shared / "home"
        home.mkdir()
        os.chmod(home, 0o700)
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            issue(self.target, "docs", now=100.0)
            self.assertIsNotNone(lookup(self.target, now=110.0))

    def test_fifo_receipt_does_not_block(self) -> None:
        """回执路径被换成 FIFO 时不会阻塞，按不存在处理。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        issue(self.target, "docs", now=100.0)
        receipt = next(receipts_dir().glob("*.json"))
        receipt.unlink()
        os.mkfifo(receipt)
        self.assertIsNone(lookup(self.target, now=110.0))

    def test_swapped_symlink_is_not_trusted(self) -> None:
        """校验之后路径被换成符号链接时，打开的是谁就校验谁。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            _open_directory(Path.home())
            ```
        """
        trusted = Path(self._temp.name) / "trusted"
        trusted.mkdir()
        os.chmod(trusted, 0o700)
        other = Path(self._temp.name) / "other"
        other.mkdir()
        os.chmod(other, 0o777)
        link = Path(self._temp.name) / "link"
        link.symlink_to(trusted)
        real_open = os.open

        def swapping_open(path: object, flags: int, *args: object, **kwargs: object) -> int:
            """在真正打开之前把链接换到目标上。

            Args:
                path: 要打开的路径。
                flags: ``os.open`` 的 flags。
                *args: 其余位置参数（如 mode、dir_fd）。
                **kwargs: 其余关键字参数。

            Returns:
                int: 真实 ``os.open`` 返回的描述符。

            Raises:
                OSError: 底层打开失败时抛出。

            Examples:
                ```python
                swapping_open(tmp_path, os.O_RDONLY)
                ```
            """
            if Path(path) == link:
                link.unlink()
                link.symlink_to(other)
            return real_open(path, flags, *args, **kwargs)

        with mock.patch("layer_guard.receipts.os.open", swapping_open):
            with self.assertRaises((ReceiptError, OSError)):
                _open_directory(link)

    def test_fdopen_failure_closes_descriptor(self) -> None:
        """fdopen 构造失败时关闭描述符，不留临时文件。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        receipts_dir().mkdir(parents=True)
        os.chmod(receipts_dir(), 0o700)
        descriptor = os.open(receipts_dir(), os.O_RDONLY | os.O_DIRECTORY)
        opened: list[int] = []

        def failing_fdopen(file: int, mode: str) -> None:
            """记录被包装的描述符后失败。

            Args:
                file: ``os.open`` 返回的描述符。
                mode: 打开模式。

            Returns:
                None: 从不返回，总是抛出异常。

            Raises:
                OSError: 总是抛出，模拟 ``fdopen`` 构造失败。

            Examples:
                ```python
                failing_fdopen(3, "wb")
                ```
            """
            opened.append(file)
            raise OSError("构造失败")

        try:
            with mock.patch("layer_guard.receipts.os.fdopen", failing_fdopen):
                with self.assertRaises(OSError):
                    _create_private_temp(descriptor, b"{}")
        finally:
            os.close(descriptor)
        self.assertEqual(list(receipts_dir().glob("*")), [])
        self.assertTrue(opened)
        for file in opened:
            with self.assertRaises(OSError):
                os.fstat(file)

    def test_restrictive_umask_still_creates_usable_directory(self) -> None:
        """umask 过严时首次创建仍然可用，目录为 0700。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        previous = os.umask(0o777)
        try:
            issue(self.target, "docs", now=100.0)
        finally:
            os.umask(previous)
        self.assertEqual(stat.S_IMODE(receipts_dir().stat().st_mode), 0o700)
        self.assertIsNotNone(lookup(self.target, now=110.0))

    def test_unknown_descriptor_path_is_refused(self) -> None:
        """拿不到描述符真实路径时拒绝，不跳过上级校验。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        receipts_dir().mkdir(parents=True)
        os.chmod(receipts_dir(), 0o700)
        with mock.patch("layer_guard.receipts._descriptor_path", return_value=None):
            with self.assertRaises(ReceiptError):
                issue(self.target, "docs", now=100.0)

    def test_created_directory_swap_does_not_chmod_victim(self) -> None:
        """创建后路径被换成符号链接时，不会顺着链接改掉别的文件权限。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        victim = Path(self._temp.name) / "victim.txt"
        victim.write_text("内容", encoding="utf-8")
        os.chmod(victim, 0o644)
        real_mkdir = os.mkdir

        def swapping_mkdir(
            path: str | bytes, mode: int = 0o777, *args: object, **kwargs: object
        ) -> None:
            """创建目录后立刻换成指向受害者文件的符号链接。

            Args:
                path: 被创建的目标路径。
                mode: 创建模式。
                *args: 其余位置参数。
                **kwargs: 其余关键字参数。

            Returns:
                None: 无返回值。

            Raises:
                OSError: 底层创建失败时抛出。

            Examples:
                ```python
                swapping_mkdir("/tmp/state")
                ```
            """
            real_mkdir(path, mode, *args, **kwargs)
            if Path(path) == receipts_dir():
                os.rmdir(path)
                os.symlink(victim, path)

        with mock.patch("layer_guard.receipts.os.mkdir", swapping_mkdir):
            with self.assertRaises((ReceiptError, OSError)):
                issue(self.target, "docs", now=100.0)
        self.assertEqual(stat.S_IMODE(victim.stat().st_mode), 0o644)

    def test_fchmod_failure_cleans_temp_file(self) -> None:
        """临时文件补权限失败时关闭描述符并删除文件。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            _create_private_temp(os.open(Path.home(), os.O_RDONLY), b"{}")
            ```
        """
        receipts_dir().mkdir(parents=True)
        os.chmod(receipts_dir(), 0o700)
        descriptor = os.open(receipts_dir(), os.O_RDONLY | os.O_DIRECTORY)
        opened: list[int] = []
        real_fchmod = os.fchmod

        def failing_fchmod(file: int, mode: int) -> None:
            """记录描述符后失败。

            Args:
                file: 要改权限的描述符。
                mode: 目标权限。

            Returns:
                None: 从不返回，总是抛出异常。

            Raises:
                OSError: 总是抛出。

            Examples:
                ```python
                failing_fchmod(3, 0o600)
                ```
            """
            opened.append(file)
            raise OSError("改权限失败")

        try:
            with mock.patch("layer_guard.receipts.os.fchmod", failing_fchmod):
                with self.assertRaises(OSError):
                    _create_private_temp(descriptor, b"{}")
        finally:
            os.close(descriptor)
        self.assertEqual(list(receipts_dir().glob("*")), [])
        self.assertTrue(opened)
        for file in opened:
            with self.assertRaises(OSError):
                os.fstat(file)
        self.assertIs(real_fchmod, os.fchmod)

    def test_arbitrary_umask_still_creates_usable_directories(self) -> None:
        """任意 umask（含 0333）下首次创建仍然可用。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        for mask in (0o333, 0o777, 0o077):
            with self.subTest(mask=oct(mask)):
                sub = Path(self._temp.name) / f"home-{mask:o}"
                sub.mkdir()
                with mock.patch.dict(os.environ, {"HOME": str(sub)}):
                    previous = os.umask(mask)
                    try:
                        issue(self.target, "docs", now=100.0)
                    finally:
                        os.umask(previous)
                    self.assertEqual(stat.S_IMODE(receipts_dir().stat().st_mode), 0o700)
                    self.assertIsNotNone(lookup(self.target, now=110.0))

    def test_racing_intermediate_directory_is_validated(self) -> None:
        """别人抢先建出的中间目录同样要过校验，不能直接跳过。

        Returns:
            None: 断言失败时由 unittest 抛出异常。

        Examples:
            ```python
            issue(Path("/tmp/a.md"), "docs")
            ```
        """
        home = Path(self._temp.name) / "raced-home"
        home.mkdir()
        real_mkdir = os.mkdir

        def racing_mkdir(
            path: str | bytes, mode: int = 0o777, *args: object, **kwargs: object
        ) -> None:
            """模拟别人抢先建好中间目录，并不带地给出宽权限。

            Args:
                path: 被创建的目标路径。
                mode: 创建模式。
                *args: 其余位置参数。
                **kwargs: 其余关键字参数。

            Returns:
                None: 无返回值。

            Raises:
                FileExistsError: 目标是中间目录时抛出。

            Examples:
                ```python
                racing_mkdir("/tmp/state")
                ```
            """
            if Path(path) == receipts_dir().parent:
                real_mkdir(path, 0o700, *args, **kwargs)
                os.chmod(path, 0o777)
                raise FileExistsError(path)
            return real_mkdir(path, mode, *args, **kwargs)

        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            with mock.patch("layer_guard.receipts.os.mkdir", racing_mkdir):
                with self.assertRaises(ReceiptError):
                    issue(self.target, "docs", now=100.0)
