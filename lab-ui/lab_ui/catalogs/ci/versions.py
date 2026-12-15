"""`catalog.py ci versions-plan`, `versions-record` and `versions-release`: the steps of the module `versions.yml` (level 7 of the
standard), which tries each playground on Gravitee's releases and keeps what it found: its record (`results.json`) and the sets it
says it was tested with (`x-gravitee.tested`). The rules
of what is tried and what is kept are the Lab's (`lab_ui/compat.py`). Each step reads the catalog through the Lab it is linked into
(`catalog.py link PATH`), as the end-to-end run does.

    versions-plan PATH [--github-output]
        The matrix of the night: one job for each playground of the catalog and each set of versions it is to be tried on, which
        writes two outputs, `matrix` (`{"include": [{item, versions, name}]}`) and `count`. A set its record holds a result of is
        not tried again while the playground's files and the Lab are the ones of that result (`results.json`, below), and a set
        not tried not again that day.
    versions-record PATH --plan FILE --results DIR
        Writes in the catalog at PATH what each job of the plan found: each file of DIR is `{item, versions, code}`, which a run wrote,
        and only a job of the plan (FILE, the matrix the plan wrote) counts. Its result (works, fails, not tried: code 0, 1, 2), with
        its date, its run, the playground's files and the Lab, replaces the one of the same set (a run not tried replaces none but
        another not tried) in the record of the playground,
        playgrounds/<id>/results.json, which every Lab installs with it; the page docs/compatibility.md says every record. The
        `tested` of a playground whose record changed is merged again (compat.merged): the newest set of each line that works, and
        the sets a person wrote. Prints a line for each playground whose `tested` it wrote. A file it does not write the way a
        person writes it is left out and said (with `$GITHUB_OUTPUT`, `left_out`, how many): the others are recorded. A job of the
        plan that wrote no result, a run that stopped before it (cancelled, out of time), is said the same way (`missing`). Each file
        is read again by the Lab once written: a `tested` that is not the sets it meant, or any other change, puts every file back
        and fails (exit 1), so that nothing is pushed. With `$GITHUB_OUTPUT`: `tested` (true when a set works or fails where it did
        not: the catalog has news for the Labs), `failing` and `fixed`, the issues to open and to close, one for each playground
        and minor version of Gravitee.
    versions-release PATH
        Raises the patch number of `version` in catalog.yml past the newest tag, and prints the new version. Prints nothing, and
        changes nothing, for a catalog that has no release (it is followed commit by commit) or whose catalog.yml already says a
        version newer than its newest tag (a release its maintainers prepared: what was recorded ships with it).

The job that records runs nothing of the catalog: the results are data, checked against the plan, and what it writes is the
record and the one block of each file that the record makes. Exit 0 it worked, 1 a file could not be written as meant, 2 it cannot be done (a usage
error, a catalog that cannot be read here).

Python 3.9 and later, standard library only."""

import datetime
import hashlib
import json
import os
from pathlib import Path

from ... import compat, e2e, paths
from ...docker import compose
from ...library import project, updates
from .. import release as releases
from ..rules import catalog_meta
from . import Parser, Unavailable, Usage, entry, json_line, parsed, write_outputs


def _catalog(path):
    """(the folder, the id) of the catalog at `path`, which has to be linked into this Lab."""
    from ..cli import _folder_catalog
    folder, meta = _folder_catalog(path)
    return Path(folder).resolve(), meta["id"]


def _project():
    try:
        return project.load()
    except (compose.ComposeError, OSError) as error:
        raise Unavailable(f"The Lab cannot read its project: {' '.join(str(error).split())[:200]}") from None


# The page of what each playground was tried on, which the record writes from the playgrounds' records (paths.RESULTS)
PAGE = Path("docs") / "compatibility.md"
LEFT = (".state", "secrets", ".env")   # what a run leaves in a playground's folder: no file of the catalog
WRITTEN = (paths.RESULTS,)   # what the record writes in a playground's folder, besides its tested: no file a result was had on
OUTCOME = {0: "works", 1: "fails", 2: "not tried"}   # an exit code of a run, as the record says it (project.OUTCOMES)


def _local(uid):
    return uid.split("/", 1)[1] if uid.startswith("@") else uid


def fingerprint(folder):
    """What a result was had on, of the playground: the files of its folder, its `tested` and its record left out, which the record
    writes."""
    digest = hashlib.sha256()
    for path in sorted(p for p in Path(folder).rglob("*") if p.is_file()):
        name = path.relative_to(folder).as_posix()
        if name.split("/", 1)[0] in LEFT or name in WRITTEN:
            continue
        data = path.read_bytes()
        if name == "compose.yml":
            data = compat.TESTED.sub("", data.decode("utf-8")).encode("utf-8")
        digest.update(name.encode("utf-8") + b"\0" + data + b"\0")
    return digest.hexdigest()[:16]


