import time
from unittest import mock

from django.test import SimpleTestCase, TestCase

from dashboards.models import BlacklistRule, BugReport, ReportStatus
from geromail import gerofilter, geromailer, geronotify, geroparser
from geromail.tests import (MINIMAL_PDF, SUBMIT_BODY, FakeIMAP, imap_bodystructure,
                            preflight_rows, raw_mail)
from prerequisites.models import MailBox


SIMPLE_TEXT = b'("TEXT" "PLAIN" ("CHARSET" "US-ASCII") NIL NIL "7BIT" 2279 48)'

RFC3501_EXAMPLE = (b'(("TEXT" "PLAIN" ("CHARSET" "US-ASCII") NIL NIL "7BIT" 1152 23)'
                   b'("TEXT" "PLAIN" ("CHARSET" "US-ASCII" "NAME" "cc.diff") '
                   b'"<960723163407.20117h@cac.washington.edu>" "Compiler diff" '
                   b'"BASE64" 4554 73) "MIXED")')


class PreflightConstantTests(SimpleTestCase):

    def test_the_ceilings(self):
        self.assertEqual(geroparser.MAX_RAW_MESSAGE_BYTES, 40 * 1024 * 1024)
        self.assertEqual(geroparser.MAX_HEADER_BYTES, 65537)
        self.assertEqual(geroparser.MAX_MIME_DEPTH, 8)
        self.assertEqual(geroparser.MAX_TEXT_PART_BYTES, 2097152)
        self.assertEqual(gerofilter.MAX_MIME_PARTS, 32)

    def test_one_fetch_asks_for_every_item(self):
        self.assertEqual(geroparser.PREFLIGHT_ITEMS,
                         '(RFC822.SIZE BODYSTRUCTURE BODY.PEEK[HEADER]<0.65537>)')


class BodystructureTokenizerTests(SimpleTestCase):

    def test_the_rfc3501_example_is_two_leaves_at_depth_two(self):
        self.assertEqual(geroparser.preflight_refusal(preflight_rows(RFC3501_EXAMPLE)), "")

    def test_extension_data_and_disposition_lists_do_not_count_as_parts(self):
        structure = (b'(("TEXT" "PLAIN" ("CHARSET" "UTF-8") NIL NIL "7BIT" 10 1 NIL NIL NIL NIL)'
                     b'("APPLICATION" "PDF" ("NAME" "r.pdf") NIL NIL "BASE64" 400 NIL NIL'
                     b' ("ATTACHMENT" ("FILENAME" "r.pdf")) NIL NIL)'
                     b' "MIXED" ("BOUNDARY" "bb") NIL NIL NIL)')
        self.assertEqual(geroparser.preflight_refusal(preflight_rows(structure)), "")

    def test_a_media_type_sent_as_a_literal_is_read(self):
        rows = [(b'1 (RFC822.SIZE 500 BODYSTRUCTURE ("TEXT" {5}', b"PLAIN"),
                 (b' NIL NIL NIL "7BIT" 3000000 1) BODY[HEADER]<0> {3}', b"abc"),
                 b")"]
        self.assertIn("text part", geroparser.preflight_refusal(rows))

    def test_a_text_part_inside_an_attached_message_is_measured(self):
        structure = (b'(("MESSAGE" "RFC822" NIL NIL NIL "7BIT" 500'
                     b' ("date" "subj" NIL NIL NIL NIL NIL NIL NIL NIL)'
                     b' ("TEXT" "PLAIN" NIL NIL NIL "7BIT" 3000000 1) 20) "MIXED")')
        self.assertIn("text part", geroparser.preflight_refusal(preflight_rows(structure)))

    def test_an_escaped_quote_inside_a_quoted_string(self):
        structure = (b'(("TEXT" "PLAIN" NIL NIL "a \\"quoted\\" name" "7BIT" 10 1)'
                     b'("TEXT" "PLAIN" NIL NIL NIL "7BIT" 10 1) "MIXED")')
        self.assertEqual(geroparser.preflight_refusal(preflight_rows(structure)), "")

    def test_nesting_up_to_eight_levels_is_accepted(self):
        structure = SIMPLE_TEXT
        for _ in range(7):
            structure = b'(' + structure + b' "MIXED")'
        self.assertEqual(geroparser.preflight_refusal(preflight_rows(structure)), "")


