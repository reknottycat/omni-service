from types import SimpleNamespace
import unittest
from unittest.mock import patch

from omni_service import telegram_native_qr_tty as tty
from omni_service.models import ChannelError


class LocalQrDisplayTests(unittest.TestCase):
    LINK = "tg://login?token=ZmljdGl0aW91cy1vbmx5"

    def setUp(self):
        def mock(name, **kwargs):
            p = patch.object(tty.os, name, **kwargs)
            self.addCleanup(p.stop)
            return p.start()

        p = patch.dict(tty.os.environ, {"TERM": "xterm-256color"})
        p.start()
        self.addCleanup(p.stop)
        self.open = mock("open", return_value=91)
        self.close = mock("close")
        mock("isatty", return_value=True)
        self.info = SimpleNamespace(st_uid=42, st_dev=11, st_ino=12, st_rdev=13)
        self.fstat = mock("fstat", return_value=self.info)
        mock("ttyname", return_value="/dev/pts/44")
        mock("geteuid", return_value=42)
        self.foreground = mock("tcgetpgrp", return_value=9)
        mock("getpgrp", return_value=9)
        self.size = mock("get_terminal_size", return_value=(140, 70))
        self.output = []
        mock("write", side_effect=lambda fd, data: self.output.append(data) or len(data))
        p = patch.object(tty, "_encode", return_value=[[True, False], [False, True]])
        self.encode = p.start()
        self.addCleanup(p.stop)

    def test_draws_and_clears_without_writing_link_even_on_error(self):
        with self.assertRaises(RuntimeError):
            with tty.local_qr_display(self.LINK):
                self.assertIn(tty._ENTER, self.output[0])
                raise RuntimeError("operator cancelled")
        self.assertEqual(self.output[-1], tty._LEAVE)
        self.assertNotIn(self.LINK.encode(), b"".join(self.output))
        self.open.assert_called_once()
        self.assertEqual(self.open.call_args.args[0], "/dev/pts/44")
        self.close.assert_called_once_with(91)

    def test_non_foreground_fails_before_encoding(self):
        self.foreground.return_value = 10
        with self.assertRaisesRegex(ChannelError, "^native_qr_local_display_unavailable$"):
            with tty.local_qr_display(self.LINK):
                self.fail("opened a display")
        self.encode.assert_not_called()
        self.assertFalse(self.output)
        self.open.assert_not_called()

    def test_mismatched_terminal_fails_without_emitting(self):
        self.fstat.side_effect = [self.info, SimpleNamespace(
            st_uid=42, st_dev=11, st_ino=99, st_rdev=13)]
        with self.assertRaises(ChannelError):
            with tty.local_qr_display(self.LINK):
                self.fail("opened a different terminal")
        self.assertFalse(self.output)
        self.close.assert_called_once_with(91)

    def test_insufficient_size_fails_without_emitting(self):
        self.size.return_value = (4, 70)
        with self.assertRaises(ChannelError):
            with tty.local_qr_display(self.LINK):
                self.fail("opened a display")
        self.assertFalse(self.output)

    def test_bad_uri_cannot_reach_the_terminal(self):
        with self.assertRaises(ChannelError):
            with tty.local_qr_display("https://example.com/token"):
                self.fail("opened a display")
        self.open.assert_not_called()
