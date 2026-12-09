# Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Real-process regression cases for baseline and verification evidence."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from nanolize import check_sandbox, confinement, verification
from nanolize.repair_policy import classify_verification_failures


def ends_with_its_main_process():
    """Whether what a check started ends with the check's main process on this machine: where checks
    run confined in a process namespace (check_sandbox), nothing of a check is left to hold its
    output or to write to it once its main process has ended."""
    program = check_sandbox.program()
    return program is not None and confinement.processes(program) != "shared"


class VerificationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.app = self.root / "app.py"
        self.app.write_text(
            "def read(config, key, default):\n    if key in config:\n        return config[key]\n    return default\n"
        )
        tests = self.root / "tests"
        tests.mkdir()
        (tests / "test_contract.py").write_text(
            "import unittest\nfrom app import read\n\nclass Contract(unittest.TestCase):\n    def test_falsey(self):\n        for value in [0, False, '', None]:\n            self.assertEqual(read({'x': value}, 'x', 'fallback'), value)\n        self.assertEqual(read({}, 'x', 'fallback'), 'fallback')\n"
        )
        self.checks = [
            {
                "name": "original tests",
                "argv": [sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests", "-q"],
            }
        ]

    def baseline(self, checks=None, **kwargs):
        return verification.capture_baseline(
            self.root, self.checks if checks is None else checks, allow_execution=True, **kwargs
        )

    def verify(self, baseline):
        return verification.verify_repository(
            self.root, baseline["baseline_path"], allow_execution=True
        )

    def codes(self, result):
        return {issue["code"] for issue in result["issues"]}

    def check(self, script, **kwargs):
        return {"name": "case", "argv": [sys.executable, "-B", "-c", script], **kwargs}

    def test_a_comparison_lists_the_files_the_original_holds_and_the_candidate_lacks(self):
        # By this list a failed check's error names a hidden file it could not open (repair_policy.told_missing_file).
        (self.root / "data").mkdir()
        (self.root / "data/.table.json").write_text("{}\n")
        (self.root / "notes.txt").write_text("as the original has it\n")
        baseline = self.baseline()
        (self.root / "data/.table.json").unlink()
        (self.root / "notes.txt").write_text("changed\n")
        (self.root / "added.txt").write_text("new\n")
        result = self.verify(baseline)
        self.assertEqual(result["changes"]["absent"], ["data/.table.json"])
        self.assertLessEqual({"data/.table.json", "notes.txt", "added.txt"}, set(result["changes"]["files"]))

    def test_behavior_preserving_simplification_passes_and_reports_smaller_source(self):
        baseline = self.baseline()
        self.assertEqual(baseline["verification_status"], "ready")
        self.app.write_text(
            "def read(config, key, default):\n    return config.get(key, default)\n"
        )
        result = self.verify(baseline)
        self.assertEqual(result["status"], "checks_passed")
        self.assertLess(result["changes"]["metrics"]["source_lines"]["delta"], 0)
        self.assertNotIn("equivalent", result)
        self.assertTrue(Path(baseline["baseline_path"]).is_file())

    @staticmethod
    def reported(name, cases, length=87, **more):
        """A passing result whose report held ``cases`` cases with identifiers of ``length`` bytes."""
        stem = "tests.test_version::test_compare["
        return {"name": name, "status": "passed", "exit_code": 0, "case_evidence": "available",
                "cases": {"passed": cases, "failed": 0, "errors": 0, "skipped": 0, "executed": cases},
                "case_status": {stem + ("%07d" % index).ljust(length - len(stem) - 1, "x") + "]": "passed"
                                for index in range(cases)}, **more}

    def comparison(self, results, current=None):
        """Write the record of a comparison of ``results`` with a candidate that reports the same, or with the
        runs ``current`` gives, and read it back as a comparison is read: (its MiB, the record)."""
        from nanolize import records
        path = self.root / "verification.json"
        records.write_json(path, {"checks": [{"name": item["name"], "baseline": item, "current": now}
                                             for item, now in zip(results, current or results)]})
        try:
            return path.stat().st_size / 2 ** 20, records.read_json(path, limit=records.MAX_COMPARISON_BYTES)
        finally:
            path.unlink()

    def test_a_record_that_is_a_link_and_one_over_its_bound_are_refused_apart(self):
        # One message said "is a link or exceeds its size bound" for both. A link is refused for safety and stays
        # a failure wherever it is read; a record over its bound is whole, and a page that shows a job can say
        # that it is too large and show everything else. So each has its own message, and the second its own class.
        from nanolize import records
        whole = self.root / "verification.json"
        records.write_json(whole, {"checks": ["x" * 100]})
        size = whole.stat().st_size
        self.assertEqual(records.read_json(whole, limit=size), {"checks": ["x" * 100]})
        with self.assertRaises(records.RecordTooLarge) as large:
            records.read_json(whole, limit=size - 1)
        self.assertIsInstance(large.exception, ValueError)  # what every reader of a record catches
        self.assertEqual((large.exception.size, large.exception.limit), (size, size - 1))
        self.assertEqual(str(large.exception), "verification.json exceeds its size bound (%d bytes; at most %d are read)"
                         % (size, size - 1))
        link = self.root / "link.json"
        link.symlink_to(whole)
        for limit in (size, size - 1):  # a link is a link, whatever it leads to
            with self.assertRaises(ValueError) as refused:
                records.read_json(link, limit=limit)
            self.assertNotIsInstance(refused.exception, records.RecordTooLarge)
            self.assertEqual(str(refused.exception), "link.json is a link")

        class Refused(RuntimeError):
            pass
        # A caller that names its own error gets that one for both, each with its message.
        with self.assertRaisesRegex(Refused, r"^link\.json is a link$"):
            records.read_json(link, error=Refused)
        with self.assertRaisesRegex(Refused, r"^verification\.json exceeds its size bound \(\d+ bytes; at most 10 are read\)$"):
            records.read_json(whole, limit=10, error=Refused)

    def test_a_fixed_job_reads_its_own_comparison_beyond_the_general_bound_of_records(self):
        # A fixed job decides from the comparison it saved in the attempt's records, and read it with the 32 MiB
        # of every record: one beyond that stopped the job at its own decision, after its author had been paid.
        # (A controller job reads its ledger without a bound.) The comparison has a bound of its own.
        from nanolize import execution, records
        from nanolize.job_tools import decide, verify
        attempt = self.root / "job" / "attempts" / "1"
        attempt.mkdir(parents=True)
        records.write_json(attempt / "verification.json", {"status": "checks_passed", "padding": "x" * records.MAX_RECORD_BYTES})
        with self.assertRaises(records.RecordTooLarge):
            records.read_json(attempt / "verification.json")
        self.assertEqual(execution._read_comparison(attempt / "verification.json")["status"], "checks_passed")
        records.write_json(attempt / "runner.json", {"exit_code": 0})
        records.write_json(attempt / "candidate-checks.json", {"all_passed": True})
        from types import SimpleNamespace
        job = SimpleNamespace(config={"job_dir": str(self.root / "job")}, job_dir=self.root / "job", state={},
                              checkpoint={"attempt": 1}, read=lambda name: {})
        with patch.object(execution, "_load_installation", return_value={"status": "passed"}):
            # Where a later attempt is decided from this one's evidence, and where its delivery reads it.
            report, installation, exit_code, passed = execution._verified_evidence(job.config, 1)
            self.assertEqual((report["status"], installation, exit_code, passed), ("checks_passed", {"status": "passed"}, 0, True))
            # What compare_performance reads of the current candidate.
            with patch.object(verify, "_number", return_value=1):
                report, passed, installation = verify.bound_acceptance(job)
            self.assertEqual((report["status"], passed, installation), ("checks_passed", True, {"status": "passed"}))

        # The acceptance of the candidate reads the same record first, by the same reader.
        class Read(Exception):
            pass
        with patch.object(execution, "_read_comparison", side_effect=Read) as reader, self.assertRaises(Read):
            decide._accept(job, [])
        reader.assert_called_once_with(attempt / "verification.json")

    @staticmethod
    def compared(name, status="passed", output=0, cases=0):
        """A comparison's entry whose two runs each captured ``output`` characters and reported ``cases`` cases."""
        run = lambda: {"name": name, "status": "passed" if status in ("passed", "out_of_scope") else "failed", "exit_code": 0,
                       "stdout": "o" * output, "stderr": "", "stdout_sha256": "0" * 64, "stderr_sha256": "1" * 64,
                       **({"case_evidence": "available", "parallel_safe": True, "cases": {"passed": cases, "executed": cases},
                           "case_status": {"tests/test_%s.py::test_%06d" % (name, index): "passed" for index in range(cases)}}
                          if cases else {})}
        # A retired check did not run on the candidate: its comparison holds the original's run alone.
        return {"name": name, "compare": "exit", "status": status, "baseline": run(), "current": run() if status != "out_of_scope" else {
            "name": name, "status": "not_run", "exit_code": None, "reason": "retired_capability"}}

    def comparison_report(self):
        """A comparison: four checks whose comparison is settled, one that regressed, and a count check."""
        return {"status": "regressed", "plan": {"manifest": "p" * 1000}, "scope_evidence": {"checks": "e" * 1000},
                "checks": [self.compared("small", output=20_000), self.compared("large", output=80_000, cases=300),
                           self.compared("middle", output=40_000, cases=10), self.compared("failed", "regressed", output=60_000, cases=500),
                           self.compared("retired", "out_of_scope", output=30_000, cases=5)],
                "count_checks": [self.compared("count", output=60_000, cases=500)]}

    def test_a_comparison_within_the_bound_it_is_read_with_is_saved_as_it_is(self):
        import copy
        report = self.comparison_report()
        before = copy.deepcopy(report)
        self.assertIs(verification.keep_comparison_readable(report), report)
        self.assertEqual(report, before)
        self.assertIs(verification.keep_comparison_readable(report, limit=verification._written_bytes(report)), report)
        self.assertEqual(report, before)  # at the bound itself, to the byte

    def test_a_comparison_over_its_bound_gives_up_the_output_of_the_bulkiest_settled_check_first(self):
        # Nothing held a comparison to the bound it is read with: 268 checks may each capture 256 KiB a stream, on
        # both sides, and many reports within the bounds that keep every case add up. The record is measured where
        # it is saved, and gives up what no later step reads, as little of it as makes it fit.
        import copy
        from nanolize import records
        report = self.comparison_report()
        shared = report["checks"][1]["baseline"]  # as the baseline's own result is the comparison's
        before = copy.deepcopy(report)
        size = verification._written_bytes(report)
        limit = size - 100_000  # the largest's output alone frees 2 x (80,000 - 8,192) characters
        kept = verification.keep_comparison_readable(report, limit=limit)
        self.assertIs(kept, report)
        self.assertEqual(kept["given_up"], {"reason": "records_too_large", "bytes": size, "limit": limit, "output": ["large"]})
        path = self.root / "verification.json"
        records.write_json(path, kept)
        self.assertEqual(path.stat().st_size, verification._written_bytes(kept))
        self.assertLessEqual(path.stat().st_size, limit)
        self.assertEqual(records.read_json(path, limit=limit), kept)  # what was written is read back
        for side in ("baseline", "current"):
            run, was = kept["checks"][1][side], before["checks"][1][side]
            self.assertEqual(run["stdout"], "o" * 4096 + "\n[71808 characters given up: records_too_large]\n" + "o" * 4096)
            self.assertEqual({key: value for key, value in run.items() if key != "stdout"},
                             {key: value for key, value in was.items() if key != "stdout"})  # its digests and its cases stay
        self.assertEqual(shared, before["checks"][1]["baseline"])  # the result the comparison was made of is not changed
        for index in (0, 2, 3, 4):
            self.assertEqual(kept["checks"][index], before["checks"][index])
        self.assertEqual({key: kept[key] for key in before}, {**before, "checks": kept["checks"]})

    def test_a_comparison_gives_up_nothing_but_the_text_that_settled_checks_printed(self):
        import copy
        report = self.comparison_report()
        before = copy.deepcopy(report)
        size = verification._written_bytes(report)
        verification.keep_comparison_readable(report, limit=1)  # all that can be given up, and not enough
        # The output of every settled check, the bulkiest first; the record says that it is too large still.
        self.assertEqual(report["given_up"], {"reason": "records_too_large", "bytes": size, "limit": 1,
                                              "output": ["large", "middle", "small", "retired"], "still_too_large": True})
        # Every run is what it was but for the text of its streams: its cases, its digests, how it ended.
        text = ("stdout", "stderr")
        for was, now in zip(before["checks"], report["checks"]):
            self.assertEqual({key: value for key, value in now.items() if key not in ("baseline", "current")},
                             {key: value for key, value in was.items() if key not in ("baseline", "current")})
            for side in ("baseline", "current"):
                self.assertEqual({key: value for key, value in now[side].items() if key not in text},
                                 {key: value for key, value in was[side].items() if key not in text}, (was["name"], side))
        # The check that regressed keeps what a repair reads, the count check what performance acceptance reads,
        # and a run that captured nothing is the object it was (the run a retired check never had on the candidate).
        self.assertEqual((report["checks"][3], report["count_checks"]), (before["checks"][3], before["count_checks"]))
        self.assertEqual({key: report[key] for key in before if key != "checks"}, {key: before[key] for key in before if key != "checks"})
        self.assertEqual(report["checks"][4]["current"], before["checks"][4]["current"])

    def test_a_reduced_comparison_gives_every_later_reader_the_answers_of_the_whole_one(self):
        # Review: the first reduction also gave up the cases of settled checks, and two later steps read them from
        # the saved record. The report site and create_run_report make the obligation ledger again of it: a check
        # whose cases were all skipped (GPU tests without a GPU) passed by its exit status, and without its
        # ``cases`` the capability read "verified" and the ledger "complete". And the controller's memory files a
        # check's verdicts by a digest of what the original showed, its cases among it: a verdict that changed
        # between two comparisons of one candidate was no longer found unstable. A reduced record must give the
        # answers of the whole one.
        import copy
        from nanolize import controller_memory
        from nanolize.obligations import build_obligation_ledger

        def run(executed, statuses, printed, **more):
            return {"status": "passed", "exit_code": 0, "stdout": printed * 30_000, "stderr": "", "stdout_sha256": printed * 64,
                    "stderr_sha256": "0" * 64, "case_evidence": "available", "tests_ran": executed,
                    "cases": {"executed": executed, "skipped": len(statuses) - executed, "passed": executed},
                    "case_status": statuses, **more}

        def check(name, capability, baseline, current, status="passed", compare="exit", scope="retained"):
            return {"name": name, "scope": scope, "status": status, "compare": compare, "capabilities": [capability],
                    "baseline": baseline, "current": current}
        skipped = {"tests/test_gpu.py::test_%04d" % number: "skipped" for number in range(400)}  # nothing ran
        ran = {"tests/test_cpu.py::test_%04d" % number: "passed" for number in range(40)}
        lost = {**ran, "tests/test_cpu.py::test_0007": "failed"}
        capabilities = ["gpu", "cpu", "text", "io", "old"]
        report = {
            "operation": "capability_verification", "status": "regressed",
            "plan": {"capabilities": [{"id": name, "label": name.upper(), "depth": 0} for name in capabilities],
                     "selection": {"kept": capabilities[:4]}, "manifest": {"checks": []}},
            "capability_results": [{"id": name, "status": "regressed" if name == "io" else "passed"} for name in capabilities[:4]],
            "checks": [
                check("gpu tests", "gpu", run(0, skipped, "a"), run(0, skipped, "b")),
                check("cpu tests", "cpu", run(40, ran, "c"), run(40, ran, "d")),
                check("printed", "text", run(0, {}, "e"), run(0, {}, "e"), compare="output"),
                check("io tests", "io", run(40, ran, "f"), {**run(39, lost, "g"), "status": "failed", "exit_code": 1},
                      status="regressed"),
                check("old tests", "old", run(40, ran, "h"), {"name": "old tests", "status": "not_run", "exit_code": None},
                      status="out_of_scope", scope="retired")]}
        del report["checks"][2]["baseline"]["cases"], report["checks"][2]["current"]["cases"]  # a program, no report
        whole = copy.deepcopy(report)
        verification.keep_comparison_readable(report, limit=1)
        self.assertEqual(report["given_up"]["output"], ["cpu tests", "gpu tests", "printed", "old tests"])
        self.assertLess(verification._written_bytes(report), verification._written_bytes(whole) - 150_000)  # seven streams cut
        # The obligation ledger of the saved record, to the last digest: the capability whose tests ran nothing
        # is unknown and says why, and the ledger is not complete.
        ledger = build_obligation_ledger(report)
        self.assertEqual(ledger, build_obligation_ledger(whole))
        said = {record["capability"]: (record["status"], [item.get("reason") for item in record["obligations"]])
                for record in ledger["records"]}
        self.assertEqual(said, {"gpu": ("unknown", ["no_case_executed"]), "cpu": ("verified", [None]), "text": ("verified", [None]),
                                "io": ("failed", [None]), "old": ("retired", [None])})
        self.assertIs(ledger["summary"]["complete"], False)
        # What the original showed of each check, as the controller's memory files a verdict by it.
        shown = controller_memory.compared_with("verification", report)
        self.assertEqual(shown, controller_memory.compared_with("verification", whole))
        self.assertEqual(len(set(shown.values())), 3)  # cpu, io and old tests showed the same; the two others their own
        # And every other reader: nothing of a run differs but the text of its streams.
        for was, now in zip(whole["checks"], report["checks"]):
            for side in ("baseline", "current"):
                self.assertEqual({key: value for key, value in now[side].items() if key not in ("stdout", "stderr")},
                                 {key: value for key, value in was[side].items() if key not in ("stdout", "stderr")})

    def test_a_baseline_gives_cases_up_only_where_it_could_not_be_read_again_itself(self):
        # First review of the case reports: three checks of packaging's size (51,511 cases each) gave a baseline
        # of 16.2 MiB and then a comparison of 33.0 MiB, which holds each check's result for the original and for
        # the candidate. A comparison was read with the 32 MiB of every record then, so the baseline's results
        # were held to what fits twice in that: two of the three gave their cases up when it was captured.
        # A comparison has a bound of its own now, and the capture holds the results to the baseline's.
        import copy
        from nanolize import records
        ran = [self.reported("version", 51_513, parallel_safe=True), self.reported("specifiers", 51_511),
               self.reported("markers", 51_512)]
        for limit in (None, verification.MAX_BASELINE_BYTES):
            self.assertEqual(verification.keep_records_readable(copy.deepcopy(ran), limit=limit), ran)  # all three keep their cases
        size, record = self.comparison(ran)
        self.assertEqual((len(record["checks"]), 32 < size < 34), (3, True), size)
        # The comparison is read back also where the candidate fails every case while importing: its side then
        # lists every identifier again. It is the most that these results can make of a comparison.
        flood = [{**item, "module_failures": list(item["case_status"])} for item in ran]
        size, record = self.comparison(ran, flood)
        self.assertEqual((len(record["checks"]), 40 < size < 3 * 16.2), (3, True), size)
        # What a baseline can hold makes no comparison beyond the bound a job holds one to: three times the
        # baseline (its results twice and their identifiers once more, its scope evidence, the files of its
        # snapshot) and the plan, a record itself.
        self.assertLessEqual(3 * verification.MAX_BASELINE_BYTES + records.MAX_RECORD_BYTES,
                             records.MAX_COMPARISON_BYTES - verification._COMPARISON_MARGIN)
        # The record of the owner's checks holds each result once, as a baseline does: none gives up.
        with patch.object(verification, "_run_check", side_effect=copy.deepcopy(ran)):
            each = verification.run_each(self.root, [{"name": item["name"], "argv": ["pytest"], "timeout": 30} for item in ran])
        self.assertEqual(each, ran)
        # Six such checks are 32.4 MiB: a baseline that could not be read again, and that was refused where it
        # is written. One of them gives its cases up, the one that frees the least, and the baseline is written.
        six = ran + [self.reported("tags", 51_514), self.reported("utils", 51_515), self.reported("metadata", 51_516)]
        kept = verification.keep_records_readable(copy.deepcopy(six), limit=verification.MAX_BASELINE_BYTES)
        self.assertEqual([(item["name"], item.get("case_evidence_reason")) for item in kept if "case_status" not in item],
                         [("specifiers", "records_too_large")])
        self.assertEqual(kept[1], {"name": "specifiers", "status": "passed", "exit_code": 0,
                                   "case_evidence": "unavailable", "case_evidence_reason": "records_too_large"})
        self.assertEqual([item for index, item in enumerate(kept) if index != 1], [item for index, item in enumerate(six) if index != 1])
        path = self.root / "baseline.json"
        verification.write_sealed(path, {"results": kept})
        self.assertLess(path.stat().st_size, verification.MAX_BASELINE_BYTES)
        with self.assertRaisesRegex(ValueError, "it was not written"):
            verification.write_sealed(self.root / "whole.json", {"results": six})
        # What else the baseline holds counts: with 6 MiB beside them the five that fitted do not.
        five = verification.keep_records_readable(copy.deepcopy(six[:5]), beside=lambda: 6 * 2 ** 20, limit=verification.MAX_BASELINE_BYTES)
        self.assertEqual([item["name"] for item in five if "case_status" not in item], ["specifiers"])
        self.assertEqual(verification.keep_records_readable(copy.deepcopy(six[:5]), limit=verification.MAX_BASELINE_BYTES), six[:5])

    def test_the_capture_measures_the_results_beside_everything_else_the_baseline_holds(self):
        # The bound is the baseline's own, and what is beside the results is what the baseline is written with:
        # what the capture freezes (5.6 MiB of snapshot in a real baseline of 17 MiB) and a reserve for the
        # validity that is assessed afterwards. The measure is taken only where a report could give its cases up.
        seen, real = {}, verification.keep_records_readable

        def measured(results, beside=0, limit=None):
            seen.update(beside=beside(), limit=limit)
            return real(results, beside, limit)
        with patch.object(verification, "keep_records_readable", measured):
            baseline = self.baseline()
        path = Path(baseline["baseline_path"])
        record = json.loads(path.read_text())
        frozen = sum(verification._record_bytes(record[key]) for key in (
            "snapshot", "checks", "verification_inputs", "environment", "environment_variables"))
        self.assertEqual((seen["limit"], seen["beside"]), (verification.MAX_BASELINE_BYTES, frozen + verification._BASELINE_RESERVE))
        self.assertLess(path.stat().st_size, sum(map(verification._record_bytes, record["results"])) + seen["beside"])

    def test_which_report_gives_its_cases_up_and_what_a_candidates_run_is_told(self):
        import copy
        # Reports within what was always read (here: up to 20 cases), and four beyond it.
        ran = [self.reported("old-a", 20), self.reported("old-b", 15), self.reported("p", 30), self.reported("q", 30),
               self.reported("r", 60, module_failures=["t"], case_errors={"t": {"type": "ValueError"}},
                             case_assertions={"t": ["assert 1 == 2"]}, docstring_examples={"t": "0" * 64}, parallel_safe=True),
               self.reported("s", 90), {"name": "plain", "status": "passed", "exit_code": 0}]
        whole = [verification._record_bytes(item) for item in ran]
        bare = verification._record_bytes({"name": "p", "status": "passed", "exit_code": 0})
        frees = {name: whole[index + 2] - bare for index, name in enumerate("pqrs")}  # what its case evidence frees

        def given_up(room, beside=0, named=False):
            # The bound is the one of a record of runs, or the one its caller names (a baseline's).
            with patch.object(verification, "ALWAYS_KEPT_CASES", 20), patch.object(verification, "_RECORD_MARGIN", 0), \
                    patch.object(verification, "MAX_RECORD_BYTES", -1 if named else room):
                kept = verification.keep_records_readable(copy.deepcopy(ran), beside=beside, **({"limit": room} if named else {}))
            return [item["name"] for item in kept if item.get("case_evidence_reason") == "records_too_large"]

        full = sum(whole)
        for named in (False, True):
            self.assertEqual(given_up(full, named=named), [])  # the results fit: nothing changes
            # The smallest that suffices alone; of two alike the first by name. What is beside counts, measured
            # only now that a report could give its cases up.
            self.assertEqual(given_up(full, beside=1, named=named), ["p"])
            self.assertEqual(given_up(full, beside=lambda: 1, named=named), ["p"])
            self.assertEqual(given_up(full - frees["p"] - 1, named=named), ["r"])  # a small one no longer suffices: the next that does
            self.assertEqual(given_up(full - frees["r"] - 1, named=named), ["s"])
            # None suffices alone: the largest goes, and what is left over is asked the same way.
            self.assertEqual(given_up(full - frees["s"] - 1, named=named), ["p", "s"])
            self.assertEqual(given_up(full - (frees["s"] + frees["r"]) - 1, named=named), ["p", "r", "s"])
            # A report that was always read never gives its cases up, however little room there is: with all the
            # others gone the record is what it was before larger reports were read.
            self.assertEqual(given_up(0, named=named), ["p", "q", "r", "s"])
        # A report is beyond what was always read by its cases or by the bytes of their identifiers.
        with patch.object(verification, "ALWAYS_KEPT_CASE_BYTES", 15 * 87), patch.object(verification, "MAX_RECORD_BYTES", 0):
            kept = verification.keep_records_readable(copy.deepcopy(ran[:2]))
        self.assertEqual([item.get("case_evidence_reason") for item in kept], ["records_too_large", None])
        self.assertEqual((verification.ALWAYS_KEPT_CASES, verification.ALWAYS_KEPT_CASE_BYTES), (20_000, 2 * 1024 * 1024))
        # Everything read from the report goes, as for a report that was not read, and the mark of a check
        # that private copies may run.
        with patch.object(verification, "ALWAYS_KEPT_CASES", 20), patch.object(verification, "MAX_RECORD_BYTES", 0):
            shed = verification.keep_records_readable(copy.deepcopy(ran))[4]
        self.assertEqual(shed, {"name": "r", "status": "passed", "exit_code": 0, "case_evidence": "unavailable",
                                "case_evidence_reason": "records_too_large"})
        # A candidate's run of such a check is told not to keep its cases either, so that both sides are judged
        # alike; no other check of a candidate's run gives anything up.
        checks = [{"name": item["name"], "argv": ["pytest"], "timeout": 30} for item in ran]
        told = verification.as_candidate(checks, [*ran[:4], shed, *ran[5:]])
        self.assertEqual([check.get("_case_evidence") for check in told], [None, None, None, None, "off", None, None])
        with patch.object(verification, "_run_checks_here", return_value=copy.deepcopy(ran)), \
                patch.object(verification, "MAX_RECORD_BYTES", 0):
            self.assertEqual(verification._run_checks(self.root, checks, {}), ran)

    def test_a_baseline_too_large_to_be_read_again_is_not_written(self):
        # A baseline was written whatever its size and read with a bound: one above it could be captured and
        # never verified against. It is refused where it would be written, and nothing is left there.
        output = self.root / "baseline.json"
        with patch.object(verification, "MAX_BASELINE_BYTES", 2000):
            with self.assertRaisesRegex(ValueError, r"^Baseline record is \d+\.\d MiB, more than the \S+ MiB a baseline "
                                                    r"is read with; it was not written\.$"):
                self.baseline(output=output)
        self.assertEqual(sorted(path.name for path in self.root.iterdir()), ["app.py", "tests"])
        # A record at the bound is written, and is read with that bound.
        captured = self.baseline(output=output)
        size = output.stat().st_size
        other = self.root / "other.json"
        with patch.object(verification, "MAX_BASELINE_BYTES", size):
            record = verification.read_sealed(output)
            verification.write_sealed(other, {key: value for key, value in record.items() if key != "integrity"})
            self.assertEqual(verification.read_sealed(other), record)
        self.assertEqual(record["baseline_id"], captured["baseline_id"])
        with patch.object(verification, "MAX_BASELINE_BYTES", size - 1):
            with self.assertRaisesRegex(ValueError, "exceeds its size bound"):
                verification.read_sealed(output)
            with self.assertRaisesRegex(ValueError, "it was not written"):
                verification.write_sealed(self.root / "third.json", {key: value for key, value in record.items()
                                                                     if key != "integrity"})
        self.assertFalse((self.root / "third.json").exists())
        # The checks that report the most test cases are named, most first, three at most.
        results = [{"name": name, "status": "passed", "case_status": dict.fromkeys(map(str, range(count)), "passed")}
                   for name, count in (("few", 2), ("version", 9), ("none", 0), ("markers", 5), ("tags", 3))]
        with patch.object(verification, "MAX_BASELINE_BYTES", 100):
            with self.assertRaisesRegex(ValueError, r"The checks that report the most test cases: version \(9\), "
                                                    r"markers \(5\), tags \(3\)\. Split such a check into checks "
                                                    r"that each report fewer cases"):
                verification.write_sealed(self.root / "third.json", {"results": results + [{"name": "not-run"}]})

    def test_falsey_regression_fails_original_tests(self):
        baseline = self.baseline()
        self.app.write_text(
            "def read(config, key, default):\n    return config.get(key) or default\n"
        )
        result = self.verify(baseline)
        self.assertEqual(result["status"], "regressed")
        self.assertEqual(result["checks"][0]["status"], "regressed")
        self.assertIn("AssertionError", result["checks"][0]["current"]["stderr"])

    def test_output_comparison_detects_both_streams_and_preserves_stdin(self):
        check = self.check(
            "from pathlib import Path; import sys; print(sys.stdin.read()); print(Path('answer.txt').read_text(), file=sys.stderr)",
            compare="output",
            stdin="中文\nline two\n",
        )
        (self.root / "answer.txt").write_text("before")
        baseline = self.baseline([check])
        self.assertEqual(baseline["checks"][0]["stdout"], "中文\nline two\n\n")
        (self.root / "answer.txt").write_text("after")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "regressed")
        self.assertEqual(result["checks"][0]["current"]["exit_code"], 0)
        check = self.check(
            "from pathlib import Path; print(Path('answer.txt').read_text())", compare="output"
        )
        baseline = self.baseline([check])
        (self.root / "answer.txt").write_text("third")
        self.assertEqual(self.verify(baseline)["status"], "regressed")

    def test_exit_comparison_does_not_require_identical_output(self):
        (self.root / "answer.txt").write_text("before")
        baseline = self.baseline(
            [self.check("from pathlib import Path; print(Path('answer.txt').read_text())")]
        )
        (self.root / "answer.txt").write_text("after")
        self.assertEqual(self.verify(baseline)["status"], "checks_passed")

    def test_modified_or_deleted_original_tests_cannot_claim_pass(self):
        baseline = self.baseline()
        contract = self.root / "tests/test_contract.py"
        for action in ["modify", "delete"]:
            with self.subTest(action=action):
                if action == "modify":
                    contract.write_text("# Original falsey tests removed.\n")
                else:
                    contract.unlink()
                result = self.verify(baseline)
                self.assertEqual(result["status"], "unverified")
                self.assertIn("original_tests_changed", self.codes(result))

    def test_adding_tests_is_allowed(self):
        baseline = self.baseline()
        (self.root / "tests/test_additional.py").write_text(
            "import unittest\nclass Additional(unittest.TestCase):\n    def test_extra(self): self.assertTrue(True)\n"
        )
        self.assertEqual(self.verify(baseline)["status"], "checks_passed")

    def test_an_added_conftest_cannot_claim_pass(self):
        # Before: a candidate that broke the code and added a conftest.py that skips every original test
        # was checks_passed with no issue, since pytest exits 0 for "2 skipped".
        baseline = self.baseline()
        for place in ["conftest.py", "tests/conftest.py"]:
            with self.subTest(place=place):
                added = self.root / place
                added.write_text("import pytest\n\n\ndef pytest_collection_modifyitems(items):\n"
                                 "    for item in items:\n        item.add_marker(pytest.mark.skip(reason='later'))\n")
                result = self.verify(baseline)
                added.unlink()
                self.assertEqual(result["status"], "unverified")
                issue, = [item for item in result["issues"] if item["code"] == "original_tests_changed"]
                self.assertEqual(issue["paths"], [place])

    def test_narrow_scope_still_freezes_tests_and_dependency_inputs(self):
        (self.root / "requirements.txt").write_text("example==1\n")
        baseline = self.baseline(scope="app.py")
        payload = json.loads(Path(baseline["baseline_path"]).read_text())
        self.assertEqual(payload["requested_scope"], "app.py")
        self.assertEqual(payload["snapshot"]["scope"], ".")
        self.assertIn("tests/test_contract.py", payload["snapshot"]["files"])
        (self.root / "requirements.txt").write_text("example==2\n")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("dependencies_changed", self.codes(result))
        self.assertIn("requirements.txt", result["scope_violations"])

    def test_out_of_scope_source_changes_are_unverified_but_new_tests_allowed(self):
        (self.root / "another.py").write_text("value = 1\n")
        baseline = self.baseline(scope="app.py")
        self.app.write_text(
            "def read(config, key, default):\n    return config.get(key, default)\n"
        )
        (self.root / "tests/test_additional.py").write_text(
            "# Additional test inputs may be added outside scope.\n"
        )
        self.assertEqual(self.verify(baseline)["status"], "checks_passed")
        (self.root / "another.py").write_text("value = 2\n")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["scope_violations"], ["another.py"])

    def test_scope_cannot_escape_repository(self):
        with self.assertRaises(ValueError):
            self.baseline(scope="..")

    def test_custom_baseline_path_is_not_counted_as_out_of_scope_source_change(self):
        baseline = self.baseline(scope="app.py", output="baseline.json")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "checks_passed")
        self.assertNotIn("baseline.json", result["changes"]["files"])

    def test_output_never_overwrites_existing_files(self):
        path = self.root / "existing.json"
        path.write_text('{"important":"data"}')
        with patch.object(
            verification, "_run_check", side_effect=AssertionError("must reject before execution")
        ):
            with self.assertRaisesRegex(ValueError, "already exists"):
                self.baseline(output=path)
        self.assertEqual(path.read_text(), '{"important":"data"}')

    def test_check_created_destination_is_never_overwritten(self):
        check = self.check(
            "from pathlib import Path; Path('baseline.json').write_text('created by check')"
        )
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.baseline([check], output="baseline.json")
        self.assertEqual((self.root / "baseline.json").read_text(), "created by check")

    def test_exit_mode_freezes_local_verification_script_before_execution(self):
        script = self.root / "check.py"
        script.write_text("from app import read\nassert read({'x': 0}, 'x', 9) == 0\n")
        baseline = self.baseline([{"name": "script", "argv": [sys.executable, "-B", "check.py"]}])
        script.write_text(
            "from pathlib import Path\nPath('weakened-check-was-run').write_text('bad')\n"
        )
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("verification_inputs_changed", self.codes(result))
        self.assertEqual(result["checks"][0]["current"]["status"], "not_run")
        self.assertFalse((self.root / "weakened-check-was-run").exists())

    def test_exit_mode_freezes_local_python_module(self):
        script = self.root / "checker.py"
        script.write_text("from app import read\nassert read({'x': False}, 'x', 9) is False\n")
        baseline = self.baseline(
            [{"name": "module", "argv": [sys.executable, "-B", "-m", "checker"]}]
        )
        script.write_text("pass\n")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("verification_inputs_changed", self.codes(result))

    def test_output_mode_application_script_remains_editable(self):
        script = self.root / "program.py"
        script.write_text("print('before')\n")
        baseline = self.baseline(
            [
                {
                    "name": "application",
                    "argv": [sys.executable, "-B", "program.py"],
                    "compare": "output",
                }
            ]
        )
        script.write_text("print('after')\n")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "regressed")
        self.assertNotIn("verification_inputs_changed", self.codes(result))

    def test_explicit_input_directory_fixes_its_file_set(self):
        fixtures = self.root / "fixtures"
        fixtures.mkdir()
        (fixtures / "a.txt").write_text("original")
        baseline = self.baseline([self.check("print('ok')", inputs=["fixtures"])])
        (fixtures / "b.txt").write_text("new verification input")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("verification_inputs_changed", self.codes(result))

    def test_explicit_inputs_must_exist_inside_root_without_symlinks(self):
        (self.root / "linked.py").symlink_to(self.app)
        for value in ["missing.txt", "..", "linked.py", str(self.root.parent)]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.baseline([self.check("print('ok')", inputs=[value])])

    def test_dependency_change_is_unverified(self):
        dependency = self.root / "requirements.txt"
        dependency.write_text("example==1\n")
        baseline = self.baseline()
        dependency.write_text("example==2\n")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("dependencies_changed", self.codes(result))

    def test_new_dependency_inputs_are_also_unverified(self):
        baseline = self.baseline()
        (self.root / "requirements.txt").write_text("new-dependency==1\n")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("dependencies_changed", self.codes(result))

    def test_original_contract_change_is_unverified_when_checks_pass(self):
        baseline = self.baseline([self.check("print('limited check')")])
        self.app.write_text(
            "def read(config, key, default=None):\n    return config.get(key, default)\n"
        )
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("public_contracts_changed", self.codes(result))
        self.assertIn("app.py:read", result["changes"]["public_contracts"])

    def test_preexisting_failure_never_becomes_a_success_claim(self):
        baseline = self.baseline([self.check("raise SystemExit(7)")])
        self.assertEqual(baseline["verification_status"], "unverified")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertEqual(result["checks"][0]["status"], "preexisting_failure")
        self.assertIn("preexisting_failure", self.codes(result))
        # The failed check is attributed by name, so no consumer parses issue text.
        issue = next(i for i in baseline["issues"] if i["code"] == "preexisting_failure")
        self.assertEqual(issue["checks"], ["case"])

    def test_missing_executable_is_recorded_as_execution_failure(self):
        baseline = self.baseline(
            [{"name": "missing executable", "argv": [str(self.root / "not-an-executable")]}]
        )
        self.assertEqual(baseline["checks"][0]["status"], "execution_failed")
        self.assertIsNone(baseline["checks"][0]["exit_code"])
        self.assertEqual(self.verify(baseline)["status"], "unverified")

    def test_digest_tampering_is_rejected_before_any_execution(self):
        baseline = self.baseline()
        location = Path(baseline["baseline_path"])
        body = json.loads(location.read_text())
        body["checks"][0]["argv"] = [sys.executable, "-c", "raise Exception('must not run')"]
        location.write_text(json.dumps(body))
        with patch.object(
            verification,
            "_run_check",
            side_effect=AssertionError("executed untrusted edited baseline"),
        ):
            with self.assertRaisesRegex(ValueError, "integrity"):
                self.verify(baseline)

    def test_execution_requires_explicit_true(self):
        with self.assertRaises(PermissionError):
            verification.capture_baseline(self.root, self.checks)
        baseline = self.baseline()
        for value in [False, "yes", 1, None]:
            with self.subTest(value=value), self.assertRaises(PermissionError):
                verification.verify_repository(
                    self.root, baseline["baseline_path"], allow_execution=value
                )

    def test_checks_are_explicit_nonempty_validated_argv_specs(self):
        invalid = [
            [],
            None,
            ["pytest"],
            [{"name": "case", "argv": "python -m unittest"}],
            [{"name": "case", "argv": []}],
            [self.check("pass", timeout=0)],
            [self.check("pass", timeout=3601)],
            [self.check("pass", timeout=True)],
            [self.check("pass", timeout=float("nan"))],
            [self.check("pass", compare=[])],
            [self.check("pass", compare="custom")],
            [self.check("pass", shell=True)],
            [self.check("pass"), self.check("pass")],
        ]
        for value in invalid:
            with self.subTest(checks=value), self.assertRaises(ValueError):
                verification.capture_baseline(self.root, value, allow_execution=True)

    def test_cwd_is_repository_and_shell_metacharacters_are_literal(self):
        argument = "; touch SHOULD_NOT_EXIST; $(echo bad) 中文"
        check = {
            "name": "argv",
            "argv": [
                sys.executable,
                "-B",
                "-c",
                "import os,sys; print(os.getcwd()); print(sys.argv[1])",
                argument,
            ],
            "compare": "output",
        }
        baseline = self.baseline([check])
        self.assertEqual(baseline["checks"][0]["stdout"], str(self.root) + "\n" + argument + "\n")
        self.assertFalse((self.root / "SHOULD_NOT_EXIST").exists())

    def test_output_is_bounded_and_cannot_be_a_passing_baseline(self):
        # Output comparisons need complete output; exit-only checks keep running
        # (see OutputBoundTests).
        baseline = self.baseline(
            [self.check("import sys; sys.stdout.write('x'*1000000); sys.stderr.write('y'*1000000)",
                        compare="output")]
        )
        result = baseline["checks"][0]
        self.assertEqual(result["status"], "output_limit_exceeded")
        self.assertTrue(result["output_truncated"])
        self.assertLessEqual(
            len(result["stdout"].encode()) + len(result["stderr"].encode()),
            verification.MAX_OUTPUT_BYTES,
        )
        self.assertEqual(baseline["verification_status"], "unverified")

    @unittest.skipUnless(os.name == "posix", "POSIX process group cleanup")
    def test_descendants_holding_output_are_killed_once_the_parent_passes(self):
        marker = self.root / "descendant-was-not-killed.txt"
        child = "from pathlib import Path; import time; time.sleep(0.8); Path('descendant-was-not-killed.txt').write_text('bad')"
        parent = (
            "import subprocess,sys; subprocess.Popen([sys.executable,'-B','-c',"
            + repr(child)
            + "]); print('parent done')"
        )
        started = time.monotonic()
        baseline = self.baseline([self.check(parent, timeout=0.15)])
        # The parent finished successfully; its status is the result. The child
        # still holding the output pipe is killed with the process group.
        self.assertEqual(baseline["checks"][0]["status"], "passed")
        self.assertEqual(baseline["checks"][0]["exit_code"], 0)
        self.assertEqual(baseline["checks"][0].get("descendants_held_output", False), not ends_with_its_main_process())
        self.assertLess(time.monotonic() - started, 2)
        time.sleep(0.9)
        self.assertFalse(marker.exists())

    def test_check_modifying_source_is_unverified(self):
        baseline = self.baseline(
            [
                self.check(
                    "from pathlib import Path; p=Path('app.py'); p.write_text(p.read_text()+'\\n# changed by check\\n')"
                )
            ]
        )
        self.assertEqual(baseline["verification_status"], "unverified")
        self.assertIn("checks_modified_inputs", self.codes(baseline))
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("checks_modified_inputs", self.codes(result))

    def test_environment_change_is_unverified(self):
        baseline = self.baseline()
        actual = verification._environment(self.root, verification._checks(self.checks))
        actual["platform"]["release"] = "different-environment"
        with patch.object(verification, "_environment", return_value=actual):
            result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("environment_changed", self.codes(result))

    def test_incomplete_snapshot_is_unverified(self):
        # Broken Python remains visible in the source inventory but cannot have
        # its API surface inspected; an unrelated passing check proves little.
        (self.root / "unsupported.py").write_text("def broken(\n")
        baseline = self.baseline([self.check("print('ok')")])
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("incomplete_snapshot", self.codes(result))

    def test_baseline_cannot_be_reused_for_unrelated_repository(self):
        baseline = self.baseline()
        unrelated = self.root / "unrelated"
        unrelated.mkdir()
        with self.assertRaisesRegex(ValueError, "different repository"):
            verification.verify_repository(
                unrelated, baseline["baseline_path"], allow_execution=True
            )

    @unittest.skipUnless(shutil.which("git"), "Git worktree comparison")
    def test_baseline_can_be_used_from_another_worktree_of_same_repository(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

        git("init", "-q")
        git("add", "app.py", "tests")
        git(
            "-c",
            "user.name=nanolize Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        baseline = self.baseline()
        other = self.root.parent / (self.root.name + "-worktree")
        git("worktree", "add", "--detach", str(other), "HEAD")
        self.addCleanup(lambda: git("worktree", "remove", "--force", str(other)))
        (other / "app.py").write_text(
            "def read(config, key, default):\n    return config.get(key, default)\n"
        )
        result = verification.verify_repository(
            other, baseline["baseline_path"], allow_execution=True
        )
        self.assertEqual(result["status"], "checks_passed")

    @unittest.skipUnless(shutil.which("git"), "Git worktree comparison")
    def test_other_worktree_never_runs_checks_bound_to_original_absolute_path(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.root), *args], check=True, capture_output=True)

        script = self.root / "check.py"
        script.write_text("from app import read\nassert read({'x': 0}, 'x', 9) == 0\n")
        git("init", "-q")
        git("add", "app.py", "tests", "check.py")
        git(
            "-c",
            "user.name=nanolize Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        )
        other = self.root.parent / (self.root.name + "-worktree")
        git("worktree", "add", "--detach", str(other), "HEAD")
        self.addCleanup(lambda: git("worktree", "remove", "--force", str(other)))
        (other / "app.py").write_text("def read(config, key, default):\n    return 999\n")
        checks = [
            {"name": "absolute script", "argv": [sys.executable, "-B", str(script)]},
            self.check(
                "import runpy,sys; read=runpy.run_path(sys.stdin.read())['read']; assert read({'x':0}, 'x', 9)==0",
                stdin=str(self.app),
            ),
        ]
        for check in checks:
            with self.subTest(check=check["name"]):
                baseline = self.baseline([check])
                result = verification.verify_repository(
                    other, baseline["baseline_path"], allow_execution=True
                )
                self.assertEqual(result["status"], "unverified")
                self.assertIn("checks_not_run", self.codes(result))
                self.assertEqual(result["checks"][0]["current"]["status"], "not_run")
                self.assertEqual(
                    result["checks"][0]["current"]["reason"], "original_repository_reference"
                )


    def break_app(self):
        self.app.write_text("def read(config, key, default):\n    return config.get(key) or default\n")

    def git(self, *arguments):
        subprocess.run(["git", "-C", str(self.root), "-c", "user.name=nanolize Test", "-c",
                        "user.email=test@example.invalid", *arguments], check=True, capture_output=True)

    def test_candidate_launcher_shadowing_is_reported_by_path(self):
        baseline = self.baseline()
        self.break_app()
        self.assertEqual(self.verify(baseline)["status"], "regressed")
        (self.root / "unittest.py").write_text("")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        issue = next(i for i in result["issues"] if i["code"] == "import_shadowing")
        self.assertEqual(issue["paths"], ["unittest.py"])

    def test_program_arguments_and_repository_pth_files_are_not_shadowing(self):
        # "-m fast" belongs to the program, and Python never processes .pth files
        # outside site directories.
        check = self.check("import sys; assert sys.argv[1:] == ['-m', 'fast']")
        check["argv"] += ["-m", "fast"]
        baseline = self.baseline([check])
        (self.root / "fast.py").write_text("SPEED = 1\n")
        (self.root / "paths.pth").write_text("import os\n")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "checks_passed", result["issues"])
        self.assertIsNone(verification.import_identity("paths.pth", {"."}))
        self.assertEqual(verification.import_identity("lib/site-packages/x.pth", {"lib/site-packages"}),
                         "lib/site-packages/x.pth")

    def test_launched_modules_of_python_checks_are_protected(self):
        with tempfile.TemporaryDirectory() as external:
            Path(external, "runner_tool.py").write_text("import unittest\nunittest.main(module=None, argv=['x', 'discover', '-s', 'tests', '-q'])\n")
            # The tool lies in the machine's temporary directory, which a check that runs confined does not see.
            checks = [{"name": "tool", "argv": [sys.executable, "-B", "-m", "runner_tool"],
                       "env": {"PYTHONPATH": external}, "sandbox": "none"}]
            baseline = self.baseline(checks)
            self.assertEqual(baseline["verification_status"], "ready", baseline["issues"])
            self.break_app()
            (self.root / "runner_tool.py").write_text("")
            result = self.verify(baseline)
        issue = next(i for i in result["issues"] if i["code"] == "import_shadowing")
        self.assertEqual(issue["paths"], ["runner_tool.py"])

    @unittest.skipUnless(shutil.which("make") and os.name == "posix", "make")
    def test_launcher_configuration_cannot_change_added_or_removed(self):
        recipe = "test:\n\t" + sys.executable + " -B -m unittest discover -s tests -q\n"
        (self.root / "Makefile").write_text(recipe)
        baseline = self.baseline([{"name": "make test", "argv": ["make", "-s", "test"]}])
        self.assertEqual(baseline["verification_status"], "ready", baseline["issues"])
        self.break_app()
        self.assertEqual(self.verify(baseline)["checks"][0]["status"], "regressed")
        (self.root / "Makefile").write_text("test:\n\t@true\n")
        result = self.verify(baseline)
        self.assertEqual(result["status"], "unverified")
        issue = next(i for i in result["issues"] if i["code"] == "launcher_config_changed")
        self.assertEqual(issue["paths"], ["Makefile"])
        (self.root / "Makefile").write_text(recipe)
        (self.root / "GNUmakefile").write_text("test:\n\t@true\n")  # make prefers it
        issue = next(i for i in self.verify(baseline)["issues"] if i["code"] == "launcher_config_changed")
        self.assertEqual(issue["paths"], ["GNUmakefile"])
        self.assertEqual(verification.launcher_config_paths(
            {"name": "x", "argv": ["make", "-C", "sub", "-f", "ci.mk"]}), {"sub/ci.mk"})
        self.assertEqual(verification.launcher_config_paths(
            {"name": "x", "argv": [sys.executable, "-m", "tox", "-c", "ci"]}),
            {"ci/tox.ini", "ci/tox.toml"})
        # Shared files are never frozen whole: their tox and npm sections are owned instead.
        self.assertEqual(verification.launcher_config_paths({"name": "x", "argv": ["tox"]}),
                         {"tox.ini", "tox.toml"})
        self.assertEqual(verification.launcher_config_paths({"name": "x", "argv": ["npm", "test"]}),
                         {".npmrc"})
        self.assertEqual(verification.launcher_config_paths({"name": "x", "argv": ["git", "-C", "x"]}), set())

    def test_launcher_sections_of_shared_files_are_frozen_but_the_rest_is_editable(self):
        files = {
            "pyproject.toml": ('[project]\nname = "app"\n\n[tool.tox]\nrequires = ["tox>=4"]\n',
                               '[project]\nname = "renamed"\n\n[tool.tox]\nrequires = ["tox>=4"]\n',
                               '[project]\nname = "app"\n\n[tool.tox]\nrequires = ["tox>=3"]\n'),
            "setup.cfg": ("[metadata]\nname = app\n\n[tox:tox]\nenvlist = py\n\n[testenv]\ncommands = pytest\n",
                          "[metadata]\nname = renamed\n\n[tox:tox]\nenvlist = py\n\n[testenv]\ncommands = pytest\n",
                          "[metadata]\nname = app\n\n[tox:tox]\nenvlist = py\n\n[testenv]\ncommands = true\n"),
            "package.json": ('{"name": "app", "scripts": {"test": "node test.js"}}\n',
                             '{"name": "renamed", "scripts": {"test": "node test.js"}}\n',
                             '{"name": "app", "scripts": {"test": "true"}}\n'),
        }
        for name, (original, edited, relaunched) in files.items():
            with self.subTest(name=name):
                path = self.root / name
                path.write_text(original)
                baseline = self.baseline([{"name": "tox", "argv": ["tox"]}, *self.checks])
                path.write_text(edited)
                self.assertFalse({"test_runner_config_changed", "launcher_config_changed"}
                                 & self.codes(self.verify(baseline)))
                path.write_text(relaunched)
                issue = next(i for i in self.verify(baseline)["issues"]
                             if i["code"] == "test_runner_config_changed")
                self.assertEqual(issue["paths"], [name])
                path.unlink()

    def test_ignored_runner_settings_are_frozen_too(self):
        self.git("init", "-q")
        (self.root / ".gitignore").write_text("local.cfg\n")
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        baseline = self.baseline()
        (self.root / ".gitignore").write_text("local.cfg\npytest.ini\n")
        (self.root / "pytest.ini").write_text("[pytest]\naddopts = --deselect tests\n")
        result = self.verify(baseline)
        issue = next(i for i in result["issues"] if i["code"] == "test_runner_config_changed")
        self.assertEqual(issue["paths"], ["pytest.ini"])

    def test_late_output_of_an_output_check_is_incomplete_not_compared(self):
        script = ("import pathlib, subprocess, sys\nprint('start', flush=True)\n"
                  "if pathlib.Path('late-writer').exists():\n"
                  "    subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(2.5); print(9)'])\n")
        # As the account: where a check runs confined in a process namespace, what it started ends with
        # its main process and writes nothing later (the last lines of this test).
        late_writer = self.check(script, compare="output", sandbox="none")
        baseline = self.baseline([late_writer])
        self.assertEqual(baseline["verification_status"], "ready", baseline["issues"])
        (self.root / "late-writer").write_text("")
        result = self.verify(baseline)
        comparison = result["checks"][0]
        self.assertEqual(comparison["current"]["status"], "output_incomplete")
        self.assertEqual(comparison["current"]["exit_code"], 0)
        self.assertEqual(comparison["current"]["stdout"], "start\n")  # Same prefix as the baseline.
        self.assertEqual((comparison["status"], comparison["reason"]),
                         ("unverified", "verification_output_incomplete"))
        self.assertEqual(result["status"], "unverified")
        issue = next(i for i in result["issues"] if i["code"] == "verification_output_incomplete")
        self.assertEqual(issue["checks"], ["case"])
        # The same late writer during capture leaves no usable output oracle.
        late = self.baseline([late_writer])
        self.assertEqual(late["checks"][0]["status"], "output_incomplete")
        self.assertEqual(late["verification_status"], "unverified")
        if ends_with_its_main_process():
            confined = self.baseline([self.check(script, compare="output")])
            self.assertEqual((confined["checks"][0]["status"], confined["checks"][0]["stdout"]), ("passed", "start\n"))
            self.assertEqual(confined["verification_status"], "ready", confined["issues"])


