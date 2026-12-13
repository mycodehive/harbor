"""Exercise Tk on the Windows build host with disposable local settings."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import i18n
import storage
from i18n import tr
import themes


@unittest.skipUnless(os.name == "nt" or os.environ.get("HARBOR_TEST_TK"), "requires Windows or a Tk test display")
class WindowsWorkspaceTests(unittest.TestCase):
    def test_workspace(self):
        import windows_app as app

        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            with (patch.multiple(storage, DATA=folder, KNOWN=folder/"known_hosts", VAULT=folder/"vault.json"),
                  patch.object(i18n, "FILE", folder/"language"),
                  patch.object(i18n, "LANGUAGE", "ko"),
                  patch.object(themes, "FILE", folder/"theme"),
                  patch.object(app.Harbor, "periodic_update"),
                  patch.object(app, "WinVaultKeyring"), patch.object(app.keyring, "set_keyring")):
                root = app.tk.Tk()
                try:
                    if os.name != "nt":
                        root.state = lambda *_: None
                    workspace = app.Harbor(root)
                    root.update()
                    menu = workspace.app_menu
                    self.assertEqual(menu.entrycget("end", "label"), tr("종료"))
                    self.assertEqual(menu.entrycget(workspace.install_index, "label"), tr("업데이트 설치"))
                    self.assertEqual(menu.entrycget(workspace.install_index, "state"), "disabled")
                    self.assertEqual(menu.entrycget(0, "label"), i18n.title())
                    menu.invoke(0)
                    root.update()
                    dialog = next(w for w in root.winfo_children() if isinstance(w, app.tk.Toplevel))
                    controls = dialog.winfo_children()[0].winfo_children()
                    next(w for w in controls if w.cget("text") == "日本語").invoke()
                    self.assertEqual(i18n.preference(), "ja")
                    self.assertEqual(menu.entrycget("end", "label"), "終了")
                    self.assertEqual(workspace.sidebar.tab(0, "text"), "ホスト")
                    self.assertEqual(workspace.tabs.tab(0, "text"), "ホーム")
                    terminal_menu = app.CaptionMenu(root, tearoff=False)
                    terminal_menu.add_command(label="Copy", command=lambda: None)
                    file_menu = app.CaptionMenu(root, tearoff=False)
                    file_menu.add_command(label="Open", command=lambda: None)
                    workspace.register_menu(terminal_menu)
                    workspace.register_menu(file_menu)
                    for key, palette in themes.THEMES.items():
                        workspace.apply_theme(themes.save(key))
                        root.update_idletasks()
                        self.assertEqual(workspace.scene.cget("bg"), palette.panel)
                        self.assertEqual(themes.current(), palette)
                        for popup in (workspace.app_menu, workspace.host_menu, terminal_menu, file_menu):
                            self.assertEqual(str(popup.cget("foreground")), palette.ink)
                            self.assertEqual(str(popup.cget("activeforeground")), palette.accent)
                    workspace.vault.data["hosts"] = [
                        dict(id="1", name="서버", address="test.local", user="qa", port=22, auth="password")
                    ]
                    workspace.refresh()
                    workspace.hosts.selection_set(next(iter(workspace.host_rows)))
                    root.update()
                    self.assertEqual(workspace.home_title.cget("text"), "서버")
                    workspace.query.set("no-match")
                    self.assertFalse(workspace.host_rows)
                finally:
                    root.destroy()
