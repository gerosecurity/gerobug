import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from dashboards.models import (BlacklistRule, BugReport, CertificateData,
                               Personalization, ReportStatus, StaticRules)
from prerequisites.models import MailBox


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
        self.assertIn("docker compose ps -q dashboard", backup)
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
            if "docker cp $GEROBUG_DASHBOARD" not in line:
                continue
            if "/src/report_files" in line:
                continue
            self.assertTrue(line.rstrip().endswith("|| true"), line)


class SettingsFixture(TestCase):
    def setUp(self):
        Personalization.objects.get_or_create(personalize_id=1)
        BlacklistRule.objects.get_or_create(rule_id=1)
        StaticRules.objects.get_or_create(pk=1)
        CertificateData.objects.get_or_create(
            cert_id=1, defaults={"officer_name": "Officer", "officer_title": "Title"})
        MailBox.objects.create(mailbox_id=1, email="ops@example.com", password="pw", mailbox_status=1)
        self.admin = User.objects.create_superuser("admin-ops", "admin-ops@example.com", "x")
        self.client.force_login(self.admin)

    def notes(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]


class RejectedUploadTests(SettingsFixture):
    PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
           b"\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n\x2d\xb4"
           b"\x00\x00\x00\x00IEND\xaeB`\x82")
    ORIGINAL = b"ORIGINAL OPERATOR FILE"

    def setUp(self):
        super().setUp()
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory, True)
        self.base = Path(directory)
        (self.base / "static" / "templates").mkdir(parents=True)
        (self.base / "gerocert").mkdir(parents=True)
        self.guarded = {
            "report": self.base / "static" / "templates" / "Template_Report.docx",
            "nda": self.base / "static" / "templates" / "Template_NDA.pdf",
            "cert": self.base / "static" / "templates" / "Template_Cert.jpg",
            "signature": self.base / "gerocert" / "cert_signature",
            "logo": self.base / "static" / "logo.png",
        }
        for path in self.guarded.values():
            path.write_bytes(self.ORIGINAL)

    def post(self, data):
        with mock.patch("dashboards.views.BASE_DIR", str(self.base)), \
                mock.patch("gerocert.gerocert.generate_sample") as sample:
            response = self.client.post(reverse("setting"), data)
        return response, sample

    def assert_refused(self, data, message, keys):
        response, sample = self.post(data)
        self.assertRedirects(response, reverse("setting"), fetch_redirect_response=False)
        self.assertEqual(self.notes(response), [message])
        sample.assert_not_called()
        for key in keys:
            self.assertEqual(self.guarded[key].read_bytes(), self.ORIGINAL)

    def test_a_text_file_named_png_as_logo_is_refused_with_a_reason(self):
        self.assert_refused(
            {"company_name": "Gerobug",
             "company_logo": SimpleUploadedFile("logo.png", b"this is plain text", content_type="image/png")},
            "Only image file is allowed.", ["logo"])

    def test_a_text_file_named_png_as_signature_is_refused_with_a_reason(self):
        self.assert_refused(
            {"template_name": "Officer", "template_title": "Title",
             "template_signature": SimpleUploadedFile("sign.png", b"this is plain text", content_type="image/png")},
            "Only image file is allowed.", ["signature"])

    def test_a_text_file_named_jpg_as_certificate_template_is_refused_with_a_reason(self):
        self.assert_refused(
            {"template_cert": SimpleUploadedFile("cert.jpg", b"this is plain text", content_type="image/jpeg")},
            "Only image file is allowed.", ["cert"])

    def test_a_text_file_named_pdf_as_nda_template_is_refused_with_a_reason(self):
        self.assert_refused(
            {"template_nda": SimpleUploadedFile("nda.pdf", b"this is plain text", content_type="application/pdf")},
            "Only PDF is allowed.", ["nda"])

    def test_a_text_file_named_docx_as_report_template_is_refused_with_a_reason(self):
        self.assert_refused(
            {"template_report": SimpleUploadedFile("report.docx", b"this is plain text", content_type="application/octet-stream")},
            "Only DOCX is allowed.", ["report"])

    def test_a_valid_logo_still_replaces_the_file(self):
        response, sample = self.post(
            {"company_name": "Gerobug",
             "company_logo": SimpleUploadedFile("logo.png", self.PNG, content_type="image/png")})
        self.assertRedirects(response, reverse("setting"), fetch_redirect_response=False)
        self.assertIn("Company Identity updated successfully!", self.notes(response))
        self.assertEqual(self.guarded["logo"].read_bytes(), self.PNG)
        sample.assert_called_once()

    def test_a_valid_signature_still_replaces_the_file(self):
        response, _ = self.post(
            {"template_name": "New Officer", "template_title": "New Title",
             "template_signature": SimpleUploadedFile("sign.png", self.PNG, content_type="image/png")})
        self.assertIn("Certificate Data updated successfully!", self.notes(response))
        self.assertEqual(self.guarded["signature"].read_bytes(), self.PNG)
        self.assertEqual(CertificateData.objects.get(cert_id=1).officer_name, "New Officer")

    def test_a_company_name_without_a_logo_still_saves(self):
        response, _ = self.post({"company_name": "Renamed"})
        self.assertIn("Company Identity updated successfully!", self.notes(response))
        self.assertEqual(Personalization.objects.get(personalize_id=1).company_name, "Renamed")
        self.assertEqual(self.guarded["logo"].read_bytes(), self.ORIGINAL)

    def test_an_unrelated_post_does_not_report_upload_errors(self):
        response, _ = self.post({"max_counter": 11, "buffer_monitor": 61, "buffer_blacklist": 3601})
        self.assertEqual(self.notes(response), ["Blacklist rule updated successfully!"])
        for path in self.guarded.values():
            self.assertEqual(path.read_bytes(), self.ORIGINAL)


