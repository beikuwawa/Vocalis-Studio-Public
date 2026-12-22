"""Real small-file publications with read counters; no FMOD/model process."""
from collections import Counter
from pathlib import Path
import unittest
from unittest.mock import patch
import zipfile

from tests import test_author_adaptation as author_fixture
from tests import test_packaging_distribution as distribution_fixture
from tests import test_packaging_fmod as fmod_fixture
from voicepack_backend import air_distribution, author_adaptation, fmod
from voicepack_backend.air_voicepack import save_air_store


class PackagingIoReuseTests(unittest.TestCase):
    def test_author_full_and_split_do_not_reread_written_payloads(self):
        fixture = author_fixture.AuthorAdaptationTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.save()
        observations = {}
        original_open = zipfile.ZipFile.open

        def counted_open(archive, name, mode="r", *args, **kwargs):
            observations[mode] = observations.get(mode, 0) + 1
            return original_open(archive, name, mode, *args, **kwargs)

        for mode in ("full", "split"):
            with self.subTest(mode=mode):
                fixture.store.build_distribution(fixture.plan(mode))
                plan = fixture.plan(mode)
                observations.clear()
                with patch.object(author_adaptation, "_identity", wraps=author_adaptation._identity) as identities, \
                        patch.object(zipfile.ZipFile, "open", new=counted_open):
                    result = fixture.store.build_distribution(plan, overwrite_confirmed=True)
                self.assertEqual(identities.call_count, 0)
                self.assertEqual(observations.get("r", 0), 0)
                self.assertGreater(observations.get("w", 0), 0)
                self.assertTrue(Path(result["backup_path"]).exists())
                if mode == "split":
                    plan = fixture.plan(mode)
                    bank = Path(result["output_path"]) / "sound/aircraft_voice.bank"
                    bank.write_bytes(bank.read_bytes() + b"changed")
                    with patch.object(author_adaptation, "_identity", wraps=author_adaptation._identity) as identities:
                        with self.assertRaises(author_adaptation.AuthorAdaptationConflict):
                            fixture.store.build_distribution(plan, overwrite_confirmed=True)
                    self.assertEqual([Path(call.args[0]) for call in identities.call_args_list], [bank])

    def test_role_distribution_reuses_preview_and_streams_each_copy_once(self):
        fixture = distribution_fixture.PackagingDistributionTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        save_air_store(fixture.project, fixture.air)
        original = fixture._old_targets()
        preview = air_distribution.preview_air_distribution(fixture.project, cache=fixture.cache)
        audio_hashes = []
        original_hash = air_distribution.file_hash

        def counted_hash(path):
            if Path(path).suffix.lower() == ".wav":
                audio_hashes.append(str(path))
            return original_hash(path)

        with patch.object(air_distribution, "file_hash", side_effect=counted_hash), \
                patch.object(air_distribution, "_audio_info", wraps=air_distribution._audio_info) as decodes, \
                patch.object(air_distribution, "_copy_product", wraps=air_distribution._copy_product) as copies:
            result = air_distribution.distribute_air_exports(fixture.project, allow_external=True,
                expected_input_signature=preview["input_signature"], preview=preview, cache=fixture.cache)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(audio_hashes, [])
        self.assertEqual(decodes.call_count, 0)
        self.assertEqual(copies.call_count, 164 + 3)
        self.assertEqual(fixture._tree(fixture.all_root), fixture.source_hashes)
        for role, previous in original.items():
            self.assertEqual(fixture._tree(Path(result["targets"][role]["backup_path"])), previous)

    def test_fmod_sync_streams_source_and_backup_without_remapping(self):
        fixture = fmod_fixture.PackagingFmodTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        info, root, products, source, target, _entry = fixture._registered_product(target_bytes=b"old bytes")
        preview = fmod.inspect_product_assets(info, root, products)
        reads = Counter()
        original_open = Path.open

        def counted_open(path, mode="r", *args, **kwargs):
            if mode == "rb":
                reads[Path(path)] += 1
            return original_open(path, mode, *args, **kwargs)

        with patch.object(Path, "open", new=counted_open), \
                patch.object(fmod, "inspect_product_assets", wraps=fmod.inspect_product_assets) as remaps:
            result = fmod.synchronize_product_assets(preview)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(remaps.call_count, 0)
        self.assertEqual(reads[source], 1)
        self.assertEqual(reads[target], 1)
        self.assertFalse(any(".vocalis-sync-" in str(path) or ".vocalis-asset-backups" in str(path)
                             for path in reads))
        self.assertEqual(target.read_bytes(), source.read_bytes())
        self.assertEqual(Path(result["backups"][0]).read_bytes(), b"old bytes")


if __name__ == "__main__":
    unittest.main()
