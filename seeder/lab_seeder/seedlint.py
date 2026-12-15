"""Lints the seed files of playgrounds, read as the seeder reads them: each ${VAR} they use is one the playground's seed
service sets (or one the engine gives the files of an environment), each file parses once its variables are replaced, the
folders of seed/environments agree with themselves, so do the users and groups of seed/apim, and the subscriptions of a studio
(seed/aim/studios) name a plan of it that takes them, with an apiKey that is text. Agent files (seed/aim/agents) have valid
identity and access fields. The files of a skill (seed/aim/skills) are uploaded as they are, so only the front matter of its
SKILL.md is read.

    python seedlint.py FOLDER... [--format text|github]

A FOLDER is a folder of playgrounds (each has a compose.yml with a seed service, and a seed/ folder) or one playground, or
both: it is read as a playground, and so is each folder under it, so that a compose file beside the playgrounds hides none of
them. A folder that does not exist is nothing to lint, not an error: a catalog with add-ons and tests only has no `playgrounds/`.
The exit code is 0 when nothing is wrong, 1 when something is, 2 when the command line is wrong. `--format github` prints one workflow
annotation for each problem, on the file as the diff of the repository names it, escaped as the catalog tools escape theirs
(report.py of the Lab UI): `%`, CR and LF in the message, also `:` and `,` in a property, so that a file name cannot start a
command of its own.

`problems(playground_folder)` is the same check for one playground, so that the engine's tests and a catalog's CI run one
set of checks.

What is read is a stranger's pull request. Nothing of it runs: a file is parsed, never imported or executed. A link is
never followed, whether it is a file or folder of the tree or the folder the command is given, so a seed that links to a file
outside the folder reads nothing of it, and a file that is not a regular file, not UTF-8 or larger than LIMIT is named and
left unread. The patterns of the seeder (`common.VARIABLE`, the one of Compose) read to the end of a text for each default
they open and never close, which takes minutes to hours on a megabyte of `${A:-`: no match can end after the last `}`, so
only the text up to it is matched, and a file that opens many such defaults is named and not handed to the seeder's loader.
The loader of YAML copies the pairs of a mapping into each mapping that merges it with a `<<` key, and a file of twenty
such keys, each merging the one before it twice, makes a million pairs (thirty make the memory of the machine): the seeder's
own loader (`common.parse_yaml`) counts the pairs on the composed document, which builds no value, and refuses a file that
would make the loader copy more than `common.COPIED`; the lint names that file and does not load it either, and counts the
pairs of the front matter of a SKILL.md, which the seeder of the skills loads. Nothing is written. The module reads no setting
of the seed (the contract of the engine scans the seeder's modules for the settings they take): the environment is a parameter.

It reads the seed with the seeder's own loader (`common`), so it needs the seeder's requirements (pip install -r
seeder/requirements.txt, Python 3.10 or later) and nothing else. It is a tool of tests and of a catalog's CI, not of a seed
run: it stays out of the image (seeder/.dockerignore lists it), and a catalog's CI runs it from the checkout of the Lab.
"""

import argparse
import contextlib
import json
import os
import re
import stat
import sys
from collections import namedtuple
from pathlib import Path

import yaml

try:
    from . import aim_agents, aim_guardrails, aim_proxies, apim, common
except ImportError as e:
    raise ImportError("seedlint reads the seed as the seeder does and needs its requirements: pip install -r "
                      "seeder/requirements.txt (Python 3.10 or later), or run make setup") from e

TEXT = (".yaml", ".yml", ".json", ".md", ".gapl", ".cedar", ".txt")   # whatever the seed may read, not only what it parses
# The pattern of Compose for a value of the seed service: ${NAME}, ${NAME-default}, ${NAME:-default}, and $$ for a dollar
COMPOSE_VARIABLE = re.compile(r"\$(?:\$|\{[A-Za-z_]\w*(?::?-([^}]*))?\})")
# A default opened and, when nothing closes it, read to the end of the text by every pattern of the seeder
OPENING = re.compile(r"\$\$?\{[A-Za-z_][A-Za-z0-9_]*:-")

SMALL = 256 * 1024         # the most an image of a theme may weigh: a theme is one document of the database
LIMIT = 1024 * 1024        # the most of a file that is read, as the Lab's readers do (Tree.read)
RENDERED = 8 * 1024 * 1024  # the most a file may weigh once its variables are replaced
SLOW = 20_000_000          # characters a file may make the seeder's patterns read for defaults that nothing closes
MANY = 20                  # the findings of one kind that are told for a file; the others are counted
SHOWN = 500                # the problems the command prints, the others are counted
MESSAGE = 400              # the characters of a message that are kept: a message may quote a stranger's file
UNCLOSED = ("opens defaults, ${NAME:- , that nothing closes: the seed would read on to the end of the file for each. "
            "Fix: close each with }")
# The folders of a portal whose files apim_portal reads as text (common.text): a comment there is rendered too
TEXTS = ("api-docs", "content")
# The front matter of a SKILL.md, as the seeder of the skills (aim_catalog.skill_files) reads it
FRONT_MATTER = re.compile(r"---\n(.*?)\n---", re.S)
# What a program that prints a line takes for a command of the runner: GitHub's workflow commands, the new and the old one
COMMANDS = ("::", "##[")

