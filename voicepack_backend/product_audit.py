"""Bounded product alignment audit; never a loudness or listening verdict.

The caller supplies the existing authoritative route map and bounded WAV-header
reader. No synthesis, PCM decoding, hashing, adoption or project mutation occurs.
"""
from __future__ import annotations

import os
import re
import stat
import time
from collections import defaultdict
from pathlib import Path

from .export_settings import resolve_export_root
from .product_context import supports_finished_pcm
from .project_paths import AIR_LANGUAGES
from .storage import object_hash, read_json
from .ui_i18n import tr

AUDIT_ENTRY_LIMIT = 50000
_EXPORT_MANIFEST = re.compile(r'manifest_([0-9a-f]{32})\.json')
# Delivery receipts include the complete edit state and history for every
# published clip. A 312-slot export already exceeded 4 MiB. Keep a bounded
# allowance for deeper histories without changing limits on other documents.
_EXPORT_MANIFEST_BYTES = 64 * 1024 * 1024


class AuditScopeError(RuntimeError):
    """Abort the whole inventory, rather than turning a scope limit into I/O."""


def _fingerprint(path):
    value = path.lstat()
    if stat.S_ISLNK(value.st_mode) or getattr(value, 'st_file_attributes', 0) & 0x400:
        raise ValueError(tr('目标是链接或重解析点；未跟随读取。'))
    if not stat.S_ISREG(value.st_mode):
        raise ValueError(tr('目标不是普通文件。'))
    return (value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns)


def _check_ancestors(path):
    for parent in (path,) + tuple(path.parents):
        try:
            value = parent.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(value.st_mode) or getattr(value, 'st_file_attributes', 0) & 0x400:
            raise ValueError(tr('成品目录不支持链接或重解析点：{path}', path=str(parent)))


def _is_export_manifest(path, export_id, project_id, cached, headers):
    key = os.path.normcase(str(path))
    try:
        fingerprint = _fingerprint(path)
        saved = cached.get(key, {})
        if saved.get('manifest_project') == project_id and tuple(saved.get('fingerprint', ())) == fingerprint:
            headers[key] = saved
            return saved['export_manifest']
        document = read_json(path, limit=_EXPORT_MANIFEST_BYTES)
        if _fingerprint(path) != fingerprint:
            return False  # Replaced while reading. Never cache mismatched bytes.
    except (OSError, ValueError, RecursionError):
        return False
    owned = (isinstance(document, dict) and document.get('schema_version') == 2
             and document.get('export_id') == export_id and document.get('project_id') == project_id)
    headers[key] = dict(fingerprint=fingerprint, manifest_project=project_id, export_manifest=owned)
    return owned


def _inventory(root, cancelled, *, air_source=None, kill_names=(), bank_dir=None, selected_directories=None,
               other_air_dirs=(),
               export_dirs=()):
    """One local export tree only. Internal publication/backup trees stay private."""
    files, errors, directories = [], [], []
    pending = [root] if selected_directories is None else sorted(selected_directories)
    observed_entries = 0
    while pending:
        if cancelled():
            raise InterruptedError(tr('成品核对已取消。'))
        directory = pending.pop()
        try:
            _check_ancestors(directory)
            with os.scandir(directory) as listing:
                directories.append(str(directory))
                for entry in listing:
                    if cancelled():
                        raise InterruptedError(tr('成品核对已取消。'))
                    observed_entries += 1
                    if observed_entries > AUDIT_ENTRY_LIMIT:
                        raise AuditScopeError(tr('导出目录超出有限核对范围，请选择专用成品目录。'))
                    if (entry.name in {'.distribution-backups', '.export-locks', '.vocalis-export-locks'}
                            or entry.name.startswith('.vocalis-distribution-')):
                        continue
                    path = Path(entry.path)
                    if directory == air_source and entry.name.casefold() in kill_names:
                        # The optional instrument's reader checks this exact leaf, including
                        # collisions, directories and links, without following the entry.
                        files.append(path)
                        continue
                    try:
                        value = entry.stat(follow_symlinks=False)
                        if stat.S_ISLNK(value.st_mode) or getattr(value, 'st_file_attributes', 0) & 0x400:
                            errors.append({'status': 'conflict', 'current_path': str(path),
                                           'message': 'linked_entry'})
                        elif stat.S_ISDIR(value.st_mode):
                            if (selected_directories is None and path != bank_dir and path not in other_air_dirs
                                    and not (entry.name == '.backups' and directory in export_dirs)):
                                pending.append(path)
                        elif stat.S_ISREG(value.st_mode):
                            files.append(path)
                        else:
                            errors.append({'status': 'conflict', 'current_path': str(path),
                                           'message': 'not_regular'})
                    except OSError as exc:
                        errors.append({'status': 'unreadable', 'current_path': str(path), 'message': str(exc)})
        except InterruptedError:
            raise
        except FileNotFoundError:
            if directory != root and selected_directories is None:
                errors.append({'status': 'unstable', 'current_path': str(directory), 'message': 'directory_changed'})
        except (OSError, ValueError) as exc:
            errors.append({'status': 'unreadable', 'current_path': str(directory), 'message': str(exc)})
    return files, errors, directories


