"""Small Python 3.9-compatible persistence helpers shared by workers."""

import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path


def utc_now():
    return datetime.now(timezone.utc).isoformat()


# Windows 上杀软/索引器会短暂持有新建文件的句柄，让 rename/replace 以 WinError 32（共享
# 冲突）、33（锁冲突）或 5（拒绝访问）失败——本机全量测试在 deploy_ffmpeg 的发布 rename
# 与 annotations 的修订换入上各实测过一次。这是唯一值得重试的三类错误：路径不存在、目标
# 冲突（183）等是真实状态，重试只会同样失败。33 本机遥测（305 次重试）未见，但上游
# storage.publish_new_directory 的独立实现同样收录（(5, 32, 33)），补上属同族对齐：
# 持久 33 的代价是有界白等满阶梯后抛原始异常，与 5 的持久形态同账。
TRANSIENT_HANDLE_ERRORS = (32, 33, 5)
# 默认 attempts=6 只会 sleep 前五档，实测合计 1.55s（第六档 1.6s 只在调用方提高 attempts 时
# 才用得到）：远小于一次真实部署/导入的工时，又足够让瞬时句柄释放。注意 5 也可能来自持久
# 状态（目标只读属性、目录 ACL 拒写），此时重试是白等满 1.55s 再抛原始异常——有界、且真因
# 不变，但批量逐条都会付这份等待。
RETRY_BACKOFF = (0.05, 0.1, 0.2, 0.4, 0.8, 1.6)
# 观测开关：默认 None，本模块一行都不输出，也不写盘。设 VOICEWT_IO_RETRY_TRACE=1 后，
# 每次实际重试往 stderr 打一行。stderr 是关键——它会被 install.ps1 收进
# verification/install/bootstrap-*.log，也会被 launcher 当 text 事件显示，因此跨进程
# （setup_install / worker / deployment 各自是独立进程）仍能汇总。
RETRY_TRACE_ENV = "VOICEWT_IO_RETRY_TRACE"
_RETRY_STATS = {}


def retry_stats():
    """{winerror: 次数} 的快照；真实装机验证后用来回答「到底触发了几次」。

    只统计本进程——部署路径的主要步骤各有子进程，跨进程汇总靠上面的 stderr 行。
    """
    return dict(_RETRY_STATS)


def reset_retry_stats():
    _RETRY_STATS.clear()


def _note_retry(winerror, attempt, label, backoff_seconds):
    _RETRY_STATS[winerror] = _RETRY_STATS.get(winerror, 0) + 1
    if os.environ.get(RETRY_TRACE_ENV):
        print("io-retry winerror=%s attempt=%d backoff=%.2fs label=%s"
              % (winerror, attempt, backoff_seconds, label or "-"), file=sys.stderr, flush=True)


def retry_on_transient_handle(operation, *, attempts=6, backoff=RETRY_BACKOFF, sleep=None,
                              label=""):
    """跑一次落盘换入操作，只对「瞬时句柄占用」按阶梯退避重试，其他错误立即抛出。

    ``operation`` 保持调用点自己的 rename/replace 语义（是否允许覆盖目标由调用点决定）；
    ``sleep`` 供测试注入，生产路径真等待。``label`` 只用于观测输出，不参与判断。
    """
    wait = sleep or time.sleep
    for attempt in range(attempts):
        try:
            return operation()
        except OSError as exc:
            transient = getattr(exc, "winerror", None) in TRANSIENT_HANDLE_ERRORS
            if not transient or attempt + 1 == attempts:
                raise
            delay = backoff[min(attempt, len(backoff) - 1)]
            _note_retry(getattr(exc, "winerror", None), attempt + 1, label, delay)
            wait(delay)


