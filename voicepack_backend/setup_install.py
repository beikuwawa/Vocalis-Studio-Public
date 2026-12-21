"""Explicit developer setup, isolated from GUI tasks and model execution.

Run through install.bat, or with the GUI interpreter. --check/--dry-run never
download or install. Existing unknown/mismatched components are never replaced.
"""
import argparse
import json
import locale
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

from . import component_plan, deployment, pip_fallback, v5_deployment, deploy_ffmpeg, gsv_profile
from .storage import (MANIFEST_JSON_BYTES, file_hash, read_json,
                      retry_on_transient_handle, write_json, utc_now)

# The three sources the official release page publishes for this archive, fastest-first:
# hf-mirror measured 6.65 MB/s direct against 0.66 MB/s for the origin through the system proxy
# on 2026-10-12, and ModelScope stays the last resort. All three claim these pinned bytes and the
# downloader publishes only the candidate whose size and SHA-256 match, so the order is transport
# and never content — and re-ordering no longer breaks a resume, because the .part binding
# compares candidate SETS, not their sequence (v5_deployment._same_release).
LEGACY_URLS = [
    "https://hf-mirror.com/lj1995/GPT-SoVITS-windows-package/resolve/"
    "ce364fafbe9aa5063b2b7a54618f5a33584ee6f0/GPT-SoVITS-v2pro-20250604-nvidia50.7z",
    "https://huggingface.co/lj1995/GPT-SoVITS-windows-package/resolve/"
    "ce364fafbe9aa5063b2b7a54618f5a33584ee6f0/GPT-SoVITS-v2pro-20250604-nvidia50.7z",
    "https://www.modelscope.cn/models/FlowerCry/gpt-sovits-7z-pacakges/resolve/master/"
    "GPT-SoVITS-v2pro-20250604-nvidia50.7z",
]
LEGACY_SIZE = 8835144925
LEGACY_SHA = "97b4edcd451c42357db7e26e6c1c877ca5d85144fe97beaff6d7005d35bee008"
INSTALL_VERSION = 2
# The embed archive's identity lives with the code that downloads it (v5_deployment.runtime);
# the recovery path below checks the same values, so this only names them where they are used.
V5_PYTHON_URL = v5_deployment.V5_PYTHON_URL
V5_PYTHON_SIZE = v5_deployment.V5_PYTHON_SIZE
V5_PYTHON_SHA = v5_deployment.V5_PYTHON_SHA
V5_PTH_TEXT = "python312.zip\n.\nLib/site-packages\nimport site\n"

# --- 安全软件拦截：不落盘，而不是让用户加白名单 -------------------------------
# 实测（2026-10-16，360 主动防御）：拦的是「在程序目录**新建**系统运行时同名 DLL」。本机
# 8.84 GB 的 legacy 包里这样的成员只有 10 个（msvcp140 / vcruntime140(_1) / vcomp140 /
# concrt140），而且**全部与 System32 同名**——装了 VC++ 可再发行组件的机器上这些副本本来
# 就用不到（Windows 加载顺序：应用目录没有 → 找 System32）。pip 那条链已经为同一个问题
# 写过 pip_fallback；这里把同一份判据（命名族 + 系统目录核验）**前移到解压之前**：
# 根本不创建，比「创建失败再兜底」干净，而且不需要任何用户操作——把成本摊给所有用户是错的。
#
# 两个条件必须同时成立，理由与 pip_fallback 相同：没装 VC++ 可再发行的机器绝不能静默缺文件。
REDUNDANT_RUNTIME_LIMIT = 64
# 兜底：某个分块仍被拒写时，只跳过「能对回压缩包成员、且是执行映像」的那几个，并设上限；
# 超限或定位不到就照旧整包重解，绝不静默丢一批文件。
DENIED_SKIP_LIMIT = 32
# 被拒写后先"原样重跑"的等待：不是退避重试，而是等那阵批量释放 PE 的热度过去。
# 实测（2026-10-17）：同一批被拒文件安静下来后 9/9 落盘，所以这一步换来的是**完整性**。
DENIED_RETRY_PAUSE = 5.0
EXECUTABLE_SUFFIXES = (".dll", ".pyd", ".exe")
SKIP_RECORD_NAME = "av-skipped.json"
# 7-Zip 的写失败行（中英两种措辞）：`ERROR: Cannot open output file : 拒绝访问。: D:\...\x.dll`
DENIED_LINE = re.compile(r"ERROR:\s*(?:Cannot|Can not|Can't)\s+open\s+output\s+file\s*:", re.IGNORECASE)
GROUP_LOG_TEXT_LIMIT = 256 * 1024
# 跳过判据一旦生效，就用真实 import 证明「系统那份够用」：DLL load failed 真失败；
# 顶层包确实不存在与本次跳过无关；包已存在但其内部依赖缺失必须记为导入失败。
IMPORT_PROBE = r'''
import importlib, importlib.util, json, sys
result = {}
for name in sys.argv[1:]:
    try:
        if importlib.util.find_spec(name) is None:
            result[name] = "absent"
            continue
        importlib.import_module(name)
        result[name] = "ok"
    except ModuleNotFoundError as exc:
        result[name] = "DependencyImportError: %s (while importing %s)" % (exc, name)
    except Exception as exc:
        result[name] = "%s: %s" % (type(exc).__name__, exc)
print("VOCALIS_IMPORT_PROBE " + json.dumps(result, ensure_ascii=False))
'''
# 探针结果带固定前缀：被 import 的包自己往 stdout 打印（有的包确实会）时，按前缀取行而不是
# 赌"最后一行就是我们的"，否则一次无关的打印会被读成"验收没有返回可解析结果"。
IMPORT_PROBE_MARKER = "VOCALIS_IMPORT_PROBE "
LOAD_FAILURE_MARKERS = ("dll load failed", "the specified module could not be found",
                        "could not find module", "找不到指定的模块", "无法加载",
                        "不是有效的 win32", "dependencyimporterror:")
# `<pkg>.libs/` 目录（numpy / scipy / scikit-learn 的约定）里的 DLL 是**按完整路径显式加载**的：
# sklearn 的 _distributor_init 逐个 WinDLL，Windows 的"应用目录 → System32"回退对它们不生效。
# 实测（2026-10-17）：跳过 sklearn/.libs/vcomp140.dll 后 import sklearn 直接报
# FileNotFoundError: Could not find module '...\.libs\vcomp140.dll'。所以这类成员一律不跳过。
EXPLICIT_LOAD_DIRECTORY = ".libs"


class InstallError(RuntimeError):
    pass


def safe_archive_path(name):
    normalized = name.replace("\\", "/")
    path = PurePosixPath(normalized)
    if (not normalized or normalized.startswith("/") or ":" in normalized
            or ".." in path.parts or "\x00" in normalized):
        raise InstallError("压缩包含不安全路径：" + name)
    reserved = {"CON", "PRN", "AUX", "NUL"} | {prefix + str(i) for prefix in ("COM", "LPT") for i in range(1, 10)}
    if any(part.endswith((".", " ")) or part.split(".", 1)[0].upper() in reserved
           or any(ord(character) < 32 for character in part) or re.search(r'[<>"|?*]', part)
           for part in path.parts):
        raise InstallError("压缩包含Windows非法或归一化别名：" + name)
    return path


def reject_links(root):
    root = Path(root)
    for current, directories, files in os.walk(root, followlinks=False):
        for path in [Path(current)] + [Path(current) / name for name in directories + files]:
            attributes = getattr(path.lstat(), "st_file_attributes", 0)
            if path.is_symlink() or attributes & 0x400:
                raise InstallError("安装目录包含链接/重解析点：" + str(path))


def parse_7z_listing(text):
    """Validate a native 7-Zip -slt -ba member listing and return one record per member.

    Directory and zero-byte members have an empty Block field, so asking 7za for them
    makes it decode the whole archive to reach them (the plan's validation measured one
    block going 369 s -> 629 s that way). The record keeps attributes and size, which is
    what lets the caller build those two classes itself instead of passing them on.
    """
    records = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        fields = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        if "Path" not in fields:
            continue
        path = safe_archive_path(fields["Path"])
        attributes = fields.get("Attributes", "")
        if (fields.get("Symbolic Link") or fields.get("Hard Link")
                or "L" in attributes):
            raise InstallError("拒绝压缩包链接：" + str(path))
        try:
            size = int(fields.get("Size", ""))
        except ValueError:
            size = None
        records.append({"path": path, "directory": "D" in attributes,
                        "size": size, "block": fields.get("Block", "").strip()})
    if not records:
        raise InstallError("没有取得可校验的7z文件清单")
    folded = [str(record["path"]).casefold() for record in records]
    if len(set(folded)) != len(folded):
        raise InstallError("压缩包含Windows大小写无关重名")
    return records


def validate_7z_listing(text):
    """上游合并移植：发布前一次性整单校验，返回成员路径列表。

    越界/保留名/链接/空清单/Windows 大小写无关重名的拒绝全部已在 parse_7z_listing
    内实现（safe_archive_path + 链接字段 + 折叠重名检查），这里只做形状转换。
    """
    return [record["path"] for record in parse_7z_listing(text) if not record["directory"]]


def _destination(target, path):
    parts = PurePosixPath(str(path)).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise InstallError("解压目标超出暂存目录：" + str(path))
    # Purely syntactic on purpose: resolve() per member measured 4 ms each and turned the
    # scaffold into 42 s. safe_archive_path already rejected absolute, drive, traversal,
    # device-name and control-character forms, and reject_links ran on the tree.
    return Path(target).joinpath(*parts)