class SettingsHelpTextTests(SettingsFixture):
    def test_the_override_help_line_is_not_muted(self):
        html = self.client.get(reverse("setting")).content.decode()
        self.assertNotIn("form-text text-muted", html)
        self.assertIn('<small class="form-text">', html)


class KanbanRefusalReasonTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username="reviewer-kanban", password="x")
        self.client.force_login(self.user)
        MailBox.objects.create(mailbox_id=1, email="ops@example.com", password="pw", mailbox_status=0)
        self.report = BugReport.objects.create(
            report_id="KB12CD34EF56",
            report_datetime=timezone.now(),
            hunter_email="hunter@example.com",
            report_reviewer="reviewer",
            report_summary="s",
            report_severitytype="",
            report_status=7,
        )

    def move(self, new_status, report_id="KB12CD34EF56"):
        with mock.patch("dashboards.views.geroparser.check_mailbox_status", return_value=False), \
                mock.patch("dashboards.views.threading.Thread") as thread:
            response = self.client.post(reverse("kanban_move", kwargs={"id": report_id}),
                                        {"new_status": new_status})
        return response, thread

    def test_an_illegal_source_status_explains_the_rule_even_without_a_mailbox(self):
        response, thread = self.move(2)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "report cannot be moved from its current status")
        thread.assert_not_called()
        self.report.refresh_from_db()
        self.assertEqual(self.report.report_status, 7)

    def test_a_legal_move_without_a_mailbox_still_returns_409(self):
        self.report.report_status = 1
        self.report.save()
        response, thread = self.move(2)
        self.assertEqual(response.status_code, 409)
        thread.assert_not_called()
        self.report.refresh_from_db()
        self.assertEqual(self.report.report_status, 1)

    def test_an_unknown_report_is_404(self):
        response, _ = self.move(2, report_id="ZZ99ZZ99ZZ99")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"], "unknown report")


