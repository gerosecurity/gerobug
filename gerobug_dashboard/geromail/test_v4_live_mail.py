import ast
import email
import inspect
import os
import shutil
import ssl
import tempfile
import time
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from geromail import gerofilter, geromailer, geroparser, mail_templates
from prerequisites.models import MailBox


GMAIL_RICH_TEXT = (
    '<div dir="ltr"><p>TYPE: IDOR</p>'
    '<p>ENDPOINT: https://app.example.com/a</p>'
    '<p>SUMMARY: A long enough summary text here</p></div>'
)

OUTLOOK_RICH_TEXT = (
    '<p class=MsoNormal>TYPE=IDOR<o:p></o:p></p>'
    '<p class=MsoNormal>ENDPOINT=https://app.example.com/a<o:p></o:p></p>'
    '<p class=MsoNormal>SUMMARY=A long enough summary text here<o:p></o:p></p>'
)

LIST_RICH_TEXT = (
    '<ul><li>TYPE: IDOR</li>'
    '<li>ENDPOINT: https://app.example.com/a</li>'
    '<li>SUMMARY: A long enough summary text here</li></ul>'
)

TABLE_RICH_TEXT = (
    '<table><tr><td>TYPE: IDOR</td></tr>'
    '<tr><td>ENDPOINT: https://app.example.com/a</td></tr>'
    '<tr><td>SUMMARY: A long enough summary text here</td></tr></table>'
)

HEADING_RICH_TEXT = (
    '<h1>TYPE: IDOR</h1>'
    '<h3>ENDPOINT: https://app.example.com/a</h3>'
    '<blockquote>SUMMARY: A long enough summary text here</blockquote>'
)


class HtmlOnlyBodyTests(SimpleTestCase):

    def _parse(self, html):
        return gerofilter.parse_body(geroparser.rm_html_tags(html))

    def test_gmail_paragraph_body_yields_every_field(self):
        atk_type, endpoint, summary = self._parse(GMAIL_RICH_TEXT)
        self.assertEqual(atk_type, 'IDOR')
        self.assertEqual(endpoint, 'https://app.example.com/a')
        self.assertEqual(summary, 'A long enough summary text here')

    def test_outlook_paragraph_body_yields_every_field(self):
        atk_type, endpoint, summary = self._parse(OUTLOOK_RICH_TEXT)
        self.assertEqual(atk_type, 'IDOR')
        self.assertEqual(endpoint, 'https://app.example.com/a')
        self.assertEqual(summary, 'A long enough summary text here')

    def test_list_body_yields_every_field(self):
        atk_type, endpoint, summary = self._parse(LIST_RICH_TEXT)
        self.assertEqual(atk_type, 'IDOR')
        self.assertEqual(endpoint, 'https://app.example.com/a')
        self.assertEqual(summary, 'A long enough summary text here')

    def test_table_body_yields_every_field(self):
        atk_type, endpoint, summary = self._parse(TABLE_RICH_TEXT)
        self.assertEqual(atk_type, 'IDOR')
        self.assertEqual(endpoint, 'https://app.example.com/a')
        self.assertEqual(summary, 'A long enough summary text here')

    def test_heading_and_quote_body_yields_every_field(self):
        atk_type, endpoint, summary = self._parse(HEADING_RICH_TEXT)
        self.assertEqual(atk_type, 'IDOR')
        self.assertEqual(endpoint, 'https://app.example.com/a')
        self.assertEqual(summary, 'A long enough summary text here')

    def test_block_closers_become_line_breaks(self):
        self.assertEqual(geroparser.rm_html_tags('a</p>b'), 'a\nb')
        self.assertEqual(geroparser.rm_html_tags('a</li>b'), 'a\nb')
        self.assertEqual(geroparser.rm_html_tags('a</tr>b'), 'a\nb')
        self.assertEqual(geroparser.rm_html_tags('a</h2>b'), 'a\nb')
        self.assertEqual(geroparser.rm_html_tags('a</blockquote>b'), 'a\nb')
        self.assertEqual(geroparser.rm_html_tags('a</table>b'), 'a\nb')

    def test_unterminated_block_closer_run_is_linear(self):
        payload = '</p' * ((200 * 1024) // 3)
        started = time.process_time()
        geroparser.rm_html_tags(payload)
        elapsed = time.process_time() - started
        self.assertLess(elapsed, 1.0, '{0:.3f}s'.format(elapsed))


class ImapPortTests(TestCase):

    def _connect_with(self, port):
        mailbox = MailBox.objects.create(mailbox_id=1, email='bounty@example.com',
                                         mailbox_imap='mail.example.com',
                                         mailbox_imap_port=port)
        with mock.patch.object(geroparser.imaplib, 'IMAP4_SSL') as connect:
            geroparser._connect(mailbox)
        return connect

    def test_configured_port_is_used(self):
        connect = self._connect_with(3993)
        self.assertEqual(connect.call_args.args, ('mail.example.com', 3993))
        self.assertEqual(connect.call_args.kwargs['timeout'], 30)
        context = connect.call_args.kwargs['ssl_context']
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_missing_port_falls_back_to_993(self):
        self.assertEqual(self._connect_with(0).call_args.args,
                         ('mail.example.com', 993))

    def test_the_worker_connect_path_uses_the_helper(self):
        self.assertIn('_connect(mailbox)', inspect.getsource(geroparser.run))

    def test_no_imap_connection_omits_the_port(self):
        source = inspect.getsource(geroparser)
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.Call):
                continue
            name = getattr(node.func, 'attr', None)
            if name != 'IMAP4_SSL':
                continue
            self.assertGreaterEqual(len(node.args), 2, ast.dump(node))


