"""Bookmark rosters, dates, artwork and startup GUI layout (copy-on-write)."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from io import BytesIO
from itertools import count
from pathlib import Path

from lark import Tree

from ..core.guirender.layout import parse_dim
from ..core.images.converter import ImageConverter
from ..core.pdx import Block, parse_file
from ..core.pdx.source import pair_key, pairs, source_tree
from .country_service import CountryService
from .mechanics_service import DefinitionFile, MechanicsService
from .workspace_paths import atomic_write, safe_path

GUI_FILE = "interface/frontendgamesetupview.gui"
COUNTRY_WINDOW = "gamesetup_interesting_countries_window"
SCENARIO_WINDOW = "gamesetup_scenario_window"
_TAG = re.compile(r"(?:[A-Z0-9]{3}|---)")
_DATE = re.compile(r"([0-9]{1,4})\.([0-9]{1,2})\.([0-9]{1,2})(?:\.([0-9]{1,2}))?")
_TOKEN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")
_SCENE_ART = {
    "countries": (COUNTRY_WINDOW, "single_player_country_bg", "GFX_country_selection_bg"),
    "dates": (SCENARIO_WINDOW, "single_player_date_bg", "GFX_select_date_bg"),
}


def date_parts(value: str) -> tuple[int, int, int, int]:
    match = _DATE.fullmatch(value.strip())
    if not match:
        raise ValueError("Use YYYY.MM.DD.HH, for example 1936.1.1.12.")
    year, month, day = (int(part) for part in match.groups()[:3])
    hour = int(match[4] or 1)
    try:
        date(year, month, day)
    except ValueError as exc:
        raise ValueError(f"Invalid start date: {exc}.") from exc
    if year < 2 or not 0 <= hour <= 23:
        raise ValueError("The year must be at least 2 and the hour must be 0–23.")
    return year, month, day, hour


def normalize_date(value: str) -> str:
    return ".".join(str(part) for part in date_parts(value))


@dataclass(frozen=True)
class StartupCountry:
    tag: str
    ideology: str
    minor: bool
    portrait_override: str = ""


@dataclass(frozen=True)
class Bookmark:
    file: DefinitionFile
    index: int
    name: str
    date: str
    picture: str
    default_country: str
    is_default: bool
    countries: tuple[StartupCountry, ...]

    @property
    def address(self) -> tuple[str, int]:
        return self.file.relative, self.index


@dataclass(frozen=True)
class GridSpec:
    label: str
    window: str
    container: str
    grid: str
    template: str
    sprite: str
    fallback: tuple[int, int, int, int, int, int, int, int]


# Fallbacks follow the installed front end. Used for preview only; they are
# never written in place of a missing game/mod GUI.
GRID_SPECS = {
    "major": GridSpec("Major countries", COUNTRY_WINDOW, "countries", "countries_grid",
                      "country_entry", "GFX_country_selection_entry",
                      (15, 41, 150, 0, 145, 270, 0, 1)),
    "medium": GridSpec("Minor countries (medium)", COUNTRY_WINDOW, "countries_medium", "countries_grid",
                       "country_entry_medium", "GFX_country_selection_minor_entry",
                       (15, 352, 150, 0, 138, 97, 8, 1)),
    "mini": GridSpec("Minor countries (compact)", COUNTRY_WINDOW, "countries_mini", "countries_grid",
                     "country_entry_mini", "GFX_mini_country_selector",
                     (11, 360, 52, 38, 59, 44, 23, 2)),
    "dates": GridSpec("Start date cards", SCENARIO_WINDOW, "bookmarks", "bookmarks_grid",
                      "bookmark_entry", "GFX_bookmark_entry_bg",
                      (43, 55, 260, 0, 232, 211, 0, 1)),
}


@dataclass(frozen=True)
class StartupGrid:
    key: str
    parent_x: int
    parent_y: int
    x: int
    y: int
    step_x: int
    step_y: int
    width: int
    height: int
    columns: int
    rows: int
    available_width: int
    format: str
    sprite: str
    editable: bool

    def slots(self, count: int) -> list[tuple[int, int]]:
        step_x = self.step_x or self.width
        step_y = self.step_y or self.height
        columns = self.columns or max(1, self.available_width // step_x)
        rows = self.rows or max(1, (count + columns - 1) // columns)
        positions = []
        fmt = self.format.upper()
        for i in range(min(count, rows * columns)):
            if fmt in ("DOWN", "LOWER_LEFT", "LOWER_RIGHT"):
                column, row = divmod(i, rows)
            else:
                row, column = divmod(i, columns)
            if fmt in ("RIGHT", "UPPER_RIGHT", "LOWER_RIGHT"):
                column = columns - 1 - column
            positions.append((self.parent_x + self.x + column * step_x,
                              self.parent_y + self.y + row * step_y))
        return positions


@dataclass(frozen=True)
class StartupLayout:
    source: Path | None
    country_size: tuple[int, int]
    scenario_size: tuple[int, int]
    grids: dict[str, StartupGrid]
    country_background: str = "GFX_country_selection_bg"
    scenario_background: str = "GFX_select_date_bg"


TIMELINE_FIELDS = {
    "NGame.START_DATE": ("Engine start", "1936.1.1.12"),
    "NGame.END_DATE": ("Engine end", "1949.1.1.1"),
    "NDiplomacy.TENSION_TIME_SCALE_START_DATE": ("Tension scaling starts", "1936.1.1.12"),
}
_TIMELINE_FILE = "common/defines/zzzz_start_dates.lua"


class StartupService:
    def __init__(self, context):
        self.context = context
        self.mechanics = MechanicsService(context, "bookmarks")
        self.countries = CountryService(context)

    def country_catalog(self) -> dict[str, str]:
        return {ref.tag: ref.name for ref in self.countries.list_tags(include_vanilla=True)
                if _TAG.fullmatch(ref.tag)}

    def bookmarks(self) -> list[Bookmark]:
        result = []
        for ref in sorted(self.mechanics.files(True), key=lambda r: r.relative):
            try:
                root = parse_file(ref.path)
            except Exception:
                continue
            index = 0
            for wrapper in root.get_all_ci("bookmarks"):
                if not isinstance(wrapper, Block):
                    continue
                for block in wrapper.get_all_ci("bookmark"):
                    if not isinstance(block, Block):
                        continue
                    entries = {}
                    for pair in block.pairs():
                        tag = pair.key.upper()
                        if isinstance(pair.value, Block) and _TAG.fullmatch(tag):
                            # The engine chooses a DLC/trigger variant. The editor
                            # shows one card per tag, using the first definition.
                            entries.setdefault(tag, StartupCountry(
                                tag, pair.value.get_scalar_ci("ideology", ""),
                                pair.value.get_scalar_ci("minor", "no").lower() == "yes",
                                pair.value.get_scalar_ci("override_leader_portrait", "")))
                    result.append(Bookmark(
                        ref, index, block.get_scalar_ci("name", ""), block.get_scalar_ci("date", ""),
                        block.get_scalar_ci("picture", ""), block.get_scalar_ci("default_country", ""),
                        block.get_scalar_ci("default", "no").lower() == "yes", tuple(entries.values())))
                    index += 1

        def chronology(bookmark):
            try:
                return date_parts(bookmark.date)
            except ValueError:
                return (10_000, 1, 1, 0)

        return sorted(result, key=chronology)

    def portraits(self) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
        """Best-effort leader artwork without running bookmark conditions or history."""
        from .character_service import CharacterService
        from .ideology_service import IdeologyService

        shared = self.context.characters
        characters = shared if shared.indexed else CharacterService(self.context)
        groups = {sub.casefold(): group.casefold()
                  for group, sub in IdeologyService(self.context).list_types()}
        models = sorted(characters.all_characters(),
                        key=lambda model: (not model.in_mod, model.char_id))
        by_id, by_country = {}, {}
        for model in models:
            sprite = model.portraits.get("civilian", {}).get("large")
            if not sprite:
                sprite = next((sizes["large"] for sizes in model.portraits.values() if "large" in sizes), "")
            if not sprite:
                continue
            by_id[model.char_id] = sprite
            if model.raw is None:
                continue
            for role in model.raw.get_all_ci("country_leader"):
                if isinstance(role, Block):
                    ideology = role.get_scalar_ci("ideology", "").casefold()
                    for tag in model.recruited_by or [model.tag]:
                        by_country.setdefault((tag, groups.get(ideology, ideology)), sprite)
                        by_country.setdefault((tag, ""), sprite)
        return by_id, by_country

    def _bookmark_source(self, bookmark: Bookmark):
        ref = next((r for r in self.mechanics.files(True) if r.relative == bookmark.file.relative), None)
        if ref is None:
            raise FileNotFoundError(bookmark.file.relative)
        text = ref.path.read_bytes().decode("utf-8")
        root = source_tree(text)
        definitions = [node for wrapper in _blocks(root, "bookmarks")
                       for node in _blocks(wrapper, "bookmark")]
        if bookmark.index >= len(definitions):
            raise ValueError("This bookmark changed on disk. Reopen the preview.")
        node = definitions[bookmark.index]
        if _scalar(node, "name") != bookmark.name:
            raise ValueError("This bookmark changed on disk. Reopen the preview.")
        return ref.path, text, node

    def set_date(self, bookmark: Bookmark, value: str) -> Path | None:
        value = normalize_date(value)
        source, text, node = self._bookmark_source(bookmark)
        updated = _apply(text, _fields(text, node, {"date": value}))
        return self._write_pd(source, bookmark.file.relative, text, updated)

    def set_default_country(self, bookmark: Bookmark, tag: str) -> Path | None:
        source, text, node = self._bookmark_source(bookmark)
        if tag == "---" or not any(pair_key(p).upper() == tag for p in pairs(node)):
            raise ValueError("Select a featured country.")
        value = f'"{tag}"'
        updated = _apply(text, _fields(text, node, {"default_country": value}))
        return self._write_pd(source, bookmark.file.relative, text, updated)

    def reorder(self, bookmark: Bookmark, tag: str, before: str, *, after=False) -> Path | None:
        if tag == before or "---" in (tag, before):
            return None
        entries = {entry.tag: entry for entry in bookmark.countries}
        if tag not in entries or before not in entries:
            raise ValueError("Select two featured countries.")
        if entries[tag].minor != entries[before].minor:
            raise ValueError("Countries can only be reordered within the same row type.")
        return self.move_country(bookmark, tag, minor=entries[tag].minor, target=before, after=after)

    def move_country(self, bookmark: Bookmark, tag: str, *, minor: bool,
                     target: str | None = None, after=False) -> Path | None:
        """Move a featured country before/after a slot, or append it to a grid."""
        groups = [[c.tag for c in bookmark.countries if c.minor == kind and c.tag != "---"]
                  for kind in (False, True)]
        if not any(tag in group for group in groups):
            raise ValueError("Select a featured country.")
        if target == tag:
            return None
        for group in groups:
            if tag in group:
                group.remove(tag)
        destination = groups[int(minor)]
        if target is not None and target not in destination:
            raise ValueError("That country is not in the destination grid.")
        index = len(destination) if target is None else destination.index(target) + int(after)
        destination.insert(index, tag)
        return self.save_countries(bookmark, *groups)

    def save_countries(self, bookmark: Bookmark, major: list[str], minor: list[str]) -> Path | None:
        """Save ordered lists while retaining every variant of each kept tag."""
        desired = [major, minor]
        all_tags = [tag for group in desired for tag in group]
        if any(tag == "---" or not _TAG.fullmatch(tag) for tag in all_tags):
            raise ValueError("Choose valid country tags. The Other countries entry is managed separately.")
        if len(all_tags) != len(set(all_tags)):
            raise ValueError("A country can appear in only one list.")
        source, text, node = self._bookmark_source(bookmark)
        by_tag = {}
        for pair in pairs(node):
            tag = pair_key(pair).upper()
            if tag != "---" and _TAG.fullmatch(tag) and _block(pair) is not None:
                by_tag.setdefault(tag, []).append(pair)
        # Don't silently remove entries added by another editor since loading the preview.
        original = [(tag, _is_minor(variants[0])) for tag, variants in by_tag.items()]
        if original != [(c.tag, c.minor) for c in bookmark.countries if c.tag != "---"]:
            raise ValueError("The featured countries changed on disk. Reopen the preview.")
        new_tags = set(all_tags) - by_tag.keys()
        if new_tags:
            unknown = new_tags - self.country_catalog().keys()
            if unknown:
                raise ValueError(f"Undefined country tags: {', '.join(sorted(unknown))}. Create them in Countries first.")
        old_groups = [[tag for tag, is_minor in original if is_minor == kind] for kind in (False, True)]
        if desired == old_groups:
            return None

        edits, additions = [], []
        for kind, (old, new) in enumerate(zip(old_groups, desired)):
            if old == new:
                continue
            originals = sorted((pair for tag in old for pair in by_tag[tag]),
                               key=lambda pair: pair.meta.start_pos)
            replacements = []
            for tag in new:
                if tag not in by_tag:
                    ideology = self.countries.bookmark_ideology(tag, _scalar(node, "date"))
                    fields = ["minor = yes"] if kind else []
                    if _TOKEN.fullmatch(ideology):
                        fields.append(f"ideology = {ideology}")
                    replacements.append(f'"{tag}" = {{ {" ".join(fields)} }}')
                    continue
                # Only normalize the minor flag when explicitly moving between
                # groups; otherwise preserve differences between DLC variants.
                change_type = tag not in old
                for pair in by_tag[tag]:
                    start, end, _ = _span(pair, "")
                    raw = text[start:end]
                    if change_type:
                        changed = _fields(text, _block(pair), {"minor": "yes" if kind else None})
                        raw = _apply(raw, [(lo - start, hi - start, val) for lo, hi, val in changed])
                    replacements.append(raw)
            if originals:
                edits += _replace_entries(text, originals, replacements)
            else:
                additions.extend(replacements)

        # The vanilla front end otherwise prioritizes unplayed content over script order.
        fields = {"sort_unplayed_first": "no"} if _scalar(node, "sort_unplayed_first").lower() != "no" else {}
        current_default = _scalar(node, "default_country")
        if current_default and current_default.upper() not in all_tags:
            fields["default_country"] = f'"{all_tags[0]}"' if all_tags else None
        edits += _fields(text, node, fields, statements=additions)
        return self._write_pd(source, bookmark.file.relative, text, _apply(text, edits))

    def save_art(self, target: str, *, sprite: str = "", image: Path | None = None,
                 bookmark: Bookmark | None = None) -> Path | None:
        """Set a scene background or a bookmark's illustration; optionally import DDS artwork."""
        if target == "picture":
            if bookmark is None:
                raise ValueError("Select a bookmark first.")
            source, text, node = self._bookmark_source(bookmark)
            rel, field = bookmark.file.relative, "picture"
            current, size = _scalar(node, field), (180, 104)
        elif target in _SCENE_ART:
            layout = self.layout()
            if layout.source is None:
                raise ValueError("The game setup GUI is missing or unreadable.")
            window, bg_name, _ = _SCENE_ART[target]
            source, rel = layout.source, GUI_FILE
            text = source.read_bytes().decode("utf-8")
            gui = _blocks(source_tree(text), "guiTypes")
            node = _named_node(gui[0], window) if gui else None
            if node is None:
                raise ValueError("The selected screen is missing from frontendgamesetupview.gui.")
            background = next(iter(_blocks(node, "background")), None)
            field = "quadTextureSprite"
            if background is not None and not pairs(background, field) and pairs(background, "spriteType"):
                field = "spriteType"
            current = _scalar(background, field) if background is not None else ""
            size = layout.country_size if target == "countries" else layout.scenario_size
        else:
            raise ValueError("Unknown startup artwork target.")

        resolver = self.context.sprites
        assets = None
        if image is not None:
            assets = self._prepare_art(target, image, size)
            sprite = assets[0]
        else:
            sprite = sprite.strip()
            if sprite == current:
                return None
            if not _TOKEN.fullmatch(sprite) or resolver.resolve(sprite) is None:
                raise ValueError("Choose an existing sprite or import an image.")
        value = f'"{sprite}"'
        if target == "picture":
            edits = _fields(text, node, {field: value})
        elif background is None:
            edits = _fields(text, node, {"background": f'{{ name = "{bg_name}" {field} = {value} }}'})
        else:
            edits = _fields(text, background, {field: value})
        updated = _apply(text, edits)
        if assets is None:
            return self._write_pd(source, rel, text, updated)

        name, texture, definition, dds, gfx = assets
        created = []
        try:
            for path, data in ((texture, dds), (definition, gfx)):
                if path.exists():
                    raise FileExistsError(f"Startup artwork already exists: {path.name}")
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write(path, data=data)
                created.append(path)
            written = self._write_pd(source, rel, text, updated)
        except Exception:
            for path in reversed(created):
                path.unlink(missing_ok=True)
            raise
        resolver.add(name, texture, relative=texture.relative_to(self.context.mod.path.resolve()).as_posix())
        return written

    def _prepare_art(self, target, image, size):
        from PIL import Image, ImageOps

        label = {"countries": "country_background", "dates": "date_background", "picture": "bookmark_art"}[target]
        root = self.context.mod.path.resolve()
        sprites = {name.casefold() for name in self.context.sprites.names()}
        for i in count(1):
            stem = f"startup_{label}" + (f"_{i}" if i > 1 else "")
            name = f"GFX_{stem}"
            gfx_rel, dds_rel = f"interface/{stem}.gfx", f"gfx/interface/{stem}.dds"
            if name.casefold() in sprites or any(
                self.context.generated_rel(rel, unique=True) != rel for rel in (gfx_rel, dds_rel)
            ):
                continue
            texture, definition = (safe_path(root, rel) for rel in (dds_rel, gfx_rel))
            break
        converted = ImageOps.fit(ImageConverter.load(image), size, Image.Resampling.LANCZOS)
        out = BytesIO()
        converted.save(out, format="DDS")
        gfx = f'spriteTypes = {{\n\tspriteType = {{ name = "{name}" texturefile = "{dds_rel}" }}\n}}\n'
        return name, texture, definition, out.getvalue(), gfx.encode("utf-8")

    def _gui_source(self) -> Path | None:
        return next((root / GUI_FILE for root in self.context.search_roots(GUI_FILE)
                     if (root / GUI_FILE).is_file()), None)

    def layout(self) -> StartupLayout:
        source = self._gui_source()
        try:
            root = parse_file(source) if source else Block()
        except Exception:
            root, source = Block(), None
        gui = root.get_block_ci("guiTypes") or Block()
        country = _named(gui, COUNTRY_WINDOW)
        scenario = _named(gui, SCENARIO_WINDOW)
        country_size = _window_size(country, (1225, 717))
        scenario_size = _window_size(scenario, (579, 512))
        grids = {}
        for key, spec in GRID_SPECS.items():
            px, py, sw, sh, width, height, columns, rows = spec.fallback
            win, screen_size = ((scenario, scenario_size) if key == "dates" else
                                (country, country_size))
            group = _named(win, spec.container)
            grid = _named(group, spec.grid)
            template = _named(gui, spec.template)
            px, py = _xy(group, "position", screen_size, (px, py))
            x, y = _xy(grid, "position", screen_size, (0, 0))
            available, group_h = _xy(group, "size", screen_size, screen_size)
            if available <= 0:
                available += screen_size[0]
            sw, sh = _xy(grid, "slotsize", (available, group_h), (sw, sh))
            columns = _int(grid.get_scalar_ci("max_slots_horizontal"), 0 if grid.items else columns)
            rows = _int(grid.get_scalar_ci("max_slots_vertical"), 0 if grid.items else rows)
            background = next((b for p in template.pairs() if isinstance((b := p.value), Block)
                               and (p.key.lower() == "background" or
                                    b.get_scalar_ci("name", "").lower() == "country")), Block())
            sprite = (background.get_scalar_ci("quadTextureSprite")
                      or background.get_scalar_ci("spriteType") or spec.sprite)
            width, height = _xy(template, "size", screen_size, (width, height))
            fmt = grid.get_scalar_ci("format", "UPPER_LEFT")
            editable = source is not None and bool(grid.items) and bool(template.items)
            grids[key] = StartupGrid(key, px, py, x, y, max(0, sw), max(0, sh),
                                     max(1, width), max(1, height), max(0, columns), max(0, rows),
                                     max(1, available), fmt, sprite, editable)
        return StartupLayout(source, country_size, scenario_size, grids,
                             _background(country, _SCENE_ART["countries"][2]),
                             _background(scenario, _SCENE_ART["dates"][2]))

    def set_layout(self, key: str, *, x: int, y: int, step_x: int, step_y: int,
                   columns: int, rows: int, scale: float = 1) -> Path | None:
        spec = GRID_SPECS[key]
        layout = self.layout()
        config = layout.grids[key]
        if layout.source is None or not config.editable:
            raise ValueError("The selected layout is missing from frontendgamesetupview.gui.")
        if not (-8192 <= x <= 8192 and -8192 <= y <= 8192 and
                1 <= step_x <= 4096 and 0 <= step_y <= 4096 and
                0 <= columns <= 100 and 0 <= rows <= 100 and 0.25 <= scale <= 4):
            raise ValueError("Invalid layout: check position, spacing, rows, columns or scale (25–400%).")
        text = layout.source.read_bytes().decode("utf-8")
        gui = _blocks(source_tree(text), "guiTypes")[0]
        group = _named_node(_named_node(gui, spec.window), spec.container)
        grid = _named_node(group, spec.grid)
        entry = _named_node(gui, spec.template)
        edits = []
        if (x, y) != (config.x, config.y):
            edits += _vector(text, grid, "position", x, y, ("x", "y"))
        if rows != 1 and rows != config.rows and step_y == 0:
            step_y = round(config.height * scale)
        if (step_x, step_y) != (config.step_x, config.step_y):
            edits += _vector(text, grid, "slotsize", step_x, step_y, ("width", "height"))
        limits = {field: str(new) if new else None for field, new, old in
                  (("max_slots_horizontal", columns, config.columns),
                   ("max_slots_vertical", rows, config.rows)) if new != old}
        edits += _fields(text, grid, limits)
        if scale != 1:
            # One shared entry template per category; resizing a single country
            # is not supported by the engine. Scale the template and its visuals.
            edits += _vector(text, entry, "size", round(config.width * scale),
                             round(config.height * scale), ("width", "height"))
            edits += _scale_children(text, entry, scale)
        return self._write_pd(layout.source, GUI_FILE, text, _apply(text, edits))

    def _write_pd(self, source: Path, relative: str, original: str, text: str) -> Path | None:
        if text == original:
            return None
        source_tree(text)  # reject a bad edit before overwriting any file
        target = safe_path(self.context.mod.path.resolve(), relative)
        # Refuse to replace a new mod override that appeared since reading.
        if target.exists() and source.resolve() != target.resolve():
            raise FileExistsError(f"An override already exists at {relative}. Reopen the preview.")
        if source.read_bytes() != original.encode("utf-8"):
            raise OSError(f"{relative} changed on disk. Reopen the preview.")
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(target, data=text.encode("utf-8"))
        return target

    def timeline(self) -> dict[str, str]:
        result = {field: default for field, (_, default) in TIMELINE_FIELDS.items()}
        files = {}
        for root in self.context.override_roots("common/defines"):
            for path in (root / "common/defines").glob("*.lua"):
                files[path.name.casefold()] = path
        for path in sorted(files.values(), key=lambda p: p.name):
            try:
                text = path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            for field in TIMELINE_FIELDS:
                pattern = _define_pattern(field, base=path.name.casefold() == "00_defines.lua")
                for match in pattern.finditer(text):
                    result[field] = match["date"]
        return result

    def earliest_date(self) -> str:
        for bookmark in self.bookmarks():
            try:
                return normalize_date(bookmark.date)
            except ValueError:
                continue
        return ""

    def save_timeline(self, values: dict[str, str]) -> Path | None:
        if set(values) != TIMELINE_FIELDS.keys():
            raise ValueError("Provide all three timeline dates.")
        values = {key: normalize_date(value) for key, value in values.items()}
        start, end = (date_parts(values[f"NGame.{key}"]) for key in ("START_DATE", "END_DATE"))
        if end <= start:
            raise ValueError("Engine end must be after engine start.")
        current = self.timeline()
        for bookmark in self.bookmarks():
            try:
                parts = date_parts(bookmark.date)
            except ValueError:
                continue
            if not start <= parts < end:
                raise ValueError(f"{bookmark.name or bookmark.file.path.stem} ({bookmark.date}) "
                                 "must be inside the engine timeline.")
        path = safe_path(self.context.mod.path.resolve(), self.context.generated_rel(_TIMELINE_FILE))
        text = path.read_bytes().decode("utf-8") if path.exists() else ""
        updated = text
        for field, value in values.items():
            try:
                unchanged = date_parts(current[field]) == date_parts(value)
            except ValueError:
                unchanged = False
            if unchanged:
                continue
            pattern = _define_pattern(field)
            if pattern.search(updated):
                updated = pattern.sub(lambda m: m["prefix"] + value + m["quote"], updated)
            else:
                newline = "\r\n" if "\r\n" in updated else "\n"
                updated += ("" if not updated or updated.endswith("\n") else newline)
                updated += f'NDefines.{field} = "{value}"{newline}'
        if text == updated:
            return None
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(path, data=updated.encode("utf-8"))
        return path


