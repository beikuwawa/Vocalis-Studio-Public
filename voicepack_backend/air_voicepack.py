"""Air trigger mapping and project-owned drafts; no Qt or model imports.

The XLSX reader/writer uses zip/XML only. Imported workbooks remain untouched;
project-owned reusable tables use an explicit format and stable trigger keys.
"""

from voicepack_backend.project_paths import project_descriptor_path, read_project_descriptor
from voicepack_backend.project_paths import speaker_path, audio_path, lyrics_directory, owned_generated_path, protected_project_roots, project_layout
from voicepack_backend.project_access import project_writer
from voicepack_backend.project_paths import AIR_LANGUAGES, LYRICS_WORKBOOK_TITLE, project_record
import copy
from contextlib import contextmanager
import csv
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
import zipfile
from pathlib import Path, PurePosixPath
from xml.etree import ElementTree as ET

from .storage import contained_path, file_hash, object_hash, read_json, safe_id, utc_now, write_json

STORE_NAME = "air_voicepack.json"
SCHEMA_VERSION = 1
LANGUAGES = ("zh", "en", "jp", "ru")
TEXT_OVERRIDES = {
    2: "十二点方向", 3: "减速板展开", 4: "注意高度", 9: "六点方向",
    15: "起落架检查", 16: "检查机翼", 18: "临界高度", 19: "最大迎角",
    23: "临界速度", 36: "燃油过低", 37: "起落架部署", 43: "九点方向",
    49: "低", 54: "最大过载", 55: "近地警告", 56: "三点方向",
    65: "敌方雷达锁定", 66: "敌导弹接近", 67: "高度过低",
}
SUPPLEMENT_IDS = {65: "radar_lock", 66: "missile_launch", 67: "vws_low_consumables"}
JAPANESE_TEXT_OVERRIDES = {
    1: "12時方向", 4: "空中レーダー警報", 8: "6時方向", 19: "エンジン振動異常",
    41: "妨害物質散布", 42: "9時方向", 48: "低い", 53: "G過負荷",
    55: "3時方向", 63: "敵機ロックオン",
}
LYRICS_FORMAT = "VocalisStudio.AirLyrics"
LYRICS_VERSION = 1
LYRICS_COLUMNS = ("触发键", "文件名", "语言", "生成文本", "原文", "读音", "备注")
ENABLED_LANGUAGES = AIR_LANGUAGES
LANGUAGE_LABELS = {"zh": "中文", "jp": "日语", "en": "英语", "ru": "俄语"}
GSV_TARGET_LANGUAGES = {"zh": "all_zh", "jp": "all_ja", "en": "en"}
ENGLISH_TEXT_SELECTIONS = {
    "vws_attack_air": "target", "vws_critical_angle": "bank angle", "vws_low": "low",
}
JAPANESE_TEMPLATE_ID = "VocalisStudio.AirLyrics.JP"
JAPANESE_TEMPLATE_VERSION = 1
JAPANESE_TEMPLATE_ENTRIES_SHA256 = "a6ea4bba759cb3df2fac6c23dae8d334295fe45651b15a48f78ec0ed176052b9"
BUNDLED_TEMPLATES = {
    "ru": ("VocalisStudio.AirLyrics.RU", 1,
           "db059d419da9e6ca292a2579f21ccda6098fad00959c654d278b29f944ea5574"),
    "zh": ("VocalisStudio.AirLyrics.ZH", 1,
           "fb2080c4289a4880420dba53dde218a9395767295c3b8cf5bf70cd3c70a83ad2"),
    "jp": (JAPANESE_TEMPLATE_ID, JAPANESE_TEMPLATE_VERSION, JAPANESE_TEMPLATE_ENTRIES_SHA256),
    "en": ("VocalisStudio.AirLyrics.EN", 1,
           "79df193a5f4b963f334d81e00d3ae3bdeab8138aec31d0abe950f8fa45ce30cf"),
}
_NS = {"s": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
_LOCKS = {}
_LOCK_GUARD = threading.Lock()


def _lock(path):
    with _LOCK_GUARD:
        return _LOCKS.setdefault(str(Path(path).resolve()).casefold(), threading.RLock())


def _language(language):
    if language not in ENABLED_LANGUAGES:
        raise ValueError("空战台词语言必须为 zh、jp、en 或 ru")
    return language


def audio_target_language(language):
    """Asset metadata only. A production language does not grant a GSV capability."""
    return GSV_TARGET_LANGUAGES.get(language, language)


def _text_issues(text):
    if not isinstance(text, str) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffd-\uffff]", text):
        return ["文本含无效字符"]
    if len(text) > 32767:
        return ["文本超过 XLSX 单元格的 32767 字符上限"]
    return []


def _stats(rows):
    return {"total": len(rows), "ready": sum(bool(r.get("ready")) for r in rows),
            "pending": sum(not r.get("ready") for r in rows)}


def _mapping_structure(rows, language):
    """Return all structural problems before any store mutation."""
    problems, keys, filenames = [], {}, {}
    if len(rows) != 65:
        problems.append({"row": 0, "cell": "台词", "message": "空战映射必须包含全部 65 项", "structural": True})
    for number, row in enumerate(rows, 2):
        cell = row.get("identifier_cell") or "A%s/B%s" % (number, number)
        messages = []
        trigger, filename = row.get("trigger_id"), row.get("filename")
        try:
            safe_id(trigger, "触发键")
        except ValueError as exc:
            messages.append(str(exc))
        try:
            validate_filename(filename)
        except ValueError as exc:
            messages.append(str(exc))
        if isinstance(trigger, str):
            if trigger.casefold() in keys:
                messages.append("触发键重复，与第%s行冲突" % keys[trigger.casefold()])
            keys[trigger.casefold()] = row.get("row", number)
        if isinstance(filename, str):
            if filename.casefold() in filenames:
                messages.append("文件名重复，与第%s行冲突" % filenames[filename.casefold()])
            filenames[filename.casefold()] = row.get("row", number)
        if row.get("language", language) != language:
            messages.append("条目语言与工作簿语言不一致")
        for field in ("text", "raw_text", "pronunciation", "notes"):
            if field in row:
                messages.extend(_text_issues(row[field]))
        problems.extend({"row": row.get("row", number), "cell": cell, "message": message,
                         "structural": True} for message in messages)
    return problems


def validate_filename(name):
    """Validate one literal Windows filename, including case-insensitive checks."""
    if not isinstance(name, str) or not name or name in (".", ".."):
        raise ValueError("文件名为空或无效")
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', name) or name.endswith((" ", ".")):
        raise ValueError("Windows 非法文件名：" + name)
    base = name.split(".", 1)[0].upper()
    reserved = {"CON", "PRN", "AUX", "NUL"} | {p + str(n) for p in ("COM", "LPT") for n in range(1, 10)}
    if base in reserved or len(name) > 240 or not name.lower().endswith(".wav"):
        raise ValueError("不支持的 WAV 文件名：" + name)
    return name


def _parse_xlsx_xml(data, what):
    # 台词表的 XML 部件由 Excel 生成、从不携带 DTD；<!DOCTYPE/<!ENTITY 只会来自构造的
    # 恶意工作簿——XML 实体扩展（billion laughs）能在 10–20 MB 的小文件里放大出 GB 级
    # 内存/CPU，ElementTree 对此不做防护，解析前直接拒绝。（自 main 8eb9d98 移植）
    lowered = data.upper()
    if b"<!DOCTYPE" in lowered or b"<!ENTITY" in lowered:
        raise ValueError("台词表 XML 含 DTD/实体声明，已拒绝解析：%s" % what)
    return ET.fromstring(data)


def _xlsx_cells(path, sheet_name=None):
    path = Path(path)
    if path.suffix.lower() != ".xlsx" or not path.is_file():
        raise ValueError("请选择存在的 .xlsx 台词表")
    with zipfile.ZipFile(path) as book:
        members = {i.filename: i for i in book.infolist()}
        if len(members) != len(book.infolist()):
            raise ValueError("工作簿包含重复 ZIP 条目")
        for name in ("xl/workbook.xml", "xl/_rels/workbook.xml.rels"):
            if name not in members or members[name].file_size > 10 * 1024 * 1024:
                raise ValueError("台词表工作簿结构无效")
        workbook = _parse_xlsx_xml(book.read("xl/workbook.xml"), "工作簿")
        sheets = workbook.findall("s:sheets/s:sheet", _NS)
        names = [s.get("name") for s in sheets]
        if sheet_name is None:
            return names, {}
        matching = [s for s in sheets if s.get("name") == sheet_name]
        if len(matching) != 1:
            raise ValueError("找不到工作表 %s；实际工作表：%s" % (sheet_name, "、".join(names)))
        relation_id = matching[0].get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")
        relations = _parse_xlsx_xml(book.read("xl/_rels/workbook.xml.rels"), "工作簿关系")
        target = next((r.get("Target") for r in relations if r.get("Id") == relation_id), None)
        if not target:
            raise ValueError("工作表引用缺失")
        name = target.lstrip("/") if target.startswith("/") else str(PurePosixPath("xl") / target)
        # Resolve dot segments without accepting any ZIP filesystem escape.
        parts = []
        for part in PurePosixPath(name).parts:
            if part == "..":
                if not parts:
                    raise ValueError("工作表引用越界")
                parts.pop()
            elif part != ".":
                parts.append(part)
        name = "/".join(parts)
        if name not in members or members[name].file_size > 20 * 1024 * 1024:
            raise ValueError("工作表缺失或过大")
        strings = []
        if "xl/sharedStrings.xml" in members:
            if members["xl/sharedStrings.xml"].file_size > 20 * 1024 * 1024:
                raise ValueError("工作表共享文本过大")
            shared = _parse_xlsx_xml(book.read("xl/sharedStrings.xml"), "共享文本")
            strings = ["".join(t.text or "" for t in item.findall(".//s:t", _NS)) for item in shared]
        cells = {}
        for cell in _parse_xlsx_xml(book.read(name), "工作表").findall(".//s:sheetData/s:row/s:c", _NS):
            coordinate = cell.get("r")
            if cell.find("s:f", _NS) is not None:
                cells[coordinate] = {"formula": True, "value": ""}
                continue
            value = cell.find("s:v", _NS)
            if cell.get("t") == "s":
                try:
                    text = strings[int(value.text)]
                except (ValueError, TypeError, IndexError, AttributeError):
                    raise ValueError("共享文本索引无效：" + str(coordinate))
            elif cell.get("t") == "inlineStr":
                text = "".join(t.text or "" for t in cell.findall(".//s:t", _NS))
            else:
                text = value.text if value is not None and value.text is not None else ""
            cells[coordinate] = {"value": text, "formula": False}
        return names, cells


