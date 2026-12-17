"""Local demo API for the WIP application flow.

Run from the repository root with: python application-flow/server.py
Demo state is persisted in a local SQLite file under application-flow/data/.
"""
from __future__ import annotations

import base64
import binascii
import errno
import json
import os
import re
import smtplib
import sqlite3
import threading
from email.message import EmailMessage
import uuid
from datetime import datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get(
    "WIP_DATABASE_PATH",
    Path(__file__).resolve().parent / "data" / "application-flow.sqlite3",
))
LOCK = threading.Lock()
APPLICATIONS: list[dict] = []
RESUMES: dict[str, dict] = {}
MAX_RESUME_BYTES = 5 * 1024 * 1024
JOBS: dict[str, dict] = {}
LEARNING_STATE: dict | None = None
PIPELINE_STAGES = ("Submitted", "Screening", "Assessment", "Interview", "Offer", "Hired", "Rejected", "Withdrawn")


def load_store() -> None:
    """Load the demo's roles, applications, and resumes from local SQLite."""
    global LEARNING_STATE
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS app_state "
            "(state_key TEXT PRIMARY KEY, state_value TEXT NOT NULL)"
        )
        rows = dict(connection.execute("SELECT state_key, state_value FROM app_state"))
    APPLICATIONS.clear()
    APPLICATIONS.extend(json.loads(rows.get("applications", "[]")))
    JOBS.clear()
    JOBS.update({job["jobId"]: job for job in json.loads(rows.get("jobs", "[]"))})
    saved_resumes = json.loads(rows.get("resumes", "{}"))
    RESUMES.clear()
    RESUMES.update({
        key: {**resume, "content": base64.b64decode(resume["content"])}
        for key, resume in saved_resumes.items()
    })
    LEARNING_STATE = json.loads(rows["learning"]) if rows.get("learning") not in (None, "null") else None


def save_store() -> None:
    """Persist the in-memory demo state so it survives a server restart."""
    saved_resumes = {
        key: {**resume, "content": base64.b64encode(resume["content"]).decode("ascii")}
        for key, resume in RESUMES.items()
    }
    states = {
        "applications": json.dumps(APPLICATIONS, ensure_ascii=False),
        "jobs": json.dumps(list(JOBS.values()), ensure_ascii=False),
        "resumes": json.dumps(saved_resumes, ensure_ascii=False),
        "learning": json.dumps(LEARNING_STATE, ensure_ascii=False),
    }
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS app_state "
            "(state_key TEXT PRIMARY KEY, state_value TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO app_state(state_key, state_value) VALUES (?, ?) "
            "ON CONFLICT(state_key) DO UPDATE SET state_value = excluded.state_value",
            states.items(),
        )


load_store()


