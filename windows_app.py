"""Harbor's native Windows desktop entry point."""
import os
import posixpath
import queue
import re
import stat
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from uuid import uuid4

import keyring
import paramiko
import pyte
from cryptography.fernet import InvalidToken
from keyring.backends.Windows import WinVaultKeyring

from remote_text import RemoteText
from storage import Vault
from transport import open_sftp, open_ssh_transport, validate_host

ROOT = Path(__file__).resolve().parent
VERSION = (ROOT / "VERSION").read_text().strip()
SERVICE = "Harbor SSH"


class Harbor:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue()
        self.sessions = {}
        self.vault = Vault()
        self.keyring = WinVaultKeyring()
        keyring.set_keyring(self.keyring)
        self.vault.read()
        while self.vault.data is None:
            password = simpledialog.askstring("Harbor SSH", "앱 비밀번호", show="*", parent=root)
            if password is None:
                root.destroy()
                return
            try:
                self.vault.read(password)
            except InvalidToken:
                messagebox.showerror("Harbor SSH", "비밀번호가 일치하지 않습니다.", parent=root)
        root.title(f"Harbor SSH {VERSION}")
        root.geometry("1100x720")
        root.iconphoto(True, tk.PhotoImage(file=ROOT / "harbor-ssh.png"))
        header = ttk.Frame(root, padding=10)
        header.pack(fill="x")
        for name, callback in (("호스트 추가", self.edit), ("편집", lambda: self.edit(self.selected())),
                               ("삭제", self.delete), ("SSH", self.ssh), ("SFTP", self.files),
                               ("앱 비밀번호", self.password)):
            ttk.Button(header, text=name, command=callback).pack(side="left", padx=4)
        split = ttk.Panedwindow(root, orient="horizontal")
        split.pack(fill="both", expand=True)
        self.hosts = tk.Listbox(split, width=29, exportselection=False)
        self.hosts.bind("<Double-1>", lambda _: self.ssh())
        split.add(self.hosts, weight=0)
        self.tabs = ttk.Notebook(split)
        split.add(self.tabs, weight=1)
        self.refresh()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(50, self.poll)

    def poll(self):
        while not self.events.empty():
            self.events.get_nowait()()
        self.root.after(50, self.poll)

    def task(self, work, done, fail=None):
        def run():
            try:
                result = work()
            except Exception as error:
                message = str(error) or type(error).__name__
                self.events.put(lambda: (fail or self.error)(message))
            else:
                self.events.put(lambda: done(result))
        threading.Thread(target=run, daemon=True).start()

    def error(self, message):
        messagebox.showerror("Harbor SSH", message, parent=self.root)

    def confirm_key(self, fingerprint):
        answer = queue.Queue(1)
        self.events.put(lambda: answer.put(messagebox.askyesno(
            "서버 키 확인", fingerprint + "\n관리자에게 확인한 지문과 일치하면 승인하세요.", parent=self.root)))
        return answer.get()

    def selected(self):
        rows = self.hosts.curselection()
        return self.vault.data["hosts"][rows[0]] if rows else None

    def refresh(self):
        self.hosts.delete(0, "end")
        for host in self.vault.data["hosts"]:
            self.hosts.insert("end", f'{host["name"]}  ·  {host["user"]}@{host["address"]}')

    def edit(self, previous=None):
        old = previous or {}
        dialog = tk.Toplevel(self.root)
        dialog.title("호스트 설정")
        dialog.transient(self.root)
        dialog.grab_set()
        values = {}
        fields = (
            ("name", "이름", ""), ("address", "서버 주소", ""), ("port", "포트", 22),
            ("user", "사용자 ID", ""), ("auth", "인증", "password"), ("key", "개인 키 파일", ""),
            ("password", "새 비밀번호 (입력 시 저장)", ""),
        )
        for row, (field, caption, default) in enumerate(fields):
            ttk.Label(dialog, text=caption).grid(row=row, column=0, padx=12, pady=7, sticky="w")
            value = values[field] = tk.StringVar(dialog, old.get(field, default))
            if field == "auth":
                widget = ttk.Combobox(dialog, textvariable=value, values=("password", "key"), state="readonly")
            else:
                widget = ttk.Entry(dialog, textvariable=value, width=40, show="*" if field == "password" else "")
            widget.grid(row=row, column=1, padx=12, pady=7, sticky="ew")
            if field == "key":
                def browse():
                    path = filedialog.askopenfilename(parent=dialog)
                    if path:
                        values["key"].set(path)
                ttk.Button(dialog, text="찾기", command=browse).grid(row=row, column=2, padx=8)
        forget = tk.BooleanVar(dialog)
        if old.get("credential_id"):
            ttk.Checkbutton(dialog, text="저장된 비밀번호 삭제", variable=forget).grid(row=7, column=1, sticky="w")

        def save():
            data = {field: value.get().strip() for field, value in values.items() if field != "password"}
            password = values["password"].get()
            try:
                data["port"] = int(data["port"])
                if not (validate_host(data["address"]) and re.fullmatch(r"[^\s\x00-\x1f\x7f]+", data["user"])
                        and 1 <= data["port"] <= 65535):
                    raise ValueError("서버 주소, 포트, 사용자 ID를 확인하세요.")
                if data["auth"] == "key" and not Path(data["key"]).is_file():
                    raise ValueError("개인 키 파일을 선택하세요.")
                if password and (forget.get() or data["auth"] != "password"):
                    raise ValueError("비밀번호 저장 설정을 확인하세요.")
            except (OSError, ValueError) as error:
                messagebox.showerror("호스트 설정", str(error), parent=dialog)
                return
            item = dict(old, **data)
            item["id"] = old.get("id", uuid4().hex)
            item["name"] = item["name"] or item["address"]
            old_id = old.get("credential_id")
            item.pop("credential_id", None)
            new_id = None
            if password:
                new_id = uuid4().hex
                try:
                    keyring.set_password(SERVICE, new_id, password)
                except keyring.errors.KeyringError as error:
                    self.error(str(error))
                    return
                item["credential_id"] = new_id
            elif old_id and not forget.get() and item["auth"] == "password" and all(
                    item[field] == old.get(field) for field in ("address", "port", "user")):
                item["credential_id"] = old_id
            hosts = self.vault.data["hosts"]
            updated = [item if host["id"] == item["id"] else host for host in hosts] if previous else hosts + [item]
            if not self.replace_hosts(updated):
                self.erase_credential(new_id)
                return
            if old_id != item.get("credential_id"):
                self.erase_credential(old_id)
            dialog.destroy()

        ttk.Button(dialog, text="저장", command=save).grid(row=8, column=1, pady=12, sticky="e")

    def replace_hosts(self, hosts):
        previous = self.vault.data["hosts"]
        self.vault.data["hosts"] = hosts
        try:
            self.vault.save()
        except OSError as error:
            self.vault.data["hosts"] = previous
            self.error(str(error))
            return False
        self.refresh()
        return True

    def erase_credential(self, identifier):
        if identifier:
            try:
                if keyring.get_password(SERVICE, identifier) is not None:
                    keyring.delete_password(SERVICE, identifier)
            except keyring.errors.KeyringError as error:
                self.error(str(error))

    def delete(self):
        host = self.selected()
        if host and messagebox.askyesno("호스트 삭제", host["name"], parent=self.root):
            if self.replace_hosts([item for item in self.vault.data["hosts"] if item["id"] != host["id"]]):
                self.erase_credential(host.get("credential_id"))

    def password(self):
        if self.vault.cipher:
            current = simpledialog.askstring("앱 비밀번호", "현재 비밀번호", show="*", parent=self.root)
            if current is None:
                return
            try:
                self.vault.read(current)
            except InvalidToken:
                self.error("비밀번호가 일치하지 않습니다.")
                return
        first = simpledialog.askstring("앱 비밀번호", "새 비밀번호 (8자 이상)", show="*", parent=self.root)
        if first is None:
            return
        second = simpledialog.askstring("앱 비밀번호", "새 비밀번호 확인", show="*", parent=self.root)
        if first != second or len(first) < 8:
            self.error("비밀번호를 확인하세요.")
            return
        try:
            self.vault.change_password(first)
        except OSError as error:
            self.error(str(error))

    def secret(self, host):
        identifier = host.get("credential_id")
        if host["auth"] == "password" and identifier:
            try:
                saved = keyring.get_password(SERVICE, identifier)
                if saved is not None:
                    return saved
            except keyring.errors.KeyringError as error:
                self.error(str(error))
        prompt = "서버 비밀번호" if host["auth"] == "password" else "개인 키 암호 (없으면 비워두기)"
        return simpledialog.askstring(host["name"], prompt, show="*", parent=self.root)

    def ssh(self):
        host = self.selected()
        if host:
            secret = self.secret(host)
            if secret is not None:
                Terminal(self, host, secret)

    def files(self, host=None, transport=None):
        host = host or self.selected()
        if host:
            secret = None if transport else self.secret(host)
            if transport or secret is not None:
                FileWindow(self, host, secret, transport)

    def close(self):
        for terminal in list(self.sessions.values()):
            terminal.close()
        self.root.destroy()


