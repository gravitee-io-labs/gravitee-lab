"""Kept settings: the person's settings, secrets and state (`.env`, `secrets/`, `.state/` of an item) that no item holds any
more, in a folder of the Lab's own that no file reaches: those of an imported playground removed with Keep settings, and those
of an item of Personal that a new version replaced and that the new one had too. Each set has its own folder, `<key>-<token>`,
and its line in the record (`RECORD`), written before anything moves: the key (the id of the import, or `local`) and the digest
of the file it came with, when there is one. What is kept is never deleted unused: only the same file imported again takes it
back, and a folder with no line in the record is still found and shown, used by nothing. Every change here is made under the
lock of the catalogs.

    keep(key, digest, pairs)   moves [(source, rel)] into a new folder of kept settings: (its place, [what could not move])
    found(key)                 [(folder, digest)] of what is kept for `key`, newest first
    used_by(key, digest)       the folder kept for that very file, or None
    forget(key, folder)        the folder and its line go: what it held went back
    remove_but(folder, spared) a folder deleted but for the person's files that could be neither moved nor kept
    listed()                   what is kept, for the Catalogs page, which shows it on the row it came from: Personal or Imported
    remove(name)               a folder of kept settings deleted at the person's word
"""

import contextlib
import json
import os
import re
import secrets
import shutil
import time
from pathlib import Path

from .. import paths

MACHINE_FILES = (".env", ".state", "secrets")   # the person's in the folder of an item, never a file's
KEPT_DIR = f"{paths.LAB_DIR}/kept-settings"
RECORD = f"{paths.LAB_DIR}/imports.json"   # {imported: {id: digest of its file}, kept: {key: [{folder, digest}]}}
LOCAL = "local"   # the key of what a new version of an item of Personal replaced
KINDS = {".env": "Settings", "secrets": "Secrets", ".state": "State"}   # each, as the page says it
FOLDER = re.compile(r"(.+)-[0-9a-f]{8}")   # <key>-<token>, as keep names a folder


def record():
    """{imported, kept} as the file says it; empty when it is missing or does not read as such (paths.read_record keeps it
    aside)."""
    found = paths.read_record(paths.ROOT / RECORD)
    found = found if isinstance(found, dict) else {}
    return {key: dict(found.get(key)) if isinstance(found.get(key), dict) else {} for key in ("imported", "kept")}


def write_record(found):
    (paths.ROOT / RECORD).parent.mkdir(parents=True, exist_ok=True)
    paths.write_atomic(paths.ROOT / RECORD, json.dumps(found, indent=2, sort_keys=True) + "\n")


def _lines(found, key):
    one = found["kept"].get(key)
    return [line for line in one if isinstance(line, dict)] if isinstance(one, list) else []


def found(key):
    """[(folder, digest)] of the settings kept for `key`, newest first; a folder with no line (the Lab stopped before it wrote
    one) is there too, with no digest: nothing is invisible."""
    base, listed, seen = paths.ROOT / KEPT_DIR, [], set()
    for line in reversed(_lines(record(), key)):
        name = line.get("folder")
        if isinstance(name, str) and "/" not in name and (base / name).is_dir():
            listed.append((base / name, line.get("digest")))
            seen.add(name)
    pattern = re.compile(rf"{re.escape(key)}-[0-9a-f]{{8}}")
    listed += [(one, None) for one in sorted(base.glob(f"{key}-*") if base.is_dir() else ())
               if one.is_dir() and one.name not in seen and pattern.fullmatch(one.name)]
    return listed


def used_by(key, digest):
    """The folder of the settings kept for that very file (`digest`), or None."""
    return next((folder for folder, said in found(key) if said and said == digest), None)


def forget(key, folder: Path):
    found_ = record()
    found_["kept"][key] = [line for line in _lines(found_, key) if line.get("folder") != folder.name]
    if not found_["kept"][key]:
        del found_["kept"][key]
    write_record(found_)
    shutil.rmtree(folder, ignore_errors=True)


def settings_of(folder: Path):
    """[(item folder relative to `folder`, name)] of the person's settings, secrets and state there."""
    return [(f"{area}/{item.name}", name) for area in ("addons", "playgrounds") for item in sorted((folder / area).glob("*"))
            if item.is_dir() and not item.is_symlink() for name in MACHINE_FILES if os.path.lexists(item / name)]


def _through_link(target: Path, within: Path):
    """Whether the way from `within` to `target` passes a link (`within` itself included): what is written there would land
    wherever the link leads."""
    for folder in [*target.parents]:
        if os.path.islink(folder):
            return True
        if folder == within or folder == folder.parent:
            return False
    return False


