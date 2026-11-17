(function () {
  "use strict";

  let markdownEngine = null;
  const states = new WeakMap();
  const localDelay = 80;
  const serverDelay = 650;

  function csrfToken() {
    const name = "csrftoken=";
    const cookie = document.cookie
      .split(";")
      .map((value) => value.trim())
      .find((value) => value.startsWith(name));
    return cookie ? decodeURIComponent(cookie.slice(name.length)) : "";
  }

  function editorContent(editor) {
    if (typeof editor.getMarkdown === "function") {
      return editor.getMarkdown();
    }
    return editor.cm ? editor.cm.getValue() : "";
  }

  function previewSurface(editor) {
    if (!editor.preview || !editor.preview.length) return null;
    return editor.preview.get(0);
  }

  function previewContainer(editor) {
    if (!editor.previewContainer || !editor.previewContainer.length) {
      return null;
    }
    return editor.previewContainer.get(0);
  }

  function stateFor(editor) {
    let state = states.get(editor);
    if (!state) {
      state = {
        content: null,
        controller: null,
        host: null,
        localTimer: null,
        requestNumber: 0,
        shell: null,
        timer: null,
      };
      states.set(editor, state);
    }
    return state;
  }

  function scrollRatio(scrollTop, scrollHeight, clientHeight) {
    const range = scrollHeight - clientHeight;
    return range > 0 ? Math.min(1, Math.max(0, scrollTop / range)) : 0;
  }

  function syncPreview(editor) {
    const surface = previewSurface(editor);
    const info = editor.cm?.getScrollInfo();
    if (!surface || !info) return;

    const ratio = scrollRatio(info.top, info.height, info.clientHeight);
    const targetTop = ratio * (surface.scrollHeight - surface.clientHeight);
    if (Math.abs(surface.scrollTop - targetTop) >= 1) {
      surface.scrollTop = targetTop;
    }
  }

  function currentTheme() {
    const theme = document.documentElement.dataset.theme;
    if (theme === "dark" || theme === "light") return theme;
    return window.matchMedia?.("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
  }

  function applyTheme(state) {
    if (!state.shell) return;
    const theme = currentTheme();
    state.shell.dataset.theme = theme;
    state.shell.classList.toggle("dark", theme === "dark");
    state.shell.classList.toggle("dark-mode", theme === "dark");
    state.shell.classList.toggle("light", theme === "light");
    state.shell.classList.toggle("light-mode", theme === "light");
  }

  function sanitizePreviewHtml(html) {
    const template = document.createElement("template");
    template.innerHTML = String(html || "");
    template.content
      .querySelectorAll(
        "script, style, link, meta, base, object, embed, form, input, button, textarea",
      )
      .forEach((element) => element.remove());

    template.content.querySelectorAll("*").forEach(function (element) {
      Array.from(element.attributes).forEach(function (attribute) {
        const name = attribute.name.toLowerCase();
        const value = attribute.value.trim().toLowerCase();
        if (
          name.startsWith("on") ||
          name === "srcdoc" ||
          (["href", "src", "xlink:href"].includes(name) &&
            (value.startsWith("javascript:") ||
              value.startsWith("data:text/html")))
        ) {
          element.removeAttribute(attribute.name);
        }
      });
      if (element.tagName === "A") {
        element.classList.add("link");
        element.setAttribute("target", "_blank");
        element.setAttribute("rel", "noopener noreferrer");
      }
    });

    template.content.querySelectorAll("img[data-src]").forEach(function (image) {
      const source = image.getAttribute("data-src")?.trim() || "";
      const normalized = source.toLowerCase();
      if (
        source &&
        !normalized.startsWith("javascript:") &&
        !normalized.startsWith("data:text/html")
      ) {
        image.setAttribute("src", source);
      }
      image.removeAttribute("data-src");
      image.removeAttribute("lazyload");
    });
    return template.innerHTML;
  }

  function localMarkdown(editor) {
    const editormd = markdownEngine || window.editormd;
    const settings = editor.settings || {};
    if (!editormd?.$marked || !editormd.markedRenderer) return "";

    const rendererOptions = {
      toc: settings.toc,
      tocm: settings.tocm,
      tocStartLevel: settings.tocStartLevel,
      taskList: settings.taskList,
      emoji: settings.emoji,
      tex: settings.tex,
      pageBreak: settings.pageBreak,
      atLink: settings.atLink,
      emailLink: settings.emailLink,
      flowChart: false,
      sequenceDiagram: false,
      previewCodeHighlight: false,
    };
    const options = {
      renderer: editormd.markedRenderer([], rendererOptions),
      gfm: settings.gfm !== false,
      tables: true,
      breaks: true,
      pedantic: false,
      sanitize: false,
      smartLists: true,
      smartypants: true,
    };
    return sanitizePreviewHtml(editormd.$marked(editorContent(editor), options));
  }

  function createPreview(editor, state) {
    const container = previewContainer(editor);
    const assets = document.getElementById("redefine-markdown-preview-assets");
    if (!container || !assets) return false;

    const host = document.createElement("div");
    host.className = "redefine-markdown-preview-host";
    const shadow = host.attachShadow({ mode: "open" });
    shadow.appendChild(assets.content.cloneNode(true));

    const shell = document.createElement("div");
    shell.className = "redefine-preview-theme";
    shell.innerHTML = [
      '<main class="post-page-container markdown-preview-page box-border w-full">',
      '<div class="article-content-container">',
      '<div class="article-content markdown-body px-2 sm:px-6 md:px-8 pb-8" data-preview-content></div>',
      "</div>",
      "</main>",
    ].join("");
    shadow.appendChild(shell);
    container.replaceChildren(host);

    state.host = host;
    state.shell = shell;
    state.content = shell.querySelector("[data-preview-content]");
    applyTheme(state);

    if (window.ResizeObserver) {
      const observer = new ResizeObserver(function () {
        syncPreview(editor);
      });
      observer.observe(host);
      state.resizeObserver = observer;
    }
    return true;
  }

  function updatePreview(editor, state, html) {
    if (!state.content) return;
    state.content.innerHTML = sanitizePreviewHtml(html);
    window.requestAnimationFrame(function () {
      syncPreview(editor);
    });
  }

  async function requestServerPreview(editor, mode, state, requestNumber) {
    const config = window.redefineMarkdownPreviewConfig;
    if (!config?.url) return;

    state.controller = new AbortController();
    const payload = new URLSearchParams();
    payload.set("content", editorContent(editor));
    payload.set("mode", mode);
    payload.set("fragment", "1");

    try {
      const response = await fetch(config.url, {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8",
          "X-CSRFToken": csrfToken(),
        },
        body: payload.toString(),
        signal: state.controller.signal,
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const html = await response.text();
      if (requestNumber === state.requestNumber) {
        updatePreview(editor, state, html);
      }
    } catch (error) {
      if (error.name !== "AbortError") {
        console.error("Markdown preview failed", error);
      }
    }
  }

  function render(editor, mode, immediate) {
    if (!editor) return;
    const state = stateFor(editor);
    window.clearTimeout(state.localTimer);
    if (immediate) {
      updatePreview(editor, state, localMarkdown(editor));
    } else {
      state.localTimer = window.setTimeout(function () {
        updatePreview(editor, state, localMarkdown(editor));
      }, localDelay);
    }

    state.controller?.abort();
    window.clearTimeout(state.timer);
    const requestNumber = ++state.requestNumber;
    state.timer = window.setTimeout(
      () => requestServerPreview(editor, mode || "article", state, requestNumber),
      serverDelay,
    );
  }

  function attach(editor, mode, originalChange) {
    const surface = previewSurface(editor);
    const wrapper = editor.editor?.get(0);
    if (!surface || !wrapper || !editor.cm) return;

    const state = stateFor(editor);
    if (!createPreview(editor, state)) return;
    surface.classList.add("redefine-live-preview");
    wrapper.classList.add("redefine-live-preview-ready");

    editor.cm.on("change", function () {
      editor.cm.save();
      originalChange?.call(editor);
      render(editor, mode);
    });
    editor.cm.on("scroll", function () {
      syncPreview(editor);
    });

    const themeObserver = new MutationObserver(function () {
      applyTheme(state);
    });
    themeObserver.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["class", "data-theme"],
    });
    state.themeObserver = themeObserver;
    render(editor, mode, true);
  }

  window.redefineMarkdownPreview = { attach, render };

  function editorMode(id, options) {
    if (options?.redefinePreviewMode) return options.redefinePreviewMode;
    const wrapper = document.getElementById(id);
    if (wrapper?.classList.contains("standalone-page-translation-editor")) {
      return "page";
    }
    return document.body.classList.contains("model-standalonepage")
      ? "page"
      : "article";
  }

  function installEditorHook() {
    const editorFactory = window.editormd;
    if (typeof editorFactory !== "function") return false;
    if (editorFactory.redefinePreviewHook) return true;
    markdownEngine = editorFactory;

    const wrappedEditor = function (id, options) {
      const settings = options || {};
      const mode = editorMode(id, settings);
      const originalLoad = settings.onload;
      const originalChange = settings.onchange;
      const wrapper = document.getElementById(id);

      wrapper?.classList.add("redefine-live-preview-host");
      settings.syncScrolling = false;
      settings.onload = function () {
        originalLoad?.apply(this, arguments);
        attach(this, mode, originalChange);
      };
      delete settings.onchange;
      return editorFactory(id, settings);
    };

    Object.assign(wrappedEditor, editorFactory);
    wrappedEditor.redefinePreviewHook = true;
    window.editormd = wrappedEditor;
    return true;
  }

  let hookAttempts = 0;
  function waitForEditor() {
    if (installEditorHook()) return;
    hookAttempts += 1;
    if (hookAttempts < 200) window.setTimeout(waitForEditor, 25);
  }
  waitForEditor();
})();
