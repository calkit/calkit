"""Tests for ``calkit.fonts``."""

import os
import sys

import pytest

from calkit import fonts
from calkit.core import USER_HOME_ENV_VAR


@pytest.mark.skipif(
    sys.platform == "win32", reason="Installing writes to the registry"
)
def test_fonts(tmp_path, monkeypatch):
    # In the user's own home, even when a project points HOME elsewhere
    me = tmp_path / "me"
    monkeypatch.setenv(USER_HOME_ENV_VAR, str(me))
    monkeypatch.setenv("HOME", str(tmp_path / "project-home"))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    user_dir = fonts.get_user_dir()
    if sys.platform == "darwin":
        assert user_dir == str(me / "Library" / "Fonts")
    else:
        assert user_dir == str(me / ".local" / "share" / "fonts")
    assert fonts.get_dirs()[0] == user_dir
    assert fonts.find("CkTest-Regular.ttf") is None
    # Installing copies them into the user's folder, where they're found
    src = tmp_path / "CkTest-Regular.ttf"
    src.write_bytes(b"font")
    assert fonts.install([str(src)]) == user_dir
    installed = os.path.join(user_dir, "CkTest-Regular.ttf")
    assert open(installed, "rb").read() == b"font"
    assert fonts.find("CkTest-Regular.ttf") == installed
    # Including in a subfolder, as on Linux
    os.makedirs(os.path.join(user_dir, "sil"))
    nested = os.path.join(user_dir, "sil", "CkTest-Bold.ttf")
    open(nested, "wb").close()
    assert fonts.find("CkTest-Bold.ttf") == nested


def test_get_installed_families(tmp_path, monkeypatch):
    import shutil
    import struct

    def make_font(family: str, start: int = 0) -> bytes:
        name = family.encode("utf-16-be")
        table = struct.pack(">HHH", 0, 1, 18)
        table += struct.pack(">HHHHHH", 3, 1, 0x409, 1, len(name), 0) + name
        header = struct.pack(">IHHHH", 0x00010000, 1, 0, 0, 0)
        record = struct.pack(">4sIII", b"name", 0, start + 28, len(table))
        return header + record + table

    # A font's family is in its name table, and a collection has several
    regular = tmp_path / "CkTest-Regular.ttf"
    regular.write_bytes(make_font("Ck Test"))
    assert fonts.read_families(str(regular)) == ["Ck Test"]
    first = make_font("Ck One", start=20)
    collection = tmp_path / "CkTest.ttc"
    collection.write_bytes(
        b"ttcf"
        + struct.pack(">III", 0x00010000, 2, 20)
        + struct.pack(">I", 20 + len(first))
        + first
        + make_font("Ck Two", start=20 + len(first))
    )
    assert fonts.read_families(str(collection)) == ["Ck One", "Ck Two"]
    for content in [b"", b"font", b"ttcf"]:
        bad = tmp_path / "bad.ttf"
        bad.write_bytes(content)
        assert fonts.read_families(str(bad)) == []
    # Without fontconfig, they're read from the font folders' files, which
    # are cached, so only a changed one is read again
    folder = tmp_path / "fonts"
    folder.mkdir()
    shutil.copy(regular, folder / "CkTest-Regular.ttf")
    monkeypatch.setenv(USER_HOME_ENV_VAR, str(tmp_path / "me"))
    monkeypatch.setattr(fonts, "get_dirs", lambda: [str(folder)])
    monkeypatch.setattr(fonts.shutil, "which", lambda name: None)
    reads: list[str] = []
    read_families = fonts.read_families

    def read_counted(path: str) -> list[str]:
        reads.append(path)
        return read_families(path)

    monkeypatch.setattr(fonts, "read_families", read_counted)
    fonts.get_installed_families.cache_clear()
    assert fonts.get_installed_families() == {"Ck Test"}
    fonts.get_installed_families.cache_clear()
    assert fonts.get_installed_families() == {"Ck Test"}
    assert len(reads) == 1
    (folder / "CkTest-Regular.ttf").write_bytes(make_font("Ck Test Pro"))
    (folder / "notes.txt").write_text("not a font")
    fonts.get_installed_families.cache_clear()
    assert fonts.get_installed_families() == {"Ck Test Pro"}
    assert len(reads) == 2
    fonts.get_installed_families.cache_clear()
