"""这些字面值是已核实的发布身份；改动等于换发布，必须同时更新来源与实测记录。

钉死的是"内容身份"（大小、SHA-256、Git blob、上游修订），不是可读文案。
版本字符串、候选镜像的顺序与成员集属于发布运营，钉死会让本文件常红，
所以那里只断言一致性关系。

纯常量断言：零夹具、零网络、无 skip。
"""
import unittest
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]

import voicepack_backend.deploy_ffmpeg as ffmpeg
import voicepack_backend.deployment as legacy
import voicepack_backend.language_resources as resources
import voicepack_backend.setup_install as setup
import voicepack_backend.v5_deployment as v5dep
import voicepack_backend.v5_language_deployment as language


class PinnedReleaseIdentityTests(unittest.TestCase):
    """Each literal below was verified against the upstream release it names."""

    def test_legacy_archive_and_embedded_python_are_the_pinned_release(self):
        # GPT-SoVITS-v2pro-20250604-nvidia50.7z as published by lj1995's window package.
        self.assertEqual(setup.LEGACY_SIZE, 8835144925)
        self.assertEqual(
            setup.LEGACY_SHA,
            "97b4edcd451c42357db7e26e6c1c877ca5d85144fe97beaff6d7005d35bee008")
        # CPython's own embeddable archive, digested from the publisher's SPDX SBOM.
        self.assertEqual(
            setup.V5_PYTHON_URL,
            "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip")
        self.assertEqual(setup.V5_PYTHON_SIZE, 11133606)
        self.assertEqual(
            setup.V5_PYTHON_SHA,
            "4acbed6dd1c744b0376e3b1cf57ce906f9dc9e95e68824584c8099a63025a3c3")

    def test_v5_wheel_source_and_revisions_are_pinned(self):
        self.assertEqual(v5dep.WHEEL_REPOSITORY, "lj1995/GPT-SoVITS-windows-package")
        self.assertEqual(v5dep.WHEEL_REVISION, "f4121685cb6ba616d618607ddaf940d233e79953")

    def test_v5_url_wheels_carry_their_pinned_bytes(self):
        # v5_requirements.txt names these two wheels by URL; the installer pins the bytes
        # behind them, so a changed entry here means a different wheel was shipped.
        self.assertEqual(
            v5dep.URL_WHEELS,
            {
                "jieba_fast-0.53-cp312-cp312-win_amd64.whl": {
                    "size": 7630585,
                    "sha256": "d59bc49c0bf1be2f20d0066ffa53e18bccba39f310bde7e470564d0165dc250b",
                    "relative": "wheels/cu128/jieba_fast-0.53-cp312-cp312-win_amd64.whl",
                },
                "pyopenjtalk-0.4.1-cp312-cp312-win_amd64.whl": {
                    "size": 1057544,
                    "sha256": "54199f8427ad91528e3adb03d3910ad79af109420cac819548b16592ce3960f0",
                    "relative": "wheels/cu128/pyopenjtalk-0.4.1-cp312-cp312-win_amd64.whl",
                },
            })

    def test_v5_torch_pair_is_pinned_by_size_and_digest(self):
        # The installer stages these two wheels itself because pip cannot resume a byte transfer,
        # so these are the bytes a fresh machine will be held to. Both digests were read from the
        # "#sha256=" anchors of the official cu128 index on 2026-10-13, not measured from files
        # this machine happened to receive.
        self.assertEqual(
            v5dep.TORCH_WHEELS,
            {
                "torch-2.7.1+cu128-cp312-cp312-win_amd64.whl": {
                    "size": 3273024349,
                    "sha256": "2bb8c05d48ba815b316879a18195d53a6472a03e297d971e916753f8e1053d30",
                    "urls": [
                        "https://download-r2.pytorch.org/whl/cu128/torch-2.7.1%2Bcu128-cp312-cp312-win_amd64.whl",
                        "https://download.pytorch.org/whl/cu128/torch-2.7.1%2Bcu128-cp312-cp312-win_amd64.whl",
                    ],
                },
                "torchaudio-2.7.1+cu128-cp312-cp312-win_amd64.whl": {
                    "size": 4655660,
                    "sha256": "4586e3106701b06a4f9377f5c1da9e1d8555e16bd58fd7d810aa3f6cf50bd713",
                    "urls": [
                        "https://download-r2.pytorch.org/whl/cu128/torchaudio-2.7.1%2Bcu128-cp312-cp312-win_amd64.whl",
                        "https://download.pytorch.org/whl/cu128/torchaudio-2.7.1%2Bcu128-cp312-cp312-win_amd64.whl",
                    ],
                },
            })
        self.assertEqual(sorted(v5dep.TORCH_WHEELS),
                         sorted(v5dep.torch_wheel_name(name) for name in ("torch", "torchaudio")))

    def test_get_pip_bootstrap_is_pinned_before_it_is_executed(self):
        # bootstrap.pypa.io publishes no checksum beside the script (measured 404), so this digest
        # was taken from the official URL once and cross-checked against the size recorded by the
        # 2026-10-12 install. The script is executed, so an unverified copy is not acceptable.
        self.assertEqual(v5dep.GET_PIP_URL, "https://bootstrap.pypa.io/get-pip.py")
        self.assertEqual(v5dep.GET_PIP_SIZE, 2230488)
        self.assertEqual(v5dep.GET_PIP_SHA256,
                         "fb24e693bab954209a063d90953621412ccad4a500905a726286e038f508ddf6")

    def test_embedded_python_identity_has_a_single_source(self):
        # setup_install keeps the names for its recovery path; the values live with the download.
        self.assertIs(setup.V5_PYTHON_URL, v5dep.V5_PYTHON_URL)
        self.assertIs(setup.V5_PYTHON_SHA, v5dep.V5_PYTHON_SHA)
        self.assertEqual(setup.V5_PYTHON_SIZE, v5dep.V5_PYTHON_SIZE)

    def test_export_ffmpeg_release_identity(self):
        self.assertEqual(ffmpeg.VERSION, "9.0.2")
        self.assertEqual(
            ffmpeg.ARCHIVE_SHA256,
            "60f467265b1e312373dbcd92200c2618a74850f98d3d078e94296bb3fa2047ba")

    def test_export_ffmpeg_archive_url_is_a_function_of_the_pinned_version(self):
        # ARCHIVE_URL writes "9.0.2" into the filename instead of interpolating VERSION, so
        # bumping VERSION alone would leave the download pointing at the old build. Assert the
        # exact construction (BUILD_PAGE + versioned filename) rather than a substring hit: a
        # legitimate version bump then fails here on the URL, not by colliding with the separate
        # SHA-256 assertion, keeping "version and URL must move together" one self-contained rule.
        self.assertEqual(
            ffmpeg.ARCHIVE_URL,
            ffmpeg.BUILD_PAGE + "packages/ffmpeg-%s-essentials_build.zip" % ffmpeg.VERSION)

    def test_whisper_component_identity(self):
        # The ASR model published in tool/component_sources.json under the same digest.
        self.assertEqual(legacy.HF_REPO, "Systran/faster-whisper-large-v3")
        self.assertEqual(legacy.HF_REVISION, "edaa852ec7e145841d8ffdb056a99866b5f0a478")
        self.assertEqual(
            legacy.WHISPER_FILES["model.bin"],
            {"size": 3087284237,
             "sha256": "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1"})

    def test_v5_language_archive_identity(self):
        self.assertEqual(language.RESOURCE, "averaged_perceptron_tagger_eng")
        self.assertEqual(language.ARCHIVE_SIZE, 1539115)
        self.assertEqual(
            language.ARCHIVE_SHA256,
            "6025f530624335c67d6547d44757b357b4e79bae030a0383e9887a92c1718f0b")
        self.assertEqual(language.ARCHIVE_BLOB_SHA1,
                         "b792e19546a5711218a05f4029ef17c8d62cd839")

    def test_v5_language_license_identity(self):
        self.assertEqual(language.LICENSE_SIZE, 250)
        self.assertEqual(
            language.LICENSE_SHA256,
            "9a847e79421639109d6408c8ea8d14658ba2724094e702418ff458ff9af32bbb")
        self.assertEqual(language.LICENSE_BLOB_SHA1,
                         "c3949c6845fdbae283a94dfd00ba8be075aa7876")

    def test_v5_language_pinned_revision_and_mirror_path(self):
        # NLTK_RESOURCE_REVISION is authored in language_resources and re-uses here; the
        # jsDelivr path embeds it, so the two must stay the same revision.
        self.assertEqual(resources.NLTK_RESOURCE_REVISION,
                         "550b6625bcef1f2abff2ff770a5a0d272c9c6b2a")
        self.assertEqual(language.NLTK_RESOURCE_REVISION, resources.NLTK_RESOURCE_REVISION)
        self.assertEqual(
            language.JSDELIVR_PATH,
            "gh/nltk/nltk_data@550b6625bcef1f2abff2ff770a5a0d272c9c6b2a"
            "/packages/taggers/averaged_perceptron_tagger_eng")

    def test_nltk_member_identities(self):
        self.assertEqual(
            resources.NLTK_ENG_IDENTITIES,
            {
                "averaged_perceptron_tagger_eng.weights.json": (
                    5677744,
                    "789e8e35f6fac656d9b7eccea29ba4e8a137cbb5b525dd31f39e4291a9e80832"),
                "averaged_perceptron_tagger_eng.tagdict.json": (
                    25788,
                    "4c713731cb06727736962bc8cd94ad919217a040e76691059af99bc0c2c9c246"),
                "averaged_perceptron_tagger_eng.classes.json": (
                    285,
                    "d152ffa69d45b8357276341a3d592c6c025911d52ec0d9068d4f382560dd48b6"),
            })

    def test_direct_hosts_are_a_subset_of_the_candidate_hosts(self):
        # Mirror membership and order are operational choices and deliberately not pinned;
        # the invariant is that no host is declared "no proxy" without also being a source.
        candidates = {urlsplit(url).hostname for url in language.CANDIDATES}
        self.assertTrue(language.DIRECT_HOSTS)
        self.assertTrue(language.DIRECT_HOSTS <= candidates)


class DownloadModulesHttpsOnlyTests(unittest.TestCase):
    """全仓下载模块不得出现 http:// 明文候选（SSRF 纵深防御的静态半边；运行时半边
    是 source_selection / v5_deployment / v5_language_deployment 三个入口的 scheme 校验）。
    """

    MODULES = ("setup_assets", "v5_deployment", "v5_language_deployment",
               "deploy_ffmpeg", "setup_install", "source_selection")

    def test_no_http_literal_in_any_download_module(self):
        for name in self.MODULES:
            source = (ROOT / "voicepack_backend" / (name + ".py")).read_text(encoding="utf-8")
            self.assertNotIn('"http://', source, name + " 含 http:// 明文候选")
            self.assertNotIn("'http://", source, name + " 含 http:// 明文候选")

    def test_the_pinned_candidate_lists_are_https(self):
        for url in language.CANDIDATES:
            self.assertTrue(url.startswith("https://"), url)
        for url in ffmpeg.ARCHIVE_URLS:
            self.assertTrue(url.startswith("https://"), url)
        for url in setup.LEGACY_URLS:
            self.assertTrue(url.startswith("https://"), url)


if __name__ == "__main__":
    unittest.main()
