"""Content-verified local component deployment. Compatible with Python 3.9.

The CLI never changes the external bundle or Hugging Face cache. Network
access is opt-in and confined to the pinned public model revision.
"""

import argparse
import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    __package__ = "voicepack_backend"

from . import source_selection
from .application_paths import get_app_paths
from .storage import (MANIFEST_JSON_BYTES, file_hash, object_hash, read_json,
                      retry_on_transient_handle, utc_now, write_json)

# File verification is dominated by per-file open/read/close wait, not by CPU, so
# worker threads really do overlap it (they release the GIL during I/O). Measured on
# the real 51,647-file component: 540 s serial -> 90 s with this ladder.
# Ladder: 8, else 6, 4, 2, down to 1, so low-end machines are not oversubscribed.
VERIFY_JOB_LADDER = (8, 6, 4, 2, 1)


def verify_jobs(available=None):
    """Worker count for file verification: largest of 8/6/4/2/1 that fits."""
    if available is None:
        available = os.cpu_count() or 1
    for candidate in VERIFY_JOB_LADDER:
        if candidate <= available:
            return candidate
    return 1


HF_REPO = "Systran/faster-whisper-large-v3"
HF_REVISION = "edaa852ec7e145841d8ffdb056a99866b5f0a478"
HF_MIRROR = "https://hf-mirror.com"
DEFAULT_CACHE = (get_app_paths().cache_dir /
                 "huggingface/hub/models--Systran--faster-whisper-large-v3/snapshots" / HF_REVISION)
USERS_PTH = "runtime/Lib/site-packages/users.pth"
USERS_PATHS = ("../../..", "../../../GPT_SoVITS/BigVGAN", "../../../tools",
               "../../../tools/asr", "../../../GPT_SoVITS")
LEGACY_USERS_PATHS = USERS_PATHS + ("../../../tools/uvr5",)
# publish_extracted moves an installer-owned extraction, so the tree it consumes cannot be
# rebuilt cheaply. This journal in tool/ (next to component_manifest.json, outside every
# staged/target/source tree the extra-file guards walk) records each destructive step so a
# retry resumes instead of refusing its own staging directory.
JOURNAL_NAME = ".gsv-publish-journal.json"
# Both the installer and publish_extracted resume from exactly these statuses -- and only
# through publish_journal_resumable(), which is what keeps the two sides from drifting.
PUBLISH_STATUSES = ("moving", "staged", "renamed")
ROOT_EXCLUSIONS = ("logs", "output", "TEMP", "__pycache__", ".git", "weight.json",
                   "GPT_weights*", "SoVITS_weights*")
WHISPER_FILES = {
    "model.bin": {"size": 3087284237, "sha256": "69f74147e3334731bc3a76048724833325d2ec74642fb52620eda87352e3d4f1"},
    "config.json": {"size": 2394, "sha256": "a9306624f5ec14270a014b647e5c316b6e03a662c369758d1b90697a7b0655b9", "git_blob": "75336feae814999bae6ccccdecf177639ffc6f9d"},
    "tokenizer.json": {"size": 2480617, "sha256": "6d8cbd7cd0d8d5815e478dac67b85a26bbe77c1f5e0c6d76d1ce2abc0e5f21ca", "git_blob": "3a5e2ba63acdcac9a19ba56cf9bd27f185bfff61"},
    "preprocessor_config.json": {"size": 340, "sha256": "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711", "git_blob": "931c77a740890c46365c7ae0c9d350ba3cca908f"},
    "vocabulary.json": {"size": 1068114, "sha256": "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1", "git_blob": "0adcd01e7c237205d593b707e66dd5d7bc785d2d"},
    "README.md": {"size": 2052, "git_blob": "a84bfa7f20cac02ea5a99efa5eaf687ad58c1caf"},
}


class DeploymentError(ValueError):
    pass


def _inside(root, child):
    try:
        Path(child).resolve().relative_to(Path(root).resolve())
        return True
    except ValueError:
        return False


def _excluded(relative):
    first = Path(relative).parts[0].casefold()
    return first in {"logs", "output", "temp", "__pycache__", ".git", "weight.json"} or first.startswith(("gpt_weights", "sovits_weights"))


def prune_excluded(root):
    """Delete the excluded root-level entries in place, then report what was removed."""
    root = Path(root)
    removed = []
    for name in sorted(os.listdir(root)):
        if not _excluded(name):
            continue
        path = root / name
        if path.is_symlink() or not path.is_dir():
            path.unlink()
        else:
            shutil.rmtree(path)
        removed.append(name)
    return removed


def _notify(progress, phase, **data):
    if progress:
        progress(dict(data, phase=phase))


@contextlib.contextmanager
def _lock(tool_dir):
    tool_dir.mkdir(parents=True, exist_ok=True)
    handle = (tool_dir / ".deployment.lock").open("a+b")
    try:
        try:
            # Windows denies the byte-range read itself, so a contended lock can surface
            # here rather than at msvcrt.locking: both paths need the same readable error.
            handle.seek(0)
            if not handle.read(1):
                handle.write(b"0")
                handle.flush()
            handle.seek(0)
        except OSError as exc:
            raise DeploymentError("另一个部署进程正在使用此tool目录") from exc
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise DeploymentError("另一个部署进程正在使用此tool目录") from exc
        yield
    finally:
        handle.close()  # OS releases the lock even after an interrupted process.


def _baseline(root, baseline_path=None):
    from .source_baselines import verify_baseline
    try:
        return verify_baseline(root, baseline_path)
    except (ValueError, OSError) as exc:
        raise DeploymentError(str(exc)) from exc


def _inventory(root, exclude=False):
    files, directories = {}, []
    for current, folders, names in os.walk(root, followlinks=False):
        current = Path(current)
        if exclude and current == root:
            folders[:] = [name for name in folders if not _excluded(name)]
            names = [name for name in names if not _excluded(name)]
        for name in folders:
            if (current / name).is_symlink():
                raise DeploymentError("目录链接需先核对，未静默遗漏：" + str(current / name))
        if current != root:
            directories.append(current.relative_to(root).as_posix())
        for name in sorted(names):
            path = current / name
            if not _inside(root, path) or not path.is_file():
                raise DeploymentError("无法读取组件文件：" + str(path))
            files[path.relative_to(root).as_posix()] = path
    return files, sorted(directories)