def _define_pattern(field, *, base=False):
    key = re.escape(field)
    if base:
        key = f"(?:NDefines\\.{key}|{re.escape(field.split('.')[-1])})"
    else:
        key = f"NDefines\\.{key}"
    return re.compile(rf"""(?m)^(?P<prefix>[ \t]*{key}[ \t]*=[ \t]*(?P<quote>['"]))"""
                      r"""(?P<date>[0-9.]+)(?P=quote)""")


def _block(pair):
    value = pair.children[-1]
    return value if isinstance(value, Tree) and value.data == "block" else None


def _blocks(parent, key=None):
    return [block for p in pairs(parent, key) if (block := _block(p)) is not None]


def _scalar(parent, key):
    found = pairs(parent, key)
    return str(found[0].children[-1]).strip('"') if found and _block(found[0]) is None else ""


def _named_node(parent, name):
    return next((block for block in _blocks(parent)
                 if _scalar(block, "name").casefold() == name.casefold()), None) if parent is not None else None


def _named(parent, name):
    return next((p.value for p in parent.pairs() if isinstance(p.value, Block)
                 and p.value.get_scalar_ci("name", "").casefold() == name.casefold()), Block())


def _background(node, default):
    background = node.get_block_ci("background") or Block()
    return background.get_scalar_ci("quadTextureSprite") or background.get_scalar_ci("spriteType") or default


