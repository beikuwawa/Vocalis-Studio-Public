"""Inert component ZIPs: single-pass install receipts and trust boundaries.

No runtime, import probe, model or user component is executed.  The fixture is
composed from ToolPackageTests, not inherited, so its existing suite is not run
again by unittest discovery.
"""

import copy
import contextlib
import hashlib
import io
import json
import os
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from tests import test_tool_packages as fixtures
from voicepack_backend import tool_packages as packages
from voicepack_backend.storage import read_json


class PackageHashReuseTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.ToolPackageTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def inspect(self, archive=None, index=None):
        report = packages.inspect_package(archive or self.fixture.archive,
            trusted_sources=self.fixture.index if index is None else index)
        self.addCleanup(report.close)
        return report

    def install(self, *, report=None, archive=None, index=None, **kwargs):
        return packages.install_package(archive or self.fixture.archive,
            self.fixture.packages, confirmed=True,
            trusted_sources=self.fixture.index if index is None else index,
            inspection=report, **kwargs)

    def test_inspect_and_install_hash_archive_manifest_once_stream_payload_once(self):
        opened = {}
        real_open = zipfile.ZipFile.open

        def count_open(archive, name, mode="r", *args, **kwargs):
            filename = name.filename if isinstance(name, zipfile.ZipInfo) else name
            if mode == "r" and filename in self.fixture.assets:
                opened[filename] = opened.get(filename, 0) + 1
            return real_open(archive, name, mode, *args, **kwargs)

        with patch.object(packages, "_hash_stream", wraps=packages._hash_stream) as archive_hash, \
             patch.object(packages, "_hash_manifest", wraps=packages._hash_manifest) as manifest_hash, \
             patch.object(zipfile.ZipFile, "open", count_open), \
             patch.object(packages, "_hash_file", side_effect=AssertionError("no extra disk hash")), \
             patch.object(packages, "file_hash", side_effect=AssertionError("no extra disk hash")), \
             patch.object(packages, "_verify_tree", side_effect=AssertionError("no full tree reread")):
            report = self.inspect()
            result = self.install(report=report)
        self.assertEqual(archive_hash.call_count, 1)
        self.assertEqual(manifest_hash.call_count, 1)
        self.assertEqual(opened, {name: 1 for name in self.fixture.assets})
        for name, expected in self.fixture.assets.items():
            self.assertEqual((Path(result["root"]) / name).read_bytes(), expected)
        self.assertEqual(read_json(self.fixture.packages / ".journals" /
            (result["transaction_id"] + ".json"))["state"], "complete")

    def test_report_dictionary_changes_cannot_change_internal_manifest_receipt(self):
        report = self.inspect()
        original_manifest = copy.deepcopy(report["manifest"])
        original_archive_sha = report["archive_sha256"]
        report["manifest"]["version"] = "injected-version"
        report["manifest"]["files"][0]["sha256"] = "0" * 64
        report["manifest"]["runtime"]["python"] = "outside/python.exe"
        report["archive_sha256"] = "0" * 64
        report["trusted"] = False
        result = self.install(report=report)
        self.assertEqual(result["package_id"],
            original_manifest["version"] + "-" + original_archive_sha[:16])
        self.assertEqual(read_json(Path(result["root"]) / packages.MANIFEST_NAME), original_manifest)

    def test_closed_inspection_cannot_authorize_installation(self):
        report = self.inspect()
        report.close()
        with self.assertRaises(packages.ToolPackageError):
            self.install(report=report)
        self.assertFalse(self.fixture.packages.exists())

    def test_plain_serialized_report_cannot_be_used_as_live_inspection(self):
        report = self.inspect()
        serialized = copy.deepcopy(dict(report))
        with self.assertRaises(packages.ToolPackageError):
            self.install(report=serialized)
        self.assertFalse(self.fixture.packages.exists())

    @unittest.skipUnless(os.name == "nt", "native Windows share denial contract")
    def test_windows_live_inspection_blocks_write_and_replace_then_releases(self):
        replacement = self.fixture.root / "replacement.zip"
        replacement.write_bytes(self.fixture.archive.read_bytes())
        report = self.inspect()
        with self.assertRaises(OSError):
            with self.fixture.archive.open("r+b") as target:
                target.write(b"X")
        with self.assertRaises(OSError):
            os.replace(replacement, self.fixture.archive)
        self.assertTrue(replacement.exists())
        report.close()
        os.replace(replacement, self.fixture.archive)
        self.assertFalse(replacement.exists())

    def test_current_external_trust_revocation_overrides_live_inspection(self):
        index = copy.deepcopy(self.fixture.index)
        report = self.inspect(index=index)
        index["packages"][0]["revoked"] = True
        with self.assertRaises(packages.ToolPackageError):
            self.install(report=report, index=index)
        self.assertFalse(self.fixture.packages.exists())

    def test_inspection_cannot_be_reused_for_another_archive(self):
        report = self.inspect()
        other, other_index = self.fixture.make_package(version="another-input")
        with self.assertRaises(packages.ToolPackageError):
            self.install(archive=other, index=other_index, report=report)
        self.assertFalse(self.fixture.packages.exists())

    def test_same_version_requires_explicit_force_and_keeps_previous_package(self):
        first = self.install()
        assets = dict(self.fixture.assets)
        assets["gsv/GPT_SoVITS/core.py"] = b"second inert version of fixture\n"
        archive, new_index = self.fixture.make_package(assets=assets,
            path=self.fixture.root / "same-version-different.zip")
        index = {"schema_version": 1,
            "packages": self.fixture.index["packages"] + new_index["packages"]}
        report = self.inspect(archive, index)
        with self.assertRaises(packages.ToolPackageConflict) as failure:
            self.install(archive=archive, index=index, report=report)
        self.assertTrue(failure.exception.versions)
        self.assertEqual(self.fixture.status(index)["active"], first["package_id"])
        second = self.install(archive=archive, index=index, report=report, force=True)
        self.assertNotEqual(first["package_id"], second["package_id"])
        self.assertTrue(Path(first["root"]).is_dir())
        self.assertEqual(self.fixture.status(index)["active"], second["package_id"])

    def test_force_does_not_bypass_confirmation_or_unknown_external_trust(self):
        report = self.inspect()
        with self.assertRaises(packages.ToolPackageError):
            packages.install_package(self.fixture.archive, self.fixture.packages,
                confirmed=False, force=True, trusted_sources=self.fixture.index,
                inspection=report)
        self.assertFalse(self.fixture.packages.exists())
        with self.assertRaises(packages.ToolPackageError):
            self.install(report=report, force=True,
                index={"schema_version": 1, "packages": []})
        self.assertFalse(self.fixture.packages.exists())

    def test_stage_recovery_does_not_trust_changed_completed_files(self):
        cancelled = [False]
        real_read = zipfile.ZipExtFile.read

        def cancel_after_payload(stream, *args, **kwargs):
            value = real_read(stream, *args, **kwargs)
            if stream.name == "runtime/python.exe" and value:
                cancelled[0] = True
            return value

        with patch.object(zipfile.ZipExtFile, "read", cancel_after_payload), \
             self.assertRaises(packages.ToolPackageCancelled):
            self.install(cancel=lambda: cancelled[0])
        journal_path = next((self.fixture.packages / ".journals").glob("*.json"))
        journal = read_json(journal_path)
        staged = self.fixture.packages / journal["stage"] / "runtime/python.exe"
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(b"untrusted residual data")
        with patch.object(packages, "_verify_tree", side_effect=AssertionError("stage is re-extracted")):
            result = packages.recover_installation(self.fixture.packages, journal_path.stem,
                confirmed=True, trusted_sources=self.fixture.index)
        self.assertEqual((Path(result["root"]) / "runtime/python.exe").read_bytes(),
            self.fixture.assets["runtime/python.exe"])

    def test_published_recovery_independently_verifies_destination_once(self):
        with patch.object(packages, "_write_registry", side_effect=OSError("injected registry failure")):
            with self.assertRaisesRegex(OSError, "injected registry failure"):
                self.install()
        journal_path = next((self.fixture.packages / ".journals").glob("*.json"))
        journal = read_json(journal_path)
        self.assertEqual(journal["phase"], "published")
        with patch.object(packages, "_verify_tree", wraps=packages._verify_tree) as verify:
            result = packages.recover_installation(self.fixture.packages, journal_path.stem,
                confirmed=True, trusted_sources=self.fixture.index)
        self.assertEqual(verify.call_count, 1)
        self.assertEqual(Path(verify.call_args.args[0]), Path(result["root"]))

    def test_progress_reports_phases_and_throttles_small_file_updates(self):
        assets = dict(self.fixture.assets)
        assets.update({"gsv/small/%03d.bin" % i: b"inert\n" for i in range(160)})
        archive, index = self.fixture.make_package(version="progress-small", assets=assets)
        events = []
        report = packages.inspect_package(archive, trusted_sources=index, progress=events.append)
        self.addCleanup(report.close)
        self.install(archive=archive, index=index, report=report, progress=events.append)
        phases = [event["phase"] for event in events]
        self.assertIn("checking_archive", phases)
        self.assertIn("extracting", phases)
        self.assertEqual(phases[-1], "complete")
        extraction = [event for event in events if event["phase"] == "extracting"]
        self.assertLess(len(extraction), len(assets) // 4,
            "small files must not each enqueue a GUI progress signal")
        positions = [event["current"] for event in extraction if "current" in event]
        self.assertEqual(positions, sorted(positions))

    @unittest.skipUnless(os.name == "nt", "native Windows output write guard")
    def test_fresh_output_guard_denies_same_size_write_before_publication(self):
        attempted, blocked = [], []
        original_inventory = packages._inventory_tree

        def attempt_write(directory, *args, **kwargs):
            directory = Path(directory)
            if ".staging" in directory.parts and not attempted:
                attempted.append(str(directory))
                target = directory / "runtime/python.exe"
                try:
                    target.write_bytes(b"X" * len(self.fixture.assets["runtime/python.exe"]))
                except OSError:
                    blocked.append(True)
            return original_inventory(directory, *args, **kwargs)

        with patch.object(packages, "_inventory_tree", attempt_write):
            result = self.install()
        self.assertEqual(len(attempted), 1)
        self.assertEqual(blocked, [True], "live output handles must deny other writers")
        self.assertEqual((Path(result["root"]) / "runtime/python.exe").read_bytes(),
            self.fixture.assets["runtime/python.exe"])

    @unittest.skipUnless(os.name == "nt", "native Windows output FileID guard")
    def test_replaced_same_size_output_identity_rejects_registration_keeps_previous(self):
        first = self.install()
        registry_path = self.fixture.packages / packages.REGISTRY_NAME
        before = registry_path.read_bytes()
        archive, new_index = self.fixture.make_package(version="guard-replacement")
        index = {"schema_version": 1,
            "packages": self.fixture.index["packages"] + new_index["packages"]}
        replacement = self.fixture.root / "same-size-output.bin"
        replacement.write_bytes(b"X" * len(self.fixture.assets["runtime/python.exe"]))
        replaced = []
        original_publish = packages.publish_new_directory

        def replace_output(source, destination):
            # Windows denies replacement while staging handles remain open.
            # Exercise the necessary close->rename boundary instead.
            os.replace(replacement, Path(source) / "runtime/python.exe")
            replaced.append(True)
            return original_publish(source, destination)

        with patch.object(packages, "publish_new_directory", replace_output), \
             self.assertRaises(packages.ToolPackageError):
            self.install(archive=archive, index=index)
        self.assertEqual(replaced, [True], "exercise a permitted rename, not just a denied write")
        self.assertEqual(registry_path.read_bytes(), before)
        self.assertEqual(self.fixture.status(index)["active"], first["package_id"])
        self.assertEqual((Path(first["root"]) / "runtime/python.exe").read_bytes(),
            self.fixture.assets["runtime/python.exe"])

    @unittest.skipUnless(os.name == "nt", "native Windows guard transfer and CRT limit")
    def test_native_guards_exceed_crt_limit_without_retaining_file_descriptors(self):
        source = self.fixture.root / "one-byte-guard-fixture.bin"
        source.write_bytes(b"x")
        proof = packages._WrittenTree()
        try:
            for index in range(8300):
                name = "guard-%05d" % index
                proof.handles[name] = packages._open_locked_archive(source)
                proof.finish(name)
            self.assertEqual(len(proof.handles), 0)
            self.assertEqual(len(proof.native_guards), 8300)
            self.assertEqual(len(proof.identities), 8300)
            with self.assertRaises(OSError):
                source.open("r+b")
        finally:
            proof.close()
        self.assertFalse(proof.handles)
        self.assertFalse(proof.native_guards)
        with source.open("r+b"):
            pass
        self.assertEqual(source.read_bytes(), b"x")

    def test_corrupt_payload_crc_cannot_register_even_if_archive_is_allowlisted(self):
        # Intentionally authorized but malformed inert ZIP. This isolates the
        # extraction CRC/content check from the archive trust gate.
        with zipfile.ZipFile(self.fixture.archive) as archive:
            item = archive.getinfo("runtime/python.exe")
            offset = item.header_offset
        with self.fixture.archive.open("r+b") as handle:
            handle.seek(offset + 26)
            name_length = int.from_bytes(handle.read(2), "little")
            extra_length = int.from_bytes(handle.read(2), "little")
            handle.seek(offset + 30 + name_length + extra_length)
            value = handle.read(1)
            handle.seek(-1, 1)
            handle.write(bytes([value[0] ^ 1]))
        index = copy.deepcopy(self.fixture.index)
        index["packages"][0]["archive_sha256"] = hashlib.sha256(self.fixture.archive.read_bytes()).hexdigest()
        with self.assertRaisesRegex(packages.ToolPackageError, "CRC"):
            self.install(index=index)
        self.assertFalse((self.fixture.packages / packages.REGISTRY_NAME).exists())

    def test_trust_revoked_during_extraction_preserves_old_registry(self):
        first = self.install()
        before = (self.fixture.packages / packages.REGISTRY_NAME).read_bytes()
        archive, next_index = self.fixture.make_package(version="revoke-during")
        index = {"schema_version": 1, "packages": self.fixture.index["packages"] + next_index["packages"]}
        def progress(event):
            if event["phase"] == "extracting" and event.get("current") == event.get("total"):
                index["packages"][-1]["revoked"] = True
        with self.assertRaisesRegex(packages.ToolPackageError, "撤销"):
            self.install(archive=archive, index=index, progress=progress)
        self.assertEqual((self.fixture.packages / packages.REGISTRY_NAME).read_bytes(), before)
        self.assertEqual(self.fixture.status(index)["active"], first["package_id"])

    def test_cli_force_still_requires_confirm_and_external_trust(self):
        index_path = self.fixture.root / "trusted.json"
        index_path.write_text(json.dumps(self.fixture.index), encoding="utf-8")
        args = ["install", str(self.fixture.archive), "--packages-root", str(self.fixture.packages),
                "--trusted-sources", str(index_path), "--force"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(packages.main(args), 2)
        self.assertIn("尚未确认", stderr.getvalue())
        self.assertFalse(self.fixture.packages.exists())
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            self.assertEqual(packages.main(args + ["--confirm"]), 0)
        self.assertIn('"state": "registered"', stdout.getvalue())
        self.assertIn("解压中", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
