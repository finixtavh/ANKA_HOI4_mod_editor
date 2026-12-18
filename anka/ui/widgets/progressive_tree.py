"""Batch insertion for large Treeviews without making the widget the search index."""
from __future__ import annotations

import time
from collections import deque
from functools import wraps
from tkinter import ttk


def progressive(attribute="_tree"):
    """Decorate a tree rebuild whose rows come from the complete editor model."""
    def decorate(rebuild):
        @wraps(rebuild)
        def wrapped(self, *args, **kwargs):
            tree = getattr(self, attribute)
            tree.start_rows()
            try:
                result = rebuild(self, *args, **kwargs)
            except Exception:
                tree.cancel_rows()
                raise
            tree.finish_rows()
            return result
        return wrapped
    return decorate


class ProgressiveTree(ttk.Treeview):
    CHUNK = 80
    SLICE = 0.007

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._collect = False
        self._rows = {}
        self._order = deque()
        self._early = {}
        self._sequence = 0
        self._row_job = None
        self.bind("<Destroy>", self._cancel_on_destroy, add=True)

    def _cancel_on_destroy(self, event):
        if event.widget is self:
            self.cancel_rows()

    def cancel_rows(self):
        if self._row_job is not None:
            self.after_cancel(self._row_job)
            self._row_job = None
        self._rows.clear()
        self._order.clear()
        self._early.clear()
        self._collect = False

    def start_rows(self):
        self.cancel_rows()
        self._collect = True

    def finish_rows(self):
        self._collect = False
        self._draw_chunk()

    def insert(self, parent, index, iid=None, *, lazy_values=None, **kwargs):
        if not self._collect:
            self._ensure_row(parent)
            if lazy_values is not None:
                kwargs["values"] = lazy_values()
            return super().insert(parent, index, iid=iid, **kwargs)
        self._sequence += 1
        key = str(iid) if iid is not None else f"::__anka_row_{self._sequence}"
        if key not in self._rows:
            self._rows[key] = (self._sequence, parent, index, kwargs, lazy_values)
            self._order.append(key)
        return key

    def _ensure_row(self, key, *, early=True):
        row = self._rows.pop(str(key), None)
        if row is None:
            return
        seq, parent, index, values, lazy_values = row
        self._ensure_row(parent, early=early)
        siblings = self._early.get(parent, [])
        if index == "end":
            anchor = next((iid for s, iid in siblings
                           if s > seq and ttk.Treeview.exists(self, iid)),
                          None)
            if anchor is not None:
                index = self.index(anchor)
        if lazy_values is not None:
            values["values"] = lazy_values()
        super().insert(parent, index, iid=key, **values)
        if early:
            siblings.append((seq, key))
            siblings.sort()
            self._early[parent] = siblings

    def _draw_chunk(self):
        self._row_job = None
        deadline = time.perf_counter() + self.SLICE
        for _ in range(self.CHUNK):
            if not self._order:
                self._early.clear()
                return
            self._ensure_row(self._order.popleft(), early=False)
            if time.perf_counter() >= deadline:
                break
        if self._order:
            self._row_job = self.after(12, self._draw_chunk)

    def exists(self, item):
        if str(item) in self._rows:
            if not self._collect:
                self._ensure_row(str(item))
            return True
        return super().exists(item)

    def selection_set(self, *items):
        for iid in items[0] if len(items) == 1 and isinstance(items[0], (tuple, list)) else items:
            self._ensure_row(str(iid))
        return super().selection_set(*items)

    def selection_add(self, *items):
        for iid in items[0] if len(items) == 1 and isinstance(items[0], (tuple, list)) else items:
            self._ensure_row(str(iid))
        return super().selection_add(*items)

    def see(self, item):
        self._ensure_row(str(item))
        return super().see(item)

    def item(self, item, option=None, **kwargs):
        self._ensure_row(str(item))
        return super().item(item, option, **kwargs)
