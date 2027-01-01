(function () {
  "use strict";

  const FIELD_NAMES = [
    "_edit_stamp",
    "title",
    "writer",
    "excerpt",
    "content",
    "is_published",
    "show_excerpt",
    "expires_at_0",
    "expires_at_1",
    "created_at_0",
    "created_at_1",
    "updated_at_0",
    "updated_at_1",
    "updated_at_auto_value",
    "sticky",
    "copyright_override_enabled",
    "copyright_override_type",
    "show_comment",
    "show_reaction",
    "category",
    "tags",
    "writer_avatar-clear",
    "thumbnail-clear",
    "cover-clear",
    "banner-clear",
  ];

  const tools = document.querySelector("[data-article-drafts]");
  if (!tools) return;
  const endpoint = tools.dataset.url;
  const article = tools.dataset.article;
  const status = document.querySelector("[data-draft-status]");
  const dialog = tools.querySelector("dialog");
  const list = tools.querySelector("[data-draft-list]");
  const more = tools.querySelector("[data-more-drafts]");
  const form = document.querySelector("#articlemodel_form");
  const editable = form?.querySelector('[name="_save"]');
  const keyPattern = /^[a-f0-9]{32}$/;
  let nextPage = null;

  function newKey() {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), byte =>
      byte.toString(16).padStart(2, "0")).join("");
  }

  async function request(action, values, keepalive = false) {
    const payload = new URLSearchParams({
      csrfmiddlewaretoken: tools.querySelector('[name="csrfmiddlewaretoken"]').value,
      action, ...values,
    });
    const response = await fetch(endpoint, {
      method: "POST",
      body: payload,
      keepalive: keepalive && payload.toString().length < 60000,
      redirect: "error",
    });
    if (!response.ok) throw Error(response.status);
    return response.status === 204 ? null : response.json();
  }

  function showError() {
    const label = tools.dataset.storageError;
    if (status) status.textContent = label;
    const error = tools.querySelector("[data-draft-error]");
    error.textContent = label;
    error.hidden = false;
  }

  async function importDrafts() {
    // Earlier public releases used owner:path:tab keys. Never assume ownership
    // of anonymous or unscoped data on a shared browser.
    const prefix = "django-redefine:article-draft:v1:" + tools.dataset.user + ":";
    const root = tools.dataset.addUrl.slice(0, -4);
    for (const storageKey of Object.keys(localStorage)) {
      if (!storageKey.startsWith(prefix + root)) continue;
      const path = storageKey.slice(prefix.length, storageKey.lastIndexOf(":"));
      const id = /^(\d+)\/change\/$/.exec(path.slice(root.length))?.[1];
      if (!id && path !== tools.dataset.addUrl) continue;
      try {
        const raw = localStorage.getItem(storageKey);
        const draft = JSON.parse(raw);
        if (!draft?.fields || Date.now() - draft.updatedAt >= 3 * 86400000) continue;
        const marker = "django-redefine:draft-import:" + storageKey;
        const key = localStorage.getItem(marker) || newKey();
        localStorage.setItem(marker, key);
        for (const field of ["category", "tags"]) {
          if (Array.isArray(draft.fields[field])) {
            draft.fields[field] = draft.fields[field].map(item =>
              typeof item === "string" ? { value: item, label: item } : item);
          }
        }
        await request("import", {
          key, article: id || "", revision: 1, updatedAt: draft.updatedAt,
          fields: JSON.stringify(draft.fields),
        });
        if (localStorage.getItem(storageKey) === raw) localStorage.removeItem(storageKey);
        localStorage.removeItem(marker);
      } catch {
        // Leave any unacknowledged copy available to retry later.
      }
    }
  }


  async function renderBox(page = 1) {
    const response = await fetch(endpoint + "?page=" + page, { redirect: "error" });
    if (!response.ok) throw Error(response.status);
    const data = await response.json();
    if (page === 1) list.replaceChildren();
    for (const draft of data.drafts) {
      const row = tools.querySelector("[data-draft-row]").content.firstElementChild.cloneNode(true);
      row.querySelector("strong").textContent = draft.title.trim() || tools.dataset.untitled;
      const time = row.querySelector("time");
      const date = new Date(draft.updatedAt);
      time.dateTime = draft.updatedAt;
      time.textContent = date.toLocaleString(document.documentElement.lang || undefined);
      row.querySelector("p").textContent = draft.summary.trim().replace(/\s+/g, " ").slice(0, 144);
      row.querySelector("[data-restore-draft]").href = draft.url + "#draft=" + draft.id;
      const remove = row.querySelector("[data-delete-draft]");
      remove.addEventListener("click", async () => {
        if (!window.confirm(tools.dataset.confirmDelete)) return;
        remove.disabled = true;
        try {
          await request("delete", { key: draft.id });
          row.remove();
          tools.querySelector("[data-close-drafts]").focus();
          // Deleting a row moves the first item of the next page onto this one.
          if (nextPage) await renderBox();
          else tools.querySelector("[data-empty-drafts]").hidden = list.children.length > 0;
        } catch {
          showError();
          remove.disabled = false;
        }
      });
      list.append(row);
    }
    nextPage = data.next;
    more.hidden = !nextPage;
    tools.querySelector("[data-empty-drafts]").hidden = list.children.length > 0;
  }

  const imports = importDrafts().catch(() => {});
  document.querySelector("[data-open-drafts]").addEventListener("click", () => {
    tools.querySelector("[data-draft-error]").hidden = true;
    dialog.showModal();
    imports.then(() => flushDraft()).then(() => renderBox()).catch(showError);
  });
  tools.querySelector("[data-close-drafts]").addEventListener("click", () => dialog.close());
  more.addEventListener("click", async () => {
    more.disabled = true;
    try {
      if (nextPage) await renderBox(nextPage);
    } catch {
      showError();
    } finally {
      more.disabled = false;
    }
  });

  let flushDraft = () => {};
  if (!editable) return;

  let key = newKey();
  let revision = 0;
  let baseline;
  let sent;
  let acknowledged;
  let submitting = false;
  let timer;
  let savesInFlight = 0;
  let pending = Promise.resolve();

  function editor() {
    return form.querySelector(".CodeMirror")?.CodeMirror;
  }

  function fields() {
    const values = {};
    for (const name of FIELD_NAMES) {
      const field = form.elements.namedItem(name);
      if (!field) continue;
      if (name === "content" && editor()) values[name] = editor().getValue();
      else if (field.type === "checkbox") values[name] = field.checked;
      else if (field.multiple) values[name] = Array.from(field.selectedOptions, option => ({ value: option.value, label: option.text }));
      else values[name] = field.value;
    }
    return values;
  }

  function restoreFields(values) {
    for (const name of FIELD_NAMES) {
      const field = form.elements.namedItem(name);
      if (!field || !Object.hasOwn(values, name)) continue;
      const value = values[name];
      if (field.type === "checkbox") {
        field.checked = value;
      } else if (field.multiple) {
        const selected = new Set();
        for (const item of value) {
          selected.add(item.value);
          if (!Array.from(field.options).some(option => option.value === item.value)) {
            field.add(new Option(item.label, item.value));
          }
        }
        for (const option of field.options) option.selected = selected.has(option.value);
      } else {
        field.value = value;
        if (name === "content") editor()?.setValue(value);
      }
      field.dispatchEvent(new Event("change", { bubbles: true }));
    }
  }

  function saveDraft(leaving = false) {
    window.clearTimeout(timer);
    if (submitting || baseline === undefined) return pending;
    const snapshot = JSON.stringify(fields());
    if (!revision && snapshot === baseline) {
      status.textContent = "";
      return pending;
    }
    if (sent === snapshot) {
      if (acknowledged === snapshot) status.textContent = tools.dataset.saved;
      return pending;
    }
    const version = ++revision;
    sent = snapshot;
    savesInFlight += 1;
    const update = request("save", { key, article, fields: snapshot, revision: version }, leaving)
      .then(() => {
        if (version === revision) {
          acknowledged = snapshot;
          if (snapshot === JSON.stringify(fields())) status.textContent = tools.dataset.saved;
        }
      })
      .catch(error => {
        if (version === revision) {
          sent = undefined;
          showError();
        }
        throw error;
      })
      .finally(() => {
        savesInFlight -= 1;
      });
    // Restoring another draft waits for outstanding writes from this edit session.
    pending = Promise.allSettled([pending, update]).then(([, latest]) => {
      if (latest.status === "rejected") throw latest.reason;
    });
    return pending;
  }

  flushDraft = saveDraft;

  function queueSave() {
    status.textContent = tools.dataset.saving;
    window.clearTimeout(timer);
    timer = window.setTimeout(() => saveDraft().catch(() => {}), 600);
  }

  function marker(name) {
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    form.append(input);
    return input;
  }

  const submitKey = marker("_article_draft_key");
  const submitRevision = marker("_article_draft_revision");
  let restoring = false;

  // Pause before the editor's confirmation dialog. Replay the same button once.
  let waiting = false;
  let resuming = false;
  document.addEventListener("submit", async event => {
    const button = event.submitter;
    if (event.target !== form || resuming || event.defaultPrevented ||
        button?.hasAttribute("data-page-preview") || button?.disabled) return;
    const saved = saveDraft(true).catch(() => {});
    if (!savesInFlight || !form.requestSubmit) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (waiting) return;
    waiting = true;
    let timeout;
    await Promise.race([saved, new Promise(resolve => { timeout = window.setTimeout(resolve, 800); })]);
    window.clearTimeout(timeout);
    waiting = false;
    resuming = true;
    try {
      form.requestSubmit(button ?? undefined);
    } finally {
      resuming = false;
    }
  }, true);

  form.addEventListener("submit", event => {
    if (event.defaultPrevented || event.submitter?.hasAttribute("data-page-preview")) return;
    submitKey.value = "";
    submitRevision.value = "";
    // A late autosave can still arrive, so leave its draft available.
    if (!savesInFlight && revision && sent === acknowledged && acknowledged === JSON.stringify(fields())) {
      submitKey.value = key;
      submitRevision.value = revision;
    }
    submitting = true;
  });

  async function restoreDraft() {
    const id = window.location.hash.slice(7);
    if (restoring || submitting || !window.location.hash.startsWith("#draft=") || !keyPattern.test(id)) return;
    restoring = true;
    try {
      await saveDraft();
      if (submitting) return;
      const previous = JSON.stringify(fields());
      const draft = await request("restore", { key: id, article });
      if (submitting) return;
      if (JSON.stringify(fields()) !== previous) throw Error("Changed while restoring");
      restoreFields(draft.fields);
      // Switching drafts by URL fragment keeps the same form and its file inputs.
      form.querySelectorAll("[data-previous-autosave]").forEach(input => input.remove());
      for (const input of form.querySelectorAll('input[type="file"]')) {
        if (!input.files.length) continue;
        input.value = "";
        input.dispatchEvent(new Event("change"));
      }
      window.clearTimeout(timer);
      baseline = JSON.stringify(fields());
      key = newKey();
      revision = 0;
      sent = undefined;
      acknowledged = undefined;
      // The source and this editor's autosaves have independent revisions.
      form.elements.namedItem("restored_draft_key").value = id;
      form.elements.namedItem("restored_draft_revision").value = draft.revision;
      window.history.replaceState(null, "", window.location.pathname + window.location.search);
      dialog.close();
      status.textContent = tools.dataset.restored;
    } catch {
      showError();
    } finally {
      restoring = false;
    }
  }

  function init(attempt = 0) {
    if (!editor() && attempt < 20) {
      window.setTimeout(() => init(attempt + 1), 100);
      return;
    }
    baseline = JSON.stringify(fields());
    restoreDraft();
    editor()?.on("change", queueSave);
    form.addEventListener("change", queueSave);
    form.addEventListener("input", queueSave);
    window.addEventListener("hashchange", restoreDraft);
  }

  window.addEventListener("beforeunload", event => {
    if (submitting || baseline === undefined) return;
    const current = JSON.stringify(fields());
    if (!savesInFlight && current === (acknowledged ?? baseline)) return;
    saveDraft(true).catch(() => {});
    event.preventDefault();
    event.returnValue = "";
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) saveDraft(true).catch(() => {});
  });
  window.addEventListener("pagehide", () => saveDraft(true).catch(() => {}));
  window.addEventListener("pageshow", () => { submitting = false; });
  init();
})();
