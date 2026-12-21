"""Speed-based transport selection for the one download path source_probe does not rank: pip.

真实装机里 pip 装 123.6 MB 的 ``PySide6_Addons`` 用了约一小时，而同一文件清华 TUNA
只要约 8 秒——选路机制没坏，是候选集里没有快的那条。官方直连会随时段剧烈波动（深夜
5.8 MB/s、白天 95 kB/s），国内镜像稳定得多。这里复用 source_probe 的现成探测能力，
对三组候选测吞吐，谁快用谁：官方源（``files.pythonhosted.org``，direct 与 proxy 两条
通道）+ 国内镜像（只走直连——国内镜像走代理反而绕远）。两个镜像的包路径结构与官方
一致（``/packages/<hash>/<文件名>``），所以共用同一个 wheel 相对路径、只换域名前缀。

与 ``source_probe.probe_all`` 的关系是并列而不是并入：独立入口、独立函数，不进候选集、
不进报告 ``sets``——候选集合一变，``set_fingerprint`` 与 ``plan_items(channels)`` 的
条目数校验都会跟着变，已生成的 ``source_selection.json`` 指纹就会失配。

机制上 direct 的换道只有一条路可靠：进程级 ``NO_PROXY``。``--proxy ''`` 不行——pip 的
``req_command.py`` 只认真值（``if options.proxy:``），空字符串压不过环境变量代理，而
PowerShell 5.1 还会把空参数整个吞掉；``NO_PROXY`` 在 pip 内置 requests 的
``should_bypass_proxies`` 里最先被查，同时压过环境变量代理与注册表系统代理，且只作用于
拿到这个值的那个进程。mirror 的换道是给 pip 传 ``-i <index_url>``：命令行参数不受
``--isolated`` 影响（已实测）。

供应链权衡（明说，不偷偷做）：requirements.txt 没有 ``--require-hashes``，镜像返回
什么 pip 就装什么。因此候选只收知名机构运营的 HTTPS 镜像（高校/大型云厂商），选中
的镜像必须写进日志（install.ps1 打 ``using mirror <url>``），且设
``VOICEWT_NO_PYPI_MIRROR=1`` 可整体跳过镜像候选、回到「直连 vs 代理」。

兜底：所有候选都不可达、速率都不可测、差距落在噪声带内（winner 不足 runner 的
``SWITCH_MARGIN`` 倍时保持默认走代理）、或探测本身出错时，决策一律安全回退，
``decide`` 永不抛。最坏耗时按「连接黑洞 + 慢滴读」逐候选封顶，串行总和不超过
``TOTAL_BUDGET``，探测本身不会变成新的卡顿点。

Run: ``.venv\\Scripts\\python.exe -m voicepack_backend.pip_transport``
"""
import json
import os
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "voicepack_backend"

from . import source_probe

# PyPI 的文件地址一经发布永不改变（旧版本文件也一直保留），所以钉一条真实样本即可；它
# 恰好是 requirements.txt（PySide6==6.7.3）传递依赖里 pip 真正要下的最大文件——探测
# 测的就是装机时最疼的那一段。若某天它真的 404，所有候选一起不可达，决策走回退而不是
# 换 URL：样本不存在时任何"换一个测"都是在测另一台 CDN 的心情。镜像与官方共用同一
# 相对路径（/packages/<hash>/<文件名> 结构一致），只换域名前缀。
SAMPLE_URL = ("https://files.pythonhosted.org/packages/3e/ca/"
              "1b34d0785298f86bed27582103760f67f7f78d9e2006405e256e9c770993/"
              "PySide6_Addons-6.7.3-cp39-abi3-win_amd64.whl")
