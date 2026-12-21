"""Pure land presentation/export projection; template slot identities stay unchanged.

additional_01 is an exact filename inventory, not a semantic/prefix rule.
Evidence: verification/land_hierarchy_20261021/additional_audit.json.
"""

SECTION_LABELS = {"crew": "车组", "radio": "无线电"}


def production_groups(config):
    if "land_production_groups" not in config:
        return tuple(SECTION_LABELS)
    selected = config["land_production_groups"]
    if (not isinstance(selected, (list, tuple)) or not selected
            or any(group not in SECTION_LABELS for group in selected)
            or len(set(selected)) != len(selected)):
        raise ValueError("请选择车组或无线电，可同时选择两项。")
    return tuple(group for group in SECTION_LABELS if group in selected)


CATEGORY_ORDER = {
    "crew": ("crew:artillery", "crew:aviation", "crew:chief_m", "crew:commander",
        "crew:driver", "crew:gunner", "crew:loader"),
    "radio": ("information", "situation", "additional_01"),
}
ADDITIONAL_FILENAMES_SHA256 = "e2b65d72eabbeb39fde9a73da2c5ec7b99ce31952b4a38145d51de49bb5800f8"
ADDITIONAL_FILENAMES = frozenset((
    'voice_message_10000_m.wav',
    'voice_message_1000_m.wav',
    'voice_message_100_m.wav',
    'voice_message_12000_ft.wav',
    'voice_message_1200_ft.wav',
    'voice_message_15000_ft.wav',
    'voice_message_1500_ft.wav',
    'voice_message_1500_m.wav',
    'voice_message_18000_ft.wav',
    'voice_message_2000_m.wav',
    'voice_message_200_m.wav',
    'voice_message_21000_ft.wav',
    'voice_message_24000_ft.wav',
    'voice_message_2500_m.wav',
    'voice_message_27000_ft.wav',
    'voice_message_30000_ft.wav',
    'voice_message_3000_ft.wav',
    'voice_message_3000_m.wav',
    'voice_message_300_ft.wav',
    'voice_message_300_m.wav',
    'voice_message_4000_m.wav',
    'voice_message_400_m.wav',
    'voice_message_4500_ft.wav',
    'voice_message_5000_m.wav',
    'voice_message_500_m.wav',
    'voice_message_6000_ft.wav',
    'voice_message_6000_m.wav',
    'voice_message_600_ft.wav',
    'voice_message_7000_m.wav',
    'voice_message_7500_ft.wav',
    'voice_message_8000_m.wav',
    'voice_message_9000_ft.wav',
    'voice_message_9000_m.wav',
    'voice_message_900_ft.wav',
    'voice_message_air_recon_v1.wav',
    'voice_message_air_recon_v2.wav',
    'voice_message_air_recon_v3.wav',
    'voice_message_air_support_v1.wav',
    'voice_message_air_support_v2.wav',
    'voice_message_air_support_v3.wav',
    'voice_message_air_v1.wav',
    'voice_message_air_v2.wav',
    'voice_message_air_v3.wav',
    'voice_message_bearing_10.wav',
    'voice_message_bearing_100.wav',
    'voice_message_bearing_110.wav',
    'voice_message_bearing_120.wav',
    'voice_message_bearing_130.wav',
    'voice_message_bearing_140.wav',
    'voice_message_bearing_150.wav',
    'voice_message_bearing_160.wav',
    'voice_message_bearing_170.wav',
    'voice_message_bearing_180.wav',
    'voice_message_bearing_190.wav',
    'voice_message_bearing_20.wav',
    'voice_message_bearing_200.wav',
    'voice_message_bearing_210.wav',
    'voice_message_bearing_220.wav',
    'voice_message_bearing_230.wav',
    'voice_message_bearing_240.wav',
    'voice_message_bearing_250.wav',
    'voice_message_bearing_260.wav',
    'voice_message_bearing_270.wav',
    'voice_message_bearing_280.wav',
    'voice_message_bearing_290.wav',
    'voice_message_bearing_30.wav',
    'voice_message_bearing_300.wav',
    'voice_message_bearing_310.wav',
    'voice_message_bearing_320.wav',
    'voice_message_bearing_330.wav',
    'voice_message_bearing_340.wav',
    'voice_message_bearing_350.wav',
    'voice_message_bearing_360.wav',
    'voice_message_bearing_40.wav',
    'voice_message_bearing_50.wav',
    'voice_message_bearing_60.wav',
    'voice_message_bearing_70.wav',
    'voice_message_bearing_80.wav',
    'voice_message_bearing_90.wav',
    'voice_message_bearing_v1.wav',
    'voice_message_bearing_v2.wav',
    'voice_message_bearing_v3.wav',
    'voice_message_degrees_v1.wav',
    'voice_message_degrees_v2.wav',
    'voice_message_degrees_v3.wav',
    'voice_message_height_v1.wav',
    'voice_message_height_v2.wav',
    'voice_message_height_v3.wav',
    'voice_message_recon_enemy_spotted_v1.wav',
    'voice_message_recon_enemy_spotted_v2.wav',
    'voice_message_recon_enemy_spotted_v3.wav',
    'voice_message_target_for_airstrike_v1.wav',
    'voice_message_target_for_airstrike_v2.wav',
    'voice_message_target_for_airstrike_v3.wav',
    'voice_message_tech_assist_v1.wav',
    'voice_message_tech_assist_v2.wav',
    'voice_message_tech_assist_v3.wav',
))


def display_section(row):
    section = row.get("section")
    return "radio" if section in {"information", "situation"} else section


def display_category(row):
    if row.get("section") == "information" and row.get("patch_category") == "additional_01":
        return "additional_01"
    if row.get("section") == "information" and str(row.get("filename", "")).casefold() in ADDITIONAL_FILENAMES:
        return "additional_01"
    return str(row.get("group_id") or row.get("section") or "")


def category_label(category, groups):
    if category == "additional_01":
        return category
    metadata = groups.get(category, {})
    return metadata.get("label") or metadata.get("name") or category


def trigger_label(metadata, row):
    source_key = metadata.get("source_key")
    if source_key:
        return source_key.removeprefix("singleton:")
    return metadata.get("label") or row.get("stem") or metadata.get("description") or row.get("filename", "")
