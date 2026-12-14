"""Harbor's native Windows desktop entry point."""
import i18n
from i18n import tr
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
import themes
import server_usage
import dashboard
import command_history as history
import profiles
import protection
import windows_update
from cryptography.fernet import InvalidToken
from keyring.backends.Windows import WinVaultKeyring

from batch_commands import shell_prompt_note, terminal_input
from remote_text import RemoteText
from remote_transfer import paste_remote, local_entries, transfer_item
from snippets import snippet_input
from storage import Vault
from transport import open_sftp, open_ssh_transport, validate_host

ROOT = Path(__file__).resolve().parent
VERSION = (ROOT / "VERSION").read_text().strip()
SERVICE = "Harbor SSH"


def caption_button(parent, *, text, **kwargs):
    button = ttk.Button(parent, text=text, **kwargs)
    button.message = text
    return button


def caption_label(parent, *, text, **kwargs):
    label = ttk.Label(parent, text=text, **kwargs)
    label.message = text
    return label


class CaptionMenu(tk.Menu):
    """Permanent menus keep their callbacks and enabled state during translation."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.captions = {}

    def add_command(self, *, label, **kwargs):
        super().add_command(label=label, **kwargs)
        self.captions[self.index("end")] = label


def translate_widgets(parent):
    for child in parent.winfo_children():
        if hasattr(child, "message"):
            child.configure(text=i18n.current(child.message))
        if isinstance(child, CaptionMenu):
            for index, text in child.captions.items():
                child.entryconfigure(index, label=i18n.current(text))
        translate_widgets(child)


class Harbor:
    def __init__(self, root):
        self.root = root
        self.events = queue.Queue(maxsize=512)
        self.sessions = {}
        self.menus = set()
        self.available_update = None
        self.checking_update = False
        self.manual_update_check = False
        self.installing_update = False
        self.notified_version = None
        self.vault = Vault()
        self.keyring = WinVaultKeyring()
        keyring.set_keyring(self.keyring)
        self.apply_theme(themes.current())
        self.vault.read()
        self.policy = protection.Policy(self.vault)
        self.clip_number = None
        for event in ("<KeyPress>", "<ButtonPress>", "<MouseWheel>"):
            root.bind_all(event, self.policy.touch, add="+")
        root.bind_all("<Map>", self.cover_new, add="+")
        root.after(500, self.protection_tick)
        root.title(f"Harbor SSH {VERSION}")
        root.geometry("1100x720")
        root.state("zoomed")
        root.iconphoto(True, tk.PhotoImage(file=ROOT / "harbor-ssh.png"))
        if self.vault.data is None:
            self.hidden = {}
            self.show_lock_card(initial=True)
            root.wait_window(self.guard)
            if self.vault.data is None:
                return
        header = self.header = ttk.Frame(root, padding=10, style="Panel.TFrame")
        header.pack(fill="x")
        self.build_app_menu(header)
        for name, callback in ((tr("앱 비밀번호"), self.password), (tr("공통 명령 실행"), self.batch_command),
                               (tr("테마"), self.choose_theme)):
            caption_button(header, text=name, command=callback).pack(side="right", padx=4)
        split = self.workspace = ttk.Panedwindow(root, orient="horizontal")
        split.pack(fill="both", expand=True)
        sidebar = self.sidebar = ttk.Notebook(split)
        hosts_tab = ttk.Frame(sidebar)
        sidebar.add(hosts_tab, text=tr("호스트"))
        snippets_tab = ttk.Frame(sidebar)
        sidebar.add(snippets_tab, text=tr("스니펫"))
        self.snippets = tk.Listbox(snippets_tab, width=29, exportselection=False)
        self.snippets.pack(fill="both", expand=True)
        self.snippets.bind("<ButtonRelease-1>", self.use_snippet)
        self.snippets.bind("<Return>", self.use_snippet)
        actions = ttk.Frame(snippets_tab, padding=4)
        actions.pack(fill="x")
        for name, callback in ((tr("추가"), self.edit_snippet), (tr("편집"), lambda: self.edit_snippet(self.selected_snippet())),
                               (tr("삭제"), self.delete_snippet)):
            caption_button(actions, text=name, command=callback, width=7).pack(side="left", expand=True)
        search = ttk.Frame(hosts_tab, padding=(8, 10))
        search.pack(fill="x")
        self.query = tk.StringVar(root)
        caption_label(search, text=tr("검색")).pack(side="left", padx=5)
        self.quick = ttk.Entry(search, textvariable=self.query, width=14)
        self.quick.bind("<Return>", self.quick_enter)
        caption_button(header, text=tr("빠른 접속"), command=self.quick_focus).pack(side="right", padx=4)
        root.bind("<Control-k>", self.quick_focus)
        self.quick.pack(side="left", fill="x", expand=True, padx=4)
        caption_button(search, text=tr("그룹 관리"), command=self.manage_groups).pack(side="right")
        actions = ttk.Frame(hosts_tab, padding=(8, 10))
        actions.pack(side="bottom", fill="x")
        caption_button(actions, text=tr("+ 호스트 추가"), command=self.edit, style="Primary.TButton").pack(fill="x", pady=5)
        for commands in (((tr("편집"), lambda: self.edit(self.selected())), (tr("삭제"), self.delete)),
                         (("SSH", self.ssh), ("SFTP", self.files), ("★", self.toggle_favorite), (tr("복제"), self.duplicate))):
            row = ttk.Frame(actions)
            row.pack(fill="x", pady=3)
            for title, action in commands:
                caption_button(row, text=title, command=action).pack(side="left", fill="x", expand=True, padx=2)
        self.hosts = ttk.Treeview(hosts_tab, selectmode="browse", show="tree")
        self.hosts.tag_configure("group", foreground=self.theme.muted, font=("Malgun Gothic", 10, "bold"))
        self.query.trace_add("write", lambda *_: self.refresh())
        self.hosts.column("#0", width=330)
        self.hosts.bind("<Double-1>", self.open_host_row)
        self.hosts.bind("<Button-3>", self.host_context_menu)
        self.host_menu = self.register_menu(tk.Menu(self.hosts, tearoff=False))
        self.hosts.pack(fill="both", expand=True)
        split.add(sidebar, weight=0)
        self.tabs = ttk.Notebook(split)
        self.drag_page = None
        self.tabs.bind("<Button-3>", self.tab_menu)
        self.tabs.bind("<Button-1>", self.drag_start)
        self.tabs.bind("<B1-Motion>", self.drag_move)
        self.tabs.bind("<<NotebookTabChanged>>", self.focus_tab)
        split.add(self.tabs, weight=1)
        self.home_page()
        self.apply_theme(self.theme)
        self.refresh()
        self.refresh_snippets()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(50, self.poll)
        root.after_idle(self.periodic_update)

    def quick_focus(self, event=None):
        if self.policy.locked:
            return "break"
        self.sidebar.select(0)
        self.quick.focus_set()
        self.quick.select_range(0, "end")
        return "break"

    def quick_enter(self, event):
        if self.query.get().strip() and self.host_rows:
            self.hosts.selection_set(next(iter(self.host_rows)))
            self.ssh()

    def tab_at(self, event):
        try:
            index = self.tabs.index(f"@{event.x},{event.y}")
            return self.tabs.nametowidget(self.tabs.tabs()[index]) if index else None
        except tk.TclError:
            return None

    def drag_start(self, event):
        self.drag_page = self.tab_at(event)

    def drag_move(self, event):
        target = self.tab_at(event)
        if target and self.drag_page in self.sessions and self.drag_page != target:
            self.tabs.insert(self.tabs.index(target), self.drag_page)

    def tab_menu(self, event):
        session = self.sessions.get(self.tab_at(event))
        if not session:
            return
        def duplicate(reconnect=False):
            secret = self.secret(session.host)
            if secret is not None:
                if reconnect:
                    session.close()
                Terminal(self, session.host, secret)
        def others():
            for other in list(self.sessions.values()):
                if other != session:
                    other.close()
        menu = self.register_menu(tk.Menu(self.tabs, tearoff=False))
        for title, fn in [(tr("복제"), duplicate), (tr("재접속"), lambda: duplicate(True)),
                          (tr("다른 탭 닫기"), others), (tr("닫기"), session.close)]:
            menu.add_command(label=title, command=fn)
        if hasattr(self, "last_tab_menu"):
            self.last_tab_menu.destroy()
        self.last_tab_menu = menu
        menu.tk_popup(event.x_root, event.y_root)

    def focus_tab(self, event):
        page = self.tabs.select()
        session = self.sessions.get(self.tabs.nametowidget(page)) if page else None
        if session:
            self.root.after_idle(session.focus_if_selected)

    def apply_theme(self, t):
        self.theme = t
        style = ttk.Style(self.root)
        if style.theme_use() != "clam":
            style.theme_use("clam")
        self.root.configure(background=t.page)
        for option, color in (("background", t.page), ("foreground", t.ink), ("selectBackground", t.tint),
                              ("selectForeground", t.accent), ("insertBackground", t.ink),
                              ("Text.background", t.panel), ("Listbox.background", t.panel)):
            self.root.option_add("*" + option, color)
        style.configure(".", font=("Malgun Gothic", 10), foreground=t.ink, background=t.page,
                        bordercolor=t.line, lightcolor=t.panel, darkcolor=t.line, focuscolor=t.accent,
                        fieldbackground=t.panel, selectbackground=t.tint, selectforeground=t.accent,
                        insertcolor=t.ink, arrowcolor=t.muted, troughcolor=t.page)
        style.configure("Panel.TFrame", background=t.panel)
        style.configure("Title.TLabel", background=t.panel, font=("Malgun Gothic", 16, "bold"))
        style.configure("Detail.TLabel", background=t.panel, foreground=t.muted)
        style.configure("TButton", padding=(11, 6), width=0, background=t.panel, relief="flat")
        style.map("TButton", background=[("active", t.tint)], foreground=[("disabled", t.muted), ("active", t.accent)])
        style.configure("Primary.TButton", background=t.accent, foreground=t.page if t.dark else "#ffffff",
                        bordercolor=t.accent, lightcolor=t.accent, darkcolor=t.accent)
        style.map("Primary.TButton", background=[("active", t.hover)],
                  foreground=[("active", t.page if t.dark else "#ffffff")])
        style.configure("TMenubutton", font=("Segoe UI", 12, "bold"), foreground=t.accent,
                        background=t.panel, arrowcolor=t.accent, padding=6, relief="flat")
        style.map("TMenubutton", background=[("active", t.tint)])
        style.configure("TNotebook", borderwidth=0, tabmargins=(0, 6, 0, 0))
        style.configure("TNotebook.Tab", padding=(15, 7))
        style.map("TNotebook.Tab", background=[("selected", t.panel), ("!selected", t.page)],
                  foreground=[("selected", t.accent), ("!selected", t.muted)])
        style.configure("Treeview", rowheight=34, background=t.panel, fieldbackground=t.panel)
        style.map("Treeview", background=[("selected", t.tint)], foreground=[("selected", t.accent)])
        style.configure("TEntry", padding=6)
        style.map("TCombobox", fieldbackground=[("readonly", t.panel)], foreground=[("readonly", t.ink)])
        if hasattr(self, "scene"):
            self.snippets.configure(bg=t.panel, fg=t.ink, selectbackground=t.tint, selectforeground=t.accent)
            for menu in self.menus:
                self.style_menu(menu)
            for window in self.root.winfo_children():
                if isinstance(window, tk.Toplevel):
                    window.configure(bg=t.page)
            self.hosts.tag_configure("group", foreground=t.muted, font=("Malgun Gothic", 10, "bold"))
            self.draw_scene()
            for session in self.sessions.values():
                if session.dashboard.popup:
                    session.dashboard.popup.refresh()
                session.view.configure(bg=t.page if t.dark else t.panel, fg=t.ink, insertbackground=t.ink,
                                       selectbackground=t.tint, selectforeground=t.accent)

    def register_menu(self, menu):
        self.menus.add(menu)
        menu.bind("<Destroy>", lambda _: self.menus.discard(menu))
        self.style_menu(menu)
        return menu

    def style_menu(self, menu):
        t = self.theme
        menu.configure(background=t.panel, foreground=t.ink, activebackground=t.tint,
                       activeforeground=t.accent, disabledforeground=t.muted,
                       selectcolor=t.accent, borderwidth=1, relief="solid",
                       font=("Malgun Gothic", 10))

    def choose_language(self):
        dialog = tk.Toplevel(self.root)
        dialog.title(i18n.title())
        dialog.transient(self.root)
        dialog.grab_set()
        panel = ttk.Frame(dialog, padding=16)
        panel.pack()

        def select(code):
            try:
                i18n.save(code)
            except OSError:
                messagebox.showerror(i18n.title(), tr("언어 설정을 저장하지 못했습니다."), parent=dialog)
                return
            dialog.destroy()
            self.translate()

        for code, name in i18n.LANGUAGES.items():
            style = "Primary.TButton" if code == i18n.LANGUAGE else "TButton"
            caption_button(panel, text=name, width=24, style=style,
                       command=lambda key=code: select(key)).pack(pady=3)
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    def translate(self):
        translate_widgets(self.root)
        self.sidebar.tab(0, text=tr("호스트"))
        self.sidebar.tab(1, text=tr("스니펫"))
        self.tabs.tab(0, text=tr("홈"))
        self.app_menu.entryconfigure(0, label=i18n.title())
        if self.installing_update:
            self.app_menu.entryconfigure(self.install_index, label=tr("업데이트 설치 중…"))
        if self.ungrouped:
            self.hosts.item(self.ungrouped, text=tr("그룹 없음"))
        self.refresh_home()
        for terminal in self.sessions.values():
            terminal.translate_status()
            if terminal.dashboard.popup:
                terminal.dashboard.popup.refresh()
        for window in self.root.winfo_children():
            if hasattr(window, "file_browser"):
                window.file_browser.translate()

    def choose_theme(self):
        dialog = tk.Toplevel(self.root)
        dialog.title(tr("테마 선택"))
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)
        selected = tk.StringVar(dialog, next(k for k, v in themes.THEMES.items() if v == self.theme))

        def select(key):
            try:
                self.apply_theme(themes.save(key))
                dialog.configure(bg=self.theme.page)
                selected.set(key)
            except OSError as error:
                selected.set(next(k for k, v in themes.THEMES.items() if v == self.theme))
                self.error(str(error))

        for key, theme in themes.THEMES.items():
            row = ttk.Frame(dialog, padding=(18, 8))
            row.pack(fill="x")
            swatch = tk.Canvas(row, width=66, height=22, highlightthickness=0)
            swatch.pack(side="left", padx=(0, 12))
            for i, color in enumerate((theme.page, theme.tint, theme.accent)):
                swatch.create_rectangle(i*22, 0, (i+1)*22, 22, fill=color, width=0)
            swatch.bind("<Button-1>", lambda _, k=key: select(k))
            ttk.Radiobutton(row, text=i18n.current(theme.name), variable=selected, value=key,
                            command=lambda k=key: select(k), width=16).pack(side="left")
        caption_button(dialog, text=tr("닫기"), command=dialog.destroy).pack(pady=10)
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    def export_profiles(self):
        if not self.vault.data["hosts"]:
            self.error(tr("내보낼 호스트가 없습니다."))
            return
        dialog = tk.Toplevel(self.root)
        dialog.title(profiles.export_text())
        dialog.transient(self.root)
        dialog.grab_set()
        form = ttk.Frame(dialog, padding=18)
        form.pack()
        ttk.Label(form, text=profiles.help_text()).grid(row=0, column=0, columnspan=2, pady=(0, 14), sticky="w")
        fields = []
        for row, title in enumerate((tr("암호 (8자 이상)"), tr("암호 확인")), 1):
            ttk.Label(form, text=title).grid(row=row, column=0, sticky="w")
            field = ttk.Entry(form, show="*", width=32)
            field.grid(row=row, column=1, padx=(12, 0), pady=5)
            fields.append(field)
        include = tk.BooleanVar(dialog)
        ttk.Checkbutton(form, text=profiles.include_text(), variable=include).grid(row=3, column=0, columnspan=2,
                                                                           sticky="w", pady=10)

        def save():
            password, repeat = [field.get() for field in fields]
            try:
                profiles.validate_password(password, repeat)
                path = filedialog.asksaveasfilename(parent=dialog, title=profiles.export_text(), initialfile="Harbor.harbor",
                                                    defaultextension=".harbor", filetypes=[("Harbor", "*.harbor")])
                if not path:
                    return
                lookup = (lambda uid: keyring.get_password(SERVICE, uid)) if include.get() else None
                count = profiles.export_file(self.vault, path, password, repeat, lookup)
            except (OSError, ValueError, keyring.errors.KeyringError) as error:
                messagebox.showerror(tr("내보내기 실패"), str(error), parent=dialog)
                return
            dialog.destroy()
            messagebox.showinfo(profiles.export_text(), tr("호스트 {0}개를 암호화하여 저장했습니다.", count), parent=self.root)

        actions = ttk.Frame(form)
        actions.grid(row=4, column=0, columnspan=2, sticky="e")
        caption_button(actions, text=tr("취소"), command=dialog.destroy).pack(side="left", padx=8)
        caption_button(actions, text=tr("내보내기"), command=save, style="Primary.TButton").pack(side="left")
        dialog.bind("<Return>", lambda _: save())
        dialog.bind("<Escape>", lambda _: dialog.destroy())
        fields[0].focus_set()

    def import_profiles(self):
        path = filedialog.askopenfilename(parent=self.root, title=profiles.import_text(), filetypes=[("Harbor", "*.harbor")])
        if not path:
            return
        password = simpledialog.askstring(profiles.import_text(), tr("내보내기 암호"), parent=self.root, show="*")
        if password is None:
            return
        try:
            groups, additions, prompt = profiles.import_plan(self.vault, profiles.read_file(path, password))
            if not additions:
                messagebox.showinfo(profiles.import_text(), tr("모든 호스트가 이미 등록되어 있습니다."), parent=self.root)
                return
            if messagebox.askokcancel(profiles.import_text(), prompt, parent=self.root):
                profiles.merge(self.vault, groups, additions,
                               lambda uid, pw: keyring.set_password(SERVICE, uid, pw),
                               lambda uid: keyring.delete_password(SERVICE, uid))
                self.sidebar.select(0)
                self.query.set("")
        except (OSError, ValueError, keyring.errors.KeyringError) as error:
            self.error(str(error))

    def draw_scene(self):
        self.scene.configure(bg=self.theme.panel)
        self.scene.delete("all")
        for kind, color, points in themes.harbor_scene(self.theme):
            if kind == "oval":
                self.scene.create_oval(*points, fill=color, width=0)
            elif kind == "poly":
                self.scene.create_polygon(*points, fill=color, width=0)
            else:
                self.scene.create_line(*points, fill=color, width=2, capstyle="round")

    def home_page(self):
        page = ttk.Frame(self.tabs, style="Panel.TFrame")
        self.tabs.add(page, text=tr("홈"))
        center = ttk.Frame(page, style="Panel.TFrame")
        center.place(relx=0.5, rely=0.5, anchor="center")
        self.scene = tk.Canvas(center, width=320, height=156, highlightthickness=0)
        self.scene.pack(pady=(0, 24))
        self.home_title = ttk.Label(center, style="Title.TLabel", wraplength=450, justify="center")
        self.home_title.pack()
        self.home_detail = ttk.Label(center, style="Detail.TLabel", wraplength=450, justify="center")
        self.home_detail.pack(pady=(10, 22))
        actions = ttk.Frame(center, style="Panel.TFrame")
        actions.pack()
        self.home_primary = ttk.Button(actions, style="Primary.TButton",
                                       command=lambda: self.ssh() if self.selected() else self.edit())
        self.home_primary.pack(side="left", padx=5)
        self.home_secondary = ttk.Button(actions, command=lambda: self.files() if self.selected() else self.import_profiles())
        self.home_secondary.pack(side="left", padx=5)
        self.hosts.bind("<<TreeviewSelect>>", self.refresh_home)

    def refresh_home(self, *_):
        host = self.selected()
        title, detail = themes.home_text(host, self.vault.data["hosts"])
        self.home_title.configure(text=title)
        self.home_detail.configure(text=detail)
        self.home_primary.configure(text=tr("SSH 연결") if host else tr("호스트 추가"))
        self.home_secondary.configure(text=tr("SFTP 열기") if host else tr("접속 정보 가져오기"))

    def protection_settings(self):
        dialog = tk.Toplevel(self.root)
        dialog.title(tr("자동 잠금 및 클립보드"))
        dialog.transient(self.root)
        dialog.grab_set()
        panel = ttk.Frame(dialog, padding=18)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text=protection.instructions()).grid(columnspan=2, pady=8)
        controls = []
        for i, (caption, options) in enumerate(((tr("미사용 잠금 (분)"), protection.IDLE),
                                                (tr("클립보드 삭제 (초)"), protection.CLIP))):
            ttk.Label(panel, text=caption).grid(row=i+1, column=0, sticky="w")
            control = ttk.Combobox(panel, values=options, state="readonly", width=8)
            control.set(self.policy.settings()[i])
            control.grid(row=i+1, column=1, pady=5)
            controls.append(control)
        def save():
            minutes, seconds = (int(c.get()) for c in controls)
            try:
                self.policy.configure(minutes, seconds)
            except OSError as exc:
                self.error(str(exc))
                return
            dialog.destroy()
            if minutes and not self.vault.cipher:
                self.password()
        ttk.Button(panel, text=tr("확인"), command=save).grid(columnspan=2, pady=8)

    def trusted_servers(self):
        title = tr("서버 신뢰 관리")
        try:
            rows = protection.trusted()
        except OSError as exc:
            self.error(str(exc))
            return
        if not rows:
            messagebox.showinfo(title, tr("등록된 서버 키가 없습니다."), parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title(title)
        dialog.transient(self.root)
        dialog.grab_set()
        items = tk.Listbox(dialog, width=105, height=10, exportselection=False)
        items.pack(fill="both", expand=True, padx=12, pady=12)
        scroll = ttk.Scrollbar(dialog, orient="horizontal", command=items.xview)
        scroll.pack(fill="x")
        items.configure(xscrollcommand=scroll.set)
        for name, _ in rows:
            items.insert("end", name)
        def remove():
            if items.curselection():
                name, line = rows[items.curselection()[0]]
                if messagebox.askyesno(title, protection.revoke_text(name), parent=dialog):
                    try:
                        protection.forget(line)
                        dialog.destroy()
                    except OSError as exc:
                        self.error(str(exc))
        ttk.Button(dialog, text=tr("신뢰 해제"), command=remove).pack(pady=8)

    def clipboard_guard(self, clear=False):
        if os.name != "nt":
            return
        user = ctypes.windll.user32
        number = user.GetClipboardSequenceNumber()
        if self.clip_number != number:
            self.clip_number = number
            self.policy.expiry = None
            pid = ctypes.c_ulong()
            user.GetClipboardOwner.restype = ctypes.c_void_p
            owner = user.GetClipboardOwner()
            if owner:
                user.GetWindowThreadProcessId(ctypes.c_void_p(owner), ctypes.byref(pid))
                if pid.value == os.getpid():
                    self.policy.copied()
        if self.policy.expiry and (clear or self.policy.expired()) and user.OpenClipboard(None):
            try:
                if user.GetClipboardSequenceNumber() == number and user.EmptyClipboard():
                    self.policy.expiry = None
            finally:
                user.CloseClipboard()

    def protection_tick(self):
        self.clipboard_guard(self.policy.locked)
        if self.policy.due():
            self.screen_lock()
        self.root.after(500, self.protection_tick)

    def cover_new(self, event):
        win = event.widget
        if self.policy.locked and isinstance(win, tk.Toplevel):
            self.hidden.setdefault(win, win.state())
            win.withdraw()

    def screen_lock(self):
        if self.policy.locked:
            return
        if not self.vault.cipher:
            self.password()
            if not self.vault.cipher:
                return
        self.clipboard_guard(True)
        self.hidden = {}
        self.previous_grab = self.root.grab_current()
        def hide(window):
            for child in window.winfo_children():
                hide(child)
            if isinstance(window, tk.Toplevel) and window.state() != "withdrawn":
                self.hidden[window] = window.state()
                window.withdraw()
        self.previous_focus = self.root.focus_get()
        if self.previous_grab:
            self.previous_grab.grab_release()
        hide(self.root)
        self.header.pack_forget()
        self.workspace.pack_forget()
        self.show_lock_card()

    def show_lock_card(self, initial=False):
        self.policy.locked = True
        t = self.theme
        guard = self.guard = ttk.Frame(self.root)
        guard.pack(fill="both", expand=True)
        card = tk.Frame(guard, bg=t.panel, padx=30, pady=28, highlightbackground=t.line,
                        highlightthickness=1)
        card.place(relx=0.5, rely=0.5, anchor="center")
        def caption(value, size, color, bold=False):
            label = tk.Label(card, text=value, bg=t.panel, fg=color, anchor="w",
                             font=("Malgun Gothic", size, "bold" if bold else "normal"))
            label.pack(fill="x")
            return label
        caption("HARBOR / SSH", 10, t.accent, True)
        caption(tr("작업공간 잠금 해제"), 17, t.ink, True).pack_configure(pady=(6,20))
        caption(tr("앱 비밀번호"), 10, t.muted)
        entry = ttk.Entry(card, show="●", width=35)
        entry.pack(fill="x", pady=(6,14))
        def unlock(event=None):
            try:
                if initial:
                    self.vault.read(entry.get())
                elif not self.vault.verify(entry.get()):
                    raise InvalidToken
            except (InvalidToken, OSError, ValueError) as exc:
                entry.delete(0, "end")
                error.configure(text=tr("비밀번호가 일치하지 않습니다.") if isinstance(exc, InvalidToken) else str(exc))
                entry.focus_set()
                return
            entry.delete(0, "end")
            self.policy.touch()
            self.policy.locked = False
            guard.destroy()
            self.guard = None
            if initial:
                return
            self.header.pack(fill="x")
            self.workspace.pack(fill="both", expand=True)
            for window, state in reversed(list(self.hidden.items())):
                if window.winfo_exists():
                    window.state(state)
            self.hidden.clear()
            if self.previous_grab and self.previous_grab.winfo_exists():
                self.previous_grab.grab_set()
            if self.previous_focus and self.previous_focus.winfo_exists():
                self.root.after_idle(self.previous_focus.focus_set)
        ttk.Button(card, text=tr("잠금 해제"), style="Primary.TButton", command=unlock).pack(fill="x")
        error = caption("", 10, t.muted)
        error.configure(wraplength=320)
        entry.bind("<Return>", unlock)
        self.root.after_idle(entry.focus_set)

    def privacy(self):
        window = tk.Toplevel(self.root)
        window.title(tr("개인정보 처리방침"))
        from tkinter.scrolledtext import ScrolledText
        view = ScrolledText(window, wrap="word", width=74, height=27, padx=16, pady=14,
                            font=("Malgun Gothic", 10), bg=self.theme.panel, fg=self.theme.ink)
        view.pack(fill="both", expand=True)
        view.insert("1.0", i18n.privacy_text())
        view.configure(state="disabled")
        window.bind("<Escape>", lambda _: window.destroy())

    def build_app_menu(self, parent):
        trigger = ttk.Menubutton(parent, text="HARBOR / SSH")
        menu = self.app_menu = self.register_menu(CaptionMenu(trigger, tearoff=False))
        menu.add_command(label=i18n.title(), command=self.choose_language)
        menu.add_command(label=tr("매뉴얼"), command=lambda: webbrowser.open(i18n.manual_url()))
        menu.add_command(label=tr("테마 선택"), command=self.choose_theme)
        menu.add_command(label=tr("자동 잠금 및 클립보드"), command=self.protection_settings)
        menu.add_command(label=tr("서버 신뢰 관리"), command=self.trusted_servers)
        menu.add_command(label=tr("잠금"), command=self.screen_lock)
        menu.add_command(label=profiles.export_text(), command=self.export_profiles)
        menu.add_command(label=profiles.import_text(), command=self.import_profiles)
        menu.add_separator()
        menu.add_command(label=tr("업데이트 확인"), command=lambda: self.check_updates(manual=True))
        menu.add_command(label=tr("업데이트 설치"), state="disabled", command=self.install_update)
        self.install_index = menu.index("end")
        menu.add_command(label=tr("개인정보 처리방침"), command=self.privacy)
        menu.add_command(label=tr("GitHub 저장소 열기"), command=lambda: webbrowser.open(updater.REPOSITORY))
        menu.add_command(label=tr("릴리스 보기"), command=lambda: webbrowser.open(updater.RELEASES))
        menu.add_command(label=tr("Harbor SSH 정보"), command=lambda: messagebox.showinfo(
            "Harbor SSH", tr("버전 v{0}", VERSION), parent=self.root))
        menu.add_separator()
        menu.add_command(label=tr("종료"), command=self.close)
        trigger.configure(menu=menu)
        trigger.pack(side="left", padx=(0, 10))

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
                self.error(tr("업데이트 확인 실패 · {0}", error))
            return
        self.available_update = update
        self.app_menu.entryconfigure(self.install_index, state="normal" if update and not self.installing_update else "disabled")
        if update is None:
            if manual:
                installed = windows_update.installed_version()
                if installed and updater.version_number(installed) > updater.version_number(VERSION):
                    text = tr("v{0}을 설치했습니다. Harbor SSH를 다시 실행하면 적용됩니다.", installed)
                else:
                    text = tr("설치할 새 안정 버전이 없습니다. 현재 버전은 v{0}입니다.", VERSION)
                messagebox.showinfo(tr("업데이트 확인"), text, parent=self.root)
            return
        if self.notified_version != update.version and getattr(sys, "frozen", False):
            try:
                windows_update.notify(update, windows_update.current_executable())
            except Exception:
                # The in-app install action remains available if Windows disables notifications.
                pass
            else:
                self.notified_version = update.version
        if manual and messagebox.askokcancel(tr("Harbor SSH 업데이트"), tr("v{0}으로 업데이트하시겠습니까?", update.version),
                                             parent=self.root):
            self.install_update()

    def install_update(self):
        if not self.available_update or self.installing_update:
            return
        self.installing_update = True
        self.app_menu.entryconfigure(self.install_index, state="disabled", label=tr("업데이트 설치 중…"))
        update = self.available_update

        def finish(version, error=None):
            self.installing_update = False
            if not error:
                self.available_update = None
            self.app_menu.entryconfigure(self.install_index, state="normal" if self.available_update else "disabled",
                                         label=tr("업데이트 설치"))
            if error:
                self.error(tr("업데이트 설치 실패 · {0}", error))
            else:
                messagebox.showinfo(tr("업데이트 설치"), tr("v{0}을 설치했습니다. 다시 실행하면 적용됩니다.", version),
                                    parent=self.root)

        self.task(lambda: windows_update.install(update), finish, lambda error: finish(None, error))

    def poll(self):
        for _ in range(128):
            if self.policy.locked or self.events.empty():
                break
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
            tr("서버 키 확인"), fingerprint + tr("\n관리자에게 확인한 지문과 일치하면 승인하세요."), parent=self.root)))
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
        menu.add_command(label=tr("호스트 추가"), command=self.edit)
        if host:
            favorite = tr("즐겨찾기 해제") if host.get("favorite") else tr("즐겨찾기 추가")
            for title, action in (
                (tr("호스트 편집"), lambda: self.edit(host)), (tr("삭제"), self.delete),
                ("SSH", self.ssh), ("SFTP", self.files), (favorite, self.toggle_favorite), (tr("복제"), self.duplicate),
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
            clone = dict(host, id=uuid4().hex, name=host["name"] + tr(" (복사본)"))
            clone.pop("credential_id", None)
            self.replace_hosts(self.vault.data["hosts"] + [clone])

    def refresh(self):
        selected = self.selected() if hasattr(self, "host_rows") else None
        self.host_rows = {}
        self.hosts.delete(*self.hosts.get_children())
        query = self.query.get().strip().casefold()
        hosts = [host for host in self.vault.data["hosts"] if query in
                 " ".join(host.get(k, "") for k in ("name", "address", "user", "group")).casefold()]
        hosts.sort(key=lambda item: (not item.get("favorite"), item["name"].casefold()))
        visible = {host.get("group", "") for host in hosts}
        groups = {group: self.hosts.insert("", "end", text=group or tr("그룹 없음"), open=True, tags=("group",))
                  for group in self.vault.group_names() + [""] if group in visible or (group and not query)}
        self.ungrouped = groups.get("")
        for host in hosts:
            star = "★  " if host.get("favorite") else ""
            row = self.hosts.insert(groups[host.get("group", "")], "end",
                                    text=f'{star}{host["name"]}  ·  {host["user"]}@{host["address"]}')
            self.host_rows[row] = host
            if selected and host["id"] == selected["id"]:
                self.hosts.selection_set(row)
        self.refresh_home()

    def manage_groups(self):
        dialog = tk.Toplevel(self.root)
        dialog.title(tr("그룹 관리"))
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
                if not messagebox.askyesno(tr("그룹 삭제"), tr("{0} 그룹의 호스트를 ‘그룹 없음’으로 옮깁니다.", original), parent=dialog):
                    return
            else:
                title = tr("그룹 추가") if operation == "add" else tr("그룹 이름 변경")
                name = simpledialog.askstring(title, tr("그룹 이름"), initialvalue=original or "", parent=dialog)
                if name is None:
                    return
            try:
                self.vault.change_group(original, name)
            except (ValueError, OSError) as error:
                messagebox.showerror(tr("그룹 저장 실패"), str(error), parent=dialog)
                return
            self.refresh()
            refresh()

        for title, action in ((tr("추가"), "add"), (tr("이름 변경"), "rename"), (tr("삭제"), "delete")):
            caption_button(actions, text=title, command=lambda op=action: change(op)).pack(side="left", padx=4)
        caption_button(actions, text=tr("닫기"), command=dialog.destroy).pack(side="right", padx=4)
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

    def edit_snippet(self, previous=None, preset=""):
        dialog = tk.Toplevel(self.root)
        dialog.title(tr("명령 스니펫"))
        dialog.transient(self.root)
        dialog.grab_set()
        name = ttk.Entry(dialog, width=52)
        name.pack(fill="x", padx=12, pady=8)
        command = tk.Text(dialog, width=52, height=8)
        command.pack(fill="both", expand=True, padx=12)
        if previous:
            name.insert(0, previous["name"])
            command.insert("1.0", previous["command"])
        elif preset:
            command.insert("1.0", preset)

        def save():
            title = name.get().strip()
            script = command.get("1.0", "end-1c").strip()
            if not title or not script or any(ord(char) < 32 and char not in "\n\t" for char in script):
                messagebox.showerror(tr("스니펫 설정"), tr("이름과 명령을 입력하세요."), parent=dialog)
                return
            item = {"id": previous["id"] if previous else uuid4().hex, "name": title, "command": script}
            if self.change_snippets(previous, item):
                dialog.destroy()

        caption_button(dialog, text=tr("저장"), command=save).pack(pady=8)
        name.focus_set()

    def delete_snippet(self):
        item = self.selected_snippet()
        if item and messagebox.askyesno(tr("스니펫 삭제"), item["name"], parent=self.root):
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
        dialog.title(tr("호스트 설정"))
        dialog.transient(self.root)
        dialog.grab_set()
        values = {}
        fields = (
            ("name", tr("이름"), ""), ("address", tr("서버 주소"), ""), ("port", tr("포트"), 22),
            ("user", tr("사용자 ID"), ""), ("auth", tr("인증"), "password"), ("key", tr("개인 키 파일"), ""),
            ("password", tr("새 비밀번호 (입력 시 저장)"), ""), ("group", tr("그룹 (빈 값은 그룹 없음)"), ""),
        )
        for row, (field, caption, default) in enumerate(fields):
            ttk.Label(dialog, text=caption).grid(row=row, column=0, padx=12, pady=7, sticky="w")
            value = values[field] = tk.StringVar(dialog, old.get(field, default))
            if field == "auth":
                auth = widget = ttk.Combobox(dialog, values=(tr("ID / 비밀번호"), tr("개인 키 파일")), state="readonly")
                auth.current(1 if value.get() == "key" else 0)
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
                caption_button(dialog, text=tr("찾기"), command=browse).grid(row=row, column=2, padx=8)
        forget = tk.BooleanVar(dialog)
        if old.get("credential_id"):
            ttk.Checkbutton(dialog, text=tr("저장된 비밀번호 삭제"), variable=forget).grid(row=8, column=1, sticky="w")

        def save():
            data = {field: value.get().strip() for field, value in values.items() if field != "password"}
            data["auth"] = ("password", "key")[auth.current()]
            password = values["password"].get()
            try:
                data["port"] = int(data["port"])
                if not (validate_host(data["address"]) and re.fullmatch(r"[^\s\x00-\x1f\x7f]+", data["user"])
                        and 1 <= data["port"] <= 65535):
                    raise ValueError(tr("서버 주소, 포트, 사용자 ID를 확인하세요."))
                if data["auth"] == "key" and not Path(data["key"]).is_file():
                    raise ValueError(tr("개인 키 파일을 선택하세요."))
                if password and (forget.get() or data["auth"] != "password"):
                    raise ValueError(tr("비밀번호 저장 설정을 확인하세요."))
            except (OSError, ValueError) as error:
                messagebox.showerror(tr("호스트 설정"), str(error), parent=dialog)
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

        caption_button(dialog, text=tr("저장"), command=save).grid(row=9, column=1, pady=12, sticky="e")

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
        if host and messagebox.askyesno(tr("호스트 삭제"), host["name"], parent=self.root):
            if self.replace_hosts([item for item in self.vault.data["hosts"] if item["id"] != host["id"]]):
                self.erase_credential(host.get("credential_id"))

    def password(self):
        if self.vault.cipher:
            current = simpledialog.askstring(tr("앱 비밀번호"), tr("현재 비밀번호"), show="*", parent=self.root)
            if current is None:
                return
            if not self.vault.verify(current):
                self.error(tr("비밀번호가 일치하지 않습니다."))
                return
        title = tr("앱 비밀번호 변경 · 두 새 항목을 비우면 해제") if self.vault.cipher else tr("앱 비밀번호")
        first = simpledialog.askstring(title, tr("새 비밀번호 (8자 이상)"), show="*", parent=self.root)
        if first is None:
            return
        second = simpledialog.askstring(tr("앱 비밀번호"), tr("새 비밀번호 확인"), show="*", parent=self.root)
        if first == second == "" and self.vault.cipher:
            if not messagebox.askyesno(tr("앱 비밀번호 해제"), tr("저장된 호스트와 스니펫의 암호화를 해제합니다."), parent=self.root):
                return
        elif first != second or len(first) < 8:
            self.error(tr("비밀번호를 확인하세요."))
            return
        try:
            self.vault.change_password(first)
        except OSError as error:
            self.error(str(error))

    def secret(self, host):
        if not protection.check_key(host, lambda title, msg: messagebox.askyesno(title, msg, parent=self.root),
                                    self.error):
            return None
        if host["auth"] == "key" and not Path(host["key"]).is_file():
            self.error(tr("호스트 편집에서 개인 키를 선택하세요."))
            return None
        identifier = host.get("credential_id")
        if host["auth"] == "password" and identifier:
            try:
                saved = keyring.get_password(SERVICE, identifier)
                if saved is not None:
                    return saved
            except keyring.errors.KeyringError as error:
                self.error(str(error))
        prompt = tr("서버 비밀번호") if host["auth"] == "password" else tr("개인 키 암호 (없으면 비워두기)")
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
            messagebox.showinfo(tr("공통 명령 실행"), tr("연결된 SSH 터미널이 없습니다."), parent=self.root)
            return
        command = simpledialog.askstring(tr("공통 명령 실행"), shell_prompt_note(), parent=self.root)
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
            self.error(tr("대상 SSH 연결이 종료되었습니다."))
            return
        for terminal in targets:
            terminal.log.record(command)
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
        if self.policy.locked and (self.sessions or any(hasattr(w, "file_browser") for w in self.hidden)):
            if not messagebox.askyesno(
                    tr("Harbor SSH 종료"), tr("연결을 종료하고 앱을 닫을까요? 저장하지 않은 변경 사항은 사라집니다."),
                    parent=self.root, default=messagebox.NO):
                return
        self.clipboard_guard(True)
        for terminal in list(self.sessions.values()):
            terminal.close()
        self.root.destroy()


class DashboardWindow:
    def __init__(self, session):
        self.app, self.data = session.app, session.dashboard
        self.data.popup = self
        self.window = tk.Toplevel(self.app.root)
        win = self.window
        win.geometry(f"{min(1120, win.winfo_screenwidth()-60)}x{min(952,win.winfo_screenheight()-110)}")
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _: self.close())
        header = ttk.Frame(win, padding=10)
        header.pack(fill="x")
        self.heading = ttk.Label(header, font=("Malgun Gothic", 12, "bold"))
        self.heading.pack(side="left", expand=True, anchor="w")
        self.buttons = []
        for name, action in self.data.controls():
            btn = ttk.Button(header, text=name, command=lambda a=action: self.data.select(a))
            btn.pack(side="left", padx=3)
            self.buttons.append(btn)
        self.canvas = tk.Canvas(win, highlightthickness=0)
        for axis, side, fill in (("x","bottom","x"), ("y","right","y")):
            scroll = ttk.Scrollbar(win, orient="horizontal" if axis=="x" else "vertical",
                                   command=getattr(self.canvas, axis+"view"))
            scroll.pack(side=side, fill=fill)
            self.canvas.configure(**{axis+"scrollcommand": scroll.set})
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self.refresh)
        win.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(-int(e.delta/120), "units"))
        self.refresh()

    def close(self):
        self.data.popup = self.data.frozen = None
        self.window.destroy()

    def refresh(self, event=None):
        self.heading.configure(text=dashboard.title())
        self.window.title(f"{dashboard.title()} · {self.data.host}")
        for btn, (name, action) in zip(self.buttons, self.data.controls()):
            btn.configure(text=name, style="Primary.TButton" if action==self.data.span else "TButton")
        width = max(940, self.canvas.winfo_width())
        self.canvas.configure(bg=self.app.theme.page, scrollregion=(0,0,width,862))
        self.canvas.delete("all")
        self.data.draw(self, self.app.theme, width)

    def text(self, x, y, value, size, color, bold=False, right=False):
        self.canvas.create_text(x,y,text=value,fill=color,anchor="e" if right else "w",
                                font=("Malgun Gothic",-size,"bold" if bold else "normal"))

    def rect(self, x, y, w, h, color, r=0):
        if not r:
            self.canvas.create_rectangle(x,y,x+w,y+h,fill=color,outline="")
            return
        r = min(r,w/2,h/2)
        self.canvas.create_polygon(x+r,y,x+w-r,y,x+w,y,x+w,y+r,x+w,y+h-r,x+w,y+h,
                                   x+w-r,y+h,x+r,y+h,x,y+h,x,y+h-r,x,y+r,x,y,
                                   smooth=True,fill=color,outline="")

    def line(self, points, color, width):
        self.canvas.create_line(*points,fill=color,width=width)


class Terminal:
    SPECIAL = {"Return": "\r", "KP_Enter": "\r", "BackSpace": "\x7f", "Tab": "\t", "Escape": "\x1b",
               "Up": "\x1b[A", "Down": "\x1b[B", "Right": "\x1b[C", "Left": "\x1b[D",
               "Home": "\x1b[H", "End": "\x1b[F", "Delete": "\x1b[3~"}

    def __init__(self, app, host, secret):
        self.app, self.host = app, host
        self.log = history.History(app.vault, host)
        self.host_name = host.get("name") or host.get("address", "SSH")
        self.transport = self.channel = None
        self.closed = threading.Event()
        self.page = ttk.Frame(app.tabs)
        app.tabs.add(self.page, text=themes.host_tab_title(self.host_name))
        app.tabs.select(self.page)
        app.sessions[self.page] = self
        toolbar = ttk.Frame(self.page, padding=5)
        toolbar.pack(fill="x")
        self.status_detail = tr("연결 중…")
        self.monitor = None
        summary = ttk.Frame(toolbar)
        summary.pack(side="left", padx=5)
        self.status = ttk.Label(summary)
        self.translate_status()
        self.status.pack(anchor="w")
        self.dashboard = dashboard.Dashboard(self.host_name)
        self.usage = ttk.Button(summary, text=server_usage.EMPTY, command=self.open_dashboard, cursor="hand2")
        self.usage.pack(anchor="w")
        caption_button(toolbar, text=tr("명령어 기록"), command=self.history).pack(side="left")
        caption_button(toolbar, text=tr("검색"), command=self.search).pack(side="left")
        caption_button(toolbar, text=tr("원격 파일"), command=self.files).pack(side="left")
        caption_button(toolbar, text=tr("닫기"), command=self.close).pack(side="right")
        self.scale = self.app.vault.data.get("terminal_font_scale", 1.0)
        t = app.theme
        self.view = tk.Text(self.page, bg=t.page if t.dark else t.panel, fg=t.ink, insertbackground=t.ink,
                            wrap="none", padx="4p", pady=8, relief="flat",
                            font=("Consolas", round(12 * self.scale)), state="disabled")
        self.view.pack(fill="both", expand=True)
        self.view.bind("<Map>", lambda _: self.app.root.after_idle(self.focus_if_selected))
        self.view.bind("<Key>", self.key)
        self.view.bind("<Control-k>", app.quick_focus)
        self.view.bind("<Control-Shift-F>", self.search)
        self.view.bind("<Control-Shift-H>", self.history)
        self.view.bind("<Control-Shift-V>", self.paste)
        self.view.bind("<Control-Shift-C>", self.copy)
        self.view.bind("<MouseWheel>", self.scroll)
        self.view.bind("<Button-3>", self.context_menu)
        self.menu = app.register_menu(CaptionMenu(self.view, tearoff=False))
        self.menu.add_command(label=tr("복사"), command=self.copy)
        self.menu.add_command(label=tr("붙여넣기"), command=self.paste)
        self.menu.add_command(label=tr("전체 선택"), command=self.select_all)
        self.menu.add_separator()
        self.menu.add_command(label=tr("글자 크기 늘리기"), command=lambda: self.zoom(0.1))
        self.menu.add_command(label=tr("글자 크기 줄이기"), command=lambda: self.zoom(-0.1))
        self.menu.add_command(label=tr("글자 크기 초기화"), command=lambda: self.zoom(None))
        self.scroll_delta = 0
        self.screen = pyte.HistoryScreen(115, 36, history=2000)
        self.stream = pyte.ByteStream(self.screen)
        self.retry_job = None
        self.secret = secret
        self.retries = 0
        self.connect()
        self.render()

    def connect(self):
        self.retry_job = None
        if self.closed.is_set():
            return
        self.status_detail = tr("연결 중…")
        self.translate_status()
        self.app.task(lambda: open_ssh_transport(self.host, self.secret, self.app.confirm_key, self.publish),
                      self.ready, self.fail)

    def feed_output(self, data):
        while self.log.pending and b"\n" in data:
            before, _, data = data.partition(b"\n")
            self.stream.feed(before)
            self.log.finish(self.screen.display[self.screen.cursor.y])
            self.stream.feed(b"\n")
        if data:
            self.stream.feed(data)

    def history(self, event=None):
        log = self.log
        if log.window:
            log.window.deiconify()
            log.window.lift()
            return "break"
        app = self.app
        win = log.window = tk.Toplevel(app.root)
        win.title(f'{tr("명령어 기록")} · {self.host_name}')
        win.transient(app.root)
        win.geometry("870x500")
        win.bind("<Destroy>", lambda e: setattr(log, "window", None) if e.widget == win else None)
        win.bind("<Escape>", lambda _: win.destroy())
        body = ttk.Frame(win, padding=14)
        body.pack(fill="both", expand=True)
        top = ttk.Frame(body)
        top.pack(fill="x", pady=(0,12))
        caption_label(top, text=tr("명령어 검색")).pack(side="left")
        query = tk.StringVar(win)
        search = ttk.Entry(top, textvariable=query)
        search.pack(side="left", fill="x", expand=True, padx=8)
        stars = tk.BooleanVar(win)
        ttk.Checkbutton(top, text="★ "+tr("즐겨찾기"), variable=stars).pack(side="left")
        caption_label(top, text=tr("보관 기간")).pack(side="left", padx=8)
        period = ttk.Combobox(top, values=history.choices(), state="readonly", width=19)
        period.current(history.DAYS.index(log.days))
        period.pack(side="left")
        area = ttk.Frame(body)
        area.pack(fill="both", expand=True)
        table = ttk.Treeview(area, columns=("star","cmd","time"), show="headings", selectmode="browse")
        for key, title, width in (("star","★",42),("cmd",tr("명령"),430),("time",tr("실행 시각"),175)):
            table.heading(key, text=title, anchor="w")
            table.column(key, width=width, stretch=key=="cmd")
        scroll = ttk.Scrollbar(area, command=table.yview)
        scroll.pack(side="right", fill="y")
        table.configure(yscrollcommand=scroll.set)
        table.pack(fill="both", expand=True)
        preview = tk.StringVar(win)
        ttk.Entry(body, textvariable=preview, state="readonly").pack(fill="x", pady=(8,0))
        status = ttk.Label(body)
        status.pack(fill="x", pady=10)
        actions = ttk.Frame(body)
        actions.pack(fill="x")
        rows = []
        def selected(_):
            choice = table.selection()
            preview.set(rows[int(choice[0])][0] if choice else "")
        table.bind("<<TreeviewSelect>>", selected)
        def refresh(*_):
            period.current(history.DAYS.index(log.days))
            previous = preview.get()
            rows[:] = log.rows(query.get(), stars.get())
            table.delete(*table.get_children())
            for n,(cmd,when,star) in enumerate(rows):
                table.insert("", "end", iid=str(n), values=("★" if star else "☆",cmd,when))
            if rows:
                index = next((str(i) for i,r in enumerate(rows) if r[0] == previous), "0")
                table.selection_set(index)
                table.focus(index)
            selected(None)
            status.configure(text=log.error or (tr("더블클릭으로 입력 · 실행은 Enter") if rows else tr("표시할 명령어가 없습니다.")))
        def act(index):
            selected = table.selection()
            cmd = rows[int(selected[0])][0] if selected else ""
            if not cmd and index < 5:
                return
            try:
                if index == 1:
                    app.root.clipboard_clear()
                    app.root.clipboard_append(cmd)
                    app.clipboard_guard()
                    return
                if index == 2:
                    if self.can_run_command() and history.allowed(cmd):
                        win.destroy()
                        app.tabs.select(self.page)
                        self.send(cmd)
                        app.root.after_idle(self.focus_if_selected)
                    return
                if index == 3:
                    app.edit_snippet(preset=cmd)
                    return
                days = history.DAYS[period.current()]
                if index == 5 or (index == 6 and days == -1):
                    if not messagebox.askyesno(tr("명령어 기록"), tr("이 호스트의 Harbor 기록을 모두 삭제할까요?"), parent=win):
                        period.current(history.DAYS.index(log.days))
                        return
                log.change({0:"star",4:"delete",5:"clear",6:"settings"}[index], cmd, days)
            except (OSError, ValueError) as exc:
                period.current(history.DAYS.index(log.days))
                messagebox.showerror(tr("명령어 기록"), str(exc), parent=win)
        for i, caption in enumerate(history.captions()):
            caption_button(actions, text=caption, command=lambda n=i: act(n),
                           style="Primary.TButton" if i==2 else "TButton").pack(side="left", expand=True, fill="x", padx=2)
        log.refresh = refresh
        win.bind("<Destroy>", lambda e: setattr(log, "refresh", None) if e.widget == win else None, add="+")
        period.bind("<<ComboboxSelected>>", lambda _: act(6))
        query.trace_add("write", refresh)
        stars.trace_add("write", refresh)
        search.bind("<Return>", lambda _: act(2))
        table.bind("<Return>", lambda _: act(2))
        table.bind("<Double-1>", lambda e: act(2) if table.identify_row(e.y) else None)
        refresh()
        search.focus_set()
        return "break"

    def search(self, event=None):
        query = simpledialog.askstring(tr("터미널 검색"), tr("검색어"), parent=self.app.root)
        if query:
            lines = ["".join(row[i].data for i in range(self.screen.columns)).rstrip()
                     for row in self.screen.history.top] + self.screen.display
            matches = [line for line in lines if query in line]
            if matches:
                dialog = tk.Toplevel(self.app.root)
                dialog.title(tr("터미널 검색"))
                output = tk.Text(dialog, wrap="char", width=90, height=20)
                output.pack(fill="both", expand=True)
                output.tag_configure("hit", background=self.app.theme.tint, foreground=self.app.theme.accent)
                for line in matches:
                    parts = line.split(query)
                    output.insert("end", parts[0])
                    for part in parts[1:]:
                        output.insert("end", query, "hit")
                        output.insert("end", part, ())
                    output.insert("end", "\n")
                output.configure(state="disabled")
                output.see("end")
                dialog.bind("<Escape>", lambda _: dialog.destroy())
            else:
                messagebox.showinfo(tr("터미널 검색"), tr("일치하는 텍스트가 없습니다."), parent=self.app.root)
        return "break"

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

    def focus_if_selected(self):
        if (not self.closed.is_set() and self.app.tabs.select() == str(self.page)
                and self.view.winfo_viewable() and self.view.grab_current() is None):
            self.view.focus_set()

    def start(self, channel):
        if self.closed.is_set():
            channel.close()
            return
        if self.retries:
            self.screen.reset()
            self.stream = pyte.ByteStream(self.screen)
        self.retries = 0
        self.channel = channel
        self.status_detail = None
        self.translate_status()
        self.app.root.after_idle(self.focus_if_selected)
        transport = self.transport
        self.monitor = server_usage.start(
            lambda: server_usage.via_transport(transport, bool(self.dashboard.popup)),
            lambda text, sample: self.app.events.put(lambda: self.show_usage(text, sample, transport)),
            detailed=True)

        def receive():
            try:
                while not self.closed.is_set() and (data := channel.recv(65536)):
                    self.app.events.put(lambda data=data: self.feed_output(data))
            except (OSError, paramiko.SSHException):
                pass
            self.app.events.put(lambda: self.disconnected(channel))
        threading.Thread(target=receive, daemon=True).start()

    def disconnected(self, channel):
        if channel is self.channel and not self.closed.is_set():
            self.fail(tr("연결 종료"), channel.exit_status == -1 and not self.transport.is_active())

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
                self.transport.close()

    def key(self, event):
        self.app.policy.touch()
        if event.keysym in ("Return", "KP_Enter") and self.can_run_command():
            self.log.watch(self.screen.cursor.y)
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
        self.menu.entryconfigure(tr("복사"), state="normal" if self.view.tag_ranges("sel") else "disabled")
        self.menu.entryconfigure(tr("붙여넣기"), state="normal" if self.channel and not self.channel.closed else "disabled")
        try:
            self.menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.menu.grab_release()
        return "break"

    def paste(self, _=None):
        self.app.policy.touch()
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

    def translate_status(self):
        detail = i18n.current(self.status_detail)
        self.status.configure(text=f"{self.host_name} · {detail}" if detail else self.host_name)

    def open_dashboard(self):
        if self.dashboard.popup:
            self.dashboard.popup.window.deiconify()
            self.dashboard.popup.window.lift()
        else:
            DashboardWindow(self)

    def show_usage(self, text, sample, transport):
        if self.monitor and not self.closed.is_set() and transport is self.transport:
            self.usage.configure(text=text)
            self.dashboard.update(sample)

    def stop_monitor(self):
        self.log.pending.clear()
        if self.log.window:
            self.log.window.destroy()
        self.dashboard.stop()
        if self.monitor:
            self.monitor.set()
            self.monitor = None

    def fail(self, message, retry=False):
        self.stop_monitor()
        self.channel = None
        if self.transport:
            self.transport.close()
        if not self.closed.is_set() and (retry or self.retries) and self.retries < 3:
            delay = (3, 6, 12)[self.retries]
            self.retries += 1
            self.retry_job = self.page.after(delay * 1000, self.connect)
            message = tr("재접속 대기 · {0}초 ({1}/3)", delay, self.retries)
        if not self.closed.is_set():
            self.usage.configure(text=server_usage.EMPTY)
            self.status_detail = message
            self.translate_status()

    def close(self):
        self.stop_monitor()
        self.closed.set()
        if self.retry_job:
            self.page.after_cancel(self.retry_job)
        self.secret = None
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
        self.window.file_browser = self
        self.window.title(f'SFTP · {host["name"]}')
        self.window.geometry("890x620")
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        bar = ttk.Frame(self.window, padding=8)
        bar.pack(fill="x")
        self.path = ttk.Entry(bar)
        self.path.pack(side="left", fill="x", expand=True)
        self.path.insert(0, ".")
        self.path.bind("<Return>", lambda _: self.refresh(self.path.get()))
        caption_button(bar, text=tr("열기"), command=lambda: self.refresh(self.path.get())).pack(side="left")
        caption_button(bar, text=tr("상위"), command=lambda: self.refresh(posixpath.dirname(self.path.get()) or "/")).pack(side="left")
        caption_button(bar, text=tr("업로드"), command=self.upload).pack(side="left")
        caption_button(bar, text=tr("다운로드"), command=self.download).pack(side="left")
        panes = ttk.Panedwindow(self.window, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left, right = ttk.Frame(panes), ttk.Frame(panes)
        panes.add(left, weight=1)
        panes.add(right, weight=1)
        self.local_path = ttk.Entry(left)
        self.local_path.pack(fill="x")
        self.local_path.bind("<Return>", lambda _: self.browse(self.local_path.get()))
        local_list = ttk.Frame(left)
        local_list.pack(fill="both", expand=True)
        self.local = ttk.Treeview(local_list, selectmode="browse")
        local_scroll = ttk.Scrollbar(local_list, command=self.local.yview)
        local_scroll.pack(side="right", fill="y")
        self.local.configure(yscrollcommand=local_scroll.set)
        self.local.heading("#0", text=tr("로컬 파일"))
        self.local.bind("<Double-1>", self.open_local)
        self.local.pack(fill="both", expand=True)
        self.browse("~")
        caption_button(left, text=tr("업로드 →"), command=lambda: self.transfer(True)).pack(fill="x")
        caption_button(right, text=tr("← 다운로드"), command=lambda: self.transfer(False)).pack(side="bottom", fill="x")
        self.tree = ttk.Treeview(right, columns=("kind",), selectmode="browse")
        remote_scroll = ttk.Scrollbar(right, command=self.tree.yview)
        remote_scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=remote_scroll.set)
        self.directories = set()
        self.tree.heading("#0", text=tr("이름"))
        self.tree.heading("kind", text=tr("유형"))
        self.tree.pack(fill="both", expand=True, padx=8)
        self.tree.bind("<Double-1>", self.activate)
        self.tree.bind("<Button-3>", self.context_menu)
        self.file_menu = app.register_menu(tk.Menu(self.window, tearoff=False))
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

    def set_status(self, text):
        self.status_message = text
        self.status.configure(text=text)

    def translate(self):
        self.local.heading("#0", text=tr("로컬 파일"))
        self.tree.heading("#0", text=tr("이름"))
        self.tree.heading("kind", text=tr("유형"))
        for path in self.tree.get_children():
            self.tree.set(path, "kind", tr("폴더") if path in self.directories else tr("파일"))
        self.set_status(i18n.current(self.status_message))

    def run(self, work, done, failed=None):
        if self.busy or self.closed:
            return
        self.busy = True
        self.set_status(tr("서버 작업 중…"))
        def finish(result):
            self.busy = False
            if not self.closed:
                self.set_status("")
                done(result)
        def failure(message):
            self.busy = False
            if not self.closed:
                self.set_status(message)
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
            self.directories.clear()
            self.tree.delete(*self.tree.get_children())
            for entry in entries:
                if entry.filename in (".", "..") or "/" in entry.filename:
                    continue
                remote = posixpath.join(resolved, entry.filename)
                if stat.S_ISDIR(entry.st_mode or 0):
                    self.directories.add(remote)
                kind = tr("폴더") if remote in self.directories else tr("파일")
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
        destination = path if path and path in self.directories else self.cwd
        menu = self.file_menu
        menu.delete(0, "end")
        for title, enabled, action in (
            (tr("복사"), bool(path), lambda: self.queue_item(path, False)),
            (tr("붙여넣기"), self.pending_item is not None, lambda: self.paste_item(destination)),
            (tr("이동"), bool(path), lambda: self.queue_item(path, True)),
            (tr("경로 복사"), bool(path), lambda: self.copy_path(path)),
        ):
            menu.add_command(label=title, state="normal" if enabled else "disabled", command=action)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()
        return "break"

    def queue_item(self, path, move):
        self.pending_item = path, move
        action = tr("이동") if move else tr("복사")
        self.set_status(tr("{0}할 항목 · {1}  |  대상 폴더에서 붙여넣기를 선택하세요.", action, path))

    def copy_path(self, path):
        self.window.clipboard_clear()
        self.window.clipboard_append(path)
        self.set_status(tr("경로 복사 완료 · {0}", path))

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
            if file in self.directories:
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
                status.configure(text="" if index else tr("일치 항목 없음"))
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
                status.configure(text=tr("서버에 저장했습니다."))
            def failed(message):
                text.configure(state="normal")
                status.configure(text=message)
            self.run(lambda: document.save(self.client, latest), saved, failed)
            return "break"

        def close_editor():
            if not self.busy and (not text.edit_modified() or messagebox.askyesno(
                    tr("편집기 닫기"), tr("저장하지 않은 변경을 버리시겠습니까?"), parent=window)):
                window.destroy()

        caption_button(toolbar, text=tr("찾기"), command=search).pack(side="left")
        caption_button(toolbar, text=tr("서버에 저장"), command=save).pack(side="left")
        query.bind("<Return>", search)
        window.bind("<Control-f>", lambda _: query.focus_set() or "break")
        window.bind("<Control-s>", save)
        window.protocol("WM_DELETE_WINDOW", close_editor)
        text.pack(fill="both", expand=True)
        text.focus_set()

    def browse(self, path):
        try:
            self.folder, self.entries = local_entries(path)
        except OSError as exc:
            self.app.error(str(exc))
            return
        self.local_path.delete(0, "end")
        self.local_path.insert(0, str(self.folder))
        self.local.delete(*self.local.get_children())
        for i, item in enumerate(self.entries):
            self.local.insert("", "end", iid=str(i), text=".." if not i else item.name + ("/" if item.is_dir() else ""))

    def open_local(self, event):
        row = self.local.identify_row(event.y)
        if row and self.entries[int(row)].is_dir():
            self.browse(self.entries[int(row)])

    def transfer(self, upload):
        if self.busy or not self.client or not hasattr(self, "folder"):
            return
        items = (self.local if upload else self.tree).selection()
        if not items or (upload and items[0] == "0"):
            return
        local = self.entries[int(items[0])] if upload else self.folder
        remote = self.cwd if upload else items[0]
        def complete(_):
            self.browse(self.folder)
            self.refresh(self.cwd)
        self.run(lambda: transfer_item(self.client, local, remote, upload, lambda: self.closed), complete)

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
        if not selected or self.busy or selected[0] in self.directories:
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
            self.run(transfer, lambda _: self.set_status(tr("다운로드 완료")))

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
    window.title(tr("Harbor SSH 업데이트"))
    window.resizable(False, False)
    ttk.Label(window, text=tr("업데이트를 다운로드하고 검증하는 중…"), padding=18).pack()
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
            messagebox.showerror(tr("업데이트 설치 실패"), error, parent=window)
        else:
            messagebox.showinfo(tr("업데이트 설치"), tr("v{0}을 설치했습니다. Harbor SSH를 다시 실행하면 적용됩니다.", version),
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
