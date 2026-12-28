(function () {
  "use strict";

  var KEY_PREFIX = "django-redefine:article-draft:v1:";
  var SUBMIT_KEY = "django-redefine:article-draft-submit:v1";
  var config = window.redefineArticleDrafts || {};
  var owner = String(config.owner || "anonymous");
  var scope = KEY_PREFIX + owner + ":" + window.location.pathname + ":";
  var legacyKey = KEY_PREFIX + window.location.pathname;
  var pending;
  var SAVE_DELAY = 600;
  var MAX_AGE = 3 * 24 * 60 * 60 * 1000;
  var FIELD_NAMES = [
    "_edit_stamp",
    "updated_at_auto_value",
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

  function readJson(storage, key) {
    try {
      return JSON.parse(storage.getItem(key) || "null");
    } catch (error) {
      return null;
    }
  }

  function removeItem(storage, key) {
    try {
      storage.removeItem(key);
    } catch (error) {
      // Storage can be disabled by browser privacy settings.
    }
  }

  function readItem(storage, key) {
    try {
      return storage.getItem(key);
    } catch (error) {
      return null;
    }
  }

  function removeVersion(ref) {
    if (!ref || !ref.key || !ref.key.startsWith(KEY_PREFIX)) return;
    const current = readJson(localStorage, ref.key);
    if (current && current.updatedAt === ref.draftAt) removeItem(localStorage, ref.key);
  }

  function clearSavedDraft() {
    if (
      !document.body.classList.contains("app-blog") ||
      !document.body.classList.contains("model-articlemodel")
    ) {
      return;
    }
    var marker = readJson(sessionStorage, SUBMIT_KEY);
    if (!marker || !marker.key || !marker.submittedAt) return;
    if (Date.now() - marker.submittedAt > 10 * 60 * 1000) {
      removeItem(sessionStorage, SUBMIT_KEY);
      return;
    }
    removeItem(sessionStorage, SUBMIT_KEY);
    if (marker.owner !== owner) return;
    if (!document.querySelector(".messagelist .success") || document.querySelector(".errornote")) {
      if (marker.key.startsWith(scope)) pending = marker;
      return;
    }
    removeVersion(marker);
    removeVersion(marker.restored);
  }

  clearSavedDraft();

  function clearExpiredDrafts() {
    var now = Date.now();
    try {
      for (var index = localStorage.length - 1; index >= 0; index -= 1) {
        var key = localStorage.key(index);
        if (!key || key.indexOf(KEY_PREFIX) !== 0) continue;
        var draft = readJson(localStorage, key);
        if (!draft || !draft.updatedAt || now - draft.updatedAt > MAX_AGE) {
          removeItem(localStorage, key);
        }
      }
    } catch (error) {
      // Storage can be disabled by browser privacy settings.
    }
  }

  clearExpiredDrafts();

  if (
    !document.body.classList.contains("app-blog") ||
    !document.body.classList.contains("model-articlemodel") ||
    !document.body.classList.contains("change-form")
  ) {
    return;
  }

  var labels = config.labels || {};
  var form = document.querySelector("#articlemodel_form");
  if (!form) return;

  // Even duplicated tabs need different write keys. Never overwrite a recovered
  // copy until this tab has successfully persisted its own version.
  var draftKey = scope + (window.crypto.randomUUID?.() || window.crypto.getRandomValues(new Uint32Array(4)).join("-"));
  var restored = pending;
  var lastWrite = 0;
  var saveTimer = null;
  var submitting = false;
  var baseline = "";

  function editor() {
    var element = form.querySelector(".CodeMirror");
    return element && element.CodeMirror;
  }

  function readField(name) {
    if (name === "content" && editor()) return editor().getValue();
    var field = form.elements.namedItem(name);
    if (!field) return null;
    if (field.type === "checkbox") return Boolean(field.checked);
    if (field.multiple) {
      return Array.from(field.options)
        .filter(function (option) { return option.selected; })
        .map(function (option) { return { value: option.value, label: option.text }; });
    }
    return field.value;
  }

  function fields() {
    var values = {};
    FIELD_NAMES.forEach(function (name) {
      var value = readField(name);
      if (value !== null) values[name] = value;
    });
    return values;
  }

  function fieldString() {
    return JSON.stringify(fields());
  }

  function writeField(name, value) {
    var field = form.elements.namedItem(name);
    if (!field) return;
    if (field.type === "checkbox") field.checked = Boolean(value);
    else if (field.multiple) {
      const selected = [];
      for (const item of Array.isArray(value) ? value : []) {
        const id = String(item.value ?? item);
        if (!Array.from(field.options).some(option => option.value === id)) {
          field.add(new Option(item.label || id, id));
        }
        selected.push(id);
      }
      Array.from(field.options).forEach(function (option) {
        option.selected = selected.indexOf(option.value) !== -1;
      });
    }
    else field.value = value == null ? "" : String(value);
    field.dispatchEvent(new Event("input", { bubbles: true }));
    field.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function restoreDraft(draft) {
    FIELD_NAMES.forEach(function (name) {
      if (!Object.hasOwn(draft.fields, name)) return;
      if (name === "content" && editor()) {
        editor().setValue(String(draft.fields[name] || ""));
        var textarea = form.elements.namedItem("content");
        if (textarea) textarea.value = String(draft.fields[name] || "");
        return;
      }
      writeField(name, draft.fields[name]);
    });
  }

  function showNotice(message) {
    var messages = document.querySelector("ul.messagelist");
    if (!messages) {
      messages = document.createElement("ul");
      messages.className = "messagelist";
      var content = document.querySelector("#content");
      if (content && content.parentNode) content.parentNode.insertBefore(messages, content);
    }
    if (!messages) return;
    var item = document.createElement("li");
    item.className = "info";
    item.textContent = message;
    messages.append(item);
  }

  function saveDraft() {
    saveTimer = null;
    lastWrite = Math.max(Date.now(), lastWrite + 1);
    var draft = {
      version: 2,
      updatedAt: lastWrite,
      fields: fields(),
    };
    var status = document.querySelector("[data-local-draft]");
    try {
      localStorage.setItem(draftKey, JSON.stringify(draft));
      removeVersion(restored);
      restored = null;
      if (status) status.textContent = status.dataset.saved;
    } catch (error) {
      if (status) status.textContent = status.dataset.error;
    }
    return draft;
  }

  function scheduleSave() {
    window.clearTimeout(saveTimer);
    saveTimer = window.setTimeout(saveDraft, SAVE_DELAY);
  }

  function markSubmit(event) {
    if (event.defaultPrevented || event.submitter?.hasAttribute("data-page-preview")) return;
    window.clearTimeout(saveTimer);
    var draft = saveDraft();
    try {
      sessionStorage.setItem(
        SUBMIT_KEY,
        JSON.stringify({ key: draftKey, owner, restored, submittedAt: Date.now(), draftAt: draft.updatedAt }),
      );
    } catch (error) {
      // A stored draft is still useful even without the submit marker.
    }
    submitting = true;
  }

  function init(attempt) {
    if (!editor() && attempt < 20) {
      window.setTimeout(function () { init(attempt + 1); }, 100);
      return;
    }

    baseline = fieldString();
    const candidates = [];
    // The conflict link opens a clean copy. Keep the other tab's draft intact.
    const latest = window.location.hash === "#latest";
    if (latest) window.history.replaceState(null, "", window.location.pathname + window.location.search);
    if (!latest && !pending && !document.querySelector(".errornote")) {
      try {
        for (let i = 0; i < localStorage.length; i++) {
          const key = localStorage.key(i);
          if (key !== legacyKey && !key.startsWith(scope)) continue;
          const draft = readJson(localStorage, key);
          if (!draft?.fields || JSON.stringify(draft.fields) === baseline) continue;
          if (readItem(sessionStorage, "ignore:" + key) !== String(draft.updatedAt)) {
            candidates.push({ key, draft });
          }
        }
      } catch (error) {
        // Storage may be unavailable. The editor must remain usable.
      }
    }
    candidates.sort((a, b) => b.draft.updatedAt - a.draft.updatedAt);
    for (const { key, draft } of candidates) {
      const time = new Date(draft.updatedAt).toLocaleString();
      const question = (labels.restore || "An unsaved article draft from %(time)s was found. Restore it?")
        .replace("%(time)s", time);
      if (window.confirm([draft.fields.title, question].filter(Boolean).join("\n"))) {
        restored = { key, draftAt: draft.updatedAt };
        restoreDraft(draft);
        showNotice(labels.restored || "Draft restored. Select local files such as the cover again before saving.");
        break;
      }
      try {
        sessionStorage.setItem("ignore:" + key, String(draft.updatedAt));
      } catch (error) {
        // Keep an unconfirmed copy intact.
      }
    }

    form.addEventListener("input", scheduleSave);
    form.addEventListener("change", scheduleSave);
    form.addEventListener("submit", markSubmit);
    if (editor()) editor().on("change", scheduleSave);
  }

  window.addEventListener("beforeunload", function (event) {
    if (submitting || fieldString() === baseline) return;
    saveDraft();
    event.preventDefault();
    event.returnValue = "";
  });
  window.addEventListener("pageshow", function () { submitting = false; });
  window.addEventListener("pagehide", function () {
    if (!submitting && fieldString() !== baseline) saveDraft();
  });
  init(0);
})();
