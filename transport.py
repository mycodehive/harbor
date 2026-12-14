"""SSH commands and SFTP host key verification."""
from i18n import tr
import base64
import hashlib
import re
import socket
import threading

from storage import KNOWN
from protection import private

KEY_LOCK = threading.Lock()


def validate_host(value):
    # Accept DNS names, IPv4 and IPv6 literals (including a scope ID).
    return bool(re.fullmatch(r"[A-Za-z0-9_:][A-Za-z0-9_.:%-]*", value))


def ssh_command(host, control_path=None):
    known_file = str(KNOWN).replace("%", "%%").replace("\\", "\\\\").replace('"', '\\"')
    argv = [
        "/usr/bin/ssh", "-F", "/dev/null",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", f'UserKnownHostsFile="{known_file}"',
        "-o", "StrictHostKeyChecking=ask",
        "-o", "ConnectTimeout=12", "-o", "ServerAliveInterval=30", "-o", "ServerAliveCountMax=3",
        "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
        "-p", str(host["port"]), "-l", host["user"],
    ]
    if control_path is not None:
        argv += ["-o", "ControlMaster=yes", "-o", f"ControlPath={control_path}"]
    if host["auth"] == "key":
        argv += ["-o", "IdentitiesOnly=yes", "-o", "PreferredAuthentications=publickey", "-i", host["key"]]
    else:
        argv += ["-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=keyboard-interactive,password"]
    for line in host.get("forward", "").splitlines():
        argv += ["-o", "ExitOnForwardFailure=yes", "-L", line.strip()]
    return argv + ["--", host["address"]]


def open_sftp(host, secret, confirm, publish):
    import paramiko

    transport = open_ssh_transport(host, secret, confirm, publish)
    try:
        return paramiko.SFTPClient.from_transport(transport)
    except BaseException:
        transport.close()
        raise


def open_ssh_transport(host, secret, confirm, publish):
    import paramiko

    address, port = host["address"], host["port"]
    name = address if port == 22 else f"[{address}]:{port}"
    sock = socket.create_connection((address, port), timeout=12)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "SIO_KEEPALIVE_VALS"):
            sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 30000, 5000))
    except OSError:
        pass  # SSH keepalives still run if the OS rejects custom TCP intervals.
    transport = paramiko.Transport(sock)
    try:
        publish(transport)
        transport.banner_timeout = 12
        transport.auth_timeout = 15
        with KEY_LOCK:
            known = paramiko.HostKeys(str(KNOWN)).lookup(name)
        if known is not None:
            options = transport.get_security_options()
            options.key_types = tuple(
                algorithm for algorithm in options.key_types
                if ("ssh-rsa" if algorithm.startswith("rsa-sha2-") else algorithm) in known
            )
            if not options.key_types:
                raise ValueError(tr("{0}의 저장된 서버 키 유형을 지원하지 않습니다.", name))
        transport.start_client(timeout=12)
        key = transport.get_remote_server_key()
        with KEY_LOCK:
            known = paramiko.HostKeys(str(KNOWN)).lookup(name)
            if known is not None:
                if key.get_name() not in known or known[key.get_name()] != key:
                    raise ValueError(tr("{0}의 저장된 서버 키와 일치하지 않습니다.", name))
                trusted = True
            else:
                trusted = False
        if not trusted:
            fingerprint = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
            if not confirm(f"{name}\n{key.get_name()}  SHA256:{fingerprint}"):
                raise ValueError(tr("서버 키를 승인하지 않았습니다."))
            with KEY_LOCK:
                known = paramiko.HostKeys(str(KNOWN)).lookup(name)
                if known is not None and (key.get_name() not in known or known[key.get_name()] != key):
                    raise ValueError(tr("서버 키가 변경되었습니다."))
                if known is None:
                    with KNOWN.open("a", encoding="utf-8") as stream:
                        stream.write(f"{name} {key.get_name()} {key.get_base64()}\n")
        if host["auth"] == "key":
            if not private(host["key"]):
                raise PermissionError(host["key"])
            for key_class in (paramiko.Ed25519Key, paramiko.ECDSAKey, paramiko.RSAKey):
                try:
                    private_key = key_class.from_private_key_file(host["key"], password=secret or None)
                    break
                except paramiko.PasswordRequiredException:
                    raise
                except paramiko.SSHException:
                    continue
            else:
                raise ValueError(tr("키 형식 또는 암호를 확인하세요. Ed25519, ECDSA, RSA 키를 지원합니다."))
            transport.auth_publickey(host["user"], private_key)
        else:
            transport.auth_password(host["user"], secret, fallback=True)
        transport.set_keepalive(30)
        return transport
    except BaseException:
        transport.close()
        raise
