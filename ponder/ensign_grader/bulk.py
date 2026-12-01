"""Private, restartable Ponder grading of written Canvas submissions."""

import io
import json
import logging
import re
import threading
import time
import uuid
import zipfile
from html.parser import HTMLParser
from pathlib import PurePosixPath
from xml.etree import ElementTree

from .store import _connect, insert_recommendation

LIMIT = 10 * 1024 ** 2
ROW_LIMIT = 100
FILE_LIMIT = 256 * 1024
WAKE = threading.Event()


class CanvasText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = ""
        self.heading = []
        self.content = []

    def handle_starttag(self, tag, attrs):
        if self.skip:
            return
        if tag in {"script", "style", "title", "h1"}:
            self.skip = tag
        elif tag in {"p", "br", "div", "li", "tr", "blockquote"}:
            self.content.append("\n")

    def handle_endtag(self, tag):
        if tag == self.skip:
            self.skip = ""
        if tag in {"p", "div", "li", "tr", "blockquote"}:
            self.content.append("\n")

    def handle_data(self, data):
        if self.skip == "h1":
            self.heading.append(data)
        elif not self.skip:
            self.content.append(data)


def written_content(raw, extension):
    if extension in {".html", ".htm"}:
        parser = CanvasText()
        parser.feed(raw.decode("utf-8-sig", errors="replace"))
        heading = "".join(parser.heading)
        name = " ".join(heading.rsplit(":", 1)[1].split()) if ":" in heading else ""
        return name[:120], "".join(parser.content).strip()
    if extension in {".txt", ".md"}:
        return "", raw.decode("utf-8-sig", errors="replace").strip()
    if extension == ".docx":
        with zipfile.ZipFile(io.BytesIO(raw)) as document:
            body = document.getinfo("word/document.xml")
            if body.file_size > FILE_LIMIT:
                raise ValueError("The document is too large.")
            data = document.read(body)
        namespace = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        xml = ElementTree.fromstring(data)
        return "", "\n".join("".join(part.text or "" for part in paragraph.findall(".//w:t", namespace))
                            for paragraph in xml.findall(".//w:p", namespace)).strip()
    raise ValueError("Unsupported attachment.")


def parse_archive(raw):
    owners = {}
    expanded = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if len(entries) > 1000:
                raise ValueError("The ZIP contains too many entries.")
            for info in entries:
                parts = PurePosixPath(info.filename.replace("\\", "/"))
                if info.is_dir() or any(part.startswith(".") or part == "__MACOSX" for part in parts.parts):
                    continue
                identity = re.fullmatch(r"(.+?)_(?:late_)?(\d{1,20})_(.+)", parts.name)
                key = identity[2] if identity else parts.name
                if key not in owners:
                    if len(owners) >= ROW_LIMIT:
                        raise ValueError("Use a ZIP with up to 100 student submissions.")
                    owners[key] = {"canvas_id": identity[2] if identity else "", "name": (
                        identity[1].replace("_", " ") if identity else parts.stem
                    )[:120], "texts": [], "unreadable": False}
                row = owners[key]
                if info.file_size > FILE_LIMIT or parts.suffix.lower() not in {".html", ".htm", ".txt", ".md", ".docx"}:
                    row["unreadable"] = True
                    continue
                expanded += info.file_size
                if expanded > LIMIT:
                    raise ValueError("The submissions expand to more than 10 MB.")
                try:
                    name, content = written_content(archive.read(info), parts.suffix.lower())
                except (ValueError, RuntimeError, KeyError, OSError, zipfile.BadZipFile, ElementTree.ParseError, NotImplementedError):
                    row["unreadable"] = True
                    continue
                if name:
                    row["name"] = name
                if content and content not in row["texts"]:
                    row["texts"].append(content)
    except (OSError, zipfile.BadZipFile) as error:
        raise ValueError("Choose a readable Canvas submissions ZIP.") from error
    if not owners:
        raise ValueError("The ZIP contains no submissions.")
    rows = []
    for row in owners.values():
        text = "\n\n".join(row.pop("texts"))
        if len(text) > 100_000:
            row["unreadable"] = True
            text = ""
        rows.append({**row, "submission": text})
    if not any(row["submission"] for row in rows):
        raise ValueError("No readable written submissions were found. Use a Canvas ZIP with HTML, TXT or DOCX files.")
    return rows


