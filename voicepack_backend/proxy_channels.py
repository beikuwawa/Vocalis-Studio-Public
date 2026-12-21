"""只读的 PAC 发现：给 Watt Toolkit 的 PAC 模式补第三条下载通道。

CPython 的 ``urllib.request.getproxies_registry()`` 只读 ``ProxyEnable``/``ProxyServer``，
从不读 ``AutoConfigURL``——加速器切到 PAC 模式时，探测与下载都看不见代理，请求静默直连，
而 Watt 其实正在正常工作。这里把 AutoConfigURL 读出来、取回 PAC 文本、用正则抽出代理端点，
在【进程内】构造 ``ProxyHandler``。

三条边界（都是有意的）：

* 只读。注册表、系统与用户代理配置一个字节都不写——写代理设置会被安全软件拦截
  （docs/third_party_setup.md §4.1）；抽出的端点只活在本进程的 opener 里。
* 不做 PAC/JS 求值。加速器生成的 PAC 通常就是一句 ``return "PROXY 127.0.0.1:xxxx"``，
  正则足够；任何一环解析不出就返回 ``None``（＝本机没配 PAC），不兜底、不猜。
* ``socks5`` 端点只识别不使用：标准库 urllib 没有 SOCKS 支持，为此引入第三方客户端
  不属于本通道的职责；PAC 里只有 SOCKS5 时同样视为未发现。

PAC 通道是**发现式**而非声明式：它不进环境声明（direct/proxy/both），机器上配了
AutoConfigURL 就纳入探测，没配就自然缺席。
"""
import re
import urllib.parse
import urllib.request

# IE/WinINET 的每用户代理设置；AutoConfigURL 只在这里（以及同结构的 HKLM）出现。
INTERNET_SETTINGS_PATH = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"
AUTOCONFIG_URL_VALUE = "AutoConfigURL"
PAC_FETCH_TIMEOUT = 5.0
PAC_MAX_BYTES = 1 << 20
# PAC 脚本里代理行的两种写法："PROXY host:port" 与 "SOCKS5 host:port"，大小写不敏感；
# 可能与 DIRECT 混在同一条 return 里（分号分隔），所以逐个扫描而不是匹配整行。
_ENDPOINT = re.compile(r"\b(proxy|socks5)\s+([0-9A-Za-z_.\-]+:\d{1,5})", re.IGNORECASE)
# 发现式通道：机器上没配时安静缺席，而不是让探测失败（source_probe 用它区分两种语义）。
DISCOVERY_CHANNELS = ("pac",)


def _query_registry(value_name):
    """[AutoConfigURL 的当前值] 按 HKCU → HKLM 的顺序；打不开或不存在的项安静跳过。"""
    try:
        import winreg
    except ImportError:  # 非 Windows：本通道整体不成立
        return []
    values = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, INTERNET_SETTINGS_PATH) as key:
                value, _type = winreg.QueryValueEx(key, value_name)
        except OSError:
            continue
        if isinstance(value, str) and value.strip():
            values.append(value.strip())
    return values


def read_autoconfig_url(query=None):
    """本机配置的 PAC URL，未配置返回 ``None``。只读，毫秒级；任何异常都按未配置处理。"""
    try:
        values = (query or _query_registry)(AUTOCONFIG_URL_VALUE)
    except OSError:
        return None
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def pac_configured(reader=None):
    """本机是否配置了 PAC。给界面做提示用——它是提示，不是决策。"""
    return (reader or read_autoconfig_url)() is not None


def fetch_pac_text(url, timeout=PAC_FETCH_TIMEOUT, cap=PAC_MAX_BYTES, urlopen=None):
    """取回 PAC 文本；http/https 与 file:// 两种都支持，其余 scheme 放弃。

    任何取回失败（网络、超时、超限、非 UTF-8 也按 replace 解码）都返回 ``None``：PAC 取不到
    等价于没配 PAC。超过 ``cap`` 的内容直接放弃——一份超过 1 MB 的 PAC 不是人在配置，不猜。
    """
    urlopen = urlopen or urllib.request.urlopen
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https", "file"):
        return None
    try:
        with urlopen(url, timeout=timeout) as response:
            payload = response.read(cap + 1)
    except (OSError, ValueError):
        return None
    if len(payload) > cap:
        return None
    return payload.decode("utf-8", errors="replace")


def parse_pac_endpoints(text):
    """[(kind, "host:port")] 按出现顺序去重；kind 统一小写。解析不出返回空表。"""
    seen, endpoints = set(), []
    for kind, hostport in _ENDPOINT.findall(text or ""):
        key = (kind.lower(), hostport.lower())
        if key in seen:
            continue
        seen.add(key)
        endpoints.append((kind.lower(), hostport))
    return endpoints


def usable_proxy(endpoints):
    """urllib 能直接用的端点（第一个 PROXY）；只有 SOCKS5 时返回 ``None``，明确不兜底。"""
    for kind, hostport in endpoints:
        if kind == "proxy":
            return hostport
    return None


def channel_opener_for(hostport):
    """进程内 ProxyHandler 的 ``open(request, timeout)``：http/https 都走这一个端点。

    只影响本进程的连接方式，系统/用户/注册表配置一概不碰。https 经 http 代理由
    urllib 自己 tunnel（CONNECT），不需要额外实现。
    """
    proxy = "http://" + hostport
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    return opener.open


_CACHE = {}


def forget_cached_discovery():
    """清掉进程内缓存；测试用它隔离用例，下载路径不需要主动调。"""
    _CACHE.clear()


def discover(reader=None, fetcher=None, use_cache=True):
    """AutoConfigURL → PAC 文本 → PROXY 端点 → ``open(request, timeout)``，任何一环缺失返回 None。

    结果（含 None）按进程缓存：探测与下载各自只在第一次真正读注册表、取 PAC。测试用
    ``reader``/``fetcher`` 注入，绝不依赖本机真实代理状态。
    """
    if use_cache and "channel" in _CACHE:
        return _CACHE["channel"]
    url = (reader or read_autoconfig_url)()
    opener = None
    if url:
        text = (fetcher or fetch_pac_text)(url)
        if text:
            hostport = usable_proxy(parse_pac_endpoints(text))
            if hostport:
                opener = channel_opener_for(hostport)
    if use_cache:
        _CACHE["channel"] = opener
    return opener
