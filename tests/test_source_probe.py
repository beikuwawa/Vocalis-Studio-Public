"""The reachability probe must stay read-only, bounded, and honest about a 200.

No test here touches the network: the fake openers stand in for the two channels, so these
cases pin the classification rules and the plan itself, not any CDN's current mood.
"""

import contextlib
import io
import json
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import setup_install, source_probe, source_selection


class FakeResponse(io.BytesIO):
    def __init__(self, payload=b"", status=206, headers=None):
        super().__init__(payload)
        self.status, self.headers = status, headers or {}


class NeverRead(FakeResponse):
    """A 200 whose body must not be consumed: reading it would download the archive."""

    def read(self, _amount=-1):
        raise AssertionError("probe must not read a 200 body for a pinned file")


class FakeChannel:
    def __init__(self, results):
        self.results = list(results)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        outcome = self.results.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class PlanTests(unittest.TestCase):
    def test_plan_asks_every_candidate_over_the_default_channels(self):
        # 默认请求三个通道。pac 是发现式：机器没配 AutoConfigURL 时它在 probe_all 里安静缺席，
        # 这里的纯计数表达的是「请求了什么」，不反映本机发现结果。
        self.assertEqual(source_probe.plan_items(), 75)
        plan = source_probe.probe_plan()
        file_sources = sum(len(entry.get("probe_urls") or [entry["url"]])
                           for entry in plan if entry["set"] != "single")
        self.assertEqual(file_sources, 19)  # 3 legacy + 4 hf families x 2 + 6 nltk + 2 ffmpeg
        self.assertEqual(len([entry for entry in plan if entry["set"] == "single"]), 6)

    def test_registry_comes_from_the_production_constants(self):
        legacy = [entry for entry in source_probe.candidate_sets() if entry["set"] == "legacy"][0]
        self.assertEqual(legacy["probe_urls"], list(setup_install.LEGACY_URLS))
        self.assertEqual(legacy["registered_size"], setup_install.LEGACY_SIZE)
        urls = [entry["url"] for entry in source_probe.single_sources()]
        self.assertTrue(any("/releases/download/25.01/7zr.exe" in url for url in urls), urls)

    def test_reordering_the_candidates_keeps_the_fingerprint(self):
        base = ["https://a.example/x", "https://b.example/x"]
        # The probe and the selection file must key on one implementation (source_selection).
        self.assertIs(source_probe.set_fingerprint, source_selection.set_fingerprint)
        self.assertEqual(source_probe.set_fingerprint(base),
                         source_probe.set_fingerprint(list(reversed(base))))
        self.assertNotEqual(source_probe.set_fingerprint(base), source_probe.set_fingerprint(base[:1]))

    def test_direct_channel_has_no_proxy_handler_and_proxy_channel_is_urlopen(self):
        found = source_probe.channel_openers()
        self.assertEqual(sorted(found), ["direct", "proxy"])
        # urlopen keeps whatever the system configures; the direct opener has no ProxyHandler in
        # its chain at all, and CPython only applies a proxy through that handler.
        self.assertIs(found["proxy"], urllib.request.urlopen)
        self.assertFalse(any(isinstance(handler, urllib.request.ProxyHandler)
                             for handler in found["direct"].__self__.handlers))


