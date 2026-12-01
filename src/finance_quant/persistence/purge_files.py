"""Bounded file operations for explicitly owned backtest artifacts on Linux."""

from __future__ import annotations

import ctypes
import errno
import os
import platform
import stat
import sys
from contextlib import contextmanager
from pathlib import Path

from finance_quant.checksums import stream_sha256


class PurgeRejected(ValueError):
    """A diagnosed ownership, capability or on-disk conflict."""


# Explicit platform contract avoids using POSIX-only constants at import time.
LINUX_FLAGS = ("O_CLOEXEC", "O_NOFOLLOW", "O_DIRECTORY", "O_NONBLOCK", "O_PATH")


def supported() -> bool:
    return (
        sys.platform == "linux"
        and platform.machine() in {"x86_64", "aarch64"}
        and all(hasattr(os, flag) for flag in LINUX_FLAGS)
    )


class _OpenHow(ctypes.Structure):
    _fields_ = [("flags", ctypes.c_uint64), ("mode", ctypes.c_uint64), ("resolve", ctypes.c_uint64)]


def _open_beneath(parent: int, name: str, flags: int) -> int:
    # Linux openat2, native x86_64/aarch64 syscall ABI. Reject all mount crossings
    # (including bind mounts), symlinks and escapes in a single kernel lookup.
    syscall = ctypes.CDLL(None, use_errno=True).syscall
    syscall.restype = ctypes.c_long
    resolve_no_xdev = 0x01
    resolve_no_symlinks = 0x04
    resolve_beneath = 0x08
    how = _OpenHow(
        flags | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0),
        0,
        resolve_no_xdev | resolve_no_symlinks | resolve_beneath,
    )
    result = syscall(437, parent, os.fsencode(name), ctypes.byref(how), ctypes.sizeof(how))
    if result >= 0:
        return int(result)
    error = ctypes.get_errno()
    if error == errno.ENOENT:
        raise FileNotFoundError(error, os.strerror(error))
    if error in (errno.ENOSYS, errno.EINVAL, errno.EPERM):
        raise PurgeRejected("存储环境无法提供根内文件句柄保护。")
    if error in (errno.EXDEV, errno.ELOOP, errno.ENOTDIR):
        raise PurgeRejected("回测工件路径包含链接、挂载或非目录项。")
    raise PurgeRejected("无法安全打开回测工件。")


def _identity(info: os.stat_result) -> tuple[int, ...]:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise PurgeRejected("回测工件必须是仅有一个硬链接的普通文件。")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


class PurgeDirectory:
    """Keep the original root and run directory pinned through inspection and unlink."""

    def __init__(self, storage_root: Path, relative: str):
        self.storage_root = storage_root
        self.relative = relative

    @contextmanager
    def open(self):
        if not supported():
            raise PurgeRejected("当前平台不支持安全的彻底删除。")
        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        try:
            root = os.open(self.storage_root, flags)
        except OSError:
            raise PurgeRejected("无法安全打开存储根目录。") from None
        try:
            # Check the syscall even when the run directory or all files are absent.
            os.close(_open_beneath(root, ".", flags))
            try:
                directory = _open_beneath(root, self.relative, flags)
            except FileNotFoundError:
                yield None
            else:
                try:
                    yield _RunDirectory(root, directory, self.relative)
                finally:
                    os.close(directory)
        finally:
            os.close(root)


class _RunDirectory:
    def __init__(self, root: int, directory: int, relative: str):
        self.root = root
        self.directory = directory
        self.relative = relative

    def entries(self) -> set[str]:
        return set(os.listdir(self.directory))

    def verify(self, name: str, sha256: str, size: int | None = None) -> tuple[int, ...]:
        # NONBLOCK prevents an unexpected FIFO from blocking before fstat rejects it.
        with os.fdopen(_open_beneath(self.directory, name, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
            before = _identity(os.fstat(stream.fileno()))
            if (size is not None and before[2] != size) or stream_sha256(stream) != sha256:
                raise PurgeRejected("回测工件大小或摘要与登记不一致。")
            if _identity(os.fstat(stream.fileno())) != before:
                raise PurgeRejected("校验期间回测工件已发生变化。")
            return before

    def unlink(self, name: str, expected: tuple[int, ...]) -> None:
        try:
            current_dir = _open_beneath(self.root, self.relative, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                pinned = os.fstat(self.directory)
                current = os.fstat(current_dir)
                if (pinned.st_dev, pinned.st_ino) != (current.st_dev, current.st_ino):
                    raise PurgeRejected("回测目录身份已发生变化。")
                current_file = _open_beneath(current_dir, name, getattr(os, "O_PATH", 0))
                try:
                    if (
                        _identity(os.fstat(current_file)) != expected
                        or _identity(os.stat(name, dir_fd=current_dir, follow_symlinks=False)) != expected
                    ):
                        raise PurgeRejected("删除前回测工件身份已发生变化。")
                    os.unlink(name, dir_fd=current_dir)
                    self.sync()
                finally:
                    os.close(current_file)
            finally:
                os.close(current_dir)
        except OSError:
            raise PurgeRejected("无法删除或同步已登记的回测工件。") from None

    def sync(self) -> None:
        os.fsync(self.directory)
