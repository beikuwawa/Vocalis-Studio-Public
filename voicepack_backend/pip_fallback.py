"""Manual wheel extraction when antivirus blocks pip's DLL writes — the GUI-install rescue.

真实装机里 pip 三次重试全部死在同一处：360 主动防御（ZhuDongFangYu.exe）拦「新出现的
系统运行时同名 DLL」——DLL 劫持的经典手法正是往程序目录丢同名系统运行时。现场
shiboken6/ 目录里 `.py`/`.pyi`/`.pyd` 全部写入成功，唯独 `.dll` 一个都没有
（``[Errno 13] Permission denied: ...shiboken6\\concrt140.dll``）；重试对此无效，因为
每次创建都被拒，不是文件被锁。

定性依据：shiboken6 wheel 里的 11 个 DLL 有 10 个是 VC++ 运行时，装了 VC++
Redistributable 的机器 System32 里全都有（Windows 加载顺序「应用目录 → System32」，
site-packages 里没有也能工作）；PySide6 的 144 个 DLL 全是 Qt6*，拦截面只有 shiboken6。

因此 fallback 手动解压 wheel，只跳过**同时满足两条**的 DLL：① 名字匹配 VC++ 运行时
命名模式；② System32（必要时 SysWOW64）里同名存在。运行时核验保证了在没装 VC++
Redist 的机器上绝不静默缺文件；shiboken6 自己的 ``shiboken6.abi3.dll`` 系统里没有，
模式也不匹配，两条都够不着它。跳过后重写 ``.dist-info/RECORD`` 保持记录自洽，并写
INSTALLER 注明来源；最后以 ``import shiboken6``、``import PySide6`` 成功为验收，
失败显式报错并给出白名单建议，绝不假装成功。

触发纪律：只在 pip 错误形态符合「Errno 13 / Permission denied / WinError 5 / 32 且
路径以 .dll/.pyd/.exe 结尾」时启用；网络与依赖解析错误按原样上报（not_applicable）。
本模块不做第五次盲目重试——第 4 次 pip 安装在缓存命中的前提下很快，它的输出正是
分类所需的错误形态证据。

Run: ``.venv\\Scripts\\python.exe -m voicepack_backend.pip_fallback --requirement requirements.txt``
（``install.ps1`` 在 pip 三次重试失败后调用；exit 0 = 装好，4 = 非拦截形态，3 = fallback
也失败；stdout 末行恒为一行机器可读 JSON，诊断走 stderr。）
"""
import argparse
import json
import os
import re
import subprocess
import sys
import sysconfig
import tempfile
import zipfile
from pathlib import Path

from .application_paths import get_app_paths

# VC++ 2015-2022 可再发行包的运行时命名族。这是**命名模式**而非跳过名单：跳过还需要
# 第 4 节的运行时核验（系统目录同名存在）才成立。
VC_RUNTIME_DLL = re.compile(
    r"(?:concrt140|vcruntime140(?:_1)?|msvcp140(?:_\w+)?|vcamp140|vccorlib140|vcomp140)\.dll",
    re.IGNORECASE)
# 杀软拦截的错误形态：拒绝创建，错误落在可执行映像后缀上。errno 13 与 WinError 5/32
# 在 pip 的输出里以英文 repr 出现，不受系统语言影响。
AV_DENY = re.compile(r"errno 13|permission denied|winerror\s*(?:5|32)\b", re.IGNORECASE)
AV_TARGET = re.compile(r"\.(?:dll|pyd|exe)['\"]?\s*$", re.IGNORECASE)
# 验收集：install.ps1 的 GUI 检查就是这两个模块，缺一不可。
VERIFY_IMPORTS = ("shiboken6", "PySide6")
EXIT_CODES = {"installed": 0, "not_applicable": 4, "failed": 3}
INSTALLER_NAME = "voicewt-pip-fallback"


def looks_like_av_block(text):
    """pip 的失败输出里是否有「拒绝创建 + 可执行映像后缀」同行出现的错误行。"""
    for line in text.splitlines():
        if AV_DENY.search(line) and AV_TARGET.search(line):
            return True
    return False


def find_system_dll(name):
    """默认核验：System32 优先，其次 SysWOW64；返回所在目录路径或 None。"""
    root = os.environ.get("SystemRoot", r"C:\Windows")
    for directory in ("System32", "SysWOW64"):
        candidate = Path(root) / directory / name
        if candidate.is_file():
            return str(candidate.parent)
    return None


def _excerpt(text):
    lines = [line.strip() for line in text.splitlines() if "ERROR" in line or "OSError" in line]
    if lines:
        return " | ".join(lines[-3:])
    return text.strip()[-300:]


