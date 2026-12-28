"""Starting rules for a new catalog. All of it can be changed in the window."""
import os
from pathlib import Path

from .rules import EXCLUDE, INCLUDE

SYSTEM = 0x4


def never_wanted(drive, home):
    """Windows, programs, caches and cloud-synced folders."""
    drive, home = Path(drive), Path(home)
    skip = [drive / n for n in ("Windows", "Windows.old", "Program Files", "Program Files (x86)",
                                "ProgramData", "PerfLogs", "Recovery", "$Recycle.Bin",
                                "System Volume Information")]
    skip += [home / n for n in ("AppData", ".cache", "iCloudDrive", "iCloudPhotos",
                                "OneDrive", RESTORED)]
    cloud = os.environ.get("OneDrive")
    if cloud and Path(cloud).parent == home:
        skip.append(Path(cloud))
    return skip


def apply(engine, drive="C:\\", home=None):
    """Watch the system drive and the user's own folder; exclude Windows,
    programs, caches and cloud-synced folders; include C:\\@*. Everything else
    is left undecided on purpose."""
    if engine.db.one("SELECT 1 FROM watched") or engine.db.one("SELECT 1 FROM rules"):
        return
    drive, home = Path(drive), Path(home or Path.home())
    engine.watch(drive)
    engine.watch(home)
    skip = never_wanted(drive, home)
    for entry in os.scandir(drive):
        try:
            if not entry.is_dir(follow_symlinks=False) or entry.is_junction():
                continue
            if entry.stat(follow_symlinks=False).st_file_attributes & SYSTEM:
                skip.append(Path(entry.path))
            elif entry.name.startswith("@"):
                engine.set_rule(entry.path, INCLUDE)
        except OSError:
            continue
    for path in skip:
        if path.exists() or path.name == RESTORED:
            engine.set_rule(path, EXCLUDE)


RESTORED = "SnapKeeper Restored"
