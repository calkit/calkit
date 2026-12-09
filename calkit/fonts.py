"""Fonts a project needs on a machine, e.g., so figures match a paper's font.

They're installed for the user, which needs no admin rights, in the folder
each platform's apps read fonts from, and found by file name in that and the
system's font folders.
"""

from __future__ import annotations

import functools
import json
import os
import shutil
import subprocess
import sys
from typing import BinaryIO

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


def read_families(path: str) -> list[str]:
    """Get the family names a font file gives itself, e.g., 'Charis SIL',
    from its name table, or none if it can't be read.
    """
    import struct

    def read_font(f: BinaryIO, offset: int) -> list[str]:
        """Read the family names of the font at an offset in the file."""
        f.seek(offset + 4)
        (n_tables,) = struct.unpack(">H", f.read(2))
        f.seek(offset + 12)
        records = f.read(16 * n_tables)
        for i in range(n_tables):
            tag, _, table_offset, _ = struct.unpack_from(
                ">4sIII", records, 16 * i
            )
            if tag == b"name":
                break
        else:
            return []
        f.seek(table_offset)
        _, n_names, strings_offset = struct.unpack(">HHH", f.read(6))
        name_records = f.read(12 * n_names)
        names = []
        for i in range(n_names):
            platform, _, _, name_id, length, string_offset = (
                struct.unpack_from(">HHHHHH", name_records, 12 * i)
            )
            # The family, and the typographic one a family with more styles
            # than regular, bold, and italic groups them under
            if name_id not in (1, 16):
                continue
            f.seek(table_offset + strings_offset + string_offset)
            names.append(
                f.read(length).decode(
                    "mac_roman" if platform == 1 else "utf-16-be",
                    errors="replace",
                )
            )
        return names

    try:
        with open(path, "rb") as f:
            # A collection holds several fonts
            if f.read(4) == b"ttcf":
                f.seek(8)
                (n_fonts,) = struct.unpack(">I", f.read(4))
                offsets = struct.unpack(f">{n_fonts}I", f.read(4 * n_fonts))
            else:
                offsets = (0,)
            families = []
            for offset in offsets:
                families += read_font(f, offset)
    except (OSError, struct.error):
        return []
    return list(dict.fromkeys(families))


@functools.cache
def get_installed_families() -> set[str]:
    """Get the family names of the fonts installed, as apps find them.

    On Linux, these come from fontconfig. Elsewhere, they're read from the
    files in the font folders, which are cached by size and modification
    time, so only new ones are read.
    """
    from calkit.core import get_user_home

    fc_list = shutil.which("fc-list")
    if not sys.platform.startswith(("darwin", "win")) and fc_list:
        out = subprocess.run(
            [fc_list, "--format", "%{family}\n"],
            capture_output=True,
            text=True,
        ).stdout
        return {
            name.strip()
            for line in out.splitlines()
            for name in line.split(",")
            if name.strip()
        }
    cache_path = os.path.join(get_user_home(), ".calkit", "font-families.json")
    try:
        with open(cache_path) as f:
            cache = json.load(f)
    except (OSError, ValueError):
        cache = {}
    # Each font file's size and modification time, with its families
    entries: dict[str, list] = {}
    for folder in get_dirs():
        for dirpath, _, fnames in os.walk(folder):
            for fname in fnames:
                if not fname.lower().endswith(EXTENSIONS):
                    continue
                path = os.path.join(dirpath, fname)
                try:
                    st = os.stat(path)
                except OSError:
                    continue
                stamp = [st.st_size, st.st_mtime_ns]
                entry = cache.get(path)
                if not isinstance(entry, list) or entry[0] != stamp:
                    entry = [stamp, read_families(path)]
                entries[path] = entry
    if entries != cache:
        try:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "w") as f:
                json.dump(entries, f)
        except OSError:
            pass
    return {name for _, names in entries.values() for name in names}


def install(paths: list[str]) -> str:
    """Copy font files into the user's font folder, returning it."""
    get_installed_families.cache_clear()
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
