"""Share the existing project storage implementation with the desktop service."""

import sys

from voicepack_ui import project_store

sys.modules[__name__] = project_store
