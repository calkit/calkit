"""Configuration."""

from __future__ import annotations

import os
import platform
import subprocess
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, Literal
from typing import get_args as get_type_args

import keyring
import keyring.errors
from pydantic import GetCoreSchemaHandler, PrivateAttr, field_validator
from pydantic.fields import FieldInfo
from pydantic_core import core_schema
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from calkit.core import USER_HOME_ENV_VAR, get_env_suffix, get_user_home


def _probe_keyring() -> bool:
    """Check if the system supports the Python keyring library with a usable
    backend.
    """
    try:
        # Attempt to get a password (this will trigger backend initialization)
        with _keyring_home():
            keyring.get_password("test_service", "test_user")
        return True
    except keyring.errors.NoKeyringError:
        return False
    except keyring.errors.PasswordDeleteError:
        # This can happen if the backend is functional but empty
        # We consider this as supported
        return True
    except keyring.errors.InitError:
        # Backend failed to initialize (e.g., user dismissed prompt)
        return False
    except keyring.errors.KeyringLocked:
        warnings.warn("Keyring is locked; will use YAML config file")
        return False
    except keyring.errors.KeyringError as e:
        # Check if the underlying exception indicates no backend
        if "No backend found" in str(e):
            return False
        else:
            # Some other error occurred, which we consider as supported
            return True
    except ImportError:
        # The keyring library itself is not installed, which should not happen
        return False
    except Exception:
        # Catch any other unexpected errors during initialization
        return False


_keyring_supported: bool | None = None


def supports_keyring() -> bool:
    """Whether a usable keyring backend exists, probed once and cached.

    Deliberately lazy: the probe reads from the system keyring, which on
    macOS can pop an unlock prompt. Most commands never touch a secret --
    editors run things like ``calkit status`` on every file save -- so
    probing at import made those prompt for nothing.
    """
    global _keyring_supported
    if _keyring_supported is None:
        _keyring_supported = _probe_keyring()
    return _keyring_supported


def __getattr__(name: str) -> Any:
    # Keep the old module-level constant working, lazily
    if name == "KEYRING_SUPPORTED":
        return supports_keyring()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def get_env() -> Literal["test", "local", "staging", "production"]:
    """Return the deployment environment serving the active hub.

    Internal vocabulary: a hub is named by its URL everywhere the user
    can see. This maps the built-in hub URLs onto the names the code uses
    to pick API URLs and sandbox credentials.
    """
    if os.getenv("CALKIT_ENV") == "test":
        return "test"
    hub = get_hub()
    if hub in ["test", "local", "staging", "production"]:
        return hub  # type: ignore[return-value]
    return "production"


def set_hub(hub_url: str) -> None:
    """Point subsequent commands in this process at a hub."""
    os.environ["CALKIT_HUB"] = normalize_hub_url(hub_url)


def normalize_hub_url(hub: str) -> str:
    """Normalize a hub URL, adding a scheme if missing: https, unless the
    host is local (localhost or a loopback address, which won't have
    certificates).
    """
    if not hub.startswith(("http://", "https://")):
        host = hub.split("/")[0]
        if host.startswith(("localhost", "127.")):
            hub = "http://" + hub
        else:
            hub = "https://" + hub
    return hub.rstrip("/")


# The project hub lookup result, keyed by (path, mtime, size) so edits to
# calkit.yaml invalidate it; get_hub is called several times per command
# and shouldn't re-parse the file each time
_project_hub_cache: dict[tuple[str, int, int], str | None] = {}


def _get_project_hub(wdir: str | None = None) -> str | None:
    """Read the declared ``hub`` of the project in ``wdir``, or the working
    directory, or its superproject's if it's a subproject with none.
    """
    import yaml

    import calkit.core

    fpath = os.path.abspath(os.path.join(wdir or os.getcwd(), "calkit.yaml"))
    try:
        st = os.stat(fpath)
    except OSError:
        return None
    key = (fpath, st.st_mtime_ns, st.st_size)
    if key not in _project_hub_cache:
        try:
            with open(fpath) as f:
                data = yaml.safe_load(f) or {}
            val = data.get("hub")
        except Exception:
            val = None
        _project_hub_cache[key] = val if isinstance(val, str) and val else None
    hub = _project_hub_cache[key]
    if hub is None:
        try:
            superproject_dir = calkit.core.get_superproject_dir(
                os.path.dirname(fpath)
            )
        except Exception:
            superproject_dir = None
        if superproject_dir is not None:
            return _get_project_hub(superproject_dir)
    return hub


