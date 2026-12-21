"""pip_transport 的安全回退面：吞吐不可测、以及 main 的最外层兜底。

decide 的契约写在 docstring 里——「任何失败都安全回退，永不抛」；main 的契约是「stdout 只打
一行机器可读 JSON、退出码恒为 0」，因为 install.ps1 要 ConvertFrom-Json 它。这两条兜底一旦
本身有缺陷，症状是「安装被探测堵死」，比选路选错严重得多，所以必须被执行到过。
探测全部用假 probe 与假 openers 驱动，零网络。
"""

import io
import json
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from voicepack_backend import pip_transport


class FakeChannel:
    def __init__(self, name):
        self.name = name


class ThroughputUnmeasurableTests(unittest.TestCase):
    def decide_with(self, rows):
        """用按通道分流的假 probe 驱动 decide；mirrors 显式传空，不碰本机代理开关。"""
        openers = {"direct": FakeChannel("direct"), "proxy": FakeChannel("proxy")}

        def probe(opener, url, kind, expected, **kwargs):
            return dict(rows[opener.name])

        return pip_transport.decide(openers=openers, probe=probe, mirrors=[])

    def test_reachable_channels_without_any_measurable_rate_fall_back_to_proxy(self):
        # 162：候选都可达，但一条吞吐都测不出来（bytes/seconds 缺失）→ 必须安全回退。
        row = {"reachable": True, "bytes": 0, "seconds": None, "error": "no body"}
        record = self.decide_with({"direct": row, "proxy": row})
        self.assertEqual(record["decision"], "proxy")
        self.assertIn("没有可测的吞吐", record["reason"])
        self.assertEqual(record["no_proxy_hosts"], "")
        self.assertEqual(record["index_url"], "")
        self.assertEqual(record["reachable"], {"direct": True, "proxy": True})
        self.assertEqual(record["rates_bps"], {"direct": None, "proxy": None})

    def test_a_single_unmeasurable_candidate_does_not_prevent_a_real_winner(self):
        # 反向对照：只要有一条测得出吞吐，就不该走「都不可测」这条回退。
        fast = {"reachable": True, "bytes": 1048576, "seconds": 1.0}
        record = self.decide_with({"direct": fast,
                                   "proxy": {"reachable": True, "bytes": 0, "seconds": None}})
        self.assertEqual(record["rates_bps"]["direct"], 1048576.0)
        self.assertNotIn("没有可测的吞吐", record["reason"])

    def test_no_channel_reachable_takes_the_unreachable_branch_not_this_one(self):
        row = {"reachable": False, "error": "black hole"}
        record = self.decide_with({"direct": row, "proxy": row})
        self.assertEqual(record["decision"], "proxy")
        self.assertIn("所有候选都不可达", record["reason"])


class MainSafetyNetTests(unittest.TestCase):
    def capture_main(self, decide_effect):
        buffer = io.StringIO()
        with patch.object(pip_transport, "decide", side_effect=decide_effect), \
                redirect_stdout(buffer):
            code = pip_transport.main(mirrors=[])
        return code, buffer.getvalue()

    def test_main_emits_one_parseable_json_line_even_when_decide_throws(self):
        # 192-193：decide 不该抛，但万一抛了，stdout 仍然必须是一行可解析 JSON、退出码仍是 0，
        # 否则 install.ps1 的 ConvertFrom-Json 会直接炸掉整次安装。
        code, out = self.capture_main(RuntimeError("probe exploded"))
        self.assertEqual(code, 0)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1)
        record = json.loads(lines[0])
        self.assertEqual(record["decision"], "proxy")
        self.assertIn("probe exploded", record["reason"])
        self.assertEqual(record["no_proxy_hosts"], "")
        self.assertEqual(record["index_url"], "")

    def test_main_output_is_parseable_on_the_normal_path_too(self):
        record = {"decision": "mirror", "no_proxy_hosts": "", "index_url": "https://m.test/simple",
                  "reason": "镜像明显更快", "rates_bps": {}, "reachable": {},
                  "url": "", "cap": 0, "elapsed": 0.1}
        code, out = self.capture_main(lambda **kwargs: record)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.strip()), record)


if __name__ == "__main__":
    unittest.main()
