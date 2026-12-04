"""Test the single-owner modern TDLib receive queue with no network or credentials."""
from concurrent.futures import ThreadPoolExecutor
from collections import deque
import json
from threading import Event, Lock
import unittest
from unittest.mock import patch

from omni_service.models import ChannelError
from omni_service.telegram_account_send import NativeTelegramText, NativeTextReceipt
from omni_service.telegram_tdlib import TDLib


class CFunction:
    def __init__(self, handler):
        self.handler = handler

    def __call__(self, *args):
        return self.handler(*args)


class MockLibrary:
    def __init__(self):
        self.events = deque()
        self.requests = []
        self.created = 0
        self.first_pending = Event()
        self.unblock_first = Event()
        self.block_first = False
        self.issued = 0
        self.td_create_client_id = CFunction(self.create)
        self.td_execute = CFunction(lambda raw: b"{}")
        self.td_send = CFunction(self.submit)
        self.td_receive = CFunction(self.receive)

    def create(self):
        self.created += 1
        return 700 + self.created

    def update(self, client, kind, **extra):
        self.events.append(dict(extra, **{"@client_id": client, "@type": kind}))

    def submit(self, client, raw):
        req = json.loads(raw)
        self.requests.append(req)
        method = req["@type"]
        fields = {"@extra": req["@extra"]}
        if method == "getAuthorizationState":
            self.update(client, "updateAuthorizationState",
                        authorization_state={"@type": "authorizationStateReady"})
            self.update(client, "authorizationStateReady", **fields)
        elif method == "getMe":
            # The RPC response of another earlier request must not be read as getMe.
            self.update(client, "user", id=999, **{"@extra": req["@extra"] - 1})
            self.update(client, "user", id=6, type={"@type": "userTypeRegular"}, **fields)
        elif method == "getChat":
            peer = req["chat_id"]
            self.update(client, "chat", id=peer, type={"@type": "chatTypePrivate", "user_id": peer}, **fields)
        elif method == "sendMessage":
            self.issued += 1
            peer = req["chat_id"]
            temp = 200 + self.issued
            final = 800 + self.issued
            self.update(client, "updateNewMessage", tracked=self.issued)
            self.update(client, "updateMessageSendSucceeded", old_message_id=temp,
                        message={"@type": "message", "id": 999, "chat_id": peer + 1, "is_outgoing": True})
            self.update(client, "message", id=temp, chat_id=peer, is_outgoing=True,
                        sending_state={"@type": "messageSendingStatePending"}, **fields)
            self.update(client, "updateMessageSendSucceeded", old_message_id=temp,
                        message={"@type": "message", "id": final, "chat_id": peer, "is_outgoing": True})
        elif method in ("close", "logOut"):
            self.update(client, "updateAuthorizationState",
                        authorization_state={"@type": "authorizationStateClosed"})
        else:
            raise AssertionError(method)

    def receive(self, timeout):
        if not self.events:
            return None
        event = self.events.popleft()
        if (self.block_first and event.get("@type") == "updateMessageSendSucceeded"
                and event.get("message", {}).get("id") == 801):
            self.first_pending.set()
            if not self.unblock_first.wait(3):
                raise AssertionError("test did not release receiver")
        return json.dumps(event).encode()


class TDLibOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.lib = MockLibrary()
        def use_patch(*args):
            active = patch(*args)
            active.start()
            self.addCleanup(active.stop)
        use_patch("omni_service.telegram_tdlib.ctypes.CDLL", lambda path: self.lib)
        use_patch("omni_service.telegram_tdlib.TDLib._owner_lock", Lock())
        self.updates = []

    def connect(self, native=True):
        td = TDLib("test-lib", native_updates=self.updates.append if native else None)
        td.call("getAuthorizationState")
        return td

    def test_two_clients_cannot_own_global_receiver_and_native_close_preserves_session(self):
        td = self.connect()
        with self.assertRaisesRegex(ChannelError, "tdlib_receiver_busy"):
            TDLib("same-library-other-path")
        self.assertEqual(self.lib.created, 1)
        td.close()
        self.assertNotIn("logOut", [r["@type"] for r in self.lib.requests])
        with self.assertRaisesRegex(ChannelError, "tdlib_no_receive_owner"):
            td.call("getMe")
        legacy = self.connect(native=False)
        legacy.close()
        self.assertEqual(self.lib.created, 2)
        self.assertEqual(self.lib.requests[-1]["@type"], "logOut")

    def test_two_native_wrappers_share_full_terminal_wait_and_ordered_update_stream(self):
        td = self.connect()
        first = NativeTelegramText(td, owner_id=6, peer_ids=(71,))
        second = NativeTelegramText(td, owner_id=6, peer_ids=(72,))
        self.lib.block_first = True
        with ThreadPoolExecutor(2) as pool:
            f1 = pool.submit(first.send, 71, "one")
            try:
                self.assertTrue(self.lib.first_pending.wait(2))
                entered = Event()
                def send_second():
                    entered.set()
                    return second.send(72, "two")
                f2 = pool.submit(send_second)
                self.assertTrue(entered.wait(1))
                self.assertEqual(self.lib.issued, 1)
            finally:
                self.lib.unblock_first.set()
            self.assertEqual(f1.result(2), NativeTextReceipt(6, 71, 801))
            self.assertEqual(f2.result(2), NativeTextReceipt(6, 72, 802))
        self.assertEqual([e.get("tracked") or e.get("message", {}).get("id") for e in self.updates[1:]],
                         [1, 999, 801, 2, 999, 802])
        td.close()

    def test_wrong_client_does_not_authorize_or_confirm_a_send(self):
        td = self.connect()
        self.lib.update(td.client+1, "updateMessageSendSucceeded", old_message_id=201,
                        message={"@type": "message", "id": 801, "chat_id": 71, "is_outgoing": True})
        sender = NativeTelegramText(td, owner_id=6, peer_ids=(71,))
        with self.assertRaisesRegex(ChannelError, "native_send_preflight_failed"):
            sender.send(71, "text")
        self.assertEqual(self.lib.issued, 0)
        with self.assertRaisesRegex(ChannelError, "tdlib_receiver_restart_required"):
            td.close()

    def test_regular_setup_client_cannot_submit_native_text(self):
        td = self.connect(native=False)
        sender = NativeTelegramText(td, owner_id=6, peer_ids=(71,))
        with self.assertRaisesRegex(ChannelError, "native_send_preflight_failed"):
            sender.send(71, "text")
        self.assertEqual(self.lib.issued, 0)
        td.close()
