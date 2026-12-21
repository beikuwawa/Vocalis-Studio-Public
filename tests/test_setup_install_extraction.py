"""Block-parallel 7z extraction: listing parsing, grouping, and fallback behaviour.

Covers the grouping plan's shape, the cap on simultaneously running children, one per-run
7z log directory (plus pruning of older runs), the failure class the installer reports, and
the wiring that lets a dead publish's staged tree be adopted instead of re-extracted.

A fake extractor stands in for the pinned 7za, so these tests do not need the host
toolchain. Timing and byte equality on the real archive are measured separately under
verification/, not asserted here -- including the memory pressure that made 8 concurrent
decoders fail once, which no fake process can reproduce.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from voicepack_backend import setup_install

MEMBERS = [
    # (archive path, size, attributes, block)
    ("bundle", 0, "D", ""),
    ("bundle\\src", 0, "D", ""),
    ("bundle\\src\\a.py", 11, "A", "1"),
    ("bundle\\src\\b.py", 22, "A", "1"),
    ("bundle\\src\\c.py", 33, "A", "1"),
    ("bundle\\src\\empty.txt", 0, "A", ""),
    ("bundle\\tool", 0, "DA", ""),
    ("bundle\\tool\\x.bin", 5, "A", "2"),
    ("bundle\\runtime", 0, "D", ""),
    ("bundle\\runtime\\python.exe", 7, "A", "3"),
    ("bundle\\webui.py", 3, "A", "3"),
]


def members_with_whole_blocks(extra):
    """MEMBERS plus ``extra`` single-member whole blocks: more groups than the cap.

    extract_concurrency only bites when the group list is longer than segments+2, which is
    the pinned archive's own shape (9 blocks). Four groups can never tell a cap of 4 apart
    from a cap of 8, because the launcher only has four children to start.
    """
    return list(MEMBERS) + [("bundle\\src\\bulk%d.bin" % index, 4, "A", str(100 + index))
                            for index in range(extra)]


def listing_text(members=MEMBERS):
    return "\n\n".join("Path = %s\nSize = %s\nAttributes = %s\nBlock = %s"
                       % (path, size, attributes, block) for path, size, attributes, block in members)


def records_of(members=MEMBERS):
    return setup_install.parse_7z_listing(listing_text(members))


class FakeProcess:
    """A child that keeps running until its ``release_after``-th poll, then reports its code.

    The default 0 preserves the timing every existing assertion was written against:
    run_7z_groups starts a whole batch before its first poll sweep, so with an immediate
    answer each child is still counted live inside that batch and retired in the next
    sweep. A positive number holds the batch across sweeps, which is what makes the count
    of simultaneously live children observable instead of incidental.
    """

    def __init__(self, returncode, tracker=None, release_after=0):
        self.returncode = returncode
        self.tracker = tracker
        self.release_after = release_after
        self.polls = 0
        self.retired = False

    def poll(self):
        self.polls += 1
        if self.polls <= self.release_after:
            return None
        if self.tracker is not None and not self.retired:
            self.retired = True
            self.tracker.retire_child()
        return self.returncode


class FakeExtractor:
    """Answers the two 7za calls the product makes and writes the asked-for members.

    ``live``/``max_live`` count the children standing at the same moment: the concurrency
    cap is only visible through them, since every other observable of the run is the same.
    """

    def __init__(self, target, members=MEMBERS, fail_labels=(), release_after=0):
        self.target, self.members = Path(target), members
        self.fail_labels = set(fail_labels)
        self.release_after = release_after
        self.live = 0
        self.max_live = 0
        self.extract_commands = []
        self.group_commands = []

    def start_child(self):
        self.live += 1
        self.max_live = max(self.max_live, self.live)

    def retire_child(self):
        self.live -= 1

    def run(self, command, **kwargs):
        argv = [str(item) for item in command]
        if "l" in argv:
            return subprocess.CompletedProcess(argv, 0, listing_text(self.members), "")
        if kwargs.get("check"):
            self.extract_commands.append(argv)
            self.materialise([record[0] for record in self.members])
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise AssertionError("unexpected extractor call: %s" % argv)

    def popen(self, command, **kwargs):
        argv = [str(item) for item in command]
        self.group_commands.append(argv)
        label = Path(argv[-1]).stem
        self.start_child()
        if label in self.fail_labels:
            return FakeProcess(2, self, self.release_after)
        with open(argv[-1].lstrip("@"), encoding="ascii") as handle:
            self.materialise([line.strip().replace("\\", "/") for line in handle if line.strip()])
        return FakeProcess(0, self, self.release_after)

    def materialise(self, names):
        wanted = {record[0].replace("\\", "/"): record for record in self.members}
        for name in names:
            record = wanted[name.replace("\\", "/")]
            destination = self.target.joinpath(*PurePosixPath(name).parts)
            if "D" in record[2]:
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(b"0" * record[1])


class ListingTests(unittest.TestCase):
    def test_records_keep_the_fields_the_planner_needs(self):
        records = records_of()
        self.assertEqual(len(records), len(MEMBERS))
        by_name = {str(record["path"]): record for record in records}
        self.assertTrue(by_name["bundle/src"]["directory"])
        self.assertTrue(by_name["bundle/tool"]["directory"])
        self.assertEqual(by_name["bundle/src/a.py"]["block"], "1")
        self.assertEqual(by_name["bundle/src/a.py"]["size"], 11)
        self.assertEqual(by_name["bundle/src/empty.txt"]["size"], 0)
        self.assertEqual(by_name["bundle/src/empty.txt"]["block"], "")

    def test_links_and_special_paths_are_rejected(self):
        for member in [("bundle\\link", 0, "L", ""), ("bundle\\dir_link", 0, "DL", "")]:
            with self.assertRaisesRegex(setup_install.InstallError, "拒绝压缩包链接"):
                setup_install.parse_7z_listing(listing_text([member]))
        with self.assertRaisesRegex(setup_install.InstallError, "拒绝压缩包链接"):
            setup_install.parse_7z_listing("Path = bundle/x\nSize = 1\nSymbolic Link = y\nBlock = 1")
        for path in ("../escape", "C:/absolute", "/rooted", "bundle\\..\\x"):
            with self.assertRaises(setup_install.InstallError):
                setup_install.parse_7z_listing(listing_text([("bundle", 0, "D", ""), (path, 1, "A", "1")]))

    def test_case_insensitive_duplicates_and_empty_listing_are_rejected(self):
        with self.assertRaisesRegex(setup_install.InstallError, "大小写无关重名"):
            setup_install.parse_7z_listing(listing_text([("bundle/a.py", 1, "A", "1"), ("bundle/A.py", 1, "A", "1")]))
        with self.assertRaisesRegex(setup_install.InstallError, "没有取得可校验的7z文件清单"):
            setup_install.parse_7z_listing("System INFO = nothing\n\n")


class PlanningTests(unittest.TestCase):
    def test_biggest_block_is_cut_into_ordered_segments(self):
        plan = setup_install.plan_7z_extraction(records_of(), 2)
        # Segments first, then the remaining blocks largest-first: the long jobs start
        # while the slots are still free.
        labels = [label for label, _members in plan["groups"]]
        self.assertEqual(labels, ["block1-seg1of2", "block1-seg2of2", "block3", "block2"])
        groups = dict(plan["groups"])
        self.assertEqual([str(path) for path in groups["block1-seg1of2"]], ["bundle/src/a.py"])
        self.assertEqual([str(path) for path in groups["block1-seg2of2"]], ["bundle/src/b.py", "bundle/src/c.py"])
        self.assertEqual([str(path) for path in groups["block3"]], ["bundle/runtime/python.exe", "bundle/webui.py"])
        self.assertEqual([str(path) for path in plan["empty_files"]], ["bundle/src/empty.txt"])

    def test_all_parents_are_scheduled_before_children_start(self):
        plan = setup_install.plan_7z_extraction(records_of(), 3)
        created = [str(path) for path in plan["directories"]]
        self.assertEqual(created, sorted({
            "bundle", "bundle/src", "bundle/tool", "bundle/runtime"}))
        self.assertNotIn("bundle/src/empty.txt", created)

    def test_one_segment_keeps_the_whole_block_in_a_single_group(self):
        plan = setup_install.plan_7z_extraction(records_of(), 1)
        self.assertEqual([label for label, _members in plan["groups"]], ["block1-seg1of1", "block3", "block2"])

    def test_members_at_the_archive_root_are_scheduled_without_a_parent(self):
        records = records_of([("a.bin", 4, "A", "1"), ("b.bin", 5, "A", "2"), ("empty.txt", 0, "A", "")])
        plan = setup_install.plan_7z_extraction(records, 4)
        self.assertEqual(plan["directories"], [])
        self.assertEqual([str(path) for path in plan["empty_files"]], ["empty.txt"])
        self.assertTrue(all(members for _label, members in plan["groups"]))

    def test_segments_never_outnumber_the_biggest_blocks_members(self):
        plan = setup_install.plan_7z_extraction(records_of(), 8)
        labels = [label for label, _members in plan["groups"]]
        self.assertEqual(labels, ["block1-seg1of3", "block1-seg2of3", "block1-seg3of3", "block3", "block2"])
        self.assertTrue(all(members for _label, members in plan["groups"]))

    def test_shapes_that_must_stay_single_process(self):
        cases = {
            "one solid block only": [("bundle/a.py", 4, "A", "1"), ("bundle/b.py", 5, "A", "1")],
            "non-solid member with content": [("bundle/a.py", 4, "A", "1"), ("bundle/b.py", 5, "A", "2"),
                                              ("bundle/loose.bin", 6, "A", "")],
            "non-ascii name": [("bundle/a.py", 4, "A", "1"), ("bundle/b.py", 5, "A", "2"),
                               ("bundle\\中文.txt", 6, "A", "1")],
            "semicolon in name": [("bundle/a.py", 4, "A", "1"), ("bundle/b.py", 5, "A", "2"),
                                 ("bundle;a.py", 6, "A", "1")],
            "one block per file": [("bundle\\f%d.py" % index, 4, "A", str(index)) for index in range(100)],
        }
        for name, members in cases.items():
            with self.subTest(name):
                self.assertIsNone(setup_install.plan_7z_extraction(records_of(members), 2))

    def test_segment_ladder_stays_below_the_core_count(self):
        self.assertEqual(setup_install.block_segments(4), 1)
        self.assertEqual(setup_install.block_segments(8), 2)
        self.assertEqual(setup_install.block_segments(18), 4)
        self.assertEqual(setup_install.block_segments(32), 8)

    def test_concurrency_is_headroom_over_the_segments_capped_by_the_groups(self):
        groups = [None] * 9
        # The archive's own shape: 9 blocks, so segments+2 is the binding limit.
        self.assertEqual(setup_install.extract_concurrency(groups, 4), 6)
        self.assertEqual(setup_install.extract_concurrency(groups, 2), 4)
        # Fewer groups than headroom: nobody invents work to fill the slots.
        self.assertEqual(setup_install.extract_concurrency([None, None, None], 4), 3)
        self.assertEqual(setup_install.extract_concurrency([None], 8), 1)
        # One worker is still one worker: never zero, never negative.
        self.assertEqual(setup_install.extract_concurrency([], 4), 1)
        self.assertEqual(setup_install.extract_concurrency([], -2), 1)


class ScaffoldTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="extract_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "out"
        self.target.mkdir()

    def test_directories_and_zero_byte_members_are_created(self):
        plan = setup_install.plan_7z_extraction(records_of(), 2)
        count = setup_install.create_7z_scaffold(self.target, plan, 4)
        self.assertEqual(count, len(plan["directories"]) + len(plan["empty_files"]))
        self.assertTrue((self.target / "bundle/tool").is_dir())
        self.assertTrue((self.target / "bundle/src/empty.txt").is_file())
        self.assertEqual((self.target / "bundle/src/empty.txt").stat().st_size, 0)
        self.assertFalse((self.target / "bundle/src/a.py").exists())

    def test_paths_outside_the_staging_directory_are_refused(self):
        plan = {"directories": [PurePosixPath("../escape")], "empty_files": [], "groups": []}
        with self.assertRaisesRegex(setup_install.InstallError, "超出暂存目录"):
            setup_install.create_7z_scaffold(self.target, plan, 2)

    def test_list_files_use_archive_native_separators(self):
        plan = setup_install.plan_7z_extraction(records_of(), 2)
        scheduled = setup_install.write_7z_list_files(self.root / "lists", plan["groups"])
        self.assertEqual([label for label, _path, _count in scheduled],
                         ["block1-seg1of2", "block1-seg2of2", "block3", "block2"])
        text = dict((label, path) for label, path, _count in scheduled)["block1-seg2of2"].read_text(encoding="ascii")
        self.assertEqual(text.splitlines(), ["bundle\\src\\b.py", "bundle\\src\\c.py"])


class GroupRunTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="extract_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "out"
        self.target.mkdir()

    def run_groups(self, fail_labels=(), release_after=0, log_dir="__default__"):
        extractor = FakeExtractor(self.target, fail_labels=fail_labels, release_after=release_after)
        plan = setup_install.plan_7z_extraction(records_of(), 2)
        groups = setup_install.write_7z_list_files(self.root / "lists", plan["groups"])
        kwargs = ({} if log_dir == "__default__" else {"log_dir": log_dir})
        with patch.object(setup_install.subprocess, "Popen", extractor.popen):
            failures, _seconds = setup_install.run_7z_groups("fake7za", self.root / "a.7z",
                                                             self.target, groups, 4, **kwargs)
        return failures, extractor

    def test_every_group_runs_with_its_own_list_file(self):
        failures, extractor = self.run_groups()
        self.assertEqual(failures, [])
        self.assertEqual(len(extractor.group_commands), 4)
        for argv in extractor.group_commands:
            self.assertEqual(argv[:3], ["fake7za", "x", str(self.root / "a.7z")])
            self.assertIn("-o" + str(self.target), argv)
            self.assertTrue(argv[-1].startswith("@"))
        self.assertEqual((self.target / "bundle/src/c.py").stat().st_size, 33)

    def test_a_nonzero_child_is_reported_and_not_retried(self):
        failures, extractor = self.run_groups(fail_labels=("block2",))
        self.assertEqual(failures, [("block2", 2)])
        self.assertEqual(len(extractor.group_commands), 4)

    def test_the_default_log_directory_is_the_unstamped_one(self):
        # A caller that only ever has one run in a tree must not have to name a directory:
        # the five positional arguments above are part of this helper's contract.
        self.run_groups()
        logs = sorted(path.name for path in (self.target.parent / setup_install.GROUP_LOG_DIR).iterdir())
        self.assertEqual(logs, ["block1-seg1of2.log", "block1-seg2of2.log",
                                "block2.log", "block3.log"])

    def test_an_explicit_log_directory_overrides_the_default(self):
        chosen = self.root / "logs" / "20261013-010203-4567"
        self.run_groups(log_dir=chosen)
        self.assertTrue((chosen / "block1-seg1of2.log").is_file())
        self.assertFalse((self.target.parent / setup_install.GROUP_LOG_DIR).exists())


class VerifyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="extract_fixture_")
        self.addCleanup(temporary.cleanup)
        self.target = Path(temporary.name) / "out"
        FakeExtractor(self.target).materialise([record[0] for record in MEMBERS])
        self.records = records_of()

    def test_complete_tree_matches_the_listing(self):
        setup_install.verify_7z_extraction(self.target, self.records)

    def test_missing_changed_and_extra_members_are_detected(self):
        cases = [
            ("缺失", lambda: (self.target / "bundle/src/b.py").unlink()),
            ("尺寸或类型不符", lambda: (self.target / "bundle/src/c.py").write_bytes(b"short")),
            ("额外", lambda: (self.target / "bundle/leftover.tmp").write_bytes(b"x")),
        ]
        for label, mutate in cases:
            backup = {}
            paths = [self.target / "bundle/src/b.py", self.target / "bundle/src/c.py",
                     self.target / "bundle/leftover.tmp"]
            for path in paths:
                backup[str(path)] = path.read_bytes() if path.is_file() else None
            mutate()
            with self.subTest(label):
                with self.assertRaisesRegex(setup_install.InstallError, label):
                    setup_install.verify_7z_extraction(self.target, self.records)
            for path, contents in backup.items():
                path = Path(path)
                if contents is None:
                    if path.is_file():
                        path.unlink()
                elif not path.exists():
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(contents)


class ParallelPathTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="extract_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "out"
        self.list_dir = self.root / "out-lists"
        self.archive = self.root / "a.7z"
        self.archive.write_bytes(b"fixture archive")

    def extract(self, members=MEMBERS, fail_labels=(), release_after=0):
        extractor = FakeExtractor(self.target, members, fail_labels, release_after)
        # Pin the segment ladder so the expected group count does not follow the test host.
        patches = [patch.object(setup_install.subprocess, "Popen", extractor.popen),
                   patch.object(setup_install, "file_hash", lambda path: "0" * 64),
                   patch.object(setup_install, "block_segments", lambda available=None: 2)]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        with patch.object(setup_install.subprocess, "run", extractor.run):
            root = setup_install.extract_legacy("fake7za", self.archive, self.target)
        return root, extractor

    def test_parallel_groups_produce_the_full_member_set(self):
        root, extractor = self.extract()
        self.assertEqual(str(root.relative_to(self.target)).replace("\\", "/"), "bundle")
        self.assertEqual(extractor.extract_commands, [])
        self.assertEqual(len(extractor.group_commands), 4)
        self.assertFalse(self.list_dir.exists())
        self.assertEqual((self.target / "bundle/src/a.py").stat().st_size, 11)
        self.assertTrue((self.target / "bundle/src/empty.txt").is_file())

    def test_running_children_never_exceed_the_segment_headroom(self):
        # deployment.verify_jobs() (8 here) stays unpatched on purpose: the cap is a
        # decision about 7za children, not an inherited verification-worker number.
        root, extractor = self.extract(members_with_whole_blocks(4), release_after=1)
        self.assertEqual(extractor.extract_commands, [])
        # The fixture: 3 segments of the biggest block + 3 whole blocks + 2 more whole
        # blocks = 8 groups, with block_segments pinned to 2, so the cap is
        # min(8 groups, 2 + 2) = 4 -- written as a literal on purpose. Deriving the
        # expectation from extract_concurrency() (or from len(groups)) lets a regression
        # move the expectation with it: segments as the cap would run 2 children, and only
        # a hand-counted 4 turns that red.
        self.assertEqual(len(extractor.group_commands), 8)
        self.assertEqual(extractor.max_live, 4)
        self.assertEqual(extractor.live, 0)
        self.assertEqual((self.target / "bundle/src/bulk3.bin").stat().st_size, 4)
        self.assertEqual(str(root.relative_to(self.target)).replace("\\", "/"), "bundle")

    def test_a_short_group_list_still_starts_every_child_in_one_batch(self):
        # Four groups, cap segments+2 = 4 (literal, from the pinned block_segments patch):
        # the whole plan runs at once, so the headroom is not just a ceiling nobody reaches.
        _root, extractor = self.extract(release_after=1)
        self.assertEqual(len(extractor.group_commands), 4)
        self.assertEqual(extractor.max_live, 4)

    def test_failing_child_falls_back_to_one_process_after_cleaning(self):
        root, extractor = self.extract(fail_labels=("block2",))
        self.assertEqual(len(extractor.extract_commands), 1)
        single = extractor.extract_commands[0]
        self.assertEqual(single[:3], ["fake7za", "x", str(self.archive)])
        self.assertIn("-o" + str(self.target), single)
        self.assertIn("-aoa", single)
        self.assertNotIn("@", " ".join(single))
        self.assertEqual((self.target / "bundle/src/a.py").stat().st_size, 11)

    def test_unsupported_listing_shape_skips_grouping_entirely(self):
        members = MEMBERS + [("bundle\\loose.bin", 6, "A", "")]
        root, extractor = self.extract(members)
        self.assertEqual(extractor.group_commands, [])
        self.assertEqual(len(extractor.extract_commands), 1)
        self.assertEqual((self.target / "bundle/loose.bin").stat().st_size, 6)

    def test_partial_tree_from_an_earlier_run_is_rebuilt_not_merged(self):
        (self.target / "bundle/src").mkdir(parents=True)
        (self.target / "bundle/src/stale.bin").write_bytes(b"half-written leftovers")
        (self.root / "out.owner.json").write_text(json.dumps(
            {"archive": str(self.archive.resolve()), "sha256": "0" * 64}), encoding="utf-8")
        root, extractor = self.extract()
        self.assertTrue((self.target / "bundle/src/a.py").is_file())
        self.assertFalse((self.target / "bundle/src/stale.bin").exists())
        self.assertEqual(root.name, "bundle")

    def test_foreign_owner_file_blocks_any_write(self):
        self.target.mkdir()
        (self.root / "out.owner.json").write_text(json.dumps({"archive": "other", "sha256": "x"}), encoding="utf-8")
        with patch.object(setup_install, "file_hash", lambda path: "0" * 64):
            with self.assertRaisesRegex(setup_install.InstallError, "没有匹配的安装归属"):
                setup_install.extract_legacy("fake7za", self.archive, self.target)


class GroupLogRunTests(unittest.TestCase):
    """One 7z-logs directory per run, with only the two newest runs kept (#7)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="extract_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "out"
        self.archive = self.root / "a.7z"
        self.archive.write_bytes(b"fixture archive")
        self.log_root = self.root / setup_install.GROUP_LOG_DIR
        # Three runs in one process can share one second, so the fixture stamps itself
        # instead of trusting the clock; the pruner reads mtimes, names break the tie.
        self.stamps = iter(range(1, 10))
        self.pid = os.getpid()

    def stamp(self, number):
        return "%s-%s" % (number, self.pid)

    def runs(self):
        return sorted(path.name for path in self.log_root.iterdir())

    def stamped_runs(self):
        # Only directories spelling a run stamp (%Y%m%d-%H%M%S-<pid>) are the pruner's to take.
        return [name for name in self.runs() if re.fullmatch(r"\d{8}-\d{6}-\d+", name)]

    def extract(self):
        extractor = FakeExtractor(self.target, MEMBERS)
        real_strftime = setup_install.time.strftime

        def formatted(fmt, when=None):
            if fmt == "%Y%m%d-%H%M%S":
                return "20260101-00000%s" % next(self.stamps)
            return real_strftime(fmt, when) if when is not None else real_strftime(fmt)

        with patch.object(setup_install.subprocess, "Popen", extractor.popen), \
                patch.object(setup_install.subprocess, "run", extractor.run), \
                patch.object(setup_install, "file_hash", lambda path: "0" * 64), \
                patch.object(setup_install, "block_segments", lambda available=None: 2), \
                patch.object(setup_install.time, "strftime", formatted):
            setup_install.extract_legacy("fake7za", self.archive, self.target)
        return extractor

    def test_each_run_writes_into_its_own_directory_and_the_third_prunes_the_oldest(self):
        self.extract()
        self.assertEqual(self.runs(), [self.stamp("20260101-000001")])
        self.extract()
        self.assertEqual(self.runs(), [self.stamp("20260101-000001"),
                                       self.stamp("20260101-000002")])
        self.extract()
        self.assertEqual(self.runs(), [self.stamp("20260101-000002"),
                                       self.stamp("20260101-000003")])
        # The newest run still owns readable child logs; only the oldest run went.
        newest = self.log_root / self.stamp("20260101-000003")
        self.assertTrue((newest / "block1-seg1of2.log").is_file())
        self.assertTrue((newest / "block3.log").is_file())

    def test_nothing_that_is_not_a_run_stamp_directory_is_removed(self):
        kept = [self.log_root / "hand-made-notes", self.log_root / "2026-01-01-000000-9"]
        (self.log_root / "a-symlink-target").mkdir(parents=True)
        for path in kept:
            path.mkdir(parents=True)
        for _run in range(4):
            self.extract()
        for path in kept:
            self.assertTrue(path.is_dir(), str(path))
        self.assertEqual(self.stamped_runs(),
                         [self.stamp("20260101-000003"), self.stamp("20260101-000004")])


needs_junction = unittest.skipUnless(os.name == "nt", "目录联接仅 Windows 可建")


class RunStampGuardTests(unittest.TestCase):
    """The two proofs prune_group_log_runs demands before deleting: not a link, and ours.

    Directories are created by hand here instead of through a run so the mtime order -- and
    therefore which entries fall into the stale window -- is fixed rather than incidental.
    A reparse point's own times are awkward to set from Python on Windows, so the entries
    that must look NEWER are pushed into the future instead of the guarded one being pushed
    into the past; the outcome the pruner sees is the same.
    """

    FUTURE = 2_000_000_000.0  # 2033: newer than anything created today, set explicitly

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="log_prune_fixture_")
        self.addCleanup(temporary.cleanup)
        self.log_root = Path(temporary.name) / setup_install.GROUP_LOG_DIR
        self.log_root.mkdir(parents=True)
        self.events = []

    def run_directory(self, name, offset=None, logs=True):
        path = self.log_root / name
        path.mkdir()
        if logs:
            (path / "block1-seg1of2.log").write_bytes(b"child output")
        else:
            (path / "notes.txt").write_bytes(b"a user's own file")
        if offset is not None:
            when = self.FUTURE + offset
            os.utime(path, (when, when))
        return path

    def prune(self, keep=2):
        setup_install.prune_group_log_runs(self.log_root, self.events.append, keep=keep)

    def names(self):
        return sorted(path.name for path in self.log_root.iterdir())

    def test_the_two_newest_own_runs_are_kept_and_the_older_ones_go(self):
        for number in (1, 2, 3, 4):
            self.run_directory("20260101-00000%s-1" % number, number)
        self.prune()
        self.assertEqual(self.names(), ["20260101-000003-1", "20260101-000004-1"])
        self.assertEqual(self.events, [])

    def test_a_stamped_directory_that_holds_no_log_is_never_a_candidate(self):
        # A hand-made directory that spells a run stamp -- and happens to be old -- is not
        # evidence of an installer run: only the child logs this tool writes are.
        kept = self.run_directory("20260101-000001-1", 1, logs=False)
        for number in (2, 3, 4):
            self.run_directory("20260101-00000%s-1" % number, number)
        self.prune()
        self.assertTrue(kept.is_dir())
        self.assertEqual((kept / "notes.txt").read_bytes(), b"a user's own file")
        # The stale window did hold a real run, and it went: the guard is not a blanket stop.
        self.assertEqual(self.names(), ["20260101-000001-1", "20260101-000003-1",
                                       "20260101-000004-1"])

    @needs_junction
    def test_a_junction_spelling_a_run_stamp_and_holding_logs_is_left_alone(self):
        # mklink /J needs no elevation and leaves a directory whose name reads as a run,
        # whose mtime reads as old and which really does contain *.log files -- the one
        # shape is_symlink() reports as False for. _winapi.CreateJunction builds exactly
        # that reparse point in-process, so no shell and no privileges are involved.
        import _winapi
        foreign = self.run_directory("the-really-important-tree", logs=False)
        (foreign / "block1-seg1of2.log").write_bytes(b"another program's child log")
        junction = self.log_root / "20260101-000001-1"
        _winapi.CreateJunction(str(foreign), str(junction))
        for number in (2, 3, 4):
            self.run_directory("20260101-00000%s-1" % number, number)
        # The reparse attribute is only visible without following the link: Path.stat() goes
        # straight through to the target, exactly like is_symlink() does, and reports 0x10.
        self.assertTrue(os.stat(junction, follow_symlinks=False).st_file_attributes
                        & setup_install.REPARSE_POINT_ATTRIBUTE)
        self.assertFalse(junction.is_symlink())  # the claim this test exists to disprove
        self.prune()
        self.assertTrue((junction / "block1-seg1of2.log").is_file())
        self.assertTrue((foreign / "block1-seg1of2.log").is_file())
        self.assertEqual(self.names(), ["20260101-000001-1", "20260101-000003-1",
                                       "20260101-000004-1", "the-really-important-tree"])


