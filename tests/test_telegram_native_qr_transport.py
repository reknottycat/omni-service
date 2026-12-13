from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omni_service.models import ChannelError
from omni_service.telegram_native_preflight import StaffScope
from omni_service.telegram_native_profile import prepare_test_profile
from omni_service.telegram_native_qr_transport import authorize_with_tdlib


class NativeQRTransportTest(unittest.TestCase):
    def setUp(self):
        parent = self.enterContext(TemporaryDirectory())
        prof = prepare_test_profile(parent, "trial-01", confirmed=True)["profile"]
        self.profile = str(Path(parent) / prof)
        self.scope = StaffScope(41, 42, "cli_test", "oc_test", "ou_test")
        self.calls = []
        self.state = {"@type": "authorizationStateWaitTdlibParameters"}
        self.client = self.enterContext(patch("omni_service.telegram_native_qr_transport.TDLib"))
        self.library = self.enterContext(patch(
            "omni_service.telegram_native_qr_transport._pinned_library"))
        self.library.return_value.__enter__.return_value = "pinned-fixture"
        self.client.return_value.call.side_effect = self.call
        self.client.return_value.next_state.side_effect = self.advance
        self.client.return_value.close.side_effect = lambda: self.calls.append("close")

    def call(self, method, **kwargs):
        self.calls.append(method)
        if method == "getAuthorizationState":
            return self.state
        if method == "setTdlibParameters":
            self.assertFalse(kwargs["use_message_database"])
            self.assertTrue(kwargs["database_directory"].startswith("/proc/self/fd/"))
            self.assertEqual(kwargs["database_directory"], kwargs["files_directory"])
            return {"@type": "ok"}
        if method == "requestQrCodeAuthentication":
            return {"@type": "ok"}
        if method == "getMe":
            return {"@type": "user", "id": 41, "type": {"@type": "userTypeRegular"}}
        self.fail(method)

    def advance(self, previous, **_):
        step = {"authorizationStateWaitTdlibParameters": "WaitPhoneNumber",
                "authorizationStateWaitPhoneNumber": "WaitOtherDeviceConfirmation",
                "authorizationStateWaitOtherDeviceConfirmation": "Ready"}[previous["@type"]]
        self.state = {"@type": "authorizationState" + step}
        if step == "WaitOtherDeviceConfirmation":
            self.state["link"] = "tg://login?token=fixture-only"
        return self.state

    @contextmanager
    def display(self, link):
        self.assertEqual(link, "tg://login?token=fixture-only")
        self.calls.append("display")
        try:
            yield
        finally:
            self.calls.append("clear")

    def run_handoff(self, **changes):
        settings = dict(enabled=True, confirmed=True, scope=self.scope, profile=self.profile,
                        library="/fixture/libtdjson.so", sha256="d" * 64,
                        application=(1, "b" * 32), database_key=b"x" * 32, display=self.display)
        return authorize_with_tdlib(**(settings | changes))

    def test_scoped_host_transport_bootstrap_handoff_and_close(self):
        self.assertEqual(self.run_handoff(), "native_owner_verified")
        self.assertEqual(self.calls, ["getAuthorizationState", "setTdlibParameters",
            "getAuthorizationState", "requestQrCodeAuthentication", "display", "clear",
            "getMe", "close"])
        self.assertTrue(callable(self.client.call_args.kwargs["native_updates"]))

    def test_no_authorization_without_explicit_intent(self):
        self.assertEqual(authorize_with_tdlib(), "disabled")
        with self.assertRaisesRegex(ChannelError, "^native_qr_scope_invalid$"):
            self.run_handoff(confirmed=False)
        self.library.assert_not_called()
        self.client.assert_not_called()

    def test_pinning_failure_does_not_create_client(self):
        self.library.side_effect = RuntimeError("private library error")
        with self.assertRaisesRegex(ChannelError, "^native_qr_not_confirmed$"):
            self.run_handoff()
        self.client.assert_not_called()

    def test_existing_ready_state_does_not_request_auth_or_log_out(self):
        self.state = {"@type": "authorizationStateReady"}
        with self.assertRaisesRegex(ChannelError, "^native_qr_not_confirmed$"):
            self.run_handoff()
        self.assertEqual(self.calls, ["getAuthorizationState", "close"])
