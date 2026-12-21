"""Share training draft classes and exception identities with the desktop service."""

import sys

from voicepack_ui import training_drafts

sys.modules[__name__] = training_drafts
