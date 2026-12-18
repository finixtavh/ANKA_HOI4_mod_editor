"""Persistent undo/redo and named checkpoints for the active mod's files.

File contents are stored once by SHA-256. Manifests include empty directories and
the launcher descriptor (which may live outside the mod). Nothing is installed
into the mod, and base-game files, dependency mods, VCS metadata and links are
not traversed.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from concurrent.futures import CancelledError, ThreadPoolExecutor
from datetime import datetime
from itertools import batched
from pathlib import Path
from threading import Event

from .workspace_paths import TEMP_PREFIX, atomic_write, ignored, is_link, safe_path

_DESCRIPTOR = "//launcher-descriptor"
_BATCH = 1024 * 1024
_SCAN_BATCH = 64


def _data_dir() -> Path:
    user_data = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    return (Path(user_data) if user_data else Path.home() / ".local/share") / "ANKA/workspaces"


class WorkspaceHistory:
    LIMIT = 50

    def __init__(self, root: Path, descriptor: Path | None = None, *, storage: Path | None = None,
                 stop: Event | None = None):
        self.root = root.resolve(strict=True)
        self.descriptor = None
        if descriptor is not None:
            desc = descriptor.parent.resolve() / descriptor.name
            if desc.suffix.lower() == ".mod" and not desc.is_relative_to(self.root):
                self.descriptor = desc
        key = hashlib.sha256(os.path.normcase(str(self.root)).encode("utf-8")).hexdigest()
        self.storage = ((storage or _data_dir()) / key).resolve()
        if self.storage.is_relative_to(self.root):
            raise ValueError("Workspace history must be stored outside the mod.")
        self.blobs = self.storage / "files"
        self.blobs.mkdir(parents=True, exist_ok=True)
        self.index = self.storage / "history.json"
        self._cache: dict[str, tuple[tuple, str]] = {}
        if self.index.is_file():
            try:
                self._state = json.loads(self.index.read_text(encoding="utf-8"))
                if (self._state["version"] != 1
                        or self._state["descriptor"] != str(self.descriptor)
                        or not 0 <= self._state["cursor"] < len(self._state["timeline"])):
                    raise ValueError()
            except (ValueError, TypeError, KeyError) as exc:
                raise OSError(f"Unable to load workspace history: {self.index}") from exc
        else:
            self._state = {"version": 1, "descriptor": str(self.descriptor), "cursor": -1,
                           "timeline": [], "checkpoints": []}
        files = self._scan(opening=True, stop=stop)
        self._check_cancelled(stop)
        self._record("Workspace opened", files)

    @property
    def can_undo(self) -> bool:
        return self._state["cursor"] > 0

    @property
    def can_redo(self) -> bool:
        return self._state["cursor"] < len(self._state["timeline"]) - 1

    @property
    def checkpoints(self) -> list[tuple[str, str]]:
        return [(entry["name"], entry["time"]) for entry in self._state["checkpoints"]]

    @property
    def _current(self) -> dict:
        if self._state["cursor"] == -1:
            return {}
        return self._state["timeline"][self._state["cursor"]]["files"]

    def _save(self, **changes) -> None:
        state = self._state | changes
        atomic_write(self.index, data=json.dumps(state, ensure_ascii=False).encode("utf-8"))
        self._state = state

    @staticmethod
    def _fingerprint(info) -> tuple:
        # On Windows, FindFirstFile (scandir), lstat and fstat expose different
        # inode/ctime values for the very same file. They agree on birthtime.
        if os.name == "nt":
            return info.st_mtime_ns, info.st_size, getattr(info, "st_birthtime_ns", 0)
        return info.st_mtime_ns, info.st_size, info.st_ctime_ns, info.st_ino

    @staticmethod
    def _check_cancelled(stop: Event | None) -> None:
        if stop is not None and stop.is_set():
            raise CancelledError()

    def _hash_file(self, path: Path, stamp: tuple, stop: Event | None, out=None) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            if self._fingerprint(os.fstat(source.fileno())) != stamp:
                raise OSError(f"File changed while making a snapshot: {path}")
            while chunk := source.read(_BATCH):
                self._check_cancelled(stop)
                # hashlib releases the GIL for these chunks, so workers can hash in parallel.
                digest.update(chunk)
                if out is not None:
                    out.write(chunk)
        after = path.lstat()
        if is_link(after) or self._fingerprint(after) != stamp:
            raise OSError(f"File changed while making a snapshot: {path}")
        return digest.hexdigest()

    def _store(self, path: Path, key: str, info: os.stat_result, *,
               previous: str | None = None, stop: Event | None = None) -> str:
        self._check_cancelled(stop)
        stamp = self._fingerprint(info)
        cached = self._cache.get(key)
        if cached and cached[0] == stamp:
            return cached[1]
        # On reopen, verify the contents but skip creating a temporary copy if
        # the current history entry already has a blob with the same hash.
        if previous and self._hash_file(path, stamp, stop) == previous and (self.blobs / previous).is_file():
            self._cache[key] = (stamp, previous)
            return previous
        with tempfile.NamedTemporaryFile(dir=self.blobs, prefix=TEMP_PREFIX, delete=False) as out:
            temp = Path(out.name)
            try:
                with out:
                    hashed = self._hash_file(path, stamp, stop, out)
                dest = self.blobs / hashed
                if not dest.exists():
                    try:
                        os.replace(temp, dest)
                    except PermissionError:
                        if not dest.is_file():
                            raise
            finally:
                temp.unlink(missing_ok=True)
        self._cache[key] = (stamp, hashed)
        return hashed

    def _scan(self, *, opening=False, stop: Event | None = None) -> dict[str, str | None]:
        entries: dict[str, str | None] = {}
        files = self._files(entries, stop)
        if opening:
            previous = self._current

            def store(item):
                path, key, info = item
                return key, self._store(path, key, info, previous=previous.get(key), stop=stop)

            # Keep queue and disk contention bounded, even for very large mods.
            cpu_count = getattr(os, "process_cpu_count", os.cpu_count)
            workers = min(4, cpu_count() or 1)
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="anka-history") as pool:
                for batch in batched(files, _SCAN_BATCH):
                    results = pool.map(store, batch) if len(batch) >= 8 and workers > 1 else map(store, batch)
                    entries.update(results)
        else:
            for path, key, info in files:
                entries[key] = self._store(path, key, info)
        self._cache = {k: v for k, v in self._cache.items() if k in entries}
        return entries

    def _files(self, entries: dict[str, str | None], stop: Event | None):
        if not self.root.is_dir() or is_link(self.root.lstat()):
            raise OSError(f"Workspace folder is no longer available: {self.root}")
        pending = [self.root]
        while pending:
            self._check_cancelled(stop)
            folder = pending.pop()
            with os.scandir(folder) as children:
                for child in children:
                    if ignored(child.name):
                        continue
                    info = child.stat(follow_symlinks=False)
                    if is_link(info):
                        continue
                    path = Path(child.path)
                    key = path.relative_to(self.root).as_posix()
                    if stat.S_ISDIR(info.st_mode):
                        entries[key] = None
                        pending.append(path)
                    elif stat.S_ISREG(info.st_mode):
                        yield path, key, info
        if self.descriptor:
            try:
                info = self.descriptor.lstat()
            except FileNotFoundError:
                pass
            else:
                if not is_link(info) and stat.S_ISREG(info.st_mode):
                    yield self.descriptor, _DESCRIPTOR, info

    @staticmethod
    def _entry(label: str, files: dict) -> dict:
        return {"name": label, "time": datetime.now().isoformat(timespec="seconds"),
                "files": files}

    def _append(self, label: str, files: dict) -> None:
        old = self._state["timeline"]
        kept = old[:self._state["cursor"] + 1]
        timeline = (kept + [self._entry(label, files)])[-self.LIMIT:]
        self._save(timeline=timeline, cursor=len(timeline) - 1)
        if len(kept) != len(old) or len(kept) >= self.LIMIT:
            self._prune()

    def capture(self, label: str = "Autosave") -> bool:
        return self._record(label, self._scan())

    def _record(self, label: str, files: dict) -> bool:
        if self._state["cursor"] >= 0 and files == self._current:
            return False
        self._append(label, files)
        return True

    def checkpoint(self, name: str) -> None:
        name = name.strip()
        if not name or any(n.casefold() == name.casefold() for n, _ in self.checkpoints):
            raise ValueError("Enter a new, non-empty checkpoint name.")
        self.capture()
        self._save(checkpoints=self._state["checkpoints"] + [self._entry(name, self._current)])

    def delete_checkpoint(self, index: int) -> None:
        checkpoints = list(self._state["checkpoints"])
        del checkpoints[index]
        self._save(checkpoints=checkpoints)
        self._prune()

    def _prune(self) -> None:
        live = {digest for entry in self._state["timeline"] + self._state["checkpoints"]
                for digest in entry["files"].values() if digest is not None}
        try:
            blobs = list(self.blobs.iterdir())
        except OSError:
            return  # pruning must never invalidate a committed transition
        for blob in blobs:
            if len(blob.name) == 64 and blob.name not in live:
                try:
                    blob.unlink()
                except OSError:
                    pass  # a later prune can retry
        self._cache = {key: val for key, val in self._cache.items() if val[1] in live}

    def _path(self, key: str) -> Path:
        if key != _DESCRIPTOR:
            if not key or key == ".":
                raise ValueError("Invalid snapshot path.")
            return safe_path(self.root, key)
        if not self.descriptor or self.descriptor.parent.resolve() != self.descriptor.parent:
            raise ValueError("Launcher descriptor is no longer in its original folder.")
        return safe_path(self.descriptor.parent, self.descriptor.name)

    def _apply(self, before: dict, target: dict) -> None:
        removed = {k for k, value in before.items()
                   if k not in target or (value is None) != (target[k] is None)}
        changed = {k for k, value in target.items() if k not in before or before[k] != value}
        # Preflight *all* affected paths before deleting anything. Never clobber
        # an untracked directory entry (including ignored names and links).
        paths = {key: self._path(key) for key in removed | changed}
        for key in removed:
            if before[key] is None:
                for child in paths[key].iterdir():
                    if child.relative_to(self.root).as_posix() not in removed:
                        raise OSError(f"Cannot restore over an untracked entry: {child}")
        for key in changed:
            digest = target[key]
            if digest is not None and (len(digest) != 64
                    or any(c not in "0123456789abcdef" for c in digest)
                    or not (self.blobs / digest).is_file()):
                raise OSError(f"Missing snapshot content for {key}")
        for key in sorted(removed, key=lambda k: k.count("/"), reverse=True):
            if before[key] is None:
                paths[key].rmdir()
            else:
                paths[key].unlink()
        for key in sorted(changed, key=lambda k: k.count("/")):
            path = paths[key]
            if target[key] is None:
                path.mkdir(exist_ok=True)
            else:
                atomic_write(path, source=self.blobs / target[key])

    def _transition(self, target: dict, commit) -> None:
        before = self._current
        try:
            self._apply(before, target)
            commit()
        except (ValueError, OSError) as exc:
            try:
                live = self._scan()
                if live != before:
                    self._apply(live, before)
            except (ValueError, OSError) as rollback:
                raise OSError(f"{exc}\nCould not roll back completely: {rollback}") from exc
            raise

    def step(self, delta: int) -> str | None:
        self.capture()
        cursor = self._state["cursor"] + delta
        if not 0 <= cursor < len(self._state["timeline"]):
            return None
        entry = self._state["timeline"][cursor]
        self._transition(entry["files"], lambda: self._save(cursor=cursor))
        return entry["name"]

    def restore(self, index: int) -> str:
        self.capture()
        entry = self._state["checkpoints"][index]
        if entry["files"] != self._current:
            self._transition(entry["files"],
                             lambda: self._append(f"Restored: {entry['name']}", entry["files"]))
        return entry["name"]