def carry(source: Path, target: Path, within: Path):
    """A file or folder of the person's moved to `target`, else copied (what Docker made as root may only be read), never half,
    never over what is there, and never through a link on the way from `within`, the folder it goes in: answers whether it is
    there now. It never raises: what cannot be placed stays where it is."""
    if _through_link(target, within):
        return False
    try:
        target.parent.mkdir(parents=True, exist_ok=True)   # a file where a folder must be: it cannot go there, and is said
    except OSError:
        return False
    if os.path.lexists(target):
        return False
    with contextlib.suppress(OSError):
        os.rename(source, target)
        return True
    try:
        if source.is_dir() and not source.is_symlink():
            shutil.copytree(source, target, symlinks=True)   # a link is copied as a link, as a rename keeps it
        else:
            shutil.copy2(source, target, follow_symlinks=False)
    except OSError:
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target, ignore_errors=True)
        elif os.path.lexists(target):
            with contextlib.suppress(OSError):
                target.unlink()
        return False
    if source.is_dir() and not source.is_symlink():
        shutil.rmtree(source, ignore_errors=True)
    else:
        with contextlib.suppress(OSError):
            source.unlink()
    return True


def keep(key, digest, pairs, names=None, title=None):
    """`pairs` ([(source, its place in the kept folder)]) moved into a new folder of kept settings for `key`, its line written
    first, with the names of the items they are of (`names`: {item folder: name}, for the page) and of where they came from
    (`title`: the imported playground's). Answers (the folder, relative to the project, or None when nothing moved; [the sources
    that could not move])."""
    if not pairs:
        return None, []
    folder = paths.ROOT / KEPT_DIR / f"{key}-{secrets.token_hex(4)}"
    found_ = record()
    found_["kept"][key] = [*_lines(found_, key), {"folder": folder.name, "digest": digest, "names": dict(names or {}),
                                                  **({"title": str(title)} if title else {})}]
    write_record(found_)
    failed = [source for source, rel in pairs if not carry(source, folder / rel, folder)]
    if len(failed) == len(pairs):
        forget(key, folder)
        return None, failed
    return f"{KEPT_DIR}/{folder.name}", failed


def remove_but(folder: Path, spared):
    """`folder` deleted, but for the paths in `spared`, which are the person's and could not be moved: they stay where they are."""
    if not spared:
        shutil.rmtree(folder, ignore_errors=True)
        return
    spared = {Path(one) for one in spared}
    ancestors = {parent for path in spared for parent in path.parents}

    def clear(here):
        for child in sorted(here.iterdir()):
            if child in spared:
                continue
            if child in ancestors and child.is_dir() and not child.is_symlink():
                clear(child)
            elif child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                with contextlib.suppress(OSError):
                    child.unlink()
    if folder.is_dir():
        clear(folder)


def listed():
    """What is kept, for the page: [{folder, personal (whether it came from Personal), from (Personal, or the name of the
    imported playground, its id when its line has none), items [{name, kinds}], at}], newest first. The page shows each on the row it came from: Personal's, or Imported's."""
    base, rows = paths.ROOT / KEPT_DIR, []
    try:
        entries = list(base.iterdir()) if base.is_dir() else []
    except OSError:
        return []
    known = record() if entries else {}   # read once, and not at all on the poll of a Lab that keeps nothing
    for folder in entries:
        match = FOLDER.fullmatch(folder.name)
        try:   # what goes while it is read, or cannot be read, is no row: the state is still answered
            if folder.is_symlink() or not folder.is_dir() or not match:
                continue
            at = folder.stat().st_mtime
            settings = settings_of(folder)
        except OSError:
            continue
        line = next((one for one in _lines(known, match.group(1)) if one.get("folder") == folder.name), {})
        names, title = line.get("names"), line.get("title")
        names = names if isinstance(names, dict) else {}
        items = {}
        for rel, name in settings:
            items.setdefault(rel, []).append(KINDS[name])
        mine = match.group(1) == LOCAL
        rows.append({"folder": folder.name, "personal": mine, "from": "Personal" if mine else str(title or match.group(1)),
                     "items": [{"name": str(names.get(rel) or rel.rsplit("/", 1)[-1]), "kinds": kinds} for rel, kinds in sorted(items.items())],
                     "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)), "_at": at})
    return [{key: value for key, value in row.items() if key != "_at"} for row in sorted(rows, key=lambda row: -row["_at"])]


def remove(name):
    """The kept settings in the folder `name` deleted, at the person's word, with their line in the record."""
    match = FOLDER.fullmatch(name) if isinstance(name, str) and "/" not in name else None
    folder = paths.ROOT / KEPT_DIR / name if match else None
    if folder is None or not folder.is_dir() or folder.is_symlink():
        raise paths.NotFound("No such kept settings")
    forget(match.group(1), folder)
    return {"warning": "Some files were created by Docker and could not be deleted. Remove the folder "
                       f"{KEPT_DIR}/{name} with administrator rights."} if os.path.lexists(folder) else {}
