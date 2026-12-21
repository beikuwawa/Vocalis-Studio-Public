"""Versioned land slots and reusable A/B/C lyrics workbooks; no Qt/models.

Commander slots in production follow the 11.27 med/high asset inventory.
The confirmed workbook supplies matching rows, stable IDs and family membership.
Export parts describe application output layout.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import posixpath
import re
import shutil
import tempfile
import uuid
import zipfile
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType
from xml.etree import ElementTree as ET

from .air_voicepack import _xlsx_cells, _parse_xlsx_xml, _publish_new_lyrics, validate_filename
from .project_paths import LAND_LYRICS_TEMPLATE
from .storage import file_hash, retry_on_transient_handle

TEMPLATE_ID = "VocalisStudio.LandLyrics"
TEMPLATE_VERSION = 15
TEMPLATE_REVISION = "20261127-commander-assets"
SEPTEMBER_TEMPLATE_VERSION = 14
_SEPTEMBER_REVISION = "september-fmod-20261126"
LEGACY_TEMPLATE_VERSION = 13
_LEGACY_REVISION = "user-confirmed-local-20261021"
SOURCE_SHA256 = "e8d638d84b53da0c76f5fb967b3ded13d60f7c9fb2c5e02e10db8d15f8d13e66"
_LEGACY_CONTENT_SHA256 = "5ebcc29f30bcdd0037ded5cded1a1daf8b9bede179cc066d3b48b61c17fc8742"
_SEPTEMBER_CONTENT_SHA256 = "22ed411f8be75224d2bdfbf8ac3466e25f6c6839151e40b10702e7657de7a34d"
CONTENT_SHA256 = _LEGACY_CONTENT_SHA256
WORKBOOK_FORMAT = "VocalisStudio.LandLyrics.Workbook"
SHEET_NAME = "台词填写总表"
COLUMNS = ("触发文件名", "触发中文说明", "用户台词")
ROLES = ("artillery", "aviation", "chief_m", "commander", "driver", "gunner", "loader")
GROUP_LABELS = ROLES + ("信息", "态势")
GROUP_COUNTS = (32, 3, 31, 239, 146, 102, 75, 409, 66)
_SEPTEMBER_GROUP_COUNTS = (32, 3, 31, 248, 146, 102, 75, 409, 66)
_COMMANDER = "crew:commander"
_COMMANDER_PREFIX = "voice_message_commander_"
_SEPTEMBER_FAMILIES = (
    ("night_vision_off", ("v1", "v2", "v3"), "关闭夜视仪"),
    ("night_vision_on", ("v1", "v2", "v3"), "开启夜视仪"),
    ("target_prem", ("v1", "v2"), "target_prem"),
)
_SHOVEL_FIRST = _COMMANDER_PREFIX + "shovel_off_v2_1"
_SHOVEL_TAIL = (_COMMANDER_PREFIX + "shovel_off_v2_2", _COMMANDER_PREFIX + "shovel_off_v2_3")
_SEPTEMBER_STEMS = (_SHOVEL_FIRST, *(_COMMANDER_PREFIX + name + "_" + version
    for name, versions, _ in _SEPTEMBER_FAMILIES for version in versions))
_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_CATEGORIES = {**{role: "crew:" + role for role in ROLES}, "信息": "information",
               "态势播报": "situation", "态势": "situation", "additional_01": "additional_01"}
_FORM = Path(__file__).resolve().parents[1] / "voicepack_ui" / "assets" / LAND_LYRICS_TEMPLATE


def _xml_part(book, name):
    if book.getinfo(name).file_size > 20 * 1024 * 1024:
        raise ValueError("台词表 XML 部件过大：" + name)
    return _parse_xlsx_xml(book.read(name), name)


def _related_parts(book, name):
    folder, filename = posixpath.split(name)
    rel = posixpath.join(folder, "_rels", filename + ".rels")
    if rel not in book.namelist():
        return {}
    return {r.get("Id"): posixpath.normpath(posixpath.join(folder, r.get("Target", ""))).lstrip("/")
            for r in _xml_part(book, rel) if r.get("TargetMode") != "External"}


def _sheet_parts(book):
    wb = _xml_part(book, "xl/workbook.xml")
    parts = _related_parts(book, "xl/workbook.xml")
    return wb, {s.get("name"): parts[s.get(_REL)] for s in wb.findall(f"{{{_NS}}}sheets/{{{_NS}}}sheet")}


def _col_number(label):
    n = 0
    for letter in label:
        n = n * 26 + ord(letter) - 64
    return n


def _col_label(n):
    label = ""
    while n:
        n, digit = divmod(n - 1, 26)
        label = chr(65 + digit) + label
    return label


def _roster_table(book, wb, first_part):
    formulas = {(n.text or "").strip().lstrip("=") for n in wb.findall(f".//{{{_NS}}}definedName")}
    if not formulas:
        return None
    links = _related_parts(book, first_part)
    for ref in _xml_part(book, first_part).findall(f".//{{{_NS}}}tablePart"):
        part = links.get(ref.get(_REL))
        if not part or part not in book.namelist():
            continue
        table = _xml_part(book, part)
        cols = [c.get("name") for c in table.findall(f".//{{{_NS}}}tableColumn")]
        header = "说话人名称"
        if header not in cols or not any(f"{table.get(attr)}[{header}]" in formulas
                                         for attr in ("displayName", "name")):
            continue
        start, end = table.get("ref", "").replace("$", "").split(":")
        left, top = re.fullmatch(r"([A-Z]+)([0-9]+)", start).groups()
        bottom = int(re.search(r"[0-9]+$", end)[0])
        column = _col_label(_col_number(left) + cols.index(header))
        first = int(top) + int(table.get("headerRowCount", 1))
        last = bottom - int(table.get("totalsRowCount", 0))
        return part, column, first, last
    return None


def read_land_speaker_roster(path):
    """Read the visible first-sheet roster, including cells saved without Excel table metadata."""
    names, _ = _xlsx_cells(path)
    if not names:
        return []
    with zipfile.ZipFile(path) as book:
        wb, sheets = _sheet_parts(book)
        table = _roster_table(book, wb, sheets[names[0]])
    _, cells = _xlsx_cells(path, names[0])
    if table:
        _, column, first, _ = table
    elif cells.get("B5", {}).get("value", "").strip() == "说话人名称":
        column, first = "B", 6
    else:
        return []
    values = []
    for coord, cell in cells.items():
        match = re.fullmatch(column + r"(\d+)", coord)
        if match and first <= int(match[1]):
            if cell["formula"]:
                raise ValueError(f"{names[0]} {coord} 的说话人必须填写文字")
            name = cell["value"].strip()
            if name:
                values.append((int(match[1]), name))
    return list(dict.fromkeys(name for _, name in sorted(values)))


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def land_item_id(group_id, stem):
    """Stable identity uses exact group/stem bytes, never Excel row numbers."""
    return _digest(group_id + "\0" + stem)


def _group(label):
    if not isinstance(label, str) or label not in GROUP_LABELS:
        raise ValueError("未知陆战分组标题：" + str(label))
    section = "crew" if label in ROLES else {"信息": "information", "态势": "situation"}[label]
    return {"group_id": "crew:" + label if section == "crew" else section,
            "section": section, "label": label, "role": label if section == "crew" else None,
            "export_parts": ["crew", label] if section == "crew" else [section], "item_ids": []}


def _text(value, label):
    if not isinstance(value, str) or len(value) > 32767 or re.search(
        r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffd-\uffff]", value
    ):
        raise ValueError(label + "含无效文本或超过单元格长度限制")
    return value


def _content_hash(value):
    payload = {key: value[key] for key in ("groups", "items", "families")}
    return _digest(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def _insert_september_slots(groups, items, added):
    commander = next(group for group in groups if group["group_id"] == _COMMANDER)
    order = commander["item_ids"]
    following = {land_item_id(_COMMANDER, stem) for stem in _SHOVEL_TAIL}
    last = order[-1]
    first, *other = added
    order.insert(next(i for i, key in enumerate(order) if key in following), first["item_id"])
    order.extend(row["item_id"] for row in other)
    items.insert(next(i for i, row in enumerate(items) if row["item_id"] in following), first)
    after = next(i for i, row in enumerate(items) if row["item_id"] == last) + 1
    items[after:after] = other


def _extend_september_template(template):
    """Preserve the tool workflow's existing September slot inventory."""
    groups, items, families = (template[field] for field in ("groups", "items", "families"))
    shovel = next((family for family in families if family["group_id"] == _COMMANDER
                   and family["source_key"] == _COMMANDER_PREFIX + "shovel_off"), None)
    if not shovel or not all(stem in shovel["stems"] for stem in _SHOVEL_TAIL):
        raise ValueError("陆战旧模板缺少 shovel_off 槽位，未迁移")

    def slot(stem, description, family_id):
        return {"item_id": land_item_id(_COMMANDER, stem), "group_id": _COMMANDER,
                "section": "crew", "stem": stem, "filename": stem + ".wav",
                "description": description, "text": "", "family_id": family_id}

    first = slot(_SHOVEL_FIRST, "关闭推土铲", shovel["family_id"])
    position = next(i for i, stem in enumerate(shovel["stems"]) if stem in _SHOVEL_TAIL)
    shovel["stems"].insert(position, first["stem"])
    shovel["member_ids"].insert(position, first["item_id"])
    added = [first]
    for name, variants, description in _SEPTEMBER_FAMILIES:
        key = _COMMANDER_PREFIX + name
        identifier = _digest(_COMMANDER + "\0family\0" + key)
        slots = [slot(key + "_" + variant, description, identifier) for variant in variants]
        families.append({"family_id": identifier, "group_id": _COMMANDER, "source_key": key,
                         "policy_source": _SEPTEMBER_REVISION, "stems": [row["stem"] for row in slots],
                         "member_ids": [row["item_id"] for row in slots]})
        added.extend(slots)
    _insert_september_slots(groups, items, added)
    template.update(version=SEPTEMBER_TEMPLATE_VERSION, template_revision=_SEPTEMBER_REVISION,
                    content_sha256=_content_hash(template))
    return template