class ClassificationTests(unittest.TestCase):
    def probe(self, outcome, kind="file", size=8835144925):
        return source_probe.probe_source(FakeChannel([outcome]), "https://example.test/file", kind, size)

    def test_206_with_the_registered_total_is_reachable(self):
        row = self.probe(FakeResponse(b"0" * 4096, 206, {"Content-Range": "bytes 0-65535/8835144925"}))
        self.assertTrue(row["reachable"], row)
        self.assertTrue(row["range_ok"], row)
        self.assertEqual(row["bytes"], 4096)

    def test_206_claiming_another_size_is_not_resumable_here(self):
        row = self.probe(FakeResponse(b"0" * 16, 206, {"Content-Range": "bytes 0-15/16"}))
        self.assertFalse(row["reachable"], row)
        self.assertFalse(row["range_ok"], row)

    def test_200_body_is_never_read_for_a_pinned_file(self):
        row = self.probe(NeverRead(b"", 200, {"Content-Length": "8835144925"}))
        self.assertEqual(row["bytes"], 0)
        self.assertFalse(row["reachable"], row)
        self.assertTrue(row["answered"], row)
        self.assertIn("ignored Range", row["error"])

    def test_single_source_and_json_interface_may_answer_200(self):
        self.assertTrue(self.probe(FakeResponse(b"zip", 200, {}), kind="single_file", size=None)["reachable"])
        self.assertTrue(self.probe(FakeResponse(b'{"tree":[]}', 200, {}), kind="json_api", size=None)["reachable"])
        self.assertFalse(self.probe(FakeResponse(b"<html>", 200, {}), kind="json_api", size=None)["reachable"])

    def test_transport_failures_are_results_and_not_exceptions(self):
        timed = self.probe(urllib.error.URLError("timed out"))
        self.assertFalse(timed["reachable"])
        self.assertEqual(timed["error"], "timed out")
        missing = self.probe(urllib.error.HTTPError("https://example.test/file", 404, "Not Found", None, None))
        self.assertEqual(missing["status"], 404)
        self.assertEqual(missing["error"], "HTTP 404")

    def test_deadline_bounds_a_slow_drip(self):
        clock = iter([0.0, 20.0, 20.0])
        with patch.object(source_probe.time, "monotonic", lambda: next(clock)):
            row = self.probe(FakeResponse(b"0" * 65536, 206, {"Content-Range": "bytes 0-65535/8835144925"}))
        self.assertIn("deadline", row["error"])
        self.assertEqual(row["bytes"], 0)

    def test_request_carries_range_only_for_files_and_pinned_identity_headers(self):
        channel = FakeChannel([FakeResponse(b"x", 206, {"Content-Range": "bytes 0-0/1"})])
        source_probe.probe_source(channel, "https://example.test/file", "file", 1)
        request, timeout = channel.requests[0]
        self.assertEqual(request.get_header("Range"), "bytes=0-65535")
        # Request capitalises header names, so get_header must be asked the same way.
        self.assertEqual(request.get_header("Accept-encoding"), "identity")
        self.assertEqual(request.get_header("User-agent"), "Voicewt-SourceProbe/1")
        self.assertEqual(timeout, source_probe.SOCKET_TIMEOUT)
        api = FakeChannel([FakeResponse(b"{}", 200, {})])
        source_probe.probe_source(api, "https://example.test/tree", "json_api", None)
        self.assertIsNone(api.requests[0][0].get_header("Range"))


class PacChannelTests(unittest.TestCase):
    """pac 是发现式通道：发现了就进探测矩阵，没发现安静缺席，永不阻塞整次探测。"""

    def probe(self, channels, opener_channels):
        good = FakeResponse(b"0", 206, {"Content-Range": "bytes 0-0/1"})
        fake = {name: FakeChannel([good] * 25) for name in opener_channels}
        with patch.object(source_probe, "channel_openers", return_value=fake), \
                contextlib.redirect_stdout(io.StringIO()):
            report, _path = source_probe.probe_all(channels=channels)
        return report, fake

    def test_a_discovered_pac_channel_is_probed_and_lands_in_the_report(self):
        report, fake = self.probe(("direct", "proxy", "pac"), ("direct", "proxy", "pac"))
        self.assertEqual(report["limits"]["channels"], ["direct", "proxy", "pac"])
        self.assertEqual(report["summary"]["items"], 75)
        for name, channel in fake.items():
            self.assertEqual(len(channel.requests), 25, name)

    def test_an_undiscovered_pac_drops_out_instead_of_failing_the_probe(self):
        # 机器上没有 AutoConfigURL 时 fake 里就没有 pac 实现——这必须等价于「没配 PAC」，
        # 而不是一次探测失败；limits.channels 如实记录实际测了的通道。
        report, _fake = self.probe(("direct", "proxy", "pac"), ("direct", "proxy"))
        self.assertEqual(report["limits"]["channels"], ["direct", "proxy"])
        self.assertEqual(report["summary"]["items"], 50)

    def test_pac_only_without_discovery_is_an_honest_error_not_a_silent_empty_run(self):
        with self.assertRaisesRegex(ValueError, "本机未发现 PAC"):
            self.probe(("pac",), ("direct", "proxy"))