def block_segments(available=None):
    """Segments for the biggest solid block: the largest of 8/6/4/2/1 within cores//4.

    This is a SPEED ladder, nothing else. A segment has to decode its block from the start,
    so S segments redo (S+1)/2 of that decode; on the pinned archive 4 segments measured
    fastest (2.64x once, 2.12x on a later run of the same build) while 8 and 16 got slower
    again. Cut below the core count, and re-measure on a machine whose file layer is charged
    differently.

    What the machine can afford to run at the same moment is not this ladder's question --
    that is extract_concurrency(), which is where the decoder memory judgement lives.
    """
    if available is None:
        available = os.cpu_count() or 1
    budget = max(1, available // 4)
    for candidate in deployment.VERIFY_JOB_LADDER:
        if candidate <= budget:
            return candidate
    return 1


def plan_7z_extraction(records, segments):
    """Group members for block-parallel extraction, or None to stay single-process.

    Blocks are independent (own dictionary), so they extract in parallel. Only the
    pinned package shape is handled here: several solid blocks, every non-directory
    member either blocked or exactly zero bytes. Anything else returns None, because a
    non-solid member would drag a whole-archive decode back into the child processes.
    """
    if segments < 1:
        return None
    directories, empty_files, blocked = [], [], {}
    for record in records:
        if record["directory"]:
            directories.append(record["path"])
        elif record["block"]:
            if record["size"]:
                blocked.setdefault(record["block"], []).append(record["path"])
            else:
                empty_files.append(record["path"])
        elif record["size"] == 0:
            empty_files.append(record["path"])
        else:
            return None
    if not 2 <= len(blocked) <= 64:
        # One block gains nothing from grouping; thousands of blocks (a non-solid
        # archive) would mean thousands of child processes for one 7za run.
        return None
    # @listfile is plain text: keep to names the pinned 7za is known to match literally.
    if any(not str(record["path"]).isascii() or ";" in str(record["path"]) for record in records):
        return None
    biggest = max(blocked, key=lambda key: len(blocked[key]))
    groups = []
    members = blocked.pop(biggest)
    # More segments than members would schedule empty list files.
    segments = max(1, min(segments, len(members)))
    since = 0
    for index in range(segments):
        stop = since + (len(members) - since) // (segments - index)
        groups.append(("block%s-seg%dof%d" % (biggest, index + 1, segments), members[since:stop]))
        since = stop
    for key in sorted(blocked, key=lambda name: -len(blocked[name])):
        groups.append(("block%s" % key, blocked[key]))
    # Every directory member plus the parent of every file: the children never mkdir.
    # A member sitting at the archive root has no parent to build, hence the discard.
    prefixes = {record["path"].parts if record["directory"] else record["path"].parts[:-1]
                for record in records}
    prefixes.discard(())
    return {"directories": [PurePosixPath(*parts) for parts in sorted(prefixes)],
            "empty_files": empty_files, "groups": groups}


def create_7z_scaffold(target, plan, workers):
    """Create every directory and zero-byte member before the children start.

    8,541 objects measured 9.7 s here. Threads are used because this is CreateFile/
    CloseHandle wait, not CPU: the GIL is released during those syscalls, so the workers
    really do overlap them (same reasoning as deployment._verify_files). The same build
    of scaffold measured 2.3x apart within one day, so the file layer sets this number.
    Building all parents here is also what removes the cross-process mkdir race.
    """
    def build(entry):
        path, is_directory = entry
        if is_directory:
            path.mkdir(parents=True, exist_ok=True)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()

    directories = [(_destination(target, path), True) for path in plan["directories"]]
    files = [(_destination(target, path), False) for path in plan["empty_files"]]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        # Directories first, then the zero-byte members: the children never have to mkdir.
        list(pool.map(build, directories))
        list(pool.map(build, files))
    return len(directories) + len(files)


def write_7z_list_files(list_dir, groups):
    """Write one @listfile per group; only ASCII names are used, see _parallel extraction."""
    list_dir = Path(list_dir)
    list_dir.mkdir(parents=True, exist_ok=True)
    scheduled = []
    for label, members in groups:
        path = list_dir / (label + ".txt")
        # Archive-native separators: this is the exact spelling the listing reports, and
        # the shape the pinned 7za matched in the measured prototype.
        path.write_text("\n".join(str(member).replace("/", "\\") for member in members) + "\n",
                        encoding="ascii", errors="strict", newline="\n")
        scheduled.append((label, path, len(members)))
    return scheduled


GROUP_LOG_DIR = "7z-logs"
GROUP_LOG_TAIL_LINES = 20
# A run stamp is "%Y%m%d-%H%M%S"-<pid>, the same spelling as the report file name; only
# directories matching it are ever pruned, so a hand-made 7z-logs entry stays untouched.
GROUP_LOG_RUN_PATTERN = re.compile(r"\d{8}-\d{6}-\d+")
GROUP_LOG_RUN_KEEP = 2


def _open_group_log(log_dir, label):
    """A per-group stderr log, so a non-zero child leaves something readable behind.

    Returns (handle, path), or (None, None) when the log cannot be created; that group
    then runs with stderr to DEVNULL as it did before. Diagnostics never cost an
    installation: nothing here is allowed to fail the extraction.
    """
    path = Path(log_dir) / (label + ".log")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return open(path, "wb"), path
    except OSError:
        return None, None


def _close_group_log(handle):
    try:
        if handle is not None:
            handle.close()
    except OSError:
        pass


def _group_log_tail(path, lines=GROUP_LOG_TAIL_LINES):
    """The readable end of a finished child's log, empty when there is nothing to read."""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - 8192))
            data = handle.read()
    except OSError:
        return ""
    for encoding in ("utf-8", locale.getpreferredencoding(False)):
        try:
            text = data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        break
    else:
        text = data.decode("utf-8", errors="replace")
    # A child's reason for exiting non-zero goes to stderr, after the banner: keep the end.
    return "\n".join([line.strip() for line in text.splitlines() if line.strip()][-lines:])


def run_7z_groups(extractor, archive, target, groups, workers, progress=None, log_dir=None):
    """Extract each group in its own 7za process; returns (failures, seconds).

    Each child writes its stderr to ``log_dir``/<group>.log, and a failing group carries
    that log's tail in its event. With both streams on DEVNULL a block that exited 2 left
    only the exit code in the report, and the reason could not be found. ``log_dir``
    defaults to <target's parent>/7z-logs; _extract_parallel passes a per-run directory
    under it so two runs cannot overwrite each other, and the keyword is optional because
    callers of this helper exist that only ever have one run in a tree.
    """
    pending = list(groups)
    running = []
    failures = []
    finished = 0
    started = time.monotonic()
    log_dir = Path(log_dir) if log_dir else Path(target).parent / GROUP_LOG_DIR
    while pending or running:
        while pending and len(running) < workers:
            label, list_file, count = pending.pop(0)
            log_handle, log_path = _open_group_log(log_dir, label)
            process = subprocess.Popen([str(extractor), "x", str(archive), "-o" + str(target),
                                        "-y", "-aoa", "-sccUTF-8", "@" + str(list_file)],
                                       stdout=subprocess.DEVNULL,
                                       stderr=log_handle if log_handle else subprocess.DEVNULL)
            running.append([label, count, process, log_handle, log_path])
        time.sleep(0.2)
        for entry in list(running):
            if entry[2].poll() is None:
                continue
            running.remove(entry)
            finished += 1
            _close_group_log(entry[3])
            returncode = entry[2].returncode
            if returncode:
                failures.append((entry[0], returncode))
            _progress_event(progress, "extract_group", group=entry[0], members=entry[1],
                            completed=finished, total=len(groups),
                            seconds=round(time.monotonic() - started, 1),
                            returncode=returncode,
                            log=str(entry[4]) if entry[4] else "",
                            tail=_group_log_tail(entry[4]) if returncode and entry[4] else "")
    return failures, time.monotonic() - started


def remove_owned_tree(path, attempts=8):
    """Delete an installer-owned tree. Antivirus can hold a freshly created handle for a
    moment, so the first pass fails: clear read-only and retry (measured: 5 attempts)."""
    path = Path(path)
    for _attempt in range(attempts):
        if not path.exists():
            return True
        for current, _directories, names in os.walk(path):
            for name in names:
                try:
                    os.chmod(os.path.join(current, name), stat.S_IWRITE)
                except OSError:
                    pass
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return True
        time.sleep(1)
    return not path.exists()


def verify_7z_extraction(target, records):
    """Prove every listed member landed at the listed size, with nothing extra.

    A @listfile pattern that matches nothing still exits 0, so exit codes alone cannot
    show a complete extraction. Sizes come from the directory scan itself, which keeps
    this to one pass over the tree.
    """
    expected = {}
    for record in records:
        expected[str(record["path"]).casefold()] = record
    produced = {}
    stack = [Path(target)]
    while stack:
        current = stack.pop()
        with os.scandir(current) as entries:
            for entry in entries:
                relative = Path(entry.path).relative_to(target).as_posix().casefold()
                if entry.is_dir(follow_symlinks=False):
                    produced[relative] = True
                    stack.append(Path(entry.path))
                else:
                    produced[relative] = entry.stat(follow_symlinks=False).st_size
    missing = [str(record["path"]) for key, record in expected.items() if key not in produced]
    changed = [key for key, record in expected.items()
               if key in produced and (record["directory"] != (produced[key] is True)
                                       or (not record["directory"] and produced[key] != record["size"]))]
    extra = [key for key in produced if key not in expected]
    if missing or changed or extra:
        raise InstallError("解压结果与清单不符：缺失%d 尺寸或类型不符%d 额外%d %s" % (
            len(missing), len(changed), len(extra),
            json.dumps((missing or changed or extra)[:3], ensure_ascii=False)))


def _progress_event(progress, phase, **fields):
    if progress:
        progress(dict(phase=phase, **fields))


def extract_concurrency(groups, segments):
    """Concurrent 7za children: a little headroom over the segment ladder, capped by groups.

    This is the machine-load decision, so it is also where the memory judgement sits: every
    child is its own LZMA2 decoder holding a dictionary window, and the peak decoder count
    is what the file layer and RAM have to carry. segments 标定的是"最大块切几段最快"（4 段
    实测最优），但整块之间也是独立解码器：只按 segments 封顶会把 9 个整块排队（8 并发成功窗
    261.9 s → 4 并发约 280-365 s）。segments+2 在实测证据（4 稳 / 8 曾报系统资源不足）之间取
    6，短块工时足够被吸收（估算 makespan 240-270 s），峰值解码器 8→6。此数字以 §八 验收 2 为准。
    """
    return max(1, min(len(groups), segments + 2))


# A Windows reparse point -- symbolic link, junction, mount point -- is flagged in the
# attribute field, not in is_symlink(): a directory junction reports is_symlink() False and
# os.path.islink() False, and Python 3.11 has no entry.is_junction() to ask instead. 0x400
# (FILE_ATTRIBUTE_REPARSE_POINT) is the only answer that covers the junction a backup tool
# or mklink /J leaves in a log directory.
REPARSE_POINT_ATTRIBUTE = 0x400


def _is_reparse_point(entry):
    """Whether a scandir entry is a link of any Windows flavour, junction included."""
    try:
        attributes = entry.stat(follow_symlinks=False).st_file_attributes
    except AttributeError:
        return False  # a platform without the field: is_symlink() above stays the only check
    except OSError:
        return True   # unreadable attributes cannot be proven ordinary; leave the entry alone
    return bool(attributes & REPARSE_POINT_ATTRIBUTE)


def _directory_has_logs(path):
    """Whether this run directory really holds a child log -- the proof that it is ours."""
    try:
        with os.scandir(path) as entries:
            return any(entry.is_file(follow_symlinks=False)
                       and entry.name.lower().endswith(".log") for entry in entries)
    except OSError:
        return False


def prune_group_log_runs(log_root, progress=None, keep=GROUP_LOG_RUN_KEEP):
    """Drop this tool's own older per-run 7z log directories, keeping the newest ``keep``.

    Child logs are diagnostics, so nothing here may change an extraction result: a log
    directory the file layer will not release (antivirus opens a fresh log) is reported as
    an event and left in place. Two proofs are required before anything is deleted: the
    entry is a real directory that is not a link of any kind -- a junction is not a symlink
    as far as is_symlink() is concerned, so the reparse-point attribute is checked too --
    and it holds at least one *.log file, so a hand-made directory that merely spells a run
    stamp is never a candidate however old it looks.
    """
    keep = max(1, int(keep))
    try:
        runs = [entry for entry in os.scandir(log_root)
                if not entry.is_symlink() and not _is_reparse_point(entry)
                and entry.is_dir(follow_symlinks=False)
                and GROUP_LOG_RUN_PATTERN.fullmatch(entry.name)]
        runs.sort(key=lambda entry: (entry.stat().st_mtime, entry.name), reverse=True)
        stale = [entry for entry in runs[keep:] if _directory_has_logs(entry.path)]
    except OSError as exc:
        _progress_event(progress, "group_log_cleanup_failed", directory=str(log_root), error=str(exc))
        return
    for entry in stale:
        if not remove_owned_tree(entry.path):
            _progress_event(progress, "group_log_cleanup_failed", directory=entry.path,
                            error="目录仍被占用；已跳过，不影响解压结果")


