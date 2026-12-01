"use strict";

const displayNumber = number => Number.isFinite(number) ? String(Number(number.toFixed(2))) : "—";

function flagged(signals) {
  return signals.below_current || signals.declined || signals.missing_or_zero.length || signals.low.length >= 2;
}

function signalLabels(signals) {
  const labels = [];
  if (signals.below_current) labels.push(`Current score ${displayNumber(signals.current)}%`);
  if (signals.declined) labels.push(`Down ${displayNumber(-signals.change)} points since last import`);
  if (signals.missing_or_zero.length) labels.push(`${signals.missing_or_zero.length} missing or zero`);
  if (signals.low.length >= 2) labels.push(`${signals.low.length} low assignment scores`);
  return labels;
}

function showGradebookOverview(container, book, nameById, choose) {
  container.replaceChildren();
  container.hidden = !book;
  if (!book) return;
  const people = Object.entries(book.people).filter(([, person]) => flagged(person.signals));
  people.sort(([, a], [, b]) => (a.signals.current ?? 101) - (b.signals.current ?? 101)
    || b.signals.missing_or_zero.length - a.signals.missing_or_zero.length);
  const heading = node("h2", "Students to check in with");
  const context = node("p", `${Object.keys(book.people).length} students · Imported ${dateLabel(book.imported_at)}`, "field-help");
  const rule = node("p", `Flags include a current score below ${book.threshold}%, a drop of 5 percentage points, a zero or explicit missing mark, or at least two assignment scores below ${book.threshold}%. Blank scores alone do not trigger flags.`, "field-help");
  container.append(heading, context, rule);
  if (!people.length) container.append(node("p", "No students matched these check-in signals.", "empty"));
  for (const [id, {name, signals}] of people) {
    const button = node("button", undefined, "check-in-row");
    button.type = "button";
    button.append(node("strong", nameById.get(id) || name), node("span", signalLabels(signals).join(" · ")));
    button.addEventListener("click", () => choose(id));
    container.append(button);
  }
}

function checkInIdeas(person, assignments) {
  const {signals, scores} = person;
  const ideas = [];
  if (signals.missing_or_zero.length) {
    const keys = signals.missing_or_zero.slice(0, 2);
    const titles = keys.map(key => assignments[key].title).join(" and ");
    ideas.push(`Check the Canvas submission status for ${titles}, then ask what got in the way and agree on one next step.`);
  }
  if (signals.low.length) {
    const key = signals.low_core[0] || signals.low[0];
    const item = assignments[key];
    const start = `Review ${item.title} together.`;
    ideas.push(item.category === "prove" ? `${start} Ask the student to demonstrate one step and explain the result.`
      : item.category === "ponder" ? `${start} Ask for one concrete example that connects the concept to their own work.`
        : `${start} Ask the student to walk through one item they found difficult.`);
  }
  if (signals.declined || signals.below_current && !ideas.length) {
    ideas.push("Ask which upcoming task feels hardest and agree on a short check-in after they try it.");
  }
  if (ideas.length) {
    const strength = Object.entries(scores).find(([key, score]) => Number.isFinite(score)
      && assignments[key].category !== "other" && assignments[key].possible > 0
      && score >= 0.9 * assignments[key].possible);
    if (strength) ideas.push(`Ask what worked for ${assignments[strength[0]].title} and how they could use that approach again.`);
  }
  return ideas;
}

function showGradebookStudent(container, book, id, reviewTypes) {
  container.replaceChildren();
  const person = book?.people[id];
  container.hidden = !person;
  if (!person) return;
  const {signals, scores} = person;
  container.append(node("h3", "Canvas gradebook"));
  const stats = node("p", undefined, "canvas-grade-stats");
  stats.append(node("strong", signals.current == null ? "Current score unavailable" : `${displayNumber(signals.current)}% current score`));
  if (signals.change != null) {
    const prefix = signals.change > 0 ? "+" : "";
    stats.append(node("span", `${prefix}${displayNumber(signals.change)} percentage points since the previous import`));
  }
  container.append(stats);
  const ideas = checkInIdeas(person, book.assignments);
  if (ideas.length) {
    const list = node("ul");
    for (const idea of ideas) list.append(node("li", idea));
    container.append(node("h4", "Check-in ideas"), list);
  }
  for (const [type, name] of [["ponder", "Ponder scores"], ["prove", "Prove scores"], ["other", "Other Canvas scores"]]) {
    const items = Object.entries(book.assignments).filter(([, item]) => item.category === type);
    if (!items.length) continue;
    const group = node("details", undefined, "canvas-score-group");
    group.open = type !== "other" && !reviewTypes.has(type);
    const posted = items.filter(([key]) => Number.isFinite(scores[key])).length;
    group.append(node("summary", `${name} (${posted} scored)`));
    const list = node("dl");
    for (const [key, item] of items) {
      const score = scores[key];
      const value = Number.isFinite(score) ? `${displayNumber(score)}/${displayNumber(item.possible)}`
        : {excused: "Excused", missing: "Missing", unknown: "Unrecognized entry"}[score] || "Blank";
      list.append(node("dt", item.title), node("dd", value));
    }
    group.append(list);
    container.append(group);
  }
}
