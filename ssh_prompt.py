#!/usr/bin/python3
"""Relay OpenSSH askpass requests over a session-local Unix socket."""
import json
import os
import re
import socket
import struct
import sys
import threading
import uuid

SOCKET_ENV = "HARBOR_SSH_PROMPT"
MAX_MESSAGE = 65536


class PasswordPrompt:
    def __init__(self, secret, request):
        self.secret, self.request = secret, request
        self.stopped = threading.Event()
        self.address = "harbor-ssh-" + uuid.uuid4().hex
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            self.listener.bind("\0" + self.address)
            self.listener.listen(1)
            self.listener.settimeout(0.25)
        except OSError:
            self.listener.close()
            raise
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while not self.stopped.is_set():
            try:
                peer, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                break
            with peer:
                try:
                    _, uid, _ = struct.unpack("3i", peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != os.getuid():
                        continue
                    peer.settimeout(5)
                    with peer.makefile("rb") as stream:
                        mode, prompt = json.loads(stream.readline(MAX_MESSAGE))
                    answer = self.answer(mode, prompt)
                    peer.sendall(json.dumps(answer).encode("utf-8") + b"\n")
                except (OSError, ValueError, TypeError):
                    continue

    def answer(self, mode, prompt):
        if self.stopped.is_set():
            return None
        likely_password = re.fullmatch(r"(?:password:|[^\r\n]+@[^\r\n]+'s password:)", prompt.strip(), re.I)
        if self.secret is not None and mode != "confirm" and likely_password:
            password = self.secret
            self.secret = None
            return password
        return self.request(mode, prompt, self.stopped)

    def close(self):
        self.stopped.set()
        self.secret = None
        self.listener.close()


def main():
    try:
        address = os.environ[SOCKET_ENV]
        mode = os.environ.get("SSH_ASKPASS_PROMPT", "")
        prompt = sys.argv[1]
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as peer:
            peer.connect("\0" + address)
            peer.sendall(json.dumps([mode, prompt]).encode("utf-8") + b"\n")
            with peer.makefile("rb") as stream:
                answer = json.loads(stream.readline(MAX_MESSAGE))
    except (OSError, ValueError, KeyError, IndexError):
        return 1
    if not isinstance(answer, str) or "\n" in answer or "\r" in answer:
        return 1
    print(answer)
    return 0


if __name__ == "__main__":
    sys.exit(main())