def _read_standard_mapping(path, source_hash, sheet_names):
    _, info = _xlsx_cells(path, "说明")
    def metadata(cell):
        value = info.get(cell, {})
        if value.get("formula"):
            raise ValueError("台词表说明字段不能为公式：" + cell)
        return value.get("value", "")
    if metadata("B1") != LYRICS_FORMAT or metadata("B2") != str(LYRICS_VERSION):
        raise ValueError("不支持的正式台词表格式／版本：%s / %s" % (metadata("B1"), metadata("B2")))
    language = _language(metadata("B3"))
    _, cells = _xlsx_cells(path, "台词")
    headers = tuple(cells.get(chr(65 + index) + "1", {}).get("value", "") for index in range(7))
    if headers != LYRICS_COLUMNS or any(cells.get(chr(65 + index) + "1", {}).get("formula") for index in range(7)):
        raise ValueError("正式台词表列名必须依次为：" + "、".join(LYRICS_COLUMNS))
    # Ignore formatting-only empty rows, but never silently drop a populated row.
    numbers = sorted({int(re.search(r"\d+$", name).group()) for name, cell in cells.items()
                      if re.fullmatch(r"[A-G][1-9][0-9]*", name) and
                      (cell.get("value", "") or cell.get("formula"))})
    rows, issues = [], []
    for number in numbers:
        if number == 1:
            continue
        values = [cells.get(chr(65 + index) + str(number), {}).get("value", "") for index in range(7)]
        trigger, filename, row_language, text, raw, reading, notes = values
        problems = [] if text.strip() else ["生成文本为空"]
        formula_cells = [chr(65 + index) + str(number) for index in range(7)
                         if cells.get(chr(65 + index) + str(number), {}).get("formula")]
        if formula_cells:
            issues.append({"row": number, "cell": "/".join(formula_cells),
                           "message": "正式台词表字段不得使用公式", "structural": True})
        rows.append({"sheet": "台词", "row": number, "trigger_id": trigger, "filename": filename,
                     "language": row_language, "identifier_cell": "A" + str(number), "text_cell": "D" + str(number),
                     "raw_text": raw, "raw_chinese": raw if language == "zh" else "", "pronunciation": reading,
                     "notes": notes, "text": text, "override_reason": "正式台词表正文原样载入",
                     "issues": problems, "ready": not problems})
        issues.extend({"row": number, "cell": "D" + str(number), "message": p} for p in problems)
    structural = issues + _mapping_structure(rows, language)
    for problem in structural:
        if problem.get("structural"):
            row = next((row for row in rows if row["row"] == problem["row"]), None)
            if row is not None:
                row["issues"].append(problem["message"])
                row["ready"] = False
    return {"schema_version": 1, "format": LYRICS_FORMAT, "format_version": LYRICS_VERSION,
            "language": language, "source": {"path": str(path), "sha256": source_hash, "sheet": "台词",
            "sheets": sheet_names, "format": LYRICS_FORMAT, "format_version": LYRICS_VERSION,
            "language": language, "origin_project_id": metadata("B4")},
            "rows": rows, "issues": structural,
            "structural_errors": [issue for issue in structural if issue.get("structural")], "stats": _stats(rows)}


def read_air_mapping(xlsx_path, sheet_name="Sheet1", language="zh"):
    """Read 65 requested rows; report errors rather than silently dropping rows."""
    path = Path(xlsx_path).resolve()
    _language(language)
    source_hash = file_hash(path)
    sheet_names, _ = _xlsx_cells(path)
    if "台词" in sheet_names or "说明" in sheet_names:
        if "台词" not in sheet_names or "说明" not in sheet_names:
            raise ValueError("正式台词表必须同时包含“台词”和“说明”工作表")
        result = _read_standard_mapping(path, source_hash, sheet_names)
        if file_hash(path) != source_hash:
            raise ValueError("读取期间台词表已改变，请重新打开")
        return result
    if language == "ru":
        raise ValueError("旧版多语种原表没有俄语列。请导出俄语 Vocalis 适配台词表，填写“生成文本”后再导入。")
    sheet_names, cells = _xlsx_cells(path, sheet_name)
    def value(coordinate):
        return cells.get(coordinate, {}).get("value", "")
    issues, rows, seen = [], [], {}
    for ordinal, row_number in enumerate(list(range(2, 64)) + [65, 66, 67], 1):
        identifier_cell = ("E" if row_number in (65, 66) else "A") + str(row_number)
        text_cell = {"zh": "E", "jp": "G", "en": "C"}[language] + str(row_number)
        trigger = value(identifier_cell)
        raw = value(text_cell)
        problems = []
        if cells.get(identifier_cell, {}).get("formula") or cells.get(text_cell, {}).get("formula"):
            problems.append("标识或文本为公式，必须核验原始文本")
        if not trigger or trigger != trigger.strip():
            problems.append("触发标识为空或含首尾空格")
        if row_number in SUPPLEMENT_IDS and trigger != SUPPLEMENT_IDS[row_number]:
            problems.append("补充触发标识与用户确认值不一致：%s" % SUPPLEMENT_IDS[row_number])
        filename = trigger + ".wav" if trigger else ""
        try:
            validate_filename(filename)
            safe_id(trigger, "触发标识")
        except ValueError as exc:
            problems.append(str(exc))
        key = filename.casefold()
        if key in seen:
            problems.append("文件名重复，与第%s行冲突" % seen[key])
        seen[key] = row_number
        reading = ""
        if language == "jp":
            reading = "；".join(re.findall(r"[（(]([^（）()]*)[）)]", raw))
            cleaned = re.sub(r"[（(][^（）()]*[）)]", "", raw).strip()
            text = JAPANESE_TEXT_OVERRIDES.get(ordinal, cleaned)
            overridden = ordinal in JAPANESE_TEXT_OVERRIDES
        elif language == "en":
            # Reviewed original-table choices are keyed by identity, never by
            # editable workbook row number. Standard workbooks bypass this.
            text = ENGLISH_TEXT_SELECTIONS.get(trigger, raw)
            overridden = trigger in ENGLISH_TEXT_SELECTIONS
            selected_present = (bool(re.fullmatch(r"low\s*(?:[（(].*)?", raw)) if trigger == "vws_low"
                                else text in [part.strip() for part in re.split(r"[/／]", raw)])
            if overridden and not selected_present:
                problems.append("原表已选英语候选缺失，请核对该触发正文")
        else:
            text = TEXT_OVERRIDES.get(row_number, raw)
            overridden = row_number in TEXT_OVERRIDES
        if not text.strip():
            problems.append("生成文本为空")
        if not overridden and re.search(r"[/／]", text):
            problems.append("多个备选句尚未选定")
        problems.extend(_text_issues(text))
        reason = ("用户逐字指定，仅使用选定文本" if overridden else
                  "保留 E 列原文" if language == "zh" else
                  "保留 C 列原文" if language == "en" else "保留 G 列正文，括号读音另列保存")
        row = {"sheet": sheet_name, "row": row_number, "trigger_id": trigger,
               "identifier_cell": identifier_cell, "text_cell": text_cell,
               "filename": filename, "language": language, "raw_text": raw,
               "raw_chinese": raw if language == "zh" else "", "pronunciation": reading, "notes": "", "text": text,
               "override_reason": reason, "issues": problems, "ready": not problems}
        rows.append(row)
        issues.extend({"row": row_number, "cell": identifier_cell + "/" + text_cell, "message": p} for p in problems)
    if file_hash(path) != source_hash:
        raise ValueError("读取期间台词表已改变，请重新导入")
    structural = _mapping_structure(rows, language)
    if any(cells.get(row["identifier_cell"], {}).get("formula") or cells.get(row["text_cell"], {}).get("formula") for row in rows):
        structural.extend(dict(issue, structural=True) for issue in issues if "公式" in issue["message"])
    return {"schema_version": 1, "language": language, "format": "original_air_v1.4",
            "structural_errors": structural, "source": {"path": str(path), "sha256": source_hash,
             "format": "original_air_v1.4", "language": language,
             "sheet": sheet_name, "sheets": sheet_names, "headers": {c: value(c + "1") for c in ("A", "C", "E", "G", "H")}},
            "rows": rows, "issues": issues,
            "stats": _stats(rows)}


