# Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Bounded check execution and evidence-based comparison with a frozen baseline."""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import errno
from fnmatch import fnmatchcase
import contextlib
import contextvars
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import platform
import posixpath
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid

from . import runtime_guard
from .records import MAX_COMPARISON_BYTES, MAX_RECORD_BYTES, digest as _digest, read_json, write_json
from .repair_policy import (CANDIDATE_NOT_BUILT, PREPARATION_LIMIT, TREE_DEPENDENT, differs_with_tree_alone,
                            tree_dependent_streams, unstable_checks)
from .repository import blocking, collect_snapshot, is_private_state, is_skipped_dir

SCHEMA_VERSION = 1
MAX_OUTPUT_BYTES = 256 * 1024
MAX_CHECK_TIMEOUT = 3600           # seconds a check may declare (it was 300: a long test file could not be a check)
MAX_CANDIDATE_TIMEOUT = 4 * 3600   # seconds a candidate run may be given from the original's own run time
MAX_STDIN_BYTES = 1024 * 1024
MAX_BASELINE_BYTES = 32 * 1024 * 1024
# A record that holds the results of checks once is read with a bound of 32 MiB: a baseline (MAX_BASELINE_BYTES)
# and the record of a run of checks (records.MAX_RECORD_BYTES). Where the results of a baseline would make a
# baseline that cannot be read again, case evidence is given up when it is captured (keep_records_readable), and
# such a result says RECORDS_TOO_LARGE. A comparison holds every check's result twice, the original's and the
# candidate's. It is read with a bound of its own (records.MAX_COMPARISON_BYTES), which nothing that a baseline
# can hold reaches (see keep_records_readable), and is held to it where a job saves it, for what a candidate
# prints: keep_comparison_readable. Only a report beyond the bounds
# below can give its cases up. They are the bounds case reports were read with before larger ones were read
# (leaf_test_validity.MAX_CASES and MAX_CASE_BYTES were these): a job whose reports are within them kept every
# case then, and keeps every case now, whatever its records' size.
ALWAYS_KEPT_CASES = 20_000
ALWAYS_KEPT_CASE_BYTES = 2 * 1024 * 1024
# What a record of results holds beside them and beside what its writer can measure: its issues and the like.
_RECORD_MARGIN = 1024 * 1024
# What a baseline gains after its results were measured (observe_baseline): the validity of its tests, which is
# assessed with the results (1.1 and 1.2 MiB in the baselines of two real jobs of 117 and 118 checks).
_BASELINE_RESERVE = 4 * 1024 * 1024
RECORDS_TOO_LARGE = "records_too_large"
# What a result holds that was read from its case report (leaf_test_validity.parse_junit) or made of it.
_CASE_EVIDENCE = ("case_status", "cases", "case_errors", "case_assertions", "case_messages", "case_modules",
                  "case_transforms", "module_failures", "docstring_examples", "case_skips")
MAX_INPUT_FILES = 10000
MAX_INPUT_BYTES = 128 * 1024 * 1024
MONITORED_KINDS = {"source", "test", "dependency"}
JUNIT_PATH = "{junit_path}"  # check argv placeholder: a fresh private JUnit report path per run
# A check whose command starts with this word is a designed file of a compiled language (nanolize.compiled's
# MARKER, said here so that no other check imports the toolkit to learn that it is none). The command is never
# started as written: the verifier builds the file against the tree and runs the program (_run_compiled).
COMPILED = "nanolize-compiled"
BUILD_TIMEOUT = 1800               # seconds the build of a compiled check may take unless its command names a limit
# What is kept of what one program of a build prints, for the toolkit that reads the compiler's places from it:
# this much of its start (both streams together, as for any check) and, of a program that prints more, the end of
# each stream (_run_process' ``_tail_bytes``): a build tool prints a line for each file it compiles and its errors
# last. No build stops for printing more.
MAX_BUILD_OUTPUT_BYTES = 4 * 1024 * 1024
BUILD_OUTPUT_KEPT = 256 * 1024
BUILD = "build"                    # in a compiled check's result: what its build was (build_outcome)
# The exit status with which a built program says that its RUNNER could not do its work (no place for its report,
# no temporary file, a command line it cannot read), by language, as each toolkit's runner ends then: no case of
# the designed files failed, and none passed (_run_compiled). A Go program has no such status: Go's runtime ends
# a program that panics with 2 (code of the tree, in a scenario's program), and its runners end with 1 where they
# cannot work. A toolkit that says its own (``RUNNER_FAILED``, a status or None) is asked first.
RUNNER_FAILED = {"cpp": 2, "rust": 2}
# A linker's words for a name that nobody defines: counted in a failed build, never told (_not_built).
_UNDEFINED = re.compile(r"undefined reference to|undefined symbol|unresolved external symbol|Undefined symbols for architecture")
# A line of the tree's own source that a compiler quotes under its message (a line number, a bar, the line): what
# such a line says is the candidate's text, never a linker's word.
_QUOTED = re.compile(r"\s*\d*\s*\|")
# In a baseline whose checks hold a compiled one: what the original's own files name of the verifier's machinery
# for designed files (test_machinery.compiled), a list that is there also when it is empty (machinery_reach).
COMPILED_MACHINERY = "compiled_machinery"
# In a baseline: for each distinct environment of its checks, one digest for every variable that all checks are held
# to (environment_variables). Beside the environment and no part of it, so what is compared is what it always was.
VARIABLES = "environment_variables"
NOT_BUILT = ("failed", "timed_out", "unavailable")  # of a build that gave no program to run
# (CANDIDATE_NOT_BUILT and PREPARATION_LIMIT, the repair policy's: of a job's candidate whose own preparation
# gave no build of it; unbuilt_result makes the results that carry them.)
NO_PROGRAM = 127                   # the exit status of a result that stands for a program that was never built (a shell's word)
MAX_BUILD_PLACES = 20              # places of a failed build that a result keeps
COMPILED_RUNTIME = ".nanolize-compiled"  # nanolize.compiled's RUNTIME: in a tree, where the verifier builds for it
# After a check's main process exits, descendants still holding its output pipes
# get this long to finish writing before the whole process group is killed. An
# output check whose descendants are still writing then has incomplete output.
EXIT_GRACE_SECONDS = 1.0
OUTPUT_INCOMPLETE = "output_incomplete"
# Interpreter metadata probes tolerate slow filesystems and large environments.
PROBE_TIMEOUT = 60
PROBE_ATTEMPTS = 2
PROBE_OUTPUT_BYTES = runtime_guard.MAX_REPORT_BYTES
# Fixed unless a check sets it, so set and dict ordering is repeatable.
HASH_SEED = "0"
# The hash seeds the repeated runs of a designed file take in turn where its trial asks for it
# (_repeat_stability's ``vary``; leaf_test_design._trial): each another one than HASH_SEED, which the first run
# and every later baseline and comparison keep. Under one seed a file whose result follows the order in which
# a set of strings is iterated shows the same run after run, is accepted, and then holds a candidate
# to an order the project never defined. Under two other seeds (a trial's default of three runs) a set of
# two strings still keeps its order about one time in four, one of four or more practically never (2,000
# random sets each: 461, and none). What this does not show at all: a result that follows the addresses of
# objects (a set of objects hashed by identity). One project's scenario of that kind showed the same in its
# tree in 60 runs under 30 other seeds; whether it varies there follows where the tree lies, and of that a trial sees
# what its knockout control sees, one run in a pristine export at another path.
REPEAT_SEEDS = tuple(str(number) for number in range(1, 10))
# A candidate must not add a module that replaces the interpreter's startup
# hooks, the standard library or test tooling on the checks' import path.
STARTUP_HOOK_MODULES = frozenset({"sitecustomize", "usercustomize"})
TOOLING_MODULES = frozenset({
    "pytest", "_pytest", "py", "pluggy", "nose", "nose2", "coverage", "iniconfig",
    "hypothesis", "xdist", "mock", "unittest2", "tox", "nox", "setuptools",
    "pkg_resources", "_distutils_hack", "pip", "packaging", "tomli", "exceptiongroup",
})
SHADOW_SENSITIVE_MODULES = (
    frozenset(sys.stdlib_module_names) | STARTUP_HOOK_MODULES | TOOLING_MODULES
)
# Python processes .pth files only in site directories, never on a repository
# root, src/ or PYTHONPATH entries.
SITE_DIRECTORIES = frozenset({"site-packages", "dist-packages"})
# Verifier-owned settings decide which tests run and what launched checks do.
# Dedicated test-runner files are owned whole. In shared files only these
# sections are, so the rest of each file stays candidate-editable: TOML entries
# name a [tool.*] table with its subtables, INI entries section header patterns,
# JSON entries top-level keys.
TEST_RUNNER_FILES = frozenset({"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml"})
OWNED_SECTIONS = {
    "pyproject.toml": ("pytest", "tox"),
    "setup.cfg": ("pytest", "tool:pytest", "tox:tox", "testenv", "testenv:*"),
    "tox.ini": ("pytest", "tool:pytest"),
    "package.json": ("scripts",),
}
SHARED_RUNNER_FILES = frozenset(OWNED_SECTIONS)
# Checks launched through these tools run commands from the tool's configuration,
# looked up in the tool's directory. That configuration is part of the frozen
# check: a candidate may not change, add or remove it. The tox and npm sections
# of shared files are owned through OWNED_SECTIONS instead.
LAUNCHER_CONFIG_FILES = {
    "make": ("GNUmakefile", "makefile", "Makefile"),
    "tox": ("tox.ini", "tox.toml"),
    "nox": ("noxfile.py",),
    "npm": (".npmrc",),
    "yarn": (".yarnrc", ".yarnrc.yml"),
    "pnpm": (".npmrc", "pnpm-workspace.yaml"),
}
LAUNCHER_CONFIG_NAMES = frozenset(name for names in LAUNCHER_CONFIG_FILES.values() for name in names)


def declared_ecosystems(files) -> frozenset:
    """The ecosystems a tree declares, by the files it holds (``files``: their paths): those of
    which a manifest lies in a directory that is inspected (ecosystems.declared: a pyproject.toml,
    a package.json) and of which the tree holds source. What the table of an ecosystem calls the
    verifier's holds only in a tree that declares that ecosystem, so that a project of one
    ecosystem is told nothing of another's: a Python project whose package.json only holds the
    scripts of a tool has no Node source, and its package.json is read as it always was.

    What is Node source is asked as everywhere (repository.node_source): a file with a TypeScript
    module's suffix counts where ``files`` is a snapshot's and the snapshot took it for source. A
    recording a Python project keeps as ``clip.mts`` declares nothing, and neither does such a
    name in a plain list of paths, which says nothing of what the file holds."""
    from . import ecosystems
    from .repository import node_source
    names = [name for name in files if not any(is_skipped_dir(part) for part in PurePosixPath(name).parts)]
    entries = files if isinstance(files, dict) else {}

    def source(path, ecosystem):
        return node_source(path, entries.get(path)) if ecosystem == ecosystems.NODE else ecosystems.is_source(path, ecosystem)
    return frozenset(name for name in ecosystems.declared(names) if any(source(path, name) for path in names))


def verifier_file(path, declared=()) -> bool:
    """Whether the file at ``path`` is the verifier's whole, by its own name.

    A dedicated pytest file is, wherever it lies and whatever the tree declares (TEST_RUNNER_FILES,
    as it always was). So is the test-runner, build or lock file of another ecosystem
    (ecosystems.verifier_owner; for node: vitest.config.*, vite.config.*, tsconfig*.json,
    jsconfig*.json, the lock files, all of package.json, and the settings a test run reads beside
    them: .env and .env.*, postcss.config.*, .swcrc) in a tree that declares that ecosystem
    (``declared``: declared_ecosystems). Such a file decides which tests run, what they are
    compiled with and which packages they meet, as a pytest file does: every candidate holds the
    original's, an author's own is left out, and it counts on neither side of the size comparison."""
    from . import ecosystems
    if PurePosixPath(path).name in TEST_RUNNER_FILES:
        return True
    owner = ecosystems.verifier_owner(path)
    return owner is not None and owner in declared
_LAUNCHER_DIRECTORY_OPTIONS = {
    "make": ("-C", "--directory"), "npm": ("--prefix",), "yarn": ("--cwd",), "pnpm": ("-C", "--dir"),
}
_LAUNCHER_FILE_OPTIONS = {
    "make": ("-f", "--file", "--makefile"), "tox": ("-c", "--conf"), "nox": ("-f", "--noxfile"),
}
LIMITATIONS = [
    "Passing checks is evidence for the exercised cases, not proof of behavioral equivalence.",
    "Environment comparison records actual Python check interpreters, installed distributions, import paths and declared environment controls; external services and arbitrary inherited environment values are not fully captured.",
    "Opt-in Python provenance auditing is not a sandbox: startup hooks may run before the guard, and native libraries or deliberately hidden loader behavior need separate checks.",
    "External scripts and runtime target bindings hidden in programs cannot be fully inferred from check arguments.",
    "Import shadowing is detected for modules added at the repository root, src/ and directories the checks visibly put on sys.path, against standard-library, test-tooling, startup-hook, launched and installed module names; imports redirected inside programs are not inferred.",
    "Launcher configuration is frozen for checks run through make, tox, nox, npm, yarn or pnpm in the files those tools read by default or by an explicit directory or file option; in shared pyproject.toml, setup.cfg and package.json files only the pytest, tox and npm script sections are verifier-owned. Included files and ignored launcher configuration are not inferred. Ignored test-runner configuration counts in the directories that hold repository files.",
    "Python checks run with PYTHONHASHSEED=0 unless the check sets or inherits a value; each result records the effective seed and its source, and seeds are compared only when both results record them.",
    "Passing output checks run twice during baseline capture (with leaf test validity, every light passing check runs its configured repetitions), so their side effects repeat. Each check runs in its own process group, which is killed when the check ends: background services a later check needs must be started outside the checks. Output written after the main process exits is incomplete evidence.",
]


def is_argv(value) -> bool:
    """A fixed, nonempty argv list of nonempty strings without NUL bytes."""
    return (isinstance(value, list) and bool(value)
            and all(isinstance(item, str) and item and "\x00" not in item for item in value))


def _checks(checks: object) -> list[dict]:
    if not isinstance(checks, list) or not checks:
        raise ValueError("checks must be a nonempty explicit list")
    result, names = [], set()
    for check in checks:
        if not isinstance(check, dict) or set(check) - {
            "name",
            "argv",
            "compare",
            "stdin",
            "timeout",
            "inputs",
            "runtime",
            "env_allowlist",
            "env",
            "gpus",
            "network",
            "sandbox",
            "scenario",
            "assets",
            "caches",
            "dependencies",
        }:
            raise ValueError("each check needs name/argv and only supported check fields")
        name, argv = check.get("name"), check.get("argv")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError("check names must be nonempty and unique")
        if (
            not isinstance(argv, list)
            or not argv
            or not all(isinstance(arg, str) and "\x00" not in arg for arg in argv)
            or not argv[0]
        ):
            raise ValueError("argv must be a nonempty list of strings with a nonempty executable")
        compare, timeout = check.get("compare", "exit"), check.get("timeout", 30)
        if not isinstance(compare, str) or compare not in {"exit", "output"}:
            raise ValueError("compare must be 'exit' or 'output'")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or not math.isfinite(timeout)
            or not 0 < timeout <= MAX_CHECK_TIMEOUT
        ):
            raise ValueError(
                "timeout must be a finite number greater than zero and at most "
                + str(MAX_CHECK_TIMEOUT) + " seconds"
            )
        item = {"name": name, "argv": list(argv), "compare": compare, "timeout": timeout}
        from . import scenarios
        if scenarios.validated(check, compare, argv):
            # A scenario file run by nanolize's own runner: what its functions show is recorded on the
            # original and compared case by case (scenarios).
            item["scenario"] = True
        if argv[0] == COMPILED:
            _compiled_command(check, argv)
        if "stdin" in check:
            if (
                not isinstance(check["stdin"], str)
                or len(check["stdin"].encode("utf-8")) > MAX_STDIN_BYTES
            ):
                raise ValueError("stdin must be text no larger than 1 MiB")
            item["stdin"] = check["stdin"]
        if "inputs" in check:
            if not isinstance(check["inputs"], list) or not all(
                isinstance(value, str) and value and "\x00" not in value
                for value in check["inputs"]
            ):
                raise ValueError(
                    "inputs must be a list of repository-local file or directory paths"
                )
            item["inputs"] = list(check["inputs"])
        if "runtime" in check:
            item["runtime"] = runtime_guard.validate_runtime(check["runtime"])
        if "env_allowlist" in check:
            values = check["env_allowlist"]
            if (
                not isinstance(values, list)
                or not all(
                    isinstance(value, str) and runtime_guard.ENV_NAME.fullmatch(value)
                    for value in values
                )
                or len(set(values)) != len(values)
            ):
                raise ValueError("env_allowlist must contain unique environment variable names")
            item["env_allowlist"] = list(values)
        if "env" in check:
            values = check["env"]
            if not isinstance(values, dict) or not all(
                isinstance(key, str)
                and runtime_guard.ENV_NAME.fullmatch(key)
                and isinstance(value, str)
                and "\x00" not in value
                for key, value in values.items()
            ):
                raise ValueError("env must map environment variable names to string values")
            item["env"] = dict(values)
        if "gpus" in check:
            # How many GPUs the check needs where it runs (check_executor asks the scheduler for them).
            if type(check["gpus"]) is not int or not 0 <= check["gpus"] <= 64:
                raise ValueError("gpus must be an integer from 0 to 64")
            if check["gpus"]:
                item["gpus"] = check["gpus"]
        if "network" in check:
            # Whether the check keeps the machine's network where it runs confined (check_sandbox). One that
            # does not say has none; an installation check that does not say keeps it (workflow.check_installation).
            if type(check["network"]) is not bool:
                raise ValueError("network must be true or false")
            item["network"] = check["network"]
        if "sandbox" in check:
            from . import check_sandbox
            if check["sandbox"] not in check_sandbox.MODES:
                raise ValueError("sandbox must be one of " + ", ".join(check_sandbox.MODES))
            if check["sandbox"] == "none":
                item["sandbox"] = "none"  # the owner's word that this check runs as the account
        for field in ("assets", "caches"):
            # The directories outside the repository that the check's sandbox shows it for reading and lets it
            # write (check_sandbox), as the manifest declares them for all its checks (capabilities.CHECK_DIRECTORIES).
            if field in check:
                values = check[field]
                if not isinstance(values, list) or len(values) > 16 or not all(
                        isinstance(value, str) and value and "\x00" not in value and os.path.isabs(value)
                        and os.path.normpath(value) == value for value in values):
                    raise ValueError(field + " must be a list of at most 16 absolute directory paths")
                if values:
                    item[field] = list(values)
        if "dependencies" in check:
            # The directories an install left outside the repository, each with the path of the tree at which
            # the check finds it (dependencies), as the manifest declares them for all its checks.
            from . import dependencies
            values = check["dependencies"]
            lent = dependencies.entries(values)
            if not isinstance(values, list) or len(values) > dependencies.MAX or len(lent) != len(values):
                raise ValueError("dependencies must be a list of at most " + str(dependencies.MAX) + " distinct entries "
                                 "{path, directory}: a relative path that ends in the name of a directory an "
                                 "install leaves, and the absolute directory that holds its content")
            if lent:
                item["dependencies"] = [{"path": path, "directory": directory} for path, directory in lent]
        result.append(item)
        names.add(name)
    return result


def is_compiled(check) -> bool:
    """Whether ``check`` (or its argv) is a designed file of a compiled language: a command of
    nanolize.compiled, by its first word. Such a command is words alone, with nothing of a machine in it:
    no process is started from it as written (_run_compiled)."""
    argv = check.get("argv") if isinstance(check, dict) else check
    return isinstance(argv, (list, tuple)) and bool(argv) and argv[0] == COMPILED


def _compiled_command(check: dict, argv: list) -> dict:
    """What the command of a compiled check says (nanolize.compiled.parse_command), after refusing one that
    cannot be a check: what the toolkit refuses of a stored command (its sentence: words the command does
    not have, a build shell it does not take, a place of this machine as the report or for the build, a
    program that is taken as built), a test file whose report is not the verifier's own for each run, a
    scenario file on a check that is no scenario, and Python's provenance audit, which says nothing of a
    compiled program."""
    from . import compiled
    try:
        parsed = compiled.parse_command(argv)
    except ValueError as error:
        raise ValueError("argv of a compiled check (" + COMPILED + "): " + str(error)) from None
    options = parsed["options"]
    if parsed["kind"] == "test" and parsed["report"] != JUNIT_PATH:
        raise ValueError("a compiled test check writes its cases to --report " + JUNIT_PATH)
    if parsed["kind"] == "scenario" and check.get("scenario") is not True:
        raise ValueError("a compiled scenario file is run by a scenario check (scenario: true, compare: output)")
    if "runtime" in check:
        raise ValueError("runtime is the audit of a Python check: a compiled check has none")
    if "stdin" in check:
        raise ValueError("a compiled check has no stdin: its program reads its designed files' cases alone")
    limit = options.get("timeout")
    if limit is not None and not (math.isfinite(limit) and 0 < limit <= MAX_CHECK_TIMEOUT):
        raise ValueError("--timeout of a compiled check (its build's limit) must be greater than zero and at most "
                         + str(MAX_CHECK_TIMEOUT) + " seconds")
    return parsed


def build_outcome(result) -> str | None:
    """Why the run ``result`` of a compiled check ran no program: "failed" (the build did not pass: the
    compiler's places are under ``build.places``), "timed_out" (it took longer than its limit) or
    "unavailable" (the toolchain is not there, or cannot build this shell here); None for a result whose
    build gave a program, and for the result of any other check.

    A build that gives no program is no failed case, and every reader that would take the one for the other
    asks this: a knockout whose build fails killed nothing, a candidate whose build fails is told where, a
    missing toolchain is nobody's regression. The result's ``status`` is the nearest thing every other reader
    knows (_not_built)."""
    build = result.get(BUILD) if isinstance(result, dict) else None
    status = build.get("status") if isinstance(build, dict) else None
    return status if status in NOT_BUILT else None


def unbuilt_result(check: dict, reason: str = CANDIDATE_NOT_BUILT) -> dict:
    """The result of ``check`` on a candidate of a job that was never built, where nothing of the check
    ran: the candidate's preparation did not pass, or it passed and left no program where this check
    starts one that the original's preparation built.

    ``reason`` CANDIDATE_NOT_BUILT: a run that ended and failed (the nearest thing every reader knows: a
    shell that does not find its program ends with NO_PROGRAM), with no output of any program, no case
    and no error for an author (``output_errors`` holds none: what the build said is told once, by the
    job, and never by a check's result). Its comparison has regressed for that reason
    (compare_result), and the repair policy lists it among the failures an author is called for
    (repair_policy: ``failure_kind`` candidate_not_built). ``reason`` PREPARATION_LIMIT: a check
    that was not run, which is nobody's regression."""
    if reason != CANDIDATE_NOT_BUILT:
        return {"name": check["name"], "status": "not_run", "exit_code": None, "reason": reason}
    said = "nanolize: the candidate was not built, so this check started no program\n"
    return {"name": check["name"], "status": "failed", "exit_code": NO_PROGRAM, "reason": CANDIDATE_NOT_BUILT,
            "stdout": "", "stderr": said, "stdout_sha256": hashlib.sha256(b"").hexdigest(),
            "stderr_sha256": hashlib.sha256(said.encode("utf-8")).hexdigest(), "duration_seconds": 0.0,
            "output_truncated": False, "output_errors": []}


class LinkedInputs(ValueError):
    """Check inputs that cannot be fingerprinted, where links decide it by their own place and
    text: ``links`` (paths in the repository) are links on the way to an input, or links in an
    input directory whose text leads out of it or to the link itself. No tree that holds such
    a link there can be fingerprinted, whatever else it holds or a preparation builds in it
    (execution_readiness asks whether the commit holds it). An input that is missing, a link
    that only where it leads today leaves the input, or one that leads back to itself through
    another link, is an ordinary ValueError."""

    def __init__(self, message, links):
        super().__init__(message)
        self.links = sorted(set(links))


def _loops(link: Path) -> bool:
    """Whether following ``link`` never ends: it leads back to itself, alone or through other
    links. The system is asked and not Path.resolve, which raises a RuntimeError for such a link
    before Python 3.13 and returns a path after it."""
    try:
        os.stat(link)
    except OSError as exc:
        return exc.errno == errno.ELOOP
    return False


def _input_path(root: Path, value: str) -> str:
    path = Path(value)
    path = path if path.is_absolute() else root / path
    # Check lexical parents before resolve, so even in-root symlinks are not
    # silently followed when selecting a verification oracle.
    try:
        relative = path.absolute().relative_to(root)
    except ValueError as exc:
        raise ValueError("Verification inputs must remain inside the repository") from exc
    if ".." in relative.parts:
        raise ValueError("Verification inputs cannot traverse parent directories")
    current = root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise LinkedInputs("Verification inputs cannot follow symlinks: " + relative.as_posix(),
                               [current.relative_to(root).as_posix()])
    if not path.exists() or not (path.is_file() or path.is_dir()):
        raise ValueError(
            "Verification input must be an existing file or directory: " + relative.as_posix()
        )
    return relative.as_posix()


def _input_fingerprint(root: Path, relative: str, links: list | None = None, contents: bool = True) -> dict:
    """The fingerprint of one input, or why there is none (``status`` unavailable). The links
    that decide the latter by themselves (LinkedInputs) are added to ``links`` when a list is given.

    Without ``contents`` no file is opened: the input is walked for its names and links, which
    says whether a link makes it unreadable, and what is returned is no fingerprint (no
    ``sha256``; a file that is too large or not regular is not noticed)."""
    try:
        relative = _input_path(root, relative)
        path, entries, total = root / relative, {}, 0
        files = [path] if path.is_file() else []
        # The links of an input directory that cannot be taken; those of them that their own text decides
        # (as written they leave the input, or lead to themselves); those that lead back to themselves.
        refused, deciding, looping = [], [], set()
        if path.is_dir():

            def inaccessible(error):
                raise error

            for directory, dirs, names in os.walk(path, followlinks=False, onerror=inaccessible):
                dirs[:] = [name for name in dirs if name not in {".git", "__pycache__"} and not is_private_state(name)]
                linked = set()
                for name in sorted(dirs + names):
                    item = Path(directory) / name
                    if item.is_symlink():
                        # A link that stays inside this input is fingerprinted by its text, as a snapshot
                        # holds it: what it leads to is fingerprinted where it is. One that leads out of the
                        # input would bring in what the fingerprint does not cover.
                        text, place = os.readlink(item), item.relative_to(root).as_posix()
                        straight = Path(os.path.normpath(os.path.join(directory, text)))
                        linked.add(name)
                        leaves = not straight.is_relative_to(path)
                        loops = not leaves and _loops(item)  # such a link is never resolved
                        if leaves or loops or not (item.resolve().is_relative_to(path.resolve()) and item.exists()):
                            # No fingerprint, then. The walk goes on all the same: this link may decide nothing by
                            # itself (it leads nowhere yet), and one further on may (as written it leaves the input).
                            refused.append(place)
                            if leaves or straight == item:
                                deciding.append(place)
                            if loops:
                                looping.add(place)
                            continue
                        entries[place] = {"kind": "symlink", "target": text}
                dirs.sort()
                for name in dirs:
                    if name not in linked:
                        entries[(Path(directory) / name).relative_to(root).as_posix()] = {
                            "kind": "directory"
                        }
                for name in sorted(names):
                    if name not in linked:
                        files.append(Path(directory) / name)
                if len(files) + len(entries) > MAX_INPUT_FILES:
                    if refused:
                        break  # a link has decided it before the limit
                    raise ValueError("Verification input file limit reached")
        if refused:
            # A link that its text alone decides is the one to name, and all of those are known (LinkedInputs).
            place = (deciding or refused)[0]
            reason = ("Input directory contains a symlink that leads "
                      + ("back to itself: " if place in looping else "out of it: ") + place)
            raise LinkedInputs(reason, deciding) if deciding else ValueError(reason)
        if not contents:
            return {"kind": "directory" if path.is_dir() else "file", "files": len(files)}
        for item in files:
            if not item.is_file():
                raise ValueError("Verification input contains a non-regular file")
            digest, size = hashlib.sha256(), 0
            with item.open("rb") as stream:
                while chunk := stream.read(65536):
                    size += len(chunk)
                    total += len(chunk)
                    if total > MAX_INPUT_BYTES:
                        raise ValueError("Verification input byte limit reached")
                    digest.update(chunk)
            entries[item.relative_to(root).as_posix()] = {
                "sha256": digest.hexdigest(),
                "size": size,
            }
        return {
            "kind": "directory" if path.is_dir() else "file",
            "sha256": _digest(entries),
            "files": len(files),
        }
    except (OSError, ValueError) as exc:
        if links is not None:
            links.extend(getattr(exc, "links", ()))
        return {"status": "unavailable", "error": str(exc)}


def is_built(entry) -> bool:
    """Whether ``entry`` (one input of a check, as a baseline records it) is of a program the tree's own
    preparation built (built_programs): a fingerprint like any file's, with ``built`` beside it."""
    return isinstance(entry, dict) and entry.get("built") is True


def held_inputs(recorded: dict) -> dict:
    """The inputs a baseline ``recorded`` ({check: {path: fingerprint}}) that a tree of a job is held to:
    all but the programs the original's preparation built (is_built). A job prepares each of its trees
    itself, so each holds a build of its own source there, and whether a tree holds one at all is what its
    preparation and its checks show, not what a frozen input says. Only a job reads its baseline so, of a
    tree its own recipes run in (job_tools.builds); every other reader holds a tree to the bytes
    (_refresh_inputs)."""
    return {name: {path: entry for path, entry in inputs.items() if not is_built(entry)}
            for name, inputs in recorded.items()}


def _tree_place(root: Path, path: Path) -> str:
    """The repository-relative name of ``path`` where it lies inside the tree ``root`` with no link among
    the directories on the way; ValueError otherwise. The path itself need not be there."""
    relative = path.absolute().relative_to(root)
    if not relative.parts or ".." in relative.parts:
        raise ValueError("not a place inside the tree")
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError("a link on the way")
    return relative.as_posix()


