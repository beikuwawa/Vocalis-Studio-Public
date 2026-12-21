"""Installer roots follow the executable, never a frozen extraction folder."""
import argparse
import importlib
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class StopAfterArguments(Exception):
    pass


class PortableCliRootTests(unittest.TestCase):
    MODULES = ("setup_install", "source_probe", "v5_language_deployment",
               "v5_deployment", "windows_certificates")

    def test_cli_defaults_follow_executable_and_explicit_root_still_wins(self):
        original_parse = argparse.ArgumentParser.parse_args
        with tempfile.TemporaryDirectory(prefix="portable CLI root ") as directory:
            root = Path(directory)
            installed = root / "installed program"
            explicit = root / "selected root"
            for name in self.MODULES:
                module = importlib.import_module("voicepack_backend." + name)
                for selected in (None, explicit):
                    with self.subTest(module=name, explicit=selected is not None):
                        captured = []

                        def parse_only(parser, args=None):
                            captured.append(original_parse(parser, args))
                            raise StopAfterArguments()

                        arguments = ["models"] if name == "v5_deployment" else []
                        if selected is not None:
                            arguments += ["--app-root", str(selected)]
                        with patch.object(sys, "frozen", True, create=True), \
                                patch.object(sys, "executable", str(installed / "Vocalis.exe")), \
                                patch.object(sys, "_MEIPASS", str(root / "unpacked"), create=True), \
                                patch.object(sys, "argv", [name] + arguments), \
                                patch.object(argparse.ArgumentParser, "parse_args", parse_only):
                            with self.assertRaises(StopAfterArguments):
                                module.main()
                        self.assertEqual(Path(captured[0].app_root).resolve(), (selected or installed).resolve())
            self.assertFalse(installed.exists())  # No install, model, probe or data write.

    def test_launcher_uses_install_root_while_source_bootstrap_remains_read_only(self):
        source = Path(__file__).resolve().parent.parent / "voicepack_ui/installer_gui.py"
        with tempfile.TemporaryDirectory(prefix="portable launcher root ") as directory:
            root = Path(directory)
            installed = root / "installed program"
            with patch.object(sys, "frozen", True, create=True), \
                    patch.object(sys, "executable", str(installed / "Vocalis.exe")), \
                    patch.object(sys, "_MEIPASS", str(root / "unpacked"), create=True):
                namespace = runpy.run_path(str(source), run_name="portable_launcher_test")
            self.assertEqual(namespace["ROOT"], installed.resolve())
            self.assertEqual(namespace["_SOURCE_ROOT"], source.parent.parent)
            self.assertFalse(installed.exists())


if __name__ == "__main__":
    unittest.main()
