"use strict";

const state = {
  tools: [],
  roots: {},
  currentTool: null,
  currentMode: "single",
  es: null,
  picker: null, // { type: 'path'|'paths'|'dir', onPick: fn, cwd: str, navigation: number, pending: bool }
  lang: "en",
  strings: {},       // { "English source": "translation" } for the active language
  languages: [],     // [["en","English"], ...] from the server
  formToolId: null,
  meshDraft: {},
  meshExpertOpen: false,
  meshActivePart: "head",
  jobToolId: null,
  jobLabel: "",
  savedModelPaths: [],
  nativeSurface: "",
  formLanguage: "",
};

const $ = (sel) => document.querySelector(sel);

// ------------------------------------------------------------------ i18n
const SUPPORTED_LANGS = ["en", "ko", "ja"];
const TEXTURE_PREVIEWS_TOOL = "texture_previews";
const sectionNavigation = { ready: false, section: "tools", pending: null };

function routeFromLocation() {
  const hash = window.location.hash.slice(1);
  if (hash === "viewer" || hash === "mv") return { section: hash };
  if (hash === "gallery" || hash === "textures") return { section: "tools", gallery: true };
  return { section: "tools" };
}

// A host keeps one live page for native asset tabs. Calls made while i18n or
// tools load are queued rather than recreating the viewer or dropping edits.
sectionNavigation.section = routeFromLocation().section;
const embedded = new URLSearchParams(window.location.search).get("embedded") === "1";
if (embedded) document.documentElement.classList.add("elichika-embedded");

function notifyHostSection(event) {
  const message = { event, section: sectionNavigation.section };
  const android = window.ElichikaNavigationNative;
  if (android && typeof android.postMessage === "function") {
    try { android.postMessage(JSON.stringify(message)); }
    catch (error) { console.warn(String(error.message || error)); }
  } else if (window.ElichikaPlatform && ElichikaPlatform.supports("setSection")) {
    ElichikaPlatform.request("setSection", message).catch((error) => console.warn(String(error.message || error)));
  } else if (window.ElichikaPlatform && ElichikaPlatform.supports("editorNavigation")) {
    ElichikaPlatform.request("setEditorSurface", { editorSurface: sectionNavigation.section }).catch((error) => console.warn(String(error.message || error)));
  }
}

function showSection(name, options) {
  if (name !== "tools" && name !== "viewer" && name !== "mv") return false;
  const notify = !options || options.notify !== false;
  const changed = sectionNavigation.section !== name;
  sectionNavigation.section = name;
  state.nativeSurface = name;
  if (window.ElichikaDesktop) window.ElichikaDesktop.editorSurface = name;
  if (!sectionNavigation.ready) {
    sectionNavigation.pending = { section: name, notify };
    return true;
  }
  document.querySelectorAll(".tab").forEach((t) => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + name));
  if (window.ModelViewer) window.ModelViewer.setVisible(name === "viewer");
  if (window.MVStudio) window.MVStudio.setVisible(name === "mv");
  if (window.GameAssetPicker) GameAssetPicker.invalidate();
  // Replace only the known fragment. Selecting native tabs must not create
  // navigation entries, reload the document, or discard current form fields.
  if (window.location.hash !== "#" + name) {
    window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search + "#" + name);
  }
  if (notify && changed) notifyHostSection("change");
  return true;
}

window.ElichikaNavigation = Object.freeze({ showSection, currentSection: () => sectionNavigation.section });

function detectLang() {
  const platform = window.ElichikaPlatform;
  const nativeLanguage = platform && platform.info().language;
  if (nativeLanguage && SUPPORTED_LANGS.includes(nativeLanguage)) return nativeLanguage;
  const hostLanguage = embedded && new URLSearchParams(window.location.search).get("lang");
  if (hostLanguage && SUPPORTED_LANGS.includes(hostLanguage)) return hostLanguage;
  const saved = localStorage.getItem("sifas_lang");
  if (saved && SUPPORTED_LANGS.includes(saved)) return saved;
  const nav = (navigator.language || "en").slice(0, 2).toLowerCase();
  return SUPPORTED_LANGS.includes(nav) ? nav : "en";
}

// translate an English source string for the active language (English fallback)
function T(s) {
  return (state.strings && state.strings[s]) || s;
}

async function loadI18n() {
  try {
    const data = await (await fetch("/api/i18n?lang=" + encodeURIComponent(state.lang))).json();
    state.strings = data.strings || {};
    state.languages = data.languages || [];
    state.lang = data.lang || state.lang;
  } catch (e) {
    state.strings = {};
  }
}

// Re-translate text, tooltips and accessible names when the app language changes.
function applyStaticI18n() {
  document.documentElement.lang = state.lang;
  document.querySelectorAll("[data-i18n]").forEach((n) => { n.textContent = T(n.dataset.i18n); });
  for (const [marker, attribute] of Object.entries({
    "data-i18n-ph": "placeholder", "data-i18n-title": "title", "data-i18n-aria-label": "aria-label",
  })) {
    document.querySelectorAll(`[${marker}]`).forEach((n) => n.setAttribute(attribute, T(n.getAttribute(marker))));
  }
}

function buildLangSelect() {
  const sel = $("#lang-select");
  if (!sel) return;
  sel.innerHTML = "";
  const langs = state.languages.length ? state.languages : SUPPORTED_LANGS.map((c) => [c, c]);
  for (const [code, name] of langs) {
    const o = el("option", { value: code, text: name });
    if (code === state.lang) o.selected = true;
    sel.appendChild(o);
  }
  sel.onchange = () => changeLang(sel.value);
}

async function changeLang(code) {
  if (!SUPPORTED_LANGS.includes(code) || state.lang === code) return;
  if (window.GameAssetPicker) GameAssetPicker.close({ restoreFocus: false });
  state.lang = code;
  localStorage.setItem("sifas_lang", code);
  await reloadForLang();
  if (window.ElichikaPlatform && ElichikaPlatform.supports("setLanguage")) {
    ElichikaPlatform.request("setLanguage", { language: code }).catch((error) => console.warn(String(error.message || error)));
  }
}

// reload everything that carries server-translated text and re-render the UI
async function reloadForLang() {
  await loadI18n();
  applyStaticI18n();
  buildLangSelect();
  await loadTools();
  if (state.currentTool) {
    const keep = state.currentTool.id;
    const again = state.tools.find((t) => t.id === keep);
    if (again) { state.currentTool = again; renderForm(); }
  }
  if (window.ModelViewer) window.ModelViewer.updateLanguage();
  if (window.MVStudio) window.MVStudio.updateLanguage();
}

async function loadTools() {
  try {
    const data = await (await fetch("/api/tools?lang=" + encodeURIComponent(state.lang))).json();
    state.tools = data.tools || [];
    const galleryTool = { id: "texture_previews", label: T("Texture previews"), modes: ["single"], builtIn: "gallery" };
    const textureIndex = state.tools.findIndex((tool) => tool.id === "texture");
    state.tools.splice(textureIndex < 0 ? state.tools.length : textureIndex + 1, 0, galleryTool);
    state.roots = data.roots || {};
    renderToolList();
  } catch (e) {
    $("#tool-form-panel").innerHTML = "<p class='hint'>" + T("Failed to load tools: ") + e + "</p>";
  }
}
const el = (tag, attrs = {}, children = []) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else if (k.startsWith("on") && typeof v === "function") n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v);
  }
  for (const c of [].concat(children)) n.appendChild(typeof c === "string" ? document.createTextNode(c) : c);
  return n;
};

