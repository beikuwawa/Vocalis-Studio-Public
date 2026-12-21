"""pip 的传输通道测速选路：直连 / 代理 / 国内镜像三方测速，谁快用谁。

真实装机里 pip 装 123.6 MB 的 PySide6_Addons 曾用约一小时，而同一文件清华 TUNA 只要
约 8 秒——选路机制本身没坏，是候选集里没有快的那条。本模块用 source_probe 的现成探测
能力对官方源（files.pythonhosted.org，直连与代理两条通道）与国内镜像（只走直连）测
吞吐，谁快用谁；镜像与直连/代理共用同一个 wheel 相对路径，只换域名前缀。

供应链权衡（不是偷偷做的）：requirements.txt 没有 --require-hashes，镜像返回什么就装
什么，因此候选只收知名机构运营的 HTTPS 镜像（高校/大型云厂商）、选中的镜像必须写进
日志，且 ``VOICEWT_NO_PYPI_MIRROR=1`` 可整体跳过镜像回到「直连 vs 代理」。

与 source_probe.probe_all 的关系是并列而不是并入：独立入口，不进候选集、不进报告
``sets``。探测决不能把安装堵死：任何异常、所有候选皆不可达、皆不可测、差距不足
（SWITCH_MARGIN 噪声带内保持默认走代理），决策都必须安全回退，且 decide 永不抛。

这里的用例全部注入驱动（假 probe 行、假 opener、显式镜像表），不碰网络、不看本机
真实代理与镜像可用性。
"""

import contextlib
import io
import json
import os
import unittest
from unittest.mock import patch

from voicepack_backend import pip_transport, source_probe


def row(reachable=True, status=206, bytes_=1048576, seconds=0.2, error=None):
    """probe_source 行的形状；默认 1 MiB / 0.2 s ≈ 5.0 MB/s（直连量级）。"""
    return {"reachable": reachable, "answered": status is not None, "status": status,
            "range_ok": True, "bytes": bytes_, "seconds": seconds, "error": error}


class FakeProbe:
    """按调用序返回预设行；调用序 = 候选序（direct、proxy、mirror:tuna、mirror:aliyun…）。"""

    def __init__(self, rows, error=None):
        self.rows = list(rows)
        self.error = error
        self.calls = []

    def __call__(self, open_url, url, kind, registered_size, **kwargs):
        self.calls.append({"open_url": open_url, "url": url, "kind": kind,
                           "registered_size": registered_size, **kwargs})
        if self.error is not None:
            raise self.error
        return self.rows[len(self.calls) - 1]


DIRECT = object()
PROXY = object()
OFFICIAL_ONLY = []


def decide(rows=None, probe=None, openers=None, mirrors=OFFICIAL_ONLY, **kwargs):
    probe = probe or FakeProbe(rows or [])
    return (probe,
            pip_transport.decide(openers=openers or {"direct": DIRECT, "proxy": PROXY},
                                 probe=probe, mirrors=mirrors, **kwargs))


