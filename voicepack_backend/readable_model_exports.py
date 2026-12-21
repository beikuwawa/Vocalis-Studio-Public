"""Readable names for verified project exports; never copies model tensors."""
import copy
from pathlib import Path

from .project_paths import compact_storage, read_project_descriptor, speaker_resource_name


def name_verified_exports(request, exports, receipt):
    """Rename only this run's validated exports before their index is committed.

    Checkpoints and frozen requests remain untouched. The final pair is still
    bound by task, epoch, hashes and loader receipts, never by the new basename.
    """
    if not compact_storage(request['project_path']):
        return exports, receipt
    config = read_project_descriptor(request['project_path'])
    speaker = next(row for row in config['speakers'] if row['id'] == request['speaker_id'])
    name = speaker_resource_name(speaker.get('resource_dir') or speaker['name'])
    final = str(receipt['final_export'])
    mapping, destinations = {}, set()
    for value in exports:
        path = Path(value)
        epoch = receipt.get('export_epochs', {}).get(str(path))
        if type(epoch) is not int or epoch < 1:
            raise ValueError('验证回执缺少有效的训练轮次：' + str(path))
        label = f'{name}_e{epoch}'
        target = path.with_name(label + path.suffix)
        key = str(target).casefold()
        if key in destinations or (target.exists() and target != path):
            raise ValueError('可读模型文件名冲突，未覆盖旧权重：' + str(target))
        destinations.add(key)
        mapping[str(path)] = str(target)
    moved = []
    try:
        for old, new in mapping.items():
            if old != new:
                Path(old).rename(new)
                moved.append((old, new))
    except BaseException:
        for old, new in reversed(moved):
            Path(new).rename(old)
        raise
    result = copy.deepcopy(receipt)
    result['original_export_names'] = mapping
    result['final_export'] = mapping[final]
    result['final_exports'] = [mapping[p] for p in result.get('final_exports', [final])]
    result['export_epochs'] = {mapping.get(p, p): epoch for p, epoch in result.get('export_epochs', {}).items()}
    return [mapping[str(path)] for path in exports], result