def _identity(project):
    descriptor = project_descriptor_path(project)
    if descriptor.is_file() and read_json(descriptor).get("project_id"):
        from .project_paths import project_identity
        return project_identity(project, read_json(descriptor))
    for filename in ("training_workspace.json", "training_workspace_v5.json"):
        file = project_record(project, filename)
        if file.exists():
            value = read_json(file).get("project_id")
            if value:
                return safe_id(value, "项目 ID")
    return uuid.uuid4().hex


_AUDIO_FIELDS = ("current_audio", "pending_generated_audio", "history", "status", "last_error",
                 "task_diagnostics")


def air_lyrics_path(project):
    return project_record(project, STORE_NAME).with_name("air_lyrics_state.json")


def split_air_document(store):
    lyrics = copy.deepcopy(store)
    audio = {"slots": {}, "sources": lyrics.pop("audio_sources", {})}
    for language, partition in lyrics.get("languages", {}).items():
        for identifier, row in partition.get("items", {}).items():
            audio["slots"][language + ":" + identifier] = {
                key: row.pop(key) for key in _AUDIO_FIELDS if key in row}
    if "audio_sources" in store:
        audio["has_sources"] = True
    return lyrics, audio


def merge_air_document(lyrics, audio):
    for key, record in audio["slots"].items():
        language, identifier = key.split(":", 1)
        lyrics["languages"][language]["items"][identifier].update(record)
    if audio["sources"] or audio.get("has_sources"):
        lyrics["audio_sources"] = audio["sources"]
    return lyrics


def load_air_store(project_path, *, language=None, slot_ids=None, source_ids=None):
    store, _ = load_air_snapshot(project_path, language=language, slot_ids=slot_ids, source_ids=source_ids)
    return store


def load_air_snapshot(project_path, *, language=None, slot_ids=None, source_ids=None):
    """Return the store and the SQLite language revisions read alongside its slots."""
    from . import audio_state

    project = Path(project_path).resolve()
    sql = audio_state.enabled(project)
    revisions = None
    path = air_lyrics_path(project) if sql else project_record(project, STORE_NAME)
    with _lock(project_record(project, STORE_NAME)):
        if path.is_file():
            store = read_json(path)
            if store.get("schema_version") != SCHEMA_VERSION or not isinstance(store.get("languages"), dict):
                raise ValueError("不支持的空战草稿版本")
            if sql:
                keys = None
                if slot_ids is not None or source_ids is not None:
                    keys = {}
                    if slot_ids:
                        keys["slots"] = [language + ":" + item for item in slot_ids]
                    if source_ids:
                        keys["sources"] = source_ids
                audio = audio_state.read_index(project, "air", keys=keys)
                revisions = audio.get("language_revisions", {})
                store = merge_air_document(store, audio)
            if project_layout(project) == 2:
                from .project_relocation import audio_item_view, project_path_context
                # 每个语种 × 每个条目的 current_audio 有 5 个地址字段；整批共用一份
                # 描述符/迁移证明快照并在读完回验，不再逐字段重读（第六批 A2 同口径）。
                context = project_path_context(project)
                for partition in store["languages"].values():
                    for item in partition.get("items", {}).values():
                        if item.get("current_audio"):
                            item["current_audio"] = audio_item_view(
                                project, item["current_audio"], _context=context)
                        if item.get("pending_generated_audio"):
                            item["pending_generated_audio"] = audio_item_view(
                                project, item["pending_generated_audio"], _context=context)
                context.verify_unchanged()
            return store, revisions
        return {"schema_version": SCHEMA_VERSION, "project_id": _identity(project),
                "created_at": utc_now(), "updated_at": utc_now(), "sources": [],
                "languages": {lang: {"order": [], "items": {}} for lang in LANGUAGES}}, revisions


@project_writer('project_path')
def save_air_store(project_path, store, *, language=None, slot_ids=None):
    from . import audio_state

    sql = audio_state.enabled(project_path)
    path = air_lyrics_path(project_path) if sql else project_record(project_path, STORE_NAME)
    with _lock(project_record(project_path, STORE_NAME)):
        value = copy.deepcopy(store)
        value["updated_at"] = utc_now()
        saved = copy.deepcopy(value)
        if project_layout(project_path) == 2:
            from .project_relocation import internal_reference
            for code, partition in saved["languages"].items():
                for identifier, item in partition.get("items", {}).items():
                    if slot_ids is not None and (code != language or identifier not in slot_ids):
                        continue
                    audios = [item.get("current_audio"), item.get("pending_generated_audio")]
                    for audio in filter(None, audios):
                        for field in ("path", "audio_path", "request_task_path", "edit_manifest"):
                            if audio.get(field) and Path(audio[field]).is_absolute():
                                audio[field] = internal_reference(project_path, audio[field])
        if sql:
            lyrics, audio = split_air_document(saved)
            with audio_state.transaction(project_path):
                previous_audio = (audio_state.read_index(project_path, "air") if slot_ids is None
                                  else audio_state.read_index(project_path, "air", keys={}))
                audio["revision"] = previous_audio.get("revision", 0) + 1
                # Most audio writes leave the lyrics file byte-for-byte intact.
                previous = read_json(path) if path.exists() else {}
                revisions = audio["language_revisions"] = previous_audio.get("language_revisions", {})
                for code in (LANGUAGES if slot_ids is None else (language,)):
                    if slot_ids is None and (
                            lyrics["languages"].get(code) == previous.get("languages", {}).get(code)
                            and {k: v for k, v in audio["slots"].items() if k.startswith(code + ":")}
                            == {k: v for k, v in previous_audio["slots"].items() if k.startswith(code + ":")}):
                        continue
                    revisions[code] = revisions.get(code, 0) + 1
                lyrics["updated_at"] = previous.get("updated_at", lyrics["updated_at"])
                if lyrics != previous:
                    lyrics["updated_at"] = saved["updated_at"]
                    write_json(path, lyrics)
                if slot_ids is None:
                    audio_state.write_index(project_path, "air", audio)
                else:
                    changed = {"slots": [language + ":" + identifier for identifier in slot_ids],
                               "sources": audio["sources"]}
                    audio_state.write_index(project_path, "air", audio, changed=changed)
        else:
            write_json(path, saved)
        return value


def _air_language_evidence(store, language, partition):
    """Empty text is an edit, never evidence that a language was not loaded."""
    if isinstance(partition, dict):
        if any(partition.get(key) for key in ("initialization", "initialized", "initialized_at",
                "template_id", "source", "sources", "history", "deleted_items", "audio",
                "current_audio", "audio_tracks", "edits", "clips", "results", "task_diagnostics")):
            return True
    saved_tables = store.get("lyrics_files", {})
    if not isinstance(saved_tables, dict) or saved_tables.get(language):
        return True
    sources = store.get("sources", [])
    if not isinstance(sources, list):
        return True
    if any(not isinstance(source, dict) for source in sources):
        return True
    return any(isinstance(source, dict) and source.get("language", "zh") == language for source in sources)


KILL_EFFECT_FILENAMES = ("destoryBYplane.wav", *(
    f"destoryBYplane_{number:02}.wav" for number in range(2, 11)))
KILL_EFFECT_IDS = tuple(Path(name).stem for name in KILL_EFFECT_FILENAMES)
KILL_EFFECT_GROUP = "air_kill_effects"


def kill_effect_ids(partition):
    items = partition.get("items", {})
    if not isinstance(items, dict):
        return []
    return [key for key in KILL_EFFECT_IDS if isinstance(items.get(key), dict)
            and items[key].get("group_id") == KILL_EFFECT_GROUP
            and items[key].get("trigger_id") == key and items[key].get("filename") == key + ".wav"]


def voice_items(partition):
    items = partition.get("items", {})
    optional = kill_effect_ids(partition)
    return {key: row for key, row in items.items() if key not in optional} if optional else items


def new_kill_effect(key, language):
    if key not in KILL_EFFECT_IDS:
        raise ValueError("击杀音效编号无效")
    return dict(trigger_id=key, filename=key + ".wav", language=language, group_id=KILL_EFFECT_GROUP,
                description="击杀音效", text="", ready=False, text_revision=1, status="pending",
                current_audio=None, history=[])


