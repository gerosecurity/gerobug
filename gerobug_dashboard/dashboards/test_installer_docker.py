import os
import subprocess
import tempfile
import textwrap
from pathlib import Path

from django.test import SimpleTestCase

SKIP_LINE = "Docker is already installed, skipping Docker setup."
GUARD = 'if command -v docker > /dev/null 2>&1 && docker compose version > /dev/null 2>&1; then'
APT_LINE = "sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin"


def script_text():
    return (Path(__file__).resolve().parents[2] / "gerobug.sh").read_text()


def install_section():
    text = script_text()
    return text[text.index("Welcome to the Gerobug Installer!"):text.index("Gerobug Updater")]


def docker_blocks():
    lines = install_section().splitlines()
    blocks = []
    for index, line in enumerate(lines):
        if line.strip() != GUARD:
            continue
        depth = 0
        chunk = []
        for current in lines[index:]:
            chunk.append(current)
            stripped = current.strip()
            if stripped.startswith("if ") or stripped.startswith("if["):
                depth += 1
            elif stripped == "fi":
                depth -= 1
            if depth == 0:
                break
        blocks.append(textwrap.dedent("\n".join(chunk)))
    return blocks


class InstallerDockerTextTests(SimpleTestCase):
    def setUp(self):
        self.section = install_section()

    def test_both_install_branches_guard_on_docker_and_compose(self):
        self.assertEqual(self.section.count(GUARD), 2)

    def test_both_install_branches_print_the_skip_line(self):
        self.assertEqual(self.section.count(SKIP_LINE), 2)

    def test_the_skip_branch_comes_before_the_apt_block(self):
        for block in docker_blocks():
            self.assertLess(block.index(SKIP_LINE), block.index(APT_LINE), block)

    def test_the_skip_branch_runs_no_apt_or_systemctl(self):
        for block in docker_blocks():
            skip = block[block.index(SKIP_LINE):]
            skip = skip[:skip.index("elif")]
            self.assertNotIn("apt-get", skip)
            self.assertNotIn("systemctl", skip)
            self.assertNotIn("keyrings", skip)

    def test_the_installer_never_stops_or_restarts_docker(self):
        for forbidden in ("systemctl stop docker", "systemctl start docker",
                          "systemctl restart docker", "systemctl enable docker.service"):
            self.assertNotIn(forbidden, self.section)

    def test_every_install_branch_enables_docker_once(self):
        self.assertEqual(self.section.count("systemctl enable --now docker"), 4)
        for block in docker_blocks():
            self.assertEqual(block.count("systemctl enable --now docker"), 2)

    def test_two_docker_blocks_are_found(self):
        self.assertEqual(len(docker_blocks()), 2)


class InstallerDockerShimTests(SimpleTestCase):
    def _shim(self, directory, name, body):
        path = Path(directory) / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)

    def _run(self, block, docker_present, compose_present):
        with tempfile.TemporaryDirectory() as root:
            binary = Path(root) / "bin"
            binary.mkdir()
            calls = Path(root) / "calls.log"
            calls.write_text("")
            for name in ("apt-get", "systemctl", "sudo", "curl", "install", "tee", "dpkg", "chmod"):
                self._shim(binary, name, 'echo "%s $*" >> "$CALLS"\nexit 0' % name)
            if docker_present:
                compose_exit = 0 if compose_present else 1
                self._shim(binary, "docker",
                           'echo "docker $*" >> "$CALLS"\n'
                           'if [ "$1" = "compose" ]; then exit %d; fi\nexit 0' % compose_exit)
            script = Path(root) / "block.sh"
            script.write_text(block + "\n")
            environment = dict(os.environ)
            environment["CALLS"] = str(calls)
            environment["PATH"] = str(binary) + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
            done = subprocess.run(["/bin/sh", str(script)], env=environment,
                                  capture_output=True, text=True, timeout=60)
            return done, calls.read_text()

    def test_an_existing_docker_is_left_alone(self):
        for block in docker_blocks():
            done, calls = self._run(block, docker_present=True, compose_present=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(SKIP_LINE, done.stdout)
            self.assertIn("docker compose version", calls)
            self.assertNotIn("apt-get", calls)
            self.assertNotIn("systemctl", calls)
            self.assertNotIn("curl", calls)
            self.assertNotIn("sudo", calls)

    def test_a_missing_compose_plugin_is_installed(self):
        for block in docker_blocks():
            done, calls = self._run(block, docker_present=True, compose_present=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn(SKIP_LINE, done.stdout)
            self.assertIn("apt-get", calls)
            self.assertIn("systemctl enable --now docker", calls)
            self.assertNotIn("systemctl stop", calls)
            self.assertNotIn("systemctl start", calls)

    def test_a_missing_docker_is_installed(self):
        for block in docker_blocks():
            done, calls = self._run(block, docker_present=False, compose_present=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn(SKIP_LINE, done.stdout)
            self.assertIn("apt-get", calls)
            self.assertIn("systemctl enable --now docker", calls)
            self.assertNotIn("systemctl stop", calls)
