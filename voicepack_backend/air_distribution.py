"""Verified copies of a complete current air export set; never synthesize/DSP.

Inputs are current registered exports or explicitly verified directory products.
Conflicting registered histories require a separate user-confirmed receipt;
they are never rewritten as generated results. Directory publication is
journalled and compensatable, not a claimed three-directory atomic operation.
"""

from voicepack_backend.project_paths import project_descriptor_path
import copy
import hashlib
import os
import shutil
import uuid
import wave
import threading
import time
from collections import OrderedDict
from contextlib import ExitStack
from pathlib import Path

from .air_distribution_rules import build_distribution_sets, confirmed_air_scope, distribution_rules_identity
from .air_voicepack import ENABLED_LANGUAGES, load_air_store
from .audio_export import read_export_records, item_export_key, export_record_is_current, _publication_lock
from .export_settings import ExportSettingsStore, export_directory
from .project_access import project_writer
from .project_paths import project_identity, project_layout, project_record
from .storage import read_json, write_json, file_hash, object_hash, utc_now, publish_new_directory


class AirDistributionError(ValueError):
    def __init__(self, message, report=None):
        self.report = report
        super().__init__(message)


class AirDistributionCancelled(AirDistributionError):
    pass


# A packaging preview is read-only and may be refreshed by filesystem events.
# Cache immutable observations, never an authorization or a project revision.
# Publication reuses observations while the same file identities remain intact.
_FILE_CACHE = OrderedDict()
_CACHE_LOCK = threading.RLock()
_CACHE_LIMIT = 512


def _fingerprint(path):
    path = Path(path)
    _no_links(path)
    value = path.stat()
    _regular(path)
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _cache_get(cache, key):
    cache = _FILE_CACHE if cache is None else cache
    with _CACHE_LOCK:
        value = cache.pop(key, None)
        if value is not None:
            cache[key] = value
        return copy.deepcopy(value)


def _cache_put(cache, key, value):
    cache = _FILE_CACHE if cache is None else cache
    with _CACHE_LOCK:
        cache.pop(key, None)
        cache[key] = copy.deepcopy(value)
        own = [entry for entry in cache
               if isinstance(entry, tuple) and entry and str(entry[0]).startswith('air_distribution.')]
        for entry in own[:-_CACHE_LIMIT]:
            cache.pop(entry, None)


def _observed_hash(path, cache=None):
    path = Path(path)
    before = _fingerprint(path)
    key = ('air_distribution.sha256', str(path.absolute()), before)
    digest = _cache_get(cache, key)
    if digest is None:
        digest = file_hash(path)
        if _fingerprint(path) != before:
            raise AirDistributionError('文件在核对期间改变：' + str(path))
        _cache_put(cache, key, digest)
    return digest, before


def _observed_audio(path, cache=None):
    path = Path(path)
    digest, before = _observed_hash(path, cache)
    key = ('air_distribution.pcm16', str(path.absolute()), before)
    specification = _cache_get(cache, key)
    if specification is None:
        specification = _audio_info(path)
        if _fingerprint(path) != before:
            raise AirDistributionError('成品在PCM核对期间改变：' + str(path))
        _cache_put(cache, key, specification)
    return digest, specification, before


def _directory_product(path, cache):
    """Use the same finished-WAV definition as the packaging page."""
    from .product_context import supports_finished_pcm, wav_header
    _no_links(path)
    info = wav_header(path, details=True)
    if not supports_finished_pcm(info):
        raise AirDistributionError('正式成品须为 8～192 kHz 单声道或双声道 PCM16 WAV：' + path.name)
    digest, fingerprint = _observed_hash(path, cache)
    if fingerprint != info['fingerprint']:
        raise AirDistributionError('成品在核对期间改变：' + str(path))
    spec = dict(format='wav', encoding='pcm_s16le', sample_width=2, sample_rate=info['sample_rate'],
                channels=info['channels'], frames=info['frames'], duration=info['frames'] / info['sample_rate'])
    return digest, spec, fingerprint


def _current_export(record, item, cache=None):
    # Always re-evaluate the current project/track metadata, even on a cache hit.
    if not export_record_is_current(record, item, verify_file=False):
        return False
    paths = [Path(record.get('audio_path', ''))]
    if record.get('kind') in ('audio_track', 'audio_track_export'):
        from .audio_tracks import get_track
        track = record if record.get('kind') == 'audio_track' else get_track(record['project_path'], item)
        if not track:
            return False
        paths.extend(Path(track[field]) for field in ('base_audio_path', 'audio_path'))
    fingerprints = {str(path): _fingerprint(path) for path in paths}
    key = ('air_distribution.current', object_hash(dict(record=record, item=item, files=fingerprints)))
    if _cache_get(cache, key):
        return True
    valid = export_record_is_current(record, item, verify_file=True)
    if any(_fingerprint(Path(path)) != before for path, before in fingerprints.items()):
        raise AirDistributionError('成品或当前音轨在核对期间改变')
    if valid:
        _cache_put(cache, key, True)
    return valid