class FailureClassificationTests(unittest.TestCase):
    """A failure names the retry it needs, in the report and in the event the GUI reads."""

    def test_the_message_markers_carry_the_class(self):
        cases = [
            (RuntimeError("Read timed out after 60 seconds"), "network"),
            (RuntimeError("<urlopen error 502 Bad Gateway>"), "network"),
            (RuntimeError("ConnectionResetError: connection aborted"), "network"),
            (RuntimeError("组件字节校验失败：GPT_SoVITS/configs/tts_infer.yaml"), "verification"),
            (RuntimeError("源码基线条目数不符合项目已审计版本"), "verification"),
            (RuntimeError("解压树磁盘空间不足"), "space"),
            (RuntimeError("[Errno 28] No space left on device"), "space"),
            (RuntimeError("解压结果不能唯一定位GSV根目录"), "other"),
            (KeyboardInterrupt(), "other"),
            # 安全软件拒写：真凶先说话，不能报成"网络"（那会把用户送去重试，而重试只会再被拒）。
            (RuntimeError("安全软件拒绝了这次写入，未重试：ERROR: Could not install packages due to "
                          "an OSError: [Errno 13] Permission denied: '...\\onnxruntime.dll'"), "security"),
            (RuntimeError("[Errno 13] Permission denied: 'D:\\x\\python39.dll'"), "security"),
            (RuntimeError("[WinError 5] 拒绝访问。: 'D:\\x\\vcomp140.dll'"), "security"),
        ]
        for error, expected in cases:
            with self.subTest(str(error)):
                self.assertEqual(setup_install.classify_install_error(error), expected)

    def test_a_security_denial_outranks_the_network_wrapper(self):
        # 包装类型说 network，但文本里有拒写证据：分类必须让真凶先说话。
        class Transient(RuntimeError):
            pass

        with patch.object(setup_install.v5_deployment, "TransientNetworkError", Transient, create=True):
            wrapped = Transient("网络步骤重试 3 次仍失败：pip v5 requirements（最后错误：[Errno 13] "
                                "Permission denied: '...\\onnxruntime.dll'）")
            self.assertEqual(setup_install.classify_install_error(wrapped), "security")

    def test_an_exhausted_network_retry_classifies_by_type_first(self):
        class Transient(RuntimeError):
            pass

        # v5_deployment's wrapper text repeats whatever the child printed, which can read
        # like any other class; only the type settles it.
        with patch.object(setup_install.v5_deployment, "TransientNetworkError", Transient, create=True):
            self.assertEqual(setup_install.classify_install_error(Transient("组件字节校验失败")), "network")
            self.assertEqual(setup_install.classify_install_error(RuntimeError("组件字节校验失败")),
                             "verification")
        with patch.object(setup_install.v5_deployment, "TransientNetworkError", None, create=True):
            self.assertEqual(setup_install.classify_install_error(Transient("nothing recognised")), "other")

    def test_the_failed_report_and_event_carry_the_same_class(self):
        temporary = tempfile.TemporaryDirectory(prefix="report_fixture_")
        self.addCleanup(temporary.cleanup)
        app = Path(temporary.name)
        (app / "main.py").write_text("# fixture\n", encoding="utf-8")
        installer = setup_install.Installer(app)
        events = []

        def failing_step(name, operation):
            raise RuntimeError("Read timed out")

        with patch.object(installer, "_event",
                          lambda phase, **fields: events.append(dict(phase=phase, **fields))), \
                patch.object(installer, "plan",
                             lambda: [{"component": "legacy", "status": "missing"}]), \
                patch.object(installer, "_steps", lambda: [("legacy", lambda: None)]), \
                patch.object(installer, "_step", failing_step):
            with self.assertRaisesRegex(RuntimeError, "Read timed out"):
                installer.run()
        self.assertEqual(installer.report["status"], "failed")
        self.assertEqual(installer.report["error_class"], "network")
        failed = [event for event in events if event["phase"] == "failed"]
        self.assertEqual([event["error_class"] for event in failed], ["network"])