// ----------------------------------------------------------------- bootstrap
async function init() {
  document.querySelectorAll(".tab").forEach((t) =>
    t.addEventListener("click", () => switchTab(t.dataset.tab)));
  $("#cancel-btn").addEventListener("click", cancelRun);
  $("#console-close").addEventListener("click", () => $("#console").classList.add("hidden"));
  $("#console-view-model").addEventListener("click", () => openModelViewer(state.savedModelPaths.slice(0, 1)));
  $("#picker-cancel").addEventListener("click", closePicker);
  $("#picker-device-files").addEventListener("click", () => $("#picker-device-input").click());
  $("#picker-device-input").addEventListener("change", event => {
    const input = event.currentTarget, files = Array.from(input.files || []);
    input.value = "";
    if (files.length) importPickerFiles(files);
  });
  $("#picker-use-folder").addEventListener("click", () => {
    const picker = state.picker;
    if (picker && picker.type === "dir" && !picker.pending && picker.cwd) {
      const navigation = picker.navigation;
      picker.onPick(picker.cwd);
      if (state.picker === picker && picker.navigation === navigation) closePicker();
    }
  });
  $("#picker-add-selected").addEventListener("click", () => {
    const picker = state.picker;
    if (!picker || picker.type !== "paths" || picker.pending || !picker.selected.size) return;
    const navigation = picker.navigation, chosen = Array.from(picker.selected);
    picker.onPick(chosen);
    if (state.picker === picker && picker.navigation === navigation) closePicker();
  });
  $("#picker-select-all").addEventListener("click", () => {
    const picker = state.picker;
    if (!picker || picker.type !== "paths" || picker.pending || !picker.cwd || !picker.visibleFiles.length) return;
    const all = picker.visibleFiles.every(path => picker.selected.has(path));
    const adding = picker.visibleFiles.filter(path => !picker.selected.has(path));
    if (!all && picker.selected.size + adding.length > PICKER_SELECTION_LIMIT) {
      alert(T("You can select up to 128 files at once.")); return;
    }
    picker.visibleFiles.forEach(path => all ? picker.selected.delete(path) : picker.selected.add(path));
    refreshPickerSelection();
  });
  $("#picker-clear-selection").addEventListener("click", () => {
    const picker = state.picker;
    if (!picker || picker.type !== "paths") return;
    picker.selected.clear(); refreshPickerSelection();
  });
  document.addEventListener("keydown", event => {
    if (event.key !== "Escape" || event.defaultPrevented || !state.picker || state.picker.native) return;
    event.preventDefault(); closePicker();
  });
  $("#gallery-browse").addEventListener("click", () =>
    openPicker("dir", (p) => { $("#gallery-path").value = p; }, "modded"));
  $("#gallery-load").addEventListener("click", loadGallery);

  state.lang = detectLang();
  await loadI18n();
  applyStaticI18n();
  buildLangSelect();
  await loadTools();
  if (window.ModelViewer) window.ModelViewer.mount({
    translate: T,
    pickFile: (onPick) => openPicker("path", onPick, "models"),
    pickTexture: (onPick) => openPicker("path", onPick, "modded", undefined, { title: T("Choose PNG image"), extensions: ["png"] }),
    pickTextureProject: (onPick) => openPicker("path", onPick, "modded", undefined, { title: T("Choose texture project"), extensions: ["json"] }),
    nativeFilePicker: !!(window.ElichikaPlatform && ElichikaPlatform.supports("openFiles")),
  });
  if (window.MVStudio) window.MVStudio.mount({
    translate: T, language: () => state.lang,
    pickFile: (onPick, title, extensions) => openPicker("path", onPick, "modded", undefined, { title, extensions }),
  });
  const initial = sectionNavigation.pending || routeFromLocation();
  sectionNavigation.ready = true;
  if (initial.gallery) selectTool(TEXTURE_PREVIEWS_TOOL);
  showSection(initial.section, { notify: false });
  sectionNavigation.pending = null;
  if (window.ElichikaPlatform && ElichikaPlatform.supports("editorNavigation")) switchTab(ElichikaPlatform.info().editorSurface, { native: true });
  if (window.ElichikaPlatform) ElichikaPlatform.bind({
    showViewer: () => switchTab("viewer", { native: true }),
    showTools: () => switchTab("tools", { native: true }),
    showMV: () => switchTab("mv", { native: true }),
    openMV: () => { if (sectionNavigation.section === "mv" && window.MVStudio) return window.MVStudio.open(); },
    saveMV: () => { if (sectionNavigation.section === "mv" && window.MVStudio) return window.MVStudio.save(); },
    openModel: async (args) => {
      if (!args.paths && sectionNavigation.section === "mv" && window.MVStudio) return window.MVStudio.open();
      const result = args.paths ? { paths: args.paths } : await ElichikaPlatform.request("openFiles", {
        multiple: true, extensions: ["unity", "zip", "bundle", "asset", "bytes"], title: T("Choose costume file"),
      });
      const paths = ElichikaPlatform.chosenPaths(result);
      if (paths.length > 8) throw new Error(T("Open at most eight model files at a time."));
      if (paths.length) return openModelViewer(paths);
    },
    saveModel: () => {
      if (sectionNavigation.section === "mv" && window.MVStudio) return window.MVStudio.save();
      if (!$("#tab-viewer").classList.contains("active")) return;
      if (window.ModelViewer && typeof ModelViewer.saveMeshIfPending === "function" && ModelViewer.saveMeshIfPending()) return;
      const save = $("#viewer-save");
      // Blurring a numeric field restores its last valid display value. Check
      // Save first so a native shortcut cannot discard an invalid draft and
      // silently export the earlier valid edit instead.
      if (!save || save.disabled) return;
      const focused = document.activeElement;
      if (focused && ["#viewer-adjustments", "#viewer-body-adjustments"].some(selector => $(selector).contains(focused)) && focused.blur) focused.blur();
      if (!save.disabled) save.click();
    },
  });
  window.addEventListener("keydown", (event) => {
    if (!event.defaultPrevented && event.metaKey && !event.shiftKey && !event.altKey && !event.ctrlKey && window.ElichikaPlatform && ElichikaPlatform.info().native) {
      const command = event.key.toLowerCase() === "s" ? "saveModel" : event.key.toLowerCase() === "o" ? "openModel" : "";
      if (command) { event.preventDefault(); ElichikaPlatform.perform(command); }
    }
  });
  window.addEventListener("hashchange", () => {
    const route = routeFromLocation();
    if (route.gallery) selectTool(TEXTURE_PREVIEWS_TOOL);
    showSection(route.section);
  });
  notifyHostSection("ready");
}

function switchTab(name, options = {}) {
  if (name === "gallery") { switchTab("tools", options); selectTool("texture_previews"); return; }
  return showSection(name, { notify: !options.native });
}

function openModelViewer(paths, variants, importOptions) {
  switchTab("viewer");
  $("#console").classList.add("hidden");
  return window.ModelViewer ? window.ModelViewer.open(paths, variants, importOptions) : Promise.resolve();
}

// ------------------------------------------------------------------- tools
function renderToolList() {
  const list = $("#tool-list");
  list.innerHTML = "";
  for (const tool of state.tools) {
    // list shows the title only; the description is shown in the tool panel when opened
    const b = el("button", { onclick: () => selectTool(tool.id) },
      [el("span", { text: tool.label })]);
    b.dataset.id = tool.id;
    b.classList.toggle("active", !!state.currentTool && state.currentTool.id === tool.id);
    list.appendChild(b);
  }
}

function selectTool(id) {
  const tool = state.tools.find((t) => t.id === id);
  if (!tool) return false;
  state.currentTool = tool;
  if (window.GameAssetPicker) GameAssetPicker.invalidate();
  if (tool.builtIn === "gallery") {
    $("#tool-form-panel").hidden = true; $("#tool-gallery-panel").hidden = false;
    $("#tool-title").textContent = tool.label; $("#tool-title").hidden = false;
  } else {
    if (state.formToolId !== id || state.formLanguage !== state.lang || !$("#tool-form")) {
      state.currentMode = (tool.modes || ["single"])[0]; renderForm();
    }
    $("#tool-form-panel").hidden = false; $("#tool-gallery-panel").hidden = true;
    $("#tool-title").textContent = tool.label; $("#tool-title").hidden = false;
  }
  document.querySelectorAll("#tool-list button").forEach((b) => b.classList.toggle("active", b.dataset.id === id));
  return true;
}

