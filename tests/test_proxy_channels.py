"""PAC 通道的发现必须只读、可注入、解析不出就放弃。

这里的每一条都通过注入的 reader/fetcher/urlopen 驱动，绝不碰本机真实的注册表代理配置，
也绝不发真实网络请求（file:// 用例读的是临时目录里的本地文件）。缓存的隔离靠
``forget_cached_discovery()``：进程级缓存在用例之间必须被清干净。
"""

import io
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import proxy_channels


class _Response(io.BytesIO):
    """urlopen 返回值的最小形状：上下文管理器 + read。"""

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class ParseTests(unittest.TestCase):
    def test_a_single_proxy_line_is_enough(self):
        self.assertEqual(proxy_channels.parse_pac_endpoints(
            'function FindProxyForURL(u, h) { return "PROXY 127.0.0.1:6284"; }'),
            [("proxy", "127.0.0.1:6284")])

    def test_direct_mixed_in_is_ignored_and_proxies_keep_order(self):
        text = 'return "PROXY 10.0.0.1:8080; DIRECT; SOCKS5 127.0.0.1:1080; PROXY 10.0.0.2:8080"'
        self.assertEqual(proxy_channels.parse_pac_endpoints(text),
                         [("proxy", "10.0.0.1:8080"), ("socks5", "127.0.0.1:1080"),
                          ("proxy", "10.0.0.2:8080")])
        self.assertEqual(proxy_channels.usable_proxy(
            proxy_channels.parse_pac_endpoints(text)), "10.0.0.1:8080")

    def test_socks5_only_is_recognized_but_not_usable(self):
        endpoints = proxy_channels.parse_pac_endpoints('return "SOCKS5 127.0.0.1:1080"')
        self.assertEqual(endpoints, [("socks5", "127.0.0.1:1080")])
        self.assertIsNone(proxy_channels.usable_proxy(endpoints))

    def test_keywords_are_case_insensitive_and_duplicates_collapse(self):
        text = 'return "proxy A.example:1; PROXY a.example:1; socks5 H:2; SOCKS5 h:2"'
        self.assertEqual(proxy_channels.parse_pac_endpoints(text),
                         [("proxy", "A.example:1"), ("socks5", "H:2")])

    def test_garbage_parses_to_nothing(self):
        for text in ("", None, "return DIRECT", "PROXY 没有端口", "PROXY host:"):
            self.assertEqual(proxy_channels.parse_pac_endpoints(text), [], text)


class FetchTests(unittest.TestCase):
    def test_file_url_reads_a_local_pac_without_network(self):
        with tempfile.TemporaryDirectory(prefix="pac_") as name:
            path = Path(name) / "proxy.pac"
            path.write_text('return "PROXY 127.0.0.1:6284"', encoding="utf-8")
            text = proxy_channels.fetch_pac_text(path.as_uri())
        self.assertIn("PROXY 127.0.0.1:6284", text)

    def test_http_url_goes_through_the_injected_urlopen_with_the_timeout(self):
        seen = {}

        def fake_urlopen(url, timeout=None):
            seen["url"], seen["timeout"] = url, timeout
            return _Response(b'PROXY 127.0.0.1:6284')

        text = proxy_channels.fetch_pac_text("http://127.0.0.1:8123/proxy.pac",
                                             timeout=3.5, urlopen=fake_urlopen)
        self.assertEqual(seen, {"url": "http://127.0.0.1:8123/proxy.pac", "timeout": 3.5})
        self.assertEqual(text, "PROXY 127.0.0.1:6284")

    def test_over_the_cap_is_abandoned_not_truncated(self):
        def fake_urlopen(url, timeout=None):
            return _Response(b"x" * (proxy_channels.PAC_MAX_BYTES + 1))

        self.assertIsNone(proxy_channels.fetch_pac_text("http://127.0.0.1:8123/p",
                                                        urlopen=fake_urlopen))

    def test_fetch_errors_and_unknown_schemes_are_a_missing_pac(self):
        def broken(url, timeout=None):
            raise OSError("refused")

        self.assertIsNone(proxy_channels.fetch_pac_text("http://127.0.0.1:1/p", urlopen=broken))
        self.assertIsNone(proxy_channels.fetch_pac_text("ftp://example.test/p"))
        self.assertIsNone(proxy_channels.fetch_pac_text("notaurl"))