@lru_cache(maxsize=1)
def retired_commander_ids():
    return frozenset(land_item_id(_COMMANDER, stem) for stem in _SEPTEMBER_STEMS)


def extend_land_template(template, *, tools=False):
    """Project a validated template onto the inventory of its workflow."""
    if tools:
        if template["version"] == SEPTEMBER_TEMPLATE_VERSION:
            return template
        return _extend_september_template(template)
    if template["version"] == TEMPLATE_VERSION:
        return template
    if template["version"] == SEPTEMBER_TEMPLATE_VERSION:
        removed = retired_commander_ids()
        commander = next(group for group in template["groups"] if group["group_id"] == _COMMANDER)
        commander["item_ids"] = [key for key in commander["item_ids"] if key not in removed]
        template["items"] = [item for item in template["items"] if item["item_id"] not in removed]
        for family in template["families"]:
            if family["group_id"] == _COMMANDER and removed.intersection(family["member_ids"]):
                kept = [(key, stem) for key, stem in zip(family["member_ids"], family["stems"])
                        if key not in removed]
                family["member_ids"] = [key for key, _ in kept]
                family["stems"] = [stem for _, stem in kept]
        template["families"] = [family for family in template["families"] if family["member_ids"]]
        if "omitted_item_ids" in template:
            template["omitted_item_ids"] = [key for key in template["omitted_item_ids"] if key not in removed]
    template.update(version=TEMPLATE_VERSION, template_revision=TEMPLATE_REVISION,
                    content_sha256=_content_hash(template))
    return template


