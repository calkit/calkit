"""Keeping files the same as copies of them that are edited elsewhere, as
declared in the ``syncs`` section of ``calkit.yaml``.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import time
from collections.abc import Collection
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any

import calkit
import calkit.git
import calkit.merge
import calkit.overleaf
from calkit.models.core import GoogleDocsSync

if TYPE_CHECKING:
    from calkit.google_docs import ExportedImage, Merged

# How many times to start over when a document is edited while syncing it
MAX_ATTEMPTS = 3
# How long a problem checking in passing is shown without checking again
QUICK_ERROR_TTL_SECONDS = 30
# How long Google can take to export what was sent to a document
LATE_EXPORT_SECONDS = 5 * 60
# How many pixels wide and tall to make images to compare what they look
# like, and how different each of those can be, out of 255. The same plot
# exported at different sizes was up to 14 apart, and one with its points in
# another color, 55.
LOOK_SIZE = 8
LOOK_TOLERANCE = 25
# How long a check in passing waits for Overleaf, which sends a whole project
# when syncing with a browser session
OVERLEAF_QUICK_TIMEOUT_SECONDS = 8
# What Google can put in a document
MAX_IMAGE_PIXELS = 25_000_000
MAX_IMAGE_BYTES = 50_000_000
IMAGE_EXTENSIONS = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
}
APPS = {
    "google-docs": "Google Docs",
    "overleaf": "Overleaf",
}


class SyncError(RuntimeError):
    """A reason a file can't be synced, for whoever is syncing it."""


@dataclass
class SyncedImage:
    """An image a file shows, as of when it last matched its document."""

    # The image file's hash, as DVC does it, or None if it isn't known to be
    # what's there
    md5: str | None = None
    # What it's named in the document's export, which can be more than one if
    # it's shown more than once. If it's empty, it was sent, but hasn't been
    # seen in the export yet.
    exported: list[str] = field(default_factory=list)
    # A hash of the image file's pixels, since some programs put when they
    # ran in what they write
    pixels: str | None = None
    # How many pixels wide and tall the export's is, which is as large as the
    # document shows it, and roughly what it looks like
    size: list[int] | None = None
    look: str | None = None


@dataclass
class Synced:
    """What a document and its file last had in common."""

    # The document's export, with its images named as in the file
    text: str
    # When the document was last edited then
    modified_time: str
    # By path relative to the file
    images: dict[str, SyncedImage] = field(default_factory=dict)


@dataclass
class ReadImages:
    """A document's images as the project's files."""

    # Each one's path relative to the Markdown file, in order
    names: list[str]
    known: dict[str, SyncedImage]
    # New ones, and new versions of ones from the document
    to_write: dict[str, bytes] = field(default_factory=dict)
    # Those in place of one that was changed in the project too
    clashing: set[str] = field(default_factory=set)
    # Those to send even if their files haven't changed
    to_send: set[str] = field(default_factory=set)
    warnings: list[str] = field(default_factory=list)


def get_syncs(ck_info: dict, strict: bool = True) -> list[GoogleDocsSync]:
    """A project's syncs, without those that are invalid unless ``strict``,
    e.g., for listing what's in a project.
    """
    from pydantic import ValidationError

    from calkit.google import get_file_id

    syncs: list[GoogleDocsSync] = []
    entries = ck_info.get("syncs") or []
    if not isinstance(entries, list):
        if strict:
            raise SyncError("'syncs' in calkit.yaml must be a list")
        return syncs
    seen: set[str] = set()
    for n, entry in enumerate(entries):
        try:
            sync = GoogleDocsSync.model_validate(entry)
            # They'd overwrite each other's record
            ids = {sync.path, get_file_id(sync.url)}
            if ids & seen and strict:
                raise SyncError(
                    f"{sync.path} or its document is in calkit.yaml's syncs "
                    "more than once; keep one"
                )
            seen |= ids
            syncs.append(sync)
        except ValidationError as e:
            if not strict:
                continue
            name = entry.get("path") if isinstance(entry, dict) else None
            problem = e.errors()[0]
            where = ".".join(str(loc) for loc in problem["loc"])
            raise SyncError(
                f"The sync of {name or f'item {n + 1}'} in calkit.yaml is "
                f"invalid: {where}: {problem['msg']}"
            )
    return syncs


def has_conflict_markers(path: str) -> bool:
    return re.search(r"^(<{7}|>{7})( |$)", _read(path), flags=re.M) is not None


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _write(path: str, text: str) -> None:
    if os.path.isfile(path):
        with open(path, "rb") as existing:
            if b"\r\n" in existing.read():
                text = text.replace("\n", "\r\n")
    _write_bytes(path, text.encode("utf-8"))


