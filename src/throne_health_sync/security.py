"""Credential and private filesystem handling; never normalize token input."""
import os
import re
import stat
import tempfile
from pathlib import Path

from .errors import SafeError

DEFAULT_TOKEN_FILE = Path.home() / ".config/throne-health-sync/token"
TOKEN_RE = re.compile(r"thr_pat_live_[A-Za-z0-9._~+/\-]+=*", re.ASCII)


def validate_token(value):
    if not isinstance(value, str) or len(value) > 4096 or not TOKEN_RE.fullmatch(value):
        raise SafeError("invalid_token", "Token must be an exact thr_pat_live_ bearer token without whitespace.")
    return value


def reject_symlink_components(path):
    path = Path(path).absolute()
    for part in (path, *path.parents):
        if part.is_symlink():
            raise SafeError("unsafe_path", "Symlink paths are not allowed for private storage.")


def private_dir(path, *, create=True):
    path = Path(path).expanduser().absolute()
    reject_symlink_components(path)
    if not path.exists():
        if not create:
            return path
        # Create missing ancestors privately, without altering existing parents.
        missing = []
        current = path
        while not current.exists():
            missing.append(current)
            current = current.parent
        for current in reversed(missing):
            try:
                current.mkdir(mode=0o700)
            except FileExistsError:
                pass
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or (os.name == "posix" and
            (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700)):
        raise SafeError("unsafe_permissions", "Private directory must be owned by you with mode 0700.")
    return path


def check_private_file(path):
    reject_symlink_components(path)
    info = Path(path).lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (os.name == "posix" and
            (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600)):
        raise SafeError("unsafe_permissions", "Private file must be a regular owned file with mode 0600 and one link.")
    return info


def token_path(path=None):
    return Path(path if path is not None else os.environ.get("THRONE_TOKEN_FILE", DEFAULT_TOKEN_FILE)).expanduser()


def load_token(path=None):
    if "THRONE_TOKEN" in os.environ:
        return validate_token(os.environ["THRONE_TOKEN"])
    path = token_path(path)
    try:
        check_private_file(path)
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or (os.name == "posix" and
                    (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600)):
                raise SafeError("unsafe_permissions", "Unsafe token file permissions.")
            raw = stream.read(4097)
        try:
            return validate_token(raw.decode("ascii"))
        except UnicodeError:
            raise SafeError("invalid_token", "Token must contain only ASCII bearer characters.") from None
    except FileNotFoundError:
        raise SafeError("unconfigured", "No token configured. Run throne-sync auth set in an interactive terminal.") from None


def store_token(value, path=None, *, replace=False):
    validate_token(value)
    path = token_path(path).absolute()
    private_dir(path.parent)
    reject_symlink_components(path)
    if path.exists():
        check_private_file(path)
        if not replace:
            raise SafeError("token_exists", "Token file exists; use auth set --replace to replace it explicitly.")
    fd, temporary = tempfile.mkstemp(prefix=".credential-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(value.encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            reject_symlink_components(path)
            if path.exists():
                check_private_file(path)
            os.replace(temporary, path)
        else:
            # Atomic no-clobber publication, even if another writer races us.
            try:
                os.link(temporary, path)
            except FileExistsError:
                raise SafeError("token_exists", "Token file exists; replacement was not authorized.") from None
            os.unlink(temporary)
        if os.name == "posix":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def token_status(path=None):
    # Metadata only: status never reads the credential or performs a request.
    if "THRONE_TOKEN" in os.environ:
        return {"configured": True, "source": "environment", "validated": False}
    path = token_path(path)
    try:
        info = check_private_file(path)
    except FileNotFoundError:
        return {"configured": False, "source": None, "validated": False}
    except SafeError:
        return {"configured": False, "source": "file", "safe_permissions": False, "validated": False}
    return {"configured": True, "source": "file", "safe_permissions": True,
            "mode": oct(stat.S_IMODE(info.st_mode)), "validated": False}