def _cancel(cancelled):
    if cancelled and cancelled():
        raise AirDistributionCancelled('分配已取消；all原成品保留。')


def _no_links(path):
    # Check the original address before resolve(), including existing parents.
    path = Path(path).absolute()
    for candidate in (path,) + tuple(path.parents):
        if candidate.exists() or candidate.is_symlink():
            if candidate.is_symlink() or getattr(candidate.lstat(), 'st_file_attributes', 0) & 0x400:
                raise AirDistributionError('不能跟随链接或junction：' + str(candidate))


def _regular(path):
    _no_links(path)
    if not path.is_file():
        raise AirDistributionError('不是普通文件：' + str(path))


def _audio_info(path):
    """Decode the complete final WAV; no FFmpeg, filters, resampling or gain."""
    _regular(path)
    with wave.open(str(path), 'rb') as handle:
        if handle.getcomptype() != 'NONE' or handle.getsampwidth() != 2:
            raise AirDistributionError('正式成品不是WAV／PCM16：' + path.name)
        rate, channels, frames = handle.getframerate(), handle.getnchannels(), handle.getnframes()
        if rate <= 0 or channels not in (1, 2) or frames <= 0:
            raise AirDistributionError('正式成品规格或时长无效：' + path.name)
        count, signal = 0, False
        while True:
            data = handle.readframes(65536)
            if not data:
                break
            count += len(data)
            signal = signal or any(data)
        if count != frames * channels * 2:
            raise AirDistributionError('正式成品解码不完整：' + path.name)
        if not signal:
            raise AirDistributionError('正式成品全静音：' + path.name)
    return dict(format='wav', encoding='pcm_s16le', sample_width=2,
                sample_rate=rate, channels=channels, frames=frames, duration=frames / rate)


def _snapshots(project, *, include_packaging=False, directory_authority=False):
    from . import audio_state
    database = audio_state.enabled(project)
    names = ('export_settings.json',)
    if not database:
        names += ('air_voicepack.json',)
    if not directory_authority:
        names += ('audio_exports.json',)
        if not database:
            names += ('audio_tracks.json',)
    if include_packaging:
        _no_links(project_record(project, 'packaging.json'))
        names += ('packaging.json',)
    paths = [project_descriptor_path(project)] + [project_record(project, name) for name in names]
    if database:
        from .air_voicepack import air_lyrics_path
        paths.append(air_lyrics_path(project))
    snapshots = {str(path): file_hash(path) if path.is_file() else None for path in paths}
    if database:
        namespaces = ("air",) if directory_authority else ("air", "tracks")
        with audio_state._connection(project) as db:
            revisions = {name: audio_state.read_document(db, name, keys={}).get("revision", 0)
                         for name in namespaces}
        snapshots[str(audio_state.database_path(project))] = {"project": str(project), "revisions": revisions}
    return snapshots


def _assert_snapshots(snapshots):
    from . import audio_state
    for path, expected in snapshots.items():
        if isinstance(expected, dict):
            with audio_state._connection(expected["project"]) as db:
                current = {name: audio_state.read_document(db, name, keys={}).get("revision", 0)
                           for name in expected["revisions"]}
            matches = current == expected["revisions"]
        else:
            matches = (file_hash(Path(path)) if Path(path).is_file() else None) == expected
        if not matches:
            raise AirDistributionError('项目文本、音轨、导出或目录设置在分配期间改变；未采用旧修订。')


def _stored_record(project, journal):
    """Only documented address fields use portable project-relative storage."""
    from .project_relocation import internal_reference
    value = copy.deepcopy(journal)
    for field in ('stage_path', 'backup_root'):
        value[field] = internal_reference(project, value[field])
    for row in value['source_items']:
        row['path'] = internal_reference(project, row['path'])
    for row in value['targets'].values():
        for field in ('published_path', 'backup_path'):
            if row.get(field):
                row[field] = internal_reference(project, row[field])
    return value


def _packaging_sources(project):
    path = project_record(project, 'packaging.json')
    if not path.exists():
        return {'schema_version': 1, 'revision': 0}, {}
    _regular(path)
    value = read_json(path)
    if (not isinstance(value, dict) or value.get('schema_version') != 1
            or type(value.get('revision')) is not int or value['revision'] < 1):
        raise AirDistributionError('项目的校对打包设置无效，未覆盖原文件。')
    sources = value.get('external_products', {'schema_version': 1, 'records': {}})
    if (not isinstance(sources, dict) or sources.get('schema_version') != 1
            or not isinstance(sources.get('records'), dict)):
        raise AirDistributionError('已确认外部成品的来源证明无效，未自动忽略。')
    return value, sources['records']