class Terminal:
    SPECIAL = {"Return": "\r", "BackSpace": "\x7f", "Tab": "\t", "Escape": "\x1b",
               "Up": "\x1b[A", "Down": "\x1b[B", "Right": "\x1b[C", "Left": "\x1b[D",
               "Home": "\x1b[H", "End": "\x1b[F", "Delete": "\x1b[3~"}

    def __init__(self, app, host, secret):
        self.app, self.host = app, host
        self.transport = self.channel = None
        self.closed = threading.Event()
        self.page = ttk.Frame(app.tabs)
        app.tabs.add(self.page, text=f'SSH · {host["name"]}')
        app.tabs.select(self.page)
        app.sessions[self.page] = self
        toolbar = ttk.Frame(self.page, padding=5)
        toolbar.pack(fill="x")
        self.status = ttk.Label(toolbar, text="연결 중…")
        self.status.pack(side="left", padx=5)
        ttk.Button(toolbar, text="원격 파일", command=self.files).pack(side="left")
        ttk.Button(toolbar, text="닫기", command=self.close).pack(side="right")
        self.view = tk.Text(self.page, bg="#11191e", fg="#e2eeef", insertbackground="white", wrap="none",
                            font=("Consolas", 12), state="disabled")
        self.view.pack(fill="both", expand=True)
        self.view.bind("<Key>", self.key)
        self.view.bind("<Control-Shift-V>", self.paste)
        self.view.bind("<Control-Shift-C>", lambda _: self.view.event_generate("<<Copy>>") or "break")
        self.screen = pyte.Screen(115, 36)
        self.stream = pyte.ByteStream(self.screen)
        app.task(lambda: open_ssh_transport(host, secret, app.confirm_key, self.publish), self.ready, self.fail)

    def publish(self, transport):
        self.transport = transport
        if self.closed.is_set():
            transport.close()
            raise InterruptedError

    def ready(self, transport):
        if self.closed.is_set():
            return
        def open_channel():
            channel = transport.open_session(timeout=15)
            channel.get_pty(term="xterm-256color", width=self.screen.columns, height=self.screen.lines)
            channel.invoke_shell()
            return channel
        self.app.task(open_channel, self.start, self.fail)

    def start(self, channel):
        if self.closed.is_set():
            channel.close()
            return
        self.channel = channel
        self.status.configure(text="SSH 연결됨")
        self.view.focus_set()
        def receive():
            try:
                while not self.closed.is_set() and (data := channel.recv(65536)):
                    self.app.events.put(lambda data=data: self.stream.feed(data))
            except OSError:
                pass
            self.app.events.put(lambda: self.fail("연결 종료"))
        threading.Thread(target=receive, daemon=True).start()
        self.render()

    def render(self):
        if self.closed.is_set():
            return
        if self.screen.dirty:
            self.view.configure(state="normal")
            self.view.delete("1.0", "end")
            self.view.insert("1.0", "\n".join(line.rstrip() for line in self.screen.display))
            self.view.mark_set("insert", f"{self.screen.cursor.y + 1}.{self.screen.cursor.x}")
            self.view.see("insert")
            self.view.configure(state="disabled")
            self.screen.dirty.clear()
        self.page.after(45, self.render)

    def key(self, event):
        if self.channel:
            data = self.SPECIAL.get(event.keysym, event.char)
            if data:
                try:
                    self.channel.sendall(data.encode())
                except OSError:
                    self.fail("연결 종료")
        return "break"

    def paste(self, _):
        if self.channel:
            try:
                self.channel.sendall(self.view.clipboard_get().encode())
            except (tk.TclError, OSError):
                pass
        return "break"

    def files(self):
        if self.transport and self.transport.is_authenticated():
            self.app.files(self.host, self.transport)

    def fail(self, message):
        if not self.closed.is_set():
            self.status.configure(text=message)

    def close(self):
        self.closed.set()
        if self.transport:
            self.transport.close()
        self.app.sessions.pop(self.page, None)
        self.page.destroy()


