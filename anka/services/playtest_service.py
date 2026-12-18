"""Named playsets and isolated test launches of Hearts of Iron IV."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..core.pdx.source import append_statement, pair_key, pairs, replace_span, source_tree
from ..domain.mod import Mod, ModContext
from .country_service import CountryService
from .workspace_paths import atomic_write

_COUNTRY = re.compile(r"[A-Z][A-Z0-9]{2}")


def resolve_playset(workspace: Mod, extras: list[str], installed: list[Mod]) -> list[Mod]:
    """Stable load order: extras first, workspace last unless an add-on needs it."""
    mods = {mod.id: mod for mod in installed}
    mods[workspace.id] = workspace
    requested = list(dict.fromkeys([key for key in extras if key != workspace.id] + [workspace.id]))
    missing = [key for key in requested if key not in mods]
    if missing:
        raise ValueError(f"Remove or reinstall the missing mods: {', '.join(missing)}.")

    selected_by_name, by_name = {}, {}
    for mod in mods.values():
        by_name.setdefault(mod.name, []).append(mod)
    for key in requested:
        mod = mods[key]
        if mod.name in selected_by_name:
            raise ValueError(f'Two enabled mods share the name "{mod.name}". Choose only one copy.')
        selected_by_name[mod.name] = mod

    visiting, visited, ordered = set(), set(), []

    def visit(mod: Mod):
        if mod.id in visited:
            return
        if mod.id in visiting:
            raise ValueError(f'Circular dependency involving "{mod.name}".')
        visiting.add(mod.id)
        for name in dict.fromkeys(mod.dependencies):
            selected = selected_by_name.get(name)
            if selected is None:
                candidates = by_name.get(name, ())
                if not candidates:
                    raise ValueError(f'"{mod.name}" requires the missing mod "{name}".')
                if len(candidates) != 1:
                    raise ValueError(f'"{mod.name}" requires "{name}". Add the intended copy to the playset.')
                selected = candidates[0]
            visit(selected)
        visiting.remove(mod.id)
        visited.add(mod.id)
        ordered.append(mod)

    for key in requested:
        visit(mods[key])
    return ordered


def launch_countries(game: Path, order: list[Mod]) -> dict[str, str]:
    """Use the actual launch layers, including tags defined by extra mods."""
    if not order:
        return {}
    context = ModContext(order[-1], game, order[:-1])
    return {ref.tag: ref.name for ref in CountryService(context).list_tags(include_vanilla=True)
            if _COUNTRY.fullmatch(ref.tag)}


def _data_dir() -> Path:
    user_data = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    return (Path(user_data) if user_data else Path.home() / ".local/share") / "ANKA/playtest"


@dataclass(frozen=True)
class LaunchPlan:
    executable: Path
    user_dir: Path
    arguments: tuple[str, ...]


class PlaytestService:
    def __init__(self, storage: Path | None = None):
        self.storage = (storage or _data_dir()).resolve()
        self.last_plan: LaunchPlan | None = None
        self.process: subprocess.Popen | None = None

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def playsets(self) -> dict[str, list[str]]:
        path = self.storage / "playsets.json"
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Unable to read saved playsets: {path}") from exc
        if not isinstance(payload, dict) or any(
            not isinstance(keys, list) or not all(isinstance(key, str) for key in keys)
            for keys in payload.values()
        ):
            raise ValueError(f"Invalid saved playsets: {path}")
        return payload

    def save_playset(self, name: str, extras: list[str], *, replace=False) -> None:
        name = name.strip()
        if not name or len(name) > 80 or any(ord(char) < 32 for char in name):
            raise ValueError("Enter a playset name between 1 and 80 characters on one line.")
        playsets = self.playsets()
        existing = next((key for key in playsets if key.casefold() == name.casefold()), None)
        if existing is not None:
            if not replace:
                raise FileExistsError(f'A playset named "{existing}" already exists.')
            del playsets[existing]
        playsets[name] = list(dict.fromkeys(extras))
        self._write_playsets(playsets)

    def delete_playset(self, name: str) -> None:
        playsets = self.playsets()
        if name in playsets:
            del playsets[name]
            self._write_playsets(playsets)

    def _write_playsets(self, playsets: dict[str, list[str]]) -> None:
        self.storage.mkdir(parents=True, exist_ok=True)
        atomic_write(self.storage / "playsets.json", data=_json(playsets))

    @staticmethod
    def executable(game: Path) -> Path:
        game = game.resolve()
        names = ("hoi4.exe",) if sys.platform == "win32" else ("run_hoi4", "hoi4")
        for name in names:
            path = game / name
            if path.is_file() and (sys.platform == "win32" or os.access(path, os.X_OK)):
                return path
        raise FileNotFoundError("HOI4 executable not found. In Settings, choose the game installation folder, "
                                "not the Documents folder used for mods.")

    def prepare(self, game: Path, order: list[Mod], *, country: str = "", debug: bool = False,
                local_mods: Path | None = None) -> LaunchPlan:
        exe = self.executable(game)
        if not order:
            raise ValueError("No workspace mod selected.")
        if country and (not _COUNTRY.fullmatch(country) or country not in launch_countries(game, order)):
            raise ValueError(f'"{country}" is not a country tag in the active playset.')
        descriptors = [_launch_descriptor(mod, local_mods) for mod in order]
        dlcs = _disabled_dlcs(local_mods)
        runs = self.storage / "runs"
        for mod in order:
            if runs.resolve().is_relative_to(mod.path.resolve()):
                raise ValueError("The test data folder must be outside the enabled mods.")
        runs.mkdir(parents=True, exist_ok=True)
        # Each run gets its own userdir, so concurrent or previous runs cannot
        # race on dlc_load.json, caches, logs or test saves.
        user_dir = Path(tempfile.mkdtemp(prefix="run_", dir=runs))
        (user_dir / "mod").mkdir()
        enabled = []
        for index, descriptor in enumerate(descriptors, 1):
            rel = f"mod/playset_{index:04d}.mod"
            (user_dir / rel).write_bytes(descriptor)
            enabled.append(rel)
        (user_dir / "dlc_load.json").write_bytes(_json({"disabled_dlcs": dlcs, "enabled_mods": enabled}))
        arguments = [f"-userdir={user_dir.as_posix()}", "-gdpr-compliant"]
        if debug:
            arguments.append("-debug")
        if country:
            arguments.extend((f"-start_tag={country}", "-start_speed=0"))
        return LaunchPlan(exe, user_dir, tuple(arguments))

    def launch(self, game: Path, order: list[Mod], **options) -> LaunchPlan:
        if self.running:
            raise ValueError("A playtest launched from ANKA is still running.")
        plan = self.prepare(game, order, **options)
        self.last_plan = plan
        self.process = subprocess.Popen([str(plan.executable), *plan.arguments], cwd=plan.executable.parent,
                                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)
        return plan


def _json(value) -> bytes:
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def _quoted(value: str) -> str:
    if any(ord(char) < 32 for char in value):
        raise ValueError("A mod path or descriptor value contains a control character.")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _launch_descriptor(mod: Mod, local_mods: Path | None) -> bytes:
    if not mod.path.is_dir():
        raise FileNotFoundError(f'Mod folder missing for "{mod.name}": {mod.path}')
    source = next((path for path in (mod.descriptor_path, mod.path / "descriptor.mod")
                   if path is not None and path.is_file()), None)
    text = source.read_bytes().decode("utf-8-sig") if source else ""
    try:
        root = source_tree(text)
    except Exception as exc:
        raise ValueError(f'Cannot read the descriptor for "{mod.name}": {source}') from exc
    archive = next((str(entry.children[-1]).strip('"') for entry in pairs(root, "archive")), "")
    if archive:
        raw = Path(archive)
        bases = [mod.path, source.parent] if source else [mod.path]
        if local_mods is not None:
            bases.append(local_mods.parent)
        content = next((base / raw for base in bases if (base / raw).is_file()), None)
        if content is None:
            raise FileNotFoundError(f'Archive missing for "{mod.name}": {archive}')
    else:
        # Workshop subscriptions are usually unpacked. Some older downloads
        # consist of a single archive without an external launcher pointer.
        unpacked = any((mod.path / folder).is_dir() for folder in
                       ("common", "events", "gfx", "history", "interface", "localisation", "map", "sound"))
        archives = list(mod.path.glob("*.zip")) if not mod.is_local and not unpacked else []
        content = archives[0] if len(archives) == 1 else mod.path
    for pair in reversed(pairs(root)):
        if pair_key(pair).casefold() in ("path", "archive", "user_dir", "remote_file_id", "name",
                                       "dependencies", "replace_path"):
            text = replace_span(text, pair, "")
    text = append_statement(text, f"name = {_quoted(mod.name)}")
    key = "archive" if content.is_file() else "path"
    text = append_statement(text, f"{key} = {_quoted(content.resolve().as_posix())}")
    if mod.dependencies:
        names = " ".join(_quoted(name) for name in mod.dependencies)
        text = append_statement(text, f"dependencies = {{ {names} }}")
    for relative in mod.replace_paths:
        text = append_statement(text, f"replace_path = {_quoted(relative)}")
    return text.lstrip().encode("utf-8")


def _disabled_dlcs(local_mods: Path | None) -> list[str]:
    if local_mods is None:
        return []
    try:
        real = json.loads((local_mods.parent / "dlc_load.json").read_text(encoding="utf-8-sig"))
        disabled = real.get("disabled_dlcs", [])
        if isinstance(disabled, list):
            return [entry for entry in disabled if isinstance(entry, str)]
    except (OSError, ValueError, AttributeError):
        pass
    return []