def _external_receipt_row(project, identity, language, entry, record, receipt, path, cache):
    from .project_relocation import resolve_project_path
    if (not isinstance(receipt, dict) or receipt.get('schema_version') != 1
            or receipt.get('source_kind') != 'external_completed_product'
            or receipt.get('project_id') != identity or receipt.get('language') != language
            or any(receipt.get(field) != entry.get(field) for field in
                   ('trigger_id', 'filename', 'text_revision'))
            or receipt.get('text_signature') != object_hash({'text': entry.get('text', '')})
            or receipt.get('registered_export_signature') != object_hash(record)):
        raise AirDistributionError('外部成品来源证明的项目、触发、文本修订或原登记已改变；请重新明确采用。')
    stored_path = receipt.get('path', '')
    if not isinstance(stored_path, str) or not stored_path:
        raise AirDistributionError('外部成品来源证明缺少准确路径。')
    lexical = Path(stored_path)
    _no_links(lexical if lexical.is_absolute() else project / lexical)
    if resolve_project_path(project, stored_path) != path.resolve():
        raise AirDistributionError('外部成品来源证明不属于当前准确all目标。')
    digest, specification, fingerprint = _observed_audio(path, cache)
    if (list(fingerprint) != receipt.get('fingerprint') or digest != receipt.get('sha256')
            or specification != receipt.get('specification')
            or not 8000 <= specification['sample_rate'] <= 192000):
        raise AirDistributionError('已明确采用的外部成品已改变；旧证明未自动续期，请重新预览并确认。')
    return dict(status='ready', source_kind='external_completed_product', source_proof='explicit_packaging_acceptance',
                path=str(path), sha256=digest, specification=specification,
                fingerprint=list(fingerprint), project_id=identity, language=language)


def _project_scope(project, identity):
    from .patch_fmod import confirmed_targets
    return confirmed_air_scope(confirmed_targets(project, identity))


