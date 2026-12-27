"""Explicit, recoverable in-place compact migration; no models or DSP.

The old migration remains available for legacy layout conversion. This variant
keeps the selected project root and retains one complete sibling backup.
"""
import copy
import hashlib
import os
import re
import shutil
import uuid
from pathlib import Path

from .project_migration import (MigrationError, MigrationCancelled, ACTIVE,
    _walk, _stat, _linked, _references, _save_journal, _cancel)
from .project_paths import (ProjectPaths, compact_storage, descriptor_v2,
    project_descriptor_path, read_project_descriptor, project_identity,
    project_record, speaker_path, speaker_resource_name, trial_read_scope)
from .project_relocation import resolve_project_path, relocation_proof
from .storage import read_audio_track_index, read_json, file_hash, object_hash, utc_now, contained_path

MARKER = '.vocalis-compact.json'


def _plain_address(value):
    """Check lexical ancestors before resolve can erase a reparse boundary."""
    path = Path(os.path.abspath(str(value)))
    for current in (path,) + tuple(path.parents):
        if (current.exists() or current.is_symlink()) and _linked(current):
            raise MigrationError('迁移地址经过链接或重解析点：' + str(current))
    return path


def _identity(path):
    path = _plain_address(path)
    value = path.stat()
    if not value.st_dev or not value.st_ino:
        raise MigrationError('文件系统未提供可靠文件标识，不能复用已校验暂存结果。')
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns,
        value.st_ctime_ns, getattr(value, 'st_nlink', 1), getattr(value, 'st_file_attributes', 0))


def _internal(root, value):
    if not value:
        return None
    path = resolve_project_path(root, value)
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return None


def _documents(root, inventory, track_index):
    documents = {}
    for row in inventory:
        path = root / row['source']
        if path == track_index or (path.suffix.lower() == '.json' and row['size'] <= 64 * 1024 * 1024):
            try:
                documents[row['source']] = read_audio_track_index(path) if path == track_index else read_json(path)
            except (ValueError, OSError) as exc:
                raise MigrationError('项目JSON不可读，未迁移：%s：%s' % (row['source'], exc)) from exc
    return documents


