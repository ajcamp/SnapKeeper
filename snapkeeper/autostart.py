"""Starting SnapKeeper when the user signs in (HKCU Run key, no admin)."""
import sys
import winreg
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
NAME = "SnapKeeper"


def command():
    app = Path(__file__).resolve().parent.parent
    python = Path(sys.executable).with_name("pythonw.exe")
    return f'"{python}" "{app / "SnapKeeper.pyw"}" --hidden'


def enabled(name=NAME):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            return winreg.QueryValueEx(k, name)[0] == command()
    except FileNotFoundError:
        return False


def enable(on, name=NAME):
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, command())
        else:
            try:
                winreg.DeleteValue(k, name)
            except FileNotFoundError:
                pass
