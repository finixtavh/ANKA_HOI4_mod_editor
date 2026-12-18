"""Discover and load mods from the configured sources.

Two sources, one model:
  * **local** — ``Documents/.../mod`` holds ``<name>.mod`` descriptors whose ``path=``
    field points at the content folder.
  * **workshop** — ``steamapps/workshop/content/394360/<id>`` folders each contain a
    ``descriptor.mod`` and the content inline.

Descriptors are themselves Paradox script, so the PDX parser reads them.
"""
from __future__ import annotations

from pathlib import Path

from ..config.settings import Settings
from ..core.pdx import Block, Scalar, parse_file
from ..core.pdx.source import append_statement, pairs, replace_span, source_tree
from ..domain.mod import Mod
from .workspace_paths import atomic_write, safe_path


class ModRepository:
    def __init__(self, settings: Settings):
        self._settings = settings

    def list_mods(self) -> list[Mod]:
        # Workshop folders are the source of truth for installed mods; discover them
        # first so that a launcher-generated local pointer (.mod with the same
        # remote_file_id) de-duplicates against the real workshop entry.
        mods: list[Mod] = []
        mods.extend(self._discover_workshop())
        mods.extend(self._discover_local())
        seen: set[str] = set()
        unique: list[Mod] = []
        for mod in mods:
            if mod.id not in seen:
                seen.add(mod.id)
                unique.append(mod)
        return unique

    # --- local -----------------------------------------------------------
    def _discover_local(self) -> list[Mod]:
        if not self._settings.local_mods_path:
            return []
        root = Path(self._settings.local_mods_path)
        if not root.is_dir():
            return []
        workshop_root = Path(self._settings.workshop_mods_path) if self._settings.workshop_mods_path else None
        mods: list[Mod] = []
        for desc in root.glob("*.mod"):
            try:
                meta = _parse_descriptor(desc)
            except Exception:
                continue
            is_local, mod_id, content = self._classify_local(desc, meta, root, workshop_root)
            if content is None:
                continue
            mods.append(
                Mod(
                    id=mod_id,
                    name=meta.get("name") or desc.stem,
                    path=content,
                    descriptor_path=desc,
                    picture=meta.get("picture", ""),
                    tags=meta.get("tags", []),
                    version=meta.get("version", ""),
                    supported_version=meta.get("supported_version", ""),
                    remote_file_id=meta.get("remote_file_id", ""),
                    is_local=is_local,
                    dependencies=meta.get("dependencies", []),
                    replace_paths=meta.get("replace_paths", []),
                )
            )
        return mods

    @staticmethod
    def _classify_local(desc: Path, meta: dict, root: Path, workshop_root: Path | None):
        """Decide whether a local .mod is genuinely local or a workshop pointer.

        The launcher drops a ``.mod`` into the local folder for every subscribed mod;
        such descriptors carry a ``remote_file_id`` and/or a ``path``/``archive`` that
        resolves inside the workshop directory. Those are workshop mods — keyed by their
        remote id so they merge with the workshop discovery rather than duplicating it.

        Returns ``(is_local, id, content_path|None)``.
        """
        remote = meta.get("remote_file_id", "")
        content = _resolve_path(meta.get("path", ""), root)

        # The `path` is decisive: a descriptor whose content lives in the local mod
        # folder is a genuine local mod, even if it also carries a remote_file_id
        # (e.g. a local working copy of a published mod).
        if content is not None and _is_under(content, root):
            return True, desc.stem, content

        in_workshop = _is_under(content, workshop_root) or _is_under(
            _resolve_path(meta.get("archive", ""), root), workshop_root
        )
        if in_workshop or remote:
            mod_id = remote or (content.name if content else desc.stem)
            # Zipped/subscribed mods extract into ``<workshop>/<remote_id>``.
            if (content is None or not _is_under(content, workshop_root)) and workshop_root is not None:
                candidate = workshop_root / mod_id
                if candidate.is_dir():
                    content = candidate
            return False, mod_id, content

        # `path` points to some other location (custom absolute local path).
        if content is not None:
            return True, desc.stem, content
        sibling = root / desc.stem
        return True, desc.stem, (sibling if sibling.is_dir() else None)

    # --- workshop --------------------------------------------------------
    def _discover_workshop(self) -> list[Mod]:
        if not self._settings.workshop_mods_path:
            return []
        root = Path(self._settings.workshop_mods_path)
        if not root.is_dir():
            return []
        mods: list[Mod] = []
        for folder in root.iterdir():
            if not folder.is_dir():
                continue
            desc = folder / "descriptor.mod"
            meta = {}
            if desc.exists():
                try:
                    meta = _parse_descriptor(desc)
                except Exception:
                    meta = {}
            mods.append(
                Mod(
                    id=folder.name,
                    name=meta.get("name") or folder.name,
                    path=folder,
                    descriptor_path=desc if desc.exists() else None,
                    picture=meta.get("picture", ""),
                    tags=meta.get("tags", []),
                    version=meta.get("version", ""),
                    supported_version=meta.get("supported_version", ""),
                    remote_file_id=meta.get("remote_file_id", folder.name),
                    is_local=False,
                    dependencies=meta.get("dependencies", []),
                    replace_paths=meta.get("replace_paths", []),
                )
            )
        return mods

    def get(self, mod_id: str) -> Mod | None:
        return next((m for m in self.list_mods() if m.id == mod_id), None)

    # --- dependencies ----------------------------------------------------
    def resolve_dependencies(self, mod: Mod) -> list[Mod]:
        """Map a mod's ``dependencies`` (mod *names*) to the installed mods that
        provide them, in the descriptor's load order. Names that match no installed
        mod — or that would point back at ``mod`` itself — are skipped (they simply
        contribute no override layer)."""
        if not mod.dependencies:
            return []
        by_name: dict[str, Mod] = {}
        for candidate in self.list_mods():
            by_name.setdefault(candidate.name, candidate)
        resolved: list[Mod] = []
        for name in mod.dependencies:
            target = by_name.get(name)
            if target is not None and target.id != mod.id:
                resolved.append(target)
        return resolved

    def save_dependencies(self, mod: Mod, names: list[str]) -> None:
        """Persist ``dependencies`` back to the mod's ``.mod`` descriptor and update
        the in-memory `mod`. Rewrites only the dependencies block, preserving the rest
        of the descriptor (comments, field order, formatting)."""
        value = "{\n" + "\n".join("\t" + _quoted(n) for n in names) + "\n}" if names else None
        self._update_descriptors(mod, {"dependencies": value})
        mod.dependencies = list(names)

    def save_versions(self, mod: Mod, version: str, supported_version: str) -> None:
        version, supported_version = version.strip(), supported_version.strip()
        self._update_descriptors(mod, {
            "version": _quoted(version) if version else None,
            "supported_version": _quoted(supported_version) if supported_version else None,
        })
        mod.version, mod.supported_version = version, supported_version

    @staticmethod
    def _update_descriptors(mod: Mod, fields: dict[str, str | None]) -> None:
        targets = [safe_path(mod.path.resolve(), "descriptor.mod")]
        if mod.descriptor_path is not None:
            desc = mod.descriptor_path
            targets.append(safe_path(desc.parent.resolve(), desc.name))
        content_descriptor = targets[0]
        targets = list(dict.fromkeys(p for p in targets if p.is_file()))
        if not targets:
            text = f"name = {_quoted(mod.name)}\n"
            for key, value in fields.items():
                if value is not None:
                    text = append_statement(text, f"{key} = {value}")
            atomic_write(content_descriptor, data=text.encode("utf-8"))
            return
        updates = []
        for path in targets:
            original = path.read_bytes()
            text = original.decode("utf-8")
            nl = "\r\n" if "\r\n" in text else "\n"
            for key, value in fields.items():
                matches = pairs(source_tree(text), key)
                if value is None:
                    for node in reversed(matches):
                        text = replace_span(text, node, "")
                elif matches:
                    for node in reversed(matches):
                        text = replace_span(text, node.children[-1], value.replace("\n", nl))
                else:
                    text = append_statement(text, f"{key} = {value}")
            if original != text.encode("utf-8"):
                updates.append((path, original, text.encode("utf-8")))
        completed = []
        try:
            for path, old, new in updates:
                atomic_write(path, data=new)
                completed.append((path, old))
        except OSError:
            for path, old in reversed(completed):
                atomic_write(path, data=old)
            raise

    @staticmethod
    def reload_metadata(mod: Mod) -> None:
        """Refresh descriptor-backed fields after a workspace restore/import."""
        if mod.descriptor_path and mod.descriptor_path.is_file():
            meta = _parse_descriptor(mod.descriptor_path)
        elif (mod.path / "descriptor.mod").is_file():
            meta = _parse_descriptor(mod.path / "descriptor.mod")
        else:
            meta = {}
        mod.name = meta.get("name", mod.name)
        mod.version = meta.get("version", "")
        mod.supported_version = meta.get("supported_version", "")
        mod.picture = meta.get("picture", "")
        mod.tags = meta.get("tags", [])
        mod.dependencies = meta.get("dependencies", [])
        mod.replace_paths = meta.get("replace_paths", [])


