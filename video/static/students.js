"use strict";

const get = id => document.getElementById(id);
const query = new URLSearchParams(location.search);
let students = [];
let grades = [];
let selected = query.get("student");
let openGrade = query.get("grade");
let activeBook = query.get("gradebook");
let book;
let bookGeneration = 0;
let gradebooks = [];
const dateLabel = value => new Date(typeof value === "number" ? value * 1000 : value).toLocaleString(
  undefined, {dateStyle: "medium", timeStyle: "short"},
);
const gradeKey = grade => `${grade.type}-${grade.id}`;

function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
}

async function request(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const detail = response.headers.get("content-type")?.includes("application/json")
      ? (await response.json()).error : await response.text();
    throw new Error(detail || "Could not load the report.");
  }
  return response.json();
}

function urlFor(student, grade) {
  const params = new URLSearchParams();
  if (student) params.set("student", student);
  if (grade) params.set("grade", grade);
  if (activeBook) params.set("gradebook", activeBook);
  return `?${params}`;
}

function chooseStudent(id) {
  selected = id;
  openGrade = null;
  history.pushState(null, "", urlFor(selected));
  render();
}

function renderRoster() {
  const search = get("roster-search").value.trim().toLowerCase();
  const filtered = students.filter(student => (!book || Object.hasOwn(book.people, student.id))
    && studentLabel(student).toLowerCase().includes(search));
  const list = get("student-list");
  list.replaceChildren();
  for (const student of filtered) {
    const link = node("a", studentLabel(student));
    link.href = urlFor(student.id);
    if (student.id === selected) link.setAttribute("aria-current", "page");
    link.addEventListener("click", event => {
      if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      chooseStudent(student.id);
    });
    list.append(link);
  }
  if (!filtered.length) list.append(node("p", students.length ? "No students match." : "Your roster is empty.", "empty"));
}

function gradeRecord(grade) {
  const record = node("details", undefined, "grade-record");
  const summary = node("summary");
  const title = node("span", grade.assignment);
  title.append(node("small", [grade.week ? `Week ${grade.week}` : "", dateLabel(grade.finalized_at)].filter(Boolean).join(" / "), "grade-meta"));
  summary.append(title, node("strong", `${grade.total}/${grade.possible}`));
  const body = node("div", undefined, "grade-breakdown");
  if (grade.assignment_revision) {
    body.append(node("p", `Assignment version ${grade.assignment_revision.label} / ${grade.assignment_revision.id}`));
  }
  if (grade.summary) body.append(node("p", grade.summary));
  const criteria = node("dl");
  for (const area of grade.criteria) {
    criteria.append(node("dt", `${area.name} · ${area.points ?? "Pending"}/${area.possible ?? "—"}`));
    if (area.recommended != null && area.recommended !== area.points) {
      criteria.append(node("dd", `Proposed ${area.recommended} points`));
    }
    if (area.reason) criteria.append(node("dd", area.reason));
    if (area.timestamps?.length) {
      const times = [...new Set(area.timestamps.map(seconds => {
        const time = Math.floor(seconds);
        return `${Math.floor(time / 60)}:${String(time % 60).padStart(2, "0")}`;
      }))];
      criteria.append(node("dd", `Cited timestamps ${times.join(", ")}`));
    }
  }
  body.append(criteria);
  if (grade.note) body.append(node("h3", "Instructor notes"), node("p", grade.note));
  if (grade.feedback) body.append(node("h3", "Student feedback"), node("p", grade.feedback));
  if (grade.type === "prove") {
    const link = node("a", "Open Prove review");
    const params = new URLSearchParams({job: grade.id});
    if (grade.batch_id) params.set("batch", grade.batch_id);
    link.href = `./?${params}`;
    body.append(link);
  }
  record.append(summary, body);
  record.open = gradeKey(grade) === openGrade;
  summary.addEventListener("click", () => {
    openGrade = record.open ? null : gradeKey(grade);
    history.replaceState(null, "", urlFor(selected, openGrade));
  });
  return record;
}

function render() {
  renderRoster();
  const student = students.find(item => item.id === selected);
  get("student-profile").hidden = !student;
  get("back-check-ins").hidden = !book;
  get("choose-student").hidden = Boolean(student || book);
  showGradebookOverview(get("gradebook-overview"), student ? null : book,
    new Map(students.map(student => [student.id, student.name])), chooseStudent);
  const linked = grades.filter(grade => grade.student_id === selected);
  const reviewTypes = new Set(linked.map(grade => grade.type));
  showGradebookStudent(get("canvas-student"), book, selected, reviewTypes);
  if (student) {
    get("student-name").textContent = student.name;
    get("student-identifier").textContent = student.identifier;
    const scores = get("student-scores");
    scores.replaceChildren();
    const hasCanvasHistory = Boolean(book?.people[selected]);
    scores.hidden = hasCanvasHistory && linked.length === 0;
    for (const [type, name] of [["ponder", "Ponder assignments"], ["prove", "Prove assignments"]]) {
      const collection = linked.filter(grade => grade.type === type);
      if (hasCanvasHistory && !collection.length) continue;
      const section = node("section", undefined, "score-group");
      section.append(node("h3", name));
      if (!collection.length) section.append(node("p", "No finalized grades yet.", "empty"));
      for (const grade of collection) section.append(gradeRecord(grade));
      scores.append(section);
    }
  }

}

