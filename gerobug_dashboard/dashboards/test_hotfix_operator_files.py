from pathlib import Path

from django.test import SimpleTestCase


def script_text():
    return (Path(__file__).resolve().parents[2] / "gerobug.sh").read_text(encoding="utf-8").replace("\r\n", "\n")


def section(start, end):
    text = script_text()
    begin = text.index(start)
    return text[begin:text.index(end, begin)]


class OperatorFilesSurviveTests(SimpleTestCase):

    RESTART_REFUSAL = "Could not copy the report files out of the running dashboard. Restart stopped; nothing was changed."
    UPDATE_REFUSAL = "Could not copy the report files out of the running dashboard. Update stopped; nothing was changed."

    def test_the_script_runs_from_its_own_directory(self):
        text = script_text()
        line = 'cd "$(dirname "$(readlink -f "$0")")" || exit 1'
        self.assertIn(line, text)
        self.assertLess(text.index(line), text.index("docker "))

    def test_restart_copies_the_report_files_out_before_stopping(self):
        restart = section("Gerobug Restarter", "Gerobug SSL Renew")
        self.assertIn(self.RESTART_REFUSAL, restart)
        self.assertLess(restart.index("docker cp $GEROBUG_DASHBOARD:/src/report_files"), restart.index("docker compose down"))
        self.assertLess(restart.index("docker cp $GEROBUG_DASHBOARD:/src/gerocert/cert_signature"), restart.index("docker compose down"))

    def test_update_copies_the_report_files_out_before_the_pull(self):
        update = section("Gerobug Updater", "Gerobug Restarter")
        self.assertIn(self.UPDATE_REFUSAL, update)
        self.assertLess(update.index("docker cp $GEROBUG_DASHBOARD:/src/report_files"), update.index("git pull"))
        self.assertIn("docker cp $GEROBUG_DASHBOARD:/src/gerocert/cert_signature", update)

    def test_the_report_files_copy_is_never_tolerated_with_or_true(self):
        for line in script_text().splitlines():
            if "docker cp" in line and "/src/report_files" in line:
                self.assertNotIn("|| true", line)

    def test_the_dashboard_is_found_through_compose(self):
        text = script_text()
        self.assertNotIn("docker container ls | grep -E '(_|-){1}dashboard'", text)
        self.assertEqual(text.count("More than one dashboard container matched."), 2)


class InstallerLeavesDockerAloneTests(SimpleTestCase):

    def test_both_install_branches_skip_a_working_docker(self):
        text = script_text()
        self.assertEqual(text.count("if command -v docker > /dev/null 2>&1 && docker compose version > /dev/null 2>&1; then"), 2)
        self.assertEqual(text.count("Docker is already installed, skipping Docker setup."), 2)

    def test_the_installer_never_stops_or_restarts_docker(self):
        text = script_text()
        self.assertNotIn("systemctl stop docker", text)
        self.assertNotIn("systemctl restart docker", text)
        self.assertNotIn("systemctl start docker", text)
        for line in text.splitlines():
            if "systemctl" in line:
                self.assertIn("sudo systemctl", line)

    def test_a_docker_usable_without_sudo_counts_as_running(self):
        text = script_text()
        self.assertNotIn("if ! sudo docker info > /dev/null 2>&1; then", text)
        self.assertEqual(text.count("if ! docker info > /dev/null 2>&1 && ! sudo docker info > /dev/null 2>&1; then"), 4)
