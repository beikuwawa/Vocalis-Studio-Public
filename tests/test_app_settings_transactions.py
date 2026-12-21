"""Global JSON/avatar transactions, with real isolated process/file leases."""
import copy
import json
import multiprocessing
import os
from pathlib import Path
import queue
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from voicepack_backend import app_settings
from voicepack_backend.app_settings import (AppSettingsError,
    AppSettingsStore, profile_defaults)
from voicepack_backend.project_access import _FileLease
from tests.test_app_settings import png_bytes


def _held_profile_writer(directory, entered, release, results):
    store = AppSettingsStore(directory)
    document = store.load()
    profile = dict(document['profile'], name='writer A')
    original = app_settings._write_avatar

    def hold(path, data):
        original(path, data)
        entered.set()
        if not release.wait(10):
            raise RuntimeError('Test owner was not released')

    try:
        with patch.object(app_settings, '_write_avatar', hold):
            saved = store.save(profile, png_bytes(color=(90, 20, 30, 255)),
                               expected_revision=document['revision'])
        results.put(('owner', 'saved', saved['revision']))
    except Exception as exc:
        results.put(('owner', type(exc).__name__, str(exc)))


def _competing_profile_writer(directory, loaded, attempt, retry, results):
    store = AppSettingsStore(directory)
    document = store.load()
    profile = dict(document['profile'], name='writer B')
    loaded.set()
    if not attempt.wait(10):
        results.put(('busy', 'timeout', ''))
        return
    try:
        store.save(profile, png_bytes(color=(20, 90, 30, 255)),
                   expected_revision=document['revision'])
        results.put(('busy', 'unexpected_save', ''))
    except Exception as exc:
        results.put(('busy', type(exc).__name__, str(exc)))
    if not retry.wait(10):
        results.put(('stale', 'timeout', ''))
        return
    try:
        store.save(profile, expected_revision=document['revision'])
        results.put(('stale', 'unexpected_save', ''))
    except Exception as exc:
        results.put(('stale', type(exc).__name__, str(exc)))
    try:
        current = store.load()
        saved = store.save(dict(current['profile'], name='writer B'),
                           png_bytes(color=(20, 90, 30, 255)),
                           expected_revision=current['revision'])
        results.put(('retry', 'saved', saved['revision']))
    except Exception as exc:
        results.put(('retry', type(exc).__name__, str(exc)))


def _try_operations(directory, document, results, legacy=None):
    store = AppSettingsStore(directory, legacy_directory=legacy)
    operations = (
        ('profile', lambda: store.save(document['profile'], expected_revision=document['revision'])),
        ('general', lambda: store.save_general({'fmod_executable': ''},
                                               expected_revision=document['revision'])),
        ('presets', lambda: store.save_training_presets({}, expected_revision=document['revision'])),
        ('load', store.load),
        ('profile_snapshot', store.load_profile_snapshot),
    )
    for name, operation in operations:
        started = time.monotonic()
        try:
            operation()
            results.put((name, 'unexpected_success', time.monotonic() - started))
        except Exception as exc:
            results.put((name, type(exc).__name__, time.monotonic() - started))


def _crash_lease_owner(directory, entered):
    with _FileLease(directory, exclusive=True, lock_name=app_settings._SETTINGS_LOCK_NAME):
        entered.set()
        os._exit(23)  # Owned fixture process only: exercise OS handle release.


class AppSettingsTransactionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='profile-transactions-')
        self.root = Path(self.temp.name)
        self.store = AppSettingsStore(self.root / 'user_data')
        self.context = multiprocessing.get_context('spawn')
        self.children = []

    def tearDown(self):
        for child in self.children:
            child.join(2)
            if child.is_alive():
                child.terminate()
                child.join(3)
        self.temp.cleanup()

    def start(self, function, *args):
        child = self.context.Process(target=function, args=args)
        self.children.append(child)
        child.start()
        return child

    def take(self, results):
        try:
            return results.get(timeout=10)
        except queue.Empty:
            self.fail('Owned settings process did not report')

    def seed(self):
        profile = profile_defaults()
        profile['name'] = 'initial'
        return self.store.save(profile, png_bytes(), expected_revision=0)

    def test_two_process_saves_reject_busy_then_stale_and_explicit_retry_keeps_avatar(self):
        initial = self.seed()
        entered, release, loaded = (self.context.Event() for _ in range(3))
        attempt, retry = (self.context.Event() for _ in range(2))
        results = self.context.Queue()
        competitor = self.start(_competing_profile_writer, str(self.store.directory), loaded,
                                attempt, retry, results)
        self.assertTrue(loaded.wait(10))
        owner = self.start(_held_profile_writer, str(self.store.directory), entered, release, results)
        try:
            self.assertTrue(entered.wait(10))
            attempt.set()
            busy = self.take(results)
            self.assertEqual(busy[:2], ('busy', 'AppSettingsBusy'), busy)
        finally:
            release.set()
        owner.join(10)
        self.assertFalse(owner.is_alive())
        saved = self.take(results)
        self.assertEqual(saved, ('owner', 'saved', initial['revision'] + 1))
        retry.set()
        self.assertEqual(self.take(results)[:2], ('stale', 'AppSettingsConflict'))
        self.assertEqual(self.take(results), ('retry', 'saved', initial['revision'] + 2))
        competitor.join(10)
        self.assertEqual(competitor.exitcode, 0)
        current = self.store.load()
        self.assertEqual(current['profile']['name'], 'writer B')
        self.assertEqual(self.store.avatar_path(current).read_bytes(), png_bytes(color=(20, 90, 30, 255)))
        self.assertEqual(len(list(self.store.directory.glob('profile-avatar-*.png'))), 1)

    def test_every_mutator_and_snapshot_rejects_cross_process_lease_without_waiting(self):
        document = self.seed()
        before = self.store.path.read_bytes()
        avatar = self.store.avatar_path(document).read_bytes()
        results = self.context.Queue()
        with _FileLease(self.store.directory, exclusive=True,
                        lock_name=app_settings._SETTINGS_LOCK_NAME):
            child = self.start(_try_operations, str(self.store.directory), document, results)
            rows = [self.take(results) for _ in range(5)]
            child.join(10)
        self.assertEqual(child.exitcode, 0)
        self.assertEqual({row[0] for row in rows}, {'profile', 'general', 'presets', 'load', 'profile_snapshot'})
        for name, error, elapsed in rows:
            self.assertEqual(error, 'AppSettingsBusy', (name, error))
            self.assertLess(elapsed, 1.0, (name, elapsed))
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertEqual(self.store.avatar_path(document).read_bytes(), avatar)

    def test_initial_legacy_copy_uses_target_lease_and_never_changes_legacy(self):
        legacy = AppSettingsStore(self.root / 'legacy')
        document = legacy.save(dict(profile_defaults(), name='legacy'), png_bytes(), expected_revision=0)
        target = AppSettingsStore(self.root / 'new_data', legacy_directory=legacy.directory)
        target.directory.mkdir()
        original = {p.name: p.read_bytes() for p in legacy.directory.iterdir()}
        results = self.context.Queue()
        with _FileLease(target.directory, exclusive=True, lock_name=app_settings._SETTINGS_LOCK_NAME):
            child = self.start(_try_operations, str(target.directory), document, results, str(legacy.directory))
            rows = [self.take(results) for _ in range(5)]
            child.join(10)
            self.assertFalse(target.path.exists())
        self.assertTrue(all(row[1] == 'AppSettingsBusy' for row in rows), rows)
        self.assertEqual(target.load(), document)
        self.assertEqual(target.path.read_bytes(), legacy.path.read_bytes())
        self.assertEqual({p.name: p.read_bytes() for p in legacy.directory.iterdir()}, original)

    def test_read_snapshot_stays_decodable_after_other_save_removes_old_avatar(self):
        saved = self.seed()
        document, data, warning = self.store.load_profile_snapshot()
        old = self.store.avatar_path(document)
        self.assertEqual(warning, '')
        another = AppSettingsStore(self.store.directory)
        another.save(dict(document['profile'], name='new name'), png_bytes(color=(1, 2, 3, 255)),
                     expected_revision=saved['revision'])
        self.assertFalse(old.exists())
        self.assertEqual(data, png_bytes())
        from voicepack_ui.settings_window import read_saved_profile
        with patch.object(self.store, 'load_profile_snapshot', return_value=(document, data, '')), patch(
                'voicepack_ui.settings_window._read_image', side_effect=AssertionError('Must not reopen old path')):
            shown, image, warning = read_saved_profile(self.store)
        self.assertEqual(shown['profile']['name'], 'initial')
        self.assertFalse(image.isNull())
        self.assertEqual(warning, '')

    def test_bad_avatar_snapshot_warns_without_clearing_saved_reference(self):
        saved = self.seed()
        avatar = self.store.avatar_path(saved)
        avatar.write_bytes(b'not a PNG')
        before = self.store.path.read_bytes()
        document, data, warning = self.store.load_profile_snapshot()
        self.assertEqual(document['profile']['avatar_file'], saved['profile']['avatar_file'])
        self.assertIsNone(data)
        self.assertTrue(warning)
        self.assertEqual(self.store.path.read_bytes(), before)

    def test_process_crash_releases_lease_without_removing_stable_lock_file(self):
        saved = self.seed()
        entered = self.context.Event()
        child = self.start(_crash_lease_owner, str(self.store.directory), entered)
        self.assertTrue(entered.wait(10))
        child.join(10)
        self.assertEqual(child.exitcode, 23)
        lock_file = self.store.directory / app_settings._SETTINGS_LOCK_NAME
        self.assertTrue(lock_file.is_file())
        current = self.store.save(dict(saved['profile'], name='after crash'), expected_revision=saved['revision'])
        self.assertEqual(current['profile']['name'], 'after crash')
        self.assertTrue(lock_file.is_file())

    def test_same_process_reader_reports_busy_instead_of_waiting_for_worker(self):
        saved = self.seed()
        entered, release = threading.Event(), threading.Event()

        def owner():
            with app_settings._lock(self.store.path):
                entered.set()
                release.wait(10)

        thread = threading.Thread(target=owner)
        thread.start()
        try:
            self.assertTrue(entered.wait(5))
            started = time.monotonic()
            with self.assertRaises(AppSettingsError):
                self.store.load_profile_snapshot()
            self.assertLess(time.monotonic() - started, 1.0)
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.store.load()['revision'], saved['revision'])

    def test_changed_legacy_document_is_rejected_before_any_target_resource_publishes(self):
        legacy = AppSettingsStore(self.root / 'legacy')
        original = legacy.save(profile_defaults(), png_bytes(), expected_revision=0)
        target = AppSettingsStore(self.root / 'new_data', legacy_directory=legacy.directory)
        read = AppSettingsStore._read
        seen = []

        def changed(store):
            if store.directory == legacy.directory:
                seen.append(True)
                if len(seen) == 2:
                    replacement = copy.deepcopy(original)
                    replacement['profile']['name'] = 'concurrent legacy update'
                    legacy.path.write_text(json.dumps(replacement), encoding='utf8')
            return read(store)

        with patch.object(AppSettingsStore, '_read', changed):
            with self.assertRaisesRegex(AppSettingsError, '读取期间改变'):
                target.load()
        self.assertFalse(target.path.exists())
        self.assertFalse(list(target.directory.glob('profile-avatar-*.png')))


if __name__ == '__main__':
    unittest.main()