def _int(value, fallback):
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def _xy(block, key, parent, fallback):
    child = block.get_block_ci(key) or Block()
    values = (child.get_scalar_ci("x") or child.get_scalar_ci("width", ""),
              child.get_scalar_ci("y") or child.get_scalar_ci("height", ""))
    return tuple(f if (n := parse_dim(v, size)) is None else round(n)
                 for v, size, f in zip(values, parent, fallback))


def _window_size(block, fallback):
    w, h = _xy(block, "size", fallback, fallback)
    return tuple(max(1, min(n, 8192)) for n in (w, h))


def _fields(text, node, fields, *, statements=()):
    edits, added = [], list(statements)
    for key, value in fields.items():
        matching = pairs(node, key)
        if value is None:
            edits.extend(_span(p, "") for p in matching)
        elif matching:
            edits.extend(_span(p.children[-1], value) for p in matching)
        else:
            added.append(f"{key} = {value}")
    if added:
        nl = "\r\n" if "\r\n" in text else "\n"
        start = text.rfind("\n", 0, node.meta.start_pos) + 1
        indent = re.match(r"[ \t]*", text[start:])[0]
        close = node.meta.end_pos - 1
        edits.append((close, close, nl + "".join(indent + "\t" + s + nl for s in added) + indent))
    return edits


