# Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Local progress page for a plugin-driven nanolize run.

The dashboard only reads saved state. Stages 01-02 come from progress the host
agent records explicitly; stages 03-06 come from the linked review's existing
public job record, read through the same status operation as ``job-status``.
The page draws the run's flow (run_flow: what was done, in what order, by whom,
and where the run is now) and, for each stage, a detail panel from the stage model.
The run's link opens an overview of the same records (at /: the plan's capabilities as
run_plan gives them, colored by their progress); the page in full is at /detail.
It never starts a job, runs a check, invokes a runner or serves private job
configuration. The page binds to loopback only; this is not a sandbox.

Every process on the machine reaches a loopback port, and the page relays the selection page's
Submit, a job's controls and the upload of a delivered copy. So it serves its data, and takes
those requests, only with the cookie it gives to who opens it with its key: the key is part of
the link the page's receipt names (DashboardHandler._page).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
from importlib.resources import files
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.cookies import SimpleCookie
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from .capabilities import scope_preset_choices
from .execution import ENDED, JOB_ID, _by_hand
from .execution_backends import file_lock as _lock, process_identity, process_matches
from .records import MAX_COMPARISON_BYTES, MAX_RECORD_BYTES, RecordTooLarge, read_json, write_json
from .repository import run_git
from .repair_policy import classify_verification_failures, failing_tests, unstable_checks
from .rewrite_stages import checks_accepted
from . import performance, performance_evidence, run_flow

RUN_ID = re.compile(r"[a-f0-9]{32}\Z")
REVIEW_ID = re.compile(r"[a-f0-9]{32}\Z")
LOCAL_URL = re.compile(r"http://127\.0\.0\.1:[0-9]{1,5}\Z")
# The linked review's page is asked for its cookie with that page's key: directly, never through a
# proxy the environment names, which would be handed the key.
_LOOPBACK = build_opener(ProxyHandler({}))
# The one definition of the run's stages: the page, run_watch and the status show them from here.
STAGES = ({"id": "discover", "title": "Discover", "role": "verifier"},
          {"id": "scope", "title": "Select scope", "role": "verifier"},
          {"id": "freeze", "title": "Freeze contract", "role": "verifier"},
          {"id": "rewrite", "title": "Rewrite", "role": "implementer"},
          {"id": "verify", "title": "Verify & repair", "role": "verifier"},
          {"id": "deliver", "title": "Deliver", "role": "verifier"})
STAGE_IDS = [stage["id"] for stage in STAGES]
AGENT_STAGES = ("discover", "scope")
AGENT_STATUSES = ("pending", "active", "done", "failed")
STEP_STATUSES = ("pending", "active", "done", "failed", "skipped")
# The page's fixed discovery flow; a reported row with one of these ids needs no label of its own.
# ``graph`` is the structure index (the id is older than the name and stays, so that a run recorded
# before still names its step); ``bind`` is the manifest bound to that index, after the contract step.
DISCOVER_STEP_IDS = frozenset({"env", "evidence", "graph", "manifest", "knowledge", "bind", "plan", "audit", "doctor"})
MAX_SUMMARY, MAX_LABEL, MAX_VALUE, MAX_ITEMS, MAX_EVENTS = 600, 80, 240, 12, 100
STARTUP_SECONDS = 30  # a start that has not served by then is abandoned
IDLE_SECONDS = 3600  # an unviewed page stops this long after its job ends, or 24 times longer regardless
TERMINATE_WAIT = {signal.SIGTERM: 5, signal.SIGKILL: 3}  # seconds a stuck worker gets per signal
JOB_FIELDS = ("job_id", "status", "phase", "attempt", "max_attempts", "repair_policy", "mode",
              "branch", "error", "resume_available", "pause", "cleanup_pending",
              "failed_checks", "failed_capabilities", "unverified_checks", "executor", "result",
              "operation_contract_digest", "actions",  # controls send the digest back; the service checks it and each action
              "pair",  # the main job of a pair names its draft job (nanolize.pair)
              "interrupted")  # "freeze": its worker was stopped before the first checkpoint (execution.FREEZE_INTERRUPTED)
_CHILDREN = {}
_ASSETS = {"/theme-assets.css": ("theme-assets.css", "text/css; charset=utf-8"),  # the fonts and the sky, as data URLs
           "/theme.css": ("theme.css", "text/css; charset=utf-8"),
           "/run-dashboard.css": ("run-dashboard.css", "text/css; charset=utf-8"),
           "/run-flow.css": ("run-flow.css", "text/css; charset=utf-8"),
           "/run-flow.js": ("run-flow.js", "text/javascript; charset=utf-8"),
           "/run-dashboard.js": ("run-dashboard.js", "text/javascript; charset=utf-8"),
           "/run-graph.js": ("run-graph.js", "text/javascript; charset=utf-8"),
           # Both pages: the project's name in lowercase italics wherever the page writes it (wordmark.js).
           "/wordmark.js": ("wordmark.js", "text/javascript; charset=utf-8"),
           # The overview page: its own sheet and script, the node states both pages share and the sky it draws.
           "/run-overview.css": ("run-overview.css", "text/css; charset=utf-8"),
           "/run-overview.js": ("run-overview.js", "text/javascript; charset=utf-8"),
           "/run-progress.js": ("run-progress.js", "text/javascript; charset=utf-8"),
           "/run-sky.js": ("run-sky.js", "text/javascript; charset=utf-8"),
           # The selection page's own modules, for the overview's selection: the rules of a selection
           # (presets, what a choice takes with it), a group's choice, and the submission with its key.
           "/planner.js": ("planner.js", "text/javascript; charset=utf-8"),
           "/progressive-graph.js": ("progressive-graph.js", "text/javascript; charset=utf-8"),
           "/execution.js": ("execution.js", "text/javascript; charset=utf-8"),
           # ... and what holds its Submit back and what its scope check says (submitGate, scopeSummary).
           "/understanding-graph.js": ("understanding-graph.js", "text/javascript; charset=utf-8")}
# The pages a run serves: the overview its link opens, and the run page in full.
_PAGES = {"/": "run-overview.html", "/detail": "run-dashboard.html"}
# Page language, chosen per run: one page whose lang attribute selects the script's strings.
LANGUAGES = ("en", "zh-CN")


def _language(value):
    if not isinstance(value, str) or value not in LANGUAGES:
        raise ValueError("language must be one of " + ", ".join(LANGUAGES))
    return value


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _state(state_root):
    return Path(state_root).expanduser().resolve()


def _directory(state_root, run_id):
    if not isinstance(run_id, str) or not RUN_ID.fullmatch(run_id):
        raise ValueError("run_id must be a 32-character run identifier")
    return _state(state_root) / "runs" / run_id


def _review_directory(state_root, review_id):
    if not isinstance(review_id, str) or not REVIEW_ID.fullmatch(review_id):
        raise ValueError("review_id must be a 32-character review identifier")
    return _state(state_root) / "reviews" / review_id


def _text(value, limit, label):
    if not isinstance(value, str) or "\x00" in value:
        raise ValueError(label + " must be text")
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f"{label} exceeds {limit} characters")
    return value


def _items(value, label, fields):
    """Bounded display rows supplied by the host agent; they are data, never markup."""
    if value is None:
        return None
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise ValueError(f"{label} must be a list of at most {MAX_ITEMS} items")
    rows = []
    for item in value:
        # A row naming its id may leave out the label: it updates that step (see _merge_steps).
        if (not isinstance(item, dict) or set(item) - set(fields)
                or ("label" not in item and not ("id" in fields and "id" in item))):
            raise ValueError(f"{label} items need label and only {', '.join(fields)}")
        row = {"label": _text(item["label"], MAX_LABEL, label + " label")} if "label" in item else {}
        if "value" in fields and "value" in item:
            row["value"] = _text(item["value"], MAX_VALUE, label + " value")
        if "id" in fields and "id" in item:
            if not isinstance(item["id"], str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", item["id"]):
                raise ValueError(f"{label} id must be a short lowercase identifier")
            row["id"] = item["id"]
        if "status" in fields and ("status" in item or "id" not in item):  # an id row keeps its step's status
            status = item.get("status", "pending")
            if status not in STEP_STATUSES:
                raise ValueError(f"{label} status must be one of {', '.join(STEP_STATUSES)}")
            row["status"] = status
        rows.append(row)
    return rows


def _public_url(value):
    return value if isinstance(value, str) and re.fullmatch(r"https?://[^\s\"'<>]{1,500}", value) else None


def start_run_dashboard(path, state_root, port=0, title=None, language="en"):
    """Start a detached loopback page before discovery begins; nothing executes.

    language is "en" or "zh-CN"; it selects the page text and is kept with the run.
    """
    root = Path(path).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("path must be the target repository directory")
    state = _state(state_root)
    if state == root or state.is_relative_to(root):
        raise ValueError("Keep run state outside the target repository")
    if type(port) is not int or not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    language = _language(language)
    project = _text(title if title is not None else root.name, MAX_LABEL, "title") or "nanolize run"
    run_id = uuid.uuid4().hex
    directory = _directory(state, run_id)
    directory.mkdir(mode=0o700, parents=True)
    control = secrets.token_urlsafe(48)
    write_json(directory / "control.json", {"token": control, "page_key": secrets.token_urlsafe(32)})
    write_json(directory / "run.json", {"schema_version": 1, "run_id": run_id, "project": project,
        "repository": str(root),  # lets reset prove which repository a working root belongs to
        "created_at": _now(), "review_id": None, "linked_epoch": None, "language": language,
        "stages": {stage: {"status": "pending"} for stage in AGENT_STAGES}, "events": []})
    return {**_spawn(directory, state, run_id, port), "language": language}


def _spawn(directory, state, run_id, port):
    """Launch the detached loopback worker for an existing run record and wait until it serves.

    The receipt says "starting" until the worker reports; a start that fails leaves a "stopped"
    receipt, so status, stop and restart keep working afterwards.
    """
    previous = _maybe(directory / "receipt.json") or {}
    base = {"run_id": run_id, "url": previous.get("url", ""), "state_root": str(state)}
    write_json(directory / "receipt.json", {**base, "status": "starting", "starting_epoch": time.time()})
    control = read_json(directory / "control.json")
    if not control.get("page_key"):  # a run an older nanolize started: its page gets a key with this worker
        write_json(directory / "control.json", {**control, "page_key": secrets.token_urlsafe(32)})

    def failed(message):
        write_json(directory / "receipt.json", {**base, "status": "stopped"})
        return OSError(message)

    payload = json.dumps({"state_root": str(state), "run_id": run_id, "port": port}).encode() + b"\n"
    with (directory / "service.log").open("ab", buffering=0) as log:
        os.chmod(directory / "service.log", 0o600)
        environment = dict(os.environ)
        environment["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
        child = subprocess.Popen([sys.executable, "-m", "nanolize.run_dashboard", "--worker"],
            stdin=subprocess.PIPE, stdout=log, stderr=log, start_new_session=True, env=environment)
        try:
            child.stdin.write(payload)
            child.stdin.close()
        except BaseException:
            child.terminate()
            child.wait(timeout=5)
            write_json(directory / "receipt.json", {**base, "status": "stopped"})
            raise
    _CHILDREN[run_id] = child
    deadline = time.monotonic() + STARTUP_SECONDS
    while time.monotonic() < deadline:
        result = _maybe(directory / "receipt.json") or {}
        if result.get("status") == "ready":
            return _safe_receipt(result, directory)
        if result.get("status") == "failed" or child.poll() is not None:
            raise failed("Run dashboard failed to start; inspect its private service.log")
        time.sleep(0.05)
    child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=3)
    raise failed("Run dashboard startup timed out")


def _port_busy(port):
    """Whether another socket holds 127.0.0.1:port right now."""
    probe = socket.socket()
    try:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        probe.close()


def _terminate_worker(run_id, worker):
    """Stop this run's own worker when it no longer answers; True once it has exited.

    Only a worker whose recorded start time and owner still match is signalled, so a reused
    PID is never touched; without /proc there is no identity and nothing is signalled.
    """
    identity = worker.get("identity")
    if not identity:
        return False
    child = _CHILDREN.pop(run_id, None)
    for sig, wait in TERMINATE_WAIT.items():
        if not process_matches(identity):
            break
        try:
            os.kill(identity["pid"], sig)
        except OSError:
            break
        deadline = time.monotonic() + wait
        while process_matches(identity) and time.monotonic() < deadline:
            time.sleep(0.05)
    stopped = not process_matches(identity)
    if child and stopped:
        try:
            child.wait(timeout=3)  # reap a worker this process started
        except subprocess.TimeoutExpired:
            pass
    return stopped


def restart_run_dashboard(state_root, run_id, port=None, language=None):
    """Serve an existing run again (for example after an upgrade).

    A worker that is still serving is stopped first, and one that no longer answers is
    terminated. Without an explicit port the previous one is reused; if another process holds
    it, the page moves to a new port and the result names the old one as previous_port.
    language switches the saved page language; None keeps it.
    """
    state = _state(state_root)
    directory = _directory(state, run_id)
    if not (directory / "run.json").is_file():
        raise ValueError("No run with this run_id in state_root")
    if language is not None:
        language = _language(language)
    if port is not None and (type(port) is not int or not 0 <= port <= 65535):
        raise ValueError("port must be between 0 and 65535")
    receipt = _maybe(directory / "receipt.json") or {}
    if _worker_alive(directory):
        if _control(state, run_id).get("status") == "ready":
            stop_run_dashboard(state, run_id)  # returns once the worker has released its port
        stuck = _worker_alive(directory)
        if stuck:
            _terminate_worker(run_id, stuck)
    previous = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})", str(receipt.get("url", "")))
    chosen = port if port is not None else int(previous.group(1)) if previous else 0
    with _lock(directory / "run.lock"):
        run = read_json(directory / "run.json")
        if language is not None and run.get("language") != language:
            run["language"] = language
            write_json(directory / "run.json", run)
    moved = None
    try:
        result = _spawn(directory, state, run_id, chosen)
    except OSError:
        # Move only off a previous port that someone else now holds; other failures are real.
        if port is not None or not chosen or not _port_busy(chosen):
            raise
        moved, result = chosen, _spawn(directory, state, run_id, 0)
    if moved:
        result["previous_port"] = moved
    return {**result, "language": _run_language(run)}


def _page_link(url, directory):
    """The link a person opens for the local page at ``url``: the address with the page's key, which
    the page's private state (``directory``: a run's, or a review's) holds. An address that is not
    a loopback one, and a page that has no key, stay as they are."""
    key = (_maybe(Path(directory) / "control.json") or {}).get("page_key")
    return url + "/?key=" + key if isinstance(key, str) and key and LOCAL_URL.match(str(url)) else url


def _safe_receipt(value, directory):
    """What a page's receipt says to its caller: ``url`` is the link with the page's key (the saved
    receipt names the bare address)."""
    shown = {key: value[key] for key in ("run_id", "status", "url", "state_root") if key in value}
    if "url" in shown:
        shown["url"] = _page_link(shown["url"], directory)
    return shown


def record_run_progress(state_root, run_id, stage, status, summary=None, metrics=None, steps=None,
                        review_id=None):
    """Record host-agent progress for stages 01-02; job stages stay evidence-derived."""
    directory = _directory(state_root, run_id)
    if stage not in AGENT_STAGES:
        raise ValueError("Only discover and scope progress is recorded by the agent; "
                         "stages 03-06 are read from the linked job")
    if status not in AGENT_STATUSES:
        raise ValueError("status must be one of " + ", ".join(AGENT_STATUSES))
    if not (directory / "run.json").is_file():
        raise ValueError("No run with this run_id in state_root")
    with _lock(directory / "run.lock"):  # restart may switch the language concurrently
        _record_progress(state_root, directory, stage, status, summary, metrics, steps, review_id)
    return run_view(state_root, run_id)


def _merge_steps(rows, previous):
    """Rows that all name an id update those steps and append new ones; rows without ids replace the list.

    So the agent can report one step as it starts or finishes without resending the rest.
    """
    if all("id" not in row for row in rows):
        return rows  # an empty list still clears the steps
    if any("id" not in row for row in rows):
        raise ValueError("steps must all name an id (to update those steps) or none (to replace the list)")
    merged = [dict(row) for row in previous if isinstance(row, dict)] if isinstance(previous, list) else []
    where = {row.get("id"): position for position, row in enumerate(merged) if row.get("id")}
    for row in rows:
        if row["id"] in where:
            merged[where[row["id"]]].update(row)
        elif "label" in row or row["id"] in DISCOVER_STEP_IDS:
            where[row["id"]] = len(merged)
            merged.append({"status": "pending", **row})
        else:
            raise ValueError("steps need a label for a step id outside the discovery flow")
    if len(merged) > MAX_ITEMS:
        raise ValueError(f"steps must be a list of at most {MAX_ITEMS} items")
    return merged


def _record_progress(state_root, directory, stage, status, summary, metrics, steps, review_id):
    """Record one call of the host agent in the run's record: the stage's entry (status, and what the
    call gives of summary, metrics and steps), the link to a review, and the run's history.

    The history gets a line for what a call says: its summary, or without one a change of the
    stage's status (the line then holds no sentence, and the page names the stage and the status).
    A call that says neither (it updates steps or metrics) adds none, and neither does one that
    repeats the history's last line word for word. Before, every call added a line with the summary
    the stage had, so a run's opening sentence stood there once for every step that was updated."""
    run = read_json(directory / "run.json")
    entry = dict(run["stages"].get(stage, {}))
    before = entry.get("status")
    entry["status"] = status
    if summary is not None:
        entry["summary"] = _text(summary, MAX_SUMMARY, "summary")
    rows = _items(metrics, "metrics", ("label", "value"))
    if rows is not None:
        entry["metrics"] = rows
    rows = _items(steps, "steps", ("label", "status", "id"))
    if rows is not None:
        entry["steps"] = _merge_steps(rows, entry.get("steps"))
    entry["updated_at"] = _now()
    if review_id is not None:
        review = _review_directory(state_root, review_id)
        if not (review / "receipt.json").is_file() or not (review / "owner.json").is_file():
            raise ValueError("review_id does not name a started review in this state_root")
        if run.get("review_id") != review_id:
            # A restarted review (for example after fixing the manifest) replaces the link;
            # only jobs created after that review started are attributed to this run.
            run["review_id"] = review_id
            run["linked_epoch"] = (review / "owner.json").stat().st_mtime
    run["stages"][stage] = entry
    events = [event for event in run.get("events", []) if isinstance(event, dict)]
    line = {"time": entry["updated_at"], "stage": stage, "status": status,
            "message": entry["summary"] if summary is not None else ""}
    repeated = bool(events) and all(events[-1].get(key) == line[key] for key in ("stage", "status", "message"))
    if (summary is not None or status != before) and not repeated:
        run["events"] = (events + [line])[-MAX_EVENTS:]
    write_json(directory / "run.json", run)


def _latest_job(state, review_id, linked_epoch):
    """Newest job of the linked review owner created after that review started. Never the draft job
    of a pair (nanolize.pair), which is created with its main job and after it: the run's job is
    the main job, and the page shows the draft job beside it (_draft_view)."""
    owner = read_json(state / "reviews" / review_id / "owner.json")
    jobs = Path(owner["execution_state_root"]).resolve()
    if jobs != state / "jobs":
        raise ValueError("Review state ownership changed")
    from .execution_server import owner_profiles
    owned = owner_profiles(owner)  # the review's own, and the review's with capabilities its owner kept on its page
    newest = None
    for directory in (jobs / "jobs").iterdir() if (jobs / "jobs").is_dir() else ():
        if not JOB_ID.fullmatch(directory.name) or not (directory / "config.json").is_file():
            continue
        config = read_json(directory / "config.json")
        created = config.get("created_epoch")
        if (config.get("owner_profile") not in owned or type(created) not in {int, float}
                or (linked_epoch is not None and created < linked_epoch - 1)):
            continue
        if isinstance(config.get("pair"), dict) and config["pair"].get("role") == "draft":
            continue
        if newest is None or created > newest[0]:
            newest = (created, directory.name, config)
    return newest


_CACHE = {}


def _cached(path, build):
    """build(path) for the file's current version (mtime and size), or None before it exists.

    The page polls every second and plans and verification reports are large. Entries are kept per
    file and builder definition, so one report can feed several views.
    """
    try:
        stat = path.stat()
    except OSError:
        return None
    version, key = (stat.st_mtime_ns, stat.st_size), (path, build.__code__)
    if _CACHE.get(key, (None,))[0] != version:
        _CACHE[key] = (version, build(path))
    return _CACHE[key][1]


def _plan_scope(job_dir):
    """The frozen plan's kept and removed capability ids, or None before it exists.

    Removal follows children and dependents, so the user's explicit exclusions undercount it.
    """
    selection = (_cached(Path(job_dir) / "plan.json", _maybe) or {}).get("selection")
    if isinstance(selection, dict) and all(isinstance(selection.get(key), list) for key in ("kept", "removed")):
        return {key: [item for item in selection[key] if isinstance(item, str)] for key in ("kept", "removed")}
    return None


def _selection(config, scope=None):
    """The submitted schema-3 choice with semantic labels only; no runner or paths.

    ``scope`` is the frozen plan's kept/removed split; without it only explicit exclusions are known.
    """
    selection = config.get("selection", {})
    nodes = config.get("manifest", {}).get("capabilities", [])
    labels = {node.get("id"): node.get("label", node.get("id")) for node in nodes if isinstance(node, dict)}
    excluded = [key for key in selection.get("excluded", []) if key in labels]
    named = lambda keys: [{"id": key, "label": str(labels[key])[:MAX_LABEL]} for key in keys]
    result = {"total": len(labels), "excluded": named(excluded),
              "retain_percent": selection.get("retain_percent")}
    if scope is not None:
        result["kept"] = len([key for key in scope["kept"] if key in labels])
        removed = [key for key in scope["removed"] if key in labels and key not in excluded]
        result["also_removed"], result["also_removed_total"] = named(removed[:50]), len(removed)
        # Choices made in the browser beyond the default core preset, so none goes unnoticed.
        outside = set(scope_preset_choices(config["manifest"], "core")["excluded"])
        beyond = [key for key in scope["kept"] if key in labels and key in outside]
        result["beyond_core"], result["beyond_core_total"] = named(beyond[:50]), len(beyond)
    return result


def _run_language(run):
    """The saved page language; runs recorded before languages existed are English."""
    return run.get("language") if run.get("language") in LANGUAGES else "en"


def _maybe(path):
    """A private record, or None before it exists. Records are written atomically, so any other
    error (corruption, a schema bug) is real and surfaces instead of reading as absent."""
    try:
        return read_json(path)
    except FileNotFoundError:
        return None


def _comparison(path):
    """A comparison of a candidate with the original (an attempt's verification.json or
    targeted-verification.json, a verification artifact of the job's ledger), or None before it
    exists: read with the bound such a record has (records.MAX_COMPARISON_BYTES), since the job
    that wrote it reads it without one. A record over that bound raises records.RecordTooLarge;
    what shows the comparison then says so in its place (_too_large) and the rest of the job is
    shown as it is. Any other error surfaces, as in _maybe."""
    try:
        return read_json(path, limit=MAX_COMPARISON_BYTES)
    except FileNotFoundError:
        return None


def _too_large(error):
    """What the page holds in place of a record it did not read for its size (records.RecordTooLarge):
    that reason and the record's bytes, which the page words as "record too large (N bytes)"."""
    return {"reason": "too_large", "bytes": error.size}


def _unread_summary(error, scope):
    """A comparison's summary (_verification_summary) for one that was too large to read: no status,
    no counts and no size, since nothing of it was read; its ``scope`` as the record's place or the
    journal says it; and ``unreadable`` (_too_large). It is neither an absent comparison nor one
    without checks: a page that left it out would show the comparison before it as the last."""
    return {"status": None, "scope": scope, "checks": {}, "budget_status": None, "size": {"complete": False},
            "ledger": {"complete": False}, "unreadable": _too_large(error)}