class OfficialChannelTests(unittest.TestCase):
    """官方两通道（direct / proxy）的行为保持不变——镜像只是追加候选。"""

    def test_direct_faster_route_wins_and_names_the_no_proxy_hosts(self):
        # 本机实测量级：直连 5.8 MB/s 对 环境变量代理 13.5 kB/s。
        probe, decision = decide([
            row(seconds=0.18),                       # direct: 1 MiB / 0.18 s ≈ 5.8 MB/s
            row(bytes_=47104, seconds=3.5),          # proxy: ≈ 13.5 kB/s
        ])
        self.assertEqual(decision["decision"], "direct")
        self.assertIn("files.pythonhosted.org", decision["no_proxy_hosts"])
        self.assertIn("pypi.org", decision["no_proxy_hosts"])
        self.assertEqual(decision["index_url"], "", "只有 mirror 决策才给 index_url")

    def test_proxy_faster_route_keeps_the_default(self):
        # 反向机器：直连被掐到 50 kB/s，代理是加速通道。
        probe, decision = decide([
            row(bytes_=175000, seconds=3.5),         # direct ≈ 50 kB/s
            row(seconds=0.5),                        # proxy ≈ 2.1 MB/s
        ])
        self.assertEqual(decision["decision"], "proxy")
        self.assertEqual(decision["no_proxy_hosts"], "")

    def test_marginal_difference_keeps_the_default(self):
        # 差距在噪声带内（< 1.1 倍：5.52 MB/s 对 5.24 MB/s）时不换道：换道是行为变化，
        # 必须明显更快才值得。
        probe, decision = decide([row(seconds=0.20), row(seconds=0.19)])
        self.assertEqual(decision["decision"], "proxy", decision["reason"])

    def test_only_direct_reachable_switches_to_direct(self):
        probe, decision = decide([row(), row(reachable=False, status=None, error="refused")])
        self.assertEqual(decision["decision"], "direct")
        self.assertFalse(decision["reachable"]["proxy"])

    def test_only_proxy_reachable_keeps_the_default(self):
        probe, decision = decide([row(reachable=False, status=None, error="refused"), row()])
        self.assertEqual(decision["decision"], "proxy")

    def test_neither_channel_reachable_falls_back_to_proxy(self):
        probe, decision = decide([
            row(reachable=False, status=None, error="unreachable"),
            row(reachable=False, status=None, error="unreachable"),
        ])
        self.assertEqual(decision["decision"], "proxy")
        self.assertEqual(decision["no_proxy_hosts"], "")
        self.assertIn("按原行为", decision["reason"])

    def test_a_probe_crash_falls_back_instead_of_raising(self):
        probe, decision = decide(probe=FakeProbe([], error=RuntimeError("boom")))
        self.assertEqual(decision["decision"], "proxy")
        self.assertIn("探测不可用", decision["reason"])

    def test_a_missing_channel_implementation_falls_back_instead_of_raising(self):
        probe, decision = decide(openers={"proxy": PROXY})
        self.assertEqual(decision["decision"], "proxy")
        self.assertIn("探测不可用", decision["reason"])

    def test_unmeasurable_direct_rate_keeps_the_default(self):
        # 直连可达但一个字节都没读出来（seconds 也为 0）：没有可比的速率就别换道。
        probe, decision = decide([row(bytes_=0, seconds=0.0), row()])
        self.assertEqual(decision["decision"], "proxy", decision["reason"])

    def test_official_channels_are_probed_in_a_fixed_order(self):
        probe, _ = decide([row(), row()])
        self.assertEqual([call["open_url"] for call in probe.calls], [DIRECT, PROXY])
        self.assertEqual([call["url"] for call in probe.calls],
                         [pip_transport.SAMPLE_URL] * 2)


