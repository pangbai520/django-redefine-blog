(function () {
  "use strict";

  function ensureEditorCsrf(form) {
    if (!(form instanceof HTMLFormElement) || !form.classList.contains("editormd-form")) return;
    if (form.querySelector('input[name="csrfmiddlewaretoken"]')) return;
    var token = document.querySelector('input[name="csrfmiddlewaretoken"]');
    if (!token || !token.value) return;
    var hidden = document.createElement("input");
    hidden.type = "hidden";
    hidden.name = "csrfmiddlewaretoken";
    hidden.value = token.value;
    form.appendChild(hidden);
  }

  document.addEventListener("submit", function (event) {
    ensureEditorCsrf(event.target);
  }, true);

  // Editor.md builds the upload form only after the image dialog opens and
  // immediately submits it when a file is chosen. Inject CSRF at creation time
  // as well, so the iframe upload does not depend on a cancellable submit event.
  new MutationObserver(function (records) {
    records.forEach(function (record) {
      record.addedNodes.forEach(function (node) {
        if (!(node instanceof Element)) return;
        if (node.matches("form.editormd-form")) ensureEditorCsrf(node);
        node.querySelectorAll("form.editormd-form").forEach(ensureEditorCsrf);
      });
    });
  }).observe(document.documentElement, { childList: true, subtree: true });

  function normalize(value) {
    return (value || "").toLocaleLowerCase().replace(/\s+/g, " ").trim();
  }

  function installConfigurationSearch() {
    var tools = document.querySelector(".redefine-config-tools");
    if (!tools) return;
    var form = tools.closest("form");
    var toolbar = tools.querySelector(".redefine-config-search");
    var empty = tools.querySelector(".redefine-search-empty");
    var input = toolbar.querySelector("input");
    var sections = Array.from(tools.querySelectorAll(".redefine-config-sections a")).map(function (link) {
      var fieldset = document.getElementById(link.hash.slice(1)).closest("fieldset");
      var details = fieldset.querySelector(":scope > details");
      var rows = Array.from(fieldset.querySelectorAll(":scope > .form-row, :scope > details > .form-row"));
      if (details && fieldset.querySelector(".errorlist")) details.open = true;
      link.addEventListener("click", function () {
        if (details) details.open = true;
      });
      return { link: link, fieldset: fieldset, details: details, rows: rows, inline: link.hasAttribute("data-inline-section") };
    });
    var searching = false;
    var groups = tools.querySelector(".redefine-config-groups");
    var buttons = Array.from(groups.querySelectorAll("button"));
    var active = "general";
    sections.forEach(function (section) {
      const fieldset = section.fieldset;
      section.container = fieldset.closest(".inline-group") || fieldset;
      const button = buttons.find(item => fieldset.classList.contains("config-" + item.dataset.group));
      section.group = section.inline ? "appearance" : button?.dataset.group || "more";
    });

    function activate(group) {
      active = group;
      input.value = "";
      buttons.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.group === group)));
      filterConfiguration();
      const first = sections.find(item => item.group === group);
      if (first?.details) first.details.open = true;
    }

    buttons.forEach(button => button.addEventListener("click", () => activate(button.dataset.group)));
    const initial = sections.find(item => item.container.querySelector(".errorlist, .errors"))
      || sections.find(item => item.link.hash === window.location.hash);
    tools.querySelector(".redefine-config-sections").hidden = true;
    toolbar.hidden = false;
    activate(initial?.group || active);
    if (initial?.details) initial.details.open = true;

    function filterConfiguration() {
      var query = normalize(input.value);
      var visibleFieldsets = 0;

      sections.forEach(function (section) {
        var heading = section.inline ? section.fieldset.textContent : section.link.textContent;
        var headingMatches = query && normalize(heading).includes(query);
        var visibleRows = 0;
        section.rows.forEach(function (row) {
          var providerHidden = row.dataset.commentProviderHidden === "true";
          var matches = !query || headingMatches;
          if (!providerHidden && !matches) {
            var values = Array.from(row.querySelectorAll("input, textarea, select")).map(function (field) {
              if (field.tagName === "SELECT" && field.selectedOptions.length) return field.selectedOptions[0].textContent;
              return field.value;
            }).join(" ");
            const names = Array.from(row.querySelectorAll("[name]"), field => field.name);
            matches = normalize(row.textContent + " " + names.join(" ") + " " + values).includes(query);
          }
          matches = !providerHidden && matches;
          row.hidden = !matches;
          if (matches) visibleRows += 1;
        });

        var visible = query ? headingMatches || visibleRows > 0 : section.group === active;
        section.container.hidden = !visible;
        if (visible) visibleFieldsets += 1;
        if (section.details) {
          if (query && !searching) section.wasOpen = section.details.open;
          if (query && visible) section.details.open = true;
          if (!query && searching) section.details.open = section.wasOpen;
        }
      });

      searching = Boolean(query);
      groups.hidden = searching;
      empty.hidden = visibleFieldsets !== 0;
    }

    input.addEventListener("input", filterConfiguration);
    document.addEventListener("admin:comment-provider-change", filterConfiguration);
    toolbar.querySelector("button").addEventListener("click", function () {
      input.value = "";
      filterConfiguration();
      input.focus();
    });
    form.addEventListener("invalid", function (event) {
      var section = sections.find(item => item.container.contains(event.target));
      if (section) activate(section.group);
      var details = event.target.closest("fieldset.module > details");
      if (details) details.open = true;
    }, true);

    document.addEventListener("keydown", function (event) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLocaleLowerCase() === "k") {
        event.preventDefault();
        input.focus();
      }
    });
  }

  function installNavigationSearch() {
    var filter = document.getElementById("nav-filter");
    if (!filter) return;
    var toggle = document.getElementById("toggle-nav-sidebar");
    var main = document.getElementById("main");
    if (!toggle || !main) return;
    var mobile = window.matchMedia("(max-width: 767px)");
    var groups = Array.from(document.querySelectorAll(".redefine-nav-group"));
    var searching = false;

    function updateExpanded() {
      var openClass = mobile.matches ? "redefine-mobile-nav-open" : "shifted";
      var expanded = main.classList.contains(openClass);
      toggle.setAttribute("aria-expanded", String(expanded));
      filter.closest("nav").setAttribute("aria-expanded", String(expanded));
    }

    toggle.addEventListener("click", function (event) {
      if (mobile.matches) {
        // Keep the mobile menu independent of Django's saved desktop preference.
        event.stopImmediatePropagation();
        main.classList.toggle("redefine-mobile-nav-open");
        updateExpanded();
      }
    }, true);
    toggle.addEventListener("click", updateExpanded);
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !filter.value && main.classList.contains("redefine-mobile-nav-open")) {
        toggle.click();
        toggle.focus();
      }
    });
    filter.addEventListener("keydown", function (event) {
      if (event.key !== "Enter" || event.isComposing || !filter.value.trim()) return;
      var first = groups.flatMap(group => Array.from(group.querySelectorAll("th a")))
        .find(link => link.getClientRects().length > 0);
      if (first) {
        event.preventDefault();
        first.click();
      }
    });
    filter.closest("nav").addEventListener("click", function (event) {
      if (!filter.value || !event.target.closest("a")) return;
      filter.value = "";
      filter.dispatchEvent(new Event("input"));
    });
    const keyHint = filter.closest("label")?.querySelector("kbd");
    if (keyHint && /Mac|iPhone|iPad/.test(navigator.platform)) keyHint.textContent = "⌘ K";
    mobile.addEventListener("change", updateExpanded);
    updateExpanded();

    function revealMatches() {
      var query = normalize(filter.value);
      groups.forEach(function (group) {
        if (query && !searching) group.dataset.wasOpen = String(group.open);
        var matches = Array.from(group.querySelectorAll("tr")).some(function (row) {
          return row.style.display !== "none";
        });
        group.hidden = Boolean(query) && !matches;
        if (query) group.open = matches;
        if (!query && searching) group.open = group.dataset.wasOpen === "true";
      });
      const empty = document.querySelector(".rd-nav-empty");
      if (empty) empty.hidden = !query || groups.some(group => !group.hidden);
      searching = Boolean(query);
    }
    ["input", "change", "keyup"].forEach(function (event) {
      filter.addEventListener(event, revealMatches);
    });
    revealMatches();
  }

  function installGlobalSearchShortcut() {
    if (document.querySelector(".redefine-config-search")) return;
    document.addEventListener("keydown", function (event) {
      if (!(event.ctrlKey || event.metaKey) || event.key.toLocaleLowerCase() !== "k") return;
      var target = document.querySelector("#nav-filter, #searchbar");
      if (!target) return;
      event.preventDefault();
      var nav = target.closest("#nav-sidebar");
      if (nav && (nav.getClientRects().length === 0 || getComputedStyle(nav).visibility === "hidden")) {
        document.getElementById("toggle-nav-sidebar").click();
      }
      target.focus();
    });
  }

  function installTitleBar() {
    const title = document.querySelector("#content > h1");
    const tools = document.querySelector("#content-main > .object-tools");
    if (!title || !tools || !tools.children.length) return;
    const bar = document.createElement("div");
    bar.className = "rd-titlebar";
    title.before(bar);
    bar.append(title, tools);
  }

  function installAccountMenu() {
    const menu = document.querySelector(".rd-account");
    if (!menu) return;
    document.addEventListener("click", event => {
      if (!menu.contains(event.target)) menu.open = false;
    });
    document.addEventListener("keydown", event => {
      if (event.key !== "Escape" || !menu.open) return;
      menu.open = false;
      menu.querySelector("summary").focus();
    });
  }

  // Keep Django's own filter links and query strings. With JS disabled the
  // original filter panel remains present and all choices still work.
  function installCollapsibleFilters() {
    const input = document.getElementById("searchbar");
    if (input && !input.placeholder) {
      const submit = input.form?.querySelector("input[type=submit]");
      if (submit) input.placeholder = submit.value;
    }
    const filters = document.getElementById("changelist-filter");
    const results = document.getElementById("changelist-form");
    if (!filters?.querySelector("h2") || !results) return;
    let applied = 0;
    filters.querySelectorAll("details[data-filter-title]").forEach(function (filter) {
      var choices = Array.from(filter.querySelectorAll("li"));
      var selected = filter.querySelector("li.selected");

      // the first choice is "All", only open groups that have a real filter applied
      filter.open = Boolean(selected && selected !== choices[0]);
      if (filter.open) applied++;
    });
    const button = document.createElement("button");
    button.type = "button";
    button.className = "rd-filters-toggle";
    button.setAttribute("aria-controls", filters.id);
    const icon = document.createElement("i");
    icon.className = "fa-regular fa-sliders";
    icon.setAttribute("aria-hidden", "true");
    const label = filters.querySelector("h2").textContent.trim();
    button.append(icon, applied ? label + " (" + applied + ")" : label);
    const bar = document.createElement("div");
    bar.className = "rd-toolbar";
    const toolbar = document.getElementById("toolbar");
    const container = results.parentElement;
    container.prepend(bar);
    if (toolbar) bar.append(toolbar);
    bar.append(button);
    bar.after(filters);
    function expand(open) {
      button.setAttribute("aria-expanded", String(open));
      filters.hidden = !open;
    }
    expand(Boolean(applied || filters.querySelector("#changelist-filter-extra-actions a:not([class])")));
    button.addEventListener("click", () => expand(filters.hidden));
  }

  // Store only the names of hidden columns, separately for each list.
  function installColumnPicker() {
    const template = document.getElementById("rd-column-picker");
    const bar = document.querySelector("#changelist .rd-toolbar");
    const table = document.getElementById("result_list");
    if (!template || !bar || !table) return;
    const comments = document.body.classList.contains("model-comment");
    const key = comments ? "django-redefine.admin.commentColumns" : "django-redefine.admin.articleColumns";
    const defaults = comments
      ? ["ip_address", "browser", "operating_system"]
      : ["word_counter", "reading_time", "show_comment", "show_reaction"];
    const optional = comments
      ? ["comment_target", "pinned", "admin_like_count", "comment_date", ...defaults]
      : ["writer", "created_at", "updated_at", "sticky", ...defaults, "view_count"];
    let hidden = defaults;
    try {
      const saved = JSON.parse(localStorage.getItem(key));
      if (Array.isArray(saved)) hidden = saved;
    } catch { /* Preferences are optional in private browsing. */ }

    const sorted = new URLSearchParams(location.search).has("o");
    const [button, panel] = template.content.children;
    const reset = panel.querySelector("button");
    const options = [];
    for (const name of optional) {
      const header = table.querySelector("th.column-" + name);
      if (!header) continue;
      const cells = [header, ...table.querySelectorAll("td.field-" + name)];
      const label = document.createElement("label");
      const input = document.createElement("input");
      input.type = "checkbox";
      // A user following a sort link should always see the ordering column.
      input.checked = !hidden.includes(name) || (sorted && header.classList.contains("sorted"));
      label.append(input, header.querySelector(".text").textContent.trim());
      options.push({ name, cells, input });
      reset.before(label);
    }
    if (!options.length) return;
    bar.append(button);
    bar.after(panel);
    function apply(save) {
      const excluded = [];
      for (const { name, cells, input } of options) {
        if (!input.checked) excluded.push(name);
        cells.forEach(cell => { cell.hidden = !input.checked; });
      }
      if (!save) return;
      try { localStorage.setItem(key, JSON.stringify(excluded)); } catch { /* No storage. */ }
    }
    button.addEventListener("click", () => {
      panel.hidden = !panel.hidden;
      button.setAttribute("aria-expanded", String(!panel.hidden));
    });
    panel.addEventListener("change", () => apply(true));
    reset.addEventListener("click", () => {
      options.forEach(({ name, input }) => { input.checked = !defaults.includes(name); });
      apply(true);
    });
    apply(false);
  }

  document.addEventListener("DOMContentLoaded", function () {
    installTitleBar();
    installAccountMenu();
    installConfigurationSearch();
    installNavigationSearch();
    installGlobalSearchShortcut();
    installCollapsibleFilters();
    installColumnPicker();
    // Keep the reaction index or label readable when an image host is unavailable.
    document.querySelectorAll(".admin-reaction-preview img").forEach(image => {
      if (image.complete && !image.naturalWidth) image.hidden = true;
      else image.addEventListener("error", () => { image.hidden = true; }, { once: true });
    });
  });
})();
