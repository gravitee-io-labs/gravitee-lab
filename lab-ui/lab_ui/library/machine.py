"""What this machine needs to run the lab, each need with its state and the one fix that answers it: Docker with Compose 5.0
or later, the memory Docker has, the free disk where Docker keeps its images, the ports the platform publishes, and Git 2.25
or later for the catalogs. The page asks again every few seconds while it shows them, so that a line turns right by itself
once it is fixed. A fix is a link to open, a command to copy, or, on a Mac and in WSL, Docker Desktop to start, which is run
here. When the Lab UI starts, it starts that app itself if Docker is down.

    report()        {checks: [{id, state, title, detail, actions}], ready}
    act(id)         runs a fix that runs here; CatalogError `machine_action` (400) for any other
    start_docker_background()   at the Lab UI's start, starts Docker where start_docker() says, without waiting for it

A state is ok, warn (the lab starts, with a risk), error (it does not), working (a fix is on its way) or idle (known once
Docker runs). An action is {id, label, primary} and, for a link, `href`; for a command to copy, `copy`."""

import os
import platform as host
import re
import shutil
import socket
import sys
import threading
import time
from pathlib import Path

from .. import paths
from ..catalogs import gitx
from ..catalogs.registry import CatalogError
from ..docker import compose
from . import project

DISK_MIN_GB = 15.0
DOCKER_DESKTOP_MAC = {"arm64": "https://desktop.docker.com/mac/main/arm64/Docker.dmg",
                      "x86_64": "https://desktop.docker.com/mac/main/amd64/Docker.dmg"}
DOCKER_ENGINE = "https://docs.docker.com/engine/install/"
DOCKER_DESKTOP_WINDOWS = "https://docs.docker.com/desktop/setup/install/windows-install/"
ORBSTACK = "https://orbstack.dev/download"
TROUBLESHOOTING = "https://github.com/gravitee-io-labs/gravitee-lab/blob/main/docs/troubleshooting.md"
WSL_MEMORY = f"{TROUBLESHOOTING}#windows-and-wsl-2"
# Where Docker Desktop for Windows keeps its commands, seen from WSL, when the PATH that Windows gives WSL does not name them
DESKTOP_WINDOWS_BIN = "/mnt/c/Program Files/Docker/Docker/resources/bin"
# What Docker Desktop's WSL integration links in a distribution it serves: a link left without its target is a distribution it
# served and lost, which it does each time the distribution restarts, until Docker Desktop restarts
DESKTOP_LINK = "/usr/bin/docker"
WINDOWS_DISK = "/mnt/c"
# A line of `netstat -ano -p TCP` for a port listened on, on the loopback or on every address of Windows
WINDOWS_LISTENING = re.compile(r"^\s*TCP\s+(?:127\.0\.0\.1|0\.0\.0\.0):(\d+)\s+0\.0\.0\.0:0\s", re.MULTILINE)
# A lab folder on a disk of Windows, seen from WSL: the containers read it slowly, and it does not keep the permissions of
# the certificates and the .env
WINDOWS_DRIVE = re.compile(r"^/mnt/[a-z]/")
# Where Homebrew puts Compose on Apple silicon: Docker does not look there until the plugin is linked where it does
BREW_COMPOSE = "/opt/homebrew/lib/docker/cli-plugins/docker-compose"
LINK_COMPOSE = f"mkdir -p ~/.docker/cli-plugins && ln -sfn {BREW_COMPOSE} ~/.docker/cli-plugins/docker-compose"
# Folders a sync client watches, by how the folder it keeps begins and the name people know: the containers write into the lab's
# folder, and a sync client can lock or rewrite what they write. On a Mac they are under Library/CloudStorage ("GoogleDrive-me@x",
# "OneDrive-Contoso", "Box-Box"), iCloud's is Library/Mobile Documents; older ones are in the home ("Google Drive",
# "OneDrive - Contoso", "Dropbox (Acme)"). Box's "Box" is a common word: it counts only where a sync client puts it.
SYNCED = (("Mobile Documents", "iCloud Drive"), ("GoogleDrive", "Google Drive"), ("Google Drive", "Google Drive"),
          ("OneDrive", "OneDrive"), ("Dropbox", "Dropbox"))