class ReservedDisplayNameTests(TestCase):

    SCREENED = ('Security Team', 'Admin Support', 'Sys Admin', 'System',
                'Secur1ty Team', 'Support Desk', 'System Notifications',
                'root', 'Root Access', 'Null')

    KEPT = ('Alice Rivera', 'Bob Sec', 'Erin Audit', 'Carol H',
            'Jane Researcher', 'Mehmet',
            'Padmini Rao', 'Dewi Padmini', 'Badminton Pro',
            'Rooth Simbolon', 'Tom Roote', 'Nulla Rossi',
            'Nadia Nullman', 'Rootkit Hunter', 'Nullbyte')

    def test_names_containing_a_reserved_word_are_replaced(self):
        for name in self.SCREENED:
            with self.subTest(name=name):
                self.assertTrue(
                    geroparser.public_hunter_name('h@example.com', name).startswith('hunter-'))

    def test_ordinary_names_are_kept(self):
        for name in self.KEPT:
            with self.subTest(name=name):
                self.assertEqual(geroparser.public_hunter_name('h@example.com', name), name)

    def test_short_reserved_words_only_match_exactly(self):
        self.assertTrue(
            geroparser.public_hunter_name('h@example.com', 'me').startswith('hunter-'))
        self.assertEqual(
            geroparser.public_hunter_name('h@example.com', 'Mehmet Demir'), 'Mehmet Demir')

    def test_a_four_or_five_letter_reserved_word_needs_a_whole_word(self):
        for name in ('admin', 'Admin Rao', 'the root', 'Null Pointer'):
            with self.subTest(name=name):
                self.assertTrue(
                    geroparser.public_hunter_name('h@example.com', name).startswith('hunter-'))
        for name in ('Padmini Rao', 'Rooth Simbolon', 'Nulla Rossi', 'Administrating Co'):
            with self.subTest(name=name):
                self.assertEqual(
                    geroparser.public_hunter_name('h@example.com', name), name)

    def test_the_look_alike_variant_also_screens_a_whole_word(self):
        self.assertTrue(
            geroparser.public_hunter_name('h@example.com', 'adm1n').startswith('hunter-'))
        self.assertEqual(
            geroparser.public_hunter_name('h@example.com', 'Padm1ni Rao'), 'Padm1ni Rao')

    def test_a_long_reserved_word_still_matches_a_substring(self):
        for name in ('Secur1ty Team', 'MySecurityCo', 'Administrator Jane',
                     'TheSupportGuy', 'Systems Of Things'):
            with self.subTest(name=name):
                self.assertTrue(
                    geroparser.public_hunter_name('h@example.com', name).startswith('hunter-'))

    def test_words_are_split_on_anything_that_is_not_a_letter_or_digit(self):
        for name in ('ops.admin', 'root_user', 'team-null'):
            with self.subTest(name=name):
                self.assertTrue(
                    geroparser.public_hunter_name('h@example.com', name).startswith('hunter-'))