def plan_compact(root, *, cancelled=None, progress=None):
    """Read-only inventory. Does not hash large assets or write project files."""
    root = _plain_address(root).resolve()
    if not root.is_dir() or _linked(root):
        raise MigrationError('项目必须是普通目录，不能跟随链接。')
    config = read_project_descriptor(root)
    from . import audio_state
    if audio_state.enabled(root):
        raise MigrationError("请先从最新音轨数据库生成兼容快照，再转换项目目录布局。")
    track_index = ProjectPaths(root, config).record("audio_tracks.json")
    if config.get('layout_version', 1) != 2:
        raise MigrationError('请先通过现有规范化迁移转换旧布局；精简迁移目前只接受布局2。')
    if compact_storage(descriptor=config):
        raise MigrationError('此项目已经使用compact-v1，不重复迁移。')
    identity = project_identity(root, config)
    migration_id = uuid.uuid4().hex
    stage = root.parent / ('.vocalis-compact-' + migration_id)
    backup = root.with_name(root.name + '_迁移备份_' + migration_id[:8])
    diagnostics, files = [], []
    for path, kind in _walk(root, cancelled):
        if kind != 'file':
            diagnostics.append({'path': path.relative_to(root).as_posix(),
                'reason': '链接或特殊文件不能安全迁移', 'blocking': True})
            continue
        files.append({'source': path.relative_to(root).as_posix(), **_stat(path)})
    documents = _documents(root, files, track_index)
    upgraded = descriptor_v2(root, config)
    upgraded.update(storage_profile='compact-v1', recorded_root=str(root))
    used, speakers = [], {}
    for row in upgraded['speakers']:
        name = speaker_resource_name(row.get('name'), used)
        row['resource_dir'] = name
        used.append(name)
        speakers[row['id']] = row
        for role, field in (('dataset', 'dataset_path'), ('models', 'models_path')):
            row[field] = speaker_path(root, row['id'], role, layout=2, descriptor=upgraded).relative_to(root).as_posix()
    exact, expected, roles = {}, {}, {}
    # Only explicitly registered, loadable project exports receive new names.
    for sid, speaker in speakers.items():
        index = speaker_path(root, sid, 'models') / 'index.json'
        value = documents.get(index.relative_to(root).as_posix(), {})
        for model in value.get('records', []):
            old = _internal(root, model.get('path'))
            if old is None:
                continue
            if (model.get('project_id') != identity or model.get('speaker_id') != sid
                    or not model.get('verified_loadable')
                    or model.get('kind') not in ('gpt_train', 'sovits_train')):
                diagnostics.append({'path': old, 'reason': '内部模型缺少已验证归属，未改名', 'blocking': True})
                continue
            kind = 'GPT' if model['kind'] == 'gpt_train' else 'SoVITS'
            extension = '.ckpt' if kind == 'GPT' else '.pth'
            label = speaker['resource_dir'] + ('' if model.get('final') else '_e' + str(model.get('epoch', 'unknown')))
            target = Path('模型') / speaker['resource_dir'] / '项目模型' / kind / model['gsv_version'] / ('r' + model['task_id'][:8]) / (label + extension)
            exact[old], expected[old], roles[old] = target, model.get('sha256'), 'trained_export'
    # Track bases are content-addressed; only known current clips have a stable
    # content-independent EDL cache address. Unreferenced old clips are retained.
    tracks = documents.get(project_record(root, 'audio_tracks.json').relative_to(root).as_posix(), {})
    from .compact_audio_storage import asset_path, clip_path
    for record in list(tracks.get('bases', {}).values()) + list(tracks.get('records', {}).values()):
        base = _internal(root, record.get('base_audio_path'))
        digest = record.get('base_sha256')
        if base and digest:
            exact[base] = asset_path(root, digest).relative_to(root)
            expected[base], roles[base] = digest, 'track_base'
        clip = _internal(root, record.get('audio_path'))
        if clip and clip != base and digest and record.get('edit_state'):
            exact[clip] = clip_path(root, digest, record['edit_state']).relative_to(root)
            expected[clip], roles[clip] = record.get('export_sha256') or record.get('sha256'), 'clip'
    export_path = project_record(root, 'audio_exports.json').relative_to(root).as_posix()
    exports = documents.get(export_path, {})
    land = documents.get(project_record(root, 'land_voicepack.json').relative_to(root).as_posix(), {})
    from .export_settings import ExportSettingsStore, compact_air_root, resolve_export_root, _land_export_route
    settings, _ = ExportSettingsStore(root).load()
    export_root = resolve_export_root(root, settings)
    for key, record in exports.get('records', {}).items():
        old = _internal(root, record.get('audio_path'))
        if old is None or record.get('status') != 'succeeded':
            continue
        if record.get('project_id') != identity or record.get('speaker_id') not in speakers:
            diagnostics.append({'path': old, 'reason': '正式成品登记的项目或说话人不一致', 'blocking': True})
            continue
        if config['category'] == 'air' and record.get('trigger_id'):
            # Legacy receipts may only carry the language in air:<code>:<slot>.
            language = record.get('language') or (key.split(':', 2)[1] if key.startswith('air:') else config['language'])
            target = compact_air_root(export_root, config, language) / 'all' / record['filename']
        elif config['category'] == 'land':
            slot = land.get('items', {}).get(record.get('land_slot_id') or record.get('item_id'))
            if not slot:
                diagnostics.append({'path': old, 'reason': '正式陆战成品无法匹配槽位，未猜分组', 'blocking': True})
                continue
            target = _land_export_route(export_root, land, slot, True) / record['filename']
        else:
            diagnostics.append({'path': old, 'reason': '未映射自由成品保留历史位置', 'blocking': False})
            continue
        try:
            target = target.relative_to(root)
        except ValueError:
            continue  # external export roots are never moved
        exact[old], expected[old], roles[old] = target, record.get('export_sha256'), 'registered_export'
    descriptor = project_descriptor_path(root).relative_to(root).as_posix()
    history = Path('项目内部/迁移记录') / migration_id
    destinations = {}
    source_names = {row['source'].casefold(): row for row in files}
    for old in exact:
        if old.casefold() not in source_names:
            diagnostics.append({'path': old, 'reason': '已登记基底、模型或成品缺失，不能重新处理补造', 'blocking': True})
    for row in files:
        old = row['source']
        path = Path(old)
        target, role = exact.get(old, path), roles.get(old, 'retained')
        if old == descriptor:
            target, role = history / 'original_project.json', 'descriptor_history'
        elif old == '项目说明.txt':
            target, role = history / 'original_项目说明.txt', 'description_history'
        elif old not in exact and len(path.parts) > 1 and path.parts[0] == '模型':
            speaker = speakers.get(path.parts[1])
            if speaker:
                target, role = Path('模型') / speaker['resource_dir'] / Path(*path.parts[2:]), 'speaker_resource'
        elif old not in exact and path.parts[0] == '语音':
            if '生成原音频' in path.parts:
                position = path.parts.index('生成原音频')
                sid = path.parts[position - 1] if position else ''
                task = path.parts[position + 1] if len(path.parts) > position + 2 else ''
                if sid not in speakers or not re.fullmatch(r'[A-Za-z0-9_-]+', task):
                    diagnostics.append({'path': old, 'reason': '旧生成来源缺少明确说话人或任务身份', 'blocking': True})
                else:
                    label = sid + '__' + task + '__' + object_hash(old)[:10] + '_' + path.name
                    kind = 'raw' if path.suffix.lower() == '.wav' else 'source_records'
                    target = Path('项目内部/缓存/audio_processing/cache') / kind / label
                    role = 'generated_archive' if kind == 'raw' else 'source_metadata'
            else:
                # Keep every historical non-current voice file, but no longer
                # expose per-generation/base folders among editable assets.
                target = Path('项目内部/缓存/audio_processing/cache/archive') / (object_hash(old)[:16] + '_' + path.name)
                role = 'audio_archive'
        # Stale/unregistered exports are retained away from the new official
        # roots, never silently adopted as complete current game output.
        elif old not in exact and export_root != root and root in export_root.parents and export_root in (root / path).parents:
            target, role = history / '保留原路径' / path, 'unregistered_export'
        row.update(destination=target.as_posix(), role=role)
        if old in expected:
            if not expected[old]:
                diagnostics.append({'path': old, 'reason': '登记资源没有SHA，不能证明改名等价', 'blocking': True})
            row['expected_sha256'] = expected[old]
        folded = row['destination'].casefold()
        previous = destinations.get(folded)
        if previous and (not row.get('expected_sha256') or row.get('expected_sha256') != previous.get('expected_sha256')):
            diagnostics.append({'path': old, 'reason': '精简目标冲突：' + previous['source'], 'blocking': True})
        destinations[folded] = row
    # In-place aliases cannot share a spelling with a different old resource.
    for row in files:
        other = source_names.get(row['destination'].casefold())
        if other is not None and other['source'] != row['source'] and other['destination'] != row['destination']:
            diagnostics.append({'path': row['source'], 'reason': '新地址与另一历史别名冲突，不能安全原位迁移', 'blocking': True})
    references = []
    for name, document in documents.items():
        if isinstance(document, dict) and document.get('status') in ACTIVE:
            diagnostics.append({'path': name, 'reason': '仍有活动任务，不能迁移', 'blocking': True})
        for field, value in _references(document):
            if not Path(value).is_absolute():
                continue
            try:
                relative = _internal(root, value)
            except ValueError as exc:
                diagnostics.append({'path': name, 'reason': '旧引用无法安全解析：' + str(exc), 'blocking': True})
                continue
            exists = (root / relative).exists() if relative is not None else Path(value).exists()
            references.append({'record': name, 'field': '/'.join(field), 'value': value,
                'kind': 'internal' if relative is not None else 'external', 'relative': relative, 'exists': exists})
            if relative is not None and not exists:
                historical = Path(name).name in ('request.json', 'state.json', 'measurement.json', 'metadata.json') or 'measurement' in field
                diagnostics.append({'path': relative, 'reason': '历史缺失保持缺失' if historical else '当前内部引用缺失，不能自动补造', 'blocking': not historical})
    total = sum(row['size'] for row in files)
    free = shutil.disk_usage(root.parent).free
    if free < total + 16 * 1024 * 1024:
        diagnostics.append({'path': str(stage), 'reason': '目标卷暂存空间不足', 'blocking': True})
    previous = relocation_proof(root)
    plan = {'schema_version': 1, 'kind': 'compact-v1', 'migration_id': migration_id,
        'created_at': utc_now(), 'source': str(root), 'destination': str(root), 'backup': str(backup),
        'stage_path': str(stage), 'project_id': identity, 'descriptor': upgraded,
        'source_descriptor_path': descriptor, 'source_descriptor_sha256': file_hash(project_descriptor_path(root)),
        'previous_proof': previous, 'files': files, 'references': references, 'diagnostics': diagnostics,
        'file_count': len(files), 'total_bytes': total, 'free_bytes': free, 'status': 'planned'}
    plan['plan_sha256'] = object_hash(plan)
    if progress:
        progress({'stage': 'planned', 'files': len(files), 'bytes': total})
    return plan


