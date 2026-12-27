(function () {
  "use strict";
  const actions = document.querySelector(".article-actions");
  if (!actions) return;
  const form = actions.closest("form");
  const publish = actions.querySelector('[value="publish"]');
  const date = form.elements.created_at_0;
  const time = form.elements.created_at_1;

  function updateLabel() {
    const format = /^\d{4}[-/.]/.test(date.value) ? "%Y-%m-%d" : get_format("DATE_INPUT_FORMATS")[0];
    const day = date.value.strptime(format);
    const [hours, minutes, seconds = 0] = time.value.split(":").map(Number);
    const stamp = day.setUTCHours(hours, minutes, seconds);
    const offset = Number(document.body.dataset.adminUtcOffset || 0);
    const future = stamp > Date.now() + offset * 1000;
    publish.textContent = future ? publish.dataset.later : publish.dataset.now;
    publish.dataset.confirm = (future && publish.dataset.warning) || "";
  }

  if (date && time && String.prototype.strptime && typeof get_format === "function") {
    for (const input of [date, time]) {
      input.addEventListener("input", updateLabel);
      input.addEventListener("change", updateLabel);
    }
    // Django's calendar and clock also set values without firing change.
    document.addEventListener("click", event => {
      if (event.target.closest(".datetimeshortcuts, .calendarbox, .clockbox")) setTimeout(updateLabel, 0);
    });
    setInterval(updateLabel, 30000);
    updateLabel();
  }

  form.addEventListener("submit", event => {
    const question = event.submitter?.dataset.confirm;
    if (question && !window.confirm(question)) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    const editor = form.querySelector(".CodeMirror")?.CodeMirror;
    if (editor) form.elements.content.value = editor.getValue();
  }, true);
})();
