"""Legacy Widgets import for the shared gsv_task_manager implementation."""

import sys

from voicepack_backend import gsv_task_manager

sys.modules[__name__] = gsv_task_manager