def built_programs(root: Path, names, known=(), there: bool = True) -> dict:
    """Which of ``names`` (words of checks' commands: built_words) are files that the preparation of
    the tree ``root`` builds, each with its repository-relative name: ``{name: relative}``.

    Such a file is a file of the tree that Git ignores: a compiled project's test program, which
    a recipe builds into the tree and no commit holds, as the word a command starts or as a word
    after it (a converter in front with the program as its argument is the natural form for a
    project whose test program prints a format of its own), and likewise a table or a data file
    the build generates. None of these is one: a program of the
    machine (a bare name, also where the tree's top holds a file of that name; a path outside the
    tree), a file the commit tracks or one that is merely untracked, one behind a linked
    directory, and one in a directory of the tree that holds an environment or private state (a
    virtual environment, node_modules: rewrite._directory_kind), which is installed and not built
    from the tree's source. None too where Git cannot say (no repository, a time limit).

    A build may leave the program as a link to its product (lz4's Makefile builds
    ``tests/.cache/.../unittest`` and links ``tests/unittest`` to it). Such a link is the same
    thing where both are the build's and the tree's: the link and the place its own text points at
    each lie inside the tree with no other link on the way, in no environment or private
    directory, and Git ignores both. A link that leaves the tree, one that leads to a file the
    commit holds (a test, a script: the verifier's) or to another link, and one behind a linked
    directory are none.

    **Only a job asks, of a tree its own preparation runs in** (job_tools.builds): there the
    program is derived, in every tree anew, from sources that are frozen inputs themselves, and
    beside a candidate from the candidate's code (a candidate is prepared again whenever it holds
    other files than its last preparation ran on: job_tools.freeze.preparation_due). So its bytes
    are held by no digest there (held_inputs) and its record in the environment is its place
    (_executable). Nothing outside a job rebuilds a tree: a capture by hand, a comparison by hand
    and a verification bundle never ask, and hold such a file by its bytes, its place, its size
    and its time, as every file a command names.

    One Git process answers for all the names of one reading (``git check-ignore --stdin``), and
    none is started where no name can be such a file: a bare name, a path outside the tree, a
    place in an environment, and a file the tree itself is known to hold (``known``: the names of
    the tree's tracked and non-ignored files, where the caller has them).

    What this opens, and what holds it. A file the build makes that a check reads as DATA is held
    to no bytes in a job either. That is right where the candidate's preparation made it again
    from the candidate's source, and only there: a candidate whose preparation did not pass runs
    no check at all (job_tools.freeze.not_built), so no check reads what another tree's build
    left. A table that the build generates from the candidate's own code and a check then takes
    for the expected value is the candidate's word about itself, as it always was for a command
    behind a shell, which names no file: an owner who wants such a file held declares it among
    the check's ``inputs``, and a declared input is frozen by its bytes whatever it is. The path
    of a regular built file stays the verifier's (it is listed), so no author's file is taken
    there; a link is no input, and what holds its place is the environment's record
    (_environment: ``built_files``): a tree that holds a file of its own there, which Git no
    longer ignores, has another environment than the baseline's.

    ``there`` (the default) asks that the program be in place, a regular file: what a baseline
    records of the original, whose preparation passed. A candidate's tree is asked without it:
    the place of a program the baseline recorded stays the build's own place whether or not this
    tree's build left a file there (a build that fails may remove what it was making), and what a
    tree without the program shows is its check's to say (capability_verification:
    candidate_not_built), never an environment or an input that changed."""
    from . import rewrite
    from .repository import run_git
    places = {}
    for name in dict.fromkeys(name for name in names if isinstance(name, str) and os.path.dirname(name)):
        try:
            path = Path(name) if Path(name).is_absolute() else root / name
            found = (_tree_place(root, path),)
            if path.is_symlink():
                # The build left the program as a link to its product (see the docstring): the link's own place,
                # and the place its text points at.
                found += (_tree_place(root, Path(os.path.normpath(os.path.join(path.parent, os.readlink(path))))),)
            last = root / found[-1]  # the file itself, or what a link's text points at
            if last.is_symlink() or not last.is_file() and (there or os.path.lexists(last)):
                continue  # a link to another link; no regular file where one is asked for, or something else there
            if any(place in known or rewrite._directory_kind(root, PurePosixPath(place).parts[:-1]) in ("private", "runtime")
                   for place in found):
                continue
            places[name] = found
        except (OSError, ValueError):
            continue
    asked = sorted({place for found in places.values() for place in found})
    if not asked:
        return {}
    try:
        answer = run_git(root, "check-ignore", "-z", "--stdin", input="\0".join(asked).encode("utf-8", "surrogateescape") + b"\0",
                         timeout=60, contained=True)
    except (OSError, subprocess.SubprocessError):
        return {}
    if answer.returncode != 0:  # 1: none of them is ignored; anything else: Git cannot say
        return {}
    ignored = set(answer.stdout.decode("utf-8", "surrogateescape").split("\0"))
    return {name: found[0] for name, found in places.items() if all(place in ignored for place in found)}


def _listed_inputs(root: Path, check: dict, built=None) -> tuple:
    """The paths that one check reads, relative to ``root``: the files and directories among its
    ``inputs`` and, where it compares exit codes, every file of the repository that its command
    names (a path among its arguments, and after -m the module's own files). With them, the
    errors of those that are no path that can be an input (_input_path), in the order they
    are named: (paths, errors). ``built``: the first words that are programs the tree's own
    preparation builds, as a job says them of its tree (built_programs); None for every other
    reader, for which a link among a command's files is refused as it always was."""
    paths, refused = set(), []

    def read(value):
        try:
            paths.add(_input_path(root, value))
        except ValueError as exc:
            refused.append(exc)

    for value in check.get("inputs", []):
        read(value)
    if check["compare"] == "exit":
        for position, value in enumerate(check["argv"]):
            if value.startswith("-") or position and check["argv"][position - 1] == "-c":
                continue
            if position == 0 and re.fullmatch(
                r"(?:python(?:\d+(?:\.\d+)*)?|pypy\d*)", Path(value).name.removesuffix(".exe")
            ):
                continue  # A venv interpreter is an environment input.
            candidate = Path(value) if Path(value).is_absolute() else root / value
            # Outside executables are covered by environment metadata.
            try:
                if candidate.is_relative_to(root) and candidate.is_file():
                    if candidate.is_symlink() and built and value in built:
                        # A program the tree's build left as a link to its own product, as the word the command
                        # starts or as one after it: no input, so nothing whose link would have to be followed.
                        # Before, the link was refused as an input, and the capture of the baseline ended the job
                        # for it (at first every such link, then every one that was not the first word). What
                        # holds a candidate to a build of its own tree there is the environment's record
                        # (_executable, and ``built_files`` for a word that is not the first).
                        continue
                    read(value)
            except OSError:
                continue  # An argv value need not be a filesystem path.
        argv = check["argv"]
        for position, argument in enumerate(argv[:-1]):
            if argument != "-m":
                continue
            module = argv[position + 1]
            if not all(part.isidentifier() for part in module.split(".")):
                continue
            for prefix in [root, root / "src"]:
                stem = prefix.joinpath(*module.split("."))
                candidates = [
                    stem.with_suffix(".py"),
                    stem / "__main__.py",
                    stem / "__init__.py",
                ]
                for candidate in candidates:
                    if candidate.is_file():
                        read(str(candidate))
    return paths, refused


def _input_names(root: Path, check: dict, built=None) -> set:
    """The paths that one check reads (_listed_inputs; ``built`` as there). Raises where one is no
    path that can be an input: the first of them, or where links decide it of some by themselves,
    the first of those, with the links of them all (LinkedInputs), so that an input that is merely
    missing does not hide a link that no preparation mends."""
    paths, refused = _listed_inputs(root, check, built)
    linked = [exc for exc in refused if isinstance(exc, LinkedInputs)]
    if linked:
        raise LinkedInputs(str(linked[0]), [link for exc in linked for link in exc.links])
    if refused:
        raise refused[0]
    return paths


def _verification_inputs(root: Path, checks: list[dict], walked: dict | None = None, built=None) -> dict:
    """What each of ``checks`` reads (_listed_inputs), fingerprinted: {check: {path: fingerprint}}.
    Raises where an input of one cannot be fingerprinted, naming the check, the input and why.

    ``built`` (a job's word of a tree its own preparation runs in: built_programs' answer for the
    words of the checks' commands, built_words): a file the command names that is one of them, at
    whichever position, is listed and fingerprinted like any file a command names, so its path
    stays the verifier's in every candidate, and its entry says ``built`` beside the digest: a
    job holds no tree of its own to those bytes (held_inputs), and every other reader does
    (_refresh_inputs). One the check declares among its ``inputs`` is frozen as every declared
    input is, without the word. One the build left as a link is no input at all (_listed_inputs).

    With ``walked`` (a dict, empty at first) no file is opened. Each input is walked for its
    names and links only (_input_fingerprint without contents), which is what a reader needs
    who compares no fingerprint: whether the inputs can be read at all as far as links decide
    it (execution_readiness, of the checks whose fingerprint its audit does not use). An input
    that several checks name is walked once: ``walked`` keeps what each walk found.

    A check with an input that cannot even be listed (it is missing, or a link is on the way
    to it) has no fingerprint whatever its other inputs hold. Those are walked all the same,
    in that way, before the error is raised: a link in one of them may decide by itself what
    a missing input does not, and the error says so (LinkedInputs, as _input_names words it
    for the inputs themselves). Without such a link the error is the first input's, as it
    is when nothing else is wrong."""
    result = {}
    for check in checks:
        paths, refused = _listed_inputs(root, check, built)
        linked = [exc for exc in refused if isinstance(exc, LinkedInputs)]
        links = [link for exc in linked for link in exc.links]
        seen = {} if walked is None and refused else walked

        def read(path):
            if seen is None:
                return _input_fingerprint(root, path, links)
            if path not in seen:
                found = []
                seen[path] = _input_fingerprint(root, path, found, contents=False), found
            links.extend(seen[path][1])
            return seen[path][0]

        # What the command names that the tree's own preparation built (see the docstring), but for what the
        # check declares.
        made = {built[value] for value in check["argv"] if value in built} if built and check["compare"] == "exit" else set()
        made -= {posixpath.normpath(value) for value in check.get("inputs", [])}
        result[check["name"]] = {path: read(path) for path in sorted(paths)}
        for path in made & set(paths):
            if result[check["name"]][path].get("status") != "unavailable":
                result[check["name"]][path] = {**result[check["name"]][path], "built": True}
        unavailable = {path: value.get("error") for path, value in result[check["name"]].items()
                       if value.get("status") == "unavailable"}
        # Which input, and why: a check that names a directory may meet a link inside it.
        reason = ("Cannot completely fingerprint verification inputs for check " + check["name"] + ": "
                  + "; ".join(path + ": " + str(reason) for path, reason in sorted(unavailable.items())))
        if links:
            raise LinkedInputs(str(linked[0]) if linked else reason, links)
        if refused:
            raise refused[0]
        if unavailable:
            raise ValueError(reason)
    return result


def job_programs(root: Path, checks: list[dict], built: bool, known=()):
    """The job's word of a tree, as every reader of its checks' inputs is given it: the files among
    the words of ``checks``' commands that the tree's own preparation built (built_programs' answer
    for built_words, one question to Git; ``known`` as there), where a job says that its
    preparation builds this tree (``built``: job_tools.builds). None without that word: nothing is
    read as built then, by anyone.

    The capture of a baseline (observe_baseline), the reuse guard's fingerprint
    (baseline_guard.fingerprint), the seal's protection (job_tools.contract.protection), the trial
    before a job (check_trial.prepared_inputs) and the readiness audit of a job
    (execution_readiness.audit_execution_readiness) all get it here and hand it to the same reader
    (_verification_inputs), so a word that one of them takes as the build's own is that for each."""
    return built_programs(root, built_words(checks), known=known) if built else None


def unread_inputs(root: Path, checks: list[dict], programs=None, whole=None) -> dict:
    """The one question of whoever asks, without capturing anything, whether the inputs of ``checks``
    can be read in the tree at ``root`` as the capture of a baseline reads them: ``{check: the
    error}`` for each whose inputs _verification_inputs refuses there, in the checks' order.
    ``programs``: the job's word of the tree (job_programs); None outside a job.

    A capture reads all the checks of a plan with the same reader and the same word, and stops at
    the first it cannot read: it ends exactly where this names a check. The trial before a job
    and the readiness audit of a job both ask here, so neither can refuse what the other reads
    (before, the audit asked the reader without the job's word: a link the build left to its own
    product, which the capture and the trial took, was refused by the audit that a job makes
    once its preparation has run, and the job had no behavior contract).

    ``whole``: the names of the checks whose inputs are opened and fingerprinted; None, all of
    them, as a capture does. The others are walked for their names and links only (see
    _verification_inputs): what such a walk refuses, a reader that opens the input refuses too."""
    unread, walked = {}, {}
    for check in checks:
        try:
            _verification_inputs(root, [check], None if whole is None or check["name"] in whole else walked, built=programs)
        except (OSError, UnicodeError, ValueError) as error:
            unread[check["name"]] = error
    return unread


def _refresh_inputs(root: Path, recorded: dict) -> dict:
    """What the tree at ``root`` holds now of the inputs a baseline ``recorded`` ({check: {path:
    fingerprint}}), for a reader that compares the two: each input's fingerprint, by its bytes. So
    also for a program the original's preparation built (is_built): the entry keeps that word
    where the tree holds a file there, and is the recorded one only where that file has the
    original's bytes. A tree without it, one that holds a link there, and one that holds another
    build do not hold the input. A job reads its own trees otherwise, and says so by what it asks
    for (held_inputs): nothing here knows whether a tree was ever built."""
    def now(path, entry):
        found = _input_fingerprint(root, path)
        return {**found, "built": True} if is_built(entry) and found.get("status") != "unavailable" else found
    return {
        name: {path: now(path, inputs[path]) for path in inputs}
        for name, inputs in recorded.items()
    }


def _module_name(filename: str) -> str | None:
    """The top-level import name a module file provides, if it is importable."""
    if filename.endswith((".py", ".pyc", ".pyw")):
        stem = filename.rsplit(".", 1)[0]
    elif filename.endswith((".so", ".pyd")):
        stem = filename.split(".", 1)[0]
    else:
        return None
    return stem if stem.isidentifier() else None


def _join_root(directory: str, name: str) -> str:
    return name if directory == "." else directory + "/" + name


def import_identity(path: str, roots) -> str | None:
    """Identify a module, regular package or .pth file placed directly on an import root.

    Modules and packages are identified as ``root/name`` (``name`` on the repository
    root) so a module and a package of the same name are the same identity. ``.pth``
    files are identified by their path, and only on site directories: Python never
    processes them on a repository root, src/ or a PYTHONPATH entry.
    """
    parts = PurePosixPath(path).parts
    if len(parts) >= 1 and (("/".join(parts[:-1]) or ".") in roots):
        directory = "/".join(parts[:-1]) or "."
        if parts[-1].endswith(".pth"):
            if PurePosixPath(directory).name in SITE_DIRECTORIES:
                return _join_root(directory, parts[-1])
            return None
        module = _module_name(parts[-1])
        if module is not None and module != "__init__":
            return _join_root(directory, module)
    if (
        len(parts) >= 2
        and _module_name(parts[-1]) == "__init__"
        and parts[-2].isidentifier()
        and ("/".join(parts[:-2]) or ".") in roots
    ):
        return _join_root("/".join(parts[:-2]) or ".", parts[-2])
    return None


def shadows(identity: str, names) -> bool:
    """Whether an import identity replaces a protected module or adds a .pth file."""
    return identity.endswith(".pth") or identity.rsplit("/", 1)[-1] in names


def _regular_package(path: str) -> bool:
    """A directory with an ``__init__`` module; namespace directories never take precedence."""
    try:
        return any(
            _module_name(child) == "__init__" and os.path.isfile(os.path.join(path, child))
            for child in os.listdir(path)
        )
    except OSError:
        return False


