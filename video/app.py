"""Run the instructor's local review workspace."""

import argparse
import asyncio
import base64
import binascii
import hashlib
import json
import logging
import os
import re
import uuid
from pathlib import Path
from urllib.parse import unquote, urlsplit

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, web

import grader
import gradebook
import recording_link
import video_scoring
import weekly_batches

ROOT = grader.ROOT
STATIC = ROOT / "static"
DEMO = ROOT / "demo"
MAX_BYTES = 1024 ** 3
CANVAS_IMAGE_BYTES = 10 * 1024 ** 2
DRIVE_REASON = "Google Drive links are not accepted for recording submissions."
MEDIA_ARTIFACT = re.compile(r"upload|video\.mp4|audio\.wav|speech\.srt|frame-\d{4}\.jpg")
SESSION_COOKIE = "ensign_session"
SESSION_ENDPOINT = "http://127.0.0.1:8082/api/session"


class Workspace:
    def __init__(self, data, worker, hosted=False, email=None):
        self.data = data.resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        self.jobs = {}
        self.batches = {}
        self.tasks = {}
        self.worker = worker
        self.hosted = hosted
        self.email = email
        self.notify = email is not None
        self.email_tasks = {}
        sample = json.loads((DEMO / "review.json").read_text(encoding="utf-8"))
        sample["rubric"] = grader.recording_rubric(
            None, "Sample web-service demonstration",
            "Show a successful request to the sample lab web service and explain the result.",
        )
        for path in self.data.glob("*/review.json"):
            job = json.loads(path.read_text(encoding="utf-8"))
            if job["id"] != path.parent.name:
                continue
            job.setdefault("rubric", grader.LEGACY_RUBRIC)
            job["rubric"] = {**job["rubric"], "assignment_revision": grader.assignment_revision(job["rubric"])}
            self.jobs[job["id"]] = job
            if job.get("final_grade"):
                self.remove_recording(job)
            if job["status"] in {"queued", "processing"} and not (job.get("batch_id") or job.get("regrade_pending")):
                self.update(job, status="error", message="Processing was interrupted. Upload the recording again.")
        self.jobs.setdefault("demo", sample)
        for path in (self.data / "batches").glob("*.json"):
            batch = weekly_batches.read(path)
            if batch["id"] == path.stem:
                self.batches[batch["id"]] = batch

    def queue(self, job, link):
        task = asyncio.create_task(self.process(job, link))
        self.tasks[job["id"]] = task
        task.add_done_callback(lambda _: self.tasks.pop(job["id"], None))

    def prepare_row(self, batch, row, reset=False):
        job_id = row["job_id"]
        folder = self.data / job_id
        if reset:
            for path in (*folder.glob("frame-*.jpg"), *(folder / name for name in (
                "upload", "video.mp4", "audio.wav", "speech.srt",
            ))):
                path.unlink(missing_ok=True)
        problem = row.get("problem")
        policy = row.get("policy")
        screenshot = row.get("screenshot")
        link = None if problem or policy or screenshot is not None else recording_link.parse_link(
            row.get("url") or f"https://www.youtube.com/watch?v={row.get('video', '')}"
        )
        filename = "Canvas submission" if link is None else (
            "YouTube recording" if recording_link.is_youtube(link)
            else "Loom recording" if recording_link.is_loom(link)
            else recording_link.link_filename(link)
        )
        job = {
            "id": job_id, "batch_id": batch["id"], "name": row["name"],
            "filename": filename, "rubric": batch["rubric"],
            "status": "error" if problem else "queued", "progress": 0, "duration": 0,
            "message": problem or "Waiting for the local worker",
            "evidence": [], "proposals": [], "overrides": {},
        }
        if screenshot is not None:
            job.update(filename="Canvas screenshots", screenshot=screenshot)
        if policy:
            self.reject_drive(job)
        if "canvas_row" in row:
            job["canvas_row"] = row["canvas_row"]
        if "student_id" in row:
            job["student_id"] = row["student_id"]
        self.save(job)
        self.jobs[job_id] = job
        if link is not None or screenshot is not None:
            self.queue(job, link)

    @staticmethod
    def reject_drive(job):
        job.update(
            filename="Google Drive submission", status="ready", progress=100, message=DRIVE_REASON,
            policy_reason=DRIVE_REASON,
            proposals=[{"id": item["id"], "points": 0, "status": "not_demonstrated",
                        "reason": DRIVE_REASON, "evidence_ids": []}
                       for item in job["rubric"]["criteria"]],
        )

    def resume_batches(self):
        for batch in self.batches.values():
            for row in batch["rows"]:
                job = self.jobs.get(row["job_id"])
                if job and job.get("final_grade"):
                    continue
                if job and job.get("regrade_pending"):
                    self.queue(job, None)
                elif not job or job["status"] in {"queued", "processing"}:
                    self.prepare_row(batch, row, reset=bool(job))
            self.queue_completion_email(batch)
        for job in self.jobs.values():
            if not job.get("batch_id") and job.get("regrade_pending") and not job.get("final_grade"):
                self.queue(job, None)

    def save(self, job):
        folder = self.data / job["id"]
        folder.mkdir(exist_ok=True)
        draft = folder / "review.tmp"
        draft.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        draft.replace(folder / "review.json")

    def update(self, job, **changes):
        next_job = {**job, **changes}
        self.save(next_job)
        job.update(changes)
        if changes.get("status") in {"ready", "error"}:
            self.queue_completion_email(self.batches.get(job.get("batch_id")))

    def queue_completion_email(self, batch):
        if not self.email or not batch or not batch.get("notify"):
            return
        batch_id = batch["id"]
        if batch_id in self.email_tasks:
            return
        counts = weekly_batches.summarize(batch, self.jobs.get)
        if counts["ready"] + counts["failed"] != counts["total"]:
            return
        task = asyncio.create_task(self.send_completion_email(batch_id, batch["week"], counts))
        self.email_tasks[batch_id] = task
        task.add_done_callback(lambda _: self.email_tasks.pop(batch_id, None))

    async def send_completion_email(self, batch_id, week, counts):
        try:
            await asyncio.to_thread(weekly_batches.send_completion, self.data, batch_id, week, counts, *self.email)
        except (OSError, ValueError) as error:
            logging.getLogger(__name__).error("Completion email failed for batch %s (%s)", batch_id, type(error).__name__)

    def remove_recording(self, job):
        if job.get("screenshot") or job["id"] == "demo":
            return True
        try:
            for asset in (self.data / job["id"]).iterdir():
                if MEDIA_ARTIFACT.fullmatch(asset.name):
                    asset.unlink(missing_ok=True)
        except OSError:
            return False
        return True

    def students(self):
        path = self.data / "students.json"
        return weekly_batches.read(path) if path.is_file() else {}

    def student_details(self, job):
        student_id = job.get("final_grade", {}).get("student_id") or job.get("student_id")
        student = self.students().get(student_id)
        return {"student_id": student_id, "student_name": student["name"] if student else ""}

    def import_canvas_students(self, entries, rows):
        if entries is None:
            return
        if not isinstance(entries, list) or len(entries) != len(rows):
            raise web.HTTPBadRequest(text="The Canvas roster does not match the batch.")
        students = self.students()
        by_identifier = {item["identifier"].casefold(): item for item in students.values()}
        for entry, row in zip(entries, rows):
            if entry is None:
                continue
            if (not isinstance(entry, dict) or not isinstance(entry.get("id"), str)
                    or not re.fullmatch(r"\d{1,20}", entry["id"])
                    or not isinstance(entry.get("name"), str) or not 1 <= len(entry["name"]) <= 120):
                raise web.HTTPBadRequest(text="The Canvas roster contains an invalid name or ID.")
            identifier = f"Canvas {entry['id']}"
            student = by_identifier.get(identifier.casefold())
            if student is None:
                student = {"id": uuid.uuid4().hex, "name": entry["name"], "identifier": identifier}
                students[student["id"]] = by_identifier[identifier.casefold()] = student
            row["student_id"] = student["id"]
        weekly_batches.write(self.data / "students.json", students)

    async def list_students(self, request):
        return web.json_response({"students": sorted(
            self.students().values(), key=lambda item: (item["name"].casefold(), item["id"]),
        )})

    async def create_student(self, request):
        body = await small_object(request)
        name = body.get("name")
        identifier = body.get("identifier", "")
        if not isinstance(name, str) or not isinstance(identifier, str):
            raise web.HTTPBadRequest(text="Enter a student name.")
        name = " ".join(name.split())
        identifier = identifier.strip()
        if not 1 <= len(name) <= 120 or len(identifier) > 80:
            raise web.HTTPBadRequest(text="Enter a student name up to 120 characters and an ID up to 80 characters.")
        students = self.students()
        if any((not identifier and item["name"].casefold() == name.casefold())
               or (identifier and item["identifier"].casefold() == identifier.casefold())
               for item in students.values()):
            raise web.HTTPConflict(text="Select the existing student, or enter a distinct ID for a student with the same name.")
        student = {"id": uuid.uuid4().hex, "name": name, "identifier": identifier}
        students[student["id"]] = student
        weekly_batches.write(self.data / "students.json", students)
        return web.json_response(student, status=201)

    async def student_exists(self, request):
        if request.match_info["student"] not in self.students():
            raise web.HTTPNotFound(text="Select a student from your roster.")
        return web.json_response({"exists": True})

    @property
    def gradebooks(self):
        return self.data / "gradebooks"

    async def list_gradebooks(self, request):
        imports = [weekly_batches.read(path) for path in self.gradebooks.glob("*.json")]
        metadata = [{key: book[key] for key in ("id", "term", "sections", "imported_at")} for book in imports]
        return web.json_response({"gradebooks": sorted(metadata, key=lambda item: item["imported_at"], reverse=True)})

    async def upload_gradebook(self, request):
        term = " ".join(unquote(request.headers.get("X-Ensign-Term", "")).split())
        if not 1 <= len(term) <= 80 or not term.isprintable():
            raise web.HTTPBadRequest(text="Enter a semester such as Fall 2026 Block 2.")
        raw = bytearray()
        async for chunk in request.content.iter_chunked(32768):
            if len(raw) + len(chunk) > gradebook.MAX_BYTES:
                raise web.HTTPBadRequest(text="Choose a Canvas gradebook CSV up to 4 MB.")
            raw.extend(chunk)
        try:
            report = await asyncio.to_thread(gradebook.parse, raw)
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        result = self.save_gradebook(term, report)
        return web.json_response(result, status=200 if result["unchanged"] else 201)

    def save_gradebook(self, term, report):
        people = report["people"]
        sections = sorted({person["section"] for person in people.values()})
        book_id = gradebook.fingerprint([term.casefold(), [section.casefold() for section in sections]])[:32]
        path = self.gradebooks / f"{book_id}.json"
        existing = weekly_batches.read(path) if path.is_file() else None
        digest = gradebook.fingerprint(report)
        if existing and existing["digest"] == digest:
            return {"id": book_id, "students": len(people), "unchanged": True}
        refs = [{} for _ in people]
        self.import_canvas_students([{"id": student_id, "name": person["name"]}
                                     for student_id, person in people.items()], refs)
        current = {ref["student_id"]: dict(person) for ref, person in zip(refs, people.values(), strict=True)}
        previous = existing["people"] if existing else {}
        for student_id, person in current.items():
            person["signals"] = gradebook.signals(person, report["assignments"], previous.get(student_id, {}))
        record = {
            "id": book_id, "term": existing["term"] if existing else term, "sections": sections,
            "imported_at": weekly_batches.now().isoformat(), "digest": digest, "people": current,
            "assignments": report["assignments"], "threshold": gradebook.BELOW,
        }
        weekly_batches.write(path, record)
        return {"id": book_id, "students": len(people), "unchanged": False}

    async def gradebook_detail(self, request):
        book_id = request.match_info["book"]
        if not weekly_batches.IDENTIFIER.fullmatch(book_id):
            raise web.HTTPNotFound()
        path = self.gradebooks / f"{book_id}.json"
        if not path.is_file():
            raise web.HTTPNotFound()
        record = weekly_batches.read(path)
        return web.json_response({key: value for key, value in record.items() if key != "digest"})

    async def prove_grades(self, request):
        grades = []
        for job in reversed(self.jobs.values()):
            if grade := job.get("final_grade"):
                rubric = job["rubric"]
                grades.append({**grade, "id": job["id"], "type": "prove", "batch_id": job.get("batch_id"),
                               "week": rubric.get("week"), "assignment": rubric["assignment"]})
        return web.json_response({"grades": grades})

    async def process(self, job, link):
        async with self.worker:
            try:
                if job.get("regrade_pending"):
                    await self.score(job)
                elif "screenshot" in job:
                    self.update(job, status="processing", progress=25, message="Reading screenshot evidence")
                    evidence = await asyncio.to_thread(
                        grader.screenshot_evidence, self.data / job["id"], job["screenshot"],
                    )
                    self.update(job, evidence=evidence)
                    await self.score(job)
                else:
                    await self.process_next(job, link)
            except Exception:
                self.update(job, status="error", regrade_pending=False, message="Processing failed. Retry the submission.")

    async def process_next(self, job, link):
        folder = self.data / job["id"]
        source = folder / "upload"
        if link is not None:
            self.update(job, status="processing", progress=5, message="Downloading the linked recording")
            try:
                await recording_link.download(link, source, MAX_BYTES)
            except recording_link.LinkError as error:
                source.unlink(missing_ok=True)
                self.update(job, status="error", message=str(error))
                return
        self.update(job, status="processing", progress=10, message="Preparing the recording")
        try:
            duration, has_audio = await asyncio.to_thread(grader.transcode, folder)
        except Exception as error:
            if link is not None:
                source.unlink(missing_ok=True)
            self.update(job, status="error", message=f"Could not open the recording. {error}")
            return
        self.update(job, duration=duration)
        evidence = []
        speech = []

        self.update(job, progress=30, message="Transcribing the narration")
        try:
            speech = await asyncio.to_thread(grader.transcribe, folder, has_audio, duration)
            evidence.extend(speech)
        except Exception:
            pass

        self.update(job, progress=55, message="Reading the screen frames")
        try:
            evidence.extend(await asyncio.to_thread(grader.frames, folder, speech, duration))
        except Exception:
            pass

        self.update(job, evidence=sorted(evidence, key=lambda item: item["start"]))
        await self.score(job)
        source.unlink(missing_ok=True)

    async def score(self, job):
        rubric = job["rubric"]
        stages = []
        self.update(job, status="processing", progress=80, message="Evaluating the rubric")
        if rubric.get("version") != grader.RUBRIC["version"]:
            proposals = [grader.pending(item, "This historical assignment needs its current requirements.")
                         for item in rubric["criteria"]]
        else:
            try:
                proposals = await asyncio.to_thread(
                    video_scoring.grade, self.data / job["id"], rubric, job["evidence"], job.get("screenshot"), stages,
                )
            except Exception as error:
                proposals = [grader.pending(item, f"Local scoring failed ({type(error).__name__}). "
                                            f"Review the saved evidence or check Ollama ({grader.SCORER}).")
                             for item in rubric["criteria"]]
        evidence_times = {item["id"]: item["start"] for item in job["evidence"] if "start" in item}
        stages.append({"stage": "proposed", "proposals": proposals})
        for stage in stages:
            refs = {ref for item in stage["proposals"] for ref in item["evidence_ids"]}
            stage["timestamps"] = {ref: evidence_times[ref] for ref in refs if ref in evidence_times}
        run = {"assignment": grader.assignment_revision(rubric), "completed_at": weekly_batches.now().isoformat(),
               "stages": stages, "requirements": rubric.get("tasks", ""), "title": rubric["assignment"],
               "version_label": rubric.get("version_label", "")}
        self.update(job, status="ready", progress=100, message="", proposals=proposals, regrade_pending=False,
                    scoring_runs=[*job.get("scoring_runs", []), run])

    def assignment_for(self, week):
        if str(week) in grader.ASSIGNMENTS:
            return grader.recording_rubric(week)
        saved = [batch for batch in self.batches.values()
                 if batch["week"] == week and batch["rubric"].get("tasks")]
        if saved:
            return max(saved, key=lambda batch: batch["created_at"])["rubric"]
        return grader.recording_rubric(week)

    def choose_rubric(self, week, assignment, tasks, version_label=""):
        if (type(week) is not int or not 1 <= week <= 99 or not isinstance(assignment, str)
                or not isinstance(tasks, str) or not isinstance(version_label, str)
                or len(assignment) > 120 or len(tasks) > 16000 or len(version_label) > 80):
            raise web.HTTPBadRequest(text="Enter a valid week number and assignment requirements.")
        default = self.assignment_for(week)
        rubric = grader.recording_rubric(week, assignment.strip() or default["assignment"],
                                         tasks.strip() or default["tasks"], version_label.strip())
        if not rubric["tasks"]:
            raise web.HTTPBadRequest(text=f"Enter the required tasks for Week {week} so the grader can assess completion.")
        return rubric

    def assignment_versions(self, week):
        versions = {}
        default = self.assignment_for(week)
        rubrics = [default, *(job["rubric"] for job in reversed(self.jobs.values())),
                   *(batch["rubric"] for batch in reversed(self.batches.values()))]
        for rubric in rubrics:
            if rubric.get("week") != week or not rubric.get("tasks"):
                continue
            entry = {"assignment": rubric["assignment"], "tasks": rubric["tasks"],
                     "version_label": rubric.get("version_label", ""), **grader.assignment_revision(rubric)}
            versions.setdefault(entry["id"], entry)
        for job in reversed(self.jobs.values()):
            if job["rubric"].get("week") != week:
                continue
            for run in reversed(job.get("scoring_runs", [])):
                if run["requirements"]:
                    entry = {**run["assignment"], "assignment": run["title"], "tasks": run["requirements"],
                             "version_label": run.get("version_label", "")}
                    versions.setdefault(entry["id"], entry)
        return list(versions.values())

    async def assignment(self, request):
        try:
            week = int(request.match_info["week"])
        except ValueError as error:
            raise web.HTTPBadRequest(text="Enter a valid week number.") from error
        if not 1 <= week <= 99:
            raise web.HTTPBadRequest(text="Enter a valid week number.")
        rule = self.assignment_for(week)
        return web.json_response({**{key: rule[key] for key in ("week", "assignment", "tasks")},
                                  "submission_type": rule.get("submission_type", "recording"),
                                  "versions": self.assignment_versions(week)})

    async def change_assignment_version(self, request):
        job = self.get(request)
        body = await small_object(request)
        if (job["status"] != "ready" or job.get("final_grade") or job.get("policy_reason")
                or job["id"] in self.tasks or job["id"] == "demo" or not job["evidence"]):
            raise web.HTTPConflict(text="Only a ready draft with saved evidence can switch assignment versions.")
        week = job["rubric"].get("week")
        if type(week) is not int:
            raise web.HTTPBadRequest(text="This review needs a course week.")
        if not isinstance(body.get("tasks"), str) or not body["tasks"].strip():
            raise web.HTTPBadRequest(text="Enter the requirements for this assignment version.")
        rubric = self.choose_rubric(week, body.get("assignment", ""), body["tasks"], body.get("version_label", ""))
        prior = job["rubric"]
        if grader.assignment_revision(prior)["id"] == rubric["assignment_revision"]["id"] and (
            prior.get("completion_guidance") == rubric.get("completion_guidance")
        ):
            raise web.HTTPConflict(text="This draft already uses that assignment version.")
        if not job.get("scoring_runs") and job["proposals"]:
            times = {item["id"]: item["start"] for item in job["evidence"] if "start" in item}
            archived = [{"assignment": grader.assignment_revision(prior), "requirements": prior["tasks"],
                         "title": prior["assignment"], "version_label": prior.get("version_label", ""), "stages": [{
                             "stage": "saved", "proposals": job["proposals"], "timestamps": times,
                         }]}]
        else:
            archived = job.get("scoring_runs", [])
        self.update(job, rubric=rubric, status="queued", progress=0, message="Queued for the new assignment version",
                    regrade_pending=True, scoring_runs=archived)
        self.queue(job, None)
        return web.json_response({**job, **self.student_details(job)}, status=202)

    def get(self, request):
        job = self.jobs.get(request.match_info["job"])
        if not job:
            raise web.HTTPNotFound(text="Recording not found.")
        return job

    async def list_jobs(self, request):
        keys = ("id", "name", "filename", "status", "duration")
        return web.json_response({
            "rubric": grader.RUBRIC, "setup_issue": grader.setup_issue(), "hosted": self.hosted,
            "jobs": [{**{key: job[key] for key in keys}, "batch_id": job.get("batch_id"),
                      "finalized": bool(job.get("final_grade"))}
                     for job in reversed(self.jobs.values())],
        })

    async def detail(self, request):
        job = self.get(request)
        return web.json_response({**job, **self.student_details(job),
                                  "quick_finalize_version": self.quick_finalize_version(job)
                                  if job.get("batch_id") and self.quick_total(job) is not None else None})

    async def final_feedback(self, request):
        grade = self.get(request).get("final_grade")
        if not grade or not grade.get("feedback", "").strip():
            raise web.HTTPNotFound(text="There is no saved feedback for this grade.")
        return web.json_response({"feedback": grade["feedback"]})

    async def upload(self, request):
        values = {}
        filename = ""
        link = None
        job_id = uuid.uuid4().hex
        folder = self.data / job_id
        folder.mkdir()
        source = folder / "upload"
        try:
            fields = await request.multipart()
            async for field in fields:
                if field.name == "recording" and field.filename and not filename:
                    filename = field.filename.replace("\\", "/").split("/")[-1][:240]
                    if Path(filename).suffix.lower() not in recording_link.VIDEO_EXTENSIONS:
                        raise web.HTTPBadRequest(text="Choose an MP4, MOV, WebM, or MKV recording.")
                    count = 0
                    with source.open("xb") as output:
                        while chunk := await field.read_chunk():
                            count += len(chunk)
                            if count > MAX_BYTES:
                                raise web.HTTPRequestEntityTooLarge(max_size=MAX_BYTES, actual_size=count)
                            output.write(chunk)
                elif field.name in {"name", "target", "video_url", "week", "assignment", "tasks", "version_label"} and field.name not in values and not field.filename:
                    limit = {"video_url": 8192, "tasks": 64000}.get(field.name, 480)
                    raw = bytearray()
                    while chunk := await field.read_chunk(size=8192):
                        raw.extend(chunk)
                        if len(raw) > limit:
                            raise web.HTTPBadRequest(text="A recording or assignment field is too long.")
                    value = raw.decode("utf-8", errors="replace").strip()
                    values[field.name] = value
                else:
                    raise web.HTTPBadRequest(text="Unexpected upload field.")
            if values.get("video_url"):
                if filename:
                    raise web.HTTPBadRequest(text="Use either a recording link or a file.")
                try:
                    link = recording_link.parse_link(recording_link.normalized_recording_url(values["video_url"]))
                    if not recording_link.is_google_drive(link):
                        recording_link.check_video_host(link)
                except recording_link.LinkError as error:
                    raise web.HTTPBadRequest(text=str(error)) from error
                filename = recording_link.link_filename(link)
            elif not source.is_file() or not source.stat().st_size:
                raise web.HTTPBadRequest(text="Paste a video link or choose a file.")
            week = int(values.get("week", grader.RUBRIC["week"]))
            rubric = self.choose_rubric(week, values.get("assignment", ""), values.get("tasks", ""), values.get("version_label", ""))
            if rubric["submission_type"] == "screenshots":
                raise web.HTTPBadRequest(text="For Week 1, import screenshot submissions using Canvas ZIP.")
            job = {
                "id": job_id, "name": values.get("name", "")[:120] or Path(filename).stem, "filename": filename,
                "rubric": rubric, "status": "queued", "progress": 0, "duration": 0,
                "message": "Waiting for the local worker", "evidence": [], "proposals": [], "overrides": {},
            }
            if link is not None and recording_link.is_google_drive(link):
                self.reject_drive(job)
            elif issue := grader.setup_issue():
                raise web.HTTPServiceUnavailable(text=issue)
            self.save(job)
        except (ValueError, AssertionError) as error:
            raise web.HTTPBadRequest(text="The recording upload was incomplete or invalid.") from error
        finally:
            if not (folder / "review.json").exists():
                source.unlink(missing_ok=True)
                (folder / "review.tmp").unlink(missing_ok=True)
                folder.rmdir()
        self.jobs[job_id] = job
        if not job.get("policy_reason"):
            self.queue(job, link)
        return web.json_response(job, status=202)

    def batch_summary(self, batch):
        counts = weekly_batches.summarize(batch, self.jobs.get)
        grades = [self.jobs.get(row["job_id"], {}).get("final_grade") for row in batch["rows"]]
        counts["finalized"] = sum(bool(grade) for grade in grades)
        counts["canvas_submitted"] = sum(bool(grade and grade.get("canvas_submitted_at")) for grade in grades)
        receipt = self.data / "notices" / f"{batch['id']}.json"
        return {
            "id": batch["id"], "week": batch["week"], "created_at": batch["created_at"],
            "assignment": batch["rubric"]["assignment"], **counts,
            "notify": batch["notify"],
            "email_sent": receipt.is_file() and bool(weekly_batches.read(receipt).get("sent_at")),
            "canvas_import": batch.get("source") == "canvas",
        }

    def get_batch(self, request):
        batch = self.batches.get(request.match_info["batch"])
        if batch is None:
            raise web.HTTPNotFound(text="Weekly batch not found.")
        return batch

    async def list_batches(self, request):
        batches = sorted(self.batches.values(), key=lambda item: item["created_at"], reverse=True)
        return web.json_response({"batches": [self.batch_summary(batch) for batch in batches],
                                  "notify": self.notify, "rubric": grader.RUBRIC,
                                  "max_rows": weekly_batches.MAX_ROWS})

    async def start_batch(self, request):
        body = bytearray()
        async for chunk in request.content.iter_chunked(8192):
            body.extend(chunk)
            if len(body) > 256 * 1024:
                raise web.HTTPBadRequest(text="The pasted batch is too large.")
        try:
            data = json.loads(body)
            batch_id, week, submitted_rows = data["id"], data["week"], data["rows"]
            if (not isinstance(batch_id, str) or not weekly_batches.IDENTIFIER.fullmatch(batch_id)
                    or type(week) is not int or not 1 <= week <= 99 or not isinstance(submitted_rows, (str, list))):
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text="Enter a week number and student recordings.") from error

        def get_video(address):
            url = recording_link.parse_link(recording_link.normalized_recording_url(address))
            if recording_link.is_google_drive(url):
                return {"policy": "google_drive"}
            if not recording_link.is_youtube(url):
                raise ValueError
            recording_link.check_video_host(url)
            return {"video": recording_link.youtube_video_id(url)}
        existing = self.batches.get(batch_id)
        limit = max(weekly_batches.MAX_ROWS, len(existing["rows"])) if existing else weekly_batches.MAX_ROWS
        try:
            rows = weekly_batches.parse_rows(submitted_rows, get_video, limit)
        except ValueError as error:
            raise web.HTTPBadRequest(text=str(error)) from error
        if self.assignment_for(week).get("submission_type") == "screenshots":
            raise web.HTTPBadRequest(text="For Week 1, import screenshot submissions using Canvas ZIP.")
        if any("video" in row for row in rows) and (issue := grader.setup_issue()):
            raise web.HTTPServiceUnavailable(text=issue)
        return self.create_batch(batch_id, week, rows, data.get("assignment", ""), data.get("tasks", ""),
                                 version_label=data.get("version_label", ""))

    async def start_canvas_batch(self, request):
        body = bytearray()
        async for chunk in request.content.iter_chunked(32768):
            body.extend(chunk)
            if len(body) > 16 * 1024 ** 2:
                raise web.HTTPBadRequest(text="The Canvas import is too large.")
        try:
            data = json.loads(body)
            batch_id, week, entries = data["id"], data["week"], data["rows"]
            if (not isinstance(batch_id, str) or not weekly_batches.IDENTIFIER.fullmatch(batch_id)
                    or type(week) is not int or not 1 <= week <= 99
                    or not isinstance(entries, list) or not 1 <= len(entries) <= 100):
                raise ValueError
        except (KeyError, TypeError, ValueError) as error:
            raise web.HTTPBadRequest(text="Enter a week and choose the Canvas submissions ZIP.") from error
        messages = {"missing": "The submission page has no usable recording link.",
                    "multiple": "The submission page has multiple recording links. Add its recording separately."}
        rows = []
        image_payloads = {}
        image_total = 0
        screenshots = self.assignment_for(week).get("submission_type") == "screenshots"
        for index, entry in enumerate(entries):
            row = {"name": f"Submission {index + 1}", "canvas_row": index}
            if not isinstance(entry, dict):
                raise web.HTTPBadRequest(text="The Canvas recording list is invalid.")
            if screenshots:
                metadata, payload, size = read_screenshot_submission(entry)
                image_total += size
                if image_total > CANVAS_IMAGE_BYTES:
                    raise web.HTTPBadRequest(text="Import up to 10 MB of Canvas screenshots.")
                row["screenshot"] = metadata
                image_payloads[index] = payload
            elif entry.keys() == {"link"} and isinstance(entry["link"], str):
                try:
                    address = recording_link.normalized_recording_url(entry["link"])
                    if recording_link.is_google_drive(recording_link.parse_link(address)):
                        row["policy"] = "google_drive"
                    else:
                        row["url"] = address
                except recording_link.LinkError:
                    row["problem"] = messages["missing"]
            elif (entry.keys() == {"problem"} and isinstance(entry["problem"], str)
                  and entry["problem"] in messages):
                row["problem"] = messages[entry["problem"]]
            else:
                raise web.HTTPBadRequest(text="The Canvas recording list is invalid.")
            rows.append(row)
        if not screenshots and any("url" in row for row in rows):
            if issue := grader.setup_issue():
                raise web.HTTPServiceUnavailable(text=issue)
        self.choose_rubric(week, data.get("assignment", ""), data.get("tasks", ""), data.get("version_label", ""))
        self.import_canvas_students(data.get("roster"), rows)
        return self.create_batch(
            batch_id, week, rows, data.get("assignment", ""), data.get("tasks", ""), "canvas", image_payloads,
            version_label=data.get("version_label", ""),
        )

    def create_batch(self, batch_id, week, rows, assignment, tasks, source=None, image_payloads=None, version_label=""):
        existing = self.batches.get(batch_id)
        if existing:
            originals = [{key: value for key, value in row.items() if key != "job_id"}
                         for row in existing["rows"]]
            if week != existing["week"] or rows != originals or source != existing.get("source"):
                raise web.HTTPConflict(text="This batch already started. Open it or refresh to enter a new batch.")
            return web.json_response(self.batch_summary(existing))
        rubric = self.choose_rubric(week, assignment, tasks, version_label)
        batch = {
            "id": batch_id, "week": week, "created_at": weekly_batches.now().isoformat(),
            "rubric": rubric, "notify": self.notify,
            "rows": [{**row, "job_id": uuid.uuid4().hex} for row in rows],
        }
        if source:
            batch["source"] = source
        staged = []
        try:
            for row in batch["rows"]:
                images = (image_payloads or {}).get(row.get("canvas_row"), {})
                if images:
                    folder = self.data / row["job_id"]
                    folder.mkdir()
                    staged.append((folder, images))
                    for name, blob in images.items():
                        (folder / name).write_bytes(blob)
            weekly_batches.write(self.data / "batches" / f"{batch_id}.json", batch)
        except OSError:
            for folder, images in staged:
                for name in images:
                    (folder / name).unlink(missing_ok=True)
                folder.rmdir()
            raise
        self.batches[batch_id] = batch
        for row in batch["rows"]:
            self.prepare_row(batch, row)
        self.queue_completion_email(batch)
        return web.json_response(self.batch_summary(batch), status=202)

    async def batch_detail(self, request):
        batch = self.get_batch(request)
        rows = []
        students = self.students()
        for entry in batch["rows"]:
            job = self.jobs.get(entry["job_id"], {})
            row = {key: job.get(key) for key in ("status", "progress", "message", "duration")}
            points = [proposal["points"] for proposal in job.get("proposals", [])]
            grade = job.get("final_grade", {})
            student_id = grade.get("student_id") or job.get("student_id") or entry.get("student_id")
            quick_total = self.quick_total(job)
            rows.append({**row, "id": entry["job_id"], "name": entry["name"],
                         "student_name": students.get(student_id, {}).get("name"),
                         "canvas_row": entry.get("canvas_row"),
                         "proposed": sum(point or 0 for point in points) if points else None,
                         "needs_review": job.get("status") == "ready" and not grade and quick_total is None,
                         "quick_total": quick_total,
                         "final_total": grade.get("total"),
                         "has_feedback": bool(grade.get("feedback", "").strip()),
                         "canvas_submitted_at": grade.get("canvas_submitted_at"),
                         "can_retry": not entry.get("problem"), "policy_reason": job.get("policy_reason")})
        maximum = sum(max(map(int, item["levels"])) for item in batch["rubric"]["criteria"])
        return web.json_response({**self.batch_summary(batch), "rows": rows, "max_points": maximum})

    async def retry_row(self, request):
        batch = self.get_batch(request)
        job_id = request.match_info["job"]
        job = self.jobs.get(job_id)
        row = next((item for item in batch["rows"] if item["job_id"] == job_id), None)
        if not row or not job:
            raise web.HTTPNotFound(text="Batch recording not found.")
        if row.get("problem"):
            raise web.HTTPConflict(text=row["problem"])
        if job["status"] != "error" or job_id in self.tasks:
            raise web.HTTPConflict(text="Only failed recordings can be retried.")
        if "screenshot" not in row and (issue := grader.setup_issue()):
            raise web.HTTPServiceUnavailable(text=issue)
        self.prepare_row(batch, row, reset=True)
        return web.json_response(self.batch_summary(batch), status=202)

    async def override(self, request):
        try:
            changes = await request.json()
        except ValueError as error:
            raise web.HTTPBadRequest(text="Send a valid score.") from error
        job = self.get(request)
        if job.get("final_grade"):
            raise web.HTTPConflict(text="This grade is finalized.")
        if job["status"] != "ready":
            raise web.HTTPConflict(text="Wait for processing to finish.")
        if not isinstance(changes, dict):
            raise web.HTTPBadRequest(text="Send a valid score.")
        scores = dict(job["overrides"])
        criteria = {item["id"]: item for item in job["rubric"]["criteria"]}
        for key, score in changes.items():
            criterion = criteria.get(key)
            if not criterion or score is not None and (
                type(score) is not int or not 0 <= score <= max(map(int, criterion["levels"]))
            ):
                raise web.HTTPBadRequest(text="A score is outside the rubric range.")
            if score is None:
                scores.pop(key, None)
            else:
                scores[key] = score
        self.update(job, overrides=scores)
        return web.json_response(job)

    async def finalize(self, request):
        body = await small_object(request)
        return self.finalize_grade(self.get(request), body)

    @staticmethod
    def scored_criteria(job):
        proposals = {proposal["id"]: proposal for proposal in job["proposals"]}
        for criterion in job["rubric"]["criteria"]:
            key = criterion["id"]
            proposal = proposals.get(key, {})
            yield criterion, proposal, job["overrides"].get(key, proposal.get("points"))

    def quick_total(self, job):
        if (job.get("status") != "ready" or job.get("final_grade") or job.get("regrade_pending")
                or job["id"] in self.tasks):
            return None
        scores = []
        for criterion, _, points in self.scored_criteria(job):
            if type(points) is not int or not 0 <= points <= max(map(int, criterion["levels"])):
                return None
            scores.append(points)
        return sum(scores) if scores else None

    @staticmethod
    def quick_finalize_version(job):
        content = [job["rubric"], job["proposals"], job["overrides"], job.get("policy_reason")]
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode("utf-8")).hexdigest()

    async def quick_finalize(self, request):
        body = await small_object(request)
        job = self.get(request)
        batch = self.batches.get(job.get("batch_id"))
        if not batch:
            raise web.HTTPNotFound(text="Batch recording not found.")
        if job.get("final_grade"):
            return self.finalize_grade(job, {})
        total = self.quick_total(job)
        if total is None:
            raise web.HTTPConflict(text="Open Review to resolve any pending scores before finalizing.")
        if body.get("version") != self.quick_finalize_version(job):
            raise web.HTTPConflict(text="The grading results changed. Check the updated row and try again.")

        students = self.students()
        student_id = job.get("student_id")
        if student_id not in students:
            name = job["name"]
            row = job.get("canvas_row")
            if batch.get("source") == "canvas" and type(row) is int and name == f"Submission {row + 1}":
                # These older imports kept the exported student name in the original browser.
                name = body.get("student_name")
            if not isinstance(name, str) or not 1 <= len(name) <= 120:
                raise web.HTTPConflict(text="Open Review and choose the student from your roster.")
            folded = " ".join(name.split()).casefold()
            matches = [key for key, student in students.items()
                       if " ".join(student["name"].split()).casefold() == folded]
            if len(matches) != 1:
                raise web.HTTPConflict(text="Open Review and choose the student from your roster.")
            student_id = matches[0]
        return self.finalize_grade(job, {"student_id": student_id, "total": total, "feedback": body.get("feedback")})

    async def mark_canvas_submission(self, request):
        body = await small_object(request)
        job = self.get(request)
        if not (grade := job.get("final_grade")):
            raise web.HTTPConflict(text="Finalize this grade before marking it as submitted to Canvas.")
        submitted = body.get("submitted")
        if type(submitted) is not bool:
            raise web.HTTPBadRequest(text="Choose whether this grade was submitted to Canvas.")
        submitted_at = grade.get("canvas_submitted_at")
        if submitted != bool(submitted_at):
            updated = dict(grade)
            if submitted:
                updated["canvas_submitted_at"] = weekly_batches.now().isoformat()
            else:
                updated.pop("canvas_submitted_at")
            self.update(job, final_grade=updated)
        return web.json_response({"canvas_submitted_at": job["final_grade"].get("canvas_submitted_at")})

    def finalize_grade(self, job, body):
        if job["status"] != "ready" or job["id"] == "demo":
            raise web.HTTPConflict(text="Only a completed student review can be finalized.")
        if job.get("final_grade"):
            return web.json_response({**job, **self.student_details(job), "media_removed": self.remove_recording(job)})
        student_id, total = body.get("student_id"), body.get("total")
        note, feedback = body.get("note", ""), body.get("feedback", "")
        if not isinstance(student_id, str) or student_id not in self.students():
            raise web.HTTPBadRequest(text="Select a student from your roster.")
        if not isinstance(note, str) or not isinstance(feedback, str) or max(len(note), len(feedback)) > 8000:
            raise web.HTTPBadRequest(text="Keep notes and feedback under 8,000 characters each.")
        sections = []
        evidence = {item["id"]: item for item in job["evidence"]}
        for criterion, proposal, points in self.scored_criteria(job):
            sections.append({
                "name": criterion["title"], "points": points,
                "recommended": proposal.get("points"), "possible": max(map(int, criterion["levels"])),
                "reason": proposal.get("reason", ""),
                "timestamps": [evidence[ref]["start"] for ref in proposal.get("evidence_ids", [])
                               if ref in evidence and "start" in evidence[ref]],
            })
        maximum = sum(section["possible"] for section in sections)
        if type(total) is not int or not 0 <= total <= maximum:
            raise web.HTTPBadRequest(text=f"Enter a whole-number final score from 0 to {maximum}.")
        grade = {"student_id": student_id, "total": total, "possible": maximum, "criteria": sections,
                 "note": note.strip(), "feedback": feedback.strip(), "finalized_at": weekly_batches.now().isoformat(),
                 "assignment_revision": grader.assignment_revision(job["rubric"])}
        if job.get("screenshot"):
            self.update(job, final_grade=grade)
        else:
            self.update(job, final_grade=grade, evidence=[], proposals=[
                {**item, "evidence_ids": []} for item in job["proposals"]
            ])
        return web.json_response({**job, **self.student_details(job), "media_removed": self.remove_recording(job)})

    async def media(self, request):
        job = self.get(request)
        name = request.match_info["name"]
        if job.get("final_grade") and not job.get("screenshot"):
            raise web.HTTPNotFound()
        if not re.fullmatch(r"video\.mp4|frame-\d{4}\.jpg|screenshot-\d{2}\.jpg", name):
            raise web.HTTPNotFound()
        folder = DEMO if job["id"] == "demo" else self.data / job["id"]
        path = folder / name
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path)