function renderForm() {
  if (state.formToolId === "mesh_baker" && $("#tool-form")) {
    const values = collectParams();
    delete values.mode;
    state.meshDraft = { ...state.meshDraft, ...values };
    const previousExpert = $("#tool-form .expert-options");
    if (previousExpert) state.meshExpertOpen = previousExpert.open;
  }
  const tool = state.currentTool;
  if (!tool) return;
  if (tool.id === TEXTURE_PREVIEWS_TOOL) { selectTool(TEXTURE_PREVIEWS_TOOL); return; }
  state.formToolId = tool.id;
  state.formLanguage = state.lang;
  const panel = $("#tool-form-panel");
  const gallery = $("#tool-gallery-panel");
  const title = $("#tool-title");
  title.textContent = tool.label; title.hidden = false;
  panel.hidden = tool.builtIn === "gallery";
  gallery.hidden = tool.builtIn !== "gallery";
  if (tool.builtIn === "gallery") return;
  panel.innerHTML = "";
  if (window.GameAssetPicker) GameAssetPicker.invalidate();
  panel.appendChild(el("p", { class: "desc", text: tool.description || "" }));

  const modes = tool.modes || ["single"];
  if (modes.length > 1) {
    const toggle = el("div", { class: "mode-toggle" });
    for (const m of modes) {
      const mb = el("button", {
        "data-mode": m,
        text: m === "single" ? T("Single file")
          : m === "multi" ? T("Selected files") : T("Batch folder"),
        onclick: () => { state.currentMode = m; renderForm(); },
      });
      if (m === state.currentMode) mb.classList.add("active");
      toggle.appendChild(mb);
    }
    panel.appendChild(toggle);
  }

  const form = el("form", { id: "tool-form", onsubmit: (e) => { e.preventDefault(); runTool(); } });
  if (tool.id === "mesh_baker") form.classList.add("mesh-form");
  const convertsCostume = tool.id === "iosapk_import";
  const files = el("div", { class: "tool-io" });
  const settings = el("div", { class: "tool-settings" });
  const actions = el("div", { class: "tool-actions" });
  const expert = el("details", { class: "expert-options tool-field-wide" });
  expert.appendChild(el("summary", { text: T("Expert options — individual bones and save settings") }));
  let hasExpert = false;
  for (const field of tool.fields) {
    if (field.mode && field.mode !== state.currentMode) continue;
    const rendered = renderField(field);
    if (field.expert) { expert.appendChild(rendered); hasExpert = true; }
    else if (["path", "dir", "paths"].includes(field.type) || ["prefix", "suffix"].includes(field.name) ||
      convertsCostume && ["direction", "base_mode", "region", "download_missing"].includes(field.name)) files.appendChild(rendered);
    else {
      if (["text", "textarea", "vec3", "preset", "dynamic_select", "bone_targets", "body_parts"].includes(field.type)) rendered.classList.add("tool-field-wide");
      settings.appendChild(rendered);
    }
  }
  if (hasExpert) settings.appendChild(expert);
  if (files.childNodes.length) { form.appendChild(files); form.classList.add("tool-form-has-files"); }
  if (settings.childNodes.length) { form.appendChild(settings); form.classList.add("tool-form-has-settings"); }
  const runLabel = tool.id === "mesh_baker" ? "Save model" : convertsCostume ? "Convert costume" : "Run";
  const run = el("button", { class: "run-btn", type: "submit", text: T(runLabel) });
  if (tool.id === "mesh_baker") {
    const preview = el("button", { type: "button", id: "mesh-view-input", class: "mesh-preview-btn",
      text: T("View input model"), onclick: () => {
        const path = meshReferencePath();
        if (path) openModelViewer([path]);
      } });
    preview.disabled = true;
    actions.appendChild(el("div", { class: "mesh-save-bar" }, [preview, run]));
  } else actions.appendChild(run);
  form.appendChild(actions);
  panel.appendChild(form);
  if (tool.id === "mesh_baker") {
    for (const input of form.querySelectorAll("[data-name]")) {
      const value = state.meshDraft[input.dataset.name];
      if (value === undefined) continue;
      if (input.dataset.ftype === "body_parts") input._restoreBodyParts(value);
      else if (input.dataset.ftype === "bone_targets") input._restoreTargets(value);
      else if (input.dataset.ftype === "checkbox") input.checked = !!value;
      else { input.value = value; input.dispatchEvent(new Event("restore")); }
    }
    expert.open = state.meshExpertOpen;
  }
  wireDynamicSelects(tool);
  wireBoneTargets(tool);
  if (convertsCostume) wireCostumeConversion(form, run);

}

function costumeConversionPlatforms(direction) {
  return direction === "ios_to_android" ? { source: "ios", output: "android" } : { source: "android", output: "ios" };
}

function wireCostumeConversion(form, run) {
  const single = state.currentMode === "single";
  const field = (name) => form.querySelector("#f_" + name);
  const direction = field("direction"), mode = field("base_mode"), region = field("region");
  const source = field(single ? "donor" : "donor_dir"), base = field(single ? "target" : "target_dir");
  const packs = field("packs_dir"), download = field("download_missing"), physics = field("physics_source");
  region.value = state.lang === "ja" ? "jp" : "gl";
  const status = el("p", { id: "costume-platform-match", class: "help", role: "status" });
  const retry = el("button", { type: "button", text: T("Check for a match again"), hidden: "", onclick: () => {
    lastRequest = "";
    refresh();
  } });
  const report = el("div", { class: "field" }, [status, retry]);
  packs.closest(".field").after(report);
  let lastRequest = "", timer = null, controller = null, match = null;
  form._getCostumeMatch = () => match && match.selection;

  function show(input, visible) {
    input.closest(".field").hidden = !visible;
    input.disabled = !visible;
  }

  function setStatus(kind, message) {
    status.dataset.status = kind;
    status.textContent = message;
    retry.hidden = kind !== "error";
  }

  function updateRun() {
    const manual = mode.value === "manual";
    show(download, !manual && (!single || Boolean(match && match.missing)));
    run.disabled = !source.value.trim() || !field("out_dir").value.trim() ||
      (manual ? !base.value.trim() : single && (!match || match.missing && (!download.checked || !match.selection)));
  }

  function refresh() {
    const { source: sourcePlatform, output } = costumeConversionPlatforms(direction.value);
    physics.options[0].textContent = T(output === "ios" ? "Use the iOS original costume’s swing settings" : "Use the Android original costume’s swing settings");
    physics.options[1].textContent = T(sourcePlatform === "ios" ? "Bring over the iOS mod costume’s swing settings" : "Bring over the Android mod costume’s swing settings");
    const manual = mode.value === "manual";
    show(base, manual);
    show(region, !manual);
    show(packs, !manual);
    report.hidden = manual;

    const payload = { path: source.value.trim(), region: region.value, direction: direction.value };
    if (packs.value.trim()) payload.packs_dir = packs.value.trim();
    const request = !manual && single && payload.path ? JSON.stringify(payload) : "";
    if (request === lastRequest && request) { updateRun(); return; }
    clearTimeout(timer);
    if (controller) controller.abort();
    lastRequest = request;
    match = null;
    if (single) download.checked = false;
    updateRun();
    if (!request) {
      setStatus("idle", T(single ? "Choose the modified costume to find its original." : "Each costume is matched using the game catalog."));
      return;
    }
    setStatus("loading", T("Finding the original costume…"));
    const current = new AbortController();
    controller = current;
    const isCurrent = () => form.isConnected && !current.signal.aborted;
    timer = setTimeout(async () => {
      try {
        if (!isCurrent()) return;
        const response = await fetch("/api/costume-platform/match?lang=" + encodeURIComponent(state.lang), {
          method: "POST", headers: { "Content-Type": "application/json" }, body: request, signal: current.signal,
        });
        const result = await response.json();
        if (!isCurrent()) return;
        if (!response.ok || result.error) throw new Error(result.error || "Could not check the game data.");
        if (result.status === "matched") {
          match = result;
          const found = T(result.missing ? "Matching costume found. Download its missing packs or choose the original manually." : "Matching costume found in local game packs.");
          const bytes = result.missing && Number.isFinite(result.missing_bytes) && result.missing_bytes > 0 ? " · " + fmtSize(result.missing_bytes) : "";
          setStatus("matched", result.label + " · " + found + bytes);
        } else {
          setStatus(result.status === "ambiguous" ? "ambiguous" : "unknown", T(result.message || "Choose the matching original costume manually."));
        }
      } catch (error) {
        if (isCurrent()) setStatus("error", T(error.message || "Could not check the game data."));
      }
      if (isCurrent()) updateRun();
    }, 250);
  }

  for (const input of [direction, mode, region, source, base, packs, download, field("out_dir")]) {
    input.addEventListener("change", refresh);
    if (input.type === "text") input.addEventListener("input", refresh);
  }
  refresh();
}

function meshReferencePath() {
  const ref = document.querySelector('#tool-form [data-name="reference_path"]');
  if (ref && ref.value.trim()) return ref.value.trim();
  for (const name of ["in_path", "in_paths"]) {
    const input = document.querySelector(`#tool-form [data-name="${name}"]`);
    if (input) return input.value.split("\n").find((p) => p.trim()) || "";
  }
  return "";
}

// Ordinary body-part controls follow the chosen input. The more expensive full
// bone list is only inspected when the expert section is opened.
function wireBoneTargets(tool) {
  const parts = document.querySelector('#tool-form [data-ftype="body_parts"]');
  const bones = document.querySelector('#tool-form [data-ftype="bone_targets"]');
  if (!parts && !bones) return;
  const expert = document.querySelector("#tool-form .expert-options");
  function refresh() {
    const preview = $("#mesh-view-input");
    if (preview) preview.disabled = !meshReferencePath();
    if (parts) parts._loadParts();
    if (bones && expert && expert.open) bones._loadBones();
  }
  for (const name of ["in_path", "in_paths", "reference_path"]) {
    const source = document.querySelector(`#tool-form [data-name="${name}"]`);
    if (source) source.addEventListener("change", refresh);
  }
  if (expert && bones) expert.addEventListener("toggle", () => {
    if (expert.open) bones._loadBones();
  });
  if (meshReferencePath()) refresh();
}

const BODY_PART_CONTROLS = [
  ["head", "Head size", "Changes the head and hair together."],
  ["torso", "Waist thickness", "Changes the waist and lower torso; keeps the upper chest and shoulders the same size."],
  ["upper_arms", "Upper arm thickness", "Changes both upper arms; keeps arm length and forearm thickness."],
  ["forearms", "Forearm thickness", "Changes both forearms; keeps arm length and hand size."],
  ["hands", "Hand size", "Changes both hands, including fingers."],
  ["thighs", "Thigh thickness", "Changes both thighs; keeps leg length and calf thickness."],
  ["calves", "Calf thickness", "Changes both lower legs; keeps leg length and foot size."],
  ["feet", "Foot size", "Changes both feet, including toes."],
];