def validate_land_template(value):
    """Validate record identity and exact membership without rewriting anything."""
    if (not isinstance(value, dict) or value.get("template_id") != TEMPLATE_ID
            or value.get("version") not in (LEGACY_TEMPLATE_VERSION, SEPTEMBER_TEMPLATE_VERSION, TEMPLATE_VERSION)):
        raise ValueError("不支持的陆战台词格式或版本")
    groups, items, families = (value.get(key) for key in ("groups", "items", "families"))
    if not all(isinstance(rows, list) for rows in (groups, items, families)):
        raise ValueError("陆战分组、槽位或家族记录无效")
    counts = _SEPTEMBER_GROUP_COUNTS if value["version"] == SEPTEMBER_TEMPLATE_VERSION else GROUP_COUNTS
    if len(groups) != len(GROUP_LABELS) or len(items) != sum(counts):
        raise ValueError("陆战台词模板第 %s 版应包含 %s 组、%s 个槽位" %
                         (value["version"], len(GROUP_LABELS), sum(counts)))
    by_group, by_id, filenames = {}, {}, set()
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("陆战分组记录无效")
        expected = _group(group.get("label", ""))
        if any(group.get(key) != expected[key] for key in ("group_id", "section", "role", "export_parts")):
            raise ValueError("陆战分组身份或输出布局不一致")
        if group["group_id"] in by_group or not isinstance(group.get("item_ids"), list):
            raise ValueError("陆战分组重复或顺序索引无效")
        by_group[group["group_id"]] = group
    expected_counts = {_group(label)["group_id"]: count for label, count in zip(GROUP_LABELS, counts)}
    if set(by_group) != set(expected_counts):
        raise ValueError("陆战分组不完整")
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("陆战槽位记录无效")
        group_id, stem = item.get("group_id"), item.get("stem")
        if group_id not in by_group or not isinstance(stem, str) or not stem:
            raise ValueError("陆战槽位缺少分组或稳定触发名")
        validate_filename(stem + ".wav")
        if item.get("filename") != stem + ".wav" or item.get("item_id") != land_item_id(group_id, stem):
            raise ValueError("陆战槽位 ID/文件名与精确触发名不一致：" + stem)
        if item.get("section") != by_group[group_id]["section"]:
            raise ValueError("陆战槽位跨分区：" + stem)
        if item["item_id"] in by_id or item["filename"].casefold() in filenames:
            raise ValueError("陆战槽位 ID 或文件名重复：" + stem)
        _text(item.get("description"), stem + "说明")
        _text(item.get("text"), stem + "台词")
        by_id[item["item_id"]] = item
        filenames.add(item["filename"].casefold())
    for group_id, group in by_group.items():
        order = group["item_ids"]
        expected = {item["item_id"] for item in items if item["group_id"] == group_id}
        if len(order) != expected_counts[group_id] or len(order) != len(set(order)) or set(order) != expected:
            raise ValueError("陆战分组槽位缺失、重复或跨组：" + group_id)
    if value["version"] == TEMPLATE_VERSION:
        actual = {item["filename"] for item in items if item["group_id"] == _COMMANDER}
        if actual != set(commander_audio_names().values()):
            raise ValueError("车长槽位与 11.27 官方素材名单不一致")
    used, family_ids = set(), set()
    for family in families:
        if not isinstance(family, dict) or family.get("group_id") not in by_group:
            raise ValueError("陆战家族分组无效")
        family_id, members, stems = family.get("family_id"), family.get("member_ids"), family.get("stems")
        if not isinstance(family_id, str) or family_id in family_ids or not isinstance(members, list) or not members:
            raise ValueError("陆战家族 ID 重复或成员为空")
        if len(members) != len(set(members)) or used.intersection(members):
            raise ValueError("陆战家族成员重复")
        if not isinstance(stems, list) or len(stems) != len(members):
            raise ValueError("陆战家族触发名与成员不一致")
        for member, stem in zip(members, stems):
            item = by_id.get(member)
            if not item or item["stem"] != stem or item["group_id"] != family["group_id"] or item.get("family_id") != family_id:
                raise ValueError("陆战家族包含未知或跨组槽位")
        family_ids.add(family_id)
        used.update(members)
    if used != set(by_id):
        raise ValueError("陆战家族未完整覆盖槽位")
    return value


