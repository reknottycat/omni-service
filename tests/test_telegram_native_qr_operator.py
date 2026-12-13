from contextlib import redirect_stdout, redirect_stderr
import io
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omni_service import telegram_native_qr_operator as op


class QrOperatorTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux terminal ownership check")
    def test_foreground_terminal_and_redirected_stderr(self):
        import pty

        pid, master = pty.fork()
        if pid == 0:
            try:
                os.environ["TERM"] = "xterm-256color"
                if not op._terminal_ready():
                    os._exit(10)
                with open(os.devnull, "wb") as target:
                    os.dup2(target.fileno(), 2)
                    os._exit(11 if op._terminal_ready() else 0)
            except Exception:
                os._exit(12)
        try:
            _, status = os.waitpid(pid, 0)
            self.assertEqual(os.waitstatus_to_exitcode(status), 0)
        finally:
            os.close(master)

    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name) / "scope.json"
        self.path.write_text(json.dumps({
            "purpose": "isolated-telegram-qr-test", "expires_at": 200,
            "owner_id": 41, "peer_id": 42, "app_id": "cli_test",
            "room_id": "oc_test", "staff_id": "ou_test"
        }))
        self.path.chmod(0o600)
        self.args = ["--scope-file", str(self.path), "--profile", "/tmp/telegram-native-test-t12345678",
                     "--library", "/faux/libtdjson.so", "--sha256", "0" * 64,
                     "--application-file", "/faux/private"]

    def invoke(self, enabled=True, *, answer=op._CONFIRM, terminal=True, expired=False,
               late=False, result="native_owner_verified", existing=False):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(op, "_terminal_ready", return_value=terminal), \
             patch.object(op.time, "time", side_effect=[100, 100, 201 if expired else 100, 201 if late else 100]), \
             patch.object(op, "_checked_parent", return_value=91), \
             patch.object(op.os, "listdir", return_value=["database"] if existing else []), \
             patch.object(op.os, "close"), \
             patch.object(op, "readiness", return_value="authorization_required") as ready, \
             patch.dict("sys.modules", {"qrcode": __import__("types").SimpleNamespace(QRCode=lambda: None)}), \
             patch.object(op, "private_input", side_effect=[answer, "c4" * 32]), \
             patch.object(op, "application_credentials", return_value=(99, "2" * 32)), \
             patch.object(op, "authorize_with_tdlib", return_value=result) as connect, \
             redirect_stdout(out), redirect_stderr(err):
            status = op.main(self.args + (["--enable-isolated-test-qr"] if enabled else []))
        self.assertNotIn("c4" * 32, out.getvalue() + err.getvalue())
        self.assertEqual(out.getvalue().strip(), "native_owner_verified" if status == 0 else
                         ("" if enabled else "disabled"))
        return status, ready, connect

    def test_explicit_scope_and_hidden_key(self):
        status, _, connect = self.invoke()
        self.assertEqual(status, 0)
        connect.assert_called_once()
        self.assertEqual(connect.call_args.kwargs["scope"].owner_id, 41)
        self.assertEqual(connect.call_args.kwargs["database_key"], b"\xc4" * 32)
        self.assertIs(connect.call_args.kwargs["display"], op.local_qr_display)

    def test_disabled_and_noninteractive_never_probe_or_connect(self):
        for args in ({"enabled": False}, {"terminal": False}):
            status, ready, connect = self.invoke(**args)
            self.assertEqual(status, 2)
            ready.assert_not_called()
            connect.assert_not_called()

    def test_wrong_confirmation_and_expired_scope_never_connect(self):
        for args in ({"answer": "yes"}, {"expired": True}):
            status, _, connect = self.invoke(**args)
            self.assertEqual(status, 2)
            connect.assert_not_called()

    def test_rejects_nonempty_profile_before_probe(self):
        status, ready, connect = self.invoke(existing=True)
        self.assertEqual(status, 2)
        ready.assert_not_called()
        connect.assert_not_called()

    def test_display_only_and_late_verification_are_not_success(self):
        for args in ({"result": "qr_displayed"}, {"late": True}):
            status, _, connect = self.invoke(**args)
            self.assertEqual(status, 2)
            self.assertEqual(connect.call_args.kwargs["not_after"], 200)

    def test_nonprivate_manifest_rejected_before_probe(self):
        self.path.chmod(0o644)
        status, ready, connect = self.invoke()
        self.assertEqual(status, 2)
        ready.assert_not_called()
        connect.assert_not_called()

    def test_duplicate_scope_field_rejected_before_probe(self):
        self.path.write_text(self.path.read_text().replace('"owner_id": 41', '"owner_id": 41, "owner_id": 41'))
        status, ready, connect = self.invoke()
        self.assertEqual(status, 2)
        ready.assert_not_called()
        connect.assert_not_called()
