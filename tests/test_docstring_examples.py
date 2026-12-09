# Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Cases a check discovers in the code under test: the doctests of production docstrings, and the
number of tests a runner without case reports says it ran."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from nanolize import docstring_examples, verification

CORE = '''"""Arithmetic.

>>> double(1)
2
"""


def double(value):
    """Twice the value.

    >>> double(2)
    4
    >>> double(-1)  # doctest: +ELLIPSIS
    -2
    """
    return value * 2


class Box:
    """A box without an example."""

    def get(self):
        """
        >>> Box().get()
        1
        """
        return 1
'''


class PinnedExamplesTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / "src/pkg").mkdir(parents=True)
        (self.root / "src/pkg/__init__.py").write_text('"""The package.\n\n>>> 1 + 1\n2\n"""\n')
        (self.root / "src/pkg/core.py").write_text(CORE)

    def test_a_doctest_case_is_found_in_the_file_its_report_names(self):
        cases = dict.fromkeys(("src.pkg.core::pkg.core", "src.pkg.core::pkg.core.double", "src.pkg.core::pkg.core.Box.get",
                               "src.pkg.__init__::pkg",
                               # No doctest of a docstring: a class without an example, an ordinary test, a name
                               # the file does not define, a file that is not there, and names that are no path.
                               "src.pkg.core::pkg.core.Box", "tests.test_core::test_double", "src.pkg.core::pkg.core.gone",
                               "src.pkg.other::pkg.other.f", "::pkg.core.double", "src/pkg/core.py::pkg.core.double"), "passed")
        found = docstring_examples.pinned(self.root, cases)
        self.assertEqual(sorted(found), ["src.pkg.__init__::pkg", "src.pkg.core::pkg.core", "src.pkg.core::pkg.core.Box.get",
                                         "src.pkg.core::pkg.core.double"])
        self.assertEqual(len(set(found.values())), 4)
        self.assertEqual(docstring_examples.pinned(self.root, None), {})

    def test_the_digest_is_of_the_examples_and_of_nothing_else(self):
        case = "src.pkg.core::pkg.core.double"
        before = docstring_examples.pinned(self.root, {case: "passed"})[case]
        path = self.root / "src/pkg/core.py"
        # Other prose, another indentation and another body: the same examples.
        path.write_text(CORE.replace("Twice the value.", "The value, two times.").replace("return value * 2", "return value + value")
                        .replace("    >>> double(2)\n    4\n    >>> double(-1)  # doctest: +ELLIPSIS\n    -2\n",
                                 "      >>> double(2)\n      4\n      >>> double(-1)  # doctest: +ELLIPSIS\n      -2\n"))
        self.assertEqual(docstring_examples.pinned(self.root, {case: "passed"})[case], before)
        # Another expected output, another call, a lost option or a lost example: other assertions.
        for old, new in (("    4\n", "    5\n"), ("double(2)", "double(3)"), ("  # doctest: +ELLIPSIS", ""),
                         ("    >>> double(-1)  # doctest: +ELLIPSIS\n    -2\n", "")):
            path.write_text(CORE.replace(old, new))
            self.assertNotEqual(docstring_examples.pinned(self.root, {case: "passed"})[case], before, (old, new))
        # An option only the runner knows (pytest's NUMBER) leaves the docstring readable.
        path.write_text(CORE.replace("+ELLIPSIS", "+NUMBER"))
        self.assertIn(case, docstring_examples.pinned(self.root, {case: "passed"}))

    def test_a_file_reached_through_a_link_is_not_read(self):
        outside = self.root / "elsewhere.py"
        outside.write_text(CORE)
        (self.root / "src/pkg/linked.py").symlink_to(outside)
        self.assertEqual(docstring_examples.pinned(self.root, {"src.pkg.linked::pkg.linked.double": "passed"}), {})

    def test_a_case_that_passed_over_other_examples_leaves_the_candidates_cases(self):
        cases = {"src.pkg.core::pkg.core.double": "passed", "src.pkg.core::pkg.core.Box.get": "passed",
                 "src.pkg.core::pkg.core": "failed", "tests.test_core::test_double": "passed"}
        recorded = docstring_examples.pinned(self.root, cases)
        result = docstring_examples.unchanged(self.root, {"case_status": dict(cases)}, recorded)
        self.assertEqual(result, {"case_status": cases})  # the original's own tree: nothing changes
        (self.root / "src/pkg/core.py").write_text(CORE.replace("    4\n", "    4.0\n").replace(">>> double(1)\n2", ">>> 1\n1"))
        result = docstring_examples.unchanged(self.root, {"case_status": dict(cases)}, recorded)
        # The passing case is gone; the failing one stays failed, changed examples or not.
        self.assertEqual(result["case_status"], {key: value for key, value in cases.items() if not key.endswith(".double")})
        self.assertEqual(result["docstring_examples_changed"], ["src.pkg.core::pkg.core.double"])
        self.assertEqual(result["cases"], {"passed": 2, "failed": 1, "errors": 0, "skipped": 0, "executed": 3})


