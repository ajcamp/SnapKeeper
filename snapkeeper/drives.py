"""Finding backup drives. A drive is known by the id in its marker file, so
drive letters can change freely."""
import ctypes
import json
import os
import shutil
import uuid
from pathlib import Path

FOLDER = "SnapKeeper"
MARKER = "drive.json"


class DriveError(Exception):
    pass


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
                if os.path.isdir(letter + "\\"):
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
