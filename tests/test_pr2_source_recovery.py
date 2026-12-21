"""PR #2 recovery regressions: small real files, local HTTP only; no component install."""

import hashlib
import io
import json
import ctypes
import os
import subprocess
import sys
import socket
import tempfile
import threading
import time
import unittest
import urllib.request
import zipfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from voicepack_backend import (proxy_channels, setup_assets, source_probe, source_selection,
                               v5_deployment, v5_language_deployment)
from voicepack_backend.storage import read_json, write_json


class TempCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="PR2 来源 恢复 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        source_selection.deactivate()
        self.addCleanup(source_selection.deactivate)

    def write(self, relative, payload):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path


class CachedOriginTests(TempCase):
    payload = b"small verified model bytes"

    def test_full_cache_fires_one_explicit_non_url_origin(self):
        path = self.write("stage/weight.bin", self.payload)
        served = []
        with patch.object(v5_deployment, "_fetch", side_effect=AssertionError("network")):
            result = v5_deployment.download(["https://a.test/weight"], path, len(self.payload),
                                           hashlib.sha256(self.payload).hexdigest(), on_origin=served.append)
        self.assertEqual(result.read_bytes(), self.payload)
        self.assertEqual(served, [v5_deployment.VERIFIED_CACHE_ORIGIN])
        self.assertFalse(served[0].startswith("https://"))

    def test_complete_partial_is_verified_and_credited_as_cache_not_network(self):
        path = self.root / "stage/weight.bin"
        self.write("stage/weight.bin.part", self.payload)
        served = []
        with patch.object(v5_deployment.urllib.request, "urlopen", side_effect=AssertionError("network")):
            v5_deployment.download("https://a.test/weight", path, len(self.payload),
                                   hashlib.sha256(self.payload).hexdigest(), on_origin=served.append)
        self.assertEqual(path.read_bytes(), self.payload)
        self.assertEqual(served, [v5_deployment.VERIFIED_CACHE_ORIGIN])

    def test_invalid_cache_does_not_emit_verified_receipt_or_get_published(self):
        path = self.write("stage/weight.bin", self.payload)
        served = []
        with patch.object(v5_deployment, "_fetch", side_effect=OSError("offline")):
            with self.assertRaisesRegex(ValueError, "所有来源"):
                v5_deployment.download("https://a.test/weight", path, len(self.payload),
                                       "0" * 64, retries=1, on_origin=served.append)
        self.assertEqual(served, [])
        self.assertEqual(path.read_bytes(), self.payload)
        self.assertFalse((self.root / "tool").exists())

    def test_v5_cached_weight_finishes_publication_and_manifest(self):
        name = "test-v5.pth"
        self.write("tool/.v5-staging/models/" + name, self.payload)
        self.write("tool/gsv/GPT_SoVITS/pretrained_models/s1v3.ckpt", b"small GPT fixture")
        identities = {name: (len(self.payload), hashlib.sha256(self.payload).hexdigest())}
        with patch.object(v5_deployment, "MODEL_FILES", identities), \
                patch.object(v5_deployment.urllib.request, "urlopen", side_effect=AssertionError("network")):
            v5_deployment.models(self.root)
        target = self.root / "tool/gsv/GPT_SoVITS/pretrained_models/gsv-v5-pretrained" / name
        self.assertEqual(target.read_bytes(), self.payload)
        manifest = read_json(self.root / "tool/v5_models_manifest.json")
        self.assertEqual(manifest["files"][name]["origin"], "verified_cache")

    def test_shared_models_and_archive_finish_from_verified_cache(self):
        self.write("tool/gsv/runtime/python.exe", b"fixture - never executed")
        (self.root / "tool/gsv/GPT_SoVITS").mkdir(parents=True)
        self.write("verification/install/shared_assets/models/small.bin", self.payload)
        member = b"small dictionary fixture"
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as stream:
            stream.writestr("package/tiny.dat", member)
            stream.writestr("package/LICENSE", "fixture license")
        packed = archive.getvalue()
        self.write("verification/install/shared_assets/tiny.zip", packed)
        models = {"small.bin": {"size": len(self.payload), "sha256": hashlib.sha256(self.payload).hexdigest()}}
        archives = {"tiny": {"name": "tiny.zip", "size": len(packed),
                             "sha256": hashlib.sha256(packed).hexdigest(),
                             "relative": "resources/tiny", "files": {
                                 "tiny.dat": {"size": len(member), "sha256": hashlib.sha256(member).hexdigest()}}}}
        with patch.object(setup_assets, "MODEL_FILES", models), \
                patch.object(setup_assets, "ARCHIVES", archives), \
                patch.object(v5_deployment.urllib.request, "urlopen", side_effect=AssertionError("network")):
            result = setup_assets.ensure_shared_assets(self.root)
        self.assertTrue(result["complete"])
        self.assertEqual((self.root / "tool/gsv/resources/tiny/tiny.dat").read_bytes(), member)
        receipt = read_json(self.root / "tool/shared_assets_manifest.json")
        self.assertEqual(receipt["origins"]["small.bin"], "verified_cache")
        self.assertEqual(receipt["origins"]["tiny"]["origin"], "verified_cache")
        self.assertIsNone(receipt["origins"]["tiny"]["url"])


