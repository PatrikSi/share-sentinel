"""Bounded artifact storage, integrity and framing; no database/Redis state.

The coordinator supplies storage, limits, compact-format adapters and graceful
shutdown type explicitly. This module never imports the worker coordinator.
"""

import gzip
import hashlib
import hmac
import json
import os
import stat
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import ijson


@dataclass(frozen=True)
class ArtifactLimits:
    record_bytes: int
    json_compat_bytes: int
    gzip_max_bytes: int
    gzip_max_ratio: int


@dataclass(frozen=True)
class ArtifactAdapters:
    verified_stream: Callable
    compact_records: Callable
    endpoint_records: Callable
    timestamp: Callable[[], str]


GZIP_DECOMPRESSED_LIMIT_ERROR = "gzip artifact exceeds decompressed size limit"

NDJSON_RECORD_TOO_LARGE_ERROR = "NDJSON record exceeds configured size limit"

INVALID_GZIP_ARTIFACT_ERROR = "invalid gzip artifact"

JSON_COMPAT_LIMIT_ERROR = "JSON artifact exceeds non-streamable compatibility limit"

INVALID_UTF8_ARTIFACT_ERROR = "artifact contains invalid UTF-8"

ARTIFACT_INTEGRITY_METADATA_ERROR = "artifact integrity metadata is missing or invalid; upload the artifact again"

ARTIFACT_INTEGRITY_MISMATCH_ERROR = (
    "artifact integrity check failed; stored bytes no longer match the uploaded size and SHA-256; "
    "upload the artifact again"
)

ARTIFACT_INTEGRITY_READ_CHUNK_BYTES = 1024 * 1024

ARTIFACT_INTEGRITY_PROGRESS_BYTES = 8 * 1024 * 1024

ARTIFACT_FRAMING_ERROR = (
    "artifact must contain exactly one run_meta as its first record and exactly one run_end as its last record"
)


def _artifact_key_to_path(key: str, *, storage_root: str) -> Path:
    pure_path = PurePosixPath(str(key or ""))
    if pure_path.is_absolute():
        raise ValueError("artifact key must be relative")
    parts = tuple(part for part in pure_path.parts if part not in {"", "."})
    if not parts or any(part == ".." for part in parts):
        raise ValueError("artifact key must remain inside artifact storage")
    return Path(storage_root).joinpath(*parts)


