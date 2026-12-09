# Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

"""Run dashboard: loopback page, agent-recorded stages and evidence-derived job stages."""

from __future__ import annotations

import http.client
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from nanolize import run_dashboard as rd, run_watch
from nanolize.execution import ExecutionController
from nanolize.execution_backends import process_identity
from nanolize.execution_server import start_execution_review, stop_execution_review
from test_public_view import (PERFORMANCE_PRIVATE, PRIVATE_ROOT, PUBLIC_SCOPE, SCOPE_FILE, SCOPE_LINE, SCOPE_REASON, SCOPE_SYMBOL,
                              SECRET, performance_record, scope_report)
from test_run_overview import job_end
import test_scope_baseline_job as scope_job

ROOT = Path(__file__).resolve().parents[1]


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


def port_of(url):
    """The port of a page's address, or of the link to it (the address with the page's key)."""
    return int(url.partition("/?key=")[0].rsplit(":", 1)[1])


def blocker(port):
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", port))
    sock.listen()
    return sock


def stranger(port, seen):
    """A foreign HTTP server on a port the run page used, recording what it receives."""
    class Recorder(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"status": "ready"}')
        do_POST = do_GET

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", port), Recorder)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def job_record(status, phases, **extra):
    """A job as run_view shows it: its status, live phase and events."""
    return {"job_id": "a" * 32, "status": status, "phase": phases[-1],
            "events": [{"phase": phase, "message": phase, "time": ""} for phase in phases], **extra}


COOKIES = {}  # the cookie a browser holds for each page it opened by its link, by the page's address


def request(url, *, data=None, headers=None, cookie=True):
    """One request to a loopback page. Like a browser it sends the cookie of a page it opened by its
    link (opened), unless ``cookie`` is false or the headers name one: what only reaches the port
    has none."""
    headers = dict(headers or {})
    held = next((value for address, value in COOKIES.items() if url.startswith(address + "/")), None)
    if cookie and held and "Cookie" not in headers:
        headers["Cookie"] = held
    try:
        response = urlopen(Request(url, data=data, headers=headers), timeout=10)
    except HTTPError as error:
        response = error
    with response:
        return response.status, response.read(), response.headers


def opened(receipt):
    """Open a page by the link its receipt gives, as its user does: the receipt with ``url`` the
    page's bare address, which the requests of a test start from, and ``link`` the link itself. The
    cookie the page gave with it is kept for request()."""
    link = receipt["url"]
    address, _, key = link.partition("/?key=")
    assert key, link
    code, _, headers = request(link, cookie=False)
    assert code == 200, code
    COOKIES[address] = headers["Set-Cookie"].split(";", 1)[0]
    return {**receipt, "url": address, "link": link}


class RunDashboardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.root = self.base / "repo"
        self.root.mkdir()
        (self.root / "core.py").write_text("def answer():\n    x=42\n    return x\n")
        (self.root / "extra.py").write_text("def optional():\n    return True\n" + "# optional\n" * 30)
        (self.root / "test_core.py").write_text("from core import answer\nassert answer()==42\n")
        for argv in [["init", "-q"], ["add", "."],
                     ["-c", "user.name=Fixture", "-c", "user.email=test@example.test", "commit", "-qm", "Original"]]:
            subprocess.run(["git", *argv], cwd=self.root, check=True, capture_output=True)
        self.state = self.base / "state"

    def start(self, **options):
        receipt = rd.start_run_dashboard(self.root, self.state, **options)
        self.addCleanup(rd.stop_run_dashboard, self.state, receipt["run_id"])
        return opened(receipt)

    def test_page_assets_and_api_are_loopback_only_with_strict_policy(self):
        receipt = self.start(title="Tiny project")
        self.assertEqual(receipt["status"], "ready")
        self.assertRegex(receipt["url"], r"^http://127\.0\.0\.1:[0-9]+$")
        code, body, headers = request(receipt["url"] + "/detail")  # the run page; the link opens the overview (test_run_overview)
        self.assertEqual(code, 200)
        self.assertIn(b"run-dashboard.js", body)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        for asset in ("/run-dashboard.js", "/run-dashboard.css", "/run-flow.js", "/run-flow.css"):
            self.assertEqual(request(receipt["url"] + asset)[0], 200, asset)
        code, body, _ = request(receipt["url"] + "/api/run")
        self.assertEqual(code, 200)
        view = json.loads(body)
        self.assertEqual(view["project"], "Tiny project")
        self.assertEqual({key: value["status"] for key, value in view["stages"].items()},
                         {"discover": "pending", "scope": "pending"})
        self.assertIsNone(view["review"])
        self.assertIsNone(view["job"])
        self.assertNotIn(str(self.state), body.decode())
        self.assertNotIn(str(self.root), body.decode())
        # The flow the page draws, and the names it draws it with: nothing has happened yet.
        self.assertEqual((view["flow"]["schema_version"], view["flow"]["steps"], view["flow"]["focus"]["actor"]), (1, [], "host"))
        code, body, _ = request(receipt["url"] + "/api/catalog")
        catalog = json.loads(body)
        self.assertEqual((code, [stage["id"] for stage in catalog["stages"]]), (200, rd.STAGE_IDS))
        self.assertEqual((catalog["tools"]["run_agent"]["actor"], catalog["tools"]["run_agent"]["stage"]), ("author", "rewrite"))
        self.assertEqual(request(receipt["url"] + "/api/catalog", headers={"Host": "attacker.example"})[0], 403)
        # DNS rebinding, proxies and unauthenticated control are refused.
        self.assertEqual(request(receipt["url"] + "/api/run", headers={"Host": "attacker.example"})[0], 403)
        self.assertEqual(request(receipt["url"] + "/api/run", headers={"X-Forwarded-For": "203.0.113.9"})[0], 403)
        self.assertEqual(request(receipt["url"] + "/_control/status")[0], 401)
        self.assertEqual(request(receipt["url"] + "/_control/stop", data=b"")[0], 401)
        self.assertEqual(request(receipt["url"] + "/../run.json")[0], 404)
        self.assertEqual(rd.run_dashboard_status(self.state, receipt["run_id"])["status"], "ready")

    def test_the_page_serves_its_data_and_takes_requests_only_for_who_opened_its_link(self):
        # Safety recheck (F5, F15): the page had no cookie at all. Its data answered whoever reached the
        # port, and its POST routes (the selection page's Submit, a job's cancel and resume, the chat,
        # the upload of a delivered copy) checked the Host and Origin headers, which any local process
        # writes as it likes.
        receipt = self.start()
        url, key = receipt["url"], receipt["link"].partition("/?key=")[2]
        self.assertRegex(receipt["link"], r"\Ahttp://127\.0\.0\.1:[0-9]+/\?key=[A-Za-z0-9_-]{40,}\Z")
        directory = self.state / "runs" / receipt["run_id"]
        self.assertEqual(json.loads((directory / "control.json").read_text())["page_key"], key)
        self.assertEqual(json.loads((directory / "receipt.json").read_text())["url"], url)  # saved without the key
        job = "/api/jobs/" + "a" * 32
        forged = {"Content-Type": "application/json", "Origin": url, "Idempotency-Key": "forged-1234567890"}
        with patch.object(rd.DashboardServer, "upload", side_effect=AssertionError("nothing may be uploaded")), \
                patch.object(rd.DashboardServer, "proxy", side_effect=AssertionError("nothing may be relayed")):
            for path in ("/", "/?key=", "/?key=" + key[:-1] + "x", "/?key=" + key + "&key=" + key, "/?" + key):
                with self.subTest(path=path):
                    status, body, headers = request(url + path, cookie=False)
                    self.assertEqual(status, 403)
                    self.assertNotIn("Set-Cookie", headers)
                    self.assertIn(b"the link nanolize gave", body)
                    self.assertNotIn(b"run-dashboard.js", body)
            # (/api/catalog: the names this branch's page draws with. Static, and asked for like the rest of what the page fetches.)
            for path in ("/api/run", "/api/catalog", "/api/graph", "/select", job):
                with self.subTest(path=path):
                    self.assertEqual(request(url + path, cookie=False)[0], 401)
                    self.assertEqual(request(url + path, headers={"Cookie": "nanolize_run_" + receipt["run_id"][:12] + "=" + key})[0], 401)
            for path in ("/api/export/upload", "/api/jobs", "/api/chat", job + "/cancel", job + "/resume", job + "/cleanup", job + "/answer"):
                with self.subTest(path=path):
                    self.assertEqual(request(url + path, data=b"{}", headers=forged, cookie=False)[0], 403)
            # The page's own script and style hold no data of a run and stay open.
            self.assertEqual(request(url + "/run-dashboard.js", cookie=False)[0], 200)
        # Who opened the link has the cookie: the page again without the key (a reload), and its data.
        status, _, headers = request(receipt["link"], cookie=False)
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly; SameSite=Strict", headers["Set-Cookie"])
        self.assertEqual(headers["Set-Cookie"].split(";", 1)[0], COOKIES[url])
        self.assertEqual(request(url + "/")[0], 200)
        self.assertEqual(request(url + "/api/run")[0], 200)
        self.assertEqual(request(url + "/api/export/upload", data=b"{}", headers=forged)[0], 409)  # nothing delivered yet
        # The cookie is the worker's: one that a page handed to whatever answered at this address while no
        # worker ran is refused by the worker that is started again. The link is what it was, and who opens
        # it gets the new worker's cookie (an open page reloads through it by itself).
        before = COOKIES[url]
        restarted = rd.restart_run_dashboard(self.state, receipt["run_id"])
        self.assertEqual(restarted["url"], receipt["link"])
        self.assertEqual(request(url + "/api/run")[0], 401)
        self.assertEqual(request(url + "/api/export/upload", data=b"{}", headers=forged)[0], 403)
        opened(restarted)
        self.assertNotEqual(COOKIES[url], before)
        self.assertEqual(request(url + "/api/run")[0], 200)
        # Another run's page does not take it.
        other = self.start()
        self.assertNotEqual(COOKIES[other["url"]].split("=")[0], COOKIES[url].split("=")[0])
        self.assertEqual(request(other["url"] + "/api/run", headers={"Cookie": COOKIES[url]})[0], 401)
        self.assertEqual(request(url + "/api/run", headers={"Cookie": COOKIES[other["url"]]})[0], 401)

    def test_a_run_an_older_nanolize_started_gets_its_key_when_its_page_is_started_again(self):
        receipt = self.start()
        rd.stop_run_dashboard(self.state, receipt["run_id"])
        control = self.state / "runs" / receipt["run_id"] / "control.json"
        token = json.loads(control.read_text())["token"]
        control.write_text(json.dumps({"token": token}))  # as that nanolize left it
        self.assertEqual(rd.run_dashboard_status(self.state, receipt["run_id"])["url"], receipt["url"])
        restarted = opened(rd.restart_run_dashboard(self.state, receipt["run_id"]))
        self.assertEqual(json.loads(control.read_text()), {"token": token, "page_key": restarted["link"].partition("/?key=")[2]})
        self.assertEqual(request(restarted["url"] + "/api/run")[0], 200)
        self.assertEqual(request(restarted["url"] + "/", cookie=False)[0], 403)

    def test_agent_progress_is_bounded_and_limited_to_discover_and_scope(self):
        receipt = self.start()
        run_id = receipt["run_id"]
        view = rd.record_run_progress(self.state, run_id, "discover", "active", summary="Mapping capabilities",
            metrics=[{"label": "Capabilities", "value": "2 modules"}],
            steps=[{"label": "Discover evidence", "status": "done"}, {"label": "Map checks", "status": "active"}])
        self.assertEqual(view["stages"]["discover"]["status"], "active")
        self.assertEqual(view["stages"]["discover"]["metrics"], [{"label": "Capabilities", "value": "2 modules"}])
        self.assertEqual([step["status"] for step in view["stages"]["discover"]["steps"]], ["done", "active"])
        self.assertEqual(view["events"][-1]["message"], "Mapping capabilities")
        status = rd.run_dashboard_status(self.state, run_id)
        self.assertEqual(status["current_stage"], "discover")
        # Who is working on what, for the agent that reports the run to its user.
        self.assertEqual(status["focus"], {"state": "active", "actor": "host", "stage": "discover"})
        steps = rd.run_view(self.state, run_id)["flow"]["steps"]
        self.assertEqual([(step["label"], step["state"], step["actor"]) for step in steps],
                         [("Discover evidence", "done", "host"), ("Map checks", "active", "host")])
        invalid = [
            dict(stage="rewrite", status="done"),
            dict(stage="verify", status="done"),
            dict(stage="discover", status="succeeded"),
            dict(stage="discover", status="done", metrics=[{"label": str(index), "value": "x"} for index in range(13)]),
            dict(stage="discover", status="done", metrics=[{"label": "x" * 81, "value": "x"}]),
            dict(stage="discover", status="done", metrics=[{"label": "x", "value": "y", "html": "<b>"}]),
            dict(stage="discover", status="done", steps=[{"label": "x", "status": "passed"}]),
            dict(stage="discover", status="done", summary="x" * 601),
            dict(stage="scope", status="active", review_id="f" * 32),
            dict(stage="scope", status="active", review_id="../reviews"),
        ]
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(ValueError):
                rd.record_run_progress(self.state, run_id, **item)
        with self.assertRaises(ValueError):
            rd.record_run_progress(self.state, "../" + "a" * 29, "discover", "done")
        # Rejected input leaves the recorded state unchanged.
        self.assertEqual(rd.run_view(self.state, run_id)["stages"]["discover"]["status"], "active")

    def test_state_inside_target_or_invalid_port_creates_nothing(self):
        for state in (self.root, self.root / "state"):
            with self.subTest(state=state), self.assertRaises(ValueError):
                rd.start_run_dashboard(self.root, state)
        with self.assertRaises(ValueError):
            rd.start_run_dashboard(self.root, self.state, port=70000)
        self.assertFalse((self.root / "state").exists())
        self.assertFalse(self.state.exists())
        self.assertEqual(subprocess.run(["git", "status", "--porcelain"], cwd=self.root, capture_output=True,
                                        text=True, check=True).stdout, "")

    def test_stop_keeps_the_run_record_and_reports_stopped(self):
        receipt = self.start()
        stopped = rd.stop_run_dashboard(self.state, receipt["run_id"])
        self.assertEqual(stopped["status"], "stopped")
        self.assertEqual(rd.run_dashboard_status(self.state, receipt["run_id"])["status"], "stopped")
        self.assertTrue((self.state / "runs" / receipt["run_id"] / "run.json").is_file())
        with self.assertRaises(OSError):
            request(receipt["url"] + "/api/run")

    def test_the_run_of_a_pair_is_its_main_job_and_the_page_shows_the_draft_job_beside_it(self):
        state = self.state.resolve()
        review_id, main_id, draft_id = "a" * 32, "b" * 32, "c" * 32
        review = state / "reviews" / review_id
        review.mkdir(parents=True)
        (review / "receipt.json").write_text(json.dumps({"status": "ready", "url": "http://127.0.0.1:9", "public": False}))
        (review / "owner.json").write_text(json.dumps({"owner_profile": "owner", "execution_state_root": str(state / "jobs")}))
        now = time.time()
        manifest = {"capabilities": [{"id": "core", "label": "Core"}]}
        # The draft job is created with its main job, and after it.
        for name, created, role, partner in ((main_id, now + 5, "main", draft_id), (draft_id, now + 6, "draft", main_id)):
            (state / "jobs" / "jobs" / name).mkdir(parents=True)
            (state / "jobs" / "jobs" / name / "config.json").write_text(json.dumps({
                "owner_profile": "owner", "created_epoch": created, "manifest": manifest,
                "selection": {"excluded": [], "retain_percent": 50},
                "pair": {"role": role, "partner_job_id": partner, "partner_job_dir": "/private/jobs/" + partner,
                         "partner_root": "/private/clone"}}))
        receipt = self.start()
        rd.record_run_progress(self.state, receipt["run_id"], "scope", "active", review_id=review_id)
        records = {main_id: {"job_id": main_id, "status": "running", "phase": "baseline", "events": [],
                             "pair": {"role": "main", "partner_job_id": draft_id}},
                   draft_id: {"job_id": draft_id, "status": "running", "phase": "refactoring", "job_dir": "/private/job",
                              "events": [{"phase": "refactoring", "message": "Author call 1", "time": "t", "private": "x"}]}}
        view = rd.run_view(self.state, receipt["run_id"], job_status=lambda state_root, review, job: records[job])
        self.assertEqual((view["job"]["job_id"], view["job"]["phase"]), (main_id, "baseline"))
        self.assertEqual(view["job"]["pair"], {"role": "main", "partner_job_id": draft_id})
        draft = view["draft"]
        self.assertEqual({key: draft[key] for key in ("job_id", "status", "phase", "message")},
                         {"job_id": draft_id, "status": "running", "phase": "refactoring", "message": "Author call 1"})
        # Its steps and their path, which the page draws beside the main job's (run_flow.draft_flow). This one has
        # journaled no call yet: the step its phase stands for is all there is (these configurations name no
        # strategy, so the job is read as a fixed one, whose running tool its phase tells).
        self.assertEqual(([(step["tool"], step["state"], step.get("inferred")) for step in draft["steps"]],
                          [visit["stage"] for visit in draft["visits"]], draft["focus"]),
                         ([("run_agent", "active", True)], ["rewrite"], 0))
        # Once it has, each call is a step in the stage it belongs to.
        from nanolize.job_tools import JOURNAL
        from test_run_flow import op, session
        (state / "jobs" / "jobs" / draft_id / JOURNAL).write_text("".join(json.dumps(line) + "\n" for line in (
            session(1), op(2, "create_workspace", caller="strategy:fixed"), op(3, "capture_baseline", caller="strategy:fixed"))))
        draft = rd.run_view(self.state, receipt["run_id"], job_status=lambda state_root, review, job: records[job])["draft"]
        self.assertEqual(([step["tool"] for step in draft["steps"]], [visit["stage"] for visit in draft["visits"]], draft["focus"]),
                         (["create_workspace", "capture_baseline", "run_agent"], ["freeze", "rewrite"], 2))
        self.assertNotIn("/private", json.dumps(view))
        # A draft job whose record cannot be read is shown as unavailable; a single job has no draft at all.

        def unreadable(state_root, review, job):
            if job == draft_id:
                raise OSError("being replaced")
            return records[job]

        self.assertEqual(rd.run_view(self.state, receipt["run_id"], job_status=unreadable)["draft"],
                         {"job_id": draft_id, "status": "unavailable", "phase": None, "message": ""})
        config = state / "jobs" / "jobs" / main_id / "config.json"
        config.write_text(json.dumps({key: value for key, value in json.loads(config.read_text()).items() if key != "pair"}))
        (state / "jobs" / "jobs" / draft_id / "config.json").unlink()
        self.assertNotIn("draft", rd.run_view(self.state, receipt["run_id"],
                                              job_status=lambda state_root, review, job: records[job]))

    def test_job_selection_filters_owner_time_and_private_fields(self):
        state = self.state.resolve()
        review_id, job_id, other_id = "a" * 32, "b" * 32, "c" * 32
        review = state / "reviews" / review_id
        review.mkdir(parents=True)
        (review / "receipt.json").write_text(json.dumps({"status": "ready", "url": "http://127.0.0.1:9", "public": False}))
        (review / "owner.json").write_text(json.dumps({"owner_profile": "owner", "execution_state_root": str(state / "jobs")}))
        now = time.time()
        manifest = {"capabilities": [{"id": "core", "label": "Core"}, {"id": "extra", "label": "Extra"}]}
        for name, profile, created in ((job_id, "owner", now + 5), (other_id, "someone-else", now + 9)):
            (state / "jobs" / "jobs" / name).mkdir(parents=True)
            (state / "jobs" / "jobs" / name / "config.json").write_text(json.dumps({
                "owner_profile": profile, "created_epoch": created, "runner_argv": ["/private/runner"],
                "manifest": manifest, "selection": {"excluded": ["extra"], "retain_percent": 50}}))
        receipt = self.start()
        rd.record_run_progress(self.state, receipt["run_id"], "scope", "active", review_id=review_id)
        seen = []

        def job_status(state_root, review, job):
            seen.append((review, job))
            return {"job_id": job, "status": "running", "phase": "verifying", "attempt": 2,
                    "events": [{"phase": "queued", "message": "Selection accepted", "time": "t", "private": "x"}],
                    "config": {"runner_argv": ["/private/runner"]}, "job_dir": "/private/job"}

        view = rd.run_view(self.state, receipt["run_id"], job_status=job_status)
        self.assertEqual(seen, [(review_id, job_id)])
        self.assertEqual(view["job"]["phase"], "verifying")
        self.assertNotIn("config", view["job"])
        self.assertNotIn("job_dir", view["job"])
        self.assertEqual(view["job"]["events"], [{"phase": "queued", "message": "Selection accepted", "time": "t"}])
        self.assertEqual(view["selection"]["excluded"], [{"id": "extra", "label": "Extra"}])
        self.assertNotIn("/private/runner", json.dumps(view))
        self.assertEqual(rd.current_stage(view), "verify")
        # A job created before the review was linked is not attributed to this run.
        config = state / "jobs" / "jobs" / job_id / "config.json"
        config.write_text(config.read_text().replace(str(now + 5), str(now - 3600)))
        self.assertIsNone(rd.run_view(self.state, receipt["run_id"], job_status=job_status)["job"])
        with self.assertRaises(ValueError):
            rd.record_run_progress(self.state, receipt["run_id"], "scope", "active", review_id="d" * 32)
        # A restarted review replaces the link; older jobs are no longer attributed to the run.
        restarted = state / "reviews" / ("e" * 32)
        restarted.mkdir()
        (restarted / "receipt.json").write_text(json.dumps({"status": "ready", "url": "http://127.0.0.1:10", "unattended": True}))
        (restarted / "owner.json").write_text(json.dumps({"owner_profile": "owner", "execution_state_root": str(state / "jobs")}))
        os.utime(restarted / "owner.json", (now + 3600, now + 3600))
        self.assertNotIn("unattended", view["review"])  # the first review was one a person submits
        view = rd.record_run_progress(self.state, receipt["run_id"], "scope", "active", review_id="e" * 32)
        self.assertEqual(view["review"]["review_id"], "e" * 32)
        self.assertIs(view["review"]["unattended"], True)  # a review started for a run nobody attends says so on the page
        self.assertIsNone(rd.run_view(self.state, receipt["run_id"], job_status=job_status)["job"])

    def test_linked_review_job_drives_stages_through_existing_status(self):
        manifest = {"schema_version": 1, "name": "Tiny review", "goal": "Preserve answer", "capabilities": [
            {"id": "core", "label": "Core", "required": True, "paths": ["core.py"]},
            {"id": "extra", "label": "Extra", "paths": ["extra.py"]}], "checks": [
            {"name": "answer", "argv": [sys.executable, "-B", "test_core.py"], "capabilities": ["core"],
             "inputs": ["test_core.py"], "compare": "output"}]}
        manifest_path = self.base / "manifest.json"
        manifest_path.write_text(json.dumps(manifest))
        runner = self.base / "runner.py"
        runner.write_text("from pathlib import Path\nimport sys,time\nsys.stdin.read()\np=Path(sys.argv[1])\ntime.sleep(.2)\n"
                          "(p/'extra.py').unlink(missing_ok=True)\n(p/'core.py').write_text('def answer():\\n    return 42\\n')\n")
        argv = [sys.executable, str(runner), "{worktree}"]
        secret = "private-test-token-" + "A" * 48
        dashboard = self.start()
        rd.record_run_progress(self.state, dashboard["run_id"], "discover", "done", summary="Mapped 2 capabilities")
        review = start_execution_review(self.root, manifest_path, self.state, runner_argv=argv, allow_execution=True, strategy="fixed",
                                        api_only=True, auth_token=secret)
        self.addCleanup(stop_execution_review, self.state, review["review_id"])
        view = rd.record_run_progress(self.state, dashboard["run_id"], "scope", "active", review_id=review["review_id"])
        self.assertEqual(view["review"]["review_id"], review["review_id"])
        self.assertIsNone(view["job"])
        self.assertEqual(rd.run_dashboard_status(self.state, dashboard["run_id"])["current_stage"], "scope")
        controller = ExecutionController(self.root, manifest, self.state / "jobs", runner_argv=argv,
                                         allow_execution=True, strategy="fixed")
        selection = {"schema_version": 3, "manifest_sha256": controller.plan["manifest_sha256"], "retain_percent": 50,
                     "locked": [], "excluded": ["extra"], "operation_contract_digest": controller.operation_contract_digest}
        code, raw, _ = request(review["url"] + "/api/jobs", data=json.dumps(selection).encode(), headers={
            "Authorization": "Bearer " + secret, "Content-Type": "application/json", "Idempotency-Key": "dashboard-1234567890"})
        self.assertEqual(code, 202, raw)
        job_id = json.loads(raw)["job_id"]
        deadline = time.monotonic() + 60
        status = rd.run_dashboard_status(self.state, dashboard["run_id"])
        while status["job"] is None or status["job"]["status"] not in {"succeeded", "completed_with_gaps", "failed", "cancelled"}:
            self.assertLess(time.monotonic(), deadline, status)
            time.sleep(.1)
            status = rd.run_dashboard_status(self.state, dashboard["run_id"])
        self.assertEqual(status["job"]["job_id"], job_id)
        self.assertEqual(status["job"]["status"], "completed_with_gaps", status)
        self.assertEqual(status["current_stage"], "deliver")
        code, body, _ = request(dashboard["url"] + "/api/run")
        self.assertEqual(code, 200)
        page = json.loads(body)
        phases = [event["phase"] for event in page["job"]["events"]]
        for phase in ("queued", "preparing", "baseline", "refactoring", "verifying", "completed"):
            self.assertIn(phase, phases)
        self.assertEqual(page["selection"]["excluded"], [{"id": "extra", "label": "Extra"}])
        for private in (str(self.root), str(runner), secret, str(self.state)):
            self.assertNotIn(private, body.decode())
        # Observing the run never touched the original checkout.
        self.assertEqual((self.root / "core.py").read_text(), "def answer():\n    x=42\n    return x\n")
        self.assertTrue((self.root / "extra.py").is_file())

    def test_progress_summary_has_counts_and_states_but_no_private_content(self):
        job = self.base / "job"
        (job / "attempts" / "1").mkdir(parents=True)
        (job / "worktree").mkdir()
        secret = "SECRET-OUTPUT /private/path/runner"
        def save(name, value):
            (job / name).parent.mkdir(parents=True, exist_ok=True)
            (job / name).write_text(json.dumps(value))
        save("preparation.json", {"all_passed": True, "results": [{"stdout": secret}]})
        save("execution-readiness.json", {"status": "ready", "issues": [], "coverage": {
            "selected_source_leaves": ["a", "b"], "covered_source_leaves": ["a", "b"], "output_contract_checks": ["c"],
            "uncovered_source_leaves": [], "usable_checks": ["c", "d"], "mixed_checks": [], "retired_checks": ["e"]}})
        save("baseline-result.json", {"verification_status": "ready", "baseline_path": "/private/path",
            "checks": [{"name": "c", "status": "passed", "stdout": secret}, {"name": "e", "status": "not_run"},
                       {"name": "f", "status": "timed_out"}, {"name": "g", "status": "errored"}],
            "leaf_coverage": {"status": "blocked", "valid": ["a"], "missing": ["b"],
                              "exempted": [], "issues": [{"detail": secret}]}})
        # What a job of an earlier version kept of its task assessment is not read.
        save("task-effort/original/development/modify/0/record.json", {"status": "passed", "detail": secret})
        save("task-effort-baseline.json", {"status": "unverified", "ready": False, "reason": "invalid_task_scope", "detail": secret})
        save("attempts/1/task-effort.json", {"status": "regressed", "tasks": [{"type": "modify", "status": "regressed"}]})
        save("rewrite-state.json", {"original_source_lent_read_only": True, "protected_files": ["t1", "t2"]})
        save("bundle-receipt.json", {"status": "exported", "bundle_path": "/private/path"})
        save("checkpoint.json", {"phase": "verified", "attempt": 1, "artifact_hashes": {"/private/path": "x"}})
        save("rewrite-progress.json", {"author_attempts": 1, "repair_attempts": 0, "optimization_attempts": 0,
            "restorations": 0, "phase": "initial", "accepted": {"attempt": 1, "tokens": 90, "files": {"/private/path": "x"}}})
        save("attempts/1/runner.json", {"phase": "initial", "exit_code": 0, "duration_seconds": 3.5, "runner_invoked": True})
        save("attempts/1/rewrite-integration.json", {"generated_files": 2, "preserved_verifier_files": 3})
        save("attempts/1/candidate.json", {"git_head": "abcdef1234567890", "patch_sha256": "x"})
        save("attempts/1/verification.json", {"status": "checks_passed", "verification_scope": "full", "budget_status": "met",
            "checks": [{"name": "c", "scope": "retained", "status": "passed", "current": {"stdout": secret}},
                       {"name": "e", "scope": "retired", "status": "out_of_scope"}],
            "actual_size": {"total_tokens": 90, "baseline_tokens": 200, "target_percent": 50, "retained_percent": 45, "complete": True},
            "obligation_ledger": {"summary": {"complete": True, "verified": 1, "total": 2}}, "plan": {"root": "/private/path"}})
        save("attempts/1/installation.json", {"status": "passed", "results": [{"status": "passed", "stdout": secret}]})
        save("attempts/1/repair.json", {"next_action": None, "reason": "no_executed_failures", "behavior_accepted": True,
            "failed_capabilities": [], "failed_checks": [], "unverified_checks": []})
        progress = rd._job_progress(job, {"max_attempts": None, "max_optimization_attempts": 3, "runner_timeout": 3600,
            "job_timeout": 7200, "created_epoch": 100.0, "deadline_epoch": 7300.0, "runner_argv": ["/private/path/runner"],
            "installation_checks": [{}]})
        text = json.dumps(progress)
        for private in ("SECRET-OUTPUT", "/private/path"):
            self.assertNotIn(private, text)
        self.assertEqual(progress["freeze"]["readiness"]["covered_source_leaves"], 2)
        self.assertEqual(progress["freeze"]["leaf_tests"],
                         {"status": "blocked", "valid": 1, "missing": 1, "exempted": 0, "missing_ids": ["b"]})
        self.assertEqual(progress["freeze"]["baseline"]["checks"], {"passed": 1, "failed": 2, "not_run": 1},
                         "a timed-out or errored original is a failing one")
        [attempt] = progress["attempts"]
        self.assertFalse({"tasks", "effort", "task_effort", "repetitions"} & (set(progress) | set(attempt) | set(progress["limits"])))
        self.assertNotIn("invalid_task_scope", text)
        self.assertEqual(attempt["verification"]["checks"], {"passed": 1, "failed": 0, "unverified": 0, "retired": 1, "total": 2})
        self.assertEqual(attempt["head"], "abcdef1234")
        self.assertEqual(attempt["installation"], {"status": "passed", "passed": 1, "total": 1})
        self.assertEqual(progress["counters"]["accepted_tokens"], 90)
        self.assertEqual(progress["limits"]["deadline_epoch"], 7300.0)
        self.assertTrue(progress["limits"]["installation_configured"])

    def test_a_test_design_is_counted_by_what_it_kept_and_by_how_its_other_attempts_ended(self):
        from nanolize.execution import _lost_designs
        job = self.base / "job"
        job.mkdir()
        config = {"max_attempts": None, "max_optimization_attempts": 3, "runner_timeout": 3600, "job_timeout": 7200,
                  "created_epoch": 100.0, "deadline_epoch": 7300.0, "runner_argv": ["runner"]}
        designed = lambda: rd._job_progress(job, config)["freeze"]["designed_tests"]
        self.assertIsNone(designed(), "a job that started no design")
        (job / "design").mkdir()
        self.assertEqual(designed(), {"recorded": False}, "designers are running, or the design stopped without a record")
        secret = "SECRET-REASON /private/path/tests/test_core.py"
        failures = [{"round": 1, "capability": "core", "status": "failed"},
                    {"round": 1, "capability": "extra", "status": "timeout", "drafts": 3},  # its files were taken over
                    {"round": 1, "capability": "extra", "status": "failed", "finishing": True},
                    {"round": 2, "capability": "core", "status": "design_deadline"},
                    # A session that only corrected vetoed files of a leaf that has its valid test: not counted.
                    {"round": 3, "capability": "extra", "status": "timeout", "revision": True}]
        record = {"schema_version": 1, "runner_failures": failures,
                  "rejected": [{"round": 1, "capability": "core", "path": secret, "reasons": [secret]}],
                  "accepted": [{"path": secret, "capability": "extra", "check": secret},
                               {"path": secret + "2", "capability": "extra", "check": secret}],
                  "pinned": [{"path": secret, "capability": "core", "check": secret}]}
        (job / "designed-tests.json").write_text(json.dumps(record))
        summary = designed()
        self.assertEqual(summary, {"recorded": True, "accepted": 2, "leaves": 1, "pinned": 1, "rejected": 1, "finished": 1,
                                   "lost": {"design_deadline": 1, "failed": 2}, "unrevised": 0, "unrevised_cases": 0, "cut": 0})
        self.assertNotIn("SECRET", json.dumps(summary))
        # The refused files that no designer was asked to correct, with what they held, and the scenario
        # functions taken out of accepted files: counted as the design's event counts them, a refused
        # performance file apart, and without a path, a reason or a function's name.
        from nanolize.execution import _unrevised_designs
        unrevised = [{"round": "review", "capability": "core", "path": secret, "cases": 36, "scenario": True},
                     {"round": 3, "capability": "extra", "path": secret + "2", "cases": 4},
                     {"round": 1, "capability": "extra", "path": secret + "3"},  # a file that was never read
                     {"round": "review", "capability": "core", "path": secret, "cases": 5, "performance": "time"}]
        cut = [{"function": secret, "reason": "scenario_without_description"}] * 3
        (job / "designed-tests.json").write_text(json.dumps({
            **record, "unrevised": unrevised, "accepted": [{**record["accepted"][0], "scenario": True, "cut": cut},
                                                           record["accepted"][1]]}))
        summary = designed()
        self.assertEqual({key: summary[key] for key in ("unrevised", "unrevised_cases", "cut")},
                         {"unrevised": 3, "unrevised_cases": 40, "cut": 3})
        self.assertNotIn("SECRET", json.dumps(summary))
        self.assertEqual(_unrevised_designs(unrevised, [{"cut": cut}, {}]),
                         " 3 of the refused files, holding 40 tests and scenario functions, were not given back to a "
                         "designer: nothing checks what they checked. 3 scenario functions that the harness could not "
                         "use as written were taken out of accepted scenario files before they ran.")
        self.assertEqual(_unrevised_designs([unrevised[-1]], [{}]), "")  # said with the performance files
        (job / "designed-tests.json").write_text(json.dumps(record))
        # A refused performance file is no refused test: the accepted ones are not counted here either.
        (job / "designed-tests.json").write_text(json.dumps({
            **record, "rejected": record["rejected"] + [{"round": 1, "capability": "core", "path": secret, "reasons": [secret],
                                                         "performance": "time"}],
            "performance": [{"path": secret, "capability": "core", "kind": "count", "check": secret, "functions": 1, "criteria": 1}]}))
        self.assertEqual({key: designed()[key] for key in ("accepted", "rejected")}, {"accepted": 2, "rejected": 1})
        # The page and the design's event count the same attempts (execution._lost_designs).
        said = _lost_designs(failures)
        self.assertIn(f" {sum(summary['lost'].values())} design attempts gave nothing to review", said)
        for status, count in summary["lost"].items():
            self.assertIn(f"{status}: {count}", said)
        # A status that is no plain word is counted and not shown; a record with no list reads as an empty one.
        record = {"schema_version": 1, "runner_failures": [{"status": secret}, "not a record"], "accepted": None}
        (job / "designed-tests.json").write_text(json.dumps(record))
        self.assertEqual(designed(), {"recorded": True, "accepted": 0, "leaves": 0, "pinned": 0, "rejected": 0, "finished": 0,
                                      "lost": {"other": 1}, "unrevised": 0, "unrevised_cases": 0, "cut": 0})
        record = {"schema_version": 1, "unrevised": [{"cases": "many"}, "not a record"], "accepted": [{"cut": "all"}]}
        (job / "designed-tests.json").write_text(json.dumps(record))
        self.assertEqual({key: designed()[key] for key in ("unrevised", "unrevised_cases", "cut")},
                         {"unrevised": 1, "unrevised_cases": 0, "cut": 0})

    def test_current_stage_maps_a_resume_like_the_page(self):
        def stage(phases, status="running"):
            view = {"stages": {}, "review": {}, "job": job_record(status, phases)}
            return rd.current_stage({**view, "model": rd.stage_model(view)})
        # After a resume the job is queued again; it continues where it stopped, never back at scope.
        self.assertEqual(stage(["queued", "refactoring", "verifying", "failed", "queued"], "queued"), "verify")
        self.assertEqual(stage(["queued", "refactoring", "verifying", "cancelled", "queued", "resuming"]), "verify")
        self.assertEqual(stage(["queued"], "queued"), "scope")
        # A job that waits for its owner stopped in the stage of its last step. A stop's phase that was
        # recorded on the way (the spent budget, seen before the job was settled as paused) is no stage
        # it reached: before, the page showed such a pause under the delivery stage.
        self.assertEqual(stage(["queued", "preparing", "refactoring", "budget_exhausted", "paused"], "paused"), "rewrite")
        self.assertEqual(stage(["queued", "preparing", "paused"], "paused"), "freeze")  # checks that cannot run here
        waiting = {"stages": {}, "review": {}, "job": job_record("paused", ["queued", "preparing", "refactoring", "verifying",
                                                                             "budget_exhausted", "paused"])}
        states = rd.stage_model(waiting)["states"]
        self.assertEqual((states[4], states[5]), ("paused", "pending"))
        # Job controls send the contract identity back; anything but a digest is dropped.
        record = {"status": "running", "phase": "verifying", "events": [{"phase": "refactoring"}]}
        self.assertEqual(rd._job_view({**record, "operation_contract_digest": "a" * 64})["operation_contract_digest"], "a" * 64)
        self.assertNotIn("operation_contract_digest", rd._job_view({**record, "operation_contract_digest": "../x"}))
        # Where the job's worker runs (the names of the owner's machines, review A-14) is the status's to say
        # to the owner: the page is given the executor's kind and state, and of a worker that runs elsewhere
        # the heartbeat's age alone, which names no machine. That is what the page's note reads
        # (tests/run-dashboard.test.cjs feeds the page this shape); before, the view took the field out whole
        # and the note was never drawn on a served page (review F-7).
        elsewhere = {"kind": "local", "state": "running",
                     "worker": {"host": "node-17", "heartbeat_age_seconds": 12.4, "message": "on node-17, not login-1"}}
        self.assertEqual(rd._job_view({**record, "executor": elsewhere})["executor"],
                         {"kind": "local", "state": "running", "worker": {"heartbeat_age_seconds": 12.4}})
        self.assertNotIn("node-17", json.dumps(rd._job_view({**record, "executor": elsewhere})))
        self.assertNotIn("login-1", json.dumps(rd._job_view({**record, "executor": elsewhere})))
        for age in (None, "node-17", True, -1, float("nan"), float("inf"), {"host": "node-17"}):
            with self.subTest(age=age):  # only a number of seconds reaches the page; anything else is "not known"
                view = rd._job_view({**record, "executor": {**elsewhere, "worker": {"host": "node-17", "heartbeat_age_seconds": age}}})
                self.assertEqual(view["executor"]["worker"], {"heartbeat_age_seconds": None})
        self.assertNotIn("worker", rd._job_view({**record, "executor": {"kind": "local", "state": "running"}})["executor"])
        self.assertNotIn("worker", rd._job_view({**record, "executor": {"kind": "local", "worker": "node-17"}})["executor"])

    def test_an_events_codes_reach_the_page_and_nothing_else_of_it(self):
        # The page tells a pair whose two jobs run on this machine, and how its sessions' processes are kept
        # apart, by the codes of the job's events (run-dashboard.js pairView). Before, the view kept an event's
        # phase, message and time alone, and the page could only show the event's words.
        record = {"status": "running", "phase": "baseline", "events": [
            {"phase": "queued", "message": "Selection accepted", "time": "t0"},
            {"phase": "queued", "message": "Two jobs on this machine", "time": "t1", "codes": ["pair_started", "local_pair"], "private": "x"},
            {"phase": "baseline", "message": "odd", "time": "t2", "codes": ["processes_by_instruction", "not a code", 7, {"a": 1}]},
            {"phase": "baseline", "message": "none", "time": "t3", "codes": "local_pair"}]}
        self.assertEqual(rd._job_view(record)["events"], [
            {"phase": "queued", "message": "Selection accepted", "time": "t0"},  # an event without codes is as it was
            {"phase": "queued", "message": "Two jobs on this machine", "time": "t1", "codes": ["pair_started", "local_pair"]},
            {"phase": "baseline", "message": "odd", "time": "t2", "codes": ["processes_by_instruction"]},  # enum strings only
            {"phase": "baseline", "message": "none", "time": "t3"}])  # codes that are no list are none

    def test_failing_tests_of_a_check_without_test_files_are_kept(self):
        # Before: an empty file filter dropped them all; _unresolved_failures keeps them.
        self.assertEqual(rd._failed_tests({"stdout": "FAILED tests/t.py::a - x\n"}, []), ["tests/t.py::a"])

    def test_attempt_summaries_are_read_once_per_file_version(self):
        # Before: every poll parsed every attempt's verification record again (10 MB each in real jobs).
        job = self.base / "job"
        (job / "attempts" / "1").mkdir(parents=True)
        (job / "attempts" / "1" / "verification.json").write_text(json.dumps({"status": "checks_passed", "checks": []}))
        with patch.object(rd, "_verification_summary", wraps=rd._verification_summary) as summary:
            rd._job_progress(job, {})
            rd._job_progress(job, {})
        self.assertEqual(summary.call_count, 1)

    def test_check_counts_follow_the_repair_policy_for_adapted_originals(self):
        counts = rd._check_counts(rd._check_states({}, {"checks": [
            {"name": "original", "scope": "needs_adaptation", "status": "unverified"},
            {"name": "adapted", "scope": "retained", "status": "passed", "adapts": "original"},
            {"name": "orphan", "scope": "needs_adaptation", "status": "unverified"}, "not a check"]}))
        self.assertEqual(counts, {"passed": 1, "failed": 0, "unverified": 1, "retired": 0, "total": 2})

    def test_embedded_selection_submits_only_through_same_origin_requests(self):
        manifest = {"schema_version": 1, "name": "Tiny review", "goal": "Preserve answer", "capabilities": [
            {"id": "core", "label": "Core", "required": True, "paths": ["core.py"]},
            {"id": "extra", "label": "Extra", "paths": ["extra.py"]}], "checks": [
            {"name": "answer", "argv": [sys.executable, "-B", "test_core.py"], "capabilities": ["core"],
             "inputs": ["test_core.py"], "compare": "output"}]}
        manifest_path = self.base / "manifest.json"
        manifest_path.write_text(json.dumps(manifest))
        runner = self.base / "runner.py"
        runner.write_text("from pathlib import Path\nimport sys\nsys.stdin.read()\n"
                          "Path(sys.argv[1], 'core.py').write_text('def answer():\\n    return 42\\n')\n")
        dashboard = self.start()
        url = dashboard["url"]
        self.assertEqual(request(url + "/select")[0], 404)  # no review linked yet
        review = start_execution_review(self.root, manifest_path, self.state, runner_argv=[sys.executable, str(runner), "{worktree}"],
                                        allow_execution=True, strategy="fixed", public=False)
        self.addCleanup(stop_execution_review, self.state, review["review_id"])
        rd.record_run_progress(self.state, dashboard["run_id"], "scope", "active", review_id=review["review_id"])
        # The owner's agent is told the review's own link, key included; the page's view names the bare
        # address, and the page relays to the review with the cookie that review's key brings.
        self.assertRegex(review["url"], r"\Ahttp://127\.0\.0\.1:[0-9]+/\?key=[A-Za-z0-9_-]+\Z")
        self.assertEqual(rd.run_dashboard_status(self.state, dashboard["run_id"])["review"]["url"], review["url"])
        self.assertEqual(json.loads(request(url + "/api/run")[1])["review"]["url"], review["url"].partition("/?key=")[0])
        code, page, headers = request(url + "/select")
        self.assertEqual(code, 200)
        self.assertIn(b'id="nanolize-embedded"', page)
        # The dashboard fits the frame to this page, so nothing embedded may be sized by the frame (vh):
        # the chat follows the dashboard window, which run-dashboard.js passes in.
        embedded = re.search(rb'<style id="nanolize-embedded">(.*?)</style>', page, re.S).group(1)
        self.assertIn(b".chat-panel{height:calc(var(--nanolize-view,900px) - 36px)}", embedded)
        self.assertNotRegex(embedded, rb"[0-9.]vh\b")
        self.assertLess(page.index(b"</style>"), page.index(b'id="nanolize-embedded"'), "the override follows the page's style")
        self.assertIn("frame-ancestors 'self'", headers["Content-Security-Policy"])
        self.assertIn("frame-src 'self'", request(url + "/detail")[2]["Content-Security-Policy"])
        # Before: no-referrer made WebKit send Origin: null on the page's own submit, refused with 403.
        self.assertEqual(headers["Referrer-Policy"], "same-origin")
        self.assertEqual(request(url + "/detail")[2]["Referrer-Policy"], "same-origin")
        data = json.loads(re.search(rb'<script id="nanolize-data" type="application/json">(.*?)</script>', page, re.S).group(1))
        selection = {"schema_version": 3, "manifest_sha256": data["plan"]["manifest_sha256"], "retain_percent": 50,
                     "locked": [], "excluded": ["extra"],
                     "operation_contract_digest": data["execution"]["operation_contract_digest"]}
        body = json.dumps(selection).encode()
        json_headers = {"Content-Type": "application/json", "Idempotency-Key": "embedded-1234567890"}
        refused = [
            ({**json_headers}, body, "/api/jobs", 403),                                  # no Origin
            ({**json_headers, "Origin": "http://evil.example"}, body, "/api/jobs", 403),  # cross-site page
            ({**json_headers, "Origin": "null"}, body, "/api/jobs", 403),                # sandboxed or opaque page
            ({"Content-Type": "text/plain", "Origin": url}, body, "/api/jobs", 415),
            ({**json_headers, "Origin": url}, b"x" * (70 * 1024), "/api/jobs", 413),
            ({**json_headers, "Origin": url}, body, "/api/other", 404),
            ({**json_headers, "Origin": url, "Host": "attacker.example"}, body, "/api/jobs", 403),
        ]
        for headers_, payload, path, expected in refused:
            with self.subTest(path=path, expected=expected):
                self.assertEqual(request(url + path, data=payload, headers=headers_)[0], expected)
        self.assertEqual(list((self.state / "jobs").glob("jobs/*")), [])
        code, raw, _ = request(url + "/api/jobs", data=body, headers={**json_headers, "Origin": url})
        self.assertEqual(code, 202, raw)
        job = json.loads(raw)
        status = job_end(self, lambda: request(url + job["status_url"], headers={"Origin": url}), self.state,
                         review["review_id"], job["job_id"])
        self.assertEqual(status["status"], "completed_with_gaps", status)
        view = json.loads(request(url + "/api/run")[1])
        progress = view["progress"]
        self.assertEqual(progress["freeze"]["readiness"]["status"], "ready")
        self.assertEqual(progress["attempts"][0]["verification"]["checks"]["passed"], 1)
        for private in (str(self.root), str(runner), str(self.state)):
            self.assertNotIn(private, json.dumps(view))

    @unittest.skipIf(os.name == "nt", "the stand-in for the codex executable is a script with a shebang")
    def test_the_embedded_selection_pages_chat_is_relayed_to_the_review(self):
        # Before: the dashboard relayed the embedded page's submit and job routes only, so the chat it
        # shows there answered every message with "Route not found".
        from nanolize import execution_server, review_chat
        self.assertEqual(rd.MAX_CHAT_BODY, execution_server.CHAT_MAX_BODY)
        self.assertGreater(rd.CHAT_SECONDS, review_chat.RUN_TIMEOUT)  # the relay outlasts the agent run it waits for
        # A Submit is waited for longer than a job's control: the review may be made again for what the selection
        # keeps as the original's before it answers (before: 30 seconds, and a 502 on a large repository).
        self.assertGreaterEqual(rd.SUBMIT_SECONDS, 600)
        source = Path(rd.__file__).read_text(encoding="utf-8")
        self.assertIn('SUBMIT_SECONDS if self.path == "/api/jobs" else 30', source)
        manifest_path = self.base / "manifest.json"
        manifest_path.write_text(json.dumps({"schema_version": 1, "name": "Tiny review", "goal": "Preserve answer", "capabilities": [
            {"id": "core", "label": "Core", "required": True, "paths": ["core.py"]},
            {"id": "extra", "label": "Extra", "paths": ["extra.py"]}], "checks": [
            {"name": "answer", "argv": [sys.executable, "-B", "test_core.py"], "capabilities": ["core"],
             "inputs": ["test_core.py"], "compare": "output"}]}))
        # No model: a stand-in named codex answers with the last message and the selection it was sent.
        stub = self.base / "bin" / "codex"
        stub.parent.mkdir()
        stub.write_text("#!" + sys.executable + """
import json, pathlib, sys
argv = sys.argv[1:]
assert 'permissions.nanolize_session.extends=":read-only"' in argv and "--sandbox" not in argv  # its profile's base
context = next(json.loads(line) for line in sys.stdin if line.startswith('{"repository"'))
pathlib.Path(argv[argv.index("--output-last-message") + 1]).write_text(json.dumps(
    {"reply": "You said: " + context["conversation"][-1]["text"][:40], "selection": {"locked": [], "excluded": [], "carried": []},
     "view": context["focused"]}))
""")
        stub.chmod(0o755)
        # The stand-in is also the first codex on PATH: should the chat ever stop honoring the review's
        # own executable, it still answers here, and never a real CLI.
        environment = patch.dict(os.environ, {"PATH": str(stub.parent) + os.pathsep + os.environ.get("PATH", "")})
        environment.start()
        self.addCleanup(environment.stop)
        dashboard = self.start()
        url = dashboard["url"]
        review = start_execution_review(self.root, manifest_path, self.state, runner_argv=[str(stub), "exec"],
                                        allow_execution=True, strategy="fixed", public=False)
        self.addCleanup(stop_execution_review, self.state, review["review_id"])
        rd.record_run_progress(self.state, dashboard["run_id"], "scope", "active", review_id=review["review_id"])
        # With what the person looks at on the graph, as the page sends it; the stand-in points there.
        chat = lambda text: json.dumps({"messages": [{"role": "user", "text": text}],
                                        "selection": {"locked": [], "excluded": ["extra"]}, "focused": "extra"}).encode()
        json_headers = {"Content-Type": "application/json"}
        body = chat("Keep everything")
        for headers_, payload, expected in (
                ({**json_headers}, body, 403),                                   # no Origin
                ({**json_headers, "Origin": "http://evil.example"}, body, 403),  # another site's page
                ({"Content-Type": "text/plain", "Origin": url}, body, 415),
                ({**json_headers, "Origin": url}, b'{"messages": []}', 400)):     # the review's own refusal comes through
            with self.subTest(expected=expected, size=len(payload)):
                self.assertEqual(request(url + "/api/chat", data=payload, headers=headers_)[0], expected)
        # A conversation over the limit is refused by its declared length, before any of it is read
        # (so nothing is sent here: a client still writing a megabyte would meet a closed connection).
        connection = http.client.HTTPConnection("127.0.0.1", int(url.rsplit(":", 1)[1]), timeout=10)
        self.addCleanup(connection.close)
        connection.putrequest("POST", "/api/chat")
        for key, value in {**json_headers, "Origin": url, "Cookie": COOKIES[url],
                           "Content-Length": str(rd.MAX_CHAT_BODY + 1)}.items():
            connection.putheader(key, value)
        connection.endheaders()
        self.assertEqual(connection.getresponse().status, 413)
        self.assertFalse((self.state / "jobs" / "chat").exists())  # none of these reached an agent
        code, raw, _ = request(url + "/api/chat", data=body, headers={**json_headers, "Origin": url})
        self.assertEqual((code, json.loads(raw)), (200, {"reply": "You said: Keep everything",
                                                         "selection": {"locked": [], "excluded": [], "carried": []}, "view": "extra"}))
        # A conversation is larger than a selection: the chat's own limit applies, not the submit's.
        turns = [{"role": "assistant" if index % 2 else "user", "text": "x" * 15000} for index in range(5)]
        long = json.dumps({"messages": turns, "selection": {"locked": [], "excluded": []}}).encode()
        self.assertGreater(len(long), rd.MAX_PROXY_BODY)
        code, raw, _ = request(url + "/api/chat", data=long, headers={**json_headers, "Origin": url})
        answer = json.loads(raw)  # a request without the focused capability is the same route's too
        self.assertEqual((code, answer["reply"], answer["view"]), (200, "You said: " + "x" * 40, None))
        self.assertEqual(list((self.state / "jobs").glob("jobs/*")), [])  # a chat starts no job

    def test_the_embedded_selection_pages_question_for_the_places_is_relayed_to_the_review(self):
        # The selection page asks its review where the references between capabilities are. Embedded in the run
        # page it asks the run page, which has to relay the question as it relays the chat: the review answers
        # only its own page's cookie, and the run page is what holds it here.
        from nanolize import execution_server, structure_details
        self.assertEqual(rd.STRUCTURE_ROUTE, execution_server.STRUCTURE_ROUTE)
        # An answer is relayed whole: the places and, beside them, the findings of the review's scope check.
        self.assertGreater(rd.MAX_STRUCTURE_ANSWER, structure_details.MAX_ANSWER_BYTES + structure_details.MAX_SCOPE_BYTES + 64 * 1024)
        manifest_path = self.base / "manifest.json"
        manifest_path.write_text(json.dumps({"schema_version": 1, "name": "Tiny review", "goal": "Preserve answer", "capabilities": [
            {"id": "core", "label": "Core", "required": True, "paths": ["core.py"]},
            {"id": "extra", "label": "Extra", "paths": ["extra.py"]}], "checks": [
            {"name": "answer", "argv": [sys.executable, "-B", "test_core.py"], "capabilities": ["core"],
             "inputs": ["test_core.py"], "compare": "output"}]}))
        dashboard = self.start()
        url = dashboard["url"]
        self.assertEqual(request(url + "/api/structure")[0], 409)  # no review is linked yet
        review = start_execution_review(self.root, manifest_path, self.state, runner_argv=[sys.executable, "-c", "pass"],
                                        allow_execution=True, strategy="fixed", public=False)
        self.addCleanup(stop_execution_review, self.state, review["review_id"])
        rd.record_run_progress(self.state, dashboard["run_id"], "scope", "active", review_id=review["review_id"])
        # The review's own answer comes through (this manifest is bound to no index, and the review says so).
        for headers in ({}, {"Origin": url}):
            code, raw, _ = request(url + "/api/structure", headers=headers)
            self.assertEqual((code, json.loads(raw)), (200, {"schema_version": 1, "available": False, "reason": "no_block"}))
        # Asked directly, the review does not answer a caller without its page's cookie. It says 401, on which
        # the run page fetches that cookie again (a review that was started again has a new one).
        local = review["url"].partition("/?key=")[0]
        self.assertEqual(request(local + "/api/structure", cookie=False)[0], 401)
        # Only the run page's own page asks through it: its cookie, and no other site's page.
        self.assertEqual(request(url + "/api/structure", cookie=False)[0], 401)
        self.assertEqual(request(url + "/api/structure", headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(request(url + "/api/structure/extra")[0], 404)

    def test_an_answer_of_the_places_is_relayed_whole_or_not_at_all(self):
        # Other answers are cut at 1 MiB when they are relayed. The places are JSON the page parses: cut, they
        # would be no answer at all, and a large plan's are larger than that. A stand-in review answers here.
        asked = []

        class Review(BaseHTTPRequestHandler):
            answer = b""

            def do_GET(self):
                asked.append((self.path, self.headers.get("Cookie"), self.headers.get("Origin")))
                self.send_response(200)
                if self.path.startswith("/?key="):
                    self.send_header("Set-Cookie", "nanolize_review_stand_in=held; HttpOnly; SameSite=Strict; Path=/")
                    body = b"<html>Review</html>"
                else:
                    body = self.answer
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass
        stand_in = ThreadingHTTPServer(("127.0.0.1", 0), Review)
        threading.Thread(target=stand_in.serve_forever, daemon=True).start()
        self.addCleanup(stand_in.server_close)
        self.addCleanup(stand_in.shutdown)
        local = "http://127.0.0.1:%d" % stand_in.server_port
        dashboard = self.start()
        review = self.state / "reviews" / uuid.uuid4().hex
        save(review / "owner.json", {"execution_state_root": str((self.state / "jobs").resolve()), "owner_profile": "x"})
        save(review / "receipt.json", {"status": "ready", "url": local, "local_url": local})
        save(review / "control.json", {"page_key": "the-key"})
        rd.record_run_progress(self.state, dashboard["run_id"], "scope", "active", review_id=review.name)
        places = {"schema_version": 1, "available": True, "sites": {"a -> b": {"total": 1, "sites": [{"name": "x" * (2 * 1024 * 1024)}]}}}
        Review.answer = json.dumps(places).encode()
        self.assertGreater(len(Review.answer), 1024 * 1024)
        code, raw, _ = request(dashboard["url"] + "/api/structure")
        self.assertEqual((code, len(raw)), (200, len(Review.answer)))
        self.assertEqual(json.loads(raw), places)
        # The review was asked as its own page asks it: with the cookie its key brings, from its own origin.
        self.assertEqual(asked, [("/?key=the-key", None, None), ("/api/structure", "nanolize_review_stand_in=held", local)])
        # An answer over the limit is refused, never cut into something that is no answer.
        Review.answer = b"[" + b" " * rd.MAX_STRUCTURE_ANSWER + b"]"
        code, raw, _ = request(dashboard["url"] + "/api/structure")
        self.assertEqual((code, json.loads(raw)), (502, {"error": "The answer is too large to show here"}))
        # A browser's request that is not this page's own is refused before the review is asked.
        del asked[:]
        for site in ("same-site", "cross-site"):
            self.assertEqual(request(dashboard["url"] + "/api/structure", headers={"Sec-Fetch-Site": site})[0], 403)
        self.assertEqual(asked, [])
        Review.answer = b'{"schema_version": 1, "available": false, "reason": "no_report"}'
        self.assertEqual(request(dashboard["url"] + "/api/structure", headers={"Sec-Fetch-Site": "same-origin"})[0], 200)

    def test_steps_with_ids_update_only_those_steps(self):
        run_id = self.start()["run_id"]
        record = lambda steps: rd.record_run_progress(self.state, run_id, "discover", "active", steps=steps)
        record([{"id": "env", "label": "173 passed", "status": "done"}, {"id": "evidence", "status": "active"}])
        view = record([{"id": "evidence", "status": "done"}, {"id": "manifest", "status": "active"}])
        self.assertEqual(view["stages"]["discover"]["steps"], [
            {"id": "env", "label": "173 passed", "status": "done"},
            {"id": "evidence", "status": "done"}, {"id": "manifest", "status": "active"}])
        # The index step and the bind to it are steps of the flow: named by id, they need no label.
        view = record([{"id": "graph", "status": "skipped"}, {"id": "bind", "status": "skipped"},
                       {"id": "notes", "label": "Notes written", "status": "done"}])
        self.assertEqual([(step["id"], step["status"]) for step in view["stages"]["discover"]["steps"]],
                         [("env", "done"), ("evidence", "done"), ("manifest", "active"), ("graph", "skipped"), ("bind", "skipped"),
                          ("notes", "done")])
        self.assertNotIn("label", view["stages"]["discover"]["steps"][4])
        with self.assertRaisesRegex(ValueError, "label"):
            record([{"id": "unknown", "status": "done"}])  # outside the flow, a new step needs a label
        with self.assertRaisesRegex(ValueError, "at most 12"):
            record([{"id": "s%d" % index, "label": "x", "status": "done"} for index in range(8)])
        # A row naming its id without a status relabels that step and keeps its status.
        steps = {step["id"]: step for step in record([{"id": "env", "label": "42 capabilities"}, {"id": "doctor"}])["stages"]["discover"]["steps"]}
        self.assertEqual((steps["env"]["label"], steps["env"]["status"], steps["doctor"]["status"]), ("42 capabilities", "done", "pending"))
        with self.assertRaisesRegex(ValueError, "all name an id"):
            record([{"id": "env", "status": "done"}, {"label": "Loose", "status": "done"}])
        self.assertEqual(record([{"label": "Only", "status": "active"}])["stages"]["discover"]["steps"],
                         [{"label": "Only", "status": "active"}], "rows without ids still replace the list")
        self.assertEqual(record([])["stages"]["discover"]["steps"], [])

    def test_a_progress_call_that_says_nothing_new_adds_no_event(self):
        # A run's record held its opening sentence five times (tqdm, 2026-11-17): every call that passed only steps
        # appended an event with the summary an earlier call had given.
        run_id = self.start()["run_id"]
        said = lambda view: [(event["stage"], event["status"], event["message"]) for event in view["events"]]
        opening = ("discover", "active", "Preparing the test environment")
        view = rd.record_run_progress(self.state, run_id, "discover", "active", summary=opening[2])
        self.assertEqual(said(view), [opening])
        for steps in ([{"id": "env", "status": "active"}], [{"id": "env", "status": "done"}, {"id": "evidence", "status": "active"}]):
            view = rd.record_run_progress(self.state, run_id, "discover", "active", steps=steps)
        self.assertEqual(said(view), [opening])  # before: the opening sentence three times
        # What such a call records is recorded all the same, and the stage keeps its summary.
        self.assertEqual([step["status"] for step in view["stages"]["discover"]["steps"]], ["done", "active"])
        self.assertEqual(view["stages"]["discover"]["summary"], opening[2])
        # Nor does the same sentence said again for the same stage and status.
        view = rd.record_run_progress(self.state, run_id, "discover", "active", summary=opening[2], metrics=[{"label": "Tests", "value": "174"}])
        self.assertEqual(said(view), [opening])
        self.assertEqual(view["stages"]["discover"]["metrics"], [{"label": "Tests", "value": "174"}])
        # A new sentence is an event; so is a change of status, which repeats no earlier sentence when it gives none
        # (the page then names the stage and the status).
        view = rd.record_run_progress(self.state, run_id, "discover", "active", summary="Mapping capabilities")
        self.assertEqual(said(view)[1:], [("discover", "active", "Mapping capabilities")])
        view = rd.record_run_progress(self.state, run_id, "discover", "done")
        self.assertEqual(said(view)[2:], [("discover", "done", "")])
        view = rd.record_run_progress(self.state, run_id, "discover", "done", steps=[{"id": "doctor", "status": "done"}])
        self.assertEqual(len(said(view)), 3)
        # Another stage's first word is always one, also without a summary.
        view = rd.record_run_progress(self.state, run_id, "scope", "active")
        self.assertEqual(said(view)[3:], [("scope", "active", "")])

    def test_the_tool_says_how_long_its_texts_may_be(self):
        # A host's step label of more than 80 characters was refused ("steps label exceeds 80 characters"), and with
        # it a whole batch of calls: the tool's description named the 12 rows and not one of the three lengths.
        from nanolize import operations
        (described,) = [tool["description"] for tool in operations.operation_catalog() if tool["name"] == "record_run_progress"]
        described = " ".join(described.split())
        for limit, what in ((rd.MAX_SUMMARY, "summary"), (rd.MAX_LABEL, "label"), (rd.MAX_VALUE, "value")):
            self.assertRegex(described, r"%s[^.]*\b%d characters" % (what, limit))
        self.assertIn("refused", described)  # longer text is not cut: the call is refused, and says which text
        run_id = self.start()["run_id"]
        for field, call in (("summary", dict(summary="x" * (rd.MAX_SUMMARY + 1))),
                            ("steps label", dict(steps=[{"label": "x" * (rd.MAX_LABEL + 1), "status": "done"}])),
                            ("metrics value", dict(metrics=[{"label": "x", "value": "y" * (rd.MAX_VALUE + 1)}]))):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, field + " exceeds"):
                rd.record_run_progress(self.state, run_id, "discover", "active", **call)

    def test_restart_serves_the_same_run_on_its_port(self):
        receipt = self.start()
        rd.record_run_progress(self.state, receipt["run_id"], "discover", "active", summary="Mapping",
                               steps=[{"id": "env", "label": "Test environment", "status": "done"}])
        with self.assertRaises(ValueError):
            rd.record_run_progress(self.state, receipt["run_id"], "discover", "active",
                                   steps=[{"id": "Bad Id!", "label": "x", "status": "done"}])
        restarted = rd.restart_run_dashboard(self.state, receipt["run_id"])
        self.assertEqual(restarted["url"], receipt["link"])  # the same address and the same key
        self.assertEqual(restarted["status"], "ready")
        opened(restarted)  # through its link again: the new worker gives a cookie of its own
        view = json.loads(request(receipt["url"] + "/api/run")[1])
        self.assertEqual(view["stages"]["discover"]["steps"], [{"label": "Test environment", "id": "env", "status": "done"}])
        with self.assertRaises(ValueError):
            rd.restart_run_dashboard(self.state, "f" * 32)

    def test_cli_matches_the_core_operations(self):
        environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        def cli(*argv):
            result = subprocess.run([sys.executable, "-m", "nanolize", *argv, "--json"], capture_output=True,
                                    text=True, env=environment, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        started = cli("run-dashboard", str(self.root), "--state-root", str(self.state))
        self.addCleanup(rd.stop_run_dashboard, self.state, started["run_id"])
        metrics = self.base / "metrics.json"
        metrics.write_text(json.dumps([{"label": "Capabilities", "value": "2"}]))
        view = cli("run-progress", started["run_id"], "--state-root", str(self.state), "--stage", "discover",
                   "--status", "done", "--summary", "Mapped", "--metrics", str(metrics))
        self.assertEqual(view["stages"]["discover"]["metrics"], [{"label": "Capabilities", "value": "2"}])
        # Discovery is done and no review exists yet: the page focuses stage 02, and so does the status.
        self.assertEqual(cli("run-dashboard-status", started["run_id"], "--state-root", str(self.state))["current_stage"], "scope")
        self.assertEqual(cli("run-dashboard-stop", started["run_id"], "--state-root", str(self.state))["status"], "stopped")

    def test_page_language_is_chosen_per_run_and_kept_on_restart(self):
        page = lambda url: request(url + "/detail")[1].decode()
        english = self.start()
        self.assertEqual(english["language"], "en")
        self.assertIn('<html lang="en">', page(english["url"]))
        chinese = self.start(language="zh-CN")
        self.assertEqual(chinese["language"], "zh-CN")
        code, body, headers = request(chinese["url"] + "/detail")
        self.assertEqual(code, 200)
        self.assertIn('<html lang="zh-CN">', body.decode())
        self.assertIn('<script src="/run-dashboard.js"></script>', body.decode())
        self.assertNotIn("unsafe-inline", headers["Content-Security-Policy"])
        self.assertEqual(json.loads(request(chinese["url"] + "/api/run")[1])["language"], "zh-CN")
        self.assertEqual(rd.run_dashboard_status(self.state, chinese["run_id"])["language"], "zh-CN")
        # Restart keeps the saved language unless asked to switch.
        again = opened(rd.restart_run_dashboard(self.state, chinese["run_id"]))
        self.assertEqual(again["language"], "zh-CN")
        self.assertIn('<html lang="zh-CN">', page(chinese["url"]))
        switched = opened(rd.restart_run_dashboard(self.state, chinese["run_id"], language="en"))
        self.assertEqual((switched["language"], switched["link"]), ("en", chinese["link"]))
        self.assertIn('<html lang="en">', page(chinese["url"]))
        # An invalid language is refused before the running page is touched.
        with self.assertRaises(ValueError):
            rd.restart_run_dashboard(self.state, chinese["run_id"], language="cn")
        self.assertEqual(rd.run_dashboard_status(self.state, chinese["run_id"])["status"], "ready")

    def test_invalid_language_creates_nothing(self):
        for language in ("zh", "cn", "", None, ["en"], "zh-CN\n"):
            with self.subTest(language=language), self.assertRaises(ValueError):
                rd.start_run_dashboard(self.root, self.state, language=language)
        self.assertFalse(self.state.exists())

    def test_one_page_serves_every_language(self):
        assets = ROOT / "src" / "nanolize" / "assets"
        self.assertEqual(sorted(path.name for path in assets.glob("run-dashboard*.html")), ["run-dashboard.html"])
        page = (assets / "run-dashboard.html").read_text(encoding="utf-8")
        self.assertIn('<html lang="en">', page)
        self.assertEqual(rd.LANGUAGES, ("en", "zh-CN"))
        # Every marked text and attribute is in the script's translated page text.
        script = (assets / "run-dashboard.js").read_text(encoding="utf-8")
        marked = re.findall(r'data-i18n>(?:<i [^>]*></i>)?([^<]+)<', page)
        marked += re.findall(r'(?:aria-label|title)="([^"]+)"[^>]*data-i18n-attr', page)
        self.assertGreaterEqual(len(marked), 12)
        for text in marked:
            self.assertIn(json.dumps(text.strip().replace("&amp;", "&"), ensure_ascii=False), script, text)
        # The way back to the overview (the page the run's link opens) is among them, as text and as a title.
        # It is a button, as the overview's way to this page is.
        self.assertIn('<a class="button masthead-back" href="/" title="Back to the overview of this run" data-i18n-attr="title" data-i18n>'
                      'Overview</a>', page)
        self.assertLessEqual({"Overview", "Back to the overview of this run"}, set(marked))

    def test_cli_cn_flag_selects_the_chinese_page(self):
        environment = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        def cli(*argv):
            result = subprocess.run([sys.executable, "-m", "nanolize", *argv, "--json"], capture_output=True,
                                    text=True, env=environment, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        started = cli("run-dashboard", str(self.root), "--state-root", str(self.state), "--cn")
        self.addCleanup(rd.stop_run_dashboard, self.state, started["run_id"])
        self.assertEqual(started["language"], "zh-CN")
        self.assertIn('<html lang="zh-CN">', request(started["url"])[1].decode())  # the command prints the page's link
        restarted = cli("run-dashboard-restart", started["run_id"], "--state-root", str(self.state), "--en")
        self.assertEqual((restarted["language"], restarted["url"]), ("en", started["url"]))
        self.assertIn('<html lang="en">', request(started["url"])[1].decode())
        both = subprocess.run([sys.executable, "-m", "nanolize", "run-dashboard-restart", started["run_id"],
                               "--state-root", str(self.state), "--cn", "--en"], capture_output=True, text=True,
                              env=environment, timeout=60)
        self.assertNotEqual(both.returncode, 0)



class RunPageLifecycleTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.state = self.base / "state"

    def start(self):
        receipt = rd.start_run_dashboard(self.repo, self.state)
        self.addCleanup(lambda: rd.stop_run_dashboard(self.state, receipt["run_id"]))
        return opened(receipt)

    def records(self, run_id, name):
        return json.loads((self.state / "runs" / run_id / name).read_text())

    def test_restart_moves_to_a_new_port_when_another_process_holds_the_old_one(self):
        started = self.start()
        old = port_of(started["url"])
        rd.stop_run_dashboard(self.state, started["run_id"])
        held = blocker(old)
        self.addCleanup(held.close)
        moved = rd.restart_run_dashboard(self.state, started["run_id"])
        self.assertNotEqual(port_of(moved["url"]), old)
        self.assertEqual(moved["previous_port"], old)
        self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["status"], "ready")

    def test_restart_does_not_move_after_a_failure_unrelated_to_the_port(self):
        started = self.start()
        rd.stop_run_dashboard(self.state, started["run_id"])
        with patch.object(rd, "_spawn", side_effect=OSError("worker failed to start")) as spawn, \
                self.assertRaisesRegex(OSError, "worker failed"):
            rd.restart_run_dashboard(self.state, started["run_id"])
        self.assertEqual(spawn.call_count, 1, "a free previous port is not swapped for another")

    def test_a_failed_start_leaves_the_run_manageable(self):
        started = self.start()
        old = port_of(started["url"])
        rd.stop_run_dashboard(self.state, started["run_id"])
        held = blocker(old)
        with self.assertRaises(OSError):
            rd.restart_run_dashboard(self.state, started["run_id"], port=old)  # an explicit port is never swapped
        self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["status"], "stopped")
        self.assertEqual(rd.stop_run_dashboard(self.state, started["run_id"])["status"], "stopped")
        held.close()
        self.assertEqual(port_of(rd.restart_run_dashboard(self.state, started["run_id"])["url"]), old)

    def test_an_abandoned_start_reads_as_stopped(self):
        started = self.start()
        rd.stop_run_dashboard(self.state, started["run_id"])
        receipt = self.records(started["run_id"], "receipt.json")
        path = self.state / "runs" / started["run_id"] / "receipt.json"
        save(path, {**receipt, "status": "starting", "starting_epoch": time.time()})
        self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["status"], "starting")
        for stale in ({"starting_epoch": time.time() - 3600}, {}):  # its starter died, or an older record
            save(path, {**receipt, "status": "starting", **stale})
            self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["status"], "stopped")

    def test_stop_returns_once_the_port_is_free_even_for_another_processs_page(self):
        started = self.start()
        child = rd._CHILDREN.pop(started["run_id"])  # as when the CLI stops a page the MCP server started
        rd.stop_run_dashboard(self.state, started["run_id"])
        blocker(port_of(started["url"])).close()  # binds at once: the worker has released its socket
        child.wait(timeout=10)

    def test_the_control_token_never_reaches_a_process_that_took_a_stale_port(self):
        started = self.start()
        port = port_of(started["url"])
        rd.stop_run_dashboard(self.state, started["run_id"])
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        directory = self.state / "runs" / started["run_id"]
        save(directory / "process.json", {"pid": dead.pid, "status": "ready"})  # a SIGKILLed worker's records
        receipt = json.loads((directory / "receipt.json").read_text())
        save(directory / "receipt.json", {**receipt, "status": "ready"})
        seen = []
        server = stranger(port, seen)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["status"], "unavailable")
        self.assertEqual(rd.stop_run_dashboard(self.state, started["run_id"])["status"], "stopped")
        self.assertEqual(seen, [], "the stranger on the old port received a control request")

    def test_control_reaches_the_worker_by_its_own_url_before_the_receipt_names_it(self):
        started = self.start()
        record = self.records(started["run_id"], "process.json")
        self.assertEqual((record["url"], record["identity"]["pid"]), (started["url"], record["pid"]))
        # A restart moved the page; the receipt still names the old port, now someone else's.
        held = blocker(0)
        old_port = held.getsockname()[1]
        held.close()
        seen = []
        server = stranger(old_port, seen)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        path = self.state / "runs" / started["run_id"] / "receipt.json"
        save(path, {**self.records(started["run_id"], "receipt.json"), "url": f"http://127.0.0.1:{old_port}",
                    "status": "starting", "starting_epoch": time.time()})
        status = rd.run_dashboard_status(self.state, started["run_id"])
        self.assertEqual((status["status"], status["url"]), ("ready", started["link"]))
        self.assertEqual(rd.stop_run_dashboard(self.state, started["run_id"])["status"], "stopped")
        self.assertEqual(seen, [])

    def test_restart_terminates_a_worker_that_no_longer_answers(self):
        started = self.start()
        pid = self.records(started["run_id"], "process.json")["pid"]

        def kill():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.addCleanup(kill)
        os.kill(pid, signal.SIGSTOP)  # alive but unable to answer
        with patch.dict(rd.TERMINATE_WAIT, {signal.SIGTERM: 0.3}):
            restarted = rd.restart_run_dashboard(self.state, started["run_id"])
        self.assertEqual(restarted["url"], started["link"], "the stuck worker released its port")
        self.assertNotIn("previous_port", restarted)
        self.assertNotEqual(self.records(started["run_id"], "process.json")["pid"], pid)
        gone = process_identity(pid)
        self.assertTrue(gone is None or gone["zombie"], "the stuck worker was stopped")
        self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["status"], "ready")

    def test_an_exiting_worker_leaves_a_newer_workers_records_alone(self):
        started = self.start()
        child = rd._CHILDREN.pop(started["run_id"])
        directory = self.state / "runs" / started["run_id"]
        newer = {"pid": os.getpid(), "status": "ready", "url": "http://127.0.0.1:9", "identity": None}
        save(directory / "process.json", newer)  # as if a restart already registered another worker
        receipt = self.records(started["run_id"], "receipt.json")
        child.send_signal(signal.SIGTERM)
        child.wait(timeout=10)
        self.assertEqual(self.records(started["run_id"], "process.json"), newer)
        self.assertEqual(self.records(started["run_id"], "receipt.json"), receipt)
        save(directory / "process.json", {**newer, "status": "stopped"})

    def test_control_requests_are_signed_once_and_never_carry_the_token(self):
        started = self.start()
        token = self.records(started["run_id"], "control.json")["token"]
        status = started["url"] + "/_control/status"
        call = lambda path, header: request(started["url"] + path, data=b"" if path.endswith("stop") else None,
                                             headers={"Authorization": header} if header else {})[0]
        signed = rd._signature(token, "/_control/status")
        self.assertEqual(call("/_control/status", signed), 200)
        self.assertEqual(call("/_control/status", signed), 401, "a signature works once")
        self.assertEqual(call("/_control/stop", signed.replace(signed.split(":")[1], "f" * 32)), 401)
        self.assertEqual(call("/_control/stop", rd._signature(token, "/_control/status")), 401, "bound to its path")
        self.assertEqual(call("/_control/status", rd._signature(token, "/_control/status", int(time.time()) - 300)), 401)
        self.assertEqual(call("/_control/status", "Bearer " + token), 401)
        self.assertEqual(call("/_control/status", None), 401)
        self.assertNotIn(token, signed)
        self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["status"], "ready")
        self.assertEqual(request(status, headers={"Authorization": rd._signature("wrong", "/_control/status")})[0], 401)

    def link_job(self, run_id, status):
        """A review and job owned by this state root, linked to the run, with the given public status."""
        review_id = uuid.uuid4().hex
        review = self.state / "reviews" / review_id
        save(review / "owner.json", {"execution_state_root": str((self.state / "jobs").resolve()), "owner_profile": review_id})
        save(review / "receipt.json", {"status": "ready", "url": "http://127.0.0.1:9"})
        rd.record_run_progress(self.state, run_id, "scope", "active", review_id=review_id)
        job = self.state / "jobs" / "jobs" / uuid.uuid4().hex
        save(job / "config.json", {"owner_profile": review_id, "created_epoch": time.time() + 5})
        save(job / "public.json", {"status": status})
        return job

    def test_an_unviewed_page_stops_once_its_job_has_finished(self):
        with patch.dict(os.environ, {"NANOLIZE_PAGE_IDLE_SECONDS": "1"}):
            running, finished = self.start(), self.start()
        self.link_job(running["run_id"], "running")
        self.link_job(finished["run_id"], "succeeded")
        deadline = time.monotonic() + 15
        while self.records(finished["run_id"], "receipt.json")["status"] != "stopped" and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual(self.records(finished["run_id"], "receipt.json")["status"], "stopped")
        self.assertEqual(self.records(running["run_id"], "process.json")["status"], "ready", "a running job keeps its page")
        rd._CHILDREN[finished["run_id"]].wait(timeout=10)
        self.assertEqual(rd.run_dashboard_status(self.state, finished["run_id"])["status"], "stopped")
        self.assertNotIn(finished["run_id"], rd._CHILDREN, "the stopped page's process is reaped")

    def test_the_report_a_job_generated_is_read_at_its_run_page_and_nothing_else_of_the_machine_is(self):
        """Before, stage 06 said "Report site: generated" and offered no way to it: the report lay in the job's
        private state, and reading it took its path on the machine."""
        started = self.start()
        url = started["url"]
        job = self.link_job(started["run_id"], "completed_with_gaps")
        page = lambda path, **options: request(url + path, **options)
        self.assertEqual(page("/report/")[0], 404, "a job that generated none has none")
        self.assertNotIn("report", json.loads(page("/api/run")[1])["progress"])
        site = job / ("report-site-" + "a" * 24)
        site.mkdir()
        (site / "index.html").write_text("<!doctype html><title>report</title><script>1</script>")
        (site / "data.json").write_text('{"report_id": "r1"}')
        (site / "evidence.json").write_text('{"checks": []}')
        (site / "metrics.csv").write_text("capability_id\n")
        save(job / "report-site.json", {"status": "generated", "site_dir": str(site), "index_path": str(site / "index.html")})
        view = json.loads(page("/api/run")[1])
        self.assertEqual(view["progress"]["report"], {"route": "/report/"})
        self.assertNotIn(str(self.base), json.dumps(view), "the page is told the route, never the report's path")
        code, raw, headers = page("/report/")
        self.assertEqual((code, raw), (200, (site / "index.html").read_bytes()))
        # A report's page carries its own script and style, as the selection page does: it is sent under that policy.
        self.assertIn("script-src 'unsafe-inline'", headers["Content-Security-Policy"])
        self.assertEqual(page("/report/index.html")[1], raw)
        self.assertEqual(json.loads(page("/report/data.json")[1]), {"report_id": "r1"})
        self.assertEqual(json.loads(page("/report/evidence.json")[1]), {"checks": []})
        # Only who opened the page's link reads it, and only the report's page and the two records it links.
        self.assertEqual(page("/report/", cookie=False)[0], 401)
        for path in ("/report/metrics.csv", "/report/nanolize-report-site.json", "/report/../config.json", "/report"):
            self.assertEqual(page(path)[0], 404, path)
        # A record that names anything but a report directory of this job names no site.
        outside = self.base / ("report-site-" + "b" * 24)
        outside.mkdir()
        (outside / "index.html").write_text("elsewhere")
        linked = job / ("report-site-" + "c" * 24)
        linked.symlink_to(outside, target_is_directory=True)
        other = job / "private"
        other.mkdir()
        (other / "index.html").write_text("private")
        for named in (outside, linked, other, job, "", None, 7):
            with self.subTest(named=str(named)):
                save(job / "report-site.json", {"status": "generated", "site_dir": named if not isinstance(named, Path) else str(named)})
                self.assertEqual(page("/report/")[0], 404)
                self.assertNotIn("report", json.loads(page("/api/run")[1])["progress"])
        # A file of the site that is a link is not read either.
        save(job / "report-site.json", {"status": "generated", "site_dir": str(site)})
        (site / "data.json").unlink()
        (site / "data.json").symlink_to(job / "config.json")
        self.assertEqual((page("/report/")[0], page("/report/data.json")[0]), (200, 404))

    def test_the_delivered_copy_is_uploaded_once_and_only_from_the_page(self):
        tools, log = self.base / "bin", self.base / "gh-calls.txt"
        tools.mkdir()
        (tools / "gh").write_text("#!/bin/sh\necho \"$@\" >> " + str(log) + "\n[ \"$2\" = view ] && exit 1\n"
                                  "echo https://github.com/owner/$3\n")
        (tools / "gh").chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(tools) + os.pathsep + os.environ["PATH"]}):
            started = self.start()
        url = started["url"] + "/api/export/upload"
        post = lambda origin: request(url, data=b"{}", headers={"Content-Type": "application/json", **({"Origin": origin} if origin else {})})
        self.assertEqual(post(None)[0], 403, "a page elsewhere cannot trigger an upload")
        job = self.link_job(started["run_id"], "delivered_with_failures")
        self.assertEqual(post(started["url"])[0], 409, "nothing is uploaded before the job saved its copy")
        copy = self.base / "repo-nanolized-20261109-031500"
        copy.mkdir()
        save(job / "export.json", {"schema_version": 1, "name": copy.name, "path": str(copy), "commit": "a" * 40,
                                   "created_at": "2026-11-09T03:15:00+08:00", "status": "saved", "url": None})
        view = json.loads(request(started["url"] + "/api/run")[1])
        self.assertEqual((view["progress"]["export"]["status"], view["progress"]["export"]["name"]), ("saved", copy.name))
        self.assertNotIn(str(self.base), json.dumps(view), "the page names the copy, never its local path")
        code, raw, _ = post(started["url"])
        self.assertEqual((code, json.loads(raw)), (200, {"status": "uploaded", "url": "https://github.com/owner/" + copy.name}))
        self.assertEqual(post(started["url"])[0], 200)
        [call] = [line for line in log.read_text().splitlines() if "create" in line]  # the second click pushes nothing
        self.assertEqual(call, f"repo create {copy.name} --private --source {copy} --remote origin --push")
        self.assertEqual(json.loads((job / "export.json").read_text())["status"], "uploaded")

    def test_a_failed_upload_names_no_path_and_a_half_finished_one_is_pushed_on_retry(self):
        tools, log = self.base / "bin", self.base / "gh-calls.txt"
        tools.mkdir()
        mode, created = self.base / "gh-mode", self.base / "gh-created"
        (tools / "gh").write_text(f"""#!/bin/sh
echo "$@" >> {log}
if [ "$2" = view ]; then [ -f {created} ] && echo https://github.com/owner/$3 && exit 0; echo "no such repository" >&2; exit 1; fi
case "$(cat {mode})" in silent) exit 1;; pushfail) touch {created}; echo "failed to push to /home/someone/secret" >&2; exit 1;; esac
""")
        (tools / "gh").chmod(0o755)
        with patch.dict(os.environ, {"PATH": str(tools) + os.pathsep + os.environ["PATH"]}):
            started = self.start()
        job = self.link_job(started["run_id"], "succeeded")
        copy, remote = self.base / "repo-nanolized-20261109-031500", self.base / "remote.git"
        copy.mkdir()
        git = lambda *argv, cwd=copy: subprocess.run(["git", *argv], cwd=cwd, check=True, capture_output=True)
        git("init", "-q")
        git("-c", "user.name=Fixture", "-c", "user.email=test@example.test", "commit", "-q", "--allow-empty", "-m", "Delivered")
        git("init", "-q", "--bare", str(remote), cwd=self.base)
        # GitHub stands in as a local bare repository; no request leaves this machine.
        git("config", f"url.{remote}.insteadOf", "https://github.com/owner/" + copy.name)
        save(job / "export.json", {"schema_version": 1, "name": copy.name, "path": str(copy), "status": "saved", "url": None})
        post = lambda: request(started["url"] + "/api/export/upload", data=b"{}",
                               headers={"Content-Type": "application/json", "Origin": started["url"]})
        record = lambda: json.loads((job / "export.json").read_text())
        mode.write_text("silent")
        code, raw, _ = post()
        self.assertEqual((code, json.loads(raw)), (502, {"error": "gh exited with status 1"}), "an empty failure is not a success")
        self.assertEqual((record()["status"], record()["upload_error"]), ("saved", "gh exited with status 1"))
        mode.write_text("pushfail")  # gh created the repository, then its push failed
        code, raw, _ = post()
        self.assertEqual((code, json.loads(raw)["error"]), (502, "failed to push to <path>"))
        self.assertEqual(json.loads(request(started["url"] + "/api/run")[1])["progress"]["export"]["status"], "saved")
        mode.write_text("")
        code, raw, _ = post()
        self.assertEqual((code, json.loads(raw)), (200, {"status": "uploaded", "url": "https://github.com/owner/" + copy.name}))
        self.assertEqual(len([line for line in log.read_text().splitlines() if "create" in line]), 2, "not created again")
        git("rev-parse", "--verify", "main", cwd=remote)  # the retry pushed the copy

    def test_an_upload_clears_the_cached_view_so_the_link_shows_at_once(self):
        server = rd.DashboardServer(self.state, "a" * 32, control_token="unused")
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        server.language = lambda: "en"  # no run is recorded behind this server
        opened({"url": server.page_url})
        server.cache = (time.monotonic(), {"progress": {"export": {"status": "saved"}}})  # a finished run's 15 s cache
        server.upload = lambda: (200, {"status": "uploaded", "url": "https://github.com/owner/x"})
        code, _, _ = request(server.url + "/api/export/upload", data=b"{}",
                             headers={"Content-Type": "application/json", "Origin": server.url})
        self.assertEqual((code, server.cache), (200, (0.0, None)))

    def test_a_timed_out_upload_records_no_local_path(self):
        job, copy = self.base / "job", self.base / "repo-nanolized-20261109-031500"
        copy.mkdir()
        save(job / "export.json", {"name": copy.name, "path": str(copy), "status": "saved"})

        def run(argv, **options):
            if "view" in argv:
                return subprocess.CompletedProcess(argv, 1, "", "no such repository")
            raise subprocess.TimeoutExpired(argv, 300)
        with patch.object(rd.subprocess, "run", side_effect=run):
            code, reply = rd.DashboardServer.upload(type("Server", (), {"_job_dir": lambda self: job})())
        self.assertEqual(code, 502)
        saved = json.loads((job / "export.json").read_text())["upload_error"]
        self.assertEqual(reply["error"], saved)
        self.assertIn("'--source', '<path>'", saved)  # the timeout names the command; its path is removed
        self.assertNotIn(str(self.base), saved)

    def test_a_page_unviewed_during_a_long_job_stays_after_the_job_ends(self):
        with patch.dict(os.environ, {"NANOLIZE_PAGE_IDLE_SECONDS": "3"}):
            started = self.start()
        job = self.link_job(started["run_id"], "running")
        time.sleep(4)  # longer than the idle limit, without a single request
        save(job / "public.json", {"status": "succeeded"})
        time.sleep(2.25)
        self.assertEqual(self.records(started["run_id"], "process.json")["status"], "ready",
                         "idle time counts from when the job was seen finished, not from the last request")
        deadline = time.monotonic() + 15
        while self.records(started["run_id"], "receipt.json")["status"] != "stopped" and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual(self.records(started["run_id"], "receipt.json")["status"], "stopped")

    def test_status_reports_agent_stages_done_once_a_job_exists_and_a_dead_review_as_stopped(self):
        started = self.start()
        rd.record_run_progress(self.state, started["run_id"], "discover", "active")
        review = self.state / "reviews" / uuid.uuid4().hex
        save(review / "owner.json", {"execution_state_root": str((self.state / "jobs").resolve()), "owner_profile": "x"})
        save(review / "receipt.json", {"status": "ready", "url": "http://127.0.0.1:9"})
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        save(review / "process.json", {"pid": dead.pid, "status": "ready"})  # its service died without recording it
        rd.record_run_progress(self.state, started["run_id"], "scope", "active", review_id=review.name)
        self.assertEqual(rd.run_view(self.state, started["run_id"])["review"]["status"], "stopped")
        save(review / "process.json", {"pid": os.getpid(), "status": "ready"})
        with patch.object(rd, "_worker_alive", return_value={"pid": os.getpid()}):
            self.assertEqual(rd.run_view(self.state, started["run_id"])["review"]["status"], "ready")
            self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["stages"], {"discover": "active", "scope": "active"})
        # As on the page, a selection service that stopped before Submit fails stage 02.
        self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["stages"], {"discover": "active", "scope": "failed"})
        self.link_job(started["run_id"], "running")
        self.assertEqual(rd.run_dashboard_status(self.state, started["run_id"])["stages"], {"discover": "done", "scope": "done"})

    def test_the_view_shows_the_scope_check_of_the_review_and_of_the_job(self):
        started = self.start()
        job = self.link_job(started["run_id"], "running")
        view = rd.run_view(self.state, started["run_id"])
        review = self.state / "reviews" / view["review"]["review_id"]
        # A review that asked for no check: the view has no word of one, as before.
        self.assertNotIn("scope_check", view["review"])
        self.assertNotIn("scope_check", view["progress"])
        # The review's check is of the selection it opened with; the job's is of the selection that was sent.
        save(review / "scope-check.json", {"mode": "block", "report": scope_report()})
        save(job / "scope-check.json", {"mode": "block", "report": scope_report(), "decision": "waived", "reason": SCOPE_REASON})
        view = rd.run_view(self.state, started["run_id"])
        self.assertEqual(view["review"]["scope_check"], {**PUBLIC_SCOPE, "reason": False})
        self.assertEqual(view["progress"]["scope_check"], {**PUBLIC_SCOPE, "decision": "waived", "reason": True})
        # The page is served to whoever has its link: no file of a finding, no line, no symbol, no reason.
        _, body, _ = request(started["url"] + "/api/run")
        self.assertEqual(json.loads(body)["progress"]["scope_check"]["decision"], "waived")
        for hidden in (SCOPE_REASON, SCOPE_SYMBOL, SCOPE_FILE, str(SCOPE_LINE), SECRET):
            self.assertNotIn(hidden, json.dumps(view), hidden)
            self.assertNotIn(hidden.encode(), body, hidden)
        # What a delivery says of files that came back (job_tools.deliver: how many, of which capabilities; the
        # paths stay in the job's own record) reaches the page with the job's result.
        delivered = job_record("succeeded", ["queued", "delivered"], result={"scope_drift": {"files": 2, "capabilities": {"extra": 2}}})
        view = rd.run_view(self.state, started["run_id"], job_status=lambda state_root, review, job: delivered)
        self.assertEqual(view["job"]["result"]["scope_drift"], {"files": 2, "capabilities": {"extra": 2}})

    def test_the_view_shows_the_scope_baseline_of_the_job_and_of_its_delivery_without_a_file_a_line_or_a_name(self):
        from nanolize import scope_baseline
        started = self.start()
        job = self.link_job(started["run_id"], "running")
        # A job whose selection removes no source has no record, and the view no word of one.
        self.assertNotIn("scope_baseline", rd.run_view(self.state, started["run_id"])["progress"]["freeze"])
        # The job's record for the freeze stage; what its delivery says for the delivery stage. The ids are those
        # the job's plan removes.
        save(job / "plan.json", BASELINE_PLAN)
        save(job / "scope-baseline.json", scope_baseline_record())
        said = scope_baseline.counts(scope_baseline_record(), ["config-zoo", "painting"])
        delivered = job_record("completed_with_gaps", ["queued", "completed"], result={"scope_baseline": said})
        view = rd.run_view(self.state, started["run_id"], job_status=lambda state_root, review, job: delivered)
        self.assertEqual(view["progress"]["freeze"]["scope_baseline"], {**BASELINE_SHOWN, "run": BASELINE_RUN})
        self.assertEqual(view["job"]["result"], {"scope_baseline": BASELINE_SHOWN})
        # The page is served to whoever has its link: counts and capability ids, and none of the record's names.
        for hidden in BASELINE_HIDDEN:
            self.assertNotIn(hidden, json.dumps(view), hidden)
        # The service answers with that view. (This fixture's job has no record the review's service can read, so
        # its served answer holds the freeze stage's half; the delivery's half is the view's above.)
        _, body, _ = request(started["url"] + "/api/run")
        self.assertEqual(json.loads(body)["progress"]["freeze"]["scope_baseline"], {**BASELINE_SHOWN, "run": BASELINE_RUN})
        for hidden in BASELINE_HIDDEN:
            self.assertNotIn(hidden.encode(), body, hidden)

    def test_a_corrupt_record_surfaces_instead_of_reading_as_absent(self):
        started = self.start()
        job = self.link_job(started["run_id"], "running")
        self.assertIsNone(rd._maybe(job / "preparation.json"), "a record not written yet is absent")
        self.assertEqual(json.loads(request(started["url"] + "/api/run")[1])["progress"]["freeze"]["prepare"], None)
        (job / "preparation.json").write_text("{\"all_passed\": tr")  # records are atomic: this is a real fault
        with self.assertRaisesRegex(ValueError, "not valid JSON"):
            rd._maybe(job / "preparation.json")
        code, body, _ = request(started["url"] + "/api/run")
        self.assertEqual((code, json.loads(body)), (503, {"error": "Run state is temporarily unavailable"}))
        self.assertEqual(request(started["url"] + "/api/graph")[0], 200, "routes that do not read it still answer")

    def test_progress_for_an_unknown_run_creates_nothing(self):
        self.start()
        missing = "f" * 32
        with self.assertRaisesRegex(ValueError, "No run"):
            rd.record_run_progress(self.state, missing, "discover", "active")
        self.assertFalse((self.state / "runs" / missing).exists())

    def test_new_runs_record_their_repository_for_reset(self):
        started = self.start()
        run = json.loads((self.state / "runs" / started["run_id"] / "run.json").read_text())
        self.assertEqual(run["repository"], str(self.repo))



