"""Offline coverage for the Windows root-certificate exporter: fake DER through the injectable
enumeration seams, a temporary app root, no network and no dependency on the machine's real store."""

import base64
import hashlib
import io
import os
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import windows_certificates as roots
from voicepack_backend.storage import read_json


def certificate(label):
    return ("test-only DER bytes " + label).encode("utf-8")


def digest_of(*ders):
    joined = "\n".join(sorted(hashlib.sha1(der).hexdigest().upper() for der in ders))
    return hashlib.sha256(joined.encode("ascii")).hexdigest()


def aged():
    """A timestamp one hour in the past: a fixed epoch would be in the future on an old clock."""
    return time.time() - 3600


class WindowsCertificateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="windows_roots_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.pem = self.root / roots.PEM_RELATIVE
        self.sidecar = Path(str(self.pem) + ".json")
        # Every fixture writes under its own temporary root. A substring ban on the repository
        # path would break the documented convention of pointing TEMP at verification/test_tmp
        # (a sandboxed temp dir cannot rename trees), so guard what actually matters: the bundle
        # under test lives inside the fixture and is never the application root's own PEM.
        self.assertTrue(self.pem.is_relative_to(self.root))
        self.assertNotEqual(self.pem.resolve(),
                            (Path(__file__).resolve().parents[1] / roots.PEM_RELATIVE).resolve())
        # Diagnostics are module state; start each test from the same clean slate.
        roots._take_diagnostics()

    def export(self, *pairs):
        with patch.object(roots, "_enumerate", return_value=list(pairs)):
            return roots.ensure(self.root)

    def age(self, path):
        stamp = aged()
        os.utime(path, (stamp, stamp))
        return stamp

    def test_first_call_writes_the_pem_and_its_sidecar(self):
        der = certificate("a")
        self.assertEqual(self.export((der, "ctypes:CU")), self.pem)
        text = self.pem.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(roots.BEGIN))
        self.assertTrue(text.endswith(roots.END + "\n"))
        record = read_json(self.sidecar)
        self.assertEqual(sorted(record), ["count", "fallback_errors", "fingerprint_sha256", "generated_at",
                                          "pem_sha256", "source", "stores_skipped"])
        self.assertEqual(record["fingerprint_sha256"], digest_of(der))
        self.assertEqual(record["pem_sha256"], hashlib.sha256(self.pem.read_bytes()).hexdigest())
        self.assertEqual(record["count"], 1)
        self.assertEqual(record["source"], "ctypes:CU")
        self.assertEqual([record["stores_skipped"], record["fallback_errors"]], [[], []])

    def test_an_unchanged_set_touches_neither_file(self):
        der = certificate("a")
        self.export((der, "ctypes:CU"))
        self.age(self.pem)
        self.age(self.sidecar)
        stamp = (self.pem.stat().st_mtime_ns, self.sidecar.stat().st_mtime_ns)
        sizes = (self.pem.stat().st_size, self.sidecar.stat().st_size)
        self.export((der, "ctypes:CU"))
        self.assertEqual((self.pem.stat().st_mtime_ns, self.sidecar.stat().st_mtime_ns), stamp)
        self.assertEqual((self.pem.stat().st_size, self.sidecar.stat().st_size), sizes)
        self.assertEqual(list(self.pem.parent.glob("*.tmp")), [])

    def test_a_new_root_rewrites_the_pem_and_records_the_new_set(self):
        first, second = certificate("a"), certificate("b")
        self.export((first, "ctypes:CU"))
        stamp = self.age(self.pem)
        self.export((first, "ctypes:CU"), (second, "ctypes:CU"))
        self.assertGreater(self.pem.stat().st_mtime_ns, int(stamp * 10 ** 9))
        text = self.pem.read_text(encoding="utf-8")
        self.assertEqual(text.count(roots.BEGIN), 2)
        body = base64.encodebytes(second).decode("ascii").strip()
        self.assertIn(body, text)
        self.assertEqual(read_json(self.sidecar)["fingerprint_sha256"], digest_of(first, second))

    def test_a_failed_publish_leaves_the_previous_bundle_untouched(self):
        first, second = certificate("a"), certificate("b")
        self.export((first, "ctypes:CU"))
        pem_before, sidecar_before = self.pem.read_bytes(), self.sidecar.read_bytes()
        with patch.object(roots, "_enumerate", return_value=[(second, "ctypes:CU")]), \
                patch.object(os, "replace", side_effect=OSError("test holds the target")):
            with self.assertRaises(OSError):
                roots.ensure(self.root)
        self.assertEqual(self.pem.read_bytes(), pem_before)
        self.assertEqual(self.sidecar.read_bytes(), sidecar_before)
        self.assertEqual(list(self.pem.parent.glob("*.tmp")), [])

    def test_a_root_listed_by_both_stores_is_exported_once(self):
        der = certificate("a")
        with patch.object(roots, "_raw_pairs", return_value=[(der, "ctypes:LM"), (der, "ctypes:CU")]):
            self.assertEqual(roots._enumerate(), [(der, "ctypes:LM, ctypes:CU")])
            roots.ensure(self.root)
        self.assertEqual(self.pem.read_text(encoding="utf-8").count(roots.BEGIN), 1)
        record = read_json(self.sidecar)
        self.assertEqual(record["count"], 1)
        self.assertEqual(record["source"], "ctypes:LM+CU")

    def test_a_broken_crypt32_falls_back_to_the_ssl_store(self):
        der = certificate("a")
        with patch.object(roots, "_ctypes_pairs", side_effect=OSError("crypt32 unavailable")), \
                patch.object(roots, "_ssl_pairs", return_value=[(der, "ssl")]):
            self.assertEqual(roots._enumerate(), [(der, "ssl")])
            roots.ensure(self.root)
        self.assertEqual(read_json(self.sidecar)["source"], "ssl")

    def test_no_certificate_exits_3_and_never_writes_an_empty_bundle(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(roots, "_enumerate", return_value=[]):
            with redirect_stdout(out), redirect_stderr(err):
                code = roots.main(["--app-root", str(self.root)])
        self.assertEqual(code, 3)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("no certificate", err.getvalue())
        self.assertFalse(self.pem.exists())
        self.assertFalse(self.sidecar.exists())

    def test_every_block_is_a_paired_certificate_that_decodes_back(self):
        ders = [certificate(name) for name in ("a", "b", "c")]
        self.export(*[(der, "ctypes:CU") for der in ders])
        raw = self.pem.read_bytes()
        # read_text() hides the carriage returns a translated write would have added, so the
        # line-ending contract is checked on the bytes.
        self.assertTrue(raw.endswith(b"\n"))
        self.assertNotIn(b"\r", raw)
        text = raw.decode("utf-8")
        blocks, body = [], None
        for line in text.splitlines():
            if line == roots.BEGIN:
                self.assertIsNone(body, "a BEGIN marker inside an open block")
                body = []
            else:
                self.assertIsNotNone(body, "content outside a BEGIN/END pair")
                if line == roots.END:
                    blocks.append(base64.decodebytes("\n".join(body).encode("ascii")))
                    body = None
                else:
                    body.append(line)
        self.assertIsNone(body, "an unclosed BEGIN marker")
        self.assertEqual(blocks, ders)

    def test_a_deleted_pem_comes_back_although_the_sidecar_still_matches(self):
        der = certificate("a")
        self.export((der, "ctypes:CU"))
        recorded = read_json(self.sidecar)["fingerprint_sha256"]
        self.pem.unlink()
        with patch.object(roots, "_raw_pairs", return_value=[(der, "ctypes:CU")]):
            self.assertEqual(roots.ensure(self.root), self.pem)
        self.assertEqual(read_json(self.sidecar)["fingerprint_sha256"], recorded)
        self.assertEqual(self.pem.read_text(encoding="utf-8"), roots._bundle_text([(der, "ctypes:CU")]))

    def test_an_unreadable_sidecar_counts_as_no_record(self):
        der = certificate("a")
        self.export((der, "ctypes:CU"))
        expected = self.pem.read_text(encoding="utf-8")
        self.sidecar.write_text("{ truncated by a killed process", encoding="utf-8")
        self.export((der, "ctypes:CU"))
        self.assertEqual(read_json(self.sidecar)["fingerprint_sha256"], digest_of(der))
        self.assertEqual(self.pem.read_text(encoding="utf-8"), expected)

    def test_a_pem_swapped_for_other_valid_certificates_is_written_back(self):
        der = certificate("a")
        self.export((der, "ctypes:CU"))
        stamp = self.age(self.sidecar)
        # Someone replaced the bundle with a different, perfectly well-formed PEM: the recorded
        # fingerprint set still matches, so only the bundle-bytes digest can catch it.
        self.pem.write_text(roots._bundle_text([(certificate("intruder"), "ctypes:CU")]),
                            encoding="utf-8", newline="")
        self.export((der, "ctypes:CU"))
        self.assertGreater(self.pem.stat().st_mtime_ns, int(stamp * 10 ** 9))
        self.assertEqual(self.pem.read_bytes(), roots._bundle_text([(der, "ctypes:CU")]).encode("utf-8"))
        self.assertEqual(read_json(self.sidecar)["pem_sha256"], hashlib.sha256(self.pem.read_bytes()).hexdigest())

    def test_the_unreadable_local_machine_store_is_recorded(self):
        class RefusingLibrary:
            def CertOpenStore(self, *_args):
                return 0

            def CertCloseStore(self, *_args):
                return 1

        der = certificate("a")
        with patch.object(roots, "_crypt32", return_value=RefusingLibrary()), \
                patch.object(roots, "_last_error", return_value=5), \
                patch.object(roots, "_ssl_pairs", return_value=[(der, "ssl")]):
            roots.ensure(self.root)
        record = read_json(self.sidecar)
        self.assertEqual(record["stores_skipped"], [{"store": "ctypes:LM", "error": 5},
                                                     {"store": "ctypes:CU", "error": 5}])
        self.assertEqual(record["source"], "ssl")
        self.assertTrue(record["fallback_errors"], "an empty crypt32 result must be explained too")

    def test_a_wrong_ctypes_binding_is_raised_instead_of_downgraded(self):
        for mistake in (TypeError("wrong restype"), ValueError("bad field type")):
            with patch.object(roots, "_ctypes_pairs", side_effect=mistake), \
                    patch.object(roots, "_ssl_pairs", return_value=[(certificate("a"), "ssl")]):
                with self.assertRaises(type(mistake)):
                    roots._raw_pairs()

    def test_an_unreachable_crypt32_falls_back_and_says_so(self):
        der = certificate("a")
        with patch.object(roots, "_ctypes_pairs", side_effect=ImportError("no WinDLL here")), \
                patch.object(roots, "_ssl_pairs", return_value=[(der, "ssl")]):
            self.assertEqual(roots._enumerate(), [(der, "ssl")])
            roots.ensure(self.root)
        record = read_json(self.sidecar)
        self.assertEqual(record["source"], "ssl")
        self.assertIn("no WinDLL here", " ".join(record["fallback_errors"]))

    def test_a_store_that_opens_but_holds_nothing_is_closed_and_returns_nothing(self):
        closed = []

        class EmptyLibrary:
            def CertOpenStore(self, *_args):
                return 0x1234

            def CertEnumCertificatesInStore(self, *_args):
                return 0

            def CertCloseStore(self, handle, flags):
                closed.append((handle, flags))
                return 1

        library = EmptyLibrary()
        with patch.object(roots, "_last_error", return_value=0):
            self.assertEqual(roots._store_certificates(library, roots.CERT_SYSTEM_STORE_CURRENT_USER,
                                                       "ctypes:CU"), [])
        self.assertEqual(closed, [(0x1234, 0)])

    def test_a_store_that_cannot_open_returns_nothing_and_records_the_reason(self):
        class RefusingLibrary:
            def CertOpenStore(self, *_args):
                return 0

        roots._skipped_stores.clear()
        with patch.object(roots, "_last_error", return_value=5):
            self.assertEqual(roots._store_certificates(RefusingLibrary(), 0, "ctypes:LM"), [])
        self.assertEqual(roots._skipped_stores, [{"store": "ctypes:LM", "error": 5}])

    def test_atomic_write_publishes_without_leaving_a_temporary(self):
        target = self.root / "bundle.txt"
        target.write_text("previous", encoding="utf-8")
        roots._atomic_write(target, "line one\nline two\n")
        self.assertEqual(target.read_bytes(), b"line one\nline two\n")
        self.assertEqual([p.name for p in self.root.iterdir() if p.name != target.name], [])

    def test_atomic_write_keeps_the_previous_file_when_the_publish_fails(self):
        target = self.root / "bundle.txt"
        target.write_text("previous", encoding="utf-8")
        # 打桩打在标准库 os 上而不是 roots.os：换入已收口到 storage.write_text_atomic，
        # 本模块自己不再导入 os（同一个模块对象，作用域与从前一致）。
        with patch.object(os, "replace", side_effect=OSError("target held by antivirus")):
            with self.assertRaises(OSError):
                roots._atomic_write(target, "new content\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "previous")
        self.assertEqual([p.name for p in self.root.iterdir() if p.name != target.name], [])

    def test_atomic_write_never_deletes_another_writers_temporary(self):
        target = self.root / "bundle.txt"
        other = Path(str(target) + ".tmp")
        other.write_text("someone else is writing here", encoding="utf-8")
        roots._atomic_write(target, "new content\n")
        self.assertEqual(target.read_text(encoding="utf-8"), "new content\n")
        self.assertEqual(other.read_text(encoding="utf-8"), "someone else is writing here")

    def test_a_stuck_temporary_never_replaces_the_publish_error(self):
        target = self.root / "bundle.txt"
        target.write_text("previous", encoding="utf-8")
        real_unlink = Path.unlink
        original = os.replace

        def frozen(path, *args, **kwargs):
            raise PermissionError(5, "WinError 32: the scanner holds the temporary")

        def frozen_replace(*args, **kwargs):
            raise OSError("the publish itself failed")

        try:
            Path.unlink = frozen
            os.replace = frozen_replace
            with self.assertRaises(OSError) as caught:
                roots._atomic_write(target, "new content\n")
        finally:
            Path.unlink = real_unlink
            os.replace = original
        self.assertIn("the publish itself failed", str(caught.exception))
        self.assertEqual(target.read_text(encoding="utf-8"), "previous")

    def test_main_reports_the_failure_as_rerunnable_and_stays_silent_on_stdout(self):
        out, err = io.StringIO(), io.StringIO()
        with patch.object(roots, "ensure", side_effect=OSError("crypt32 exploded")):
            with redirect_stdout(out), redirect_stderr(err):
                code = roots.main(["--app-root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("crypt32 exploded", err.getvalue())
        self.assertIn("atomic", err.getvalue())

    def test_main_prints_only_the_absolute_pem_path(self):
        der = certificate("a")
        out, err = io.StringIO(), io.StringIO()
        with patch.object(roots, "_enumerate", return_value=[(der, "ctypes:CU")]):
            with redirect_stdout(out), redirect_stderr(err):
                code = roots.main(["--app-root", str(self.root)])
        lines = [line for line in out.getvalue().splitlines() if line]
        self.assertEqual(code, 0)
        self.assertEqual(lines, [str(self.pem.resolve())])
        self.assertTrue(os.path.isabs(lines[0]))
        self.assertEqual(Path(lines[0]).read_bytes(), self.pem.read_bytes())
        self.assertIn("ctypes:CU", err.getvalue())


class AtomicWriteRetryTests(unittest.TestCase):
    """PEM 的换入必须扛过瞬时句柄占用（360 实测打过一次 WinError 5），且
    ``newline=""`` 的字节语义不得漂移：PEM 是 \n 落盘，绝不能被平台换行转成 \r\n。
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pem_atomic_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_a_transient_denial_of_the_pem_swap_is_retried_with_bytes_untouched(self):
        real_replace = os.replace
        denials = []

        def flaky(src, dst, *_args, **_kwargs):
            if not denials:
                denials.append(Path(dst))
                raise PermissionError(13, "模拟的句柄占用", None, 5)
            return real_replace(src, dst, *_args, **_kwargs)

        target = self.root / "windows-roots.pem"
        text = "-----BEGIN CERTIFICATE-----\nline2\n-----END CERTIFICATE-----\n"
        with patch.object(os, "replace", flaky):
            roots._atomic_write(target, text)
        self.assertEqual(len(denials), 1, "换入必须真的被拒绝过一次，否则用例没有取到证据")
        # 字节级断言钉住 newline=""：\n 原样落盘（read_bytes 对比，不经文本层）。
        self.assertEqual(target.read_bytes(), text.encode("utf-8"))
        self.assertNotIn(b"\r\n", target.read_bytes(), "不得出现平台换行转换")
        self.assertEqual([entry.name for entry in self.root.glob(".*.tmp")], [],
                         "换入后不得留下临时文件")

    def test_a_persistent_denial_reports_the_original_error(self):
        def always_denied(src, dst, *_args, **_kwargs):
            raise PermissionError(13, "换入被模拟的句柄占用", None, 5)

        target = self.root / "windows-roots.pem"
        with patch.object(os, "replace", always_denied), \
                patch("time.sleep", lambda seconds: None):
            with self.assertRaises(PermissionError) as raised:
                roots._atomic_write(target, "text\n")
        self.assertEqual(raised.exception.winerror, 5, "耗尽后抛原始异常，真因不被吞")
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
