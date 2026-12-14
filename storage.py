"""Local profiles and optional password-protected vault."""
import base64
import json
import os
import tempfile
from protection import private
from pathlib import Path

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

if os.name == "nt":
    DATA = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData/Local")) / "HarborSSH"
else:
    DATA = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "harbor-ssh"
VAULT = DATA / "vault.json"
KNOWN = DATA / "known_hosts"


def atomic_write(path, content):
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def derive(password, salt, cost=16):
    if cost not in (16, 17):
        raise ValueError("Unsupported scrypt parameters")
    kdf = Scrypt(salt=salt, length=32, n=2**cost, r=8, p=1)
    return Fernet(base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8"))))


class Vault:
    def __init__(self):
        DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
        for path in (DATA, VAULT, KNOWN):
            if path.is_symlink():
                raise PermissionError(str(path))
            if path.exists() and ((os.name == "nt" and path == DATA) or not private(path, directory=path == DATA)):
                if not private(path, repair=True, directory=path == DATA):
                    raise PermissionError(str(path))
        KNOWN.touch(mode=0o600, exist_ok=True)
        self.history = {}
        self.cost = 17
        self.cipher = None
        self.salt = None
        self.data = None

    def read(self, password=None):
        if not VAULT.exists():
            self.data = {"hosts": [], "snippets": []}
            return
        document = json.loads(VAULT.read_bytes())
        if "encrypted" in document:
            if password is None:
                return
            salt = base64.b64decode(document["salt"])
            cost = document.get("scrypt_log_n", 16)
            cipher = derive(password, salt, cost)
            self.data = json.loads(cipher.decrypt(document["encrypted"].encode("ascii")))
            self.cipher, self.salt, self.cost = cipher, salt, cost
            import command_history
            self.history = self.data.pop("command_history", {})
            command_history.prune(self.history)
        else:
            self.data = document["data"]
            self.history = {k:{"days":-1, "rows":[]} for k in document.get("history_disabled", [])}

    def save(self):
        import command_history
        command_history.prune(self.history)
        hosts = {command_history.host_key(h) for h in self.data.get("hosts", [])}
        saved = {k:v for k,v in self.history.items() if k in hosts and v["days"] != 0}
        document = {"data": self.data, "history_disabled": [k for k,v in saved.items() if v["days"] == -1]}
        if self.cipher:
            payload = dict(self.data, command_history=saved)
            document = {
                "scrypt_log_n": self.cost,
                "salt": base64.b64encode(self.salt).decode("ascii"),
                "encrypted": self.cipher.encrypt(json.dumps(payload).encode()).decode("ascii"),
            }
        atomic_write(VAULT, json.dumps(document, ensure_ascii=False).encode())

    def verify(self, password):
        from cryptography.fernet import InvalidToken
        if not self.cipher:
            return False
        try:
            derive(password, self.salt, self.cost).decrypt(self.cipher.encrypt(b"Harbor"))
            return True
        except InvalidToken:
            return False

    def change_password(self, password):
        previous = self.cipher, self.salt, self.cost
        salt = os.urandom(16) if password else None
        self.cipher, self.salt, self.cost = (derive(password, salt, 17) if password else None), salt, 17
        try:
            self.save()
        except OSError:
            self.cipher, self.salt, self.cost = previous
            raise

        if not password:
            self.history = {k:v for k,v in self.history.items() if v["days"] == -1}

    def lock(self):
        self.history.clear()
        self.data = self.cipher = self.salt = None

    def group_names(self):
        names = set(self.data.get("groups", ()))
        names.update(host.get("group", "") for host in self.data["hosts"])
        return sorted(names - {""}, key=lambda name: (name.casefold(), name))

    def change_group(self, original=None, name=None):
        """Update the group list and affected host profiles in one vault write."""
        from i18n import tr
        names = self.group_names()
        if original is not None and original not in names:
            raise ValueError(tr("그룹을 찾을 수 없습니다."))
        if name is not None:
            name = name.strip()
            if not name or any(ord(char) < 32 for char in name):
                raise ValueError(tr("그룹 이름을 입력하세요."))
            if any(existing != original and existing.casefold() == name.casefold() for existing in names):
                raise ValueError(tr("이미 같은 이름의 그룹이 있습니다."))
        if original is None and name is None:
            return
        before = self.data
        groups = [group for group in names if group != original]
        if name is not None:
            groups.append(name)
        hosts = [dict(host, group=name or "") if original is not None and host.get("group") == original else host
                 for host in before["hosts"]]
        self.data = dict(before, groups=groups, hosts=hosts)
        try:
            self.save()
        except OSError:
            self.data = before
            raise
