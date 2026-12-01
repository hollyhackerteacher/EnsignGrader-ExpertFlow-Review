"use strict";

function batchRowsInReviewOrder(rows) {
  const rank = row => row.canvas_submitted_at ? 2 : row.final_total != null ? 1 : 0;
  return [...rows].sort((a, b) => rank(a) - rank(b));
}

function batchStatusBadge(row, status, needsReview, detail) {
  const key = row.canvas_submitted_at ? "submitted" : row.final_total != null ? "finalized"
    : status === "ready" && needsReview ? "manual" : status;
  const labels = {
    submitted: "Submitted to Canvas",
    finalized: "Finalized",
    ready: "Ready for review",
    manual: "Needs manual review",
    error: "Error",
    processing: "Grading",
    queued: "Queued",
  };
  const badge = document.createElement("span");
  badge.className = "batch-status-badge";
  badge.dataset.state = key;
  badge.textContent = key === "processing" && detail ? detail : labels[key] || labels.queued;
  return badge;
}