function renderBodyParts(field) {
  const editor = el("div", { class: "body-editor" });
  editor.dataset.name = field.name;
  editor.dataset.ftype = "body_parts";
  const status = el("p", { class: "body-status", role: "status",
    text: T("Choose an input model above to enable the body controls.") });
  const controls = new Map();
  const selector = el("div", { class: "body-part-selector", role: "tablist", "aria-label": T("Choose a body part") });
  const grid = el("div", { class: "body-parts-grid" });
  function selectPart(name) {
    state.meshActivePart = name;
    for (const [part, item] of controls) {
      const active = part === name;
      item.card.hidden = !active;
      item.selector.classList.toggle("active", active);
      item.selector.setAttribute("aria-selected", String(active));
      item.selector.tabIndex = active ? 0 : -1;
    }
  }
  function revealPart(name) {
    selectPart(name);
    const card = controls.get(name).card;
    const header = document.querySelector("header");
    const save = document.querySelector(".mesh-save-bar");
    // Match the actual chrome after window/viewport changes, including short
    // landscape windows where a fixed 150px top margin hides the reset button.
    card.style.scrollMarginTop = ((header ? header.getBoundingClientRect().height : 0) + 12) + "px";
    card.style.scrollMarginBottom = ((save ? save.getBoundingClientRect().height : 0) + 12) + "px";
    card.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }
  for (const [name, title, help] of BODY_PART_CONTROLS) {
    const badge = el("span", { class: "body-part-badge", text: "100%" });
    const partButton = el("button", { type: "button", class: "body-part-choice", role: "tab",
      id: "part-tab-" + name, "aria-controls": "part-card-" + name,
      onclick: () => revealPart(name) }, [el("span", { text: T(title) }), badge]);
    selector.appendChild(partButton);
    const card = el("fieldset", { class: "body-part" });
    card.dataset.part = name;
    card.id = "part-card-" + name;
    card.setAttribute("role", "tabpanel");
    card.setAttribute("aria-labelledby", partButton.id);
    card.disabled = true;
    card.appendChild(el("legend", { text: T(title) }));
    card.appendChild(el("p", { class: "help", text: T(help) }));
    const percent = el("input", { type: "number", min: "50", max: "150", step: "1", value: "100",
      required: "required", "aria-label": T(title) + " (%)" });
    const range = el("input", { type: "range", min: "50", max: "150", step: "1", value: "100",
      "aria-label": T(title) });
    const summary = el("span", { class: "body-part-change", text: T("Original size") });
    function setValue(value) {
      const number = Math.max(50, Math.min(150, Number(value) || 100));
      percent.value = range.value = String(number);
      summary.textContent = number === 100 ? T("Original size")
        : (number > 100 ? "+" : "") + Number((number - 100).toFixed(2)) + "%";
      card.classList.toggle("changed", number !== 100);
      partButton.classList.toggle("changed", number !== 100);
      badge.textContent = Number(number.toFixed(2)) + "%";
    }
    range.addEventListener("input", () => setValue(range.value));
    percent.addEventListener("change", () => setValue(percent.value));
    const minus = el("button", { type: "button", text: "−5%", "aria-label": T(title) + " −5%",
      onclick: () => setValue(Number(percent.value) - 5) });
    const plus = el("button", { type: "button", text: "+5%", "aria-label": T(title) + " +5%",
      onclick: () => setValue(Number(percent.value) + 5) });
    const reset = el("button", { type: "button", text: T("Reset"), onclick: () => setValue(100) });
    const value = el("label", { class: "body-percent" }, [percent, el("span", { text: "%" })]);
    card.appendChild(el("div", { class: "body-stepper" }, [minus, value, plus]));
    card.appendChild(range);
    card.appendChild(el("div", { class: "body-part-footer" }, [summary, reset]));
    const availability = el("div", { class: "help body-unavailable" });
    card.appendChild(availability);
    controls.set(name, { card, percent, setValue, availability, selector: partButton });
    grid.appendChild(card);
  }
  selectPart(controls.has(state.meshActivePart) ? state.meshActivePart : "head");
  selector.addEventListener("keydown", (ev) => {
    if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(ev.key)) return;
    ev.preventDefault();
    const names = [...controls.keys()];
    const current = names.indexOf(state.meshActivePart);
    const next = names[(current + (ev.key === "ArrowLeft" || ev.key === "ArrowUp" ? -1 : 1) + names.length) % names.length];
    revealPart(next);
    controls.get(next).selector.focus({ preventScroll: true });
  });
  editor._collectBodyParts = () => Object.fromEntries([...controls].map(([name, item]) =>
    [name, Number(item.percent.value)]));
  editor._restoreBodyParts = (values) => {
    for (const [name, item] of controls) if (values[name] !== undefined) item.setValue(values[name]);
  };
  let generation = 0;
  let loadedPath = "";
  editor._loadParts = async () => {
    const reference = meshReferencePath();
    if (reference && reference === loadedPath) return;
    const gen = ++generation;
    for (const item of controls.values()) item.card.disabled = true;
    if (!reference) {
      loadedPath = "";
      status.textContent = T("Choose an input model above to enable the body controls.");
      return;
    }
    status.textContent = T("Checking the model's body parts…");
    try {
      const url = "/api/options/mesh_baker/body_parts?reference_path=" + encodeURIComponent(reference);
      const data = await (await fetch(url)).json();
      if (gen !== generation || !editor.isConnected) return;
      if (data.error) throw new Error(data.error);
      const options = new Map((data.options || []).map((item) => [item.value, item]));
      for (const [name, item] of controls) {
        const found = options.get(name);
        item.card.disabled = !found || !found.available;
        item.selector.classList.toggle("unavailable", item.card.disabled);
        item.availability.textContent = item.card.disabled ? T("Not available for this model.") : "";
        if (item.card.disabled) item.setValue(100);
      }
      loadedPath = reference;
      status.textContent = T("Ready. Adjust a slider, then press Save model.");
    } catch (err) {
      loadedPath = "";
      status.textContent = T("Could not read this model. Choose a different input file.") + " " + err.message;
    }
  };
  const reload = el("button", { type: "button", text: T("Check model again"), onclick: () => {
    loadedPath = ""; editor._loadParts();
  } });
  const resetAll = el("button", { type: "button", text: T("Reset all body parts"), onclick: () => {
    for (const item of controls.values()) item.setValue(100);
  } });
  editor.appendChild(status);
  editor.appendChild(selector);
  editor.appendChild(el("div", { class: "body-toolbar" }, [resetAll, reload]));
  editor.appendChild(grid);
  editor.appendChild(el("p", { class: "help", text: T("Clothing attached to a body part can change with it. Save a new model, then choose View saved model to check the result in 3D.") }));
  return editor;
}