class FileWindow:
    def __init__(self, app, host, secret, transport):
        self.app, self.transport = app, transport
        self.client = None
        self.closed = False
        self.busy = False
        self.window = tk.Toplevel(app.root)
        self.window.title(f'SFTP · {host["name"]}')
        self.window.geometry("890x620")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        bar = ttk.Frame(self.window, padding=8)
        bar.pack(fill="x")
        self.path = ttk.Entry(bar)
        self.path.pack(side="left", fill="x", expand=True)
        self.path.insert(0, ".")
        self.path.bind("<Return>", lambda _: self.refresh(self.path.get()))
        ttk.Button(bar, text="열기", command=lambda: self.refresh(self.path.get())).pack(side="left")
        ttk.Button(bar, text="상위", command=lambda: self.refresh(posixpath.dirname(self.path.get()) or "/")).pack(side="left")
        ttk.Button(bar, text="업로드", command=self.upload).pack(side="left")
        ttk.Button(bar, text="다운로드", command=self.download).pack(side="left")
        self.tree = ttk.Treeview(self.window, columns=("kind",), selectmode="browse")
        self.tree.heading("#0", text="이름")
        self.tree.heading("kind", text="유형")
        self.tree.pack(fill="both", expand=True, padx=8)
        self.tree.bind("<Double-1>", self.activate)
        self.status = ttk.Label(self.window, padding=8)
        self.status.pack(fill="x")

        def connect():
            if transport:
                return paramiko.SFTPClient.from_transport(transport)
            return open_sftp(host, secret, app.confirm_key, lambda _: None)

        def ready(client):
            self.client = client
            client.get_channel().settimeout(30)
            self.refresh(".")

        self.run(connect, ready)

    def run(self, work, done, failed=None):
        if self.busy or self.closed:
            return
        self.busy = True
        self.status.configure(text="서버 작업 중…")
        def finish(result):
            self.busy = False
            if not self.closed:
                self.status.configure(text="")
                done(result)
        def failure(message):
            self.busy = False
            if not self.closed:
                self.status.configure(text=message)
                if failed:
                    failed(message)
        self.app.task(work, finish, failure)

    def refresh(self, path):
        if not self.client:
            return
        def read():
            resolved = self.client.normalize(path)
            entries = self.client.listdir_attr(resolved)
            return resolved, sorted(entries, key=lambda entry: (not stat.S_ISDIR(entry.st_mode or 0), entry.filename.casefold()))

        def show(result):
            resolved, entries = result
            self.path.delete(0, "end")
            self.path.insert(0, resolved)
            self.tree.delete(*self.tree.get_children())
            for entry in entries:
                if entry.filename in (".", "..") or "/" in entry.filename:
                    continue
                remote = posixpath.join(resolved, entry.filename)
                kind = "폴더" if stat.S_ISDIR(entry.st_mode or 0) else "파일"
                self.tree.insert("", "end", iid=remote, text=entry.filename, values=(kind,))

        self.run(read, show)

    def activate(self, event):
        file = self.tree.identify_row(event.y)
        if file:
            if self.tree.set(file, "kind") == "폴더":
                self.refresh(file)
            else:
                self.run(lambda: RemoteText.read(self.client, file), self.editor)

    def editor(self, document):
        window = tk.Toplevel(self.window)
        window.title(document.path)
        window.geometry("840x600")
        window.transient(self.window)
        window.grab_set()
        text = tk.Text(window, font=("Consolas", 12), wrap="none", undo=True)
        text.insert("1.0", document.text)
        text.edit_modified(False)
        toolbar = ttk.Frame(window, padding=6)
        toolbar.pack(fill="x")
        query = ttk.Entry(toolbar)
        query.pack(side="left", fill="x", expand=True)
        status = ttk.Label(window)
        status.pack(side="bottom", fill="x")

        def search(_=None):
            word = query.get()
            if word:
                index = text.search(word, "insert", stopindex="end", nocase=True)
                index = index or text.search(word, "1.0", stopindex="end", nocase=True)
                text.tag_remove("sel", "1.0", "end")
                if index:
                    end = f"{index}+{len(word)}c"
                    text.tag_add("sel", index, end)
                    text.mark_set("insert", end)
                    text.see(index)
                status.configure(text="" if index else "일치 항목 없음")
            return "break"

        def save(_=None):
            latest = text.get("1.0", "end-1c")
            if latest == document.text or self.busy:
                return "break"
            text.configure(state="disabled")
            def saved(result):
                nonlocal document
                document = result
                text.configure(state="normal")
                text.edit_modified(False)
                status.configure(text="서버에 저장했습니다.")
            def failed(message):
                text.configure(state="normal")
                status.configure(text=message)
            self.run(lambda: document.save(self.client, latest), saved, failed)
            return "break"

        def close_editor():
            if not self.busy and (not text.edit_modified() or messagebox.askyesno(
                    "편집기 닫기", "저장하지 않은 변경을 버리시겠습니까?", parent=window)):
                window.destroy()

        ttk.Button(toolbar, text="찾기", command=search).pack(side="left")
        ttk.Button(toolbar, text="서버에 저장", command=save).pack(side="left")
        query.bind("<Return>", search)
        window.bind("<Control-f>", lambda _: query.focus_set() or "break")
        window.bind("<Control-s>", save)
        window.protocol("WM_DELETE_WINDOW", close_editor)
        text.pack(fill="both", expand=True)
        text.focus_set()

    def upload(self):
        if not self.client or self.busy:
            return
        source = filedialog.askopenfilename(parent=self.window)
        if source:
            remote = posixpath.join(self.path.get(), Path(source).name)
            def transfer():
                with open(source, "rb") as local, self.client.open(remote, "wx") as target:
                    while chunk := local.read(128 * 1024):
                        target.write(chunk)
            self.run(transfer, lambda _: self.refresh(self.path.get()))

    def download(self):
        selected = self.tree.selection()
        if not selected or self.busy or self.tree.set(selected[0], "kind") == "폴더":
            return
        target = filedialog.asksaveasfilename(parent=self.window, initialfile=posixpath.basename(selected[0]))
        if target:
            def transfer():
                fd, temporary = tempfile.mkstemp(dir=Path(target).parent)
                try:
                    with os.fdopen(fd, "wb") as output:
                        self.client.getfo(selected[0], output, prefetch=False)
                    os.replace(temporary, target)
                finally:
                    Path(temporary).unlink(missing_ok=True)
            self.run(transfer, lambda _: self.status.configure(text="다운로드 완료"))

    def close(self):
        if self.busy:
            return
        self.closed = True
        if self.client:
            if self.transport:
                self.client.close()
            else:
                self.client.get_channel().get_transport().close()
        self.window.destroy()


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        root = tk.Tk()
        root.withdraw()
        screen = pyte.Screen(20, 3)
        pyte.ByteStream(screen).feed(b"Harbor")
        assert screen.display[0].startswith("Harbor")
        root.destroy()
        Path(sys.argv[2]).write_text(VERSION, encoding="utf-8")
        return
    root = tk.Tk()
    try:
        Harbor(root)
        root.mainloop()
    except Exception as error:
        messagebox.showerror("Harbor SSH", str(error))


if __name__ == "__main__":
    main()
