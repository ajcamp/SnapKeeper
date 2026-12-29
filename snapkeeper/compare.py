"""How the PC differs, right now, from what a backup holds."""
import ntpath
import os
import stat
from collections import namedtuple
from datetime import datetime

from .rules import INCLUDE, ONLINE_ONLY

HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM

# What is on the PC now. size and mtime are None for a folder. hidden means
# Explorer wouldn't show it; skipped, that a backup leaves it out (links and
# online-only files).
Entry = namedtuple("Entry", "name folder size mtime hidden skipped")


def look(folder):
    """{lowercase name: Entry} for a folder on this PC, empty if there is no
    such folder, or None if that can't be told."""
    found = {}
    try:
        with os.scandir("\\\\?\\" + folder) as entries:
            for e in entries:
                info = e.stat(follow_symlinks=False)
                bits = info.st_file_attributes
                link, is_folder = e.is_symlink() or e.is_junction(), e.is_dir()
                found[e.name.lower()] = Entry(
                    e.name, is_folder, None if is_folder else info.st_size,
                    None if is_folder else info.st_mtime, bits & HIDDEN == HIDDEN,
                    link or (not is_folder and bool(bits & ONLINE_ONLY)))
    except (FileNotFoundError, NotADirectoryError):
        return {} if os.path.exists(ntpath.splitdrive(folder)[0] + "\\") else None
    except OSError:
        return None
    return found


def same_file(size, mtime, entry):
    """Is the file on the PC the backed-up one, going by size and date?"""
    return (not entry.folder and size == entry.size
            and abs(datetime.fromisoformat(mtime).timestamp() - entry.mtime) < 2)


def differing(files, rules, look=look, stopped=lambda: False):
    """The lowercase paths of every folder with a difference somewhere inside:
    a file changed, missing, or not in the backup though it is included.
    files are the backup's. None if stopped() became true."""
    held, folders = {}, {}      # lowercase folder: its files; its folders
    for f in files:
        path, _, name = f.path.lower().rpartition("\\")
        if path not in held:
            held[path] = {}
            child = path
            while "\\" in child:
                above, _, last = child.rpartition("\\")
                known = above in folders
                folders.setdefault(above, set()).add(last)
                if known and above in held:
                    break
                held.setdefault(above, {})
                child = above
        held[path][name] = f
    found = set()

    def mark(path):
        while path not in found:
            found.add(path)
            if "\\" not in path:
                break
            path = path.rpartition("\\")[0]
    drives = {p.partition("\\")[0] for p in held}
    drives |= {ntpath.splitdrive(r)[0].lower() for r in rules.roots()}
    stack = [(d.upper(), rules.state(d + "\\")) for d in drives]
    while stack:
        if stopped():
            return None
        path, state = stack.pop()       # a drive is "C:" here
        here = look(path + "\\" if path.endswith(":") else path)
        if here is None:
            continue
        low = path.lower()
        mine, inside = held.get(low, {}), folders.get(low, ())
        if (any(n not in here or not same_file(f.size, f.mtime, here[n]) for n, f in mine.items())
                or any(n not in here or not here[n].folder for n in inside)
                or state == INCLUDE and any(not (e.folder or e.skipped) and n not in mine
                                            for n, e in here.items())):
            mark(low)
        for n, e in here.items():
            if e.folder and not e.skipped:
                sub = path + "\\" + e.name
                now = rules.own(sub) or state
                if now == INCLUDE or n in inside or rules.has_rules_below(sub, INCLUDE):
                    stack.append((sub, now))
    return {p + "\\" if p.endswith(":") else p for p in found}
