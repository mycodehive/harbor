import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import profiles
import storage
import themes


class ProfileTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        data = Path(folder.name)
        self.path = data / "backup.harbor"
        overrides = patch.multiple(storage, DATA=data, KNOWN=data/"known_hosts", VAULT=data/"vault.json")
        overrides.start()
        self.addCleanup(overrides.stop)
        self.source = storage.Vault()
        self.source.read()
        self.source.data["hosts"] = [
            dict(id="source", name="테스트", user="alex", address="example.org", port=2222, auth="password",
                 favorite=True, group="개인", credential_id="old-id", forward="1234:localhost:22"),
            dict(id="private", name="work", user="a", address="other.test", port=22, auth="key",
                 key="private-key-file", group="회사"),
        ]
        self.source.data["groups"] = ["개인", "회사", "개발"]
        self.secret = "테스트 암호 123"
        self.target = storage.Vault()
        self.target.read()
        self.keys = {}

    def export(self, include=True):
        lookup = {"old-id": "test-server-pw"}.get if include else None
        profiles.export_file(self.source, self.path, self.secret, self.secret, lookup)
        return self.path.read_bytes()

    def plan(self):
        return profiles.import_plan(self.target, profiles.read_file(self.path, self.secret))

    def test_encrypted_roundtrip(self):
        encrypted = self.export()
        for raw in (self.secret.encode(), b"example.org", b"test-server-pw", "개인".encode()):
            self.assertNotIn(raw, encrypted)
        self.assertNotEqual(self.export(), encrypted)
        groups, additions, _ = self.plan()
        profiles.merge(self.target, groups, additions, self.keys.__setitem__, self.keys.pop)
        self.assertEqual(sorted(groups), ["개발", "개인", "회사"])
        first, second = self.target.data["hosts"]
        self.assertNotEqual(first["id"], "source")
        self.assertNotEqual(first["credential_id"], "old-id")
        self.assertEqual(self.keys[first["credential_id"]], "test-server-pw")
        self.assertEqual(second["key"], "")
        self.assertNotIn(b"test-server-pw", storage.VAULT.read_bytes())
        self.assertEqual(self.plan()[1], [])

    def test_no_credentials_by_default(self):
        self.export(False)
        groups, additions, _ = self.plan()
        profiles.merge(self.target, groups, additions, self.fail, self.fail)
        self.assertNotIn("credential_id", self.target.data["hosts"][0])
        self.assertNotIn("private-key-file", str(additions))

    def test_wrong_password_and_damage(self):
        blob = self.export()
        with self.assertRaises(ValueError):
            profiles.read_file(self.path, "incorrect")
        for data in (blob[:-20], blob + b"junk", blob[:50] + b"!!!" + blob[53:], b'{"hosts":[]}'):
            self.path.write_bytes(data)
            with self.assertRaises(ValueError):
                self.plan()
        self.assertEqual(self.target.data["hosts"], [])

    def test_export_errors_preserve_file(self):
        before = self.export()
        for password, repeat, lookup in [("", "", None), ("short", "short", None),
                                         (self.secret, "different", None), (self.secret, self.secret, {}.get)]:
            with self.assertRaises(ValueError):
                profiles.export_file(self.source, self.path, password, repeat, lookup)
            self.assertEqual(self.path.read_bytes(), before)

    def test_save_failure_rolls_back_keyring(self):
        self.export()
        groups, additions, _ = self.plan()
        with patch.object(self.target, "save", side_effect=OSError), self.assertRaises(OSError):
            profiles.merge(self.target, groups, additions, self.keys.__setitem__, self.keys.pop)
        self.assertFalse(self.keys)
        self.assertEqual(self.target.data["hosts"], [])

    def test_protected_target(self):
        self.export()
        self.target.change_password("different-vault-password")
        groups, additions, _ = self.plan()
        profiles.merge(self.target, groups, additions, self.keys.__setitem__, self.keys.pop)
        self.assertNotIn(b"example.org", storage.VAULT.read_bytes())
        self.target.lock()
        self.target.read("different-vault-password")
        self.assertEqual(len(self.target.data["hosts"]), 2)

    def test_theme_preference(self):
        with patch.object(themes, "FILE", self.path):
            for key in themes.THEMES:
                self.assertEqual(themes.save(key), themes.current())
            self.path.write_bytes(b"invalid")
            self.assertEqual(themes.current(), themes.THEMES["bay"])