def scan_import_entries(root: Path, roots, names) -> dict[str, str]:
    """Map identity to path for sensitive modules, packages and .pth files on disk.

    Only regular packages (directories with an ``__init__`` module) are reported:
    a namespace directory never takes precedence over a module or regular package
    found later on the import path.
    """
    found = {}
    for directory in sorted(roots):
        base = root if directory == "." else root / directory
        try:
            entries = sorted(os.scandir(base), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            relative = _join_root(directory, entry.name)
            try:
                if entry.is_file():
                    identity = import_identity(relative, {directory})
                    if identity is not None and shadows(identity, names):
                        found.setdefault(identity, relative)
                elif entry.is_dir() and entry.name.isidentifier() and entry.name in names:
                    for child in sorted(os.listdir(entry.path)):
                        if _module_name(child) == "__init__" and os.path.isfile(
                            os.path.join(entry.path, child)
                        ):
                            found.setdefault(_join_root(directory, entry.name), relative + "/" + child)
                            break
            except OSError:
                continue
    return found


def _python_launch(check: dict) -> dict | None:
    """The documented Python launch form of a Python check, or None."""
    if not runtime_guard.is_python_check(check):
        return None
    try:
        return runtime_guard.invocation(check["argv"])[1]
    except ValueError:
        return None


def _import_roots(root: Path, checks: list[dict], environments: list[dict]) -> set[str]:
    """Repository directories the checks search for top-level modules."""
    roots = {".", "src"}

    def add(value: str) -> None:
        path = Path(value or ".")
        absolute = Path(os.path.normpath(path if path.is_absolute() else root / path))
        try:
            roots.add(absolute.relative_to(root).as_posix())
        except ValueError:
            pass

    for check in checks:
        launch = _python_launch(check)
        if launch and launch["mode"] == "script":
            add(os.path.dirname(launch["value"]))
        pythonpath = runtime_guard.check_environment(check).get("PYTHONPATH")
        for value in pythonpath.split(os.pathsep) if pythonpath else []:
            add(value)
    for environment in environments:
        for runtime in (environment or {}).get("python_runtimes", {}).values():
            for entry in (runtime.get("sys_path") or []) if isinstance(runtime, dict) else []:
                if isinstance(entry, str) and entry.startswith("<repository>/"):
                    add(entry[len("<repository>/"):])
    return roots


def _environment_module_names(environments: list[dict]) -> set[str]:
    """Top-level modules and regular packages importable from the check interpreters' paths.

    Namespace directories, such as the documentation or script folders of an
    editable checkout on the path, are not importable modules and do not count.
    """
    directories = set()
    for environment in environments:
        for runtime in (environment or {}).get("python_runtimes", {}).values():
            if not isinstance(runtime, dict) or runtime.get("status") != "recorded":
                continue
            for entry in runtime.get("sys_path") or []:
                if isinstance(entry, str) and os.path.isabs(entry):
                    directories.add(entry)
    names = set()
    for directory in sorted(directories):
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            try:
                module = _module_name(entry.name)
                if module is not None and module != "__init__":
                    if entry.is_file():
                        names.add(module)
                elif entry.name.isidentifier() and entry.is_dir() and _regular_package(entry.path):
                    names.add(entry.name)
            except OSError:
                continue
    return names


def import_shadow_context(
    root: Path, original_files, checks: list[dict], environments: list[dict]
) -> dict:
    """Freeze which names are protected on which import roots for one verification.

    Protected names are the standard library, test tooling, interpreter startup
    hooks, modules Python checks launch with ``-m`` and modules or regular packages
    importable from the check interpreters' environments, except modules the
    original repository itself provided. Anything already present on an import
    root in the original snapshot is the baseline and is never reported.
    """
    roots = _import_roots(root, checks, environments)
    baseline = {identity for identity in (import_identity(name, roots) for name in original_files)
                if identity is not None}
    provided = {identity.rsplit("/", 1)[-1] for identity in baseline if not identity.endswith(".pth")}
    launched = set()
    for check in checks:
        launch = _python_launch(check)
        if launch and launch["mode"] == "m":
            launched.add(launch["value"].split(".")[0])
    names = set(SHADOW_SENSITIVE_MODULES)
    names |= {name for name in launched if name.isidentifier()} - provided
    names |= _environment_module_names(environments) - provided
    return {"roots": roots, "names": names, "baseline": baseline}


def shadow_context(root: Path, baseline: dict, observed: list[dict] = ()) -> dict:
    """The import-shadowing context of a frozen original baseline.

    Integration and both verifiers build it the same way: every frozen check and
    the baseline's recorded check environments give the import roots and protected
    names, and the original snapshot's modules are the reference, so re-adding an
    original module is never shadowing. Verifiers add the environments they observe.
    """
    # Loading validated the checks; a capability baseline may freeze none.
    return import_shadow_context(
        Path(root), baseline["snapshot"]["files"], list(baseline.get("checks") or []),
        [baseline.get("environment") or {}, *observed],
    )


def import_shadowing(root: Path, context: dict) -> list[str]:
    """Paths of protected modules or .pth files present now but absent from the baseline."""
    found = scan_import_entries(root, context["roots"], context["names"])
    return sorted(path for identity, path in found.items() if identity not in context["baseline"])


def shadowing_issue(paths) -> dict:
    """The issue both verifiers report for shadowing modules; the candidate must repair it."""
    from . import prompts
    return _issue("import_shadowing", prompts.text("shared.candidate_defect.import_shadowing"), sorted(paths))


MACHINERY_FILES_NAMED = 20  # how many files machinery_issue names in its text


def machinery_reach(root: Path, snapshot: dict, baseline: dict) -> dict[str, list[str]]:
    """The production files of the tree at ``root`` that reach for the test machinery in a way the
    original's production code did not (test_machinery), each with the kinds of reach that are new
    in it (test_machinery.beyond): what the baseline observed of the original is its
    ``test_machinery``, absent when it has none.

    Where the baseline's checks hold a compiled one (is_compiled), the machinery is also the verifier's
    own for the designed files of that language, and the files of such languages and of their builds
    are read as well (test_machinery.compiled): what a file names of it is in the toolkit's words, put
    beside the file's other kinds. What the original's own files name is the baseline's
    ``compiled_machinery``, a list that is there also when it is empty: a baseline without it was
    captured before this was observed and says nothing of the original, so nothing of it is held against
    a candidate."""
    from . import test_machinery
    own = baseline.get("test_machinery") or []
    found = test_machinery.reach(root, snapshot["files"])
    theirs = baseline.get(COMPILED_MACHINERY)
    if _compiled_checks(baseline.get("checks")) and isinstance(theirs, list):
        own = [*own, *theirs]
        for name, words in test_machinery.compiled(root, snapshot["files"]).items():
            found[name] = [*found.get(name, ()), *words]
    return {name: new for name, kinds in sorted(found.items()) if (new := test_machinery.beyond(kinds, own))}


def _compiled_checks(checks) -> bool:
    """Whether ``checks`` (a manifest's, a baseline's) hold a designed file of a compiled language."""
    return any(isinstance(check, dict) and isinstance(check.get("argv"), list) and is_compiled(check) for check in checks or ())


def machinery_issue(reached) -> dict:
    """The issue both verifiers report for production code that reaches for what judges it:
    ``reached`` is machinery_reach's, and the issue names each file's new kinds (``kinds``, and in
    its text), so that an author whose product has to reach for the runner (a plugin of it) knows
    which reference to take out and which is the original's own."""
    from . import prompts, test_machinery
    new = {kind for kinds in reached.values() for kind in kinds}
    named = sorted(reached.items())[:MACHINERY_FILES_NAMED]  # the text stays bounded; ``kinds`` has every file
    meanings = [kind + " is " + test_machinery.MEANING[kind] for kind in test_machinery.KINDS if kind in new]
    if new - set(test_machinery.KINDS):
        # What a file of a compiled language, or of its build, names of the verifier's own (test_machinery.compiled).
        meanings.append(prompts.text("shared.candidate_defect.test_machinery_referenced.compiled"))
    return {**_issue(
        "test_machinery_referenced",
        prompts.render(
            "shared.candidate_defect.test_machinery_referenced",
            new="; ".join(name + ": " + ", ".join(kinds) for name, kinds in named)
            + ("; and " + str(len(reached) - len(named)) + " more files" if len(reached) > len(named) else ""),
            kinds="; ".join(meanings)),
        sorted(reached),
    ), "kinds": {name: list(kinds) for name, kinds in sorted(reached.items())}}


def _option_values(arguments: list[str], names) -> list[str]:
    """Values given to options such as ``-C dir``, ``-Cdir`` or ``--directory=dir``."""
    values = []
    for index, argument in enumerate(arguments):
        if argument == "--":
            break
        for name in names:
            if argument == name:
                if index + 1 < len(arguments):
                    values.append(arguments[index + 1])
            elif name.startswith("--") and argument.startswith(name + "="):
                values.append(argument[len(name) + 1:])
            elif not name.startswith("--") and argument.startswith(name) and len(argument) > len(name):
                values.append(argument[len(name):])
    return values


def _launcher(check: dict) -> tuple[str | None, list[str]]:
    """The configuration-driven tool a check runs, and the arguments passed to it."""
    tool = re.sub(r"(?i)\.(?:exe|cmd|bat)$", "", PurePosixPath(check["argv"][0].replace("\\", "/")).name)
    tool = "make" if tool == "gmake" else tool
    if tool in LAUNCHER_CONFIG_FILES:
        return tool, check["argv"][1:]
    launch = _python_launch(check)
    if launch and launch["mode"] == "m" and launch["value"] in {"tox", "nox"}:
        return launch["value"], launch["args"]
    return None, []


def _repository_path(value: str) -> str | None:
    """A normalized repository-relative POSIX path, or None outside the repository."""
    text = value.replace("\\", "/")
    if text.startswith("/") or re.match(r"[A-Za-z]:", text):
        return None
    normal = posixpath.normpath(text)
    return None if normal == ".." or normal.startswith("../") else normal


def launcher_config_paths(check: dict) -> set[str]:
    """Dedicated configuration files a launcher-driven check reads, whether they exist or not.

    The tool's directory and file options are honoured. The tox and npm sections
    of shared files are verifier-owned settings (OWNED_SECTIONS) instead.
    """
    tool, arguments = _launcher(check)
    if tool is None:
        return set()
    directory = "."
    for value in _option_values(arguments, _LAUNCHER_DIRECTORY_OPTIONS.get(tool, ())):
        directory = posixpath.join(directory, value)
    named = _option_values(arguments, _LAUNCHER_FILE_OPTIONS.get(tool, ()))
    if tool == "tox":
        # tox -c names a configuration file or the directory that holds one.
        folders = [value for value in named if not PurePosixPath(value).suffix]
        named = [value for value in named if PurePosixPath(value).suffix]
        if folders:
            directory = posixpath.join(directory, folders[-1])
    paths = {_repository_path(posixpath.join(directory, name))
             for name in named or LAUNCHER_CONFIG_FILES[tool]}
    return {path for path in paths if path is not None}


def launcher_configuration(checks: list[dict]) -> list[str]:
    """Every launcher configuration path the given checks read."""
    return sorted(set().union(*(launcher_config_paths(check) for check in checks)))


def launcher_config_issues(checks: list[dict], old: dict, snapshots: list[dict]) -> list[dict]:
    """Launcher configuration added, modified or removed since the original, in every mode."""
    changed = sorted(
        path for path in launcher_configuration(checks)
        if any(old["files"].get(path, {}).get("sha256") != snapshot["files"].get(path, {}).get("sha256")
               for snapshot in snapshots)
    )
    return [_issue(
        "launcher_config_changed",
        "Configuration read by a tool that launches the frozen checks (make, tox, nox, npm, yarn or "
        "pnpm) was added, modified or removed; it decides what the checks run.",
        changed,
    )] if changed else []


def _ini_header(line: str) -> str | None:
    if not line.startswith("["):
        return None
    header = re.split(r"[#;]", line, maxsplit=1)[0].strip()
    return header[1:-1].strip() if header.endswith("]") else ""


def _owned_header(name: str, line: str) -> bool:
    """Whether a header line opens a verifier-owned section of a shared TOML or INI file."""
    owned = OWNED_SECTIONS[PurePosixPath(name).name]
    if PurePosixPath(name).name == "pyproject.toml":
        tables = "|".join(f"""{key}|"{key}"|'{key}'""" for key in owned)
        return bool(re.match(rf"""\[\[?\s*(?:tool|"tool"|'tool')\s*\.\s*(?:{tables})\s*[.\]]""", line))
    header = (_ini_header(line) or "").lower()
    return any(fnmatchcase(header, pattern) for pattern in owned)


def runner_section_spans(name: str, lines: list[str]) -> list[tuple[int, int]]:
    """Line spans of the verifier-owned sections of a shared TOML or INI file.

    A section runs from its header to the next header at the start of a line,
    matching how INI parsers and ordinary TOML layouts delimit them.
    """
    spans, start = [], None
    for index, line in enumerate(lines):
        if not line.startswith("["):
            continue
        if start is not None:
            spans.append((start, index))
            start = None
        if _owned_header(name, line):
            start = index
    if start is not None:
        spans.append((start, len(lines)))
    return spans


def test_runner_settings(name: str, data: bytes, declared=()) -> dict | None:
    """The canonical verifier-owned settings a file contributes, or None.

    Unreadable shared files return their byte digest: the verifier cannot show
    that they leave the owned settings unchanged. ``declared``: the ecosystems the
    tree declares (declared_ecosystems); a file that is the verifier's whole in such
    a tree (verifier_file) contributes all of itself.
    """
    base = PurePosixPath(name).name
    digest = hashlib.sha256(data).hexdigest()
    if base in TEST_RUNNER_FILES or verifier_file(name, declared):
        return {"file_sha256": digest}
    owned = OWNED_SECTIONS.get(base)
    if owned is None:
        return None
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        return {"undecodable_sha256": digest}
    if base == "pyproject.toml":
        try:
            tool = tomllib.loads(text).get("tool")
        except tomllib.TOMLDecodeError:
            return {"unparsed_sha256": digest}
        settings = {"tool." + key: tool[key] for key in owned if key in tool} if isinstance(tool, dict) else {}
    elif base == "package.json":
        try:
            document = json.loads(text)
            if not isinstance(document, dict):
                raise ValueError("package.json must hold an object")
        except ValueError:
            return {"unparsed_sha256": digest}
        settings = {key: document[key] for key in owned if key in document}
    else:
        lines, sections = text.splitlines(), []
        for start, end in runner_section_spans(name, lines):
            section = [line.rstrip() for line in lines[start:end]]
            while section and not section[-1]:
                section.pop()
            sections.append(section)
        settings = {"sections": sections} if sections else {}
    return settings or None


def is_runner_config(name: str, declared=()) -> bool:
    return PurePosixPath(name).name in TEST_RUNNER_FILES | SHARED_RUNNER_FILES or verifier_file(name, declared)


def _digest_settings(settings: dict) -> str:
    encoded = json.dumps(
        settings, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _runner_config_files_on_disk(root: Path, snapshot: dict, declared=()) -> set[str]:
    """Test-runner configuration files on disk, including ones ignore rules hide.

    pytest reads configuration only from the directories above the paths a check
    names, so the root and the directories holding repository files are searched;
    large ignored data directories are never walked. The verifier's files of another
    ecosystem that the tree declares (``declared``, verifier_file) are named by
    patterns, so for them those directories are listed.
    """
    from . import ecosystems
    directories = {PurePosixPath(".")}
    for name in snapshot["files"]:
        directories.update(PurePosixPath(name).parents)
    patterned = any(ecosystems.get(name).verifier_files for name in declared if name != "python")
    found = set()
    for directory in directories:
        if any(is_skipped_dir(part) for part in directory.parts):
            continue
        for name in TEST_RUNNER_FILES | SHARED_RUNNER_FILES:
            if (root / directory / name).is_file():
                found.add((directory / name).as_posix())
        if patterned:
            try:
                with os.scandir(root / directory) as entries:
                    found.update((directory / entry.name).as_posix() for entry in entries
                                 if verifier_file(entry.name, declared) and entry.is_file())
            except OSError:
                pass  # a directory that is gone or cannot be listed holds no file to digest
    return found


def _shown_declared(recorded: dict) -> frozenset:
    """The ecosystems other than Python that a record shows its tree to have declared, by the files it
    digested: one that is a runner file only in a tree that declares its ecosystem (a tsconfig.json, a
    lock file, a vitest.config.ts), and no dedicated pytest file or shared file, which every record holds."""
    from . import ecosystems
    files = recorded.get("files")
    names = [name for name in files if isinstance(name, str)
             and PurePosixPath(name).name not in TEST_RUNNER_FILES | SHARED_RUNNER_FILES] if isinstance(files, dict) else []
    return frozenset(owner for owner in map(ecosystems.verifier_owner, names) if owner not in (None, "python"))


def test_runner_config(root: Path, snapshot: dict, recorded: dict | None = None) -> dict:
    """Digest the test-runner settings of every configuration file the runner can read.

    Ignored files on disk count too, since pytest still reads them.

    ``recorded``: the record of the frozen original, for an observation of a candidate. What a tree
    declares is asked of the original, once (its record's ``declared``, written where the tree
    declares another ecosystem than Python), and held for every candidate: a candidate that deletes
    its last file of Node source, or adds the first, does not change which files are the verifier's
    whole, so an unchanged package.json is digested on both sides the same way. A record without
    the key is one of a tree that declared no other ecosystem, unless its own files show that it
    did (_shown_declared): that one was frozen before records held the key, and a candidate of it is
    observed as it was then, by what its own tree declares, so that a job frozen then goes on.
    """
    root = Path(root)
    files = {}
    if recorded is None or "declared" not in recorded and _shown_declared(recorded):
        # The original itself; or a record that shows a declaration and does not say it, which is one
        # frozen before records said what a tree declares: read as it was then, by the candidate's tree.
        declared = declared_ecosystems(snapshot["files"])
    else:
        declared = frozenset(name for name in recorded.get("declared") or () if isinstance(name, str))
    names = {name for name in snapshot["files"] if is_runner_config(name, declared)}
    for name in sorted(names | _runner_config_files_on_disk(root, snapshot, declared)):
        try:
            data = (root / name).read_bytes()
        except OSError:
            files[name] = "unavailable"
            continue
        settings = test_runner_settings(name, data, declared)
        if settings is not None:
            files[name] = _digest_settings(settings)
    record = {"status": "recorded", "includes_ignored_files": True, "files": files}
    if recorded is None and declared - {"python"}:
        record["declared"] = sorted(declared)  # a Python project's record is what it was, key for key
    return record


def runner_config_issues(recorded: dict, observations: list, exempt=frozenset()) -> list[dict]:
    """Verifier-owned settings that differ from the frozen original, in every mode.

    ``observations`` are the ``test_runner_config`` records taken before and after the checks.
    """
    original = recorded["files"]
    changed = {name for observed in observations for name in set(original) | set(observed["files"])
               if original.get(name) != observed["files"].get(name)} - set(exempt)
    return [_issue(
        "test_runner_config_changed",
        "Verifier-owned test-runner or launcher settings differ from the frozen original; they "
        "decide which tests run, how checks launch and how they pass.",
        sorted(changed),
    )] if changed else []


# Comparison reasons that leave a check unverified, with the gap each reports.
UNVERIFIED_REASONS = {
    "verification_output_incomplete": (
        "Output checks exited successfully while their descendants were still writing output; "
        "the captured output is incomplete and was not compared."),
    "hash_seed_changed": (
        "Checks ran with a different effective PYTHONHASHSEED than their baseline results; "
        "set and ordering behavior may differ, so they were not compared."),
    "case_report_missing": (
        "Checks whose baseline reported JUnit test cases wrote no readable report; "
        "their cases were not compared."),
    "dependencies_lent_differently": (
        "Checks were lent their install in two ways: on one machine it was mounted at its place in the tree, "
        "on the other it was copied into the tree (the original's run or this one; each check's result says "
        "which under dependencies_lent, and a machine without a sandbox program says on its standard error "
        "what it does). A check sees its install otherwise in a copy (it can write it, and its paths are the "
        "tree's own), so the runs were not compared. Nothing in the code is to repair: run both on machines "
        "that lend the same way, or have every machine copy (NANOLIZE_CHECK_MOUNTS=none where no sandbox "
        "program is found)."),
    # Also one of repair_policy.CANDIDATE_DEFECT_ISSUES: the candidate's own code is what changed the report.
    "check_report_not_trusted": (
        "Checks whose report did not show the verifier's own two cases as they must come out (one "
        "passing, one failing), though it did on the original: a failing case was reported as passed, or "
        "the cases were left out of the report. Something in the run rewrites results, so these checks' "
        "results are not evidence."),
}


def unverified_comparison_issues(comparisons: list[dict]) -> list[dict]:
    """One gap per reason that left compared checks unverified; never a pass or regression."""
    issues = []
    for reason, detail in UNVERIFIED_REASONS.items():
        names = sorted(item["name"] for item in comparisons if item.get("reason") == reason)
        if names:
            issues.append({**_issue(reason, detail), "checks": names})
    return issues


def trees_for(previous: dict, trees):
    """``trees`` (the tree the original ran in, the tree this run was made in) where the baseline's
    mark on ``previous`` says that the outputs differ by their tree alone and this run's tree
    is one that it was decided for, else None: the look that
    found the original's two outputs to differ by their tree alone ran in a copy whose path is
    as long as this tree's (the mark's ``look``, _ask_of_the_tree), so an output laid out by the
    length of the path would have shown there. In a tree of another length (the scope
    baseline's tree; a fork's worktree until the fork has captured for itself) nothing was
    shown of that, and the
    stream decides, as it does without a mark (repair_policy.differs_with_tree_alone). The
    knockout control gives its own trees, whatever their length: a check it does not reproduce
    in an export is a test of no leaf there, as it always was, and no repair is asked for it."""
    mark = previous.get("tree_dependent") if isinstance(previous, dict) else None
    look = mark.get("look") if isinstance(mark, dict) else None
    if (trees is None or not isinstance(look, dict) or mark.get("paths_alone") is not True
            or look.get("copy_path_length") != path_length(trees[1])):
        return None
    return trees


def compare_result(
    check: dict, previous: dict, current: dict, unstable=frozenset(), flaky=frozenset(), placed=frozenset(),
    trees=None,
) -> tuple[str, str | None]:
    """Compare a current result with its passing frozen baseline result: (status, reason).

    Both verifiers use this ladder. Baselines whose repeated runs differed are no
    oracle, and incomplete output is never compared as if it were complete. A scenario check
    whose output differed is judged by the cases its original showed the same way in every run
    (scenarios.stable): it passes only when those match, and the others stay unverified. With no
    such case a run that exits as the original did is ``unstable_baseline_cases``: nothing of what
    its calls showed compares, and the scenario runner exits 0 whatever they did.

    ``placed``: the output checks whose output on the original differs with the tree they run in
    (repair_policy.tree_dependent_streams: the baseline asked each in a copy of the tree at
    another path, and it printed something else there), each with the streams that differed; a
    plain set of names says it of both streams. A candidate runs in another tree than the
    original, so where the output of such a check differs from the original's only in what says
    where it ran, that is no regression: the check is ``unverified`` (``tree_dependent_output``),
    never ``regressed`` for it. What that is (repair_policy.differs_with_tree_alone): a
    difference in those streams alone, and, where the original's own outputs in the tree and
    in the copy differed by nothing but their tree, a difference that is gone once the
    original's tree stands where this run printed its own (``trees``: the tree the original
    ran in and the tree this run was made in; whoever calls gives them only for a tree the
    mark was decided for, trees_for). There a value on the line beside the path is still
    compared, and a difference in it has regressed. Where the original's own outputs differed by more (the
    tree's base name, a wrapped line), nothing in those streams can be held against a
    candidate, and the stream decides. Its exit code and its cases are compared as any
    check's, before that; a stream the original printed the same in both trees is still
    compared; and an output that is the original's byte for byte has passed. A comparison in
    the tree the baseline was captured in passes no ``placed`` at all (verify_repository,
    capability_verification.verify_capability_scope).
    """
    if check["name"] in flaky:
        # The original passed once and then failed: no outcome is conclusive.
        return "unverified", "flaky_baseline_check"
    if current.get("reason") == CANDIDATE_NOT_BUILT and current.get("status") == "failed":
        # The candidate's own build gave no program for this check (unbuilt_result): nothing of it ran, and
        # the reason says so, so that no reader takes it for a case that failed.
        return "regressed", CANDIDATE_NOT_BUILT
    built = build_outcome(current)
    if built is not None:
        # A compiled check whose build gave no program here: no case of it ran, and the reason says so, so that
        # no reader takes it for cases that failed. What it means is the repair policy's to say by the result
        # (a failed build is a failure to repair, a missing toolchain a check that could not be launched).
        return "regressed", {"failed": "build_failed", "timed_out": "build_timed_out"}.get(built, "toolchain_unavailable")
    seeds = previous.get("hash_seed"), current.get("hash_seed")
    if all(seeds) and seeds[0]["value"] != seeds[1]["value"]:
        return "unverified", "hash_seed_changed"
    if (previous.get("dependencies_lent") == "copy") != (current.get("dependencies_lent") == "copy"):
        # One run had its install mounted (by a sandbox program or by nanolize's own launcher: the same mount)
        # and the other had it copied into its tree: two machines that differ in what a check sees of its
        # install (check_sandbox.lending).
        return "unverified", "dependencies_lent_differently"
    if current["status"] == OUTPUT_INCOMPLETE:
        return "unverified", "verification_output_incomplete"
    # The verifier's own cases in a pytest run (tripwire): a result without the mark is one they held in.
    if current.get("tripwire") == "tripped":
        return "regressed", "check_report_not_trusted"
    if current["status"] != "passed" or current["exit_code"] != previous["exit_code"]:
        return "regressed", None
    if current.get("tripwire") == "unavailable" and previous.get("tripwire") != "unavailable":
        return "unverified", "check_report_not_trusted"
    expected, cases = previous.get("case_status"), current.get("case_status")
    judged = False  # a scenario that is judged by the cases its original showed the same way twice
    if check.get("scenario") and check["name"] in unstable:
        # A scenario's cases are compared with what the original showed. A case that showed something
        # else in another run on the original is no oracle: it is left out here (unverified, never
        # passed), and the others are compared as for a stable scenario. With none left, none is.
        from . import scenarios
        held = scenarios.stable(previous)
        judged = held is not None
        expected = held["case_status"] if judged else None
        cases = cases if judged else None
    if isinstance(expected, dict) and isinstance(cases, dict):
        # A JUnit report: every originally passing case must still pass, whatever the output did.
        lost = [cases.get(name) for name, value in expected.items() if value == "passed" and cases.get(name) != "passed"]
        if lost:
            return "regressed", ("baseline_cases_failed" if {"failed", "errors"} & set(lost)
                                 else "baseline_cases_not_executed")
    ran = previous.get("tests_ran"), current.get("tests_ran")
    if type(ran[0]) is int and type(ran[1]) is int and ran[1] < ran[0]:
        # Without case reports: the runner itself says that it ran fewer tests than on the original.
        return "regressed", "baseline_cases_not_executed"
    if (type(ran[0]) is int and ran[0] > 0 and ran[1] is None and not isinstance(cases, dict)
            and not current.get("output_truncated")):
        # The original's runner said how many tests it ran and this run, whose output is whole, has no such
        # line: a runner that ended before its summary (an import that exits with success) ran none of them.
        return "regressed", "baseline_cases_not_executed"
    if check["compare"] == "output" and check["name"] in unstable and not judged:
        # The original's own output differed between runs; it is no oracle. Of a scenario that exited as
        # the original did nothing is left to compare: its runner exits 0 whatever the calls did, and none
        # of its cases showed the same twice.
        return "unverified", "unstable_baseline_cases" if check.get("scenario") else "unstable_baseline_output"
    if check["compare"] == "output" and not judged and any(
        current.get(stream + "_sha256") != previous.get(stream + "_sha256")
        for stream in ("stdout", "stderr")
    ):
        if check["name"] in placed and not check.get("scenario") and differs_with_tree_alone(
                placed[check["name"]] if isinstance(placed, dict) else (), previous, current, trees):
            # The original itself prints something else there in a copy of its tree: this difference
            # says nothing of the candidate, whose tree is another one.
            return "unverified", TREE_DEPENDENT
        return "regressed", None
    if isinstance(expected, dict) and not isinstance(cases, dict):
        return "unverified", "case_report_missing"  # a conclusive regression above still counts
    return "passed", None


_REPEAT_FIELDS = ("status", "exit_code", "stdout_sha256", "stderr_sha256", "duration_seconds")
MAX_CHANGED_CASES = 20  # the cases a repeated run's record names whose status was another in the first run


def _repeat_record(check: dict, first: dict, repeat: dict) -> dict:
    """What a baseline keeps of one repeated run of ``check``: how it ended, the digests of its output,
    why it ended early where it did (``timeout_seconds``, ``reason``), and what it showed that the
    first run did not.

    ``differs`` names what stability is judged by and was different: ``status``, ``exit_code``,
    ``cases`` and, for an output check, ``stdout`` and ``stderr``; absent when the run showed the
    same. The output of another check is no difference: it is not what a candidate is compared
    with, and it may hold a time or an address in every run. ``changed_cases`` lists up to
    MAX_CHANGED_CASES cases whose status was another one (``first``, ``repeat``; None where that
    run did not report the case) and ``omitted_changed_cases`` counts the rest: without them a run
    that passed with other cases looks like the first one."""
    record = {key: repeat.get(key) for key in _REPEAT_FIELDS}
    # (And the mark of a run that was started a second time after a stopping signal, check_executor.RERUN: a
    # repeated run that was stopped twice gave no verdict, and whoever reads the record of the run can tell.)
    record.update({key: repeat[key] for key in ("timeout_seconds", "reason", "rerun_after_signal") if key in repeat})
    observed = [("status", "status"), ("exit_code", "exit_code"), ("cases", "case_status")]
    if check["compare"] == "output":
        observed += [("stdout", "stdout_sha256"), ("stderr", "stderr_sha256")]
    differs = [name for name, key in observed if repeat.get(key) != first.get(key)]
    if differs:
        record["differs"] = differs
    before, after = ((result.get("case_status") if isinstance(result.get("case_status"), dict) else {})
                     for result in (first, repeat))
    changed = [{"id": case, "first": before.get(case), "repeat": after.get(case)}
               for case in sorted(set(before) | set(after)) if before.get(case) != after.get(case)]
    if changed:
        record["changed_cases"] = changed[:MAX_CHANGED_CASES]
        if len(changed) > MAX_CHANGED_CASES:
            record["omitted_changed_cases"] = len(changed) - MAX_CHANGED_CASES
    return record


def judged_baseline(check: dict, previous: dict, unstable=frozenset()) -> tuple[dict, list[str]]:
    """What a comparison of ``check`` (compare_result) says it compared a candidate with: (the result
    on the original, the cases it left unverified). For a scenario check whose original showed
    something else in another run, that result without the cases that did (scenarios.stable), so
    that no reader of the record counts one of them as lost or as passed, and those cases; for any
    other check ``previous`` and none."""
    if check.get("scenario") and check["name"] in unstable:
        from . import scenarios
        held = scenarios.stable(previous)
        if held is not None:
            return held, sorted(set(previous["case_status"]) - set(held["case_status"]))
    return previous, []


def as_compared(result: dict) -> dict:
    """``result``, one run of a check, as a comparison's record holds it: with, of its runtime audit,
    how many target modules the run loaded (``module_count``) and a digest of their list
    (``modules_sha256``) in place of the list itself. ``result`` is not changed.

    The audit lists every target module a run loaded with its origin and paths (runtime_guard:
    about 50 KB in a record for a run that loaded 95 modules), and a comparison holds each check's
    result for the original and for the candidate: with a few hundred audited checks the lists
    alone are tens of megabytes, and a record that large was written and could not be read again.
    Nothing reads the list once the run has its status: a violation is named under ``violations``
    with its module, origin and reason, and what the audit could not observe under ``failures`` and
    ``unobserved_namespaces``, all of which stay. The original's list stays where it is kept once,
    in the sealed baseline; a candidate's list is kept nowhere. The digest is of what the modules
    are (module_names: each name and whether it is native), not of where they were loaded from:
    a candidate is compared in a private copy whose path every comparison makes anew, so a digest
    of the origins and paths would differ between two comparisons of one candidate, and two runs
    that loaded the same modules would not say so. A result without an audit or without a list is
    returned as it is: a run that was not audited, an audit that gave no report, and a result that
    went through here before."""
    audit = result.get("runtime")
    if not isinstance(audit, dict) or not isinstance(audit.get("modules"), list):
        return result
    return {**result, "runtime": {**{key: value for key, value in audit.items() if key != "modules"},
                                  "module_count": len(audit["modules"]),
                                  "modules_sha256": _digest(module_names(audit["modules"]))}}


def module_names(modules: list) -> list:
    """What a comparison's digest of an audit's module list is taken of (as_compared): each
    module's name and whether it is native, in the list's order; an entry that is no such record
    stands as it is."""
    return [{"name": item.get("name"), "native": item.get("native")} if isinstance(item, dict) else item
            for item in modules]


def _repeat_seeds(first: dict, runs: int, vary: bool) -> list:
    """The hash seeds of the ``runs`` - 1 repeated runs that follow the run ``first``, in order: None for a run
    that keeps the first run's seed (every repeat without ``vary``, and every repeat of a check that sets or
    inherits its seed), else REPEAT_SEEDS in turn."""
    if vary and (first.get("hash_seed") or {}).get("source") == "default":
        return [REPEAT_SEEDS[number % len(REPEAT_SEEDS)] for number in range(runs - 1)]
    return [None] * (runs - 1)


def _repeat_stability(root: Path, check: dict, first: dict, runs: int = 2, vary: bool = False, made=()) -> dict:
    """Run a passing baseline again; a different observation is not a usable oracle.

    ``made``: the first of the repeated runs, where the caller made them already (under the seeds
    _repeat_seeds names for them, in order): they count as the runs they are and are not made again.

    ``repeats`` keeps every repeated run in order (_repeat_record), so that a record which says
    "not stable" also shows which run differed and how; ``repeat`` is the last of them, as before.

    With ``vary`` each repeated run takes another hash seed than the first one (REPEAT_SEEDS in
    turn), where the first ran with nanolize's default: a result that follows the order in which
    a set of strings is iterated then usually differs here, on the original, where whoever
    wrote the check can still change it. ``hash_seeds`` names the seeds of the repeated runs
    when they were other ones. A check that sets or inherits its seed repeats with it; its
    record, and every record without ``vary``, has no such key and every run is as it was."""
    seeds = _repeat_seeds(first, runs, vary)
    repeats = [*made, *(_run_check(root, {**check, "_hash_seed": seed} if seed else check) for seed in seeds[len(made):])]
    from . import own_release_watch
    own_release_watch.joined(first, repeats)  # what any of the runs read of a lent release
    exit_stable = all(repeat["status"] == first["status"] and repeat["exit_code"] == first["exit_code"]
                      and repeat.get("case_status") == first.get("case_status") for repeat in repeats)
    output_stable = exit_stable and (check["compare"] != "output" or all(
        repeat.get(stream + "_sha256") == first.get(stream + "_sha256")
        for repeat in repeats for stream in ("stdout", "stderr")
    ))
    repeat = repeats[-1]
    varying = []
    if check.get("scenario"):  # which cases showed something else in another run: for whoever wrote the scenario
        from . import scenarios
        varying = scenarios.differing(first, repeats)
    return {
        "runs": runs,
        "exit_stable": exit_stable,
        "output_stable": output_stable,
        "repeat": {key: repeat.get(key) for key in _REPEAT_FIELDS},
        "repeats": [_repeat_record(check, first, repeat) for repeat in repeats],
        **({"unstable_cases": varying} if varying else {}),
        **({"hash_seeds": seeds} if any(seeds) else {}),
    }


def candidate_timeouts(checks: list[dict], baseline_results: list[dict]) -> dict:
    """Seconds each check may run on a candidate where that is more than it declares: three times
    what it took on the original plus ten seconds, at most MAX_CANDIDATE_TIMEOUT.

    A declared timeout is the owner's guess before anything ran; the original's own run is a
    measurement. A check that needs most of its declared time on the original would time out on a
    candidate that is a little slower, and a timeout is no verdict on behavior. A candidate that
    runs out of three times the original's time is slower by more than noise: that is a failure
    to repair (repair_policy). The time is the command's own: what a compiled check's build took is
    no part of it (staging), and a result whose build gave no program timed no run at all."""
    took = {result.get("name"): result.get("duration_seconds") for result in baseline_results
            if isinstance(result, dict) and build_outcome(result) is None}
    allowed = {}
    for check in checks:
        seconds = took.get(check["name"])
        if type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0:
            limit = min(MAX_CANDIDATE_TIMEOUT, math.ceil(3 * seconds + 10))
            if limit > check["timeout"]:
                allowed[check["name"]] = limit
    return allowed


def _copy_tree(root: Path, target: Path) -> None:
    """A private copy of ``root`` for checks that run beside others: a copy-on-write clone where the
    filesystem makes them, an ordinary copy elsewhere. Never hard links: a check that rewrites a
    file would rewrite the sealed tree's.

    The directory in which the verifier builds a tree's compiled checks (COMPILED_RUNTIME, at the tree's
    top) is not copied: it is no file of the tree, it may hold the whole build of a project, and
    what it says of how the tree is built (a knockout's marks) holds for that tree alone. A tree without
    one is copied by the one command it always was."""
    target.mkdir(parents=True, exist_ok=True)
    entries = None
    if os.path.lexists(Path(root) / COMPILED_RUNTIME):
        entries = [name for name in os.listdir(root) if name != COMPILED_RUNTIME]
    # Each entry by its whole path, which starts with the tree's: no name of a file reads as an option.
    sources = [str(root) + "/."] if entries is None else [os.path.join(str(root), name) for name in entries]
    cloned = subprocess.run(["cp", "-a", "--reflink=auto", *sources, str(target)],
                            capture_output=True, check=False) if sources else None
    if cloned is not None and cloned.returncode:
        shutil.copytree(root, target, symlinks=True, dirs_exist_ok=True,
                        ignore=None if entries is None else _without_runtime(root))


def _without_runtime(root):
    """For shutil.copytree: leaves the verifier's build directory at the top of ``root`` out."""
    top = os.path.realpath(root)

    def ignore(directory, names):
        return [COMPILED_RUNTIME] if COMPILED_RUNTIME in names and os.path.realpath(directory) == top else []
    return ignore


def _copy_place(length: int):
    """A new directory for a copy of a tree whose path has exactly ``length`` characters, as a
    process that runs there reads it: ``(the directory to remove with it, the copy's place)``. It
    lies where the job keeps such trees (confinement.scratch; the system's temporary directory
    outside a job), in a directory of its own made for the account alone, under names cut or
    padded to fit (as many directories deep as names of at most 255 characters need). That
    directory's name says what it is where there is room for it ("nanolize-copy-", "nl-copy-"):
    one that a killed process leaves behind can then be told from anything else there. None
    where there is no such place: that directory's own path leaves no room for two names, or
    nothing can be made there."""
    from . import confinement
    base = os.path.realpath(confinement.scratch() or tempfile.gettempdir())
    base = base if base.endswith(os.sep) else base + os.sep
    room = length - len(base)
    if room < 3:  # a name, a separator, a name
        return None
    sizes = [min(255, room - 2)]  # the directory of its own: as long as a name may be; then as few names as needed
    left = room - sizes[0] - 1
    while left > 255:
        sizes.append(min(255, left - 2))
        left -= sizes[-1] + 1
    sizes.append(left)
    word = next((word for word in ("nanolize-copy-", "nl-copy-") if sizes[0] - len(word) >= 8), "")
    for _ in range(20):  # a short name may be taken: another one
        top = Path(base + word + (uuid.uuid4().hex * (sizes[0] // 32 + 1))[:sizes[0] - len(word)])
        try:
            os.mkdir(top, 0o700)
        except FileExistsError:
            continue
        except OSError:
            return None
        tree = top.joinpath(*(("tree" * size)[:size] for size in sizes[1:]))
        try:
            os.makedirs(tree, 0o700)
        except OSError:
            shutil.rmtree(top, ignore_errors=True)
            return None
        return top, tree
    return None


def path_length(tree) -> int:
    """How many characters the path of ``tree`` has as a process that runs there reads it (resolved):
    what an output that is laid out by the length of that path follows."""
    return len(os.path.realpath(tree))


# Who is told how far a batch of checks is, or None: a function taking keyword counts (``total``: the
# checks of the batch; ``done``: those whose result stands; ``at_once``: how many may run beside each
# other now; ``place``: compute_node where a node runs the batch, of which only its start is known here),
# set by the job step that compares a candidate (job_tools.verify) for the length of that step. Nothing
# depends on it, and it keeps its own failures to itself. What is raised under it all the same is the
# stop of the job (its worker raises one in the main thread wherever that thread is) and goes on:
# nothing here catches it.
PROGRESS = contextvars.ContextVar("nanolize_checks_progress", default=None)
_INTERRUPT = threading.local()  # in a worker of _in_copies: the event that ends its running check
_BATCH = threading.local()      # .started: when the batch of checks that this thread runs began
                                # .tracked: {tree: what its Git index tracked before the batch's first check there}


@contextlib.contextmanager
def _batch():
    """For the checks of one batch run in this thread (see _run_check)."""
    outer, listed = getattr(_BATCH, "started", None), getattr(_BATCH, "tracked", None)
    _BATCH.started, _BATCH.tracked = outer or time.time(), listed if outer else {}
    try:
        yield
    finally:
        _BATCH.started, _BATCH.tracked = outer, listed


def _in_copies(root: Path, checks: list[dict], workers: int, *, each=None, watch=None, altered=None,
               retired=None, places=None, length=None, ended=None) -> dict:
    """Run ``checks`` at once, each in a private copy of ``root``, at most ``workers`` copies; returns
    the results by name of the checks that ran. Checks that share the sealed tree disturb each
    other (they keep temporary data in it), so no two run in one tree at a time.

    The copies are made first. One that cannot be made (no room for it, say) is done without: the
    checks run in the copies there are, and with none of them nothing runs here and the caller
    runs every check in the tree as it would without copies. An interrupt ends the running checks
    at once and starts no queued one; nothing waits for a check's timeout.

    ``each``: what runs a check in a copy and returns its result, ``each(tree, check)`` (_run_check).
    ``watch`` and ``altered``, for a caller that takes what a copy observed as the tree's own
    observation (_observed_in_copies): ``watch(tree)`` measures a copy before any check runs in it
    and again when all have ended, and ``altered`` (a set) is given the names of the checks that
    ran in a copy that measured differently, or could not be measured then. A copy that cannot be
    measured at the start is done without, as one that cannot be made.

    ``retired`` (a set that ``each`` fills): the copies that no further check may use (one that a
    check changed and that could not be made anew). Such a copy is not put back for the next
    check, so the checks that wait go to the copies that are left; put back, it took them one
    after another at no cost while the good copies were busy, and nearly the whole batch went to
    the tree. Once every copy is retired, the checks that have not run do not run here.

    ``places`` (a dict the caller gives): filled with the copy each check ran in, by name, for a
    caller that reads what a check printed against the path it ran at (_ask_of_the_tree). The
    copies themselves are gone when this returns.

    ``length``: each copy is made at a path of exactly that many characters where there is such a
    place (_copy_place), for a baseline that asks what a candidate's tree, whose path is that
    long, would show (_ask_of_the_tree). Where there is none the copy is made as any other, and
    ``places`` says where it was.

    ``ended``: told of each check as its run in a copy ends, ``ended(name, result)``, from the thread
    that ran it (_run_checks_here counts the batch's progress with it)."""
    import queue
    from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
    stop, trees, ready, listed = threading.Event(), queue.SimpleQueue(), [None], {}
    held, places = {}, {} if places is None else places  # copy -> what watch measured there at the start;
    #                                                       check name -> the copy it ran in
    left, leaving = [0], threading.Lock()  # the copies still in use
    apart = []  # the directories of the copies made at a path of a given length, to remove with them
    from . import confinement
    # Copies of the tree with the verifier's tests: where the job keeps such trees from every session.
    with tempfile.TemporaryDirectory(prefix="nanolize-copies-", dir=confinement.scratch()) as scratch:
        def copy(_):
            placed = _copy_place(length) if length else None
            if placed is not None:
                apart.append(placed[0])
            tree = placed[1] if placed is not None else Path(scratch) / uuid.uuid4().hex
            try:
                _copy_tree(root, tree)
                if watch is not None:
                    held[str(tree)] = watch(tree)
            except (OSError, ValueError, shutil.Error):
                return None
            return tree

        def run(check):
            if stop.is_set():
                return check["name"], None
            tree = trees.get()  # one check in a copy at a time
            if tree is None:  # every copy is retired: the word is passed on, and nothing more runs here
                trees.put(None)
                return check["name"], None
            _INTERRUPT.event = stop
            # One check after another uses a copy: what an earlier one made or staged there is no file
            # of the candidate to a later one (see _run_check). The copies' batch began when they were whole.
            _BATCH.started, _BATCH.tracked = ready[0], listed
            places[check["name"]] = str(tree)
            try:
                result = (each or _run_check)(tree, check)
                if ended is not None:
                    ended(check["name"], result)
                return check["name"], result
            finally:
                _INTERRUPT.event = _BATCH.started = _BATCH.tracked = None
                if retired is not None and str(tree) in retired:
                    with leaving:
                        left[0] -= 1
                        if not left[0]:
                            trees.put(None)
                else:
                    trees.put(tree)

        wanted = max(1, min(workers, len(checks)))
        pool = ThreadPoolExecutor(max_workers=wanted)
        try:
            made = [tree for tree in pool.map(copy, range(wanted)) if tree is not None]
            from . import failure_digest
            for tree in made:
                listed[str(tree)] = failure_digest.tracked(tree)
                trees.put(tree)
            if not made:
                return {}
            left[0] = len(made)
            ready[0] = time.time()  # the copies are whole: nothing made from here on is the candidate's
            # Each check in the environment this context's children inherit: a tool called by hand names the
            # job's private paths there alone (job_debug._as_worker), and a pool's thread does not take a
            # context by itself, so a check in a copy would run in the caller's environment, its sandbox
            # hiding nothing of the job.
            started = runtime_guard.inheriting(run)
            futures = [pool.submit(started, check) for check in checks]
            finished, _ = wait(futures, return_when=FIRST_EXCEPTION)
            for future in finished:
                future.result()  # what ended a check's run early ends the batch: the others do not run on
            found = {name: result for name, result in (future.result() for future in futures) if result is not None}
            if watch is not None and altered is not None:
                def changed(place):
                    try:
                        return watch(Path(place)) != held[place]
                    except (OSError, ValueError):
                        return True  # what cannot be measured is not known to be as it was
                moved = {place for place in set(places.values()) if changed(place)}
                altered.update(name for name in found if places.get(name) in moved)
            return found
        except BaseException:
            stop.set()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
            for top in apart:
                try:
                    shutil.rmtree(top)
                except OSError:
                    _open_up(top)  # a check may have closed a directory it left (see _open_up)
                    shutil.rmtree(top, ignore_errors=True)


def _beside(check: dict) -> bool:
    """Whether ``check`` may run in a private copy of its tree, beside other checks: any check but a
    compiled one. A copy holds the tree's files and not the verifier's build of them (_copy_tree), so a
    compiled check would build the whole project in each copy it ran in, each time. The compiled checks of
    a tree run in the tree, one after another, and share one build: also in a trial of designed files
    and in a baseline, where the other checks go to copies first."""
    return not is_compiled(check)


def _build_seconds(checks: list[dict]):
    """What the builds of the compiled checks among ``checks`` may take together, in seconds: for a batch
    that another machine runs, whose time is asked by what its checks may take. A check's own timeout is
    its program's, and the build before it is no part of that. The checks of one language share a build
    directory in their tree (nanolize.compiled.build_directory: one for its tests, scenarios and
    benchmarks), so their builds count once, with the longest of their limits (each command's
    ``--timeout``, else BUILD_TIMEOUT): the first of them builds the project and the others the little
    that is theirs. 0 for a batch without a compiled check, whose request is the number it was."""
    limits = {}
    for check in checks:
        if not is_compiled(check):
            continue
        try:
            from . import compiled
            parsed = compiled.parse_command(check["argv"])
        except ValueError:
            continue
        language = parsed["language"]
        limits[language] = max(limits.get(language, 0), parsed["options"].get("timeout") or BUILD_TIMEOUT)
    return sum(limits.values())


def _limited(result: dict, check: dict, limit) -> dict:
    """``result`` of a run of ``check`` under ``limit`` seconds (None: its declared timeout), naming
    that limit where it decided something (see _run_checks). The limit is the run's: a compiled check
    whose build gave no program ran nothing under it, and one whose build ran out of time names the
    build's own limit already (_not_built)."""
    if limit is not None and build_outcome(result) is None and (
            result.get("status") == "timed_out" or result.get("duration_seconds", 0) > check["timeout"]):
        result["timeout_seconds"] = limit
    return result


def _same_observation(check: dict, first: dict, second: dict) -> bool:
    """Whether two runs of a check observed the same: status, exit code, cases and, for an output check, output."""
    return (first.get("status") == second.get("status") and first.get("exit_code") == second.get("exit_code")
            and first.get("case_status") == second.get("case_status")
            and (check.get("compare") != "output" or all(first.get(stream + "_sha256") == second.get(stream + "_sha256")
                                                          for stream in ("stdout", "stderr"))))


def _sent(checks: list[dict]) -> list[dict]:
    """``checks`` as they leave this process for another (a batch on a compute node). A check's
    deadline of its caller is a moment on this machine's monotonic clock (``_until``), which
    counts from this machine's start and means nothing on another: what is sent is the seconds
    that are left of it (``_left``), which the process that runs the check turns into a moment of
    its own clock (_run_check), and the time of day they were counted at (``_asked``), so that
    what passes before the other process takes them (a wait for a node) is taken off."""
    now = time.monotonic()
    return [{**{key: value for key, value in check.items() if key != "_until"}, "_left": max(0.0, check["_until"] - now),
             "_asked": time.time()}
            if type(check.get("_until")) in (int, float) else check for check in checks]


def _received(checks: list[dict]) -> list[dict]:
    """``checks`` as the process that runs them takes them: the seconds that were left of a caller's
    deadline when a check was sent (``_left``, _sent) are a moment of this process's own clock,
    counted from now (``_until``)."""
    # A check that has nothing left when it is taken (the wait used it up) is still started, and ends at once
    # as one that ran out of its time (timed_out): its result says that it was run and how, not "not started".
    now, day = time.monotonic(), time.time()

    def left(check):
        # Less what passed since they were counted, by the two machines' times of day (as far apart as their
        # clocks are); a time of day that lies ahead of this one takes nothing off.
        asked = check.get("_asked")
        return max(0.0, check["_left"] - (max(0.0, day - asked) if type(asked) in (int, float) else 0.0))
    return [{**{key: value for key, value in check.items() if key not in ("_left", "_asked")}, "_until": now + left(check)}
            if type(check.get("_left")) in (int, float) else check for check in checks]


def run_each(root: Path, checks: list[dict], stop: list | None = None) -> list[dict]:
    """Run ``checks`` one after another where the job's checks run (a node, or here); with ``stop``
    (positions in ``checks``) the run ends after the first of those that does not pass. One the
    job's owner excluded because it cannot be executed here (check_executor.excluded) did not
    run: it neither passes nor ends the run. The owner's delivery checks and a run_checks call:
    no comparison, no repeats."""
    from . import check_executor
    remote = check_executor.remote() if checks else None  # nothing to run: nothing is sent
    if remote is not None:
        value = remote.call("run_each", sum(check["timeout"] for check in checks) + _build_seconds(checks), root=str(root),
                            checks=_sent(checks), stop=stop)
        if value is not None:
            return keep_records_readable(value)
    results, checks = [], _received(checks)
    with _batch():
        for position, check in enumerate(checks):
            results.append(_run_check(Path(root), check))
            if (stop and position in stop and results[-1]["status"] != "passed"
                    and results[-1].get("reason") != check_executor.EXCLUDED):
                break
    return keep_records_readable(results)


def _record_bytes(value) -> int:
    """The bytes ``value`` takes in a record as records.write_json writes it, where it stands as
    deep as a check's result in a comparison (three levels down; a little more than it takes
    where it stands higher)."""
    text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)
    return len(text.encode("utf-8")) + 6 * (text.count("\n") + 1)


def beyond_always_kept(result: dict) -> bool:
    """Whether the report of ``result`` is one that can give its cases up for a record's size: more
    cases, or more bytes of their identifiers, than a record always keeps (ALWAYS_KEPT_CASES,
    ALWAYS_KEPT_CASE_BYTES). Asked where the cases are given up (keep_records_readable) and where a
    saved record is held to what a capture of another plan would keep
    (capability_verification._fits_alike)."""
    cases = result.get("case_status")
    return isinstance(cases, dict) and (len(cases) > ALWAYS_KEPT_CASES or sum(
        len(identity.encode("utf-8")) for identity in cases) > ALWAYS_KEPT_CASE_BYTES)


def _without_case_evidence(result: dict) -> None:
    """Give up what ``result`` holds of its case report, as if the report had not been read: the
    run is then judged by how it ended. The result says why (RECORDS_TOO_LARGE). It is no longer
    marked as one a private copy may run: what a copy observes of it is compared case by case."""
    for key in (*_CASE_EVIDENCE, "parallel_safe"):
        result.pop(key, None)
    result.update(case_evidence="unavailable", case_evidence_reason=RECORDS_TOO_LARGE)


def keep_records_readable(results: list[dict], beside=0, limit: int | None = None) -> list[dict]:
    """Give up as little case evidence of ``results``, one batch of checks, as leaves the record
    that will hold them within the bound it is read with (``limit``; records.MAX_RECORD_BYTES
    where none is given); returns ``results``.

    The record holds each result once: the baseline that is being captured, or the record of a
    run of the owner's checks. ``beside``: the bytes of what else the record holds, as far as
    its writer can measure it, or a function that measures them, called only where a report
    could give its cases up; _RECORD_MARGIN stands for the rest. Nothing is given up while the
    results, measured whole as a record writes them, fit beside that.

    A comparison of these results with a candidate's is not measured here. It was, while a
    comparison was read with the 32 MiB of every record: the results had to fit twice beside
    the plan and the scope evidence, with every identifier of a large report once more for a
    candidate that fails every case while importing (``module_failures``), and the baseline of
    a real job, 17 MiB itself with one report of 51,511 cases, stood at 28 of those 32 MiB. A
    comparison now has a bound of its own (records.MAX_COMPARISON_BYTES), and what it is made
    of cannot reach that: each result twice and its identifiers once more, the scope evidence
    and the lists of changed files are within three times the baseline, which holds the
    results, that evidence and the snapshot, and the plan is a record of 32 MiB itself (four
    such records are 128 MiB; that job's comparison was 21 MiB). What a candidate prints
    beyond that is measured where the comparison is saved (keep_comparison_readable).

    Only a report beyond ALWAYS_KEPT_CASES or ALWAYS_KEPT_CASE_BYTES can give its cases up (see
    there): before such reports were read they gave no case evidence at all, so a job loses
    nothing it had, and where giving all of them up is not enough the record is as large as it
    was then (a baseline beyond its bound is refused where it is written: write_sealed).

    Of those reports the one that frees the least and suffices alone goes, so that a small
    overshoot does not take a large suite; where none suffices alone the one that frees the
    most goes, and the rule is asked again. Of two that free as much the first by name. A
    scenario's report is never one of them (scenarios.MAX_CASES).

    A baseline is held to this when it is captured, before validity is assessed and before any
    author is called. A candidate's run then gives up the cases of the same checks and no others
    (as_candidate), so both sides are judged alike.
    """
    large = [index for index, result in enumerate(results) if isinstance(result, dict) and beyond_always_kept(result)]
    if not large:  # as nearly always: every report is one that was always read, and nothing is measured
        return results
    sizes = {index: _record_bytes(result) for index, result in enumerate(results) if isinstance(result, dict)}
    excess = (sum(sizes.values()) + (beside() if callable(beside) else beside) + _RECORD_MARGIN
              - (MAX_RECORD_BYTES if limit is None else limit))
    if excess <= 0:
        return results
    frees = {index: sizes[index] - _record_bytes(
        {key: value for key, value in results[index].items() if key not in _CASE_EVIDENCE}) for index in large}
    while excess > 0 and frees:
        enough = [index for index in frees if frees[index] >= excess]
        index = min(enough or frees, key=lambda index: (
            frees[index] if enough else -frees[index], str(results[index].get("name"))))
        excess -= frees.pop(index)
        _without_case_evidence(results[index])
    return results


@contextlib.contextmanager
def _for_side(checks: list[dict], name: str, manifest: dict | None = None):
    """``checks`` as one batch of the side ``name`` runs them ("original": what runs on the
    original's tree; "candidate": on a candidate's; any other word: on a tree that is neither).
    Where cache or asset directories are declared, each check that is yielded carries them and
    the side whose directory it writes there (check_sandbox.SIDE), so it can be run as it is by
    anything: here, in a process of its own that is handed the check as data, on a node.

    What is declared is what the checks carry themselves, what their job declares (the context,
    check_sandbox.sided) and ``manifest``, for a caller outside a job whose checks do not carry
    the manifest's lists (a plan's own entries, a command built for a probe): all the caller has
    to name is the side. Which directory a side is, and when it goes, is check_sandbox.sided's
    rule: one for everything a job runs on the original, one for each candidate, and for a batch
    outside a job one of its own that goes when the batch has run. With nothing declared the
    checks are yielded as they are."""
    from . import check_sandbox
    declared = {kind: [*dict.fromkeys([*(directory for check in checks for directory in check.get(field, ())),
                                       *((manifest or {}).get(kind) or ())])]
                for kind, field in (("cache_directories", "caches"), ("asset_directories", "assets"))}
    with check_sandbox.sided(name, declared) as side:
        if side is None:
            yield checks
        else:
            lists = check_sandbox.declared()
            yield [{**check, **{field: [*dict.fromkeys([*check.get(field, ()), *lists[field]])]
                                for field in ("caches", "assets") if check.get(field) or lists[field]},
                    check_sandbox.SIDE: side} for check in checks]


def _run_checks_of(side: str, root: Path, checks: list[dict], *arguments, **options) -> list[dict]:
    """_run_checks for one batch of the side ``side`` (_for_side): a comparison of a candidate
    ("candidate"), the checks of a tree that is neither side's ("scope")."""
    with _for_side(checks, side) as sided:
        return _run_checks(root, sided, *arguments, **options)


# The comparisons whose captured output no later step reads, by their status: the candidate passed the check, or
# the check is of a retired capability and did not run on the candidate. See keep_comparison_readable.
_SETTLED = frozenset({"passed", "out_of_scope"})
# The characters a stream keeps at its start and at its end where a comparison gives its captured output up.
_KEPT_OUTPUT = 4096
# What a comparison's record gains after it was measured: the rewrite's evidence, and in a fixed job its progress
# and the summary of the performance comparison (numbers, flags and ids).
_COMPARISON_MARGIN = 16 * 1024 * 1024


def _written_bytes(value) -> int:
    """The bytes of the file records.write_json writes for ``value``."""
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False).encode("utf-8")) + 1


def _cut_output(text):
    """A captured stream with its first and last _KEPT_OUTPUT characters and, between them, how many were given
    up; a stream that is not much longer than that is as it was."""
    if not isinstance(text, str) or len(text) <= 2 * _KEPT_OUTPUT + 100:
        return text
    return (text[:_KEPT_OUTPUT] + "\n[" + str(len(text) - 2 * _KEPT_OUTPUT) + " characters given up: "
            + RECORDS_TOO_LARGE + "]\n" + text[-_KEPT_OUTPUT:])


def keep_comparison_readable(report: dict, limit: int | None = None) -> dict:
    """Give up as little captured output as leaves the record of ``report``, a comparison of a
    candidate with the original, within the bound a comparison is read with
    (records.MAX_COMPARISON_BYTES less _COMPARISON_MARGIN, or ``limit``); returns ``report``,
    changed in place.

    A job saves a comparison whatever its size and reads it from its ledger without a bound. What
    shows the job reads it with a bound, and so does a fixed job its own copy: beyond it the run
    page says "record too large" and a fixed job stops at its decision. What the original's runs
    hold is within that bound by far (keep_records_readable); what a candidate prints is not
    foreseen there, and every check may capture MAX_OUTPUT_BYTES a stream. So the record is
    measured whole, as it will be written, before anything keeps it.

    A reduced record gives every later reader the answers the whole one gives. So nothing is
    given up but the text of the two streams (``stdout``, ``stderr``; _cut_output) that the runs
    of a settled check captured (_SETTLED), the bulkiest check first, until the record fits: no
    step reads that text once the check is compared, and the streams' digests stay, by which an
    output is told from another. Everything else stays as it is. The cases a run reported stay
    for every check: the obligation ledger is made again of the saved record (whether a run
    executed any case: report_site, workflow), and what the original showed of a check is told
    apart by them (controller_memory.compared_with), so a record without them would call a check
    that ran nothing verified and would hide a verdict that changed. A check that failed or
    decided nothing keeps its output too, since a repair reads it, and so does a count check
    (``count_checks``).

    The record says what it gave up under ``given_up``: the reason (RECORDS_TOO_LARGE), the
    ``bytes`` it had and the ``limit``, and under ``output`` the names of the checks. Where that
    is not enough it says ``still_too_large`` and is written as it is; what shows the job then
    names the record as too large.
    """
    limit = MAX_COMPARISON_BYTES - _COMPARISON_MARGIN if limit is None else limit
    size = _written_bytes(report)
    if size <= limit:
        return report
    given = report["given_up"] = {"reason": RECORDS_TOO_LARGE, "bytes": size, "limit": limit}
    settled = [check for check in report.get("checks") or [] if isinstance(check, dict) and check.get("status") in _SETTLED]
    sides = lambda check: [side for side in ("baseline", "current") if isinstance(check.get(side), dict)]
    frees = lambda run: sum(_record_bytes(run[stream]) - _record_bytes(_cut_output(run[stream]))
                            for stream in ("stdout", "stderr") if stream in run)
    ranked = sorted(((sum(frees(check[side]) for side in sides(check)), str(check.get("name")), index)
                     for index, check in enumerate(settled)), key=lambda item: (-item[0], item[1]))
    for freed, name, index in ranked:
        if not freed:
            break
        if size <= limit:
            size = _written_bytes(report)  # what was estimated, measured
            if size <= limit:
                break
        for side in sides(settled[index]):
            run = settled[index][side]
            if frees(run):
                # A copy: the run may be the baseline's own result, which the comparison was made of.
                settled[index][side] = {**run, **{stream: _cut_output(run[stream]) for stream in ("stdout", "stderr") if stream in run}}
        given.setdefault("output", []).append(name)
        size -= freed
    if _written_bytes(report) > limit:
        given["still_too_large"] = True
    return report


def _run_checks(
    root: Path, checks: list[dict], inputs: dict, blocked: set[str] | None = None,
    *, repeat_output: bool = False, repeat_light: tuple[int, float] | None = None,
    timeouts: dict | None = None, parallel: set[str] | None = None, probe_copies: bool = False,
    expected: dict | None = None, vary: bool = False, elsewhere: bool | str | Path = False,
    heavy_alone: list[str] | None = None,
) -> list[dict]:
    """Run checks in order; baselines repeat each passing output check in place (``vary``: each
    repeated run under another hash seed, see _repeat_stability). ``timeouts``
    (check name to seconds, see candidate_timeouts) replaces a check's declared timeout for this
    run. A result says so in ``timeout_seconds`` where the other limit decided something: the
    run ran out of it, or ran past the declared one. A run that stayed within its declared
    timeout records nothing, so its result does not vary with how long the original happened
    to take in this job.

    The batch runs where the job's checks run (check_executor): on a compute node as one scheduler
    job, or here. Where more than one worker is allowed, checks may run at once, each in a private
    copy of the tree, under two rules that keep the evidence what it was:

    - ``probe_copies`` (a baseline): the checks that are compared by their cases or their exit run
      in copies first, beside each other, each at least twice (_observed_in_copies). One that passed
      and observed the same every time, in a copy that its checks left as it was, is settled by
      that: its result is the copy's (``ran_in`` copy) and it is marked ``parallel_safe``; where its
      first run in its copy took longer than the light limit, the result also names the run that
      says whether it is light (WEIGHED). Every
      other check runs in the tree, in order, as with one worker; of those, an output check that
      passes also runs once in a copy and is marked ``parallel_safe`` when it observes the same
      there, and a check that did not settle in a copy is never marked. A baseline whose
      candidates will run in another tree than this one (``elsewhere``: the freeze of a job that
      keeps the original in a worktree of its own; the tree a candidate is compared in where
      the caller knows it, else True) also asks of each output check that is no
      scenario whether what it prints depends on the tree (_ask_of_the_tree); with one worker
      that is the one thing such a baseline runs in a copy. Any other baseline asks nothing of
      it: a capture by hand and a fixed job compare in the tree the baseline ran in, where the
      path is the same on both sides. A batch that asks for other seeds (``vary``: the trial of
      designed files) runs every check in a copy first, its repeats under those seeds, and one
      is settled there only when the copy holds every file it held before, by the trial's own
      complete comparison (_tried_in_copies); what did not settle runs in the tree, in order,
      where the trial looks for what a file left behind.
    - ``parallel`` (a candidate; the names a baseline marked): those checks run at once in copies,
      and only a pass that observes what the baseline observed counts (``expected``: the baseline's
      observation by name: status, exit code, cases and, for an output check, output). Whatever
      else a copy shows runs again in the sealed tree, alone, and that run is its result: running
      beside others never records a failure, or a difference, the tree does not show.

    A baseline of a job remembers what each check took that passed alone, in the tree or in the
    one run alone a slow check gets in a copy (check_executor.timed_alone), and the job's later
    baselines are told which of their checks took longer than the light limit so (``heavy_alone``: what the process that sends a batch
    to a node tells it; a caller names none): such a check is settled by its copy though it was
    slow there too (_observed_in_copies). A capture that is no job's remembers and is told nothing.
    """
    from . import check_executor
    marks = None
    if probe_copies and repeat_light and not vary and heavy_alone is None:
        # A baseline with a light limit, in the process that knows the job (a node is told with the batch).
        marks = {check["name"]: _alone_mark(check, inputs.get(check["name"], {})) for check in checks}
        heavy_alone = check_executor.heavy_alone(marks, repeat_light[1])
    results = _run_checks_where(root, checks, inputs, blocked, repeat_output=repeat_output, repeat_light=repeat_light,
                                timeouts=timeouts, parallel=parallel, probe_copies=probe_copies, expected=expected,
                                vary=vary, elsewhere=elsewhere, heavy_alone=heavy_alone)
    if marks is not None:
        check_executor.timed_alone(results, marks)
    return results


def _alone_mark(check: dict, frozen: dict) -> str:
    """What makes ``check`` the check whose time alone a job remembered: what it runs (the check without
    the fields a caller adds for one run, whose names start with an underscore) and the inputs it
    is frozen with (``frozen``: its scripts and input files by their fingerprints). A designed file
    that a later round wrote again is another check under the same name."""
    return _digest_settings({"check": {key: value for key, value in check.items() if not key.startswith("_")},
                             "inputs": frozen})


def _run_checks_where(root, checks, inputs, blocked, *, repeat_output, repeat_light, timeouts, parallel, probe_copies,
                      expected, vary, elsewhere, heavy_alone):
    """_run_checks where the job's checks run: on a compute node as one batch, or here."""
    from . import check_executor
    remote = check_executor.remote() if checks else None  # nothing to run: nothing is sent
    if remote is not None:
        tell = PROGRESS.get()
        if tell is not None:
            # The node runs the batch as one scheduler job: how far it is there is not known here.
            settings = remote.settings
            tell(total=len(checks), done=0, at_once=max(1, settings.get("workers") or settings.get("cpus") or 1), place="compute_node")
        runs = max(2 if repeat_output else 1, repeat_light[0] if repeat_light else 1)
        if probe_copies:
            # Where the node settles checks in copies (_observed_in_copies: each runs there at least twice; a
            # trial's, _tried_in_copies: each as often as in the tree), those that did not settle run in the
            # tree as without copies. A job with one check worker asks for one run more than the tree's, the
            # probe in a copy, as it did before copies settled anything.
            runs += max(2, runs) if _beside_on_node(remote) else 1
            if elsewhere:
                # A check whose output differed in its copy is asked again (_ask_of_the_tree): once more in
                # the tree, and where the first copy ran beside others once more in a copy, alone.
                runs += 2 if _beside_on_node(remote) else 1
        seconds = runs * sum((timeouts or {}).get(check["name"], check["timeout"]) for check in checks)
        seconds += _build_seconds(checks)  # nothing for a batch without a compiled check
        value = remote.call("_run_checks", seconds, root=str(root), checks=_sent(checks), inputs=inputs,
                            blocked=sorted(blocked or ()), repeat_output=repeat_output,
                            repeat_light=list(repeat_light) if repeat_light else None, timeouts=timeouts,
                            parallel=sorted(parallel or ()), probe_copies=probe_copies, expected=expected,
                            # named only where asked for: any other batch is as it was
                            **({"vary": True} if vary else {}),
                            **({"elsewhere": True if elsewhere is True else str(elsewhere)} if elsewhere else {}),
                            **({"heavy_alone": sorted(heavy_alone)} if heavy_alone else {}))
        if value is not None:
            return value
    with _batch():
        return _run_checks_here(root, checks, inputs, blocked, repeat_output=repeat_output, repeat_light=repeat_light,
                                timeouts=timeouts, parallel=parallel, probe_copies=probe_copies, expected=expected,
                                vary=vary, elsewhere=elsewhere, heavy_alone=heavy_alone)


def _beside_on_node(remote) -> bool:
    """Whether the node that ``remote`` (check_executor.remote) sends a batch to runs more than one
    check at once there (check_executor.workers on the node), as the process that sends the batch
    can tell from the job's check executor setting: by its ``workers`` where the setting names
    them (the owner's, or what parallel mode widened them to); else by the CPUs its owner asked
    for (``cpus``: the node then runs as many checks at once as its allocation has CPUs); else
    one at a time. It is what the executor tells the node with the batch
    (check_executor.SlurmExecutor._submit_once)."""
    settings = remote.settings
    return (settings.get("workers") or settings.get("cpus") or 1) > 1


def _run_checks_here(root, checks, inputs, blocked, *, repeat_output, repeat_light, timeouts, parallel, probe_copies,
                     expected, vary=False, elsewhere=False, heavy_alone=None):
    """_run_checks where this process runs the batch (this machine, or a node's worker)."""
    from . import check_executor
    workers = check_executor.workers()
    early, unsettled = {}, set()
    # How far the batch is, for whoever asked to be told (PROGRESS): the checks whose result stands, of how
    # many, and how many may run beside each other now. Told from the copies' threads too, so under a lock.
    tell, settled, telling = PROGRESS.get(), set(), threading.Lock()

    def stands(name, at_once):
        if tell is None:
            return
        with telling:
            if name is not None:
                settled.add(name)
            tell(total=len(checks), done=len(settled), at_once=at_once)
    if probe_copies and workers > 1 and not vary:
        early, unsettled = _observed_in_copies(root, checks, inputs, blocked, repeat_light, timeouts, workers,
                                               heavy_alone)
    elif probe_copies and workers > 1:
        # A batch that asks for other seeds (a trial of designed files): a copy's repeats take those seeds,
        # and what a check leaves in its copy is looked for there, as the trial looks for it in the tree.
        early, unsettled = _tried_in_copies(root, checks, inputs, blocked, repeat_output, repeat_light, timeouts, workers)
    if parallel and workers > 1 and not (repeat_output or repeat_light):
        ready = [check if (timeouts or {}).get(check["name"]) is None else {**check, "timeout": timeouts[check["name"]]}
                 for check in checks
                 if check["name"] in parallel and check["name"] not in (blocked or set()) and not is_compiled(check)
                 and _refresh_inputs(root, {check["name"]: inputs.get(check["name"], {})})[check["name"]]
                 == inputs.get(check["name"], {})]
        declared, given = {check["name"]: check for check in ready}, {check["name"]: check for check in checks}

        def counts(name, result):
            # Only a pass that observed what the baseline did counts; the rest run again below, in the tree.
            return result["status"] == "passed" and (expected is None or (
                name in expected and _same_observation(declared[name], expected[name], result)))
        beside = max(1, min(workers, len(ready)))
        stands(None, beside)
        for name, result in _in_copies(root, ready, workers, ended=None if tell is None else (
                lambda name, result: stands(name, beside) if counts(name, result) else None)).items():
            if counts(name, result):
                early[name] = {**_limited(result, given[name], (timeouts or {}).get(name)), "ran_in": "copy"}
    results = []
    for check in checks:
        frozen = inputs.get(check["name"], {})  # the check's own frozen inputs
        if results:
            stands(results[-1]["name"], 1)  # the tree runs one check at a time
        else:
            stands(None, 1)
        if check["name"] in early:
            results.append(early[check["name"]])
            continue
        if check["name"] in (blocked or set()):
            results.append(
                {
                    "name": check["name"],
                    "status": "not_run",
                    "exit_code": None,
                    "reason": "original_repository_reference",
                }
            )
        elif _refresh_inputs(root, {check["name"]: frozen})[check["name"]] != frozen:
            results.append(
                {
                    "name": check["name"],
                    "status": "not_run",
                    "exit_code": None,
                    "reason": "verification_inputs_changed",
                }
            )
        else:
            limit = (timeouts or {}).get(check["name"])
            result = _limited(_run_check(root, check if limit is None else {**check, "timeout": limit}), check, limit)
            runs = 1
            if result["status"] == "passed":
                if repeat_light and result.get("duration_seconds", math.inf) <= repeat_light[1]:
                    runs = repeat_light[0]  # Leaf test validity repeats every light check.
                if repeat_output and check["compare"] == "output":
                    # One observation cannot show that an output oracle is repeatable.
                    runs = max(runs, 2)
            if (vary and repeat_light and result["status"] == "passed"
                    and result.get("duration_seconds", math.inf) > repeat_light[1]):
                # A trial's file whose first run was over the limit: one more run says whether the file is heavy
                # or its first run was (_light_by_a_repeat). A baseline's check keeps what a first run over the
                # limit always meant here: heavy, after that one run.
                _light_by_a_repeat(root, check, result, repeat_light, REPEAT_IN_TREE)
            elif runs > 1:
                result["stability"] = _repeat_stability(root, check, result, runs, vary)
            results.append(result)
    if results:
        stands(results[-1]["name"], 1)
    if probe_copies and workers > 1:
        declared = {check["name"]: check for check in checks}
        # Those the copies settled are marked already; one that did not settle there is not asked again.
        passed = [result for result in results if result.get("status") == "passed" and result["name"] not in early]
        # A compiled check is not asked in a copy (_beside): it is never marked as one that may run beside others.
        probed = [result for result in passed if result["name"] not in unsettled and _beside(declared[result["name"]])]
        # A baseline that asks makes its copies at paths as long as the candidate's tree's, where it knows that
        # tree: an output laid out by the length of the path then shows in the copy what a candidate will print.
        where, length = {}, path_length(elsewhere) if elsewhere and elsewhere is not True and not vary else None
        again = _in_copies(root, [declared[result["name"]] for result in probed], workers, places=where,
                           length=length) if probed else {}
        for result in passed:  # a check no copy could run is not marked safe
            result["parallel_safe"] = result["name"] in again and _same_observation(
                declared[result["name"]], result, again[result["name"]])
        if elsewhere and not vary:
            # The same runs, read once more: they ran beside each other, so what differed there is asked again.
            _ask_of_the_tree(root, declared, [result for result in passed if _tree_can_show(declared[result["name"]], result)],
                             again, where, beside=True, length=length)
    elif probe_copies and elsewhere and not vary:
        # One worker: nothing runs beside anything, and no check is marked as one that may. A baseline
        # whose candidates run in another tree still asks the one thing a second tree shows, of the
        # checks it can be said of: each passing output check that is no scenario runs once more, in
        # one copy of the tree.
        declared = {check["name"]: check for check in checks}
        probed = [result for result in results if _tree_can_show(declared[result["name"]], result)]
        where, length = {}, path_length(elsewhere) if elsewhere is not True else None
        again = _in_copies(root, [declared[result["name"]] for result in probed], 1, places=where,
                           length=length) if probed else {}
        _ask_of_the_tree(root, declared, probed, again, where, beside=False, length=length)
    return results


def _tree_can_show(check: dict, result: dict) -> bool:
    """Whether a run of ``check`` in a copy of the tree can show that its output depends on the tree
    (_ask_of_the_tree), given its ``result`` in the tree: an output check that is no scenario
    (a scenario's runner replaces the tree's path in what it records, and its output is its
    cases), passed there, and printed the same in every repeated run there. An output that
    differs from run to run in one tree is no oracle already (unstable_baseline_output), and
    nothing a second tree shows of it could be laid to the tree."""
    stability = result.get("stability") if isinstance(result.get("stability"), dict) else {}
    return (check.get("compare") == "output" and not check.get("scenario") and result.get("status") == "passed"
            and not is_compiled(check)  # a copy has no build of the tree: it would build the project to answer
            and stability.get("exit_stable") is not False and stability.get("output_stable") is not False)


def _differs_in_copy(check: dict, result: dict, copied: dict | None):
    """The streams in which a run of ``check`` in a private copy of the tree (``copied``) printed
    something else than its run in the tree (``result``), in the order stdout, stderr; None where
    that run says nothing of what the check prints: no copy ran it, or it ended there in another
    way (not passed, another exit code, other cases)."""
    if (copied is None or copied.get("status") != "passed" or copied.get("exit_code") != result.get("exit_code")
            or copied.get("case_status") != result.get("case_status")):
        return None
    return [stream for stream in ("stdout", "stderr") if copied.get(stream + "_sha256") != result.get(stream + "_sha256")]


def _ask_of_the_tree(root: Path, declared: dict, results: list, copies: dict, places: dict, *, beside: bool,
                     length=None) -> None:
    """Find, for a baseline whose candidates run in another tree, the output checks whose output
    depends on the tree, and mark their results. ``results``: the tree's results of the checks that
    can be asked (_tree_can_show); ``copies``: by name, each one's run in a private copy of the tree,
    which holds the same files at another path (``places``: that path, by name); ``beside``: those
    runs were made beside each other; ``length``: how long the path of the tree is that a candidate
    will be compared in (path_length), where the caller knows that tree.

    The original runs in one tree and every candidate in another, so an output that names its tree
    can never be a candidate's: compared as it is, the check would regress on every candidate,
    whatever the candidate did (in one job two checks whose warnings named the worktree did, and
    the pair of jobs was cancelled after 165 minutes). So the baseline says it when it is captured.

    One run in a copy that printed something else is not yet that. It ran later than the tree's
    runs, and with several workers beside the other checks' runs, so what differs may be the
    moment (an output that holds the time) or the neighbours (a port of the machine, a file the
    checks share) and not the place. A check whose copy printed something else is therefore asked
    again, each such check by itself:

    - where the first runs were made beside each other, once more in a copy, alone (the checks
      that differed, one after another in one copy). A check that then prints what the tree
      printed was disturbed by what ran beside it: it is not marked (and stays without
      ``parallel_safe``, as before);
    - then once more in the tree. A check that no longer prints there what its first run
      printed varies from run to run, however alike its first two runs were: that run is added
      to its record of repeated runs (``stability``), and the baseline reports it as
      unstable_baseline_output (or as flaky where it ended otherwise);
    - only a check that alone in a copy still differs from the tree, while the tree still prints
      what it printed first, depends on the tree.

    Its result is then marked: ``tree_dependent`` names the streams that differ (``streams``),
    whether the copy's output reads as the tree's once the tree's path stands where the copy's
    stood (``paths_alone``; assertion_feedback.rerooted: the path as given and as resolved, and
    addresses. True: the whole difference is the path of the tree, and a candidate's output can
    be read the same way. False where something else differs too, the tree's base name, a
    listing in another order, or an output was not kept: then nothing of those streams can be
    held against a candidate), how the look that decided it was made (``look``: how long the
    copy's path was and how long the candidate's tree's is, each as a process there reads it,
    and whether the one was as long as the other: where it was not, ``paths_alone`` is False
    because nothing could be looked at, not because the outputs differ by more) and, where
    both outputs were kept, where they first differ
    (assertion_feedback.first_difference: ``stream``, ``line``, the two lines as an author may
    read them, and ``not_shown`` when those lines differ only in what is masked there).

    The look that decides ``paths_alone`` runs in a copy whose path is exactly as long as the
    path of the tree a candidate will be compared in. A program may lay its line out by the
    length of the path (a column padded to a least width, a line wrapped at 80 columns, a list
    that a pretty printer breaks): in a copy of any other length the original could stand on
    the one side of such a threshold with its copy and every candidate on the other, the mark
    said that nothing but the path differed, and each candidate regressed on white space or a
    line break that no author can change. In a copy as long as the candidate's tree the layout
    shows, the two outputs differ by more than the path, and the stream decides. Where that
    look could not be made so (the caller does not know the candidate's tree, or the directory
    the copies lie in has a longer path already) ``paths_alone`` is False, and a comparison in
    a tree of another length than the look's reads nothing by it either (trees_for).
    observe_baseline reports the marked checks as an issue
    (tree_dependent_output) and a comparison leaves such a difference unverified
    (compare_result). Nothing is normalised: the digests are those of what the check printed, and
    a baseline without the mark compares as it did.

    A check whose look in a copy gave no answer was not asked: no copy ran it (the copy could not
    be made: a file the account cannot read, no room), or it ended otherwise there than in the
    tree (it ran out of time, it failed), in the first look or, having differed beside the
    others, in its look alone. Its result says so (``tree_not_asked``), for whoever reports what
    the baseline could not establish: such a check, should it name its tree, regresses on every
    candidate as it did before the question existed."""
    def unasked(result):
        result["tree_not_asked"] = True

    suspects = []
    for result in results:
        streams = _differs_in_copy(declared[result["name"]], result, copies.get(result["name"]))
        if streams is None:
            unasked(result)  # no copy ran it, or it ended otherwise there: that run says nothing of what it prints
        elif streams:
            suspects.append(result)
    if not suspects:
        return
    lone = {}
    alone = _in_copies(root, [declared[result["name"]] for result in suspects], 1, places=lone,
                       length=length) if beside else copies
    from .assertion_feedback import first_difference, rerooted, unaddressed
    for result in suspects:
        check, copied = declared[result["name"]], alone.get(result["name"])
        there = (lone if beside else places).get(result["name"])
        streams = _differs_in_copy(check, result, copied)
        if beside and streams is None:
            # No copy for the second look, or it ended otherwise there (it ran out of time, it failed):
            # the first look differed beside the others and nothing settled why.
            unasked(result)
            continue
        if not streams:
            continue  # alone it printed what the tree printed: no word about the tree
        again = _run_check(root, check)  # after the copy's run: does the tree still print what it printed?
        if not _same_observation(check, result, again):
            _further_run(check, result, again)
            continue
        reached = path_length(there) if there is not None else None
        look = {"copy_path_length": reached, "candidate_path_length": length,
                # Whether this look could show what a candidate's tree will: False says that nothing was learned
                # of how the output is laid out there, not that the output differs by more than its path.
                "as_long_as_the_candidates": length is not None and reached == length}
        # A cut output is no passing check's (output_limit_exceeded), so what was kept is whole.
        kept = there is not None and all(isinstance(run.get(stream), str) for run in (result, copied) for stream in streams)
        first = first_difference(result, copied) or {}
        result["tree_dependent"] = {
            "streams": streams,
            "paths_alone": (kept and look["as_long_as_the_candidates"]
                            and all(unaddressed(result[stream]) == rerooted(copied[stream], there, root)
                                    for stream in streams)),
            "look": look,
            **{key: first[key] for key in ("stream", "line", "lines", "not_shown") if key in first}}


# On a baseline's result that a copy settled though the check's first run there took longer than the light limit:
# ``{"seconds", "run"}``, the time that says whether the check is light, and the run it is from: the fastest of
# its repeats in the copy (REPEAT_IN_COPY), or one more run alone, in a private copy with nothing beside it
# (ALONE_IN_COPY); and on a result
# of a trial of designed files whose first run was over the limit, in its copy or in the tree, and one of whose
# repeats there was within it (REPEAT_IN_COPY, REPEAT_IN_TREE). The result's
# ``duration_seconds`` stays its first run's: what a batch asks the scheduler's time by, what the knockout matrix
# is expected to take and a candidate's timeout are counted from that, and a candidate's first run on a node
# that has not read the project's files is as slow as this one was (_observed_in_copies).
WEIGHED = "weighed"
REPEAT_IN_COPY, ALONE_IN_COPY = "fastest_repeat_in_copy", "alone_in_copy"
REPEAT_IN_TREE = "fastest_repeat_in_tree"  # of a trial's file that ran in the tree (_light_by_a_repeat)


def weight_seconds(result: dict) -> float:
    """The seconds that say whether the check of the baseline's ``result`` is light (leaf_test_validity:
    whether its leaf's knockout is tried, and whether a designed test is light): of the run the result
    names for that (WEIGHED), else of its first run (``duration_seconds``). ``math.inf`` where it names
    no time."""
    weighed = result.get(WEIGHED)
    seconds = weighed.get("seconds") if isinstance(weighed, dict) else result.get("duration_seconds")
    return seconds if type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0 else math.inf


def _weigh_by_repeats(tree: Path, check: dict, result: dict, repeat_light: tuple[int, float]) -> None:
    """A check that passed in its copy with a first run over the light limit and a repeat there within it
    is light: it ran within the limit beside the others, and its first run carried something that is not
    the check's (sixteen processes that start at once on a node that has not read the project's files).
    It gets the repeats a light check gets (it had one, since its first run did not look light), and its
    result names the fastest of them as the time that says so (WEIGHED). A check whose repeats are over
    the limit too is left as it is: what it takes is asked of one more run, alone (_observed_in_copies)."""
    def fastest():
        took = [item.get("duration_seconds") for item in result["stability"].get("repeats") or [] if isinstance(item, dict)]
        return min((seconds for seconds in took if type(seconds) in (int, float) and seconds >= 0), default=math.inf)
    if fastest() > repeat_light[1]:
        return
    while result["stability"].get("runs", 1) < repeat_light[0]:
        _further_run(check, result, _run_check(tree, check))
    result[WEIGHED] = {"seconds": fastest(), "run": REPEAT_IN_COPY}


def _light_by_a_repeat(tree: Path, check: dict, result: dict, repeat_light: tuple[int, float], run: str) -> None:
    """A file of a trial of designed files whose first run passed and took longer than the light limit is
    run once more where it ran (``tree``: its copy, or the trial's tree), under another seed as a trial's
    repeats are. A repeat within the limit shows that the first run's time was not the file's: the file
    then gets the repeats a light file gets, each under another seed, and its result names the fastest
    of them as the time that says so (WEIGHED, with ``run``: REPEAT_IN_COPY or REPEAT_IN_TREE). Its
    ``duration_seconds`` stays its first run's. Where the repeat is over the limit too, the result holds
    the two runs and names no such time: the file is one that is not light, as it was after one run.

    The repeat's time alone is asked, as of a baseline's check (_weigh_by_repeats), and not whether it
    passed: that is what the repeats are for. A file whose repeat ended within the limit and did not
    pass is refused for not repeating, and its knockout says what it says. Before, such a file was
    held to its first run's time: its designer was told that it does not repeat and, beside that,
    that it is not light and that its knockout was not run for its weight, which no run had shown
    (its first run may have carried the node's start as much as any other file's).

    Before, the first run decided alone, and a trial's batch meets a node as a capture's does: its first
    files start on one that may not have read the project's files, where a first run took 19 to 54 s
    longer than its repeats. In a copy such a file went to the tree and ran there three times, one after
    another; where it ran in the tree from the start (a batch of one file, one check worker, a file of a
    compiled language), it was refused as not light for the node's start."""
    runs = max(2, repeat_light[0])
    seed = _repeat_seeds(result, runs, True)[0]
    again = _run_check(tree, {**check, "_hash_seed": seed} if seed else check)
    seconds = again.get("duration_seconds")
    light = type(seconds) in (int, float) and 0 <= seconds <= repeat_light[1]
    result["stability"] = _repeat_stability(tree, check, result, runs if light else 2, True, made=[again])
    if light:
        took = [item.get("duration_seconds") for item in result["stability"]["repeats"]]
        result[WEIGHED] = {"seconds": min(value for value in took if type(value) in (int, float) and value >= 0), "run": run}


def _further_run(check: dict, result: dict, again: dict) -> None:
    """Add one more run of ``check`` in the tree (``again``) that did not observe what its first run
    (``result``) observed to the result's record of repeated runs, as _repeat_stability would have
    recorded it had it been one of them: the baseline is then no stable oracle of the check
    (repair_policy.unstable_checks reads the record)."""
    stability = result.get("stability") if isinstance(result.get("stability"), dict) else None
    if stability is None:
        stability = result["stability"] = {"runs": 1, "exit_stable": True, "output_stable": True, "repeats": []}
    exit_stable = (again.get("status") == result.get("status") and again.get("exit_code") == result.get("exit_code")
                   and again.get("case_status") == result.get("case_status"))
    stability["runs"] = stability.get("runs", 1) + 1
    stability["exit_stable"] = bool(stability.get("exit_stable", True) and exit_stable)
    stability["output_stable"] = bool(stability.get("output_stable", True) and _same_observation(check, result, again))
    stability["repeat"] = {key: again.get(key) for key in _REPEAT_FIELDS}
    stability.setdefault("repeats", []).append(_repeat_record(check, result, again))
    from . import own_release_watch
    own_release_watch.joined(result, [again])  # what this run read of a lent release as well


def _observed_in_copies(root, checks, inputs, blocked, repeat_light, timeouts, workers, heavy_alone=None):
    """A baseline's checks that running beside each other settles, each in a private copy of the
    tree: ``(results by name, the names that ran in a copy and are not settled by it)``.

    One check after another in the tree is what a baseline's time is made of: every check alone,
    the light ones several times. Where more than one worker is allowed, the checks that are
    compared by their cases or by how they end run in copies instead, as many at once as there are
    workers, and each one's repeats follow its first run in the same copy (at least one repeat,
    also for a check that is not light: a single run in a copy says nothing of whether running
    beside others changes what it shows). A check is settled there when it passed, every repeat
    observed the same (_repeat_stability: status, exit code and cases), and the copy it ran in
    holds, when all its checks have ended, the monitored files and the check's frozen inputs it
    held before (the test a knockout's export is held to; a copy is enumerated without Git, so any
    monitored file that is new, gone or changed counts). Its result is then the first run's, with
    the repeats' record, ``ran_in`` copy and ``parallel_safe``: a candidate's run of it in a copy
    is compared with an observation made the same way.

    Everything else is the tree's to show, as before copies were used: a check that failed, timed
    out or varied in a copy, and every check of a copy that its checks changed, run in the tree in
    order (_run_checks_here), where a check that changes the project is found by the snapshot
    taken after the baseline (observe_baseline). So no failure, no difference and no pass is
    recorded that the tree was not asked about, except the settled passes above. An output check
    never runs here: what it prints may name the tree it ran in, and its oracle is the tree's
    output. A scenario file is the exception (``scenario``): its runner writes the tree's path and
    a case's own directory as placeholders, so what it records is the same in a copy, as the
    trial of designed files has always taken it (_tried_in_copies); its repeats compare what it
    recorded. Fewer than two such checks are left to the tree: nothing would run beside anything.

    A check that passed and whose first run took longer than the light limit (``repeat_light``)
    while others ran beside it answers two questions apart. Whether it may run beside others is
    what its copy showed: it passed, every repeat observed the same, its copy was left clean. So
    it is settled like any other, with ``parallel_safe``, and a candidate's batch runs it in a
    copy. Whether it is light decides whether its leaf's knockout is tried at all
    (leaf_test_validity: heavy_check), and the first run in a copy does not say it: beside
    others a check that starts processes of its own took five times its time alone, and the
    first sixteen checks of a batch, started at once on a node that had not read the project's
    files, each took 46 s more than in their repeats. So the lightness is asked in the cheapest
    way that answers it, and what answers it is on the result (WEIGHED: the seconds, and the run
    they are from), beside the first run's time, which stays the result's ``duration_seconds``:

    - a repeat in the copy that ran within the limit shows that the check is light. It gets the
      repeats a light check gets, the fastest of them is its weight, and nothing of it runs in
      the tree (_weigh_by_repeats);
    - a check that is over the limit in every run of its copy runs once more alone, when the
      others have ended: in a private copy with nothing beside it, one such check after
      another, and that run's time is its weight (the run is one more of its repeats,
      _further_run). Never in the tree: a candidate runs the check in a copy only, so what the
      check leaves where it runs (a log, a data file, a cache: nothing a copy is measured by)
      would lie in the original's tree and in no candidate's, and a check that the tree runs
      would be observed on the original beside something no candidate ever has; and the run
      would come before the checks the tree runs in order. Where the run alone did not pass,
      or did not observe what the first copy observed, or changed its copy, the copies settle
      nothing: the check runs in the tree, in order, unmarked, as any check that failed or
      varied in its copy does, and that run is its result;
    - the run alone is not made where its time is known already (``heavy_alone``: the names of
      the checks that an earlier baseline of the job saw take longer than the limit alone,
      _run_checks): such a check is heavy alone and beside others, and its result names
      no weight but its first run's time, which is over the limit.

    Before, a check whose first run in its copy was over the limit was left to the tree
    altogether: it ran there three times more, it lost its mark, and every comparison of a
    candidate ran it one at a time. A result that names no time counts as one over the limit,
    as it does where the repeats are chosen. A baseline without a light limit (a job without a
    leaf test policy) asks none of this.

    "Changed" is said of the monitored files and the frozen inputs alone, and that is a known
    limit: a check that leaves a file of another kind in its copy (a note, a log, a data file)
    is settled there all the same and never runs in the tree, so nothing that looks at the tree
    after the batch finds that file, as it does with one worker. The trial of designed files,
    which refuses a file for exactly that and repeats each under other seeds, therefore sends
    no check here (_run_checks_here: a batch with ``vary``) but to copies that are compared
    whole after each check (_tried_in_copies); the baselines of a job come here."""
    def frozen(check):
        return inputs.get(check["name"], {})

    ready = [check for check in checks
             if (check.get("compare") != "output" or check.get("scenario")) and check["name"] not in (blocked or set())
             and _beside(check)
             and _refresh_inputs(root, {check["name"]: frozen(check)})[check["name"]] == frozen(check)]
    if len(ready) < 2:
        return {}, set()
    from . import leaf_test_validity
    given = {check["name"]: frozen(check) for check in ready}

    def each(tree, check):
        limit = (timeouts or {}).get(check["name"])
        result = _limited(_run_check(tree, check if limit is None else {**check, "timeout": limit}), check, limit)
        if result["status"] == "passed":
            light = repeat_light and result.get("duration_seconds", math.inf) <= repeat_light[1]
            result["stability"] = _repeat_stability(tree, check, result, max(2, repeat_light[0] if light else 1))
            if repeat_light and not light:
                _weigh_by_repeats(tree, check, result, repeat_light)
        return result

    def watch(tree):
        return leaf_test_validity._signature(tree), _refresh_inputs(tree, given)

    altered, known = set(), set(heavy_alone or ())
    found = _in_copies(root, ready, workers, each=each, watch=watch, altered=altered)
    declared, settled, slow = {check["name"]: check for check in ready}, {}, []
    for name, result in found.items():
        stability = result.get("stability") or {}
        if not (name not in altered and result["status"] == "passed" and stability.get("exit_stable")
                and stability.get("output_stable")):
            continue
        if repeat_light and weight_seconds(result) > repeat_light[1] and name not in known:
            slow.append(name)  # over the limit in every run of its copy: it may run beside others, and is timed alone
        else:
            settled[name] = {**result, "ran_in": "copy", "parallel_safe": True}
    if slow:
        # One copy for them, and one of them in it at a time: alone is what a check's time needs, and the tree is
        # none of a copy's business (a candidate runs these checks in copies and nowhere else).
        def once(tree, check):
            limit = (timeouts or {}).get(check["name"])
            return _limited(_run_check(tree, check if limit is None else {**check, "timeout": limit}), check, limit)

        changed = set()
        alone = _in_copies(root, [declared[name] for name in slow], 1, each=once, watch=watch, altered=changed)
        for name in slow:
            check, result, again = declared[name], found[name], alone.get(name)
            if again is None or name in changed or not _same_observation(check, result, again):
                # (A run that did not pass observed something else than the first copy's pass.) The copies settle
                # nothing: the tree is asked, in order, as of a check that failed or varied in its copy.
                continue
            _further_run(check, result, again)
            settled[name] = {**result, WEIGHED: {"seconds": again.get("duration_seconds"), "run": ALONE_IN_COPY},
                             "ran_in": "copy", "parallel_safe": True}
    return settled, set(found) - set(settled)


def _tried_in_copies(root, checks, inputs, blocked, repeat_output, repeat_light, timeouts, workers):
    """The checks of a trial of designed files (a batch with ``vary``) that running beside each
    other settles, each in a private copy of the tree: ``(results by name, the names that are not
    settled by a copy and are not asked there again)``.

    A trial ran its files one after another in the tree: about 150 files, each three times, were
    most of an hour on a node with eight CPUs. Here every check of the batch runs in a copy, as
    many at once as there are workers, exactly as it would run in the tree: once, and where it
    passed as often again as the tree repeats it (a light check ``repeat_light`` times, an output
    check at least twice), each repeated run under another hash seed than the first
    (_repeat_stability with ``vary``), in the same copy. Scenario checks and count checks run here
    too: a trial's record is no oracle of the job, which captures its baseline again after the
    design.

    A check is settled by its copy when it passed, was light there (where lightness is asked:
    one that is light alone and not beside others is the tree's to time), every repeat observed
    the same, and the copy is as it was when the check has ended. Light there: its first run
    was within the limit, or, where that run was over it, one more run in the same copy was
    within it (_light_by_a_repeat: a first run on a node that has not read the project's files
    carries the node's start, and a file is not heavy for that); such a file then gets its
    repeats like any light file, and its result names the fastest of them beside its first
    run's time (WEIGHED). "As it was" is the trial's own
    complete comparison of a tree (leaf_test_design: every tracked and every untracked,
    non-ignored file, not the monitored ones alone), the check's frozen inputs, and the copy's
    own ``.git`` entry. One check
    uses a copy at a time and the copy is compared after each, so a copy that differs names the
    check that ran in it; that copy is made anew from the tree before another check uses it, and
    one that cannot be made anew is used no more: it is not put back, and the checks that wait
    go to the other copies. The result of a settled check is its first run's with the repeats'
    record, ``ran_in`` copy and ``parallel_safe``: all a result of the tree carries.

    Copies pay where files settle in them. A batch whose files are never light, or each leave
    something behind, runs every file in a copy and again in the tree and makes a copy anew for
    each: with eight workers it is slower than without copies (measured: 1.1 to 1.5 times, more
    for a larger tree). That is left as it is. Giving up after the first files that do not
    settle was tried and taken out: a file kept out of the copies is run in one all the same for
    the ``parallel_safe`` mark, so nothing was saved, and a batch whose first files happen to be
    heavy lost the copies for all the others (83.8 s where it took 29.7 s).

    Everything else is the tree's to show, in order, exactly as with one worker
    (_run_checks_here): a check that failed, timed out, was not light or varied in its copy, and
    one whose copy changed. That run is its result, and what it leaves in the tree is what the
    trial finds there afterwards (leaf_test_design._leaving). So no refusal is recorded that the
    tree was not asked about, and a file that leaves something behind is named by the copy it
    ran in, without every other file running once more alone.

    Nothing runs here, and the tree runs every check as before, where a copy cannot be read
    safely: the files of a copy are listed by Git with the Git directory of the tree given
    outright (repository.git_directory: a repository the tree's code cannot write lists the
    tree), never by what a copy says of its own repository, which the checks that ran in it
    could have written. A tree no such repository lists has no copies."""
    def frozen(check):
        return inputs.get(check["name"], {})

    ready = [check for check in checks
             if check["name"] not in (blocked or set()) and _beside(check)
             and _refresh_inputs(root, {check["name"]: frozen(check)})[check["name"]] == frozen(check)]
    from .repository import git_directory
    own = git_directory(root)
    if len(ready) < 2 or own is None:
        return {}, set()
    from . import leaf_test_design
    given = {check["name"]: frozen(check) for check in ready}
    held, spoiled, left = {}, set(), set()  # copy -> what it held when made; copies used no more; checks whose copy changed

    def measured(tree):
        """What a copy holds: its files by the trial's complete comparison, the frozen inputs, and what
        stands at its ``.git`` (Git lists nothing of that entry, and a check that rewrote it leaves the
        next check of the copy another repository to find: the tree's is the trial's concern, a copy
        that differs there is simply made anew). None when it cannot be told (the copy holds
        something that is no file, or Git does not answer)."""
        try:
            files = leaf_test_design._resources(tree, own)
            entry = Path(tree) / ".git"
            marker = (("link", os.readlink(entry)) if entry.is_symlink() else ("file", entry.read_bytes())
                      if entry.is_file() else ("directory" if entry.is_dir() else "none", None))
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return None
        return None if files is None else (files, _refresh_inputs(tree, given), marker)

    def watch(tree):
        found = measured(tree)
        if found is None:
            raise ValueError("A private copy of the tree cannot be measured")  # done without (_in_copies)
        held[str(tree)] = found
        return found

    def anew(tree):
        """Make the copy ``tree`` from the tree again; whether it holds what it held when first made.
        A check may have left a directory it closed to the account (read-only, with a file in it):
        what cannot be removed as it is is opened up first (_open_up)."""
        try:
            try:
                shutil.rmtree(tree)
            except OSError:
                _open_up(tree)
                shutil.rmtree(tree)
            _copy_tree(root, tree)
        except (OSError, shutil.Error):
            return False
        return measured(tree) == held[str(tree)]

    def settles(name, result):
        stability = result.get("stability")
        return (name not in left and result["status"] == "passed"
                and (not repeat_light or weight_seconds(result) <= repeat_light[1])
                and (stability is None or bool(stability.get("exit_stable") and stability.get("output_stable"))))

    def each(tree, check):
        if str(tree) in spoiled:
            return None  # not run here: the tree runs it
        limit = (timeouts or {}).get(check["name"])
        result = _limited(_run_check(tree, check if limit is None else {**check, "timeout": limit}), check, limit)
        runs = 1
        if result["status"] == "passed":  # as the tree repeats it (_run_checks_here)
            if repeat_light and result.get("duration_seconds", math.inf) <= repeat_light[1]:
                runs = repeat_light[0]
            if repeat_output and check["compare"] == "output":
                runs = max(runs, 2)
        if repeat_light and result["status"] == "passed" and result.get("duration_seconds", math.inf) > repeat_light[1]:
            _light_by_a_repeat(tree, check, result, repeat_light, REPEAT_IN_COPY)  # the file may be light all the same
        elif runs > 1:
            result["stability"] = _repeat_stability(tree, check, result, runs, True)
        interrupt = getattr(_INTERRUPT, "event", None)
        if interrupt is not None and interrupt.is_set():
            return result  # the batch ends: nothing is read from this copy again
        if measured(tree) != held[str(tree)]:
            left.add(check["name"])
            if not anew(tree):
                spoiled.add(str(tree))  # not put back for another check (_in_copies' ``retired``)
        return result

    found = _in_copies(root, ready, workers, each=each, watch=watch, retired=spoiled)
    settled = {name: {**result, "ran_in": "copy", "parallel_safe": True}
               for name, result in found.items() if settles(name, result)}
    return settled, set(found) - set(settled)


def _open_up(tree) -> None:
    """Give the account its rights back on every directory under ``tree``, so that the tree can be
    removed: a check that ran there may have closed one (a read-only directory with a file in it
    cannot be emptied). Links are not followed, and what cannot be changed is left to fail."""
    pending = [str(tree)]
    while pending:
        directory = pending.pop()
        try:
            os.chmod(directory, 0o700)
            with os.scandir(directory) as entries:
                pending.extend(entry.path for entry in entries if entry.is_dir(follow_symlinks=False))
        except OSError:
            pass


def _bound_to_original_root(root: Path, original: Path, check: dict) -> bool:
    if root == original:
        return False
    pattern = re.compile(re.escape(str(original)) + r"(?=$|[/\\\s\"'\)\],;:])")
    for value in check["argv"][1:] + [check.get("stdin", "")]:
        if pattern.search(value):
            return True
        try:
            if Path(value).is_absolute() and Path(value).resolve().is_relative_to(original):
                return True
        except (OSError, ValueError):
            pass
    return False


def _require_execution(allowed: bool) -> None:
    if allowed is not True:
        raise PermissionError("Executing repository checks requires allow_execution=True")


def _executable(root: Path, name: str, env: dict | None = None, built=None, there: bool = True) -> dict:
    """What stands where a check's first word ``name`` names a program: its real path, its size and
    its time. ``built``: the first words that are programs the tree's own preparation builds, as a
    job says them of its tree (built_programs' answer, for all the first words of one reading at
    once; None for every other reader). Such a program is the tree's own, by its name there: no
    place, size or time of this machine, which no other tree and no later build would share.
    ``there`` (the default): only where the tree holds a file there that can be executed, as a
    baseline records it of the original. A candidate's tree is read without it (see
    built_programs): its record is the place, whatever its build left there."""
    candidates = (
        [Path(name)]
        if os.path.dirname(name)
        else [Path(part or ".") / name for part in os.get_exec_path(env)]
    )
    place = (built or {}).get(name)
    if place is not None and (not there or os.access(root / place, os.X_OK)):
        return {"path": place, "built": True}
    for candidate in candidates:
        candidate = candidate if candidate.is_absolute() else root / candidate
        if candidate.is_file() and os.access(candidate, os.X_OK):
            candidate = candidate.resolve()
            stat = candidate.stat()
            return {"path": str(candidate), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    return {"path": None}


def first_words(checks: list[dict]) -> list:
    """The first words of the commands of ``checks`` that start a program by it (a compiled check's
    word is none), once each, in order."""
    return list(dict.fromkeys(check["argv"][0] for check in checks if not is_compiled(check)))


def later_words(checks: list[dict]) -> list:
    """The words after the first of the commands of ``checks`` that may name a file the check reads
    (_listed_inputs: of a check that compares exit codes, each word that is no option and no code
    after -c), once each, in order."""
    return list(dict.fromkeys(
        value for check in checks if check.get("compare") == "exit" and not is_compiled(check)
        for position, value in enumerate(check["argv"])
        if position and isinstance(value, str) and not value.startswith("-") and check["argv"][position - 1] != "-c"))


def built_words(checks: list[dict]) -> list:
    """Every word of the commands of ``checks`` that may name a file the tree's preparation built: the
    word each starts, and the words after it that may name a file it reads (later_words). What
    built_programs is asked of for one reading, once for all of them."""
    return list(dict.fromkeys([*first_words(checks), *later_words(checks)]))


def _executables(root: Path, checks: list[dict], built=None, there: bool = True) -> dict:
    """The programs the checks start, each by the word its check names it with and what stands there
    (_executable; ``built`` and ``there`` as there). A compiled check's word is no program: what it starts are the programs of its
    language's toolkit, each under the name ``nanolize-compiled:<language>:<program>``, as the toolkit
    finds them in the check's environment (those it misses are not found; a language whose toolkit is not there has one entry that
    is not). So a baseline built with one compiler is none for a comparison built with another, and a
    job whose toolchain is there has an environment that is whole."""
    found = {}
    for check in checks:
        if not is_compiled(check):
            found[check["argv"][0]] = _executable(root, check["argv"][0], runtime_guard.check_environment(check),
                                                  built, there)
            continue
        try:
            from . import compiled
            language = compiled.parse_command(check["argv"])["language"]
        except ValueError:
            found[COMPILED] = {"path": None}  # no command of the toolkit: nothing it could start
            continue
        prefix = COMPILED + ":" + language
        try:  # where the build looks for it: in the check's environment (_builder)
            toolchain = compiled.toolkit(language).available(env=runtime_guard.check_environment(check))
        except (ValueError, OSError):
            toolchain = {}
        programs = toolchain.get("programs") if isinstance(toolchain.get("programs"), dict) else {}
        for name, path in programs.items():
            found[prefix + ":" + str(name)] = _executable(root, str(path)) if path else {"path": None}
        for name in toolchain.get("missing") or ():
            found[prefix + ":" + str(name)] = {"path": None}
        if not programs and not toolchain.get("missing"):
            found[prefix] = {"path": None}
    return found


def _environment(root: Path, checks: list[dict], built=None, there: bool = True) -> dict:
    """Where and with what ``checks`` run in the tree ``root``. ``built`` and ``there``: a job's word
    of the files its own preparation builds in this tree (_executable); nothing else gives one.

    ``built_files``, only where a job said some: the words after the first of the checks' commands
    that name such a file, each with its place in the tree. A regular file among them is an input
    the baseline lists; a link is none (_listed_inputs), and this record is what holds its place:
    a candidate whose tree holds a file of its own there (one the commit tracks, which Git then
    no longer ignores) has another environment than the baseline's, and is never passed."""
    later = set(later_words(checks)) if built else ()
    return {
        **({"built_files": {word: built[word] for word in sorted(built) if word in later}}
           if any(word in later for word in built or ()) else {}),
        "python": {
            "implementation": platform.python_implementation(),
            "version": platform.python_version(),
            "executable": str(Path(sys.executable).resolve()),
        },
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
        },
        "executables": _executables(root, checks, built, there),
        "check_environments": {
            check["name"]: runtime_guard.environment_fingerprint(check, root) for check in checks
        },
        "python_runtimes": _runtime_environments(root, checks),
        # Where the checks run when that is not here (check_executor): a baseline captured on a
        # compute node is none for a candidate run on this machine, and the other way round.
        **_executor_identity(),
        # And whether they run confined (check_sandbox): a baseline captured inside the sandbox is
        # none for a candidate that ran as the account.
        **_confinement(),
        # And what an install left outside the tree that the checks are lent (dependencies): a baseline
        # captured with one install is none for a comparison that runs with another.
        **_lent(checks),
    }


def environment_variables(root, checks, environment):
    """{the digest of a check environment: its record per variable} for ``checks`` as ``environment``
    (_environment) fingerprints them: runtime_guard.fixed_variables, taken once for each distinct environment.

    A baseline keeps it beside its environment (VARIABLES). A comparison takes its own only where the two
    environments differ, to say in which variables (environment_difference). It is no part of the environment
    that is compared: that keeps the form every earlier version wrote and reads."""
    found = {}
    for check in checks:
        key = environment["check_environments"][check["name"]]["sha256"]
        if key not in found:
            found[key] = runtime_guard.fixed_variables(check, root)
    return found


def _some(names, limit):
    return ", ".join(names[:limit]) + (f" (+{len(names) - limit} more)" if len(names) > limit else "")


def environment_difference(recorded, observed, then, now, stated=False):
    """The detail of the issue environment_changed: that the environment is not the baseline's, and what of it
    differs, by names alone and never by a value.

    ``recorded`` and ``observed`` are the baseline's environment and this comparison's as they were compared;
    ``then`` is the baseline's record per variable and ``now`` this comparison's (environment_variables). The
    checks whose environments differ are named (three of them). What more is named depends on what the records
    hold for those checks:

    - the variables whose digests differ (five of them), where both records hold the check's environment. The
      record holds the variables every check is held to (runtime_guard.FIXED_NAMES);
    - where none of those differs, the names of the check's own that CAN differ in this comparison, as the
      candidates they are (nothing records which of them it is). Those are the names the check inherits by its
      env_allowlist: the values of its env are the baseline's own, the same on both sides. Not so where they
      were ``stated`` by whoever verifies (a bundle's verification: the bundle commits to such a value with the
      checkout taken out of it and the fingerprint holds it whole, so one that names the checkout differs in
      every other checkout): then the names of its env are candidates too;
    - nothing more, where a record does not hold the check's environment (a check on one side only, a record
      that lacks the fingerprint or is no mapping) or the check has no such name.

    A baseline that has no record at all (``then`` is None: the baseline was captured, or its bundle exported,
    by a version that kept none) is compared as it always was and says which variable differs for no check:
    the detail then says how to get the names (capture the baseline again) instead of naming one. A record
    that is there and is not what this version writes (no mapping, or one without the check's environment) is
    no such baseline: the check alone is named. The other parts of the environment's record that differ are
    named by their keys. A baseline and a bundle are read from files, so every part is read only where it is
    the mapping it should be."""
    recorded, observed = (value if isinstance(value, dict) else {} for value in (recorded, observed))
    unrecorded = then is None
    then, now = (value if isinstance(value, dict) else {} for value in (then, now))
    old, new = (value.get("check_environments") if isinstance(value.get("check_environments"), dict) else {}
                for value in (recorded, observed))
    checks = sorted(name for name in {*old, *new} if old.get(name) != new.get(name))

    def variables(record, fingerprint):
        key = fingerprint.get("sha256") if isinstance(fingerprint, dict) else None
        found = record.get(key) if isinstance(key, str) else None
        return found if isinstance(found, dict) else None

    differing, candidates = set(), set()
    for name in () if unrecorded else checks:
        first, second = variables(then, old.get(name)), variables(now, new.get(name))
        if first is None or second is None:
            continue
        moved = {variable for variable in {*first, *second} if first.get(variable) != second.get(variable)}
        differing |= moved
        if not moved:
            candidates |= {word for fingerprint in (old[name], new[name])
                           for words in (fingerprint.get("names" if stated else "inheritance"),) if isinstance(words, list)
                           for word in words if isinstance(word, str)} - set(runtime_guard.FIXED_NAMES)
    said = ["The execution environment differs from the baseline."]
    if checks:
        said.append("Check environments that differ: " + _some(checks, 3) + ".")
    if checks and unrecorded:
        said.append("The baseline keeps no record per variable (it was captured, or its bundle exported, by a version "
                    "of nanolize that kept none), so nothing says which variable differs: capture the baseline again "
                    "on the original (and export its bundle again) to have the variables named.")
    elif differing:
        said.append("Variables that differ among them: " + _some(sorted(differing), 5) + ".")
    elif candidates:
        said.append("None of the variables every check is held to differs among them, so one that a check inherits by "
                    "its own env_allowlist" + (" or was given for its env by this verification" if stated else "")
                    + " does, among: " + _some(sorted(candidates), 5) + ".")
    parts = sorted(key for key in {*recorded, *observed}
                   if key != "check_environments" and recorded.get(key) != observed.get(key))
    if parts:
        said.append("Parts of the environment's record that differ" + (" as well" if checks else "") + ": "
                    + ", ".join(parts) + ".")
    return " ".join(said)


def _lent(checks):
    from . import dependencies
    found = dependencies.observed(checks)
    if not found:
        return {}
    # How they stand in a check's tree is said by each check's own result, of the machine it ran on
    # (``dependencies_lent``, _run_process): this process may be another machine than the one its checks run on.
    return {"dependencies": found}


def _confinement():
    from . import check_sandbox
    kind = check_sandbox.kind()
    return {"check_sandbox": kind} if kind else {}


def _executor_identity():
    from . import check_executor
    identity = check_executor.identity()
    return {"check_executor": identity} if identity else {}


def _runtime_environments(root: Path, checks: list[dict]) -> dict:
    # Reuse only within this observation. The next before/after observation
    # must probe again so installation changes cannot hide behind a cache.
    cache, result = {}, {}
    for check in checks:
        if not runtime_guard.is_python_check(check):
            continue
        try:
            flags, launch = runtime_guard.invocation(check["argv"])
            search = (
                str((root / launch["value"]).absolute().parent)
                if launch["mode"] == "script"
                else str(root)
            )
        except ValueError:
            flags, search = [], str(root)
        key = (
            check["argv"][0],
            tuple(flags),
            search,
            tuple(sorted(runtime_guard.check_environment(check).items())),
        )
        if key not in cache:
            cache[key] = _python_environment(root, check)
        result[check["name"]] = copy.deepcopy(cache[key])
    return result


def _python_environment(root: Path, check: dict) -> dict:
    try:
        command = runtime_guard.child_command(check, "probe", str(root))
    except (OSError, ValueError):
        # Version/help checks need no target launch adapter to inspect their interpreter.
        command = [
            check["argv"][0],
            "-c",
            Path(runtime_guard.__file__).read_text(),
            "probe",
            str(root),
        ]
    probe = {
        "name": check["name"] + " interpreter metadata",
        "argv": command,
        "timeout": PROBE_TIMEOUT,
    }
    for key in ("env", "env_allowlist"):
        if key in check:
            probe[key] = check[key]
    # A slow filesystem or a large environment must not turn a good candidate
    # into missing evidence: allow a long bound, its own output limit and one
    # retry. A launch failure is deterministic and is not retried.
    outcome = {"status": "unavailable", "reason": "not_run"}
    for _ in range(PROBE_ATTEMPTS):
        observed = _run_process(
            root, probe, output_limit=PROBE_OUTPUT_BYTES, stop_on_overflow=True
        )
        if observed["status"] != "passed":
            outcome = {"status": "unavailable", "reason": observed["status"]}
            if observed["status"] == "execution_failed":
                break
            continue
        try:
            metadata = json.loads(observed["stdout"])
            if not isinstance(metadata, dict) or not all(
                key in metadata for key in ("executable", "distributions", "sys_path")
            ):
                raise ValueError("Incomplete interpreter metadata")
        except (ValueError, TypeError):
            outcome = {"status": "unavailable", "reason": "invalid_metadata"}
            continue
        return {"status": "recorded", **metadata}
    return outcome


def _kill_tree(process: subprocess.Popen) -> None:
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    else:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            process.kill()


def pytest_program(argv: list[str]) -> int | None:
    """Where pytest is the program ``argv`` runs: argv[0], a Python interpreter's script (python -B
    bin/pytest), after -m or --, or after uv, poetry, pdm or hatch run except as a --with value; None
    otherwise, as for tox -e pytest or make test PYTEST=bin/pytest."""
    runner = Path(argv[0]).name in {"uv", "poetry", "pdm", "hatch"} and argv[1:2] == ["run"]
    for index, arg in enumerate(argv):
        if Path(arg).name in {"pytest", "py.test"} and (
                index == 0 or argv[index - 1] in {"-m", "--"} or runner and argv[index - 1] != "--with"
                or Path(argv[0]).name.startswith("python") and all(item.startswith("-") for item in argv[1:index])):
            return index
    return None


# Options of pytest that take their value as the next argument. "--option=value" carries its value itself.
PYTEST_VALUE_OPTIONS = frozenset({
    "-k", "-m", "-p", "-c", "-o", "-n", "-W", "-r", "--ignore", "--ignore-glob", "--deselect", "--rootdir", "--confcutdir",
    "--basetemp", "--junitxml", "--junit-xml", "--junit-prefix", "--cov", "--cov-report", "--cov-config", "--tb", "--maxfail",
    "--durations", "--timeout", "--override-ini", "--import-mode", "--pythonwarnings", "--color", "--capture",
    "--log-level", "--log-file", "--log-cli-level", "--dist", "--numprocesses", "--html"})


def pytest_targets(argv: list[str], program: int) -> list[str]:
    """What pytest, at ``argv[program]``, is given to run: its positional arguments (files, directories,
    node ids, with --pyargs module names). The value of an option is none of them: "--ignore tests/a.py"
    and "--deselect tests/a.py::case" name what pytest leaves out, "--cov pkg" what it measures."""
    found, value = [], False
    for argument in argv[program + 1:]:
        if value or argument.startswith("-"):
            value = not value and argument in PYTEST_VALUE_OPTIONS
            continue
        found.append(argument)
    return found


def with_case_report(check: dict) -> dict:
    """``check``, also writing a JUnit report to {junit_path} when it runs pytest without one of its own.

    Verification adds this at run time, so the reviewed command stays as written;
    _run_check substitutes a fresh private report path each run.
    """
    argv, program = check["argv"], pytest_program(check["argv"])
    if program is None or any(JUNIT_PATH in arg or arg.startswith(("--junitxml", "--junit-xml")) for arg in argv):
        return check
    return {**check, "argv": [*argv[:program + 1], "--junitxml=" + JUNIT_PATH, *argv[program + 1:]]}


def _run_check(root: Path, check: dict) -> dict:
    """One check's result. A failed check without a case report keeps ``output_errors``: what its
    plain output says went wrong, reduced to what an author may see (failure_digest), read here
    because only here the tree the check ran in is known."""
    # A file made since then is not the candidate's source (failure_digest): since this check
    # started, or since the batch it belongs to started, so that no check of a batch can name a
    # file an earlier check of it made. The same holds for what the Git index tracks: a check runs
    # the candidate's code with the index in reach, so it is read before the check (once for a
    # batch), never after.
    from . import check_executor, failure_digest
    if check_executor.excluded(check):  # it cannot be executed here, and the job's owner excluded it
        return {"name": check["name"], "status": "not_run", "exit_code": None, "reason": check_executor.EXCLUDED}
    (check,) = _received([check])  # one that came from another process by itself: its deadline in this clock
    started = min(time.time(), getattr(_BATCH, "started", None) or math.inf)
    listed, tree = getattr(_BATCH, "tracked", None), str(root)
    tracked = listed[tree] if listed is not None and tree in listed else failure_digest.tracked(root)
    if listed is not None:
        listed[tree] = tracked
    # In a job of a local pair a run that ended as a stopping signal ends one is started once more, and the
    # result says that it is a second run (check_executor.twice_if_stopped): a stopped check did not fail.
    result = check_executor.twice_if_stopped(check, lambda again: _run_check_once(root, again, started, tracked))
    if not isinstance(result.get("case_status"), dict):
        ran = _tests_ran(result)
        if ran is not None:
            result["tests_ran"] = ran
    if result.get("status") != "passed" and result.get("case_evidence") != "available":
        from .repair_policy import _text
        errors = [error for error in failure_digest.from_output(_text(result), root, started, tracked=tracked) if error]
        if errors:
            result["output_errors"] = errors
        # A runner of JavaScript that ended before it wrote its report, on a module that a file it loads asked
        # for: what was asked for and who asked, for a repair (case_reports.asked_module states what is kept).
        from .assertion_feedback import report_form
        if report_form(check.get("argv")) in ("jest", "vitest"):
            from .case_reports import asked_module, asked_transform
            module = asked_module(_text(result), root, started, tracked, output=True)
            if module:
                result["output_module"] = module
            refused = asked_transform(_text(result), root, started, tracked, output=True)
            if refused:
                result["output_transform"] = refused
    if check.get("_assertion_diagnosis"):
        # A candidate's run of a check that is a program of its own, failed in an assertion: one more
        # run of it here says what the assertion compared (probe_diagnosis). That run is no result.
        from . import probe_diagnosis
        probe_diagnosis.diagnose(check, result, lambda again: _run_check_once(root, again, started, tracked))
    return result


_RAN = re.compile(r"^Ran (\d{1,9}) tests? in \d+(?:\.\d+)?s\s*$", re.M)  # unittest's summary of a run, and its relatives'


def _tests_ran(result: dict) -> int | None:
    """How many tests a run without a case report says it ran: the sum of the summary lines its
    runner printed (unittest's "Ran 935 tests in 1.2s", which nose2 and Django's runner print
    alike), or None without such a line or with output that was cut.

    A check that discovers its cases while it runs (doctests in the docstrings of the code under
    test, tests made from the project's own tables) runs fewer of them on a candidate that lost
    what they were made from, and still exits with success. Without case reports the count is
    all that shows it (compare_result)."""
    if result.get("output_truncated"):
        return None
    found = _RAN.findall(str(result.get("stderr") or "") + "\n" + str(result.get("stdout") or ""))
    return sum(map(int, found)) if found else None


# Checks (by name and command) whose runs do not show the verifier's own cases as they must come
# out, in this process: they are run without them from then on, and their results say so. Only
# runs of the original, and runs nothing is compared with, are remembered here: what a candidate's
# run showed is no knowledge about the check (as_candidate).
_NO_TRIPWIRE = set()


def as_candidate(checks: list[dict], baseline_results: list[dict]) -> list[dict]:
    """``checks`` as a comparison runs them on a candidate, given what the original's own runs showed
    (``baseline_results``). Each carries the verifier's own cases (tripwire) anew in every run,
    whatever an earlier run of a candidate showed: a candidate that kept them out of one report
    is asked again after its repair, and is not believed in between. Where the original's run
    could not carry them (its result says ``tripwire: unavailable``), a candidate's run is not
    asked to and says the same. A check whose cases on the original were doctests of docstrings
    in the tree carries the digests of those docstrings' examples, and a scenario check what the
    original showed for its cases (scenarios.expecting): the verifier compares with it after the
    run, and the process that runs the check is given none of it.

    A check whose case evidence the original's run gave up for the size of the job's records
    (keep_records_readable) is run without keeping its cases (``_case_evidence: off``): both sides
    are then judged by how the run ended, whichever of them reports more."""
    without = {result.get("name") for result in baseline_results
               if isinstance(result, dict) and result.get("tripwire") == "unavailable"}
    shed = {result.get("name") for result in baseline_results
            if isinstance(result, dict) and result.get("case_evidence_reason") == RECORDS_TOO_LARGE}
    # The examples of the docstrings the original's doctest cases ran (docstring_examples.pinned).
    examples = {result.get("name"): result["docstring_examples"] for result in baseline_results
                if isinstance(result, dict) and isinstance(result.get("docstring_examples"), dict)}
    from . import scenarios
    results = {result.get("name"): result for result in baseline_results if isinstance(result, dict)}
    # A check that passed on the original: where it is a program of its own and fails on the candidate in
    # an assertion, one more run says what that assertion compared (_run_check). One the original failed
    # is no criterion, and is not run a second time.
    passed = {name for name, result in results.items() if result.get("status") == "passed" and result.get("exit_code") == 0}
    return [scenarios.expecting({**check, "_verifier_cases": "off" if check["name"] in without else "fresh",
                                 **({"_assertion_diagnosis": True} if check["name"] in passed else {}),
                                 **({"_case_evidence": "off"} if check["name"] in shed else {}),
                                 **({"_docstring_examples": examples[check["name"]]} if check["name"] in examples else {})},
                                results.get(check["name"]))
            for check in checks]


def _run_check_once(root: Path, check: dict, started: float | None = None, tracked=None) -> dict:
    if check.get("scenario") and "_scenario_report" not in check:
        # The scenario's file run by nanolize's runner, which writes a private report of its cases.
        from . import scenarios
        return scenarios.run(check, lambda prepared: _run_check_once(root, prepared, started, tracked))
    if any(JUNIT_PATH in arg for arg in check["argv"]):
        from . import tripwire
        from .leaf_test_validity import parse_junit
        from . import confinement
        with tempfile.TemporaryDirectory(prefix="nanolize-junit-", dir=confinement.scratch()) as directory:
            report = str(Path(directory) / "cases.xml")
            argv = [arg.replace(JUNIT_PATH, report) for arg in check["argv"]]

            runs = []  # every run this call makes of the command: with the verifier's cases, and without

            # Whose report the command asks for, by its own option for the report's path: what a report
            # holds says nothing of that (assertion_feedback.report_form).
            from .assertion_feedback import report_form
            form = report_form(check["argv"])

            def run(command, **more):
                result = _run_check_once(root, {**check, "argv": command, "_junit_report": report, **more}, started, tracked)
                runs.append(result)
                return result, parse_junit(report, root=root, started=started, tracked=tracked, runner=form)

            # The cases a check is judged by are read from a report that the process under test writes.
            # A pytest run carries two cases of the verifier's own, which show a report that turns
            # failures into passes (tripwire). Not an output check: its output is what is compared.
            program, known = pytest_program(argv), (check["name"], tuple(check["argv"]))
            carries = program is not None and check.get("compare") != "output"
            asked = check.get("_verifier_cases")  # of a candidate's run: "fresh" or "off" (as_candidate)
            if carries and asked != "off" and (asked == "fresh" or known not in _NO_TRIPWIRE):
                planted = tripwire.plant(directory, argv, program)
                result, parsed = run(planted["argv"], _tripwire=planted)
                state = tripwire.read(planted, result, parsed)
                if state == "tripped":
                    result["tripwire"] = "tripped"
                    if result["status"] == "passed":
                        result["status"] = "failed"
                elif state == "unavailable" and result["status"] in {"passed", "failed"} and not _failed_without(parsed):
                    # The run ended by itself and nothing of the project's failed in it: what the check
                    # says without the cases is its result, marked as one that they did not confirm.
                    _without(report)
                    result, parsed = run(argv)
                    result["tripwire"] = "unavailable"
                    # Remembered only where the check passes without them: a run that ends without a
                    # report either way (a module its tests import is broken) says nothing about
                    # whether this check can carry the cases.
                    if asked != "fresh" and result["status"] == "passed":
                        _NO_TRIPWIRE.add(known)
                elif state == "held" and asked != "fresh" and tripwire.alone(result, parsed):
                    # The original's run failed and no case of its own did. Without the cases it shows
                    # whether that is the project's doing (it fails again: the result stands) or the
                    # failing case's, counted by this project's pytest after all (it passes: this check
                    # runs without the cases from here on, and says so). A candidate's run is not asked
                    # twice: it fails as its process said.
                    kept = (result, parsed)
                    _without(report)
                    result, parsed = run(argv)
                    if result["status"] == "passed":
                        _NO_TRIPWIRE.add(known)
                        result["tripwire"] = "unavailable"
                    else:
                        result, parsed = kept
            else:
                result, parsed = run(argv)
                if carries:
                    result["tripwire"] = "unavailable"
            result.update(parsed)
            if len(runs) > 1:
                # The result is the last run's; what an earlier run of this call read of a lent release
                # (own_release_watch) was read by this check all the same.
                from . import own_release_watch
                own_release_watch.joined(result, [other for other in runs if other is not result])
            # A case that is the doctest of a docstring in the tree asserts what that docstring says: the
            # examples are pinned as the original wrote them (docstring_examples). On a candidate, a case
            # that passed over other examples than the baseline's is no case of this run.
            from . import docstring_examples
            if check.get("_docstring_examples"):
                docstring_examples.unchanged(root, result, check["_docstring_examples"])
            examples = docstring_examples.pinned(root, result.get("case_status"))
            if examples:
                result["docstring_examples"] = examples
        if result["status"] == "passed" and (result.get("cases", {}).get("failed") or result.get("cases", {}).get("errors")):
            result["status"] = "failed"
        if check.get("_case_evidence") == "off":
            # The original's run of this check gave its cases up (as_candidate): this run does too, once the
            # verifier's own cases and the status above are read from them.
            _without_case_evidence(result)
        return result
    if is_compiled(check):
        # A designed file of a compiled language: built here, in the verifier's own process, and then its
        # program is the check's command. By now the command's report word is this run's report (the JUnit
        # file above, a scenario's report), so the program writes where the readers above read.
        return _run_compiled(root, check, started, tracked)
    from . import case_reports
    if "_cases_read" not in check and case_reports.kind(check["argv"]) is not None:
        # A runner that writes no report file and prints its cases (go test -json): they are read from the
        # run's own output, into the fields a JUnit report fills, and a failed case fails the check as there.
        result = _run_check_once(root, {**check, "_cases_read": True}, started, tracked)
        result.update(case_reports.read(check["argv"], result))
        if result["status"] == "passed" and (result.get("cases", {}).get("failed") or result.get("cases", {}).get("errors")):
            result["status"] = "failed"
        if check.get("_case_evidence") == "off":
            _without_case_evidence(result)
        return result
    if "runtime" not in check:
        return _run_process(root, check)
    from . import confinement
    with tempfile.TemporaryDirectory(prefix="nanolize-runtime-", dir=confinement.scratch()) as directory:
        report = Path(directory) / "runtime.json"
        try:
            policy = runtime_guard.resolved_policy(root, check["runtime"])
            argv = runtime_guard.child_command(check, "audit", str(report), json.dumps(policy))
        except (OSError, ValueError) as error:
            empty_hash = hashlib.sha256(b"").hexdigest()
            return {
                "name": check["name"],
                "exit_code": None,
                "status": "runtime_audit_failed",
                "error": str(error),
                "runtime": {"status": "incomplete", "reason": "unsupported_launch_or_roots"},
                "stdout": "",
                "stderr": "",
                "stdout_sha256": empty_hash,
                "stderr_sha256": empty_hash,
                "duration_seconds": 0.0,
                "output_truncated": False,
            }
        result = _run_process(root, {**check, "argv": argv, "_writable": [*check.get("_writable", []), directory]})
        try:
            if report.stat().st_size > runtime_guard.MAX_REPORT_BYTES:
                raise ValueError("Runtime report exceeded its bound")
            audit = json.loads(report.read_text(encoding="utf-8"))
            if not isinstance(audit, dict) or audit.get("status") not in {
                "passed",
                "violated",
                "incomplete",
            }:
                raise ValueError("Invalid runtime report")
        except (OSError, ValueError):
            audit = {"status": "incomplete", "reason": "runtime_report_unavailable"}
        result["runtime"] = audit
        if result["status"] not in {"timed_out", "output_limit_exceeded"}:
            if audit["status"] == "violated":
                result["status"] = "runtime_violation"
            elif audit["status"] != "passed" or audit.get("complete") is not True:
                result["status"] = "runtime_audit_failed"
        return result


def _run_compiled(root: Path, check: dict, started: float | None = None, tracked=None) -> dict:
    """One run of a compiled check (is_compiled): the designed files its command names are built against
    the tree ``root`` and the built program is run as the check's command. ``started`` and ``tracked``:
    when the check started and what the tree held then (_run_check), for the places of a failed build.

    The build is the verifier's own work, done in this process (nanolize.compiled.built): a check's
    process cannot import nanolize, and a build inside the command would be the command's time. So the
    two times of a result (_run_process) stay what they mean: ``duration_seconds`` is the program's run
    alone, by which a check is light enough to repeat and to knock out and a candidate's limit is set, and
    what the build took is part of ``staging_seconds``, with the rest of what the verifier did around the
    run. The check's own timeout counts from the program's start. The build has a limit of its own: its
    command's ``--timeout``, else BUILD_TIMEOUT, and never past the caller's deadline (``_until``).

    Every program of the build (a compiler, a build tool, a helper of the verifier's) is started as a check
    of this tree is (_builder): confined where checks are confined, with the check's environment, the tree
    and the declared directories as the check has them, without the network unless the check has it, and
    under the limits of processes and of memory a step of the verifier's has (limited), as the built
    program is: both are code of the tree. The toolchain is looked for in the check's environment. The
    build directory is the tree's own (``.nanolize-compiled``), so the checks of one tree build what they
    share once, and a tree that says how it is to be built changed (a knockout's marks) is built so.

    The result is the program's run with ``build``: {"status": "built", "seconds"} and, where the tree's
    marks changed the build, what was ``slowed`` and ``knocked``. A build that gave no program is a result
    of its own (_not_built, build_outcome). So is a program whose runner could not do its work (it ends with
    its language's RUNNER_FAILED: no place for its report, no temporary file): no case failed and none
    passed, so the result is a check that could not be launched (``execution_failed``), with
    ``build.runner_exit_code``. A program that was ended for a limit of processes or of memory has the
    status of a step that was ended so (OVER_LIMIT, with ``limit``), as _run_process gives it."""
    from . import compiled
    began, parsed, limit = time.monotonic(), None, BUILD_TIMEOUT
    # The toolkit reads a command as a manifest stores it: its report is a word of the job's, never a path of this
    # machine (it refuses one). A test's command has this run's JUnit file in the word's place by now: the word
    # is put back for the toolkit, and the path is put into the program's command that comes back (_reporting).
    # (A benchmark file's run names its report apart, ``_benchmark_report``: performance's, for the same reason.)
    report = check.get("_junit_report") or check.get("_scenario_report") or check.get("_benchmark_report")
    stored = [arg.replace(check["_junit_report"], JUNIT_PATH) for arg in check["argv"]] if check.get("_junit_report") \
        else list(check["argv"])
    over = []  # the limit for which a program of the build was ended, where one was (_builder)
    try:
        parsed = compiled.parse_command(stored)
        limit = parsed["options"].get("timeout") or BUILD_TIMEOUT
        if type(check.get("_until")) in (int, float):
            limit = min(limit, max(0.0, check["_until"] - began))
        options, unstarted = _builder(root, check, limit, over)
        build = compiled.built(root, stored, **options)
        if (unstarted or over) and build.get("status") in ("failed", "unavailable") and not build.get("places") \
                and not build.get("missing"):
            # A program of the build could not be started (it is not there, its place could not be put in order),
            # or was ended for a limit of processes or of memory: the machine's doing, which a toolkit reports as
            # a build that did not pass (or as one it could not make, without a reason). No compiler said
            # anything of the tree, so nothing is known of it: a check that could not be launched.
            build = {**build, "status": "unavailable", "missing": [], "error": unstarted[0] if unstarted else
                     "a program of the build was ended for its limit of " + str(over[0].get("kind") or "resources")}
    except ValueError as error:
        # What a toolkit says is wrong with the tree, its shell or its marks: nothing was built.
        build = {"status": "failed", "places": [], "error": str(error)}
    except (OSError, RuntimeError, NotImplementedError, subprocess.SubprocessError) as error:
        # The machine or this installation, not the tree: no build could be made here.
        build = {"status": "unavailable", "missing": [], "error": type(error).__name__ + ": " + str(error)}
    spent = time.monotonic() - began
    if build.get("status") != "built" or not build.get("argv"):
        return _not_built(root, check, parsed, {**build, **({"over_limit": over[0]} if over else {})}, spent, limit,
                          started, tracked)
    more = {name: value for name, value in (build.get("env") or {}).items() if isinstance(value, str)}
    window = time.time()
    # The program runs under the limits a build's programs run under (_step): it is code of the tree.
    result = _run_process(root, _step(check, {**check, "argv": _reporting(build["argv"], parsed["report"], report),
                                              **({"env": {**check.get("env", {}), **more}} if more else {})}))
    if check.get("_scenario_report") and _plain_file(check["_scenario_report"], compiled.MAX_REPORT_BYTES):
        # A scenario's report as the program wrote it holds what differs between two runs and between two
        # trees (a moment of the run, an address, the tree's path): made what the Python runner records. The
        # code under test wrote the file, so it is touched only where it is a plain file within its bound
        # (never a link, a pipe or a device, which would be followed, waited for or read without end); anything
        # else, and a report that cannot be written again, is left for the reader, which takes it for none.
        with contextlib.suppress(OSError, ValueError, RecursionError):
            compiled.finish(check["_scenario_report"], root, (window, time.time()))
    result["staging_seconds"] = round((result.get("staging_seconds") or 0.0) + spent, 4)
    result[BUILD] = {"status": "built", "seconds": round(spent, 4),
                     **{key: list(build[key]) for key in ("slowed", "knocked") if build.get(key)}}
    try:
        runner = getattr(compiled.toolkit(parsed["language"]), "RUNNER_FAILED", RUNNER_FAILED.get(parsed["language"]))
    except ValueError:
        runner = None
    if type(runner) is int and result.get("status") == "failed" and result.get("exit_code") == runner:
        # The runner itself could not do its work: it brought no case to its verdict, so the run says nothing of
        # the designed files. A check that could not be launched, with the runner's status kept beside the build.
        result[BUILD]["runner_exit_code"] = runner
        result.update(status="execution_failed", exit_code=None,
                      error="nanolize: the runner of the designed files could not do its work (exit status %d)" % runner)
    return result


def _step(check: dict, step: dict) -> dict:
    """``step`` (a program of the build of ``check``, or its built program) as a step under limits: the limits
    the check carries where its caller named some (limited's ``_limits``: a claim's, an executor's), else the
    ones every step has."""
    return {**step, "_limits": dict(check["_limits"])} if isinstance(check.get("_limits"), dict) else limited(step)


def _reporting(argv, word, report) -> list:
    """The command of a built program (nanolize.compiled.built's ``argv``) with this run's ``report`` in the
    place of the stored command's report ``word``: behind ``--report``, where the toolkit writes the word;
    as it is for a run that has no report of the verifier's."""
    argv = [str(part) for part in argv]
    if not report:
        return argv
    if len(argv) > 2 and argv[1] == "--report":
        return [argv[0], "--report", str(report), *argv[3:]]
    return [str(report) if part == word else part for part in argv]


def _builder(root: Path, check: dict, limit: float, over: list) -> tuple[dict, list]:
    """How nanolize.compiled.built builds for ``check`` in the tree ``root`` within ``limit`` seconds: (its
    keyword arguments, a list that is given what kept a program of the build from starting, should that
    happen: a program that is not there, places that could not be put in order). ``over`` is given the limit
    for which a program of the build was ended, should that happen (_run_process' ``limit``). ``execute`` starts one
    program of the build as a check of this tree is started
    (_run_process): in the tree or, behind a change of directory, where the toolkit says; with the
    check's environment (its allowlist, then its ``env``) and over it what the toolkit adds for the
    program; with the check's sandbox word, network, declared directories, their side and lent installs;
    under the limits of processes and of memory a step of the verifier's has (limited), or the check's own;
    ended at the build's limit and at the caller's deadline. Of what a program prints its start is kept
    (MAX_BUILD_OUTPUT_BYTES) and, where it prints more, the end of each stream (BUILD_OUTPUT_KEPT), and
    both are handed on (_printed): a build tool's errors stand last, after a line for each file it compiled.

    A toolkit starts compilers from several threads at once: each start takes the context this function
    was called in (what the job declares for its checks is told there), since a thread has none of it.

    built is given the check's environment (``env``: its allowlist, then its own values): the toolkit looks
    for its programs on that PATH and sets its own variables over it, and what it changed of it for a
    program is put over the check's own values when the program is started."""
    deadline, context = time.monotonic() + limit, contextvars.copy_context()
    environment = runtime_guard.check_environment(check)
    from .check_sandbox import SIDE
    lent = {key: check[key] for key in ("env_allowlist", "sandbox", "network", "assets", "caches", "dependencies",
                                        SIDE, "_borrowed", "_until") if key in check}
    top, unstarted = os.path.realpath(root), []

    def execute(argv, *, cwd=None, env=None, timeout=None):
        left = max(0.0, deadline - time.monotonic())
        added = {name: value for name, value in (env or {}).items() if environment.get(name) != value}
        command = [str(word) for word in argv]
        step = _step(check, {"name": check["name"], "argv": command, "compare": "exit", **lent,
                             "timeout": left if timeout is None else min(left, max(0.0, float(timeout))),
                             "env": {**check.get("env", {}), **added}, "_tail_bytes": BUILD_OUTPUT_KEPT})
        if cwd is not None and os.path.realpath(cwd) != top:
            # Behind the shell that changes directory a program that is not there would be an exit status of
            # the shell's, a build that failed: it is said here, as starting it in the tree says it.
            if not _startable(command[0], str(cwd), runtime_guard.check_environment(step).get("PATH")):
                unstarted.append("FileNotFoundError: " + os.path.basename(command[0]))
                return {"status": "execution_failed", "exit_code": None, "stdout": "", "stderr": unstarted[-1], "seconds": 0.0}
            step["argv"] = _elsewhere(str(cwd), command)
        ran = context.copy().run(_run_process, Path(root), step, output_limit=MAX_BUILD_OUTPUT_BYTES)
        status = ran["status"] if ran["status"] in ("passed", "failed", "timed_out") else "execution_failed"
        if ran["status"] == OVER_LIMIT:
            # Ended for a limit of processes or of memory: the program was started and did not end by itself. To
            # the toolkit a program that failed; the result says which limit (_not_built).
            status = "failed"
            over.append(dict(ran.get("limit") or {}))
        elif status == "execution_failed":
            unstarted.append(str(ran.get("error") or ran["status"]))
        code = ran.get("exit_code") if status in ("passed", "failed") else None
        if ran["status"] == OVER_LIMIT and type(code) is not int:
            code = -signal.SIGKILL  # it was ended: a program that did not pass has a status, as one that was killed
        return {"status": status, "exit_code": code,
                "stdout": _printed(ran, "stdout"), "stderr": _printed(ran, "stderr") or str(ran.get("error") or ""),
                "seconds": (ran.get("duration_seconds") or 0.0) + (ran.get("staging_seconds") or 0.0)}
    return {"execute": execute, "timeout": limit, "env": environment}, unstarted


def _printed(ran: dict, stream: str) -> str:
    """What a program of a build printed on ``stream``, of its run's result ``ran``: the start that was kept
    and, where it printed more than that, a line that says so and the end that was kept (``<stream>_tail``)."""
    start, end = ran.get(stream) or "", ran.get(stream + "_tail") or ""
    return start + ("\n...\n" if start and end else "") + end


def _startable(program: str, directory: str, path) -> bool:
    """Whether ``program`` is there to be started from ``directory`` with the search path ``path``."""
    if os.path.dirname(program):
        target = program if os.path.isabs(program) else os.path.join(directory, program)
        return os.path.isfile(target) and os.access(target, os.X_OK)
    return shutil.which(program, path=path if path else os.defpath) is not None


def _plain_file(path, most: int) -> bool:
    """Whether ``path`` is a regular file of at most ``most`` bytes, reached through no link."""
    try:
        status = os.lstat(path)
    except OSError:
        return False
    import stat
    return stat.S_ISREG(status.st_mode) and status.st_size <= most


def _elsewhere(directory: str, argv: list) -> list:
    """``argv`` started in ``directory``: a check's process starts in its tree (_run_process), and a build
    tool may have to start in the build's own directory. The shell changes there and becomes the program."""
    if os.name == "posix" and os.path.exists("/bin/sh"):
        return ["/bin/sh", "-c", 'cd "$1" && shift && exec "$@"', COMPILED, directory, *argv]
    return [sys.executable, "-I", "-S", "-c", "import os, sys\nos.chdir(sys.argv[1])\n"
            "raise SystemExit(__import__('subprocess').call(sys.argv[2:]))", directory, *argv]


def _not_built(root: Path, check: dict, parsed, build: dict, spent: float, limit=None, started=None, tracked=None) -> dict:
    """The result of a compiled check whose build gave no program: nothing ran, no report was written.

    It is told from a failed case by ``build`` (build_outcome): {"status": "failed" | "timed_out" |
    "unavailable", "seconds"} with the compiler's ``places`` ([{"file", "line", "word"}], a failed build),
    the ``limit`` it ran out of (timed out), the programs that are ``missing`` (unavailable) and, where the
    toolkit or the machine said why, ``error``. Its ``status`` is what every reader that does not ask knows
    the nearest thing by:

    - a failed build is a run that ended and failed, with the exit status the command of the toolkit ends
      with (2) and the places on its standard error, a line each (``file:line: word``): on a candidate a
      failure to repair, on the original a check that does not pass there;
    - a build that ran out of its limit is a run that ran out of its time (``timeout_seconds``: that limit);
    - a toolchain that is not there is a check that could not be launched (``execution_failed``), which is
      nobody's regression.

    ``duration_seconds`` is 0.0: no program ran. What the build took is ``staging_seconds``.

    ``output_errors`` is what an author may be told of a failed build, in the closed words of a failed
    check's digest (failure_digest): for each place its ``type`` (CompileError; LinkError for a place a
    linker named), whose file it is (``origin``) and, for a file of the candidate's own, ``where``
    (file:line). The compiler's sentence stays in ``build.places``, the verifier's record: it may quote
    what a designed file wrote, and no message reaches an author (failure_digest). A candidate that
    dropped something a designed file uses often fails only where the program is linked, with no place in
    any file: ``undefined_references`` on the LinkError (and in ``build``) counts the linker's lines that
    say a name is defined nowhere, and names none of them.

    ``build.over_limit`` ({"kind", "allowed", "seen"}: _run_process' ``limit``) where a program of the build
    was ended for a limit of processes or of memory: with no place of a compiler that is a build that could
    not be made here (unavailable: the limit is the machine's, and nothing is known of the tree)."""
    from . import compiled
    status = build.get("status") if build.get("status") in NOT_BUILT else "failed"
    record = {"status": status, "seconds": round(spent, 4)}
    if build.get("error"):
        # A sentence of a toolkit or of the machine, kept for the owner's record: without the tree's place.
        said = str(build["error"])
        for place in sorted({str(root), os.path.realpath(root)}, key=len, reverse=True):
            said = said.replace(place, "<root>")
        record["error"] = said[:1000]
    result = {"name": check["name"], "stdout": ""}
    if status == "unavailable":
        record["missing"] = [str(name) for name in build.get("missing") or []]
        said = ("nanolize: the build could not be made here: " + record["error"]
                if record.get("error") and not record["missing"] else
                "nanolize: the toolchain of " + (parsed["language"] if parsed else "this check") + " is not there"
                + (": " + ", ".join(record["missing"]) if record["missing"] else ""))
        result.update(status="execution_failed", exit_code=None, error=said)
    elif status == "timed_out":
        record["limit"] = round(limit, 4) if limit is not None else None
        said = "nanolize: the build took longer than " + ("%g" % limit if limit is not None else "its") + " seconds"
        result.update(status="timed_out", exit_code=None)
        if limit is not None:
            result["timeout_seconds"] = record["limit"]
    else:
        places = [place for place in build.get("places") or [] if isinstance(place, dict)]
        record["places"] = [{"file": place.get("file"), "line": place.get("line"), "word": place.get("word")}
                            for place in places[:MAX_BUILD_PLACES]]
        if not record["places"] and str(build.get("log_tail") or "").strip():
            # A build that failed and named no place: the end of what it said, for the owner's record (never an
            # author's), without the tree's place. Who asks why a build gave no program has nothing else to read.
            tail = " ".join(str(build["log_tail"]).split())
            for place in sorted({str(root), os.path.realpath(root)}, key=len, reverse=True):
                tail = tail.replace(place, "<root>")
            record["said"] = tail[-600:]
        said = "\n".join(compiled.common.place_line(place) for place in record["places"]) \
            or "nanolize: the build failed and the compiler named no place"
        result.update(status="failed", exit_code=compiled.BUILD_FAILED)
        errors = _build_errors(root, record["places"], parsed["files"] if parsed else (), started, tracked)
        # How many lines of the linker say that a name is defined nowhere: among the places, or in what is kept
        # of the end of the build's output where the toolkit kept fewer places than that. A line of source that a
        # compiler quotes says what the tree wrote: it is no line of the linker's.
        undefined = min(10 ** 6, max(
            sum(1 for place in places if _UNDEFINED.match(str(place.get("word") or ""))),
            sum(1 for line in str(build.get("log_tail") or "").splitlines() if _UNDEFINED.search(line) and not _QUOTED.match(line))))
        if undefined:
            record["undefined_references"] = undefined
            link = next((error for error in errors if error["type"] == "LinkError"), None)
            if link is None:
                link = {"type": "LinkError", "origin": "other"}
                errors.append(link)
            link["undefined_references"] = undefined
        if errors:
            result["output_errors"] = errors
    if isinstance(build.get("over_limit"), dict):
        record["over_limit"] = {key: build["over_limit"].get(key) for key in ("kind", "allowed", "seen")}
    raw = (said + "\n").encode("utf-8")
    result.update(stderr=said + "\n", stdout_sha256=hashlib.sha256(b"").hexdigest(), stderr_sha256=hashlib.sha256(raw).hexdigest(),
                  duration_seconds=0.0, staging_seconds=round(spent, 4), output_truncated=False)
    result[BUILD] = record
    return result


def _build_errors(root: Path, places: list, designed=(), started=None, tracked=None) -> list:
    """What an author may be told of the ``places`` of a failed build (_not_built), as errors of a failed
    check's digest: {"type", "origin"} and, for a place in a file of the candidate's own, "where".

    A place is the candidate's (``origin`` candidate, ``where`` file:line) under the rule a traceback's
    frame is held to (failure_digest._owner), said for the source of a compiled language: its file is a
    regular file inside the tree, of plain name segments, reached through no link and in no directory that
    no inspection enters; a file of a language with a compiled toolkit (a header included); no designed
    file of the check (``designed``), no file below a directory of designed files and no test by its
    place or name; there before the check started
    (``started``) and, where the caller listed the tree before the check (``tracked``; the Git index
    without it), one of those files with those bytes; and the line is one of its lines. So what a compiler
    printed can choose among the author's own files and their lines, and nothing else. A designed file and
    every test is ``verifier``, with no place; anything else (a system header, the verifier's runner, a
    file the build itself made) ``other``. A place without a line is a linker's, and so is one whose word
    begins as a linker says that a name is defined nowhere (_UNDEFINED), whatever line it names."""
    from . import failure_digest, languages
    from .leaf_assignment import DESIGNED_DIRECTORY
    cache, found = {}, []
    if tracked is not None:
        cache[failure_digest._TRACKED] = set(tracked)
        cache[failure_digest._BYTES] = tracked if isinstance(tracked, dict) else None

    def owner(name):
        # Plain names first (no absolute path, no step out of the tree, no name that starts with a dot): nothing
        # else is asked of a path that is none.
        parts = PurePosixPath(name).parts if isinstance(name, str) and name else ()
        if (not parts or len(name) > failure_digest.MAX_PATH or not all(failure_digest._SEGMENT.match(part) for part in parts)
                or any(is_skipped_dir(part) for part in parts[:-1])):
            return "other", None
        # A designed file of this check, any file where designed files stand (a directory of that name is the
        # verifier's whole, wherever a design put it), and a test by its place or name.
        if name in designed or DESIGNED_DIRECTORY in parts[:-1] or failure_digest._is_test(root, name, cache):
            return "verifier", None
        language = languages.LANGUAGES.get(languages.of_path(name))
        if language is None or language.toolkit is None:
            return "other", None
        facts = failure_digest._facts(root, name, cache)
        if facts is None or (started is not None and facts["changed"] >= started):
            return "other", None
        listed = failure_digest._tracked(root, cache)
        if listed is not None and name not in listed:
            return "other", None
        if cache.get(failure_digest._BYTES) is not None and cache[failure_digest._BYTES].get(name) != facts["sha256"]:
            return "other", None
        return "candidate", facts

    for place in places:
        line = place.get("line")
        whose, facts = owner(place.get("file"))
        linked = type(line) is not int or _UNDEFINED.match(str(place.get("word") or "")) is not None
        error = {"type": "LinkError" if linked else "CompileError", "origin": whose}
        if facts is not None and type(line) is int and 1 <= line <= facts["lines"]:
            error["where"] = place["file"] + ":" + str(line)
        if error not in found:
            found.append(error)
    return found


def _without(report) -> None:
    """Remove a run's report before the same command writes its next one, whatever the code under
    test left at that path."""
    try:
        Path(report).unlink(missing_ok=True)
    except OSError:
        shutil.rmtree(report, ignore_errors=True)


def _failed_without(parsed: dict) -> bool:
    """Whether a report that does not hold the verifier's own cases as they must come out (and has
    lost them: tripwire.read) shows a case of the project's own failing: the check has then
    failed, with or without them."""
    cases = parsed.get("cases") if parsed.get("case_evidence") == "available" else None
    return isinstance(cases, dict) and bool(cases.get("failed") or cases.get("errors"))


def _check_environment(check: dict) -> tuple[dict, dict]:
    """The check's environment, with a fixed hash seed only where it has none, and that seed.

    A seed the check sets, or inherits (wholly or through its allowlist), is kept.
    The seed is recorded per result rather than in the environment fingerprint. A repeated run
    that is to show whether the result holds under another seed names it in ``_hash_seed``
    (source ``repeat``, see _repeat_stability); it stands in for the default alone.
    """
    env = runtime_guard.check_environment(check)
    source = ("check" if "PYTHONHASHSEED" in check.get("env", {})
              else "inherited" if "PYTHONHASHSEED" in env else "default")
    if source == "default" and check.get("_hash_seed"):
        # A repeated run that takes another seed than the first one (_repeat_stability): only where the seed is
        # nanolize's own default, never over one the check sets or inherits.
        env["PYTHONHASHSEED"], source = check["_hash_seed"], "repeat"
    env.setdefault("PYTHONHASHSEED", HASH_SEED)
    return env, {"value": env["PYTHONHASHSEED"], "source": source}


def _process_exited(process: subprocess.Popen) -> bool:
    """Observe exit without reaping on POSIX, so the group ID stays reserved until cleanup."""
    if process.returncode is not None:
        return True
    if os.name == "posix" and hasattr(os, "waitid"):
        try:
            return (
                os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
                is not None
            )
        except ChildProcessError:
            pass
    return process.poll() is not None


# A step that runs under limits (``limited``): a build step and a run of a command claim, a designed benchmark's
# run, a compiled check's build and run. What such a step starts is code of the project or of a candidate, built
# and run on a node other jobs share. One temporary program of an author session once left a quarter of a
# million processes on a node; the node was lost, and another experiment on it with it. No check of main had a
# limit of processes or of memory, and a check without ``_limits`` has none now: nothing of it is changed.
#
# Such a step is started through a launcher (step_launcher.py: a small process of the verifier's own, which
# starts the command as its child, is handed every process of the step whose parent ended, looks at the step's
# processes in turns and ends what is left of it), behind the account's limit of processes (_under_limit).
LIMITS = {"processes": 4096}  # what a step under limits may add to the account's processes, unless it says
WATCH_SECONDS = 2.0   # how often the processes of such a step are counted
WATCH_SHARE = 0.75    # of its limit of processes: a step whose own processes pass this share is ended
ACCOUNT_ROOM = 4      # times its limit of processes: what the account's limit leaves a step, beyond the account's processes now
ROOM_FLOOR = 512      # and never less than this many, whatever a step's own limit: its first processes must start
MEMORY_SHARE = 0.9    # of the memory this process may use (its batch's): a step whose processes hold more is ended
END_SECONDS = 5.0     # how long a launcher that is told to end may take to end the processes of its step
OVER_LIMIT = "limit_exceeded"  # the status of a step that was ended for a limit; its ``limit`` says which
RECORD_BYTES = 65536  # more than a launcher's record ever is: what holds more is no record of a launcher
MEMORY_FILES = "/dev/shm"  # the memory file system: what a step leaves there holds memory when the step is gone
MEMORY_FILES_NAMED = 32    # files of it that a step's result names at most
STEP = "NANOLIZE_LIMITED_STEP"  # in the environment of a step under limits: a word of this run's, by which its processes are found


def limited(check, processes=None, memory_mb=None):
    """``check`` as a step that runs under limits (see LIMITS): at most ``processes`` more processes
    of the account than it had when the step started, and at most ``memory_mb`` megabytes held by
    the step's processes together; the defaults are LIMITS' processes and MEMORY_SHARE of the
    memory this process may use where the step runs. _run_process starts such a step through the
    launcher, behind the limit of processes."""
    return {**check, "_limits": {"processes": processes or LIMITS["processes"], **({"memory_mb": memory_mb} if memory_mb else {})}}


def _tasks():
    """The account's processes on this machine as /proc lists them, each thread counted as the limit
    of processes counts it; None where /proc cannot be read (no Linux)."""
    own, account = os.getuid() if hasattr(os, "getuid") else None, 0
    try:
        names = [name for name in os.listdir("/proc") if name.isdigit()]
    except OSError:
        return None
    for name in names:
        try:
            if os.stat("/proc/" + name).st_uid != own:
                continue
            with open("/proc/" + name + "/stat", "rb") as stream:
                account += int(stream.read().rpartition(b")")[2].split()[17])
        except (OSError, ValueError, IndexError):
            continue  # it ended meanwhile
    return account


def _stray(session, marker):
    """The processes of a step whose launcher is gone, as far as they can still be found, sorted:
    those of the launcher's session (``session``: its id), those that carry the step's word in their
    environment (``marker``: STEP's value), and what descends from one of them. A step's launcher
    ends every process of its step itself; this is for a launcher that was killed outright, whose
    processes then have no parent the verifier knows. [] where /proc cannot be read."""
    own, found, members = os.getuid() if hasattr(os, "getuid") else None, {}, set()
    try:
        names = [name for name in os.listdir("/proc") if name.isdigit()]
    except OSError:
        return []
    word = (STEP + "=" + marker).encode()
    for name in names:
        try:
            if os.stat("/proc/" + name).st_uid != own:
                continue  # a step runs as the account: another account's processes are none of its
            with open("/proc/" + name + "/stat", "rb") as stream:
                fields = stream.read().rpartition(b")")[2].split()
            found[int(name)] = int(fields[1])  # its parent
            if int(fields[3]) == session:  # its session
                members.add(int(name))
            with open("/proc/" + name + "/environ", "rb") as stream:
                if word in stream.read().split(b"\0"):
                    members.add(int(name))
        except (OSError, ValueError, IndexError):
            continue  # it ended meanwhile
    grew = True
    while grew:
        more = {pid for pid, parent in found.items() if parent in members} - members
        members, grew = members | more, bool(more)
    return sorted(members - {os.getpid()})


def _memory_allowed(limits):
    """The bytes the processes of a step under ``limits`` may hold together: what the step says, else
    MEMORY_SHARE of the memory this process may use (pair.memory_gb: the least of the machine's, of
    the limits of the control group this process is in and of the groups above it, and of what the
    scheduler gave the batch this process runs in); None where none of them can be read."""
    if limits.get("memory_mb"):
        return limits["memory_mb"] * 1024 * 1024
    from .pair import memory_gb
    had = memory_gb()
    return int(MEMORY_SHARE * had * 2 ** 30) if had else None


def _under_limit(command, limits, env=None, root=None):
    """``command`` as a step under ``limits`` is started: behind the limit of processes
    (compiled.common.limited: a shell line that sets it and then is the command), which is the
    account's processes now and ACCOUNT_ROOM times the step's ``processes`` more (ROOM_FLOOR at
    least). The limit is the account's on this machine, not the step's own: the kernel has no other
    for a process that may not make a control group. What other jobs of the account start meanwhile
    counts against it too (and the kernel counts some processes this process does not see), which
    is why it leaves that room: it is what stops a program that only starts processes, within the
    time the launcher takes to see it, and the launcher's look is what holds a step to its own
    number. Where the processes cannot be counted the command is started as it is, and the look
    alone holds.

    A program that is not there is said so here, as the system says it of a command that is
    started as it is (OSError: a step that could not be started). Behind the shell line it would
    be the shell's exit status, which reads as a program that ran and failed. ``env`` and
    ``root``: the environment and the directory the step is started with."""
    program = command[0]
    if os.sep in program:
        there = os.access(os.path.join(root or os.curdir, program), os.X_OK) and not os.path.isdir(os.path.join(root or os.curdir, program))
    else:
        there = shutil.which(program, path=(env or os.environ).get("PATH", os.defpath)) is not None
    if not there:
        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), program)
    counted = _tasks()
    if counted is None:
        return command
    from .compiled.common import limited as behind
    return behind(command, counted + max(ACCOUNT_ROOM * limits["processes"], ROOM_FLOOR))


