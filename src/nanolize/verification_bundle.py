# Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Portable frozen verification, with an independently pinned bundle digest.

The bundle contains metadata, input hashes and output fingerprints, not a source
checkout, captured output or environment values. Executing it still requires
explicit authorization. Its digest is a trust anchor, not a digital signature.
"""
from __future__ import annotations

from .rewrite_policy import size_target_allows_delivery

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from . import __version__
from . import capability_verification as scoped
from . import performance_commands
from . import verification as core
from .capabilities import CHECK_DIRECTORIES, replan
from .knowledge import _PART, _QUOTES, _START, local_location
from .records import digest
from .repository import collect_snapshot

VERIFIER_REVISION = "nanolize-frozen-capability-v1"
# What a bundle states instead when it names a test case by a digest of its id (_portable_case). A verifier
# that does not know such identifiers finds no case of its run under them and would report a correct candidate
# as regressed; it accepts only the revision above, so it refuses such a bundle. Every other bundle states
# the revision above and is the same file as before.
CASE_DIGEST_REVISION = "nanolize-frozen-capability-v2"
_REVISIONS = (VERIFIER_REVISION, CASE_DIGEST_REVISION)  # what verify_verification_bundle reads
SCHEMA_VERSION = 1
_SHA = re.compile(r"[a-f0-9]{64}")
# A device file every POSIX host has, by its whole name. It names nothing of this host, and a command that
# names it runs the same wherever a bundle is verified: `pytest -c /dev/null` is how a project runs its
# benchmark without a pytest configuration (bidict; the bundle was refused for it). Nothing else under /dev
# is one: /dev/shm/job holds this host's files, /dev/sda1 is a disk of it, /dev/null.bak is a file.
#
# The name ends where the text ends, or before white space or a quote, with a closing ) or ] and the . , ; or
# : of a sentence in between at most. Those are the places after which the scan reads on, so what follows a
# device is scanned like any other text: after any other character (/dev/null:/home/alice/x, /dev/null>/x,
# a zero-width one) the name is no device, and the whole is a path. ``quotes``: the quotes a path may start
# after in the scan that uses the pattern.
def _device(quotes):
    return r"/dev/(?:null|zero|stdin|stdout|stderr)(?=[)\]]*(?:\Z|[\s" + quotes + r"]|[.,;:](?:\s|\Z)))"


# Anything shaped like an absolute path, except such a device file: at the beginning or after white space, a
# quote (a typographic one counts as an ASCII one does, knowledge._QUOTES), = or an opening parenthesis.
_ABSOLUTE = re.compile(r"(?:^|[\s'\"=(" + _QUOTES + r"])(?:(?!" + _device("'\"" + _QUOTES) + r")/[A-Za-z]|[A-Za-z]:[\\/])")
# Fields in which people describe the product. There a path of one segment ('/app', /sendMessage), the route
# of an HTTP request line and a URL are product values; _PROSE_PATH is what is still a path there: an absolute
# one of two or more segments wherever it can start (knowledge._START: also after a flag or as a file URL)
# that is no such device file, and any drive.
_PROSE = {"goal", "label", "description", "interface", "statement", "details", "overview", "detail", "reason"}
_PROSE_PATH = re.compile(_START + "(?!" + _device("'\"`" + _QUOTES) + ")/" + _PART + "+/+" + _PART
                         + r"|(?<![A-Za-z0-9_])[A-Za-z]:[\\/]")
_ROOTS = ("{prefix}", "{base_prefix}")  # of the interpreter the checks run with, where a runtime root is under one
WITHHELD = "withheld"  # what a bundle states for what it does not state (_portable_policy, _portable_check)
_CASE = "case-sha256:"  # starts the identifier a bundle states for a test case whose own it cannot state (_portable_case)


def _file_digest(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def _relative(value):
    if not isinstance(value, str) or not value or "\\" in value or "\x00" in value:
        raise ValueError("Bundle paths must be nonempty POSIX repository-relative paths")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or re.match(r"^[A-Za-z]:", value):
        raise ValueError("Bundle paths must remain repository-relative")
    return value


def _python_name(value):
    return bool(re.fullmatch(r"(?:python(?:\d+(?:\.\d+)*)?|pypy\d*)(?:\.exe)?",
                             Path(value).name, re.IGNORECASE))


def _private_commitment(value, root, replacements=None):
    replacements = {str(root): "{repo}", **(replacements or {})}
    if isinstance(value, str):
        for original, token in sorted(replacements.items(), key=lambda pair: -len(pair[0])):
            if original:
                value = value.replace(original, token)
        if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:[\\/]", value):
            return "path-sha256:" + digest(value)
        return value
    if isinstance(value, list):
        return [_private_commitment(item, root, replacements) for item in value]
    if isinstance(value, dict):
        return {key: _private_commitment(item, root, replacements) for key, item in value.items()}
    return value


def _environment_projection(environment, root):
    """Commit all check-runtime facts without exporting local paths or env values.

    Interpreter placement is replaced by its executable bytes; prefix-relative
    metadata keeps distributions, import paths and startup-hook commitments.
    Other external paths remain conservative opaque commitments.

    No value, but digests of single values: beside this projection a bundle carries the
    baseline's record per variable (verification.VARIABLES, export_verification_bundle), one
    digest for each of runtime_guard.FIXED_NAMES that has a value in a check environment. A
    verification compares them to name the variable that differs and verifies none of them,
    so unlike a check's own env values (_portable_check) they are digests that nothing
    checks: whoever reads the bundle can recover the short ones by trying (the user-site
    flag, thread counts, the GPUs' numbers), confirm a guessed directory list, and see which
    of the ten names have a value.
    """
    executables = {}
    for name, metadata in environment.get("executables", {}).items():
        key = "{python}" if _python_name(name) else name
        path = metadata.get("path")
        if metadata.get("built") is True:
            # A program the original's own preparation built in a job's tree (verification.built_programs): the
            # job's record names it by its place there. Nothing rebuilds the tree a bundle is verified in, so a
            # bundle commits to the bytes of the original's build, as it does for every program a check starts:
            # a tree that holds another file there is unverified, as it always was.
            path = Path(root) / path if isinstance(path, str) and path and not os.path.isabs(path) else None
            if path is None or not path.is_file():
                raise ValueError("Frozen check executable is unavailable for portable commitment")
            executables[key] = {"sha256": _file_digest(path), "size": path.stat().st_size}
            continue
        if path and not Path(path).is_file():
            raise ValueError("Frozen check executable is unavailable for portable commitment")
        if path and Path(path).is_file():
            stat = Path(path).stat()
            if any(metadata.get(field) != getattr(stat, attribute)
                   for field, attribute in (("size", "st_size"), ("mtime_ns", "st_mtime_ns"))):
                raise ValueError("Frozen check executable changed before portable export")
        executables[key] = ({"sha256": _file_digest(path), "size": Path(path).stat().st_size}
                            if path and Path(path).is_file() else {"unavailable": True})
    runtimes = {}
    for name, metadata in environment.get("python_runtimes", {}).items():
        replacements = {str(metadata.get("executable", "")): "{python}",
                        str(metadata.get("prefix", "")): "{prefix}",
                        str(metadata.get("base_prefix", "")): "{base_prefix}"}
        runtimes[name] = {
            "status": metadata.get("status", "unavailable"),
            "sha256": digest(_private_commitment(metadata, root, replacements)),
        }
    return {
        "python": {key: environment.get("python", {}).get(key)
                   for key in ("implementation", "version")},
        "platform": copy.deepcopy(environment.get("platform", {})),
        "executables": executables,
        "check_environments": copy.deepcopy(environment.get("check_environments", {})),
        "python_runtimes": runtimes,
    }


def _local(value, root, prose=False):
    """Whether a string would publish a location: anything shaped like an absolute path; in
    ``prose`` (what describes the product) a path that is no product value (_PROSE_PATH), or what
    knowledge refuses of an author's text (this run's directories wherever they stand, a share, a
    named user's home). A bundle leaves this host, so it is held to more than an author's text:
    /project/alice/notes, /usr/bin/env and /tmp/out are refused here. A device file every host
    has (_device: /dev/null, /dev/zero, /dev/stdin, /dev/stdout, /dev/stderr) is no location of
    this one, in a command or in prose."""
    if str(root) in value:
        return True
    if not prose:
        return bool(_ABSOLUTE.search(value))
    return bool(_PROSE_PATH.search(value) or local_location(value, [root], temporary=True))


def _unportable(value, root, where="", prose=False):
    """The fields of ``value`` that would publish a location, each by its name (``where``), in the
    order they are read. Descriptions of the product (_PROSE) may hold a route or a URL and no
    path (_local), everything else nothing shaped like an absolute path."""
    if isinstance(value, str):
        if _local(value, root, prose):
            yield where
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _unportable(item, root, f"{where}[{index}]", prose)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _unportable(key, root, where + " key")
            yield from _unportable(item, root, where + "." + str(key) if where else str(key), prose or key in _PROSE)


def _safe_metadata(value, root, where="", prose=False):
    """Fail closed rather than publish opaque paths embedded in code or labels.

    The error names the first field that would (_unportable), never its value.
    """
    for field in _unportable(value, root, where, prose):
        raise ValueError("Portable metadata contains an absolute path (" + field
                         + "); use relative check inputs")


def _case_identifier(case, named):
    """The identifier of the test case ``case`` that is made of its digest; ``named``: behind the
    test's own name, the part of the id before its parameters."""
    opaque = _CASE + digest(case)
    name, parameters, _ = case.partition("[")
    return name + "[" + opaque + "]" if named and parameters and name else opaque


_ID_PATH = re.compile(r"""/[^\s"'`()\[\]{},;:=<>|*?""" + _QUOTES + "]+")  # what an absolute path in a case id can be


def _names_checkout(case, root):
    """Whether a test case's id names the repository at ``root`` in any spelling: the root as the
    plan states it or as it resolves, or an absolute path of the id that leads into it, as one
    through a symbolic link to the checkout does."""
    resolved = os.path.realpath(root)
    if str(root) in case or resolved in case:
        return True
    for path in _ID_PATH.findall(case):
        try:
            if Path(os.path.realpath(path)).is_relative_to(resolved):
                return True
        except (OSError, ValueError):  # no path a file system reads: a NUL in it, a name too long
            pass
    return False


def _portable_case(case, root):
    """A test case's identifier as a bundle states it: the runner's own, or one made of its digest.

    A case id holds the test's parameters as the runner wrote them, and a parameter is a value the
    product handles as often as a location: a marker parser is tested with a string that holds
    'C:\\'. An id that is only shaped like an absolute path is therefore no reason to export
    nothing. It is stated as a digest of the id, behind the test's own name when that part is
    shaped like no path (``tests.test_markers::test_quoted[case-sha256:...]``), and where the
    bundle is verified the same identifier is made from the ids of that run (_local_cases), so
    the case is still compared with itself. An id that names the repository, in whatever spelling
    of its root (_names_checkout), names this host for certain: it stays as it is, and the export
    is refused for it as before.

    A parameter that is a location of this host after all (a test parametrized by a temporary
    directory) is no longer refused where it was (after a space, a quote, = or an opening
    parenthesis). Its digest says nothing a reader can use, but the same test has another id on
    another host, so there the case counts as not executed, as it does when such an id is stated
    as written (after any other character it always was).
    """
    if not _local(case, root) or _names_checkout(case, root):
        return case
    return _case_identifier(case, named=not _local(case.partition("[")[0], root))


def _portable_cases(baseline, root):
    """State every test case of ``baseline`` by _portable_case, wherever a case is named: the cases
    of a check's result, the cases a knockout broke and the cases of the leaf assignment. The
    frozen baseline of this host keeps the runner's own identifiers. Returns how many cases are
    stated by a digest: with one, the bundle states CASE_DIGEST_REVISION."""
    digests = 0

    def stated(case):
        nonlocal digests
        portable = _portable_case(case, root)
        digests += portable != case
        return portable

    def keyed(cases):
        named = {stated(case): value for case, value in cases.items()}
        if len(named) != len(cases):  # an id that is spelled like another's identifier: never one case
            raise ValueError("Portable case identifiers are not distinct")
        return named

    for result in baseline["results"]:
        if isinstance(result.get("case_status"), dict):
            result["case_status"] = keyed(result["case_status"])
        if isinstance(result.get("docstring_examples"), dict):  # named by the cases above, so stated as they are
            result["docstring_examples"] = keyed(result["docstring_examples"])
    validity = baseline.get("validity", {})
    for pairs in validity.get("matrix", {}).values():
        for pair in pairs.values():
            if isinstance(pair.get("failed_cases"), list):
                pair["failed_cases"] = [stated(case) for case in pair["failed_cases"]]
    for assigned in validity.get("assignment", {}).values():
        if isinstance(assigned.get("cases"), dict):
            assigned["cases"] = keyed(assigned["cases"])
    return digests


def _local_cases(previous, current):
    """``previous``, a bundle's result of a check, with its cases named as this run names them.

    A case the bundle states by a digest (_portable_case) is the case of ``current`` (this run's
    result of the same check) whose id has that digest: the comparison then finds each case under
    one name on both sides, and a report names it as its reader's run does. Both forms of the
    identifier are looked up for every case of this run, whatever this host would refuse in an
    id. An identifier that no case of this run has stays as it is stated: that case did not run
    here.
    """
    stated, cases = previous.get("case_status"), current.get("case_status")
    if not isinstance(stated, dict) or not isinstance(cases, dict) or not any(_CASE in case for case in stated):
        return previous
    here = {_case_identifier(case, named): case for case in cases for named in (False, True)}
    local = {here.get(case, case): status for case, status in stated.items()}
    return {**previous, "case_status": local} if len(local) == len(stated) else previous


def _portable_root(value, root, runtime, check):
    """A runtime root as a bundle states it: repository-relative, or below the {prefix} or
    {base_prefix} of the check's interpreter (asked of the interpreter again where the bundle is
    verified); the most specific of them when one is inside another."""
    if not Path(value).is_absolute():
        if value.startswith("{"):  # it would be read as {prefix} or {base_prefix} where the bundle is verified
            raise ValueError("Portable checks cannot name a runtime root that starts like a placeholder: " + check)
        return _relative(value)
    path = Path(os.path.realpath(value))
    bases = [(Path(os.path.realpath(base)), token) for base, token in (
        (root, "."), (runtime.get("prefix"), _ROOTS[0]), (runtime.get("base_prefix"), _ROOTS[1])) if base]
    inside = sorted((item for item in bases if path.is_relative_to(item[0])), key=lambda item: -len(item[0].parts))
    if not inside:
        raise ValueError("Portable checks need runtime roots in the repository or the check environment: " + check)
    rest = path.relative_to(inside[0][0]).as_posix()
    return rest if inside[0][1] == "." else inside[0][1] + ("" if rest == "." else "/" + rest)


def _portable_policy(policy, root, withheld):
    """The validity policy as a bundle states it; the verifier reads only its exemptions and strictness.

    The template's interpreter is stated as a check's own is ({python}). Nothing else of the
    policy's command lines (the template's arguments, environment and the model runner) is run
    or compared where the bundle is verified, so what could name this host is not stated at all:
    an environment value, a command part that holds a path separator or starts a home (-I/x,
    a:/x, ../x, ~u/x; the repository's own root is stated as {repo}), an input that is no
    repository-relative path, and an exemption's reason that holds a path. Each is the word
    WITHHELD, never a digest (a digest of a path is guessed, and nothing verifies it), and
    ``withheld`` lists the fields.
    """
    policy = copy.deepcopy(policy)

    def stated(value, where, local):
        value = value.replace(str(root), "{repo}")
        if not local(value):
            return value
        withheld.append("validity.policy." + where)
        return WITHHELD

    def part(value, where):
        return stated(value, where, lambda text: bool(re.search(r"[/\\]|^~", text)) or _local(text, root))

    def relative(value):
        try:
            return _relative(value) != value
        except ValueError:
            return True

    template = policy.get("test_template")
    if template:
        argv = template["argv"]
        template["argv"] = ["{python}" if _python_name(argv[0]) else part(argv[0], "test_template.argv[0]"),
                            *(part(item, f"test_template.argv[{index}]") for index, item in enumerate(argv[1:], 1))]
        for name in template.get("env", {}):
            withheld.append("validity.policy.test_template.env." + name)
            template["env"][name] = WITHHELD
        if "inputs" in template:
            template["inputs"] = [stated(item, f"test_template.inputs[{index}]", relative)
                                  for index, item in enumerate(template["inputs"])]
    if policy.get("runner_argv"):
        policy["runner_argv"] = [part(item, f"runner_argv[{index}]") for index, item in enumerate(policy["runner_argv"])]
    for index, item in enumerate(policy.get("coverage_exemptions", [])):
        item["reason"] = stated(item["reason"], f"coverage_exemptions[{index}].reason",
                                lambda text: _local(text, root, prose=True))
    return policy


def _portable_check(check, root, runtime, required_environment, withheld=None):
    """One check entry without this host, changed in place: {python} for its interpreter, its
    environment values taken out and committed by their digests (into ``required_environment``,
    under the check's name), and its runtime roots from the repository or the check environment
    (``runtime``: the observation of its interpreter).

    With ``withheld`` (a list and the name of the entry's place in the bundle) the entry is one
    that nothing runs where a bundle is verified, so nothing there would verify a commitment and
    a digest of a short value or of a path is found by guessing: each of its environment values
    is the word WITHHELD, never a digest, and the list names the fields (as _portable_policy)."""
    argv = check["argv"]
    if _python_name(argv[0]):
        argv[0] = "{python}"
    elif Path(argv[0]).is_absolute():
        raise ValueError("Portable checks need a PATH executable or repository-relative command")
    for value in check.get("inputs", []):
        _relative(value)
    if check.get("env") and withheld is not None:
        fields, where = withheld
        fields.extend(where + ".env." + name for name in check["env"])
        check["env"] = dict.fromkeys(check["env"], WITHHELD)
    elif check.get("env"):
        required_environment[check["name"]] = {
            name: digest(value.replace(str(root), "{repo}"))
            for name, value in check.pop("env").items()
        }
    if "runtime" in check:
        check["runtime"]["allowed_roots"] = [
            _portable_root(value, root, runtime, check["name"])
            for value in check["runtime"]["allowed_roots"]]


def _portable_manifest(plan, root, runtimes=None, withheld=None):
    """The manifest without this host: {python} for the one interpreter, commitments for check
    environments and runtime roots from the repository or the check environment (``runtimes``: the
    baseline's observation of each Python check's interpreter). Its text is refused where it names
    this host (_safe_metadata): the graph's own records are compared with the graph when the plan
    is recomputed, and an owner can reword them.

    A check that left acceptance at a conversion is kept in the manifest with its owner's entry
    (``original_checks[*].check``), so it names this host as a check of acceptance does and is
    stated the same way (_portable_check), but for its environment: where a bundle is verified
    nothing runs it and none of its values is asked for, so they are withheld and not committed
    (``withheld`` lists them too). Its interpreter counts for the one-interpreter rule where it
    is named by an absolute path; any other name (``python``, ``venv/bin/python``) names no
    interpreter of this host for certain and is stated as {python} without counting. It was
    not run for the baseline either, so nothing observed its interpreter: its runtime roots are
    read against the observation of a check of acceptance that is run by the same program.

    A command claim (``performance_commands[*]``, performance_commands: the project's own
    benchmark command, which a job with performance acceptance on runs on both sides) is a command
    of the manifest too, and nothing runs it where a bundle is verified. Its interpreter and its
    environment are stated as those of a check that left acceptance are: {python} for the
    interpreter, which counts for the one-interpreter rule where it is named by an absolute path
    (the test environment's own, as a host writes it), and each environment value withheld
    (``withheld`` lists them). Everything else of the claim is read like any other text of the
    manifest: a weights directory written into its command is refused as a path in a check's is.
    (Before, the interpreter of a command claim was the one field of a manifest's commands that
    was stated as written, so a job with such a claim never exported its bundle.)

    The directories the manifest declares for its checks outside the repository
    (``asset_directories``, ``cache_directories``: capabilities.CHECK_DIRECTORIES) are absolute
    paths by their own rule, and they name places of the machine the job ran on: weights, data
    and caches that a verifier has, if at all, somewhere else. They are withheld: the manifest a
    bundle states has neither list (a manifest takes such a list only of directories, so no word
    can stand in one), ``withheld`` names each entry, and the checks of the bundle and of its
    verification carry none. (Before, a manifest that declared one never exported its bundle.)
    The same holds for ``dependency_directories``, the directories an install left that the checks
    were lent (dependencies): the bundle names neither where such a directory lies nor which
    install it was, so a verification at another place runs its checks without one, and a check
    that needs the install fails there unless the tree it runs in has its own.
    """
    manifest, required_environment = _stated_manifest(plan, root, runtimes, withheld)
    _safe_metadata(manifest, root, "plan.manifest")
    return manifest, required_environment


def _stated_manifest(plan, root, runtimes=None, withheld=None):
    """The manifest as _portable_manifest states it, before its text is read for what names this
    host: (manifest, the commitments for check environments)."""
    manifest = copy.deepcopy(plan["manifest"])
    required_environment, withheld = {}, [] if withheld is None else withheld
    left = [entry["check"] for entry in manifest.get("original_checks", [])]
    commands = performance_commands.declared(manifest)
    interpreters = {check["argv"][0] for check in manifest["checks"] if _python_name(check["argv"][0])} | {
        check["argv"][0] for check in [*left, *commands]
        if _python_name(check["argv"][0]) and Path(check["argv"][0]).is_absolute()}
    if len(interpreters) > 1:
        raise ValueError("Portable bundles require one explicitly selected Python interpreter")
    observed = {}  # {program: the observation of the interpreter a check of acceptance ran it with}
    for check in manifest["checks"]:
        runtime = (runtimes or {}).get(check["name"], {})
        if runtime:
            observed.setdefault(check["argv"][0], runtime)
        _portable_check(check, root, runtime, required_environment)
    for index, check in enumerate(left):
        _portable_check(check, root, observed.get(check["argv"][0], {}), required_environment,
                        (withheld, f"plan.manifest.original_checks[{index}].check"))
    for index, command in enumerate(commands):
        _portable_check(command, root, {}, required_environment, (withheld, f"plan.manifest.performance_commands[{index}]"))
        # The steps of its build are commands of the manifest like the claim's own: a program by its name or by a
        # path of the repository, and each value of a step's environment withheld. A placeholder for a value of
        # the environment ({env:NAME}) is stated as written: the value it stands for is one of those.
        for number, step in enumerate(command["build"] if isinstance(command.get("build"), list) else ()):
            _portable_check(step, root, {}, required_environment,
                            (withheld, f"plan.manifest.performance_commands[{index}].build[{number}]"))
    # Places of the machine the job ran on: not stated, and listed. So are the directories an install left
    # that the job's checks were lent (dependencies.FIELD): each names a directory of a test environment on
    # this machine, and a manifest that declared one never exported its bundle.
    from . import dependencies
    for field in (*CHECK_DIRECTORIES, dependencies.FIELD):
        withheld.extend(f"plan.manifest.{field}[{index}]" for index in range(len(manifest.pop(field, ()))))
    return manifest, required_environment


def _snapshot_projection(snapshot, plan):
    """What a bundle states of the original's snapshot, but for its warnings (stated by their digests)
    and its root."""
    stated = {key: copy.deepcopy(snapshot[key]) for key in ("files", "contracts", "complete", "git_head", "scope")}
    # Only the signatures a verification compares (capability_verification._contract_changes: the plan's
    # production files). A test file's are its decorators and defaults as written, values the product
    # handles among them (parametrize('C:\\Users', ...)): its content is frozen by its hash already.
    stated["analysis"] = {name: {"contracts": copy.deepcopy(facts["contracts"])}
                          for name, facts in snapshot.get("analysis", {}).items()
                          if "contracts" in facts and name in plan["inventory"]}
    return stated


EXPORT_FIELDS = 12  # the fields a review's receipt names of those the export would refuse


def export_refusals(path, plan, snapshot=None):
    """What is known, before any baseline of ``plan`` exists, to refuse the export of the
    verification bundle a job of it makes when it seals its contract (export_verification_bundle),
    as sentences that name each field and never its value; none where nothing is known to.

    The export refuses what it would publish of this host, and of two things it reads that is
    settled before a job starts: the manifest (as _portable_manifest states and reads it) and the
    signatures of the plan's production files in the original's snapshot (``snapshot``: one of the
    tree at ``path``, taken here where the caller has none), where a decorator or a default that
    holds an HTTP route reads like an absolute path. The same rules are asked, and nothing is
    accepted here that the export refuses or the other way round. A review asks this when it
    starts (execution_server.start_execution_review) and says the sentences in its receipt: a
    bundle that cannot be exported is no failure of the job, whose comparison with the original
    stays the evidence, but until now its owner learned of it only after the seal.

    What only a baseline shows is not judged: a check's runtime roots, which are read against the
    interpreter the baseline observed (they are left out of the manifest that is read here), the
    results, the test cases' ids and the environment."""
    root = Path(plan["root"])
    trial = copy.deepcopy(plan)
    for check in [*trial["manifest"]["checks"],
                  *(entry["check"] for entry in trial["manifest"].get("original_checks", []))]:
        check.pop("runtime", None)
    start = "A job of this review will not export its verification bundle: "
    try:
        manifest = _stated_manifest(trial, root)[0]
    except ValueError as error:
        return [start + str(error) + "."]
    if snapshot is None:
        from .repository import collect_snapshot
        snapshot = collect_snapshot(path)
    fields = [*_unportable(manifest, root, "plan.manifest"),
              *_unportable({"snapshot": _snapshot_projection(snapshot, plan)}, root, "baseline")]
    if not fields:
        return []
    return [start + "its portable metadata would hold " + ("an absolute path, or a value shaped like one, in "
            "%d field" % len(fields) if len(fields) == 1 else "absolute paths, or values shaped like them, in %d fields"
            % len(fields)) + " (" + "; ".join(fields[:EXPORT_FIELDS])
            + ("; and %d more" % (len(fields) - EXPORT_FIELDS) if len(fields) > EXPORT_FIELDS else "")
            + "). Outside the fields that describe the product a bundle states nothing that could be a location "
            "of this machine, and an HTTP route written in a decorator or a default reads as one. The job runs "
            "all the same, and its comparison with the original stays the evidence."]


def _result_fingerprints(results):
    keys = ("name", "status", "exit_code", "stdout_sha256", "stderr_sha256", "reason", "hash_seed", "case_status",
            "tests_ran",  # how many tests a runner without a case report ran: fewer on a candidate is a regression
            # The digests of the examples the original's doctest cases ran (docstring_examples.pinned): without
            # them a candidate that rewrote the examples passes under the original's case name.
            "docstring_examples",
            "duration_seconds")  # the repair policy's beyond-timeout and slow-check rules read it
    # Of a compiled check's build (verification.build_outcome) only how it ended: a result whose build gave no
    # program timed no run, which a candidate's limit must not be taken from. The compiler's places are captured
    # output and stay with the job.
    return [{**{key: item[key] for key in keys if key in item},
             **({core.BUILD: {"status": item[core.BUILD].get("status")}}
                if isinstance(item.get(core.BUILD), dict) else {})} for item in results]


def _issues(issues):
    return [{"code": item["code"], "detail": "Frozen baseline issue: " + item["code"],
             # ``streams``: which streams of each check an issue is about (tree_dependent_output), names only.
             **{key: copy.deepcopy(item[key]) for key in ("checks", "check", "capabilities", "paths", "streams")
                if key in item}}
            for item in issues]


def _this_version(plan, baseline):
    """Refuse a plan and baseline that an earlier version froze (knowledge.earlier_version: test
    facts in the plan's knowledge, or a leaf test policy with the switch for writing them), with
    the message that says so, before anything of it is recomputed, exported or run: this version
    has no rule for such a record."""
    from .knowledge import earlier_version

    validity = baseline.get("validity") if isinstance(baseline, dict) else None
    message = earlier_version(plan, policy=validity.get("policy") if isinstance(validity, dict) else None)
    if message:
        raise ValueError(message)


def export_verification_bundle(path, baseline_path, output):
    """Export an existing frozen capability baseline without executing checks."""
    root = Path(path).expanduser().resolve(strict=True)
    wrapper_path = Path(baseline_path)
    wrapper_path = wrapper_path if wrapper_path.is_absolute() else root / wrapper_path
    wrapper, _, original = scoped.load_frozen_baseline(wrapper_path)
    plan, reference = wrapper["plan"], wrapper["original_baseline"]
    _this_version(plan, original)
    withheld = []  # the fields the bundle does not state: of the validity policy and of the checks left out
    manifest, required_environment = _portable_manifest(
        plan, Path(plan["root"]), original["environment"].get("python_runtimes"), withheld)
    planning = copy.deepcopy(plan)
    planning["warnings"] = ["Frozen inventory warning sha256: " + digest(item)
                            for item in plan.get("warnings", [])]

    def stated(finding):
        # A finding travels as data (its code, the file's path and kind): what a selection is decided by.
        # Its words, like a warning's, can be Git's own or name a directory of this machine.
        return {**finding, "message": "Frozen inventory warning sha256: " + digest(finding["message"])}

    if plan.get("findings"):
        planning["findings"] = [stated(finding) for finding in plan["findings"]]
    # Without the original's import table (the plan's file_imports): it says how a job cuts its scopes, a
    # verification reads nothing of it, and a bundle states of the original only what a verification needs.
    portable_plan = replan(planning, root=".", manifest=manifest, file_imports=None, scopes=None)
    snapshot = _snapshot_projection(original["snapshot"], plan)
    snapshot.update(root=".", repository_id="portable", warnings=planning["warnings"])
    if "findings" in original["snapshot"]:
        snapshot["findings"] = [stated(finding) for finding in original["snapshot"]["findings"]]
    # A program the original's own preparation built in a job's tree (its entry says ``built`` beside the
    # digest): a bundle states it as every input, by its bytes, and without that word, which is a job's about
    # its own trees. The tree must still hold the build the baseline recorded.
    built = {name: {path: entry for path, entry in paths.items() if core.is_built(entry)}
             for name, paths in original["verification_inputs"].items()}
    if core._refresh_inputs(Path(plan["root"]), built) != built:
        raise ValueError("Frozen check executable changed before portable export")
    portable = {
        "schema_version": 1, "baseline_id": original["baseline_id"],
        "snapshot": snapshot, "checks": scoped._all_checks(portable_plan),
        "verification_inputs": {name: {path: {key: value for key, value in entry.items() if key != "built"}
                                       for path, entry in paths.items()}
                                for name, paths in copy.deepcopy(original["verification_inputs"]).items()},
        "results": _result_fingerprints(original["results"]),
        "environment": _environment_projection(original["environment"], Path(plan["root"])),
        "issues": _issues(original["issues"]), "limitations": list(scoped.LIMITATIONS),
        "requested_scope": ".", "scope_evidence": copy.deepcopy(original["scope_evidence"]),
        "code_size": copy.deepcopy(original["code_size"]),
        **({"validity": copy.deepcopy(original["validity"])} if "validity" in original else {}),
        **_machinery(original),
        # The record per variable (verification.environment_variables): digests of the values of names that are the
        # same for every check, by which a verification elsewhere says which variable differs (what a reader of
        # the bundle can learn from them: _environment_projection). Absent from a baseline captured before it
        # was kept, and then from its bundle.
        **({core.VARIABLES: copy.deepcopy(original[core.VARIABLES])} if isinstance(original.get(core.VARIABLES), dict) else {}),
    }
    portable["scope_evidence"]["issues"] = _issues(portable["scope_evidence"]["issues"])
    for issue in portable.get("validity", {}).get("issues", []):
        issue.pop("evidence", None)  # a line a check printed (leaf_test_validity.assess): captured output
    if "validity" in portable:
        portable["validity"]["policy"] = _portable_policy(portable["validity"]["policy"], Path(plan["root"]), withheld)
    for paths in portable["verification_inputs"].values():
        for name in paths:
            _relative(name)
    for check, result in zip(portable["checks"], portable["results"]):
        if check["compare"] == "output" and result["status"] == "passed" and any(
            not isinstance(result.get(stream + "_sha256"), str)
            or not _SHA.fullmatch(result[stream + "_sha256"]) for stream in ("stdout", "stderr")
        ):
            raise ValueError("Output comparison requires frozen stdout and stderr fingerprints")
    # A case id that only looks like a path is stated by its digest; one that names this checkout is refused below.
    # (The scan below refuses it for its shape: _portable_case leaves alone only what the scan refuses.)
    revision = CASE_DIGEST_REVISION if _portable_cases(portable, Path(plan["root"])) else VERIFIER_REVISION
    # Scope records contain relative source locations, never captured program output.
    _safe_metadata(portable, Path(plan["root"]), "baseline")
    payload = {
        "schema_version": SCHEMA_VERSION, "operation": "verification_bundle",
        "verifier_revision": revision, "producer_version": __version__,
        "original_baseline_sha256": reference["sha256"],
        "original_plan_sha256": wrapper["plan_sha256"],
        "source_operation_contract_digest": wrapper.get("operation_contract_digest"),
        "plan": portable_plan, "baseline": portable,
        "required_environment": required_environment,
        "limitations": ["Pin bundle_sha256 independently in CI; this is not a signed attestation.",
                        "Environment differences remain unverified, not silently accepted.",
                        "Only declared checks are covered; passing is not full semantic equivalence."],
    }
    payload = core.seal(payload)
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2,
                         allow_nan=False).encode("utf-8")
    if len(encoded) + 1 > core.MAX_BASELINE_BYTES:
        raise ValueError("Verification bundle exceeds the 32 MiB portable record limit")
    destination = Path(output).expanduser().absolute()
    if destination.suffix.lower() != ".json":
        raise ValueError("Verification bundle output must have a .json extension")
    core._write_json(destination, payload)
    pinned = payload["integrity"]["digest"]  # not "digest": that would shadow records.digest above
    return {"operation": "verification_bundle_export", "status": "exported",
            "bundle_path": str(destination), "bundle_sha256": pinned,
            "baseline_id": original["baseline_id"], "verifier_revision": revision,
            # what the bundle does not state: parts of the validity policy (_portable_policy), the
            # environment of the checks that left acceptance and of the command claims (_portable_check)
            # and the directories the manifest declares for its checks (_portable_manifest)
            "withheld": sorted(withheld),
            "ci_argv": ["python", "-m", "nanolize.verification_bundle", "verify", ".",
                        destination.name, "--sha256", pinned, "--allow-execution"]}


