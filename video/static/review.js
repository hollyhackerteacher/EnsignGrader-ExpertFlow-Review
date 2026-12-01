"use strict";

const byId = id => document.getElementById(id);
const video = byId("video");
const speedButtons = Array.from(document.querySelectorAll("[data-speed]"));
const speedKey = "ensign-playback-speed";
let playbackSpeed = 1;
try {
  const savedSpeed = sessionStorage.getItem(speedKey);
  if (speedButtons.some(button => button.dataset.speed === savedSpeed)) playbackSpeed = Number(savedSpeed);
} catch {
  // Playback still works when browser storage is restricted.
}

function applyPlaybackSpeed() {
  video.defaultPlaybackRate = playbackSpeed;
  video.playbackRate = playbackSpeed;
}

function markPlaybackSpeed() {
  for (const button of speedButtons) {
    button.setAttribute("aria-pressed", String(Number(button.dataset.speed) === video.playbackRate));
  }
}

for (const button of speedButtons) {
  button.addEventListener("click", () => {
    playbackSpeed = Number(button.dataset.speed);
    applyPlaybackSpeed();
    markPlaybackSpeed();
    try {
      sessionStorage.setItem(speedKey, button.dataset.speed);
    } catch {
      // Keep the selected speed for this page.
    }
  });
}
video.addEventListener("loadedmetadata", applyPlaybackSpeed);
video.addEventListener("ratechange", markPlaybackSpeed);
applyPlaybackSpeed();
markPlaybackSpeed();
const dialog = byId("upload-dialog");
const form = byId("upload");
const pageParameters = new URLSearchParams(location.search);
const showingBatch = pageParameters.has("batch") && !pageParameters.has("job");
const bareYouTubeHost = String.raw`(?:\/\/)?(?:(?:[a-z0-9-]+\.)*(?:youtube\.com|youtu\.be|youtube-nocookie\.com)|(?:drive|docs)\.google\.com)\.?`;
const bareYouTube = new RegExp(`^${bareYouTubeHost}(?=[/?#]|$)`, "i");

function normalizeYouTubeLink(value) {
  return bareYouTube.test(value) ? `https://${value.replace(/^\/\//, "")}` : value;
}

document.addEventListener("input", event => {
  const field = event.target;
  if (field instanceof HTMLInputElement && field.hasAttribute("data-youtube-url")) {
    const value = field.value.trim();
    const normalized = normalizeYouTubeLink(value);
    if (normalized !== value) field.value = normalized;
  }
});
const drafts = new Map();
const feedbackDrafts = new Map();
const feedbackText = byId("feedback-text");
const finalForm = byId("final-grade");
const finalPicker = studentPicker(byId("final-student"), ".");
let feedbackBaseline = "";
const labels = {
  queued: "Queued", processing: "Analyzing", ready: "Ready for review", error: "Processing failed",
  demonstrated: "Demonstrated", partially_demonstrated: "Partial credit",
  not_demonstrated: "Not demonstrated", needs_review: "Needs review",
};
let rubric;
let jobs = [];
let current;
let selectedId;
let selectedEvidence;
let view = "speech";
let saving = false;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function time(seconds) {
  const rounded = Math.floor(seconds);
  return [Math.floor(rounded / 60), rounded % 60].map(n => String(n).padStart(2, "0")).join(":");
}

function durationText(seconds) {
  return seconds ? time(seconds) : "";
}

function notice(message) {
  byId("notice").textContent = message || "";
  byId("notice").hidden = !message;
}

async function api(path, options) {
  const response = await fetch(`.${path}`, options);
  if (!response.ok) throw new Error(await response.text() || "The grader could not complete the request.");
  return response.json();
}

