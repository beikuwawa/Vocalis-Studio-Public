import hashlib
import http.client
import io
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import deploy_ffmpeg as deployment
from voicepack_backend.storage import write_json
from voicepack_backend.tool_paths import ToolPaths


class Response(io.BytesIO):
    def __init__(self, content, status=200, headers=None):
        super().__init__(content)
        self.status = status
        self.headers = headers or {"Content-Length": str(len(content))}


def zip_bytes():
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("ffmpeg-9.0.2-essentials_build/bin/ffmpeg.exe", b"test-only executable bytes")
        archive.writestr("ffmpeg-9.0.2-essentials_build/bin/ffprobe.exe", b"test-only probe bytes")
        archive.writestr("ffmpeg-9.0.2-essentials_build/LICENSE", b"test-only license")
        archive.writestr("ffmpeg-9.0.2-essentials_build/README.txt", b"test-only readme")
    return output.getvalue()


class ExportFFmpegDeploymentTests(unittest.TestCase):
    def test_closed_pinned_cache_does_not_download(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            payload = zip_bytes()
            path.write_bytes(payload)
            def opener(*args, **kwargs):
                self.fail("cached verified archive should not need network")
            self.assertEqual(deployment.download_archive(path, sha256=hashlib.sha256(payload).hexdigest(), opener=opener), path)

    def test_range_resume_with_matching_revision(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            payload = zip_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            offset = 100
            path.with_name(path.name + ".part").write_bytes(payload[:offset])
            write_json(path.with_name(path.name + ".part.json"), {"url": "https://example.test/pinned.zip", "sha256": digest})
            def opener(request, timeout):
                self.assertEqual(request.get_header("Range"), "bytes=100-")
                return Response(payload[offset:], 206, {"Content-Range": "bytes 100-%d/%d" % (len(payload) - 1, len(payload))})
            deployment.download_archive(path, url="https://example.test/pinned.zip", sha256=digest, opener=opener)
            self.assertEqual(path.read_bytes(), payload)

    def test_ignored_range_restarts_unpublished_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            payload = zip_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            path.with_name(path.name + ".part").write_bytes(payload[:100])
            write_json(path.with_name(path.name + ".part.json"), {"url": deployment.ARCHIVE_URL, "sha256": digest})
            deployment.download_archive(path, sha256=digest, opener=lambda *args, **kwargs: Response(payload))
            self.assertEqual(path.read_bytes(), payload)

    def test_wrong_range_is_not_appended(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            partial = path.with_name(path.name + ".part")
            partial.write_bytes(b"prior")
            write_json(path.with_name(path.name + ".part.json"), {"url": deployment.ARCHIVE_URL, "sha256": "0" * 64})
            with self.assertRaisesRegex(ValueError, "范围不匹配"):
                deployment.download_archive(path, sha256="0" * 64,
                    opener=lambda *args, **kwargs: Response(b"bad", 206, {"Content-Range": "bytes 0-2/3"}))
            self.assertEqual(partial.read_bytes(), b"prior")
            self.assertFalse(path.exists())

    def test_checksum_mismatch_never_publishes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                deployment.download_archive(path, sha256="0" * 64, opener=lambda *args, **kwargs: Response(b"error web page"))
            self.assertFalse(path.exists())
            self.assertTrue(path.with_name(path.name + ".part").exists())

    def test_incomplete_download_keeps_resume_state(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            with self.assertRaisesRegex(ValueError, "下载不完整"):
                deployment.download_archive(path, opener=lambda *args, **kwargs: Response(b"a", headers={"Content-Length": "10"}))
            self.assertFalse(path.exists())
            self.assertEqual(path.with_name(path.name + ".part").read_bytes(), b"a")

    def test_unknown_partial_and_wrong_identity_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            path.with_name(path.name + ".part").write_bytes(b"unknown")
            with self.assertRaisesRegex(ValueError, "没有来源记录"):
                deployment.download_archive(path)
            write_json(path.with_name(path.name + ".part.json"), {"url": "different-release", "sha256": "0" * 64})
            with self.assertRaisesRegex(ValueError, "另一发布修订"):
                deployment.download_archive(path)

    def test_wrong_bytes_from_the_first_candidate_fall_through_to_the_next(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            payload = zip_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            first, second = deployment.ARCHIVE_URLS
            asked, served = [], []
            def opener(request, timeout):
                asked.append(request.full_url)
                # Same length as the pinned archive but different bytes: only the digest can tell.
                return Response(payload[:-1] + b"x" if request.full_url == first else payload)
            returned = deployment.download_archive(path, sha256=digest, opener=opener, on_origin=served.append)
            self.assertEqual(returned, path)
            self.assertEqual(path.read_bytes(), payload)
            self.assertEqual(asked, [first, second])
            self.assertEqual(served, [second])
            self.assertFalse(path.with_name(path.name + ".part").exists())

    def test_every_candidate_serving_wrong_bytes_leaves_an_emptied_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            payload = zip_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            asked = []
            def opener(request, timeout):
                asked.append(request.full_url)
                return Response(payload[:-1] + b"x")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                deployment.download_archive(path, sha256=digest, opener=opener)
            self.assertEqual(asked, list(deployment.ARCHIVE_URLS))
            partial = path.with_name(path.name + ".part")
            self.assertTrue(partial.exists())
            self.assertEqual(partial.stat().st_size, 0)  # Emptied, never unlinked.
            self.assertFalse(path.exists())

    def test_full_length_bad_partial_is_emptied_instead_of_resumed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            partial = path.with_name(path.name + ".part")
            payload = zip_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            partial.write_bytes(payload[:-1] + b"x")
            write_json(path.with_name(path.name + ".part.json"),
                       {"url": deployment.ARCHIVE_URL, "sha256": digest, "total_bytes": len(payload)})
            asked = []
            def opener(request, timeout):
                asked.append(request)
                # The proven-full wrong file was emptied in place: the receipt-bound staging slot
                # itself stays, so a later run never finds a missing slot or an orphan receipt.
                self.assertTrue(partial.exists())
                self.assertEqual(partial.stat().st_size, 0)
                return Response(payload)
            deployment.download_archive(path, sha256=digest, opener=opener)
            # A proven-complete wrong file must not earn a Range that only returns a 416 each rerun.
            self.assertTrue(asked)
            for request in asked:
                self.assertIsNone(request.get_header("Range"))
            self.assertEqual(path.read_bytes(), payload)
            self.assertFalse(partial.exists())
            self.assertFalse(path.with_name(path.name + ".part.json").exists())

    def test_full_length_bad_partial_without_a_recorded_total_stops_asking_ranges(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            partial = path.with_name(path.name + ".part")
            receipt = path.with_name(path.name + ".part.json")
            payload = zip_bytes()
            digest = hashlib.sha256(payload).hexdigest()
            partial.write_bytes(payload[:-1] + b"x")
            write_json(receipt, {"url": deployment.ARCHIVE_URL, "sha256": digest})  # no total_bytes
            asked = []
            def opener(request, timeout):
                asked.append(request)
                if request.get_header("Range") is not None:
                    # The lying proxy of the blocker: it claims Range support and answers a probe at
                    # or past the real length with 416, on every candidate and every run.
                    raise urllib.error.HTTPError(request.full_url, 416, "Range Not Satisfiable",
                                                 http.client.HTTPMessage(), None)
                return Response(payload)
            returned = deployment.download_archive(path, sha256=digest, opener=opener)
            self.assertEqual(returned, path)
            self.assertEqual(path.read_bytes(), payload)
            # At most the one unavoidable probe carries a Range; once the 416 has emptied the slot,
            # no later candidate guesses a range again and the release publishes in this run.
            ranges = [request for request in asked if request.get_header("Range") is not None]
            self.assertLessEqual(len(ranges), 1)
            self.assertIsNone(asked[-1].get_header("Range"))
            self.assertFalse(receipt.exists())

    def test_response_beyond_its_declared_size_is_rejected_without_empting_the_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            payload = zip_bytes()
            declared = len(payload) - 64
            def opener(request, timeout):
                # Content-Length lies low, as a proxy or CDN re-framing can do, and the body runs past it.
                return Response(payload[:-1] + b"x", headers={"Content-Length": str(declared)})
            with self.assertRaisesRegex(ValueError, "超出声明大小"):
                deployment.download_archive(path, sha256=hashlib.sha256(payload).hexdigest(), opener=opener)
            partial = path.with_name(path.name + ".part")
            self.assertFalse(path.exists())
            self.assertTrue(partial.exists())
            # The overflow failure keeps its bytes like the incomplete one does; only bytes proven
            # wrong against the pinned digest may be emptied.
            self.assertGreater(partial.stat().st_size, declared)

    def test_successful_publish_removes_the_resume_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "component.zip"
            payload = zip_bytes()
            deployment.download_archive(path, sha256=hashlib.sha256(payload).hexdigest(),
                                        opener=lambda *args, **kwargs: Response(payload))
            self.assertTrue(path.is_file())
            self.assertFalse(path.with_name(path.name + ".part.json").exists())

    def test_damaged_receipt_is_refused_as_another_release(self):
        for content in ("{not json at all", "[1, 2]"):
            with self.subTest(content=content), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "component.zip"
                partial = path.with_name(path.name + ".part")
                partial.write_bytes(b"staged bytes")
                path.with_name(path.name + ".part.json").write_text(content, encoding="utf-8")
                def opener(*args, **kwargs):
                    self.fail("an unreadable receipt must not resume staged bytes")
                with self.assertRaisesRegex(ValueError, "另一发布修订"):
                    deployment.download_archive(path, opener=opener)
                self.assertEqual(partial.read_bytes(), b"staged bytes")
                self.assertFalse(path.exists())

    def test_manifest_records_the_candidate_that_carried_the_bytes(self):
        for served_origin, expected in ((deployment.ARCHIVE_URLS[1], deployment.ARCHIVE_URLS[1]),
                                        (None, deployment.ARCHIVE_URL)):
            with self.subTest(origin=served_origin), tempfile.TemporaryDirectory() as directory:
                manifest = self.deploy_with_download(Path(directory), served_origin)
                self.assertEqual(manifest["archive_url"], expected)
                self.assertEqual(manifest["archive_sha256"], deployment.ARCHIVE_SHA256)

    def deploy_with_download(self, root, served_origin):
        """Publish one deployment whose transport is faked at the download boundary.

        The pinned digest cannot be met by test bytes, so download_archive itself is replaced by a
        stub that only reports which candidate carried the archive. That is the seam the manifest
        reads, and it keeps the case free of network, FFmpeg and extraction.
        """
        def fake_download(destination, **kwargs):
            destination = Path(destination)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(zip_bytes())
            if served_origin:
                kwargs["on_origin"](served_origin)
            return destination
        files = {"ffmpeg.exe": {"size_bytes": 8, "sha256": "0" * 64, "archive_member": "bin/ffmpeg.exe"}}
        with patch.object(deployment, "download_archive", side_effect=fake_download), \
                patch.object(deployment, "_extract_selected", return_value=files), \
                patch.object(deployment, "verify_capabilities", return_value={"ffmpeg_version": "test"}):
            return deployment._deploy_unlocked(root)

    def test_zip_excludes_unused_ffplay_and_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive = root / "component.zip"
            archive.write_bytes(zip_bytes())
            payload = root / "payload"
            payload.mkdir()
            files = deployment._extract_selected(archive, payload)
            self.assertEqual(set(files), {"ffmpeg.exe", "ffprobe.exe", "LICENSE.txt", "README.txt"})
            with zipfile.ZipFile(archive, "a") as bundle:
                bundle.writestr("../ffmpeg.exe", b"bad")
            with self.assertRaisesRegex(ValueError, "越界"):
                deployment._extract_selected(archive, payload)

    def test_capabilities_fail_on_wrong_binary_or_missing_filters(self):
        with patch.object(deployment, "_run", return_value="ffmpeg version 4.3.2\n"):
            with self.assertRaisesRegex(ValueError, "版本不是固定"):
                deployment.verify_capabilities("unused")
        responses = ["ffmpeg version 9.0.2\n", "ffprobe version 9.0.2\n", "loudnorm\n"]
        with patch.object(deployment, "_run", side_effect=responses):
            with self.assertRaisesRegex(ValueError, "缺少导出滤镜"):
                deployment.verify_capabilities("unused")

    def test_export_paths_are_independent_of_gsv(self):
        paths = ToolPaths("D:/路径 空格/Studio")
        self.assertEqual(paths.export_ffmpeg, paths.tool_dir / "ffmpeg/ffmpeg.exe")
        self.assertEqual(paths.export_ffprobe, paths.tool_dir / "ffmpeg/ffprobe.exe")
        self.assertNotEqual(paths.export_ffmpeg, paths.ffmpeg)


if __name__ == "__main__":
    unittest.main()
