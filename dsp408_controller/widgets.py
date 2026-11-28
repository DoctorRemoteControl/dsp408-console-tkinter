from tkinter import ttk


class Combobox(ttk.Combobox):
    """Keep the selection API consistent on Python 3.11 with Tk 9."""

    def current(self, newindex=None):
        if newindex is not None:
            return super().current(newindex)
        # Tk 9 returns an empty string when no item is selected.
        index = self.tk.call(self._w, "current")
        return -1 if index == "" else self.tk.getint(index)