CLONE = "git clone https://github.com/gravitee-io-labs/gravitee-lab.git ~/gravitee-lab"
FRESH = 3   # seconds a report is reused: the page asks every few seconds, and so may two tabs
LOW_MEMORY = 7.5 * 2 ** 30   # under 8 GB, Docker struggles once add-ons run with the platform

_lock = threading.Lock()
_last = {"at": 0.0, "report": None}
_asked = {}   # a fix that takes a while, by check id: when it was asked
_agents = {}   # what an agent is given in WSL, by the lab's folder


def system():
    """mac, wsl, linux or other"""
    if sys.platform == "darwin":
        return "mac"
    if sys.platform.startswith("linux"):
        return "wsl" if "microsoft" in host.uname().release.lower() else "linux"
    return "other"


def _action(id_, label, primary=False, **more):
    return {"id": id_, "label": label, "primary": primary, **more}


def _check(id_, state, title, detail, actions=()):
    return {"id": id_, "state": state, "title": title, "detail": detail, "actions": list(actions)}


def _version(text):
    numbers = re.findall(r"\d+", text or "")
    return tuple(int(n) for n in numbers[:3]) if numbers else None


def _dotted(version):
    return ".".join(str(n) for n in version)


def _waiting(what, seconds=120):
    at = _asked.get(what)
    return at is not None and time.monotonic() - at < seconds


def bundle(name):
    """The path of an app of a Mac, by the name of its bundle, where apps are installed for everyone or for the person; None
    without one. The path, not the name: an app just copied into Applications is not known by its name to `open -a` yet."""
    for place in (Path("/Applications"), Path.home() / "Applications"):
        if (place / name).is_dir():
            return str(place / name)
    return None


def docker_app():
    """The app that runs Docker on a Mac, by its path and the name people know; None elsewhere or without one"""
    if system() != "mac":
        return None
    for name, said in (("Docker.app", "Docker Desktop"), ("OrbStack.app", "OrbStack")):
        found = bundle(name)
        if found:
            return found, said
    return None


def _opening(app):
    """Whether the app that runs Docker is open (its first start asks for its license and a password, which takes as long
    as the person does), or was asked to open a moment ago"""
    return _waiting("docker") or compose.run(["pgrep", "-f", f"{app[0]}/Contents/MacOS/"], timeout=5)[0] == 0


def desktop_cli():
    """In WSL, the docker.exe of Docker Desktop for Windows, through which the Lab asks its state, starts it and reconnects
    it: on the PATH that Windows gives WSL, else where it installs; None elsewhere or without one"""
    if system() != "wsl":
        return None
    folders = [folder for folder in os.environ.get("PATH", "").split(os.pathsep) if folder.startswith("/mnt/")]
    for folder in folders + [DESKTOP_WINDOWS_BIN]:
        if (Path(folder) / "docker.exe").is_file():
            return str(Path(folder) / "docker.exe")
    return None


def _windows_docker():
    # Without WSL integration, the docker on PATH is Docker Desktop's Windows command rather than the distribution's.
    return system() == "wsl" and (shutil.which("docker") or "").startswith("/mnt/")


def _desktop_status(cli):
    rc, out, _ = compose.run([cli, "desktop", "status"], timeout=15)
    found = re.search(r"^Status\s+(\w+)", out, re.MULTILINE) if rc == 0 else None
    return found.group(1).lower() if found else None