class InterruptedPublishResumeTests(unittest.TestCase):
    """A publish that died mid-way is adopted from deployment's journal, never re-extracted.

    Two halves are pinned here: ``deployment.interrupted_publish`` only answers for a journal
    naming exactly the source asked about, and ``deployment.publish_journal_resumable`` only
    answers yes when the trees that journal names really exist. The installer adopts on both,
    so a fixture journal needs a real staging directory to be adopted -- and a journal whose
    trees are gone has to fall through to the download instead of stranding the run.
    """

    BINDING = {"archive_sha256": setup_install.LEGACY_SHA, "archive_size": setup_install.LEGACY_SIZE}

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="resume_fixture_")
        self.addCleanup(temporary.cleanup)
        self.installer = setup_install.Installer(Path(temporary.name))
        self.extraction = self.installer.stage / "legacy-extracted"
        self.extraction.mkdir(parents=True)
        self.receipt = self.installer.stage / "legacy-extracted.json"
        # extract_legacy returns the GSV root it found inside the extraction directory.
        self.source = self.extraction / "GPT-SoVITS"

    def write_receipt(self, source=None):
        self.receipt.write_text(json.dumps({"binding": self.BINDING,
                                            "source": str(source or self.source)}), encoding="utf-8")

    def record(self, status, stage_exists=True, target_exists=False, source=None):
        """A complete journal record, with the staging tree the rule has to be able to see."""
        tool = self.installer.tool
        stage, target = tool / ".gsv-staging", tool / "gsv"
        for path, wanted in ((stage, stage_exists), (target, target_exists)):
            if wanted:
                path.mkdir(parents=True, exist_ok=True)
        return {"schema_version": 1, "status": status, "source": str(source or self.source.resolve()),
                "stage": str(stage), "target": str(target), "source_fingerprint": "0" * 64,
                "baseline_path": str(self.installer.app / "voicepack_backend/source_baseline.json")}

    def write_journal(self, record):
        (self.installer.tool / setup_install.deployment.JOURNAL_NAME).write_text(
            json.dumps(record), encoding="utf-8")
        return record

    def journal_reader(self, journal):
        def reader(tool, source_root=None):
            self.assertEqual(Path(tool), self.installer.tool)
            if source_root is None or not journal or journal.get("source") != str(Path(source_root).resolve()):
                return None
            return journal
        return reader

    def adopt(self, journal, download=None):
        """Run _owned_source against a fixture journal; returns publish's arguments or None."""
        calls = []

        def published(*args):
            calls.append(args)

        def fetching(*args, **kwargs):
            if download is not None:
                return download(*args, **kwargs)
            self.fail("resuming an interrupted publish must not fetch the archive again")

        with patch.object(setup_install.deployment, "interrupted_publish",
                          self.journal_reader(journal), create=True), \
                patch.object(setup_install.deployment, "publish_extracted", published), \
                patch.object(setup_install.v5_deployment, "download", fetching):
            return self.installer._owned_source(), calls

    def test_a_staged_tree_is_published_without_another_download(self):
        self.write_receipt()
        source, calls = self.adopt(self.record("staged"))
        self.assertIsNone(source)
        self.assertEqual([str(entry[0]) for entry in calls], [str(self.source.resolve())])
        self.assertEqual(Path(calls[0][1]), self.installer.tool)

    def test_a_moving_journal_with_its_staged_tree_resumes(self):
        # The crash window between writing "moving" and writing "staged": the tree is there,
        # so the bytes are there. The installer used to list only staged/renamed and would
        # have re-downloaded and re-extracted all 8.84 GB for nothing.
        self.write_receipt()
        source, calls = self.adopt(self.record("moving"))
        self.assertIsNone(source)
        self.assertEqual(len(calls), 1)

    def test_a_moving_journal_without_its_staged_tree_is_not_a_resume(self):
        self.write_receipt()
        journal = self.record("moving", stage_exists=False)

        def download(*args, **kwargs):
            raise setup_install.InstallError("reached the download")

        with self.assertRaisesRegex(setup_install.InstallError, "reached the download"):
            self.adopt(journal, download=download)

    def test_a_journal_whose_trees_are_both_gone_falls_through_to_the_download(self):
        # The installer half of the dead end: adopting a claim whose staging directory and
        # target were both cleared sent publish_extracted to "源目录无效" with nothing to
        # clean up, so every retry failed the same way and never re-downloaded.
        self.write_receipt()
        journal = self.record("staged", stage_exists=False)

        def download(*args, **kwargs):
            raise setup_install.InstallError("reached the download")

        with self.assertRaisesRegex(setup_install.InstallError, "reached the download"):
            self.adopt(journal, download=download)

    def test_the_installer_asks_deployments_single_rule(self):
        # No second list of resumable statuses may appear on this side: the parity itself is
        # the contract, so the rule deployment owns has to be the one consulted.
        self.write_receipt()
        self.write_journal(self.record("renamed", stage_exists=False, target_exists=True))
        asked = []
        real = setup_install.deployment.publish_journal_resumable

        def rule(journal):
            asked.append(journal["status"])
            return real(journal)

        self.assertFalse(hasattr(setup_install, "RESUMABLE_PUBLISH_STATES"))
        with patch.object(setup_install.deployment, "publish_journal_resumable", rule), \
                patch.object(setup_install.deployment, "publish_extracted", lambda *args: None), \
                patch.object(setup_install.v5_deployment, "download",
                             lambda *a, **k: Path("unused")):
            self.assertIsNone(self.installer._owned_source())
        self.assertEqual(asked, ["renamed"])

    def test_a_journal_naming_another_source_is_never_adopted(self):
        # The real helper answers only for a journal naming exactly this source, so a staged
        # tree belonging to a different extraction stays out of reach.
        self.write_receipt()
        other = self.extraction / "somebody-elses-tree"
        self.write_journal(self.record("staged", source=str(other)))
        with patch.object(setup_install.deployment, "publish_extracted",
                          lambda *args: self.fail("another source's journal was adopted")), \
                patch.object(setup_install.v5_deployment, "download", lambda *a, **k: Path("unused")):
            with self.assertRaisesRegex(setup_install.InstallError, "请删除回执") as caught:
                self.installer._owned_source()
        self.assertIn(str(self.source), str(caught.exception))
        self.assertNotIn(setup_install.deployment.JOURNAL_NAME, str(caught.exception))

    def test_a_receipt_without_its_tree_says_so_instead_of_blaming_the_baseline(self):
        self.write_receipt()
        with patch.object(setup_install.deployment, "interrupted_publish",
                          lambda tool, source_root=None: None, create=True), \
                patch.object(setup_install.v5_deployment, "download", lambda *a, **k: Path("unused")):
            with self.assertRaisesRegex(setup_install.InstallError,
                                         "请删除回执 legacy-extracted.json 后重跑") as caught:
                self.installer._owned_source()
        self.assertIn(str(self.source), str(caught.exception))
        self.assertNotIn(setup_install.deployment.JOURNAL_NAME, str(caught.exception))

    def test_a_stale_journal_is_named_next_to_the_receipt_it_matches(self):
        # Both records claim trees that are gone: naming only the receipt would send the user
        # to delete one file while the other keeps the same story alive.
        self.write_receipt()
        self.write_journal(self.record("staged"))
        self.installer.tool.joinpath(".gsv-staging").rmdir()
        with patch.object(setup_install.v5_deployment, "download", lambda *a, **k: Path("unused")):
            with self.assertRaisesRegex(setup_install.InstallError,
                                         "请删除回执 legacy-extracted.json 后重跑") as caught:
                self.installer._owned_source()
        self.assertIn(setup_install.deployment.JOURNAL_NAME, str(caught.exception))

    def test_the_installed_helper_is_asked_the_way_it_answers(self):
        # No interrupted_publish fixture: this calls deployment's real helper, which only
        # reports a journal naming exactly this source. A signature drift here would show up
        # as a TypeError instead of as a resume branch that quietly never becomes reachable.
        self.write_receipt()

        def download(*args, **kwargs):
            raise setup_install.InstallError("reached the download")

        with patch.object(setup_install.v5_deployment, "download", download):
            with self.assertRaisesRegex(setup_install.InstallError, "reached the download"):
                self.installer._owned_source()

    def test_a_real_journal_record_reaches_the_resume_branch(self):
        # ...and a journal that deployment does recognise, with its staging tree really in
        # place, has to reach the publish and not the download: this is the pairing the plan
        # warns about ("续跑分支永不可达").
        self.write_receipt()
        journal = self.write_journal(self.record("staged"))
        calls = []

        def download(*args, **kwargs):
            self.fail("a journalled publish resumed from its staged tree instead of re-downloading")

        with patch.object(setup_install.deployment, "publish_extracted",
                          lambda *args: calls.append(args)), \
                patch.object(setup_install.v5_deployment, "download", download):
            self.assertIsNone(self.installer._owned_source())
        self.assertEqual([str(entry[0]) for entry in calls], [journal["source"]])

    def test_a_resumed_publish_is_not_published_a_second_time(self):
        owner = self.installer.stage / "legacy-extracted.owner.json"
        self.write_receipt()
        owner.write_text(json.dumps({}), encoding="utf-8")
        verified = [False, True]  # _legacy(): nothing deployed yet, then the resumed tree

        def boom(*args, **kwargs):
            raise AssertionError("publish_extracted ran a second time over a resumed tree")

        with patch.object(setup_install.Installer, "_legacy", lambda self, quick=False: verified.pop(0)), \
                patch.object(setup_install.Installer, "_owned_source", lambda self: None), \
                patch.object(setup_install.deployment, "publish_extracted", boom):
            self.assertEqual(self.installer._ensure_legacy(), "installed")
        self.assertFalse(self.receipt.exists())
        self.assertFalse(owner.exists())


