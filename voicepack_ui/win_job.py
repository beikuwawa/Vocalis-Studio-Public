"""Legacy Widgets import for the shared win_job implementation."""

import sys

from voicepack_backend import win_job

sys.modules[__name__] = win_job
