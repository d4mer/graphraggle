"""The processed folder: where a source file goes once its document is fully ingested.

The operator's problem is a folder, not a database. ``source_docs/`` is the queue they look at,
and once a file is ingested it stops meaning anything there - it just occupies the view. So a file
that reached final success moves to a separate folder, and ``source_docs/`` shows only what is still
pending or needs attention. The processed folder is the record of what is done.

Nothing here decides *whether* to move; that is the worker's call (only a row that just became
``ingested`` moves). This module owns *how*, and the two rules that make it safe:

- **The move never raises.** Every failure returns ``{"status": "failed", "reason": ...}`` and
  leaves the source file exactly where it was. A failed move must not fail an ingest: the document
  is already queryable upstream, and the file sitting in the pending folder is a cosmetic problem
  that ``scripts/move_processed.py`` can redo later.
- **No copy is ever trusted and no file is ever destroyed unverified.** The same-filesystem route
  is ``os.replace`` (atomic). The cross-mount route copies to a temp file in the destination
  directory, fsyncs it, re-hashes it, renames it into place and only then unlinks the source. A
  destination file is never overwritten: a name clash keeps both files, the newcomer carrying a
  short sha suffix.

The state row is not touched here. The worker writes ``documents.processed_path`` after a successful
move (``app.worker.move_processed_file``); ``documents.path`` stays the logical key forever, which
is what keeps company attribution, the citation join and a reindex working after the move.
"""
from __future__ import annotations

import errno
import hashlib
import os
import shutil
import uuid
from pathlib import Path
from typing import Any

from .config import settings

# Statuses returned in ``move_into_processed()["status"]``. Named so the row's
# ``worker.processed_move`` counter and the tests can talk about the same thing.
MOVED = "moved"
ALREADY_IN_PLACE = "already_in_place"
FAILED = "failed"
MISSING_SOURCE = "missing_source"
OUTSIDE_ROOT = "outside_root"

# Bounded, because a name clash that survives the sha suffix means something odd is
# happening in that folder, and looping until the filesystem complains is not a plan.
_COLLISION_ATTEMPTS = 8


def sha256_of(path: Path) -> str:
    """Streaming digest, the same one ``app.worker.sha256_of`` produces.

    Re-implemented rather than imported: ``app.worker`` imports this module, and a
    helper this central should not create an import cycle.
    """
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def processed_root(raw: str | None = None) -> Path | None:
    """The configured processed folder, or None when the feature is off.

    Empty (the shipped default) is not a path: with it off no call site in the worker
    changes behaviour at all.
    """
    value = (settings.processed_docs_dir if raw is None else raw) or ""
    value = value.strip()
    if not value:
        return None
    return Path(value)


def under_root(path: Path, root: Path) -> bool:
    """Is ``path`` inside ``root`` (or equal to it)?

    Deliberately not ``Path.resolve()``: the stack's paths are absolute bind mounts, and
    resolving would make this depend on symlinks the operator may have created. The scanner
    uses the same comparison it already uses for its own root.
    """
    try:
        Path(path).relative_to(root)
        return True
    except ValueError:
        return False


def relative_under(path: Path, root: Path) -> Path | None:
    """The path of ``path`` under ``root``, or None when it is not under it.

    Preserving the relative path is what keeps ``infer_company_from_path`` meaningful on
    the processed copy, and what lets a reindex derive the logical row from the moved file.
    """
    try:
        return Path(path).relative_to(root)
    except ValueError:
        return None


def target_path(logical: Path, root: Path, dest_root: Path) -> Path | None:
    """Where ``logical`` belongs in the processed folder: same relative path, new root."""
    relative = relative_under(logical, root)
    if relative is None:
        return None
    return dest_root / relative


def _sha_matches(path: Path, digest: str) -> bool:
    try:
        return sha256_of(path) == digest
    except OSError:
        return False


def resolve_collision(target: Path, digest: str) -> tuple[Path, str | None]:
    """Pick the destination name for a file whose intended name is already taken.

    Never overwrite. Three outcomes:

    - ``(target, None)`` - the name is free.
    - ``(existing, "same_bytes_at_destination")`` - the destination already holds these
      exact bytes (a crashed earlier run). The caller then only has to drop its source copy,
      which is what makes a re-run idempotent.
    - ``(suffixed, "collision_sha_suffix")`` - the destination holds different bytes, so both
      are kept and the newcomer gets ``<stem>-<sha8><ext>``.

    The suffix carries the content digest rather than a counter so a re-run of the same file
    lands on the same name, which is what keeps a retry from spawning copies.
    """
    if not target.exists():
        return target, None
    if _sha_matches(target, digest):
        return target, "same_bytes_at_destination"
    stem, suffix = target.stem, target.suffix
    for attempt in range(_COLLISION_ATTEMPTS):
        tail = f"-{digest[:8]}" if attempt == 0 else f"-{digest[:8]}-{attempt + 1}"
        candidate = target.with_name(f"{stem}{tail}{suffix}")
        if not candidate.exists():
            return candidate, "collision_sha_suffix"
        if _sha_matches(candidate, digest):
            return candidate, "same_bytes_at_destination"
    return target, "collision_unresolved"


