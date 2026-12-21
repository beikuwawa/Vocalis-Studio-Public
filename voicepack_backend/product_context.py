"""Neutral product-completion context helpers shared by packaging jobs and UI monitors.

Functions here read saved authority only: the current project descriptor,
export settings and the authoritative mapping/slot records. They never
initialize a language, create a project record, consult model jobs, import
QtWidgets or touch completion UI/pages. Callers keep their own cancellation,
identity checks and scheduling.
"""
from __future__ import annotations

from voicepack_backend import audio_state
from voicepack_backend.ui_i18n import tr

import os
import threading
import uuid
from collections import OrderedDict
import stat
import struct
from pathlib import Path

from voicepack_backend.export_settings import ExportSettingsStore, export_language
from voicepack_backend.project_paths import project_identity, project_record, read_project_descriptor


class UninitializedProductMapping(ValueError):
    """No saved slot mapping is available yet for the selected category/language."""


def _require_mapping_file(path, message):
    try:
        mode = path.stat().st_mode
    except FileNotFoundError as exc:
        raise UninitializedProductMapping(message) from exc
    if not stat.S_ISREG(mode):
        raise ValueError(f"{path} 不是正常的槽位记录文件")


def load_product_context(project, config, cancelled, *, include_kill_effects=False):
    """Read saved authority only; empty/uninitialized mappings stay empty."""
    descriptor = read_project_descriptor(project)
    identity = project_identity(project, descriptor)
    if (config.get('project_id') not in (None, '', identity) or
            descriptor.get('category') != config.get('category')):
        raise ValueError('项目身份或类别已改变，请重新打开项目后核验成品')
    config = dict(config, project_id=identity)
    settings, _revision = ExportSettingsStore(project).load()
    if cancelled.is_set():
        return None
    category = config.get('category')
    if category == 'land':
        from voicepack_backend.land_display_groups import display_section, production_groups
        if "land_production_groups" not in config and "land_production_groups" in descriptor:
            config = dict(config, land_production_groups=descriptor["land_production_groups"])
        groups = production_groups(config)
        from voicepack_backend.land_voicepack import load_land_store_raw, land_lyrics_path, STORE_NAME
        mapping = land_lyrics_path(project) if audio_state.enabled(project) else project_record(project, STORE_NAME)
        _require_mapping_file(mapping, '陆战槽位尚未初始化，项目成品待核验')
        store = load_land_store_raw(project, audio_metadata_only=True)
        initialized = store.get('initialized')
        if not initialized or not store.get('order'):
            error = UninitializedProductMapping if initialized is False else ValueError
            raise error('陆战槽位尚未初始化，项目成品待核验')
        fields = ('item_id', 'group_id', 'section', 'stem', 'filename')
        rows = [dict({field: store['items'][key].get(field) for field in fields},
                     **({'patch_category': store['items'][key]['patch_category']}
                        if 'patch_category' in store['items'][key] else {}),
                     has_audio=bool(store['items'][key].get('current_audio')))
                for key in store['order'] if display_section(store['items'][key]) in groups]
    elif category == 'air':
        from voicepack_backend.air_voicepack import load_air_store, air_language_status, kill_effect_ids, air_lyrics_path, STORE_NAME
        mapping = air_lyrics_path(project) if audio_state.enabled(project) else project_record(project, STORE_NAME)
        _require_mapping_file(mapping, '空战台词映射尚未初始化。请先进入音频制作，再返回核对成品。')
        store = load_air_store(project)
        language = {'中文': 'zh', '简体中文': 'zh', '繁體中文': 'zh',
                    '日语': 'jp', '日本語': 'jp', '英语': 'en',
                    'English': 'en'}.get(config.get('language'), config.get('language'))
        language = export_language(language)
        config = dict(config, language=language)
        status = air_language_status(store, language)
        if status['state'] == 'uninitialized':
            raise UninitializedProductMapping(status['message'] + '，项目成品待核验')
        if status['state'] != 'ready':
            raise ValueError(status['message'] + '，项目成品待核验')
        partition = store['languages'][language]
        order = partition['order'] + (kill_effect_ids(partition) if include_kill_effects else [])
        rows = [{'item_id': key, 'trigger_id': key, 'group_id': partition['items'][key].get('group_id', ''),
                 'filename': partition['items'][key]['filename'],
                 'has_audio': bool(partition['items'][key].get('current_audio'))}
                for key in order]
    else:
        raise ValueError('项目类别不支持成品核验')
    if store.get('project_id') != identity:
        raise ValueError('制作映射与项目ID不一致，项目成品待核验')
    from .patch_fmod import confirmed_targets
    targets = confirmed_targets(project, identity)
    if targets is not None:
        active = {target['id'] for target in targets}
        rows = [row for row in rows if row['item_id'] in active]
        if category == 'air':
            config['_air_targets'] = targets
        if {target['id'] for target in targets if target['category'] != "kill"} - {r['item_id'] for r in rows}:
            raise ValueError("已确认的工程目标与制作项目不一致，请重新读取工程。")
    if cancelled.is_set():
        return None
    return settings, rows, config


