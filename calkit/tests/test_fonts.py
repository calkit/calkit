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
