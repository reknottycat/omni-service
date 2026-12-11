"""Opt-in offline MAX private-text contract. No SDK, credentials or event runner.

A future PyMax facade implements TextDriver; SDK lifecycle and normalization stay
behind that interface. Do not attach this bridge to personal_runner.run().
"""

from dataclasses import asdict, dataclass
import fcntl
import json
import math
import sqlite3
from pathlib import Path
import threading
from typing import Protocol

from .language import SimulationLanguage
from .models import ChannelError, InboundEvent
from .service import Service


def _identifier(value):
    return (isinstance(value, str) and 0 < len(value) <= 256
            and value.strip() == value and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def _key(*parts):
    return json.dumps(parts, ensure_ascii=False, separators=(',', ':'))


@dataclass(frozen=True)
class PrivateText:
    account_id: str
    chat_id: str
    sender_id: str
    message_id: str
    text: str
    timestamp: float
    chat_type: str = 'private'
    echo: bool = False


@dataclass(frozen=True)
class SendReceipt:
    account_id: str
    chat_id: str
    message_id: str
    status: str = 'accepted'  # acceptance is never a read/delivery confirmation


class TextDriver(Protocol):
    """One account; bounded I/O; poll replays uncommitted messages after failure.

    Normalize immutable platform IDs, direction and original timestamp. Never
    assign a new event ID on replay. Unknown send outcomes must not be retried
    inside the SDK facade. start/stop do not read app configuration or bind peers.
    """

    def start(self) -> None: ...
    def stop(self) -> None: ...
    def poll(self) -> tuple[PrivateText, ...]: ...
    def send_text(self, account_id: str, chat_id: str, text: str) -> SendReceipt: ...


@dataclass(frozen=True)
class PrivateBinding:
    account_id: str
    chat_id: str
    customer_id: str
    app_id: str
    room_id: str
    staff_ids: tuple[str, ...]

    def __post_init__(self):
        if (not all(_identifier(v) for v in (self.account_id, self.chat_id, self.customer_id,
                                            self.app_id, self.room_id))
                or not isinstance(self.staff_ids, tuple) or not self.staff_ids
                or len(set(self.staff_ids)) != len(self.staff_ids)
                or not all(_identifier(v) for v in self.staff_ids)):
            raise ChannelError('invalid_driver_binding')


class PrivateTextBridge(Service):
    """One pinned test conversation, manual only, independent SQLite and drain.

    Existing databases cannot be rebound. Revocation is durable and irreversible
    in this prototype. A lock serializes revocation with the platform call; it
    cannot undo a call already in progress. A process lock excludes another bridge
    using this database, but is not a lease on a remote Feishu event subscription.
    """

    def __init__(self, db_path, driver: TextDriver, feishu, binding: PrivateBinding, *,
                 enabled=False, language=None, clock=None):
        if enabled is not True:
            raise ChannelError('driver_disabled')
        if (binding.app_id != feishu.app_id or binding.room_id != feishu.chat_id
                or frozenset(binding.staff_ids) != frozenset(feishu.staff_ids)):
            raise ChannelError('driver_binding_mismatch')
        self.binding, self.driver, self.feishu = binding, driver, feishu
        self._binding_lock = threading.RLock()
        self._connected = False
        self._started = False
        self._closed = False
        try:
            # Acquire exclusive lock BEFORE preflight to ensure continuous lock
            self._owner_file = Path(db_path).open('a+b')
            try:
                fcntl.flock(self._owner_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                self._owner_file.close()
                raise ChannelError('driver_database_in_use') from None
            # Now run preflight with lock held; preflight checks file but doesn't open DB
            self._preflight_database(db_path, binding)
            # Store may need to bootstrap a header-only file (16 bytes = empty DB)
            # or create a fresh zero-byte file. Keep lock held during this.
            options = {'clock': clock} if clock else {}
            super().__init__(db_path, None, members=binding.staff_ids, language=language, **options)
            frozen = json.dumps(asdict(binding), sort_keys=True)
            self.account_key = 'private-driver:' + _key('max', binding.account_id)
            self.chat_key = _key('private', binding.chat_id)
            self.cid = 'private-driver:' + _key('max', binding.account_id, 'private', binding.chat_id)
            with self.store.transaction() as db:
                db.execute('CREATE TABLE IF NOT EXISTS private_driver_binding (singleton INTEGER PRIMARY KEY CHECK(singleton=1), binding TEXT NOT NULL, revoked INTEGER NOT NULL DEFAULT 0)')
                saved = db.execute('SELECT * FROM private_driver_binding').fetchone()
                if saved is None:
                    db.execute('INSERT INTO private_driver_binding(singleton,binding) VALUES(1,?)', (frozen,))
                    db.execute('''INSERT INTO conversations
                        (id,channel,account_id,chat_id,user_id,recipient_type,mode,room_id,room_status,created_at)
                        VALUES(?,'max',?,?,?,'private','manual',?,'ready',?)''',
                               (self.cid, self.account_key, self.chat_key, binding.customer_id,
                                binding.room_id, self.clock()))
                    db.executemany('INSERT INTO members VALUES(?,?)',
                                   ((self.cid, staff) for staff in binding.staff_ids))
                elif saved['binding'] != frozen:
                    raise ChannelError('driver_binding_mismatch')
            self.room_members_provider = None
        except BaseException:
            if hasattr(self, 'store'):
                super().close()
            if hasattr(self, '_owner_file'):
                self._owner_file.close()
            raise

    def _preflight_database(self, db_path: str, binding: PrivateBinding) -> None:
        """Read-only preflight: verify SQLite identity and binding before full init.

        Runs after lock acquisition but before opening the database for writes.
        Rejects non-SQLite files, existing unrelated databases, and binding mismatches.
        """
        path = Path(db_path)
        # Missing file = new database; Store will create it.
        if not path.exists():
            return
        # Read-only check: verify file is SQLite (first 16 bytes)
        with path.open('rb') as f:
            header = f.read(16)
        if len(header) < 16 or header != b'SQLite format 3\x00':
            raise ChannelError('driver_database_not_sqlite')

        # Verify file size
        file_size = path.stat().st_size
        if file_size < 16:
            raise ChannelError('driver_database_not_sqlite')

        # Files exactly 16 bytes are header-only empty databases - accept them
        # Store will bootstrap these into full databases
        if file_size == 16:
            return

        # For non-empty files, read-only check: verify binding matches
        # Use escaped read-only URI (no nolock to preserve SQLite internal checks)
        # The OS-level flock we hold prevents concurrent writers
        try:
            conn = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)
            try:
                conn.row_factory = sqlite3.Row
                cursor = conn.cursor()
                # Check if private_driver_binding table exists
                cursor.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='private_driver_binding'")
                binding_table_exists = cursor.fetchone() is not None

                if binding_table_exists:
                    # Database exists, check binding matches
                    cursor.execute('SELECT binding FROM private_driver_binding WHERE singleton=1')
                    row = cursor.fetchone()
                    if row is None:
                        # Table exists but no binding - treat as invalid
                        raise ChannelError('driver_database_invalid')
                    # Compare using sorted JSON to handle staff_ids tuple/list round-trip
                    saved_json = row['binding']
                    current_json = json.dumps(asdict(binding), sort_keys=True)
                    if saved_json != current_json:
                        raise ChannelError('driver_binding_mismatch')
                else:
                    # No binding table - check if it's a fresh empty DB or an unrelated DB
                    # Reject if user tables exist (not system tables like sqlite_)
                    # This allows tests to create temp tables without triggering rejection
                    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")
                    tables = cursor.fetchall()
                    if tables:
                        # Has user tables but no binding table = unrelated database
                        raise ChannelError('driver_database_not_empty')
                    # Fresh empty DB or only system tables - allowed
            finally:
                conn.close()
        except sqlite3.DatabaseError:
            # File is not a valid SQLite database (truncated, corrupted, etc.)
            raise ChannelError('driver_database_not_sqlite')

    def _authorized(self):
        with self.store.lock:
            row = self.store.db.execute('SELECT revoked FROM private_driver_binding').fetchone()
        if not row or row['revoked']:
            raise ChannelError('authorization_failed')

    def start(self):
        with self._binding_lock:
            self._authorized()
            self._connected = False
            try:
                if self._started:
                    self.driver.stop()
                    self._started = False
                self._started = True  # cleanup even if start partially initializes
                self.driver.start()
            except Exception:
                raise ChannelError('driver_disconnected') from None
            self._connected = True

    def poll_once(self):
        with self._binding_lock:
            self._authorized()
            if not self._connected:
                raise ChannelError('driver_disconnected')
            try:
                messages = self.driver.poll()
            except Exception:
                self._connected = False
                raise ChannelError('driver_disconnected') from None
            return [self.receive_customer(message) for message in messages]

    def receive_customer(self, message):
        with self._binding_lock:
            self._authorized()
            b = self.binding
            if (not isinstance(message, PrivateText) or message.account_id != b.account_id
                    or message.chat_id != b.chat_id or message.sender_id != b.customer_id
                    or message.chat_type != 'private' or message.echo is not False
                    or not _identifier(message.message_id)
                    or not isinstance(message.text, str) or not message.text.strip()
                    or len(message.text) > 4096 or '\x00' in message.text
                    or type(message.timestamp) not in (int, float)
                    or not math.isfinite(message.timestamp) or message.timestamp <= 0):
                return {'status': 'ignored_driver_message'}
            event = InboundEvent('max', self.account_key,
                                 _key('private', b.chat_id, message.message_id), self.chat_key,
                                 b.customer_id, message.message_id, message.text,
                                 timestamp=message.timestamp, recipient_type='private')
            return super().ingest(event)

    def receive_feishu(self, event):
        with self._binding_lock:
            self._authorized()
            b = self.binding
            if (event.channel != 'feishu' or event.account_id != b.app_id
                    or event.chat_id != b.room_id or event.user_id not in b.staff_ids
                    or event.event_type != 'message' or event.is_bot or event.attachments
                    or not isinstance(event.text, str) or not event.text.strip()
                    or len(event.text) > 4096 or '\x00' in event.text
                    or event.text.lstrip().startswith(('/', '／'))):
                raise ChannelError('forbidden')
            return super().ingest(event)

    def ingest(self, event):
        # Prevent accidental bypass via the public Service API / HTTP adapter.
        if event.channel == 'feishu':
            return self.receive_feishu(event)
        raise ChannelError('driver_normalization_required')

    def revoke(self):
        with self._binding_lock, self.store.transaction() as db:
            db.execute('UPDATE private_driver_binding SET revoked=1')
            db.execute("UPDATE outbox SET status='cancelled' WHERE status='pending'")
            db.execute("UPDATE messages SET status='cancelled' WHERE status='queued'")
            self._connected = False

    def _customer_mirror_body(self, db, conv, message, prefix=''):
        body = super()._customer_mirror_body(db, conv, message, prefix)
        return '[模拟翻译] ' + body if isinstance(self.language, SimulationLanguage) else body

    def _display_reply(self, text, language, author, sender_name=''):
        body = super()._display_reply(text, language, author, sender_name)
        return '[模拟翻译] ' + body if isinstance(self.language, SimulationLanguage) else body

    def _request(self, db, item, conv):
        if item['operation'] != 'send':
            raise ChannelError('unsupported')
        return json.loads(item['payload'])

    def _deliver(self, item, conv, request):
        with self._binding_lock:
            self._authorized()
            b = self.binding
            if (conv['id'] != self.cid or conv['room_id'] != b.room_id
                    or conv['channel'] != 'max' or conv['account_id'] != self.account_key
                    or conv['chat_id'] != self.chat_key or self.feishu.app_id != b.app_id
                    or self.feishu.chat_id != b.room_id
                    or frozenset(self.feishu.staff_ids) != frozenset(b.staff_ids)):
                raise ChannelError('driver_binding_mismatch')
            if item['channel'] == 'feishu':
                return self.feishu.send(request['text'], item['operation_key'])
            if item['channel'] != 'max' or not self._connected:
                raise ChannelError('driver_disconnected')
            with self.store.lock:
                message = self.store.db.execute('SELECT * FROM messages WHERE id=?', (item['message_id'],)).fetchone()
                member = self.store.db.execute('SELECT 1 FROM members WHERE conversation_id=? AND user_id=?',
                                               (self.cid, message['author_id'] if message else '')).fetchone()
            if not message or message['source_channel'] != 'feishu' or not member or message['author_id'] not in b.staff_ids:
                raise ChannelError('forbidden')
            self.feishu.preflight()  # current group and roster; failures precede MAX call
            try:
                receipt = self.driver.send_text(b.account_id, b.chat_id, request['text'])
            except Exception:
                # Facades must not retry. Even SDK exceptions may follow acceptance.
                raise ChannelError('delivery_unknown') from None
            if (not isinstance(receipt, SendReceipt) or receipt.status != 'accepted'
                    or receipt.account_id != b.account_id or receipt.chat_id != b.chat_id
                    or not _identifier(receipt.message_id)):
                raise ChannelError('delivery_unknown')
            return receipt.message_id

    def _success(self, db, item, external_id):
        super()._success(db, item, external_id)
        if item['channel'] == 'max' and item['operation'] == 'send':
            self._notify(db, self.cid, 'accepted:' + str(item['id']),
                         'MAX 平台已受理，非已读确认。消息 ' + item['message_id'] + '，平台 ID ' + external_id)

    def close(self):
        with self._binding_lock:
            if self._closed:
                return
            self._closed = True
            try:
                if self._started:
                    self.driver.stop()
            finally:
                self._connected = False
                super().close()
                self._owner_file.close()