get("roster-search").addEventListener("input", renderRoster);
get("back-check-ins").addEventListener("click", () => chooseStudent(null));
window.addEventListener("popstate", () => {
  const params = new URLSearchParams(location.search);
  selected = params.get("student");
  openGrade = params.get("grade");
  openGradebook(params.get("gradebook") || "all");
});
get("new-student").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.target;
  const button = form.querySelector("button");
  button.disabled = true;
  try {
    const student = await request("./api/students", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(Object.fromEntries(new FormData(form)))});
    students.push(student);
    students.sort((a, b) => a.name.localeCompare(b.name));
    if (book && !Object.hasOwn(book.people, student.id)) {
      book = undefined;
      activeBook = "all";
      get("gradebook-select").value = "";
    }
    selected = student.id;
    openGrade = null;
    history.pushState(null, "", urlFor(selected));
    form.reset();
    get("student-add-status").textContent = "Student added.";
    render();
  } catch (error) {
    get("student-add-status").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function populateGradebooks() {
  const options = gradebooks.map(item => new Option(`${item.term} / ${item.sections.join(", ")}`, item.id));
  get("gradebook-select").replaceChildren(new Option("All roster / Grader reviews", ""), ...options);
  get("gradebook-select").value = activeBook === "all" ? "" : activeBook || "";
  get("gradebook-terms").replaceChildren(...[...new Set(gradebooks.map(item => item.term))].map(term => new Option(term)));
}

async function openGradebook(id, navigate = false) {
  const generation = ++bookGeneration;
  activeBook = id || "all";
  get("gradebook-select").value = activeBook === "all" ? "" : activeBook;
  get("gradebook-form").elements.term.value = gradebooks.find(item => item.id === id)?.term || "";
  try {
    const data = activeBook === "all" ? undefined : await request(`./api/gradebooks/${encodeURIComponent(id)}`);
    if (generation !== bookGeneration) return;
    book = data;
    if (book && !Object.hasOwn(book.people, selected)) {
      selected = null;
      openGrade = null;
    }
    if (navigate) history.pushState(null, "", urlFor(selected, openGrade));
    render();
  } catch (error) {
    if (generation === bookGeneration) get("gradebook-status").textContent = error.message;
  }
}

get("gradebook-select").addEventListener("change", event => {
  get("gradebook-status").textContent = "";
  openGradebook(event.target.value, true);
});

get("gradebook-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const csv = form.elements.csv.files[0];
  const term = form.elements.term.value.trim();
  const button = form.querySelector("button");
  const status = get("gradebook-status");
  if (!csv || csv.size > 4 * 1024 ** 2 || !/\.csv$/i.test(csv.name)) {
    status.textContent = "Choose a Canvas gradebook CSV up to 4 MB.";
    return;
  }
  if (!term || term.length > 80) {
    status.textContent = "Enter a semester such as Fall 2026 Block 2.";
    return;
  }
  button.disabled = true;
  status.textContent = "Reading gradebook…";
  try {
    const result = await request("./api/gradebooks", {
      method: "POST", headers: {"Content-Type": "application/octet-stream", "X-Ensign-Term": encodeURIComponent(term)}, body: csv,
    });
    const [roster, inventory] = await Promise.all([request("./api/students"), request("./api/gradebooks")]);
    students = roster.students;
    gradebooks = inventory.gradebooks;
    activeBook = result.id;
    populateGradebooks();
    await openGradebook(result.id, true);
    form.elements.csv.value = "";
    get("gradebook-upload").open = false;
    status.textContent = result.unchanged ? "This gradebook is already up to date." : `Imported grades for ${result.students} students.`;
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

async function load() {
  const [roster, prove, ponder, inventory] = await Promise.allSettled([
    request("./api/students"), request("./api/prove-grades"), request("/api/student-grades"), request("./api/gradebooks"),
  ]);
  if (roster.status === "fulfilled") students = roster.value.students;
  grades = [prove, ponder].flatMap(result => result.status === "fulfilled" ? result.value.grades : []);
  const errors = [];
  if (roster.status === "rejected") errors.push("Roster unavailable.");
  if (prove.status === "rejected") errors.push("Prove grades unavailable.");
  if (ponder.status === "rejected") errors.push("Ponder grades unavailable.");
  if (inventory.status === "fulfilled") gradebooks = inventory.value.gradebooks;
  else errors.push("Canvas gradebooks unavailable.");
  get("roster-status").textContent = errors.join(" ");
  activeBook ||= selected ? "all" : gradebooks[0]?.id || "all";
  populateGradebooks();
  await openGradebook(activeBook);
}
load();
