"""A concurrent from-import can keep the original module while its loader runs."""
import importlib
import importlib.util
import sys
import unittest
from unittest.mock import patch


class ServiceStorageImports(unittest.TestCase):
    def check_forwarder(self, name, attributes):
        implementation = importlib.import_module("voicepack_ui." + name)
        key = "voicepack_backend." + name
        spec = importlib.util.find_spec(key)
        # Keep the same reference a second importer sees before waiting on the
        # module lock. No sleeps or assumptions about the thread scheduler.
        waiting = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {key: waiting}):
            spec.loader.exec_module(waiting)
            for attr in attributes:
                self.assertIs(getattr(waiting, attr), getattr(implementation, attr))
            self.assertIs(sys.modules[key], waiting)

    def test_training_drafts(self):
        self.check_forwarder("training_drafts", (
            "DraftError", "DraftConflict", "TrainingDraftStore", "V5TrainingDraftStore",
        ))

    def test_project_store(self):
        self.check_forwarder("project_store", (
            "ProjectError", "ProjectStore", "_atomic_json_write", "_safe_relative_path",
        ))
