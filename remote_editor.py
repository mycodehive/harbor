"""GTK editor for remote text files."""
import posixpath

from ui import Gdk, Gtk, box, button, label, margins, notice, scroll


class RemoteEditor:
    def __init__(self, browser, document):
        self.browser, self.document = browser, document
        self.saving = False
        self.window = Gtk.Window(title=posixpath.basename(document.path), transient_for=browser.window,
                                 modal=True, destroy_with_parent=True)
        self.window.set_default_size(920, 680)
        self.window.connect("delete-event", self.before_close)
        self.window.connect("key-press-event", self.on_key)
        root = margins(box(True, 10), 12)
        self.window.add(root)
        bar = box()
        location = label(f"{browser.host['name']}  ·  {document.path}")
        location.set_selectable(True)
        location.set_line_wrap(True)
        bar.pack_start(location, True, True, 0)
        find_button = button("찾기", self.show_search)
        find_button.set_tooltip_text("찾기 (Ctrl+F)")
        bar.pack_start(find_button, False, False, 0)
        self.save_button = button("서버에 저장", self.save, "primary")
        bar.pack_start(self.save_button, False, False, 0)
        root.pack_start(bar, False, False, 0)
        self.search_bar = box()
        self.search_entry = Gtk.Entry(placeholder_text="문서에서 찾기")
        self.search_entry.connect("changed", lambda _: self.find_match(include_selection=True))
        self.search_entry.connect("activate", lambda _: self.find_match())
        self.search_bar.pack_start(self.search_entry, True, True, 0)
        self.search_bar.pack_start(button("이전", lambda: self.find_match(backward=True)), False, False, 0)
        self.search_bar.pack_start(button("다음", self.find_match), False, False, 0)
        self.search_feedback = label("", "muted")
        self.search_bar.pack_start(self.search_feedback, False, False, 0)
        self.search_bar.pack_start(button("닫기", self.hide_search), False, False, 0)
        self.search_bar.set_no_show_all(True)
        root.pack_start(self.search_bar, False, False, 0)
        self.editor = Gtk.TextView(monospace=True, accepts_tab=True)
        self.buffer = self.editor.get_buffer()
        self.buffer.set_text(document.text)
        self.buffer.set_modified(False)
        self.buffer.connect("modified-changed", self.update_modified)
        root.pack_start(scroll(self.editor), True, True, 0)
        self.status = label("Ctrl+S로 서버에 저장", "muted")
        self.status.set_line_wrap(True)
        root.pack_start(self.status, False, False, 0)
        self.update_modified()
        self.window.show_all()
        self.editor.grab_focus()

    def update_modified(self, *_):
        self.save_button.set_sensitive(self.buffer.get_modified() and not self.saving)

    def save(self):
        if self.saving or not self.buffer.get_modified():
            return
        text = self.buffer.get_text(*self.buffer.get_bounds(), True)
        if text == self.document.text:
            self.buffer.set_modified(False)
            self.update_modified()
            return
        self.saving = True
        self.editor.set_editable(False)
        self.update_modified()
        self.status.set_text("서버에 저장 중…")

        def ready(document, error=None):
            self.saving = False
            self.editor.set_editable(True)
            if error:
                self.status.set_text(f"저장 실패 · {error}")
            else:
                self.document = document
                self.buffer.set_modified(False)
                self.status.set_text("서버에 저장했습니다.")
            self.update_modified()

        def saved(document):
            self.browser.status.set_text("원격 파일 저장 완료")
            ready(document)

        self.browser.run("서버에 저장 중…", lambda: self.document.save(self.browser.client, text),
                         saved, lambda error: ready(None, error))

    def show_search(self):
        for child in self.search_bar.get_children():
            child.show_all()
        self.search_bar.show()
        self.search_entry.grab_focus()
        self.search_entry.select_region(0, -1)

    def hide_search(self):
        self.search_bar.hide()
        self.editor.grab_focus()

    def find_match(self, backward=False, include_selection=False):
        query = self.search_entry.get_text()
        if not query:
            self.search_feedback.set_text("")
            return
        selected = self.buffer.get_selection_bounds()
        if selected:
            start = selected[0] if backward or include_selection else selected[1]
        else:
            start = self.buffer.get_iter_at_mark(self.buffer.get_insert())
        flags = Gtk.TextSearchFlags.TEXT_ONLY | Gtk.TextSearchFlags.CASE_INSENSITIVE
        if backward:
            match = start.backward_search(query, flags)
            if match is None:
                match = self.buffer.get_end_iter().backward_search(query, flags)
        else:
            match = start.forward_search(query, flags)
            if match is None:
                match = self.buffer.get_start_iter().forward_search(query, flags)
        if match is None:
            self.search_feedback.set_text("일치 항목 없음")
            return
        self.search_feedback.set_text("")
        self.buffer.select_range(*match)
        self.editor.scroll_to_mark(self.buffer.get_insert(), 0.12, False, 0, 0)

    def on_key(self, _, event):
        key = Gdk.keyval_to_lower(event.keyval)
        if event.state & Gdk.ModifierType.CONTROL_MASK:
            if key == Gdk.KEY_s:
                self.save()
                return True
            if key == Gdk.KEY_f:
                self.show_search()
                return True
        if self.search_bar.get_visible():
            if key == Gdk.KEY_Escape:
                self.hide_search()
                return True
            if (self.search_entry.is_focus() and key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter)
                    and event.state & Gdk.ModifierType.SHIFT_MASK):
                self.find_match(backward=True)
                return True
        return False

    def before_close(self, *_):
        if self.saving:
            return True
        if self.buffer.get_modified():
            return not notice(self.window, "편집기 닫기", "저장하지 않은 변경을 버리시겠습니까?", True)
        return False