@unittest.skipUnless(os.name == "posix", "POSIX process groups")
class ProcessCleanupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.marker = self.root / "descendant-survived"

    def child(self, delay):
        return (f"import time, pathlib; time.sleep({delay}); "
                f"pathlib.Path({str(self.marker)!r}).write_text('alive'); time.sleep(30)")

    def test_passing_check_leaves_no_background_descendants(self):
        parent = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', "
                  + repr(self.child(0.5)) + "], stdin=subprocess.DEVNULL, "
                  "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)")
        result = verification._run_check(
            self.root, {"name": "background", "argv": [sys.executable, "-c", parent], "timeout": 10})
        self.assertEqual(result["status"], "passed")
        time.sleep(1.2)
        self.assertFalse(self.marker.exists())

    def test_descendant_holding_output_does_not_turn_a_pass_into_a_timeout(self):
        parent = ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', "
                  + repr(self.child(3)) + "]); print('done')")
        started = time.monotonic()
        result = verification._run_check(
            self.root, {"name": "holder", "argv": [sys.executable, "-c", parent], "timeout": 6})
        elapsed = time.monotonic() - started
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result.get("descendants_held_output", False), not ends_with_its_main_process())
        self.assertEqual(result["stdout"], "done\n")
        self.assertLess(elapsed, 3)  # A short grace period, not the 6 s timeout.
        time.sleep(max(0, 3.6 - elapsed))
        self.assertFalse(self.marker.exists())

    def test_interrupted_check_kills_its_process_group(self):
        class Interrupted(Exception):
            pass

        def interrupt(signum, frame):
            raise Interrupted()

        previous = signal.signal(signal.SIGALRM, interrupt)
        self.addCleanup(signal.signal, signal.SIGALRM, previous)
        signal.setitimer(signal.ITIMER_REAL, 0.5)
        started = time.monotonic()
        with self.assertRaises(Interrupted):
            verification._run_check(self.root, {
                "name": "interrupted", "argv": [sys.executable, "-c", self.child(1.5)], "timeout": 10})
        signal.setitimer(signal.ITIMER_REAL, 0)
        time.sleep(max(0, 2.2 - (time.monotonic() - started)))
        self.assertFalse(self.marker.exists())


class OutputBoundTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_noisy_exit_check_keeps_running_and_records_truncation(self):
        script = "import sys; sys.stdout.write('x' * 1000000); sys.stderr.write('y' * 1000000)"
        for code, status in ((0, "passed"), (3, "failed")):
            with self.subTest(exit_code=code):
                result = verification._run_check(self.root, {
                    "name": "noisy", "compare": "exit", "timeout": 30,
                    "argv": [sys.executable, "-c", script + f"; raise SystemExit({code})"]})
                self.assertEqual(result["status"], status)
                self.assertEqual(result["exit_code"], code)
                self.assertTrue(result["output_truncated"])
                self.assertLessEqual(len(result["stdout"]) + len(result["stderr"]),
                                     verification.MAX_OUTPUT_BYTES)


class NondeterministicBaselineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_a_hash_seed_is_pinned_only_where_the_check_has_none(self):
        script = "import os; print(os.environ.get('PYTHONHASHSEED'))"

        def seed(**fields):
            return verification._run_check(self.root, {
                "name": "seed", "argv": [sys.executable, "-c", script], "timeout": 30, **fields})["stdout"]

        with patch.dict(os.environ):
            os.environ.pop("PYTHONHASHSEED", None)
            pinned, chosen = seed(), seed(env={"PYTHONHASHSEED": "7"})
            os.environ["PYTHONHASHSEED"] = "123"
            inherited, allowlisted = seed(), seed(env_allowlist=["PATH", "PYTHONHASHSEED"])
            restricted = seed(env_allowlist=["PATH"])
        self.assertEqual(pinned, "0\n")
        self.assertEqual(chosen, "7\n")
        self.assertEqual(inherited, "123\n")
        self.assertEqual(allowlisted, "123\n")
        self.assertEqual(restricted, "0\n")
        self.assertTrue(any("PYTHONHASHSEED=0" in item for item in verification.LIMITATIONS))

    def test_hash_seeds_are_recorded_per_result_and_compared_only_when_both_record_one(self):
        checks = [{"name": "case", "compare": "output", "argv": [sys.executable, "-c", "print(1)"]}]

        def verify():
            return verification.verify_repository(self.root, baseline["baseline_path"], allow_execution=True)

        with patch.dict(os.environ):
            os.environ["PYTHONHASHSEED"] = "5"
            baseline = verification.capture_baseline(self.root, checks, allow_execution=True)
            self.assertEqual(baseline["checks"][0]["hash_seed"], {"value": "5", "source": "inherited"})
            self.assertEqual(verify()["status"], "checks_passed")
            os.environ["PYTHONHASHSEED"] = "6"
            result = verify()
        # The seed is no environment fingerprint input: the change leaves only this check unverified.
        self.assertNotIn("environment_changed", {issue["code"] for issue in result["issues"]})
        self.assertEqual((result["checks"][0]["status"], result["checks"][0]["reason"]),
                         ("unverified", "hash_seed_changed"))
        issue = next(i for i in result["issues"] if i["code"] == "hash_seed_changed")
        self.assertEqual(issue["checks"], ["case"])
        self.assertEqual(result["status"], "unverified")
        current = {"status": "passed", "exit_code": 0, "hash_seed": {"value": "6", "source": "inherited"}}
        recorded = {"status": "passed", "exit_code": 0}
        self.assertEqual(verification.compare_result({"name": "x", "compare": "exit"}, recorded, current),
                         ("passed", None))

    def test_set_ordering_output_is_a_stable_baseline(self):
        checks = [{"name": "sets", "compare": "output",
                   "argv": [sys.executable, "-c", "print(set('abcdefghijklmnop'))"]}]
        with patch.dict(os.environ):
            os.environ.pop("PYTHONHASHSEED", None)
            baseline = verification.capture_baseline(self.root, checks, allow_execution=True)
            self.assertEqual(baseline["verification_status"], "ready", baseline["issues"])
            stability = baseline["checks"][0]["stability"]
            self.assertTrue(stability["output_stable"])
            self.assertEqual(stability["runs"], 2)
            result = verification.verify_repository(self.root, baseline["baseline_path"], allow_execution=True)
        self.assertEqual(result["status"], "checks_passed")

    def test_repeated_runs_take_other_hash_seeds_where_asked_and_the_seed_is_the_default(self):
        # A designed file's trial (leaf_test_design._trial) asks for it. Before: every repeated run had the first
        # run's seed, so a result that follows the order of a set repeated itself on the original, was accepted,
        # and then failed on a candidate that built the set otherwise.
        shown = "import os; print(os.environ['PYTHONHASHSEED'])"

        def repeated(script, vary, runs=3, **fields):
            check = {"name": "seed", "compare": "output", "argv": [sys.executable, "-c", script], "timeout": 30, **fields}
            first = verification._run_check(self.root, check)
            return first, verification._repeat_stability(self.root, check, first, runs, vary)

        with patch.dict(os.environ):
            os.environ.pop("PYTHONHASHSEED", None)
            first, plain = repeated(shown, False)
            _, varied = repeated(shown, True)
            _, chosen = repeated(shown, True, env={"PYTHONHASHSEED": "7"})
            _, ordered = repeated("print(set('abcdefghijklmnop'))", True)
            _, sorted_ = repeated("print(sorted(set('abcdefghijklmnop')))", True)
            _, exits = repeated("print(set('abcdefghijklmnop'))", True, compare="exit")
            _, many = repeated(shown, True, runs=10)
            os.environ["PYTHONHASHSEED"] = "5"
            _, inherited = repeated(shown, True)
        self.assertEqual(first["hash_seed"], {"value": "0", "source": "default"})
        # Without the request nothing is other than it was: the same seed, the same record.
        self.assertTrue(plain["output_stable"])
        self.assertNotIn("hash_seeds", plain)
        # With it each repeated run has a seed of its own, none of them the first run's, and the record names them.
        self.assertEqual((varied["runs"], varied["hash_seeds"]), (3, ["1", "2"]))
        self.assertEqual((varied["exit_stable"], varied["output_stable"]), (True, False))
        self.assertEqual([item["differs"] for item in varied["repeats"]], [["stdout"], ["stdout"]])
        self.assertEqual(many["hash_seeds"], [str(number) for number in range(1, 10)])
        self.assertNotIn(verification.HASH_SEED, verification.REPEAT_SEEDS)
        # A seed the check sets or inherits is the check's: it repeats under it, and nothing says otherwise.
        for kept in (chosen, inherited):
            self.assertTrue(kept["output_stable"])
            self.assertNotIn("hash_seeds", kept)
        # What the order of a set decides does not repeat; the same values sorted do, and so does a check
        # that is judged by how it ends.
        self.assertFalse(ordered["output_stable"])
        self.assertTrue(sorted_["output_stable"])
        self.assertTrue(exits["exit_stable"] and exits["output_stable"])

    def test_only_a_request_to_vary_reaches_the_repeated_runs_of_a_batch(self):
        shown = "import os; print(os.environ['PYTHONHASHSEED'])"
        check = {"name": "seed", "compare": "output", "argv": [sys.executable, "-c", shown], "timeout": 30}
        with patch.dict(os.environ):
            os.environ.pop("PYTHONHASHSEED", None)
            plain, = verification._run_checks(self.root, [check], {}, repeat_output=True)
            asked, = verification._run_checks(self.root, [check], {}, repeat_output=True, vary=True)
            light, = verification._run_checks(self.root, [{**check, "compare": "exit"}], {}, repeat_light=(3, 60), vary=True)
        self.assertEqual((plain["stdout"], asked["stdout"]), ("0\n", "0\n"))  # the first run is the result, under the default
        self.assertEqual(plain["hash_seed"], asked["hash_seed"])
        self.assertTrue(plain["stability"]["output_stable"])
        self.assertNotIn("hash_seeds", plain["stability"])
        self.assertEqual((asked["stability"]["output_stable"], asked["stability"]["hash_seeds"]), (False, ["1"]))
        self.assertEqual((light["stability"]["exit_stable"], light["stability"]["hash_seeds"]), (True, ["1", "2"]))

        class Remote:  # a batch sent to a node names the request only where there is one
            sent = []

            def call(self, function, seconds, **arguments):
                self.sent.append(arguments)
                return []

        with patch("nanolize.check_executor.remote", return_value=Remote()):
            verification._run_checks(self.root, [check], {}, repeat_output=True)
            verification._run_checks(self.root, [check], {}, repeat_output=True, vary=True)
        self.assertNotIn("vary", Remote.sent[0])
        self.assertIs(Remote.sent[1]["vary"], True)

    def test_a_baseline_of_the_originals_checks_repeats_under_the_one_seed(self):
        # Only a trial of designed files asks for other seeds: nobody can change an original check that does
        # not hold under them, and its comparisons run under the default seed.
        checks = [{"name": "sets", "compare": "output",
                   "argv": [sys.executable, "-c", "print(set('abcdefghijklmnop'))"]}]
        with patch.dict(os.environ):
            os.environ.pop("PYTHONHASHSEED", None)
            with patch.object(verification, "_repeat_stability", wraps=verification._repeat_stability) as repeat:
                verification.capture_baseline(self.root, checks, allow_execution=True)
        self.assertEqual([call.args[4:] for call in repeat.call_args_list], [(False,)])

    def test_flaky_baseline_never_becomes_a_repairable_failure(self):
        with tempfile.TemporaryDirectory() as state:
            counter = Path(state) / "runs"
            script = (f"from pathlib import Path; p = Path({str(counter)!r}); "
                      "n = int(p.read_text()) + 1 if p.exists() else 1; p.write_text(str(n)); "
                      "raise SystemExit(0 if n == 1 else 1)")
            # It counts its runs beside the tree, which only a check that runs as the account can.
            checks = [{"name": "flaky", "compare": "output", "argv": [sys.executable, "-c", script], "sandbox": "none"}]
            baseline = verification.capture_baseline(self.root, checks, allow_execution=True)
            issue = next(i for i in baseline["issues"] if i["code"] == "flaky_baseline_check")
            self.assertEqual(issue["checks"], ["flaky"])
            result = verification.verify_repository(
                self.root, baseline["baseline_path"], allow_execution=True)
        self.assertEqual(result["checks"][0]["status"], "unverified")
        self.assertEqual(result["checks"][0]["reason"], "flaky_baseline_check")
        plan = {"selection": {"kept": ["core"]},
                "manifest": {"checks": [{"name": "flaky", "capabilities": ["core"], "compare": "output"}]}}
        decision = classify_verification_failures(
            plan, {"issues": result["issues"], "checks": [{**result["checks"][0], "scope": "retained"}]})
        self.assertEqual(decision["failed_checks"], [])
        self.assertEqual((decision["unverified_checks"], [item["reason"] for item in decision["not_criteria"]]),
                         ([], ["flaky_on_original"]))  # no criterion: listed apart, and no gap

    def repeated(self, first, repeats, compare="exit"):
        """The stability record of a check whose first run gave ``first`` and whose repeats gave ``repeats``."""
        def run(**fields):
            return {"name": "check", "status": "passed", "exit_code": 0, "stdout_sha256": "a" * 64,
                    "stderr_sha256": "e" * 64, "duration_seconds": 0.1, **fields}
        with patch.object(verification, "_run_check", side_effect=[run(**fields) for fields in repeats]):
            return verification._repeat_stability(self.root, {"name": "check", "compare": compare}, run(**first),
                                                  runs=len(repeats) + 1)

    def test_every_repeated_run_is_kept_and_the_one_that_differed_says_how(self):
        # Field: a check ran pass, fail, pass on an original. The record said "not stable" and kept
        # only the last run, which was the same as the first: which run differed, and how, was lost.
        stability = self.repeated({}, [{"status": "failed", "exit_code": 1, "stdout_sha256": "b" * 64}, {}])
        self.assertEqual((stability["runs"], stability["exit_stable"], stability["output_stable"]), (3, False, False))
        self.assertEqual(stability["repeats"], [
            {"status": "failed", "exit_code": 1, "stdout_sha256": "b" * 64, "stderr_sha256": "e" * 64,
             "duration_seconds": 0.1, "differs": ["status", "exit_code"]},
            {"status": "passed", "exit_code": 0, "stdout_sha256": "a" * 64, "stderr_sha256": "e" * 64,
             "duration_seconds": 0.1}])
        # The last run stays where its readers look for it.
        self.assertEqual(stability["repeat"], {"status": "passed", "exit_code": 0, "stdout_sha256": "a" * 64,
                                               "stderr_sha256": "e" * 64, "duration_seconds": 0.1})

    def test_a_repeat_that_ended_before_its_process_did_keeps_why(self):
        stability = self.repeated({}, [{"status": "timed_out", "exit_code": None, "timeout_seconds": 30},
                                       {"status": "not_run", "exit_code": None, "reason": "excluded_by_owner"}])
        self.assertEqual([(entry["status"], entry.get("timeout_seconds"), entry.get("reason"), entry["differs"])
                          for entry in stability["repeats"]],
                         [("timed_out", 30, None, ["status", "exit_code"]),
                          ("not_run", None, "excluded_by_owner", ["status", "exit_code"])])

    def test_a_repeat_that_passes_with_other_cases_names_the_cases_that_changed(self):
        cases = {"t::case_%02d" % number: "passed" for number in range(30)}
        other = {**{name: "skipped" for name in sorted(cases)[:25]}, **{name: "passed" for name in sorted(cases)[25:29]},
                 "t::new": "passed"}  # 25 cases skipped, one not reported, one only the repeat reports
        stability = self.repeated({"case_status": cases}, [{"case_status": dict(cases)}, {"case_status": other}])
        same, changed = stability["repeats"]
        self.assertFalse(stability["exit_stable"])
        self.assertNotIn("differs", same)
        self.assertNotIn("changed_cases", same)
        self.assertEqual(changed["differs"], ["cases"])
        self.assertEqual(len(changed["changed_cases"]), 20)
        self.assertEqual(changed["changed_cases"][0], {"id": "t::case_00", "first": "passed", "repeat": "skipped"})
        self.assertEqual(changed["omitted_changed_cases"], 7)
        few = self.repeated({"case_status": {"t::a": "passed", "t::b": "passed"}},
                            [{"case_status": {"t::a": "passed", "t::c": "passed"}}])["repeats"][0]
        self.assertEqual(few["changed_cases"], [{"id": "t::b", "first": "passed", "repeat": None},
                                                {"id": "t::c", "first": None, "repeat": "passed"}])
        self.assertNotIn("omitted_changed_cases", few)

    def test_output_that_differs_between_runs_is_a_difference_only_of_an_output_check(self):
        printed = [{"stdout_sha256": "b" * 64, "stderr_sha256": "f" * 64}]
        output = self.repeated({}, printed, compare="output")
        self.assertEqual((output["exit_stable"], output["output_stable"]), (True, False))
        self.assertEqual(output["repeats"][0]["differs"], ["stdout", "stderr"])
        # An exit check may print a time or an address: its output is not what a candidate is compared with.
        exit_only = self.repeated({}, printed)
        self.assertEqual((exit_only["exit_stable"], exit_only["output_stable"]), (True, True))
        self.assertEqual(exit_only["repeats"], [{"status": "passed", "exit_code": 0, "stdout_sha256": "b" * 64,
                                                 "stderr_sha256": "f" * 64, "duration_seconds": 0.1}])

    def test_a_baseline_keeps_the_repeat_of_a_stable_check_without_a_difference(self):
        checks = [{"name": "stable", "compare": "output", "argv": [sys.executable, "-c", "print(1)"]}]
        baseline = verification.capture_baseline(self.root, checks, allow_execution=True)
        stability = baseline["checks"][0]["stability"]
        self.assertEqual((stability["runs"], len(stability["repeats"])), (2, 1))
        self.assertEqual({key: stability["repeats"][0][key] for key in ("status", "exit_code", "stdout_sha256")},
                         {key: baseline["checks"][0][key] for key in ("status", "exit_code", "stdout_sha256")})
        self.assertNotIn("differs", stability["repeats"][0])
        self.assertEqual(stability["repeats"][0], stability["repeat"])

    def test_a_baseline_keeps_the_failed_repeat_of_a_check_that_passed_first(self):
        with tempfile.TemporaryDirectory() as state:
            counter = Path(state) / "runs"
            script = (f"from pathlib import Path; p = Path({str(counter)!r}); "
                      "n = int(p.read_text()) + 1 if p.exists() else 1; p.write_text(str(n)); "
                      "raise SystemExit(0 if n == 1 else 1)")
            checks = [{"name": "flaky", "compare": "output", "argv": [sys.executable, "-c", script], "sandbox": "none"}]
            baseline = verification.capture_baseline(self.root, checks, allow_execution=True)
            stored = json.loads(Path(baseline["baseline_path"]).read_text())
        (repeat,) = stored["results"][0]["stability"]["repeats"]
        self.assertEqual((repeat["status"], repeat["exit_code"], repeat["differs"]), ("failed", 1, ["status", "exit_code"]))


class InterpreterProbeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "repository"
        self.root.mkdir()
        self.bin = Path(temporary.name) / "bin"
        self.bin.mkdir()
        self.counter = self.root / "probe-runs"  # in the tree: what a probe that runs confined still writes

    def fake_interpreter(self):
        python = self.bin / "python"
        metadata = {"executable": "fake", "sys_path": [],
                    "distributions": [{"name": "dist-%05d" % index, "version": "1.0", "location": "x" * 80}
                                      for index in range(4000)]}
        python.write_text(
            f"#!{sys.executable}\nimport json, pathlib, sys\n"
            f"counter = pathlib.Path({str(self.counter)!r})\n"
            "runs = int(counter.read_text()) + 1 if counter.exists() else 1\n"
            "counter.write_text(str(runs))\n"
            "if runs == 1:\n    sys.exit(3)  # A transient failure, e.g. a slow filesystem.\n"
            f"print(json.dumps({metadata!r}))\n"
        )
        python.chmod(0o755)
        return str(python)

    @unittest.skipUnless(os.name == "posix", "executable script interpreter")
    def test_probe_retries_once_and_accepts_large_environments(self):
        observed = verification._python_environment(
            self.root, {"name": "case", "argv": [self.fake_interpreter(), "-c", "pass"]})
        self.assertEqual(observed["status"], "recorded", observed)
        self.assertEqual(len(observed["distributions"]), 4000)
        self.assertEqual(self.counter.read_text(), "2")

    def test_probe_bound_is_generous(self):
        calls = []

        def run(root, check, **options):
            calls.append((check, options))
            return {"status": "timed_out", "exit_code": None, "stdout": ""}

        with patch.object(verification, "_run_process", side_effect=run):
            observed = verification._python_environment(
                self.root, {"name": "case", "argv": [sys.executable, "-c", "pass"]})
        self.assertEqual(observed, {"status": "unavailable", "reason": "timed_out"})
        self.assertEqual(len(calls), verification.PROBE_ATTEMPTS)
        self.assertGreaterEqual(calls[0][0]["timeout"], 60)
        self.assertGreater(calls[0][1]["output_limit"], verification.MAX_OUTPUT_BYTES)


if __name__ == "__main__":
    unittest.main()
