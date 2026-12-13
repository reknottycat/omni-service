"""Dedicated test-profile QR transport. Not exposed by the service or a CLI."""

import base64
from contextlib import contextmanager

from .models import ChannelError
from .telegram_native_preflight import _pinned_library
from .telegram_native_qr import authorize_test_profile
from .telegram_tdlib import TDLib, _validate_application


def _discard_update(_update):
    pass


def authorize_with_tdlib(*, enabled=False, confirmed=False, scope=None,
                         profile=None, library=None, sha256=None, application=None,
                         database_key=None, display=None, not_after=None):
    """Use one pinned TDLib receiver, without login fallback or automatic logout.

    The caller must supply a local transient QR display and arrange the test
    account approval. There's no command, webhook or production startup path.
    """
    if enabled is False:
        return "disabled"
    if enabled is not True or confirmed is not True:
        raise ChannelError("native_qr_scope_invalid")
    if type(application) is not tuple or len(application) != 2:
        raise ChannelError("invalid_telegram_api_credentials")
    api_id, api_hash = _validate_application(*application)
    if type(database_key) is not bytes or len(database_key) != 32:
        raise ChannelError("native_database_key_invalid")
    if type(library) is not str or type(sha256) is not str:
        raise ChannelError("native_library_unverified")

    @contextmanager
    def open_transport(directory):
        with _pinned_library(library, sha256) as handle:
            td = TDLib(handle, native_updates=_discard_update)
            try:
                initial = td.call("getAuthorizationState", timeout=5)
                if (not isinstance(initial, dict) or
                        initial.get("@type") != "authorizationStateWaitTdlibParameters"):
                    raise ChannelError("native_unexpected_session_state")
                result = td.call(
                    "setTdlibParameters", timeout=8, database_directory=directory,
                    files_directory=directory,
                    database_encryption_key=base64.b64encode(database_key).decode("ascii"),
                    use_file_database=True, use_chat_info_database=True,
                    use_message_database=False, api_id=api_id, api_hash=api_hash,
                    system_language_code="zh", device_model="OmniService operator test",
                    application_version="1.0")
                if not isinstance(result, dict) or result.get("@type") != "ok":
                    raise ChannelError("native_unexpected_session_state")
                td.next_state(initial, timeout=8)
                yield td
            finally:
                td.close()

    return authorize_test_profile(
        enabled=enabled, confirmed=confirmed, scope=scope, profile=profile,
        open_transport=open_transport, display=display, not_after=not_after)