def _scope_record(path):
    """The scope check a review or a job keeps (scope_check.JOB_RECORD), as the run page shows it:
    its classes and counts with the sources it was made from and the review's switch (the public
    view's own whitelist), what the submission did with it (``decision``: clear, reported, waived
    or unavailable; a review's own record has none) and whether a written reason was given. None
    without a record, and for one that cannot be read or shown: the check is told for information,
    and a page that shows a whole run does not fail for it. Never a file, a line, a name or the
    reason's words: those are the record's.

    Read and reduced once for each version of the file (_cached): the page asks every second, and
    the record of a real project is tens of kilobytes. What the file holds decides the version's
    answer, also where it cannot be shown; a file that could not be read just now (an error of the
    file system) is no answer of its version, and is read again at the next poll."""
    try:
        return _cached(Path(path), _scope_record_read)
    except OSError:
        return None


def _scope_record_read(path):
    """_scope_record's reading of the file as it is now. An error of the file system is its caller's."""
    from .public_view import _public_scope_check
    try:
        record = read_json(path)
        report = record.get("report")
        if not isinstance(report, dict):
            return None
        # The view reads a report by its counts, and one that could not be made by its status.
        shown = _public_scope_check({**report, "mode": record.get("mode")})
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None
    decision, reason = record.get("decision"), record.get("reason")
    return {**shown, **({"decision": decision} if decision in ("clear", "reported", "waived", "unavailable") else {}),
            "reason": isinstance(reason, str) and bool(reason.strip())}


# How a job's scope baseline stands, and how one run of it ended (job_tools.freeze._scope_baseline).
_SCOPE_BASELINE_STATES = ("passed", "failed", "undecided", "unavailable", "not_prepared")
# Why a run of it ended without a result: the codes job_tools.freeze gives (a test holds the two lists equal).
_SCOPE_BASELINE_REASONS = ("step_raised", "verifier_files_unknown", "tree_not_built", "recipes_not_passed",
                           "recipe_changed_the_tree", "check_node_unavailable", "original_changed")
_SCOPE_BASELINE_TREE = ("removed_source", "removed_resources", "files_changed", "statements_removed", "statements_shortened")
MAX_SCOPE_CAPABILITIES = 20  # capability ids of a scope baseline that the page names; it counts the rest


def _whole(value):
    """A count: a whole number that is not negative (a truth value is no number), else None."""
    return value if type(value) is int and value >= 0 else None


def _removed_capabilities(plan):
    """The ids of the capabilities a job's plan removes; None for what is no plan or names none."""
    selection = plan.get("selection") if isinstance(plan, dict) else None
    removed = selection.get("removed") if isinstance(selection, dict) else None
    return {name for name in removed if isinstance(name, str)} if isinstance(removed, list) else None


def _scope_baseline_shown(summary, run=None, *, cut=True, removed=None):
    """A job's scope baseline (scope_baseline.counts, as a delivery's result carries it, or
    scope_baseline.summary, as _scope_baseline_record makes it of the job's record) as the run
    page shows it: how it stands
    (``status``), how many retained checks fail in the tree (``checks``), how many of them for the
    scope (``attributed``) and the cases those lose, the kept files that cannot be imported there
    (``blocking``) or could not be read (``unread``), the places in kept code that use a removed
    name (``violations``, and how many of them fail at import), the removed capabilities that have
    what the failing checks miss and those the violations name, what the tree left out and changed
    (``tree``), and of ``run``, one run of it, what the page says: its batch, how it ended and
    why, the checks it did not confirm or decide, and whether it stopped the job. Those checks are
    four counts (job_tools.freeze._scope_run_in): ``not_repeated`` (failed in the tree once and not
    the same way in the second run there), ``no_second_verdict`` (failed there once, and the
    second run there gave no verdict), ``not_the_scopes`` (failed there twice, and the run on the
    unchanged original did not confirm it) and ``undecided`` (gave no verdict in the tree). None
    for what is no summary.

    Counts, flags, capability ids and codes of a known list only, each read by its name and type;
    anything else counts as none. The summary also names files, lines, names and modules of
    production code and each failing check by its alias: none of that is passed on, the job's own
    record has it. ``removed``: the ids of the capabilities the job's plan removes, which the ids
    shown are held to. None where no plan is at hand: no id is shown then, and the ids are
    counted (``*_total``). An id could then be held to the shape of one only, and a path or a
    module's name has that shape too. (The page's script names capabilities only where it has
    names, so it then says the counts of checks, files and places and nothing of whose they are.)

    The kept files that cannot be imported and the places in kept code come in two shapes. A
    delivery's result says each as a count, with how many of the places fail at import and whose
    capabilities they name beside them (scope_baseline.counts: the result is in the job's public
    record and names nothing), and the counts are taken as they stand. A summary has the lists,
    and so has the result of a delivery made before its result was reduced to counts: they are
    counted here.

    ``cut``: whether a summary's lists are cut (scope_baseline.MAX_NAMED: the record's, as
    _scope_baseline_record gives them, are not). A cut list is counted as far as it goes,
    ``*_or_more`` says that it may go on, and what would have to be counted over the whole list is
    not said: how many of the violations fail at import, and whose capabilities they name."""
    if not isinstance(summary, dict):
        return None
    from .scope_baseline import MAX_NAMED
    count = lambda value: _whole(value) or 0
    named = lambda value: [name for name in dict.fromkeys(item for item in _list(value) if isinstance(item, str))
                           if _ident(name) and (removed is None or name in removed)]
    # Without the plan the ids are counted and none is named: what has the shape of an id is not known to be one.
    shown_of = lambda names: [] if removed is None else names[:MAX_SCOPE_CAPABILITIES]
    violations = [item for item in _list(summary.get("violations")) if isinstance(item, dict)]
    blocking = [item for item in _list(summary.get("blocking")) if isinstance(item, str)]
    said = {key: _whole(summary.get(key)) for key in ("blocking", "violations")}  # a delivery's counts; None for a list
    more = {key + "_or_more": True for key, items in (("blocking", blocking), ("violations", violations))
            if cut and said[key] is None and len(items) >= MAX_NAMED}
    whose = named(summary.get("removed_capabilities"))
    if said["violations"] is not None:
        used = named(summary.get("violation_capabilities"))
        at_import = {"violations_at_import": min(count(summary.get("violations_at_import")), said["violations"])}
    elif "violations_or_more" in more:
        used, at_import = [], {}
    else:
        used = named([name for item in violations for name in _list(item.get("capabilities"))])
        at_import = {"violations_at_import": sum(1 for item in violations if item.get("at_import") is True)}
    tree = summary.get("tree") if isinstance(summary.get("tree"), dict) else {}
    shown = {"status": summary["status"] if summary.get("status") in _SCOPE_BASELINE_STATES else None,
             "checks": count(summary.get("checks")), "attributed": count(summary.get("attributed")),
             "cases_lost": count(summary.get("cases_lost")), "unread": count(summary.get("unread")),
             "blocking": len(blocking) if said["blocking"] is None else said["blocking"],
             "violations": len(violations) if said["violations"] is None else said["violations"], **more, **at_import,
             "removed_capabilities": shown_of(whose), "removed_capabilities_total": len(whose),
             "violation_capabilities": shown_of(used), "violation_capabilities_total": len(used),
             "tree": {key: tree[key] for key in _SCOPE_BASELINE_TREE if _whole(tree.get(key)) is not None}}
    if isinstance(run, dict):
        shown["run"] = {**({"batch": run["batch"]} if run.get("batch") in ("original", "designed") else {}),
                        "status": run["status"] if run.get("status") in _SCOPE_BASELINE_STATES else None,
                        **({"reason": run["reason"]} if run.get("reason") in _SCOPE_BASELINE_REASONS else {}),
                        **{key: run[key] for key in ("not_repeated", "no_second_verdict", "not_the_scopes", "undecided",
                                                     "recipes_not_passed")
                           if _whole(run.get(key)) is not None},
                        **({"stopped": True} if run.get("stopped") is True else {})}
    return shown


def _scope_baseline_record(path):
    """The job's record of its scope baseline (scope_baseline.RECORD) as the freeze stage shows it
    (_scope_baseline_shown), with the newest run it holds; None for what is no such record, and for
    one that cannot be shown, like the scope check's. An error of the file system is its caller's.

    The record and not a capture's result: the capture whose run stops a job for its owner
    (execution.ScopeFailures) returns none, and that is when its owner looks. It is read as the
    module reads every record (a regular file within the size bound) and summarized by
    scope_baseline.summary, which names twenty of a kind: the places in kept code and the kept
    files that cannot be imported are counted whole, from the record. Its capability ids are held
    to those the job's plan removes."""
    from . import scope_baseline
    try:
        record = read_json(path)
        if not isinstance(record.get("checks"), dict):  # what scope_baseline.load takes for a record
            return None
        summary, runs, blocking = scope_baseline.summary(record, {}), record.get("runs"), record.get("blocking")
        whole = {**summary, "violations": record.get("violations"),
                 "blocking": sorted(blocking) if isinstance(blocking, dict) else []}
        return _scope_baseline_shown(whole, runs[-1] if isinstance(runs, list) and runs else None, cut=False,
                                     removed=_removed_capabilities(_cached(path.parent / "plan.json", _maybe)))
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        return None


def _number(value):
    return value if type(value) in {int, float} else None


def _enum(value, limit=60):
    return value if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.:-]{1,%d}" % limit, value) else None


def _check_states(plan, record):
    """(check, state) for each reported check, as repair_policy classifies it for the job's plan:
    failed only for a completed regression; untested for any gap (a timeout, a failing or flaky
    original, not run ...); passed; or retired."""
    checks = [check for check in _list(record.get("checks")) if isinstance(check, dict)]
    classified = classify_verification_failures(plan, {
        "checks": checks, "issues": [issue for issue in _list(record.get("issues")) if isinstance(issue, dict)]})
    names = [check.get("name") for check in plan.get("manifest", {}).get("checks", [])]
    failed, gaps = ({names[int(item["id"].rsplit("-", 1)[1]) - 1] for item in classified[key]}
                    for key in ("failed_checks", "unverified_checks"))
    return [(check, "retired" if check.get("scope") == "retired" or check.get("status") == "out_of_scope"
             else "failed" if check.get("name") in failed
             else "passed" if check.get("name") not in gaps and check.get("status") in {"passed", "checks_passed"}
             else "untested") for check in checks]


def _check_counts(states):
    """Counts only: retained passed / failed / unverified, retired; never names, commands or output."""
    counts = {"passed": 0, "failed": 0, "unverified": 0, "retired": 0, "total": 0}
    # Like repair_policy, an original that needs adaptation counts through the retained check adapting it.
    adapted = {_check_name(check.get("adapts")) for check, _ in states if check.get("scope", "retained") == "retained"} - {None}
    for check, state in states:
        if not (check.get("scope") == "needs_adaptation" and _check_name(check.get("name")) in adapted):
            counts["total"] += 1
            counts["unverified" if state == "untested" else state] += 1
    return counts


def _verification_summary(record, plan):
    if not record:
        return None
    size = record.get("actual_size") or {}
    ledger = (record.get("obligation_ledger") or {}).get("summary") or {}
    return {"status": _enum(record.get("status")), "scope": _enum(record.get("verification_scope")) or "full",
            "checks": _check_counts(_check_states(plan, record)), "budget_status": _enum(record.get("budget_status")),
            "size": {key: _number(size.get(key)) for key in ("total_tokens", "baseline_tokens", "target_percent",
                                                             "retained_percent")} | {"complete": size.get("complete") is True},
            # ``carried``: the capabilities that are kept code (the original's files in every candidate), which a
            # ledger counts apart since they are neither verified nor missing (obligations.STATUSES).
            "ledger": {key: _number(ledger.get(key)) for key in ("verified", "partial", "failed", "unknown", "retained",
                                                                 "retired", "carried", "total")} | {"complete": ledger.get("complete") is True}}


def _unresolved(job_dir):
    """The delivered candidate's failing tests and short reasons, from the owner's private record.

    Only this loopback page and run_dashboard_status show them; the public job record, which a
    shared review link can read, keeps counts only. Names, node ids and reasons stay bounded.
    """
    record = _maybe(Path(job_dir) / "unresolved-failures.json")
    if not isinstance(record, dict):
        return None
    failures, shown = [], 0
    counts = {"tests": 0, "checks": 0, "checks_without_tests": 0, "candidate_defects": 0}
    for failure in _list(record.get("failures"))[:200]:
        name = _check_name(failure.get("check")) if isinstance(failure, dict) else None
        if not name and not (isinstance(failure, dict) and failure.get("check") is None):
            continue  # malformed; a null check is a candidate defect
        tests, named = [], _list(failure.get("tests"))
        for test in named:
            identifier = _relative(test.get("id")) if isinstance(test, dict) else None
            if identifier and shown < 200:
                tests.append({"id": identifier, "problem": _clip(test.get("problem"), 300)})
                shown += 1
        # Failing tests attributed to it, which may exceed those named; records saved before
        # the count was kept (jobs delivered by earlier versions) count the named tests.
        number = _number(failure.get("count")) or max(1, len(named))
        if not name:
            counts["candidate_defects"] += 1
        elif named:
            counts["tests"] += number
            counts["checks"] += 1
        else:
            counts["checks_without_tests"] += 1
        failures.append({"check": name, "capabilities": _ids(failure.get("capabilities")), "tests": tests,
                         "problem": _clip(failure.get("problem"), 300), "count": number})
    return {"total": _number(record.get("total")) or sum(failure["count"] for failure in failures),
            "truncated": record.get("truncated") is True or shown >= 200,
            "stop_reason": _enum(record.get("stop_reason")), "attempt": _number(record.get("attempt")),
            **counts, "failures": failures}


# The report site a job generated at its delivery (execution: report-site.json), read at the run page: its page
# and the two records the page links. Nothing else of its directory is served, and nothing of another one.
REPORT_ROUTE = "/report/"
REPORT_ROUTES = {REPORT_ROUTE: ("index.html", "text/html; charset=utf-8"), "/report/index.html": ("index.html", "text/html; charset=utf-8"),
                 "/report/data.json": ("data.json", "application/json"), "/report/evidence.json": ("evidence.json", "application/json")}
REPORT_SITE = re.compile(r"report-site-[A-Za-z0-9]{1,64}\Z")
MAX_REPORT_FILE = 64 * 1024 * 1024


def _report_site(job_dir):
    """The directory of the report site the job generated at its delivery, or None.

    It is the one the job's own record names (report-site.json): a directory of the job's own, under the name a
    job gives one, with its page in it. A record that names anything else (another directory, a link) names no
    site, so the run page serves nothing a job did not generate as its report."""
    if not job_dir:
        return None
    job_dir = Path(job_dir)
    receipt = _maybe(job_dir / "report-site.json")
    named = receipt.get("site_dir") if isinstance(receipt, dict) else None
    site = Path(named) if isinstance(named, str) and named else None
    try:
        if (site is None or not REPORT_SITE.fullmatch(site.name) or site.is_symlink() or not site.is_dir()
                or site.parent.resolve() != job_dir.resolve() or not _report_file(site, "index.html")):
            return None
    except OSError:
        return None
    return site


def _report_file(site, name):
    path = site / name
    return path if not path.is_symlink() and path.is_file() and path.stat().st_size <= MAX_REPORT_FILE else None


def _export(job_dir):
    """The delivered local copy and its upload state; the page names the folder, never its local path."""
    record = _maybe(Path(job_dir) / "export.json")
    if not isinstance(record, dict):
        return None
    name, error = _clip(record.get("name"), 120), record.get("upload_error") or record.get("error")
    if isinstance(error, str) and isinstance(record.get("path"), str) and name:
        error = error.replace(record["path"], name)
    return {"name": name, "status": _enum(record.get("status")), "url": _public_url(record.get("url")),
            "created_at": _clip(record.get("created_at"), 40), "error": _relative_text(error)}


def _relative_text(value):
    """One bounded line with any remaining absolute path removed."""
    text = _clip(value, 300)
    return re.sub(r"(?<![\w.-])/[^\s'\"]+", "<path>", text) if text else None


def _source_reference(job_dir):
    """What the job's author calls were lent of the original so far (source_reference.granted): in
    how many author calls and how many distinct files. Numbers only, and nothing before the
    first author call was lent a file."""
    from .source_reference import granted
    given = granted(job_dir)
    if not given:
        return {}
    return {"source_reference": {"author_calls": _number(given.get("author_calls")) or 0,
                                 "files": _number(given.get("files")) or 0}}


def _design_summary(path):
    """What a job's test design left (designed-tests.json), as numbers and status words: the tests
    it accepted and the leaves they are for, the ones it kept as pinned checks, the proposals it
    rejected, the designer sessions whose files a finishing session took over (``finished``) and,
    by how each ended, the attempts that gave nothing to review (``lost``: what the design's event
    counts, execution._lost_designs); the refused files that no designer was asked to correct
    (``unrevised``) with the tests and scenario functions they held (``unrevised_cases``), and the
    scenario functions taken out of accepted files before they ran (``cut``), as the event counts
    them (execution._unrevised_designs). No path or reason. A controller job that designed more than
    once keeps every call's record (execution._save_design): ``calls`` has the same for each, with
    the leaves (capability ids) the call gave a designer (``designed_for``), the newest MAX_ITEMS of
    them (``calls_total`` counts every one when there are more); a record of one call has no
    ``calls``.

    The numbers are of tests and scenario files. The performance files of a job with performance
    acceptance on are no designed tests: the accepted ones are not among ``accepted`` in the
    record, so the refused ones (marked ``performance``) are not counted among ``rejected``
    either; a design that accepted three and refused one read "accepted 0, rejected 1"."""
    record = read_json(path)
    summary = _design_counts(record)
    calls = [item for item in _list(record.get("calls")) if isinstance(item, dict)] if isinstance(record, dict) else []
    if calls:
        summary["calls"] = [{**_design_counts(item), "designed_for": _ids(item.get("leaves"), 10),
                             "designed_for_total": len(_list(item.get("leaves")))} for item in calls[-MAX_ITEMS:]]
        if len(calls) > MAX_ITEMS:
            summary["calls_total"] = len(calls)
    return summary


def _design_counts(record):
    """_design_summary's counts of one record of designed-tests.json (all of it, or one call's)."""
    accepted, pinned, rejected, failures = (
        [item for item in _list(record.get(key) if isinstance(record, dict) else None) if isinstance(item, dict)]
        for key in ("accepted", "pinned", "rejected", "runner_failures"))
    rejected = [item for item in rejected if not item.get("performance")]
    unrevised = [item for item in _list(record.get("unrevised") if isinstance(record, dict) else None)
                 if isinstance(item, dict) and not item.get("performance")]
    lost = {}
    for item in failures:
        # A session with drafts left files that a finishing session took over; one that only corrected
        # vetoed files (``revision``) is of a leaf that has its valid test (execution._lost_designs). The
        # record of a leaf that no round asks again for what the place of the checks lacks is no attempt
        # either: no session ran for it, and an event of the job says what is missing.
        if not item.get("drafts") and not item.get("revision") and item.get("status") != "environment_missing":
            status = _enum(item.get("status")) or "other"
            lost[status] = lost.get(status, 0) + 1
    return {"recorded": True, "accepted": len(accepted), "pinned": len(pinned), "rejected": len(rejected),
            "leaves": len({test["capability"] for test in accepted if isinstance(test.get("capability"), str)}),
            "finished": sum(1 for item in failures if item.get("drafts")),
            "lost": dict(sorted(lost.items())[:MAX_ITEMS]),
            "unrevised": len(unrevised),
            "unrevised_cases": sum(item["cases"] for item in unrevised if type(item.get("cases")) is int),
            "cut": sum(len(_list(test.get("cut"))) for test in accepted + pinned)}


def _design_calls(history, designed):
    """A controller job's calls of design_leaf_tests (it may design again before its seal), in order:
    how each ended (``outcome``, and ``status`` blocked for one the tools table refused), why one
    did not run (``reason``: no_target, design_off, no_knowledge, no_test_template,
    designed_form_not_available, test_runner_not_installed, no_runner, design_stopped or
    unsafe_baseline), the leaves it named (``leaves``: capability ids; None for
    every leaf still open), its round, and for one that ran designers the position of its record
    (``record``) among ``designed``'s (the summary of designed-tests.json: its newest ``calls``,
    or the one record).

    A call that committed tests ends there and leaves the baseline to be captured again, a step
    of its own. Of the capture that followed it (the next capture_baseline that ended; when
    several designs committed tests before one did, that capture is the capture of each of them)
    the call's row holds the baseline it saved (``baseline``), how many selected leaves that
    baseline leaves without a valid test (``missing_leaves``) and, where the capture took designed
    files out again, how many, how many stay and why (``dropped``, _capture_after);
    ``recapture_owed`` is true while no capture followed.

    Each call that ended done left a record, in the order of the calls; no record names its
    call, so where the records and those calls do not pair one to one no call is given a record,
    rather than another call's. The newest MAX_ITEMS; [] for a job that never called it."""
    designed = designed or {}
    shown = len(designed.get("calls") or []) or (1 if designed.get("recorded") else 0)
    total = designed.get("calls_total") if type(designed.get("calls_total")) is int else shown
    ended = sum(op.get("tool") == "design_leaf_tests" and op.get("status") == "ok" and op.get("outcome") == "done"
                for op in history)
    skipped = total - shown if ended == total else None  # the records the summary leaves out, oldest first
    rows, done = [], 0
    for position, op in enumerate(history):
        if op.get("tool") != "design_leaf_tests" or op.get("status") == "running":
            continue
        params, result = (op.get(key) if isinstance(op.get(key), dict) else {} for key in ("params", "result"))
        outcome = _enum(op.get("outcome")) or _enum(op.get("status"))
        ref = op.get("ref") if isinstance(op.get("ref"), dict) else {}
        row = {"outcome": outcome, "status": _enum(op.get("status")),
               "leaves": _ids(params.get("leaves"), 10) if isinstance(params.get("leaves"), list) else None,
               "round": _number(ref.get("round"))}
        if outcome == "not_run" and _enum(result.get("reason")):
            row["reason"] = result["reason"]
        if result.get("plan_changed") is True:
            # It committed tests: the capture that follows saves the baseline with them and says how many leaves
            # still lack a valid test (or that the files were dropped with a changed original).
            row.update(_capture_after(history, position))
        if op.get("status") == "ok" and outcome == "done":
            if skipped is not None and done >= skipped:
                row["record"] = done - skipped
            done += 1
        row.update(_sessions(result))
        # What each leaf it gave a designer got (freeze._designed_leaves): tests accepted and pinned, rejections by code.
        leaves = [{"leaf": _ident(item.get("leaf")), "accepted": _number(item.get("accepted")) or 0,
                   "pinned": _number(item.get("pinned")) or 0, "rejected": _codes(item.get("rejected"))}
                  for item in _list(result.get("per_leaf"))[:10] if isinstance(item, dict) and _ident(item.get("leaf"))]
        if leaves:
            row["per_leaf"] = leaves
        rows.append(row)
    return rows[-MAX_ITEMS:]


def _capture_after(history, position):
    """What the capture that followed the design at ``position`` of the journal says of it, for
    that design's row (_design_calls): the first capture_baseline after it that ended. A design
    that committed more tests before a capture ended is paid by the same capture, so both rows
    read it. Until a capture ended the row says that one is owed. Where that capture took designed
    files out again, ``dropped`` counts what went (``tests``, ``performance``) and the designed tests
    that stay (``kept``, where some do), with why (``reason``, and ``also`` where files went for more
    than one cause: job_tools.freeze.DROPPED_FOR); a record that names no cause gives none."""
    for op in history[position + 1:]:
        result = op.get("result") if isinstance(op.get("result"), dict) else {}
        if op.get("tool") == "capture_baseline" and op.get("status") == "ok":
            dropped = result.get("designed_tests_dropped") if isinstance(result.get("designed_tests_dropped"), dict) else None
            return {"baseline": _enum(result.get("artifact")), "missing_leaves": _number(result.get("missing_leaves")),
                    **({"dropped": {**{key: dropped[key] for key in ("tests", "performance", "kept")
                                       if _number(dropped.get(key)) is not None},
                                    **({"reason": _enum(dropped.get("reason"))} if _enum(dropped.get("reason")) else {}),
                                    **({"also": also} if (also := [code for code in map(_enum, _list(dropped.get("also"))[:4])
                                                                  if code]) else {})}} if dropped else {})}
    return {"recapture_owed": True}


