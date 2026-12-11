"""Harbor SSH desktop application."""
import os
import re
import signal
import sys
import threading
import tempfile
import uuid
from pathlib import Path

from cryptography.fernet import InvalidToken

import credentials
import updater
from batch_commands import SHELL_PROMPT_NOTE, terminal_input
from snippets import snippet_input
from ssh_prompt import PasswordPrompt, SOCKET_ENV
from files import FileBrowser
from storage import Vault
from transport import ssh_command, validate_host
from ui import Gdk, Gio, GLib, Gtk, Pango, Vte, box, button, fields, label, margins, notice, scroll

ROOT = Path(__file__).resolve().parent
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()


class TerminalSession:
    def __init__(self, window, host, vault, show_files=None, password=None):
        self.window, self.pid, self.closed = window, None, False
        self.vault = vault
        self.host = host
        self.host_name = host.get("name") or host.get("address", "SSH")
        self.prompt = None
        self.file_browser = None
        self.left_control = False
        self.scroll_delta = 0.0
        self.cancellable = Gio.Cancellable()
        self.page = box(True, 0)
        toolbar = margins(box(), 10)
        self.status = label("", "muted")
        self.status.set_ellipsize(Pango.EllipsizeMode.END)
        self.set_status("연결 중…")
        toolbar.pack_start(self.status, True, True, 0)
        self.terminal = Vte.Terminal()
        if show_files:
            self.files_button = button("원격 파일", lambda: self.toggle_files(show_files), "primary")
            toolbar.pack_start(self.files_button, False, False, 0)
        for caption, action in (
            ("검색", self.search), ("복사", self.copy), ("붙여넣기", self.paste),
            ("글자 −", lambda: self.zoom(-0.1)), ("글자 +", lambda: self.zoom(0.1)),
        ):
            toolbar.pack_start(button(caption, action), False, False, 0)
        self.page.pack_start(toolbar, False, False, 0)
        self.split = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True)
        self.split.pack1(scroll(self.terminal), resize=True, shrink=True)
        self.page.pack_start(self.split, True, True, 0)
        self.terminal.set_font(Pango.FontDescription("Monospace 11"))
        self.terminal.set_font_scale(self.vault.data.get("terminal_font_scale", 1.0))
        self.terminal.set_scrollback_lines(15000)
        self.terminal.set_allow_hyperlink(True)
        fg, bg = Gdk.RGBA(), Gdk.RGBA()
        fg.parse("#dce9ed")
        bg.parse("#11191e")
        palette = []
        for color in ("#24343b", "#ee777e", "#94dba4", "#e9cb80", "#7aabf5", "#d1a3ed", "#76d8d3", "#dce9ed",
                      "#657981", "#ffa7aa", "#b8f4c6", "#ffe3a4", "#abcaff", "#eacbff", "#a3efee", "#ffffff"):
            entry = Gdk.RGBA()
            entry.parse(color)
            palette.append(entry)
        self.terminal.set_colors(fg, bg, palette)
        self.terminal.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.terminal.connect("key-press-event", self.terminal_key)
        self.terminal.connect("key-release-event", self.release_control)
        self.terminal.connect("focus-out-event", self.release_control)
        self.terminal.connect("scroll-event", self.terminal_scroll)
        self.terminal.connect("button-press-event", self.terminal_menu)
        self.terminal.connect("child-exited", self.exited)
        env = [f"{key}={value}" for key, value in os.environ.items()
               if key not in {"SSH_ASKPASS", "SSH_ASKPASS_REQUIRE", "SSH_ASKPASS_PROMPT", SOCKET_ENV,
                              "LD_PRELOAD", "TERM"}]
        env.append("TERM=xterm-256color")
        if password is None:
            env.append("SSH_ASKPASS_REQUIRE=never")
        else:
            self.prompt = PasswordPrompt(password, self.askpass)
            env.extend(("SSH_ASKPASS_REQUIRE=force", f"SSH_ASKPASS={ROOT / 'ssh_prompt.py'}",
                        f"{SOCKET_ENV}={self.prompt.address}"))
        # Short path, with a directory accessible only to the current account.
        self.control_dir = tempfile.TemporaryDirectory(prefix="harbor-ssh-", dir="/tmp")
        self.control_path = Path(self.control_dir.name) / "mux"
        self.terminal.spawn_async(Vte.PtyFlags.DEFAULT, str(Path.home()), ssh_command(host, self.control_path),
                                  env, GLib.SpawnFlags.DEFAULT, None, None, 12000,
                                  self.cancellable, self.spawned, None)

    def can_run_command(self):
        return not self.closed and self.control_path.is_socket()

    def clear_display(self):
        column, row = self.terminal.get_cursor_position()
        adjustment = self.terminal.get_vadjustment()
        bottom = adjustment.get_upper() - adjustment.get_page_size()
        height = self.terminal.get_row_count()
        visible_row = max(0, min(height - 1, round(row - bottom)))
        # Keep the cursor's line intact, including prompt colors and pending input.
        sequences = []
        if visible_row < height - 1:
            sequences.append(b"\x1b[B\x1b[2K\x1b[J")
        if visible_row > 0:
            sequences.append(f"\x1b[H\x1b[{visible_row}M".encode("ascii"))
        sequences.append(f"\x1b[1;{column + 1}H".encode("ascii"))
        self.terminal.feed(b"".join(sequences))
        adjustment.set_value(bottom)

    def toggle_files(self, create):
        browser = self.file_browser
        if browser and not browser.page.get_visible() and not browser.busy and browser.client is None:
            browser.close()
            self.split.remove(browser.page)
            self.file_browser = browser = None
        if browser is None:
            browser = create()
            if browser is None:
                return
            self.file_browser = browser
            self.split.pack2(browser.page, resize=False, shrink=False)
            browser.page.set_size_request(290, -1)
            self.split.set_position(max(170, self.split.get_allocated_width() - 380))
            browser.page.show_all()
            browser.page.set_no_show_all(True)
        elif browser.page.get_visible():
            browser.page.hide()
        else:
            browser.page.show()
        self.files_button.set_label("파일 패널 닫기" if browser.page.get_visible() else "원격 파일")

    def askpass(self, mode, prompt, stopped):
        finished = threading.Event()
        answers = []

        def ask():
            if not stopped.is_set():
                if mode == "confirm" or "Are you sure you want to continue connecting" in prompt:
                    approved = notice(self.window, "SSH 서버 키 확인", prompt, confirm=True)
                    answers.append("yes" if approved else None)
                else:
                    result = fields(self.window, "SSH 인증", [(prompt.strip(), "", "secret")])
                    answers.append(result[0] if result else None)
            finished.set()

        GLib.idle_add(ask)
        while not finished.wait(0.25):
            if stopped.is_set():
                return None
        return answers[0] if answers and not stopped.is_set() else None

    def stop_prompt(self):
        if self.prompt:
            self.prompt.close()
            self.prompt = None

    def set_status(self, detail=None):
        text = f"{self.host_name} · {detail}" if detail else self.host_name
        self.status.set_text(text)
        self.status.set_tooltip_text(text)

    def spawned(self, terminal, pid, error, _data):
        if error:
            self.control_dir.cleanup()
            self.stop_prompt()
            self.set_status(f"실행 오류 · {error.message}")
            return
        if self.closed:
            self.terminate(pid)
            return
        self.pid = pid
        self.set_status()

    def exited(self, terminal, status):
        self.control_dir.cleanup()
        self.stop_prompt()
        self.pid = None
        self.closed = True
        self.set_status(f"연결 종료 · 종료 코드 {os.waitstatus_to_exitcode(status)}")

    @staticmethod
    def terminate(pid):
        if pid and pid > 0:
            try:
                os.kill(pid, signal.SIGHUP)
            except ProcessLookupError:
                pass

    def close(self):
        if self.file_browser:
            self.file_browser.close()
        self.stop_prompt()
        self.closed = True
        self.cancellable.cancel()
        self.terminate(self.pid)
        self.control_dir.cleanup()

    def zoom(self, step):
        current = self.terminal.get_font_scale()
        scale = max(0.6, min(2.5, round(current + step, 1)))
        if scale != current:
            data = self.vault.data
            previous = data.get("terminal_font_scale")
            data["terminal_font_scale"] = scale
            try:
                self.vault.save()
            except OSError as error:
                if previous is None:
                    data.pop("terminal_font_scale")
                else:
                    data["terminal_font_scale"] = previous
                notice(self.window, "글자 크기 저장 실패", error)
            self.terminal.set_font_scale(scale)
        self.terminal.grab_focus()

    def copy(self):
        self.terminal.copy_clipboard_format(Vte.Format.TEXT)

    def paste(self):
        self.terminal.grab_focus()
        self.terminal.paste_clipboard()

    def release_control(self, _, event):
        if event.type == Gdk.EventType.FOCUS_CHANGE or event.keyval == Gdk.KEY_Control_L:
            self.left_control = False
            self.scroll_delta = 0.0
        return False

    def terminal_scroll(self, _, event):
        if not self.left_control or not event.state & Gdk.ModifierType.CONTROL_MASK:
            return False
        direction = event.direction
        if direction in (Gdk.ScrollDirection.UP, Gdk.ScrollDirection.DOWN):
            self.zoom(0.1 if direction == Gdk.ScrollDirection.UP else -0.1)
            return True
        if direction != Gdk.ScrollDirection.SMOOTH:
            return False
        _, dx, dy = event.get_scroll_deltas()
        if abs(dx) > abs(dy) or not dy:
            return False
        self.scroll_delta -= dy
        ticks = int(self.scroll_delta)
        if ticks:
            self.scroll_delta -= ticks
            self.zoom(0.1 * ticks)
        return True

    def terminal_menu(self, _, event):
        if event.button != 3:
            return False
        menu = Gtk.Menu()
        for title, action, enabled in (
            ("복사", self.copy, self.terminal.get_has_selection()),
            ("붙여넣기", self.paste, True),
            ("전체 선택", self.terminal.select_all, True),
            ("검색", self.search, True),
            ("글자 크기 늘리기", lambda: self.zoom(0.1), True),
            ("글자 크기 줄이기", lambda: self.zoom(-0.1), True),
            ("글자 크기 초기화", lambda: self.zoom(1.0 - self.terminal.get_font_scale()), True),
        ):
            item = Gtk.MenuItem(label=title)
            item.set_sensitive(enabled)
            item.connect("activate", lambda _, callback=action: callback())
            menu.append(item)
        menu.connect("selection-done", lambda widget: widget.destroy())
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def terminal_key(self, widget, event):
        if event.keyval == Gdk.KEY_Control_L:
            self.left_control = True
        if event.state & Gdk.ModifierType.CONTROL_MASK and event.state & Gdk.ModifierType.SHIFT_MASK:
            key = Gdk.keyval_to_lower(event.keyval)
            if key == Gdk.KEY_c:
                self.copy()
                return True
            if key == Gdk.KEY_v:
                self.paste()
                return True
            if key == Gdk.KEY_f:
                self.search()
                return True
        return False

    def search(self):
        result = fields(self.window, "터미널 검색", [("검색어", "", "text")])
        if result and result[0]:
            pattern = GLib.regex_escape_string(result[0])
            regex = Vte.Regex.new_for_search(pattern, -1, 0x00000400)
            self.terminal.search_set_regex(regex, 0)
            self.terminal.search_set_wrap_around(True)
            if not self.terminal.search_find_previous():
                notice(self.window, "터미널 검색", "일치하는 텍스트가 없습니다.")