@lru_cache(maxsize=1)
def _bundled_template():
    path = Path(__file__).with_name("data") / "land_lyrics_v13.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("陆战随附槽位模板缺失或损坏：" + str(exc)) from exc
    validate_land_template(value)
    if (value.get("version") != LEGACY_TEMPLATE_VERSION or value.get("source_kind") != "user-confirmed-local"
            or value.get("source_sha256") != SOURCE_SHA256 or value.get("template_revision") != _LEGACY_REVISION
            or value.get("content_sha256") != _LEGACY_CONTENT_SHA256
            or _content_hash(value) != _LEGACY_CONTENT_SHA256 or any(item["text"] for item in value["items"])):
        raise ValueError("陆战随附槽位模板身份或内容校验失败")
    return value


@lru_cache(maxsize=1)
def commander_audio_names():
    """Exact 11.27 med/high commander basenames, confirmed against the bundled rows."""
    return MappingProxyType({row["stem"].casefold(): row["filename"] for row in _bundled_template()["items"]
                             if row["group_id"] == _COMMANDER})


def load_default_land_template(*, tools=False):
    """Return an editable template; keep the bundled authority private and immutable to callers."""
    extended = extend_land_template(copy.deepcopy(_bundled_template()), tools=tools)
    if extended["content_sha256"] != (_SEPTEMBER_CONTENT_SHA256 if tools else CONTENT_SHA256):
        raise ValueError("陆战槽位内容与模板版本不一致")
    return validate_land_template(extended)


def land_template_from_store(store, *, project_config=None):
    """Save committed C text; runtime audio/state never enters a lyrics table."""
    if not isinstance(store, dict) or not store.get("initialized"):
        raise ValueError("陆战台词尚未载入，不能保存空表冒充成功")
    value = load_default_land_template(tools=store.get("template", {}).get("version") == SEPTEMBER_TEMPLATE_VERSION)
    rows = store.get("items", {})
    if set(rows) != {item["item_id"] for item in value["items"]}:
        raise ValueError("陆战项目槽位缺失或包含未知条目，未保存不完整台词表")
    if project_config is not None:
        from .land_voicepack import land_text_for
        names = {s["id"]: s["name"] for s in project_config["speakers"]}
        default = ((project_config.get("lyrics") or {}).get("default_speaker_id")
                   or next(iter(names), ""))
        language = project_config.get("language") or "zh"
        value.update(speaker_roster=list(names.values()), speaker_assignments={}, notes={})
    for item in value["items"]:
        row = rows[item["item_id"]]
        for field in ("group_id", "section", "stem", "filename", "description", "family_id"):
            if row.get(field) != item[field]:
                raise ValueError("陆战槽位映射已改变：" + item["stem"])
        entry = row
        if project_config is not None:
            bound = row.get("speaker_bindings", {}).get(language)
            speaker = bound or default
            if bound:
                if bound not in names:
                    raise ValueError(item["stem"] + " 绑定的说话人已不在项目中")
                value["speaker_assignments"][item["item_id"]] = names[bound]
            entry = land_text_for(row, speaker, language)
            note = row.get("speaker_notes", {}).get(speaker, {}).get(language, "")
            if note:
                value["notes"][item["item_id"]] = _text(note, item["stem"] + "注释")
        item["text"] = _text(entry.get("text"), item["stem"] + "台词")
    value["content_sha256"] = _content_hash(value)
    return validate_land_template(value)


