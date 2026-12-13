"""Stage an empty Linux directory for a separately authorized test account.

This entry point cannot import or reopen a profile, read credentials, start
TDLib, or request authorization. Existing paths are never adopted or cleaned.
"""

import argparse
import json
import os
import re
import stat


class ProfileError(Exception):
    """Expected error safe to show without path or account details."""


_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


def _checked_parent(path):
    if (type(path) is not str or not path.startswith("/")
            or any(part in {"", ".", ".."} for part in path[1:].split("/"))):
        raise ProfileError("invalid_parent")
    uid = os.geteuid()
    fd = os.open("/", _FLAGS)
    try:
        for part in path[1:].split("/"):
            new_fd = os.open(part, _FLAGS, dir_fd=fd)
            os.close(fd)
            fd = new_fd
            details = os.fstat(fd)
            shared_sticky = details.st_uid == 0 and details.st_mode & stat.S_ISVTX
            if details.st_uid not in (0, uid) or (
                details.st_mode & 0o022 and not shared_sticky
            ):
                raise ProfileError("unsafe_parent")
        details = os.fstat(fd)
        if details.st_uid != uid or stat.S_IMODE(details.st_mode) != 0o700:
            raise ProfileError("unsafe_parent")
        out_fd, fd = fd, None
        return out_fd
    finally:
        if fd is not None:
            os.close(fd)


def prepare_test_profile(parent, label, *, confirmed=False):
    if confirmed is not True:
        raise ProfileError("confirmation_required")
    if type(label) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9-]{7,47}", label):
        raise ProfileError("invalid_test_label")
    name = "telegram-native-test-" + label
    try:
        parent_fd = _checked_parent(parent)
        try:
            # Atomic no-adoption boundary: even an existing empty directory,
            # a file, or a dangling link is an error, not a profile to read.
            os.mkdir(name, 0o700, dir_fd=parent_fd)
            new_fd = os.open(name, _FLAGS, dir_fd=parent_fd)
            try:
                details = os.fstat(new_fd)
                if (details.st_uid != os.geteuid()
                        or stat.S_IMODE(details.st_mode) != 0o700
                        or os.listdir(new_fd)):
                    raise ProfileError("new_profile_unverified")
            finally:
                os.close(new_fd)
            return {"state": "empty_profile_prepared", "profile": name,
                    "authorization_started": False}
        finally:
            os.close(parent_fd)
    except FileExistsError:
        raise ProfileError("profile_already_exists") from None
    except OSError:
        raise ProfileError("profile_preparation_failed") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent", required=True, help="Existing operator-only mode 0700 directory")
    parser.add_argument("--test-label", required=True, help="New non-sensitive label")
    parser.add_argument("--confirm-empty-test-profile", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = prepare_test_profile(args.parent, args.test_label,
                                      confirmed=args.confirm_empty_test_profile)
    except ProfileError as exc:
        print(json.dumps({"state": "not_prepared", "reason": str(exc),
                          "authorization_started": False}))
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
