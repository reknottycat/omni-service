"""Explicit operator entry for Telegram QR on a fresh isolated test profile."""
import argparse
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

from .models import ChannelError
from .telegram_native_preflight import StaffScope, _unique, readiness
from .telegram_native_profile import ProfileError, _checked_parent
from .telegram_native_qr_transport import authorize_with_tdlib
from .telegram_native_qr_tty import local_qr_display
from .telegram_tdlib import application_credentials, private_input

_SCOPE = {"owner_id", "peer_id", "app_id", "room_id", "staff_id"}
_CONFIRM = "AUTHORIZE TEST ACCOUNT ONLY"


def _scope_file(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or not 0 < info.st_size <= 4096):
            raise ValueError
        data = stream.read(4097)
    if len(data) > 4096:
        raise ValueError
    doc = json.loads(data, object_pairs_hook=_unique)
    if type(doc) is not dict or set(doc) != _SCOPE | {"expires_at", "purpose"}:
        raise ValueError
    if doc.pop("purpose") != "isolated-telegram-qr-test":
        raise ValueError
    expires = doc.pop("expires_at")
    if type(expires) is not int or not time.time() < expires <= time.time() + 1800:
        raise ValueError
    return StaffScope(**doc), expires


def _terminal_ready():
    try:
        return (sys.platform.startswith("linux") and os.isatty(0) and os.isatty(2)
                and os.path.sameopenfile("/proc/self/fd/0", "/proc/self/fd/2")
                and os.tcgetpgrp(0) == os.getpgrp()
                and os.fstat(0).st_uid == os.geteuid()
                and os.environ.get("TERM", "") not in ("", "dumb"))
    except OSError:
        return False


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--scope-file", required=True, help="Short-lived 0600 local scope manifest")
    p.add_argument("--profile", required=True, help="Prepared empty test profile")
    p.add_argument("--library", required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--application-file", help="Existing private Telegram developer app file")
    p.add_argument("--enable-isolated-test-qr", action="store_true")
    args = p.parse_args(argv)
    if not args.enable_isolated_test_qr:
        print("disabled")
        return 2
    try:
        if not _terminal_ready() or not args.application_file:
            raise ValueError
        profile_label = Path(args.profile).name
        if not re.fullmatch(r"telegram-native-test-[a-z0-9][a-z0-9-]{7,47}", profile_label):
            raise ValueError
        scope, expires = _scope_file(args.scope_file)
        fd = _checked_parent(args.profile)
        try:
            if os.listdir(fd):
                raise ValueError
        finally:
            os.close(fd)
        if readiness(enabled=True, scope=scope, library=args.library,
                     sha256=args.sha256) != "authorization_required":
            raise ValueError
        # Fail before requesting a live link if the optional local renderer
        # isn't installed in this operator environment.
        from qrcode import QRCode
        if not callable(QRCode):
            raise ValueError
        print("Confirm this is a dedicated test account; no message will be sent.", file=sys.stderr)
        print(f"Test account ID: {scope.owner_id}; test peer ID: {scope.peer_id}", file=sys.stderr)
        print(f"Test Feishu app/room/operator: {scope.app_id} / {scope.room_id} / {scope.staff_id}", file=sys.stderr)
        print(f"Test profile: {args.profile!r}", file=sys.stderr)
        if private_input(f"Type {_CONFIRM}: ") != _CONFIRM:
            raise ValueError
        application = application_credentials(args.application_file)
        key = private_input("Enter the dedicated 64-hex profile key (hidden): ")
        if not re.fullmatch(r"[a-fA-F0-9]{64}", key) or time.time() >= expires:
            raise ValueError
        result = authorize_with_tdlib(enabled=True, confirmed=True, scope=scope,
                                      profile=args.profile, library=args.library,
                                      sha256=args.sha256, application=application,
                                      database_key=bytes.fromhex(key),
                                      display=local_qr_display, not_after=expires)
        if result != "native_owner_verified" or time.time() >= expires:
            raise ValueError
    except (OSError, ValueError, TypeError, RecursionError, ChannelError,
            ImportError, ProfileError, KeyboardInterrupt):
        print("test_qr_not_confirmed", file=sys.stderr)
        return 2
    print("native_owner_verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
