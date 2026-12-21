"""Stage 3B: a component selection may shrink an install, never break one.

docs/source_selection_design_v3.md section 6.4 asks that users be allowed to skip components they do
not need. A dependency graph on its own is only a claim, so EvidenceTests drives the real guards the
edges point at inside a throwaway directory: shared refuses to install without legacy, V5 wants the
OpenJTalk dictionary that the shared archives publish into the legacy runtime, and a V5 bundle's
ffmpeg resolves inside that same legacy tree. Move one of those guards and the matching edge stops
being true — those cases are what notice.

Nothing here downloads or installs: dry runs, mock probes and temporary roots only.
"""

import contextlib
import hashlib
import io
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from voicepack_backend import (bundles, component_plan, deploy_ffmpeg, deployment, language_resources,
                               setup_assets, setup_install, v5_deployment)


def app_root(root):
    """A directory that looks enough like an app root for the Installer to accept it."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / "main.py").write_text("pass\n", encoding="utf-8")
    return root


class GraphTests(unittest.TestCase):
    def test_every_component_is_declared(self):
        self.assertEqual(set(component_plan.DEPENDENCIES), set(component_plan.COMPONENTS))

    def test_every_dependency_is_a_component(self):
        for name, requirements in component_plan.DEPENDENCIES.items():
            for requirement in requirements:
                self.assertIn(requirement, component_plan.COMPONENTS, name)

    def test_graph_is_acyclic(self):
        seen = set()

        def walk(name, trail):
            self.assertNotIn(name, trail, "组件依赖成环：" + " -> ".join(list(trail) + [name]))
            if name in seen:
                return
            seen.add(name)
            for requirement in component_plan.DEPENDENCIES[name]:
                walk(requirement, trail + (name,))

        for name in component_plan.COMPONENTS:
            walk(name, ())

    def test_v5_models_pull_shared_and_then_legacy(self):
        selected, added = component_plan.resolve(["v5_models"])
        self.assertEqual(selected, component_plan.MODEL_COMPONENTS)
        self.assertEqual(set(added), {"legacy", "shared", "v5_source", "v5_runtime"})

    def test_v5_runtime_pulls_its_source_shared_and_legacy(self):
        selected, _added = component_plan.resolve(["v5_runtime"])
        self.assertEqual(selected, component_plan.MODEL_COMPONENTS)

    def test_whisper_preserves_the_complete_model_installation_unit(self):
        selected, added = component_plan.resolve(["whisper"])
        self.assertEqual(selected, ("legacy", "shared", "whisper", "v5_source", "v5_runtime", "v5_models"))
        self.assertEqual(set(added), set(component_plan.MODEL_COMPONENTS))

    def test_ffmpeg_is_standalone(self):
        self.assertEqual(component_plan.resolve(["ffmpeg"]), (("ffmpeg",), {}))

    def test_closure_is_canonically_ordered_whatever_the_input_order(self):
        first = component_plan.resolve(["v5_models", "ffmpeg", "whisper"])[0]
        second = component_plan.resolve(["ffmpeg", "whisper", "v5_models"])[0]
        self.assertEqual(first, second)
        self.assertEqual(list(first), sorted(first, key=component_plan.COMPONENTS.index))

    def test_resolving_a_closed_selection_changes_nothing(self):
        for key, components in component_plan.PRESETS.items():
            selected, added = component_plan.resolve(components)
            self.assertEqual(selected, tuple(components), key)
            self.assertEqual(added, {}, key)

    def test_old_presets_now_preserve_all_four_models_and_default_asr(self):
        self.assertEqual(component_plan.PRESETS["v5"], component_plan.COMPONENTS)
        self.assertEqual(component_plan.PRESETS["legacy"], component_plan.COMPONENTS)

    def test_labels_and_descriptions_cover_every_component(self):
        # A missing label would render an empty checkbox row in the stage 4 panel.
        for name in component_plan.COMPONENTS:
            self.assertTrue(component_plan.LABELS.get(name), name)
            self.assertTrue(component_plan.DESCRIPTIONS.get(name), name)

    def test_size_notes_only_name_components(self):
        self.assertTrue(set(component_plan.SIZE_NOTES).issubset(set(component_plan.COMPONENTS)))

    def test_added_note_names_both_the_component_and_what_pulled_it_in(self):
        note = component_plan.added_note("legacy", ["shared"])
        self.assertIn(component_plan.LABELS["legacy"], note)
        self.assertIn(component_plan.LABELS["shared"], note)

    def test_required_by_reports_the_dependents(self):
        self.assertEqual(component_plan.required_by("shared"), ("v5_runtime", "v5_models"))
        self.assertEqual(component_plan.required_by("ffmpeg"), ())

    def test_normalize_accepts_the_spellings_a_person_types(self):
        for value in ("v5-models", "V5_Models", " v5_models ", "V5 models"):
            self.assertEqual(component_plan.normalize(value), "v5_models", value)

    def test_unknown_names_are_refused_rather_than_ignored(self):
        for values in (["whiser"], ["legacy", "gpu"]):
            with self.assertRaises(component_plan.ComponentPlanError):
                component_plan.resolve(values)
            with self.assertRaises(component_plan.ComponentPlanError):
                component_plan.validated(values)

    def test_pinned_bytes_come_from_the_same_constants_the_downloaders_use(self):
        sizes = component_plan.pinned_bytes()
        self.assertEqual(sizes["legacy"], setup_install.LEGACY_SIZE)
        self.assertEqual(sizes["whisper"], sum(entry["size"] for entry in deployment.WHISPER_FILES.values()))
        self.assertEqual(sizes["v5_models"], sum(size for size, _digest in v5_deployment.MODEL_FILES.values()))
        self.assertEqual(sizes["shared"],
                         sum(entry["size"] for entry in setup_assets.MODEL_FILES.values())
                         + sum(entry["size"] for entry in setup_assets.ARCHIVES.values()))
        self.assertGreater(sizes["legacy"], sizes["shared"])
        self.assertTrue(set(sizes).issubset(set(component_plan.COMPONENTS)))


class EvidenceTests(unittest.TestCase):
    """The edges are only honest if the code still enforces them."""

    def test_shared_assets_refuse_without_the_legacy_tree(self):
        with TemporaryDirectory() as directory:
            app = app_root(Path(directory) / "app")
            with self.assertRaises(setup_assets.AssetError) as caught:
                setup_assets.ensure_shared_assets(app)
        self.assertIn("旧GSV", str(caught.exception))

    def test_v5_needs_the_openjtalk_dictionary_the_shared_archives_publish_into_legacy(self):
        with TemporaryDirectory() as directory:
            shared = Path(directory) / "tool" / "gsv"
            source = shared / "bundles" / bundles.V5_BUNDLE
            source.mkdir(parents=True)
            with self.assertRaises(ValueError) as caught:
                language_resources.language_environment(source, shared)
        self.assertIn("OpenJTalk", str(caught.exception))
        self.assertIn(str(shared / "runtime"), str(caught.exception))

    def test_a_v5_bundle_resolves_its_ffmpeg_inside_the_legacy_tree(self):
        with TemporaryDirectory() as directory:
            shared = Path(directory) / "tool" / "gsv"
            bundle = bundles.resolve_bundle("v5turbo", shared)
            self.assertEqual(bundle.source_root, shared / "bundles" / bundles.V5_BUNDLE)
            self.assertEqual(bundle.ffmpeg, shared / "runtime/ffmpeg.exe")
            self.assertTrue(Path(str(bundle.ffmpeg)).is_relative_to(shared))
            self.assertFalse(Path(str(bundle.ffmpeg)).is_relative_to(bundle.source_root))

    def test_the_v5_model_receipt_records_the_shared_dependency(self):
        # v5_deployment.models() stats s1v3.ckpt into the manifest it writes, so the file it produces
        # is meaningless without the shared base model. Asserted on the tokens rather than the whole
        # line: the wording of that statement is the evidence, its layout is not.
        source = Path(v5_deployment.__file__).read_text(encoding="utf-8")
        self.assertIn("shared_dependencies", source)
        self.assertIn("s1v3.ckpt", source)
        self.assertIn("s1v3.ckpt", setup_assets.MODEL_FILES)


class InstallerSelectionTests(unittest.TestCase):
    def test_default_selection_is_every_component_and_adds_nothing(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"))
        self.assertEqual(installer.components, component_plan.COMPONENTS)
        self.assertEqual(installer.component_additions, {})
        self.assertTrue(installer.include_whisper)

    def test_include_whisper_false_is_the_historical_flag(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"), None, False)
        self.assertEqual(installer.components, tuple(name for name in component_plan.COMPONENTS
                                                     if name != "whisper"))
        self.assertFalse(installer.include_whisper)

    def test_components_argument_resolves_the_closure(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"),
                                                 components=["v5_models"])
        self.assertEqual(installer.components, component_plan.MODEL_COMPONENTS)
        self.assertEqual(set(installer.selection_report()["added"]),
                         {"legacy", "shared", "v5_source", "v5_runtime"})

    def test_selection_report_lists_what_will_not_be_installed(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"),
                                                components=["ffmpeg"])
            self.assertEqual(installer.selection_report()["selected"], ["ffmpeg"])
            self.assertEqual(set(installer.selection_report()["skipped"]),
                             set(component_plan.COMPONENTS) - {"ffmpeg"})

    def test_plan_only_reports_the_selected_components(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"),
                                                components=["v5_models"])
            names = [entry["component"] for entry in installer.plan()]
        self.assertEqual(names, list(component_plan.MODEL_COMPONENTS))

    def test_steps_keep_the_established_order_for_a_selection(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"),
                                                components=["v5_models"])
            self.assertEqual([name for name, _op in installer._steps()],
                             list(component_plan.MODEL_COMPONENTS))
            everything = setup_install.Installer(app_root(Path(directory) / "app2"))
        self.assertEqual([name for name, _op in everything._steps()],
                         ["legacy", "shared", "v5_source", "v5_runtime", "v5_models", "whisper", "ffmpeg"])

    def test_dry_run_writes_no_component_tree(self):
        with TemporaryDirectory() as directory:
            app = app_root(Path(directory) / "app")
            installer = setup_install.Installer(app, components=["v5_models"])
            with contextlib.redirect_stdout(io.StringIO()) as out:
                result = installer.run(dry_run=True)
            self.assertEqual(result["status"], "dry_run")
            self.assertEqual([entry["component"] for entry in result["components"]],
                             list(component_plan.MODEL_COMPONENTS))
            self.assertEqual(result["selection"]["skipped"],
                             ["whisper", "ffmpeg"])
            self.assertFalse((app / "tool").exists())
            self.assertFalse((app / "verification").exists())
            event = json.loads(out.getvalue().strip().splitlines()[-1])
            self.assertEqual(event["phase"], "plan")
            self.assertEqual(event["downloads_started"], False)

    def test_check_skips_verifications_of_components_that_were_declined(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"), components=["ffmpeg"])
            installed = [{"component": "ffmpeg", "status": "installed"}]
            with patch.object(type(installer), "plan", return_value=installed), \
                    patch.object(type(installer), "_legacy") as legacy, \
                    patch.object(type(installer), "_probe") as probe, \
                    patch.object(deploy_ffmpeg, "verify_capabilities") as capabilities:
                with contextlib.redirect_stdout(io.StringIO()):
                    installer.check()
        self.assertEqual(probe.call_count, 0)
        self.assertEqual(legacy.call_count, 0)
        self.assertEqual(capabilities.call_count, 1)

    def test_full_check_still_probes_both_runtimes(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"))
            entries = [{"component": name, "status": "installed"} for name in component_plan.COMPONENTS]
            probes = {"python": "x", "transformers": "4.51.3", "cuda_available": False,
                      "torch": "t", "torchaudio": "t", "devices": []}
            with patch.object(type(installer), "plan", return_value=entries), \
                    patch.object(type(installer), "_legacy") as legacy, \
                    patch.object(type(installer), "_probe", return_value=probes) as probe, \
                    patch.object(deploy_ffmpeg, "verify_capabilities") as capabilities:
                with contextlib.redirect_stdout(io.StringIO()):
                    report = installer.check()
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(legacy.call_count, 1)
        self.assertEqual(capabilities.call_count, 1)
        self.assertEqual(sorted(report["probes"]), ["legacy", "v5"])

    def test_a_partial_check_does_not_advertise_probes_it_never_ran(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"), components=["ffmpeg"])
            entries = [{"component": "ffmpeg", "status": "installed"}]
            with patch.object(type(installer), "plan", return_value=entries), \
                    patch.object(deploy_ffmpeg, "verify_capabilities"):
                with contextlib.redirect_stdout(io.StringIO()):
                    report = installer.check()
        self.assertEqual(report["probes"], {})

    def test_check_reverifies_selected_bytes_and_never_rewrites_the_tampered_file(self):
        # A component selection may narrow what --check covers, but it must not weaken the cover it
        # keeps: test_deployment.py proves the byte-for-byte verification happens inside a deploy,
        # and this drives the same guard through the Installer's own entry point.
        #
        # components=["legacy"] is load-bearing. Ask for nothing and the other six components
        # report "missing", so check() raises its own "组件缺失或冲突" before a single file is read
        # and the assertion below would pass against a tree it never opened.
        #
        # _baseline is patched rather than populated: Installer._baseline reads the app-relative
        # voicepack_backend/source_baseline.json and pins its entry count at 187, so no throwaway
        # tree can satisfy it — and _legacy calls self._baseline, not deployment._baseline.
        with TemporaryDirectory() as directory:
            app = app_root(Path(directory) / "app")
            legacy = app / "tool" / "gsv"
            contents = {"runtime/python.exe": b"not an executable",
                        "runtime/python39._pth": b"python39.zip\n",
                        "runtime/ffmpeg.exe": b"ffmpeg placeholder",
                        deployment.USERS_PTH: ("\n".join(deployment.USERS_PATHS) + "\n").encode("utf-8")}
            for relative, payload in contents.items():
                path = legacy / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
            # The manifest sits in tool/ and its file keys are relative to tool/gsv.
            baseline = {"bundle": "test_only_bundle", "files": {"config.py": "0" * 64}}
            fingerprint = deployment.object_hash(baseline["files"])
            manifest = {"component": "gsv", "source_fingerprint": fingerprint,
                        "files": {relative: {"size": len(payload),
                                             "sha256": hashlib.sha256(payload).hexdigest()}
                                  for relative, payload in contents.items()}}
            (app / "tool" / "component_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            probes = {"python": "3.9.13", "torch": "2.7.0+cu128", "torchaudio": "2.7.0+cu128",
                      "transformers": "4.51.3", "cuda_available": False, "devices": []}
            installer = setup_install.Installer(app, components=["legacy"])
            # _probe is patched because the real one spawns a subprocess with a 90 s timeout;
            # the assert_not_called below is what proves the failure landed before any probe ran.
            with patch.object(type(installer), "_baseline", return_value=(baseline, fingerprint)), \
                    patch.object(type(installer), "plan", return_value=[
                        {"component": name, "status": "installed"} for name in component_plan.MODEL_COMPONENTS]), \
                    patch.object(type(installer), "_probe", return_value=probes) as probe:
                with contextlib.redirect_stdout(io.StringIO()):
                    installer.check()
                self.assertEqual(probe.call_count, 2, "both retained runtimes must reach their probe")
                probe.reset_mock()
                tampered = legacy / "runtime/ffmpeg.exe"
                tampered.write_bytes(b"tampered bytes")
                # A second Installer: legacy_hash_verified caches one full pass per process, so the
                # same instance would reuse it and skip the verification under test.
                with contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaisesRegex(deployment.DeploymentError, "组件字节校验失败") as caught:
                        setup_install.Installer(app, components=["legacy"]).check()
                self.assertIn("runtime/ffmpeg.exe", str(caught.exception))
                # Verification reads, it never repairs: the tampered bytes are left exactly as
                # found for the user to inspect or restore from the preserved original.
                self.assertEqual(tampered.read_bytes(), b"tampered bytes")
                probe.assert_not_called()

    def test_a_ready_v5_runtime_stages_no_torch_wheel(self):
        # The 3 GB torch pair is only fetched by the step that installs the runtime, so a machine
        # that already has a verified one must not pay for it again on a plain re-check.
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"), components=["v5_runtime"])
            with patch.object(type(installer), "_v5_runtime", return_value=True), \
                    patch.object(v5_deployment, "stage_torch_wheels") as staged, \
                    patch.object(v5_deployment, "dependencies") as install:
                outcome = installer._ensure_v5_runtime()
        self.assertEqual(outcome, "verified_existing")
        staged.assert_not_called()
        install.assert_not_called()


class CommandLineTests(unittest.TestCase):
    def test_no_new_flag_means_the_historical_full_install(self):
        self.assertEqual(setup_install._requested_components([], [], False),
                         list(component_plan.COMPONENTS))

    def test_skip_whisper_is_unchanged_behaviour(self):
        self.assertEqual(setup_install._requested_components([], [], True),
                         [name for name in component_plan.COMPONENTS if name != "whisper"])

    def test_only_replaces_the_default_range(self):
        self.assertEqual(setup_install._requested_components(["v5_models", "ffmpeg"], [], False),
                         ["v5_models", "ffmpeg"])

    def test_comma_and_space_separated_names_are_split(self):
        self.assertEqual(setup_install._requested_components(["legacy, shared"], [], False),
                         ["legacy", "shared"])
        self.assertEqual(setup_install._requested_components(["legacy shared"], [], False),
                         ["legacy", "shared"])

    def test_skip_drops_from_the_requested_range(self):
        self.assertEqual(setup_install._requested_components(["shared", "whisper"], ["whisper"], False),
                         ["shared"])

    def test_a_typoed_skip_is_refused_instead_of_becoming_no_skip(self):
        with self.assertRaises(component_plan.ComponentPlanError):
            setup_install._requested_components([], ["legacyy"], False)

    def test_main_refuses_a_bad_component_with_a_usage_exit_code(self):
        with TemporaryDirectory() as directory:
            with contextlib.redirect_stderr(io.StringIO()) as err, \
                    contextlib.redirect_stdout(io.StringIO()):
                code = setup_install.main(["--app-root", str(app_root(Path(directory) / "app")),
                                           "--dry-run", "--skip", "nope"])
        self.assertEqual(code, 2)
        self.assertIn("未知组件", err.getvalue())

    def test_main_reports_the_pull_in_before_installing_anything(self):
        with TemporaryDirectory() as directory:
            with contextlib.redirect_stderr(io.StringIO()) as err, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                code = setup_install.main(["--app-root", str(app_root(Path(directory) / "app")),
                                           "--dry-run", "--only", "v5_models"])
        self.assertEqual(code, 0)
        self.assertIn("已自动带上", err.getvalue())
        payload = [json.loads(line) for line in out.getvalue().splitlines() if line.startswith("{")]
        plan_event = [item for item in payload if item["phase"] == "plan"]
        self.assertEqual([entry["component"] for entry in plan_event[0]["components"]],
                         list(component_plan.MODEL_COMPONENTS))
        self.assertEqual(set(plan_event[0]["selection"]["added"]),
                         {"legacy", "shared", "v5_source", "v5_runtime"})


class OrderContractTests(unittest.TestCase):
    """三处组件清单只允许「顺序」不同，不允许「成员」漂移。

    COMPONENTS 是 GUI 面板的显示顺序（installer_gui 按它的下标建行，渲染顺序契约由
    test_installer_components_ui 的 StructureTests 锁住）；Installer._steps() 是安装执行
    顺序（whisper 因依赖排第 6）；Installer.plan() 是检查输出顺序（历史上 whisper 最后）。
    谁都不该为了整齐去统一这三种顺序——会动到 GUI 的行查找；但新增组件时必须三处同时
    出现，这里锁的就是这条成员一致性。
    """

    def test_steps_and_plan_cover_exactly_the_component_set_without_duplicates(self):
        with TemporaryDirectory() as directory:
            installer = setup_install.Installer(app_root(Path(directory) / "app"))
            steps = [name for name, _operation in installer._steps()]
            planned = [entry["component"] for entry in installer.plan()]
        for names in (steps, planned):
            self.assertEqual(sorted(names), sorted(component_plan.COMPONENTS))
            self.assertEqual(len(names), len(set(names)))
        # whisper 在三处各占一个位置且顺序各不相同：这是有意的历史/依赖安排，锁在这里
        # 防止「顺手排整齐」破坏 GUI 行序或依赖步序。
        self.assertEqual(steps.index("whisper"), 5)
        self.assertEqual(planned.index("whisper"), len(planned) - 1)
        self.assertEqual(component_plan.COMPONENTS.index("whisper"), 2)


if __name__ == "__main__":
    unittest.main()