def _desktop(title):
    """The Docker row in WSL when Docker does not answer in it: Docker Desktop for Windows not installed, not running,
    starting, connecting (its link serves the distribution and its daemon has not answered yet), or running without this
    distribution, which it lost (its link is left without its target) or was never told to serve"""
    cli = desktop_cli()
    if not cli:
        return _check("docker", "error", title, "Docker is not installed", _install_docker())
    distro = os.environ.get("WSL_DISTRO_NAME") or "this distribution"
    status = _desktop_status(cli)
    if status != "running":
        if _waiting("docker") or status == "starting":
            return _check("docker", "working", title, "Docker Desktop is starting")
        return _check("docker", "error", title, "Docker Desktop is not running",
                      [_action("start-desktop", "Start Docker Desktop", True)])
    if _waiting("docker", 60) or os.path.islink(DESKTOP_LINK) and os.path.exists(DESKTOP_LINK):
        return _check("docker", "working", title, f"Docker Desktop is connecting to {distro}")
    if os.path.islink(DESKTOP_LINK):   # a restart serves it again, and stops what runs: said first
        rc, out, _ = compose.run([cli, "ps", "-q"], timeout=15)
        running = len(out.split()) if rc == 0 else 0
        said = f": Reconnect restarts it, which stops the {running} containers that run" if running else ""
        return _check("docker", "error", title, f"Docker Desktop lost {distro}{said}",
                      [_action("reconnect-desktop", "Reconnect", True)])
    return _check("docker", "error", title,
                  f"Docker Desktop does not serve {distro}: turn it on in Settings > Resources > WSL integration",
                  [_action("open-desktop", "Open Docker Desktop", True)])


def _info():
    """What Docker says of itself (compose.docker_info), or None when it does not answer"""
    try:
        return compose.docker_info()
    except compose.ComposeError:
        return None


def _install_docker():
    if system() == "mac":
        machine = "arm64" if host.machine() == "arm64" else "x86_64"
        return [_action("download-docker", "Download Docker Desktop", True, href=DOCKER_DESKTOP_MAC[machine]),
                _action("get-orbstack", "Get OrbStack", href=ORBSTACK)]
    if system() == "wsl":
        return [_action("docker-windows", "Install Docker Desktop", True, href=DOCKER_DESKTOP_WINDOWS)]
    return [_action("docker-engine", "Install Docker Engine", True, href=DOCKER_ENGINE)]


def _docker():
    """The Docker row, and what Docker says of itself when it answers"""
    title = "Docker"
    if _windows_docker() or compose.run(["docker", "--version"], timeout=10)[0] == 127:
        if system() == "wsl":
            return _desktop(title), None
        app = docker_app()
        if app:
            if _opening(app):
                return _check("docker", "working", title, f"{app[1]} is starting"), None
            return _check("docker", "error", title, f"{app[1]} is installed and has not been started yet",
                          [_action("open-docker", f"Open {app[1]}", True)]), None
        return _check("docker", "error", title, "Docker is not installed", _install_docker()), None
    info = _info()
    if info is None and desktop_cli():
        return _desktop(title), None
    if info is None:
        app = docker_app()
        name = app[1] if app else "Docker"
        if app and _opening(app):
            return _check("docker", "working", title, f"{name} is starting"), None
        if app:
            actions = [_action("open-docker", f"Open {name}", True)]
        elif system() in ("linux", "wsl"):   # in WSL without Docker Desktop, Docker Engine runs in the distribution
            actions = [_action("start-docker", "Copy the command", True, copy="sudo systemctl start docker")]
        else:
            actions = []
        return _check("docker", "error", title, f"{name} is not running", actions), None
    try:
        text = compose.compose_version()
    except compose.ComposeError:
        text = ""
    found = _version(text)
    engine = ("Docker Desktop" if "Docker Desktop" in (info["os"] or "") else "OrbStack" if info["os"] == "OrbStack"
              else "Docker Engine")
    if found is None and Path(BREW_COMPOSE).is_file():
        return _check("docker", "error", title, "Compose is installed, and Docker does not find it",
                      [_action("link-compose", "Copy the command", True, copy=LINK_COMPOSE)]), info
    if found is None or compose.too_old(text):
        app = docker_app()
        said = f"Compose {_dotted(found)} is too old" if found else "Compose is missing"
        actions = [_action("open-docker", f"Open {app[1]}", True)] if app else \
            [_action("docker-engine", "Update Docker", True, href=DOCKER_ENGINE)]
        return _check("docker", "error", title, f"{said}: update {engine} to get Compose 5.0 or later", actions), info
    return _check("docker", "ok", title, f"{engine} {info['engine']}, Compose {_dotted(found)}"), info


