"""Stage the verified aircraft_gui dependencies without touching the selected project."""
from contextlib import contextmanager, ExitStack
from pathlib import Path
import shutil
import tempfile
import xml.etree.ElementTree as ET

from . import fmod
from .fmod_air_kill import EVENT_ID
from .fmod_air_profile import VWS_EVENTS
from .rwr_eagle import BANK
from .rwr_eagle_profile import EVENTS

_MASTER = "{99a2ac6f-2a3c-443b-a6a3-0b14730f915a}"
_ASSET_FOLDER = "{81dc2e2f-1fe8-4962-9976-ac27d7c0b961}"
_SHARED = ("BankFolder", "EventFolder", "Platform", "Group", "VCA", "Return", "Port",
           "ParameterPresetFolder", "ParameterPreset", "EffectPresetFolder", "EffectPreset",
           "Snapshot", "SnapshotGroup", "ProfilerFolder", "SandboxFolder", "Locale")


def _stage(source, folder, cancelled, output=None):
    """Only copy the selected baseline's sheets and their referenced sounds."""
    root = source.parent
    metadata = root / "Metadata"
    fmod._plain_directory_chain(metadata)
    audio = set()

    def copy(path):
        fmod._cancel_assets(cancelled)
        dest = folder / path.relative_to(root)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(fmod._regular(path), dest)
        return dest

    def sheet(kind, guid):
        if not fmod._GUID.fullmatch(guid or ""):
            raise fmod.FmodError(f"空战 {kind} 的对象 ID 无效：{guid}")
        return metadata / kind / (guid + ".xml")

    for kind in (*_SHARED, "Bank", "Asset", "Event", "EncodingSetting", "AudioFile"):
        fmod._plain_directory_chain(metadata / kind)
    project = copy(source)
    for name in ("Master.xml", "Mixer.xml", "Tags.xml"):
        copy(metadata / name)
    workspace = copy(metadata / "Workspace.xml")
    doc = ET.parse(workspace)
    node = doc.find("./object[@class='Workspace']")
    # Never pass an absolute user asset or build path to the compiler.
    for key, value in (("sharedAudioSourceDirectory", "Assets"),
                       ("builtBanksOutputDirectory", str(output) if output else "Build")):
        prop = node.find(f"./property[@name='{key}']")
        if prop is None:
            prop = ET.SubElement(node, "property", name=key)
        prop[:] = []
        ET.SubElement(prop, "value").text = value
    doc.write(workspace, encoding="utf-8", xml_declaration=True)
    for guid in (BANK, _MASTER):
        copy(sheet("Bank", guid))
    copy(sheet("Asset", _ASSET_FOLDER))
    for kind in _SHARED:
        for path in (metadata / kind).glob("*.xml"):
            local = copy(path)
            if kind in ("Group", "Return"):
                for ref in ET.parse(local).findall(".//relationship[@name='referenceableData']/destination"):
                    if sheet("AudioFile", ref.text).is_file():
                        audio.add(ref.text)
    unassigned = {guid for name, guid in EVENTS.items() if name.endswith("_")}
    for guid in (*VWS_EVENTS, *EVENTS.values(), EVENT_ID, *OTHER_EVENTS):
        local = copy(sheet("Event", guid))
        if guid in unassigned:  # Kept to verify exclusion, never compiled into aircraft_gui.
            continue
        audio.update(ref.text for ref in ET.parse(local).findall(".//relationship[@name='audioFile']/destination"))
    for guid in ENCODING:
        path = sheet("EncodingSetting", guid)
        if path.is_file():
            copy(path)
    for guid in audio:
        local = copy(sheet("AudioFile", guid))
        asset = ET.parse(local).find("./object[@class='AudioFile']")
        relative = fmod._asset_relative(fmod._property(asset, "assetPath"))
        wav = root / "Assets" / relative
        fmod._plain_directory_chain(wav.parent)
        if wav.is_file():
            copy(wav)
        elif relative.parts[0] != "vws":
            raise fmod.FmodError(f"空战素材缺失：{relative}。请换用空战部分未经改动的基准工程。")
    for role in ("betty", "rita", "xiao906"):
        (folder / "Assets" / "vws" / role).mkdir(parents=True, exist_ok=True)
    return project


