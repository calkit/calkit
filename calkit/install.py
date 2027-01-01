"""Registry of native install scripts for common Calkit dependencies.

When an ``app`` requirement is missing during ``calkit check reqs``
(or ``calkit run`` preflight), we look up the app here and -- on an
interactive TTY -- offer to run the upstream installer for the current
platform so users don't have to leave the terminal to satisfy a fresh
clone's requirements.

Each entry pairs an install command with the directory the installer
writes the binary into, so we can prepend that directory to ``PATH`` for
the rest of this process. That way the very next dependency check (and
the pipeline itself) sees the newly-installed tool without requiring a
shell restart.

Installing is always opt-in: nothing here runs without the user saying
yes, or passing ``--yes`` to ``calkit install``. Every install Calkit
performs is recorded in ``~/.calkit/installed.json`` so there's a record
of what it changed on the machine.

Entries are keyed by the binary the app provides, since that's both what
a project declares as an ``app`` requirement and what we check for
afterward. Where a platform's package manager is the sensible way in
(Homebrew on macOS, winget on Windows), the entry names it in
``requires`` so it's installed first.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
from typing import Literal, TypedDict

from calkit.office import OFFICE_APPS


class _InstallerRequired(TypedDict):
    script: str
    # Directory (or directories) the installer writes the new binary into;
    # prepended to ``PATH`` so the in-process re-check can find it. May use
    # ``~``, environment variables, and a glob for versioned directories.
    path_add: str | list[str]


class Installer(_InstallerRequired, total=False):
    # Registry apps that must be present first, e.g., Homebrew before
    # anything installed through it
    requires: list[str]
    # What to look for afterward, when it isn't named after the app
    binary: str


# ``unix`` is the fallback for both ``mac`` and ``linux`` when an entry
# doesn't need to tell them apart
Platform = Literal["mac", "linux", "windows", "unix"]

# Homebrew's prefix differs between Apple Silicon and Intel
_BREW_BINS = ["/opt/homebrew/bin", "/usr/local/bin"]
_WINGET = (
    "winget install -e --accept-source-agreements "
    "--accept-package-agreements --id "
)


# rustup installs the whole Rust toolchain (cargo + rustc); juliaup
# installs julia. Defined out-of-band so the binary-name aliases below
# share the same dict by reference and stay in lockstep.
_RUSTUP_INSTALLER: dict[Platform, Installer] = {
    "unix": {
        "script": (
            "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs "
            "| sh -s -- -y --default-toolchain stable"
        ),
        "path_add": "~/.cargo/bin",
    },
    "windows": {
        # winget is the path of least resistance on modern Windows; the
        # upstream rustup-init.exe download is not a one-liner.
        "script": _WINGET + "Rustlang.Rustup",
        "path_add": "~\\.cargo\\bin",
    },
}
_JULIAUP_INSTALLER: dict[Platform, Installer] = {
    "unix": {
        "script": "curl -fsSL https://install.julialang.org | sh -s -- -y",
        "path_add": "~/.juliaup/bin",
    },
    "windows": {
        "script": _WINGET + "Julialang.Juliaup",
        "path_add": "~\\.juliaup\\bin",
    },
}
# Miniforge in batch mode, into the default prefix and without touching
# shell startup files; Calkit finds conda by its usual locations, so no
# ``conda init`` is needed
_MINIFORGE_INSTALLER: dict[Platform, Installer] = {
    "unix": {
        "script": (
            'curl -fsSL -o "${TMPDIR:-/tmp}/Miniforge3.sh" '
            '"https://github.com/conda-forge/miniforge/releases/latest/'
            'download/Miniforge3-$(uname)-$(uname -m).sh" '
            '&& bash "${TMPDIR:-/tmp}/Miniforge3.sh" -b -p "$HOME/miniforge3"'
        ),
        "path_add": "~/miniforge3/bin",
    },
    "windows": {
        "script": (
            "powershell -ExecutionPolicy ByPass -c "
            '"irm -OutFile $env:TEMP\\Miniforge3.exe '
            "https://github.com/conda-forge/miniforge/releases/latest/"
            "download/Miniforge3-Windows-x86_64.exe; "
            "Start-Process -Wait $env:TEMP\\Miniforge3.exe -ArgumentList "
            "'/S','/InstallationType=JustMe','/RegisterPython=0',"
            "('/D=' + $env:USERPROFILE + '\\miniforge3')\""
        ),
        "path_add": "~\\miniforge3\\condabin",
    },
}
_R_INSTALLER: dict[Platform, Installer] = {
    "mac": {
        "script": "brew install --cask r",
        "path_add": _BREW_BINS,
        "requires": ["brew"],
    },
    "windows": {
        "script": _WINGET + "RProject.R",
        # The R installer doesn't add itself to PATH, and the directory is
        # versioned
        "path_add": "%ProgramFiles%\\R\\R-*\\bin",
    },
}

# Each platform's usual way, which puts it where shells look; on Linux nvm,
# as nodejs.org recommends, since distributions' packages are often old,
# and its installer adds it to the shell's startup file. nvm installs into
# NVM_DIR, or under XDG_CONFIG_HOME, before ~/.nvm.
_NODE_INSTALLER: dict[Platform, Installer] = {
    "mac": {
        "script": "brew install node",
        "path_add": _BREW_BINS,
        "requires": ["brew"],
    },
    "linux": {
        "script": (
            "curl -fsSL "
            "https://raw.githubusercontent.com/nvm-sh/nvm/v0.41.0/install.sh"
            " | bash && bash -c '"
            'export NVM_DIR="${NVM_DIR:-${XDG_CONFIG_HOME:+$XDG_CONFIG_HOME/nvm}}"; '
            '. "${NVM_DIR:=$HOME/.nvm}/nvm.sh" && nvm install --lts\''
        ),
        "path_add": [
            "$NVM_DIR/versions/node/*/bin",
            "$XDG_CONFIG_HOME/nvm/versions/node/*/bin",
            "~/.nvm/versions/node/*/bin",
        ],
    },
    "windows": {
        "script": _WINGET + "OpenJS.NodeJS.LTS --source winget",
        "path_add": "%ProgramFiles%\\nodejs",
    },
}


# name -> platform -> Installer
INSTALLERS: dict[str, dict[Platform, Installer]] = {
    "pixi": {
        "unix": {
            "script": "curl -fsSL https://pixi.sh/install.sh | sh",
            "path_add": "~/.pixi/bin",
        },
        # Not pixi's own script, which Microsoft Defender blocks as a
        # trojan for being downloaded and run in one command
        "windows": {
            "script": _WINGET + "prefix-dev.pixi --source winget",
            # Where winget puts pixi, then where pixi puts what it installs
            "path_add": ["%LOCALAPPDATA%\\pixi\\bin", "~\\.pixi\\bin"],
        },
    },
    "uv": {
        "unix": {
            "script": "curl -LsSf https://astral.sh/uv/install.sh | sh",
            "path_add": "~/.local/bin",
        },
        "windows": {
            "script": (
                "powershell -ExecutionPolicy ByPass -c "
                '"irm https://astral.sh/uv/install.ps1 | iex"'
            ),
            "path_add": "~/.local/bin",
        },
    },
    # Installs the R version an environment needs, as juliaup does Julia's
    "rig": {
        "unix": {
            "script": "curl -LsSf https://r-lib.github.io/rig/install.sh | sh",
            "path_add": "~/.local/bin",
        },
        "windows": {
            "script": (
                "powershell -ExecutionPolicy ByPass -c "
                '"irm https://r-lib.github.io/rig/install.ps1 | iex"'
            ),
            "path_add": "~\\.local\\bin",
        },
    },
    "rustup": _RUSTUP_INSTALLER,
    "juliaup": _JULIAUP_INSTALLER,
    # Determinate Systems' Nix installer ships flakes on by default and
    # uninstalls cleanly. ``--no-confirm`` makes it scriptable; the binary
    # ends up on the multi-user default profile path so we can prepend it
    # to PATH for the in-process re-check.
    "nix": {
        "unix": {
            "script": (
                "curl --proto '=https' --tlsv1.2 -fsSL "
                "https://install.determinate.systems/nix "
                "| sh -s -- install --no-confirm"
            ),
            "path_add": "/nix/var/nix/profiles/default/bin",
        },
    },
    # Package managers, which the entries below install through
    "brew": {
        "mac": {
            "script": (
                '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com'
                '/Homebrew/install/HEAD/install.sh)"'
            ),
            "path_add": _BREW_BINS,
        },
    },
    "choco": {
        "windows": {
            # Chocolatey has to be installed from an elevated shell, so
            # this opens one (with a UAC prompt) and waits for it
            "script": (
                'powershell -Command "Start-Process powershell -Verb runAs '
                "-Wait -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass',"
                "'-Command','irm https://community.chocolatey.org/install.ps1 "
                "| iex'\""
            ),
            "path_add": "%ProgramData%\\chocolatey\\bin",
        },
    },
    "git": {
        # Apple's, which needs no Homebrew, waiting up to half an hour for
        # the dialog it opens, which installs it after this returns, or one
        # already open, checking without git, which would open another
        "mac": {
            "script": (
                "xcode-select --install; n=0; "
                "until xcode-select -p >/dev/null 2>&1; do "
                "n=$((n + 1)); [ $n -gt 360 ] && exit 1; sleep 5; done"
            ),
            "path_add": "/usr/bin",
        },
        "windows": {
            "script": _WINGET + "Git.Git --source winget",
            "path_add": "%ProgramFiles%\\Git\\cmd",
        },
    },
    "gh": {
        "mac": {
            "script": "brew install gh",
            "path_add": _BREW_BINS,
            "requires": ["brew"],
        },
        # GitHub's own apt and dnf repos take several steps to add
        "linux": {
            "script": "pixi global install gh",
            "path_add": "~/.pixi/bin",
            "requires": ["pixi"],
        },
        "windows": {
            "script": _WINGET + "GitHub.cli --source winget",
            "path_add": "%ProgramFiles%\\GitHub CLI",
        },
    },
    # A single binary, which a project can also take from conda-forge in a
    # Pixi or Conda environment, pinning its version
    "typst": {
        "mac": {
            "script": "brew install typst",
            "path_add": _BREW_BINS,
            "requires": ["brew"],
        },
        "linux": {
            "script": "pixi global install typst",
            "path_add": "~/.pixi/bin",
            "requires": ["pixi"],
        },
        "windows": {
            "script": _WINGET + "Typst.Typst --source winget",
            "path_add": "%LOCALAPPDATA%\\Microsoft\\WinGet\\Links",
        },
    },
    # Buildkite's CLI. Homebrew's core formula named ``bk`` is an
    # unrelated EPUB reader, and its ``buildkite`` formula installs the
    # command as ``buildkite``, so macOS takes Buildkite's own tap.
    "bk": {
        "mac": {
            "script": "brew install buildkite/buildkite/bk@3",
            "path_add": _BREW_BINS,
            "requires": ["brew"],
        },
        # Not packaged for conda-forge, so this takes the release binary,
        # which is static and needs no runtime. The asset name carries the
        # version, so the tag comes from GitHub's redirect to the latest
        # release rather than being guessed.
        "linux": {
            "script": (
                'mkdir -p "$HOME/.local/bin" && d="$(mktemp -d)" && '
                "tag=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "
                "https://github.com/buildkite/cli/releases/latest "
                "| sed 's#.*/tag/##') && "
                'case "$(uname -m)" in '
                "x86_64) arch=amd64 ;; "
                "aarch64|arm64) arch=arm64 ;; "
                '*) echo "No bk release for $(uname -m)" >&2; exit 1 ;; '
                "esac && "
                'curl -fsSL -o "$d/bk.tar.gz" '
                '"https://github.com/buildkite/cli/releases/download/$tag'
                '/bk_${tag#v}_linux_$arch.tar.gz" && '
                'tar -xzf "$d/bk.tar.gz" -C "$d" --strip-components=1 && '
                'install -m 0755 "$d/bk" "$HOME/.local/bin/bk" && '
                'rm -rf "$d"'
            ),
            "path_add": "~/.local/bin",
        },
        "windows": {
            "script": _WINGET + "Buildkite.CLI",
            # Where winget links a portable package's command alias
            "path_add": "%LOCALAPPDATA%\\Microsoft\\WinGet\\Links",
        },
    },
    # Comes with the developer tools on macOS and Linux
    "make": {
        "windows": {
            "script": _WINGET + "ezwinports.make --source winget",
            # Where winget unpacks it, which it adds to PATH, rather than
            # linking it, without Developer Mode
            "path_add": (
                "%LOCALAPPDATA%\\Microsoft\\WinGet\\Packages\\"
                "ezwinports.make_*\\bin"
            ),
        },
    },
    "docker": {
        "mac": {
            "script": "brew install --cask docker",
            "path_add": _BREW_BINS,
            "requires": ["brew"],
        },
        "linux": {
            # Docker's convenience script, which needs root, then joining
            # the docker group so Docker can be used without it
            "script": (
                "curl -fsSL https://get.docker.com | sudo sh "
                # $USER isn't always set, e.g., in a container
                '&& sudo usermod -aG docker "$(id -un)"'
            ),
            "path_add": "/usr/bin",
        },
        "windows": {
            # Docker Desktop's WSL 2 backend needs Virtual Machine Platform,
            # which isn't always enabled, and enabling it needs an elevated
            # shell (with a UAC prompt) and a restart
            "script": (
                'powershell -ExecutionPolicy ByPass -c "if ((Get-CimInstance '
                "Win32_OptionalFeature | Where-Object Name -eq "
                "'VirtualMachinePlatform').InstallState -ne 1) { "
                "Start-Process powershell -Verb runAs -Wait -ErrorAction Stop "
                "-ArgumentList '-NoProfile','-Command','Enable-Windows"
                "OptionalFeature -Online -FeatureName VirtualMachinePlatform "
                "-NoRestart'; Write-Host 'Restart Windows to finish enabling "
                "Virtual Machine Platform' }\" && "
                + _WINGET
                + "Docker.DockerDesktop"
            ),
            "path_add": "%ProgramFiles%\\Docker\\Docker\\resources\\bin",
        },
    },
    # Runs Docker in a VM without Docker Desktop, which is no use without
    # the Docker CLI, so that comes too unless one is already on PATH,
    # e.g., from Docker Desktop
    "colima": {
        "mac": {
            "script": (
                "brew install colima && "
                "{ command -v docker >/dev/null || brew install docker; }"
            ),
            "path_add": _BREW_BINS,
            "requires": ["brew"],
        },
    },
    "code": {
        # VS Code's own download, unzipped where its installer would put it,
        # so it doesn't take Homebrew, or into the user's own Applications
        # where they can't write to that, e.g., on a managed Mac
        "mac": {
            "script": (
                "apps=/Applications; [ -w $apps ] || "
                'apps="$HOME/Applications"; mkdir -p "$apps" && '
                'zip="$(mktemp)" && curl -fsSL -o "$zip" '
                "https://update.code.visualstudio.com/latest/darwin-universal/"
                'stable && ditto -xk "$zip" "$apps" && rm "$zip"'
            ),
            # Also where one dragged into the user's own Applications runs
            "path_add": [
                "/Applications/Visual Studio Code.app/Contents/Resources/app/"
                "bin",
                "~/Applications/Visual Studio Code.app/Contents/Resources/app/"
                "bin",
            ],
        },
        "windows": {
            "script": _WINGET + "Microsoft.VisualStudioCode",
            "path_add": "%LOCALAPPDATA%\\Programs\\Microsoft VS Code\\bin",
        },
    },
    "conda": _MINIFORGE_INSTALLER,
    "R": _R_INSTALLER,
    "node": _NODE_INSTALLER,
    "bun": {
        "unix": {
            "script": "curl -fsSL https://bun.com/install | bash",
            "path_add": "~/.bun/bin",
        },
        "windows": {
            "script": (
                'powershell -ExecutionPolicy ByPass -c "irm bun.sh/install.ps1'
                ' | iex"'
            ),
            "path_add": "~\\.bun\\bin",
        },
    },
    # Converts LaTeX documents to Word without Word, with its Math
    # component, which Linux distributions package separately and without
    # which equations come out empty
    "libreoffice": {
        "mac": {
            "script": "brew install --cask libreoffice",
            "path_add": "/Applications/LibreOffice.app/Contents/MacOS",
            "requires": ["brew"],
            "binary": "soffice",
        },
        "linux": {
            "script": (
                "if command -v apt-get >/dev/null; then "
                "sudo apt-get update && "
                "sudo apt-get install -y libreoffice-writer libreoffice-math; "
                "elif command -v dnf >/dev/null; then "
                "sudo dnf install -y libreoffice-writer libreoffice-math; "
                "else echo 'Install LibreOffice Writer and Math with your "
                "package manager' >&2; exit 1; fi"
            ),
            "path_add": "/usr/bin",
            "binary": "soffice",
        },
        "windows": {
            "script": _WINGET + "TheDocumentFoundation.LibreOffice",
            "path_add": "%ProgramFiles%\\LibreOffice\\program",
            "binary": "soffice",
        },
    },
    **{
        app: {
            "mac": {
                "script": f"brew install --cask microsoft-{app}",
                # Homebrew's --appdir can put it in ~/Applications
                "path_add": [
                    f"{d}/{bundle}.app/Contents/MacOS"
                    for d in ("/Applications", "~/Applications")
                ],
                "requires": ["brew"],
                "binary": bundle,
            },
            # Microsoft 365 Apps, the only Office winget has, installs
            # Word, Excel, and PowerPoint together
            "windows": {
                "script": _WINGET + "Microsoft.Office --source winget",
                "path_add": [
                    "%ProgramFiles%\\Microsoft Office\\root\\Office16",
                    "%ProgramFiles(x86)%\\Microsoft Office\\root\\Office16",
                ],
                "binary": exe,
            },
        }
        for app, (exe, bundle) in OFFICE_APPS.items()
    },
    # Converts equations for Word exports of LaTeX documents
    "pandoc": {
        "mac": {
            "script": "brew install pandoc",
            "path_add": _BREW_BINS,
            "requires": ["brew"],
        },
        "windows": {
            "script": _WINGET + "JohnMacFarlane.Pandoc",
            "path_add": "%LOCALAPPDATA%\\Pandoc",
        },
    },
    # Coding agents, with their own installers; ``calkit install`` also
    # adds Calkit's plugin to them
    "claude": {
        "unix": {
            "script": "curl -fsSL https://claude.ai/install.sh | bash",
            "path_add": "~/.local/bin",
        },
        "windows": {
            "script": (
                "powershell -ExecutionPolicy ByPass -c "
                '"irm https://claude.ai/install.ps1 | iex"'
            ),
            "path_add": "~\\.local\\bin",
            # Calkit's plugin is added with Git, and Claude Code uses Git
            # Bash there when it can
            "requires": ["git"],
        },
    },
    "codex": {
        "unix": {
            # Without asking to start Codex, which would hold up adding the
            # plugin until it exits
            "script": (
                "curl -fsSL https://chatgpt.com/codex/install.sh "
                "| CODEX_NON_INTERACTIVE=1 sh"
            ),
            "path_add": "~/.local/bin",
        },
        "windows": {
            "script": (
                "powershell -ExecutionPolicy ByPass -c "
                "\"$env:CODEX_NON_INTERACTIVE='1'; "
                'irm https://chatgpt.com/codex/install.ps1 | iex"'
            ),
            "path_add": "%LOCALAPPDATA%\\Programs\\OpenAI\\Codex\\bin",
        },
    },
    "opencode": {
        "unix": {
            "script": "curl -fsSL https://opencode.ai/v2/install | bash",
            "path_add": "~/.opencode/bin",
        },
    },
}
# Aliases for the binaries users actually invoke / list as deps; sharing
# the same installer dict by reference keeps the entries in lockstep.
INSTALLERS["soffice"] = INSTALLERS["libreoffice"]
INSTALLERS["cargo"] = _RUSTUP_INSTALLER
INSTALLERS["julia"] = _JULIAUP_INSTALLER
INSTALLERS["mamba"] = _MINIFORGE_INSTALLER
INSTALLERS["Rscript"] = _R_INSTALLER
INSTALLERS["npm"] = _NODE_INSTALLER
INSTALLERS["npx"] = _NODE_INSTALLER
# Names an app goes by that aren't a binary it provides, which is what an
# install is checked for afterward
NAME_ALIASES = {
    "nodejs": "node",
    "vscode": "code",
    "buildkite-cli": "bk",
}
# Apps whose presence means another is present too, e.g., R ships Rscript,
# so declaring the first covers an implied requirement on the second
PROVIDES = {"R": ["Rscript"], "juliaup": ["julia"]}


# What to say is missing, for apps that only install what a project needs
MISSING_MESSAGES = {
    "rig": "The version of R this project needs is not installed.",
}


# Apps that are known to be unsupported on a given platform, mapped to the
# message the CLI should surface instead of the generic "no installer"
# error. Nix doesn't run natively on Windows -- users need WSL2 -- so we
# steer them there explicitly rather than letting them watch a download
# fail. Linux has too many package managers to pick one for the apps
# that don't ship their own installer, so those say what to run instead.
_PLATFORM_UNSUPPORTED: dict[str, dict[Platform, str]] = {
    "nix": {
        "windows": (
            "Nix is not supported natively on Windows. Run Calkit inside "
            "WSL2 (https://learn.microsoft.com/en-us/windows/wsl/install) "
            "and install Nix there."
        ),
    },
    "brew": {
        "linux": "Homebrew is only used on macOS here.",
        "windows": "Homebrew is only used on macOS here.",
    },
    "choco": {
        "mac": "Chocolatey is Windows-only.",
        "linux": "Chocolatey is Windows-only.",
    },
    "git": {
        "linux": (
            "Install Git with your system package manager, e.g., "
            "'sudo apt install git'."
        ),
    },
    "colima": {
        "linux": (
            "Colima isn't needed on Linux, where Docker runs natively; "
            "install Docker Engine with 'calkit install docker', or, to "
            "install Colima anyway, see "
            "https://github.com/abiosoft/colima/blob/main/docs/INSTALL.md."
        ),
        "windows": (
            "Colima doesn't run on Windows; install Docker Desktop with "
            "'calkit install docker' instead."
        ),
    },
    "code": {
        "linux": (
            "Install VS Code with your system package manager; see "
            "https://code.visualstudio.com/docs/setup/linux."
        ),
    },
    "pandoc": {
        "linux": (
            "Install Pandoc with your system package manager, e.g., "
            "'sudo apt install pandoc', or see https://pandoc.org/installing."
        ),
    },
    "R": {
        "linux": (
            "Install R with your system package manager, e.g., "
            "'sudo apt install r-base', or see https://cloud.r-project.org."
        ),
    },
}
_PLATFORM_UNSUPPORTED["Rscript"] = _PLATFORM_UNSUPPORTED["R"]
for _app in OFFICE_APPS:
    _PLATFORM_UNSUPPORTED[_app] = {
        "linux": (
            "Microsoft Office doesn't run on Linux; to convert documents "
            "here, require 'libreoffice' instead and install it with "
            "'calkit install libreoffice'."
        ),
    }
_PLATFORM_UNSUPPORTED["opencode"] = {
    "windows": (
        "Install OpenCode with npm, e.g., "
        "'npm i -g @opencode/cli@latest', then run 'calkit install opencode' "
        "again to add Calkit's plugin."
    ),
}


def get_unsupported_message(app: str) -> str | None:
    """Return a platform-unsupported message for ``app``, if any.

    This is distinct from "no installer registered": the app is known but
    cannot be installed on this platform via this tool. Callers should
    surface this message before falling back to the generic "no installer"
    error.
    """
    platform_messages = _PLATFORM_UNSUPPORTED.get(app)
    if platform_messages is None:
        return None
    return platform_messages.get(_current_platform())


def _current_platform() -> Platform:
    if sys.platform.startswith("win"):
        return "windows"
    if sys.platform == "darwin":
        return "mac"
    return "linux"


def get_installer(app: str) -> Installer | None:
    """Return the installer entry for ``app`` on the current platform.

    Returns ``None`` when the app isn't in the registry, which the caller
    treats as "no auto-install available; just report the missing dep."
    """
    entry = INSTALLERS.get(app)
    if entry is None:
        return None
    platform = _current_platform()
    installer = entry.get(platform)
    if installer is None and platform != "windows":
        installer = entry.get("unix")
    return installer


def get_install_log_path() -> str:
    from calkit.core import get_user_home

    return os.path.join(get_user_home(), ".calkit", "installed.json")


def read_install_log() -> list[dict]:
    """Return the record of apps Calkit has installed on this machine."""
    fpath = get_install_log_path()
    if not os.path.isfile(fpath):
        return []
    with open(fpath, encoding="utf-8") as f:
        return list(json.load(f))


def record_install(app: str, entry: Installer) -> None:
    """Append ``app`` to the record of what Calkit installed.

    The script is kept alongside the name, since what an installer did is
    what someone undoing it later needs to know.
    """
    from datetime import datetime, timezone

    log = read_install_log()
    log.append(
        {
            "app": app,
            "platform": _current_platform(),
            "installed_at": datetime.now(timezone.utc).isoformat(
                timespec="seconds"
            ),
            "script": entry["script"],
        }
    )
    fpath = get_install_log_path()
    os.makedirs(os.path.dirname(fpath), exist_ok=True)
    with open(fpath, "w", encoding="utf-8") as f:
        json.dump(log, f, indent=2)
        f.write("\n")


def _expand_path(path: str) -> str:
    """Resolve ``~``, environment variables, and a glob to one directory."""
    expanded = os.path.expandvars(os.path.expanduser(path))
    if any(c in expanded for c in "*?["):
        # Newest version last, which is the one we want on PATH; compared
        # numerically so 4.10 sorts after 4.9
        matches = sorted(
            glob.glob(expanded),
            key=lambda p: [int(n) for n in re.findall(r"\d+", p)],
        )
        if matches:
            return matches[-1]
    return expanded


def _add_to_path(entry: Installer) -> None:
    paths = entry["path_add"]
    if isinstance(paths, str):
        paths = [paths]
    # Last to first, so the first listed ends up first, as find looks
    for path in reversed(paths):
        path_add = _expand_path(path)
        if not os.path.isdir(path_add):
            continue
        current_path = os.environ.get("PATH", "")
        # Prepend so our new install wins over any stale copy
        if path_add not in current_path.split(os.pathsep):
            os.environ["PATH"] = path_add + os.pathsep + current_path


def get_wsl_version() -> tuple[int, ...] | None:
    """Return the version of WSL on this Windows machine, or None where
    it's missing or the inbox version, which doesn't know its version.
    """
    try:
        p = subprocess.run(
            ["wsl", "--version"],
            capture_output=True,
            # It writes UTF-16 otherwise, at least in older versions
            env=os.environ | {"WSL_UTF8": "1"},
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if p.returncode != 0:
        return None
    # The first line has WSL's own version, whatever the language
    out = p.stdout.decode("utf-8", errors="ignore").replace("\x00", "")
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    return tuple(int(n) for n in match.groups()) if match else None


def get_docker_windows_message() -> str | None:
    """Return what Docker Desktop needs that this Windows machine lacks,
    and how to get it, if anything.
    """
    import platform

    # Windows 10 22H2 or Windows 11 23H2 or later; Windows 11's builds
    # start at 22000
    build = int(platform.version().split(".")[-1])
    if build < 19045 or 22000 <= build < 22631:
        return (
            "Docker Desktop needs Windows 10 22H2 or Windows 11 23H2 or "
            f"later, but this is build {build}; update Windows first."
        )
    wsl_version = get_wsl_version()
    if wsl_version is not None and wsl_version >= (2, 1, 5):
        return None
    found = (
        "isn't installed or is the inbox version"
        if wsl_version is None
        else "is " + ".".join(str(n) for n in wsl_version)
    )
    return (
        f"Docker Desktop needs WSL 2.1.5 or later, which {found}. "
        "To get it, run 'wsl --install --no-distribution', or "
        "'wsl --update' where WSL is installed, in an admin terminal, "
        "then restart Windows."
    )


def find(app: str) -> str | None:
    """Find an app's binary on ``PATH``, or where its installer puts it.

    An app can be installed without being on ``PATH``, e.g., VS Code
    dragged into /Applications without its shell command.
    """
    found = shutil.which(app)
    if found is not None:
        return found
    entry = get_installer(app)
    if entry is None:
        return None
    paths = entry["path_add"]
    dirs = [
        _expand_path(p) for p in ([paths] if isinstance(paths, str) else paths)
    ]
    return shutil.which(app, path=os.pathsep.join(dirs))


def add_installed_to_path(app: str) -> bool:
    """Return whether an app is installed, putting it on ``PATH`` if it's
    installed off it, e.g., since this shell started.
    """
    if shutil.which(app) is not None:
        return True
    entry = get_installer(app)
    if entry is None or find(app) is None:
        return False
    _add_to_path(entry)
    return True


# Where to get apps whose installers aren't registered for every platform
DOWNLOAD_PAGES = {"code": "https://code.visualstudio.com/download"}


def add_vscode_recs(code: str) -> None:
    """Install the VS Code extensions Calkit recommends, and add its
    recommended settings to the user's, keeping any already set.
    """
    from calkit.resources import load_json

    extensions = load_json("vscode", "extensions.json")["recommendations"]
    args = [a for e in extensions for a in ("--install-extension", e)]
    subprocess.call([code, *args])
    settings_dir = {
        "mac": "~/Library/Application Support/Code/User",
        "windows": "%APPDATA%\\Code\\User",
    }.get(_current_platform(), "~/.config/Code/User")
    settings_path = os.path.join(_expand_path(settings_dir), "settings.json")
    current: dict = {}
    if os.path.isfile(settings_path):
        try:
            with open(settings_path, encoding="utf-8") as f:
                current = json.load(f)
        except ValueError:
            # VS Code allows comments there, which can't be merged into
            # without losing them
            print(
                f"Not adding Calkit's settings to {settings_path}, since it "
                "isn't plain JSON"
            )
            return
    recommended = load_json("vscode", "settings.json")
    os.makedirs(os.path.dirname(settings_path), exist_ok=True)
    with open(settings_path, "w", encoding="utf-8") as f:
        json.dump(recommended | current, f, indent=2)


def can_run_git() -> bool:
    """Whether Git runs, which on macOS it doesn't before the Command Line
    Tools are installed, though ``git`` is on ``PATH``.
    """
    try:
        return (
            subprocess.run(
                ["git", "--version"], capture_output=True
            ).returncode
            == 0
        )
    except OSError:
        return False


# Commands that add Calkit's plugin to each coding agent, after its binary
AGENT_PLUGIN_CMDS: dict[str, list[list[str]]] = {
    "claude": [
        ["plugin", "marketplace", "add", "calkit/calkit"],
        ["plugin", "install", "calkit@calkit"],
    ],
    "codex": [
        [
            "plugin",
            "marketplace",
            "add",
            "calkit/calkit",
            "--sparse",
            ".agents/plugins",
            "--sparse",
            "agent-plugin",
        ],
        ["plugin", "add", "calkit@calkit"],
    ],
    "opencode": [
        [
            "plugin",
            "add",
            "git+https://github.com/calkit/calkit.git#main::path:agent-plugin",
        ],
    ],
}


# Commands that update Calkit's plugin in each coding agent
AGENT_PLUGIN_UPDATE_CMDS: dict[str, list[list[str]]] = {
    "claude": [
        ["plugin", "marketplace", "update", "calkit"],
        ["plugin", "update", "calkit@calkit"],
    ],
    # Upgrading the marketplace succeeds without the plugin, which adding
    # installs, or updates where it's there
    "codex": [
        ["plugin", "marketplace", "upgrade", "calkit"],
        ["plugin", "add", "calkit@calkit"],
    ],
    "opencode": [["plugin", "update"]],
}
# Agents that read skills from ``~/.agents/skills``, where copies of
# Calkit's would duplicate or shadow its plugin's
AGENTS_READING_SKILL_COPIES = ["codex", "opencode"]


def is_agent_logged_in(agent: str, binary_path: str) -> bool:
    """Whether a coding agent is logged in, which Claude Code needs to be
    to add plugins.

    One that can't say, e.g., an older version, counts as logged in, so its
    plugin commands say what's wrong instead.
    """
    if agent != "claude":
        return True
    try:
        p = subprocess.run(
            [binary_path, "auth", "status"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return bool(json.loads(p.stdout).get("loggedIn", True))
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return True


def run_agent_cmds(
    agent: str, binary_path: str, cmds: list[list[str]]
) -> bool:
    """Run an agent's plugin commands, returning whether the last one
    succeeded, since, e.g., adding a marketplace that's already there fails.
    """
    import shlex

    returncode = 0
    for args in cmds:
        print(f"  {shlex.join([agent, *args])}")
        returncode = subprocess.call([binary_path, *args])
    return returncode == 0


def add_agent_plugin(agent: str, binary_path: str) -> bool:
    """Add Calkit's plugin to a coding agent, returning whether it worked."""
    return run_agent_cmds(agent, binary_path, AGENT_PLUGIN_CMDS[agent])


