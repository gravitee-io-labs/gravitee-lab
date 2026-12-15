"""library/machine.py: what this machine needs to run the lab, each need with its state and its fix, from what the commands
answer (stood in for here): Docker not there, there and stopped, with a Compose older than 5.0, short of memory; the ports of
the platform held by another program; Git missing or older than the catalogs accept; in WSL, Docker Desktop for Windows
stopped, lost or never told to serve the distribution, and a lab on a disk of Windows. A fix runs here on a Mac and in WSL; a
link or a command to copy otherwise."""

import json
import socket
from pathlib import Path
from unittest import mock

from lab_ui.catalogs.registry import CatalogError
from lab_ui.library import machine

from .. import Case

HEALTHY = {
    ("docker", "--version"): (0, "Docker version 29.8.2", ""),
    ("docker", "context"): (0, "desktop-linux\n", ""),
    ("docker", "info"): (0, json.dumps({"ServerVersion": "29.8.2", "OperatingSystem": "Docker Desktop", "MemTotal": 8320028672,
                                        "DockerRootDir": "/var/lib/docker"}), ""),
    ("docker", "compose"): (0, "5.6.0\n", ""),
    ("docker", "ps"): (0, "127.0.0.1:9200->9200/tcp\n", ""),
    ("pgrep", "-f"): (1, "", ""),   # the app that runs Docker is not open
}
DESKTOP = "/mnt/c/Program Files/Docker/Docker/resources/bin/docker.exe"   # Docker Desktop's command for Windows, seen from WSL


class Taken(Case):
    """The look at a port, with a real listener: the tests of the checks below patch it."""

    def test_a_program_that_listens_on_the_loopback_or_on_every_address_holds_the_port(self):
        for address in ("127.0.0.1", "0.0.0.0"):
            with self.subTest(address=address), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
                listener.bind((address, 0))
                listener.listen(1)
                port = listener.getsockname()[1]
                self.assertTrue(machine._taken(port))
                listener.close()
                self.assertFalse(machine._taken(port))


