"""Edit startup diplomacy in country history without rewriting the rest of it."""
from __future__ import annotations

import re
from dataclasses import dataclass

from lark import Tree

from ..core.pdx import Block, Scalar, dumps, parse
from ..core.pdx.source import append_statement, pair_key, pairs, replace_span, source_tree
from .workspace_paths import atomic_write, safe_path

_FIELDS = ("set_convoys", "starting_train_buffer", "set_fuel_ratio")
_EFFECTS = {
    "set_autonomy": ("target", "autonomy_state", "freedom_level"),
    "set_power_balance": ("id", "left_side", "right_side", "set_value"),
}
_ID = re.compile(r"[A-Za-z0-9_]+")


@dataclass(frozen=True)
class HistoryEffect:
    kind: str
    index: int | None
    values: dict[str, str]


class CountryDiplomacy:
    def __init__(self, countries):
        self.countries = countries

    def _source(self, tag):
        path = self.countries._find_history_file(tag)
        return path.read_bytes().decode("utf-8") if path else ""

    def read(self, tag: str) -> tuple[list[HistoryEffect], dict[str, str]]:
        root = parse(self._source(tag), recover=False)
        effects = []

        def walk(block, top=False):
            counters = {}
            for pair in block.pairs():
                kind = pair.key.lower()
                if kind in _EFFECTS:
                    index = counters.get(kind, 0)
                    counters[kind] = index + 1
                    if isinstance(pair.value, Block):
                        values = {k: pair.value.get_scalar_ci(k, "") for k in _EFFECTS[kind]}
                        if kind == "set_autonomy" and not values["autonomy_state"]:
                            values["autonomy_state"] = pair.value.get_scalar_ci("autonomous_state", "")
                        effects.append(HistoryEffect(kind, index if top else None, values))
                elif isinstance(pair.value, Block):
                    walk(pair.value)

        walk(root, top=True)
        return effects, {k: root.get_scalar_ci(k, "") for k in _FIELDS}

    def _write(self, tag, name, text):
        # Check the emitted script before copying it back over the existing file.
        parse(text, recover=False)
        root = self.countries.ctx.mod.path.resolve()
        path = self.countries._mod_history_path(tag, name)
        target = safe_path(root, path.relative_to(self.countries.ctx.mod.path))
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(target, data=text.encode("utf-8"))
        return target

    def set_effect(self, tag, name, kind, values: dict[str, str] | None,
                   index: int | None = None):
        if kind not in _EFFECTS:
            raise ValueError("Unknown history effect.")
        text = self._source(tag)
        nodes = pairs(source_tree(text), kind)
        node = nodes[index] if index is not None else None
        if values is None:
            if node is None:
                raise ValueError("Select an unconditional assignment.")
            return self._write(tag, name, replace_span(text, node, ""))
        values = {k: values.get(k, "").strip() for k in _EFFECTS[kind]}
        self._validate_effect(tag, kind, values)
        first = _EFFECTS[kind][0]
        if any(effect.kind == kind and effect.index is not None and effect.index != index
               and effect.values[first].casefold() == values[first].casefold()
               for effect in self.read(tag)[0]):
            raise ValueError("An unconditional assignment with this target or ID already exists.")
        if node is None:
            block = Block()
            for key, value in values.items():
                if value:
                    block.add("autonomous_state" if key == "autonomy_state" else key,
                              Scalar(value))
            text = append_statement(text, dumps(Block().add(kind, block)).rstrip())
        else:
            inner = node.children[-1]
            if not isinstance(inner, Tree) or inner.data != "block":
                raise ValueError("The selected effect is not a block.")
            # Replace only known fields; leave options like end_wars, set_default,
            # and mod comments intact. Keep the on-file spelling of the autonomy key.
            changes = []
            additions = []
            for key, value in values.items():
                keys = ({key, "autonomous_state"} if key == "autonomy_state" else {key})
                matches = [n for n in pairs(inner) if pair_key(n).lower() in keys]
                if matches:
                    changes.extend((n.children[-1], value) if value else (n, "")
                                   for n in matches)
                elif value:
                    additions.append(f"{'autonomous_state' if key == 'autonomy_state' else key} = {value}")
            if additions:
                close = inner.meta.end_pos - 1
                nl = "\r\n" if "\r\n" in text else "\n"
                text = text[:close] + nl + "\t\t" + (nl + "\t\t").join(additions) + nl + "\t" + text[close:]
            for old, value in sorted(changes, key=lambda c: (
                    c[0].meta if isinstance(c[0], Tree) else c[0]).start_pos, reverse=True):
                text = replace_span(text, old, value)
        return self._write(tag, name, text)

    @staticmethod
    def _validate_effect(tag, kind, values):
        required = ("target", "autonomy_state") if kind == "set_autonomy" else ("id",)
        for key in required:
            if not values[key]:
                raise ValueError(f"{key} is required.")
        for key, value in values.items():
            if not value:
                continue
            if key in ("freedom_level", "set_value"):
                _number(value, key, 0 if key == "freedom_level" else -1, 1)
            elif not _ID.fullmatch(value):
                raise ValueError(f"{key} must contain only letters, digits, and underscores.")
        if values.get("target", "").upper() == tag.upper():
            raise ValueError("A country cannot be its own overlord.")
        if values.get("left_side") and values["left_side"] == values["right_side"]:
            raise ValueError("Left and right sides must be different.")

    def set_setup(self, tag, name, **values):
        text = self._source(tag)
        for key, value in values.items():
            if key not in _FIELDS:
                raise ValueError(f"Unknown setup field: {key}")
            value = value.strip()
            if value:
                if key == "set_convoys" and not re.fullmatch(r"[0-9]+", value):
                    raise ValueError("Convoys must be a non-negative integer.")
                _number(value, key, 0, 1 if key == "set_fuel_ratio" else float("inf"))
            matches = pairs(source_tree(text), key)
            for node in reversed(matches):
                text = replace_span(text, node.children[-1] if value else node, value)
            if value and not matches:
                text = append_statement(text, f"{key} = {value}")
        if text != self._source(tag):
            return self._write(tag, name, text)
        return None


def _number(value, key, minimum, maximum):
    # Accept HOI4's decimal literals only, not Python-only strings like underscores,
    # infinity, or exponent syntax.
    if not re.fullmatch(r"-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", value):
        raise ValueError(f"{key} must be a decimal number.")
    number = float(value)
    if not minimum <= number <= maximum or number == float("inf"):
        raise ValueError(f"{key} is out of range.")