Problem = namedtuple("Problem", "check path line message")
Report = namedtuple("Report", "problems playgrounds files")   # the playgrounds that have a seed, the seed files read
TITLES = {"variable": "Seed variable", "read": "Seed file", "parse": "Seed file",
          "environment": "Seed environment", "playground": "Seed service", "studio": "Seed studio", "agent": "Seed agent",
          "guardrail": "Seed guardrail"}


class Unreadable(common.SeedError):
    """A file the lint will not read, and why: a link, a special file, a large one, text that is not UTF-8."""

    def __init__(self, path, why):
        super().__init__(f"{path}: {why}")
        self.path, self.why = path, why


# --- Reading a stranger's files ---------------------------------------------------------

def _read(path):
    """(text, None) of a regular file that is not a link and holds at most LIMIT bytes of UTF-8, else (None, why not)."""
    try:
        info = os.lstat(path)
    except OSError as e:
        return None, f"cannot be read: {e.strerror or e}"
    if stat.S_ISLNK(info.st_mode):
        return None, "is a link. Fix: a seed holds files, not links: copy the file"
    if not stat.S_ISREG(info.st_mode):
        return None, "is not a regular file"
    if info.st_size > LIMIT:
        return None, f"is {info.st_size // 1024} KB, more than the {LIMIT // 1024} KB that is read. Fix: make it smaller"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(LIMIT + 1)
    except OSError as e:
        return None, f"cannot be read: {e.strerror or e}"
    if len(data) > LIMIT:
        return None, f"is more than the {LIMIT // 1024} KB that is read. Fix: make it smaller"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "is not UTF-8 text. Fix: save it as UTF-8"
    return text.replace("\r\n", "\n").replace("\r", "\n"), None


def _walk(seed):
    """(files, odd) under a seed folder: its text files (a TEXT suffix, regular), and the entries that are a link, or a
    special file with a TEXT suffix, as (path, why). A link is not followed, whether it names a file or a folder."""
    found, odd, pending = [], [], [Path(seed)]
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as scan:
                entries = sorted(scan, key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            path = Path(entry.path)
            if entry.is_symlink():
                odd.append((path, "is a link. Fix: a seed holds files, not links: copy the file"))
            elif entry.is_dir(follow_symlinks=False):
                pending.append(path)
            elif entry.is_file(follow_symlinks=False):
                if path.suffix in TEXT:
                    found.append(path)
            elif path.suffix in TEXT:
                odd.append((path, "is not a regular file"))
    return sorted(found), sorted(odd)


@contextlib.contextmanager
def _with_environment(values):
    """The environment of this process is exactly `values` inside, and as it was after."""
    saved = dict(os.environ)
    os.environ.clear()
    try:
        os.environ.update(values)   # inside: a name or a value the system refuses stops it half done, and the environment comes back
        yield
    finally:
        os.environ.clear()
        os.environ.update(saved)


def _brief(value, quoted=False):
    """A value of a file as a message says it: a text as it is (`quoted`: with its quotes), anything else as str() says it when
    it holds a few values. A document can repeat itself through aliases, and the text of one would not end."""
    if isinstance(value, str):
        return repr(value) if quoted else value
    count, pending = 0, [value]
    while pending:
        node = pending.pop()
        count += 1
        if count > 60:
            return "..."
        if isinstance(node, dict):
            pending.extend(node.keys())
            pending.extend(node.values())
        elif isinstance(node, (list, tuple, set)):
            pending.extend(node)
    return str(value)


def _short(text, limit=MESSAGE):
    return text if len(text) <= limit else text[:limit - 3] + "..."


# --- Variables and addresses ------------------------------------------------------------

def _closed(text):
    """(head, tail) of a text: up to its last `}` and after it. Every pattern of the seeder needs a `}` to match, except
    Compose's `$$`, so nothing is lost by matching the head alone, and a default that opens in the tail is never read on to the
    end by each of the others."""
    cut = text.rfind("}") + 1
    return text[:cut], text[cut:]


def _variables(text):
    """The matches of common.VARIABLE in a text. The pattern runs on the head of the text only (see _closed), where its time is
    linear in the text; on the whole text it is quadratic when many defaults are opened and none is closed."""
    return list(common.VARIABLE.finditer(_closed(text)[0]))


def _cost(text):
    """How many characters the seeder's patterns would read for the defaults of a text that nothing closes."""
    tail = _closed(text)[1]
    return len(OPENING.findall(tail)) * len(tail)


def _number(text):
    return 0


def _parsed(text):
    """`json.loads(text)`, but for the numbers: only the strings of a document are read here, and the loader of a number takes a
    time that grows with the square of its digits on the versions of Python that have no limit for them."""
    return json.loads(text, parse_int=_number, parse_float=_number)


def _strings(document):
    """Every text of a JSON document, keys included: the seeder replaces the variables of each one on its own."""
    pending = [document]
    while pending:
        node = pending.pop()
        if isinstance(node, str):
            yield node
        elif isinstance(node, dict):
            pending.extend(node.keys())
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)


