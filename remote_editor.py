"""GTK editor for remote text files."""
from i18n import tr
import posixpath

import gi

gi.require_version("GtkSource", "4")
from gi.repository import GtkSource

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
        find_button = button(tr("찾기"), self.show_search)
        find_button.set_tooltip_text(tr("찾기 (Ctrl+F)"))
        bar.pack_start(find_button, False, False, 0)
        replace_button = button(tr("바꾸기"), lambda: self.show_search(replace=True))
        replace_button.set_tooltip_text(tr("바꾸기 (Ctrl+H)"))
        bar.pack_start(replace_button, False, False, 0)
        self.save_button = button(tr("서버에 저장"), self.save, "primary")
        bar.pack_start(self.save_button, False, False, 0)
        root.pack_start(bar, False, False, 0)
        self.search_bar = box()
        self.search_entry = Gtk.Entry(placeholder_text=tr("문서에서 찾기"))
        self.search_entry.connect("changed", lambda _: self.find_match(include_selection=True))
        self.search_entry.connect("activate", lambda _: self.find_match())
        self.search_bar.pack_start(self.search_entry, True, True, 0)
        self.search_bar.pack_start(button(tr("이전"), lambda: self.find_match(backward=True)), False, False, 0)
        self.search_bar.pack_start(button(tr("다음"), self.find_match), False, False, 0)
        self.search_feedback = label("", "muted")
        self.search_bar.pack_start(self.search_feedback, False, False, 0)
        self.search_bar.pack_start(button(tr("닫기"), self.hide_search), False, False, 0)
        self.search_bar.set_no_show_all(True)
        root.pack_start(self.search_bar, False, False, 0)
        self.replace_bar = box()
        self.replace_entry = Gtk.Entry(placeholder_text=tr("바꿀 문자열"))
        self.replace_bar.pack_start(self.replace_entry, True, True, 0)
        self.replace_bar.pack_start(button(tr("바꾸기"), self.replace_current), False, False, 0)
        self.replace_bar.pack_start(button(tr("모두 바꾸기"), self.replace_all), False, False, 0)
        self.replace_bar.set_no_show_all(True)
        root.pack_start(self.replace_bar, False, False, 0)
        self.buffer = GtkSource.Buffer()
        self.editor = GtkSource.View(buffer=self.buffer, monospace=True, accepts_tab=True, show_line_numbers=True)
        self.search_settings = GtkSource.SearchSettings(case_sensitive=False, regex_enabled=False)
        self.search_context = GtkSource.SearchContext(buffer=self.buffer, settings=self.search_settings, highlight=False)
        self.buffer.set_text(document.text)
        self.buffer.set_modified(False)
        self.buffer.connect("modified-changed", self.update_modified)
        root.pack_start(scroll(self.editor), True, True, 0)
        self.status = label(tr("Ctrl+S로 서버에 저장"), "muted")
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
        self.status.set_text(tr("서버에 저장 중…"))

        def ready(document, error=None):
            self.saving = False
            self.editor.set_editable(True)
            if error:
                self.status.set_text(tr("저장 실패 · {0}", error))
            else:
                self.document = document
                self.buffer.set_modified(False)
                self.status.set_text(tr("서버에 저장했습니다."))
            self.update_modified()

        def saved(document):
            self.browser.set_status(tr("원격 파일 저장 완료"))
            ready(document)

        self.browser.run(tr("서버에 저장 중…"), lambda: self.document.save(self.browser.client, text),
                         saved, lambda error: ready(None, error))

    def show_search(self, replace=False):
        for child in self.search_bar.get_children():
            child.show_all()
        self.search_bar.show()
        if replace:
            for child in self.replace_bar.get_children():
                child.show_all()
        self.replace_bar.set_visible(replace)
        self.search_entry.grab_focus()
        self.search_entry.select_region(0, -1)

    def hide_search(self):
        self.search_bar.hide()
        self.replace_bar.hide()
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
            self.search_feedback.set_text(tr("일치 항목 없음"))
            return
        self.search_feedback.set_text("")
        self.buffer.select_range(*match)
        self.editor.scroll_to_mark(self.buffer.get_insert(), 0.12, False, 0, 0)

    def prepare_replace(self):
        query = self.search_entry.get_text()
        if self.saving or not query:
            return False
        self.search_settings.set_search_text(query)
        return True

    def replace_current(self):
        if not self.prepare_replace():
            return
        flags = Gtk.TextSearchFlags.TEXT_ONLY | Gtk.TextSearchFlags.CASE_INSENSITIVE
        selected = self.buffer.get_selection_bounds()
        if selected:
            match = selected[0].forward_search(self.search_entry.get_text(), flags)
            if match and all(left.equal(right) for left, right in zip(selected, match)):
                self.search_context.replace(*selected, self.replace_entry.get_text(), -1)
        self.find_match()

    def replace_all(self):
        if self.prepare_replace():
            count = self.search_context.replace_all(self.replace_entry.get_text(), -1)
            self.search_feedback.set_text(tr("{0:,}개 바꿈", count) if count else tr("일치 항목 없음"))

    def on_key(self, _, event):
        key = Gdk.keyval_to_lower(event.keyval)
        if event.state & Gdk.ModifierType.CONTROL_MASK:
            if key == Gdk.KEY_s:
                self.save()
                return True
            if key == Gdk.KEY_f:
                self.show_search()
                return True
            if key == Gdk.KEY_h:
                self.show_search(replace=True)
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
            return not notice(self.window, tr("편집기 닫기"), tr("저장하지 않은 변경을 버리시겠습니까?"), True)
        return False
