"""Harbor SSH desktop application."""
import i18n
from i18n import tr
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
import profiles
import protection
import themes
import server_usage
import dashboard
import command_history as history
from gi.repository import GObject
from batch_commands import shell_prompt_note, terminal_input
from snippets import snippet_input
from ssh_prompt import PasswordPrompt, SOCKET_ENV
from files import FileBrowser
from storage import Vault
from transport import ssh_command, validate_host
from ui import translate_widgets, Gdk, Gio, GLib, Gtk, Pango, Vte, box, button, choose, fields, label, margins, notice, scroll

ROOT = Path(__file__).resolve().parent
VERSION = (ROOT / "VERSION").read_text(encoding="utf-8").strip()


def rgb(color):
    return tuple(int(color[i:i+2], 16) / 255 for i in (1, 3, 5))


class DashboardWindow:
    def __init__(self, session):
        import gi
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import PangoCairo
        self.pango = PangoCairo
        self.app = session.window.get_application()
        self.data = session.dashboard
        self.data.popup = self
        self.window = Gtk.Window(transient_for=session.window, destroy_with_parent=True)
        screen = session.window.get_screen()
        self.window.set_default_size(min(1100, screen.get_width()-60), min(937, screen.get_height()-90))
        self.window.connect("destroy", self.destroy)
        self.window.connect("key-press-event", self.key)
        body = box(True, 0)
        self.window.add(body)
        header = margins(box(), 10)
        body.pack_start(header, False, False, 0)
        self.heading = label("", "row-title")
        header.pack_start(self.heading, True, True, 8)
        self.buttons = []
        for name, action in self.data.controls():
            btn = button(name, lambda a=action: self.data.select(a))
            self.buttons.append(btn)
            header.pack_start(btn, False, False, 0)
        self.view = Gtk.DrawingArea()
        self.view.set_size_request(940, 862)
        self.view.connect("draw", self.draw)
        body.pack_start(scroll(self.view), True, True, 0)
        self.refresh()
        self.window.show_all()

    def key(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.close()
            return True
        return False

    def destroy(self, *_):
        self.data.popup = self.data.frozen = None

    def close(self):
        self.window.destroy()

    def refresh(self):
        self.heading.set_text(dashboard.title())
        self.window.set_title(f"{dashboard.title()} · {self.data.host}")
        for btn, (name, action) in zip(self.buttons, self.data.controls()):
            btn.set_label(name)
            style = btn.get_style_context()
            (style.add_class if action == self.data.span else style.remove_class)("primary")
        self.view.queue_draw()

    def draw(self, widget, ctx):
        self.ctx = ctx
        self.data.draw(self, self.app.theme, widget.get_allocated_width())
        self.ctx = None
        return False

    def color(self, c):
        self.ctx.set_source_rgb(*rgb(c))

    def text(self, x, y, value, size, color, bold=False, right=False):
        layout = self.view.create_pango_layout(str(value))
        font = Pango.FontDescription("Sans Bold" if bold else "Sans")
        font.set_absolute_size(size * Pango.SCALE)
        layout.set_font_description(font)
        w, h = layout.get_pixel_size()
        self.ctx.move_to(round(x-w if right else x), round(y-h/2))
        self.color(color)
        self.pango.show_layout(self.ctx, layout)

    def rect(self, x, y, w, h, color, r=0):
        ctx = self.ctx
        ctx.new_path()
        if r:
            r = min(r, w/2, h/2)
            for i, (cx,cy) in enumerate(((x+w-r,y+r),(x+w-r,y+h-r),(x+r,y+h-r),(x+r,y+r))):
                ctx.arc(cx,cy,r,(i-1)*1.57079633,i*1.57079633)
        else:
            ctx.rectangle(x,y,w,h)
        self.color(color)
        ctx.fill()

    def line(self, points, color, width):
        self.ctx.new_path()
        self.ctx.move_to(*points[0])
        for point in points[1:]:
            self.ctx.line_to(*point)
        self.ctx.set_line_width(width)
        self.color(color)
        self.ctx.stroke()


class TerminalSession:
    def __init__(self, window, host, vault, show_files=None, password=None):
        self.window, self.pid, self.closed = window, None, False
        self.vault = vault
        self.log = history.History(vault, host)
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
        self.set_status(tr("연결 중…"))
        self.monitor = None
        self.dashboard = dashboard.Dashboard(self.host_name)
        self.usage = button(server_usage.EMPTY, self.open_dashboard, "flat")
        self.usage.set_tooltip_text(dashboard.title())
        self.usage.set_halign(Gtk.Align.START)
        self.usage.get_style_context().add_class("usage-link")
        summary = box(True, 2)
        summary.pack_start(self.status, False, False, 0)
        summary.pack_start(self.usage, False, False, 0)
        toolbar.pack_start(summary, True, True, 0)
        self.terminal = Vte.Terminal()
        padding = Gtk.CssProvider()
        padding.load_from_data(b"* { padding-left: 4pt; }")
        self.terminal.get_style_context().add_provider(padding, Gtk.STYLE_PROVIDER_PRIORITY_USER)
        self.terminal.connect("map", lambda *_: GLib.idle_add(self.focus_if_visible))
        if show_files:
            self.files_button = button(tr("원격 파일"), lambda: self.toggle_files(show_files), "primary")
            toolbar.pack_start(self.files_button, False, False, 0)
        for caption, action in (
            (tr("명령어 기록"), self.history), (tr("검색"), self.search), (tr("복사"), self.copy), (tr("붙여넣기"), self.paste),
            (tr("글자 −"), lambda: self.zoom(-0.1)), (tr("글자 +"), lambda: self.zoom(0.1)),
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
        app = window.get_application()
        self.apply_theme(app.theme if isinstance(app, Harbor) else themes.current())
        self.terminal.add_events(Gdk.EventMask.SCROLL_MASK | Gdk.EventMask.SMOOTH_SCROLL_MASK)
        self.terminal.connect("key-press-event", self.terminal_key)
        self.terminal.connect("contents-changed", self.read_command)
        self.terminal.connect("key-release-event", self.release_control)
        self.terminal.connect("focus-out-event", self.release_control)
        self.terminal.connect("scroll-event", self.terminal_scroll)
        self.terminal.connect("button-press-event", self.terminal_menu)
        self.terminal.connect("child-exited", self.exited)
        self.retry_job = None
        self.connected = False
        self.password = password
        self.retries = 0
        self.spawn()

    def spawn(self):
        self.retry_job = None
        if self.closed:
            return False
        if self.retries and not self.window.get_application().check_key(self.host):
            self.set_status(tr("개인 키를 열 수 없습니다"))
            return False
        self.set_status(tr("연결 중…"))
        host, password = self.host, self.password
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

    def apply_theme(self, theme):
        def rgba(value):
            color = Gdk.RGBA()
            color.parse(value)
            return color

        dark = ("#24343b", "#ee777e", "#94dba4", "#e9cb80", "#7aabf5", "#d1a3ed", "#76d8d3", "#dce9ed",
                "#8798ac", "#ffa7aa", "#b8f4c6", "#ffe3a4", "#abcaff", "#eacbff", "#a3efee", "#ffffff")
        light = ("#172637", "#aa2338", "#12613c", "#835219", "#2358aa", "#813e89", "#0b616c", "#646b75",
                 "#526079", "#bf2537", "#19754c", "#93631d", "#2966be", "#914797", "#047687", "#78828e")
        self.terminal.set_colors(rgba(theme.ink), rgba(theme.page if theme.dark else theme.panel),
                                 [rgba(color) for color in (dark if theme.dark else light)])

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
            self.split.pack2(browser.page, resize=True, shrink=True)
            browser.page.set_size_request(360, -1)
            self.split.set_position(max(170, self.split.get_allocated_width() - 680))
            browser.page.show_all()
            browser.page.set_no_show_all(True)
        elif browser.page.get_visible():
            browser.page.hide()
        else:
            browser.page.show()
        self.files_button.set_label(tr("파일 패널 닫기") if browser.page.get_visible() else tr("원격 파일"))

    def focus_if_visible(self):
        # List activation can restore focus to the host row after the tab opens.
        if not self.closed and self.terminal.get_mapped() and not Gtk.grab_get_current():
            self.terminal.grab_focus()
        return GLib.SOURCE_REMOVE

    def focus_after_open(self):
        # GtkListBox activates on the second press, then refocuses the row on release.
        if self.closed or not self.terminal.get_mapped():
            return GLib.SOURCE_REMOVE
        pointer = self.window.get_display().get_default_seat().get_pointer()
        if pointer and self.window.get_window().get_device_position(pointer)[3] & Gdk.ModifierType.BUTTON1_MASK:
            return GLib.SOURCE_CONTINUE
        return self.focus_if_visible()

    def askpass(self, mode, prompt, stopped):
        finished = threading.Event()
        answers = []

        def ask():
            if not stopped.is_set():
                if mode == "confirm" or "Are you sure you want to continue connecting" in prompt:
                    approved = notice(self.window, tr("SSH 서버 키 확인"), prompt, confirm=True)
                    answers.append("yes" if approved else None)
                else:
                    result = fields(self.window, tr("SSH 인증"), [(prompt.strip(), "", "secret")])
                    answers.append(result[0] if result else None)
            GLib.idle_add(self.focus_if_visible)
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
        self.status_detail = detail
        text = f"{self.host_name} · {detail}" if detail else self.host_name
        self.status.set_text(text)
        self.status.set_tooltip_text(text)

    def spawned(self, terminal, pid, error, _data):
        if error:
            self.control_dir.cleanup()
            self.stop_prompt()
            self.set_status(tr("실행 오류 · {0}", error.message))
            return
        if self.closed:
            self.terminate(pid)
            return
        self.pid = pid
        self.set_status()
        GLib.idle_add(self.focus_if_visible)
        GLib.timeout_add(200, self.wait_for_master)

    def wait_for_master(self):
        if self.closed or not self.pid:
            return GLib.SOURCE_REMOVE
        if not self.control_path.is_socket():
            return GLib.SOURCE_CONTINUE
        self.retries = 0
        self.connected = True
        path = self.control_path
        self.monitor = server_usage.start(
            lambda: server_usage.via_master(path, bool(self.dashboard.popup)),
            lambda text, sample: GLib.idle_add(self.show_usage, text, sample, path), detailed=True)
        return GLib.SOURCE_REMOVE

    def open_dashboard(self):
        if self.dashboard.popup:
            self.dashboard.popup.window.present()
        elif not self.closed:
            DashboardWindow(self)

    def show_usage(self, text, sample, path):
        if not self.closed and self.monitor and path == self.control_path:
            self.usage.set_label(text)
            self.dashboard.update(sample)
        return GLib.SOURCE_REMOVE

    def stop_monitor(self):
        self.log.pending.clear()
        if self.log.window:
            self.log.window.destroy()
        self.dashboard.stop()
        if self.monitor:
            self.monitor.set()
            self.monitor = None

    def exited(self, terminal, status):
        self.stop_monitor()
        self.usage.set_label(server_usage.EMPTY)
        self.control_dir.cleanup()
        self.stop_prompt()
        self.pid = None
        code = os.waitstatus_to_exitcode(status)
        if not self.closed and code == 255 and self.retries < 3 and (self.retries or self.connected):
            delay = (3, 6, 12)[self.retries]
            self.retries += 1
            self.set_status(tr("재접속 대기 · {0}초 ({1}/3)", delay, self.retries))
            self.retry_job = GLib.timeout_add_seconds(delay, self.spawn)
        else:
            self.set_status(tr("연결 종료 · 종료 코드 {0}", code))
        self.connected = False

    @staticmethod
    def terminate(pid):
        if pid and pid > 0:
            try:
                os.kill(pid, signal.SIGHUP)
            except ProcessLookupError:
                pass

    def close(self):
        self.stop_monitor()
        if self.file_browser:
            self.file_browser.close()
        self.stop_prompt()
        self.closed = True
        if self.retry_job:
            GLib.source_remove(self.retry_job)
            self.retry_job = None
        self.password = None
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
                notice(self.window, tr("글자 크기 저장 실패"), error)
            self.terminal.set_font_scale(scale)
        self.terminal.grab_focus()

    def copy(self):
        if self.terminal.get_has_selection():
            self.terminal.copy_clipboard_format(Vte.Format.TEXT)
            self.window.get_application().policy.copied()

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
            (tr("복사"), self.copy, self.terminal.get_has_selection()),
            (tr("붙여넣기"), self.paste, True),
            (tr("전체 선택"), self.terminal.select_all, True),
            (tr("검색"), self.search, True),
            (tr("글자 크기 늘리기"), lambda: self.zoom(0.1), True),
            (tr("글자 크기 줄이기"), lambda: self.zoom(-0.1), True),
            (tr("글자 크기 초기화"), lambda: self.zoom(1.0 - self.terminal.get_font_scale()), True),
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
        if event.keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and self.can_run_command():
            self.log.watch(widget.get_cursor_position()[1])
        if event.state & Gdk.ModifierType.CONTROL_MASK and event.keyval == Gdk.KEY_k:
            return self.window.get_application().quick_key(widget, event)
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
            if key == Gdk.KEY_h:
                self.history()
                return True
            if key == Gdk.KEY_f:
                self.search()
                return True
        return False

    def read_command(self, terminal):
        if not self.log.pending:
            return
        current = terminal.get_cursor_position()[1]
        while self.log.pending:
            row = self.log.pending[0][0]
            if current == row:
                break
            if current < row:
                self.log.pending.clear()
                break
            end = terminal.get_column_count()-1
            if hasattr(terminal, "get_text_range_format"):
                result = terminal.get_text_range_format(Vte.Format.TEXT, row, 0, row, end)
            else:
                result = terminal.get_text_range(row, 0, row, end, None, None)
            self.log.finish((result if isinstance(result, str) else result[0]) or "")

    def history(self):
        log = self.log
        if log.window:
            log.window.present()
            return
        app = self.window.get_application()
        win = log.window = Gtk.Window(title=f'{tr("명령어 기록")} · {self.host_name}',
                                      transient_for=self.window, destroy_with_parent=True)
        win.set_default_size(820, 490)
        win.connect("destroy", lambda *_: setattr(log, "window", None))
        body = margins(box(True, 12), 16)
        win.add(body)
        top = box()
        body.pack_start(top, False, False, 0)
        query = Gtk.SearchEntry(placeholder_text=tr("명령어 검색"))
        top.pack_start(query, True, True, 0)
        stars = Gtk.ToggleButton(label="★ " + tr("즐겨찾기"))
        top.pack_start(stars, False, False, 0)
        top.pack_start(label(tr("보관 기간"), "muted"), False, False, 0)
        period = Gtk.ComboBoxText()
        for title in history.choices():
            period.append_text(title)
        period.set_active(history.DAYS.index(log.days))
        top.pack_start(period, False, False, 0)
        model = Gtk.ListStore(str, str, str)
        table = Gtk.TreeView(model=model, enable_search=False)
        for i, title in enumerate(("★", tr("명령"), tr("실행 시각"))):
            renderer = Gtk.CellRendererText(ypad=8)
            if i == 1:
                renderer.set_property("ellipsize", Pango.EllipsizeMode.END)
                renderer.set_property("family", "Monospace")
            col = Gtk.TreeViewColumn(title, renderer, text=i)
            col.set_expand(i == 1)
            table.append_column(col)
        body.pack_start(scroll(table), True, True, 0)
        preview = Gtk.Entry(editable=False)
        body.pack_start(preview, False, False, 0)
        def selected(selection):
            _, row = selection.get_selected()
            preview.set_text(model[row][1] if row else "")
        table.get_selection().connect("changed", selected)
        status = label("", "muted")
        body.pack_start(status, False, False, 0)
        actions = box()
        body.pack_start(actions, False, False, 0)
        def refresh(*_):
            if period.get_active() != history.DAYS.index(log.days):
                period.set_active(history.DAYS.index(log.days))
            rows = log.rows(query.get_text(), stars.get_active())
            previous = preview.get_text()
            model.clear()
            for cmd, when, star in rows:
                model.append(["★" if star else "☆", cmd, when])
            if rows:
                index = next((i for i,r in enumerate(rows) if r[0] == previous), 0)
                table.get_selection().select_path(Gtk.TreePath.new_from_indices([index]))
            status.set_text(log.error or (tr("더블클릭으로 입력 · 실행은 Enter") if rows else tr("표시할 명령어가 없습니다.")))
        def act(index):
            _, it = table.get_selection().get_selected()
            cmd = model[it][1] if it else ""
            if not cmd and index < 5:
                return
            try:
                if index == 1:
                    app.clip.set_text(cmd, -1)
                    app.policy.copied()
                    return
                if index == 2:
                    if self.can_run_command() and history.allowed(cmd):
                        win.destroy()
                        app.tabs.set_current_page(app.tabs.page_num(self.page))
                        self.terminal.feed_child(cmd.encode())
                        self.window.present()
                        self.terminal.grab_focus()
                    return
                if index == 3:
                    app.edit_snippet(preset=cmd)
                    return
                days = history.DAYS[period.get_active()]
                if index == 6 and days == log.days:
                    return
                if index == 5 or (index == 6 and days == -1):
                    if not notice(win, tr("명령어 기록"), tr("이 호스트의 Harbor 기록을 모두 삭제할까요?"), True):
                        period.set_active(history.DAYS.index(log.days))
                        return
                log.change({0:"star",4:"delete",5:"clear",6:"settings"}[index], cmd, days)
            except (OSError, ValueError) as exc:
                period.set_active(history.DAYS.index(log.days))
                notice(win, tr("명령어 기록"), exc)
        for i, caption in enumerate(history.captions()):
            actions.pack_start(button(caption, lambda n=i: act(n), "primary" if i==2 else None), True, True, 0)
        log.refresh = refresh
        win.connect("destroy", lambda *_: setattr(log, "refresh", None))
        period.connect("changed", lambda *_: act(6))
        stars.connect("toggled", refresh)
        query.connect("changed", refresh)
        query.connect("activate", lambda *_: act(2))
        table.connect("row-activated", lambda *_: act(2))
        win.connect("key-press-event", lambda _, e: (win.destroy() or True) if e.keyval == Gdk.KEY_Escape else False)
        refresh()
        win.show_all()
        query.grab_focus()

    def search(self):
        result = fields(self.window, tr("터미널 검색"), [(tr("검색어"), "", "text")])
        if result and result[0]:
            pattern = GLib.regex_escape_string(result[0])
            regex = Vte.Regex.new_for_search(pattern, -1, 0x00000400)
            self.terminal.search_set_regex(regex, 0)
            self.terminal.search_set_wrap_around(True)
            if not self.terminal.search_find_previous():
                notice(self.window, tr("터미널 검색"), tr("일치하는 텍스트가 없습니다."))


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
        if getattr(self, "guard", None):
            self.window.present()
            return
        if self.get_active_window():
            self.get_active_window().present()
            return
        self.window = Gtk.ApplicationWindow(application=self, title="Harbor SSH")
        self.window.set_default_size(1180, 750)
        self.window.maximize()
        self.css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), self.css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.root = box(True, 0)
        self.pages = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE)
        self.pages.add_named(self.root, "workspace")
        self.window.add(self.pages)
        self.sessions = {}
        self.mode = "hosts"
        self.favorite_only = False
        try:
            self.vault = Vault()
        except OSError as exc:
            notice(self.window, tr("저장소를 열 수 없습니다.\n{0}", exc), "")
            self.window.destroy()
            return
        self.policy = protection.Policy(self.vault)
        self.window.connect("key-press-event", self.quick_key)
        self.window.connect("delete-event", self.before_close)
        self.clip = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        for signal_name in ("key-press-event", "button-press-event", "scroll-event"):
            GObject.add_emission_hook(Gtk.Widget, signal_name, self.activity)
        GObject.add_emission_hook(Gtk.Widget, "map", self.cover_new)
        GLib.timeout_add_seconds(1, self.protection_tick)
        self.apply_theme(themes.current())
        try:
            self.vault.read()
        except (OSError, ValueError) as error:
            self.root.add(margins(label(tr("저장소를 열 수 없습니다.\n{0}", error)), 30))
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
                notice(self.window, tr("업데이트 확인 실패"), error)
            return
        self.available_update = update
        self.install_action.set_enabled(bool(update) and not self.installing_update)
        if update is None:
            if self.notified_version:
                self.withdraw_notification("harbor-update")
                self.notified_version = None
            if manual:
                notice(self.window, tr("업데이트 확인"), tr("설치할 새 안정 버전이 없습니다. 현재 버전은 v{0}입니다.", VERSION))
            return
        if self.notified_version != update.version:
            alert = Gio.Notification.new(tr("Harbor SSH 업데이트"))
            alert.set_body(tr("v{0}을 설치할 수 있습니다.", update.version))
            icon = ROOT / "harbor-ssh.png"
            alert.set_icon(Gio.FileIcon.new(Gio.File.new_for_path(str(icon))) if icon.is_file()
                           else Gio.ThemedIcon.new("harbor-ssh"))
            alert.set_default_action("app.install-update")
            alert.add_button(tr("업데이트"), "app.install-update")
            self.send_notification("harbor-update", alert)
            self.notified_version = update.version
        if manual and notice(self.window, tr("Harbor SSH 업데이트"), tr("v{0}으로 업데이트하시겠습니까?", update.version), True):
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
            notice(self.window, tr("업데이트 다운로드 실패"), error)
            return
        try:
            Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)
        except GLib.Error as error:
            notice(self.window, tr("패키지 설치 창을 열 수 없습니다"), f"{error.message}\n\n{path}")

    def privacy(self):
        dialog = Gtk.Dialog(title=tr("개인정보 처리방침"), transient_for=self.window, modal=True)
        dialog.set_default_size(680, 540)
        dialog.add_button(tr("닫기"), Gtk.ResponseType.CLOSE)
        view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        view.get_buffer().set_text(i18n.privacy_text())
        dialog.get_content_area().pack_start(scroll(margins(view, 18)), True, True, 0)
        dialog.show_all()
        dialog.run()
        dialog.destroy()

    def open_project_link(self, url):
        try:
            Gio.AppInfo.launch_default_for_uri(url, None)
        except GLib.Error as error:
            notice(self.window, tr("링크 열기 실패"), error.message)

    def apply_theme(self, theme):
        self.theme = theme
        Gtk.Settings.get_default().set_property("gtk-application-prefer-dark-theme", theme.dark)
        colors = {k: v for k, v in vars(theme).items() if str(v).startswith("#")}
        colors["on_accent"] = theme.page if theme.dark else "#ffffff"
        definitions = "".join(f"@define-color {k} {v};\n" for k, v in colors.items())
        self.css.load_from_data((definitions + (ROOT / "style.css").read_text()).encode())
        for session in self.sessions.values():
            if isinstance(session, TerminalSession):
                session.apply_theme(theme)
                if session.dashboard.popup:
                    session.dashboard.popup.refresh()
        self.root.queue_draw()

    def choose_language(self):
        dialog = Gtk.Dialog(title=i18n.title(), transient_for=self.window, modal=True)
        choices = margins(box(True, 6), 14)
        dialog.get_content_area().add(choices)
        for index, (code, name) in enumerate(i18n.LANGUAGES.items()):
            item = button(name, lambda response=index: dialog.response(response),
                          "primary" if code == i18n.LANGUAGE else None)
            item.set_size_request(240, -1)
            choices.add(item)
        dialog.show_all()
        response = dialog.run()
        dialog.destroy()
        if response >= 0:
            self.change_language(list(i18n.LANGUAGES)[response])

    def change_language(self, code):
        try:
            i18n.save(code)
        except OSError as error:
            notice(self.window, tr("언어 설정을 저장하지 못했습니다."), error)
            return
        translate_widgets(self.root)
        translate_widgets(self.menu_contents)
        self.language_label.set_text(i18n.title())
        self.home_tab.set_text(tr("홈"))
        self.empty_label.set_text(tr("표시할 항목이 없습니다."))
        self.refresh_group_filter()
        self.items.invalidate_headers()
        self.update_navigation()
        self.refresh_home()
        for session in self.sessions.values():
            session.close_button.set_tooltip_text(tr("연결 닫기"))
            if isinstance(session, TerminalSession):
                session.set_status(i18n.current(session.status_detail))
                session.usage.set_tooltip_text(dashboard.title())
                if session.dashboard.popup:
                    session.dashboard.popup.refresh()
                browser = session.file_browser
                if hasattr(session, "files_button"):
                    shown = browser and browser.page.get_visible()
                    session.files_button.set_label(tr("파일 패널 닫기") if shown else tr("원격 파일"))
            else:
                browser = session
            if browser:
                browser.translate()

    def choose_theme(self):
        dialog = Gtk.Dialog(title=tr("테마 선택"), transient_for=self.window, modal=True)
        dialog.add_button(tr("닫기"), Gtk.ResponseType.CLOSE)
        choices = margins(box(True, 6), 14)
        dialog.get_content_area().add(choices)
        for key, theme in themes.THEMES.items():
            item = Gtk.Button()
            item.set_size_request(270, -1)
            row = box(spacing=12)
            swatch = Gtk.DrawingArea()
            swatch.set_size_request(62, 26)

            def paint(widget, ctx, palette=theme):
                for index, color in enumerate((palette.page, palette.tint, palette.accent)):
                    ctx.set_source_rgb(*rgb(color))
                    ctx.rectangle(index * 20, (widget.get_allocated_height() - 22) / 2, 20, 22)
                    ctx.fill()

            swatch.connect("draw", paint)
            row.pack_start(swatch, False, False, 0)
            row.pack_start(label(i18n.current(theme.name)), True, True, 0)
            check = label("✓" if theme == self.theme else "")
            row.pack_end(check, False, False, 0)
            item.add(row)
            item.check = check

            def select(widget, selected=key):
                try:
                    self.apply_theme(themes.save(selected))
                except OSError as error:
                    notice(dialog, tr("테마 저장 실패"), error)
                    return
                for other in choices.get_children():
                    other.check.set_text("✓" if other == widget else "")

            item.connect("clicked", select)
            choices.add(item)
        dialog.show_all()
        dialog.run()
        dialog.destroy()

    def export_profiles(self):
        if not self.vault.data["hosts"]:
            notice(self.window, profiles.export_text(), tr("내보낼 호스트가 없습니다."))
            return
        result = fields(self.window, profiles.export_text(), [
            (tr("암호 (8자 이상)"), "", "secret"), (tr("암호 확인"), "", "secret"), (profiles.include_text(), False, "check")
        ], description=profiles.help_text())
        if not result:
            return
        password, repeat, include = result
        try:
            profiles.validate_password(password, repeat)
            path = choose(self.window, profiles.export_text(), Gtk.FileChooserAction.SAVE, "Harbor.harbor")
            if path and not Path(path).suffix:
                path += ".harbor"
                if Path(path).exists() and not notice(self.window, profiles.export_text(), tr("{0} 파일을 덮어쓸까요?", path), True):
                    return
            if path:
                count = profiles.export_file(self.vault, path, password, repeat, credentials.lookup if include else None)
                notice(self.window, profiles.export_text(), tr("호스트 {0}개를 암호화하여 저장했습니다.", count))
        except (OSError, ValueError, credentials.CredentialError) as error:
            notice(self.window, tr("내보내기 실패"), error)

    def import_profiles(self):
        path = choose(self.window, profiles.import_text(), Gtk.FileChooserAction.OPEN)
        if not path:
            return
        result = fields(self.window, profiles.import_text(), [(tr("내보내기 암호"), "", "secret")])
        if not result:
            return
        try:
            groups, additions, prompt = profiles.import_plan(self.vault, profiles.read_file(path, result[0]))
            if not additions:
                notice(self.window, profiles.import_text(), tr("모든 호스트가 이미 등록되어 있습니다."))
                return
            if notice(self.window, profiles.import_text(), prompt, True):
                profiles.merge(self.vault, groups, additions, credentials.store, credentials.clear)
                self.refresh_group_filter("")
                self.filter.set_text("")
                self.navigate("hosts", False)
        except (OSError, ValueError, credentials.CredentialError) as error:
            notice(self.window, tr("가져오기 실패"), error)

    def copy_event(self, widget, *_):
        self.policy.copied()
        return True

    def activity(self, widget, *_):
        self.policy.touch()
        return True

    def cover_new(self, widget, *_):
        if isinstance(widget, (Gtk.Entry, Gtk.TextView)) and not getattr(widget, "_clip_hook", False):
            widget._clip_hook = True
            widget.connect("copy-clipboard", self.copy_event)
            widget.connect("cut-clipboard", self.copy_event)
        if (self.policy.locked and isinstance(widget, Gtk.Window) and widget != self.window
                and widget is not getattr(self, "quit_dialog", None)):
            if isinstance(widget, Gtk.Dialog):
                GLib.idle_add(widget.response, Gtk.ResponseType.CANCEL)
            self.cover(widget)
        return True

    def cover(self, window):
        if window in self.covered or window.get_window_type() == Gtk.WindowType.POPUP:
            return
        modal = window.get_modal()
        self.covered[window] = modal
        if not getattr(window, "_harbor_cover_hook", False):
            window._harbor_cover_hook = True
            window.connect("destroy", lambda w: self.covered.pop(w, None))
        if modal:
            window.set_modal(False)
        window.hide()

    def protection_tick(self):
        if self.policy.expired():
            self.clip.clear()
            self.policy.expiry = None
        if self.policy.due():
            self.screen_lock()
        return True

    def screen_lock(self):
        if self.policy.locked or not self.vault.cipher:
            return
        if self.policy.expiry:
            self.clip.clear()
        self.policy.expiry = None
        self.covered = {}
        self.previous_focus = self.window.get_focus()
        self.policy.locked = True
        self.root.set_sensitive(False)
        for window in Gtk.Window.list_toplevels():
            if window != self.window and window.get_visible():
                self.cover(window)
        self.render_lock()
        self.window.present()

    def resume_workspace(self):
        self.policy.locked = False
        self.root.set_sensitive(True)
        self.pages.set_visible_child(self.root)
        self.guard.destroy()
        self.guard = None
        if self.previous_focus and self.previous_focus.get_mapped():
            self.previous_focus.grab_focus()
        for window, modal in list(self.covered.items()):
            window.set_modal(modal)
            window.show()
        self.covered.clear()

    def protection_settings(self):
        minutes, seconds = self.policy.settings()
        def choices(value, options):
            return str(value), [(str(n), str(n)) for n in options]
        result = fields(self.window, tr("자동 잠금 및 클립보드"), [
            (tr("미사용 잠금 (분)"), choices(minutes, protection.IDLE), "choice"),
            (tr("클립보드 삭제 (초)"), choices(seconds, protection.CLIP), "choice")],
            description=protection.instructions())
        if result:
            try:
                self.policy.configure(*map(int, result))
                if int(result[0]) and not self.vault.cipher:
                    self.security()
            except OSError as exc:
                notice(self.window, tr("저장 실패"), exc)

    def trusted_servers(self):
        title = tr("서버 신뢰 관리")
        try:
            rows = protection.trusted()
            if not rows:
                notice(self.window, title, tr("등록된 서버 키가 없습니다."))
                return
            choices = [(str(i), name) for i, (name, _) in enumerate(rows)]
            result = fields(self.window, title, [(tr("신뢰 해제"), ("0", choices), "choice")])
            if result:
                name, line = rows[int(result[0])]
                if notice(self.window, title, protection.revoke_text(name), True):
                    protection.forget(line)
        except OSError as exc:
            notice(self.window, title, exc)

    def app_menu(self):
        trigger = Gtk.MenuButton(label="HARBOR / SSH  ▾")
        trigger.get_style_context().add_class("brand")
        popover = Gtk.Popover.new(trigger)
        popover.set_position(Gtk.PositionType.BOTTOM)
        # A natural-height column keeps the last row flush even on first map.
        actions = margins(box(True, 1), 6)
        self.menu_contents = actions
        popover.add(actions)

        def run(callback):
            popover.popdown()
            callback()

        for title, icon, callback in (
            (i18n.title(), "preferences-desktop-locale-symbolic", self.choose_language),
            (tr("매뉴얼"), "help-browser-symbolic", lambda: self.open_project_link(i18n.manual_url())),
            (tr("테마 선택"), "applications-graphics-symbolic", self.choose_theme),
            (tr("잠금"), "system-lock-screen-symbolic", self.lock),
            (tr("자동 잠금 및 클립보드"), "preferences-system-symbolic", self.protection_settings),
            (tr("서버 신뢰 관리"), "security-high-symbolic", self.trusted_servers),
            (profiles.export_text(), "document-save-symbolic", self.export_profiles),
            (profiles.import_text(), "document-open-symbolic", self.import_profiles),
            (None, None, None),
            (tr("업데이트 확인"), "view-refresh-symbolic", lambda: self.check_updates(manual=True)),
            (tr("업데이트 설치"), "folder-download-symbolic", self.install_update),
            (tr("개인정보 처리방침"), "dialog-information-symbolic", self.privacy),
            (tr("GitHub 저장소 열기"), "web-browser-symbolic", lambda: self.open_project_link(updater.REPOSITORY)),
            (tr("릴리스 보기"), "document-open-recent-symbolic", lambda: self.open_project_link(updater.RELEASES)),
            (tr("Harbor SSH 정보"), "help-about-symbolic", lambda: notice(self.window, "Harbor SSH", tr("버전 v{0}", VERSION))),
            (None, None, None),
            (tr("종료"), "application-exit-symbolic", self.window.close),
        ):
            if title is None:
                actions.pack_start(Gtk.Separator(), False, False, 3)
                continue
            item = Gtk.Button()
            item.get_style_context().add_class("menu-action")
            row = box(spacing=12)
            row.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.MENU), False, False, 0)
            caption = label(title)
            if callback == self.choose_language:
                self.language_label = caption
            row.pack_start(caption, True, True, 0)
            item.add(row)
            item.connect("clicked", lambda _, invoke=callback: run(invoke))
            if callback == self.install_update:
                self.install_action.bind_property("enabled", item, "sensitive", GObject.BindingFlags.SYNC_CREATE)
            actions.pack_start(item, False, False, 0)
        actions.show_all()
        trigger.set_popover(popover)
        return trigger

    def draw_scene(self, widget, ctx):
        ctx.translate((widget.get_allocated_width() - 320) / 2, 0)
        ctx.set_line_width(2)
        ctx.set_line_cap(1)
        for kind, color, points in themes.harbor_scene(self.theme):
            ctx.set_source_rgb(*rgb(color))
            if kind == "oval":
                x, y, right, bottom = points
                ctx.arc((x + right) / 2, (y + bottom) / 2, (right - x) / 2, 0, 6.284)
            else:
                ctx.move_to(*points[:2])
                for i in range(2, len(points), 2):
                    ctx.line_to(*points[i:i+2])
            if kind == "line":
                ctx.stroke()
            else:
                ctx.fill()

    def home_page(self):
        page = box(True, 14)
        page.get_style_context().add_class("home")
        page.set_halign(Gtk.Align.CENTER)
        page.set_valign(Gtk.Align.CENTER)
        art = Gtk.DrawingArea()
        art.set_size_request(320, 168)
        art.connect("draw", self.draw_scene)
        page.add(art)
        self.home_title = label("", "heading")
        self.home_detail = label("", "muted")
        for text in (self.home_title, self.home_detail):
            text.set_xalign(0.5)
            text.set_max_width_chars(40)
            text.set_ellipsize(Pango.EllipsizeMode.END)
            page.add(text)
        actions = box(spacing=10)
        actions.set_halign(Gtk.Align.CENTER)
        self.home_primary = button("", lambda: self.connect_selected(False) if self.home_host() else self.edit_host(),
                                   "primary")
        self.home_secondary = button("", lambda: self.connect_selected(True) if self.home_host() else self.import_profiles())
        actions.add(self.home_primary)
        actions.add(self.home_secondary)
        page.pack_start(actions, False, False, 8)
        self.items.connect("row-selected", lambda *_: self.refresh_home())
        self.refresh_home()
        return page

    def home_host(self):
        return self.selected() if self.mode == "hosts" else None

    def refresh_home(self):
        host = self.home_host()
        title, detail = themes.home_text(host, self.vault.data["hosts"])
        self.home_title.set_text(title)
        self.home_detail.set_text(detail)
        self.home_primary.set_label(tr("SSH 연결") if host else tr("호스트 추가"))
        self.home_secondary.set_label(tr("SFTP 열기") if host else tr("접속 정보 가져오기"))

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
        card.pack_start(label(tr("작업공간 잠금 해제"), "heading"), False, False, 0)
        entry = Gtk.Entry(visibility=False, placeholder_text=tr("앱 비밀번호"))
        error = label("", "form-error")
        error.set_no_show_all(True)

        def unlock():
            try:
                if self.policy.locked:
                    if not self.vault.verify(entry.get_text()):
                        raise InvalidToken
                else:
                    self.vault.read(entry.get_text())
            except InvalidToken:
                error.set_text(tr("비밀번호가 일치하지 않습니다."))
                error.show()
                entry.set_text("")
                return
            except (OSError, ValueError) as exc:
                error.set_text(str(exc))
                error.show()
                return
            entry.set_text("")
            self.policy.touch()
            if self.policy.locked:
                self.resume_workspace()
            else:
                self.render()

        entry.connect("activate", lambda _: unlock())
        card.pack_start(label(tr("앱 비밀번호"), "muted"), False, False, 0)
        card.pack_start(entry, False, False, 0)
        card.pack_start(button(tr("잠금 해제"), unlock, "primary"), False, False, 0)
        card.pack_start(error, False, False, 0)
        if self.policy.locked:
            self.guard = card
            self.pages.add_named(card, "lock")
            card.show_all()
            self.pages.set_visible_child(card)
        else:
            self.root.pack_start(card, True, True, 0)
            self.root.show_all()
        entry.grab_focus()

    def quick_key(self, _, event):
        if (hasattr(self, "filter") and not self.policy.locked and self.vault.data is not None and event.state & Gdk.ModifierType.CONTROL_MASK
                and Gdk.keyval_to_lower(event.keyval) == Gdk.KEY_k):
            self.navigate("hosts", False)
            self.group_filter.set_active(0)
            self.filter.grab_focus()
            self.filter.select_region(0, -1)
            return True
        return False

    def quick_enter(self, entry):
        if self.mode == "hosts" and entry.get_text().strip():
            self.update_list()
            first = self.items.get_row_at_index(0)
            if first:
                self.connect_host(first.record, False)

    def render_main(self):
        appbar = box()
        appbar.get_style_context().add_class("appbar")
        top = margins(box(spacing=8), 12)
        appbar.pack_start(top, True, True, 0)
        top.pack_start(self.app_menu(), False, False, 0)
        top.pack_start(box(), True, True, 0)
        top.pack_start(button(tr("테마"), self.choose_theme, "flat"), False, False, 0)
        top.pack_start(button(tr("공통 명령 실행"), self.batch_command, "flat"), False, False, 0)
        top.pack_start(button(tr("빠른 접속"), lambda: self.edit_host(quick=True), "primary"), False, False, 0)
        top.pack_start(button(tr("보안 설정"), self.security), False, False, 0)
        lock = button(tr("잠금"), self.lock)
        lock.set_sensitive(bool(self.vault.cipher))
        self.lock_button = lock
        top.pack_start(lock, False, False, 0)
        self.root.pack_start(appbar, False, False, 0)
        layout = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True)
        self.root.pack_start(layout, True, True, 0)
        rail = margins(box(True, 12), 15)
        rail.set_size_request(315, -1)
        nav = box(True, 8)
        toggle = box(spacing=6)
        self.nav_buttons = {}
        for caption, mode, favorite in ((tr("호스트"), "hosts", False), (tr("즐겨찾기"), "hosts", True),
                                        (tr("스니펫"), "snippets", False)):
            tab = button(caption, lambda m=mode, f=favorite: self.navigate(m, f))
            self.nav_buttons[mode, favorite] = tab
            toggle.pack_start(tab, True, True, 0)
        nav.pack_start(toggle, False, False, 0)
        self.filter = Gtk.SearchEntry(placeholder_text=tr("이름, 주소, 그룹 검색"))
        self.filter.connect("activate", self.quick_enter)
        self.filter.connect("search-changed", lambda _: self.update_list())
        nav.pack_start(self.filter, False, False, 0)
        rail.pack_start(nav, False, False, 0)
        self.group_controls = box()
        self.group_filter = Gtk.ComboBoxText()
        self.group_filter_handler = self.group_filter.connect("changed", lambda _: self.update_list())
        self.group_controls.pack_start(self.group_filter, True, True, 0)
        self.group_controls.pack_start(button(tr("그룹 관리"), self.manage_groups), False, False, 0)
        rail.pack_start(self.group_controls, False, False, 0)
        self.section = label("", "eyebrow")
        rail.pack_start(self.section, False, False, 0)
        self.items = Gtk.ListBox(selection_mode=Gtk.SelectionMode.SINGLE, activate_on_single_click=False)
        self.empty_label = label(tr("표시할 항목이 없습니다."), "muted")
        self.items.set_placeholder(margins(self.empty_label, 12))
        self.items.set_header_func(self.update_group_header)
        self.items.connect("row-activated", lambda _, row: self.activate_item(row.record))
        self.items.connect("button-press-event", self.host_context_menu)
        rail.pack_start(scroll(self.items), True, True, 0)
        self.add_button = button("", lambda: self.edit_host() if self.mode == "hosts" else self.edit_snippet(), "primary")
        rail.pack_start(self.add_button, False, False, 0)
        actions = box()
        actions.pack_start(button(tr("편집"), self.edit_selected), True, True, 0)
        actions.pack_start(button(tr("삭제"), self.delete_selected), True, True, 0)
        rail.pack_start(actions, False, False, 0)
        self.host_actions = box()
        for caption, action in (("SSH", lambda: self.connect_selected(False)), ("SFTP", lambda: self.connect_selected(True)),
                                ("★", self.toggle_favorite), (tr("복제"), self.duplicate)):
            self.host_actions.pack_start(button(caption, action), True, True, 0)
        rail.pack_start(self.host_actions, False, False, 0)
        layout.pack1(rail, resize=False, shrink=False)
        self.tabs = Gtk.Notebook(scrollable=True)
        self.tabs.connect("button-press-event", self.tab_menu)
        layout.pack2(self.tabs, resize=True, shrink=False)
        welcome = self.home_page()
        self.home_tab = Gtk.Label(label=tr("홈"))
        self.tabs.append_page(welcome, self.home_tab)
        layout.set_position(345)
        self.root.show_all()
        self.refresh_group_filter()
        self.navigate(self.mode, self.favorite_only)

    def navigate(self, mode, favorite):
        self.mode, self.favorite_only = mode, favorite
        for key, widget in self.nav_buttons.items():
            context = widget.get_style_context()
            (context.add_class if key == (mode, favorite) else context.remove_class)("current")
        self.items.set_activate_on_single_click(mode == "snippets")
        self.update_navigation()
        self.update_list()

    def update_navigation(self):
        mode, favorite = self.mode, self.favorite_only
        self.section.set_text(tr("즐겨찾기") if favorite else tr("저장된 호스트") if mode == "hosts" else tr("명령 스니펫"))
        self.add_button.set_label(tr("+ 호스트 추가") if mode == "hosts" else tr("+ 스니펫 추가"))
        self.host_actions.set_visible(mode == "hosts")
        self.group_controls.set_visible(mode == "hosts")
        self.filter.set_placeholder_text(tr("이름, 주소, 그룹 검색") if mode == "hosts" else tr("이름 또는 명령 검색"))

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
                subtitle = f'{item["user"]}@{item["address"]} · {item["port"]}'
                name = ("★  " if item.get("favorite") else "") + item["name"]
            else:
                subtitle = item["command"].splitlines()[0]
                name = item["name"]
            if query not in (name + " " + subtitle + " " + item.get("group", "") + item.get("command", "")).casefold():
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
        self.refresh_home()

    def host_context_menu(self, view, event):
        if self.mode != "hosts" or event.button != 3:
            return False
        row = view.get_row_at_y(int(event.y))
        if row:
            view.select_row(row)
        host = row.record if row else None
        menu = Gtk.Menu()
        actions = [(tr("호스트 추가"), self.edit_host)]
        if host:
            favorite = tr("즐겨찾기 해제") if host.get("favorite") else tr("즐겨찾기 추가")
            actions.extend((
                (tr("호스트 편집"), self.edit_selected), (tr("삭제"), self.delete_selected),
                ("SSH", lambda: self.connect_selected(False)), ("SFTP", lambda: self.connect_selected(True)),
                (favorite, self.toggle_favorite), (tr("복제"), self.duplicate),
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
            row.set_header(margins(label(group or tr("그룹 없음"), "eyebrow"), 7))
        else:
            row.set_header(None)

    def refresh_group_filter(self, preferred=None):
        selected = preferred if preferred is not None else self.group_filter.get_active_id()
        self.group_filter.handler_block(self.group_filter_handler)
        self.group_filter.remove_all()
        self.group_filter.append("", tr("모든 그룹"))
        self.group_filter.append("group:", tr("그룹 없음"))
        for group in self.vault.group_names():
            self.group_filter.append(f"group:{group}", group)
        if selected is None or not self.group_filter.set_active_id(selected):
            self.group_filter.set_active(0)
        self.group_filter.handler_unblock(self.group_filter_handler)

    def manage_groups(self):
        dialog = Gtk.Dialog(title=tr("그룹 관리"), transient_for=self.window, modal=True)
        dialog.set_default_size(400, 300)
        dialog.add_button(tr("닫기"), Gtk.ResponseType.CLOSE)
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
                if not notice(dialog, tr("그룹 삭제"), tr("{0} 그룹의 호스트를 ‘그룹 없음’으로 옮깁니다.", original), True):
                    return
            else:
                result = fields(dialog, tr("그룹 추가") if operation == "add" else tr("그룹 이름 변경"),
                                [(tr("이름"), original or "", "text")])
                if result is None:
                    return
                name = result[0].strip()
            try:
                self.vault.change_group(original, name)
            except (ValueError, OSError) as error:
                notice(dialog, tr("그룹 저장 실패"), error)
                return
            active = self.group_filter.get_active_id()
            if original is not None and active == f"group:{original}":
                active = f"group:{name or ''}"
            self.refresh_group_filter(active)
            self.update_list()
            refresh(name)

        for caption, op in ((tr("추가"), "add"), (tr("이름 변경"), "rename"), (tr("삭제"), "delete")):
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
            notice(self.window, tr("저장 실패"), error)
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
                (tr("이름"), name, "text"), (tr("서버 주소"), address, "text"), (tr("포트"), port, "text"),
                (tr("사용자 ID"), user, "text"),
                (tr("인증"), (auth, [("password", tr("ID / 비밀번호")), ("key", tr("개인 키 파일"))]), "choice"),
                (tr("개인 키"), key, "file"),
                (tr("그룹"), (f"group:{group}", [("group:", tr("그룹 없음"))] +
                          [(f"group:{name}", name) for name in self.vault.group_names()]), "choice"),
                (tr("로컬 포워딩\n한 줄에 하나\n8888:localhost:80"), forward, "multiline"),
            ]
            if not quick:
                form.insert(5, (tr("새 비밀번호 (입력 시 저장)") if old_ref else tr("비밀번호 (입력 시 저장)"),
                                password, "secret"))
                if old_ref:
                    form.insert(6, (tr("저장된 비밀번호 삭제"), remove_password, "check"))
            result = fields(self.window, tr("빠른 SSH 접속") if quick else tr("호스트 설정"), form)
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
                    raise ValueError(tr("서버 주소, 사용자 ID 및 포트(1–65535)를 확인하세요."))
                key = str(Path(key).expanduser().absolute()) if key else ""
                if password and (auth != "password" or remove_password or any(char in password for char in "\r\n")):
                    raise ValueError(tr("비밀번호를 저장하려면 ID / 비밀번호 인증을 선택하고 삭제 항목을 해제하세요."))
                if auth == "key" and (not key or not Path(key).is_file()):
                    raise ValueError(tr("읽을 수 있는 개인 키 파일을 선택하세요."))
                if not profiles.valid_forward(forward):
                    raise ValueError(tr("로컬 포워딩을 로컬포트:대상주소:대상포트 형식으로 입력하세요."))
            except (ValueError, OSError) as error:
                notice(self.window, tr("호스트 설정 확인"), error)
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
                    notice(self.window, tr("비밀번호 저장 실패"), error)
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
            notice(self.window, tr("키링 비밀번호 삭제 실패"), error)

    def saved_password(self, host):
        if host["auth"] != "password" or not host.get("credential_id"):
            return None
        try:
            secret = credentials.lookup(host["credential_id"])
            if secret is not None:
                return secret
            message = tr("키링에 저장된 비밀번호 항목을 찾을 수 없습니다.")
        except credentials.CredentialError as error:
            message = str(error)
        notice(self.window, tr("비밀번호를 불러올 수 없습니다"), message + tr("\n이번 접속에서는 직접 입력하세요."))
        return None

    def edit_snippet(self, original=None, preset=""):
        item = original or {"command": preset}
        name, command = item.get("name", ""), item.get("command", "")
        while True:
            result = fields(self.window, tr("명령 스니펫"), [(tr("이름"), name, "text"), (tr("명령"), command, "multiline")])
            if not result:
                return
            name, command = [value.strip() for value in result]
            if name and command and not any(ord(char) < 32 and char not in "\n\t" for char in command):
                self.replace("snippets", original, dict(id=item.get("id", uuid.uuid4().hex), name=name, command=command))
                return
            notice(self.window, tr("명령 스니펫 확인"), tr("이름과 명령을 입력하세요. 제어 문자는 사용할 수 없습니다."))

    def edit_selected(self):
        record = self.selected()
        if record:
            (self.edit_host if self.mode == "hosts" else self.edit_snippet)(record)

    def delete_selected(self):
        record = self.selected()
        if record and notice(self.window, tr("저장된 항목 삭제"), record["name"], True):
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
            copy = dict(record, id=uuid.uuid4().hex, name=record["name"] + tr(" (복사본)"))
            copy.pop("credential_id", None)
            self.replace("hosts", None, copy)

    def activate_item(self, record):
        if self.mode == "hosts":
            self.connect_host(record, False)
            return
        command = record["command"]
        page = self.tabs.get_nth_page(self.tabs.get_current_page())
        terminal = self.sessions.get(page)
        if not isinstance(terminal, TerminalSession) or not terminal.can_run_command():
            self.clip.set_text(command, -1)
            self.policy.copied()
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
            notice(self.window, tr("공통 명령 실행"), tr("연결된 SSH 터미널이 없습니다."))
            return
        result = fields(self.window, tr("공통 명령 실행"), [(tr("명령"), "", "multiline")],
                        description=shell_prompt_note())
        if not result or not result[0].strip():
            return
        command = result[0].strip()
        try:
            payload = terminal_input(command).encode("utf-8")
        except ValueError as error:
            notice(self.window, tr("공통 명령 실행"), error)
            return
        targets = [terminal for terminal in targets if terminal.can_run_command()]
        if not targets:
            notice(self.window, tr("공통 명령 실행"), tr("대상 SSH 연결이 종료되었습니다."))
            return
        for terminal in targets:
            terminal.log.record(command)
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

    def check_key(self, host):
        return protection.check_key(host, lambda title, msg: notice(self.window, title, msg, True),
                                    lambda msg: notice(self.window, tr("개인 키 권한"), msg))

    def make_file_browser(self, host):
        if not self.check_key(host):
            return
        secret = self.saved_password(host)
        prompt = tr("서버 비밀번호") if host["auth"] == "password" else tr("키 암호 · 암호가 없으면 비워두기")
        def enter_password(retry=False):
            title = tr("저장된 비밀번호 인증 실패 · 다시 입력") if retry else f'SFTP · {host["name"]}'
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
            notice(self.window, tr("개인 키를 열 수 없습니다"), host["key"] or tr("호스트 편집에서 개인 키를 선택하세요."))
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
            if not self.check_key(host):
                return
            secret = self.saved_password(host)
            try:
                session = TerminalSession(self.window, host, self.vault, lambda: self.make_file_browser(host), secret)
            except OSError as error:
                notice(self.window, tr("SSH 인증 시작 실패"), error)
                return
        tab = box()
        name = host.get("name") or host["address"]
        title = label(themes.host_tab_title(name))
        tab.set_tooltip_text(f'{"SFTP" if sftp else "SSH"} · {name}')
        if sftp:
            tab.pack_start(Gtk.Image.new_from_icon_name("folder-symbolic", Gtk.IconSize.MENU), False, False, 0)
        tab.pack_start(title, True, True, 0)
        close = button("×", lambda: self.close_session(session), "tab-close")
        session.close_button = close
        close.set_tooltip_text(tr("연결 닫기"))
        tab.pack_start(close, False, False, 0)
        self.sessions[session.page] = session
        index = self.tabs.append_page(session.page, tab)
        self.tabs.set_tab_reorderable(session.page, True)
        session.page.show_all()
        tab.show_all()
        self.tabs.set_current_page(index)
        if isinstance(session, TerminalSession):
            GLib.timeout_add(35, session.focus_after_open)

    def tab_menu(self, tabs, event):
        if event.button != 3:
            return False
        for page, session in self.sessions.items():
            tab = tabs.get_tab_label(page)
            if not tab.get_mapped():
                continue
            x, y = tab.translate_coordinates(self.window, 0, 0)
            _, origin_x, origin_y = self.window.get_window().get_origin()
            px, py = event.x_root - origin_x, event.y_root - origin_y
            if x <= px < x + tab.get_allocated_width() and y <= py < y + tab.get_allocated_height():
                break
        else:
            return False
        def duplicate():
            self.connect_host(session.host, isinstance(session, FileBrowser))
        def reconnect():
            self.close_session(session)
            duplicate()
        def others():
            for other in list(self.sessions.values()):
                if other != session:
                    self.close_session(other)
        menu = Gtk.Menu()
        for title, callback in [(tr("복제"), duplicate), (tr("재접속"), reconnect),
                                (tr("다른 탭 닫기"), others), (tr("닫기"), lambda: self.close_session(session))]:
            item = Gtk.MenuItem(label=title)
            item.connect("activate", lambda _, fn=callback: fn())
            menu.append(item)
        menu.connect("selection-done", lambda widget: widget.destroy())
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def close_session(self, session):
        session.close()
        self.sessions.pop(session.page, None)
        index = self.tabs.page_num(session.page)
        if index >= 0:
            self.tabs.remove_page(index)

    def lock(self):
        if not self.vault.cipher:
            self.security()
        self.screen_lock()

    def security(self):
        protected = bool(self.vault.cipher)
        definitions = [(tr("현재 비밀번호"), "", "secret")] if protected else []
        definitions += [(tr("새 앱 비밀번호"), "", "secret"), (tr("새 앱 비밀번호 확인"), "", "secret")]
        title = tr("앱 비밀번호 설정") if not protected else tr("앱 비밀번호 변경 · 두 새 항목을 비우면 해제")
        result = fields(self.window, title, definitions)
        if result is None:
            return
        if protected:
            if not self.vault.verify(result.pop(0)):
                notice(self.window, tr("비밀번호 확인"), tr("현재 비밀번호가 일치하지 않습니다."))
                return
        password, repeated = result
        if password != repeated or (password and len(password) < 8) or (not protected and not password):
            notice(self.window, tr("비밀번호 확인"), tr("8자 이상으로 입력하고 확인 항목을 일치시켜 주세요."))
            return
        if not password and not notice(self.window, tr("앱 비밀번호 해제"), tr("저장된 호스트와 스니펫의 암호화를 해제합니다."), True):
            return
        try:
            self.vault.change_password(password)
        except OSError as error:
            notice(self.window, tr("저장 실패"), error)
            return
        self.lock_button.set_sensitive(bool(password))
        notice(self.window, tr("보안 설정"), tr("앱 비밀번호를 저장했습니다.") if password else tr("앱 비밀번호를 해제했습니다."))

    def before_close(self, *_):
        if self.policy.locked and self.sessions:
            if getattr(self, "quit_dialog", None):
                self.quit_dialog.present()
                return True
            dialog = self.quit_dialog = Gtk.MessageDialog(
                transient_for=self.window, modal=True, message_type=Gtk.MessageType.QUESTION,
                text=tr("Harbor SSH 종료"))
            dialog.format_secondary_text(tr("연결을 종료하고 앱을 닫을까요? 저장하지 않은 변경 사항은 사라집니다."))
            dialog.add_button(tr("취소"), Gtk.ResponseType.CANCEL)
            dialog.add_button(tr("종료"), Gtk.ResponseType.OK)
            dialog.set_default_response(Gtk.ResponseType.CANCEL)
            dialog.set_position(Gtk.WindowPosition.CENTER_ON_PARENT)
            response = dialog.run()
            dialog.destroy()
            self.quit_dialog = None
            if response != Gtk.ResponseType.OK:
                return True
        elif self.sessions and not notice(self.window, tr("Harbor SSH 종료"), tr("열린 SSH 및 SFTP 탭을 모두 닫으시겠습니까?"), True):
            return True
        if self.policy.expiry:
            self.clip.clear()
        for session in list(self.sessions.values()):
            self.close_session(session)
        return False


if __name__ == "__main__":
    sys.exit(Harbor().run(sys.argv))
