"""Parse Canvas gradebook exports and identify evidence for instructor check-ins."""

import csv
import hashlib
import io
import json
import re

MAX_BYTES = 4 * 1024 ** 2
BELOW = 70
ASSIGNMENT = re.compile(r"(.+?)\s+\((\d+)\)$")
SCORE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")


def numeric(text):
    if not SCORE.fullmatch(text.strip()):
        return None
    value = float(text)
    return value if abs(value) <= 1_000_000 else None


def category(title):
    match = re.match(r"^(?:\d+\.\d+\s+)?(Ponder|Prove)\s*:", title, re.I)
    return match[1].lower() if match else "other"


def parse(raw):
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("Choose a Canvas gradebook CSV up to 4 MB.")
    encoding = "utf-16" if raw.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
    try:
        records = csv.reader(io.StringIO(raw.decode(encoding), newline=""), strict=True)
        return read_records(records)
    except (UnicodeError, csv.Error) as error:
        raise ValueError("Choose a readable CSV exported from Canvas Gradebook.") from error


def read_records(records):
    labels = [label.strip() for label in next(records, [])]
    fields = {label.casefold(): index for index, label in enumerate(labels)}
    if not 4 <= len(labels) <= 500 or not {"student", "id", "section"}.issubset(fields):
        raise ValueError("Export the gradebook from Canvas with its Student, ID, and Section columns.")
    student_index, id_index, section_index = (fields[key] for key in ("student", "id", "section"))
    points = next(records, [])
    if len(points) != len(labels) or points[student_index].strip().casefold() != "points possible":
        raise ValueError("The CSV needs the Canvas Points Possible row.")

    assignments = {}
    assignment_columns = {}
    for index, label in enumerate(labels):
        match = ASSIGNMENT.fullmatch(label)
        if not match:
            continue
        title, assignment_id = match.groups()
        if assignment_id in assignments:
            raise ValueError("The CSV contains the same Canvas assignment ID more than once.")
        maximum = numeric(points[index])
        if maximum is not None and maximum < 0 or len(title) > 350:
            raise ValueError("The CSV contains an invalid assignment title or point value.")
        assignments[assignment_id] = {
            "title": title.strip(), "category": category(title.strip()), "possible": maximum,
        }
        assignment_columns[assignment_id] = index
    if not assignments:
        raise ValueError("The CSV has no Canvas assignment columns. Export the entire gradebook.")

    people = {}
    for line, row in enumerate(records, 3):
        if not any(row):
            continue
        if len(row) != len(labels) or len(people) >= 2000:
            raise ValueError("The CSV contains inconsistent rows or more than 2,000 students.")
        name = " ".join(row[student_index].split())
        canvas_id = row[id_index].strip()
        section = row[section_index].strip()
        if not re.fullmatch(r"[0-9]{1,20}", canvas_id) or not (1 <= len(name) <= 120 and 1 <= len(section) <= 250):
            raise ValueError(f"Row {line} needs a student name, Canvas ID, and section.")
        if canvas_id in people:
            raise ValueError(f"Row {line} repeats a Canvas student ID. Export each section separately.")
        scores = {}
        for assignment_id, index in assignment_columns.items():
            cell = row[index].strip()
            if not cell:
                continue
            if (value := numeric(cell)) is not None:
                scores[assignment_id] = value
            else:
                scores[assignment_id] = {
                    "ex": "excused", "excused": "excused", "missing": "missing",
                }.get(cell.casefold(), "unknown")
        current = numeric(row[fields["current score"]].strip().removesuffix("%")) if "current score" in fields else None
        people[canvas_id] = {"name": name, "section": section, "current": current, "scores": scores}
    if not people:
        raise ValueError("The CSV contains no student rows.")
    return {"assignments": assignments, "people": people}


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def signals(person, assignments, prior):
    current = person["current"]
    earlier = prior.get("current")
    change = round(current - earlier, 2) if current is not None and earlier is not None else None
    missed = []
    low = []
    for assignment_id, score in person["scores"].items():
        item = assignments[assignment_id]
        if score == "missing" or (score == 0 and (item["possible"] or 0) > 0):
            missed.append(assignment_id)
        elif isinstance(score, (int, float)) and (item["possible"] or 0) > 0 and score / item["possible"] * 100 < BELOW:
            low.append((score / item["possible"], assignment_id))
    low.sort()
    major = [key for _, key in low if assignments[key]["category"] != "other"]
    return {
        "current": current, "change": change, "below_current": current is not None and current < BELOW,
        "declined": change is not None and change <= -5,
        "missing_or_zero": missed, "low": [key for _, key in low], "low_core": major,
    }
