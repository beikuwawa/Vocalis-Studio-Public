"""Read-only shared dictionaries; never import an older Python package tree."""

import os
from pathlib import Path

from .bundles import V5_BUNDLE, shared_root_from_source
from .runtime_diagnostics import count, span, timed

OPEN_JTALK_FILES = ("sys.dic", "unk.dic", "char.bin", "matrix.bin")
NLTK_ENG_FILES = tuple("averaged_perceptron_tagger_eng." + part + ".json"
                       for part in ("weights", "tagdict", "classes"))
NLTK_RESOURCE_REVISION = "550b6625bcef1f2abff2ff770a5a0d272c9c6b2a"
NLTK_ENG_IDENTITIES = {
    NLTK_ENG_FILES[0]: (5677744, "789e8e35f6fac656d9b7eccea29ba4e8a137cbb5b525dd31f39e4291a9e80832"),
    NLTK_ENG_FILES[1]: (25788, "4c713731cb06727736962bc8cd94ad919217a040e76691059af99bc0c2c9c246"),
    NLTK_ENG_FILES[2]: (285, "d152ffa69d45b8357276341a3d592c6c025911d52ec0d9068d4f382560dd48b6"),
}


@timed("language_resources.environment")
def language_environment(source_root, shared_root=None, *, local_source=None):
    """Return local data paths before any GSV/text SDK import.

    V5's CP312 pyopenjtalk wheel does not include its dictionary. Reuse the
    already distributed dictionary as data, without adding legacy site-packages
    to sys.path. A missing/empty dictionary is an error, never a download request.
    """
    source = Path(source_root).resolve()
    if local_source is not None:
        python = Path(local_source["python"])
        runtime = python.parent.parent if python.parent.name.casefold() == "scripts" else python.parent
        shared = Path(local_source["shared"])
        candidates = (runtime / "resources", runtime, runtime / "Lib", source / "resources", shared / "resources")
        corpora = [path / "nltk_data" for path in candidates if (path / "nltk_data").is_dir()]
        dictionaries = [path / "open_jtalk_dic_utf_8-1.11" for path in
                        (*candidates, runtime / "Lib/site-packages/pyopenjtalk")]
        dictionary = next((path for path in dictionaries if all((path / name).is_file() for name in OPEN_JTALK_FILES)), None)
        env = {}
        if corpora:
            env["NLTK_DATA"] = os.pathsep.join(map(str, dict.fromkeys(corpora)))
        if dictionary is not None:
            env["OPEN_JTALK_DICT_DIR"] = str(dictionary)
        return env
    from .runtime_profile import resolve_runtime
    profile = resolve_runtime(source)
    if profile is not None:
        # The unified profile carries data-only copies. Never reintroduce an
        # older Python package directory into the new interpreter's search path.
        data = profile.resources
        dictionary = data / "open_jtalk_dic_utf_8-1.11"
        tagger = data / "nltk_data/taggers/averaged_perceptron_tagger_eng"
        required_files = ([dictionary / name for name in OPEN_JTALK_FILES] +
                          [tagger / name for name in NLTK_ENG_FILES])
        count("language_resources.presence.files", len(required_files))
        with span("language_resources.presence"):
            missing = [path for path in required_files
                       if not path.is_file() or not path.stat().st_size]
        if missing:
            raise ValueError("统一GSV语言资源缺失；禁止自动下载或回退旧环境：" +
                             ", ".join(str(path) for path in missing))
        return {"NLTK_DATA": str(data / "nltk_data"), "OPEN_JTALK_DICT_DIR": str(dictionary)}
    shared = Path(shared_root).resolve() if shared_root is not None else shared_root_from_source(source)
    resources = []
    for root in (source, shared):
        for relative in ("resources/nltk_data", "nltk_data", "runtime/nltk_data", "runtime/Lib/nltk_data",
                         "runtime/Lib/site-packages/nltk_data"):
            path = root / relative
            if path.is_dir() and str(path) not in resources:
                resources.append(str(path))
    env = {"NLTK_DATA": os.pathsep.join(resources)}
    dictionary = shared / "runtime/Lib/site-packages/pyopenjtalk/open_jtalk_dic_utf_8-1.11"
    required = source.name == V5_BUNDLE and source.parent.name == "bundles"
    missing = [dictionary / name for name in OPEN_JTALK_FILES
               if not (dictionary / name).is_file() or not (dictionary / name).stat().st_size]
    if required and missing:
        raise ValueError("缺少完整的本地日语OpenJTalk词典；禁止自动下载：" + ", ".join(str(path) for path in missing))
    if required:
        tagger = source / "resources/nltk_data/taggers/averaged_perceptron_tagger_eng"
        missing_tagger = [tagger / name for name in NLTK_ENG_FILES
                          if not (tagger / name).is_file() or not (tagger / name).stat().st_size]
        if missing_tagger:
            raise ValueError("缺少新版NLTK英语JSON词性数据；禁止自动下载：" +
                             ", ".join(str(path) for path in missing_tagger))
    if not missing:
        env["OPEN_JTALK_DICT_DIR"] = str(dictionary)
    return env


@timed("language_resources.verify")
def verify_language_resources(source_root, *, hash_provider=None, local_source=None):
    """Task-side byte gate for published V5 English data; no model loading."""
    from .storage import file_hash, read_json
    source = Path(source_root).resolve()
    if local_source is not None:
        # External language assets use the source's explicit local paths.
        # Presence is checked in language_environment before import.
        return
    from .runtime_profile import resolve_runtime, verify_resources
    profile = resolve_runtime(source)
    if profile is not None:
        count("language_resources.verify.unified_profile", 1)
        # This includes OpenJTalk, the existing English corpus/tagger and the
        # fixed new JSON tagger; no import from either retired site-packages.
        verify_resources(profile, hash_provider=hash_provider)
        return
    if source.name != V5_BUNDLE or source.parent.name != "bundles":
        count("language_resources.verify.no_fixed_v5_gate", 1)
        return
    manifest = read_json(source / "resources/language_resources_manifest.json")
    if manifest.get("revision") != NLTK_RESOURCE_REVISION or manifest.get("bundle_id") != V5_BUNDLE:
        raise ValueError("V5英语数据来源与固定发布不符")
    tagger = source / "resources/nltk_data/taggers/averaged_perceptron_tagger_eng"
    hasher = file_hash if hash_provider is None else hash_provider
    for name, (size, digest) in NLTK_ENG_IDENTITIES.items():
        count("language_resources.verify.v5_json_files", 1)
        path = tagger / name
        if not path.is_file() or path.stat().st_size != size or hasher(path) != digest:
            raise ValueError("固定NLTK英语JSON资源校验失败：" + str(path))


def disable_open_jtalk_download(module):
    """Bind the SDK's real download entry to a clear offline failure."""
    extractor = getattr(module, "_extract_dic", None)
    if not callable(extractor):
        raise RuntimeError("pyopenjtalk下载入口未核实，禁止使用未知SDK自动下载行为")
    def forbidden(*args, **kwargs):
        value = getattr(module, "OPEN_JTALK_DICT_DIR", "")
        if isinstance(value, bytes):
            value = value.decode("utf8", errors="replace")
        raise RuntimeError("缺少本地OpenJTalk词典；禁止自动下载：" + str(value))
    module._extract_dic = forbidden
    return "_extract_dic"