@contextmanager
def working_copy(info, mapping, project, cancelled, *, build=False):
    from .project_paths import processing_path

    source = Path(info["project_path"])
    parent = processing_path(project, "fmod_builds")
    fmod._plain_directory_chain(parent)
    if parent.is_relative_to(source.parent) or info.get("rwr_profile") != "eagle_1127":
        raise fmod.FmodError("未确认独立的空战构建副本位置或工程版本，未同步。")
    parent.mkdir(parents=True, exist_ok=True)
    with fmod._build_lease(source), ExitStack() as cleanup:
        folder = Path(tempfile.mkdtemp(dir=parent, prefix="air-"))
        cleanup.callback(shutil.rmtree, folder)
        output = folder.with_suffix(".banks") if build else None
        try:
            fspro = _stage(source, folder, cancelled, output)
        except ET.ParseError as exc:
            raise fmod.FmodError(f"空战构建副本的工程元数据损坏：{exc}") from exc
        for path, identity in info["_air_identities"].items():
            if fmod._identity(path) != identity:
                raise fmod.FmodError(f"空战工程在准备副本期间改变，请重新检查：{path}")
        fmod._verify_asset_plan(mapping)
        ready = fmod.prepare_build(info["executable"], str(fspro), info["platform"],
                                   build_bank=fmod.AIRCRAFT_GUI_BANK)
        if output and any(not Path(p).is_relative_to(output) for p in ready["output_paths"]):
            raise fmod.FmodError("空战构建输出超出本次副本，未同步。")
        ready["rwr_profile"] = info["rwr_profile"]
        staged = fmod.inspect_existing_vws(ready, mapping["product_root"], mapping["products"], cancelled)
        if not staged["can_synchronize"]:
            raise fmod.FmodError(staged["message"])
        yield ready, staged
        if not build and ready.get("sync_succeeded"):
            cleanup.pop_all()


