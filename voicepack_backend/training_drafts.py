"""Share training draft classes and exception identities with the desktop service."""

from voicepack_ui import training_drafts as _impl


def __getattr__(name):
    # A concurrent importer can already hold this module. Keep it in place.
    return getattr(_impl, name)