class BooleanSearch:
    """Small recursive-descent parser with NOT > AND > OR precedence."""

    def __init__(self, expression: str):
        if len(expression) > 500:
            raise ValueError("Search query must be 500 characters or fewer")
        self.tokens = re.findall(r'"(?:[^"\\]|\\.)*"|\(|\)|\bAND\b|\bOR\b|\bNOT\b|[^\s()]+', expression, re.I)
        self.position = 0

    def peek(self):
        return self.tokens[self.position].upper() if self.position < len(self.tokens) else None

    def take(self):
        token = self.tokens[self.position]
        self.position += 1
        return token

    def parse(self):
        if not self.tokens:
            return None
        result = self.parse_or()
        if self.position != len(self.tokens):
            raise ValueError("Unexpected token in Boolean search")
        return result

    def parse_or(self):
        node = self.parse_and()
        while self.peek() == "OR":
            self.take()
            node = ("OR", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_unary()
        while self.peek() == "AND":
            self.take()
            node = ("AND", node, self.parse_unary())
        return node

    def parse_unary(self):
        if self.peek() == "NOT":
            self.take()
            return ("NOT", self.parse_unary())
        if self.peek() == "(":
            self.take()
            node = self.parse_or()
            if self.peek() != ")":
                raise ValueError("Missing closing parenthesis in Boolean search")
            self.take()
            return node
        token = self.peek()
        if token is None or token in ("AND", "OR", ")"):
            raise ValueError("Expected a search term in Boolean search")
        raw = self.take()
        if raw.startswith('"'):
            if len(raw) < 2 or not raw.endswith('"'):
                raise ValueError("Quoted phrases must have a closing quotation mark")
            term = raw[1:-1].strip()
            if not term:
                raise ValueError("Quoted phrases cannot be empty")
        else:
            term = raw
        return ("TERM", term)

    @staticmethod
    def matches(node, text: str) -> bool:
        if node is None:
            return True
        operator = node[0]
        if operator == "TERM":
            return node[1].casefold() in text.casefold()
        if operator == "NOT":
            return not BooleanSearch.matches(node[1], text)
        if operator == "AND":
            return BooleanSearch.matches(node[1], text) and BooleanSearch.matches(node[2], text)
        return BooleanSearch.matches(node[1], text) or BooleanSearch.matches(node[2], text)


def applicant_search_text(record: dict) -> str:
    return " ".join(str(value) for value in (
        record.get("candidateName", ""), record.get("candidateEmail", ""),
        record.get("jobTitle", ""), record.get("jobId", ""), record.get("skills", ""),
        record.get("expertise", ""), record.get("qualifications", ""),
        record.get("experience", ""), record.get("eligibility", ""),
    ))



def skill_list(source: dict, field: str) -> list[str]:
    value = source.get(field, [])
    if isinstance(value, str):
        value = [part.strip() for part in re.split(r"[,\n]+", value)]
    if not isinstance(value, list):
        raise ValueError(f"{field} must be a list of skill names")
    cleaned = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{field} values must be text")
        item = item.strip()
        if item and item.casefold() not in {entry.casefold() for entry in cleaned}:
            cleaned.append(item)
    return cleaned


def build_job(payload: dict, existing: dict | None = None) -> dict:
    existing_id = (existing or {}).get("jobId")
    if existing_id and "jobId" in payload and str(payload["jobId"]).strip() != existing_id:
        raise ValueError("Role reference cannot be changed")
    job_id = existing_id or str(payload.get("jobId", "")).strip()
    title = str(payload.get("jobTitle", (existing or {}).get("jobTitle", ""))).strip()
    if not job_id or not title:
        raise ValueError("jobId and jobTitle are required")
    enabled = payload.get("enabled", (existing or {}).get("enabled", True))
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be true or false")
    criteria_source = payload.get("screeningCriteria", (existing or {}).get("screeningCriteria", {}))
    if not isinstance(criteria_source, dict):
        raise ValueError("screeningCriteria must be an object")
    boolean_query = str(criteria_source.get("booleanQuery", "")).strip()
    try:
        BooleanSearch(boolean_query).parse()
    except ValueError as exc:
        raise ValueError(f"Invalid Boolean screening query: {exc}") from exc
    return {
        "jobId": job_id,
        "jobTitle": title,
        "department": str(payload.get("department", (existing or {}).get("department", ""))).strip(),
        "experienceLevel": str(payload.get("experienceLevel", (existing or {}).get("experienceLevel", ""))).strip(),
        "expertise": str(payload.get("expertise", (existing or {}).get("expertise", ""))).strip(),
        "description": str(payload.get("description", (existing or {}).get("description", ""))).strip(),
        "enabled": enabled,
        "screeningCriteria": {
            "mandatorySkills": skill_list(criteria_source, "mandatorySkills"),
            "keySkills": skill_list(criteria_source, "keySkills"),
            "optionalSkills": skill_list(criteria_source, "optionalSkills"),
            "redFlags": skill_list(criteria_source, "redFlags"),
            "booleanQuery": boolean_query,
        },
        "updatedAt": now_iso(),
        "createdAt": (existing or {}).get("createdAt", now_iso()),
    }


def contains_skill(profile_text: str, skill: str) -> bool:
    # Match skill phrases without treating (for example) "R" as a match in "risk".
    pattern = rf"(?<![A-Za-z0-9]){re.escape(skill)}(?![A-Za-z0-9])"
    return re.search(pattern, profile_text, re.I) is not None


def screen_candidate(candidate: dict, job: dict) -> dict:
    criteria = job["screeningCriteria"]
    profile = applicant_search_text(candidate)
    matched = lambda entries: [entry for entry in entries if contains_skill(profile, entry)]
    mandatory_matched = matched(criteria["mandatorySkills"])
    missing_mandatory = [entry for entry in criteria["mandatorySkills"] if entry not in mandatory_matched]
    expression = BooleanSearch(criteria["booleanQuery"]).parse()
    boolean_match = BooleanSearch.matches(expression, profile)
    return {
        "jobId": job["jobId"],
        "evaluatedAt": now_iso(),
        "mandatorySkillsMatched": mandatory_matched,
        "mandatorySkillsMissing": missing_mandatory,
        "allMandatorySkillsPresent": not missing_mandatory,
        "keySkillsMatched": matched(criteria["keySkills"]),
        "optionalSkillsMatched": matched(criteria["optionalSkills"]),
        "redFlagsForHumanReview": matched(criteria["redFlags"]),
        "booleanQuery": criteria["booleanQuery"],
        "booleanQueryMatched": boolean_match,
        "reviewStatus": "human_review_required",
    }


def send_email(recipient: str, subject: str, body: str, purpose: str) -> dict:
    """Attempt an SMTP send without letting mail configuration break an application request."""
    host = os.getenv("SMTP_HOST", "").strip()
    sender = os.getenv("SMTP_FROM", "").strip()
    if not host or not sender:
        return {"status": "not_configured", "sentAt": None}
    try:
        port = int(os.getenv("SMTP_PORT", "587").strip())
        if not 1 <= port <= 65535:
            raise ValueError("SMTP port is outside the valid range")
        username = os.getenv("SMTP_USER", "").strip()
        password = os.getenv("SMTP_PASSWORD", "")
        use_ssl_value = os.getenv("SMTP_USE_SSL", "false").strip().lower()
        if use_ssl_value not in {"true", "false"}:
            raise ValueError("SMTP_USE_SSL must be true or false")
        if username and not password:
            raise ValueError("SMTP password is required when a username is set")

        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = sender
        message["To"] = recipient
        message.set_content(body)
        if use_ssl_value == "true":
            with smtplib.SMTP_SSL(host, port, timeout=15) as client:
                if username:
                    client.login(username, password)
                client.send_message(message)
        else:
            with smtplib.SMTP(host, port, timeout=15) as client:
                client.starttls()
                if username:
                    client.login(username, password)
                client.send_message(message)
        return {"status": "sent", "sentAt": now_iso()}
    except Exception as exc:
        print(f"{purpose} email delivery failed: {type(exc).__name__}")
        return {"status": "failed", "sentAt": None, "detail": "Email provider delivery failed"}


def send_confirmation(record: dict) -> dict:
    """Send a candidate receipt email when SMTP environment settings are configured."""
    body = (
        f"Hello {record['candidateName']},\n\n"
        f"We have received your application for {record['jobTitle']} "
        f"(reference {record['id']}). The hiring team will review it and update you.\n\n"
        "Regards,\nTalent Acquisition"
    )
    return send_email(
        record["candidateEmail"], f"Application received: {record['jobTitle']}", body,
        "Confirmation",
    )


def format_candidate_time(value: str) -> str:
    """Render ATS interview timestamps for candidates in India Standard Time."""
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        india_time = parsed.astimezone(timezone(timedelta(hours=5, minutes=30), name="IST"))
        return india_time.strftime("%a, %d %b %Y at %I:%M %p IST").replace(" at 0", " at ")
    except (TypeError, ValueError):
        return str(value)


def send_candidate_update(record: dict, updates: list[str]) -> dict:
    """Send the candidate a status/interview/outcome update when SMTP is configured."""
    body = (
        f"Hello {record['candidateName']},\n\n"
        f"There is an update on your application for {record['jobTitle']} "
        f"(reference {record['id']}):\n\n"
        + "\n".join(f"- {update}" for update in updates)
        + "\n\nRegards,\nTalent Acquisition"
    )
    return send_email(
        record["candidateEmail"], f"Update on your application: {record['jobTitle']}", body,
        "Candidate update",
    )


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _json(self, status: int, payload: dict):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        # A 5 MiB resume expands to under 7 MiB in base64.
        if length > 8_000_000:
            raise ValueError("Request body is too large")
        value = json.loads(self.rfile.read(length) or b"{}")
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
        return value

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/health":
            return self._json(200, {"ok": True, "service": "application-flow-demo"})
        if parsed.path == "/api/learning/state":
            with LOCK:
                return self._json(200, {"state": LEARNING_STATE})
        if parsed.path == "/api/candidate/applications":
            # Demo-only email lookup; this is not an authenticated identity check.
            email = self.headers.get("X-Demo-Email", "").strip().lower()
            if not email:
                return self._json(400, {"error": "Enter the email used on your application"})
            with LOCK:
                records = [dict(item) for item in APPLICATIONS
                           if item["candidateEmail"].lower() == email]
            visible = [{
                **{key: item.get(key) for key in (
                    "id", "jobTitle", "candidateEmail", "stage", "createdAt",
                    "updatedAt", "interview", "result",
                )},
                "activity": [event for event in item.get("activity", [])
                             if event.get("type") in (
                                 "submitted", "confirmation_email", "candidate_notification"
                             )],
            } for item in records]
            return self._json(200, {"applications": visible, "count": len(visible)})
        if parsed.path == "/api/applications":
            # Demo-only identity filter. Production requires authenticated roles.
            email = self.headers.get("X-Demo-Email", "").strip().lower()
            params = parse_qs(parsed.query)
            query = params.get("q", [""])[0].strip()
            stage = params.get("stage", [""])[0].strip()
            job_id = params.get("jobId", [""])[0].strip()
            try:
                expression = BooleanSearch(query).parse()
            except ValueError as exc:
                return self._json(400, {"error": str(exc)})
            with LOCK:
                records = [dict(item) for item in APPLICATIONS]
            if email:
                records = [item for item in records if item["candidateEmail"].lower() == email]
            if stage:
                records = [item for item in records if item.get("stage") == stage]
            if job_id:
                records = [item for item in records if item.get("jobId") == job_id]
            if expression:
                records = [item for item in records if BooleanSearch.matches(expression, applicant_search_text(item))]
            return self._json(200, {"applications": records, "count": len(records), "stages": PIPELINE_STAGES})
        if parsed.path == "/api/jobs":
            with LOCK:
                jobs = [dict(job) for job in JOBS.values()]
            return self._json(200, {"jobs": jobs})
        if parsed.path == "/api/ats/stages":
            return self._json(200, {"stages": PIPELINE_STAGES})
        if parsed.path == "/api/ats/jobs":
            with LOCK:
                records = [dict(item) for item in APPLICATIONS]
            jobs = {}
            for item in records:
                job = jobs.setdefault(item["jobId"], {
                    "jobId": item["jobId"], "jobTitle": item["jobTitle"],
                    "total": 0, "stageCounts": {}, "applications": [],
                })
                job["total"] += 1
                job["stageCounts"][item["stage"]] = job["stageCounts"].get(item["stage"], 0) + 1
                job["applications"].append(item)
            return self._json(200, {"jobs": list(jobs.values())})
        match = re.fullmatch(r"/api/resumes/([a-f0-9-]+)", parsed.path)
        if match:
            with LOCK:
                resume = RESUMES.get(match.group(1))
            if not resume:
                return self._json(404, {"error": "Resume not found"})
            self.send_response(200)
            self.send_header("Content-Type", resume["contentType"])
            self.send_header("Content-Disposition", f'attachment; filename="{resume["filename"]}"')
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(resume["content"])))
            self.end_headers()
            self.wfile.write(resume["content"])
            return
        return super().do_GET()

    def do_PUT(self):
        global LEARNING_STATE
        if urlparse(self.path).path != "/api/learning/state":
            return self._json(404, {"error": "Not found"})
        try:
            data = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": str(exc)})
        state = data.get("state")
        if not isinstance(state, dict) or not isinstance(state.get("modules"), list):
            return self._json(400, {"error": "Learning state must include a modules list"})
        with LOCK:
            LEARNING_STATE = state
            save_store()
        return self._json(200, {"saved": True})

    def do_POST(self):
        route = urlparse(self.path).path
        if route == "/api/jobs":
            try:
                data = self._body()
                job = build_job(data)
            except (ValueError, json.JSONDecodeError) as exc:
                return self._json(400, {"error": str(exc)})
            with LOCK:
                if job["jobId"] in JOBS:
                    return self._json(409, {"error": "A role with this jobId already exists"})
                JOBS[job["jobId"]] = job
                save_store()
            return self._json(201, {"job": job})
        retry_match = re.fullmatch(r"/api/applications/([a-f0-9-]+)/notifications/retry", route)
        if retry_match:
            try:
                data = self._body()
            except (ValueError, json.JSONDecodeError) as exc:
                return self._json(400, {"error": str(exc)})
            retry_type = str(data.get("type", "")).strip().lower()
            if retry_type not in {"confirmation", "update"}:
                return self._json(400, {"error": "Notification type must be confirmation or update"})
            application_id = retry_match.group(1)
            with LOCK:
                record = next((item for item in APPLICATIONS if item["id"] == application_id), None)
                if not record:
                    return self._json(404, {"error": "Application not found"})
                status_key = "confirmationEmail" if retry_type == "confirmation" else "candidateNotification"
                previous_delivery = record.get(status_key) or {}
                if previous_delivery.get("status") == "sent":
                    return self._json(409, {"error": "This notification was already sent"})
                if retry_type == "update":
                    updates = record.get("lastCandidateUpdates") or []
                    if not updates:
                        return self._json(409, {"error": "No candidate-facing update is available to resend"})
                else:
                    updates = []
                retry_record = dict(record)
            delivery = (send_confirmation(retry_record) if retry_type == "confirmation"
                        else send_candidate_update(retry_record, updates))
            with LOCK:
                record = next((item for item in APPLICATIONS if item["id"] == application_id), None)
                if not record:
                    return self._json(404, {"error": "Application not found"})
                record[status_key] = delivery
                label = "confirmation" if retry_type == "confirmation" else "update"
                record.setdefault("activity", []).append({
                    "type": "confirmation_email" if retry_type == "confirmation" else "candidate_notification",
                    "at": now_iso(),
                    "message": f"Candidate {label} email retry {delivery['status']}",
                })
                save_store()
                updated = dict(record)
            return self._json(200, {"application": updated, "delivery": delivery})
        if route != "/api/applications":
            return self._json(404, {"error": "Not found"})
        try:
            data = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": str(exc)})
        required = ("jobId", "candidateName", "candidateEmail")
        if any(not str(data.get(key, "")).strip() for key in required):
            return self._json(400, {"error": "Job and candidate details are required"})
        email = str(data["candidateEmail"]).strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
            return self._json(400, {"error": "Enter a valid email address"})
        resume_data = data.get("resume")
        if not isinstance(resume_data, dict) or not resume_data.get("filename") or not resume_data.get("base64"):
            return self._json(400, {"error": "Please attach your resume"})
        filename = re.sub(r"[^A-Za-z0-9._ -]", "_", Path(str(resume_data["filename"])).name)[:180]
        extension = Path(filename).suffix.lower()
        types = {
            ".pdf": "application/pdf",
            ".doc": "application/msword",
            ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }
        if extension not in types:
            return self._json(400, {"error": "Resume must be a PDF, DOC, or DOCX file"})
        try:
            resume_bytes = base64.b64decode(str(resume_data["base64"]), validate=True)
        except (binascii.Error, ValueError):
            return self._json(400, {"error": "Resume upload is not valid base64 data"})
        if not resume_bytes or len(resume_bytes) > MAX_RESUME_BYTES:
            return self._json(400, {"error": "Resume must be between 1 byte and 5 MB"})
        if extension == ".pdf" and not resume_bytes.startswith(b"%PDF-"):
            return self._json(400, {"error": "The selected file does not appear to be a PDF"})
        if extension == ".docx" and not resume_bytes.startswith(b"PK"):
            return self._json(400, {"error": "The selected file does not appear to be a DOCX document"})

        with LOCK:
            role = JOBS.get(str(data["jobId"]).strip())
            if not role:
                return self._json(404, {"error": "This role is no longer available"})
            if not role.get("enabled", True):
                return self._json(409, {"error": "This role is not accepting applications"})
            duplicate = next((item for item in APPLICATIONS
                              if item["jobId"] == role["jobId"]
                              and item["candidateEmail"].lower() == email), None)
            if duplicate:
                return self._json(409, {"error": "You have already applied for this role"})
            resume_id = str(uuid.uuid4())
            RESUMES[resume_id] = {
                "filename": filename,
                "contentType": types[extension],
                "content": resume_bytes,
            }
            record = {
                "id": str(uuid.uuid4()),
                "jobId": role["jobId"],
                "jobTitle": role["jobTitle"],
                "candidateName": str(data["candidateName"]).strip(),
                "candidateEmail": email,
                "phone": str(data.get("phone", "")).strip(),
                "skills": data.get("skills", []),
                "expertise": str(data.get("expertise", "")).strip(),
                "qualifications": data.get("qualifications", []),
                "experience": data.get("experience", []),
                "eligibility": data.get("eligibility", {}),
                "declarations": data.get("declarations", {}),
                "resumeName": filename,
                "resumeId": resume_id,
                "stage": "Submitted",
                "createdAt": now_iso(),
                "updatedAt": now_iso(),
                "interview": None,
                "result": "",
                "activity": [{"type": "submitted", "at": now_iso(),
                              "message": "Application received"}],
            }
            record["screening"] = screen_candidate(record, role) if role else None
            APPLICATIONS.append(record)
            save_store()
        email_delivery = send_confirmation(record)
        with LOCK:
            record["confirmationEmail"] = email_delivery
            record["activity"].append({
                "type": "confirmation_email", "at": now_iso(),
                "message": f"Candidate confirmation email {email_delivery['status']}",
            })
            save_store()
        return self._json(201, {"application": record, "confirmationEmail": email_delivery})

    def do_PATCH(self):
        route = urlparse(self.path).path
        job_match = re.fullmatch(r"/api/jobs/([^/]+)", route)
        if job_match:
            try:
                data = self._body()
            except (ValueError, json.JSONDecodeError) as exc:
                return self._json(400, {"error": str(exc)})
            with LOCK:
                job_id = job_match.group(1)
                existing = JOBS.get(job_id)
                if not existing:
                    return self._json(404, {"error": "Role not found"})
                try:
                    updated = build_job(data, existing)
                except ValueError as exc:
                    return self._json(400, {"error": str(exc)})
                JOBS[job_id] = updated
                save_store()
            return self._json(200, {"job": updated})
        match = re.fullmatch(r"/api/applications/([a-f0-9-]+)", route)
        if not match:
            return self._json(404, {"error": "Not found"})
        try:
            data = self._body()
        except (ValueError, json.JSONDecodeError) as exc:
            return self._json(400, {"error": str(exc)})
        with LOCK:
            record = next((item for item in APPLICATIONS if item["id"] == match.group(1)), None)
            if not record:
                return self._json(404, {"error": "Application not found"})
            messages = []
            candidate_updates = []
            if "stage" in data:
                new_stage = str(data["stage"]).strip()
                if new_stage not in PIPELINE_STAGES:
                    return self._json(400, {"error": "Invalid ATS stage", "allowedStages": PIPELINE_STAGES})
                if new_stage != record["stage"]:
                    record["stage"] = new_stage
                    messages.append(f"Application stage updated to {record['stage']}")
                    candidate_updates.append(f"Your application status is now {record['stage']}.")
            if "interview" in data:
                interview = data["interview"]
                if interview != record.get("interview"):
                    record["interview"] = interview
                    messages.append("Interview details updated")
                    if isinstance(interview, dict):
                        details = "Interview details have been updated."
                        if interview.get("at"):
                            details += f" Time: {format_candidate_time(interview['at'])}."
                        if interview.get("format"):
                            details += f" Format: {interview['format']}."
                        if interview.get("note"):
                            details += f" Details: {interview['note']}"
                        candidate_updates.append(details)
                    elif interview is None:
                        candidate_updates.append("Your interview has been cancelled or removed.")
            if "result" in data:
                new_result = str(data["result"]).strip()
                if new_result != record.get("result", ""):
                    record["result"] = new_result
                    messages.append(f"Application result updated: {record['result']}")
                    if new_result:
                        candidate_updates.append(f"The hiring team has shared this outcome: {new_result}")
            if not messages:
                return self._json(400, {"error": "No supported application changes supplied"})
            record["updatedAt"] = now_iso()
            record["activity"].extend(
                {"type": "update", "at": record["updatedAt"], "message": message}
                for message in messages
            )
            if candidate_updates:
                record["lastCandidateUpdates"] = candidate_updates.copy()
            updated = dict(record)
        email_delivery = send_candidate_update(updated, candidate_updates) if candidate_updates else {
            "status": "not_required", "sentAt": None
        }
        if candidate_updates:
            with LOCK:
                record = next((item for item in APPLICATIONS if item["id"] == match.group(1)), None)
                if record:
                    record["candidateNotification"] = email_delivery
                    record["activity"].append({
                        "type": "candidate_notification", "at": now_iso(),
                        "message": f"Candidate update email {email_delivery['status']}",
                    })
                    save_store()
                    updated = dict(record)
        else:
            with LOCK:
                save_store()
        return self._json(200, {"application": updated, "candidateNotification": email_delivery})

    def log_message(self, format, *args):
        print("%s - %s" % (self.log_date_time_string(), format % args))


def listen_address() -> tuple[str, int]:
    """Use Catalyst's assigned port in the cloud; keep local development loopback-only."""
    catalyst_port = os.getenv("X_ZOHO_CATALYST_LISTEN_PORT")
    if catalyst_port:
        return ("0.0.0.0", int(catalyst_port))
    return ("127.0.0.1", int(os.getenv("PORT", "8000")))


if __name__ == "__main__":
    address = listen_address()
    try:
        server = ThreadingHTTPServer(address, Handler)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE or getattr(exc, "winerror", None) == 10048:
            print(f"Port {address[1]} is already in use. Close the other server or choose another port with PORT=8001.")
            raise SystemExit(1) from exc
        if exc.errno == errno.EACCES or getattr(exc, "winerror", None) == 10013:
            print(f"Permission was denied opening port {address[1]}. If another service is using it, choose another port (for example PORT=8002); otherwise check local firewall settings.")
            raise SystemExit(1) from exc
        raise
    print(f"Application flow demo: http://{address[0]}:{address[1]}/application-flow/login.html")
    print(f"SQLite demo database: {DB_PATH}")
    print("Use fictional candidate data only. Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping application flow demo server.")
    finally:
        server.server_close()