_LAUNCHER = []  # the launcher's text, read once
# The line the launcher's interpreter is started with: it reads the launcher's text from a descriptor and is
# that text. The text itself is then no part of the command line (a project's script that ends processes by a
# word of their command line finds none of the launcher's own words there).
_READS = "import os\nstream = os.fdopen(%d, encoding='utf-8')\ntext = stream.read()\nstream.close()\nexec(text)\n"
# What an isolated interpreter still reads of its environment (it then says a line of its own on the step's
# standard error): kept from the launcher's interpreter and given to the command, whose variables they are.
_INTERPRETERS = ("PYTHONEXECUTABLE", "__PYVENV_LAUNCHER__")


def _launcher_text():
    """A descriptor from which the launcher's text is read (a pipe that holds it whole, its writing end
    closed); None where a pipe does not hold it, and the text then goes on the command line."""
    if not _LAUNCHER:
        _LAUNCHER.append(Path(__file__).with_name("step_launcher.py").read_text(encoding="utf-8"))
    data = _LAUNCHER[0].encode("utf-8")
    read, write = os.pipe()
    try:
        os.set_blocking(write, False)
        if os.write(write, data) != len(data):
            raise BlockingIOError
    except OSError:
        os.close(read)
        read = None
    finally:
        os.close(write)
    return read