function renderBoneTargets(field) {
  const editor = el("div", { class: "bone-editor" });
  editor.dataset.name = field.name;
  editor.dataset.ftype = "bone_targets";
  const listId = "bones_" + field.name;
  const options = el("datalist", { id: listId });
  const bone = el("input", { type: "text", list: listId,
    placeholder: T("Select or type a bone"), "aria-label": T("Bone") });
  const status = el("div", { class: "help", role: "status", text: T("Load a bundle to see its bones, or type a bone name.") });
  const rows = el("div", { class: "bone-targets" });
  editor._collectTargets = () => [...rows.children].map((row) => row._target());
  let generation = 0;
  editor._loadBones = async () => {
    const gen = ++generation;
    const reference = meshReferencePath();
    options.innerHTML = "";
    if (!reference) {
      status.textContent = T("Load a bundle to see its bones, or type a bone name.");
      return;
    }
    status.textContent = T("loading…");
    try {
      const url = "/api/options/mesh_baker/" + encodeURIComponent(field.name) +
        "?reference_path=" + encodeURIComponent(reference);
      const data = await (await fetch(url)).json();
      if (gen !== generation || !editor.isConnected) return;
      for (const item of data.options || []) {
        options.appendChild(el("option", { value: item.value, label: item.label }));
      }
      status.textContent = data.error || ((data.options || []).length
        ? T("Bones loaded. Select or type a name below.") : T("No skinned bones found in this bundle."));
    } catch (err) {
      if (gen === generation && editor.isConnected) status.textContent = String(err);
    }
  };
  function addTarget(values = null) {
    const restoring = values && typeof values.bone === "string";
    const name = restoring ? values.bone : bone.value.trim();
    if (!name) { bone.focus(); return; }
    const existing = [...rows.children].find((r) => r._target().bone === name);
    if (existing) { existing.querySelector("input").focus(); return; }
    const row = el("fieldset", { class: "bone-target" });
    const nameInput = el("input", { type: "text", value: name, list: listId,
      required: "required", "aria-label": T("Bone") });
    const remove = el("button", { type: "button", text: T("Remove"), onclick: () => row.remove() });
    row.appendChild(el("div", { class: "path-row" }, [nameInput, remove]));
    const vectors = {};
    for (const [key, title, initial] of [["scale", "Scale", 1], ["rotate", "Rotation (degrees)", 0], ["translate", "Movement", 0]]) {
      const group = el("div", { class: "bone-vector" });
      group.appendChild(el("span", { text: T(title) }));
      const inputs = [];
      const axes = el("div", { class: "vec3-row" });
      for (const axis of ["X", "Y", "Z"]) {
        const restoredValue = restoring && Array.isArray(values[key]) ? values[key][inputs.length] : initial;
        const input = el("input", { type: "number", step: "any", value: String(restoredValue),
          required: "required", "aria-label": T(title) + " " + axis });
        if (key === "scale") input.min = "0.000000001";
        inputs.push(input);
        axes.appendChild(el("label", {}, [el("span", { text: axis }), input]));
      }
      vectors[key] = inputs;
      group.appendChild(axes);
      row.appendChild(group);
    }
    const comp = el("input", { type: "checkbox" });
    comp.checked = restoring ? !!values.compensate
      : name.startsWith("Spine") || ["LeftUpLeg", "RightUpLeg"].includes(name);
    row.appendChild(el("label", { class: "bone-comp" }, [comp, T("Compensate child scale")]));
    const reset = el("button", { type: "button", text: T("Reset transform"), onclick: () => {
      for (const key of Object.keys(vectors)) vectors[key].forEach((inp) => { inp.value = key === "scale" ? "1" : "0"; });
    } });
    row.appendChild(reset);
    row._target = () => ({ bone: nameInput.value.trim(),
      scale: vectors.scale.map((inp) => Number(inp.value)),
      rotate: vectors.rotate.map((inp) => Number(inp.value)),
      translate: vectors.translate.map((inp) => Number(inp.value)), compensate: comp.checked });
    rows.appendChild(row);
    bone.value = "";
    if (!restoring) nameInput.focus();
  }
  editor._restoreTargets = (targets) => {
    rows.innerHTML = "";
    for (const target of targets || []) addTarget(target);
  };
  const load = el("button", { type: "button", text: T("Load bones"), onclick: () => editor._loadBones() });
  const add = el("button", { type: "button", text: T("Add transform"), onclick: addTarget });
  bone.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") { ev.preventDefault(); addTarget(); }
  });
  editor.appendChild(el("div", { class: "path-row bone-actions" }, [load]));
  editor.appendChild(status);
  editor.appendChild(el("div", { class: "path-row bone-actions" }, [bone, add]));
  editor.appendChild(options);
  editor.appendChild(rows);
  return editor;
}

// Fetch a dynamic_select field's options from the server, keyed on its
// dependency field values (e.g. the donor path), and repopulate the <select>.
async function loadDynamicOptions(field, sel) {
  // Guard against out-of-order responses: only the newest request may repopulate
  // the <select> (a slow reply for an old donor must not clobber a newer one).
  const gen = (sel._optGen = (sel._optGen || 0) + 1);
  const parts = (field.depends || []).map((d) => {
    const dep = document.querySelector(`#tool-form [data-name="${d}"]`);
    return encodeURIComponent(d) + "=" + encodeURIComponent(dep ? dep.value : "");
  });
  parts.push("lang=" + encodeURIComponent(state.lang || "en"));
  const prev = sel.value;
  sel.innerHTML = "";
  sel.appendChild(el("option", { value: "", text: T("loading…") }));
  try {
    const url = "/api/options/" + encodeURIComponent(state.currentTool.id) +
      "/" + encodeURIComponent(field.name) + "?" + parts.join("&");
    const data = await (await fetch(url)).json();
    if (gen !== sel._optGen) return;   // superseded by a newer request
    sel.innerHTML = "";
    sel.appendChild(el("option", { value: "", text: T(field.blank_label || "(auto)") }));
    for (const o of data.options || []) {
      const value = (o && typeof o === "object") ? o.value : o;
      const label = (o && typeof o === "object") ? o.label : o;
      sel.appendChild(el("option", { value: String(value), text: String(label) }));
    }
    if (data.error) sel.appendChild(el("option", { value: "", text: "(" + T(data.error) + ")" }));
    if (prev) sel.value = prev;   // keep the current choice if it's still offered
  } catch (e) {
    if (gen !== sel._optGen) return;
    sel.innerHTML = "";
    sel.appendChild(el("option", { value: "", text: T("Could not load options.") + " " + T(e.message || String(e)) }));
  }
}

// After a form is built, wire each dynamic_select: reload when a dependency
// changes, and auto-load once if every dependency already has a value.
function wireDynamicSelects(tool) {
  for (const field of tool.fields) {
    if (field.type !== "dynamic_select") continue;
    if (field.mode && field.mode !== state.currentMode) continue;
    const sel = document.querySelector(`#tool-form [data-name="${field.name}"]`);
    if (!sel) continue;
    for (const dep of field.depends || []) {
      const depEl = document.querySelector(`#tool-form [data-name="${dep}"]`);
      // 'change' (not 'input') so a path picked via Browse or typed-then-blurred
      // triggers ONE reload, not one expensive bundle-inspect per keystroke.
      if (depEl) depEl.addEventListener("change", () => loadDynamicOptions(field, sel));
    }
    const ready = (field.depends || []).every((d) => {
      const e = document.querySelector(`#tool-form [data-name="${d}"]`);
      return e && e.value;
    });
    if (ready) loadDynamicOptions(field, sel);
  }
}