# Other aircraft_gui events, including the stock interface sounds.
OTHER_EVENTS = (
    "{0116f173-17df-47bb-bbc2-ec32c5183d8e}",  # ww_battle_end_win
    "{0196803c-c498-4a35-b0db-db82972f9b88}",  # deb_count
    "{01e51787-240e-4de0-a0bd-b007ad2ed9e3}",  # craft_event_rocket_launch
    "{022d0936-8e40-4220-b555-990df978ee06}",  # next_target
    "{045648a1-ad7d-4fcd-8270-eac5a686f06b}",  # minimap_on
    "{093d5f47-10e9-4f6d-bddc-0016edc6eef6}",  # alarm_con_scan
    "{09e06b68-6976-4f5f-a1b9-0b34c5ff57e7}",  # no_bullets
    "{0ef83a9c-5b38-4211-b746-e2019ab4adc8}",  # deb_achivement
    "{0f88fc2e-6c59-4c86-8722-bb922edd0cc0}",  # gunner_out_of_ammo
    "{12b91ed8-ab3d-4b19-9b5f-7e17993ff071}",  # slide_in
    "{12e4cf48-0eeb-43d8-b81f-5f5fa74be449}",  # mission_complete
    "{1562222b-44ad-4646-b8c0-ed4b836f18af}",  # ww_unit_move_airplanes
    "{1c6434d3-ad03-4568-b18d-b26571c77beb}",  # bombs_reload
    "{1e360ef4-dfbd-4c24-8a1f-98f85c0e3821}",  # ww_enemy_reinf_infantry
    "{250e18f2-d27b-4af6-97ae-635867a318e2}",  # focus
    "{26adc761-60e7-4c08-9a3b-7c1e8388cbe6}",  # chat_send
    "{2bd6484b-158c-4cd2-a78c-f2ffa95c5316}",  # ww_unit_move_artillery
    "{2e1ff0a9-350c-4132-abf8-f18f97c2ee27}",  # ww_unit_move_helicopters
    "{3086a41c-473b-4954-b42b-ec4bdcffe752}",  # gunner_out_of_range
    "{33692d3a-a639-4b05-b74d-6bd1d8812203}",  # enemy_ammo_burn
    "{35bc0a7f-f94a-4f28-b9f6-1b49fdb5f0ed}",  # ww_enemy_reinf_airplanes
    "{368f54fe-9eb0-45f4-a5dc-7b9faa5dd50b}",  # enemy_destroyed
    "{3811b561-b291-484e-92a1-c08a0d95a6f9}",  # ww_globe_battle_select
    "{3e55e855-b47c-4867-b54e-2e92c362d743}",  # ww_artillery_enemy
    "{3ed0e256-0a6a-4de0-9232-e01486d3e535}",  # enemy_kill_assist
    "{42475a98-9730-411b-b8e7-14957cd4f820}",  # ww_oper_end_fail
    "{4512090f-aa8f-454b-8e12-7a1a9671827d}",  # deb_medal
    "{464f445e-54f3-482b-9c69-c84c659afb6c}",  # alarm_spin_scan
    "{491b104d-7255-43d8-894b-50d8f818e3a8}",  # uncheck
    "{4ae7cd01-9408-4c74-9aaa-24d03b613f3d}",  # alarm_attack_angle_us
    "{501bfa55-ac62-4ecc-a454-a87dd3bdc1e3}",  # enemy_torpedo_hit
    "{5223e3b9-eeb9-45ef-81e5-b2cba136a4cc}",  # gunner_reload_multiple
    "{52e5c45f-f1a3-4918-9ad0-10c95a74cf69}",  # ww_unit_entrench
    "{5478d5b6-251a-42ac-81d0-fb31f2239975}",  # ww_battle_start
    "{5a9fed8c-2638-4527-bd47-9866dcbbd5bc}",  # mission_failed
    "{5b0a3a4a-0e2d-45c2-9eea-5850800e6add}",  # roulette_start
    "{5b22db33-a65b-4e15-ad8d-15b0fe6d8a0e}",  # deb_players_on
    "{60ea5cb5-00ea-4ce4-b686-b960c4234b49}",  # new_rank
    "{63a2a2f7-bcdc-458e-a271-5571b4c4c004}",  # choose
    "{66304065-e733-4734-a5ac-fc7806dd2002}",  # obj_remind
    "{70084350-1da3-4a47-be81-30aa97765b57}",  # slide_out
    "{70297535-ce8d-4da8-8b44-b389df771071}",  # alarm_alt
    "{747f8580-eea7-43aa-977b-312a9bb4e003}",  # wts_mission_failed
    "{7489539e-a6f2-4d2b-92c2-83e7a7940b22}",  # obj_complete
    "{7ac2320e-753b-4f01-be5b-f0df59e4ced3}",  # gunner_injured
    "{7df473ae-fc4c-4a8f-b966-7f2f2b1b5b1a}",  # alarm_attack_angle_f18
    "{82791920-ee1c-4f9a-85c8-2554fcfcf815}",  # enemy_destr_by_ship
    "{86b2682c-7ff6-4840-afcd-7ed905f42d24}",  # obj_failed
    "{870196fb-4543-493b-9e6b-2f855d6f10e1}",  # click
    "{88cbaba5-681a-4d74-976b-bf5646c64659}",  # minimap_off
    "{88e8e031-8ba0-4230-965c-733a49e9cdb9}",  # out_of_rockets
    "{8db10f25-852e-44e7-a184-dec6d4ca81ec}",  # ww_enemy_reinf_artillery
    "{8df936e6-b164-4b73-956b-2684cd54a8ce}",  # ww_unit_move
    "{8e28aeb1-5eea-4c09-8df3-338bee00ccdb}",  # craft_event_win
    "{9102c68d-c120-4aef-b410-88a91b157469}",  # alarm_stall
    "{9177b76a-a05a-4cd6-a1ae-d2b33350c332}",  # chat_spam
    "{9893cbcf-0d65-46d5-a620-64e49e8c87a3}",  # ww_battle_end_fail
    "{9a813c7e-403c-4054-babc-18f485f72b33}",  # alarm_attack_angle_ussr_1
    "{a090e2f9-1c48-4808-8bcc-79fa7b1d833a}",  # ww_enemy_reinf_tanks
    "{a0aedfc1-6c6c-4606-b5de-42beca7a6196}",  # ww_artillery_player
    "{a529367c-fecd-43a3-9fff-675cd7bb6468}",  # ww_airfield_select
    "{a5a3ec9c-02cb-4263-847f-c35bf4fd3a62}",  # deb_players_off
    "{a753a119-df4f-4fed-810f-baacae061110}",  # obj_new
    "{a7f78d59-1588-443d-b8e5-70ec6ce9e875}",  # alarm_attack_angle_ussr_2
    "{afac51ce-e063-40a2-a108-6a516aaf27bb}",  # streak_mission_complete
    "{b3e22d7e-bdd5-4ce4-9254-fbd6346406ef}",  # alarm_stall_piston
    "{b4a20dea-2ccd-4c8b-89fe-d5a1df312e69}",  # level_load_complete
    "{b4aa4fb3-14f5-422a-9f20-e4700aa05321}",  # check
    "{b64df47e-ffd6-4b42-90f8-f0ef3e4d141f}",  # roulette_spin
    "{b75b1b6d-d2bb-446f-95fc-b7fa48feb75f}",  # kick_alert
    "{b775c093-927b-4077-80da-15cf70b2d752}",  # ww_enemy_airplane_incoming
    "{c0b56217-8980-4dd9-8857-2a5998c6faf0}",  # enemy_citadel_breach
    "{c337f310-f957-4d2c-9998-074ea84691b5}",  # obj_new3d
    "{c8bd50f3-05a8-4dea-bb13-550e3dbc91dc}",  # out_of_bombs
    "{cd37aed3-3280-43aa-a73d-6fa72c8e6b16}",  # ww_unit_entrench_move_notify
    "{d09b6a1c-9101-43e8-bbc1-d390127105b3}",  # ww_unit_move_infantry
    "{d7350e89-678c-48c7-a234-a4a2b132853c}",  # ww_unit_select
    "{d77eddb5-855f-443f-9d38-1d58ad533325}",  # roulette_stop
    "{d8532a2c-74e2-4aab-b63f-f0a7ecb2c967}",  # chat_join
    "{d98f3238-a194-4a79-8a28-a9944ca56526}",  # menu_appear
    "{dad38894-0448-4cc4-b59b-aba0d07629e7}",  # alarm_rocket
    "{dc5d7638-6fd0-46f9-89c2-93a919279385}",  # chest_open
    "{dc724de6-f06a-42e0-8d01-11bd2a42738d}",  # slide_loop
    "{e0c46b8f-57d0-4a31-acf9-c001238ef048}",  # ww_oper_end_win
    "{e0c97b50-5534-4fb2-ab74-75bd4328c3d3}",  # show_map
    "{e243b75d-8c2a-4f62-990d-8898fb48066e}",  # craft_event_capsule_landing
    "{e439837b-8cea-4f21-a181-1d9eca0cb2a8}",  # ww_unit_move_tanks
    "{e991b216-be73-42b6-990f-17f03c138cc4}",  # pip_appear
    "{eaeb8f05-8535-4b20-848d-d84d77218d2f}",  # gunner_reload
    "{f1fd7847-8da6-4f96-8f33-a43b9b401078}",  # ww_reinforcement_select
    "{f54a90f3-0a71-4f00-99ff-c069cae55deb}",  # wts_mission_complete
    "{f8e0c9c5-1d74-44cf-a21b-ba33835b4135}",  # alarm_wep
    "{fa39483a-1d0e-46fd-8ba1-0228aeeea65e}",  # ww_airfield_send
    "{fb8ab8c1-033c-49a5-9545-6141cce374a6}",  # alarm_heatseeker_scan
)

