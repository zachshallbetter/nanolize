# Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Portable CI must retain the original comparison and reject corrupted oracles."""
import json
import re
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from nanolize.capabilities import plan_capabilities
from nanolize.capability_verification import capture_capability_baseline, verify_capability_scope
from nanolize.verification import _digest
from nanolize.verification_bundle import export_verification_bundle, verify_verification_bundle


class VerificationBundleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nanolize-bundle-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "original"
        self.root.mkdir()
        (self.root / "core.py").write_text("def value():\n    return 7\n")
        (self.root / "optional.py").write_text("# optional\n" * 40 + "VALUE = 9\n")
        (self.root / "tests").mkdir()
        (self.root / "tests/oracle.txt").write_text("Frozen explicit fixture\n")
        self.manifest = {
            "schema_version": 1, "name": "Portable example", "goal": "Preserve core output",
            "capabilities": [{"id": "core", "label": "Core", "required": True, "paths": ["core.py"]},
                             {"id": "optional", "label": "Optional", "paths": ["optional.py"]}],
            "checks": [{"name": "output", "argv": [sys.executable, "-B", "-c",
                         "import core; print(core.value())"], "compare": "output",
                        "inputs": ["tests/oracle.txt"], "capabilities": ["core"],
                        "runtime": {"python": True, "modules": ["core"]}}],
        }

    def capture(self):
        return capture_capability_baseline(
            self.root, plan_capabilities(self.root, self.manifest, 50), allow_execution=True)

    def bundle(self):
        captured = self.capture()
        exported = export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        return captured, exported

    def candidate(self):
        candidate = self.base / "moved-candidate"
        shutil.copytree(self.root, candidate, ignore=shutil.ignore_patterns(".nanolize", "__pycache__"))
        (candidate / "optional.py").unlink()
        return candidate

    def verify(self, candidate, exported, **kwargs):
        return verify_verification_bundle(candidate, exported["bundle_path"],
                                          exported["bundle_sha256"], allow_execution=True, **kwargs)

    def test_moved_checkout_uses_frozen_output_and_origin_checks(self):
        captured, exported = self.bundle()
        candidate = self.candidate()
        result = self.verify(candidate, exported)
        self.assertEqual(result["status"], "checks_passed", result["issues"])
        self.assertTrue(result["obligation_ledger"]["summary"]["complete"])
        self.assertEqual(result["verification_bundle"]["original_plan_sha256"], captured["plan_sha256"])
        self.assertEqual({item["capability"]: item["status"] for item in
                          result["obligation_ledger"]["records"]}, {"core": "verified", "optional": "retired"})
        self.assertNotIn("baseline_path", result)

    def test_a_bundle_holds_nothing_of_how_the_originals_files_import_each_other(self):
        # A plan carries the original's import table (file_imports), by which a job cuts its scopes. A
        # verification reads nothing of it, so the bundle's plan is without it, as every bundle was.
        (self.root / "optional.py").write_text("import core\n" + (self.root / "optional.py").read_text())
        captured, exported = self.bundle()
        frozen = json.loads(Path(captured["baseline_path"]).read_text())["plan"]
        self.assertEqual(frozen["file_imports"], {"optional.py": ["core.py"]})
        bundle = json.loads(Path(exported["bundle_path"]).read_text())
        self.assertNotIn("file_imports", bundle["plan"])
        self.assertNotIn("file_imports", json.dumps(bundle))
        self.assertEqual(self.verify(self.candidate(), exported)["status"], "checks_passed")

    def test_a_bundle_holds_nothing_of_how_the_plan_is_cut_into_scopes(self):
        # A plan also says how its scopes are cut (the plan's ``scopes``: the rule, the limit, what its C and C++
        # files include). As with the import table, a verification reads nothing of it and the bundle's plan is
        # without it. No test said so: the one above reads the table alone, and a bundle that kept the plan's
        # ``scopes`` passed it.
        (self.root / "native").mkdir()
        (self.root / "native/codec.c").write_text('#include "codec.h"\nint f(void) { return 1; }\n')
        (self.root / "native/codec.h").write_text("int f(void);\n")
        self.manifest["capabilities"][0]["paths"].append("native")
        captured, exported = self.bundle()
        frozen = json.loads(Path(captured["baseline_path"]).read_text())["plan"]
        self.assertEqual(frozen["scopes"]["includes"], {"native/codec.c": ["native/codec.h"]})
        self.assertEqual(set(frozen["scopes"]), {"rule", "max_tokens", "includes"})
        text = Path(exported["bundle_path"]).read_text()
        self.assertNotIn("scopes", json.loads(text)["plan"])
        for word in ('"scopes"', '"includes"', '"max_tokens"'):
            self.assertNotIn(word, text)
        self.assertEqual(self.verify(self.candidate(), exported)["status"], "checks_passed")

    def test_a_plan_with_inventory_warnings_exports(self):
        # Before: a local named digest shadowed records.digest, so export crashed on any warning.
        (self.root / "broken.py").write_text("def (\n")  # "Python analysis unavailable for broken.py"
        self.manifest["capabilities"][1]["paths"].append("broken.py")
        _, exported = self.bundle()
        self.assertEqual(exported["status"], "exported")
        # What the plan's snapshot was incomplete for travels as data (the code, the file's path and kind): a
        # selection is decided by it. Its words, like a warning's, travel as a digest.
        text = Path(exported["bundle_path"]).read_text()
        self.assertNotIn("Python analysis unavailable", text)
        bundle = json.loads(text)
        for findings in (bundle["plan"]["findings"], bundle["baseline"]["snapshot"]["findings"]):
            self.assertEqual([(item["code"], item["path"], item["blocking"]) for item in findings],
                             [("unparsable", "broken.py", True)])
            self.assertRegex(findings[0]["message"], r"^Frozen inventory warning sha256: [0-9a-f]{64}$")
        # The selection leaves the file's capability out, so the frozen baseline is no incomplete one: a
        # candidate without the file verifies against the bundle.
        candidate = self.candidate()
        (candidate / "broken.py").unlink()
        result = self.verify(candidate, exported)
        self.assertEqual(result["status"], "checks_passed", result["issues"])

    def test_original_durations_reach_the_repair_policy(self):
        # Before: the bundle dropped them, so the beyond-timeout and slow-check rules never applied.
        _, exported = self.bundle()
        result = self.verify(self.candidate(), exported)
        self.assertIsInstance(result["checks"][0]["baseline"]["duration_seconds"], float)

    def test_wrong_output_exit_zero_is_a_regression(self):
        _, exported = self.bundle()
        candidate = self.candidate()
        (candidate / "core.py").write_text("def value():\n    return 99\n")
        result = self.verify(candidate, exported)
        self.assertEqual(result["checks"][0]["current"]["exit_code"], 0)
        self.assertEqual(result["status"], "regressed")
        self.assertEqual(result["obligation_ledger"]["records"][0]["status"], "failed")

    def test_bundle_contains_no_source_output_local_paths_or_environment_values(self):
        secret = "private-check-environment-value"
        self.manifest["checks"][0]["env"] = {"NANOLIZE_PRIVATE_FIXTURE": secret}
        _, exported = self.bundle()
        text = Path(exported["bundle_path"]).read_text()
        for value in (str(self.root), str(Path(sys.executable).resolve()), secret,
                      "def value():", "Frozen explicit fixture"):
            self.assertNotIn(value, text)
        candidate = self.candidate()
        with self.assertRaisesRegex(ValueError, "environment"):
            self.verify(candidate, exported)
        result = self.verify(candidate, exported, environment={"NANOLIZE_PRIVATE_FIXTURE": secret})
        self.assertEqual(result["status"], "checks_passed", result["issues"])

    def left_out(self, argv=None, **check):
        """Record one original check that left acceptance at a conversion, with its owner's entry."""
        self.manifest["original_checks"] = [{
            "name": "old-tests", "files": ["tests/test_old.py"], "left_out": "private_structure", "names": ["core._cache"],
            "check": {"name": "old-tests", "capabilities": ["core"],
                      "argv": argv or [sys.executable, "-m", "pytest", "tests/test_old.py"], **check},
            "tests": [{"id": "tests/test_old.py::test_cache", "coupled": True}]}]

    def test_a_check_that_left_acceptance_is_stated_without_this_host_and_the_bundle_verifies(self):
        # tomli, bidict, requests, cactus-core: a conversion keeps the owner's entry of a check it takes out of
        # acceptance (original_checks), with this environment's interpreter. Only the checks of acceptance were
        # made portable, so every such bundle was refused as "unavailable":
        # "absolute path (plan.manifest.original_checks[0].check.argv[0]); use relative check inputs".
        import sysconfig
        from nanolize.records import digest
        secret, packages = "private-left-out-environment-value", sysconfig.get_paths()["purelib"]
        self.left_out(env={"NANOLIZE_OLD_FIXTURE": secret, "NANOLIZE_OLD_DATA": str(self.root / "tests")},
                      inputs=["tests/oracle.txt"],
                      runtime={"python": True, "modules": ["core"], "allowed_roots": [".", packages]})
        captured, exported = self.bundle()
        self.assertEqual(exported["status"], "exported")
        text = Path(exported["bundle_path"]).read_text()
        for value in (str(self.root), sys.executable, str(Path(sys.executable).resolve()), secret,
                      str(Path(sys.prefix).resolve())):
            self.assertNotIn(value, text)
        bundle = json.loads(text)
        (entry,) = bundle["plan"]["manifest"]["original_checks"]
        self.assertEqual(entry["check"]["argv"], ["{python}", "-m", "pytest", "tests/test_old.py"])
        self.assertEqual(entry["check"]["runtime"]["allowed_roots"],
                         [".", "{prefix}/" + Path(packages).resolve().relative_to(Path(sys.prefix).resolve()).as_posix()])
        # Its environment values are not in the bundle either, and neither are their digests. Nothing runs this
        # check where a bundle is verified, so nothing would verify a digest, and one of a short value or of a
        # path is found by guessing (review): each value is the word "withheld", and the receipt lists the fields.
        self.assertEqual(entry["check"]["env"], {"NANOLIZE_OLD_FIXTURE": "withheld", "NANOLIZE_OLD_DATA": "withheld"})
        self.assertEqual(bundle["required_environment"], {})
        for value in (digest(secret), digest("{repo}/tests"), digest(str(self.root / "tests"))):
            self.assertNotIn(value, text)
        self.assertEqual(exported["withheld"], ["plan.manifest.original_checks[0].check.env.NANOLIZE_OLD_DATA",
                                                "plan.manifest.original_checks[0].check.env.NANOLIZE_OLD_FIXTURE"])
        # The job's own plan keeps the entry as its owner wrote it: a replay on this host runs it.
        frozen = json.loads(Path(captured["baseline_path"]).read_text())["plan"]["manifest"]["original_checks"][0]["check"]
        self.assertEqual((frozen["argv"][0], frozen["env"]["NANOLIZE_OLD_FIXTURE"]), (sys.executable, secret))
        result = self.verify(self.candidate(), exported)
        self.assertEqual(result["status"], "checks_passed", result["issues"])

    def test_the_environment_values_of_a_check_that_left_acceptance_are_not_in_a_bundle(self):
        # Such an entry run by a PATH program held no path, so nothing refused it, and the values of its
        # environment were exported in clear, which a bundle never holds.
        from nanolize.records import digest
        secret = "private-left-out-environment-value"
        self.left_out(argv=["pytest", "tests/test_old.py"], env={"NANOLIZE_OLD_FIXTURE": secret})
        _, exported = self.bundle()
        text = Path(exported["bundle_path"]).read_text()
        self.assertNotIn(secret, text)
        self.assertNotIn(digest(secret), text)
        bundle = json.loads(text)
        self.assertEqual(bundle["plan"]["manifest"]["original_checks"][0]["check"]["argv"], ["pytest", "tests/test_old.py"])
        self.assertEqual(bundle["plan"]["manifest"]["original_checks"][0]["check"]["env"], {"NANOLIZE_OLD_FIXTURE": "withheld"})
        self.assertEqual(bundle["required_environment"], {})
        # A value of a check of acceptance is still asked for where the bundle is verified, and this one is not.
        self.manifest["checks"][0]["env"] = {"NANOLIZE_PRIVATE_FIXTURE": "explicit"}
        exported = export_verification_bundle(self.root, self.capture()["baseline_path"], self.base / "both.json")
        self.assertEqual(sorted(json.loads(Path(exported["bundle_path"]).read_text())["required_environment"]), ["output"])
        candidate = self.candidate()
        with self.assertRaisesRegex(ValueError, "environment: NANOLIZE_PRIVATE_FIXTURE"):
            self.verify(candidate, exported)
        result = self.verify(candidate, exported, environment={"NANOLIZE_PRIVATE_FIXTURE": "explicit"})
        self.assertEqual(result["status"], "checks_passed", result["issues"])

    def test_the_plan_of_a_verified_bundle_names_this_interpreter_in_a_check_that_left_acceptance(self):
        # Where a bundle is verified the plan is recomputed with the interpreter of that place: for the checks
        # that left acceptance too, so no part of that plan still holds the placeholder.
        import sysconfig
        from nanolize import verification_bundle as bundles
        packages = sysconfig.get_paths()["purelib"]
        self.left_out(runtime={"python": True, "modules": ["core"], "allowed_roots": [".", packages]})
        _, exported = self.bundle()
        with patch.object(bundles, "replan", wraps=bundles.replan) as replanned:
            result = self.verify(self.candidate(), exported)
        self.assertEqual(result["status"], "checks_passed", result["issues"])
        check = replanned.call_args.kwargs["manifest"]["original_checks"][0]["check"]
        self.assertEqual(check["argv"][0], sys.executable)
        self.assertEqual(check["runtime"]["allowed_roots"], [".", str(Path(packages).resolve())])

    def test_a_path_in_a_check_that_left_acceptance_still_stops_the_export_and_the_error_names_it(self):
        # Only the interpreter has a portable form. Any other location of this host in such a check is refused
        # as it is in a check of acceptance, and the error names the field (before: always argv[0]).
        self.left_out(argv=[sys.executable, "-m", "pytest", "--rootdir=/srv/private/project", "tests/test_old.py"])
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(plan.manifest.original_checks\[0\].check.argv\[3\]\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        # A program that is no interpreter and is named by its place on this host, and an input outside the tree.
        self.left_out(argv=["/opt/tools/bin/tox", "-e", "py"])
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, "PATH executable or repository-relative command"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        self.left_out(runtime={"python": True, "modules": ["core"], "allowed_roots": [".", str(self.base)]})
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, "check environment: old-tests"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        self.assertFalse((self.base / "bundle.json").exists())

    def test_an_interpreter_named_without_a_path_in_a_check_that_left_acceptance_is_no_second_interpreter(self):
        # Review: the checks of acceptance run by this interpreter's path and the check that left by "python"
        # counted as two interpreters, and the export, which was made before, was refused. Nothing runs that
        # entry where a bundle is verified, and a name without a path names no interpreter of this host: it is
        # stated as {python} like any other and is not counted.
        self.left_out(argv=["python", "-m", "pytest", "tests/test_old.py"])
        _, exported = self.bundle()
        self.assertEqual(exported["status"], "exported")
        bundle = json.loads(Path(exported["bundle_path"]).read_text())
        self.assertEqual(bundle["plan"]["manifest"]["original_checks"][0]["check"]["argv"],
                         ["{python}", "-m", "pytest", "tests/test_old.py"])
        self.assertEqual(self.verify(self.candidate(), exported)["status"], "checks_passed")
        # Two interpreters among the checks of acceptance are still two, by name or by path.
        self.manifest["checks"].append({"name": "named", "argv": ["python3", "-B", "-c", "pass"], "capabilities": ["core"]})
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, "one explicitly selected Python interpreter"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "other.json")

    def test_a_check_that_left_acceptance_with_another_interpreter_stops_the_export(self):
        # A bundle states one interpreter ({python}) and is verified with one: the rule counts the checks that
        # left acceptance as it counts the others.
        self.left_out(argv=[str(self.base / "other-environment/bin/python3"), "-m", "pytest", "tests/test_old.py"])
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, "one explicitly selected Python interpreter"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        self.assertFalse((self.base / "bundle.json").exists())

    def test_modified_or_resigned_bundle_cannot_replace_pinned_baseline(self):
        _, exported = self.bundle()
        candidate = self.candidate()
        path = Path(exported["bundle_path"])
        record = json.loads(path.read_text())
        record["baseline"]["results"][0]["stdout_sha256"] = "0" * 64
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.verify(candidate, exported)
        record.pop("integrity")
        record["integrity"] = {"algorithm": "sha256", "digest": _digest(record)}
        path.write_text(json.dumps(record))
        with self.assertRaisesRegex(ValueError, "pinned"):
            self.verify(candidate, exported)

    def test_changed_original_cannot_be_exported_by_resigning_only_wrapper(self):
        captured = self.capture()
        path = Path(captured["original_baseline_path"])
        original = json.loads(path.read_text())
        original["results"][0]["stdout_sha256"] = "0" * 64
        original.pop("integrity")
        original["integrity"] = {"algorithm": "sha256", "digest": _digest(original)}
        path.write_text(json.dumps(original))
        with self.assertRaisesRegex(ValueError, "reference"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")

    def test_changed_oracle_is_blocked(self):
        _, exported = self.bundle()
        candidate = self.candidate()
        (candidate / "tests/oracle.txt").write_text("Changed verification input")
        result = self.verify(candidate, exported)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["checks"][0]["current"]["status"], "not_run")
        self.assertFalse(result["obligation_ledger"]["summary"]["complete"])

    def test_no_checks_cannot_be_frozen_or_exported(self):
        self.manifest["checks"] = []
        with self.assertRaisesRegex(ValueError, "selected_leaf_checks_missing"):
            self.bundle()

    def test_preexisting_failure_stays_attributed_in_the_portable_bundle(self):
        (self.root / "core.py").write_text("def value():\n    raise SystemExit(3)\n")
        _, exported = self.bundle()
        record = json.loads(Path(exported["bundle_path"]).read_text())
        issue = next(i for i in record["baseline"]["issues"] if i["code"] == "preexisting_failure")
        self.assertEqual(issue["checks"], ["output"])
        result = self.verify(self.candidate(), exported)
        failure = next(i for i in result["issues"] if i["code"] == "preexisting_failure")
        self.assertEqual(failure["checks"], ["output"])
        self.assertEqual(result["status"], "unverified")

    def test_authorization_and_independent_digest_are_required(self):
        _, exported = self.bundle()
        candidate = self.candidate()
        with self.assertRaises(PermissionError):
            verify_verification_bundle(candidate, exported["bundle_path"], exported["bundle_sha256"])
        with self.assertRaisesRegex(ValueError, "pinned"):
            verify_verification_bundle(candidate, exported["bundle_path"], None, allow_execution=True)

    def test_stale_api_contract_is_rejected_before_execution_and_missing_is_unknown(self):
        plan = plan_capabilities(self.root, self.manifest, 50)
        self.assertIn("operation_contract_digest", plan)
        stale = dict(plan, operation_contract_digest="0" * 64)
        with patch("nanolize.verification._run_check", side_effect=AssertionError("must not execute")):
            with self.assertRaisesRegex(ValueError, "contract is stale"):
                capture_capability_baseline(self.root, stale, allow_execution=True)
        plan.pop("operation_contract_digest")
        captured = capture_capability_baseline(self.root, plan, allow_execution=True)
        self.assertEqual(captured["operation_contract_compatibility"], "unknown")
        result = verify_capability_scope(self.root, captured["baseline_path"], allow_execution=True)
        self.assertIsNone(result["source_operation_contract_digest"])
        self.assertEqual(result["operation_contract_compatibility"], "unknown")

    def test_wrapper_cannot_resign_a_different_api_contract(self):
        captured = self.capture()
        path = Path(captured["baseline_path"])
        wrapper = json.loads(path.read_text())
        wrapper["operation_contract_digest"] = "0" * 64
        wrapper.pop("integrity")
        wrapper["integrity"] = {"algorithm": "sha256", "digest": _digest(wrapper)}
        path.write_text(json.dumps(wrapper))
        with self.assertRaisesRegex(ValueError, "reference"):
            verify_capability_scope(self.root, path, allow_execution=True)

    def test_saved_verification_is_not_an_original_baseline(self):
        captured = self.capture()
        result = verify_capability_scope(self.root, captured["baseline_path"], allow_execution=True)
        old = self.base / "report.json"
        old.write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "integrity|baseline"):
            export_verification_bundle(self.root, old, self.base / "bundle.json")

    def commit(self):
        for argv in (["init", "-q", "--initial-branch=main"], ["add", "."],
                     ["-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "original"]):
            subprocess.run(["git", *argv], cwd=self.root, check=True, capture_output=True)

    def test_a_validity_policy_with_this_hosts_commands_still_exports_and_verifies(self):
        # Before (six runs): the policy was copied as it is, the template's interpreter is this
        # environment's absolute path, and the whole bundle was refused as "unavailable".
        secret, runner = "private-template-environment-value", str(self.base / "tools" / "runner")
        self.commit()
        policy = {"repetitions": 2, "budget_seconds": 120, "design": False,
                  "runner_argv": [runner, "--config=" + str(self.base / "runner.json"), "--model", "m"],
                  "coverage_exemptions": [{"capability": "optional", "reason": "Kept in " + str(self.base) + "/notes"}],
                  "test_template": {"argv": [sys.executable, "-B", "-m", "pytest", "{test_file}", "--junitxml={junit_path}"],
                                    "env": {"NANOLIZE_TEMPLATE_FIXTURE": secret}}}
        captured = capture_capability_baseline(self.root, plan_capabilities(self.root, self.manifest, 50),
                                               allow_execution=True, check_validation=policy)
        self.assertEqual(captured["validity"]["policy"]["test_template"]["argv"][0], sys.executable)
        exported = export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        self.assertEqual(exported["status"], "exported")
        text = Path(exported["bundle_path"]).read_text()
        for value in (str(self.base), sys.executable, str(Path(sys.executable).resolve()), secret, runner):
            self.assertNotIn(value, text)
        stated = json.loads(text)["baseline"]["validity"]["policy"]
        self.assertEqual(stated["test_template"]["argv"], ["{python}", "-B", "-m", "pytest", "{test_file}",
                                                           "--junitxml={junit_path}"])
        self.assertEqual(stated["runner_argv"], ["withheld", "withheld", "--model", "m"])
        self.assertEqual(stated["test_template"]["env"], {"NANOLIZE_TEMPLATE_FIXTURE": "withheld"})
        self.assertEqual(stated["coverage_exemptions"], [{"capability": "optional", "reason": "withheld"}])
        self.assertEqual((stated["repetitions"], stated["strict"]), (2, False))
        # The receipt says which fields the bundle does not state.
        self.assertEqual(exported["withheld"], [
            "validity.policy.coverage_exemptions[0].reason", "validity.policy.runner_argv[0]",
            "validity.policy.runner_argv[1]", "validity.policy.test_template.env.NANOLIZE_TEMPLATE_FIXTURE"])
        candidate = self.candidate()
        shutil.rmtree(candidate / ".git")  # the copy is the candidate's files, not a checkout with a deleted tracked file
        result = self.verify(candidate, exported)
        self.assertEqual(result["status"], "checks_passed", result["issues"])
        self.assertEqual(result["leaf_coverage"]["status"], "ready")  # the verifier still reads the policy it needs

    def test_what_a_policy_withholds_is_not_stated_at_all_and_a_path_in_any_form_is_withheld(self):
        # Review: a withheld part was stated as an unsalted digest that a dictionary of three names turned
        # back into /home/alice/venv/bin/pytest, though nothing ever verifies it; and a path after a flag,
        # a colon or a bracket, a relative path out of the repository and a named home were stated as written.
        from nanolize.records import digest
        self.commit()
        policy = {"repetitions": 2, "budget_seconds": 120, "design": False,
                  "runner_argv": ["/home/alice/.local/bin/claude", "-I/home/alice/include", "x:/home/alice/y", "--cfg=/__w/alice/cfg",
                                  "../../home/alice/rel", "--model", "m", "~alice/run", "[/home/alice/z]", "C:\\alice\\run"],
                  "coverage_exemptions": [{"capability": "optional",
                                           "reason": "alice keeps it; see -L/home/alice/lib and /project/alice/notes"}],
                  "test_template": {"argv": ["/home/alice/venv/bin/pytest", "{test_file}", "--junitxml={junit_path}", "--rootdir",
                                             "/home/alice/proj", "-c:/home/alice/pytest.ini", "--rootdir=" + str(self.root)],
                                    "env": {"HOME": "/home/alice", "USER": "alice"}, "inputs": ["tests/oracle.txt"]}}
        captured = capture_capability_baseline(self.root, plan_capabilities(self.root, self.manifest, 50),
                                               allow_execution=True, check_validation=policy)
        exported = export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        text = Path(exported["bundle_path"]).read_text()
        stated = json.loads(text)["baseline"]["validity"]["policy"]
        self.assertEqual(stated["runner_argv"], ["withheld"] * 5 + ["--model", "m", "withheld", "withheld", "withheld"])
        self.assertEqual(stated["test_template"], {
            "argv": ["withheld", "{test_file}", "--junitxml={junit_path}", "--rootdir", "withheld", "withheld", "--rootdir={repo}"],
            "env": {"HOME": "withheld", "USER": "withheld"}, "inputs": ["tests/oracle.txt"]})
        self.assertEqual(stated["coverage_exemptions"], [{"capability": "optional", "reason": "withheld"}])
        self.assertNotIn("alice", text)
        guesses = {digest(form % name) for name in ("alice", "bob") for form in (
            "/home/%s/venv/bin/pytest", "/home/%s/.local/bin/claude", "/home/%s", "%s", "/home/%s/proj")}
        self.assertFalse([guess for guess in guesses if guess in json.dumps(stated)])
        self.assertEqual(len(exported["withheld"]), 8 + 3 + 2 + 1)

    def test_a_knowledge_record_that_would_publish_a_path_is_refused_and_the_error_says_where(self):
        from nanolize.knowledge_operations import build_agent_knowledge
        other = build_agent_knowledge(self.root, self.manifest)["manifest"]
        other["knowledge"]["contracts"][0]["statement"] = "Ported from /project/alice/legacy/core"
        with self.assertRaisesRegex(ValueError, r"absolute path \(plan.manifest.knowledge.contracts\[0\].statement\)"):
            baseline = capture_capability_baseline(self.root, plan_capabilities(self.root, other, 50), allow_execution=True)
            export_verification_bundle(self.root, baseline["baseline_path"], self.base / "other.json")

    def test_a_bundle_of_an_earlier_version_is_refused_with_a_message_that_says_so(self):
        # An earlier version froze test facts into a plan's knowledge (records that name the checks and
        # tests they come from) and pointed its checks to them. This version has none and reads no such
        # plan: it says whose the bundle is, before it runs anything.
        from nanolize.knowledge_operations import build_agent_knowledge
        from nanolize import verification as core
        self.manifest = build_agent_knowledge(self.root, self.manifest)["manifest"]
        _, exported = self.bundle()
        self.assertEqual(self.verify(self.candidate(), exported)["status"], "checks_passed")
        bundle = json.loads(Path(exported["bundle_path"]).read_text())
        fact = {"id": "fact.0123456789abcdef.1", "capabilities": ["core"], "kind": "behavior", "status": "reviewed",
                "statement": "value() returns 7.", "evidence_ids": [], "details": {},
                "tested_by": ["output"], "cases": ["tests/oracle.txt"]}

        def earlier(change, name):
            body = json.loads(json.dumps({key: value for key, value in bundle.items() if key != "integrity"}))
            change(body["plan"]["manifest"])
            sealed = core.seal(body)
            path = self.base / name
            path.write_text(json.dumps(sealed))
            return {"bundle_path": str(path), "bundle_sha256": sealed["integrity"]["digest"]}

        def with_fact(manifest):
            manifest["knowledge"]["contracts"].append(fact)
            manifest["checks"][0]["knowledge_ids"] = [fact["id"]]
        ran = []
        with patch("nanolize.capability_verification.verify_capability_scope", side_effect=ran.append), \
                patch("nanolize.verification_bundle.replan", side_effect=ran.append):
            with self.assertRaisesRegex(ValueError, "written by an earlier version of nanolize: the knowledge holds test "
                                                    r"facts\..* Use the version that wrote it"):
                self.verify(self.base / "moved-candidate", earlier(with_fact, "earlier.json"))
        self.assertEqual(ran, [])  # said before the plan is recomputed or a check runs
        # A bundle of that version whose plan holds no fact: its leaf test policy still has the switch for
        # writing them.
        def switched(manifest):
            pass
        policy = earlier(switched, "policy.json")
        body = json.loads(Path(policy["bundle_path"]).read_text())
        body = {key: value for key, value in body.items() if key != "integrity"}
        body["baseline"]["validity"] = {**body["baseline"].get("validity", {}), "policy": {"facts": False, "design": True}}
        sealed = core.seal(body)
        Path(policy["bundle_path"]).write_text(json.dumps(sealed))
        with self.assertRaisesRegex(ValueError, "written by an earlier version of nanolize: the leaf test policy has the facts switch"):
            self.verify(self.base / "moved-candidate", {"bundle_path": policy["bundle_path"], "bundle_sha256": sealed["integrity"]["digest"]})
        # A record that only has a fact's id, and a check that names it, are this version's: an owner may
        # name a record so. Such a bundle verifies.
        def named(manifest):
            manifest["knowledge"]["contracts"].append({key: value for key, value in fact.items() if key not in ("tested_by", "cases")})
            manifest["knowledge"]["contracts"].sort(key=lambda item: item["id"])
            manifest["checks"][0]["knowledge_ids"] = [fact["id"]]
        self.assertEqual(self.verify(self.base / "moved-candidate", earlier(named, "named.json"))["status"], "checks_passed")

    def test_a_test_files_signatures_are_not_part_of_a_bundle(self):
        # python-dotenv: a test's parametrize('C:\\Users', ...) is in its signature record, which no
        # verification reads (the test file is frozen by its hash), and it stopped the export as a path.
        (self.root / "tests/test_core.py").write_text(
            "import pytest\n\n\n@pytest.mark.parametrize('value', ['C:\\\\Users', '/etc/app/.env'])\n"
            "def test_value(value, tmp='/var/lib/app/data'):\n    assert value\n")
        # A production module that is a test by its name: its signatures are in the analysis alone.
        (self.root / "pkg").mkdir()
        (self.root / "pkg/__init__.py").write_text("")
        (self.root / "pkg/test_time_augmentation.py").write_text("def augment(image, flips=2):\n    return image\n")
        self.manifest["capabilities"][0]["paths"].append("pkg")
        captured, exported = self.bundle()
        bundle = json.loads(Path(exported["bundle_path"]).read_text())
        self.assertEqual(sorted(bundle["baseline"]["snapshot"]["analysis"]),
                         ["core.py", "optional.py", "pkg/__init__.py", "pkg/test_time_augmentation.py"])
        # The fixture's check reports no cases: a case id states a parameter as the runner wrote it (see
        # reliable-workflows.md), so this holds for the signature record only.
        self.assertNotIn("/var/lib/app/data", json.dumps(bundle))
        self.assertNotIn("parametrize", json.dumps(bundle))
        candidate = self.candidate()
        self.assertEqual(self.verify(candidate, exported)["status"], "checks_passed")
        # Review: the signature of core.py is also in snapshot["contracts"]; this one only the analysis carries.
        (candidate / "pkg/test_time_augmentation.py").write_text("def augment(image):\n    return image\n")
        self.assertIn("pkg/test_time_augmentation.py:augment", json.dumps(self.verify(candidate, exported)))

    def markers_check(self, names):
        """A check that reports one case for each of ``names``, as a test runner writes its report."""
        (self.root / "tests/check_markers.py").write_text(
            "import sys\nfrom xml.sax.saxutils import quoteattr\nsys.path.insert(0, '.')\nimport core\n\n\n"
            "def case():\n    try:\n        return core.value() == 7\n    except Exception:\n        return False\n\n\n"
            "names = [name for name in %r if getattr(core, 'DROP', None) != name]\n"
            "cases = {name: case() and getattr(core, 'BREAK', None) != name for name in names}\n"
            "with open(sys.argv[-1], 'w') as report:\n"
            "    report.write('<testsuite>' + ''.join('<testcase classname=\"tests.test_markers\" name=%%s>%%s</testcase>'\n"
            "                 %% (quoteattr(name), '' if ok else '<failure/>') for name, ok in cases.items()) + '</testsuite>')\n"
            "sys.exit(0 if all(cases.values()) else 1)\n" % (names,))
        self.manifest["checks"].append({"name": "markers", "capabilities": ["core"], "inputs": ["tests/check_markers.py"],
                                        "argv": [sys.executable, "-B", "tests/check_markers.py", "{junit_path}"]})

    def test_a_case_id_that_only_looks_like_a_path_is_stated_by_its_digest_and_still_compared(self):
        # packaging (B1): a parametrized test of the marker parser has 'C:\ ...' in its id, a value the parser
        # is given. The whole bundle was refused for it ("absolute path (baseline.results[0].case_status key);
        # use relative check inputs"), and no relative input could change a test's parameter.
        from nanolize.capability_verification import load_frozen_baseline
        from nanolize.records import digest
        quoted = 'test_quoted[python_version == "C:\\ x"]'
        names = ["test_plain", quoted, "test_spaced[name @ /srv/pkg/x]", "test_bracket[/etc/app/.env]"]
        self.markers_check(names)
        self.commit()
        policy = {"repetitions": 2, "budget_seconds": 120, "design": False}
        captured = capture_capability_baseline(self.root, plan_capabilities(self.root, self.manifest, 50),
                                               allow_execution=True, check_validation=policy)
        exported = export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        self.assertEqual(exported["status"], "exported")
        text = Path(exported["bundle_path"]).read_text()
        bundle = json.loads(text)
        ids = ["tests.test_markers::" + name for name in names]
        stated = ["tests.test_markers::test_%s[case-sha256:%s]" % (name, digest(case))
                  for name, case in (("quoted", ids[1]), ("spaced", ids[2]))]
        portable = [ids[0], stated[0], stated[1], ids[3]]
        # The two ids the scan refused are stated by their digest behind the test's name; the others as written.
        self.assertEqual(bundle["baseline"]["results"][1]["case_status"], dict.fromkeys(portable, "passed"))
        for value in ("C:\\\\", "/srv/pkg", str(self.root)):
            self.assertNotIn(value, text)
        # So are the cases a knockout broke and the cases of the leaf assignment, which are the same ids.
        validity = bundle["baseline"]["validity"]
        self.assertEqual(validity["matrix"]["markers"]["core"]["failed_cases"], portable)
        self.assertEqual(sorted(validity["assignment"]["markers"]["cases"]), sorted(portable))
        # This host's frozen baseline keeps the runner's own ids.
        frozen = load_frozen_baseline(Path(captured["baseline_path"]))[2]
        self.assertEqual(sorted(frozen["results"][1]["case_status"]), sorted(ids))
        self.assertEqual(frozen["validity"]["matrix"]["markers"]["core"]["failed_cases"], ids)

        def verified(**changes):
            candidate = self.base / "-".join(["candidate", *changes])
            shutil.copytree(self.root, candidate, ignore=shutil.ignore_patterns(".nanolize", "__pycache__", ".git"))
            (candidate / "optional.py").unlink()
            (candidate / "core.py").write_text("def value():\n    return 7\n" + "".join(
                "%s = %r\n" % item for item in changes.items()))
            return self.verify(candidate, exported)

        # Where the bundle is verified each case is compared with itself, under the id that run gave it.
        result = verified()
        self.assertEqual(result["status"], "checks_passed", result["issues"])
        same = result["checks"][1]
        self.assertEqual((same["status"], sorted(same["baseline"]["case_status"])), ("passed", sorted(ids)))
        self.assertEqual(same["baseline"]["case_status"], same["current"]["case_status"])
        broken = verified(BREAK=quoted)["checks"][1]
        self.assertEqual((broken["status"], broken["current"]["case_status"][ids[1]]), ("regressed", "failed"))
        # A case that no longer runs has no counterpart: its identifier stays as stated, and it counts as not executed.
        dropped = verified(DROP=quoted)["checks"][1]
        self.assertEqual((dropped["status"], dropped["reason"]), ("regressed", "baseline_cases_not_executed"))
        self.assertEqual(sorted(dropped["baseline"]["case_status"]), sorted([ids[0], stated[0], ids[2], ids[3]]))
        # An id as a bundle states it: only what the scan refuses gets an identifier, and a name that is
        # itself shaped like a path is not kept beside it.
        from nanolize.verification_bundle import _portable_case
        self.assertEqual(_portable_case("tests.test_a::test_b[x-1]", self.root), "tests.test_a::test_b[x-1]")
        self.assertEqual(_portable_case("/srv/suite::test_b[x]", self.root), "case-sha256:" + digest("/srv/suite::test_b[x]"))
        self.assertEqual(_portable_case("suite::test_b D:\\x", self.root), "case-sha256:" + digest("suite::test_b D:\\x"))

    def test_a_bundle_that_states_a_case_by_digest_says_so_in_its_revision(self):
        # Review: such a bundle still stated the first revision, so a verifier without the digests read it, found
        # no case of its run under them and reported a correct candidate as regressed (baseline_cases_not_executed)
        # instead of refusing a bundle it cannot read.
        from nanolize import verification_bundle as bundles
        self.markers_check(["test_plain", 'test_quoted[python_version == "C:\\ x"]'])
        captured, exported = self.bundle()
        stated = json.loads(Path(exported["bundle_path"]).read_text())
        self.assertEqual((stated["schema_version"], stated["verifier_revision"], exported["verifier_revision"]),
                         (1, "nanolize-frozen-capability-v2", "nanolize-frozen-capability-v2"))
        candidate = self.candidate()
        result = self.verify(candidate, exported)
        self.assertEqual((result["status"], result["verification_bundle"]["verifier_revision"]),
                         ("checks_passed", "nanolize-frozen-capability-v2"), result["issues"])
        self.assertEqual(bundles._REVISIONS, ("nanolize-frozen-capability-v1", "nanolize-frozen-capability-v2"))
        # A verifier that knows the first revision alone, as every one before this change, refuses the bundle.
        with patch.object(bundles, "_REVISIONS", (bundles.VERIFIER_REVISION,)), self.assertRaisesRegex(
                ValueError, "Unsupported verification bundle schema or verifier revision"):
            self.verify(candidate, exported)
        # A bundle that states every case as the runner wrote it is of the first revision, as before.
        (self.root / "tests/check_markers.py").write_text((self.root / "tests/check_markers.py").read_text().replace(
            'python_version == "C:\\\\ x"', "/etc/app/.env"))
        captured = self.capture()
        plain = export_verification_bundle(self.root, captured["baseline_path"], self.base / "plain.json")
        text = Path(plain["bundle_path"]).read_text()
        self.assertEqual((json.loads(text)["verifier_revision"], plain["verifier_revision"]),
                         ("nanolize-frozen-capability-v1", "nanolize-frozen-capability-v1"))
        self.assertIn("test_quoted[/etc/app/.env]", text)
        self.assertNotIn("case-sha256", text)
        with patch.object(bundles, "_REVISIONS", (bundles.VERIFIER_REVISION,)):
            moved = self.base / "moved-plain"
            shutil.copytree(self.root, moved, ignore=shutil.ignore_patterns(".nanolize", "__pycache__"))
            (moved / "optional.py").unlink()
            self.assertEqual(verify_verification_bundle(moved, plain["bundle_path"], plain["bundle_sha256"],
                                                        allow_execution=True)["status"], "checks_passed")

    def test_a_case_id_that_names_this_checkout_still_stops_the_export(self):
        # The repository's root in an id is a location of this host, whatever the test does with it: refused
        # as before, and the error says where. Every other text of the metadata is scanned as it was.
        self.markers_check(["test_plain", "test_data[%s/tests/data.toml]" % self.root, "test_named[x %s]" % self.root])
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(baseline.results\[1\].case_status key\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        self.assertFalse((self.base / "bundle.json").exists())

    def test_a_case_id_that_names_this_checkout_through_a_link_still_stops_the_export(self):
        # Review: the id was compared with one spelling of the root, the plan's. An id that held the checkout
        # through a symbolic link was no longer refused for its shape: it was stated by its digest and exported.
        from nanolize.records import digest
        from nanolize.verification_bundle import _portable_case
        link, elsewhere = self.base / "link", self.base / "elsewhere"
        link.symlink_to(self.root, target_is_directory=True)
        elsewhere.mkdir()
        (self.base / "other").symlink_to(elsewhere, target_is_directory=True)
        for case in ("m::t[x %s/tests/data.toml]" % link, "m::t[x %s]" % link, "m::t[x %s/tests/../tests/data.toml]" % link,
                     "m::t[x %s/tests/data.toml]" % self.root, "m::t[--data=%s/tests/data.toml]" % link):
            self.assertEqual(_portable_case(case, self.root), case, case)
        # A link that leads elsewhere names no checkout: an id that only looks like a path, stated by its digest.
        for case in ("m::t[x %s/data.toml]" % (self.base / "other"), "m::t[x /srv/pkg/x]", 'm::t[x "C:\\ y"]'):
            self.assertEqual(_portable_case(case, self.root), "m::t[case-sha256:" + digest(case) + "]", case)
        self.markers_check(["test_plain", "test_data[x %s/tests/data.toml]" % link])
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(baseline.results\[1\].case_status key\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")
        self.assertFalse((self.base / "bundle.json").exists())

    def test_a_relative_search_path_is_the_same_environment_wherever_the_fingerprint_is_taken(self):
        # A job's worker runs in its job directory and a verification anywhere: PYTHONPATH=src was read from
        # the process's directory, so a job's bundle never verified ("environment_changed") anywhere else.
        import os
        from nanolize import runtime_guard
        check = {"name": "output", "argv": [sys.executable], "env": {"PYTHONPATH": "src" + os.pathsep, "PATH": "bin"}}
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        seen = set()
        for directory in (self.root, self.base, Path(here)):
            os.chdir(directory)
            seen.add(runtime_guard.environment_fingerprint(check, self.root)["sha256"])
        other = self.base / "elsewhere"
        other.mkdir()
        seen.add(runtime_guard.environment_fingerprint(check, other)["sha256"])  # another checkout of the same tree
        self.assertEqual(len(seen), 1)
        self.assertEqual(runtime_guard._path("src", self.root.resolve()), "<repository>/src")
        self.assertEqual(runtime_guard._path("", self.root.resolve()), "<repository>/.")
        self.assertEqual(runtime_guard._path("/usr/bin", self.root.resolve()), str(Path("/usr/bin").resolve()))
        # A job-like capture from one directory verifies from another.
        self.manifest["checks"][0]["env"] = {"PYTHONPATH": "."}
        os.chdir(self.base)
        captured, exported = self.bundle()
        os.chdir(self.root)
        self.assertEqual(self.verify(self.candidate(), exported, environment={"PYTHONPATH": "."})["status"], "checks_passed")

    def test_runtime_roots_in_the_check_environment_are_stated_from_its_prefix(self):
        # Before: an audit that allows a dependency's real directory made the bundle unavailable
        # ("Bundle paths must remain repository-relative").
        import sysconfig
        packages = sysconfig.get_paths()["purelib"]
        self.manifest["checks"][0]["runtime"]["allowed_roots"] = [".", packages]
        _, exported = self.bundle()
        text = Path(exported["bundle_path"]).read_text()
        self.assertNotIn(str(Path(sys.prefix).resolve()), text)
        runtime = json.loads(text)["plan"]["manifest"]["checks"][0]["runtime"]
        self.assertEqual(runtime["allowed_roots"],
                         [".", "{prefix}/" + Path(packages).resolve().relative_to(Path(sys.prefix).resolve()).as_posix()])
        result = self.verify(self.candidate(), exported)
        self.assertEqual(result["status"], "checks_passed", result["issues"])
        from nanolize.verification_bundle import _environment_root
        with self.assertRaisesRegex(ValueError, "inside the check environment"):
            _environment_root("{prefix}/../outside", {"{prefix}": "/environment", "{base_prefix}": "/base"})
        # A root of the repository whose name starts like a placeholder would be read as one where the bundle is verified.
        (self.root / "{prefix}").mkdir()
        self.manifest["checks"][0]["runtime"]["allowed_roots"] = [".", "{prefix}"]
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, "placeholder: output"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "other.json")
        (self.root / "{prefix}").rmdir()
        # A root that is neither in the repository nor in the check environment has no portable form.
        self.manifest["checks"][0]["runtime"]["allowed_roots"] = [".", str(self.base)]
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, "check environment: output"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "other.json")

    def test_a_description_exports_with_a_route_and_never_with_a_path(self):
        # What leaves this host is held to more than what an author may read: in a description a path of
        # one segment, the route of a request line and a URL are product values, and nothing else is.
        self.manifest["goal"] = "Preserve the cookie path '/app', the command /sendMessage and GET /redirect/1"
        self.manifest["capabilities"][0]["description"] = "Answers GET /status; see https://example.org/docs/api/index.html"
        self.assertEqual(self.bundle()[1]["status"], "exported")
        # Review: these were exported as written once descriptions followed the rule for an author's text.
        for field, text in (("goal", "Ported from /project/alice/legacy/core"), ("goal", "Kept on D:\\work\\alice\\core"),
                            ("goal", "Uploads go to /builds/latest/x"), ("goal", "The cookie path is '/app/session'"),
                            ("goal", "Built with -I/srv9/alice/include"), ("goal", "Tools in /usr/local/alice-tools/bin/x"),
                            ("goal", "Notes in ~alice/notes"), ("goal", "Output goes to /tmp/out"),
                            ("description", "Kept under /cluster/home/alice/x"), ("description", "See file:///project/alice/x"),
                            ("label", "Core (/scratch2/alice/y)")):
            manifest = json.loads(json.dumps(self.manifest))
            manifest["goal"] = "Preserve core output"
            where = "plan.manifest.goal" if field == "goal" else "plan.manifest.capabilities[0]." + field
            (manifest if field == "goal" else manifest["capabilities"][0])[field] = text
            captured = capture_capability_baseline(self.root, plan_capabilities(self.root, manifest, 50), allow_execution=True)
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, r"absolute path \(" + re.escape(where) + r"\)"):
                export_verification_bundle(self.root, captured["baseline_path"], self.base / "other.json")
        # A path in a command is refused as before, and the error says where it is.
        self.manifest["goal"] = "Preserve core output"
        self.manifest["checks"][0]["argv"][3] = "import core; print(core.value()) # see /srv/private/notes"
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(plan.manifest.checks\[0\].argv\[3\]\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "other.json")

    def test_what_refuses_the_export_is_known_before_any_baseline_exists(self):
        # Two recorded runs sealed their contract without a bundle: the signature of a web handler held its
        # route ('@app.post("/get_worker_address")'), which reads as an absolute path, and the owner learned of
        # it after the seal. The export's own rules are now asked of what is settled before a job starts (the
        # manifest and the production files' signatures), when a review starts, and name every such field.
        from nanolize.verification_bundle import EXPORT_FIELDS, export_refusals

        def plan():
            return plan_capabilities(self.root, self.manifest, 50)
        self.assertEqual(export_refusals(self.root, plan()), [])
        self.assertEqual(self.bundle()[1]["status"], "exported")
        original = (self.root / "core.py").read_text()
        (self.root / "core.py").write_text(
            "def route(path):\n    def wrap(function):\n        return function\n    return wrap\n\n\n"
            '@route("/get_worker_address")\ndef value():\n    return 7\n')
        told = export_refusals(self.root, plan())
        self.assertEqual(len(told), 1)
        self.assertRegex(told[0], r"^A job of this review will not export its verification bundle: its portable "
                                  r"metadata would hold absolute paths, or values shaped like them, in 2 fields "
                                  r"\(baseline.snapshot.contracts.core.py.value; "
                                  r"baseline.snapshot.analysis.core.py.contracts.value\)\.")
        # A field is named, never its value or a place of this machine.
        self.assertNotIn("get_worker_address", told[0])
        self.assertNotIn(str(self.base), told[0])
        # The export refuses the same baseline, for the first of the fields.
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(baseline.snapshot.contracts.core.py.value\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "route.json")
        (self.root / "core.py").write_text(original)
        # A field of the manifest is named the same way, as the export names it.
        self.manifest["checks"][0]["argv"][3] = "import core; print(core.value()) # see /srv/private/notes"
        told = export_refusals(self.root, plan())
        self.assertIn("an absolute path, or a value shaped like one, in 1 field (plan.manifest.checks[0].argv[3]).", told[0])
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(plan.manifest.checks\[0\].argv\[3\]\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "argv.json")
        # Many fields: the first EXPORT_FIELDS are named and the rest counted.
        self.manifest["checks"][0]["argv"] += ["--note=/srv/private/%d" % index for index in range(EXPORT_FIELDS + 3)]
        self.assertIn("in %d fields (" % (EXPORT_FIELDS + 4), export_refusals(self.root, plan())[0])
        self.assertIn("; and 4 more). ", export_refusals(self.root, plan())[0])
        # What the export refuses without scanning a field is said in the export's own words.
        self.manifest["checks"][0]["argv"] = ["/opt/tools/bin/runner", "core.py"]
        self.assertEqual(export_refusals(self.root, plan()), [
            "A job of this review will not export its verification bundle: Portable checks need a PATH executable "
            "or repository-relative command."])

    def test_a_manifest_with_a_command_claim_exports_its_bundle_and_only_its_interpreter_and_environment_are_restated(self):
        # First real run with a command claim (performance_commands: the project's own benchmark command). The
        # skill has its argv start with the test environment's python, an absolute path, and the receipt said
        # "... will not export its verification bundle: its portable metadata would hold an absolute path ... in
        # 1 field (plan.manifest.performance_commands[0].argv[0])": the one command of a manifest whose
        # interpreter the bundle stated as written, so a job with such a claim never got its bundle.
        from nanolize.verification_bundle import export_refusals
        (self.root / "speed.py").write_text("import core\nprint('speed: %.1f tokens/s' % (100.0 * core.value()))\n")
        claim = {"id": "text-speed", "measures": "Tokens per second of the text benchmark.",
                 "argv": [sys.executable, "-B", "speed.py", "--quiet"], "scripts": ["speed.py"], "gpus": 0,
                 "env": {"NANOLIZE_SPEED_DATA": str(self.base / "elsewhere" / "data")},
                 "numbers": [{"name": "tokens_per_second", "regex": "speed: ([0-9.]+) tokens/s", "direction": "higher"}]}
        self.manifest["capabilities"][0]["paths"] = ["core.py", "speed.py"]
        self.manifest["performance_commands"] = [claim]

        def plan():
            return plan_capabilities(self.root, self.manifest, 50)
        self.assertEqual(export_refusals(self.root, plan()), [])  # before: the note that names argv[0]
        captured, exported = self.bundle()
        self.assertEqual(exported["status"], "exported")
        bundle = json.loads(Path(exported["bundle_path"]).read_text())
        stated, = bundle["plan"]["manifest"]["performance_commands"]
        # Its interpreter as a check's own, its environment withheld (nothing runs the command where a bundle is
        # verified, so no commitment is made of it), and nothing else of it changed.
        self.assertEqual((stated["argv"], stated["env"]), (["{python}", "-B", "speed.py", "--quiet"],
                                                           {"NANOLIZE_SPEED_DATA": "withheld"}))
        self.assertEqual({key: stated[key] for key in ("id", "measures", "scripts", "numbers", "repeats", "gpus", "timeout")},
                         {**{key: claim[key] for key in ("id", "measures", "scripts", "numbers", "gpus")}, "repeats": 3, "timeout": 600})
        self.assertEqual(exported["withheld"], ["plan.manifest.performance_commands[0].env.NANOLIZE_SPEED_DATA"])
        self.assertNotIn("text-speed", bundle.get("required_environment", {}))
        self.assertFalse([word for word in (sys.executable, str(self.base)) if word in json.dumps(bundle)])
        # It verifies at another place, with the command's interpreter named as the checks' is there.
        candidate = self.candidate()
        result = self.verify(candidate, exported)
        self.assertEqual(result["status"], "checks_passed", result["issues"])
        self.assertEqual(result["verification_bundle"]["original_plan_sha256"], captured["plan_sha256"])
        # The rule is as it was for every other field of the claim, and for its command as for a check's.
        for change, where in (({"argv": [sys.executable, "speed.py", "--weights", "/srv/private/weights"]}, r"argv\[3\]"),
                              ({"measures": "Tokens per second, see /srv/private/notes."}, "measures"),
                              ({"stdin": "/srv/private/prompt.txt"}, "stdin")):
            self.manifest["performance_commands"] = [{**claim, **change}]
            with self.subTest(where=where):
                told, = export_refusals(self.root, plan())
                self.assertRegex(told, r"an absolute path, or a value shaped like one, in 1 field "
                                       r"\(plan\.manifest\.performance_commands\[0\]\." + where + r"\)\.")
                with self.assertRaisesRegex(ValueError, r"absolute path \(plan\.manifest\.performance_commands\[0\]\." + where + r"\)"):
                    export_verification_bundle(self.root, self.capture()["baseline_path"], self.base / "refused.json")
        # A program that is no interpreter, by an absolute path, and a second interpreter of this host: refused in
        # the words a check's command is refused with.
        self.manifest["performance_commands"] = [{**claim, "argv": ["/opt/tools/bin/benchmark", "speed.py"]}]
        self.assertEqual(export_refusals(self.root, plan()), [
            "A job of this review will not export its verification bundle: Portable checks need a PATH executable "
            "or repository-relative command."])
        self.manifest["performance_commands"] = [{**claim, "argv": ["/opt/other/bin/python3", "speed.py"]}]
        self.assertEqual(export_refusals(self.root, plan()), [
            "A job of this review will not export its verification bundle: Portable bundles require one explicitly "
            "selected Python interpreter."])
        # An interpreter that is named without a place of this host is stated the same way and counts for nothing.
        self.manifest["performance_commands"] = [{**claim, "argv": ["python3", "speed.py"]}]
        self.assertEqual(export_refusals(self.root, plan()), [])

    def test_a_manifest_whose_checks_are_lent_an_install_exports_its_bundle_without_the_place(self):
        # The directories an install left that a job's checks are lent (dependency_directories) are absolute
        # paths of a test environment on this machine: a job with one got no bundle ("the manifest must hold
        # the absolute path"). They are withheld and listed, as the other directories of the machine are.
        from nanolize.verification_bundle import export_refusals
        environment = self.base.resolve() / "environment"
        install = environment / "project/node_modules"
        (install / "dep").mkdir(parents=True)
        entry = {"path": "node_modules", "directory": str(install)}
        (environment / "nanolize-environment.json").write_text(json.dumps({
            "operation": "test_environment", "status": "ready", "project_dir": str(environment / "project"),
            "dependencies": [entry]}))
        self.manifest["dependency_directories"] = [entry]
        self.assertEqual(export_refusals(self.root, plan_capabilities(self.root, self.manifest, 50)), [])
        captured, exported = self.bundle()
        self.assertEqual((exported["status"], exported["withheld"]), ("exported", ["plan.manifest.dependency_directories[0]"]))
        text = Path(exported["bundle_path"]).read_text()
        self.assertFalse([word for word in (str(environment), "dependency_directories") if word in text])
        self.assertFalse([check for check in json.loads(text)["baseline"]["checks"] if "dependencies" in check])
        # The baseline the job keeps is as it was captured: its checks carry the entry.
        frozen = json.loads(Path(captured["baseline_path"]).read_text())["plan"]["manifest"]
        self.assertEqual(frozen["dependency_directories"], [entry])

    def test_a_manifest_that_declares_asset_and_cache_directories_exports_its_bundle_without_them(self):
        # The manifest's asset_directories and cache_directories are absolute paths by their own rule, so a
        # manifest that declared one got "... will not export its verification bundle: ... an absolute path ...
        # (plan.manifest.asset_directories[0])" and never had a bundle. They name places of the machine the job
        # ran on: withheld, and listed in the export's receipt.
        from nanolize.verification_bundle import export_refusals
        outside = self.base.resolve() / "outside"
        weights, kernels, data = outside / "weights", outside / "kernels", outside / "data"
        for directory in (weights, kernels, data):
            directory.mkdir(parents=True)
        self.manifest.update(asset_directories=[str(weights), str(data)], cache_directories=[str(kernels)])

        def plan():
            return plan_capabilities(self.root, self.manifest, 50)
        self.assertEqual(plan()["manifest"]["asset_directories"], sorted([str(weights), str(data)]))
        self.assertEqual(export_refusals(self.root, plan()), [])  # before: the note, for three fields
        captured, exported = self.bundle()
        self.assertEqual(exported["status"], "exported")
        self.assertEqual(exported["withheld"], ["plan.manifest.asset_directories[0]", "plan.manifest.asset_directories[1]",
                                                "plan.manifest.cache_directories[0]"])
        bundle = json.loads(Path(exported["bundle_path"]).read_text())
        self.assertFalse([key for key in ("asset_directories", "cache_directories") if key in bundle["plan"]["manifest"]])
        self.assertFalse([check for check in bundle["baseline"]["checks"] if "assets" in check or "caches" in check])
        self.assertFalse([word for word in (str(outside), "asset_directories", "cache_directories", ".nanolize-checks")
                          if word in json.dumps(bundle)])
        # The baseline the job keeps is as it was captured: its checks carry the directories.
        frozen = json.loads(Path(captured["baseline_path"]).read_text())["plan"]["manifest"]
        self.assertEqual(frozen["cache_directories"], [str(kernels)])
        # It verifies at another place, where the checks run without them.
        result = self.verify(self.candidate(), exported)
        self.assertEqual(result["status"], "checks_passed", result["issues"])
        self.assertEqual(result["verification_bundle"]["original_plan_sha256"], captured["plan_sha256"])
        # With a command claim both are withheld, each named in its place.
        (self.root / "speed.py").write_text("print('speed: 1.0 tokens/s')\n")
        self.manifest["capabilities"][0]["paths"] = ["core.py", "speed.py"]
        self.manifest["performance_commands"] = [{
            "id": "text-speed", "measures": "Tokens per second.", "argv": [sys.executable, "speed.py"], "scripts": ["speed.py"],
            "env": {"MODEL_DIR": str(weights)},
            "numbers": [{"name": "tokens_per_second", "regex": "speed: ([0-9.]+) tokens/s", "direction": "higher"}]}]
        self.assertEqual(export_refusals(self.root, plan()), [])
        both = export_verification_bundle(self.root, self.capture()["baseline_path"], self.base / "with-claim.json")
        self.assertEqual(both["withheld"], [
            "plan.manifest.asset_directories[0]", "plan.manifest.asset_directories[1]", "plan.manifest.cache_directories[0]",
            "plan.manifest.performance_commands[0].env.MODEL_DIR"])
        self.assertNotIn(str(outside), Path(both["bundle_path"]).read_text())
        # The rule stands for every other field: a path in a check's command is named and refused as before.
        self.manifest["checks"][0]["argv"][3] = "import core; print(core.value()) # see " + str(weights)
        told, = export_refusals(self.root, plan())
        self.assertIn("an absolute path, or a value shaped like one, in 1 field (plan.manifest.checks[0].argv[3]).", told)
        with self.assertRaisesRegex(ValueError, r"absolute path \(plan\.manifest\.checks\[0\]\.argv\[3\]\)"):
            export_verification_bundle(self.root, self.capture()["baseline_path"], self.base / "refused.json")

    def test_a_check_whose_runtime_roots_only_a_baseline_can_judge_is_not_named_before_one_exists(self):
        # A runtime root outside the repository is stated from the interpreter the baseline observed ({prefix}):
        # without a baseline nothing says whether it lies there, so nothing is said of it, while the export of
        # a baseline that does not hold it refuses.
        from nanolize.verification_bundle import _stated_manifest, export_refusals
        plan = plan_capabilities(self.root, self.manifest, 50)
        plan["manifest"]["checks"][0]["runtime"]["allowed_roots"] = [str(self.base / "elsewhere")]
        with self.assertRaisesRegex(ValueError, "runtime roots in the repository or the check environment"):
            _stated_manifest(plan, Path(plan["root"]))
        self.assertEqual(export_refusals(self.root, plan), [])

    def test_a_typographic_quotation_mark_is_a_quote_to_the_scan_of_a_bundle(self):
        # Review: what follows a typographic mark was scanned by no rule, so “/home/alice/x” and “C:\Users\alice”
        # could be stated in a command or a description that the same path in ASCII quotes stops.
        from nanolize.verification_bundle import _local
        for mark in "‘’‚‛“”„‟«»‹›「」『』＂＇":
            for value in ("/home/alice/x", "C:\\Users\\alice", "/project/alice/notes"):
                with self.subTest(mark=mark, value=value):
                    self.assertTrue(_local("--config=x " + mark + value + mark, self.root))
                    self.assertTrue(_local("Kept in " + mark + value + mark + ".", self.root, prose=True))
            # A product value of a description stays one, as in ASCII quotes.
            self.assertFalse(_local("The cookie path " + mark + "/app" + mark + " and GET /status are answered.", self.root, prose=True))
        self.manifest["capabilities"][0]["description"] = "Answers the route “/status” and the command “/sendMessage”"
        self.assertEqual(self.bundle()[1]["status"], "exported")
        self.manifest["capabilities"][0]["description"] = "Ported from “/project/alice/legacy/core”"
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(plan.manifest.capabilities\[0\].description\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "other.json")
        self.manifest["capabilities"][0]["description"] = "Preserve the output"
        self.manifest["checks"][0]["argv"] += ["--note", "see “/srv/private/notes”"]
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(plan.manifest.checks\[0\].argv\[5\]\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "other.json")

    def test_a_device_file_every_host_has_is_no_path_of_this_host(self):
        # bidict (N10): `pytest -c /dev/null` is how the project runs its benchmark without a pytest configuration.
        # The bundle was refused for it: "absolute path (plan.manifest.checks[0].argv[5]); use relative check inputs".
        self.manifest["checks"][0]["argv"] += ["-c", "/dev/null", "--log-file=/dev/stderr"]
        self.manifest["goal"] = "Preserve core output; what a caller discards goes to /dev/null"
        _, exported = self.bundle()
        self.assertEqual(exported["status"], "exported")
        stated = json.loads(Path(exported["bundle_path"]).read_text())
        self.assertEqual(stated["plan"]["manifest"]["checks"][0]["argv"][4:], ["-c", "/dev/null", "--log-file=/dev/stderr"])
        self.assertEqual(stated["baseline"]["checks"][0]["argv"][5], "/dev/null")
        result = self.verify(self.candidate(), exported)
        self.assertEqual(result["status"], "checks_passed", result["issues"])
        from nanolize.verification_bundle import _local
        for value in ("/dev/null", "-c /dev/null", "--out=/dev/stdout", "'/dev/zero'", "(/dev/stdin)", "/dev/null, then",
                      "cat /dev/zero /dev/null", "Errors go to /dev/stderr.", "read from \"/dev/stdin\":"):
            with self.subTest(value=value):
                self.assertFalse(_local(value, self.root))
                self.assertFalse(_local(value, self.root, prose=True))
        # Only these, by their whole name: what else is under /dev is a file, a disk or a directory of this host.
        for value in ("/dev/shm/job/x", "/dev/nullx", "/dev/null/x", "/dev/null.bak", "/dev/null-1", "/dev/sda1", "/dev/fd/3",
                      "/dev/tty", "/dev/urandom", "/dev/null /home/alice/x", "--out=/dev/shm/x", "C:/dev/null",
                      "/Dev/Null", "/dev/null\\x", "/dev/null./x", "/dev/stdout.1"):
            with self.subTest(value=value):
                self.assertTrue(_local(value, self.root))
        for value in ("Kept in /dev/shm/job/x.", "Read from /dev/fd/3.", "Output goes to /dev/null and /tmp/out.",
                      "The disk is /dev/disk/by-id/x.", "Saved as /dev/null/x."):
            with self.subTest(value=value):
                self.assertTrue(_local(value, self.root, prose=True))
        # A command that names anything else under /dev is refused as before, and the error says where.
        self.manifest["checks"][0]["argv"][5] = "/dev/shm/config"
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(plan.manifest.checks\[0\].argv\[5\]\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "other.json")

    def test_what_follows_a_device_file_is_scanned_like_any_other_text(self):
        # Review: the device's name could end before : , ; | > < + @ # & or a zero-width character, and what
        # followed was read by no rule, so a path of this host passed behind it (every one of these was refused
        # before the device files were accepted).
        from nanolize.verification_bundle import _local
        for value in ("--path=/dev/null:/home/alice/secret", "PATH=/dev/null:/lustre/fs1/project/bin", "/dev/null,/home/alice/x",
                      "/dev/null;/home/alice/x", "/dev/null|/home/alice/x", "/dev/null>/home/alice/out",
                      "/dev/stdin</home/alice/in", "/dev/null+/home/a", "/dev/null@/home/a", "/dev/null#/home/a",
                      "/dev/null&/home/alice", "/dev/null\u200b/home/alice", "/dev/stdout\u202e/home/a", "/dev/null)/home/alice/x",
                      "/dev/null]/home/alice/x", "/dev/null”/home/alice", "/dev/null'/home/alice", "/dev/null /home/alice/x",
                      "/dev/null. /home/alice/x", "/dev/null: /home/alice/x", "/dev/null:/x", "/dev/stdout:1", "/dev/null~",
                      "/dev/null*", "/dev/null?/home", "/dev/null=/home/alice", "/dev/null`/home/alice/x", "/dev/null)C:\\x"):
            with self.subTest(value=value):
                self.assertTrue(_local(value, self.root))
                self.assertTrue(_local("It writes " + value, self.root, prose=True))
        # The name still ends where a command or a sentence ends it.
        for value in ("/dev/null", "-c /dev/null", "--log-file=/dev/stderr", "(/dev/stdin)", "[/dev/null]", "'/dev/zero'",
                      "\"/dev/stdin\":", "“/dev/null”", "/dev/null, then", "/dev/null; then", "/dev/null: it is empty", "/dev/null.",
                      "(see /dev/null).", "cat /dev/zero /dev/null", "{'out': '/dev/null'}", "x=\"/dev/null\" y=\"/dev/zero\""):
            with self.subTest(value=value):
                self.assertFalse(_local(value, self.root))
                self.assertFalse(_local("It writes " + value, self.root, prose=True))
        self.assertFalse(_local("Discards its output to `/dev/null`.", self.root, prose=True))
        self.manifest["checks"][0]["argv"] += ["-c", "/dev/null:/srv/private/pytest.ini"]
        captured = self.capture()
        with self.assertRaisesRegex(ValueError, r"absolute path \(plan.manifest.checks\[0\].argv\[5\]\)"):
            export_verification_bundle(self.root, captured["baseline_path"], self.base / "bundle.json")

    def test_clean_installed_module_ci_entry_fails_for_wrong_output(self):
        _, exported = self.bundle()
        candidate = self.candidate()
        # Exercise the installed layout with an isolated interpreter: no checkout
        # sys.path, cwd or editable import may supply the harness implementation.
        site = self.base / "installed"
        site.mkdir()
        import nanolize
        shutil.copytree(Path(nanolize.__file__).parent, site / "nanolize", ignore=shutil.ignore_patterns("__pycache__"))
        code = "import sys; sys.path.insert(0, sys.argv.pop(1)); from nanolize.verification_bundle import main; raise SystemExit(main())"
        command = [sys.executable, "-I", "-c", code, str(site), "verify", str(candidate),
                   exported["bundle_path"], "--sha256", exported["bundle_sha256"],
                   "--python", sys.executable, "--allow-execution"]
        good = subprocess.run(command, cwd=self.base, capture_output=True, text=True, timeout=60)
        self.assertEqual(good.returncode, 0, good.stderr + good.stdout)
        (candidate / "core.py").write_text("def value():\n    return 42\n")
        bad = subprocess.run(command, cwd=self.base, capture_output=True, text=True, timeout=60)
        self.assertEqual(bad.returncode, 1, bad.stderr + bad.stdout)
        result = json.loads(bad.stdout)
        self.assertEqual(result["checks"][0]["current"]["exit_code"], 0)
        self.assertEqual(result["status"], "regressed")


if __name__ == "__main__":
    unittest.main()


DOCTESTED = ('def value():\n    """The number.\n\n    >>> value()\n    7\n    """\n    return 7\n')


@unittest.skipUnless(__import__("importlib.util").util.find_spec("pytest"), "needs pytest")
class BundledDocstringExamplesTests(unittest.TestCase):
    """The examples of the docstrings the original's doctest cases ran, through a bundle."""
    capture, bundle, candidate, verify = (VerificationBundleTests.capture, VerificationBundleTests.bundle,
                                          VerificationBundleTests.candidate, VerificationBundleTests.verify)

    def setUp(self):
        VerificationBundleTests.setUp(self)
        (self.root / "core.py").write_text(DOCTESTED)
        self.manifest["checks"].append({
            "name": "doctests", "capabilities": ["core"], "inputs": ["tests/oracle.txt"],
            "argv": [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--doctest-modules", "--pyargs", "core",
                     "--junitxml={junit_path}"],
            "runtime": {"python": True, "modules": ["core"]}})

    def doctests(self, result):
        item, = [check for check in result["checks"] if check["name"] == "doctests"]
        return item

    def test_a_candidate_that_rewrote_the_examples_does_not_pass_under_the_originals_case(self):
        _, exported = self.bundle()
        candidate = self.candidate()
        self.assertEqual(self.doctests(self.verify(candidate, exported))["status"], "passed")
        # Another number and examples that say so: the case of the same name passes on its own.
        (candidate / "core.py").write_text(DOCTESTED.replace("7", "8"))
        item = self.doctests(self.verify(candidate, exported))
        self.assertEqual((item["status"], item.get("reason")), ("regressed", "baseline_cases_not_executed"), item)
        self.assertEqual(item["current"]["docstring_examples_changed"], ["core::core.value"])
