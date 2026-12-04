"""SFTP workspace with background I/O and atomic downloads."""
import os
import posixpath
import stat
import tempfile
import threading
import uuid

from remote_editor import RemoteEditor
from remote_text import RemoteText
from transport import open_sftp
from ui import Gdk, Gtk, GLib, box, button, choose, fields, label, margins, notice, scroll


class FileBrowser:
    def __init__(self, window, host, secret, retry_password=None):
        self.window, self.host = window, host
        self.closed = threading.Event()
        self.client = self.transport = None
        self.cwd = "."
        self.pending_item = None
        self.page = margins(box(True, 12), 18)
        bar = box()
        self.path = Gtk.Entry(text=".", placeholder_text="원격 경로")
        self.path.connect("activate", lambda _: self.refresh(self.path.get_text()))
        bar.pack_start(button("상위", lambda: self.refresh(posixpath.dirname(self.cwd) or "/")), False, False, 0)
        bar.pack_start(self.path, True, True, 0)
        bar.pack_start(button("새로고침", lambda: self.refresh(self.path.get_text())), False, False, 0)
        self.page.pack_start(bar, False, False, 0)
        actions = box()
        for caption, action in (
            ("편집", self.edit_selected), ("업로드", self.upload), ("다운로드", self.download), ("새 폴더", self.mkdir),
            ("이름 변경", self.rename), ("삭제", self.delete),
        ):
            actions.pack_start(button(caption, action), False, False, 0)
        self.page.pack_start(actions, False, False, 0)
        self.rows = Gtk.TreeStore(str, str, str, int, str)
        self.listing = Gtk.TreeView(model=self.rows)
        for index, name in enumerate(("이름", "유형", "크기")):
            column = Gtk.TreeViewColumn(name, Gtk.CellRendererText(), text=index)
            column.set_expand(index == 0)
            self.listing.append_column(column)
        self.listing.connect("button-press-event", self.context_menu)
        self.listing.connect("row-activated", self.activate)
        self.listing.connect("row-expanded", self.expand)
        self.page.pack_start(scroll(self.listing), True, True, 0)
        self.status = label("", "muted")
        self.status.set_line_wrap(True)
        self.page.pack_start(self.status, False, False, 0)
        self.progress = Gtk.ProgressBar(show_text=True)
        self.page.pack_start(self.progress, False, False, 0)
        self.controls = bar, actions, self.listing

        self.connect(secret, retry_password)

    def connect(self, secret, retry_password=None):
        def open_connection():
            self.client = open_sftp(self.host, secret, self.confirm_key, self.publish_transport)
            self.client.get_channel().settimeout(30)
            return self.read_dir(".")

        def failed(error):
            from paramiko import AuthenticationException

            if retry_password and isinstance(error, AuthenticationException):
                result = retry_password()
                if result is not None:
                    self.connect(result)

        self.run("서버 연결 중…", open_connection, self.show_dir, failed if retry_password else None)

    def publish_transport(self, transport):
        self.transport = transport
        if self.closed.is_set():
            transport.close()
            raise InterruptedError

    def confirm_key(self, fingerprint):
        done, approved = threading.Event(), []

        def ask():
            if not self.closed.is_set():
                approved.append(notice(self.window, "서버 키 확인", fingerprint +
                                       "\n관리자에게 확인한 지문과 일치하면 승인하세요.", True))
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
        for widget in self.controls:
            widget.set_sensitive(False)
        self.progress.set_fraction(0)
        self.progress.set_text("")
        self.status.set_text(status)

        def finish(result, error):
            if self.closed.is_set():
                return
            for widget in self.controls:
                widget.set_sensitive(self.client is not None)
            if error:
                self.status.set_text(f"오류 · {str(error) or type(error).__name__}")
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
        self.status.set_text(f"{len(entries):,}개 항목")

    def add_entries(self, parent, directory, entries):
        for entry in entries:
            name = entry.filename
            if name in (".", "..") or "/" in name:
                continue
            mode = entry.st_mode or 0
            folder = stat.S_ISDIR(mode)
            kind = "폴더" if folder else "링크" if stat.S_ISLNK(mode) else "파일"
            size = "" if folder else f"{entry.st_size or 0:,} B"
            row = self.rows.append(parent, (name, kind, size, mode, posixpath.join(directory, name)))
            if folder:
                self.rows.append(row, ("하위 폴더 읽는 중…", "", "", 0, ""))

    def expand(self, _, row, tree_path):
        directory = self.rows[row][4]

        def show(result):
            _, entries = result
            previous = self.rows.iter_n_children(row)
            self.add_entries(row, directory, entries)
            if self.rows.iter_n_children(row) == previous:
                self.rows.append(row, ("빈 폴더", "", "", 0, ""))
            for _ in range(previous):
                self.rows.remove(self.rows.iter_children(row))
            self.status.set_text(f"{len(entries):,}개 항목 · {directory}")

        self.run("하위 폴더 읽는 중…", lambda: self.read_dir(directory), show)

    def refresh(self, path):
        if path:
            self.run("폴더 읽는 중…", lambda: self.read_dir(path), self.show_dir)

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
            ("복사", bool(path), lambda: self.queue_item(path, move=False)),
            ("붙여넣기", self.pending_item is not None,
             lambda: self.paste_item(self.selected_directory())),
            ("이동", bool(path), lambda: self.queue_item(path, move=True)),
            ("경로 복사", bool(path), lambda: self.copy_path(path)),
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
        verb = "이동" if move else "복사"
        self.status.set_text(f"{verb}할 항목 · {path}\n대상 폴더에서 붙여넣기를 선택하세요.")

    def copy_path(self, path):
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(path, -1)
        self.status.set_text(f"경로 복사 완료 · {path}")

    def paste_item(self, directory):
        source, move = self.pending_item
        verb = "이동" if move else "복사"

        def work():
            folder = self.client.normalize(directory)
            destination = posixpath.join(folder, posixpath.basename(source))
            if destination == source:
                raise ValueError("다른 대상 폴더를 선택하세요.")
            source_mode = self.client.lstat(source).st_mode or 0
            if stat.S_ISDIR(source_mode):
                original = self.client.normalize(source)
                if posixpath.commonpath((original, destination)) == original:
                    raise ValueError("폴더 자체 또는 그 하위 폴더에 붙여넣을 수 없습니다.")
            try:
                self.client.lstat(destination)
            except FileNotFoundError:
                pass
            else:
                raise FileExistsError(f"대상에 같은 이름이 있습니다 · {destination}")
            if move:
                self.client.rename(source, destination)
            else:
                self.copy_remote(source, destination)
            return folder, destination

        def completed(result):
            folder, destination = result
            if move:
                self.pending_item = None

            def show(listing):
                self.show_dir(listing)
                self.status.set_text(f"{verb} 완료 · {destination}")

            self.run("대상 폴더 읽는 중…", lambda: self.read_dir(folder), show,
                     lambda error: self.status.set_text(f"{verb} 완료 · {destination}\n목록을 불러오지 못했습니다: {error}"))

        self.run(f"{verb} 중…", work, completed)

    def copy_remote(self, source, destination):
        # Stage the new item on the remote server and use a non-overwriting rename.
        stage = posixpath.join(posixpath.dirname(destination), f".harbor-copy-{uuid.uuid4().hex}")
        self.client.mkdir(stage, mode=0o700)
        created = [(stage, self.client.rmdir)]
        staged_item = posixpath.join(stage, "item")

        def copy_entry(original, target):
            if self.closed.is_set():
                raise InterruptedError
            mode = self.client.lstat(original).st_mode or 0
            if stat.S_ISDIR(mode):
                self.client.mkdir(target, mode=0o700)
                created.append((target, self.client.rmdir))
                for name in self.client.listdir(original):
                    if name and name not in (".", "..") and "/" not in name:
                        copy_entry(posixpath.join(original, name), posixpath.join(target, name))
            elif stat.S_ISLNK(mode):
                self.client.symlink(self.client.readlink(original), target)
                created.append((target, self.client.remove))
            elif stat.S_ISREG(mode):
                with self.client.open(original, "rb") as incoming, self.client.open(target, "wx") as outgoing:
                    created.append((target, self.client.remove))
                    outgoing.chmod(0o600)
                    while chunk := incoming.read(128 * 1024):
                        if self.closed.is_set():
                            raise InterruptedError
                        outgoing.write(chunk)
            else:
                raise ValueError(f"일반 파일, 폴더 또는 심볼릭 링크만 복사할 수 있습니다 · {original}")

        try:
            copy_entry(source, staged_item)
            self.client.rename(staged_item, destination)
            del created[1:]
        finally:
            for path, remove in reversed(created):
                try:
                    remove(path)
                except OSError:
                    pass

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
                self.status.set_text(result.path)
                RemoteEditor(self, result)
            else:
                self.show_dir(result)

        self.run("원격 파일 읽는 중…", read, show,
                 lambda error: notice(self.window, "파일 열기 실패", error))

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
        destination = choose(self.window, "다운로드 위치", Gtk.FileChooserAction.SAVE, name)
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

        self.run("다운로드 중…", work, lambda _: self.status.set_text(f"다운로드 완료 · {name}"))

    def upload(self):
        local = choose(self.window, "업로드할 파일", Gtk.FileChooserAction.OPEN)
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

        self.run("업로드 중…", work, self.show_dir)

    def valid_name(self, title, initial=""):
        result = fields(self.window, title, [("이름", initial, "text")])
        if result:
            name = result[0]
            if name and name not in (".", "..") and "/" not in name:
                return name
            notice(self.window, "이름을 확인하세요", "슬래시 없이 파일 또는 폴더 이름을 입력하세요.")
        return None

    def mutate(self, action):
        def work():
            action()
            return self.read_dir(self.cwd)
        self.run("원격 폴더 업데이트 중…", work, self.show_dir)

    def mkdir(self):
        name = self.valid_name("새 원격 폴더")
        if name:
            path = posixpath.join(self.selected_directory(), name)
            self.mutate(lambda: self.client.mkdir(path))

    def rename(self):
        old, _ = self.selected()
        new = self.valid_name("원격 항목 이름 변경", posixpath.basename(old)) if old else None
        if new:
            destination = posixpath.join(posixpath.dirname(old), new)
            if destination != old:
                self.mutate(lambda: self.client.rename(old, destination))

    def delete(self):
        path, mode = self.selected()
        if path and notice(self.window, "원격 항목 삭제", path + "\n빈 폴더와 파일을 삭제할 수 있습니다.", True):
            operation = self.client.rmdir if stat.S_ISDIR(mode) else self.client.remove
            self.mutate(lambda: operation(path))
