"use strict";

if (showingBatch) {
  const batchParameter = pageParameters.get("batch");
  const newBatch = batchParameter === "new" || !batchParameter;
  const batchForm = byId("batch-form");
  const inputRows = byId("batch-input-rows");
  const pasteField = batchForm.elements.rows;
  const archiveField = batchForm.elements.archive;
  const addRowButton = byId("batch-add-row");
  const urlFor = (batch, job) => `?${new URLSearchParams(job ? {batch, job} : {batch})}`;
  let maxRows = 25;
  let entryMethod = "rows";
  let submissionType = "recording";
  let submissionId;
  let previousHistory;
  let previousDetail;
  let refreshRequest = 0;
  const pendingActions = new Set();
  const pastedYouTubeHost = new RegExp(String.raw`^(.+?(?:[\t,][ \t]*| +)"?)(${bareYouTubeHost})(?=[/?#])`, "i");

  byId("new-batch").hidden = !newBatch;
  byId("batch-detail").hidden = newBatch;

  function updateRowLabels() {
    const count = inputRows.children.length;
    Array.from(inputRows.children).forEach((row, index) => {
      const number = index + 1;
      row.querySelector(".student-name").setAttribute("aria-label", `Student first name, row ${number}`);
      row.querySelector(".student-link").setAttribute("aria-label", `YouTube link, row ${number}`);
      const remove = row.querySelector(".batch-remove-row");
      remove.setAttribute("aria-label", `Remove row ${number}`);
      remove.disabled = count === 1;
    });
    addRowButton.disabled = count >= maxRows;
    byId("batch-row-count").textContent = `${count} of ${maxRows} rows`;
  }

  function addInputRow(focus = false) {
    if (inputRows.children.length >= maxRows) return;
    const row = byId("batch-row-template").content.firstElementChild.cloneNode(true);
    const name = row.querySelector(".student-name");
    const link = row.querySelector(".student-link");
    const remove = row.querySelector(".batch-remove-row");
    row.addEventListener("input", () => {
      name.required = Boolean(link.value.trim());
      link.required = Boolean(name.value.trim());
    });
    remove.addEventListener("click", () => {
      const adjacent = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      updateRowLabels();
      adjacent.querySelector(".student-name").focus();
    });
    inputRows.append(row);
    updateRowLabels();
    if (focus) name.focus();
  }

  function chooseEntryMethod(method) {
    entryMethod = method;
    const paste = method === "paste";
    const canvas = method === "canvas";
    byId("batch-form-option").setAttribute("aria-pressed", String(method === "rows"));
    byId("batch-paste-option").setAttribute("aria-pressed", String(paste));
    byId("batch-canvas-option").setAttribute("aria-pressed", String(canvas));
    byId("batch-row-entry").hidden = method !== "rows";
    byId("batch-paste-entry").hidden = !paste;
    byId("batch-canvas-entry").hidden = !canvas;
    pasteField.disabled = !paste;
    pasteField.required = paste;
    archiveField.disabled = !canvas;
    archiveField.required = canvas;
    for (const input of inputRows.querySelectorAll("input")) input.disabled = method !== "rows";
  }

  if (newBatch) {
    connectAssignment(batchForm, type => {
      submissionType = type;
      const screenshots = type === "screenshots";
      byId("batch-form-option").hidden = screenshots;
      byId("batch-paste-option").hidden = screenshots;
      if (screenshots) chooseEntryMethod("canvas");
      byId("canvas-zip-help").textContent = screenshots
        ? "Select the Canvas ZIP for Week 1. Included PNG and JPEG files go to the grader. Embedded images missing from the ZIP are flagged for review."
        : "Choose the ZIP from Canvas Download Submissions. Student names and Canvas IDs are saved to your roster.";
    })();
    for (let index = 0; index < 5; index++) addInputRow();
    addRowButton.addEventListener("click", () => addInputRow(true));
    byId("batch-form-option").addEventListener("click", () => {
      chooseEntryMethod("rows");
      inputRows.querySelector(".student-name").focus();
    });
    byId("batch-paste-option").addEventListener("click", () => {
      chooseEntryMethod("paste");
      pasteField.focus();
    });
    byId("batch-canvas-option").addEventListener("click", () => {
      chooseEntryMethod("canvas");
      archiveField.focus();
    });
    archiveField.addEventListener("change", () => { submissionId = undefined; });
    if (pageParameters.get("source") === "canvas") chooseEntryMethod("canvas");
  }

  function renderHistory(batches) {
    const history = byId("batch-history");
    history.replaceChildren();
    if (!batches.length) history.append(element("p", "empty", "Your batches will appear here."));
    for (const batch of batches) {
      const link = element("a", "batch-history-link");
      const finished = batch.ready + batch.failed;
      link.href = urlFor(batch.id);
      if (batch.id === batchParameter) link.setAttribute("aria-current", "page");
      link.append(element("strong", "", `Week ${batch.week}`),
        element("span", "", `${finished} of ${batch.total} processed`));
      history.append(link);
    }
  }

  function post(path, body) {
    return api(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  }

  async function runRowAction(button, id, name, action, changesBatch) {
    if (pendingActions.has(id)) return;
    pendingActions.add(id);
    button.disabled = true;
    const status = byId("batch-action-status");
    status.textContent = changesBatch ? `Updating ${name}…` : `Copying feedback for ${name}…`;
    try {
      const message = await action();
      if (changesBatch) await refreshBatch();
      status.textContent = message;
    } catch (error) {
      status.textContent = `${name}. ${error.message}`;
    } finally {
      pendingActions.delete(id);
      const row = byId(`batch-row-${id}`);
      for (const control of row?.querySelectorAll("button:not([data-unavailable])") || []) control.disabled = false;
    }
  }

  async function copyFinalFeedback(id, name) {
    const {feedback} = await api(`/api/jobs/${id}/final-feedback`);
    const text = withDisclosure(feedback);
    try {
      await navigator.clipboard.writeText(text);
      return `Copied feedback for ${name}.`;
    } catch {
      const dialog = byId("batch-feedback-dialog");
      const field = byId("batch-feedback-text");
      field.value = text;
      if (!dialog.open) dialog.showModal();
      field.focus();
      field.select();
      return `Selected feedback for ${name}.`;
    }
  }

  async function quickFinalize(row, displayName) {
    const job = await api(`/api/jobs/${row.id}`);
    if (job.final_grade) return `Finalized ${displayName} at ${job.final_grade.total}.`;
    const sections = rubricSections(job);
    const total = sections.reduce((sum, section) => sum + (section.points ?? 0), 0);
    if (!job.quick_finalize_version || total !== row.quick_total) {
      await refreshBatch();
      throw new Error("The grading results changed. Check the updated row and try again.");
    }
    const max = sections.reduce((sum, section) => sum + section.maximum, 0);
    const result = await post(`/api/jobs/${row.id}/quick-finalize`, {
      version: job.quick_finalize_version,
      student_name: displayName,
      feedback: suggestedFeedback(job, sections, total, max, false),
    });
    const grade = result.final_grade;
    const message = `Finalized ${displayName} at ${grade.total}/${grade.possible}.`;
    return result.media_removed ? message : `${message} Media removal will retry when the grader restarts.`;
  }

  function renderBatch(batch) {
    byId("batch-title").textContent = `Week ${batch.week}`;
    byId("detail-assignment").textContent = batch.assignment;
    const finished = batch.ready + batch.failed;
    const submitted = batch.canvas_submitted || 0;
    const finalized = batch.finalized - submitted;
    const details = [`${finished} of ${batch.total} processed`, `${batch.ready - batch.finalized} ready for review`];
    if (finalized) details.push(`${finalized} finalized`);
    if (submitted) details.push(`${submitted} submitted to Canvas`);
    if (batch.failed) details.push(`${batch.failed} failed`);
    byId("batch-counts").textContent = details.join(" · ");
    byId("batch-progress").max = batch.total;
    byId("batch-progress").value = finished;
    byId("batch-email-status").textContent = batch.email_sent ? "Completion email sent."
      : !batch.notify ? "Email notifications are unavailable for this account."
      : finished === batch.total ? "Completion email pending." : "You’ll receive an email when the batch finishes.";
    byId("batch-roster-status").hidden = !batch.canvas_import || batch.rows.every(row =>
      row.student_name || canvasDisplayName(batch.id, row.canvas_row, ""),
    );
    const list = byId("batch-rows");
    const focusedRow = list.contains(document.activeElement) ? document.activeElement.closest("tr")?.id : "";
    list.replaceChildren();
    for (const row of batchRowsInReviewOrder(batch.rows)) {
      const tr = element("tr");
      tr.id = `batch-row-${row.id}`;
      const studentName = row.student_name || canvasDisplayName(batch.id, row.canvas_row, "");
      const displayName = studentName || row.name;
      const name = element("th", "", displayName);
      name.scope = "row";
      const state = element("td");
      state.append(batchStatusBadge(row, row.status, row.needs_review, row.message));
      const message = row.policy_reason || (row.status === "error" ? row.message : "");
      if (message) state.append(element("p", "field-help", message));
      const total = row.final_total ?? row.quick_total ?? row.proposed;
      const score = total === null ? "—" : `${total}/${batch.max_points}`;
      const points = element("td", "batch-score", score);
      const action = element("td");
      const buttons = element("div", "batch-actions");
      function addAction(label, execute, {changesBatch = true, unavailable = false} = {}) {
        const button = element("button", "button secondary", label);
        button.type = "button";
        button.disabled = unavailable || pendingActions.has(row.id);
        if (unavailable) {
          button.dataset.unavailable = "";
          button.title = "No feedback was saved with this grade.";
        }
        button.setAttribute("aria-label", `${label} for ${displayName}`);
        button.addEventListener("click", () => runRowAction(button, row.id, displayName, execute, changesBatch));
        buttons.append(button);
      }
      if (row.status === "ready") {
        const review = element("a", "button secondary batch-link", row.final_total == null ? "Review" : "View");
        review.href = urlFor(batch.id, row.id);
        review.setAttribute("aria-label", `${review.textContent} ${displayName}`);
        buttons.append(review);
        if (row.final_total != null) {
          addAction("Copy feedback", () => copyFinalFeedback(row.id, displayName), {
            changesBatch: false, unavailable: !row.has_feedback,
          });
          const submitted = !row.canvas_submitted_at;
          addAction(submitted ? "Mark submitted to Canvas" : "Undo Canvas status", async () => {
            await post(`/api/jobs/${row.id}/canvas-submission`, {submitted});
            return submitted ? `Marked ${displayName} as submitted to Canvas.` : `Cleared the Canvas status for ${displayName}.`;
          });
        } else if (row.quick_total != null && (studentName || row.canvas_row == null)) {
          addAction("Finalize", () => quickFinalize(row, displayName));
        }
      } else if (row.status === "error" && row.can_retry !== false) {
        addAction("Retry", async () => {
          await api(`/api/batches/${batchParameter}/jobs/${row.id}/retry`, {method: "POST"});
          return `Queued ${displayName} for another attempt.`;
        });
      }
      action.append(buttons);
      tr.append(name, state, points, action);
      list.append(tr);
    }
    if (focusedRow) byId(focusedRow)?.querySelector("a, button:not(:disabled)")?.focus({preventScroll: true});
  }

  async function refreshBatch() {
    const request = ++refreshRequest;
    const [state, batch] = await Promise.all([
      api("/api/batches"), newBatch ? null : api(`/api/batches/${encodeURIComponent(batchParameter)}`),
    ]);
    if (request !== refreshRequest) return;
    if (newBatch && maxRows !== state.max_rows) {
      maxRows = state.max_rows;
      updateRowLabels();
    }
    const jsonHistory = JSON.stringify(state.batches);
    if (jsonHistory !== previousHistory) renderHistory(state.batches);
    previousHistory = jsonHistory;

    byId("batch-assignment").textContent = `${state.rubric.course} / 60-point weekly assignments`;
    byId("batch-email-help").textContent = state.notify
      ? "You can close this tab after starting the batch. Keep the grading workstation awake and signed in."
      : "Email notifications are unavailable for this account.";

    if (batch) {
      const jsonDetail = JSON.stringify(batch);
      if (jsonDetail !== previousDetail) renderBatch(batch);
      previousDetail = jsonDetail;
    }
  }

  batchForm.addEventListener("submit", async event => {
    event.preventDefault();
    const button = byId("start-batch");
    const status = byId("batch-submit-status");
    button.disabled = true;
    status.textContent = "Starting batch…";
    const id = submissionId ||= crypto.randomUUID().replaceAll("-", "");
    try {
      const assignment = batchForm.elements.assignment.value;
      const tasks = batchForm.elements.tasks.value;
      const version_label = batchForm.elements.version_label.value;
      const week = Number(batchForm.elements.week.value);
      let batch;
      if (entryMethod === "canvas") {
        status.textContent = "Reading Canvas submissions…";
        const submissions = await readCanvasArchive(archiveField.files[0], submissionType);
        saveCanvasNames(id, submissions.map(entry => entry.name));
        status.textContent = `Queuing ${submissions.length} submissions…`;
        batch = await api("/api/batches/canvas", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({id, week, assignment, tasks, version_label,
            rows: submissions.map(entry => entry.recording),
            roster: submissions.map(entry => entry.canvasId ? {id: entry.canvasId, name: entry.name} : null),
          }),
        });
      } else {
        const rows = entryMethod === "paste"
          ? pasteField.value.split("\n").map(line => line.replace(
            pastedYouTubeHost, (_, prefix, host) => prefix + normalizeYouTubeLink(host),
          )).join("\n")
          : Array.from(inputRows.children, row => ({
            name: row.querySelector(".student-name").value,
            link: normalizeYouTubeLink(row.querySelector(".student-link").value.trim()),
          }));
        batch = await api("/api/batches", {
          method: "POST", headers: {"Content-Type": "application/json"},
          body: JSON.stringify({id, week, rows, assignment, tasks, version_label}),
        });
      }
      location.href = urlFor(batch.id);
    } catch (error) {
      status.textContent = error.message;
      button.disabled = false;
    }
  });

  async function pollBatch() {
    const error = byId("batch-notice");
    try {
      await refreshBatch();
      error.hidden = true;
    } catch (reason) {
      error.textContent = reason.message;
      error.hidden = false;
    } finally {
      setTimeout(pollBatch, 4000);
    }
  }

  pollBatch();
}