def _slow(path, text):
    """How many characters the seeder's loader would read for the defaults that nothing closes, when it is more than SLOW
    (a JSON file is read string by string, so its strings are counted as the loader reads them), else 0."""
    texts = [text]
    if str(path).endswith(".json"):
        try:
            texts = list(_strings(_parsed(text)))
        except (ValueError, RecursionError):
            pass   # not a document: the loader replaces the variables of its text, as it is
    cost = sum(_cost(one) for one in texts)
    return cost if cost > SLOW else 0


def _uses(path, text):
    """[(match, offset)] of the variables the seeder replaces in a file: in each string of a YAML document it loads, keys
    included (common._filler), so that a comment needs no value; in the whole text of any other file (JSON, a page, the
    api-docs/ and content/ of a portal, YAML that is none until its variables are replaced). The offset is where the variable
    is written in the string, else, when an escape wrote it, where the string starts."""
    if "$" not in text and "\\" not in text:   # no variable, and no escape to write one: nothing to compose
        return []
    if path.suffix in (".yaml", ".yml") and not any(a == "portal" and b in TEXTS for a, b in zip(path.parts, path.parts[1:])):
        try:
            root = yaml.compose(text, Loader=yaml.SafeLoader)
        except Exception:  # noqa: BLE001 - a text that does not compose is replaced as text by the seeder
            pass
        else:
            found = [(m, max(text.find(m.group(0), node.start_mark.index, node.end_mark.index), node.start_mark.index))
                     for node in common.scalars(root) if "$" in node.value for m in _variables(node.value)]
            return sorted(found, key=lambda use: use[1])
    return [(m, m.start()) for m in _variables(text)]


def _first_uses(uses, environment, provided=()):
    """[(name, offset)] of the variables (`_uses`) that nothing sets, at their first use without a default, in the order
    they appear."""
    seen, found = set(), []
    for m, offset in uses:
        name = m.group(2)
        if m.group(1) or m.group(3) is not None or name in seen:
            continue
        seen.add(name)
        if name not in provided and not environment.get(name):
            found.append((name, offset))
    return found


def provided_to(path, folder):
    """The names the engine gives a file of the seed: those of an environment for the files under seed/environments and for
    the portal of the platform's own environment (seed/apim/portal), none for the others."""
    parts = path.relative_to(folder / "seed").parts
    return common.PROVIDED if parts[:1] == ("environments",) or parts[:2] == ("apim", "portal") else ()


# --- The seed service of a playground ---------------------------------------------------

def as_mapping(value):
    """A compose `environment` or `labels`, written as a mapping or as a list of NAME=value."""
    if isinstance(value, dict):
        return value
    if not isinstance(value, (list, tuple)):
        return {}
    return {name: text for name, _, text in (item.partition("=") for item in value if isinstance(item, str))}


def compose_value(value):
    """A value as the container gets it when the host sets nothing: ${NAME:-default} is its default, $$ a dollar."""
    head, tail = _closed(value)
    return (COMPOSE_VARIABLE.sub(lambda m: "$" if m.group(0) == "$$" else (m.group(1) or ""), head)
            + tail.replace("$$", "$"))


def seed_service(compose):
    """The service of a playground's compose file that carries the label io.gravitee.role: seed, or None."""
    text, why = _read(compose)
    if why:
        raise Unreadable(compose, why)
    try:
        document = common.parse_yaml(text, compose)
    except common.MergeError:
        raise Unreadable(compose, common.MERGES) from None
    services = document.get("services") if isinstance(document, dict) else None
    services = services if isinstance(services, dict) else {}
    return next((s for s in services.values()
                 if isinstance(s, dict) and as_mapping(s.get("labels")).get("io.gravitee.role") == "seed"), None)


def seed_environment(service):
    """The variables a seed service sets, as the seed reads them."""
    return {str(name): compose_value("" if value is None else _brief(value))
            for name, value in as_mapping(service.get("environment")).items()}


def _holdable(name, value):
    """Whether the environment of a process can hold this variable, as the lint sets it for the time it loads a file."""
    if not name or "=" in name or "\0" in name or "\0" in value:
        return False
    try:
        os.fsencode(name)
        os.fsencode(value)
    except (UnicodeError, ValueError):
        return False
    return True


def _seeded(folder):
    """(environment, problems) of a playground: the variables its seed service sets when it has a seed folder and a seed
    service, else None for the environment; and what keeps it from being read."""
    compose, seed = folder / "compose.yml", folder / "seed"
    if not os.path.lexists(compose):
        return None, []
    try:
        service = seed_service(compose)
        environment = seed_environment(service) if service else None
    except Unreadable as e:
        return None, [Problem("playground", str(compose), 0, e.why)]
    except Exception as e:  # noqa: BLE001 - whatever a stranger's compose file makes the parser do is a finding, never a crash
        return None, [Problem("playground", str(compose), _line_of(e), "does not parse: " + _short(_flat(e)))]
    if environment is None:
        return None, []
    if os.path.islink(seed):
        return None, [Problem("playground", str(seed), 0, "is a link. Fix: a seed holds files, not links: copy the folder")]
    if not os.path.isdir(seed):
        return None, []
    for name, value in environment.items():
        if not _holdable(name, value):
            return None, [Problem("playground", str(compose), 0,
                                  f"sets {_short(repr(name), 60)}, which no environment can hold: a name is not empty and has no "
                                  "= and no NUL byte, a value has no NUL byte. Fix: correct it")]
    return environment, []


