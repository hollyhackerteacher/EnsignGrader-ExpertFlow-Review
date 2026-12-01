"use strict";

const disclosure = "AI was used to assist with reviewing this submission for grading. Final grading decisions and scores are made by the professor.";
const fixtures = {
  video: {
    label: "Video / Prove",
    title: "Verify a lab web service",
    criteria: [
      ["Completion of required tasks", 15],
      ["Recording requirements", 15],
      ["Voiceover requirements", 15],
      ["Communication of technical concepts", 15],
    ],
    rows: [
      {
        name: "Demo student A",
        proposed: [15, 15, 15, 15],
        reasons: [
          "The terminal shows a successful request and HTTP 200 response.",
          "The terminal and response stay visible during the demonstration.",
          "The narration explains the purpose of the check.",
          "The explanation connects the response code to a working service.",
        ],
        feedback: "You verified that the lab service was responding and explained what the HTTP 200 response showed.",
      },
      {
        name: "Demo student B",
        proposed: [15, 15, 15, 12],
        reasons: [
          "The terminal shows the required service check.",
          "The recording keeps the command and output visible.",
          "The narration identifies the command and its result.",
          "The explanation could distinguish an HTTP response from a successful connection.",
        ],
        feedback: "You demonstrated a working service. Explain what the HTTP response tells you about the application as well as the connection.",
        state: "finalized",
      },
    ],
  },
  ponder: {
    label: "Written / Ponder",
    title: "Reflect on a troubleshooting process",
    criteria: [
      ["Life experience reflection", 10],
      ["Connection between spiritual and technical concepts", 15],
      ["Depth of exploration", 15],
    ],
    rows: [
      {
        name: "Demo student C",
        proposed: [9, 12, 11],
        reasons: [
          "The reflection describes a personal lab experience and a specific action.",
          "It connects patience and asking for help to testing one change at a time.",
          "It explains the outcome and could develop another application of the lesson.",
        ],
        feedback: "You connected a specific troubleshooting practice to patience and asking for help. Add a second situation where you could use the same approach.",
        evidence: [
          "When my lab service stopped responding, I changed two settings at once and could not tell what helped. I reset them and checked one thing at a time. The service answered after I corrected the port.",
          "That taught me to slow down and pay attention to the result of each action. I can apply the same patience when I seek spiritual guidance and ask someone for help instead of rushing to a conclusion.",
        ],
      },
    ],
  },
};
const timestamps = [
  [0, "Verify the lab workstation name."],
  [10, "Send a request to the lab web server."],
  [16, "Check the HTTP 200 response in the terminal."],
  [22, "Listen to the explanation of the response code."],
];
const states = {ready: "Ready for review", finalized: "Finalized", submitted: "Submitted to Canvas"};
const rank = {ready: 0, finalized: 1, submitted: 2};
const byId = id => document.getElementById(id);
const video = byId("video");
const feedback = byId("feedback");
let workspace;
let mode = "video";
let selected;

function element(tag, text) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  return node;
}

function reset() {
  video.pause();
  video.currentTime = 0;
  workspace = structuredClone(fixtures);
  for (const group of Object.values(workspace)) {
    for (const row of group.rows) {
      row.scores = [...row.proposed];
      row.state ||= "ready";
    }
  }
  mode = "video";
  selected = workspace.video.rows[0];
  render();
}

function renderQueue() {
  const rows = workspace[mode].rows;
  byId("queue-count").textContent = rows.filter(row => row.state === "ready").length + " to review";
  const queue = byId("queue");
  queue.replaceChildren();
  for (const row of [...rows].sort((a, b) => rank[a.state] - rank[b.state])) {
    const item = element("li");
    const button = element("button");
    button.type = "button";
    if (selected === row) button.setAttribute("aria-current", "true");
    const name = element("span", row.name);
    name.className = "name";
    const status = element("span", states[row.state]);
    status.className = "state";
    status.dataset.state = row.state;
    button.append(name, status);
    button.addEventListener("click", () => {
      video.pause();
      selected = row;
      render();
      queue.querySelector('[aria-current="true"]').focus();
    });
    item.append(button);
    queue.append(item);
  }
}

function renderTotal() {
  const possible = workspace[mode].criteria.reduce((total, [, max]) => total + max, 0);
  const pending = selected.scores.some(score => score === null);
  const total = selected.scores.reduce((sum, score) => sum + (score ?? 0), 0);
  byId("total").textContent = pending ? "– / " + possible : total + " / " + possible;
  const edited = selected.scores.some((score, index) => score !== selected.proposed[index]);
  byId("score-label").textContent = selected.state !== "ready" ? "Final score" : edited ? "With overrides" : "Proposed score";
}