SAMPLE_RELATIVE = SAMPLE_URL.split("/packages/", 1)[1]
# 供应链权衡的落点：只收知名机构运营、长期稳定、HTTPS 的镜像（清华 TUNA＝高校，
# 阿里云＝大型云厂商）。不接受 http、不接受来路不明的地址；name 是 rates_bps 的键，
# 不得重复。镜像只走直连通道测量。
MIRRORS = (
    {"name": "tuna", "index_url": "https://pypi.tuna.tsinghua.edu.cn/simple",
     "packages_prefix": "https://pypi.tuna.tsinghua.edu.cn/packages/"},
    {"name": "aliyun", "index_url": "https://mirrors.aliyun.com/pypi/simple",
     "packages_prefix": "https://mirrors.aliyun.com/pypi/packages/"},
)
NO_MIRROR_ENV = "VOICEWT_NO_PYPI_MIRROR"
# direct 胜出时交给 pip 进程的主机清单：wheel 从 files.pythonhosted.org 下，索引元数据
# 在 pypi.org，只旁路前者会让后者继续走慢代理，123 MB 省下来、几 KB 的元数据照样卡死。
# mirror 决策不旁路任何主机（镜像域名不在清单里，按正常路由走）。
NO_PROXY_HOSTS = "pypi.org,files.pythonhosted.org"
# 64 KB（source_probe.BYTE_CAP）在 5.8 MB/s 下 11 ms 读完，还停在 TCP 慢启动里，测出的
# 速率区分不开 5.8 MB/s 与 35 kB/s 差四百倍的场景；1 MiB 让快通道读满约 0.2 秒，慢通道
# 则由 deadline 截断——速率照样可比。
BYTE_CAP = 1048576
SOCKET_TIMEOUT = 3.5
ITEM_DEADLINE = 3.5
# 最坏情形 = 每个候选 socket_timeout（连接黑洞）+ deadline（慢滴读），全部串行：
# 官方两通道 + 全部镜像。镜像在 16 MB/s 下 1 MiB 瞬间读完，主要耗时来自慢候选撞
# deadline；4 候选 × 7 秒 = 28 秒 ≤ 30。
TOTAL_BUDGET = 30.0
# 换道是行为变化，赢家必须明显更快才值得：差距落在 10% 噪声带内时保持默认（走代理）。
# 对镜像这条同样成立——只快 3% 就引入第三方信任，不值。
SWITCH_MARGIN = 1.1


def active_mirrors():
    """禁用开关（VOICEWT_NO_PYPI_MIRROR=1）整体跳过镜像候选，回到官方两通道。"""
    disabled = os.environ.get(NO_MIRROR_ENV, "").strip().lower() not in ("", "0", "false")
    return () if disabled else MIRRORS


def _rate(row):
    """字节/秒；读不到字节或时间不可信时返回 None（没有可比的速率）。"""
    seconds = row.get("seconds") or 0
    if seconds > 0 and row.get("bytes"):
        return row["bytes"] / seconds
    return None


def _describe_rate(rate):
    if rate is None:
        return "不可测"
    if rate >= 1048576:
        return "%.1f MB/s" % (rate / 1048576)
    return "%.0f kB/s" % (rate / 1024)


def _decision(kind, reason, rates, reachable, url, cap, started, log, index_url=""):
    record = {"decision": kind,
              "no_proxy_hosts": NO_PROXY_HOSTS if kind == "direct" else "",
              "index_url": index_url if kind == "mirror" else "",
              "reason": reason, "rates_bps": rates, "reachable": reachable,
              "url": url, "cap": cap,
              "elapsed": round(time.monotonic() - started, 2)}
    if log:
        log("pip 传输决策：%s（%s）" % (kind, reason))
    return record


