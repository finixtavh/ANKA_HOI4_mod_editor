"""Context actions for editor trees, targeted at the row under the pointer."""
from __future__ import annotations

import tkinter as tk


def bind_tree_menu(tree, populate):
    menu = tk.Menu(tree, tearoff=False)

    def popup(event):
        row = tree.identify_row(event.y)
        menu.delete(0, "end")
        populate(menu, row)
        if menu.index("end") is not None:
            try:
                menu.tk_popup(event.x_root, event.y_root)
            finally:
                menu.grab_release()
        return "break"

    tree.bind("<Button-3>", popup)


def bind_tree_delete(tree, delete, *, select=None, enabled=None):
    """Expose a list's existing confirmed delete action by mouse or keyboard."""
    def can_delete(row):
        return ("vanilla" not in tree.item(row, "tags")
                and (enabled is None or enabled(row)))

    def run(row):
        if not row or not tree.exists(row) or not can_delete(row):
            return
        tree.selection_set(row)
        tree.focus(row)
        tree.focus_set()
        if select is not None:
            select()
        if tree.selection() == (row,):
            delete()

    def keypress(_event):
        selected = tree.selection()
        if len(selected) == 1:
            run(selected[0])
        return "break"

    def populate(menu, row):
        if row:
            menu.add_command(label="Delete…", command=lambda: run(row),
                             state="normal" if can_delete(row) else "disabled")

    tree.bind("<Delete>", keypress)
    tree.bind("<BackSpace>", keypress)
    bind_tree_menu(tree, populate)
