"""Read exact ProgrammerSound destinations from the selected land FMOD project."""
from __future__ import annotations

from pathlib import Path


_EVENT_BANKS = {
    "crew_dialogs_ground": "_crew_dialogs_ground_en_us",
    "crew_dialogs_common": "_crew_dialogs_common_en",
}
_CREW_ROLES = frozenset(("artillery", "aviation", "chief_m", "commander", "driver", "gunner", "loader"))
_RADIO_VOICES = frozenset(("voice1", "voice2", "voice3", "voice4"))


def _bank_bindings(directory, cancelled, event_banks, *, documents=None):
    from .fmod import FmodError, _LAND_AUDIO_TABLE_ROOTS, _asset_relative, _cancel_assets, _property, _read_xml

    required = event_banks.keys() | event_banks.values()
    banks = {}
    for path in documents if documents is not None else directory.glob("*.xml"):
        _cancel_assets(cancelled)
        document = documents[path] if documents is not None else _read_xml(path, {})
        for bank in document.findall("./object[@class='Bank']"):
            name = bank.findtext("./property[@name='name']/value")
            if name not in required:
                continue
            identifier = bank.get("id")
            if not identifier or name in banks:
                raise FmodError(f"陆战 FMOD Bank 的身份不唯一：{name}")
            banks[name] = (identifier, bank, document)

    if missing := required - banks.keys():
        raise FmodError("陆战 FMOD 缺少 Bank：" + "、".join(sorted(missing)))
    bindings = {}
    for event_name, material_name in event_banks.items():
        event_id = banks[event_name][0]
        _material_id, material, document = banks[material_name]
        table_ids = material.findall("./relationship[@name='audioTable']/destination")
        tables = document.findall("./object[@class='AudioTable']")
        if len(table_ids) != 1 or not table_ids[0].text:
            raise FmodError(f"陆战 FMOD 素材 Bank 缺少唯一的 Audio Table：{material_name}")
        matching = [table for table in tables if table.get("id") == table_ids[0].text]
        if len(matching) != 1:
            raise FmodError(f"陆战 FMOD 素材 Bank 的 Audio Table 引用无效：{material_name}")
        root = _asset_relative(_property(matching[0], "sourceDirectory", ""))
        if (root != Path("Assets", *_LAND_AUDIO_TABLE_ROOTS[material_name])
                or _property(matching[0], "includeSubDirectories") != "true"):
            raise FmodError(f"陆战 FMOD Audio Table 的目录或配置不符合构建范围：{material_name}")
        bindings[event_id] = (event_name, Path(*root.parts[1:]))
    return bindings


def _keys_reached_by(event, objects, *, include_empty=False):
    pending = [event.get("id")]
    visited = set()
    while pending:
        identifier = pending.pop()
        if identifier in visited or identifier not in objects:
            continue
        visited.add(identifier)
        node = objects[identifier]
        if node.get("class") == "ProgrammerSound":
            name = node.findtext("./property[@name='name']/value")
            if name or include_empty:
                yield name
        pending.extend(relationship.text for relationship in node.findall("./relationship/destination"))


def _land_route(event_name, parts):
    if event_name == "crew_dialogs_ground":
        return len(parts) == 3 and parts[0] in ("med", "high") and parts[1] in _CREW_ROLES
    # Mission results and other nested common-Bank assets are outside the voice pack.
    if len(parts) == 1:
        return True
    return (parts[0] == "voice_messages" and parts[1] in _RADIO_VOICES
            and (len(parts) == 3 or len(parts) == 4 and parts[2] == "additional_01"))


def read_land_programmer_keys(project_path, cancelled=None, *, groups=("crew", "radio")):
    """Return official WAV destinations relative to Assets, preserving XML key spelling."""
    from .fmod import LAND_GROUP_BANKS, FmodError, _absolute, _asset_relative, _plain_directory_chain
    from .fmod_event_index import EventIndex

    metadata = _absolute(project_path).parent / "Metadata"
    bank_directory, event_directory = metadata / "Bank", metadata / "Event"
    for directory in (bank_directory, event_directory):
        _plain_directory_chain(directory)
        if not directory.is_dir():
            raise FmodError(f"陆战 FMOD 元数据目录不存在：{directory}")
    selected_banks = {LAND_GROUP_BANKS[group] for group in groups}
    event_banks = {name: bank for name, bank in _EVENT_BANKS.items() if bank in selected_banks}
    destinations = {}
    found_banks = set()
    with EventIndex(_absolute(project_path)).refresh(cancelled) as index:
        bindings = _bank_bindings(bank_directory, cancelled, event_banks, documents=index.banks)
        for _, _, rows in index.events(cancelled):
            for _, _, bank_ids, _, _, _, keys in rows:
                for identifier in bindings.keys() & set(bank_ids):
                    name, table = bindings[identifier]
                    for key in filter(None, keys):
                        relative = _asset_relative(key)
                        if not _land_route(name, relative.parts):
                            continue
                        target = table / relative.parent / (relative.name + ".wav")
                        folded = target.as_posix().casefold()
                        previous = destinations.setdefault(folded, target)
                        if previous.as_posix() != target.as_posix():
                            raise FmodError(f"陆战 FMOD 键的大小写冲突：{previous}、{target}")
                        found_banks.add(name)
    if missing := event_banks.keys() - found_banks:
        raise FmodError("陆战 FMOD 事件 Bank 没有可用的具名 ProgrammerSound 键：" + "、".join(sorted(missing)))
    return tuple(sorted(destinations.values(), key=lambda path: path.as_posix().casefold()))
