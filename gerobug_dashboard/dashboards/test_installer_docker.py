import os
import subprocess
import tempfile
import textwrap
from pathlib import Path

from django.test import SimpleTestCase

SKIP_LINE = "Docker is already installed, skipping Docker setup."
GUARD = 'if command -v docker > /dev/null 2>&1 && docker compose version > /dev/null 2>&1; then'
APT_LINE = "sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin"
DEAD_DAEMON = "Docker is installed but its service could not be started. Start Docker and run the installer again."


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

    def test_the_skip_branch_runs_no_apt_and_no_repository_change(self):
        for block in docker_blocks():
            skip = block[block.index(SKIP_LINE):]
            skip = skip[:skip.index("elif")]
            self.assertNotIn("apt-get", skip)
            self.assertNotIn("keyrings", skip)
            self.assertNotIn("sources.list", skip)

    def test_the_skip_branch_starts_a_stopped_daemon(self):
        for block in docker_blocks():
            skip = block[block.index(SKIP_LINE):]
            skip = skip[:skip.index("elif")]
            self.assertIn("sudo docker info > /dev/null 2>&1", skip)
            self.assertIn("sudo systemctl enable --now docker", skip)
            self.assertIn(DEAD_DAEMON, skip)
            self.assertIn("exit 1", skip)

    def test_every_systemctl_call_is_run_through_sudo(self):
        for line in self.section.splitlines():
            if "systemctl" in line:
                self.assertIn("sudo systemctl", line, line)

    def test_the_installer_never_stops_or_restarts_docker(self):
        for forbidden in ("systemctl stop docker", "systemctl start docker",
                          "systemctl restart docker", "systemctl enable docker.service"):
            self.assertNotIn(forbidden, self.section)

    def test_every_install_branch_enables_docker_once(self):
        self.assertEqual(self.section.count("sudo systemctl enable --now docker"), 6)
        for block in docker_blocks():
            self.assertEqual(block.count("sudo systemctl enable --now docker"), 3)

    def test_two_docker_blocks_are_found(self):
        self.assertEqual(len(docker_blocks()), 2)


class InstallerDockerShimTests(SimpleTestCase):
    def _shim(self, directory, name, body):
        path = Path(directory) / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)

    def _run(self, block, docker_present, compose_present,
             daemon_running=True, daemon_starts=True):
        with tempfile.TemporaryDirectory() as root:
            binary = Path(root) / "bin"
            binary.mkdir()
            calls = Path(root) / "calls.log"
            calls.write_text("")
            state = Path(root) / "daemon"
            state.write_text("up" if daemon_running else "down")
            for name in ("apt-get", "curl", "install", "tee", "dpkg", "chmod"):
                self._shim(binary, name, 'echo "%s $*" >> "$CALLS"\nexit 0' % name)
            self._shim(binary, "systemctl",
                       'echo "systemctl $*" >> "$CALLS"\n'
                       'if [ "$1" = "enable" ]; then printf %s "$STARTS" > "$DAEMON"; fi\nexit 0')
            self._shim(binary, "sudo",
                       'echo "sudo $*" >> "$CALLS"\nexec "$@"')
            if docker_present:
                compose_exit = 0 if compose_present else 1
                self._shim(binary, "docker",
                           'echo "docker $*" >> "$CALLS"\n'
                           'if [ "$1" = "compose" ]; then exit %d; fi\n'
                           'if [ "$1" = "info" ]; then\n'
                           '  [ "$(cat "$DAEMON")" = "up" ] && exit 0\n'
                           '  exit 1\n'
                           'fi\nexit 0' % compose_exit)
            script = Path(root) / "block.sh"
            script.write_text(block + "\n")
            environment = dict(os.environ)
            environment["CALLS"] = str(calls)
            environment["DAEMON"] = str(state)
            environment["STARTS"] = "up" if daemon_starts else "down"
            environment["PATH"] = str(binary) + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
            done = subprocess.run(["/bin/sh", str(script)], env=environment,
                                  capture_output=True, text=True, timeout=60)
            return done, calls.read_text()

    def test_an_existing_running_docker_is_left_alone(self):
        for block in docker_blocks():
            done, calls = self._run(block, docker_present=True, compose_present=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(SKIP_LINE, done.stdout)
            self.assertIn("docker compose version", calls)
            self.assertIn("docker info", calls)
            self.assertNotIn("apt-get", calls)
            self.assertNotIn("systemctl", calls)
            self.assertNotIn("curl", calls)
            self.assertNotIn(DEAD_DAEMON, done.stdout)

    def test_a_stopped_daemon_is_started_and_the_installer_continues(self):
        for block in docker_blocks():
            done, calls = self._run(block, docker_present=True, compose_present=True,
                                    daemon_running=False, daemon_starts=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertIn(SKIP_LINE, done.stdout)
            self.assertIn("sudo systemctl enable --now docker", calls)
            self.assertNotIn("apt-get", calls)
            self.assertNotIn(DEAD_DAEMON, done.stdout)

    def test_a_daemon_that_will_not_start_stops_the_installer(self):
        for block in docker_blocks():
            done, calls = self._run(block, docker_present=True, compose_present=True,
                                    daemon_running=False, daemon_starts=False)
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn("sudo systemctl enable --now docker", calls)
            self.assertIn(DEAD_DAEMON, done.stdout)
            self.assertNotIn("apt-get", calls)

    def test_a_docker_usable_without_sudo_is_left_alone(self):
        for block in docker_blocks():
            with tempfile.TemporaryDirectory() as root:
                binary = Path(root) / "bin"
                binary.mkdir()
                calls = Path(root) / "calls.log"
                calls.write_text("")
                self._shim(binary, "docker", 'echo "docker $*" >> "$CALLS"\nexit 0')
                self._shim(binary, "sudo", 'echo "sudo $*" >> "$CALLS"\nexit 1')
                self._shim(binary, "systemctl", 'echo "systemctl $*" >> "$CALLS"\nexit 1')
                script = Path(root) / "block.sh"
                script.write_text(block + "\n")
                environment = dict(os.environ)
                environment["CALLS"] = str(calls)
                environment["PATH"] = str(binary) + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
                done = subprocess.run(["/bin/sh", str(script)], env=environment,
                                      capture_output=True, text=True, timeout=60)
                self.assertEqual(done.returncode, 0, done.stdout)
                self.assertNotIn("sudo", calls.read_text())
                self.assertNotIn(DEAD_DAEMON, done.stdout)

    def test_a_missing_compose_plugin_is_installed(self):
        for block in docker_blocks():
            done, calls = self._run(block, docker_present=True, compose_present=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn(SKIP_LINE, done.stdout)
            self.assertIn("apt-get", calls)
            self.assertIn("sudo systemctl enable --now docker", calls)
            self.assertNotIn("systemctl stop", calls)
            self.assertNotIn("systemctl start", calls)

    def test_a_missing_docker_is_installed(self):
        for block in docker_blocks():
            done, calls = self._run(block, docker_present=False, compose_present=False)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertNotIn(SKIP_LINE, done.stdout)
            self.assertIn("apt-get", calls)
            self.assertIn("sudo systemctl enable --now docker", calls)
            self.assertNotIn("systemctl stop", calls)
