"""Offline coverage; no TDLib, network, authorization, or send."""

from contextlib import nullcontext
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from omni_service.models import ChannelError
from omni_service.telegram_native_preflight import StaffScope
from omni_service import telegram_native_session as session


class NativeSessionTests(unittest.TestCase):
    def setUp(self):
        self.td = MagicMock()
        self.td.next_state.return_value = {"@type": "authorizationStateReady"}
        self.owner = {"@type": "user", "id": 101, "type": {"@type": "userTypeRegular"}}
        self.chat = {"@type": "chat", "id": 102, "type": {"@type": "chatTypePrivate", "user_id": 102}}
        self.steps = []

        def call(method, **_kw):
            self.steps.append(method)
            return {"getAuthorizationState": {"@type": "authorizationStateWaitTdlibParameters"},
                    "setTdlibParameters": {"@type": "ok"}, "getMe": self.owner,
                    "getChat": self.chat}[method]

        self.td.call.side_effect = call
        for name, value in (("_open_profile", nullcontext("/private/test")),
                            ("_pinned_library", nullcontext("/private/lib")), ("TDLib", self.td)):
            patcher = patch.object(session, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config = {"enabled": True, "scope": StaffScope(101, 102, "cli_x", "oc_x", "ou_x"),
                       "library": "/private/libtdjson.so", "sha256": "a" * 64,
                       "profile": "/private/telegram-native-test-abcd1234",
                       "application": (123, "a" * 32), "database_key": b"x" * 32}

    def test_default_off_opens_nothing(self):
        with session.open_authorized_session() as sender:
            self.assertIsNone(sender)
        session._open_profile.assert_not_called()
        session.TDLib.assert_not_called()

    def test_ready_scopes_sender_and_closes(self):
        with session.open_authorized_session(**self.config) as sender:
            with self.assertRaisesRegex(ChannelError, "native_send_forbidden"):
                sender.send(103, "not allowed")
        self.assertEqual(self.steps, ["getAuthorizationState", "setTdlibParameters", "getMe", "getChat"])
        self.td.close.assert_called_once_with()

    def test_wait_phone_fails_without_starting_login(self):
        self.td.next_state.return_value = {"@type": "authorizationStateWaitPhoneNumber"}
        with self.assertRaisesRegex(ChannelError, "native_authorization_required"):
            with session.open_authorized_session(**self.config):
                self.fail("unapproved account")
        self.assertEqual(self.steps, ["getAuthorizationState", "setTdlibParameters"])
        self.td.close.assert_called_once_with()

    def test_wrong_owner_never_looks_up_peer(self):
        self.owner["id"] = 999
        with self.assertRaisesRegex(ChannelError, "native_owner_mismatch"):
            with session.open_authorized_session(**self.config):
                self.fail("wrong owner")
        self.assertNotIn("getChat", self.steps)
        self.td.close.assert_called_once_with()

    def test_wrong_peer_closes(self):
        self.chat["type"]["user_id"] = 999
        with self.assertRaisesRegex(ChannelError, "native_peer_mismatch"):
            with session.open_authorized_session(**self.config):
                self.fail("wrong peer")
        self.td.close.assert_called_once_with()


class ProfileLockTests(unittest.TestCase):
    def test_empty_profile_and_second_receiver_are_refused(self):
        with TemporaryDirectory() as root:
            p = Path(root, "telegram-native-test-abcd1234")
            p.mkdir(mode=0o700)
            with self.assertRaisesRegex(ChannelError, "native_authorization_required"):
                with session._open_profile(str(p)):
                    self.fail("empty profile")
            (p / "fixture").touch()
            with session._open_profile(str(p)) as fd_path:
                self.assertEqual(os.path.samefile(fd_path, p), True)
                with self.assertRaisesRegex(ChannelError, "native_profile_unavailable"):
                    with session._open_profile(str(p)):
                        self.fail("second receiver")
            with session._open_profile(str(p)):
                pass

    def test_symlink_never_adopted(self):
        with TemporaryDirectory() as root:
            p = Path(root, "telegram-native-test-abcd1234")
            p.symlink_to(root, target_is_directory=True)
            with self.assertRaisesRegex(ChannelError, "native_profile_invalid"):
                with session._open_profile(str(p)):
                    self.fail("symlink followed")


if __name__ == "__main__":
    unittest.main()
