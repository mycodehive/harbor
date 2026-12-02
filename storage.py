"""Local profiles and optional password-protected vault."""
import base64
import json
import os
import tempfile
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


def derive(password, salt):
    kdf = Scrypt(salt=salt, length=32, n=2**16, r=8, p=1)
    return Fernet(base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8"))))


class Vault:
    def __init__(self):
        DATA.mkdir(mode=0o700, parents=True, exist_ok=True)
        DATA.chmod(0o700)
        KNOWN.touch(mode=0o600, exist_ok=True)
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
            cipher = derive(password, salt)
            self.data = json.loads(cipher.decrypt(document["encrypted"].encode("ascii")))
            self.cipher, self.salt = cipher, salt
        else:
            self.data = document["data"]

    def save(self):
        document = {"data": self.data}
        if self.cipher:
            document = {
                "salt": base64.b64encode(self.salt).decode("ascii"),
                "encrypted": self.cipher.encrypt(json.dumps(self.data).encode()).decode("ascii"),
            }
        atomic_write(VAULT, json.dumps(document, ensure_ascii=False).encode())

    def change_password(self, password):
        previous = self.cipher, self.salt
        salt = os.urandom(16) if password else None
        self.cipher, self.salt = (derive(password, salt) if password else None), salt
        try:
            self.save()
        except OSError:
            self.cipher, self.salt = previous
            raise

    def lock(self):
        self.data = self.cipher = self.salt = None
