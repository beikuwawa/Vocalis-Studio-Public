"""Packaging operations executed by the existing application audio job pool.

This module is a neutral job adapter: it imports no QtWidgets and no completion
UI. General settings come from the host-provided directory when given
(Widgets keeps the application default); product context comes from the
neutral product_context helpers.
"""
from pathlib import Path
from voicepack_backend.air_voicepack import ENABLED_LANGUAGES
from voicepack_backend.ui_i18n import tr


READ_ONLY_OPERATIONS = frozenset({'check_products', 'inspect_fmod', 'preview_air_distribution',
                                  'open_fmod_debug', 'preview_fmod_sync', 'preview_external_products'})
PACKAGING_OPERATIONS = READ_ONLY_OPERATIONS | {'save_fmod_association', 'fmod_build',
    'synchronize_fmod_assets', 'accept_external_products'}


def _settings(settings_directory=None):
    from voicepack_backend.app_settings import AppSettingsStore
    from voicepack_backend.application_paths import get_app_paths
    directory = settings_directory or get_app_paths().data_dir
    return AppSettingsStore(directory).load()['general']


def _audit(arguments, cancellation):
    from voicepack_backend import product_context
    from voicepack_backend.product_audit import audit_products
    project = Path(arguments['project_path'])
    context = product_context.load_product_context(project, arguments['config'], cancellation)
    if context is None:
        raise InterruptedError('product audit cancelled')
    settings, rows, config = context
    paths = product_context.export_paths(project, settings, rows, config)
    result = audit_products(project, settings, rows, config, paths, product_context.wav_header,
        previous=arguments.get('previous'), cancelled=cancellation.is_set)
    result['_context'] = {'settings': settings, 'rows': rows, 'config': config}
    if config.get('category') == 'air':
        from voicepack_backend.fmod_air_kill import product_directory_stamp
        try:
            result['kill_directory_stamp'] = product_directory_stamp(project, config, settings)
        except (OSError, ValueError) as exc:
            result['kill_error'] = str(exc)
        result['_context']['kill_sources'] = result.pop('_kill_sources')
    return result


def _has_air_roles(config):
    return config.get('category') == 'air' and config.get('language') in ENABLED_LANGUAGES


def _asset_products(project, audit):
    """Resolve project outputs to their corresponding FMOD asset paths."""
    context = audit['_context']
    config = context['config']
    from voicepack_backend.export_settings import resolve_export_root
    root = resolve_export_root(project, context['settings'])
    if not _has_air_roles(config):
        raise ValueError(tr('当前制作语言没有已确认的 FMOD 素材分配规则；仍可打开工程调试。'))
    from voicepack_backend import fmod
    from voicepack_backend.air_distribution_rules import build_distribution_sets, confirmed_air_scope
    from voicepack_backend.export_settings import export_directory
    parent = export_directory(project, config, context['settings'], language=config['language'], air=True).parent
    roles = build_distribution_sets(context['rows'], scope=confirmed_air_scope(config.get('_air_targets')))
    products = []
    for role in ("betty", "rita", "xiao906"):
        if not roles[role]:
            continue
        folder = parent / role
        fmod._plain_directory_chain(folder)
        if not folder.is_dir():
            raise FileNotFoundError(tr('当前制作语种的角色目录尚未分配：{path}', path=folder))
        for row in roles[role]:
            file = folder / row['filename']
            products.append({'expected_path': str(file), 'item_id': role + ':' + file.stem,
                             'asset_relative_path': (Path('vws') / role / file.name).as_posix()})
    return root, products


