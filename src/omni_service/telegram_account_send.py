"""Explicit human send through a scoped native Telegram client.

This transport does not sign in, bind bots, select routes or retry. A caller
must hold the owner's authorized native session and a durable single-use
dispatch claim before invoking it.
"""

from dataclasses import dataclass
import time

from .models import ChannelError


def _positive(value):
    return type(value) is int and 0 < value < 2**63


@dataclass(frozen=True)
class NativeTextReceipt:
    owner_id: int
    chat_id: int
    native_message_id: int


class NativeTelegramText:
    def __init__(self, td, *, owner_id, peer_ids, timeout=20):
        peers = frozenset(peer_ids)
        if (not _positive(owner_id) or not peers or owner_id in peers
                or any(not _positive(peer) for peer in peers)
                or type(timeout) not in (int, float) or not 0 < timeout <= 30):
            raise ChannelError("native_send_invalid_scope")
        self._td, self._owner, self._peers, self._timeout = td, owner_id, peers, timeout

    def send(self, chat_id, text):
        if not _positive(chat_id) or chat_id not in self._peers:
            raise ChannelError("native_send_forbidden")
        if not isinstance(text, str) or not text.strip() or len(text) > 4096:
            raise ChannelError("invalid_payload")
        deadline = time.monotonic() + self._timeout
        try:
            with self._td.native_receive(timeout=self._timeout):
                return self._send(chat_id, text, deadline)
        except ChannelError as exc:
            if exc.code.startswith("tdlib_"):
                raise ChannelError("native_send_preflight_failed") from None
            raise

    def _send(self, chat_id, text, deadline):

        def remaining():
            seconds = deadline - time.monotonic()
            if seconds <= 0:
                raise ChannelError("tdlib_timeout")
            return seconds

        def own_message(message):
            return (isinstance(message, dict) and message.get("@type") == "message"
                    and type(message.get("chat_id")) is int and message["chat_id"] == chat_id
                    and message.get("is_outgoing") is True)

        events = []

        def capture(event):
            kind = event.get("@type")
            relevant = (
                kind in ("updateMessageSendSucceeded", "updateMessageSendFailed")
                and own_message(event.get("message"))
            ) or (kind == "updateDeleteMessages" and event.get("chat_id") == chat_id)
            if relevant:
                if len(events) >= 64:
                    raise ChannelError("delivery_unknown")
                events.append(event)

        try:
            owner = self._td.call("getMe", timeout=remaining())
            chat = self._td.call("getChat", chat_id=chat_id, timeout=remaining())
        except ChannelError:
            raise ChannelError("native_send_preflight_failed") from None
        if (owner.get("@type") != "user" or type(owner.get("id")) is not int or owner["id"] != self._owner
                or (owner.get("type") or {}).get("@type") != "userTypeRegular"
                or chat.get("@type") != "chat" or type(chat.get("id")) is not int or chat["id"] != chat_id
                or (chat.get("type") or {}).get("@type") != "chatTypePrivate"
                or (chat.get("type") or {}).get("user_id") != chat_id):
            raise ChannelError("native_send_forbidden")
        try:
            first = self._td.call("sendMessage", timeout=remaining(), on_update=capture, chat_id=chat_id,
                                  input_message_content={"@type": "inputMessageText",
                                                         "text": {"@type": "formattedText", "text": text,
                                                                  "entities": []}, "clear_draft": False})
        except ChannelError as exc:
            code = "native_send_rejected" if exc.code == "tdlib_sendMessage_failed" else "delivery_unknown"
            raise ChannelError(code) from None
        if not own_message(first) or not _positive(first.get("id")):
            raise ChannelError("delivery_unknown")
        first_id = first["id"]
        state = first.get("sending_state")
        if state is None:
            return NativeTextReceipt(self._owner, chat_id, first_id)
        kind = state.get("@type") if isinstance(state, dict) else None
        if kind == "messageSendingStateFailed":
            raise ChannelError("native_send_rejected")
        if kind != "messageSendingStatePending":
            raise ChannelError("delivery_unknown")
        buffered = iter(events)
        while True:
            try:
                remaining()
                event = next(buffered, None)
                if event is None:
                    event = self._td._receive(deadline)
            except ChannelError:
                raise ChannelError("delivery_unknown") from None
            kind = event.get("@type")
            if (kind == "updateDeleteMessages" and event.get("chat_id") == chat_id
                    and first_id in (event.get("message_ids") or [])):
                raise ChannelError("delivery_unknown")
            if event.get("old_message_id") != first_id or not own_message(event.get("message")):
                continue
            if kind == "updateMessageSendFailed":
                raise ChannelError("native_send_rejected")
            if kind == "updateMessageSendSucceeded":
                final = event["message"]
                if not _positive(final.get("id")) or final.get("sending_state") is not None:
                    raise ChannelError("delivery_unknown")
                return NativeTextReceipt(self._owner, chat_id, final["id"])