def update_agent_plugin(agent: str, binary_path: str) -> bool:
    """Update Calkit's plugin in a coding agent, adding it if that fails,
    e.g., since it was never added.
    """
    if run_agent_cmds(agent, binary_path, AGENT_PLUGIN_UPDATE_CMDS[agent]):
        return True
    return add_agent_plugin(agent, binary_path)


def install(app: str, entry: Installer | None = None) -> bool:
    """Run the registered install script for ``app`` and update ``PATH``.

    ``entry`` is used in place of the registered one, e.g., for a project
    that says how it gets the app. Anything the entry ``requires`` is
    installed first. Returns True iff the install command exits 0 AND the
    binary is then findable on ``PATH`` (after prepending the installer's
    known output directory). Both must hold -- exiting 0 isn't enough if
    the binary landed somewhere we still can't see.
    """
    if entry is None:
        entry = get_installer(app)
    if entry is None:
        return False
    path_before = os.environ.get("PATH", "").split(os.pathsep)
    for req in entry.get("requires", []):
        if not add_installed_to_path(req) and not install(req):
            return False
    # capture=False so installers can stream their own progress output
    # and (for some) take TTY input.
    result = subprocess.run(entry["script"], shell=True)
    if result.returncode != 0:
        return False
    _add_to_path(entry)
    found = shutil.which(entry.get("binary", app))
    if found is None:
        return False
    record_install(app, entry)
    # Later steps of a GitHub Actions job only see it on PATH through this
    github_path = os.environ.get("GITHUB_PATH")
    folder = os.path.dirname(found)
    if github_path and folder not in path_before:
        with open(github_path, "a") as f:
            f.write(folder + "\n")
    return True