function renderField(field) {
  const wrap = el("div", { class: "field" + (field.type === "checkbox" ? " checkbox" : "") });
  const id = "f_" + field.name;

  if (field.type === "checkbox") {
    const input = el("input", { type: "checkbox", id });
    input.dataset.name = field.name;
    input.dataset.ftype = "checkbox";
    if (field.default) input.checked = true;
    wrap.appendChild(el("label", {}, [input, document.createTextNode(" " + field.label)]));
    if (field.help) wrap.appendChild(el("div", { class: "help", text: field.help }));
    return wrap;
  }

  wrap.appendChild(el("label", { for: id, text: field.label }));

  if (field.type === "body_parts") {
    if (field.help) wrap.appendChild(el("div", { class: "help", text: field.help }));
    wrap.appendChild(renderBodyParts(field));
    return wrap;
  } else if (field.type === "bone_targets") {
    wrap.appendChild(renderBoneTargets(field));
  } else if (field.type === "select") {
    const sel = el("select", { id });
    sel.dataset.name = field.name;
    sel.dataset.ftype = "select";
    for (const opt of field.options || []) {
      // options may be plain strings (value == label) or {value, label} objects
      const value = (opt && typeof opt === "object") ? opt.value : opt;
      const label = (opt && typeof opt === "object") ? opt.label : opt;
      const o = el("option", { value: String(value), text: typeof opt === "string" ? T(label) : String(label) });
      if (value === field.default) o.selected = true;
      sel.appendChild(o);
    }
    if (field.name === "thumbnail_mode") {
      try { if (localStorage.getItem("sifas_costume_thumbnail_mode") === "3d") sel.value = "3d"; } catch (_) {}
      sel.addEventListener("change", () => { try { localStorage.setItem("sifas_costume_thumbnail_mode", sel.value); } catch (_) {} });
    }
    wrap.appendChild(sel);
    if ((field.options || []).some(option => option && typeof option === "object" && option.help)) {
      const hint = el("div", { class: "help", id: id + "-help" });
      const updateHint = () => {
        const option = field.options.find(option => option && typeof option === "object" && String(option.value) === sel.value);
        hint.textContent = option && option.help || "";
      };
      sel.setAttribute("aria-describedby", hint.id);
      sel.addEventListener("change", updateHint);
      updateHint(); wrap.appendChild(hint);
    }
  } else if (field.type === "dynamic_select") {
    // A select whose options are fetched from the server based on a dependency
    // field (e.g. the donor path) — press Load, or it auto-loads when the
    // dependency is set. Collected like a normal select.
    const sel = el("select", { id });
    sel.dataset.name = field.name;
    sel.dataset.ftype = "select";
    sel.appendChild(el("option", { value: "", text: T(field.blank_label || "(auto)") }));
    const load = el("button", {
      type: "button", text: T("Load"),
      onclick: () => loadDynamicOptions(field, sel),
    });
    wrap.appendChild(el("div", { class: "path-row" }, [sel, load]));
  } else if (field.type === "preset") {
    // A convenience picker: choosing a preset fills sibling fields with named
    // values (restores the GUI's preset buttons). UI-only — not submitted.
    const sel = el("select", { id });
    sel.dataset.name = field.name;
    sel.dataset.ftype = "preset";
    for (const opt of field.options || []) {
      sel.appendChild(el("option", { value: opt.label, text: opt.label }));
    }
    sel.addEventListener("change", () => {
      const chosen = (field.options || []).find((o) => o.label === sel.value);
      if (!chosen || !chosen.set) return;
      for (const k in chosen.set) {
        const t = document.querySelector(`#tool-form [data-name="${k}"]`);
        if (!t) continue;
        if (t.dataset.ftype === "checkbox") t.checked = !!chosen.set[k];
        else t.value = String(chosen.set[k]);
      }
    });
    wrap.appendChild(sel);
  } else if (field.type === "vec3") {
    // three small X/Y/Z inputs on one line, each keeping its own param name
    const row = el("div", { class: "vec3-row" });
    for (const [axis, nm] of [["X", field.name_x], ["Y", field.name_y], ["Z", field.name_z]]) {
      const input = el("input", {
        type: "text",
        value: field.default !== undefined ? String(field.default) : "",
      });
      input.setAttribute("inputmode", "decimal");
      input.setAttribute("placeholder", axis);
      input.setAttribute("aria-label", field.label + " " + axis);
      input.dataset.name = nm;
      input.dataset.ftype = "number";
      row.appendChild(input);
    }
    wrap.appendChild(row);
  } else if (field.type === "path" || field.type === "dir") {
    const input = el("input", { type: "text", id, value: defaultPath(field) });
    input.dataset.name = field.name;
    input.dataset.ftype = field.type;
    const browse = el("button", {
      type: "button", text: T("Browse"),
      onclick: () => openPicker(field.type, (p) => {
        if (!input.isConnected) return;
        input.value = p;
        input.dispatchEvent(new Event("change", { bubbles: true }));  // notify dynamic_select deps
      }, field.root, field.type === "path" && input.value
        ? input.value.replace(/\/[^/]*$/, "") : input.value, { directoriesOnly: field.name === "packs_dir" }),
    });
    const row = el("div", { class: "path-row" }, [input, browse]);
    if (field.type === "path" && field.game_asset === true) {
      row.classList.add("game-asset-row");
      const ownerTool = state.currentTool.id;
      const gameAssets = el("button", { type: "button", class: "game-asset-pick", text: T("Load from game assets"),
        title: T("Load from game assets") + " · " + field.label,
        "aria-label": T("Load from game assets") + " · " + field.label,
        onclick: () => {
          if (!window.GameAssetPicker) return;
          const form = input.closest("#tool-form"), originalValue = input.value, originalLanguage = state.lang;
          const direction = ownerTool === "iosapk_import" && form.querySelector("#f_direction");
          const originalDirection = direction && direction.value;
          const isCurrent = () => input.isConnected && gameAssets.isConnected && form === input.closest("#tool-form") &&
            state.currentTool && state.currentTool.id === ownerTool && state.lang === originalLanguage &&
            sectionNavigation.section === "tools" && input.value === originalValue &&
            (!direction || !input.disabled && direction.value === originalDirection);
          const other = ownerTool === "costume_transplant"
            ? form.querySelector(field.name === "donor" ? "#f_target" : "#f_donor") : null;
          const chosen = other && other.gameAssetChoice;
          const fixed = direction ? { platform: costumeConversionPlatforms(originalDirection).output,
            lockPlatform: true, region: form.querySelector("#f_region").value, downloadByDefault: false }
            : { platform: chosen && chosen.path === other.value ? chosen.platform : null };
          GameAssetPicker.open({ trigger: gameAssets, purpose: "transplant", label: field.label,
            ...fixed, isCurrent,
            onSelect: (path, selection) => {
              if (!isCurrent()) return;
              input.value = path;
              if (!direction) input.gameAssetChoice = { path, platform: selection.platform };
              input.dispatchEvent(new Event("input", { bubbles: true }));
              input.dispatchEvent(new Event("change", { bubbles: true }));
            } });
        } });
      gameAssets.dataset.gameAssetField = field.name;
      row.appendChild(gameAssets);
    }
    wrap.appendChild(row);
  } else if (field.type === "paths") {
    // multi-select: a hidden newline-joined value (collected as the param) plus a
    // visible removable list; one picker confirmation appends multiple files.
    const hidden = el("input", { type: "hidden" });
    hidden.dataset.name = field.name;
    hidden.dataset.ftype = "paths";
    hidden.value = "";
    const listEl = el("ul", { class: "multi-list" });
    const items = () => (hidden.value ? hidden.value.split("\n").filter(Boolean) : []);
    const rerender = () => {
      listEl.innerHTML = "";
      const cur = items();
      if (!cur.length) {
        listEl.appendChild(el("li", { class: "muted", text: T("No files selected.") }));
      }
      for (const [index, p] of cur.entries()) {
        const rm = el("button", {
          type: "button", class: "multi-rm", text: "✕",
          "aria-label": T("Remove") + " " + baseName(p), title: p,
          onclick: () => {
            const restoreFocus = document.activeElement === rm;
            hidden.value = items().filter((q) => q !== p).join("\n"); rerender();
            if (restoreFocus && hidden.isConnected) {
              const buttons = listEl.querySelectorAll(".multi-rm");
              const next = buttons[Math.min(index, buttons.length - 1)] || add;
              try { next.focus({ preventScroll: true }); } catch (_) { next.focus(); }
            }
            hidden.dispatchEvent(new Event("change", { bubbles: true }));
          },
        });
        listEl.appendChild(el("li", {}, [el("span", { text: baseName(p), title: p }), rm]));
      }
    };
    hidden.addEventListener("restore", rerender);
    const add = el("button", {
      type: "button", text: T("Add files"), "data-paths-add": field.name,
      onclick: () => openPicker("paths", (chosen) => {
        if (!hidden.isConnected) return;
        const cur = items();
        const previousLength = cur.length, seen = new Set(cur);
        chosen.forEach(path => { if (!seen.has(path)) { seen.add(path); cur.push(path); } });
        if (cur.length !== previousLength) {
          hidden.value = cur.join("\n"); rerender();
          hidden.dispatchEvent(new Event("change", { bubbles: true }));
        }
      }, field.root, items().length ? items()[items().length - 1].replace(/\/[^/]*$/, "") : ""),
    });
    wrap.appendChild(hidden);
    wrap.appendChild(el("div", { class: "path-row" }, [add]));
    wrap.appendChild(listEl);
    rerender();
  } else if (field.type === "textarea") {
    const ta = el("textarea", { id, rows: "3" });
    ta.value = field.default !== undefined ? String(field.default) : "";
    ta.dataset.name = field.name;
    ta.dataset.ftype = field.type;
    wrap.appendChild(ta);
  } else {
    const input = el("input", {
      type: "text", id,
      value: field.default !== undefined ? String(field.default) : "",
    });
    if (field.type === "number") {
      input.setAttribute("inputmode", "decimal");
      input.classList.add("num"); // narrower than full-width text fields
    }
    input.dataset.name = field.name;
    input.dataset.ftype = field.type;
    wrap.appendChild(input);
  }
  if (field.help) wrap.appendChild(el("div", { class: "help", text: field.help }));
  return wrap;
}

function defaultPath(field) {
  if (field.default !== undefined) return String(field.default);
  // dir fields prefill with their root; file fields start blank
  if (field.type === "dir" && field.root && state.roots[field.root]) return state.roots[field.root];
  return "";
}

function baseName(p) {
  return String(p).replace(/\/+$/, "").split("/").pop();
}

function collectParams() {
  const params = { mode: state.currentMode };
  document.querySelectorAll("#tool-form [data-name]").forEach((inp) => {
    const name = inp.dataset.name;
    if (inp.dataset.ftype === "preset") return; // UI-only; it fills other fields
    if (state.formToolId === "iosapk_import" && inp.disabled) return;
    if (inp.dataset.ftype === "body_parts") params[name] = inp._collectBodyParts();
    else if (inp.dataset.ftype === "bone_targets") params[name] = inp._collectTargets();
    else if (inp.dataset.ftype === "checkbox") params[name] = inp.checked;
    else params[name] = inp.value;
  });
  return params;
}

