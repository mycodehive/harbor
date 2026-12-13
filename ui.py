"""GTK widgets shared by the workspace and SFTP browser."""
import i18n
from i18n import tr
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Vte", "2.91")
from gi.repository import Gtk, Gdk, Gio, GLib, Pango, Vte


def box(vertical=False, spacing=8):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                   spacing=spacing)


def label(text, style=None):
    widget = Gtk.Label(label=text, xalign=0)
    if isinstance(text, i18n.Message):
        widget.message = text
    if style:
        widget.get_style_context().add_class(style)
    return widget


def button(text, callback, style=None):
    widget = Gtk.Button(label=text)
    if isinstance(text, i18n.Message):
        widget.message = text
    if style:
        widget.get_style_context().add_class(style)
    widget.connect("clicked", lambda _: callback())
    return widget


def scroll(widget):
    view = Gtk.ScrolledWindow()
    view.add(widget)
    return view


def margins(widget, amount):
    for side in ("start", "end", "top", "bottom"):
        getattr(widget, f"set_margin_{side}")(amount)
    return widget


def notice(parent, title, body, confirm=False):
    dialog = Gtk.MessageDialog(transient_for=parent, modal=True,
                               message_type=Gtk.MessageType.QUESTION if confirm else Gtk.MessageType.INFO,
                               buttons=Gtk.ButtonsType.NONE,
                               text=title)
    if confirm:
        dialog.add_button(tr("취소"), Gtk.ResponseType.CANCEL)
    dialog.add_button(tr("확인"), Gtk.ResponseType.OK)
    dialog.format_secondary_text(str(body))
    result = dialog.run()
    dialog.destroy()
    return result == Gtk.ResponseType.OK


def fields(parent, title, definitions, *, description=None):
    dialog = Gtk.Dialog(title=title, transient_for=parent, modal=True)
    dialog.set_default_size(500, -1)
    dialog.add_buttons(tr("취소"), Gtk.ResponseType.CANCEL, tr("확인"), Gtk.ResponseType.OK)
    dialog.set_default_response(Gtk.ResponseType.OK)
    grid = Gtk.Grid(column_spacing=15, row_spacing=12)
    if description:
        content = margins(box(True, 12), 18)
        intro = label(description, "muted")
        intro.set_line_wrap(True)
        intro.set_max_width_chars(52)
        content.pack_start(intro, False, False, 0)
        content.pack_start(grid, True, True, 0)
        dialog.get_content_area().add(content)
    else:
        dialog.get_content_area().add(margins(grid, 18))
    inputs = []
    for row, (caption, value, kind) in enumerate(definitions):
        grid.attach(label(caption), 0, row, 1, 1)
        if kind == "multiline":
            field = Gtk.TextView(monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
            field.get_buffer().set_text(value)
            widget = scroll(field)
            widget.set_min_content_height(100)
            read = lambda f=field: f.get_buffer().get_text(*f.get_buffer().get_bounds(), True)
        elif kind == "check":
            widget = Gtk.CheckButton(active=value)
            read = widget.get_active
        elif kind == "choice":
            field = Gtk.ComboBoxText()
            current, choices = value
            for key, name in choices:
                field.append(key, name)
            field.set_active_id(current)
            widget, read = field, field.get_active_id
        else:
            field = Gtk.Entry(text=str(value), visibility=kind != "secret", activates_default=True)
            widget, read = field, field.get_text
            if kind == "file":
                widget = box()
                widget.pack_start(field, True, True, 0)

                def browse(entry=field):
                    chooser = Gtk.FileChooserNative.new(tr("개인 키 선택"), dialog, Gtk.FileChooserAction.OPEN,
                                                        tr("선택"), tr("취소"))
                    if chooser.run() == Gtk.ResponseType.ACCEPT:
                        entry.set_text(chooser.get_filename())
                    chooser.destroy()

                widget.pack_start(button(tr("찾기"), browse), False, False, 0)
        widget.set_hexpand(True)
        grid.attach(widget, 1, row, 1, 1)
        inputs.append(read)
    dialog.show_all()
    result = [read() for read in inputs] if dialog.run() == Gtk.ResponseType.OK else None
    dialog.destroy()
    return result


def choose(parent, title, action, suggested=None):
    dialog = Gtk.FileChooserNative.new(title, parent, action, tr("선택"), tr("취소"))
    if suggested:
        dialog.set_current_name(suggested)
        dialog.set_do_overwrite_confirmation(True)
    result = dialog.get_filename() if dialog.run() == Gtk.ResponseType.ACCEPT else None
    dialog.destroy()
    return result


def translate_widgets(widget):
    """Update only captions tagged at creation. Leave input and data untouched."""
    if hasattr(widget, "message"):
        widget.set_label(i18n.current(widget.message))
    if isinstance(widget, Gtk.Container):
        for child in widget.get_children():
            translate_widgets(child)
