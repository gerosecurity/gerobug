import email
import time

from django.test import SimpleTestCase

from geromail import gerofilter, geroparser


def plain_message(body):
    raw = ('From: hunter@example.com\r\n'
           'Subject: SUBMIT adversarial\r\n'
           'Content-Type: text/plain; charset=utf-8\r\n'
           '\r\n' + body)
    return email.message_from_bytes(raw.encode())


def alternative_message(plain, html):
    raw = ('From: hunter@example.com\r\n'
           'Subject: SUBMIT adversarial\r\n'
           'MIME-Version: 1.0\r\n'
           'Content-Type: multipart/alternative; boundary=bb\r\n'
           '\r\n'
           '--bb\r\n'
           'Content-Type: text/plain; charset=utf-8\r\n'
           '\r\n' + plain + '\r\n'
           '--bb\r\n'
           'Content-Type: text/html; charset=utf-8\r\n'
           '\r\n' + html + '\r\n'
           '--bb--\r\n')
    return email.message_from_bytes(raw.encode())


class BodyCapTests(SimpleTestCase):

    def test_cap_value(self):
        self.assertEqual(geroparser.MAX_BODY_CHARS, 262144)

    def test_normal_body_is_unchanged(self):
        body = ('TYPE: XSS\n'
                'ENDPOINT: https://example.com/login\n'
                'SUMMARY: the search box reflects its input\n')
        self.assertEqual(geroparser.extract_email_body(plain_message(body)), body)

    def test_body_over_the_cap_keeps_its_first_characters(self):
        body = 'A' * (geroparser.MAX_BODY_CHARS + 5000) + 'TAIL'
        got = geroparser.extract_email_body(plain_message(body))
        self.assertEqual(len(got), geroparser.MAX_BODY_CHARS)
        self.assertEqual(got, body[:geroparser.MAX_BODY_CHARS])

    def test_body_exactly_at_the_cap_is_untouched(self):
        body = 'B' * geroparser.MAX_BODY_CHARS
        self.assertEqual(geroparser.extract_email_body(plain_message(body)), body)

    def test_cap_applies_to_multipart_text_parts(self):
        plain = 'P' * (geroparser.MAX_BODY_CHARS + 1000)
        html = '<b>' + 'H' * (geroparser.MAX_BODY_CHARS + 1000) + '</b>'
        got = geroparser.extract_email_body(alternative_message(plain, html))
        self.assertEqual(len(got), geroparser.MAX_BODY_CHARS)
        self.assertTrue(got.startswith('PPP'))

    def test_cap_applies_to_an_html_only_multipart_body(self):
        html = '<div>' + 'H' * (geroparser.MAX_BODY_CHARS + 1000) + '</div>'
        got = geroparser.extract_email_body(alternative_message('   ', html))
        self.assertEqual(len(got), geroparser.MAX_BODY_CHARS)
        self.assertTrue(got.startswith('<div>'))


class BodyCapTimingTests(SimpleTestCase):

    SIZE = 40 * 1024 * 1024
    LIMIT = 2.0

    def run_submit_path(self, pattern):
        body = pattern * (self.SIZE // len(pattern))
        msg = plain_message(body)
        started = time.perf_counter()
        text = geroparser.read_submission(msg)[0]
        gerofilter.parse_body(text)
        elapsed = time.perf_counter() - started
        self.assertLessEqual(len(text), geroparser.MAX_BODY_CHARS)
        self.assertLess(elapsed, self.LIMIT,
                        '{0!r} took {1:.3f}s'.format(pattern, elapsed))

    def test_angle_pair_body_is_read_quickly(self):
        self.run_submit_path('<>')

    def test_angle_newline_body_is_read_quickly(self):
        self.run_submit_path('<\n')