// -------------------------------------------------------------------- run
async function runTool() {
  if (state.thumbnailRenderController) return;
  const tool = state.currentTool;
  if (!tool || tool.id === TEXTURE_PREVIEWS_TOOL) return;
  if (tool.id === "iosapk_import" && $("#tool-form .run-btn").disabled) return;
  const params = collectParams();
  if (tool.id === "iosapk_import") {
    params.language = state.lang;
    if (params.mode === "single" && params.base_mode === "library" && params.download_missing) {
      const selection = $("#tool-form")._getCostumeMatch();
      if (!selection) return;
      const { region, suit, variant, platform } = selection;
      params.match_selection = { region, suit, variant, platform };
    }
  }

  // generic required-field validation (respects the current single/batch mode)
  const missing = [];
  for (const f of tool.fields) {
    if (f.mode && f.mode !== state.currentMode) continue;
    if (f.required && !String(params[f.name] == null ? "" : params[f.name]).trim()) missing.push(f.label);
  }
  if (missing.length) return alert(T("Please fill in: ") + missing.join(", "));
  if (tool.id === "mesh_baker" && !Object.values(params.body_parts || {}).some((p) => Number(p) !== 100)
      && !(params.targets || []).length && !params.thigh) {
    return alert(T("Choose a body part and move its slider away from 100%, then press Save model."));
  }

  state.jobToolId = tool.id;
  state.jobLabel = tool.label;
  openConsole(tool.label);
  let resp;
  try {
    if (tool.id === "costume_thumbnail_replace" || tool.id === "costume_packer" && params.thumbnail_mode === "3d") {
      if (!window.ViewerThumbnails) throw new Error(T("The automatic 3D thumbnail renderer is unavailable."));
      const thumbnailForm = $("#tool-form"), thumbnailParams = JSON.stringify(params), thumbnailLanguage = state.lang;
      const controller = new AbortController(); state.thumbnailRenderController = controller;
      try {
        const renderThumbnails = tool.id === "costume_thumbnail_replace" ? ViewerThumbnails.prepareUpdater : ViewerThumbnails.preparePacker;
        const thumbnails = await renderThumbnails(params, { signal: controller.signal,
          onProgress: (done, total, name) => { setProgress(done, total); if (name) appendLog(T("Rendering costume thumbnail…") + " " + name); },
          onPreview: (png, receipt) => {
            if (state.currentTool !== tool || $("#tool-form") !== thumbnailForm || state.lang !== thumbnailLanguage ||
                JSON.stringify(collectParams()) !== thumbnailParams) return;
            const field = $(tool.id === "costume_thumbnail_replace" ? "#f_thumbnail_size" : "#f_thumbnail_mode");
            if (!field) return;
            const previewId = tool.id === "costume_thumbnail_replace" ? "costume-thumbnail-replace-preview" : "costume-thumbnail-preview";
            let preview = $("#" + previewId);
            if (!preview) { preview = el("img", { id: previewId, alt: T("Costume thumbnail"), width: "128", height: "128" }); field.parentNode.appendChild(preview); }
            preview.src = png; preview.dataset.sha256 = receipt.sha256; preview.hidden = false;
          } });
        params.thumbnail_plan = thumbnails.token;
      } finally { if (state.thumbnailRenderController === controller) state.thumbnailRenderController = null; }
    }
    resp = await (await fetch("/api/run/" + tool.id, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(params),
    })).json();
  } catch (e) {
    appendLog("ERROR: " + e); finishConsole(e && e.name === "AbortError" ? "cancelled" : "error"); return;
  }
  if (resp.error) { appendLog("ERROR: " + resp.error); finishConsole("error"); return; }
  streamJob(resp.job_id);
}

function streamJob(jobId) {
  state.jobId = jobId;
  const es = new EventSource("/api/jobs/" + jobId + "/events");
  state.es = es;
  es.onmessage = (ev) => {
    let msg;
    try { msg = JSON.parse(ev.data); } catch { return; }
    if (msg.type === "log") appendLog(msg.line);
    else if (msg.type === "progress") setProgress(msg.done, msg.total);
    else if (msg.type === "error") appendLog("ERROR: " + msg.message);
    else if (msg.type === "done") {
      if (msg.summary) appendLog("\n" + msg.summary);
      if (state.jobToolId === "mesh_baker" && msg.status === "done" && Array.isArray(msg.output_paths)) {
        state.savedModelPaths = msg.output_paths.filter((p) => typeof p === "string" && p);
        $("#console-view-model").hidden = !state.savedModelPaths.length;
      }
      if (state.jobToolId === "iosapk_import" && Array.isArray(msg.output_paths)) renderCostumeOutputs(msg.output_paths);
      finishConsole(msg.status);
      es.close(); state.es = null;
    }
  };
  es.onerror = () => { /* server closes the stream on done; ignore */ };
}

async function cancelRun() {
  if (state.thumbnailRenderController) { appendLog(T("[cancelling…]")); state.thumbnailRenderController.abort(); return; }
  if (!state.jobId) return;
  appendLog(T("[cancelling…]"));
  try { await fetch("/api/jobs/" + state.jobId + "/cancel", { method: "POST" }); } catch {}
}

function openConsole(title) {
  $("#console").classList.remove("hidden");
  $("#console-title").textContent = title + " — " + T("running…");
  $("#log").textContent = "";
  $("#cancel-btn").disabled = false;
  state.savedModelPaths = [];
  $("#console-view-model").hidden = true;
  renderCostumeOutputs([]);
  setProgress(0, 1);
}

function renderCostumeOutputs(paths) {
  const list = $("#console-costume-outputs");
  list.replaceChildren();
  for (const path of paths) {
    if (typeof path !== "string" || !path) continue;
    const name = baseName(path);
    const link = el("a", { text: name, title: path, href: "/api/download?path=" + encodeURIComponent(path), download: name });
    const item = el("li", {}, [link]);
    if (window.ElichikaPlatform && ElichikaPlatform.supports("reveal")) {
      item.appendChild(el("button", { type: "button", text: T("Show in Finder"), onclick: () => {
        ElichikaPlatform.request("reveal", { path }).catch((error) => alert(T(String(error.message || error))));
      } }));
    }
    list.appendChild(item);
  }
  list.hidden = !list.childElementCount;
}

function finishConsole(status) {
  const label = status === "done" ? T("done ✓") : status === "cancelled" ? T("cancelled") : T("error ✗");
  $("#console-title").textContent = (state.jobLabel || T("Job")) + " — " + label;
  $("#cancel-btn").disabled = true;
}
function appendLog(line) {
  const log = $("#log");
  log.textContent += (line + "\n");
  log.scrollTop = log.scrollHeight;
}
function setProgress(done, total) {
  const p = $("#progress");
  p.max = total || 1; p.value = done || 0;
  $("#progress-text").textContent = (total ? done + " / " + total : "");
}

// ------------------------------------------------------------- file picker
const PICKER_SELECTION_LIMIT = 128;

function refreshPickerSelection() {
  const picker = state.picker, multi = !!(picker && picker.type === "paths" && !picker.native);
  $("#picker-device-files").disabled = !!(picker && (picker.pending || picker.importing));
  $("#picker-multi-controls").hidden = !multi;
  $("#picker-add-selected").hidden = !multi;
  if (!multi) return;
  const count = picker.selected.size, files = picker.visibleFiles;
  $("#picker-selection-count").textContent = T("Selected files: {count}").replace("{count}", String(count));
  $("#picker-selection-count").title = Array.from(picker.selected).map(baseName).join("\n");
  $("#picker-add-selected").textContent = T("Add selected files ({count})").replace("{count}", String(count));
  $("#picker-add-selected").disabled = picker.pending || !!picker.importing || !count;
  $("#picker-clear-selection").disabled = !!picker.importing || !count;
  const all = files.length > 0 && files.every(path => picker.selected.has(path));
  $("#picker-select-all").textContent = T(all ? "Deselect files in this folder" : "Select files in this folder");
  $("#picker-select-all").disabled = picker.pending || !!picker.importing || !picker.cwd || !files.length;
  $("#picker-select-all").setAttribute("aria-pressed", String(all));
  $("#picker-entries").querySelectorAll("input[data-picker-file]").forEach(input => {
    input.checked = picker.selected.has(input.dataset.pickerFile);
    input.closest("li").classList.toggle("selected", input.checked);
  });
}

function openPicker(type, onPick, rootName, startPath, options) {
  options = options || {};
  if (state.picker && state.picker.importing) state.picker.importing.abort();
  const title = options.title || T(type === "dir" ? "Choose a folder" : type === "paths" ? "Choose bundle files" : "Choose a bundle file");
  const active = document.activeElement;
  const trigger = state.picker && $("#picker").contains(active) ? state.picker.trigger : active;
  const platform = window.ElichikaPlatform, capability = type === "dir" ? "chooseDirectory" : "openFiles";
  if (platform && platform.supports(capability)) {
    const picker = { type, onPick, pending: true, native: true, trigger };
    state.picker = picker;
    const requestOptions = { multiple: type === "paths", title };
    if (options.extensions) requestOptions.extensions = options.extensions;
    platform.request(capability, requestOptions)
      .then((result) => {
        if (state.picker !== picker || result && result.cancelled) return;
        const paths = type === "dir" ? platform.chosenPaths({ paths: result && result.path ? [result.path] : [] }) : platform.chosenPaths(result);
        if (type !== "paths" && paths.length > 1) throw new Error("The file selection response is invalid.");
        if (paths.length) onPick(type === "paths" ? paths.slice() : paths[0]);
      }).catch((error) => { if (state.picker === picker && platform.supports(capability)) alert(T("Cannot open: ") + T(String(error.message || error))); })
      .finally(() => { if (state.picker === picker) closePicker(); });
    return;
  }
  const extensions = options.extensions || [];
  state.picker = { type, onPick, cwd: "", navigation: 0, pending: true, selected: new Set(), visibleFiles: [], trigger,
    directoriesOnly: options.directoriesOnly === true, extensions };
  $("#picker-title").textContent = title;
  $("#picker-device-files").hidden = type === "dir" || options.directoriesOnly === true;
  $("#picker-footer").hidden = type !== "dir" && type !== "paths";
  $("#picker-device-input").multiple = type === "paths";
  $("#picker-device-input").accept = extensions.map(extension => "." + extension).join(",");
  $("#picker-use-folder").style.display = type === "dir" ? "" : "none";
  $("#picker-use-folder").disabled = true;
  $("#picker-crumb").textContent = "";
  $("#picker-entries").textContent = "";
  refreshPickerSelection();
  document.documentElement.classList.add("picker-open");
  $("#picker").classList.remove("hidden");
  renderRoots();
  const start = startPath || (rootName && state.roots[rootName]) || state.roots.home;
  navigate(start);
}
function closePicker() {
  const picker = state.picker;
  $("#picker").classList.add("hidden"); state.picker = null; refreshPickerSelection();
  document.documentElement.classList.remove("picker-open");
  if (picker && picker.importing) picker.importing.abort();
  if (picker && picker.trigger && picker.trigger.isConnected && typeof picker.trigger.focus === "function") {
    try { picker.trigger.focus({ preventScroll: true }); } catch (_) { picker.trigger.focus(); }
  }
}