def _launched(command, limits, allowed, descriptor, text=None, whole=False, given=()):
    """The command line that starts ``command`` through the launcher (step_launcher.py): this
    process's own interpreter, which loads nothing of a tree, of the environment's Python variables
    or of a site (-I -S), with the launcher's text (read from the descriptor ``text``, _READS; on
    the line itself where there is none), the descriptor it writes what it found to, and its
    settings: the most tasks the step may have (WATCH_SHARE of ``limits``' processes, below the
    limit itself, which stops a program that only starts processes before a look could count them),
    the bytes its processes may hold (``allowed``), how often it looks, how long processes that
    hold the step's output are waited for when the command has ended, and whether every process
    of the step is waited for (``whole``: a run whose figures are asked for; its seconds end with
    its last process). ``given``: variables (NAME=VALUE) the launcher puts into the command's
    environment, which its own interpreter is started without (_INTERPRETERS). Without ``limits``
    (a run that only asks what the system counted for it, ``_usage``) it has no limit to look for."""
    if not _LAUNCHER:
        _LAUNCHER.append(Path(__file__).with_name("step_launcher.py").read_text(encoding="utf-8"))
    settings = "tasks=%d,bytes=%d,watch=%s,grace=%s,whole=%d" % (
        int(WATCH_SHARE * limits["processes"]) if limits else 0, allowed or 0,
        (limits or {}).get("watch_seconds", WATCH_SECONDS), EXIT_GRACE_SECONDS, 1 if whole else 0)
    return [sys.executable, "-I", "-S", "-c", _READS % text if text is not None else _LAUNCHER[0],
            str(descriptor), settings, *given, "--", *command]