def prompt_and_install(
    app: str, *, interactive: bool, entry: Installer | None = None
) -> bool:
    """Ask the user (if on a TTY) whether to install ``app`` and do it.

    ``entry`` is used in place of the registered one, as for
    :func:`install`. Returns True iff the app is installed and on ``PATH``
    afterward. Non-interactive callers always get False here -- they're
    expected to surface the missing dep so the user can install it
    themselves.
    """
    from calkit.core import confirm

    registered = entry is None
    if entry is None:
        entry = get_installer(app)
    if entry is None:
        return False
    if not interactive:
        print(
            f"  An installer is available; to install, run:  {entry['script']}"
        )
        return False
    # Each prerequisite gets its own prompt, so saying yes to one thing
    # never silently installs another
    for req in entry.get("requires", []):
        if not add_installed_to_path(req):
            print(f"'{app}' is installed with '{req}', which is missing.")
            if not prompt_and_install(req, interactive=interactive):
                return False
    if app == "docker":
        from calkit.core import is_wsl

        if _current_platform() == "windows":
            docker_message = get_docker_windows_message()
            if docker_message:
                print(f"  {docker_message}")
        # Docker Desktop on Windows can serve WSL too, and then the same
        # Docker works on both sides
        elif is_wsl():
            print(
                "  Docker Desktop on Windows can also provide Docker here: "
                "install it in Windows, then enable this distro in its "
                "Settings > Resources > WSL integration. "
                "Otherwise, Docker Engine can be installed in WSL, "
                "which needs systemd enabled."
            )
    # Shown before the question rather than after a refusal: agreeing to a
    # command you haven't been shown isn't agreeing to much, and this is
    # often the first thing Calkit asks anyone
    print(f"  {entry['script']}")
    if not confirm(f"Run this to install '{app}'?"):
        # Only the registry's way can be run later by name
        later = f"calkit install {app}" if registered else entry["script"]
        print(f"  Skipped. Run '{later}' when you want it.")
        return False
    ok = install(app, entry=entry)
    if not ok:
        print(
            f"  Install ran but '{app}' is still not on PATH; restart your "
            "shell and re-run."
        )
    return ok