class MirrorTests(unittest.TestCase):
    TUNA = {"name": "tuna", "index_url": "https://pypi.tuna.tsinghua.edu.cn/simple",
            "packages_prefix": "https://pypi.tuna.tsinghua.edu.cn/packages/"}
    ALIYUN = {"name": "aliyun", "index_url": "https://mirrors.aliyun.com/pypi/simple",
              "packages_prefix": "https://mirrors.aliyun.com/pypi/packages/"}

    def test_the_fastest_mirror_wins_with_its_index_url(self):
        # 任务实测：官方直连 95 kB/s、代理 64 kB/s、TUNA 16.2 MB/s、阿里云 1.3 MB/s。
        probe, decision = decide([
            row(bytes_=12288, seconds=3.5),          # direct ≈ 3.5 kB/s（慢源日）
            row(bytes_=8192, seconds=3.5),           # proxy 更慢
            row(seconds=0.065),                      # tuna ≈ 16 MB/s
            row(bytes_=85900, seconds=3.5),          # aliyun ≈ 1.3 MB/s... 按 24532 字节/3.5s 换算
        ], mirrors=[self.TUNA, self.ALIYUN])
        self.assertEqual(decision["decision"], "mirror")
        self.assertEqual(decision["index_url"], self.TUNA["index_url"])
        self.assertEqual(decision["no_proxy_hosts"], "", "镜像决策不得同时旁路官方主机")
        self.assertGreater(decision["rates_bps"]["mirror:tuna"], 10 * 1024 * 1024)

    def test_mirror_probes_reuse_the_wheel_relative_path_over_the_direct_channel(self):
        probe, decision = decide([row(), row(), row(), row()],
                                 mirrors=[self.TUNA, self.ALIYUN])
        relative = pip_transport.SAMPLE_URL.split("/packages/", 1)[1]
        self.assertEqual([call["url"] for call in probe.calls],
                         [pip_transport.SAMPLE_URL, pip_transport.SAMPLE_URL,
                          self.TUNA["packages_prefix"] + relative,
                          self.ALIYUN["packages_prefix"] + relative])
        # 镜像只走直连通道：open_url 与 direct 候选同一位。
        self.assertIs(probe.calls[2]["open_url"], DIRECT)
        self.assertIs(probe.calls[3]["open_url"], DIRECT)

    def test_an_unreachable_mirror_is_skipped_without_blocking_others(self):
        probe, decision = decide([
            row(seconds=0.18),                       # direct 5.8 MB/s
            row(reachable=False, status=None, error="refused"),
            row(reachable=False, status=None, error="404"),
            row(seconds=0.5),                        # aliyun 2.1 MB/s
        ], mirrors=[self.TUNA, self.ALIYUN])
        self.assertEqual(decision["decision"], "direct", decision["reason"])
        self.assertTrue(decision["reachable"]["mirror:aliyun"])
        self.assertFalse(decision["reachable"]["mirror:tuna"])

    def test_a_near_tie_between_mirror_and_proxy_keeps_the_default(self):
        # 镜像只快 3%：换镜像引入第三方信任，噪声带内不值。
        probe, decision = decide([
            row(reachable=False, status=None, error="refused"),
            row(seconds=0.19),                       # proxy 5.5 MB/s
            row(seconds=0.185),                      # tuna ≈ 5.7 MB/s（差距 < 1.1 倍）
        ], mirrors=[self.TUNA])
        self.assertEqual(decision["decision"], "proxy", decision["reason"])

    def test_the_only_reachable_candidate_wins_even_if_it_is_a_mirror(self):
        # 官方两通道都死了、只剩镜像：用镜像，别把安装堵死。
        probe, decision = decide([
            row(reachable=False, status=None, error="refused"),
            row(reachable=False, status=None, error="refused"),
            row(seconds=0.065),
        ], mirrors=[self.TUNA])
        self.assertEqual(decision["decision"], "mirror")
        self.assertEqual(decision["index_url"], self.TUNA["index_url"])

    def test_the_kill_switch_skips_mirror_candidates_entirely(self):
        probe = FakeProbe([row(), row()])
        with patch.dict(os.environ, {"VOICEWT_NO_PYPI_MIRROR": "1"}):
            decision = pip_transport.decide(openers={"direct": DIRECT, "proxy": PROXY},
                                            probe=probe)
        self.assertEqual(len(probe.calls), 2, "禁用开关下不得探测任何镜像")
        self.assertIn(decision["decision"], ("direct", "proxy"))

    def test_mirrors_default_to_the_builtin_list_and_honor_the_kill_switch(self):
        probe = FakeProbe([row()] * (2 + len(pip_transport.MIRRORS)))
        decision = pip_transport.decide(openers={"direct": DIRECT, "proxy": PROXY}, probe=probe)
        self.assertEqual(len(probe.calls), 2 + len(pip_transport.MIRRORS))
        self.assertIn(decision["decision"], ("direct", "proxy", "mirror"))

    def test_mirrors_are_well_known_https_only(self):
        for mirror in pip_transport.MIRRORS:
            self.assertTrue(mirror["index_url"].startswith("https://"), mirror)
            self.assertTrue(mirror["packages_prefix"].startswith("https://"), mirror)
            self.assertTrue(mirror["index_url"].endswith("/simple"), mirror)
        names = [mirror["name"] for mirror in pip_transport.MIRRORS]
        self.assertEqual(len(names), len(set(names)), "镜像名不得重复（rates_bps 以此为键）")


