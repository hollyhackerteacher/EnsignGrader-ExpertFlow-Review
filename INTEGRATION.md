# EnsignGrader integration notes for Expert Flow

These notes describe what the current snapshot does and where an Expert Flow integration could reuse it. The public browser demo is a standalone fixture-driven example of instructor review. The Python apps contain the live-processing code.

## Architecture

    Canvas export, pasted text, recording URL, or local file
                           |
              Ponder intake or Prove intake
                           |
        Ponder text or Prove transcript and screen evidence
                           |
             Ollama structured rubric recommendation
                           |
        Instructor reviews evidence, scores, and feedback
                           |
                 Finalized score and feedback
                           |
                 Manual entry in Canvas today

Ponder uses Python's standard library and SQLite. Video uses aiohttp, filesystem-backed review records, FFmpeg, Whisper, and Tesseract. Both use a configured Ollama endpoint for model-assisted evidence review. In the hosted prototype the Ponder session authorizes access to the video workspace. Expert Flow can supply its own identity, storage, and assignment system at those boundaries.

## Reusable components

| Component | Contract and integration point |
| --- | --- |
| Written scoring | [Ponder grade](ponder/ensign_grader/cli.py) accepts submission text, rubric, assignment prompt, optional instructor calibration, and an Ollama endpoint. It validates a structured result containing per-criterion points and reasons, a summary, and student-facing feedback. |
| Written intake | [Ponder batch worker](ponder/ensign_grader/bulk.py) extracts supported content from Canvas exports and queues individual submissions. [Store](ponder/ensign_grader/store.py) saves recommendations and instructor decisions separately. |
| Video and screenshot evidence | [Media tools](video/grader.py) prepare seekable video, transcribe audio, and extract screen frames. The grader attaches identifiers and times so the review UI can jump to evidence. |
| Focused video review | [Video scoring](video/video_scoring.py) scores the rubric and validates evidence references. [Evidence checks](video/evidence_checks.py) supply targeted visual and audio checks before some deductions. Keep proposed points pending when a check cannot establish the evidence. |
| Instructor review | [Video review](video/static/review.js) edits scores and student feedback. [Batch review](video/static/weekly-batch.js) supports quick finalization, copying feedback, and manual Canvas completion tracking. The server remains the authority on finalized grades. |

Scores proposed by the model, instructor overrides, and finalized totals are separate. In the video workflow, keep the assignment version and scoring history with each review so deductions can be traced back to the applicable requirements.

## Data handling

- Use synthetic data when evaluating this repository. The static demo stores its changes in browser memory and has no grading server.
- In the Python apps, submitted work is processed by the configured model endpoint. Keep that endpoint and persistent stores under the institution's access controls for any production use.
- The video grader removes downloaded video, extracted audio, and frames on finalization. It retains the finalized grade, feedback, notes, and scoring references. Screenshot evidence can remain attached to the review.
- The written batch retains extracted submission text while it is under review. Finalization clears the associated batch text and retains relevant grade records.
- Hosted session handling and storage templates describe how the prototype works. An Expert Flow integration can rely on Ensign's authentication, secrets management, storage policies, and deployment review.

## Canvas integration boundary

The current apps use export files for intake and student IDs for roster matching. They do not send grades to the Canvas API. If Ensign approves an integration, the write step can run from Expert Flow after explicit instructor finalization and verify course, assignment, student submission, and current instructor permissions. The payload needs only the approved score and student-facing comment. Keep the grade write and audit record under Expert Flow's Canvas connection.

## Checks when evaluating a change

1. Run the bundled video sample and verify evidence links open the cited timestamp.
2. Compare the proposed and overridden scores in the review view.
3. Finalize a synthetic record and verify the saved total and disclosure in copied feedback.
4. Import a synthetic Canvas ZIP or gradebook CSV to validate formatting before using real course data.
5. With a local model, inspect ambiguous completion evidence and confirm unsupported deductions stay pending for instructor review.