def _machinery(original):
    """What the original's own production files reach for of the machinery that judges them, as its baseline
    observed it (verification.machinery_reach): kinds and words of closed lists, which hold no path. A bundle
    that did not state them held a candidate to an original that reaches for nothing, so a tree that reaches
    exactly as far as its original (a plugin of the test runner; a project that sets a launcher for its
    compilers) was a defect when it was verified from the bundle."""
    return {key: [word for word in original[key] if isinstance(word, str)]
            for key in ("test_machinery", core.COMPILED_MACHINERY) if isinstance(original.get(key), list)}


def _prefixes(interpreter):
    """{placeholder: directory} of ``interpreter``'s environment, asked of it (a venv's prefix is its own)."""
    try:
        asked = subprocess.run([interpreter, "-I", "-c", "import sys; print(sys.prefix); print(sys.base_prefix)"],
                               capture_output=True, text=True, timeout=60, check=True).stdout.splitlines()
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("The interpreter did not state its environment for the bundle's runtime roots") from error
    if len(asked) != 2 or not all(asked):
        raise ValueError("The interpreter did not state its environment for the bundle's runtime roots")
    return {token: os.path.realpath(directory) for token, directory in zip(_ROOTS, asked)}


def _environment_root(value, prefixes):
    """A bundle's runtime root where it is verified: one below {prefix} or {base_prefix} is below
    that directory of this interpreter (``prefixes``) and nowhere else; any other stays as stated."""
    for token in _ROOTS:
        if value.startswith(token):
            rest = value[len(token):]
            if rest and (not rest.startswith("/") or ".." in Path(rest).parts):
                raise ValueError("Bundle runtime roots must stay inside the check environment")
            return prefixes[token] + rest
    return value