def _copy_file(source, destination):
    """Copy into an owned partial file and atomically replace only staging data.

    No per-file os.fsync and no shutil.copystat. Measured on a 51,647-file deploy they
    cost more than the copy itself (fsync +1.3..5.4 ms/file, copystat +2.6..4.3 ms/file,
    together 72-76% of the write path). The staged verification that follows is what
    proves the bytes landed, and a torn copy is caught there rather than by fsync.
    """
    before = source.stat()
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".voicewt-copy-part")
    digest = hashlib.sha256()
    with source.open("rb") as incoming, partial.open("wb") as outgoing:
        for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
            outgoing.write(chunk)
            digest.update(chunk)
        outgoing.flush()
    after = source.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise DeploymentError("复制期间源文件改变：" + str(source))
    # 分片名 .voicewt-copy-part 是续跑契约的一部分：只重试换入，不改名、不动 journal。
    retry_on_transient_handle(lambda: os.replace(str(partial), str(destination)))
    return {"size": after.st_size, "sha256": digest.hexdigest(),
            "source_sha256": digest.hexdigest(), "source_size": after.st_size,
            "source_mtime_ns": after.st_mtime_ns}


def _journal(path, binding):
    entries = {}
    if path.is_file():
        with path.open("rb") as handle:
            header = json.loads(handle.readline())
            if header != binding:
                raise DeploymentError("未完成复制属于另一个源、目标或基线，不能混用")
            while True:
                start = handle.tell()
                line = handle.readline()
                if not line:
                    break
                try:
                    item = json.loads(line)
                except ValueError:
                    if not line.endswith(b"\n") and handle.tell() == path.stat().st_size:
                        with path.open("r+b") as repair:
                            repair.truncate(start)
                        break
                    raise DeploymentError("复制日志损坏，拒绝使用未经验证的状态")
                entries[item["relative"]] = item["entry"]
    else:
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(binding, ensure_ascii=False, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
    return entries


def _verify_files(root, entries, progress=None):
    """Verify every listed file. Parallel: the cost is per-file I/O wait, not CPU.

    The original serial loop measured 26 MB/s on a machine that reads 1.1 GB/s, because
    it pays per-file open/read/close. Threads overlap that wait; results are unchanged
    (same size and sha256 checks, same DeploymentError with the first failing path).
    Progress events stay on the calling thread so callers still see one ordered stream,
    and they are throttled to one event per 1000 files. Under as_completed the relative
    path carried by a progress event is whichever file finished, not the sorted one; the
    verification result itself is unchanged from the serial loop — same size and sha256
    checks, same DeploymentError naming the first failing path (sorted, not discovered).
    """
    items = sorted(entries.items())
    total = len(items)
    if not total:
        return

    def check(relative, expected):
        path = root / relative
        try:
            if (not _inside(root, path) or not path.is_file()
                    or path.stat().st_size != expected["size"]
                    or file_hash(path) != expected["sha256"]):
                return relative
        except OSError:
            return relative
        return None

    jobs = verify_jobs()
    done = 0
    failures = []
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        futures = {pool.submit(check, relative, expected): relative
                   for relative, expected in items}
        for future in as_completed(futures):
            relative = futures[future]
            done += 1
            if future.result() is not None:
                failures.append(relative)
            if progress and (done % 1000 == 0 or done == total):
                _notify(progress, "verify", relative=relative, completed=done, total=total)
    if failures:
        raise DeploymentError("组件字节校验失败：" + sorted(failures)[0])


def _hash_files(root, relatives, progress=None, phase="hash"):
    """Hash many files in parallel; returns {relative: {"size":…, "sha256":…}}."""
    items = sorted(relatives)
    total = len(items)
    result = {}
    done = 0

    def measure(relative):
        path = root / relative
        stat = path.stat()
        return relative, {"size": stat.st_size, "sha256": file_hash(path)}

    with ThreadPoolExecutor(max_workers=verify_jobs()) as pool:
        futures = [pool.submit(measure, relative) for relative in items]
        for future in as_completed(futures):
            relative, entry = future.result()
            result[relative] = entry
            done += 1
            if progress and (done % 1000 == 0 or done == total):
                _notify(progress, phase, relative=relative, completed=done, total=total)
    return result


def _same_path(left, right):
    """Whether two spellings reach the same place. Missing paths resolve without raising.

    Windows paths are compared case-insensitively because that is what the file system does:
    resolve() can not settle it, since it keeps the given spelling for every component that
    no longer exists. A journal written as ``...\\Tool`` would then fail to match the
    ``...\\tool`` of the retry, the resume would be refused, and the staged tree would sit
    there unreclaimable.
    """
    if not left:
        return False
    try:
        left, right = str(Path(str(left)).resolve()), str(Path(str(right)).resolve())
    except (OSError, ValueError):
        return False
    return left.casefold() == right.casefold() if os.name == "nt" else left == right


def interrupted_publish(tool_dir, source_root=None):
    """Return the journal of a publish_extracted that stopped mid-way, or None.

    A journal is returned only when tool/JOURNAL_NAME exists, reads as a current-schema
    record with a known status and the identity fields a resume needs (source, stage,
    target, source_fingerprint, baseline_path), and — when source_root is given — names
    exactly that source. Anything else returns None, which is the conservative answer:
    the caller then refuses the staging directory instead of guessing that it belongs to
    this publish. With source_root None the question is only whether some publish of this
    tool directory is interrupted at all.

    Returning a record is not the same as resuming from it: whether the trees it names are
    still there is publish_journal_resumable(), and callers must ask that before adopting.
    """
    path = Path(tool_dir).resolve() / JOURNAL_NAME
    if not path.is_file():
        return None
    try:
        journal = read_json(path)
    except (OSError, ValueError):
        return None
    if not isinstance(journal, dict):
        return None
    if journal.get("schema_version") != 1 or journal.get("status") not in PUBLISH_STATUSES:
        return None
    for key in ("source", "stage", "target", "source_fingerprint", "baseline_path"):
        if not journal.get(key):
            return None
    if source_root is not None and not _same_path(journal["source"], source_root):
        return None
    return journal


def publish_journal_resumable(journal):
    """Whether an interrupted_publish() record still describes bytes that exist.

    ONE RULE, SHARED WITH THE INSTALLER. ``setup_install._owned_source`` adopts whatever a
    journal claims, so if this answer were re-derived there the two halves could drift: a
    journal the installer adopts but publish refuses to resume is a dead end that never
    reaches the re-extract branch (and a status the installer does not list at all, as
    "moving" was, silently re-extracts and re-hashes 8.84 GB). Both sides therefore call
    this function and add no condition of their own.

    A claim is only provable against the file system:

    * "moving" and "staged" resume from the staging tree, so that tree has to be there;
    * "renamed" either still has the staging tree (the last rename had not started) or has
      the target (the rename landed and only the receipt is missing).

    Anything else -- both trees gone, an unknown status, a record that lost its fields --
    is not a resume: the journal is stale, antivirus or a hand removed what it pointed at,
    and the caller must fall through to the normal preconditions instead of trusting it.
    """
    status = journal.get("status") if isinstance(journal, dict) else None
    if status not in PUBLISH_STATUSES:
        return False
    stage = journal.get("stage")
    if stage and Path(str(stage)).is_dir():
        return True
    target = journal.get("target")
    return status == "renamed" and bool(target) and Path(str(target)).is_dir()


def _publish_journal(source, stage, target, fingerprint, baseline_path):
    """A journal record for a move that has not started yet."""
    return {"schema_version": 1, "status": "moving", "source": str(source), "stage": str(stage),
            "target": str(target), "source_fingerprint": fingerprint, "baseline_path": str(baseline_path),
            "users_pth_rewritten": False, "users_pth_sha256": None, "pruned": [],
            "owner_pid": os.getpid(), "started_at": utc_now()}


def _forget_journal(path):
    """Drop the journal now that the tree it guarded is no longer interrupted.

    A failed unlink is not a failed publish: the deployment is already verified and in
    place, and the next publish removes the leftover under the same lock.
    """
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _baseline_record(path, fingerprint):
    """Read an audited baseline file without walking a tree, and prove it is the recorded one.

    Resume and repair need the baseline document (bundle version, audited count) and its
    digest before any tree check can run; the tree check itself still happens later via
    _baseline(). A baseline that no longer hashes to the journalled fingerprint describes
    different bytes, so neither path may trust it.
    """
    baseline = read_json(path)
    files = baseline.get("files") if isinstance(baseline, dict) else None
    if not isinstance(files, dict) or not files:
        raise DeploymentError("源码基线清单为空或无效")
    if object_hash(files) != fingerprint:
        raise DeploymentError("源码基线与中断记录不一致，未续跑：" + str(path))
    return baseline, file_hash(path)


def _staged_entries(root, files, progress=None, phase="hash"):
    """Hash a staged tree once and stamp each entry with the identity it was staged from."""
    entries = _hash_files(root, files.keys(), progress, phase)
    for relative, entry in entries.items():
        entry["source_sha256"] = entry["sha256"]
        entry["source_size"] = entry["size"]
        entry["source_mtime_ns"] = files[relative].stat().st_mtime_ns
        entry["source_relative"] = relative
    return entries


def _profile_metadata(baseline):
    if not baseline.get("profile_id"):
        return {}
    return {"component_profile": baseline["profile_id"],
            "upstream_source_fingerprint": baseline["upstream_fingerprint"]}


def _published_manifest(binding, baseline, baseline_sha, entries, directories, created_at=None):
    return dict(binding, **_profile_metadata(baseline), component="gsv", version=baseline.get("bundle", "unknown"),
                origin={"kind": "installer_extraction", "path": binding["source_root"]},
                source_baseline_sha256=baseline_sha, audited_source_file_count=len(baseline["files"]),
                created_at=created_at or utc_now(), status="published", exclusions_scope="source-root only",
                files=entries, directories=directories,
                file_count=len(entries), byte_count=sum(entry["size"] for entry in entries.values()))


def _manifest_from_journal(journal, target, progress=None):
    """Rebuild the receipt of a publish whose final rename landed but whose manifest did not.

    The journal already carries the two things the manifest takes its identity from — the
    source fingerprint and the baseline file it was audited against — so the published tree
    is re-inventoried and re-hashed, and the audited baseline is re-checked against it,
    before anything is written.

    "Re-checked" is the whole walk, not a sample: _baseline() hashes every audited file in
    the target, so a receipt is only ever rebuilt for a tree this journal can be proven to
    have produced. A target that merely sits where the journal says it renamed is not
    enough to claim 8.84 GB of bytes as ours.
    """
    baseline_path = Path(journal["baseline_path"])
    if not baseline_path.is_file():
        raise DeploymentError("发布中断后无法重建清单，源码基线清单不存在：" + str(baseline_path))
    baseline, baseline_sha = _baseline_record(baseline_path, journal["source_fingerprint"])
    _baseline(target, baseline_path)  # every audited file, before any receipt is written
    files, directories = _inventory(target)
    entries = _staged_entries(target, files, progress)
    binding = {"schema_version": 1, "source_root": journal["source"], "target_root": str(target),
               "source_fingerprint": journal["source_fingerprint"], "exclusions": list(ROOT_EXCLUSIONS),
               "patch_version": 1}
    return _published_manifest(binding, baseline, baseline_sha, entries, directories,
                               journal.get("started_at"))


def publish_extracted(source_root, tool_dir, baseline_path=None, progress=None):
    """Publish an installer-owned extraction by renaming it instead of copying it.

    copy_gsv rewrites every byte of a 15 GB tree, which measured ~1500 s on the real
    component. When the source is the installer's own extraction the bytes are already
    the right bytes, so this moves the tree into staging (same volume, an instant
    rename), transforms it in place, hashes each file once to record the manifest, then
    renames it into place. Same guarantees, no second pass over the data.

    The source tree is CONSUMED by design. Callers must only pass an installer-owned
    extraction; a user-supplied bundle must still go through copy_gsv.

    Because that tree cannot be rebuilt cheaply, every destructive step is journalled in
    tool/JOURNAL_NAME (atomic write_json, all reads and writes inside _lock): "moving"
    before the first rename, "staged" once the tree is in staging, "renamed" before the
    final rename, deleted after the manifest is written. A retry whose journal matches
    this source, staging path, target path and baseline resumes from the staged tree — it
    skips the rename and any prune or users.pth step the journal says already happened —
    so an interruption no longer strands 8.84 GB of already extracted bytes. A staging
    directory with no journal, or with a journal that does not match, still refuses to be
    touched: that guard is what keeps somebody else's data intact and is not loosened here.
    A matching journal whose trees are gone -- antivirus or a hand deleted the staging
    directory and the target together -- is stale rather than resumable: it is dropped and
    the normal preconditions run, because keeping it would make every retry fail the same
    way while the installer keeps adopting the tree it claims. The message names the journal
    file and the next action so the state is never invisible.
    The manifest is written after the final rename, so a receipt never describes a target
    that is not there, and a crash that left target-without-manifest under a "renamed"
    journal rebuilds the receipt rather than rejecting the deployment. Failures after the
    first rename deliberately do NOT roll the tree back: the stage is already pruned and
    its users.pth rewritten, so it is not the original tree, and a restore can itself fail
    on an antivirus handle (WinError 32/5) and mask the real error. Stage and journal stay
    for the next run to continue from.
    """
    source, tool = Path(source_root).resolve(), Path(tool_dir).resolve()
    stage, target = tool / ".gsv-staging", tool / "gsv"
    if not _inside(tool, stage) or not _inside(tool, target):
        raise DeploymentError("暂存或目标目录链接超出tool目录")
    with _lock(tool):
        manifest_path = tool / "component_manifest.json"
        journal_path = tool / JOURNAL_NAME
        journal = interrupted_publish(tool, source)
        if baseline_path is not None:
            baseline_ref = Path(baseline_path)
        else:
            from .source_baselines import select_baseline_path
            baseline_ref = select_baseline_path(target if target.is_dir() else source,
                expected_fingerprint=journal.get("source_fingerprint") if journal else None,
                verify=journal is None and not target.is_dir())
        if journal is not None and (not _same_path(journal["stage"], stage)
                                    or not _same_path(journal["target"], target)
                                    or not _same_path(journal["baseline_path"], baseline_ref)):
            journal = None  # journalled staging, target or baseline is not this one
        stale = ""
        if journal is not None and not publish_journal_resumable(journal):
            # Nothing the journal points at is left to resume, so the journal itself is the
            # thing to remove: an installer that reads it (setup_install._owned_source) would
            # otherwise keep adopting a tree that is not there and never reach the branch
            # that re-extracts. Name the file in whatever error the normal path raises.
            _forget_journal(journal_path)
            journal = None
            stale = "（发布日志 %s 指向的暂存与目标都已不存在，日志已清除；重新运行安装会重新解压后再发布）" % journal_path
        if target.exists():
            # Already published. The first call consumed the source, so this branch exists
            # to re-verify an existing deployment rather than to publish again. Check it
            # before the source-exists guard, otherwise a second call can never succeed.
            if not manifest_path.is_file():
                if journal is None or journal["status"] != "renamed":
                    raise DeploymentError("目标已存在且没有本工具清单，拒绝覆盖；"
                                          "确认归属后可删除发布日志 %s" % journal_path)
                # The rename landed but the manifest write did not: the tree is published,
                # only its receipt is missing. Rebuild it instead of stranding 8.84 GB.
                manifest = _manifest_from_journal(journal, target, progress)
                write_json(manifest_path, manifest)
                _forget_journal(journal_path)
                _notify(progress, "published", target_root=str(target),
                        files=manifest["file_count"], bytes=manifest["byte_count"])
                return manifest
            manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
            fingerprint = object_hash(read_json(baseline_ref)["files"])
            if (manifest.get("component") != "gsv"
                    or manifest.get("source_fingerprint") != fingerprint
                    or not isinstance(manifest.get("files"), dict)):
                raise DeploymentError("已有组件归属或源码指纹不一致")
            _verify_files(target, manifest["files"], progress)
            _baseline(target, baseline_path)
            manifest["status"] = "published"
            write_json(manifest_path, manifest)
            if journal is not None:
                _forget_journal(journal_path)  # this deployment is complete; the journal is stale
            return manifest
        resuming = journal is not None and stage.is_dir()
        if stage.exists() and not resuming:
            raise DeploymentError("暂存目录已存在，未覆盖：%s；发布日志 %s 不认可该暂存的归属"
                                  % (stage, journal_path))
        if resuming:
            if _inside(source, tool) or _inside(tool, source):
                raise DeploymentError("源目录无效或与tool目录包含/重叠")
            fingerprint = journal["source_fingerprint"]
            baseline, baseline_sha = _baseline_record(baseline_ref, fingerprint)
            if journal["status"] == "moving":
                # A directory rename is all-or-nothing, so an existing stage means the
                # move landed: make the journal say what it now guarantees.
                journal["status"] = "staged"
                write_json(journal_path, journal)
        else:
            if not source.is_dir():
                raise DeploymentError("源目录无效：" + str(source) + stale)
            if _inside(source, tool) or _inside(tool, source):
                raise DeploymentError("源目录无效或与tool目录包含/重叠")
            baseline, fingerprint, baseline_sha = _baseline(source, baseline_path)
            journal = _publish_journal(source, stage, target, fingerprint, baseline_ref)
            write_json(journal_path, journal)
            stage.parent.mkdir(parents=True, exist_ok=True)
            try:
                # Same volume, so this is a rename: no bytes are rewritten here.
                # 杀软/索引器的瞬时句柄占用按阶梯退避重试（与 create_project 的
                # stage.rename 同款纪律）；重试耗尽仍失败才走 journal 撤销。
                retry_on_transient_handle(lambda: os.rename(str(source), str(stage)),
                                          label="publish_extracted.rename")
            except OSError as exc:
                # The source never moved, so the journal is the only thing to undo.
                _forget_journal(journal_path)
                raise DeploymentError("无法将解压目录移入暂存（需与tool同盘）：" + str(exc)) from exc
            journal["status"] = "staged"
            write_json(journal_path, journal)
        _notify(progress, "adopted", source_root=str(source), stage=str(stage))

        try:
            # Both transforms below are journalled because they consume the staged tree:
            # prune_excluded is idempotent, the users.pth rewrite is not, and a retry must
            # never re-derive a pth it already replaced (or trust one it did not write).
            removed = list(journal.get("pruned") or [])
            if not removed:
                removed = prune_excluded(stage)
                journal["pruned"] = removed
                write_json(journal_path, journal)
            if removed:
                _notify(progress, "pruned", entries=",".join(removed))

            pth = stage / USERS_PTH
            if journal.get("users_pth_rewritten"):
                if not pth.is_file() or file_hash(pth) != journal.get("users_pth_sha256"):
                    raise DeploymentError("暂存中的users.pth与中断记录不一致，未续跑：%s；发布日志 %s"
                                          % (pth, journal_path))
            else:
                if not pth.is_file():
                    raise DeploymentError("源运行时缺少users.pth，不能完成相对路径迁移")
                lines = pth.read_text(encoding="utf-8-sig").splitlines()
                if len(lines) not in (len(USERS_PATHS), len(LEGACY_USERS_PATHS)) or any(not line.strip() or line.lstrip().startswith("import ") for line in lines):
                    raise DeploymentError("users.pth不是已审计的核心/原始目录项，未猜测重写")
                for relative_path in USERS_PATHS:
                    if not (pth.parent / relative_path).resolve().is_relative_to(stage):
                        raise DeploymentError("users.pth相对路径越界")
                pth.write_text("\n".join(USERS_PATHS) + "\n", encoding="utf-8", newline="\n")
                journal["users_pth_rewritten"] = True
                journal["users_pth_sha256"] = file_hash(pth)
                write_json(journal_path, journal)

            files, directories = _inventory(stage)
            entries = _staged_entries(stage, files, progress)
            # users.pth was rewritten above, so its recorded hash is the staged one.
            _baseline(stage, baseline_path)
            binding = {"schema_version": 1, "source_root": str(source), "target_root": str(target),
                       "source_fingerprint": fingerprint, "exclusions": list(ROOT_EXCLUSIONS),
                       "patch_version": 1}
            manifest = _published_manifest(binding, baseline, baseline_sha, entries, directories)
            journal["status"] = "renamed"
            write_json(journal_path, journal)
            retry_on_transient_handle(lambda: os.rename(str(stage), str(target)),
                                      label="publish.rename")
            # Only now, after the tree is in place: a receipt must never point at a target
            # that does not exist. write_json is atomic, so no extra .part step is needed.
            write_json(manifest_path, manifest)
        except (OSError, ValueError) as exc:
            # Deliberately no rollback: the staged tree is already pruned and its users.pth
            # rewritten, so it is not the source any more, and restoring 8.84 GB can itself
            # fail on an antivirus handle (WinError 32/5) and hide this error. Name the tree
            # where it actually is — after the final rename the stage no longer exists.
            kept = str(target) if not stage.exists() and target.is_dir() else str(stage)
            raise DeploymentError("发布中断，已解压的组件树保留在 %s；重跑安装会从该暂存继续：%s"
                                  % (kept, exc)) from exc
        _forget_journal(journal_path)
        _notify(progress, "published", target_root=str(target), files=len(entries), bytes=manifest["byte_count"])
        return manifest


def copy_gsv(source_root, tool_dir, baseline_path=None, progress=None):
    source, tool = Path(source_root).resolve(), Path(tool_dir).resolve()
    if not source.is_dir() or _inside(source, tool) or _inside(tool, source):
        raise DeploymentError("源目录无效或与tool目录包含/重叠")
    stage, target = tool / ".gsv-staging", tool / "gsv"
    if not _inside(tool, stage) or not _inside(tool, target):
        raise DeploymentError("暂存或目标目录链接超出tool目录")
    with _lock(tool):
        baseline, fingerprint, baseline_sha = _baseline(source, baseline_path)
        manifest_path = tool / "component_manifest.json"
        if target.exists():
            if not manifest_path.is_file():
                raise DeploymentError("目标已存在且没有本工具清单，拒绝覆盖")
            manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
            if manifest.get("source_root") != str(source) or manifest.get("target_root") != str(target) or manifest.get("source_fingerprint") != fingerprint:
                raise DeploymentError("已有组件归属或源码指纹不一致")
            _verify_files(target, manifest["files"], progress)
            _baseline(target, baseline_path)
            manifest["status"] = "published"
            write_json(manifest_path, manifest)
            return manifest
        source_files, directories = _inventory(source, exclude=True)
        if USERS_PTH not in source_files:
            raise DeploymentError("源运行时缺少users.pth，不能完成相对路径迁移")
        stage.mkdir(parents=True, exist_ok=True)
        for relative in directories:
            if not _inside(stage, stage / relative):
                raise DeploymentError("暂存子目录链接超出本次复制目录：" + relative)
            (stage / relative).mkdir(parents=True, exist_ok=True)
        binding = {"schema_version": 1, "source_root": str(source), "target_root": str(target),
                   "source_fingerprint": fingerprint, "exclusions": list(ROOT_EXCLUSIONS), "patch_version": 1}
        journal = tool / ".gsv-copy-journal.jsonl"
        previous = _journal(journal, binding)
        entries = {}
        with journal.open("a", encoding="utf-8", newline="\n") as handle:
            for number, (relative, original) in enumerate(sorted(source_files.items()), 1):
                destination = stage / relative
                if not _inside(stage, destination):
                    raise DeploymentError("暂存文件链接超出本次复制目录：" + relative)
                old = previous.get(relative)
                stat = original.stat()
                if old and destination.is_file() and (stat.st_size, stat.st_mtime_ns) == (old.get("source_size"), old.get("source_mtime_ns")) and file_hash(original) == old.get("source_sha256") and destination.stat().st_size == old["size"] and file_hash(destination) == old["sha256"]:
                    entry = dict(old)
                    _notify(progress, "reused", relative=relative, completed=number, total=len(source_files))
                else:
                    entry = _copy_file(original, destination)
                    if relative == USERS_PTH:
                        original_lines = original.read_text(encoding="utf-8-sig").splitlines()
                        if len([line for line in original_lines if line.strip()]) not in (len(USERS_PATHS), len(LEGACY_USERS_PATHS)) or any(line.lstrip().startswith("import ") for line in original_lines):
                            raise DeploymentError("users.pth不是预期的核心/原始目录项，未猜测重写")
                        for line, relative_path in zip(original_lines, USERS_PATHS):
                            expected_source = (original.parent / relative_path).resolve()
                            if ((original.parent / line).resolve() if not Path(line).is_absolute() else Path(line).resolve()) != expected_source:
                                raise DeploymentError("users.pth源路径与已审计核心目录不一致")
                        for relative_path in USERS_PATHS:
                            if not (destination.parent / relative_path).resolve().is_relative_to(stage):
                                raise DeploymentError("users.pth相对路径越界")
                        with destination.open("w", encoding="utf-8", newline="\n") as patched:
                            patched.write("\n".join(USERS_PATHS) + "\n")
                        entry.update(size=destination.stat().st_size, sha256=file_hash(destination),
                                     transform="core_relative_users_pth_paths")
                    entry["source_relative"] = relative
                    handle.write(json.dumps({"relative": relative, "entry": entry}, ensure_ascii=False) + "\n")
                    handle.flush()
                    if number % 100 == 0 or number == len(source_files):
                        os.fsync(handle.fileno())
                    _notify(progress, "copy", relative=relative, completed=number, total=len(source_files))
                entries[relative] = entry
        actual, _ = _inventory(stage)
        if set(actual) != set(entries):
            raise DeploymentError("暂存目录含缺失或额外文件，未发布")
        for relative, entry in entries.items():
            current = source_files[relative].stat()
            if (current.st_size, current.st_mtime_ns) != (entry["source_size"], entry["source_mtime_ns"]):
                raise DeploymentError("发布前源文件改变：" + relative)
        _verify_files(stage, entries, progress)
        _baseline(source, baseline_path)
        _baseline(stage, baseline_path)
        manifest = dict(binding, **_profile_metadata(baseline), component="gsv", version=baseline.get("bundle", "unknown"),
                        origin={"kind": "existing_local_bundle", "path": str(source)},
                        source_baseline_sha256=baseline_sha, audited_source_file_count=len(baseline["files"]),
                        created_at=utc_now(), status="verified", exclusions_scope="source-root only",
                        files=entries, directories=directories,
                        file_count=len(entries), byte_count=sum(entry["size"] for entry in entries.values()))
        write_json(manifest_path, manifest)
        retry_on_transient_handle(lambda: os.rename(str(stage), str(target)),
                                  label="install.rename")
        manifest["status"] = "published"
        write_json(manifest_path, manifest)
        _notify(progress, "published", target_root=str(target), files=len(entries), bytes=manifest["byte_count"])
        return manifest


def validate_model_file(path, name, expected):
    path = Path(path)
    if not path.is_file() or path.stat().st_size != expected["size"]:
        raise DeploymentError("模型文件大小不符：" + name)
    sha, blob = hashlib.sha256(), hashlib.sha1()
    blob.update(("blob %s\0" % expected["size"]).encode("ascii"))
    with path.open("rb") as handle:
        prefix = handle.read(256)
        if prefix.startswith(b"version https://git-lfs.github.com/spec/"):
            raise DeploymentError("模型资源仍是Git LFS指针：" + name)
        sha.update(prefix)
        blob.update(prefix)
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            sha.update(chunk)
            blob.update(chunk)
    digest = sha.hexdigest()
    if expected.get("sha256") and digest != expected["sha256"]:
        raise DeploymentError("模型SHA256不符：" + name)
    if expected.get("git_blob") and blob.hexdigest() != expected["git_blob"]:
        raise DeploymentError("模型Git blob不符：" + name)
    if name.endswith(".json"):
        try:
            data = read_json(path)
            if not isinstance(data, (dict, list)):
                raise ValueError("JSON must be object/array")
        except (ValueError, UnicodeError) as exc:
            raise DeploymentError("模型JSON无效：" + name) from exc
    return {"size": expected["size"], "sha256": digest,
            "git_blob": blob.hexdigest() if expected.get("git_blob") else None}


def hf_bases(repo, revision):
    """The candidate pair of one (repo, revision) family, without a file name, mirror first.

    This is the set a probe result and a selection entry are keyed on: one (repo, revision) is one
    transport choice shared by every file in the family, so the fingerprint must cover the bases
    rather than the per-file URLs. ``source_probe`` builds its registry from here for the same
    reason — two definitions of one family would drift apart.
    """
    relative = "%s/resolve/%s" % (repo, revision)
    return [HF_MIRROR + "/" + relative, "https://huggingface.co/" + relative]


def hf_urls(repo, revision, name):
    """Candidate resolve URLs for one pinned Hugging Face file, mirror first.

    hf-mirror.com serves the same path for the same revision, so every candidate claims the
    identical size and SHA-256 and only a copy that proves it is published; the order is a
    transport choice, never a content choice. Measured 2026-10-12 over both channels
    (verification/install/probe-20261012-164608-31140.json): huggingface.co timed out on the
    direct channel for all five pinned families, while hf-mirror.com answered 206 for every one
    of them in 0.7-2.2 s. The origin stays second because it does answer through a proxy on some
    networks, and a changed order no longer breaks a resume: the .part receipt compares candidate
    SETS (deployment._same_pinned_resource, v5_deployment._same_release).

    With a selection active the family's bases come back re-ordered here, which is the one place
    all four hf candidate sets are formed; with none active reorder() is the identity.
    """
    return [base + "/" + name for base in source_selection.reorder(hf_bases(repo, revision))]


def _same_pinned_resource(previous, binding):
    """Field-wise resume identity: same pinned file, same candidate SET, any order.

    Order is not identity (see v5_deployment._same_release), but a missing or unreadable
    receipt still means untrusted: an ownerless .part cannot be proven to be this file, and
    download_file zeroes it below. That conservative half is deliberate and stays.
    """
    if not isinstance(previous, dict) or not isinstance(previous.get("urls"), list):
        return False
    return (all(previous.get(key) == value for key, value in binding.items() if key != "urls")
            and sorted(previous["urls"]) == sorted(binding["urls"]))


def download_file(url, destination, name, expected, progress=None, on_origin=None, open_url=None):
    """Resume a pinned download, verify it fully, then publish within staging.

    `url` may be a candidate list: mirrors of the same pinned resource, tried in order.
    A candidate is accepted only after the full size, git-blob and SHA-256 checks pass,
    so a mirror that serves different bytes cannot publish; only when every candidate
    fails does the call raise. on_origin receives the candidate that carried the bytes.

    open_url is (request, timeout) and replaces the transport only — which candidate is tried
    and in what order stays the concern of the list above and of the selection file, and neither
    is in the .part binding: that records which bytes are wanted, not which pipe carried them.
    """
    urls = [url] if isinstance(url, str) else list(url)
    if not urls:
        raise DeploymentError("下载没有可用来源：" + name)
    open_url = open_url or source_selection.active_opener()
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".part")
    metadata = destination.with_name(destination.name + ".part.json")
    binding = {"schema_version": 1, "urls": urls, "revision": HF_REVISION, "name": name,
               "size": expected["size"], "sha256": expected.get("sha256"), "git_blob": expected.get("git_blob")}
    try:
        trusted = _same_pinned_resource(read_json(metadata), binding) if metadata.is_file() else False
    except (OSError, ValueError):
        trusted = False
    if not trusted or partial.exists() and partial.stat().st_size > expected["size"]:
        partial.write_bytes(b"")
    write_json(metadata, binding)
    if partial.is_file() and partial.stat().st_size == expected["size"]:
        try:
            validate_model_file(partial, name, expected)
        except DeploymentError:
            partial.write_bytes(b"")
    failures = []
    for candidate in urls:
        try:
            _fetch_pinned(candidate, partial, name, expected, progress, open_url)
        except (OSError, ValueError, DeploymentError) as exc:
            failures.append("%s: %s" % (candidate, exc))
            continue  # Unproven bytes stay: the next candidate resumes them.
        try:
            entry = validate_model_file(partial, name, expected)
        except DeploymentError as exc:
            partial.write_bytes(b"")  # Bytes proven wrong: no candidate may resume them.
            failures.append("%s: %s" % (candidate, exc))
            continue
        # 只重试换入：.part 与 metadata 收据保留原样，失败时下次运行继续续传。
        retry_on_transient_handle(lambda: os.replace(str(partial), str(destination)))
        metadata.unlink()
        if on_origin:
            on_origin(candidate)
        return entry
    raise DeploymentError("所有来源都未取得匹配的资源：%s ｜ %s" % (name, " | ".join(failures[-2:])))