def verify_deployed_skips(legacy_root, stage, progress=None, persist=True):
    """发布之后在**已部署**的运行时上做 import 验收，并把结果写回 av-skipped.json。

    为什么必须放在发布之后：验收会启动 ``runtime/python.exe`` 并 import torch / onnxruntime /
    sklearn 一整串包。跑在**待发布目录**里时，刚映射过的 DLL 还占着文件，紧随其后的目录改名
    会撞上它 —— 2026-10-17 实测：验收 4 秒后
    ``无法将解压目录移入暂存（需与tool同盘）：[WinError 5] 拒绝访问``，整个安装失败。
    跑在最终位置既避开这个窗口，证明的也正是"装完之后能用"。

    记录不存在（没有跳过任何文件）时什么都不做。存在的记录不是可忽略的诊断：
    先持久化 pending，再验收；失败保留 failed/pending，下次运行必须复验。
    """
    stage = Path(stage)
    record_path = stage / SKIP_RECORD_NAME
    if not record_path.is_file():
        return None
    try:
        record = read_json(record_path)
    except (OSError, ValueError) as exc:
        raise InstallError("跳过文件验收记录无法读取；请恢复记录后重试：%s" % record_path) from exc
    if not isinstance(record, dict) or not isinstance(record.get("skipped"), list):
        raise InstallError("跳过文件验收记录格式无效：%s" % record_path)
    entries = record["skipped"]
    if any(not isinstance(entry, dict) or not isinstance(entry.get("path"), str)
           or not entry["path"] or entry.get("reason") not in ("system_redundant", "security_denied")
           for entry in entries):
        raise InstallError("跳过文件验收条目格式无效：%s" % record_path)
    acceptance = record.get("import_acceptance", {})
    if not isinstance(acceptance, dict):
        raise InstallError("跳过文件验收状态格式无效：%s" % record_path)
    if not entries:
        if acceptance.get("status") in ("pending", "failed"):
            raise InstallError("未通过的跳过文件验收缺少条目，不能认定组件就绪")
        return None
    manifest = Path(legacy_root).parent / "component_manifest.json"
    identity = {"root": str(Path(legacy_root).resolve()),
                "manifest_sha256": file_hash(manifest) if manifest.is_file() else None}
    previous_identity = record.get("installed_identity")
    if previous_identity is not None and previous_identity != identity:
        raise InstallError("跳过文件验收记录不属于当前组件，未复用：%s" % record_path)
    record["installed_identity"] = identity
    record["import_acceptance"] = {"status": "pending", "attempted_at": utc_now()}
    # This is a publication gate, not best-effort logging. No durable intent means no pass.
    if persist:
        write_json(record_path, record)
    try:
        probe = verify_runtime_imports(Path(legacy_root) / "runtime" / "python.exe", entries, progress)
    except Exception as exc:
        record["import_acceptance"].update(status="failed", finished_at=utc_now(), error=str(exc))
        if persist:
            try:
                write_json(record_path, record)
            except OSError:
                # The persisted pending state remains retryable; preserve the import error.
                pass
        raise
    record["import_results"] = probe["results"]
    record["degraded"] = probe["degraded"]
    record["import_acceptance"].update(status="verified", finished_at=utc_now())
    if persist:
        write_json(record_path, record)
        _progress_event(progress, "extract_skipped_recorded", path=str(record_path), count=len(entries),
                        degraded=len(record["degraded"]))
    return probe


def redundant_runtime_members(records):
    """把「系统已有的 VC++ 运行时同名 DLL」从解压清单里摘掉，返回 (保留, 跳过)。

    跳过要三个条件同时成立：名字属于 VC++ 运行时命名族、System32/SysWOW64 有同名文件、
    且**不在显式加载目录**（``<pkg>.libs/``）里——判据与 pip_fallback 共用同一份命名族定义，
    避免两处判断漂移。数量异常时一个都不跳过：宁缺毋猜，绝不靠一个正则把成百上千个文件
    悄悄扔掉。
    """
    kept, skipped = [], []
    for record in records:
        name = record["path"].name
        explicitly_loaded = (len(record["path"].parts) >= 2
                             and record["path"].parts[-2].endswith(EXPLICIT_LOAD_DIRECTORY))
        if (not record["directory"] and record["size"] and not explicitly_loaded
                and pip_fallback.VC_RUNTIME_DLL.fullmatch(name)):
            location = pip_fallback.find_system_dll(name)
            if location:
                skipped.append({"path": record["path"], "name": name, "system": location})
                continue
        kept.append(record)
    if len(skipped) > REDUNDANT_RUNTIME_LIMIT:
        return records, []
    return kept, skipped


def _group_log_text(path, limit=GROUP_LOG_TEXT_LIMIT):
    """一个失败子进程的 stderr 文本；读不到就返回空串，永不抛。"""
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit)
    except (OSError, TypeError):
        return ""
    for encoding in ("utf-8", locale.getpreferredencoding(False)):
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def _denied_paths_from_log(path):
    """7za 报「打不开输出文件」的目标路径：中英措辞都能取到最后一个 ': ' 之后的那段。"""
    for line in _group_log_text(path).splitlines():
        stripped = line.strip()
        if DENIED_LINE.search(stripped):
            candidate = stripped.rsplit(": ", 1)[-1].strip().strip('"')
            if candidate:
                yield candidate


def denied_members(failures, records, target, log_dir):
    """被拒写、可以明确跳过的成员（archive-native 路径集合）。

    失败分块的日志路径由 ``_open_group_log`` 的命名约定给出（``<log_dir>/<label>.log``），
    所以 ``run_7z_groups`` 的返回形状不用为了这个诊断而改变。
    只认「能对回压缩包成员、且是执行映像（.dll/.pyd/.exe）」的目标：解析不出来、不是成员、
    或者数量超过上限，一律返回空集 —— 那时调用方照旧整包退回单进程，绝不静默丢文件。
    """
    known = {record["path"].as_posix().casefold(): record["path"]
             for record in records if not record["directory"]}
    found = set()
    for label, _returncode in failures:
        log = Path(log_dir) / (str(label) + ".log")
        if not log.is_file():
            continue
        for raw in _denied_paths_from_log(log):
            try:
                relative = Path(raw).relative_to(Path(target))
            except (ValueError, OSError):
                continue
            member = known.get(PurePosixPath(relative.as_posix()).as_posix().casefold())
            if member is None or not member.name.casefold().endswith(EXECUTABLE_SUFFIXES):
                continue
            found.add(member)
    if not found or len(found) > DENIED_SKIP_LIMIT:
        return set()
    return found


def probe_names_for(entries):
    """从被跳过的成员路径推出该 import 哪个顶层包；推不出就不推（只为验收）。"""
    names = set()
    for entry in entries:
        parts = PurePosixPath(str(entry["path"])).parts
        if "site-packages" not in parts:
            continue
        index = parts.index("site-packages") + 1
        if index >= len(parts):
            continue
        top = parts[index]
        if top.endswith(".libs"):
            top = top[: -len(".libs")]
        top = top.split(".")[0].replace("-", "_")
        if not top:
            continue
        names.add(top)
        names.add(top.split("_")[0])
    return sorted(name for name in names if name)


def _probe_stdout_line(text):
    """The probe's own line, found by its marker rather than by position.

    ``IMPORT_PROBE`` imports third-party packages, and any of them may print to stdout while
    being imported. Taking the last line would then read that noise as the verdict.
    """
    for line in reversed((text or "").splitlines()):
        if line.startswith(IMPORT_PROBE_MARKER):
            return line[len(IMPORT_PROBE_MARKER):]
    raise ValueError("没有找到探针标记行：%s" % (text or "").strip()[-120:])


def verify_runtime_imports(interpreter, entries, progress=None):
    """用真实 import 证明「跳过的那些文件不影响使用」，返回 {"results", "degraded"}。

    失败按**跳过类别**分流，这是这套判据的关键分野：

    * ``system_redundant`` —— 判据是我们自己下的（名字族 + 系统目录同名 + 不在显式加载目录），
      错了必须暴露，所以 import 失败就是硬失败；
    * ``security_denied`` —— 外部杀软拒写，我们控制不了。把一个可选后端（例如
      torch_directml，项目 GSV 运行时走的是 CUDA）变成整包安装的死刑，等于换个方式把成本
      摊给用户。这里如实记成降级（事件 + av-skipped.json + 界面），安装继续。
    * 两边都涉及同一个包名时按硬失败处理：那说明判据本身参与了，不能拿外部拦截当挡箭牌。

    ``results`` 原样带回每个包的结果：`ok` / `absent`（包本来就不在这个运行时里）/ 失败原因。
    "import 通过但文件被跳过"（例如 onnxruntime 的 CAPI DLL 是延迟加载）也会留在记录里，
    所以报告不会假装那条跳过毫无代价。
    """
    interpreter = Path(interpreter)
    if not interpreter.is_file():
        raise InstallError("无法验收跳过结果：运行时解释器不存在：" + str(interpreter))
    names = probe_names_for(entries)
    try:
        done = subprocess.run([str(interpreter), "-c", IMPORT_PROBE] + names,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=900)
    except (OSError, subprocess.SubprocessError) as exc:
        raise InstallError("跳过系统已有的运行时 DLL 后，运行时无法启动：%s" % exc) from exc
    if done.returncode != 0:
        raise InstallError("跳过系统已有的运行时 DLL 后，运行时无法启动：%s"
                           % (done.stderr or "").strip()[-300:])
    try:
        results = json.loads(_probe_stdout_line(done.stdout))
    except (json.JSONDecodeError, IndexError, ValueError) as exc:
        raise InstallError("运行时 import 验收没有返回可解析结果：%s" % exc) from exc
    broken = {name: value for name, value in results.items()
              if isinstance(value, str) and value not in ("ok", "absent")
              and any(marker in value.casefold() for marker in LOAD_FAILURE_MARKERS)}
    own_names = set(probe_names_for([entry for entry in entries
                                     if entry.get("reason") != "security_denied"]))
    external_names = set(probe_names_for([entry for entry in entries
                                          if entry.get("reason") == "security_denied"]))
    degraded = {name: value for name, value in broken.items()
                if name in external_names and name not in own_names}
    fatal = {name: value for name, value in broken.items() if name not in degraded}
    _progress_event(progress, "runtime_import_probe", names=names, results=results)
    if degraded:
        _progress_event(progress, "runtime_import_degraded", names=sorted(degraded),
                        results=degraded,
                        files=sorted(str(entry["path"]) for entry in entries
                                     if entry.get("reason") == "security_denied"))
    if fatal:
        if any(value.startswith("DependencyImportError:") for value in fatal.values()):
            raise InstallError("跳过运行时文件后包的内部依赖无法导入：%s。请补齐所列依赖后重跑验收。"
                               % json.dumps(fatal, ensure_ascii=False))
        raise InstallError(
            "跳过系统已有的运行时 DLL 后 import 失败：%s。请安装 VC++ 2015-2022 可再发行组件后重跑；"
            "若仍失败，请把 %s 从跳过判据里排除（本项目不静默缺文件）。"
            % (json.dumps(fatal, ensure_ascii=False),
               "、".join(sorted({PurePosixPath(str(entry["path"])).name for entry in entries}))))
    return {"results": results, "degraded": degraded}


def write_skip_record(target, archive, entries, progress=None, degraded=None, probe=None, required=False):
    """记录实际跳过。解压发布所需的验收依据必须落盘，普通诊断仍可尽力写入。"""
    if not entries:
        return
    path = Path(target).with_name(SKIP_RECORD_NAME)
    try:
        size = Path(archive).stat().st_size
    except OSError:
        size = None
    payload = {"schema_version": 1, "archive": str(archive), "archive_size": size,
               "recorded_at": utc_now(),
               "skipped": [{"path": str(entry["path"]), "reason": entry["reason"],
                            "system": entry.get("system", "")} for entry in entries]}
    if degraded:
        # 被外部拒写、且 import 验收证明该包真的用不了：如实记成降级，不假装装全了。
        payload["degraded"] = {str(name): str(value) for name, value in degraded.items()}
    if probe:
        # 完整验收结果：`ok` 里包含"文件被跳过但 import 仍通过"（延迟加载）的情形，
        # 所以这份记录不会把一次跳过说成零代价。
        payload["import_results"] = {str(name): str(value) for name, value in probe.items()}
    try:
        write_json(path, payload)
    except OSError as exc:
        if required:
            raise InstallError("无法保存跳过文件验收依据，未继续发布：%s" % path) from exc
        return
    _progress_event(progress, "extract_skipped_recorded", path=str(path), count=len(entries),
                    degraded=len(payload.get("degraded") or {}))


