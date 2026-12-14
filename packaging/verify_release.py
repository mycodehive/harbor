"""Verify a downloaded Harbor package with a trusted checkout of this tool."""
import hashlib
from pathlib import Path
import sys
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release_key import PUBLIC_KEY


def verify(path):
    manifest = (path.parent / "SHA256SUMS").read_bytes()
    signature = (path.parent / "SHA256SUMS.sig").read_bytes()
    Ed25519PublicKey.from_public_bytes(PUBLIC_KEY).verify(signature, manifest)
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(131072):
            digest.update(block)
    record = f"{digest.hexdigest()}  {path.name}".encode("ascii")
    if manifest.splitlines().count(record) != 1:
        raise InvalidSignature


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 -I packaging/verify_release.py PACKAGE")
    try:
        verify(Path(sys.argv[1]))
    except (OSError, ValueError, InvalidSignature) as exc:
        raise SystemExit("Verification failed. Do not install.") from exc
    print("Verified Harbor release signature, package name and SHA-256.")
