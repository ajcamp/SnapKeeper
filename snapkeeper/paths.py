"""Windows path helpers, and conversion to and from restic's path style."""
import ntpath


def norm(path):
    """Absolute Windows path, no trailing slash (except a drive root)."""
    path = str(path)
    if not ntpath.splitdrive(path)[0] or not ntpath.isabs(path):
        raise ValueError(f"not an absolute Windows path: {path!r}")
    return ntpath.normpath(path)


def key(path):
    """Case-insensitive comparison key."""
    return norm(path).lower()


def is_within(path, parent):
    """True if path is parent, or is somewhere below it."""
    p, q = key(path), key(parent)
    return p == q or p.startswith(q.rstrip("\\") + "\\")


def to_restic(path):
    """C:\\a\\b -> /C/a/b"""
    drive, rest = ntpath.splitdrive(norm(path))
    if len(drive) != 2:
        raise ValueError(f"only drive-letter paths are supported: {path!r}")
    return ("/" + drive[0] + rest.replace("\\", "/")).rstrip("/")


def from_restic(path):
    """/C/a/b -> C:\\a\\b"""
    parts = path.strip("/").split("/")
    return parts[0] + ":\\" + "\\".join(parts[1:])


def escape_pattern(text):
    """Make text literal in a restic pattern. '[' is the only wildcard
    character that Windows allows in file names."""
    return text.replace("[", "[[]")


def escape_pattern_file(text):
    """As above, for pattern files, where restic also expands $VARIABLES."""
    return escape_pattern(text).replace("$", "$$")
