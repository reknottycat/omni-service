"""GH-27: public bridge API, durable queue and observed fake platform requests.
GH-29: database inode flock and preflight validation."""

from dataclasses import asdict, replace
import json
import sqlite3
from pathlib import Path
import tempfile
import threading
import unittest

from omni_service.driver_bridge import PrivateBinding, PrivateText, PrivateTextBridge, SendReceipt
from omni_service.models import ChannelError, InboundEvent
from omni_service.service import Service
from omni_service.simulation import FakePlatforms
from omni_service.transport import HttpTransport


BINDING = PrivateBinding('test-account', 'raw-chat', 'customer', 'cli_test', 'oc_test', ('ou_test',))


def write_header_only_db(path: Path) -> None:
    """Write exactly 16 bytes - SQLite header but no pages (invalid)."""
    path.write_bytes(b'SQLite format 3\x00')


def customer(**changes):
    return replace(PrivateText('test-account', 'raw-chat', 'customer', 'm1', 'Здравствуйте', 1000), **changes)


def staff(**changes):
    return replace(InboundEvent('feishu', 'cli_test', 'event1', 'oc_test', 'ou_test', 'om_staff',
                                '您好，我来帮您处理。', timestamp=1001), **changes)


class MemoryDriver:
    def __init__(self):
        self.messages = [customer()]
        self.sent = []
        self.receipt = SendReceipt('test-account', 'raw-chat', 'platform-id')
        self.disconnected = False
        self.started = False

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def poll(self):
        if self.disconnected:
            raise OSError('mock offline')
        return tuple(self.messages)

    def send_text(self, account_id, chat_id, text):
        self.sent.append((account_id, chat_id, text))
        if isinstance(self.receipt, Exception):
            raise self.receipt
        return self.receipt


class HTTPDriver:
    """Second independent facade over the existing local MAX fake HTTP service."""
    def __init__(self, platforms):
        self.transport = HttpTransport(platforms.urls)
        self.sent = []

    def start(self):
        pass

    def stop(self):
        pass

    def poll(self):
        return (customer(),)

    def send_text(self, account_id, chat_id, text):
        from omni_service.channels import send_request, parse_response
        request = send_request('max', account_id, chat_id, text)
        self.sent.append(request)
        payload = self.transport.send('max', request)
        mid = parse_response('max', 'send', payload)
        return SendReceipt(account_id, chat_id, mid)


class FakeFeishu:
    app_id = 'cli_test'
    chat_id = 'oc_test'
    staff_ids = {'ou_test'}

    def __init__(self):
        self.sent = []
        self.allowed = True

    def preflight(self):
        if not self.allowed:
            raise ChannelError('feishu_forbidden')

    def send(self, text, key):
        self.preflight()
        self.sent.append((text, key))
        return 'om_' + str(len(self.sent))


