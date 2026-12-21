"""Exercise the real Windows launcher without starting a desktop app or installing a runtime."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

BUILDER = Path(__file__).resolve().parents[1] / "scripts/build_portable_exe.py"


@unittest.skipUnless(sys.platform == "win32", "Windows .NET Framework launcher")
class PortableUpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(prefix="vocalis upgrade ")
        cls.addClassCleanup(folder.cleanup)
        cls.root = Path(folder.name)
        # Exercise the builder without assigning legal terms to the checkout.
        scripts = cls.root / "scripts"
        scripts.mkdir()
        shutil.copyfile(BUILDER, scripts / BUILDER.name)
        for launcher in ("Launcher.cs", "Updates.cs"):
            (scripts / "portable_exe").mkdir(exist_ok=True)
            shutil.copyfile(BUILDER.parent / "portable_exe" / launcher, scripts / "portable_exe" / launcher)
        cls.guide = "Vocalis Studio 使用说明.html"
        (cls.root / "docs").mkdir()
        cls.documents = {name: ("TEST ONLY — " + name + "\n").encode("utf-8")
                         for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", cls.guide)}
        for name, data in cls.documents.items():
            directory = cls.root / "docs" if name == cls.guide else cls.root
            (directory / name).write_bytes(data)
        for build in (100, 101):
            package = cls.root / f"{build}.zip"
            with zipfile.ZipFile(package, "x", zipfile.ZIP_DEFLATED) as payload:
                for name in ("vocalis_frontend.exe", "python/python.exe", "resources/info.dat"):
                    payload.writestr("VocalisStudio/runtime/" + name, f"{build}-{name}")
                for name, data in cls.documents.items():
                    payload.writestr("VocalisStudio/runtime/" + name, data)
            command = [sys.executable, "-I", "-B", str(scripts / BUILDER.name), "--app-zip", str(package),
                       "--build-id", f"test-{build}", "--build-number", str(build),
                       "--output", str(cls.root / f"{build}.exe")]
            if build == 101:
                command += ["--upgrade-from", str(cls.root / "100-build/managed.json")]
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL, timeout=40)

    def setUp(self):
        self.base = self.root / self._testMethodName
        self.base.mkdir()
        self.marker = self.base / "VocalisStudio/.vocalis-portable-complete.json"
        self.prepare(100)
        self.before = self.marker.read_bytes()
        self.previous = self.runtime()
        self.settings = self.base / "user_data/project/note"
        self.settings.parent.mkdir(parents=True)
        self.settings.write_bytes(b"preserve")

    def runtime(self):
        return self.marker.parent / json.loads(self.marker.read_bytes())["slot"] / "runtime"

    def prepare(self, build, *, success=True):
        exe = self.base / f"{build}.exe"
        if not exe.exists():
            shutil.copyfile(self.root / exe.name, exe)
        result = subprocess.run([str(exe), "--prepare-only"], timeout=15, capture_output=True)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)

    def assert_preserved(self):
        self.assertEqual(self.marker.read_bytes(), self.before)
        self.assertEqual(self.settings.read_bytes(), b"preserve")
        self.assertEqual((self.previous / "resources/info.dat").read_bytes(), b"100-resources/info.dat")

    def test_missing_or_changed_license_blocks_packaging(self):
        import runpy
        verify = runpy.run_path(str(BUILDER))["verify_release_documents"]
        payload = self.base / "incomplete.zip"
        with zipfile.ZipFile(payload, "w") as bundle:
            with self.assertRaisesRegex(ValueError, "LICENSE"):
                verify(bundle, self.root)
            bundle.writestr("VocalisStudio/runtime/LICENSE", b"other text")
            with self.assertRaisesRegex(ValueError, "LICENSE"):
                verify(bundle, self.root)

    def test_guide_is_required_in_payload_and_next_to_executable(self):
        import runpy
        self.assertEqual((self.root / self.guide).read_bytes(), self.documents[self.guide])
        verify = runpy.run_path(str(BUILDER))["verify_release_documents"]
        with zipfile.ZipFile(self.base / "missing-guide.zip", "w") as bundle:
            for name, data in self.documents.items():
                if name != self.guide:
                    bundle.writestr("VocalisStudio/runtime/" + name, data)
            with self.assertRaisesRegex(ValueError, "使用说明"):
                verify(bundle, self.root)
            bundle.writestr("VocalisStudio/runtime/" + self.guide, b"outdated")
            with self.assertRaisesRegex(ValueError, "使用说明"):
                verify(bundle, self.root)

    def test_cli_needs_its_runtime_sources_and_build_materials(self):
        import runpy
        verify = runpy.run_path(str(BUILDER))["verify_release_documents"]
        prefix = "VocalisStudio/runtime/"
        with zipfile.ZipFile(self.base / "missing-sources.zip", "w") as bundle:
            for name, data in self.documents.items():
                bundle.writestr(prefix + name, data)
            bundle.writestr(prefix + "tool/ffmpeg/ffmpeg.exe", b"CLI")
            with self.assertRaisesRegex(ValueError, "Runtime-Sources.md"):
                verify(bundle, self.root)
            for name in ("Runtime-Sources.md", "Runtime-Sources.sha256.tsv",
                         "Runtime-Inventory.txt", "RUNTIME-NOTICES.md"):
                bundle.writestr(prefix + "licenses/" + name, b"test")
            with self.assertRaisesRegex(ValueError, "ffmpeg-build/BUILD.md"):
                verify(bundle, self.root)

    def test_switch_reuse_and_downgrade(self):
        self.prepare(101)
        self.assertNotEqual(self.runtime(), self.previous)
        for name, data in self.documents.items():
            self.assertEqual((self.runtime() / name).read_bytes(), data)
        self.assertEqual((self.runtime() / "resources/info.dat").read_bytes(), b"101-resources/info.dat")
        self.before = self.marker.read_bytes()
        self.prepare(101)
        self.prepare(100, success=False)
        self.assert_preserved()

    def test_unknown_project_is_not_replaced(self):
        unexpected = self.previous / "unknown/info/project.json"
        unexpected.parent.mkdir(parents=True)
        unexpected.write_bytes(b"{}")
        self.prepare(101, success=False)
        self.assertEqual(unexpected.read_bytes(), b"{}")
        self.assert_preserved()

    def test_in_use_program_is_not_replaced(self):
        with (self.previous / "vocalis_frontend.exe").open("rb"):
            self.prepare(101, success=False)
        self.assert_preserved()

    def test_corrupt_payload_is_not_activated(self):
        content = bytearray((self.root / "101.exe").read_bytes())
        # Change a local ZIP timestamp while keeping the archive readable.
        content[content.index((self.root / "101.zip").read_bytes()) + 10] ^= 4
        (self.base / "101.exe").write_bytes(content)
        self.prepare(101, success=False)
        self.assert_preserved()


if __name__ == "__main__":
    unittest.main()
