"""Logic for checking project requirements declared in ``calkit.yaml``.

The ``app``, ``env-var``, and ``calkit-config`` kinds are handled directly
by :func:`calkit.core.check_dep_exists`. This module adds support for the
``env-var-path`` kind, an env var holding a path that must exist, and the
``setup`` kind, which represents a per-machine precondition that isn't a
file -- the canonical example is ``gh auth login``, which must be done
once per clone and can be probed with ``gh auth status`` -- and the
``aws-credentials`` kind, a setup step Calkit knows how to check itself.

A ``setup`` requirement declares:

- ``check_command``: a shell command; exit 0 = satisfied.
- ``setup_command``: optional. Printed as a fix-it command for non-TTY
  runs (CI); on an interactive TTY the user is asked before we exec it.
- ``cache_ttl``: optional. Successful checks are cached in
  ``.calkit/local/dep-checks.sqlite`` for this long (default
  :data:`DEFAULT_SETUP_CACHE_TTL`) so repeated ``calkit run`` invocations
  don't re-probe network-bound commands. Cache entries also invalidate
  whenever the ``check_command`` itself changes, so editing
  ``calkit.yaml`` never silently relies on a stale result. Set
  ``cache_ttl: 0`` to disable caching for a specific requirement.

To run a command inside a project environment, the user prefixes it with
``calkit xenv -n <env> --`` explicitly -- there's no implicit wrap,
because explicit is easier to reason about when commands fail.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import subprocess
import time
from typing import Any, Callable, Mapping

# Path constants are duplicated from ``calkit/dvc/zip.py`` rather than
# imported to avoid pulling the DVC stack in for a simple dep check.
LOCAL_DIR = ".calkit/local"
DEP_CHECK_CACHE_PATH = LOCAL_DIR + "/dep-checks.sqlite"
# How long to cache a successful setup-dep check by default. One day is
# short enough that expiring credentials surface within a workday, and
# long enough that repeated ``calkit run`` invocations during active
# development don't re-probe network checks every time. Override per dep
# with ``cache_ttl``, or disable for one dep with ``cache_ttl: 0``.
DEFAULT_SETUP_CACHE_TTL = 24 * 60 * 60
# AWS session credentials, e.g., from SSO, often last only hours.
DEFAULT_AWS_CACHE_TTL = 60 * 60
_TTL_UNITS = {
    "s": 1,
    "m": 60,
    "h": 60 * 60,
    "d": 24 * 60 * 60,
    "w": 7 * 24 * 60 * 60,
}
_TTL_RE = re.compile(r"^\s*(\d+)\s*([smhdw]?)\s*$", re.IGNORECASE)


def _format_uvx_from(spec: str) -> str:
    """Format a calkit version spec into a ``uvx --from`` argument.

    A bare version like ``0.38`` becomes ``calkit-python@0.38`` (uv's
    exact-pin shorthand); a PEP 440 specifier like ``>=0.38`` is
    appended directly, e.g. ``calkit-python>=0.38``.
    """
    spec = spec.strip()
    if not spec:
        return "calkit-python"
    if spec[0].isdigit():
        return f"calkit-python@{spec}"
    return f"calkit-python{spec}"


def _suggest_version_from_spec(spec: str) -> str | None:
    """Pull the first version-looking token out of ``spec`` for a hint."""
    m = re.search(r"\d[\w.+\-!]*", spec)
    return m.group(0) if m else None


def get_found_values(
    requirements: list[dict],
    app_versions: dict,
    environ: Mapping[str, str] | None = None,
) -> dict:
    """What a run found for these normalized requirements, to record with it,
    by kind, so names of different kinds can't collide.

    ``apps`` has each app's version, from ``app_versions``, keyed like a
    system description's, e.g., ``pandoc_version``, or ``found`` when it
    can't be read. Calkit's own is the run's ``calkit_version``.
    ``env_vars`` has each environment variable that was set, with what its
    requirement's ``record`` says to keep of its value, from ``environ``:
    None for nothing, which is the default, since they're meant to let a
    stage work rather than change what it makes, and may hold secrets, the
    value itself, or ``{"sha256": ...}``. A variable declared more than
    once keeps the most, but a hash over the value, since a hash is asked
    for to keep it secret. ``setup`` lists the setup steps that passed.
    ``matlab`` has the MATLAB release found and the products needed.
    Machine properties are the run's ``system``.
    """
    from calkit.core import extract_version, system_property_requirement_kinds
    from calkit.install import NAME_ALIASES

    if environ is None:
        environ = os.environ
    apps: dict[str, str] = {}
    env_var_modes: dict[str, bool | str] = {}
    setup: list[str] = []
    matlab: dict[str, Any] = {}
    matlab_reqs: list[dict] = []
    for req in requirements:
        name = req["name"]
        kind = req["kind"]
        if kind == "app":
            binary = NAME_ALIASES.get(name, name)
            if binary == "calkit":
                continue
            raw = app_versions.get(f"{binary.lower()}_version")
            apps[name] = (extract_version(raw) if raw else None) or "found"
        elif kind == "matlab":
            matlab_reqs.append(req)
        elif kind in ("env-var", "env-var-path"):
            mode = req.get("record") or False
            if env_var_modes.get(name) != "hash":
                env_var_modes[name] = mode or env_var_modes.get(name, False)
        elif kind not in system_property_requirement_kinds():
            setup.append(name)
    # The release on the PATH, which a stage runs with, and every one's
    # products
    if matlab_reqs:
        import calkit.matlab

        root = calkit.matlab.get_path_root()
        if root is not None:
            matlab["release"] = calkit.matlab.get_release(root)
            matlab["products"] = sorted(
                {
                    p
                    for r in matlab_reqs
                    for p in calkit.matlab.normalize_products(
                        r.get("products")
                    )
                }
            )
    env_vars: dict[str, Any] = {}
    for name, mode in sorted(env_var_modes.items()):
        value = environ.get(name)
        if not mode or value is None:
            env_vars[name] = None
        elif mode == "hash":
            sha = hashlib.sha256(value.encode("utf-8")).hexdigest()
            env_vars[name] = {"sha256": sha}
        else:
            env_vars[name] = value
    found: dict[str, Any] = {}
    if apps:
        found["apps"] = apps
    if env_vars:
        found["env_vars"] = env_vars
    if setup:
        found["setup"] = sorted(set(setup))
    if matlab:
        found["matlab"] = matlab
    return found


def check_calkit_version(spec: str) -> None:
    """Verify the running calkit satisfies ``spec`` (e.g. ``>=0.38``).

    Raises ``ValueError`` with a fix-it message pointing the user at
    ``calkit --use-version`` or ``calkit upgrade`` when the installed
    version is outside the requested specifier. A bare version like
    ``0.38`` is interpreted as ``==0.38`` so users can write
    ``- calkit==0.38`` or simply ``- calkit>=0.38`` in ``calkit.yaml``.
    """
    import calkit

    raw = (spec or "").strip()
    if not raw:
        return
    spec_str = raw if raw[0] in "<>=!~" else f"=={raw}"
    try:
        meets = calkit.version_meets(calkit.__version__, raw)
    except ValueError as e:
        raise ValueError(f"Invalid calkit version spec '{spec}': {e}")
    # A dev/editable install with an unparseable version doesn't block
    if meets is not False:
        return
    suggested = _suggest_version_from_spec(spec_str)
    msg = (
        f"calkit{spec_str} required, but installed version is "
        f"{calkit.__version__}."
    )
    if suggested:
        msg += (
            f" Re-run with 'calkit --use-version {suggested} ...' or "
            "upgrade with 'calkit upgrade'."
        )
    else:
        msg += " Upgrade with 'calkit upgrade'."
    raise ValueError(msg)


def parse_ttl(ttl: str | int | float) -> int:
    """Parse a TTL like ``30s``, ``5m``, ``2h``, ``7d``, ``1w`` into seconds.

    Bare numbers are seconds. ``0`` disables caching (caller's contract).
    Raises ``ValueError`` on garbage so misconfiguration surfaces at
    check time rather than silently disabling the cache.
    """
    if isinstance(ttl, (int, float)):
        return int(ttl)
    m = _TTL_RE.match(str(ttl))
    if m is None:
        raise ValueError(
            f"Invalid cache_ttl '{ttl}'; expected forms like '30s', '5m', "
            "'2h', '7d', '1w', or a bare integer number of seconds"
        )
    n, unit = m.groups()
    return int(n) * _TTL_UNITS.get(unit.lower(), 1)


def _hash_check_cmd(check: str | None) -> str:
    """Hash the check command so cache entries invalidate when it changes."""
    return hashlib.sha256((check or "").encode("utf-8")).hexdigest()


def _cache_path(wdir: str | None) -> str:
    return (
        os.path.join(wdir, DEP_CHECK_CACHE_PATH)
        if wdir
        else DEP_CHECK_CACHE_PATH
    )


def _cache_open(wdir: str | None):
    """Open the SqliteDict cache, creating the local dir on demand."""
    from sqlitedict import SqliteDict

    import calkit

    calkit.ensure_local_dir(wdir)
    return SqliteDict(_cache_path(wdir), autocommit=True)


def cache_lookup(
    name: str,
    check: str | None,
    *,
    wdir: str | None = None,
) -> dict | None:
    """Return a fresh cache entry for ``name``, or None if missing/expired.

    Entries also invalidate when the ``check`` command hash changes, so
    editing ``calkit.yaml`` never silently relies on a stale result.
    """
    if not os.path.isfile(_cache_path(wdir)):
        return None
    with _cache_open(wdir) as cache:
        entry = cache.get(name)
        if not entry:
            return None
        ttl_s = entry.get("ttl_seconds", 0)
        passed_at = entry.get("passed_at", 0)
        if ttl_s > 0 and (time.time() - passed_at) > ttl_s:
            return None
        if entry.get("check_hash") != _hash_check_cmd(check):
            return None
        return entry


def cache_record(
    name: str,
    check: str | None,
    ttl_seconds: int,
    *,
    wdir: str | None = None,
) -> None:
    with _cache_open(wdir) as cache:
        cache[name] = {
            "passed_at": time.time(),
            "ttl_seconds": int(ttl_seconds),
            "check_hash": _hash_check_cmd(check),
        }


def cache_clear(*, wdir: str | None = None) -> None:
    """Remove all cached dependency-check entries (used by ``--no-cache``)."""
    if not os.path.isfile(_cache_path(wdir)):
        return
    with _cache_open(wdir) as cache:
        cache.clear()


def describe_cache_hit(name: str, entry: dict) -> str:
    """Say a requirement passed as of a cache entry, and how long ago."""
    age_s = max(int(time.time() - entry.get("passed_at", 0)), 0)
    # In its largest whole unit, e.g., 2h rather than 2h13m
    unit = next(
        (u for u, n in reversed(_TTL_UNITS.items()) if age_s >= n), "s"
    )
    return f"{name}: passed {age_s // _TTL_UNITS[unit]}{unit} ago (cached)"


def _run_shell(
    cmd: str, *, capture: bool = True
) -> subprocess.CompletedProcess:
    """Run ``cmd`` through the user's shell; mirrors how they would run it."""
    return subprocess.run(cmd, shell=True, capture_output=capture, text=True)


def _resolve_cache_ttl(
    req: dict[str, Any], default: int = DEFAULT_SETUP_CACHE_TTL
) -> int:
    """Resolve the effective cache TTL for a setup req.

    Defaults to ``default`` when ``cache_ttl`` is absent; ``cache_ttl: 0``
    explicitly disables caching.
    """
    raw = req.get("cache_ttl")
    if raw is None:
        return default
    return parse_ttl(raw)


def check_setup_dep(
    req: dict[str, Any],
    *,
    interactive: bool | None = None,
    use_cache: bool = True,
    wdir: str | None = None,
    report: Callable[[str], None] | None = None,
) -> bool:
    """Check a ``kind: setup`` dependency.

    Returns True if satisfied (or successfully made satisfied via the
    setup command), False otherwise. Successful checks are cached for
    ``cache_ttl`` (defaulting to one day) under ``.calkit/local`` so
    repeated runs skip re-probing. The caller can pass ``use_cache=False``
    to bypass and force re-probing, which the CLI exposes as ``--no-cache``.
    ``report`` is told how a satisfied one was met, e.g., from the cache.
    """
    name = req.get("name")
    if not name:
        raise ValueError(f"setup requirement missing 'name': {req}")
    check_command = req.get("check_command")
    setup_command = req.get("setup_command")
    if not check_command:
        raise ValueError(
            f"setup requirement '{name}' must declare 'check_command'"
        )
    if interactive is None:
        from calkit.core import is_tty

        interactive = is_tty()
    ttl_seconds = _resolve_cache_ttl(req)
    # Cache hit short-circuits the probe entirely.
    if use_cache and ttl_seconds > 0:
        hit = cache_lookup(name, check_command, wdir=wdir)
        if hit is not None:
            if report is not None:
                report(describe_cache_hit(name, hit))
            return True

    def probe() -> str | None:
        result = _run_shell(check_command)
        if result.returncode == 0:
            return None
        return (result.stderr or result.stdout or "").strip()

    return _probe_or_set_up(
        name=name,
        probe=probe,
        cache_key=check_command,
        setup_command=setup_command,
        interactive=interactive,
        ttl_seconds=ttl_seconds,
        wdir=wdir,
        report=report,
    )


def check_aws_credentials_req(
    req: dict[str, Any],
    *,
    interactive: bool | None = None,
    use_cache: bool = True,
    wdir: str | None = None,
    report: Callable[[str], None] | None = None,
) -> bool:
    """Check a ``kind: aws-credentials`` dependency.

    Credentials are valid if ``aws sts get-caller-identity`` succeeds, and
    are for the right account if it reports ``account_id``. Without a
    declared ``setup_command``, the fix offered is ``aws sso login`` for a
    profile set up for SSO, else ``aws configure``.
    """
    import json
    import shutil

    if shutil.which("aws") is None:
        raise ValueError(
            "The AWS CLI ('aws') is needed to check AWS credentials, but it "
            "isn't installed"
        )
    name = req.get("name") or "aws-credentials"
    profile = req.get("profile")
    account_id = req.get("account_id")
    if account_id is not None:
        account_id = str(account_id)
    profile_args = ["--profile", profile] if profile else []
    cmd = ["aws", "sts", "get-caller-identity", "--output", "json"]
    cmd += profile_args
    if interactive is None:
        from calkit.core import is_tty

        interactive = is_tty()
    ttl_seconds = _resolve_cache_ttl(req, default=DEFAULT_AWS_CACHE_TTL)
    # The account and what selects credentials are part of the key, so
    # changing them invalidates the cache; only the key's hash is stored
    aws_env = [
        f"{var}={os.environ.get(var, '')}"
        for var in (
            "AWS_PROFILE",
            "AWS_DEFAULT_PROFILE",
            "AWS_ACCESS_KEY_ID",
            "AWS_CONFIG_FILE",
            "AWS_SHARED_CREDENTIALS_FILE",
        )
    ]
    cache_key = " ".join(cmd + aws_env) + f" == {account_id}"
    if use_cache and ttl_seconds > 0:
        hit = cache_lookup(name, cache_key, wdir=wdir)
        if hit is not None:
            if report is not None:
                report(describe_cache_hit(name, hit))
            return True

    def probe() -> str | None:
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            return (result.stderr or result.stdout or "").strip()
        try:
            found = str(json.loads(result.stdout).get("Account"))
        except (ValueError, AttributeError):
            return f"Unexpected output from AWS CLI: {result.stdout.strip()}"
        if account_id is not None and found != account_id:
            return (
                f"Credentials are for account {found}, but {account_id} is "
                "required"
            )
        return None

    def default_setup_command() -> str:
        sso = any(
            subprocess.run(
                ["aws", "configure", "get", key] + profile_args,
                capture_output=True,
                text=True,
            ).stdout.strip()
            for key in ("sso_session", "sso_start_url")
        )
        return " ".join(
            ["aws", "sso login" if sso else "configure"]
            + [shlex.quote(a) for a in profile_args]
        )

    return _probe_or_set_up(
        name=name,
        probe=probe,
        cache_key=cache_key,
        setup_command=req.get("setup_command") or default_setup_command,
        interactive=interactive,
        ttl_seconds=ttl_seconds,
        wdir=wdir,
        report=report,
    )


def check_font_req(
    req: dict[str, Any],
    *,
    interactive: bool | None = None,
    wdir: str | None = None,
    report: Callable[[str], None] | None = None,
) -> bool:
    """Check a ``kind: font`` requirement, installing its fonts for the user
    if they're not installed and it's agreed to.

    A font is installed if a file of the same name is in one of the
    machine's font folders. ``path`` is the project's files, folders, or
    glob patterns, from which what's missing is installed. Without one, the
    font is installed if one with its family ``name`` is, as apps find
    fonts, which can't be installed.
    """
    import glob

    from calkit import fonts
    from calkit.core import confirm, is_tty

    def squash(family: str) -> str:
        """Lowercase without spaces, hyphens, or underscores, so a family's
        name written as its file or PostScript name, e.g., 'CharisSIL',
        matches it."""
        return re.sub(r"[\s_-]", "", family).casefold()

    name = req["name"]
    if not req.get("path"):
        installed = fonts.get_installed_families()
        if name.casefold() in {family.casefold() for family in installed}:
            if report is not None:
                report(f"{name}: installed")
            return True
        print(f"Font '{name}' is not installed")
        similar = sorted(f for f in installed if squash(f) == squash(name))
        if similar:
            print(f"  Did you mean '{similar[0]}'? Fonts go by family name")
        return False
    patterns = req.get("path") or []
    if isinstance(patterns, str):
        patterns = [patterns]
    # Each font file by name, with where it is in the project, if it's there
    files: dict[str, str | None] = {}
    not_pulled = []
    for pattern in patterns:
        matches = sorted(glob.glob(os.path.join(wdir or ".", pattern)))
        if not matches:
            if any(c in pattern for c in "*?[") or pattern.endswith("/"):
                not_pulled.append(pattern)
            else:
                files.setdefault(os.path.basename(pattern), None)
        for match in matches:
            if not os.path.isdir(match):
                files[os.path.basename(match)] = match
                continue
            found = sorted(
                os.path.join(root, fname)
                for root, _, fnames in os.walk(match)
                for fname in fnames
                if fname.lower().endswith(fonts.EXTENSIONS)
            )
            # One with no fonts hasn't had them pulled
            if not found:
                not_pulled.append(pattern)
            for path in found:
                files[os.path.basename(path)] = path
    not_installed = [f for f in files if fonts.find(f) is None]
    if not not_installed and not not_pulled:
        if report is not None:
            report(f"{name}: installed")
        return True
    print(f"Font '{name}' is not installed")
    not_pulled += [f for f in not_installed if files[f] is None]
    if not_pulled:
        print(
            f"  Missing font file: {', '.join(not_pulled)}; if it's stored "
            "with DVC, run 'calkit pull'"
        )
        return False
    folder = fonts.get_user_dir()
    if interactive is None:
        interactive = is_tty()
    if not interactive:
        print("  To install, run:  calkit check reqs --install")
        return False
    if not confirm(f"Install {', '.join(not_installed)} in {folder}?"):
        return False
    from calkit.install import record_install

    to_install = [p for f in not_installed if (p := files[f]) is not None]
    fonts.install(to_install)
    record_install(
        f"font:{name}",
        {
            "script": f"Copied {', '.join(not_installed)} into {folder}",
            "path_add": [],
        },
    )
    if any(fonts.find(f) is None for f in not_installed):
        print(f"  Copied into {folder}, but still not found there")
        return False
    if report is not None:
        report(f"{name}: installed now")
    return True


def prompt_and_store_env_var(
    name: str,
    *,
    default: str | None = None,
    dotenv_path: str = ".env",
) -> str | None:
    """Prompt the user for an env-var value, persist it to ``.env``, set it
    on ``os.environ``, and return the value.

    Returns ``None`` if the user aborted (EOF / no value and no default).
    The caller decides whether that is fatal. ``.env`` is appended to
    ``.gitignore`` if not already ignored, mirroring ``calkit check
    env-vars`` so secrets don't sneak into git.
    """
    import dotenv

    prompt = f"Enter a value for {name}"
    if default is not None:
        prompt += f" [{default}]"
    try:
        raw = input(prompt + ": ")
    except EOFError:
        return None
    value = raw.strip() or default
    if value is None:
        return None
    dotenv.set_key(
        dotenv_path=dotenv_path, key_to_set=name, value_to_set=value
    )
    os.environ[name] = value
    _ensure_env_gitignored(dotenv_path)
    return value


def prompt_for_env_var_req(req: dict[str, Any]) -> str | None:
    """Ask for a missing ``env-var`` dependency's value and store it.

    A declared ``setup_command`` is offered first, attached to the
    terminal, since getting a value often means a login flow, e.g.,
    ``claude setup-token``, that ends by printing it for the user to copy.
    Without a terminal it's only printed, so piped input is the value.
    """
    from calkit.core import is_tty

    if req["kind"] == "env-var-path":
        return prompt_for_env_var_path_req(req)
    name = req["name"]
    print(f"Missing env var '{name}'")
    for key in ("description", "notes"):
        if req.get(key):
            print(f"  {str(req[key]).strip()}")
    setup_command = req.get("setup_command")
    if setup_command and not is_tty():
        print(f"  To get a value, run:  {setup_command}")
    elif setup_command:
        _offer_setup_command(setup_command, "to get a value")
    return prompt_and_store_env_var(name, default=req.get("default"))


def _offer_setup_command(setup_command: str, purpose: str) -> None:
    """Ask to run a requirement's ``setup_command``, and run it if agreed."""
    from calkit.core import confirm

    if confirm(f"Run {setup_command!r} {purpose}?"):
        result = _run_shell(setup_command, capture=False)
        if result.returncode != 0:
            print(f"  {setup_command!r} exited {result.returncode}.")


def resolve_env_var_path(name: str, dotenv_path: str = ".env") -> str | None:
    """Get the path an env var resolves to on this machine, if it exists.

    ``.env`` doesn't override a variable that's already set, so when the
    value set elsewhere, e.g., in the shell or a parent project's ``.env``,
    is a path that doesn't exist, the one saved in this ``.env`` is used
    instead, and set on ``os.environ`` for the rest of the run. Otherwise
    a path saved after the other went stale would never take effect.
    """
    import sys

    import dotenv

    def is_usable(path: str | None) -> bool:
        # A relative path would only hold from one directory, e.g., not a
        # subproject's or a stage's
        return (
            path is not None and os.path.isabs(path) and os.path.exists(path)
        )

    value = os.environ.get(name)
    if is_usable(value):
        return value
    saved = (
        dotenv.dotenv_values(dotenv_path).get(name)
        if os.path.isfile(dotenv_path)
        else None
    )
    if saved is None or not is_usable(saved):
        return None
    if value:
        # On stderr, so it can't corrupt, e.g., 'calkit status --json'
        print(
            f"Using '{name}' from {dotenv_path}, since it's set elsewhere "
            f"to a missing path: {value}",
            file=sys.stderr,
        )
    os.environ[name] = saved
    return saved


def _describe_missing_path(value: str) -> str:
    """Say what's wrong with an ``env-var-path`` value that isn't a path."""
    if not os.path.isabs(value) and os.path.exists(value):
        return f"is a relative path, which needs to be absolute: {value}"
    msg = f"is a path that doesn't exist: {value}"
    if value.strip()[:1] in ("'", '"'):
        msg += " (its quotes are part of the value, so remove them)"
    return msg


def get_env_var_path_candidates(req: dict[str, Any]) -> list[str]:
    """Get the existing paths an ``env-var-path`` requirement could be.

    They're in the order of its ``default``, which is a path rather than a
    pattern, then its ``search_paths`` patterns, with the highest version
    first within a pattern, so ``App_2.10`` is suggested ahead of
    ``App_2.9``, ``App_2.1.3`` ahead of ``App_2.1``, and ``App_3.0`` ahead
    of ``App_3.0-rc1``.
    """
    import glob

    def get_version_key(path: str) -> list[tuple[tuple[int, ...], int, str]]:
        # Part by part, by a part's first dotted number, with a release
        # ahead of anything suffixed to it, e.g., '-rc1', but not a file
        # extension
        key: list[tuple[tuple[int, ...], int, str]] = []
        for part in re.split(r"[\\/]", path.lower()):
            stem = re.sub(r"\.[a-z]\w*$", "", part)
            match = re.search(r"\d+(?:[._-]\d+)*", stem)
            if match is None:
                key.append(((), 0, part))
                continue
            numbers = tuple(int(n) for n in re.split(r"[._-]", match[0]))
            suffix = stem[match.end() :]
            key.append((numbers, 0 if suffix else 1, part))
        return key

    def expand(path: str) -> str:
        return os.path.expanduser(os.path.expandvars(path))

    search_paths = req.get("search_paths") or []
    patterns = (
        [search_paths] if isinstance(search_paths, str) else list(search_paths)
    )
    found: dict[str, str] = {}
    if req.get("default") and os.path.exists(expand(req["default"])):
        path = os.path.abspath(expand(req["default"]))
        found[os.path.normcase(path)] = path
    for pattern in patterns:
        for path in sorted(
            glob.glob(expand(pattern)), key=get_version_key, reverse=True
        ):
            path = os.path.abspath(path)
            found.setdefault(os.path.normcase(path), path)
    return list(found.values())


def prompt_for_env_var_path_req(
    req: dict[str, Any], dotenv_path: str = ".env"
) -> str | None:
    """Ask where an ``env-var-path`` requirement's path is and store it.

    What the search finds is offered, so the usual answer is a single key
    press. Finding nothing is a chance to install it and search again,
    since an app that needs a license or a download can't be installed
    for the user. Answering 'skip' returns ``None``, so someone without
    the app can still run the stages that don't need it.
    """
    import dotenv

    from calkit.core import is_tty

    name = req["name"]
    current = os.environ.get(name)
    if current:
        print(f"Env var '{name}' {_describe_missing_path(current)}")
    else:
        print(f"Missing env var '{name}', which is a path")
    for key in ("description", "notes"):
        if req.get(key):
            print(f"  {str(req[key]).strip()}")
    searchable = bool(req.get("search_paths") or req.get("default"))
    setup_command = req.get("setup_command")
    candidates = get_env_var_path_candidates(req)
    if not candidates and setup_command and not is_tty():
        # Piped input is the answer to the question below, not this one
        print(f"  To install it, run:  {setup_command}")
    elif not candidates and setup_command:
        _offer_setup_command(setup_command, "to install it")
        candidates = get_env_var_path_candidates(req)
    while True:
        if candidates:
            print("Found:")
            for n, path in enumerate(candidates, start=1):
                print(f"  {n}. {path}")
            prompt = "Select a number, enter a path, or enter 'skip' [1]: "
        elif searchable:
            print("Not found")
            prompt = (
                "Install it and press Enter to search again, "
                "or enter its path or 'skip': "
            )
        else:
            prompt = "Enter its path, or 'skip': "
        try:
            # Windows' 'Copy as path' puts quotes around it
            answer = input(prompt).strip().strip("\"'")
        except EOFError:
            return None
        if answer.lower() == "skip":
            return None
        if not answer and candidates:
            value = candidates[0]
        elif not answer and searchable:
            candidates = get_env_var_path_candidates(req)
            continue
        elif not answer:
            return None
        elif re.fullmatch("[0-9]+", answer) and (
            1 <= int(answer) <= len(candidates)
        ):
            value = candidates[int(answer) - 1]
        else:
            value = os.path.abspath(
                os.path.expanduser(os.path.expandvars(answer))
            )
            if not os.path.exists(value):
                print(f"That path doesn't exist: {value}")
                continue
        break
    # Calkit uses the saved path from now on, but nothing else does
    if current and dotenv.dotenv_values(dotenv_path).get(name) != current:
        print(
            f"'{name}' is also set elsewhere, e.g., in the shell, so programs "
            "other than Calkit still see the old path"
        )
    dotenv.set_key(
        dotenv_path=dotenv_path, key_to_set=name, value_to_set=value
    )
    _ensure_env_gitignored(dotenv_path)
    os.environ[name] = value
    return value


def check_env_var_path_req(req: dict[str, Any], interactive: bool) -> str:
    """Check an ``env-var-path`` requirement, asking for it on a terminal,
    and return the path it's set to.

    Raises
    ------
    ValueError
        If it's still not a path that exists, saying what the search found
        so the fix can be copied.
    """
    name = req["name"]
    path = resolve_env_var_path(name)
    if path is None and interactive:
        path = prompt_for_env_var_path_req(req)
    if path is not None:
        return path
    current = os.environ.get(name)
    msg = (
        f"env-var-path '{name}' {_describe_missing_path(current)}"
        if current
        else f"env-var-path '{name}' not found"
    )
    candidates = get_env_var_path_candidates(req)
    value = candidates[0] if candidates else "<path>"
    if candidates:
        msg += f"; found {value}"
    elif req.get("setup_command"):
        msg += f"; install it with '{req['setup_command']}'"
    msg += f"; set it with 'calkit set-env-var {name} \"{value}\"'"
    if req.get("notes"):
        msg += f" ({str(req['notes']).strip()})"
    raise ValueError(msg)


def resolve_env_var_deps(
    ck_info: dict,
    interactive: bool | None = None,
) -> list[str]:
    """Set any declared env-var requirements that aren't set yet.

    A project shares its ``calkit.yaml`` but not its ``.env``, so the
    variables it declares are the first thing missing for anyone but its
    author. Asking on a terminal turns that from an error someone has to
    decode into a question they can answer.

    Returns the names still unset, so a caller that reports rather than
    enforces -- ``calkit status``, say -- can mention them without failing.
    """
    from calkit.core import _normalize_requirement, get_requirements

    if interactive is None:
        from calkit.core import is_tty

        interactive = is_tty()
    missing = []
    for raw in get_requirements(ck_info):
        req = _normalize_requirement(raw)
        if req["kind"] == "env-var-path":
            if resolve_env_var_path(req["name"]) is not None:
                continue
        elif req["kind"] != "env-var" or os.environ.get(req["name"]):
            continue
        if not interactive or prompt_for_env_var_req(req) is None:
            missing.append(req["name"])
    return missing


def _ensure_env_gitignored(dotenv_path: str) -> None:
    """Append ``dotenv_path`` to ``.gitignore`` if not already ignored.

    Falls back to a plain ``.gitignore`` append when the project isn't a
    git repo so this helper is safe to call from non-git contexts.
    """
    try:
        import calkit.git

        repo = calkit.git.get_repo()
        if repo.ignored(dotenv_path):
            return
    except Exception:
        pass
    try:
        with open(".gitignore", "a") as f:
            f.write(f"\n{dotenv_path}\n")
    except OSError:
        pass


def _probe_or_set_up(
    *,
    name: str,
    probe: Callable[[], str | None],
    cache_key: str,
    setup_command: str | Callable[[], str] | None,
    interactive: bool,
    ttl_seconds: int,
    wdir: str | None,
    report: Callable[[str], None] | None = None,
) -> bool:
    """Probe a req, then prompt-and-run setup on TTY, else print and abort.

    ``probe`` returns why the req isn't satisfied, or ``None`` if it is.
    ``setup_command`` may be a function, called only if the probe fails.
    After setup runs we re-probe so a setup that *claims* success but
    doesn't actually satisfy the req is caught here instead of failing
    later inside the pipeline. A successful probe populates the cache so
    we don't immediately re-probe on the next ``calkit run``.
    """
    from calkit.core import confirm

    failure_reason = probe()
    if failure_reason is None:
        if ttl_seconds > 0:
            cache_record(name, cache_key, ttl_seconds, wdir=wdir)
        if report is not None:
            report(f"{name}: passed")
        return True
    print(f"Setup requirement '{name}' is not satisfied.")
    if failure_reason:
        print(f"  Reason: {failure_reason}")
    if callable(setup_command):
        setup_command = setup_command()
    if not setup_command:
        print(
            f"  No 'setup_command' declared; satisfy '{name}' manually and "
            "re-run."
        )
        return False
    # A multi-line command goes on lines of its own, under the message
    lines = setup_command.strip().splitlines()
    shown = (
        f"  {lines[0]}"
        if len(lines) == 1
        else "\n" + "\n".join(f"    {line}" for line in lines)
    )
    if not interactive:
        print(f"  To satisfy, run:{shown}")
        return False
    print(f"  Setup command:{shown}")
    if not confirm("Run setup now?"):
        print(f"  Skipped. To satisfy, run:{shown}")
        return False
    # capture=False so interactive setup tools (e.g., the browser-based
    # ``gh auth login`` flow) can talk to the terminal directly. A failing
    # line stops it, as in CI, rather than going on as if it worked.
    if os.name != "nt":
        setup_command = "set -e\n" + setup_command
    result = _run_shell(setup_command, capture=False)
    if result.returncode != 0:
        print(f"  Setup command exited {result.returncode}.")
        return False
    failure_reason = probe()
    if failure_reason is not None:
        print(
            "  Setup ran but check still fails; satisfy manually and re-run."
        )
        if failure_reason:
            print(f"  Reason: {failure_reason}")
        return False
    if ttl_seconds > 0:
        cache_record(name, cache_key, ttl_seconds, wdir=wdir)
    if report is not None:
        report(f"{name}: passed after setup")
    return True
