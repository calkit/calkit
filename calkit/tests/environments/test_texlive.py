"""Tests for ``calkit.environments.texlive``."""

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import time

import pytest

import calkit
from calkit.environments import texlive

TLPDB = """name 00texlive.config
category TLCore
revision 1
depend frozen/1
depend release/2025

name latex-bin
category TLCore
revision 10
depend latex
depend latex-bin.ARCH
depend opt_foo:1
execute AddFormat name=pdflatex engine=pdftex options="*pdflatex.ini"
containersize 600
containerchecksum aaa
runfiles size=1
 texmf-dist/tex/latex/latex-bin/x.cfg

name latex-bin.universal-darwin
category TLCore
revision 11
containersize 300
containerchecksum bbb
binfiles arch=universal-darwin size=1
 bin/universal-darwin/pdflatex

name latex-bin.windows
category TLCore
revision 12
containersize 300
containerchecksum ccc
binfiles arch=windows size=1
 bin/windows/pdflatex.exe

name latex
category Package
revision 20
containersize 1000
containerchecksum ddd
docfiles size=1
 texmf-dist/doc/latex/base/README.md
runfiles size=2
 texmf-dist/tex/latex/base/article.cls
 texmf-dist/tex/latex/base/size10.clo

name latex-tools-dev
category Package
revision 30
containersize 10
containerchecksum eee
runfiles size=1
 texmf-dist/tex/latex-dev/tools/array.sty

name tools
category Package
revision 31
containersize 10
containerchecksum fff
runfiles size=1
 texmf-dist/tex/latex/tools/array.sty

name hyphen-english
category TLCore
revision 40
execute AddHyphen \tname=ukenglish synonyms=british,UKenglish \tfile=loadhyph-en-gb.tex
containersize 10
containerchecksum ggg
runfiles size=1
 texmf-dist/tex/generic/hyph-utf8/loadhyph/loadhyph-en-gb.tex
"""


