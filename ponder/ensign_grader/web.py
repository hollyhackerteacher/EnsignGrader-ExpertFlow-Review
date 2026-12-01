"""Small browser UI for instructors. Put behind an HTTPS reverse proxy."""

import hmac
import hashlib
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener, urlopen

from .cli import grade, load_rubric
from . import bulk
from .store import (calibration_examples, recent_finalized_grades, recent_grades,
                    save_recommendation, save_review, student_grades)
from .trends import summarize_recent


STATIC = Path(__file__).with_name("static")
RUBRIC_FILE = Path(__file__).parent.parent / "examples" / "rubric.json"
WEEKS_FILE = Path(__file__).parent.parent / "examples" / "weeks.json"
SESSION_SECONDS = 30 * 60
MAX_SESSIONS = 2
SESSIONS = {}
FAILED_LOGINS = {}
AUTH_LOCK = threading.Lock()
DEEP_MODEL = "qwen3.5:27b-q4_K_M"
DEEP_LOCK = threading.BoundedSemaphore(1)
PONDER_BATCH_PATH = re.compile(r"/api/ponder-batches/([0-9a-f]{32})(?:/rows/(\d{1,3}))?")
LOCAL_OPENER = build_opener(ProxyHandler({}))


def grade_batch_submission(submission, assignment, rubric, owner):
    week = assignment["week"]
    model = os.environ.get("OLLAMA_MODEL", "phi4:14b")
    try:
        calibration = calibration_examples(week, owner)
    except (OSError, sqlite3.Error):
        calibration = []
    result = grade(submission, rubric, model, os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
                   120, assignment_prompt=assignment["prompt"], technical_focus=assignment.get("technical_focus"),
                   calibration=calibration, week_number=week)
    return {"model": model, "week": week, "assignment_title": assignment["title"],
            "assignment_prompt": assignment["prompt"], **result}


