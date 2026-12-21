"""pip 被杀软拦 DLL 时的手动解压 fallback：只跳过系统里真实存在的 VC 运行时。

360 主动防御专拦「新出现的系统运行时同名 DLL」（DLL 劫持的经典手法），真实装机里
shiboken6 的 10 个 VC 运行时全部被拒（Errno 13），而 `.py`/`.pyd` 都写进去了；重试对此
无效——每次创建都被拦。系统装了 VC++ Redist 时 System32 里本来就有这批运行时，Windows
加载顺序「应用目录 → System32」意味着 site-packages 里没有也能工作；fallback 因此手动
解压 wheel，跳过「命名是 VC 运行时 **且** System32/SysWOW64 里同名存在」的 DLL，其余
文件（含 shiboken6 自己的 shiboken6.abi3.dll）照常解压并修正 RECORD。

全部注入驱动：假 wheel（zip）、假 System32 查表、假 pip 运行器、假 import 验证——
不碰网络、不依赖本机是否装了 VC++ Redist。硬约束钉死：跳过必须两条同时成立（模式 +
系统存在），非运行时 DLL 绝不跳，任何失败都显式报错不静默。
"""

import base64
import contextlib
import hashlib
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

from voicepack_backend import pip_fallback

DIST = "shiboken6-6.7.3.dist-info"


def record_hash(data):
    digest = hashlib.sha256(data).digest()
    return "sha256=" + base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def make_wheel(path, entries, dist=DIST):
    """假 wheel：RECORD 由全部成员自动生成（与真实 wheel 同格式）。"""
    entries = dict(entries)
    lines = ["%s,%s,%d" % (name, record_hash(data), len(data))
             for name, data in sorted(entries.items())]
    entries[dist + "/RECORD"] = ("\n".join(lines) + "\n").encode()
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def shiboken_entries(extra_dlls=(), abi3=b"abi3-payload"):
    entries = {
        "shiboken6/__init__.py": b"# init\n",
        "shiboken6/Shiboken.pyd": b"pyd-payload",
        "shiboken6/shiboken6.abi3.dll": abi3,
        DIST + "/METADATA": b"Name: shiboken6\n",
        DIST + "/WHEEL": b"Wheel-Version: 1.0\n",
    }
    for name in extra_dlls:
        entries["shiboken6/" + name] = ("dll:" + name).encode()
    return entries


def lookup_in(stub):
    """假 System32 查表：名字（小写）-> 所在目录；查不到返回 None。"""
    def dll_lookup(name):
        return stub.get(name.lower())
    return dll_lookup


RUNTIMES_IN_SYSTEM = lookup_in({
    "concrt140.dll": "System32", "msvcp140.dll": "System32",
    "msvcp140_1.dll": "System32", "msvcp140_2.dll": "System32",
    "msvcp140_codecvt_ids.dll": "System32", "vcamp140.dll": "System32",
    "vccorlib140.dll": "System32", "vcomp140.dll": "System32",
    "vcruntime140.dll": "System32", "vcruntime140_1.dll": "SysWOW64",
})


class ClassifierTests(unittest.TestCase):
    def test_the_reported_av_shape_matches(self):
        text = ("ERROR: Could not install packages due to an OSError: "
                "[Errno 13] Permission denied: "
                "'C:\\v\\.venv\\Lib\\site-packages\\shiboken6\\concrt140.dll'")
        self.assertTrue(pip_fallback.looks_like_av_block(text))

    def test_winerror_5_and_32_on_native_extensions_match(self):
        self.assertTrue(pip_fallback.looks_like_av_block("OSError: [WinError 5] 拒绝访问: 'x\\Shiboken.pyd'"))
        self.assertTrue(pip_fallback.looks_like_av_block("OSError: [WinError 32] 另一个程序正在使用此文件: 'x\\foo.exe'"))

    def test_other_failures_do_not_match(self):
        self.assertFalse(pip_fallback.looks_like_av_block(
            "ERROR: No matching distribution found for PySide6==6.7.3"))
        self.assertFalse(pip_fallback.looks_like_av_block(
            "SSLError: certificate verify failed (_ssl.c:1006)"))
        # 拒绝访问但不是 DLL/.pyd/.exe：不在拦截形态里，不得触发。
        self.assertFalse(pip_fallback.looks_like_av_block(
            "[Errno 13] Permission denied: 'x\\site-packages\\shiboken6\\__init__.py'"))

    def test_the_vc_pattern_covers_the_redistributable_family_only(self):
        matched = ["concrt140.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
                   "msvcp140_codecvt_ids.dll", "msvcp140_atomic_wait.dll", "vcamp140.dll",
                   "vccorlib140.dll", "vcomp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"]
        for name in matched:
            self.assertIsNotNone(pip_fallback.VC_RUNTIME_DLL.fullmatch(name), name)
        for name in ("shiboken6.abi3.dll", "Qt6Core.dll", "msvcp140x.dll", "concrt141.dll",
                     "vcruntime140_2.dll"):
            self.assertIsNone(pip_fallback.VC_RUNTIME_DLL.fullmatch(name), name)


class ManualInstallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pip_fallback_")
        self.addCleanup(self._tmp.cleanup)
        self.site = Path(self._tmp.name) / "site-packages"

    def install(self, entries, lookup=RUNTIMES_IN_SYSTEM):
        wheel = make_wheel(Path(self._tmp.name) / "w.whl", entries)
        return pip_fallback.manual_install_wheel(wheel, self.site, lookup)

    def read_record(self):
        return (self.site / DIST / "RECORD").read_text(encoding="utf-8").splitlines()

    def test_skips_only_vc_runtimes_that_really_exist_in_system_dirs(self):
        entries = shiboken_entries(["concrt140.dll", "msvcp140_2.dll", "vcruntime140_1.dll"])
        result = self.install(entries)
        skipped = {item["path"].rsplit("/", 1)[1] for item in result["skipped"]}
        self.assertEqual(skipped, {"concrt140.dll", "msvcp140_2.dll", "vcruntime140_1.dll"})
        for name in skipped:
            self.assertFalse((self.site / "shiboken6" / name).exists(), name)
        # 自有核心 DLL 与代码文件必须原样落盘。
        self.assertEqual((self.site / "shiboken6" / "shiboken6.abi3.dll").read_bytes(), b"abi3-payload")
        self.assertTrue((self.site / "shiboken6" / "Shiboken.pyd").exists())
        self.assertEqual({item["matched_in"] for item in result["skipped"]}, {"System32", "SysWOW64"})

    def test_vc_named_dll_missing_from_system_dirs_is_still_extracted(self):
        # 硬约束 1：没装 VC++ Redist 的机器上绝不静默缺文件——两条都成立才跳。
        entries = shiboken_entries(["msvcp140_2.dll"])
        self.install(entries, lookup_in({}))
        self.assertTrue((self.site / "shiboken6" / "msvcp140_2.dll").exists())

    def test_a_non_runtime_dll_is_never_skipped_even_if_lookup_claims_it(self):
        # 硬约束 2：模式不匹配一律照常解压——shiboken6.abi3.dll 这类自有 DLL 不看表。
        entries = shiboken_entries(["foo.dll"])
        result = self.install(entries, lookup_in({"foo.dll": "System32", "shiboken6.abi3.dll": "System32"}))
        self.assertEqual(result["skipped"], [])
        self.assertTrue((self.site / "shiboken6" / "foo.dll").exists())
        self.assertTrue((self.site / "shiboken6" / "shiboken6.abi3.dll").exists())

    def test_record_is_rewritten_without_the_skipped_entries(self):
        entries = shiboken_entries(["concrt140.dll", "vcruntime140.dll"])
        self.install(entries)
        record = self.read_record()
        names = [line.split(",")[0] for line in record if line]
        self.assertNotIn("shiboken6/concrt140.dll", names)
        self.assertNotIn("shiboken6/vcruntime140.dll", names)
        for kept in ("shiboken6/shiboken6.abi3.dll", "shiboken6/__init__.py",
                     DIST + "/METADATA", DIST + "/WHEEL"):
            self.assertIn(kept, names, kept)
        installer = (self.site / DIST / "INSTALLER")
        self.assertTrue(installer.exists())
        self.assertEqual(installer.read_text(encoding="utf-8").strip(), "voicewt-pip-fallback")

    def test_a_wheel_without_record_is_rejected(self):
        wheel = Path(self._tmp.name) / "bad.whl"
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("shiboken6/__init__.py", b"x")
        with self.assertRaises(ValueError):
            pip_fallback.manual_install_wheel(wheel, self.site, lookup_in({}))

    def test_dot_data_layouts_are_rejected_not_guessed(self):
        entries = shiboken_entries()
        entries["shiboken6-6.7.3.data/scripts/tool.exe"] = b"x"
        wheel = make_wheel(Path(self._tmp.name) / "data.whl", entries)
        with self.assertRaises(ValueError):
            pip_fallback.manual_install_wheel(wheel, self.site, lookup_in({}))

    def test_console_script_entry_points_are_rejected(self):
        entries = shiboken_entries()
        entries[DIST + "/entry_points.txt"] = b"[console_scripts]\npyside6-lupdate = x\n"
        wheel = make_wheel(Path(self._tmp.name) / "ep.whl", entries)
        with self.assertRaises(ValueError):
            pip_fallback.manual_install_wheel(wheel, self.site, lookup_in({}))

    def test_path_traversal_members_are_rejected(self):
        entries = shiboken_entries()
        entries["../evil.py"] = b"x"
        wheel = make_wheel(Path(self._tmp.name) / "slip.whl", entries)
        with self.assertRaises(ValueError):
            pip_fallback.manual_install_wheel(wheel, self.site, lookup_in({}))
        self.assertFalse((self.site.parent / "evil.py").exists())

    def test_the_default_lookup_checks_the_real_system_dirs(self):
        # 与 VC 无关的恒真用例：任何 Windows 的 System32 都有 kernel32。
        self.assertTrue(pip_fallback.find_system_dll("kernel32.dll"))
        self.assertFalse(pip_fallback.find_system_dll("definitely-not-a-real-dll.dll"))