def _memory(info):
    title = "Memory for Docker"
    if not info or not info["memory"]:
        return _check("memory", "idle", title, "Known once Docker runs")
    shown = f"{info['memory'] / 2 ** 30:.0f} GB"
    if info["memory"] >= LOW_MEMORY:
        return _check("memory", "ok", title, shown)
    app = docker_app()
    if app:
        return _check("memory", "warn", title, f"{shown}: give it 8 GB in the settings of {app[1]}",
                      [_action("open-docker", f"Open {app[1]}")])
    if system() == "wsl":
        return _check("memory", "warn", title, f"{shown}: give WSL 8 GB in .wslconfig",
                      [_action("wsl-memory", "How to", href=WSL_MEMORY)])
    return _check("memory", "warn", title, f"{shown}: the platform needs 8 GB")


def _disk(info):
    """Free space where Docker keeps its images: its own folder on Linux, the home disk on a Mac, where its disk image is, and
    in WSL the disk of Windows, where the disks of WSL and of Docker Desktop are (the free space of the distribution's own
    disk says nothing: it grows as it is written)"""
    title = "Disk space"
    if info and system() == "linux" and info.get("root"):
        where = Path(info["root"])
    elif system() == "wsl" and Path(WINDOWS_DISK).is_dir():
        where = Path(WINDOWS_DISK)
    else:
        where = Path.home()
    try:
        free = shutil.disk_usage(where).free / 1e9
    except OSError:
        return _check("disk", "idle", title, "Unknown")
    if free >= DISK_MIN_GB:
        return _check("disk", "ok", title, f"{free:.0f} GB free")
    return _check("disk", "warn", title, f"{free:.0f} GB free: the first start downloads about 15 GB")


def core_ports():
    """The ports of this machine that the platform publishes: {port: the name of its service}"""
    try:
        services = project.load()["services"]
    except Exception:  # noqa: BLE001 - a core that does not load has its own notice
        return {}
    ports = {}
    for name, service in services.items():
        if (service.get("owner") or {}).get("kind") != "platform":
            continue
        for port in service.get("ports") or []:
            if str(port).isdigit():
                ports[int(port)] = service.get("label") or name
    return ports


def _lab_ports():
    """The ports the lab's own containers hold now. Raises ComposeError while Docker does not list them (it fails, or
    does not answer in time): none would read as all of them another program's."""
    rc, out, _ = compose.run(["docker", "ps", "--filter", f"label=com.docker.compose.project={compose.project_name()}",
                              "--format", "{{.Ports}}"], timeout=10)
    if rc != 0:
        raise compose.ComposeError("Docker did not list the lab's containers")
    return {int(p) for p in re.findall(r":(\d+)->", out)}


def _taken(port):
    """Whether another program listens on this port of 127.0.0.1, on that address or on every address: it answers. A bind
    would pass beside one that listens on every address on a Mac, whose SO_REUSEADDR allows that."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _windows_ports():
    """In WSL, the TCP ports that a program of Windows listens on, on the loopback or on every address: Docker Desktop
    publishes the containers' ports there, where the distribution does not see them. Read from netstat, whose lines are
    the same in every language of Windows but their headings: a listening line has the remote address 0.0.0.0:0."""
    if system() != "wsl":
        return set()
    rc, out, _ = compose.run(["netstat.exe", "-ano", "-p", "TCP"], timeout=10)
    return {int(port) for port in WINDOWS_LISTENING.findall(out)} if rc == 0 else set()


def held(ports):
    """The ports among these that another program uses on this machine, sorted: not those the lab's own containers
    publish (_lab_ports), and in WSL those Windows listens on too, where Docker Desktop publishes the containers' ports.
    None while the lab's own cannot be told, its core file not loading or Docker not listing its containers: they would
    read as another program's, and an empty list would say that none is."""
    if not ports:
        return []
    try:
        ours = _lab_ports()
    except compose.ComposeError:
        return None
    windows = _windows_ports()
    return sorted(port for port in ports if port not in ours and (port in windows or _taken(port)))


