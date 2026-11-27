import random
import re
import time

from django.test import SimpleTestCase

from geromail import geroparser


def legacy_rm_html_tags(text):
    text = text.replace('&nbsp;', '')
    text = re.sub(r'<br.*?>', '\n', text)
    text = re.sub(r'<div.*?>', '\n', text)
    text = re.sub(r'<.*?>', '', text)

    return text


FIXED_CORPUS = [
    '',
    'plain text',
    '<br>',
    '<br />',
    'a<br>b',
    'a<br/>b<div>c</div>d',
    '<div class="x">hi</div>',
    '<',
    '>',
    '<<<<>',
    '<br',
    '<br<br>',
    '<div<div>',
    'a<b>c',
    'x<br\n>y',
    '<br>\n<div>\n<p>',
    '&nbsp;&nbsp;<br>&nbsp;',
    'a\r\n<br>\r\nb',
    '<>',
    '<br><br><br>',
    '<brdiv>',
    '<divbr>',
    'no tags at all &nbsp; here',
    '<a href="http://x">link</a>',
    '<!-- comment -->',
    '<br\r>',
    'tail<',
    '>head',
    '<div>\n</div>\n<br>\n',
    '<p>line one</p><p>line two</p>',
    '<DIV>upper</DIV>',
    '<BR>upper',
    'a<div\n>b',
    '&nbsp;<div><br></div>&nbsp;',
]

RANDOM_ALPHABET = [
    '<', '>', 'br', 'div', '\n', '\r', 'a', 'Z', ' ',
    '&nbsp;', '/', '=', '"', 'br/', '<br', '</div>',
]

TIMING_PATTERNS = ['<', '<br', '<div', '<\n']

TIMING_SIZE = 200 * 1024


class RmHtmlTagsDifferentialTests(SimpleTestCase):

    def test_fixed_corpus_matches_legacy_regexes(self):
        for sample in FIXED_CORPUS:
            with self.subTest(sample=sample):
                self.assertEqual(geroparser.rm_html_tags(sample), legacy_rm_html_tags(sample))

    def test_seeded_random_strings_match_legacy_regexes(self):
        rnd = random.Random(20261127)
        for _ in range(20000):
            size = rnd.randint(0, 24)
            sample = ''.join(rnd.choice(RANDOM_ALPHABET) for _ in range(size))
            if geroparser.rm_html_tags(sample) != legacy_rm_html_tags(sample):
                self.fail('mismatch for {0!r}'.format(sample))

    def test_known_outputs_are_stable(self):
        self.assertEqual(geroparser.rm_html_tags('a<br>b'), 'a\nb')
        self.assertEqual(geroparser.rm_html_tags('<div>x</div>'), '\nx')
        self.assertEqual(geroparser.rm_html_tags('&nbsp;a<b>c'), 'ac')


class RmHtmlTagsTimingTests(SimpleTestCase):

    def test_long_angle_runs_finish_quickly(self):
        for pattern in TIMING_PATTERNS:
            payload = pattern * (TIMING_SIZE // len(pattern))
            started = time.perf_counter()
            geroparser.rm_html_tags(payload)
            elapsed = time.perf_counter() - started
            self.assertLess(elapsed, 2.0, '{0!r} took {1:.3f}s'.format(pattern, elapsed))