class FakeRunner:
    """假 pip：记录调用，按脚本返回 (exit, output)；download 阶段把假 wheel 写进 --dest。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        response = self.responses.pop(0)
        if len(response) == 2:
            code, output, wheels = response[0], response[1], ()
        else:
            code, output, wheels = response
        if wheels:
            dest = Path(args[args.index("--dest") + 1])
            dest.mkdir(parents=True, exist_ok=True)
            for entries, name in wheels:
                make_wheel(dest / name, entries)
        return code, output


INSTALL_FAIL_AV = ("ERROR: Could not install packages due to an OSError: "
                   "[Errno 13] Permission denied: "
                   "'C:\\v\\.venv\\Lib\\site-packages\\shiboken6\\concrt140.dll'")

WHEEL_FILES = [(shiboken_entries(["concrt140.dll"]), "shiboken6-6.7.3-cp39-abi3-win_amd64.whl")]


class RunFallbackTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pip_fallback_run_")
        self.addCleanup(self._tmp.cleanup)
        self.site = Path(self._tmp.name) / "site-packages"

    def run_fallback(self, responses, verified=(True, ""), lookup=RUNTIMES_IN_SYSTEM):
        runner = FakeRunner(responses)
        record = pip_fallback.run_fallback(
            "req.txt", python_exe="py.exe", cache_dir="cache", cert="pem",
            run_pip=runner, dll_lookup=lookup, verify_imports=lambda names: verified,
            site_dir=self.site)
        return record, runner

    def test_an_av_shaped_failure_switches_to_manual_extraction(self):
        record, runner = self.run_fallback([
            (1, INSTALL_FAIL_AV), (0, "", WHEEL_FILES)])
        self.assertEqual(record["decision"], "installed")
        self.assertEqual(record["via"], "manual")
        self.assertEqual([item["path"].rsplit("/", 1)[1] for item in record["skipped"]],
                         ["concrt140.dll"])
        self.assertIn("--only-binary=:all:", " ".join(runner.calls[-1]))

    def test_a_pip_success_on_the_confirming_run_ends_without_extraction(self):
        record, _ = self.run_fallback([(0, "Successfully installed")])
        self.assertEqual(record["decision"], "installed")
        self.assertEqual(record["via"], "pip")
        self.assertEqual(record["skipped"], [])

    def test_a_non_av_failure_stays_not_applicable(self):
        record, _ = self.run_fallback([(1, "ERROR: No matching distribution found")])
        self.assertEqual(record["decision"], "not_applicable")
        self.assertIn("No matching distribution", record["reason"])

    def test_a_download_failure_is_an_explicit_failure(self):
        record, _ = self.run_fallback([
            (1, INSTALL_FAIL_AV), (1, "SSLError: unable to get local issuer certificate")])
        self.assertEqual(record["decision"], "failed")
        self.assertIn("SSLError", record["reason"])

    def test_a_failed_import_verification_is_an_explicit_failure(self):
        record, _ = self.run_fallback(
            [(1, INSTALL_FAIL_AV), (0, "", WHEEL_FILES)],
            verified=(False, "ModuleNotFoundError: No module named 'shiboken6'"))
        self.assertEqual(record["decision"], "failed")
        self.assertIn("白名单", record["reason"])
        self.assertIn("ModuleNotFoundError", record["reason"])

    def test_the_mirror_index_url_is_threaded_into_both_pip_calls(self):
        # mirror 决策下 pip 失败会进 fallback：确认运行与取回 wheel 都必须带同一个
        # -i，否则慢源日 fallback 会在默认索引上白耗几十分钟。
        runner = FakeRunner([(1, INSTALL_FAIL_AV), (0, "", WHEEL_FILES)])
        pip_fallback.run_fallback("req.txt", python_exe="py.exe", cache_dir="cache", cert="pem",
                                  run_pip=runner, dll_lookup=RUNTIMES_IN_SYSTEM,
                                  verify_imports=lambda names: (True, ""), site_dir=self.site,
                                  index_url="https://mirrors.aliyun.com/pypi/simple")
        self.assertEqual(len(runner.calls), 2)
        for call in runner.calls:
            self.assertIn("-i", call)
            self.assertIn("https://mirrors.aliyun.com/pypi/simple", call)

    def test_without_an_index_url_no_i_is_passed(self):
        runner = FakeRunner([(0, "Successfully installed")])
        pip_fallback.run_fallback("req.txt", python_exe="py.exe", cache_dir="cache", cert="pem",
                                  run_pip=runner, dll_lookup=RUNTIMES_IN_SYSTEM,
                                  verify_imports=lambda names: (True, ""), site_dir=self.site)
        for call in runner.calls:
            self.assertNotIn("-i", call)


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pip_fallback_cli_")
        self.addCleanup(self._tmp.cleanup)
        self.site = Path(self._tmp.name) / "site-packages"

    def test_stdout_is_one_json_line_and_exit_code_follows_the_decision(self):
        runner = FakeRunner([(1, INSTALL_FAIL_AV), (0, "", WHEEL_FILES)])
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = pip_fallback.main(
                ["--requirement", "req.txt", "--cert", "pem", "--cache-dir", "cache",
                 "--python", "py.exe"],
                run_pip=runner, dll_lookup=RUNTIMES_IN_SYSTEM, site_dir=self.site,
                verify_imports=lambda names: (True, ""))
        self.assertEqual(code, 0)
        lines = [line for line in stdout.getvalue().splitlines() if line]
        self.assertEqual(len(lines), 1)
        decision = json.loads(lines[0])
        self.assertEqual(decision["decision"], "installed")
        self.assertTrue(stderr.getvalue(), "诊断必须走 stderr")

    def test_not_applicable_exits_nonzero_without_masquerading_as_success(self):
        runner = FakeRunner([(1, "ERROR: No matching distribution found")])
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = pip_fallback.main(
                ["--requirement", "req.txt", "--python", "py.exe"],
                run_pip=runner, dll_lookup=lookup_in({}), site_dir=self.site,
                verify_imports=lambda names: (True, ""))
        self.assertEqual(code, 4)
        decision = json.loads([line for line in stdout.getvalue().splitlines() if line][0])
        self.assertEqual(decision["decision"], "not_applicable")

    def test_a_failed_fallback_exits_three_with_whitelist_advice(self):
        runner = FakeRunner([(1, INSTALL_FAIL_AV), (0, "", WHEEL_FILES)])
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = pip_fallback.main(
                ["--requirement", "req.txt", "--python", "py.exe"],
                run_pip=runner, dll_lookup=RUNTIMES_IN_SYSTEM, site_dir=self.site,
                verify_imports=lambda names: (False, "ModuleNotFoundError"))
        self.assertEqual(code, 3)
        self.assertIn("白名单", stderr.getvalue())
        decision = json.loads([line for line in stdout.getvalue().splitlines() if line][0])
        self.assertEqual(decision["decision"], "failed")

    def test_the_cli_honors_index_url(self):
        runner = FakeRunner([(1, INSTALL_FAIL_AV), (0, "", WHEEL_FILES)])
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = pip_fallback.main(
                ["--requirement", "req.txt", "--python", "py.exe",
                 "--index-url", "https://mirrors.aliyun.com/pypi/simple"],
                run_pip=runner, dll_lookup=RUNTIMES_IN_SYSTEM, site_dir=self.site,
                verify_imports=lambda names: (True, ""))
        self.assertEqual(code, 0)
        for call in runner.calls:
            self.assertIn("https://mirrors.aliyun.com/pypi/simple", call)


if __name__ == "__main__":
    unittest.main()
