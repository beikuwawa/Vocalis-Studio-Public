"""Legacy Widgets import for the shared gsv_task_contract implementation."""

import sys

from voicepack_backend import gsv_task_contract

sys.modules[__name__] = gsv_task_contract