class Machine(Case):
    def setUp(self):
        self.answers = dict(HEALTHY)
        self.ran = []

        def run(cmd, timeout=120, **_):
            self.ran.append(cmd)
            return self.answers.get(tuple(cmd[:2]), (0, "", ""))

        self.patch(machine.compose, "run", side_effect=run)
        self.patch(machine.compose, "project_name", return_value="gravitee")
        self.patch(machine, "system", return_value="mac")
        self.patch(machine, "docker_app", return_value=("/Applications/Docker.app", "Docker Desktop"))
        self.patch(machine, "core_ports", return_value={9200: "Elasticsearch", 27017: "MongoDB"})
        self.patch(machine.paths, "ROOT", Path("/Users/me/gravitee-lab"))   # where the tests run is no sync client's
        self.patch(machine, "_taken", return_value=False)
        self.patch(machine.shutil, "which", side_effect=lambda name: f"/opt/homebrew/bin/{name}")
        self.git = self.patch(machine.gitx, "version", return_value=(2, 43, 2))
        self.start(mock.patch.dict(machine.os.environ, {"DOCKER_HOST": "", "DOCKER_CONTEXT": ""}))
        machine._asked.clear()
        machine._last.update(at=0.0, report=None)
        machine.compose.CACHE.drop("docker:")
        self.addCleanup(machine.compose.CACHE.drop, "docker:")

    def check(self, check_id):
        return next(c for c in machine.report(fresh=True)["checks"] if c["id"] == check_id)

    def test_a_ready_machine_says_each_need_met_with_what_it_found(self):
        found = machine.report(fresh=True)
        self.assertEqual([(c["id"], c["state"]) for c in found["checks"]],
                         [("docker", "ok"), ("memory", "ok"), ("disk", found["checks"][2]["state"]), ("ports", "ok"), ("git", "ok")])
        self.assertEqual(found["checks"][0]["detail"], "Docker Desktop 29.8.2, Compose 5.6.0")
        self.assertEqual(found["checks"][1]["detail"], "8 GB", "8 GB set in Docker Desktop reads 7.75 GiB")
        self.assertEqual(found["checks"][3]["detail"], "No other program uses the 2 ports of the platform")
        self.assertEqual(found["checks"][4]["detail"], "Git 2.43.2")
        self.assertTrue(found["ready"])

    def test_startup_leaves_a_reachable_daemon_alone(self):
        machine.start_docker()
        self.assertEqual([cmd[:2] for cmd in self.ran], [["docker", "info"]])

    def test_startup_opens_docker_on_a_mac_once_and_shows_that_it_is_starting(self):
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        machine.start_docker()
        machine.start_docker()
        self.assertEqual(self.ran.count(["open", "/Applications/Docker.app"]), 1)
        self.assertEqual(self.check("docker")["state"], "working")

    def test_startup_can_open_a_new_app_that_does_not_have_a_cli_on_path(self):
        for args in (("--version",), ("info",), ("context",)):
            self.answers[("docker", *args)] = (127, "", "docker: not found")
        machine.start_docker()
        self.assertIn(["open", "/Applications/Docker.app"], self.ran)
        self.assertEqual(self.check("docker")["state"], "working")

    def test_startup_does_not_open_an_app_already_starting_or_change_the_selected_engine(self):
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        self.answers[("pgrep", "-f")] = (0, "4242\n", "")
        machine.start_docker()
        self.answers[("pgrep", "-f")] = (1, "", "")
        self.answers[("docker", "context")] = (0, "remote-lab\n", "")
        machine.start_docker()
        with mock.patch.dict(machine.os.environ, {"DOCKER_HOST": "ssh://another-machine"}):
            self.ran.clear()
            machine.start_docker()
            self.assertEqual(self.ran, [])
        self.assertNotIn("docker", machine._asked)

    def test_startup_leaves_the_engine_that_docker_context_names_alone(self):
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        with mock.patch.dict(machine.os.environ, {"DOCKER_CONTEXT": "desktop-linux"}):
            machine.start_docker()
        self.assertEqual(self.ran, [])

    def test_startup_opens_orbstack_on_its_context_and_leaves_another_context_alone(self):
        self.patch(machine, "docker_app", return_value=("/Applications/OrbStack.app", "OrbStack"))
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        self.answers[("pgrep", "-f")] = (1, "", "")
        for context, opened in (("desktop-linux", False), ("orbstack", True)):
            with self.subTest(context=context):
                self.answers[("docker", "context")] = (0, f"{context}\n", "")
                machine.start_docker()
                self.assertEqual(["open", "/Applications/OrbStack.app"] in self.ran, opened)

    def test_startup_does_not_treat_a_permission_error_as_a_stopped_daemon(self):
        self.answers[("docker", "info")] = (1, "", "permission denied while trying to connect")
        machine.start_docker()
        self.assertNotIn(["open", "/Applications/Docker.app"], self.ran)

    def test_a_failed_background_start_leaves_the_manual_fix_available(self):
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        self.answers[("open", "/Applications/Docker.app")] = (1, "", "The application cannot be opened.")
        thread = self.patch(machine.threading, "Thread")
        stderr = self.patch(machine.sys, "stderr")
        machine.start_docker_background()
        self.assertTrue(thread.call_args.kwargs["daemon"])
        thread.return_value.start.assert_called_once_with()
        thread.call_args.kwargs["target"]()
        self.assertIn("could not start Docker", "".join(call.args[0] for call in stderr.write.call_args_list))
        self.assertEqual(self.check("docker")["actions"][0]["id"], "open-docker")

    def test_docker_not_installed_offers_its_download_and_a_mac_without_its_app_too(self):
        self.answers[("docker", "--version")] = (127, "", "[Errno 2] No such file or directory: 'docker'")
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"]), ("error", "Docker Desktop is installed and has not been started yet"))
        self.assertEqual([a["id"] for a in docker["actions"]], ["open-docker"])
        self.patch(machine, "docker_app", return_value=None)
        docker = self.check("docker")
        self.assertEqual(docker["detail"], "Docker is not installed")
        self.assertEqual([(a["label"], "href" in a) for a in docker["actions"]], [("Download Docker Desktop", True), ("Get OrbStack", True)])
        self.assertFalse(machine.report(fresh=True)["ready"])

    def test_docker_that_does_not_answer_is_opened_here_on_a_mac_and_said_as_starting_while_it_starts(self):
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"], docker["actions"][0]["label"]),
                         ("error", "Docker Desktop is not running", "Open Docker Desktop"))
        self.assertEqual((self.check("memory")["state"], self.check("ports")["detail"]), ("idle", "Known once Docker runs"))
        self.answers[("open", "/Applications/Docker.app")] = (0, "", "")
        machine.act("open-docker")
        self.assertIn(["open", "/Applications/Docker.app"], self.ran)
        self.assertEqual((self.check("docker")["state"], self.check("docker")["detail"]), ("working", "Docker Desktop is starting"))

    def test_an_app_just_installed_is_opened_by_its_path_and_said_as_starting_only_once_it_opened(self):
        self.answers[("docker", "--version")] = (127, "", "")
        self.answers[("open", "/Applications/Docker.app")] = (1, "", "The application cannot be opened.")
        with self.assertRaises(CatalogError):
            machine.act("open-docker")
        self.assertEqual(self.check("docker")["detail"], "Docker Desktop is installed and has not been started yet")
        self.answers[("open", "/Applications/Docker.app")] = (0, "", "")
        machine.act("open-docker")
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"], docker["actions"]), ("working", "Docker Desktop is starting", []))
        self.assertFalse(machine.report(fresh=True)["ready"], "the platform waits for Docker")

    def test_docker_desktop_open_for_its_first_start_is_starting_however_long_the_person_takes(self):
        self.answers[("docker", "--version")] = (127, "", "")
        self.answers[("pgrep", "-f")] = (0, "4242\n", "")   # opened by the person, not from here: no wait was asked
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"]), ("working", "Docker Desktop is starting"))
        self.assertIn(["pgrep", "-f", "/Applications/Docker.app/Contents/MacOS/"], self.ran)
        self.answers[("docker", "--version")] = (0, "Docker version 29.8.2", "")
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        self.assertEqual(self.check("docker")["detail"], "Docker Desktop is starting", "its daemon not answering yet")

    def test_on_linux_the_command_that_starts_docker_is_given_to_copy(self):
        self.patch(machine, "system", return_value="linux")
        self.patch(machine, "docker_app", return_value=None)
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        docker = self.check("docker")
        self.assertEqual(docker["actions"], [{"id": "start-docker", "label": "Copy the command", "primary": True,
                                              "copy": "sudo systemctl start docker"}])

    def in_wsl(self, status="running", linked=None):
        """WSL with Docker Desktop for Windows in this state, and its command for Windows as the `docker` of the distribution
        until its integration links the real one: `linked` "served" (the link resolves) or "lost" (left without its target)"""
        self.patch(machine, "system", return_value="wsl")
        self.patch(machine, "docker_app", return_value=None)
        self.patch(machine, "desktop_cli", return_value=DESKTOP)
        self.patch(machine.shutil, "which", side_effect=lambda name: "/mnt/c/Program Files/Docker/Docker/resources/bin/docker")
        self.patch(machine.os.path, "islink", side_effect=lambda path: bool(linked) and path == machine.DESKTOP_LINK)
        exists = machine.os.path.exists
        self.patch(machine.os.path, "exists",
                   side_effect=lambda path: linked == "served" if path == machine.DESKTOP_LINK else exists(path))
        self.answers[(DESKTOP, "desktop")] = (0, f"Name                Value\nStatus              {status}\n", "")
        self.start(mock.patch.dict(machine.os.environ, {"WSL_DISTRO_NAME": "Ubuntu"}))

    def test_startup_in_wsl_starts_desktop_only_when_it_reports_stopped(self):
        self.in_wsl(status="running", linked="lost")
        for status in ("running", "starting", "", "stopped"):
            self.answers[(DESKTOP, "desktop")] = (0, f"Name   Value\nStatus   {status}\n", "")
            machine.start_docker()
        self.assertEqual([cmd for cmd in self.ran if cmd[:2] == [DESKTOP, "desktop"] and cmd[2] != "status"],
                         [[DESKTOP, "desktop", "start", "--detach"]])

    def test_startup_in_wsl_leaves_docker_desktop_stopped_when_the_distribution_runs_its_own_engine(self):
        self.in_wsl(status="stopped")
        self.patch(machine.shutil, "which", side_effect=lambda name: "/usr/bin/docker")
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        self.answers[("docker", "context")] = (0, "default\n", "")
        machine.start_docker()
        self.assertNotIn([DESKTOP, "desktop", "start", "--detach"], self.ran)

    def test_in_wsl_docker_desktop_for_windows_is_started_from_here_and_said_as_starting(self):
        self.in_wsl(status="stopped")
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"], docker["actions"][0]["label"]),
                         ("error", "Docker Desktop is not running", "Start Docker Desktop"))
        machine.act("start-desktop")
        self.assertIn([DESKTOP, "desktop", "start", "--detach"], self.ran)
        self.assertEqual((self.check("docker")["state"], self.check("docker")["detail"]), ("working", "Docker Desktop is starting"))
        self.assertFalse(machine.report(fresh=True)["ready"], "the platform waits for Docker")

    def test_in_wsl_docker_desktop_that_lost_the_distribution_is_reconnected_by_a_restart(self):
        self.in_wsl(linked="lost")   # the link of its integration is left: it served Ubuntu, and Ubuntu restarted since
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"], docker["actions"][0]["label"]),
                         ("error", "Docker Desktop lost Ubuntu", "Reconnect"))
        machine.act("reconnect-desktop")
        self.assertIn([DESKTOP, "desktop", "restart", "--detach"], self.ran)
        self.assertEqual(self.check("docker")["detail"], "Docker Desktop is connecting to Ubuntu")

    def test_in_wsl_a_link_that_serves_the_distribution_waits_for_its_daemon_and_restarts_nothing(self):
        self.in_wsl(linked="served")
        self.patch(machine.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}")
        self.answers[("docker", "info")] = (124, "", "")   # its daemon has not answered yet
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"], docker["actions"]), ("working", "Docker Desktop is connecting to Ubuntu", []))

    def test_in_wsl_a_reconnect_that_stops_containers_says_so_first(self):
        self.in_wsl(linked="lost")
        self.answers[(DESKTOP, "ps")] = (0, "4f2a9c\n81be07\n", "")   # another project's containers run in Docker Desktop
        self.assertEqual(self.check("docker")["detail"],
                         "Docker Desktop lost Ubuntu: Reconnect restarts it, which stops the 2 containers that run")

    def test_in_wsl_docker_desktop_that_never_served_the_distribution_says_where_to_turn_it_on(self):
        self.in_wsl()
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"]),
                         ("error", "Docker Desktop does not serve Ubuntu: turn it on in Settings > Resources > WSL integration"))
        machine.act("open-desktop")
        self.assertIn(["/mnt/c/Program Files/Docker/Docker/Docker Desktop.exe"], self.ran, "its window, not a restart")
        self.assertEqual(self.check("docker")["state"], "error", "nothing is on its way until the person turns it on")

    def test_in_wsl_the_docker_of_the_distribution_that_does_not_answer_is_docker_desktop_s_to_start(self):
        self.in_wsl(status="stopped")
        self.patch(machine.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}")
        self.answers[("docker", "info")] = (1, "", "Cannot connect to the Docker daemon")
        self.assertEqual(self.check("docker")["detail"], "Docker Desktop is not running")
        self.patch(machine, "desktop_cli", return_value=None)   # Docker Engine in the distribution
        docker = self.check("docker")
        self.assertEqual((docker["detail"], docker["actions"][0]["copy"]), ("Docker is not running", "sudo systemctl start docker"))

    def test_in_wsl_without_docker_desktop_its_install_is_the_fix(self):
        self.in_wsl()
        self.patch(machine, "desktop_cli", return_value=None)
        self.answers[("docker", "--version")] = (127, "", "")
        docker = self.check("docker")
        self.assertEqual((docker["detail"], docker["actions"][0]["href"]), ("Docker is not installed", machine.DOCKER_DESKTOP_WINDOWS))

    def test_in_wsl_a_port_a_program_of_windows_holds_is_named_and_one_the_lab_holds_is_not(self):
        self.in_wsl()
        self.answers[("docker", "--version")] = (0, "Docker version 29.8.2", "")   # Docker Desktop serves the distribution
        self.patch(machine.shutil, "which", side_effect=lambda name: f"/usr/bin/{name}")
        self.answers[("netstat.exe", "-ano")] = (0, "\r\nActive Connections\r\n\r\n  Proto  Local Address  Foreign Address  State\r\n"
                                                    "  TCP    0.0.0.0:135            0.0.0.0:0              LISTENING       1780\r\n"
                                                    "  TCP    127.0.0.1:9200         0.0.0.0:0              LISTENING       15956\r\n"
                                                    "  TCP    127.0.0.1:27017        0.0.0.0:0              LISTENING       4242\r\n"
                                                    "  TCP    127.0.0.1:9000         127.0.0.1:49500        TIME_WAIT       0\r\n", "")
        ports = self.check("ports")   # 9200 is the lab's own Elasticsearch, published by Docker Desktop
        self.assertEqual((ports["state"], ports["detail"]),
                         ("warn", "27017 (MongoDB) is used by another program: stop it before the platform starts"))
        self.patch(machine, "system", return_value="mac")
        self.assertEqual(self.check("ports")["state"], "ok", "netstat.exe is asked in WSL only")

    def test_in_wsl_an_agent_of_windows_gets_the_windows_path_and_runs_the_commands_in_the_distribution(self):
        self.assertEqual(machine.agent(), {"folder": "/Users/me/gravitee-lab", "note": ""}, "a Mac: the folder alone")
        self.in_wsl()
        self.patch(machine.paths, "ROOT", Path("/home/me/gravitee-lab"))
        self.answers[("wslpath", "-w")] = (0, "\\\\wsl.localhost\\Ubuntu\\home\\me\\gravitee-lab\n", "")
        machine._agents.clear()
        self.assertEqual(machine.agent(), {
            "folder": "\\\\wsl.localhost\\Ubuntu\\home\\me\\gravitee-lab",
            "note": "The lab runs in WSL: run its commands (make, git, python3) in Ubuntu, as "
                    "wsl.exe -d Ubuntu --cd /home/me/gravitee-lab -- followed by the command."})
        machine.agent()
        self.assertEqual(sum(1 for cmd in self.ran if cmd[0] == "wslpath"), 1, "asked once while the Lab UI runs")
        self.patch(machine.paths, "ROOT", Path("/home/me/my lab"))
        self.assertIn('wsl.exe -d Ubuntu --cd "/home/me/my lab" -- followed', machine.agent()["note"])

    def test_in_wsl_the_disk_is_the_one_of_windows_and_a_lab_on_it_is_a_warning(self):
        seen = []
        self.patch(machine.shutil, "disk_usage", side_effect=lambda where: seen.append(Path(where)) or type("U", (), {"free": 9e11})())
        self.patch(machine, "system", return_value="wsl")
        self.patch(machine, "WINDOWS_DISK", str(self.folder()))
        self.check("disk")
        self.assertEqual(seen[-1], Path(machine.WINDOWS_DISK), "the distribution's own disk grows as it is written")
        self.assertNotIn("folder", [c["id"] for c in machine.report(fresh=True)["checks"]])
        self.patch(machine.paths, "ROOT", Path("/mnt/c/Users/me/gravitee-lab"))
        folder = self.check("folder")
        self.assertEqual((folder["state"], folder["detail"], folder["actions"][0]["copy"]),
                         ("warn", "On a disk of Windows, which the containers read slowly", machine.CLONE))

    def test_a_compose_older_than_5_keeps_the_platform_from_starting(self):
        self.answers[("docker", "compose")] = (0, "2.29.7", "")
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"]),
                         ("error", "Compose 2.29.7 is too old: update Docker Desktop to get Compose 5.0 or later"))

    def test_compose_from_homebrew_that_docker_does_not_find_is_linked_with_one_command(self):
        self.answers[("docker", "compose")] = (1, "", "docker: unknown command: docker compose")
        self.folder()
        self.patch(machine, "BREW_COMPOSE", str(self.root / "missing"))
        self.assertEqual(self.check("docker")["detail"], "Compose is missing: update Docker Desktop to get Compose 5.0 or later")
        installed = self.root / "docker-compose"
        installed.write_text("")
        self.patch(machine, "BREW_COMPOSE", str(installed))
        docker = self.check("docker")
        self.assertEqual((docker["state"], docker["detail"]), ("error", "Compose is installed, and Docker does not find it"))
        self.assertEqual([(a["label"], "copy" in a) for a in docker["actions"]], [("Copy the command", True)])

    def test_a_lab_folder_a_sync_client_watches_is_a_warning_with_the_clone_to_copy_and_no_line_otherwise(self):
        self.patch(machine.paths, "ROOT", Path("/Users/me/gravitee-lab"))
        self.assertNotIn("folder", [c["id"] for c in machine.report(fresh=True)["checks"]])
        for root, name in (("/Users/me/Library/CloudStorage/GoogleDrive-me@example.com/My Drive/lab", "Google Drive"),
                           ("/Users/me/Library/Mobile Documents/com~apple~CloudDocs/lab", "iCloud Drive"),
                           ("/mnt/c/Users/me/OneDrive/lab", "OneDrive"),
                           ("/Users/me/OneDrive - Contoso/lab", "OneDrive"), ("/Users/me/Dropbox (Acme)/lab", "Dropbox"),
                           ("/Users/me/Library/CloudStorage/Box-Box/lab", "Box"), ("/Users/me/Google Drive/lab", "Google Drive")):
            self.patch(machine.paths, "ROOT", Path(root))
            folder = self.check("folder")
            self.assertEqual((folder["state"], folder["detail"]), ("warn", f"In {name}, whose sync can lock the files the containers write"))
            self.assertEqual(folder["actions"][0]["copy"], machine.CLONE)
        self.assertTrue(machine.report(fresh=True)["ready"], "a warning: the platform still starts")
        self.patch(machine.paths, "ROOT", Path("/Users/me/src/Box/gravitee-lab"))   # a folder of that name, no sync client's
        self.assertNotIn("folder", [c["id"] for c in machine.report(fresh=True)["checks"]])

    def test_short_memory_is_a_warning_that_lets_the_platform_start(self):
        self.answers[("docker", "info")] = (0, json.dumps({"ServerVersion": "29.8.2", "OperatingSystem": "Docker Desktop",
                                                           "MemTotal": 6 * 2 ** 30}), "")
        memory = self.check("memory")
        self.assertEqual((memory["state"], memory["detail"]), ("warn", "6 GB: give it 8 GB in the settings of Docker Desktop"))
        self.assertTrue(machine.report(fresh=True)["ready"])

    def test_a_port_another_program_holds_is_named_with_its_service_and_one_the_lab_holds_is_not(self):
        self.patch(machine, "_taken", return_value=True)
        ports = self.check("ports")
        self.assertEqual((ports["state"], ports["detail"]),
                         ("warn", "27017 (MongoDB) is used by another program: stop it before the platform starts"))

    def test_the_ports_another_program_holds_are_any_ports_but_the_labs_own(self):
        # What a start of an item asks of its own ports, as the check asks of the platform's
        self.answers[("docker", "ps")] = (0, "127.0.0.1:8082->8082/tcp\n", "")
        self.patch(machine, "_taken", side_effect=lambda port: port in (5432, 8082))
        self.assertEqual(machine.held({5432: "Kiosk", 8082: "Gateway", 3000: "Shop"}), [5432])
        self.assertEqual(machine.held({}), [])
        # The lab's own cannot be told while its core file does not load: nothing is said
        self.patch(machine.compose, "project_name", side_effect=machine.compose.ComposeError("no such file"))
        self.assertIsNone(machine.held({5432: "Kiosk"}))

    def test_the_ports_line_gives_no_all_clear_while_docker_does_not_list_the_labs_own_containers(self):
        # Docker answered `docker info`, then `docker ps` fails or does not answer in time; another program holds 27017.
        # The line cannot tell, and says so, as it does before Docker runs
        self.patch(machine, "_taken", return_value=True)
        for answer in ((1, "", "Cannot connect to the Docker daemon"), (124, "", "docker did not answer within 10 s")):
            with self.subTest(code=answer[0]):
                self.answers[("docker", "ps")] = answer
                ports = self.check("ports")
                self.assertEqual(self.check("docker")["state"], "ok")
                self.assertEqual((ports["state"], ports["detail"]), ("idle", "Known once Docker lists the lab's containers"))
                self.assertIsNone(machine.held({8082: "Gateway"}))

    def test_git_missing_on_a_mac_opens_apples_installer(self):
        self.git.return_value = None   # no git, or only the shim of macOS without the Command Line Tools
        git = self.check("git")
        self.assertEqual((git["state"], git["actions"][0]["id"]), ("error", "install-clt"))
        machine.act("install-clt")
        self.assertIn(["/usr/bin/xcode-select", "--install"], self.ran)
        self.assertEqual(self.check("git")["state"], "working")

    def test_a_git_older_than_the_catalogs_accept_is_an_error_with_nothing_to_copy(self):
        # Debian 10's own Git: the catalogs refuse it (gitx.require), so the Setup does not call it ready
        self.git.return_value = (2, 20, 1)
        git = self.check("git")
        self.assertEqual((git["state"], git["detail"], git["actions"]),
                         ("error", "Git 2.20.1 is too old: the catalogs need Git 2.25 or later", []))
        self.assertFalse(machine.report(fresh=True)["ready"])

    def test_a_fix_that_does_not_run_here_is_refused(self):
        with self.assertRaises(CatalogError) as refused:
            machine.act("download-docker")
        self.assertEqual((refused.exception.code, refused.exception.status), ("machine_action", 400))

    def test_the_disk_is_where_docker_keeps_its_images(self):
        seen = []
        self.patch(machine.shutil, "disk_usage", side_effect=lambda where: seen.append(Path(where)) or type("U", (), {"free": 9e9})())
        self.patch(machine, "system", return_value="linux")
        disk = self.check("disk")
        self.assertEqual((disk["state"], disk["detail"]), ("warn", "9 GB free: the first start downloads about 15 GB"))
        self.assertEqual(seen[-1], Path("/var/lib/docker"))
