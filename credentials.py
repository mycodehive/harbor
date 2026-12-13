"""Persist server passwords in the desktop's default Secret Service keyring."""
from i18n import tr
import gi

from ui import GLib

try:
    gi.require_version("Secret", "1")
    from gi.repository import Secret
except (ImportError, ValueError):
    Secret = None


class CredentialError(Exception):
    pass


def operation(name, identifier, *args):
    if Secret is None:
        raise CredentialError(tr("시스템 키링을 사용하려면 gir1.2-secret-1 패키지를 설치하세요."))
    schema = Secret.Schema.new("io.local.HarborSSH.Password", Secret.SchemaFlags.NONE,
                               {"id": Secret.SchemaAttributeType.STRING})
    try:
        return getattr(Secret, name)(schema, {"id": identifier}, *args, None)
    except GLib.Error as error:
        raise CredentialError(tr("시스템 키링을 열거나 잠금을 해제한 뒤 다시 시도하세요.")) from error


def store(identifier, password):
    if not operation("password_store_sync", identifier, Secret.COLLECTION_DEFAULT if Secret else None,
                     tr("Harbor SSH 서버 비밀번호"), password):
        raise CredentialError(tr("시스템 키링에 비밀번호를 저장하지 못했습니다."))


def lookup(identifier):
    return operation("password_lookup_sync", identifier)


def clear(identifier):
    operation("password_clear_sync", identifier)