class DenyingExtractor(FakeExtractor):
    """第一次让分块失败并写出 7za 的拒写行，重跑时按新的 @listfile 落地。

    真机形态（2026-10-16，360 主动防御）：分块 rc=2，stderr 一行
    ``ERROR: Cannot open output file : 拒绝访问。: <绝对路径>``。单进程那条路要把 ``-x!``
    也一起模拟掉，否则"退回单进程仍会创建被拒写的文件"这个真实风险在测试里看不见。
    ``fail_attempts`` 决定一个分块连败几次（>1 用来验证"重跑仍被拒"时的回退）。
    """

    def __init__(self, target, deny, members=MEMBERS, fail_attempts=1, line_path=None, **kwargs):
        super().__init__(target, members, (), **kwargs)
        self.deny = {name.replace("\\", "/") for name in deny}
        self.fail_attempts = fail_attempts
        self.line_path = Path(line_path) if line_path else None
        self.attempts = {}
        self.refused = set()

    def run(self, command, **kwargs):
        argv = [str(item) for item in command]
        if "l" in argv:
            return subprocess.CompletedProcess(argv, 0, listing_text(self.members), "")
        if kwargs.get("check"):
            self.extract_commands.append(argv)
            excluded = {item[3:].replace("\\", "/") for item in argv if item.startswith("-x!")}
            self.materialise([record[0] for record in self.members
                              if record[0].replace("\\", "/") not in excluded])
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise AssertionError("unexpected extractor call: %s" % argv)

    def popen(self, command, **kwargs):
        argv = [str(item) for item in command]
        label = Path(argv[-1]).stem
        attempt = self.attempts.get(label, 0) + 1
        self.attempts[label] = attempt
        with open(argv[-1].lstrip("@"), encoding="ascii") as handle:
            scheduled = [line.strip().replace("\\", "/") for line in handle if line.strip()]
        if [name for name in self.deny if name in scheduled]:
            self.refused.add(label)
        if label in self.refused and attempt <= self.fail_attempts:
            self.group_commands.append(argv)
            self.start_child()
            log_handle = kwargs.get("stderr")
            if log_handle is not None:
                for name in sorted(self.deny):
                    # line_path 模拟"拒写了、但对不回具体成员"：日志里有行，映射不上。
                    refused_path = (self.line_path if self.line_path
                                    else self.target.joinpath(*PurePosixPath(name).parts))
                    log_handle.write(("ERROR: Cannot open output file : 拒绝访问。: %s\n"
                                      % refused_path).encode("utf-8"))
                log_handle.flush()
            return FakeProcess(2, self, self.release_after)
        return super().popen(command, **kwargs)


