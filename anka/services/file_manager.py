"""File operations and image decoding used by the workspace browser."""
from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw

from ..config.constants import SUPPORTED_IMPORT_FORMATS
from .workspace_paths import atomic_write, ignored, is_link, safe_path

IMAGE_SUFFIXES = frozenset(SUPPORTED_IMPORT_FORMATS)


def preview_image(path: Path, bounds: tuple[int, int]) -> tuple[Image.Image, str]:
    """Decode the first frame, fit it without distortion, and show alpha on checks."""
    with Image.open(path) as source:
        width, height = source.size
        if width * height > 48_000_000:
            raise ValueError("This texture is too large for an in-editor preview.")
        info = f"{source.format} · {width} × {height} · {source.mode}"
        source.thumbnail(bounds, Image.Resampling.LANCZOS)
        image = source.convert("RGBA")
    bg = Image.new("RGB", image.size, "#303746")
    draw = ImageDraw.Draw(bg)
    step = 12
    for y in range(0, image.height, step):
        for x in range((y // step % 2) * step, image.width, step * 2):
            draw.rectangle((x, y, x + step - 1, y + step - 1), fill="#495364")
    bg.paste(image, mask=image.getchannel("A"))
    return bg, info


class FileManager:
    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)

    def path(self, relative: Path | str) -> Path:
        return safe_path(self.root, relative)

    def children(self, location: Path) -> list[tuple[Path, bool, int]]:
        entries = []
        with os.scandir(self.path(location)) as items:
            for item in items:
                if ignored(item.name):
                    continue
                try:
                    info = item.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if not is_link(info) and (item.is_dir(follow_symlinks=False)
                                          or item.is_file(follow_symlinks=False)):
                    entries.append((location / item.name, item.is_dir(follow_symlinks=False),
                                    info.st_size))
        return sorted(entries, key=lambda e: (not e[1], e[0].name.casefold()))

    def new_folder(self, loc: Path, name: str) -> Path:
        target = self.path(loc / self._name(name))
        target.mkdir()
        return target.relative_to(self.root)

    @staticmethod
    def _name(name: str) -> str:
        name = name.strip()
        if (not name or name in (".", "..") or any(c in name for c in '/\\:*?"<>|')
                or name.endswith(".") or ignored(name)):
            raise ValueError("Enter a valid file or folder name.")
        return name

    def rename(self, relative: Path, name: str) -> Path:
        path = self.path(relative)
        target = self.path(relative.parent / self._name(name))
        if relative == Path(".") or self._is_descriptor(relative) or self._is_descriptor(
                target.relative_to(self.root)):
            raise ValueError("Use General to manage the mod descriptor.")
        if target.exists() and not (os.path.normcase(str(target)) == os.path.normcase(str(path))
                                    and target.samefile(path)):
            raise FileExistsError(f"Already exists: {target.name}")
        path.rename(target)
        return target.relative_to(self.root)

    @staticmethod
    def _is_descriptor(relative: Path) -> bool:
        return relative.as_posix().casefold() == "descriptor.mod"

    def delete(self, relative: Path) -> None:
        if relative == Path(".") or self._is_descriptor(relative):
            raise ValueError("The mod root and descriptor cannot be deleted here.")
        path = self.path(relative)
        if path.is_dir():
            path.rmdir()  # deliberately empty folders only
        else:
            path.unlink()

    def imports(self, location: Path, sources: list[Path]) -> list[tuple[Path, Path]]:
        folder = self.path(location)
        if not folder.is_dir():
            raise NotADirectoryError(folder)
        plan = {}
        for source in sources:
            info = source.lstat()
            if is_link(info) or not source.is_file():
                raise ValueError(f"Select regular files, not folders or links: {source}")
            relative = location / self._name(source.name)
            target = self.path(relative)
            if self._is_descriptor(relative):
                raise ValueError("Use General to edit the mod descriptor.")
            if target.exists():
                if not target.is_file():
                    raise FileExistsError(f"A folder already uses the name {target.name}.")
                if target.samefile(source):
                    continue
            key = os.path.normcase(str(target))
            if key in plan:
                raise ValueError(f"More than one source has the name {target.name}.")
            plan[key] = (source, target)
        return list(plan.values())

    def copy_file(self, source: Path, target: Path) -> None:
        atomic_write(self.path(target.relative_to(self.root)), source=source)