def air_language_status(store, language="zh"):
    """Inspect a saved language without initializing or modifying any data.

    Complete legacy partitions remain valid without a marker, including user
    cleared text. Partial or explicitly emptied partitions require diagnosis;
    they must never be replaced by a default table.
    """
    _language(language)
    label = LANGUAGE_LABELS[language]
    errors, total, ready = [], 0, 0
    languages = store.get("languages")
    if not isinstance(languages, dict):
        errors.append("空战草稿缺少有效的 languages 分区")
        partition = None
    else:
        partition = languages.get(language)
    evidence = _air_language_evidence(store, language, partition)
    if partition is None and not errors and language not in languages:
        order, items = [], {}
    elif not isinstance(partition, dict):
        errors.append("%s台词分区结构无效" % label)
        order, items = [], {}
    else:
        order, items = partition.get("order"), voice_items(partition) if "items" in partition else None
        if not isinstance(order, list):
            errors.append("%s台词 order 必须为列表" % label)
            order = []
        if not isinstance(items, dict):
            errors.append("%s台词 items 必须为对象" % label)
            items = {}
    total = len(items)
    if not errors and not order and not items and not evidence:
        return {"state": "uninitialized", "language": language, "total": 0,
                "ready": 0, "pending": 0, "has_evidence": False, "errors": [],
                "message": "%s台词尚未加载" % label}
    if not errors:
        if not order and not items:
            errors.append("%s分区存在初始化、导入或保存记录，但条目为空；保留原数据，请检查或打开台词表" % label)
        if any(not isinstance(key, str) for key in order):
            errors.append("%s台词顺序含非文本触发键" % label)
        else:
            if len({key.casefold() for key in order}) != len(order):
                errors.append("%s台词顺序包含重复触发键" % label)
            missing = sorted(set(order) - set(items), key=str)
            unordered = sorted(set(items) - set(order), key=str)
            if missing:
                errors.append("顺序引用了缺失条目：" + "、".join(missing))
            if unordered:
                errors.append("条目未列入顺序：" + "、".join(map(str, unordered)))
        if len(items) != 65 or len(order) != 65:
            errors.append("%s台词应有 65 项，当前条目 %s 项、顺序 %s 项；不自动补齐或覆盖" %
                          (label, len(items), len(order)))
        filenames, keys = {}, set()
        for key, item in items.items():
            try:
                safe_id(key, "触发键")
                if key.casefold() in keys:
                    raise ValueError("大小写无关的触发键重复：" + key)
                keys.add(key.casefold())
                if not isinstance(item, dict) or item.get("trigger_id") != key:
                    raise ValueError("条目身份与触发键不一致")
                filename = validate_filename(item.get("filename"))
                if filename.casefold() in filenames:
                    raise ValueError("文件名与 %s 重复" % filenames[filename.casefold()])
                filenames[filename.casefold()] = key
                if item.get("language", language) != language:
                    raise ValueError("条目语言与分区不一致")
                text = item.get("text")
                problems = _text_issues(text)
                if problems:
                    raise ValueError("；".join(problems))
                ready += bool(text.strip()) and bool(item.get("ready", True))
            except (TypeError, ValueError) as exc:
                errors.append("%s：%s" % (key, exc))
        if language in BUNDLED_TEMPLATES and not errors:
            # A complete saved sibling table is an existing project identity
            # reference. Compare keys, never the user's edited text or order,
            # and do not require the packaged template for saved languages.
            for other_language, other in languages.items():
                if other_language == language or not isinstance(other, dict):
                    continue
                other_order, other_items = other.get("order"), voice_items(other)
                if (not isinstance(other_order, list) or not isinstance(other_items, dict) or
                        len(other_order) != 65 or len(other_items) != 65 or
                        any(not isinstance(key, str) for key in other_order) or
                        len({key.casefold() for key in other_order}) != 65 or
                        set(other_order) != set(other_items) or
                        any(not isinstance(item, dict) or item.get("trigger_id") != key
                            for key, item in other_items.items())):
                    continue
                if set(items) != set(other_items):
                    errors.append("%s与现有%s台词的稳定触发键不匹配；缺少：%s；新增：%s；保留原数据" %
                        (label, other_language, "、".join(sorted(set(other_items) - set(items))),
                         "、".join(sorted(set(items) - set(other_items)))))
                    break
    return {"state": "invalid" if errors else "ready", "language": language,
            "total": total, "ready": ready, "pending": total - ready,
            "has_evidence": bool(evidence or total), "errors": errors,
            "message": "%s台词数据需检查：%s" % (label, "；".join(errors)) if errors else
                       "%s台词已加载，共 %s 项" % (label, total)}


def _load_bundled_air_template(template_path=None, language="jp"):
    """Validate the reviewed, portable template before touching a project."""
    template_id, version, expected_entries_sha = BUNDLED_TEMPLATES[language]
    label = LANGUAGE_LABELS[language]
    path = Path(template_path) if template_path is not None else Path(__file__).resolve().parent / "data" / ("air_lyrics_%s_v%s.json" % (language, version))
    if not path.is_file():
        raise ValueError(label + "台词尚未加载：缺少随附审核模板 " + str(path))
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError(label + "台词加载失败：随附审核模板大小异常")
    try:
        template_sha = file_hash(path)
        template = read_json(path)
    except (OSError, ValueError) as exc:
        raise ValueError(label + "台词加载失败：无法读取随附模板 %s（%s）" % (path, exc))
    if (not isinstance(template, dict) or template.get("schema_version") != 1 or
            template.get("template_id") != template_id or
            template.get("template_version") != version or template.get("language") != language):
        raise ValueError(label + "台词加载失败：随附模板格式或版本无效")
    if not isinstance(template.get("source", {}), dict):
        raise ValueError(label + "台词加载失败：模板来源字段无效")
    entries = template.get("entries")
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ValueError(label + "台词加载失败：模板 entries 必须为条目列表")
    problems = _mapping_structure(entries, language)
    for entry in entries:
        if not isinstance(entry.get("text"), str) or not entry.get("text", "").strip():
            problems.append({"cell": entry.get("trigger_id", "未知触发"), "message": "审核模板正文为空"})
    if problems:
        raise ValueError(label + "台词加载失败：模板条目无效：\n" + "\n".join(
            "%s：%s" % (problem.get("cell", "条目"), problem["message"]) for problem in problems))
    entries_sha = object_hash(entries)
    if (entries_sha != template.get("entries_sha256") or entries_sha != expected_entries_sha or
            file_hash(path) != template_sha):
        raise ValueError(label + "台词加载失败：审核模板校验不匹配或读取期间被更改，请恢复随附版本 %s" % version)
    return template, template_sha


@project_writer('project_path')
def ensure_air_language(project_path, language="zh", expected_project_id=None, template_path=None):
    """Initialize only a demonstrably untouched bundled-language partition, once.

    The UI passes an identity, never a stale store snapshot. Template I/O runs
    outside the project lock; after it finishes, re-read under the same lock used
    by imports, edits and task adoption so concurrent work cannot be overwritten.
    """
    _language(language)
    label = LANGUAGE_LABELS[language]
    project, path = Path(project_path).resolve(), project_record(project_path, STORE_NAME)
    def current_store():
        store = load_air_store(project)
        if expected_project_id is not None:
            expected = safe_id(expected_project_id, "项目 ID")
            # A not-yet-created project without a persisted identity may adopt
            # the caller's frozen identity. Existing identities never change.
            known_identity = path.is_file() or any((project / name).is_file() for name in
                ("training_workspace.json", "v5_training_workspace.json"))
            if known_identity and store.get("project_id") != expected:
                raise ValueError("项目身份已改变，%s初始化未写入" % label)
            store["project_id"] = expected
        return store
    with _lock(path):
        store = current_store()
        status = air_language_status(store, language)
        if status["state"] == "ready" or language not in BUNDLED_TEMPLATES:
            return store
        if status["state"] == "invalid":
            raise ValueError(status["message"])
    template, template_sha = (_load_bundled_air_template(template_path) if language == "jp" else
                              _load_bundled_air_template(template_path, language=language))
    template_id, version = template["template_id"], template["template_version"]
    with _lock(path):
        store = current_store()
        status = air_language_status(store, language)
        if status["state"] == "ready":
            return store
        if status["state"] == "invalid":
            raise ValueError(status["message"])
        existing_sha = file_hash(path) if path.is_file() else None
        keys = {entry["trigger_id"] for entry in template["entries"]}
        for other_language, partition in store["languages"].items():
            existing_keys = set(voice_items(partition)) if isinstance(partition, dict) else set()
            if other_language != language and len(existing_keys) == 65 and existing_keys != keys:
                raise ValueError("%s审核模板与现有%s触发键不匹配；缺少：%s；新增：%s。原项目未修改" %
                    (label, other_language, "、".join(sorted(existing_keys - keys)), "、".join(sorted(keys - existing_keys))))
        now, items, order = utc_now(), {}, []
        from .project_paths import read_project_descriptor
        tools = project_descriptor_path(project).is_file() and read_project_descriptor(project).get("workflow") == "tools"
        for number, entry in enumerate(template["entries"], 1):
            key = entry["trigger_id"]
            item = copy.deepcopy(entry)
            item.update(language=language, sheet="随附审核模板", row=number,
                identifier_cell=key, text_cell="text", raw_text=entry["text"],
                raw_chinese=entry["text"] if language == "zh" else "",
                pronunciation="", notes="", override_reason="随附审核%s正文，版本 %s" % (label, version),
                ready=True, issues=[], text_revision=1, user_edited=False, current_audio=None,
                history=[], status="incomplete", candidate_source=None)
            if tools:
                item.update(text="", raw_text="", raw_chinese="", ready=False,
                    issues=["待填写台词（外部音频可直接接入）"], status="pending",
                    override_reason="工具工作台仅初始化已确认触发映射，不预填台词")
            items[key] = item
            order.append(key)
        source = {"kind": "bundled_template", "language": language, "template_id": template_id,
            "template_version": version, "sha256": template_sha,
            "entries_sha256": template["entries_sha256"], "imported_at": now,
            "source_workbook_sha256": template.get("source", {}).get("sha256", "")}
        partition = copy.deepcopy(store["languages"].get(language) or {})
        partition.update(order=order, items=items, initialization={
            "state": "initialized", "method": "tool_slots" if tools else "bundled_template", "template_id": template_id,
            "template_version": version, "template_sha256": template_sha,
            "entries_sha256": template["entries_sha256"], "initialized_at": now})
        store["languages"][language] = partition
        store.setdefault("sources", []).append(source)
        if (file_hash(path) if path.is_file() else None) != existing_sha:
            raise ValueError("空战台词在初始化期间被其他窗口或进程更改，请重试；本次未覆盖")
        return save_air_store(project, store, language=language, slot_ids=order)