class ScopeCheckRecordTests(unittest.TestCase):
    """The scope check a review and a job keep, as the run page is given it: classes and counts."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def test_a_record_reaches_the_page_in_classes_and_counts_with_what_the_submission_did(self):
        # Before: the run page said nothing of a scope check; the events of a job that named one were two
        # English sentences in its event list.
        path = self.base / "scope-check.json"
        self.assertIsNone(rd._scope_record(path))
        # A review's own record: the check of the selection it opened with, and its switch.
        save(path, {"mode": "block", "report": scope_report()})
        self.assertEqual(rd._scope_record(path), {**PUBLIC_SCOPE, "reason": False})
        # A job's record: what the submission did with the check, and whether a reason was written. Never its words.
        for decision, reason, told in (("waived", SCOPE_REASON, True), ("reported", None, False), ("clear", "  ", False),
                                       ("refused by " + SECRET, 7, False)):
            save(path, {"mode": "report" if decision == "reported" else "block", "report": scope_report(), "decision": decision,
                        "blocking": [SECRET], **({} if reason is None else {"reason": reason})})
            shown = rd._scope_record(path)
            with self.subTest(decision):
                self.assertEqual(shown, {**PUBLIC_SCOPE, "mode": "report" if decision == "reported" else "block",
                                         **({"decision": decision} if decision in ("waived", "reported", "clear") else {}), "reason": told})
                for hidden in (SCOPE_REASON, SCOPE_SYMBOL, SCOPE_FILE, str(SCOPE_LINE), SECRET, PRIVATE_ROOT):
                    self.assertNotIn(hidden, json.dumps(shown), hidden)
        # A check that could not be made is said as that, without its reason.
        save(path, {"mode": "block", "decision": "unavailable",
                    "report": {"schema_version": 1, "operation": "scope_check", "status": "unavailable", "reason": "OSError: " + PRIVATE_ROOT}})
        self.assertEqual(rd._scope_record(path), {"schema_version": 1, "operation": "scope_check", "mode": "block", "status": "unavailable",
                                                  "decision": "unavailable", "reason": False})
        # A record this version cannot read says nothing, and the page stands.
        broken = scope_report()
        broken["counts"]["hints"] = {"pairs": "one"}
        for value in ({"mode": "block"}, {"report": []}, [], {"mode": "block", "report": broken},
                      {"mode": "block", "report": {**scope_report(), "index": PRIVATE_ROOT}}):
            save(path, value)
            self.assertIsNone(rd._scope_record(path), value)
        path.write_text("{")
        self.assertIsNone(rd._scope_record(path))
        # Whatever a record holds that is no record: the page asks every second, and each answer must stand.
        path.write_text('{"mode": "block", "report": ' + "[" * 200000 + "]" * 200000 + "}")  # deeper than a reader goes
        self.assertIsNone(rd._scope_record(path))
        for odd in ({"without_index": None}, {"without_index": ["hints"]}, {"without_index": {"missing": "hints", "reduced": None}}):
            save(path, {"mode": "block", "report": {**scope_report(), **odd}})
            with self.subTest(odd):  # a list that is none is read as empty; the counts stand
                self.assertEqual(rd._scope_record(path), {**PUBLIC_SCOPE, "reason": False})
        for odd in ({"counts": [1]}, {"counts": {"hints": None}}, {"index": None}, {"operation": None}):
            save(path, {"mode": ["block"], "report": {**scope_report(), **odd}})
            with self.subTest(odd):
                self.assertIsNone(rd._scope_record(path))
        path.unlink()
        save(self.base / "elsewhere.json", {"mode": "block", "report": scope_report()})
        os.symlink(self.base / "elsewhere.json", path)  # a link is not the record
        self.assertIsNone(rd._scope_record(path))
        # The job's progress carries it only when the job has a record.
        job = self.base / "job"
        self.assertNotIn("scope_check", rd._job_progress(job, {}))
        save(job / "scope-check.json", {"mode": "block", "report": scope_report(), "decision": "waived", "reason": SCOPE_REASON})
        progress = rd._job_progress(job, {})
        self.assertEqual(progress["scope_check"], {**PUBLIC_SCOPE, "decision": "waived", "reason": True})
        for hidden in (SCOPE_REASON, SCOPE_SYMBOL, SCOPE_FILE, str(SCOPE_LINE)):
            self.assertNotIn(hidden, json.dumps(progress), hidden)

    def test_a_record_is_read_once_for_each_version_of_its_file(self):
        # Before: the record (tens of kilobytes on a real project) was read and reduced on every poll of the page.
        path = self.base / "scope-check.json"
        with patch.object(rd, "read_json", wraps=rd.read_json) as read:
            self.assertIsNone(rd._scope_record(path))
            self.assertEqual(read.call_count, 0, "a file that is not there is not opened")
            save(path, {"mode": "block", "report": scope_report()})
            first = rd._scope_record(path)
            self.assertEqual(first, {**PUBLIC_SCOPE, "reason": False})
            self.assertEqual([rd._scope_record(path), rd._scope_record(path), read.call_count], [first, first, 1])
            # A record written again is another version of the file, and is read again: once.
            save(path, {"mode": "report", "report": scope_report(), "decision": "reported"})
            later(path, 1)
            self.assertEqual([rd._scope_record(path)["decision"], rd._scope_record(path)["mode"], read.call_count], ["reported", "report", 2])
            # So is one that cannot be shown: it says nothing, and is not opened on every poll either.
            path.write_text("{")
            later(path, 2)
            self.assertEqual([rd._scope_record(path), rd._scope_record(path), read.call_count], [None, None, 3])
            # A review's record and a job's are two files.
            save(self.base / "job" / "scope-check.json", {"mode": "block", "report": scope_report(), "decision": "clear"})
            self.assertEqual(rd._scope_record(self.base / "job" / "scope-check.json")["decision"], "clear")
            self.assertIsNone(rd._scope_record(path))
            path.unlink()
            self.assertIsNone(rd._scope_record(path))
        # A file that could not be read just now (an error of the file system) is no answer of its version: nothing
        # is kept, and it is read again at the next poll. The record is written once, so a kept "none" would stand.
        save(path, {"mode": "block", "report": scope_report()})
        later(path, 3)
        with patch.object(rd, "read_json", side_effect=OSError(5, "Input/output error")):
            self.assertIsNone(rd._scope_record(path))
        self.assertEqual(rd._scope_record(path), {**PUBLIC_SCOPE, "reason": False})


def later(path, version):
    """Give a record that was written again a modification time of its own. The page reads each
    version of a file once (its time and size), and two writes of one size within one tick of the
    file system's clock would be one version."""
    os.utime(path, ns=(version * 10 ** 9, version * 10 ** 9))