def _extract_parallel(extractor, archive, target, records, list_dir, progress):
    """Run the block-parallel extraction.

    Returns ``(records_used, excluded)``. ``records_used`` is None when the caller must fall
    back to one process. ``excluded`` names the members that were **actually left out** — it is
    empty when the plain or the serial rerun recovered them, because then nothing was skipped;
    when the caller gets a fallback it is the set the single-process run must pass to ``-x!``,
    so that path cannot walk into the same refusal.
    """
    segments = block_segments()
    plan = plan_7z_extraction(records, segments)
    if plan is None:
        _progress_event(progress, "extract_parallel_skipped", segments=segments,
                         members=len(records))
        return None, set()
    # Decoding children and the scaffold's I/O threads want different numbers: the children
    # are LZMA2 decoders (memory bandwidth), the scaffold is CreateFile/CloseHandle wait.
    workers = extract_concurrency(plan["groups"], segments)
    # One log directory per run: two runs in one day overwrote each other's child logs, and
    # the tail that explained the fallback was gone before anyone read it.
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-%s" % os.getpid()
    log_dir = Path(target).parent / GROUP_LOG_DIR / stamp
    try:
        started = time.monotonic()
        objects = create_7z_scaffold(target, plan, deployment.verify_jobs())
        scaffold_seconds = round(time.monotonic() - started, 1)
        groups = write_7z_list_files(list_dir, plan["groups"])
        failures, parallel_seconds = run_7z_groups(extractor, archive, target, groups,
                                                   workers, progress, log_dir=log_dir)
        denied = set()
        excluded = set()
        if failures:
            _progress_event(progress, "extract_parallel_failed", failures=failures[:5])
            denied = denied_members(failures, records, target, log_dir)
            failed = {entry[0] for entry in failures}
            failed_groups = [(label, members) for label, members in plan["groups"] if label in failed]
            # 阶段 1：**原样**重跑失败的分块（一个成员都不排除）。
            # 实测依据（2026-10-17）：同一批 9 个被拒文件，用同一条 cmd→powershell→python→7za
            # 链、解压进同一个程序目录，9/9 全部落盘、零拒绝。也就是说安全软件拦的是"短时间
            # 内批量释放 PE"这个上下文，不是文件本身。既然安静的时机能成功，就先要完整性：
            # 跳过文件是最后手段，不是第一反应。
            time.sleep(DENIED_RETRY_PAUSE)
            plain_files = write_7z_list_files(list_dir, failed_groups)
            plain_failures, plain_seconds = run_7z_groups(extractor, archive, target, plain_files,
                                                          workers, progress, log_dir=log_dir)
            parallel_seconds += plain_seconds
            if plain_failures:
                # 阶段 2：串行（1 个 child）重跑同一批，仍然不排除任何成员——把并发释放 PE 的
                # 密度降到最低，这是"安静"的另一种做法，代价只是时间。
                serial_files = write_7z_list_files(list_dir, failed_groups)
                serial_failures, serial_seconds = run_7z_groups(extractor, archive, target, serial_files,
                                                                1, progress, log_dir=log_dir)
                parallel_seconds += serial_seconds
                if serial_failures:
                    # 阶段 3：两次原样重跑都被拒，才排除并降级（如实登记，绝不静默）。
                    if not denied:
                        return None, set()
                    reduced = [(label, [member for member in members if member not in denied])
                               for label, members in failed_groups]
                    reduced_files = write_7z_list_files(list_dir, reduced)
                    retry_failures, retry_seconds = run_7z_groups(extractor, archive, target,
                                                                  reduced_files, workers, progress,
                                                                  log_dir=log_dir)
                    if retry_failures:
                        _progress_event(progress, "extract_denied_retry_failed",
                                        failures=retry_failures[:5])
                        return None, denied
                    parallel_seconds += retry_seconds
                    excluded = set(denied)
                    _progress_event(progress, "extract_denied_skipped", count=len(denied),
                                    files=sorted(str(member) for member in denied),
                                    seconds=round(retry_seconds, 1))
                    records = [record for record in records if record["path"] not in denied]
                else:
                    _progress_event(progress, "extract_denied_retried", groups=len(failed_groups),
                                    workers=1, complete=True, seconds=round(serial_seconds, 1))
            else:
                _progress_event(progress, "extract_denied_retried", groups=len(failed_groups),
                                workers=workers, complete=True, seconds=round(plain_seconds, 1))
        verify_7z_extraction(target, records)
        _progress_event(progress, "extract_parallel_done", segments=segments, groups=len(groups),
                        workers=workers, scaffold_objects=objects, scaffold_seconds=scaffold_seconds,
                        parallel_seconds=round(parallel_seconds, 1),
                        total_seconds=round(scaffold_seconds + parallel_seconds, 1))
        # 只有阶段 3 真的排除了成员，才把 denied 交出去；原样重跑成功后一个文件都没跳过，
        # 报成"跳过"就是记账错误（调用方会据此写 av-skipped.json）。
        return records, excluded
    except (OSError, ValueError, InstallError) as exc:
        _progress_event(progress, "extract_parallel_failed", error=str(exc))
        return None, set()
    finally:
        remove_owned_tree(list_dir)
        prune_group_log_runs(log_dir.parent, progress)


def _tree_has_entries(path):
    with os.scandir(path) as entries:
        return next(entries, None) is not None