@contextmanager
def _keyring_home() -> Iterator[None]:
    """Point HOME at the user's own home for a keyring call.

    The macOS keychain finds the login keychain through HOME when it's
    called, so a project that points HOME elsewhere would otherwise hide
    every stored secret, including hub credentials.
    """
    user_home = os.environ.get(USER_HOME_ENV_VAR)
    old_home = os.environ.get("HOME")
    if user_home is None or user_home == old_home:
        yield
        return
    os.environ["HOME"] = user_home
    try:
        yield
    finally:
        if old_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = old_home


def _get_default_hub() -> str | None:
    """Read ``default_hub`` from the base (unsuffixed) config file.

    Read directly rather than through ``Settings``, since the active hub
    determines which config file ``Settings`` reads, which would recurse.
    """
    import yaml

    fpath = os.path.join(get_user_home(), ".calkit", "config.yaml")
    try:
        with open(fpath) as f:
            data = yaml.safe_load(f) or {}
    except (FileNotFoundError, yaml.YAMLError):
        return None
    val = data.get("default_hub")
    if isinstance(val, str) and val:
        return val
    return None


def get_hub() -> str:
    """Return the active hub key: a built-in environment name or an
    arbitrary hub URL.

    ``CALKIT_HUB`` takes precedence and must be a hub URL (with or
    without scheme), e.g., ``https://staging.calkit.io``. Then the
    working directory project's declared ``hub``; then the
    ``default_hub`` config value (also a URL); then production
    (calkit.io).

    A hub is named by its URL, never by a deployment environment name:
    "staging" is the hub operator's word for one of its own instances,
    not something a project or a user's shell should have to know.
    ``CALKIT_ENV`` therefore doesn't select a hub; it's reserved for the
    test suite, whose environment gets its own isolated config.
    """
    hub = os.getenv("CALKIT_HUB")
    source = "CALKIT_HUB"
    if not hub and os.getenv("CALKIT_ENV") == "test":
        # The test environment has its own hub, and its own isolated
        # config and keyring service to go with it. Checked after
        # CALKIT_HUB so a test can still exercise real resolution
        # without giving up that isolation.
        return "test"
    if not hub:
        hub = _get_project_hub()
        source = "the project's hub"
    if not hub:
        hub = _get_default_hub()
        source = "default_hub"
    if not hub:
        return "production"
    if hub in ["test", "local", "staging", "production"]:
        raise ValueError(
            f"{source} must be a hub URL like https://calkit.io, not an "
            f"environment name ('{hub}')"
        )
    # Map built-in hub URLs to their environment names so they share
    # config with the env-based spellings
    from calkit.hub import env_for_hub

    hub = normalize_hub_url(hub)
    env = env_for_hub(hub)
    if env is not None:
        return env
    return hub


# The fields that are per-hub credentials; everything else in the config
# is shared across hubs
HUB_SCOPED_FIELDS = ["token", "access_token", "refresh_token", "dvc_token"]
# Every field whose value may live in the system keyring. Kept as a
# constant rather than derived from the model at each access, since it's
# consulted on every attribute read; a test keeps the two in step.
KEYRING_FIELDS = frozenset(
    HUB_SCOPED_FIELDS
    + [
        "github_token",
        "github_packages_token",
        "zenodo_token",
        "caltechdata_token",
        "overleaf_token",
        "overleaf_session",
    ]
)


def _hub_storage_key() -> str | None:
    """Return where the active hub's credentials live: ``None`` means the
    flat top level of the config (the default hub -- calkit.io, or the
    test environment's own instance), otherwise the hub URL keying a
    ``hubs`` sub-map and namespaced keyring entries.
    """
    hub = get_hub()
    if hub in ["production", "test"]:
        return None
    from calkit.hub import HUB_URLS

    return HUB_URLS.get(hub, hub)