def _playgrounds(root):
    """The folders under `root` that may be playgrounds (a link is no folder here), in name order, and the links."""
    try:
        with os.scandir(root) as scan:
            entries = sorted(scan, key=lambda entry: entry.name)
    except OSError:
        return [], []
    return ([Path(e.path) for e in entries if e.is_dir(follow_symlinks=False)],
            [Path(e.path) for e in entries if e.is_symlink() and os.path.isdir(e.path)])


# --- The folders of seed/environments ---------------------------------------------------

def _flat(error):
    return " ".join(str(error).split())


def _line_of(error):
    """The line of a parse error, when it says one, or the error of the parser behind it says one."""
    cause = error.__cause__
    mark = getattr(error, "problem_mark", None) or getattr(cause, "problem_mark", None)
    return mark.line + 1 if mark is not None else int(getattr(error, "lineno", 0) or getattr(cause, "lineno", 0) or 0)


def _present(path):
    """Whether a file is there to read: a link is, and is refused when it is read."""
    return path.is_file() or path.is_symlink()


def _referred(folder, base, name):
    """(file, why) a file of `base` names with `name`: the file, when it is a regular file of `folder` that no link leads
    to, else (None, "is outside the folder") or (None, "does not exist"), a link counting as no file."""
    if not isinstance(name, str) or not name or "\0" in name:
        return None, "does not exist"
    root = Path(os.path.normpath(folder))
    try:
        parts = Path(os.path.normpath(os.path.join(base, name))).relative_to(root).parts
    except ValueError:
        return None, "is outside the folder"
    if ".." in parts:
        return None, "is outside the folder"
    here = root
    for part in parts:
        here = here / part
        try:
            if stat.S_ISLNK(os.lstat(here).st_mode):
                return None, "does not exist"
        except OSError:
            return None, "does not exist"
    return (here, None) if here.is_file() else (None, "does not exist")


def _loaded(path, provided=None):
    """common.load(path, provided) for a file that `_read` accepted and whose defaults are closed, once its variables are
    replaced (the environment is the caller's): it raises Unreadable when it is YAML that would make the loader copy minutes of
    pairs for its merge keys. In a file that is no YAML until its variables are replaced, they may be what brings the keys, and
    the loader counts the pairs of the replaced text."""
    try:
        return common.load(path, provided=provided)
    except common.MergeError:
        raise Unreadable(path, common.MERGES) from None


def _load(path, provided=None):
    """common.load(path) for a file that is safe to hand to it: a regular file, no link, of a size the lint reads, whose
    text does not make the patterns of the seed read to the end of it for each default, nor the loader copy minutes of pairs."""
    text, why = _read(path)
    if why is None and _slow(path, text):
        why = UNCLOSED
    if why:
        raise Unreadable(path, why)
    return _loaded(path, provided)


def _reader(folder, variables, found):
    """(rendered, says, specs) for one folder of the seed: a file of it read as the seed reads it, with these variables and
    the names the engine gives; a problem of a file added to `found`, by its path under the folder; the files of a folder of
    it, as common.files lists them, in name order."""

    def rendered(path, given):
        try:
            with _with_environment(variables):
                return _load(path, given)
        except Unreadable as e:
            says(path, e.why)
            return {}

    def says(path, text):
        found.append((str(path.relative_to(folder)), text))

    def specs(*parts, suffixes=(".yaml", ".yml", ".json")):
        folders = folder.joinpath(*parts)
        if folders.is_symlink():
            says(folders, "is a link. Fix: a seed holds files, not links: copy the folder")
            return []
        return sorted(p for p in folders.iterdir() if p.suffix in suffixes and not p.name.startswith(".")) if folders.is_dir() else []

    return rendered, says, specs


def _people(folder, given, rendered, says, specs):
    """The users.yaml and groups/ of an environment's folder, checked against one another: the hrids of its groups."""
    users = set()
    if _present(folder / "users.yaml"):
        for user in rendered(folder / "users.yaml", given).get("users") or []:
            if not (user.get("source") and user.get("sourceId")):
                says(folder / "users.yaml", f"a user needs a source and a sourceId: {_brief(user)}")
            users.add(user.get("sourceId"))
    hrids = set()
    for path in specs("groups"):
        group = rendered(path, given)
        hrids.add(group.get("hrid"))
        if not (group.get("hrid") and group.get("name")):
            says(path, "a group needs a hrid and a name")
        for member in group.get("members") or []:
            if not (member.get("source") and member.get("sourceId")):
                says(path, f"a member needs a source and a sourceId: {_brief(member)}")
            elif member["sourceId"] not in users and not member.get("external"):
                says(path, f"{_brief(member['sourceId'])} is no user of users.yaml: add it there, or flag the member `external: true`")
    return hrids