class DiscoveredCasesTests(unittest.TestCase):
    """Through a baseline and a comparison, with the runners themselves."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "tree"
        (self.root / "pkg").mkdir(parents=True)
        (self.root / "pkg/__init__.py").write_text("")
        (self.root / "pkg/core.py").write_text(CORE)
        (self.root / "tests").mkdir()
        self.baseline = Path(temporary.name) / "baseline.json"
        unconfined = patch.dict(os.environ, {"NANOLIZE_CHECK_SANDBOX": "none"})  # the checks run as the account
        unconfined.start()
        self.addCleanup(unconfined.stop)

    def compared(self, check):
        verification.capture_baseline(self.root, [check], output=self.baseline, allow_execution=True)

        def verify(source):
            (self.root / "pkg/core.py").write_text(source)
            report = verification.verify_repository(self.root, self.baseline, allow_execution=True)
            item, = report["checks"]
            return item["status"], item.get("reason"), item["current"]
        return verify

    def test_a_baseline_keeps_the_docstrings_and_constants_the_original_reads_itself(self):
        # Before: nothing recorded that a program prints or parses a docstring of its own, and every author
        # was told to write docstrings in its own words. The check counts no test, so this is kept apart from
        # the list of docstrings a counting runner needs.
        (self.root / "pkg/cli.py").write_text(
            "from .core import double\n\nEXTRA = \"\\n  --more  One more option.\\n\"\n\n\n"
            "def main():\n    print(double.__doc__ + EXTRA)\n")
        check = {"name": "runs", "timeout": 120, "argv": [sys.executable, "-B", "-c", "pass"]}
        verification.capture_baseline(self.root, [check], output=self.baseline, allow_execution=True)
        recorded = verification._load_baseline(self.baseline)
        self.assertEqual(recorded["docstrings_read_at_run_time"],
                         {"objects": {"pkg/core.py::double": ["pkg/cli.py"]}, "constants": {"pkg/cli.py::EXTRA": ["pkg/cli.py"]},
                          # The digest of the constant's value: what the comparison with the original knows a copy by.
                          "constant_values": {"pkg/cli.py::EXTRA": docstring_examples.value_digest("\n  --more  One more option.\n")}})
        self.assertNotIn("docstring_examples_possible", recorded)
        self.assertNotIn("docstrings_read_at_run_time", recorded["results"][0])
        # The list is advice for authors: a reading that fails names nothing, loses no baseline and leaves the
        # kind of its error where the list would be, while the stop of a job's worker, which may be raised
        # anywhere, is no such failure.
        from nanolize import execution
        output = self.baseline.with_name("unread.json")
        with patch.object(docstring_examples, "read_at_run_time", side_effect=RuntimeError("a source no reading gets through")):
            verification.capture_baseline(self.root, [check], output=output, allow_execution=True)
        unread = verification._load_baseline(output)
        self.assertEqual(unread["docstrings_read_at_run_time"], {"unread": "RuntimeError"})  # the kind of error, no word of it
        from nanolize import source_reference
        self.assertEqual(source_reference.docstrings_read_at_run_time(None, ["pkg/core.py", "pkg/cli.py"], unread), ([], 0))
        with patch.object(docstring_examples, "read_at_run_time", side_effect=execution.JobStopped("stop")), \
                self.assertRaises(execution.JobStopped):
            verification.capture_baseline(self.root, [check], output=self.baseline.with_name("stopped.json"), allow_execution=True)
        # A tree whose code reads no docstring keeps no such list, and its baseline is read like one captured
        # before the list existed: nothing is named.
        (self.root / "pkg/cli.py").write_text("from .core import double\n\n\ndef main():\n    print(double(2))\n")
        output = self.baseline.with_name("plain.json")
        verification.capture_baseline(self.root, [check], output=output, allow_execution=True)
        self.assertNotIn("docstrings_read_at_run_time", verification._load_baseline(output))

    @unittest.skipUnless(importlib.util.find_spec("pytest"), "needs pytest")
    def test_a_doctest_of_production_code_must_run_the_originals_examples(self):
        (self.root / "tests/test_core.py").write_text("from pkg.core import double\n\ndef test_double():\n    assert double(3) == 6\n")
        verify = self.compared({"name": "doctests", "timeout": 120, "argv": [
            sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--doctest-modules", "pkg", "tests",
            "--junitxml={junit_path}"]})
        recorded = verification._load_baseline(self.baseline)["results"][0]
        self.assertEqual(sorted(recorded["docstring_examples"]),
                         ["pkg.core::pkg.core", "pkg.core::pkg.core.Box.get", "pkg.core::pkg.core.double"])
        self.assertEqual(recorded["cases"]["passed"], 4)
        # Another body and other prose around the same examples: the same check.
        status, reason, current = verify(CORE.replace("return value * 2", "return value + value").replace("Twice", "Two times"))
        self.assertEqual((status, reason), ("passed", None), current)
        self.assertNotIn("docstring_examples_changed", current)
        # Before: a candidate whose docstring asserted something else passed under the original's case name.
        status, reason, current = verify(CORE.replace("    >>> double(2)\n    4\n", "    >>> double(2) > 0\n    True\n"))
        self.assertEqual((status, reason), ("regressed", "baseline_cases_not_executed"), current)
        self.assertEqual(current["docstring_examples_changed"], ["pkg.core::pkg.core.double"])
        self.assertNotIn("pkg.core::pkg.core.double", current["case_status"])
        self.assertEqual(current["cases"]["passed"], 3)
        # A docstring that is gone takes its case with it, as before.
        status, reason, current = verify(CORE.replace('        """\n        >>> Box().get()\n        1\n        """\n', ""))
        self.assertEqual((status, reason), ("regressed", "baseline_cases_not_executed"), current)
        # The original's examples over a body that no longer satisfies them fail as any case does.
        status, reason, current = verify(CORE.replace("return value * 2", "return value * 3"))
        self.assertEqual(status, "regressed", current)
        self.assertEqual(current["case_status"]["pkg.core::pkg.core.double"], "failed")

    def test_a_runner_without_case_reports_must_run_as_many_tests_as_on_the_original(self):
        (self.root / "tests/test_core.py").write_text(
            "import doctest\nimport unittest\n\nimport pkg.core\n\n\n"
            "class Core(unittest.TestCase):\n    def test_double(self):\n        self.assertEqual(pkg.core.double(3), 6)\n\n\n"
            "def load_tests(loader, tests, pattern):\n    tests.addTests(doctest.DocTestSuite(pkg.core))\n    return tests\n")
        verify = self.compared({"name": "unit", "timeout": 120,
                                "argv": [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"]})
        recorded = verification._load_baseline(self.baseline)["results"][0]
        self.assertEqual(recorded["tests_ran"], 4)  # one test and the doctests of three docstrings
        status, reason, current = verify(CORE.replace("return value * 2", "return value + value"))
        self.assertEqual((status, reason, current["tests_ran"]), ("passed", None, 4))
        # Before: the docstrings gone, the run was shorter, exited with success and passed.
        bare = "def double(value):\n    return value * 2\n\n\nclass Box:\n    def get(self):\n        return 1\n"
        status, reason, current = verify(bare)
        self.assertEqual((current["status"], current["exit_code"], current["tests_ran"]), ("passed", 0, 1))
        self.assertEqual((status, reason), ("regressed", "baseline_cases_not_executed"))

    def test_a_runner_without_case_reports_keeps_which_docstrings_its_suites_count_as_tests(self):
        # The test file builds a suite of the module's doctests, so the baseline keeps, once, which of its
        # docstrings hold examples: a runner like this counts them among its tests, and an author is told of them.
        (self.root / "tests/test_core.py").write_text(
            "import doctest\nimport unittest\n\nimport pkg.core\n\n\n"
            "class Core(unittest.TestCase):\n    def test_double(self):\n        self.assertEqual(pkg.core.double(3), 6)\n\n\n"
            "def load_tests(loader, tests, pattern):\n    tests.addTests(doctest.DocTestSuite(pkg.core))\n    return tests\n")
        check = {"name": "unit", "timeout": 120, "argv": [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"]}
        verify = self.compared(check)
        recorded = verification._load_baseline(self.baseline)
        self.assertEqual(sorted(recorded["docstring_examples_possible"]),
                         ["pkg/core.py::", "pkg/core.py::Box.get", "pkg/core.py::double"])
        self.assertNotIn("docstring_examples_possible", recorded["results"][0])  # not in every result and report
        self.assertEqual(recorded["results"][0]["docstring_examples_files"], ["pkg/core.py"])
        self.assertEqual(docstring_examples.pinned_objects(recorded["results"], recorded["docstring_examples_possible"]),
                         {"pkg/core.py": ["", "Box.get", "double"]})
        # A candidate without the docstrings ran fewer tests, and nothing excuses that: every candidate is
        # held to them. Before: a job that lent its authors no original text excused one test for each.
        bare = "def double(value):\n    return value * 2\n\n\nclass Box:\n    def get(self):\n        return 1\n"
        status, reason, current = verify(bare)
        self.assertEqual((status, reason, current["tests_ran"]), ("regressed", "baseline_cases_not_executed", 1))
        self.assertNotIn("docstring_examples_unverified", current)

    def test_a_runner_that_builds_no_suite_of_doctests_keeps_no_list_of_docstrings(self):
        (self.root / "tests/test_core.py").write_text(
            "import unittest\n\nimport pkg.core\n\n\nclass Core(unittest.TestCase):\n    pass\n\n\n"
            "for number in range(pkg.core.CASES):\n"
            "    setattr(Core, 'test_%d' % number, lambda self, number=number: self.assertEqual(pkg.core.double(number), 2 * number))\n")
        check = {"name": "unit", "timeout": 120, "argv": [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"]}
        (self.root / "pkg/core.py").write_text(CORE + "\nCASES = 5\n")
        output = self.baseline.with_name("table.json")
        verification.capture_baseline(self.root, [check], output=output, allow_execution=True)
        recorded = verification._load_baseline(output)
        self.assertEqual(recorded["results"][0]["tests_ran"], 5)
        self.assertNotIn("docstring_examples_possible", recorded)  # no file builds a DocTestSuite
        declared = verification._checks([check])
        bare = "CASES = 3\n\n\ndef double(value):\n    return value * 2\n"  # no docstring, and a shorter table
        (self.root / "pkg/core.py").write_text(bare)
        current, = verification._run_checks(self.root, verification.as_candidate(declared, recorded["results"]),
                                            recorded["verification_inputs"])
        self.assertEqual((current["tests_ran"], "docstring_examples_unverified" in current), (3, False))
        self.assertEqual(verification.compare_result(declared[0], recorded["results"][0], current),
                         ("regressed", "baseline_cases_not_executed"))

    def test_the_modules_a_doctest_suite_is_built_for_are_read_from_the_call(self):
        (self.root / "pkg/extra.py").write_text('def other():\n    """\n    >>> other()\n    """\n')
        files = {"tests/test_a.py": "import doctest\nimport pkg.core\n\ndef load_tests(loader, tests, pattern):\n"
                                    "    tests.addTests(doctest.DocTestSuite(pkg.core))\n    return tests\n",
                 "tests/test_b.py": "from doctest import DocTestSuite\nfrom pkg import extra as more\nsuite = DocTestSuite(more)\n",
                 "tests/test_c.py": "import doctest\nsuite = doctest.DocTestSuite('pkg.named')\n",
                 "pkg/own.py": "import doctest\n\ndef load_tests(loader, tests, pattern):\n"
                               "    tests.addTests(doctest.DocTestSuite())\n    return tests\n"}
        found = {}
        for name, source in files.items():
            (self.root / name).write_text(source)
            found[name] = docstring_examples.suites(self.root)
            (self.root / name).unlink()
        self.assertEqual(found["tests/test_a.py"], ({"pkg.core"}, False))
        self.assertEqual(found["tests/test_b.py"], ({"pkg.extra"}, False))
        self.assertEqual(found["tests/test_c.py"], ({"pkg.named"}, False))
        self.assertEqual(found["pkg/own.py"], ({"pkg.own", "own"}, False))  # the calling module itself
        self.assertEqual(docstring_examples.suites(self.root), (set(), False))
        self.assertEqual(docstring_examples.possible(self.root), {})
        # Only the docstrings of the modules a suite is built for; of every production file when a call cannot be read.
        (self.root / "tests/test_a.py").write_text(files["tests/test_a.py"])
        self.assertEqual({key.partition("::")[0] for key in docstring_examples.possible(self.root)}, {"pkg/core.py"})
        (self.root / "tests/test_d.py").write_text(
            "import doctest\nimport importlib\nsuites = [doctest.DocTestSuite(importlib.import_module(name)) for name in ('pkg.core',)]\n")
        self.assertEqual(docstring_examples.suites(self.root), ({"pkg.core"}, True))
        self.assertEqual({key.partition("::")[0] for key in docstring_examples.possible(self.root)}, {"pkg/core.py", "pkg/extra.py"})

    def test_the_number_of_tests_is_read_from_the_runners_own_summary(self):
        ran = verification._tests_ran
        self.assertEqual(ran({"stderr": "....\n" + "-" * 70 + "\nRan 4 tests in 0.002s\n\nOK\n"}), 4)
        self.assertEqual(ran({"stderr": "Ran 1 test in 12.5s\n", "stdout": "Ran 30 tests in 1s\n"}), 31)  # two suites of one command
        self.assertIsNone(ran({"stderr": "collected 4 items\n4 passed in 0.1s\n"}))
        self.assertIsNone(ran({"stdout": "it Ran 4 tests in 0.1s, they say\n"}))
        self.assertIsNone(ran({"stderr": "Ran 4 tests in 0.002s\n", "output_truncated": True}))
        check = {"name": "c", "compare": "exit"}
        passed = {"status": "passed", "exit_code": 0}
        for before, after, expected in ((4, 4, ("passed", None)), (4, 5, ("passed", None)), (None, 3, ("passed", None)),
                                        (0, None, ("passed", None)), (4, 3, ("regressed", "baseline_cases_not_executed")),
                                        # Before: passed. The original counted its tests and this run printed no count.
                                        (4, None, ("regressed", "baseline_cases_not_executed"))):
            self.assertEqual(verification.compare_result(check, {**passed, "tests_ran": before}, {**passed, "tests_ran": after}),
                             expected, (before, after))
        # Output that was cut holds no summary to read, so nothing is concluded from its absence.
        self.assertEqual(verification.compare_result(check, {**passed, "tests_ran": 4}, {**passed, "output_truncated": True}),
                         ("passed", None))

    def test_a_run_that_ends_with_success_before_its_runner_counts_is_not_the_originals_run(self):
        (self.root / "tests/__init__.py").write_text("")
        (self.root / "tests/test_core.py").write_text(
            "import unittest\n\nimport pkg.core\n\n\n"
            "class Core(unittest.TestCase):\n    def test_double(self):\n        self.assertEqual(pkg.core.double(3), 6)\n")
        verify = self.compared({"name": "unit", "timeout": 120, "argv": [sys.executable, "-B", "-m", "unittest", "tests.test_core"]})
        self.assertEqual(verification._load_baseline(self.baseline)["results"][0]["tests_ran"], 1)
        # Wrong code that leaves the interpreter with success when it is imported: unittest prints no "Ran".
        status, reason, current = verify("import sys\n\n\ndef double(value):\n    return value * 3\n\n\nsys.exit(0)\n")
        self.assertEqual((current["status"], current["exit_code"], current.get("tests_ran")), ("passed", 0, None))
        self.assertEqual((status, reason), ("regressed", "baseline_cases_not_executed"))

    def test_the_author_is_told_which_of_its_objects_and_how_many_tests_never_a_test_name(self):
        from nanolize.repair_policy import classify_verification_failures
        plan = {"selection": {"kept": ["core"]}, "inventory": {"pkg/core.py": 10},
                "capabilities": [{"id": "core", "files": ["pkg/core.py"]}],
                "manifest": {"checks": [{"name": "c", "capabilities": ["core"]}]}}
        cases = {"pkg.core::pkg.core.double": "passed", "pkg.core::pkg.core.Box.get": "passed",
                 "tests.test_core::tests.test_core.helper": "passed", "tests.test_core::test_double": "passed"}
        before = {"status": "passed", "exit_code": 0, "case_status": cases,
                  "docstring_examples": {case: "digest" for case in cases if "::test_" not in case}}
        after = {"status": "passed", "exit_code": 0, "case_status": {"pkg.core::pkg.core.Box.get": "passed"}}

        def failed(previous, current):
            report = {"checks": [{"name": "c", "scope": "retained", "status": "regressed",
                                  "reason": "baseline_cases_not_executed", "baseline": previous, "current": current}]}
            item, = classify_verification_failures(plan, report)["failed_checks"]
            return item

        item = failed(before, after)
        self.assertEqual(item["failure_kind"], "baseline_cases_not_executed")
        self.assertEqual(item["docstring_examples"], ["pkg.core.double"])  # not the doctest of the test file
        self.assertNotIn("cases_run", item)
        self.assertNotIn("test_core", str(item))
        item = failed({"status": "passed", "exit_code": 0, "tests_ran": 935}, {"status": "passed", "exit_code": 0, "tests_ran": 771})
        self.assertEqual(item["cases_run"], {"original": 935, "candidate": 771})
        self.assertNotIn("docstring_examples", item)

    def test_a_repair_is_told_to_copy_the_examples_from_the_file_it_is_lent(self):
        # The examples are text of the original, which the author's policy lets a docstring carry over
        # as one of its two exceptions. Every call is lent the file that holds them. Before: under a setting
        # that lent no file the repair was told not to invent them, and its code was not held to them.
        from nanolize import rewrite
        from nanolize.code_size import TOKENIZER
        plan = {"selection": {"kept": ["core"]}, "inventory": {"pkg/core.py": 10},
                "capabilities": [{"id": "core", "files": ["pkg/core.py"], "depends_on": []}],
                "size_measurement": {"inventory": {"pkg/core.py": 10}},
                "manifest": {"checks": [{"name": "c", "capabilities": ["core"]}]}, "baseline": {"total_tokens": 1000},
                "source_budget": {"metric": "tokens", "baseline_tokens": 1000, "target_tokens": 500, "target_percent": 50,
                                  "tokenizer": TOKENIZER, "estimate_only": True}}
        cases = {"pkg.core::pkg.core.double": "passed", "tests.test_core::test_double": "passed"}
        report = {"checks": [{"name": "c", "scope": "retained", "status": "regressed", "reason": "baseline_cases_not_executed",
                              "baseline": {"status": "passed", "exit_code": 0, "case_status": cases,
                                           "docstring_examples": {"pkg.core::pkg.core.double": "digest"}},
                              "current": {"status": "passed", "exit_code": 0,
                                          "case_status": {"tests.test_core::test_double": "passed"}}}]}
        for options in ({}, {"assertions": True}):
            told = rewrite.safe_feedback(plan, report, 0, False, {}, **options)
            self.assertEqual(told["failed_obligations"][0]["docstring_examples"], ["pkg.core.double"])
            self.assertIn(rewrite.DOCSTRING_EXAMPLES, told["limitations"])
        self.assertFalse(hasattr(rewrite, "DOCSTRING_EXAMPLES_WITHHELD"))
        # The words the author's policy uses for the same exception.
        for phrase in ("docstring_examples", "each call and the output it expects",
                       "text of the original that a docstring carries over unchanged", "in your own words",
                       "from the original file you are lent"):
            self.assertIn(phrase, rewrite.DOCSTRING_EXAMPLES)
        # A check that only ran fewer tests says the counts and nothing of docstrings.
        report["checks"][0].update(baseline={"status": "passed", "exit_code": 0, "tests_ran": 9},
                                   current={"status": "passed", "exit_code": 0, "tests_ran": 7})
        counted = rewrite.safe_feedback(plan, report, 0, False, {})
        self.assertIn(rewrite.CASES_RUN, counted["limitations"])
        self.assertNotIn(rewrite.DOCSTRING_EXAMPLES, counted["limitations"])

    def test_a_repair_is_lent_the_file_that_holds_the_docstring_whatever_the_check_and_the_request_name(self):
        # A doctest check of the whole package declares no capability, and one declared for another
        # capability names that one: the repair is told to copy examples from a file that neither names.
        from nanolize import rewrite, source_reference
        from nanolize.code_size import TOKENIZER
        plan = {"selection": {"kept": ["app", "core", "extra"]}, "inventory": {"pkg/core.py": 10, "pkg/extra.py": 10, "pkg/old.py": 5},
                "size_measurement": {"inventory": {"pkg/core.py": 10, "pkg/extra.py": 10, "pkg/old.py": 5}},
                "capabilities": [{"id": "app", "files": [], "depends_on": []}, {"id": "core", "files": ["pkg/core.py"], "depends_on": []},
                                 {"id": "extra", "files": ["pkg/extra.py"], "depends_on": []},
                                 {"id": "retired", "files": ["pkg/old.py"], "depends_on": []}],
                "manifest": {"checks": [{"name": "whole", "capabilities": []}, {"name": "core", "capabilities": ["core"]}],
                             "capabilities": [{"id": "app"}, {"id": "core"}, {"id": "extra"}, {"id": "retired"}]},
                "baseline": {"total_tokens": 1000},
                "source_budget": {"metric": "tokens", "baseline_tokens": 1000, "target_tokens": 500, "target_percent": 50,
                                  "tokenizer": TOKENIZER, "estimate_only": True}}
        cases = {"pkg.extra::pkg.extra.export": "passed", "pkg.old::pkg.old.gone": "passed", "tests.test_x::test_x": "passed"}
        pinned = {"pkg.extra::pkg.extra.export": "digest", "pkg.old::pkg.old.gone": "digest"}

        def feedback(check):
            report = {"checks": [{"name": check, "scope": "retained", "status": "regressed", "reason": "baseline_cases_not_executed",
                                  "baseline": {"status": "passed", "exit_code": 0, "case_status": cases, "docstring_examples": pinned},
                                  "current": {"status": "passed", "exit_code": 0, "case_status": {"tests.test_x::test_x": "passed"}}}]}
            return rewrite.safe_feedback(plan, report, 0, False, {}, assertions=True)

        with tempfile.TemporaryDirectory() as directory:
            control = Path(directory) / ".nanolize-rewrite"
            control.mkdir()
            for check, named, lent in (("whole", [], None), ("whole", ["core"], ["core", "extra"]), ("core", ["core"], ["core", "extra"])):
                told = feedback(check)
                failed, = told["failed_obligations"]
                self.assertEqual((failed["docstring_examples"], failed["docstring_capabilities"]), (["pkg.extra.export"], ["extra"]), check)
                self.assertNotIn("source_reference", told)  # the files are lent where the author starts, by no feedback
                # What that call is lent (source_reference.asked): its request's capabilities and the owner of
                # the docstring beside them, or the whole selection with that owner's file first.
                (control / "feedback.json").write_text(json.dumps({**told, "controller_request": {"capabilities": named}}))
                asked = source_reference.asked(directory)
                self.assertEqual((asked["capabilities"], asked["first"]),
                                 (lent, ["extra"] if check == "whole" else ["core", "extra"]), (check, named))
                files = source_reference.describe(plan, asked["capabilities"], first=asked["first"],
                                                  sealed={"protected_files": [], "frozen_test_modules": []})["files"]
                self.assertEqual(files[0] if check == "whole" else files, "pkg/extra.py" if check == "whole" else
                                 ["pkg/core.py", "pkg/extra.py"], (check, named))
                self.assertIn(rewrite.DOCSTRING_EXAMPLES, told["limitations"])
                # An object whose file belongs to no selected capability is lent nothing, and the feedback says so.
                self.assertEqual(failed["docstring_examples_unlendable"], ["pkg.old.gone"])
                self.assertNotIn("pkg/old.py", files)
                self.assertIn(rewrite.DOCSTRING_EXAMPLES_UNLENDABLE, told["limitations"])

    def test_the_objects_whose_docstring_a_check_runs_are_named_for_the_files_a_call_is_lent(self):
        # Before: an author learnt of them when a check had failed for them, so every first candidate of
        # such a project failed those cases once.
        results = [{"name": "doctests", "docstring_examples": {"src.pkg.core::pkg.core.double": "1", "src.pkg.core::pkg.core": "2",
                                                               "src.pkg.core::pkg.core.Box.get": "3", "pkg.__init__::pkg": "4",
                                                               "tests.test_core::test_double": "no doctest name"}},
                   {"name": "unit", "docstring_examples_files": ["pkg/extra.py"]}, {"name": "other"}, "not a result"]
        possible = {"pkg/extra.py::other": "5", "pkg/extra.py::": "6", "pkg/unused.py::skipped": "7"}
        self.assertEqual(docstring_examples.pinned_objects(results, possible),
                         {"src/pkg/core.py": ["", "Box.get", "double"], "pkg/__init__.py": [""], "pkg/extra.py": ["", "other"]})
        self.assertEqual(docstring_examples.pinned_objects(None), {})
        from nanolize import source_reference, verification as checks
        with tempfile.TemporaryDirectory() as directory:
            job = Path(directory)
            (job / "baseline-result.json").write_text(json.dumps({"original_baseline_path": str(job / "original.json")}))
            with patch.object(checks, "_load_baseline", return_value={"results": results, "docstring_examples_possible": possible}):
                listed = source_reference.docstring_examples(job, ["src/pkg/core.py", "pkg/extra.py", "pkg/other.py"])
                with patch.object(source_reference, "MAX_DOCSTRINGS", 2):
                    few = source_reference.docstring_examples(job, ["src/pkg/core.py", "pkg/extra.py"])
            self.assertEqual(listed, ([{"file": "pkg/extra.py", "objects": ["(module)", "other"]},
                                       {"file": "src/pkg/core.py", "objects": ["(module)", "Box.get", "double"]}], 0))
            self.assertEqual(few, ([{"file": "pkg/extra.py", "objects": ["(module)", "other"]}], 3))
            self.assertEqual(source_reference.docstring_examples(job / "missing", ["src/pkg/core.py"]), ([], 0))

    def test_a_job_says_at_freeze_how_many_cases_are_doctests_of_production_docstrings(self):
        from types import SimpleNamespace
        from nanolize import execution
        from nanolize.job_tools import freeze
        results = [{"name": "a", "docstring_examples": {"p::p.f": "1", "p::p.g": "2"}}, {"name": "b", "docstring_examples": {}},
                   {"name": "c"}, {"name": "d", "docstring_examples": {"q::q.h": "3"}}]
        said, ctx = [], SimpleNamespace(job_dir=Path("/unused"), config={})
        with patch.object(execution.checks_api, "_load_baseline", return_value={"results": results}), \
                patch.object(execution, "_event", lambda job, phase, message, **more: said.append((message, more))):
            freeze._say_pinned_docstrings(ctx, {"original_baseline_path": "/unused/baseline.json"})
        (told, codes), = said
        self.assertEqual(codes, {"event_codes": ["docstring_examples_pinned"]})
        self.assertTrue(told.startswith("3 cases of 2 retained checks are doctests of production docstrings."))
        # Before: one sentence for a job that lends a repair the file, another for a job that lends none
        # and does not hold its candidates to these cases.
        self.assertIn("Every author call is lent the files that hold them and is told which objects they are", told)
        self.assertNotIn("not held", told)
        # A baseline without such cases, or one that cannot be read, says nothing.
        said.clear()
        with patch.object(execution.checks_api, "_load_baseline", return_value={"results": results[1:3]}), \
                patch.object(execution, "_event", lambda *args, **more: said.append(args)):
            freeze._say_pinned_docstrings(ctx, {"original_baseline_path": "/unused/baseline.json"})
            freeze._say_pinned_docstrings(ctx, {})
        self.assertEqual(said, [])


STD = '''class meter:
    """Decorate an iterable.

    Parameters
    ----------
    total  : int, optional
        The number of expected iterations.
    """

    def update(self):
        """Advance by one."""

    def close(self):
        return None


def trange():
    """A shortcut."""
'''


class ReadAtRunTimeTests(unittest.TestCase):
    """The docstrings a project's own code reads when it runs, found in its source alone."""

    def read(self, files):
        """The scan's result for a tree of ``files`` ({path: text}), each file of the kind its path gives it."""
        from nanolize.repository import classify
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        for name, text in files.items():
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_text(text)
        return docstring_examples.read_at_run_time(root, {name: {"kind": classify(name)} for name in files})

    def objects(self, reader, **more):
        """The objects found for a package of STD and one file ``pkg/app.py`` that reads."""
        found = self.read({"pkg/__init__.py": "from .std import meter\n", "pkg/std.py": STD, "pkg/app.py": reader, **more})
        return found.get("objects", {}), found.get("constants", {})

    def test_a_command_line_that_parses_a_class_docstring_names_it_with_the_constant_it_joins_to_it(self):
        # The shape of the project this is for: the command line builds its options and its help from a class's
        # docstring and a constant, scripts beside the package print the same docstring, and a program prints
        # its own. Before: none of it was known, and the help text of every first candidate differed.
        found = self.read({
            "pkg/__init__.py": "from .std import meter, trange\n", "pkg/std.py": STD,
            "pkg/cli.py": "import sys\nfrom textwrap import indent\n\nfrom .std import meter\n\n"
                          "CLI_EXTRA_DOC = \"\"\"\n    Extra CLI Options\n    -----------------\n\"\"\"\n\n\n"
                          "def main():\n    d = (meter.__doc__ if sys.version_info < (3, 13)\n"
                          "         else indent(meter.__doc__, '    ')) + CLI_EXTRA_DOC\n    print(d)\n",
            ".meta/mkdocs.py": "import pkg\n\nprint(pkg.meter.__doc__)\n"
                               "for name in ('update',):\n    print(getattr(pkg.meter, name).__doc__)\n",
            "examples/tool.py": "\"\"\"Usage: tool [options]\"\"\"\nimport sys\n\nif __name__ == '__main__':\n    print(__doc__)\n",
            "tests/test_cli.py": "from pkg.std import trange\n\n\ndef test_documented():\n    assert trange.__doc__\n"})
        self.assertEqual(found, {
            "objects": {"examples/tool.py::": ["examples/tool.py"], "pkg/std.py::meter": [".meta/mkdocs.py", "pkg/cli.py"]},
            "constants": {"pkg/cli.py::CLI_EXTRA_DOC": ["pkg/cli.py"]},
            "constant_values": {"pkg/cli.py::CLI_EXTRA_DOC": docstring_examples.value_digest(
                "\n    Extra CLI Options\n    -----------------\n")}})
        # Not there: the members a script reads by a computed name, and what only a test reads.

    def test_every_way_of_naming_the_object_leads_to_the_file_that_defines_it(self):
        for reader, expected in (
                ("from pkg.std import meter\nprint(meter.__doc__)\n", "pkg/std.py::meter"),
                ("from .std import trange as short\nprint(short.__doc__)\n", "pkg/std.py::trange"),
                ("import pkg.std as std\nprint(std.meter.update.__doc__)\n", "pkg/std.py::meter.update"),
                # A command line that imports late: the function's own import says what the name is.
                ("def main():\n    from .std import meter\n    print(meter.__doc__)\n", "pkg/std.py::meter"),
                ("def main():\n    import pkg.std as std\n\n    def show():\n        print(std.trange.__doc__)\n    show()\n",
                 "pkg/std.py::trange"),
                ("class App:\n    from .std import trange\n\n    def run(self):\n        from .std import meter\n"
                 "        return meter.__doc__\n", "pkg/std.py::meter"),
                # A class or function that the file defines once, also under a condition.
                ("import sys\nif sys.argv:\n    def usage():\n        \"\"\"Usage.\"\"\"\nprint(usage.__doc__)\n", "pkg/app.py::usage"),
                # A name the package only hands on is followed to the module that defines it.
                ("import pkg\nprint(pkg.meter.__doc__)\n", "pkg/std.py::meter"),
                ("from pkg import meter as m\nprint(m.__doc__)\n", "pkg/std.py::meter"),
                ("from pkg.std import meter\nprint(getattr(meter, '__doc__'))\n", "pkg/std.py::meter"),
                ("from pkg.std import meter\nprint(getattr(meter, '__doc__', None) or '')\n", "pkg/std.py::meter"),
                # A module's own docstring, read from outside and from inside it.
                ("from . import texts\nprint(texts.__doc__)\n", "pkg/texts.py::"),
                ("\"\"\"Usage: app.\"\"\"\n\n\ndef usage():\n    return __doc__.strip()\n", "pkg/app.py::"),
                # A class or function of the reading file itself.
                ("def main():\n    \"\"\"Run it.\"\"\"\n    print(main.__doc__)\n", "pkg/app.py::main"),
                ("class Tool:\n    \"\"\"A tool.\"\"\"\n\n    def run(self):\n        \"\"\"Go.\"\"\"\n\n\n"
                 "print(Tool.run.__doc__)\n", "pkg/app.py::Tool.run")):
            with self.subTest(reader=reader):
                objects, constants = self.objects(reader, **{"pkg/texts.py": "\"\"\"The texts.\"\"\"\n"})
                self.assertEqual((objects, constants), ({expected: ["pkg/app.py"]}, {}))

    def test_a_string_constant_in_the_expression_that_joins_it_to_the_docstring_is_named(self):
        for reader, expected in (
                ("from .std import meter\nEXTRA = 'more'\nprint(meter.__doc__ + EXTRA)\n", {"pkg/app.py::EXTRA"}),
                ("from .std import meter\nEXTRA: str = 'more'\nprint(f'{meter.__doc__}{EXTRA}')\n", {"pkg/app.py::EXTRA"}),
                ("from .std import meter\nHEAD = 'usage'\nEXTRA = 'more'\nprint('%s%s%s' % (HEAD, meter.__doc__, EXTRA))\n",
                 {"pkg/app.py::HEAD", "pkg/app.py::EXTRA"}),
                ("from .std import meter\nEXTRA = 'more'\nprint('\\n'.join([meter.__doc__, EXTRA]))\n", {"pkg/app.py::EXTRA"}),
                ("from .std import meter\nEXTRA = 'more'\nprint('{}{}'.format(meter.__doc__.strip(), EXTRA))\n",
                 {"pkg/app.py::EXTRA"}),
                # One that another module of the project holds.
                ("from .std import meter\nfrom .texts import EXTRA\nprint(meter.__doc__ + EXTRA)\n", {"pkg/texts.py::EXTRA"}),
                ("from .std import meter\nfrom . import texts\nprint(meter.__doc__ + texts.EXTRA)\n", {"pkg/texts.py::EXTRA"}),
                # None: a name bound twice, a value that is no literal, another statement, a function's own name.
                ("from .std import meter\nEXTRA = 'a'\nEXTRA = 'b'\nprint(meter.__doc__ + EXTRA)\n", set()),
                ("from .std import meter\nEXTRA = 'a'.upper()\nprint(meter.__doc__ + EXTRA)\n", set()),
                ("from .std import meter\nEXTRA = 'a'\n\n\ndef EXTRA():\n    pass\n\n\nprint(meter.__doc__ + EXTRA)\n", set()),
                # A name that its module both assigns and imports is not known to be either.
                ("from .std import meter\nfrom .rebound import EXTRA\nprint(meter.__doc__ + EXTRA)\n", set()),
                ("from .std import meter\nEXTRA = 'more'\ntext = meter.__doc__\nprint(text + EXTRA)\n", set()),
                ("from .std import meter\nEXTRA = 'more'\n\n\ndef show(EXTRA):\n    print(meter.__doc__ + EXTRA)\n", set())):
            with self.subTest(reader=reader):
                objects, constants = self.objects(reader, **{
                    "pkg/texts.py": "EXTRA = 'more'\n",
                    "pkg/rebound.py": "EXTRA = 'other'\nfrom .texts import EXTRA\n"})
                self.assertEqual((set(objects), set(constants)), ({"pkg/std.py::meter"}, expected))
        # A constant is named only with the docstring it is joined to: none for a read that names nothing.
        self.assertEqual(self.objects("import os\nEXTRA = 'more'\nprint(os.path.join.__doc__ + EXTRA)\n"), ({}, {}))

    def test_what_a_reading_of_the_source_cannot_follow_names_nothing(self):
        # These stay as they were before the scan existed: no docstring is named, and none is wrongly named.
        for reader in (
                "from .std import meter\nfor name in ('update',):\n    print(getattr(meter, name).__doc__)\n",  # a computed name
                "import inspect\nfrom .std import meter\nprint(inspect.getdoc(meter))\n",
                "from .std import meter\nhelp(meter)\n",
                "from .std import meter\n\n\ndef show(meter):\n    print(meter.__doc__)\n",  # the parameter, not the import
                "class Tool:\n    \"\"\"A tool.\"\"\"\n\n    def usage(self):\n        return self.__doc__\n",
                "from .std import meter\n\n\nclass Child(meter):\n    pass\n\n\nprint(Child.update.__doc__)\n",  # inherited
                "\"\"\"The module.\"\"\"\n\n\nclass Tool:\n    text = __doc__\n",  # a class body
                "__doc__ = 'Usage: app.'\nprint(__doc__)\n",  # assigned, not written as a docstring
                "from .std import meter\nprint(meter.close.__doc__)\n",  # the source writes no docstring there
                "import click\n\n\n@click.command()\ndef main():\n    \"\"\"The help a library prints.\"\"\"\n",
                "import os\nprint(os.path.join.__doc__)\n"):  # no object of the project
            with self.subTest(reader=reader):
                self.assertEqual(self.objects(reader), ({}, {}))

    def test_a_name_is_followed_only_where_imports_or_one_definition_bind_it_in_its_scope(self):
        # Each of these reads the docstring of something else than the module's object of that name, or of
        # something no reading can tell: nothing is named, where a first version named the module's object.
        for reader in (
                "import pkg.std\nstd = pkg.std\n\n\ndef show(std):\n    print(std.__doc__)\n",  # another name for it, then a parameter
                "import pkg\nm = pkg.meter\nshow = lambda m: m.__doc__\n",
                "import pkg\np = pkg\nprint(p.std.meter.__doc__)\n",  # another name given by an assignment: not followed
                "def main(meter):\n    from .std import meter\n    print(meter.__doc__)\n",  # a parameter and an import
                "def main():\n    from .std import meter\n    meter = None\n    print(meter.__doc__)\n",
                "def usage():\n    \"\"\"A.\"\"\"\n\n\nusage = print\nprint(usage.__doc__)\n",  # a definition, then an assignment
                "from .std import meter\n\n\ndef show():\n    meter = object()\n    print(meter.__doc__)\n",  # a local
                "from .std import meter\nprint([meter.__doc__ for meter in ()])\n",  # a comprehension's variable
                "class Config:\n    \"\"\"Mine.\"\"\"\n\n\ndef main():\n    from other import Config\n    print(Config.__doc__)\n",
                "def usage():\n    \"\"\"Top.\"\"\"\n\n\ndef main():\n    def usage():\n        pass\n    print(usage.__doc__)\n",
                "def open():\n    \"\"\"Mine.\"\"\"\n\n\nclass Archive:\n    def open(self):\n        pass\n    shown = open.__doc__.strip()\n",
                "def cmd():\n    \"\"\"One.\"\"\"\n\n\nfor cmd in ():\n    print(cmd.__doc__)\n",  # bound again by a loop
                "def main():\n    \"\"\"Run.\"\"\"\n\n\nmain = object()\nprint(main.__doc__)\n",
                "from .std import meter\nmeter = None\nprint(meter.__doc__)\n"):  # an import, then an assignment
            with self.subTest(reader=reader):
                self.assertEqual(self.objects(reader), ({}, {}))
        # A name that can be more than one object names each of them: an author who copies one docstring too
        # many loses a few tokens, one who rewords the printed one fails a check. Before: nothing was named.
        for reader, expected in (
                ("from .std import meter\n\n\nclass meter(meter):\n    \"\"\"The help.\"\"\"\n\n\nprint(meter.__doc__)\n",
                 {"pkg/app.py::meter", "pkg/std.py::meter"}),
                ("import sys\nif sys.argv:\n    from .std import meter\nelse:\n    def meter():\n        \"\"\"The plain one.\"\"\"\n"
                 "print(meter.__doc__)\n", {"pkg/app.py::meter", "pkg/std.py::meter"}),
                ("import sys\nif sys.argv:\n    def usage():\n        \"\"\"A.\"\"\"\nelse:\n    def usage():\n        \"\"\"B.\"\"\"\n"
                 "print(usage.__doc__)\n", {"pkg/app.py::usage"})):
            with self.subTest(reader=reader):
                self.assertEqual(set(self.objects(reader)[0]), expected)
        # A name that several imports bind names each of them: which one a run takes, no reading says.
        self.assertEqual(self.objects("try:\n    from .std import meter\nexcept ImportError:\n    from .std import trange as meter\n"
                                      "print(meter.__doc__)\n")[0],
                         {"pkg/std.py::meter": ["pkg/app.py"], "pkg/std.py::trange": ["pkg/app.py"]})
        # An import inside one function says nothing of the name elsewhere in the file. Before: one table of
        # every import of the file, where the last one won, so the read at the module's top named the
        # function's object.
        elsewhere = ("from .std import meter\n\n\ndef other():\n    from .std import trange as meter\n    return meter\n\n\n"
                     "def main():\n    print(meter.__doc__)\n")
        self.assertEqual(self.objects(elsewhere)[0], {"pkg/std.py::meter": ["pkg/app.py"]})
        inside = ("from .std import meter\n\n\ndef other():\n    from .std import trange as meter\n    print(meter.__doc__)\n")
        self.assertEqual(self.objects(inside)[0], {"pkg/std.py::trange": ["pkg/app.py"]})
        # A package and its modules imported by their names are one binding of the package's name.
        self.assertEqual(self.objects("import pkg\nimport pkg.std\nprint(pkg.std.meter.__doc__)\n")[0],
                         {"pkg/std.py::meter": ["pkg/app.py"]})

    def test_a_name_a_package_hands_on_is_read_before_its_module_of_that_name(self):
        # Python reads ``pkg.main`` as what the package binds there. Before: the longest start of the name that
        # is a module won, and the module's own docstring was named, which nobody prints.
        files = {"pkg/__init__.py": "from .main import main\nfrom . import tools\n",
                 "pkg/main.py": "\"\"\"The module.\"\"\"\n\n\ndef main():\n    \"\"\"Usage: main.\"\"\"\n",
                 "pkg/tools.py": "\"\"\"The tools.\"\"\"\n",
                 "pkg/__main__.py": "from pkg import main, tools\nimport pkg\nprint(main.__doc__, pkg.main.__doc__, tools.__doc__)\n"}
        self.assertEqual(self.read(files)["objects"],
                         {"pkg/main.py::main": ["pkg/__main__.py"], "pkg/tools.py::": ["pkg/__main__.py"]})
        # The module of ``from pkg.main import name`` is a module, whatever the package binds under its name.
        # Before (for one commit): it was read through the package's binding, the function, and nothing was found.
        module = ("\"\"\"The module.\"\"\"\nEXTRA = 'more'\n\n\nclass Parser:\n    \"\"\"Options.\"\"\"\n\n\n"
                  "def main():\n    \"\"\"Usage: main.\"\"\"\n")
        for reader, objects, constants in (
                ("from pkg.main import main\nprint(main.__doc__)\n", {"pkg/main.py::main"}, set()),
                ("from .main import main\nprint(main.__doc__)\n", {"pkg/main.py::main"}, set()),
                ("from .main import Parser, EXTRA\nprint(Parser.__doc__ + EXTRA)\n", {"pkg/main.py::Parser"}, {"pkg/main.py::EXTRA"}),
                ("from pkg import main\nprint(main.__doc__)\n", {"pkg/main.py::main"}, set()),
                ("import pkg\nprint(pkg.main.__doc__)\n", {"pkg/main.py::main"}, set()),
                # Python reads this one attribute by attribute too: the name is the function the package binds.
                ("import pkg.main as m\nprint(m.__doc__)\n", {"pkg/main.py::main"}, set())):
            with self.subTest(reader=reader):
                found = self.read({"pkg/__init__.py": "from .main import main\n", "pkg/main.py": module, "pkg/cli.py": reader})
                self.assertEqual((set(found["objects"]), set(found["constants"])), (objects, constants))
        # A module that a name is followed into and that binds it in more than one way names each object too.
        # Before: a definition under one branch hid the import of the other (and for one commit before that,
        # only the last of several imports was followed): the fallback's docstring was named, not the printed one.
        parts = {"a/fast.py": "def f():\n    \"\"\"The fast one.\"\"\"\n", "a/plain.py": "def f():\n    \"\"\"The plain one.\"\"\"\n",
                 "run.py": "from a import f\nprint(f.__doc__)\n"}
        for package, expected in (
                ("try:\n    from .fast import f\nexcept ImportError:\n    from .plain import f\n", {"a/fast.py::f", "a/plain.py::f"}),
                ("import sys\nif sys.version_info >= (3, 8):\n    from .fast import f\nelse:\n    from .plain import f\n",
                 {"a/fast.py::f", "a/plain.py::f"}),
                ("import sys\nif sys.version_info >= (3, 8):\n    from .fast import f\nelse:\n    def f():\n"
                 "        \"\"\"The old one.\"\"\"\n", {"a/fast.py::f", "a/__init__.py::f"}),
                ("def f():\n    \"\"\"The old one.\"\"\"\n\n\nfrom .fast import f\n", {"a/fast.py::f", "a/__init__.py::f"})):
            with self.subTest(package=package):
                self.assertEqual(set(self.read({"a/__init__.py": package, **parts})["objects"]), expected)
        # A name that the followed module also assigns is not followed through its import: what it is then,
        # only a run says. Before (for one commit): the import's object was named, whatever the order.
        for package in ("from .fast import f\nf = print\n", "f = None\nfrom .fast import f\n",
                        "from .fast import f\nfor f in ():\n    pass\n"):
            with self.subTest(package=package):
                self.assertEqual(self.read({"a/__init__.py": package, **parts}), {})
        # A package that defines a name its module of that name does not hold what is read from the module:
        # ``pkg.config.usage`` is the module's. Before (for one commit): the package's definition ended the
        # reading, and nothing was named.
        for package in ("def config():\n    \"\"\"Settings.\"\"\"\n", "import sys\nif sys.argv:\n    class config:\n        pass\n"):
            for reader in ("import pkg.config\nprint(pkg.config.usage.__doc__)\n", "import pkg.config as c\nprint(c.usage.__doc__)\n"):
                with self.subTest(package=package, reader=reader):
                    found = self.read({"pkg/__init__.py": package, "pkg/config.py": "def usage():\n    \"\"\"Usage: config.\"\"\"\n",
                                       "run.py": reader})
                    self.assertEqual(found["objects"], {"pkg/config.py::usage": ["run.py"]})
        # A package is what ``import pkg`` loads where a module file of its name lies beside it.
        self.assertEqual(self.read({"pkg.py": "\"\"\"Left over.\"\"\"\n", "pkg/__init__.py": "\"\"\"The package.\"\"\"\n",
                                    "run.py": "import pkg\nprint(pkg.__doc__)\n"})["objects"], {"pkg/__init__.py::": ["run.py"]})
        # Of two packages spelled alike in the tree the first by path is taken, for each name read from it.
        twice = self.read({"py2/pkg/__init__.py": "def f():\n    \"\"\"The older.\"\"\"\n", "py3/pkg/__init__.py": "def f():\n    \"\"\"The newer.\"\"\"\n",
                           "run.py": "from pkg import f\nprint(f.__doc__)\n"})
        self.assertEqual(twice["objects"], {"py2/pkg/__init__.py::f": ["run.py"]})
        # Names that only lead in a circle, or out of the tree, name nothing.
        self.assertEqual(self.read({"pkg/__init__.py": "from .a import thing\n", "pkg/a.py": "from .b import thing\n",
                                    "pkg/b.py": "from .a import thing\n", "run.py": "import pkg\nprint(pkg.thing.__doc__)\n"}), {})
        self.assertEqual(self.read({"pkg/__init__.py": "from argparse import ArgumentParser\n",
                                    "run.py": "import pkg\nprint(pkg.ArgumentParser.__doc__)\n"}), {})

    def test_a_docstring_that_is_assigned_or_only_handed_on_to_another_is_not_read(self):
        for reader in (
                "from .std import meter\nmeter.__doc__ = 'Another text.'\n",
                "from .std import meter\ndel meter.__doc__\n",
                # Documentation handed on: it becomes another docstring and is shown to nobody.
                "from .std import meter\n\n\ndef wrapper():\n    return None\n\n\nwrapper.__doc__ = meter.__doc__\n",
                "from .std import meter\nEXTRA = 'more'\n\n\ndef wrapper():\n    return None\n\n\n"
                "wrapper.__doc__ = meter.__doc__ + EXTRA\n",
                "\"\"\"Version %s.\"\"\"\n__doc__ = __doc__ % 3\n",
                "\"\"\"Usage.\"\"\"\n__doc__ += ' More.'\n",
                # Said in one statement in other ways: several at once, by name, as an entry of a namespace.
                "from .std import meter, trange\n\n\nclass A:\n    pass\n\n\nclass B:\n    pass\n\n\n"
                "A.__doc__, B.__doc__ = meter.__doc__, trange.__doc__\n",
                "from .std import meter\n\n\nclass Child:\n    pass\n\n\nsetattr(Child, '__doc__', meter.__doc__)\n",
                "from .std import meter\nChild = type('Child', (), {'__doc__': meter.__doc__, 'size': 1})\n",
                "from .std import meter\n\n\nclass Child:\n    locals()['__doc__'] = meter.__doc__\n",
                # Only asked whether there is one, as a module that runs without docstrings has to.
                "from .std import meter\n\n\nclass Child:\n    pass\n\n\nif meter.__doc__:\n    Child.__doc__ = meter.__doc__\n",
                "from .std import meter\nDOCUMENTED = meter.__doc__ is not None\nassert meter.__doc__\n",
                "from .std import meter\nshown = 'yes' if meter.__doc__ and not meter.update.__doc__ else 'no'\n",
                "\"\"\"Usage.\"\"\"\nEXTRA = ' More.'\nif __doc__ is not None:\n    __doc__ += EXTRA\n"):
            with self.subTest(reader=reader):
                self.assertEqual(self.objects(reader), ({}, {}))
        # Read again to be printed, it is behavior after all: the text shown is made from the docstring.
        self.assertEqual(self.objects("\"\"\"Version %s.\"\"\"\n__doc__ = __doc__ % 3\nprint(__doc__)\n")[0],
                         {"pkg/app.py::": ["pkg/app.py"]})
        # Where the module puts another text in its place, the docstring is not what is shown.
        self.assertEqual(self.objects("\"\"\"Short.\"\"\"\nUSAGE = 'Usage: app.'\n__doc__ = USAGE\nprint(__doc__)\n"), ({}, {}))
        # A decorator that is given the text without a name for it, and an argument named doc, hand it on too.
        decorator = "from .std import meter\n\n\ndef documented(*texts, **named):\n    return lambda made: made\n\n\n"
        for reader in (decorator + "@documented(meter.__doc__)\ndef child():\n    pass\n",
                       decorator + "@documented('%s more' % meter.__doc__)\nclass Child:\n    pass\n",
                       "from .std import meter\n\n\nclass Child:\n    size = property(lambda self: 1, doc=meter.update.__doc__)\n",
                       # An argument named __doc__ is what becomes a docstring, whatever is called.
                       "from .std import meter\nnamespace = dict(__doc__=meter.__doc__)\n",
                       "from .std import meter\nChild = type('Child', (), dict(__doc__=meter.__doc__))\n"):
            with self.subTest(reader=reader):
                self.assertEqual(self.objects(reader), ({}, {}))
        # Any other doc= is what a program hands to the code that parses or prints it. Before (for one commit):
        # every doc= counted as handing on, so a command line that parses its own docstring named nothing.
        for reader in ("\"\"\"Usage: app [-v] FILE\"\"\"\nfrom docopt import docopt\narguments = docopt(doc=__doc__, version='1')\n",
                       "\"\"\"Usage: app [-v] FILE\"\"\"\nprint('{prog}\\n{doc}'.format(prog='app', doc=__doc__))\n"):
            with self.subTest(reader=reader):
                self.assertEqual(self.objects(reader)[0], {"pkg/app.py::": ["pkg/app.py"]})
        self.assertEqual(set(self.objects("from .std import meter\nTEMPLATE = '%(doc)s'\n"
                                          "print(TEMPLATE % dict(doc=meter.__doc__))\n")[0]), {"pkg/std.py::meter"})
        # Not what a decorator is given under another name (a command's help), and not what is handed on
        # in a way no single place says: the text is kept rather than lost.
        for reader in (decorator + "@documented(help=meter.__doc__)\ndef child():\n    pass\n",
                       "from .std import meter\ntext = meter.__doc__\n\n\nclass Child:\n    pass\n\n\nChild.__doc__ = text\n",
                       "from .std import meter\n\n\ndef usage():\n    return meter.__doc__\n"):
            with self.subTest(reader=reader):
                self.assertEqual(self.objects(reader)[0], {"pkg/std.py::meter": ["pkg/app.py"]})

    def test_a_test_file_neither_reads_nor_holds_a_docstring_of_the_program(self):
        package = {"pkg/__init__.py": "", "pkg/std.py": STD}
        reader = "from pkg.std import meter\n\n\ndef test_help():\n    assert 'Parameters' in meter.__doc__\n"
        for name in ("tests/test_std.py", "pkg/test_std.py", "pkg/tests/checks.py", "conftest.py"):
            with self.subTest(name=name):
                self.assertEqual(self.read({**package, name: reader}), {})
        # Nor is what a test file defines an object of the program, whoever reads it.
        self.assertEqual(self.read({**package, "tests/__init__.py": "", "tests/helpers.py": "def sample():\n    \"\"\"A sample.\"\"\"\n",
                                    "pkg/app.py": "from tests.helpers import sample\nprint(sample.__doc__)\n"}), {})

    def test_a_file_that_cannot_be_read_is_passed_over_and_the_lists_are_bounded(self):
        files = {"pkg/__init__.py": "", "pkg/std.py": STD,
                 "pkg/broken.py": "from .std import meter\nprint(meter.__doc__\n",  # does not parse
                 "pkg/a.py": "from .std import meter, trange\nprint(meter.__doc__, trange.__doc__)\n",
                 "pkg/b.py": "from .std import meter\nprint(meter.__doc__)\n"}
        self.assertEqual(self.read(files)["objects"],
                         {"pkg/std.py::meter": ["pkg/a.py", "pkg/b.py"], "pkg/std.py::trange": ["pkg/a.py"]})
        with patch.object(docstring_examples, "MAX_READ", 1), patch.object(docstring_examples, "MAX_READERS", 1):
            self.assertEqual(self.read(files), {"objects": {"pkg/std.py::meter": ["pkg/a.py"]}, "constants": {},
                                                "constant_values": {}, "cut": ["pkg/std.py::meter"]})
        # Those bounds are against a tree of pathological size alone: every reader is kept, since which of them
        # a job keeps is decided later. Before: the first twenty by path, so that twenty scripts of a
        # documentation build pushed out the command line that a job keeps, and its author was told nothing.
        many = {**files, **{"docs/build%02d.py" % number: "from pkg.std import meter\nprint(meter.__doc__)\n" for number in range(25)},
                "pkg/cli.py": "from .std import meter\nprint(meter.__doc__)\n"}
        found = self.read(many)
        readers = found["objects"]["pkg/std.py::meter"]
        self.assertEqual((len(readers), "pkg/cli.py" in readers, "cut" in found), (28, True, False))
        self.assertGreaterEqual(min(docstring_examples.MAX_READ, docstring_examples.MAX_READERS), 1000)
        # The whole list is bounded all the same, by the pairs of an entry and a reader, so that it stays
        # about a megabyte of a baseline that is refused beyond its own limit. An entry whose readers were
        # cut is marked: nothing then says who reads it, and whoever asks takes it as read by kept code.
        with patch.object(docstring_examples, "MAX_PAIRS", 10):
            few = self.read(many)
        self.assertEqual((few["objects"], few["cut"]),  # the entries stay, with the readers there was room for
                         ({"pkg/std.py::meter": sorted(readers)[:10], "pkg/std.py::trange": []},
                          ["pkg/std.py::meter", "pkg/std.py::trange"]))
        self.assertNotIn("pkg/cli.py", few["objects"]["pkg/std.py::meter"])  # the reader a job keeps is behind the cut
        self.assertLess(docstring_examples.MAX_PAIRS * 120, 4 * 1024 * 1024)  # with long paths still far below the baseline's limit

    def test_a_file_that_cannot_be_walked_is_counted_once_and_loses_no_other_read(self):
        # A statement nested deeper than the interpreter recurses (a long elif chain of generated code) ends the
        # walk of its file. Such a file names nothing; every other file, and every other read of a file that
        # followed a name into it, is read all the same. Before: the error ended the whole reading, then the
        # reader at that read; and three readers of one such file were counted as three files.
        real = docstring_examples._constants

        def walked(tree, statements=None):
            if ast.get_docstring(tree) == "Generated.":
                raise RecursionError("maximum recursion depth exceeded")  # what such a file does, whatever the interpreter's limit
            return real(tree, statements)
        files = {"pkg/__init__.py": "\"\"\"Generated.\"\"\"\n", "pkg/std.py": STD,
                 **{"pkg/cli%d.py" % number: "\"\"\"Usage: cli.\"\"\"\nimport pkg\nfrom .std import meter\n"
                                             "print(pkg.missing.__doc__)\nprint(meter.__doc__)\nprint(__doc__)\n" for number in range(3)},
                 "pkg/tables.py": "\"\"\"Generated.\"\"\"\nprint(__doc__)\n"}
        with patch.object(docstring_examples, "_constants", side_effect=walked):
            found = self.read(files)
        self.assertEqual(found["objects"], {"pkg/std.py::meter": ["pkg/cli0.py", "pkg/cli1.py", "pkg/cli2.py"],
                                            **{"pkg/cli%d.py::" % number: ["pkg/cli%d.py" % number] for number in range(3)}})
        # The package that three readers followed a name into, and the reader that is such a file itself.
        self.assertEqual((found["unread_files"], found["unread_kinds"]), (2, {"RecursionError": 2}))
        with patch.object(docstring_examples, "_constants", side_effect=walked):
            self.assertEqual(self.read({"pkg/__init__.py": "", "pkg/tables.py": files["pkg/tables.py"]}),
                             {"unread_files": 1, "unread_kinds": {"RecursionError": 1}})
        # Another kind of error in one read is said by its kind and loses that read alone.
        with patch.object(docstring_examples, "_within", side_effect=KeyError("a shape of source this reading did not foresee")):
            found = self.read({"pkg/__init__.py": "", "pkg/std.py": STD,
                               "pkg/app.py": "\"\"\"Usage: app.\"\"\"\nfrom .std import meter\nprint(meter.__doc__)\nprint(__doc__)\n"})
        self.assertEqual(found, {"objects": {"pkg/app.py::": ["pkg/app.py"]}, "constants": {}, "constant_values": {},
                                 "unread_files": 1, "unread_kinds": {"KeyError": 1}})

    def test_a_name_with_alternatives_at_every_level_is_followed_once_for_each_module(self):
        # Six levels of modules, each of which imports the name from the next under four branches: every way
        # leads to the one object. Before: each alternative was followed again for each of the others, 4 to
        # the 6th times (14 seconds at eight levels of six).
        files = {"pkg/__init__.py": "", "run.py": "from pkg.m0 import f\nprint(f.__doc__)\n",
                 "pkg/m6.py": "def f():\n    \"\"\"Usage: f.\"\"\"\n"}
        for level in range(6):
            files["pkg/m%d.py" % level] = "import sys\n" + "".join(
                "%s sys.argv == %d:\n    from .m%d import f\n" % ("if" if not branch else "elif", branch, level + 1)
                for branch in range(4))
        with patch.object(docstring_examples, "_held", side_effect=docstring_examples._held) as looked:
            self.assertEqual(self.read(files)["objects"], {"pkg/m6.py::f": ["run.py"]})
        self.assertLess(looked.call_count, 100)  # not thousands

    def test_many_reads_in_one_file_and_a_link_and_what_is_no_file(self):
        # Many reads in one file: the file's constants and what a name leads to are found once for the file.
        # Before: once for each read, so the time grew with the square of the file (52 seconds for 800 reads).
        many = "from .std import meter\nEXTRA = 'more'\n" + "".join(
            "\n\ndef show_%d(item):\n    print(meter.__doc__ + EXTRA, item)\n" % number for number in range(200))
        with patch.object(docstring_examples, "_constants", side_effect=docstring_examples._constants) as walked, \
                patch.object(docstring_examples, "_within", side_effect=docstring_examples._within) as followed:
            self.assertEqual(self.objects(many), ({"pkg/std.py::meter": ["pkg/app.py"]}, {"pkg/app.py::EXTRA": ["pkg/app.py"]}))
        self.assertLess(walked.call_count + followed.call_count, 10)  # not 200 and more
        # A file that is a link is neither read nor parsed, as for the docstring examples; nor is one too large.
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        (root / "pkg").mkdir()
        (root / "pkg/std.py").write_text(STD)
        (root / "pkg/__init__.py").write_text("")
        (root / "elsewhere.py").write_text("from pkg.std import meter\nprint(meter.__doc__)\n")
        (root / "pkg/app.py").symlink_to(root / "elsewhere.py")
        table = {name: {"kind": "source"} for name in ("pkg/__init__.py", "pkg/std.py", "pkg/app.py")}
        with patch.object(Path, "read_bytes", autospec=True, side_effect=Path.read_bytes) as opened:
            self.assertEqual(docstring_examples.read_at_run_time(root, table), {})
        self.assertNotIn(root / "pkg/app.py", [call.args[0] for call in opened.call_args_list])
        (root / "pkg/app.py").unlink()
        (root / "pkg/app.py").write_text("from pkg.std import meter\nprint(meter.__doc__)\n")
        self.assertEqual(docstring_examples.read_at_run_time(root, table)["objects"], {"pkg/std.py::meter": ["pkg/app.py"]})
        with patch.object(docstring_examples, "MAX_SOURCE_BYTES", 40):
            self.assertEqual(docstring_examples.read_at_run_time(root, table), {})
        # Nor an entry of the table that is no file, a directory, or a file that is gone.
        (root / "pkg/gone").mkdir()
        table.update({"pkg/gone": {"kind": "source"}, "pkg/gone.py": {"kind": "source"}, "pkg/other.py": "source", "pkg/none.py": {}})
        self.assertEqual(docstring_examples.read_at_run_time(root, table)["objects"], {"pkg/std.py::meter": ["pkg/app.py"]})