def audit_air_distribution(project_path, language=None, *, cancelled=None,
                           allow_external=False, cache=None, directory_authority=False):
    """Read-only inventory; external products require an explicit opt-in.

    Existing registrations retain their revision/lineage/SHA gates. A missing
    registration can instead describe an independently verified exact all file;
    this observation is never written as a generated or exported history entry.
    """
    _no_links(project_path)
    project = Path(project_path).resolve()
    before = _snapshots(project, include_packaging=allow_external and not directory_authority,
                        directory_authority=directory_authority)
    config = read_json(project_descriptor_path(project))
    identity = project_identity(project, config)
    if config.get('category') != 'air':
        raise AirDistributionError('分配仅适用于空战项目。')
    if language is None:
        language = config.get('language')
    if language not in ENABLED_LANGUAGES:
        raise AirDistributionError('当前制作语种没有已确认的空战分配规则。')
    settings, _ = ExportSettingsStore(project).load()
    original_root = Path(settings['export_root'])
    _no_links(original_root if original_root.is_absolute() else project / original_root)
    all_root = export_directory(project, config, settings, language=language, air=True)
    air = load_air_store(project)
    section = air['languages'].get(language, {})
    order, records = section.get('order', []), section.get('items', {})
    scope = _project_scope(project, identity)
    entries = [records[key] for key in order if key in records and (scope is None or key in scope)]
    sets = build_distribution_sets(entries, scope=scope)
    exports = {} if directory_authority else read_export_records(project)['records']
    _packaging, receipts = _packaging_sources(project) if allow_external and not directory_authority else ({}, {})
    result = {'schema_version': 1, 'created_at': utc_now(), 'project_id': identity,
        'project_path': str(project), 'language': language, 'layout_version': project_layout(project),
        'all_root': str(all_root), 'rules': distribution_rules_identity(scope),
        'sets': sets, 'items': [], 'issues': [], 'snapshots': before}
    if directory_authority:
        result['directory_authority'] = True
    for entry in entries:
        _cancel(cancelled)
        key, filename = entry['trigger_id'], entry['filename']
        row = dict(trigger_id=key, filename=filename, text=entry.get('text', ''),
                   text_revision=entry.get('text_revision'), status='missing')
        record = exports.get('air:%s:%s' % (language, key))
        receipt = receipts.get('air:%s:%s' % (language, key))
        if directory_authority:
            # The configured all file is current. Old manifests and receipts
            # remain untouched and are not authorization for a different path.
            path = all_root / filename
            try:
                actual, specification, fingerprint = _directory_product(path, cache)
                row.update(status='ready', source_kind='external_completed_product',
                    path=str(path), sha256=actual, specification=specification,
                    fingerprint=list(fingerprint), project_id=identity, language=language)
            except FileNotFoundError:
                row.update(reason='当前精确 all 目录中缺少成品。', code='missing_product')
            except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError) as exc:
                row.update(status='invalid', reason=str(exc), code='invalid_external_product')
        elif receipt is not None and allow_external:
            try:
                row.update(_external_receipt_row(project, identity, language, entry, record,
                                               receipt, all_root / filename, cache))
            except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError) as exc:
                row.update(status='invalid', reason=str(exc), code='external_receipt_expired')
        elif not record and allow_external:
            # An exact directory product is a distinct source, not a synthetic
            # successful generation/export record. Existing stale registrations
            # deliberately never take this branch.
            path = all_root / filename
            try:
                actual, specification, fingerprint = _observed_audio(path, cache)
                if not 8000 <= specification['sample_rate'] <= 192000:
                    raise AirDistributionError('外部成品采样率不在当前支持的8～192kHz范围内。')
                row.update(status='ready', source_kind='external_completed_product',
                    path=str(path), sha256=actual, specification=specification,
                    fingerprint=list(fingerprint), project_id=identity, language=language)
            except FileNotFoundError:
                row.update(reason='当前准确all目录中缺少外部成品。', code='missing_product')
            except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError) as exc:
                row.update(status='invalid', reason=str(exc), code='invalid_external_product')
        elif not record or record.get('status') != 'succeeded':
            row.update(reason='本项目当前制作语种没有成功的正式导出登记。', code='missing_export')
            if record and allow_external:
                row.update(status='invalid', code='registered_export_conflict',
                           reason='已有导出登记未成功；未自动将该文件降级为外部成品。')
        else:
            try:
                if (record.get('project_id') != identity or record.get('language') != language
                        or record.get('trigger_id') != key or record.get('filename') != filename
                        or record.get('export_key') != 'air:%s:%s' % (language, key)):
                    raise AirDistributionError('正式成品的项目／语言／触发／文件名归属不一致。')
                current = entry.get('current_audio')
                if not current:
                    raise AirDistributionError('当前条目没有生成结果，旧正式成品不能代替。')
                item = dict(current, trigger_id=key, filename=filename, text=entry.get('text', ''), language=language)
                if (entry.get('text_revision') != current.get('text_revision')
                        or entry.get('text') != current.get('text')):
                    raise AirDistributionError('当前正文已变化，旧音频和正式成品过期。')
                if not _current_export(record, item, cache):
                    raise AirDistributionError('正式成品未匹配当前生成／剪辑修订或SHA，须逐条重新正式导出。')
                _regular(all_root / filename)
                _regular(Path(record['audio_path']))
                path = Path(record['audio_path']).resolve()
                if path != (all_root / filename).resolve():
                    raise AirDistributionError('登记文件不在当前制作语种的正式成品目录。')
                actual, specification, fingerprint = _observed_audio(path, cache)
                if actual != record.get('export_sha256'):
                    raise AirDistributionError('正式成品SHA与登记不一致。')
                declared = record.get('delivery_specification') or record
                for field in ('sample_rate', 'channels'):
                    if declared.get(field) is not None and declared[field] != specification[field]:
                        raise AirDistributionError('正式成品规格与登记不一致：' + field)
                row.update(status='ready', path=str(path), sha256=actual,
                    specification=specification, export_id=record.get('export_id'),
                    base_id=record.get('base_id'), edit_revision=record.get('edit_revision'),
                    task_id=record.get('task_id'), speaker_id=record.get('speaker_id'),
                    source_kind='registered_export', fingerprint=list(fingerprint))
            except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError) as exc:
                row.update(status='invalid', reason=str(exc), code='stale_or_invalid_export')
                if allow_external:
                    row['reason'] += '；已有登记冲突，未自动按外部成品采用。'
        result['items'].append(row)
        if row['status'] != 'ready':
            result['issues'].append(copy.deepcopy(row))
    if directory_authority:
        ready = [row for row in result['items'] if row['status'] == 'ready']
        if ready:
            time.sleep(0.06)  # One stable window for all observed PCM files.
        for row in ready:
            _cancel(cancelled)
            try:
                if list(_fingerprint(row['path'])) != row['fingerprint']:
                    raise BlockingIOError('成品仍在写入：' + row['filename'])
            except (OSError, ValueError) as exc:
                row.update(status='invalid', reason=str(exc), code='unstable_product')
                result['issues'].append(copy.deepcopy(row))
    _assert_snapshots(before)
    result['counts'] = {status: sum(row['status'] == status for row in result['items'])
                        for status in ('ready', 'missing', 'invalid')}
    result['ok'] = len(result['items']) == len(sets['all']) and not result['issues']
    result['input_signature'] = object_hash({'project_id':identity, 'language':language,
        'all_root':str(all_root), 'rules_sha256':result['rules']['sha256'],
        'items':result['items'], 'snapshots':before})
    result['audit_sha256'] = object_hash(result)
    return result


