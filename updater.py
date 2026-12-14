"""Authenticate Linux and Windows packages before handing them to installers."""
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.exceptions import InvalidSignature
from release_key import PUBLIC_KEY
from i18n import tr
import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

REPOSITORY = "https://github.com/mycodehive/harbor"
RELEASES = REPOSITORY + "/releases"
LATEST_API = "https://api.github.com/repos/mycodehive/harbor/releases/latest"
UPDATE_INTERVAL_SECONDS = 4 * 60 * 60
PACKAGE_LIMIT = 100 * 1024 * 1024
RELEASE_METADATA_LIMIT = 1024 * 1024


@dataclass(frozen=True)
class Update:
    version: str
    architecture: str
    filename: str
    url: str
    sha256: str
    size: int
    platform: str = "linux"


def version_number(version):
    match = re.fullmatch(r"v?([0-9]{1,9})\.([0-9]{1,9})\.([0-9]{1,9})", version)
    if not match:
        raise ValueError(tr("지원하지 않는 버전 형식입니다 · {0}", version))
    return tuple(map(int, match.groups()))


def check_origin(response):
    origin = urlsplit(response.geturl())
    if origin.scheme != "https" or not (origin.hostname == "github.com"
                                         or (origin.hostname or "").endswith(".githubusercontent.com")):
        raise ValueError(tr("GitHub에서 제공한 패키지 주소를 확인할 수 없습니다."))


def verify_release(update):
    # Fetch from a fixed origin, never a URL supplied by the manifest.
    base = f"{RELEASES}/download/v{update.version}/"
    def read(name, limit):
        with urlopen(Request(base + name, headers={"User-Agent": "Harbor-SSH"}), timeout=15) as response:
            check_origin(response)
            data = response.read(limit+1)
            if len(data) > limit:
                raise ValueError
            return data
    try:
        version_number(update.version)
        payload = read("SHA256SUMS", 4096)
        signature = read("SHA256SUMS.sig", 64)
        Ed25519PublicKey.from_public_bytes(PUBLIC_KEY).verify(signature, payload)
        expected = f"{update.sha256}  {update.filename}".encode("ascii")
        if update.url != base + update.filename or payload.splitlines().count(expected) != 1:
            raise ValueError
    except (OSError, InvalidSignature, ValueError) as exc:
        raise ValueError(tr("업데이트 서명을 확인할 수 없어 설치를 차단했습니다.")) from exc


def latest_update(current, architecture, platform="linux"):
    current_version = version_number(current)
    request = Request(LATEST_API, headers={"Accept": "application/vnd.github+json", "User-Agent": "Harbor-SSH"})
    try:
        with urlopen(request, timeout=12) as response:
            metadata = response.read(RELEASE_METADATA_LIMIT + 1)
    except HTTPError as error:
        if error.code == 404:
            return None
        raise
    if len(metadata) > RELEASE_METADATA_LIMIT:
        raise ValueError(tr("릴리스 정보가 너무 큽니다."))
    release = json.loads(metadata)
    if release.get("draft") or release.get("prerelease"):
        return None
    tag = release["tag_name"]
    if version_number(tag) <= current_version:
        return None
    version = tag.removeprefix("v")
    if platform == "linux":
        filename = f"harbor-ssh_{version}_{architecture}.deb"
    elif platform == "windows":
        filename = f"harbor-ssh-{version}-windows-{architecture}.zip"
    else:
        raise ValueError(tr("지원하지 않는 업데이트 플랫폼입니다."))
    expected_url = f"{RELEASES}/download/{tag}/{filename}"
    for asset in release.get("assets", ()):
        if asset.get("name") != filename or asset.get("state") != "uploaded":
            continue
        digest = asset.get("digest") or ""
        size = asset.get("size")
        if (asset.get("browser_download_url") != expected_url
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
                or type(size) is not int or not 0 < size <= PACKAGE_LIMIT):
            raise ValueError(tr("GitHub 패키지의 다운로드 정보 또는 체크섬이 올바르지 않습니다."))
        update = Update(version, architecture, filename, expected_url, digest.removeprefix("sha256:"), size, platform)
        verify_release(update)
        return update
    return None


def architecture():
    return subprocess.check_output(["/usr/bin/dpkg", "--print-architecture"], text=True, timeout=5).strip()


def fetch_package(update, destination):
    verify_release(update)
    digest = hashlib.sha256()
    count = 0
    request = Request(update.url, headers={"User-Agent": "Harbor-SSH"})
    with urlopen(request, timeout=20) as response, destination.open("wb") as output:
        check_origin(response)
        while chunk := response.read(128 * 1024):
            count += len(chunk)
            if count > update.size:
                raise ValueError(tr("다운로드한 패키지 크기가 릴리스 정보와 다릅니다."))
            digest.update(chunk)
            output.write(chunk)
    if count != update.size or digest.hexdigest() != update.sha256:
        raise ValueError(tr("다운로드한 패키지의 SHA-256 검증에 실패했습니다."))


def download(update):
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "harbor-ssh" / "updates"
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    destination = cache / update.filename
    fd, name = tempfile.mkstemp(prefix=".harbor-", suffix=".deb", dir=cache)
    os.close(fd)
    scratch = Path(name)
    try:
        fetch_package(update, scratch)
        for field, expected in (("Package", "harbor-ssh"), ("Version", update.version),
                                ("Architecture", update.architecture)):
            actual = subprocess.check_output(["/usr/bin/dpkg-deb", "-f", scratch, field],
                                             text=True, timeout=8).strip()
            if actual != expected:
                raise ValueError(tr("다운로드한 패키지의 {0} 값이 올바르지 않습니다.", field))
        os.replace(scratch, destination)
        return destination
    finally:
        scratch.unlink(missing_ok=True)