@project_writer('project_path')
def import_air_mapping(project_path, mapping, language="zh"):
    _language(language)
    if mapping.get("language", language) != language:
        raise ValueError("台词表语言为 %s，请先明确切换当前语言后打开" % mapping.get("language"))
    structural = mapping.get("structural_errors", []) + _mapping_structure(mapping.get("rows", []), language)
    if structural:
        raise ValueError("台词表结构错误，项目未修改：\n" + "\n".join(
            "%s：%s" % (issue.get("cell", issue.get("row", "")), issue["message"]) for issue in structural))
    with _lock(project_record(project_path, STORE_NAME)):
        store = load_air_store(project_path)
        lang = store["languages"].setdefault(language, {"order": [], "items": {}})
        known = lang if len(voice_items(lang)) == 65 else next((value for value in store["languages"].values()
            if len(voice_items(value)) == 65), None)
        if known is not None:
            current_keys = set(voice_items(known))
            incoming_keys = {row["trigger_id"] for row in mapping["rows"]}
            if incoming_keys != current_keys:
                raise ValueError("稳定触发键集合不匹配，项目未修改；缺少：%s；新增：%s" %
                    ("、".join(sorted(current_keys - incoming_keys)), "、".join(sorted(incoming_keys - current_keys))))
        changes = {"added": [], "unchanged": [], "conflicts": [], "issues": copy.deepcopy(mapping.get("issues", []))}
        for row in mapping["rows"]:
            key = row["trigger_id"]
            if key not in lang["items"]:
                item = copy.deepcopy(row)
                item.update(text_revision=1, user_edited=False, current_audio=None, history=[],
                            status="incomplete" if row["ready"] else "pending", candidate_source=None)
                lang["items"][key] = item
                lang["order"].append(key)
                changes["added"].append(key)
            else:
                item = lang["items"][key]
                before = {field: item.get(field, "") for field in ("filename", "raw_chinese", "raw_text", "pronunciation", "notes", "text")}
                before["raw_text"] = item.get("raw_text", item.get("raw_chinese", ""))
                after = {field: row.get(field, "") for field in before}
                if before == after:
                    changes["unchanged"].append(key)
                else:
                    item["candidate_source"] = copy.deepcopy(row)
                    changes["conflicts"].append({"trigger_id": key, "current": before, "incoming": after,
                                                "message": "保留现有台词和音频，新表内容需明确采用"})
        source = copy.deepcopy(mapping["source"])
        source["language"] = language
        if not any(s.get("sha256") == source["sha256"] and s.get("language", "zh") == language for s in store["sources"]):
            source["imported_at"] = utc_now()
            store["sources"].append(source)
        store = save_air_store(project_path, store)
        return store, changes


@project_writer('project_path')
def adopt_air_mapping(project_path, mapping, language, *, expected_language_sha, expected_project_id):
    """Apply an explicitly confirmed table, guarded against edits since review.

    Only text and source metadata change. Stable filenames, audio, crops and
    history remain project-owned. Importing alone never calls this function.
    """
    _language(language)
    problems = list(mapping.get("structural_errors", [])) + _mapping_structure(mapping.get("rows", []), language)
    if mapping.get("language") != language or problems:
        raise ValueError("台词表结构或语言无效，未采用正文")
    with _lock(project_record(project_path, STORE_NAME)):
        store = load_air_store(project_path)
        partition = store["languages"][language]
        if store["project_id"] != expected_project_id or object_hash(partition) != expected_language_sha:
            raise ValueError("确认期间台词或音频已改变，请重新打开并核对差异；本次未覆盖")
        incoming = {row["trigger_id"]: row for row in mapping["rows"]}
        if set(incoming) != set(voice_items(partition)):
            raise ValueError("稳定触发键集合不匹配，未采用正文")
        if any(row["filename"] != partition["items"][key]["filename"] for key, row in incoming.items()):
            raise ValueError("文件名与项目已确认映射不一致，未采用正文")
        for key, row in incoming.items():
            item = partition["items"][key]
            issues = copy.deepcopy(row.get("issues") or [])
            if not row["text"].strip() and "生成文本为空" not in issues:
                issues.append("生成文本为空")
            ready = bool(row["text"].strip()) and bool(row.get("ready", True)) and not issues
            if item["text"] != row["text"]:
                item.update(text=row["text"], text_revision=item.get("text_revision", 1) + 1,
                            user_edited=True, status="stale" if item.get("current_audio") else
                            "incomplete" if ready else "pending")
            item.update(ready=ready, issues=issues, candidate_source=None)
            for field in ("raw_text", "raw_chinese", "pronunciation", "notes"):
                item[field] = row.get(field, "")
        return save_air_store(project_path, store)


@project_writer('project_path')
def update_air_text(project_path, trigger_id, text, language="zh"):
    _language(language)
    if _text_issues(text):
        raise ValueError("无效的生成文本：" + "；".join(_text_issues(text)))
    with _lock(project_record(project_path, STORE_NAME)):
        store = load_air_store(project_path)
        item = store["languages"][language]["items"][trigger_id]
        if item.get("group_id") == KILL_EFFECT_GROUP:
            raise ValueError("击杀音效只接收 WAV 音频")
        if item["text"] != text:
            audio_status = "completed" if (project_descriptor_path(project_path).is_file()
                and read_project_descriptor(project_path).get("workflow") == "tools") else "stale"
            item.update(text=text, text_revision=item.get("text_revision", 1) + 1, user_edited=True,
                        ready=bool(text.strip()), issues=[] if text.strip() else ["生成文本为空"],
                        status=audio_status if item.get("current_audio") else "incomplete" if text.strip() else "pending")
        return save_air_store(project_path, store)


def freeze_air_items(store, ids=None, language="zh", overwrite=False):
    _language(language)
    lang = store["languages"][language]
    selected = None if ids is None else set(ids)
    result = []
    for index, key in enumerate(lang["order"], 1):
        item = lang["items"][key]
        if selected is not None and key not in selected:
            continue
        if not item.get("ready") or not item.get("text", "").strip():
            continue
        if item.get("status") == "completed" and not overwrite:
            continue
        validate_filename(item["filename"])
        current = item.get("current_audio") or {}
        result.append({"item_id": key, "index": index, "text": item["text"],
                       "filename": item["filename"], "text_revision": item["text_revision"],
                       "prior_audio_id": current.get("audio_id", ""), "language": language})
    return result


def air_audio_item(row):
    """One current item for the shared preparation/track chain, without a task."""
    current = row.get("current_audio")
    if not current:
        return None
    item = copy.deepcopy(current)
    item.update(item_id=row["trigger_id"], trigger_id=row["trigger_id"], filename=row["filename"])
    return item


def _external_project(project, project_id=None, speaker_id=None):
    from .project_paths import read_project_descriptor, project_identity
    root = Path(project).resolve()
    descriptor = read_project_descriptor(root)
    if descriptor.get("category") != "air":
        raise ValueError("该项目不是空战项目")
    identity = project_identity(root, descriptor)
    if project_id is not None and project_id != identity:
        raise ValueError("空战外部音频项目身份不一致")
    if speaker_id is not None and safe_id(speaker_id) not in {
            value.get("id") for value in descriptor.get("speakers", []) if isinstance(value, dict)}:
        raise ValueError("说话人不属于此空战项目")
    return root, identity


def draft_all_boundary(project, row, language):
    """Fingerprint the exact current all entry at an explicit draft commit."""
    from .export_settings import ExportSettingsStore, export_directory
    from .land_voicepack import _regular_file
    from .project_paths import read_project_descriptor

    settings, _revision = ExportSettingsStore(project).load()
    expected = export_directory(project, read_project_descriptor(project), settings,
                                language=language, air=True) / validate_filename(row["filename"])
    stamp = None
    try:
        path, identity = _regular_file(expected)
        if path == expected and path.name == expected.name:
            stamp = list(identity)
    except (OSError, ValueError):
        pass
    return {"path": str(expected), "fingerprint": stamp}


@contextmanager
def _discard_unregistered_copy(project, source_id, mode, frozen):
    """A competing edit can win during the copy. Never unlink shared or committed bytes."""
    try:
        yield
    except BaseException:
        from .land_voicepack import _discard_staged_sources
        _discard_staged_sources(project, [dict(frozen, source_id=source_id, source_storage=mode)], air=True)
        raise


