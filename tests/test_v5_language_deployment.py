"""Language deployment is explicit and file-safe; no GPU or SDK is imported."""

import hashlib
import io
import json
import shutil
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from voicepack_backend import v5_language_deployment as deployment
from voicepack_backend.bundles import V5_BUNDLE, V5_COMMIT
from voicepack_backend.language_resources import NLTK_ENG_IDENTITIES
from voicepack_backend.tool_paths import get_tool_paths


class V5LanguageDeploymentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="语言 依赖 ")
        self.addCleanup(self.temp.cleanup)
        self.app = Path(self.temp.name)
        self.bundle = self.app / "tool/gsv/bundles" / V5_BUNDLE
        self.bundle.mkdir(parents=True)
        self.component = self.bundle / "component_manifest.json"
        self.component.write_text(json.dumps({"bundle_id": V5_BUNDLE, "commit": V5_COMMIT}), encoding="utf8")
        self.stage = self.app / "tool/.v5-staging/language_resources"
        self.stage.mkdir(parents=True)
        cache = get_tool_paths().tool_dir / ".v5-staging/language_resources"
        if not (cache / (deployment.RESOURCE + ".zip")).is_file():
            self.skipTest("明确发布的官方NLTK缓存尚未部署")
        for extension in (".zip", ".xml"):
            shutil.copyfile(cache / (deployment.RESOURCE + extension), self.stage / (deployment.RESOURCE + extension))
        self.download = Mock(side_effect=lambda url, path, size, sha256, open_url=None: path)

    def test_real_pinned_cache_publishes_and_is_idempotent(self):
        source = self.component.read_bytes()
        manifest = deployment.deploy_language_resources(self.app, self.download)
        self.assertEqual(self.download.call_count, 2)
        self.assertIs(self.download.call_args.kwargs["open_url"], deployment.open_source)
        self.assertEqual(self.component.read_bytes(), source)
        self.assertEqual(manifest["license_metadata"]["size"], 250)
        paths = list((self.bundle / "resources").rglob("*"))
        before = {str(path): (path.stat().st_size, path.stat().st_mtime_ns) for path in paths if path.is_file()}
        forbidden = Mock(side_effect=AssertionError("second setup must not download"))
        self.assertEqual(deployment.deploy_language_resources(self.app, forbidden), manifest)
        self.assertEqual(before, {str(path): (path.stat().st_size, path.stat().st_mtime_ns)
                                 for path in paths if path.is_file()})
        forbidden.assert_not_called()

    def test_bad_existing_json_is_not_overwritten_or_downloaded(self):
        path = self.bundle / "resources/nltk_data/taggers" / deployment.RESOURCE / next(iter(NLTK_ENG_IDENTITIES))
        path.parent.mkdir(parents=True)
        path.write_bytes(b"keep invalid user file")
        with self.assertRaisesRegex(ValueError, "未覆盖"):
            deployment.deploy_language_resources(self.app, self.download)
        self.assertEqual(path.read_bytes(), b"keep invalid user file")
        self.download.assert_not_called()

    def test_bad_cache_is_preserved(self):
        path = self.stage / (deployment.RESOURCE + ".zip")
        path.write_bytes(b"keep invalid cache")
        with self.assertRaisesRegex(ValueError, "未覆盖"):
            deployment.deploy_language_resources(self.app, self.download)
        self.assertEqual(path.read_bytes(), b"keep invalid cache")
        self.download.assert_not_called()

    def test_altered_manifest_member_is_not_repaired_silently(self):
        deployment.deploy_language_resources(self.app, self.download)
        path = self.bundle / "resources/language_resources_manifest.json"
        document = json.loads(path.read_text(encoding="utf8"))
        document["files"][next(iter(document["files"]))]["sha256"] = "altered"
        path.write_text(json.dumps(document), encoding="utf8")
        previous = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "文件身份无效"):
            deployment.deploy_language_resources(self.app, self.download)
        self.assertEqual(path.read_bytes(), previous)

    def test_download_failure_does_not_publish_outputs(self):
        failure = Mock(side_effect=OSError("download stopped"))
        with self.assertRaisesRegex(OSError, "stopped"):
            deployment.deploy_language_resources(self.app, failure)
        self.assertFalse((self.bundle / "resources").exists())

    def test_zip_uses_exact_member_allowlist(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr("../outside.json", "{}")
        with zipfile.ZipFile(io.BytesIO(data.getvalue())) as archive:
            with self.assertRaisesRegex(ValueError, "越界"):
                deployment._validate_members(archive)

    def test_zip_symlink_is_rejected(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            for index, name in enumerate(NLTK_ENG_IDENTITIES):
                info = zipfile.ZipInfo(deployment.RESOURCE + "/" + name)
                if index == 0:
                    info.create_system = 3
                    info.external_attr = 0o120777 << 16
                archive.writestr(info, "{}")
        with zipfile.ZipFile(io.BytesIO(data.getvalue())) as archive:
            with self.assertRaisesRegex(ValueError, "符号链接"):
                deployment._validate_members(archive)


class LicenseXmlGuardTests(unittest.TestCase):
    """许可 XML 的 DTD 守卫：钉值只锁传输完整性，解析面前再拒绝构造物（与 air_voicepack 同形态）。"""

    def test_a_license_xml_with_a_dtd_is_refused_before_parsing(self):
        # 全部钉值临时改签到构造载荷上，_archive_resources 打桩，直击解析面：
        # 旧行为（无守卫）会让 DOCTYPE 载荷照常通过元数据核验继续发布，本用例转红。
        temporary = tempfile.TemporaryDirectory(prefix="语言 许可 ")
        self.addCleanup(temporary.cleanup)
        app = Path(temporary.name)
        bundle = app / "tool/gsv/bundles" / V5_BUNDLE
        bundle.mkdir(parents=True)
        (bundle / "component_manifest.json").write_text(
            json.dumps({"bundle_id": V5_BUNDLE, "commit": V5_COMMIT}), encoding="utf8")
        stage = app / "tool/.v5-staging/language_resources"
        stage.mkdir(parents=True)
        payload = (b'<?xml version="1.0"?><!DOCTYPE nltk_data [<!ENTITY laugh "ha">]>'
                   b'<nltk_data id="' + deployment.RESOURCE.encode() + b'" license="MIT License"/>')
        (stage / (deployment.RESOURCE + ".xml")).write_bytes(payload)
        archive_payload = b"unused: _archive_resources is stubbed"
        (stage / (deployment.RESOURCE + ".zip")).write_bytes(archive_payload)
        fetch = Mock(side_effect=lambda urls, path, size, sha256, open_url=None: path)
        with patch.object(deployment, "ARCHIVE_SIZE", len(archive_payload)), \
                patch.object(deployment, "ARCHIVE_SHA256", hashlib.sha256(archive_payload).hexdigest()), \
                patch.object(deployment, "LICENSE_SIZE", len(payload)), \
                patch.object(deployment, "LICENSE_SHA256", hashlib.sha256(payload).hexdigest()), \
                patch.object(deployment, "LICENSE_BLOB_SHA1", deployment._git_blob(payload)), \
                patch.object(deployment, "_archive_resources", return_value={}), \
                self.assertRaisesRegex(ValueError, "DTD"):
            deployment.deploy_language_resources(app, fetch)


class SourceTransportTests(unittest.TestCase):
    """Order and proxy policy of the pinned candidates; no network, no installed bundle.

    The reachable set here is a property of this machine's network, so the expectation is
    about the transport each candidate gets, not about which one answers.
    """

    def test_candidates_lead_with_the_direct_mirrors_and_end_with_the_originals(self):
        self.assertEqual([urllib.request.Request(url).host for url in deployment.CANDIDATES],
                         ["jsdelivr.b-cdn.net", "ghproxy.net", "testingcf.jsdelivr.net",
                          "gcore.jsdelivr.net", "cdn.jsdelivr.net", "raw.githubusercontent.com"])

    def test_direct_hosts_skip_the_proxy_and_the_originals_keep_it(self):
        with patch.object(deployment.DIRECT_OPENER, "open", return_value="direct") as direct, \
                patch.object(deployment.urllib.request, "urlopen", return_value="proxied") as proxied:
            served = [deployment.open_source(urllib.request.Request(url)) for url in deployment.CANDIDATES]
        self.assertEqual(served, ["direct"] * len(deployment.DIRECT_HOSTS) + ["proxied", "proxied"])
        self.assertEqual(direct.call_count, 4)
        self.assertEqual(proxied.call_count, 2)
        for call in direct.call_args_list:
            self.assertEqual(call.kwargs, {"timeout": 20})

    def test_an_explicit_port_still_matches_the_hostname_rule(self):
        # The rule compares urlsplit().hostname, which excludes :443; request.host would keep the
        # port and send the ghproxy mirror through the proxy. The six pinned candidates are
        # unaffected because their host and hostname are identical.
        with patch.object(deployment.DIRECT_OPENER, "open", return_value="direct") as direct, \
                patch.object(deployment.urllib.request, "urlopen", return_value="proxied") as proxied:
            served = [deployment.open_source(urllib.request.Request(url)) for url in
                      ("https://ghproxy.net:443/gh/nltk/nltk_data/packages/taggers/x.zip",
                       "https://raw.githubusercontent.com:443/nltk/nltk_data/packages/taggers/x.zip")]
        self.assertEqual(served, ["direct", "proxied"])
        self.assertEqual(direct.call_count, 1)
        self.assertEqual(proxied.call_count, 1)

    def test_deployment_wires_open_source_as_the_transport_without_a_real_cache(self):
        # setUp is skipped when the official NLTK cache is absent, so the open_url identity
        # assertion needs a cache-free twin: fetch returns the notional path, the missing stage
        # file makes read_bytes raise OSError right after the first fetch (the early-exit
        # technique of NltkTests in tests/test_source_selection.py; that file stays untouched).
        temp = tempfile.TemporaryDirectory(prefix="语言 装配 ")
        self.addCleanup(temp.cleanup)
        app = Path(temp.name)
        bundle = app / "tool/gsv/bundles" / V5_BUNDLE
        bundle.mkdir(parents=True)
        (bundle / "component_manifest.json").write_text(
            json.dumps({"bundle_id": V5_BUNDLE, "commit": V5_COMMIT}), encoding="utf8")
        fetch = Mock(side_effect=lambda urls, path, size, sha256, open_url=None: path)
        with self.assertRaises(OSError):
            deployment.deploy_language_resources(app, fetch)
        self.assertIs(fetch.call_args.kwargs["open_url"], deployment.open_source)


if __name__ == "__main__":
    unittest.main()
