# EnsignGrader

EnsignGrader is an instructor review workspace for IT 235. It proposes rubric scores and student-facing feedback for written **Ponder** assignments and video or screenshot **Prove** assignments. Instructors review and finalize the grades.

[Try the browser demo](https://hollyhackerteacher.github.io/EnsignGrader-ExpertFlow-Review/) · [Integration notes for Expert Flow](INTEGRATION.md) · [Download the source ZIP](https://github.com/hollyhackerteacher/EnsignGrader-ExpertFlow-Review/archive/refs/heads/main.zip)

## Try the review workflow

The browser demo uses synthetic submissions and pre-scored sample results. It runs entirely in the browser without credentials, Ollama, or a Canvas connection.

1. In **Video / Prove**, choose **Demo student A** and click **0:16** to jump to the HTTP 200 response.
2. Change a rubric score and edit the student feedback. Click **Finalize grade**, then **Copy feedback**.
3. Click **Mark submitted to Canvas** to see how the batch tracks completed records.
4. Switch to **Written / Ponder** to review a short sample reflection. Use **Reset demo** to restore the original fixtures.

To run the same browser demo locally, run the following from the repository root and open [the local demo](http://127.0.0.1:8000/).

    python -m http.server 8000 --bind 127.0.0.1 --directory docs

## Run the Python apps

Use Python 3.11 or later. Open a shell in each app directory so the commands and paths below resolve correctly.

| App | Without a model | With a model |
| --- | --- | --- |
| [Video / Prove](video/README.md) | Run the server and open the bundled recording with timestamps and prefilled scores. | Configure FFmpeg, Whisper, Tesseract, and Ollama to analyze new sample recordings and screenshots. |
| [Written / Ponder](ponder/README.md) | Inspect the sample rubrics, CLI options, and web health endpoint. | Start Ollama and use the CLI or web workspace to score synthetic text against the Ponder rubric. |

**Video with the included sample**

    cd video
    python -m pip install -r requirements.txt
    python app.py

Open [the local video workspace](http://127.0.0.1:8765/) and choose **Sample recording**. The sample loads with its stored scores, transcript, and frames.

**Ponder with local Ollama**

Start Ollama, install the model, and run the CLI with the bundled synthetic reflection. Use a different installed model by passing its name with --model.

    cd ponder
    ollama pull phi4:14b
    python -m ensign_grader examples/synthetic-reflection.txt --rubric examples/rubric.json --model phi4:14b --out feedback

The CLI writes feedback.json and feedback.md. The [Ponder setup guide](ponder/README.md) covers the optional web workspace and SQLite configuration.

## Source map

| Feature | Source |
| --- | --- |
| Ponder prompt, score validation, and feedback | [ponder/ensign_grader/cli.py](ponder/ensign_grader/cli.py) |
| Ponder Canvas ZIP batch processing | [ponder/ensign_grader/bulk.py](ponder/ensign_grader/bulk.py) |
| Ponder web review and storage | [web.py](ponder/ensign_grader/web.py), [store.py](ponder/ensign_grader/store.py) |
| Video routes, grading lifecycle, and finalization | [video/app.py](video/app.py) |
| Recording intake and media extraction | [recording_link.py](video/recording_link.py), [grader.py](video/grader.py) |
| Video scoring and focused evidence review | [video_scoring.py](video/video_scoring.py), [evidence_checks.py](video/evidence_checks.py) |
| Weekly assignment configuration | [Ponder weeks](ponder/examples/weeks.json), [Prove assignments](video/assignments.json) |
| Public browser demo | [docs/index.html](docs/index.html), [docs/demo.js](docs/demo.js) |

Canvas ZIP and gradebook CSV files can be imported by the Python apps. The review UI lets instructors copy finalized feedback for manual entry and mark the record once they enter it in Canvas. The proposed Canvas OAuth write-back is pending institutional review.

The published source includes synthetic demo assets and contains no student submissions, grade records, runtime databases, model files, or production credentials. The Ponder snapshot uses generalized calibration guidance with student-specific examples removed.