def _own_findings(folder, variables, found=None):
    """[(path under the folder, what is wrong)] in seed/apim, the platform's own environment: its users.yaml and groups/,
    checked as those of a folder of seed/environments are, its categories/ (apim.category_problem, two of one name) and
    its shared-policy-groups/ (_policy_groups). Its APIs name groups by name, as an import reads them, which may be groups the platform holds already, so they are not
    checked against the folder. `found` is as for _environment_findings."""
    found = [] if found is None else found
    rendered, says, specs = _reader(folder, variables, found)
    _people(folder, None, rendered, says, specs)
    names = set()
    for path in specs("categories"):
        category = rendered(path, None)
        problem = apim.category_problem(category)
        if problem:
            says(path, problem)
            continue
        name = category["name"].casefold()
        if name in names:
            says(path, f"two categories are named {_brief(category['name'])}")
        names.add(name)
    definitions = [(rendered(path, None), path) for path in specs("apis", suffixes=(".json",))]
    for definition, path in definitions:
        _owner(definition, path, says)
    _policy_groups(None, rendered, says, specs, definitions)
    return found


def _policy_groups(given, rendered, says, specs, definitions):
    """The shared-policy-groups/ of a folder, checked as the seed checks them (apim.policy_group_problems) against its API
    exports (`definitions`, [(definition, path)])."""
    groups = [(rendered(path, given), path) for path in specs("shared-policy-groups", suffixes=(".json",))]
    for path, text in apim.policy_group_problems(groups, definitions):
        says(path, text)


def _owner(definition, path, says):
    """The primary owner an API export names, read as the seed reads it (apim.export_owner)."""
    try:
        apim.export_owner(definition, "API export")
    except common.SeedError as e:
        says(path, str(e))


def _environment_findings(folder, variables, found=None):
    """[(path under the folder, what is wrong)] in one folder of seed/environments, read as the seed reads it (its variables
    replaced, ENV_ID and ENV_NAME given): the problems the files have with one another. They are added to `found` as they
    come, so that a caller that stops on a file of a shape nobody expected keeps those that came before it."""
    found = [] if found is None else found
    id = folder.name
    rendered, says, specs = _reader(folder, variables, found)

    path = folder / "environment.yaml"
    if not _present(path):
        found.append(("environment.yaml", "missing"))
        return found
    identity = rendered(path, {"ENV_ID": id})
    if identity.get("id") != id:
        says(path, f"id is {_brief(identity.get('id'), quoted=True)}, the folder is {id!r}")
    if not identity.get("name"):
        says(path, "name is missing")
    if not re.fullmatch(r"[a-z0-9-]+", id) or id in ("default", "local"):
        says(path, "an environment is named with lowercase letters, digits and dashes, and is not `local` or the platform's own")
    given = {"ENV_ID": id, "ENV_NAME": identity.get("name") or ""}
    hrids = _people(folder, given, rendered, says, specs)
    apis, cross_ids, definitions = {}, set(), []
    for path in specs("apis", suffixes=(".json",)):
        definition = rendered(path, given)
        definitions.append((definition, path))
        _owner(definition, path, says)
        api = definition.get("api") or {}
        apis[api.get("name")] = {plan.get("name"): plan for plan in definition.get("plans") or []}
        if api.get("crossId"):
            cross_ids.add(api["crossId"])
        if "id" in api or any("id" in plan for plan in definition.get("plans") or []):
            says(path, "an API of an environment has no id and its plans none: the same feed is in many environments, and ids are global")
        for hrid in api.get("groups") or []:
            if hrid not in hrids:
                says(path, f"api.groups names {_brief(hrid)}, which is no group of the folder")
    _policy_groups(given, rendered, says, specs, definitions)
    applications = {}
    for path in specs("applications"):
        application = rendered(path, given)
        if application.get("name") in applications:
            says(path, f"two applications are named {_brief(application.get('name'))}: the seed would write each over the other on every run")
        applications[application.get("name")] = application
        for hrid in application.get("groups") or []:
            if hrid not in hrids:
                says(path, f"groups names {_brief(hrid)}, which is no group of the folder")
    for path in specs("subscriptions"):
        for sub in rendered(path, given).get("subscriptions") or []:
            where = f"{_brief(sub.get('application'))} → {_brief(sub.get('api'))} ({_brief(sub.get('plan'))})"
            plan = (apis.get(sub.get("api")) or {}).get(sub.get("plan"))
            if sub.get("application") not in applications:
                says(path, f"{where}: no such application in the folder")
            elif sub.get("api") not in apis:
                says(path, f"{where}: no such API in the folder")
            elif not plan:
                says(path, f"{where}: no such plan on that API")
            else:
                says_about_subscription(path, where, sub, plan, says)
    for path in specs("portal", "pages"):
        page = rendered(path, given)
        if page.get("file"):
            _, why = _referred(folder, path.parent, page["file"])
            if why:
                says(path, f"file {_brief(page['file'])} {why}")
    theme = folder / "portal" / "theme.yaml"
    if _present(theme):
        for what, asset in (rendered(theme, given).get("assets") or {}).items():
            image, why = _referred(folder, theme.parent, asset)
            if why:
                says(theme, f"assets.{_brief(what)} {_brief(asset)} {why}")
            elif image.stat().st_size > SMALL:
                says(theme, f"assets.{_brief(what)} {_brief(asset)} weighs more than {SMALL // 1024} KB")
    for path in specs("portal", "listings"):
        for item in rendered(path, given).get("apis") or []:
            if item.get("apiHrid") not in cross_ids:
                says(path, f"apiHrid {_brief(item.get('apiHrid'))} is the crossId of no API of the folder")
    return found


