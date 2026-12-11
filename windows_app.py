"""Harbor's native Windows desktop entry point."""
import ctypes
import os
import posixpath
import queue
import re
import stat
import sys
import tempfile
import threading
import webbrowser
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from uuid import uuid4

import keyring
import paramiko
import pyte
import updater
import windows_update
from cryptography.fernet import InvalidToken
from keyring.backends.Windows import WinVaultKeyring

from batch_commands import SHELL_PROMPT_NOTE, terminal_input
from remote_text import RemoteText
from remote_transfer import paste_remote
from snippets import snippet_input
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
        self.available_update = None
        self.checking_update = False
        self.manual_update_check = False
        self.installing_update = False
        self.notified_version = None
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
        root.state("zoomed")
        root.iconphoto(True, tk.PhotoImage(file=ROOT / "harbor-ssh.png"))
        header = ttk.Frame(root, padding=10)
        header.pack(fill="x")
        self.build_app_menu(header)
        for name, callback in (("호스트 추가", self.edit), ("편집", lambda: self.edit(self.selected())),
                               ("삭제", self.delete), ("그룹 관리", self.manage_groups), ("SSH", self.ssh), ("SFTP", self.files),
                               ("공통 명령 실행", self.batch_command), ("앱 비밀번호", self.password)):
            ttk.Button(header, text=name, command=callback).pack(side="left", padx=4)
        split = ttk.Panedwindow(root, orient="horizontal")
        split.pack(fill="both", expand=True)
        sidebar = ttk.Notebook(split)
        hosts_tab = ttk.Frame(sidebar)
        sidebar.add(hosts_tab, text="호스트")
        snippets_tab = ttk.Frame(sidebar)
        sidebar.add(snippets_tab, text="스니펫")
        self.snippets = tk.Listbox(snippets_tab, width=29, exportselection=False)
        self.snippets.pack(fill="both", expand=True)
        self.snippets.bind("<ButtonRelease-1>", self.use_snippet)
        self.snippets.bind("<Return>", self.use_snippet)
        actions = ttk.Frame(snippets_tab, padding=4)
        actions.pack(fill="x")
        for name, callback in (("추가", self.edit_snippet), ("편집", lambda: self.edit_snippet(self.selected_snippet())),
                               ("삭제", self.delete_snippet)):
            ttk.Button(actions, text=name, command=callback, width=5).pack(side="left", expand=True)
        self.hosts = ttk.Treeview(hosts_tab, selectmode="browse", show="tree")
        self.hosts.column("#0", width=250)
        self.hosts.bind("<Double-1>", self.open_host_row)
        self.hosts.bind("<Button-3>", self.host_context_menu)
        self.host_menu = tk.Menu(self.hosts, tearoff=False)
        self.hosts.pack(fill="both", expand=True)
        split.add(sidebar, weight=0)
        self.tabs = ttk.Notebook(split)
        split.add(self.tabs, weight=1)
        self.refresh()
        self.refresh_snippets()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(50, self.poll)
        root.after_idle(self.periodic_update)

    def build_app_menu(self, parent):
        trigger = ttk.Menubutton(parent, text="HARBOR / SSH")
        menu = self.app_menu = tk.Menu(trigger, tearoff=False)
        trigger.configure(menu=menu)
        trigger.pack(side="left", padx=(0, 10))
        menu.add_command(label="업데이트 확인", command=lambda: self.check_updates(manual=True))
        menu.add_command(label="업데이트 설치", state="disabled", command=self.install_update)
        menu.add_command(label="GitHub 저장소 열기", command=lambda: webbrowser.open(updater.REPOSITORY))
        menu.add_command(label="릴리스 보기", command=lambda: webbrowser.open(updater.RELEASES))
        menu.add_command(label="Harbor SSH 정보", command=lambda: messagebox.showinfo(
            "Harbor SSH", f"버전 v{VERSION}", parent=self.root))
        menu.add_separator()
        menu.add_command(label="종료", command=self.close)

    def periodic_update(self):
        self.check_updates()
        self.root.after(updater.UPDATE_INTERVAL_SECONDS * 1000, self.periodic_update)

    def check_updates(self, manual=False):
        self.manual_update_check |= manual
        if self.checking_update:
            return
        self.checking_update = True
        self.task(lambda: windows_update.check(VERSION), self.update_checked,
                  lambda error: self.update_checked(None, error))

    def update_checked(self, update, error=None):
        self.checking_update = False
        manual, self.manual_update_check = self.manual_update_check, False
        if error:
            if manual:
                self.error(f"업데이트 확인 실패 · {error}")
            return
        self.available_update = update
        self.app_menu.entryconfigure(1, state="normal" if update and not self.installing_update else "disabled")
        if update is None:
            if manual:
                installed = windows_update.installed_version()
                if installed and updater.version_number(installed) > updater.version_number(VERSION):
                    text = f"v{installed}을 설치했습니다. Harbor SSH를 다시 실행하면 적용됩니다."
                else:
                    text = f"설치할 새 안정 버전이 없습니다. 현재 버전은 v{VERSION}입니다."
                messagebox.showinfo("업데이트 확인", text, parent=self.root)
            return
        if self.notified_version != update.version and getattr(sys, "frozen", False):
            try:
                windows_update.notify(update, windows_update.current_executable())
            except Exception:
                # The in-app install action remains available if Windows disables notifications.
                pass
            else:
                self.notified_version = update.version
        if manual and messagebox.askokcancel("Harbor SSH 업데이트", f"v{update.version}으로 업데이트하시겠습니까?",
                                             parent=self.root):
            self.install_update()

    def install_update(self):
        if not self.available_update or self.installing_update:
            return
        self.installing_update = True
        self.app_menu.entryconfigure(1, state="disabled", label="업데이트 설치 중…")
        update = self.available_update

        def finish(version, error=None):
            self.installing_update = False
            if not error:
                self.available_update = None
            self.app_menu.entryconfigure(1, state="normal" if self.available_update else "disabled",
                                         label="업데이트 설치")
            if error:
                self.error(f"업데이트 설치 실패 · {error}")
            else:
                messagebox.showinfo("업데이트 설치", f"v{version}을 설치했습니다. 다시 실행하면 적용됩니다.",
                                    parent=self.root)

        self.task(lambda: windows_update.install(update), finish, lambda error: finish(None, error))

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
        rows = self.hosts.selection()
        return self.host_rows.get(rows[0]) if rows else None

    def open_host_row(self, event):
        item = self.hosts.identify_row(event.y)
        if item in self.host_rows:
            self.hosts.selection_set(item)
            self.ssh()
            return "break"

    def host_context_menu(self, event):
        row = self.hosts.identify_row(event.y)
        if row:
            self.hosts.selection_set(row)
        host = self.host_rows.get(row)
        menu = self.host_menu
        menu.delete(0, "end")
        menu.add_command(label="호스트 추가", command=self.edit)
        if host:
            favorite = "즐겨찾기 해제" if host.get("favorite") else "즐겨찾기 추가"
            for title, action in (
                ("호스트 편집", lambda: self.edit(host)), ("삭제", self.delete),
                ("SSH", self.ssh), ("SFTP", self.files), (favorite, self.toggle_favorite), ("복제", self.duplicate),
            ):
                menu.add_command(label=title, command=action)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def toggle_favorite(self):
        host = self.selected()
        if host:
            self.replace_hosts([dict(item, favorite=not item.get("favorite")) if item["id"] == host["id"] else item
                                for item in self.vault.data["hosts"]])

    def duplicate(self):
        host = self.selected()
        if host:
            clone = dict(host, id=uuid4().hex, name=host["name"] + " (복사본)")
            clone.pop("credential_id", None)
            self.replace_hosts(self.vault.data["hosts"] + [clone])

    def refresh(self):
        selected = self.selected() if hasattr(self, "host_rows") else None
        self.host_rows = {}
        self.hosts.delete(*self.hosts.get_children())
        groups = {group: self.hosts.insert("", "end", text=group, open=True)
                  for group in self.vault.group_names()}
        hosts = sorted(self.vault.data["hosts"], key=lambda item: (not item.get("favorite"), item["name"].casefold()))
        if any(not host.get("group") for host in hosts):
            groups[""] = self.hosts.insert("", "end", text="그룹 없음", open=True)
        for host in hosts:
            star = "★  " if host.get("favorite") else ""
            row = self.hosts.insert(groups[host.get("group", "")], "end",
                                    text=f'{star}{host["name"]}  ·  {host["user"]}@{host["address"]}')
            self.host_rows[row] = host
            if selected and host["id"] == selected["id"]:
                self.hosts.selection_set(row)

    def manage_groups(self):
        dialog = tk.Toplevel(self.root)
        dialog.title("그룹 관리")
        dialog.transient(self.root)
        dialog.grab_set()
        groups = tk.Listbox(dialog, width=40, height=10, exportselection=False)
        groups.pack(fill="both", expand=True, padx=10, pady=10)
        actions = ttk.Frame(dialog, padding=6)
        actions.pack(fill="x")

        def refresh():
            groups.delete(0, "end")
            for group in self.vault.group_names():
                groups.insert("end", group)

        def change(operation):
            rows = groups.curselection()
            if operation != "add" and not rows:
                return
            original = groups.get(rows[0]) if operation != "add" else None
            name = None
            if operation == "delete":
                if not messagebox.askyesno("그룹 삭제", f"{original} 그룹의 호스트를 ‘그룹 없음’으로 옮깁니다.", parent=dialog):
                    return
            else:
                title = "그룹 추가" if operation == "add" else "그룹 이름 변경"
                name = simpledialog.askstring(title, "그룹 이름", initialvalue=original or "", parent=dialog)
                if name is None:
                    return
            try:
                self.vault.change_group(original, name)
            except (ValueError, OSError) as error:
                messagebox.showerror("그룹 저장 실패", str(error), parent=dialog)
                return
            self.refresh()
            refresh()

        for title, action in (("추가", "add"), ("이름 변경", "rename"), ("삭제", "delete")):
            ttk.Button(actions, text=title, command=lambda op=action: change(op)).pack(side="left", padx=4)
        ttk.Button(actions, text="닫기", command=dialog.destroy).pack(side="right", padx=4)
        refresh()

    def refresh_snippets(self):
        self.snippets.delete(0, "end")
        for snippet in self.vault.data["snippets"]:
            self.snippets.insert("end", snippet["name"])

    def selected_snippet(self):
        rows = self.snippets.curselection()
        return self.vault.data["snippets"][rows[0]] if rows else None

    def change_snippets(self, previous, item):
        old = self.vault.data["snippets"]
        records = [snippet for snippet in old if previous is None or snippet["id"] != previous["id"]]
        if item:
            records.append(item)
        self.vault.data["snippets"] = records
        try:
            self.vault.save()
        except OSError as error:
            self.vault.data["snippets"] = old
            self.error(str(error))
            return False
        self.refresh_snippets()
        return True

    def edit_snippet(self, previous=None):
        dialog = tk.Toplevel(self.root)
        dialog.title("명령 스니펫")
        dialog.transient(self.root)
        dialog.grab_set()
        name = ttk.Entry(dialog, width=52)
        name.pack(fill="x", padx=12, pady=8)
        command = tk.Text(dialog, width=52, height=8)
        command.pack(fill="both", expand=True, padx=12)
        if previous:
            name.insert(0, previous["name"])
            command.insert("1.0", previous["command"])

        def save():
            title = name.get().strip()
            script = command.get("1.0", "end-1c").strip()
            if not title or not script or any(ord(char) < 32 and char not in "\n\t" for char in script):
                messagebox.showerror("스니펫 설정", "이름과 명령을 입력하세요.", parent=dialog)
                return
            item = {"id": previous["id"] if previous else uuid4().hex, "name": title, "command": script}
            if self.change_snippets(previous, item):
                dialog.destroy()

        ttk.Button(dialog, text="저장", command=save).pack(pady=8)
        name.focus_set()

    def delete_snippet(self):
        item = self.selected_snippet()
        if item and messagebox.askyesno("스니펫 삭제", item["name"], parent=self.root):
            self.change_snippets(item, None)

    def use_snippet(self, event):
        if event.num == 1:
            row = self.snippets.bbox(self.snippets.nearest(event.y))
            if not row or not row[1] <= event.y < row[1] + row[3]:
                return
        item = self.selected_snippet()
        if item is None:
            return
        active = self.tabs.select()
        terminal = self.sessions.get(self.tabs.nametowidget(active)) if active else None
        if terminal and terminal.channel and not terminal.channel.closed:
            terminal.send(snippet_input(item["command"]))
            terminal.view.focus_set()
        else:
            self.root.clipboard_clear()
            self.root.clipboard_append(item["command"])
        return "break"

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
            ("password", "새 비밀번호 (입력 시 저장)", ""), ("group", "그룹 (빈 값은 그룹 없음)", ""),
        )
        for row, (field, caption, default) in enumerate(fields):
            ttk.Label(dialog, text=caption).grid(row=row, column=0, padx=12, pady=7, sticky="w")
            value = values[field] = tk.StringVar(dialog, old.get(field, default))
            if field == "auth":
                widget = ttk.Combobox(dialog, textvariable=value, values=("password", "key"), state="readonly")
            elif field == "group":
                widget = ttk.Combobox(dialog, textvariable=value, values=("", *self.vault.group_names()), state="readonly")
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
            ttk.Checkbutton(dialog, text="저장된 비밀번호 삭제", variable=forget).grid(row=8, column=1, sticky="w")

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

        ttk.Button(dialog, text="저장", command=save).grid(row=9, column=1, pady=12, sticky="e")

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

    def batch_command(self):
        targets = [terminal for terminal in self.sessions.values() if terminal.can_run_command()]
        if not targets:
            messagebox.showinfo("공통 명령 실행", "연결된 SSH 터미널이 없습니다.", parent=self.root)
            return
        command = simpledialog.askstring("공통 명령 실행", SHELL_PROMPT_NOTE, parent=self.root)
        if not command or not command.strip():
            return
        command = command.strip()
        try:
            payload = terminal_input(command)
        except ValueError as error:
            self.error(str(error))
            return
        targets = [terminal for terminal in targets if terminal.can_run_command()]
        if not targets:
            self.error("대상 SSH 연결이 종료되었습니다.")
            return
        for terminal in targets:
            if command == "clear":
                terminal.clear_display()
            else:
                terminal.send(payload)
        active_page = self.tabs.select()
        active = self.sessions.get(self.tabs.nametowidget(active_page)) if active_page else None
        if active not in targets:
            active = targets[0]
            self.tabs.select(active.page)
        active.view.focus_set()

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
    SPECIAL = {"Return": "\r", "KP_Enter": "\r", "BackSpace": "\x7f", "Tab": "\t", "Escape": "\x1b",
               "Up": "\x1b[A", "Down": "\x1b[B", "Right": "\x1b[C", "Left": "\x1b[D",
               "Home": "\x1b[H", "End": "\x1b[F", "Delete": "\x1b[3~"}

    def __init__(self, app, host, secret):
        self.app, self.host = app, host
        self.host_name = host.get("name") or host.get("address", "SSH")
        self.transport = self.channel = None
        self.closed = threading.Event()
        self.page = ttk.Frame(app.tabs)
        app.tabs.add(self.page, text=f'SSH · {host["name"]}')
        app.tabs.select(self.page)
        app.sessions[self.page] = self
        toolbar = ttk.Frame(self.page, padding=5)
        toolbar.pack(fill="x")
        self.status = ttk.Label(toolbar, text=f"{self.host_name} · 연결 중…")
        self.status.pack(side="left", padx=5)
        ttk.Button(toolbar, text="원격 파일", command=self.files).pack(side="left")
        ttk.Button(toolbar, text="닫기", command=self.close).pack(side="right")
        self.scale = self.app.vault.data.get("terminal_font_scale", 1.0)
        self.view = tk.Text(self.page, bg="#11191e", fg="#e2eeef", insertbackground="white", wrap="none",
                            font=("Consolas", round(12 * self.scale)), state="disabled")
        self.view.pack(fill="both", expand=True)
        self.view.bind("<Key>", self.key)
        self.view.bind("<Control-Shift-V>", self.paste)
        self.view.bind("<Control-Shift-C>", self.copy)
        self.view.bind("<MouseWheel>", self.scroll)
        self.view.bind("<Button-3>", self.context_menu)
        self.menu = tk.Menu(self.view, tearoff=False)
        self.menu.add_command(label="복사", command=self.copy)
        self.menu.add_command(label="붙여넣기", command=self.paste)
        self.menu.add_command(label="전체 선택", command=self.select_all)
        self.menu.add_separator()
        self.menu.add_command(label="글자 크기 늘리기", command=lambda: self.zoom(0.1))
        self.menu.add_command(label="글자 크기 줄이기", command=lambda: self.zoom(-0.1))
        self.menu.add_command(label="글자 크기 초기화", command=lambda: self.zoom(None))
        self.scroll_delta = 0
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
        self.status.configure(text=self.host_name)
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

    def can_run_command(self):
        return bool(self.channel and not self.channel.closed and self.transport and self.transport.is_authenticated())

    def clear_display(self):
        line = self.screen.buffer.get(self.screen.cursor.y)
        self.screen.buffer.clear()
        if line is not None:
            self.screen.buffer[0] = line
        self.screen.cursor.y = 0
        self.screen.dirty.update(range(self.screen.lines))

    def send(self, text):
        if self.channel and text:
            try:
                self.channel.sendall(text.encode("utf-8"))
            except OSError:
                self.fail("연결 종료")

    def key(self, event):
        self.send(self.SPECIAL.get(event.keysym, event.char))
        return "break"

    def zoom(self, step):
        data = self.app.vault.data
        previous = data.get("terminal_font_scale", 1.0)
        # Step from this tab's currently displayed size, even when another tab was resized.
        current = self.scale
        scale = 1.0 if step is None else max(0.6, min(2.5, round(current + step, 1)))
        if scale != current:
            data["terminal_font_scale"] = scale
            try:
                self.app.vault.save()
            except OSError as error:
                data["terminal_font_scale"] = previous
                self.app.error(str(error))
            self.scale = scale
            self.view.configure(font=("Consolas", round(12 * scale)))
        self.view.focus_set()

    def scroll(self, event):
        if not ctypes.windll.user32.GetAsyncKeyState(0xA2) & 0x8000:  # VK_LCONTROL
            self.scroll_delta = 0
            return
        self.scroll_delta += event.delta
        ticks = int(self.scroll_delta / 120)
        if ticks:
            self.scroll_delta -= ticks * 120
            self.zoom(0.1 * ticks)
        return "break"

    def copy(self, _=None):
        self.view.event_generate("<<Copy>>")
        return "break"

    def select_all(self):
        self.view.tag_add("sel", "1.0", "end-1c")

    def context_menu(self, event):
        self.menu.entryconfigure("복사", state="normal" if self.view.tag_ranges("sel") else "disabled")
        self.menu.entryconfigure("붙여넣기", state="normal" if self.channel and not self.channel.closed else "disabled")
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()
        return "break"

    def paste(self, _=None):
        if self.channel:
            try:
                text = self.view.clipboard_get()
            except tk.TclError:
                return "break"
            self.view.focus_set()
            self.send(text)
        return "break"

    def files(self):
        if self.transport and self.transport.is_authenticated():
            self.app.files(self.host, self.transport)

    def fail(self, message):
        if not self.closed.is_set():
            self.status.configure(text=f"{self.host_name} · {message}")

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
        self.pending_item = None
        self.cwd = "."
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
        self.tree.bind("<Button-3>", self.context_menu)
        self.file_menu = tk.Menu(self.window, tearoff=False)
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
            self.cwd = resolved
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

    def context_menu(self, event):
        if self.busy or not self.client:
            return
        path = self.tree.identify_row(event.y)
        if path:
            self.tree.selection_set(path)
        else:
            self.tree.selection_remove(*self.tree.selection())
        destination = path if path and self.tree.set(path, "kind") == "폴더" else self.cwd
        menu = self.file_menu
        menu.delete(0, "end")
        for title, enabled, action in (
            ("복사", bool(path), lambda: self.queue_item(path, False)),
            ("붙여넣기", self.pending_item is not None, lambda: self.paste_item(destination)),
            ("이동", bool(path), lambda: self.queue_item(path, True)),
            ("경로 복사", bool(path), lambda: self.copy_path(path)),
        ):
            menu.add_command(label=title, state="normal" if enabled else "disabled", command=action)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def queue_item(self, path, move):
        self.pending_item = path, move
        action = "이동" if move else "복사"
        self.status.configure(text=f"{action}할 항목 · {path}  |  대상 폴더에서 붙여넣기를 선택하세요.")

    def copy_path(self, path):
        self.window.clipboard_clear()
        self.window.clipboard_append(path)
        self.status.configure(text=f"경로 복사 완료 · {path}")

    def paste_item(self, directory):
        source, move = self.pending_item

        def completed(result):
            folder, _ = result
            if move:
                self.pending_item = None
            self.refresh(folder)

        self.run(lambda: paste_remote(self.client, source, directory, move, lambda: self.closed), completed)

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