def preview_external_products(project_path, language=None, *, cache=None, cancelled=None):
    """Preview an explicit override for conflicting old export registrations.

    This does not adopt an editing track, alter an export registration, or grant
    a blanket exception. Each receipt describes the exact currently observed
    all file and the conflicting record that the user is choosing to supersede.
    """
    project = Path(project_path).resolve()
    audit = audit_air_distribution(project, language, allow_external=True, cache=cache, cancelled=cancelled)
    language = audit['language']
    package, _saved = _packaging_sources(project)
    air = load_air_store(project)
    entries = air['languages'][language]['items']
    exports = read_export_records(project)['records']
    receipts, issues, candidates = [], [], 0
    for issue in audit['issues']:
        if issue.get('code') not in ('registered_export_conflict', 'stale_or_invalid_export',
                                      'external_receipt_expired'):
            continue
        _cancel(cancelled)
        candidates += 1
        key = issue['trigger_id']
        entry = entries[key]
        path = Path(audit['all_root']) / entry['filename']
        try:
            digest, specification, fingerprint = _observed_audio(path, cache)
            if not 8000 <= specification['sample_rate'] <= 192000:
                raise AirDistributionError('外部成品采样率不在当前支持的8～192kHz范围内。')
            receipts.append(dict(schema_version=1, source_kind='external_completed_product',
                project_id=audit['project_id'], language=language, trigger_id=key,
                filename=entry['filename'], text_revision=entry.get('text_revision'),
                text_signature=object_hash({'text': entry.get('text', '')}), path=str(path),
                sha256=digest, fingerprint=list(fingerprint), specification=specification,
                registered_export_signature=object_hash(exports.get('air:%s:%s' % (language, key))),
                previous_reason=issue.get('reason', ''), previous_code=issue.get('code', '')))
        except (OSError, ValueError, KeyError, TypeError, wave.Error, EOFError) as exc:
            issues.append(dict(trigger_id=key, filename=entry['filename'], path=str(path),
                               code='invalid_external_product', reason=str(exc)))
    _assert_snapshots(audit['snapshots'])
    result = dict(schema_version=1, project_id=audit['project_id'], language=language,
        source_root=audit['all_root'], receipts=receipts, issues=issues,
        packaging_revision=package['revision'], snapshots=audit['snapshots'],
        source_signature=audit['input_signature'],
        counts=dict(candidates=candidates, acceptable=len(receipts), invalid=len(issues)),
        ok=bool(receipts) and not issues)
    result['input_signature'] = object_hash(result)
    return result


@project_writer('project_path')
def accept_external_products(project_path, preview=None, *, language=None, expected_signature=None,
                             cache=None, cancelled=None):
    """Persist only explicitly confirmed source receipts, preserving FMOD data.

    The preview is not trusted as executable input: authority, exact paths, PCM,
    observations and the packaging revision are re-read under the write lease
    and the existing per-record lock before any receipt is committed.
    """
    if preview is not None:
        if not isinstance(preview, dict):
            raise AirDistributionError('请先预览外部成品来源，再明确确认采用。')
        expected_signature = expected_signature or preview.get('input_signature')
        if language is not None and preview.get('language') != language:
            raise AirDistributionError('外部成品预览与当前制作语种不一致，请重新预览。')
    if not isinstance(expected_signature, str) or not expected_signature:
        raise AirDistributionError('请先预览外部成品来源，再明确确认采用。')
    project = Path(project_path).resolve()
    path = project_record(project, 'packaging.json')
    from .annotations import _lock
    from .project_relocation import internal_reference
    with _lock(path):
        confirmed = preview_external_products(project, language, cache=cache, cancelled=cancelled)
        language = confirmed['language']
        if expected_signature != confirmed['input_signature']:
            raise AirDistributionError('预览后成品、原登记或校对打包设置已改变；未采用过期来源。', confirmed)
        if not confirmed['ok']:
            raise AirDistributionError('没有可安全采用的冲突成品，请先解决来源问题。', confirmed)
        package, saved = _packaging_sources(project)
        if package['revision'] != confirmed['packaging_revision']:
            raise AirDistributionError('校对打包设置已在其他窗口更新，请重新预览。')
        value = copy.deepcopy(package)
        external = copy.deepcopy(value.get('external_products', {'schema_version': 1, 'records': {}}))
        records = copy.deepcopy(saved)
        for receipt in confirmed['receipts']:
            _cancel(cancelled)
            if list(_fingerprint(Path(receipt['path']))) != receipt['fingerprint']:
                raise AirDistributionError('外部成品在确认期间改变，未保存来源证明。')
            stored = copy.deepcopy(receipt)
            stored['path'] = internal_reference(project, receipt['path'])
            stored['accepted_at'] = utc_now()
            records['air:%s:%s' % (language, receipt['trigger_id'])] = stored
        _assert_snapshots(confirmed['snapshots'])
        _cancel(cancelled)
        external.update(schema_version=1, records=records)
        value.update(schema_version=1, revision=package['revision'] + 1, updated_at=utc_now(),
                     external_products=external)
        write_json(path, value)
    return dict(status='accepted', accepted=len(confirmed['receipts']), project_id=confirmed['project_id'],
                language=language, revision=value['revision'], receipts=confirmed['receipts'])