class ContractTests(unittest.TestCase):
    """硬约束与耗时刻顶在代码常量上的落点。"""

    def test_probe_measures_the_wheel_host_with_the_single_file_kind(self):
        probe, _ = decide([row(), row()])
        for call in probe.calls:
            self.assertEqual(call["kind"], "single_file")
            self.assertIsNone(call["registered_size"])

    def test_sample_url_is_the_pinned_requirements_wheel(self):
        # 123578170 字节 = PySide6_Addons 6.7.3 win_amd64，requirements.txt 传递依赖里
        # pip 真正要下的最大文件；URL 是 PyPI 的永久地址，404 时走回退而不是换 URL。
        self.assertTrue(pip_transport.SAMPLE_URL.endswith(
            "PySide6_Addons-6.7.3-cp39-abi3-win_amd64.whl"), pip_transport.SAMPLE_URL)

    def test_the_two_official_channels_come_from_source_probe_channel_openers(self):
        seen = []

        def fake_probe(open_url, url, kind, registered_size, **kwargs):
            seen.append(open_url)
            return row()

        with patch.object(source_probe, "channel_openers",
                          return_value={"direct": DIRECT, "proxy": PROXY}):
            pip_transport.decide(probe=fake_probe, mirrors=[])
        self.assertEqual(seen, [DIRECT, PROXY])

    def test_the_one_mib_cap_replaces_the_64k_default(self):
        # 64 KB 在 5.8 MB/s 下 11 ms 就读完，还停在 TCP 慢启动里，区分度不够。
        self.assertGreaterEqual(pip_transport.BYTE_CAP, 1024 * 1024)
        self.assertNotEqual(pip_transport.BYTE_CAP, source_probe.BYTE_CAP)
        probe, _ = decide([row(), row()], cap=2 * 1024 * 1024)
        for call in probe.calls:
            self.assertEqual(call["cap"], 2 * 1024 * 1024)

    def test_the_worst_case_stays_inside_the_total_budget(self):
        # 每个 item 最坏 socket_timeout（连接黑洞）+ deadline（慢滴读），候选串行：
        # 官方两通道 + 全部镜像。加镜像后预算放宽到 30 秒，最坏情形必须仍被封顶。
        worst = (2 + len(pip_transport.MIRRORS)) * (pip_transport.SOCKET_TIMEOUT
                                                    + pip_transport.ITEM_DEADLINE)
        self.assertLessEqual(worst, pip_transport.TOTAL_BUDGET)
        self.assertLessEqual(pip_transport.TOTAL_BUDGET, 30.0)
        self.assertGreater(len(pip_transport.MIRRORS), 0, "镜像候选不能是空的")
        probe, _ = decide([row()] * (2 + len(pip_transport.MIRRORS)))
        for call in probe.calls:
            self.assertEqual(call["socket_timeout"], pip_transport.SOCKET_TIMEOUT)
            self.assertEqual(call["deadline"], pip_transport.ITEM_DEADLINE)


class CliTests(unittest.TestCase):
    def test_stdout_is_one_machine_readable_line_and_diagnostics_go_to_stderr(self):
        # 本机实测量级：直连 5.8 MB/s（1 MiB / 0.18 s）对慢代理 13.5 kB/s。
        probe = FakeProbe([row(seconds=0.18), row(bytes_=47104, seconds=3.5)])
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = pip_transport.main([], probe=probe, openers={"direct": DIRECT, "proxy": PROXY},
                                      mirrors=[])
        self.assertEqual(code, 0)
        lines = [line for line in stdout.getvalue().splitlines() if line]
        self.assertEqual(len(lines), 1, stdout.getvalue())
        decision = json.loads(lines[0])
        self.assertEqual(decision["decision"], "direct")
        for field in ("no_proxy_hosts", "index_url", "reason", "rates_bps", "reachable", "elapsed"):
            self.assertIn(field, decision)
        self.assertTrue(stderr.getvalue(), "诊断信息必须走 stderr")

    def test_a_mirror_decision_names_the_index_in_the_machine_line(self):
        tuna = {"name": "tuna", "index_url": "https://pypi.tuna.tsinghua.edu.cn/simple",
                "packages_prefix": "https://pypi.tuna.tsinghua.edu.cn/packages/"}
        probe = FakeProbe([row(bytes_=12288, seconds=3.5), row(bytes_=8192, seconds=3.5),
                           row(seconds=0.065)])
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = pip_transport.main([], probe=probe, openers={"direct": DIRECT, "proxy": PROXY},
                                      mirrors=[tuna])
        self.assertEqual(code, 0)
        decision = json.loads([line for line in stdout.getvalue().splitlines() if line][0])
        self.assertEqual(decision["decision"], "mirror")
        self.assertEqual(decision["index_url"], tuna["index_url"])

    def test_the_cli_survives_a_total_probe_failure_with_the_fallback_line(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = pip_transport.main([], probe=FakeProbe([], error=OSError("no net")),
                                      openers={"direct": DIRECT, "proxy": PROXY}, mirrors=[])
        self.assertEqual(code, 0)
        decision = json.loads([line for line in stdout.getvalue().splitlines() if line][0])
        self.assertEqual(decision["decision"], "proxy")
        self.assertEqual(decision["no_proxy_hosts"], "")
        self.assertEqual(decision["index_url"], "")


if __name__ == "__main__":
    unittest.main()
