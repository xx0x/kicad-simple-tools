"""Shared by the Simple tools' toolbar actions: the open board's file, and a small progress window
that becomes the result message.

KiCad runs a plugin in its own virtual environment and tells it where to reach the running editor
through KICAD_API_SOCKET and KICAD_API_TOKEN, which kicad-python picks up by itself.

The window uses wxPython, which KiCad ships with its own Python and makes visible to the plugin's
environment. The plugin is a process of its own, though, not part of KiCad, and on macOS a
process like that starts in the background: its windows open behind the editor, where nobody
sees them. So before showing anything it turns itself into an accessory app (no Dock icon) and
brings itself to the front, and its windows stay on top. Without wx, progress and result only go
to the console.
"""

import os
import sys


def board_path(board):
    name = board.name
    if os.path.isabs(name):
        return name
    return os.path.join(board.get_project().path, name)


def bring_to_front():
    """On macOS, make this process an accessory app and activate it, so its windows show above the
    PCB editor. Purely cosmetic - any failure just leaves the window where macOS puts it."""
    if sys.platform != "darwin":
        return
    try:
        import ctypes
        import ctypes.util

        objc = ctypes.cdll.LoadLibrary(ctypes.util.find_library("objc"))
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        send = objc.objc_msgSend

        send.restype = ctypes.c_void_p
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        app = send(objc.objc_getClass(b"NSApplication"),
                   objc.sel_registerName(b"sharedApplication"))
        send.restype = ctypes.c_bool
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_long]
        send(app, objc.sel_registerName(b"setActivationPolicy:"), 1)  # Accessory
        send.restype = None
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_bool]
        send(app, objc.sel_registerName(b"activateIgnoringOtherApps:"), True)
    except Exception:
        pass


class Ui:
    """The progress window while exporting, then the result. Falls back to the console without
    wx. ``steps`` is how many steps to expect until plan() says otherwise."""

    def __init__(self, title, steps):
        self.title = title
        self.STEPS = steps
        self.step = 0
        try:
            import wx
        except ImportError:
            self.wx = None
            return
        self.wx = wx
        self.app = wx.App()
        bring_to_front()
        self.window = wx.Dialog(None, title=self.title, style=wx.CAPTION | wx.STAY_ON_TOP)
        self.label = wx.StaticText(self.window, label="Starting...")
        self.gauge = wx.Gauge(self.window, range=self.STEPS, size=(420, -1))
        column = wx.BoxSizer(wx.VERTICAL)
        column.Add(self.label, 0, wx.EXPAND | wx.ALL, 12)
        column.Add(self.gauge, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 12)
        self.window.SetSizerAndFit(column)
        self.window.CentreOnScreen()
        self.window.Show()
        self.window.Raise()
        self.tick()

    def plan(self, steps):
        self.STEPS = 1 + steps
        if self.wx:
            self.gauge.SetRange(self.STEPS)

    def say(self, text):
        self.step += 1
        text = "Step {} of {}: {}".format(self.step, self.STEPS, text)
        print(text)
        if self.wx:
            self.label.SetLabel(text)
            self.gauge.SetValue(self.step - 1)
            self.tick()

    def tick(self):
        if self.wx:
            self.app.Yield(True)

    def finish(self, message, error):
        print(message, file=sys.stderr if error else sys.stdout)
        if not self.wx:
            return
        wx = self.wx
        self.window.Destroy()
        dialog = wx.Dialog(None, title=self.title, style=wx.DEFAULT_DIALOG_STYLE | wx.STAY_ON_TOP)
        icon = wx.StaticBitmap(dialog, bitmap=wx.ArtProvider.GetBitmap(
            wx.ART_ERROR if error else wx.ART_INFORMATION, wx.ART_MESSAGE_BOX))
        text = wx.StaticText(dialog, label=message)
        text.Wrap(600)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(icon, 0, wx.ALL, 12)
        row.Add(text, 1, wx.TOP | wx.BOTTOM | wx.RIGHT, 12)
        column = wx.BoxSizer(wx.VERTICAL)
        column.Add(row, 1, wx.EXPAND)
        column.Add(dialog.CreateStdDialogButtonSizer(wx.OK), 0, wx.ALL | wx.ALIGN_RIGHT, 12)
        dialog.SetSizerAndFit(column)
        dialog.CentreOnScreen()
        dialog.Raise()
        dialog.ShowModal()
        dialog.Destroy()