# Only encoding overrides for this bank and its referenced stock audio.
ENCODING = (
    "{154df3c8-2c8f-4fa4-abb7-29fd5f556cdf}",
    "{18a8de9e-3118-4d90-8e89-48f7d08e6270}",
    "{1a1bde83-c468-4ed9-ac17-86030df42a56}",
    "{2ba5637c-ee99-4ef8-9d73-4a00ded793ae}",
    "{31095f8f-2e01-40d0-accb-7077a4b6d7ff}",
    "{33015efc-d1c5-477b-86d5-2fc149ee4e8a}",
    "{33986ae5-247d-4119-97da-4fd804d30db6}",
    "{339946e5-ccd7-4baf-bbf5-db8a35d7bcd8}",
    "{34be58e8-1abb-4c42-89c7-93f06d583028}",
    "{3b9f4746-3d6c-4a5e-a73f-f4f2cc49769f}",
    "{4393d0c6-2e8e-4447-b4d8-08eb72034e78}",
    "{50fde8af-da56-49cd-9353-503a80a7e347}",
    "{5834e75d-2fe5-4068-b0d7-497fb4b85071}",
    "{58e704ef-8b5b-4946-9942-e670c74a924a}",
    "{590ed692-dcb8-4ac0-a796-e9cec00eb6e7}",
    "{5e6a76cd-32d5-4d0c-b8a5-d1f84eb7df05}",
    "{64bf9cb0-38ff-4fe9-8916-8880796ff0bd}",
    "{64d298c6-9255-4971-a7ab-ac1a0e557c2b}",
    "{653c7a5d-f64c-4893-a94e-076d8e53222e}",
    "{66168d6f-b186-4eed-9522-7c043e05365f}",
    "{6c77e15d-5d02-4af6-b4fe-93b74757b63e}",
    "{6dda27f4-fecd-486e-a024-c2d7afe88e55}",
    "{6df1e9b6-7ba1-4a64-86e1-53c064e022cc}",
    "{6fff0964-1d46-4ffc-8732-206fcfa4e7be}",
    "{7654ffca-d004-4a28-8984-b140caef6f2f}",
    "{7ef95b48-f2d6-428d-9069-d96f793c0704}",
    "{885d1fbe-e999-4a37-be67-2b46ea517f30}",
    "{8eb24328-808b-4adb-b1ad-b0ba2cbc4cea}",
    "{902261ea-f298-47d1-b129-973a534adcee}",
    "{97f8448b-c833-43c9-b4c5-d72b650fb88f}",
    "{98d7e9d2-34db-42b5-b26e-87cbf6b873bd}",
    "{a08d293a-862c-415a-a4f0-a77720ee1606}",
    "{a1fd0106-55ad-4b43-a33b-f5c80eccf0fe}",
    "{aa90bc73-02c9-470c-ad8a-fa6d08b09f34}",
    "{ae726297-f6c7-4afd-8965-86df2f42c4c9}",
    "{b1025d71-3393-4971-b9aa-16c54f99e85e}",
    "{b92bb4ba-1a4d-44f9-b19c-4a5a4fc5e884}",
    "{beb2591b-fade-44dc-95cb-abd7198dd1d8}",
    "{cb7a04bd-7417-4a80-8135-6b93f6779e2a}",
    "{cbb7ff85-c380-4ddb-9a8f-0e8106cd0707}",
    "{cc9acc7f-3138-416c-ba02-f1a3fa8e2397}",
    "{cf066f8b-9df6-4a6f-b820-7a63d4246e6f}",
    "{d19323ba-c831-4dd1-ac8a-308d04a3f948}",
    "{d30b5f67-895b-4365-9b95-146fc22cd4b5}",
    "{d4b4b0a5-a1a7-4bd8-80a0-62cc0ae78644}",
    "{d7454dad-440b-48c5-9113-f51ba0b65c0a}",
    "{de1dabc7-511f-4d74-80ac-649ce16b028c}",
    "{de66a26f-776f-4d3f-9371-eb45f3cccce7}",
    "{e10f2184-4ecf-4ca4-b3eb-d6a9013ce660}",
    "{ef181e2f-cdbf-4263-a228-99b471ea7972}",
    "{f58a074d-a355-4d2e-b3c7-7e6d5e7706ce}",
    "{fa043558-7b3b-421b-8dbf-2295974face8}",
    "{fb1cb681-41b5-4c7f-8596-7dfa739eeb7e}",
    "{fb8253df-3cf6-493e-be39-2848047fd53c}",
    "{fc6a99ec-83e9-4333-b3df-8d1ad3ef519d}",
    "{fe6eaf81-9672-43c1-a92f-d2194ea712c5}",
    "{ff210453-5bf8-4b73-99c9-60d1f690b9ca}",
)

