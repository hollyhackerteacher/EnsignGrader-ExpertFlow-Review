# EnsignGrader source for Expert Flow review

This snapshot includes the two instructor-facing grading tools built for IT 235. Ensign can use it to evaluate what could be incorporated into Expert Flow (GitGrade 2.0).

| Area | Start here | What to review |
| --- | --- | --- |
| Ponder assignments | [Ponder README](ponder/README.md) | Written rubric scoring, Canvas bulk import, instructor overrides, feedback, and class summaries. |
| Prove assignments | [Video README](video/README.md) | Recording and screenshot intake, transcription and screen evidence, focused rubric checks, batch review, and grade finalization. |

The video workspace includes a synthetic sample that opens without a model or credentials. Install its Python requirements, run python app.py from the video directory, and open [the local grader](http://127.0.0.1:8765/).

Canvas ZIP and gradebook CSV imports are available. The batch can copy finalized feedback for manual entry and track which grades were entered. Canvas OAuth grade write-back is outside the scope of this snapshot.

The snapshot contains source, rubric configuration, and the synthetic demo. Student-specific Ponder calibration examples and production-specific settings were removed for this review.
