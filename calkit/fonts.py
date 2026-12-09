"""Fonts a project needs on a machine, e.g., so figures match a paper's font.

They're installed for the user, which needs no admin rights, in the folder
each platform's apps read fonts from, and found by file name in that and the
system's font folders.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

EXTENSIONS = (".ttf", ".otf", ".ttc", ".otc")


def get_user_dir() -> str:
    """Get the folder fonts are installed in for the user.

    It's in the user's own home, even when a project points ``HOME``
    elsewhere.
    """
    from calkit.core import get_user_home

    home = get_user_home()
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Fonts")
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or os.path.join(
            home, "AppData", "Local"
        )
        return os.path.join(local, "Microsoft", "Windows", "Fonts")
    data = os.environ.get("XDG_DATA_HOME") or os.path.join(
        home, ".local", "share"
    )
    return os.path.join(data, "fonts")


def get_dirs() -> list[str]:
    """Get the folders fonts are installed in, the user's first."""
    if sys.platform == "darwin":
        system = ["/Library/Fonts", "/System/Library/Fonts"]
    elif sys.platform == "win32":
        system = [
            os.path.join(os.environ.get("WINDIR", "C:\\Windows"), "Fonts")
        ]
    else:
        system = ["/usr/local/share/fonts", "/usr/share/fonts"]
    return [get_user_dir(), *system]


def find(file_name: str) -> str | None:
    """Get the path of an installed font file by its name, if there is one."""
    target = os.path.normcase(file_name)
    for folder in get_dirs():
        # Most are directly in the folder, but Linux nests them
        path = os.path.join(folder, file_name)
        if os.path.isfile(path):
            return path
        for dirpath, _, fnames in os.walk(folder):
            for fname in fnames:
                if os.path.normcase(fname) == target:
                    return os.path.join(dirpath, fname)
    return None


def install(paths: list[str]) -> str:
    """Copy font files into the user's font folder, returning it."""
    folder = get_user_dir()
    os.makedirs(folder, exist_ok=True)
    for path in paths:
        dest = os.path.join(folder, os.path.basename(path))
        shutil.copyfile(path, dest)
        # Windows only sees a font it's told about, which this does for the
        # user, now and at each login
        if sys.platform == "win32":
            import ctypes
            import winreg

            stem, ext = os.path.splitext(os.path.basename(path))
            kind = (
                "OpenType" if ext.lower() in (".otf", ".otc") else "TrueType"
            )
            with winreg.CreateKey(
                winreg.HKEY_CURRENT_USER,
                "Software\\Microsoft\\Windows NT\\CurrentVersion\\Fonts",
            ) as key:
                winreg.SetValueEx(
                    key, f"{stem} ({kind})", 0, winreg.REG_SZ, dest
                )
            ctypes.windll.gdi32.AddFontResourceW(dest)
    # fontconfig, which most Linux apps use, reads fonts from a cache
    if not sys.platform.startswith(("darwin", "win")):
        fc_cache = shutil.which("fc-cache")
        if fc_cache is not None:
            subprocess.run([fc_cache, "-f", folder], capture_output=True)
    return folder