async def small_object(request):
    data = bytearray()
    async for chunk in request.content.iter_chunked(8192):
        if len(data) + len(chunk) > 100_000:
            raise web.HTTPBadRequest(text="The request is too large.")
        data.extend(chunk)
    try:
        body = json.loads(data)
    except (ValueError, UnicodeError) as error:
        raise web.HTTPBadRequest(text="Send a valid form.") from error
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text="Send a valid form.")
    return body


def read_screenshot_submission(entry):
    invalid = "The Canvas screenshot list is invalid. Choose a Canvas ZIP with PNG or JPEG screenshots."
    if (entry.keys() != {"text", "images", "unavailable"} or not isinstance(entry["text"], str)
            or len(entry["text"]) > 8000 or type(entry["unavailable"]) is not bool
            or not isinstance(entry["images"], list) or len(entry["images"]) > 8):
        raise web.HTTPBadRequest(text=invalid)
    signatures = {"png": b"\x89PNG\r\n\x1a\n", "jpg": b"\xff\xd8\xff"}
    payload = {}
    names = {}
    for index, image in enumerate(entry["images"], 1):
        if (not isinstance(image, dict) or not isinstance(image.get("format"), str)
                or image["format"] not in signatures or not isinstance(image.get("content"), str)
                or len(image["content"]) > 5_592_408):
            raise web.HTTPBadRequest(text=invalid)
        try:
            blob = base64.b64decode(image["content"], validate=True)
        except (ValueError, binascii.Error) as error:
            raise web.HTTPBadRequest(text=invalid) from error
        if len(blob) > 4 * 1024 ** 2 or not blob.startswith(signatures[image["format"]]):
            raise web.HTTPBadRequest(text=invalid)
        name = f"source-{index:02}.{image['format']}"
        payload[name] = blob
        names[name] = hashlib.sha256(blob).hexdigest()
    metadata = {**entry, "images": names}
    return metadata, payload, sum(map(len, payload.values()))


