"""Persistent weekly batches and their private email outbox."""

import argparse
import hashlib
import json
import os
import re
import secrets
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

IDENTIFIER = re.compile(r"[0-9a-f]{32}")
INSTRUCTOR_KEY = hashlib.sha256(b"instructor").hexdigest()
MAX_ROWS = 25


def now():
    return datetime.now(timezone.utc)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    draft = path.with_suffix(".tmp")
    draft.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    draft.replace(path)


def pasted_rows(raw):
    for line in raw.splitlines():
        line = line.strip().lstrip("\ufeff")
        fields = re.split(r"[\t,]|\s+(?=https://)", line, maxsplit=1)
        name, remainder = fields if len(fields) == 2 else (fields[0], "")
        yield {"name": name.strip().strip('"'), "link": remainder.strip().strip('"')}


def parse_rows(raw, get_video, limit=MAX_ROWS):
    rows = []
    pasted = isinstance(raw, str)
    if not pasted and len(raw) > limit:
        raise ValueError(f"Start a batch with up to {limit} recordings.")
    entries = pasted_rows(raw) if pasted else raw
    for line_number, entry in enumerate(entries, 1):
        if not isinstance(entry, dict) or not all(isinstance(entry.get(key), str) for key in ("name", "link")):
            raise ValueError(f"Row {line_number} needs a student first name and YouTube link.")
        name, link = entry["name"].strip(), entry["link"].strip()
        if not name and not link:
            continue
        if pasted and not rows and name.casefold() in {"name", "student", "first name", "student first name"} and link.casefold() in {
            "youtube", "link", "video link", "youtube link", "video url", "youtube url"
        }:
            continue
        if len(rows) == limit:
            raise ValueError(f"Start a batch with up to {limit} recordings.")
        if not name or len(name) > 60 or any(ord(char) < 32 for char in name):
            raise ValueError(f"Row {line_number} needs a student first name up to 60 characters.")
        try:
            recording = get_video(link)
        except ValueError as error:
            raise ValueError(f"Row {line_number} needs a link to one YouTube recording.") from error
        rows.append({"name": name, **recording})
    if not rows:
        raise ValueError("Enter at least one student first name and YouTube link.")
    return rows


def summarize(batch, get_job):
    jobs = [get_job(row["job_id"]) for row in batch["rows"]]
    return {
        "total": len(jobs),
        "ready": sum(job is not None and job["status"] == "ready" for job in jobs),
        "failed": sum(job is not None and job["status"] == "error" for job in jobs),
    }


def send_completion(data, batch_id, week, counts, address, password_file):
    import fcntl

    notices = data / "notices"
    notices.mkdir(exist_ok=True)
    path = notices / f"{batch_id}.json"
    reference = f"EnsignBatch{batch_id}"
    with (notices / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read(path) if path.is_file() else {}
        if state.get("sent_at") or state.get("sending_at") or state.get("lease"):
            return
        origin = os.environ.get("ENSIGN_PUBLIC_ORIGIN")
        review_url = f"{origin}/video/" if origin else "http://127.0.0.1:8765/"
        message = EmailMessage()
        message["From"] = address
        message["To"] = address
        message["Subject"] = f"Ensign Video Grader · Week {week} batch complete"
        message.set_content(
            f"Ready: {counts['ready']}\nFailed: {counts['failed']}\n\n"
            f"Review batch: {review_url}?batch={batch_id}\n\n"
            f"{reference}\n"
        )
        password = "".join(password_file.read_text(encoding="utf-8").split())
        smtp = smtplib.SMTP("smtp.gmail.com", 587, timeout=15)
        try:
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(address, password)
            # Preserve this marker if Gmail may have accepted the message before a disconnect.
            write(path, {**state, "sending_at": now().isoformat()})
            try:
                smtp.send_message(message)
            except (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError):
                write(path, state)
                raise
            write(path, {**state, "sent_at": now().isoformat()})
        finally:
            smtp.close()


def notify(data, action, batch_id, lease):
    # The CLI runs on the Linux server through the existing private SSH connection.
    import fcntl

    folder = data / "accounts" / INSTRUCTOR_KEY
    if not (folder / "batches").is_dir():
        return None
    notices = folder / "notices"
    notices.mkdir(exist_ok=True)

    def get_job(job_id):
        path = folder / job_id / "review.json"
        return read(path) if path.is_file() else None

    with (notices / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if action == "sent":
            if not batch_id or not IDENTIFIER.fullmatch(batch_id):
                raise ValueError("Invalid batch ID.")
            path = notices / f"{batch_id}.json"
            state = read(path)
            if not lease or lease != state.get("lease"):
                raise ValueError("Invalid notification claim.")
            if not state.get("sent_at"):
                write(path, {**state, "sent_at": now().isoformat()})
            return {"sent": True}
        for path in sorted((folder / "batches").glob("*.json"), key=lambda item: item.stat().st_mtime):
            batch = read(path)
            if not batch.get("notify"):
                continue
            state_path = notices / path.name
            state = read(state_path) if state_path.is_file() else {}
            if state.get("sent_at") or state.get("sending_at") or state.get("expires", "") > now().isoformat():
                continue
            counts = summarize(batch, get_job)
            if counts["ready"] + counts["failed"] != counts["total"]:
                continue
            lease = secrets.token_hex(16)
            write(state_path, {"lease": lease, "expires": (now() + timedelta(minutes=15)).isoformat()})
            return {"id": batch["id"], "week": batch["week"], "lease": lease, **counts}
    return None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("claim", "sent"))
    parser.add_argument("batch_id", nargs="?")
    parser.add_argument("lease", nargs="?")
    parser.add_argument("--data", type=Path, default=Path("/var/lib/ensignvideo"))
    args = parser.parse_args()
    print(json.dumps(notify(args.data, args.action, args.batch_id, args.lease)))