async function importPickerFiles(files) {
  const picker = state.picker;
  if (!picker || picker.native || picker.pending || picker.importing || picker.type === "dir") return;
  const multiple = picker.type === "paths";
  if ((!multiple && files.length !== 1) || files.length + picker.selected.size > PICKER_SELECTION_LIMIT) {
    $("#picker-crumb").textContent = T("You can select up to 128 files at once.");
    return;
  }
  const transfer = new AbortController();
  picker.importing = transfer;
  refreshPickerSelection();
  try {
    const paths = new Set(picker.selected);
    for (const [index, file] of files.entries()) {
      if (state.picker !== picker) return;
      $("#picker-crumb").textContent = T("Copying file {current} of {total}…")
        .replace("{current}", String(index + 1)).replace("{total}", String(files.length));
      const response = await fetch("/api/fs/import-file?name=" + encodeURIComponent(file.name), {
        method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file, signal: transfer.signal,
      });
      const result = await response.json();
      if (!response.ok || !result.path) throw new Error(result.error || response.statusText);
      paths.add(result.path);
    }
    if (state.picker !== picker) return;
    const chosen = Array.from(paths);
    picker.onPick(multiple ? chosen : chosen[0]);
    if (state.picker === picker) closePicker();
  } catch (error) {
    if (state.picker === picker && error.name !== "AbortError") $("#picker-crumb").textContent = T("Cannot open: ") + T(String(error.message || error));
  } finally {
    picker.importing = null;
    if (state.picker === picker) refreshPickerSelection();
  }
}

function pickerFileIcon(entry) {
  const icon = el("span", { class: "ic", text: entry.is_bundle ? "🎁" : "📄" });
  if (!entry.is_image) return icon;
  const image = el("img", { src: "/api/fs/image-preview?path=" + encodeURIComponent(entry.path), alt: "", loading: "lazy", decoding: "async",
    onerror: () => { image.hidden = true; } });
  return el("span", { class: "picker-image-icon", "aria-hidden": "true" }, [icon, image]);
}

function renderRoots() {
  const picker = state.picker;
  const box = $("#picker-roots");
  box.innerHTML = "";
  for (const [name, path] of Object.entries(state.roots)) {
    box.appendChild(el("button", { text: name, onclick: () => { if (state.picker === picker) navigate(path); } }));
  }
}

async function navigate(path) {
  const picker = state.picker;
  if (!picker || picker.importing) return;
  const navigation = ++picker.navigation;
  const isCurrent = () => state.picker === picker && picker.navigation === navigation;
  picker.pending = true;
  picker.cwd = "";
  picker.visibleFiles = [];
  $("#picker-use-folder").disabled = true;
  $("#picker-crumb").textContent = "";
  $("#picker-entries").textContent = "";
  refreshPickerSelection();
  let data;
  try {
    const dirs = picker.directoriesOnly ? "&dirs=1" : "";
    data = await (await fetch("/api/fs/list?path=" + encodeURIComponent(path || "") + dirs)).json();
    if (data.error) throw new Error(data.error);
  } catch (e) {
    if (isCurrent()) {
      picker.pending = false;
      refreshPickerSelection();
      $("#picker-crumb").textContent = T("Cannot open: ") + T(String(e.message || e));
    }
    return;
  }
  if (!isCurrent()) return;
  picker.pending = false;
  refreshPickerSelection();
  picker.cwd = data.path;
  $("#picker-use-folder").disabled = !picker.cwd;
  $("#picker-crumb").textContent = data.path;
  const ul = $("#picker-entries");
  ul.innerHTML = "";
  function directoryEntry(name, destination, icon) {
    const go = () => { if (isCurrent()) navigate(destination); };
    return el("li", { role: "button", tabindex: "0", onclick: go, onkeydown: event => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); go(); }
    } }, [el("span", { class: "ic", text: icon }), document.createTextNode(name)]);
  }
  if (data.parent) {
    ul.appendChild(directoryEntry("..", data.parent, "↩"));
  }
  for (const e of data.entries) {
    if (e.is_dir) {
      ul.appendChild(directoryEntry(e.name, e.path, "📁"));
    } else if (picker.extensions.length && !picker.extensions.some(extension => e.name.toLowerCase().endsWith("." + extension.toLowerCase()))) {
      continue;
    } else if (picker.type === "path") {
      const pick = () => {
        if (!isCurrent() || picker.importing) return;
        picker.onPick(e.path);
        if (isCurrent()) closePicker();
      };
      const li = el("li", { class: e.is_bundle ? "bundle" : "", role: "button", tabindex: "0", onclick: pick,
        onkeydown: event => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); pick(); } } },
        [pickerFileIcon(e), el("span", { class: "picker-file-name", text: e.name }),
         el("span", { class: "sz", text: fmtSize(e.size) })]);
      ul.appendChild(li);
    } else if (picker.type === "paths") {
      picker.visibleFiles.push(e.path);
      const input = el("input", { type: "checkbox", "data-picker-file": e.path, "data-path": e.path, "aria-label": T("Select file") + " " + e.name });
      input.checked = picker.selected.has(e.path);
      input.addEventListener("change", () => {
        if (!isCurrent() || picker.pending || picker.importing) { input.checked = picker.selected.has(e.path); return; }
        if (input.checked && !picker.selected.has(e.path) && picker.selected.size >= PICKER_SELECTION_LIMIT) {
          alert(T("You can select up to 128 files at once."));
        } else if (input.checked) picker.selected.add(e.path);
        else picker.selected.delete(e.path);
        refreshPickerSelection();
      });
      ul.appendChild(el("li", { class: (e.is_bundle ? "bundle " : "") + "picker-multi-file" },
        [el("label", { class: "picker-file-choice" }, [input,
          pickerFileIcon(e),
          el("span", { class: "picker-file-name", text: e.name }), el("span", { class: "sz", text: fmtSize(e.size) })])]));
    }
  }
  picker.visibleFiles = Array.from(new Set(picker.visibleFiles));
  refreshPickerSelection();
}

function fmtSize(n) {
  if (n === undefined) return "";
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB";
  return (n / 1024 / 1024).toFixed(1) + " MB";
}

// ---------------------------------------------------------------- gallery
async function loadGallery() {
  const path = $("#gallery-path").value;
  const grid = $("#gallery-grid");
  grid.innerHTML = "<p class='hint'>" + T("Loading…") + "</p>";
  if (!path) { grid.innerHTML = "<p class='hint'>" + T("Pick a folder first.") + "</p>"; return; }
  let data;
  try { data = await (await fetch("/api/fs/list?path=" + encodeURIComponent(path))).json(); }
  catch (e) { grid.innerHTML = "<p class='hint'>" + T("Error") + ": " + e + "</p>"; return; }
  if (data.error) { grid.innerHTML = "<p class='hint'>" + data.error + "</p>"; return; }
  const bundles = data.entries.filter((e) => !e.is_dir && e.is_bundle);
  grid.innerHTML = "";
  if (!bundles.length) { grid.innerHTML = "<p class='hint'>" + T("No bundles here.") + "</p>"; return; }
  for (const b of bundles) {
    const img = el("img", { src: "/api/thumb?path=" + encodeURIComponent(b.path), alt: b.name, loading: "lazy" });
    img.addEventListener("error", () => {
      const ph = el("div", { class: "noimg", text: T("no preview") });
      img.replaceWith(ph);
    });
    const view = el("button", { type: "button", class: "gallery-view-model", text: T("View in 3D"),
      onclick: () => openModelViewer([b.path]) });
    grid.appendChild(el("div", { class: "gcard" }, [img, el("div", { class: "cap", text: b.name }), view]));
  }
}

window.addEventListener("DOMContentLoaded", init);
