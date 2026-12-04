"""What the Makefile says when something is missing or wrong, and what its helpers do, run in a scratch folder with
`docker` and `python` programs that are fakes: no real Docker or Python environment is touched."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# `docker info` fails the way FAKE_DAEMON says; Compose is version 5.6.0. Every call is logged, to FAKE_DOCKER_LOG.
DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_DOCKER_LOG"
echo "${COMPOSE_FILE-unset} $*" >> "$FAKE_DOCKER_LOG.files"
echo "${COMPOSE_PATH_SEPARATOR-unset}|${COMPOSE_REMOVE_ORPHANS-unset}|${COMPOSE_ENV_FILES-unset}|${COMPOSE_DISABLE_ENV_FILE-unset} $*" \
    >> "$FAKE_DOCKER_LOG.shell"
[ "$1 $2" = "compose version" ] && { echo 5.6.0; exit; }
# The project's name, as Compose answers it for the core: FAKE_NAME, gravitee when it is unset; set empty, Compose refuses
[ "$1 $2 $3 $4" = "compose -f docker-compose.yml config" ] && { [ -n "${FAKE_NAME-gravitee}" ] || exit 1; echo "name: ${FAKE_NAME-gravitee}"; exit; }
if [ "$1" = info ]; then
    case "$FAKE_DAEMON" in
    denied) echo "permission denied while trying to connect to the docker API at unix:///var/run/docker.sock" >&2
        exit 1;;
    down) echo "failed to connect to the docker API at unix:///x.sock: no such file or directory" >&2; exit 1;;
    esac
fi
exit 0
"""

# A Python that says its version and whether it is 3.10, and that makes a venv of itself
PYTHON = """#!/bin/sh
case "$1" in
-V) echo "Python {version}";;
-c) exit {too_old};;
-m) [ "$2" != venv ] || {{ mkdir -p "$3/bin" && cp "$0" "$3/bin/python"; }};;
esac
"""