def _claims_interpreter(manifest, interpreter):
    """Put ``interpreter`` where a command claim of ``manifest`` (a bundle's), or a step of its
    build, is stated to start with ``{python}``: the plan that is recomputed where a bundle is
    verified names this interpreter in them, as in its checks."""
    for command in manifest.get("performance_commands", []):
        for stated in (command, *(command["build"] if isinstance(command.get("build"), list) else ())):
            if stated["argv"][0] == "{python}":
                stated["argv"][0] = interpreter


def verify_verification_bundle(path, bundle_path, expected_sha256, allow_execution=False,
                               python_executable=None, output=None, environment=None):
    """Re-run the same frozen comparison at a new location, never replay a report."""
    core._require_execution(allow_execution)
    if not isinstance(expected_sha256, str) or not _SHA.fullmatch(expected_sha256):
        raise ValueError("An independently pinned expected_sha256 is required")
    if environment is not None and (not isinstance(environment, dict)
                                   or not all(isinstance(name, str) and isinstance(value, str)
                                              for name, value in environment.items())):
        raise ValueError("environment must map names to explicit string values")
    root = Path(path).expanduser().resolve(strict=True)
    bundle_file = Path(bundle_path).expanduser()
    bundle_file = bundle_file if bundle_file.is_absolute() else root / bundle_file
    bundle = scoped._read_record(bundle_file)
    if bundle["integrity"]["digest"] != expected_sha256:
        raise ValueError("Verification bundle differs from the independently pinned digest")
    if (bundle.get("operation") != "verification_bundle"
            or bundle.get("schema_version") != SCHEMA_VERSION
            or bundle.get("verifier_revision") not in _REVISIONS):
        raise ValueError("Unsupported verification bundle schema or verifier revision")
    _this_version(bundle.get("plan"), bundle.get("baseline"))
    manifest = copy.deepcopy(bundle["plan"]["manifest"])
    interpreter = python_executable or sys.executable
    if not isinstance(interpreter, str) or not interpreter or "\x00" in interpreter:
        raise ValueError("python_executable must identify an explicit interpreter")
    prefixes = None
    # The checks that left acceptance (original_checks) are stated as the others are (_portable_manifest), so
    # the plan recomputed here names this interpreter in them too. Nothing runs them here: their environment
    # values, which the bundle withholds, are not asked for.
    left = [entry["check"] for entry in manifest.get("original_checks", [])]
    _claims_interpreter(manifest, interpreter)  # stated as those are, and run by nothing here either
    for check in manifest["checks"] + left:
        if check["argv"][0] == "{python}":
            check["argv"][0] = interpreter
        roots = check.get("runtime", {}).get("allowed_roots", [])
        if any(value.startswith(_ROOTS) for value in roots):
            prefixes = prefixes or _prefixes(interpreter)
            check["runtime"]["allowed_roots"] = [_environment_root(value, prefixes) for value in roots]
    for check in manifest["checks"]:
        required = bundle.get("required_environment", {}).get(check["name"], {})
        if required:
            values = {}
            for name, commitment in required.items():
                value = (environment or {}).get(name, os.environ.get(name))
                if not isinstance(value, str) or digest(value.replace(str(root), "{repo}")) != commitment:
                    raise ValueError("Missing or changed explicitly declared environment: " + name)
                values[name] = value
            check["env"] = values
    plan = replan(bundle["plan"], root=str(root), manifest=manifest)
    baseline = copy.deepcopy(bundle["baseline"])
    baseline["snapshot"].update(root=str(root), repository_id=collect_snapshot(root)["repository_id"])
    baseline["checks"] = scoped._all_checks(plan)
    baseline["capability_plan_sha256"] = digest(plan)
    with tempfile.TemporaryDirectory(prefix="nanolize-frozen-verification-") as directory:
        original_file = Path(directory) / "original.json"
        wrapper_file = Path(directory) / "capability.json"
        baseline = scoped._save_record(original_file, baseline, "Baseline")
        scoped._save_record(wrapper_file, {
            "schema_version": 1, "operation": "capability_baseline", "plan": plan,
            "plan_sha256": baseline["capability_plan_sha256"], "baseline_id": baseline["baseline_id"],
            "original_baseline": {"path": str(original_file), "baseline_id": baseline["baseline_id"],
                                  "sha256": baseline["integrity"]["digest"]},
        })
        result = scoped.verify_capability_scope(
            root, wrapper_file, allow_execution=True,
            _environment_projection=lambda observed: _environment_projection(observed, root),
            _baseline_result=_local_cases,
            # The baseline above was given this candidate's root; the original ran somewhere else, always.
            _elsewhere=True,
        )
    result.pop("baseline_path", None)  # Temporary files are not durable evidence locations.
    result["verification_bundle"] = {"sha256": expected_sha256,
                                     "verifier_revision": bundle["verifier_revision"],
                                     "original_baseline_sha256": bundle["original_baseline_sha256"],
                                     "original_plan_sha256": bundle["original_plan_sha256"]}
    result["original_baseline_sha256"] = bundle["original_baseline_sha256"]
    result["source_operation_contract_digest"] = bundle.get("source_operation_contract_digest")
    from .obligations import build_obligation_ledger

    result["obligation_ledger"] = build_obligation_ledger(result)
    if output is not None:
        destination = Path(output).expanduser().absolute()
        core._write_json(destination, result)
        result["report_path"] = str(destination)
    return result