@project_writer("project")
def register_air_external_source(project, trigger_id, source_path, speaker_id, *, language="zh",
        expected_text_revision, expected_audio_id, metadata=None, source_kind="external", cancelled=None,
        replace_current_only=False, desk_registration=None, add_kill_effect=False,
        expected_track=None, expected_gain_db=None):
    """CAS one registered source into an air slot; never manufacture inference.

    Returned ``external_summary.item`` is passed to the existing coordinator's
    ensure_prepared (external) or adopt_locked_land_source (explicit silence).
    Saving the source itself does not run DSP or publish a formal export.
    """
    from . import compact_audio_storage as compact
    from . import audio_state
    from .land_audio import freeze_source_audio
    from .audio_io import file_hash
    from .land_voicepack import _regular_file, _source_info
    from .project_relocation import internal_reference
    root, identity = _external_project(project, speaker_id=speaker_id)
    _language(language)
    safe_id(trigger_id, "触发键")
    if source_kind not in ("external", "silence"):
        raise ValueError("空战外部来源只支持外部音频或用户明确指定的静音")
    if type(expected_text_revision) is not int or expected_text_revision < 1 or not isinstance(expected_audio_id, str):
        raise ValueError("接入音频必须冻结当前文本修订和已有音频ID")
    metadata = copy.deepcopy(metadata or {})
    if not isinstance(metadata, dict):
        raise ValueError("来源元数据必须为对象")
    json.dumps(metadata, ensure_ascii=False, allow_nan=False)
    if replace_current_only and not (metadata.get("completed_export") or
                                     (source_kind == "external" and metadata.get("production_draft") is True)):
        raise ValueError("Current-only replacement requires exact completion proof or an explicit draft")
    target_language = audio_target_language(language)
    if metadata.get("target_language") and metadata["target_language"] != target_language:
        raise ValueError("空战来源目标语言与制作语言不一致")
    path = project_record(root, STORE_NAME)
    def target(store):
        if store.get("project_id") != identity:
            raise ValueError("空战台词项目身份已改变")
        items = store["languages"][language]["items"]
        if add_kill_effect:
            if trigger_id in items or Path(source_path).suffix.lower() != ".wav":
                raise ValueError("击杀音效槽已被占用或来源并非 WAV")
            items[trigger_id] = new_kill_effect(trigger_id, language)
        row = items.get(trigger_id)
        if (not row or row.get("text_revision") != expected_text_revision
                or (row.get("current_audio") or {}).get("audio_id", "") != expected_audio_id
                or metadata.get("text", row.get("text")) != row.get("text")):
            raise ValueError("当前空战条目或文本修订已改变，音频未覆盖新内容")
        if row.get("pending_generated_audio"):
            raise ValueError("当前空战槽位已有待处理音频，请完成后重新确认")
        validate_filename(row["filename"])
        return row
    with _lock(path):
        current_row = target(load_air_store(root, language=language, slot_ids=[trigger_id]))
    source_id = uuid.uuid4().hex
    source, _ = _regular_file(source_path)
    if "completed_export" in metadata:
        if source_kind != "external":
            raise ValueError("已有目录成品证明仅可用于外部来源")
        from .land_audio import validate_completed_export_registration
        validate_completed_export_registration(root, current_row, source, speaker_id, metadata["completed_export"])
    if source_kind == "silence" and compact.enabled(root):
        specification = _source_info(source, "silence", cancelled=cancelled)
        digest = file_hash(source)
        destination = compact.adopt_asset(root, source, digest, cancelled)
        frozen = {"source": source, "destination": destination, "sha256": digest, "specification": specification}
        mode = compact.STORAGE_MODE
    else:
        frozen = freeze_source_audio(root, source, compact.land_source_path(root, speaker_id, source_id),
            kind=source_kind, cancelled=cancelled)
        mode = compact.AIR_RAW_MODE
    if "completed_export" in metadata:
        validate_completed_export_registration(root, current_row, source, speaker_id, metadata["completed_export"])
        metadata["completed_export"]["source_sha256"] = frozen["sha256"]
    if desk_registration is not None:
        metadata["desk_edit"] = desk_registration.proof(frozen, identity, trigger_id, speaker_id)
    elif "desk_edit" in metadata:
        raise ValueError("调度台来源只能由调度台提交")
    if metadata.get("reprocess_source_sha256") and frozen["sha256"] != metadata["reprocess_source_sha256"]:
        raise ValueError("未处理的导入副本已改变，未采用新版本或累计加工处理结果")
    if cancelled and cancelled():
        raise InterruptedError("空战音频接入已取消；原条目保留")
    # The immutable copy may be large. Do not hold the slot authority while
    # reading it. Recheck only the confirmed destination in the write snapshot.
    if (file_hash(frozen["destination"]) != frozen["sha256"]
            or _source_info(frozen["destination"], source_kind, cancelled=cancelled) != frozen["specification"]):
        raise ValueError("空战音频副本提交前已改变，原条目保留")
    with _discard_unregistered_copy(root, source_id, mode, frozen), _lock(path), audio_state.transaction(root) as db:
        store = load_air_store(root, language=language, slot_ids=[trigger_id])
        row = target(store)
        prior = {}
        if expected_audio_id:
            key = "air:" + language + ":" + trigger_id
            if db is not None:
                # Do not acquire the track publication lock inside SQLite.
                previous = audio_state.read_index(root, "tracks", keys={"records": [key]})["records"].get(key)
            else:
                from .audio_tracks import read_raw_track_records
                previous = read_raw_track_records(root, [key]).get(key)
            if previous and (previous.get("source_item") or previous).get("audio_id") == expected_audio_id:
                prior = previous
        version = [prior.get("base_id", ""), prior.get("edit_revision", 0)]
        gain = prior.get("gain_db", 0)
        if ((expected_track is not None and expected_track != version)
                or (expected_gain_db is not None and expected_gain_db != gain)):
            raise ValueError("空战目标音轨的底稿、剪辑或增益已改变，请重新确认")
        registered_path = internal_reference(root, frozen["destination"])
        if metadata.get("production_draft") is True:
            metadata["draft_all_boundary"] = draft_all_boundary(root, row, language)
        record = {"schema_version": 1, "scope": "air", "source_id": source_id, "source_kind": source_kind,
            "source_storage": mode, "audio_id": source_id, "task_id": source_id,
            "project_id": identity, "speaker_id": speaker_id, "trigger_id": trigger_id, "item_id": trigger_id,
            "filename": row["filename"], "text": row["text"], "text_revision": expected_text_revision,
            "language": language, "target_language": target_language, "audio_path": registered_path,
            "path": registered_path, "original_path": registered_path, "sha256": frozen["sha256"],
            "original_sha256": frozen["sha256"], "specification": frozen["specification"],
            "status": "succeeded", "created_at": utc_now(), "external_source_path": str(source),
            "metadata": metadata, "copy_origin": None}
        registry = store.setdefault("audio_sources", {})
        if not isinstance(registry, dict):
            raise ValueError("空战音频来源索引损坏，原条目未替换")
        registry[source_id] = copy.deepcopy(record)
        staged = (audio_state.enabled(root) and bool(row.get("current_audio"))
                  and source_kind == "external")
        if desk_registration is not None:
            desk_registration.stage(row, record)
        elif staged:
            record.update(replace_current_only=True, replace_prior_audio_id=expected_audio_id,
                          replace_prior_track=version, replace_prior_gain_db=gain,
                          preserve_prior_audio=not replace_current_only)
            row["pending_generated_audio"] = copy.deepcopy(record)
        else:
            if not replace_current_only:
                row.setdefault("history", []).append(copy.deepcopy(record))
            row.update(current_audio=copy.deepcopy(record), status="completed", last_error="")
        save_air_store(root, store, language=language, slot_ids=[trigger_id])
        result = load_air_store(root, language=language, slot_ids=[trigger_id])
        saved_row = result["languages"][language]["items"][trigger_id]
        result["external_summary"] = {"source_id": source_id, "item": (
            saved_row["pending_generated_audio"] if desk_registration is not None or staged
            else air_audio_item(saved_row))}
        return result


def validate_air_source(project, item, source, project_id, speaker_id, source_id):
    """Registered source ownership is independent of GSV TaskRecord history."""
    from . import compact_audio_storage as compact
    from .audio_io import file_hash
    from .land_voicepack import _regular_file, _source_info
    from .project_relocation import resolve_project_path
    root, identity = _external_project(project, project_id, speaker_id)
    safe_id(source_id, "来源 ID")
    _language(item.get("language"))
    with _lock(project_record(root, STORE_NAME)):
        store = load_air_store(root, language=item["language"], slot_ids=[], source_ids=[source_id])
        record = copy.deepcopy(store.get("audio_sources", {}).get(source_id))
        if not record or record.get("source_kind") not in ("external", "silence"):
            raise ValueError("空战非生成音频来源清单缺失或无效")
        fields = {"project_id": identity, "speaker_id": speaker_id, "source_id": source_id,
            "task_id": source_id, "scope": "air", **{key: item.get(key) for key in
            ("audio_id", "trigger_id", "item_id", "filename", "text", "text_revision", "language",
             "source_kind", "source_storage", "sha256", "original_sha256")}}
        if any(record.get(key) != value for key, value in fields.items()):
            raise ValueError("空战来源清单与条目归属不一致")
        mode = record.get("source_storage")
        if mode == compact.AIR_RAW_MODE:
            expected = compact.land_source_path(root, speaker_id, source_id)
        elif (mode == compact.STORAGE_MODE and compact.enabled(root) and record["source_kind"] == "silence"):
            expected = compact.asset_path(root, record["sha256"])
        else:
            raise ValueError("空战来源存储身份无效")
        if resolve_project_path(root, source) != expected or resolve_project_path(root, record["audio_path"]) != expected:
            raise ValueError("空战来源不属于准确登记的音频地址")
        _regular_file(expected)
        if (file_hash(expected) != record["sha256"]
                or _source_info(expected, record["source_kind"]) != record["specification"]):
            raise ValueError("空战来源内容或规格已改变")
        return record


def _frozen_items(request):
    parameters = request.get("parameters", {})
    context = parameters.get("air_voicepack") or parameters.get("air_context") or {}
    return context.get("items") or parameters.get("air_items") or parameters.get("items") or []