# 单个 JSON 文档的默认读取上限（4 MiB）。app_settings._MAX_SETTINGS_BYTES 是 256 KB——
# 那份文档是应用级固定形状的个人资料（昵称/简介/链接），行数不随用户数据增长，256 KB 就够。
# 项目记录不同：标注 metadata.json、参考卡片、导出记录都随样本/卡片数线性增长。本机实测
# 一行标注约 0.5–0.7 KB（绝对路径 + 64 位 SHA-256 + 文本），4 MiB 覆盖约 6–8k 行，是
# 「项目记录」这一档的合理上限；更大的合法文档（标注 manifest）必须由调用点显式放宽，
# 而不是把默认值往大改，否则本函数就失去「挡住被截断/被替换的巨型文件」的意义。
# 已知的「天然超大」清单不走这条默认值：`tool/component_manifest.json`（本机 24.5 MB，
# 逐文件 SHA-256）由 deployment / setup_install / inference / gsv_profile / bundles /
# tool_paths / component_overview 读取，那些调用点必须显式传更大的 limit。
MAX_JSON_BYTES = 4 * 1024 * 1024
AUDIO_TRACK_INDEX_BYTES = 64 * 1024 * 1024

# 组件清单是「天然超大」这一档：本机 tool/component_manifest.json 逐文件记 SHA-256，
# 已到 24.5 MB，随组件数增长。读它的调用点显式传这个上限；不要把它并进默认值，
# 否则项目记录那档就失去「超了就是损坏」的判别力。
MANIFEST_JSON_BYTES = 64 * 1024 * 1024


LAND_VOICEPACK_JSON = "land_voicepack.json"
LAND_VOICEPACK_JSON_BYTES = 16 * 1024 * 1024
AUDIO_PREPARATION_INDEX_BYTES = 64 * 1024 * 1024
AUDIO_EXPORT_INDEX_BYTES = 32 * 1024 * 1024
# These project indexes grow with the number of audio slots. The export index
# reached 4 MiB after 358 rows of a 1,093-slot delivery (about 12 MiB projected).
# Apply the same filename-specific ceiling to readers and atomic writers.
_JSON_RECORD_LIMITS = {
    LAND_VOICEPACK_JSON: LAND_VOICEPACK_JSON_BYTES,
    "audio_preparations.json": AUDIO_PREPARATION_INDEX_BYTES,
    "audio_exports.json": AUDIO_EXPORT_INDEX_BYTES,
}
_DEFAULT_READ_LIMIT = object()


def read_json(path, *, limit=_DEFAULT_READ_LIMIT):
    """有界读取一个 UTF-8(含 BOM) JSON 文档；超过 ``limit`` 字节即报错，不整读进内存。

    上限语义与 app_settings 的 ``_MAX_SETTINGS_BYTES``（256 KB）同源：都是「这份文档
    按设计不可能这么大，超了就是损坏或被换成了别的东西」。默认 4 MiB 的理由见
    ``MAX_JSON_BYTES``；真正会变大的文档（标注 manifest）在调用点显式传更大的 limit。

    先 stat 预检再按 limit+1 字节有界读取：两次读之间文件被原子替换/追加也不会把
    整份超大文件读进来，只会以同样的错误失败。读取本身套 ``retry_on_transient_handle``：
    另一个进程正在 os.replace 这份文件时，这边 open/read 可能瞬时撞上 WinError 5/32
    ——与写侧同族的瞬时句柄错误（退避档数见下），不是真失败。
    """
    path = Path(path)
    name = path.name.casefold()
    ceiling = _JSON_RECORD_LIMITS.get(name)
    if limit is _DEFAULT_READ_LIMIT:
        limit = ceiling if ceiling is not None else MAX_JSON_BYTES
    if type(limit) is not int or limit <= 0:
        raise ValueError("JSON 读取上限必须为正整数：%r" % (limit,))
    if ceiling is not None:
        limit = min(limit, ceiling)

    def _bounded_read():
        size = path.stat().st_size
        if size > limit:
            raise ValueError("JSON 文件超过读取上限（%d > %d 字节）：%s" % (size, limit, path))
        with path.open("rb") as handle:
            raw = handle.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("JSON 文件超过读取上限（>%d 字节）：%s" % (limit, path))
        return raw

    # attempts=5（退避 0.05+0.1+0.2+0.4 = 0.75s 上限）：写侧的 os.replace 会被「还开着
    # 读句柄」的读者按 WinError 5 挡住并自己重试，读者这侧同样会在换入的瞬间被拒；只留
    # 一两档不够跨过一次完整的写侧重试，五档才覆盖「对方写-换入-释放」的一个来回。
    value = json.loads(retry_on_transient_handle(_bounded_read, attempts=5, label="read_json")
                       .decode("utf-8-sig"))
    if name == LAND_VOICEPACK_JSON:
        from .land_voicepack_format import decode
        return decode(value)
    return value


