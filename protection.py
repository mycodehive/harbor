"""Shared protection policy. Never persist clipboard contents or private keys."""
import base64
import hashlib
import os
from pathlib import Path
import stat
import time


def windows_access(path, repair=False, directory=False):
    import win32security as sec
    import win32api
    import ntsecuritycon as rights
    token = sec.OpenProcessToken(win32api.GetCurrentProcess(), 8)
    user = sec.GetTokenInformation(token, sec.TokenUser)[0]
    flags = sec.DACL_SECURITY_INFORMATION
    desc = sec.GetFileSecurity(str(path), flags | sec.OWNER_SECURITY_INFORMATION)
    # Elevated Windows processes can create files owned by their default
    # Administrators group. Still grant access only to the actual user SID.
    owner = sec.ConvertSidToStringSid(desc.GetSecurityDescriptorOwner())
    user_sid = sec.ConvertSidToStringSid(user)
    if owner != user_sid and not (
        owner == "S-1-5-32-544" and
        owner == sec.ConvertSidToStringSid(sec.GetTokenInformation(token, sec.TokenOwner))
    ):
        raise PermissionError(str(path))
    if repair:
        acl = sec.ACL()
        acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 3 if directory else 0, rights.FILE_ALL_ACCESS, user)
        # pywin32 parses SECURITY_INFORMATION as a signed 32-bit long.
        protected_dacl = -0x80000000
        sec.SetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT, flags | protected_dacl,
                                 None, None, acl, None)
        return windows_access(path)
    acl = desc.GetSecurityDescriptorDacl()
    if acl is None or not acl.GetAceCount():
        return False
    for index in range(acl.GetAceCount()):
        ace = acl.GetAce(index)
        if ace[0][0] != sec.ACCESS_ALLOWED_ACE_TYPE or sec.ConvertSidToStringSid(ace[-1]) != user_sid:
            return False
    return True


def private(path, repair=False, directory=False):
    path = Path(path)
    info = path.lstat()
    if not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
        raise PermissionError(str(path))
    if not directory and info.st_nlink != 1:
        raise PermissionError(str(path))
    if os.name == "nt":
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise PermissionError(str(path))
        try:
            return windows_access(path, repair, directory)
        except Exception as exc:
            raise PermissionError(f"{path} · {exc}") from exc
    if info.st_uid != os.getuid():
        raise PermissionError(str(path))
    if repair:
        path.chmod(0o700 if directory else 0o600)
    return not (path.stat().st_mode & 0o077)


def check_key(host, ask, error):
    from i18n import tr
    if host["auth"] != "key":
        return True
    path = host["key"]
    try:
        if private(path):
            return True
        if ask(tr("개인 키 권한"), tr("현재 사용자만 접근하도록 권한을 변경할까요?\n{0}", path)):
            if private(path, repair=True):
                return True
            raise PermissionError(path)
    except OSError as exc:
        error(tr("개인 키를 열 수 없습니다") + "\n" + str(exc))
    return False


def trusted():
    from storage import KNOWN
    rows = []
    for line in KNOWN.read_bytes().splitlines():
        parts = line.split()
        if len(parts) < 3 or line.lstrip().startswith((b"#", b"@")):
            continue
        try:
            digest = hashlib.sha256(base64.b64decode(parts[2], validate=True)).digest()
            fingerprint = base64.b64encode(digest).decode().rstrip("=")
            rows.append((f"{parts[0].decode()}  {parts[1].decode()}  SHA256:{fingerprint}", line))
        except ValueError:
            continue
    return rows


def forget(line):
    from storage import KNOWN, atomic_write
    from transport import KEY_LOCK
    with KEY_LOCK:
        lines = KNOWN.read_bytes().splitlines(keepends=True)
        atomic_write(KNOWN, b"".join(row for row in lines if row.rstrip(b"\r\n") != line))


class Policy:
    def __init__(self, vault):
        self.vault = vault
        self.touch()
        self.locked = False
        self.expiry = None

    def touch(self, *_):
        self.last = time.monotonic()

    def settings(self):
        data = self.vault.data or {}
        return data.get("idle_minutes", 5), data.get("clipboard_seconds", 30)

    def configure(self, minutes, seconds):
        old = self.vault.data
        self.vault.data = dict(old, idle_minutes=minutes, clipboard_seconds=seconds)
        try:
            self.vault.save()
        except Exception:
            self.vault.data = old
            raise
        self.touch()

    def due(self):
        minutes, _ = self.settings()
        return self.vault.cipher and minutes and not self.locked and time.monotonic() - self.last >= minutes * 60

    def copied(self):
        seconds = self.settings()[1]
        self.expiry = time.monotonic() + seconds if seconds else None

    def expired(self):
        return self.expiry is not None and time.monotonic() >= self.expiry

IDLE = (0, 1, 5, 10, 15, 30, 60)
CLIP = (0, 15, 30, 60, 120, 300)


def instructions():
    from i18n import tr
    return tr("자동 잠금에는 앱 비밀번호가 필요합니다. 0은 사용 안 함입니다.")


def revoke_text(name):
    from i18n import tr
    return tr("신뢰를 해제할까요? 다음 접속 시 별도로 확인한 지문과 비교하세요.\n{0}", name)