def _fsync_dir(directory: Path) -> None:
    """Durability for the rename itself. Best effort: some filesystems refuse it."""
    try:
        handle = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(handle)
    except OSError:
        pass
    finally:
        os.close(handle)


def _copy_then_unlink(source: Path, target: Path, digest: str) -> None:
    """The cross-mount route: copy, fsync, verify, rename, then drop the source.

    The temp file lives in the destination directory so the final ``os.replace`` is a
    same-filesystem rename and the destination never exists half-written.
    """
    temp = target.parent / f".{target.name}.moving-{uuid.uuid4().hex[:8]}"
    try:
        with source.open("rb") as src_handle, temp.open("wb") as dst_handle:
            shutil.copyfileobj(src_handle, dst_handle)
            dst_handle.flush()
            os.fsync(dst_handle.fileno())
        if not _sha_matches(temp, digest):
            raise OSError("destination copy digest does not match the source")
        os.replace(temp, target)
        _fsync_dir(target.parent)
        os.unlink(str(source))
        _fsync_dir(source.parent)
    except BaseException:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _same_file(source: Path, target: Path) -> bool:
    try:
        return source.exists() and target.exists() and os.path.samefile(str(source), str(target))
    except OSError:
        return False


def _rename(source: Path, target: Path, digest: str) -> str:
    """rename when the two share a filesystem, copy-verify-drop when they do not."""
    try:
        os.replace(str(source), str(target))
        _fsync_dir(target.parent)
        return "rename"
    except OSError as exc:
        if exc.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES):
            raise
        # A different filesystem (the intended prod layout puts processed_docs on its own
        # bind mount) or a permission wall on the rename. Fall back to the copy route,
        # which verifies before it destroys anything.
        _copy_then_unlink(source, target, digest)
        return "copy_verify_unlink"


def move_into_processed(
    logical: Path,
    root: Path,
    dest_root: Path,
    *,
    read_path: Path | None = None,
) -> dict[str, Any]:
    """Move ``logical`` (currently at ``read_path or logical``) into ``dest_root``.

    Returns a small report the worker both logs and stores on the row:

    ``{"status": MOVED|ALREADY_IN_PLACE|FAILED|MISSING_SOURCE|OUTSIDE_ROOT,
       "source": str, "destination": str|None, "reason": str|None,
       "collision": None|"collision_sha_suffix"|"same_bytes_at_destination",
       "mechanism": None|"rename"|"copy_verify_unlink", "sha256": str|None}``

    ``destination`` is only meaningful for MOVED/ALREADY_IN_PLACE. It never raises: the
    caller's ingest has already succeeded and must stay that way.
    """
    report: dict[str, Any] = {
        "status": FAILED,
        "source": str(read_path or logical),
        "destination": None,
        "reason": None,
        "collision": None,
        "mechanism": None,
        "sha256": None,
    }
    source = Path(read_path) if read_path is not None else Path(logical)
    if not source.exists():
        report["status"] = MISSING_SOURCE
        report["reason"] = "no file at the source path"
        return report

    destination = target_path(Path(logical), Path(root), Path(dest_root))
    if destination is None:
        report["status"] = OUTSIDE_ROOT
        report["reason"] = f"{source} is not under {root}; the relative path cannot be preserved"
        return report

    if _same_file(source, destination):
        report["status"] = ALREADY_IN_PLACE
        report["destination"] = str(destination)
        return report

    try:
        digest = sha256_of(source)
    except OSError as exc:
        report["reason"] = f"source unreadable: {exc}"
        return report
    report["sha256"] = digest

    destination, note = resolve_collision(destination, digest)
    report["collision"] = note
    if note == "collision_unresolved":
        report["reason"] = f"destination names already taken: {destination}"
        return report

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        report["mechanism"] = _rename(source, destination, digest)
    except OSError as exc:
        # Leave the source where it is. The document is ingested; this is not worth
        # re-queueing anything over.
        report["reason"] = f"{exc.__class__.__name__}: {exc}"
        return report

    if note == "same_bytes_at_destination":
        # The bytes were already there (an earlier run died between the copy and the
        # unlink). Completing the move is the idempotent thing to do.
        report["status"] = ALREADY_IN_PLACE
    else:
        report["status"] = MOVED
    report["destination"] = str(destination)
    return report