def manual_install_wheel(wheel_path, site_dir, dll_lookup, log=None):
    """把一个 wheel 手动解压进 site-packages，跳过系统已有的 VC 运行时并修正 RECORD。

    未知布局一律显式拒绝（``.data``、console/gui 入口点、路径穿越、缺 RECORD）——
    fallback 服务的是 PySide6 家族的纯库 wheel，猜布局比拒绝更危险。
    """
    skipped, extracted = [], 0
    with zipfile.ZipFile(wheel_path) as archive:
        members = [name for name in archive.namelist() if not name.endswith("/")]
        records = [name for name in members
                   if name.endswith("/RECORD") and ".dist-info/" in name]
        if len(records) != 1:
            raise ValueError("wheel %s 缺少或含有多个 dist-info/RECORD：%s" % (wheel_path, records))
        record_member = records[0]
        dist_info = record_member.rsplit("/", 1)[0]
        record_lines = archive.read(record_member).decode("utf-8").splitlines()
        for name in members:
            if ".data/" in name:
                raise ValueError("wheel %s 含 .data 布局（%s），本 fallback 不支持" % (wheel_path, name))
            normalized = name.replace("\\", "/")
            parts = normalized.split("/")
            if normalized.startswith("/") or ":" in parts[0] or ".." in parts:
                raise ValueError("wheel %s 含不安全路径 %s" % (wheel_path, name))
            if name.endswith("/entry_points.txt"):
                text = archive.read(name).decode("utf-8", "replace")
                if "[console_scripts]" in text or "[gui_scripts]" in text:
                    raise ValueError("wheel %s 声明 console/gui 入口点，本 fallback 不支持" % wheel_path)
        for name in members:
            filename = name.rsplit("/", 1)[1]
            if filename.lower().endswith(".dll"):
                location = dll_lookup(filename) if VC_RUNTIME_DLL.fullmatch(filename) else None
                if location is not None:
                    skipped.append({"path": name, "matched_in": location})
                    if log:
                        log("跳过 %s（系统已有：%s）" % (name, location))
                    continue
            target = Path(site_dir).joinpath(*name.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(name))
            extracted += 1
    skipped_paths = {item["path"] for item in skipped}
    kept_lines = [line for line in record_lines
                  if line and line.split(",")[0] not in skipped_paths]
    record_path = Path(site_dir).joinpath(*record_member.split("/"))
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record_path.write_text("\n".join(kept_lines) + "\n", encoding="utf-8")
    installer = Path(site_dir) / dist_info / "INSTALLER"
    installer.write_text(INSTALLER_NAME + "\n", encoding="utf-8")
    if log:
        log("wheel %s：解压 %d 个文件，跳过 %d 个系统已有运行时" % (Path(wheel_path).name, extracted, len(skipped)))
    return {"wheel": Path(wheel_path).name, "skipped": skipped,
            "extracted": extracted, "record_fixed": True}


def _pip_args(python_exe, subcommand, requirement, cert, cache_dir, extra=()):
    args = [python_exe, "-m", "pip", "--isolated", subcommand,
            "--disable-pip-version-check", "--timeout", "60"]
    if cert:
        args += ["--cert", cert]
    if cache_dir:
        args += ["--cache-dir", cache_dir]
    if extra:
        args += list(extra)
    return args + ["--requirement", requirement]


