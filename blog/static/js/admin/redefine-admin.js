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
      if (fieldset.querySelector(".field-config_name, .field-site_name")) section.group = "general";
      else if (section.inline || fieldset.querySelector(".field-colour_primary, .field-fontawesome_thin, .field-homebanner_enabled, .field-subtitle_enabled, .field-navbar_autohide")) section.group = "appearance";
      else if (fieldset.querySelector(".field-comment_enabled")) section.group = "comments";
      else if (fieldset.querySelector(".field-article_reaction_enabled, .field-code_block_copy")) section.group = "articles";
      else section.group = "more";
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
    var mobile = window.matchMedia("(max-width: 767px)");
    var groups = Array.from(document.querySelectorAll(".redefine-nav-group"));
    var searching = false;

    function updateExpanded() {
      var openClass = mobile.matches ? "redefine-mobile-nav-open" : "shifted";
      toggle.setAttribute("aria-expanded", String(main.classList.contains(openClass)));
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

  function installCollapsibleFilters() {
    document.querySelectorAll("#changelist-filter details[data-filter-title]").forEach(function (filter) {
      var choices = Array.from(filter.querySelectorAll("li"));
      var selected = filter.querySelector("li.selected");

      // the first choice is "All", only open groups that have a real filter applied
      filter.open = Boolean(selected && selected !== choices[0]);
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    installConfigurationSearch();
    installNavigationSearch();
    installGlobalSearchShortcut();
    installCollapsibleFilters();
  });
})();
