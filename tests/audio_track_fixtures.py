"""Explicit immutable track descriptors for isolated UI routing checks."""
import copy


def track_record_fixture(item, path, sha256, *, rate=48000, channels=1, frames=4800,
                         track_id='fixture-track', preparation_id='fixture-ready'):
    specification = dict(sample_rate=rate, channels=channels, sample_width=2,
        frames=frames, encoding='pcm_s16le')
    state = dict(schema_version=1, original_path=str(path), original_sha256=sha256,
        original_frames=frames, rate=rate, channels=channels, width=2,
        segments=[[0, frames]], undo=[], redo=[])
    source_item = copy.deepcopy(item)
    source_item.setdefault('speaker_id', '')
    source_item.setdefault('task_id', '')
    return dict(kind='audio_track', state='ready', ready_status='ready',
        track_id=track_id, base_id=track_id, preparation_id=preparation_id,
        source_item=source_item, source_path=item.get('audio_path'), source_sha256=item.get('sha256'),
        base_audio_path=str(path), base_sha256=sha256, base_specification=copy.deepcopy(specification),
        clip_specification=copy.deepcopy(specification), audio_path=str(path), export_sha256=sha256,
        sample_rate=rate, channels=channels, frame_count=frames,
        edit_state=state, edit_revision=0, **{key: item[key] for key in
            ('speaker_id', 'task_id', 'audio_id', 'text_revision') if key in item})