def _ports(info):
    title = "Ports"
    if not info:
        return _check("ports", "idle", title, "Known once Docker runs")
    ports = core_ports()
    if not ports:
        return _check("ports", "idle", title, "Known once the platform's file loads")
    busy = held(ports)
    if busy is None:
        return _check("ports", "idle", title, "Known once Docker lists the lab's containers")
    if not busy:
        return _check("ports", "ok", title, f"No other program uses the {len(ports)} ports of the platform")
    named = ", ".join(f"{port} ({ports[port]})" for port in busy[:4]) + (" and more" if len(busy) > 4 else "")
    verb = "is" if len(busy) == 1 else "are"
    return _check("ports", "warn", title, f"{named} {verb} used by another program: stop it before the platform starts")


def _folder():
    """The lab's folder, a line only when a sync client watches it or, in WSL, when it is on a disk of Windows: one more line
    to read is one too many otherwise"""
    if system() == "wsl" and WINDOWS_DRIVE.match(paths.ROOT.resolve().as_posix()):
        return _check("folder", "warn", "Lab folder", "On a disk of Windows, which the containers read slowly",
                      [_action("clone-outside", "Copy the command", True, copy=CLONE)])
    parts = paths.ROOT.resolve().parts
    for at, part in enumerate(parts):
        name = next((name for start, name in SYNCED if part.startswith(start)), None)
        if not name and (part == "Box" or part.startswith("Box-")) and at and parts[at - 1] in ("CloudStorage", Path.home().name):
            name = "Box"
        if name:
            return _check("folder", "warn", "Lab folder", f"In {name}, whose sync can lock the files the containers write",
                          [_action("clone-outside", "Copy the command", True, copy=CLONE)])
    return None


def _git():
    title = "Git"
    version = gitx.version()   # None without git, or with only the macOS shim and no Command Line Tools (never run then)
    if version and version < gitx.MINIMUM:
        # No command to copy: the Git a distribution's own packages install is the one already there
        return _check("git", "error", title,
                      f"Git {_dotted(version)} is too old: the catalogs need Git {_dotted(gitx.MINIMUM)} or later")
    if version:
        return _check("git", "ok", title, f"Git {_dotted(version)}")
    if system() == "mac":
        if _waiting("git", 3600):
            return _check("git", "working", title, "Installing Apple's Command Line Tools: follow the window macOS opened")
        return _check("git", "error", title, "Git is missing: the catalogs cannot be downloaded",
                      [_action("install-clt", "Install", True)])
    return _check("git", "error", title, "Git is missing: the catalogs cannot be downloaded",
                  [_action("install-git", "Copy the command", True, copy="sudo apt install git")])


def report(fresh=False):
    """Every check, the newest within FRESH seconds. `fresh` (the window back to the front, a fix run here) asks Docker
    again what the state keeps of it (compose.docker_info, compose_version)."""
    with _lock:
        if not fresh and _last["report"] and time.monotonic() - _last["at"] < FRESH:
            return _last["report"]
    if fresh:
        compose.CACHE.drop("docker:")
    docker, info = _docker()
    checks = [docker, _memory(info), _disk(info), _ports(info), _git(), _folder()]
    checks = [check for check in checks if check]
    result = {"checks": checks, "ready": all(c["state"] in ("ok", "warn", "idle") for c in checks)}
    with _lock:
        _last.update(at=time.monotonic(), report=result)
    return result


# What each fix of Docker Desktop asks its command, in WSL: a restart serves again the distributions it lost. Open runs
# the app, two folders above its command, which shows the window of the one that runs
DESKTOP_ACTIONS = {"start-desktop": ("start", "--detach"), "reconnect-desktop": ("restart", "--detach"), "open-desktop": ()}
DESKTOP_APP = "Docker Desktop.exe"


