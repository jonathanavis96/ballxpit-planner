"""Start with Windows: one value under the player's own Run key (HKEY_CURRENT_USER), no admin, nothing system-wide.
Off until the player ticks it in the tray menu."""
import os

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "BALL x PIT helper"


def command(exe):
    """What Windows runs at sign-in: the helper in the tray, without opening the website."""
    return f'"{exe}" --window'


class Autostart:
    """is_on / set for `exe`. reg: the winreg module (a fake in the tests); None off Windows: never available."""

    def __init__(self, exe, reg=None):
        self.exe = os.path.abspath(exe) if reg is None else exe
        if reg is None and os.name == "nt":
            import winreg as reg
        self.reg = reg

    @property
    def available(self):
        return self.reg is not None

    def value(self):
        if not self.reg:
            return None
        try:
            with self.reg.OpenKey(self.reg.HKEY_CURRENT_USER, RUN_KEY) as k:
                v = self.reg.QueryValueEx(k, NAME)[0]
                return v if isinstance(v, str) else None
        except OSError:
            return None

    def is_on(self):
        return self.value() == command(self.exe)

    def set(self, on):
        """Write or remove the value; raises OSError when Windows refuses."""
        if not self.reg:
            raise OSError("only on Windows")
        with self.reg.CreateKeyEx(self.reg.HKEY_CURRENT_USER, RUN_KEY, 0, self.reg.KEY_SET_VALUE) as k:
            if on:
                self.reg.SetValueEx(k, NAME, 0, self.reg.REG_SZ, command(self.exe))
            else:
                try:
                    self.reg.DeleteValue(k, NAME)
                except FileNotFoundError:
                    pass

    def follow_move(self):
        """The player switched it on, then moved the program: point it at where it is now."""
        v = self.value()
        if v and v != command(self.exe):
            old = v.split('"')[1] if v.count('"') >= 2 else ""
            if old and not os.path.exists(old):
                try:
                    self.set(True)
                except OSError:
                    pass