def _codes(value, limit=10):
    """A mapping of codes (a reason, a status) to counts, with its codes as enums: the first ``limit``."""
    return {_enum(key): count for key, count in list((value if isinstance(value, dict) else {}).items())[:limit]
            if _enum(key) and _number(count) is not None}


def _sessions(result):
    """A freeze step's agent sessions as its result counts them (freeze.sessions): started, completed and the
    others by how they ended; {} without any."""
    sessions = result.get("sessions") if isinstance(result.get("sessions"), dict) else None
    return {} if sessions is None else {"sessions": {"started": _number(sessions.get("started")) or 0,
                                                     "completed": _number(sessions.get("completed")) or 0,
                                                     "failed": _codes(sessions.get("failed"))}}


def _freeze_results(history):
    """What a controller job's freeze tools returned beyond their records (plan S7), for stage 03: the
    newest create_workspace's readiness verdict, the owner's leaf test policy and the steps of the freeze
    (``workspace``); the newest capture_baseline's verdict on the baseline it captured (``usability``:
    a usable oracle or not, its problems, the knockouts it did not evaluate, the leaves without a valid
    test, the docstring example cases it pins and, where the capture could not measure every file of the
    original into its fingerprint, how many it could not and that the baseline is captured again after
    a preparation); and the caps the seal found (``caps``,
    seal_contract's, acceptance.seal_caps). Enums, flags, counts, ids and the bounded problem texts of
    the tools only."""
    found = {}
    for op in history:
        result = op.get("result") if isinstance(op.get("result"), dict) else {}
        if op.get("status") != "ok":
            continue
        if op.get("tool") == "create_workspace" and "freeze_steps" in result:
            policy = result.get("leaf_test_policy") if isinstance(result.get("leaf_test_policy"), dict) else None
            found["workspace"] = {
                "readiness": _enum(result.get("readiness")),
                "readiness_issues": [_enum(code) for code in _list(result.get("readiness_issues")) if _enum(code)][:10],
                "freeze_steps": [_enum(name) for name in _list(result.get("freeze_steps")) if _enum(name)][:10],
                "leaf_test_policy": None if policy is None else {
                    **{key: policy[key] for key in ("design", "strict") if isinstance(policy.get(key), bool)},
                    **{key: _enum(policy[key]) for key in ("knockout_scope", "scenarios") if _enum(policy.get(key))}}}
        elif op.get("tool") == "capture_baseline" and "usable" in result:
            found["usability"] = {
                "usable": result["usable"] if isinstance(result["usable"], bool) else None,
                "problems": [_clip(problem, 300) for problem in _list(result.get("problems")) if _clip(problem, 300)][:5],
                "problems_total": len(_list(result.get("problems"))),
                "leaves_without_valid_test": _ids(result.get("leaves_without_valid_test"), 20),
                **{key: result[key] for key in ("knockouts_not_evaluated", "docstring_example_cases", "missing_leaves")
                   if _number(result.get(key)) is not None},
                # Files of the original the capture could not measure into its fingerprint (links out of the tree).
                **({"unmeasured": _unmeasured(result.get("unmeasured")),
                    "recapture_after_preparation": result.get("recapture_after_preparation") is True}
                   if result.get("fingerprint_complete") is False else {})}
        elif op.get("tool") == "seal_contract" and isinstance(result.get("caps"), list):
            found["caps"] = _caps(result["caps"])
    return found


def _unmeasured(value):
    """How many files of the original a capture could not measure into its fingerprint: its result
    counts them by reason code (a result names no file); a list of them counts as its length."""
    if isinstance(value, dict):
        return sum(count for count in value.values() if type(count) is int and count > 0)
    return len(value) if isinstance(value, list) else 0


def _step_progress(record):
    """How far a long step of a job has come, as its public record says while the step runs
    (``step_progress``, written without an event): the tool, the stage it is in (a capture's
    checks, then knockouts, then its scope baseline; a design's designers, trial, review ...), a
    design's round and, while its designers work, how many leaves they write tests for and in how many
    sessions (``leaves``, ``sessions``), and of the knockouts that run (a capture's, or those of a design's trial) the
    leaves, how many are done, the kills still to confirm, when the time they are given ends
    (``budget_ends``) and whether they run on a compute node,
    where only the leaves are known; and of a comparison's checks (``checks``, job_tools.verify._counting)
    how many there are, how many have their result, how many may run at once now and whether a compute
    node runs them, where only their number is known. None when no step reports any. Enums, numbers and that one time only."""
    progress = record.get("step_progress") if isinstance(record, dict) else None
    if not isinstance(progress, dict) or not _enum(progress.get("tool")):
        return None
    knockouts = progress.get("knockouts") if isinstance(progress.get("knockouts"), dict) else None
    checks = progress.get("checks") if isinstance(progress.get("checks"), dict) else None
    return {"tool": progress["tool"], **({"stage": progress["stage"]} if _enum(progress.get("stage")) else {}),
            **({"round": progress["round"]} if _number(progress.get("round")) is not None else {}),
            # A design's designers: how many leaves the round writes tests for and in how many sessions (a session
            # that waits for a free slot has no record yet, so the sessions the page lists may be fewer).
            **({key: progress[key] for key in ("leaves", "sessions") if _number(progress.get(key)) is not None}
               if progress["tool"] == "design_leaf_tests" else {}),
            **({"knockouts": {**{key: knockouts[key] for key in ("leaves", "leaves_done", "kills_to_confirm")
                                 if _number(knockouts.get(key)) is not None},
                              **{key: knockouts[key] for key in ("pairs", "place") if _enum(knockouts.get(key))},
                              # When the time the knockouts are given ends (leaf_test_validity._ends): a time, or nothing.
                              **({"budget_ends": ends.isoformat()} if (ends := run_flow._time(knockouts.get("budget_ends"))) else {})}}
               if knockouts else {}),
            **({"checks": {**{key: checks[key] for key in ("total", "done", "at_once") if _number(checks.get(key)) is not None},
                           **({"place": checks["place"]} if _enum(checks.get("place")) else {})}}
               if checks else {})}


def _caps(caps):
    """Caps of a delivery's status (acceptance.seal_caps, a controller's context's caps) for the page: each
    one's gap and reason with what it is about: checks or steps by alias, capabilities by id, issue codes,
    counts of tests and cases, and the problems of a baseline that is no usable oracle (the tool's bounded
    texts, clipped again)."""
    rows = []
    for cap in _list(caps)[:20]:
        if not isinstance(cap, dict) or not _enum(cap.get("gap")):
            continue
        rows.append({"gap": cap["gap"], "reason": _enum(cap.get("reason")),
                     **{key: [_enum(value) for value in _list(cap[key]) if _enum(value)][:20]
                        for key in ("checks", "steps", "issues") if _list(cap.get(key))},
                     **({"capabilities": _ids(cap["capabilities"], 20)} if _list(cap.get("capabilities")) else {}),
                     **({"problems": [_clip(problem, 300) for problem in _list(cap["problems"]) if _clip(problem, 300)][:5]}
                        if _list(cap.get("problems")) else {}),
                     **{key: cap[key] for key in ("tests", "cases") if _number(cap.get(key)) is not None}})
    return rows


def _designed_tests(job_dir):
    """The job's test design for stage 03 (_design_summary). ``recorded`` is false while a design has
    started (its directory exists) and left no record: it is running, or it stopped before it
    could write one. None for a job that started no design."""
    summary = _cached(job_dir / "designed-tests.json", _design_summary)
    return summary if summary is not None else {"recorded": False} if (job_dir / "design").is_dir() else None


MAX_DESIGN_SESSIONS = 60  # the designer sessions of a design the page draws: the newest rounds' first


def _design_sessions(job_dir, plan, history, running):
    """The designer sessions of the job's newest test design (the newest design_leaf_tests that started),
    which the page draws one under the other, since those of a round work at the same time:
    ``operation`` (the call's id) and ``sessions``, one entry a session, by round and name: the ``leaf`` it designs tests for (a capability id), its ``round`` and ``batch``, its
    ``state`` (``running`` from when its request was saved until its runner's record is, ``ended`` after,
    ``unknown`` for one without that record in a design that no longer runs) and how it ended
    (``status``: the record's). A session whose first designer left files that a second one finished is
    one entry, ended when the second one is, with the second one's status.

    Read from the names of the sessions' own records (leaf_test_design.session_directories), whether a
    record is there and, of a runner's record, its status alone: no prompt, no answer and no path. A
    session whose request is older than the design is an earlier design's and is left out. ``running``: whether a worker runs
    the job. None for a job whose journal holds no design that started, or whose design has no session
    yet (a session that waits for a free slot has no record: the step's own progress counts it)."""
    from .job_tools import operation_id
    from .leaf_test_design import session_directories
    from .strategies.controller import UNRUN
    ops = [op for op in history if op.get("tool") == "design_leaf_tests" and op.get("status") not in UNRUN]
    began = run_flow._time(ops[-1].get("started_at")) if ops else None
    if began is None:
        return None
    live = running and ops[-1].get("status") == "running"
    leaves = [node.get("id") for node in _list(plan.get("capabilities")) if isinstance(node, dict)]
    rows = []
    for number, leaf, batch, runners in session_directories(Path(job_dir) / "design", leaves):
        try:
            after = (runners[0] / "request.json").stat().st_mtime - began.timestamp()
        except OSError:
            continue  # its workspace is being made: no request yet
        if after < -2 or not _ident(leaf):  # saved before this design began: an earlier design's
            continue
        status, ended = None, False
        try:
            receipts = [_cached(runner / "run.json", _maybe) for runner in runners]
            if all(isinstance(receipt, dict) for receipt in receipts):
                status, ended = _enum(receipts[-1].get("status")), True
        except (OSError, ValueError):
            pass  # a record that cannot be read just now: the session is shown as it was a moment ago
        rows.append({"leaf": leaf, "round": number, "batch": batch,
                     "state": "ended" if ended else "running" if live else "unknown", "status": status})
    if not rows:
        return None
    return {"operation": _enum(operation_id(ops[-1])), "sessions": rows[-MAX_DESIGN_SESSIONS:]}


def _owed(config, job_dir):
    """A function that gives a candidate's comparison (``_performance_summary``'s answer) with the gap it
    leaves, where it decided nothing (``gap``: performance_evidence.gap for a record that measured nothing,
    which the job's contract alone decides): None where none of the project's claims was owed a measurement,
    so that the page draws such a candidate's step as it draws the delivery's, neither done nor a gap. A
    comparison that ran is left as it is, read by its status; so is every summary of a job that does not
    measure. The contract is read once, for the first summary that needs it."""
    asked = []

    def with_gap(summary):
        if not summary or summary.get("status") not in ("no_criteria", "not_measured") or not performance.measures(config):
            return summary
        if not asked:  # (a contract that is not there or cannot be read is one that owes: performance_evidence.gap)
            asked.append(performance_evidence.gap({**config, "job_dir": str(job_dir)}, {"status": "no_criteria"}))
        return {**summary, "gap": asked[0]}
    return with_gap


def _performance_summary(path):
    """One candidate's comparison with the original on the frozen performance benchmarks (the owner's
    record, attempts/<n>/performance.json or the ledger's artifact) as the page shows it: the status
    and the counts (performance_evidence.attempt_summary). The record names every benchmark with
    its file, its function and its designer's sentence and keeps every sample; none of that is read."""
    return performance_evidence.attempt_summary(_maybe(path))


def _earlier(plan, config=None):
    """Whether a job's plan or configuration is an earlier version's (knowledge.earlier_version: test
    facts in the plan, the source_reference setting or the facts switch in the configuration)."""
    from .knowledge import earlier_version
    return earlier_version(plan, config if isinstance(config, dict) else None) is not None


def _job_progress(job_dir, config, journal=None, *, running=True, status=None):
    """Fine-grained, sanitized progress from the job's private records (numbers and enums only).
    ``journal``: the job's journal entries when the caller has read them already. ``running``:
    whether a worker runs the job now, whose launch window (deadline_epoch) then counts down.
    ``status``: the job's public status, which says whether a controller round's delegation to the
    mainline still goes on (run_flow.delegations; None: as far as the journal tells).

    A job with performance acceptance on (performance.enabled) also has, per attempt, the summary
    of its comparison with the original once that was made, the performance repairs it spent
    among its counters and the owner's tolerance and repair limit among its limits; and there
    ``not_declared`` where its project declares no performance (performance.undeclared), so that no
    candidate of it is ever measured and the page's gate waits for no comparison. Any other job
    has none of these keys."""
    job_dir = Path(job_dir)
    preparation = _maybe(job_dir / "preparation.json")
    readiness = _maybe(job_dir / "execution-readiness.json")
    baseline = _maybe(job_dir / "baseline-result.json")
    authoring = _maybe(job_dir / "rewrite-state.json")
    bundle = _maybe(job_dir / "bundle-receipt.json")
    checkpoint = _maybe(job_dir / "checkpoint.json")
    plan = _cached(job_dir / "plan.json", _maybe) or {}
    def summary(path):  # cached: each report may be 10 MB
        try:
            return _verification_summary(_comparison(path), plan)
        except RecordTooLarge as error:  # the file's name says whether it is a screen's
            return _unread_summary(error, "targeted" if path.name.startswith("targeted-") else "full")
    coverage = (readiness or {}).get("coverage") or {}
    leaf_tests = (baseline or {}).get("leaf_coverage") or {}
    # The behavior checks the baseline ran: a count check of the plan (capabilities.count_checks) ran with them
    # and is none of them, so it is in none of these numbers.
    from .capabilities import count_checks
    counted = count_checks((plan.get("manifest") or {}).get("checks") or [])
    observed = [check for check in (baseline or {}).get("checks") or []
                if isinstance(check, dict) and check.get("name") not in counted]
    statuses = [check.get("status") for check in observed]
    freeze = {
        "worktree": (job_dir / "worktree").is_dir(),
        "prepare": None if preparation is None else {"passed": preparation.get("all_passed") is True,
                                                     "count": len(preparation.get("results") or [])},
        "readiness": None if readiness is None else {
            "status": _enum(readiness.get("status")), "issues": len(readiness.get("issues") or []),
            **{key: len(coverage.get(key) or []) for key in ("selected_source_leaves", "covered_source_leaves",
                "uncovered_source_leaves", "output_contract_checks", "usable_checks", "mixed_checks", "retired_checks")}},
        "baseline": None if baseline is None else {
            "status": _enum(baseline.get("verification_status")),
            # Anything but passed or not run (failed, errored, timed out ...) is a failing original.
            "checks": {"passed": statuses.count("passed"), "not_run": statuses.count("not_run"),
                       "failed": len(statuses) - statuses.count("passed") - statuses.count("not_run")},
            "total": len(baseline.get("checks") or []) if not counted else len(observed)},
        "authoring": None if authoring is None else {
            key: authoring.get(key) is True for key in (
                "original_tests_copied_to_authoring", "original_history_copied_to_authoring",
                "fresh_agent_context_required")} | {"protected_files": len(authoring.get("protected_files") or [])}
            | _source_reference(job_dir),
        "leaf_tests": None if not leaf_tests else {
            "status": _enum(leaf_tests.get("status")),
            **{key: len(_list(leaf_tests.get(key))) for key in ("valid", "missing", "exempted")},
            "missing_ids": _ids(leaf_tests.get("missing"), 20)},
        "designed_tests": _designed_tests(job_dir),
        "bundle": None if bundle is None else _enum(bundle.get("status")),
        "checkpoint": None if checkpoint is None else {"phase": _enum(checkpoint.get("phase")),
                                                       "attempt": _number(checkpoint.get("attempt"))},
    }
    from .job_tools import _operations, ledger, read_journal
    journal = read_journal(job_dir) if journal is None else journal
    if ledger.enabled(config):
        # A controller job may design again before its seal: every call, with why one did not run; and what its
        # freeze tools returned beyond their records.
        session = max((entry.get("session", 0) for entry in journal if entry.get("kind") == "session"), default=0)
        history = _operations(journal, session)
        freeze["design_calls"] = _design_calls(history, freeze["designed_tests"])
        freeze.update(_freeze_results(history))
        # The designer sessions of the newest design, which work at the same time (one a leaf): the flow draws
        # them under the design's step and the function graph marks their leaves.
        designers = _design_sessions(job_dir, plan, history, running)
        if designers:
            freeze["design_sessions"] = designers
    # The job's scope baseline, where its freeze made one (a controller job whose selection removes source). Not
    # the draft job's of a pair: it has a record of its own, and the page shows the main job's (run_flow.draft_flow
    # reads none). A record that could not be read just now is asked for again at the next poll.
    if not (isinstance(config.get("pair"), dict) and config["pair"].get("role") == "draft"):
        from .scope_baseline import RECORD as SCOPE_BASELINE
        try:
            scoped = _cached(job_dir / SCOPE_BASELINE, _scope_baseline_record)
        except OSError:
            scoped = None
        if scoped:
            freeze["scope_baseline"] = scoped
    attempts = []
    root = job_dir / "attempts"
    numbers = sorted(int(path.name) for path in root.iterdir() if path.name.isdigit()) if root.is_dir() else []
    owed = _owed(config, job_dir)  # a comparison that decided nothing: whether anything was owed a measurement
    for number in numbers[-40:]:
        directory = root / str(number)
        runner = _maybe(directory / "runner.json") or {}
        integration = _maybe(directory / "rewrite-integration.json") or {}
        candidate = _maybe(directory / "candidate.json") or {}
        checks = _maybe(directory / "candidate-checks.json")
        installation = _maybe(directory / "installation.json")
        repair = _maybe(directory / "repair.json")
        measured = owed(_cached(directory / "performance.json", _performance_summary))
        attempts.append({
            "n": number, "mode": _enum(runner.get("phase")), "runner_invoked": runner.get("runner_invoked") is not False,
            "adopted": runner.get("source") == "workspace",
            "exit_code": _number(runner.get("exit_code")), "duration": _number(runner.get("duration_seconds")),
            "generated": _number(integration.get("generated_files")), "preserved": _number(integration.get("preserved_verifier_files")),
            "head": (candidate.get("git_head") or "")[:10] if isinstance(candidate.get("git_head"), str) else None,
            "candidate_checks": None if checks is None else {"passed": checks.get("all_passed") is True,
                                                             "count": len(checks.get("results") or [])},
            "screen": _cached(directory / "targeted-verification.json", summary),
            "verification": _cached(directory / "verification.json", summary),
            "installation": None if installation is None else {
                "status": _enum(installation.get("status")),
                "passed": sum(1 for result in installation.get("results") or [] if isinstance(result, dict)
                              and result.get("status") == "passed"),
                "total": len(installation.get("results") or [])},
            "decision": None if repair is None else {
                "next_action": _enum(repair.get("next_action")), "reason": _enum(repair.get("reason")),
                "behavior_accepted": repair.get("behavior_accepted") is True, "unsafe": repair.get("unsafe") is True,
                "failed_capabilities": [value for value in repair.get("failed_capabilities") or [] if _enum(value, 100)][:50],
                "failed_checks": len(repair.get("failed_checks") or []),
                "unverified_checks": len(repair.get("unverified_checks") or [])},
            # Only compare_performance writes the record, and only for a job that has the switch on.
            **({"performance": measured} if measured else {}),
        })
    progress = _maybe(job_dir / "rewrite-progress.json") or {}
    accepted = progress.get("accepted") if isinstance(progress.get("accepted"), dict) else {}
    switched = performance.settings(config)  # None for a job without performance acceptance
    return {
        "freeze": freeze, "attempts": attempts,
        "counters": {key: _number(progress.get(key)) for key in ("author_attempts", "repair_attempts",
                                                                 "optimization_attempts", "restorations")}
                    | {"phase": _enum(progress.get("phase")), "accepted_attempt": _number(accepted.get("attempt")),
                       "accepted_tokens": _number(accepted.get("tokens")), "workspace_calls": _workspace_calls(job_dir)}
                    # The progress has no such key until the first performance repair: none is spent yet.
                    | ({"performance_repair_attempts": _number(progress.get("performance_repair_attempts")) or 0} if switched else {})
                    | _usage(job_dir) | _draft_usage(job_dir, config),
        # A job an earlier version ran (test facts in its plan, the source_reference setting, the switch for
        # writing facts): the page words what it shows as this version does, so it says whose the job is.
        **({"earlier_version": True} if _earlier(plan, config) else {}),
        "limits": {"max_attempts": _number(config.get("max_attempts")),
                   "max_optimization_attempts": _number(config.get("max_optimization_attempts")),
                   "runner_timeout": _number(config.get("runner_timeout")), "job_timeout": _number(config.get("job_timeout")),
                   "max_total_tokens": _number(config.get("max_total_tokens")),
                   # Each launch has its own window; time spent cancelled or paused is not charged, so
                   # the window of a job no worker runs closes without counting (none is shown).
                   "deadline_epoch": _number(config.get("deadline_epoch")) if running else None,
                   "installation_configured": bool(config.get("installation_checks")),
                   "prepare_configured": bool(config.get("prepare_checks")),
                   "candidate_checks_configured": bool(config.get("candidate_checks")),
                   "publish_remote": bool(config.get("publish_remote")),
                   "report_repository": bool(config.get("report_repository")),
                   **({"performance": {**{key: _number(switched.get(key)) for key in ("tolerance_percent", "max_repairs")},
                                       # The project declares no performance: nothing is measured, and nothing is held.
                                       **({"not_declared": True} if performance.undeclared(config) else {})}}
                      if switched else {})},
        "unresolved": _unresolved(job_dir),
        # The scope check of the selection the job was submitted with, when its review asked for one.
        **({"scope_check": checked} if (checked := _scope_record(job_dir / "scope-check.json")) else {}),
        "export": _export(job_dir),
        # The report the job generated can be read at this page (its route here; the page links it, see _report_site).
        **({"report": {"route": REPORT_ROUTE}} if _report_site(job_dir) else {}),
        "strategy": _strategy(journal, config),
        **({"quality": quality} if (quality := _quality(job_dir)) else {}),
        **({"ledger": _ledger(job_dir, config, journal, plan, checkpoint=checkpoint, status=status)}
           if ledger.enabled(config) else {}),
    }


def _workspace_calls(job_dir):
    """Author calls made in implementation workspaces (each is one of the job's author attempts)."""
    root = job_dir / "implementation-workspaces"
    records = [_maybe(path / "record.json") for path in sorted(root.iterdir())[:100]] if root.is_dir() else []
    return sum(len(record.get("calls") or []) for record in records if isinstance(record, dict))


def _usage(job_dir):
    """The tokens the job's authors reported having used, as one total; absent while no call has
    reported any. (A controller's own total is part of the strategy summary: _strategy.)"""
    from .execution import author_usage
    try:
        reported = [item["tokens"] for item in author_usage(job_dir) if type(item.get("tokens")) is int]
    except (OSError, ValueError):
        reported = []
    return {"author_tokens": sum(reported)} if reported else {}


def _draft_usage(job_dir, config):
    """For the main job of a pair: the tokens its draft job's authors reported (``draft_author_tokens``)
    and those of its controller's rounds (``draft_controller_tokens``; a draft job holds rounds in
    parallel mode only), which the owner's token limit counts with the main job's own, imported or
    not (execution._tokens_used); absent in any other job, and each while the draft job has reported
    none. The draft job is read where the page reads it (_draft_view): beside the main job."""
    from . import pair
    if pair.role(config) != "main":
        return {}
    from .job_tools import read_journal
    other = Path(job_dir).parent / str(pair.partner(config)["job_id"])
    found = _usage(other)
    try:
        rounds = [tokens for tokens in ((entry.get("result") or {}).get("tokens") for entry in read_journal(other)
                                        if entry.get("kind") == "decision") if type(tokens) is int]
    except (OSError, ValueError):
        rounds = []
    return {**({"draft_author_tokens": found["author_tokens"]} if found else {}),
            **({"draft_controller_tokens": sum(rounds)} if rounds else {})}


def _quality(job_dir):
    """What a delivery's size is without Python comments and docstrings, beside its total, and how
    much of the delivered public surface is documented (the owner's code-quality.json, written at
    delivery; numbers only). None before a delivery, or when it could not be measured."""
    record = _maybe(job_dir / "code-quality.json")
    if not isinstance(record, dict) or record.get("status") != "measured":
        return None
    delivered, parts = record.get("delivered") or {}, (record.get("delivered") or {}).get("composition") or {}
    code = [delivered.get("total_tokens"), parts.get("python_comment_tokens"), parts.get("python_docstring_tokens")]
    if not all(type(value) is int for value in code):
        return None
    summary = record.get("summary") or {}
    return {"code_tokens": code[0] - code[1] - code[2],
            "code_retained_percent": _number(summary.get("undocumented_retained_percent")),
            "documented_percent": _number((summary.get("documented_percent") or {}).get("delivered"))}