def export_paths(project, settings, rows, config, *, land_candidates=False):
    """Resolve only exact destinations from the existing authoritative mapping."""
    if config.get('category') != 'air':
        from voicepack_backend.export_settings import land_export_path_candidates
        from .land_voicepack import load_land_store_raw
        store = load_land_store_raw(project, audio_metadata_only=True) if land_candidates else None
        candidates = land_export_path_candidates(project, settings, rows, store=store)
        return candidates if land_candidates else _LandProductPaths(candidates)
    from voicepack_backend.air_voicepack import load_air_store, air_language_status, validate_filename
    from voicepack_backend.export_settings import export_directory
    descriptor = read_project_descriptor(project)
    identity = project_identity(project, descriptor)
    if (descriptor.get('category') != 'air' or
            config.get('project_id') not in (None, '', identity)):
        raise ValueError(tr('空战项目身份与完成度上下文不一致，未推测导出路径'))
    language = config.get('language')
    store = load_air_store(project)
    if store.get('project_id') != identity:
        raise ValueError(tr('空战映射与项目ID不一致，未推测导出路径'))
    status = air_language_status(store, language)
    if status['state'] != 'ready':
        raise ValueError(status['message'])
    authority = store['languages'][language]['items']
    destination = export_directory(project, config, settings, language=language, air=True)
    paths = {}
    for row in rows:
        identity = row.get('item_id')
        saved = authority.get(identity)
        if (not saved or saved.get('trigger_id') != identity or
                row.get('trigger_id', identity) != identity or
                saved.get('filename') != row.get('filename')):
            raise ValueError(tr('空战触发映射与项目记录不一致，未推测导出路径'))
        paths[identity] = destination / validate_filename(saved['filename'])
    return paths


class _LandProductPaths(dict):
    """Selected read path per slot, with exact alternate paths for the audit."""

    def __init__(self, candidates):
        super().__init__()
        self.directories = {path.parent for locations in candidates.values() for path in locations}
        self.alternate_paths = set()
        for identity, (primary, *legacy) in candidates.items():
            chosen = primary
            for alternate in legacy:
                try:
                    if not alternate.is_file():
                        continue
                    try:
                        land_export_header(primary)
                    except (OSError, ValueError):
                        land_export_header(alternate)
                        chosen = alternate
                except (OSError, ValueError):
                    continue
                break
            self[identity] = chosen
            self.alternate_paths.update(path for path in (primary, *legacy) if path != chosen)


def supports_finished_pcm(info):
    return (info['codec'] == 1 and info['bits'] == 16 and info['channels'] in (1, 2)
            and 8000 <= info['sample_rate'] <= 192000 and info['frames'] > 0)


# Only the monitor and the overview may reuse a header. Publication and audit
# deliberately use the original validators below, independent of this LRU.
_headers = OrderedDict()
_header_lock = threading.Lock()


def forget_header(project, path):
    # A file notification also invalidates previews for in-place replacement
    # with an identical stat. This discriminator never enters a publication.
    revision = uuid.uuid4().hex
    with _header_lock:
        for strict in (False, True):
            key = project, path, strict
            if key in _headers:
                _headers[key] = (None, revision)


