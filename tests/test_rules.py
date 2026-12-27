import pytest

from snapkeeper.paths import from_restic, is_within, to_restic
from snapkeeper.rules import Rules


def test_paths():
    assert to_restic("C:\\a b\\ü") == "/C/a b/ü"
    assert from_restic("/C/a b/ü") == "C:\\a b\\ü"
    assert to_restic("C:\\") == "/C"
    assert is_within("c:\\A\\b", "C:\\a")
    assert not is_within("C:\\ab", "C:\\a")
    with pytest.raises(ValueError):
        to_restic("relative\\path")


def test_state_inherits_and_overrides():
    r = Rules({"C:\\a": "include", "C:\\a\\x": "exclude", "C:\\a\\x\\y": "include"})
    assert r.state("C:\\A\\file") == "include"
    assert r.state("C:\\a\\x\\z") == "exclude"
    assert r.state("C:\\a\\x\\y\\deep") == "include"
    assert r.state("C:\\b") == "undecided"
    assert r.top_roots() == ["C:\\a"]


def test_patterns():
    r = Rules({"C:\\a": "include", "C:\\a\\x": "exclude", "C:\\a\\x\\m\\y": "include",
               "C:\\a\\x\\m\\y\\no": "exclude", "C:\\a\\$q[1]": "exclude",
               "D:\\else": "exclude"})
    assert r.exclude_patterns(["C:\\a"]) == [
        "C:\\a\\$$q[[]1]", "C:\\a\\x\\*", "!C:\\a\\x\\m", "C:\\a\\x\\m\\*",
        "!C:\\a\\x\\m\\y", "C:\\a\\x\\m\\y\\no"]


def test_undecided(tmp_path):
    for name in ("in", "out", "new", "holds"):
        (tmp_path / name / "sub").mkdir(parents=True)
    r = Rules({tmp_path / "in": "include", tmp_path / "out": "exclude",
               tmp_path / "holds" / "sub": "include"})
    assert r.undecided([str(tmp_path)]) == [str(tmp_path / "new")]
