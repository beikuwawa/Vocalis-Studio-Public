"""Thin author operations on the existing audio coordinator's worker pool.

Neutral adapter: no QtWidgets, no completion UI. The optional settings
directory comes from the host (Widgets keeps the application default).
"""
from pathlib import Path

AUTHOR_OPERATIONS = frozenset({"author_adaptation_load", "author_adaptation_save",
    "author_adaptation_preview", "author_adaptation_profile", "author_adaptation_check",
    "author_adaptation_build", "author_adaptation_draft", "author_adaptation_discard_draft"})
AUTHOR_READ_ONLY_OPERATIONS = frozenset({"author_adaptation_preview", "author_adaptation_profile"})


def run_author_adaptation_job(operation, arguments, cancellation, progress=None, *,
                              settings_directory=None):
    if operation not in AUTHOR_OPERATIONS:
        raise ValueError("Unknown author adaptation operation")
    if cancellation.is_set():
        raise InterruptedError("Author adaptation cancelled before starting")
    if operation == "author_adaptation_profile":
        from voicepack_backend.app_settings import AppSettingsStore
        from voicepack_backend.application_paths import get_app_paths
        directory = settings_directory or get_app_paths().data_dir
        return {"profile": AppSettingsStore(directory).load()["profile"]}
    from voicepack_backend.author_adaptation import AuthorAdaptationStore
    store = AuthorAdaptationStore(Path(arguments["project_path"]))
    if operation == "author_adaptation_load":
        return store.load(for_preview=True)
    if operation == "author_adaptation_preview":
        return store.preview(arguments["info"], arguments.get("media_inputs"))
    if operation == "author_adaptation_save":
        result = store.save(arguments["info"], arguments.get("media_inputs"),
            expected_revision=arguments["expected_revision"], cancelled=cancellation.is_set)
        return dict(result, author_committed=True)
    if operation == "author_adaptation_draft":
        result = store.save_draft(arguments["info"], expected_revision=arguments["expected_revision"],
            media_inputs=arguments.get("media_inputs"), cancelled=cancellation.is_set)
        return dict(result, author_committed=True)
    if operation == "author_adaptation_discard_draft":
        result = store.clear_draft(expected_revision=arguments["expected_revision"], cancelled=cancellation.is_set)
        return dict(result, author_committed=True)
    if operation == "author_adaptation_check":
        plan = store.plan_distribution(arguments.get("bank_files", []), arguments["output_path"],
            mode=arguments.get("mode", "full"), info_bank=arguments.get("info_bank", False),
            cover_bank=arguments.get("cover_bank", False), cancelled=cancellation.is_set)
        # Keep coordinator diagnostics outside the exact frozen plan. They are
        # result-envelope fields, not user-confirmed package entries.
        return {"plan": plan}
    result = store.build_distribution(arguments["plan"],
        overwrite_confirmed=arguments.get("overwrite_confirmed", False),
        cancelled=cancellation.is_set,
        progress=(lambda stage, done, total: progress(done, total)) if progress else None)
    return dict(result, author_committed=True)