function connectAssignment(assignmentForm, onType = () => {}) {
  const {week, assignment, tasks} = assignmentForm.elements;
  const details = assignmentForm.querySelector("[data-assignment-details]");
  const note = assignmentForm.querySelector("[data-assignment-note]");
  let generation = 0;
  async function load() {
    const request = ++generation;
    assignment.value = "";
    tasks.value = "";
    assignmentForm.elements.version_label.value = "";
    note.textContent = "";
    const screenshots = Number(week.value) === 1;
    onType(screenshots ? "screenshots" : "recording");
    if (!week.value || !week.checkValidity()) return;
    try {
      const saved = await api(`/api/assignments/${encodeURIComponent(week.value)}`);
      if (request !== generation || tasks.value.trim()) return;
      assignment.value = assignment.value || saved.assignment;
      tasks.value = saved.tasks;
      assignVersionOptions(assignmentForm, saved.versions || []);
      details.open = !saved.tasks;
      note.textContent = saved.tasks ? `${saved.assignment} · 60-point ${screenshots ? "screenshot" : "recording"} rubric`
        : "Enter this week's required tasks to grade completion.";
    } catch (error) {
      if (request !== generation) return;
      details.open = true;
      note.textContent = error.message;
    }
  }
  week.addEventListener("input", load);
  tasks.addEventListener("invalid", () => { details.open = true; });
  return load;
}

function assignVersionOptions(form, versions, chosen = "") {
  const select = form.querySelector("[data-assignment-versions]");
  select.replaceChildren(
    new Option("Choose or edit a version", ""),
    ...versions.map(version => new Option(`${version.label} / ${version.id}`, version.id)),
  );
  select.value = chosen;
  select.onchange = () => {
    const version = versions.find(item => item.id === select.value);
    if (!version) return;
    form.elements.assignment.value = version.assignment;
    form.elements.tasks.value = version.tasks;
    form.elements.version_label.value = version.version_label;
  };
}

function renderQueue() {
  const queue = byId("queue");
  const focused = queue.contains(document.activeElement) ? document.activeElement.dataset.job : undefined;
  queue.replaceChildren();
  byId("count").textContent = jobs.length;
  for (const job of jobs) {
    const button = element("button", "queue-item");
    button.type = "button";
    button.dataset.job = job.id;
    button.setAttribute("aria-current", String(job.id === selectedId));
    const icon = element("span", "queue-icon", "▣");
    icon.setAttribute("aria-hidden", "true");
    const copy = element("span", "queue-copy");
    copy.append(element("strong", "", job.name),
      element("small", "", job.id === "demo" ? "Sample recording" : job.finalized ? "Finalized" : labels[job.status]));
    button.append(icon, copy);
    button.addEventListener("click", () => {
      if (pageParameters.has("batch")) location.href = `?job=${encodeURIComponent(job.id)}`;
      else select(job.id);
    });
    queue.append(button);
    if (job.id === focused) button.focus();
  }
}

async function refreshQueue() {
  const data = await api("/api/jobs");
  const visibleJobs = data.jobs.filter(job => !job.batch_id || job.id === pageParameters.get("job"));
  const changed = JSON.stringify(jobs) !== JSON.stringify(visibleJobs);
  if (changed) {
    jobs = visibleJobs;
    renderQueue();
  }
  rubric = data.rubric;
  byId("course-top").textContent = rubric.course;
  byId("workspace-type").textContent = data.hosted ? "Ensign account workspace" : "Local workspace";
  notice(data.setup_issue);
}

async function select(id) {
  if (selectedId === id) return;
  selectedId = id;
  selectedEvidence = undefined;
  view = "speech";
  renderQueue();
  try {
    const job = await api(`/api/jobs/${id}`);
    if (id === selectedId) renderJob(job, true);
  } catch (error) {
    notice(error.message);
  }
}

function chip(status) {
  const tone = {
    ready: "good", demonstrated: "good", needs_review: "pending",
    not_demonstrated: "neutral", error: "pending",
  }[status] || "";
  return `chip ${tone}`.trim();
}

