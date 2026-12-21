"""Shared installer selection and download accounting.

The retained model family is one installation unit: Pro Plus, V4, V5 Dev and
V5 Turbo share legacy tools/frontends and the V5 runtime. A component-only
repair may not silently turn that family into per-model on-demand downloads.
Old preset names remain readable but install the same complete model family.
FFmpeg-only diagnostics remain independent. ASR is kept in the default full
install; the historical explicit --skip-whisper flag only omits its large-v3
weight, never removes the existing ASR engine/languages or user resources.

The upstream legacy archive is still the pinned acquisition source. Installer
staging projects it to the separately audited core profile before publication;
archive/cache bytes are never advertised as installed-space savings.
"""

# This tuple is the GUI panel's DISPLAY order: installer_gui builds one row per entry at this
# exact index, so renaming a component breaks the row lookup and reordering silently reshuffles
# the panel. It is deliberately NOT the installer's order: Installer._steps() runs whisper sixth
# (dependency order, its docstring says why) and Installer.plan() reports it last (historical
# check order, its comment says why). What must stay in step is membership, not order: a new
# component has to appear in all three lists, which OrderContractTests locks.
COMPONENTS = ("legacy", "shared", "whisper", "v5_source", "v5_runtime", "v5_models", "ffmpeg")

# name -> the components it cannot be installed without. See the module docstring for the evidence
# and for the two transitive consequences (v5_runtime and v5_models both reach legacy through shared).
DEPENDENCIES = {
    "legacy": (),
    "shared": ("legacy",),
    "whisper": ("legacy",),
    "v5_source": (),
    "v5_runtime": ("v5_source", "shared"),
    "v5_models": ("shared",),
    "ffmpeg": (),
}

LABELS = {
    "legacy": "V2 Pro Plus / V4 核心运行时与源码",
    "shared": "四款底模与共用文本/训练资源",
    "whisper": "Whisper large-v3 转写模型",
    "v5_source": "V5 源码包",
    "v5_runtime": "V5 独立运行环境（含语言资源）",
    "v5_models": "V5 权重",
    "ffmpeg": "导出用 FFmpeg",
}

# What a user gets for keeping it, as text: the download totals come from pinned_bytes(), which is
# the only place a number may live, so these lines cannot drift into pretending to be a budget.
DESCRIPTIONS = {
    "legacy": "已裁剪的 Pro Plus / V4 后端；共享 FFmpeg、ASR 和词典仍保留",
    "shared": "保留四款的底模、s1v3.ckpt、BERT、HuBERT、G2PW、OpenJTalk",
    "whisper": "参考音频自动转写；只在用旧版 ASR 时才需要",
    "v5_source": "官方 V5 源码与已审计基线",
    "v5_runtime": "V5 自己的 CPython 3.12 与 torch 等依赖",
    "v5_models": "v5dev / v5turbo 的 s2G 与 vocoder 权重",
    "ffmpeg": "导出与音效处理用；与旧版运行时的 ffmpeg 是两个独立副本",
}

# Honest caveats for the numbers pinned_bytes() can offer; a component missing from that dict has
# no pinned total at all, and an interface must say so instead of showing nothing.
SIZE_NOTES = {
    "v5_runtime": "含 CPython、固定 Torch/torchaudio、已登记 wheel 与语言包；其余 pip 解析依赖另计",
    "v5_source": "源码包体积未固定",
    "ffmpeg": "归档体积未固定，只有 SHA-256 固定",
}

# Practical groupings, as structure only: a preset is a set of components that installs something
# coherent, and every one of them is closed under DEPENDENCIES (a preset that needed a silent
# pull-in would be a lie about what it installs). The wording belongs to whoever displays it — the
# CLI prints Chinese from LABELS, the launcher has its own bilingual tables.
# Model components are one installation unit. Old preset names stay readable
# for saved installer drafts, but cannot create an unsupported partial model set.
MODEL_COMPONENTS = ("legacy", "shared", "v5_source", "v5_runtime", "v5_models")
PRESETS = {"full": COMPONENTS, "v5": COMPONENTS, "legacy": COMPONENTS}


class ComponentPlanError(ValueError):
    pass


def normalize(value):
    """Accept the spellings a person actually types: v5-models, V5 models, shared."""
    name = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return name


def validated(values):
    """Normalize a list of user spellings, refusing anything the graph does not know.

    Both the requested names and the skipped ones go through here: a typo in a skip would otherwise
    read as "skip nothing" and quietly install the component the person meant to leave out.
    """
    names = []
    for value in values:
        name = normalize(value)
        if name not in COMPONENTS:
            raise ComponentPlanError("未知组件：%s（可用：%s）" % (value, ", ".join(COMPONENTS)))
        names.append(name)
    return names


