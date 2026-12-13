"""Portable, password-encrypted connection profiles shared by both clients."""
from i18n import tr
import base64
import json
import os
import re
from pathlib import Path
from uuid import uuid4

from cryptography.fernet import InvalidToken

from storage import atomic_write, derive
from transport import validate_host

MAGIC = b"HarborSSH\x00\x01"
LIMIT = 16 * 1024 * 1024


def export_text():
    return tr("접속 정보 내보내기")


def import_text():
    return tr("접속 정보 가져오기")


def help_text():
    return tr("호스트와 그룹을 암호화합니다. 개인 키 파일은 포함되지 않습니다.\n내보내기 암호를 잊으면 복구할 수 없습니다.")


def include_text():
    return tr("저장된 서버 비밀번호도 포함")


def bad_file_text():
    return tr("암호가 맞지 않거나 올바른 Harbor 백업 파일이 아닙니다.")


def validate_password(password, repeat):
    if len(password.strip()) < 8 or password != repeat:
        raise ValueError(tr("암호를 8자 이상 입력하고 확인란에 같은 암호를 입력하세요."))


def valid_forward(value):
    for line in value.splitlines():
        if not re.fullmatch(r"(?:127\.0\.0\.1:)?[0-9]{1,5}:(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9_.-]+):[0-9]{1,5}", line):
            return False
        if not all(1 <= int(p) <= 65535 for p in (line.removeprefix("127.0.0.1:").split(":")[0], line.rsplit(":", 1)[1])):
            return False
    return True


def export_file(vault, filename, password, repeat, lookup=None):
    validate_password(password, repeat)
    path = Path(filename)
    if path.suffix.lower() != ".harbor":
        raise ValueError(tr("파일 이름 끝에 .harbor를 붙여 주세요."))
    hosts = []
    for host in vault.data["hosts"]:
        item = {key: host[key] for key in ("address", "user", "port", "auth", "name", "group",
                                           "favorite", "forward", "last_remote_folder") if key in host}
        if lookup and host["auth"] == "password" and host.get("credential_id"):
            secret = lookup(host["credential_id"])
            if not secret:
                raise ValueError(tr("저장된 비밀번호를 읽을 수 없습니다. 비밀번호 포함을 해제하거나 저장소를 확인하세요."))
            item["password"] = secret
        hosts.append(item)
    if not hosts:
        raise ValueError(tr("내보낼 호스트가 없습니다."))
    payload = json.dumps({"hosts": hosts, "groups": vault.group_names()}, ensure_ascii=False).encode()
    salt = os.urandom(16)
    blob = MAGIC + salt + derive(password, salt).encrypt(payload)
    if len(blob) > LIMIT:
        raise ValueError(tr("백업 파일이 16 MiB를 초과합니다."))
    atomic_write(path, blob)
    return len(hosts)


def _text(value):
    if not isinstance(value, str) or re.search(r"[\x00-\x1f\x7f]", value):
        raise ValueError(bad_file_text())
    value.encode("utf-8")
    return value


def _profile(item):
    if not isinstance(item, dict):
        raise ValueError(bad_file_text())
    host = {key: _text(item[key]) for key in ("address", "name", "user", "auth")}
    port = item["port"]
    favorite = item.get("favorite", False)
    forward = item.get("forward", "")
    if (not host["name"] or not validate_host(host["address"]) or not re.fullmatch(r"\S+", host["user"])
            or host["auth"] not in ("password", "key") or type(port) is not int or not 1 <= port <= 65535
            or type(favorite) is not bool or not isinstance(forward, str) or not valid_forward(forward)):
        raise ValueError(bad_file_text())
    # Never trust a backup to select a private key on the destination computer.
    host.update(id=uuid4().hex, port=port, favorite=favorite, key="", forward=forward,
                group=_text(item.get("group", "")))
    if "last_remote_folder" in item:
        host["last_remote_folder"] = _text(item["last_remote_folder"])
    secret = _text(item.get("password", "")) if host["auth"] == "password" else ""
    return host, secret


def read_file(filename, password):
    with open(filename, "rb") as stream:
        blob = stream.read(LIMIT + 1)
    if not password or not blob.startswith(MAGIC) or not len(MAGIC) + 16 < len(blob) <= LIMIT:
        raise ValueError(bad_file_text())
    offset = len(MAGIC) + 16
    try:
        token = blob[offset:]
        if base64.urlsafe_b64encode(base64.urlsafe_b64decode(token)) != token:
            raise ValueError(bad_file_text())
        cipher = derive(password, blob[len(MAGIC):offset])
        document = json.loads(cipher.decrypt(token))
        groups, hosts = document["groups"], document["hosts"]
        if not isinstance(groups, list) or not isinstance(hosts, list) or not hosts:
            raise ValueError(bad_file_text())
        return [_text(group) for group in groups], [_profile(host) for host in hosts]
    except (InvalidToken, KeyError, ValueError, TypeError, RecursionError) as error:
        raise ValueError(bad_file_text()) from error


def import_plan(vault, document):
    groups, incoming = document

    def identity(host):
        return tuple(host.get(key, "") for key in ("group", "name", "address", "port", "user", "auth"))

    seen = {identity(host) for host in vault.data["hosts"]}
    additions = []
    names = {group.casefold(): group for group in vault.group_names()}
    for group in groups:
        if group:
            names.setdefault(group.casefold(), group)
    for host, password in incoming:
        if host["group"]:
            host["group"] = names.setdefault(host["group"].casefold(), host["group"])
        key = identity(host)
        if key not in seen:
            additions.append((host, password))
            seen.add(key)
    prompt = tr("호스트 {0}개를 추가합니다. 중복 {1}개는 건너뜁니다.", len(additions), len(incoming) - len(additions))
    if any(secret for _, secret in additions):
        prompt += tr("\n포함된 서버 비밀번호는 시스템 자격 증명 저장소에 저장됩니다.")
    if any(host["auth"] == "key" for host, _ in additions):
        prompt += tr("\n키 인증 호스트는 편집에서 개인 키를 다시 선택하세요.")
    if any(host["forward"] for host, _ in additions):
        prompt += tr("\n포트 포워딩 설정이 포함되어 있습니다. 연결 전에 설정을 확인하세요.")
    return list(names.values()), additions, prompt


def merge(vault, groups, additions, store, clear):
    previous = vault.data
    hosts = previous["hosts"].copy()
    created = []
    try:
        for profile, password in additions:
            host = profile.copy()
            if password:
                identifier = uuid4().hex
                store(identifier, password)
                created.append(identifier)
                host["credential_id"] = identifier
            hosts.append(host)
        vault.data = dict(previous, hosts=hosts, groups=groups)
        vault.save()
    except Exception:
        vault.data = previous
        failed = False
        for identifier in created:
            try:
                clear(identifier)
            except Exception:
                failed = True
        if failed:
            raise ValueError(tr("가져오기에 실패했습니다. 시스템 저장소에 새 비밀번호가 남아 있을 수 있습니다."))
        raise