def _fetch_pinned(url, partial, name, expected, progress, open_url=None):
    """Fill the owned .part from one candidate source, resuming what is already there.

    open_url None keeps urllib's own system-proxy behaviour, which is what every caller that has
    not named a channel relies on.
    """
    while not partial.is_file() or partial.stat().st_size < expected["size"]:
        offset = partial.stat().st_size if partial.is_file() else 0
        headers = {"Accept-Encoding": "identity", "User-Agent": "Voicewt-deployment/1"}
        if offset:
            headers["Range"] = "bytes=%s-" % offset
        request = urllib.request.Request(url, headers=headers)
        respond = open_url or urllib.request.urlopen
        with respond(request, timeout=20) as response:
            status = response.status
            if status == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if not match or int(match[1]) != offset or int(match[3]) != expected["size"] or not offset <= int(match[2]) < expected["size"]:
                    raise DeploymentError("HTTP Range边界与固定资源大小不符：" + name)
                response_bytes = int(match[2]) - offset + 1
            elif status == 200:
                offset, response_bytes = 0, expected["size"]
            else:
                raise DeploymentError("下载响应状态不支持：%s" % status)
            length = response.headers.get("Content-Length")
            if length is not None and int(length) != response_bytes:
                raise DeploymentError("HTTP Content-Length与资源不符：" + name)
            received = 0
            with partial.open("ab" if offset else "wb") as handle:
                for chunk in iter(lambda: response.read(1024 * 1024), b""):
                    if received + len(chunk) > response_bytes:
                        raise DeploymentError("下载超过声明大小：" + name)
                    handle.write(chunk)
                    received += len(chunk)
                    _notify(progress, "download", relative=name, bytes=offset + received, total_bytes=expected["size"])
                handle.flush()
                os.fsync(handle.fileno())
            if received != response_bytes:
                raise DeploymentError("下载中断，保留.part以便续传：" + name)