def _docker_action(action, cli, app):
    if action == "open-docker":
        command, timeout, failure = ["open", app[0]], 20, "The app did not open"
    else:
        command = [str(Path(cli).parents[2] / DESKTOP_APP)] if action == "open-desktop" else \
            [cli, "desktop", *DESKTOP_ACTIONS[action]]
        timeout, failure = 30, "Docker Desktop did not answer"
    rc, _, err = compose.run(command, timeout=timeout)
    if rc != 0:
        raise CatalogError("machine_action", err.strip() or failure, 400)
    if action != "open-desktop":
        _asked["docker"] = time.monotonic()


def _engine_of_wsl():
    # Docker Engine installed in the distribution: its docker is a file of its own, where Docker Desktop's is a link
    found = shutil.which("docker") or ""
    return system() == "wsl" and bool(found) and not found.startswith("/mnt/") and not os.path.islink(found)


def start_docker():
    """At start, open the app that runs Docker on a Mac, or start Docker Desktop for WSL, when it is down. Docker named
    by DOCKER_HOST, DOCKER_CONTEXT or another context, and an engine of the distribution, are the person's to start."""
    app, cli = docker_app(), desktop_cli()
    if not (app or cli) or os.environ.get("DOCKER_HOST") or os.environ.get("DOCKER_CONTEXT") or _engine_of_wsl():
        return
    if not _windows_docker():
        try:
            compose.docker_info()
            return
        except compose.ComposeError as error:
            if "permission denied" in str(error).lower():
                return
        rc, context, _ = compose.run(["docker", "context", "show"], timeout=5)
        local = "orbstack" if app and app[1] == "OrbStack" else "desktop-linux"
        # A missing CLI is normal before the app's first run. Other contexts may name a different engine.
        if rc != 127 and (rc != 0 or context.strip() not in ("default", local)):
            return
    if app and not _opening(app):
        _docker_action("open-docker", cli, app)
    elif cli and not _waiting("docker") and _desktop_status(cli) == "stopped":
        _docker_action("start-desktop", cli, app)


def start_docker_background():
    """Let the UI serve its machine checks while Docker is starting."""
    def start():
        try:
            start_docker()
        except CatalogError as error:
            print(f"Gravitee Lab UI: could not start Docker ({error})", file=sys.stderr)

    threading.Thread(target=start, name="lab-start-docker", daemon=True).start()


def act(action):
    """Runs a fix that runs on this machine: open the app that runs Docker, start or reconnect Docker Desktop from WSL, or
    Apple's installer of Git"""
    cli, app = desktop_cli(), docker_app()
    if (action == "open-docker" and app) or (action in DESKTOP_ACTIONS and cli):
        _docker_action(action, cli, app)
    elif action == "install-clt" and system() == "mac":
        _asked["git"] = time.monotonic()
        compose.run(["/usr/bin/xcode-select", "--install"], timeout=20)
    else:
        raise CatalogError("machine_action", f"{action} is not a fix this machine runs", 400)
    with _lock:
        _last["report"] = None
    return report(fresh=True)


def agent():
    """What an AI agent is given to work on the lab: the folder to open, and how it runs the lab's commands. In WSL the agents
    are apps of Windows (the Claude app, Codex, Cursor): they open the folder by its Windows path and run the commands in
    the distribution through wsl.exe, as Windows has no make or Python and its git refuses a folder of WSL. Elsewhere the
    folder alone."""
    root = str(paths.ROOT)
    if system() != "wsl":
        return {"folder": root, "note": ""}
    if root not in _agents:   # the state asks every few seconds, and the answer stays while the Lab UI runs
        rc, out, _ = compose.run(["wslpath", "-w", root], timeout=10)
        distro = os.environ.get("WSL_DISTRO_NAME") or "Ubuntu"
        cd = f'"{root}"' if " " in root else root   # double quotes, which PowerShell, cmd and Git Bash all read as quotes
        _agents[root] = {"folder": out.strip() if rc == 0 and out.strip() else root,
                         "note": f"The lab runs in WSL: run its commands (make, git, python3) in {distro}, as "
                                 f"wsl.exe -d {distro} --cd {cd} -- followed by the command."}
    return _agents[root]
