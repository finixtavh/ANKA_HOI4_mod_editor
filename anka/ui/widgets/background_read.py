"""Run file work outside Tk; publish results on the widget's thread."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

_READERS = ThreadPoolExecutor(max_workers=2, thread_name_prefix="anka-index")


class BackgroundRead:
    def __init__(self, widget, read, result, error):
        self.widget, self.result, self.error = widget, result, error
        self.future = _READERS.submit(read)
        self.binding = widget.bind("<Destroy>", self._destroyed, add=True)
        self.job = widget.after(30, self._deliver)

    def _deliver(self):
        self.job = None
        if not self.future.done():
            self.job = self.widget.after(30, self._deliver)
            return
        self.widget.unbind("<Destroy>", self.binding)
        try:
            value = self.future.result()
        except Exception as exc:
            self.error(exc)
        else:
            self.result(value)

    def _destroyed(self, event):
        if event.widget is self.widget:
            if self.job is not None:
                self.widget.after_cancel(self.job)
                self.job = None
            self.future.cancel()