function renderJob(job, resetPlayer = false) {
  current = job;
  byId("heading").hidden = false;
  byId("assignment").textContent = (job.rubric || rubric).assignment;
  byId("name").textContent = job.student_name || canvasDisplayName(job.batch_id, job.canvas_row, job.name);
  byId("metadata").textContent = [job.id === "demo" ? "Sample recording" : job.filename,
    job.rubric?.week ? `Week ${job.rubric.week}` : "", durationText(job.duration)].filter(Boolean).join("  /  ");
  const status = byId("job-status");
  status.textContent = job.final_grade ? "Finalized" : labels[job.status];
  status.className = chip(job.status);
  const ready = job.status === "ready";
  const screenshots = Boolean(job.screenshot);
  const policy = Boolean(job.policy_reason);
  const removed = Boolean(job.final_grade) && !screenshots;
  byId("recording-player").hidden = screenshots || policy || removed;
  byId("evidence-tabs").hidden = screenshots || policy || removed;
  byId("evidence-title").textContent = screenshots ? "Submission evidence" : policy ? "Submission policy" : "Recording evidence";
  byId("processing").hidden = ready;
  byId("review").hidden = !ready;
  if (!ready) {
    if (resetPlayer) video.pause();
    byId("processing-title").textContent = job.status === "error" ? "Submission could not be processed" : "Analyzing submission";
    byId("processing-message").textContent = job.message;
    byId("progress").hidden = job.status === "error";
    byId("progress").value = job.progress;
    return;
  }
  if (screenshots || policy || removed) {
    video.pause();
    video.removeAttribute("src");
    video.removeAttribute("poster");
  } else if (resetPlayer || !video.getAttribute("src")) {
    video.src = `./media/${job.id}/video.mp4`;
    const preview = job.evidence.find(item => item.image);
    if (preview) video.poster = `./media/${job.id}/${preview.image}`;
    else video.removeAttribute("poster");
  }
  byId("duration").textContent = durationText(job.duration);
  byId("save-status").textContent = "";
  byId("feedback-status").textContent = "";
  renderRubric();
  renderMarkers();
  renderEvidence();
  renderFinalGrade(job);
  renderScoringHistory(job);
}

function renderScoringHistory(job) {
  const panel = byId("assignment-version-panel");
  const versionForm = byId("assignment-version-form");
  const active = job.rubric || rubric;
  const assignment = active.assignment_revision;
  panel.hidden = job.id === "demo";
  byId("assignment-version-label").textContent = assignment ? `${assignment.label} / ${assignment.id}` : "";
  byId("assigned-requirements").textContent = active.tasks || "";
  versionForm.hidden = Boolean(job.final_grade || job.policy_reason || !job.evidence.length || !active.week);
  const versionKey = `${job.id}/${assignment?.id || ""}`;
  if (versionForm.dataset.versionKey !== versionKey) {
    versionForm.dataset.versionKey = versionKey;
    panel.open = false;
    assignVersionOptions(versionForm, []);
    versionForm.elements.assignment.value = active.assignment || "";
    versionForm.elements.tasks.value = active.tasks || "";
    versionForm.elements.version_label.value = active.version_label || "";
    byId("assignment-version-status").textContent = "";
  }
  const runs = byId("scoring-runs");
  runs.replaceChildren();
  const labelsForStage = {
    saved: "Earlier saved proposal", initial: "First scoring pass", focused: "Focused frame review",
    permissions: "NTFS permission verification", audio: "Narration clip review", proposed: "Final proposal",
  };
  const captions = new Map(active.criteria.map(item => [item.id, item.title]));
  const evidence = new Map(job.evidence.map(item => [item.id, item]));
  if (!job.scoring_runs?.length) runs.append(element("p", "field-help", "Scoring history is available for new scoring runs."));
  for (const [index, run] of [...(job.scoring_runs || [])].reverse().entries()) {
    const entry = element("details", "scoring-run");
    entry.open = index === 0;
    const when = run.completed_at ? new Date(run.completed_at).toLocaleString() : "Earlier review";
    entry.append(element("summary", "", `${run.assignment.label} / ${run.assignment.id} / ${when}`));
    for (const stage of run.stages) {
      const details = element("details", "score-stage");
      details.append(element("summary", "", labelsForStage[stage.stage] || stage.stage));
      for (const score of stage.proposals) {
        const times = [...new Set(score.evidence_ids.map(ref => stage.timestamps?.[ref]).filter(Number.isFinite).map(time))];
        details.append(element("h3", "", `${captions.get(score.id) || score.id} · ${score.points ?? "Pending"}`),
          element("p", "", score.reason));
        const playable = score.evidence_ids.map(ref => evidence.get(ref)).filter(Boolean);
        if (playable.length) {
          const support = element("div", "support");
          support.append(...playable.map(item => stamp(item, true)));
          details.append(support);
        } else if (times.length) details.append(element("p", "field-help", times.join(", ")));
      }
      for (const item of stage.observations || []) {
        details.append(element("p", "field-help", `${time(item.seconds)} · ${item.account} / ${item.root}/${item.folder} · ${item.allowed.join(", ") || "No Allow rights found"} · ${item.matched ? "Verified" : "Needs review"}`));
      }
      if (stage.clips?.length) {
        details.append(element("p", "field-help", `Audio checked ${stage.clips.map(([from, to]) => `${time(from)}–${time(to)}`).join(", ")}`));
      }
      entry.append(details);
    }
    runs.append(entry);
  }
}