def _keyring_username(key: str) -> str:
    """Return the keyring username for a config key, namespaced by hub
    for hub-scoped credentials of non-default hubs."""
    hub = _hub_storage_key()
    if hub is None or key not in HUB_SCOPED_FIELDS:
        return key
    return f"{key}@{hub}"


def get_app_name() -> str:
    return "calkit" + get_env_suffix()


def get_local_config_path() -> str:
    return os.path.join(".calkit", "config.yaml")


def get_config_yaml_fpath() -> str:
    return os.path.join(
        get_user_home(),
        ".calkit",
        f"config{get_env_suffix()}.yaml",
    )


# Secrets already fetched from the keyring this process, keyed by
# (service, username). Reading one is a keychain authorization prompt on
# macOS, and a command that reads the config twice shouldn't ask twice.
_secret_cache: dict[tuple[str, str], str | None] = {}


# On macOS, Apple's security tool reads and writes Calkit's items, since
# the keychain trusts only the program that last wrote one, and Python
# differs between installs and versions; any program running as the user
# can read them through the tool, as through a trusted Python before
_SECURITY = "/usr/bin/security"
# Mark the items Calkit wrote through the security tool, the second for
# values stored as hex, since the tool reads others back as hex anyway
_SECURITY_CREATOR = "ckit"
_SECURITY_HEX_CREATOR = "ckhx"
# A keychain call takes milliseconds, so one still running after this is
# waiting on a dialog
_SECURITY_TIMEOUT = 15
_SECURITY_ITEM_NOT_FOUND = 44


def _uses_security_tool() -> bool:
    if platform.system() != "Darwin" or not os.path.exists(_SECURITY):
        return False
    import keyring.backends.macOS

    return isinstance(keyring.get_keyring(), keyring.backends.macOS.Keyring)


def _has_terminal() -> bool:
    """Whether someone may be there to answer a keychain dialog."""
    import sys

    try:
        return sys.stdin is not None and sys.stdin.isatty()
    except (ValueError, OSError):
        return False