def install_notification(uri):
    # Run the installer separately so the original window can keep its sessions.
    window = tk.Tk()
    window.title("Harbor SSH 업데이트")
    window.resizable(False, False)
    ttk.Label(window, text="업데이트를 다운로드하고 검증하는 중…", padding=18).pack()
    meter = ttk.Progressbar(window, mode="indeterminate", length=280)
    meter.pack(padx=18, pady=(0, 18))
    meter.start(14)
    window.protocol("WM_DELETE_WINDOW", lambda: None)
    result = queue.Queue()

    def work():
        try:
            result.put((windows_update.install_from_notification(VERSION, uri), None))
        except Exception as error:
            result.put((None, str(error) or type(error).__name__))

    def complete():
        try:
            version, error = result.get_nowait()
        except queue.Empty:
            window.after(100, complete)
            return
        meter.stop()
        if error:
            messagebox.showerror("업데이트 설치 실패", error, parent=window)
        else:
            messagebox.showinfo("업데이트 설치", f"v{version}을 설치했습니다. Harbor SSH를 다시 실행하면 적용됩니다.",
                                parent=window)
        window.destroy()

    threading.Thread(target=work, daemon=True).start()
    window.after(100, complete)
    window.mainloop()


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--self-test":
        from winrt.windows.data.xml.dom import XmlDocument
        from winrt.windows.ui.notifications import ToastNotification
        from win32com.propsys import propsys

        assert propsys.IID_IPropertyStore
        document = XmlDocument()
        document.load_xml(windows_update.notification_xml(VERSION, "0" * 48))
        assert ToastNotification(document)
        root = tk.Tk()
        root.withdraw()
        screen = pyte.Screen(20, 3)
        pyte.ByteStream(screen).feed(b"Harbor")
        assert screen.display[0].startswith("Harbor")
        root.destroy()
        Path(sys.argv[2]).write_text(VERSION, encoding="utf-8")
        return
    windows_update.set_app_id()
    if len(sys.argv) == 3 and sys.argv[1] == "--install-update":
        install_notification(sys.argv[2])
        return
    if windows_update.launch_installed(VERSION):
        return
    root = tk.Tk()
    try:
        Harbor(root)
        root.mainloop()
    except Exception as error:
        messagebox.showerror("Harbor SSH", str(error))


if __name__ == "__main__":
    main()