def audit_products(project, settings, rows, config, paths, header_reader, *, previous=None,
                   cancelled=None, stable_seconds=.06):
    """Audit saved full project scope using exact routes, with fingerprint reuse.

    Missing files never count. A misplaced identical basename is diagnostic only;
    ambiguous land/role basenames retain every exact candidate destination.
    """
    cancelled = cancelled or (lambda: False)
    original_root = Path(settings['export_root'])
    _check_ancestors(original_root if original_root.is_absolute() else Path(project) / original_root)
    root = resolve_export_root(project, settings)
    if root == Path(root.anchor):
        raise ValueError(tr('不扫描盘符根目录，请选择专用成品目录。'))
    _check_ancestors(root)
    previous = previous or {}
    cache = previous.get('_headers', {})
    headers, items, by_name, expected = {}, [], defaultdict(list), {}
    changed_files = []
    for row in rows:
        identity = row['item_id']
        path = Path(paths[identity])
        key = os.path.normcase(str(path))
        if key in expected:
            raise ValueError(tr('多个权威槽位指向同一目标，未猜测映射：{path}', path=str(path)))
        expected[key] = (row, path)
        by_name[path.name.casefold()].append(str(path))
    known = set(expected)
    air_source, kill_names, kill_candidates = None, (), []
    if config.get('category') == 'air':
        from .air_distribution_rules import build_distribution_sets, confirmed_air_scope
        from .export_settings import export_directory
        from .fmod_air_kill import PRODUCT_NAMES, inspect_candidates
        air_source = export_directory(project, config, settings, language=config['language'], air=True)
        kill_names = PRODUCT_NAMES
        air_scope = confirmed_air_scope(config.get('_air_targets'))
        sets = build_distribution_sets(rows, scope=air_scope)
        # Role copies belong to the allocation, never to input slots.
        for role, targets in sets.items():
            if role != 'all':
                known.update(os.path.normcase(str(air_source.parent / role / target['filename']))
                             for target in targets)
        # Legacy layouts store the inputs in the language directory itself.
        scope = air_source.parent if air_source.name == 'all' else air_source
        export_dirs = {air_source}
        # Only the compact primary language owns root/all. Its siblings
        # have separate audits and watches, even for identical filenames.
        siblings = {root / lang for lang in AIR_LANGUAGES if lang != config['language']} if scope == root else ()
        inventory, errors, directories = _inventory(scope, cancelled, air_source=air_source, export_dirs=export_dirs,
                                                   kill_names=kill_names, bank_dir=root / 'Bank', other_air_dirs=siblings)
        directories = sorted({*directories, str(root), str(air_source)})
    else:
        if config.get('category') == 'land':
            known.update(os.path.normcase(str(path)) for path in getattr(paths, 'alternate_paths', ()))
        from .land_display_groups import production_groups
        scope = (getattr(paths, 'directories', None) if config.get('category') == 'land'
                 and len(production_groups(config)) == 1 else None)
        export_dirs = {path.parent for _, path in expected.values()}
        inventory, errors, directories = _inventory(root, cancelled, bank_dir=root / 'Bank', export_dirs=export_dirs,
                                                    selected_directories=scope)
    actual_paths = defaultdict(list)
    misplaced = defaultdict(list)
    warnings = []
    for path in inventory:
        if path.parent == air_source and path.name.casefold() in kill_names:
            kill_candidates.append(path)
            continue
        if path.parent in export_dirs:
            manifest = _EXPORT_MANIFEST.fullmatch(path.name)
            if manifest and _is_export_manifest(path, manifest[1], config['project_id'], cache, headers):
                continue
        key = os.path.normcase(str(path))
        if key in known:
            actual_paths[key].append(path)
            continue
        destinations = by_name.get(path.name.casefold(), [])
        entry = {'status': 'misplaced' if destinations else 'extra', 'trigger': path.name,
                 'expected_path': '\n'.join(destinations), 'expected_paths': destinations,
                 'current_path': str(path), 'message': 'wrong_route' if destinations else 'extra_file',
                 'section': '', 'category': '', 'warning': not bool(destinations)}
        warnings.append(entry)
        if destinations:
            for destination in destinations:
                misplaced[os.path.normcase(destination)].append(str(path))
    for key, (row, path) in expected.items():
        if cancelled():
            raise InterruptedError(tr('成品核对已取消。'))
        section, category = '', ''
        if config.get('category') == 'land':
            from .land_display_groups import display_section, display_category
            section, category = display_section(row), display_category(row)
            if category.startswith('crew:'):
                category = category.split(':', 1)[1]
        item = {'item_id': row['item_id'], 'trigger': row.get('trigger_id') or row.get('stem') or path.stem,
                'filename': path.name, 'expected_path': str(path), 'current_path': str(path),
                'section': section, 'category': category, 'status': 'ready', 'message': 'aligned'}
        matches = actual_paths.get(key, ())
        if len(matches) > 1:
            item.update(status='conflict', current_path='\n'.join(sorted(map(str, matches))),
                        message=tr('目标存在大小写不一致的文件名冲突：') + str(path))
            items.append(item)
            continue
        actual = matches[0] if matches else path
        item['current_path'] = str(actual)
        try:
            _check_ancestors(actual.parent)
            fingerprint = _fingerprint(actual)
            if fingerprint[2] == 0:
                item.update(status='empty', message='empty_file')
                items.append(item)
                continue
            saved = cache.get(key, {})
            if tuple(saved.get('fingerprint', ())) == fingerprint:
                info = saved['info']
            else:
                info = header_reader(actual, details=True)
                if tuple(info['fingerprint']) != fingerprint:
                    raise BlockingIOError(tr('文件或目录在核对期间改变，请重新核对。'))
                changed_files.append((actual, fingerprint, item))
            headers[key] = {'fingerprint': fingerprint, 'info': info}
            item['fingerprint'] = fingerprint
            item['specification'] = {name: info[name] for name in ('codec', 'channels', 'sample_rate', 'bits', 'frames')}
            if not supports_finished_pcm(info):
                item.update(status='unsupported', message='pcm16_required')
        except FileNotFoundError:
            item.update(status='misplaced' if misplaced.get(key) else 'missing',
                        current_path='\n'.join(misplaced.get(key, [])),
                        message='wrong_route' if misplaced.get(key) else 'missing_file')
        except BlockingIOError as exc:
            item.update(status='unstable', message=str(exc))
        except OSError as exc:
            item.update(status='unreadable', message=str(exc))
        except (ValueError, KeyError, TypeError) as exc:
            item.update(status='invalid', message=str(exc))
        items.append(item)
    # One bounded stability window for the whole snapshot, not one delay per
    # slot. The existing monitor then updates only filesystem-event changes.
    if changed_files and stable_seconds:
        time.sleep(stable_seconds)
    for path, fingerprint, item in changed_files:
        if cancelled():
            raise InterruptedError(tr('成品核对已取消。'))
        try:
            if _fingerprint(path) != fingerprint:
                item.update(status='unstable', message='directory_changed')
                headers.pop(os.path.normcase(str(path)), None)
        except FileNotFoundError:
            item.update(status='missing', current_path='', message='missing_file')
        except (OSError, ValueError) as exc:
            item.update(status='unreadable', message=str(exc))
    for entry in errors:
        entry.setdefault('trigger', Path(entry['current_path']).name)
        entry.setdefault('expected_path', '')
        entry.setdefault('section', '')
        entry.setdefault('category', '')
    kill_sources, kill_issues = inspect_candidates(kill_candidates) if air_source is not None else ([], [])
    issues = [item for item in items if item['status'] != 'ready'] + warnings + errors + kill_issues
    ready = sum(item['status'] == 'ready' for item in items)
    groups = {}
    for item in items:
        key = (item['section'], item['category'])
        group = groups.setdefault(key, {'section': key[0], 'category': key[1], 'total': 0, 'ready': 0})
        group['total'] += 1
        group['ready'] += item['status'] == 'ready'
    result = {'root': str(root), 'project_id': config['project_id'], 'language': config.get('language'),
              'total': len(items), 'ready': ready, 'items': items, 'issues': issues, 'errors': errors,
              'groups': list(groups.values()), 'alignment_ok': bool(items) and ready == len(items)
                  and not errors and (air_source is not None
                      or not any(entry['status'] == 'misplaced' for entry in warnings)),
              'quality_verified': False, 'scope': 'saved_project_slots', '_headers': headers,
              'watch_paths': directories}
    signature = {'project_id': result['project_id'], 'language': result['language'],
        'root': str(root), 'items': [{key: value for key, value in item.items() if key != 'message'} for item in items],
        'issues': warnings + errors}
    if air_source is not None:
        if air_scope is not None:
            signature['air_targets'] = air_scope
        result['kill_count'] = len(kill_sources)
        result['_kill_sources'] = kill_sources
        if kill_issues:
            result['kill_error'] = '\n'.join(row['current_path'] + '：' + row['message'] for row in kill_issues)
        signature['kill_sources'] = kill_sources
        signature['issues'] = warnings + errors + kill_issues
    result['signature'] = object_hash(signature)
    return result
