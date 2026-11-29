from pathlib import Path
import tkinter as tk
from tkinter import ttk


class Combobox(ttk.Combobox):
    """Keep the selection API consistent on Python 3.11 with Tk 9."""

    def current(self, newindex=None):
        if newindex is not None:
            return super().current(newindex)
        # Tk 9 returns an empty string when no item is selected.
        index = self.tk.call(self._w, "current")
        return -1 if index == "" else self.tk.getint(index)


class ButtonIcons:
    """Keep native Tk images alive for the window at its configured display scale."""

    def __init__(self, root):
        target = root.winfo_fpixels("12p")
        size = min((16, 20, 24, 32, 48), key=lambda n: abs(n - target))
        sheet = tk.PhotoImage(master=root, file=Path(__file__).with_name("icons") / f"buttons-{size}.png")
        self.images = {}
        for column, key in enumerate(("refresh", "channel_settings", "equalizer", "routing_matrix", "crossover")):
            x = column * size
            states = []
            for y in (0, size):
                image = tk.PhotoImage(master=root)
                # Tk 8.6 supports cropping via Tcl's photo copy command.
                root.tk.call(str(image), "copy", str(sheet), "-from", x, y, x + size, y + size)
                states.append(image)
            self.images[key] = (states[0], "disabled", states[1])


class SymbolButton(ttk.Button):
    """Show an image, with its localized button text on hover or keyboard focus."""

    def __init__(self, parent, **options):
        super().__init__(parent, compound="image", **options)
        self._timer = None
        self._tip = None
        for sequence in ("<Enter>", "<FocusIn>"):
            self.bind(sequence, self._schedule_tip)
        for sequence in ("<Leave>", "<FocusOut>", "<Unmap>", "<ButtonPress>", "<KeyPress>", "<Destroy>"):
            self.bind(sequence, self._hide_tip)

    def _schedule_tip(self, _event):
        if self._timer is None and self._tip is None:
            self._timer = self.after(400, self._show_tip)

    def _show_tip(self):
        self._timer = None
        if not self.winfo_viewable():
            return
        tip = self._tip = tk.Toplevel(self)
        tip.withdraw()
        tip.overrideredirect(True)
        ttk.Label(tip, text=self.cget("text"), padding=(6, 3), relief="solid", borderwidth=1).pack()
        tip.update_idletasks()
        x = min(self.winfo_rootx(), self.winfo_screenwidth() - tip.winfo_reqwidth())
        y = self.winfo_rooty() + self.winfo_height() + 2
        if y + tip.winfo_reqheight() > self.winfo_screenheight():
            y = self.winfo_rooty() - tip.winfo_reqheight() - 2
        tip.geometry(f"+{max(0, x)}+{max(0, y)}")
        tip.deiconify()
        tip.lift()

    def _hide_tip(self, _event):
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None
        if self._tip is not None:
            self._tip.destroy()
            self._tip = None