class SendCalculationsNeedsSeverityTests(TestCase):
    STATUS_NAMES = ["Not Valid", "Need To Review", "In Review", "Fixing", "Fixing (Retest)",
                    "Bounty Calculation", "Bounty in Process", "Completed"]
    MESSAGE = "Set the severity before sending the bounty calculation."

    def setUp(self):
        for index, name in enumerate(self.STATUS_NAMES):
            ReportStatus.objects.get_or_create(status_id=index, defaults={"status_name": name})
        Personalization.objects.get_or_create(personalize_id=1)
        MailBox.objects.create(mailbox_id=1, email="ops@example.com", password="pw", mailbox_status=1)
        self.admin = User.objects.create_superuser("admin-sev", "admin-sev@example.com", "x")
        self.client.force_login(self.admin)
        self.report = BugReport.objects.create(
            report_id="SV12CD34EF56",
            report_datetime=timezone.now(),
            hunter_email="hunter@example.com",
            report_reviewer="reviewer",
            report_title="Test finding",
            report_summary="s",
            report_severity=0,
            report_severitytype="",
            report_status=5,
        )

    def send(self):
        with mock.patch("dashboards.views.geroparser.check_mailbox_status", return_value=True), \
                mock.patch("dashboards.views.geroparser.company_action") as action, \
                mock.patch("dashboards.views.threading.Thread") as thread:
            response = self.client.post(
                reverse("form_handler", kwargs={"id": self.report.report_id, "complete": "0"}),
                {"reasons": "The bounty is calculated as agreed."})
        return response, action, thread

    def notes(self, response):
        return [str(m) for m in get_messages(response.wsgi_request)]

    ZERO_VECTOR = "CVSS:3.1/AV:P/AC:H/PR:H/UI:R/S:U/C:N/I:N/A:N"

    def set_severity(self, severity, vector):
        BugReport.objects.filter(report_id=self.report.report_id).update(
            report_severity=severity, report_severitystring=vector)
        self.report.refresh_from_db()

    def test_a_real_vector_scoring_zero_still_sends(self):
        self.set_severity(0, self.ZERO_VECTOR)
        response, _, thread = self.send()
        self.assertNotIn(self.MESSAGE, self.notes(response))
        thread.assert_called_once()

    def test_a_blank_vector_and_a_zero_score_is_refused(self):
        self.set_severity(0, "   ")
        response, action, thread = self.send()
        self.assertIn(self.MESSAGE, self.notes(response))
        action.assert_not_called()
        thread.assert_not_called()

    def test_the_page_does_not_explain_the_rule_for_a_real_zero_vector(self):
        self.set_severity(0, self.ZERO_VECTOR)
        html = self.client.get(reverse("report_detail", kwargs={"pk": self.report.report_id})).content.decode()
        self.assertNotIn(self.MESSAGE, html)

    def test_the_page_explains_the_rule_for_a_blank_vector(self):
        self.set_severity(0, "   ")
        html = self.client.get(reverse("report_detail", kwargs={"pk": self.report.report_id})).content.decode()
        self.assertIn(self.MESSAGE, html)

    def test_severity_zero_is_refused_and_sends_nothing(self):
        response, action, thread = self.send()
        self.assertRedirects(response,
                             reverse("report_detail", kwargs={"pk": self.report.report_id}),
                             fetch_redirect_response=False)
        self.assertIn(self.MESSAGE, self.notes(response))
        action.assert_not_called()
        thread.assert_not_called()
        self.report.refresh_from_db()
        self.assertEqual(self.report.report_status, 5)

    def test_a_set_severity_still_sends(self):
        self.set_severity(7.5, "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:N")
        response, _, thread = self.send()
        self.assertNotIn(self.MESSAGE, self.notes(response))
        thread.assert_called_once()

    def test_the_report_page_explains_the_rule_at_severity_zero(self):
        html = self.client.get(reverse("report_detail", kwargs={"pk": self.report.report_id})).content.decode()
        self.assertIn(self.MESSAGE, html)

    def test_the_report_page_does_not_explain_the_rule_once_a_severity_is_set(self):
        self.set_severity(7.5, "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:N")
        html = self.client.get(reverse("report_detail", kwargs={"pk": self.report.report_id})).content.decode()
        self.assertNotIn(self.MESSAGE, html)


