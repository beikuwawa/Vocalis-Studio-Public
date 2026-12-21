"""Two narrow controller-event checks; no model, media or filesystem scan."""
import copy
import json
import unittest
from pathlib import Path
from types import MethodType, SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtWidgets import QAbstractItemView

from voicepack_ui.land_controller import LandWorkspaceController


class CompletedSlotControllerTests(unittest.TestCase):
    def controller(self, *, current=None):
        project = Path(__file__).resolve().parent / 'fixture-not-opened'
        row = {'item_id': 'slot1', 'current_audio': copy.deepcopy(current)}
        view = SimpleNamespace(_active_slot='slot1', _text_dirty=False,
            tree=SimpleNamespace(state=lambda: QAbstractItemView.State.NoState),
            wave=SimpleNamespace(selection=None), player=Mock(), set_error=Mock(), set_slot_state=Mock())
        config = {'project_id': 'project1', 'category': 'land'}
        value = SimpleNamespace(view=view, project=project, project_id='project1', speaker_id='speaker1',
            config=config, store={'revision': 3, 'items': {'slot1': row}},
            _closed=False, has_unsaved_writes=False, _jobs={}, _completion_jobs={},
            _completion_failed={}, _completion_seen={}, _completion_blocked={},
            _completion_owner=SimpleNamespace(_context=(project, config)),
            _completion_snapshot={'completed': {'slot1': {'path': str(project / 'exact.wav'),
                'fingerprint': [1, 2, 200, 4, 5]}}, 'incomplete': {}, 'unknown': {}},
            _wave_jobs={}, _wave_signatures={}, _play_intent={}, _write_errors={},
            exporter=SimpleNamespace(refresh_track=Mock()), _refresh_busy=Mock(), _bind=Mock())
        value._row = lambda identity: value.store['items'].get(identity)
        value._item = lambda identity: (value._row(identity) or {}).get('current_audio') or {}
        value._settings = lambda: {'sample_rate': None}
        value._set_store = lambda store: setattr(value, 'store', copy.deepcopy(store))
        value._audio_identity = LandWorkspaceController._audio_identity
        value._completed_identity = LandWorkspaceController._completed_identity
        for name in ('_selected_identity', '_completion_context_matches', '_completion_unsaved',
                     '_completion_warning', '_observed_completion', '_adopt_completed'):
            setattr(value, name, MethodType(getattr(LandWorkspaceController, name), value))
        value.calls = []
        value.reads = []
        def schedule(name, function, callback, *, writing=False, on_error=None):
            collection = value.calls if writing else value.reads
            collection.append((function, callback, on_error))
            return name + str(len(collection))
        value._schedule = schedule
        return value

    def test_explicit_source_registration_wins_over_unchanged_directory_result(self):
        controller = self.controller()
        controller._audio_item = lambda row: row.get('current_audio') or {}
        controller._job_ids, controller._preparation_sources = set(), {}
        controller.exporter.ensure_prepared = Mock(return_value='prepare-import')
        fresh = {'item_id': 'slot1', 'audio_id': 'explicit-import', 'sha256': 'newsha',
                 'source_kind': 'external', 'task_id': 'source-new',
                 'metadata': {'completion_observed': controller._observed_completion('slot1')}}
        store = {'revision': 4, 'items': {'slot1': {'item_id': 'slot1', 'current_audio': fresh}}}
        def select(identity):
            self.assertFalse(controller._adopt_completed(identity),
                'an unchanged old export must not replace the explicitly imported source')
        controller.select_slot = select
        # set_store can synchronously trigger selection/completion callbacks.
        def set_store(value):
            controller.store = copy.deepcopy(value)
            select('slot1')
        controller._set_store = set_store
        LandWorkspaceController._registered(controller, store, ['slot1'], controller._settings())
        controller.exporter.ensure_prepared.assert_called_once()
        self.assertEqual(controller.calls, [])
        self.assertEqual(controller._item('slot1'), fresh)
        # Reopening loses all in-memory observations; the optional source
        # metadata keeps the user's explicit replacement authoritative.
        controller.store = json.loads(json.dumps(controller.store))
        controller._completion_seen.clear()
        self.assertFalse(controller._adopt_completed('slot1'))
        self.assertEqual(controller.calls, [])
        observed_file = controller._completion_snapshot['completed'].pop('slot1')
        controller._completion_snapshot['incomplete']['slot1'] = 'removed fixture export'
        self.assertFalse(controller._adopt_completed('slot1'))
        self.assertNotIn('slot1', controller._completion_blocked)
        self.assertEqual(controller._item('slot1'), fresh)
        self.assertEqual(controller.calls, [])
        controller._completion_snapshot['incomplete'].clear()
        controller._completion_snapshot['completed']['slot1'] = observed_file
        observed_file['fingerprint'][-1] += 1
        self.assertTrue(controller._adopt_completed('slot1'), 'a later actual file change is still observed')
        self.assertEqual(len(controller.calls), 1)

    def test_empty_slot_adopts_same_snapshot_once_and_ready_does_not_repeat(self):
        controller = self.controller()
        self.assertTrue(controller._adopt_completed('slot1'))
        self.assertTrue(controller._adopt_completed('slot1'))
        self.assertEqual(len(controller.calls), 1, 'an in-flight adoption must merge repeated events')
        current = {'item_id': 'slot1', 'audio_id': 'new', 'sha256': 'sha',
                   'source_kind': 'external', 'task_id': 'source1'}
        result = {'store': {'revision': 4, 'items': {'slot1': {'item_id': 'slot1', 'current_audio': current}}},
                  'item': current, 'track': {'state': 'ready', 'base_id': 'confirmed'}}
        work, done, _ = controller.calls[0]
        with patch('voicepack_backend.land_audio.adopt_completed_export', return_value=result, create=True) as adopt:
            self.assertEqual(work(lambda: False), result)
        adopt.assert_called_once()
        self.assertEqual(adopt.call_args.args[2], controller._completion_snapshot['completed']['slot1'])
        self.assertEqual(adopt.call_args.kwargs['expected_revision'], 3)
        done(result)
        controller.exporter.refresh_track.assert_called_once_with(controller.project, current, result['track'])
        self.assertFalse(controller._adopt_completed('slot1'))
        self.assertEqual(len(controller.calls), 1, 'unchanged fingerprint/current source must not reseal the base')

    def test_unsaved_selection_is_kept_and_failed_fingerprint_never_auto_retries(self):
        current = {'item_id': 'slot1', 'audio_id': 'old', 'sha256': 'oldsha'}
        controller = self.controller(current=current)
        controller.view.wave.selection = (3, 9)
        self.assertTrue(controller._adopt_completed('slot1'))
        self.assertEqual(controller.calls, [])
        self.assertEqual(controller._item('slot1'), current)
        self.assertEqual(controller.view.wave.selection, (3, 9))
        controller.view.player.stop.assert_called_once()
        controller.view.wave.selection = None
        self.assertTrue(controller._adopt_completed('slot1'))
        controller.calls[0][2]('fixture denied')
        self.assertEqual(len(controller.reads), 1)
        controller.reads[0][1](copy.deepcopy(controller.store))
        for _ in range(3):
            self.assertTrue(controller._adopt_completed('slot1'))
        self.assertEqual(len(controller.calls), 1, 'failed IO is retried only by an explicit retry action')
        self.assertEqual(controller._item('slot1'), current)
        self.assertEqual(controller._write_errors, {})
        controller._completion_failed.pop('slot1')
        self.assertTrue(controller._adopt_completed('slot1'))
        self.assertEqual(len(controller.calls), 2)


if __name__ == '__main__':
    unittest.main()