class DriverAcceptance(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.temp) / 'driver.sqlite3'
        self.feishu = FakeFeishu()
        self.driver = MemoryDriver()
        self.bridge = self.open()
        self.addCleanup(lambda: self.bridge.close())

    def open(self, **kwargs):
        return PrivateTextBridge(self.path, self.driver, self.feishu,
                                 kwargs.pop('binding', BINDING), enabled=True, clock=lambda: 1002, **kwargs)

    def prepare(self):
        self.bridge.start()
        self.bridge.poll_once()
        self.bridge.drain()

    def test_default_off_no_sdk_or_driver_start(self):
        with self.assertRaisesRegex(ChannelError, 'driver_disabled'):
            PrivateTextBridge(Path(self.temp) / 'disabled.sqlite3', self.driver, self.feishu, BINDING)
        self.assertFalse(self.driver.started)
        self.assertFalse((Path(self.temp) / 'disabled.sqlite3').exists())

    def test_two_way_text_receipt_replay_restart_and_manual_only(self):
        self.prepare()
        self.assertIn('客户 (max): Здравствуйте\n中文: 你好', self.feishu.sent[0][0])
        self.assertEqual(self.driver.sent, [])
        self.bridge.receive_feishu(staff())
        self.bridge.receive_feishu(staff())
        self.bridge.drain()
        self.assertEqual(self.driver.sent, [('test-account', 'raw-chat', '[模拟翻译] ou_test: Здравствуйте! Я помогу вам.')])
        self.assertTrue(any('MAX 平台已受理，非已读确认' in text for text, _ in self.feishu.sent))
        self.bridge.close()
        self.bridge = self.open()
        self.bridge.start()
        self.assertEqual(self.bridge.poll_once()[0]['status'], 'duplicate')
        self.assertEqual(self.bridge.receive_feishu(staff())['status'], 'duplicate')
        self.bridge.drain()
        self.assertEqual(len(self.driver.sent), 1)
        self.assertEqual(self.bridge.get_conversation(self.bridge.cid)['mode'], 'manual')

    def test_second_driver_uses_identical_business_path_and_raw_recipient(self):
        self.bridge.close()
        with FakePlatforms() as platforms:
            self.driver = HTTPDriver(platforms)
            self.bridge = self.open()
            self.prepare()
            self.bridge.receive_feishu(staff())
            self.bridge.drain()
            requests = [r for r in platforms.requests if r['channel'] == 'max']
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0]['query'], {'chat_id': ['raw-chat']})
            self.assertIn('Здравствуйте! Я помогу вам.', requests[0]['body']['text'])
            self.assertNotIn('private-driver', str(requests))

    def test_wrong_account_private_peer_sender_echo_and_bad_ids_are_ignored(self):
        for changes in ({'account_id': 'wrong'}, {'chat_id': 'stranger'}, {'sender_id': 'owner'},
                        {'chat_type': 'group'}, {'echo': True}, {'message_id': ''},
                        {'message_id': 'bad\n'}, {'timestamp': float('nan')}, {'text': ''}):
            with self.subTest(changes=changes):
                self.assertEqual(self.bridge.receive_customer(customer(**changes))['status'], 'ignored_driver_message')
        self.bridge.drain()
        self.assertEqual(self.feishu.sent, [])
        with self.bridge.store.lock:
            self.assertEqual(self.bridge.store.db.execute('SELECT count(*) FROM messages').fetchone()[0], 0)

    def test_wrong_app_room_staff_bot_or_command_rejected_before_queue(self):
        for changes in ({'account_id': 'cli_wrong'}, {'chat_id': 'oc_wrong'}, {'user_id': 'ou_wrong'},
                        {'is_bot': True}, {'text': '/resume'}, {'event_type': 'edit'}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ChannelError, 'forbidden'):
                self.bridge.receive_feishu(staff(**changes))
        self.bridge.drain()
        self.assertEqual(self.driver.sent, [])
        with self.assertRaisesRegex(ChannelError, 'driver_normalization_required'):
            self.bridge.ingest(InboundEvent('max', 'bad', 'e', 'c', 'u', 'm'))

    def test_pending_queue_survives_restart(self):
        self.prepare()
        self.bridge.receive_feishu(staff())
        self.bridge.close()
        self.bridge = self.open()
        self.bridge.start()
        self.bridge.drain()
        self.assertEqual(len(self.driver.sent), 1)

    def test_unknown_receipts_exceptions_never_retry_even_after_restart(self):
        for receipt in (None, SendReceipt('wrong', 'raw-chat', 'id'),
                        SendReceipt('test-account', 'wrong', 'id'),
                        SendReceipt('test-account', 'raw-chat', ''),
                        SendReceipt('test-account', 'raw-chat', 'id', 'read'),
                        TimeoutError('after send')):
            with self.subTest(receipt=receipt):
                self.prepare()
                self.driver.receipt = receipt
                self.bridge.receive_feishu(staff())
                self.bridge.drain()
                self.bridge.drain()
                self.bridge.close()
                self.bridge = self.open()
                self.bridge.start()
                self.bridge.drain()
                self.assertEqual(len(self.driver.sent), 1)
                with self.bridge.store.lock:
                    row = self.bridge.store.db.execute("SELECT status,attempts FROM outbox WHERE channel='max'").fetchone()
                self.assertEqual(tuple(row), ('unknown', 1))
                self.bridge.close()
                self.path = Path(self.temp) / ('next-' + str(len(list(Path(self.temp).iterdir()))) + '.sqlite3')
                self.driver, self.feishu = MemoryDriver(), FakeFeishu()
                self.bridge = self.open()

    def test_revoke_cancels_queue_and_is_durable(self):
        self.prepare()
        result = self.bridge.receive_feishu(staff())
        self.bridge.revoke()
        self.bridge.drain()
        self.assertEqual(self.driver.sent, [])
        self.assertEqual(self.bridge.get_conversation(self.bridge.cid)['messages'][-1]['status'], 'cancelled')
        self.bridge.close()
        self.bridge = self.open()
        with self.assertRaisesRegex(ChannelError, 'authorization_failed'):
            self.bridge.start()
        with self.assertRaisesRegex(ChannelError, 'authorization_failed'):
            self.bridge.receive_feishu(staff(message_id='new', event_id='new'))
        self.assertEqual(result['status'], 'queued')

    def test_rebinding_is_rejected_and_original_pending_work_not_retargeted(self):
        self.prepare()
        self.bridge.receive_feishu(staff())
        self.bridge.close()
        with self.assertRaisesRegex(ChannelError, 'driver_binding_mismatch'):
            self.open(binding=replace(BINDING, chat_id='different'))
        self.bridge = self.open()
        self.bridge.start()
        self.bridge.drain()
        self.assertEqual(self.driver.sent[0][1], 'raw-chat')

    def test_database_has_only_one_owner(self):
        with self.assertRaisesRegex(ChannelError, 'driver_database_in_use'):
            self.open()

    def test_current_group_and_membership_checked_at_send(self):
        self.prepare()
        self.bridge.receive_feishu(staff())
        self.feishu.allowed = False
        self.bridge.drain()
        self.assertEqual(self.driver.sent, [])

    def test_changed_feishu_scope_cannot_retarget_pending_work(self):
        self.prepare()
        self.bridge.receive_feishu(staff())
        self.feishu.chat_id = 'oc_changed'
        self.bridge.drain()
        self.assertEqual(self.driver.sent, [])
        self.assertEqual(len(self.feishu.sent), 1)

    def test_failed_start_or_poll_is_stopped_on_close(self):
        self.bridge.start()
        self.driver.disconnected = True
        with self.assertRaisesRegex(ChannelError, 'driver_disconnected'):
            self.bridge.poll_once()
        self.bridge.close()
        self.assertFalse(self.driver.started)

    def test_translation_failure_keeps_original_and_sends_no_fake_translation(self):
        self.bridge.start()
        self.bridge.receive_customer(customer(text='Неизвестная фраза'))
        self.bridge.drain()
        self.assertIn('Неизвестная фраза', self.feishu.sent[0][0])
        self.assertIn('[翻译不可用]', self.feishu.sent[0][0])
        self.bridge.receive_feishu(staff(text='没有对应翻译的消息'))
        self.bridge.drain()
        self.assertEqual(self.driver.sent, [])
        self.assertTrue(any('翻译不可用' in text for text, _ in self.feishu.sent))

    def test_revocation_serializes_with_already_started_send(self):
        self.prepare()
        entered, release, revoked = threading.Event(), threading.Event(), threading.Event()
        original_send = self.driver.send_text

        def blocked_send(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError()
            return original_send(*args)

        self.driver.send_text = blocked_send
        self.bridge.receive_feishu(staff())
        drain = threading.Thread(target=self.bridge.drain)
        drain.start()
        self.assertTrue(entered.wait(3))
        revoker = threading.Thread(target=lambda: (self.bridge.revoke(), revoked.set()))
        revoker.start()
        try:
            self.assertFalse(revoked.wait(.1))
        finally:
            release.set()
            drain.join(5)
            revoker.join(5)
        self.assertTrue(revoked.is_set())
        self.assertEqual(len(self.driver.sent), 1)  # already-started send cannot be unsent
        with self.assertRaisesRegex(ChannelError, 'authorization_failed'):
            self.bridge.receive_feishu(staff(message_id='next', event_id='next'))

    def test_disconnected_max_does_not_block_feishu_or_independent_telegram(self):
        self.prepare()
        self.driver.disconnected = True
        with self.assertRaisesRegex(ChannelError, 'driver_disconnected'):
            self.bridge.poll_once()
        self.bridge.receive_customer(customer(message_id='m2'))
        self.bridge.drain()
        self.assertEqual(len(self.feishu.sent), 2)
        with FakePlatforms() as platforms:
            telegram = Service(Path(self.temp) / 'telegram.sqlite3', HttpTransport(platforms.urls), clock=lambda: 1002)
            self.addCleanup(telegram.close)
            telegram.ingest(InboundEvent('telegram', 'bot', 't1', '42', '42', 't1', 'Здравствуйте', timestamp=1000))
            telegram.drain()
            self.assertEqual(len([r for r in platforms.requests if r['channel'] == 'telegram']), 1)
        self.bridge.start()
        self.bridge.receive_feishu(staff())
        self.bridge.drain()
        self.assertEqual(len(self.driver.sent), 1)

    def test_zero_byte_database_creates_new_store(self):
        # Fresh zero-byte file should work - Store bootstraps it
        new_path = Path(self.temp) / 'fresh.sqlite3'
        new_path.write_bytes(b'')
        new_driver = MemoryDriver()
        new_feishu = FakeFeishu()
        bridge = PrivateTextBridge(new_path, new_driver, new_feishu, BINDING, enabled=True)
        self.addCleanup(bridge.close)
        bridge.start()
        bridge.poll_once()
        bridge.drain()
        bridge.receive_feishu(staff())
        bridge.drain()
        self.assertEqual(len(new_driver.sent), 1)
        # Verify binding was saved
        with bridge.store.lock:
            row = bridge.store.db.execute('SELECT binding FROM private_driver_binding').fetchone()
            self.assertIsNotNone(row)


class DatabasePreflight(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())

    def open(self, path, binding=BINDING):
        return PrivateTextBridge(path, MemoryDriver(), FakeFeishu(), binding, enabled=True)

    def test_header_only_16_byte_file_rejected(self):
        path = Path(self.temp) / 'header_only.sqlite3'
        write_header_only_db(path)
        with self.assertRaisesRegex(ChannelError, 'driver_database_not_sqlite'):
            self.open(path)

    def test_arbitrary_table_without_binding_rejected(self):
        path = Path(self.temp) / 'unrelated.sqlite3'
        conn = sqlite3.connect(path)
        try:
            conn.execute('CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT)')
            conn.execute('CREATE VIEW user_view AS SELECT * FROM users')
            conn.commit()
        finally:
            conn.close()
        with self.assertRaisesRegex(ChannelError, 'driver_database_not_empty'):
            self.open(path)

    def test_view_only_database_without_binding_rejected(self):
        path = Path(self.temp) / 'view-only.sqlite3'
        conn = sqlite3.connect(path)
        try:
            conn.execute('CREATE VIEW fixture_view AS SELECT 1 AS value')
            conn.commit()
        finally:
            conn.close()
        with self.assertRaisesRegex(ChannelError, 'driver_database_not_empty'):
            self.open(path)

    def test_user_version_only_database_without_binding_rejected(self):
        path = Path(self.temp) / 'user-version.sqlite3'
        conn = sqlite3.connect(path)
        try:
            conn.execute('PRAGMA user_version=1')
        finally:
            conn.close()
        self.assertGreater(path.stat().st_size, 0)
        with self.assertRaisesRegex(ChannelError, 'driver_database_not_empty'):
            self.open(path)

    def test_zero_byte_database_with_nonempty_sidecar_rejected(self):
        for suffix in ('-wal', '-journal'):
            with self.subTest(suffix=suffix):
                path = Path(self.temp) / ('sidecar-' + suffix[1:] + '.sqlite3')
                path.write_bytes(b'')
                sidecar = Path(str(path) + suffix)
                sidecar.write_bytes(b'pending database recovery')
                before = sidecar.read_bytes()
                with self.assertRaisesRegex(ChannelError, 'driver_database_invalid'):
                    self.open(path)
                self.assertEqual(path.read_bytes(), b'')
                self.assertEqual(sidecar.read_bytes(), before)

    def test_wrong_binding_rejected_without_recovering_inflight_data(self):
        path = Path(self.temp) / 'wrong_binding.sqlite3'
        conn = sqlite3.connect(path)
        try:
            conn.execute('''CREATE TABLE private_driver_binding(
                singleton INTEGER PRIMARY KEY, binding TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0)''')
            conn.execute('INSERT INTO private_driver_binding(singleton,binding) VALUES(1,?)',
                         (json.dumps(asdict(BINDING), sort_keys=True),))
            conn.execute('''CREATE TABLE conversations(
                id TEXT PRIMARY KEY, channel TEXT, account_id TEXT, chat_id TEXT, user_id TEXT,
                recipient_type TEXT, language TEXT, language_at REAL, last_customer_at REAL,
                mode TEXT, room_id TEXT, room_status TEXT, created_at REAL)''')
            conn.execute('''INSERT INTO conversations(id,channel,account_id,chat_id,user_id,
                recipient_type,mode,room_id,room_status,created_at)
                VALUES('conversation','max','account','chat','customer','private','manual','room','ready',1)''')
            conn.execute('''CREATE TABLE messages(
                id TEXT PRIMARY KEY, conversation_id TEXT, source_channel TEXT, source_id TEXT,
                direction TEXT, author_id TEXT, status TEXT, recall_status TEXT, created_at REAL)''')
            conn.execute("INSERT INTO messages VALUES('message','conversation','feishu','source','outbound','staff','queued',NULL,1)")
            conn.execute('''CREATE TABLE outbox(
                id INTEGER PRIMARY KEY AUTOINCREMENT, operation_key TEXT UNIQUE NOT NULL,
                conversation_id TEXT NOT NULL, message_id TEXT, channel TEXT NOT NULL,
                operation TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
                attempts INTEGER NOT NULL, available_at REAL NOT NULL, last_error TEXT NOT NULL DEFAULT '',
                external_id TEXT)''')
            conn.execute("INSERT INTO outbox(operation_key,conversation_id,message_id,channel,operation,payload,status,attempts,available_at) VALUES('out','conversation','message','max','send','{}','inflight',1,1)")
            conn.commit()
        finally:
            conn.close()

        def read_snapshot():
            conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
            try:
                return {
                    table: [tuple(item) for item in conn.execute(f'SELECT * FROM {table} ORDER BY rowid')]
                    for table in ('private_driver_binding', 'conversations', 'messages', 'outbox')
                }
            finally:
                conn.close()

        bytes_before = path.read_bytes()
        rows_before = read_snapshot()
        self.assertEqual(rows_before['outbox'][0][7], 'inflight')
        with self.assertRaisesRegex(ChannelError, 'driver_binding_mismatch'):
            self.open(path, replace(BINDING, chat_id='different-chat'))
        self.assertEqual(path.read_bytes(), bytes_before)
        self.assertEqual(read_snapshot(), rows_before)


if __name__ == '__main__':
    unittest.main()