def says_about_subscription(path, where, sub, plan, says):
    """What the platform refuses of a subscription to this plan, from its file."""
    pushes = plan.get("mode") == "PUSH"
    configuration = sub.get("consumerConfiguration")
    if pushes and not configuration:
        says(path, f"{where}: a push plan needs a consumerConfiguration")
    if configuration and not pushes:
        says(path, f"{where}: only a push plan takes a consumerConfiguration")
    token = ((configuration or {}).get("entrypointConfiguration") or {}).get("auth", {}).get("token")
    if token is not None and not (isinstance(token, dict) and token.get("value")):
        says(path, f"{where}: the token of a webhook is an object, token: {{value: ...}}")
    if sub.get("pending") and plan.get("validation") != "MANUAL":
        says(path, f"{where}: a subscription stays pending only on a plan that validates by hand")
    if sub.get("pending") and sub.get("apiKey"):
        says(path, f"{where}: a pending subscription takes no apiKey")
    if plan.get("commentRequired") and not sub.get("comment"):
        says(path, f"{where}: the plan asks for a comment")
    if sub.get("apiKey") and (plan.get("security") or {}).get("type") != "API_KEY":
        says(path, f"{where}: an apiKey needs a plan with API keys")


def _mapping(value):
    """A mapping of a file as it is, or an empty one for what is written otherwise (the seed says what is wrong with it)."""
    return value if isinstance(value, dict) else {}


def studio_problems(spec):
    """What the seed or the platform refuses of a studio's file (seed/aim/studios), read as the seed reads it: its protocol
    versions (aim_proxies.protocol_versions), its primary owner, its upstream authentication, the shape of its `categories`,
    its custom `flows`, its `authorization` and its `subscriptions`: what aim_proxies.read_subscriptions refuses, then the
    plan each names, which its file holds: the `plan` of a studio made in one go, or the plan of the agents (JWT) of one
    built in steps (`access`), whose registration plan is closed."""
    if not isinstance(spec, dict):
        return []
    given = [spec[key] for key in aim_proxies.VERSION_KEYS if key in spec]
    found = [] if len(given) == 1 else [f"it gives {' or '.join(aim_proxies.VERSION_KEYS)}, one of the two"]
    if len(given) == 1 and not all(isinstance(v, str) for v in (given[0] if isinstance(given[0], list) else [given[0]])):
        found.append("a protocol version is text: quote it")
    if "primaryOwner" in spec:
        try:
            apim.owner_named(spec["primaryOwner"], "MCP studio")
        except common.SeedError as e:
            found.append(str(e))
    try:
        aim_proxies.check_upstream_auth(spec, "MCP studio")
    except common.SeedError as e:
        found.append(str(e))
    try:
        aim_proxies.check_category_keys(spec)
    except common.SeedError as e:
        found.append(str(e))
    try:
        aim_proxies.check_studio_flows(spec, "MCP studio")
    except common.SeedError as e:
        found.append(str(e))
    try:
        aim_proxies.read_authorization(spec, spec.get("name"))
    except common.SeedError as e:
        found.append(str(e))
    listed = spec.get("subscriptions")
    if listed is None:   # no `subscriptions`, or `subscriptions:` with nothing under it, which the seed reads as none
        return found
    if not isinstance(listed, list) or not all(isinstance(sub, dict) for sub in listed):
        return [*found, "subscriptions is a list of {application, plan, apiKey}"]
    for sub in listed:
        unknown = sorted(set(sub) - set(aim_proxies.SUBSCRIPTION_KEYS), key=str)
        if unknown:
            found.append(f"subscriptions: {_brief(', '.join(map(str, unknown)))} is not a key of a subscription "
                         f"({', '.join(aim_proxies.SUBSCRIPTION_KEYS)})")
        if not (isinstance(sub.get("application"), str) and sub["application"]):
            found.append("subscriptions: each names its application")
        elif "plan" in sub and not (isinstance(sub["plan"], str) and sub["plan"]):
            found.append(f"subscriptions: the plan of {_brief(sub['application'])} is the name of a plan of the studio")
        elif "apiKey" in sub and not isinstance(sub["apiKey"], str):
            found.append(f"subscriptions: the apiKey of {_brief(sub['application'])} is read as {type(sub['apiKey']).__name__}, "
                         "not as text: quote the variable in the file, '${NAME}'")
        elif "apiKey" in sub and not sub["apiKey"]:
            found.append(f"subscriptions: the apiKey of {_brief(sub['application'])} is empty")
    if found:
        return found
    if "access" in spec:
        plans = {_mapping(_mapping(spec["access"]).get("agents")).get("name"): "JWT"}
    else:
        plan = _mapping(spec.get("plan"))
        plans = {plan.get("name"): _mapping(plan.get("security")).get("type")}
    for sub in listed:
        where = f"subscriptions: {_brief(sub['application'])}"
        name = sub.get("plan", next(iter(plans)))
        if name not in plans:
            found.append(f"{where}: {_brief(name, quoted=True)} is no plan of the studio that takes subscriptions")
        elif plans[name] in ("KEYLESS", "KEY_LESS"):   # a studio's plan says KEYLESS (Agent Management), an API's KEY_LESS
            found.append(f"{where}: a keyless plan takes no subscription")
        elif sub.get("apiKey") and plans[name] != "API_KEY":
            found.append(f"{where}: an apiKey needs a plan with API keys")
    return found


