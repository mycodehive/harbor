"""Check translation coverage, formatting and startup preferences."""
import ast
from pathlib import Path
import re
from string import Formatter
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import i18n


class LanguageTests(unittest.TestCase):
    def test_coverage(self):
        called = set()
        for script in Path(i18n.__file__).parent.glob("*.py"):
            if script.name == "messages.py":
                continue
            for node in ast.walk(ast.parse(script.read_bytes())):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr":
                    called.add(node.args[0].value)
        self.assertEqual(called, set(i18n.MESSAGES))

    def test_formatting(self):
        def fields(text):
            return sorted((field, spec) for _, field, spec, _ in Formatter().parse(text) if field is not None)

        for source, translations in i18n.MESSAGES.items():
            self.assertEqual(len(translations), 2)
            for translated in translations:
                self.assertTrue(translated.strip())
                self.assertFalse(re.search("[가-힣]", translated))
                self.assertEqual(fields(source), fields(translated))
            for code in i18n.LANGUAGES:
                with patch.object(i18n, "LANGUAGE", code):
                    self.assertTrue(i18n.tr(source, 1234, 456, 789))

    def test_live_update(self):
        with TemporaryDirectory() as tmp, patch.object(i18n, "LANGUAGE", "ko"), patch.object(i18n, "FILE", Path(tmp) / "language"):
            status = i18n.tr("{0} 완료 · {1}", i18n.tr("복사"), "홈")
            for code, expected in (("en", "Copy complete · 홈"), ("ja", "コピー完了 · 홈"), ("ko", "복사 완료 · 홈")):
                i18n.save(code)
                self.assertEqual(i18n.current(status), expected)
            with patch.object(i18n, "atomic_write", side_effect=OSError), self.assertRaises(OSError):
                i18n.save("en")
            self.assertEqual(i18n.LANGUAGE, "ko")

    def test_setting(self):
        with TemporaryDirectory() as tmp, patch.object(i18n, "LANGUAGE", "ko"), patch.object(i18n, "FILE", Path(tmp) / "language"):
            self.assertEqual(i18n.preference(), "ko")
            for code in i18n.LANGUAGES:
                i18n.save(code)
                self.assertEqual(i18n.preference(), code)
            with self.assertRaises(ValueError):
                i18n.save("unknown")
            i18n.FILE.write_bytes(b"invalid")
            self.assertEqual(i18n.preference(), "ko")
