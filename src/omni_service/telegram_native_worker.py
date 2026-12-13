"""Private, default-off process transport for the one authorized native sender."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading

from .models import ChannelError
from .telegram_account_send import NativeTextReceipt, _positive
from .telegram_native_preflight import StaffScope, _unique
from .telegram_native_session import open_authorized_session

_MAX = 65536
_REJECTED = {"native_send_forbidden", "native_send_preflight_failed",
             "native_send_rejected", "invalid_payload", "native_send_invalid_scope"}


def _write(sock, fields):
    payload = json.dumps(fields, ensure_ascii=True, separators=(",", ":")).encode()
    if len(payload) > _MAX or sock.send(payload) != len(payload):
        raise ChannelError("native_worker_protocol")


def _read(sock):
    payload, _, flags, _ = sock.recvmsg(_MAX)
    if not payload:
        return None
    if flags & socket.MSG_TRUNC:
        raise ChannelError("native_worker_protocol")
    try:
        obj = json.loads(payload, object_pairs_hook=_unique)
    except (ValueError, UnicodeError, RecursionError):
        raise ChannelError("native_worker_protocol") from None
    if type(obj) is not dict:
        raise ChannelError("native_worker_protocol")
    return obj


def _valid_text(value):
    return type(value) is str and bool(value.strip()) and len(value) <= 4096


def _serve(sock, *, opener=open_authorized_session):
    """Accept only setup on the inherited endpoint, then text for a fixed peer."""
    try:
        options = _read(sock)
        if set(options or {}) != {"scope", "library", "sha256", "profile", "application", "key"}:
            return
        scope = StaffScope(**options["scope"])
        key = bytes.fromhex(options.pop("key"))
        options.update(scope=scope, application=tuple(options["application"]), database_key=key)
        with opener(enabled=True, **options) as sender:
            _write(sock, {"ready": scope.fingerprint()})
            while (request := _read(sock)) is not None:
                if set(request) != {"text"} or not _valid_text(request["text"]):
                    return
                try:
                    result = sender.send(scope.peer_id, request["text"])
                except ChannelError as exc:
                    code = exc.code if exc.code in _REJECTED else "delivery_unknown"
                    _write(sock, {"error": code})
                    if code == "delivery_unknown":
                        return
                else:
                    if (type(result) is not NativeTextReceipt or result.owner_id != scope.owner_id
                            or result.chat_id != scope.peer_id or not _positive(result.native_message_id)):
                        return
                    _write(sock, {"id": result.native_message_id})
    except (ChannelError, OSError, ValueError, TypeError):
        return


class _Sender:
    def __init__(self, sock, scope):
        self._sock, self._scope = sock, scope
        self._lock = threading.Lock()
        self._usable = True

    def send(self, chat_id, text):
        if type(chat_id) is not int or chat_id != self._scope.peer_id:
            raise ChannelError("native_send_forbidden")
        if not _valid_text(text):
            raise ChannelError("invalid_payload")
        with self._lock:
            if not self._usable:
                raise ChannelError("native_send_preflight_failed")
            try:
                _write(self._sock, {"text": text})
                answer = _read(self._sock)
            except (ChannelError, OSError):
                answer = None
            if set(answer or {}) == {"id"} and _positive(answer["id"]):
                return NativeTextReceipt(self._scope.owner_id, chat_id, answer["id"])
            if (set(answer or {}) == {"error"} and type(answer["error"]) is str
                    and answer["error"] in _REJECTED):
                raise ChannelError(answer["error"])
            self._usable = False
            self._sock.close()
            raise ChannelError("delivery_unknown")


@contextmanager
def start_worker(*, enabled=False, scope=None, library=None, sha256=None, profile=None,
                 application=None, database_key=None):
    if enabled is False:
        yield None
        return
    if (enabled is not True or type(scope) is not StaffScope or not sys.platform.startswith("linux")
            or any(type(x) is not str for x in (library, sha256, profile))
            or type(application) is not tuple or len(application) != 2
            or type(application[0]) is not int or type(application[1]) is not str
            or type(database_key) is not bytes or len(database_key) != 32):
        raise ChannelError("native_worker_config_invalid")
    control, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with control, child:
        control.settimeout(40)
        proc = subprocess.Popen(
            [sys.executable, "-E", "-s", "-m", __name__, str(child.fileno())],
            cwd=Path(__file__).resolve().parent.parent, pass_fds=(child.fileno(),),
            env={"PATH": "/usr/bin:/bin", "LC_ALL": "C.UTF-8"}, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        child.close()
        try:
            try:
                _write(control, {"scope": vars(scope), "library": library, "sha256": sha256,
                                 "profile": profile, "application": application, "key": database_key.hex()})
                ready = _read(control)
            except (OSError, ChannelError):
                ready = None
            if ready != {"ready": scope.fingerprint()}:
                raise ChannelError("native_worker_not_ready")
            control.settimeout(25)
            yield _Sender(control, scope)
        finally:
            control.close()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1].isdigit() and int(sys.argv[1]) >= 3:
        with socket.socket(fileno=int(sys.argv[1])) as endpoint:
            if endpoint.family == socket.AF_UNIX and endpoint.type == socket.SOCK_SEQPACKET:
                # After setup an idle bridge may go hours between messages.
                _serve(endpoint)