def preview_air_distribution(project_path, language=None, *, cancelled=None,
                             allow_external=True, cache=None, directory_authority=False):
    """Read-only source/target plan; its signature binds the overwrite consent.

    ``extras`` are retained in the new packaging mode, never removed to make a
    directory's file count match a role. They are not applicable voice triggers.
    """
    audit = audit_air_distribution(project_path, language, cancelled=cancelled,
                                   allow_external=allow_external, cache=cache,
                                   directory_authority=directory_authority)
    root = Path(audit['all_root']).parent
    sources = {row['trigger_id']: row for row in audit['items']}
    targets, target_issues = [], []
    for name in ('betty', 'rita', 'xiao906'):
        if not audit['sets'][name]:
            continue
        _cancel(cancelled)
        directory = root / name
        plan = dict(name=name, path=str(directory), expected=len(audit['sets'][name]),
                    missing=[], overwrites=[], unchanged=[], extras=[], fingerprints={})
        try:
            actual = _tree(directory, cache=cache)
            expected = {entry['filename'] for entry in audit['sets'][name]}
            for entry in audit['sets'][name]:
                source = sources[entry['trigger_id']]
                path = directory / entry['filename']
                row = dict(filename=entry['filename'], path=str(path), source_path=source.get('path', ''),
                           sha256=source.get('sha256', ''), trigger_id=entry['trigger_id'])
                aliases = [relative for relative in actual
                           if relative.casefold() == entry['filename'].casefold()
                           and relative != entry['filename']]
                if aliases:
                    raise AirDistributionError('目标存在大小写不一致的文件名冲突：' + str(directory / aliases[0]))
                _no_links(path)
                if path.exists() and not path.is_file():
                    raise AirDistributionError('分配目标文件名被目录或其他对象占用：' + str(path))
                if entry['filename'] not in actual:
                    plan['missing'].append(row)
                elif actual[entry['filename']] == source.get('sha256'):
                    plan['unchanged'].append(row)
                else:
                    row['previous_sha256'] = actual[entry['filename']]
                    plan['overwrites'].append(row)
            for relative, digest in actual.items():
                path = directory / relative
                plan['fingerprints'][relative] = list(_fingerprint(path))
                if relative not in expected:
                    plan['extras'].append(dict(filename=relative, path=str(path), sha256=digest))
        except (OSError, ValueError) as exc:
            issue = dict(status='invalid', code='target_conflict', target=name,
                         path=str(directory), reason=str(exc))
            target_issues.append(issue)
            plan['error'] = str(exc)
        targets.append(plan)
    audit['source_input_signature'] = audit['input_signature']
    audit['issues'].extend(target_issues)
    audit['ok'] = audit['ok'] and not target_issues
    satisfied = audit['ok'] and all(not row['missing'] and not row['overwrites'] for row in targets)
    plan = dict(source_root=audit['all_root'], targets=targets, already_satisfied=satisfied)
    audit.update(plan=plan, source_root=plan['source_root'], targets=targets, already_satisfied=satisfied)
    audit['input_signature'] = object_hash(dict(source=audit['source_input_signature'], plan=plan))
    audit['audit_sha256'] = object_hash({key: value for key, value in audit.items() if key != 'audit_sha256'})
    return audit


def _assert_plan_targets(audit, cache=None):
    for target in audit['targets']:
        directory = Path(target['path'])
        fingerprints = _tree(directory, fingerprints=True)
        if fingerprints != target['fingerprints']:
            raise AirDistributionError('确认后分配目标已改变，请重新预览覆盖清单：' + target['name'])


def _tree(directory, *, cache=None, fingerprints=False, rename_stable=False):
    _no_links(directory)
    if not directory.exists():
        return {}
    if not directory.is_dir():
        raise AirDistributionError('分配目标不是普通目录：' + str(directory))
    result = {}
    for path in directory.rglob('*'):
        if path.is_symlink() or getattr(path.lstat(), 'st_file_attributes', 0) & 0x400:
            raise AirDistributionError('分配目标包含链接，未替换：' + str(path))
        if path.is_file():
            value = (list(_fingerprint(path)) if fingerprints else _observed_hash(path, cache)[0])
            result[path.relative_to(directory).as_posix()] = value[:4] if fingerprints and rename_stable else value
        elif not path.is_dir():
            raise AirDistributionError('分配目标包含特殊文件，未替换：' + str(path))
    return result


def _assert_sources(audit):
    for source in audit['items']:
        if source['status'] != 'ready':
            raise AirDistributionError('无法分配成品 %s：%s' %
                                       (source['filename'], source.get('reason') or source['status']), audit)
        if list(_fingerprint(source['path'])) != source['fingerprint']:
            raise AirDistributionError('all 源文件在核查后改变，请重新核对：' + source['filename'])


