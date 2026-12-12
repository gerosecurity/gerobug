import ast
import inspect
import ssl
import time
from unittest import mock

from django.test import SimpleTestCase, TestCase

from geromail import gerofilter, geroparser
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

    SCREENED = ('Security Team', 'Admin Support', 'System', 'Secur1ty Team',
                'Support Desk', 'Sys Admin', 'System Notifications',
                'Nullbyte', 'Rootkit Hunter')

    KEPT = ('Alice Rivera', 'Bob Sec', 'Erin Audit', 'Carol H',
            'Jane Researcher', 'Mehmet', 'Badminton Pro')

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