# --- One playground, and a folder of them -----------------------------------------------

def _parse(path, text, matches, environment, provided):
    """(None, document) of a seed file read as the seed reads it once its variables are replaced, the names the engine
    gives (`provided`) standing for a placeholder; else (Problem, None) when it does not parse, or would take the loader
    minutes to."""
    longest = max((len(value) for value in environment.values()), default=0)
    if len(text) + len(matches) * longest > RENDERED:
        return Problem("parse", str(path), 0, f"would weigh more than {RENDERED // 1048576} MB once its variables are replaced. "
                                              "Fix: use fewer, or shorter values"), None
    try:
        with _with_environment(environment):
            return None, _loaded(path, dict.fromkeys(provided, "x"))
    except Unreadable as e:
        return Problem("read", str(path), 0, e.why), None
    except Exception as e:  # noqa: BLE001 - whatever a stranger's file makes the loader do is a finding, never a crash
        return Problem("parse", str(path), _line_of(e), "does not parse once its variables are replaced: " + _short(_flat(e))), None


def _front_matter(text):
    """The front matter of a SKILL.md, as the seeder of the skills reads it, else an empty text."""
    head = FRONT_MATTER.match(text)
    return head.group(1) if head else ""


def _lint(folder):
    """The Report of one playground."""
    environment, out = _seeded(folder)
    if environment is None:
        return Report(out, 0, 0)
    found, odd = _walk(folder / "seed")
    unread, read = set(), 0
    skills = folder / "seed" / "aim" / "skills"
    for path, why in odd:
        out.append(Problem("read", str(path), 0, why))
        unread.add(path)
    for path in found:
        text, why = _read(path)
        if why:
            out.append(Problem("read", str(path), 0, why))
            unread.add(path)
            continue
        read += 1
        if skills in path.parents:   # zipped as it is (aim_catalog.skill_files): only the front matter of its SKILL.md is loaded
            if path.name == "SKILL.md" and path.parent.parent == skills and common.merged_pairs(_front_matter(text)) > common.COPIED:
                out.append(Problem("read", str(path), 0, common.MERGES))
            continue
        matches = _variables(text)
        provided = provided_to(path, folder)
        blocked = False
        if _slow(path, text):
            out.append(Problem("read", str(path), 0, UNCLOSED))
            blocked = True
        else:
            unset = _first_uses(_uses(path, text), environment, provided)
            for name, offset in unset[:MANY]:
                out.append(Problem("variable", str(path), text.count("\n", 0, offset) + 1,
                                   f"{name} has no value: the seed service sets none. Fix: set it, with a value, in the seed "
                                   f"service's environment, or give it a default (${{{name}:-default}})."))
            if len(unset) > MANY:
                out.append(Problem("variable", str(path), 0, f"{len(unset) - MANY} more variables have no value."))
            blocked = bool(unset)
        spec = None
        if not blocked and path.suffix in (".yaml", ".yml", ".json"):
            failure, spec = _parse(path, text, matches, environment, provided)
            if failure:
                out.append(failure)
                blocked = True
        if blocked:
            unread.add(path)
        elif path.suffix in (".yaml", ".yml") and path.parent == folder / "seed" / "aim" / "studios":
            out.extend(Problem("studio", str(path), 0, _short(said)) for said in studio_problems(spec))
        elif path.suffix in (".yaml", ".yml") and path.parent == folder / "seed" / "aim" / "agents" and isinstance(spec, dict):
            try:
                aim_agents.agent_fields(spec, path.name)
            except common.SeedError as e:
                out.append(Problem("agent", str(path), 0, _short(_flat(e))))
        elif path.suffix in (".yaml", ".yml") and path.parent == folder / "seed" / "aim" / "guardrails":
            try:
                aim_guardrails.definition(spec, path.name)
            except common.SeedError as e:
                out.append(Problem("guardrail", str(path), 0, _short(_flat(e))))
    # The files of an environment agree with one another only once each of them can be read: the platform's own, then the others
    checked, environments = [(folder / "seed" / "apim", _own_findings)], folder / "seed" / "environments"
    if environments.is_dir() and not environments.is_symlink():
        checked += [(each, _environment_findings) for each in _playgrounds(environments)[0]]
    for each, findings in checked:
        if not each.is_dir() or each.is_symlink() or any(each in path.parents for path in unread):
            continue
        told = []
        try:
            findings(each, environment, told)
        except Exception as e:  # noqa: BLE001 - a stranger's file of any shape is a finding, never a crash
            told.append(("", "cannot be checked: " + f"{type(e).__name__}: {_flat(e)}"))
        out.extend(Problem("environment", str(each / relative) if relative else str(each), 0, _short(text))
                   for relative, text in told)
    return Report(sorted(out, key=lambda p: (p.path, p.line, p.check, p.message)), 1, read)


def _is_a_link(folder):
    """The problem of a folder that is given and is a link, else None. The folder the command is given is the tree of a stranger
    like the ones under it: a link there leads anywhere, and a lint that follows it reads what it was not given."""
    if os.path.islink(folder):
        return Problem("playground", str(folder), 0, "is a link. Fix: a folder is not a link: copy it")
    return None


