"""Sign exact release assets. Run with python3 -I from the repository root."""
import base64
import hashlib
import os
from pathlib import Path
import re
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


def main():
    version = Path("VERSION").read_text().strip()
    if not re.fullmatch(r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}", version):
        raise SystemExit("Invalid VERSION")
    public = re.search(r'fromhex\("([a-f0-9]{64})"\)', Path("release_key.py").read_text())
    verifier = Ed25519PublicKey.from_public_bytes(bytes.fromhex(public[1]))
    secret = os.environ.pop("HARBOR_SIGNING_KEY", "").strip()
    if not secret:
        raise SystemExit("Missing HARBOR_SIGNING_KEY. Refusing unsigned publication.")
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(secret, validate=True))
    dist = Path("dist")
    names = [f"harbor-ssh_{version}_amd64.deb", f"harbor-ssh-{version}-windows-x64.zip",
             "linux.spdx.json", "windows.spdx.json"]
    records = []
    for name in names:
        path = dist / name
        if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 100*1024*1024:
            raise SystemExit("Missing or invalid asset: " + name)
        records.append(f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {name}\n")
    manifest = "".join(records).encode("ascii")
    signature = key.sign(manifest)
    verifier.verify(signature, manifest)
    (dist / "SHA256SUMS").write_bytes(manifest)
    (dist / "SHA256SUMS.sig").write_bytes(signature)


if __name__ == "__main__":
    main()