class MalformedSelectionTests(TempCase):
    def test_unhashable_order_members_warn_and_preserve_valid_channels(self):
        now = datetime.now(timezone.utc)
        urls = ["https://a.test/file", "https://b.test/file"]
        for order in ([[]], [{}], [["x"]], [urls[0], {"url": urls[1]}]):
            with self.subTest(order=order):
                path = self.root / "selection.json"
                write_json(path, {"schema_version": 1, "created_at": now.isoformat(),
                                  "selections": {source_selection.set_fingerprint(urls): {
                                      "order": order, "channels": {urls[0]: "direct"}}}})
                warnings = []
                selected = source_selection.load(path, now=now, warn=warnings.append)
                self.assertEqual(selected.order_for(urls), urls)
                self.assertEqual(selected.channel_for(urls[0]), "direct")
                self.assertEqual(len([item for item in warnings if "order" in item]), 1)


class NltkPacTests(unittest.TestCase):
    def tearDown(self):
        source_selection.deactivate()

    def test_selected_pac_uses_same_discovered_opener_and_timeout(self):
        url = v5_language_deployment.CANDIDATES[0] + ".zip"
        selected = source_selection.Selection({"test": {"channels": {url: "pac"}}})
        source_selection.activate(selected)
        pac = Mock(return_value="via PAC")
        request = urllib.request.Request(url)
        with patch.object(proxy_channels, "discover", return_value=pac) as discover, \
                patch.object(v5_language_deployment.urllib.request, "urlopen") as default:
            self.assertEqual(v5_language_deployment.open_source(request, timeout=7), "via PAC")
        discover.assert_called_once_with()
        pac.assert_called_once_with(request, timeout=7)
        default.assert_not_called()

    def test_selected_pac_unavailable_keeps_explicit_default_fallback(self):
        url = v5_language_deployment.CANDIDATES[0] + ".xml"
        source_selection.activate(source_selection.Selection({"x": {"channels": {url: "pac"}}}))
        with patch.object(proxy_channels, "discover", return_value=None), \
                patch.object(v5_language_deployment.urllib.request, "urlopen", return_value="default") as default:
            request = urllib.request.Request(url)
            self.assertEqual(v5_language_deployment.open_source(request, timeout=6), "default")
            default.assert_called_once_with(request, timeout=6)


class SlowHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.request_seen.set()
        try:
            if self.path == "/headers":
                for value in b"HTTP/1.0 206 Partial Content\r\n":
                    self.wfile.write(bytes([value]))
                    self.wfile.flush()
                    time.sleep(.03)
                return
            if self.path == "/no-headers":
                # No status/headers; the peer remains open much longer than the budget.
                self.connection.settimeout(3)
                self.connection.recv(1)
                return
            self.send_response(206)
            self.send_header("Content-Range", "bytes 0-1023/1024")
            self.send_header("Content-Length", "1024")
            self.end_headers()
            for _ in range(1024):
                self.wfile.write(b"x")
                self.wfile.flush()
                if self.path != "/fast":
                    time.sleep(.03)
        except (OSError, ConnectionError):
            pass  # The expected deadline path closes the transport socket.


class ProbeAbsoluteDeadlineTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), SlowHandler)
        self.server.daemon_threads = True
        self.server.request_seen = threading.Event()
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02})
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({})).open

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)
        self.assertFalse(self.thread.is_alive())

    def url(self, path):
        return "http" + "://127.0.0.1:%d%s" % (self.server.server_port, path)

    def test_body_headers_and_missing_headers_obey_absolute_budget_and_reap_child(self):
        for path in ("/body", "/headers", "/no-headers"):
            with self.subTest(path=path):
                self.server.request_seen.clear()
                before = time.monotonic()
                row = source_probe.probe_source(self.opener, self.url(path), "file", 1024,
                                               cap=1024, socket_timeout=2, deadline=.8)
                duration = time.monotonic() - before
                self.assertTrue(self.server.request_seen.wait(.1), "child must actually reach the local server")
                self.assertIn("deadline", row["error"], row)
                self.assertLess(duration, 1.25, row)
                self.assertEqual(row["deadline_scope"], "process/connect/headers/body")
                self.assertIsNotNone(row.get("probe_pid"))
                self.assertIsNotNone(row.get("probe_exit_code"), "transport child must be reaped")
                self.assertFalse(row["reachable"])

    def test_fast_real_http_source_still_reports_bytes_and_reaps_child(self):
        row = source_probe.probe_source(self.opener, self.url("/fast"), "file", 1024,
                                       cap=1024, socket_timeout=2, deadline=2)
        self.assertTrue(row["reachable"], row)
        self.assertEqual(row["bytes"], 1024)
        self.assertEqual(row["probe_exit_code"], 0)

    def test_parent_interruption_reaps_waiting_child(self):
        children = []
        real = source_probe.subprocess.Popen

        def interrupting_child(*args, **kwargs):
            process = real(*args, **kwargs)
            children.append(process)
            process.communicate = Mock(side_effect=KeyboardInterrupt())
            return process

        with patch.object(source_probe.subprocess, "Popen", side_effect=interrupting_child):
            with self.assertRaises(KeyboardInterrupt):
                source_probe.probe_source(self.opener, self.url("/body"), "file", 1024, deadline=3)
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].poll())
        self.assertTrue(all(stream.closed for stream in
                            (children[0].stdin, children[0].stdout, children[0].stderr)))

    @unittest.skipUnless(os.name == "nt", "WindowsJob parent-death behavior is Windows-only")
    def test_killing_probe_parent_cleans_its_real_transport_child(self):
        with tempfile.TemporaryDirectory(prefix="probe_parent_cancel_") as directory:
            pid_path = Path(directory) / "transport_pid.txt"
            script = ("from pathlib import Path; import urllib.request; "
                      "from voicepack_backend import source_probe as p; "
                      "real=p.subprocess.Popen; "
                      "capture=lambda *a,**k: record(real(*a,**k)); "
                      "record=lambda child: (Path(%r).write_text(str(child.pid)),child)[1]; "
                      "p.subprocess.Popen=capture; "
                      "p.probe_source(urllib.request.build_opener(urllib.request.ProxyHandler({})).open, "
                      "%r, 'file', 1024, socket_timeout=20, deadline=20)" %
                      (str(pid_path), self.url("/no-headers")))
            parent = subprocess.Popen([sys.executable, "-B", "-c", script],
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      cwd=str(Path(__file__).resolve().parents[1]),
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            child_handle = None
            try:
                self.assertTrue(self.server.request_seen.wait(4), "real child must enter HTTP request")
                child_pid = int(pid_path.read_text())
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
                kernel.OpenProcess.restype = ctypes.c_void_p
                kernel.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
                kernel.WaitForSingleObject.restype = ctypes.c_ulong
                kernel.CloseHandle.argtypes = [ctypes.c_void_p]
                child_handle = kernel.OpenProcess(0x100000, False, child_pid)
                self.assertTrue(child_handle, "transport must still be alive before cancel")
                parent.kill()
                parent.wait(timeout=3)
                self.assertEqual(kernel.WaitForSingleObject(child_handle, 2500), 0,
                                 "WindowsJob must clean transport when probe parent is killed")
            finally:
                if parent.poll() is None:
                    parent.kill()
                parent.communicate(timeout=3)
                if child_handle:
                    kernel.CloseHandle(child_handle)

    def test_zero_budget_does_not_start_transport(self):
        with patch.object(source_probe.subprocess, "Popen") as popen:
            row = source_probe.probe_source(self.opener, self.url("/fast"), "file", 1024,
                                           deadline=0)
        popen.assert_not_called()
        self.assertFalse(row["reachable"])
        self.assertIn("positive", row["error"])


if __name__ == "__main__":
    unittest.main()