def parse_land_import(path, expected_sha256=None, *, groups=("crew", "radio"), tools=False):
    """Read dialogue and optional notes by named columns and display category."""
    from .land_display_groups import display_category

    path = Path(path)
    digest = file_hash(path)
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("所选台词表已改变，请重新预览")
    sheets, _ = _xlsx_cells(path)
    categories = _CATEGORIES
    selected = [name for name in sheets if name in categories]
    combined = not selected and SHEET_NAME in sheets
    if not selected and not combined:
        raise ValueError("未找到陆战分类子表或台词填写总表")
    parsed = load_default_land_template(tools=tools)
    index = {}
    for row in parsed["items"]:
        category = display_category(row)
        for key in (row["stem"], row["filename"]):
            index[category, key.casefold()] = row["item_id"]
            if combined:
                # The published single-sheet format kept additional_01 under 信息.
                index[row["group_id"], key.casefold()] = row["item_id"]
    texts, conflicts = {}, set()
    notes, note_conflicts = {}, set()
    roster = [] if tools else read_land_speaker_roster(path)
    valid_names = set(roster)
    assignments, speaker_errors = {}, []
    speaker_rows, invalid_speakers = set(), set()
    has_speaker_column = False
    counts = {"blank": 0, "unmatched": 0, "conflict": 0}
    for sheet in ([SHEET_NAME] if combined else selected):
        if not combined and ("crew" if categories[sheet].startswith("crew:") else "radio") not in groups:
            continue
        _, cells = _xlsx_cells(path, sheet)
        rows = {}
        for coord, cell in cells.items():
            match = re.fullmatch(r"([A-Z]+)([1-9][0-9]*)", coord or "")
            if match and (cell["value"] or cell["formula"]):
                rows.setdefault(int(match[2]), {})[match[1]] = cell
        columns = {}
        category = categories.get(sheet)
        for number, cells_by_col in sorted(rows.items()):
            if not columns:
                header = {}
                for col, cell in cells_by_col.items():
                    title = cell["value"].strip()
                    if title in ("触发文件名", "用户台词", "注释", "说话人"):
                        if title in header:
                            raise ValueError(f"{sheet} 第 {number} 行存在重复的「{title}」表头")
                        header[title] = col
                if "触发文件名" in header and "用户台词" in header:
                    columns = header
                    if tools:  # A tool project has one internal audio owner, never a model roster.
                        header.pop("说话人", None)
                    has_speaker_column |= "说话人" in header
                continue
            key_cell = cells_by_col.get(columns["触发文件名"], {})
            text_cell = cells_by_col.get(columns["用户台词"], {})
            note_cell = cells_by_col.get(columns.get("注释"), {})
            speaker_cell = cells_by_col.get(columns.get("说话人"), {})
            speaker = speaker_cell.get("value", "").strip()
            note = note_cell.get("value", "")
            key, text = key_cell.get("value", "").strip(), text_cell.get("value", "")
            if combined and key in categories:
                category = categories[key]
                continue
            if combined and any(cell["value"] == "分组标题" for cell in cells_by_col.values()):
                labels = [cell["value"] for cell in cells_by_col.values() if cell["value"] in categories]
                if len(labels) == 1:
                    category = categories[labels[0]]
                    continue
            if not any((key, text.strip(), text_cell.get("formula"), note.strip(), speaker, speaker_cell.get("formula"))):
                continue
            if combined and category and ("crew" if category.startswith("crew:") else "radio") not in groups:
                continue
            identifier = index.get((category, key.casefold()))
            if identifier is None and category == _COMMANDER:
                identifier = index.get((category, os.path.splitext(key)[0].casefold()))
            if not identifier:
                counts["unmatched"] += 1
                continue
            if "说话人" in columns:
                speaker_rows.add(identifier)
                problem = ""
                if speaker_cell.get("formula"):
                    problem = "说话人不能填写公式"
                elif speaker and speaker not in valid_names:
                    problem = f"「{speaker}」不在首页说话人名单内"
                elif speaker and assignments.get(identifier, speaker) != speaker:
                    problem = f"同一条目重复填写了「{assignments[identifier]}」和「{speaker}」"
                if problem:
                    invalid_speakers.add(identifier)
                    speaker_errors.append({"sheet": sheet, "row": number, "item_id": identifier, "name": speaker,
                                           "message": f"{sheet} 第 {number} 行（{key}）：{problem}"})
                    continue
                if speaker:
                    assignments[identifier] = speaker
            if note.strip() and not note_cell.get("formula"):
                if identifier not in notes:
                    notes[identifier] = _text(note, f"{sheet} 第 {number} 行注释")
                elif notes[identifier] != note:
                    note_conflicts.add(identifier)
            if text_cell.get("formula"):
                counts["unmatched"] += 1
            elif not text.strip():
                counts["blank"] += 1
            elif identifier not in texts:
                texts[identifier] = _text(text, f"{sheet} 第 {number} 行用户台词")
            elif texts[identifier] != text:
                conflicts.add(identifier)
        if not columns:
            raise ValueError(f"{sheet} 缺少「触发文件名」或「用户台词」表头")
    counts["conflict"] = len(conflicts | note_conflicts | invalid_speakers)
    for identifier in conflicts | invalid_speakers:
        texts.pop(identifier, None)
    for identifier in note_conflicts | invalid_speakers:
        notes.pop(identifier, None)
    for identifier in conflicts | note_conflicts | invalid_speakers:
        assignments.pop(identifier, None)
        speaker_rows.discard(identifier)
    for row in parsed["items"]:
        if row["item_id"] in texts:
            row["text"] = texts[row["item_id"]]
    parsed.update(source_sha256=digest, source_path=str(path.resolve()), source_kind="user-workbook",
                  workbook_format="dialogue-import", import_counts=counts, notes=notes,
                  speaker_roster=roster, speaker_assignments=assignments, speaker_errors=speaker_errors,
                  has_speaker_column=has_speaker_column, speaker_column_item_ids=sorted(speaker_rows),
                  omitted_item_ids=[row["item_id"] for row in parsed["items"] if row["item_id"] not in texts])
    parsed["content_sha256"] = _content_hash(parsed)
    if file_hash(path) != digest:
        raise ValueError("台词表在读取期间已改变，请重试")
    return parsed


