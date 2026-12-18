"""Safe paths and atomic file replacement for workspace tools."""
from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

IGNORED_NAMES = {".git", ".hg", ".svn"}
TEMP_PREFIX = ".anka-tmp-"


def ignored(name: str) -> bool:
    return name.casefold() in IGNORED_NAMES or name.casefold().startswith(TEMP_PREFIX)


def is_link(info: os.stat_result) -> bool:
    # Windows junctions and other reparse points can also leave the workspace.
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _reserved(name: str) -> bool:
    check = getattr(os.path, "isreserved", None)  # Python 3.13+
    return check(name) if check else Path(name).is_reserved()


def safe_path(root: Path, relative: Path | str) -> Path:
    """Resolve a workspace-relative path without allowing links or traversal."""
    rel = Path(relative)
    if rel.anchor or any(p == ".." or ignored(p) or (
            os.name == "nt" and (p.endswith((" ", ".")) or re.search(r'[<>:"|?*]', p)
                                 or _reserved(p))) for p in rel.parts):
        raise ValueError(f"Not a workspace path: {relative}")
    if is_link(root.lstat()):
        raise ValueError(f"Workspace root may not be a link or junction: {root}")
    path = root
    for part in rel.parts:
        path = path / part
        try:
            info = path.lstat()
        except (FileNotFoundError, NotADirectoryError):
            continue
        if is_link(info):
            raise ValueError(f"Links and junctions are not editable: {path}")
    return path


def atomic_write(path: Path, *, data: bytes | None = None, source: Path | None = None) -> None:
    """Write to a sibling temporary file so an interrupted copy is never published."""
    out = tempfile.NamedTemporaryFile(dir=path.parent, prefix=TEMP_PREFIX, delete=False)
    temp = Path(out.name)
    try:
        with out:
            if source is None:
                out.write(data or b"")
            else:
                with source.open("rb") as inp:
                    shutil.copyfileobj(inp, out, length=1024 * 1024)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)