@project_writer('project_path')
def apply_air_task_result(project_path, request, result, language="zh"):
    """Adopt only verified successful rows; never overwrite a changed draft."""
    project = Path(project_path).resolve()
    _language(language)
    affected = {row.get("item_id") for row in result.get("items", [])}
    with _lock(project_record(project, STORE_NAME)):
        store = load_air_store(project, language=language, slot_ids=affected)
        if request.get("project_id") != store["project_id"] or Path(request["project_path"]).resolve() != project:
            raise ValueError("空战任务项目归属不匹配")
        for field in ("task_id", "project_id", "speaker_id", "gsv_version"):
            if result.get(field) != request.get(field):
                raise ValueError("空战任务结果归属不匹配：" + field)
        speaker = safe_id(request["speaker_id"], "说话人 ID")
        task_id = safe_id(request["task_id"], "任务 ID")
        frozen = {item["item_id"]: item for item in _frozen_items(request)}
        if any(item.get("language", language) != language for item in frozen.values()):
            raise ValueError("空战任务冻结语言与结果登记语言不匹配")
        lang = store["languages"][language]
        summary = {"adopted": [], "conflicts": [], "failed": []}
        for output in result.get("items", []):
            key = output.get("item_id")
            if key not in frozen or key not in lang["items"]:
                raise ValueError("空战任务返回未知触发：" + str(key))
            item, snapshot = lang["items"][key], frozen[key]
            if output.get("status") != "succeeded":
                if output.get("status") == "failed":
                    diagnostics = item.setdefault("task_diagnostics", {})
                    if task_id in diagnostics:
                        continue
                    diagnostics[task_id] = {"status": "failed", "error": output.get("error", "生成失败"),
                                            "text_revision": snapshot.get("text_revision"), "recorded_at": utc_now()}
                    current = item.get("current_audio") or {}
                    if (item["text"] == snapshot["text"] and item["text_revision"] == snapshot.get("text_revision")
                            and current.get("audio_id", "") == snapshot.get("prior_audio_id", "")):
                        item["last_error"] = output.get("error", "生成失败")
                        if not current:
                            item["status"] = "failed"
                    summary["failed"].append(key)
                continue
            path = owned_generated_path(project, speaker, output.get("audio_path") or output.get("path", ""), task_id=task_id, language=language)
            # The shared ownership contract also covers compact projects' raw
            # cache, including the exact speaker/task prefix. Do not reject that
            # validated role again using the legacy tasks/generated layout.
            if not path.is_file():
                raise ValueError("空战结果不属于生成任务：" + str(path))
            if not output.get("sha256") or file_hash(path) != output["sha256"]:
                raise ValueError("空战结果音频校验失败：" + str(path))
            audio_id = task_id + "_" + key
            existing = next((entry for entry in [item.get("current_audio") or {}, item.get("pending_generated_audio") or {}] + item["history"]
                             if entry.get("audio_id") == audio_id), None)
            if existing:
                continue
            record = {"audio_id": audio_id, "task_id": task_id, "speaker_id": speaker,
                      "project_id": store["project_id"], "trigger_id": key, "item_id": key,
                      "language": language, "gsv_version": request["gsv_version"],
                      "backend_bundle_id": request.get("backend_bundle_id", ""),
                      "text": snapshot["text"], "text_revision": snapshot.get("text_revision"),
                      "path": str(path), "audio_path": str(path), "sha256": output["sha256"],
                      "original_path": str(path), "original_sha256": output["sha256"],
                      "status": "succeeded", "filename": item["filename"], "created_at": utc_now(),
                      "edit_state": None, "request_task_path": str(speaker_path(project, speaker, "tasks") / task_id)}
            replacing = snapshot.get("replace_current_only") is True
            if not replacing:
                item["history"].append(record)
            current = item.get("current_audio") or {}
            if (item.get("pending_generated_audio")
                    or item["text"] != snapshot["text"] or item["text_revision"] != snapshot.get("text_revision") or
                    current.get("audio_id", "") != snapshot.get("prior_audio_id", "")):
                record["conflict"] = "任务提交后文本或当前音频已改变，保留结果但未替换"
                summary["conflicts"].append(key)
            else:
                if replacing:
                    record.update(replace_current_only=True, replace_prior_audio_id=snapshot.get("prior_audio_id", ""))
                    if "prior_track" in snapshot:
                        record["replace_prior_track"] = snapshot["prior_track"]
                    if "prior_gain_db" in snapshot:
                        record["replace_prior_gain_db"] = snapshot["prior_gain_db"]
                    if snapshot.get("preserve_prior_audio"):
                        record["preserve_prior_audio"] = True
                    item["pending_generated_audio"] = record
                else:
                    item.update(current_audio=copy.deepcopy(record), status="completed", last_error="")
                summary["adopted"].append(key)
        store = save_air_store(project, store, language=language, slot_ids=affected)
        store["apply_summary"] = summary  # Transient return detail; not written to disk.
        return store


@project_writer('project_path')
def apply_air_edit(project_path, trigger_id, edited_audio, edit_state, language="zh", expected_audio_id=None):
    with _lock(project_record(project_path, STORE_NAME)):
        store = load_air_store(project_path)
        item = store["languages"][language]["items"][trigger_id]
        current = item.get("current_audio")
        if not current or expected_audio_id is not None and current["audio_id"] != expected_audio_id:
            raise ValueError("当前音频已改变，编辑结果未覆盖新音频")
        path = owned_generated_path(project_path, current["speaker_id"], edited_audio["path"], language=language)
        if file_hash(path) != edited_audio["sha256"]:
            raise ValueError("编辑音频 SHA-256 校验失败")
        revised = copy.deepcopy(current)
        revised.update(path=str(path), audio_path=str(path), sha256=edited_audio["sha256"],
                       edit_state=copy.deepcopy(edit_state), edit_manifest=edited_audio.get("manifest_path", ""),
                       audio_id="edit_" + uuid.uuid4().hex, previous_audio_id=current["audio_id"], created_at=utc_now())
        item["history"].append(copy.deepcopy(revised))
        item["current_audio"] = revised
        return save_air_store(project_path, store)


def mapping_manifest(store, language="zh"):
    lang = store["languages"][language]
    rows = []
    for key in lang["order"]:
        item = lang["items"][key]
        rows.append({field: copy.deepcopy(item.get(field)) for field in (
            "sheet", "row", "identifier_cell", "text_cell", "trigger_id", "filename", "raw_chinese", "text",
            "raw_text", "pronunciation", "notes", "override_reason", "issues", "ready", "user_edited", "text_revision", "status")})
    return {"schema_version": 1, "project_id": store["project_id"], "language": language,
            "sources": copy.deepcopy(store["sources"]), "rows": rows,
            "stats": {"total": len(rows), "ready": sum(bool(r["ready"]) for r in rows),
                      "pending": sum(not r["ready"] for r in rows),
                      "completed": sum(r["status"] == "completed" for r in rows)}}


def write_mapping_manifest(store, destination, language="zh"):
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    manifest = mapping_manifest(store, language)
    write_json(destination / "air_mapping.json", manifest)
    columns = ("sheet", "row", "identifier_cell", "text_cell", "trigger_id", "filename", "raw_chinese", "text",
               "raw_text", "pronunciation", "notes", "override_reason", "issues", "ready", "user_edited", "text_revision", "status")
    with (destination / "air_mapping.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, columns)
        writer.writeheader()
        for row in manifest["rows"]:
            writer.writerow(dict(row, issues="；".join(row.get("issues") or [])))
    return manifest


def get_air_lyrics_path(project_path, language="zh", project_name=""):
    """Return the remembered table path, or a project-owned language-specific default."""
    _language(language)
    project = Path(project_path).resolve()
    store = load_air_store(project)
    saved = store.get("lyrics_files", {}).get(language, {}).get("path")
    if saved:
        path = Path(saved)
        return contained_path(project, project / path) if not path.is_absolute() else path.resolve()
    if not project_name and (project_descriptor_path(project)).is_file():
        project_name = read_json(project_descriptor_path(project)).get("name", "")
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(project_name or project.name)).strip(" .")[:100] or "空战台词"
    return lyrics_directory(project, language) / f"{name}_{LYRICS_WORKBOOK_TITLE}_空战_{language}.xlsx"