class PreflightRefusalTests(SimpleTestCase):

    def test_an_oversized_message(self):
        rows = preflight_rows(SIMPLE_TEXT, size=geroparser.MAX_RAW_MESSAGE_BYTES + 1)
        self.assertIn("size", geroparser.preflight_refusal(rows))

    def test_a_missing_size_fails_closed(self):
        self.assertNotEqual(geroparser.preflight_refusal([b"1 ()"]), "")

    def test_a_header_that_fills_the_partial_fetch(self):
        rows = preflight_rows(SIMPLE_TEXT, header=b"x" * geroparser.MAX_HEADER_BYTES)
        self.assertIn("header", geroparser.preflight_refusal(rows))

    def test_a_header_one_byte_under_the_partial_fetch(self):
        rows = preflight_rows(SIMPLE_TEXT, header=b"x" * (geroparser.MAX_HEADER_BYTES - 1))
        self.assertEqual(geroparser.preflight_refusal(rows), "")

    def test_too_many_leaf_parts(self):
        structure = b"(" + SIMPLE_TEXT * (gerofilter.MAX_MIME_PARTS + 1) + b' "MIXED")'
        self.assertIn("MIME parts", geroparser.preflight_refusal(preflight_rows(structure)))

    def test_exactly_the_part_ceiling_is_accepted(self):
        structure = b"(" + SIMPLE_TEXT * gerofilter.MAX_MIME_PARTS + b' "MIXED")'
        self.assertEqual(geroparser.preflight_refusal(preflight_rows(structure)), "")

    def test_nesting_deeper_than_eight_levels(self):
        structure = SIMPLE_TEXT
        for _ in range(geroparser.MAX_MIME_DEPTH + 1):
            structure = b'(' + structure + b' "MIXED")'
        self.assertIn("nesting", geroparser.preflight_refusal(preflight_rows(structure)))

    def test_a_text_part_over_two_megabytes(self):
        size = geroparser.MAX_TEXT_PART_BYTES + 1
        structure = b'("TEXT" "PLAIN" NIL NIL NIL "7BIT" ' + str(size).encode() + b' 1)'
        self.assertIn("text part", geroparser.preflight_refusal(preflight_rows(structure)))

    def test_a_large_pdf_part_is_not_a_text_part(self):
        structure = b'("APPLICATION" "PDF" NIL NIL NIL "BASE64" 24000000 NIL)'
        self.assertEqual(geroparser.preflight_refusal(preflight_rows(structure)), "")

    def test_an_unparseable_bodystructure_raises_for_the_caller_to_fall_back(self):
        for broken in (b'((((', b'("x', b'{bad}'):
            with self.assertRaises(ValueError):
                geroparser.preflight_refusal(preflight_rows(broken))

    def test_a_missing_bodystructure_raises(self):
        with self.assertRaises(ValueError):
            geroparser.preflight_refusal([(b'1 (RFC822.SIZE 500 BODY[HEADER]<0> {1}', b"x"), b")"])


