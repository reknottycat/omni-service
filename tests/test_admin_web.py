"""Admin HTTP identity, authorization and publication boundaries."""

from contextlib import closing
from urllib.parse import quote
import http.client
import json
from pathlib import Path
import threading
import unittest
from types import SimpleNamespace

from omni_service.admin_web import create_admin_server
from omni_service.models import ChannelError, InboundEvent
from omni_service.service import Service
from omni_service.simulation import FakePlatforms
from omni_service.transport import HttpTransport


class FakeIdentity:
    redirect_uri = "https://ops.example:443/admin/auth/callback"
    state_cookie_name = "mock-state"
    session_cookie_name = "mock-session"

    def begin(self):
        return "https://auth.example/consent", "mock-state=nonce; Path=/; HttpOnly"

    def finish(self, *, code, state, state_cookie):
        if (code, state, state_cookie) != ("code", "nonce", "nonce"):
            raise ChannelError("admin_oauth_state")
        return "mock-session=admin; Path=/; HttpOnly", self.clear_state_cookie()

    def read_session(self, value):
        if value in ("admin", "staff", "employee-admin", "employee-staff"):
            return SimpleNamespace(user_id=value, csrf_token="csrf-" + value)
        return None

    def clear_state_cookie(self):
        return "mock-state=; Path=/; Max-Age=0"

    def clear_session_cookie(self):
        return "mock-session=; Path=/; Max-Age=0"


class SettingsProbe:
    def __init__(self):
        self.calls = []

    def admin_state(self, user):
        return {"role": user, "conversations": []}

    def admin_update_defaults(self, user, changes):
        self.calls.append(("defaults", user, changes))
        return {"status": "saved"}

    def admin_update_conversation(self, user, cid, changes):
        self.calls.append(("conversation", user, cid, changes))
        return {"status": "saved"}

    def admin_set_command_policy(self, user, command, policy):
        self.calls.append(("command", user, command, policy))
        return {"status": "saved"}

    def admin_prepare_welcome(self, user):
        if user != "admin":
            raise ChannelError("forbidden")
        return {"document_url": "https://example.feishu.cn/docx/allowed"}

    def admin_preview_welcome(self, user, compiled):
        self.calls.append(("preview", user, compiled))
        return {"version": "fixture-version", **compiled}

    def admin_publish_welcome(self, user, version):
        self.calls.append(("publish", user, version))
        return {"status": "published"}

    def admin_rollback_welcome(self, user, version):
        self.calls.append(("rollback", user, version))
        return {"status": "published"}


class TemplateProbe:
    def __init__(self):
        self.calls = []

    def read(self, url):
        self.calls.append(url)
        return {"items": [{"type": "text", "text": "您好"}]}


class AdminHTTPTests(unittest.TestCase):
    def setUp(self):
        self.service, self.templates = SettingsProbe(), TemplateProbe()
        self.server = create_admin_server(self.service, FakeIdentity(), self.templates)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": .01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, *, body=None, user=None, origin="https://ops.example",
                csrf=None, cookie=None):
        headers = {}
        if cookie or user:
            headers["Cookie"] = cookie or f"mock-session={user}"
        if body is not None:
            headers.update({"Origin": origin, "Content-Type": "application/json"})
            if csrf or user:
                headers["X-Omni-CSRF"] = csrf or f"csrf-{user}"
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        with closing(conn):
            conn.request("GET" if body is None else "POST", path,
                         body=None if body is None else json.dumps(body), headers=headers)
            with conn.getresponse() as result:
                data = result.read()
                if result.headers.get_content_type() == "application/json":
                    data = json.loads(data)
                return result.status, result.headers, data

    def test_login_redirect_cookies_and_state_are_separated(self):
        status, headers, html = self.request("/admin/")
        self.assertEqual(status, 200)
        self.assertIn(b"OmniService", html)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn(b"csrf-admin", html)
        self.assertEqual(self.request("/admin/api/state")[0], 401)
        status, headers, _ = self.request("/admin/auth/login")
        self.assertEqual((status, headers["Location"]), (303, "https://auth.example/consent"))
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        status, headers, _ = self.request("/admin/auth/callback?code=code&state=nonce")
        self.assertEqual((status, headers["Location"]), (303, "/admin/?login=failed"))
        status, headers, _ = self.request("/admin/auth/callback?code=code&state=nonce", cookie="mock-state=nonce")
        self.assertEqual((status, headers["Location"]), (303, "/admin/"))
        self.assertEqual(len(headers.get_all("Set-Cookie")), 2)
        status, _, state = self.request("/admin/api/state", user="admin")
        self.assertEqual((status, state["user_id"], state["csrf_token"]), (200, "admin", "csrf-admin"))

    def test_mutations_require_both_csrf_checks_and_call_service_with_session_user(self):
        defaults = {"reply_assist": True}
        route = "/admin/api/defaults"
        self.assertEqual(self.request(route, body=defaults, user="admin", origin="https://other.example")[0], 403)
        self.assertEqual(self.request(route, body=defaults, user="admin", csrf="wrong")[0], 403)
        self.assertEqual(self.request(route, body=defaults)[0], 401)
        self.assertEqual(self.service.calls, [])
        self.assertEqual(self.request(route, body={**defaults, "user_id": "spoof"}, user="admin")[0], 200)
        self.assertEqual(self.service.calls[0][:2], ("defaults", "admin"))
        self.request("/admin/api/conversations/conv_1", body={"show_labels": True}, user="staff")
        self.request("/admin/api/command-policy", body={"command_id": "/标签", "policy": "staff"}, user="admin")
        self.assertEqual(self.service.calls[-2:], [
            ("conversation", "staff", "conv_1", {"show_labels": True}),
            ("command", "admin", "/标签", "staff"),
        ])
        status, headers, _ = self.request("/admin/api/logout", body={}, user="admin")
        self.assertEqual(status, 204)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])

    def test_welcome_preview_uses_only_permission_checked_document_and_separate_publish(self):
        route = "/admin/api/welcome/preview"
        self.assertEqual(self.request(route, body={}, user="staff")[0], 403)
        self.assertEqual(self.templates.calls, [])
        status, _, result = self.request(route, body={"document_url": "https://untrusted.example"}, user="admin")
        self.assertEqual((status, result["items"][0]["text"]), (200, "您好"))
        self.assertEqual(self.templates.calls, ["https://example.feishu.cn/docx/allowed"])
        self.assertEqual([call[0] for call in self.service.calls], ["preview"])
        self.request("/admin/api/welcome/publish", body={"version": result["version"]}, user="admin")
        self.request("/admin/api/welcome/rollback", body={"version": "old"}, user="admin")
        self.assertEqual(self.service.calls[-2:], [("publish", "admin", "fixture-version"), ("rollback", "admin", "old")])