# A job's record of its scope baseline as job_tools.freeze writes it: for each check, by its name, the cases
# it loses in the tree and what it misses; the places in kept code that use a removed name; the kept files that
# cannot be imported there; what the tree left out; and each run. Its names are the owner's.
BASELINE_CASE, BASELINE_PATH, BASELINE_MODULE, BASELINE_NAME, BASELINE_LINE = (
    "case_the_owner_named", "pkg/modeling/meta_arch_of_the_owner.py", "pkg.utils.painter_of_the_owner", "PainterOfTheOwner", 987654321)
BASELINE_HIDDEN = (SECRET, PRIVATE_ROOT, BASELINE_CASE, BASELINE_PATH, BASELINE_MODULE, BASELINE_NAME, str(BASELINE_LINE), "test_zoo", "configs/")


def scope_baseline_record(**changes):
    return {"schema_version": 1, "status": "failed",
            "checks": {
                "tests/test_zoo.py::" + SECRET: {
                    "cases": [BASELINE_CASE, "another_" + BASELINE_CASE], "exit_code": 1, "attributed": True, "batch": "original",
                    "missing": {"file": "configs/" + SECRET + ".yaml", "capabilities": ["config-zoo"], "more": 1}},
                "scenario-" + SECRET: {
                    "cases": [BASELINE_CASE], "exit_code": 1, "attributed": True, "batch": "designed",
                    "missing": {"module": BASELINE_MODULE, "name": BASELINE_NAME, "capabilities": ["painting"]}},
                "registration-" + SECRET: {"cases": None, "exit_code": 1, "attributed": True, "batch": "original", "missing": None}},
            "blocking": {},
            "violations": [{"path": BASELINE_PATH, "line": BASELINE_LINE, "name": BASELINE_NAME, "removed_module": BASELINE_MODULE,
                            "capabilities": ["painting"], "level": "function", "at_import": False, "uses_deferred": True,
                            "used_at_lines": [BASELINE_LINE]}],
            "tree": {"removed_source": 345, "removed_resources": 140, "files_changed": 6, "statements_removed": 17,
                     "statements_shortened": 3, "violations": 1, "violations_at_import": 0, "unread": 0, "head": "f" * 40,
                     "namespaces": [BASELINE_MODULE]},
            "edits": {BASELINE_PATH: [{"line": 3, "end_line": 3, "kind": "statement_removed", "names": [BASELINE_NAME], "after": ""}]},
            "removed": {"source": {BASELINE_PATH: ["painting"]}, "resources": {"configs/" + SECRET + ".yaml": ["config-zoo"]}},
            "runs": [{"plan_sha256": "a" * 64, "batch": "original", "baseline": "baseline-1", "commit": "f" * 40, "status": "failed",
                      "seconds": 12.5, "checks": 34, "failed": 3, "passed": 25, "new_findings": 3, "new_checks": 3, "attributed": True,
                      "blocking": 0, "not_repeated": 3, "no_second_verdict": 2, "not_the_scopes": 1, "undecided": 0}],
            **changes}