class ChangelogTests(SimpleTestCase):
    LINES = [
        "HTML-only emails (common from Gmail and Outlook rich text) are read correctly when each field is in its own paragraph.",
        "The mail worker connects to the IMAP port set in Settings instead of always 993.",
        "The uploaded certificate signature is kept on Update and Restart.",
        "Certificate attachments are sent as image/jpeg.",
        "A rejected logo, signature or template upload now shows why.",
        "Display names containing a reserved word such as admin, security, support or system are replaced with hunter-xxxxxx.",
        "Install no longer reinstalls or restarts Docker when Docker and the compose plugin are already installed, and starts the Docker service if it is stopped.",
        "Send Calculations is refused until the report has a severity, and bounty emails show \"Not set\" instead of 0.0.",
        "The withdrawal confirmation no longer asks the hunter to reply, because replies to a withdrawn report are refused.",
        "A refused Kanban move explains the status rule even when the mailbox is not connected.",
    ]

    def changelog(self):
        return (Path(__file__).resolve().parents[2] / "CHANGELOG.md").read_text(encoding="utf-8")

    def unreleased(self):
        text = self.changelog()
        section = text[text.index("## Unreleased"):]
        following = section.find("\n## ", 1)
        if following != -1:
            section = section[:following]
        return " ".join(section.split())

    def test_every_v4_live_fix_is_listed_under_unreleased(self):
        section = self.unreleased()
        for line in self.LINES:
            self.assertIn(line, section)

    def test_the_dropped_reconnect_is_not_announced(self):
        self.assertNotIn("renews an expired IMAP session", self.unreleased())

    def test_the_unreleased_section_has_no_long_dashes(self):
        section = self.unreleased()
        self.assertNotIn("\u2014", section)
        self.assertNotIn("\u2013", section)
class SingleDashboardContainerTests(SimpleTestCase):
    LOOKUP = "docker compose ps -q dashboard"
    MANY_RESTART = "More than one dashboard container matched. Restart stopped; nothing was changed."
    MANY_UPDATE = "More than one dashboard container matched. Update stopped; nothing was changed."
    COPY_RESTART = "Could not copy the report files out of the running dashboard. Restart stopped; nothing was changed."
    COPY_UPDATE = "Could not copy the report files out of the running dashboard. Update stopped; nothing was changed."

    def setUp(self):
        text = script_text()
        self.update = text[text.index("Gerobug Updater"):text.index("Gerobug Restarter")]
        self.restart = text[text.index("Gerobug Restarter"):text.index("Gerobug SSL Renew")]

    def test_no_branch_greps_the_container_list_for_the_dashboard(self):
        for section in (self.update, self.restart):
            self.assertNotIn("(_|-){1}dashboard", section)

    def test_both_sections_look_the_dashboard_up_with_compose_ps(self):
        self.assertIn(self.LOOKUP, self.update)
        self.assertIn(self.LOOKUP, self.restart)

    def test_both_sections_refuse_more_than_one_match(self):
        self.assertIn(self.MANY_UPDATE, self.update)
        self.assertIn(self.MANY_RESTART, self.restart)

    def test_the_restart_refuses_more_than_one_match_before_stopping(self):
        self.assertLess(self.restart.index(self.MANY_RESTART),
                        self.restart.index("docker compose down"))

    def test_the_update_refuses_more_than_one_match_before_pulling(self):
        self.assertLess(self.update.index(self.MANY_UPDATE),
                        self.update.index("docker compose down"))

    def test_a_failing_report_files_copy_stops_both_actions(self):
        self.assertIn(self.COPY_UPDATE, self.update)
        self.assertIn(self.COPY_RESTART, self.restart)

    def test_the_report_files_copy_is_not_tolerated_with_or_true(self):
        for section in (self.update, self.restart):
            for line in section.splitlines():
                if "/src/report_files" in line and "docker cp" in line:
                    self.assertNotIn("|| true", line, line)

    def test_the_other_copies_still_tolerate_a_missing_file_on_restart(self):
        stop = self.restart.index("docker compose down")
        for line in self.restart[:stop].splitlines():
            if "docker cp" not in line or "/src/report_files" in line:
                continue
            if "GEROBUG_DASHBOARD" in line:
                self.assertTrue(line.rstrip().endswith("|| true"), line)

    def test_the_success_line_follows_the_copies(self):
        for section in (self.update, self.restart):
            self.assertIn("copied out of the running", section)

    def test_the_copy_failure_is_refused_before_stopping(self):
        self.assertLess(self.restart.index(self.COPY_RESTART),
                        self.restart.index("docker compose down"))
        self.assertLess(self.update.index(self.COPY_UPDATE),
                        self.update.index("docker compose down"))
