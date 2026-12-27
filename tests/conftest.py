import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from snapkeeper.engine import GB, Engine


class FakeVolumes:
    """Folders standing in for drives, so no real drive is ever touched."""

    def __init__(self):
        self.plugged = []
        self.total, self.free = 100 * GB, 50 * GB

    def roots(self):
        return list(self.plugged)

    def usage(self, root):
        return self.total, self.free


class Bench:
    def __init__(self, tmp):
        self.tmp = tmp
        self.volumes = FakeVolumes()
        self.engine = Engine(tmp / "data", self.volumes)
        self.src = tmp / "src"
        self.write("docs/a.txt", "one")
        self.write("docs/sub/b.txt", "bee")
        self.write("photos/p.jpg", "x" * 5000)

    def write(self, rel, text):
        path = self.src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def include(self, *rels):
        for rel in rels:
            self.engine.set_rule(self.src / rel, "include")

    def new_drive(self, name="Blue"):
        root = self.tmp / f"drive_{name}"
        root.mkdir()
        self.volumes.plugged.append(root)
        return self.engine.add_drive(root, name), root

    def backup(self, drive):
        out = self.engine.backup(drive)
        assert out.status == "ok", (out.message, out.problems)
        return out.snapshot_id

    def names(self, snapshot, rel=""):
        return [str(Path(f.path).relative_to(self.src)).replace("\\", "/")
                for f in self.engine.files_in(snapshot, self.src / rel)]


@pytest.fixture
def bench(tmp_path):
    b = Bench(tmp_path)
    yield b
    b.engine.close()