def main(argv=None):
    from .repair_cli import add_repair_arguments, repair_options
    from .standalone_repair import verify_and_repair

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("path")
    export.add_argument("baseline")
    export.add_argument("output")
    verify = commands.add_parser("verify")
    verify.add_argument("path")
    verify.add_argument("bundle")
    verify.add_argument("--sha256", required=True)
    verify.add_argument("--python", dest="python_executable")
    verify.add_argument("--output")
    verify.add_argument("--environment", type=json.loads,
                        help="Explicit environment values matching the frozen commitments")
    verify.add_argument("--allow-execution", action="store_true")
    add_repair_arguments(verify)
    args = parser.parse_args(argv)
    try:
        result = (export_verification_bundle(args.path, args.baseline, args.output)
                  if args.command == "export" else verify_and_repair(
                      "bundle", args.path, args.bundle, expected_sha256=args.sha256,
                      allow_execution=args.allow_execution, python_executable=args.python_executable,
                      output=args.output, environment=args.environment, **repair_options(args)))
    except (OSError, ValueError, KeyError, TypeError, PermissionError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0 if args.command == "export" or (
        result["status"] == "checks_passed" and size_target_allows_delivery(result)
        and result["obligation_ledger"]["summary"]["complete"]
    ) else 1


if __name__ == "__main__":
    raise SystemExit(main())
