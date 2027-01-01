// run production modules against small DOM fixtures, so regressions stay testable without npm packages
const assert = require("node:assert/strict");
const { existsSync, readFileSync } = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const blogRoot = [
  path.join(__dirname, "../pangbaiblog/blog"),
  path.join(__dirname, "../blog"),
].find(existsSync);
if (!blogRoot) throw new Error("Could not locate the Django blog application.");
const jsRoot = path.join(blogRoot, "static/js");
const source = (name) => readFileSync(path.join(jsRoot, name), "utf8");
const flush = () => new Promise((resolve) => setImmediate(resolve));
const withoutImports = (value) => value.replace(/^import[\s\S]*?;\r?\n/gm, "");
const loadThemeState = (context) =>
  vm.runInContext(
    source("themeState.js").replaceAll("export const ", "const "),
    context,
  );

test("article reactions keep Waline's default layout and vote behavior", () => {
  const script = source("article-reaction.js");
  const styles = readFileSync(
    path.join(blogRoot, "static/css/article-reaction.css"),
    "utf8",
  );
  const template = readFileSync(
    path.join(blogRoot, "templates/components/comments/reaction.html"),
    "utf8",
  );

  assert.match(script, /STORAGE_KEY = "WALINE_REACTION"/);
  assert.match(script, /body: JSON\.stringify\(\{ index: index \}\)/);
  assert.match(script, /delete reactions\[path\]/);
  assert.match(template, /for option in site\.article_reaction_options/);
  assert.match(template, /class="wl-reaction-item"/);
  assert.match(template, /option\.image_url/);
  assert.match(template, /referrerpolicy="no-referrer"/);
  assert.match(styles, /\.wl-reaction-item:hover img,[\s\S]*?transform: scale\(1\.15\)/);
  assert.match(styles, /\.wl-reaction-img \{[\s\S]*?width: 42px;[\s\S]*?height: 42px;/);
});

test("TOC toggle is visible on desktop and hidden where the TOC itself is hidden", () => {
  const styles = readFileSync(path.join(blogRoot, "static/css/style.css"), "utf8");
  const tools = readFileSync(
    path.join(blogRoot, "templates/pages/post/post-tools.html"),
    "utf8",
  );

  assert.doesNotMatch(
    styles,
    /\.post-tools-container \.article-tools-list li\.page-aside-toggle \{\s*display: none;\s*\}/,
  );
  assert.match(styles, /@media \(max-width: 768px\)[\s\S]*?page-aside-toggle[\s\S]*?display: none !important/);
  assert.match(tools, /site\.toc_enabled and article\.toc/);
  assert.match(tools, /button type="button" class="page-aside-toggle-button"/);
  assert.match(styles, /\.page-container \.post-tools \{[\s\S]*?z-index: 1005;/);
});

test("trusted embeds fill the article width in compiled CSS", () => {
  const styles = readFileSync(path.join(blogRoot, "static/css/style.css"), "utf8");

  assert.match(
    styles,
    /\.markdown-body iframe\.trusted-embed \{[\s\S]*?width: 100%;[\s\S]*?aspect-ratio: 16 \/ 9;/,
  );
});

test("standalone-page translation editors initialize existing and newly added inline rows", () => {
  const editor = source("admin/standalone-page-translations.js");
  const listeners = new Map();
  const calls = [];
  const wrappers = [];
  const makeTextarea = (id) => ({
    id,
    dataset: {
      libraryPath: "/static/mdeditor/js/lib/",
      uploadUrl: "/mdeditor/uploads/",
    },
    parentNode: {
      insertBefore: (wrapper) => wrappers.push(wrapper),
    },
  });
  const existing = makeTextarea("id_translations-0-content");
  const emptyTemplate = makeTextarea("id_translations-__prefix__-content");
  const document = {
    readyState: "loading",
    createElement: () => ({ appendChild: () => {} }),
    querySelectorAll: () => [existing, emptyTemplate],
    addEventListener: (name, callback) => listeners.set(name, callback),
  };
  const jqueryListeners = new Map();
  const jquery = () => ({
    on: (name, callback) => jqueryListeners.set(name, callback),
  });
  const window = {
    django: { jQuery: jquery },
    editormd: (id, options) => calls.push({ id, options }),
    setTimeout,
  };
  const context = vm.createContext({ document, window, console, setTimeout });
  vm.runInContext(editor, context);
  listeners.get("DOMContentLoaded")();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].id, "id_translations-0-content-wmd-wrapper");
  assert.equal(calls[0].options.watch, false);
  assert.equal(existing.dataset.markdownEditorReady, "true");
  assert.equal(emptyTemplate.dataset.markdownEditorReady, undefined);

  const added = makeTextarea("id_translations-1-content");
  jqueryListeners.get("formset:added")(
    {},
    { get: () => ({ querySelectorAll: () => [added] }) },
    "translations",
  );
  assert.equal(calls.length, 2);
  assert.equal(calls[1].id, "id_translations-1-content-wmd-wrapper");
});

test("leaving a restored article renews image leases without discarding it", () => {
  const digest = "a".repeat(64);
  const markdown = "![image](/resources/content-images/" + digest + ".png)";
  const form = { querySelector: () => ({ CodeMirror: { getValue: () => markdown } }) };
  let leave, sent;
  const context = {
    window: {
      redefineEditorImages: { abandonUrl: "/images/abandon/" },
      addEventListener(event, fn) { if (event === "pagehide") leave = fn; },
      setTimeout() {},
    },
    document: {
      addEventListener() {},
      querySelector: selector => selector === "#articlemodel_form" ? form :
        selector.includes("csrfmiddlewaretoken") ? { value: "token" } : null,
    },
    MutationObserver: class { observe() {} },
    FormData,
    navigator: { sendBeacon(url, body) { sent = body; } },
  };
  vm.runInNewContext(source("admin/article-images.js"), context);
  leave();
  assert.equal(sent.get("keep"), "1");
  assert.deepEqual(sent.getAll("digest"), [digest]);
  assert.ok(sent.get("draft_id"));
});

test("article editors support paste, drop, upload, and reusable image library", () => {
  const editorImages = source("admin/article-images.js");
  const adminTemplate = readFileSync(
    path.join(blogRoot, "templates/admin/base_site.html"),
    "utf8",
  );

  assert.match(editorImages, /addEventListener\("paste"/);
  assert.match(editorImages, /addEventListener\("drop"/);
  assert.match(editorImages, /addEventListener\("pagehide", leaveEditor\)/);
  assert.match(editorImages, /navigator\.sendBeacon/);
  assert.match(editorImages, /data\.append\("draft_id", draftId\)/);
  assert.match(editorImages, /data\.append\("folder_id"/);
  assert.match(editorImages, /editormd-image-file/);
  assert.match(editorImages, /openLibrary\(editor\)/);
  assert.match(editorImages, /createFolder/);
  assert.match(editorImages, /renameFolder/);
  assert.match(editorImages, /editor-image-folders/);
  assert.match(editorImages, /editor-image-upload-folder/);
  assert.match(editorImages, /editor-image-move-field/);
  assert.match(editorImages, /\.editormd-menu \[name="image"\]/);
  assert.match(editorImages, /tools\.className = "editor-image-menu"/);
  assert.match(editorImages, /document\.body\.append\(tools\)/);
  assert.match(editorImages, /stopImmediatePropagation\(\)/);
  assert.match(editorImages, /toggleImageMenu\(imageButton, tools\)/);
  assert.doesNotMatch(editorImages, /wrapper\.prepend\(tools\)/);
  assert.match(editorImages, /image\.move_url/);
  assert.match(editorImages, /image\.delete_url/);
  assert.match(adminTemplate, /redefineEditorImages/);
  assert.match(adminTemplate, /mdeditor_image_list/);
  assert.match(adminTemplate, /mdeditor_image_folder_create/);
});

test("draft box uses the admin endpoint and waits for an acknowledged revision", () => {
  const drafts = source("admin/article-drafts.js");
  const box = readFileSync(path.join(blogRoot, "templates/admin/blog/articlemodel/draft_box.html"), "utf8");
  assert.match(box, /blog_articlemodel_drafts/);
  assert.match(box, /js\/admin\/article-drafts\.js/);
  assert.match(drafts, /sent === acknowledged/);
  assert.match(drafts, /event\.preventDefault\(\)/);
  assert.match(drafts, /window\.addEventListener\("beforeunload"/);
  assert.match(drafts, /"category"/);
  assert.match(drafts, /"tags"/);
  assert.match(drafts, /tools\.dataset\.user/);
  assert.match(drafts, /localStorage\.getItem\(storageKey\) === raw/);
});

test("custom TOC widths only override the desktop layout", () => {
  const overrides = readFileSync(
    path.join(blogRoot, "templates/components/header/theme-overrides.html"),
    "utf8",
  );
  assert.match(
    overrides,
    /@media \(min-width: 769px\) \{[\s\S]*?\.post-page-container\.show-toc \.article-content-container \{[\s\S]*?width: calc\(100% - var\(--site-toc-sidebar-width\)\) !important;/,
  );
});

test("footer runtime refreshes the displayed values without duplicate intervals", () => {
  const main = source("main.js");
  const runtime = source("tools/runtime.js");
  assert.match(main, /import initFooterRuntime from "\.\/tools\/runtime\.js"/);
  assert.match(main, /initFooterRuntime\(\)/);
  assert.match(runtime, /new Intl\.NumberFormat\("en-US"/);
  assert.match(runtime, /let runtimeTimer = null/);
  assert.match(runtime, /export default function initFooterRuntime/);
  assert.doesNotMatch(runtime, /setInterval/);
  assert.match(
    runtime,
    /runtimeTimer = window\.setTimeout\(footerRuntime, 1000\)/,
  );
});

test("short pages keep a stable mobile viewport height without a scripted footer margin", () => {
  const base = readFileSync(path.join(blogRoot, "templates/base.html"), "utf8");
  const styles = readFileSync(
    path.join(blogRoot, "static/css/style.css"),
    "utf8",
  );
  const utils = source("utils.js");
  assert.match(base, /main-content-container[^\n]*stable-viewport-height/);
  assert.doesNotMatch(base, /main-content-container[^\n]*min-h-dvh/);
  assert.match(styles, /\.main-content-container \{[\s\S]*?min-height: 100vh;/);
  assert.match(
    styles,
    /@supports \(min-height: 100lvh\)[\s\S]*?min-height: 100lvh;/,
  );
  assert.doesNotMatch(utils, /initPageHeightHandle/);
  assert.doesNotMatch(
    utils,
    /\.main-content-footer["']\)[\s\S]*?style\.marginTop/,
  );
});

test("article avatars use the generated non-shrinking utility from upstream", () => {
  const article = readFileSync(
    path.join(blogRoot, "templates/pages/post/article-content.html"),
    "utf8",
  );
  const tailwind = readFileSync(
    path.join(blogRoot, "static/css/build/tailwind.css"),
    "utf8",
  );
  assert.match(article, /class="avatar[^\"]*\bshrink-0\b/);
  assert.doesNotMatch(article, /\bflex-shrink-0\b/);
  assert.match(tailwind, /\.shrink-0\{flex-shrink:0\}/);
});

test("bookmarks stay pinned to the Redefine 2.8.2 layout", () => {
  const bookmarks = readFileSync(
    path.join(blogRoot, "templates/pages/bookmarks/bookmarks.html"),
    "utf8",
  );
  const bookmarkCss = readFileSync(
    path.join(blogRoot, "static/css/layout/bookmarks.css"),
    "utf8",
  );
  const overrides = readFileSync(
    path.join(blogRoot, "templates/components/header/theme-overrides.html"),
    "utf8",
  );
  assert.match(bookmarks, /bookmark-card-link/);
  assert.match(bookmarks, /bookmark-card-image/);
  assert.match(bookmarks, /md:w-48 flex-shrink-0 md:sticky/);
  assert.match(bookmarks, /hover:text-primary transition-all duration-200/);
  assert.doesNotMatch(bookmarks, /hover:scale-102/);
  assert.match(overrides, /--radius-lg: \.5rem;/);
  assert.match(overrides, /--radius-xl: \.75rem;/);
  assert.match(overrides, /--radius-2xl: 1rem;/);
  assert.match(bookmarks, /hover:-translate-y-1[^\"]*bookmark-card/);
  assert.match(bookmarks, /group-hover:scale-105[^\"]*bookmark-card-image/);
  assert.match(bookmarks, /css\/layout\/bookmarks\.css/);
  assert.match(bookmarkCss, /\.bookmark-nav-item \{[\s\S]*?transition-property:\s*all/);
  assert.match(bookmarkCss, /\.bookmark-nav-item \{[\s\S]*?transition-duration:\s*0\.2s/);
  assert.doesNotMatch(bookmarkCss, /\.bookmark-nav-item:hover[\s\S]*?scale:/);
  assert.match(bookmarkCss, /\.bookmarks-page \.bookmark-card/);
  assert.match(bookmarkCss, /transition-duration:\s*0\.3s/);
  assert.match(
    overrides,
    /'Geist Variable', 'Noto Sans SC', -apple-system, system-ui/,
  );
});

test("the empty home page uses a spacious standalone state instead of an article card", () => {
  const home = readFileSync(
    path.join(blogRoot, "templates/pages/home/home-content.html"),
    "utf8",
  );
  const styles = readFileSync(
    path.join(blogRoot, "static/css/style.css"),
    "utf8",
  );
  assert.match(home, /<li class="home-empty-state">/);
  assert.doesNotMatch(home, /home-article-item text-center list-none/);
  assert.match(home, /fa-folder-open home-empty-state-icon/);
  assert.doesNotMatch(home, /<span class="home-empty-state-icon"/);
  assert.match(
    styles,
    /\.home-empty-state \{[\s\S]*?min-height: clamp\(240px, 34vh, 340px\);/,
  );
  assert.match(
    styles,
    /\.home-empty-state \{[\s\S]*?background: var\(--background-color-transparent\);[\s\S]*?backdrop-filter: blur\(10px\);/,
  );
  assert.match(
    styles,
    /\.home-empty-state-icon \{[^}]*color: var\(--third-text-color\);[^}]*font-size: 2rem;/,
  );
  assert.doesNotMatch(styles, /\.home-empty-state-icon \{[^}]*background:/);
  assert.match(styles, /\.home-empty-state-copy \{[\s\S]*?gap: 8px;/);
});

test("profile avatars use the cropper and transparent-image background", () => {
  const profile = readFileSync(
    path.join(blogRoot, "templates/comments/profile.html"),
    "utf8",
  );
  const script = source("profile.js");
  const styles = readFileSync(
    path.join(blogRoot, "static/css/profile.css"),
    "utf8",
  );
  const commentStyles = readFileSync(
    path.join(blogRoot, "static/css/internal-comments.css"),
    "utf8",
  );
  assert.match(profile, /data-avatar-trigger/);
  assert.match(profile, /data-avatar-cropper/);
  assert.match(profile, /data-crop-canvas/);
  assert.doesNotMatch(profile, /profile-preview-picker/);
  assert.doesNotMatch(profile, /fa-crop-simple/);
  assert.doesNotMatch(profile, /profile-avatar-hint/);
  assert.doesNotMatch(profile, /profile-heading-icon/);
  assert.match(profile, /page-title-header profile-heading-title/);
  assert.match(profile, /field\.name == "old_password"[\s\S]*?password_reset/);
  assert.match(script, /cropX\.value/);
  assert.match(script, /canvas\.toDataURL\("image\/webp"/);
  assert.match(script, /document\.body\.appendChild\(modal\)/);
  assert.match(
    styles,
    /\.profile-avatar-preview\.has-image \{ background: var\(--background-color\); \}/,
  );
  assert.match(
    styles,
    /\.profile-page \.page-template-content \{ padding: 0; \}/,
  );
  assert.match(
    commentStyles,
    /img\.wl-user-avatar \{ background: var\(--background-color\); \}/,
  );
});

class Element {
  constructor(classes = []) {
    this.classes = new Set(classes);
    this.classList = {
      add: (...names) => names.forEach((name) => this.classes.add(name)),
      remove: (...names) => names.forEach((name) => this.classes.delete(name)),
      contains: (name) => this.classes.has(name),
      toggle: (name, force = !this.classes.has(name)) => {
        force ? this.classes.add(name) : this.classes.delete(name);
        return force;
      },
      [Symbol.iterator]: () => this.classes.values(),
    };
    this.listeners = new Map();
    this.dataset = {};
    this.style = {};
    this.value = "";
    this.innerHTML = "";
    this.attributes = {};
  }
  addEventListener(type, handler, { signal } = {}) {
    if (signal?.aborted) return;
    const handlers = this.listeners.get(type) || new Set();
    handlers.add(handler);
    this.listeners.set(type, handlers);
    signal?.addEventListener("abort", () => handlers.delete(handler), {
      once: true,
    });
  }
  removeEventListener(type, handler) {
    this.listeners.get(type)?.delete(handler);
  }
  emit(type, target = this) {
    for (const handler of this.listeners.get(type) || []) {
      handler({ target, preventDefault() {}, stopPropagation() {} });
    }
  }
  getAttribute(name) {
    return this.attributes[name] ?? null;
  }
  setAttribute(name, value) {
    this.attributes[name] = value;
  }
  focus() {
    this.focused = true;
  }
  querySelector() {
    return null;
  }
  querySelectorAll() {
    return [];
  }
}

test("TOC toggle uses one real button listener and changes the article layout", () => {
  const button = new Element();
  const icon = new Element(["fa-regular", "fa-outdent"]);
  const bar = new Element(["page-aside-toggle"]);
  bar.querySelector = (selector) =>
    selector === ".page-aside-toggle-button" ? button : null;
  const post = new Element(["post-page-container"]);
  const main = new Element(["main-content"]);
  const document = {
    querySelector: (selector) =>
      ({
        ".page-aside-toggle": bar,
        ".page-aside-toggle i": icon,
        ".post-page-container": post,
        ".article-content-container": new Element(),
        ".main-content": main,
      })[selector] || null,
  };
  const styleStatus = { isOpenPageAside: false };
  const context = vm.createContext({
    document,
    AbortController,
    styleStatus,
    setStyleStatus() {},
  });
  vm.runInContext(
    withoutImports(source("tools/tocToggle.js")).replace(
      "export function initTocToggle",
      "function initTocToggle",
    ),
    context,
  );
  context.initTocToggle();
  context.initTocToggle();
  assert.equal(button.listeners.get("click").size, 1);
  button.emit("click");
  assert.equal(post.classList.contains("show-toc"), true);
  assert.equal(main.classList.contains("has-toc"), true);
  assert.equal(button.getAttribute("aria-expanded"), "true");
});

function searchFixture(fetch) {
  const input = new Element();
  const result = new Element();
  const overlay = new Element();
  const trigger = new Element();
  const close = new Element();
  const document = new Element();
  document.body = new Element();
  document.querySelector = (selector) =>
    ({
      ".search-input": input,
      ".search-pop-overlay": overlay,
      ".popup-btn-close": close,
    })[selector] || null;
  document.querySelectorAll = () => [trigger];
  document.getElementById = () => result;
  const window = new Element();
  const context = vm.createContext({
    document,
    window,
    AbortController,
    fetch,
    console: { warn() {} },
    // Run the short search debounce while ignoring the focus animation timer.
    setTimeout(callback, delay) {
      if (delay < 500) callback();
      return 1;
    },
    clearTimeout() {},
    config: { root: "/", path: "/search.json" },
    theme: { navbar: { search: { top_n_per_article: 3 } } },
  });
  vm.runInContext(
    source("tools/localSearch.js").replace("export default ", ""),
    context,
  );
  context.initLocalSearch();
  return { context, input, result, overlay, trigger, close };
}

const response = (rows) => ({
  ok: true,
  text: async () => JSON.stringify(rows),
});

test("search renders a query typed before the index arrives, with one pending request", async () => {
  let resolve;
  let requests = 0;
  const fixture = searchFixture(() => {
    requests++;
    return new Promise((done) => {
      resolve = done;
    });
  });
  fixture.trigger.emit("click");
  fixture.trigger.emit("click");
  fixture.input.value = "needle";
  fixture.input.emit("input");
  assert.equal(requests, 1);
  resolve(
    response([{ title: "needle article", content: "", url: "/needle/" }]),
  );
  await flush();
  assert.match(fixture.result.innerHTML, /search-keyword.*needle/);
  assert.match(fixture.result.innerHTML, /href="\/needle\/"/);
});

test("search prioritizes complete phrase matches before loose word hit counts", async () => {
  const fixture = searchFixture(async () =>
    response([
      { title: "complete", content: "alpha beta", url: "/complete/" },
      {
        title: "loose",
        content: "alpha alpha alpha separated beta beta beta",
        url: "/loose/",
      },
    ]),
  );
  fixture.input.value = "alpha beta";
  fixture.trigger.emit("click");
  await flush();
  const html = fixture.result.innerHTML;
  assert.ok(html.indexOf("/complete/") < html.indexOf("/loose/"));
});

test("search escapes indexed text and preserves encoded and absolute URLs", async () => {
  const fixture = searchFixture(async () =>
    response([
      {
        title: '<img src=x onerror=alert(1)> needle & "title"',
        content: "",
        url: "/a%22b%2Fc/",
      },
      {
        title: '<unsafe> & "unhighlighted"',
        content: "needle",
        url: "https://example.com/a?x=1&y=2",
      },
    ]),
  );
  fixture.input.value = "needle";
  fixture.trigger.emit("click");
  await flush();
  const html = fixture.result.innerHTML;
  assert.ok(!html.includes("<img"));
  assert.match(html, /&lt;img src=x onerror=alert\(1\)&gt;/);
  assert.match(html, /&lt;unsafe&gt; &amp; &quot;unhighlighted&quot;/);
  assert.match(html, /href="\/a%22b%2Fc\/"/);
  assert.match(html, /href="https:\/\/example.com\/a\?x=1&amp;y=2"/);
});

test("failed search requests show a retry state and can be retried on reopening", async () => {
  let requests = 0;
  const fixture = searchFixture(async () =>
    ++requests === 1
      ? { ok: false, status: 503 }
      : response([{ title: "needle", content: "", url: "/recovered/" }]),
  );
  fixture.input.value = "needle";
  fixture.trigger.emit("click");
  await flush();
  assert.match(fixture.result.innerHTML, /role="status"/);
  fixture.close.emit("click");
  fixture.trigger.emit("click");
  await flush();
  assert.equal(requests, 2);
  assert.match(fixture.result.innerHTML, /\/recovered\//);
});

test("search refresh aborts old requests and prevents stale result writes", async () => {
  const pending = [];
  const fixture = searchFixture(
    (url, { signal }) =>
      new Promise((resolve) => {
        pending.push({ resolve, signal });
      }),
  );
  fixture.input.value = "needle";
  fixture.trigger.emit("click");
  fixture.context.initLocalSearch();
  assert.equal(pending[0].signal.aborted, true);
  assert.equal(fixture.overlay.classList.contains("active"), false);
  fixture.trigger.emit("click");
  assert.equal(pending.length, 2);
  pending[1].resolve(
    response([{ title: "needle new", content: "", url: "/new/" }]),
  );
  await flush();
  pending[0].resolve(
    response([{ title: "needle stale", content: "", url: "/stale/" }]),
  );
  await flush();
  assert.match(fixture.result.innerHTML, /\/new\//);
  assert.ok(!fixture.result.innerHTML.includes("/stale/"));
});

test("tabs respond to icon clicks, preserve nested tabs, and bind once across refreshes", () => {
  const document = new Element();
  const tabs = new Element();
  const nav = new Element();
  const oldItem = new Element(["active"]);
  const newItem = new Element();
  const link = new Element(["#pane-2"]);
  link.parentElement = newItem;
  link.closest = () => tabs;
  const first = new Element(["active"]);
  const second = new Element();
  first.id = "pane-1";
  second.id = "pane-2";
  first.closest = second.closest = () => tabs;
  const nested = new Element(["active"]);
  nested.closest = () => new Element();
  nav.querySelectorAll = () => [link];
  nav.querySelector = () =>
    oldItem.classList.contains("active") ? oldItem : newItem;
  tabs.querySelectorAll = () => [first, second, nested];
  document.querySelectorAll = () => [nav];
  let refresh;
  const swup = {
    hooks: {
      on(name, handler) {
        refresh = handler;
      },
    },
  };
  const context = vm.createContext({
    document,
    AbortController,
    swup,
    window: { swup },
  });
  vm.runInContext(source("plugins/tabs.js"), context);
  document.emit("DOMContentLoaded");
  refresh();
  assert.equal(link.listeners.get("click").size, 1);
  link.emit("click", new Element()); // nested icon is the event target
  assert.equal(oldItem.classList.contains("active"), false);
  assert.equal(newItem.classList.contains("active"), true);
  assert.equal(first.classList.contains("active"), false);
  assert.equal(second.classList.contains("active"), true);
  assert.equal(nested.classList.contains("active"), true);
});

test("bookmark navigation keeps the Redefine 2.8.2 scroll behavior", () => {
  const firstNav = new Element();
  const secondNav = new Element();
  firstNav.attributes["data-category"] = "first";
  secondNav.attributes["data-category"] = "second";
  firstNav.dataset.category = "first";
  secondNav.dataset.category = "second";

  const window = new Element();
  window.scrollY = 150;
  window.innerHeight = 500;
  window.location = { hash: "" };
  window.setTimeout = (callback) => callback();
  const section = (id, top) => ({
    id,
    offsetTop: top,
    offsetHeight: 300,
  });
  const sections = [section("first", 200), section("second", 600)];
  const page = {
    querySelectorAll: (selector) =>
      selector === ".bookmark-nav-item" ? [firstNav, secondNav] : sections,
  };
  const document = {
    querySelector: (selector) => (selector === ".bookmarks-page" ? page : null),
  };
  const context = vm.createContext({
    document,
    window,
    AbortController,
    setTimeout: (callback) => callback(),
    clearTimeout() {},
  });
  vm.runInContext(
    source("layouts/bookmarkNav.js").replace("export default ", ""),
    context,
  );

  context.initBookmarkNav();
  assert.equal(firstNav.classList.contains("bg-second-background-color"), true);
  assert.equal(secondNav.classList.contains("bg-second-background-color"), false);
  assert.equal(firstNav.listeners.has("click"), false);
  assert.equal(secondNav.listeners.has("click"), false);

  window.scrollY = 550;
  window.emit("scroll");
  assert.equal(firstNav.classList.contains("bg-second-background-color"), false);
  assert.equal(secondNav.classList.contains("bg-second-background-color"), true);

  context.initBookmarkNav();
  assert.equal(window.listeners.get("scroll").size, 1);
});

test("disabling code copying does not disable highlighting or folding during page refresh", () => {
  const document = new Element();
  document.documentElement = new Element();
  document.documentElement.dataset.codeBlockCopy = "false";
  document.getElementById = () => null;
  const copy = new Element();
  const fold = new Element();
  const controls = new Element();
  controls.querySelector = (selector) =>
    selector === ".copy-button" ? copy : fold;
  const figure = new Element(["highlight", "plaintext"]);
  const line = { textContent: "hello" };
  figure.querySelectorAll = () => [line];
  const container = new Element();
  container.querySelectorAll = () => [figure];
  container.querySelector = () => controls;
  document.querySelectorAll = () => [container];
  const noop = () => {};
  const context = vm.createContext({
    document,
    window: {
      theme: { articles: { code_block: { copy: false } } },
      hljs: { getLanguage: () => true },
      swup: {},
    },
    console,
    localStorage: { getItem: () => null, setItem() {} },
    initUtils: noop,
    initModeToggle: noop,
    initScrollTopBottom: noop,
    initLanguageSwitcher: noop,
    initBookmarkNav: noop,
    destroyTyped: noop,
    initTyped: noop,
    initHomeBanner: noop,
    updateArticleExpiration: noop,
    initLocalSearch: noop,
    initLazyLoad: noop,
  });
  vm.runInContext(
    source("tools/codeBlock.js").replace("export default initCopyCode;", ""),
    context,
  );
  loadThemeState(context);
  vm.runInContext(
    withoutImports(source("main.js")).replace(
      "export const main",
      "const main",
    ),
    context,
  );
  vm.runInContext("main.refresh(); main.refresh();", context);
  assert.equal(copy.hidden, true);
  assert.equal(figure.dataset.highlighted, "true");
  assert.equal(fold.listeners.get("click").size, 1);
  fold.emit("click");
  assert.equal(controls.classList.contains("folded"), true);
});

function modeFixture(defaultMode, savedStatus, systemDark = false) {
  const media = new Element();
  media.matches = systemDark;
  const window = {
    theme: { colors: { default_mode: defaultMode } },
    matchMedia: () => media,
  };
  const document = new Element();
  document.documentElement = new Element();
  const localStorage = {
    getItem: () =>
      savedStatus === undefined ? null : JSON.stringify(savedStatus),
    setItem() {},
  };
  const context = vm.createContext({
    document,
    window,
    localStorage,
    console,
    AbortController,
  });
  loadThemeState(context);
  vm.runInContext(
    withoutImports(source("main.js")).replace(
      "export const main",
      "const main",
    ),
    context,
  );
  vm.runInContext(
    withoutImports(source("tools/lightDarkSwitch.js"))
      .replace("export const ModeToggle", "const ModeToggle")
      .replace("export default ", ""),
    context,
  );
  context.chosen = [];
  vm.runInContext(
    `
    ModeToggle.enableDarkMode = () => chosen.push('dark');
    ModeToggle.enableLightMode = () => chosen.push('light');
    ModeToggle.initModeStatus();
    ModeToggle.initModeAutoTrigger(new AbortController().signal);
  `,
    context,
  );
  const head = readFileSync(
    path.join(blogRoot, "templates/components/header/head.html"),
    "utf8",
  );
  const earlyThemeScript = head
    .match(/<script>([\s\S]*?)<\/script>/)[1]
    .replace(
      /\{\{ site.colour_default_mode\|default:'light' \}\}/,
      defaultMode,
    );
  vm.runInContext(earlyThemeScript, context);
  return { context, media, document };
}

test("configured defaults match the first paint and runtime even against system preference", () => {
  for (const [mode, systemDark] of [
    ["light", true],
    ["dark", false],
  ]) {
    const fixture = modeFixture(mode, undefined, systemDark);
    assert.equal(fixture.context.chosen[0], mode);
    assert.equal(
      fixture.document.documentElement.getAttribute("data-theme"),
      mode,
    );
    fixture.media.emit("change");
    assert.equal(fixture.context.chosen.length, 1);
    assert.equal(
      fixture.document.documentElement.getAttribute("data-theme"),
      mode,
    );
  }
});

test("saved user color choice overrides the configured default in first paint and runtime", () => {
  const fixture = modeFixture("dark", { isDark: false }, true);
  assert.equal(fixture.context.chosen[0], "light");
  assert.equal(
    fixture.document.documentElement.getAttribute("data-theme"),
    "light",
  );
});

test("non-color saved preferences do not freeze automatic color mode", () => {
  const fixture = modeFixture(
    "auto",
    {
      isDark: false,
      isColorModeExplicit: false,
      fontSizeLevel: 2,
      isOpenPageAside: true,
    },
    true,
  );
  assert.equal(fixture.context.chosen[0], "dark");
  assert.equal(
    fixture.document.documentElement.getAttribute("data-theme"),
    "dark",
  );
  fixture.media.matches = false;
  fixture.media.emit("change");
  assert.equal(fixture.context.chosen.at(-1), "light");
});

test("invalid saved state cannot inject truthy color flags or out-of-range font levels", () => {
  const fixture = modeFixture(
    "light",
    { isDark: "false", fontSizeLevel: 100, isOpenPageAside: "false" },
    true,
  );
  assert.equal(fixture.context.chosen[0], "light");
  assert.equal(
    fixture.document.documentElement.getAttribute("data-theme"),
    "light",
  );
  assert.equal(
    vm.runInContext("main.styleStatus.fontSizeLevel", fixture.context),
    0,
  );
  assert.equal(
    vm.runInContext("main.styleStatus.isOpenPageAside", fixture.context),
    true,
  );
});

test("color initialization works without the matchMedia browser API", () => {
  const fixture = modeFixture("auto", undefined);
  delete fixture.context.window.matchMedia;
  fixture.context.chosen.length = 0;
  vm.runInContext("ModeToggle.initModeStatus()", fixture.context);
  assert.equal(fixture.context.chosen[0], "light");
});

test("manual color changes fall back to an atomic swap without view transitions", () => {
  const frames = new Map();
  let nextFrame = 0;
  const document = new Element();
  document.body = new Element(["light-mode"]);
  document.documentElement = new Element(["light", "light-mode"]);
  const window = {
    theme: { colors: { default_mode: "light" } },
    requestAnimationFrame(callback) {
      const id = ++nextFrame;
      frames.set(id, callback);
      return id;
    },
    cancelAnimationFrame(id) {
      frames.delete(id);
    },
  };
  const localStorage = { getItem: () => null, setItem() {} };
  const context = vm.createContext({
    document,
    window,
    localStorage,
    console,
    AbortController,
  });
  loadThemeState(context);
  vm.runInContext(
    withoutImports(source("tools/lightDarkSwitch.js")).replace(
      "export default ",
      "",
    ),
    context,
  );

  vm.runInContext("ModeToggle.enableDarkMode()", context);
  assert.equal(
    document.documentElement.classList.contains("theme-switching"),
    true,
  );
  assert.equal(document.body.classList.contains("dark-mode"), true);
  assert.equal(document.documentElement.getAttribute("data-theme"), "dark");

  const firstFrame = frames.values().next().value;
  frames.clear();
  firstFrame();
  assert.equal(
    document.documentElement.classList.contains("theme-switching"),
    true,
  );
  const releaseFrame = frames.values().next().value;
  frames.clear();
  releaseFrame();
  assert.equal(
    document.documentElement.classList.contains("theme-switching"),
    false,
  );
});

test("manual color changes use one coordinated view transition when supported", async () => {
  const document = new Element();
  document.body = new Element(["light-mode"]);
  document.documentElement = new Element(["light", "light-mode"]);
  let starts = 0;
  document.startViewTransition = (update) => {
    starts += 1;
    update();
    return { finished: Promise.resolve(), skipTransition() {} };
  };
  const window = {
    theme: { colors: { default_mode: "light" } },
    matchMedia: () => ({ matches: false }),
  };
  const localStorage = { getItem: () => null, setItem() {} };
  const context = vm.createContext({
    document,
    window,
    localStorage,
    console,
    AbortController,
  });
  loadThemeState(context);
  vm.runInContext(
    withoutImports(source("tools/lightDarkSwitch.js")).replace(
      "export default ",
      "",
    ),
    context,
  );

  vm.runInContext("ModeToggle.enableDarkMode()", context);
  assert.equal(starts, 1);
  assert.equal(
    document.documentElement.classList.contains("theme-switching"),
    true,
  );
  assert.equal(document.documentElement.getAttribute("data-theme"), "dark");
  await flush();
  assert.equal(
    document.documentElement.classList.contains("theme-switching"),
    false,
  );
});

test("a named DOM element exposed as window.swup is not treated as a Swup instance", () => {
  const document = new Element();
  document.getElementById = () => null;
  const context = vm.createContext({
    document,
    window: { theme: {}, swup: new Element() },
    localStorage: { getItem: () => null, setItem() {} },
    console,
    initUtils() {},
    initModeToggle() {},
    initScrollTopBottom() {},
    initBookmarkNav() {},
    destroyTyped() {},
    initTyped() {},
    initLocalSearch() {},
    initHomeBanner() {},
    updateArticleExpiration() {},
    initCopyCode() {},
    initLazyLoad() {},
  });
  loadThemeState(context);
  assert.doesNotThrow(() =>
    vm.runInContext(
      withoutImports(source("main.js")).replace(
        "export const main",
        "const main",
      ),
      context,
    ),
  );
});

test("article expiration is refreshed from the current Swup page data", () => {
  const label = new Element();
  label.textContent =
    "This post is written __DAYS__ days ago, and the content may not be up to date.";
  const expiration = new Element(["hidden"]);
  expiration.dataset.expiresAt = "2001-01-01T00:00:00Z";
  expiration.dataset.updatedAt = "2000-01-01T00:00:00Z";
  expiration.querySelector = () => label;
  const document = { querySelectorAll: () => [expiration] };
  const context = vm.createContext({ document, Date });
  vm.runInContext(
    source("layouts/articleExpiration.js").replace("export default ", ""),
    context,
  );
  context.updateArticleExpiration();
  assert.equal(expiration.classList.contains("hidden"), false);
  assert.match(
    label.textContent,
    /^This post is written \d+ days ago, and the content may not be up to date\.$/,
  );
});

test("home banner scroll action is rebound once after a page refresh", () => {
  const button = new Element();
  const target = new Element();
  let scrolls = 0;
  target.scrollIntoView = ({ behavior }) => {
    assert.equal(behavior, "smooth");
    scrolls += 1;
  };
  const document = {
    querySelector: (selector) =>
      selector === "[data-scroll-to-main]" ? button : target,
  };
  const context = vm.createContext({ document, AbortController });
  vm.runInContext(
    source("layouts/homeBanner.js").replace("export default ", ""),
    context,
  );
  context.initHomeBanner();
  context.initHomeBanner();
  assert.equal(button.listeners.get("click").size, 1);
  button.emit("click");
  assert.equal(scrolls, 1);
});

test("language switcher opens, closes, and rebinds once after a page refresh", () => {
  const trigger = new Element();
  const modal = new Element();
  const dialog = new Element();
  const option = new Element();
  const close = new Element();
  modal.hidden = true;
  modal.querySelector = (selector) =>
    ({
      ".language-switcher-dialog": dialog,
      ".language-switcher-option": option,
    })[selector] || null;
  modal.querySelectorAll = () => [close];
  const document = new Element();
  document.body = new Element();
  document.querySelector = (selector) =>
    ({
      ".tool-language-switch": trigger,
      "[data-language-switcher-modal]": modal,
    })[selector] || null;
  const window = {
    requestAnimationFrame: (callback) => callback(),
    setTimeout: (callback) => callback(),
  };
  const context = vm.createContext({ document, window, AbortController });
  vm.runInContext(
    source("tools/languageSwitcher.js").replace("export default ", ""),
    context,
  );
  context.initLanguageSwitcher();
  context.initLanguageSwitcher();
  assert.equal(trigger.listeners.get("click").size, 1);
  trigger.emit("click");
  assert.equal(modal.hidden, false);
  assert.equal(modal.classList.contains("is-open"), true);
  assert.equal(
    document.body.classList.contains("language-switcher-open"),
    true,
  );
  assert.equal(option.focused, true);
  close.emit("click");
  assert.equal(modal.hidden, true);
  assert.equal(
    document.body.classList.contains("language-switcher-open"),
    false,
  );
  assert.equal(trigger.focused, true);
});

test("navbar shrink state is recalculated after a Swup visit", () => {
  const navbar = new Element();
  navbar.getBoundingClientRect = () => ({ height: 80 });
  const body = new Element(["navbar-shrink"]);
  body.scrollTop = 0;
  const document = new Element();
  document.body = body;
  document.documentElement = { scrollTop: 200 };
  document.querySelector = (selector) =>
    selector === ".navbar-container" ? navbar : null;
  document.querySelectorAll = () => [];
  const hooks = new Map();
  const window = new Element();
  window.swup = { hooks: { on: (name, handler) => hooks.set(name, handler) } };
  const context = vm.createContext({
    document,
    window,
    navigationState: { isNavigating: false },
    anime: Object.assign(() => {}, { stagger: () => 0 }),
  });
  vm.runInContext(withoutImports(source("layouts/navbarShrink.js")), context);
  document.emit("DOMContentLoaded");
  assert.equal(body.classList.contains("navbar-shrink"), true);
  hooks.get("visit:start")();
  assert.equal(body.classList.contains("navbar-shrink"), false);
  hooks.get("page:view")();
  assert.equal(body.classList.contains("navbar-shrink"), true);
});

test("Mermaid restores source and renders the current page using the active mode", async () => {
  const attributes = new Map();
  const node = {
    textContent: "graph TD; A-->B",
    hasAttribute: (name) => attributes.has(name),
    setAttribute: (name, value) => attributes.set(name, value),
    getAttribute: (name) => attributes.get(name) ?? null,
    removeAttribute: (name) => attributes.delete(name),
  };
  const calls = [];
  const document = {
    documentElement: { getAttribute: () => "dark" },
    querySelectorAll: () => [node],
  };
  const window = {
    theme: {
      plugins: { mermaid: { enable: true } },
      mermaid: { style: { light: "default", dark: "forest" } },
    },
    mermaid: {
      initialize: (options) => calls.push(["initialize", options]),
      run: async (options) => {
        calls.push(["run", options]);
        node.textContent = "<svg>rendered</svg>";
      },
    },
  };
  const context = vm.createContext({ document, window, console });
  vm.runInContext(source("plugins/mermaid.js"), context);
  await window.redefineMermaid.render();
  assert.equal(calls[0][1].theme, "forest");
  assert.equal(calls[1][1].nodes[0], node);
  node.textContent = "stale svg";
  await window.redefineMermaid.render("neutral");
  assert.equal(calls[2][1].theme, "neutral");
  assert.equal(attributes.get("data-original-code"), "graph TD; A-->B");
});

test("audio admin blocks oversized files before the form reaches Nginx", () => {
  const script = source("admin/audio-track.js");
  assert.match(script, /data-max-bytes|dataset\.maxBytes/);
  assert.match(script, /file\.size > maxBytes/);
  assert.match(script, /setCustomValidity/);
  assert.match(script, /event\.preventDefault\(\)/);
  assert.match(script, /reportValidity/);
  assert.match(script, /data-player-colour-picker/);
  assert.match(script, /hidden\.value = picker\.value/);
  assert.match(script, /hidden\.value = ""/);
});

test("Turnstile widgets render after navigation and reset single-use tokens", () => {
  const helper = source("turnstile.js");
  const comments = source("comments/internal.js");
  assert.match(helper, /turnstile\.render/);
  assert.match(helper, /getClientRects/);
  assert.match(helper, /swup:contentReplaced/);
  assert.match(comments, /cf-turnstile-response/);
  assert.match(comments, /blogTurnstile\?\.render\(authModal\)/);
  assert.match(comments, /blogTurnstile\?\.reset/);
  assert.match(comments, /turnstile_required/);
  assert.match(comments, /data-action="member_comment/);
  assert.match(comments, /requestChallenge\(node, submit\)/);
});

test("article actions track local publication time and sync Markdown without submitting a cancelled withdrawal", () => {
  const listeners = {};
  const date = {value: "2099/12/02", addEventListener: (type, fn) => { listeners[type] = fn; }};
  const publish = {dataset: {now: "Publish", later: "Schedule"}};
  const content = {value: ""};
  const form = {
    elements: {created_at_0: date, created_at_1: {value: "12:34", addEventListener() {}}, content},
    querySelector: () => ({CodeMirror: {getValue: () => "Edited text"}}),
    addEventListener: (name, fn) => { listeners[name] = fn; },
  };
  const actions = {closest: () => form, querySelector: () => publish};
  const ctx = vm.createContext({
    document: {
      querySelector: () => actions, body: {dataset: {adminUtcOffset: "28800"}}, addEventListener() {},
    },
    window: {confirm: () => false}, setInterval() {}, get_format: () => ["%d/%m/%Y"],
  });
  vm.runInContext('String.prototype.strptime = function (format) {' +
    'const parts = this.split("/"); if (format === "%d/%m/%Y") parts.reverse();' +
    'return new Date(Date.UTC(parts[0], parts[1] - 1, parts[2])); };', ctx);
  vm.runInContext(source("admin/article-editor.js"), ctx);
  assert.equal(publish.textContent, "Schedule");
  date.value = "25/12/2020";
  listeners.input();
  assert.equal(publish.textContent, "Publish");
  let cancelled = false;
  listeners.submit({
    submitter: {dataset: {confirm: "Withdraw?"}},
    preventDefault() { cancelled = true; }, stopImmediatePropagation() {},
  });
  assert.ok(cancelled);
  assert.equal(content.value, "");
  listeners.submit({submitter: {dataset: {pagePreview: ""}}});
  assert.equal(content.value, "Edited text");
});

test("deleting an autosave refreshes the page boundary before loading more", async () => {
  const button = () => ({addEventListener(type, fn) {this[type] = fn;}, focus() {}});
  const open = button(), more = button();
  const list = {children: [], append(row) {this.children.push(row);}, replaceChildren() {this.children = [];}};
  const template = {content: {firstElementChild: {cloneNode() {
    return {remove() {list.children.splice(list.children.indexOf(this), 1);}, del: button(),
      querySelector(q) {return q === "[data-delete-draft]" ? this.del : {};}};
  }}}};
  const tools = {
    dataset: {url: "/drafts/", addUrl: "/add/"},
    querySelector: q => ({"[data-more-drafts]": more, "[data-draft-list]": list,
      "[data-draft-row]": template, dialog: {showModal() {}}})[q] || button(),
  };
  const rows = Array.from({length: 26}, (_, id) => ({id, title: String(id), summary: "", updatedAt: 0}));
  vm.runInNewContext(source("admin/article-drafts.js"), {
    document: {documentElement: {lang: "en"}, querySelector: q =>
      ({"[data-article-drafts]": tools, "[data-open-drafts]": open})[q]},
    window: {confirm: () => true}, localStorage: {}, URLSearchParams,
    fetch: async (url, options) => {
      if (options.method === "POST") {
        rows.splice(Number(options.body.get("key")), 1);
        return {ok: true, status: 204};
      }
      return {ok: true, json: async () => ({drafts: rows.slice(0, 25), next: rows.length > 25 ? 2 : null})};
    },
  });
  open.click();
  await flush();
  assert.equal(list.children.length, 25);
  assert.equal(more.hidden, false);
  await list.children[0].del.click();
  assert.equal(list.children.length, 25);
  assert.equal(more.hidden, true);
});

test("page previews keep both draft tracking and image cleanup active", () => {
  for (const file of ["article-drafts.js", "article-images.js"]) {
    assert.match(source("admin/" + file), /event\.submitter\?\.hasAttribute\("data-page-preview"\)\) return;/);
  }
});

test("draft recovery restores choices, isolates editors and handles failed writes", async () => {
  const requests = [];
  const draft = "1".repeat(32);
  let fail = false;
  const open = async (restore = false) => {
    const listeners = {};
    const element = () => ({
      dataset: {}, value: "", append() {}, addEventListener() {}, dispatchEvent() {},
      querySelector: () => element(), close() {}, showModal() {},
    });
    const cover = {value: "other.png", files: [{}], dispatchEvent(e) {this.event = e.type;}};
    const previous = {remove() {this.removed = true;}};
    const fields = {title: element(), tags: {
      ...element(), multiple: true, options: [], add(o) {this.options.push(o);},
      get selectedOptions() {return this.options.filter(o => o.selected);},
    }, restored_draft_key: element(), restored_draft_revision: element()};
    const form = {
      querySelectorAll: q => q === 'input[type="file"]' ? [cover] : [previous],
      elements: {namedItem: key => fields[key]}, querySelector: q => q === ".CodeMirror" ? null : element(),
      append: el => {fields[el.name] = el;}, addEventListener: (key, fn) => {listeners[key] = fn;},
    };
    const tools = {...element(), dataset: {url: "/drafts/", article: "8", user: "1",
      addUrl: "/editor/add/", saved: "saved", storageError: "error"}};
    const status = element();
    const document = {
      querySelector: q => ({"#articlemodel_form": form, "[data-article-drafts]": tools, "[data-draft-status]": status})[q] || element(),
      addEventListener() {}, createElement: element,
    };
    const window = {
      location: {hash: restore ? "#draft=" + draft : "", pathname: "/editor/8/change/", search: ""},
      history: {replaceState() {}}, setTimeout: fn => fn(), clearTimeout() {},
      addEventListener: (key, fn) => {listeners[key] = fn;},
    };
    const fetch = async (_, {body}) => {
      const data = Object.fromEntries(body);
      requests.push(data);
      return {ok: !fail, status: data.action === "restore" ? 200 : 204,
        json: async () => ({revision: 4, fields: {title: "Recovered", tags: [{value: "42", label: "News"}]}})};
    };
    class Option {constructor(text, value) {this.text = text; this.value = value;}}
    vm.runInNewContext(source("admin/article-drafts.js"), {
      window, document, fetch, URLSearchParams, Option, Event, localStorage: {},
      crypto: require("node:crypto").webcrypto,
    });
    await new Promise(setImmediate);
    return {listeners, fields, status, cover, previous};
  };
  const first = await open(true);
  assert.equal(first.cover.value, "");
  assert.equal(first.cover.event, "change");
  assert.equal(first.previous.removed, true);
  assert.equal(first.fields.title.value, "Recovered");
  assert.equal(first.fields.tags.options[0].text, "News");
  assert.equal(first.fields.tags.options[0].selected, true);
  assert.equal(first.fields.restored_draft_key.value, draft);
  assert.equal(first.fields.restored_draft_revision.value, 4);
  first.fields.title.value = "Edited";
  first.listeners.input();
  await new Promise(setImmediate);
  const saved = requests.at(-1);
  assert.equal(saved.action, "save");
  assert.notEqual(saved.key, draft);
  assert.equal(JSON.parse(saved.fields).title, "Edited");
  first.listeners.submit({defaultPrevented: false});
  assert.equal(first.fields._article_draft_key.value, saved.key);
  const second = await open();
  assert.equal(second.cover.value, "other.png");
  second.fields.title.value = "Another tab";
  fail = true;
  second.listeners.input();
  await new Promise(setImmediate);
  assert.equal(second.status.textContent, "error");
  assert.notEqual(requests.at(-1).key, saved.key);
  second.listeners.submit({defaultPrevented: false});
  assert.equal(second.fields._article_draft_key.value, "");
});


function uploadEditor() {
  const listeners = {}, requests = [], buttons = [{}, {}, {}], inserted = [];
  const element = () => ({
    classList: {toggle() {}, add() {}, remove() {}}, dataset: {},
    addEventListener(type, fn) { this[type] = fn; },
    append() {}, replaceChildren() {}, setAttribute() {}, getAttribute() {},
    querySelector: () => element(),
  });
  const retry = element(), cancel = element(), progress = element();
  const form = {...element(), querySelectorAll: () => buttons,
    querySelector: key => key.includes("retry") ? retry : cancel};
  progress.closest = () => form;
  let cursor = {line: 1, ch: 0};
  const marks = [];
  const editor = {
    getCursor: () => cursor,
    setBookmark(position, {insertLeft = false} = {}) {
      const mark = {
        find: () => position,
        clear() { position = null; },
        insertAt(from) {
          if (insertLeft && position?.line === from.line && position.ch === from.ch) {
            position = {line: from.line + 1, ch: 0};
          }
        },
      };
      marks.push(mark);
      return mark;
    },
    coordsChar: pos => ({line: pos.top, ch: pos.left}),
    replaceRange(md, from, to) {
      assert.equal(from, to);
      inserted.push({md, line: from.line});
      for (const mark of marks) mark.insertAt(from);
    },
  };
  const wrapper = {...element(), querySelector: () => ({CodeMirror: editor, closest: element})};
  const document = {
    addEventListener(name, fn) { listeners[name] = fn; },
    body: element(), documentElement: element(), createElement: element,
    querySelectorAll: () => [wrapper], cookie: "",
    querySelector: key => key === "[data-image-progress]" ? progress : null,
  };
  const window = {redefineEditorImages: {uploadUrl: "/upload", labels: {moved: "Choose a position"}}, setTimeout() {}, addEventListener() {}};
  vm.runInNewContext(source("admin/article-images.js"), {
    window, document, MutationObserver: class { observe() {} }, FormData: class { append() {} },
    fetch: url => url === "/upload" ? new Promise(resolve => requests.push(resolve)) : Promise.resolve({ok: false}),
  });
  listeners.DOMContentLoaded();
  const paste = (...names) => wrapper.paste({preventDefault() {},
    clipboardData: {files: names.map(name => ({type: "image/png", name}))}});
  return {requests, buttons, inserted, marks, form, retry, cancel, progress, wrapper, paste,
    move(position) { cursor = position; }};
}

test("images at the same cursor follow paste order, even with reversed responses", async () => {
  for (const mode of ["in order", "reversed", "one batch"]) {
    const {paste, requests, inserted, marks, progress} = uploadEditor();
    const finish = async index => {
      const [respond] = requests.splice(index, 1);
      respond({ok: true, json: async () => ({success: true, url: "/photo.png"})});
      await flush();
    };
    if (mode === "one batch") paste("red.png", "blue.png");
    else {
      paste("red.png");
      paste("blue.png");
    }
    await finish(mode === "reversed" ? 1 : 0);
    if (mode === "reversed") assert.equal(inserted.length, 0);
    await finish(0);
    assert.deepEqual(inserted.map(item => item.line), [1, 2], mode);
    assert.match(inserted[0].md, /red/);
    assert.match(inserted[1].md, /blue/);
    assert.ok(marks.every(mark => !mark.find()));
    assert.ok(progress.hidden);
  }
});

test("pending images block submission until insertion, retry or cancellation", async () => {
  const {requests, buttons, inserted, marks, form, retry, cancel, progress, wrapper, paste, move} = uploadEditor();
  const finish = async ok => {
    requests.shift()({ok, json: async () => ({success: ok, url: "/photo.png"})});
    await flush();
  };
  paste("first.png");
  move({line: 4, ch: 2});
  paste("second.png");
  move({line: 7, ch: 0});
  assert.match(progress.textContent, /2/);
  assert.ok(buttons.every(button => button.disabled));
  let prevented = 0;
  const submit = () => form.submit({preventDefault() { prevented++; }, stopImmediatePropagation() {}});
  submit();
  await finish(true);
  assert.equal(inserted.length, 1);
  assert.ok(buttons[0].disabled);
  await finish(false);
  assert.match(progress.textContent, /second.png/);
  submit();
  retry.click();
  await finish(true);
  assert.deepEqual(inserted.map(item => item.line), [1, 4]);
  assert.ok(buttons.every(button => !button.disabled));
  paste("third.png");
  await finish(false);
  cancel.click();
  assert.ok(progress.hidden);
  submit();
  assert.equal(prevented, 2);
  assert.ok(marks.every(mark => !mark.find()));

  paste("fourth.png");
  marks.at(-1).clear();
  await finish(true);
  assert.equal(inserted.length, 2);
  assert.equal(progress.textContent, "Choose a position");
  move({line: 10, ch: 2});
  retry.click();
  await flush();
  assert.equal(requests.length, 0);
  assert.equal(inserted.at(-1).line, 10);

  wrapper.drop({clientX: 0, clientY: 12, preventDefault() {}, stopPropagation() {},
    dataTransfer: {files: [{type: "image/png", name: "drop.png"}]}});
  paste("later.png");
  const slow = requests.shift();
  await finish(true);
  requests.push(slow);
  await finish(true);
  assert.deepEqual(inserted.slice(-2).map(item => item.line), [10, 12]);
  assert.ok(marks.every(mark => !mark.find()));
});