def _is_minor(pair):
    return _scalar(_block(pair), "minor").lower() == "yes"


def _replace_entries(text, originals, replacements):
    """Use the original group slots and leave unrelated pairs and comments in place."""
    nl = "\r\n" if "\r\n" in text else "\n"
    edits = []
    last = len(originals) - 1
    for index, pair in enumerate(originals):
        lo, hi, _ = _span(pair, "")
        line_start = text.rfind("\n", 0, lo) + 1
        line_end = text.find("\n", hi)
        before = text[line_start:lo]
        if index == last and index < len(replacements):
            indent = re.match(r"[ \t]*", before)[0]
            value = (nl + indent).join(replacements[index:])
        elif index < len(replacements):
            value = replacements[index]
        else:
            value = ""
            if line_end != -1 and not before.strip() and not text[hi:line_end].strip():
                lo, hi = line_start, line_end + 1
        edits.append((lo, hi, value))
    return edits


def _span(node, replacement):
    position = node.meta if isinstance(node, Tree) else node
    return position.start_pos, position.end_pos, replacement


def _apply(text, edits):
    for lo, hi, value in sorted(edits, key=lambda edit: edit[:2], reverse=True):
        text = text[:lo] + value + text[hi:]
    return text


def _vector(text, node, field, a, b, names):
    children = _blocks(node, field)
    if not children:
        value = f"{{ {names[0]} = {a} {names[1]} = {b} }}"
        return _fields(text, node, {field: value})
    child = children[0]
    x = "x" if pairs(child, "x") else names[0]
    y = "y" if pairs(child, "y") else names[1]
    return _fields(text, child, {x: str(a), y: str(b)})


def _scale_children(text, node, factor):
    edits = []
    for pair in pairs(node):
        child = _block(pair)
        if child is None or not _scalar(child, "name"):
            continue
        for field in ("position", "size"):
            for vector in _blocks(child, field):
                for component in ("x", "y", "width", "height"):
                    raw = _scalar(vector, component)
                    if raw and (n := parse_dim(raw, 0)) is not None and "%" not in raw:
                        edits += _fields(text, vector, {component: str(round(n * factor))})
        kind = pair_key(pair).casefold()
        if kind in ("buttontype", "icontype"):
            old = parse_dim(_scalar(child, "scale") or "1", 1) or 1
            edits += _fields(text, child, {"scale": f"{old * factor:.6g}"})
        if kind == "instanttextboxtype":
            for field in ("maxWidth", "maxHeight"):
                old = parse_dim(_scalar(child, field), 1)
                if old is not None:
                    edits += _fields(text, child, {field: str(round(old * factor))})
        edits += _scale_children(text, child, factor)
    return edits