# What the page is given of that record: how it stands, counts and capability ids; and of its newest run.
BASELINE_SHOWN = {"status": "failed", "checks": 3, "attributed": 3, "cases_lost": 3, "unread": 0, "blocking": 0, "violations": 1,
                  "violations_at_import": 0, "removed_capabilities": ["config-zoo", "painting"], "removed_capabilities_total": 2,
                  "violation_capabilities": ["painting"], "violation_capabilities_total": 1,
                  "tree": {"removed_source": 345, "removed_resources": 140, "files_changed": 6, "statements_removed": 17,
                           "statements_shortened": 3}}
# The four counts of what the run did not confirm or decide, each by its name (job_tools.freeze._scope_run_in).
BASELINE_RUN = {"batch": "original", "status": "failed", "not_repeated": 3, "no_second_verdict": 2, "not_the_scopes": 1, "undecided": 0}
# The job's plan, as far as the page reads it for the scope baseline: the ids it shows are those the plan removes.
BASELINE_PLAN = {"selection": {"removed": ["config-zoo", "painting"]}}
BASELINE_REMOVED = {"config-zoo", "painting"}
# Without the plan the page names no id (what has the shape of an id is not known to be one) and counts them.
BASELINE_COUNTED = {**BASELINE_SHOWN, "removed_capabilities": [], "violation_capabilities": []}