def _verify(plan):
    value = copy.deepcopy(plan)
    digest = value.pop('plan_sha256', None)
    if not digest or digest != object_hash(value) or plan.get('kind') != 'compact-v1':
        raise MigrationError('精简迁移清单已改变。')
    blockers = [row['reason'] for row in plan['diagnostics'] if row.get('blocking')]
    if blockers:
        raise MigrationError('迁移预检未通过：' + '; '.join(blockers))
    if not re.fullmatch('[a-f0-9]{32}', plan['migration_id']):
        raise MigrationError('迁移标识无效。')
    root, stage, backup = (_plain_address(plan[key]).resolve() for key in ('source', 'stage_path', 'backup'))
    expected_stage = root.parent / ('.vocalis-compact-' + plan['migration_id'])
    expected_backup = root.with_name(root.name + '_迁移备份_' + plan['migration_id'][:8])
    if stage != expected_stage or backup != expected_backup or backup.exists():
        raise MigrationError('暂存或备份地址冲突。')
    if file_hash(project_descriptor_path(root)) != plan['source_descriptor_sha256']:
        raise MigrationError('项目描述已改变，请重新核查清单。')
    for row in plan['files']:
        for field in ('source', 'destination'):
            value = Path(row[field])
            if value.is_absolute() or '..' in value.parts:
                raise MigrationError('迁移清单越界。')
    return root, stage, backup


