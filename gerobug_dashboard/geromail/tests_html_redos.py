import random
import re
import time

from django.test import SimpleTestCase

from geromail import gerofilter, geroparser


def legacy_strip_angle_pairs(text):
    return re.sub(r'<[^>]*>', '', text)


def legacy_rm_html_tags(text):
    text = text.replace('&nbsp;', '')
    text = re.sub(r'<br.*?>', '\n', text)
    text = re.sub(r'<div.*?>', '\n', text)
    for closer in ('</p', '</li', '</tr', '</h1', '</h2', '</h3', '</h4',
                   '</h5', '</h6', '</blockquote', '</table'):
        text = re.sub(closer + r'.*?>', '\n', text)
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


ENDPOINT_ALPHABET = [
    '<', '>', 'a', 'Z', ' ', '/', '=', '"',
    'http://x', '<a>', '</a>', '<>', 'br', 'div',
]

ENDPOINT_FIXED = [
    '',
    'https://example.com/login',
    '<',
    '>',
    '<>',
    '<<',
    '<a>',
    'x<a>y',
    'x<a y',
    'http://example.com/<script>',
    '<<<<>',
    'tail<',
    '>head',
    'a<>b',
    '<a<b>c>',
    '<a href="x">y</a>',
    'https://example.com/?q=<b>',
    '<<a>>',
]


def endpoint_of(value):
    return gerofilter.parse_body('ENDPOINT: ' + value)[1]


class ParseBodyEndpointDifferentialTests(SimpleTestCase):

    def test_fixed_endpoints_match_legacy_regex(self):
        for sample in ENDPOINT_FIXED:
            with self.subTest(sample=sample):
                self.assertEqual(endpoint_of(sample), legacy_strip_angle_pairs(sample).strip())

    def test_seeded_random_endpoints_match_legacy_regex(self):
        rnd = random.Random(20261128)
        for _ in range(20000):
            size = rnd.randint(0, 16)
            sample = ''.join(rnd.choice(ENDPOINT_ALPHABET) for _ in range(size))
            if endpoint_of(sample) != legacy_strip_angle_pairs(sample).strip():
                self.fail('mismatch for {0!r}'.format(sample))


class ParseBodyTimingTests(SimpleTestCase):

    def test_long_angle_runs_in_endpoint_finish_quickly(self):
        for pattern in ['<', '<a', '<\r', '<>']:
            payload = pattern * (TIMING_SIZE // len(pattern))
            started = time.perf_counter()
            gerofilter.parse_body('ENDPOINT: ' + payload)
            elapsed = time.perf_counter() - started
            self.assertLess(elapsed, 2.0, '{0!r} took {1:.3f}s'.format(pattern, elapsed))