def extract_legacy(extractor, archive, target, progress=None):
    target = Path(target)
    owner = target.with_name(target.name + ".owner.json")
    binding = {"archive": str(Path(archive).resolve()), "sha256": file_hash(archive)}
    if target.exists() and (not owner.is_file() or read_json(owner) != binding):
        raise InstallError("解压目录没有匹配的安装归属，未覆盖已有文件")
    if owner.exists() and read_json(owner) != binding:
        raise InstallError("解压暂存归属不同")
    if target.exists():
        reject_links(target)
    listing = subprocess.run([str(extractor), "l", "-slt", "-ba", "-sccUTF-8", str(archive)],
                             capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    records = parse_7z_listing(listing.stdout)
    # 上一轮的跳过记录先删掉：这一轮若一个文件都不用跳，留下的旧记录会被发布后的验收
    # 当成"当前这次"的事实——记录只能描述刚解压的这棵树。
    try:
        target.with_name(SKIP_RECORD_NAME).unlink(missing_ok=True)
    except OSError:
        pass
    # 系统已经提供了同名运行时的情况：不解压这些成员。安全软件拦的正是「新建运行时同名
    # DLL」，而这批文件在装了 VC++ 可再发行的机器上本来就用不到 —— 用户什么都不用做。
    records, redundant = redundant_runtime_members(records)
    skipped = [{"path": item["path"], "reason": "system_redundant", "system": item["system"]}
               for item in redundant]
    if skipped:
        _progress_event(progress, "extract_redundant_skipped", count=len(skipped),
                        files=[str(item["path"]) for item in skipped],
                        system=skipped[0]["system"])
        _progress_event(progress, "text", message="跳过 %d 个系统已有的运行时 DLL（不落盘）：%s"
                        % (len(skipped), "、".join(item["name"] for item in redundant)))
    write_json(owner, binding)
    target.mkdir(parents=True, exist_ok=True)
    effective, denied = _extract_parallel(extractor, archive, target, records,
                                          target.with_name(target.name + "-lists"), progress)
    skipped += [{"path": member, "reason": "security_denied", "system": ""}
                for member in sorted(denied)]
    if effective is None:
        # Either the listing is not the pinned shape or a child failed. The audited
        # single-process path must start from an empty tree, so the partial result is
        # removed (with retries) rather than merged into.
        if _tree_has_entries(target):
            if not remove_owned_tree(target):
                raise InstallError("并行解压失败且暂存无法清理，未回退；请检查安全软件后重试")
            target.mkdir(parents=True, exist_ok=True)
        # 单进程这条路会把整包解开，所以已知的两类跳过都要在这里显式排除，否则会再撞一次
        # 同样的拒写（运行时同名 DLL 也照样会被创建出来）。
        excluded = [item["path"] for item in redundant] + list(denied)
        records = [record for record in records if record["path"] not in denied]
        command = [str(extractor), "x", str(archive), "-o" + str(target), "-y", "-aoa", "-sccUTF-8"]
        command += ["-x!" + str(member).replace("/", "\\") for member in excluded]
        started = time.monotonic()
        subprocess.run(command, check=True)
        verify_7z_extraction(target, records)
        _progress_event(progress, "extract_single_done", members=len(records),
                        seconds=round(time.monotonic() - started, 1))
    roots = [path.parent for path in target.rglob("webui.py")
             if (path.parent / "runtime/python.exe").is_file()]
    if len(roots) != 1:
        raise InstallError("解压结果不能唯一定位GSV根目录；未猜测部署")
    if skipped:
        # 跳过必须有据可查：先登记（此时还没法验收 —— 验收会在发布之后、在最终位置上做，
        # 见 verify_deployed_skips 的说明：在待发布目录里启动运行时会挡住紧随其后的改名）。
        write_skip_record(target, archive, skipped, progress, required=True)
    return roots[0]


def patch_owned_pth(source, backup_dir):
    """Only called on installer-owned extracted/copied source, not user source."""
    source, backup_dir = Path(source).resolve(), Path(backup_dir)
    pth = source / deployment.USERS_PTH
    if not pth.is_file():
        raise InstallError("原包缺少users.pth")
    lines = pth.read_text(encoding="utf-8-sig").splitlines()
    if len(lines) not in (len(deployment.USERS_PATHS), len(deployment.LEGACY_USERS_PATHS)) or any(not line.strip() or line.lstrip().startswith("import ") for line in lines):
        raise InstallError("users.pth不是已审计的核心/原始目录项，未猜测重写")
    paths = [str((pth.parent / name).resolve()) for name in deployment.USERS_PATHS]
    if any(not Path(name).is_dir() for name in paths):
        raise InstallError("原包缺少users.pth所需目录")
    if lines == paths:
        return
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup = backup_dir / "users.pth.original"
    if not backup.exists():
        backup.write_bytes(pth.read_bytes())
    temporary = pth.with_name("users.pth.setup-part")
    temporary.write_text("\n".join(paths) + "\n", encoding="utf-8")
    # 只重试换入；临时名 users.pth.setup-part 与 .original 备份逻辑原样保留。
    retry_on_transient_handle(lambda: os.replace(temporary, pth))


PROBE = r'''
import json, sys, pathlib
import torch, torchaudio, transformers
result = {"python": sys.version.split()[0], "executable": sys.executable,
 "torch": torch.__version__, "torchaudio": torchaudio.__version__,
 "transformers": transformers.__version__, "cuda_build": torch.version.cuda,
 "cuda_available": torch.cuda.is_available(), "devices": [], "module_paths": {}}
runtime = pathlib.Path(sys.executable).resolve().parent
for name, module in (("torch",torch),("torchaudio",torchaudio),("transformers",transformers)):
 p = pathlib.Path(module.__file__).resolve()
 if not p.is_relative_to(runtime): raise RuntimeError(name+"来自运行时之外："+str(p))
 result["module_paths"][name] = str(p)
for i in range(torch.cuda.device_count()):
 try:
  with torch.cuda.device(i):
   p = torch.cuda.get_device_properties(i)
   tested=[]
   for dtype in (torch.float32,torch.float16):
    x = torch.ones((16,16),device="cuda:"+str(i),dtype=dtype)
    y = x @ x; torch.cuda.synchronize(i)
    if not torch.isfinite(y).all().item(): raise RuntimeError("非有限CUDA结果")
    tested.append(str(dtype))
   result["devices"].append({"index":i,"name":p.name,"memory":p.total_memory,
    "capability":[p.major,p.minor],"tensor_check":True,"precisions":tested})
 except Exception as exc:
  result["devices"].append({"index":i,"tensor_check":False,"error":str(exc)})
if len(sys.argv)>1 and sys.argv[1]=="asr":
 import faster_whisper,ctranslate2,av
 result["asr"]={"faster_whisper":faster_whisper.__version__,"ctranslate2":ctranslate2.__version__,"av":av.__version__,
  "cuda_device_count":ctranslate2.get_cuda_device_count(),"compute_types":{}}
 for name,module in (("faster_whisper",faster_whisper),("ctranslate2",ctranslate2),("av",av)):
  p=pathlib.Path(module.__file__).resolve()
  if not p.is_relative_to(runtime): raise RuntimeError(name+"来自运行时之外")
  result["module_paths"][name]=str(p)
 for i in range(ctranslate2.get_cuda_device_count()):
  result["asr"]["compute_types"][str(i)]=sorted(ctranslate2.get_supported_compute_types("cuda",i))
 if "unified" in sys.argv[2:]:
  import funasr, importlib.metadata
  p=pathlib.Path(funasr.__file__).resolve()
  if not p.is_relative_to(runtime): raise RuntimeError("funasr来自运行时之外")
  result["module_paths"]["funasr"]=str(p)
  result["asr"]["funasr"]=importlib.metadata.version("funasr")
print("VOICEWT_SETUP_PROBE="+json.dumps(result,ensure_ascii=False))
'''


# Failure classes: the console and report-*.json have to say which retry a user owes the
# install -- another attempt on the network, a re-pinned component, or free disk space.
NETWORK_FAILURE = re.compile(r"timed out|connection|502|503|504|URLError|Read timed out", re.IGNORECASE)
VERIFICATION_FAILURE = re.compile(r"组件字节校验|源码基线|校验失败")
SPACE_FAILURE = re.compile(r"low_space|空间|No space")
# 安全软件拒写：这不是网络问题，重试只会再被拒一次（2026-10-17 实测被当网络重试了三次、
# 白等约 35 分钟）。分类排在 network 前面：真凶先说话。
SECURITY_FAILURE = re.compile(r"安全软件拒绝|Errno 13|Permission denied|WinError 5\b|WinError 32\b",
                              re.IGNORECASE)


def classify_install_error(exc):
    """security | network | verification | space | other: the exception type first, then the message.

    The type comes first because v5_deployment wraps an exhausted retry as
    TransientNetworkError, and that wrapper's own message is free to repeat whatever the
    child process printed. The class is read off the module by attribute so this module
    still answers by message alone when the wrapper is not there.

    ``security`` is checked before ``network``: a refused write is not worth retrying, and
    calling it "network" sent the user to the wrong next step ("retry") instead of the right
    one ("allow the file or change the runtime").
    """
    message = str(exc)
    if SECURITY_FAILURE.search(message):
        return "security"
    transient = getattr(v5_deployment, "TransientNetworkError", None)
    if isinstance(transient, type) and isinstance(exc, transient):
        return "network"
    if NETWORK_FAILURE.search(message):
        return "network"
    if VERIFICATION_FAILURE.search(message):
        return "verification"
    if SPACE_FAILURE.search(message):
        return "space"
    return "other"


# A publish that died mid-way renamed the extraction into tool/.gsv-staging (or into the
# target), and journals where it stood. deployment owns which statuses those are and whether
# the trees they name still exist, so the installer asks deployment's single rule
# (publish_journal_resumable) instead of keeping its own list: a second list is how "moving"
# was left out here and re-extracted 8.84 GB for nothing, and adopting a claim whose staging
# directory is gone is how every retry died on "源目录无效" without ever reaching the
# re-download branch.
def _resumable_publish(journal):
    """deployment's answer on whether this journal still describes bytes that exist.

    A deployment without the helper (an older tree dropped next to a newer installer) is the
    conservative answer: no resume, and the historical path runs unchanged.
    """
    decider = getattr(deployment, "publish_journal_resumable", None)
    if not callable(decider) or not journal:
        return False
    try:
        return bool(decider(journal))
    except OSError:
        # A file layer that will not answer the existence question is not a resume either.
        return False


def _interrupted_publish(tool, source_root):
    """deployment's journal for a publish that stopped with this source, or None.

    deployment owns the staging layout, so it answers -- and only for a journal naming
    exactly ``source_root``, which is what keeps somebody else's staging directory out of
    reach. A missing helper (or an unreadable journal) is the conservative answer: no
    resume, and the historical path runs unchanged.
    """
    reader = getattr(deployment, "interrupted_publish", None)
    if not callable(reader):
        return None
    try:
        return reader(tool, source_root)
    except (OSError, ValueError):
        # An unreadable journal is not a resume: fall through to the normal path, which
        # still refuses to overwrite anything it does not own.
        return None


class Installer:
    def __init__(self, app, source=None, include_whisper=True, components=None):
        self.app = Path(app).resolve()
        self.source = Path(source).resolve() if source else None
        # ``components`` is the component selection's entry point; None keeps the historical meaning
        # of these arguments exactly: everything, with whisper dropped only when --skip-whisper
        # asked for that. resolve() then re-adds whatever a kept component cannot do without, so a
        # selection can never describe an install that breaks partway through.
        requested = tuple(components) if components is not None else component_plan.COMPONENTS
        if not include_whisper:
            requested = tuple(name for name in requested if name != "whisper")
        self.components, self.component_additions = component_plan.resolve(requested)
        self.include_whisper = "whisper" in self.components
        from .tool_paths import ToolPaths
        self.paths = ToolPaths(self.app)
        self.tool = self.paths.tool_dir
        self.stage = self.tool.parent / "verification/install"
        self.legacy = self.tool / "gsv"
        self.v5 = self.legacy / "bundles" / v5_deployment.BUNDLE_ID
        for path in (self.tool, self.stage, self.legacy, self.v5):
            if not path.resolve().is_relative_to(self.app):
                raise InstallError("安装目标链接超出本项目；未写入")
        self.events = []
        self.report_path = None
        # A full hash pass over tool/gsv costs minutes. Within one process the deployed
        # tree cannot change underneath us (deployment holds the tool lock), and the
        # same run verified it already, so remember that and never pay for it twice.
        self.legacy_hash_verified = False
        self._legacy_import_verification = None
        self.report = {"schema_version": 1, "installer_version": INSTALL_VERSION,
                       "started_at": utc_now(), "status": "pending", "steps": [], "probes": {},
                       "selection": self.selection_report()}

    def _event(self, phase, **fields):
        event = dict(phase=phase, time=utc_now(), **fields)
        self.events.append(event)
        print(json.dumps(event, ensure_ascii=False), flush=True)
        if self.report_path:
            with self.report_path.with_suffix(".jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    def _active_runtime(self):
        if self.components == ("ffmpeg",):
            return None
        self._require_inline_maintenance()
        from .runtime_profile import resolve_runtime
        try:
            return resolve_runtime(self.legacy)
        except ValueError as exc:
            raise InstallError(str(exc)) from exc

    def _require_inline_maintenance(self):
        # This historical installer owns only inline components. It must not
        # execute/repair them and present that result as the registered package.
        if self.components == ("ffmpeg",):
            return
        from .tool_paths import ToolPaths
        if ToolPaths(self.app).optional_gsv_state() is not None:
            raise InstallError("当前已有可选GSV注册记录。此整合包维护入口不检查或恢复旧inline环境；"
                               "请在主程序“可选工具包”管理，并通过实际任务预检验证所选组件。未启动旧解释器。")

    def _baseline(self, target, v5=False):
        if (Path(target) / "gsv_profile.json").is_file():
            baseline, fingerprint, _ = gsv_profile.verify_profile(
                target, "v5" if v5 else "legacy", self.app / "voicepack_backend")
            return baseline, fingerprint
        if v5:
            baseline_path = self.app / "voicepack_backend/source_baseline_v5.json"
        else:
            from .source_baselines import select_baseline_path
            baseline_path = select_baseline_path(target, self.app / "voicepack_backend")
        baseline, fingerprint, _ = deployment._baseline(target, baseline_path)
        if len(baseline["files"]) != (278 if v5 else 187):
            raise InstallError("源码基线条目数不符合项目已审计版本")
        if v5 and baseline.get("commit") != v5_deployment.COMMIT:
            raise InstallError("V5源码基线commit不匹配")
        return baseline, fingerprint

    def _source_baseline_path(self, target, v5=False):
        if (Path(target) / "gsv_profile.json").is_file():
            return gsv_profile.profile_baseline_path(
                target, "v5" if v5 else "legacy", self.app / "voicepack_backend")
        if v5:
            return self.app / "voicepack_backend/source_baseline_v5.json"
        from .source_baselines import select_baseline_path
        return select_baseline_path(target, self.app / "voicepack_backend")

    def _project_owned_source(self, source, v5=False):
        """Project only a private, verified extraction/copy; never a user's source."""
        source = gsv_profile.reject_reparse_path(source).resolve()
        if not source.is_relative_to(self.stage.resolve()):
            raise InstallError("轻量化只允许安装器私有暂存目录，未修改原组件")
        if not v5:
            nested = self._owned_nested_v5(source)
            # A valid root cannot bless an unknown or mixed nested bundle. All
            # nested identity checks precede root source/resource deletion.
            if not (source / gsv_profile.INTENT_NAME).is_file():
                self._baseline(source)
            if nested is not None:
                self._project_owned_source(nested, v5=True)
        # The profile keeps its own immutable source baseline and verifies every
        # retained source hash. It cannot bless a per-file mixture or unknown tree.
        gsv_profile.project_tree(source, "v5" if v5 else "legacy", owned_staging=True,
                                 baseline_dir=self.app / "voicepack_backend")
        self._baseline(source, v5=v5)
        if v5:
            self._refresh_owned_v5_manifest(source)
        self._event("core_profile_verified", profile=gsv_profile.PROFILE_ID,
                    bundle="v5" if v5 else "legacy", source=str(source))
        return self._source_baseline_path(source, v5=v5)

    def _refresh_owned_v5_manifest(self, source):
        """Refresh optional copied inventory without losing runtime provenance."""
        manifest_path = source / "component_manifest.json"
        manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
        files, _directories = deployment._inventory(source)
        files.pop("component_manifest.json", None)
        if "files" in manifest:
            manifest["files"] = {name: {"size": path.stat().st_size, "sha256": file_hash(path)}
                                 for name, path in files.items()}
        manifest["installed_payload_bytes"] = sum(path.stat().st_size for path in files.values())
        manifest["installed_bytes_convention"] = "payload excluding component_manifest.json"
        manifest["installed_bytes"] = manifest["installed_payload_bytes"]
        write_json(manifest_path, manifest)

    def _owned_nested_v5(self, source):
        """Validate the sole supported nested bundle, without touching --source."""
        directory = gsv_profile.reject_reparse_path(Path(source) / "bundles")
        if not directory.exists():
            return None
        if not directory.is_dir():
            raise InstallError("暂存bundles不是目录；未裁剪")
        entries = list(directory.iterdir())
        if any(path.name != v5_deployment.BUNDLE_ID or not path.is_dir() for path in entries):
            raise InstallError("暂存含未知嵌套bundle；未删除或混合")
        if not entries:
            return None
        nested = gsv_profile.reject_reparse_path(entries[0])
        reject_links(nested)
        manifest = read_json(nested / "component_manifest.json", limit=MANIFEST_JSON_BYTES)
        if (not isinstance(manifest, dict) or manifest.get("bundle_id") != v5_deployment.BUNDLE_ID or
                manifest.get("commit") != v5_deployment.COMMIT):
            raise InstallError("嵌套V5组件bundle/commit不匹配；未裁剪")
        projection_intent = nested / gsv_profile.INTENT_NAME
        if projection_intent.is_file() and not (nested / gsv_profile.RECEIPT_NAME).is_file():
            # The bounded projection checks its complete retained bytes and
            # precise missing-file plan. Do not demand deleted full files or
            # recopy them from the external source while resuming our own stage.
            expected = read_json(self.app / "voicepack_backend/source_baseline_v5.json")
            core = read_json(self.app / "voicepack_backend" / gsv_profile.BASELINES["source_baseline_v5.json"])
            allowed = {deployment.object_hash(expected["files"]), deployment.object_hash(core["files"])}
            if manifest.get("source_fingerprint") not in allowed:
                raise InstallError("嵌套V5续传清单身份未知；未裁剪")
        else:
            _baseline, fingerprint = self._baseline(nested, v5=True)
            if manifest.get("source_fingerprint") != fingerprint:
                raise InstallError("嵌套V5源码与组件清单混合；未裁剪")
        if "files" in manifest:
            if not isinstance(manifest["files"], dict) or not manifest["files"]:
                raise InstallError("嵌套V5文件清单无效")
            # A crash after core-marker publication but before inventory refresh
            # leaves the old full inventory. Only this stage's bounded deletion
            # journals explain missing paths; every remaining byte is rechecked.
            parent = read_json(self.app / "voicepack_backend/source_baseline_v5.json")
            core = read_json(self.app / "voicepack_backend" / gsv_profile.BASELINES["source_baseline_v5.json"])
            policy = read_json(self.app / "voicepack_backend/gsv_core_removed_assets.json")["files"]["v5"]
            source_removals = {name: parent["files"][name] for name in core["removed_source_files"]}
            permitted = set(source_removals) | set(policy)
            planned = read_json(projection_intent).get("targets", []) if projection_intent.is_file() else []
            if not isinstance(planned, list) or any(not isinstance(name, str) or name not in permitted for name in planned):
                raise InstallError("嵌套V5续传意图含非固定策略目标；未裁剪")
            missing_allowed = set()
            for name in planned:
                original = manifest["files"].get(name)
                fixed = policy.get(name)
                if original is not None and ((name in source_removals and original.get("sha256") == source_removals[name]) or
                        (fixed and original.get("size") == fixed["size"] and original.get("sha256") == fixed["sha256"])):
                    missing_allowed.add(name)
            missing_allowed.update(gsv_profile.verified_cache_removal_paths(
                nested, "v5", manifest["files"], source_removals))
            remaining = {}
            for name, entry in manifest["files"].items():
                path = nested / name
                if not path.exists() and name in missing_allowed:
                    continue
                remaining[name] = entry
            deployment._verify_files(nested, remaining)
        return nested

    def _has_owned_projection(self, source):
        source = Path(source)
        nested = source / "bundles" / v5_deployment.BUNDLE_ID
        return any((root / name).is_file() for root in (source, nested)
                   for name in (gsv_profile.INTENT_NAME, gsv_profile.RECEIPT_NAME,
                                gsv_profile.CACHE_INTENT_NAME))

    def _legacy(self, quick=False):
        if not self.legacy.exists():
            return False
        manifest_path = self.tool / "component_manifest.json"
        if not manifest_path.is_file():
            raise InstallError("已有tool/gsv没有来源清单，拒绝覆盖。请先核对现有安装。")
        manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
        _, fingerprint = self._baseline(self.legacy)
        if (manifest.get("component") != "gsv" or manifest.get("source_fingerprint") != fingerprint
                or not isinstance(manifest.get("files"), dict) or not manifest["files"]):
            raise InstallError("已有GSV清单或源码身份不匹配；未覆盖")
        if self._active_runtime() is not None:
            # The legacy receipt still proves retained source provenance; its
            # archived CP39 runtime is no longer an executable dependency.
            return True
        # source_root is provenance, not a dependency on the original machine.
        if not quick and not self.legacy_hash_verified:
            def file_progress(event):
                if event["completed"] % 1000 == 0 or event["completed"] == event["total"]:
                    self._event("legacy_file_check", completed=event["completed"], total=event["total"])
            deployment._verify_files(self.legacy, manifest["files"], file_progress)
            self.legacy_hash_verified = True
        elif not quick:
            self._event("legacy_hash_reused", files=len(manifest["files"]))
        pth = self.legacy / deployment.USERS_PTH
        pth_lines = pth.read_text(encoding="utf-8-sig").splitlines()
        accepted_paths = [list(deployment.USERS_PATHS)]
        if not (self.legacy / "gsv_profile.json").is_file():
            accepted_paths.append(list(deployment.LEGACY_USERS_PATHS))
        if pth_lines not in accepted_paths:
            raise InstallError("已部署users.pth不是项目已审计便携目录配置；未修改现有运行时")
        for name in ("runtime/python.exe", "runtime/python39._pth", "runtime/ffmpeg.exe"):
            if not (self.legacy / name).is_file():
                raise InstallError("已有GSV缺少文件：" + name)
        return True

    def _v5_source(self):
        if not self.v5.exists():
            return False
        manifest_path = self.v5 / "component_manifest.json"
        if not manifest_path.is_file():
            raise InstallError("已有V5目录无组件清单，拒绝覆盖未知目录")
        manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
        _, fingerprint = self._baseline(self.v5, v5=True)
        if (manifest.get("bundle_id") != v5_deployment.BUNDLE_ID
                or manifest.get("commit") != v5_deployment.COMMIT
                or manifest.get("source_fingerprint") != fingerprint):
            raise InstallError("已有V5源码/组件身份不匹配，未覆盖")
        return True

    def _verify_legacy_skips(self, persist=True):
        """A published tree is not accepted by hashes alone after a skipped-file failure.

        Reuse only a successful check of the exact record and component identity in this
        Installer instance. A new invocation always rechecks; --check never changes state.
        """
        record = self.stage / SKIP_RECORD_NAME
        if not record.is_file():
            return verify_deployed_skips(self.legacy, self.stage, self._progress, persist=persist)
        manifest = self.tool / "component_manifest.json"
        def identity():
            return (str(self.legacy.resolve()), file_hash(record),
                    file_hash(manifest) if manifest.is_file() else None)
        key = identity()
        previous = self._legacy_import_verification
        if previous and previous["key"] == key and (not persist or previous["persisted"]):
            self._event("legacy_import_check_reused", read_only=not persist)
            return previous["probe"]
        probe = verify_deployed_skips(self.legacy, self.stage, self._progress, persist=persist)
        self._legacy_import_verification = {"key": identity(), "persisted": persist, "probe": probe}
        return probe

    def _v5_runtime(self):
        if not self._v5_source():
            return False
        if self._active_runtime() is not None:
            return True
        manifest = read_json(self.v5 / "component_manifest.json", limit=MANIFEST_JSON_BYTES)
        runtime = manifest.get("runtime", {})
        torch_pin = "%s+%s" % (v5_deployment.TORCH_VERSION, v5_deployment.TORCH_BUILD)
        complete = (manifest.get("status") == "runtime_installed"
                    and runtime.get("python_version") == "3.12.10"
                    and runtime.get("torch") == torch_pin
                    and runtime.get("torchaudio") == torch_pin
                    and runtime.get("transformers") == "4.51.3"
                    and (self.v5 / "runtime/python.exe").is_file())
        if complete:
            from .language_resources import verify_language_resources
            verify_language_resources(self.v5)
        return complete

    def _models(self):
        target = self.legacy / "GPT_SoVITS/pretrained_models/gsv-v5-pretrained"
        missing = []
        for name, (size, digest) in v5_deployment.MODEL_FILES.items():
            path = target / name
            if not path.exists():
                missing.append(name)
            elif not path.is_file() or path.stat().st_size != size or file_hash(path) != digest:
                raise InstallError("已有V5权重不匹配，未覆盖：" + name)
        receipt = self.tool / "v5_models_manifest.json"
        if receipt.exists():
            if read_json(receipt).get("revision") != v5_deployment.MODEL_REVISION:
                raise InstallError("V5模型清单修订不同，未覆盖")
        return not missing and receipt.is_file()

    def _whisper(self):
        target = self.legacy / "tools/asr/models/faster-whisper-large-v3"
        if not target.exists():
            return False
        for name, expected in deployment.WHISPER_FILES.items():
            path = target / name
            if (not path.is_file() or path.stat().st_size != expected["size"]
                    or (expected.get("sha256") and file_hash(path) != expected["sha256"])):
                raise InstallError("已有Whisper模型缺失或身份不同，未覆盖：" + name)
            if expected.get("git_blob"):
                import hashlib
                payload = path.read_bytes()
                digest = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()
                if digest != expected["git_blob"]:
                    raise InstallError("Whisper Git blob不匹配：" + name)
        receipt = self.tool / "faster_whisper_manifest.json"
        if not receipt.exists():
            raise InstallError("已有Whisper未找到正式清单，先核对，不覆盖")
        if read_json(receipt).get("revision") != deployment.HF_REVISION:
            raise InstallError("Whisper清单不是固定修订")
        return True

    def _ffmpeg(self):
        target = self.paths.export_ffmpeg_dir
        if not target.exists():
            return False
        receipt = target / "component_manifest.json"
        if not receipt.is_file():
            raise InstallError("已有FFmpeg目录无清单，未覆盖")
        manifest = read_json(receipt)
        if (manifest.get("component") != "export_ffmpeg"
                or manifest.get("archive_sha256") != deploy_ffmpeg.ARCHIVE_SHA256):
            raise InstallError("已有导出FFmpeg来源不同，未覆盖")
        for name, entry in manifest.get("files", {}).items():
            path = target / name
            if path.parent != target or not path.is_file() or file_hash(path) != entry["sha256"]:
                raise InstallError("导出FFmpeg文件校验失败：" + name)
        if not {"ffmpeg.exe", "ffprobe.exe", "LICENSE.txt"}.issubset(manifest.get("files", {})):
            raise InstallError("导出FFmpeg清单不完整")
        return True

    def selection_report(self):
        """What the current selection means, for an interface to explain rather than infer.

        ``added`` is the component a user declined coming back because something they kept needs
        it; the values name what pulled it in, so the panel can say "V5 needs the shared base
        models, which need the legacy package" instead of silently re-checking a box.
        """
        return {"selected": list(self.components),
                "skipped": [name for name in component_plan.COMPONENTS
                            if name not in set(self.components)],
                "added": {name: list(sources) for name, sources in sorted(self.component_additions.items())}}

    def plan(self):
        self._require_inline_maintenance()
        from .setup_assets import check_shared_assets
        def shared_complete():
            report = check_shared_assets(self.app)
            if report["conflicts"]:
                raise InstallError("共享资源冲突；未覆盖：" + json.dumps(report["conflicts"], ensure_ascii=False))
            return report["complete"]
        # The order is the historical one (whisper last, unlike the install steps) because the GUI
        # renders these rows in list order; a selection filters it, never re-sorts it.
        checks = [("legacy", lambda: self._legacy(quick=True)),
                  ("shared", shared_complete),
                  ("v5_source", self._v5_source), ("v5_runtime", self._v5_runtime),
                  ("v5_models", self._models), ("ffmpeg", self._ffmpeg), ("whisper", self._whisper)]
        # A component the user did not ask for is not "missing": reporting it missing would fail
        # --check for a deliberately partial install, so the selection filters the list instead.
        selected = set(self.components)
        output = []
        for name, check in checks:
            if name not in selected:
                continue
            try:
                output.append({"component": name, "status": "installed" if check() else "missing"})
            except (OSError, ValueError, InstallError) as exc:
                output.append({"component": name, "status": "conflict", "reason": str(exc)})
        return output

    def _probe(self, interpreter, version, torch_version, *, unified=False):
        from .application_paths import ApplicationPaths
        env = ApplicationPaths(self.app).child_environment()
        for name in ("PYTHONPATH", "PYTHONHOME", "CUDA_VISIBLE_DEVICES", "_CUDA_VISIBLE_DEVICES"):
            env.pop(name, None)
        env.update(PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", HF_HUB_OFFLINE="1",
                   TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1")
        if unified:
            from .portable_runtime import runtime_path
            env["PATH"] = runtime_path(self.legacy, env.get("PATH", ""))
        command = [str(interpreter), "-B", "-I", "-c", PROBE]
        if unified or self.include_whisper and version == "3.9.13":
            command.append("asr")
        if unified:
            command.append("unified")
        result = subprocess.run(command, cwd=str(self.stage if self.stage.exists() else self.app),
                                env=env, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
        if result.returncode:
            raise InstallError("运行时探测失败：%s\n%s" % (interpreter, result.stderr[-2500:]))
        lines = [line.partition("=")[2] for line in result.stdout.splitlines()
                 if line.startswith("VOICEWT_SETUP_PROBE=")]
        if len(lines) != 1:
            raise InstallError("没有收到运行时完整探测结果")
        data = json.loads(lines[0])
        if data["python"] != version or data["torch"] != torch_version or data.get("torchaudio") != torch_version:
            raise InstallError("运行时版本不匹配：" + json.dumps(data, ensure_ascii=False))
        if unified:
            if (Path(data.get("executable", "")).resolve() != Path(interpreter).resolve()
                    or data.get("transformers") != "4.51.3"
                    or any(data.get("asr", {}).get(name) != expected for name, expected in (
                        ("faster_whisper", "1.1.1"), ("ctranslate2", "4.6.0"),
                        ("av", "14.2.0"), ("funasr", "1.0.27")))):
                raise InstallError("统一运行环境或ASR实测版本与验收基线不符")
        if data["cuda_available"] and not any(card.get("tensor_check") for card in data["devices"]):
            raise InstallError("CUDA全部设备张量验证失败：" + json.dumps(data["devices"], ensure_ascii=False))
        return data

    def check(self):
        profile = self._active_runtime()
        plan = self.plan()
        for entry in plan:
            self._event("check", **entry)
        if any(entry["status"] != "installed" for entry in plan):
            raise InstallError("组件缺失或冲突；仅检查没有进行下载或安装")
        # Every verification below reaches into a component's own directory or runtime, so a
        # deliberately skipped component is skipped here too; --check on a partial install must
        # pass on the parts that are there instead of failing on the parts the user declined.
        probes = {}
        if profile is not None:
            from .runtime_profile import snapshot_runtime, verify_runtime
            verify_runtime(profile)
            probes["unified"] = self._probe(profile.python, "3.12.10", "2.7.1+cu128", unified=True)
            self.report["runtime_profile"] = snapshot_runtime(self.legacy)
        elif "legacy" in self.components:
            self._legacy()  # Full copied-file checks; no reliance on stale machine paths.
            self._verify_legacy_skips(persist=False)
            probes["legacy"] = self._probe(self.legacy / "runtime/python.exe", "3.9.13", "2.7.0+cu128")
        if profile is None and "v5_runtime" in self.components:
            probes["v5"] = self._probe(self.v5 / "runtime/python.exe", "3.12.10", "2.7.1+cu128")
            if probes["v5"]["transformers"] != "4.51.3":
                raise InstallError("V5 transformers不是固定版本")
        if "ffmpeg" in self.components:
            deploy_ffmpeg.verify_capabilities(self.paths.export_ffmpeg_dir)
        self.report["probes"] = probes
        self._event("checked", probes=probes, synthesis_verified=False)
        return self.report

    def _owned_source(self):
        baseline_file = self.app / "voicepack_backend/source_baseline.json"
        if self.source:
            if self.source.is_relative_to(self.tool) or self.app.is_relative_to(self.source) or self.stage.is_relative_to(self.source) or self.source.is_relative_to(self.stage):
                raise InstallError("--source不能与tool、安装暂存或本项目根包含/重叠")
            baseline, fingerprint = self._baseline(self.source)
            target = self.stage / "legacy-source-copy"
            binding = {"source": str(self.source), "fingerprint": fingerprint}
            receipt = self.stage / "legacy-source-copy.json"
            if target.exists() and not receipt.is_file():
                raise InstallError("源副本暂存无安装归属，未覆盖")
            if receipt.exists() and read_json(receipt) != binding:
                raise InstallError("源副本暂存属于另一来源；未混合续跑")
            write_json(receipt, binding)
            if target.exists():
                reject_links(target)
                if self._has_owned_projection(target):
                    self._project_owned_source(target)
                if (target / "gsv_profile.json").is_file():
                    self._baseline(target)
                    return target
            reject_links(self.source)
            files, directories = deployment._inventory(self.source, exclude=True)
            for name in directories:
                (target / name).mkdir(parents=True, exist_ok=True)
            for number, (name, original) in enumerate(sorted(files.items()), 1):
                destination = target / name
                # Never alter the original, including its users.pth.
                if not destination.is_file() or destination.stat().st_size != original.stat().st_size or file_hash(destination) != file_hash(original):
                    deployment._copy_file(original, destination)
                if number % 500 == 0:
                    self._event("copy_source", completed=number, total=len(files))
            self._baseline(target)
            return target
        extraction = self.stage / "legacy-extracted"
        receipt = self.stage / "legacy-extracted.json"
        binding = {"archive_sha256": LEGACY_SHA, "archive_size": LEGACY_SIZE}
        # A publish that died after renaming the extraction left its tree in deployment's
        # staging area, so the receipt below names a directory that no longer exists while
        # those bytes still do. Ask that journal first -- with the source the receipt
        # records, because deployment.interrupted_publish only answers for a journal naming
        # exactly that source -- and ask it before the download: resuming must not fetch and
        # re-hash 8.8 GB just to prove a tree this install already has. _resumable_publish
        # then checks that the journal's own trees are really there, because adopting a
        # claim for bytes somebody deleted would strand the run in publish_extracted's
        # "源目录无效" and never let it reach the re-download below.
        recorded = read_json(receipt) if receipt.is_file() else None
        journal = (_interrupted_publish(self.tool, Path(recorded["source"]))
                   if recorded and recorded.get("binding") == binding and recorded.get("source") else None)
        if recorded and recorded.get("binding") == binding and recorded.get("source"):
            owned = Path(recorded["source"])
            if not owned.resolve().is_relative_to(extraction.resolve()):
                raise InstallError("解压记录路径越界")
            if self._has_owned_projection(owned):
                # The persisted intent already binds a completely verified source.
                # Resume it offline before touching the multi-GB acquisition cache.
                self._project_owned_source(owned)
                return owned
        if _resumable_publish(journal):
            source = Path(journal.get("source") or recorded["source"])
            if not source.resolve().is_relative_to(extraction.resolve()):
                raise InstallError("发布日志记录的解压来源越界")
            for candidate in (Path(journal.get("stage", "")), Path(journal.get("target", ""))):
                if (candidate / "gsv_profile.json").is_file():
                    baseline_file = self._source_baseline_path(candidate)
                    break
            deployment.publish_extracted(source, self.tool, baseline_file, self._progress)
            # Returning the path would make _ensure_legacy publish -- and re-hash all 15 GB
            # -- a second time. None means "already published, only the receipts are left".
            return None
        archive = v5_deployment.download(LEGACY_URLS, self.stage / "downloads/legacy.7z", LEGACY_SIZE, LEGACY_SHA)
        if receipt.exists():
            if read_json(receipt).get("binding") != binding:
                raise InstallError("解压暂存来源不同；未覆盖")
            source = Path(read_json(receipt)["source"])
            if not source.resolve().is_relative_to(extraction.resolve()):
                raise InstallError("解压记录路径越界")
            if not source.is_dir():
                # deployment._baseline would answer "源码基线校验失败" for a missing file,
                # which reads like a corrupt download while the tree has simply been moved.
                raise InstallError("上次发布的解压树已不在 %s；请删除回执 %s 后重跑%s"
                                   % (source, receipt.name,
                                      "；发布日志 %s 记录的暂存同样不在，可一并删除"
                                      % (self.tool / deployment.JOURNAL_NAME) if journal else ""))
        else:
            from .setup_assets import ensure_extractor
            source = extract_legacy(ensure_extractor(self.app, progress=self._progress),
                                    archive, extraction, self._progress)
            write_json(receipt, {"binding": binding, "source": str(source)})
        # Only this installer-owned extraction may resume a recorded projection.
        # The profile rechecks its bound retained and not-yet-removed hashes.
        if self._has_owned_projection(source):
            self._project_owned_source(source)
        # A published archive name alone never replaces our audited baseline.
        # A verified, interrupted core projection is resumable without restoring
        # the removed modules from the original archive.
        if not (source / "gsv_profile.json").is_file():
            deployment._baseline(source, baseline_file)
        self._baseline(source)
        return source

    def _ensure_legacy(self):
        if self._legacy():
            self._verify_legacy_skips()
            return "verified_existing"
        source = self._owned_source()
        baseline_file = self.app / "voicepack_backend/source_baseline.json"
        if source is not None:
            # --source is already an owned copy here. Complete the core profile
            # before publication so removed resources never enter the installed tree.
            baseline_file = self._project_owned_source(source)
        ours = False
        if source is None:
            # _owned_source resumed an interrupted publish: the tree is already in place and
            # verified, so a second publish would only re-hash it. The receipts naming the
            # consumed extraction are what is left to drop.
            self._drop_extraction_receipts()
            ours = True
        elif self.source is None:
            # Installer-owned extraction: the bytes are already right, so move the tree
            # instead of rewriting all 15 GB through copy_gsv (~22 minutes faster).
            deployment.publish_extracted(source, self.tool, baseline_file, self._progress)
            self._drop_extraction_receipts()
            ours = True
        else:
            # A user-supplied bundle must never be consumed, so it is still copied.
            patch_owned_pth(source, self.stage / "backups")
            deployment.copy_gsv(source, self.tool, baseline_file, self._progress)
            # 这棵树不是我们解压的：上一次运行留下的跳过记录与它无关。留着就会被下面的验收
            # 当成"当前这次"的事实——一份好端端的自带源安装会因此报出驴唇不对马嘴的
            # "跳过运行时 DLL 后 import 失败"。
            try:
                (self.stage / SKIP_RECORD_NAME).unlink(missing_ok=True)
            except OSError:
                pass
        if not self._legacy(quick=True):
            raise InstallError("GSV部署后校验不完整")
        if ours:
            # 验收放在发布之后、在最终位置上：跑在待发布目录里会让改名撞上刚映射的 DLL
            # （2026-10-17 实测 WinError 5）；这里跑既避开窗口，也证明"装完之后能用"。
            # 只对安装器自己解压出来的树做：跳过记录描述的是那棵树。
            self._verify_legacy_skips()
        return "installed"

    def _drop_extraction_receipts(self):
        # The extraction no longer exists; drop its receipt so a later run re-extracts
        # from the verified archive instead of chasing a moved directory. missing_ok on the
        # owner file's unlink is the same treatment the receipt gets: checking is_file()
        # first only adds a window in which the file can go away and raise FileNotFoundError.
        (self.stage / "legacy-extracted.json").unlink(missing_ok=True)
        (self.stage / "legacy-extracted.owner.json").unlink(missing_ok=True)

    def _ensure_v5_source(self):
        if self._v5_source():
            return "verified_existing"
        # The existing helper writes its discovered baseline. Isolate that write;
        # repository baselines are immutable inputs, not installer outputs.
        shadow = self.stage / "v5-source-app"
        baseline_dir = shadow / "voicepack_backend"
        baseline_dir.mkdir(parents=True, exist_ok=True)
        expected = read_json(self.app / "voicepack_backend/source_baseline_v5.json")
        source = shadow / "tool/gsv/bundles" / v5_deployment.BUNDLE_ID
        if (source / gsv_profile.INTENT_NAME).is_file():
            self._project_owned_source(source, v5=True)
        if not (source / "gsv_profile.json").is_file():
            v5_deployment.source(shadow)
            observed = read_json(baseline_dir / "source_baseline_v5.json")
            if observed != expected:
                raise InstallError("下载源码与本项目已审计V5基线不同；保留暂存，不修改仓库基线")
        self._baseline(source, v5=True)
        self._project_owned_source(source, v5=True)
        self.v5.parent.mkdir(parents=True, exist_ok=True)
        if self.v5.exists():
            raise InstallError("V5目标出现安装竞争；未覆盖")
        # 新建场景的目录就位，与 publish_extracted 的 B 类排除不同：上一行刚确认目标
        # 不存在，rename 整体成功或整体失败，失败时校验过的暂存树原样保留、照旧交给
        # 续跑路径——重试不会掩盖该续跑的中断，耗尽后抛的仍是原始异常。
        retry_on_transient_handle(lambda: os.rename(source, self.v5), label="v5-source-publish")
        self._v5_source()
        return "installed"

    def _resume_v5_python(self, runtime):
        """Resume only our owned CPython extraction, preserving site-packages.

        The old helper treats python.exe alone as an extraction completion flag.
        Validate every pinned ZIP member here before letting it install packages.
        """
        runtime = Path(runtime)
        state = self.stage / "v5-runtime-owner.json"
        binding = {"bundle_id": v5_deployment.BUNDLE_ID, "root": str(self.v5), "version": INSTALL_VERSION}
        if not state.is_file() or read_json(state) != binding:
            raise InstallError("不能修复无安装归属的V5运行时")
        if runtime.exists():
            reject_links(runtime)
        archive = v5_deployment.download(V5_PYTHON_URL,
            self.tool / ".v5-staging/python-3.12.10-embed-amd64.zip", V5_PYTHON_SIZE, V5_PYTHON_SHA)
        restored = []
        with zipfile.ZipFile(archive) as bundle:
            members = bundle.infolist()
            paths = [safe_archive_path(member.filename) for member in members]
            names = [str(path).casefold() for path in paths]
            required = {"python.exe", "python312.dll", "python312.zip", "python312._pth", "license.txt"}
            if not required.issubset(names) or len(names) != len(set(names)):
                raise InstallError("V5 Python ZIP成员不完整或重复")
            # The pinned embeddable archive is flat. Refuse paths that could
            # overwrite separately installed dependency or user directories.
            if any(len(path.parts) != 1 or member.is_dir()
                   or (member.external_attr >> 16) & 0o170000 == 0o120000
                   for path, member in zip(paths, members)):
                raise InstallError("V5 Python ZIP不是已核验的平面运行时结构")
            bad = bundle.testzip()
            if bad:
                raise InstallError("V5 Python ZIP CRC错误：" + bad)
            runtime.mkdir(parents=True, exist_ok=True)
            for path, member in zip(paths, members):
                destination = runtime / str(path)
                payload = bundle.read(member)
                if member.filename == "python312._pth":
                    payload = V5_PTH_TEXT.encode("utf-8")
                if destination.is_file() and destination.read_bytes() == payload:
                    continue
                if destination.exists() and not destination.is_file():
                    raise InstallError("V5运行时文件位置被目录占用：" + str(destination))
                temporary = destination.with_name(destination.name + ".setup-part")
                with temporary.open("wb") as output:
                    output.write(payload)
                    output.flush()
                    os.fsync(output.fileno())
                # 临时名保持 .setup-part 原样；失败时它留在盘上，下次运行按内容比对重写。
                retry_on_transient_handle(lambda: os.replace(temporary, destination))
                restored.append(member.filename)
        self._event("v5_python_recovered", restored=restored, archive_sha256=V5_PYTHON_SHA)

    def _ensure_v5_runtime(self):
        if self._v5_runtime():
            return "verified_existing"
        runtime = self.v5 / "runtime"
        state = self.stage / "v5-runtime-owner.json"
        binding = {"bundle_id": v5_deployment.BUNDLE_ID, "root": str(self.v5), "version": INSTALL_VERSION}
        if runtime.exists() and (not state.is_file() or read_json(state) != binding):
            raise InstallError("V5已有未登记或不兼容运行时；不对未知环境执行pip安装")
        if state.exists() and read_json(state) != binding:
            raise InstallError("V5运行时暂存归属不同")
        write_json(state, binding)
        self._resume_v5_python(runtime)
        v5_deployment.dependencies(self.app)
        if not self._v5_runtime():
            raise InstallError("V5运行时安装后仍不完整")
        # This branch is bound to the newly installed runtime owner above;
        # verified_existing and all check-only paths remain strictly read-only.
        gsv_profile.prune_generated_caches(self.v5, "v5", owned_staging=True)
        self._refresh_owned_v5_manifest(self.v5)
        return "installed"

    def _ensure_models(self):
        if self._models():
            return "verified_existing"
        v5_deployment.models(self.app)
        if not self._models():
            raise InstallError("V5模型发布后校验不完整")
        return "installed"

    def _ensure_whisper(self):
        if self._whisper():
            return "verified_existing"
        deployment.publish_whisper(self.tool, allow_download=True, progress=self._progress)
        if not self._whisper():
            raise InstallError("Whisper模型部署后不完整")
        return "installed"

    def _ensure_ffmpeg(self):
        if self._ffmpeg():
            return "verified_existing"
        deploy_ffmpeg.deploy(self.app, self._progress)
        if not self._ffmpeg():
            raise InstallError("FFmpeg部署后不完整")
        return "installed"

    def _progress(self, event):
        self._event("component_progress", detail=event)

    def _step(self, name, operation):
        started = time.monotonic()
        self._event("step_started", component=name)
        outcome = operation()
        entry = {"component": name, "outcome": outcome, "seconds": round(time.monotonic() - started, 3)}
        self.report["steps"].append(entry)
        self._event("step_done", **entry)
        write_json(self.report_path, self.report)

    def _steps(self):
        """The install steps this selection runs, in the established dependency order.

        Order is not free: legacy publishes the tree shared writes into, and the V5 bundle needs its
        own source before a runtime can be placed inside it. The selection only removes entries here
        (component_plan.resolve() has already re-added anything a kept step needs), never re-sorts.
        """
        from .setup_assets import ensure_shared_assets
        steps = [("legacy", self._ensure_legacy),
                 ("shared", lambda: ensure_shared_assets(self.app, progress=self._progress)),
                 ("v5_source", self._ensure_v5_source),
                 ("v5_runtime", self._ensure_v5_runtime),
                 ("v5_models", self._ensure_models),
                 ("whisper", self._ensure_whisper),
                 ("ffmpeg", self._ensure_ffmpeg)]
        selected = set(self.components)
        return [(name, operation) for name, operation in steps if name in selected]

    def run(self, check=False, dry_run=False):
        portable_ffmpeg = self.paths.resource_root != self.app and self.components == ("ffmpeg",)
        if not portable_ffmpeg and not (self.app / "main.py").is_file():
            raise InstallError("不是Vocalis Studio源码根目录")
        profile = self._active_runtime()
        if profile is not None and not (check or dry_run):
            raise InstallError("已启用验收过的统一GSV运行环境；当前双环境安装／修复入口不可写入，"
                               "以免隐式恢复旧运行环境。可使用 --check 或 --dry-run；"
                               "如需回滚，请按部署备份记录操作。未下载或修改组件。")
        if dry_run:
            plan = self.plan()
            selection = self.selection_report()
            self._event("plan", components=plan, selection=selection, downloads_started=False)
            output = {"status": "dry_run", "components": plan, "selection": selection}
            if profile is not None:
                from .runtime_profile import snapshot_runtime
                output.update(runtime_profile=snapshot_runtime(self.legacy), installation_blocked=True)
            return output
        if check:
            return self.check()
        plan = self.plan()
        conflicts = [entry for entry in plan if entry["status"] == "conflict"]
        if conflicts:
            raise InstallError("发现现有组件冲突；未安装：" + json.dumps(conflicts, ensure_ascii=False))
        missing = [entry for entry in plan if entry["status"] == "missing"]
        # Report actual space; there is no invented minimum or target footprint.
        # The upstream legacy archive remains a verified acquisition source; its
        # temporary extraction/cache is not part of the published core savings.
        self._event("space", free=shutil.disk_usage(self.app).free,
                    profile=gsv_profile.PROFILE_ID, minimum_free_bytes=None,
                    temporary_archive_bytes=LEGACY_SIZE if any(
                        entry["component"] == "legacy" for entry in missing) else 0)
        self.stage.mkdir(parents=True, exist_ok=True)
        self.report_path = self.stage / ("report-" + time.strftime("%Y%m%d-%H%M%S") + "-%s.json" % os.getpid())
        try:
            # Separate app-installer lock: component helpers retain their own
            # tool lock, so we neither nest it nor create a second task backend.
            with deployment._lock(self.stage):
                self.report["status"] = "running"
                write_json(self.report_path, self.report)
                for name, operation in self._steps():
                    self._step(name, operation)
                self.check()
                self.report["status"] = "ready_for_app_validation"
                self.report["synthesis_verified"] = False
                self._event("installed", message=("导出 FFmpeg 检查完成。" if self.components == ("ffmpeg",)
                    else "组件检查完成；请启动程序重新检测设备并做短合成验收，不代表音质通过。"))
        except BaseException as exc:
            self.report["status"] = "cancelled" if isinstance(exc, KeyboardInterrupt) else "failed"
            self.report["error"] = str(exc)
            # The GUI only reads the stdout events (never report-*.json), so the class of
            # failure has to travel with both: "network" says retry, "verification" says
            # the bytes or the baseline are wrong, "space" says free the disk.
            self.report["error_class"] = classify_install_error(exc)
            self._event(self.report["status"], reason=str(exc),
                        error_class=self.report["error_class"])
            raise
        finally:
            self.report["finished_at"] = utc_now()
            write_json(self.report_path, self.report)
        return self.report


def _use_source_selection(app):
    """Activate the human-authored selection file: the only reader, and only behind --use-probe.

    The probe report is never consulted here — turning its numbers into this file is a step a
    person confirms (docs/source_selection_design_v3.md section 6.1). A missing, stale or broken
    file costs nothing but a warning, because load() cannot raise.
    """
    from . import source_probe, source_selection  # imported here: nothing without the flag needs the registry
    from .tool_paths import ToolPaths
    selection = source_selection.load(ToolPaths(app).tool_dir.parent / "verification/install/source_selection.json")
    registered = {source_probe.set_fingerprint(entry["identity"]) for entry in source_probe.probe_plan()}
    for fingerprint in selection.unmatched(registered):
        selection.warnings("指纹 %s 不属于当前任何候选集合（候选源已变或键写错），该条目忽略；请重新探测"
                           % fingerprint[:12])
    source_selection.activate(selection)
    return selection


def _component_names(values):
    names = []
    for value in values:
        names.extend(part for part in re.split(r"[,\s]+", str(value).strip()) if part)
    return names


def _requested_components(only, skipped, skip_whisper):
    """The flags' request as a bare list; the dependency closure is resolved once, downstream.

    ``--only`` replaces the default full list instead of narrowing a selection already made, so
    ``--only shared --skip legacy`` is a refusal the closure answers with legacy back plus a printed
    reason. That is the documented meaning of the graph, not a surprise at install time.
    """
    base = component_plan.COMPONENTS if not only else _component_names(only)
    drop = set(component_plan.validated(_component_names(skipped)))
    if skip_whisper:
        drop.add("whisper")
    return [name for name in component_plan.validated(base) if name not in drop]


def _describe_selection(requested):
    """Say, before any byte is downloaded, what the selection installs and what it silently drags in."""
    selected, added = component_plan.resolve(requested)
    sizes, notes = component_plan.pinned_bytes(), component_plan.SIZE_NOTES
    total = sum(sizes[name] for name in selected if name in sizes)
    # Binary unit, spelled as the GUI spells it: this number is divided by 1024**3, so
    # calling it "GB" advertised a decimal unit and disagreed with the panel by ~7 per cent.
    print("本批安装组件：%s（固定资源候选合计约 %.2f GiB；实际下载取决于缺项和缓存）"
          % ("、".join(component_plan.LABELS[name] for name in selected), total / 1024 ** 3),
          file=sys.stderr)
    for name in selected:
        if name not in sizes:
            print("  %s：%s" % (component_plan.LABELS[name], notes.get(name, "体积未固定")), file=sys.stderr)
    for name, sources in sorted(added.items()):
        print("  " + component_plan.added_note(name, sources), file=sys.stderr)
    skipped = [name for name in component_plan.COMPONENTS if name not in set(selected)]
    if skipped:
        print("本批不安装：%s" % "、".join(component_plan.LABELS[name] for name in skipped), file=sys.stderr)


def main(argv=None):
    from .application_paths import get_app_paths
    parser = argparse.ArgumentParser(description="Vocalis Studio显式组件安装／只读检查")
    parser.add_argument("--app-root", type=Path, default=get_app_paths().app_root)
    parser.add_argument("--source", type=Path, help="已有匹配旧GSV源，复制私有副本后部署，不改源")
    parser.add_argument("--skip-whisper", action="store_true", help="仅合成开发，不下载large-v3")
    parser.add_argument("--only", metavar="COMPONENT", action="append", default=[],
                        help="只装所列组件及其依赖（可逗号分隔或重复使用）；不传即全装。"
                             "可选：" + ", ".join(component_plan.COMPONENTS))
    parser.add_argument("--skip", metavar="COMPONENT", action="append", default=[],
                        help="在所列范围中去掉某组件；若它是保留组件的依赖，会被自动补回并说明原因")
    parser.add_argument("--check", action="store_true", help="离线只读组件和真实运行时检查")
    parser.add_argument("--dry-run", action="store_true", help="只列计划，不运行工具、不下载、不安装")
    parser.add_argument("--yes", action="store_true", help="明确允许所列大文件下载及项目内安装")
    parser.add_argument("--use-probe", action="store_true",
                        help="按 verification/install/source_selection.json 改下载候选顺序与通道；"
                             "不传则完全走内置顺序。只影响快慢，SHA-256 校验照旧")
    args = parser.parse_args(argv)
    try:
        requested = _requested_components(args.only, args.skip, args.skip_whisper)
        _describe_selection(requested)
    except component_plan.ComponentPlanError as exc:
        print("组件选择无效：" + str(exc), file=sys.stderr)
        return 2
    if not (args.check or args.dry_run or args.yes):
        print("将补齐缺失组件，可能下载十余GiB并需要数十GiB暂存；只写本项目，不覆盖身份不同组件。")
        if input("继续？[y/N] ").strip().casefold() not in ("y", "yes"):
            return 2
    if args.use_probe:
        _use_source_selection(args.app_root)
    try:
        from contextlib import nullcontext
        from .application_paths import ApplicationPaths
        scope = nullcontext() if args.check or args.dry_run else ApplicationPaths(args.app_root).process_environment()
        with scope:
            Installer(args.app_root, args.source, not args.skip_whisper, requested).run(args.check, args.dry_run)
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        print("安装/检查未完成：" + str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
