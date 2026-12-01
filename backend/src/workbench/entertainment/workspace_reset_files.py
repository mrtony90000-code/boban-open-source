"""No-follow reset files, bound to original inodes and persistent random xattrs."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import secrets
import stat
import sys
from contextlib import contextmanager
from pathlib import Path

from .workspace_reset import WorkspaceResetError


def _xattr_raw(fd, name, value=None):
    """Use fd-based native calls on macOS, whose Python lacks os.*xattr."""
    if hasattr(os, "setxattr"):
        if value is not None:
            os.setxattr(fd, name, value)
            return value
        return os.getxattr(fd, name)
    libc = ctypes.CDLL(None, use_errno=True)
    encoded = name.encode()
    if value is not None:
        function = libc.fsetxattr
        function.restype = ctypes.c_int
        function.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        result = function(fd, encoded, value, len(value), 0, 0)
    else:
        function = libc.fgetxattr
        function.restype = ctypes.c_ssize_t
        function.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_uint32,
            ctypes.c_int,
        ]
        buffer = ctypes.create_string_buffer(256)
        result = function(fd, encoded, buffer, len(buffer), 0, 0)
        if result >= 0:
            return buffer.raw[:result]
    if result < 0:
        raise OSError(ctypes.get_errno(), "reset identity xattr unavailable")
    return value


def _xattr(fd, name, value=None):
    try:
        return _xattr_raw(fd, name, value)
    except (OSError, AttributeError) as error:
        code = "reset_identity_unavailable" if value is not None else "reset_file_identity_changed"
        raise WorkspaceResetError(code) from error


def _rename_noreplace(source_fd, source, target_fd, target):
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        function, flag = libc.renameatx_np, 0x00000004  # RENAME_EXCL from stdio.h.
    else:
        function, flag = libc.renameat2, 1  # Linux RENAME_NOREPLACE.
    function.restype = ctypes.c_int
    function.argtypes = [
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_char_p,
        ctypes.c_uint,
    ]
    if function(source_fd, os.fsencode(source), target_fd, os.fsencode(target), flag):
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise WorkspaceResetError("reset_file_stage_collision")
        raise OSError(code, "exclusive reset rename unavailable")


def _base(info):
    return {
        "dev": info.st_dev,
        "ino": info.st_ino,
        "type": stat.S_IFMT(info.st_mode),
        "birth_ns": int(getattr(info, "st_birthtime", 0) * 1_000_000_000),
    }


def _meta(info):
    return {
        **_base(info),
        "size": info.st_size,
        "mtime_ns": info.st_mtime_ns,
        "ctime_ns": info.st_ctime_ns,
    }


class OwnedFiles:
    def __init__(self, root):
        self.root = Path(root)
        self.fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        self.identity = _base(os.fstat(self.fd))

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    @contextmanager
    def parent(self, relative, *, create=False, expected=None):
        parts = Path(relative).parts
        if (
            Path(relative).is_absolute()
            or not parts
            or any(part in {".", "..", ""} for part in parts)
        ):
            raise WorkspaceResetError("reset_file_path_invalid")
        fd = os.dup(self.fd)
        chain = {"": _base(os.fstat(fd))}
        try:
            prefix = []
            for part in parts[:-1]:
                prefix.append(part)
                if create:
                    try:
                        os.mkdir(part, mode=0o700, dir_fd=fd)
                        os.fsync(fd)
                    except FileExistsError:
                        pass
                next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = next_fd
                chain["/".join(prefix)] = _base(os.fstat(fd))
            if expected is not None and chain != expected:
                raise WorkspaceResetError("reset_parent_identity_changed")
            yield fd, parts[-1], chain
        finally:
            os.close(fd)

    @staticmethod
    def _stat(fd, name):
        try:
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return None
        if not stat.S_ISREG(info.st_mode) and not stat.S_ISDIR(info.st_mode):
            raise WorkspaceResetError("reset_file_type_forbidden")
        if stat.S_ISREG(info.st_mode) and info.st_nlink != 1:
            raise WorkspaceResetError("reset_file_alias_forbidden")
        return info

    @contextmanager
    def _open(self, parent, name):
        before = self._stat(parent, name)
        if before is None:
            raise FileNotFoundError(name)
        flags = os.O_RDONLY | os.O_NOFOLLOW
        if stat.S_ISDIR(before.st_mode):
            flags |= os.O_DIRECTORY
        fd = os.open(name, flags, dir_fd=parent)
        try:
            if _base(os.fstat(fd)) != _base(before):
                raise WorkspaceResetError("reset_file_identity_changed")
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _hash(fd):
        os.lseek(fd, 0, os.SEEK_SET)
        digest = hashlib.sha256()
        while data := os.read(fd, 1024 * 1024):
            digest.update(data)
        return digest.hexdigest()

    def capture(self, source, staged, reset_id):
        marker = (
            "com.boban.reset." if sys.platform == "darwin" else "user.boban_reset_"
        ) + reset_id
        nodes = {}

        def visit(fd, relative):
            if len(nodes) >= 100_000 or len(Path(relative).parts) > 64:
                raise WorkspaceResetError("reset_file_manifest_limit")
            nonce = secrets.token_hex(32)
            _xattr(fd, marker, nonce.encode())
            os.fsync(fd)
            info = os.fstat(fd)
            node = {**_meta(info), "nonce": nonce}
            nodes[relative] = node
            if stat.S_ISDIR(info.st_mode):
                names = sorted(os.listdir(fd))
                for name in names:
                    with self._open(fd, name) as child:
                        visit(child, relative + "/" + name if relative else name)
                if _meta(os.fstat(fd)) != _meta(info) or sorted(os.listdir(fd)) != names:
                    raise WorkspaceResetError("reset_file_changed_during_capture")
            else:
                node["sha256"] = self._hash(fd)
                if _meta(os.fstat(fd)) != _meta(info):
                    raise WorkspaceResetError("reset_file_changed_during_capture")

        with self.parent(source) as (parent, name, source_parents):
            with self._open(parent, name) as fd:
                visit(fd, "")
        with self.parent(staged, create=True) as (_, _, staged_parents):
            pass
        return {
            "version": 2,
            "marker": marker,
            "nodes": nodes,
            "source_parents": source_parents,
            "staged_parents": staged_parents,
        }

    def _check_node(self, fd, expected, marker, *, renamed=False, deleting=False):
        current = os.fstat(fd)
        if _base(current) != {key: expected[key] for key in _base(current)}:
            raise WorkspaceResetError("reset_file_identity_changed")
        if _xattr(fd, marker).decode() != expected["nonce"]:
            raise WorkspaceResetError("reset_file_identity_changed")
        if not (stat.S_ISDIR(current.st_mode) and deleting):
            for key in ("size", "mtime_ns"):
                if getattr(current, "st_" + key) != expected[key]:
                    raise WorkspaceResetError("reset_file_content_changed")
        if not renamed and not deleting and current.st_ctime_ns != expected["ctime_ns"]:
            raise WorkspaceResetError("reset_file_content_changed")
        if stat.S_ISREG(current.st_mode) and self._hash(fd) != expected["sha256"]:
            raise WorkspaceResetError("reset_file_content_changed")

    def validate(self, relative, identity, *, staged=False, deleting=False, absent=False):
        if identity.get("version") != 2:
            raise WorkspaceResetError("reset_file_identity_missing")
        parents = identity["staged_parents" if staged else "source_parents"]
        with self.parent(relative, expected=parents) as (parent, name, _):
            if self._stat(parent, name) is None:
                if absent:
                    return False
                raise WorkspaceResetError("reset_file_missing")
            seen = set()

            def visit(fd, path):
                expected = identity["nodes"].get(path)
                if expected is None:
                    raise WorkspaceResetError("reset_file_unexpected")
                self._check_node(
                    fd, expected, identity["marker"], renamed=staged and not path, deleting=deleting
                )
                seen.add(path)
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    for child_name in sorted(os.listdir(fd)):
                        with self._open(fd, child_name) as child:
                            visit(child, path + "/" + child_name if path else child_name)

            with self._open(parent, name) as fd:
                visit(fd, "")
            if not deleting and seen != set(identity["nodes"]):
                raise WorkspaceResetError("reset_file_missing")
            return True

    def move(self, source, staged, identity):
        with self.parent(source, expected=identity["source_parents"]) as (src, name, _):
            with self.parent(staged, expected=identity["staged_parents"]) as (dst, target, _):
                source_exists = self._stat(src, name) is not None
                target_exists = self._stat(dst, target) is not None
                if source_exists and target_exists:
                    raise WorkspaceResetError("reset_file_stage_collision")
                if source_exists:
                    self.validate(source, identity)
                    _rename_noreplace(src, name, dst, target)
                    os.fsync(src)
                    os.fsync(dst)
                elif not target_exists:
                    raise WorkspaceResetError("reset_file_missing")
                self.validate(staged, identity, staged=True)

    def purge(self, staged, identity, *, deleting=False):
        if not self.validate(staged, identity, staged=True, deleting=deleting, absent=deleting):
            return
        marker = identity["marker"]

        def remove(parent, name, relative):
            with self._open(parent, name) as fd:
                expected = identity["nodes"].get(relative)
                if expected is None:
                    raise WorkspaceResetError("reset_file_unexpected")
                self._check_node(fd, expected, marker, renamed=not relative, deleting=True)
                if stat.S_ISDIR(os.fstat(fd).st_mode):
                    for child in sorted(os.listdir(fd)):
                        remove(fd, child, relative + "/" + child if relative else child)
                    if self._stat(parent, name) is None or _base(
                        os.stat(name, dir_fd=parent, follow_symlinks=False)
                    ) != _base(os.fstat(fd)):
                        raise WorkspaceResetError("reset_file_identity_changed")
                    os.rmdir(name, dir_fd=parent)
                else:
                    if _base(os.stat(name, dir_fd=parent, follow_symlinks=False)) != _base(
                        os.fstat(fd)
                    ):
                        raise WorkspaceResetError("reset_file_identity_changed")
                    os.unlink(name, dir_fd=parent)
                os.fsync(parent)

        with self.parent(staged, expected=identity["staged_parents"]) as (parent, name, _):
            remove(parent, name, "")