async def signed_in_owner(request, session):
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        async with session.get(SESSION_ENDPOINT, cookies={SESSION_COOKIE: token},
                               allow_redirects=False) as response:
            if response.status == 401:
                return None
            response.raise_for_status()
            state = await response.json()
            owner = state.get("user") if isinstance(state, dict) else None
            if isinstance(owner, str) and owner:
                return owner
    except (ClientError, ValueError, TimeoutError) as error:
        raise web.HTTPServiceUnavailable(text="Ensign sign-in is temporarily unavailable.") from error
    raise web.HTTPServiceUnavailable(text="Ensign sign-in returned an invalid session.")


def create_app(data, public_origin=None):
    worker = asyncio.Lock()
    local = Workspace(data, worker) if public_origin is None else None
    accounts = {}
    session = None
    public_host = urlsplit(public_origin).netloc if public_origin else None
    address = os.environ.get("ENSIGN_GMAIL_ADDRESS")
    password_file = os.environ.get("ENSIGN_GMAIL_APP_PASSWORD_FILE")
    email = (address, Path(password_file)) if address and password_file else None

    def account(key):
        return Workspace(data / "accounts" / key, worker, hosted=True,
                         email=email if key == weekly_batches.INSTRUCTOR_KEY else None)

    async def resume_work(app):
        if local:
            local.resume_batches()
        else:
            for folder in (data / "accounts").glob("[0-9a-f]*"):
                if re.fullmatch(r"[0-9a-f]{64}", folder.name) and folder.is_dir():
                    accounts[folder.name] = account(folder.name)
                    accounts[folder.name].resume_batches()
        yield
        workspaces = [local] if local else list(accounts.values())
        tasks = [task for workspace in workspaces for task in workspace.tasks.values()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        email_tasks = [task for workspace in workspaces for task in workspace.email_tasks.values()]
        await asyncio.gather(*email_tasks, return_exceptions=True)

    async def auth_client(app):
        nonlocal session
        async with ClientSession(timeout=ClientTimeout(total=5), cookie_jar=DummyCookieJar()) as client:
            session = client
            yield

    @web.middleware
    async def workspace_access(request, handler):
        host = request.host
        if public_host:
            if host != public_host:
                raise web.HTTPForbidden()
        elif host.split(":")[0] not in {"localhost", "127.0.0.1"}:
            raise web.HTTPForbidden()
        origin = request.headers.get("Origin")
        if request.method in {"POST", "PATCH"} and (
            (public_origin and origin != public_origin) or
            (not public_origin and origin and origin != f"http://{host}")
        ):
            raise web.HTTPForbidden(text="Open the grader from its workspace URL.")

        request["workspace"] = local
        if public_origin and not request.path.startswith("/static/"):
            owner = await signed_in_owner(request, session)
            if not owner:
                if request.path in {"/", "/students"}:
                    return web.FileResponse(STATIC / "sign-in.html")
                raise web.HTTPUnauthorized(text="Sign in to Ensign Grader, then reload the video workspace.")
            key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
            if key not in accounts:
                accounts[key] = account(key)
                accounts[key].resume_batches()
            request["workspace"] = accounts[key]

        return await handler(request)

    async def response_headers(request, response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        )

    def for_workspace(method):
        async def handle(request):
            return await method(request["workspace"], request)
        return handle

    app = web.Application(middlewares=[workspace_access], client_max_size=MAX_BYTES)
    app.on_response_prepare.append(response_headers)
    app.cleanup_ctx.append(resume_work)
    if public_origin:
        app.cleanup_ctx.append(auth_client)
    app.router.add_get("/", home)
    app.router.add_get("/students", students_page)
    app.router.add_get("/api/students", for_workspace(Workspace.list_students))
    app.router.add_post("/api/students", for_workspace(Workspace.create_student))
    app.router.add_get("/api/students/{student}", for_workspace(Workspace.student_exists))
    app.router.add_get("/api/gradebooks", for_workspace(Workspace.list_gradebooks))
    app.router.add_post("/api/gradebooks", for_workspace(Workspace.upload_gradebook))
    app.router.add_get("/api/gradebooks/{book}", for_workspace(Workspace.gradebook_detail))
    app.router.add_get("/api/prove-grades", for_workspace(Workspace.prove_grades))
    app.router.add_get("/api/jobs", for_workspace(Workspace.list_jobs))
    app.router.add_get("/api/assignments/{week}", for_workspace(Workspace.assignment))
    app.router.add_post("/api/jobs", for_workspace(Workspace.upload))
    app.router.add_get("/api/jobs/{job}", for_workspace(Workspace.detail))
    app.router.add_get("/api/jobs/{job}/final-feedback", for_workspace(Workspace.final_feedback))
    app.router.add_patch("/api/jobs/{job}/scores", for_workspace(Workspace.override))
    app.router.add_post("/api/jobs/{job}/assignment-version", for_workspace(Workspace.change_assignment_version))
    app.router.add_post("/api/jobs/{job}/finalize", for_workspace(Workspace.finalize))
    app.router.add_post("/api/jobs/{job}/quick-finalize", for_workspace(Workspace.quick_finalize))
    app.router.add_post("/api/jobs/{job}/canvas-submission", for_workspace(Workspace.mark_canvas_submission))
    app.router.add_get("/api/batches", for_workspace(Workspace.list_batches))
    app.router.add_post("/api/batches", for_workspace(Workspace.start_batch))
    app.router.add_post("/api/batches/canvas", for_workspace(Workspace.start_canvas_batch))
    app.router.add_get("/api/batches/{batch}", for_workspace(Workspace.batch_detail))
    app.router.add_post("/api/batches/{batch}/jobs/{job}/retry", for_workspace(Workspace.retry_row))
    app.router.add_get("/media/{job}/{name}", for_workspace(Workspace.media))
    app.router.add_static("/static", STATIC)
    return app


async def home(request):
    return web.FileResponse(STATIC / "index.html")


async def students_page(request):
    return web.FileResponse(STATIC / "students.html")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=8765, type=int)
    parser.add_argument("--data", default=Path(os.environ.get("ENSIGN_DATA", ROOT / ".data")), type=Path)
    arguments = parser.parse_args()
    origin = os.environ.get("ENSIGN_PUBLIC_ORIGIN")
    if origin:
        parsed = urlsplit(origin)
        if parsed.scheme != "https" or not parsed.hostname or origin != f"https://{parsed.hostname}":
            parser.error("ENSIGN_PUBLIC_ORIGIN must be an HTTPS origin without a path or port.")
    web.run_app(create_app(arguments.data, origin), host="127.0.0.1", port=arguments.port)