def _sheet_xml(values, widths):
    """One plain editable worksheet; user text is always a string, never a formula."""
    namespace = _NS["s"]
    def tag(name):
        return "{" + namespace + "}" + name
    sheet = ET.Element(tag("worksheet"))
    ET.SubElement(sheet, tag("dimension"), ref="A1:%s%s" % (chr(64 + len(widths)), len(values)))
    views = ET.SubElement(sheet, tag("sheetViews"))
    view = ET.SubElement(views, tag("sheetView"), workbookViewId="0")
    ET.SubElement(view, tag("pane"), ySplit="1", topLeftCell="A2", activePane="bottomLeft", state="frozen")
    ET.SubElement(sheet, tag("sheetFormatPr"), defaultRowHeight="30")
    cols = ET.SubElement(sheet, tag("cols"))
    for index, width in enumerate(widths, 1):
        ET.SubElement(cols, tag("col"), min=str(index), max=str(index), width=str(width), customWidth="1")
    data = ET.SubElement(sheet, tag("sheetData"))
    for number, row in enumerate(values, 1):
        element = ET.SubElement(data, tag("row"), r=str(number))
        for index, value in enumerate(row):
            cell = ET.SubElement(element, tag("c"), r=chr(65 + index) + str(number), t="inlineStr", s="1" if number == 1 else "2")
            inline = ET.SubElement(cell, tag("is"))
            text = ET.SubElement(inline, tag("t"), {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
            text.text = str(value if value is not None else "")
    if len(widths) == 7:
        ET.SubElement(sheet, tag("autoFilter"), ref="A1:G%s" % len(values))
    return ET.tostring(sheet, encoding="utf-8", xml_declaration=True)


def _write_lyrics_workbook(path, store, language, project_name):
    lang = store["languages"][language]
    rows = [lang["items"][key] for key in lang["order"]]
    values = [LYRICS_COLUMNS] + [(row["trigger_id"], row["filename"], language, row["text"],
        row.get("raw_text", row.get("raw_chinese", "")), row.get("pronunciation", ""), row.get("notes", "")) for row in rows]
    explanation = [("格式", LYRICS_FORMAT), ("版本", str(LYRICS_VERSION)), ("语言", language),
        ("来源项目ID", store["project_id"]), ("项目名称", project_name),
        ("编辑规则", "每个触发只有一条生成文本；原文、读音、备注不会参与合成。"),
        ("必需列", "、".join(LYRICS_COLUMNS)), ("空文本", "保留为待确认，不能生成；不会静默丢弃。"),
        ("稳定身份", "以触发键关联，不依赖行号；可调整行顺序。"),
        ("声音与模型", "本表仅包含台词及映射，不包含参考音频、模型、剪辑或生成结果。")]
    content_types = ('<?xml version="1.0" encoding="UTF-8"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
    workbook = ('<?xml version="1.0" encoding="UTF-8"?><workbook xmlns="' + _NS["s"] + '" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets>'
        '<sheet name="台词" sheetId="1" r:id="rId1"/><sheet name="说明" sheetId="2" r:id="rId2"/></sheets></workbook>')
    relationships = ('<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>')
    styles = ('<?xml version="1.0" encoding="UTF-8"?><styleSheet xmlns="' + _NS["s"] + '">'
        '<fonts count="2"><font><sz val="11"/><name val="Microsoft YaHei"/></font>'
        '<font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Microsoft YaHei"/></font></fonts>'
        '<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE98732"/><bgColor indexed="64"/></patternFill></fill></fills>'
        '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="49" fontId="1" fillId="2" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="center" wrapText="1"/></xf>'
        '<xf numFmtId="49" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment vertical="top" wrapText="1"/></xf></cellXfs>'
        '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as book:
        book.writestr("[Content_Types].xml", content_types)
        book.writestr("_rels/.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship '
            'Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        book.writestr("xl/workbook.xml", workbook)
        book.writestr("xl/_rels/workbook.xml.rels", relationships)
        book.writestr("xl/styles.xml", styles)
        book.writestr("xl/worksheets/sheet1.xml", _sheet_xml(values, (30, 34, 12, 55, 60, 45, 55)))
        book.writestr("xl/worksheets/sheet2.xml", _sheet_xml(explanation, (20, 100)))


def _same_file(left, right):
    left, right = Path(left).resolve(), Path(right).resolve()
    if left == right:
        return True
    try:
        return left.is_file() and right.is_file() and os.path.samefile(str(left), str(right))
    except OSError:
        return False


def _publish_new_lyrics(source, target):
    try:
        os.link(str(source), str(target))
    except OSError as exc:
        # Windows rename refuses existing destinations, and supports FAT/network
        # volumes without hard links. Never turn a raced-in file into replace().
        if os.name != "nt" or isinstance(exc, FileExistsError) or getattr(exc, "winerror", None) not in (1, 50, 87):
            raise
        os.rename(str(source), str(target))


def _protect_lyrics_destination(project, store, language, destination):
    if destination.suffix.lower() != ".xlsx" or destination.is_dir():
        raise ValueError("保存路径必须为 .xlsx 文件")
    managed = store.get("lyrics_files", {}).get(language, {}).get("path")
    managed = (project / managed).resolve() if managed and not Path(managed).is_absolute() else Path(managed).resolve() if managed else None
    for source in store.get("sources", []):
        if source.get("path") and _same_file(destination, source["path"]):
            own_table = (managed is not None and _same_file(destination, managed)
                         and source.get("format") == LYRICS_FORMAT and source.get("origin_project_id") == store["project_id"])
            if not own_table:
                raise ValueError("不能覆盖用户导入的原始台词表，请另存为新文件：" + str(destination))
    protected = [root for root in protected_project_roots(project) if root != project / "台词"]
    protected.append(project / "台词/导入原表")
    if any(destination == root.resolve() or root.resolve() in destination.parents for root in protected):
        raise ValueError("台词表不能覆盖音频、模型、处理缓存或第三方资源目录")
    from .tool_paths import get_tool_paths
    application_resources = get_tool_paths().protected_directories(("tool", ".venv", "voicepack_backend", "voicepack_ui", ".git", ".codex", ".agents", ".aws"))
    if any(root.resolve() in destination.parents for root in application_resources):
        raise ValueError("台词表不能保存到程序源码、运行环境或第三方资源目录")


@project_writer('project_path')
def write_air_lyrics(project_path, language="zh", destination=None, project_name="", replace=False, expected_target_sha=None,
                     *, remember_path=True):
    """Snapshot latest saved edits and atomically publish a round-trip checked XLSX.

    Existing targets require explicit replacement AND their currently observed SHA.
    Source workbooks are protected. A failed index commit restores the old target.
    """
    _language(language)
    project = Path(project_path).resolve()
    destination = Path(destination).resolve() if destination is not None else get_air_lyrics_path(project, language, project_name)
    temporary, backup, published_sha = None, None, None
    with _lock(project_record(project, STORE_NAME)), _lock(destination):
        store = load_air_store(project)
        _protect_lyrics_destination(project, store, language, destination)
        rows = [store["languages"][language]["items"][key] for key in store["languages"][language]["order"]]
        problems = _mapping_structure(rows, language)
        if problems:
            raise ValueError("当前台词表不能保存：\n" + "\n".join("%s：%s" % (p["cell"], p["message"]) for p in problems))
        for source in store.get("sources", []):
            if source.get("language", "zh") == language and source.get("path") and _same_file(destination, source["path"]):
                # Protected originals were rejected above; managed files still need identity checks below.
                if not expected_target_sha:
                    raise ValueError("目标台词表身份未确认，请重新读取后保存")
        exists = destination.exists()
        if exists and (not destination.is_file() or not replace or not expected_target_sha):
            raise FileExistsError("台词表已存在，请确认替换并保留备份：" + str(destination))
        old_sha = file_hash(destination) if exists else None
        if expected_target_sha and old_sha != expected_target_sha:
            raise ValueError("目标台词表已改变，本次未覆盖，请重新确认")
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, name = tempfile.mkstemp(prefix="." + destination.stem + "-", suffix=".xlsx", dir=str(destination.parent))
        os.close(descriptor)
        temporary = Path(name)
        try:
            _write_lyrics_workbook(temporary, store, language, project_name or project.name)
            with temporary.open("r+b") as handle:
                handle.flush()
                os.fsync(handle.fileno())
            mapping = read_air_mapping(temporary, language=language)
            expected = [(r["trigger_id"], r["filename"], language, r["text"], r.get("raw_text", r.get("raw_chinese", "")),
                         r.get("pronunciation", ""), r.get("notes", "")) for r in rows]
            actual = [(r["trigger_id"], r["filename"], r["language"], r["text"], r["raw_text"], r["pronunciation"], r["notes"])
                      for r in mapping["rows"]]
            if mapping["structural_errors"] or expected != actual:
                raise ValueError("保存后的台词表往返核验失败，目标未修改")
            published_sha = file_hash(temporary)
            if exists:
                backup_dir = destination.parent / ".vocalis-lyrics-backups"
                backup_dir.mkdir(exist_ok=True)
                backup = backup_dir / (destination.stem + "-" + uuid.uuid4().hex + ".xlsx")
                with destination.open("rb") as source, backup.open("xb") as target:
                    shutil.copyfileobj(source, target)
                    target.flush()
                    os.fsync(target.fileno())
                if file_hash(backup) != old_sha or not destination.is_file() or file_hash(destination) != old_sha:
                    raise ValueError("目标台词表在保存期间已改变，本次未覆盖")
                os.replace(str(temporary), str(destination))
            else:
                _publish_new_lyrics(temporary, destination)
            result = {"path": str(destination), "sha256": published_sha, "backup_path": str(backup) if backup else "",
                      "language": language, "stats": mapping["stats"], "format": LYRICS_FORMAT,
                      "format_version": LYRICS_VERSION}
            if not remember_path:
                return {**result, "store": store}
            try:
                saved_path = destination.relative_to(project).as_posix()
            except ValueError:
                saved_path = str(destination)
            store.setdefault("lyrics_files", {})[language] = {"path": saved_path, "sha256": published_sha,
                "format": LYRICS_FORMAT, "format_version": LYRICS_VERSION, "language": language,
                "origin_project_id": store["project_id"], "saved_at": utc_now()}
            try:
                store = save_air_store(project, store)
            except Exception:
                if destination.is_file() and file_hash(destination) == published_sha:
                    if backup is None:
                        destination.unlink()
                    else:
                        shutil.copyfile(backup, temporary)
                        os.replace(str(temporary), str(destination))
                raise
            return {**result, "store": store}
        finally:
            if temporary is not None and temporary.exists():
                temporary.unlink()
