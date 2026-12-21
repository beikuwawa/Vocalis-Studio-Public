"""Legacy Widgets import for the shared packaging_jobs implementation."""

import sys

from voicepack_backend import packaging_jobs

sys.modules[__name__] = packaging_jobs