def _identify_eagle_project(info, config, *, cancelled, mode='stock', kill_sources=()):
    if not _has_air_roles(config) or not info.get('can_build'):
        return
    from voicepack_backend import rwr_eagle
    selection = info.get('selection') or {}
    if info.get('version') not in rwr_eagle.STUDIO_VERSIONS:
        reason = tr('11.27 RWR/MAW 工程需要 FMOD Studio 2.02.22 或 2.02.26。当前版本：{version}。',
                    version=info.get('version') or tr('未识别'))
    elif (selection.get('source') not in ('global', 'project')
          or Path(selection['project_path']) != Path(info['project_path'])):
        reason = tr('所选 FMOD 工程不一致，请重新检查。')
    else:
        try:
            info['_air_identities'] = rwr_eagle.preflight(
                info, mode=mode, kill_sources=kill_sources, cancelled=cancelled)
        except InterruptedError:
            raise
        except (OSError, ValueError, TypeError, KeyError) as exc:
            reason = tr('空战工程不兼容：{detail}。请换用空战部分未经改动的基准工程。', detail=str(exc).rstrip('。'))
        else:
            info['rwr_profile'] = 'eagle_1127'
            return
    info.update(can_build=False, build_error=reason, message=reason)
    info.setdefault('asset_mapping', {}).update(rwr_no_loop_error=reason, message=reason)


def _selected_asset_scope(project, audit, info):
    root, products = _asset_products(project, audit)
    config = audit['_context']['config']
    if not _has_air_roles(config) or info.get('rwr_profile') == 'eagle_1127':
        return root, products, None
    from voicepack_backend import fmod_rwr
    return root, products, fmod_rwr.selected_rwr_project(info.get('selection') or {})


def _product_assets(arguments, cancellation, info, audit=None, *, check_rwr_modes=True, target_scope=None):
    from voicepack_backend import fmod
    audit = _audit(arguments, cancellation) if audit is None else audit
    root, products, working = _selected_asset_scope(Path(arguments['project_path']), audit, info)
    config = audit['_context']['config']
    if _has_air_roles(config):
        mapping = fmod.inspect_existing_vws(info, root, products, cancelled=cancellation.is_set,
                                            target_scope=target_scope)
        if info.get('rwr_profile') == 'eagle_1127':
            mapping['rwr_profile'] = info['rwr_profile']
            mapping['rwr_modes'] = ['stock', 'no_loop']
    else:
        mapping = fmod.inspect_product_assets(info, root, products, cancelled=cancellation.is_set)
    mapping['required_count'] = len(products)
    mapping['scope'] = 'air_roles' if _has_air_roles(config) else 'formal_products'
    if working is not None:
        mapping['rwr_work_copy'] = str(working)
        mapping['rwr_modes'] = ['stock']
        if check_rwr_modes:
            try:
                from voicepack_backend.fmod_rwr import no_loop_event_overlay
                no_loop_event_overlay(info)
                mapping['rwr_modes'].append('no_loop')
            except (OSError, ValueError) as exc:
                mapping['rwr_no_loop_error'] = str(exc)
    mapping.setdefault('registered_count', (info.get('asset_mapping') or {}).get('registered_count', 0))
    return mapping


def _distribution_for_fmod(arguments, cancellation, language):
    from voicepack_backend.air_distribution import (
        AirDistributionError, preview_air_distribution, verify_distribution_plan)
    previous = arguments.get('distribution_preview')
    if previous and previous.get('directory_authority') and previous.get('language') == language:
        try:
            return verify_distribution_plan(previous, arguments['project_path'], language)
        except AirDistributionError:
            # Saving the FMOD association also changes packaging.json. Refresh
            # that plan; unchanged audio observations remain cached.
            pass
    return preview_air_distribution(arguments['project_path'], language, allow_external=True,
                                    directory_authority=True, cancelled=cancellation.is_set)


def _distribution_blocker(preview):
    if not preview.get('ok'):
        issues = preview.get('issues') or []
        return '；'.join('%s：%s' % (row.get('filename') or row.get('target', ''), row['reason'])
                        for row in issues) or tr('请先核对当前制作语种的空战正式成品。')
    if not preview.get('already_satisfied'):
        return tr('当前制作语种的成品尚未完成角色分配，请先预览并应用空战分配。')
    return ''