def _inventory_unchanged(root, plan):
    actual = {}
    for path, kind in _walk(root):
        if kind != 'file':
            raise MigrationError('原项目新增链接或特殊文件。')
        actual[path.relative_to(root).as_posix()] = _stat(path)
    expected = {row['source']: {key: row[key] for key in ('size', 'mtime_ns')} for row in plan['files']}
    if actual != expected:
        raise MigrationError('原项目文件集合或修订在核查后改变，未发布。')


def _compose_proof(plan, verified):
    files = {row['source']: dict(verified[row['source']], role=row['role']) for row in plan['files']}
    proof = {'schema_version': 1, 'kind': 'compact-v1', 'in_place': True,
        'migration_id': plan['migration_id'], 'project_id': plan['project_id'],
        'source_root': plan['source'], 'destination_root': plan['destination'],
        'files': files, 'directories': {'.': '.'}, 'missing_archive_inputs': {},
        'compact_files': {key: row for key, row in files.items() if row['role'] in (
            'track_base', 'clip', 'generated_archive', 'source_metadata')}}
    # Preserve exact directory roles. Do not infer a parent across split model
    # exports, audio pools, or the three radio categories.
    candidates = {}
    for old, row in files.items():
        left, right = Path(old), Path(row['destination'])
        while left.name == right.name and left.name:
            left, right = left.parent, right.parent
            candidates.setdefault(left.as_posix(), set()).add(right.as_posix())
    proof['directories'].update({key: next(iter(values)) for key, values in candidates.items() if key != '.' and len(values) == 1})
    for row in plan['references']:
        if row['kind'] == 'internal' and not row['exists']:
            proof['missing_archive_inputs'][row['relative']] = row['relative']
    previous = plan.get('previous_proof')
    if previous:
        origins = [previous] + previous.get('origins', [])
        composed = []
        for origin in origins:
            new = {'source_root': origin['source_root'], 'files': {}, 'directories': {'.': '.'}, 'missing_archive_inputs': {}}
            for old, entry in origin.get('files', {}).items():
                destination = entry['destination']
                current = files.get(destination)
                if current is None:
                    # A previously migrated cache/history file may have been
                    # deliberately removed later. Preserve missingness, never
                    # claim those absent bytes passed this copy validation.
                    new['missing_archive_inputs'][old] = destination
                else:
                    new['files'][old] = {**entry, 'destination': current['destination']}
                    if current['sha256'] != entry['sha256']:
                        # Mutable authority records can evolve after the first
                        # migration. Keep the historical SHA unchanged: callers
                        # asking for those exact old bytes must still fail.
                        new['files'][old]['changed_since_origin'] = True
            for old, destination in origin.get('directories', {}).items():
                if destination in proof['directories']:
                    new['directories'][old] = proof['directories'][destination]
            for old, destination in origin.get('missing_archive_inputs', {}).items():
                new['missing_archive_inputs'][old] = files.get(destination, {}).get('destination', destination)
            composed.append(new)
        proof['origins'] = composed
    return proof