def parse_land_workbook(path, expected_sha256=None, *, tools=False):
    """Read the real header/title structure, retaining exact A/B/C text.

    A saved table may reorder members within a group. Unknown/missing/duplicate
    slots or group ownership changes are errors, not silently discarded rows.
    """
    path = Path(path)
    before = file_hash(path)
    if expected_sha256 is not None and before != expected_sha256:
        raise ValueError("陆战台词表 SHA256 与预期不一致")
    sheet_names, cells = _xlsx_cells(path, SHEET_NAME)
    workbook_format = "source-workbook"
    declared_version = ""
    if "说明" in sheet_names:
        _, info = _xlsx_cells(path, "说明")
        if info.get("B1", {}).get("value") == WORKBOOK_FORMAT:
            declared_version = info.get("B2", {}).get("value")
            if (declared_version not in (str(LEGACY_TEMPLATE_VERSION), str(SEPTEMBER_TEMPLATE_VERSION), str(TEMPLATE_VERSION))
                    or info.get("B3", {}).get("value") != SOURCE_SHA256):
                raise ValueError("保存表版本或槽位来源不一致")
            workbook_format = WORKBOOK_FORMAT
    authority = load_default_land_template(tools=tools)
    groups, items, seen, current, header_seen = [], [], set(), None, False
    rows = sorted({int(re.sub("[^0-9]", "", coordinate)) for coordinate in cells})
    for row in rows:
        values = []
        for column in "ABC":
            cell = cells.get(column + str(row), {})
            if cell.get("formula"):
                raise ValueError("第 %s 行 %s 列含公式，不能作为固定台词" % (row, column))
            values.append(_text(cell.get("value", ""), "第 %s 行 %s 列" % (row, column)))
        stem, description, text = values
        if not any(values):
            continue
        if tuple(values) == COLUMNS:
            if header_seen or groups:
                raise ValueError("台词表表头重复或位置无效")
            header_seen = True
            continue
        if not header_seen:
            raise ValueError("缺少触发文件名／触发中文说明／用户台词表头")
        if description == "分组标题":
            if text:
                raise ValueError("分组标题不能包含用户台词：第 %s 行" % row)
            current = _group(stem)
            if any(group["group_id"] == current["group_id"] for group in groups):
                raise ValueError("分组标题重复：" + stem)
            groups.append(current)
            continue
        if current is None or not stem:
            raise ValueError("第 %s 行缺少分组标题或触发名" % row)
        item_id = land_item_id(current["group_id"], stem)
        if not tools and item_id in retired_commander_ids():
            continue
        if item_id in seen:
            raise ValueError("触发名重复：第 %s 行 %s" % (row, stem))
        seen.add(item_id)
        items.append({"item_id": item_id, "group_id": current["group_id"], "section": current["section"],
                      "stem": stem, "filename": stem + ".wav", "description": description,
                      "text": text, "source_row": row})
        current["item_ids"].append(item_id)
    expected = {item["item_id"]: item for item in authority["items"]}
    unknown, missing = seen - set(expected), set(expected) - seen
    september_ids = [land_item_id(_COMMANDER, stem) for stem in _SEPTEMBER_STEMS]
    omitted = []
    if tools and not unknown and missing == set(september_ids) and declared_version != str(SEPTEMBER_TEMPLATE_VERSION):
        _insert_september_slots(groups, items, [copy.deepcopy(expected[key]) for key in september_ids])
        omitted = september_ids
        missing = set()
    if unknown or missing:
        unknown_stems = [item["stem"] for item in items if item["item_id"] in unknown]
        missing_stems = [expected[item_id]["stem"] for item_id in sorted(missing)]
        raise ValueError("台词表槽位/分组不匹配；未知：%s；缺少：%s" %
                         ("、".join(unknown_stems), "、".join(missing_stems)))
    for item in items:
        item["family_id"] = expected[item["item_id"]]["family_id"]
    result = copy.deepcopy(authority)
    result.update(groups=groups, items=items, source_sha256=before, source_path=str(path.resolve()),
                  authority_sha256=SOURCE_SHA256, workbook_format=workbook_format,
                  source_kind="user-confirmed-local" if before == SOURCE_SHA256 else "user-workbook")
    if omitted:
        result["omitted_item_ids"] = omitted
    result["content_sha256"] = _content_hash(result)
    validate_land_template(result)
    if file_hash(path) != before:
        raise ValueError("台词表在读取期间已改变，请重试")
    return result


