"""SFTP item transfers shared by the desktop front ends."""
from i18n import tr
import posixpath
import stat
import uuid


def paste_remote(client, source, directory, move, cancelled):
    folder = client.normalize(directory)
    destination = posixpath.join(folder, posixpath.basename(source))
    if destination == source:
        raise ValueError(tr("다른 대상 폴더를 선택하세요."))
    source_mode = client.lstat(source).st_mode or 0
    if stat.S_ISDIR(source_mode):
        original = client.normalize(source)
        if posixpath.commonpath((original, destination)) == original:
            raise ValueError(tr("폴더 자체 또는 그 하위 폴더에 붙여넣을 수 없습니다."))
    try:
        client.lstat(destination)
    except FileNotFoundError:
        pass
    else:
        raise FileExistsError(tr("대상에 같은 이름이 있습니다 · {0}", destination))
    if move:
        client.rename(source, destination)
    else:
        copy_remote(client, source, destination, cancelled)
    return folder, destination


def copy_remote(client, source, destination, cancelled):
    # Stage the new item on the remote server and use a non-overwriting rename.
    stage = posixpath.join(posixpath.dirname(destination), f".harbor-copy-{uuid.uuid4().hex}")
    client.mkdir(stage, mode=0o700)
    created = [(stage, client.rmdir)]
    staged_item = posixpath.join(stage, "item")

    def copy_entry(original, target):
        if cancelled():
            raise InterruptedError
        mode = client.lstat(original).st_mode or 0
        if stat.S_ISDIR(mode):
            client.mkdir(target, mode=0o700)
            created.append((target, client.rmdir))
            for name in client.listdir(original):
                if name and name not in (".", "..") and "/" not in name:
                    copy_entry(posixpath.join(original, name), posixpath.join(target, name))
        elif stat.S_ISLNK(mode):
            client.symlink(client.readlink(original), target)
            created.append((target, client.remove))
        elif stat.S_ISREG(mode):
            with client.open(original, "rb") as incoming, client.open(target, "wx") as outgoing:
                created.append((target, client.remove))
                outgoing.chmod(0o600)
                while chunk := incoming.read(128 * 1024):
                    if cancelled():
                        raise InterruptedError
                    outgoing.write(chunk)
        else:
            raise ValueError(tr("일반 파일, 폴더 또는 심볼릭 링크만 복사할 수 있습니다 · {0}", original))

    try:
        copy_entry(source, staged_item)
        client.rename(staged_item, destination)
        del created[1:]
    finally:
        for path, remove in reversed(created):
            try:
                remove(path)
            except OSError:
                pass