def _strategy(journal, config):
    """The job's strategy and its controller rounds (enums and counts, from the job's journal)."""
    from .strategies import public_summary
    summary = public_summary(config, journal)
    if summary["name"] != "controller":
        return {"name": _enum(summary["name"])}
    return {"name": "controller",
            **{key: _number(summary.get(key)) for key in ("max_rounds", "rounds", "applied", "calls", "fixed_steps",
                                                          "tokens", "cached_input_tokens", "seconds")},
            "decisions": [{"round": _number(item["round"]), "outcome": _enum(item["outcome"]),
                           "tools": [tool for tool in item["tools"] if _enum(tool)]} for item in summary["decisions"]][-20:]}


EVIDENCE = ("verification", "checks", "installation")  # what a candidate row shows, newest of each kind
MAX_CANDIDATES, MAX_ROUNDS, MAX_OPEN = 40, 20, 20


def _ledger(job_dir, config, journal, plan, *, checkpoint=None, status=None):
    """A controller job's run ledger for the page: the state head, its candidates, each controller
    round's calls, the operations that started and have not ended, the questions and revision
    requests that wait for the owner, the checks the controller flagged as over-constraining
    (job_tools.manage.flag_check: no verdict changes, the owner judges them) and the deliveries
    that deliver(require) held back (``held``); where the job stood against delivery as the newest
    round's context said it (``acceptance``, with that round) and the caps that context showed
    (``caps``); and while its owner's parallel mode is on, its parallel groups (``groups``, see
    _groups) and the dependency layers of the selection's scopes with the calls that wrote them
    (``layers``, see _layers).

    Ids, enums, counts and bounded reasons only, and the generated paths a merge reports. Records
    are read as the page reads every record: a corrupt one surfaces. Verifying their digests is the
    tools' business; an artifact is never rewritten, so a large report is summarized once.
    ``checkpoint`` (checkpoint.json, read when not given) names the current candidate's files,
    ``status`` is the job's public status (see _job_progress)."""
    from .job_tools import OWNER, _operations, ledger
    progress = _maybe(job_dir / "rewrite-progress.json") or {}
    run = ledger.head(progress)
    session = max((entry.get("session", 0) for entry in journal if entry.get("kind") == "session"), default=0)
    history = _operations(journal, session)  # each operation once; running or interrupted by its start line
    rounds, chosen = _controller_rounds(journal, history, status, config, job_dir)
    selected = run["selected"] if isinstance(run.get("selected"), dict) else None
    # Where the job stood against delivery, and the caps, as the newest round's context said them.
    contexts = {item["round"]: item.pop("context") for item in rounds if "context" in item}
    seen = contexts[max(contexts)] if contexts else None
    checkpoint = _maybe(job_dir / "checkpoint.json") if checkpoint is None else checkpoint
    questions = _maybe(job_dir / "clarifications.json") or {}
    # A revision request is pending until an authorization follows it (one proposed earlier names
    # an owner revision that is no longer the job's, so it can no longer be granted either).
    authorized = max((line.get("seq", 0) for line in journal if line.get("kind") == OWNER and line.get("tool") == "authorize"),
                     default=0)
    requests = [reference["id"] for op in history if op.get("seq", 0) > authorized
                for reference in op.get("artifacts") or [] if reference.get("kind") == "revision_request"]
    awaiting = run["awaiting"] if isinstance(run.get("awaiting"), dict) else {}
    artifact = lambda identifier: _cached(job_dir / ledger.ROOT / (identifier + ".json"), _maybe) or {}
    candidates = _candidates(job_dir, config, plan, history, progress, checkpoint)
    layers = _layers(job_dir, config, history, progress)
    # A job whose owner switched the parallel mode on does not write those scopes layer by layer, unless the mode
    # keeps the layers (strategies.advice._by_layer, _waves): its mainline writes them at once, in one group or
    # two, and its controller may choose another order. The layers then say what builds on what and not the
    # order of the writing, and the page says so by this (``first_in_groups``; no other job's record has the key).
    from .job_tools import parallel_mode
    mode = parallel_mode(config)
    grouped = bool(layers) and mode is not None and not mode.get("layers", True)
    groups = _groups(job_dir, config, history, candidates, run.get("candidate"), layers)
    return {
        "head": {"candidate": _enum(run.get("candidate")), "delivered": run.get("delivered") is True,
                 # A delivery that selected the current candidate itself says so (by "deliver").
                 "selected": selected and {"id": _enum(selected.get("id")), "reason": _clip(selected.get("reason"), 300),
                                           **({"by": _enum(selected["by"])} if _enum(selected.get("by")) else {})},
                 **{key: _enum(run.get(key)) for key in ("contract", "requirements_contract", "owner_revision")},
                 # The candidate's and the original's environment revisions, 0 until one is prepared.
                 **{key: _number(run.get(key, 0)) for key in ("environment_revision", "original_environment_revision")}},
        "candidates": candidates,
        "rounds": rounds[-MAX_ROUNDS:],
        "operations": [{"id": _enum(op.get("id")), "tool": _enum(op.get("tool")), "status": op["status"],
                        "caller": _enum(op.get("caller")), "background": op.get("background") is True
                        or chosen.get(_ref(op), {}).get("background") is True}
                       for op in history if op.get("status") in {"running", "interrupted"}][-MAX_OPEN:],
        "questions": [{"id": _enum(key), "question": _clip(item.get("question"), 300), "waiting": item.get("waiting") is True}
                      for key, item in questions.items() if isinstance(item, dict) and item.get("answer") is None][-MAX_OPEN:],
        "revisions": [{"id": _enum(identifier), "waiting": awaiting.get("id") == identifier,
                       "reason": _clip((artifact(identifier).get("revision") or {}).get("reason"), 300)}
                      for identifier in requests][-MAX_OPEN:],
        # Each with the ledger artifacts the controller cited for it, which its owner can look up.
        "flagged_checks": [{"check": _enum(item.get("check")), "reason": _clip(item.get("reason"), 300),
                            "evidence": [_enum(value) for value in _list(item.get("evidence")) if _enum(value)][:10]}
                           for item in _flagged(job_dir)][-MAX_OPEN:],
        "held": _held(history),
        **({"acceptance": {"round": max(contexts), **seen["acceptance"]}} if seen and seen.get("acceptance") else {}),
        **({"caps": seen["caps"]} if seen and "caps" in seen else {}),
        **({"groups": groups} if groups else {}),
        **({"layers": layers} if layers else {}),
        **({"first_in_groups": True} if grouped else {}),
        **({"writes": written} if (written := _call_writes(job_dir, history)) else {}),
    }


MAX_GROUPS, MAX_PATHS = 10, 20  # the newest parallel groups shown, each with every request (20 at most); a merge's paths
MAX_CALL_WRITES = 40  # the newest single author calls whose capabilities the page is told


def _call_writes(job_dir, history):
    """What each author call of the job that runs by itself works on (run_agent), by the call's operation
    id: {operation id: [capability ids]} (the newest MAX_CALL_WRITES calls that say any, of each at most
    MAX_SCOPE_CAPABILITIES ids). A call for a ``scope`` works on that scope's capabilities, as the job's plan
    holds its scopes (scopes.partition); one that names ``capabilities`` works on those of them the plan
    holds. Nothing a call says reaches the page but an id of the plan. The function graph marks them while
    such a call runs, as it marks what a parallel group's authors write (see _groups): before, a job that
    wrote its scopes one after another said nothing on the graph of what its author worked on."""
    from .job_tools import operation_id
    members, known, found = None, set(), {}
    for op in history:
        params = op.get("params") if isinstance(op.get("params"), dict) else {}
        scope, named = params.get("scope"), params.get("capabilities")
        if op.get("tool") != "run_agent" or not (isinstance(scope, str) or isinstance(named, list)):
            continue
        if members is None:
            members = (_cached(Path(job_dir) / "plan.json", _partition) or {}).get("members") or {}
            known = {value for values in members.values() for value in values}
        identifier = _enum(operation_id(op)) if op.get("id") or "seq" in op else None
        written = (_ids(members.get(scope), MAX_SCOPE_CAPABILITIES) if isinstance(scope, str) and scope in members
                   else [value for value in _ids(named) if value in known][:MAX_SCOPE_CAPABILITIES])
        if identifier and written:
            found[identifier] = written
    return dict(list(found.items())[-MAX_CALL_WRITES:])
WORKSPACES, WORKSPACE_ID = "implementation-workspaces", re.compile(r"workspace-[0-9a-f]{12}\Z")  # job_tools.workspaces'
CHANGES = ("added", "modified", "removed")  # what an author call's changes count


def _partition(path):
    """The scopes of the plan at ``path`` (scopes.partition), their dependency layers (scopes.layers) and
    the capabilities each holds: {"scopes": [ids], "layers": [[ids], ...], "members": {scope id:
    [capability ids]}}; None for a plan they cannot be read from, and for one that states a rule of
    the cut this version does not have (scopes.UnknownRule): the page acts on nothing and shows
    such a job without layers; the job itself is refused before it takes a step."""
    from . import scopes
    try:
        found = scopes.partition(_maybe(path))
        return {"scopes": [scope["id"] for scope in found], "layers": scopes.layers(found),
                "members": {scope["id"]: list(scope["capabilities"]) for scope in found}}
    except (AttributeError, KeyError, TypeError, ValueError, scopes.UnknownRule):
        return None


def _layers(job_dir, config, history, progress=None):
    """For a controller job whose selection is in two scopes or more (job_tools.layering: the mainline
    writes such a first implementation layer by layer, or, with the owner's parallel mode on and its
    layers not kept, in one group or two, strategies.advice._waves; _ledger says which): the
    scopes in their dependency layers (scopes.layers over scopes.partition), first to last, each with the
    implementation calls that wrote its scopes (run_flow.implemented: run_agent for a scope, a split
    group of implement requests that each name a scope; the newest five) and its state. A scope is
    written once a call for it ended with its author completed and a candidate holds what it wrote, as
    the parallel mainline reads its layers (strategies.advice._authored): run_agent completed, until a
    save of its drafts (they may be those of several calls) is refused or a restore, a merge, a
    selection or a split put other files in their place before a save; or the split's request for it
    completed, was saved and kept every path it changed in the candidate the split's merge made (a
    request that lost one to an earlier request, its rerun, is not, until a later call writes the scope
    again; nor is any request of a split whose merge made no candidate). A save or a split whose line
    did not return but that sealed its candidate before its worker died is read as one that returned
    (advice.sealed_saves, advice._sealed_split: the records the state head in ``progress`` names), and
    a split built on another candidate than the one the job held does not hold what a later candidate
    added: such a scope is a gap again until a call writes it again. The newest call for a scope
    decides, but for a save that takes the drafts of a completed call for it. In the main job of a pair
    the import of its draft job's files is such a call for every scope the draft job wrote, read as the
    mainline reads its line (advice._imported: the result the call returned, or the record the job
    sealed for a call whose worker died after it): the scopes are written where the import made the
    job's candidate, and a gap where integration refused the files, which then stay as drafts that no
    candidate holds; an import that found no draft is no call, and the job's own calls fill the layers.
    A layer is done when each of its scopes is written, active while a call for one runs, pending
    before any call, a gap otherwise. None for a fixed job, or with fewer than two scopes."""
    from types import SimpleNamespace
    from .job_tools import layering, ledger, operation_id
    from .strategies import advice
    from .strategies.controller import UNRUN
    job_dir, progress = Path(job_dir), progress or {}
    found = _cached(job_dir / "plan.json", _partition) if layering(config) else None
    if not found or len(found["scopes"]) < 2:
        return None
    sealed = advice.sealed_saves(history, progress, lambda item: (
        _cached(job_dir / ledger.ROOT / (item["id"] + ".json"), _maybe) or {}).get("made"))
    # scope -> the state the newest call for it left; scope -> the calls that wrote it; the scopes of the completed
    # run_agent calls whose drafts no save has taken yet; candidate id -> the scopes written into it.
    written, calls, waiting, holds = {}, {}, [], {}
    for position, op in enumerate(history):
        tool, status = op.get("tool"), op.get("status")
        if status in UNRUN:
            continue
        params = op.get("params") if isinstance(op.get("params"), dict) else {}
        result = op.get("result") if isinstance(op.get("result"), dict) else {}
        if tool == "import_draft":
            try:
                taken = advice._imported(SimpleNamespace(config=config, history=history, progress=progress,
                                                         job_dir=job_dir), op)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                taken = {}
            if taken.get("outcome") in ("imported", "rejected"):
                # The draft job's files took the place of the drafts, and the import is the call that left them:
                # shown with how it ended, which a line that did not return does not say.
                took = taken["outcome"] == "imported"
                draft = taken.get("draft") if isinstance(taken.get("draft"), dict) else {}
                written.update(dict.fromkeys(waiting, "gap"))
                waiting = []
                for scope in _list(draft.get("scopes")):
                    if isinstance(scope, str):
                        written[scope] = "done" if took else "gap"
                        calls.setdefault(scope, []).append({**op, "outcome": taken["outcome"]})
                if took:
                    holds[_enum(taken.get("candidate_id"))] = {scope for scope, state in written.items() if state == "done"}
            continue
        split = tool == "run_parallel_agents" and params.get("group") == "split"
        returned = status == "ok"
        if split and status not in ("ok", "running"):
            try:  # a merge it sealed before its worker died, as the parallel mainline reads one
                state = SimpleNamespace(history=history, progress=progress, job_dir=job_dir)
                sealed_split = advice._sealed_split(state, op, len(_list(params.get("requests"))))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                sealed_split = None
            result, returned = (sealed_split, True) if sealed_split else (result, False)
        saved = tool == "save_candidate" and (status == "ok" or position in sealed)
        if saved or status != "running" and (tool in run_flow.REPLACING or split):
            # A save takes the drafts those calls left (refused, no candidate holds them); a restore, a merge, a
            # selection or a split that ran put other files in their place.
            done = saved and (status != "ok" or op.get("outcome") == "done")
            written.update(dict.fromkeys(waiting, "done" if done else "gap"))
            waiting = []
            if done:
                holds[_enum(result.get("candidate_id")) or sealed.get(position)] = {
                    scope for scope, state in written.items() if state == "done"}
        names = run_flow.implemented(tool, params)
        entries = {entry.get("request"): entry for entry in _list(result.get("requests")) if isinstance(entry, dict)}
        lost = {number for number in _list(result.get("rerun")) if type(number) is int}
        merged = _enum(result.get("candidate_id")) is not None  # the split's merge made its candidate
        if split and merged and params.get("base") is not None and params["base"] != op.get("candidate"):
            # Built on another candidate than the one the job held: its candidate holds what base held, never what a
            # later candidate added.
            written.update({scope: "gap" for scope, state in written.items()
                            if state == "done" and scope not in holds.get(params["base"], ())})
        for number, scope in enumerate(names, 1):
            entry = entries.get(number) or {}
            done = returned and (op.get("outcome") == "completed" if tool == "run_agent" else
                                 merged and entry.get("status") == "completed" and bool(entry.get("candidate_id"))
                                 and number not in lost)
            if done and tool == "run_agent":
                waiting.append(scope)
            written[scope] = "active" if status == "running" else "done" if done else "gap"
            calls.setdefault(scope, []).append(op)
        if split and merged:
            holds[result["candidate_id"]] = {scope for scope, state in written.items() if state == "done"}
    layers = []
    for number, names in enumerate(found["layers"], 1):
        states = [written.get(scope) for scope in names]
        ops = sorted({operation_id(op): op for scope in names for op in calls.get(scope, [])}.values(), key=lambda op: op.get("seq", 0))
        layers.append({"number": number, "scopes": [_enum(scope) for scope in names],
                       "state": "done" if all(state == "done" for state in states) else "active" if "active" in states
                       else "pending" if not any(states) else "gap",
                       "calls": [{"id": _enum(operation_id(op)), "tool": _enum(op.get("tool")), "status": _enum(op.get("status")),
                                  "outcome": _enum(op.get("outcome"))} for op in ops[-5:]]})
    return layers


def _origins(history, candidates):
    """Each candidate's predecessor, by id: the candidate a restore (or a selection's) restored, the current
    candidate an author's drafts were saved over (what save_candidate ran on), and the base a split merged
    its requests' files over. A merge of chosen parts, a workspace's drafts and a first candidate have none."""
    parent = {row["id"]: row["made"].get("restored_from") for row in candidates if row["made"].get("by") == "restore"}
    for op in history:
        result = op.get("result") if isinstance(op.get("result"), dict) else {}
        if op.get("status") != "ok":
            continue
        if op.get("tool") == "save_candidate":
            parent.update({item["id"]: op.get("candidate") for item in op.get("artifacts") or []
                           if isinstance(item, dict) and item.get("kind") == "candidate"})
        if op.get("tool") == "run_parallel_agents" and _enum(result.get("candidate_id")):
            parent[result["candidate_id"]] = result.get("base")
    return parent


def _reaches(start, targets, parent):
    """The first of ``targets`` that ``start`` is or comes from through ``parent`` (see _origins), or None."""
    seen = set()
    while start is not None and start not in seen:
        if start in targets:
            return start
        seen.add(start)
        start = parent.get(start)
    return None


def _groups(job_dir, config, history, candidates, current, layers=None):
    """The job's parallel groups (run_parallel_agents) that started, oldest first (the newest MAX_GROUPS),
    as the page's rewrite stage shows each: its operation, who chose it (its round, a step of the
    mainline a round delegated), split or speculate, its role and mode, the base its workspaces started
    from, how many of its authors ran at once (``width``: the owner's max_agents, at most one per
    request), its status and outcome, and whether it was given back (``counted`` false).

    ``requests``: one row per request, in order, with its scope and role, its session's state
    (``ended`` once its author returned; while the group runs ``running`` from when the runner opened
    the workspace's log to start its author, else ``waiting``: for a free slot, as at most max_agents
    run at once, or for the group to have made every workspace; ``unknown`` for one that never
    returned in a group that stopped), its author's status (completed, failed, rejected with why),
    exit code, the files it changed (added, modified, removed), the candidate its drafts were saved as
    (or not_saved) and when its session ran: ``start`` seconds after the group started and ``seconds``,
    from its workspace's record (the call's time less its seconds), so that sessions at work at the
    same time can be told, and the ``capabilities`` it writes (those of its scope, or the ones it
    names; at most MAX_SCOPE_CAPABILITIES), which the function graph marks while it works. A split's
    ``merge``: its candidate, the paths a later request lost to an
    earlier one (conflicts: path, kept, dropped) and those a request's candidate no longer has, which
    the merge kept (deleted), each the generated path the tool reports (at most MAX_PATHS); the
    requests that lost one (``rerun``) and the later calls that wrote each again (``redone``, see
    run_flow.reruns), and why a merge was refused (``blocked``). A speculating group's ``versions``:
    each saved candidate with its request, the newest comparison of a candidate restored from it (its
    row's, as acceptance reads it, with the candidate it was observed for) and whether the job ``kept``
    it: its current candidate comes from that version (see _origins), so at most one is. ``layer``: the
    dependency layers its scopes are in (see _layers), for a group that writes them."""
    from .job_tools import layering, operation_id
    from .strategies.controller import UNRUN
    ops = [op for op in history if op.get("tool") == "run_parallel_agents" and op.get("status") not in UNRUN]
    if not ops:
        return []
    # How many authors a group runs at once: the parallel mode's, or with the mode off what a layer of a
    # first implementation runs with (job_tools.layering).
    mode, job_dir = layering(config) or {}, Path(job_dir)
    numbers = {scope: layer["number"] for layer in layers or [] for scope in layer["scopes"]}
    again = {}
    for item in run_flow.reruns(history):
        again.setdefault((item["group"], item["request"]), item)
    lines = {operation_id(op): op for op in history}
    # The capabilities each scope holds: what a request for a scope writes, which the function graph marks.
    members = (_cached(job_dir / "plan.json", _partition) or {}).get("members") or {}
    parent = _origins(history, candidates)
    restored = {row["id"]: row["made"].get("restored_from") for row in candidates if row["made"].get("by") == "restore"}
    found = []
    for op in ops[-MAX_GROUPS:]:
        identifier = operation_id(op)
        params, result = (op.get(key) if isinstance(op.get(key), dict) else {} for key in ("params", "result"))
        asked = [item if isinstance(item, dict) else {} for item in _list(params.get("requests"))][:20]
        entries = {entry["request"]: entry for entry in _list(result.get("requests"))
                   if isinstance(entry, dict) and type(entry.get("request")) is int}
        # While it runs (or once it stopped without a result) its workspaces are found by the group their records name.
        made = _group_workspaces(job_dir, identifier) if len(entries) < len(asked) else {}
        width = max(1, min(_number(mode.get("max_agents")) or len(asked), len(asked)))
        began, requests = run_flow._time(op.get("started_at")), []
        for number, item in enumerate(asked, 1):
            entry = entries.get(number) or {}
            workspace = _enum(entry.get("workspace_id")) or made.get(number)
            directory = job_dir / WORKSPACES / workspace if workspace and WORKSPACE_ID.fullmatch(workspace) else None
            record = _cached(directory / "record.json", _maybe) if directory else None
            call = next((value for value in _list((record or {}).get("calls"))[:1] if isinstance(value, dict)), None)
            # A session ended once its call is on record; it runs from when the runner opened its log, as it does
            # when it starts the author (execution._author_process); until then it waits for a free slot, or for the
            # group to have made every workspace.
            state = ("ended" if entry or call else "unknown" if op.get("status") != "running"
                     else "running" if directory and (directory / "runner.log").exists() else "waiting")
            source = entry or call or {}
            changes = source.get("changes") if isinstance(source.get("changes"), dict) else {}
            ended, seconds = run_flow._time((call or {}).get("time")), _number((call or {}).get("seconds"))
            scope = _enum(item.get("scope")) or _enum(entry.get("scope"))
            written = _ids(item.get("capabilities") if isinstance(item.get("capabilities"), list) else members.get(scope),
                           MAX_SCOPE_CAPABILITIES)
            requests.append({
                "request": number, "scope": scope, **({"capabilities": written} if written else {}),
                "role": _enum(item.get("role")) or "implement", "workspace_id": workspace, "state": state,
                "status": _enum(source.get("status")), "exit_code": _number(source.get("exit_code")),
                **({"reason": _enum(source["reason"])} if source.get("status") == "rejected" and _enum(source.get("reason")) else {}),
                **{key: True for key in ("time_limited", "unavailable") if source.get(key) is True},
                "changes": {key: _number(changes.get(key)) or 0 for key in CHANGES} if changes else None,
                "candidate_id": _enum(entry.get("candidate_id")), "not_saved": bool(entry.get("not_saved")),
                **({"start": round(max(0.0, (ended - began).total_seconds() - seconds), 1), "seconds": round(seconds, 1)}
                   if ended and began and seconds is not None else {})})
        ref = op.get("ref") if isinstance(op.get("ref"), dict) else {}
        kind = _enum(params.get("group"))
        group = {"id": _enum(identifier), "round": _number(ref.get("round")), "follow": "follow" in ref,
                 "by": run_flow._chosen_by(op.get("caller"), "controller"), "kind": kind,
                 "role": _enum(result.get("role")) or (requests[0]["role"] if requests else None), "mode": _enum(result.get("mode")),
                 "base": _enum(result.get("base") if "base" in result else params.get("base")),
                 "status": _enum(op.get("status")), "outcome": _enum(op.get("outcome")), "counted": result.get("counted") is not False,
                 "width": width, "at": op.get("started_at") if began else None, "seconds": _number(op.get("duration_seconds")),
                 "requests": requests}
        written = [numbers.get(scope) for scope in run_flow.implemented("run_parallel_agents", params)]
        if written and None not in written:
            group["layer"] = {"numbers": sorted(set(written)), "of": len(layers)}
        if kind == "split" and result:
            group["merge"] = _merge(identifier, result, again, lines)
        if kind == "speculate" and result:
            versions = [_enum(value) for value in _list(result.get("candidates")) if _enum(value)]
            compared = {}
            for row in candidates:  # oldest first: the newest comparison of a restore of each version stays
                origin = _reaches(row["id"], set(versions), restored)
                if origin is not None and origin != row["id"] and row.get("verification"):
                    compared[origin] = {**{key: row["verification"][key] for key in ("status", "scope", "checks", "unreadable")
                                           if key in row["verification"]}, "on": row["id"]}
            kept = _reaches(current, set(versions), parent)
            by_version = {entry.get("candidate_id"): number for number, entry in entries.items()}
            group["versions"] = [{"candidate_id": version, "request": by_version.get(version),
                                  "compared": compared.get(version), "kept": version == kept} for version in versions]
        found.append(group)
    return found


