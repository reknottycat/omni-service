"""Transient, local-only QR display for the isolated TDLib operator test."""
from contextlib import contextmanager
import os

from .models import ChannelError
from .telegram_tdlib import _QR_LINK

_ENTER = b"\x1b[?1049h\x1b[2J\x1b[H"
_LEAVE = b"\x1b[0m\x1b[2J\x1b[H\x1b[?1049l"


def _encode(link):
    # Optional operator dependency; never needed by the service.
    import qrcode
    qr = qrcode.QRCode(border=4)
    qr.add_data(link)
    return qr.get_matrix()


def _paint(matrix):
    dark, light = b"\x1b[40m  ", b"\x1b[47m  "
    return b"\r\n".join(
        b"".join(dark if bit else light for bit in row) + b"\x1b[0m"
        for row in matrix)


def _write_all(fd, data):
    while data:
        written = os.write(fd, data)
        if written < 1:
            raise OSError("terminal write made no progress")
        data = data[written:]


@contextmanager
def local_qr_display(link):
    """Render a code only on an owned foreground TTY, not stdout or a file.

    Use only an approved, private, non-recorded terminal. Alternate-screen
    cleanup cannot erase a screen capture, terminal recording or a SIGKILL.
    No plaintext link is written, and there is no non-interactive fallback.
    """
    fd = None
    drawing = False
    try:
        try:
            if (type(link) is not str or len(link) > 1024
                    or not _QR_LINK.fullmatch(link) or
                    os.environ.get("TERM", "") in ("", "dumb")):
                raise ValueError
            input_tty = os.fstat(0)
            if (not os.isatty(0) or input_tty.st_uid != os.geteuid()
                    or os.tcgetpgrp(0) != os.getpgrp()):
                raise ValueError
            # Reopen the actual terminal device, not /dev/tty (whose inode
            # belongs to root on Linux) or a possibly redirected stdout.
            fd = os.open(os.ttyname(0), os.O_WRONLY | os.O_CLOEXEC |
                         os.O_NOCTTY | os.O_NOFOLLOW)
            opened = os.fstat(fd)
            if (not os.isatty(fd) or (opened.st_dev, opened.st_ino, opened.st_rdev)
                    != (input_tty.st_dev, input_tty.st_ino, input_tty.st_rdev)
                    or os.tcgetpgrp(fd) != os.getpgrp()):
                raise ValueError
            matrix = _encode(link)
            cols, rows = os.get_terminal_size(fd)
            if not matrix or 2 * len(matrix) >= cols or len(matrix) >= rows:
                raise ValueError
            drawing = True
            _write_all(fd, _ENTER + _paint(matrix))
        except Exception:
            raise ChannelError("native_qr_local_display_unavailable") from None
        yield
    finally:
        if fd is not None:
            try:
                if drawing:
                    _write_all(fd, _LEAVE)
            finally:
                os.close(fd)
