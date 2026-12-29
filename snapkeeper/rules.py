"""Folder triage: include / exclude rules, and spotting undecided folders.

A rule applies to a folder and everything below it, until a deeper rule
overrides it. Anything with no rule above it is undecided, and undecided
folders are never backed up.
"""
import ntpath
import os

from .paths import escape_pattern_file, is_within, key, norm

INCLUDE, EXCLUDE, UNDECIDED = "include", "exclude", "undecided"


ONLINE_ONLY = 0x401000      # offline, or recalled from the cloud when read


class Rules:
    def __init__(self, rules):
        """rules: {path: INCLUDE or EXCLUDE}"""
        self._rules = {}
        for path, state in rules.items():
            if state not in (INCLUDE, EXCLUDE):
                raise ValueError(f"bad rule state {state!r}")
            self._rules[key(path)] = (norm(path), state)

    def state(self, path):
        """The state in force for path."""
        path = norm(path)
        while True:
            hit = self._rules.get(path.lower())
            if hit:
                return hit[1]
            parent = ntpath.dirname(path)
            if parent == path:
                return UNDECIDED
            path = parent

    def all(self):
        """{path: state}"""
        return dict(self._rules.values())

    def own(self, path):
        """The rule set on exactly this path, or None."""
        hit = self._rules.get(key(path))
        return hit[1] if hit else None

    def has_rules_below(self, path, state=None):
        return any(key(p) != key(path) and is_within(p, path)
                   for p, s in self._rules.values() if state in (None, s))

    def measure(self, path, stopped=lambda: False):
        """Bytes a backup of path would cover: skips excluded folders, links
        and online-only cloud files. None if stopped() became true."""
        total = 0
        stack = [(norm(path), self.state(path))]
        while stack:
            folder, state = stack.pop()
            if stopped():
                return None
            try:
                entries = os.scandir("\\\\?\\" + folder)
            except OSError:
                continue
            with entries:
                for entry in entries:
                    try:
                        if entry.is_symlink() or entry.is_junction():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            sub = ntpath.join(folder, entry.name)
                            hit = self._rules.get(sub.lower())
                            now = hit[1] if hit else state
                            if now != EXCLUDE or self.has_rules_below(sub, INCLUDE):
                                stack.append((sub, now))
                        elif state != EXCLUDE:
                            info = entry.stat(follow_symlinks=False)
                            if not info.st_file_attributes & ONLINE_ONLY:
                                total += info.st_size
                    except OSError:
                        continue
        return total

    def _parent_state(self, path):
        parent = ntpath.dirname(path)
        return UNDECIDED if parent == path else self.state(parent)

    def roots(self):
        """Included folders that aren't already inside an included folder."""
        return sorted((p for p, s in self._rules.values()
                       if s == INCLUDE and self._parent_state(p) != INCLUDE),
                      key=str.lower)

    def top_roots(self):
        """roots(), minus any that sit below another root. Those are carved
        back out of an excluded folder, so they travel with the outer root."""
        roots = self.roots()
        return [r for r in roots
                if not any(r != o and is_within(r, o) for o in roots)]

    def exclude_patterns(self, sources):
        """Lines for a restic exclude file, for the given source folders.

        restic can't re-include something whose parent is excluded, so where
        an included folder sits inside an excluded one, the levels between are
        opened up: exclude a\\*, then !a\\b, then a\\b\\*, then !a\\b\\c.
        """
        nodes = {}
        for path, _ in self._rules.values():
            source = next((s for s in sources if is_within(path, s)), None)
            if source is None:
                continue
            while key(path) != key(source):     # sources are never excluded
                nodes[key(path)] = path
                path = ntpath.dirname(path)
        included = [p for p, s in self._rules.values() if s == INCLUDE]
        lines = []
        for path in sorted(nodes.values(), key=lambda p: (p.count("\\"), p.lower())):
            text = escape_pattern_file(path)
            parent_excluded = self._parent_state(path) == EXCLUDE
            if self.state(path) == INCLUDE:
                if parent_excluded:
                    lines.append("!" + text)
            elif any(is_within(i, path) for i in included):
                if parent_excluded:
                    lines.append("!" + text)
                lines.append(text + "\\*")
            elif not parent_excluded:
                lines.append(text)
        return lines

    def undecided(self, watched):
        """Folders directly inside the watched places that have no rule and
        contain no rule. Returns full paths."""
        found = {}
        for place in watched:
            try:
                entries = list(os.scandir(place))
            except OSError:
                continue
            for entry in entries:
                try:
                    if not entry.is_dir(follow_symlinks=False) or entry.is_junction():
                        continue
                except OSError:
                    continue
                path = norm(entry.path)
                if self.state(path) != UNDECIDED:
                    continue
                if any(is_within(p, path) for p, _ in self._rules.values()):
                    continue
                if any(is_within(w, path) for w in watched):
                    continue
                found[path.lower()] = path
        return sorted(found.values(), key=str.lower)