def test_parse_and_resolve(tmp_path, monkeypatch):
    tlpdb = texlive.parse_tlpdb(TLPDB)
    assert tlpdb["latex-bin"]["revision"] == 10
    assert tlpdb["latex-bin"]["executes"] == [
        'AddFormat name=pdflatex engine=pdftex options="*pdflatex.ini"'
    ]
    # Documentation isn't kept, only what a build reads
    assert tlpdb["latex"]["runfiles"] == [
        "texmf-dist/tex/latex/base/article.cls",
        "texmf-dist/tex/latex/base/size10.clo",
    ]
    assert texlive.get_tlpdb_release(tlpdb) == 2025
    # Binaries come for each platform locked, and only those, and options
    # and virtual packages without containers aren't packages
    assert texlive.resolve_packages(
        tlpdb, ["latex-bin"], ["universal-darwin", "x86_64-linux"]
    ) == ["latex", "latex-bin", "latex-bin.universal-darwin"]
    assert texlive.resolve_packages(tlpdb, ["latex-bin"], ["windows"]) == [
        "latex",
        "latex-bin",
        "latex-bin.windows",
    ]
    with pytest.raises(ValueError, match="Unknown TeX Live package"):
        texlive.resolve_packages(tlpdb, ["nope"], ["windows"])
    # Named as CTAN capitalizes it
    with pytest.raises(ValueError, match="did you mean 'latex' for 'LaTeX'"):
        texlive.resolve_packages(tlpdb, ["LaTeX"], ["windows"])
    # A program a package runs comes with it, e.g., biblatex's Biber
    assert "tools" not in texlive.resolve_packages(tlpdb, ["latex"], [])
    with monkeypatch.context() as m:
        m.setattr(texlive, "EXTRA_DEPENDS", {"latex": ["tools"]})
        assert "tools" in texlive.resolve_packages(tlpdb, ["latex"], [])
    # A package with a dot in its name isn't mistaken for a platform's
    assert texlive.get_package_platform("texlive.infra") is None
    assert texlive.get_package_platform("tlperl.windows") == "windows"
    # The spec hash changes with what the lock is resolved from, not with
    # how the spec is written
    a = texlive.calc_spec_hash({"kind": "texlive", "packages": ["b", "a"]})
    b = texlive.calc_spec_hash({"kind": "texlive", "packages": ["a", "b"]})
    c = texlive.calc_spec_hash({"kind": "texlive", "packages": ["a"]})
    assert a == b != c
    # Locks are only for the platform packages that belong to a platform
    lock = {
        "packages": {
            "latex": {"revision": 20},
            "latex-bin.windows": {"revision": 12},
            "latex-bin.universal-darwin": {"revision": 11},
        }
    }
    assert sorted(texlive.get_platform_packages(lock, "windows")) == [
        "latex",
        "latex-bin.windows",
    ]
    # Two locks with the same packages for a platform share an environment
    assert texlive.calc_view_hash(lock, "windows") == texlive.calc_view_hash(
        {"packages": {**lock["packages"], "x.universal-darwin": {}}},
        "windows",
    )
    # A missing file is found in the database the lock came from, and a
    # release's copy wins over the development format's
    monkeypatch.setattr(
        texlive, "load_tlpdb", lambda repository, max_age_s=0: tlpdb
    )
    assert texlive.find_packages_for_files(
        {"repository_url": "x"}, ["array.sty", "article.cls", "nope.sty"]
    ) == {"array.sty": "tools", "article.cls": "latex"}
    # T1-encoded Computer Modern's outlines are cm-super's, under other
    # names, where the release has it
    lock = {"repository_url": "x"}
    pfbs = ["ecrm1000.pfb", "tcbx1200.pfb", "pcrr8a.pfb"]
    assert texlive.find_packages_for_files(lock, pfbs) == {}
    monkeypatch.setattr(
        texlive,
        "load_tlpdb",
        lambda repository, max_age_s=0: tlpdb | {"cm-super": {"runfiles": []}},
    )
    assert texlive.find_packages_for_files(lock, pfbs) == {
        "ecrm1000.pfb": "cm-super",
        "tcbx1200.pfb": "cm-super",
    }
    # The standard PostScript fonts' outlines are URW's, which
    # texlive-scripts maps them to
    monkeypatch.setattr(
        texlive,
        "load_tlpdb",
        lambda repository, max_age_s=0: (
            tlpdb | {"texlive-scripts": {"runfiles": [], "executes": []}}
        ),
    )
    assert texlive.find_packages_for_files(
        lock, ["phvr8r.pfb", "pzdr.pfb", "palatino.pfb"]
    ) == {"phvr8r.pfb": "texlive-scripts", "pzdr.pfb": "texlive-scripts"}
    # A language's hyphenation patterns are found by its name or a synonym
    assert texlive.find_hyphenation_packages(
        lock, ["British", "english", "klingon"]
    ) == {"loadhyph-en-gb.tex": "hyphen-english"}
    assert texlive.find_hyphenation_packages(lock, ["ukenglish"]) == {
        "loadhyph-en-gb.tex": "hyphen-english"
    }
    assert texlive.find_hyphenation_packages(lock, ["english"]) == {}
    # Packages a build adds go in the lock, not the spec, and relocking
    # keeps them, unless the spec has them or the release doesn't
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(texlive, "BASE_PACKAGES", ["latex-bin"])
    monkeypatch.setattr(texlive, "get_repository_url", lambda env: "x")
    env = {"kind": "texlive", "platforms": ["windows"]}
    calkit.save_calkit_info({"environments": {"tex": env}})
    lock_fpath = texlive.get_lock_fpath("tex", env)
    texlive.write_lock(texlive.create_lock(env), lock_fpath)
    assert texlive.add_packages("tex", env, ["tools", "latex"]) == ["tools"]
    assert texlive.add_packages("tex", env, ["tools"]) == []
    lock = texlive.read_lock(lock_fpath)
    assert lock is not None
    assert lock["added"] == ["tools"]
    assert sorted(lock["packages"]) == [
        "latex",
        "latex-bin",
        "latex-bin.windows",
        "tools",
    ]
    assert calkit.load_calkit_info()["environments"]["tex"] == env
    relocked = texlive.create_lock(
        {**env, "packages": ["latex-tools-dev"]},
        added=lock["added"] + ["latex-tools-dev", "gone"],
    )
    assert relocked["added"] == ["tools"]
    assert {"tools", "latex-tools-dev"} <= set(relocked["packages"])
    # A switch is resolved to the TeX Live environment it picks here
    calkit.save_calkit_info(
        {
            "environments": {
                "tex": env,
                "py": {"kind": "uv", "path": "pyproject.toml"},
                "any": {"kind": "switch", "switch": [{"use": "tex"}]},
                "inline": {"kind": "switch", "switch": [{"use": env}]},
            }
        }
    )
    assert texlive.get_selected_env("tex") == ("tex", env)
    assert texlive.get_selected_env("any") == ("tex", env)
    assert texlive.get_selected_env("inline") == ("inline.1", env)
    assert texlive.get_selected_env("py") is None
    assert texlive.get_selected_env("nope") is None
    assert texlive.get_selected_env(None) is None
    # Only a release the archive doesn't have falls back to the moving
    # repository; any other failure is reported, rather than unpinning
    import requests

    monkeypatch.undo()

    def head(status):
        def fake_head(url, **kwargs):
            resp = requests.Response()
            resp.status_code = status
            resp.url = url
            return resp

        return fake_head

    waits: list[float] = []
    monkeypatch.setattr(time, "sleep", waits.append)
    frozen = texlive.FROZEN_REPOSITORY_TEMPLATE.format(release=2025)
    for status, expected in [
        (200, frozen),
        (404, texlive.CURRENT_REPOSITORY),
        (403, None),
    ]:
        monkeypatch.setattr(requests, "head", head(status))
        if expected is None:
            with pytest.raises(requests.HTTPError):
                texlive.get_repository_url({"release": 2025})
        else:
            assert texlive.get_repository_url({"release": 2025}) == expected
    assert waits == []
    # A busy server, or a dropped connection, is tried again, waiting
    # longer each time, before it's reported
    monkeypatch.setattr(requests, "head", head(503))
    with pytest.raises(requests.HTTPError):
        texlive.get_repository_url({"release": 2025})
    assert waits == [2, 4, 8, 16]
    waits.clear()
    outcomes: list = [requests.ConnectionError("dropped"), 503, 200]

    def flaky_head(url, **kwargs):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return head(outcome)(url, **kwargs)

    monkeypatch.setattr(requests, "head", flaky_head)
    assert texlive.get_repository_url({"release": 2025}) == frozen
    assert waits == [2, 4] and outcomes == []
    # A database's mirror is resolved once, not once per try at the database
    monkeypatch.setenv("CALKIT_USER_HOME", str(tmp_path / "home"))
    head_urls = []

    def busy_head(url, **kwargs):
        head_urls.append(url)
        return head(503)(url, **kwargs)

    monkeypatch.setattr(requests, "head", busy_head)
    waits.clear()
    with pytest.raises(requests.HTTPError):
        texlive.load_tlpdb("https://repo.example/tlnet")
    assert len(head_urls) == 5 and waits == [2, 4, 8, 16]
    # So is a package whose download stops partway, from its start
    container = io.BytesIO()
    with tarfile.open(fileobj=container, mode="w:xz") as tf:
        data = b"% pkg"
        info = tarfile.TarInfo("tex/latex/pkg/pkg.sty")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    content = container.getvalue()
    attempts = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size):
            yield content[:10]
            if len(attempts) < 3:
                raise requests.exceptions.ChunkedEncodingError("cut off")
            yield content[10:]

    def fake_get(self, url, **kwargs):
        attempts.append(url)
        if len(attempts) == 1:
            raise requests.ConnectionError("dropped")
        return FakeResponse()

    monkeypatch.setattr(requests.Session, "get", fake_get)
    monkeypatch.setattr(texlive, "resolve_mirror", lambda repository: "x")
    waits.clear()
    packages = {
        "pkg": {
            "revision": 1,
            "size": len(content),
            "sha512": hashlib.sha512(content).hexdigest(),
        }
    }
    assert texlive.install_packages(packages, "x") == ["pkg"]
    assert attempts == ["x/archive/pkg.tar.xz"] * 3 and waits == [2, 4]
    pkg_dir = texlive.get_package_dir("pkg", 1)
    with open(os.path.join(pkg_dir, "tex/latex/pkg/pkg.sty")) as f:
        assert f.read() == "% pkg"
    assert texlive.install_packages(packages, "x") == []
    # Musl Linux is told from its loader, since its libc reports nothing
    import glob
    import platform

    monkeypatch.setattr(texlive.sys, "platform", "linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(platform, "libc_ver", lambda: ("", ""))
    monkeypatch.setattr(glob, "glob", lambda pattern: [])
    assert texlive.get_platform() == "x86_64-linux"
    monkeypatch.setattr(glob, "glob", lambda pattern: [pattern])
    assert texlive.get_platform() == "x86_64-linuxmusl"


def test_extract_container(tmp_path, monkeypatch):
    def make_container(path, members):
        with tarfile.open(path, "w:xz") as tf:
            for name, content in members.items():
                info = tarfile.TarInfo(name)
                if isinstance(content, tuple):
                    info.type = tarfile.SYMTYPE
                    info.linkname = content[0]
                    tf.addfile(info)
                    continue
                data = content.encode()
                info.size = len(data)
                info.mode = 0o755 if name.startswith("bin/") else 0o644
                tf.addfile(info, io.BytesIO(data))

    # A relocatable package's files go under texmf-dist, with a database
    make_container(
        tmp_path / "amsmath.tar.xz",
        {
            "tex/latex/amsmath/amsmath.sty": "% amsmath",
            "tlpkg/tlpobj/amsmath.tlpobj": "name amsmath\nrelocated 1\n",
        },
    )
    dest = tmp_path / "amsmath"
    dest.mkdir()
    texlive.extract_container(str(tmp_path / "amsmath.tar.xz"), str(dest))
    assert (dest / "texmf-dist/tex/latex/amsmath/amsmath.sty").is_file()
    assert (dest / "tlpkg/tlpobj/amsmath.tlpobj").is_file()
    with open(dest / "texmf-dist/ls-R") as f:
        ls_r = f.read()
    assert ls_r.startswith("% ls-R -- filename database for kpathsea")
    assert "./tex/latex/amsmath:\namsmath.sty\n" in ls_r
    # A platform package keeps its layout, and its links into other packages
    members: dict = {"bin/universal-darwin/pdftex": "binary"}
    if sys.platform != "win32":
        members["bin/universal-darwin/pdflatex"] = ("pdftex",)
    make_container(tmp_path / "pdftex.tar.xz", members)
    dest = tmp_path / "pdftex"
    dest.mkdir()
    texlive.extract_container(str(tmp_path / "pdftex.tar.xz"), str(dest))
    assert (dest / "bin/universal-darwin/pdftex").is_file()
    if sys.platform != "win32":
        assert os.access(dest / "bin/universal-darwin/pdftex", os.X_OK)
        assert os.readlink(dest / "bin/universal-darwin/pdflatex") == "pdftex"
    # Nothing is written outside the destination
    make_container(tmp_path / "evil.tar.xz", {"../evil.sty": "x"})
    dest = tmp_path / "evil"
    dest.mkdir()
    with pytest.raises(ValueError, match="Unsafe path"):
        texlive.extract_container(str(tmp_path / "evil.tar.xz"), str(dest))
    assert not (tmp_path / "evil.sty").exists()
    # Nor through a link pointing outside it
    if sys.platform != "win32":
        for i, link in enumerate(["../outside", "/tmp"]):
            make_container(tmp_path / "link.tar.xz", {"texmf-dist": (link,)})
            dest = tmp_path / f"link{i}"
            dest.mkdir()
            with pytest.raises(ValueError, match="Unsafe link"):
                texlive.extract_container(
                    str(tmp_path / "link.tar.xz"), str(dest)
                )
            assert not (dest / "texmf-dist").is_symlink()
    # A universal macOS program that unpacks itself with lipo, as Biber's
    # does, is replaced by its slice for this machine, kept in the store
    import platform
    import struct

    monkeypatch.setenv("CALKIT_USER_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    slices = [b"x86 -extract_family", b"arm -extract_family"]
    header = struct.pack(">II", 0xCAFEBABE, 2)
    offset = 4096
    for cpu_type, data in zip([0x01000007, 0x0100000C], slices):
        header += struct.pack(">iiIII", cpu_type, 0, offset, len(data), 12)
        offset += 4096
    fat = header.ljust(4096, b"\0")
    fat += slices[0].ljust(4096, b"\0") + slices[1]
    (tmp_path / "biber").write_bytes(fat)
    thin = texlive.get_thin_program_fpath(str(tmp_path / "biber"))
    assert thin.startswith(str(tmp_path / "home"))
    with open(thin, "rb") as f:
        assert f.read() == slices[1]
    assert texlive.get_thin_program_fpath(str(tmp_path / "biber")) == thin
    # Other universal programs run as they are, as does anything else
    (tmp_path / "luatex").write_bytes(fat.replace(b"-extract_family", b"x"))
    for name in ["luatex", "amsmath/texmf-dist/ls-R"]:
        fpath = str(tmp_path / name)
        assert texlive.get_thin_program_fpath(fpath) == fpath


def test_create_language_files_and_font_maps(tmp_path):
    def make_pkg(name, executes, files):
        pkg_dir = tmp_path / "pkgs" / name
        (pkg_dir / "tlpkg" / "tlpobj").mkdir(parents=True)
        with open(pkg_dir / "tlpkg" / "tlpobj" / f"{name}.tlpobj", "w") as f:
            f.write(f"name {name}\n")
            f.writelines(f"execute {e}\n" for e in executes)
        for rel, content in files.items():
            path = pkg_dir / "texmf-dist" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        return str(pkg_dir)

    config = "tex/generic/config/"
    pkg_dirs = {
        "hyphen-base": make_pkg(
            "hyphen-base",
            [],
            {
                config + "language.us": "english hyphen.tex\n",
                config + "language.us.def": "%% language.def\n",
                config + "language.us.lua": "return {\n",
            },
        ),
        "hyphen-german": make_pkg(
            "hyphen-german",
            [
                "AddHyphen name=german synonyms=deutsch lefthyphenmin=2 "
                "righthyphenmin=2 file=loadhyph-de.tex "
                "file_patterns=hyph-de.pat.txt file_exceptions=",
                "AddHyphen name=ngerman databases=dat lefthyphenmin=2 "
                "righthyphenmin=2 file=dehyphn.tex",
            ],
            {},
        ),
        "cm": make_pkg(
            "cm",
            ["addMap cm.map"],
            {
                "fonts/map/dvips/cm/cm.map": "% comment\n"
                "cmr10 CMR10 <cmr10.pfb\ncmbx10 CMBX10 <cmbx10.pfb\n"
            },
        ),
        "ams": make_pkg(
            "ams",
            ["addMixedMap ams.map"],
            {
                "fonts/map/dvips/ams/ams.map": "cmr10 Other <other.pfb\n"
                "msam10 MSAM10 <msam10.pfb\n"
            },
        ),
    }
    out = tmp_path / "var"
    contents = texlive.create_language_files(pkg_dirs, str(out))
    dat = (out / config / "language.dat").read_text()
    assert dat == contents["language.dat"]
    assert "english hyphen.tex\n% from hyphen-german:\n" in dat
    assert "german loadhyph-de.tex\n=deutsch\nngerman dehyphn.tex\n" in dat
    # Each database only gets the languages that say they belong in it, and
    # language.def keeps its identifying first line
    dfn = contents["language.def"]
    assert dfn.startswith("%% language.def\n")
    assert "\\addlanguage{deutsch}{loadhyph-de.tex}{}{2}{2}" in dfn
    assert "ngerman" not in dfn
    assert dfn.rstrip().endswith("last line of the file.")
    lua = contents["language.dat.lua"]
    assert "\t['german'] = {\n" in lua
    assert "\t\tpatterns = 'hyph-de.pat.txt',\n" in lua
    assert "hyphenation" not in lua
    assert lua.endswith("}\n")
    texlive.create_font_maps(pkg_dirs, str(out))
    pdftex_map = (out / "fonts/map/pdftex/updmap/pdftex.map").read_text()
    # Packages are read in order of name, and the first entry for a font
    # wins, with comments left out
    assert pdftex_map.splitlines()[1:] == [
        "cmr10 Other <other.pfb",
        "msam10 MSAM10 <msam10.pfb",
        "cmbx10 CMBX10 <cmbx10.pfb",
    ]
    assert (out / "fonts/map/dvips/updmap/psfonts.map").is_file()
    # The standard PostScript fonts are mapped to their URW outlines first,
    # as updmap's default LW35 setting does, e.g., helvet's phvr8r
    phvr8r = (
        'phvr8r NimbusSanL-Regu "TeXBase1Encoding ReEncodeFont" <8r.enc '
        "<uhvr8a.pfb"
    )
    pkg_dirs |= {
        "helvetic": make_pkg(
            "helvetic",
            ["addMap uhv.map"],
            {
                "fonts/map/dvips/helvetic/uhv.map": phvr8r.replace(
                    "phvr8r", "uhvr8r"
                )
                + "\n"
            },
        ),
        "texlive-scripts": make_pkg(
            "texlive-scripts",
            ["addMap mathpple.map"],
            {
                "fonts/map/dvips/tetex/ps2pk35.map": "% LW35\n"
                + phvr8r
                + "\ncmr10 LW35 <lw35.pfb\n",
                "fonts/map/dvips/tetex/mathpple.map": "fplmr Mathpple\n",
            },
        ),
    }
    texlive.create_font_maps(pkg_dirs, str(out))
    for rel in ["pdftex/updmap/pdftex.map", "dvips/updmap/psfonts.map"]:
        assert (out / "fonts/map" / rel).read_text().splitlines()[1:] == [
            phvr8r,
            "cmr10 LW35 <lw35.pfb",
            "msam10 MSAM10 <msam10.pfb",
            "cmbx10 CMBX10 <cmbx10.pfb",
            phvr8r.replace("phvr8r", "uhvr8r"),
            "fplmr Mathpple",
        ]
    # A standard PostScript font package brings that map and encoding
    tlpdb = texlive.parse_tlpdb(TLPDB)
    for name in ["helvetic", "texlive-scripts", "dvips"]:
        tlpdb[name] = {"depends": [], "sha512": name}
    assert texlive.resolve_packages(tlpdb, ["helvetic"], []) == [
        "dvips",
        "helvetic",
        "texlive-scripts",
    ]


@pytest.mark.xdist_group("texlive")
def test_check_and_run(tmp_dir, texlive_user_home, monkeypatch, capsys):
    monkeypatch.setenv("CALKIT_USER_HOME", texlive_user_home)
    env: dict = {"kind": "texlive"}
    calkit.save_calkit_info({"environments": {"tex": env}})
    # Locking resolves the base packages for every platform, and checking
    # installs this platform's and assembles them
    view_dir = texlive.check("tex", env)
    lock_fpath = os.path.join(".calkit", "env-locks", "tex.json")
    lock = texlive.read_lock(lock_fpath)
    assert lock is not None
    assert lock["release"] == texlive.DEFAULT_RELEASE
    assert lock["platforms"] == texlive.DEFAULT_LOCK_PLATFORMS
    for name in texlive.BASE_PACKAGES:
        assert name in lock["packages"]
    assert "pdftex.windows" in lock["packages"]
    assert "pdftex.x86_64-linux" in lock["packages"]
    platform = texlive.get_platform()
    assert view_dir == texlive.get_view_dir(lock, platform)
    # Warming from the spec alone, e.g., in an image, assembles the same
    # environment without writing a lock
    os.remove(lock_fpath)
    assert texlive.warm(env) == view_dir
    assert not os.path.exists(lock_fpath)
    assert texlive.check("tex", env) == view_dir
    # Its programs find its own configuration, with nothing from elsewhere
    # on the machine, e.g., a user's own texmf tree
    exe = ".exe" if platform == "windows" else ""
    out = subprocess.run(
        [
            os.path.join(view_dir, "bin", platform, "kpsewhich" + exe),
            "-var-value",
            "TEXMFHOME",
        ],
        env=texlive.get_run_env_vars(view_dir),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert out.replace("\\", "/").startswith(view_dir.replace("\\", "/"))
    # Search paths set on the machine are dropped too, including ones for
    # one program
    monkeypatch.setenv("TEXINPUTS", "/elsewhere:")
    monkeypatch.setenv("TEXINPUTS.xelatex", "/elsewhere:")
    monkeypatch.setenv("osfontdir_lualatex", "/elsewhere")
    monkeypatch.setenv("TEXINPUTSX", "kept")
    env_vars = texlive.get_run_env_vars(view_dir)
    for name in ["TEXINPUTS", "TEXINPUTS.xelatex", "osfontdir_lualatex"]:
        assert name not in env_vars
    assert env_vars["TEXINPUTSX"] == "kept"
    out = subprocess.run(
        [
            os.path.join(view_dir, "bin", platform, "kpsewhich" + exe),
            "-progname=xelatex",
            "-var-value",
            "TEXINPUTS",
        ],
        env=env_vars,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "elsewhere" not in out
    # XeTeX's fontconfig is pointed at the environment's fonts alone
    fonts_conf = texlive.get_run_env_vars(view_dir)["FONTCONFIG_FILE"]
    with open(fonts_conf) as f:
        conf = f.read()
    assert "/amsfonts/" in conf and "/usr/share/fonts" not in conf
    assert f"<cachedir>{view_dir.replace(os.sep, '/')}/" in conf
    # Checking a ready environment reads its lock and nothing else
    started = time.perf_counter()
    for _ in range(10):
        texlive.check("tex", env)
    assert (time.perf_counter() - started) / 10 < 0.05
    with open(lock_fpath) as f:
        assert json.load(f) == lock
    # Documents compile with pdfLaTeX and LuaLaTeX
    with open("doc.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\usepackage{graphicx}\n"
            "\\begin{document}\nHello, $x^2$.\n\\end{document}\n"
        )
    for engine in ["-pdf", "-lualatex"]:
        assert not texlive.run(view_dir, ["latexmk", "-C"])
        status = texlive.run(
            view_dir,
            ["latexmk", engine, "-interaction=nonstopmode", "doc.tex"],
        )
        assert status == 0, engine
        assert os.path.isfile("doc.pdf")
    # A document naming a package the environment lacks gets it added to
    # the lock, and the environment assembled again reuses the store
    with open("doc2.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\usepackage{booktabs}\n"
            "\\begin{document}\n\\begin{tabular}{l}\\toprule a\\\\\n"
            "\\bottomrule\\end{tabular}\n\\end{document}\n"
        )
    formats_dir = os.path.join(texlive.get_store_dir(), "formats")
    formats_before = sorted(os.listdir(formats_dir))
    added = texlive.add_document_packages("tex", env, "doc2.tex")
    assert added == {"booktabs.sty": "booktabs"}
    assert texlive.add_document_packages("tex", env, "doc2.tex") == {}
    assert texlive.add_packages("tex", env, ["booktabs", "latex-bin"]) == []
    assert "packages" not in calkit.load_calkit_info()["environments"]["tex"]
    lock = texlive.read_lock(lock_fpath)
    assert lock is not None
    assert lock["added"] == ["booktabs"]
    # Relocking keeps what builds added
    assert texlive.relock("tex", env)["added"] == ["booktabs"]
    assert texlive.read_lock(lock_fpath) == lock
    new_view_dir = texlive.check("tex", env)
    assert new_view_dir != view_dir
    assert os.path.isdir(view_dir)
    assert sorted(os.listdir(formats_dir)) == formats_before
    assert not texlive.run(
        new_view_dir, ["pdflatex", "-interaction=nonstopmode", "doc2.tex"]
    )
    # Rebuilding assembles the environment again from the store
    assert texlive.check("tex", env, rebuild=True) == new_view_dir
    # A format other than LaTeX's that fails to build is skipped, as fmtutil
    # does, while one of LaTeX's fails the assembly, leaving nothing behind
    read_executes = texlive.read_executes

    def add_format(name):
        def read(pkg_dir):
            executes = read_executes(pkg_dir)
            if os.path.basename(os.path.dirname(pkg_dir)) == "latex-bin":
                executes.append(
                    f"AddFormat name={name} engine=pdftex "
                    'options="-etex calkit-nonexistent.ini"'
                )
            return executes

        return read

    monkeypatch.setattr(texlive, "read_executes", add_format("ckbogus"))
    assert texlive.check("tex", env, rebuild=True) == new_view_dir
    assert "skipping it; TeX format ckbogus failed" in capsys.readouterr().err
    monkeypatch.setattr(texlive, "read_executes", add_format("latex"))
    with pytest.raises(RuntimeError, match="TeX format latex failed"):
        texlive.check("tex", env, rebuild=True)
    envs_dir = os.path.join(texlive.get_store_dir(), "envs")
    assert not [d for d in os.listdir(envs_dir) if d.startswith("tmp")]
    monkeypatch.setattr(texlive, "read_executes", read_executes)
    assert texlive.check("tex", env) == new_view_dir
    # The project's own classes and packages are read for what they load,
    # babel's languages included, and so are the packages added for them
    with open("journal.cls", "w") as f:
        f.write(
            "\\LoadClass{article}\n\\RequirePackage[american]{babel}\n"
            "\\RequirePackage{journal-links}\n"
        )
    with open("journal-links.sty", "w") as f:
        f.write("\\RequirePackage{xurl}\n")
    with open("doc3.tex", "w") as f:
        f.write(
            "\\documentclass{journal}\n\\begin{document}\n"
            "\\url{https://calkit.org}\n\\end{document}\n"
        )
    assert texlive.add_document_packages("tex", env, "doc3.tex") == {
        "american.ldf": "babel-english",
        "xurl.sty": "xurl",
        "url.sty": "url",
    }
    assert not texlive.run(
        texlive.check("tex", env),
        ["pdflatex", "-interaction=nonstopmode", "doc3.tex"],
    )
    # A language the document gives its class reaches the class's babel,
    # and gets its hyphenation patterns
    with open("journal2.cls", "w") as f:
        f.write("\\LoadClass{article}\n\\RequirePackage{babel}\n")
    with open("doc4.tex", "w") as f:
        f.write(
            "\\documentclass[ngerman]{journal2}\n\\begin{document}\n"
            "Farbe\n\\end{document}\n"
        )
    assert texlive.add_document_packages("tex", env, "doc4.tex") == {
        "ngerman.ldf": "babel-german",
        "loadhyph-de-1996.tex": "hyphen-german",
    }
    assert not texlive.run(
        texlive.check("tex", env),
        ["pdflatex", "-interaction=nonstopmode", "doc4.tex"],
    )
    # Two styles of one name in different folders are each read
    for folder, package in [("a", "lipsum"), ("b", "blindtext")]:
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "lang.sty"), "w") as f:
            f.write(f"\\RequirePackage{{{package}}}\n")
    with open("doc5.tex", "w") as f:
        f.write(
            "\\documentclass{article}\n\\usepackage{a/lang,b/lang}\n"
            "\\begin{document}\nText\n\\end{document}\n"
        )
    added = texlive.add_document_packages("tex", env, "doc5.tex")
    assert added["lipsum.sty"] == "lipsum"
    assert added["blindtext.sty"] == "blindtext"
    assert not texlive.run(
        texlive.check("tex", env),
        ["pdflatex", "-interaction=nonstopmode", "doc5.tex"],
    )


def test_pandoc(tmp_path, monkeypatch):
    import platform
    import zipfile

    import requests

    monkeypatch.setattr(texlive, "get_store_dir", lambda: str(tmp_path))
    # Environments without pandoc lock and assemble as before it
    env = {"release": 2025}
    lock: dict = {"packages": {}}
    assert texlive.calc_spec_hash(env) != texlive.calc_spec_hash(
        env | {"pandoc": "3.12"}
    )
    assert texlive.calc_spec_hash(env) == texlive.calc_spec_hash(
        env | {"pandoc": None}
    )
    # True means Calkit's default, which the lock pins
    assert texlive.get_pandoc_version({"pandoc": True}) == (
        texlive.DEFAULT_PANDOC_VERSION
    )
    assert texlive.get_pandoc_version({"pandoc": "3.10"}) == "3.10"
    view_hash = texlive.calc_view_hash(lock, "x86_64-linux")
    assert view_hash != texlive.calc_view_hash(
        lock | {"pandoc": {"version": "3.12"}}, "x86_64-linux"
    )
    # Each platform's build is pinned with its SHA-256 from GitHub's API
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        data = b"#!/bin/sh\necho pandoc 3.12\n"
        info = tarfile.TarInfo("pandoc-3.12/bin/pandoc")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w") as zf:
        zf.writestr("pandoc-3.12-arm64/bin/pandoc", b"mac pandoc")
    archives = {
        "linux-amd64.tar.gz": tar_buf.getvalue(),
        "arm64-macOS.zip": zip_buf.getvalue(),
        "x86_64-macOS.zip": zip_buf.getvalue(),
    }
    assets = [
        {
            "name": f"pandoc-3.12-{suffix}",
            "browser_download_url": f"https://x/{suffix}",
            "digest": "sha256:" + hashlib.sha256(content).hexdigest(),
        }
        for suffix, content in archives.items()
    ]
    gets: list[str] = []

    def fake_get(url, **kwargs):
        gets.append(url)
        resp = requests.Response()
        resp.status_code = 200
        if url == texlive.PANDOC_RELEASE_API.format("3.12"):
            resp._content = json.dumps({"assets": assets}).encode()
        elif url.startswith("https://x/"):
            resp._content = archives[url.removeprefix("https://x/")]
        else:
            resp.status_code = 404
        return resp

    monkeypatch.setattr(requests, "get", fake_get)
    pandoc = texlive.lock_pandoc("3.12", ["x86_64-linux", "universal-darwin"])
    assert pandoc["version"] == "3.12"
    assert sorted(pandoc["files"]) == [
        "arm64-macOS.zip",
        "linux-amd64.tar.gz",
        "x86_64-macOS.zip",
    ]
    with pytest.raises(ValueError, match="isn't a pandoc release"):
        texlive.lock_pandoc("0.1", ["x86_64-linux"])
    with pytest.raises(ValueError, match="no checksummed windows"):
        texlive.lock_pandoc("3.12", ["windows"])
    # Downloaded once into the store and linked among the programs; a Mac
    # gets its own architecture's build
    for plat, machine, expected in [
        ("x86_64-linux", "x86_64", data),
        ("universal-darwin", "arm64", b"mac pandoc"),
    ]:
        monkeypatch.setattr(platform, "machine", lambda: machine)
        view_dir = str(tmp_path / plat)
        gets.clear()
        texlive.link_pandoc({"pandoc": pandoc}, view_dir, plat)
        texlive.link_pandoc({"pandoc": pandoc}, view_dir, plat)
        with open(os.path.join(view_dir, "bin", plat, "pandoc"), "rb") as f:
            assert f.read() == expected
        assert len(gets) == 1
    # Nothing without pandoc in the lock, and a download that doesn't match
    # its lock is refused
    texlive.link_pandoc({}, str(tmp_path / "none"), "x86_64-linux")
    assert not os.path.exists(tmp_path / "none")
    bad = {
        "version": "3.12",
        "files": {
            "linux-amd64.tar.gz": {
                "url": "https://x/linux-amd64.tar.gz",
                "sha256": "0" * 64,
            }
        },
    }
    with pytest.raises(ValueError, match="doesn't match"):
        texlive.install_pandoc(bad, "x86_64-linux")
    # Adding pandoc to a locked environment keeps its packages' revisions,
    # rather than resolving them again, as does changing its version
    monkeypatch.setattr(texlive, "get_platform", lambda: "x86_64-linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")

    def fail_relock(*args, **kwargs):
        raise AssertionError("relocked")

    monkeypatch.setattr(texlive, "relock", fail_relock)
    project = tmp_path / "project"
    project.mkdir()
    env = {"kind": "texlive", "release": 2025}
    old = {
        "lock_format": texlive.LOCK_FORMAT_VERSION,
        "spec_hash": texlive.calc_spec_hash(env),
        "platforms": ["x86_64-linux"],
        "packages": {"amsmath": {"revision": 1, "size": 1, "sha512": "x"}},
    }
    lock_fpath = texlive.get_lock_fpath("tex", env, wdir=str(project))
    for pandoc in [True, "3.12"]:
        texlive.write_lock(old, lock_fpath)
        env_now = env | {"pandoc": pandoc}
        view_dir = texlive.get_view_dir(
            old | {"pandoc": {"version": "3.12"}}, "x86_64-linux"
        )
        os.makedirs(view_dir, exist_ok=True)
        open(os.path.join(view_dir, texlive.COMPLETE_MARKER), "w").close()
        texlive.check("tex", env_now, wdir=str(project))
        new = texlive.read_lock(lock_fpath)
        assert new is not None
        assert new["packages"] == old["packages"]
        assert new["spec_hash"] == texlive.calc_spec_hash(env_now)
        assert new["pandoc"]["version"] == "3.12"
        old = new