class AttachmentHeaderTests(TestCase):

    def setUp(self):
        closer = mock.patch.object(geromailer.connection, 'close')
        closer.start()
        self.addCleanup(closer.stop)

    def _send(self, code, cert_bytes=None):
        from dashboards.models import BugReport
        report, _ = BugReport.objects.get_or_create(
            report_id='AB12CD34EF56',
            defaults=dict(
                report_datetime=timezone.now(),
                hunter_email='hunter@example.com', report_reviewer='reviewer',
                report_title='Test finding', report_endpoint='https://example.com/a',
                report_attack='XSS', report_summary='summary', report_severity=7.5,
                report_severitytype='', report_status=6))
        MailBox.objects.get_or_create(
            mailbox_id=1,
            defaults=dict(email='bounty@example.com', password='secret',
                          mailbox_smtp='smtp.example.com', mailbox_smtp_port=465))
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        os.makedirs(os.path.join(media, report.report_id))
        with open(os.path.join(media, report.report_id,
                               report.report_id + '-C.jpg'), 'wb') as fp:
            fp.write(cert_bytes or b'\xff\xd8\xff\xd9')
        sent = []

        class Recorder:
            def __init__(self, *a, **kw):
                pass

            def login(self, *a):
                return None

            def sendmail(self, sender, destination, text):
                sent.append(text)

            def close(self):
                return None

        with mock.patch.object(geromailer, 'MEDIA_ROOT', media), \
                mock.patch.object(geromailer.smtplib, 'SMTP_SSL', Recorder):
            geromailer.write_mail(
                code, [report.report_id, report.report_title, 6, 'note', 7.5],
                'hunter@example.com')
        self.assertTrue(sent)
        return email.message_from_bytes(sent[0].encode('utf-8'))

    def _parts(self, message):
        return [part for part in message.walk()
                if part.get_filename() is not None]

    def test_certificate_is_sent_as_an_image(self):
        message = self._send(704)
        parts = self._parts(message)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].get_content_type(), 'image/jpeg')
        self.assertTrue(parts[0].get_filename().endswith('-C.jpg'))

    def test_nda_is_sent_as_a_pdf(self):
        message = self._send(703)
        parts = self._parts(message)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].get_content_type(), 'application/pdf')
        self.assertTrue(parts[0].get_filename().endswith('.pdf'))

    def test_no_invalid_decomposition_header_is_sent(self):
        for code in (703, 704):
            with self.subTest(code=code):
                message = self._send(code)
                for part in message.walk():
                    self.assertIsNone(part.get('Content-Decomposition'))
                    if part.get_filename() is not None:
                        self.assertEqual(
                            len(part.get_all('Content-Disposition') or []), 1)

    def test_the_source_carries_no_decomposition_header(self):
        self.assertNotIn('Content-Decomposition',
                         inspect.getsource(geromailer))