class ScopeBaselineTests(unittest.TestCase):
    """A job's scope baseline as the run page is given it: how it stands, counts and capability ids."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job, self.version = Path(tmp.name) / "job", 0
        save(self.job / "plan.json", BASELINE_PLAN)

    def record(self, value):
        """Write the job's record as a later version of its file; returns what the freeze stage is given."""
        path = self.job / "scope-baseline.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value if isinstance(value, str) else json.dumps(value))
        self.version += 1
        later(path, self.version)
        progress = rd._job_progress(self.job, {})
        for hidden in BASELINE_HIDDEN:
            self.assertNotIn(hidden, json.dumps(progress), hidden)
        return progress["freeze"].get("scope_baseline")

    def test_the_freeze_stage_is_given_the_jobs_record_in_counts_and_capability_ids(self):
        # Before: the run page had nothing of a job's scope baseline but the sentences of its events.
        self.assertNotIn("scope_baseline", rd._job_progress(self.job, {})["freeze"])
        self.assertEqual(self.record(scope_baseline_record()), {**BASELINE_SHOWN, "run": BASELINE_RUN})
        # The newest run is the one told. One that found more than a job goes on with by itself stopped the job: the
        # capture that made it returned no result, so the record is what the page has while the job waits.
        stopped = {"plan_sha256": "b" * 64, "batch": "designed", "status": "failed", "seconds": 3, "checks": 93, "failed": 9,
                   "passed": 84, "new_findings": 6, "new_checks": 6, "attributed": True, "blocking": 0, "not_repeated": 0,
                   "no_second_verdict": 0, "not_the_scopes": 0, "undecided": 0, "stopped": True}
        record = scope_baseline_record()
        self.assertEqual(self.record({**record, "runs": record["runs"] + [stopped]})["run"],
                         {"batch": "designed", "status": "failed", "not_repeated": 0, "no_second_verdict": 0, "not_the_scopes": 0,
                          "undecided": 0, "stopped": True})
        # A run that confirmed nothing of what failed in the tree is undecided, and the page is given what it left
        # open, count by count. Before: the two counts of the second run in the tree were not passed on, and the
        # page said "no check gave a verdict in the tree" of a run in which 84 checks passed there.
        open_ = {"plan_sha256": "b" * 64, "batch": "designed", "status": "undecided", "seconds": 3, "checks": 93, "failed": 0,
                 "passed": 84, "new_findings": 0, "new_checks": 0, "attributed": True, "blocking": 0, "not_repeated": 4,
                 "no_second_verdict": 2, "not_the_scopes": 3, "undecided": 0}
        shown = self.record({**record, "checks": {}, "status": "undecided", "runs": record["runs"] + [open_]})
        self.assertEqual([shown["status"], shown["checks"], shown["run"]],
                         ["undecided", 0, {"batch": "designed", "status": "undecided", "not_repeated": 4, "no_second_verdict": 2,
                                           "not_the_scopes": 3, "undecided": 0}])
        # A run of a record older than the second run in the tree has neither count, and none is made up for it.
        # (Such a run, with checks that passed, was written as passed.)
        older = {**{key: value for key, value in open_.items() if key not in ("not_repeated", "no_second_verdict")}, "status": "passed"}
        self.assertEqual(self.record({**record, "runs": [older]})["run"],
                         {"batch": "designed", "status": "passed", "not_the_scopes": 3, "undecided": 0})
        # One that could not be made says its reason code and not what was raised; what an earlier run found stands.
        shown = self.record({**record, "runs": record["runs"] + [{
            "plan_sha256": "b" * 64, "batch": "designed", "status": "unavailable", "reason": "check_node_unavailable",
            "error": "CheckExecutorUnavailable: " + PRIVATE_ROOT, "seconds": 1}]})
        self.assertEqual([shown["run"], shown["checks"]], [{"batch": "designed", "status": "unavailable", "reason": "check_node_unavailable"}, 3])
        # A reason is one of the codes the freeze gives, or it is not passed on, whatever it looks like.
        for reason in (SECRET, BASELINE_MODULE, "reason_of_tomorrow", ["tree_not_built"], 3):
            with self.subTest(reason=reason):
                self.assertEqual(self.record({**record, "runs": [{"batch": "original", "status": "unavailable", "reason": reason}]})["run"],
                                 {"batch": "original", "status": "unavailable"})
        shown = self.record({**record, "checks": {}, "status": "not_prepared", "runs": [{
            "plan_sha256": "a" * 64, "batch": "original", "status": "not_prepared", "reason": "recipes_not_passed", "recipes": 3,
            "recipes_not_passed": 2, "seconds": 9}]})
        self.assertEqual([shown["status"], shown["checks"], shown["removed_capabilities"], shown["run"]],
                         ["not_prepared", 0, [], {"batch": "original", "status": "not_prepared", "reason": "recipes_not_passed", "recipes_not_passed": 2}])
        # A tree that holds a kept file that cannot be imported, or one that could not be read, attributes no check.
        checks = {name: {**item, "attributed": False} for name, item in record["checks"].items()}
        shown = self.record({**record, "checks": checks, "blocking": {BASELINE_PATH: [BASELINE_MODULE]}, "tree": {**record["tree"], "unread": 2}})
        self.assertEqual([shown[key] for key in ("checks", "attributed", "cases_lost", "blocking", "unread")], [3, 0, 0, 1, 2])
        # The record holds every place in kept code and every file that cannot be imported, and the page is given
        # their numbers whole. (The summary names twenty of a kind: counted on that, the four places that fail at
        # import, which stand after the twentieth, and five of the capabilities would be missing.)
        save(self.job / "plan.json", {"selection": {"removed": [*("removed-%d" % n for n in range(25)), *("removed-%02d" % n for n in range(23))]}})
        later(self.job / "plan.json", 1)
        many = {"blocking": {"%s.%d" % (BASELINE_PATH, n): [] for n in range(25)},
                "violations": [{**record["violations"][0], "at_import": n > 20, "capabilities": ["removed-%d" % n]} for n in range(25)]}
        shown = self.record({**record, **many})
        self.assertEqual([shown.get(key) for key in ("blocking", "blocking_or_more", "violations", "violations_or_more", "violations_at_import")],
                         [25, None, 25, None, 4])
        self.assertEqual([shown["violation_capabilities"], shown["violation_capabilities_total"]], [["removed-%d" % n for n in range(20)], 25])
        # More removed capabilities than the page names are counted.
        wide = {"check-%d" % n: {"cases": None, "exit_code": 1, "attributed": True, "batch": "original",
                                 "missing": {"module": BASELINE_MODULE, "capabilities": ["removed-%02d" % n]}} for n in range(23)}
        shown = self.record({**record, "checks": wide})
        self.assertEqual([shown["removed_capabilities"], shown["removed_capabilities_total"]], [["removed-%02d" % n for n in range(20)], 23])

    def test_the_ids_shown_are_those_of_capabilities_the_jobs_plan_removes(self):
        # A path and a module's name have the shape of a capability id. With the job's plan at hand an id is one of
        # those its selection removes, or it is not shown.
        record = scope_baseline_record()
        record["checks"]["registration-" + SECRET]["missing"] = {"module": BASELINE_MODULE,
                                                                 "capabilities": [BASELINE_PATH, BASELINE_MODULE, "painting", "kept-one"]}
        record["violations"].append({**record["violations"][0], "capabilities": [BASELINE_PATH, "config-zoo", "kept-one"]})
        path = self.job / "scope-baseline.json"
        save(path, record)
        save(self.job / "plan.json", {"selection": {"kept": ["kept-one"], "removed": ["config-zoo", "painting", 7]}})
        shown = rd._scope_baseline_record(path)
        self.assertEqual([shown["removed_capabilities"], shown["removed_capabilities_total"], shown["violation_capabilities"],
                          shown["violation_capabilities_total"], shown["violations"]], [["config-zoo", "painting"], 2, ["painting", "config-zoo"], 2, 2])
        for hidden in BASELINE_HIDDEN + ("kept-one",):
            self.assertNotIn(hidden, json.dumps(shown), hidden)
        # A delivery's result is held to them where the caller has the plan.
        from nanolize import scope_baseline
        delivered = job_record("completed_with_gaps", ["completed"], result={"scope_baseline": scope_baseline.summary(record, {})})
        self.assertEqual(rd._job_view(delivered, {"painting"})["result"]["scope_baseline"]["removed_capabilities"], ["painting"])
        # Without a plan no id is shown, and the ids are counted. Before: an id was then held to its shape alone,
        # which a path and a module's name have too, and both were shown.
        (self.job / "plan.json").unlink()
        without = rd._scope_baseline_record(path)
        self.assertEqual([without[key] for key in ("removed_capabilities", "removed_capabilities_total", "violation_capabilities",
                                                   "violation_capabilities_total", "violations", "checks")], [[], 5, [], 4, 2, 3])
        for hidden in BASELINE_HIDDEN + ("kept-one", "config-zoo", "painting"):
            self.assertNotIn(hidden, json.dumps(without), hidden)
        self.assertEqual(rd._job_view(delivered)["result"]["scope_baseline"]["removed_capabilities"], [])
        for plan in (None, [], {}, {"selection": ["painting"]}, {"selection": {"removed": "painting"}}):
            self.assertIsNone(rd._removed_capabilities(plan), plan)
        self.assertEqual(rd._removed_capabilities({"selection": {"removed": ["painting", 7, None]}}), {"painting"})

    def test_a_record_that_cannot_be_read_or_shown_says_nothing_and_the_page_stands(self):
        # The page asks every second, and each answer must stand whatever the file holds.
        record = scope_baseline_record()
        for broken in ("{", '{"checks": ' + "[" * 200000 + "]" * 200000 + "}", [], {"checks": []}, {"runs": []},
                       {**record, "checks": {"check": 3}}, {**record, "violations": {"path": BASELINE_PATH}},
                       {**record, "violations": [3]}, {**record, "blocking": 3}, {**record, "tree": [BASELINE_PATH]},
                       {**record, "checks": {"check": {"missing": {"capabilities": 3}}}},
                       {**record, "checks": {"check": {"missing": [BASELINE_PATH]}}}):
            with self.subTest(str(broken)[:60]):
                self.assertIsNone(self.record(broken))
        # What is no run, and what is none of the values a run holds, is left out; the record's counts stand.
        for runs in (None, "failed", [], [3], [[record["runs"][0]]]):
            with self.subTest(runs=runs):
                self.assertEqual(self.record({**record, "runs": runs}), BASELINE_SHOWN)
        self.assertEqual(self.record({**record, "runs": [{"batch": BASELINE_PATH, "status": SECRET, "reason": "has spaces " + SECRET,
                                                          "not_the_scopes": "1", "undecided": True, "recipes_not_passed": -1,
                                                          "not_repeated": 2.5, "no_second_verdict": [1],
                                                          "stopped": "yes", "error": SECRET}]}),
                         {**BASELINE_SHOWN, "run": {"status": None}})
        # A record without a status of the known ones, or with a tree that is none, is shown without them.
        self.assertEqual(self.record({**record, "status": SECRET, "tree": None}),
                         {**BASELINE_SHOWN, "status": None, "tree": {}, "run": BASELINE_RUN})
        # A link is not the record, as of every record the page reads.
        path = self.job / "scope-baseline.json"
        path.unlink()
        save(self.job / "elsewhere.json", record)
        os.symlink(self.job / "elsewhere.json", path)
        self.assertNotIn("scope_baseline", rd._job_progress(self.job, {})["freeze"])
        path.unlink()
        self.assertNotIn("scope_baseline", rd._job_progress(self.job, {})["freeze"])

    def test_a_file_that_could_not_be_read_just_now_is_read_again_at_the_next_poll(self):
        # Neither record changes while a job waits for its owner: an answer of "none" kept for the version of the file
        # that an error of the file system fell on would stand until the page's process is started again.
        import errno
        save(self.job / "scope-baseline.json", scope_baseline_record())
        save(self.job / "scope-check.json", {"mode": "block", "report": scope_report()})
        real, failed = rd.read_json, []

        def flaky(path, **options):
            if Path(path).name in ("scope-baseline.json", "scope-check.json") and Path(path).name not in failed:
                failed.append(Path(path).name)
                raise OSError(errno.EIO, "Input/output error")
            return real(path, **options)
        with patch.object(rd, "read_json", flaky):
            first = rd._job_progress(self.job, {})
            second = rd._job_progress(self.job, {})
        self.assertEqual(sorted(failed), ["scope-baseline.json", "scope-check.json"])
        self.assertNotIn("scope_baseline", first["freeze"])
        self.assertNotIn("scope_check", first)
        self.assertEqual(second["freeze"]["scope_baseline"], {**BASELINE_SHOWN, "run": BASELINE_RUN})
        self.assertEqual(second["scope_check"], {**PUBLIC_SCOPE, "reason": False})

    def test_a_summary_is_read_by_name_and_type(self):
        for none in (None, [], "failed", 3, [BASELINE_SHOWN]):
            self.assertIsNone(rd._scope_baseline_shown(none))
        empty = {"status": None, "checks": 0, "attributed": 0, "cases_lost": 0, "unread": 0, "blocking": 0, "violations": 0,
                 "violations_at_import": 0, "removed_capabilities": [], "removed_capabilities_total": 0, "violation_capabilities": [],
                 "violation_capabilities_total": 0, "tree": {}}
        self.assertEqual(rd._scope_baseline_shown({}), empty)
        odd = {"status": ["failed"], "checks": True, "attributed": "3", "cases_lost": -1, "unread": 2.0, "blocking": BASELINE_PATH,
               "violations": [3, None, {"at_import": "yes", "capabilities": "painting", "path": BASELINE_PATH},
                              {"at_import": True, "capabilities": ["painting", 3, "no id!", "painting", {"a": 1}], "name": BASELINE_NAME}],
               "removed_capabilities": ["config-zoo", "config-zoo", 7, "no id! " + SECRET, {"a": 1}, None],
               "failing": [{"check": "check-7", "file": BASELINE_PATH, "module": BASELINE_MODULE, "name": BASELINE_NAME}],
               "tree": {"removed_source": "9", "files_changed": True, "statements_removed": 2, "head": SECRET},
               "more": SECRET, SECRET: SECRET}
        run = {"batch": ["original"], "status": {"a": 1}, "reason": None, "undecided": 2.5, "stopped": 1,
               "not_repeated": True, "no_second_verdict": "1", "not_the_scopes": -1}
        shown = rd._scope_baseline_shown(odd, run, removed=BASELINE_REMOVED)
        self.assertEqual(shown, {**empty, "violations": 2, "violations_at_import": 1, "removed_capabilities": ["config-zoo"],
                                 "removed_capabilities_total": 1, "violation_capabilities": ["painting"], "violation_capabilities_total": 1,
                                 "tree": {"statements_removed": 2}, "run": {"status": None}})
        # Without the plan's ids: the same, with the ids counted and none named.
        self.assertEqual(rd._scope_baseline_shown(odd, run), {**shown, "removed_capabilities": [], "violation_capabilities": []})
        for hidden in BASELINE_HIDDEN + ("check-7",):
            self.assertNotIn(hidden, json.dumps(shown), hidden)
        # A list the summary cut at twenty (a delivery's result) is counted as far as it goes and said to go on, and
        # nothing is said that would have to be counted over all of it: how many places fail at import, whose they are.
        cut = rd._scope_baseline_shown({"blocking": ["file-%d" % n for n in range(20)],
                                        "violations": [{"at_import": True, "capabilities": ["painting"]}] * 20})
        self.assertEqual([cut.get(key) for key in ("blocking", "blocking_or_more", "violations", "violations_or_more",
                                                   "violation_capabilities", "violation_capabilities_total")], [20, True, 20, True, [], 0])
        self.assertNotIn("violations_at_import", cut)
        under = rd._scope_baseline_shown({"blocking": ["file"] * 19, "violations": [{"at_import": True, "capabilities": ["painting"]}] * 19},
                                         removed=BASELINE_REMOVED)
        self.assertEqual([under.get(key) for key in ("blocking_or_more", "violations_or_more", "violations_at_import", "violation_capabilities")],
                         [None, None, 19, ["painting"]])
        # Every reason the freeze gives a run that ended without a result is passed on, and the list is the freeze's own.
        for reason in rd._SCOPE_BASELINE_REASONS:
            self.assertEqual(rd._scope_baseline_shown({}, {"status": "unavailable", "reason": reason})["run"], {"status": "unavailable", "reason": reason})
        source = (ROOT / "src" / "nanolize" / "job_tools" / "freeze.py").read_text()
        given = {code for pair in re.findall(r'_ScopeUnavailable\(\s*"([a-z_]+)"(?: if \w+ else "([a-z_]+)")?', source) for code in pair if code}
        self.assertEqual(given, set(rd._SCOPE_BASELINE_REASONS))

    def test_a_deliverys_counts_reach_the_page_as_they_stand(self):
        # A delivery's result says its scope baseline in counts and capability ids (scope_baseline.counts): the page
        # is given what it shows of them, whole. Nothing is "20 or more", and how many places fail at import is said.
        from nanolize import scope_baseline
        record = scope_baseline_record()
        said = scope_baseline.counts(record, ["config-zoo", "painting", "another"])
        self.assertEqual(rd._scope_baseline_shown(said, removed=BASELINE_REMOVED), BASELINE_SHOWN)
        self.assertEqual(rd._scope_baseline_shown(said), BASELINE_COUNTED)
        for removed, shown in ((None, BASELINE_COUNTED), (BASELINE_REMOVED, BASELINE_SHOWN)):
            view = rd._job_view(job_record("completed_with_gaps", ["completed"], result={"scope_baseline": said}), removed)
            self.assertEqual(view["result"], {"scope_baseline": shown})
        self.assertEqual(rd._job_view(job_record("completed_with_gaps", ["completed"], result={"scope_baseline": said}),
                                      {"painting"})["result"]["scope_baseline"]["removed_capabilities"], ["painting"])
        many = {**said, "blocking": 23, "violations": 61, "violations_at_import": 21, "violation_capabilities": ["painting", "config-zoo"]}
        shown = rd._scope_baseline_shown(many, removed=BASELINE_REMOVED)
        self.assertEqual([shown.get(key) for key in ("blocking", "blocking_or_more", "violations", "violations_or_more",
                                                     "violations_at_import", "violation_capabilities", "violation_capabilities_total")],
                         [23, None, 61, None, 21, ["painting", "config-zoo"], 2])
        # Each count by its type; of the places, no more fail at import than there are.
        odd = rd._scope_baseline_shown({"blocking": True, "violations": 3, "violations_at_import": 9,
                                        "violation_capabilities": ["painting", 7, "no id! " + SECRET, None]}, removed=BASELINE_REMOVED)
        self.assertEqual([odd[key] for key in ("blocking", "violations", "violations_at_import", "violation_capabilities")],
                         [0, 3, 3, ["painting"]])
        # The ids are held to the plan's where the caller has it. Without it none is shown: a path has the shape of
        # an id. (A delivery's counts hold none: scope_baseline.counts keeps to the ids the plan removes.)
        pathlike = {"violations": 1, "violation_capabilities": [BASELINE_PATH, "painting"]}
        self.assertEqual(rd._scope_baseline_shown(pathlike, removed={"painting"})["violation_capabilities"], ["painting"])
        unheld = rd._scope_baseline_shown(pathlike)
        self.assertEqual((unheld["violation_capabilities"], unheld["violation_capabilities_total"]), ([], 2))
        self.assertEqual(scope_baseline.counts({"violations": [{"capabilities": [BASELINE_PATH, "painting"]}]},
                                               ["painting"])["violation_capabilities"], ["painting"])
        self.assertEqual(rd._scope_baseline_shown({"violations": 2, "violations_at_import": "1"})["violations_at_import"], 0)
        # One of the two as a count and the other as a list: each is read as what it is.
        mixed = rd._scope_baseline_shown({"blocking": 4, "violations": [{"at_import": True, "capabilities": ["painting"]}] * 2},
                                         removed=BASELINE_REMOVED)
        self.assertEqual([mixed[key] for key in ("blocking", "violations", "violations_at_import", "violation_capabilities")],
                         [4, 2, 2, ["painting"]])

    def test_a_delivery_made_before_its_result_was_counts_reaches_the_page_in_counts_and_capability_ids(self):
        # A delivery's result carried the summary with the files, lines and names of production code and each check
        # by its alias, until job_tools.deliver reduced it to counts (scope_baseline.counts); a job delivered before
        # then still has it in its record. Before, the page was handed a result as it is.
        from nanolize import scope_baseline
        record = scope_baseline_record()
        summary = scope_baseline.summary(record, {name: "check-%d" % (7 + position) for position, name in enumerate(record["checks"])})
        for named in (BASELINE_PATH, BASELINE_NAME, str(BASELINE_LINE), "check-8"):
            self.assertIn(named, json.dumps(summary), named)
        others = {"summary": "Delivered.", "scope_drift": {"files": 2, "capabilities": {"extra": 2}},
                  "not_criteria": {"checks": 1, "by_reason": {"fails_in_scope_baseline": ["check-7"]}}}
        delivered = job_record("completed_with_gaps", ["queued", "completed"], result={**others, "scope_baseline": summary})
        for removed, shown in ((None, BASELINE_COUNTED), ({"config-zoo", "painting", "another"}, BASELINE_SHOWN)):
            view = rd._job_view(delivered, removed)
            self.assertEqual(view["result"], {**others, "scope_baseline": shown})
            for hidden in BASELINE_HIDDEN + ("check-8", "check-9"):
                self.assertNotIn(hidden, json.dumps(view), hidden)
        self.assertIs(delivered["result"]["scope_baseline"], summary, "the job's own record is not changed")
        # What is no summary is not passed on; a result without one is the result as it was.
        for odd in (None, "failed", [summary], 3):
            self.assertEqual(rd._job_view(job_record("succeeded", ["completed"], result={**others, "scope_baseline": odd}))["result"], others)
        self.assertEqual(rd._job_view(job_record("succeeded", ["completed"], result=others))["result"], others)
        for result in (None, "delivered", [summary]):
            self.assertEqual(rd._job_view(job_record("succeeded", ["completed"], result=result))["result"], result)
        self.assertNotIn("result", rd._job_view(job_record("running", ["queued"])))

    def test_the_jobs_record_is_read_once_for_each_version_of_its_file_and_not_for_a_draft_job(self):
        from nanolize import scope_baseline
        with patch.object(scope_baseline, "summary", wraps=scope_baseline.summary) as summary:
            rd._job_progress(self.job, {})
            self.assertEqual(summary.call_count, 0, "a job without a record opens nothing")
            self.assertEqual(self.record(scope_baseline_record()), {**BASELINE_SHOWN, "run": BASELINE_RUN})
            rd._job_progress(self.job, {})
            self.assertEqual(summary.call_count, 1)
            self.assertEqual(self.record(scope_baseline_record(status="passed", checks={}))["status"], "passed")
            self.assertEqual(summary.call_count, 2)
            # The draft job of a pair keeps a record of its own, and the page shows the main job's: it is not read.
            self.record(scope_baseline_record())
            self.assertEqual(summary.call_count, 3)
            later(self.job / "scope-baseline.json", 99)
            self.assertNotIn("scope_baseline", rd._job_progress(self.job, {"pair": {"role": "draft"}})["freeze"])
            self.assertEqual(summary.call_count, 3)


