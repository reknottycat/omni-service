from contextlib import nullcontext
from unittest import TestCase

from omni_service.models import ChannelError
from omni_service.telegram_account_send import NativeTelegramText, NativeTextReceipt


def message(mid, *, chat=71, state=None, outgoing=True):
    return {"@type": "message", "id": mid, "chat_id": chat, "sending_state": state, "is_outgoing": outgoing}


def terminal(mid, *, chat=71, old=100, failed=False):
    return {"@type": "updateMessageSendFailed" if failed else "updateMessageSendSucceeded",
            "old_message_id": old, "message": message(mid, chat=chat)}


class FakeTD:
    def __init__(self):
        self.owner = 6
        self.chat_type = "chatTypePrivate"
        self.early = []
        self.later = []
        self.sent = []
        self.error = None
        self.first = message(100, state={"@type": "messageSendingStatePending"})

    def native_receive(self, *, timeout):
        return nullcontext()

    def call(self, name, **fields):
        if name == "getMe":
            return {"@type": "user", "id": self.owner, "type": {"@type": "userTypeRegular"}}
        if name == "getChat":
            return {"@type": "chat", "id": 71, "type": {"@type": self.chat_type, "user_id": 71}}
        assert name == "sendMessage"
        self.sent.append((fields["chat_id"], fields["input_message_content"]))
        for event in self.early:
            fields["on_update"](event)
        if self.error:
            raise ChannelError(self.error)
        return self.first

    def _receive(self, _):
        if not self.later:
            raise ChannelError("tdlib_timeout")
        return self.later.pop(0)


class NativeTextTransportTests(TestCase):
    def setUp(self):
        self.td = FakeTD()
        self.transport = NativeTelegramText(self.td, owner_id=6, peer_ids=(71,))

    def test_matching_terminal_event_even_before_response(self):
        self.td.early = [terminal(301, chat=99), terminal(302, old=99), terminal(303)]
        self.assertEqual(self.transport.send(71, "Здравствуйте"), NativeTextReceipt(6, 71, 303))
        self.assertEqual(len(self.td.sent), 1)

    def test_wrong_chat_owner_or_chat_type_submits_zero_times(self):
        with self.assertRaisesRegex(ChannelError, "native_send_forbidden"):
            self.transport.send(72, "Hello")
        self.td.owner = 7
        with self.assertRaisesRegex(ChannelError, "native_send_forbidden"):
            self.transport.send(71, "Hello")
        self.td.owner = 6
        self.td.chat_type = "chatTypeSecret"
        with self.assertRaisesRegex(ChannelError, "native_send_forbidden"):
            self.transport.send(71, "Hello")
        self.assertEqual(self.td.sent, [])

    def test_timeout_is_unknown_and_not_retried(self):
        self.td.later = [terminal(301, chat=99), terminal(302, old=99)]
        with self.assertRaisesRegex(ChannelError, "delivery_unknown"):
            self.transport.send(71, "Hello")
        self.assertEqual(len(self.td.sent), 1)

    def test_confirmed_platform_rejection_is_not_retried(self):
        self.td.later = [terminal(100, failed=True)]
        with self.assertRaisesRegex(ChannelError, "native_send_rejected"):
            self.transport.send(71, "Hello")
        self.assertEqual(len(self.td.sent), 1)

    def test_missing_rpc_and_deleted_pending_message_are_unknown(self):
        for error in ("tdlib_timeout", None):
            with self.subTest(error=error):
                self.td.error = error
                self.td.later = [{"@type": "updateDeleteMessages", "chat_id": 71, "message_ids": [100]}]
                with self.assertRaisesRegex(ChannelError, "delivery_unknown"):
                    self.transport.send(71, "Hello")
        self.assertEqual(len(self.td.sent), 2)

    def test_immediate_explicit_success_returns_native_route_id(self):
        self.td.first = message(407)
        self.assertEqual(self.transport.send(71, "Hello").native_message_id, 407)
