"use strict";

const studentLabel = student => student.identifier ? `${student.name} (${student.identifier})` : student.name;

function studentPicker(container, base) {
  const select = container.querySelector("[data-student-select]");
  const fields = container.querySelector("[data-student-new]");
  const name = fields.querySelector("[data-student-name]");
  const identifier = fields.querySelector("[data-student-identifier]");
  let roster = [];
  let generation = 0;
  function toggle() {
    fields.hidden = select.value !== "new";
    for (const input of [name, identifier]) input.disabled = fields.hidden;
  }
  async function refresh(preferred = select.value, suggestion = "") {
    const request = ++generation;
    const response = await fetch(`${base}/api/students`);
    if (!response.ok) throw new Error("Could not load the student roster.");
    const result = await response.json();
    if (request !== generation) return;
    roster = result.students;
    select.replaceChildren(new Option("Choose a student", ""),
      ...roster.map(student => new Option(studentLabel(student), student.id)),
      new Option("Add a student", "new"));
    select.value = roster.some(student => student.id === preferred) ? preferred : "";
    if (!select.value && suggestion) {
      const matches = roster.filter(student => student.name.toLowerCase() === suggestion.toLowerCase());
      if (matches.length === 1) select.value = matches[0].id;
      name.value = suggestion;
    }
    toggle();
  }
  async function selected() {
    if (select.value !== "new") {
      if (!select.value) throw new Error("Choose a student before finalizing.");
      return select.value;
    }
    if (!name.value.trim()) throw new Error("Enter the student’s full name.");
    const response = await fetch(`${base}/api/students`, {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({name: name.value, identifier: identifier.value}),
    });
    if (!response.ok) throw new Error(await response.text());
    const student = await response.json();
    await refresh(student.id);
    return student.id;
  }
  select.addEventListener("change", toggle);
  return {refresh, selected};
}
