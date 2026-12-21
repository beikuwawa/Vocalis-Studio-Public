"""Stage 3: a hand-written selection file may change what is tried first, never what is published.

Every case here drives a production entry point — hf_urls, the two downloaders, the NLTK fetch,
download_archive, deploy_all — with a selection activated, and compares against the same call with
nothing activated. The contract itself is docs/source_selection_design_v3.md section 6.1.

No test here touches the network: the fakes stand in for the transports, so what is pinned is the
injection, not any CDN's current mood.
"""

import hashlib
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from voicepack_backend import deploy_ffmpeg, deployment, proxy_channels, setup_assets, setup_install, source_probe, \
    source_selection, v5_deployment, v5_language_deployment
from voicepack_backend.storage import read_json


class FakeResponse(io.BytesIO):
    def __init__(self, payload=b"", status=200, headers=None):
        super().__init__(payload)
        self.status, self.headers = status, headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def full(payload):
    return FakeResponse(payload, 200, {"Content-Length": str(len(payload))})


def now():
    return datetime.now(timezone.utc)


class SelectionFileCase(unittest.TestCase):
    """Writes one selection file per case and always leaves nothing activated behind."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="source_selection_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        # The contract fixes this path; the tests keep it fixed too, so an activation helper that
        # looked somewhere else could not pass by reading the file the test happened to write.
        self.path = self.root / "verification/install/source_selection.json"
        self.path.parent.mkdir(parents=True)
        self.warnings = []
        self.addCleanup(source_selection.deactivate)

    def write(self, selections, created_at=None, **fields):
        payload = {"schema_version": 1,
                   "created_at": created_at if created_at is not None else now().isoformat(),
                   "selections": selections}
        payload.update(fields)
        self.path.write_text(json.dumps(payload), encoding="utf-8")
        return payload

    def load(self):
        selection = source_selection.load(self.path, warn=self.warnings.append)
        source_selection.activate(selection)
        return selection

    def raw(self, payload):
        self.path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return payload

    def entry(self, urls, order=None, channels=None):
        """One selection keyed the way the probe keys it, so the file is reachable by name."""
        return {source_selection.set_fingerprint(urls): {"order": order or list(urls),
                                                         "channels": channels or {}}}

    def warned_about(self, needle):
        self.assertTrue(any(needle in text for text in self.warnings),
                        "%r not in %r" % (needle, self.warnings))


class ContractTests(SelectionFileCase):
    def test_missing_file_costs_a_warning_and_nothing_else(self):
        selection = self.load()
        self.assertEqual(selection.entries, {})
        self.warned_about("没有选择文件")

    def test_half_written_json_is_ignored_not_raised(self):
        self.path.write_text('{"schema_version": 1, "sel', encoding="utf-8")
        self.assertEqual(self.load().entries, {})
        self.warned_about("不是合法 JSON")

    def test_another_schema_version_ignores_the_whole_file(self):
        self.write(self.entry(["https://a.test/x", "https://b.test/x"]), schema_version=2)
        self.assertEqual(self.load().entries, {})
        self.warned_about("schema_version=2")

    def test_a_stale_file_is_ignored_with_its_reason(self):
        self.write(self.entry(["https://a.test/x"]),
                   created_at=(now() - timedelta(days=8)).isoformat())
        self.assertEqual(self.load().entries, {})
        self.warned_about("超过 7 天")
        self.warned_about("重新探测")

    def test_a_timestamp_from_the_future_is_ignored(self):
        self.write(self.entry(["https://a.test/x"]),
                   created_at=(now() + timedelta(days=1)).isoformat())
        self.assertEqual(self.load().entries, {})
        self.warned_about("晚于当前时刻")

    def test_a_naive_timestamp_cannot_be_judged(self):
        self.write(self.entry(["https://a.test/x"]), created_at="2026-10-12T13:37:33")
        self.assertEqual(self.load().entries, {})
        self.warned_about("没有时区偏移")

    def test_a_bad_channel_drops_only_that_item(self):
        urls = ["https://a.test/x", "https://b.test/x"]
        self.write(self.entry(urls, order=list(reversed(urls)),
                              channels={urls[0]: "socks5", urls[1]: "direct"}))
        selection = self.load()
        self.warned_about("不是 direct|proxy")
        self.assertEqual(selection.channel_for(urls[1]), "direct")
        self.assertIsNone(selection.channel_for(urls[0]))

    def test_an_order_that_is_not_a_permutation_falls_back_and_warns(self):
        urls = ["https://a.test/x", "https://b.test/x"]
        self.write(self.entry(urls, order=[urls[0], "https://c.test/x"]))
        self.load()
        self.assertEqual(source_selection.reorder(urls), urls)
        self.warned_about("不是同一多重集合")

    def test_a_duplicate_or_non_string_order_is_refused_at_load(self):
        urls = ["https://a.test/x", "https://b.test/x"]
        self.write(self.entry(urls, order=[urls[0], urls[0]]))
        self.assertEqual(self.load().entries, {})
        self.warned_about("互不相同的 URL 列表")

    def test_a_channel_key_outside_its_own_order_is_dropped(self):
        urls = ["https://a.test/x", "https://b.test/x"]
        self.write(self.entry(urls, order=urls, channels={"https://elsewhere.test/x": "direct"}))
        selection = self.load()
        self.assertEqual(selection.channels, {})
        self.warned_about("不在本集合候选里")

    def test_one_url_asked_for_two_channels_is_ambiguous_and_unused(self):
        first = ["https://a.test/x", "https://shared.test/x"]
        second = ["https://b.test/y", "https://shared.test/x"]
        self.raw({"schema_version": 1, "created_at": now().isoformat(),
                  "selections": {source_selection.set_fingerprint(first):
                                 {"channels": {first[1]: "direct"}},
                                 source_selection.set_fingerprint(second):
                                 {"channels": {second[1]: "proxy"}}}})
        selection = self.load()
        self.assertEqual(selection.channels, {})
        self.warned_about("含糊不采用")

    def test_unknown_keys_are_dropped_and_the_known_ones_survive(self):
        urls = ["https://a.test/x", "https://b.test/x"]
        self.raw({"schema_version": 1, "created_at": now().isoformat(), "prefer": "b",
                  "selections": {source_selection.set_fingerprint(urls):
                                 {"order": list(reversed(urls)), "rank": "fast"}}})
        self.load()
        self.assertEqual(source_selection.reorder(urls), list(reversed(urls)))
        self.warned_about("顶层未知键 prefer")
        self.warned_about("未知键 rank")

    def test_reading_the_file_never_writes_it(self):
        urls = ["https://a.test/x", "https://b.test/x"]
        self.write(self.entry(urls, order=list(reversed(urls)), channels={urls[0]: "direct"}))
        before = (self.path.read_bytes(), self.path.stat().st_mtime_ns)
        selection = self.load()
        selection.order_for(urls)
        selection.channel_for(urls[0])
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), before)


class FingerprintTests(SelectionFileCase):
    def test_the_probe_and_the_selection_share_one_fingerprint_implementation(self):
        self.assertIs(source_probe.set_fingerprint, source_selection.set_fingerprint)

    def test_every_registered_family_is_addressable_by_the_urls_its_downloader_builds(self):
        """The injection would silently do nothing if the two sides keyed on different lists."""
        registered = {source_probe.set_fingerprint(entry["identity"])
                      for entry in source_probe.candidate_sets()}
        for label, repo, revision in [("hf-whisper", deployment.HF_REPO, deployment.HF_REVISION),
                                      ("hf-gsv-models", setup_assets.MODEL_REPO, setup_assets.MODEL_REVISION),
                                      ("hf-resources", setup_assets.RESOURCE_REPO, setup_assets.RESOURCE_REVISION),
                                      ("hf-wheels", v5_deployment.WHEEL_REPOSITORY, v5_deployment.WHEEL_REVISION)]:
            self.assertIn(source_selection.set_fingerprint(deployment.hf_bases(repo, revision)),
                          registered, label)
        self.assertIn(source_selection.set_fingerprint(setup_install.LEGACY_URLS), registered)
        self.assertIn(source_selection.set_fingerprint(v5_language_deployment.CANDIDATES), registered)
        self.assertIn(source_selection.set_fingerprint(deploy_ffmpeg.ARCHIVE_URLS), registered)


class HfOrderTests(SelectionFileCase):
    REPO, REVISION = deployment.HF_REPO, "rev"

    def setUp(self):
        super().setUp()
        self.bases = deployment.hf_bases(self.REPO, self.REVISION)
        self.write(self.entry(self.bases, order=list(reversed(self.bases))))

    def test_hf_urls_re_orders_the_family_bases_and_keeps_the_per_file_paths(self):
        self.load()
        self.assertEqual(deployment.hf_urls(self.REPO, self.REVISION, "model.bin"),
                         [self.bases[1] + "/model.bin", self.bases[0] + "/model.bin"])
        # One family, one decision: every file of that repo+revision follows the same order.
        self.assertEqual([url.rsplit("/", 1)[0] for url in
                          deployment.hf_urls(self.REPO, self.REVISION, "config.json")], list(reversed(self.bases)))

    def test_nothing_active_leaves_the_built_in_mirror_first_order(self):
        self.assertEqual(deployment.hf_urls(self.REPO, self.REVISION, "model.bin"),
                         [self.bases[0] + "/model.bin", self.bases[1] + "/model.bin"])

    def test_the_downloader_asks_the_selected_candidate_first_and_still_verifies_the_bytes(self):
        content = b"0123456789"
        expected = {"size": len(content), "sha256": hashlib.sha256(content).hexdigest()}
        self.load()
        urls = deployment.hf_urls(self.REPO, self.REVISION, "model.bin")
        destination = self.root / "model.bin"
        with patch.object(deployment.urllib.request, "urlopen",
                          side_effect=[full(content)]) as opened:
            entry = deployment.download_file(urls, destination, "model.bin", expected)
        self.assertEqual([call[0][0].full_url for call in opened.call_args_list],
                         [self.bases[1] + "/model.bin"])
        self.assertEqual(entry["sha256"], expected["sha256"])
        self.assertEqual(destination.read_bytes(), content)

    def test_a_per_file_url_list_is_not_a_registered_set_and_stays_put(self):
        # The hf call sites hand the downloaders per-file URLs; their fingerprint is not the
        # family's, so reorder must be a no-op rather than a resemblance match.
        urls = deployment.hf_urls(self.REPO, self.REVISION, "model.bin")
        self.load()
        self.assertEqual(source_selection.reorder(urls), urls)


class LegacyOrderTests(SelectionFileCase):
    def test_legacy_candidates_are_tried_in_the_selected_order(self):
        urls = list(setup_install.LEGACY_URLS)
        self.write(self.entry(urls, order=[urls[2], urls[0], urls[1]]))
        self.load()
        payload = b"legacy-bytes"
        destination = self.root / "downloads/legacy.7z"
        with patch.object(v5_deployment.urllib.request, "urlopen",
                          side_effect=[full(payload), full(payload)]) as opened:
            v5_deployment.download(setup_install.LEGACY_URLS, destination,
                                   len(payload), hashlib.sha256(payload).hexdigest(), retries=1)
        self.assertEqual([call[0][0].full_url for call in opened.call_args_list], [urls[2]])

    def test_the_resume_receipt_survives_a_re_order_because_identity_is_the_set(self):
        urls = list(setup_install.LEGACY_URLS)
        self.write(self.entry(urls, order=list(reversed(urls))))
        self.load()
        payload = b"legacy-bytes"
        digest = hashlib.sha256(payload).hexdigest()
        destination = self.root / "downloads/legacy.7z"
        with patch.object(v5_deployment.urllib.request, "urlopen", side_effect=urllib.error.URLError("down")):
            with self.assertRaises(ValueError):
                v5_deployment.download(urls, destination, len(payload), digest, retries=1)
        receipt = read_json(destination.with_name("legacy.7z.part.json"))
        self.assertEqual(receipt["urls"], list(reversed(urls)))
        self.assertTrue(v5_deployment._same_release(receipt, {"urls": urls, "size": len(payload),
                                                              "sha256": digest}))


class OriginSemanticsTests(SelectionFileCase):
    """A selection changes what is tried first; the record must still say what actually served."""

    def test_origin_is_the_candidate_that_carried_the_bytes_not_the_one_placed_first(self):
        urls = list(setup_install.LEGACY_URLS)
        self.write(self.entry(urls, order=[urls[2], urls[0], urls[1]]))
        self.load()
        payload = b"legacy-bytes"
        served = []
        with patch.object(v5_deployment.urllib.request, "urlopen",
                          side_effect=[urllib.error.URLError("502"), full(payload)]) as opened:
            v5_deployment.download(urls, self.root / "legacy.7z", len(payload),
                                   hashlib.sha256(payload).hexdigest(), retries=1, on_origin=served.append)
        self.assertEqual(served, [urls[0]])
        self.assertEqual([call[0][0].full_url for call in opened.call_args_list], [urls[2], urls[0]])


class NltkTests(SelectionFileCase):
    def setUp(self):
        super().setUp()
        bundle = self.root / "tool/gsv/bundles" / v5_language_deployment.V5_BUNDLE
        bundle.mkdir(parents=True)
        (bundle / "component_manifest.json").write_text(
            json.dumps({"bundle_id": v5_language_deployment.V5_BUNDLE,
                        "commit": v5_language_deployment.V5_COMMIT}), encoding="utf-8")

    def ordered(self, order):
        bases = list(v5_language_deployment.CANDIDATES)
        self.write(self.entry(bases, order=order or list(reversed(bases))))
        self.load()
        asked = []

        def fetch(urls, path, size, sha256, open_url=None):
            asked.append(list(urls))
            return path

        with self.assertRaises(OSError):
            v5_language_deployment.deploy_language_resources(self.root, fetch)
        return asked

    def test_the_declared_transport_travels_with_every_reordered_fetch(self):
        # open_url is the per-host proxy policy, not a detail of one call: a re-ordering that
        # dropped it would silently move a no-proxy mirror back behind the system proxy.
        bases = list(v5_language_deployment.CANDIDATES)
        self.write(self.entry(bases, order=list(reversed(bases))))
        self.load()
        seen = []

        def fetch(urls, path, size, sha256, open_url=None):
            seen.append(open_url)
            return path

        with self.assertRaises(OSError):
            v5_language_deployment.deploy_language_resources(self.root, fetch)
        self.assertEqual(len(seen), 2)
        for transport in seen:
            self.assertIs(transport, v5_language_deployment.open_source)

    def test_the_zip_and_the_license_follow_one_reordered_candidate_list(self):
        bases = list(reversed(v5_language_deployment.CANDIDATES))
        self.assertEqual(self.ordered(bases), [[url + ".zip" for url in bases],
                                               [url + ".xml" for url in bases]])

    def test_the_channel_declaration_outranks_the_built_in_host_rule(self):
        # jsdelivr.b-cdn.net is a no-proxy mirror by rule; a declaration of proxy must win,
        # because a declaration is the user's statement about this machine, not a guess about a host.
        bases = list(v5_language_deployment.CANDIDATES)
        chosen = bases[0]
        self.assertIn(urllib.request.Request(chosen).host, v5_language_deployment.DIRECT_HOSTS)
        self.write(self.entry(bases, order=bases, channels={chosen: "proxy"}))
        self.load()
        with patch.object(v5_language_deployment.DIRECT_OPENER, "open") as opened:
            with patch.object(v5_language_deployment.urllib.request, "urlopen",
                              return_value=FakeResponse(b"", 200, {})) as urlopen:
                v5_language_deployment.open_source(urllib.request.Request(chosen))
        urlopen.assert_called_once()
        opened.assert_not_called()

    def test_a_source_the_rule_keeps_on_proxy_stays_on_proxy_when_unnamed(self):
        bases = list(v5_language_deployment.CANDIDATES)
        origin = bases[-1]
        self.assertNotIn(urllib.request.Request(origin).host, v5_language_deployment.DIRECT_HOSTS)
        self.write(self.entry(bases, order=bases, channels={bases[0]: "proxy"}))
        self.load()
        with patch.object(v5_language_deployment.urllib.request, "urlopen",
                          return_value=FakeResponse(b"", 200, {})) as urlopen:
            v5_language_deployment.open_source(urllib.request.Request(origin))
        urlopen.assert_called_once()

    def test_the_host_rule_decides_alone_when_nothing_is_active(self):
        direct = list(v5_language_deployment.CANDIDATES)[0]
        self.assertIn(urllib.request.Request(direct).host, v5_language_deployment.DIRECT_HOSTS)
        with patch.object(v5_language_deployment.urllib.request, "urlopen") as urlopen:
            with patch.object(v5_language_deployment.DIRECT_OPENER, "open") as opened:
                v5_language_deployment.open_source(urllib.request.Request(direct))
        opened.assert_called_once()
        urlopen.assert_not_called()


class ChannelTests(SelectionFileCase):
    def test_no_channels_named_means_no_opener_and_urllib_stays_in_charge(self):
        urls = deployment.hf_bases(deployment.HF_REPO, "rev")
        self.write(self.entry(urls, order=list(reversed(urls))))
        self.load()
        self.assertIsNone(source_selection.active_opener())

    def test_a_declared_channel_reaches_the_transport_and_unlisted_sources_keep_the_default(self):
        bases = deployment.hf_bases(deployment.HF_REPO, "rev")
        self.write(self.entry(bases, channels={bases[1]: "direct"}))
        selection = self.load()
        opener = source_selection.active_opener()
        self.assertIsNotNone(opener)
        with patch.object(source_selection, "_direct_opener") as direct:
            with patch.object(source_selection, "urlopen", return_value=full(b"x")) as urlopen:
                opener(urllib.request.Request(bases[1] + "/model.bin"), timeout=20)
                opener(urllib.request.Request(bases[0] + "/model.bin"), timeout=20)
        self.assertEqual(direct.return_value.open.call_count, 1)
        self.assertEqual(direct.return_value.open.call_args_list[0][0][0].full_url, bases[1] + "/model.bin")
        self.assertEqual(urlopen.call_args_list[0][0][0].full_url, bases[0] + "/model.bin")
        self.assertIsNone(selection.channel_for(bases[0] + "/model.bin"))

    def test_download_file_uses_the_declared_channel_without_a_caller_passing_one(self):
        bases = deployment.hf_bases(deployment.HF_REPO, "rev")
        self.write(self.entry(bases, order=list(reversed(bases)), channels={bases[1]: "direct"}))
        self.load()
        content = b"0123456789"
        urls = deployment.hf_urls(deployment.HF_REPO, "rev", "model.bin")
        with patch.object(source_selection, "_direct_opener") as direct:
            direct.return_value.open.return_value = full(content)
            entry = deployment.download_file(urls, self.root / "model.bin", "model.bin",
                                             {"size": len(content),
                                              "sha256": hashlib.sha256(content).hexdigest()})
        self.assertEqual(direct.return_value.open.call_args_list[0][0][0].full_url, urls[0])
        self.assertEqual(entry["size"], len(content))

    def test_prefix_matching_stops_at_a_path_boundary(self):
        bases = ["https://hf-mirror.com/repo/resolve/rev", "https://hf-mirror.com/repo2/resolve/rev"]
        self.write({source_selection.set_fingerprint([bases[0]]): {"channels": {bases[0]: "proxy"}}})
        selection = self.load()
        self.assertEqual(selection.channel_for(bases[0] + "/model.bin"), "proxy")
        self.assertIsNone(selection.channel_for(bases[1] + "/model.bin"))


class FfmpegTests(SelectionFileCase):
    def build(self):
        archive = self.root / "zip-src.zip"
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("ffmpeg.exe", b"binary")
        return archive.read_bytes()

    def test_candidates_are_re_ordered_and_the_pinned_sha_still_governs_publication(self):
        payload = self.build()
        candidates = list(deploy_ffmpeg.ARCHIVE_URLS)
        self.write(self.entry(candidates, order=list(reversed(candidates))))
        self.load()
        asked = []

        def opener(request, timeout=None):
            asked.append(request.full_url)
            return full(payload)

        destination = self.root / "ffmpeg.zip"
        carried = []
        returned = deploy_ffmpeg.download_archive(destination, candidates=candidates,
                                                  sha256=hashlib.sha256(payload).hexdigest(),
                                                  opener=opener, on_origin=carried.append)
        self.assertEqual(asked, [candidates[1]])
        self.assertEqual(carried, [candidates[1]])
        self.assertEqual(returned.read_bytes(), payload)

    def test_a_source_serving_the_wrong_bytes_is_still_discarded_after_re_ordering(self):
        payload = self.build()
        candidates = list(deploy_ffmpeg.ARCHIVE_URLS)
        self.write(self.entry(candidates, order=list(reversed(candidates))))
        self.load()
        destination = self.root / "ffmpeg.zip"
        asked = []

        def opener(request, timeout=None):
            asked.append(request.full_url)
            return full(payload)

        with patch.object(deploy_ffmpeg, "file_hash", return_value="0" * 64):
            with self.assertRaises(deploy_ffmpeg.FFmpegDeploymentError):
                deploy_ffmpeg.download_archive(destination, candidates=candidates,
                                               sha256=hashlib.sha256(payload).hexdigest(),
                                               opener=opener)
        self.assertFalse(destination.exists())
        # Verification runs per candidate, so both reordered candidates get their own chance...
        self.assertEqual(asked, list(reversed(candidates)))
        # ...and proven-wrong bytes are emptied rather than kept as a resume offset, which is
        # what would otherwise make every later run ask for a Range past the end of the file.
        partial = destination.with_name(destination.name + ".part")
        self.assertTrue(partial.is_file())
        self.assertEqual(partial.stat().st_size, 0)


class ProbeChannelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="probe_channels_")
        self.addCleanup(temporary.cleanup)
        self.directory = temporary.name
        self.asked = []

    def run_channels(self, channels):
        def channel(request, timeout=None):
            self.asked.append(request.full_url)
            return FakeResponse(b"0", 206, {"Content-Range": "bytes 0-0/1"})

        fake = {name: Mock(side_effect=channel) for name in channels}
        with patch.object(source_probe, "channel_openers", return_value=fake):
            report, _path = source_probe.probe_all(report_dir=self.directory, channels=channels)
        return report, fake

    def test_one_channel_halves_the_rows_and_is_recorded_in_the_report(self):
        report, fake = self.run_channels(("proxy",))
        self.assertEqual(report["summary"]["items"], source_probe.plan_items(("proxy",)))
        self.assertEqual(report["summary"]["items"], 25)
        self.assertEqual(len(self.asked), 25)
        self.assertEqual(report["limits"]["channels"], ["proxy"])
        self.assertEqual(sorted(fake), ["proxy"])
        # 默认现在请求三个通道（pac 是发现式）；纯计数不反映本机有没有 AutoConfigURL。
        self.assertEqual(source_probe.plan_items(), 75)

    def test_every_set_is_still_reported_when_only_one_channel_ran(self):
        report, _fake = self.run_channels(("direct",))
        self.assertEqual([entry["set"] for entry in report["sets"]],
                         [entry["set"] for entry in source_probe.probe_plan()])
        self.assertEqual({row["channel"] for entry in report["sets"] for row in entry["results"]},
                         {"direct"})

    def test_an_unknown_or_empty_channel_choice_is_refused(self):
        for channels in (("socks5",), ()):
            with self.assertRaises(ValueError):
                source_probe.probe_all(channels=channels)


class ActivationTests(SelectionFileCase):
    def test_use_probe_loads_the_file_and_surfaces_fingerprints_nothing_owns(self):
        stale = source_selection.set_fingerprint(["https://gone.test/x"])
        live = deployment.hf_bases(deployment.HF_REPO, deployment.HF_REVISION)
        self.raw({"schema_version": 1, "created_at": now().isoformat(),
                  "selections": {stale: {"order": list(reversed(live))},
                                 source_selection.set_fingerprint(live):
                                 {"order": list(reversed(live))}}})
        selection = setup_install._use_source_selection(self.root)
        self.assertIs(source_selection.active(), selection)
        self.assertEqual(deployment.hf_urls(deployment.HF_REPO, deployment.HF_REVISION, "model.bin")[0],
                         live[1] + "/model.bin")
        self.assertEqual(selection.unmatched({source_selection.set_fingerprint(live)}), [stale])

    def test_a_broken_file_leaves_the_installer_running_on_builtin_order(self):
        self.path.write_text("not json at all", encoding="utf-8")
        selection = setup_install._use_source_selection(self.root)
        self.assertIs(source_selection.active(), selection)
        self.assertEqual(selection.entries, {})
        self.assertEqual(deployment.hf_urls(deployment.HF_REPO, deployment.HF_REVISION, "model.bin"),
                         [base + "/model.bin" for base in
                          deployment.hf_bases(deployment.HF_REPO, deployment.HF_REVISION)])


class PacChannelTests(SelectionFileCase):
    """pac 进入 VALID_CHANNELS 之后的三件事：文件可钉、非法值仍被拒、下载时真的派发。"""

    def test_a_selection_file_may_pin_pac(self):
        bases = deployment.hf_bases(deployment.HF_REPO, "rev")
        self.write(self.entry(bases, channels={bases[1]: "pac"}))
        selection = self.load()
        self.assertEqual(selection.channel_for(bases[1] + "/model.bin"), "pac")
        self.assertEqual(self.warnings, [])

    def test_an_unknown_channel_is_still_rejected_with_the_full_vocabulary(self):
        bases = deployment.hf_bases(deployment.HF_REPO, "rev")
        self.write(self.entry(bases, channels={bases[1]: "loopback"}))
        selection = self.load()
        self.assertEqual(selection.channels, {})
        self.warned_about("不是 direct|proxy|pac")

    def test_the_downloader_dispatches_pac_through_the_discovered_opener(self):
        bases = deployment.hf_bases(deployment.HF_REPO, "rev")
        self.write(self.entry(bases, channels={bases[1]: "pac"}))
        self.load()
        fake_open = Mock()
        opener = source_selection.active_opener()
        # 发现到 PAC：pac 通道的请求走进程内 ProxyHandler 的 open。
        with patch.object(proxy_channels, "discover", return_value=fake_open):
            opener(urllib.request.Request(bases[1] + "/model.bin"), timeout=20)
        self.assertEqual(fake_open.call_args_list[0][0][0].full_url, bases[1] + "/model.bin")
        # 没发现 PAC（discover 返回 None）：回退 urllib 默认传输，不把下载砸掉。
        with patch.object(proxy_channels, "discover", return_value=None), \
                patch.object(source_selection, "urlopen", return_value=full(b"x")) as urlopen:
            opener(urllib.request.Request(bases[0] + "/model.bin"), timeout=20)
        self.assertEqual(urlopen.call_args_list[0][0][0].full_url, bases[0] + "/model.bin")


if __name__ == "__main__":
    unittest.main()
