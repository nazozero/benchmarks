import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from .features import BUNDLES, arguments, modules, verify_files, verify_loaded
from .visibility import selected_case, visible


class FeatureScope(unittest.TestCase):
    def test_scope(self):
        o = SimpleNamespace(profile={}, only=[], include_internal=True, include_lua=False)
        for name in ("eval", "EVALSHA_RO", "FUNCTION|LOAD", "SCRIPT|HELP", "FCALL_RO"):
            self.assertFalse(visible(o, name))
        self.assertTrue(visible(o, "SENTINEL|PENDING-SCRIPTS"))
        self.assertFalse(selected_case(o, "custom", {"GET", "SCRIPT"}))
        o.include_lua = True
        self.assertTrue(visible(o, "FUNCTION|LOAD"))

    def test_bundles(self):
        for engine, names in BUNDLES.items():
            with tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                exe = root / (engine + "-server")
                with self.assertRaisesRegex(ValueError, "missing"):
                    modules(exe, engine, tmp)
                self.assertEqual(modules(exe, engine, minimal=True), {})
                for name in names:
                    (root / name).write_bytes(b"original")
                files = modules(exe, "resp", tmp)
                self.assertEqual(arguments(files)[1::2], [str(root / n) for n in names])
                verify_files(files)
                with self.assertRaisesRegex(RuntimeError, "not mapped"):
                    verify_loaded("self", files)
                (root / names[0]).write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "changed"):
                    verify_files(files)
