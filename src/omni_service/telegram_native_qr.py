"""QR-only native test handoff contract. No production transport or CLI is wired."""

import fcntl
import os
from pathlib import Path
import re
import time

from .models import ChannelError
from .telegram_native_preflight import StaffScope
from .telegram_native_profile import _checked_parent
from .telegram_tdlib import _QR_LINK


def _kind(value):
    return value.get("@type") if isinstance(value, dict) else None


def authorize_test_profile(*, enabled=False, confirmed=False, scope=None,
                           profile=None, open_transport=None, display=None, not_after=None):
    """Run on a prepared empty test profile with an injected, scoped transport.

    The transport context must initialize and close one client, pin its native
    library, set parameters on the supplied pinned directory, and never log out
    automatically. The local display context must clear the QR on exit. Neither
    is implemented or wired here; both are tested with substitutes.
    """
    if enabled is False:
        return "disabled"
    if (enabled is not True or confirmed is not True or type(scope) is not StaffScope
            or not callable(open_transport) or not callable(display)):
        raise ChannelError("native_qr_scope_invalid")
    if type(profile) is not str or not re.fullmatch(
            r"telegram-native-test-[a-z0-9][a-z0-9-]{7,47}", Path(profile).name):
        raise ChannelError("native_profile_invalid")

    if not_after is not None and (type(not_after) is not int or not_after <= time.time()):
        raise ChannelError("native_qr_scope_expired")

    fd = None
    try:
        try:
            fd = _checked_parent(profile)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if os.listdir(fd):
                raise ValueError
        except Exception:
            raise ChannelError("native_qr_fresh_profile_required") from None
        verified = False
        try:
            with open_transport(f"/proc/self/fd/{fd}") as td:
                _exchange(td, scope.owner_id, display, not_after)
                verified = True
            if not verified or (not_after is not None and time.time() >= not_after):
                raise ValueError
        except Exception:
            # Even renderer/transport exceptions may contain a link. Expose
            # only this fixed failure reason outside the isolated handoff.
            raise ChannelError("native_qr_not_confirmed") from None
        return "native_owner_verified"
    finally:
        if fd is not None:
            os.close(fd)


def _exchange(td, owner_id, display, not_after):
    deadline = time.monotonic() + 180
    if not_after is not None:
        deadline = min(deadline, time.monotonic() + not_after - time.time())

    def remaining(limit):
        seconds = deadline - time.monotonic()
        if seconds <= 0 or (not_after is not None and time.time() >= not_after):
            raise ValueError
        return min(limit, seconds)

    initial = td.call("getAuthorizationState", timeout=remaining(5))
    if _kind(initial) != "authorizationStateWaitPhoneNumber":
        raise ValueError
    if _kind(td.call("requestQrCodeAuthentication", other_user_ids=[], timeout=remaining(8))) != "ok":
        raise ValueError
    state = td.next_state(initial, timeout=remaining(8))
    shown = False
    while _kind(state) == "authorizationStateWaitOtherDeviceConfirmation":
        link = state.get("link")
        if (type(link) is not str or len(link) > 1024 or not _QR_LINK.fullmatch(link)):
            raise ValueError
        remaining(180)
        with display(link):
            shown = True
            state = td.next_state(state, timeout=remaining(180))
    if not shown or _kind(state) != "authorizationStateReady":
        raise ValueError
    owner = td.call("getMe", timeout=remaining(5))
    remaining(5)
    if (_kind(owner) != "user" or type(owner.get("id")) is not int
            or owner["id"] != owner_id or _kind(owner.get("type")) != "userTypeRegular"):
        raise ValueError
