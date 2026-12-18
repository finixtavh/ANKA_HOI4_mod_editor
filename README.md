# ANKA — Hearts of Iron IV Mod Editor

ANKA is a free, open-source desktop editor for **Hearts of Iron IV** mods. It replaces
hand-editing Paradox script files with visual editors: draw focus trees on a canvas,
paint provinces directly on the map, generate states automatically, and let ANKA keep
ids, localisation keys and cross-references consistent for you.

Works on top of your existing mod folder — ANKA reads the base game plus your mod
(and its dependencies) with the same override rules HOI4 uses, and only ever writes
into the mod.

New files use names such as `events.txt` and `technologies.gfx`, with a numeric
suffix if the name would override a game or dependency file. Existing files
are not renamed.

## Features

- **Countries** — tags, colors, flags (auto-converted to every required TGA size),
  names per ideology and language, territory, politics, starting technologies and
  recruited characters. **Diplomacy** edits starting subjects, autonomy levels,
  Balance of Power assignments, convoys, the train buffer, and starting fuel.
- **Autonomy States and Balance of Power** — layered definition editors with
  templates, script validation, an interactive preview for power ranges, and
  copy-on-write support for vanilla and dependencies. Also edit **Static
  Modifiers**, **Game Rules**, and **Bookmarks**.
- **Bookmarks → Startup Preview** — use **Edit featured countries…** to search
  vanilla, dependency, and mod tags and choose which appear as major or minor
  cards in each bookmark. Drag cards within or between the grids to place them.
  **Arrange layout** moves grids and resizes their shared card templates; HOI4
  does not provide free coordinates for each country. **Backgrounds & artwork…**
  assigns an existing sprite or imports an image for either screen's background
  or a bookmark's illustration. Edit bookmark dates and engine timeline limits
  without rewriting country or state history.
- **File Manager** — browse and organize the active mod, preview DDS, TGA and
  common image formats, and copy files into a folder by dropping them on its row.
  Use **Import files…** if native drag and drop is unavailable.
- **National focuses** — visual focus-tree canvas with drag & drop, prerequisites /
  mutually-exclusive links, templates (chains, branches, grids), icon gallery and
  custom icon import, live validation.
- **Map** — province bitmap editor (brush / fill / picker with undo-redo), state
  inspector (owner, cores, claims, victory points, buildings, resources), automatic
  state & province generation with organic borders, heightmap editor (raise / lower /
  level / smooth brushes, regenerates `world_normal.bmp`), visual terrain painting
  with the `terrain.bmp` palette, strategic regions, supply areas, straits & canals,
  map validation.
- **Events, decisions, ideas, on_actions, dynamic modifiers, scripted localisation** —
  form-based editors with a visual script editor (catalog of effects / triggers /
  modifiers with inline documentation) and raw-text mode with syntax checking.
- **Characters & traits** — leaders, advisors, generals; skills, portraits, traits.
- **Technologies** — tech-tree canvas incl. custom research folders (generates the
  `.gui` layout), sub-technology slots, doctrines, equipment editor, and
  **Technology Sharing** groups.
- **Order of battle (OOB)** — division templates on a 5×5 grid, deployed divisions,
  division name groups.
- **GUI / interface** — WYSIWYG `.gui` window designer, sprite (`.gfx`) manager with
  image import & resize to standard HOI4 sizes, scripted GUIs.
- **Workspace** — grouped, searchable navigation; editable mod and supported HOI4
  versions in **General**; autosave, workspace undo/redo, and persistent named
  checkpoints. New workspace controls are in English.
- **Playtest Launcher** — at the bottom of the workspace sidebar. Combine
  installed local and Workshop mods into named playsets, reorder the extras,
  and see required dependencies in the resolved load order. **Save & launch**
  writes pending edits before starting HOI4 with the workspace mod included.
  Use **Countries → General → Play as this country…** to preselect a playable tag.

**Recommended Icons** opens a gallery filtered for the active field. For example,
technology and research-tab fields recommend research artwork from the installed
game, DLC and mod layers. **All Sprites** removes the filter. Search covers the
whole catalog by sprite name or texture path, not only the current thumbnail page.
Large editor lists paint rows in batches without limiting search results to rows
that have already appeared.

### Saving and restoring

