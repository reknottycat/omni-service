"""Rehearse explicit staff Telegram sends without real clients or credentials."""
import tempfile
import unittest

from omni_service.models import ChannelError, InboundEvent
from omni_service.personal_runner import PersonalBridge
from omni_service.telegram_account_send import NativeTextReceipt


class Feishu:
    chat_id = "room-1"
    app_id = "app"
    staff_ids = frozenset(("staff", "other"))
    bot_app_ids = frozenset(("bot",))

    def __init__(self):
        self.roster = set(self.staff_ids)
        self.receipts = []

    def group_members(self, chat_id):
        assert chat_id == self.chat_id
        return self.roster

    def preflight(self, **kwargs):
        return None

    def send(self, text, key, **kwargs):
        self.receipts.append((key, text))
        return "feishu-receipt"


class Telegram:
    def __init__(self):
        self.calls = []

    def call(self, method, request):
        self.calls.append(method)
        assert method == "getBusinessConnection"
        return {"id": "conn", "user": {"id": 6}, "is_enabled": True, "can_reply": True,
                "rights": {"can_reply": True}, "date": 1}


class Native:
    def __init__(self):
        self.calls = []
        self.result = NativeTextReceipt(6, 71, 407)

    def send(self, peer, text):
        self.calls.append((peer, text))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class Language:
    def translate(self, text, source, target):
        assert (source, target) == ("zh", "ru")
        return "Привет" if text == "您好" else text


class NativeStaffRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = self.temp.name + "/bridge.sqlite"
        self.feishu, self.api, self.native = Feishu(), Telegram(), Native()
        self.service = None
        self.addCleanup(self.close)
        self.start()
        with self.service.store.transaction() as db:
            db.execute("UPDATE conversations SET last_customer_at=10,language='ru'")

    def close(self):
        if self.service:
            self.service.close()
            self.service = None

    def start(self, enabled=True):
        self.close()
        self.service = PersonalBridge(self.path, self.api, self.feishu, owner=6,
                                      connection_id="conn", bot_id=12, peer=71, clock=lambda: 200000,
                                      language=Language(), native_sender=self.native if enabled else None,
                                      native_scope=[("room-1", "71", "staff")] if enabled else ())

    def event(self, eid="e1", source_id="m1", staff="staff", text="您好", **kwargs):
        data = {"channel": "feishu", "account_id": "app", "event_id": eid, "chat_id": "room-1",
                "user_id": staff, "message_id": source_id, "text": text, "timestamp": 200001, **kwargs}
        return self.service.receive_feishu(InboundEvent(**data))

    def native_row(self):
        return self.service.store.db.execute("SELECT * FROM outbox WHERE channel='telegram_native'").fetchone()

    def test_staff_send_old_dialog_once_verified_feishu_receipt_and_no_bot_recall(self):
        first = self.event()
        self.assertEqual(first["status"], "queued")
        self.assertEqual(self.event()["status"], "duplicate")
        self.assertEqual(self.event("e2")["status"], "duplicate_message")
        self.assertEqual(self.event("e3", text="alternative")["status"], "duplicate_message")
        self.assertNotIn("getBusinessConnection", self.api.calls)
        self.service.drain()
        self.assertEqual(self.native.calls, [(71, "Привет")])
        self.assertEqual((self.native_row()["status"], self.native_row()["external_id"]), ("sent", "tdlib:407"))
        self.assertIsNone(self.service.store.db.execute("SELECT external_id FROM messages").fetchone()[0])
        self.assertEqual(self.service.recall(first["message_id"], first["conversation_id"], "staff")["status"], "unsupported")
        self.assertEqual(len(self.feishu.receipts), 1)
        self.assertIn("Telegram 已确认发送", self.feishu.receipts[0][1])
        self.assertNotIn("sendMessage", self.api.calls)

    def test_business_echo_matches_only_confirmed_native_receipt(self):
        self.service.language.detect = lambda text, fallback: fallback
        self.service.telegram.policy.apply_connection(self.api.call("getBusinessConnection", {}))
        self.native.result = NativeTextReceipt(6, 71, 407 << 20)
        self.event()
        self.service.drain()

        def owner_update(update_id, wire_id):
            events = self.service.telegram.policy.parse({
                "update_id": update_id, "business_message": {
                    "message_id": wire_id, "business_connection_id": "conn", "date": 200003,
                    "chat": {"type": "private", "id": 71},
                    "from": {"id": 6, "is_bot": False}, "text": "Привет",
                },
            })
            event, = events
            return self.service.receive_telegram(event)["status"]

        self.assertEqual(owner_update(123, 407), "native_owner_echo")
        self.service.drain()
        self.assertEqual(len(self.feishu.receipts), 1)
        self.assertEqual(owner_update(124, 408), "owner_mirrored")
        self.service.drain()
        self.assertEqual(len(self.feishu.receipts), 2)
        self.assertEqual(len(self.native.calls), 1)

    def test_disabled_wrong_staff_or_room_submit_zero(self):
        self.assertIsNone(self.event(chat_id="elsewhere"))
        with self.assertRaisesRegex(ChannelError, "native_send_forbidden"):
            self.event(staff="other")
        self.assertIsNone(self.native_row())
        self.assertFalse(self.native.calls)
        blocked = self.service.store.db.execute("SELECT COUNT(*) FROM outbox WHERE channel='telegram'").fetchone()[0]
        self.assertEqual(blocked, 0)

    def test_live_roster_revoked_after_enqueue(self):
        self.event()
        self.feishu.roster.discard("staff")
        self.service.drain()
        self.assertFalse(self.native.calls)
        self.assertEqual(self.native_row()["status"], "failed")

    def test_accept_then_restart_before_sqlite_receipt_never_replays(self):
        self.event()
        # The existing drain commits its claim before invoking the external transport.
        outgoing = self.service._success
        def crash(db, item, external_id):
            if item["channel"] == "telegram_native":
                raise SystemExit(3)
            return outgoing(db, item, external_id)
        self.service._success = crash
        with self.assertRaises(SystemExit):
            self.service.drain()
        self.assertEqual(self.native_row()["status"], "inflight")
        self.start()
        self.service.drain()
        self.assertEqual(self.native_row()["status"], "unknown")
        self.assertEqual(self.native.calls, [(71, "Привет")])
        self.assertEqual(len(self.feishu.receipts), 1)
        self.assertIn("请勿重复发送", self.feishu.receipts[0][1])

    def test_ambiguous_accept_or_wrong_scope_receipt_never_claims_success(self):
        self.event()
        self.native.result = NativeTextReceipt(6, 7, 407)
        self.service.drain()
        self.assertEqual(self.native_row()["status"], "unknown")
        self.start()
        self.service.drain()
        self.assertEqual(self.native.calls, [(71, "Привет")])
        self.assertNotIn("确认发送", self.feishu.receipts[0][1])

    def test_ordinary_business_text_never_falls_back_to_native_when_disabled(self):
        self.start(enabled=False)
        self.assertEqual(self.event()["status"], "queued")
        self.service.drain()
        row = self.service.store.db.execute("SELECT * FROM outbox WHERE channel='telegram'").fetchone()
        self.assertEqual((row["status"], row["last_error"]), ("failed", "blocked_window"))
        self.assertFalse(self.native.calls)

    def test_internal_mentions_and_commands_do_not_become_native_messages(self):
        self.assertEqual(self.event(text="@staff 内部讨论")["status"], "internal_only")
        self.event("e2", "m2", text="/tg-send 您好")
        self.service.drain()
        self.assertFalse(self.native.calls)
        self.assertIsNone(self.native_row())
        self.assertNotIn("sendMessage", self.api.calls)

    def test_stale_room_binding_blocks_plain_text_instead_of_falling_back(self):
        self.service._native_scope_keys = frozenset([("room-1", "72", "staff")])
        with self.assertRaisesRegex(ChannelError, "native_send_forbidden"):
            self.event()
        self.assertFalse(self.native.calls)
        self.assertEqual(self.service.store.db.execute(
            "SELECT COUNT(*) FROM outbox WHERE channel IN ('telegram','telegram_native')"
        ).fetchone()[0], 0)

    def test_queued_work_cannot_move_to_different_peer_or_run_with_switch_off(self):
        self.event()
        with self.service.store.transaction() as db:
            db.execute("""UPDATE outbox SET payload=json_set(payload,'$.peer','72')
                          WHERE channel='telegram_native'""")
        self.service.drain()
        self.assertEqual(self.native_row()["status"], "failed")
        self.assertFalse(self.native.calls)
        self.event("e2", "m2")
        self.start(enabled=False)
        self.service.drain()
        self.assertFalse(self.native.calls)
        self.assertEqual(self.service.store.db.execute(
            "SELECT COUNT(*) FROM outbox WHERE channel='telegram_native' AND status='failed'").fetchone()[0], 2)
