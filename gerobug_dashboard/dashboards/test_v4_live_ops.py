from pathlib import Path

from django.test import SimpleTestCase


def script_text():
    return (Path(__file__).resolve().parents[2] / "gerobug.sh").read_text()


class OperatorFilesSurviveTests(SimpleTestCase):
    def setUp(self):
        text = script_text()
        self.update = text[text.index("Gerobug Updater"):text.index("Gerobug Restarter")]
        self.restart = text[text.index("Gerobug Restarter"):text.index("Gerobug SSL Renew")]

    def test_the_signature_is_in_the_copied_list(self):
        copied = self.update[self.update.index("GEROBUG_COPIED=("):]
        copied = copied[:copied.index(")")]
        self.assertIn("gerobug_dashboard/gerocert/cert_signature", copied)

    def test_the_update_copies_the_signature_out_of_the_container(self):
        self.assertIn("docker cp $GEROBUG_DASHBOARD:/src/gerocert/cert_signature gerobug_dashboard/gerocert/", self.update)

    def test_the_restart_copies_operator_files_out_before_stopping(self):
        stop = self.restart.index("docker compose down")
        backup = self.restart[:stop]
        self.assertIn("docker container ls", backup)
        for line in ("docker cp $GEROBUG_DASHBOARD:/src/report_files gerobug_dashboard",
                     "docker cp $GEROBUG_DASHBOARD:/src/gerocert/cert_signature gerobug_dashboard/gerocert/",
                     "docker cp $GEROBUG_DASHBOARD:/src/static/templates gerobug_dashboard/static/",
                     "docker cp $GEROBUG_DASHBOARD:/src/static/logo.png gerobug_dashboard/static/",
                     "docker cp $GEROBUG_DASHBOARD:/src/static/logo.png gerobug_web/static/",
                     "docker cp $GEROBUG_DASHBOARD:/src/gerobug_host gerobug_dashboard"):
            self.assertIn(line, backup)

    def test_the_restart_backup_tolerates_a_missing_file(self):
        stop = self.restart.index("docker compose down")
        for line in self.restart[:stop].splitlines():
            if "docker cp $GEROBUG_DASHBOARD" in line:
                self.assertTrue(line.rstrip().endswith("|| true"), line)