class Harbor(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="io.local.HarborSSH", flags=Gio.ApplicationFlags.FLAGS_NONE)

        self.available_update = None
        self.checking_update = False
        self.manual_update_check = False
        self.installing_update = False
        self.notified_version = None
        self.update_timer = None
        self.install_action = Gio.SimpleAction.new("install-update", None)
        self.install_action.set_enabled(False)
        self.install_action.connect("activate", lambda *_: self.install_update())
        self.add_action(self.install_action)

    def do_activate(self):
        if self.get_active_window():
            self.get_active_window().present()
            return
        self.window = Gtk.ApplicationWindow(application=self, title="Harbor SSH")
        self.window.set_default_size(1180, 750)
        self.window.maximize()
        self.window.connect("delete-event", self.before_close)
        settings = Gtk.Settings.get_default()
        settings.set_property("gtk-application-prefer-dark-theme", True)
        css = Gtk.CssProvider()
        css.load_from_path(str(ROOT / "style.css"))
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.root = box(True, 0)
        self.window.add(self.root)
        self.sessions = {}
        self.mode = "hosts"
        self.favorite_only = False
        self.vault = Vault()
        try:
            self.vault.read()
        except (OSError, ValueError) as error:
            self.root.add(margins(label(f"저장소를 열 수 없습니다.\n{error}"), 30))
            self.window.show_all()
            return
        self.render()
        self.window.show_all()
        self.update_timer = GLib.timeout_add_seconds(updater.UPDATE_INTERVAL_SECONDS, self.periodic_update)
        self.check_updates()

    def do_shutdown(self):
        if self.update_timer:
            GLib.source_remove(self.update_timer)
            self.update_timer = None
        if self.notified_version:
            self.withdraw_notification("harbor-update")
        Gtk.Application.do_shutdown(self)

    def periodic_update(self):
        self.check_updates()
        return True

    def check_updates(self, manual=False):
        self.manual_update_check |= manual
        if self.checking_update:
            return
        self.checking_update = True

        def work():
            try:
                result = updater.latest_update(VERSION, updater.architecture())
            except Exception as error:
                GLib.idle_add(self.update_checked, None, str(error) or type(error).__name__)
            else:
                GLib.idle_add(self.update_checked, result, None)

        threading.Thread(target=work, daemon=True).start()

    def update_checked(self, update, error):
        self.checking_update = False
        manual, self.manual_update_check = self.manual_update_check, False
        if error:
            if manual:
                notice(self.window, "업데이트 확인 실패", error)
            return
        self.available_update = update
        self.install_action.set_enabled(bool(update) and not self.installing_update)
        if update is None:
            if self.notified_version:
                self.withdraw_notification("harbor-update")
                self.notified_version = None
            if manual:
                notice(self.window, "업데이트 확인", f"설치할 새 안정 버전이 없습니다. 현재 버전은 v{VERSION}입니다.")
            return
        if self.notified_version != update.version:
            alert = Gio.Notification.new("Harbor SSH 업데이트")
            alert.set_body(f"v{update.version}을 설치할 수 있습니다.")
            icon = ROOT / "harbor-ssh.png"
            alert.set_icon(Gio.FileIcon.new(Gio.File.new_for_path(str(icon))) if icon.is_file()
                           else Gio.ThemedIcon.new("harbor-ssh"))
            alert.set_default_action("app.install-update")
            alert.add_button("업데이트", "app.install-update")
            self.send_notification("harbor-update", alert)
            self.notified_version = update.version
        if manual and notice(self.window, "Harbor SSH 업데이트", f"v{update.version}으로 업데이트하시겠습니까?", True):
            self.install_update()

    def install_update(self):
        update = self.available_update
        if update is None or self.installing_update:
            return
        self.installing_update = True
        self.install_action.set_enabled(False)

        def work():
            try:
                path = updater.download(update)
            except Exception as error:
                GLib.idle_add(self.update_downloaded, None, str(error) or type(error).__name__)
            else:
                GLib.idle_add(self.update_downloaded, path, None)

        threading.Thread(target=work, daemon=True).start()

    def update_downloaded(self, path, error):
        self.installing_update = False
        self.install_action.set_enabled(self.available_update is not None)
        if error:
            notice(self.window, "업데이트 다운로드 실패", error)
            return
        try:
            Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)
        except GLib.Error as error:
            notice(self.window, "패키지 설치 창을 열 수 없습니다", f"{error.message}\n\n{path}")

    def open_project_link(self, url):
        try:
            Gio.AppInfo.launch_default_for_uri(url, None)
        except GLib.Error as error:
            notice(self.window, "링크 열기 실패", error.message)

    def app_menu(self):
        trigger = Gtk.MenuButton(label="HARBOR / SSH  ▾")
        trigger.get_style_context().add_class("brand")
        menu = Gtk.Menu()
        trigger.set_popup(menu)
        for title, callback in (
            ("업데이트 확인", lambda: self.check_updates(manual=True)),
            ("업데이트 설치", None),
            ("GitHub 저장소 열기", lambda: self.open_project_link(updater.REPOSITORY)),
            ("릴리스 보기", lambda: self.open_project_link(updater.RELEASES)),
            ("Harbor SSH 정보", lambda: notice(self.window, "Harbor SSH", f"버전 v{VERSION}")),
            ("종료", self.window.close),
        ):
            item = Gtk.MenuItem(label=title)
            if callback is None:
                item.set_action_name("app.install-update")
            else:
                item.connect("activate", lambda _, invoke=callback: invoke())
            menu.append(item)
        menu.show_all()
        return trigger

    def render(self):
        for child in self.root.get_children():
            self.root.remove(child)
        if self.vault.data is None:
            self.render_lock()
            return
        self.render_main()

    def render_lock(self):
        card = box(True, 14)
        card.set_halign(Gtk.Align.CENTER)
        card.set_valign(Gtk.Align.CENTER)
        card.set_size_request(360, -1)
        card.get_style_context().add_class("lock-card")
        card.pack_start(label("HARBOR / SSH", "eyebrow"), False, False, 0)
        card.pack_start(label("작업공간 잠금 해제", "heading"), False, False, 0)
        entry = Gtk.Entry(visibility=False, placeholder_text="앱 비밀번호")
        error = label("", "form-error")
        error.set_no_show_all(True)

        def unlock():
            try:
                self.vault.read(entry.get_text())
            except InvalidToken:
                error.set_text("비밀번호가 일치하지 않습니다.")
                error.show()
                entry.set_text("")
                return
            except (OSError, ValueError) as exc:
                error.set_text(str(exc))
                error.show()
                return
            self.render()

        entry.connect("activate", lambda _: unlock())
        card.pack_start(label("앱 비밀번호", "muted"), False, False, 0)
        card.pack_start(entry, False, False, 0)
        card.pack_start(button("잠금 해제", unlock, "primary"), False, False, 0)
        card.pack_start(error, False, False, 0)
        self.root.pack_start(card, True, True, 0)
        self.root.show_all()
        entry.grab_focus()

    def render_main(self):
        top = margins(box(spacing=10), 12)
        top.pack_start(self.app_menu(), False, False, 0)
        top.pack_start(box(), True, True, 0)
        top.pack_start(button("공통 명령 실행", self.batch_command), False, False, 0)
        top.pack_start(button("빠른 접속", lambda: self.edit_host(quick=True)), False, False, 0)
        top.pack_start(button("보안 설정", self.security), False, False, 0)
        lock = button("잠금", self.lock)
        lock.set_sensitive(bool(self.vault.cipher))
        self.lock_button = lock
        top.pack_start(lock, False, False, 0)
        self.root.pack_start(top, False, False, 0)
        layout = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True)
        self.root.pack_start(layout, True, True, 0)
        rail = margins(box(True, 12), 15)
        rail.set_size_request(315, -1)
        nav = box(True, 8)
        toggle = box(spacing=6)
        for caption, mode, favorite in (("호스트", "hosts", False), ("즐겨찾기", "hosts", True),
                                        ("스니펫", "snippets", False)):
            toggle.pack_start(button(caption, lambda m=mode, f=favorite: self.navigate(m, f)), True, True, 0)
        nav.pack_start(toggle, False, False, 0)
        self.filter = Gtk.SearchEntry(placeholder_text="이름, 주소, 그룹 검색")
        self.filter.connect("search-changed", lambda _: self.update_list())
        nav.pack_start(self.filter, False, False, 0)
        rail.pack_start(nav, False, False, 0)
        self.group_controls = box()
        self.group_filter = Gtk.ComboBoxText()
        self.group_filter_handler = self.group_filter.connect("changed", lambda _: self.update_list())
        self.group_controls.pack_start(self.group_filter, True, True, 0)
        self.group_controls.pack_start(button("그룹 관리", self.manage_groups), False, False, 0)
        rail.pack_start(self.group_controls, False, False, 0)
        self.section = label("", "eyebrow")
        rail.pack_start(self.section, False, False, 0)
        self.items = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, activate_on_single_click=False)
        self.items.set_placeholder(margins(label("표시할 항목이 없습니다.", "muted"), 12))
        self.items.set_header_func(self.update_group_header)
        self.items.connect("row-activated", lambda _, row: self.activate_item(row.record))
        self.items.connect("button-press-event", self.host_context_menu)
        rail.pack_start(scroll(self.items), True, True, 0)
        self.add_button = button("", lambda: self.edit_host() if self.mode == "hosts" else self.edit_snippet(), "primary")
        rail.pack_start(self.add_button, False, False, 0)
        actions = box()
        actions.pack_start(button("편집", self.edit_selected), True, True, 0)
        actions.pack_start(button("삭제", self.delete_selected), True, True, 0)
        rail.pack_start(actions, False, False, 0)
        self.host_actions = box()
        for caption, action in (("SSH", lambda: self.connect_selected(False)), ("SFTP", lambda: self.connect_selected(True)),
                                ("★", self.toggle_favorite), ("복제", self.duplicate)):
            self.host_actions.pack_start(button(caption, action), True, True, 0)
        rail.pack_start(self.host_actions, False, False, 0)
        layout.pack1(rail, resize=False, shrink=False)
        self.tabs = Gtk.Notebook(scrollable=True)
        layout.pack2(self.tabs, resize=True, shrink=False)
        welcome = box(True, 12)
        welcome.set_halign(Gtk.Align.CENTER)
        welcome.set_valign(Gtk.Align.CENTER)
        welcome.pack_start(label("작업공간", "eyebrow"), False, False, 0)
        welcome.pack_start(label("어디에 접속할까요?", "heading"), False, False, 0)
        welcome.pack_start(label("호스트를 더블 클릭하면 SSH에 연결됩니다.", "muted"), False, False, 0)
        welcome.pack_start(label("파일을 관리하려면 호스트를 선택하고 SFTP를 누르세요.", "muted"), False, False, 0)
        self.tabs.append_page(welcome, Gtk.Label(label="홈"))
        layout.set_position(345)
        self.root.show_all()
        self.refresh_group_filter()
        self.navigate(self.mode, self.favorite_only)

    def navigate(self, mode, favorite):
        self.mode, self.favorite_only = mode, favorite
        self.items.set_activate_on_single_click(mode == "snippets")
        self.section.set_text("즐겨찾기" if favorite else "저장된 호스트" if mode == "hosts" else "명령 스니펫")
        self.add_button.set_label("+ 호스트 추가" if mode == "hosts" else "+ 스니펫 추가")
        self.host_actions.set_visible(mode == "hosts")
        self.group_controls.set_visible(mode == "hosts")
        self.filter.set_placeholder_text("이름, 주소, 그룹 검색" if mode == "hosts" else "이름 또는 명령 검색")
        self.update_list()

    def update_list(self):
        selected = self.selected()
        query = self.filter.get_text().strip().casefold()
        for row in self.items.get_children():
            self.items.remove(row)
        group_filter = self.group_filter.get_active_id()
        records = sorted(self.vault.data[self.mode], key=lambda item: (
            not item.get("group", ""), item.get("group", "").casefold(), item.get("group", ""),
            not item.get("favorite", False), item["name"].casefold()))
        target = None
        for item in records:
            if self.favorite_only and not item.get("favorite"):
                continue
            if self.mode == "hosts":
                group = item.get("group", "")
                if group_filter and group_filter != f"group:{group}":
                    continue
                address = f'{item["user"]}@{item["address"]} · {item["port"]}'
                subtitle = f"{group}  /  {address}" if group else address
                name = ("★  " if item.get("favorite") else "") + item["name"]
            else:
                subtitle = item["command"].splitlines()[0]
                name = item["name"]
            if query not in (name + " " + subtitle + item.get("command", "")).casefold():
                continue
            row = Gtk.ListBoxRow()
            row.record = item
            row.set_tooltip_text(name + "\n" + subtitle)
            card = margins(box(True, 4), 10)
            for caption, style in ((name, "row-title"), (subtitle, "muted")):
                text = label(caption, style)
                text.set_ellipsize(Pango.EllipsizeMode.END)
                card.pack_start(text, False, False, 0)
            row.add(card)
            self.items.add(row)
            if selected and selected["id"] == item["id"]:
                target = row
        self.items.show_all()
        if target:
            self.items.select_row(target)

    def host_context_menu(self, view, event):
        if self.mode != "hosts" or event.button != 3:
            return False
        row = view.get_row_at_y(int(event.y))
        if row:
            view.select_row(row)
        host = row.record if row else None
        menu = Gtk.Menu()
        actions = [("호스트 추가", self.edit_host)]
        if host:
            favorite = "즐겨찾기 해제" if host.get("favorite") else "즐겨찾기 추가"
            actions.extend((
                ("호스트 편집", self.edit_selected), ("삭제", self.delete_selected),
                ("SSH", lambda: self.connect_selected(False)), ("SFTP", lambda: self.connect_selected(True)),
                (favorite, self.toggle_favorite), ("복제", self.duplicate),
            ))
        for title, action in actions:
            item = Gtk.MenuItem(label=title)
            item.connect("activate", lambda _, callback=action: callback())
            menu.append(item)
        menu.connect("selection-done", lambda widget: widget.destroy())
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def update_group_header(self, row, previous, _data=None):
        group = row.record.get("group", "")
        if self.mode == "hosts" and (previous is None or previous.record.get("group", "") != group):
            row.set_header(margins(label(group or "그룹 없음", "eyebrow"), 7))
        else:
            row.set_header(None)

    def refresh_group_filter(self, preferred=None):
        selected = preferred if preferred is not None else self.group_filter.get_active_id()
        self.group_filter.handler_block(self.group_filter_handler)
        self.group_filter.remove_all()
        self.group_filter.append("", "모든 그룹")
        self.group_filter.append("group:", "그룹 없음")
        for group in self.vault.group_names():
            self.group_filter.append(f"group:{group}", group)
        if selected is None or not self.group_filter.set_active_id(selected):
            self.group_filter.set_active(0)
        self.group_filter.handler_unblock(self.group_filter_handler)

    def manage_groups(self):
        dialog = Gtk.Dialog(title="그룹 관리", transient_for=self.window, modal=True)
        dialog.set_default_size(400, 300)
        dialog.add_button("닫기", Gtk.ResponseType.CLOSE)
        content = margins(box(True, 8), 12)
        dialog.get_content_area().pack_start(content, True, True, 0)
        groups = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE)
        content.pack_start(scroll(groups), True, True, 0)
        actions = box()
        content.pack_start(actions, False, False, 0)

        def refresh(selected=None):
            for row in groups.get_children():
                groups.remove(row)
            for name in self.vault.group_names():
                row = Gtk.ListBoxRow()
                row.group = name
                row.add(margins(label(name), 8))
                groups.add(row)
                if name == selected:
                    groups.select_row(row)
            groups.show_all()

        def change(operation):
            row = groups.get_selected_row()
            if operation != "add" and row is None:
                return
            original = row.group if operation != "add" else None
            name = None
            if operation == "delete":
                if not notice(dialog, "그룹 삭제", f"{original} 그룹의 호스트를 ‘그룹 없음’으로 옮깁니다.", True):
                    return
            else:
                result = fields(dialog, "그룹 추가" if operation == "add" else "그룹 이름 변경",
                                [("이름", original or "", "text")])
                if result is None:
                    return
                name = result[0].strip()
            try:
                self.vault.change_group(original, name)
            except (ValueError, OSError) as error:
                notice(dialog, "그룹 저장 실패", error)
                return
            active = self.group_filter.get_active_id()
            if original is not None and active == f"group:{original}":
                active = f"group:{name or ''}"
            self.refresh_group_filter(active)
            self.update_list()
            refresh(name)

        for caption, op in (("추가", "add"), ("이름 변경", "rename"), ("삭제", "delete")):
            actions.pack_start(button(caption, lambda action=op: change(action)), True, True, 0)
        refresh()
        dialog.show_all()
        dialog.run()
        dialog.destroy()

    def selected(self):
        row = self.items.get_selected_row()
        return row.record if row else None

    def replace(self, category, original, updated):
        previous = self.vault.data[category]
        records = [record for record in previous if not original or record["id"] != original["id"]]
        if updated:
            records.append(updated)
        self.vault.data[category] = records
        try:
            self.vault.save()
        except OSError as error:
            self.vault.data[category] = previous
            notice(self.window, "저장 실패", error)
            return False
        self.update_list()
        return True

    def edit_host(self, original=None, quick=False):
        item = original or {}
        values = [item.get("name", ""), item.get("address", ""), item.get("port", 22), item.get("user", ""),
                  item.get("auth", "password"), item.get("key", ""), item.get("group", ""), item.get("forward", "")]
        password = ""
        remove_password = False
        old_ref = item.get("credential_id")
        while True:
            name, address, port, user, auth, key, group, forward = values
            form = [
                ("이름", name, "text"), ("서버 주소", address, "text"), ("포트", port, "text"),
                ("사용자 ID", user, "text"),
                ("인증", (auth, [("password", "ID / 비밀번호"), ("key", "개인 키 파일")]), "choice"),
                ("개인 키", key, "file"),
                ("그룹", (f"group:{group}", [("group:", "그룹 없음")] +
                          [(f"group:{name}", name) for name in self.vault.group_names()]), "choice"),
                ("로컬 포워딩\n한 줄에 하나\n8888:localhost:80", forward, "multiline"),
            ]
            if not quick:
                form.insert(5, ("새 비밀번호 (입력 시 저장)" if old_ref else "비밀번호 (입력 시 저장)",
                                password, "secret"))
                if old_ref:
                    form.insert(6, ("저장된 비밀번호 삭제", remove_password, "check"))
            result = fields(self.window, "빠른 SSH 접속" if quick else "호스트 설정", form)
            if result is None:
                return
            if not quick:
                password = result.pop(5)
                remove_password = result.pop(5) if old_ref else False
            result[6] = result[6].removeprefix("group:")
            values = result
            name, address, port, user, auth, key, group, forward = (value.strip() for value in values)
            forward = "\n".join(line.strip() for line in forward.splitlines() if line.strip())
            try:
                port = int(port)
                if not validate_host(address) or not re.fullmatch(r"[^\s\x00-\x1f\x7f]+", user) or not 1 <= port <= 65535:
                    raise ValueError("서버 주소, 사용자 ID 및 포트(1–65535)를 확인하세요.")
                key = str(Path(key).expanduser().absolute()) if key else ""
                if password and (auth != "password" or remove_password or any(char in password for char in "\r\n")):
                    raise ValueError("비밀번호를 저장하려면 ID / 비밀번호 인증을 선택하고 삭제 항목을 해제하세요.")
                if auth == "key" and (not key or not Path(key).is_file()):
                    raise ValueError("읽을 수 있는 개인 키 파일을 선택하세요.")
                if any(not re.fullmatch(r"(?:127\.0\.0\.1:)?[0-9]{1,5}:(?:\[[0-9A-Fa-f:]+\]|[A-Za-z0-9_.-]+):[0-9]{1,5}", line)
                       or not all(1 <= int(p) <= 65535 for p in (line.removeprefix("127.0.0.1:").split(":")[0], line.rsplit(":", 1)[1]))
                       for line in forward.splitlines()):
                    raise ValueError("로컬 포워딩을 로컬포트:대상주소:대상포트 형식으로 입력하세요.")
            except (ValueError, OSError) as error:
                notice(self.window, "호스트 설정 확인", error)
                continue
            host = dict(id=item.get("id", uuid.uuid4().hex), name=name or address, address=address, port=port,
                        user=user, auth=auth, key=key, group=group, forward=forward, favorite=item.get("favorite", False))
            if quick:
                self.connect_host(host, False)
                return
            same_login = all(host[field] == item.get(field) for field in ("address", "port", "user"))
            if same_login and item.get("last_remote_folder"):
                host["last_remote_folder"] = item["last_remote_folder"]
            new_ref = old_ref if auth == "password" and same_login and not remove_password else None
            if password:
                new_ref = uuid.uuid4().hex
                try:
                    credentials.store(new_ref, password)
                except credentials.CredentialError as error:
                    notice(self.window, "비밀번호 저장 실패", error)
                    continue
            if new_ref:
                host["credential_id"] = new_ref
            if self.replace("hosts", original, host):
                if old_ref and old_ref != new_ref:
                    self.clear_credential(old_ref)
            elif password:
                self.clear_credential(new_ref)
            return

    def clear_credential(self, identifier):
        try:
            credentials.clear(identifier)
        except credentials.CredentialError as error:
            notice(self.window, "키링 비밀번호 삭제 실패", error)

    def saved_password(self, host):
        if host["auth"] != "password" or not host.get("credential_id"):
            return None
        try:
            secret = credentials.lookup(host["credential_id"])
            if secret is not None:
                return secret
            message = "키링에 저장된 비밀번호 항목을 찾을 수 없습니다."
        except credentials.CredentialError as error:
            message = str(error)
        notice(self.window, "비밀번호를 불러올 수 없습니다", message + "\n이번 접속에서는 직접 입력하세요.")
        return None

    def edit_snippet(self, original=None):
        item = original or {}
        name, command = item.get("name", ""), item.get("command", "")
        while True:
            result = fields(self.window, "명령 스니펫", [("이름", name, "text"), ("명령", command, "multiline")])
            if not result:
                return
            name, command = [value.strip() for value in result]
            if name and command and not any(ord(char) < 32 and char not in "\n\t" for char in command):
                self.replace("snippets", original, dict(id=item.get("id", uuid.uuid4().hex), name=name, command=command))
                return
            notice(self.window, "명령 스니펫 확인", "이름과 명령을 입력하세요. 제어 문자는 사용할 수 없습니다.")

    def edit_selected(self):
        record = self.selected()
        if record:
            (self.edit_host if self.mode == "hosts" else self.edit_snippet)(record)

    def delete_selected(self):
        record = self.selected()
        if record and notice(self.window, "저장된 항목 삭제", record["name"], True):
            identifier = record.get("credential_id")
            if self.replace(self.mode, record, None) and identifier:
                self.clear_credential(identifier)

    def toggle_favorite(self):
        record = self.selected()
        if record:
            self.replace("hosts", record, dict(record, favorite=not record.get("favorite")))

    def duplicate(self):
        record = self.selected()
        if record:
            copy = dict(record, id=uuid.uuid4().hex, name=record["name"] + " (복사본)")
            copy.pop("credential_id", None)
            self.replace("hosts", None, copy)

    def activate_item(self, record):
        if self.mode == "hosts":
            self.connect_host(record, False)
            return
        command = record["command"]
        page = self.tabs.get_nth_page(self.tabs.get_current_page())
        terminal = self.sessions.get(page)
        if not isinstance(terminal, TerminalSession) or terminal.closed:
            Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(command, -1)
            return
        terminal.terminal.feed_child(snippet_input(command).encode("utf-8"))
        terminal.terminal.grab_focus()

    def connect_selected(self, sftp):
        host = self.selected()
        if host:
            self.connect_host(host, sftp)

    def batch_command(self):
        targets = [session for session in self.sessions.values()
                   if isinstance(session, TerminalSession) and session.can_run_command()]
        if not targets:
            notice(self.window, "공통 명령 실행", "연결된 SSH 터미널이 없습니다.")
            return
        result = fields(self.window, "공통 명령 실행", [("명령", "", "multiline")],
                        description=SHELL_PROMPT_NOTE)
        if not result or not result[0].strip():
            return
        command = result[0].strip()
        try:
            payload = terminal_input(command).encode("utf-8")
        except ValueError as error:
            notice(self.window, "공통 명령 실행", error)
            return
        targets = [terminal for terminal in targets if terminal.can_run_command()]
        if not targets:
            notice(self.window, "공통 명령 실행", "대상 SSH 연결이 종료되었습니다.")
            return
        for terminal in targets:
            if command == "clear":
                terminal.clear_display()
            else:
                terminal.terminal.feed_child(payload)
        page = self.tabs.get_nth_page(self.tabs.get_current_page())
        active = self.sessions.get(page)
        if active not in targets:
            active = targets[0]
            self.tabs.set_current_page(self.tabs.page_num(active.page))
        active.terminal.grab_focus()

    def make_file_browser(self, host):
        secret = self.saved_password(host)
        prompt = "서버 비밀번호" if host["auth"] == "password" else "키 암호 · 암호가 없으면 비워두기"
        def enter_password(retry=False):
            title = "저장된 비밀번호 인증 실패 · 다시 입력" if retry else f'SFTP · {host["name"]}'
            result = fields(self.window, title, [(prompt, "", "secret")])
            return result[0] if result else None

        retry_password = (lambda: enter_password(retry=True)) if secret is not None else None
        if secret is None:
            secret = enter_password()
            if secret is None:
                return
        profile = next((item for item in self.vault.data["hosts"]
                        if all(item[key] == host[key] for key in ("id", "address", "port", "user"))), None)
        initial = profile.get("last_remote_folder", ".") if profile else "."

        def remember(path):
            if profile is None or self.vault.data is None:
                return
            current = next((item for item in self.vault.data["hosts"]
                            if all(item[key] == host[key] for key in ("id", "address", "port", "user"))), None)
            if current is None or current.get("last_remote_folder") == path:
                return
            previous = current.get("last_remote_folder")
            current["last_remote_folder"] = path
            try:
                self.vault.save()
            except OSError:
                if previous is None:
                    current.pop("last_remote_folder")
                else:
                    current["last_remote_folder"] = previous

        return FileBrowser(self.window, host, secret, retry_password, initial, remember)

    def connect_host(self, host, sftp):
        if host["auth"] == "key" and not Path(host["key"]).is_file():
            notice(self.window, "개인 키를 열 수 없습니다", host["key"])
            return
        if sftp:
            for page, existing in self.sessions.items():
                if (isinstance(existing, FileBrowser) and existing.client
                        and all(existing.host[key] == host[key]
                                for key in ("id", "address", "port", "user", "auth", "key"))):
                    self.tabs.set_current_page(self.tabs.page_num(page))
                    return
            session = self.make_file_browser(host)
            if session is None:
                return
        else:
            secret = self.saved_password(host)
            try:
                session = TerminalSession(self.window, host, self.vault, lambda: self.make_file_browser(host), secret)
            except OSError as error:
                notice(self.window, "SSH 인증 시작 실패", error)
                return
        tab = box()
        title = label(f'{"SFTP" if sftp else "SSH"} · {host["name"]}')
        title.set_max_width_chars(25)
        title.set_ellipsize(Pango.EllipsizeMode.END)
        tab.pack_start(title, True, True, 0)
        close = button("×", lambda: self.close_session(session), "tab-close")
        close.set_tooltip_text("연결 닫기")
        tab.pack_start(close, False, False, 0)
        self.sessions[session.page] = session
        index = self.tabs.append_page(session.page, tab)
        self.tabs.set_tab_reorderable(session.page, True)
        session.page.show_all()
        tab.show_all()
        self.tabs.set_current_page(index)
        if isinstance(session, TerminalSession):
            session.terminal.grab_focus()

    def close_session(self, session):
        session.close()
        self.sessions.pop(session.page, None)
        index = self.tabs.page_num(session.page)
        if index >= 0:
            self.tabs.remove_page(index)

    def lock(self):
        if self.sessions and not notice(self.window, "작업공간 잠금", "열린 SSH 및 SFTP 연결을 종료합니다.", True):
            return
        for session in list(self.sessions.values()):
            self.close_session(session)
        self.vault.lock()
        self.render()

    def security(self):
        protected = bool(self.vault.cipher)
        definitions = [("현재 비밀번호", "", "secret")] if protected else []
        definitions += [("새 앱 비밀번호", "", "secret"), ("새 앱 비밀번호 확인", "", "secret")]
        title = "앱 비밀번호 설정" if not protected else "앱 비밀번호 변경 · 두 새 항목을 비우면 해제"
        result = fields(self.window, title, definitions)
        if result is None:
            return
        if protected:
            from storage import derive
            import hmac
            current = derive(result.pop(0), self.vault.salt)
            challenge = self.vault.cipher.encrypt(b"harbor")
            try:
                if not hmac.compare_digest(current.decrypt(challenge), b"harbor"):
                    raise InvalidToken
            except InvalidToken:
                notice(self.window, "비밀번호 확인", "현재 비밀번호가 일치하지 않습니다.")
                return
        password, repeated = result
        if password != repeated or (password and len(password) < 8) or (not protected and not password):
            notice(self.window, "비밀번호 확인", "8자 이상으로 입력하고 확인 항목을 일치시켜 주세요.")
            return
        if not password and not notice(self.window, "앱 비밀번호 해제", "저장된 호스트와 스니펫의 암호화를 해제합니다.", True):
            return
        try:
            self.vault.change_password(password)
        except OSError as error:
            notice(self.window, "저장 실패", error)
            return
        self.lock_button.set_sensitive(bool(password))
        notice(self.window, "보안 설정", "앱 비밀번호를 저장했습니다." if password else "앱 비밀번호를 해제했습니다.")

    def before_close(self, *_):
        if self.sessions and not notice(self.window, "Harbor SSH 종료", "열린 SSH 및 SFTP 탭을 모두 닫으시겠습니까?", True):
            return True
        for session in list(self.sessions.values()):
            self.close_session(session)
        return False


if __name__ == "__main__":
    sys.exit(Harbor().run(sys.argv))