@unittest.skipUnless(shutil.which("make"), "make is not installed")
class MakefileTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.folder, True)
        shutil.copy(ROOT / "Makefile", self.folder)
        (self.folder / "docker-compose.yml").write_text("name: gravitee\n")
        self.bin = self.folder / "bin"
        self.bin.mkdir()
        self.log = self.folder / "docker-calls.txt"
        self.program("docker", DOCKER)

    def program(self, name, text):
        path = self.bin / name
        path.write_text(text)
        path.chmod(0o755)
        return path

    def make(self, *arguments, answer="", **environment):
        """(exit code, what it printed) of make with these arguments, in the scratch folder, `answer` typed. The environment
        is the caller's without what would change the Makefile's behavior, or make's own words when this runs from make."""
        env = {name: value for name, value in os.environ.items()
               if name not in ("PYTHON", "PYTHON3", "COMPOSE_FILE", "MAKEFLAGS", "MFLAGS", "MAKELEVEL", "NO_COLOR")}
        env.update(PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}", FAKE_DOCKER_LOG=str(self.log), **environment)
        done = subprocess.run(["make", *arguments], cwd=self.folder, env=env, capture_output=True, text=True, input=answer)
        return done.returncode, done.stdout + done.stderr

    # make help

    def test_help_lists_each_target_in_its_section_also_one_with_a_digit_in_its_name(self):
        lines = self.make("help")[1].splitlines()
        rows = {line.split()[0]: at for at, line in enumerate(lines) if line.strip()}
        self.assertLess(lines.index("Run the lab"), rows["init"])
        self.assertLess(rows["init"], lines.index("Work on the lab"))
        self.assertLess(lines.index("Work on the lab"), rows["e2e"])
        self.assertIn("(ID=KIND:NAME, TESTED=0)", lines[rows["e2e"]])

    # make e2e: it names the item it starts, before it asks anything of Docker's server

    def test_e2e_without_an_item_says_what_to_give_and_stops_before_starting_anything(self):
        self.program("python3", "#!/bin/sh\nexit 0\n")
        code, out = self.make("e2e", "-o", "docker-up", "-o", "init", PYTHON="python3")
        self.assertEqual(2, code)
        self.assertIn("Name the item: make e2e ID=KIND:NAME", out)

    # make init: what a fresh clone lacks

    def test_init_in_a_clone_makes_what_the_lab_needs(self):
        shutil.copy(ROOT / ".env.example", self.folder)
        (self.folder / "certs" / "mtls").mkdir(parents=True)
        (self.folder / "certs" / "mtls" / "server.p12").write_text("")   # the demo certificates are made already
        self.program("python3", "#!/bin/sh\nexit 0\n")
        self.program("openssl", "#!/bin/sh\nexit 0\n")
        code, out = self.make("init", PYTHON="python3")
        self.assertEqual((0, "Created .env from .env.example\n"), (code, out))
        env = (self.folder / ".env").read_text()
        self.assertIn("COMPOSE_FILE=docker-compose.yml:.lab/on.yml", env)
        self.assertEqual(0o600, (self.folder / ".env").stat().st_mode & 0o777)
        self.assertTrue((self.folder / ".lab" / "on.yml").is_file())
        self.assertEqual(["am", "apim"], sorted(path.name for path in (self.folder / "plugins").iterdir()))
        self.assertEqual((0, ""), self.make("init", PYTHON="python3"))

    def test_explain_says_more_about_the_code_a_check_names_as_its_verdict_says(self):
        code, out = self.make("-n", "explain", "CODE=ST05")
        self.assertEqual(0, code, out)
        self.assertIn("lab-ui/catalog.py explain ST05", out)

    def test_update_pulls_fast_forward_only_and_then_downloads_the_catalogs(self):
        code, out = self.make("-n", "update")
        self.assertEqual(0, code, out)
        self.assertLess(out.index("git pull --ff-only"), out.index("catalogs"))

    def test_down_removes_the_containers_with_their_anonymous_volumes_as_remove_containers_does(self):
        # The page's Remove containers runs `rm --stop --force -v` then `down` (stack.py): a `down` alone leaves the
        # anonymous volumes, which nothing reaches once the containers are gone, not even make reset
        code, out = self.make("down")
        self.assertEqual(0, code, out)
        calls = [call for call in self.log.read_text().splitlines() if call.startswith("compose -p")]
        self.assertEqual(calls, ["compose -p gravitee rm --stop --force -v", "compose -p gravitee down"])

    def test_reset_empties_what_seeds_recorded_and_writes_nothing_through_a_link_a_container_left(self):
        playgrounds = self.folder / ".lab" / "catalogs" / "x" / "playgrounds"
        outside = self.folder / "outside.txt"
        outside.write_text("keep")
        for name in ("linked", "folder", "plain"):
            (playgrounds / name).mkdir(parents=True)
        (playgrounds / "linked" / ".state").mkdir()
        (playgrounds / "linked" / ".state" / "created.json").symlink_to(outside)
        (playgrounds / "folder" / ".state").symlink_to(self.folder)   # its created.json is outside.txt's neighbor
        (self.folder / "created.json").write_text("keep")
        (playgrounds / "plain" / ".state").mkdir()
        (playgrounds / "plain" / ".state" / "created.json").write_text('[{"x": 1}]')
        self.assertNotEqual(0, self.make("reset", answer="no\n")[0])
        self.assertNotIn("down -v", self.log.read_text() if self.log.exists() else "")
        code, out = self.make("reset", answer="yes\n")
        self.assertEqual(0, code, out)
        self.assertIn("compose -p gravitee down -v", self.log.read_text().splitlines())
        self.assertEqual("[]\n", (playgrounds / "plain" / ".state" / "created.json").read_text())
        self.assertEqual("keep", outside.read_text())
        self.assertEqual("keep", (self.folder / "created.json").read_text())

    def test_a_target_by_project_name_names_no_file(self):
        # From Compose 5.8.1, a COMPOSE_FILE that is set names files to read even with -p, and one that is unset is taken
        # from .env: stop and down give it empty, so that they reach what was turned off since, as before
        for target in ("stop", "down"):
            with self.subTest(target=target):
                code, out = self.make(target)
                self.assertEqual(0, code, out)
        files = Path(f"{self.log}.files").read_text().splitlines()
        by_name = [line for line in files if "compose -p" in line]
        self.assertEqual(len(by_name), 3)
        self.assertTrue(all(line.startswith(" compose -p gravitee ") for line in by_name), by_name)

    def test_the_project_is_the_name_compose_gives(self):
        # A COMPOSE_PROJECT_NAME of the shell or .env names the project of the targets without -p: stop names the same
        self.assertEqual(0, self.make("stop", FAKE_NAME="lab2")[0])
        self.assertIn("compose -p lab2 stop", self.log.read_text().splitlines())
        # Compose cannot read it (a .env it refuses, a name it finds invalid): nothing is stopped, no name is guessed
        self.log.write_text("")
        code, out = self.make("stop", FAKE_NAME="")
        self.assertNotEqual(0, code)
        self.assertIn("Compose cannot read the project's name", out)
        self.assertNotIn("compose -p", self.log.read_text())

    def test_compose_reads_the_lab_s_env_with_its_separator_and_removes_no_orphan_unasked(self):
        # As the Lab UI's commands, whatever the shell says
        shell = {"COMPOSE_PATH_SEPARATOR": ";", "COMPOSE_REMOVE_ORPHANS": "true", "COMPOSE_ENV_FILES": ".env.other",
                 "COMPOSE_DISABLE_ENV_FILE": "true"}
        self.assertEqual(0, self.make("stop", **shell)[0])
        # The commands of the recipes (make 3.81 gives no exported variable to $(shell), where the project's name is
        # asked with -f and nothing is removed)
        logged = Path(f"{self.log}.shell").read_text().splitlines()
        calls = [call for call in logged if " compose -p " in call]
        self.assertTrue(calls)
        for call in calls:
            self.assertTrue(call.startswith(":|false|unset|unset "), call)
        # The project's name is asked with the lab's .env too (-f names the file, and nothing is removed)
        asked = [call for call in logged if " compose -f docker-compose.yml config " in call]
        self.assertTrue(asked)
        for call in asked:
            self.assertIn("|unset|unset compose -f", call)

    # docker is running, or is not

    def test_what_is_said_of_a_docker_that_does_not_answer(self):
        for daemon, said, not_said in (("", "", "Docker"), ("down", "Docker is not running", "docker group"),
                                       ("denied", "permission denied while trying to connect", "Docker is not running"),
                                       ("denied", "add yourself to the docker group", "Docker is not running")):
            with self.subTest(daemon=daemon, said=said):
                code, out = self.make("docker-running", FAKE_DAEMON=daemon)
                self.assertEqual(code != 0, bool(daemon))
                self.assertIn(said, out)
                self.assertNotIn(not_said, out)

    # make setup

    def interpreter(self, version, too_old):
        return str(self.program(f"python-{version}", PYTHON.format(version=version, too_old=1 if too_old else 0)))

    def test_setup_with_a_python_too_old_makes_no_venv(self):
        code, out = self.make("setup", PYTHON3=self.interpreter("3.9.6", too_old=True))
        self.assertNotEqual(0, code)
        self.assertFalse((self.folder / ".venv").exists())
        self.assertIn("is: Python 3.9.6", out)
        self.assertIn("PYTHON3=python3.12 make setup", out)

    def test_setup_leaves_a_venv_that_was_there(self):
        (self.folder / ".venv" / "bin").mkdir(parents=True)
        shutil.copy(self.interpreter("3.9.6", too_old=True), self.folder / ".venv" / "bin" / "python")
        code, out = self.make("setup", PYTHON3=self.interpreter("3.12.1", too_old=False))
        self.assertNotEqual(0, code)
        self.assertTrue((self.folder / ".venv" / "bin" / "python").exists())
        self.assertIn(".venv/bin/python is: Python 3.9.6", out)

    def test_setup_with_a_python_that_cannot_make_a_venv_leaves_nothing(self):
        broken = self.program("python-broken", '#!/bin/sh\n[ "$1" = -c ] && exit 0\nmkdir -p "$3"; exit 1\n')
        code, out = self.make("setup", PYTHON3=str(broken))
        self.assertNotEqual(0, code)
        self.assertFalse((self.folder / ".venv").exists())
        self.assertIn("Cannot make .venv", out)

    def test_setup_with_a_python_new_enough_installs(self):
        code, out = self.make("setup", PYTHON3=self.interpreter("3.12.1", too_old=False))
        self.assertEqual(0, code, out)
        self.assertTrue((self.folder / ".venv").is_dir())
        self.assertIn("Ready:", out)