byId("assignment-version-panel").addEventListener("toggle", async event => {
  const versionForm = byId("assignment-version-form");
  if (!event.currentTarget.open || versionForm.hidden || !current) return;
  const job = current;
  try {
    const result = await api(`/api/assignments/${encodeURIComponent(job.rubric.week)}`);
    if (current.id === job.id) assignVersionOptions(versionForm, result.versions, job.rubric.assignment_revision?.id);
  } catch (error) {
    if (current.id === job.id) byId("assignment-version-status").textContent = error.message;
  }
});

byId("assignment-version-form").addEventListener("submit", async event => {
  event.preventDefault();
  const versionForm = event.currentTarget;
  const status = byId("assignment-version-status");
  if (Object.keys(changes()).length || saving) {
    status.textContent = "Save your rubric overrides before switching versions.";
    return;
  }
  const button = versionForm.querySelector("button");
  const id = current.id;
  button.disabled = true;
  try {
    const result = await api(`/api/jobs/${id}/assignment-version`, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(Object.fromEntries(new FormData(versionForm))),
    });
    if (current.id === id) renderJob(result);
  } catch (error) {
    if (current.id === id) status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function renderFinalGrade(job) {
  finalForm.hidden = job.id === "demo";
  const grade = job.final_grade;
  byId("final-grade-fields").hidden = Boolean(grade);
  byId("final-grade-profile").hidden = !grade;
  byId("final-grade-status").textContent = grade ? `Finalized at ${grade.total}/${grade.possible}.` : "";
  if (grade) {
    byId("final-grade-profile").href = `./students?${new URLSearchParams({student: grade.student_id, grade: `prove-${job.id}`})}`;
  } else if (finalForm.dataset.job !== job.id && job.id !== "demo") {
    finalForm.reset();
    finalForm.dataset.job = job.id;
    const suggestions = job.proposals.map(item => job.overrides[item.id] ?? item.points);
    if (suggestions.length && suggestions.every(Number.isInteger)) {
      finalForm.elements.total.value = suggestions.reduce((sum, score) => sum + score, 0);
    }
    finalForm.elements.total.max = job.rubric.criteria.reduce((sum, item) => sum + maximum(item), 0);
    byId("final-grade-media").textContent = job.screenshot || job.policy_reason
      ? "The final score, rubric details, notes, and feedback will be saved."
      : "Finalizing saves the grade and notes, then removes the local recording and generated media.";
    const suggestion = job.student_name || canvasDisplayName(job.batch_id, job.canvas_row, "");
    finalPicker.refresh(job.student_id || "", suggestion).catch(error => {
      if (current.id === job.id) byId("final-grade-status").textContent = error.message;
    });
  }
}

finalForm.addEventListener("submit", async event => {
  event.preventDefault();
  const id = current.id;
  const status = byId("final-grade-status");
  const controls = byId("finalize");
  if (Object.keys(changes()).length || saving) {
    status.textContent = "Save your rubric overrides before finalizing.";
    return;
  }
  controls.disabled = true;
  status.textContent = "Saving final grade…";
  try {
    const total = finalForm.elements.total.valueAsNumber;
    const note = finalForm.elements.note.value;
    const feedback = withDisclosure(feedbackText.value);
    const student_id = await finalPicker.selected();
    const result = await api(`/api/jobs/${id}/finalize`, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({student_id, total, note, feedback}),
    });
    if (current.id === id) {
      renderJob(result);
      if (!result.media_removed) status.textContent = "The grade was saved. Media removal will retry when the grader restarts.";
    }
  } catch (error) {
    if (current.id === id) status.textContent = error.message;
  } finally {
    controls.disabled = false;
  }
});

function playEvidence(item) {
  selectedEvidence = item.id;
  if (current.screenshot) {
    const row = byId(item.id);
    row?.scrollIntoView({block: "center"});
    row?.focus({preventScroll: true});
    return;
  }
  const start = Math.max(0, item.start - 2);
  video.currentTime = start;
  video.play().catch(() => {});
  if (video.getBoundingClientRect().bottom < 60 || video.getBoundingClientRect().top > innerHeight) {
    video.scrollIntoView({block: "center"});
  }
  for (const button of document.querySelectorAll(".stamp")) {
    button.classList.toggle("active", button.dataset.evidence === item.id);
  }
}

function stamp(item, range = false) {
  const label = current.screenshot ? screenshotLabel(item)
    : range && Math.floor(item.start) !== Math.floor(item.end)
    ? `${time(item.start)}–${time(item.end)}` : time(item.start);
  const button = element("button", `stamp${selectedEvidence === item.id ? " active" : ""}`, label);
  button.type = "button";
  button.title = current.screenshot ? label : `Play from ${time(Math.max(0, item.start - 2))}`;
  button.dataset.evidence = item.id;
  button.setAttribute("aria-label", current.screenshot ? `Show ${label}` : `Play recording near ${label}`);
  button.addEventListener("click", () => playEvidence(item));
  return button;
}

function screenshotLabel(item) {
  return item.image ? `Screenshot ${Number(item.id.slice(-2))}` : "Written response";
}

function renderMarkers() {
  const markers = byId("markers");
  const ids = new Set(current.proposals.flatMap(item => item.evidence_ids));
  const evidence = current.evidence.filter(item => ids.has(item.id));
  markers.replaceChildren();
  if (evidence.length) markers.append(element("span", "marker-label", "Cited moments"), ...evidence.map(item => stamp(item)));
}

function renderEvidence() {
  byId("speech-tab").setAttribute("aria-pressed", String(view === "speech"));
  byId("frame-tab").setAttribute("aria-pressed", String(view === "frame"));
  const list = byId("evidence");
  list.replaceChildren();
  const warning = byId("evidence-notice");
  const imageCount = current.evidence.filter(item => item.image).length;
  const missing = current.screenshot && (current.screenshot.unavailable || !imageCount
    || imageCount < Object.keys(current.screenshot.images).length);
  warning.textContent = current.policy_reason || (missing
    ? "Some screenshot evidence was unavailable in the Canvas export. Check the original submission in Canvas." : "");
  if (current.final_grade && !current.screenshot && !current.policy_reason) warning.textContent = "Recording playback is unavailable after finalization.";
  warning.hidden = !warning.textContent;
  if (current.policy_reason || current.final_grade && !current.screenshot) return;
  if (current.screenshot) {
    for (const item of current.evidence) {
      const row = element("article", "evidence-row screenshot-evidence");
      row.id = item.id;
      row.tabIndex = -1;
      row.append(element("strong", "", screenshotLabel(item)));
      if (item.image) {
        const image = element("img");
        image.src = `./media/${current.id}/${item.image}`;
        image.alt = screenshotLabel(item);
        image.loading = "lazy";
        row.append(image);
      } else {
        row.append(element("p", "", item.text));
      }
      list.append(row);
    }
    return;
  }
  const items = current.evidence.filter(item => item.kind === view);
  if (!items.length) {
    list.append(element("p", "empty", view === "speech" ? "No usable narration was transcribed." : "No frames were extracted."));
  }
  for (const item of items) {
    const row = element("article", "evidence-row");
    const copy = element("div");
    if (item.kind === "speech") {
      copy.append(element("p", "", item.text));
    } else {
      const detail = element("details");
      const image = element("img");
      image.src = `./media/${current.id}/${item.image}`;
      image.loading = "lazy";
      image.alt = `Full frame at ${time(item.start)}`;
      detail.append(element("summary", "", "View frame and extracted text"), image,
        element("pre", "", item.text || "No readable text extracted."));
      copy.append(detail);
    }
    row.append(stamp(item, true), copy);
    list.append(row);
  }
}

function changes() {
  return drafts.get(current.id) || {};
}

function maximum(criterion) {
  return Math.max(...Object.keys(criterion.levels).map(Number));
}

const aiDisclosure = "AI was used to assist with reviewing this submission for grading. Final grading decisions and scores are made by the professor.";

function withDisclosure(text) {
  const paragraph = text.replaceAll(aiDisclosure, "").trim();
  return paragraph ? `${paragraph}\n\n${aiDisclosure}` : aiDisclosure;
}

function studentComment(proposal, deduction) {
  const sentenceBoundary = /(?<=[.!?])\s+(?=[A-Z])/;
  if (proposal.student_feedback) return proposal.student_feedback.split(sentenceBoundary)[0];
  // Older reviews store only the instructor-facing reason. Use short, direct statements from it.
  const sentences = proposal.reason.replace(/\s+/g, " ").trim().split(sentenceBoundary);
  const direct = sentences.map(sentence => sentence
    .replace(/^(?:however|but)[, ]+/i, "")
    .replace(/^(?:the (?:student|submission|recording|video)|they) (?:did not|does not|do not|didn’t|doesn’t|don't) show\b/i, "You did not show")
    .replace(/^(?:the student|they) fails? to\b/i, "You failed to")
    .replace(/^(?:the student|they) (failed|did|showed|created|completed|explained|demonstrated|provided|identified|configured)\b/i, "You $1"))
    .filter(sentence => /^(?:you|your)\s/i.test(sentence) && sentence.length <= 180
      && !/\b(?:earned|partial credit|full credit|points were|in the sampled|sampled evidence)\b/i.test(sentence));
  const missing = /\b(?:did (?:not|n’t)|didn't|didn’t|failed to|missing|only|still need|omitted|could not|without)\b/i;
  return direct.find(sentence => missing.test(sentence) === deduction) || "";
}

function suggestedFeedback(job, sections, total, maximum, pending) {
  const subject = job.screenshot || job.policy_reason ? "submission" : "recording";
  const opening = pending ? "" : `You earned ${total}/${maximum} on this ${subject}.`;
  const comments = [];
  if (job.policy_reason) {
    comments.push("You submitted a Google Drive link. Google Drive links are not accepted for this assignment.");
  } else {
    const completion = sections.find(({proposal, points, maximum: max}) =>
      proposal?.id === "completion" && points === max && points === proposal.points);
    if (completion) comments.push(studentComment(completion.proposal, false));
    const deductions = sections.filter(({points, maximum: max, proposal}) =>
      points != null && points < max && points === proposal?.points)
      .sort((a, b) => Number(b.proposal.id === "completion") - Number(a.proposal.id === "completion")
        || (b.maximum - b.points) - (a.maximum - a.points));
    comments.push(...deductions.map(({proposal}) => studentComment(proposal, true)));
  }
  const shortFeedback = [...new Set(comments.filter(Boolean))].slice(0, 2).map(
    sentence => /[.!?]["'”’)]?$/.test(sentence) ? sentence : `${sentence}.`,
  );
  return withDisclosure([opening, ...shortFeedback].filter(Boolean).join(" "));
}

function updateFeedback(sections, total, maximum, pending) {
  if (current.final_grade) {
    feedbackText.value = current.final_grade.feedback;
    feedbackText.readOnly = true;
    byId("feedback-reset").hidden = true;
    byId("feedback-copy").disabled = !feedbackText.value.trim();
    byId("feedback-note").textContent = "Feedback saved with the final grade.";
    return;
  }
  feedbackText.readOnly = false;
  feedbackBaseline = suggestedFeedback(current, sections, total, maximum, pending);
  const draft = feedbackDrafts.get(current.id);
  const shown = draft?.text ?? feedbackBaseline;
  if (feedbackText.value !== shown) feedbackText.value = shown;
  byId("feedback-reset").hidden = !draft;
  byId("feedback-copy").disabled = !shown.replaceAll(aiDisclosure, "").trim();
  byId("feedback-note").textContent = draft && draft.baseline !== feedbackBaseline
    ? "Scores changed after this edit. Check the paragraph or reset it to the rubric."
    : pending ? "Some criteria are pending review. Check the scores before pasting into Canvas."
      : "Edit the paragraph as needed before pasting it into Canvas.";
}

function rubricSections(job, scores = job.overrides) {
  const activeRubric = job.rubric || rubric;
  const proposals = new Map(job.proposals.map(proposal => [proposal.id, proposal]));
  return activeRubric.criteria.map(criterion => {
    const proposal = proposals.get(criterion.id);
    return {maximum: maximum(criterion), proposal,
      points: scores[criterion.id] ?? proposal?.points ?? null};
  });
}

function updateSummary() {
  const scores = {...current.overrides, ...changes()};
  const sections = rubricSections(current, scores);
  const pending = sections.filter(section => section.points === null).length;
  const total = sections.reduce((sum, section) => sum + (section.points ?? 0), 0);
  const max = sections.reduce((sum, section) => sum + section.maximum, 0);
  const dirty = Object.keys(changes()).length > 0;
  const final = current.final_grade;
  byId("total").textContent = final ? `${final.total}/${final.possible}` : pending ? `${total} / ${max}` : `${total}/${max}`;
  byId("total-label").textContent = final ? "Final score" : pending ? "Points so far" : Object.values(scores).some(score => score !== null)
    ? "With overrides" : "Proposed total";
  byId("rubric-summary").textContent = pending ? `${pending} ${pending === 1 ? "item needs" : "items need"} review`
    : `${sections.length} criteria`;
  byId("save").disabled = !dirty || saving;
  updateFeedback(sections, total, max, pending);
}

feedbackText.addEventListener("input", () => {
  if (feedbackText.value === feedbackBaseline) feedbackDrafts.delete(current.id);
  else feedbackDrafts.set(current.id, {
    text: feedbackText.value, baseline: feedbackDrafts.get(current.id)?.baseline ?? feedbackBaseline,
  });
  byId("feedback-status").textContent = "";
  updateSummary();
});
byId("feedback-reset").addEventListener("click", () => {
  feedbackDrafts.delete(current.id);
  byId("feedback-status").textContent = "";
  updateSummary();
  feedbackText.focus();
});
byId("feedback-copy").addEventListener("click", async () => {
  const id = current.id;
  const text = withDisclosure(feedbackText.value);
  try {
    await navigator.clipboard.writeText(text);
    if (current.id === id) byId("feedback-status").textContent = "Feedback copied.";
  } catch {
    if (current.id !== id) return;
    feedbackText.value = text;
    feedbackText.select();
    byId("feedback-status").textContent = "Feedback selected. Press Ctrl+C or Command+C to copy.";
  }
});

function renderRubric() {
  const activeRubric = current.rubric || rubric;
  const list = byId("criteria");
  list.replaceChildren();
  const pending = proposal => proposal.points === null && current.overrides[proposal.id] == null;
  const proposals = [...current.proposals].sort((a, b) => Number(pending(b)) - Number(pending(a)));
  const evidence = new Map(current.evidence.map(item => [item.id, item]));
  for (const proposal of proposals) {
    const criterion = activeRubric.criteria.find(item => item.id === proposal.id);
    const max = maximum(criterion);
    const article = element("article", "criterion");
    const top = element("div", "criterion-top");
    top.append(element("h3", "", criterion.title),
      element("span", chip(proposal.status), labels[proposal.status]));
    const support = element("div", "support");
    for (const id of proposal.evidence_ids) {
      if (evidence.has(id)) support.append(stamp(evidence.get(id), true));
    }
    const scoring = element("details", "rubric-levels");
    const levels = element("ul");
    for (const [points, text] of Object.entries(criterion.levels).reverse()) {
      levels.append(element("li", "", `${points} pts. ${text}`));
    }
    scoring.append(element("summary", "", "Scoring guide"), levels);
    const label = element("label", "override", "Override");
    const select = element("select");
    select.setAttribute("aria-label", `Override score for ${criterion.title}`);
    select.disabled = Boolean(current.final_grade);
    select.append(new Option(proposal.points === null ? "Leave pending" : "Use proposal", ""));
    for (let points = 0; points <= max; points++) select.append(new Option(`${points} / ${max}`, String(points)));
    const score = Object.hasOwn(changes(), criterion.id) ? changes()[criterion.id] : current.overrides[criterion.id];
    select.value = score ?? "";
    select.addEventListener("change", () => {
      const updates = {...changes()};
      const value = select.value === "" ? null : Number(select.value);
      if (value === (current.overrides[criterion.id] ?? null)) delete updates[criterion.id];
      else updates[criterion.id] = value;
      drafts.set(current.id, updates);
      byId("save-status").textContent = Object.keys(updates).length ? "Unsaved changes" : "";
      updateSummary();
    });
    label.append(select);
    article.append(top, element("p", "description", criterion.description),
      element("p", "proposed", proposal.points === null ? `Score pending / ${max}` : `${proposal.points}/${max} proposed`),
      element("p", "", proposal.reason));
    if (support.children.length) article.append(support);
    article.append(scoring, label);
    list.append(article);
  }
  updateSummary();
}

byId("save").addEventListener("click", async () => {
  const id = current.id;
  const submitted = {...changes()};
  saving = true;
  for (const select of byId("criteria").querySelectorAll("select")) select.disabled = true;
  updateSummary();
  try {
    const result = await api(`/api/jobs/${id}/scores`, {
      method: "PATCH", headers: {"Content-Type": "application/json"}, body: JSON.stringify(submitted),
    });
    drafts.delete(id);
    if (id === selectedId && id === current.id) {
      current = result;
      renderRubric();
      byId("save-status").textContent = "Overrides saved.";
    }
  } catch (error) {
    if (id === current.id) byId("save-status").textContent = error.message;
  } finally {
    saving = false;
    for (const select of byId("criteria").querySelectorAll("select")) select.disabled = false;
    if (current.status === "ready") updateSummary();
  }
});

for (const kind of ["speech", "frame"]) {
  byId(`${kind}-tab`).addEventListener("click", () => {
    view = kind;
    renderEvidence();
  });
}

function setRecordingSource(isLink) {
  byId("link-option").setAttribute("aria-pressed", String(isLink));
  byId("file-option").setAttribute("aria-pressed", String(!isLink));
  const link = form.elements.video_url;
  const file = form.elements.recording;
  byId("link-field").hidden = link.disabled = file.required = !isLink;
  byId("file-field").hidden = file.disabled = link.required = isLink;
  byId("upload-status").textContent = "";
}

byId("link-option").addEventListener("click", () => {
  setRecordingSource(true);
  form.elements.video_url.focus();
});
byId("file-option").addEventListener("click", () => {
  setRecordingSource(false);
  form.elements.recording.focus();
});
const loadSingleAssignment = connectAssignment(form);
byId("add").addEventListener("click", () => {
  dialog.showModal();
  if (!form.elements.tasks.value) loadSingleAssignment();
});
for (const id of ["close", "cancel"]) byId(id).addEventListener("click", () => dialog.close());
dialog.addEventListener("cancel", event => {
  if (byId("submit").disabled) event.preventDefault();
});

form.addEventListener("submit", async event => {
  event.preventDefault();
  const status = byId("upload-status");
  const controls = ["submit", "cancel", "close"].map(byId);
  for (const control of controls) control.disabled = true;
  status.textContent = form.elements.video_url.disabled ? "Uploading recording…" : "Adding recording link…";
  try {
    const job = await api("/api/jobs", {method: "POST", body: new FormData(form)});
    dialog.close();
    form.reset();
    setRecordingSource(true);
    form.querySelector("details").open = false;
    if (showingBatch) {
      location.href = `?job=${encodeURIComponent(job.id)}`;
      return;
    }
    await refreshQueue();
    await select(job.id);
  } catch (error) {
    status.textContent = error.message;
    if (!dialog.open) notice(error.message);
  } finally {
    for (const control of controls) control.disabled = false;
  }
});

async function poll() {
  try {
    await refreshQueue();
    if (!showingBatch && !selectedId && jobs.length) await select(pageParameters.get("job") || jobs[0].id);
    if (current && current.id === selectedId && ["queued", "processing"].includes(current.status)) {
      const id = selectedId;
      const result = await api(`/api/jobs/${id}`);
      if (id === selectedId) renderJob(result, result.status === "ready");
    }
  } catch (error) {
    notice(error.message);
  } finally {
    setTimeout(poll, 2000);
  }
}

byId("workspace").hidden = showingBatch;
byId("batch-workspace").hidden = !showingBatch;
byId(pageParameters.has("batch") ? "weekly-tab" : "recordings-tab").setAttribute("aria-current", "page");
if (!showingBatch && pageParameters.has("batch")) {
  const back = byId("back-to-batch");
  back.href = `?batch=${encodeURIComponent(pageParameters.get("batch"))}`;
  back.hidden = false;
}
poll();
