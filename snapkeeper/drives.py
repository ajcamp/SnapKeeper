"""Finding backup drives. A drive is known by the id in its marker file, so
drive letters can change freely."""
import ctypes
import json
import os
import shutil
import uuid
from ctypes import wintypes
from pathlib import Path

FOLDER = "SnapKeeper"
MARKER = "drive.json"


class DriveError(Exception):
    pass


def on_physical_disk(letter):
    """False for made-up volumes, like the one Google Drive adds. letter: 'D:'"""
    k32 = ctypes.WinDLL("kernel32")
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
                                    wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    # No access rights requested: this only asks about the device.
    handle = k32.CreateFileW("\\\\.\\" + letter, 0, 3, None, 3, 0, None)
    if handle == wintypes.HANDLE(-1).value:
        return False
    try:
        number, got = (wintypes.DWORD * 3)(), wintypes.DWORD()
        IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x2D1080
        FILE_DEVICE_DISK = 7        # Google Drive answers too, but as type 8
        return bool(k32.DeviceIoControl(
            handle, IOCTL_STORAGE_GET_DEVICE_NUMBER, None, 0, number, ctypes.sizeof(number),
            ctypes.byref(got), None)) and number[0] == FILE_DEVICE_DISK
    finally:
        k32.CloseHandle(handle)


class Volumes:
    """The real machine's volumes. Tests substitute folders for these."""

    REMOVABLE, FIXED = 2, 3

    def roots(self):
        k32 = ctypes.windll.kernel32
        # Don't let an empty card reader pop up "insert a disk".
        old = ctypes.c_uint()
        k32.SetThreadErrorMode(1, ctypes.byref(old))
        try:
            system = os.environ.get("SystemDrive", "C:").upper()
            found = []
            mask = k32.GetLogicalDrives()
            for i in range(26):
                letter = chr(65 + i) + ":"
                if not mask >> i & 1 or letter == system:
                    continue
                if k32.GetDriveTypeW(letter + "\\") not in (self.REMOVABLE, self.FIXED):
                    continue
                if os.path.isdir(letter + "\\") and on_physical_disk(letter):
                    found.append(Path(letter + "\\"))
            return found
        finally:
            k32.SetThreadErrorMode(old.value, None)

    def usage(self, root):
        """(total bytes, free bytes)"""
        u = shutil.disk_usage(root)
        return u.total, u.free


def read_marker(root):
    """The marker's contents, or None if this isn't a SnapKeeper drive."""
    path = Path(root) / FOLDER / MARKER
    try:
        text = path.read_text("utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise DriveError(f"Can't read {path}: {exc}") from exc
    try:
        data = json.loads(text)
        return {"id": str(data["id"]), "name": str(data["name"]),
                "repo_id": str(data["repo_id"]),
                "status": str(data.get("status", "active"))}
    except (ValueError, KeyError, TypeError) as exc:
        raise DriveError(f"{path} is damaged") from exc


def write_marker(root, name, repo_id, drive_id=None, status="active"):
    data = {"id": drive_id or uuid.uuid4().hex, "name": name,
            "repo_id": repo_id, "status": status}
    path = Path(root) / FOLDER / MARKER
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), "utf-8")
    os.replace(tmp, path)
    return data


def repo_path(root):
    return Path(root) / FOLDER / "repo"


def connected(volumes):
    """({drive id: root}, [problems]) for SnapKeeper drives plugged in now."""
    found, problems, clash = {}, [], set()
    for root in volumes.roots():
        try:
            marker = read_marker(root)
        except DriveError as exc:
            problems.append(str(exc))
            continue
        if not marker:
            continue
        if marker["id"] in found:
            clash.add(marker["id"])
            problems.append(f"{found[marker['id']]} and {root} are copies of the same "
                            f"backup drive, {marker['name']}. Unplug one of them.")
        found[marker["id"]] = Path(root)
    for drive_id in clash:
        del found[drive_id]
    return found, problems