class MessageTraceHTTPTests(unittest.TestCase):
    def test_scoped_trace_through_real_http_handler(self):
        platforms = self.enterContext(FakePlatforms())
        transport = HttpTransport(platforms.urls)
        svc = Service(':memory:', transport, members=('employee-admin', 'employee-staff'))
        self.addCleanup(svc.close)
        svc.configure_management(['employee-admin'])
        server = create_admin_server(svc, FakeIdentity(), None)
        thread = threading.Thread(target=server.serve_forever,
                                  kwargs={'poll_interval': .01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def get(cid, user=None, suffix=''):
            headers = {'Cookie': 'mock-session=' + user} if user else {}
            with closing(http.client.HTTPConnection(*server.server_address, timeout=3)) as conn:
                conn.request('GET', '/admin/api/message-trace/' + cid + suffix, headers=headers)
                with conn.getresponse() as response:
                    self.assertEqual(response.headers['Cache-Control'], 'no-store')
                    return response.status, json.loads(response.read())

        def contact(account):
            result = svc.ingest(InboundEvent('telegram', account, 'incoming', '101', '101', '5',
                                            text='客户私密正文', sender_name='Same name', language_hint='zh'))
            cid = result['conversation_id']
            svc.handoff(cid)
            svc.drain()
            return cid, svc.get_conversation(cid)['room_id']

        one, room_one = contact('logistics-binding')
        two, room_two = contact('other-binding')
        self.assertNotEqual((one, room_one), (two, room_two))
        self.assertNotEqual(room_one, room_two)
        events = []
        for index, room in enumerate((room_one, room_two)):
            if index:
                platforms.fail_next('telegram', 'send', status=403, body={'ok': False})
            events.append(svc.ingest(InboundEvent('feishu', 'team', f'evt-{index}', room, 'employee-staff',
                                                 'same-source-id', text='客服私密正文')))
            svc.drain()

        self.assertEqual(get(one)[0], 401)
        self.assertEqual(get(one, 'employee-staff')[0], 403)
        self.assertEqual(get('missing', 'employee-admin')[0], 404)
        self.assertEqual(get(one, 'employee-admin', '?bad=1')[0], 400)
        for cid, room, account, event, expected_state in zip(
                (one, two), (room_one, room_two), ('logistics-binding', 'other-binding'),
                events, ('sent', 'failed')):
            status, data = get(cid, 'employee-admin', '?message=' + quote('same-source-id'))
            self.assertEqual(status, 200)
            self.assertEqual(data['current_binding']['account_id'], account)
            self.assertEqual(data['current_binding']['room_id'], room)
            msg, = data['messages']
            self.assertEqual((msg['id'], msg['author_id'], msg['direction']),
                             (event['message_id'], 'employee-staff', 'outbound'))
            self.assertEqual((msg['route_at_capture']['account_id'], msg['route_at_capture']['room_id']),
                             (account, room))
            step, = msg['delivery']
            self.assertEqual((step['channel'], step['status']), ('telegram', expected_state))
            self.assertEqual(bool(step['external_id']), expected_state == 'sent')
            self.assertEqual(bool(step['last_error']), expected_state == 'failed')
            self.assertNotIn('私密正文', json.dumps(get(cid, 'employee-admin')[1], ensure_ascii=False))
        self.assertEqual(get(one, 'employee-admin', '?message=' + events[1]['message_id'])[1]['messages'], [])
        self.assertEqual(get(one, 'employee-admin', '?message=5')[1]['messages'][0]['author_id'], '101')

        # A later room change must not rewrite a recorded route. A legacy row has no snapshot.
        with svc.store.transaction() as db:
            db.execute("UPDATE conversations SET room_id='fixture-replacement' WHERE id=?", (one,))
            db.execute("DELETE FROM message_routes WHERE message_id IN "
                       "(SELECT id FROM messages WHERE conversation_id=? AND source_id='5')", (one,))
        history = get(one, 'employee-admin')[1]
        self.assertEqual(history['current_binding']['room_id'], 'fixture-replacement')
        recorded = next(msg for msg in history['messages'] if msg['id'] == events[0]['message_id'])
        legacy = next(msg for msg in history['messages'] if msg['source_id'] == '5')
        self.assertEqual(recorded['route_at_capture']['room_id'], room_one)
        self.assertIsNone(legacy['route_at_capture'])

        # Feishu helper sends intentionally have no message_id; associate only
        # the exact known keys for this message and its own conversation.
        with svc.store.transaction() as db:
            first_id = db.execute('SELECT id FROM messages WHERE conversation_id=? AND source_id=?',
                                  (one, 'same-source-id')).fetchone()['id']
            second_id = db.execute('SELECT id FROM messages WHERE conversation_id=? AND source_id=?',
                                   (two, 'same-source-id')).fetchone()['id']
            helper_ids = []
            for index, prefix in enumerate(('owner:', 'media-caption:', 'history-ai:',
                                            'delete-ai-history:', 'staff-sent:')):
                cursor = db.execute('''INSERT INTO outbox(
                    operation_key,conversation_id,message_id,channel,operation,payload,
                    status,attempts,available_at,external_id)
                    VALUES(?,?,NULL,'feishu',?,?, 'sent',1,1000,?)''',
                    (prefix + first_id, one, 'delete' if index == 3 else 'send',
                     '{"fixture":true}', f'feishu-helper-{index}'))
                helper_ids.append(cursor.lastrowid)
            foreign = db.execute('''INSERT INTO outbox(
                operation_key,conversation_id,message_id,channel,operation,payload,
                status,attempts,available_at,external_id)
                VALUES(?,?,NULL,'feishu','send','{"fixture":true}','sent',1,1000,'foreign-helper')''',
                                 ('staff-sent:' + second_id, two)).lastrowid
            # Record an independent Telegram deletion receipt and status snapshot.
            db.execute("UPDATE messages SET recall_status='deleted' WHERE id=?", (first_id,))
            db.execute('''INSERT INTO outbox(
                operation_key,conversation_id,message_id,channel,operation,payload,
                status,attempts,available_at,external_id)
                VALUES(?,?,?,'telegram','delete','{"fixture":true}','sent',1,1000,'telegram-delete-receipt')''',
                       ('trace-delete:' + first_id, one, first_id))

        def snapshot(table):
            with svc.store.lock:
                return [tuple(row) for row in svc.store.db.execute(
                    f'SELECT * FROM {table} ORDER BY rowid')]

        messages_before, outbox_before = snapshot('messages'), snapshot('outbox')
        status, traced = get(one, 'employee-admin', '?message=' + quote('same-source-id'))
        self.assertEqual(status, 200)
        traced_message, = traced['messages']
        self.assertEqual(traced_message['recall_status'], 'deleted')
        self.assertEqual({step['id'] for step in traced_message['delivery']} & set(helper_ids),
                         set(helper_ids))
        self.assertNotIn(foreign, {step['id'] for step in traced_message['delivery']})
        self.assertTrue(any(step['channel'] == 'telegram' and step['external_id']
                            for step in traced_message['delivery']))
        self.assertTrue(any(step['channel'] == 'telegram' and step['operation'] == 'delete'
                            and step['external_id'] == 'telegram-delete-receipt'
                            for step in traced_message['delivery']))
        self.assertEqual(snapshot('messages'), messages_before)
        self.assertEqual(snapshot('outbox'), outbox_before)

        page = (Path(__file__).resolve().parents[1] / 'src' / 'omni_service' / 'admin_page.html').read_text()
        self.assertIn("msg.source_channel === 'telegram' ? 'Telegram → 飞书'", page)
