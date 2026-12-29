"""Keeping what a restore is about to replace on the PC."""
import ntpath
import os
import shutil
import stat
from collections import namedtuple
from dataclasses import dataclass, field

FILE, FOLDER, LINK = "file", "folder", "link"

Stamp = namedtuple("Stamp", "kind size mtime_ns")

# Something on the PC that a restore will replace. size and mtime are what is
# there now, old_size and old_mtime the backup's (None if that isn't a file).
# newer: changed after the backup's version. unsaved: no backup has it as it is.
Replaced = namedtuple("Replaced", "path kind size mtime old_size old_mtime newer unsaved")


@dataclass
class Plan:
    """What restoring to the original place will do."""
    replaced: list = field(default_factory=list)
    stamps: dict = field(default_factory=dict)      # everything it looked at: its Stamp


def long(path):
    return path if path.startswith("\\\\") else "\\\\?\\" + ntpath.abspath(path)


def stamp(path):
    """What is at path now, or None if nothing is."""
    try:
        st = os.lstat(long(path))
    except (FileNotFoundError, NotADirectoryError):
        return None
    if os.path.islink(long(path)) or os.path.isjunction(long(path)):
        return Stamp(LINK, 0, st.st_mtime_ns)
    if stat.S_ISDIR(st.st_mode):
        return Stamp(FOLDER, 0, 0)      # its date changes with what's in it
    return Stamp(FILE, st.st_size, st.st_mtime_ns)


def to_save(plan):
    """[(path, Stamp)] to save before going ahead: what the plan replaces, and
    anything that has changed since the plan was made."""
    replaced, found = {r.path for r in plan.replaced}, []
    for path, then in plan.stamps.items():
        now = stamp(path)
        if now and now.kind != FOLDER and (path in replaced or now != then):
            found.append((path, now))
    return found


def save(path, folder):
    """Copy what is at path into folder, under its full path. Raises OSError
    if that can't be done completely."""
    dest = ntpath.join(folder, path.replace(":", "", 1))
    os.makedirs(long(ntpath.dirname(dest)), exist_ok=True)
    for _ in range(3):
        before = stamp(path)
        if before is None:
            return
        if before.kind == LINK:         # what it points to isn't touched
            with open(long(dest + " (link).txt"), "w", encoding="utf-8") as f:
                f.write(f"{path} was a link to {os.readlink(long(path))}\n")
            return
        shutil.copy2(long(path), long(dest))
        if stamp(path) == before and os.path.getsize(long(dest)) == before.size:
            return
    raise OSError("it keeps changing")
