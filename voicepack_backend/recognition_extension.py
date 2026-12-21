"""Optional recognition provider boundary; no AimerWT wire format is assumed."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence


class RecognitionExtensionError(ValueError):
    pass


class RecognitionProvider(Protocol):
    def generate(self, *, project: Mapping[str, Any], artifacts: Sequence[Path],
                 confirmed_metadata: Mapping[str, Any]) -> Mapping[str, Any]:
        """Implement the separately verified author-end protocol, or raise."""
        ...


def generate_recognition_info(*, project, artifacts, confirmed_metadata, provider=None):
    """Never called by ordinary validation/distribution/build operations.

    The caller must explicitly obtain the user's opt-in and confirmed metadata.
    No default provider, file name, schema, upload or public profile exists here.
    """
    if provider is None:
        raise RecognitionExtensionError("AimerWT 识别信息暂未接入；普通核对、分配和 FMOD 构建不受影响。")
    if not artifacts:
        raise RecognitionExtensionError("识别信息扩展需要实际构建产物。")
    verified = []
    for artifact in artifacts:
        path = Path(artifact)
        if not path.is_file() or path.is_symlink() or path.stat().st_size == 0:
            raise RecognitionExtensionError("识别信息扩展收到无效的构建产物。")
        verified.append(path)
    if not isinstance(project, Mapping) or not isinstance(confirmed_metadata, Mapping):
        raise RecognitionExtensionError("识别信息扩展需要用户明确确认的项目与作品资料。")
    result = provider.generate(project=project, artifacts=tuple(verified), confirmed_metadata=confirmed_metadata)
    if not isinstance(result, Mapping):
        raise RecognitionExtensionError("识别信息扩展没有返回有效结果。")
    return dict(result)