def _run_security(
    args: list[str], input: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the security tool, giving up on a dialog when no one can answer
    it, since a command run by an editor or agent would otherwise hang.
    """
    try:
        return subprocess.run(
            [_SECURITY, *args],
            input=input,
            capture_output=True,
            text=True,
            timeout=None if _has_terminal() else _SECURITY_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise keyring.errors.KeyringLocked(
            "The macOS keychain is waiting on a dialog to allow access, "
            "and with no terminal attached, nobody may be there to answer "
            "it; run the command again from a terminal and allow access"
        )


def _security_item(service: str, username: str) -> str | None:
    """Return an item's attributes, without its secret, so without asking
    the user, or ``None`` if there's no such item.
    """
    found = _run_security(
        ["find-generic-password", "-s", service, "-a", username]
    )
    if found.returncode == _SECURITY_ITEM_NOT_FOUND:
        return None
    if found.returncode != 0:
        raise keyring.errors.KeyringError(
            f"Can't find password on keychain: {found.stderr.strip()}"
        )
    return found.stdout


def _get_creator(attrs: str) -> str | None:
    """Return which of Calkit's creator codes an item has, if any."""
    for creator in (_SECURITY_CREATOR, _SECURITY_HEX_CREATOR):
        if f'"crtr"<uint32>="{creator}"' in attrs:
            return creator
    return None


def _delete_old_macos_secret(service: str, username: str) -> None:
    """Delete an item an older Calkit wrote, in-process first, since this
    Python may be trusted with it and the security tool isn't.
    """
    try:
        with _keychain_ui(False):
            keyring.delete_password(service, username)
        return
    except keyring.errors.KeyringError:
        pass
    if not _has_terminal():
        raise keyring.errors.KeyringLocked(
            f"Changing '{username}' in the macOS keychain needs a dialog to "
            "allow access, and with no terminal attached, nobody may be "
            "there to answer it; run 'calkit config list' in a terminal "
            "and allow access"
        )
    deleted = _run_security(
        ["delete-generic-password", "-s", service, "-a", username]
    )
    if deleted.returncode not in (0, _SECURITY_ITEM_NOT_FOUND):
        raise keyring.errors.PasswordDeleteError(
            f"Can't delete old password in keychain: {deleted.stderr.strip()}"
        )


def _set_macos_secret(service: str, username: str, value: str) -> bool:
    """Store a secret through the security tool, returning ``False`` if its
    command line would be over the 4 KiB it reads, or split in two.
    """

    def quote(s: str) -> str:
        return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'

    # A line break would end the command and start another, e.g., from a
    # hub URL a cloned project declares, so those stay with keyring
    if not (service.isprintable() and username.isprintable()):
        return False
    creator, stored = _SECURITY_CREATOR, value
    if not (value.isascii() and value.isprintable()):
        creator, stored = _SECURITY_HEX_CREATOR, value.encode("utf-8").hex()
    # On stdin rather than in the arguments, which other users can see
    command = (
        f"add-generic-password -U -c {creator} "
        f"-s {quote(service)} -a {quote(username)} -w {quote(stored)}\n"
    )
    if len(command.encode("utf-8")) > 4000:
        return False
    attrs = _security_item(service, username)
    if attrs is not None and _get_creator(attrs) is None:
        # Updating an item keeps who may read it, which doesn't include
        # the security tool, so replace it instead
        _delete_old_macos_secret(service, username)
    added = _run_security(["-i"], input=command)
    if added.returncode != 0:
        raise keyring.errors.PasswordSetError(
            f"Can't store password on keychain: {added.stderr.strip()}"
        )
    return True


@contextmanager
def _keychain_ui(allowed: bool) -> Iterator[None]:
    """Allow or forbid keychain dialogs from this process, so a read that
    would need one fails at once instead.
    """
    import ctypes
    import ctypes.util

    sec = ctypes.CDLL(ctypes.util.find_library("Security"))
    sec.SecKeychainGetUserInteractionAllowed.argtypes = (
        ctypes.POINTER(ctypes.c_bool),
    )
    sec.SecKeychainSetUserInteractionAllowed.argtypes = (ctypes.c_bool,)
    before = ctypes.c_bool(True)
    sec.SecKeychainGetUserInteractionAllowed(ctypes.byref(before))
    sec.SecKeychainSetUserInteractionAllowed(allowed)
    try:
        yield
    finally:
        sec.SecKeychainSetUserInteractionAllowed(before.value)


# Whether the user agreed to macOS asking to read older Calkit items,
# asked once per process
_old_items_allowed: bool | None = None


def _allow_old_items() -> bool:
    """Ask, in Calkit's words, before macOS asks to let this Python read
    items an older Calkit wrote, since its dialog names Python.
    """
    global _old_items_allowed
    if _old_items_allowed is None:
        import sys

        import typer

        python = os.path.basename(os.path.realpath(sys.executable))
        _old_items_allowed = typer.confirm(
            "Calkit needs to open your keychain to move logins an older "
            "version saved there, after which no Calkit install asks "
            f"again. macOS will ask whether '{python}', which runs Calkit, "
            "may use your keychain. Continue?",
            default=True,
            err=True,
        )
    return _old_items_allowed


def _get_macos_secret(service: str, username: str) -> str | None:
    attrs = _security_item(service, username)
    if attrs is None:
        return None
    creator = _get_creator(attrs)
    if creator is not None:
        found = _run_security(
            ["find-generic-password", "-s", service, "-a", username, "-w"]
        )
        if found.returncode == _SECURITY_ITEM_NOT_FOUND:
            return None
        if found.returncode != 0:
            raise keyring.errors.KeyringError(
                f"Can't get password from keychain: {found.stderr.strip()}"
            )
        stored = found.stdout.removesuffix("\n")
        if creator == _SECURITY_HEX_CREATOR:
            return bytes.fromhex(stored).decode("utf-8")
        return stored
    # Written by an older Calkit, so only the interpreters it trusts can
    # read it without a dialog, which is tried first
    try:
        with _keychain_ui(False):
            value = keyring.get_password(service, username)
    except keyring.errors.KeyringError as e:
        if not _has_terminal():
            raise keyring.errors.KeyringLocked(
                f"Reading '{username}' from the macOS keychain needs a "
                "dialog to allow access, and with no terminal attached, "
                "nobody may be there to answer it; run 'calkit config list' "
                "in a terminal and allow access, after which every Calkit "
                "install can read it without asking"
            ) from e
        if not _allow_old_items():
            raise keyring.errors.KeyringLocked(
                f"Not allowed to read '{username}' from the macOS keychain"
            ) from e
        with _keychain_ui(True):
            value = keyring.get_password(service, username)
    if value is not None:
        # Move it over so other installs can read it too
        try:
            _set_macos_secret(service, username, value)
        except keyring.errors.KeyringError as e:
            warnings.warn(f"Couldn't move '{username}' in the keychain: {e}")
    return value


def set_secret(key: str, value: str) -> None:
    """Sets a secret using keyring, handling byte conversion for Linux."""
    service_name = get_app_name()
    username = _keyring_username(key)
    with _keyring_home():
        if platform.system() == "Linux":
            value_bytes = value.encode("utf-8")
            keyring.set_password(service_name, username, value_bytes)  # type: ignore
        elif not _uses_security_tool() or not _set_macos_secret(
            service_name, username, value
        ):
            keyring.set_password(service_name, username, value)
    _secret_cache[(service_name, username)] = value


def get_secret(key: str) -> str | None:
    """Gets a secret using keyring, handling byte conversion for Linux."""
    service_name = get_app_name()
    username = _keyring_username(key)
    cache_key = (service_name, username)
    if cache_key in _secret_cache:
        return _secret_cache[cache_key]
    with _keyring_home():
        if _uses_security_tool():
            password = _get_macos_secret(service_name, username)
        else:
            password = keyring.get_password(service_name, username)
    if platform.system() == "Linux" and isinstance(password, bytes):
        password = password.decode("utf-8")
    _secret_cache[cache_key] = password
    return password


def forget_secret(key: str) -> None:
    """Read a secret from the keyring again the next time it's asked for,
    e.g., while waiting for another process to store it.
    """
    _secret_cache.pop((get_app_name(), _keyring_username(key)), None)


def delete_secret(key: str) -> None:
    """Delete a secret using keyring."""
    service_name = get_app_name()
    username = _keyring_username(key)
    _secret_cache.pop((service_name, username), None)
    with _keyring_home():
        if not _uses_security_tool():
            keyring.delete_password(service_name, username)
            return
        attrs = _security_item(service_name, username)
        if attrs is not None and _get_creator(attrs) is None:
            _delete_old_macos_secret(service_name, username)
            return
        deleted = _run_security(
            ["delete-generic-password", "-s", service_name, "-a", username]
        )
    if deleted.returncode == _SECURITY_ITEM_NOT_FOUND:
        raise keyring.errors.PasswordDeleteError("Password not found")
    if deleted.returncode != 0:
        raise keyring.errors.PasswordDeleteError(
            f"Can't delete password in keychain: {deleted.stderr.strip()}"
        )


class KeyringOptionalSecret(str):
    pass

    @classmethod
    def __get_pydantic_core_schema__(
        cls, source_type: Any, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return core_schema.no_info_before_validator_function(
            cls._convert, core_schema.str_schema()
        )

    @classmethod
    def _convert(cls, value: Any) -> "KeyringOptionalSecret":
        if not isinstance(value, str):
            raise TypeError("Expected a string")
        return cls(value)


class CalkitYamlSource(PydanticBaseSettingsSource):
    """Loads settings from the config YAML file, resolving hub-scoped
    credential fields from the active hub's ``hubs`` sub-map when the
    active hub isn't the config's default.
    """

    def get_field_value(
        self, field: FieldInfo, field_name: str
    ) -> tuple[Any, str, bool]:
        # Loading happens wholesale in __call__
        return (None, field_name, False)

    def __call__(self) -> dict[str, Any]:
        import yaml

        fpath = get_config_yaml_fpath()
        try:
            with open(fpath) as f:  # type: ignore[arg-type]
                data = yaml.safe_load(f) or {}
        except (FileNotFoundError, yaml.YAMLError):
            return {}
        if not isinstance(data, dict):
            return {}
        hubs = data.pop("hubs", None) or {}
        fields = self.settings_cls.model_fields
        out = {k: v for k, v in data.items() if k in fields}
        hub = _hub_storage_key()
        if hub is not None:
            # The flat credential entries belong to the default hub;
            # the active hub's live in its sub-map (possibly absent)
            for key in HUB_SCOPED_FIELDS:
                out.pop(key, None)
            sub = hubs.get(hub)
            if isinstance(sub, dict):
                out |= {k: v for k, v in sub.items() if k in HUB_SCOPED_FIELDS}
        return out


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        extra="ignore",
        env_prefix="CALKIT" + get_env_suffix(sep="_") + "_",
        # Not with CALKIT_NO_DOTENV, as for the rest of the CLI
        env_file=None if os.getenv("CALKIT_NO_DOTENV") else ".env",
        env_file_encoding="utf-8",
    )
    email: str | None = None
    # Who the user is, to prefill them as the first author of a release
    first_name: str | None = None
    last_name: str | None = None
    affiliation: str | None = None
    orcid: str | None = None
    # The hub commands target when no hub is otherwise specified; only
    # consulted from the base (unsuffixed) config file
    default_hub: str | None = None
    token: KeyringOptionalSecret | None = None
    access_token: KeyringOptionalSecret | None = None
    refresh_token: KeyringOptionalSecret | None = None
    dvc_token: KeyringOptionalSecret | None = None
    # Overrides the machine ID Calkit reads from the platform. For a machine
    # that was rebuilt but should still count as the same one, and for
    # platforms that supply no identifier of their own. Note that
    # 'calkit config get machine_id' reports this override and nothing else;
    # 'calkit describe system' reports the ID actually in effect.
    machine_id: str | None = None
    dataframe_engine: Literal["pandas", "polars"] = "pandas"
    # Upgrade Calkit when a daily check finds a new version; when false,
    # the check only notifies, and 'no-check' turns the check off
    auto_upgrade: bool | Literal["no-check"] = True
    run_history_length: int = 10
    # Whether to share which commands are used, as calkit.usage describes;
    # unset until answered, which counts as no
    share_usage: bool | None = None
    # What 'calkit open project' opens a project in: 'vscode', 'jupyterlab',
    # or a command that takes the project's folder, e.g., 'cursor'
    default_editor: str = "vscode"
    github_token: KeyringOptionalSecret | None = None
    # Kept apart from github_token, since pushing to the GitHub Container
    # Registry needs the 'write:packages' scope, which the token Calkit uses
    # for the GitHub API doesn't carry
    github_packages_token: KeyringOptionalSecret | None = None
    zenodo_token: KeyringOptionalSecret | None = None
    caltechdata_token: KeyringOptionalSecret | None = None
    overleaf_token: KeyringOptionalSecret | None = None
    # Browser session cookie, for syncing without Overleaf's Git integration
    overleaf_session: KeyringOptionalSecret | None = None
    # A hash of the last Git token Overleaf rejected, so one still saved to
    # the hub isn't tried again before the session
    overleaf_rejected_token_sha: str | None = None
    # Default archival service for releases
    default_archival_service: Literal["zenodo", "caltechdata"] = "zenodo"
    # Which fields have been resolved from the keyring, so a secret that
    # is genuinely absent isn't looked up again, and an assignment (even
    # of None) isn't overwritten by what's still stored
    _resolved_secrets: set[str] = PrivateAttr(default_factory=set)

    def __getattribute__(self, name: str) -> Any:
        """Fetch a secret from the keyring the first time it's read.

        Fetching one costs a keychain authorization prompt on macOS, and
        reading the config used to fetch all eight up front -- so opening
        a project prompted eight times for secrets no command wanted.
        Most commands need one of them, and plenty need none.
        """
        if name not in KEYRING_FIELDS:
            return super().__getattribute__(name)
        value = super().__getattribute__(name)
        if value is not None:
            return value
        # A private attribute doesn't live in __dict__, so it's reached by
        # ordinary lookup (which falls through to pydantic) rather than by
        # asking object for it directly
        resolved = self._resolved_secrets
        if name in resolved:
            return None
        resolved.add(name)
        secret = get_secret(name) if supports_keyring() else None
        if secret is not None:
            # Straight into __dict__ so model_dump sees it too: write()
            # reads an absent value as "delete this from the keyring"
            super().__getattribute__("__dict__")[name] = secret
        return secret

    def model_dump(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """Dump the settings, resolving any secret not yet read.

        Serialization reads ``__dict__`` rather than going through
        attribute access, so an unresolved secret would dump as None --
        which ``write`` reads as "delete this credential", and callers
        read as "there isn't one".
        """
        for key in KEYRING_FIELDS:
            getattr(self, key)
        return super().model_dump(*args, **kwargs)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in KEYRING_FIELDS:
            # An explicit value wins over the keyring, including a None
            # meaning "forget this credential"
            self._resolved_secrets.add(name)
        super().__setattr__(name, value)

    @field_validator("orcid")
    @classmethod
    def _normalize_orcid(cls, v: str | None) -> str | None:
        # Checked when set, rather than when a release is already underway
        if v is None:
            return v
        from calkit.core import normalize_orcid

        return normalize_orcid(v)

    @field_validator("default_hub")
    @classmethod
    def _validate_default_hub(cls, v: str | None) -> str | None:
        # Environment names are deployment-internal vocabulary; the hub
        # is identified by its URL
        if v in ["test", "local", "staging", "production"]:
            raise ValueError(
                "default_hub must be a hub URL like https://calkit.io, "
                "not an environment name"
            )
        return v

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource]:
        def without_share_usage(
            source: PydanticBaseSettingsSource,
        ) -> Callable[[], dict[str, Any]]:
            """Leave the user's consent out of a source a project can set,
            e.g., its .env, which would otherwise be saved as their answer.
            """
            return lambda: {
                k: v for k, v in source().items() if k != "share_usage"
            }

        return (
            init_settings,
            without_share_usage(env_settings),
            without_share_usage(dotenv_settings),
            CalkitYamlSource(settings_cls),
        )  # type: ignore

    def write(self) -> None:
        import yaml

        fpath = get_config_yaml_fpath()
        base_dir = os.path.dirname(fpath)
        os.makedirs(base_dir, exist_ok=True)
        # Without reading secrets nothing asked for, which can mean a
        # keychain dialog, since an unread one hasn't changed
        cfg = super().model_dump()
        # Remove anything that should be in the keyring; hub-scoped
        # credentials get hub-namespaced usernames via set/delete_secret
        if supports_keyring():
            for key, value in Settings.model_fields.items():
                if (
                    KeyringOptionalSecret in get_type_args(value.annotation)
                ) and key in cfg:
                    secret_val = cfg.pop(key)
                    if (
                        secret_val is None
                        and key not in self._resolved_secrets
                    ):
                        continue
                    # Only what changed, so a token refresh leaves the
                    # others, and who may read them, alone
                    stored = (get_app_name(), _keyring_username(key))
                    if _secret_cache.get(stored, ...) == secret_val:
                        continue
                    if secret_val is not None:
                        try:
                            set_secret(key, secret_val)
                        except keyring.errors.KeyringError as e:
                            # E.g., a service started at boot can't reach
                            # the login keychain, so it stays in this file,
                            # as it would with no keyring at all
                            warnings.warn(
                                f"Couldn't store {key} in the keyring ({e}); "
                                f"saving it in {fpath} instead"
                            )
                            cfg[key] = secret_val
                    else:
                        try:
                            delete_secret(key)
                        except keyring.errors.KeyringError:
                            # Ignore errors when deleting secrets
                            pass
        # Preserve other hubs' credential sub-maps from the existing file
        try:
            with open(fpath) as f:
                existing = yaml.safe_load(f) or {}
        except (FileNotFoundError, yaml.YAMLError):
            existing = {}
        hubs = existing.get("hubs") if isinstance(existing, dict) else None
        hubs = hubs if isinstance(hubs, dict) else {}
        hub = _hub_storage_key()
        if hub is not None:
            # This model's credential values belong to the active hub's
            # sub-map, not the flat top level (which is the default
            # hub's); drop absent values rather than writing nulls
            sub = {
                k: cfg.pop(k)
                for k in HUB_SCOPED_FIELDS
                if k in cfg and cfg[k] is not None
            }
            for k in HUB_SCOPED_FIELDS:
                cfg.pop(k, None)
            if sub:
                hubs[hub] = sub
            else:
                hubs.pop(hub, None)
            # The flat credentials in the file (the default hub's) were
            # not loaded into this model, so restore them from the file
            for k in HUB_SCOPED_FIELDS:
                if isinstance(existing, dict) and k in existing:
                    cfg[k] = existing[k]
        if hubs:
            cfg["hubs"] = hubs
        with open(fpath, "w") as f:
            yaml.safe_dump(cfg, f)
        # Ensure permissions are user read/write only
        os.chmod(fpath, 0o600)


def read(project_env: bool = True) -> Settings:
    """Read the config, without the working directory's ``.env``, i.e., a
    project's, unless ``project_env``, e.g., for a process that changes
    directory into projects while it reads the machine's settings.
    """
    # Update the env prefix in case the environment has changed since
    # import; the YAML source resolves its file path itself
    Settings.model_config["env_prefix"] = (
        "CALKIT" + get_env_suffix(sep="_") + "_"
    )
    if not project_env:
        # pydantic-settings' own argument, which mypy doesn't know of
        return Settings(_env_file=None)  # type: ignore[call-arg]
    return Settings()


# The user's own details as an author, which prefill releases
USER_AUTHOR_FIELDS = ["first_name", "last_name", "affiliation", "orcid"]


def _bare_orcid(orcid: str | None) -> str | None:
    """Get the bare identifier from an ORCID, checking it on the way."""
    if not orcid:
        return None
    from calkit.core import normalize_orcid

    return normalize_orcid(orcid).removeprefix("https://orcid.org/")


def get_user_author(git_fallback: bool = True) -> dict:
    """Get the user's own author details, with a bare ORCID.

    Unset fields are ``None``. With ``git_fallback``, a name missing from the
    config is taken from Git's ``user.name``.
    """
    settings = read()
    author = {f: getattr(settings, f) for f in USER_AUTHOR_FIELDS}
    author["orcid"] = _bare_orcid(author["orcid"])
    if git_fallback and not (author["first_name"] and author["last_name"]):
        try:
            git_name = subprocess.run(
                ["git", "config", "--get", "user.name"],
                capture_output=True,
                text=True,
            ).stdout.strip()
        except OSError:
            git_name = ""
        first, _, last = git_name.rpartition(" ")
        if first and last:
            author["first_name"] = author["first_name"] or first
            author["last_name"] = author["last_name"] or last
    return author


def differs_from_user_author(author: dict) -> bool:
    """Check whether an author's details differ from the user's saved ones."""
    saved = get_user_author(git_fallback=False)
    for field in USER_AUTHOR_FIELDS:
        value = author.get(field) or None
        if field == "orcid":
            value = _bare_orcid(value)
        if value != saved[field]:
            return True
    return False


def save_user_author(author: dict) -> None:
    """Save an author's details as the user's own.

    Fields the author doesn't have are cleared rather than kept, so an old
    ORCID or affiliation can't end up attached to a new name.
    """
    settings = read()
    for field in USER_AUTHOR_FIELDS:
        value = author.get(field) or None
        if field == "orcid" and value is not None:
            from calkit.core import normalize_orcid

            value = normalize_orcid(value)
        setattr(settings, field, value)
    settings.write()
