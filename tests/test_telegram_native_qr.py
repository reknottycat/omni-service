from contextlib import contextmanager
import fcntl
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omni_service.models import ChannelError
from omni_service.telegram_native_preflight import StaffScope
from omni_service.telegram_native_profile import prepare_test_profile
from omni_service.telegram_native_qr import authorize_test_profile


def state(name, **fields):
    return {"@type": "authorizationState" + name, **fields}


class HandoffTest(unittest.TestCase):
    def setUp(self):
        parent = self.enterContext(TemporaryDirectory())
        name = prepare_test_profile(parent, "trial-01", confirmed=True)["profile"]
        self.profile = str(Path(parent) / name)
        self.scope = StaffScope(41, 42, "cli_test", "oc_test", "ou_test")
        self.calls = []
        self.initial = state("WaitPhoneNumber")
        self.updates = [state("WaitOtherDeviceConfirmation", link="tg://login?token=fake"),
                        state("Ready")]
        self.owner = {"@type": "user", "id": 41, "type": {"@type": "userTypeRegular"}}
        self.close_fails = False

    @contextmanager
    def transport(self, directory):
        self.assertTrue(directory.startswith("/proc/self/fd/"))
        with self._assert_locked():
            self.calls.append("open")
            try:
                yield self
            finally:
                self.calls.append("close")
                if self.close_fails:
                    raise RuntimeError("private close details")

    @contextmanager
    def _assert_locked(self):
        import os
        fd = os.open(self.profile, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(fd)

    @contextmanager
    def display(self, link):
        self.assertTrue(link.startswith("tg://login?token=fake"))
        self.calls.append("display")
        try:
            yield
        finally:
            self.calls.append("clear")

    def call(self, method, **kwargs):
        self.calls.append(method)
        if method == "getAuthorizationState":
            return self.initial
        if method == "requestQrCodeAuthentication":
            self.assertEqual(kwargs["other_user_ids"], [])
            return {"@type": "ok"}
        if method == "getMe":
            return self.owner
        self.fail(method)

    def next_state(self, previous, **kwargs):
        self.assertGreater(kwargs["timeout"], 0)
        return self.updates.pop(0)

    def run_handoff(self, **overrides):
        return authorize_test_profile(**dict(
            dict(enabled=True, confirmed=True, scope=self.scope, profile=self.profile,
                 open_transport=self.transport, display=self.display), **overrides))

    def test_default_off_and_unconfirmed_never_open(self):
        self.assertEqual(authorize_test_profile(), "disabled")
        with self.assertRaisesRegex(ChannelError, "native_qr_scope_invalid"):
            self.run_handoff(confirmed=False)
        self.assertEqual(self.calls, [])

    def test_expired_scope_does_not_open_client(self):
        with patch("omni_service.telegram_native_qr.time.time", return_value=200):
            with self.assertRaisesRegex(ChannelError, "^native_qr_scope_expired$"):
                self.run_handoff(not_after=200)
        self.assertEqual(self.calls, [])

    def test_expired_wait_clears_display_without_owner_success(self):
        now = [100]
        advance = self.next_state
        def delayed(previous, **kwargs):
            result = advance(previous, **kwargs)
            if result["@type"] == "authorizationStateReady":
                now[0] = 201
            return result
        self.next_state = delayed
        with patch("omni_service.telegram_native_qr.time.time", side_effect=lambda: now[0]):
            with self.assertRaisesRegex(ChannelError, "^native_qr_not_confirmed$"):
                self.run_handoff(not_after=200)
        self.assertNotIn("getMe", self.calls)
        self.assertEqual(self.calls[-2:], ["clear", "close"])

    def test_only_approved_flow_then_close(self):
        self.assertEqual(self.run_handoff(), "native_owner_verified")
        self.assertEqual(self.calls, ["open", "getAuthorizationState",
            "requestQrCodeAuthentication", "display", "clear", "getMe", "close"])

    def test_rotated_qr_renders_locally_without_resubmitting(self):
        self.updates.insert(1, state("WaitOtherDeviceConfirmation", link="tg://login?token=fake2"))
        self.assertEqual(self.run_handoff(), "native_owner_verified")
        self.assertEqual(self.calls.count("requestQrCodeAuthentication"), 1)
        self.assertEqual(self.calls.count("clear"), 2)

    def test_preexisting_profile_rejected_before_start(self):
        (Path(self.profile) / "existing").touch()
        with self.assertRaisesRegex(ChannelError, "native_qr_fresh_profile_required"):
            self.run_handoff()
        self.assertEqual(self.calls, [])

    def test_unexpected_initial_state_never_requests_qr(self):
        self.initial = state("Ready")
        with self.assertRaisesRegex(ChannelError, "native_qr_not_confirmed"):
            self.run_handoff()
        self.assertEqual(self.calls, ["open", "getAuthorizationState", "close"])

    def test_no_qr_or_invalid_qr_never_exposes_link_or_succeeds(self):
        for update in (state("Ready"), state("WaitOtherDeviceConfirmation", link="https://invalid")):
            with self.subTest(update=update["@type"]):
                self.calls.clear()
                self.updates = [update]
                with self.assertRaisesRegex(ChannelError, "native_qr_not_confirmed"):
                    self.run_handoff()
                self.assertNotIn("display", self.calls)
                self.assertNotIn("getMe", self.calls)
                self.assertEqual(self.calls[-1], "close")

    def test_password_request_clears_display_without_getme_or_retry(self):
        self.updates[-1] = state("WaitPassword")
        with self.assertRaisesRegex(ChannelError, "native_qr_not_confirmed"):
            self.run_handoff()
        self.assertNotIn("getMe", self.calls)
        self.assertEqual(self.calls[-2:], ["clear", "close"])
        self.assertEqual(self.calls.count("requestQrCodeAuthentication"), 1)

    def test_wrong_owner_and_failed_close_are_not_success(self):
        for owner_id, close_fails in ((42, False), (41, True)):
            with self.subTest(close_fails=close_fails):
                self.owner["id"] = owner_id
                self.close_fails = close_fails
                self.updates = [state("WaitOtherDeviceConfirmation", link="tg://login?token=fake"),
                                state("Ready")]
                with self.assertRaisesRegex(ChannelError, "^native_qr_not_confirmed$"):
                    self.run_handoff()


    def test_suppressed_exchange_error_does_not_count_as_verified(self):
        @contextmanager
        def suppressing_transport(directory):
            try:
                with self.transport(directory) as td:
                    yield td
            except ValueError:
                pass

        self.owner["id"] = 42
        with self.assertRaisesRegex(ChannelError, "^native_qr_not_confirmed$"):
            self.run_handoff(open_transport=suppressing_transport)


if __name__ == "__main__":
    unittest.main()