def _trial(root, plan, verified):
    """Read-only lineage/structure trial using independently verified bytes.

    No second all-file hash scan: publication checks identity/stat snapshots;
    heavy assets already passed source-stream SHA and independent target SHA.
    """
    from .project_relocation import resolve_project_path
    checks = []
    with trial_read_scope(root):
        config = read_project_descriptor(root)
        ProjectPaths(root, config)
        if project_identity(root, config) != plan['project_id']:
            raise MigrationError('试开项目身份不一致。')
        if config['category'] == 'air' and project_record(root, 'air_voicepack.json').exists():
            from .air_voicepack import load_air_store
            load_air_store(root)
            checks.append('air_lyrics')
        if config['category'] == 'land' and project_record(root, 'land_voicepack.json').exists():
            from .land_voicepack import load_land_store
            load_land_store(root)
            checks.append('land_slots')
        for speaker in config['speakers']:
            for role in ('dataset', 'models', 'reference'):
                if not speaker_path(root, speaker['id'], role).is_dir():
                    raise MigrationError('试开缺少已准备的说话人资源目录。')
            sid = speaker['id']
            reference_index = speaker_path(root, sid, 'reference') / 'index.json'
            if reference_index.exists():
                from .reference_cards import ReferenceCardStore
                cards = ReferenceCardStore(root, plan['project_id'], sid)
                for card in cards.load()['cards']:
                    if not cards.resolve_audio(card, verify_hash=False).is_file():
                        raise MigrationError('试开参考卡片音频缺失。')
                checks.append('reference_cards:' + sid)
            index = speaker_path(root, sid, 'models') / 'index.json'
            if index.exists():
                from .inference import model_records, list_pairs
                model_records(root, sid)
                list_pairs(root, sid)
                checks.append('model_index_pairs:' + sid)
            from .project_relocation import task_record_view
            for task in speaker_path(root, sid, 'tasks').glob('*/state.json'):
                state = task_record_view(root, read_json(task))
                request = state['request']
                if request.get('project_id') != plan['project_id'] or request.get('speaker_id') != sid:
                    raise MigrationError('试开任务归属不一致。')
            checks.append('task_history:' + sid)
        track_index = project_record(root, 'audio_tracks.json')
        if track_index.exists():
            from .audio_tracks import read_track_records
            read_track_records(root)
            checks.append('track_views')
        for row in plan['files']:
            if row['role'] in ('track_base', 'clip', 'trained_export', 'registered_export'):
                path = resolve_project_path(root, str(Path(plan['source']) / row['source']))
                if path != (root / row['destination']).resolve() or not path.is_file():
                    raise MigrationError('试开资源路径关联失败：' + row['source'])
                if row.get('expected_sha256') != verified[row['source']]['sha256']:
                    raise MigrationError('试开资源内容证明不匹配：' + row['source'])
        checks.append('registered_resource_addresses')
    return {'ok': True, 'checks': checks, 'no_dsp': True, 'verified_copy_files': len(verified)}


