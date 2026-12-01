"""Local media processing and rubric evaluation."""

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MODEL = ROOT / ".models" / "ggml-base.en.bin"
RUBRIC = json.loads((ROOT / "rubric.json").read_text(encoding="utf-8"))
ASSIGNMENTS = json.loads((ROOT / "assignments.json").read_text(encoding="utf-8"))
LEGACY_RUBRIC = json.loads((ROOT / "legacy-rubric.json").read_text(encoding="utf-8"))
OLLAMA = os.environ.get("ENSIGN_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
SCORER = os.environ.get("ENSIGN_OLLAMA_MODEL", "qwen3.5:9b")
WHISPER_CLI = os.environ.get("ENSIGN_WHISPER_CLI")


def assignment_revision(rubric):
    preset = ASSIGNMENTS.get(str(rubric.get("week")), {})
    label = rubric.get("version_label") or (
        "Course preset" if preset and all(rubric.get(key) == preset.get(key) for key in ("assignment", "tasks"))
        else "Custom assignment" if rubric.get("tasks") else "Assignment snapshot"
    )
    content = [rubric.get(key) for key in ("week", "assignment", "tasks")]
    content.extend((rubric.get("submission_type", "recording"), label))
    identifier = hashlib.sha256(json.dumps(content, ensure_ascii=False).encode()).hexdigest()[:12]
    return {"id": identifier, "label": label}


def recording_rubric(week, assignment="", tasks="", version_label=""):
    preset = ASSIGNMENTS.get(str(week), {})
    rubric = {
        **RUBRIC, "submission_type": "recording", **preset, "week": week,
        "assignment": assignment or preset.get("assignment", f"Week {week} recording"),
        "tasks": tasks or preset.get("tasks", ""),
    }
    if week == 4 and rubric["tasks"] != preset.get("tasks"):
        rubric.pop("completion_guidance", None)
    rubric["version_label"] = version_label
    rubric["assignment_revision"] = assignment_revision(rubric)
    rubric["version_label"] = rubric["assignment_revision"]["label"]
    if guidance := rubric.get("completion_guidance"):
        rubric["criteria"] = [
            {**item, "description": guidance,
             "levels": {**item["levels"], "15": "The main structures and representative correct placements and permissions are visible."}}
            if item["id"] == "completion" else item for item in rubric["criteria"]
        ]
    return rubric


def ocr_program():
    return shutil.which("tesseract") or next(
        (str(candidate) for folder in (
            Path(os.environ.get("ProgramFiles", "C:/Program Files")),
            Path(os.environ.get("LOCALAPPDATA", ".")) / "Programs",
        ) if (candidate := folder / "Tesseract-OCR" / "tesseract.exe").is_file()),
        None,
    )


def setup_issue():
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        return "Install FFmpeg with the Whisper filter, then restart the app."
    if not MODEL.is_file():
        return "The Whisper model is missing. See the setup steps in README.md."
    if WHISPER_CLI and not shutil.which(WHISPER_CLI):
        return "The configured Whisper executable is missing."
    if not ocr_program():
        return "Install Tesseract OCR, then restart the app."
    return None


def command(*args, cwd, timeout=600):
    result = subprocess.run(
        args, cwd=cwd, capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip().splitlines()[-1][:400] if result.stderr.strip()
                           else f"{args[0]} exited with code {result.returncode}.")
    return result


def transcode(folder):
    probe = json.loads(command(
        "ffprobe", "-v", "error", "-protocol_whitelist", "file",
        "-format_whitelist", "mov,matroska,webm", "-show_format",
        "-show_streams", "-of", "json", "upload", cwd=folder,
    ).stdout)
    supported = {"mov", "mp4", "matroska", "webm"}
    if not supported.intersection(probe["format"]["format_name"].split(",")):
        raise ValueError("Choose an MP4, MOV, WebM, or MKV recording.")
    duration = float(probe["format"].get("duration", 0))
    if not 0 < duration <= 900:
        raise ValueError("Choose a recording up to 15 minutes long.")
    if not any(s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")
               for s in probe["streams"]):
        raise ValueError("The file has no video track.")
    command(
        "ffmpeg", "-v", "error", "-y", "-protocol_whitelist", "file",
        "-format_whitelist", "mov,matroska,webm", "-i", "upload",
        "-map", "0:V:0", "-map", "0:a:0?", "-map_metadata", "-1",
        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-movflags", "+faststart", "-t", "900", "video.mp4", cwd=folder,
    )
    return duration, any(s["codec_type"] == "audio" for s in probe["streams"])


def timestamp(value):
    hours, minutes, seconds = value.replace(",", ".").split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def transcribe(folder, has_audio, duration):
    if not has_audio:
        return []
    if WHISPER_CLI:
        audio = folder / "audio.wav"
        subtitles = folder / "speech.srt"
        try:
            command("ffmpeg", "-v", "error", "-i", "video.mp4", "-vn",
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", audio.name, cwd=folder)
            command(WHISPER_CLI, "-m", str(MODEL), "-f", audio.name,
                    "-l", "en", "-t", "2", "-ng", "-osrt", "-of", subtitles.stem, cwd=folder)
            srt = subtitles.read_text(encoding="utf-8") if subtitles.is_file() else ""
        finally:
            audio.unlink(missing_ok=True)
            subtitles.unlink(missing_ok=True)
    else:
        model = MODEL.relative_to(ROOT).as_posix()
        srt = command(
            "ffmpeg", "-v", "error", "-i", str(folder / "video.mp4"), "-vn", "-af",
            f"whisper=model={model}:language=en:queue=20:use_gpu=false:destination=-:format=srt",
            "-f", "null", "-", cwd=ROOT,
        ).stdout
    result = []
    for match in re.finditer(
        r"\d+\s*\n([\d:,]+) --> ([\d:,]+)\s*\n(.+?)(?=\n\s*\n|\Z)", srt, re.S
    ):
        start, end = map(timestamp, match.group(1, 2))
        text = " ".join(match[3].split())
        if start < duration and text and not re.fullmatch(r"\s*[\[(].*[\])]\s*", text):
            result.append({"id": f"speech-{len(result)+1}", "kind": "speech",
                           "start": start, "end": min(duration, end), "text": text})
    return result


def transcribe_clip(source, scratch, start, length):
    command(
        "ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(source),
        "-t", f"{length:.3f}", "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000",
        "-c:a", "aac", str(scratch / "video.mp4"), cwd=scratch, timeout=30,
    )
    return transcribe(scratch, True, length)


def frames(folder, speech, duration):
    # Sample once per two seconds, on larger pixel changes, and near test narration.
    cue = re.compile(r"\b(test|testing|verify|result|response|request|success|status)\b", re.I)
    seconds = {round(max(0, segment["start"] - 1)) + offset
               for segment in speech if cue.search(segment["text"])
               for offset in range(5) if segment["start"] + offset < duration}
    nearby = "".join(f"+between(t,{second},{second + 0.15})" for second in sorted(seconds))
    result = command(
        "ffmpeg", "-hide_banner", "-loglevel", "info", "-i", "video.mp4", "-an", "-vf",
        f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,2)+"
        f"gte(t-prev_selected_t,0.75)*gt(scene,0.04)+gte(t-prev_selected_t,0.75)*({nearby or '0'})',showinfo",
        "-fps_mode", "vfr", "-q:v", "3", "frame-%04d.jpg", cwd=folder,
    )
    times = re.findall(r"pts_time:\s*([\d.eE+-]+)", result.stderr)
    evidence = []
    engine = ocr_program()
    for index, time in enumerate(times, 1):
        name = f"frame-{index:04}.jpg"
        if not (folder / name).is_file():
            raise RuntimeError("An extracted frame could not be located.")
        text = command(engine, name, "stdout", "--psm", "11", "-l", "eng",
                       cwd=folder, timeout=30).stdout.strip()
        evidence.append({"id": f"frame-{index:04}", "kind": "frame", "start": float(time),
                         "end": float(time), "text": text[:3500], "image": name})
    return evidence


def screenshot_evidence(folder, submission):
    evidence = []
    if submission["text"].strip():
        evidence.append({"id": "written-response", "kind": "writing", "text": submission["text"]})
    for index, source in enumerate(submission["images"], 1):
        name = f"screenshot-{index:02}.jpg"
        decoder = "png_pipe" if source.endswith(".png") else "jpeg_pipe"
        try:
            command(
                "ffmpeg", "-v", "error", "-y", "-protocol_whitelist", "file",
                "-max_pixels", "18000000", "-f", decoder, "-i", source, "-frames:v", "1",
                "-vf", "scale='min(1920,iw)':-2", "-map_metadata", "-1", "-q:v", "3",
                name, cwd=folder, timeout=30,
            )
        except (RuntimeError, OSError, subprocess.SubprocessError):
            continue
        text = ""
        try:
            if engine := ocr_program():
                text = command(engine, name, "stdout", "--psm", "11", "-l", "eng",
                               cwd=folder, timeout=30).stdout.strip()
        except (RuntimeError, OSError, subprocess.SubprocessError):
            pass
        evidence.append({"id": f"screenshot-{index:02}", "kind": "screenshot",
                         "text": text[:3500], "image": name})
    return evidence


def pending(criterion, reason):
    return {"id": criterion["id"], "status": "needs_review", "points": None,
            "reason": reason, "evidence_ids": []}
