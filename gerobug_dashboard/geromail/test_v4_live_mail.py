import time

from django.test import SimpleTestCase

from geromail import gerofilter, geroparser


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