class SeverityNotSetTests(TestCase):

    def setUp(self):
        closer = mock.patch.object(geromailer.connection, 'close')
        closer.start()
        self.addCleanup(closer.stop)
        MailBox.objects.get_or_create(
            mailbox_id=1,
            defaults=dict(email='bounty@example.com', password='secret',
                          mailbox_smtp='smtp.example.com', mailbox_smtp_port=465))

    def _body(self, code, severity, vector=''):
        from dashboards.models import BugReport
        BugReport.objects.get_or_create(
            report_id='AB12CD34EF56',
            defaults=dict(
                report_datetime=timezone.now(),
                hunter_email='hunter@example.com', report_reviewer='reviewer',
                report_title='Test finding', report_endpoint='https://example.com/a',
                report_attack='XSS', report_summary='summary',
                report_severity=severity, report_severitytype='', report_status=5))
        BugReport.objects.filter(report_id='AB12CD34EF56').update(
            report_severity=severity, report_severitystring=vector)
        sent = []

        class Recorder:
            def __init__(self, *a, **kw):
                pass

            def login(self, *a):
                return None

            def sendmail(self, sender, destination, text):
                sent.append(text)

            def close(self):
                return None

        with mock.patch.object(geromailer.smtplib, 'SMTP_SSL', Recorder):
            geromailer.write_mail(
                code, ['AB12CD34EF56', 'Test finding', 5, 'note', severity],
                'hunter@example.com')
        self.assertTrue(sent)
        text = sent[0].replace('=\r\n', '').replace('=\n', '').replace('=3D', '=')
        return text

    ZERO_VECTOR = 'CVSS:3.1/AV:P/AC:H/PR:H/UI:R/S:U/C:N/I:N/A:N'

    def test_no_vector_and_a_zero_score_reads_not_set(self):
        for code in (702, 706):
            with self.subTest(code=code):
                body = self._body(code, 0.0)
                self.assertIn('Determined Severity: <b>Not set</b>', body)
                self.assertNotIn('0.0', body)

    def test_a_blank_vector_and_a_zero_score_reads_not_set(self):
        body = self._body(702, 0.0, vector='   ')
        self.assertIn('Determined Severity: <b>Not set</b>', body)

    def test_a_real_vector_scoring_zero_reads_zero(self):
        body = self._body(702, 0.0, vector=self.ZERO_VECTOR)
        self.assertIn('Determined Severity: <b>0.0</b>', body)
        self.assertNotIn('Not set', body)

    def test_a_real_vector_scoring_zero_shows_its_vector(self):
        body = self._body(702, 0.0, vector=self.ZERO_VECTOR)
        self.assertIn('Severity String: <b>' + self.ZERO_VECTOR + '</b>', body)

    def test_a_real_severity_is_still_shown(self):
        body = self._body(702, 7.5, vector='CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:N')
        self.assertIn('Determined Severity: <b>7.5</b>', body)
        self.assertNotIn('Not set', body)

    def test_an_empty_severity_string_still_reads_a_dash(self):
        body = self._body(702, 0.0)
        self.assertIn('Severity String: <b>-</b>', body)

    def test_the_helper_states_the_rule(self):
        self.assertTrue(geromailer.severity_is_unset('', 0))
        self.assertTrue(geromailer.severity_is_unset('  ', '0.0'))
        self.assertTrue(geromailer.severity_is_unset(None, None))
        self.assertFalse(geromailer.severity_is_unset(self.ZERO_VECTOR, 0))
        self.assertFalse(geromailer.severity_is_unset('', 7.5))


class WithdrawWordingTests(SimpleTestCase):

    def test_212_subject_invites_no_reply(self):
        self.assertEqual(mail_templates.subjectlist[212], 'Report Withdrawn: ~ID~')
        self.assertNotIn('COMMENT_', mail_templates.subjectlist[212])

    def test_212_body_points_at_the_program_team(self):
        body = mail_templates.messagelist[212]
        self.assertNotIn('COMMENT_', body)
        self.assertNotIn('reply to this email', body.lower())
        self.assertIn('new SUBMIT', body)
        self.assertIn('Rules page', body)
        self.assertEqual(body.count('SUBMIT'), 1)

    def test_412_keeps_its_comment_subject(self):
        self.assertEqual(mail_templates.subjectlist[412],
                         'COMMENT_~ID~ | Withdrawal Not Possible: ~ID~')


class SpacedReservedWordTests(TestCase):

    SCREENED = ('A d m i n', 'a.d.m.i.n', 'Ad-m-in', 'r o o t', 'R.O.O.T', 'N u l l', 'n-u-l-l')

    def test_a_reserved_word_spelled_with_separators_is_still_screened(self):
        for name in self.SCREENED:
            with self.subTest(name=name):
                self.assertTrue(
                    geroparser.public_hunter_name('h@example.com', name).startswith('hunter-'))

    def test_names_that_only_contain_the_letters_are_still_kept(self):
        for name in ('Padmini Rao', 'Rootkit Hunter', 'Nullbyte', 'Administrating Co'):
            with self.subTest(name=name):
                self.assertEqual(geroparser.public_hunter_name('h@example.com', name), name)
