# EnsignGrader Ponder

The Ponder grader proposes rubric scores and feedback for written IT 235 reflections. The instructor can override proposed scores and copy the saved feedback to Canvas. The app uses the Python standard library.

- [Scoring and CLI](ensign_grader/cli.py) sends the text and rubric to Ollama and validates the structured response.
- [Batch processing](ensign_grader/bulk.py) extracts text from Canvas exports and queues written work.
- [Web application](ensign_grader/web.py) serves the instructor review UI.
- [Storage](ensign_grader/store.py) and [trends](ensign_grader/trends.py) retain grade records and generate instructor summaries.
- [Rubric](examples/rubric.json) and [weekly prompts](examples/weeks.json) contain course configuration.

## Local scoring

Start a local Ollama server with phi4:14b or specify a different installed model with --model. To use the CLI, run this from the ponder directory with a synthetic test submission.

    python -m ensign_grader test-submission.txt --rubric examples/rubric.json --out feedback

The browser workspace starts with python -m ensign_grader.web. Set fresh GRADER_PASSWORD and GRADER_TEST_PASSWORD values and set GRADER_DB_PATH to a new writable SQLite path. The session cookie requires HTTPS. The default bind is 127.0.0.1:8080 and the health endpoint is /health. Configure OLLAMA_URL and OLLAMA_MODEL if needed. For joint hosting, set ENSIGN_PUBLIC_HOST to the shared site hostname and route /video/ to the video service.