def _merge(identifier, result, again, lines):
    """What a split's merge did (see _groups): its candidate, the conflicts and deleted paths it reports,
    the requests that lost a path and the later calls that wrote each again, and why it was refused."""
    merge = result.get("merge") if isinstance(result.get("merge"), dict) else {}

    def items(key):  # a list of the result's paths, as the page may show them
        return [item for item in _list(result.get(key))[:MAX_PATHS] if isinstance(item, dict) and _relative(item.get("path"))]

    def numbers(value):  # request numbers
        return [number for number in _list(value) if type(number) is int]
    rerun, redone = sorted(set(numbers(result.get("rerun")))), []
    for number in rerun:
        item = again.get((identifier, number))
        line = lines.get(item["by"]) if item else None
        if line is not None:
            redone.append({"request": number, "by": _enum(item["by"]), "tool": _enum(item["tool"]), "as": item["as"],
                           "status": _enum(line.get("status")), "outcome": _enum(line.get("outcome"))})
    return {"candidate_id": _enum(result.get("candidate_id")),
            "conflicts": [{"path": _relative(item["path"]), "kept": item["kept"], "dropped": numbers(item.get("dropped"))}
                          for item in items("conflicts") if type(item.get("kept")) is int],
            "deleted": [{"path": _relative(item["path"]), "requests": numbers(item.get("requests"))} for item in items("deleted")],
            **{key + "_total": result[key + "_total"] for key in ("conflicts", "deleted")
               if _number(result.get(key + "_total")) is not None},
            "rerun": rerun, "redone": redone,
            **({"blocked": _clip(merge.get("reason"), 300)} if merge.get("outcome") == "blocked" else {})}


def _group_workspaces(job_dir, operation):
    """The workspaces the parallel group ``operation`` made, by request number (each record names its group,
    job_tools.workspaces._create): what the page reads of a group that has no result yet."""
    root, found = Path(job_dir) / WORKSPACES, {}
    for directory in sorted(root.iterdir())[:2000] if root.is_dir() else []:
        record = _cached(directory / "record.json", _maybe) if WORKSPACE_ID.fullmatch(directory.name) else None
        group = record.get("group") if isinstance(record, dict) else None
        if isinstance(group, dict) and group.get("operation") == operation and type(group.get("request")) is int:
            found[group["request"]] = directory.name
    return found


def _round_context(path):
    """What the page shows of a controller round's context (strategies.controller._context, the round's
    context.json): where the job stood against delivery that round (``acceptance``, acceptance.summary: the
    status a delivery would give, its reason when nothing can be delivered, whether best_reachable would
    deliver, and each gap with failed and closable) and, after the seal, the caps it showed (``caps``).
    Enums, flags, ids and the tools' bounded texts only.

    While no candidate is selected, the context lists candidate_not_selected as closable, but a
    controller job's delivery selects the current candidate itself (job_tools.deliver), and status and
    best_reachable are judged after that selection (controller._acceptance): such a gap says so
    (``by_delivery``), so that "best reachable" is never shown beside it as a gap left to close.

    The file lies in the round's own workspace, which its agent may have written into (the round is
    then refused: strategies.controller.consult compares the workspace before and after), so unlike
    the job's own records an unreadable one (no JSON object, a link, too large) reads as no context,
    and only the round's own column goes without it."""
    try:
        context = read_json(path)
    except (OSError, ValueError):
        return {}
    context = context if isinstance(context, dict) else {}
    found, summary = {}, context.get("acceptance")
    if isinstance(summary, dict):
        found["acceptance"] = {
            "status": _enum(summary.get("status")), "best_reachable": summary.get("best_reachable") is True,
            **({"reason": _clip(summary["reason"], 300)} if _clip(summary.get("reason"), 300) else {}),
            "gaps": [{"gap": gap["gap"], "failed": gap.get("failed") is True,
                      "closable": gap["closable"] if isinstance(gap.get("closable"), bool) else None,
                      **({"excluded": [_enum(value) for value in _list(gap["excluded"]) if _enum(value)][:20]}
                         if _list(gap.get("excluded")) else {}),
                      # The delivery checks whose batch got no GPU on a compute node: not run, by their ids.
                      **({"no_gpu": [_enum(value) for value in _list(gap["no_gpu"]) if _enum(value)][:20]}
                         if _list(gap.get("no_gpu")) else {}),
                      **({"stale": _clip(gap["stale"], 300)} if _clip(gap.get("stale"), 300) else {}),
                      **({"by_delivery": True} if gap["gap"] == "candidate_not_selected" and gap.get("selected") is None
                         and _enum(gap.get("candidate")) else {})}
                     for gap in _list(summary.get("gaps"))[:20] if isinstance(gap, dict) and _enum(gap.get("gap"))]}
    if isinstance(context.get("caps"), list):
        found["caps"] = _caps(context["caps"])
    return found


def _flagged(job_dir):
    """The checks flag_check recorded (manage.flagged), read as the page reads every record."""
    flags = _maybe(job_dir / "flagged-checks.json") or {}
    return sorted((item for item in flags.values() if isinstance(item, dict)), key=lambda item: str(item.get("flagged_at")))


def _held(history):
    """The deliveries that deliver(require) held back (job_tools.deliver: blocked with the status the
    delivery would have had, and nothing changed), oldest first: each one's operation, its round
    (None for an owner's call), who asked for it, what it required, that status and every gap of its
    delivery acceptance report, with whether the evidence shows a failure (``failed``) and whether a
    tool of the job can still close it (``closable``), and what a gap's detail adds where the result
    carries it: the checks its owner excluded as unrunnable here (``excluded``), the delivery checks
    whose batch got no GPU (``no_gpu``), and why the original baseline is not the one a capture
    would keep now (``stale``). The newest MAX_OPEN."""
    from .job_tools import operation_id
    rows = []
    for op in history:
        result = op.get("result") if isinstance(op.get("result"), dict) else {}
        if op.get("tool") != "deliver" or op.get("status") != "blocked" or not _enum(result.get("require")):
            continue
        gaps = []
        for gap in _list(result.get("gaps"))[:20]:
            if not isinstance(gap, dict) or not _enum(gap.get("gap")):
                continue
            excluded = [_enum(value) for value in _list(gap.get("excluded")) if _enum(value)][:20]
            starved = [_enum(value) for value in _list(gap.get("no_gpu")) if _enum(value)][:20]
            gaps.append({"gap": gap["gap"], "failed": gap.get("failed") is True,
                         "closable": gap["closable"] if isinstance(gap.get("closable"), bool) else None,
                         **({"excluded": excluded} if excluded else {}),
                         **({"no_gpu": starved} if starved else {}),
                         **({"stale": _clip(gap["stale"], 300)} if _clip(gap.get("stale"), 300) else {})})
        ref = op.get("ref") if isinstance(op.get("ref"), dict) else {}
        rows.append({"id": _enum(operation_id(op)) if op.get("id") or op.get("seq") else None,
                     "round": _number(ref.get("round")), "caller": _enum(op.get("caller")),
                     "require": result["require"], "status": _enum(result.get("status")), "gaps": gaps})
    return rows[-MAX_OPEN:]


def _ref(op):
    ref = op.get("ref") if isinstance(op.get("ref"), dict) else {}
    return ref.get("round"), ref.get("index")


def _candidates(job_dir, config, plan, history, progress, checkpoint=None):
    """Every candidate the job made, oldest first: how it was made, the comparison, owner delivery
    checks and installation that count for its code, and whether that evidence shows its behavior
    accepted (None before a comparison).

    What counts for a candidate's code is what acceptance reads (ledger.current for the current
    candidate, ledger.of_candidate for one the job left; see _counted): the newest full comparison and
    the newest run of every owner delivery check of the same code, observed on the candidate or on
    another one with the same content (decision 26, unless its owner turned evidence reuse off), the
    latter named under ``reused_evidence`` with that candidate, so a reader sees why no new run was
    needed. A screen of the candidate's own that is newer than the comparison shown is named beside it
    (``screen``). Without such evidence the newest observation of each kind on the candidate itself
    stands, as it always did.

    A candidate whose performance was compared with the original (a job with performance acceptance
    on) also has the summary of the newest such comparison observed on the candidate itself
    (_performance_summary)."""
    from .job_tools import ledger
    run = ledger.head(progress)
    selected = run["selected"].get("id") if isinstance(run.get("selected"), dict) else None
    path = lambda identifier: job_dir / ledger.ROOT / (identifier + ".json")
    told = {}  # a comparison's artifact id -> the scope its call returned, for one too large to read

    def compared(report):  # a comparison's counts, and whether it alone shows the behavior accepted
        try:
            record = _comparison(report)
        except RecordTooLarge as error:  # nothing of it was read: whether it shows the behavior accepted is not known
            unread = _unread_summary(error, _enum(told.get(report.stem)) or "full")
            return {**{key: unread[key] for key in ("status", "scope", "checks", "unreadable")}, "accepted": None}
        return {**{key: value for key, value in _verification_summary(record, plan).items() if key in {"status", "scope", "checks"}},
                "accepted": checks_accepted(plan, record, True, {"status": "passed"})}

    newest = {}  # (candidate id, kind) -> (the newest artifact of that kind observed on the candidate, its line)
    for op in history:
        for reference in op.get("artifacts") or []:
            if op.get("candidate") and reference.get("kind") in (*EVIDENCE, "performance"):
                newest[op["candidate"], reference["kind"]] = (reference["id"], op.get("seq", 0))
            if reference.get("kind") == "verification" and isinstance(op.get("result"), dict):
                told[reference.get("id")] = op["result"].get("scope")
    counted = _counted(job_dir, config, history, progress, checkpoint)
    owed = _owed(config, job_dir)  # as for an attempt's comparison (_job_progress)
    rows = []
    for reference in ledger.recorded(history, progress)[-MAX_CANDIDATES:]:
        identifier = reference["id"]
        record = _cached(path(identifier), _maybe)
        if not isinstance(record, dict):
            continue
        seen, borrowed, screen = {}, {}, None
        for kind in EVIDENCE:
            own, found = newest.get((identifier, kind)), counted(identifier, kind)
            seen[kind] = found["artifact"] if found else own[0] if own else None
            if found and found["candidate"] != identifier:
                borrowed[kind] = {"artifact": found["artifact"], "candidate": found["candidate"]}
            if kind == "verification" and found and own and own[0] != found["artifact"] and own[1] > found["seq"]:
                screen = own[0]  # its own observation after the comparison that counts: a screen, as only a full one counts
        verification = _cached(path(seen["verification"]), compared) if seen["verification"] else None
        newer = _cached(path(screen), compared) if screen else None
        checks = (_cached(path(seen["checks"]), _maybe) or {}).get("all_passed") if seen["checks"] else None
        installed = _enum((_cached(path(seen["installation"]), _maybe) or {}).get("status")) if seen["installation"] else None
        # What plugin's acceptance reads: a kind never observed counts only where the owner
        # configured nothing to observe.
        owner = checks is True if seen["checks"] else not config.get("candidate_checks")
        installation = installed in {"passed", "not_configured"} if seen["installation"] else not config.get("installation_checks")
        made = record.get("made") if isinstance(record.get("made"), dict) else {}
        # A part of a merge may name its files as those its candidate changed since another one (a split's: its base).
        parts = lambda key, field: [{"id": _enum(item.get(field)), "files": _number(item.get("files")),
                                     **({"since": _enum(item["changed_since"])} if _enum(item.get("changed_since")) else {})}
                                    for item in _list(made.get(key))[:20] if isinstance(item, dict)]
        # The parallel group that made it (run_parallel_agents): a request's version, or a split's merged candidate.
        group = made.get("group") if isinstance(made.get("group"), dict) else {}
        timed = newest.get((identifier, "performance"))
        measured = owed(_cached(path(timed[0]), _performance_summary)) if timed else None
        rows.append({
            "id": _enum(identifier), "current": identifier == run["candidate"], "selected": identifier == selected,
            "made": {"by": _enum(made.get("by")), "mode": _enum(made.get("mode")), "restored_from": _enum(made.get("restored_from")),
                     "parts": parts("parts", "candidate_id"), "workspaces": parts("workspaces", "workspace_id"),
                     **({"group": {"id": _enum(group.get("operation")), "kind": _enum(group.get("kind")),
                                   **({"request": group["request"]} if type(group.get("request")) is int else {})}}
                        if _enum(group.get("operation")) else {})},
            "verification": verification,
            "delivery_checks": seen["checks"] and {True: "passed", False: "failed"}.get(checks, "partial"),
            "installation": installed,
            "accepted": None if verification is None else verification["accepted"] and owner and installation,
            **({"reused_evidence": borrowed} if borrowed else {}),
            **({"screen": {key: newer[key] for key in ("status", "scope", "checks", "unreadable") if key in newer}}
               if newer and newer.get("scope") != "full" else {}),
            **({"performance": measured} if measured else {})})
    return rows


def _counted(job_dir, config, history, progress, checkpoint):
    """counted(candidate id, kind): the newest artifact of ``kind`` that the job's tools count for that
    candidate's code, as {"artifact", "candidate" it was observed on, "seq" of its line}, or None
    (ledger.current and ledger.of_candidate, read on the page's records).

    Its code is the binding the newest operation that ran on it recorded (ledger.of_candidate), up
    to which line the evidence is read; the current candidate's is the one the checkpoint and the
    state head give now (ledger.binding: its sealed files, the contract and revisions in force),
    read through every line. The check environment of a binding is a digest of where the worker
    runs its checks, which this process cannot make: it is the one the newest operation under the
    same contract and revisions recorded, and without one the current candidate's code is read as
    the other candidates' is. An artifact counts as ledger._of_code says: of an operation that
    returned, bound to the same code (ledger.same_code; only an equal binding without evidence
    reuse, ledger.reuses), and for a comparison only a full one, for owner checks only a run of
    every one of them."""
    from . import records
    from .job_tools import ledger
    same = ledger.same_code if ledger.reuses(config) else (lambda observed, now: observed == now)
    bound = {}  # candidate id -> (its binding, the seq up to which its evidence is read; None: every line)
    for op in history:
        if op.get("candidate") and isinstance(op.get("binding"), dict):
            bound[op["candidate"]] = (op["binding"], op.get("seq", 0))
    run, tree = ledger.head(progress), (checkpoint or {}).get("candidate_tree")
    if run.get("candidate") and isinstance(tree, dict) and tree.get("files") is not None:
        state = {"contract": run["contract"], "owner_revision": run["owner_revision"], **ledger.revisions(progress)}
        environment = next((op["binding"].get("environment") for op in reversed(history) if isinstance(op.get("binding"), dict)
                            and all(op["binding"].get(key) == value for key, value in state.items())), None)
        if environment is not None:
            bound[run["candidate"]] = ({"candidate": run["candidate"], "commit": tree.get("head"), "tree_sha256": records.digest(tree),
                                        **state, "content_sha256": records.digest(tree["files"]),
                                        "environment": environment}, None)
        elif run["candidate"] in bound:
            bound[run["candidate"]] = (bound[run["candidate"]][0], None)
    contents = {}

    def content(reference):
        if reference["id"] not in contents:
            contents[reference["id"]] = _cached(job_dir / ledger.ROOT / (reference["id"] + ".json"), _counted_facts) or {}
        return contents[reference["id"]]
    def scope(op, facts):  # of a comparison too large to read, the journal's line says the scope its call returned
        if facts.get("too_large"):
            return (op["result"].get("scope") if isinstance(op.get("result"), dict) else None) or "full"
        return facts.get("verification_scope", "full")
    # Each kind's artifacts of the operations that returned on a candidate, newest first (the order ledger._of_code
    # reads them in), indexed once: a row reads those of its kind, not the whole journal for each candidate and kind.
    observed = {}
    for op in reversed(history):
        if op.get("status") != "ok" or not op.get("candidate"):
            continue
        for reference in reversed(op.get("artifacts") or []):
            if isinstance(reference, dict) and ledger.ID.fullmatch(str(reference.get("id"))):
                observed.setdefault(reference.get("kind"), []).append((op, reference))

    def counted(identifier, kind):
        if identifier not in bound:
            return None
        now, through = bound[identifier]
        for op, reference in observed.get(kind, ()):
            if through is not None and op.get("seq", 0) > through or not same(op.get("binding"), now):
                continue
            if kind == "verification" and scope(op, content(reference)) != "full":
                continue
            if kind == "checks" and content(reference).get("all_passed") is None:
                continue
            return {"artifact": reference["id"], "candidate": _enum(op["candidate"]), "seq": op.get("seq", 0)}
        return None
    return counted


def _counted_facts(path):
    """What _counted reads of an artifact, or None before it exists: a comparison's scope
    (``verification_scope``) and whether a run of the owner's checks ran every one (``all_passed``),
    where the record has them. The two facts alone are kept for the file's version, not the record:
    a comparison is tens of megabytes and a job has many. ``too_large`` for a comparison over the
    bound it is read with (_comparison), whose scope the journal then tells."""
    try:
        record = _comparison(path)
    except RecordTooLarge:
        return {"too_large": True}
    return None if record is None else {key: record[key] for key in ("verification_scope", "all_passed") if key in record}


def _controller_rounds(journal, history, status=None, config=None, job_dir=None):
    """Each controller round: what it answered and every call it chose with that call's receipt
    (``pending`` until the call has a line) and its condition (``when``, run_flow.condition), its
    tokens and the cached input among them, the advice and whether the round's first call was its
    step, and for an answer that delegated to the mainline (``follow``, run_flow.delegations) the
    stage it went up to, its steps with their receipts and why it stopped; with ``job_dir``, where the
    job stood against delivery when each of the newest MAX_ROUNDS rounds was asked (``acceptance``:
    the status a delivery would give, best_reachable and the gaps counted; ``context``, what the
    round's context.json holds of it, for the caller). Returns the rounds and every chosen call by
    (round, index). ``status`` and ``config`` are the job's (see delegations)."""
    from .strategies.controller import MAX_CALLS
    receipts = {_ref(op): op for op in history if op.get("ref")}
    delegated = run_flow.delegations(journal, history, status, config)
    chosen, rounds = {}, []
    for entry in journal:
        result = entry.get("result") if entry.get("kind") == "decision" and isinstance(entry.get("result"), dict) else None
        if result is None:
            continue
        number = result.get("round")
        # A round's calls by index: those it runs first, then those it dropped (strategies.controller.parse).
        planned = [call for call in [*_list(result.get("calls")), *_list(result.get("dropped"))] if isinstance(call, dict)]
        chosen.update(((number, index), call) for index, call in enumerate(planned))
        calls = [{"tool": _enum(call.get("tool")), "status": _enum((receipts.get((number, index)) or {}).get("status")) or "pending",
                  **({"when": when} if (when := run_flow.condition(call)) else {})}
                 for index, call in enumerate(planned[:MAX_CALLS])]
        advice = result.get("advice") if isinstance(result.get("advice"), dict) else {}
        follow = delegated.get(number)
        rounds.append({"round": _number(number), "outcome": _enum(result.get("outcome")), "calls": calls,
                       "tokens": _number(result.get("tokens")), "cached_input_tokens": _number(result.get("cached_input_tokens")),
                       "advice": _enum(advice.get("action")) or _enum(result.get("default")),
                       "followed": calls[0]["tool"] == result.get("default")
                       if result.get("outcome") == "applied" and calls else None,
                       **({"follow": {"until": follow["until"], "max_steps": follow["max_steps"],
                                      "steps": [{"tool": _enum(op.get("tool")), "status": _enum(op.get("status")),
                                                 "outcome": _enum(op.get("outcome"))} for op in follow["steps"][:MAX_CALLS]],
                                      "taken": len(follow["steps"]), "stopped": follow["stopped"]}} if follow else {})})
    for item in rounds[-MAX_ROUNDS:] if job_dir is not None else []:
        # Where the job stood against delivery when the round was asked (its context.json), in counts; the
        # caller takes the newest round's whole context (``context``) and drops the rest.
        if item["round"] is None:
            continue
        found = _cached(Path(job_dir) / "controller" / "{:04d}".format(item["round"]) / "workspace" / "context.json",
                        _round_context)
        if not found:
            continue
        item["context"] = found
        summary = found.get("acceptance")
        if summary:
            item["acceptance"] = {"status": summary["status"], "best_reachable": summary["best_reachable"],
                                  "gaps": len(summary["gaps"]), "failed": sum(gap["failed"] for gap in summary["gaps"]),
                                  "closable": sum(gap["closable"] is True and not gap.get("by_delivery")
                                                  for gap in summary["gaps"])}
    return rounds, chosen


GRAPH_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:/+@-]{0,159}\Z")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_GRAPH_NODES, MAX_GRAPH_CHECKS, MAX_CHECK_TESTS = 400, 400, 1000
MAX_TEST_NAMES = 4000  # tests of designed checks that a graph names (_test_names)


def _ident(value):
    return value if isinstance(value, str) and GRAPH_ID.fullmatch(value) else None


def _list(value):
    return value if isinstance(value, list) else []


def _ids(values, limit=100):
    return [value for value in (values if isinstance(values, list) else []) if _ident(value)][:limit]


def _clip(value, limit):
    """Manifest prose for display: control characters and runs of whitespace collapsed, bounded."""
    if not isinstance(value, str):
        return None
    return " ".join(CONTROL.sub(" ", value).split())[:limit] or None


def _relative(value, limit=300):
    """A repository-relative path or pytest node id; never absolute, home-relative or escaping."""
    if not isinstance(value, str) or not value or len(value) > limit or CONTROL.search(value):
        return None
    path = value.split("::", 1)[0].replace("\\", "/")
    if path.startswith(("/", "~")) or re.match(r"[A-Za-z]:", path) or ".." in path.split("/"):
        return None
    return value


def _check_name(value):
    """A check as the graph names and matches it. Manifests accept any nonempty name, so none is
    dropped: names with control characters or over 160 characters are shortened with a digest."""
    if not isinstance(value, str) or not value.strip():
        return None
    if len(value) <= 160 and not CONTROL.search(value):
        return value
    digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    return " ".join(CONTROL.sub(" ", value).split())[:140] + " #" + digest


def _baseline_state(check, unstable):
    """The original's own result: passed, unstable, not_run (no result, for example a check that
    needs adaptation) or failed (it failed, errored or timed out)."""
    if check.get("status") == "not_run":
        return "not_run"
    if check.get("status") != "passed":
        return "failed"
    return "unstable" if check.get("name") in unstable else "passed"


def _failed_tests(check, declared):
    """The failing tests a check's output named, as pytest node ids (repair_policy.failing_tests:
    pytest's lines, and unittest's list of failures, which it prints on standard error), kept
    only in its declared test files when it declares any."""
    files = {test.split("::", 1)[0] for test in declared}
    result = check.get("current") if isinstance(check.get("current"), dict) else check
    found = []
    for test in failing_tests(result, files):
        test = _relative(test)
        if test and (not files or test.split("::", 1)[0] in files) and test not in found:
            found.append(test)
    return found[:200]


def _graph_version(job_dir):
    """Changes when a record behind the function graph appears or changes; stat calls only."""
    job_dir, digest = Path(job_dir), hashlib.sha256()
    paths = [job_dir / name for name in ("plan.json", "baseline-result.json", "execution-readiness.json", "public.json",
                                         "designed-tests.json", "config.json")]
    root = job_dir / "attempts"
    for directory in sorted(root.iterdir()) if root.is_dir() else []:
        if directory.name.isdigit():
            paths += [directory] + [directory / name for name in ("runner.json", "targeted-verification.json",
                                                                  "verification.json", "repair.json", "rejection.json")]
    for path in paths:
        try:
            stat = path.stat()
        except OSError:
            continue
        digest.update(f"{path.relative_to(job_dir)}:{stat.st_mtime_ns}:{stat.st_size}|".encode())
    return digest.hexdigest()[:16]


