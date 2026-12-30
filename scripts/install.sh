#!/usr/bin/env sh
# Install Calkit with uv (installing the latter if it isn't yet)
#
# Options, passed with `curl -LsSf install.calkit.org | sh -s -- <options>`:
#   --all                  Set up everything below that links Calkit to
#                          something else, i.e., --browser, --office, and
#                          --hub
#   --browser              Let the browser extension work with projects on
#                          this machine (the default; --no-browser skips it)
#   --office               Also let the PowerPoint add-in work with projects
#                          on this machine, which trusts a certificate for
#                          localhost (or set CALKIT_INSTALL_OFFICE=1)
#   --hub, --link          Also link this machine to the hub, which connects
#                          its workspaces to the hub
#                          (or set CALKIT_INSTALL_LINK=1)
#   --no-shell-completion  Skip installing shell completion

LINK="${CALKIT_INSTALL_LINK:-0}"
OFFICE="${CALKIT_INSTALL_OFFICE:-0}"
COMPLETION=1
BROWSER=1
for arg in "$@"; do
    case "$arg" in
        --all) LINK=1; OFFICE=1 ;;
        --browser) ;; # Already the default
        --office) OFFICE=1 ;;
        --hub|--link) LINK=1 ;;
        --no-shell-completion) COMPLETION=0 ;;
        --no-browser) BROWSER=0 ;;
        *) echo "⚠️ Ignoring unknown option '$arg'" ;;
    esac
done

# The user's own, to tell whether they'll need a new terminal for calkit,
# before installing uv puts its tool directory on this one
USER_PATH="$PATH"

# Check if uv is installed
if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv"
    # On Git Bash, uv's installer for sh needs unzip, which some versions of
    # Git for Windows don't include, so use its PowerShell one without it,
    # keeping that from reading the rest of this script when piped to sh
    if command -v cygpath >/dev/null 2>&1 && ! command -v unzip >/dev/null 2>&1; then
        powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex" </dev/null \
            && PATH="$(cygpath -u "$USERPROFILE")/.local/bin:$PATH"
    else
        curl -LsSf https://astral.sh/uv/install.sh | sh
    fi
    if [ $? -ne 0 ]; then
        echo "❌ Failed to install uv; Please install it manually"
        exit 1
    fi
    [ -f "$HOME/.local/bin/env" ] && . "$HOME/.local/bin/env"
    echo "✅ uv installed successfully"
else
    echo "✅ uv is already installed"
fi

# Install Calkit using uv
echo "Installing Calkit"
if ! uv tool install --upgrade calkit-python --python=3.14; then
    echo "❌ Failed to install Calkit; Please check your uv installation"
    exit 1
fi

# uv's tool directory may not be on this process's PATH yet, and on Git Bash
# it's a Windows path, whose drive letter's colon would split PATH
bin_dir="$(uv tool dir --bin)"
if command -v cygpath >/dev/null 2>&1; then bin_dir="$(cygpath -u "$bin_dir")"; fi
case ":$USER_PATH:" in
    *":$bin_dir:"*) NEW_TERMINAL=0 ;;
    *) NEW_TERMINAL=1 ;;
esac
PATH="$bin_dir:$PATH"
export PATH

# macOS has a git command that only works once the Command Line Tools are
# installed, so start that now rather than at the first project, checking
# without running git, which would open the same dialog
if [ "$(uname)" = "Darwin" ] && ! xcode-select -p >/dev/null 2>&1; then
    echo "Installing Git with Apple's Command Line Tools"
    if xcode-select --install 2>/dev/null; then
        echo "⚠️ Select Install in the dialog that opened to finish installing Git"
    else
        echo "⚠️ Failed to start installing Git; run 'xcode-select --install' to try again"
    fi
fi

# Completion is installed per command name, so the `ck` alias gets it too.
# Typer installs it for the shell it's run from, which would be sh when this
# script is piped to it, so it's run from the user's own shell instead, with a
# command after it so that shell can't exec it and drop out of the way.
if [ "$COMPLETION" = 1 ]; then
    echo "Installing shell completion"
    for cmd in calkit ck; do
        if ! "${SHELL:-sh}" -c "$cmd --install-completion && true"; then
            echo "⚠️ Failed to install shell completion for '$cmd'; run '$cmd --install-completion' manually"
        else
            echo "✅ Shell completion installed for '$cmd'"
        fi
    done
fi

# Skipped for a Calkit without the command, e.g., before a release has it
if [ "$BROWSER" = 1 ] && calkit --help 2>/dev/null | grep -q browser-link; then
    if ! calkit browser-link install; then
        echo "⚠️ Failed to set up Calkit for the browser extension; run 'calkit browser-link install' to try again"
    fi
fi

if [ "$OFFICE" = 1 ]; then
    echo "Setting up Calkit for the PowerPoint add-in"
    # Trusting the certificate can ask for a password, which needs the
    # terminal's input when this script is piped into sh
    if (exec </dev/tty) 2>/dev/null; then
        calkit office link install </dev/tty
    else
        calkit office link install
    fi
    if [ $? -ne 0 ]; then
        echo "⚠️ Failed to set up Calkit for the PowerPoint add-in; run 'calkit office link install' to try again"
    fi
fi

if [ "$LINK" = 1 ]; then
    echo "Linking this machine to the hub"
    # When piped into sh, this script is sh's input, so logging in to the hub
    # needs the terminal's
    if (exec </dev/tty) 2>/dev/null; then
        calkit hub link install </dev/tty
    else
        calkit hub link install
    fi
    if [ $? -ne 0 ]; then
        echo "❌ Failed to link this machine; run 'calkit hub link install' to try again"
        exit 1
    fi
fi

if [ "$NEW_TERMINAL" = 1 ]; then
    echo "✅ Success! 🚀 Open a new terminal to use calkit"
else
    echo "✅ Success! 🚀"
fi