function renderRubric() {
  const list = byId("rubric");
  list.replaceChildren();
  workspace[mode].criteria.forEach(([name, max], index) => {
    const item = element("li");
    const field = element(selected.state === "ready" ? "label" : "div");
    field.className = "criterion";
    const score = element("span");
    score.className = "criterion-score";
    if (selected.state === "ready") {
      const input = element("input");
      input.type = "number";
      input.min = 0;
      input.max = max;
      input.required = true;
      input.value = selected.scores[index] ?? "";
      input.setAttribute("aria-label", name + " points out of " + max);
      input.addEventListener("input", () => {
        selected.scores[index] = input.validity.valid ? input.valueAsNumber : null;
        renderTotal();
      });
      score.append(input, " / " + max);
    } else {
      score.textContent = selected.scores[index] + " / " + max;
    }
    field.append(element("span", name), score);
    item.append(field, element("p", selected.reasons[index] + " Proposed " + selected.proposed[index] + "/" + max + "."));
    list.append(item);
  });
}

function render() {
  const group = workspace[mode];
  for (const tab of document.querySelectorAll("[data-mode]")) {
    tab.setAttribute("aria-pressed", String(tab.dataset.mode === mode));
  }
  byId("assignment-type").textContent = group.label + "  /  " + selected.name;
  byId("assignment-title").textContent = group.title;
  byId("recording").hidden = mode !== "video";
  byId("reflection").hidden = mode !== "ponder";
  byId("reflection").replaceChildren(...(selected.evidence || []).map(paragraph => element("p", paragraph)));
  const isReady = selected.state === "ready";
  feedback.value = selected.feedback;
  feedback.readOnly = !isReady;
  byId("finalize").hidden = !isReady;
  byId("copy").hidden = isReady;
  byId("canvas").hidden = isReady;
  byId("canvas").textContent = selected.state === "submitted" ? "Undo Canvas status" : "Mark submitted to Canvas";
  byId("notice").textContent = "";
  byId("disclosure").hidden = false;
  renderQueue();
  renderRubric();
  renderTotal();
}

for (const button of document.querySelectorAll("[data-mode]")) {
  button.addEventListener("click", () => {
    if (mode === button.dataset.mode) return;
    video.pause();
    mode = button.dataset.mode;
    selected = workspace[mode].rows.find(row => row.state === "ready") || workspace[mode].rows[0];
    render();
  });
}

for (const [start, reason] of timestamps) {
  const item = element("li");
  const stamp = element("button", "0:" + String(start).padStart(2, "0"));
  stamp.type = "button";
  stamp.disabled = true;
  stamp.setAttribute("aria-label", "Jump to " + stamp.textContent);
  stamp.addEventListener("click", () => {
    video.currentTime = start;
    video.play().catch(() => {});
  });
  item.append(stamp, element("span", reason));
  byId("timestamps").append(item);
}

video.addEventListener("loadedmetadata", () => {
  for (const stamp of byId("timestamps").querySelectorAll("button")) stamp.disabled = false;
}, {once: true});

// Buffer the small fixture so timestamp jumps also work on servers without byte-range support.
fetch(video.dataset.clip).then(response => {
  if (!response.ok) throw new Error("Sample recording unavailable");
  return response.blob();
}).then(clip => {
  video.src = URL.createObjectURL(clip);
}).catch(() => {
  video.src = video.dataset.clip;
});

feedback.addEventListener("input", () => { selected.feedback = feedback.value; });
byId("review-form").addEventListener("submit", event => {
  event.preventDefault();
  if (selected.state !== "ready") return;
  selected.state = "finalized";
  render();
  byId("copy").focus();
  byId("notice").textContent = "Grade finalized in the demo.";
});
byId("copy").addEventListener("click", async () => {
  const row = selected;
  const text = [row.feedback.replaceAll(disclosure, "").trim(), disclosure].filter(Boolean).join("\n\n");
  try {
    await navigator.clipboard.writeText(text);
    if (row === selected) byId("notice").textContent = "Feedback copied.";
  } catch {
    if (row !== selected) return;
    feedback.value = text;
    byId("disclosure").hidden = true;
    feedback.focus();
    feedback.select();
    byId("notice").textContent = "Feedback selected. Press Ctrl+C or Command+C to copy.";
  }
});
byId("canvas").addEventListener("click", () => {
  selected.state = selected.state === "submitted" ? "finalized" : "submitted";
  render();
  byId("notice").textContent = selected.state === "submitted" ? "Marked as submitted in the demo." : "Canvas status cleared.";
});
byId("reset").addEventListener("click", reset);
byId("disclosure").textContent = disclosure;
reset();
