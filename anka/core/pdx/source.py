"""Source spans for surgical edits to PDX files without reformatting neighbours."""
from __future__ import annotations

from functools import lru_cache

from lark import Lark, Tree

from .parser import _GRAMMAR_FILE


@lru_cache(maxsize=1)
def _source_parser() -> Lark:
    return Lark(_GRAMMAR_FILE.read_text(encoding="utf-8"), parser="lalr",
                propagate_positions=True, maybe_placeholders=False)


def source_tree(text: str) -> Tree:
    # Replace BOM with a space to keep the reported offsets aligned with text.
    return _source_parser().parse(" " + text[1:] if text.startswith("\ufeff") else text)


def pairs(tree: Tree, key: str | None = None) -> list[Tree]:
    return [node for node in tree.children if isinstance(node, Tree) and node.data == "pair"
            and (key is None or pair_key(node).casefold() == key.casefold())]


def pair_key(pair: Tree) -> str:
    return str(pair.children[0]).strip('"')


def replace_span(text: str, node, replacement: str) -> str:
    if isinstance(node, Tree):
        node = node.meta
    return text[:node.start_pos] + replacement + text[node.end_pos:]


def append_statement(text: str, statement: str) -> str:
    newline = "\r\n" if "\r\n" in text else "\n"
    sep = "" if not text or text.endswith("\n") else newline
    return text + sep + statement.replace("\n", newline) + newline