def execute_compact_migration(plan, *, cancelled=None, progress=None, resume=False):
    """Copy/verify, trial, retain whole-root backup, then replace the same root."""
    from .project_access import migration_barrier
    root, stage, backup = _verify(plan)
    if stage.exists() and (_linked(stage) or not (stage / MARKER).is_file()):
        raise MigrationError('暂存目录已存在且非本次迁移。')
    stage.mkdir(exist_ok=True)
    journal_path = stage / MARKER
    if journal_path.exists() and read_json(journal_path).get('plan_sha256') != plan['plan_sha256']:
        raise MigrationError('恢复清单不一致。')
    target_root = stage / 'files'
    _plain_address(target_root)
    target_root.mkdir(exist_ok=True)
    journal = {'schema_version': 1, 'kind': 'compact-v1', 'migration_id': plan['migration_id'],
        'source': str(root), 'destination': str(root), 'backup': str(backup),
        'plan_sha256': plan['plan_sha256'], 'status': 'copying', 'verified': {},
        'resume_policy': 'single_safe_recopy_no_trust_in_residual_journal'}
    _save_journal(journal_path, journal)
    _save_journal(stage / 'plan.json', plan)
    published = False
    targets = {}
    trial = None
    try:
        with migration_barrier(root, plan['migration_id'], resume=resume) as barrier:
            _inventory_unchanged(root, plan)
            target_identities = {}
            for index, row in enumerate(plan['files']):
                _cancel(cancelled)
                source = contained_path(root, root / row['source'])
                _plain_address(target_root / row['destination'])
                target = contained_path(target_root, target_root / row['destination'])
                _plain_address(target.parent)
                if _linked(source) or _stat(source) != {key: row[key] for key in ('size', 'mtime_ns')}:
                    raise MigrationError('复制源改变：' + row['source'])
                target.parent.mkdir(parents=True, exist_ok=True)
                part = target.with_name('.' + target.name + '.compact-part')
                if part.exists() or part.is_symlink():
                    if part.is_dir() and not part.is_symlink():
                        raise MigrationError('受控临时文件位置被目录占用。')
                    # Remove only this generated temporary directory entry;
                    # do not write through a residual hard/symbolic link.
                    part.unlink()
                digest = hashlib.sha256()
                with source.open('rb') as reader, part.open('xb') as writer:
                    for chunk in iter(lambda: reader.read(1024 * 1024), b''):
                        _cancel(cancelled)
                        digest.update(chunk)
                        writer.write(chunk)
                    writer.flush()
                    os.fsync(writer.fileno())
                sha = digest.hexdigest()
                previous = targets.get(row['destination'])
                if previous:
                    if previous['sha256'] != sha or previous['size'] != row['size']:
                        raise MigrationError('去重资源的真实内容不同，未合并。')
                    part.unlink()
                else:
                    if file_hash(part) != sha:
                        raise MigrationError('独立目标读取校验失败：' + row['source'])
                    os.replace(part, target)
                    shutil.copystat(source, target)
                    target_identities[row['destination']] = _identity(target)
                if row.get('expected_sha256') and row['expected_sha256'] != sha:
                    raise MigrationError('资源与已有登记SHA不同：' + row['source'])
                if _stat(source) != {key: row[key] for key in ('size', 'mtime_ns')}:
                    raise MigrationError('复制期间源文件改变：' + row['source'])
                checked = {'destination': row['destination'], 'sha256': sha, 'size': row['size']}
                journal['verified'][row['source']] = checked
                targets[row['destination']] = checked
                if progress:
                    progress({'stage': 'copying', 'completed': index + 1, 'total': len(plan['files']), 'path': row['source']})
            _inventory_unchanged(root, plan)
            proof = _compose_proof(plan, journal['verified'])
            config = copy.deepcopy(plan['descriptor'])
            relative = Path('项目内部/迁移记录') / plan['migration_id'] / 'relocation.json'
            for generated in ('info/project.json', '项目说明.txt', relative.as_posix()):
                _plain_address(target_root / generated)
            # These two exact generated records are migration-owned writes;
            # normal project writers must reject this unpublished files/ tree.
            from .storage import _write_json_unlocked
            _write_json_unlocked(target_root / relative, proof)
            config['relocation_proof'], config['relocation_proof_sha256'] = relative.as_posix(), file_hash(target_root / relative)
            _write_json_unlocked(target_root / 'info/project.json', config)
            from .export_settings import ExportSettingsStore, resolve_export_root
            with trial_read_scope(target_root):
                saved_settings, _ = ExportSettingsStore(target_root).load()
                output_root = resolve_export_root(target_root, saved_settings)
            if target_root.resolve() in output_root.parents:
                for name in (('all', 'betty', 'rita', 'xiao906') if config['category'] == 'air'
                             else ('crew', 'radio')):
                    (output_root / name).mkdir(parents=True, exist_ok=True)
            for speaker in config['speakers']:
                for role in ('dataset', 'models', 'reference'):
                    speaker_path(target_root, speaker['id'], role).mkdir(parents=True, exist_ok=True)
            from .project_layout_description import project_readme
            (target_root / '项目说明.txt').write_text(project_readme(config), encoding='utf-8')
            for generated in ('info/project.json', '项目说明.txt', relative.as_posix()):
                target_identities[generated] = _identity(target_root / generated)
            journal['status'] = 'validating'
            _save_journal(journal_path, journal)
            trial = _trial(target_root, plan, journal['verified'])
            _save_journal(stage / 'validation.json', trial)
            _cancel(cancelled)
            _inventory_unchanged(root, plan)
            # A cancelled attempt's residual journal is never trusted. Every
            # planned source was recopied above; no unplanned staged file may
            # become a published asset just because it was already present.
            allowed = {row['destination'] for row in plan['files']} | {
                'info/project.json', '项目说明.txt', relative.as_posix()}
            staged = set()
            for path, kind in _walk(target_root):
                if kind != 'file':
                    raise MigrationError('暂存目录包含链接或特殊文件，未发布。')
                staged.add(path.relative_to(target_root).as_posix())
            if staged != allowed:
                raise MigrationError('暂存文件集合与本次已验证清单不一致，未发布。')
            for relative_path, identity in target_identities.items():
                if _identity(target_root / relative_path) != identity:
                    raise MigrationError('独立校验后暂存资源被改变，未发布：' + relative_path)
            # Persistent barrier survives releasing the OS lease. Windows
            # requires the lease handle closed before renaming the directory.
            barrier.update(state='relocated', destination=str(root), journal=str(journal_path))
            journal.update(status='ready_to_publish', trial=trial)
            _save_journal(journal_path, journal)
        _cancel(cancelled)
        if backup.exists():
            raise MigrationError('备份地址被占用，未覆盖。')
        os.rename(root, backup)
        try:
            os.rename(target_root, root)
            published = True
        except BaseException:
            os.rename(backup, root)
            raise
        from .storage import _write_json_unlocked
        _write_json_unlocked(root / '.vocalis-access.json', {'state': 'writable', 'last_migration_id': plan['migration_id']})
        journal.update(status='published_index_pending', published_at=utc_now())
        journal['published_baseline'] = {path.relative_to(root).as_posix(): list(_identity(path))
            for path, kind in _walk(root) if kind == 'file'}
        _save_journal(journal_path, journal)
        if progress:
            progress({'stage': 'completed', 'completed': len(plan['files']), 'total': len(plan['files']), 'path': str(root)})
        return {'project_id': plan['project_id'], 'source': str(root), 'destination': str(root),
            'backup': str(backup), 'migration_id': plan['migration_id'], 'journal': str(journal_path), 'trial': trial,
            'status': journal['status'], 'unique_copied_bytes': sum(row['size'] for row in targets.values()),
            'source_bytes': plan['total_bytes']}
    except BaseException as exc:
        if published:
            # Publication already succeeded. A receipt/index write failure is
            # recoverable bookkeeping, never a claim that old data is active.
            journal.update(status='published_index_pending', warning=str(exc))
            try:
                _save_journal(journal_path, journal)
            except OSError:
                pass
            return {'project_id': plan['project_id'], 'source': str(root), 'destination': str(root),
                'backup': str(backup), 'migration_id': plan['migration_id'], 'journal': str(journal_path),
                'trial': trial, 'status': 'published_index_pending', 'warning': str(exc)}
        journal.update(status='cancelled' if isinstance(exc, MigrationCancelled) else 'failed', error=str(exc))
        try:
            _save_journal(journal_path, journal)
        except OSError:
            pass
        if root.is_dir() and not backup.exists():
            from .storage import _write_json_unlocked
            _write_json_unlocked(root / '.vocalis-access.json', {'state': 'writable', 'last_migration_id': plan['migration_id']})
        raise


