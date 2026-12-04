"""Conventions of the core's Compose file that need no running stack: what the gateway mounts, that its keystore opens with the
password Compose gives it, and what the health checks run. The file is read as text. The conventions of the items are tested
by the catalog that brings them."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "lab-ui"))
from lab_ui.docker import envfiles  # noqa: E402


def service_block(text, name):
    """The lines of a service in docker-compose.yml, up to the next service."""
    return re.search(rf"^  {name}:\n(.*?)(?=^  [a-z][\w-]*:\n|^# |^[a-z]|\Z)", text, re.M | re.S).group(1)


class GatewayMountsTest(unittest.TestCase):
    def setUp(self):
        self.gateway = service_block((ROOT / "docker-compose.yml").read_text(), "apim-gateway")

    def test_the_gateway_mounts_the_keystore_and_the_ca_certificate_one_by_one(self):
        mounts = re.findall(r"^\s+- (\./certs/mtls\S*)$", self.gateway, re.M)
        self.assertEqual(["./certs/mtls/server.p12:/opt/graviteeio-gateway/mtls/server.p12:ro",
                          "./certs/mtls/ca.pem:/opt/graviteeio-gateway/mtls/ca.pem:ro"], mounts)

    def test_what_the_gateway_reads_is_what_it_mounts(self):
        paths = re.findall(r"^\s+gravitee_servers_1_ssl_(?:keystore|truststore)_path: (\S+)$", self.gateway, re.M)
        self.assertEqual(["/opt/graviteeio-gateway/mtls/server.p12", "/opt/graviteeio-gateway/mtls/ca.pem"], paths)
        for path in paths:
            self.assertIn(f":{path}:ro", self.gateway)

    @unittest.skipUnless(shutil.which("openssl"), "openssl is not installed")
    def test_the_keystore_opens_with_the_password_compose_gives_the_gateway(self):
        self.assertIn("gravitee_servers_1_ssl_keystore_password: ${MTLS_KEYSTORE_PASSWORD:-gravitee}", self.gateway)
        # As the Lab UI's settings write it, and as a person writes one by hand
        for line, password in ((envfiles.quote("all ' \" $ \\ # of them") + "   # mine", "all ' \" $ \\ # of them"),
                               ("pw # mine", "pw")):
            with self.subTest(line=line), tempfile.TemporaryDirectory() as folder:
                certs = Path(folder) / "certs" / "mtls"
                certs.mkdir(parents=True)
                shutil.copy(ROOT / "certs" / "mtls" / "generate.sh", certs)
                (Path(folder) / ".env").write_text(f"MTLS_KEYSTORE_PASSWORD=other\nMTLS_KEYSTORE_PASSWORD={line}\n")
                made = subprocess.run(["sh", "generate.sh"], cwd=certs, env={"PATH": os.environ["PATH"]}, capture_output=True,
                                      text=True, timeout=120)
                self.assertEqual(made.returncode, 0, made.stderr)
                opened = subprocess.run(["openssl", "pkcs12", "-in", "server.p12", "-passin", f"pass:{password}", "-noout"],
                                        cwd=certs, capture_output=True, text=True, timeout=60)
                self.assertEqual(opened.returncode, 0, opened.stderr)


class HealthChecksTest(unittest.TestCase):
    """A setting is never pasted into the shell of a check or into a command line: a password with a space, an & or a $ would
    be split there, run or expanded. No check outlasts its own time."""

    def setUp(self):
        self.text = (ROOT / "docker-compose.yml").read_text()

    def test_no_setting_is_pasted_into_a_shell(self):
        for test in re.findall(r"^\s+test: (.*)$", self.text, re.M):
            self.assertNotRegex(test, r"(?<!\$)\$\{", test)   # $${...} is the container's own variable, read as it is
        for command in re.findall(r"^\s+command: (.*)$", self.text, re.M):
            if not command.startswith(("[", "*")):   # a list is no shell, an alias is the frames' command
                self.assertNotRegex(command, r"(?<!\$)\$\{", command)

    def test_a_check_asks_for_no_more_than_its_own_time(self):
        timeout = int(re.search(r"^x-healthcheck: &healthcheck\n(?:  .*\n)*?  timeout: (\d+)s", self.text, re.M).group(1))
        for asked in re.findall(r"[?&]timeout=(\d+)s", self.text):
            self.assertLess(int(asked), timeout)


if __name__ == "__main__":
    unittest.main()