def _default_run_pip(args):
    done = subprocess.run(args, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", env=get_app_paths().child_environment())
    return done.returncode, (done.stdout or "") + "\n" + (done.stderr or "")


def _default_verify_imports(names, python_exe=None):
    code = "; ".join("import %s" % name for name in names)
    done = subprocess.run([python_exe or sys.executable, "-c", code],
                          capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env=get_app_paths().child_environment())
    return done.returncode == 0, (done.stderr or "").strip()[-300:]


def run_fallback(requirement, python_exe=None, cert=None, cache_dir=None, index_url=None,
                 run_pip=None, dll_lookup=None, verify_imports=None, site_dir=None, log=None):
    """确认错误形态 → 手动解压 → 验证 import；返回决策 dict，永不抛。

    ``index_url`` 透传 pip 传输选路的镜像决策（``-i``）：mirror 决策下 pip 失败会进
    本 fallback，确认运行与取回 wheel 都必须用同一个索引，否则慢源日会在默认索引上
    白耗几十分钟才撞到那个杀软错误。
    """
    python_exe = python_exe or sys.executable
    run_pip = run_pip or _default_run_pip
    dll_lookup = dll_lookup or find_system_dll
    verify_imports = verify_imports or (lambda names: _default_verify_imports(names, python_exe))
    site_dir = site_dir or sysconfig.get_paths()["purelib"]
    record = {"decision": "failed", "via": None, "skipped": [], "wheels": [],
              "verified": None, "reason": None}
    try:
        paths = get_app_paths()
        if cache_dir is None:
            # pip --isolated ignores environment cache overrides, so pass the
            # portable cache explicitly while preserving a caller's choice.
            cache_dir = str(paths.ensure_directory(paths.cache_dir / "pip"))
        code, output = run_pip(_pip_args(python_exe, "install", requirement, cert, cache_dir,
                                         extra=(["-i", index_url] if index_url else ())))
        if code == 0:
            record.update(decision="installed", via="pip",
                          reason="第 4 次确认运行里 pip 自己装好了（可能拦截已被解除）")
            return record
        if not looks_like_av_block(output):
            record.update(decision="not_applicable",
                          reason="pip 失败但不是杀软拦截形态，按原错误继续：%s" % _excerpt(output))
            return record
        if log:
            log("错误形态符合杀软拦截，转入手动解压")
        temporary_root = paths.ensure_directory(paths.temp_dir)
        with tempfile.TemporaryDirectory(prefix="voicewt-pip-fallback-", dir=str(temporary_root)) as staging:
            download_args = _pip_args(python_exe, "download", requirement, cert, cache_dir,
                                      extra=(("-i", index_url) if index_url else ())
                                      + ("--dest", staging, "--only-binary=:all:"))
            code, output = run_pip(download_args)
            if code != 0:
                record["reason"] = "取回 wheel 失败（拦截形态已确认，但重新下载没成功）：%s" % _excerpt(output)
                return record
            wheels = sorted(Path(staging).glob("*.whl"))
            if not wheels:
                record["reason"] = "pip download 未产出任何 wheel，无法手动解压"
                return record
            record["wheels"] = [wheel.name for wheel in wheels]
            for wheel in wheels:
                result = manual_install_wheel(wheel, site_dir, dll_lookup, log=log)
                record["skipped"] += result["skipped"]
        ok, detail = verify_imports(VERIFY_IMPORTS)
        record["verified"] = {"ok": ok, "detail": detail}
        if not ok:
            record["reason"] = ("手动解压完成但 import 验证失败——可能杀软连自有 DLL"
                                "（shiboken6.abi3.dll）也拦了；请把应用目录与"
                                " .venv\\Lib\\site-packages 加入白名单后重跑安装。%s" % detail)
            return record
        record.update(decision="installed", via="manual",
                      reason="手动解压 %d 个 wheel 完成，跳过 %d 个系统已有的 VC 运行时"
                             % (len(record["wheels"]), len(record["skipped"])))
        return record
    except Exception as exc:  # fallback 自身出错也必须给出显式决策，绝不静默、绝不半真半假。
        record["reason"] = "fallback 内部错误：%r" % (exc,)
        return record


def main(argv=None, run_pip=None, dll_lookup=None, verify_imports=None, site_dir=None,
         index_url=None):
    """stdout 末行恒为 JSON，诊断走 stderr；退出码 installed=0 / not_applicable=4 / failed=3。"""

    def log(text):
        print(text, file=sys.stderr, flush=True)

    parser = argparse.ArgumentParser(description="杀软拦 DLL 后的手动 wheel 解压；只读系统目录，不改任何系统/安全设置")
    parser.add_argument("--requirement", required=True)
    parser.add_argument("--python", default=sys.executable, help="pip 子进程用的解释器（默认当前解释器）")
    parser.add_argument("--cert", default=None, help="传给 pip 的 CA PEM（代理根证书场景）")
    parser.add_argument("--cache-dir", default=None, dest="cache_dir")
    parser.add_argument("--index-url", default=None, dest="index_url",
                        help="透传 pip 传输选路的镜像决策（-i）；缺省用 pip 默认索引")
    args = parser.parse_args(argv)
    record = run_fallback(args.requirement, python_exe=args.python, cert=args.cert,
                          cache_dir=args.cache_dir, index_url=args.index_url, run_pip=run_pip,
                          dll_lookup=dll_lookup, verify_imports=verify_imports,
                          site_dir=site_dir, log=log)
    print(json.dumps(record, ensure_ascii=False), flush=True)
    if record["decision"] == "failed":
        print("手动解压未能完成安装：%s" % record["reason"], file=sys.stderr, flush=True)
        print("若怀疑杀软拦截：请把本应用目录（尤其 .venv\\Lib\\site-packages）加入杀软白名单后重跑安装。", file=sys.stderr, flush=True)
    return EXIT_CODES[record["decision"]]


if __name__ == "__main__":
    sys.exit(main())
