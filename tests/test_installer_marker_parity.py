"""P3 #14 + #11: the component marker set must live in exactly one place, spelled one way.

``install.ps1`` used to carry its own ``Get-ComponentState`` table - nine marker paths written a
second time, plus two Chinese label tables to print them. The script now hands the whole component
verdict to the backend (``setup_install`` plan / verify), so the launcher's ``MARKERS`` is the only
copy of those paths on the machine. This guard is what keeps that true: a re-added literal path in
the script, or a label added to one GUI table but not the other, fails here without running either
installer.

The V5 half of those paths is spelled from ``voicepack_backend.bundles.V5_BUNDLE`` rather than
written out again in the GUI, so the marker rows below anchor against that constant: if the pinned
bundle id ever moves, the panel follows automatically instead of quietly looking for the old
directory.

Deliberately thin: no PowerShell parsing, no second implementation of anything - token assertions
only, exactly the shape of the deletion. Comparisons are normalised on BOTH sides, because a
one-sided normalisation is an assertion that silently degrades into a no-op.
"""

import os
import posixpath
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from voicepack_backend import bundles  # noqa: E402
from voicepack_ui import installer_gui  # noqa: E402


def forward_slash(text):
    """Collapse either spelling of a relative path onto the one the comparison uses.

    Used on both sides of every containment check below. Normalising only the script and matching
    it against raw ``MARKERS`` entries would bet that the markers stay forward-slashed forever: the
    day somebody writes them with backslashes, ``assertNotIn`` can never fire again and the guard
    becomes an empty assertion that is permanently green.
    """
    return text.replace("\\", "/")


class MarkerParityTests(unittest.TestCase):
    def setUp(self):
        # utf-8-sig: the script is authored with a BOM (see the encoding guard), and a plain utf-8
        # read would leave \ufeff on the first line.
        script = (installer_gui.ROOT / "scripts" / "install.ps1").read_text(encoding="utf-8-sig")
        self.ps1 = forward_slash(script)

    def test_the_script_carries_no_copy_of_the_marker_table(self):
        # What this guards is "no second copy of the marker set in the script", NOT "the script may
        # never have a function with this name". The deleted Get-ComponentState was only a problem
        # because it re-listed every marker path and its own Chinese labels, so the GUI and the
        # script could - and did - drift apart. A future helper is fine as long as it asks the
        # backend plan() or reads the same single source; then the path assertions below stay green
        # while these symptom tokens may legitimately reappear.
        self.assertNotIn("function Get-ComponentState", self.ps1)
        # The two label tables that only that function read are gone with it, for the same reason.
        self.assertNotIn("Component markers:", self.ps1)
        self.assertNotIn("Missing marker(s): ", self.ps1)

    def test_no_marker_path_is_written_a_second_time_in_the_script(self):
        for label, relative in installer_gui.MARKERS:
            self.assertNotIn(forward_slash(relative), self.ps1, label)

    def test_marker_paths_are_forward_slash_relative_paths(self):
        # Shape, not value: CheckWorker does ``ROOT / relative``, install-style backslashes would
        # make the comparison above ambiguous, and an absolute or escaping path would silently check
        # some other machine's directory.
        for label, relative in installer_gui.MARKERS:
            self.assertIsInstance(relative, str, label)
            self.assertNotIn("\\", relative, label)
            self.assertFalse(relative.startswith("/"), label)
            self.assertFalse(Path(relative).is_absolute(), label)
            self.assertNotIn("..", relative.split("/"), label)
            self.assertEqual(posixpath.normpath(relative), relative, label)
            self.assertTrue((installer_gui.ROOT / relative).is_absolute(), label)

    def test_every_marker_has_a_display_name_and_every_name_has_a_marker(self):
        # Adding a marker without its Chinese label silently prints the raw English key; adding a
        # label without a marker leaves an entry no check can ever set.
        labels = [label for label, _ in installer_gui.MARKERS]
        self.assertEqual(len(labels), len(set(labels)), "duplicate marker label")
        self.assertEqual(set(labels), set(installer_gui.MARKER_LABEL))

    def test_the_v5_paths_come_from_the_backend_bundle_constant(self):
        # 包 id 只有一个来源：voicepack_backend/bundles.py（后端按它路由）。GUI 再手打一遍字面量，
        # 就会出现「固定包换了、面板还在找旧目录」这种各自漂移，而且两边都显示正常。
        bundle_dir = "tool/gsv/bundles/" + bundles.V5_BUNDLE
        marker = dict(installer_gui.MARKERS)
        self.assertEqual(marker["V5 source"], bundle_dir + "/component_manifest.json")
        self.assertEqual(marker["V5 runtime"], bundle_dir + "/runtime/python.exe")
        self.assertEqual(marker["language resources"],
                         bundle_dir + "/resources/language_resources_manifest.json")
        roots = {component: (root, manifest)
                 for component, root, manifest in installer_gui.VERIFY_TARGETS}
        self.assertEqual(roots["v5_language"],
                         (bundle_dir, bundle_dir + "/resources/language_resources_manifest.json"))
        self.assertEqual(installer_gui.V5_BUNDLE_DIR, bundle_dir)
        # The literal belongs to the backend only: not in a path, not in a comment either, because
        # a comment naming the old id is exactly what misleads the next reader after a drift.
        source = Path(installer_gui.__file__).read_text(encoding="utf-8")
        self.assertNotIn(bundles.V5_BUNDLE, source)
        self.assertNotIn(bundles.V5_BUNDLE, source)

    def test_the_language_marker_path_is_the_verified_manifest_path(self):
        # #11: the quick marker for v5_language has to be the very file the deployment writes and
        # the full verify reads - a third spelling would make the two checks disagree.
        targets = {component: manifest
                   for component, _root, manifest in installer_gui.VERIFY_TARGETS}
        marker = dict(installer_gui.MARKERS)
        self.assertIn("language resources", marker)
        self.assertEqual(marker["language resources"], targets["v5_language"])


if __name__ == "__main__":
    unittest.main()
