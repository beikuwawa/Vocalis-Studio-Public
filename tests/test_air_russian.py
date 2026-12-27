"""Russian air production lyrics in disposable multi-language projects."""
from pathlib import Path
import tempfile
import unittest

from voicepack_backend import air_voicepack as air
from voicepack_backend.app_settings import AppSettingsStore
from voicepack_backend.project_store import ProjectStore
from voicepack_service.air_ops import AirOps
from voicepack_service.project_ops import ProjectOps


class AirRussianTests(unittest.TestCase):
    def test_reviewed_order_identity_and_text(self):
        ru, _ = air._load_bundled_air_template(language="ru")
        zh, _ = air._load_bundled_air_template(language="zh")
        self.assertEqual(ru["template_id"], "VocalisStudio.AirLyrics.RU")
        self.assertIn("RITA", ru["source"]["review_basis"])
        self.assertEqual(ru["entries_sha256"], "db059d419da9e6ca292a2579f21ccda6098fad00959c654d278b29f944ea5574")
        for column in ("trigger_id", "filename"):
            values = [entry[column] for entry in ru["entries"]]
            self.assertEqual(len(set(values)), 65)
            self.assertEqual(values, [entry[column] for entry in zh["entries"]])
        texts = {entry["filename"]: entry["text"] for entry in ru["entries"]}
        self.assertEqual(texts["vws_lock.wav"], "Пуск разрешён.")
        self.assertEqual(texts["vws_low_consumables.wav"], "Малая высота.")
        self.assertEqual(texts["missile_launch.wav"], "Приближается ракета.")
        self.assertEqual(texts["vws_missile_launch.wav"], "Пуск ракеты.")

    def test_russian_xlsx_restore_and_reopen_keeps_other_languages(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        store = ProjectStore(root / "recent.json", settings_store=AppSettingsStore(
            root / "settings", legacy_directory=root / "legacy"))
        projects = ProjectOps(store)
        created = projects.create(dict(workflow="gsv", category="air", name="QA",
            parent_dir=str(root / "projects"), language="ru", speakers=["A", "B"], lyrics_mode="later"))
        ops = AirOps(projects)
        scope = dict(project_id=created["config"]["project_id"], language="ru")
        expected = {}
        for code in ("ru", "zh", "en", "jp"):
            state = ops.store_ensure(dict(scope, language=code))
            template, _ = air._load_bundled_air_template(language=code)
            expected[code] = {row["trigger_id"]: row["text"] for row in template["entries"]}
            self.assertEqual({row["item_id"]: row["text"] for row in state["items"]}, expected[code])

        matches = ops.store_get(dict(scope, query="РАЗРЕШЁН"))["items"]
        self.assertEqual([m["item_id"] for m in matches], ["vws_lock"])
        text = "Ещё «ёж» — Проверка!"
        edited = ops.text_set(dict(scope, item_id="vws_lock", text=text,
                                   expected_revision=ops.store_get(scope)["revision"]))
        saved = ops.lyrics_export(dict(scope, preset_name="Мой голос", expected_revision=edited["revision"]))
        path = Path(saved["path"])
        self.assertEqual(path.name, "Мой голос.xlsx")
        self.assertTrue(path.is_file())
        self.assertEqual(ops.lyrics_presets(dict(scope, language="en"))["presets"], [])
        ops.lyrics_selection(dict(scope, expected_revision=ops.store_get(scope)["revision"]), "restore")
        self.assertEqual(ops.store_get(dict(scope, query="разрешён"))["items"][0]["text"], "Пуск разрешён.")
        preview = ops.lyrics_preview(dict(scope, path=str(path)))
        self.assertEqual(preview["changed"], 1)
        ops.lyrics_adopt(dict(scope, path=str(path), expected_sha256=preview["path_sha256"],
                              expected_revision=ops.store_get(scope)["revision"]))
        expected["ru"]["vws_lock"] = text
        reopened = ProjectOps(store)
        reopened.open(str(created["path"]))
        again = AirOps(reopened)
        for code in ("jp", "ru", "en", "zh", "ru"):
            rows = again.store_get(dict(scope, language=code))["items"]
            self.assertEqual({row["item_id"]: row["text"] for row in rows}, expected[code])
