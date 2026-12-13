"""Offline, default-off bring-up check for the dedicated Telegram native worker.

This worker never sets TDLib parameters, opens a profile, or sends a message.
The anonymous Unix socket is inherited by exactly one fresh process. A later,
separately authorized account worker must not add a general TDLib RPC to it.
"""

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys

from .models import ChannelError
from .telegram_tdlib import TDLib

_MAX_FRAME = 256
_PROTOCOL = 1
_TIMEOUT = 12
_HEX = re.compile(r"[a-f0-9]{64}", re.ASCII)
_STATES = ("authorization_required", "probe_failed", "invalid_request")
_MODULE = "omni_service.telegram_native_preflight"


@dataclass(frozen=True)
class StaffScope:
    owner_id: int
    peer_id: int
    app_id: str
    room_id: str
    staff_id: str

    def __post_init__(self):
        if (any(type(x) is not int or not 0 < x < 2**63 for x in (self.owner_id, self.peer_id))
                or self.owner_id == self.peer_id):
            raise ChannelError("native_scope_invalid")
        for value, prefix in ((self.app_id, "cli_"), (self.room_id, "oc_"), (self.staff_id, "ou_")):
            if type(value) is not str or not re.fullmatch(prefix + r"[A-Za-z0-9_-]{1,120}", value):
                raise ChannelError("native_scope_invalid")

    def fingerprint(self):
        # Scope confirmation is not identity or roster verification. No raw
        # identifiers are forwarded to the no-account worker.
        fields = [self.owner_id, self.peer_id, self.app_id, self.room_id, self.staff_id]
        return hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()


def _receive_frame(sock):
    data = bytearray()
    while len(data) <= _MAX_FRAME:
        part = sock.recv(_MAX_FRAME + 1 - len(data))
        if not part:
            if not data or len(data) > _MAX_FRAME or data[-1:] != b"\n" or b"\n" in data[:-1]:
                raise ChannelError("native_invalid_frame")
            try:
                return json.loads(data, object_pairs_hook=_unique)
            except (UnicodeError, ValueError, RecursionError):
                raise ChannelError("native_invalid_frame") from None
        data.extend(part)
    raise ChannelError("native_invalid_frame")


def _unique(pairs):
    out = {}
    for name, value in pairs:
        if name in out:
            raise ValueError("duplicate key")
        out[name] = value
    return out


def _send_frame(sock, request):
    sock.sendall(json.dumps(request, ensure_ascii=True, separators=(",", ":")).encode() + b"\n")
    sock.shutdown(socket.SHUT_WR)


@contextmanager
def _pinned_library(path, expected):
    if (not os.path.isabs(path) or not _HEX.fullmatch(expected)
            or not re.fullmatch(r"libtdjson[.]so(?:[.][0-9]+)*", os.path.basename(path))):
        raise ChannelError("native_library_unverified")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb", buffering=0) as stream:
        details = os.fstat(stream.fileno())
        if (not stat.S_ISREG(details.st_mode) or not 0 < details.st_size <= 512 * 1024**2
                or details.st_mode & (stat.S_IWGRP | stat.S_IWOTH)):
            raise ChannelError("native_library_unverified")
        if stream.read(4) != b"\x7fELF":
            raise ChannelError("native_library_unverified")
        stream.seek(0)
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ChannelError("native_library_unverified")
        # Load the pinned opened inode, not a symlink or a second path lookup.
        yield "/proc/self/fd/" + str(stream.fileno())


def _probe(library, digest):
    with _pinned_library(library, digest) as handle:
        td = TDLib(handle, native_updates=lambda update: None)
        try:
            if td.call("getAuthorizationState", timeout=3).get("@type") != "authorizationStateWaitTdlibParameters":
                raise ChannelError("native_unconfigured_state_required")
        finally:
            td.close()
        if (td.authorization or {}).get("@type") != "authorizationStateClosed":
            raise ChannelError("native_close_unconfirmed")
    return "authorization_required"


def _worker(sock, scope_sha, library, digest):
    if sock.family != socket.AF_UNIX or sock.type != socket.SOCK_STREAM:
        return
    sock.settimeout(_TIMEOUT)
    status = "invalid_request"
    try:
        request = _receive_frame(sock)
        if (type(request) is dict and type(request.get("v")) is int
                and request == {"v": _PROTOCOL, "op":"preflight", "scope":scope_sha}
                and _HEX.fullmatch(scope_sha)):
            try:
                status = _probe(library, digest)
            except (ChannelError, OSError):
                status = "probe_failed"
    except (ChannelError, OSError):
        pass
    _send_frame(sock, {"v": _PROTOCOL, "status": status})


def readiness(*, enabled=False, scope=None, library=None, sha256=None):
    if enabled is False:
        return "disabled"
    if enabled is not True or type(scope) is not StaffScope:
        return "scope_required"
    if not sys.platform.startswith("linux") or type(library) is not str or type(sha256) is not str:
        return "probe_failed"
    scope_sha = scope.fingerprint()
    try:
        client, worker = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        with client, worker:
            client.settimeout(_TIMEOUT)
            args = [sys.executable, "-E", "-s", "-m", _MODULE, "--worker-fd", str(worker.fileno()),
                    "--scope-sha", scope_sha, "--library", library, "--sha256", sha256]
            proc = subprocess.Popen(args, cwd=Path(__file__).resolve().parent.parent,
                                    env={"PATH":"/usr/bin:/bin", "LC_ALL":"C.UTF-8"},
                                    pass_fds=(worker.fileno(),), stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            worker.close()
            try:
                _send_frame(client, {"v": _PROTOCOL, "op":"preflight", "scope":scope_sha})
                answer = _receive_frame(client)
                if (type(answer) is dict and set(answer) == {"v", "status"} and type(answer["v"]) is int
                        and answer["v"] == _PROTOCOL and answer["status"] in _STATES
                        and proc.wait(timeout=2) == 0):
                    return answer["status"]
                return "probe_failed"
            finally:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
    except (OSError, ChannelError, subprocess.TimeoutExpired):
        return "probe_failed"


def main():
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--worker-fd", type=int)
    arg.add_argument("--scope-sha")
    arg.add_argument("--library")
    arg.add_argument("--sha256")
    args = arg.parse_args()
    if args.worker_fd is None:
        print(readiness())
        return
    if (args.worker_fd < 3 or not all((args.scope_sha, args.library, args.sha256))):
        arg.error("invalid inherited worker configuration")
    with socket.socket(fileno=args.worker_fd) as control:
        _worker(control, args.scope_sha, args.library, args.sha256)


if __name__ == "__main__":
    main()