class DashboardLookupShimTests(SimpleTestCase):
    def section(self, name, following):
        text = script_text()
        return text[text.index(name):text.index(following)]

    def copy_block(self, section):
        start = section.index('echo "BACKUP CURRENT FILES"')
        start = section.index("\n", start) + 1
        return section[start:section.index("docker compose down")]

    def lookup_block(self, section):
        start = section.index("GEROBUG_DASHBOARD=$(")
        return section[start:section.index('echo "PULL LATEST UPDATES"', start)]

    def blocks(self):
        update = self.section("Gerobug Updater", "Gerobug Restarter")
        restart = self.section("Gerobug Restarter", "Gerobug SSL Renew")
        return {
            "restart": (self.copy_block(restart),
                        "Restart stopped; nothing was changed.", 0),
            "update": (self.lookup_block(update) + "\n" + self.copy_block(update),
                       "Update stopped; nothing was changed.", 1),
        }

    def _shim(self, directory, name, body):
        path = Path(directory) / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)

    def _run(self, block, ids, failing_copy=None):
        with tempfile.TemporaryDirectory() as root:
            binary = Path(root) / "bin"
            binary.mkdir()
            calls = Path(root) / "calls.log"
            calls.write_text("")
            self._shim(binary, "docker",
                       'echo "docker $*" >> "$CALLS"\n'
                       'if [ "$1" = "compose" ] && [ "$2" = "ps" ]; then printf %s "$IDS"; exit 0; fi\n'
                       'if [ "$1" = "cp" ]; then\n'
                       '  case "$2" in *"$FAILCOPY") exit 1;; esac\n'
                       '  exit 0\n'
                       'fi\nexit 0')
            self._shim(binary, "sleep", "exit 0")
            script = Path(root) / "block.sh"
            script.write_text("GEROBUG_DASHBOARD=\n" + block + "\n")
            environment = dict(os.environ)
            environment["CALLS"] = str(calls)
            environment["IDS"] = ids
            environment["FAILCOPY"] = failing_copy or "no-such-path"
            environment["PATH"] = str(binary) + os.pathsep + "/usr/bin" + os.pathsep + "/bin"
            done = subprocess.run(["/bin/bash", str(script)], cwd=root, env=environment,
                                  capture_output=True, text=True, timeout=60)
            return done, calls.read_text()

    def test_one_container_copies_everything_and_succeeds(self):
        for label, (block, _, _) in self.blocks().items():
            with self.subTest(section=label):
                done, calls = self._run(block, "abc123\n")
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("docker cp abc123:/src/report_files", calls)
                self.assertIn("copied out of the running", done.stdout)

    def test_two_containers_stop_the_action_before_any_copy(self):
        for label, (block, tail, _) in self.blocks().items():
            with self.subTest(section=label):
                done, calls = self._run(block, "abc123\ndef456\n")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("More than one dashboard container matched. " + tail,
                              done.stdout)
                self.assertNotIn("docker cp", calls)

    def test_a_failing_report_files_copy_stops_the_action(self):
        for label, (block, tail, _) in self.blocks().items():
            with self.subTest(section=label):
                done, calls = self._run(block, "abc123\n",
                                        failing_copy=":/src/report_files")
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn("Could not copy the report files out of the running "
                              "dashboard. " + tail, done.stdout)
                self.assertNotIn("copied out of the running", done.stdout)

    def test_no_container_keeps_each_sections_own_behaviour(self):
        for label, (block, _, code) in self.blocks().items():
            with self.subTest(section=label):
                done, calls = self._run(block, "")
                self.assertEqual(done.returncode, code, done.stdout + done.stderr)
                self.assertNotIn("docker cp", calls)


class UpdateRefusesBeforeThePullTests(SimpleTestCase):

    REFUSAL = "Could not copy the report files out of the running dashboard. Update stopped; nothing was changed."

    def test_the_report_files_are_copied_out_before_the_pull(self):
        text = script_text()
        self.assertEqual(text.count(self.REFUSAL), 1)
        self.assertLess(text.index(self.REFUSAL), text.index("git merge --ff-only"))

    def test_a_working_docker_without_sudo_is_left_alone(self):
        text = script_text()
        self.assertNotIn("if ! sudo docker info > /dev/null 2>&1; then", text)
        self.assertIn("if ! docker info > /dev/null 2>&1 && ! sudo docker info > /dev/null 2>&1; then", text)

    def test_the_script_runs_from_its_own_directory(self):
        text = script_text()
        line = 'cd "$(dirname "$(readlink -f "$0")")" || exit 1'
        self.assertIn(line, text)
        self.assertLess(text.index(line), text.index("docker compose"))