def read_audio_track_index(path):
    """Read only the project-owned audio_tracks.json addressed by the caller."""
    try:
        value = read_json(path, limit=AUDIO_TRACK_INDEX_BYTES)
    except (ValueError, RecursionError) as exc:
        raise ValueError("无法读取音轨登记 %s：%s" % (path, exc)) from exc
    if not isinstance(value, dict):
        raise ValueError("音轨登记必须为 JSON 对象：%s" % path)
    return value


_LEASE_STATE = threading.local()


@contextmanager
def exclusive_store_lease(path, *, lock_dir=None):
    """跨进程独占租约，包住单个存储文件的「读出→改→整份写回」（E2）。

    五个存储（设备偏好/标注/参考卡片/导出设置/合成草稿）的 CAS 都只在进程内的
    ``annotations._lock`` 里比较修订，落盘却只拿项目共享租约：两个进程可以同时读到
    修订 N、双双通过 CAS 检查，再先后写出同一个 N+1——等修订的后写者被整份覆盖，
    静默丢一次更新。独占租约让「读修订 + 比较 + 写回」成为真正的一段临界区；拿不到
    就抛 ``ProjectBusyError``（非阻塞，绝不自旋），由各存储转成自己的冲突异常。

    锁名 ``.<文件名>.lock`` 与文件同目录：同一目录里 ``.vocalis-write.lock`` 是项目
    租约，两者含义不同、不能互相顶掉。``lock_dir`` 只给「数据目录必须保持纯净」的
    存储改放锁文件用（标注修订树里要能空到零条目），锁名仍由被保护的文档派生。
    调用方必须**先**拿项目租约（``project_writer`` 装饰器）**再**进这里，与迁移流程的
    加锁顺序一致，避免与 ``migration_barrier`` 反向持锁。同线程重入直接放行：
    ``save_revision`` 会在已持锁时调用 ``register_result``/``activate_revision``，
    第二次 LockFileEx 在同一进程的另一个句柄上必然被拒。

    锁文件不删除（与 ``app_settings`` 的方向一致）：删掉它会在「旧句柄仍持锁、新目录
    项已无锁」之间劈开租约，宁可在数据旁留一个 0 字节的稳定文件。
    """
    from .project_access import file_lease
    path = Path(path)
    key = os.path.normcase(str(path.resolve()))
    held = getattr(_LEASE_STATE, "held", None)
    if held is None:
        held = _LEASE_STATE.held = set()
    if key in held:
        yield
        return
    directory = Path(lock_dir) if lock_dir is not None else path.parent
    directory.mkdir(parents=True, exist_ok=True)
    with file_lease(directory, lock_name="." + path.name + ".lock"):
        held.add(key)
        try:
            yield
        finally:
            held.discard(key)