def _quoted(value: str) -> str:
    if any(ord(c) < 32 for c in value):
        raise ValueError("Descriptor values must be on one line.")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _resolve_path(raw: str, base: Path) -> Path | None:
    """Resolve a descriptor path/archive string to an existing directory, if any.

    `path=` may name a folder; `archive=` names a .zip — in both cases we only need the
    containing directory to test workshop membership, so a file resolves to its parent.
    """
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        # Launcher descriptors can reference "mod/name" from the user
        # directory, or just "name" relative to the configured mod folder.
        p = (base.parent if p.parts and p.parts[0].casefold() == base.name.casefold() else base) / p
    if p.is_dir():
        return p
    if p.suffix and p.parent.is_dir():  # e.g. an archive .zip
        return p.parent
    return None


def _is_under(path: Path | None, ancestor: Path | None) -> bool:
    if path is None or ancestor is None:
        return False
    try:
        path.resolve().relative_to(ancestor.resolve())
        return True
    except (ValueError, OSError):
        return False


def _parse_descriptor(path: Path) -> dict:
    """Extract descriptor fields into a plain dict via the PDX parser.

    ``replace_path`` is special: HOI4 allows it to appear many times (one folder each),
    so every occurrence is collected into the ``replace_paths`` list rather than the
    later ones clobbering the earlier."""
    root: Block = parse_file(path)
    out: dict = {}
    replace_paths: list[str] = []
    for pair in root.pairs():
        value = pair.value
        if pair.key == "replace_path" and isinstance(value, Scalar):
            replace_paths.append(value.raw)
        elif isinstance(value, Scalar):
            out[pair.key] = value.raw
        elif isinstance(value, Block):  # tags = { ... }
            out[pair.key] = value.array_values()
    if replace_paths:
        out["replace_paths"] = replace_paths
    return out