def _sheet(values):
    tag = lambda name: "{" + _NS + "}" + name
    sheet = ET.Element(tag("worksheet"))
    data = ET.SubElement(sheet, tag("sheetData"))
    for number, values_row in enumerate(values, 1):
        row = ET.SubElement(data, tag("row"), r=str(number))
        for column, value in zip("ABCD", values_row):
            cell = ET.SubElement(row, tag("c"), r=column + str(number), t="inlineStr")
            inline = ET.SubElement(cell, tag("is"))
            text = ET.SubElement(inline, tag("t"), {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
            text.text = value
    return ET.tostring(sheet, encoding="utf-8", xml_declaration=True)


def _write_workbook(path, value):
    notes = value.get("notes")
    rows = [COLUMNS if notes is None else (*COLUMNS, "注释")]
    by_id = {item["item_id"]: item for item in value["items"]}
    for group in value["groups"]:
        rows.append((group["label"], "分组标题", ""))
        for key in group["item_ids"]:
            item = by_id[key]
            row = (item["stem"], item["description"], item["text"])
            rows.append(row if notes is None else (*row, notes.get(key, "")))
    source_note = ("基表来自用户确认的台词表，车长新增槽位来自九月 FMOD 正式键。"
                   if value["version"] == SEPTEMBER_TEMPLATE_VERSION else "车长槽位已按 11.27 官方素材目录核对。")
    info = [("格式", WORKBOOK_FORMAT), ("版本", str(value["version"])), ("槽位来源SHA256", SOURCE_SHA256),
            ("来源说明", source_note),
            ("编辑说明", "只将用户台词列用于生成；空白保留为待填写。分组标题和完整触发名不得改变。")]
    package_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as book:
        book.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>')
        book.writestr("_rels/.rels", '<Relationships xmlns="' + package_ns + '"><Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>')
        book.writestr("xl/workbook.xml", '<workbook xmlns="' + _NS + '" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="' + SHEET_NAME + '" sheetId="1" r:id="rId1"/><sheet name="说明" sheetId="2" r:id="rId2"/></sheets></workbook>')
        book.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="' + package_ns + '">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/></Relationships>')
        book.writestr("xl/worksheets/sheet1.xml", _sheet(rows))
        book.writestr("xl/worksheets/sheet2.xml", _sheet(info))


def _write_roster_workbook(path, value):
    """Fill the distributed workbook while keeping its tables, validation, links and styles."""
    from .land_display_groups import display_category

    def by_tag(name):
        return f"{{{_NS}}}{name}"

    def write_text(cell, text):
        cell[:] = []
        text = _text(text, cell.get("r", ""))
        if text:
            cell.set("t", "inlineStr")
            content = ET.SubElement(ET.SubElement(cell, by_tag("is")), by_tag("t"),
                                    {"{http://www.w3.org/XML/1998/namespace}space": "preserve"})
            content.text = text
        else:
            cell.attrib.pop("t", None)

    with zipfile.ZipFile(_FORM) as source, zipfile.ZipFile(path, "w") as out:
        wb, sheets = _sheet_parts(source)
        first_part = next(iter(sheets.values()))
        table_part, col, first, _ = _roster_table(source, wb, first_part)
        table = _xml_part(source, table_part)
        home = _xml_part(source, first_part)
        sheet_data = home.find(by_tag("sheetData"))
        rows = {int(r.get("r")): r for r in sheet_data.findall(by_tag("row"))}
        style = rows[first].find(f"{{{_NS}}}c[@r='{col}{first}']").get("s")
        last_row = rows[max(rows)]
        row_style = {key: last_row.get(key) for key in ("ht", "customHeight") if last_row.get(key)}
        for number, speaker in enumerate(value["speaker_roster"], first):
            row = rows.get(number)
            if row is None:
                row = ET.Element(by_tag("row"), {"r": str(number), **row_style})
                following = next((i for i, other in enumerate(sheet_data) if int(other.get("r")) > number),
                                 len(sheet_data))
                sheet_data.insert(following, row)
            coord = col + str(number)
            cell = row.find(f"{{{_NS}}}c[@r='{coord}']")
            if cell is None:
                cell = ET.Element(by_tag("c"), {"r": coord, "s": style})
                insert = next((i for i, other in enumerate(row) if
                               _col_number(re.match(r"[A-Z]+", other.get("r"))[0]) > _col_number(col)), len(row))
                row.insert(insert, cell)
            write_text(cell, speaker)
        last = first + max(1, len(value["speaker_roster"])) - 1
        bounds = table.get("ref").split(":")
        bounds[1] = re.sub(r"\d+$", str(last), bounds[1])
        table.set("ref", ":".join(bounds))
        auto_filter = table.find(by_tag("autoFilter"))
        if auto_filter is not None:
            auto_filter.set("ref", table.get("ref"))
        changed = {first_part: home, table_part: table}
        slots = {(display_category(item), item["stem"].casefold()): item for item in value["items"]}
        for name, part in sheets.items():
            if name not in _CATEGORIES:
                continue
            sheet = _xml_part(source, part)
            _, cells = _xlsx_cells(_FORM, name)
            headers = {c["value"]: coord[:-1] for coord, c in cells.items() if re.fullmatch(r"[A-Z]+1", coord)}
            for row in sheet.iter(by_tag("row")):
                number = row.get("r")
                key = cells.get(headers["触发文件名"] + number, {}).get("value", "").casefold()
                item = slots.get((_CATEGORIES[name], key.removesuffix(".wav")))
                if not item:
                    continue
                for title, text in (("用户台词", item["text"]), ("注释", value["notes"].get(item["item_id"], "")),
                                    ("说话人", value["speaker_assignments"].get(item["item_id"], ""))):
                    if text:
                        write_text(row.find(f"{{{_NS}}}c[@r='{headers[title]}{number}']"), text)
            changed[part] = sheet
        for info in source.infolist():
            if info.filename in changed:
                data = ET.tostring(changed[info.filename], encoding="utf-8", xml_declaration=True)
            else:
                data = source.read(info)
            out.writestr(info, data)


def write_land_workbook(path, value, *, overwrite=False, expected_existing_sha256=None):
    """Write, reread and atomically publish; explicit replacement keeps a backup.

    The authoritative imported source is never overwritten. The caller must
    obtain user overwrite consent and pass the SHA observed at that consent.
    No project record is committed here; its owner must use project_writer.
    """
    validate_land_template(value)
    tools = value["version"] == SEPTEMBER_TEMPLATE_VERSION
    authority = load_default_land_template(tools=tools)
    expected = {item["item_id"] for item in authority["items"]}
    if {item["item_id"] for item in value["items"]} != expected:
        raise ValueError("保存数据不属于已确认槽位模板")
    destination = Path(path).resolve()
    if destination.suffix.lower() != ".xlsx" or destination.is_dir():
        raise ValueError("保存位置必须为 .xlsx 文件")
    exists = destination.exists()
    old_sha = file_hash(destination) if exists else None
    source_path = value.get("source_path")
    is_original = source_path and Path(source_path).resolve() == destination and value.get("workbook_format") != WORKBOOK_FORMAT
    if old_sha == SOURCE_SHA256 or is_original:
        raise ValueError("不能覆盖用户确认的原始台词表，请另存为")
    if exists and (not overwrite or expected_existing_sha256 != old_sha):
        raise ValueError("目标已存在，需确认覆盖并提供当前文件SHA256")
    if not exists and expected_existing_sha256 is not None:
        raise ValueError("目标文件状态已改变")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary, backup = None, None
    try:
        with tempfile.NamedTemporaryFile(dir=str(destination.parent), suffix=".xlsx", prefix=".land-lyrics-", delete=False) as handle:
            temporary = Path(handle.name)
        if tools and "notes" in value:
            # Keep all 1,112 tool slots, including the nine older commander keys.
            _write_workbook(temporary, value)
            reread = parse_land_import(temporary, tools=True)
            if reread["notes"] != value["notes"]:
                raise ValueError("台词表注释往返核验失败，未发布")
        elif "speaker_roster" in value:
            _write_roster_workbook(temporary, value)
            reread = parse_land_import(temporary)
            if (reread["speaker_errors"] or len(reread["speaker_column_item_ids"]) != len(expected)
                    or any(value[k] != reread[k] for k in ("speaker_roster", "speaker_assignments", "notes"))):
                raise ValueError("台词表说话人或注释往返核验失败，未发布")
        else:
            _write_workbook(temporary, value)
            reread = parse_land_workbook(temporary, tools=tools)
        fields = ("item_id", "group_id", "stem", "filename", "description", "text", "family_id")
        fingerprint = lambda rows: {row["item_id"]: tuple(row[field] for field in fields) for row in rows}
        if fingerprint(reread["items"]) != fingerprint(value["items"]):
            raise ValueError("台词表往返核验失败，未发布")
        with temporary.open("r+b") as handle:
            handle.flush()
            os.fsync(handle.fileno())
        prepared_sha = file_hash(temporary)
        if exists:
            backup_dir = destination.parent / ".vocalis-lyrics-backups"
            backup_dir.mkdir(exist_ok=True)
            backup = backup_dir / (destination.stem + "-" + uuid.uuid4().hex + ".xlsx")
            with destination.open("rb") as source, backup.open("xb") as target:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            if file_hash(backup) != old_sha or file_hash(destination) != old_sha:
                raise ValueError("目标台词表在保存期间改变，未覆盖")
            retry_on_transient_handle(lambda: os.replace(str(temporary), str(destination)))
        else:
            # Windows rename is atomic and refuses a raced-in destination. It
            # also works where creation of NTFS hard links is not permitted.
            if os.name == "nt":
                retry_on_transient_handle(lambda: os.rename(str(temporary), str(destination)))
            else:
                _publish_new_lyrics(temporary, destination)
        if file_hash(destination) != prepared_sha:
            raise ValueError("发布后的台词表校验失败，请检查目标文件")
        return {"path": str(destination), "sha256": prepared_sha, "backup_path": str(backup) if backup else None}
    finally:
        if temporary is not None and temporary.exists():
            try:
                temporary.unlink()
            except OSError:
                pass  # Retain the unpublished temporary file, not mask the original failure.