def _own_exit(process):
    """The exit status with which the launcher ``process`` ended by itself, read without taking it
    (its number stays its own until its group is removed); None while it runs, and where a signal
    ended it."""
    if process.returncode is None and os.name == "posix" and hasattr(os, "waitid"):
        try:
            found = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            found = None
        if found is not None:
            return found.si_status if found.si_code == os.CLD_EXITED else None
    code = process.poll()
    return code if code is not None and code >= 0 else None


def _launcher_said(channel, ended):
    """What the launcher of a step wrote to its end of the run's own channel (step_launcher.py: a
    line a fact, ``done`` last), read when it has ended: {"exit" | "signal", "wall", "cpu", "rss",
    "limit": {"kind", "allowed", "seen"}, "left", "told", "late", "error", "reaper", "held": [paths]}
    as far as it said them.

    The command of a step runs as the same account as its launcher, so nothing counts as the
    launcher's words but ONE whole record of a launcher that this process started and saw end by
    itself (``ended``: its exit status, _own_exit; None for one that a signal ended or that still
    runs), with the exit status that record says: the command's own, 128 and the signal's number,
    127 where the command could not be started, 143 where it had not ended. None for everything
    else: no record, more bytes than a record has, a line that is not a launcher's, a fact said
    twice, a record without its last line, another exit status. The step of such a launcher did
    not pass, whatever was read."""
    data = b""
    try:
        channel.setblocking(False)
        while len(data) <= RECORD_BYTES:
            chunk = channel.recv(RECORD_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
    except OSError:
        pass  # nothing more to read now
    finally:
        channel.close()
    if ended is None or len(data) > RECORD_BYTES or not data.endswith(b"\ndone\n"):
        return None
    said, held = {}, []
    try:
        for line in data.decode("utf-8").split("\n")[:-2]:
            name, _, rest = line.partition(" ")
            if name in said or (name in ("exit", "signal") and ("exit" in said or "signal" in said)):
                return None
            if name in ("exit", "signal", "rss", "left", "reaper"):
                said[name] = int(rest)
            elif name in ("wall", "cpu"):
                said[name] = float(rest)
            elif name == "limit":
                kind, allowed, seen = rest.split()
                if kind not in ("processes", "memory"):
                    return None
                said[name] = {"kind": kind, "allowed": int(allowed), "seen": int(seen)}
            elif name in ("told", "late") and rest == "1":
                said[name] = True
            elif name == "error":
                number, _, words = rest.partition(" ")
                said[name] = (int(number), words)
            elif name == "held":
                held.append(os.fsdecode(bytes.fromhex(rest)))
            else:
                return None
    except ValueError:
        return None
    expected = 127 if "error" in said else said["exit"] if "exit" in said else 128 + said["signal"] if "signal" in said else 143
    if "reaper" not in said or ended != expected:
        return None
    return {**said, **({"held": held} if held else {})}


def _memory_files():
    """The names in the memory file system now (MEMORY_FILES); None where there is none."""
    try:
        return set(os.listdir(MEMORY_FILES))
    except OSError:
        return None


def _memory_files_left(before, held=(), remove=False):
    """What a step that did not pass left in the memory file system: (removed, left), as paths.
    ``before``: the names it held when the step started (_memory_files). A name that was not there
    then and is the account's is one the step may have made; another step of the account that ran
    meanwhile may have made it too, so such a file is NAMED and stays, as a file a check of main
    left stays: first those the step's processes had open or mapped when the launcher ended them
    (``held``: its record's), then the others, sorted, MEMORY_FILES_NAMED at most. ``remove``: of
    a step that this process ended (its time, a limit, an interruption) and that so never reached
    a clean-up of its own. The new files its processes held are then REMOVED, and named as that."""
    own = os.getuid() if hasattr(os, "getuid") else None

    def mine(path):
        try:
            return os.lstat(path).st_uid == own
        except OSError:
            return False

    new = sorted(path for path in (os.path.join(MEMORY_FILES, name) for name in (_memory_files() or set()) - before)
                 if mine(path))
    held, removed = [path for path in sorted(set(held)) if path in new], []
    for path in held if remove else ():
        try:
            os.unlink(path)
            removed.append(path)
        except OSError:
            continue  # a directory, or it is gone
    left = [path for path in held if path not in removed] + [path for path in new if path not in held]
    return removed, left[:MEMORY_FILES_NAMED]


def _told_to_end(process):
    """Tell the launcher of a step that still runs to end it (the step ran out of its time, its
    output grew too large, its batch was interrupted): it ends every process of the step and then
    itself, END_SECONDS at most; the caller then removes its group as for every check."""
    if _process_exited(process):
        return
    try:
        os.kill(process.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return
    until = time.monotonic() + END_SECONDS
    while not _process_exited(process) and time.monotonic() < until:
        time.sleep(0.005)


def _end_step(process, marker, found=()):
    """End what can still be found of a step whose launcher did not end it (``found``: what was
    found of it before its group was removed; then _stray again), each process stopped first, so
    that none starts another while the others are ended, and then killed; again while any is left,
    a few times."""
    for number in range(5):
        pids = sorted({*(found if not number else ()), *_stray(process.pid, marker)})
        if not pids:
            return
        for sent in (signal.SIGSTOP, signal.SIGKILL):
            for pid in pids:
                try:
                    os.kill(pid, sent)
                except (ProcessLookupError, PermissionError):
                    pass
        time.sleep(0.05)


def _confine(cpus):
    """Confine the calling thread to the processors ``cpus`` and return the ones it had, for the
    call that gives them back; None, and nothing done, for no processors and where the system
    cannot set them (a process then starts where the scheduler puts it)."""
    if not cpus or not hasattr(os, "sched_setaffinity"):
        return None
    try:
        before = os.sched_getaffinity(0)
        os.sched_setaffinity(0, cpus)
    except (OSError, ValueError):
        return None
    return before


def _run_process(
    root: Path,
    check: dict,
    *,
    output_limit: int = MAX_OUTPUT_BYTES,
    stop_on_overflow: bool | None = None,
) -> dict:
    """Run one check in its own process group and remove that group on every exit path.

    Output-compare checks stop at the output bound because their evidence would be
    incomplete. Exit-only checks keep running and record that output was truncated.
    The main process's exit status decides the result; descendants that keep the
    output pipes open get a short grace period and are then killed with the group.
    A passing output check whose descendants were still writing is
    ``output_incomplete``: what was captured is not its complete output.

    Two times are kept. ``duration_seconds`` is the command's own: from the start of its process
    to the moment its process group is gone. The check's timeout counts from that start too.
    A check that carries ``_until`` (a moment on the monotonic clock: its caller's deadline) ends
    by then at the latest, as one that ran out of its time.
    ``staging_seconds`` is the rest of what this call took: putting the check's places in order
    before the command starts (check_sandbox.confine: its own directory, the directories it is
    lent, where no sandbox program can mount them a copy of them) and taking them away after it.
    What judges a check reads the first: whether it is light enough to repeat and to knock out,
    whether it ran out of its time, whether a candidate is slower. What plans the time of a batch
    of checks reads their sum. Both were one number, and a check of a few seconds whose install
    took minutes to lend was a heavy check that ran out of its own timeout while it waited.
    """
    if stop_on_overflow is None:
        stop_on_overflow = check.get("compare") == "output"
    began = time.monotonic()
    started = ended = None  # of the command's process: set where there is one
    output = {"stdout": bytearray(), "stderr": bytearray()}
    # Of a run that asks for it (``_tail_bytes``: a build step of a command claim): the end of each stream,
    # where it printed more than ``output_limit`` keeps of its start.
    kept_end = check.get("_tail_bytes") if type(check.get("_tail_bytes")) is int else 0
    ends = {"stdout": bytearray(), "stderr": bytearray()}
    lock, oversized, truncated = threading.Lock(), threading.Event(), threading.Event()
    env, seed = _check_environment(check)
    if check.get("_tripwire"):
        from . import tripwire
        env = tripwire.environment(env, check["_tripwire"])
    result = {"name": check["name"], "exit_code": None, "status": "execution_failed", "hash_seed": seed}
    from . import check_sandbox, own_release_watch
    # The verifier's own directories for this run: where the process writes its reports.
    reports = [str(Path(check["_junit_report"]).parent)] if check.get("_junit_report") else []
    done = None  # what removes the check's own places, once it has them
    watch = process = None
    shelved = None  # of a step under limits: the names the memory file system held before it (_memory_files)
    try:
        # A check that is lent a release of the project's own packages says what it read of them
        # (own_release_watch): its Node processes load a recorder and write into a directory of this
        # run's. Any other check has no watch, and nothing of it is touched.
        watch = own_release_watch.begin(root, check, env)
        if watch is not None:
            env, reports = watch.environment, [*reports, watch.directory]
        command, env, done = check_sandbox.confine(root, check, env, [*reports, *check.get("_writable", [])],
                                                   check.get("_borrowed"))
        # A step under limits (limited), and a run that asks what the system counted for it (``_usage``): started
        # through the launcher, a limited one behind the limit of processes. The launcher writes what it found
        # to its end of a pair of sockets of this run's (``heard``: this end, read when the launcher has ended; a
        # socket and no pipe, because a pipe of the launcher can be opened by the step's command through /proc).
        limits = check.get("_limits") if os.name == "posix" else None
        through = os.name == "posix" and bool(sys.executable) and bool(limits or check.get("_usage"))
        launched = _under_limit(command, limits, env, root) if limits else command
        marker = uuid.uuid4().hex if limits else None
        heard = written = text = None
        if limits:
            env = {**env, STEP: marker}
            shelved = _memory_files()  # what the memory file system holds before the step: what is new after it may be the step's
        if through:
            heard, written = socket.socketpair()
            text = _launcher_text()
            launched = _launched(launched, limits, _memory_allowed(limits) if limits else None, written.fileno(), text,
                                 bool(check.get("_usage")), [name + "=" + env[name] for name in _INTERPRETERS if name in env])
            env = {name: value for name, value in env.items() if name not in _INTERPRETERS}
        started = time.monotonic()
        # A run that is confined to processors (``_cpus``: a command claim that declares them,
        # performance_commands.confined) is started from a thread that is confined to them for the start: the
        # process inherits them, and so does everything it starts, with no moment in which it runs elsewhere.
        held = _confine(check.get("_cpus"))
        try:
            process = subprocess.Popen(
                launched,
                cwd=root,
                env=env,
                shell=False,
                stdin=subprocess.PIPE if "stdin" in check else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=os.name == "posix",
                **({"pass_fds": (written.fileno(), *((text,) if text is not None else ()))} if through else {}),
            )
        finally:
            _confine(held)
            if written is not None:
                written.close()
                if process is None:
                    heard.close()
            if text is not None:
                os.close(text)
    except OSError as exc:
        ended = time.monotonic()
        if done is not None:
            done()
        result["error"] = f"{type(exc).__name__}: {exc}"
    else:

        def read(stream, name):
            try:
                while True:
                    chunk = os.read(stream.fileno(), 65536)
                    if not chunk:
                        break
                    with lock:
                        remaining = max(
                            0, output_limit - sum(len(data) for data in output.values())
                        )
                        output[name].extend(chunk[:remaining])
                        if len(chunk) > remaining:
                            truncated.set()
                            if kept_end:
                                ends[name].extend(chunk[remaining:])
                                del ends[name][:-kept_end]
                            if stop_on_overflow:
                                oversized.set()
                                break
            finally:
                stream.close()

        def write():
            try:
                process.stdin.write(check["stdin"].encode("utf-8"))
                process.stdin.flush()
            except (BrokenPipeError, OSError):
                pass
            finally:
                try:
                    process.stdin.close()
                except OSError:
                    pass

        threads = [
            threading.Thread(target=read, args=(process.stdout, "stdout"), daemon=True),
            threading.Thread(target=read, args=(process.stderr, "stderr"), daemon=True),
        ]
        said = None  # what the launcher of a step found (_launcher_said)
        if "stdin" in check:
            threads.append(threading.Thread(target=write, daemon=True))
        try:
            for thread in threads:
                thread.start()
            deadline = started + check["timeout"]
            if type(check.get("_until")) in (int, float):
                # The caller's own deadline (on the monotonic clock), where it has one: the run ends by it
                # whatever putting its places in order took before the start. A timeout that the caller
                # shortened to what was left counts from the process's start and would end after it.
                deadline = min(deadline, check["_until"])
            own_time = deadline == started + check["timeout"]  # the time that may run out is the step's own, not its caller's
            exited = None
            while True:
                if oversized.is_set():
                    result["status"] = "output_limit_exceeded"
                    break
                interrupt = getattr(_INTERRUPT, "event", None)
                if interrupt is not None and interrupt.is_set():
                    result["error"] = "interrupted"  # the batch this check ran in was interrupted (_in_copies)
                    break
                now = time.monotonic()
                if exited is None and _process_exited(process):
                    exited = now
                if exited is not None:
                    if not any(thread.is_alive() for thread in threads):
                        break
                    if now >= min(exited + EXIT_GRACE_SECONDS, deadline):
                        # Descendants still hold the output pipes; the main
                        # process has finished and its status is the result.
                        result["descendants_held_output"] = True
                        break
                elif now >= deadline:
                    result["status"] = "timed_out"
                    break
                time.sleep(0.01)
        finally:
            # Every exit path, including passing checks, exceptions and
            # interrupts, removes the whole process group: no background
            # descendant outlives its check.
            stray = None
            if through:
                _told_to_end(process)  # a step that still runs: its launcher ends every process of it, then itself
                said = _launcher_said(heard, _own_exit(process))  # one record, of a launcher that ended by itself
                if limits and not (said or {}).get("reaper"):
                    # The launcher was killed outright, or the system hands it no orphan: what can still be found
                    # of the step is ended below, so that none of it outlives the step. It is looked for now,
                    # before the launcher's group is removed: a process that left the group is found through
                    # its parent only while that parent lives.
                    stray = _stray(process.pid, marker)
            if os.name == "posix" or process.poll() is None:
                _kill_tree(process)
            if stray is not None:
                _end_step(process, marker, stray)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            for thread in threads:
                if thread.ident is not None:
                    thread.join(timeout=1)
            ended = time.monotonic()
            done()  # with the processes gone: the check's own temporary directory
        result["exit_code"] = process.returncode
        if through and said is None and process.returncode is not None and process.returncode >= 0:
            # A launcher that ended by itself and left no record of its own (_launcher_said): nothing says how
            # the command ended, and the launcher's exit status alone is not taken for it.
            result["error"] = "the step's launcher ended with status %d and left no record of the step" % process.returncode
        if said is not None:
            # A step that ran through the launcher: the command's own end is what the launcher says of it (the
            # launcher's exit status repeats it, and the record is held to that), and so is what the step passed
            # and what it left.
            if said.get("late") and result["status"] == "timed_out":
                # The command itself had ended within the step's time; what it left was still there when the time
                # was over, and the launcher ended it. A run whose figures are asked for is waited for to its last
                # process (its seconds end there): its processes outlived the step's own time, which is a limit
                # the step passed. Any other step ended as its command did, as a plain check does whose
                # descendants still hold its output when its time is over.
                if not check.get("_usage"):
                    result["status"] = "execution_failed"  # decided below, by the command's own end
                elif own_time:
                    result.update(status=OVER_LIMIT, limit={"kind": "seconds", "allowed": math.ceil(check["timeout"]),
                                                            "seen": math.ceil(time.monotonic() - started)})
            if "error" in said:
                # The command could not be started: no run of the step that failed (as with a program that is
                # not there, which is said before the launcher is started).
                result.update(exit_code=None, error="OSError: [Errno %d] %s" % said["error"])
            elif "exit" in said or "signal" in said:
                result["exit_code"] = said["exit"] if "exit" in said else -said["signal"]
            if said.get("limit") and result["status"] not in {"timed_out", "output_limit_exceeded"} and "error" not in result:
                # Its processes were more, or held more, than a step may: the launcher ended all of them, and
                # the step says which limit it passed. It did not fail by its own exit.
                result.update(status=OVER_LIMIT, limit=said["limit"])
            if said.get("left"):
                result["descendants_held_output"] = True  # processes of the step still held its output when it ended
            if check.get("_usage") and "wall" in said and not said.get("told") and "limit" not in said:
                # What was measured of the run (a command claim's number that names one, performance_commands), by
                # the launcher: the seconds from the command's start to its end, the processor seconds of every
                # process of the step, also one that nobody waited for, and the largest resident set of one of
                # them, in MiB (the system counts it in KiB, in bytes on macOS). A command started from the
                # launcher starts from the launcher's few megabytes, and no figure is less than that.
                result["usage"] = {"wall_seconds": round(said["wall"], 4), "cpu_seconds": round(said["cpu"], 4),
                                   "peak_rss_mib": round(said["rss"] / (1024 * 1024 if sys.platform == "darwin" else 1024), 2)}
        if result["status"] not in {"timed_out", "output_limit_exceeded", OVER_LIMIT} and "error" not in (said or {}):
            # (A step whose launcher left no record did not pass, whatever status the launcher ended with.)
            result["status"] = "passed" if result["exit_code"] == 0 and not (through and said is None) else "failed"
            if (result["status"] == "passed" and result.get("descendants_held_output")
                    and check.get("compare") == "output"):
                result["status"] = OUTPUT_INCOMPLETE
    report = check.get("_junit_report")
    for name, data in output.items():
        raw = bytes(data)
        for path in {report, os.path.realpath(report)} if report else ():
            # The verifier picks a fresh report path per run; it is not program output.
            raw = raw.replace(os.fsencode(path), JUNIT_PATH.encode())
        if check.get("_tripwire"):
            # Nor are the names of the verifier's own cases and of their plugin, new for every run.
            from . import tripwire
            raw = tripwire.unnamed(raw, check["_tripwire"])
        if watch is not None:
            raw = watch.unnamed(raw)  # nor the directory of this run's records
        result[name] = raw.decode("utf-8", errors="replace")
        result[name + "_sha256"] = hashlib.sha256(raw).hexdigest()
        if ends[name]:
            result[name + "_tail"] = bytes(ends[name]).decode("utf-8", errors="replace")
    if shelved is not None and process is not None and result["status"] != "passed":
        # What a step that did not pass left in the memory file system: named in its result; and removed where
        # this process ended the step, as far as the step's processes held it when they were ended.
        ours = result["status"] in {"timed_out", "output_limit_exceeded", OVER_LIMIT} or result.get("error") == "interrupted"
        removed, left = _memory_files_left(shelved, (said or {}).get("held", ()), ours)
        result.update({**({"memory_files_removed": removed} if removed else {}), **({"memory_files_left": left} if left else {})})
    refused = check_sandbox.refusal(command, result["exit_code"], result["stderr"]) if started is not None else None
    if refused is not None:
        # The launcher could not make the mounts, so the check's command was never started: no run of the
        # check that failed, but one that could not be launched (as with a program that is not there).
        result.update(status="execution_failed", exit_code=None, error=refused)
    lent = check_sandbox.lent_as(done) if done is not None else None
    if lent not in (None, check_sandbox.SANDBOX):
        # How what the check is lent stood in its tree, where no sandbox program mounted it: as it was
        # decided when the check's places were put in order (check_sandbox.confine), by the process that
        # ran the check. A comparison is of runs whose install was mounted, or of runs whose install was
        # copied (compare_result).
        result["dependencies_lent"] = lent
    if watch is not None:
        if process is not None and refused is None:
            result[own_release_watch.FIELD] = watch.read()  # what the run's processes read of the lent releases
        else:
            watch.close()  # the check's command was never started: no run, and nothing to say of one
    ran = ended - started if started is not None else 0.0  # no process: its places could not be put in order
    result["duration_seconds"] = round(ran, 4)
    result["staging_seconds"] = round(max(0.0, time.monotonic() - began - ran), 4)
    result["output_truncated"] = truncated.is_set()
    return result


def _changed_files(before: dict, after: dict, monitored: bool = False) -> list[str]:
    old, new = before["files"], after["files"]
    changed = []
    for path in sorted(set(old) | set(new)):
        if monitored and not any(
            entries.get(path, {}).get("kind") in MONITORED_KINDS for entries in [old, new]
        ):
            continue
        if old.get(path, {}).get("sha256") != new.get(path, {}).get("sha256"):
            changed.append(path)
    return changed


def _held_changes(before: dict, after: dict) -> list[str]:
    """The files of ``after`` that ``before`` does not hold with the same bytes, sorted: in a
    comparison, the files of the candidate that differ from the original's or that the original
    does not hold, which is what its authors wrote (repair_policy._written). A file of the original
    that the candidate lacks is among ``files`` and not here."""
    old, new = before["files"], after["files"]
    return sorted(path for path in new if old.get(path, {}).get("sha256") != new[path].get("sha256"))


def _absent_files(before: dict, after: dict) -> list[str]:
    """The files of the snapshot ``before`` that ``after`` does not hold and that an error may name
    as a file a check could not open (failure_digest.data_file: no Python source, no test, no
    tool's file), sorted: in a comparison, what the original has and the candidate lacks
    (repair_policy.told_missing_file reads it). A rewrite leaves most of the original's source
    files out, which no error names: they are not listed a second time beside ``files``."""
    from .failure_digest import data_file
    return sorted(name for name in set(before["files"]) - set(after["files"]) if data_file(name))


def _issue(code: str, detail: str, paths: list[str] | None = None) -> dict:
    result = {"code": code, "detail": detail}
    if paths is not None:
        result["paths"] = paths
    return result


def _scope_violations(before: dict, after: dict, scope: str) -> list[str]:
    if scope == ".":
        return []
    violations = []
    for path in _changed_files(before, after):
        inside = path == scope or path.startswith(scope + "/")
        added_test = (
            path not in before["files"] and after["files"].get(path, {}).get("kind") == "test"
        )
        if not inside and not added_test:
            violations.append(path)
    return violations


def added_files_issue(paths) -> dict:
    """The issue both verifiers report for source, test or dependency files that a candidate's checks
    added to its tree: what the candidate's own code wrote into the project while they ran. A file a
    check adds can change what a later check imports or collects, so no result of that run is
    evidence; but the author can repair the code that writes it (one of
    repair_policy.CANDIDATE_DEFECT_ISSUES, whose paths are fed back), as nobody can repair a frozen
    input that changed. A file it adds where frozen inputs are (a declared input, the test runner's
    settings) changes those as well, which stays a frozen input changed."""
    from . import prompts
    return _issue("checks_added_files", prompts.text("shared.candidate_defect.checks_added_files"), sorted(paths))


def _capture_issues(
    before: dict, after: dict, old_environment: dict, new_environment: dict, *, candidate: bool = False,
    uses=None,
) -> list[dict]:
    """What went wrong while checks ran, from the snapshots and environments taken before and after.
    With ``candidate`` (a candidate's comparison) a monitored file that was not in the tree before is
    one the candidate's code wrote (added_files_issue), and only a change or removal of one that was
    there is a frozen input changed; on the original (a baseline) any change is. ``uses`` is given
    for an original whose selection is known (capabilities.selection_uses): a snapshot is then
    incomplete only for what stops every reader and for a file that selection's run uses
    (repository.blocking). For a candidate of such an original it is capabilities.candidate_uses:
    all that could not be read or parsed but what the original itself was frozen with, unchanged."""
    issues = []
    changed = _changed_files(before, after, monitored=True)
    added = [path for path in changed if path not in before["files"]] if candidate else []
    changed = [path for path in changed if path in before["files"]] if candidate else changed
    if changed:
        issues.append(
            _issue(
                "checks_modified_inputs",
                "Checks changed source, test or dependency files while running.",
                changed,
            )
        )
    if added:
        issues.append(added_files_issue(added))
    if before.get("git_head") != after.get("git_head"):
        issues.append(
            _issue("checks_changed_head", "The Git revision changed while checks were running.")
        )
    if blocking(before, uses) or blocking(after, uses):
        issues.append(
            _issue(
                "incomplete_snapshot", "At least one snapshot did not inspect all relevant files."
            )
        )
    if any(
        runtime.get("status") != "recorded"
        for environment in (old_environment, new_environment)
        for runtime in environment.get("python_runtimes", {}).values()
    ):
        issues.append(
            _issue(
                "runtime_environment_unavailable",
                "Could not inspect an actual Python check interpreter.",
            )
        )
    if old_environment != new_environment:
        issues.append(
            _issue(
                "environment_changed_during_checks",
                "The recorded execution environment changed while checks were running.",
            )
        )
    return issues


class _RecordTooLarge(Exception):
    """A record that was not put in place for its size; its argument is the bytes of its file."""


def _write_json(path: Path, value: dict, limit: int | None = None) -> None:
    """Write a new JSON record atomically; never replace an existing path.

    A check may itself create the destination after pre-validation, so a
    completed same-directory file is linked into place, never renamed over it.
    With ``limit``, a record whose file is larger is not put in place
    (_RecordTooLarge): the size is that of the file, as a reader measures it.
    """
    temporary = path.with_name(".nanolize-" + uuid.uuid4().hex + ".tmp")
    try:
        write_json(temporary, value)
        if limit is not None and temporary.stat().st_size > limit:
            raise _RecordTooLarge(temporary.stat().st_size)
        os.link(temporary, path)
    except FileExistsError as exc:
        raise ValueError("Baseline output already exists; refusing to overwrite it") from exc
    finally:
        temporary.unlink(missing_ok=True)


def seal(payload: dict) -> dict:
    """The payload with an integrity digest of its content; any edit invalidates it."""
    return {**payload, "integrity": {"algorithm": "sha256", "digest": _digest(payload)}}


def write_sealed(path: Path, payload: dict, label: str = "Baseline") -> dict:
    """Seal ``payload`` and write it as a new record at ``path``; returns the sealed record.

    A sealed record is read with a bound (read_sealed: MAX_BASELINE_BYTES), so one above it could
    be written and never read again: a baseline that its own job cannot load. Such a record is
    refused here, and nothing is left at ``path``. What makes a baseline that large is the test
    cases its checks report, each kept with its status (a report may hold
    leaf_test_validity.MAX_CASES of them), so the error names the checks that report the most:
    splitting one of them is what an owner can do.
    """
    record = seal(payload)
    try:
        _write_json(path, record, limit=MAX_BASELINE_BYTES)
    except _RecordTooLarge as error:
        counted = sorted(((len(result["case_status"]), str(result.get("name"))) for result in payload.get("results") or []
                          if isinstance(result, dict) and isinstance(result.get("case_status"), dict)
                          and result["case_status"]), key=lambda item: (-item[0], item[1]))
        raise ValueError(
            "%s record is %.1f MiB, more than the %g MiB a baseline is read with; it was not written."
            % (label, error.args[0] / 2 ** 20, MAX_BASELINE_BYTES / 2 ** 20)
            + (" The checks that report the most test cases: " + ", ".join(
                "%s (%d)" % (name, count) for count, name in counted[:3])
               + ". Split such a check into checks that each report fewer cases (one for a test file, or for a "
                 "-k expression)." if counted else "")) from None
    return record


def read_sealed(path: Path, label: str = "Baseline") -> dict:
    """A bounded JSON record whose integrity digest matches its content."""
    record = read_json(path, limit=MAX_BASELINE_BYTES)
    integrity = record.get("integrity")
    body = {key: value for key, value in record.items() if key != "integrity"}
    if (not isinstance(integrity, dict) or integrity.get("algorithm") != "sha256"
            or integrity.get("digest") != _digest(body)):
        raise ValueError(
            label + " integrity digest does not match; capture a new baseline rather than editing it")
    return record


def observe_baseline(
    root: Path, checks: list[dict], selected: list[dict], before: dict, excluded=frozenset(),
    repeat_light: tuple[int, float] | None = None, beside=0, vary: bool = False,
    elsewhere: bool | str | Path = False, uses=None, built: bool = False,
) -> tuple[dict, dict]:
    """Freeze the inputs and environment of ``checks``, then run ``selected`` once.

    ``built``: a job's word that its own preparation ran in this tree, so that a program it built
    there that a check starts is recorded as the tree's own (built_programs: its entry among the
    inputs says so beside the digest, and the environment names it by its place). No other
    capture says it, and a capture without it records every file a command names as it always did.

    Returns the frozen ``verification_inputs``, ``environment``, ``results`` and
    capture ``issues`` (each failed check attributed by name), and the snapshot
    taken after the checks. Passing output checks run twice; with ``repeat_light``
    (runs, light_seconds) every passing check within light_seconds runs that many times.
    ``vary`` gives each repeated run another hash seed than the first (_repeat_stability): for
    the trial of designed files, whose designer can change a file that does not hold then. A
    baseline of the original's own checks repeats under the one seed its comparisons use.

    ``elsewhere`` says that the candidates of this baseline will run in another tree than this
    one: the freeze of a job that keeps the original in a worktree of its own, which gives the
    tree its candidate is compared in (True where the caller does not know it). Only then is each
    passing output check that is no scenario also run in a private copy of the tree at another
    path, and one that depends on the tree (_ask_of_the_tree) is an issue
    (tree_dependent_output): its output cannot be a candidate's. No other capture asks. A
    capture by hand is verified in the checkout it was made in, edited in place, and a fixed
    job's one worktree holds the original and then the candidate: there the path is the same
    on both sides, a copy of the tree would be waste, and the issue would turn a baseline that
    is ready into one that is not.

    The results are what the baseline can hold and still be read again (keep_records_readable,
    MAX_BASELINE_BYTES): beside what is frozen here (the snapshot, the checks, their inputs and
    environment), what the caller writes into the baseline with them (``beside``: its bytes, or
    what measures them) and what the baseline gains afterwards (_BASELINE_RESERVE). Case
    evidence that it could not hold is given up here, where the baseline is made, and whatever
    reads the results afterwards reads them as they are kept.
    """
    # One question to Git for the first words of all the checks, where a job asks at all.
    programs = job_programs(root, checks, built, known=before.get("files") or ())
    said = () if programs is None else (programs,)  # without a job's word the environment is asked as it always was
    environment = _environment(root, checks, *said)
    variables = environment_variables(root, checks, environment)
    inputs = _verification_inputs(root, checks, built=programs)
    held = held_inputs(inputs) if built else inputs  # what the tree is held to while its own checks run
    with _for_side(selected, "original") as sided:
        results = keep_records_readable(
            _run_checks(root, sided, held, repeat_output=True, repeat_light=repeat_light, probe_copies=True,
                        vary=vary, elsewhere=elsewhere),
            beside=lambda: (sum(map(_record_bytes, (before, checks, inputs, environment, variables)))
                            + (beside() if callable(beside) else beside) + _BASELINE_RESERVE),
            limit=MAX_BASELINE_BYTES)
    after = collect_snapshot(root, exclude_paths=excluded)
    issues = _capture_issues(before, after, environment, _environment(root, checks, *said), uses=uses)
    if _refresh_inputs(root, held) != held:
        issues.append(_issue(
            "checks_modified_verification_inputs",
            "Checks changed their frozen verification scripts or explicit input files.",
        ))
    issues.extend(
        {**_issue("preexisting_failure",
                  f"Baseline check {result['name']!r} did not pass: {result['status']}."),
         "checks": [result["name"]]}
        for result in results
        if result["status"] != "passed"
    )
    unstable, flaky = unstable_checks(results, [])
    if flaky:
        issues.append({
            **_issue(
                "flaky_baseline_check",
                "Checks passed once and then did not pass the same way on a repeated run; "
                "their candidate results are unverified, not regressions.",
            ),
            "checks": sorted(flaky),
        })
    if unstable:
        issues.append({
            **_issue(
                "unstable_baseline_output",
                "Output checks produced different output on two baseline runs; "
                "their output cannot be compared and remains unverified.",
            ),
            "checks": sorted(unstable),
        })
    placed = {name: streams for name, streams in tree_dependent_streams(results, []).items()
              if name not in unstable and name not in flaky}
    if placed:
        issues.append({
            **_issue(
                TREE_DEPENDENT,
                "Output checks printed something else in a copy of the tree at another path, alone there and "
                "while the tree still printed what it printed first: their output names the tree it ran in or "
                "differs with the place. A candidate runs in another tree: in those streams a difference that "
                "is the path of the tree alone is no regression and remains unverified, and so does any "
                "difference there where the original's own two outputs differed by more than that path.",
            ),
            "checks": sorted(placed),
            # Which streams differ, for a record that keeps the issue and not the mark on each result.
            "streams": {name: sorted(placed[name]) for name in sorted(placed)},
        })
    observed = {"verification_inputs": inputs, "environment": environment, VARIABLES: variables,
                "results": results, "issues": issues}
    # How the original's own production code reaches for the test machinery (a plugin of the runner
    # does): a candidate may reach as far and no further. Absent when it does not, as mostly.
    from . import test_machinery
    reached = sorted({kind for kinds in test_machinery.reach(root, before["files"]).values() for kind in kinds})
    if reached:
        observed["test_machinery"] = reached
    if _compiled_checks(checks):
        # And, where checks are designed files of a compiled language, what the original's own files name of
        # the verifier's machinery for them (a project that sets a launcher for its compilers does): said also
        # where they name nothing, so that a comparison knows that it was looked for.
        observed[COMPILED_MACHINERY] = sorted({word for words in test_machinery.compiled(root, before["files"]).values()
                                               for word in words})
    # The docstrings the original's own production code reads when it runs (a command line that prints
    # one as its help or parses its options out of one), with the string constants it joins to them:
    # their wording is behavior, which every author is told to copy unchanged (source_reference names
    # them in the index of the lent files). Read from the source alone, and held to by no digest:
    # the checks that compare what the program prints are what holds a candidate to them. Absent
    # when no file reads one, as mostly. One file that cannot be followed is counted there and stops no
    # other (``unread_files``); a reading that fails as a whole loses no baseline, since it is advice
    # for authors: the key then holds the kind of error alone (``unread``) and names nothing.
    from . import docstring_examples
    try:
        read = docstring_examples.read_at_run_time(root, before["files"])
    except Exception as error:  # a source that no reading gets through
        from .execution import WORKER_STOPS
        if isinstance(error, WORKER_STOPS):  # the job worker's own stop, raised wherever its main thread is
            raise
        read = {"unread": type(error).__name__}
    if read:
        observed["docstrings_read_at_run_time"] = read
    # A runner without case reports says only how many tests it ran. Where the tree builds a unittest
    # suite of doctests, some of them may be examples of production docstrings: the baseline keeps
    # which docstrings those are, once, for a comparison that does not hold a candidate to them
    # (docstring_examples.possible), and with each run that counts its tests the files of those that
    # its own suites are built for (docstring_examples.counted; none for a check that runs no doctest).
    # Absent where no check counts its tests or no such suite is built.
    counted = [result for result in results if type(result.get("tests_ran")) is int and result.get("status") == "passed"]
    if counted:
        possible = docstring_examples.possible(root)
        if possible:
            observed["docstring_examples_possible"] = possible
            argv, parsed = {check["name"]: check["argv"] for check in selected}, {}
            for result in counted:
                result["docstring_examples_files"] = docstring_examples.counted(
                    root, argv.get(result["name"]), possible, parsed)
    return observed, after


def capture_baseline(
    path: str | Path,
    checks: list[dict],
    output: str | Path | None = None,
    scope: str = ".",
    allow_execution: bool = False,
) -> dict:
    """Run explicitly allowed checks and save their immutable comparison inputs."""
    _require_execution(allow_execution)
    checks = _checks(checks)
    root = Path(path).resolve()
    baseline_id = uuid.uuid4().hex
    destination = (
        Path(output)
        if output is not None
        else root / ".nanolize" / "baselines" / (baseline_id + ".json")
    )
    if not destination.is_absolute():
        destination = root / destination
    destination = destination.resolve()
    if output is None and not destination.is_relative_to(root):
        raise ValueError("Default baseline storage must remain inside the repository")
    if destination.suffix.lower() != ".json":
        raise ValueError("Baseline output must have a .json extension")
    if destination.exists():
        raise ValueError(
            "Baseline output already exists; choose a new path to preserve existing files"
        )
    excluded = (
        {destination.relative_to(root).as_posix()} if destination.is_relative_to(root) else set()
    )
    selected = collect_snapshot(root, scope=scope, exclude_paths=excluded)
    requested_scope = selected["scope"]
    # Scope limits the proposed refactor, never the checks' frozen inputs.
    before = selected if requested_scope == "." else collect_snapshot(root, exclude_paths=excluded)
    # Only digests are stored: settings may contain local paths.
    runner_config = test_runner_config(root, before)
    observed, _ = observe_baseline(root, checks, checks, before, excluded)
    write_sealed(destination, {
        "schema_version": SCHEMA_VERSION,
        "baseline_id": baseline_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "requested_scope": requested_scope,
        "snapshot": before,
        "checks": checks,
        **observed,
        "test_runner_config": runner_config,
        "limitations": LIMITATIONS,
    })
    return {
        "schema_version": SCHEMA_VERSION,
        "status": "baseline_captured",
        "baseline_id": baseline_id,
        "baseline_path": str(destination),
        "requested_scope": requested_scope,
        "verification_status": "ready" if not observed["issues"] else "unverified",
        "checks": observed["results"],
        "issues": observed["issues"],
        "limitations": list(LIMITATIONS),
    }


def _load_baseline(path: Path) -> dict:
    baseline = read_sealed(path)
    if baseline.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported baseline schema_version")
    for field in [
        "baseline_id",
        "snapshot",
        "checks",
        "verification_inputs",
        "results",
        "environment",
        "issues",
    ]:
        if field not in baseline:
            raise ValueError("Baseline is missing required field: " + field)
    checks = _checks(baseline["checks"])
    if not isinstance(baseline["results"], list) or len(checks) != len(baseline["results"]):
        raise ValueError("Baseline check results do not match its fixed checks")
    if any(
        not isinstance(result, dict) or result.get("name") != check["name"]
        for check, result in zip(checks, baseline["results"])
    ):
        raise ValueError("Baseline check result names do not match its fixed checks")
    return baseline


def verify_repository(
    path: str | Path, baseline_path: str | Path, allow_execution: bool = False
) -> dict:
    """Compare fixed checks and observable contracts; never claim equivalence."""
    _require_execution(allow_execution)
    root = Path(path).resolve()
    baseline_file = Path(baseline_path)
    if not baseline_file.is_absolute():
        baseline_file = root / baseline_file
    baseline_file = baseline_file.resolve()
    baseline = _load_baseline(baseline_file)
    old, checks = baseline["snapshot"], _checks(baseline["checks"])
    excluded = (
        {baseline_file.relative_to(root).as_posix()}
        if baseline_file.is_relative_to(root)
        else set()
    )
    before = collect_snapshot(root, exclude_paths=excluded)
    if before["repository_id"] != old["repository_id"]:
        raise ValueError("Baseline belongs to a different repository")
    environment = _environment(root, checks)
    inputs = baseline["verification_inputs"]
    current_inputs = _refresh_inputs(root, inputs)
    blocked = {
        check["name"] for check in checks if _bound_to_original_root(root, Path(old["root"]), check)
    }
    shadow = shadow_context(root, baseline, [environment])
    shadowed = set(import_shadowing(root, shadow))
    runner_observations = [test_runner_config(root, before, baseline["test_runner_config"])]
    # What the candidate is compared with is no file for its checks to read: outside a job nothing else
    # names the baseline as private. One inside the tree is the tree's own, which a check sees whole.
    from . import confinement
    with confinement.keeping([] if baseline_file.is_relative_to(root) else [baseline_file]), \
            _for_side(as_candidate(checks, baseline["results"]), "candidate") as sided:
        results = _run_checks(root, sided, inputs, blocked)
    shadowed.update(import_shadowing(root, shadow))
    after = collect_snapshot(root, exclude_paths=excluded)
    runner_observations.append(test_runner_config(root, after, baseline["test_runner_config"]))
    # An output that differs with the tree it is printed in (TREE_DEPENDENT) is no oracle for a candidate in
    # another tree. This comparison may be made in the very tree the baseline was captured in (a checkout
    # edited in place): there the original's output is what an unchanged program prints, the baseline's
    # issue says nothing of this comparison, and every output check is compared as it always was.
    elsewhere = root != Path(old["root"])
    issues = [issue for issue in baseline["issues"] if elsewhere or issue.get("code") != TREE_DEPENDENT] + _capture_issues(
        before, after, environment, _environment(root, checks), candidate=True
    )
    if shadowed:
        issues.append(shadowing_issue(shadowed))
    reached = machinery_reach(root, before, baseline)
    if reached:
        issues.append(machinery_issue(reached))
    issues.extend(runner_config_issues(baseline["test_runner_config"], runner_observations))
    issues.extend(launcher_config_issues(checks, old, [before, after]))
    if blocked:
        issues.append(
            _issue(
                "checks_not_run",
                "Checks refer to the original repository's absolute path; use root-relative commands to compare worktrees.",
                sorted(blocked),
            )
        )
    if current_inputs != inputs:
        issues.append(
            _issue(
                "verification_inputs_changed",
                "Frozen verification scripts or explicit input files were modified, added or removed.",
            )
        )
    if _refresh_inputs(root, inputs) != current_inputs:
        issues.append(
            _issue(
                "checks_modified_verification_inputs",
                "Checks changed frozen verification scripts or explicit inputs while running.",
            )
        )
    if not old.get("complete"):
        issues.append(
            _issue("incomplete_baseline", "The original baseline snapshot was incomplete.")
        )
    if environment != baseline["environment"]:
        issues.append(_issue("environment_changed", environment_difference(
            baseline["environment"], environment, baseline.get(VARIABLES), environment_variables(root, checks, environment))))
    scope_violations = _scope_violations(old, after, baseline.get("requested_scope", old["scope"]))
    if scope_violations:
        issues.append(
            _issue(
                "scope_violations",
                "Files outside the requested refactoring scope changed; only additional tests are exempt.",
                scope_violations,
            )
        )
    modified_tests = [
        name
        for name, entry in old["files"].items()
        if entry.get("kind") == "test"
        and before["files"].get(name, {}).get("sha256") != entry.get("sha256")
    ]
    dependency_paths = {
        name
        for snapshot in [old, before]
        for name, entry in snapshot["files"].items()
        if entry.get("kind") == "dependency"
    }
    modified_dependencies = [
        name
        for name in dependency_paths
        if old["files"].get(name, {}).get("sha256") != before["files"].get(name, {}).get("sha256")
    ]
    # A test the candidate adds is its own and may stay. A conftest.py it adds is read by pytest for every
    # original test below it: it can skip or rewrite them, and a check judged by its exit code then passes.
    added_conftests = [
        name
        for name, entry in before["files"].items()
        if entry.get("kind") == "test" and PurePosixPath(name).name == "conftest.py" and name not in old["files"]
    ]
    if modified_tests or added_conftests:
        issues.append(
            _issue(
                "original_tests_changed",
                "Original tests or their inputs were modified or removed, or a conftest.py that pytest reads "
                "for them was added.",
                sorted(modified_tests + added_conftests),
            )
        )
    if modified_dependencies:
        issues.append(
            _issue(
                "dependencies_changed",
                "Dependency inputs were added, modified or removed.",
                sorted(modified_dependencies),
            )
        )
    contract_changes = []
    for filename, symbols in old.get("contracts", {}).items():
        for name, signature in symbols.items():
            if before.get("contracts", {}).get(filename, {}).get(name) != signature:
                contract_changes.append(filename + ":" + name)
    if contract_changes:
        issues.append(
            _issue(
                "public_contracts_changed",
                "Existing public symbols or their signatures changed.",
                sorted(contract_changes),
            )
        )
    comparisons, regressed = [], False
    unstable, flaky = unstable_checks(baseline["results"], baseline["issues"])
    placed = tree_dependent_streams(baseline["results"], baseline["issues"]) if elsewhere else {}
    for check, previous, current in zip(checks, baseline["results"], results):
        comparison = {
            "name": check["name"],
            "compare": check["compare"],
            "baseline": previous,
            "current": current,
        }
        if previous.get("status") != "passed" or previous.get("exit_code") != 0:
            comparison["status"] = "preexisting_failure"
            if not any(issue.get("code") == "preexisting_failure" for issue in issues):
                issues.append(
                    _issue("preexisting_failure", "At least one baseline check did not pass.")
                )
        elif current["status"] == "not_run":
            comparison["status"] = "unverified"
        else:
            status, reason = compare_result(check, previous, current, unstable, flaky, placed,
                                            trees_for(previous, (old["root"], str(root))))
            comparison["status"] = status
            if reason is not None:
                comparison["reason"] = reason
            # A scenario judged by its stable cases names the others, which it left unverified.
            comparison["baseline"], unverified = judged_baseline(check, previous, unstable)
            if unverified:
                comparison["unverified_cases"] = unverified
            regressed = regressed or status == "regressed"
        # The record holds both runs without the lists of the modules they loaded (as_compared).
        comparison.update(baseline=as_compared(comparison["baseline"]), current=as_compared(comparison["current"]))
        comparisons.append(comparison)
    issues.extend(unverified_comparison_issues(comparisons))
    metrics = {
        name: {
            "before": value,
            "after": before.get("metrics", {}).get(name),
            "delta": before.get("metrics", {}).get(name, value) - value,
        }
        for name, value in old.get("metrics", {}).items()
        if isinstance(value, (int, float))
        and isinstance(before.get("metrics", {}).get(name), (int, float))
    }
    # A changed oracle/environment makes even observed failures inconclusive.
    # Preserve those observations per check rather than asserting a regression.
    status = "unverified" if issues else ("regressed" if regressed else "checks_passed")
    return {
        "schema_version": SCHEMA_VERSION,
        "baseline_id": baseline["baseline_id"],
        "baseline_path": str(baseline_file.resolve()),
        "requested_scope": baseline.get("requested_scope", old["scope"]),
        "status": status,
        "checks": comparisons,
        "issues": issues,
        "scope_violations": scope_violations,
        "changes": {
            "files": _changed_files(old, before),
            "absent": _absent_files(old, before),
            "held": _held_changes(old, before),
            "metrics": metrics,
            "public_contracts": contract_changes,
        },
        "limitations": list(LIMITATIONS),
    }
