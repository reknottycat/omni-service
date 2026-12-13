import os
import socket
import threading
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from omni_service.models import ChannelError
from omni_service.personal_runner import _native_settings
from omni_service.telegram_account_send import NativeTextReceipt
from omni_service.telegram_native_preflight import StaffScope
from omni_service.telegram_native_worker import _read, _Sender, _serve, _write, start_worker


SCOPE = StaffScope(123, 456, "cli_test", "oc_test", "ou_test")
SETUP = dict(scope=vars(SCOPE), library="/unused/libtdjson.so", sha256="a"*64,
             profile="/unused", application=[123, "a"*32], key="b"*64)


class NativeWorkerTest(unittest.TestCase):
    def test_disabled_starts_nothing(self):
        with patch("omni_service.telegram_native_worker.subprocess.Popen") as popen:
            with start_worker() as sender:
                self.assertIsNone(sender)
            popen.assert_not_called()

    def test_real_process_refuses_missing_profile(self):
        with self.assertRaisesRegex(ChannelError, "native_worker_not_ready"):
            with start_worker(enabled=True, scope=SCOPE, library="/unused/libtdjson.so",
                              sha256="a"*64, profile="/nonexistent/telegram-native-test-fixture1",
                              application=(123, "a"*32), database_key=b"k"*32):
                self.fail("unverified profile was accepted")

    @contextmanager
    def pair(self, *, unknown=False):
        calls = []
        class FakeSender:
            def send(self, peer, value):
                calls.append((peer, value))
                if unknown:
                    raise ChannelError("delivery_unknown")
                return NativeTextReceipt(123, 456, len(calls))
        @contextmanager
        def opener(**kwargs):
            self.assertTrue(kwargs["enabled"])
            self.assertEqual(kwargs["scope"], SCOPE)
            yield FakeSender()
            calls.append("closed")
        client, worker = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        def serve():
            with worker:
                _serve(worker, opener=opener)
        with client:
            client.settimeout(2)
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                _write(client, SETUP)
                self.assertEqual(_read(client), {"ready": SCOPE.fingerprint()})
                yield client, calls
            finally:
                client.close()
                thread.join(3)
                self.assertFalse(thread.is_alive())

    def test_fixed_peer_and_close(self):
        with self.pair() as (client, calls):
            sender = _Sender(client, SCOPE)
            with self.assertRaisesRegex(ChannelError, "native_send_forbidden"):
                sender.send(789, "test")
            self.assertEqual(sender.send(456, "你好"), NativeTextReceipt(123, 456, 1))
            self.assertEqual(sender.send(456, "тест"), NativeTextReceipt(123, 456, 2))
        self.assertEqual(calls, [(456, "你好"), (456, "тест"), "closed"])

    def test_worker_does_not_accept_peer_override(self):
        with self.pair() as (client, calls):
            _write(client, {"text": "test", "peer": 789})
            self.assertIsNone(_read(client))
        self.assertEqual(calls, ["closed"])

    def test_unknown_does_not_retry(self):
        with self.pair(unknown=True) as (client, calls):
            sender = _Sender(client, SCOPE)
            with self.assertRaisesRegex(ChannelError, "delivery_unknown"):
                sender.send(456, "test")
            with self.assertRaisesRegex(ChannelError, "native_send_preflight_failed"):
                sender.send(456, "test")
        self.assertEqual(calls, [(456, "test"), "closed"])

    def test_startup_scope_requires_existing_staff_room_peer(self):
        config = dict(enabled=True, peer_id=456, room_id="oc_test", staff_id="ou_test",
                      api_id_env="TEST_ID", api_hash_env="TEST_HASH", database_key_env="TEST_KEY",
                      library="/unused/libtdjson.so", sha256="a"*64, profile="/unused")
        context = dict(owner=123, peers=[456], app_id="cli_test", staff_ids=["ou_test"], room="oc_test")
        with patch.dict(os.environ, TEST_ID="123", TEST_HASH="a"*32, TEST_KEY="b"*64):
            cfg, scope, excluded = _native_settings(config, **context)
            self.assertEqual(cfg["scope"], SCOPE)
            self.assertEqual(scope, (("oc_test", 456, "ou_test"),))
            self.assertEqual(excluded, {"TEST_ID", "TEST_HASH", "TEST_KEY"})
            for bad in ({"room":"oc_other"}, {"staff_ids":[]}, {"peers":[]}):
                with self.assertRaisesRegex(ChannelError, "native_scope_invalid"):
                    _native_settings(config, **dict(context, **bad))

    def test_real_runner_entry_injects_worker_and_excludes_secrets(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import Mock
        from omni_service import personal_runner as runner

        native = dict(enabled=True, peer_id=456, room_id="oc_test", staff_id="ou_test",
                      api_id_env="TEST_ID", api_hash_env="TEST_HASH", database_key_env="TEST_KEY",
                      library="/unused/libtdjson.so", sha256="a"*64, profile="/unused")
        config = dict(mode="personal-text-pilot", telegram=dict(bot_username="Test_bot",
                      bot_token_env="TEST_BOT", connection_id="conn", expected_owner_id=123,
                      allowed_chat_ids=[456]), feishu=dict(chat_id="oc_test", staff_ids=["ou_test"],
                      app_id="cli_test"), translation={}, telegram_native_staff=native)
        api, bridge, feishu, sender = Mock(), Mock(), Mock(), Mock()
        feishu.staff_ids = {"ou_test"}
        api.call.return_value = dict(id="conn", user={"id":123}, is_enabled=True,
                                     rights={"can_reply":True})
        bridge.telegram.policy.connections = {}
        with TemporaryDirectory() as root, patch.dict(os.environ, TEST_ID="123", TEST_HASH="a"*32,
                                                    TEST_KEY="b"*64):
            path = Path(root) / "test.json"
            args = ["--config", str(path), "--db", str(Path(root)/"test.sqlite"), "run"]
            for enabled in (False, True):
                native["enabled"] = enabled
                path.write_text(json.dumps(config))
                with (patch.object(runner, "TelegramAPI", return_value=api),
                      patch.object(runner, "telegram_ready",
                                   return_value={"id": 5, "can_connect_to_business": True}),
                      patch.object(runner, "FeishuLive", return_value=feishu) as fc,
                      patch.object(runner, "management_providers", return_value=None),
                      patch.object(runner, "translation_provider", return_value=Mock()),
                      patch.object(runner, "intake_provider", return_value=(None, False)),
                      patch.object(runner, "agent_provider", return_value=(None, False)),
                      patch.object(runner, "start_worker") as worker,
                      patch.object(runner, "PersonalBridge", return_value=bridge) as make,
                      patch.object(runner, "run") as run_loop):
                    worker.return_value.__enter__.return_value = sender if enabled else None
                    self.assertEqual(runner.main(args), 0)
                    self.assertEqual(worker.call_args.kwargs.get("enabled", False), enabled)
                    self.assertEqual(make.call_args.kwargs["native_scope"],
                                     (("oc_test",456,"ou_test"),) if enabled else ())
                    self.assertIs(make.call_args.kwargs["native_sender"], sender if enabled else None)
                    self.assertTrue({"TEST_ID", "TEST_HASH", "TEST_KEY"} <= fc.call_args.kwargs["excluded_env"])
                    run_loop.assert_called_once_with(bridge)
                    worker.return_value.__exit__.assert_called_once()