def recover_compact_migration(journal_path):
    """Recover only a proven published identity; never trust a partial stage."""
    path = Path(journal_path).resolve()
    journal = read_json(path)
    if journal.get('kind') != 'compact-v1' or journal.get('status') not in ('ready_to_publish', 'published_index_pending', 'completed'):
        raise MigrationError('精简迁移尚未确认发布；保留源或完整备份，请用原清单安全恢复。')
    root, backup = Path(journal['destination']), Path(journal['backup'])
    if not root.exists() and backup.is_dir() and journal.get('status') == 'ready_to_publish':
        # Interrupted between the two renames: restore the complete old root,
        # leave the verified stage untouched, then require an explicit retry.
        plan = read_json(path.parent / 'plan.json')
        frozen = copy.deepcopy(plan)
        digest = frozen.pop('plan_sha256', None)
        if (digest != object_hash(frozen) or digest != journal.get('plan_sha256')
                or str(backup) != plan.get('backup') or str(root) != plan.get('source')
                or file_hash(project_descriptor_path(backup)) != plan.get('source_descriptor_sha256')):
            raise MigrationError('中断恢复的原项目备份证明不一致。')
        _plain_address(root)
        _plain_address(backup)
        os.rename(backup, root)
        from .storage import _write_json_unlocked
        _write_json_unlocked(root / '.vocalis-access.json', {'state': 'writable',
            'restored_from_interruption': journal['migration_id']})
        journal.update(status='restored_original_pending_retry', recovered_at=utc_now())
        _save_journal(path, journal)
        return {'source': str(root), 'destination': str(root), 'project_id': plan['project_id'],
            'migration_id': journal['migration_id'], 'journal': str(path), 'rollback': True,
            'recovered_original': True, 'status': journal['status']}
    config = read_project_descriptor(root)
    proof = relocation_proof(root)
    if (not backup.is_dir() or not proof or proof.get('migration_id') != journal['migration_id']
            or config['project_id'] != read_project_descriptor(backup)['project_id']):
        raise MigrationError('精简发布或备份身份不匹配，未更新索引。')
    return {'source': str(root), 'destination': str(root), 'backup': str(backup),
        'project_id': config['project_id'], 'migration_id': journal['migration_id'],
        'journal': str(path), 'status': journal['status'], 'kind': 'compact-v1'}