def verify_distribution_plan(audit, project_path, language=None):
    if language is None:
        language = read_json(project_descriptor_path(project_path)).get('language')
    if (audit.get('project_path') != str(Path(project_path).resolve()) or audit.get('language') != language
            or audit.get('rules') != distribution_rules_identity(_project_scope(project_path, audit.get('project_id')))
            or audit.get('audit_sha256') != object_hash({key: value for key, value in audit.items() if key != 'audit_sha256'})):
        raise AirDistributionError('分配预览与当前项目、制作语种或规则不一致，请重新核对。')
    _assert_snapshots(audit['snapshots'])
    _assert_sources(audit)
    if audit.get('targets'):
        _assert_plan_targets(audit)
    return audit


def _copy_product(source, destination, expected_sha, cancelled=None):
    source, destination = Path(source), Path(destination)
    before = _fingerprint(source)
    digest = hashlib.sha256()
    with source.open('rb') as incoming, destination.open('xb') as outgoing:
        while True:
            _cancel(cancelled)
            chunk = incoming.read(1024 * 1024)
            if not chunk:
                break
            outgoing.write(chunk)
            digest.update(chunk)
        outgoing.flush()
        os.fsync(outgoing.fileno())
    if _fingerprint(source) != before or digest.hexdigest() != expected_sha:
        raise AirDistributionError('分配源文件在复制期间改变：' + str(source))
    return digest.hexdigest()