**Save now** (`Ctrl+S`) flushes the active editor; ANKA also tries to save pending
valid edits every 30 seconds and when leaving an editor. The workspace keeps the
last 50 saved states, including imports, deletions, empty folders and descriptor
changes. Quick batches of edits can share one state. Use `Ctrl+Z`/`Ctrl+Y` or the
toolbar to undo/redo saved states. Text drafts and editors with their own undo
stack (e.g. the map) use their local shortcuts first.

In **Checkpoints**, name a snapshot before a large change and restore it later,
even after quitting ANKA. Restoring a checkpoint may remove files added since it
was taken; the restore is itself undoable. History is stored separately from the
mod under `%LOCALAPPDATA%\ANKA\workspaces` on Windows (or under
`$XDG_DATA_HOME/ANKA/workspaces`, default `~/.local/share`, on Linux). It does not
back up the base game, dependencies, version-control metadata, or linked files.

### Playtesting

Choose **Main menu** to pick a scenario in HOI4, or **Start as country** to skip
it using HOI4's automatic start scenario. That mode cannot choose a different
bookmark, and the country must exist at the automatic start. The launcher uses
your configured HOI4 installation (keep Steam running if the install requires
it). ANKA playsets are separate from Paradox Launcher playsets: ANKA does not
rewrite its mod selection, saves or database. Each run has a separate test
folder with launch descriptors, saves and logs, available through **Open test
folder**. The game reads the enabled mods from their current folders, not
from copied snapshots.

## Download

Grab the latest Windows build (`ANKA.exe`, single file, no install) from the
[Releases](https://github.com/Veselator/ANKA_HOI4_mod_editor/releases) page, or run
from source (below). On first start, point ANKA at your HOI4 install folder and your
`Documents/Paradox Interactive/Hearts of Iron IV/mod` folder.

> Note: to create a *new* mod, create it once in the Paradox launcher first — then it
> appears in ANKA's mod list.

## Running from source

Requires **Python 3.12+** with Tkinter (included in the standard Windows installer).

```bash
git clone https://github.com/Veselator/ANKA_HOI4_mod_editor.git
cd ANKA_HOI4_mod_editor
python -m venv .venv
.venv\Scripts\activate          # Windows
pip install -r requirements.txt
python main.py
```

Run the workspace regression tests with `python -m unittest discover -s tests -v`.

### Dependencies

| Library | Used for |
|---|---|
| [Pillow](https://pypi.org/project/Pillow/) ≥ 10.3 | image processing, native TGA / DDS read & write |
| [lark](https://pypi.org/project/lark/) ≥ 1.1 | Paradox-script (PDX) grammar parsing |
| [numpy](https://pypi.org/project/numpy/) ≥ 1.26 | map editor: province / heightmap bitmap processing |
| [tkinterdnd2](https://pypi.org/project/tkinterdnd2/) ≥ 0.4 | OS-native drag & drop (*optional* — file dialogs still work without it) |

## Tech overview

- Pure Python + Tkinter desktop app, layered architecture (UI → services →
  core/domain); each editor is a plugin (`EditorModule`) registered in a registry.
- Own Paradox-script parser/serializer (lark grammar) that preserves formatting and
  comments of untouched code; `.yml` localisation reader/writer with per-language
  catalogs.
- Map tooling is numpy end-to-end (the vanilla map is 11.5 M pixels): province bitmap,
  heightmap and terrain layers render asynchronously, edits are undoable pixel deltas.
- Content resolution is layered like the game: base game → dependency mods → your mod;
  files are copied into the mod on first edit (copy-on-write).
- Builds into a single ~30 MB `ANKA.exe` with PyInstaller; a GitHub Actions workflow
  produces a Linux binary.

For architecture details, editor-authoring patterns and contribution notes, see
[Development.md](Development.md) (Russian).

## Links

- Author's YouTube: <https://www.youtube.com/@-veselator2599>
- Support the project: <https://ko-fi.com/veselatorl>
- Bug reports / feature requests: [feedback form](https://forms.gle/QciUiKJmpSjsEKgY8)
  or GitHub issues.
- Scripting references: [Autonomy state modding](https://hoi4.parawikis.com/wiki/Autonomy_state_modding),
  [Balance of power modding](https://hoi4.parawikis.com/wiki/Balance_of_power_modding),
  [Bookmark modding](https://hoi4.parawikis.com/wiki/Bookmark_modding), and
  [Technology modding](https://hoi4.parawikis.com/wiki/Technology_modding), plus
  the [CWTools HOI4 schemas](https://github.com/cwtools/cwtools-hoi4-config/tree/master/Config).

## License

See the repository for license information.