def real_scope_baseline(test, job_dir, config):
    """What the freeze stage is given of a real job's record, which names the fixture's checks and files."""
    shown = rd._job_progress(job_dir, config)["freeze"]["scope_baseline"]
    for hidden in ("core-export", "core-machine", "core.py", "app.py", "write"):
        test.assertNotIn(hidden, json.dumps(shown), hidden)
    return shown


class RealScopeBaselineTests(scope_job.ScopeJob):
    """The record a real freeze writes (job_tools.freeze._scope_baseline), as the run page is given it."""

    def test_the_page_is_given_of_a_real_record_what_the_capture_returned_without_its_names(self):
        config, job_dir = self.start()
        comparing, _ = self.machine()
        with comparing:
            found = scope_job.invoke(config, "capture_baseline")["scope_baseline"]
        shown = real_scope_baseline(self, job_dir, config)
        # One check fails for the scope, one place in kept code uses a removed name, one file is left out. The ids
        # are those the job's own plan removes.
        self.assertEqual({key: shown[key] for key in ("status", "checks", "attributed", "blocking", "violations", "violations_at_import",
                                                      "removed_capabilities", "violation_capabilities", "tree")},
                         {"status": "failed", "checks": 1, "attributed": 1, "blocking": 0, "violations": 1, "violations_at_import": 0,
                          "removed_capabilities": ["extra"], "violation_capabilities": ["extra"], "tree": found["tree"]})
        self.assertEqual(shown["tree"]["removed_source"], 1)
        # The record says what the capture's result says, which holds counts and capability ids itself: the page
        # reads the record, which is there too when a capture returned nothing.
        for key in ("status", "checks", "attributed", "blocking", "violations", "violations_at_import",
                    "removed_capabilities", "violation_capabilities", "tree"):
            self.assertEqual(shown[key], found[key], key)
        self.assertEqual((shown["run"]["status"], shown["run"]["not_the_scopes"]),
                         (found["run"]["status"], found["run"]["not_the_scopes"]))
        self.assertEqual(shown["run"], {"batch": "original", "status": "failed", "not_repeated": 0, "no_second_verdict": 0,
                                        "not_the_scopes": 1, "undecided": 0})
        # Each count of the run is the one the capture returned, by its name.
        for key in ("not_repeated", "no_second_verdict", "not_the_scopes", "undecided"):
            self.assertEqual(shown["run"][key], found["run"][key], key)


class StoppedScopeBaselineTests(scope_job.ScopeJob):
    EXPORTS = 6  # more checks of the kept capability that need the removed one than a job goes on with by itself

    def test_the_record_is_on_the_page_while_the_run_that_found_too_much_holds_the_job(self):
        config, job_dir = self.start()
        with self.assertRaises(scope_job.execution.ScopeFailures):
            scope_job.invoke(config, "capture_baseline")
        # The capture that stopped the job returned no result; its record says what it found and that it stopped.
        shown = real_scope_baseline(self, job_dir, config)
        self.assertEqual((shown["status"], shown["checks"], shown["attributed"], shown["removed_capabilities"]), ("failed", 6, 6, ["extra"]))
        self.assertEqual(shown["run"], {"batch": "original", "status": "failed", "not_repeated": 0, "no_second_verdict": 0,
                                        "not_the_scopes": 0, "undecided": 0, "stopped": True})
        # A resumed capture reuses the run: the page says the same of it.
        self.assertIs(scope_job.invoke(config, "capture_baseline")["scope_baseline"]["run"]["reused"], True)
        self.assertEqual(real_scope_baseline(self, job_dir, config), shown)