@project_writer('project_path')
def distribute_air_exports(project_path, *, language=None, expected_input_signature=None,
                            cancelled=None, progress=None, allow_external=False, cache=None, preview=None,
                            directory_authority=False):
    """Copy the active inventory to the verified role sets, with backups.

    Existing target directories (including extra user files) are retained in a
    unique backup tree.  Nothing in all is moved or deleted.  A failure/cancel
    restores any replaced target from that backup and keeps staging diagnostics.
    """
    _no_links(project_path)
    project = Path(project_path).resolve()
    if project_layout(project) != 2:
        raise AirDistributionError('请先完成规范化迁移，再使用制作语言层分配。')
    if directory_authority and preview is not None and not preview.get('directory_authority'):
        raise AirDistributionError('现有分配预览使用旧成品规则，请重新预览。')
    audit = (verify_distribution_plan(copy.deepcopy(preview), project, language) if preview is not None else
             preview_air_distribution(project, language, cancelled=cancelled, cache=cache,
                                      directory_authority=directory_authority)
             if allow_external else audit_air_distribution(project, language, cancelled=cancelled, cache=cache))
    language = audit['language']
    if expected_input_signature is not None and audit['input_signature'] != expected_input_signature:
        raise AirDistributionError('核对后正式成品或项目修订已改变，请重新核对再分配。', audit)
    if not audit['ok']:
        if directory_authority:
            source_issues = [row['filename'] for row in audit['items'] if row['status'] != 'ready']
            if source_issues:
                raise AirDistributionError('以下正式成品缺失或不可读：' + '、'.join(source_issues), audit)
        raise AirDistributionError('当前制作语种的正式成品尚不完整或含旧修订，未发布角色目录。', audit)
    if allow_external and audit['already_satisfied']:
        return dict(schema_version=1, status='completed', already_satisfied=True, skipped=True,
                    project_id=audit['project_id'], language=language, rules=audit['rules'],
                    source_unchanged=True, source_items=audit['items'], plan=audit['plan'],
                    targets={row['name']: row for row in audit['targets']})
    identifier = uuid.uuid4().hex
    root = Path(audit['all_root']).parent
    stage = root / ('.vocalis-distribution-' + identifier)
    backups = root / '.distribution-backups' / identifier
    _no_links(stage)
    _no_links(backups)
    targets = tuple(name for name in ('betty', 'rita', 'xiao906') if audit['sets'][name])
    sources = {row['trigger_id']: row for row in audit['items']}
    required = sum(Path(sources[row['trigger_id']]['path']).stat().st_size
                   for target in targets for row in audit['sets'][target]) + 2 * 1024 * 1024
    if shutil.disk_usage(root).free < required:
        raise AirDistributionError('目标卷没有足够的分配暂存空间。')
    journal = dict(schema_version=1, distribution_id=identifier, project_id=audit['project_id'],
        language=language, rules=audit['rules'], audit_sha256=audit['audit_sha256'],
        status='staging', created_at=utc_now(), source_items=audit['items'], targets={},
        stage_path=str(stage), backup_root=str(backups))
    stage.mkdir(parents=False, exist_ok=False)
    journal_path = stage / 'journal.json'
    committed, saved = [], []
    prepared, original_observations = {}, {}
    target_plans = {row['name']: row for row in audit.get('targets', [])}
    leases = ExitStack()
    try:
        for target in targets:
            leases.enter_context(_publication_lock(root / target))
        for source in audit['items']:
            leases.enter_context(_publication_lock(Path(source['path'])))
        _assert_snapshots(audit['snapshots'])
        if allow_external:
            _assert_plan_targets(audit, cache)
        _assert_sources(audit)
        write_json(journal_path, journal)
        for target in targets:
            _cancel(cancelled)
            destination = root / target
            if target in target_plans:
                target_plan = target_plans[target]
                previous = {row['filename']: row['sha256']
                            for row in target_plan['unchanged'] + target_plan['extras']}
                previous.update({row['filename']: row['previous_sha256'] for row in target_plan['overwrites']})
            else:
                previous = _tree(destination, cache=cache)
            original_observations[target] = _tree(destination, fingerprints=True)
            payload = stage / 'payload' / target
            payload.mkdir(parents=True, exist_ok=False)
            expected_names = {entry['filename'] for entry in audit['sets'][target]}
            preserved = {}
            if allow_external:
                # Preserve unrelated user files in the active role directory as
                # well as in its full backup. Only confirmed applicable names
                # are replaced by this operation.
                for relative, expected_sha in previous.items():
                    if relative in expected_names:
                        continue
                    _cancel(cancelled)
                    original, retained = destination / relative, payload / relative
                    _regular(original)
                    retained.parent.mkdir(parents=True, exist_ok=True)
                    digest = _copy_product(original, retained, expected_sha, cancelled)
                    preserved[relative] = digest
            copied = []
            for index, entry in enumerate(audit['sets'][target], 1):
                _cancel(cancelled)
                source = sources[entry['trigger_id']]
                output = payload / entry['filename']
                _no_links(output)
                digest = _copy_product(source['path'], output, source['sha256'], cancelled)
                copied.append(dict(entry, sha256=digest, size=output.stat().st_size))
                if progress:
                    progress(dict(stage='copying', target=target, done=index, total=len(audit['sets'][target])))
            payload_files = dict(preserved, **{row['filename']: row['sha256'] for row in copied})
            prepared[target] = _tree(payload, fingerprints=True, rename_stable=True)
            if set(prepared[target]) != set(payload_files):
                raise AirDistributionError('暂存集合与确定规则不一致。')
            journal['targets'][target] = dict(expected=len(copied), files=copied, previous=previous)
            if allow_external:
                journal['targets'][target]['preserved'] = preserved
            write_json(journal_path, journal)
        _cancel(cancelled)
        _assert_snapshots(audit['snapshots'])
        journal['status'] = 'publishing'; write_json(journal_path, journal)
        for target in targets:
            _cancel(cancelled)
            destination = root / target
            info = journal['targets'][target]
            if _tree(destination, fingerprints=True) != original_observations[target]:
                raise AirDistributionError('目标目录在核查后改变，未覆盖：' + target)
            if destination.exists():
                backup = backups / target
                _no_links(backup)
                backup.parent.mkdir(parents=True, exist_ok=True)
                publish_new_directory(destination, backup)
                saved.append(target)
                info['backup_path'] = str(backup)
                if _tree(backup, fingerprints=True, rename_stable=True) != {
                        name: stamp[:4] for name, stamp in original_observations[target].items()}:
                    raise AirDistributionError('原目标完整备份校验失败。')
            publish_new_directory(stage / 'payload' / target, destination)
            committed.append(target)
            if _tree(destination, fingerprints=True, rename_stable=True) != prepared[target]:
                raise AirDistributionError('分配发布后的数量或内容校验失败。')
            info['published_path'] = str(destination)
            write_json(journal_path, journal)
            _cancel(cancelled)
        _assert_snapshots(audit['snapshots'])
        _assert_sources(audit)
        _cancel(cancelled)
        journal.update(status='completed', completed_at=utc_now(), source_unchanged=True)
        write_json(journal_path, journal)
        record_path = project_record(project, 'audio_distributions.json')
        from .annotations import _lock
        with _lock(record_path):
            records = read_json(record_path) if record_path.is_file() else {'schema_version':1,'records':{}}
            if records.get('schema_version') != 1 or not isinstance(records.get('records'), dict):
                raise AirDistributionError('分配记录格式无效，未覆盖原记录。')
            records['records'][identifier] = _stored_record(project, journal)
            write_json(record_path, records)
        return journal
    except BaseException as exc:
        rollback_errors = []
        # Compensate only files this operation just published. Never remove
        # unexpected changes; retain them separately before restoring backups.
        for target in reversed(tuple(dict.fromkeys(committed + saved))):
            try:
                destination = root / target
                if target in committed and destination.exists():
                    retained = stage / 'unpublished' / target
                    retained.parent.mkdir(parents=True, exist_ok=True)
                    publish_new_directory(destination, retained)
                if target in saved:
                    publish_new_directory(backups / target, destination)
            except (OSError, ValueError) as failure:
                rollback_errors.append(dict(target=target,error=str(failure)))
        journal.update(status='cancelled' if isinstance(exc,AirDistributionCancelled) else 'failed',
            error=str(exc), rollback_errors=rollback_errors)
        try: write_json(journal_path,journal)
        except (OSError,ValueError): pass
        raise
    finally:
        leases.close()