def load_weeks():
    data = json.loads(WEEKS_FILE.read_text(encoding="utf-8"))
    weeks = data.get("weeks")
    if not isinstance(weeks, list) or len(weeks) != 7:
        raise ValueError("Configure exactly seven course weeks")
    for number, item in enumerate(weeks, start=1):
        if (not isinstance(item, dict) or type(item.get("week")) is not int
                or item["week"] != number or not isinstance(item.get("title"), str)
                or not item["title"].strip() or not isinstance(item.get("prompt"), str)):
            raise ValueError(f"Invalid Week {number} configuration")
    return weeks


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, content_type, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status, data, headers=()):
        self._send(status, json.dumps(data).encode(), "application/json; charset=utf-8", headers)

    def _session_token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return ""
        return cookie["ensign_session"].value if "ensign_session" in cookie else ""

    def _authenticated(self):
        self.authenticated_user = None
        token = self._session_token()
        if not token:
            return False
        key = hashlib.sha256(token.encode()).hexdigest()
        now = time.monotonic()
        with AUTH_LOCK:
            self._prune_sessions(now)
            if key not in SESSIONS:
                return False
            self.authenticated_user = SESSIONS[key]["owner"]
            SESSIONS[key]["last"] = now
        return True

    @staticmethod
    def _prune_sessions(now):
        for key, session in list(SESSIONS.items()):
            if now - session["last"] >= SESSION_SECONDS:
                del SESSIONS[key]

    def _require_login(self, api=False):
        if self._authenticated():
            return True
        if api:
            self._json(401, {"error": "Please sign in again."})
        else:
            self._redirect("/login?expired=1")
        return False

    def _redirect(self, location, headers=()):
        self._send(303, b"", "text/plain; charset=utf-8", (("Location", location), *headers))

    def _login_page(self, reason=""):
        page = (STATIC / "login.html").read_text(encoding="utf-8")
        messages = {"error": "Sign-in failed. Check your credentials and try again.",
                    "busy": "This account is already active, or both instructor slots are in use. Sign out of another session or try again later.",
                    "expired": "You were signed out after 30 minutes of inactivity. Sign in again to continue."}
        message = f'<p class="login-error" role="alert">{messages[reason]}</p>' if reason in messages else ""
        self._send(200, page.replace("{{ERROR}}", message).encode(), "text/html; charset=utf-8")

    def _login(self):
        if self._authenticated():
            self._redirect("/")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Invalid sign-in request")
            fields = parse_qs(self.rfile.read(length).decode("utf-8"), keep_blank_values=True)
            username = fields.get("username", [""])[0]
            password = fields.get("password", [""])[0]
        except (ValueError, UnicodeDecodeError):
            self._redirect("/login?error=1")
            return
        # Caddy supplies the client IP; the app itself listens only on loopback.
        client = self.headers.get("X-Forwarded-For", "").split(",")[0].strip() or self.client_address[0]
        now = time.monotonic()
        with AUTH_LOCK:
            attempts = [when for when in FAILED_LOGINS.get(client, []) if now - when < 300]
            FAILED_LOGINS[client] = attempts
            blocked = len(attempts) >= 5
        if blocked:
            self._send(429, b"Too many sign-in attempts. Try again in five minutes.", "text/plain; charset=utf-8")
            return
        original = (hmac.compare_digest(username.encode(), os.environ.get("GRADER_USER", "instructor").encode())
                    and hmac.compare_digest(password.encode(), os.environ["GRADER_PASSWORD"].encode()))
        test = (hmac.compare_digest(username.encode(), b"instructortestuser")
                and hmac.compare_digest(password.encode(), os.environ["GRADER_TEST_PASSWORD"].encode()))
        if not (original or test):
            with AUTH_LOCK:
                FAILED_LOGINS[client].append(now)
            self._redirect("/login?error=1")
            return
        with AUTH_LOCK:
            self._prune_sessions(now)
            owner = "instructor" if original else "instructortestuser"
            if len(SESSIONS) >= MAX_SESSIONS or any(session["owner"] == owner for session in SESSIONS.values()):
                self._redirect("/login?busy=1")
                return
            token = secrets.token_urlsafe(32)
            FAILED_LOGINS.pop(client, None)
            SESSIONS[hashlib.sha256(token.encode()).hexdigest()] = {"owner": owner, "last": now}
        self._redirect("/", (("Set-Cookie", f"ensign_session={token}; Path=/; HttpOnly; Secure; SameSite=Strict"),))

    def _logout(self):
        token = self._session_token()
        if token:
            with AUTH_LOCK:
                SESSIONS.pop(hashlib.sha256(token.encode()).hexdigest(), None)
        self._redirect("/login", (("Set-Cookie", "ensign_session=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"),))

    def _student_id(self, value):
        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{32}", value):
            raise ValueError("Choose a student from your roster")
        request = Request(f"http://127.0.0.1:8765/api/students/{value}", headers={
            "Host": os.environ.get("ENSIGN_PUBLIC_HOST", "127.0.0.1:8765"),
            "Cookie": f"ensign_session={self._session_token()}",
        })
        try:
            with LOCAL_OPENER.open(request, timeout=5) as response:
                if response.status != 200:
                    raise ValueError("Could not verify the student")
        except HTTPError as exc:
            if exc.code == 404:
                raise ValueError("Choose a student from your roster") from exc
            raise ValueError("Could not verify the roster. Sign in again or retry.") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ValueError("The roster is temporarily unavailable. Retry before finalizing.") from exc
        return value

    def _roster(self):
        request = Request("http://127.0.0.1:8765/api/students", headers={
            "Host": os.environ.get("ENSIGN_PUBLIC_HOST", "127.0.0.1:8765"),
            "Cookie": f"ensign_session={self._session_token()}",
        })
        try:
            with LOCAL_OPENER.open(request, timeout=5) as response:
                return json.load(response)["students"]
        except (OSError, ValueError, KeyError):
            return []

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/health":
            self._json(200, {"status": "ok"})
        elif path == "/login":
            if self._authenticated():
                self._redirect("/")
            else:
                query = urlsplit(self.path).query
                reason = next((name for name in ("busy", "expired", "error") if f"{name}=1" in query), "")
                self._login_page(reason)
        elif path == "/login.css":
            self._send(200, (STATIC / "login.css").read_bytes(), "text/css; charset=utf-8")
        elif not self._require_login(api=path.startswith("/api/")):
            return
        elif path in ("/", "/index.html"):
            self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/app.js":
            self._send(200, (STATIC / "app.js").read_bytes(), "application/javascript; charset=utf-8")
        elif path == "/style.css":
            self._send(200, (STATIC / "style.css").read_bytes(), "text/css; charset=utf-8")
        elif path == "/api/session":
            self._json(200, {"idle_timeout_seconds": SESSION_SECONDS, "user": self.authenticated_user})
        elif path == "/api/ponder-batches":
            self._json(200, {"batches": bulk.batches(self.authenticated_user)})
        elif match := PONDER_BATCH_PATH.fullmatch(path):
            batch_id, position = match.groups()
            result = (bulk.draft(self.authenticated_user, batch_id, int(position)) if position
                      else bulk.batch(self.authenticated_user, batch_id))
            if result is None:
                self._json(404, {"error": "Batch submission unavailable."})
            else:
                self._json(200, result)
        elif path == "/api/student-grades":
            try:
                self._json(200, {"grades": student_grades(self.authenticated_user, load_rubric(RUBRIC_FILE))})
            except (OSError, ValueError, sqlite3.Error):
                self._json(500, {"error": "Could not load Ponder grades."})
        elif path == "/api/recent-finalized":
            try:
                self._json(200, {"grades": recent_finalized_grades(self.authenticated_user)})
            except (OSError, sqlite3.Error) as exc:
                self._json(500, {"error": f"Could not load finalized grades: {exc}"})
        elif path == "/api/model-status":
            model = DEEP_MODEL if parse_qs(urlsplit(self.path).query).get("model") == ["deep"] else os.environ.get("OLLAMA_MODEL", "phi4:14b")
            endpoint = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/") + "/api/tags"
            try:
                with urlopen(Request(endpoint), timeout=5) as response:
                    models = json.load(response)["models"]
                if not any(item.get("name") == model for item in models):
                    self._json(503, {"code": "MODEL_MISSING", "error": f"Ollama is reachable, but {model} is not installed."})
                else:
                    self._json(200, {"status": "ok", "model": model})
            except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as exc:
                self._json(502, {"code": "MODEL_UNREACHABLE", "error": f"The VPS could not check Ollama at {endpoint}: {exc}"})
        elif path in ("/api/rubric", "/api/example-rubric"):
            try:
                self._json(200, load_rubric(RUBRIC_FILE))
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self._json(500, {"error": str(exc)})
        elif path == "/api/weeks":
            try:
                self._json(200, {"weeks": load_weeks()})
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self._json(500, {"error": str(exc)})
        else:
            self._json(404, {"error": "Not found"})

    def do_POST(self):
        if self.path == "/login":
            self._login()
            return
        if self.path == "/logout":
            if self._require_login():
                self._logout()
            return
        batch_route = PONDER_BATCH_PATH.fullmatch(self.path)
        if self.path not in ("/api/grade", "/api/deepen", "/api/review", "/api/trends", "/api/ponder-batches") and not batch_route:
            self._json(404, {"error": "Not found"})
            return
        if not self._require_login(api=True):
            return
        if self.path == "/api/ponder-batches":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                week = int(self.headers.get("X-Ensign-Week", "0"))
                if not 0 < length <= bulk.LIMIT or self.headers.get_content_type() != "application/octet-stream":
                    raise ValueError("Choose a Canvas submissions ZIP up to 10 MB.")
                if not 1 <= week <= 7:
                    raise ValueError("Choose the course week.")
                assignment = load_weeks()[week - 1]
                if not assignment["prompt"].strip():
                    raise ValueError("Choose a week with a saved Ponder prompt.")
                rows = bulk.parse_archive(self.rfile.read(length))
                batch_id = bulk.enqueue(self.authenticated_user, assignment, load_rubric(RUBRIC_FILE), rows, self._roster())
                self._json(202, {"id": batch_id})
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except (OSError, sqlite3.Error):
                self._json(500, {"error": "Could not save the Ponder batch."})
            return
        if batch_route:
            batch_id, position = batch_route.groups()
            valid = position and self.headers.get_content_type() == "application/json"
            success = valid and bulk.retry(self.authenticated_user, batch_id, int(position))
            self._json(202 if success else 404, {"queued": bool(success)})
            return
        if self.path == "/api/trends":
            try:
                rubric = load_rubric(RUBRIC_FILE)
                recent = recent_grades(self.authenticated_user)
                focus = {item["week"]: item.get("technical_focus", "") for item in load_weeks()
                         if any(row["week"] == item["week"] for row in recent)}
                summary = summarize_recent(recent, rubric,
                                           os.environ.get("OLLAMA_MODEL", "phi4:14b"),
                                           os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
                                           technical_focus=focus)
                self._json(200, summary)
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except (OSError, sqlite3.Error) as exc:
                self._json(500, {"error": f"Could not read grading history: {exc}"})
            except RuntimeError as exc:
                self._json(502, {"error": str(exc)})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            max_length = 200_000 if self.path in ("/api/grade", "/api/deepen") else 65_536
            if not 0 < length <= max_length:
                raise ValueError("Request must be under 200 KB")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("Send a valid form")
            if self.path == "/api/review":
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("Send this action from Ensign Grader")
                student_id = self._student_id(payload.get("student_id"))
                record_id = payload.get("record_id")
                if not isinstance(record_id, str) or not re.fullmatch(r"[0-9a-f]{32}", record_id):
                    raise ValueError("Invalid grading decision")
                rubric = bulk.rubric_for_record(self.authenticated_user, record_id) or load_rubric(RUBRIC_FILE)
                decision = save_review(record_id, payload.get("ratings"),
                                       payload.get("scores"), payload.get("total"),
                                       payload.get("note", ""), rubric, self.authenticated_user,
                                       student_id, payload.get("feedback", ""))
                self._json(200, decision)
                return
            submission = payload.get("submission")
            if not isinstance(submission, str) or not submission.strip() or len(submission) > 100_000:
                raise ValueError("Paste a submission under 100,000 characters")
            week = payload.get("week")
            if type(week) is not int or not 1 <= week <= 7:
                raise ValueError("Choose a course week")
            assignment = load_weeks()[week - 1]
            if not assignment["prompt"].strip():
                raise ValueError(f"Week {week} prompt has not been configured yet")
            rubric = load_rubric(RUBRIC_FILE)
            try:
                calibration = calibration_examples(week, self.authenticated_user)
            except (OSError, sqlite3.Error):
                calibration = []
            deep = self.path == "/api/deepen"
            if deep and not DEEP_LOCK.acquire(blocking=False):
                self._json(503, {"code": "DEEP_BUSY", "error": "A deeper review is already running. Try again after it finishes."})
                return
            model = DEEP_MODEL if deep else os.environ.get("OLLAMA_MODEL", "phi4:14b")
            try:
                result = grade(submission, rubric, model, os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"), 180 if deep else 120, assignment_prompt=assignment["prompt"], technical_focus=assignment.get("technical_focus"), calibration=calibration, week_number=week)
            finally:
                if deep:
                    DEEP_LOCK.release()
            if deep:
                self._json(200, {"model": model, "week": week, "assignment_title": assignment["title"], **result})
                return
            try:
                record_id = save_recommendation(week, assignment["title"], result, self.authenticated_user)
                storage_warning = None
            except (OSError, sqlite3.Error):
                record_id = None
                storage_warning = "This result could not be saved for instructor review or trends."
            self._json(200, {"assignment": rubric["assignment"], "week": week, "assignment_title": assignment["title"], "assignment_prompt": assignment["prompt"], "rubric": rubric, "model": model, "record_id": record_id, "storage_warning": storage_warning, **result})
        except (ValueError, TypeError, KeyError, json.JSONDecodeError) as exc:
            self._json(400, {"error": str(exc)})
        except OSError as exc:
            self._json(500, {"error": str(exc)})
        except RuntimeError as exc:
            self._json(502, {"code": "MODEL_ERROR", "error": str(exc)})
        except sqlite3.Error as exc:
            self._json(500, {"error": f"Could not save instructor decision: {exc}"})


def main():
    host = os.environ.get("GRADER_HOST", "127.0.0.1")
    port = int(os.environ.get("GRADER_PORT", "8080"))
    if not os.environ.get("GRADER_PASSWORD") or not os.environ.get("GRADER_TEST_PASSWORD"):
        raise SystemExit("Set GRADER_PASSWORD and GRADER_TEST_PASSWORD before starting the web app")
    print(f"Serving EnsignGrader on {host}:{port}", flush=True)
    bulk.initialize()
    threading.Thread(target=bulk.run, args=(grade_batch_submission,), daemon=True).start()
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