class ReadAtFreezeTests(unittest.TestCase):
    """What a job says at freeze of the docstrings the original's own code reads."""

    def said(self, read):
        from types import SimpleNamespace
        from nanolize import execution
        from nanolize.job_tools import freeze
        events, ctx = [], SimpleNamespace(job_dir=Path("/unused"), config={})
        held = {"results": [], **({} if read is None else {"docstrings_read_at_run_time": read})}
        with patch.object(execution.checks_api, "_load_baseline", return_value=held), \
                patch.object(execution, "_event", lambda job, phase, message, **more: events.append((message, more["event_codes"]))):
            freeze._say_read_docstrings(ctx, {"original_baseline_path": "/unused/baseline.json"})
            freeze._say_read_docstrings(ctx, {})  # a record that names no baseline says nothing
        return events

    def test_a_job_says_how_many_docstrings_the_originals_own_code_reads_and_what_it_could_not_follow(self):
        # Before: an owner learnt of them from no event, and of a file the reading could not follow from nothing.
        read = {"objects": {"pkg/std.py::meter": ["pkg/cli.py"], "tool.py::": ["tool.py"]},
                "constants": {"pkg/cli.py::EXTRA": ["pkg/cli.py"]}, "constant_values": {"pkg/cli.py::EXTRA": "digest"}}
        (told, codes), = self.said(read)
        self.assertEqual(codes, ["docstrings_read_at_run_time"])
        # The number is of the whole original, and the sentence says so: what a kept capability reads of them
        # is told to each author call. Before (for one commit): "of which the kept capabilities read" beside
        # a count of all.
        self.assertTrue(told.startswith("In all its files that are no tests, the original's source reads 2 of its docstrings "
                                        "when it runs, with 1 string constants joined to them"), told)
        self.assertIn("Where code of a kept capability reads one, its wording is behavior: an author call is told of those, "
                      "to copy them unchanged", told)
        for unnamed in ("meter", "pkg/", "EXTRA", "tool.py"):  # counts only
            self.assertNotIn(unnamed, told)
        events = self.said({**read, "unread_files": 3, "unread_kinds": {"RecursionError": 2, "KeyError": 1}})
        self.assertEqual([codes for _, codes in events], [["docstrings_read_at_run_time"], ["docstrings_read_at_run_time_unread"]])
        # By the kind of error, not by one cause that may not be it.
        self.assertEqual(events[1][0], "3 files of the original could not be walked for the docstrings its code reads "
                                       "(KeyError in 1, RecursionError in 2): they name no docstring to any author.")
        self.assertEqual([codes for _, codes in self.said({"unread_files": 1})], [["docstrings_read_at_run_time_unread"]])
        (told, codes), = self.said({"unread": "RuntimeError"})
        self.assertEqual(codes, ["docstrings_read_at_run_time_unread"])
        self.assertIn("could not be read for the docstrings its own code reads when it runs (RuntimeError): no author is "
                      "told of any", told)
        # A project whose code reads none, and a baseline from before the reading existed, say nothing.
        for nothing in (None, {}, "a text", {"objects": {}, "constants": {}}):
            self.assertEqual(self.said(nothing), [], nothing)