def problems(playground_folder):
    """What is wrong in the seed of one playground, read as the seed reads it: [Problem(check, path, line, message)], by
    path and line. A folder with no compose file, no seed service or no seed folder has nothing to lint."""
    folder = Path(playground_folder)
    trouble = _is_a_link(folder)
    return [trouble] if trouble else _lint(folder).problems


def lint(folder):
    """The Report of a folder that is one playground, or a folder of them, or both: the folder is linted as a playground, and
    so is each folder under it. A compose file beside the playgrounds (a stray, or a decoy) is no reason to leave them unread.
    A folder that does not exist has nothing to lint."""
    folder = Path(folder)
    trouble = _is_a_link(folder)
    if trouble:
        return Report([trouble], 0, 0)
    found, links = _playgrounds(folder)
    own = _lint(folder)
    reports = [own] + [_lint(each) for each in found]
    if not own.playgrounds:   # the links of a folder that is a playground are the playground's own business
        reports.append(Report([Problem("playground", str(each), 0, "is a link. Fix: a playground is a folder, not a link: copy it")
                               for each in links], 0, 0))
    return Report(sorted((p for r in reports for p in r.problems), key=lambda p: (p.path, p.line, p.check, p.message)),
                  sum(r.playgrounds for r in reports), sum(r.files for r in reports))


# --- What the command prints ------------------------------------------------------------

def escape_data(text):
    """A message: `%`, CR and LF would end or change the command."""
    return str(text).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def escape_property(text):
    """A property (file, title): also `:` and `,`, which separate properties."""
    return escape_data(text).replace(":", "%3A").replace(",", "%2C")


def annotation(problem):
    """The workflow command for a problem: one line, whatever the file is named."""
    properties = [f"file={escape_property(problem.path)}"]
    if problem.line:
        properties.append(f"line={int(problem.line)}")
    properties.append(f"title={escape_property(TITLES[problem.check])}")
    return f"::error {','.join(properties)}::{escape_data(problem.message)}"


def _plain(text):
    """A text on one line that a terminal shows as it is: what cannot be printed is a question mark."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


def _named(path):
    """A path at the start of a line of text. A runner takes a line that starts with `::` or `##[` for a command of its own, and
    a path is a stranger's (a folder named `::error::x`, printed relative to where it runs): one that starts so gets `./`."""
    shown = _plain(path)
    return "./" + shown if shown.lstrip().startswith(COMMANDS) else shown


def render(found, fmt="text"):
    """The problems as text lines (path:line: message) or as GitHub annotations, one string."""
    if fmt == "github":
        return "\n".join(annotation(p) for p in found)
    return "\n".join(f"{_named(p.path)}{':' + str(p.line) if p.line else ''}: {_plain(p.message)}" for p in found)


def _in_repository(path):
    """A path as GitHub names the files of a diff: relative to the work tree that holds it (the nearest folder above it with a
    .git, a folder or the file of a linked work tree), else as it is. A workflow that checks a catalog out into a folder of its
    own prints `catalog/playgrounds/...`, and the annotation belongs on `playgrounds/...`."""
    here = Path(os.path.abspath(path))
    for parent in here.parents:
        if os.path.lexists(parent / ".git"):
            return here.relative_to(parent).as_posix()
    return str(path)


def _n(count, noun):
    return f"{count} {noun}" + ("" if count == 1 else "s")


def main(argv=None, out=None):
    """The command. `out` is where it prints (sys.stdout)."""
    parser = argparse.ArgumentParser(prog="seedlint.py", description="Lints the seed files of playgrounds, as the seeder reads them.",
                                     epilog="Exit code 0: nothing wrong, 1: problems, 2: wrong command line.")
    parser.add_argument("folders", nargs="+", type=Path, metavar="FOLDER", help="a folder of playgrounds, or one playground")
    parser.add_argument("--format", choices=("text", "github"), default="text")
    args = parser.parse_intermixed_args(argv)
    out = sys.stdout if out is None else out
    for folder in args.folders:
        if os.path.lexists(folder) and not os.path.isdir(folder):
            print(f"{folder} is not a folder", file=sys.stderr)
            return 2
    lines, found = [], []
    for folder in args.folders:
        if not os.path.isdir(folder):
            lines.append(f"No folder {folder}: nothing to lint.")
            continue
        report = lint(folder)
        found.extend(report.problems)
        read = f"{_n(report.files, 'seed file')} of {_n(report.playgrounds, 'playground')} ({folder})"
        if report.problems:
            lines.append(f"{_n(len(report.problems), 'problem')} in {read}")
        elif report.playgrounds:
            lines.append(f"All good: {read}")
        else:
            lines.append(f"Nothing to lint: no playground of {folder} has a seed.")
    shown = found[:SHOWN]
    if args.format == "github":
        shown = [problem._replace(path=_in_repository(problem.path)) for problem in shown]
    text = render(shown, args.format)
    if len(found) > len(shown):
        lines.insert(0, f"{_n(len(found) - len(shown), 'more problem')} not shown.")
    for line in ([text] if text else []) + lines:
        out.write(line.encode("utf-8", "replace").decode("utf-8") + "\n")
    return 1 if found else 0