def _build_land(project, config, selection, executable, cancellation, message, stage, choose_land_missing,
                deliver):
    import subprocess
    import uuid
    from voicepack_backend import fmod
    from voicepack_backend.land_fmod_assets import apply_land_assets, plan_land_assets
    from voicepack_backend.fmod_asset_index import ensure_asset_index
    from voicepack_backend.fmod_asset_restore import BuildAssetRestore
    from voicepack_backend.project_paths import processing_path
    from voicepack_backend.storage import write_json

    selected = selection['project_path']
    with fmod._build_lease(selected) as lease:
        if stage:
            stage('audit')
        message("正在按当前陆战 FMOD 工程的实际事件键对照正式成品…")
        groups = fmod.land_groups(config)
        banks = tuple(fmod.LAND_GROUP_BANKS[group] for group in groups)
        plan = fmod.inspect_fmod(executable, selected, selection['platform'], build_banks=banks)
        if not plan['can_build']:
            raise fmod.FmodError(plan['message'])
        target_scope = ensure_asset_index(project, 'land', plan, cancellation.is_set)
        assets = plan_land_assets(project, config, plan, cancellation.is_set, target_scope=target_scope,
                                  groups=groups)
        counts = {
            "key_count": assets["key_count"],
            "matched_count": assets["matched_count"],
            "missing_count": len(assets["missing"]),
            "unmapped_source_count": assets["unmapped_source_count"],
            "ambiguous_source_count": assets["ambiguous_source_count"],
            "copied_count": 0,
            "unmapped_copy_count": 0,
            "cleaned_count": 0,
            "silence_count": 0,
            "empty_count": 0,
        }
        message(f"官方键 {counts['key_count']}，匹配 {counts['matched_count']}，缺成品 {counts['missing_count']}。"
                f"计划复制 {len(assets['copies'])} 个目标，其中 {counts['unmapped_source_count']} 个无事件映射，"
                f"另有 {counts['ambiguous_source_count']} 个 WAV 未能确定目标。")
        log_base = processing_path(project, 'fmod_builds') / uuid.uuid4().hex
        report_path = ""
        if assets["missing"] or assets["unmapped_sources"] or assets["ambiguous_sources"]:
            report = log_base.with_suffix(".json")
            write_json(report, {"missing_targets": [path.as_posix() for path in assets["missing"]],
                                "copy_targets_without_event_mapping": [
                                    {"source": str(source), "target": target.as_posix()}
                                    for target, source in assets["unmapped_sources"]],
                                "unclassified_sources": [str(path) for path in assets["ambiguous_sources"]]})
            report_path = str(report)
            message(f"缺成品、无事件映射和目标未定的完整清单：{report_path}")
        plan['log_path'] = str(log_base.with_suffix(".log"))
        try:
            fmod._cancel_assets(cancellation.is_set)
            choice = "empty"
            if assets["missing"]:
                if choose_land_missing is None:
                    raise fmod.FmodError("当前构建入口无法确认缺成品处理，未修改 FMOD 素材。")
                choice = choose_land_missing(counts["missing_count"])
                if choice == "cancel":
                    raise InterruptedError("已取消陆战构建，未修改 FMOD 素材。")
                if choice not in ("silence", "empty"):
                    raise fmod.FmodError("缺成品处理选项无效，未修改 FMOD 素材。")
            # A different service may have saved a new association while the user chose how to fill gaps.
            if fmod.load_fmod_association(project) != selection['association']:
                raise fmod.FmodError(tr('关联的 FMOD 工程或平台已改变，请重新确认。'))
            if stage:
                stage('sync')
            with BuildAssetRestore(assets["assets_root"]) as restore:
                apply_land_assets(assets, counts, cancellation.is_set, fill_silence=choice == "silence",
                                  restore=restore)
                if counts["unmapped_copy_count"]:
                    message(f"已复制，但当前工程未找到对应事件映射：{counts['unmapped_copy_count']} 个目标。")
                for argv in plan['argvs']:
                    message(tr('FMOD 构建命令：{command}', command=subprocess.list2cmdline(argv)))
                result = fmod.execute_build(plan, log=message, progress=message, cancelled=cancellation.is_set,
                                            _lease=lease, _prepared_land=True, stage=stage)
                result = deliver(result)
                result["asset_restore"] = restore.report
        except (OSError, ValueError) as exc:
            result = {"status": "cancelled" if isinstance(exc, InterruptedError) else "failed",
                      "exit_code": None, "outputs": [], "output_paths": plan["output_paths"],
                      "message": str(exc), "log_path": plan["log_path"] if Path(plan["log_path"]).is_file() else ""}
        summary = (f"陆战素材匹配 {counts['matched_count']}，已复制 {counts['copied_count']}，"
                   f"已清理 {counts['cleaned_count']}，缺成品 {counts['missing_count']}，"
                   f"静音补齐 {counts['silence_count']}，留空 {counts['empty_count']}。")
        result["land_assets"] = counts
        result["land_asset_report"] = report_path
        result.pop("asset_mapping", None)
        result["message"] = summary + " " + result["message"]
        return result