def publish_whisper(tool_dir, cache_snapshot=DEFAULT_CACHE, readme_file=None, allow_download=False, progress=None):
    tool, cache = Path(tool_dir).resolve(), Path(cache_snapshot).resolve()
    gsv = tool / "gsv"
    stage = tool / ".faster-whisper-large-v3-staging"
    target = gsv / "tools/asr/models/faster-whisper-large-v3"
    if not _inside(tool, stage) or not _inside(tool, target):
        raise DeploymentError("模型暂存或目标目录链接超出tool目录")
    if not gsv.is_dir():
        raise DeploymentError("须先发布tool/gsv，再发布可选ASR模型")
    with _lock(tool):
        manifest_path = tool / "faster_whisper_manifest.json"
        entries = {}
        if target.exists():
            if not manifest_path.is_file():
                raise DeploymentError("模型目标已存在但无部署清单，拒绝覆盖")
            manifest = read_json(manifest_path, limit=MANIFEST_JSON_BYTES)
            if manifest.get("revision") != HF_REVISION or manifest.get("target_root") != str(target):
                raise DeploymentError("已有模型不是固定修订")
            for name, expected in WHISPER_FILES.items():
                entries[name] = validate_model_file(target / name, name, expected)
            actual, _ = _inventory(target)
            if set(actual) != set(WHISPER_FILES):
                raise DeploymentError("已发布模型目录含额外或缺失文件")
            _verify_files(target, manifest["files"], progress)
            manifest["status"] = "published"
            write_json(manifest_path, manifest)
            return manifest
        stage.mkdir(parents=True, exist_ok=True)
        for number, (name, expected) in enumerate(WHISPER_FILES.items(), 1):
            destination = stage / name
            if not _inside(stage, destination):
                raise DeploymentError("模型暂存文件链接超出本次复制目录：" + name)
            origin = None
            try:
                entry = validate_model_file(destination, name, expected)
                origin = "verified_staging"
            except DeploymentError:
                source = Path(readme_file).resolve() if name == "README.md" and readme_file else cache / name
                try:
                    validate_model_file(source, name, expected)
                except DeploymentError:
                    if not allow_download:
                        raise DeploymentError("本地资源缺失或无效；尚未允许下载：" + str(source))
                    urls = hf_urls(HF_REPO, HF_REVISION, name)
                    served = []
                    entry = download_file(urls, destination, name, expected, progress,
                                          on_origin=served.append)
                    origin = served[0]  # The candidate that actually carried the bytes.
                else:
                    _copy_file(source, destination)
                    entry = validate_model_file(destination, name, expected)
                    origin = str(source)
            entry.update(source_relative=name, source_sha256=entry["sha256"], origin=origin)
            entries[name] = entry
            for suffix in (".part", ".part.json"):
                old_partial = stage / (name + suffix)
                if old_partial.is_file():
                    old_partial.unlink()  # Owned staging files; never cache/source.
            _notify(progress, "model_verified", relative=name, completed=number, total=len(WHISPER_FILES))
        actual, _ = _inventory(stage)
        if set(actual) != set(WHISPER_FILES):
            raise DeploymentError("模型暂存目录含额外文件，未发布")
        manifest = {"schema_version": 1, "component": "faster-whisper-large-v3", "repo": HF_REPO,
                    "revision": HF_REVISION, "source_root": str(cache), "target_root": str(target),
                    "origin": {"cache_snapshot": str(cache), "readme_file": str(Path(readme_file).resolve()) if readme_file else None,
                               "repository": "https://huggingface.co/" + HF_REPO},
                    "source_fingerprint": object_hash(WHISPER_FILES), "created_at": utc_now(),
                    "status": "verified", "files": entries, "file_count": len(entries),
                    "byte_count": sum(entry["size"] for entry in entries.values())}
        write_json(manifest_path, manifest)
        target.parent.mkdir(parents=True, exist_ok=True)
        retry_on_transient_handle(lambda: os.rename(str(stage), str(target)),
                                  label="bundle.rename")
        manifest["status"] = "published"
        write_json(manifest_path, manifest)
        bundle_manifest = tool / "component_manifest.json"
        if bundle_manifest.is_file():
            bundle = read_json(bundle_manifest, limit=MANIFEST_JSON_BYTES)
            bundle.setdefault("optional_components", {})["faster-whisper-large-v3"] = {
                "manifest": manifest_path.name, "revision": HF_REVISION, "target_relative": target.relative_to(gsv).as_posix()}
            write_json(bundle_manifest, bundle)
        _notify(progress, "published", target_root=str(target), files=len(entries), bytes=manifest["byte_count"])
        return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    copy_command = commands.add_parser("copy-gsv")
    # No default: a default source directory is always some one machine's path.
    copy_command.add_argument("--source", required=True, help="已解压且匹配源码基线的GSV根目录")
    copy_command.add_argument("--tool-dir", required=True)
    copy_command.add_argument("--baseline")
    model_command = commands.add_parser("publish-whisper")
    model_command.add_argument("--tool-dir", required=True)
    model_command.add_argument("--cache-snapshot", default=str(DEFAULT_CACHE))
    model_command.add_argument("--readme-file")
    model_command.add_argument("--allow-download", action="store_true")
    verify_command = commands.add_parser("verify", help="按组件清单校验已部署目录（只读）")
    verify_command.add_argument("--root", required=True, help="已部署的组件根目录")
    verify_command.add_argument("--manifest", required=True, help="该组件的部署清单JSON")
    args = parser.parse_args()
    last = {"phase": "", "time": 0.}
    def progress(event):
        now = time.monotonic()
        if event["phase"] in {"copy", "reused", "verify"} and event.get("completed", 0) % 100 and event.get("completed") != event.get("total") and last["phase"] == event["phase"] and now - last["time"] < 1.:
            return
        last.update(phase=event["phase"], time=now)
        print(json.dumps(event, ensure_ascii=False), flush=True)
    try:
        if args.command == "copy-gsv":
            # A full upstream/user source must first be copied and projected by
            # the unified installer. This low-level CLI never mutates that source
            # or reintroduces removed tool/version resources into a core install.
            if not (Path(args.source) / "gsv_profile.json").is_file():
                raise DeploymentError("原始GSV源请通过 setup_install --source 部署四款轻量组件；copy-gsv仅接受已校验的core profile，未修改源或目标。")
            from .gsv_profile import verify_profile
            directory = Path(args.baseline).parent if args.baseline else None
            verify_profile(args.source, "legacy", directory)
            copy_gsv(args.source, args.tool_dir, args.baseline, progress)
        elif args.command == "verify":
            manifest = read_json(Path(args.manifest), limit=MANIFEST_JSON_BYTES)
            entries = manifest.get("files")
            if not isinstance(entries, dict) or not entries:
                raise DeploymentError("组件清单没有可校验的文件记录：" + str(args.manifest))
            if not Path(args.root).is_dir():
                raise DeploymentError("组件根目录不存在：" + str(args.root))
            started = time.monotonic()
            _verify_files(Path(args.root), entries, progress)
            print(json.dumps({"phase": "verify_done", "files": len(entries), "workers": verify_jobs(),
                              "seconds": round(time.monotonic() - started, 1)}, ensure_ascii=False), flush=True)
        else:
            publish_whisper(args.tool_dir, args.cache_snapshot, args.readme_file, args.allow_download, progress)
    except (OSError, ValueError) as exc:
        print(json.dumps({"phase": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr, flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