class UnresolvedFailureTests(unittest.TestCase):
    def test_the_private_failure_list_reaches_the_page_bounded_and_scrubbed(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        job = Path(tmp.name) / "job"
        self.assertIsNone(rd._unresolved(job))
        save(job / "unresolved-failures.json", {"schema_version": 1, "attempt": 4, "stop_reason": "repair_stalled", "total": 3,
            "failures": [
                {"check": "terminal-without-auto", "capabilities": ["core", "bad id!"], "count": 4, "tests": [
                    {"id": "tests/tests_tqdm.py::test_si", "problem": "AssertionError:\n assert '1.0Y'\x1b[31m" + "x" * 400},
                    {"id": "/abs/tests/t.py::x", "problem": "absolute ids are dropped"},
                    {"id": "../escape.py::y"}, "not a test"]},
                {"check": "", "tests": []}, 7,
                {"check": "terminal-output-contract", "tests": [], "problem": "output differs from the original", "count": 1},
                {"check": None, "tests": [], "problem": "candidate imports a missing module", "count": 1},
                {"check": "crashed", "tests": [{"id": "tests/t.py::a"}], "count": 9}]})
        record = rd._unresolved(job)
        self.assertEqual((record["total"], record["attempt"], record["stop_reason"], record["truncated"]), (3, 4, "repair_stalled", False))
        first, second, defect, crashed = record["failures"]
        # A candidate defect has no check; it stays listed. A crashed check counts more tests than it names.
        self.assertEqual((defect["check"], defect["problem"], defect["count"]), (None, "candidate imports a missing module", 1))
        self.assertEqual((first["count"], second["count"], crashed["count"]), (4, 1, 9))
        self.assertEqual({key: record[key] for key in ("tests", "checks", "checks_without_tests", "candidate_defects")},
                         {"tests": 13, "checks": 2, "checks_without_tests": 1, "candidate_defects": 1})
        self.assertEqual((first["check"], first["capabilities"]), ("terminal-without-auto", ["core"]))
        [test] = first["tests"]
        self.assertEqual(test["id"], "tests/tests_tqdm.py::test_si")
        self.assertLessEqual(len(test["problem"]), 300)
        self.assertNotIn("\n", test["problem"])
        self.assertNotIn("\x1b", test["problem"])
        self.assertEqual((second["check"], second["tests"], second["problem"]),
                         ("terminal-output-contract", [], "output differs from the original"))
        self.assertEqual(rd._job_progress(job, {})["unresolved"], record)


    def test_records_saved_by_earlier_versions_still_display(self):
        # Delivered jobs keep their records: a failure list written before "count" existed
        # (tqdm's delivered_with_failures job) must not make the page answer 503.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        job = Path(tmp.name) / "job"
        save(job / "unresolved-failures.json", {"schema_version": 1, "attempt": 5, "stop_reason": "repair_stalled", "total": 3,
            "failures": [{"check": "core-utilities", "capabilities": ["terminal"], "tests": [], "problem": "exit status 1 (original 0)"},
                         {"check": "parts", "capabilities": ["terminal"], "tests": [{"id": "tests/t.py::a"}, {"id": "tests/t.py::b"}]}]})
        record = rd._unresolved(job)
        self.assertEqual([failure["count"] for failure in record["failures"]], [1, 2])
        self.assertEqual((record["checks_without_tests"], record["tests"], record["checks"]), (1, 2, 1))
        self.assertEqual(rd._run_language({"project": "older run"}), "en")


class PerformanceProgressTests(unittest.TestCase):
    """What the page's progress holds of performance acceptance, an owner switch: per attempt the
    counts of its comparison with the original, the repairs spent and the owner's limits. A job
    without the switch has none of these fields."""

    ON = {"performance": {"tolerance_percent": 20, "repetitions": 5, "max_repairs": 2}}
    SUMMARY = {"status": "failed", "criteria": 3, "passed": 0, "slower": 2, "error": 1, "timed_out": 0, "inconclusive": 0,
               "widened": 0, "largest_slower_percent": 43.0, "place": "slurm", "by_processor_time": 1}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job = Path(tmp.name) / "job"
        save(self.job / "attempts" / "1" / "runner.json", {"phase": "initial", "exit_code": 0, "duration_seconds": 3.5})
        save(self.job / "attempts" / "2" / "runner.json", {"phase": "performance_repair", "exit_code": 0, "duration_seconds": 2.0})
        save(self.job / "rewrite-progress.json", {"author_attempts": 2, "repair_attempts": 0, "optimization_attempts": 0,
                                                  "restorations": 0, "phase": "performance_repair"})

    def test_an_attempts_comparison_is_shown_as_its_status_and_counts(self):
        save(self.job / "attempts" / "1" / "performance.json", performance_record())
        save(self.job / "attempts" / "2" / "performance.json", {"schema_version": 1, "operation": "performance_comparison",
                                                                 "status": "not_evaluated", "reason": "behavior_acceptance_pending"})
        progress = rd._job_progress(self.job, self.ON)
        first, second = progress["attempts"]
        self.assertEqual(first["performance"], self.SUMMARY)
        # A comparison that decided nothing says which gap it leaves (this job measures its leaves and has no
        # contract here: something was owed), so that the page can tell it from one of a job that owed nothing.
        self.assertEqual(second["performance"], {"status": "not_measured", "reason": "behavior_acceptance_pending",
                                                 "gap": "performance_not_measured"})
        self.assertEqual((first["mode"], second["mode"]), ("initial", "performance_repair"))
        # The record names every benchmark with its file, function and sentence and keeps every sample.
        for private in PERFORMANCE_PRIVATE:
            self.assertNotIn(private, json.dumps(progress))

    def test_an_attempt_that_was_not_measured_yet_says_nothing_of_performance(self):
        save(self.job / "attempts" / "1" / "performance.json", performance_record())
        first, second = rd._job_progress(self.job, self.ON)["attempts"]
        self.assertEqual(("performance" in first, "performance" in second), (True, False))

    def test_the_performance_repairs_spent_and_the_owners_limits_are_shown(self):
        progress = rd._job_progress(self.job, self.ON)
        # The job's progress has no such key until the first performance repair: none is spent.
        self.assertEqual(progress["counters"]["performance_repair_attempts"], 0)
        self.assertEqual(progress["limits"]["performance"], {"tolerance_percent": 20, "max_repairs": 2})
        save(self.job / "rewrite-progress.json", {"author_attempts": 3, "repair_attempts": 0, "optimization_attempts": 0,
                                                  "restorations": 0, "performance_repair_attempts": 2})
        counters = rd._job_progress(self.job, self.ON)["counters"]
        self.assertEqual((counters["performance_repair_attempts"], counters["repair_attempts"]), (2, 0), "counted apart")

    def test_a_job_whose_project_declares_no_performance_says_so_among_its_limits(self):
        # A job measures what the project itself declares (scope "declared", the default): the claims of the owner's
        # setting. With none, no candidate is ever measured, so the page is told and its gate waits for nothing.
        from nanolize import performance
        claim = {"id": "claim-1", "source": {"file": "README.md", "line": 21, "quote": "It parses much faster"},
                 "kind": "statement", "measures": "Parsing a large table.", "capability": "core", "device": "cpu"}
        limits = lambda setting: rd._job_progress(self.job, {"performance": performance.normalize(setting)})["limits"]["performance"]
        self.assertEqual(limits({"claims": []}), {"tolerance_percent": 20, "max_repairs": 2, "not_declared": True})
        self.assertEqual(limits(True), {"tolerance_percent": 20, "max_repairs": 2, "not_declared": True})
        # A project that declares something, a job that measures its leaves and one from before there were scopes
        # (self.ON: a setting of the three numbers alone) say what they always said.
        for setting in ({"claims": [claim]}, {"scope": "leaves"}, {"scope": "leaves", "claims": [claim]}):
            self.assertEqual(limits(setting), {"tolerance_percent": 20, "max_repairs": 2}, setting)
        self.assertEqual(rd._job_progress(self.job, self.ON)["limits"]["performance"], {"tolerance_percent": 20, "max_repairs": 2})
        # A comparison such a job was asked for all the same measured nothing, and its attempt says only that.
        save(self.job / "attempts" / "1" / "performance.json", {"schema_version": 1, "operation": "performance_comparison",
                                                                 "status": "not_declared", "benchmarks": [], "claims": []})
        first = rd._job_progress(self.job, {"performance": performance.normalize({"claims": []})})["attempts"][0]
        self.assertEqual(first["performance"], {"status": "not_declared"})

    def test_every_reason_a_claim_is_not_measured_for_has_words_on_the_page(self):
        # The page says in a few plain words why a claim of the project is not measured (run-dashboard.js,
        # CLAIM_REASONS): the codes are the contract's own list, each with its words and none besides.
        from nanolize import performance
        script = (ROOT / "src" / "nanolize" / "assets" / "run-dashboard.js").read_text(encoding="utf-8")
        worded = re.search(r"const CLAIM_REASONS = \{(.*?)\};", script, re.S).group(1)
        self.assertEqual(sorted(re.findall(r'\b([a-z_]+): "', worded)), sorted(performance.NOT_MEASURED))

    def test_every_reason_a_command_claim_is_not_measured_for_has_words_on_the_page(self):
        # So for the project's own benchmark commands (run-dashboard.js, COMMAND_REASONS): the codes a contract
        # may give for a command claim and its numbers (performance_commands.REASONS), each with its words.
        from nanolize import performance_commands
        script = (ROOT / "src" / "nanolize" / "assets" / "run-dashboard.js").read_text(encoding="utf-8")
        worded = re.search(r"const COMMAND_REASONS = \{(.*?)\};", script, re.S).group(1)
        self.assertEqual(sorted(re.findall(r'\b([a-z_]+): "', worded)), sorted(performance_commands.REASONS))

    def test_every_gap_of_a_delivery_has_words_on_the_page(self):
        # The page says a delivery's gaps in its own words (run-dashboard.js, GAPS): in a cap, a held delivery, the
        # note of a delivery with gaps and the outcome of stage 06. The names are the acceptance report's own list,
        # each with its words and none besides: a gap added there without words here is said by its code.
        # A name is read in the form the page reads one in (its CODE: a digit may stand in it), so that a name with
        # a digit is seen on the page's side as on the report's.
        from nanolize.job_tools import acceptance
        script = (ROOT / "src" / "nanolize" / "assets" / "run-dashboard.js").read_text(encoding="utf-8")
        self.assertIn("const CODE = /^[a-z][a-z0-9_]{0,63}$/;", script)
        worded = re.search(r"const GAPS = \{(.*?)\};", script, re.S).group(1)
        self.assertEqual(sorted(re.findall(r'(?<![A-Za-z0-9_])([a-z][a-z0-9_]{0,63}): "', worded)), sorted(acceptance.GAPS))

    def test_a_job_without_performance_acceptance_has_no_performance_in_its_progress(self):
        off = rd._job_progress(self.job, {"max_attempts": None, "max_optimization_attempts": 2})
        self.assertNotIn("performance_repair_attempts", off["counters"])
        self.assertNotIn("performance", off["limits"])
        self.assertFalse(any("performance" in attempt for attempt in off["attempts"]))
        # Nothing but the mode of the author call the fixture recorded names performance.
        self.assertEqual(json.dumps(off).count("performance"), json.dumps(off).count('"performance_repair"'))

    def test_the_switch_adds_its_own_fields_to_the_progress_and_changes_no_other(self):
        save(self.job / "attempts" / "1" / "performance.json", performance_record())
        config = {"max_attempts": None, "max_optimization_attempts": 2}
        on, off = rd._job_progress(self.job, {**config, **self.ON}), rd._job_progress(self.job, config)
        del on["counters"]["performance_repair_attempts"], on["limits"]["performance"], on["attempts"][0]["performance"]
        del off["attempts"][0]["performance"]  # the record is shown where it exists, whoever wrote it
        self.assertEqual(on, off)

    def test_a_controller_jobs_candidate_shows_the_counts_of_its_newest_comparison(self):
        reference = lambda identifier, kind: {"id": identifier, "kind": kind, "sha256": "0" * 64}
        for identifier in ("candidate-1", "candidate-2"):
            save(self.job / "artifacts" / (identifier + ".json"), {"id": identifier, "made": {"by": "author", "mode": "initial"}})
        save(self.job / "artifacts" / "performance-3.json", {"schema_version": 1, "operation": "performance_comparison",
                                                             "status": "no_criteria"})
        save(self.job / "artifacts" / "performance-4.json", performance_record())
        history = [{"seq": 1, "tool": "save_candidate", "candidate": None, "artifacts": [reference("candidate-1", "candidate")]},
                   {"seq": 2, "tool": "compare_performance", "candidate": "candidate-1", "artifacts": [reference("performance-3", "performance")]},
                   {"seq": 3, "tool": "compare_performance", "candidate": "candidate-1", "artifacts": [reference("performance-4", "performance")]},
                   {"seq": 4, "tool": "save_candidate", "candidate": "candidate-1", "artifacts": [reference("candidate-2", "candidate")]}]
        measured, unmeasured = rd._candidates(self.job, self.ON, {}, history, {"run": {"candidate": "candidate-2"}})
        self.assertEqual(measured["performance"], self.SUMMARY)
        self.assertNotIn("performance", unmeasured, "a new candidate has no comparison yet")
        for private in PERFORMANCE_PRIVATE:
            self.assertNotIn(private, json.dumps(measured))


class StageModelTests(unittest.TestCase):
    """The one stage model the page renders, run_watch prints and the status reports."""

    def model(self, job=None, discover="pending", scope="pending", review=None, **extra):
        view = {"stages": {"discover": {"status": discover}, "scope": {"status": scope}}, "review": review, "job": job, **extra}
        return rd.stage_model(view)

    def test_the_page_and_run_watch_show_the_one_stage_list(self):
        model = self.model()
        self.assertEqual([stage["id"] for stage in model["stages"]], rd.STAGE_IDS)
        self.assertEqual(rd.STAGE_IDS, ["discover", "scope", "freeze", "rewrite", "verify", "deliver"])
        self.assertIn("06 Deliver", run_watch.stage_bar(model["states"], run_watch.Style(False)))
        script = (ROOT / "src" / "nanolize" / "assets" / "run-dashboard.js").read_text(encoding="utf-8")
        for stage in rd.STAGES:  # the page keeps only their translations
            self.assertIn(json.dumps(stage["title"]) + ": ", script)

    def test_every_job_phase_reaches_a_stage(self):
        # A phase without a stage would drop its events from the page.
        source = (ROOT / "src" / "nanolize" / "execution.py").read_text()
        special = {"resuming"}  # a resume keeps its stage
        for phase in set(re.findall(r'_event\(job_dir, "([a-z_]+)"', source)):
            self.assertTrue(phase in rd.PHASE_STAGE or phase in special, phase)
        self.assertLessEqual(set(rd.PHASE_STAGE.values()), set(rd.STAGE_IDS[1:]))
        # The replay of the left-out original tests is announced by the delivery tool, outside execution.py.
        deliver = (ROOT / "src" / "nanolize" / "job_tools" / "deliver.py").read_text()
        self.assertIn('_event(ctx.job_dir, "original_replay"', deliver)
        self.assertEqual(rd.PHASE_STAGE["original_replay"], "deliver")
        from nanolize import run_flow
        self.assertEqual(run_flow.PHASE_TOOLS["original_replay"], "deliver")

    def test_before_a_job_the_agent_stages_and_the_review_decide(self):
        waiting = self.model(discover="done", scope="active", review={"status": "ready"})
        self.assertEqual((waiting["states"][:3], waiting["current"]), (["done", "active", "pending"], 1))
        stopped = self.model(discover="done", scope="active", review={"status": "stopped"})
        self.assertEqual((stopped["states"][1], stopped["current"]), ("failed", 1), "a selection service that stopped before Submit")
        # Discovery done and no review yet: stage 02 is shown, as on the page.
        self.assertEqual(self.model(discover="done")["current"], 1)
        self.assertEqual(self.model(discover="active")["current"], 0)

    def test_a_stalled_repair_delivery(self):
        phases = ["queued", "refactoring", "verifying", "repairing", "refactoring", "verifying", "completed"]
        model = self.model(job_record("delivered_with_failures", phases, result={"stop_reason": "repair_stalled"}))
        self.assertEqual(model["states"], ["done", "done", "done", "done", "failed", "gap"])
        self.assertEqual((model["current"], model["terminal"], model["loops"]), (5, True, {"repair": 1, "optimize": 0}))

    def test_a_stopped_job_blames_only_the_stage_it_stopped_in(self):
        failed = self.model(job_record("failed", ["queued", "baseline", "refactoring", "verifying", "failed"]))
        self.assertEqual(failed["states"][2:], ["done", "done", "failed", "failed"])
        cancelled = self.model(job_record("cancelled", ["queued", "preparing", "cancelled"]))
        self.assertEqual(cancelled["states"][2:], ["stopped", "notrun", "notrun", "stopped"])
        # A job that ended is shown in its last stage, whatever it reached.
        self.assertEqual((failed["current"], cancelled["current"]), (5, 5))

    def test_a_resumed_job_continues_its_stage_and_loops_show(self):
        phases = ["queued", "preparing", "baseline", "refactoring", "verifying", "failed", "queued", "resuming"]
        resumed = self.model(job_record("running", phases))
        self.assertEqual(resumed["event_stages"], [1, 2, 2, 3, 4, 5, 4, None])
        self.assertEqual((resumed["current"], resumed["states"][:5]), (4, ["done", "done", "done", "done", "active"]))
        looping = self.model(job_record("running", ["queued", "refactoring", "verifying", "repairing", "refactoring"]))
        self.assertEqual((looping["states"][3:5], looping["current"]), (["active", "looped"], 3))

    def test_author_calls_name_their_mode_and_a_restore_calls_no_author(self):
        phases = ["queued", "refactoring", "verifying", "restore", "restoring", "verifying", "repairing", "refactoring"]
        model = self.model(job_record("running", phases))
        self.assertEqual(model["calls"], ["initial", "restore", "behavior_repair"])
        self.assertEqual(model["loops"], {"repair": 1, "optimize": 0})

    def test_an_optimization_is_an_author_call_the_jobs_records_name_and_count(self):
        # Only a controller calls an author to optimize. The call announces itself as every author call
        # does ("refactoring"); what it was for is in the job's own records, and so is the count.
        phases = ["queued", "controller", "refactoring", "controller", "verifying", "controller", "refactoring"]
        progress = {"ledger": {"operations": []},
                    "counters": {"repair_attempts": 0, "optimization_attempts": 1, "phase": "task_optimization"},
                    "attempts": [{"n": 1, "mode": "initial", "runner_invoked": True}, {"n": 2, "mode": None, "runner_invoked": True}]}
        model = self.model(job_record("running", phases), progress=progress)
        self.assertEqual((model["calls"], model["loops"]), (["initial", "task_optimization"], {"repair": 0, "optimize": 1}))
        # The call is of the rewrite stage: the run goes back from the verification, which it has left
        # and will meet again.
        self.assertEqual((model["event_stages"][-3:], model["current"], model["states"][3:]),
                         ([4, 4, 3], 3, ["active", "looped", "pending"]))
        # No job announces an optimization as an event of its own. An earlier version's fixed order did
        # (the phase "task_optimization"): in such a record the event has no stage, the job stays where
        # it was, and nothing is counted from it.
        old = self.model(job_record("running", ["queued", "refactoring", "verifying", "task_optimization"]))
        self.assertEqual((old["event_stages"], old["current"], old["calls"], old["loops"]),
                         ([1, 3, 4, None], 4, ["initial"], {"repair": 0, "optimize": 0}))
        self.assertNotIn("task_optimization", {**rd.PHASE_STAGE, **rd.EVENT_MODES})

    def test_every_stage_of_a_job_that_succeeded_is_done(self):
        phases = ["queued", "preparing", "baseline", "refactoring", "verifying", "publishing", "completed"]
        succeeded = self.model(job_record("succeeded", phases, result={"verification_status": "checks_passed"}))
        self.assertEqual((succeeded["states"], succeeded["current"], succeeded["terminal"]), (["done"] * 6, 5, True))
        # Also after a repair and a restore on the way, and for the shortest record a job can have.
        looped = phases[:5] + ["repairing", "refactoring", "verifying", "restore", "restoring", "verifying"] + phases[5:]
        for record in (looped, ["queued", "refactoring", "verifying", "completed"]):
            self.assertEqual(self.model(job_record("succeeded", record))["states"], ["done"] * 6, record)

    def test_a_controller_round_belongs_to_the_stage_the_job_is_in(self):
        # Before any tool has spoken the job is freezing: it is never shown as still waiting in stage 02.
        first = self.model(job_record("running", ["queued", "controller"]))
        self.assertEqual((first["event_stages"], first["current"], first["states"][1:3]), ([1, 2], 2, ["done", "active"]))
        phases = ["queued", "controller", "preparing", "controller", "baseline", "controller", "refactoring", "controller",
                  "verifying", "controller", "awaiting_owner"]
        later = self.model(job_record("running", phases))
        self.assertEqual(later["event_stages"], [1, 2, 2, 2, 2, 2, 3, 3, 4, 4, 4])
        self.assertEqual(later["current"], 4)
        # The page gets the newest events only: the stage the job reached before them is carried along.
        self.assertEqual(rd._event_stages([{"phase": "controller"}], reached=4), [4])
        record = {"job_id": "a" * 32, "status": "running", "phase": "controller",
                  "events": [{"phase": phase, "message": "", "time": ""}
                             for phase in ["queued", "preparing", "refactoring", "verifying"] + ["controller"] * rd.MAX_EVENTS]}
        view = rd._job_view(record)
        self.assertEqual((view["reached_earlier"], len(view["events"])), (4, rd.MAX_EVENTS))
        self.assertEqual(self.model(view)["current"], 4)
        self.assertIsNone(rd._job_view(job_record("running", ["queued", "controller"]))["reached_earlier"])

    def test_a_controller_job_counts_its_loops_and_names_its_calls_from_its_records(self):
        # Only the fixed pipeline's decision announces "repairing": a controller job's page counted no repair.
        phases = ["queued", "controller", "refactoring", "controller", "verifying", "controller", "refactoring"]
        progress = {"ledger": {"operations": []},
                    "counters": {"repair_attempts": 1, "optimization_attempts": 0, "phase": "behavior_repair"},
                    "attempts": [{"n": 1, "mode": "initial", "runner_invoked": True}, {"n": 2, "mode": None, "runner_invoked": True}]}
        model = self.model(job_record("running", phases), progress=progress)
        self.assertEqual((model["calls"], model["loops"]), (["initial", "behavior_repair"], {"repair": 1, "optimize": 0}))
        restored = {**progress, "attempts": progress["attempts"] + [{"n": 3, "mode": "restore", "runner_invoked": False}]}
        self.assertEqual(self.model(job_record("running", phases), progress=restored)["calls"][-1], "restore")
        # A fixed job keeps no ledger and is counted from its events, as before.
        fixed = self.model(job_record("running", ["queued", "refactoring", "verifying", "repairing", "refactoring"]),
                           progress={"counters": {"repair_attempts": 7}, "attempts": []})
        self.assertEqual((fixed["calls"], fixed["loops"]), (["initial", "behavior_repair"], {"repair": 1, "optimize": 0}))

    def test_the_events_of_performance_acceptance_belong_to_the_verification(self):
        # Only a job whose owner turned performance acceptance on announces them: the comparison with
        # the original ("performance") and the decision to repair what it found ("performance_repair").
        self.assertEqual(rd._event_stages([{"phase": "verifying"}, {"phase": "performance"}, {"phase": "performance_repair"}]),
                         [4, 4, 4])
        measuring = self.model(job_record("running", ["queued", "refactoring", "verifying", "performance"]))
        self.assertEqual((measuring["current"], measuring["states"][3:5]), (4, ["done", "active"]))
        # The tool announces the comparison, outside execution.py; the page's flow reads the phase as that tool.
        verify = (ROOT / "src" / "nanolize" / "job_tools" / "verify.py").read_text()
        self.assertIn('ex._event(ctx.job_dir, "performance"', verify)
        from nanolize import run_flow
        self.assertEqual(run_flow.PHASE_TOOLS["performance"], "compare_performance")

    def test_a_performance_repair_is_an_author_call_of_its_own_mode_counted_apart(self):
        phases = ["queued", "refactoring", "verifying", "performance", "performance_repair", "refactoring", "verifying",
                  "performance"]
        counted = self.model(job_record("running", phases), progress={"counters": {"performance_repair_attempts": 1}})
        self.assertEqual(counted["calls"], ["initial", "performance_repair"])
        self.assertEqual(counted["loops"], {"repair": 0, "optimize": 0, "performance_repair": 1})
        # A controller job's own records count it: its decision announces no event of that phase.
        ledger = {"ledger": {"operations": []}, "counters": {"repair_attempts": 1, "optimization_attempts": 0,
                                                             "performance_repair_attempts": 2},
                  "attempts": [{"n": 1, "mode": "initial", "runner_invoked": True},
                               {"n": 2, "mode": "performance_repair", "runner_invoked": True}]}
        model = self.model(job_record("running", ["queued", "controller", "refactoring"]), progress=ledger)
        self.assertEqual((model["calls"], model["loops"]),
                         (["initial", "performance_repair"], {"repair": 1, "optimize": 0, "performance_repair": 2}))

    def test_a_delivery_that_did_not_hold_the_originals_performance_has_that_gap_in_the_verification(self):
        phases = ["queued", "refactoring", "verifying", "performance", "completed"]
        delivered = lambda **result: self.model(job_record("completed_with_gaps", phases,
                                                           result={"verification_status": "checks_passed", **result}))
        slower = delivered(performance={"status": "failed"})
        self.assertEqual(slower["states"], ["done", "done", "done", "done", "gap", "gap"])
        self.assertEqual(delivered(performance={"status": "not_measured"})["states"][4], "gap", "not measured is no pass")
        self.assertEqual(delivered(performance={"status": "passed"})["states"][4], "done")

    def test_a_delivery_of_a_project_that_declares_no_performance_has_no_gap_in_the_verification(self):
        # Nothing was to be held, so nothing is missing: the gaps such a delivery has are its other ones.
        phases = ["queued", "refactoring", "verifying", "completed"]
        delivered = lambda **result: self.model(job_record("completed_with_gaps", phases,
                                                           result={"verification_status": "checks_passed", **result}))
        undeclared = delivered(performance={"status": "not_declared", "scope": "declared", "claims": []})
        self.assertEqual(undeclared["states"], ["done", "done", "done", "done", "done", "gap"])
        self.assertEqual(undeclared["states"], delivered()["states"], "as a job without performance acceptance")
        # A verification that left a gap of its own keeps it.
        self.assertEqual(self.model(job_record("completed_with_gaps", phases, result={
            "verification_status": "regressed", "performance": {"status": "not_declared"}}))["states"][4], "gap")

    def test_a_delivery_that_owed_no_measurement_of_performance_has_no_gap_in_the_verification(self):
        # The result names no gap of performance (its ``gap`` is None) and nothing was measured: every claim was one
        # the plan said before the job was submitted would not be measured. The gaps such a delivery has are its
        # other ones. Before, its verification was drawn as a gap, as that of a delivery that owes a measurement is.
        phases = ["queued", "refactoring", "verifying", "completed"]
        states = lambda verified="checks_passed", **measured: self.model(job_record("completed_with_gaps", phases, result={
            "verification_status": verified, "performance": measured}))["states"]
        for status in ("no_criteria", "not_measured"):
            self.assertEqual(states(status=status, gap=None), ["done", "done", "done", "done", "done", "gap"], status)
            # The gap of what was not measured, and a result from before deliveries said their gap (no such key),
            # are gaps as they were; and only None says that nothing was owed.
            self.assertEqual(states(status=status, gap="performance_not_measured")[4], "gap", status)
            self.assertEqual(states(status=status)[4], "gap", status)
            for other in (False, 0, "", "none"):
                self.assertEqual(states(status=status, gap=other)[4], "gap", (status, other))
            # A verification that left a gap of its own keeps it.
            self.assertEqual(states("regressed", status=status, gap=None)[4], "gap", status)
        # A comparison that ran is read by its status, whatever stands beside it: one that failed, or decided
        # nothing, is never "nothing owed".
        for status in ("failed", "inconclusive"):
            self.assertEqual(states(status=status, gap=None)[4], "gap", status)
        self.assertEqual(states(status="passed", gap=None)[4], "done")

    def test_a_job_without_performance_acceptance_has_the_stage_model_it_always_had(self):
        phases = ["queued", "refactoring", "verifying", "repairing", "refactoring", "verifying", "completed"]
        fixed = self.model(job_record("completed_with_gaps", phases, result={"verification_status": "checks_passed"}),
                           progress={"counters": {"repair_attempts": 1, "optimization_attempts": 0}, "attempts": []})
        self.assertEqual(fixed["loops"], {"repair": 1, "optimize": 0})
        self.assertEqual((fixed["calls"], fixed["states"]),
                         (["initial", "behavior_repair"], ["done", "done", "done", "done", "done", "gap"]))
        self.assertNotIn("performance", json.dumps(fixed))

    def test_a_running_delivery_is_stage_06(self):
        phases = ["queued", "controller", "refactoring", "controller", "verifying", "controller"]
        progress = lambda status: {"ledger": {"operations": [{"id": "op-41", "tool": "deliver", "status": status}]},
                                   "counters": {}, "attempts": []}
        model = self.model(job_record("running", phases), progress=progress("running"))
        self.assertEqual((model["current"], model["states"][4], model["states"][5]), (5, "done", "active"))
        # An interrupted delivery tells nothing of where the job is now.
        self.assertEqual(self.model(job_record("running", phases), progress=progress("interrupted"))["current"], 4)


if __name__ == "__main__":
    unittest.main()


class SignedControlTests(unittest.TestCase):
    """The table of used signatures, read and pruned from the server's handler threads."""

    def handler(self, server, authorization):
        from email.message import Message
        handler = rd.DashboardHandler.__new__(rd.DashboardHandler)
        handler.server, handler.path, handler.headers = server, "/_control/status", Message()
        handler.headers["Authorization"] = authorization
        return handler

    def server(self, nonces):
        from types import SimpleNamespace
        return SimpleNamespace(nonces=nonces, control_token="token", nonce_lock=threading.Lock())

    def test_two_requests_that_prune_together_are_both_answered(self):
        meet = threading.Barrier(2)

        class Table(dict):
            def items(self):  # both threads have read the stale nonces before either deletes one
                listed = list(super().items())
                try:
                    meet.wait(timeout=0.5)
                except threading.BrokenBarrierError:
                    pass
                return listed

        server = self.server(Table({"%032x" % number: time.time() - 500 for number in range(8)}))
        answers, errors = [], []

        def call():
            try:
                answers.append(self.handler(server, rd._signature("token", "/_control/status"))._signed())
            except Exception as error:  # what a handler thread would die of
                errors.append(error)

        threads = [threading.Thread(target=call) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual((errors, answers), ([], [True, True]))
        self.assertEqual(len(server.nonces), 2)

    def test_a_signature_is_accepted_once(self):
        server = self.server({})
        authorization = rd._signature("token", "/_control/status")
        self.assertTrue(self.handler(server, authorization)._signed())
        self.assertFalse(self.handler(server, authorization)._signed())