def run_packaging_job(operation, arguments, cancellation, message, *, settings_directory=None, stage=None,
                      choose_land_missing=None):
    is_land = (arguments.get('config') or {}).get('category') == 'land'
    if operation == 'fmod_build' and not is_land:
        mode = arguments.get('rwr_beep_mode', 'stock')
        if not isinstance(mode, str) or mode not in ('stock', 'no_loop'):
            raise ValueError(tr('RWR 蜂鸣模式无效，未同步素材或启动构建。'))
    from voicepack_backend import fmod
    from voicepack_backend.fmod_asset_index import ensure_asset_index
    project = Path(arguments['project_path'])
    language = arguments.get('language', (arguments.get('config') or {}).get('language'))
    if operation == 'check_products':
        return _audit(arguments, cancellation)
    if operation == 'preview_air_distribution':
        from voicepack_backend.air_distribution import preview_air_distribution
        return preview_air_distribution(project, language=language,
            allow_external=True, directory_authority=True, cancelled=cancellation.is_set)
    if operation in ('preview_external_products', 'accept_external_products'):
        from voicepack_backend.air_distribution import preview_external_products, accept_external_products
        if operation == 'preview_external_products':
            return preview_external_products(project, language=language,
                cancelled=cancellation.is_set)
        return accept_external_products(project, language=language,
            expected_signature=arguments.get('expected_signature'), cancelled=cancellation.is_set)
    if operation == 'save_fmod_association':
        result = fmod.save_fmod_association(project, arguments['fmod_project'],
            arguments.get('platform', ''), expected_revision=arguments.get('expected_revision'))
        return {'association': result}
    association = fmod.load_fmod_association(project)
    saved = arguments.get('saved_fmod') if operation == 'inspect_fmod' else None
    general = saved or _settings(settings_directory)
    selection = fmod.resolve_fmod_selection(association, general,
        frozen=arguments.get('fmod_selection') if operation != 'inspect_fmod' else None)
    if operation in ('preview_fmod_sync', 'synchronize_fmod_assets', 'fmod_build'):
        from voicepack_backend.patch_fmod import confirmed_targets
        confirmed_targets(project, (arguments.get('config') or {}).get('project_id'), fspro=selection['project_path'])
    executable = (arguments.get('fmod_executable') if operation != 'inspect_fmod' else None)
    configured = general.get('fmod_executable', '')
    automatic = False
    if executable is None:
        executable = configured
        if not executable:
            executable = fmod.discover_fmod_executable(selection['project_path'])
            automatic = bool(executable)
    elif configured and arguments.get('fmod_executable_source') == 'automatic':
        # A newly selected manual path supersedes a cached automatic result.
        # Already-frozen manual jobs preserve the existing snapshot contract.
        executable = configured
    config = arguments.get('config') or {}
    scope = {'build_bank': fmod.AIRCRAFT_GUI_BANK} if _has_air_roles(config) else {}
    if is_land:
        scope = {'build_banks': tuple(fmod.LAND_GROUP_BANKS[group] for group in fmod.land_groups(config))}
    if operation == 'inspect_fmod':
        result = fmod.inspect_fmod(executable, selection['project_path'], selection['platform'], **scope)
        result['association'] = association
        result['selection'] = selection
        context = (arguments.get('audit') or {}).get('_context') or {}
        _identify_eagle_project(result, config, cancelled=cancellation.is_set,
                                kill_sources=context.get('kill_sources', ()))
        result['executable_source'] = 'automatic' if automatic else 'manual' if configured else 'none'
        target_scope = None
        category = (arguments.get('config') or {}).get('category')
        if not result['project_error'] and (is_land or category == 'air' and result['can_build']):
            try:
                target_scope = ensure_asset_index(project, category, result, cancellation.is_set,
                                                  air_targets=context.get('config', {}).get('_air_targets'))
            except InterruptedError:
                raise
            except (OSError, ValueError) as exc:
                result.update(can_build=False, build_error=str(exc), message=str(exc))
        if is_land:
            from voicepack_backend.export_settings import ExportSettingsStore, resolve_export_root

            settings, _ = ExportSettingsStore(project).load()
            result['product_root'] = str(resolve_export_root(project, settings))
        if result.get('can_build') and not is_land:
            try:
                # A page inspection consumes the audit already completed by
                # check_products; it is not a second recursive product audit.
                audit = arguments.get('audit')
                if not audit or not audit.get('_context'):
                    raise ValueError(tr('请先完成当前项目的成品核对。'))
                preview = arguments.get('distribution_preview')
                if preview and preview.get('language') == audit['_context']['config'].get('language'):
                    blocker = _distribution_blocker(preview)
                    if blocker:
                        raise ValueError(blocker)
                result['asset_mapping'] = _product_assets(arguments, cancellation, result, audit,
                                                          target_scope=target_scope)
                if result.get('rwr_profile') == 'eagle_1127':
                    result['message'] = tr('11.27 RWR/MAW：按所选蜂鸣器循环模式构建 aircraft_gui Bank 对，完成后恢复临时接线。')
                elif result['asset_mapping'].get('rwr_work_copy'):
                    result['message'] = tr('选定工程的 RWR 路由已核实。构建会同步三个角色目录的 WAV、更新两条 RWR 人声，并按所选蜂鸣模式构建 aircraft_gui Bank 对。')
                elif _has_air_roles(audit['_context']['config']):
                    result['message'] = tr('选定工程没有兼容的带蜂鸣 RWR 路由；仅核对普通 FMOD 素材，不会尝试改 RWR。')
            except InterruptedError:
                raise
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # Program/project association remains inspectable even while
                # production slots are not initialized. Never bypass its CAS.
                result['asset_mapping'] = {'verified': False, 'can_synchronize': False,
                    'message': tr('成品范围尚未就绪，FMOD 关联可保存，素材核对受阻：{detail}', detail=str(exc))}
        elif result.get('can_build'):
            from voicepack_backend.land_display_groups import SECTION_LABELS
            labels = '、'.join(SECTION_LABELS[group] for group in fmod.land_groups(arguments['config']))
            result['message'] = f"本次构建范围：{labels}。目标 Bank：" + '、'.join(scope['build_banks'])
        if automatic:
            result['message'] = tr('已自动找到 FMOD Studio {version}；如需使用其他程序，可在设置 → 常规手动选择。', version=result.get('version', '')) + '\n' + result['message']
        return result
    if operation == 'open_fmod_debug':
        return fmod.open_debug(executable, selection['project_path'])
    if operation in ('preview_fmod_sync', 'synchronize_fmod_assets'):
        if is_land:
            raise ValueError('陆战素材只随构建任务一次对照并原地替换。')
        info = fmod.inspect_fmod(executable, selection['project_path'], selection['platform'], **scope)
        info['selection'] = selection
        if not info.get('can_build'):
            raise ValueError(info.get('message'))
        audit = _audit(arguments, cancellation)
        if not audit['alignment_ok']:
            raise ValueError('当前成品未对齐，未同步 FMOD 素材。')
        if association.get('revision') != arguments.get('expected_association_revision'):
            raise ValueError('关联的 FMOD 工程或平台已改变，请重新确认。')
        if audit['signature'] != arguments.get('expected_signature'):
            raise ValueError('成品或目录在确认后改变，请重新核对。')
        config = audit['_context']['config']
        _identify_eagle_project(info, config, cancelled=cancellation.is_set,
                                kill_sources=audit['_context'].get('kill_sources', ()))
        if not info['can_build']:
            raise fmod.FmodError(info['message'])
        if _has_air_roles(config):
            blocker = _distribution_blocker(_distribution_for_fmod(arguments, cancellation, config['language']))
            if blocker:
                raise ValueError(blocker)
        mapping = arguments.get('mapping_plan') if operation == 'synchronize_fmod_assets' else None
        if mapping:
            root, products, _ = _selected_asset_scope(project, audit, info)
            if (mapping['fmod_info']['project_path'] != info['project_path']
                    or Path(mapping['product_root']) != root.resolve() or mapping['products'] != products):
                raise ValueError('FMOD 素材范围在确认后改变，请重新预览。')
        else:
            mapping = _product_assets(arguments, cancellation, info, audit)
        if operation == 'preview_fmod_sync':
            return mapping
        if mapping.get('signature') != arguments.get('expected_mapping_signature'):
            raise ValueError('FMOD 素材映射或目标在确认后改变，未覆盖。')
        if fmod.load_fmod_association(project) != association:
            raise ValueError('关联的 FMOD 工程或平台已改变，请重新确认。')
        from voicepack_backend.fmod_air_copy import working_copy
        with working_copy(info, mapping, project, cancellation.is_set) as (copy_info, staged):
            result = fmod.synchronize_product_assets(staged, cancelled=cancellation.is_set)
            if result.get('status') == 'succeeded':
                copy_info['sync_succeeded'] = True
                result['message'] = f"已同步至独立空战副本：{copy_info['project_path']}"
            return result
    if operation == 'fmod_build':
        from voicepack_backend.fmod_bank_delivery import save_banks
        if is_land:
            from voicepack_backend.export_settings import ExportSettingsStore
            settings, _ = ExportSettingsStore(project).load()
            return _build_land(project, arguments['config'], selection, executable, cancellation, message, stage,
                               choose_land_missing, lambda result: save_banks(
                                   project, arguments['config'], settings, result, cancellation.is_set))
        gains = fmod.group_gain_values(arguments.get('group_gains_db'))
        if stage:
            stage('audit')
        message(tr('正在重新核对本次构建的成品范围…'))
        audit = _audit(arguments, cancellation)
        if audit.get('kill_error'):
            raise fmod.FmodError('击杀音效成品无法读取：' + audit['kill_error'])
        kill = audit['_context'].get('kill_sources', [])
        if not audit['alignment_ok']:
            raise ValueError(tr('当前项目成品尚未对齐，不能标为完整交付；仍可打开 FMOD 调试。'))
        if audit['signature'] != arguments.get('expected_signature'):
            raise ValueError(tr('成品或目录在确认后改变，请重新核对再构建。'))
        config = audit['_context']['config']
        if _has_air_roles(config):
            blocker = _distribution_blocker(_distribution_for_fmod(arguments, cancellation, config['language']))
            if blocker:
                raise ValueError(blocker)
        association = fmod.load_fmod_association(project)
        selected_project = selection['project_path']
        selected_platform = selection['platform']
        if (selected_project != arguments.get('fmod_project') or selected_platform != arguments.get('platform', '')
                or association.get('revision') != arguments.get('expected_association_revision')):
            raise ValueError(tr('关联的 FMOD 工程或平台已改变，请重新确认。'))
        scope = {}
        if _has_air_roles(config):
            scope = {'build_bank': fmod.AIRCRAFT_GUI_BANK}
        plan = fmod.prepare_build(executable, selected_project, selected_platform, **scope)
        plan['selection'] = selection
        _identify_eagle_project(plan, config, cancelled=cancellation.is_set, mode=mode, kill_sources=kill)
        if not plan['can_build']:
            raise fmod.FmodError(plan['message'])
        if (kill or gains['vws'] or gains['rwr']) and plan.get('rwr_profile') != 'eagle_1127':
            raise fmod.FmodError('当前工程没有核实的 11.27 空战分组接线，无法应用击杀音效或音轨增益。')
        target_scope = ensure_asset_index(project, 'air', plan, cancellation.is_set,
                                          air_targets=config.get('_air_targets'))
        assets = _product_assets(arguments, cancellation, plan, audit, check_rwr_modes=False,
                                 target_scope=target_scope)
        if mode == 'no_loop' and not (assets.get('rwr_profile') or assets.get('rwr_work_copy')):
            raise ValueError(tr('当前 FMOD 工程不支持关闭蜂鸣器循环，未同步素材或启动构建。'))
        if not (assets.get('verified') or assets.get('can_synchronize')):
            raise ValueError(tr('FMOD 素材映射尚未核实，未替换素材或启动构建；请检查映射与缺失项，或打开 FMOD 调试。'))
        if fmod.load_fmod_association(project) != association:
            raise ValueError(tr('关联的 FMOD 工程或平台已改变，请重新确认。'))
        from voicepack_backend.project_paths import processing_path
        import uuid
        import subprocess
        rwr_job = None
        rwr_overlay = None
        eagle_overlay = None
        if assets.get('rwr_profile') == 'eagle_1127':
            from voicepack_backend import rwr_eagle
            from contextlib import contextmanager
            @contextmanager
            def eagle_overlay(ready):
                with rwr_eagle.build_overlay(ready, project, mode, cancelled=cancellation.is_set,
                                             group_gains=gains, kill_sources=kill, language=config['language']) as routing:
                    message(f"击杀音效 {len(kill)} 条，VWS {gains['vws']:+g} dB，"
                            f"RWR {gains['rwr']:+g} dB" + (f"，击杀 {gains['kill']:+g} dB。" if kill else "。"))
                    yield routing
            message(tr('蜂鸣器循环：开') if mode == 'stock' else tr('蜂鸣器循环：关'))
        if assets.get('rwr_work_copy'):
            from voicepack_backend import fmod_rwr
            working = Path(assets['rwr_work_copy'])
            rows = fmod_rwr._sources(project, cancellation, language=config['language'])
            if mode == 'no_loop':
                rwr_overlay = lambda ready, observed: fmod_rwr.no_loop_event_overlay(
                    ready, rows, observed=observed)
            log_dir = working.parent / '.vocalis-rwr-builds'
            fmod._plain_directory_chain(log_dir)
            def rwr_job(ready, synchronized):
                if fmod_rwr.selected_rwr_project(selection) != working:
                    raise fmod.FmodError('选定工程的 RWR 路由在确认后改变，未启动构建。')
                if synchronized.get('direct_vws'):
                    # The separate RWR transaction may change only its two
                    # already validated AudioFile entries, never the VWS scope.
                    directory = working.parent / 'Metadata/AudioFile'
                    synchronized['metadata_identities'][str(directory)] = fmod._identity(directory)
                    for row in rows:
                        path = working.parent / row['metadata']
                        synchronized['metadata_identities'][str(path)] = fmod._identity(fmod._regular(path))
                return fmod_rwr.apply_working_copy(ready, rows, synchronized, cancellation)
        else:
            log_dir = processing_path(project, 'fmod_builds')
        from voicepack_backend.fmod_air_copy import working_copy
        message(f"正在准备独立的空战构建副本，来源：{selected_project}")
        with working_copy(plan, assets, project, cancellation.is_set, build=True) as (ready, staged):
            ready['log_path'] = str(log_dir / (uuid.uuid4().hex + '.log'))
            message(tr('FMOD 构建命令：{command}', command=subprocess.list2cmdline(ready['argv'])))
            message(tr('工作目录：{path}', path=ready['cwd']))

            def publish(result):
                result['build_copy'] = ready['project_path']
                result['project_path'] = selected_project
                return save_banks(project, config, audit['_context']['settings'], result, cancellation.is_set)

            return fmod.execute_synchronized_build(ready, staged, log=message,
                progress=message, cancelled=cancellation.is_set, rwr=rwr_job, deliver=publish,
                **({'rwr_overlay': rwr_overlay} if rwr_overlay else {}),
                **({'eagle_overlay': eagle_overlay} if eagle_overlay else {}),
                **({"stage": stage} if stage else {}))
    raise ValueError('unsupported packaging operation: ' + operation)
