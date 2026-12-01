# Ensign Video Grader

Ensign Video Grader is a local review workspace for short, narrated homework recordings. The IT 235 recording rubric proposes 15 points each for task completion, recording requirements, voiceover requirements, and communication of technical concepts.

## Use the app

Run this from the project directory and open [the local workspace](http://127.0.0.1:8765/).

```powershell
python app.py
```

The playable sample has prefilled evidence and scores. To analyze a submission, choose **Add recording**. Paste a public HTTPS link to a video file or a viewing page that exposes an MP4, MOV, WebM, or MKV, or choose **Upload a file**. The recording limit is 1 GB and 15 minutes.

The hosted grader can import individual YouTube recordings that play without signing in. Paste the usual watch or share link and leave the grading workstation running while it downloads the recording. File upload is available if YouTube requires sign-in or cannot supply both tracks.

Week 4 includes the Active Directory, Hogwarts folder structure, and NTFS permission requirements. For other weeks, enter the assignment name and required tasks in **Assignment requirements**. Previously saved requirements for a week can be reused. The grader evaluates the demonstrated work and explanations without asking which computer the student used.

Relevant voiceover earns full credit even when it is brief. Technical communication is scored on the ideas conveyed. Before proposing a deduction for completion or the reviewability of a recording, the grader checks targeted and nearby frames. If the second pass cannot verify its finding, the criterion stays pending for instructor review. In the review, **Canvas feedback** uses the current scores and offers a short paragraph addressed to the student. Detailed scoring reasons stay in the rubric review. The Copy feedback button includes the AI grading disclosure after the paragraph.

Each submission keeps its assignment requirements and version. Choose or name a version when starting a batch or uploading a recording. A draft can switch versions and rescore using its saved evidence. **Scoring history** retains each run’s first pass, focused reviews, final proposals, and cited timestamps. For the Week 4 course preset, the grader checks the selected account, folder and Allow rights at the cited timestamp. Before deducting communication points, it transcribes short clips again from the recording and checks the disputed technical statement.

## Weekly batches

Open **Weekly batch**, enter the week number, and fill in a student first name and YouTube link for each recording. Use **Add row** for up to 25 entries. Choose **Paste a list** to enter two spreadsheet columns or comma-separated rows. Each batch saves a copy of the IT 235 rubric. The server resumes unfinished batch rows after a restart. Keep the Windows grading workstation awake and signed in while the YouTube queue runs.

Choose the week to load its IT 235 assignment requirements. Week 1 uses the written and screenshot rubric, and Weeks 2–5 use the recording rubric. Each rubric is worth 60 points.

Choose **Canvas ZIP** to import up to 100 submissions from Canvas Download Submissions. New imports with recognizable Canvas student IDs save the matched names and IDs in your account roster. Older batch names may only be available in the original browser. Week 1 sends the exported written responses and included PNG or JPEG screenshots for local scoring. Check Canvas for embedded images referenced by an HTML submission when the files are absent from the ZIP. Their criteria stay pending rather than receiving a deduction. For Weeks 2–5, the grader receives the recording links. A submitted Google Drive link receives a proposed zero based on the submission policy. Other links that cannot be opened appear as individual failures in the report.

In a completed Prove review, select the student, enter the final total and optional notes, and click **Finalize grade**. The app saves the score, rubric breakdown, references, notes, and Canvas feedback before removing its local recording, audio, and extracted frames. Week 1 screenshot evidence remains in the review. **Students** shows finalized reviews linked to a roster profile. The Canvas gradebook supplies historical scores for work where no linked review exists.

Use **Students → Upload Canvas CSV** to bring in the full gradebook for a semester and section. Reuse the same semester or block name when importing an updated export. The report uses the Canvas ID to find the roster profile and compares the current posted course score with the prior upload for that semester and section. The check-in list highlights a score below 70%, a decline of at least five percentage points, a zero or explicit missing mark, or at least two assignment scores below 70%. Blank cells remain blank. Uploads are for instructor reporting and do not start grading or change Canvas.

Use the batch page to see progress, retry failed rows, and open individual reviews. When Gmail delivery is configured, the server emails the instructor after the last row finishes. The message contains the ready and failed counts and a link to the batch. A receipt prevents repeat sends when rows are retried or the server restarts.

To enable delivery, set `ENSIGN_GMAIL_ADDRESS` and `ENSIGN_GMAIL_APP_PASSWORD_FILE` in `/etc/ensignvideo.env`. Use a Gmail app password and store it in the named file with read access for the `ensignvideo` service account. The grader sends from and to the configured address through Gmail SMTP with STARTTLS on port 587.

Click a cited timestamp to start playback two seconds before the evidence. Use **Transcript** and **Screen frames** to inspect the sources. Select a score under **Override** and click **Save overrides**. The original model proposal stays visible beside the saved score. Pending items have no proposed points until you resolve them.

## Set up another machine

- Install Python 3.11 or later and run `python -m pip install -r requirements.txt`.
- Install FFmpeg with `ffprobe`, the `whisper` filter, and the `libx264` encoder on PATH. Run `ffmpeg -hide_banner -h filter=whisper` to verify that the filter is available. The Windows full build is available via `winget install --id Gyan.FFmpeg --exact`.
- Install Tesseract with English data. On Windows, use `winget install --id tesseract-ocr.tesseract --exact`. The app checks PATH and the standard Windows installation folders.
- Save the English Whisper base model as `.models/ggml-base.en.bin` in this project. [Download from whisper.cpp's model repository](https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin).
- Start Ollama on the same machine and make `qwen3.5:9b` available with `ollama pull qwen3.5:9b`. To use a different installed model, set `$env:ENSIGN_OLLAMA_MODEL` before starting the app. The scorer connects to `127.0.0.1:11434`.

## Processing and storage

FFmpeg creates a seekable local copy, transcribes English audio, and extracts frames at regular intervals, after larger screen changes, and near relevant narration. Tesseract reads the sampled frames. The local Ollama model evaluates the assignment using screen text, representative frames, narration, and basic media measurements. The server checks score ranges and evidence IDs before displaying proposals.

This first version reads visible text with OCR. Small text, visual-only demonstrations, brief events, and speech recognition errors can require playback. Inspect proposed grades before using them, especially if the cited evidence leaves a fact unclear.

Recordings, extracted evidence, and overrides are saved under `.data/` by default. You can set another location with `python app.py --data PATH`. The server binds to the local machine. Processing uses the local executables and the local Ollama API.

## Hosted workspace

For a hosted deployment, open the grader at the configured origin under /video/. Coordinate account sign-in with the Ponder grader. The hosted app validates the written grader's session and stores each account's recordings and reviews in its own directory under `/var/lib/ensignvideo/accounts/`. Whisper and OCR run on the VPS. The app sends only the evidence text and rubric context to the configured Ollama service over the private network.

The systemd unit in `deploy/ensignvideo.service` listens on `127.0.0.1:8765`. Caddy strips the `/video` prefix before proxying requests. Set `ENSIGN_PUBLIC_ORIGIN` to the HTTPS origin and `ENSIGN_OLLAMA_URL` to the private scoring endpoint in `/etc/ensignvideo.env`. On hosts whose FFmpeg lacks the Whisper filter, set `ENSIGN_WHISPER_CLI` to the installed `whisper-cli` executable.

For YouTube imports, the grader reads the shared token at `ENSIGN_YOUTUBE_WORKER_TOKEN_FILE` and contacts the workstation worker through a loopback-only SSH reverse tunnel. The workstation runs `youtube_worker.py --token-file PATH --ssh-host WORKER_SSH_HOST` with Node.js, FFmpeg, and `yt-dlp[default]` available. The Windows task named **Ensign Video YouTube Worker** launches it at sign-in.
