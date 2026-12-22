"""Share the existing project storage implementation with the desktop service."""

from voicepack_ui import project_store as _impl


def __getattr__(name):
    # A concurrent importer can already hold this module. Keep it in place.
    return getattr(_impl, name)
