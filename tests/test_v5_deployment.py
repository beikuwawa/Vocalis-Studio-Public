import contextlib
import hashlib
import io
import json
import subprocess
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from voicepack_backend import v5_deployment as deployment
from voicepack_backend import v5_language_deployment as language
from voicepack_backend.storage import object_hash, read_json, write_json


class FakeResponse(io.BytesIO):
    def __init__(self, content, status=200, headers=None):
        super().__init__(content)
        self.status, self.headers = status, headers or {}


class SecurityDenialEvidenceTests(unittest.TestCase):
    """pip 的非零退出只有靠它自己写的 --log，才能分清"索引卡住"和"安全软件拒写"。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="pip_log_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.log = self.root / "pip.log"

    def test_a_refused_executable_write_is_read_back(self):
        self.log.write_text(
            "Looking in indexes: https://pypi.org/simple\n"
            "ERROR: Could not install packages due to an OSError: [Errno 13] Permission denied: "
            "'D:\\app\\tool\\gsv\\runtime\\Lib\\site-packages\\onnxruntime\\capi\\onnxruntime.dll'\n"
            "Consider using the `--user` option or check the permissions.\n", encoding="utf-8")
        found = deployment.security_denial_in(self.log)
        self.assertIn("onnxruntime.dll", found)

    def test_a_stalled_index_is_not_a_denial(self):
        self.log.write_text("WARNING: Retrying (Retry(total=4)) after connection broken by "
                            "'ReadTimeoutError'\nERROR: Could not find a version that satisfies "
                            "the requirement torch\n", encoding="utf-8")
        self.assertIsNone(deployment.security_denial_in(self.log))

    def test_a_missing_log_is_not_a_denial(self):
        self.assertIsNone(deployment.security_denial_in(self.root / "nope.log"))

    def test_a_stale_denial_line_is_not_read_back_as_this_attempts_cause(self):
        # pip 的 --log 是追加模式：上一轮留下的拒绝行若不清掉，这一次的网络故障会被误判成
        # 拒写——白等两次 security_pause，还给出错误的结论。
        self.log.write_text("[Errno 13] Permission denied: 'D:\\app\\onnxruntime.dll'\n",
                            encoding="utf-8")
        attempts = []

        def fake_run(argv, **kwargs):
            attempts.append(argv)
            return subprocess.CompletedProcess(argv, 1)

        with patch.object(deployment.subprocess, "run", fake_run), \
                patch.object(deployment.time, "sleep", lambda seconds: None):
            with self.assertRaises(deployment.TransientNetworkError):
                deployment.run_with_retry(["pip", "install"], attempts=2, label="pip torch",
                                          evidence=self.log, security_attempts=2)
        self.assertEqual(len(attempts), 2)

    def test_a_denied_write_is_retried_after_a_pause_to_keep_the_tree_complete(self):
        # 实测（2026-10-17）：被拒的文件在热度过去后能落盘。所以第一次拒写不是终点，
        # 而是"等一下、把同一次写入原样做完整"——先要完整性，再谈失败。
        attempts = []

        def fake_run(argv, **kwargs):
            attempts.append(argv)
            if len(attempts) == 1:
                self.log.write_text("[Errno 13] Permission denied: 'D:\\app\\onnxruntime.dll'\n",
                                    encoding="utf-8")
                return subprocess.CompletedProcess(argv, 1)
            self.log.write_text("Successfully installed onnxruntime-gpu\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0)

        with patch.object(deployment.subprocess, "run", fake_run), \
                patch.object(deployment.time, "sleep", lambda seconds: None):
            finished = deployment.run_with_retry(["pip", "install"], attempts=3,
                                                 label="pip v5 requirements", evidence=self.log)
        self.assertEqual(finished.returncode, 0)
        self.assertEqual(len(attempts), 2)

    def test_a_write_refused_every_time_stops_after_the_security_attempts(self):
        attempts = []

        def fake_run(argv, **kwargs):
            attempts.append(argv)
            self.log.write_text("[Errno 13] Permission denied: 'D:\\app\\onnxruntime.dll'\n",
                                encoding="utf-8")
            return subprocess.CompletedProcess(argv, 1)

        with patch.object(deployment.subprocess, "run", fake_run), \
                patch.object(deployment.time, "sleep", lambda seconds: None):
            with self.assertRaises(deployment.SecurityBlockedError) as caught:
                deployment.run_with_retry(["pip", "install"], attempts=3,
                                          label="pip v5 requirements", evidence=self.log,
                                          security_attempts=2)
        # 1 次原始 + 2 次"等热度过去后重做" = 3 次，然后如实报错，不再盲重试。
        self.assertEqual(len(attempts), 3)
        self.assertIn("安全软件连续", str(caught.exception))

    def test_a_plain_nonzero_exit_still_goes_through_the_retry_loop(self):
        attempts = []

        def fake_run(argv, **kwargs):
            attempts.append(argv)
            return subprocess.CompletedProcess(argv, 1)

        with patch.object(deployment.subprocess, "run", fake_run), \
                patch.object(deployment.time, "sleep", lambda seconds: None):
            with self.assertRaises(deployment.TransientNetworkError):
                deployment.run_with_retry(["pip", "install"], attempts=2, label="pip torch",
                                          evidence=self.log)
        self.assertEqual(len(attempts), 2)


class MirrorTests(unittest.TestCase):
    """A candidate list is one pinned resource reached through several transports."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mirror_fixture_")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "model.bin"
        self.content = b"pinned-payload"
        self.digest = hashlib.sha256(self.content).hexdigest()
        self.origin = "https://huggingface.co/test/resolve/pinned/model.bin"
        self.mirror = "https://hf-mirror.com/test/resolve/pinned/model.bin"

    def download(self, responses):
        with patch.object(deployment.urllib.request, "urlopen", side_effect=responses) as opened:
            result = deployment.download([self.origin, self.mirror], self.path,
                                         len(self.content), self.digest, retries=1)
        return result, [call[0][0].full_url for call in opened.call_args_list]

    def test_unreachable_origin_falls_through_to_the_mirror(self):
        result, urls = self.download([urllib.error.URLError("502"),
                                      FakeResponse(self.content, 200, {"Content-Length": str(len(self.content))})])
        self.assertEqual(result, self.path)
        self.assertEqual(urls, [self.origin, self.mirror])
        self.assertEqual(self.path.read_bytes(), self.content)
        self.assertFalse(self.path.with_name("model.bin.part").exists())

    def test_candidate_with_wrong_bytes_is_discarded_before_the_next_is_tried(self):
        result, urls = self.download([FakeResponse(b"x" * len(self.content), 200, {"Content-Length": str(len(self.content))}),
                                      FakeResponse(self.content, 200, {"Content-Length": str(len(self.content))})])
        self.assertEqual(self.path.read_bytes(), self.content)
        self.assertEqual(urls, [self.origin, self.mirror])

    def test_every_candidate_failing_reports_the_resource_not_one_url(self):
        with patch.object(deployment.urllib.request, "urlopen",
                          side_effect=urllib.error.URLError("502")):
            with self.assertRaisesRegex(ValueError, "所有来源"):
                deployment.download([self.origin, self.mirror], self.path,
                                    len(self.content), self.digest, retries=1)
        self.assertFalse(self.path.exists())

    def test_part_binding_records_the_whole_candidate_list(self):
        with patch.object(deployment.urllib.request, "urlopen", side_effect=urllib.error.URLError("502")):
            with self.assertRaises(ValueError):
                deployment.download([self.origin, self.mirror], self.path,
                                    len(self.content), self.digest, retries=1)
        state = read_json(self.path.with_name("model.bin.part.json"))
        self.assertEqual(state["urls"], [self.origin, self.mirror])
        self.assertEqual(state["sha256"], self.digest)

    def test_hugging_face_candidates_list_the_mirror_before_the_origin(self):
        self.assertEqual(deployment.hf_urls("Systran/faster-whisper-large-v3", "rev", "model.bin"),
                         ["https://hf-mirror.com/Systran/faster-whisper-large-v3/resolve/rev/model.bin",
                          "https://huggingface.co/Systran/faster-whisper-large-v3/resolve/rev/model.bin"])

    def test_single_url_callers_keep_working(self):
        payload = b"legacy-single-url-content"
        with patch.object(deployment.urllib.request, "urlopen",
                          return_value=FakeResponse(payload, 200, {"Content-Length": str(len(payload))})):
            deployment.download(self.origin, self.path, len(payload), hashlib.sha256(payload).hexdigest())
        self.assertEqual(self.path.read_bytes(), payload)

    def test_protocol_failure_keeps_resumable_bytes(self):
        part = self.path.with_name("model.bin.part")
        part.write_bytes(b"part-")
        sizes = []

        def responses(request, timeout=None):
            sizes.append(part.stat().st_size if part.exists() else 0)
            if len(sizes) == 1:
                return FakeResponse(b"", 206, {"Content-Range": "bytes 999-13/14"})
            return FakeResponse(self.content, 200, {"Content-Length": str(len(self.content))})

        with patch.object(deployment.urllib.request, "urlopen", side_effect=responses):
            deployment.download([self.origin, self.mirror], self.path,
                                len(self.content), self.digest, retries=1)
        self.assertEqual(sizes, [5, 5])
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_sha_mismatch_discards_bytes_before_the_next_candidate(self):
        part = self.path.with_name("model.bin.part")
        sizes = []

        def responses(request, timeout=None):
            sizes.append(part.stat().st_size if part.exists() else 0)
            if len(sizes) == 1:
                return FakeResponse(b"x" * len(self.content), 200, {"Content-Length": str(len(self.content))})
            return FakeResponse(self.content, 200, {"Content-Length": str(len(self.content))})

        with patch.object(deployment.urllib.request, "urlopen", side_effect=responses):
            deployment.download([self.origin, self.mirror], self.path,
                                len(self.content), self.digest, retries=1)
        self.assertEqual(sizes[1], 0)
        self.assertEqual(self.path.read_bytes(), self.content)

    def test_total_failure_cleans_a_zero_byte_part(self):
        with patch.object(deployment.urllib.request, "urlopen",
                          return_value=FakeResponse(b"", 200, {"Content-Length": str(len(self.content))})):
            with self.assertRaisesRegex(ValueError, "所有来源"):
                deployment.download([self.origin], self.path, len(self.content), self.digest, retries=1)
        self.assertFalse(self.path.with_name("model.bin.part").exists())
        self.assertFalse(self.path.with_name("model.bin.part.json").exists())

    def test_download_verified_logs_the_pinned_digest_without_rehashing(self):
        hashes = []
        real_hash = deployment.file_hash

        def counting(target):
            hashes.append(str(target))
            return real_hash(target)

        with patch.object(deployment.urllib.request, "urlopen",
                          return_value=FakeResponse(self.content, 200, {"Content-Length": str(len(self.content))})), \
             patch.object(deployment, "file_hash", side_effect=counting):
            deployment.download(self.origin, self.path, len(self.content), self.digest, retries=1)
        self.assertEqual(hashes, [str(self.path.with_name("model.bin.part"))])
        self.assertEqual(self.path.read_bytes(), self.content)


