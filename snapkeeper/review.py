"""Lists files that aren't being backed up, by name and place only, so that
someone (Claude, say) can point out any that look important."""
import ntpath
import os
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from .firstrun import never_wanted
from .paths import key, norm
from .rules import INCLUDE, ONLINE_ONLY

NOISE = {"node_modules", ".git", "__pycache__", ".venv", "venv", "cache", "caches", ".cache",
         "temp", "tmp", ".tmp", "logs", "crashpad", "gpucache", "code cache"}
SHOWN = 15          # names listed per folder
MOST = 4000         # lines in all
HEADER = """\
Files that SnapKeeper is NOT backing up{since}
Made {made}. Names, sizes and dates only; nothing from inside any file.
Question for the reader: which of these look important enough to back up?
Left out: Windows, installed programs, cloud-synced folders, caches, online-only files.
"""


def collect(engine, since=None, home=None, stopped=lambda: False):
    """({folder: [(name, bytes, newest date)]}, {program: [files, bytes]}).
    since: a timestamp; only files made or changed after it. None if stopped."""
    rules, home = engine.rules(), norm(home or Path.home())
    watched = [r["path"] for r in engine.db.all("SELECT path FROM watched")]
    roaming = ntpath.join(home, "AppData", "Roaming")
    skip = {key(p) for w in watched for p in never_wanted(w, home)}
    skip.add(key(engine.data_dir.absolute()))
    folders, programs, seen = defaultdict(list), defaultdict(lambda: [0, 0]), set()
    # Programs keep their data in Roaming: too much to list, so just add it up.
    stack = [(norm(w), None) for w in watched]
    if os.path.isdir(roaming):
        stack += [(norm(e.path), e.name) for e in os.scandir(roaming)
                  if e.is_dir(follow_symlinks=False) and not e.is_junction()]
    while stack:
        if stopped():
            return None
        folder, program = stack.pop()
        if key(folder) in seen:
            continue
        seen.add(key(folder))
        wanted = rules.state(folder) != INCLUDE
        try:
            entries = os.scandir("\\\\?\\" + folder)
        except OSError:
            continue
        with entries:
            for e in entries:
                try:
                    if e.is_symlink() or e.is_junction():
                        continue
                    if e.is_dir(follow_symlinks=False):
                        sub = ntpath.join(folder, e.name)
                        if e.name.lower() not in NOISE and key(sub) not in skip:
                            stack.append((sub, program))
                        continue
                    if not wanted:
                        continue
                    info = e.stat(follow_symlinks=False)
                    if info.st_file_attributes & (ONLINE_ONLY | 4):     # 4: Windows' own
                        continue
                    date = max(info.st_mtime, info.st_birthtime)
                    if since is not None and date <= since:
                        continue
                except OSError:
                    continue
                if program:
                    programs[program][0] += 1
                    programs[program][1] += info.st_size
                else:
                    folders[folder].append((e.name, info.st_size, date))
    return dict(folders), dict(programs)


def size(n):
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.1f} MB" if n >= 1e5 else f"{n / 1e3:.0f} KB"


def day(stamp):
    try:
        return datetime.fromtimestamp(stamp).strftime("%Y-%m-%d")
    except (OSError, ValueError, OverflowError):
        return "?"


def text(folders, programs, since=None):
    lines = HEADER.format(since=f", new or changed since {day(since)}" if since else "",
                          made=datetime.now().strftime("%Y-%m-%d %H:%M")).splitlines()
    for folder in sorted(folders, key=str.lower):
        if len(lines) > MOST:
            lines += ["", "THE LIST IS CUT SHORT HERE: there are too many files. Folders not shown:"]
            rest = [f for f in sorted(folders, key=str.lower) if f.lower() >= folder.lower()]
            lines += [f"  {f}  ({len(folders[f])} files)" for f in rest[:1000]]
            if len(rest) > 1000:
                lines.append(f"  and {len(rest) - 1000} more folders")
            break
        files = sorted(folders[folder], key=lambda f: -f[2])        # newest first
        lines += ["", f"{folder}  ({len(files)} files, {size(sum(f[1] for f in files))})"]
        lines += [f"  {name}  {size(n)}  {day(date)}" for name, n, date in files[:SHOWN]]
        if len(files) > SHOWN:
            lines.append(f"  and {len(files) - SHOWN} more")
    if programs:
        lines += ["", "Programs' own data, in AppData\\Roaming (mail, settings, saved games):"]
        lines += [f"  {name}  ({n} files, {size(b)})"
                  for name, (n, b) in sorted(programs.items(), key=lambda p: p[0].lower())]
    return "\n".join(lines) + "\n"


def write(engine, since=None, home=None, stopped=lambda: False):
    """Make the list. Returns (path, files, folders), or None if stopped."""
    began = datetime.now()
    found = collect(engine, since, home, stopped)
    if found is None:
        return None
    place = engine.data_dir / "review"
    place.mkdir(exist_ok=True)
    path = place / f"not backed up {began:%Y-%m-%d %H%M}.txt"
    path.write_text(text(*found, since), "utf-8")
    engine.set_setting("reviewed", str(began.timestamp()))
    return path, sum(map(len, found[0].values())), len(found[0])