def initialize():
    with _connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS ponder_batches (
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, created_at REAL NOT NULL,
                week INTEGER NOT NULL, assignment TEXT NOT NULL, rubric TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ponder_rows (
                batch_id TEXT NOT NULL, position INTEGER NOT NULL, name TEXT NOT NULL,
                student_id TEXT, submission TEXT, state TEXT NOT NULL, warning TEXT NOT NULL,
                result_id TEXT, result TEXT, error TEXT NOT NULL DEFAULT '',
                PRIMARY KEY (batch_id, position)
            );
        """)
        db.execute("UPDATE ponder_rows SET state='queued' WHERE state='processing'")


def enqueue(owner, assignment, rubric, rows, roster):
    batch_id = uuid.uuid4().hex
    by_canvas_id = {entry["identifier"].casefold(): entry for entry in roster}
    with _connect() as db:
        db.execute("INSERT INTO ponder_batches VALUES (?,?,?,?,?,?)", (
            batch_id, owner, time.time(), assignment["week"], json.dumps(assignment), json.dumps(rubric),
        ))
        for pos, row in enumerate(rows, 1):
            student = by_canvas_id.get(f"canvas {row['canvas_id']}", {})
            submission = row["submission"]
            warning = "Review the original in Canvas. Some files could not be read." if row["unreadable"] and submission else ""
            error = "" if submission else "This row has no readable text. Open the original submission in Canvas."
            db.execute("""INSERT INTO ponder_rows
                          (batch_id, position, name, student_id, submission, state, warning, error)
                          VALUES (?,?,?,?,?,?,?,?)""",
                       (batch_id, pos, student.get("name", row["name"]), student.get("id"), submission,
                        "queued" if submission else "error", warning, error))
    WAKE.set()
    return batch_id


def batches(owner):
    with _connect() as db:
        return [{"id": b["id"], "week": b["week"], "title": json.loads(b["assignment"])["title"]}
                for b in db.execute("SELECT * FROM ponder_batches WHERE owner=? ORDER BY created_at DESC", (owner,))]


def batch(owner, batch_id):
    with _connect() as db:
        info = db.execute("SELECT * FROM ponder_batches WHERE id=? AND owner=?", (batch_id, owner)).fetchone()
        if info is None:
            return None
        rows = db.execute("""SELECT r.position,r.name,r.state,r.warning,r.error,g.final_total,
                                    r.result,r.submission IS NOT NULL AND length(r.submission)>0 AS can_retry
                             FROM ponder_rows r LEFT JOIN grades g ON g.id=r.result_id
                             WHERE r.batch_id=? ORDER BY r.position""", (batch_id,)).fetchall()
        output = []
        for row in rows:
            record = dict(row)
            result = record.pop("result")
            record["proposed"] = json.loads(result)["recommended_total"] if result else None
            output.append(record)
        return {"id": batch_id, "week": info["week"], "title": json.loads(info["assignment"])["title"], "rows": output}


def draft(owner, batch_id, position):
    with _connect() as db:
        row = db.execute("""SELECT r.name,r.student_id,r.submission,r.result,g.final_total,
                                   g.final_scores,g.teacher_note,g.feedback
                            FROM ponder_rows r JOIN ponder_batches b ON b.id=r.batch_id
                            LEFT JOIN grades g ON g.id=r.result_id
                            WHERE b.owner=? AND b.id=? AND r.position=?""", (owner, batch_id, position)).fetchone()
        if row is None or not row["result"]:
            return None
        return {"name": row["name"], "student_id": row["student_id"], "submission": row["submission"] or "",
                "result": json.loads(row["result"]), "final_total": row["final_total"],
                "final_scores": json.loads(row["final_scores"]) if row["final_scores"] else None,
                "note": row["teacher_note"], "feedback": row["feedback"]}


def retry(owner, batch_id, position):
    with _connect() as db:
        cursor = db.execute("""UPDATE ponder_rows SET state='queued',error=''
                               WHERE batch_id=? AND position=? AND state='error' AND length(submission)>0
                               AND EXISTS (SELECT 1 FROM ponder_batches WHERE id=? AND owner=?)""",
                            (batch_id, position, batch_id, owner))
    if cursor.rowcount:
        WAKE.set()
    return bool(cursor.rowcount)


def rubric_for_record(owner, record_id):
    with _connect() as db:
        row = db.execute("""SELECT b.rubric FROM ponder_rows r JOIN ponder_batches b ON b.id=r.batch_id
                            WHERE b.owner=? AND r.result_id=?""", (owner, record_id)).fetchone()
        return json.loads(row["rubric"]) if row else None


def next_row():
    with _connect() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("""SELECT r.*,b.owner,b.week,b.assignment,b.rubric
                            FROM ponder_rows r JOIN ponder_batches b ON b.id=r.batch_id WHERE r.state='queued'
                            ORDER BY b.created_at,r.position LIMIT 1""").fetchone()
        if row:
            db.execute("UPDATE ponder_rows SET state='processing' WHERE batch_id=? AND position=?",
                       (row["batch_id"], row["position"]))
        return row


def run(grade):
    while True:
        WAKE.clear()
        try:
            row = next_row()
            if row is None:
                WAKE.wait(10)
                continue
            key = (row["batch_id"], row["position"])
            assignment, rubric = json.loads(row["assignment"]), json.loads(row["rubric"])
            try:
                result = grade(row["submission"], assignment, rubric, row["owner"])
                with _connect() as db:
                    record_id = insert_recommendation(db, row["week"], assignment["title"], result, row["owner"])
                    body = json.dumps({**result, "record_id": record_id, "rubric": rubric})
                    db.execute("UPDATE ponder_rows SET state='ready',result_id=?,result=? WHERE batch_id=? AND position=?",
                               (record_id, body, *key))
            except Exception:
                with _connect() as db:
                    db.execute("UPDATE ponder_rows SET state='error',error=? WHERE batch_id=? AND position=?",
                               ("The local grading model could not finish this draft. Retry the submission.", *key))
        except Exception:
            logging.error("The Ponder batch worker could not read or update the queue.")
            WAKE.wait(10)