def open_artifact_stream(key: str, *, storage_root: str):
    # Resolve each path component relative to an already-open directory and
    # refuse symlinks at every level. This closes the shared-volume TOCTOU
    # window between validating a path and opening the artifact itself.
    path = _artifact_key_to_path(key, storage_root=storage_root)
    nofollow = getattr(os, "O_NOFOLLOW", None)
    if nofollow is None:
        raise OSError("artifact storage requires O_NOFOLLOW support")
    directory_flags = os.O_RDONLY | os.O_CLOEXEC | os.O_DIRECTORY | nofollow
    file_flags = os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK | nofollow
    directory_fd = os.open(Path(storage_root), directory_flags)
    try:
        relative_parts = path.relative_to(Path(storage_root)).parts
        for part in relative_parts[:-1]:
            next_fd = os.open(part, directory_flags, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = next_fd
        file_fd = os.open(relative_parts[-1], file_flags, dir_fd=directory_fd)
        try:
            if not stat.S_ISREG(os.fstat(file_fd).st_mode):
                raise OSError("artifact path is not a regular file")
            return os.fdopen(file_fd, "rb")
        except Exception:
            os.close(file_fd)
            raise
    finally:
        os.close(directory_fd)


class ArtifactIntegrityError(RuntimeError):
    """The persisted upload provenance cannot authenticate the stored bytes."""


def _require_artifact_integrity(artifact_size: Any, artifact_sha256: Any) -> tuple[int, str]:
    if isinstance(artifact_size, bool) or not isinstance(artifact_size, int) or artifact_size < 0:
        raise ArtifactIntegrityError(ARTIFACT_INTEGRITY_METADATA_ERROR)
    if not isinstance(artifact_sha256, str):
        raise ArtifactIntegrityError(ARTIFACT_INTEGRITY_METADATA_ERROR)
    digest = artifact_sha256.strip().lower()
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise ArtifactIntegrityError(ARTIFACT_INTEGRITY_METADATA_ERROR)
    return artifact_size, digest


class _ArtifactIntegrityReader:
    """Hash a raw artifact as callers stream it, then authenticate at EOF."""

    def __init__(
        self,
        reader,
        expected: tuple[int, str],
        *,
        progress_callback: Callable[[], None] | None = None,
    ) -> None:
        self._reader = reader
        self._expected_size, self._expected_sha256 = expected
        self._progress_callback = progress_callback
        self._digest = hashlib.sha256()
        self._size = 0
        self._next_progress_size = ARTIFACT_INTEGRITY_PROGRESS_BYTES
        self._verified = False
        self._requires_full_rehash = False

    def _reset_hash(self) -> None:
        self._digest = hashlib.sha256()
        self._size = 0
        self._next_progress_size = ARTIFACT_INTEGRITY_PROGRESS_BYTES

    def _track(self, chunk):
        if chunk in {b"", ""}:
            return chunk
        if not isinstance(chunk, bytes):
            raise ArtifactIntegrityError(ARTIFACT_INTEGRITY_MISMATCH_ERROR)
        self._size += len(chunk)
        if self._size > self._expected_size:
            raise ArtifactIntegrityError(ARTIFACT_INTEGRITY_MISMATCH_ERROR)
        self._digest.update(chunk)
        if self._progress_callback is not None and self._size >= self._next_progress_size:
            self._progress_callback()
            self._next_progress_size = self._size + ARTIFACT_INTEGRITY_PROGRESS_BYTES
        return chunk

    def read(self, size: int = -1):
        return self._track(self._reader.read(size))

    def read1(self, size: int = -1):
        read = getattr(self._reader, "read1", self._reader.read)
        return self._track(read(size))

    def readline(self, size: int = -1):
        return self._track(self._reader.readline(size))

    def readinto(self, buffer):
        count = self._reader.readinto(buffer)
        if count is not None and count > 0:
            self._track(bytes(memoryview(buffer)[:count]))
        return count

    def readinto1(self, buffer):
        readinto = getattr(self._reader, "readinto1", self._reader.readinto)
        count = readinto(buffer)
        if count is not None and count > 0:
            self._track(bytes(memoryview(buffer)[:count]))
        return count

    def seek(self, offset: int, whence: int = 0):
        position = self._reader.seek(offset, whence)
        # Compact JSON parsing intentionally rewinds the stream for multiple
        # bounded ijson projections. Do not count those passes cumulatively;
        # verify() will perform one fresh bounded hash of the raw descriptor.
        self._requires_full_rehash = True
        self._reset_hash()
        return position

    def __iter__(self):
        return self

    def __next__(self):
        line = self.readline()
        if line == b"":
            raise StopIteration
        return line

    def close(self) -> None:
        # The outer open_verified_artifact_stream context owns the raw stream.
        # Some parser adapters close their input before this reader performs
        # its final bounded drain, so an inner close must not close it early.
        return None

    def verify(self) -> None:
        if self._verified:
            return
        if self._requires_full_rehash:
            self._reader.seek(0)
            self._reset_hash()
        while True:
            chunk = self.read(ARTIFACT_INTEGRITY_READ_CHUNK_BYTES)
            if not chunk:
                break
        if self._size != self._expected_size or not hmac.compare_digest(
            self._digest.hexdigest(), self._expected_sha256
        ):
            raise ArtifactIntegrityError(ARTIFACT_INTEGRITY_MISMATCH_ERROR)
        self._verified = True

    def __getattr__(self, name: str):
        return getattr(self._reader, name)


@contextmanager
def open_verified_artifact_stream(
    key: str,
    expected: tuple[int, str],
    *,
    stream_opener: Callable,
    shutdown_exception: type[BaseException],
    progress_callback: Callable[[], None] | None = None,
):
    """Yield a raw stream and authenticate bytes before returning or surfacing parse failure."""

    with stream_opener(key) as body:
        reader = _ArtifactIntegrityReader(body, expected, progress_callback=progress_callback)
        try:
            yield reader
        except shutdown_exception:
            # Shutdown checkpoints keep the run nonterminal. A resumed worker
            # authenticates the artifact before consuming another record.
            raise
        except Exception as original_error:
            try:
                reader.verify()
            except ArtifactIntegrityError as integrity_error:
                # Stored-byte mutation is the authoritative failure: it also
                # requires deleting rows committed by an earlier checkpoint.
                raise integrity_error from original_error
            except Exception as verification_error:
                # Authentication itself failed (for example, shared storage
                # disappeared). Surface that dependency error so normal retry
                # policy rechecks provenance before any further processing.
                raise verification_error from original_error
            raise
        else:
            reader.verify()


def _is_json_artifact(artifact_key: str, content_type: str) -> bool:
    normalized_key = artifact_key.lower()
    if normalized_key.endswith(".json") or normalized_key.endswith(".json.gz"):
        return True
    if normalized_key.endswith((".ndjson", ".ndjson.gz", ".jsonl", ".jsonl.gz")):
        return False
    return "json" in content_type and "ndjson" not in content_type


def _load_json_records_from_bytes(
    raw_bytes: bytes, run_id: str, *, records_from_document: Callable
) -> list[dict[str, Any]] | None:
    try:
        decoded = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(INVALID_UTF8_ARTIFACT_ERROR) from exc
    try:
        json_doc = json.loads(decoded)
    except (TypeError, ValueError):
        return None
    return records_from_document(json_doc, run_id)


def _load_first_json_item(fp, prefix: str) -> Any:
    fp.seek(0)
    iterator = ijson.items(fp, prefix)
    try:
        return next(iterator)
    except StopIteration:
        return None


def _iter_records_from_streamable_json_file(fp, run_id: str, *, adapters: ArtifactAdapters):
    meta_raw = _load_first_json_item(fp, "meta")
    run_raw = _load_first_json_item(fp, "run")
    collection_raw = _load_first_json_item(fp, "collection")
    collection_context_raw = _load_first_json_item(fp, "collection_context")
    summary_raw = _load_first_json_item(fp, "summary")
    schema_version = _load_first_json_item(fp, "schema_version")
    artifact_features = _load_first_json_item(fp, "artifact_features")
    first_issue = _load_first_json_item(fp, "issue_summary.item")
    first_endpoint = _load_first_json_item(fp, "endpoints.item")
    started_at = (meta_raw or {}).get("started_at") if isinstance(meta_raw, dict) else None
    started_at = (
        started_at or ((run_raw or {}).get("created_at") if isinstance(run_raw, dict) else None) or adapters.timestamp()
    )
    finished_at = (meta_raw or {}).get("finished_at") if isinstance(meta_raw, dict) else None
    finished_at = finished_at or adapters.timestamp()

    recognized = (
        isinstance(meta_raw, dict)
        or isinstance(run_raw, dict)
        or isinstance(collection_raw, dict)
        or isinstance(collection_context_raw, dict)
        or isinstance(summary_raw, dict)
        or isinstance(first_issue, dict)
        or isinstance(first_endpoint, dict)
    )
    if recognized:
        yield {
            "type": "run_meta",
            "schema_version": int(schema_version) if isinstance(schema_version, int) else 1,
            "tool": (meta_raw or {}).get("tool") if isinstance(meta_raw, dict) else "share-sentinel-import",
            "tool_version": (meta_raw or {}).get("tool_version") if isinstance(meta_raw, dict) else "unknown",
            "run_id": (meta_raw or {}).get("run_id") if isinstance(meta_raw, dict) else None,
            "started_at": started_at,
            "operator_label": (meta_raw or {}).get("operator_label") if isinstance(meta_raw, dict) else None,
            "collection": collection_raw if isinstance(collection_raw, dict) else None,
            "auth": (meta_raw or {}).get("auth")
            if isinstance(meta_raw, dict) and isinstance((meta_raw or {}).get("auth"), dict)
            else None,
            "auth_context": (meta_raw or {}).get("auth_context")
            if isinstance(meta_raw, dict) and isinstance((meta_raw or {}).get("auth_context"), dict)
            else None,
            "collection_context": collection_context_raw if isinstance(collection_context_raw, dict) else None,
            "source": (meta_raw or {}).get("source") if isinstance(meta_raw, dict) else None,
            "provider": (meta_raw or {}).get("provider") if isinstance(meta_raw, dict) else None,
            "collection_mode": (meta_raw or {}).get("collection_mode") if isinstance(meta_raw, dict) else None,
            "assessed_identity": (meta_raw or {}).get("assessed_identity") if isinstance(meta_raw, dict) else None,
            "collection_status": (meta_raw or {}).get("collection_status") if isinstance(meta_raw, dict) else None,
            "partial": (meta_raw or {}).get("partial") if isinstance(meta_raw, dict) else None,
            "metadata": (meta_raw or {}).get("metadata") if isinstance(meta_raw, dict) else None,
            "artifact_features": artifact_features
            if isinstance(artifact_features, list)
            else ((meta_raw or {}).get("artifact_features") if isinstance(meta_raw, dict) else None),
        }

    issue_seen = False
    fp.seek(0)
    for issue in ijson.items(fp, "issue_summary.item"):
        if not isinstance(issue, dict):
            continue
        issue_seen = True
        yield {
            "type": "error",
            "run_id": run_id,
            "severity": issue.get("severity", "error"),
            "code": issue.get("code", "UNKNOWN"),
            "message": issue.get("sample_message") or issue.get("message") or "issue summary entry",
            "hint": issue.get("sample_hint") or issue.get("hint"),
        }

    endpoint_seen = False
    fp.seek(0)
    for raw_endpoint in ijson.items(fp, "endpoints.item"):
        if not isinstance(raw_endpoint, dict):
            continue
        endpoint_seen = True
        for record in adapters.endpoint_records(raw_endpoint, run_id):
            yield record

    if recognized:
        yield {
            "type": "run_end",
            "run_id": run_id,
            "finished_at": finished_at,
            "stats": summary_raw if isinstance(summary_raw, dict) else {},
        }

    if not recognized and not endpoint_seen and not issue_seen:
        raise ValueError("unsupported JSON artifact format")


def _read_json_compat_bytes(body, gzip_input: bool, max_bytes: int) -> bytes:
    reader = gzip.GzipFile(fileobj=body) if gzip_input else body
    total = 0
    buffer = bytearray()
    try:
        while True:
            chunk = reader.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(JSON_COMPAT_LIMIT_ERROR)
            buffer.extend(chunk)
    finally:
        if gzip_input:
            reader.close()

    return bytes(buffer)


def _gzip_decompressed_limit(artifact_size: int | None, *, limits: ArtifactLimits) -> int:
    if isinstance(artifact_size, int) and artifact_size > 0:
        return min(limits.gzip_max_bytes, max(limits.json_compat_bytes, artifact_size * limits.gzip_max_ratio))
    return limits.gzip_max_bytes


class _LimitedReader:
    def __init__(self, reader, max_bytes: int, error_message: str):
        self._reader = reader
        self._max_bytes = max_bytes
        self._error_message = error_message
        self._max_position = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def _track(self, size: int) -> None:
        try:
            position = int(self._reader.tell())
        except (AttributeError, OSError, TypeError, ValueError):
            position = self._max_position + max(0, size)
        self._max_position = max(self._max_position, position)
        if self._max_position > self._max_bytes:
            raise ValueError(self._error_message)

    def read(self, size: int = -1):
        chunk = self._reader.read(size)
        self._track(len(chunk or b""))
        return chunk

    def read1(self, size: int = -1):
        if hasattr(self._reader, "read1"):
            chunk = self._reader.read1(size)
        else:
            chunk = self._reader.read(size)
        self._track(len(chunk or b""))
        return chunk

    def readline(self, size: int = -1):
        line = self._reader.readline(size)
        self._track(len(line or b""))
        return line

    def readinto(self, b):
        count = self._reader.readinto(b)
        if count is not None:
            self._track(count)
        return count

    def seek(self, offset: int, whence: int = 0):
        position = self._reader.seek(offset, whence)
        self._track(0)
        return position

    def __iter__(self):
        return self

    def __next__(self):
        line = self.readline()
        if line in {b"", ""}:
            raise StopIteration
        return line

    def close(self):
        return self._reader.close()

    def __getattr__(self, name: str):
        return getattr(self._reader, name)


def _iter_bounded_ndjson_lines(reader, max_record_bytes: int):
    record_limit = max_record_bytes
    while True:
        raw_line = reader.readline(record_limit + 1)
        if raw_line in {b"", ""}:
            return
        if len(raw_line) > record_limit:
            raise ValueError(NDJSON_RECORD_TOO_LARGE_ERROR)
        yield raw_line


class ArtifactFramingError(ValueError):
    """The artifact does not have the required schema-v1 outer framing."""


class _ArtifactFramingState:
    def __init__(self) -> None:
        self.record_count = 0
        self.run_meta_count = 0
        self.run_end_count = 0
        self.run_end_seen = False

    def observe(self, record_type: object) -> None:
        if self.run_end_seen:
            raise ArtifactFramingError(f"{ARTIFACT_FRAMING_ERROR}; records follow run_end")
        if self.record_count == 0 and record_type != "run_meta":
            raise ArtifactFramingError(f"{ARTIFACT_FRAMING_ERROR}; first record is not run_meta")
        if record_type == "run_meta":
            self.run_meta_count += 1
            if self.run_meta_count > 1:
                raise ArtifactFramingError(f"{ARTIFACT_FRAMING_ERROR}; duplicate run_meta")
        elif record_type == "run_end":
            self.run_end_count += 1
            if self.run_end_count > 1:
                raise ArtifactFramingError(f"{ARTIFACT_FRAMING_ERROR}; duplicate run_end")
            self.run_end_seen = True
        self.record_count += 1

    def finish(self) -> None:
        if self.run_meta_count != 1 or self.run_end_count != 1:
            raise ArtifactFramingError(ARTIFACT_FRAMING_ERROR)


def _validate_record_iter_framing(
    records,
    *,
    progress_callback: Callable[[], None] | None = None,
) -> None:
    framing = _ArtifactFramingState()
    if progress_callback is not None:
        progress_callback()
    for record in records:
        if progress_callback is not None:
            progress_callback()
        record_type = record.get("type") if isinstance(record, dict) else None
        framing.observe(record_type)
    framing.finish()


def _validate_ndjson_framing(
    reader,
    *,
    limits: ArtifactLimits,
    progress_callback: Callable[[], None] | None = None,
) -> None:
    framing = _ArtifactFramingState()
    if progress_callback is not None:
        progress_callback()
    for raw_line in _iter_bounded_ndjson_lines(reader, limits.record_bytes):
        if progress_callback is not None:
            progress_callback()
        try:
            line = raw_line.decode("utf-8").strip() if isinstance(raw_line, bytes) else str(raw_line).strip()
        except UnicodeDecodeError:
            line = "<invalid-utf8>"
            record_type = None
        else:
            if not line:
                continue
            try:
                record = json.loads(line)
            except (TypeError, ValueError):
                record_type = None
            else:
                record_type = record.get("type") if isinstance(record, dict) else None
        framing.observe(record_type)
    framing.finish()


def _validate_artifact_framing(
    artifact_key: str,
    content_type: str,
    artifact_size: int | None,
    run_id: str,
    artifact_integrity: tuple[int, str],
    *,
    limits: ArtifactLimits,
    adapters: ArtifactAdapters,
    progress_callback: Callable[[], None] | None = None,
) -> None:
    """Validate framing and stored-byte provenance before inventory writes."""

    json_candidate = _is_json_artifact(artifact_key, content_type)
    gzip_input = artifact_key.endswith(".gz")
    if not json_candidate:
        with adapters.verified_stream(
            artifact_key,
            artifact_integrity,
            progress_callback=progress_callback,
        ) as body:
            if gzip_input:
                with (
                    gzip.GzipFile(fileobj=body) as gzip_reader,
                    _LimitedReader(
                        gzip_reader,
                        _gzip_decompressed_limit(artifact_size, limits=limits),
                        GZIP_DECOMPRESSED_LIMIT_ERROR,
                    ) as reader,
                ):
                    _validate_ndjson_framing(reader, limits=limits, progress_callback=progress_callback)
            else:
                _validate_ndjson_framing(body, limits=limits, progress_callback=progress_callback)
        return

    try:
        with adapters.verified_stream(
            artifact_key,
            artifact_integrity,
            progress_callback=progress_callback,
        ) as body:
            if gzip_input:
                with (
                    gzip.GzipFile(fileobj=body) as gzip_reader,
                    _LimitedReader(gzip_reader, limits.json_compat_bytes, JSON_COMPAT_LIMIT_ERROR) as json_reader,
                ):
                    _validate_record_iter_framing(
                        _iter_records_from_streamable_json_file(json_reader, run_id, adapters=adapters),
                        progress_callback=progress_callback,
                    )
            else:
                with _LimitedReader(body, limits.json_compat_bytes, JSON_COMPAT_LIMIT_ERROR) as json_reader:
                    _validate_record_iter_framing(
                        _iter_records_from_streamable_json_file(json_reader, run_id, adapters=adapters),
                        progress_callback=progress_callback,
                    )
        return
    except ArtifactFramingError:
        raise
    except ValueError as exc:
        if str(exc) == JSON_COMPAT_LIMIT_ERROR:
            raise

    with adapters.verified_stream(
        artifact_key,
        artifact_integrity,
        progress_callback=progress_callback,
    ) as body:
        raw_json = _read_json_compat_bytes(
            body,
            gzip_input=gzip_input,
            max_bytes=limits.json_compat_bytes,
        )
    json_records = _load_json_records_from_bytes(raw_json, run_id, records_from_document=adapters.compact_records)
    if json_records is None:
        raise ValueError("unsupported JSON artifact format")
    _validate_record_iter_framing(json_records, progress_callback=progress_callback)