class ReportTests(unittest.TestCase):
    def run_probe(self, directory, outcomes):
        fake = {"direct": FakeChannel(list(outcomes[0])), "proxy": FakeChannel(list(outcomes[1]))}
        seen = []
        with patch.object(source_probe, "channel_openers", return_value=fake):
            report, path = source_probe.probe_all(emit=seen.append, report_dir=directory)
        return report, path, seen, fake

    def test_report_is_the_only_file_written_and_covers_every_item(self):
        with tempfile.TemporaryDirectory(prefix="probe_report_") as name:
            directory = Path(name)
            good = FakeResponse(b"0", 206, {"Content-Range": "bytes 0-0/1"})
            report, path, seen, fake = self.run_probe(directory, [[good] * 25, [good] * 25])
            self.assertEqual(sorted(p.name for p in directory.iterdir()), [path.name])
            self.assertTrue(path.name.startswith("probe-") and path.name.endswith(".json"))
            # 假世界只有 direct/proxy 两个通道：pac 未被发现时安静缺席，不进计划。
            self.assertEqual(report["summary"]["items"],
                             source_probe.plan_items(("direct", "proxy")))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["schema_version"],
                             source_probe.REPORT_SCHEMA)
            self.assertEqual(len([event for event in seen if event["phase"] == "probe_item"]), 50)
            self.assertEqual(len([event for event in seen if event["phase"] == "probe_start"]), 13)
            self.assertEqual([event["path"] for event in seen if event["phase"] == "probe_report"], [str(path)])
            for channel in fake.values():
                self.assertEqual(len(channel.requests), 25)  # one row per source, per channel
                missing = [request for request, _ in channel.requests if not request.get_header("Range")]
                self.assertEqual(len(missing), 1)  # the JSON interface is not a file
                self.assertEqual(missing[0].host, "api.github.com")

    def test_declared_environment_is_recorded_with_the_numbers_it_was_measured_under(self):
        # The same candidate measured with the system proxy on and off is not comparable; the
        # declaration the user made is the only thing that tells the two reports apart later.
        with tempfile.TemporaryDirectory(prefix="probe_report_") as name:
            good = FakeResponse(b"0", 206, {"Content-Range": "bytes 0-0/1"})
            fake = {"direct": FakeChannel([good] * 25), "proxy": FakeChannel([good] * 25)}
            with patch.object(source_probe, "channel_openers", return_value=fake):
                report, path = source_probe.probe_all(report_dir=Path(name), channels=("direct",),
                                                      declared_environment="direct")
            self.assertEqual(report["declared_environment"], "direct")
            on_disk = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["declared_environment"], "direct")
            self.assertEqual(on_disk["limits"]["channels"], ["direct"])

    def test_an_undeclared_probe_keeps_the_old_report_shape(self):
        with tempfile.TemporaryDirectory(prefix="probe_report_") as name:
            good = FakeResponse(b"0", 206, {"Content-Range": "bytes 0-0/1"})
            report, _path, _seen, _fake = self.run_probe(Path(name), [[good] * 25, [good] * 25])
            self.assertIsNone(report["declared_environment"])

    def test_an_invalid_declaration_is_a_caller_mistake_not_a_network_result(self):
        with self.assertRaises(ValueError):
            source_probe.probe_all(declared_environment="watt-toolkit")

    def test_command_line_passes_the_declaration_into_the_report(self):
        with tempfile.TemporaryDirectory(prefix="probe_report_") as name:
            good = FakeResponse(b"0", 206, {"Content-Range": "bytes 0-0/1"})
            fake = {"direct": FakeChannel([good] * 25), "proxy": FakeChannel([good] * 25)}
            with patch.object(source_probe, "channel_openers", return_value=fake), \
                    patch.object(source_probe, "CHANNELS", ("direct", "proxy")):
                code = source_probe.main(["--app-root", name, "--report-dir", name,
                                          "--channels", "proxy", "--declared-environment", "both"])
            self.assertEqual(code, 0)
            written = [path for path in Path(name).iterdir() if path.name.startswith("probe-")]
            self.assertEqual(len(written), 1)
            self.assertEqual(json.loads(written[0].read_text(encoding="utf-8"))["declared_environment"],
                             "both")

    def test_the_plan_mismatch_message_reports_the_selected_channels(self):
        # 触发比较时，消息里的两个数字必须是「实际抓到的行数」和「本次通道的计划数」。旧写法在
        # 消息里重新调了一次 plan_items() 且漏传 channels：单通道运行一旦触发，第二个数字印的是
        # 默认双通道的计划数，排障的人会去找一个并不存在的不匹配。
        full = [{"set": "single", "kind": "single_file", "file": "f", "registered_size": None,
                 "sites": "test", "identity": ["https://a.test/f", "https://b.test/f"],
                 "probe_urls": ["https://a.test/f", "https://b.test/f"]}]
        truncated = [dict(full[0], identity=["https://a.test/f"], probe_urls=["https://a.test/f"])]
        good = FakeResponse(b"ok", 200, {})
        seen = []
        with patch.object(source_probe, "probe_plan", side_effect=[full, truncated, truncated]):
            with self.assertRaises(RuntimeError) as raised:
                source_probe.probe_all(emit=seen.append, openers={"direct": FakeChannel([good] * 2)},
                                       channels=("direct",))
        fetched = len([event for event in seen if event["phase"] == "probe_item"])
        self.assertEqual(fetched, 2)
        # 2 = 单通道实抓行数；1 = 单通道计划数。旧代码在这里得到的是双通道的 2 对 2。
        self.assertEqual(str(raised.exception), "探测条目数与计划不符：%d 对 %d" % (fetched, 1))

    def test_unreachable_sources_do_not_fail_the_run(self):
        with tempfile.TemporaryDirectory(prefix="probe_report_") as name:
            failure = urllib.error.URLError("timed out")
            report, _path, _seen, _fake = self.run_probe(Path(name), [[failure] * 25, [failure] * 25])
            self.assertEqual(report["summary"]["reachable"], 0)
            self.assertEqual(report["summary"]["items"], 50)


if __name__ == "__main__":
    unittest.main()
