"""Read and safely replace small remote text files over SFTP."""
from i18n import tr
from dataclasses import dataclass
import codecs
import posixpath
import stat
import uuid

TEXT_LIMIT = 4 * 1024 * 1024


def read_regular(client, path):
    info = client.lstat(path)
    if not stat.S_ISREG(info.st_mode or 0):
        raise ValueError(tr("일반 파일만 편집할 수 있습니다."))
    if (info.st_size or 0) > TEXT_LIMIT:
        raise ValueError(tr("4 MiB 이하의 텍스트 파일을 열 수 있습니다."))
    with client.open(path, "rb") as stream:
        data = stream.read(TEXT_LIMIT + 1)
    if len(data) > TEXT_LIMIT:
        raise ValueError(tr("4 MiB 이하의 텍스트 파일을 열 수 있습니다."))
    return info, data


@dataclass(frozen=True)
class RemoteText:
    path: str
    info: object
    data: bytes
    text: str
    encoding: str

    @classmethod
    def read(cls, client, path):
        path = client.normalize(path)
        info, data = read_regular(client, path)
        encoding = "utf-8"
        if data.startswith(codecs.BOM_UTF8):
            encoding = "utf-8-sig"
        elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
            encoding = "utf-16-le" if data.startswith(codecs.BOM_UTF16_LE) else "utf-16-be"
        try:
            text = data.decode(encoding)
        except UnicodeError as error:
            raise ValueError(tr("UTF-8 또는 BOM이 있는 UTF-16 텍스트만 열 수 있습니다.")) from error
        if any(ord(char) < 32 and char not in "\t\n\r\f\v" for char in text):
            raise ValueError(tr("바이너리 파일은 다운로드 기능으로 열 수 있습니다."))
        return cls(path, info, data, text, encoding)

    def check_original(self, client):
        info, data = read_regular(client, self.path)
        attributes = ("st_mode", "st_uid", "st_gid", "st_size", "st_mtime")
        if data != self.data or any(getattr(info, a) != getattr(self.info, a) for a in attributes):
            raise ValueError(tr("서버 파일이 변경되었습니다. 편집 내용을 복사한 뒤 파일을 다시 열어 비교하세요."))

    def save(self, client, text):
        data = text.encode(self.encoding)
        if len(data) > TEXT_LIMIT:
            raise ValueError(tr("4 MiB 이하의 텍스트 파일만 저장할 수 있습니다."))
        self.check_original(client)
        # Check write permission on the original without truncating it.
        with client.open(self.path, "r+"):
            pass
        temporary = posixpath.join(posixpath.dirname(self.path), f".harbor-{uuid.uuid4().hex}.tmp")
        created = False
        try:
            with client.open(temporary, "wx") as target:
                created = True
                target.chmod(0o600)
                target.write(data)
                target.flush()
            info = client.lstat(temporary)
            owner = self.info.st_uid, self.info.st_gid
            if (info.st_uid, info.st_gid) != owner:
                client.chown(temporary, *owner)
            client.chmod(temporary, stat.S_IMODE(self.info.st_mode))
            saved_info = client.lstat(temporary)
            self.check_original(client)
            # Requires the OpenSSH atomic-rename extension. Leave the original
            # intact when the operation is unsupported or the parent is read-only.
            client.posix_rename(temporary, self.path)
            created = False
        finally:
            if created:
                try:
                    client.remove(temporary)
                except OSError:
                    pass
        return RemoteText(self.path, saved_info, data, text, self.encoding)
