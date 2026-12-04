"""The Gravitee releases newer than the defaults of the core: the core follows Gravitee's releases as soon as they are out
(docs/maintaining.md), so that a first start runs the latest one and the Dashboard shows no update. The defaults of the
other images, the databases, are reviewed by hand: the header of .github/workflows/ci.yml lists them.

    python3 -I .github/scripts/gravitee_versions.py [--github-output]

A default is a `${NAME_VERSION:-X.Y.Z}` of an image of Gravitee (`${NAME_REGISTRY:-graviteeio}/repository`) in
docker-compose.yml, written alone or as the default of another variable with a suffix (the gateway's
`${APIM_GATEWAY_VERSION:-${APIM_VERSION:-X.Y.Z}-debian}`); the newest is the highest X.Y.Z that every image of that variable
has on Docker Hub, with its suffix, among the tags the Images page reads there and as it offers them (`lab_ui.docker.images`):
Gravitee publishes the images of a release one after the other, and a default that one of them lacks does not start. Prints a line for each default with a newer release,
nothing when there is none. With --github-output it also writes them as `body` to the file GITHUB_OUTPUT names, for the next
step to put in an issue."""

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "lab-ui") not in sys.path:   # python3 -I puts no folder of the repository on the path
    sys.path.insert(0, str(ROOT / "lab-ui"))

from lab_ui.docker import images   # noqa: E402

IMAGE = re.compile(r"image:\s*\$\{(?:\w+_REGISTRY:-\$\{)?\w+_REGISTRY:-graviteeio\}\}?/([\w.-]+)"
                   r":\$\{(?:\w+_VERSION:-\$\{)?(\w+_VERSION):-(\d+\.\d+\.\d+)\}([\w.-]*)")
RELEASE = re.compile(r"\d+\.\d+\.\d+")


def defaults(text):
    """{version variable: (its default, [(repository, suffix)] of the images that run it, in the file's order)} of a compose
    file."""
    found = {}
    for repository, variable, version, suffix in IMAGE.findall(text):
        found.setdefault(variable, (version, []))[1].append((repository, suffix))
    return found


def number(version):
    return tuple(int(part) for part in version.split("."))


def newest(tags):
    """The highest release (X.Y.Z, nothing after it) among tag names; None for none."""
    return max((tag for tag in tags if RELEASE.fullmatch(tag)), key=number, default=None)


def tags(repositories):
    """The versions that every one of these repositories of graviteeio has on Docker Hub, each with its suffix: a release is
    among the last 300 tags pushed of each."""
    return [tag["name"] for tag in images.shared([images.unwrapped(images._hub_tags(f"graviteeio/{name}"), after=suffix)
                                                  for name, suffix in repositories])]


def newer(found, read=tags):
    """[(variable, default, newest)] of the defaults that a newer release passes."""
    lines = []
    for variable, (version, repositories) in sorted(found.items()):
        latest = newest(read(repositories))
        if latest and number(latest) > number(version):
            lines.append((variable, version, latest))
    return lines


def main(argv):
    lines = [f"- `{variable}`: {version} → {latest}"
             for variable, version, latest in newer(defaults((ROOT / "docker-compose.yml").read_text(encoding="utf-8")))]
    print("\n".join(lines))
    if "--github-output" in argv:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write("body<<EOF\n" + "\n".join(lines) + "\nEOF\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