def write_text_atomic(path, text, *, encoding="utf-8", newline=None):
    """整段文本原子落盘：私有随机临时名 → fsync → 换入（瞬时句柄重试）→ 加固清理。

    适用边界：单个「已在手的完整文本」换入某个文件路径（标注 .list、设置文本、证书 PEM
    这类）。本函数不适用于大目录树改名，也不适用于有 journal 续跑的发布路径（如
    ``deployment.publish_extracted``）——那些调用点靠「失败就保留暂存树、下次运行继续」
    兜底，换成静默重试会二次移动已有状态的树、掩盖真实中断。多步事务（校验→备份→换入→
    登记→回滚，如 ``audio_export`` 的发布）同样不适用：换入只是其中一步，只能在调用点
    就地套 ``retry_on_transient_handle``。

    ``newline`` 原样交给文本写入：默认 None 时 '\\n' 按系统分隔符转换（Windows 为 CRLF），
    调用点要保持既有文件的换行语义就必须沿用这个默认值。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding=encoding, newline=newline,
                                         dir=str(path.parent), prefix="." + path.name,
                                         suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        retry_on_transient_handle(lambda: os.replace(str(temporary), str(path)))
        temporary = None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                # 杀软握着半写的临时文件时清理会失败：留着它，好过盖掉换入的真实失败。
                pass
    return path


def _write_json_unlocked(path, value, *, limit=None):
    name = Path(path).name.casefold()
    ceiling = _JSON_RECORD_LIMITS.get(name)
    if ceiling is not None:
        limit = ceiling if limit is None else min(limit, ceiling)
    if name == LAND_VOICEPACK_JSON:
        from .land_voicepack_format import encode
        value = encode(value)
    # json.dumps 与既有 json.dump 逐字节同形（ensure_ascii=False、indent=2、同一文本包装
    # 的换行转换）；换入与清理的加固全部由 write_text_atomic 承担。
    text = json.dumps(value, ensure_ascii=False, indent=2)
    if limit is None:
        write_text_atomic(path, text)
        return
    # Make the ordinary text-mode newline conversion explicit so the checked
    # bytes exactly match the bytes written, including CRLF on Windows.
    text = text.replace("\n", os.linesep)
    size = len(text.encode("utf-8"))
    if size > limit:
        raise ValueError("JSON 文件超过写入上限（%d > %d 字节）：%s" % (size, limit, path))
    write_text_atomic(path, text, newline="")


def write_json(path, value, *, limit=None):
    # 上游 project_access 的 scope 锁包住我方加固原子写：项目路径上与迁移流程互斥；
    # 非项目路径（安装期写 verification/install 等）按 project_write_scope 的定义直接放行。
    from .project_access import write_scope_for
    with write_scope_for(path):
        _write_json_unlocked(path, value, limit=limit)
        record = Path(path)
        if ((record.parent.parent.name, record.name) in {("d", "manifest.json"), ("t", "run.json")}
                and record.parent.name.isdecimal()):
            _invalidate_runs(record.parent.parent.resolve())


def file_hash(path):
    from .runtime_diagnostics import current
    measurement = current()
    if measurement is not None:
        started = time.perf_counter()
        size = calls = 0
        failed = True
        digest = hashlib.sha256()
        try:
            with Path(path).open("rb") as handle:
                while True:
                    chunk = handle.read(1024 * 1024)
                    calls += 1
                    size += len(chunk)
                    if not chunk:
                        break
                    digest.update(chunk)
            failed = False
            return digest.hexdigest()
        finally:
            measurement.hash_read(size, calls, time.perf_counter() - started, failed)
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def object_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def safe_id(value, label="ID"):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value):
        raise ValueError("无效的%s：%r" % (label, value))
    return value


def publish_new_directory(source, destination):
    """Bounded Windows sharing retry; never replaces an existing destination."""
    source, destination = Path(source), Path(destination)
    for attempt in range(8):
        if destination.exists():
            raise FileExistsError("目标目录已存在，未覆盖：" + str(destination))
        try:
            source.rename(destination)
            return
        except PermissionError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 7:
                raise
            time.sleep(.05 * (attempt + 1))


def contained_path(root, path):
    root, path = Path(root).resolve(), Path(path).resolve()
    try:
        path.relative_to(root)
    except ValueError:
        raise ValueError("输出路径超出项目目录：%s" % path)
    return path


def _short_runs(root, prefix, filename):
    parent = root / prefix
    if not parent.is_dir():
        return
    contained_path(root, parent)
    for directory in parent.iterdir():
        if re.fullmatch(r"[0-9]{4,}", directory.name) and (directory / filename).is_file():
            contained_path(parent, directory / filename)
            yield directory


def _run_dirs(root, prefix, filename):
    root = Path(root)
    for record in root.glob("*/" + filename):
        if record.is_file():
            contained_path(root, record)
            yield record.parent
    yield from _short_runs(root, prefix, filename)


def iter_dataset_dirs(version_root):
    return _run_dirs(version_root, "d", "manifest.json")


def iter_training_dirs(version_root):
    return _run_dirs(version_root, "t", "run.json")


@lru_cache(maxsize=1024)
def _run_id(record, key, stamp):
    # Our manifest/run starts with schema_version and the full ID. Avoid
    # materializing all sample/weight lists just to locate one run. Accept
    # other JSON key orders via the normal reader as well.
    with record.open("rb") as stream:
        head = stream.read(256)
    match = re.match(rb'\s*\{\s*"schema_version"\s*:\s*1\s*,\s*"' + key.encode("ascii")
                     + rb'"\s*:\s*"([A-Za-z0-9_-]{1,80})"', head)
    if match:
        return match[1].decode("ascii")
    document = read_json(record)
    return document.get(key) if isinstance(document, dict) else None


@lru_cache(maxsize=32)
def _run_scope(parent):
    # One bounded set of scopes, keyed by the resolved speaker/version/d or t.
    return threading.Lock(), {}


def _invalidate_runs(parent):
    lock, paths = _run_scope(parent)
    with lock:
        paths.clear()


def _marker_id(record, key):
    try:
        stat = record.stat()
        return _run_id(record, key, (stat.st_ino, stat.st_mtime_ns, stat.st_size))
    except (OSError, ValueError):
        return None


def _find_run(root, identifier, prefix, filename, key):
    root = Path(root)
    legacy = contained_path(root, root / safe_id(identifier, key))
    if (legacy / filename).is_file():
        return legacy
    parent = contained_path(root, root / prefix)
    lock, paths = _run_scope(parent)
    with lock:
        try:
            stat = parent.stat()
        except FileNotFoundError:
            return legacy
        stamp = (stat.st_ino, stat.st_mtime_ns)
        names = paths.get((stamp, identifier), ())
        if len(names) == 1:
            directory = root / prefix / names[0]
            record = directory / filename
            contained_path(parent, record)
            if _marker_id(record, key) == identifier:
                return directory

        # A worker may commit into a reserved directory without changing the
        # parent's mtime. Never cache a miss, incomplete record or ambiguity.
        fresh = {}
        for directory in _short_runs(root, prefix, filename):
            actual = _marker_id(directory / filename, key)
            if isinstance(actual, str):
                fresh.setdefault((stamp, actual), []).append(directory.name)
        paths.clear()
        paths.update(fresh)
        matches = [root / prefix / name for name in paths.get((stamp, identifier), ())]
        if len(matches) > 1:
            raise ValueError(f"同一 {key} 对应多个运行目录：{matches[0]}、{matches[1]}")
        return matches[0] if matches else legacy


def dataset_directory(version_root, dataset_id):
    return _find_run(version_root, dataset_id, "d", "manifest.json", "dataset_id")


def training_directory(version_root, task_id):
    return _find_run(version_root, task_id, "t", "run.json", "task_id")


def _version_root(request, training):
    from .project_paths import speaker_path
    role = "training" if training else "formatted"
    root = contained_path(request["project_path"], speaker_path(request["project_path"], request["speaker_id"], role))
    return contained_path(root, root / safe_id(request["gsv_version"], "版本"))


def dataset_root(request, dataset_id):
    return dataset_directory(_version_root(request, False), dataset_id)


def model_root(request):
    return training_directory(_version_root(request, True), request["task_id"])


def new_run_directory(request, *, training=False, reserve=False):
    """Preview is read-only. Only the executing worker reserves a number."""
    root = _version_root(request, training)
    parent = contained_path(root, root / ("t" if training else "d"))
    counter = contained_path(parent, parent / ".next")

    def next_number():
        try:
            value = int(counter.read_text(encoding="ascii"))
            if value < 1:
                raise ValueError("运行目录序号无效：" + str(counter))
            return value
        except FileNotFoundError:
            return 1 + max((int(p.name) for p in parent.glob("[0-9]*")
                            if p.name.isascii() and p.name.isdecimal()), default=0)

    if not reserve:
        return parent / ("%04d" % next_number())
    with exclusive_store_lease(counter):
        number = next_number()
        while True:
            directory = parent / ("%04d" % number)
            number += 1
            # Advance before use: a failed task or later cleanup cannot
            # release a number for an unrelated run.
            write_text_atomic(counter, str(number), encoding="ascii")
            try:
                directory.mkdir(exist_ok=False)
            except FileExistsError:
                continue
            _invalidate_runs(parent)
            return directory