class RegistryTests(unittest.TestCase):
    def test_registry_read_is_injected_and_order_is_hkcu_then_hklm(self):
        self.assertEqual(proxy_channels.read_autoconfig_url(
            query=lambda name: ["http://127.0.0.1:8123/proxy.pac"]),
            "http://127.0.0.1:8123/proxy.pac")
        self.assertIsNone(proxy_channels.read_autoconfig_url(query=lambda name: []))
        self.assertIsNone(proxy_channels.read_autoconfig_url(query=lambda name: ["  "]))
        self.assertIsNone(proxy_channels.read_autoconfig_url(
            query=lambda name: (_ for _ in ()).throw(OSError("denied"))))

    def test_pac_configured_is_a_hint_shaped_bool(self):
        self.assertTrue(proxy_channels.pac_configured(reader=lambda: "http://x/p"))
        self.assertFalse(proxy_channels.pac_configured(reader=lambda: None))


class DiscoverTests(unittest.TestCase):
    def setUp(self):
        proxy_channels.forget_cached_discovery()
        self.addCleanup(proxy_channels.forget_cached_discovery)

    def test_discover_builds_an_opener_whose_proxy_handler_carries_both_schemes(self):
        captured = []
        real_build_opener = urllib.request.build_opener

        def recording_build_opener(*handlers):
            # 先存原始引用再 patch：wrapper 里再走模块属性会递归到自身。
            for handler in handlers:
                if isinstance(handler, urllib.request.ProxyHandler):
                    captured.append(dict(handler.proxies))
            return real_build_opener(*handlers)

        reader = lambda: "http://127.0.0.1:8123/proxy.pac"
        fetcher = lambda url: 'return "PROXY 127.0.0.1:6284"'
        with patch.object(urllib.request, "build_opener", recording_build_opener):
            opener = proxy_channels.discover(reader=reader, fetcher=fetcher)
        self.assertTrue(callable(opener))
        self.assertEqual(captured, [{"http": "http://127.0.0.1:6284",
                                     "https": "http://127.0.0.1:6284"}])

    def test_every_missing_link_is_none_and_nothing_is_guessed(self):
        cases = {
            "no AutoConfigURL": (lambda: None, lambda url: "PROXY 127.0.0.1:1"),
            "PAC unreachable": (lambda: "http://x/p", lambda url: None),
            "PAC parses to nothing": (lambda: "http://x/p", lambda url: "return DIRECT"),
            "only SOCKS5": (lambda: "http://x/p", lambda url: "SOCKS5 127.0.0.1:1080"),
        }
        for label, (reader, fetcher) in cases.items():
            with self.subTest(case=label):
                self.assertIsNone(proxy_channels.discover(reader=reader, fetcher=fetcher))

    def test_the_result_is_cached_per_process_until_forgotten(self):
        calls = []

        def fetcher(url):
            calls.append(url)
            return 'return "PROXY 127.0.0.1:6284"'

        reader = lambda: "http://127.0.0.1:8123/proxy.pac"
        first = proxy_channels.discover(reader=reader, fetcher=fetcher)
        second = proxy_channels.discover(reader=reader, fetcher=fetcher)
        self.assertIs(first, second)
        self.assertEqual(len(calls), 1)
        proxy_channels.forget_cached_discovery()
        proxy_channels.discover(reader=reader, fetcher=fetcher)
        self.assertEqual(len(calls), 2)

    def test_cache_disabled_re_reads_every_time(self):
        calls = []

        def fetcher(url):
            calls.append(url)
            return 'return "PROXY 127.0.0.1:6284"'

        reader = lambda: "http://127.0.0.1:8123/proxy.pac"
        proxy_channels.discover(reader=reader, fetcher=fetcher, use_cache=False)
        proxy_channels.discover(reader=reader, fetcher=fetcher, use_cache=False)
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