# 这个成员是本次要跳过的那类文件：site-packages 里的第三方可再发行 DLL（对应真机被拦的
# DirectML.dll —— 它不在 VC++ 运行时命名族里，所以只会走"拒写后跳过"这条路）。真 7z 清单
# 一定带目录项，夹具照做，否则"清单里没有的目录"会被判成多余，掩盖真正要测的东西。
DENIED_MEMBER = "bundle/runtime/Lib/site-packages/torch_directml/DirectML.dll"
DENY_MEMBERS = list(MEMBERS) + [
    ("bundle\\runtime\\Lib", 0, "D", ""),
    ("bundle\\runtime\\Lib\\site-packages", 0, "D", ""),
    ("bundle\\runtime\\Lib\\site-packages\\torch_directml", 0, "D", ""),
    (DENIED_MEMBER, 9, "A", "2"),
]
REDUNDANT_MEMBER = "bundle/runtime/vcruntime140.dll"
REDUNDANT_MEMBERS = list(MEMBERS) + [(REDUNDANT_MEMBER, 8, "A", "2")]


class RedundantRuntimeTests(unittest.TestCase):
    """系统已有的运行时同名 DLL：两个条件同时成立才跳过。"""

    def records(self, members):
        return records_of(members)

    def test_member_is_skipped_only_when_the_system_has_the_same_name(self):
        records = self.records(REDUNDANT_MEMBERS)
        with patch.object(setup_install.pip_fallback, "find_system_dll",
                          lambda name: r"C:\Windows\System32"):
            kept, skipped = setup_install.redundant_runtime_members(records)
        self.assertEqual([str(item["path"]) for item in skipped], [REDUNDANT_MEMBER])
        self.assertNotIn(REDUNDANT_MEMBER, [str(record["path"]) for record in kept])
        # 其余成员一个不少：跳过只针对这一个文件。
        self.assertEqual(len(kept), len(records) - 1)

    def test_member_stays_when_the_system_lacks_it(self):
        records = self.records(REDUNDANT_MEMBERS)
        with patch.object(setup_install.pip_fallback, "find_system_dll", lambda name: None):
            kept, skipped = setup_install.redundant_runtime_members(records)
        self.assertEqual(skipped, [])
        self.assertEqual(len(kept), len(records))

    def test_non_runtime_names_are_never_skipped(self):
        # 名字不在运行时族里的执行映像（例如项目自己带的 DLL）绝不能因为"系统碰巧有同名"
        # 就被跳过：判据是两条同时成立，不是"系统里有同名"这一条。
        members = list(MEMBERS) + [("bundle/runtime/Lib/site-packages/torch/lib/shm.dll", 8, "A", "2")]
        with patch.object(setup_install.pip_fallback, "find_system_dll",
                          lambda name: r"C:\Windows\System32"):
            kept, skipped = setup_install.redundant_runtime_members(records_of(members))
        self.assertEqual(skipped, [])
        self.assertEqual(len(kept), len(members))

    def test_a_dll_inside_a_dot_libs_directory_is_never_skipped(self):
        # 真机实测（2026-10-17）：`<pkg>.libs/` 里的 DLL 是按完整路径显式加载的，Windows 的
        # "应用目录 → System32"回退对它们不生效；跳过 sklearn/.libs/vcomp140.dll 直接让
        # import sklearn 报 FileNotFoundError。所以第三个条件必须成立才允许跳过。
        members = list(MEMBERS) + [
            ("bundle/runtime/Lib/site-packages/sklearn/.libs/vcomp140.dll", 9, "A", "2"),
            ("bundle/runtime/vcruntime140.dll", 9, "A", "2"),
        ]
        with patch.object(setup_install.pip_fallback, "find_system_dll",
                          lambda name: r"C:\Windows\System32"):
            _kept, skipped = setup_install.redundant_runtime_members(records_of(members))
        self.assertEqual([str(item["path"]) for item in skipped],
                         ["bundle/runtime/vcruntime140.dll"])

    def test_an_absurd_match_count_skips_nothing(self):
        limit = setup_install.REDUNDANT_RUNTIME_LIMIT
        members = list(MEMBERS) + [("bundle/runtime/d%d/vcruntime140.dll" % index, 4, "A", "2")
                                   for index in range(limit + 1)]
        with patch.object(setup_install.pip_fallback, "find_system_dll",
                          lambda name: r"C:\Windows\System32"):
            kept, skipped = setup_install.redundant_runtime_members(records_of(members))
        self.assertEqual(skipped, [])
        self.assertEqual(len(kept), len(members))


