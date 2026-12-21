"""source_selection 契约文件的畸形输入分支：规则一律是「忽略 + 告警」，绝不抛。

这个模块是下载源选择的唯一读取者，设计契约写在 docstring 里：一个陈旧或手工改坏的选择
文件必须**没有能力**让一次安装失败。所以上面每一条拒绝路径都必须落到「按内置顺序下载」
并留下一条用户可见的告警，而不是异常。这些分支此前一条都没被执行到过。
另外钉住 https-only 调度守卫与 `_direct_opener()` 的进程内单例。
"""

import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from voicepack_backend import source_selection as ss
from voicepack_backend.source_selection import Selection, _Warner, set_fingerprint


class Sink(list):
    """告警收集器：既是 _Warner 的 sink，又能直接断言收到的文案。"""

    def warner(self):
        return _Warner(self.append)


class SelectionReaderTests(unittest.TestCase):
    def setUp(self):
        ss.deactivate()
        self.addCleanup(ss.deactivate)
        temporary = TemporaryDirectory(prefix="voicewt source selection ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.now = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)

    def write_raw(self, payload, name="selection.json"):
        path = self.root / name
        path.write_text(payload if isinstance(payload, str) else json.dumps(payload), encoding="utf-8")
        return path

    def valid_file(self, selections):
        return self.write_raw({"schema_version": ss.SCHEMA_VERSION,
                               "created_at": self.now.isoformat(), "selections": selections})

    def test_channel_for_without_any_channel_returns_none(self):
        # 101：没有任何通道映射时，channel_for 必须直接给 None（调用点据此保持原传输）。
        self.assertEqual(Selection().channels, {})
        self.assertIsNone(Selection().channel_for("https://a.test/x"))
        self.assertIsNone(Selection({"fp": {"order": ["https://a.test/x"]}}).channel_for("https://a.test/x"))

    def test_created_at_that_is_missing_or_blank_cannot_judge_freshness(self):
        for value in (None, "", "   ", 123, ["2026-10-01"]):
            with self.subTest(value=value):
                age, reason = ss._created_age_days(value, self.now)
                self.assertIsNone(age)
                self.assertEqual(reason, "created_at 缺失或不是字符串")

    def test_created_at_that_is_not_ISO_8601_is_reported_with_the_offending_value(self):
        age, reason = ss._created_age_days("上个星期三", self.now)
        self.assertIsNone(age)
        self.assertIn("created_at 无法按 ISO-8601 解析", reason)
        self.assertIn("上个星期三", reason)

    def test_channels_that_is_not_an_object_drops_only_the_channel_half(self):
        warned = Sink()
        self.assertEqual(ss._clean_channels({}, "a-fingerprint", "proxy", warned.warner()), {})
        self.assertEqual(list(warned), ["指纹 a-fingerprint 的 channels 不是对象，本条目不采用通道"])

    def test_entry_that_is_not_an_object_is_dropped_whole(self):
        warned = Sink()
        fingerprint = "deadbeefdeadbeefdeadbeef"
        self.assertEqual(ss._clean_entry(fingerprint, ["not", "a", "dict"], warned.warner()), {})
        self.assertEqual(list(warned), ["指纹 %s 的条目不是对象，已丢弃" % fingerprint[:12]])

    def test_missing_or_non_object_selections_falls_back_to_builtin_order(self):
        for value in (None, [], "selections", 7):
            with self.subTest(value=value):
                warned = Sink()
                self.assertEqual(ss._clean_selections(value, warned.warner()), {})
                self.assertEqual(list(warned), ["selections 缺失或不是对象，本批按内置顺序下载"])

    def test_a_fingerprint_key_that_is_not_a_string_is_skipped_not_fatal(self):
        # JSON 对象在 Python 里键必为字符串，但 _clean_selections 也被内部构造调用；
        # 这条用例钉住「不是字符串就跳过该条并告警」而不是整份文件报废。
        warned = Sink()
        urls = ["https://a.test/x", "https://b.test/x"]
        result = ss._clean_selections({7: {"order": urls}, set_fingerprint(urls): {"order": list(reversed(urls))}},
                                      warned.warner())
        self.assertIn("指纹 7 不是字符串，该条目已丢弃", list(warned))
        self.assertEqual(len(result), 1, "同批里合法条目必须照常保留")

    def test_a_top_level_json_list_is_ignored_entirely(self):
        warned = Sink()
        selection = ss.load(self.write_raw(["not", "a", "dict"]), now=self.now, warn=warned.append)
        self.assertIn("顶层不是 JSON 对象，整个文件忽略", list(warned))
        self.assertEqual(selection.entries, {})
        self.assertEqual(selection.channels, {})
        # 忽略之后必须仍能正常回答两个问题，且答的是「按内置顺序」。
        urls = ["https://a.test/x", "https://b.test/x"]
        self.assertEqual(selection.order_for(urls), urls)

    def test_direct_opener_is_built_once_and_reused(self):
        # 248/251/252：进程内单例。它只是把自己从系统代理里摘出来，不读也不写系统配置。
        saved = ss._DIRECT_OPENER
        self.addCleanup(lambda: setattr(ss, "_DIRECT_OPENER", saved))
        ss._DIRECT_OPENER = None
        built = []
        real = ss.build_opener

        def counting(*args, **kwargs):
            built.append(args)
            return real(*args, **kwargs)

        with patch.object(ss, "build_opener", counting):
            first = ss._direct_opener()
            second = ss._direct_opener()
        self.assertEqual(len(built), 1, "单例只应构造一次")
        self.assertIs(first, second)


class TransportSchedulingGuardTests(unittest.TestCase):
    def setUp(self):
        ss.deactivate()
        self.addCleanup(ss.deactivate)

    def test_a_scheduled_http_candidate_is_refused_before_any_socket_is_opened(self):
        # 270：本模块调度的候选全是钉值的 https 地址；非 https 一律显式拒绝，
        # 而不是悄悄走 urllib（那会把钉值字节放到明文通道上）。
        urls = ["https://a.test/x", "https://b.test/x"]
        fingerprint = set_fingerprint(urls)
        selection = Selection({fingerprint: {"order": urls,
                                            "channels": {url: "direct" for url in urls}}})
        ss.activate(selection)
        open_url = ss.active_opener()
        self.assertIsNotNone(open_url)
        with self.assertRaises(ValueError) as caught:
            open_url("http://a.test/x")
        self.assertIn("下载候选仅允许 https", str(caught.exception))
        self.assertIn("http://a.test/x", str(caught.exception))

    def test_the_https_guard_uses_full_url_when_the_request_object_carries_one(self):
        class Request:
            full_url = "http://a.test/x"

        urls = ["https://a.test/x"]
        selection = Selection({set_fingerprint(urls): {"channels": {urls[0]: "proxy"}}})
        ss.activate(selection)
        open_url = ss.active_opener()
        with self.assertRaises(ValueError) as caught:
            open_url(Request())
        self.assertIn("下载候选仅允许 https", str(caught.exception))

    def test_with_nothing_activated_the_transport_call_is_unchanged(self):
        # 这是「默认关闭」的契约：不激活时 active_opener() 给 None，
        # 调用点的 `open_url or urllib.request.urlopen` 就走今天同一个函数。
        self.assertIsNone(ss.active_opener())
        urls = ["https://a.test/x", "https://b.test/x"]
        self.assertEqual(ss.reorder(urls), urls)
        self.assertIsNone(ss.channel_for(urls[0]))


if __name__ == "__main__":
    unittest.main()