def compact_rollback_difference(journal_path):
    journal = read_json(journal_path)
    root = Path(journal['destination'])
    actual = {path.relative_to(root).as_posix(): list(_identity(path)) for path, kind in _walk(root) if kind == 'file'}
    before = journal.get('published_baseline', {})
    return {'added': sorted(set(actual) - set(before)), 'missing': sorted(set(before) - set(actual)),
        'changed': sorted(key for key in set(actual) & set(before) if actual[key] != before[key])}


def restore_compact_backup(journal_path, *, acknowledged_new_data=False, cancelled=None):
    """Swap back only after review; retain the entire newer project separately."""
    from .project_access import migration_barrier
    from .storage import _write_json_unlocked
    result = recover_compact_migration(journal_path)
    root, backup = Path(result['destination']), Path(result['backup'])
    retained = root.with_name(root.name + '_迁移后保留_' + result['migration_id'][:8])
    if retained.exists():
        raise MigrationError('迁移后保留目录已存在，未覆盖。')
    with migration_barrier(root, result['migration_id'] + '-rollback') as barrier:
        _cancel(cancelled)
        # 差异必须在拿到迁移屏障之后计算：恢复检查与屏障之间若有别的写入者
        # 新增文件，屏障前算出的快照会漏掉它们，回滚就会在未确认的情况下
        # 丢弃迁移后的成果。屏障内的身份快照与随后的目录改名为同一临界区。
        difference = compact_rollback_difference(journal_path)
        if any(difference.values()) and not acknowledged_new_data:
            raise MigrationError('迁移后有新增或变化；先核对差异，再明确保留这些成果后恢复。')
        barrier.update(state='relocated', destination=str(retained), journal=str(journal_path))
    os.rename(root, retained)
    try:
        os.rename(backup, root)
    except BaseException:
        os.rename(retained, root)
        _write_json_unlocked(root / '.vocalis-access.json', {'state': 'writable'})
        raise
    _write_json_unlocked(root / '.vocalis-access.json', {'state': 'writable', 'restored_from': str(retained)})
    journal = read_json(journal_path)
    journal.update(rollback_at=utc_now(), rollback_retained=str(retained), rollback_difference=difference)
    _save_journal(Path(journal_path), journal)
    return {**result, 'difference': difference, 'retained': str(retained)}


restore_compact_original = restore_compact_backup
