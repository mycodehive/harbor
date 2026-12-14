"""SFTP workspace with background I/O and atomic downloads."""
import i18n
from i18n import tr
import os
import posixpath
import stat
import tempfile
import threading

from remote_editor import RemoteEditor
from remote_text import RemoteText
from remote_transfer import paste_remote, local_entries, transfer_item
from transport import open_sftp
from ui import Gdk, Gtk, GLib, box, button, choose, fields, label, margins, notice, scroll


class FileBrowser:
    def __init__(self, window, host, secret, retry_password=None, initial_path='.', remember_path=None):
        self.window, self.host = window, host
        self.closed = threading.Event()
        self.client = self.transport = None
        self.busy = False
        self.cwd = "."
        self.initial_path, self.remember_path = initial_path, remember_path
        self.pending_item = None
        self.page = margins(box(True, 12), 18)
        bar = box()
        self.path = Gtk.Entry(text=".", placeholder_text=tr("원격 경로"))
        self.path.connect("activate", lambda _: self.refresh(self.path.get_text()))
        bar.pack_start(button(tr("상위"), lambda: self.refresh(posixpath.dirname(self.cwd) or "/")), False, False, 0)
        bar.pack_start(self.path, True, True, 0)
        bar.pack_start(button(tr("새로고침"), lambda: self.refresh(self.path.get_text())), False, False, 0)
        self.page.pack_start(bar, False, False, 0)
        actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True,
                              column_spacing=4, row_spacing=4, min_children_per_line=2)
        for caption, action in (
            (tr("편집"), self.edit_selected), (tr("업로드"), self.upload), (tr("다운로드"), self.download), (tr("새 폴더"), self.mkdir),
            (tr("이름 변경"), self.rename), (tr("삭제"), self.delete),
        ):
            actions.add(button(caption, action))
        self.page.pack_start(actions, False, False, 0)
        self.rows = Gtk.TreeStore(str, str, str, int, str)
        self.listing = Gtk.TreeView(model=self.rows)
        for index, name in enumerate((tr("이름"), tr("유형"), tr("크기"))):
            column = Gtk.TreeViewColumn(name, Gtk.CellRendererText(), text=index)
            column.set_expand(index == 0)
            self.listing.append_column(column)
        self.listing.connect("button-press-event", self.context_menu)
        self.listing.connect("row-activated", self.activate)
        self.listing.connect("row-expanded", self.expand)
        panes = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True)
        local = box(True, 4)
        self.local_path = Gtk.Entry()
        self.local_path.connect("activate", lambda entry: self.browse(entry.get_text()))
        local.pack_start(self.local_path, False, False, 0)
        self.local_rows = Gtk.ListStore(str)
        self.local = Gtk.TreeView(model=self.local_rows)
        self.local.append_column(Gtk.TreeViewColumn(tr("로컬 파일"), Gtk.CellRendererText(), text=0))
        self.local.connect("row-activated", self.open_local)
        local.pack_start(scroll(self.local), True, True, 0)
        local.pack_start(button(tr("업로드 →"), lambda: self.transfer(True)), False, False, 0)
        right = box(True, 4)
        right.pack_start(scroll(self.listing), True, True, 0)
        right.pack_start(button(tr("← 다운로드"), lambda: self.transfer(False)), False, False, 0)
        panes.pack1(local, True, True)
        panes.pack2(right, True, True)
        panes.set_position(230)
        self.page.pack_start(panes, True, True, 0)
        self.browse("~")
        self.status = label("", "muted")
        self.status.set_line_wrap(True)
        self.page.pack_start(self.status, False, False, 0)
        self.progress = Gtk.ProgressBar(show_text=True)
        self.page.pack_start(self.progress, False, False, 0)
        self.controls = bar, actions, self.listing

        self.connect(secret, retry_password)

    def browse(self, path):
        try:
            self.folder, self.entries = local_entries(path)
        except OSError as exc:
            notice(self.window, tr("로컬 파일"), exc)
            return
        self.local_path.set_text(str(self.folder))
        self.local_rows.clear()
        for index, item in enumerate(self.entries):
            self.local_rows.append([".." if not index else item.name + ("/" if item.is_dir() else "")])

    def open_local(self, view, path, column):
        item = self.entries[path.get_indices()[0]]
        if item.is_dir():
            self.browse(item)

    def transfer(self, upload):
        if self.busy or not self.client or not hasattr(self, "folder"):
            return
        local, remote = self.folder, self.selected()[0]
        if upload:
            model, row = self.local.get_selection().get_selected()
            if not row or not model.get_path(row).get_indices()[0]:
                return
            local = self.entries[model.get_path(row).get_indices()[0]]
            remote = self.cwd
        if not remote:
            return
        def complete(_):
            self.browse(self.folder)
            self.refresh(self.cwd)
        self.run(tr("업로드 중…") if upload else tr("다운로드 중…"),
                 lambda: transfer_item(self.client, local, remote, upload, self.closed.is_set), complete)

    def set_status(self, text):
        self.status_message = text
        self.status.set_text(text)

    def translate(self):
        self.local.get_column(0).set_title(tr("로컬 파일"))
        self.path.set_placeholder_text(tr("원격 경로"))
        self.set_status(i18n.current(self.status_message))
        for column, name in zip(self.listing.get_columns(), (tr("이름"), tr("유형"), tr("크기"))):
            column.set_title(name)

        def update_row(model, path, it):
            mode, remote = model.get(it, 3, 4)
            if remote:
                kind = tr("폴더") if stat.S_ISDIR(mode) else tr("링크") if stat.S_ISLNK(mode) else tr("파일")
                model.set_value(it, 1, kind)
            else:
                model.set_value(it, 0, tr("빈 폴더") if mode == -1 else tr("하위 폴더 읽는 중…"))

        self.rows.foreach(update_row)

    def connect(self, secret, retry_password=None):
        def open_connection():
            self.client = open_sftp(self.host, secret, self.confirm_key, self.publish_transport)
            self.client.get_channel().settimeout(30)
            try:
                return self.read_dir(self.initial_path)
            except (FileNotFoundError, PermissionError):
                if self.initial_path == ".":
                    raise
                return self.read_dir(".")

        def failed(error):
            from paramiko import AuthenticationException

            if retry_password and isinstance(error, AuthenticationException):
                result = retry_password()
                if result is not None:
                    self.connect(result)

        self.run(tr("서버 연결 중…"), open_connection, self.show_dir, failed if retry_password else None)

    def publish_transport(self, transport):
        self.transport = transport
        if self.closed.is_set():
            transport.close()
            raise InterruptedError

    def confirm_key(self, fingerprint):
        done, approved = threading.Event(), []

        def ask():
            if not self.closed.is_set():
                approved.append(notice(self.window, tr("서버 키 확인"), fingerprint +
                                       tr("\n관리자에게 확인한 지문과 일치하면 승인하세요."), True))
            done.set()

        GLib.idle_add(ask)
        while not done.wait(0.2):
            if self.closed.is_set():
                return False
        return bool(approved and approved[0] and not self.closed.is_set())

    def close(self):
        self.closed.set()
        if self.transport:
            threading.Thread(target=self.transport.close, daemon=True).start()

    def run(self, status, work, complete, failed=None):
        self.busy = True
        for widget in self.controls:
            widget.set_sensitive(False)
        self.progress.set_fraction(0)
        self.progress.set_text("")
        self.set_status(status)

        def finish(result, error):
            self.busy = False
            if self.closed.is_set():
                return
            for widget in self.controls:
                widget.set_sensitive(self.client is not None)
            if error:
                self.set_status(tr("오류 · {0}", str(error) or type(error).__name__))
                if failed:
                    failed(error)
            else:
                complete(result)

        def worker():
            try:
                result = work()
            except Exception as error:
                GLib.idle_add(finish, None, error)
            else:
                GLib.idle_add(finish, result, None)

        threading.Thread(target=worker, daemon=True).start()

    def read_dir(self, path):
        full = self.client.normalize(path)
        entries = self.client.listdir_attr(full)
        entries.sort(key=lambda item: (not stat.S_ISDIR(item.st_mode or 0), item.filename.casefold()))
        return full, entries

    def show_dir(self, result):
        self.cwd, entries = result
        self.path.set_text(self.cwd)
        self.rows.clear()
        self.add_entries(None, self.cwd, entries)
        self.set_status(tr("{0:,}개 항목", len(entries)))
        if self.remember_path:
            self.remember_path(self.cwd)

    def add_entries(self, parent, directory, entries):
        for entry in entries:
            name = entry.filename
            if name in (".", "..") or "/" in name:
                continue
            mode = entry.st_mode or 0
            folder = stat.S_ISDIR(mode)
            kind = tr("폴더") if folder else tr("링크") if stat.S_ISLNK(mode) else tr("파일")
            size = "" if folder else f"{entry.st_size or 0:,} B"
            row = self.rows.append(parent, (name, kind, size, mode, posixpath.join(directory, name)))
            if folder:
                self.rows.append(row, (tr("하위 폴더 읽는 중…"), "", "", 0, ""))

    def expand(self, _, row, tree_path):
        directory = self.rows[row][4]

        def show(result):
            resolved, entries = result
            if self.remember_path:
                self.remember_path(resolved)
            previous = self.rows.iter_n_children(row)
            self.add_entries(row, directory, entries)
            if self.rows.iter_n_children(row) == previous:
                self.rows.append(row, (tr("빈 폴더"), "", "", -1, ""))
            for _ in range(previous):
                self.rows.remove(self.rows.iter_children(row))
            self.set_status(tr("{0:,}개 항목 · {1}", len(entries), directory))

        self.run(tr("하위 폴더 읽는 중…"), lambda: self.read_dir(directory), show)

    def refresh(self, path):
        if path:
            self.run(tr("폴더 읽는 중…"), lambda: self.read_dir(path), self.show_dir)

    def selected(self):
        model, row = self.listing.get_selection().get_selected()
        return (model[row][4], model[row][3]) if row else ("", 0)

    def context_menu(self, view, event):
        if event.button != 3 or event.window != view.get_bin_window():
            return False
        hit = view.get_path_at_pos(int(event.x), int(event.y))
        if hit:
            view.set_cursor(hit[0])
        else:
            view.get_selection().unselect_all()
        path, _ = self.selected()
        menu = Gtk.Menu()
        for caption, enabled, action in (
            (tr("복사"), bool(path), lambda: self.queue_item(path, move=False)),
            (tr("붙여넣기"), self.pending_item is not None,
             lambda: self.paste_item(self.selected_directory())),
            (tr("이동"), bool(path), lambda: self.queue_item(path, move=True)),
            (tr("경로 복사"), bool(path), lambda: self.copy_path(path)),
        ):
            item = Gtk.MenuItem(label=caption)
            item.set_sensitive(enabled)
            item.connect("activate", lambda _, callback=action: callback())
            menu.append(item)
        menu.connect("selection-done", lambda widget: widget.destroy())
        menu.show_all()
        menu.popup_at_pointer(event)
        return True

    def queue_item(self, path, move):
        self.pending_item = path, move
        verb = tr("이동") if move else tr("복사")
        self.set_status(tr("{0}할 항목 · {1}\n대상 폴더에서 붙여넣기를 선택하세요.", verb, path))

    def copy_path(self, path):
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(path, -1)
        self.window.get_application().policy.copied()
        self.set_status(tr("경로 복사 완료 · {0}", path))

    def paste_item(self, directory):
        source, move = self.pending_item
        verb = tr("이동") if move else tr("복사")

        def completed(result):
            folder, destination = result
            if move:
                self.pending_item = None

            def show(listing):
                self.show_dir(listing)
                self.set_status(tr("{0} 완료 · {1}", verb, destination))

            self.run(tr("대상 폴더 읽는 중…"), lambda: self.read_dir(folder), show,
                     lambda error: self.set_status(tr("{0} 완료 · {1}\n목록을 불러오지 못했습니다: {2}", verb, destination, error)))

        self.run(tr("{0} 중…", verb), lambda: paste_remote(self.client, source, directory, move, self.closed.is_set), completed)

    def selected_directory(self):
        remote, mode = self.selected()
        if stat.S_ISDIR(mode):
            return remote
        return posixpath.dirname(remote) if remote else self.cwd

    def activate(self, view, tree_path, column):
        _, _, _, mode, remote = self.rows[tree_path]
        if stat.S_ISDIR(mode):
            if view.row_expanded(tree_path):
                view.collapse_row(tree_path)
            else:
                view.expand_row(tree_path, False)
        elif remote:
            self.open_entry(remote)

    def edit_selected(self):
        remote, mode = self.selected()
        if remote and not stat.S_ISDIR(mode):
            self.open_entry(remote)

    def open_entry(self, remote):
        def read():
            if stat.S_ISDIR(self.client.stat(remote).st_mode or 0):
                return self.read_dir(remote)
            return RemoteText.read(self.client, remote)

        def show(result):
            if isinstance(result, RemoteText):
                self.set_status(result.path)
                RemoteEditor(self, result)
            else:
                self.show_dir(result)

        self.run(tr("원격 파일 읽는 중…"), read, show,
                 lambda error: notice(self.window, tr("파일 열기 실패"), error))

    def progress_callback(self, current, total):
        if self.closed.is_set():
            raise InterruptedError
        if total and (current == total or current % (1024 * 1024) == 0):
            def update():
                if not self.closed.is_set():
                    self.progress.set_fraction(min(1, current / total))
                    self.progress.set_text(f"{current:,} / {total:,} B")
            GLib.idle_add(update)

    def download(self):
        remote, mode = self.selected()
        if not remote or stat.S_ISDIR(mode):
            return
        name = posixpath.basename(remote)
        destination = choose(self.window, tr("다운로드 위치"), Gtk.FileChooserAction.SAVE, name)
        if not destination:
            return
        def work():
            fd, temporary = tempfile.mkstemp(dir=os.path.dirname(destination))
            try:
                with os.fdopen(fd, "wb") as stream:
                    self.client.getfo(remote, stream, callback=self.progress_callback, prefetch=False)
                os.replace(temporary, destination)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)

        self.run(tr("다운로드 중…"), work, lambda _: self.set_status(tr("다운로드 완료 · {0}", name)))

    def upload(self):
        local = choose(self.window, tr("업로드할 파일"), Gtk.FileChooserAction.OPEN)
        if not local:
            return
        name = os.path.basename(local)
        remote = posixpath.join(self.selected_directory(), name)

        def work():
            # Exclusive create prevents accidental overwrite.
            with self.client.open(remote, "wx") as target:
                try:
                    with open(local, "rb") as source:
                        total, current = os.fstat(source.fileno()).st_size, 0
                        while chunk := source.read(128 * 1024):
                            target.write(chunk)
                            current += len(chunk)
                            self.progress_callback(current, total)
                except Exception:
                    target.close()
                    try:
                        self.client.remove(remote)
                    except OSError:
                        pass
                    raise
            return self.read_dir(self.cwd)

        self.run(tr("업로드 중…"), work, self.show_dir)

    def valid_name(self, title, initial=""):
        result = fields(self.window, title, [(tr("이름"), initial, "text")])
        if result:
            name = result[0]
            if name and name not in (".", "..") and "/" not in name:
                return name
            notice(self.window, tr("이름을 확인하세요"), tr("슬래시 없이 파일 또는 폴더 이름을 입력하세요."))
        return None

    def mutate(self, action):
        def work():
            action()
            return self.read_dir(self.cwd)
        self.run(tr("원격 폴더 업데이트 중…"), work, self.show_dir)

    def mkdir(self):
        name = self.valid_name(tr("새 원격 폴더"))
        if name:
            path = posixpath.join(self.selected_directory(), name)
            self.mutate(lambda: self.client.mkdir(path))

    def rename(self):
        old, _ = self.selected()
        new = self.valid_name(tr("원격 항목 이름 변경"), posixpath.basename(old)) if old else None
        if new:
            destination = posixpath.join(posixpath.dirname(old), new)
            if destination != old:
                self.mutate(lambda: self.client.rename(old, destination))

    def delete(self):
        path, mode = self.selected()
        if path and notice(self.window, tr("원격 항목 삭제"), path + tr("\n빈 폴더와 파일을 삭제할 수 있습니다."), True):
            operation = self.client.rmdir if stat.S_ISDIR(mode) else self.client.remove
            self.mutate(lambda: operation(path))