def resolve(requested):
    """The closure of a selection: every requested component plus what it cannot do without.

    Returns (selected, added). ``added`` maps a component name to the list of already-selected
    components that pulled it in, which is what an interface has to say out loud when a user
    unticks a box and it comes back. Unknown names raise: a typo in a selection must not install a
    different set of components than the one asked for.
    """
    wanted = set(validated(requested))
    model_sources = tuple(name for name in MODEL_COMPONENTS if name in wanted)
    added = {}
    if model_sources:
        for name in MODEL_COMPONENTS:
            if name not in wanted:
                wanted.add(name)
                added[name] = list(model_sources)
    pending = list(sorted(wanted, key=COMPONENTS.index))
    while pending:
        name = pending.pop(0)
        if name in MODEL_COMPONENTS:
            for requirement in MODEL_COMPONENTS:
                if requirement not in wanted:
                    wanted.add(requirement)
                    added.setdefault(requirement, []).append(name)
                    pending.append(requirement)
        for requirement in DEPENDENCIES[name]:
            if requirement in wanted:
                continue
            wanted.add(requirement)
            added.setdefault(requirement, []).append(name)
            pending.append(requirement)
    # Report every kept component that needs the pulled-back one, not just the first one found:
    # "shared came back" is a much easier decision to make when it names both V5 entries that need
    # it instead of one of them.
    final = tuple(name for name in COMPONENTS if name in wanted)
    return final, {name: sorted(set(sources) | {source for source in final if name in DEPENDENCIES[source]},
                                key=COMPONENTS.index)
                   for name, sources in added.items() if sources}


def required_by(name):
    """Direct dependents of a component, for the "if you drop this, these go too" hint."""
    return tuple(other for other in COMPONENTS if name in DEPENDENCIES[other])


def added_note(name, sources):
    """One line saying why a declined component came back; one wording for the CLI and the GUI."""
    return "%s 已自动带上：四款模型一起安装；%s 需要它" % (
        LABELS.get(name, name), "、".join(LABELS.get(value, value) for value in sources))


def normalized_manifest(profile, source, destination):
    """把某组件的清单归一化成 verify 认的形状并落一份临时清单。

    各组件清单字段名不一致（ffmpeg 是 size_bytes，gsv 还带 source_* 冗余字段），
    而 deployment._verify_files 只读 size 与 sha256。唯一实现：旧 GUI
    （installer_gui.normalized_manifest）与 IPC 服务的 verify 子进程都调这里。

    ``profile`` 只用于报错时说明是哪一组清单（返回/异常文案里的可读标签）。
    返回 ``{相对路径: {size, sha256}}``。
    """
    import json as _json
    from pathlib import Path as _Path

    source = _Path(source)
    destination = _Path(destination)
    label = str(profile or source.name)
    data = _json.loads(source.read_text(encoding="utf-8"))
    files = data.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("清单没有逐文件记录：%s" % label)
    entries = {}
    for relative, entry in files.items():
        if not isinstance(entry, dict):
            continue
        size = entry.get("size", entry.get("size_bytes"))
        digest = entry.get("sha256")
        if isinstance(size, int) and isinstance(digest, str) and digest:
            entries[relative] = {"size": size, "sha256": digest}
    if not entries:
        raise ValueError("清单里没有可校验的条目：%s" % label)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(_json.dumps({"files": entries}, ensure_ascii=False),
                           encoding="utf-8", newline="")
    return entries


def pinned_bytes():
    """{component: pinned download bytes}; anything without a pinned total is absent, not guessed.

    Imported lazily: this module is a leaf by design (the installer imports it, the probe registry
    must not have to) and a number here must never drift from what actually gets fetched.
    ``v5_source`` and ``ffmpeg`` have no pinned archive size in the code at all, and the remaining pip set
    behind ``v5_runtime`` resolves at install time. Candidate totals include
    alternate asset acquisition paths and caches may reduce actual transfer;
    they are neither an installed-size estimate nor a free-space requirement.
    """
    from . import deployment, setup_assets, setup_install, v5_deployment, v5_language_deployment

    def total(entries):
        return sum(entry["size"] if isinstance(entry, dict) else entry[0] for entry in entries.values())

    def pinned_archive_bytes():
        # ARCHIVES 条目在上游测试夹具里可不带 size（部署从下载侧取，条目只钉 relative/files）；
        # 与本模块「宁缺毋猜」的哲学一致：无钉值的条目不计入总数，而不是假装是 0 以外的数。
        return sum(entry["size"] for entry in setup_assets.ARCHIVES.values()
                   if isinstance(entry, dict) and "size" in entry)

    return {
        "legacy": setup_install.LEGACY_SIZE,
        "shared": total(setup_assets.MODEL_FILES) + pinned_archive_bytes(),
        "whisper": total(deployment.WHISPER_FILES),
        "v5_models": total(v5_deployment.MODEL_FILES),
        "v5_runtime": setup_install.V5_PYTHON_SIZE + total(v5_deployment.URL_WHEELS)
        + total(v5_deployment.TORCH_WHEELS) + v5_language_deployment.ARCHIVE_SIZE,
    }
