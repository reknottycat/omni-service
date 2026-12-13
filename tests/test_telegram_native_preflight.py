"""Scope and frame tests for the no-account native process."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from omni_service import telegram_native_preflight as native
from omni_service.models import ChannelError

SCOPE = native.StaffScope(10, 11, "cli_fixture", "oc_fixture", "ou_fixture")


class NativeReadiness(unittest.TestCase):
    def test_default_disabled_never_opens_ipc_launches_process_or_reads_library(self):
        with (patch.object(native.subprocess, "Popen") as spawn,
              patch.object(native.socket, "socketpair") as connect):
            self.assertEqual(native.readiness(library="/not/read"), "disabled")
            self.assertEqual(native.readiness(enabled=True, scope=None), "scope_required")
            spawn.assert_not_called()
            connect.assert_not_called()

    def test_exact_scope_and_no_self_or_non_staff_scope(self):
        for args in ((10, 10, "cli_a", "oc_a", "ou_a"),
                     (True, 11, "cli_a", "oc_a", "ou_a"),
                     (10, 11, "cli_a", "oc_a", "bot_a"),
                     (10, 11, "cli_a", "public", "ou_a")):
            with self.subTest(args=args), self.assertRaisesRegex(ChannelError, "native_scope_invalid"):
                native.StaffScope(*args)
        self.assertNotEqual(SCOPE.fingerprint(), native.StaffScope(10, 12, "cli_fixture", "oc_fixture", "ou_fixture").fingerprint())

    def exchange(self, payload):
        a,b=socket.socketpair()
        with a,b, ThreadPoolExecutor(1) as pool:
            a.settimeout(2)
            job=pool.submit(native._worker, b, SCOPE.fingerprint(), "/pin", "a"*64)
            if isinstance(payload, bytes):
                a.sendall(payload)
                a.shutdown(socket.SHUT_WR)
            else:
                native._send_frame(a,payload)
            reply=native._receive_frame(a)
            job.result(timeout=2)
            return reply["status"]

    def test_ipc_refuses_extra_fields_profile_commands_replay_room_and_oversize(self):
        request={"v":1,"op":"preflight","scope":SCOPE.fingerprint()}
        samples=[{**request,"op":"sendMessage"}, {**request,"profile":"/old"}, {**request,"scope":"b"*64},
                 {**request,"v":True}, b'{"v":1,"v":1}\n', b'0'*300 + b'\n',
                 b'{}\n{}\n']
        with patch.object(native,"_probe",return_value="authorization_required") as probe:
            for payload in samples:
                with self.subTest(payload=type(payload)):
                    self.assertEqual(self.exchange(payload), "invalid_request")
            probe.assert_not_called()
            self.assertEqual(self.exchange(request), "authorization_required")
            probe.assert_called_once_with("/pin","a"*64)

    @unittest.skipUnless(native.sys.platform.startswith("linux"), "Linux process check")
    def test_fresh_process_refuses_bad_binary_and_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp,"libtdjson.so.0")
            p.write_bytes(b"\x7fELFfixture-not-a-library")
            l=Path(tmp,"libtdjson.so.1")
            l.symlink_to(p)
            self.assertEqual(native.readiness(enabled=True,scope=SCOPE,library=str(p),sha256="a"*64),"probe_failed")
            self.assertEqual(native.readiness(enabled=True,scope=SCOPE,library=str(l),sha256="a"*64),"probe_failed")
            self.assertEqual(set(Path(tmp).iterdir()), {p,l})