def _write_bytes(path: str, content: bytes) -> None:
    """Write a file all at once, since one that was cut off would look like
    the rest of it was deleted.
    """
    import shutil

    _check_inside(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    temp_path = f"{path}.calkit-tmp"
    try:
        with open(temp_path, "wb") as f:
            f.write(content)
        # Not DVC's, which may have made it read-only
        if os.path.isfile(path) and os.access(path, os.W_OK):
            shutil.copymode(path, temp_path)
        os.replace(temp_path, path)
    finally:
        if os.path.lexists(temp_path):
            os.remove(temp_path)


def _check_inside(path: str) -> None:
    """Refuse to write outside of the project, e.g., where a link in it that
    someone else committed goes. The file itself is replaced if it's one.
    """
    root = os.path.realpath(".")
    if os.path.isabs(path):
        raise SyncError(f"{path} is outside the project")
    folder = os.path.realpath(os.path.dirname(path) or ".")
    parts = os.path.relpath(folder, root).split(os.sep)
    if os.path.splitdrive(folder)[0] != os.path.splitdrive(root)[0] or parts[
        0
    ] in ("..", ".git"):
        raise SyncError(f"{path} is outside the project")


def get_google_doc(
    file_id: str,
    comments: bool = True,
    path: str | None = None,
    **kwargs: Any,
) -> tuple[str, dict[str, ExportedImage], str]:
    """A Google Docs document as Markdown, its images by what they're named
    there, and when it was last edited.

    Other arguments are for the requests.
    """
    import requests

    from calkit.google import (
        add_detached_comments,
        add_docx_comments,
        get_file_response,
    )
    from calkit.google_docs import take_images

    def export(fmt: str) -> bytes:
        content: bytes = get_file_response(
            "get",
            file_id,
            "/export",
            params={"format": fmt},
            as_json=False,
            **kwargs,
        ).content
        return content

    # Read first, so an edit made while exporting is seen as one next time
    info = get_file_response("get", file_id, **({"link": True} | kwargs))
    markdown = export("md").decode("utf-8").replace("\r\n", "\n")
    if comments:
        markdown = add_docx_comments(markdown, export("docx"))
        try:
            all_comments = get_file_response(
                "get",
                file_id,
                "/comments",
                service="docs",
                **{**kwargs, "connect": False},
            )
        except requests.RequestException:
            # E.g., this hub can't yet
            all_comments = None
        known = _read(path) if path and os.path.isfile(path) else ""
        markdown = add_detached_comments(markdown, all_comments, known)
    return *take_images(markdown), str(info["modified_time"])


def _is_url(name: str) -> bool:
    return re.match(r"[A-Za-z][\w+.-]+:", name) is not None


def get_image_path(path: str, name: str) -> str:
    """Where an image a file shows is in the project."""
    return posixpath.normpath(posixpath.join(posixpath.dirname(path), name))


def get_shown_images(path: str) -> list[str]:
    """The image files in the project that a Markdown file shows, which may
    not exist.
    """
    from calkit.google_docs import get_images

    paths = [
        get_image_path(path, name)
        for name in get_images(_read(path))
        if not _is_url(name)
    ]
    return [
        p
        for p in dict.fromkeys(paths)
        if p.split("/")[0] != ".." and not posixpath.isabs(p)
    ]


def _get_hash(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return _hash_bytes(f.read())
    except OSError:
        return None


def _hash_bytes(content: bytes) -> str:
    import hashlib

    return hashlib.md5(content, usedforsecurity=False).hexdigest()


def _get_pixels(content: bytes) -> str | None:
    """A hash of an image's pixels, or None if it has more than one frame or
    can't be read.
    """
    import io

    from PIL import Image

    try:
        with Image.open(io.BytesIO(content)) as image:
            if getattr(image, "n_frames", 1) > 1:
                return None
            pixels = image.convert("RGBA").tobytes()
            return _hash_bytes(repr(image.size).encode() + pixels)
    except Exception:
        return None


def _is_edited(path: str, known: SyncedImage) -> bool:
    """Whether an image file changed since it was synced. One that isn't
    here, e.g., since it's in DVC, isn't known to have.
    """
    try:
        content = _read_bytes(path)
    except OSError:
        return False
    if _hash_bytes(content) == known.md5:
        return False
    return known.pixels is None or _get_pixels(content) != known.pixels


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _set_look(known: SyncedImage, content: bytes) -> None:
    """Note what an image in the document's export looks like."""
    import io

    from PIL import Image

    known.size = known.look = None
    try:
        with Image.open(io.BytesIO(content)) as image:
            rgba = image.convert("RGBA")
        shown = Image.new("RGBA", rgba.size, "white")
        shown.alpha_composite(rgba)
        small = shown.convert("RGB").resize(
            (LOOK_SIZE, LOOK_SIZE), Image.Resampling.BOX
        )
    except Exception:
        return
    known.size = list(rgba.size)
    known.look = small.tobytes().hex()


def _is_resized(known: SyncedImage, now: SyncedImage) -> bool:
    """Whether a different image in the export is the same one shown larger
    or smaller, rather than one put in its place.

    One that's as large as before was replaced, however alike they look.
    """
    if not (known.size and known.look and now.size and now.look):
        return False
    if now.size == known.size:
        return False
    # What the height would be if it were only resized, which is rounded
    height = now.size[0] * known.size[1] / known.size[0]
    if abs(height - now.size[1]) > 1 + 0.01 * height:
        return False
    before, after = bytes.fromhex(known.look), bytes.fromhex(now.look)
    return len(before) == len(after) and all(
        abs(a - b) <= LOOK_TOLERANCE for a, b in zip(before, after)
    )


def _with_moved_images(path: str, synced: Synced) -> Synced:
    """What a file last had in common with its document, with its images
    named as in the file now.

    One whose file was only moved, or that's shown from a copy since it was
    frozen, is still the same image, so it isn't sent again.
    """
    from calkit.google_docs import get_images, rename_images

    shown = set(get_images(_read(path)))
    gone = {n: i for n, i in synced.images.items() if n not in shown}
    moved: dict[str, str] = {}
    for name in sorted(shown - set(synced.images)):
        image_path = get_image_path(path, name)
        if _is_url(name) or not os.path.isfile(image_path):
            continue
        old = next(
            (n for n, i in gone.items() if not _is_edited(image_path, i)), None
        )
        if old is not None:
            moved[old] = name
            del gone[old]
    if not moved:
        return synced
    return Synced(
        rename_images(synced.text, moved),
        synced.modified_time,
        {moved.get(n, n): i for n, i in synced.images.items()},
    )


def _with_document_stages(ck_info: dict) -> dict:
    """Project info with the stages documents make to export what they show,
    e.g., from Google Drawings.
    """
    from calkit.google import get_document_stages

    pipeline = ck_info.get("pipeline") or {}
    stages = get_document_stages(ck_info) | (pipeline.get("stages") or {})
    return ck_info | {"pipeline": {**pipeline, "stages": stages}}


def get_image_source(path: str, ck_info: dict) -> str | None:
    """What an image comes from if it isn't edited in the project, since
    an edit to it would be lost.
    """
    from calkit.pipeline import get_stage_for_output

    stage = get_stage_for_output(path, _with_document_stages(ck_info))
    if stage is not None:
        return f"stage '{stage}'"
    for artifacts in ck_info.values():
        for artifact in artifacts if isinstance(artifacts, list) else []:
            if not isinstance(artifact, dict):
                continue
            where = artifact.get("path")
            if (
                artifact.get("imported_from")
                and isinstance(where, str)
                and f"{path}/".startswith(f"{posixpath.normpath(where)}/")
            ):
                return "an import"
    return None


def read_images(
    path: str,
    ck_info: dict,
    local: str,
    remote: str,
    exported: dict[str, ExportedImage],
    synced: Synced,
) -> ReadImages:
    """Tell which of the project's files each of a document's images is, and
    which are new or were changed there.

    Ones that aren't in the project yet go in a folder beside the file, e.g.,
    ``img/methods.md/1.png``.
    """
    from copy import deepcopy

    import calkit.markdown
    from calkit.google_docs import get_images, match_images

    out = ReadImages([], deepcopy(synced.images))
    digests = get_images(remote)
    frozen = calkit.markdown.get_frozen_figures(local, path)
    base, shown = get_images(synced.text), set(get_images(local))
    folder = f"img/{posixpath.basename(path)}"
    in_use = {posixpath.splitext(n)[0] for n in [*shown, *base]}
    try:
        files = os.listdir(get_image_path(path, folder))
    except OSError:
        files = []
    in_use |= {
        f"{folder}/{posixpath.splitext(f.removesuffix('.dvc'))[0]}"
        for f in files
    }
    added: dict[str, str] = {}

    def add(digest: str) -> str:
        """Give one that isn't in the project a path."""
        if digest not in added:
            image = exported[digest]
            n = 1
            while f"{folder}/{n}" in in_use:
                n += 1
            in_use.add(f"{folder}/{n}")
            ext = IMAGE_EXTENSIONS.get(image.mime_type, ".png")
            name = added[digest] = f"{folder}/{n}{ext}"
            out.to_write[name] = image.data
            out.known[name] = SyncedImage(exported=[digest])
            _set_look(out.known[name], image.data)
        return added[digest]

    matches = match_images(
        remote, synced.text, {n: i.exported for n, i in synced.images.items()}
    )
    for digest, (name, is_same) in zip(digests, matches):
        if name is None:
            out.names.append(add(digest))
            continue
        known = out.known.setdefault(name, SyncedImage())
        if is_same:
            if known.look is None:
                _set_look(known, exported[digest].data)
            out.names.append(name)
            continue
        # What was sent, now that it's been exported
        if not known.exported:
            known.exported = [digest]
            _set_look(known, exported[digest].data)
            out.names.append(name)
            continue
        # Google exports an image as large as it's shown, so resizing one
        # there exports another
        now = SyncedImage()
        _set_look(now, exported[digest].data)
        if _is_resized(known, now):
            known.exported = [d for d in known.exported if d in digests]
            known.exported.append(digest)
            known.size, known.look = now.size, now.look
            out.names.append(name)
            continue
        image_path = get_image_path(path, name)
        source = get_image_source(image_path, ck_info)
        if source is None and image_path in frozen:
            source = f"{frozen[image_path].path} at {frozen[image_path].rev}"
        if source is not None:
            known.exported.append(digest)
            # So it's sent whenever something next is
            known.md5 = known.pixels = None
            out.names.append(name)
            if name in shown:
                out.to_send.add(name)
                out.warnings.append(
                    f"{image_path}, which comes from {source}, was changed "
                    "in the document, and is being put back; change what "
                    "makes it instead"
                )
            continue
        is_edited = name in shown and _is_edited(image_path, known)
        image = exported[digest]
        if (
            name in shown
            and not is_edited
            and base.count(name) == 1
            and _get_mime_type(name) == image.mime_type
        ):
            out.to_write[name] = image.data
            known.exported = [digest]
            known.size, known.look = now.size, now.look
            out.names.append(name)
            continue
        new = add(digest)
        if is_edited:
            out.clashing.add(new)
        out.names.append(new)
    return out


def _get_mime_type(name: str) -> str | None:
    from calkit.google import FIGURE_MIME_TYPES

    return FIGURE_MIME_TYPES.get(posixpath.splitext(name)[1].lower())


def get_changed_images(path: str, synced: dict[str, SyncedImage]) -> set[str]:
    """The images a file shows that changed since they were synced."""
    from calkit.google_docs import get_images

    return {
        name
        for name in set(get_images(_read(path))) & set(synced)
        if _is_edited(get_image_path(path, name), synced[name])
    }


def _write_images(path: str, images: dict[str, bytes]) -> None:
    # Not in place, since DVC may have them linked to its cache
    for name, content in images.items():
        _write_bytes(get_image_path(path, name), content)


def check_image_versions(path: str, synced: dict[str, SyncedImage]) -> None:
    """Refuse to sync a file that shows an image in DVC that isn't the
    version the project has now, unless it was edited here, since an older
    one would otherwise be taken for an edit.
    """
    from calkit.google_docs import get_images

    def is_cached(digest: str) -> bool:
        try:
            cache = calkit.dvc.get_dvc_repo().cache.local
            return os.path.isfile(cache.oid_to_path(digest))
        except Exception:
            return False

    for name in dict.fromkeys(get_images(_read(path))):
        image_path = get_image_path(path, name)
        if _is_url(name) or not os.path.isfile(f"{image_path}.dvc"):
            continue
        found = _get_hash(image_path)
        content = _read(f"{image_path}.dvc")
        m = re.search(r"\bmd5: *([0-9a-f]{32})\b", content)
        if found is None or m is None or found == m[1]:
            continue
        known = synced[name].md5 if name in synced else None
        # One DVC knows is another version, and one changed in the project
        # since the last sync was changed by someone else
        if is_cached(found) or known not in (None, m[1]):
            raise SyncError(
                f"{image_path} isn't the version the project has now; run "
                "'calkit pull' to get that one, or 'calkit add' to keep this "
                "one"
            )


def read_image_file(path: str, name: str) -> tuple[bytes, tuple[float, float]]:
    """An image to send, and how wide and tall it's made to be, in points."""
    from PIL import Image

    from calkit.google import get_figure_mime_type

    if _is_url(name):
        raise ValueError("only images in the project can be sent")
    image_path = get_image_path(path, name)
    if image_path.split("/")[0] == ".." or posixpath.isabs(image_path):
        raise ValueError(f"{name} isn't in the project")
    get_figure_mime_type(image_path, "document")
    if not os.path.isfile(image_path):
        raise ValueError(
            f"{image_path} doesn't exist; run 'calkit pull' or 'calkit run' "
            "to get it"
        )
    with open(image_path, "rb") as f:
        content = f.read()
    try:
        with Image.open(image_path) as image:
            width, height = image.size
            dpi = image.info.get("dpi", (0, 0))[0]
    except Exception:
        raise ValueError(f"{image_path} can't be read as an image")
    if width * height > MAX_IMAGE_PIXELS or len(content) > MAX_IMAGE_BYTES:
        raise ValueError(
            f"{image_path} is too large for Google Docs, which takes up to "
            "25 megapixels and 50 MB"
        )
    # Some don't say, or say how wide each pixel is only relative to how tall
    points = 72 / (float(dpi) if dpi and dpi >= 36 else 96)
    return content, (width * points, height * points)


def get_stale_stages(
    path: str, ck_info: dict, stale: Collection[str] | None = None
) -> list[str]:
    """Out-of-date stages that the values and images a Markdown file shows
    come from.

    ``stale`` is every one in the pipeline, if that's already known.
    """
    import calkit.markdown
    import calkit.pipeline
    from calkit.pipeline import get_stage_for_output

    shown = [
        source
        for source, _ in calkit.markdown.get_shown_values(path, path, ck_info)
    ]
    shown += get_shown_images(path)
    with_stages = _with_document_stages(ck_info)
    makers = {get_stage_for_output(source, with_stages) for source in shown}
    makers.discard(None)
    if not makers:
        return []
    if stale is None:
        # Environments are left alone, since checking them can build them
        status = calkit.pipeline.get_status(
            check_environments=False, clean_notebooks=True, compile_to_dvc=True
        )
        if status.errors:
            raise SyncError(
                "Pipeline checks failed: " + "; ".join(status.errors)
            )
        stale = status.stale_stage_names
    # Once it's compiled
    feeding: set[str] = set()
    for name in makers:
        assert name is not None
        feeding |= {name} | calkit.pipeline.get_upstream_stages(name)
    return [name for name in stale if name in feeding]


def get_record_path(file_id: str) -> str:
    """Where what a document and its file last had in common is recorded,
    committed with the project, so everyone syncs from the same place.
    """
    from calkit.google import get_sync_path

    return get_sync_path(file_id)


def _get_copy_path(file_id: str) -> str:
    return os.path.join(".calkit", "local", "google", f"{file_id}.json")


def _get_pending_path(file_id: str) -> str:
    """Where edits are kept from before they're sent until they're recorded,
    in case it's cut short in between.
    """
    return os.path.join(".calkit", "local", "google", f"{file_id}-sent.json")


def _load_images(images: dict) -> dict[str, SyncedImage]:
    return {
        name: SyncedImage(
            image.get("md5"),
            list(image.get("exported") or []),
            image.get("pixels"),
            image.get("size"),
            image.get("look"),
        )
        for name, image in images.items()
    }


def _load_synced(copy: dict) -> Synced:
    return Synced(
        copy["text"], copy["modified_time"], _load_images(copy["images"])
    )


def _describe_conflict(
    path: str, local: str, conflicted: str, written: dict[str, bytes]
) -> dict[str, Any]:
    """What tells if a file that had conflicts is that file with them
    resolved, or one from before or without them, e.g., from Git, which
    doesn't have what else the document changed.
    """
    from calkit.google_docs import count_units, get_images

    outside = re.sub(
        r"^<{7} .*?^>{7} [^\n]*$", "", conflicted, flags=re.M | re.S
    )
    before, after = count_units(local), count_units(outside)
    in_conflict = count_units(
        re.sub(r"^(<{7}|={7}|>{7})( .*)?$", "\n", conflicted, flags=re.M)
    )
    try:
        head = calkit.git.get_git().rev_parse("HEAD")
    except Exception:
        head = None
    old_images = set(get_images(local))
    return {
        "head": head,
        "added": list(after - before),
        "removed": list(before - in_conflict),
        "images": {
            get_image_path(path, n): _hash_bytes(c)
            for n, c in written.items()
            if n in old_images
        },
    }


def _is_resolved(path: str, conflict: dict[str, Any]) -> bool:
    from calkit.google_docs import count_units

    if conflict["head"]:
        try:
            calkit.git.get_git().merge_base(
                "--is-ancestor", conflict["head"], "HEAD"
            )
        except Exception:
            # Somewhere else in Git's history
            return False
    now = count_units(_read(path))
    if conflict["added"] or conflict["removed"]:
        return any(u in now for u in conflict["added"]) or any(
            u not in now for u in conflict["removed"]
        )
    images = conflict["images"]
    return not images or any(_get_hash(p) == h for p, h in images.items())


def get_synced(path: str, file_id: str) -> Synced | None:
    """What a document and its file had in common when they last matched, or
    None if that can't be told.

    There's a copy where it was synced, ignored by Git. Elsewhere, it comes
    from the version of the file that Git has.
    """

    from calkit.google_docs import get_digest, to_exported

    record_path = get_record_path(file_id)
    try:
        content = _read(record_path)
    except OSError:
        return None
    if has_conflict_markers(record_path):
        raise SyncError(
            f"{record_path} has Git merge conflicts; keep either version"
        )
    try:
        copy = json.loads(_read(_get_copy_path(file_id)))
        # Someone may have synced it elsewhere since
        if copy["record"] == content:
            conflict = copy.get("conflict")
            if conflict and not _is_resolved(path, conflict):
                return _load_synced(conflict["before"])
            return _load_synced(copy)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    record = json.loads(content)
    text = None
    try:
        git = calkit.git.get_git()
        # Without the last newline, it's as if someone had removed it
        options: dict[str, Any] = {"strip_newline_in_stdout": False}
        try:
            text = git.cat_file("blob", record["blob"], **options)
        except Exception:
            # Changed on its way into Git, e.g., by a formatter, so whatever
            # was committed along with the record
            commit = git.log("-1", "--format=%H", "--", record_path)
            text = git.show(f"{commit}:./{path}", **options)
    except Exception:
        return None
    text = to_exported(text.replace("\r\n", "\n"), record["unsent_comments"])
    # Not one with edits made since, which would look like the document had
    # undone them
    if get_digest(text) != record.get("digest"):
        return None
    return Synced(
        text, record["modified_time"], _load_images(record["images"])
    )


def save_synced(
    path: str,
    file_id: str,
    text: str,
    remote: str,
    modified_time: str,
    images: dict[str, SyncedImage],
    conflict: dict[str, Any] | None = None,
    late: dict[str, Any] | None = None,
) -> None:
    """Record what a document's export was when it last matched its file,
    and the version of the file, ``text``, that it did.

    With conflicts to resolve in the file, there's no version of it that
    matches, so that's only kept here. ``late`` is what the export still was
    if it hadn't caught up.
    """
    from calkit.core import ensure_local_dir
    from calkit.google_docs import (
        get_digest,
        get_images,
        get_unsent_comments,
        to_exported,
    )

    record_path = get_record_path(file_id)
    kept = {
        name: asdict(images[name])
        for name in sorted(set(get_images(remote)) & set(images))
    }
    if conflict is None:
        unsent = get_unsent_comments(text, remote)
        digest = get_digest(to_exported(text, unsent))
        try:
            old = json.loads(_read(record_path))
        except (OSError, ValueError):
            old = {}
        # Not only for how the file is written, or for when the document was
        # edited, which Google can say late, or for an edit since undone
        if (
            old.get("digest"),
            old.get("unsent_comments"),
            old.get("images"),
        ) != (
            digest,
            unsent,
            kept,
        ):
            record = {
                "modified_time": modified_time,
                "blob": _write_blob(path, text),
                "digest": digest,
                "unsent_comments": unsent,
                "images": kept,
            }
            _write(record_path, json.dumps(record, indent=2) + "\n")
    ensure_local_dir()
    try:
        content = _read(record_path)
    except OSError:
        content = None
    copy = {
        "record": content,
        "text": remote,
        "modified_time": modified_time,
        "images": kept,
        "conflict": conflict,
        "late": late,
    }
    _write(_get_copy_path(file_id), json.dumps(copy))


def _write_blob(path: str, text: str) -> str:
    """Put a version of a file in Git, though it may have been edited since,
    returning what it's called.
    """
    import tempfile

    with tempfile.TemporaryFile() as f:
        f.write(text.encode("utf-8"))
        f.seek(0)
        return str(
            calkit.git.get_git().hash_object(
                "-w", "--stdin", "--path", path, istream=f
            )
        )


def _update_copy(file_id: str, modified_time: str) -> None:
    """Keep when a document that hasn't changed was last edited."""
    copy_path = _get_copy_path(file_id)
    try:
        copy = json.loads(_read(copy_path))
    except (OSError, ValueError):
        return
    if not copy.get("conflict"):
        copy["modified_time"] = modified_time
        _write(copy_path, json.dumps(copy))


def get_sync_paths(sync: GoogleDocsSync) -> list[str]:
    """What syncing a file can change in the project."""
    from calkit.google import get_file_id

    return [sync.path, get_record_path(get_file_id(sync.url))]


def sync_google_doc(
    sync: GoogleDocsSync,
    ck_info: dict,
    allow_stale: bool = False,
    stale_stages: Collection[str] | None = None,
) -> dict[str, Any]:
    """Merge a file with its Google Docs document, and put the file's edits
    in the document.

    Returns whether each was changed, as ``pulled`` and ``pushed``, how many
    conflicts there are to resolve in the file, in which case nothing was
    sent, how many comments are only in the file, the paths of any ``images``
    to commit, and any ``warnings``.
    ``stale_stages`` are all of the pipeline's, if they're already known.
    Nothing is changed on either side if it raises, unless it can't be told
    whether the document was, which the next sync works out.
    """
    import base64

    import requests

    from calkit.core import ensure_local_dir
    from calkit.google import (
        EDIT_WAIT_SECONDS,
        get_file_id,
        get_file_response,
    )
    from calkit.google_docs import (
        MAX_IMAGE_WIDTH,
        ImageEditor,
        UnsupportedEdit,
        find_undue_edits,
        get_image_widths,
        get_images,
        get_requests,
        is_same_text,
        merge,
        name_images,
        without_threads,
    )
    from calkit.pipeline import get_stage_for_output

    path = sync.path
    # A link to something else isn't the project's to send
    _check_inside(path)
    if os.path.islink(path):
        raise SyncError(f"{path} is a link, so it can't be synced")
    stage = get_stage_for_output(path, ck_info)
    if stage is not None:
        raise SyncError(
            f"{path} is an output of stage '{stage}', which would overwrite "
            "edits to it; remove it from the stage's outputs"
        )
    if not os.path.isfile(path):
        raise SyncError(f"{path} doesn't exist")
    file_id = get_file_id(sync.url)
    if has_conflict_markers(path):
        raise SyncError(
            f"{path} still has '<<<<<<<' and '>>>>>>>' marks; keep what "
            "should stay, delete the marks, and sync again"
        )
    finished = _finish_sync(sync, file_id)
    if finished is not None:
        # Whatever was last found out is out of date, even if this fails
        with _open_checks() as checked:
            checked.pop(file_id, None)
    if finished is not None and finished["n_conflicts"]:
        return finished
    synced = get_synced(path, file_id)
    if synced is not None:
        synced = _with_moved_images(path, synced)
    check_image_versions(path, synced.images if synced is not None else {})
    for attempt in range(MAX_ATTEMPTS):
        local = _read(path)
        # As it's exported, with images named by their data
        raw, exported, modified_time = get_google_doc(
            file_id, sync.comments, path
        )
        remote = raw
        if _is_late(file_id, raw):
            raise SyncError(
                "Google Docs hasn't caught up with the last sync yet; try "
                "again in a few minutes"
            )
        if synced is None:
            synced = match_file(local, remote, modified_time)
            if synced is None:
                raise SyncError(
                    f"{path} and its document differ, and the version they "
                    "last had in common can't be found, e.g., since only "
                    "some of Git's history is here or its commits were "
                    "squashed; sync from a copy of the project that has it, "
                    "or make them match, then sync again"
                )
        images = read_images(path, ck_info, local, remote, exported, synced)
        remote = name_images(remote, images.names)
        merged = merge(
            synced.text,
            local,
            remote,
            comments=sync.comments,
            clashing_images=images.clashing,
        )
        merged_images = set(get_images(merged.text))
        written = {
            n: c for n, c in images.to_write.items() if n in merged_images
        }
        changed = (
            (get_changed_images(path, synced.images) | images.to_send)
            - set(written)
        ) & merged_images
        for name in written:
            _check_inside(get_image_path(path, name))
        # Saved while the document was being read
        if _read(path) != local:
            if attempt + 1 < MAX_ATTEMPTS:
                continue
            raise SyncError(f"{path} is being edited; try again in a minute")
        result: dict[str, Any] = {
            "pulled": merged.text != local or bool(written),
            "pushed": False,
            "n_conflicts": merged.n_conflicts,
            "n_unsent_comments": merged.n_unsent_comments,
            "images": [get_image_path(path, n) for n in written],
            "warnings": images.warnings + merged.warnings,
        }
        if merged.garbled is not None:
            raise SyncError(_get_garbled_error(path, merged.garbled))
        if merged.n_conflicts:
            conflict = _describe_conflict(path, local, merged.text, written)
            _write_images(path, written)
            _write(path, merged.text)
            # What's in the file once they're resolved is then an edit of
            # what's in the document now
            save_synced(
                path,
                file_id,
                merged.text,
                remote,
                modified_time,
                _with_hashes(images.known, written),
                conflict={**conflict, "before": asdict(synced)},
            )
            return result
        sent: dict[str, bytes] = {}
        if is_same_text(remote, merged.text) and not changed:
            break
        # Whatever's wrong, never undo or garble what someone wrote there
        undue = find_undue_edits(synced.text, local, remote, merged.text)
        if undue:
            raise SyncError(_get_garbled_error(path, undue[0]))
        if not allow_stale:
            stale = get_stale_stages(path, ck_info, stale_stages)
            if stale:
                raise SyncError(
                    f"{path} shows results from out-of-date stages: "
                    f"{', '.join(stale)}. Run 'calkit run' first, or use "
                    "--allow-stale to sync anyway"
                )
        # Asked for without offering to connect, since it was just exported
        try:
            document = get_file_response(
                "get", file_id, service="docs", connect=False
            )
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 404:
                raise SyncError(
                    "This hub can't edit Google Docs documents yet, so "
                    f"nothing was synced; update the hub to sync {path}"
                )
            raise
        if document["n_tabs"] > 1:
            raise SyncError(
                "Edits can't be sent to a document with several tabs yet"
            )

        widths = get_image_widths(merged.text)

        def get_size(name: str) -> tuple[float, float]:
            if "image_sizes" not in document:
                raise ValueError(
                    "this hub can't put images in Google Docs yet; update it"
                )
            if name in written:
                raise ValueError("it was only just added in Google Docs")
            sent[name], (width, height) = read_image_file(path, name)
            scale = widths.get(name, width) / width
            return width * scale, height * scale

        try:
            edits = get_requests(
                document,
                remote,
                merged.text,
                ImageEditor(
                    get_size,
                    changed,
                    document.get("image_sizes") or {},
                    document.get("text_width") or MAX_IMAGE_WIDTH,
                ),
            )
        except UnsupportedEdit as e:
            raise SyncError(
                "Some edits can't be made in Google Docs, so nothing was "
                "synced:\n"
                + "\n".join(f"  {path}, {p}" for p in e.problems)
                + "\nMake them there, and undo them here"
            )
        if not document["revision_id"]:
            raise SyncError(
                "The Google account Calkit uses can only view the document"
            )
        if not edits:
            break
        pending = {
            "record": _read_record(file_id),
            "local": local,
            "before": raw,
            "merged": merged.text,
            "resent": sorted(changed),
            "sent": {n: _hash_bytes(c) for n, c in sent.items()},
            "images": {n: asdict(i) for n, i in images.known.items()},
            "written": {
                n: base64.b64encode(c).decode() for n, c in written.items()
            },
        }
        ensure_local_dir()
        _write(_get_pending_path(file_id), json.dumps(pending))
        try:
            info = get_file_response(
                "post",
                file_id,
                "/edits",
                service="docs",
                connect=False,
                # They'd be made twice if only the response was lost
                max_retries=0,
                json={
                    "requests": edits,
                    "revision_id": document["revision_id"],
                    "images": {
                        name: base64.b64encode(content).decode()
                        for name, content in sent.items()
                    },
                },
            )
        except requests.RequestException as e:
            code = e.response.status_code if e.response is not None else 500
            if code >= 500:
                raise SyncError(
                    "The edits may not have reached Google Docs, so nothing "
                    f"was changed here; sync again to finish ({e})"
                )
            os.remove(_get_pending_path(file_id))
            if code == 409:
                # A new image may have just been sent from another copy of
                # the project, which only Git can say
                is_new = bool(set(sent) - set(synced.images))
                if attempt + 1 < MAX_ATTEMPTS and not is_new:
                    continue
                raise SyncError(
                    "The document was just edited; try again in a minute"
                )
            raise
        result["pushed"] = True
        # Google can take a few seconds to export its latest version. It can
        # take longer to say it was edited, which isn't waited for, since
        # that's only a hint that it may have been.
        before = modified_time
        deadline = time.monotonic() + EDIT_WAIT_SECONDS
        names = get_images(merged.text)
        last = None
        while True:
            try:
                now, latest, modified_time = get_google_doc(
                    file_id, sync.comments, path
                )
            except Exception:
                # What was sent is known without it
                matches = is_latest = False
                modified_time = before
                break
            last = now
            digests = get_images(now)
            matches = len(digests) == len(names) and is_same_text(
                now := name_images(now, names), merged.text
            )
            # Those that weren't sent are still what they were, and new
            # versions of those that were are something else
            is_latest = matches and all(
                (digest in images.known[name].exported) != (name in sent)
                for name, digest in zip(names, digests)
                if name in changed or name not in sent
            )
            if is_latest or time.monotonic() > deadline:
                break
            time.sleep(min(1, EDIT_WAIT_SECONDS))
        for name in sent:
            images.known[name] = SyncedImage()
        if is_latest:
            for name in names:
                images.known[name].exported = []
            for name, digest in zip(names, digests):
                known = images.known[name]
                if digest not in known.exported:
                    known.exported.append(digest)
                if name in sent:
                    _set_look(known, latest[digest].data)
        if not matches or modified_time == before:
            modified_time = str(info["modified_time"])
        is_late = not is_latest and last == raw
        if not matches and not is_late:
            result["warnings"].append(
                f"The document doesn't match {path} after sending its edits, "
                "e.g., since someone is editing it; sync again to bring in "
                "what's different"
            )
            # What was sent is what they have in common. If what the document
            # has now were, an edit someone just made there would look like
            # one that was undone here.
        # Google Docs stops showing a comment once what it's about is gone,
        # so what the file has could be all that's left of it
        if last is not None and last != raw:
            result["warnings"] += _get_removed_warnings(
                path, merged.text, raw, last
            )
        text = merged.text
        if matches and sync.comments:
            # Those now detached have moved to the top
            updated = merge(without_threads(text), text, now)
            text = updated.text
            result["pulled"] |= text != merged.text
            result["n_unsent_comments"] = updated.n_unsent_comments
        done = _write_synced(
            sync,
            file_id,
            local,
            text,
            # If its comments aren't known to be there, they'd look like
            # they were since removed there
            now if matches else without_threads(merged.text),
            modified_time,
            _with_hashes(images.known, written | sent),
            written,
            late=raw if is_late else None,
        )
        result["n_conflicts"] = done.n_conflicts
        result["warnings"] += done.warnings
        break
    # DVC needs a version that was sent too, as Git has those it keeps
    result["images"] += [
        p
        for n in sent
        if os.path.isfile((p := get_image_path(path, n)) + ".dvc")
    ]
    if not result["pushed"]:
        _write_images(path, written)
        if merged.text != local:
            _write(path, merged.text)
        save_synced(
            path,
            file_id,
            merged.text,
            remote,
            modified_time,
            _with_hashes(images.known, written),
        )
    if finished is not None:
        result["pulled"] |= finished["pulled"]
        result["pushed"] = True
        result["images"] = list(
            dict.fromkeys([*finished["images"], *result["images"]])
        )
        result["warnings"] = finished["warnings"] + result["warnings"]
    # Whatever was last found out is out of date
    with _open_checks() as checked:
        checked.pop(file_id, None)
    return result


def _get_garbled_error(path: str, text: str) -> str:
    text = text if len(text) <= 60 else text[:57] + "..."
    return (
        f"Putting together the edits to {path} and its document would garble "
        f"what neither changed or only the document did ({text}), which is a "
        "bug in Calkit, so nothing was synced; to get past it, make that "
        "part the same in both"
    )


def _get_removed_warnings(
    path: str, text: str, before: str, after: str
) -> list[str]:
    """Say which comments a document stopped showing once it was edited."""
    from calkit.google_docs import describe_thread, get_removed_threads, parse

    was_detached = {tc.id for _, tc in parse(before).threads if tc.detached}
    return [
        "This sync replaced the text a comment was on, so it's now at the top "
        f"of {path}, until it's resolved in Google Docs "
        f"({describe_thread(tc)})"
        for _, tc in parse(after).threads
        if tc.detached and tc.id not in was_detached
    ] + [
        "Google Docs no longer shows a comment, since this sync replaced what "
        f"it was on; it's still in {path}, to delete once it's dealt with "
        f"({describe_thread(tc)})"
        for tc in get_removed_threads(text, before, after)
    ]


def _read_record(file_id: str) -> str | None:
    try:
        return _read(get_record_path(file_id))
    except OSError:
        return None


def _is_late(file_id: str, exported: str) -> bool:
    """Whether a document's export is still from before the last sync's
    edits, which would look like someone had undone them.
    """
    try:
        copy = json.loads(_read(_get_copy_path(file_id)))
    except (OSError, ValueError):
        return False
    late = copy.get("late")
    return bool(
        late
        and copy["record"] == _read_record(file_id)
        and time.time() < late["until"]
        and late["text"] == exported
    )


def _write_synced(
    sync: GoogleDocsSync,
    file_id: str,
    local: str,
    sent: str,
    remote: str,
    modified_time: str,
    images: dict[str, SyncedImage],
    written: dict[str, bytes],
    late: str | None = None,
) -> Merged:
    """Give a file what its document has after edits were sent to it, and
    record that, keeping any edits made to the file since it was read as
    ``local``, which weren't sent.
    """
    from calkit.google_docs import LOCAL_LABEL, REMOTE_LABEL, Merged, merge

    path = sync.path
    now = _read(path)
    merged = (
        Merged(sent)
        if now in (local, sent)
        else merge(local, now, sent, comments=sync.comments)
    )
    if merged.garbled is not None:
        # What was sent can't be taken back, so leave it to be sorted out
        merged = Merged(
            f"<<<<<<< {LOCAL_LABEL}\n{now}\n=======\n{sent}\n"
            f">>>>>>> {REMOTE_LABEL}\n",
            n_conflicts=1,
        )
    conflict = None
    if merged.n_conflicts:
        conflict = {
            **_describe_conflict(path, now, merged.text, written),
            "before": asdict(Synced(local, modified_time, images)),
        }
    _write_images(path, written)
    if merged.text != now:
        _write(path, merged.text)
    save_synced(
        path,
        file_id,
        sent,
        remote,
        modified_time,
        images,
        conflict=conflict,
        late={"text": late, "until": time.time() + LATE_EXPORT_SECONDS}
        if late is not None
        else None,
    )
    os.remove(_get_pending_path(file_id))
    return merged


def _finish_sync(sync: GoogleDocsSync, file_id: str) -> dict[str, Any] | None:
    """Finish a sync that was cut short after its edits were sent, returning
    what ``sync_google_doc`` does, or None if there isn't one.

    Otherwise, what it sent would look like someone had added it there.
    """
    import base64

    from calkit.google_docs import (
        is_same_text,
        was_applied,
        without_threads,
    )

    pending_path = _get_pending_path(file_id)
    try:
        pending = json.loads(_read(pending_path))
    except (OSError, ValueError):
        return None
    done = None
    # If it's been synced elsewhere since, that has what was sent
    if pending["record"] == _read_record(file_id):
        now, _, modified_time = get_google_doc(
            file_id, sync.comments, sync.path
        )
        if was_applied(
            pending["before"], pending["merged"], now, pending["resent"]
        ):
            if not is_same_text(now, pending["merged"]):
                # It's been edited since, which is still to be brought in
                before = json.loads(pending["record"] or "{}")
                modified_time = before.get("modified_time", "")
            images = _load_images(pending["images"])
            written = {
                n: base64.b64decode(c) for n, c in pending["written"].items()
            }
            for name, content in written.items():
                images[name].md5 = _hash_bytes(content)
            for name, digest in pending["sent"].items():
                images[name] = SyncedImage(digest)
            done = _write_synced(
                sync,
                file_id,
                pending["local"],
                pending["merged"],
                without_threads(pending["merged"]),
                modified_time,
                images,
                written,
            )
            done.warnings += _get_removed_warnings(
                sync.path, pending["merged"], pending["before"], now
            )
    if done is None:
        os.remove(pending_path)
        return None
    changed = [get_image_path(sync.path, n) for n in written]
    changed += [
        p
        for n in pending["sent"]
        if os.path.isfile((p := get_image_path(sync.path, n)) + ".dvc")
    ]
    return {
        "pulled": pending["merged"] != pending["local"] or bool(written),
        "pushed": True,
        "n_conflicts": done.n_conflicts,
        "n_unsent_comments": done.n_unsent_comments,
        "images": changed,
        "warnings": done.warnings,
    }


def _with_hashes(
    images: dict[str, SyncedImage], contents: dict[str, bytes]
) -> dict[str, SyncedImage]:
    """Synced images with the hashes of those that now have the contents
    given.
    """
    return {
        name: replace(
            image,
            md5=_hash_bytes(contents[name]),
            pixels=_get_pixels(contents[name]),
        )
        if name in contents
        else image
        for name, image in images.items()
    }


def match_file(local: str, remote: str, modified_time: str) -> Synced | None:
    """What a file and its document have in common if they say the same, or
    None if they don't.

    Images in the same places are taken to be the same ones, though the
    file's are sent, since that can't be told.
    """
    from calkit.google_docs import get_images, is_same_text, name_images

    names, digests = get_images(local), get_images(remote)
    if len(names) != len(digests):
        return None
    named = name_images(remote, names)
    if not is_same_text(local, named):
        return None
    images: dict[str, SyncedImage] = {}
    for name, digest in zip(names, digests):
        images.setdefault(name, SyncedImage()).exported.append(digest)
    return Synced(named, modified_time, images)


def track_images(paths: list[str]) -> list[str]:
    """Add images to DVC if they're too large for Git, or already in it, and
    return what to commit for all of them.
    """
    from dvc.exceptions import NotDvcRepoError

    from calkit.core import get_dvc_size_thresh_bytes
    from calkit.dvc import run_dvc_command

    try:
        calkit.dvc.get_dvc_repo()
        has_dvc = True
    except NotDvcRepoError:
        has_dvc = False
    to_commit = []
    for path in paths:
        if has_dvc and (
            os.path.isfile(path + ".dvc")
            or os.path.getsize(path) > get_dvc_size_thresh_bytes(path)
        ):
            if run_dvc_command(["add", "--quiet", path]) != 0:
                raise SyncError(f"Failed to add {path} to DVC")
            to_commit += [
                path + ".dvc",
                posixpath.join(posixpath.dirname(path), ".gitignore"),
            ]
        else:
            to_commit.append(path)
    return [p for p in to_commit if os.path.isfile(p)]


def update_frozen_figures(text: str, path: str) -> None:
    """Write the copies of the frozen figures a Markdown file's text shows,
    and remove any the project no longer does. The file itself should have
    been written already.
    """
    from calkit.markdown import remove_unused_figures, write_frozen_figures
    from calkit.pipeline.core import ensure_calkit_gitattributes

    written = write_frozen_figures(text, path)
    git = calkit.git.get_git()
    # A project's rule for Calkit's files can be from before these were in it
    if written and ": text: set" in git.check_attr("text", "--", *written):
        ensure_calkit_gitattributes()
    for image in written:
        if (
            git.execute(
                ["git", "check-ignore", "-q", image],
                with_extended_output=True,
                with_exceptions=False,
            )[0]
            == 0
        ):
            raise SyncError(
                f"{path} shows {image}, a frozen figure's copy, but Git "
                "ignores it, so no one else would see it; change .gitignore"
            )
    track_images(written)
    remove_unused_figures()


def get_untracked_images(path: str, ck_info: dict) -> list[str]:
    """The images a file shows that have changes to commit along with it,
    other than those the pipeline makes, which are committed after a run.
    """
    git = calkit.git.get_git()
    return [
        p
        for p in get_shown_images(path)
        if os.path.isfile(p)
        and git.status("--porcelain", "--", p)
        and get_image_source(p, ck_info) is None
    ]


def _is_same_document(
    synced: Synced, text: str, exported: dict[str, ExportedImage]
) -> bool:
    """Whether a document's export is what it was when it was synced."""
    from calkit.google_docs import get_images, is_same_text, name_images

    names, digests = get_images(synced.text), get_images(text)
    if len(names) != len(digests):
        return False
    if not is_same_text(name_images(text, names), synced.text):
        return False
    # One that was just sent isn't known by its export yet
    return all(
        digest not in exported
        or name not in synced.images
        or not synced.images[name].exported
        or digest in synced.images[name].exported
        for name, digest in zip(names, digests)
    )


def get_google_doc_status(
    sync: GoogleDocsSync, quick: bool = False
) -> dict[str, Any]:
    """Whether a file and its Google Docs document were edited since they
    last matched, the latter None if that couldn't be checked.

    ``quick`` makes one short attempt to ask Google, and not again for
    ``QUICK_CHECK_TTL_SECONDS``, for checks that must not hold things up,
    e.g., in ``calkit status``.
    """
    status: dict[str, Any] = {
        "kind": sync.kind,
        "path": sync.path,
        "url": sync.url,
        "edited_here": None,
        "edited_there": None,
        "has_conflicts": False,
        "error": None,
    }
    # Anything wrong with one, e.g., a record that can't be read, mustn't
    # keep anything else from being shown
    try:
        _check_google_doc(sync, quick, status)
    except Exception as e:
        status["error"] = str(e) or type(e).__name__
    return status


def _open_checks() -> Any:
    """What was last found out from the systems files are synced with, by
    what was asked about.
    """
    from sqlitedict import SqliteDict

    from calkit.core import LOCAL_DIR, ensure_local_dir

    ensure_local_dir()
    return SqliteDict(os.path.join(LOCAL_DIR, "syncs.sqlite"), autocommit=True)


def _is_check_due(checked_at: float, error: str) -> bool:
    from calkit.google import QUICK_CHECK_TTL_SECONDS

    # An error can be fixed at any time, e.g., by connecting to the internet
    ttl = QUICK_ERROR_TTL_SECONDS if error else QUICK_CHECK_TTL_SECONDS
    return time.time() - checked_at > ttl


def _check_google_doc(
    sync: GoogleDocsSync, quick: bool, status: dict[str, Any]
) -> None:
    """Fill in what ``get_google_doc_status`` returns."""
    from calkit.google import get_file_id, get_file_response
    from calkit.google_docs import is_same_text

    file_id = get_file_id(sync.url)
    options: dict[str, Any] = {
        "connect": False,
        "allow_login": False,
        # Only looking mustn't share the document with the project
        "link": False,
        "max_retries": 0 if quick else 2,
        "timeout": (2, 5) if quick else (10, 120),
    }
    if not os.path.isfile(sync.path):
        status["error"] = "missing here"
        return
    status["has_conflicts"] = has_conflict_markers(sync.path)
    synced = get_synced(sync.path, file_id)
    if synced is not None:
        synced = _with_moved_images(sync.path, synced)
        status["edited_here"] = not is_same_text(
            _read(sync.path), synced.text
        ) or bool(get_changed_images(sync.path, synced.images))
    with _open_checks() as checked:
        checked_at, modified_time, error = checked.get(file_id, (0, None, ""))
        if not quick or _is_check_due(checked_at, error):
            error = ""
            try:
                modified_time = get_file_response("get", file_id, **options)[
                    "modified_time"
                ]
            except Exception as e:
                error = f"couldn't check Google Docs: {e}"
            checked[file_id] = (time.time(), modified_time, error)
        if error:
            status["error"] = error
            return
        # Later, not only different, since one synced since it was checked
        # is what's recorded
        status["edited_there"] = synced is None or (
            modified_time > synced.modified_time
        )
        if synced is None or not status["edited_there"]:
            return
        # Google can take a while to say when a document was edited, even by
        # its last sync, so what it says is what tells, checked only once
        times = (synced.modified_time, modified_time)
        if checked.get(f"{file_id}:edited") == times:
            return
        try:
            text, exported, modified_time = get_google_doc(
                file_id, sync.comments, sync.path, **options
            )
        except Exception:
            # It most likely was, and the next check may tell
            return
        if _is_same_document(synced, text, exported):
            status["edited_there"] = False
            _update_copy(file_id, modified_time)
        else:
            checked[f"{file_id}:edited"] = times


def _has_overleaf_copy(project_id: str) -> bool:
    return os.path.isdir(
        os.path.join(calkit.overleaf.get_project_dir(project_id), ".git")
    )


def get_overleaf_project_ids() -> set[str]:
    """The Overleaf projects that folders here have been synced with."""
    return {
        info["project_id"]
        for info in calkit.overleaf.get_sync_info(fix_legacy=False).values()
        if info.get("project_id") and _has_overleaf_copy(info["project_id"])
    }


def pull_from_overleaf_quickly(project_id: str) -> str:
    """Update the copy here of an Overleaf project, returning why it couldn't
    be, if so.

    This makes one short attempt, and not again for
    ``QUICK_CHECK_TTL_SECONDS``, for checks that must not hold things up,
    e.g., in ``calkit status``. It prints and asks for nothing, so it can run
    alongside other things.
    """
    import subprocess

    import git
    from filelock import Timeout

    with _open_checks() as checked:
        checked_at, error = checked.get(project_id, (0, ""))
        if not _is_check_due(checked_at, error):
            return str(error)
        error = ""
        try:
            config = calkit.config.read()
            token, session = config.overleaf_token, config.overleaf_session
            with calkit.overleaf.lock(project_id, wait=False):
                with git.Repo(
                    calkit.overleaf.get_project_dir(project_id)
                ) as repo:
                    # One kept with a session has no remote, and would be
                    # cloned again to use a token
                    has_remote = bool(repo.remotes)
                    if not (token and has_remote) and session:
                        calkit.overleaf.pull_mirror(
                            repo,
                            calkit.overleaf.WebClient(session),
                            project_id,
                            timeout=OVERLEAF_QUICK_TIMEOUT_SECONDS,
                        )
                if token and has_remote:
                    with calkit.overleaf.get_repo(project_id, token) as repo:
                        calkit.overleaf.pull(
                            repo, timeout=OVERLEAF_QUICK_TIMEOUT_SECONDS
                        )
                elif not session:
                    error = "not signed in; run 'calkit overleaf login'"
        except Timeout:
            return "being synced now"
        except calkit.overleaf.AuthError:
            error = "sign-in was rejected; run 'calkit overleaf login'"
        except (subprocess.TimeoutExpired, TimeoutError):
            error = "it took too long"
        except Exception as e:
            error = (str(e).strip().splitlines() or [type(e).__name__])[-1]
        if error:
            error = f"couldn't check Overleaf: {error}"
        checked[project_id] = (time.time(), error)
    return str(error)


def _is_edited_since_overleaf_sync(
    project_id: str, last_sync_commit: str | None, file: dict[str, Any]
) -> bool:
    """Whether a file that's different on Overleaf was edited here, not only
    there.
    """
    import git

    if not last_sync_commit:
        return True
    with git.Repo(calkit.overleaf.get_project_dir(project_id)) as repo:
        try:
            blob = repo.commit(last_sync_commit).tree / file["path"]
            synced = blob.data_stream.read()
        except (KeyError, ValueError, git.BadName):
            return True
    with open(file["project_path"], "rb") as f:
        # Git may write other line endings here than it keeps
        return bool(
            f.read().replace(b"\r\n", b"\n") != synced.replace(b"\r\n", b"\n")
        )


def get_overleaf_statuses(
    quick_errors: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Whether each folder synced with Overleaf was edited on either side
    since the last sync.

    Overleaf isn't asked if that was done with
    ``pull_from_overleaf_quickly``, whose errors are given by project ID.
    """
    from filelock import Timeout

    from calkit.browser_link import get_overleaf_sync_statuses

    statuses = []
    folders = calkit.overleaf.get_sync_info(fix_legacy=False)
    for folder, info in folders.items():
        project_id = info.get("project_id")
        status: dict[str, Any] = {
            "kind": "overleaf",
            "path": folder,
            "url": info.get("url"),
            "edited_here": None,
            "edited_there": None,
            "has_conflicts": False,
            "error": None,
        }
        statuses.append(status)
        # Comparing them would clone it, which can take a while
        if quick_errors is not None and not (
            project_id and _has_overleaf_copy(project_id)
        ):
            status["error"] = "not synced on this machine yet"
            continue
        error = (quick_errors or {}).get(project_id or "")
        try:
            [s] = get_overleaf_sync_statuses(
                ".",
                path=folder,
                pull=quick_errors is None,
                wait=quick_errors is None,
            )
            if quick_errors is None and project_id:
                with _open_checks() as checked:
                    checked[project_id] = (time.time(), "")
        except Timeout:
            status["error"] = "being synced now"
            continue
        except Exception as e:
            status["error"] = error or f"couldn't check Overleaf: {e}"
            continue
        status["error"] = error or None
        status["edited_here"] = bool(s["files_to_delete"]) or any(
            _is_edited_since_overleaf_sync(
                project_id, s["last_sync_commit"], f
            )
            for f in s["files_to_push"]
        )
        # Edits there as of the last pull are still there, but if there were
        # none, there may be now
        status["edited_there"] = bool(s["commits_from_overleaf"]) or (
            None if error else False
        )
    return statuses


def describe_status(status: dict[str, Any]) -> tuple[str, str | None]:
    """A sync's status in words, and the color to show it in."""
    app = APPS[status["kind"]]
    here, there = status["edited_here"], status["edited_there"]
    if status["has_conflicts"]:
        return "has conflicts to resolve", "red"
    if here and there:
        text = f"edited here and in {app}"
    elif here:
        text = "edited here"
    elif there:
        text = f"edited in {app}"
    elif status["error"]:
        return status["error"], None
    else:
        return "up to date", "green"
    if status["error"]:
        text += f" ({status['error']})"
    return text, "yellow"


def add_google_doc(
    ck_info: dict, info: dict, path: str, comments: bool = True
) -> str | None:
    """Add a sync of a Google Docs document, given what the hub said about
    it, to ``ck_info``, in place of a stage that exports it to the same file,
    whose name is returned.
    """
    from calkit.google import get_file_id
    from calkit.pipeline import get_stage_for_output

    path = posixpath.normpath(path)
    if not path.lower().endswith(".md"):
        raise ValueError(f"Only Markdown can be synced, not {path}")
    if path.startswith("../") or posixpath.isabs(path):
        raise ValueError(f"{path} isn't in the project")
    for sync in get_syncs(ck_info):
        if posixpath.normpath(sync.path) == path:
            raise ValueError(f"{path} is already synced with {sync.url}")
        if get_file_id(sync.url) == info["id"]:
            raise ValueError(f"The document is already synced to {sync.path}")
    replaced = get_stage_for_output(path, ck_info)
    if replaced is not None:
        stages = ck_info["pipeline"]["stages"]
        stage = stages[replaced]
        if (
            stage.get("kind") != "google-docs-export"
            or get_file_id(stage["url"]) != info["id"]
        ):
            raise ValueError(f"{path} is an output of stage '{replaced}'")
        stage["outputs"] = [
            out
            for out in stage["outputs"]
            if posixpath.normpath(
                out["path"] if isinstance(out, dict) else out
            )
            != path
        ]
        if not stage["outputs"]:
            del stages[replaced]
        else:
            stage.pop("comments", None)
    entry: dict[str, Any] = {
        "kind": "google-docs",
        "path": path,
        "url": info["url"],
    }
    if not comments:
        entry["comments"] = False
    if not ck_info.get("syncs"):
        ck_info["syncs"] = []
    ck_info["syncs"].append(entry)
    return replaced


def new_google_docs_sync(
    url: str,
    path: str,
    comments: bool = True,
    overwrite: bool = False,
    no_commit: bool = False,
) -> None:
    """Bring a Google Docs document into the project as a Markdown file
    synced with it.
    """
    import typer

    from calkit.cli import raise_error, warn
    from calkit.google import (
        get_file_id,
        get_file_kind,
        get_file_response,
        link_file,
    )
    from calkit.google_docs import merge, name_images, parse, take_images

    path = posixpath.normpath(path.replace(os.sep, "/"))
    try:
        if get_file_kind(url) != "document":
            raise ValueError(f"Not a Google Docs URL: {url}")
        file_id = get_file_id(url)
    except ValueError as e:
        raise_error(str(e))
    try:
        info = get_file_response("get", file_id)
    except Exception as e:
        raise_error(f"Failed to open the document: {e}")
    ck_info = calkit.load_calkit_info()
    try:
        replaced = add_google_doc(ck_info, info, path, comments=comments)
    except (ValueError, SyncError) as e:
        raise_error(str(e))
    link_file(file_id)
    try:
        remote, exported, modified_time = get_google_doc(file_id, comments)
    except Exception as e:
        raise_error(f"Failed to export the document: {e}")
    synced = Synced("", modified_time)
    local = ""
    if os.path.isfile(path) and not overwrite:
        local = _read(path)
        # An export of it has its images as data too
        matched = match_file(local, remote, modified_time) or match_file(
            take_images(local)[0], remote, modified_time
        )
        if matched is None:
            raise_error(
                f"{path} already exists and says something different from the "
                "document; make them match, or use --overwrite to replace it "
                "with the document"
            )
        if not any(name.startswith("data:") for name in matched.images):
            synced = matched
        else:
            local = ""
    images = read_images(path, ck_info, local, remote, exported, synced)
    markdown = remote = name_images(remote, images.names)
    if local:
        # How it's written stays, but not comments if they're not wanted
        if not comments:
            local = "\n".join(parse(local).lines)
        markdown = merge(remote, local, remote, comments=comments).text
    sync = get_syncs(ck_info)[-1]
    paths = ["calkit.yaml", *get_sync_paths(sync)]
    commit = not no_commit
    if commit:
        git = calkit.git.get_git()
        if git.status("--porcelain", "--", *paths):
            warn(
                "The files this changes had uncommitted changes, so it isn't "
                "committed"
            )
            commit = False
    calkit.save_calkit_info(ck_info)
    _write_images(path, images.to_write)
    _write(path, markdown)
    known = _with_hashes(images.known, images.to_write)
    save_synced(path, file_id, markdown, remote, modified_time, known)
    if replaced is not None:
        typer.echo(
            f"Took {path} out of stage '{replaced}', which would overwrite "
            "edits to it"
        )
    typer.echo(f"{path} is now synced with Google Docs.")
    typer.echo("Edit it in either place, then run 'calkit sync'.")
    if images.to_write:
        folder = get_image_path(path, f"img/{posixpath.basename(path)}")
        typer.echo(f"Its images are in {folder}.")
    if commit:
        paths += track_images(
            [get_image_path(path, name) for name in images.to_write]
        )
        git.add(["-f", "--", *paths])
        git.commit(["-m", f"Sync {path} with Google Docs", "--", *paths])