class PreflightTimingTests(SimpleTestCase):

    SIZE = 200 * 1024

    def _time(self, label, structure):
        rows = preflight_rows(structure)
        start = time.perf_counter()
        try:
            geroparser.preflight_refusal(rows)
        except ValueError:
            pass
        elapsed = time.perf_counter() - start
        print(f"BODYSTRUCTURE {label} ({len(structure)} bytes): {elapsed:.4f}s", flush=True)
        self.assertLess(elapsed, 2.0)

    def test_two_hundred_kilobytes_of_parts(self):
        self._time("parts", b"(" + SIMPLE_TEXT * (self.SIZE // len(SIMPLE_TEXT)) + b' "MIXED")')

    def test_two_hundred_kilobytes_of_open_parentheses(self):
        self._time("open parens", b"(" * self.SIZE)

    def test_two_hundred_kilobytes_of_one_quoted_string(self):
        self._time("quoted string", b'("' + b"a" * self.SIZE + b'")')

    def test_two_hundred_kilobytes_of_literal_markers(self):
        self._time("literal markers", b"(" + b"{9}" * (self.SIZE // 3) + b")")


class BoundedFetchTests(TestCase):

    def test_a_refused_message_is_never_fetched(self):
        structure = b"(" + SIMPLE_TEXT * 40 + b' "MIXED")'
        fake = mock.Mock()
        fake.fetch.return_value = ("OK", preflight_rows(structure))
        self.assertEqual(geroparser.bounded_fetch(fake, 1), ("NO", []))
        fake.fetch.assert_called_once_with("1", geroparser.PREFLIGHT_ITEMS)

    def test_an_accepted_message_is_fetched_once_more(self):
        fake = mock.Mock()
        fake.fetch.side_effect = [("OK", preflight_rows(SIMPLE_TEXT)), ("OK", [b"body"])]
        self.assertEqual(geroparser.bounded_fetch(fake, 7, "(INTERNALDATE RFC822)"),
                         ("OK", [b"body"]))
        self.assertEqual([call[0] for call in fake.fetch.call_args_list],
                         [("7", geroparser.PREFLIGHT_ITEMS), ("7", "(INTERNALDATE RFC822)")])

    def test_an_unparseable_preflight_falls_back_to_fetching(self):
        fake = mock.Mock()
        fake.fetch.side_effect = [("OK", preflight_rows(b"((((")), ("OK", [b"body"])]
        with self.assertLogs("Gerologger", level="WARNING") as logs:
            self.assertEqual(geroparser.bounded_fetch(fake, 1), ("OK", [b"body"]))
        self.assertEqual(len(logs.output), 1)
        self.assertEqual(fake.fetch.call_count, 2)

    def test_a_failed_preflight_fetches_nothing(self):
        fake = mock.Mock()
        fake.fetch.return_value = ("NO", [b"gone"])
        self.assertEqual(geroparser.bounded_fetch(fake, 1), ("NO", []))
        fake.fetch.assert_called_once_with("1", geroparser.PREFLIGHT_ITEMS)


class PreflightIntakeTests(TestCase):

    def setUp(self):
        import shutil
        import tempfile

        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        for module in (geroparser, gerofilter):
            if hasattr(module, "MEDIA_ROOT"):
                patcher = mock.patch.object(module, "MEDIA_ROOT", self.media)
                patcher.start()
                self.addCleanup(patcher.stop)
        self.write_mail = mock.patch.object(geromailer, "write_mail").start()
        mock.patch.object(geronotify, "notify").start()
        mock.patch.object(geromailer, "notify").start()
        self.addCleanup(mock.patch.stopall)
        for status_id, name in enumerate(
                ["Invalid", "Received", "In Review", "Reproduced", "Fixing",
                 "Bounty Calculation", "Bounty in Process", "Completed"]):
            ReportStatus.objects.get_or_create(status_id=status_id,
                                               defaults={"status_name": name})
        BlacklistRule.objects.get_or_create(rule_id=1)
        MailBox.objects.get_or_create(mailbox_id=1,
                                      defaults={"email": "bounty@example.com"})

    def _submit(self):
        return raw_mail("SUBMIT_Stored XSS in the search box", body=SUBMIT_BODY,
                        pdf=MINIMAL_PDF)

    def codes(self, imap):
        geroparser.read_mail(imap)
        return [call[0][0] for call in self.write_mail.call_args_list]

    def test_a_normal_multipart_submission_with_a_pdf_passes(self):
        self.assertEqual(self.codes(FakeIMAP([self._submit()])), [201])
        self.assertEqual(BugReport.objects.count(), 1)

    def test_the_bodystructure_the_harness_reports_matches_the_message(self):
        import email as email_module

        msg = email_module.message_from_bytes(self._submit())
        structure = imap_bodystructure(msg)
        self.assertEqual(geroparser.preflight_refusal(preflight_rows(structure)), "")

    def test_a_refused_shape_files_no_report_and_sends_no_mail(self):
        imap = FakeIMAP([self._submit()],
                        bodystructure=b"(" + SIMPLE_TEXT * 40 + b' "MIXED")')
        self.assertEqual(self.codes(imap), [])
        self.assertEqual(BugReport.objects.count(), 0)

    def test_a_server_that_reports_no_bodystructure_still_delivers(self):
        self.assertEqual(self.codes(FakeIMAP([self._submit()], preflight=False)), [201])
        self.assertEqual(BugReport.objects.count(), 1)