class ResumeIdentityTests(unittest.TestCase):
    """Order is not resume identity; a changed candidate SET is (design v2.1 §4).

    An 8.84 GB .part must survive a re-sort of the candidate list, because the byte
    identity and the source set are unchanged. Dropping a source is a release decision and
    still refuses to merge, but it must not destroy the bytes already taken either.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="resume_identity_")
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "model.bin"
        self.partial = self.path.with_name("model.bin.part")
        self.state = self.path.with_name("model.bin.part.json")
        self.content = b"0123456789"
        self.digest = hashlib.sha256(self.content).hexdigest()
        self.origin = "https://huggingface.co/test/resolve/pinned/model.bin"
        self.mirror = "https://hf-mirror.com/test/resolve/pinned/model.bin"

    def seed(self, urls):
        self.partial.write_bytes(b"0123")
        write_json(self.state, {"urls": urls, "size": len(self.content), "sha256": self.digest})

    def test_reordered_candidates_resume_the_partial(self):
        self.seed([self.origin, self.mirror])
        response = FakeResponse(b"456789", 206, {"Content-Range": "bytes 4-9/10", "Content-Length": "6"})
        served = []
        with patch.object(deployment.urllib.request, "urlopen", return_value=response) as opened:
            result = deployment.download([self.mirror, self.origin], self.path, len(self.content),
                                         self.digest, retries=1, on_origin=served.append)
        self.assertEqual(result, self.path)
        self.assertEqual(opened.call_args[0][0].get_header("Range"), "bytes=4-")
        self.assertEqual(self.path.read_bytes(), self.content)
        self.assertFalse(self.state.exists())
        self.assertEqual(served, [self.mirror])  # the manifest must credit the carrier

    def test_dropped_candidate_is_still_another_release_and_keeps_the_bytes(self):
        self.seed([self.origin])
        with patch.object(deployment.urllib.request, "urlopen") as opened:
            with self.assertRaisesRegex(ValueError, "另一发布修订"):
                deployment.download([self.origin, self.mirror], self.path, len(self.content), self.digest)
        opened.assert_not_called()
        self.assertEqual(self.partial.read_bytes(), b"0123")

    def test_unreadable_receipt_refuses_to_resume(self):
        self.seed([self.origin, self.mirror])
        self.state.write_text("{ truncated", encoding="utf-8")
        with patch.object(deployment.urllib.request, "urlopen") as opened:
            with self.assertRaisesRegex(ValueError, "另一发布修订"):
                deployment.download([self.origin, self.mirror], self.path, len(self.content), self.digest)
        opened.assert_not_called()
        self.assertEqual(self.partial.read_bytes(), b"0123")


class V5DeploymentTests(unittest.TestCase):
    def test_cached_download_requires_upstream_hash_and_size(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.bin"
            payload = b"verified-content"
            path.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            self.assertEqual(deployment.download("https://invalid.example/pinned", path, len(payload), digest), path)

    def test_complete_partial_is_verified_before_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weight.pth"
            payload = b"real-bytes-for-test-only"
            digest = hashlib.sha256(payload).hexdigest()
            path.with_name(path.name + ".part").write_bytes(payload)
            write_json(path.with_name(path.name + ".part.json"), {"urls": ["https://invalid.example/pinned"], "size": len(payload), "sha256": digest})
            deployment.download("https://invalid.example/pinned", path, len(payload), digest)
            self.assertEqual(path.read_bytes(), payload)
            self.assertFalse(path.with_name(path.name + ".part").exists())

    def test_corrupt_complete_partial_is_not_published(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weight.pth"
            payload = b"corrupt-bytes"
            path.with_name(path.name + ".part").write_bytes(payload)
            write_json(path.with_name(path.name + ".part.json"), {"urls": ["https://invalid.example/pinned"], "size": len(payload), "sha256": "0" * 64})
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                deployment.download("https://invalid.example/pinned", path, len(payload), "0" * 64)
            self.assertFalse(path.exists())

    def test_wrong_revision_does_not_resume(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "weight.pth"
            write_json(path.with_name(path.name + ".part.json"), {"url": "different-revision"})
            with self.assertRaisesRegex(ValueError, "另一发布修订"):
                deployment.download("https://invalid.example/pinned", path, 5, "0" * 64)

    def test_models_inventory_exact_release(self):
        self.assertEqual(sum(size for size, _ in deployment.MODEL_FILES.values()), 1590552824)
        self.assertEqual(set(deployment.MODEL_FILES), {"s2Gv5dev.pth", "s2Gv5turbo.pth", "vocoder.pth"})
        self.assertTrue(all(len(sha) == 64 for _, sha in deployment.MODEL_FILES.values()))

    def test_source_recheck_preserves_installed_runtime_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory)
            (app / "voicepack_backend").mkdir()
            stage = app / "tool/.v5-staging"
            stage.mkdir(parents=True)
            payload = b"unit-test source"
            sha = hashlib.sha256(payload).hexdigest()
            blob = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()
            write_json(stage / "source_tree.json", {"sha": deployment.COMMIT, "truncated": False,
                "tree": [{"type": "blob", "path": "README.md", "sha": blob}]})
            archive = stage / "source.zip"
            with zipfile.ZipFile(archive, "w") as bundle:
                bundle.writestr("GPT-SoVITS-%s/README.md" % deployment.COMMIT, payload)
            target = app / "tool/gsv/bundles" / deployment.BUNDLE_ID
            target.mkdir(parents=True)
            receipt = {"bundle_id": deployment.BUNDLE_ID, "commit": deployment.COMMIT,
                "source_fingerprint": object_hash({"README.md": sha}),
                "status": "runtime_installed", "runtime": {"python_version": "3.12.10"}}
            write_json(target / "component_manifest.json", receipt)
            with patch.object(deployment, "download", return_value=archive):
                deployment.source(app)
            saved = read_json(target / "component_manifest.json")
            self.assertEqual(saved["runtime"], receipt["runtime"])
            self.assertEqual(saved["status"], "runtime_installed")


class UrlWheelTests(unittest.TestCase):
    """Requirements written as direct URLs are installed from staged files, not refetched.

    pip embeds the URL inside the requirement, so it fetches it even when identical bytes are
    already installed or cached. On a network that cannot reach huggingface.co the whole V5
    dependency step then failed on those two lines alone, which is what this split removes.
    """

    NAME = "example_pkg-1.0-cp312-cp312-win_amd64.whl"
    PAYLOAD = b"pinned wheel bytes"

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="url_wheel_")
        self.addCleanup(temporary.cleanup)
        self.app = Path(temporary.name)
        self.requirements = self.app / "v5_requirements.txt"
        self.table = {self.NAME: {"size": len(self.PAYLOAD),
                                  "sha256": hashlib.sha256(self.PAYLOAD).hexdigest(),
                                  "relative": "wheels/cu128/" + self.NAME}}

    def write_requirements(self):
        self.requirements.write_text(
            "numpy==1.26.4\nexample-pkg @ https://huggingface.co/test/resolve/pinned/wheels/cu128/%s\n"
            % self.NAME, encoding="utf-8")

    def stage(self, payload):
        staging = self.app / deployment.WHEEL_STAGING
        staging.mkdir(parents=True, exist_ok=True)
        (staging / self.NAME).write_bytes(payload)

    def refetch(self, urls, target, *args, **kwargs):
        Path(target).write_bytes(self.PAYLOAD)
        return Path(target)

    def test_staged_wheel_is_reused_and_never_refetched(self):
        self.stage(self.PAYLOAD)
        self.write_requirements()
        with patch.object(deployment, "URL_WHEELS", self.table), \
                patch.object(deployment, "download") as fetched:
            wheels, filtered = deployment.stage_url_wheels(self.app, self.requirements)
        fetched.assert_not_called()
        self.assertEqual([wheel.name for wheel in wheels], [self.NAME])
        self.assertEqual(filtered.read_text(encoding="utf-8").splitlines(), ["numpy==1.26.4"])

    def test_missing_staged_wheel_goes_through_the_candidate_list(self):
        self.write_requirements()
        with patch.object(deployment, "URL_WHEELS", self.table), \
                patch.object(deployment, "download", side_effect=self.refetch) as fetched:
            wheels, _filtered = deployment.stage_url_wheels(self.app, self.requirements)
        urls = fetched.call_args[0][0]
        self.assertEqual(len(urls), 2)
        self.assertIn("hf-mirror.com", urls[0])  # measured faster, so it is tried first
        self.assertIn("huggingface.co", urls[1])
        self.assertEqual(wheels[0].read_bytes(), self.PAYLOAD)

    def test_a_staged_file_of_the_wrong_size_is_refetched(self):
        self.stage(b"truncated")
        self.write_requirements()
        with patch.object(deployment, "URL_WHEELS", self.table), \
                patch.object(deployment, "download", side_effect=self.refetch) as fetched:
            deployment.stage_url_wheels(self.app, self.requirements)
        fetched.assert_called_once()

    def test_unregistered_url_requirement_is_refused(self):
        self.requirements.write_text("numpy==1.26.4\nevil @ https://example.invalid/evil.whl\n",
                                     encoding="utf-8")
        with patch.object(deployment, "URL_WHEELS", self.table):
            with self.assertRaisesRegex(ValueError, "未登记的URL依赖"):
                deployment.stage_url_wheels(self.app, self.requirements)


class TorchWheelTests(unittest.TestCase):
    """The torch pair is staged as pinned local wheels; pip only picks them up from disk.

    pip cannot resume a byte transfer, so the stall that ended the 2026-10-12 install (on the
    torch metadata request, after pip's own five retries) would have cost the whole 3.05 GiB
    wheel body too. Staging through download() gives those bytes the same .part continuation
    every other asset already has, while the cu128 index stays in play so the dependency set
    pip resolves is the one this project was tested against.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="torch_wheel_")
        self.addCleanup(temporary.cleanup)
        self.app = Path(temporary.name)
        self.payload = b"torch-wheel-bytes" * 2
        self.digest = hashlib.sha256(self.payload).hexdigest()
        self.name = deployment.torch_wheel_name("torch")
        self.table = {self.name: {"size": len(self.payload), "sha256": self.digest,
                                  "urls": ["https://download-r2.pytorch.org/whl/cu128/"
                                           + self.name.replace("+", "%2B")]}}

    def stage(self, payload):
        staging = self.app / deployment.WHEEL_STAGING
        staging.mkdir(parents=True, exist_ok=True)
        (staging / self.name).write_bytes(payload)
        return staging / self.name

    def test_the_pinned_pair_comes_from_one_version_and_build(self):
        self.assertEqual(set(deployment.TORCH_WHEELS),
                         {deployment.torch_wheel_name("torch"), deployment.torch_wheel_name("torchaudio")})
        for name, entry in deployment.TORCH_WHEELS.items():
            self.assertIn("%s+%s" % (deployment.TORCH_VERSION, deployment.TORCH_BUILD), name)
            self.assertIsInstance(entry["size"], int)
            self.assertGreater(entry["size"], 0)
            self.assertRegex(entry["sha256"], r"\A[0-9a-f]{64}\Z")
            self.assertTrue(entry["urls"])
            for url in entry["urls"]:
                self.assertTrue(url.endswith(name.replace("+", "%2B")), url)

    def test_an_already_staged_pair_transfers_nothing(self):
        self.stage(self.payload)
        fetched = Mock(side_effect=AssertionError("a staged wheel must not be fetched again"))
        with patch.object(deployment, "TORCH_WHEELS", self.table):
            wheels = deployment.stage_torch_wheels(self.app, fetched)
        self.assertEqual([wheel.name for wheel in wheels], [self.name])

    def test_a_partial_transfer_continues_from_its_offset(self):
        target = self.stage(b"")
        target.unlink()
        staging = self.app / deployment.WHEEL_STAGING
        partial = staging / (self.name + ".part")
        partial.write_bytes(self.payload[:4])
        write_json(partial.with_name(self.name + ".part.json"),
                   {"urls": self.table[self.name]["urls"], "size": len(self.payload), "sha256": self.digest})
        asked = []

        def respond(request, timeout=None):
            asked.append(request.headers.get("Range"))
            return FakeResponse(self.payload[4:], 206,
                                {"Content-Range": "bytes 4-%d/%d" % (len(self.payload) - 1, len(self.payload))})

        with patch.object(deployment, "TORCH_WHEELS", self.table), \
                patch.object(deployment.urllib.request, "urlopen", side_effect=respond):
            deployment.stage_torch_wheels(self.app)
        self.assertEqual(asked, ["bytes=4-"])
        self.assertEqual((staging / self.name).read_bytes(), self.payload)
        self.assertFalse(partial.exists())
        self.assertFalse(partial.with_name(self.name + ".part.json").exists())

    def test_a_staged_copy_of_the_wrong_bytes_is_refetched_before_install(self):
        self.stage(b"wrong" * (len(self.payload) // 5))
        fetched = Mock(side_effect=lambda urls, target, size, sha256: Path(target).write_bytes(self.payload))
        with patch.object(deployment, "TORCH_WHEELS", self.table):
            wheels = deployment.stage_torch_wheels(self.app, fetched)
        fetched.assert_called_once()
        self.assertEqual(wheels[0].read_bytes(), self.payload)

    def test_pip_installs_the_staged_files_and_keeps_the_index(self):
        wheels = [self.app / self.name, self.app / deployment.torch_wheel_name("torchaudio")]
        with patch.object(deployment, "run_with_retry") as runner:
            deployment.install_torch(self.app, Path("python.exe"), wheels, ["--cert", "roots.pem"], env={})
        argv = [str(part) for part in runner.call_args[0][0]]
        self.assertEqual(argv[argv.index("--index-url") + 1], deployment.TORCH_INDEX_URL)
        for wheel in wheels:
            self.assertIn(str(wheel), argv)
        self.assertNotIn("torch==%s+%s" % (deployment.TORCH_VERSION, deployment.TORCH_BUILD), argv)
        for forbidden in ("--no-index", "--no-deps"):
            self.assertNotIn(forbidden, argv)


class NetworkRetryTests(unittest.TestCase):
    """A network step reruns on its own failure; an exhausted step names itself.

    Both real installs stopped on one transient failure at exactly these call sites (the
    GitHub tree fetch, the get-pip bootstrap, the two pip installs), so the wiring is tested
    through the production functions and not only through the helper. Nothing here touches
    the network: the transport is always the patched one and the backoff pauses are asserted
    instead of slept through.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="net_retry_")
        self.addCleanup(temporary.cleanup)
        self.app = Path(temporary.name)
        self.transcript = io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(self.transcript))
        self.sleeps = stack.enter_context(patch.object(deployment.time, "sleep"))

    def events(self, phase):
        printed = (json.loads(line) for line in self.transcript.getvalue().splitlines() if line.strip())
        return [event for event in printed if event["phase"] == phase]

    @staticmethod
    def answer(command, returncode, stdout=""):
        return subprocess.CompletedProcess(command, returncode, stdout=stdout, stderr="")

    def test_a_step_that_fails_twice_then_succeeds_reports_two_retry_events(self):
        command = ["python.exe", "-m", "pip", "install", "torch"]
        with patch.object(deployment.subprocess, "run",
                          side_effect=[self.answer(command, 1), self.answer(command, 1),
                                       self.answer(command, 0)]) as run:
            result = deployment.run_with_retry(command, label="pip torch cu128")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(run.call_count, 3)
        retry_events = self.events("net_retry")
        self.assertEqual([event["attempt"] for event in retry_events], [1, 2])
        self.assertEqual([event["label"] for event in retry_events], ["pip torch cu128"] * 2)
        # The step's progress has to stay live for the installer log, so nothing is captured.
        for call in run.call_args_list:
            self.assertEqual(call.kwargs, {"env": None, "check": False})
        self.assertEqual([call.args for call in self.sleeps.call_args_list], [(5,), (20,)])

    def test_exhausted_attempts_raise_a_transient_network_error_that_names_the_step(self):
        command = ["python.exe", "-m", "pip", "install", "torch"]
        with patch.object(deployment.subprocess, "run",
                          side_effect=[self.answer(command, 1) for _ in range(3)]):
            with self.assertRaises(deployment.TransientNetworkError) as caught:
                deployment.run_with_retry(command, label="pip torch cu128")
        self.assertIn("重试", str(caught.exception))
        self.assertIn("pip torch cu128", str(caught.exception))
        self.assertIsInstance(caught.exception.__cause__, subprocess.CalledProcessError)
        self.assertEqual(len(self.events("net_retry")), 3)  # the last failure is reported too

    def test_fetch_json_reruns_the_transport_and_returns_the_body(self):
        payload = b'{"sha": "pinned-commit", "truncated": false}'
        with patch.object(deployment.urllib.request, "urlopen",
                          side_effect=[urllib.error.URLError("name or service not known"),
                                       urllib.error.URLError("connection reset"),
                                       FakeResponse(payload)]) as opened:
            value = deployment.fetch_json("https://api.github.com/repos/RVC-Boss/GPT-SoVITS")
        self.assertEqual(value, {"sha": "pinned-commit", "truncated": False})
        self.assertEqual(opened.call_count, 3)
        self.assertEqual([call.kwargs["timeout"] for call in opened.call_args_list], [20, 20, 20])
        retry_events = self.events("net_retry")
        self.assertEqual([event["label"] for event in retry_events], ["fetch_json", "fetch_json"])
        self.assertEqual([call.args for call in self.sleeps.call_args_list], [(5,), (20,)])

    def test_runtime_retries_the_get_pip_bootstrap_as_a_whole_script(self):
        runtime = self.app / "tool/gsv/bundles" / deployment.BUNDLE_ID / "runtime"
        runtime.mkdir(parents=True)
        (runtime / "python.exe").write_bytes(b"interpreter")
        network = []

        def run(command, **kwargs):
            argv = [str(part) for part in command]
            if kwargs.get("capture_output"):  # the two local probes are not network steps
                if "--version" in argv:
                    return self.answer(argv, 1)
                return self.answer(argv, 0, stdout="3.12.10 (default, Sep  7 2025)")
            network.append((argv, kwargs))
            return self.answer(argv, 0 if len(network) >= 3 else 1)

        with patch.object(deployment, "download", return_value=runtime / "get-pip.py"), \
                patch.object(deployment.subprocess, "run", side_effect=run):
            deployment.runtime(self.app)
        self.assertEqual(len(network), 3)
        self.assertTrue(network[0][0][-2].endswith("get-pip.py"))
        self.assertNotIn("--retries", network[0][0])  # a script, not pip: nothing to pass through
        self.assertEqual(len(self.events("net_retry")), 2)

    def test_dependency_pip_steps_carry_their_own_network_timeouts(self):
        bundle = self.app / "tool/gsv/bundles" / deployment.BUNDLE_ID
        (bundle / "resources").mkdir(parents=True)
        (self.app / "verification").mkdir()
        (self.app / "tool/.v5-staging").mkdir(parents=True)
        (self.app / "tool/.v5-staging/python-3.12.10-embed-amd64.zip").write_bytes(b"archive")
        (bundle / "resources/language_resources_manifest.json").write_text("{}", encoding="utf-8")
        write_json(bundle / "component_manifest.json", {"bundle_id": deployment.BUNDLE_ID})
        certificate = self.app / "verification/install/windows-roots.pem"
        certificate.parent.mkdir(parents=True)
        certificate.write_text("-----BEGIN CERTIFICATE-----\n-----END CERTIFICATE-----\n", encoding="utf-8")
        captured = []
        torch_wheels = [self.app / deployment.WHEEL_STAGING / deployment.torch_wheel_name("torch"),
                        self.app / deployment.WHEEL_STAGING / deployment.torch_wheel_name("torchaudio")]

        def run(command, **kwargs):
            argv = [str(part) for part in command]
            captured.append((argv, kwargs))
            return self.answer(argv, 0, stdout="numpy==1.26.4\n")

        with patch.object(deployment, "runtime"), \
                patch.object(language, "deploy_language_resources"), \
                patch.object(deployment, "stage_url_wheels",
                             return_value=([], self.app / "v5_requirements_local.txt")), \
                patch.object(deployment, "stage_torch_wheels", return_value=torch_wheels) as staged, \
                patch.object(deployment, "system_root_certificate", return_value=certificate), \
                patch.object(deployment.subprocess, "run", side_effect=run):
            deployment.dependencies(self.app)
        installs = [argv for argv, _kwargs in captured if "install" in argv]
        self.assertEqual(len(installs), 2)
        for argv in installs:
            self.assertEqual(argv[argv.index("--timeout") + 1], "60")
            self.assertEqual(argv[argv.index("--retries") + 1], "5")
            self.assertEqual(argv[argv.index("--cert") + 1], str(certificate))
        # torch's bytes are staged (resumable) before pip is called, and pip installs those files:
        # the requirement spelling that made pip fetch a 3 GB wheel with no resume is gone.
        staged.assert_called_once_with(self.app)
        torch_step, requirements_step = installs
        for wheel in torch_wheels:
            self.assertIn(str(wheel), torch_step)
        self.assertEqual(torch_step[torch_step.index("--index-url") + 1], deployment.TORCH_INDEX_URL)
        self.assertNotIn("torch==%s+%s" % (deployment.TORCH_VERSION, deployment.TORCH_BUILD), torch_step)
        self.assertNotIn("--no-index", torch_step)
        self.assertNotIn("--no-deps", torch_step)
        self.assertIn("-r", requirements_step)
        # freeze and pip check read only the finished environment: one call each, no retry flags.
        self.assertEqual(len(captured), 4)
        for argv, kwargs in captured[2:]:
            self.assertNotIn("--retries", argv)
            self.assertTrue(kwargs.get("capture_output"))
        for _argv, kwargs in captured[:2]:
            self.assertIn("PIP_CACHE_DIR", kwargs["env"])  # env still reaches the retried steps
        self.assertEqual(self.events("net_retry"), [])
        self.sleeps.assert_not_called()

    def test_an_empty_root_export_stops_instead_of_dropping_the_cert_option(self):
        # A silent "--cert" removal here means pip falls back to certifi and fails behind a proxy
        # root; install.ps1 already exits 3 on the same condition, so this side has to stop too.
        bundle = self.app / "tool/gsv/bundles" / deployment.BUNDLE_ID
        (bundle / "resources").mkdir(parents=True)
        (self.app / "verification").mkdir()
        (bundle / "resources/language_resources_manifest.json").write_text("{}", encoding="utf-8")
        with patch.object(deployment, "runtime"), \
                patch.object(language, "deploy_language_resources"), \
                patch.object(deployment, "stage_url_wheels",
                             return_value=([], self.app / "v5_requirements_local.txt")), \
                patch.object(deployment, "system_root_certificate", return_value=None), \
                patch.object(deployment.subprocess, "run") as run:
            with self.assertRaises(deployment.RootCertificateUnavailable) as caught:
                deployment.dependencies(self.app)
        run.assert_not_called()
        message = str(caught.exception)
        self.assertIn("根证书导出为空", message)
        self.assertIn("--cert", message)
        self.assertIn("certifi", message)

    def test_the_root_certificate_is_the_shared_exporter(self):
        with patch.object(deployment.windows_certificates, "ensure", return_value=None) as exported:
            self.assertIsNone(deployment.system_root_certificate(self.app))
        exported.assert_called_once_with(self.app)
        path = self.app / "verification/install/windows-roots.pem"
        with patch.object(deployment.windows_certificates, "ensure", return_value=path) as exported:
            self.assertEqual(deployment.system_root_certificate(self.app), path)
        self.assertEqual(exported.call_args.args, (self.app,))

    def test_a_broken_body_is_never_retried_or_wrapped(self):
        # A 200 whose body is an HTML error page is a wrong answer, not a stalled socket: the
        # JSONDecodeError (a ValueError) has to reach the installer as itself.
        with patch.object(deployment.urllib.request, "urlopen",
                          return_value=FakeResponse(b"<!doctype html><title>gate</title>")) as opened:
            with self.assertRaises(json.JSONDecodeError):
                deployment.fetch_json("https://api.github.com/repos/RVC-Boss/GPT-SoVITS")
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(self.events("net_retry"), [])
        self.sleeps.assert_not_called()

    def test_a_programming_error_propagates_instead_of_being_retried_as_network(self):
        for error in (ValueError("bad body"), KeyError("sha"), TypeError("not a dict"),
                      AttributeError("load")):
            with self.subTest(type(error).__name__):
                calls = []

                def action():
                    calls.append(1)
                    raise error

                with self.assertRaises(type(error)) as caught:
                    deployment.retry(action, label="sub")
                self.assertIs(caught.exception, error)
                self.assertEqual(len(calls), 1)
        self.assertEqual(self.events("net_retry"), [])
        self.sleeps.assert_not_called()

    def test_a_deterministic_http_status_is_passed_through_without_waiting(self):
        for code in deployment.DETERMINISTIC_HTTP_STATUS:
            with self.subTest(code):
                error = urllib.error.HTTPError("https://api.github.com/x", code, "nope", {}, None)
                with patch.object(deployment.urllib.request, "urlopen", side_effect=error) as opened:
                    with self.assertRaises(urllib.error.HTTPError) as caught:
                        deployment.fetch_json("https://api.github.com/x")
                self.assertIs(caught.exception, error)
                self.assertEqual(opened.call_count, 1)
        self.assertEqual(self.events("net_retry"), [])
        self.sleeps.assert_not_called()

    def test_a_server_side_http_status_is_still_retried(self):
        error = urllib.error.HTTPError("https://api.github.com/x", 503, "unavailable", {}, None)
        with patch.object(deployment.urllib.request, "urlopen", side_effect=error) as opened:
            with self.assertRaises(deployment.TransientNetworkError):
                deployment.fetch_json("https://api.github.com/x")
        self.assertEqual(opened.call_count, 3)
        self.assertEqual(len(self.events("net_retry")), 3)

    def test_the_retryable_set_is_transport_shaped(self):
        self.assertTrue(deployment.is_transient(urllib.error.URLError("reset")))
        self.assertTrue(deployment.is_transient(OSError("socket")))
        self.assertTrue(deployment.is_transient(subprocess.CalledProcessError(1, ["pip"])))
        self.assertFalse(deployment.is_transient(json.JSONDecodeError("x", "<html>", 0)))
        self.assertFalse(deployment.is_transient(ValueError("pinned bytes wrong")))
        self.assertFalse(deployment.is_transient(urllib.error.HTTPError("u", 404, "gone", {}, None)))
        self.assertTrue(deployment.is_transient(urllib.error.HTTPError("u", 502, "bad gateway", {}, None)))


if __name__ == "__main__":
    unittest.main()