@unittest.skipUnless(importlib.util.find_spec("pytest"), "needs pytest")
class JobDocstringExamplesTests(unittest.TestCase):
    """A job whose retained check runs the doctest of a production docstring, with an author that writes none."""

    import test_execution as fixture
    setUp = fixture.ExecutionTests.setUp
    git = fixture.ExecutionTests.git
    write_runner = fixture.ExecutionTests.write_runner
    controller = fixture.ExecutionTests.controller
    selection = fixture.ExecutionTests.selection
    wait = fixture.ExecutionTests.wait
    private = fixture.ExecutionTests.private

    def job(self, **settings):
        from test_execution_installation import ExecutionInstallationTests
        (self.root / "core.py").write_text(
            'def read(config, key, default):\n    """The stored value, else the default.\n\n'
            "    >>> read({'x': 0}, 'x', 9)\n    0\n    \"\"\"\n    if key in config:\n        return config[key]\n    return default\n")
        # A test of the same check that every candidate still runs: the check then verifies its capability
        # with or without the docstring's case, so nothing but that case is missing from the delivery.
        (self.root / "tests/test_read.py").write_text("from core import read\n\n\ndef test_read():\n    assert read({}, 'x', 9) == 9\n")
        self.git("add", ".")
        self.git("commit", "--quiet", "-m", "A documented example")
        self.manifest["checks"].append({
            "name": "doctests", "capabilities": ["core"], "timeout": 120,
            # The module by its name: a command that named its file would freeze it as an input of the check.
            "argv": [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "--doctest-modules", "--pyargs",
                     "core", "tests/test_read.py"]})
        settings.setdefault("installation_checks", ExecutionInstallationTests.installation_checks(self))
        controller = self.controller(**settings)
        return self.wait(controller, controller.submit(self.selection(controller), "doctests"), timeout=300)

    def test_a_candidate_whose_author_copied_the_examples_from_the_lent_file_passes_the_check(self):
        # The index of the lent files names the object, and the author copies the examples of its docstring
        # from the original file into a docstring of its own. Before: the first implementation was lent no
        # file and told of no docstring, so this check failed on every first candidate.
        self.runner.write_text(
            "from pathlib import Path\nimport ast, json, sys\n"
            "root, control = map(Path, sys.argv[1:3]); sys.stdin.read()\n"
            "index = json.loads((control / 'reference.json').read_text())\n"
            "(control / 'index.json').write_text(json.dumps(index))\n"
            "entry, = index['docstring_examples']\n"
            "tree = ast.parse((control / 'reference' / entry['file']).read_text())\n"
            "said = ast.get_docstring(next(node for node in tree.body if getattr(node, 'name', None) == entry['objects'][0]))\n"
            "examples = [line for line in said.splitlines() if line.strip()][1:]\n"
            "(root / 'core.py').write_text('def read(config, key, default):\\n    \"\"\"A value of the configuration.\\n\\n'\n"
            "    + ''.join('    ' + line.strip() + '\\n' for line in examples) + '    \"\"\"\\n    return config.get(key, default)\\n')\n"
            "(root / 'extra.py').unlink(missing_ok=True)\n")
        result = self.job()
        self.assertEqual(result["status"], "succeeded", result)
        inner = result["result"]
        self.assertEqual((inner["attempts"], inner["repair"]["completed_repairs"], inner["repair"]["failed_checks"]), (1, 0, []))
        index = json.loads(self.private(result, "authoring/.nanolize-rewrite/index.json").read_text())
        self.assertEqual(index["docstring_examples"], [{"file": "core.py", "objects": ["read"]}])
        self.assertIn("copy every example of such an object's docstring", index["use"])
        delivered = (self.private(result, "worktree") / "core.py").read_text()
        self.assertIn(">>> read({'x': 0}, 'x', 9)\n    0\n", delivered)
        self.assertNotIn("The stored value, else the default.", delivered)  # the examples, and no other word of it
        report = json.loads(self.private(result, "attempts/1/verification.json").read_text())
        compared = next(item for item in report["checks"] if item["name"] == "doctests")
        self.assertEqual((compared["status"], compared["current"]["case_status"]["core::core.read"]), ("passed", "passed"))

    def test_a_candidate_without_the_examples_fails_the_check_and_its_repair_is_told_to_copy_them(self):
        # The fixture's author never writes the docstring: the case is lost, the check fails and the job repairs.
        result = self.job(max_attempts=2)
        self.assertEqual(result["status"], "delivered_with_failures", result)
        inner = result["result"]
        self.assertGreater(inner["attempts"], 1)  # repairs were asked for
        self.assertEqual(inner["repair"]["failed_checks"], ["check-2"])
        self.assertNotIn("docstring_examples_unverified", inner)
        feedback = json.loads(self.private(result, "authoring/.nanolize-rewrite/feedback.json").read_text())
        failed, = feedback["failed_obligations"]
        self.assertEqual((failed["failure_kind"], failed["docstring_examples"]), ("baseline_cases_not_executed", ["core.read"]))
        from nanolize import rewrite
        self.assertIn(rewrite.DOCSTRING_EXAMPLES, feedback["limitations"])
        self.assertIn("Every author call is lent the files that hold them", " ".join(event["message"] for event in result["events"]))
        self.assertNotIn("core.read", json.dumps(result["events"]))  # counts only in what is public


if __name__ == "__main__":
    unittest.main()