def _test_names(job_dir):
    """The tests of each designed check by name: check name -> test ids, in file order.

    A check made from a designed file declares the file whole, so its tests are not in the plan.
    They are read from what the design recorded of each accepted or pinned file
    (designed-tests.json, ``names``): a test file's test functions (``function`` or
    ``Class::function``), a scenario file's case names (its scenario functions). Each becomes
    the id ``file::name``, as a check that names its tests declares them. The names were read
    from the files by the design, no model wrote them, and none is a sentence about behavior.
    They are for the owner's page alone: no author's workspace, no feedback and no published
    report holds them. At most MAX_TEST_NAMES in a graph; {} for a job that designed none.
    """
    record = _maybe(Path(job_dir) / "designed-tests.json") or {}
    names, total = {}, 0
    for key in ("accepted", "pinned"):
        for entry in _list(record.get(key)):
            check = _check_name(entry.get("check")) if isinstance(entry, dict) else None
            path = _relative(entry.get("path")) if check else None
            for name in _list(entry.get("names")) if path and "::" not in path else []:
                test = _relative(path + "::" + name, 500) if isinstance(name, str) and name else None
                if test and total < MAX_TEST_NAMES and test not in names.setdefault(check, []):
                    names[check].append(test)
                    total += 1
    return names


def _submitted_plan(job_dir):
    """What a job that has not planned yet was submitted with, in a plan's shape, or None.

    A job's first tool writes its plan; a controller job reaches it only after its first round.
    Until then the graph shows the submitted manifest and selection (config.json): a capability is
    out of scope when it or one above it was excluded, and a check is out of scope when every
    capability it names is. The plan that follows also drops what depends on a removed capability
    and sorts the checks that need adaptation, so this graph is marked ``provisional``.
    """
    config = _maybe(Path(job_dir) / "config.json") or {}
    manifest = config.get("manifest") if isinstance(config.get("manifest"), dict) else {}
    capabilities = [item for item in _list(manifest.get("capabilities")) if isinstance(item, dict)]
    if not capabilities:
        return None
    selection = config.get("selection") if isinstance(config.get("selection"), dict) else {}
    parents = {item.get("id"): item.get("parent") for item in capabilities if isinstance(item.get("id"), str)}
    excluded = set(_ids(selection.get("excluded"), 100000))
    removed = set()
    for identifier in parents:
        seen, node = set(), identifier
        while isinstance(node, str) and node not in seen:  # up to the root; a parent cycle ends the walk
            if node in excluded:
                removed.add(identifier)
                break
            seen.add(node)
            node = parents.get(node)
    groups = {"retained": [], "needs_adaptation": [], "retired": []}
    for check in _list(manifest.get("checks")):
        named = _list(check.get("capabilities")) if isinstance(check, dict) else None
        if named is not None:
            groups["retired" if named and all(name in removed for name in named) else "retained"].append(check)
    return {"capabilities": [{**item, "files": item.get("paths")} for item in capabilities], "locked": selection.get("locked"),
            "excluded": sorted(removed), "checks": groups, "manifest": manifest}


def _function_graph(job_dir):
    """Capabilities, the checks assigned to each and every round's per-check result.

    Labels, repository-relative files and test ids come from the frozen plan, the names of a
    designed check's tests from the design's record (_test_names); failing test ids are kept only
    inside a check's own test files. Commands and output are never included. Before the job has
    planned, the graph is the submitted manifest and selection (``provisional``).
    """
    job_dir = Path(job_dir)
    plan, public = _maybe(job_dir / "plan.json") or {}, _maybe(job_dir / "public.json") or {}
    result = {"job": {"status": _enum(public.get("status")), "phase": _enum(public.get("phase")),
                      "attempt": _number(public.get("attempt"))},
              "nodes": [], "checks": [], "rounds": [], "truncated": False, "provisional": False}
    if not isinstance(plan.get("capabilities"), list):
        plan = _submitted_plan(job_dir)
        if plan is None:
            return result
        result["provisional"] = True
    locked = set(_ids(plan.get("locked"), 1000))
    selection = plan.get("selection") if isinstance(plan.get("selection"), dict) else {}
    if isinstance(selection.get("kept"), list):  # removal also follows children and dependents
        kept = set(_ids(selection["kept"], 100000))
        in_scope = kept.__contains__
    else:
        excluded = set(_ids(plan.get("excluded"), 100000))
        in_scope = lambda key: key not in excluded
    coverage = (_maybe(job_dir / "execution-readiness.json") or {}).get("coverage")
    coverage = coverage if isinstance(coverage, dict) else {}
    uncovered = set(_ids(coverage.get("uncovered_source_leaves"), 1000))
    leaf_tests = (_maybe(job_dir / "baseline-result.json") or {}).get("leaf_coverage")
    leaf_tests = leaf_tests if isinstance(leaf_tests, dict) else {}
    why = leaf_tests.get("why_missing") if isinstance(leaf_tests.get("why_missing"), dict) else {}
    leaf_state = {**{key: "exempted" for key in _ids(leaf_tests.get("exempted"), 1000)},
                  **{key: "missing" for key in _ids(leaf_tests.get("missing"), 1000)}}
    flags = {key: coverage.get(key) for key in ("usable_checks", "mixed_checks", "uninspected_checks")}
    # Anything left out below the page's limits is flagged, so a partial graph never reads as complete.
    cut = lambda values: len(_ids(values, 10 ** 6)) > 100  # _ids keeps the first 100
    result["truncated"] = len(plan["capabilities"]) > MAX_GRAPH_NODES
    kept_as = _kept_shape(plan)  # what the plan's manifest keeps as the original's code, and why
    for capability in plan["capabilities"][:MAX_GRAPH_NODES]:
        identifier = _ident(capability.get("id")) if isinstance(capability, dict) else None
        if not identifier:
            continue
        result["truncated"] |= cut(capability.get("depends_on"))
        result["nodes"].append({
            "id": identifier, "label": _clip(capability.get("label"), 120) or identifier,
            "parent": _ident(capability.get("parent")), "required": capability.get("required") is True,
            "in_scope": in_scope(identifier), "locked": identifier in locked, "uncovered": identifier in uncovered,
            # With leaf test validity: a leaf without a valid test, and why (reason codes).
            "leaf_test": leaf_state.get(identifier),
            "leaf_test_problems": [code for code in map(_enum, _list(why.get(identifier))[:10]) if code],
            # Kept as the original's code, whole or in part, and why (_kept_shape): no author writes a whole one.
            **({"kept": kept_as[identifier]} if identifier in kept_as else {}),
            "description": _clip(capability.get("description"), 400), "depends_on": _ids(capability.get("depends_on")),
            "files": [path for path in map(_relative, _list(capability.get("files"))) if path][:200],
            "features": [{"id": _ident(feature.get("id")), "label": _clip(feature.get("label"), 120),
                          "description": _clip(feature.get("description"), 300)}
                         for feature in _list(capability.get("features"))[:50]
                         if isinstance(feature, dict) and _clip(feature.get("label"), 120)],
        })
    recorded = _maybe(job_dir / "baseline-result.json") or {}
    frozen = {_check_name(check.get("name")): check for check in _list(recorded.get("checks"))
              if isinstance(check, dict) and _check_name(check.get("name"))}
    unstable = set().union(*unstable_checks([check for check in _list(recorded.get("checks")) if isinstance(check, dict)],
                                            [issue for issue in _list(recorded.get("issues")) if isinstance(issue, dict)]))
    flags = {key: {_check_name(name) for name in _list(value)} for key, value in flags.items()}
    groups = plan.get("checks") if isinstance(plan.get("checks"), dict) else {}
    names = _test_names(job_dir)
    for group in ("retained", "needs_adaptation", "retired"):
        for check in _list(groups.get(group)):
            name = _check_name(check.get("name")) if isinstance(check, dict) else None
            if not name or len(result["checks"]) >= MAX_GRAPH_CHECKS:
                result["truncated"] |= bool(name)
                continue
            result["truncated"] |= cut(check.get("capabilities"))
            tests = [test for test in map(_relative, _list(check.get("test_nodes"))) if test]
            baseline = frozen.get(name)
            result["checks"].append({
                "name": name, "group": group, "role": _enum(check.get("role")), "compare": _enum(check.get("compare")),
                "capabilities": _ids(check.get("capabilities")), "adapts": _check_name(check.get("adapts")),
                "tests": tests[:MAX_CHECK_TESTS], "tests_total": len(tests),
                # The tests of a file the check declares whole, by name (a designed file's functions or cases).
                "named": names.get(name, [])[:MAX_CHECK_TESTS],
                "usable": name in flags["usable_checks"], "mixed": name in flags["mixed_checks"],
                "uninspected": name in flags["uninspected_checks"],
                "baseline": None if baseline is None else _baseline_state(baseline, unstable),
                "baseline_status": None if baseline is None else _enum(baseline.get("status")),
                "baseline_failed_tests": [] if baseline is None else _failed_tests(baseline, tests)})
    declared = {check["name"]: check["tests"] for check in result["checks"]}

    def outcome(path):  # cached: a new round must not re-read every earlier report (each may be 10 MB)
        try:
            record = _comparison(path)
        except RecordTooLarge as error:  # the round is there, without results: none was read
            return {"scope": "targeted" if path.name.startswith("targeted-") else None, "status": None, "checks": {},
                    "unreadable": _too_large(error)}
        if record is None:
            return None
        checks = {}
        for check, state in _check_states(plan, record):
            name = _check_name(check.get("name"))
            if name in declared:
                checks[name] = {"status": state, **({"failed_tests": _failed_tests(check, declared[name])}
                                                    if state == "failed" else {})}
        # What the comparison itself concluded of each capability (passed, unverified, regressed): a comparison
        # that is unverified as a whole, because one capability has no criterion, still names the ones that passed.
        verdicts = {}
        for row in record.get("capability_results") if isinstance(record.get("capability_results"), list) else []:
            if isinstance(row, dict) and isinstance(row.get("id"), str) and len(verdicts) < MAX_GRAPH_NODES and (state := _enum(row.get("status"))):
                verdicts[row["id"][:100]] = state
        return {"scope": record.get("verification_scope"), "status": _enum(record.get("status")), "checks": checks,
                **({"capabilities": verdicts} if verdicts else {})}

    root = job_dir / "attempts"
    numbers = sorted(int(path.name) for path in root.iterdir() if path.name.isdigit()) if root.is_dir() else []
    result["truncated"] |= len(numbers) > 40
    for number in numbers[-40:]:
        directory = root / str(number)
        full = _cached(directory / "verification.json", outcome)
        record = full or _cached(directory / "targeted-verification.json", outcome) or {"status": None, "checks": {}}
        runner, repair = _maybe(directory / "runner.json") or {}, _maybe(directory / "repair.json") or {}
        # A failed targeted screen is also saved as verification.json; only a full run is complete.
        complete = full is not None and full["scope"] != "targeted"
        # A rejected round's output never reached verification; it is not the one running.
        result["rounds"].append({"n": number, "mode": _enum(runner.get("phase")), "complete": complete,
                                 "status": record["status"], "decision": _enum(repair.get("next_action")),
                                 "rejected": (directory / "rejection.json").is_file(), "checks": record["checks"],
                                 **({"capabilities": record["capabilities"]} if record.get("capabilities") else {}),
                                 # A round whose comparison was too large to read: it has no results here, and is not running.
                                 **({"unreadable": record["unreadable"]} if record.get("unreadable") else {})})
    return result


def function_graph(state_root, run_id, known=None):
    """The linked job's function graph for the run page; unavailable until a job exists.

    Returns None when ``known`` already names the current version, so pollers skip rebuilding it.
    """
    state = _state(state_root)
    run = read_json(_directory(state, run_id) / "run.json")
    found = _latest_job(state, run["review_id"], run.get("linked_epoch")) if run.get("review_id") else None
    if not found:
        return None if known == "none" else {"schema_version": 1, "available": False, "version": "none"}
    _, job_id, _ = found
    job_dir = state / "jobs" / "jobs" / job_id
    version = job_id[:8] + _graph_version(job_dir)
    if known == version:
        return None
    return {"schema_version": 1, "available": True, "job_id": job_id, "version": version, **_function_graph(job_dir)}


# The run's plan as the overview page draws it (/api/plan). An answer holds at most MAX_PLAN_NODES
# capabilities, MAX_PLAN_EDGES dependencies and MAX_PLAN_RELATIONS relations; one that leaves any of these
# out says so (``truncated``), since a selection's rules are right only over the whole graph. The names of a
# capability's interface are drawn and never chosen from: a capability gives at most MAX_PLAN_NAMES of
# them (fewer where the capabilities are many: MAX_PLAN_NAMES_TOTAL in all) and says how many it has.
MAX_PLAN_NODES, MAX_PLAN_EDGES, MAX_PLAN_RELATIONS = 500, 4000, 2000
MAX_PLAN_NAMES, MAX_PLAN_NAMES_TOTAL, MAX_PLAN_NAME = 40, 4000, 80
MAX_PLAN_NOTES, MAX_PLAN_NOTE = 40, 400  # the planning notes a review's answer carries, and the length of one
REVIEW_PLAN = "review-plan.json"  # what a review saves of its plan beside its page (execution_server.PLAN_RECORD)
MAX_REVIEW_PLAN = MAX_RECORD_BYTES  # bytes read of that record: the bound of every record
# An interface entry that names one thing, as graph_contract writes it ("Public callable pkg.module.Name.method(...)",
# "Public class pkg.module.Name (bases: Base)", "Public name pkg.module.CONSTANT"): the dotted name.
_NAMED = re.compile(r"Public (?:callable|class|name) ([A-Za-z_](?:[\w.]*[A-Za-z0-9_])?)")
_SHA256 = re.compile(r"[a-f0-9]{64}\Z")


def _sha256(value):
    return value if isinstance(value, str) and _SHA256.fullmatch(value) else None


def _percent(value):
    """A retention target as a selection states it: a number above 0 and at most 100, or None."""
    return value if type(value) in {int, float} and 0 < value <= 100 else None