class DeniedMemberTests(unittest.TestCase):
    """被拒写的成员：能对回成员且是执行映像才算数，否则一律退回原路径。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="denied_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "out"
        self.target.mkdir()
        self.log_dir = self.root / "7z-logs" / "run"
        self.records = records_of(DENY_MEMBERS)

    def log_with(self, text, label="block2"):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        path = self.log_dir / (label + ".log")
        path.write_bytes(text.encode("utf-8"))
        return [(label, 2)]

    def test_the_refused_member_is_mapped_back_from_the_child_log(self):
        absolute = self.target.joinpath(*PurePosixPath(DENIED_MEMBER).parts)
        failures = self.log_with("Scanning\nERROR: Cannot open output file : 拒绝访问。: %s\n" % absolute)
        found = setup_install.denied_members(failures, self.records, self.target, self.log_dir)
        self.assertEqual([str(member) for member in found], [DENIED_MEMBER])

    def test_the_english_wording_is_read_too(self):
        absolute = self.target.joinpath(*PurePosixPath(DENIED_MEMBER).parts)
        failures = self.log_with("ERROR: Cannot open output file : Access is denied. : %s\n" % absolute)
        found = setup_install.denied_members(failures, self.records, self.target, self.log_dir)
        self.assertEqual([str(member) for member in found], [DENIED_MEMBER])

    def test_a_path_outside_the_member_list_is_not_skipped(self):
        failures = self.log_with("ERROR: Cannot open output file : 拒绝访问。: %s\n"
                                 % (self.target / "bundle" / "runtime" / "Lib" / "unknown.dll"))
        self.assertEqual(setup_install.denied_members(failures, self.records, self.target,
                                                      self.log_dir), set())

    def test_a_non_executable_member_is_not_skipped(self):
        absolute = self.target.joinpath(*PurePosixPath("bundle/src/a.py").parts)
        failures = self.log_with("ERROR: Cannot open output file : 拒绝访问。: %s\n" % absolute,
                                 label="block1")
        self.assertEqual(setup_install.denied_members(failures, self.records, self.target,
                                                      self.log_dir), set())

    def test_a_log_without_a_denial_line_yields_nothing(self):
        failures = self.log_with("ERROR: Data Error in encrypted file. Wrong password?\n")
        self.assertEqual(setup_install.denied_members(failures, self.records, self.target,
                                                      self.log_dir), set())

    def test_a_missing_log_yields_nothing(self):
        self.assertEqual(setup_install.denied_members([("block2", 2)], self.records, self.target,
                                                      self.log_dir), set())

    def test_too_many_denied_members_fall_back_instead_of_dropping_them(self):
        members = list(DENY_MEMBERS) + [("bundle/runtime/Lib/site-packages/p%d/x.dll" % index, 4, "A", "2")
                                        for index in range(setup_install.DENIED_SKIP_LIMIT + 1)]
        records = records_of(members)
        lines = "".join("ERROR: Cannot open output file : 拒绝访问。: %s\n"
                        % self.target.joinpath(*PurePosixPath(name).parts)
                        for name, _size, _attributes, _block in members
                        if name.endswith(".dll"))
        failures = self.log_with(lines)
        self.assertEqual(setup_install.denied_members(failures, records, self.target, self.log_dir),
                         set())


class ProbeNameTests(unittest.TestCase):
    def test_package_names_come_from_the_member_path(self):
        entries = [{"path": PurePosixPath("b/runtime/Lib/site-packages/sklearn/.libs/vcomp140.dll")},
                   {"path": PurePosixPath("b/runtime/Lib/site-packages/pandas/_libs/window/concrt140.dll")},
                   {"path": PurePosixPath("b/runtime/Lib/site-packages/faiss_cpu.libs/msvcp140.dll")},
                   {"path": PurePosixPath("b/runtime/vcruntime140.dll")}]
        self.assertEqual(setup_install.probe_names_for(entries),
                         ["faiss", "faiss_cpu", "pandas", "sklearn"])

    def test_parents_without_site_packages_produce_no_names(self):
        entries = [{"path": PurePosixPath("b/runtime/vcruntime140.dll")}]
        self.assertEqual(setup_install.probe_names_for(entries), [])


class RuntimeImportProbeTests(unittest.TestCase):
    """验收用的是真解释器：只把 DLL 装载类失败判成失败。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="probe_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.interpreter = Path(sys.executable)

    def entries(self, *names, reason="system_redundant"):
        return [{"path": PurePosixPath("b/runtime/Lib/site-packages/%s/x.dll" % name),
                 "reason": reason} for name in names]

    def broken_package(self, name="broken_dll_pkg"):
        package = self.root / "pkg"
        package.mkdir(exist_ok=True)
        (package / ("%s.py" % name)).write_text(
            "raise ImportError('DLL load failed while importing _x: 找不到指定的模块。')\n",
            encoding="utf-8")
        return package

    def test_a_noisy_package_printing_to_stdout_does_not_break_the_verdict(self):
        # 探针会 import 第三方包，而有的包在 import 时自己往 stdout 打印。结果行必须按标记取，
        # 而不是赌"最后一行是我们的"——否则一次无关打印会被读成"没有返回可解析结果"。
        package = self.root / "pkg"
        package.mkdir(exist_ok=True)
        (package / "noisy_pkg.py").write_text(
            "import sys\nprint('noise from a package')\n", encoding="utf-8")
        with patch.dict(os.environ, {"PYTHONPATH": str(package)}):
            probe = setup_install.verify_runtime_imports(self.interpreter, self.entries("noisy_pkg"))
        self.assertEqual(probe["results"]["noisy_pkg"], "ok")

    def test_the_probe_line_is_found_by_its_marker(self):
        text = "noise\n" + setup_install.IMPORT_PROBE_MARKER + '{"json": "ok"}\nmore noise\n'
        self.assertEqual(setup_install._probe_stdout_line(text), '{"json": "ok"}')
        with self.assertRaises(ValueError):
            setup_install._probe_stdout_line("noise only\n")

    def test_present_and_absent_packages_both_pass(self):
        events = []
        probe = setup_install.verify_runtime_imports(
            self.interpreter, self.entries("json"), events.append)
        self.assertEqual(probe["degraded"], {})
        self.assertEqual(probe["results"]["json"], "ok")
        self.assertEqual(events[-1]["phase"], "runtime_import_probe")

    def test_a_missing_interpreter_is_refused(self):
        with self.assertRaisesRegex(setup_install.InstallError, "运行时解释器不存在"):
            setup_install.verify_runtime_imports(self.root / "nope" / "python.exe", [])

    def test_a_dll_load_failure_is_a_failure_with_a_next_step(self):
        with patch.dict(os.environ, {"PYTHONPATH": str(self.broken_package())}):
            with self.assertRaisesRegex(setup_install.InstallError, "可再发行组件"):
                setup_install.verify_runtime_imports(self.interpreter, self.entries("broken_dll_pkg"))

    def test_the_windows_full_path_load_failure_counts_too(self):
        # 真机形态（2026-10-17）：ctypes 按完整路径加载失败给的是 FileNotFoundError +
        # "Could not find module"，只认英文 "DLL load failed" 会把它漏成"非装载失败" → 静默。
        package = self.root / "pkg"
        package.mkdir(exist_ok=True)
        (package / "ctypes_dll_pkg.py").write_text(
            "raise FileNotFoundError(\"Could not find module 'C:/x/vcomp140.dll' "
            "(or one of its dependencies). Try using the full path with constructor syntax.\")\n",
            encoding="utf-8")
        with patch.dict(os.environ, {"PYTHONPATH": str(package)}):
            with self.assertRaisesRegex(setup_install.InstallError, "可再发行组件"):
                setup_install.verify_runtime_imports(self.interpreter, self.entries("ctypes_dll_pkg"))

    def test_an_externally_blocked_package_degrades_instead_of_killing_the_install(self):
        # 判据是我们自己下的 → 硬失败；被杀软拒写 → 如实降级、安装继续（可选后端不该变成死刑）。
        events = []
        with patch.dict(os.environ, {"PYTHONPATH": str(self.broken_package())}):
            probe = setup_install.verify_runtime_imports(
                self.interpreter, self.entries("broken_dll_pkg", reason="security_denied"),
                events.append)
        self.assertEqual(list(probe["degraded"]), ["broken_dll_pkg"])
        self.assertEqual(events[-1]["phase"], "runtime_import_degraded")
        self.assertIn("broken_dll_pkg", events[-1]["names"])

    def test_a_package_owned_by_our_own_judgement_stays_fatal_even_if_also_blocked(self):
        # 同一个包名既来自我们自己的判据、又来自外部拒写：不能拿"外部拦截"当挡箭牌。
        entries = (self.entries("broken_dll_pkg")
                   + self.entries("broken_dll_pkg", reason="security_denied"))
        with patch.dict(os.environ, {"PYTHONPATH": str(self.broken_package())}):
            with self.assertRaisesRegex(setup_install.InstallError, "可再发行组件"):
                setup_install.verify_runtime_imports(self.interpreter, entries)

    def test_the_degradation_and_the_probe_results_reach_the_skip_record(self):
        target = self.root / "out"
        target.mkdir()
        archive = self.root / "a.7z"
        archive.write_bytes(b"x")
        events = []
        setup_install.write_skip_record(target, archive,
                                        [{"path": PurePosixPath("b/x.dll"),
                                          "reason": "security_denied", "system": ""}],
                                        events.append, degraded={"torch_directml": "ImportError: x"},
                                        probe={"torch_directml": "ImportError: x", "onnxruntime": "ok"})
        record = json.loads((self.root / setup_install.SKIP_RECORD_NAME).read_text(encoding="utf-8"))
        self.assertEqual(record["degraded"], {"torch_directml": "ImportError: x"})
        # 延迟加载的"import 通过"也留在记录里：跳过不是零代价，报告不能假装是。
        self.assertEqual(record["import_results"]["onnxruntime"], "ok")
        self.assertEqual(events[-1]["degraded"], 1)


