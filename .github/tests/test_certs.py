"""certs/mtls/generate.sh, run in a scratch copy of the Lab: who may read each file it makes, also when it stops halfway.
No other test looks at the modes: the export runs the script, and the Makefile's tests skip it."""

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# An openssl that writes empty files where it is told to and fails on the gateway's keystore, the script's last step
OPENSSL = """#!/bin/sh
case "$*" in *pkcs12*server.p12*) echo "unable to write server.p12" >&2; exit 1;; esac
while [ $# -gt 0 ]; do
    case "$1" in -keyout|-out) : > "$2";; esac
    shift
done
"""


class Certificates(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.folder = self.root / "certs" / "mtls"
        self.folder.mkdir(parents=True)
        shutil.copy(ROOT / "certs" / "mtls" / "generate.sh", self.folder)

    def run_script(self, path):
        """The script under the common umask, which lets everyone read what a program writes unless it says otherwise."""
        return subprocess.run(["sh", "-c", 'umask 022 && exec sh "$0"', str(self.folder / "generate.sh")],
                              env={"PATH": path}, capture_output=True, text=True, timeout=120)

    def mode(self, name):
        return stat.S_IMODE((self.folder / name).stat().st_mode)

    def test_the_keys_are_private_also_when_a_step_fails(self):
        fake = self.root / "bin"
        fake.mkdir()
        (fake / "openssl").write_text(OPENSSL)
        (fake / "openssl").chmod(0o755)
        done = self.run_script(f"{fake}{os.pathsep}/usr/bin{os.pathsep}/bin")
        self.assertNotEqual(done.returncode, 0)
        for name in ("ca-key.pem", "client-key.pem", "server-key.pem", "client.p12"):
            self.assertEqual(self.mode(name) & 0o077, 0, name)

    @unittest.skipUnless(shutil.which("openssl"), "openssl is not installed")
    def test_the_gateway_can_read_its_keystore_and_truststore_and_no_one_else_a_key(self):
        done = self.run_script(os.environ["PATH"])
        self.assertEqual(done.returncode, 0, done.stderr)
        for name in ("ca-key.pem", "client-key.pem", "server-key.pem", "client.p12"):
            self.assertEqual(self.mode(name), 0o600, name)
        for name in ("server.p12", "ca.pem", "client-cert.pem", "server-cert.pem"):
            self.assertEqual(self.mode(name), 0o644, name)


if __name__ == "__main__":
    unittest.main()