def _interface_names(entries):
    """What a capability's interface names, shortened, in its order and once each.

    An entry that names one thing ("Public callable pkg.module.Agent.run(self, ...) -> dict", "Public
    class pkg.module.Agent", "Public name pkg.module.LIMIT") gives the name without its modules, with
    its owner where the owner is written like a class or a constant (``Agent.run``, ``Agent``,
    ``LIMIT``). A program ("Program src/pkg/run/mini.py") gives its file's name. An entry that is a
    sentence names nothing: none of its words is kept, and no signature or default value of a named one.
    """
    names, seen = [], set()
    for entry in _list(entries):
        if not isinstance(entry, str):
            continue
        name, match = None, _NAMED.match(entry)
        if match:
            parts = match.group(1).split(".")
            owned = len(parts) > 1 and parts[-2].lstrip("_")[:1].isupper()
            name = ".".join(parts[-2:] if owned else parts[-1:])
        elif entry.startswith("Program "):
            path = _relative(entry[len("Program "):].split(":", 1)[0].strip())
            parts = path.replace("\\", "/").split("/") if path else []
            # A package's __main__.py is named with its package.
            name = "/".join(parts[-2:] if parts and parts[-1].startswith("__") else parts[-1:])
        if name and len(name) <= MAX_PLAN_NAME and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _plan_shape(plan):
    """A plan as /api/plan gives it, or None for one that lists no capability.

    ``plan``: a job's frozen plan, the plan a review's page holds, or a submitted manifest (its
    capabilities name ``paths`` where a plan names ``files``). Of a capability: its id, label,
    parent, description, whether it is required, its surface, what it depends on, how many files it
    maps and their tokens, the names of its interface (_interface_names) and, where the plan's
    manifest keeps files of it as the original's code, how much of it and why (``kept``: _kept_shape).
    Of the plan: the relations between its capabilities and what a selection is made over. Nothing
    else of the plan is read: no check, no command, no inventory but the lines of a capability's
    files. A parent or a dependency that the answer does not hold is left out and the answer is
    flagged, so that the selection's rules never meet an unknown id.
    """
    unique = {}
    for item in _list(plan.get("capabilities")) if isinstance(plan, dict) else []:
        identifier = _ident(item.get("id")) if isinstance(item, dict) else None
        if identifier and identifier not in unique:
            unique[identifier] = item
    if not unique:
        return None
    truncated = len(unique) > MAX_PLAN_NODES
    listed = list(unique.items())[:MAX_PLAN_NODES]
    known = {identifier for identifier, _ in listed}
    share = min(MAX_PLAN_NAMES, max(1, MAX_PLAN_NAMES_TOTAL // len(listed)))
    kept_as = _kept_shape(plan)
    capabilities, edges = [], 0
    for identifier, item in listed:
        parent = _ident(item.get("parent"))
        if parent is not None and (parent not in known or parent == identifier):
            parent, truncated = None, True
        named = dict.fromkeys(key for key in _ids(item.get("depends_on"), 10 ** 6) if key != identifier)
        depends = [key for key in named if key in known][:min(100, MAX_PLAN_EDGES - edges)]
        truncated |= len(depends) < len(named)
        edges += len(depends)
        files = item.get("files") if isinstance(item.get("files"), list) else item.get("paths")
        tokens, names = item.get("own_tokens"), _interface_names(item.get("interface"))
        capabilities.append({
            "id": identifier, "label": _clip(item.get("label"), 120) or identifier, "parent": parent,
            "description": _clip(item.get("description"), 400), "required": item.get("required") is True,
            "surface": item.get("surface") if item.get("surface") in ("external", "internal") else None,
            "depends_on": depends, "files": len([path for path in map(_relative, _list(files)) if path]),
            "tokens": tokens if type(tokens) is int and tokens >= 0 else None,
            **({"kept": kept_as[identifier]} if identifier in kept_as else {}),
            "interface": names[:share], "interface_total": len(names)})
    understanding = plan.get("understanding")
    if not isinstance(understanding, dict):  # a submitted manifest carries it; a plan holds it beside its manifest
        understanding = plan["manifest"].get("understanding") if isinstance(plan.get("manifest"), dict) else None
    relations, found = [], set()
    for relation in _list(understanding.get("relations")) if isinstance(understanding, dict) else []:
        if not isinstance(relation, dict):
            continue
        edge = (_ident(relation.get("source")), _ident(relation.get("target")), _enum(relation.get("kind")))
        if edge[0] not in known or edge[1] not in known or edge[0] == edge[1] or edge in found:
            continue
        if len(relations) >= MAX_PLAN_RELATIONS:
            truncated = True
            break
        found.add(edge)
        relations.append(dict(zip(("source", "target", "kind"), edge)))
    return {"project": _clip(plan.get("name"), MAX_LABEL), "capabilities": capabilities, "relations": relations,
            "manifest_sha256": _sha256(plan.get("manifest_sha256")), "retain_percent": _percent(plan.get("retain_percent")),
            "mode": _enum(plan.get("mode")), "scope_policy": _enum(plan.get("scope_policy")),
            "locked": _ids(plan.get("locked"), 500), "excluded": _ids(plan.get("excluded"), 500),
            "operation_contract_digest": _sha256(plan.get("operation_contract_digest")), "truncated": truncated}


def _kept_shape(plan):
    """Which capabilities of ``plan`` its manifest keeps as the original's code, and why: ``{id:
    {"state": "whole" | "part", "reason": code}}`` for each capability with a file under the
    manifest's ``carry``. ``whole``: none of its files is left for an author to write
    (capabilities.left_to_write: a file of no line counts for nothing); ``part``: some are. The
    reason is the one the manifest declares for the capability (``carried_capabilities``: the
    owner's choice at the entry or on the review's page, the rule that finds device kernel code,
    what could not be verified), else the reason of its first carried file (``carry_reasons``),
    else that the file is listed by its path. A code of the tables of reasons or nothing: no path
    and no note leaves the plan. A capability the manifest declares and of which the plan names no
    carried file (a submitted manifest names ``paths``, not files) is whole by that declaration,
    which a plan accepts only of a capability with nothing left to write. {} for a plan whose
    manifest carries nothing."""
    from .capabilities import FILE_CHOICE, FILE_REASONS, left_to_write
    manifest = plan.get("manifest") if isinstance(plan, dict) and isinstance(plan.get("manifest"), dict) else {}
    carry = {name for name in _list(manifest.get("carry")) if isinstance(name, str)}
    if not carry:
        return {}
    declared = {entry.get("capability"): entry.get("reason") for entry in _list(manifest.get("carried_capabilities"))
                if isinstance(entry, dict)}
    own = manifest.get("carry_reasons") if isinstance(manifest.get("carry_reasons"), dict) else {}
    inventory = plan.get("inventory") if isinstance(plan.get("inventory"), dict) else None
    found = {}
    for item in _list(plan.get("capabilities")):
        files = [name for name in _list(item.get("files")) if isinstance(name, str)] if isinstance(item, dict) else []
        under = sorted(set(files) & carry)
        if not under and (not isinstance(item, dict) or item.get("id") not in declared):
            continue
        reason = declared.get(item.get("id")) or own.get(under[0]) or FILE_CHOICE
        found[item.get("id")] = {"state": "part" if under and left_to_write(files, carry, inventory) else "whole",
                                 "reason": reason if reason in FILE_REASONS or reason == FILE_CHOICE else None}
    return found


def _job_plan(path):
    """/api/plan's shape of the plan a job froze (plan.json), made once for each version of the file."""
    return _plan_shape(_cached(path, _maybe))


def _review_reads(plan):
    """What the selection page reads of its plan to hold Submit back and to show its notes, for the
    overview page to read with the selection page's own functions (understanding-graph.js).

    Nothing is decided here: the page gives these to ``submitGate`` and ``scopeSummary`` as the
    selection page does, so the two pages cannot say different things of one plan. ``understanding``:
    the three fields of the structure block that say whether there is one, which version wrote it and
    whether it is reviewed (None without a block). ``checks``: how many checks the manifest declares.
    ``scope_check``: the check the plan carries, in classes and counts (the public view's whitelist;
    one that cannot be shown is told as unavailable, as a check that could not be made). ``notes``:
    the plan's warnings and limitations, which nanolize wrote for the selection page, at most
    MAX_PLAN_NOTES of them and each cut at MAX_PLAN_NOTE (``notes_total`` counts them all).
    ``protected_files``: how many source files no capability maps. ``complete``: whether the
    inventory is. Never a check's command, a finding of the scope check or a file's path.
    """
    from .public_view import _public_scope_check
    understanding = plan.get("understanding")
    manifest = plan.get("manifest") if isinstance(plan.get("manifest"), dict) else {}
    if understanding is None:  # where the selection page reads it too (viewer.js)
        understanding = manifest.get("understanding")
    block = None
    if isinstance(understanding, dict):
        version, provider = understanding.get("schema_version"), understanding.get("provider")
        block = {"schema_version": version if type(version) in {bool, int, float} else None,
                 "provider": provider[:60] if isinstance(provider, str) else None,
                 "review_status": _enum(understanding.get("review_status"))}
    checked = None
    if isinstance(plan.get("scope_check"), dict) and plan["scope_check"].get("operation") == "scope_check":
        try:
            checked = _public_scope_check(plan["scope_check"])
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            checked = {"schema_version": 1, "operation": "scope_check", "status": "unavailable"}
    notes = [text for text in (_clip(note, MAX_PLAN_NOTE) for key in ("warnings", "limitations")
                               for note in _list(plan.get(key))) if text]
    return {"understanding": block, "checks": len(_list(manifest.get("checks"))), "scope_check": checked,
            "notes": notes[:MAX_PLAN_NOTES], "notes_total": len(notes),
            "protected_files": len(_list(plan.get("protected_files"))),
            "complete": plan["complete"] if isinstance(plan.get("complete"), bool) else None}


def _review_payload(payload):
    """/api/plan's shape of what a review's page holds: its plan, with the operation contract its
    routing names (the page's submission is checked against it) and what the selection page reads
    of the plan to hold Submit back and to show its notes (``review``, _review_reads)."""
    shape = _plan_shape(payload.get("plan"))
    execution = payload.get("execution") if isinstance(payload.get("execution"), dict) else {}
    if shape and _sha256(execution.get("operation_contract_digest")):
        shape["operation_contract_digest"] = execution["operation_contract_digest"]
    if shape:
        shape["review"] = _review_reads(payload["plan"])
    return shape


def _review_record(path):
    """The plan a review saved beside its page when it started (REVIEW_PLAN)."""
    return _review_payload(read_json(path, limit=MAX_REVIEW_PLAN))


def _review_page(path):
    """The plan of a review that saved no such record (one an earlier version started): its page
    holds the same data as one inert JSON script, which is read as data and never as markup
    (public_view._read_payload, with the bound of a page). A link is refused, as for a record."""
    from .public_view import _read_payload
    if path.is_symlink():
        raise ValueError(path.name + " is a link")
    return _review_payload(_read_payload(path))


def _review_plan(directory):
    """/api/plan's shape of a review's plan, or None for a review without a page (one that serves
    its API alone saves neither). The record is read where the review saved one, since it is JSON
    with the bound and the checks of every record; the page is taken apart only for a review that
    has none. Either is read once for each version of its file."""
    record = directory / REVIEW_PLAN
    return _cached(record, _review_record) if record.exists() else _cached(directory / "review.html", _review_page)


def run_plan(state_root, run_id, serving=False):
    """The capabilities of the run's plan for the overview page, before and after Submit.

    Before a job exists (``phase`` "review") this is the plan of the linked review, with the
    selection it opens with, what the selection page reads of it to hold Submit back and to show
    its notes (``review``, _review_reads) and, while the review serves (``serving``), the route
    this page takes a submission at. Once a job exists (``phase`` "job") it is the plan the job froze, so the
    capabilities, their descriptions and the names of their interfaces stay through the whole run;
    until the job has planned it is the review's plan, or the manifest it was submitted with. The
    selection is then the submitted one (the job's config): ``locked`` and ``excluded`` as sent,
    and ``manifest_sha256`` the digest the selection was made over, which is the review's and does
    not change when the job plans again (the page seeds its layout with it). Labels, counts and
    names only (_plan_shape): never a command, an output or a local path. ``available`` is false
    before a review is linked and for a review without a page whose job does not exist yet.
    """
    state = _state(state_root)
    run = read_json(_directory(state, run_id) / "run.json")
    review_id = run.get("review_id")
    if not review_id:
        return {"schema_version": 1, "available": False}
    review = _review_directory(state, review_id)
    found = _latest_job(state, review_id, run.get("linked_epoch"))
    if found:
        _, job_id, config = found
        manifest = config.get("manifest") if isinstance(config.get("manifest"), dict) else {}
        shape = _cached(state / "jobs" / "jobs" / job_id / "plan.json", _job_plan) or _review_plan(review) or _plan_shape(manifest)
        # Until the job has planned, the plan read is the review's, which knows nothing of what the submission
        # keeps as the original's on top of it (a selection's ``carried``): the job's own manifest declares those.
        declared = _kept_shape({"capabilities": [{"id": item["id"]} for item in shape["capabilities"]], "manifest": manifest}) if shape else {}
        if any(name not in {item["id"] for item in shape["capabilities"] if "kept" in item} for name in declared):
            shape = {**shape, "capabilities": [{**item, "kept": declared[item["id"]]} if item["id"] in declared and "kept" not in item
                                               else item for item in shape["capabilities"]]}
        selection = config.get("selection") if isinstance(config.get("selection"), dict) else {}
        chosen = {key: _ids(selection[key], 500) for key in ("locked", "excluded") if isinstance(selection.get(key), list)}
        said = {"manifest_sha256": _sha256(selection.get("manifest_sha256")),
                "retain_percent": _percent(selection.get("retain_percent"))}
    else:
        shape, chosen, said, config = _review_plan(review), {}, {}, {}
    if not shape:
        return {"schema_version": 1, "available": False}
    # The job's own record says its mode, policy and contract where the plan read does not.
    shape = {**shape, **chosen, **{key: value for key, value in said.items() if value is not None}}
    for key, read in (("mode", _enum), ("scope_policy", _enum), ("operation_contract_digest", _sha256),
                      ("retain_percent", _percent)):
        if shape[key] is None:
            shape[key] = read(config.get(key))
    truncated = shape.pop("truncated")
    # What gates a Submit and the notes before it are a review's: a job's answer has none.
    reads = None if found else shape.get("review")
    shape = {key: value for key, value in shape.items() if key != "review"}
    return {"schema_version": 1, "available": True, "phase": "job" if found else "review",
            **shape, "project": _clip(run.get("project"), MAX_LABEL) or shape["project"],
            "review_id": review_id, "submit_url": "/api/jobs" if serving and not found else None, "review": reads,
            "truncated": truncated}


def _draft_view(job_status, state, review_id, config):
    """What the page shows of the draft job of a pair whose main job has ``config``: its id, status
    and phase, what its latest event says, how far its long step is where it reports that
    (``step_progress``, see _step_progress), and its steps with the path they took and what it used
    (run_flow.draft_flow: ``steps``, ``visits``, ``focus``, ``used``), which the page draws beside the
    main job's; None for any other job. A record that cannot be read is shown as unavailable, never as
    progress."""
    named = config.get("pair") if isinstance(config.get("pair"), dict) else {}
    job_id = named.get("partner_job_id")
    if named.get("role") != "main" or not JOB_ID.fullmatch(str(job_id)):
        return None
    try:
        record = job_status(state, review_id, job_id)
    except (KeyError, ValueError, OSError, RuntimeError):
        return {"job_id": job_id, "status": "unavailable", "phase": None, "message": ""}
    events = [event for event in record.get("events", []) if isinstance(event, dict)]
    draft = {"job_id": job_id, "status": record.get("status"), "phase": record.get("phase"),
             "message": str(events[-1].get("message") or "") if events else "",
             # How far its long step is, as its own record says while the step runs (the main job's view says its own).
             **({"step_progress": far} if (far := _step_progress(record)) else {})}
    try:
        from .job_tools import read_journal
        job_dir = state / "jobs" / "jobs" / job_id
        partner, journal = read_json(job_dir / "config.json"), read_journal(job_dir)
        progress = _job_progress(job_dir, partner, journal, running=draft["status"] in {"queued", "running"},
                                 status=draft["status"])
    except (KeyError, ValueError, OSError, RuntimeError):
        return draft  # its record tells where it is; its steps cannot be read just now
    return {**draft, **run_flow.draft_flow({"job": {**draft, "events": events}, "progress": progress}, journal, partner)}


def _job_view(record, removed=None):
    """A job's public record as the page gets it. ``removed``: the ids of the capabilities the job's
    plan removes, where the caller has the plan (_removed_capabilities)."""
    job = {key: record[key] for key in JOB_FIELDS if key in record}
    if isinstance(job.get("executor"), dict):
        # What the page shows of it. Where the worker runs (executor.worker: host names, in its ``host`` and
        # in its sentence) is said to the owner by the job's status, not to whoever is shown this page. The
        # page is told what names no machine: that the worker is no process of the machine that read the
        # status, and how old its heartbeat was then. What it shows of such a job is a heartbeat's word, and
        # its note for that read a field this view had taken out whole, so it was never drawn.
        worker = job["executor"].get("worker")
        job["executor"] = {key: job["executor"][key] for key in ("kind", "state") if key in job["executor"]}
        if isinstance(worker, dict):
            age = worker.get("heartbeat_age_seconds")
            job["executor"]["worker"] = {
                "heartbeat_age_seconds": age if type(age) in (int, float) and 0 <= age < float("inf") else None}
    if not (isinstance(job.get("operation_contract_digest"), str)
            and re.fullmatch(r"[a-f0-9]{64}", job["operation_contract_digest"])):
        job.pop("operation_contract_digest", None)
    if isinstance(job.get("result"), dict) and "scope_baseline" in job["result"]:
        # A delivery says what the job's scope baseline found in counts and capability ids (scope_baseline.counts);
        # one made before its result was reduced to them said it with the files, lines and names of production
        # code. Either way the page is given what it shows, each value read by its name and type.
        shown = _scope_baseline_shown(job["result"]["scope_baseline"], removed=removed)
        job["result"] = {**{key: value for key, value in job["result"].items() if key != "scope_baseline"},
                         **({"scope_baseline": shown} if shown else {})}
    progress = _step_progress(record)
    if progress:
        job["step_progress"] = progress
    events = [event for event in record.get("events", []) if isinstance(event, dict)]
    # An event's codes go with it where it has any (enum strings: execution._with_event): the page tells by them
    # what kind of event it is where its words alone do not (a pair whose two jobs run on this machine, how its
    # sessions' processes are kept apart, a check run again after a signal).
    job["events"] = [{**{key: event.get(key) for key in ("phase", "message", "time")},
                      **({"codes": codes} if (codes := [code for code in _list(event.get("codes")) if _enum(code)][:8]) else {})}
                     for event in events[-MAX_EVENTS:]]
    # The stage the job had reached among the events left out, which the events without a stage of
    # their own continue.
    earlier = events[:-MAX_EVENTS]
    job["reached_earlier"] = next((stage for stage, event in zip(reversed(_event_stages(earlier)), reversed(earlier))
                                   if stage is not None and stage > 1 and event.get("phase") not in STOPS), None)
    return job


def run_view(state_root, run_id, job_status=None):
    """Compose the dashboard record from the run, its review receipt and the job's public status.

    ``model`` holds the stage model (stage_model) the page renders and run_watch prints.
    """
    state = _state(state_root)
    run = read_json(_directory(state, run_id) / "run.json")
    view = {"schema_version": 1, "run_id": run_id, "project": run["project"], "created_at": run["created_at"],
            "language": _run_language(run),
            "stages": {stage: run["stages"].get(stage, {"status": "pending"}) for stage in AGENT_STAGES},
            "events": run.get("events", []), "review": None, "job": None, "updated_at": _now()}
    review_id, journal, config = run.get("review_id"), None, None
    if review_id:
        review = _review_directory(state, review_id)
        receipt = read_json(review / "receipt.json")
        if (receipt.get("status") == "ready" and (_maybe(review / "process.json") or {}).get("status") == "ready"
                and not _worker_alive(review, b"nanolize.execution_server")):
            receipt["status"] = "stopped"  # its service process died without recording that
        view["review"] = {"review_id": review_id, "status": receipt.get("status"),
                          "url": _public_url(receipt.get("url")), "public": receipt.get("public") is True,
                          # A review started for a run nobody attends: the host agent submits it, not a person.
                          **({"unattended": True} if receipt.get("unattended") is True else {}),
                          # The scope check of the selection the review opened with, when it made one.
                          **({"scope_check": checked} if (checked := _scope_record(review / "scope-check.json")) else {})}
        found = _latest_job(state, review_id, run.get("linked_epoch"))
        if found:
            _, job_id, config = found
            if job_status is None:
                from .execution_server import execution_job_status as job_status
            try:
                view["job"] = _job_view(job_status(state, review_id, job_id), _removed_capabilities(
                    _cached(state / "jobs" / "jobs" / job_id / "plan.json", _maybe)))
            except (KeyError, ValueError, OSError, RuntimeError):
                # An unreadable job is shown as unavailable, never as progress or success.
                view["job"] = {"status": "unavailable", "events": []}
            view["job"]["job_id"] = job_id
            draft = _draft_view(job_status, state, review_id, config)
            if draft is not None:
                view["draft"] = draft
            if receipt.get("status") != "ready":
                # The page's controls reach the job through its review service (DashboardServer.proxy):
                # once that no longer serves, each would be refused, so none is offered. The owner's
                # job-cancel, job-resume and job-cleanup reach the job without it.
                view["job"]["actions"] = []
            from .job_tools import read_journal
            job_dir = state / "jobs" / "jobs" / job_id
            journal = read_journal(job_dir)
            view["selection"] = _selection(config, _plan_scope(job_dir))
            # Whether a worker runs the job: not while it waits for its owner, has ended or is stopping,
            # nor while the owner's call by hand holds it (that call has a window of its own).
            running = view["job"].get("status") in {"queued", "running"} and not _by_hand(job_dir)
            view["progress"] = _job_progress(job_dir, config, journal, running=running, status=view["job"].get("status"))
    view["model"] = stage_model(view)
    # What was done, by whom and in what order, for a page that assumes no order (run_flow).
    view["flow"] = run_flow.build(view, journal, config)
    return view


# Job phases emitted by execution.py, by stage. "resuming" continues whatever stage the job was in.
PHASE_STAGE = {"queued": "scope", "preparing": "freeze", "baseline": "freeze",
               "refactoring": "rewrite", "restoring": "rewrite", "output_rejected": "rewrite",
               "workspace_agents": "rewrite",
               # "controller" (each round) and "awaiting_owner" (a held question) continue the stage the job
               # is in (CONTINUES); "paused" has none.
               **dict.fromkeys(("candidate_checks", "verifying", "installing", "repairing", "delivery_repair",
                                "restore", "repair_stopped"), "verify"),
               # Only a job with performance acceptance on has these two: "performance" is the comparison
               # with the original on the frozen benchmarks, "performance_repair" the decision to repair.
               **dict.fromkeys(("performance", "performance_repair"), "verify"),
               # "original_replay": the left-out original tests run on the delivered code, once the delivery is decided.
               **dict.fromkeys(("publishing", "original_replay", "completed", "failed", "cancelled", "budget_exhausted"),
                               "deliver")}
STOPS = {"failed", "cancelled", "budget_exhausted"}  # phases that end a launch
REWRITES = {"refactoring", "restoring"}
# A controller job's events between two tools: they belong to the stage the job is in, and to the
# freeze (the job's first stage) before any tool has said where it is. Without that, a job whose
# controller is choosing its first calls is shown in stage 02, as if nothing had started.
CONTINUES = {"controller", "awaiting_owner"}
FIRST_JOB_STAGE = STAGE_IDS.index("freeze")
# The author-call mode an event sets for the next rewrite (the page's MODES keys).
EVENT_MODES = {"repairing": "behavior_repair", "delivery_repair": "delivery_repair", "restore": "restore",
               "performance_repair": "performance_repair"}
REVIEW_DOWN = {"stopped", "failed", "unavailable"}  # a selection service that no longer serves


def _event_stages(events, reached=None):
    """Each job event's stage index, or None.

    A resume queues the job again: that "queued" continues the stage the job stopped in, never
    stage 02. So do a controller's own events (CONTINUES). ``reached``: the stage the job was in
    before the first of ``events`` (the page gets the newest events only).
    """
    resumed, out = reached, []
    for event in events:
        phase = event.get("phase")
        stage = PHASE_STAGE.get(phase)
        stage = STAGE_IDS.index(stage) if stage else None
        if phase == "queued" and resumed is not None:
            stage = resumed
        if phase in CONTINUES:
            stage = FIRST_JOB_STAGE if resumed is None else resumed
        if stage is not None and stage > 1 and phase not in STOPS:
            resumed = stage
        out.append(stage)
    return out


def _stage_state(index, view, job, status, current, visited):
    """One stage's state: done, active, pending, failed, gap, notrun, looped, stopped or paused
    (the stage a job that waits for its owner stopped in; the later ones still follow)."""
    stage = STAGE_IDS[index]
    if index < 2:
        recorded = (view["stages"].get(stage) or {}).get("status")
        if job:
            return "done"
        if stage == "scope" and view["review"] and recorded != "failed":
            review = view["review"]["status"]
            return "active" if review == "ready" else "failed" if review in REVIEW_DOWN else "pending"
        return recorded if recorded in {"active", "done", "failed"} else "pending"
    if not job:
        return "pending"
    if status not in ENDED:
        here = "paused" if status == "paused" else "active"
        return "done" if index < current else here if index == current else "looped" if index in visited else "pending"
    result = job.get("result") or {}
    if status == "succeeded":
        return "done"
    if status == "completed_with_gaps":
        verified = result.get("verification_status")
        # A delivery that did not hold the original's performance (a job with performance acceptance
        # on) has that gap where it was measured, in the verification, as well as in the delivery.
        # A project that declares no performance had none to hold: its delivery has no such gap.
        # Nor has one whose result says that nothing of what the project declares was owed a measurement: it
        # names no gap of performance (``gap`` None, performance_evidence.gap) and nothing was measured. A
        # result without the key (from before deliveries said their gap), and one whose comparison ran, is
        # read by its status, as it always was.
        measured = result.get("performance") if isinstance(result.get("performance"), dict) else None
        unowed = measured is not None and "gap" in measured and measured["gap"] is None \
            and measured.get("status") in ("no_criteria", "not_measured")
        slower = measured is not None and not unowed \
            and measured.get("status") not in ("passed", performance_evidence.NOT_DECLARED)
        return "gap" if stage == "deliver" or (stage == "verify" and (verified and verified != "checks_passed" or slower)) else "done"
    if status == "delivered_with_failures":  # repair stopped; delivered with its failures listed
        return {"deliver": "gap", "verify": "failed"}.get(stage, "done")
    stopped_at = max([2] + [value for value in visited if value < 5])
    if stage == "deliver" or index == stopped_at:
        return "stopped" if status == "cancelled" else "failed"
    return "done" if index < stopped_at else "notrun"


def stage_model(view):
    """The run's stage model, computed once for the page, run_watch and run_dashboard_status.

    ``stages`` lists each stage's id, title and role; ``states`` has one state per stage;
    ``current`` is the stage shown by default (the live stage,
    06 once the job ended); ``event_stages`` maps each job event to a stage index or None;
    ``calls`` lists each rewrite's author-call mode; ``loops`` counts repair and optimization
    rounds (and, for a job with performance acceptance on, its performance repairs, which are
    counted apart).
    ``terminal`` says the job has ended; ``paused`` that it waits for its owner in ``current``.
    """
    job = view["job"]
    events = job["events"] if job else []
    stages = _event_stages(events + ([{"phase": job.get("phase")}] if job else []),
                           job.get("reached_earlier") if job else None)
    visited = {stage for stage in stages if stage is not None}
    current = next((stage for stage in reversed(stages) if stage is not None), 1)
    progress = view.get("progress") or {}
    ledger = progress.get("ledger") if isinstance(progress.get("ledger"), dict) else None
    if ledger and any(op.get("tool") == "deliver" and op.get("status") == "running" for op in ledger.get("operations") or []):
        # A controller's delivery announces itself only when it ends: while its tool runs (the report
        # site, the delivery copy, a push), the job is in stage 06 and not still verifying.
        current = STAGE_IDS.index("deliver")
        visited.add(current)
    if job and job.get("status") == "paused":
        # A job that waits stopped in the stage of its last step. A stop's phase on the way there
        # (the spent budget, seen before the job was settled as paused) stands for no stage it reached.
        phases = [event.get("phase") for event in events] + [job.get("phase")]
        current = next((stage for stage, phase in zip(reversed(stages), reversed(phases))
                        if stage is not None and phase not in STOPS), 1)
        visited = {stage for stage, phase in zip(stages, phases) if stage is not None and phase not in STOPS}
    calls, mode = [], "initial"
    for event in events:
        mode = EVENT_MODES.get(event["phase"], mode)
        if event["phase"] in REWRITES:
            calls.append("restore" if event["phase"] == "restoring" else mode)
    phases = [event["phase"] for event in events]
    # The fixed order decides no optimization: only a controller calls an author for one.
    loops = {"repair": phases.count("repairing") + phases.count("delivery_repair"), "optimize": 0}
    if ledger:
        # Only the fixed pipeline's decision announces a repair (EVENT_MODES). A controller job's own
        # records say what each author call was for (a repair, an optimization): the mode its attempt
        # was made with, and for a call that still runs the mode its progress holds.
        counters = progress.get("counters") or {}
        calls = ["restore" if attempt.get("runner_invoked") is False else attempt.get("mode") or counters.get("phase") or "initial"
                 for attempt in progress.get("attempts") or []]
        loops = {"repair": counters.get("repair_attempts") or 0, "optimize": counters.get("optimization_attempts") or 0}
    spent = (progress.get("counters") or {}).get("performance_repair_attempts")
    if spent is not None:  # only a job with performance acceptance on has the counter (_job_progress)
        loops["performance_repair"] = spent if ledger else phases.count("performance_repair")
    status = job.get("status") if job else None
    states = [_stage_state(index, view, job, status, current, visited) for index in range(len(STAGES))]
    terminal = status in ENDED
    if job:
        current = 5 if terminal else current
    else:
        current = 1 if states[1] in {"active", "failed"} or states[0] == "done" else 0
    return {"stages": STAGES, "states": states, "current": current, "terminal": terminal, "paused": status == "paused",
            "event_stages": stages[:-1] if job else [],
            "calls": calls, "loops": loops}


def current_stage(view):
    """The stage the page shows by default, for agent-facing summaries."""
    return STAGE_IDS[view["model"]["current"]]


def _worker_alive(directory, command=b"nanolize.run_dashboard"):
    """This run's own serving worker record, or None (a review's with its own command).

    A port alone proves nothing: after a crash another process may hold it. Page workers record
    their start time and owner, so a reused PID does not count. Review workers record only their
    PID: they are recognized by their command line, or by the PID alone off Linux. Control
    requests are signed, so even a stranger mistaken for the worker never receives the token.
    """
    record = _maybe(directory / "process.json") or {}
    pid = record.get("pid")
    if record.get("status") != "ready" or type(pid) is not int or pid <= 0:
        return None
    identity = record.get("identity")
    if isinstance(identity, dict):
        return record if identity.get("pid") == pid and process_matches(identity) else None
    if Path("/proc/self").exists():
        try:
            return record if command in Path("/proc", str(pid), "cmdline").read_bytes() else None
        except OSError:
            return None
    try:
        os.kill(pid, 0)
        return record
    except OSError:
        return None


def _signature(token, path, stamp=None, nonce=None):
    """Authorization for one control request: a fresh, time-bound HMAC, so the token never travels."""
    stamp, nonce = str(int(time.time()) if stamp is None else stamp), nonce or secrets.token_hex(16)
    proof = hmac.new(token.encode(), f"{stamp}:{nonce}:{path}".encode(), hashlib.sha256).hexdigest()
    return f"Nanolize {stamp}:{nonce}:{proof}"


def _control(state_root, run_id, stop=False):
    directory = _directory(state_root, run_id)
    receipt = read_json(directory / "receipt.json")
    token = read_json(directory / "control.json")["token"]
    worker = _worker_alive(directory)
    if not worker:
        child = _CHILDREN.get(run_id)
        if child and child.poll() is not None:  # reap a page that stopped by itself
            _CHILDREN.pop(run_id, None)
        started = receipt.get("starting_epoch")
        abandoned = receipt.get("status") == "starting" and not (
            type(started) in {int, float} and time.time() - started < STARTUP_SECONDS + 15)
        if stop or abandoned:
            receipt["status"] = "stopped"  # a start whose process died never comes up
            if stop:
                write_json(directory / "receipt.json", receipt)
        elif receipt.get("status") not in {"stopped", "starting"}:
            receipt["status"] = "unavailable"
        return _safe_receipt(receipt, directory)
    # The worker records its own URL with its PID, before the receipt names it.
    local_url = worker.get("url") or receipt.get("url", "")
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", str(local_url)):
        raise ValueError("Invalid local run dashboard receipt")
    path = "/_control/stop" if stop else "/_control/status"
    request = Request(local_url + path, data=b"" if stop else None, headers={"Authorization": _signature(token, path)})
    try:
        with urlopen(request, timeout=3) as response:
            receipt["status"] = json.load(response)["status"]
        receipt["url"] = local_url  # the address that answered, even before the receipt names it
    except (URLError, OSError, ValueError, KeyError):
        if receipt["status"] != "stopped":
            receipt["status"] = "unavailable"
    if stop and receipt["status"] == "stopped":
        write_json(directory / "receipt.json", receipt)
        child = _CHILDREN.pop(run_id, None)
        if child:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        # The worker records "stopped" only after closing its socket, so once it does the
        # port is free for an immediate restart, whichever process started the page.
        deadline = time.monotonic() + 10
        while _worker_alive(directory) and time.monotonic() < deadline:
            time.sleep(0.05)
    return _safe_receipt(receipt, directory)


def run_dashboard_status(state_root, run_id):
    """Service status plus the current stage, linked review and job identifiers."""
    result = _control(state_root, run_id)
    view = run_view(state_root, run_id)
    job = view["job"]
    focus = view["flow"]["focus"]
    result.update(current_stage=current_stage(view), language=view["language"],
        # What the run does or waits for now and who does it (run_flow): an agent's one-line answer to "where is it?".
        focus={key: focus.get(key) for key in ("state", "actor", "stage", "what", "round") if focus.get(key) is not None},
        stages=dict(zip(AGENT_STAGES, view["model"]["states"])),  # as the page shows them
        review={key: view["review"][key] for key in ("review_id", "status", "url")} if view["review"] else None,
        job={key: job.get(key) for key in ("job_id", "status", "phase", "attempt")} if job else None)
    if result["review"] and result["review"]["url"]:  # for the owner's agent: the link a person can open
        result["review"]["url"] = _page_link(result["review"]["url"],
                                             _review_directory(_state(state_root), result["review"]["review_id"]))
    if job and job.get("pause"):
        result["job"]["pause"] = job["pause"]  # what a paused job waits for, for the owner's agent
    if job and job.get("result"):
        result["job"]["summary"] = job["result"].get("summary")
    unresolved = (view.get("progress") or {}).get("unresolved")
    if job and unresolved:
        result["job"]["unresolved"] = unresolved  # the owner's agent reports these to the user
    return result


def stop_run_dashboard(state_root, run_id):
    """Stop serving the page; the run record, review and jobs are unchanged."""
    return _control(state_root, run_id, stop=True)


PAGE_POLICY = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src data:; img-src data:; connect-src 'self'; "
               "frame-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SELECT_POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; font-src data:; "
                 "img-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
# In the frame, vh is the frame's own height, which the dashboard fits to the page: a chat sized in vh grows
# the page, the frame, and the chat again without end. The chat follows the dashboard window instead
# (--nanolize-view, set by run-dashboard.js), and the narrow layout's rules are repeated so they still win.
EMBEDDED_STYLE = (b"<style id=\"nanolize-embedded\">.topbar,footer{display:none!important}"
                  b"body{background:transparent}body::before{display:none}.workspace{padding-top:12px}"
                  b".editor-grid.has-chat>.chat-panel{height:calc(var(--nanolize-view,900px) - 36px)}"
                  b"@media(max-width:780px){.editor-grid.has-chat>.chat-panel{height:auto}"
                  b".editor-grid.has-chat>.chat-panel .chat-log{max-height:calc(var(--nanolize-view,900px)*.6)}}</style>")
# cancel, resume and cleanup are the job's controls; answer is the owner's answer to its controller's question.
JOB_ROUTE = re.compile(r"/api/jobs/([a-f0-9]{32})(?:/(cancel|resume|cleanup|answer))?\Z")

MAX_PROXY_BODY = 64 * 1024
# The embedded selection page's chat is relayed like its submit, with the chat's own limits: a whole
# conversation (execution_server.CHAT_MAX_BODY), and an answer that takes one agent run
# (review_chat.RUN_TIMEOUT) and a little more to start it.
CHAT_ROUTE = "/api/chat"
# The pages' request for the agent's advice (execution_server.ADVICE_ROUTE): asked of the review like a chat
# message, with a chat's bounds; what the agent advised last is read with the page's cookie like the rest.
ADVICE_ROUTE = "/api/advice"
# The embedded selection page asks its review where the references between capabilities are
# (execution_server.STRUCTURE_ROUTE); the answer is relayed whole or not at all, like a chat's
# (the places, structure_details.MAX_ANSWER_BYTES, with the findings of the review's scope check
# beside them, structure_details.MAX_SCOPE_BYTES, and what JSON adds).
STRUCTURE_ROUTE = "/api/structure"
MAX_STRUCTURE_ANSWER = 8 * 1024 * 1024
MAX_CHAT_BODY = 1024 * 1024
CHAT_SECONDS = 660
# A Submit is relayed for as long as the review may need to answer it. Before: thirty seconds, like every
# other request. A selection that keeps capabilities as the original's has the review made again on the
# manifest that carries them before the job is started (execution_server.ReviewServer.keeping): on
# detectron2 that took longer (12-01: the page read "Submission failed: HTTP 502 ... not reachable" while
# the review went on and started the job a few seconds later).
SUBMIT_SECONDS = 900
MAX_CHAT_ANSWER = 8 * 1024 * 1024  # a reply and a whole selection; more than this is refused, never cut


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, state_root, run_id, *, port=0, control_token, page_key=None):
        super().__init__(("127.0.0.1", port), DashboardHandler)
        self.state_root, self.run_id, self.control_token = state_root, run_id, control_token
        self.url = "http://127.0.0.1:" + str(self.server_port)
        # The page is served, and its cookie given, only to who holds this key (DashboardHandler._page).
        # The cookie is this worker's own, new with every start: a browser sends a page's cookie to
        # whatever answers at its address, so one that a page handed to another process on this port
        # while no worker ran is worth nothing once a worker runs again. A page that was open says
        # that its link has to be opened again (run-dashboard.js); it does not send the key by
        # itself, which would hand it to whatever answers. The cookie is named after the run: a
        # browser keeps the cookies of every port of 127.0.0.1 together.
        self.page_key = page_key or secrets.token_urlsafe(32)
        self.page_url = self.url + "/?key=" + self.page_key
        self.cookie_name = "nanolize_run_" + run_id[:12]
        self.cookie_token = secrets.token_urlsafe(48)
        self.cache = (0.0, None)
        self.lock = threading.Lock()
        self.cookies = {}
        self.last_request = time.monotonic()
        self.nonces = {}
        self.nonce_lock = threading.Lock()  # handler threads read, prune and add to the table together

    def process_request(self, request, client_address):
        self.last_request = time.monotonic()
        super().process_request(request, client_address)

    def _job_dir(self):
        run = read_json(_directory(self.state_root, self.run_id) / "run.json")
        state = _state(self.state_root)
        found = _latest_job(state, run["review_id"], run.get("linked_epoch")) if run.get("review_id") else None
        return state / "jobs" / "jobs" / found[1] if found else None

    def report(self, name):
        """The file ``name`` of the report site the linked job generated at its delivery, or None: the site is the
        directory the job's own record names (report-site.json), which lies in the job's directory under the name
        a job gives one, and the file is one of its own (no link). A report site holds what may be published:
        public labels, relative file mappings, hashes and summary observations."""
        site = _report_site(self._job_dir())
        try:
            path = _report_file(site, name) if site else None
            return path.read_bytes() if path else None
        except OSError:
            return None

    def upload(self):
        """Push the delivered local copy to a new private GitHub repository, only when the user clicks.

        The copy (export.json, written by the job at delivery) is pushed once; later clicks
        return the same repository. Uses the GitHub CLI's existing login. Errors name no local path.
        """
        job_dir = self._job_dir()
        record_path = job_dir / "export.json" if job_dir else None
        with _lock(record_path.with_suffix(".lock")) if record_path else threading.Lock():
            record = _maybe(record_path) if record_path else None
            if not isinstance(record, dict) or record.get("status") not in {"saved", "uploaded"}:
                return 409, {"error": "This run has no saved local copy to upload"}
            if record["status"] == "uploaded":
                return 200, {"status": "uploaded", "url": record.get("url")}
            copy = Path(str(record.get("path")))
            if not copy.is_dir() or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", str(record.get("name"))):
                return 409, {"error": "The saved local copy is missing"}
            try:
                # A repository an earlier click created before its push failed is pushed to, not created again.
                found = subprocess.run(["gh", "repo", "view", record["name"], "--json", "url", "-q", ".url"],
                                       capture_output=True, text=True, timeout=60)
                url = _public_url(found.stdout.strip()) if found.returncode == 0 else None
                if url:
                    run_git(copy, "remote", "add", "origin", url)  # fails harmlessly when gh already added it
                    result = run_git(copy, "push", "-u", "origin", "HEAD:main", timeout=300)
                else:
                    result = subprocess.run(["gh", "repo", "create", record["name"], "--private", "--source", record["path"],
                                             "--remote", "origin", "--push"], capture_output=True, timeout=300)
                failure = result.returncode and (os.fsdecode(result.stderr or result.stdout).strip()
                                                 or f"{result.args[0]} exited with status {result.returncode}")
            except (OSError, subprocess.SubprocessError) as error:
                failure = f"GitHub CLI unavailable: {error}"
            if failure:
                record["upload_error"] = _relative_text(str(failure))  # a timeout names the command and its paths
                write_json(record_path, record)
                return 502, {"error": record["upload_error"]}
            url = url or next((word for word in os.fsdecode(result.stdout + b" " + result.stderr).split()
                               if re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", word)), None)
            record.update(status="uploaded", url=url, uploaded_at=_now())
            record.pop("upload_error", None)
            write_json(record_path, record)
            return 200, {"status": "uploaded", "url": url}

    def finished(self):
        """Whether this run's job is over: it has ended, offers no resume and needs no cleanup, as
        its review service counts it (execution_server._jobs_done); the page then only shows
        results. A paused job has not, nor has one that offers a resume: its owner comes back to
        this page to resume it."""
        job_dir = self._job_dir()
        record = (_maybe(job_dir / "public.json") if job_dir else None) or {}
        return (record.get("status") in ENDED and record.get("resume_available") is not True
                and not record.get("cleanup_pending"))

    def view(self):
        """Terminal jobs may check report hosting; avoid doing that on every poll. A job's record says it
        ended a moment before its journal has the line of the call that ended it (a delivery writes its
        terminal record, then returns, and its line follows): a view whose flow still runs a step is
        not kept, or the page would show that call running for as long as the view is kept."""
        with self.lock:
            stamp, cached = self.cache
            if cached is not None and time.monotonic() - stamp < 15:
                return cached
            value = run_view(self.state_root, self.run_id)
            terminal = bool(value.get("job")) and value["job"].get("status") in ENDED and not any(
                step.get("state") == "active" for step in (value.get("flow") or {}).get("steps") or [])
            self.cache = (time.monotonic(), value) if terminal else (0.0, None)
            return value

    def language(self):
        """Read per request, so a restart with another language needs no new worker state."""
        return _run_language(read_json(_directory(self.state_root, self.run_id) / "run.json"))

    def graph(self, known=None):
        return function_graph(self.state_root, self.run_id, known)

    def plan(self):
        """The run's plan for the overview page (run_plan). It names the route of a submission only
        while the linked review serves: this page relays a submission to it (proxy)."""
        return run_plan(self.state_root, self.run_id, serving=self.review() is not None)

    def review(self):
        """The linked review's id, private loopback URL and saved page, when it is serving."""
        run = read_json(_directory(self.state_root, self.run_id) / "run.json")
        if not run.get("review_id"):
            return None
        directory = _review_directory(self.state_root, run["review_id"])
        receipt = _maybe(directory / "receipt.json") or {}
        local = receipt.get("local_url") or receipt.get("url") or ""
        if receipt.get("status") != "ready" or not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}", local):
            return None
        return run["review_id"], local, directory / "review.html"

    def proxy(self, method, path, body=None, headers=None, timeout=30, whole=None):
        """Relay one selection-page request to the linked review service over loopback.

        The review keeps its own authorization, schema, contract and idempotency checks;
        this only supplies its same-origin cookie, so the user needs one forwarded port.
        ``timeout``: how long the review may take to answer (a chat message waits for an agent).
        ``whole``: the most bytes an answer may have to be relayed at all (a chat's answer is JSON
        the page parses: one that is larger is refused, where other answers are cut at 1 MiB).
        """
        target = self.review()
        if target is None:
            return 409, json.dumps({"error": "No serving selection page is linked to this run"}).encode()
        review_id, local, _ = target
        for attempt in (0, 1):
            cookie = self.cookies.get(review_id)
            if cookie is None or attempt:
                try:
                    # The review gives its cookie with its page, and its page for its key (in its private state).
                    page = _page_link(local, _review_directory(self.state_root, review_id))
                    with _LOOPBACK.open(Request(page if page != local else local + "/"), timeout=5) as response:
                        cookie = (response.headers.get("Set-Cookie") or "").split(";", 1)[0]
                except (URLError, OSError):
                    return 502, json.dumps({"error": "The selection service is not reachable"}).encode()
                self.cookies[review_id] = cookie
            request = Request(local + path, data=body, method=method,
                              headers={**(headers or {}), "Cookie": cookie, "Origin": local, "Accept": "application/json"})
            try:
                with _LOOPBACK.open(request, timeout=timeout) as response:
                    raw = response.read((whole + 1) if whole else 1024 * 1024)
                    with self.lock:
                        self.cache = (0.0, None)
                    if whole and len(raw) > whole:
                        return 502, json.dumps({"error": "The answer is too large to show here"}).encode()
                    return response.status, raw
            except HTTPError as error:
                raw = error.read(1024 * 1024)
                if error.code == 401 and not attempt:
                    continue
                return error.code, raw
            except (URLError, OSError):
                return 502, json.dumps({"error": "The selection service is not reachable"}).encode()
        return 502, json.dumps({"error": "The selection service refused authorization"}).encode()


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "nanolize"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.settimeout(30)

    def log_message(self, *args):
        pass  # No request details or local paths in logs.

    def _send(self, code, raw, content_type, policy=PAGE_POLICY, cookie=False):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")  # no-referrer makes WebKit send Origin: null
        self.send_header("Content-Security-Policy", policy)
        if cookie:
            self.send_header("Set-Cookie", f"{self.server.cookie_name}={self.server.cookie_token}; HttpOnly; SameSite=Strict; Path=/")
        self.end_headers()
        self.wfile.write(raw)

    def _json(self, code, value):
        self._send(code, json.dumps(value, allow_nan=False).encode(), "application/json")

    def _loopback(self):
        hosts = {"127.0.0.1:" + str(self.server.server_port), "localhost:" + str(self.server.server_port)}
        forwarded = any(key.lower().startswith(("x-forwarded-", "cf-")) or key.lower() == "forwarded"
                        for key in self.headers)
        return len(self.headers.get_all("Host", [])) == 1 and self.headers.get("Host") in hosts and not forwarded

    def _same_origin(self, required):
        """Mutations must come from this page itself; cross-site pages cannot submit a selection."""
        origins = self.headers.get_all("Origin", [])
        if not origins:
            return not required
        return origins == ["http://" + self.headers["Host"]]

    def _cookie(self):
        """Whether the request carries the cookie this page gave to who opened it with its key. Host
        and Origin are headers any local process writes; the cookie is what it does not have."""
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return False
        value = cookie.get(self.server.cookie_name)
        return bool(value) and hmac.compare_digest(value.value.encode(), self.server.cookie_token.encode())

    def _page(self, query, name):
        """GET / or /detail (_PAGES): the page ``name`` with the run's cookie, for who names the page's
        key in the query or already has the cookie (a reload, or the link from one page to the other)."""
        try:
            keys = parse_qs(query, keep_blank_values=True, strict_parsing=bool(query), max_num_fields=8).get("key", [])
        except ValueError:
            keys = []
        if not (len(keys) == 1 and hmac.compare_digest(keys[0].encode(), self.server.page_key.encode())) \
                and not self._cookie():
            return self._send(403, b"<!doctype html><meta charset=\"utf-8\"><title>nanolize</title><p>Open this "
                                   b"page through the link nanolize gave when it started: the link carries the "
                                   b"page's key.</p>", "text/html; charset=utf-8")
        page = files("nanolize").joinpath("assets/" + name).read_bytes()
        page = page.replace(b'<html lang="en">', b'<html lang="' + self.server.language().encode() + b'">', 1)
        return self._send(200, page, "text/html; charset=utf-8", cookie=True)

    def _signed(self):
        """A control request signed for this path within a minute, each signature used once."""
        values = self.headers.get_all("Authorization", [])
        match = len(values) == 1 and re.fullmatch(r"Nanolize ([0-9]{1,12}):([a-f0-9]{32}):[a-f0-9]{64}", values[0])
        now, used = time.time(), self.server.nonces
        if not match or abs(now - int(match.group(1))) > 60:
            return False
        expected = _signature(self.server.control_token, self.path, match.group(1), match.group(2))
        if not hmac.compare_digest(expected.encode(), values[0].encode()):
            return False
        # One thread at a time: two requests that pruned together deleted the same nonce twice, and two
        # that carried one signature both found it unused.
        with self.server.nonce_lock:
            if match.group(2) in used:
                return False
            for nonce in [key for key, seen in used.items() if now - seen > 120]:
                del used[nonce]
            used[match.group(2)] = now
        return True

    def do_GET(self):
        if not self._loopback():
            return self._json(403, {"error": "Open this dashboard directly through its loopback URL"})
        try:
            return self._get()
        except Exception:  # an unreadable record answers 503, never a dropped connection
            return self._json(503, {"error": "Run state is temporarily unavailable"})

    def _get(self):
        if self.path == "/_control/status":
            if not self._signed():
                return self._json(401, {"error": "Local owner control authorization required"})
            return self._json(200, {"status": "ready", "url": self.server.url})
        route, _, query = self.path.partition("?")
        if route in _PAGES:
            return self._page(query, _PAGES[route])
        if self.path in _ASSETS:  # the pages' own scripts and styles: the same for every run, and no data
            name, content_type = _ASSETS[self.path]
            return self._send(200, files("nanolize").joinpath("assets/" + name).read_bytes(), content_type)
        if (self.path in {"/api/run", "/api/catalog", "/api/graph", "/api/plan", "/select", STRUCTURE_ROUTE, ADVICE_ROUTE, *REPORT_ROUTES}
                or JOB_ROUTE.fullmatch(self.path)) and not self._cookie():
            return self._json(401, {"error": "Open this page through the link nanolize gave when it started"})
        if self.path == "/api/run":
            return self._json(200, self.server.view())
        if self.path == "/api/plan":  # the capabilities the overview draws, before and after Submit
            return self._json(200, self.server.plan())
        if self.path == "/api/catalog":  # the stages, actors and tools a page names things from (static; asked for with the page's cookie like the rest)
            return self._json(200, run_flow.catalog(STAGES))
        if self.path == "/api/graph":
            value = self.server.graph(self.headers.get("If-None-Match", "").strip().strip('"') or None)
            if value is None:  # unchanged since the page's copy
                self.send_response(304)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return None
            return self._json(200, value)
        if self.path in REPORT_ROUTES:
            name, content_type = REPORT_ROUTES[self.path]
            raw = self.server.report(name)
            if raw is None:
                return self._json(404, {"error": "This run's job has generated no report site"})
            return self._send(200, raw, content_type, SELECT_POLICY)
        if self.path == "/select":
            target = self.server.review()
            if target is None or not target[2].is_file():
                return self._json(404, {"error": "No selection page is serving for this run yet"})
            page = target[2].read_bytes()
            page = page.replace(b"</head>", EMBEDDED_STYLE + b"</head>", 1)
            return self._send(200, page, "text/html; charset=utf-8", SELECT_POLICY)
        route = JOB_ROUTE.fullmatch(self.path)
        if route and not route.group(2):
            if not self._same_origin(required=False):
                return self._json(403, {"error": "Cross-origin request refused"})
            return self._relay("GET")
        if self.path == ADVICE_ROUTE:  # what the review's agent advised last (it runs nothing): the review answers
            if not self._same_origin(required=False):
                return self._json(403, {"error": "Cross-origin request refused"})
            return self._relay("GET", whole=MAX_CHAT_ANSWER)
        if self.path == STRUCTURE_ROUTE:  # the embedded selection page's question; its review answers or refuses
            # Only this page's own request (the review holds its route to the same): a page on another port
            # of this machine sends this page's cookie too, and a browser says so (Sec-Fetch-Site).
            if (not self._same_origin(required=False)
                    or self.headers.get_all("Sec-Fetch-Site", []) not in ([], ["same-origin"], ["none"])):
                return self._json(403, {"error": "Cross-origin request refused"})
            return self._relay("GET", whole=MAX_STRUCTURE_ANSWER)
        return self._json(404, {"error": "Route not found"})

    def do_POST(self):
        if self.path == "/api/export/upload":
            if not self._loopback() or not self._same_origin(required=True) or not self._cookie():
                return self._json(403, {"error": "Upload only from this page"})
            try:
                reply = self.server.upload()
            except Exception:
                reply = 500, {"error": "Upload failed unexpectedly"}
            with self.server.lock:
                self.server.cache = (0.0, None)  # the page shows the new upload state at once
            return self._json(*reply)
        if self.path == "/_control/stop":
            if not self._loopback() or not self._signed():
                return self._json(401, {"error": "Local owner control authorization required"})
            self._json(200, {"status": "stopped"})
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        route = JOB_ROUTE.fullmatch(self.path)
        chat = self.path in (CHAT_ROUTE, ADVICE_ROUTE)  # the pages' chat and advice: the review answers them, and starts no job
        if self.path != "/api/jobs" and not chat and not (route and route.group(2)):
            return self._json(404, {"error": "Route not found"})
        if not self._loopback() or not self._same_origin(required=True) or not self._cookie():
            return self._json(403, {"error": "Submit only from this dashboard page"})
        if (self.headers.get("Content-Type") or "").split(";")[0].strip() != "application/json":
            return self._json(415, {"error": "JSON body required"})
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if not 0 <= length <= (MAX_CHAT_BODY if chat else MAX_PROXY_BODY):
            return self._json(413, {"error": "Request body too large"})
        body = self.rfile.read(length)
        headers = {"Content-Type": "application/json"}
        key = self.headers.get("Idempotency-Key")
        if key is not None and not chat:
            headers["Idempotency-Key"] = key
        timeout = CHAT_SECONDS if chat else SUBMIT_SECONDS if self.path == "/api/jobs" else 30  # (a job's controls answer at once)
        return self._relay("POST", body, headers, timeout=timeout, whole=MAX_CHAT_ANSWER if chat else None)

    def _relay(self, method, body=None, headers=None, timeout=30, whole=None):
        try:
            code, raw = self.server.proxy(method, self.path, body, headers, timeout=timeout, whole=whole)
        except Exception:
            code, raw = 502, json.dumps({"error": "The selection service is not reachable"}).encode()
        return self._send(code, raw, "application/json")


def _worker():
    raw = sys.stdin.buffer.read(64 * 1024 + 1)
    if len(raw) > 64 * 1024:
        raise ValueError("Run dashboard startup configuration is too large")
    config = json.loads(raw)
    state, run_id = config["state_root"], config["run_id"]
    directory = _directory(state, run_id)
    control = read_json(directory / "control.json")
    server = DashboardServer(state, run_id, port=config["port"], control_token=control["token"],
                             page_key=control.get("page_key"))
    receipt = {"run_id": run_id, "status": "ready", "url": server.url, "state_root": state}
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .1}, daemon=True)
    thread.start()

    def terminate(*_):
        raise SystemExit(0)
    previous = {sig: signal.signal(sig, terminate) for sig in (signal.SIGTERM, signal.SIGINT)}
    me = {"pid": os.getpid(), "url": server.url, "identity": process_identity(os.getpid())}
    try:
        # process.json first: a "ready" receipt always has a live worker on record.
        with _lock(directory / "process.lock"):
            write_json(directory / "process.json", {**me, "status": "ready"})
            write_json(directory / "receipt.json", receipt)
        # A page nobody views stops by itself, so finished runs leave no process behind.
        idle_limit = float(os.environ.get("NANOLIZE_PAGE_IDLE_SECONDS", IDLE_SECONDS))
        checked, ended = time.monotonic(), None
        while thread.is_alive():
            thread.join(timeout=.25)
            if time.monotonic() - checked >= min(30.0, idle_limit / 2):
                checked = time.monotonic()
                # Idle counts from the last view or from when the job was first seen finished, whichever is later.
                ended = (ended or checked) if server.finished() else None
                idle = checked - max(server.last_request, ended or 0)
                if idle > 24 * idle_limit or (ended and idle > idle_limit):
                    break
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
        with _lock(directory / "process.lock"):
            # A newer worker may already serve this run; its records are not ours to change.
            if (_maybe(directory / "process.json") or {}).get("pid") == os.getpid():
                receipt["status"] = "stopped"
                write_json(directory / "receipt.json", receipt)
                write_json(directory / "process.json", {**me, "status": "stopped"})
        for sig, handler in previous.items():
            signal.signal(sig, handler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", action="store_true", required=True)
    parser.parse_args()
    _worker()