class RedundantSkipExtractionTests(unittest.TestCase):
    """端到端：跳过的成员不落盘、登记成文件、并且报告里有据可查。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="extract_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / "out"
        self.archive = self.root / "a.7z"
        self.archive.write_bytes(b"fixture archive")

    def drive(self, extractor, events):
        patches = [patch.object(setup_install.subprocess, "Popen", extractor.popen),
                   patch.object(setup_install, "file_hash", lambda path: "0" * 64),
                   patch.object(setup_install, "block_segments", lambda available=None: 2),
                   # 真实等待是"等批量释放 PE 的热度过去"；测试里不需要真的等。
                   patch.object(setup_install, "DENIED_RETRY_PAUSE", 0),
                   patch.object(setup_install, "verify_runtime_imports",
                                lambda interpreter, entries, progress=None: events.append(
                                    {"phase": "runtime_import_probe", "count": len(entries)})
                                or {"degraded": {}, "results": {}})]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)
        with patch.object(setup_install.subprocess, "run", extractor.run):
            return setup_install.extract_legacy("fake7za", self.archive, self.target, events.append)

    def test_a_system_provided_runtime_dll_is_never_written(self):
        events = []
        extractor = FakeExtractor(self.target, REDUNDANT_MEMBERS)
        with patch.object(setup_install.pip_fallback, "find_system_dll",
                          lambda name: r"C:\Windows\System32"):
            self.drive(extractor, events)
        self.assertFalse((self.target / REDUNDANT_MEMBER).exists())
        self.assertTrue((self.target / "bundle/src/a.py").is_file())
        skipped = [event for event in events if event["phase"] == "extract_redundant_skipped"]
        self.assertEqual(skipped[0]["count"], 1)
        record = json.loads((self.root / setup_install.SKIP_RECORD_NAME).read_text(encoding="utf-8"))
        self.assertEqual([row["reason"] for row in record["skipped"]], ["system_redundant"])
        self.assertEqual([row["path"] for row in record["skipped"]], [REDUNDANT_MEMBER])
        # 验收**不在这里**跑：在待发布目录里启动运行时会挡住紧随其后的目录改名（实测 WinError 5）。
        self.assertNotIn("runtime_import_probe", [event["phase"] for event in events])

    def test_the_serial_rerun_also_keeps_every_member(self):
        # 阶段②：原样重跑仍被拒 → 串行（1 个 child）再重跑成功时，同样一个文件都不少。
        events = []
        extractor = DenyingExtractor(self.target, [DENIED_MEMBER], members=DENY_MEMBERS,
                                     fail_attempts=2)
        self.drive(extractor, events)
        phased = [event for event in events if event["phase"] == "extract_denied_retried"]
        self.assertEqual(len(phased), 1)
        self.assertEqual(phased[0]["workers"], 1)
        self.assertTrue(phased[0]["complete"])
        self.assertTrue((self.target / DENIED_MEMBER).is_file())
        self.assertFalse((self.root / setup_install.SKIP_RECORD_NAME).exists())

    def test_a_stale_skip_record_is_dropped_when_this_run_skips_nothing(self):
        # 记录必须描述刚解压的这棵树：上一轮写的 av-skipped.json 不能留下来被发布后的验收
        # 当成"当前这次"的事实。
        (self.root / setup_install.SKIP_RECORD_NAME).write_text('{"skipped": [{"path": "old"}]}',
                                                              encoding="utf-8")
        events = []
        extractor = FakeExtractor(self.target, MEMBERS)
        self.drive(extractor, events)
        self.assertFalse((self.root / setup_install.SKIP_RECORD_NAME).exists())

    def test_a_refused_group_is_rerun_as_is_so_nothing_has_to_be_skipped(self):
        # 实测依据（2026-10-17）：同一批被拒文件在"热度过去"后 9/9 落盘。所以第一反应必须是
        # **原样重跑**——完整性优先，跳过是最后手段。
        events = []
        extractor = DenyingExtractor(self.target, [DENIED_MEMBER], members=DENY_MEMBERS)
        self.drive(extractor, events)
        phases = [event["phase"] for event in events]
        self.assertIn("extract_parallel_failed", phases)
        self.assertIn("extract_denied_retried", phases)
        self.assertIn("extract_parallel_done", phases)
        # 没有跳过任何东西：被拒的那个文件也在，且没有 skip 记录。
        self.assertTrue((self.target / DENIED_MEMBER).is_file())
        self.assertNotIn("extract_denied_skipped", phases)
        self.assertNotIn("extract_single_done", phases)
        self.assertFalse((self.root / setup_install.SKIP_RECORD_NAME).exists())
        retried = [event for event in events if event["phase"] == "extract_denied_retried"][0]
        self.assertTrue(retried["complete"])

    def test_skipping_only_happens_after_two_complete_reruns_were_refused(self):
        events = []
        # 原样重跑（第 2 次）、串行重跑（第 3 次）都被拒，第 4 次排除成员的重跑才成功。
        extractor = DenyingExtractor(self.target, [DENIED_MEMBER], members=DENY_MEMBERS,
                                     fail_attempts=3)
        self.drive(extractor, events)
        phases = [event["phase"] for event in events]
        self.assertIn("extract_denied_skipped", phases)
        self.assertNotIn("extract_denied_retried", phases)
        self.assertFalse((self.target / DENIED_MEMBER).exists())
        record = json.loads((self.root / setup_install.SKIP_RECORD_NAME).read_text(encoding="utf-8"))
        self.assertEqual([row["reason"] for row in record["skipped"]], ["security_denied"])

    def test_an_unmappable_refusal_still_falls_back_to_one_process(self):
        events = []
        # 日志里的路径对不回成员：两轮原样重跑都失败后不允许跳过，必须走原来的回退路径。
        extractor = DenyingExtractor(self.target, [DENIED_MEMBER], members=DENY_MEMBERS,
                                     fail_attempts=3, line_path=self.target / "elsewhere.dll")
        self.drive(extractor, events)
        phases = [event["phase"] for event in events]
        self.assertIn("extract_single_done", phases)
        self.assertNotIn("extract_denied_skipped", phases)
        self.assertTrue((self.target / DENIED_MEMBER).is_file())

    def test_the_single_process_fallback_excludes_both_skip_classes(self):
        # 原样与串行重跑都失败、排除后也失败 → 退回单进程；此时两类跳过都要以 -x! 传下去，
        # 否则被拒写的文件会被重新创建一次，等于把失败从一个分块挪到整包。
        events = []
        extractor = DenyingExtractor(self.target, [DENIED_MEMBER], members=DENY_MEMBERS,
                                     fail_attempts=4)
        self.drive(extractor, events)
        phases = [event["phase"] for event in events]
        self.assertIn("extract_denied_retry_failed", phases)
        self.assertIn("extract_single_done", phases)
        exclude = {item[3:].replace("\\", "/") for item in extractor.extract_commands[-1]
                   if item.startswith("-x!")}
        self.assertEqual(exclude, {DENIED_MEMBER})


class DeployedSkipAcceptanceTests(unittest.TestCase):
    """验收跑在发布之后的最终位置上（避开"启动运行时挡住目录改名"那个窗口）。"""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="deployed_skip_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.stage = self.root / "verification" / "install"
        self.stage.mkdir(parents=True)
        self.legacy = self.root / "tool" / "gsv"
        (self.legacy / "runtime").mkdir(parents=True)
        (self.legacy / "runtime" / "python.exe").write_bytes(b"placeholder")
        self.archive = self.root / "legacy.7z"
        self.archive.write_bytes(b"x" * 16)

    def write_record(self, *entries):
        setup_install.write_skip_record(self.stage / "legacy-extracted", self.archive,
                                        list(entries), None)

    def test_no_record_means_nothing_to_verify(self):
        self.assertIsNone(setup_install.verify_deployed_skips(self.legacy, self.stage))

    def test_the_recorded_skips_are_verified_against_the_deployed_runtime(self):
        self.write_record({"path": PurePosixPath("b/runtime/Lib/site-packages/sklearn/.libs/vcomp140.dll"),
                           "reason": "security_denied", "system": ""})
        seen = {}

        def fake(interpreter, entries, progress=None):
            seen["interpreter"] = Path(interpreter)
            seen["entries"] = list(entries)
            return {"results": {"sklearn": "ImportError: DLL load failed"}, "degraded": {}}

        with patch.object(setup_install, "verify_runtime_imports", fake):
            probe = setup_install.verify_deployed_skips(self.legacy, self.stage)
        # 证明它用的是**已部署**那个运行时的解释器，而不是暂存树里的。
        self.assertEqual(seen["interpreter"], self.legacy / "runtime" / "python.exe")
        self.assertEqual([entry["reason"] for entry in seen["entries"]], ["security_denied"])
        self.assertEqual(probe["results"]["sklearn"], "ImportError: DLL load failed")
        record = json.loads((self.stage / setup_install.SKIP_RECORD_NAME).read_text(encoding="utf-8"))
        self.assertEqual(record["import_results"], {"sklearn": "ImportError: DLL load failed"})
        self.assertEqual([row["reason"] for row in record["skipped"]], ["security_denied"])


SEVEN_ZA = Path(__file__).resolve().parent.parent / "tool" / "7zip" / "x64" / "7za.exe"
needs_real_extractor = unittest.skipUnless(SEVEN_ZA.is_file(), "需要已部署的固定 7za")


@needs_real_extractor
class RealExtractorTests(unittest.TestCase):
    """Drives the pinned 7za itself: @listfile spelling, flags, and the real fallback.

    The fake extractor proves the orchestration; only 7-Zip proves that the list files,
    separators and switches actually select the members this planner grouped.
    """

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="extract_real_fixture_")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.payload = b"x" * 20000
        bundle = self.root / "bundle"
        # extract_legacy locates the GSV root by webui.py next to runtime/python.exe.
        for relative in ("src", "runtime", "notes"):
            (bundle / relative).mkdir(parents=True)
        (bundle / "webui.py").write_bytes(b"print(1)\n")
        (bundle / "runtime/python.exe").write_bytes(b"not an executable")
        (bundle / "empty.txt").write_bytes(b"")
        for name in ("a.bin", "b.bin", "c.bin", "src/d.bin", "src/e.bin"):
            (bundle / name).write_bytes(self.payload)
        self.archive = self.root / "bundle.7z"
        # -ms=4k forces several solid blocks out of this small tree, which is the shape
        # the planner needs; -mx=1 keeps the fixture fast. Members are stored relative
        # to bundle, so the extraction lands directly in the target.
        subprocess.run([str(SEVEN_ZA), "a", "-t7z", "-mx=1", "-ms=4k", str(self.archive),
                        str(bundle / "*")], check=True, stdout=subprocess.DEVNULL)
        self.target = self.root / "out"

    def listing(self):
        done = subprocess.run([str(SEVEN_ZA), "l", "-slt", "-ba", "-sccUTF-8", str(self.archive)],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
        return setup_install.parse_7z_listing(done.stdout)

    def test_real_seven_zip_fills_every_group(self):
        records = self.listing()
        self.assertGreaterEqual(len({record["block"] for record in records if record["block"]}), 2)
        events = []
        source = setup_install.extract_legacy(SEVEN_ZA, self.archive, self.target, events.append)
        self.assertTrue([event for event in events if event["phase"] == "extract_parallel_done"], events)
        self.assertFalse([event for event in events if event["phase"] == "extract_single_done"])
        produced = sorted(path.relative_to(source).as_posix() for path in source.rglob("*") if path.is_file())
        expected = {str(record["path"]).replace("\\", "/"): record["size"]
                    for record in records if not record["directory"]}
        self.assertEqual(produced, sorted(expected))
        for relative, size in expected.items():
            self.assertEqual((source / relative).stat().st_size, size, relative)

    def test_real_member_collision_falls_back_to_one_process(self):
        records = self.listing()
        victim = str(setup_install.plan_7z_extraction(records, 2)["groups"][0][1][0])
        real_scaffold = setup_install.create_7z_scaffold

        def scaffold_then_collide(target, plan, workers):
            created = real_scaffold(target, plan, workers)
            path = setup_install._destination(target, PurePosixPath(victim))
            if path.is_file():
                path.unlink()
            path.mkdir()
            (path / "occupied.bin").write_bytes(b"kept")  # 7-Zip can replace an empty
            return created  # directory, so keep it non-empty to force a real non-zero child

        events = []
        with patch.object(setup_install, "create_7z_scaffold", scaffold_then_collide):
            source = setup_install.extract_legacy(SEVEN_ZA, self.archive, self.target, events.append)
        phases = [event["phase"] for event in events]
        self.assertIn("extract_parallel_failed", phases)
        self.assertIn("extract_single_done", phases)
        recovered = source / victim.replace("\\", "/")
        self.assertTrue(recovered.is_file(), phases)
        self.assertEqual(recovered.stat().st_size, len(self.payload))


if __name__ == "__main__":
    unittest.main()
