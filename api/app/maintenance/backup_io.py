"""Bounded regular-file volume copy. Standalone: only the Python standard library.

No archive extraction, links, special files, device names or arbitrary commands.
The operator coordinator supplies new, private destinations only.
"""

import hashlib
import json
import os
import stat
import sys
from pathlib import Path, PurePosixPath

MANIFEST_LIMIT = 16777216


def key(value):
    path = PurePosixPath(value)
    if not value or path.is_absolute() or any(part in {"", ".", ".."} for part in value.split("/")) or "\\" in value:
        raise ValueError("unsafe file key")
    return path


def digest(path):
    result = hashlib.sha256()
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("regular file required")
        for chunk in iter(lambda: stream.read(1048576), b""):
            result.update(chunk)
    return result.hexdigest(), info.st_size


def _info(info):
    if not 0 <= info.st_uid <= 2147483647 or not 0 <= info.st_gid <= 2147483647:
        raise ValueError("invalid owner")
    return {"uid": info.st_uid, "gid": info.st_gid, "mode": stat.S_IMODE(info.st_mode) & 0o777}


def _copy_file(source, destination, maximum):
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    result, total = hashlib.sha256(), 0
    with os.fdopen(descriptor, "rb") as incoming, open(destination, "xb") as outgoing:
        os.fchmod(outgoing.fileno(), 0o600)
        info = os.fstat(incoming.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("regular file required")
        for chunk in iter(lambda: incoming.read(1048576), b""):
            total += len(chunk)
            if total > maximum:
                raise ValueError("copy byte limit")
            result.update(chunk)
            outgoing.write(chunk)
        after = os.fstat(incoming.fileno())
        if (info.st_ino, info.st_size, info.st_mtime_ns) != (
            after.st_ino,
            after.st_size,
            after.st_mtime_ns,
        ) or total != info.st_size:
            raise ValueError("source changed while copying")
        outgoing.flush()
        os.fsync(outgoing.fileno())
    return {**_info(info), "sha256": result.hexdigest(), "size": total}


def snapshot(source, destination, *, max_files, max_bytes, owner=None):
    source, destination = Path(source), Path(destination)
    if source.is_symlink() or not source.is_dir():
        raise ValueError("source directory required")
    destination.mkdir(mode=0o700)  # Deliberately rejects an existing target.
    entries, used = [], 0
    root = _info(source.stat())
    for current, dirs, files in os.walk(source, followlinks=False):
        dirs.sort()
        files.sort()
        for name in dirs + files:
            path = Path(current) / name
            relative = path.relative_to(source).as_posix()
            key(relative)
            info = path.lstat()
            if len(entries) >= max_files or not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise ValueError("copy entry limit or unsupported file")
            target = destination / relative
            if stat.S_ISDIR(info.st_mode):
                target.mkdir(mode=0o700)
                entry = {"key": relative, "kind": "directory", **_info(info)}
            else:
                entry = {"key": relative, "kind": "file", **_copy_file(path, target, max_bytes - used)}
                used += entry["size"]
            if owner is not None:
                os.chown(target, *owner)
            entries.append(entry)
    manifest = {"version": 1, "root": root, "entries": entries, "bytes": used}
    raw = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    if len(raw) > MANIFEST_LIMIT:
        raise ValueError("copy manifest limit")
    if owner is not None:
        os.chown(destination, *owner)
    for current, _, _ in os.walk(destination, topdown=False):
        descriptor = os.open(current, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    return manifest


def validate(source, manifest, *, max_files, max_bytes):
    source = Path(source)
    if source.is_symlink() or not source.is_dir() or manifest.get("version") != 1:
        raise ValueError("invalid source")
    entries = manifest["entries"]
    if not isinstance(entries, list) or len(entries) > max_files or len(json.dumps(manifest)) > MANIFEST_LIMIT:
        raise ValueError("manifest entry limit")
    seen, total, directories = set(), 0, {""}
    for entry in entries:
        relative = str(key(entry["key"]))
        # Parents precede children; no link traversal or implicit directories.
        parent = PurePosixPath(relative).parent.as_posix()
        if relative in seen or ("" if parent == "." else parent) not in directories:
            raise ValueError("duplicate key or missing parent")
        seen.add(relative)
        path = source / relative
        info = path.lstat()
        if not isinstance(entry["mode"], int) or not 0 <= entry["mode"] <= 0o777:
            raise ValueError("invalid mode")
        if any(not isinstance(entry[name], int) or not 0 <= entry[name] <= 2147483647 for name in ["uid", "gid"]):
            raise ValueError("invalid owner")
        if entry["kind"] == "directory" and stat.S_ISDIR(info.st_mode):
            directories.add(relative)
        elif entry["kind"] == "file" and stat.S_ISREG(info.st_mode):
            total += info.st_size
            if total > max_bytes or info.st_size != entry["size"] or digest(path)[0] != entry["sha256"]:
                raise ValueError("copy integrity or byte limit")
        else:
            raise ValueError("unsupported file")
    actual = {path.relative_to(source).as_posix() for path in source.rglob("*")}
    if actual != seen or total != manifest["bytes"]:
        raise ValueError("unlisted files or byte mismatch")
    return total


def restore(source, destination, manifest, *, max_files, max_bytes):
    source, destination = Path(source), Path(destination)
    validate(source, manifest, max_files=max_files, max_bytes=max_bytes)
    if destination.is_symlink() or not destination.is_dir() or any(destination.iterdir()):
        raise ValueError("new empty target required")
    for entry in manifest["entries"]:
        target = destination / entry["key"]
        if entry["kind"] == "directory":
            target.mkdir(mode=0o700)
        else:
            _copy_file(source / entry["key"], target, entry["size"])
        os.chown(target, entry["uid"], entry["gid"])
        os.chmod(target, entry["mode"])
    # Apply directory permissions after children have been created.
    for entry in reversed(manifest["entries"]):
        if entry["kind"] == "directory":
            os.chmod(destination / entry["key"], entry["mode"])
    os.chown(destination, manifest["root"]["uid"], manifest["root"]["gid"])
    os.chmod(destination, manifest["root"]["mode"])


def main():
    operation, source, destination, manifest_path, count, size, uid, gid = sys.argv[1:]
    if operation == "snapshot":
        manifest = snapshot(source, destination, max_files=int(count), max_bytes=int(size), owner=(int(uid), int(gid)))
        with open(manifest_path, "x", encoding="utf-8") as output:
            os.fchmod(output.fileno(), 0o600)
            json.dump(manifest, output, separators=(",", ":"), sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.chown(manifest_path, int(uid), int(gid))
        descriptor = os.open(Path(manifest_path).parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    elif operation == "restore":
        with open(manifest_path, "rb") as source_manifest:
            raw = source_manifest.read(MANIFEST_LIMIT + 1)
        if len(raw) > MANIFEST_LIMIT:
            raise ValueError("manifest limit")
        restore(source, destination, json.loads(raw), max_files=int(count), max_bytes=int(size))
    else:
        raise ValueError("invalid operation")


if __name__ == "__main__":
    main()
