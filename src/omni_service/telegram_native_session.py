"""Existing, independently authorized TDLib session inside the account worker.

This is a startup primitive, not a worker launcher or a login flow. It never
requests authorization, enumerates accounts, changes bindings, or retries.
"""

import base64
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re

from .models import ChannelError
from .telegram_account_send import NativeTelegramText
from .telegram_native_preflight import StaffScope, _pinned_library
from .telegram_native_profile import ProfileError, _checked_parent
from .telegram_tdlib import TDLib, _validate_application


@contextmanager
def _open_profile(path):
    if not isinstance(path, str) or not re.fullmatch(
            r"telegram-native-test-[a-z0-9][a-z0-9-]{7,47}", Path(path).name):
        raise ChannelError("native_profile_invalid")
    try:
        fd = _checked_parent(path)
    except (OSError, ProfileError):
        raise ChannelError("native_profile_invalid") from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not os.listdir(fd):
                raise ChannelError("native_authorization_required")
        except OSError:
            raise ChannelError("native_profile_unavailable") from None
        yield f"/proc/self/fd/{fd}"
    finally:
        os.close(fd)


def _discard_update(_update):
    # A send-only worker does not retain unrelated account updates.
    pass


@contextmanager
def open_authorized_session(*, enabled=False, scope=None, library=None,
                            sha256=None, profile=None, application=None, database_key=None):
    """Yield the scoped sender only after verifying the existing native session."""
    if enabled is False:
        yield None
        return
    if enabled is not True or type(scope) is not StaffScope:
        raise ChannelError("native_scope_invalid")
    if type(application) is not tuple or len(application) != 2:
        raise ChannelError("invalid_telegram_api_credentials")
    api_id, api_hash = _validate_application(*application)
    if type(database_key) is not bytes or len(database_key) != 32:
        raise ChannelError("native_database_key_invalid")
    if type(library) is not str or type(sha256) is not str:
        raise ChannelError("native_library_unverified")

    with _open_profile(profile) as directory, _pinned_library(library, sha256) as handle:
        td = TDLib(handle, native_updates=_discard_update)
        try:
            initial = td.call("getAuthorizationState", timeout=5)
            if initial.get("@type") != "authorizationStateWaitTdlibParameters":
                raise ChannelError("native_unexpected_session_state")
            td.call("setTdlibParameters", timeout=8, database_directory=directory,
                    files_directory=directory,
                    database_encryption_key=base64.b64encode(database_key).decode("ascii"),
                    use_file_database=True, use_chat_info_database=True, use_message_database=False,
                    api_id=api_id, api_hash=api_hash, system_language_code="zh",
                    device_model="OmniService operator test", application_version="1.0")
            if td.next_state(initial, timeout=8).get("@type") != "authorizationStateReady":
                raise ChannelError("native_authorization_required")
            owner = td.call("getMe", timeout=5)
            if (owner.get("@type") != "user" or type(owner.get("id")) is not int
                    or owner["id"] != scope.owner_id
                    or (owner.get("type") or {}).get("@type") != "userTypeRegular"):
                raise ChannelError("native_owner_mismatch")
            chat = td.call("getChat", chat_id=scope.peer_id, timeout=5)
            kind = chat.get("type") or {}
            if (chat.get("@type") != "chat" or type(chat.get("id")) is not int
                    or chat["id"] != scope.peer_id or kind.get("@type") != "chatTypePrivate"
                    or type(kind.get("user_id")) is not int or kind["user_id"] != scope.peer_id):
                raise ChannelError("native_peer_mismatch")
            yield NativeTelegramText(td, owner_id=scope.owner_id, peer_ids=(scope.peer_id,))
        finally:
            td.close()