def lab_commit():
    """What a result was had on, of the Lab: its commit, since a seeder that changed may make a set work."""
    code, out = updates._git("rev-parse", "HEAD")
    return out if code == 0 else ""


def read_results(folder):
    """The entries of a playground's record (paths.RESULTS in its `folder`): [{versions, result, date, files, lab, run}], the newest
    result of each set of versions; none when it has no record or one that cannot be read, which the next record writes again."""
    try:
        found = json.loads((Path(folder) / paths.RESULTS).read_text(encoding="utf-8"))["results"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    return [one for one in found if isinstance(one, dict) and isinstance(one.get("versions"), dict)] if isinstance(found, list) else []


def _newest_first(entries):
    """The entries of a record, the newest versions first, as the record and its page list them."""
    def key(one):
        return [compat.order(found) for found in map(compat.parse, (str(value) for key, value in one["versions"].items()
                                                                     if compat.VERSION_KEY.fullmatch(key))) if found]
    return sorted(entries, key=lambda one: (key(one), json.dumps(one["versions"], sort_keys=True)), reverse=True)


def write_results(folder, entries):
    """Writes a playground's record whole, the newest versions first."""
    text = json.dumps({"results": _newest_first(entries)}, indent=2, sort_keys=True) + "\n"
    paths.write_atomic(Path(folder) / paths.RESULTS, text)


def _said(versions):
    """A set of versions as people read it: "AM_VERSION 4.13.3, APIM_VERSION 4.13.3", its registries left out."""
    return ", ".join(f"{key} {value}" for key, value in sorted(versions.items()) if compat.VERSION_KEY.fullmatch(key))


def page(records):
    """What each playground was tried on, as people read it: a table for each playground ({local id: (its name, its record)}), the
    newest versions first."""
    lines = ["# Compatibility", "",
             "What each playground was tried on, as the workflow *Gravitee versions* wrote it: a start from nothing, on a machine with",
             "no lab, with the license, as `make e2e` does. A set that fails opens an issue labeled `versions`. Each playground's",
             f"`{paths.RESULTS}` holds the same, and the Lab UI reads it.", ""]
    words = {"works": "Works", "fails": "Fails", "not tried": "Not tried"}
    for local, (name, entries) in sorted(records.items(), key=lambda item: item[1][0].lower()):
        if not entries:
            continue
        lines += [f"## {name}", "", "| Versions | Result | Date |", "|---|---|---|"]
        for one in _newest_first(entries):
            run = f" ([run]({one['run']}))" if one.get("run") else ""
            lines.append(f"| {_said(one['versions'])} | {words.get(one['result'], one['result'])}{run} | {one.get('date', '')} |")
        lines.append("")
    return "\n".join(lines)


def _line(label):
    """The minor version of Gravitee a set is of, from the first version it says: "4.13"."""
    for word in label.replace(",", " ").split():
        found = compat.parse(word)
        if found:
            return ".".join(map(str, found[0][:2]))
    return label


@entry
def plan_main(argv, out, err, **seams) -> int:
    """`ci versions-plan`."""
    found = Parser(prog="catalog.py ci versions-plan", description="The versions the playgrounds are tried on tonight.")
    found.add_argument("path", nargs="?", default=".", help="the catalog folder, linked into this Lab (default: the current folder)")
    found.add_argument("--github-output", action="store_true", help="write matrix and count to $GITHUB_OUTPUT")
    args = parsed(found, argv)
    folder, ns = _catalog(args.path)
    night = seams.get("night", datetime.date.today().toordinal())
    lab = seams.get("lab", lab_commit())

    day = datetime.date.fromordinal(night).isoformat()

    def known(uid, versions):
        """A set has its result on these files and this Lab; one not tried only on the day it was, since what kept it from a run
        may be gone the next (an image published, a package back on npm)."""
        place = folder / "playgrounds" / _local(uid)
        files = fingerprint(place)
        return any(one["versions"] == versions and one.get("lab") == lab and one.get("files") == files
                   and (one["result"] != "not tried" or one["date"] == day) for one in read_results(place))
    jobs = compat.plan(seams.get("project") or _project(), ns, seams.get("tags"), warn=lambda said: err.write(f"{said}\n"), night=night,
                       known=known)
    out.write("".join(f"{job['name']}\n" for job in jobs) or "Every playground is tested on the newest versions\n")
    if args.github_output:
        write_outputs({"matrix": json_line({"include": jobs}), "count": str(len(jobs))})
    return 0


def outcomes(planned, results, err):
    """[(job of the plan, exit code)] of the results that are a job of the plan; any other file is said on `err` and left out."""
    asked = {(job["item"], json.dumps(json.loads(job["versions"]), sort_keys=True)): job for job in planned}
    found = []
    for path in results:
        try:
            result = json.loads(Path(path).read_text(encoding="utf-8"))
            key = (str(result["item"]), json.dumps(json.loads(result["versions"]), sort_keys=True))
            code = int(result["code"])
        except (OSError, ValueError, KeyError, TypeError):
            err.write(f"Not read: {Path(path).name}\n")
            continue
        if key not in asked:
            err.write(f"Not a job of the plan: {key[0][:120]}\n")
        elif code in OUTCOME:
            found.append((asked[key], code))
        else:
            err.write(f"Not an exit code of a run: {key[0][:120]}\n")
    return found


def record_results(folder, built, ns, planned, results, err, lab):
    """Writes each job that ran in the record of its playground (paths.RESULTS), the result replacing the one of the same set, and
    the page of the catalog; (lines said, the issues to open, the issues to close, how many jobs of the plan wrote no result, each
    said on `err`, {uid: its record} of the playgrounds whose record changed, the playgrounds a set of which now works or fails
    where it did not). An exit code of 2 is a run that was not tried (a login or a setting only a person can give, a version the
    seeder does not know yet, an image that could not be pulled or built): it says nothing of the versions, so it opens no issue and
    never replaces the result its set had; a set with none records it, so that it is not tried again that day."""
    server, repository, run_id = (os.environ.get(name, "") for name in ("GITHUB_SERVER_URL", "GITHUB_REPOSITORY", "GITHUB_RUN_ID"))
    run = f"{server}/{repository}/actions/runs/{run_id}" if server and repository and run_id else ""
    today = datetime.date.today().isoformat()
    said, failing, fixed, ran, changed, news = [], {}, {}, set(), {}, set()
    for job, code in outcomes(planned, results, err):
        ran.add((job["item"], job["versions"]))
        kind, uid = e2e.parse(job["item"])
        unit = built["playgrounds"].get(uid)
        if kind != "playground" or unit is None or unit.get("catalog") != ns:
            continue
        place = folder / "playgrounds" / _local(uid)
        if folder not in place.resolve().parents:
            continue
        versions = json.loads(job["versions"])
        entries = changed.get(uid, read_results(place))
        was = next((one["result"] for one in entries if one["versions"] == versions), None)
        if code == 2 and was in ("works", "fails"):
            continue
        if code != 2 and was != OUTCOME[code]:
            news.add(uid)   # what a Lab judges by changed: not a run not tried, nor the same result again
        entries = [one for one in entries if one["versions"] != versions] + [
            {"versions": versions, "result": OUTCOME[code], "date": today, "files": fingerprint(place), "lab": lab,
             **({"run": run} if run else {})}]
        changed[uid] = entries
        if code == 2:
            continue
        label = job["name"][len(unit["name"]) + len(" on "):]
        title = f"{unit['name']} does not work on Gravitee {_line(label)}"
        if code:
            said.append(f"{unit['name']}: does not work on {label}")
            failing[title] = {"title": title, "body": f"{unit['name']} does not work on {label}" + (f": {run}" if run else "")}
        else:
            fixed.setdefault(title, {"title": title, "body": f"{unit['name']} works on {label}" + (f": {run}" if run else "")})
    fixed = {title: issue for title, issue in fixed.items() if title not in failing}
    for uid, entries in changed.items():
        write_results(folder / "playgrounds" / _local(uid), entries)
    if changed:
        records = {_local(uid): (unit["name"], read_results(folder / "playgrounds" / _local(uid)))
                   for uid, unit in built["playgrounds"].items() if unit.get("catalog") == ns}
        (folder / PAGE).parent.mkdir(exist_ok=True)
        paths.write_atomic(folder / PAGE, page(records))
    missing = [job["name"] for job in planned if (job["item"], job["versions"]) not in ran]
    err.write("".join(f"No result: {name}\n" for name in missing))
    return said, list(failing.values()), list(fixed.values()), len(missing), changed, news


def _plain(sets):
    return [{str(key): str(value) for key, value in found.items()} for found in sets or [] if found]


@entry
def record_main(argv, out, err, **seams) -> int:
    """`ci versions-record`."""
    found = Parser(prog="catalog.py ci versions-record", description="Writes what each playground was tried on, and the sets it "
                                                                    "works on in x-gravitee.tested.")
    found.add_argument("path", help="the catalog folder, linked into this Lab")
    found.add_argument("--plan", required=True, help="the matrix the plan wrote")
    found.add_argument("--results", required=True, help="the folder of the files the runs wrote")
    args = parsed(found, argv)
    folder, ns = _catalog(args.path)
    try:
        planned = json.loads(Path(args.plan).read_text(encoding="utf-8"))["include"]
    except (OSError, ValueError, KeyError, TypeError):
        raise Usage("--plan is the matrix the plan wrote: {\"include\": [...]}") from None
    built = seams.get("project") or _project()
    follow = compat.followed(built)
    results = sorted(Path(args.results).rglob("*.json")) if Path(args.results).is_dir() else []
    lines, failing, fixed, missing, changed, news = record_results(folder, built, ns, planned, results, err, seams.get("lab", lab_commit()))
    written, said, meant, left_out = {}, [], {}, 0
    try:
        for uid, entries in sorted(changed.items()):
            unit = built["playgrounds"][uid]
            path = (folder / "playgrounds" / _local(uid) / "compose.yml").resolve()
            if folder not in path.parents:
                continue
            works = [one["versions"] for one in entries if one["result"] == "works"]
            fails = [one["versions"] for one in entries if one["result"] == "fails"]
            tested = compat.merged(unit.get("tested") or [], works, compat.variables(unit, follow) or None, fails)
            if _plain(tested) == _plain(unit.get("tested")):
                continue
            text = path.read_bytes().decode("utf-8")   # as it is: read_text would make CRLF line ends LF unseen
            try:
                rewritten = compat.write(text, tested)
            except ValueError as error:
                err.write(f"{unit['name']}: {path.relative_to(folder)} is left out: {error}. Write it as the other playgrounds do\n")
                left_out += 1
                continue
            written[path] = text
            paths.write_atomic(path, rewritten, path.stat().st_mode & 0o777)
            meant[uid] = (unit, tested)
            keys = compat.variables(unit, follow) or sorted(key for one in tested for key in one if compat.VERSION_KEY.fullmatch(key))
            kept = [one for one in tested if one not in (unit.get("tested") or [])]
            said.append(f"{unit['name']}: tested on " + "; ".join(", ".join(f"{key} {one[key]}" for key in dict.fromkeys(keys) if key in one)
                                                                         for one in kept) if kept else f"{unit['name']}: no longer tested on what fails")
        if written:
            _check(meant, seams.get("reload") or _reload)
    except RuntimeError as error:
        for path, text in written.items():
            paths.write_atomic(path, text, path.stat().st_mode & 0o777)
        err.write(f"{error}\n")
        return 1
    out.write("".join(f"{line}\n" for line in [*said, *lines]) or ("Results recorded\n" if changed else ""))
    if os.environ.get("GITHUB_OUTPUT"):
        write_outputs({**({"left_out": str(left_out)} if left_out else {}), **({"missing": str(missing)} if missing else {}),
                       **({"tested": "true"} if news or meant else {}),
                       **({"failing": json_line(failing)} if failing else {}), **({"fixed": json_line(fixed)} if fixed else {})})
    return 0


def _reload():
    compose.CACHE.drop()
    project.forget()
    return _project()


def _check(meant, reload):
    """Each file written says, read again by the Lab, the sets it was meant to, and nothing else of its playground changed but its
    record. RuntimeError otherwise."""
    built = reload()
    for uid, (before, tested) in meant.items():
        after = built["playgrounds"].get(uid)
        if after is None or _plain(after.get("tested")) != _plain(tested):
            raise RuntimeError(f"{before['name']}: its file does not say the sets that were meant once written; nothing is written")
        if {key: value for key, value in after.items() if key not in ("tested", "results")} != \
                {key: value for key, value in before.items() if key not in ("tested", "results")}:
            raise RuntimeError(f"{before['name']}: writing its versions changed more than them; nothing is written")


@entry
def release_main(argv, out, err, **seams) -> int:
    """`ci versions-release`."""
    found = Parser(prog="catalog.py ci versions-release", description="Raises the patch number of the catalog's version.")
    found.add_argument("path", nargs="?", default=".", help="the catalog folder, a git checkout with its tags")
    args = parsed(found, argv)
    folder = Path(args.path)
    file = folder / "catalog.yml"
    if not file.is_file():
        raise Usage(f"{args.path} has no catalog.yml")
    try:
        latest = releases.latest_tag(folder)
        text = file.read_bytes().decode("utf-8")   # as it is: read_text would make CRLF line ends LF unseen
        current = catalog_meta(text).get("version")
        if latest is None or (current and releases.numbers(current) > releases.numbers(latest[1:])):
            return 0   # no release to make: commit by commit, or a release its maintainers prepared
        numbers = releases.numbers(latest[1:])
        version = f"{numbers[0]}.{numbers[1]}.{numbers[2] + 1}"
        text, _ = releases.edit_version(text, version)
    except releases.ReleaseError as error:
        raise Usage(str(error)) from None
    except UnicodeDecodeError:
        raise Usage("catalog.yml is not UTF-8 text") from None
    paths.write_atomic(file, releases.with_legacy(folder, text), file.stat().st_mode & 0o777)
    out.write(f"{version}\n")
    return 0