def decide(openers=None, probe=None, url=SAMPLE_URL, mirrors=None, cap=BYTE_CAP,
           socket_timeout=SOCKET_TIMEOUT, deadline=ITEM_DEADLINE, log=None):
    """测全部候选的吞吐，返回决策 dict；任何失败都安全回退，永不抛。

    ``mirrors`` 缺省取 :func:`active_mirrors`（内建表，受 ``VOICEWT_NO_PYPI_MIRROR``
    开关控制）；镜像只走 ``openers["direct"]`` 测量。返回的 ``no_proxy_hosts`` 只在
    ``decision == "direct"`` 时非空、``index_url`` 只在 ``decision == "mirror"`` 时
    非空——调用方据此决定设 NO_PROXY 还是传 ``-i``，其余情况什么都不用做。
    """
    started = time.monotonic()
    if mirrors is None:
        mirrors = active_mirrors()
    rates, reachable = {}, {}
    rows = {}
    try:
        openers = openers or source_probe.channel_openers()
        probe = probe or source_probe.probe_source
        candidates = [("direct", openers["direct"], url),
                      ("proxy", openers["proxy"], url)]
        candidates += [("mirror:" + mirror["name"], openers["direct"],
                        mirror["packages_prefix"] + SAMPLE_RELATIVE)
                       for mirror in mirrors]
        for name, opener, probe_url in candidates:
            # kind 固定 "single_file"：CDN 不一定配合 "file" 要求的 206 + Content-Range
            # 起点 0，single_file 认 200/206，稳。
            rows[name] = probe(opener, probe_url, "single_file", None, cap=cap,
                               socket_timeout=socket_timeout, deadline=deadline)
            rates[name] = _rate(rows[name])
            reachable[name] = bool(rows[name].get("reachable"))
            if log:
                log("通道 %s：%s，%d 字节 / %s 秒%s" % (
                    name, "可达" if reachable[name] else "不可达",
                    rows[name].get("bytes") or 0, rows[name].get("seconds"),
                    "（%s）" % rows[name]["error"] if rows[name].get("error") else ""))
    except Exception as exc:  # 探测本身失败也必须给出可用的决策，绝不能堵死安装。
        return _decision("proxy", "探测不可用（%s），按原行为走代理" % exc, {},
                         {}, url, cap, started, log)
    if not any(reachable.values()):
        errors = "、".join("%s: %s" % (name, rows[name].get("error") or "未知")
                           for name in reachable if not reachable[name])
        return _decision("proxy", "所有候选都不可达（%s），按原行为走代理" % errors,
                         rates, reachable, url, cap, started, log)
    ranked = sorted((name for name in reachable if reachable[name]
                     and rates[name] is not None), key=lambda name: rates[name], reverse=True)
    if not ranked:
        return _decision("proxy", "可达候选都没有可测的吞吐，按原行为走代理",
                         rates, reachable, url, cap, started, log)
    summary = "、".join("%s %s" % (name, _describe_rate(rates[name]))
                        for name in sorted(reachable, key=lambda name: not reachable[name]))
    if len(ranked) > 1 and rates[ranked[0]] < rates[ranked[1]] * SWITCH_MARGIN:
        return _decision("proxy", "最快候选与次快差距不足（%s），保持默认走代理" % summary,
                         rates, reachable, url, cap, started, log)
    winner = ranked[0]
    if winner.startswith("mirror:"):
        index_url = next(mirror["index_url"] for mirror in mirrors
                         if "mirror:" + mirror["name"] == winner)
        return _decision("mirror", "镜像明显更快（%s），改用镜像索引" % summary,
                         rates, reachable, url, cap, started, log, index_url=index_url)
    return _decision(winner, "赢家明显更快（%s）" % summary,
                     rates, reachable, url, cap, started, log)


def main(argv=None, probe=None, openers=None, mirrors=None):
    """stdout 只打一行机器可读 JSON，诊断走 stderr；退出码恒为 0。

    install.ps1 取 stdout 末行 ``ConvertFrom-Json``，按 ``decision`` 读
    ``no_proxy_hosts``（direct）或 ``index_url``（mirror）；本函数在任何探测结果下都
    不抛不退非零，解析不到结果属于脚本侧的 try/catch 兜底，而不是这里的信号。
    """

    def log(text):
        print(text, file=sys.stderr, flush=True)

    try:
        record = decide(probe=probe, openers=openers, mirrors=mirrors, log=log)
    except Exception as exc:  # decide 不该抛；这层兜底保证 stdout 永远有一行可解析的结果。
        record = {"decision": "proxy", "no_proxy_hosts": "", "index_url": "",
                  "reason": "探测不可用（%s），按原行为走代理" % exc,
                  "rates_bps": {}, "reachable": {},
                  "url": "", "cap": 0, "elapsed": None}
    print(json.dumps(record, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
