import imaplib
from unittest import mock

from django.test import TestCase

from geromail import geroparser
from prerequisites.models import MailBox


class FakeIMAP:
    def __init__(self, recorder, failing_noops=0):
        self.recorder = recorder
        self.failing_noops = failing_noops
        self.logged_in = False
        self.logged_out = False
        self.selected = []

    def login(self, user, password):
        self.recorder["logins"].append((user, geroparser.MAILBOX_READY))
        self.logged_in = True
        return ("OK", [b"logged in"])

    def logout(self):
        self.logged_out = True
        self.recorder["logouts"] += 1
        return ("BYE", [b"bye"])

    def noop(self):
        if self.failing_noops > 0:
            self.failing_noops -= 1
            raise imaplib.IMAP4.abort("socket error: EOF")
        return ("OK", [b"NOOP completed"])

    def select(self, folder):
        self.selected.append(folder)
        return ("OK", [b"1"])


class ReconnectInPlaceTests(TestCase):
    def setUp(self):
        MailBox.objects.create(mailbox_id=1, email="bounty@example.com",
                               password="secret", mailbox_imap="mail.example.com",
                               mailbox_imap_port=3993, mailbox_status=1)
        geroparser.PARSER_RUNNING = False
        geroparser.MAILBOX_READY = False
        self.saved = (geroparser.EMAIL, geroparser.PWD,
                      geroparser.IMAP_SERVER, geroparser.IMAP_PORT)
        self.addCleanup(self._reset)

    def _reset(self):
        geroparser.PARSER_RUNNING = False
        geroparser.MAILBOX_READY = False
        (geroparser.EMAIL, geroparser.PWD,
         geroparser.IMAP_SERVER, geroparser.IMAP_PORT) = self.saved

    def _drive(self, connections, sleeps=1):
        recorder = {"logins": [], "logouts": 0, "ready_during_sleep": [], "polls": []}
        made = []

        def connect(mailbox):
            item = connections[len(made)]
            made.append(item)
            if isinstance(item, Exception):
                raise item
            return item

        def fake_sleep(seconds):
            recorder["ready_during_sleep"].append(geroparser.MAILBOX_READY)
            if len(recorder["ready_during_sleep"]) >= sleeps:
                geroparser.PARSER_RUNNING = False

        def fake_read_mail(mail, folder="inbox"):
            recorder["polls"].append((mail, folder))

        with mock.patch.object(geroparser, "_connect", side_effect=connect), \
                mock.patch.object(geroparser, "get_spam_folder", return_value=None), \
                mock.patch.object(geroparser, "read_mail", side_effect=fake_read_mail), \
                mock.patch.object(geroparser, "check_auto_agree"), \
                mock.patch.object(geroparser.connection, "close"), \
                mock.patch.object(geroparser.time, "sleep", side_effect=fake_sleep), \
                mock.patch.object(geroparser.logging, "getLogger") as get_logger:
            logger = mock.MagicMock()
            get_logger.return_value = logger
            geroparser.run()
        recorder["info"] = [str(call.args[0]) for call in logger.info.call_args_list]
        recorder["errors"] = [str(call.args[0]) for call in logger.error.call_args_list]
        recorder["made"] = made
        return recorder

    def test_a_failed_health_check_renews_the_session_in_place(self):
        holder = {"logins": [], "logouts": 0}
        first = FakeIMAP(holder, failing_noops=1)
        second = FakeIMAP(holder)
        recorder = self._drive([first, second])

        self.assertTrue(first.logged_out)
        self.assertTrue(second.logged_in)
        self.assertEqual(len(recorder["made"]), 2)
        self.assertIn("IMAP session renewed.", recorder["info"])
        self.assertEqual([mail for mail, _ in recorder["polls"]], [second])

    def test_the_mailbox_stays_ready_across_the_renewal(self):
        holder = {"logins": [], "logouts": 0}
        first = FakeIMAP(holder, failing_noops=1)
        second = FakeIMAP(holder)
        recorder = self._drive([first, second])

        self.assertEqual(len(holder["logins"]), 2)
        self.assertEqual(holder["logins"][1], ("bounty@example.com", True))
        self.assertEqual(recorder["ready_during_sleep"], [True])

    def test_a_lost_poll_renews_the_session_in_place(self):
        holder = {"logins": [], "logouts": 0}
        first = FakeIMAP(holder)
        second = FakeIMAP(holder)
        calls = []

        def connect(mailbox):
            item = [first, second][len(calls)]
            calls.append(item)
            return item

        polls = []
        slept = []

        def fake_read_mail(mail, folder="inbox"):
            polls.append(mail)
            if len(polls) == 1:
                raise imaplib.IMAP4.abort("socket error: EOF")

        def fake_sleep(seconds):
            slept.append(geroparser.MAILBOX_READY)
            geroparser.PARSER_RUNNING = False

        with mock.patch.object(geroparser, "_connect", side_effect=connect), \
                mock.patch.object(geroparser, "get_spam_folder", return_value=None), \
                mock.patch.object(geroparser, "read_mail", side_effect=fake_read_mail), \
                mock.patch.object(geroparser, "check_auto_agree"), \
                mock.patch.object(geroparser.connection, "close"), \
                mock.patch.object(geroparser.time, "sleep", side_effect=fake_sleep), \
                mock.patch.object(geroparser.logging, "getLogger") as get_logger:
            logger = mock.MagicMock()
            get_logger.return_value = logger
            geroparser.run()

        self.assertEqual(polls, [first, second])
        self.assertEqual(len(holder["logins"]), 2)
        self.assertEqual(holder["logins"][1][1], True)
        self.assertIn("IMAP session renewed.",
                      [str(call.args[0]) for call in logger.info.call_args_list])
        self.assertEqual(slept, [True])

    def test_a_failing_renewal_returns_and_clears_the_flag(self):
        holder = {"logins": [], "logouts": 0}
        first = FakeIMAP(holder, failing_noops=1)
        recorder = self._drive([first, OSError("connection refused")])

        self.assertFalse(geroparser.MAILBOX_READY)
        self.assertFalse(geroparser.PARSER_RUNNING)
        self.assertEqual(len(holder["logins"]), 1)
        self.assertEqual(recorder["polls"], [])
        self.assertEqual(recorder["ready_during_sleep"], [])
        self.assertNotIn("IMAP session renewed.", recorder["info"])

    def test_the_session_timeout_still_returns(self):
        holder = {"logins": [], "logouts": 0}
        first = FakeIMAP(holder)
        times = iter([0, 100000, 100000, 100000])

        with mock.patch.object(geroparser, "_connect", return_value=first), \
                mock.patch.object(geroparser, "get_spam_folder", return_value=None), \
                mock.patch.object(geroparser, "read_mail"), \
                mock.patch.object(geroparser, "check_auto_agree"), \
                mock.patch.object(geroparser.connection, "close"), \
                mock.patch.object(geroparser.time, "sleep"), \
                mock.patch.object(geroparser.time, "time", side_effect=lambda: next(times)):
            geroparser.run()

        self.assertFalse(geroparser.MAILBOX_READY)
        self.assertEqual(len(holder["logins"]), 1)