def observed_header(project, path, reader, strict):
    # Resolved project roots and absolute WindowsPath keys are case-insensitive.
    key = project, path, strict
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
        raise ValueError(tr('目标是链接，未将其计为成品'))
    stamp = file_identity(info)
    with _header_lock:
        entry = _headers.setdefault(key, (None, ''))
        _headers.move_to_end(key)
        if len(_headers) > 4096:
            _headers.popitem(last=False)
        if entry[0] == stamp:
            return entry
    fingerprint = reader(path)
    with _header_lock:
        if stamp != fingerprint or _headers.get(key) not in (entry, (stamp, entry[1])):
            raise BlockingIOError(tr('文件仍在写入，等待稳定'))
        _headers[key] = (stamp, entry[1])
        return _headers[key]


def land_export_header(path):
    """A compatibility candidate must be a usable product at its exact route."""
    from .land_voicepack import _regular_file

    _, observed = _regular_file(path)
    info = wav_header(path, details=True)
    if info['fingerprint'] != observed:
        raise BlockingIOError(tr('文件正在写入'))
    if not supports_finished_pcm(info):
        raise ValueError(tr('已有成品为不支持的WAV规格；当前音轨需要单声道或双声道的8～192kHz PCM16 WAV，原文件未修改'))
    return observed


def file_identity(value):
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def wav_header(path, *, details=False):
    """Read at most 64 KiB of metadata; never decode/hash the audio payload."""
    with Path(path).open('rb') as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError(tr('目标不是普通WAV文件'))
        head = source.read(12)
        if len(head) != 12 or head[:4] != b'RIFF' or head[8:] != b'WAVE':
            raise ValueError(tr('不是有效的RIFF WAV文件'))
        declared = struct.unpack('<I', head[4:8])[0] + 8
        if declared > before.st_size or declared < 44:
            raise ValueError(tr('WAV尚未写入完整或长度无效'))
        frame_bytes = None
        data_bytes = None
        cursor = 12
        for _ in range(64):
            if cursor + 8 > min(declared, 65536):
                break
            source.seek(cursor)
            chunk = source.read(8)
            if len(chunk) != 8:
                break
            name, size = chunk[:4], struct.unpack('<I', chunk[4:])[0]
            end = cursor + 8 + size
            if end > declared or end > before.st_size:
                raise ValueError(tr('WAV块长度超出已落盘文件'))
            if name == b'fmt ':
                if size < 16 or size > 4096:
                    raise ValueError(tr('WAV格式头无效'))
                raw = source.read(min(size, 40))
                if len(raw) < 16:
                    raise ValueError(tr('WAV格式头不完整'))
                codec, channels, rate, byte_rate, alignment, bits = struct.unpack('<HHIIHH', raw[:16])
                if codec == 0xfffe and len(raw) >= 40:
                    codec = struct.unpack('<H', raw[24:26])[0]
                if (codec not in (1, 3) or channels < 1 or rate < 1 or bits not in (8, 16, 24, 32, 64)
                        or bits % 8 or alignment != channels * bits // 8
                        or byte_rate != rate * alignment or (codec == 3 and bits not in (32, 64))):
                    raise ValueError(tr('WAV格式头不受支持或不一致'))
                frame_bytes = alignment
            elif name == b'data':
                data_bytes = size
                if frame_bytes is not None:
                    break
            cursor = end + (size & 1)
        if not frame_bytes or not data_bytes or data_bytes % frame_bytes:
            raise ValueError(tr('WAV没有有效的非零音频帧或头部超出轻量检查范围'))
        after = os.fstat(source.fileno())
        if file_identity(before) != file_identity(after):
            raise BlockingIOError(tr('文件正在写入'))
        fingerprint = file_identity(after)
        if details:
            return {'fingerprint': fingerprint, 'codec': codec, 'channels': channels,
                    'sample_rate': rate, 'bits': bits, 'frames': data_bytes // frame_bytes}
        return fingerprint
