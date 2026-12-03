/* Local costume viewer. Three.js and its loaders are bundled with the app. */
(function () {
  "use strict";

  var MAX_FILES = 8;
  var MAX_MOTION_FILES = 256;
  var MAX_GLB_BYTES = 64 * 1024 * 1024;
  var config = null;
  var mounted = false;
  var pendingOpen = null;
  var paths = [];
  var gameSource = null;
  var loadedPaths = [];
  var importedGameMotionPaths = [];
  var motionLibraryPaths = [];
  var loadedMotionPaths = [];
  var audioBindingKey = "";
  var loadedAutoFace = true;
  var variantChoices = Object.create(null);
  var variantOptions = Object.create(null);
  var loadedVariants = [];
  var variantFocus = "";
  var metadata = null;
  var generation = 0;
  var controller = null;
  var loading = false;
  var active = false;
  var lost = false;
  var renderer = null;
  var qualityController = null;
  var modelRenderInfo = { triangles: 0, calls: 0, lines: 0, points: 0 };
  var scene = null;
  var camera = null;
  var controls = null;
  var model = null;
  var rigController = null;
  var persistenceController = null;
  var meshToolsController = null;
  var textureToolsController = null;
  var interactionController = null;
  var transplantController = null;
  var accessoryController = null;
  var outlineController = null;
  var partInputs = [];
  var materialController = null;
  var discardPendingPreview = null;
  var lastFrameTime = 0;
  var materialPreference = "sifas";
  var RIMLIGHT_KEY = "elichika.viewer.rimlight.v1";
  var rimlightPreference = false;
  var MATCAP_KEY = "elichika.viewer.matcap.v1";
  var matcapPreference = true;
  var OUTLINE_VISIBILITY_KEY = "elichika.viewer.outline-visibility.v1";
  var outlineVisibility = "original";
  var NEAR_CLIP_KEY = "elichika.viewer.near-clip.v1";
  var nearClipPreference = { enabled: false, distance: 0.03 };
  var frame = 0;
  var resizeObserver = null;
  var stageObserver = null;
  var stageVisible = true;
  var bounds = null;
  var cameraClipRadius = 0.01;
  var expanded = false;
  var minimized = false;
  var minimizedControlsEnabled = true;
  var minimizeDirection = "height";
  var minimizeAfterFullscreen = false;
  var minimizeExitWait = "";
  var minimizeExitTimer = 0;
  var expandedSnapshot = null;
  var fullscreenMode = "none";
  var fullscreenPending = "";
  var fullscreenWanted = false;
  var fullscreenSnapshot = null;
  var fullscreenTimer = 0;
  var lastFullscreenExit = 0;
  var resizeFrame = 0;
  var PANEL_WIDTH_KEY = "elichika.viewer.panel-width.v1";
  var panelWidthPreference = null;
  var FILES_WIDTH_KEY = "elichika.viewer.files-width.v1";
  var filesWidthPreference = null;
  var panelDrag = null;
  var compactControls = false;
  var shortHeight = false;
  var androidViewport = null;
  var androidEditorLayout = null;
  var layoutHomes = [];
  var shortScroll = null;
  var pickerHome = null;
  var pickerObserver = null;
  var outsideFocus = [];
  var infoAutoOpened = false;
  var shownInfoAlerts = Object.create(null);
  var warningAlertKeys = [];
  var seriousWarning = false;
  var materialFailure = false;
  var qualityFailure = false;
  var layoutNotice = "";
  var layoutListeners = [];
  var hudPress = null;
  var layoutState = { viewport: null, stage: null, safeInsets: { top: 0, right: 0, bottom: 0, left: 0 } };
  var statusKey = "Choose a costume file to begin.";
  var statusError = false;
  var statusDetail = "";
  var destroyed = false;
  var swingSubdividing = false;
  var swingMessage = null;
  var renderedFrames = 0;
  var framingState = null;
  // Fitting is explicit, never a render-loop task. Bound the optional precise
  // snapshot to 8 MiB (three Float64 and two Float32 values per source vertex).
  var MAX_FIT_VERTICES = 250000;
  var MAX_FIT_TRIANGLE_VISITS = 1000000;

  function node(id) { return document.getElementById(id); }
  function workbenchBusy() {
    return !!(swingSubdividing || meshToolsController && (meshToolsController.getStatus ? meshToolsController.getStatus() : meshToolsController.getState()).busy ||
      transplantController && transplantController.getState().busy);
  }
  function meshDraftPending() { return !!(meshToolsController && (meshToolsController.getStatus ? meshToolsController.getStatus() : meshToolsController.getState()).dirty); }
  function meshSelectionPending() { return !!(meshToolsController && (meshToolsController.getStatus ? meshToolsController.getStatus() : meshToolsController.getState()).hasUnappliedSelection); }
  function authoringState() {
    var state = rigController && rigController.getAuthoringState ? rigController.getAuthoringState() : null;
    if (state && textureToolsController) {
      var values = textureToolsController.getEdits();
      if (values.length) state.textures = values;
    }
    return state;
  }
  function restoreTextureState(state) {
    var rows = state && state.textures || [];
    if (!textureToolsController) {
      if (rows.length) return Promise.reject(new Error("The texture editor is unavailable."));
      return Promise.resolve();
    }
    return Promise.resolve(textureToolsController.restoreEdits(rows));
  }
  function bodyEditingMetadata() {
    var value = metadata && metadata.editing;
    if (value && value.bodyEditingAvailable === false) return Object.assign({}, value, {
      available: false, reason: value.bodyEditingReason || "This model has no editable rig."
    });
    return value;
  }
  function workbenchChanged() {
    if (rigController) rigController.setInteractive(!loading && !lost && !workbenchBusy() &&
      !(persistenceController && persistenceController.getState().busy));
    if (persistenceController) persistenceController.refresh();
    if (transplantController) transplantController.refresh();
    if (outlineController) outlineController.refresh();
    refreshMotionLibrary();
    refreshSwingSubdivision();
    if (interactionController) interactionController.refresh();
  }
  function t(key) { return config && config.translate ? config.translate(key) : key; }
  function swingChoices() {
    var editing = metadata && metadata.editing;
    return editing && editing.swingSubdivision || [];
  }
  function swingChoiceKey(choice) { return choice.source + "/" + choice.group; }
  function selectedSwingChoice() {
    var select = node("viewer-swing-garment");
    return swingChoices().find(function (choice) { return swingChoiceKey(choice) === select.value; });
  }
  function refreshSwingSubdivision() {
    var garment = node("viewer-swing-garment");
    if (!garment) return;
    var choices = swingChoices(), previous = garment.value;
    var labels = choices.map(function (choice) {
      var garmentName = t(choice.group === "skirt" ? "Skirt" : "Cape");
      return choices.length > 1 ? garmentName + " · " +
        (sourceLabel(choice.source) || modelLabel(loadedPaths[choice.source] || loadedPaths[0]) || String(choice.source + 1)) : garmentName;
    });
    if (garment.options.length !== choices.length || choices.some(function (choice, index) {
      return garment.options[index].value !== swingChoiceKey(choice) || garment.options[index].textContent !== labels[index];
    })) {
      garment.replaceChildren();
      choices.forEach(function (choice, index) { garment.appendChild(new Option(labels[index], swingChoiceKey(choice))); });
      if (choices.some(function (choice) { return swingChoiceKey(choice) === previous; })) garment.value = previous;
    }
    var choice = selectedSwingChoice(), segments = node("viewer-swing-segments"), radius = node("viewer-swing-radius");
    var saved = persistenceController && persistenceController.getState();
    var disabled = !choice || !model || loading || lost || workbenchBusy() ||
      saved && (saved.busy || saved.reviewingSaved) || !sameSelection(loadedPaths, loadedAutoFace, loadedVariants);
    var blocked = textureToolsController && textureToolsController.hasPending() ?
      "Apply or cancel the texture preview before saving." : meshSelectionPending() ? "Apply selected face deletions before saving." : "";
    garment.disabled = segments.disabled = radius.disabled = !!disabled;
    node("viewer-swing-hip-label").hidden = !choice || !choice.hip;
    node("viewer-swing-hip").disabled = !!disabled || !choice || !choice.hip;
    node("viewer-swing-save").disabled = !!disabled || !!blocked;
    var count = node("viewer-swing-count");
    var text = choice ? t("Adds {bones} swing bones across {links} upper links.")
      .replace("{bones}", choice.links * (Number(segments.value) - 1)).replace("{links}", choice.links) :
      t(model ? "No upper skirt or cape swing links are available to split." : "Open a model first.");
    if (count.textContent !== text) count.textContent = text;
    var status = node("viewer-swing-status");
    text = swingMessage ? t(swingMessage.key).replace("{bones}", swingMessage.bones || "")
      .replace("{path}", function () { return swingMessage.path || ""; }) + (swingMessage.detail ? " " + t(swingMessage.detail) : "") : t(blocked);
    if (status.textContent !== text) status.textContent = text;
    status.classList.toggle("error", !!(swingMessage && swingMessage.error));
    status.hidden = !text;
  }
  async function saveSwingSubdivision() {
    var choice = selectedSwingChoice();
    if (!choice || node("viewer-swing-save").disabled) return;
    var result, copyPath;
    try {
      var before = captureViewerCheckpoint();
      var subdivision = { source: choice.source, group: choice.group, segments: Number(node("viewer-swing-segments").value),
        radius: Number(node("viewer-swing-radius").value), hip: choice.hip && node("viewer-swing-hip").checked };
      swingSubdividing = true;
      swingMessage = { key: "Saving the subdivided costume…" };
      workbenchChanged();
      var response = await window.fetch("/api/viewer/mesh/swing-subdivision", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token: metadata.editing.token, state: before.meshState || { version: 1, meshes: [] },
          bodyState: before.authoring, subdivision: subdivision }) });
      result = await response.json();
      if (!response.ok || result.error) throw new Error(result.error || response.statusText);
      copyPath = result.subdivided_path;
      var opened = await openTransplantFiles(result.preview_paths, result.preview_variants, before);
      swingMessage = opened ? { key: "Opened a copy with {bones} new swing bones.", bones: result.summary.find(function (row) {
        return row.addedBones;
      }).addedBones } : { key: "Saved subdivided copy at {path}.", path: copyPath };
    } catch (error) {
      swingMessage = copyPath ? { key: "Saved subdivided copy at {path}.", path: copyPath, detail: error.message, error: true } :
        { key: "The garment swing bones could not be subdivided.", detail: error.message, error: true };
    } finally {
      swingSubdividing = false;
      if (!destroyed) workbenchChanged();
    }
  }
  function interactionSources() {
    var uvMoveTitle = node("viewer-texture-uv-move-toggle");
    return [
      { id: "texture", label: t("Texture"), control: "viewer-texture-scene-mode", panel: "viewer-texture-tools" },
      { id: "uv-move", label: uvMoveTitle && uvMoveTitle.textContent,
        control: "viewer-uv-move-scene-mode", panel: "viewer-uv-move-panel" },
      { id: "modify", label: t("Mesh modify"), control: "viewer-mesh-modify-scene-mode", panel: "viewer-mesh-modify" },
      { id: "delete", label: t("Mesh deleter"), control: "viewer-mesh-deleter-scene-mode", panel: "viewer-mesh-deleter" },
      { id: "outline", label: t("Character outline"), control: "viewer-outline-scene-mode", panel: "viewer-outline-card" }
    ];
  }
  function interactionActions() {
    var result = [], textureMode = textureToolsController && (textureToolsController.getSceneMode ? textureToolsController.getSceneMode() : textureToolsController.getState().sceneMode);
    var outlineActive = outlineController && outlineController.isSceneEditing && outlineController.isSceneEditing();
    var saved = persistenceController && persistenceController.getState(), readOnly = !!(saved && saved.reviewingSaved);
    interactionSources().forEach(function (source) {
      var control = node(source.control), panel = node(source.panel); if (!control || !panel) return;
      Array.prototype.forEach.call(control.options, function (option) {
        if (option.value === "orbit") return;
        var activeMode = panel.open && !panel.classList.contains("panel-setting-hidden") && control.value === option.value;
        if (source.id === "outline") activeMode = !!outlineActive && control.value === option.value;
        else if (source.id !== "texture" && source.id !== "uv-move" && (textureMode && textureMode !== "orbit" || outlineActive)) activeMode = false;
        result.push({ key: source.id + ":" + option.value, group: source.label, label: option.textContent,
          control: source.control, panel: source.panel, active: !!activeMode,
          disabled: !model || loading || lost || readOnly || control.disabled || option.disabled });
      });
    });
    return result;
  }
  function leaveInteractionEditing() {
    if (textureToolsController && (textureToolsController.getSceneMode ? textureToolsController.getSceneMode() : textureToolsController.getState().sceneMode) !== "orbit") textureToolsController.setSceneMode("orbit");
    if (outlineController && outlineController.isSceneEditing && outlineController.isSceneEditing()) outlineController.setSceneEditing(false);
    ["viewer-mesh-modify-scene-mode", "viewer-mesh-deleter-scene-mode"].forEach(function (id) {
      var select = node(id); if (select && select.value !== "orbit") { select.value = "orbit"; select.dispatchEvent(new Event("change", { bubbles: true })); }
    });
  }
  function chooseInteractionEditing(key) {
    var action = interactionActions().find(function (value) { return value.key === key; }); if (!action || action.disabled) return false;
    leaveInteractionEditing();
    var source = interactionSources().find(function (value) { return value.id === key.split(":")[0]; }), panel = node(source.panel), control = node(source.control);
    panel.open = true;
    if (source.id === "texture" || source.id === "uv-move") textureToolsController.setSceneMode(key.slice(key.indexOf(":") + 1), source.id === "uv-move");
    else if (source.id === "outline") outlineController.setSceneEditing(true);
    else { control.value = key.slice(key.indexOf(":") + 1); control.dispatchEvent(new Event("change", { bubbles: true })); }
    requestRender(); return true;
  }
  function ensureInteractionTools() {
    if (interactionController || !window.ViewerInteractionTools) return;
    interactionController = window.ViewerInteractionTools.create({ stage: node("viewer-stage"), translate: t,
      context: function () { var saved = persistenceController && persistenceController.getState(); return { loaded: !!model,
        disabled: !active || loading || lost || workbenchBusy() || !!(saved && saved.busy) }; },
      getRuntime: function () { return { controls: controls, camera: camera, domElement: renderer && renderer.domElement, requestRender: requestRender }; },
      getEditActions: interactionActions, leaveEditing: leaveInteractionEditing, chooseEdit: chooseInteractionEditing,
      canClearSelection: function () { var owner = selectionController(); return !!(owner && owner.canClearSelection && owner.canClearSelection()); },
      clearSelection: function () { var owner = selectionController(); return !!(owner && owner.clearSelection && owner.clearSelection()); } });
  }
  function selectionController() {
    var editing = interactionActions().find(function (action) { return action.active; });
    var last = interactionController && interactionController.getState().edit;
    var source = (editing ? editing.key : last || "").split(":")[0];
    return source === "texture" || source === "uv-move" ? textureToolsController : source === "modify" || source === "delete" ? meshToolsController : null;
  }
  function basename(path) { return String(path).replace(/\/+$/, "").split("/").pop(); }
  // Readable member/costume names of chosen files (POST /api/viewer/model-labels).
  // They are display text only: paths, hashes and receipts stay the identity,
  // and the file name stays in each title. A file nothing describes keeps
  // its file name.
  var modelLabels = Object.create(null), labelRequests = Object.create(null);
  function pageLanguage() { var code = (document.documentElement.lang || "en").split("-")[0]; return ["en", "ko", "ja"].indexOf(code) >= 0 ? code : "en"; }
  function labelText(parts) { return parts && parts.label && typeof parts.label[pageLanguage()] === "string" && parts.label[pageLanguage()] || ""; }
  function modelLabel(path) { return labelText(modelLabels[path]) || basename(path); }
  function labelDetail(path) {
    var parts = modelLabels[path], file = basename(path);
    if (!labelText(parts)) return file;
    var detail = t("File") + ": " + file;
    if (parts.region && typeof parts.suitId === "number") detail += " · " + replaceValues(t("{region} costume ID {id}"), { region: String(parts.region).toUpperCase(), id: parts.suitId });
    return detail;
  }
  // Two chosen files with the same readable name (the label already names a
  // non-default view) are told apart by their costume number, then by order.
  function displayLabels(list) {
    var names = list.map(modelLabel), counts = Object.create(null), again = Object.create(null), seen = Object.create(null);
    names.forEach(function (name) { counts[name] = (counts[name] || 0) + 1; });
    var extended = names.map(function (name, index) {
      var parts = modelLabels[list[index]];
      if (counts[name] < 2 || !labelText(parts)) return name;
      return parts.region && typeof parts.suitId === "number" ? name + " · " + String(parts.region).toUpperCase() + " #" + parts.suitId : name;
    });
    extended.forEach(function (name, index) { if (labelText(modelLabels[list[index]])) again[name] = (again[name] || 0) + 1; });
    return extended.map(function (name) {
      if (!(again[name] > 1)) return name;
      seen[name] = (seen[name] || 0) + 1;
      return name + " (" + seen[name] + ")";
    });
  }
  // ["004 소노다 우미", "<costume> …"] when a shown label starts with its member.
  function memberLine(path, label) {
    var parts = modelLabels[path], code = pageLanguage();
    if (!labelText(parts) || typeof parts.owner !== "number" || !(parts.owner > 0 && parts.owner < 1000) || !parts.member || typeof parts.member[code] !== "string") return null;
    var member = ("00" + parts.owner).slice(-3) + " " + parts.member[code];
    return label.indexOf(member + " · ") === 0 && label.length > member.length + 3 ? [member, label.slice(member.length + 3)] : null;
  }
  function requestModelLabels(list) {
    var pending = list.filter(function (path) { return labelRequests[path]; }).map(function (path) { return labelRequests[path]; });
    var wanted = list.filter(function (path, index) { return typeof path === "string" && path && list.indexOf(path) === index && !(path in modelLabels) && !labelRequests[path]; }).slice(0, 16);
    if (!wanted.length || typeof window.fetch !== "function") return Promise.all(pending);
    var request = window.fetch("/api/viewer/model-labels", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ paths: wanted }) })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (data) {
        if (destroyed) return;
        var rows = data && Array.isArray(data.labels) ? data.labels : [];
        wanted.forEach(function (path) {
          var row = rows.filter(function (item) { return item && item.path === path; })[0];
          modelLabels[path] = row && row.label && typeof row.label === "object" ? row : null;
        });
        renderFiles();
        if (persistenceController && persistenceController.labelsChanged) persistenceController.labelsChanged();
        if (meshToolsController && meshToolsController.refresh) meshToolsController.refresh();
      })
      .catch(function () {})
      .then(function () { wanted.forEach(function (path) { if (labelRequests[path] === request) delete labelRequests[path]; }); });
    wanted.forEach(function (path) { labelRequests[path] = request; });
    return Promise.all(pending.concat([request]));
  }
  // The readable name of one opened source (texture and mesh pickers):
  // "004 소노다 우미 · <costume>" for a body, "004 소노다 우미 · 얼굴(자동)"
  // for its automatic face; "" when nothing names it (the file name shows).
  function sourceLabel(index) {
    var rows = metadata && metadata.editing && metadata.editing.modPackaging && metadata.editing.modPackaging.sources;
    var row = Array.isArray(rows) ? rows[index] : null, code = pageLanguage();
    if (!row) return "";
    if (row.kind === "face") return row.label && row.label[code] || t("Face (automatic)");
    return row.label && typeof row.label[code] === "string" ? row.label[code] : "";
  }
  function labelFor(path) { requestModelLabels([path]); return modelLabel(path); }
  function variantsFor(selected) { return selected.map(function (path) { return variantChoices[path] || "primary"; }); }
  function sameSelection(selected, autoFace, variants) {
    return !destroyed && JSON.stringify(paths) === JSON.stringify(selected) &&
      node("viewer-auto-face").checked === autoFace &&
      JSON.stringify(variantsFor(paths)) === JSON.stringify(variants);
  }
  function variantsLoaded() { return JSON.stringify(variantsFor(paths)) === JSON.stringify(loadedVariants); }
  function readVariantOptions(records, selected, variants, requested) {
    var result = Object.create(null), indices = Object.create(null), resolved = variants.slice();
    if (records === undefined) records = [];
    if (!Array.isArray(records) || records.length > selected.length) throw new Error(t("The costume variant could not be selected."));
    records.forEach(function (record) {
      var index = record && record.source_index;
      if (typeof index !== "number" || Math.floor(index) !== index || index < 0 || index >= selected.length ||
          indices[index] || !Array.isArray(record.choices) || record.choices.length !== 2 ||
          record.choices.indexOf("primary") < 0 || record.choices.indexOf("unmasked") < 0 ||
          ["primary", "unmasked"].indexOf(record.selected) < 0 ||
          Object.prototype.hasOwnProperty.call(requested, index) && record.selected !== variants[index]) {
        throw new Error(t("The costume variant could not be selected."));
      }
      indices[index] = true;
      resolved[index] = record.selected;
      result[selected[index]] = { selected: record.selected, choices: ["primary", "unmasked"] };
    });
    selected.forEach(function (path, index) {
      if ((variants[index] !== "primary" || Object.prototype.hasOwnProperty.call(requested, index)) && !result[path]) {
        throw new Error(t("The costume variant could not be selected."));
      }
    });
    return { options: result, variants: resolved };
  }

  function renderVariantOptions() {
    var box = node("viewer-variant-options");
    if (!box) return;
    box.textContent = "";
    var offered = paths.filter(function (path) { return !!variantOptions[path]; });
    box.hidden = !offered.length;
    offered.forEach(function (path) {
      var label = document.createElement("label"), title = document.createElement("span");
      title.textContent = t("Rina face") + (offered.length > 1 ? " · " + modelLabel(path) : "");
      title.title = path;
      var select = document.createElement("select"), index = paths.indexOf(path);
      select.id = "viewer-variant-" + index;
      select.dataset.viewerVariantIndex = String(index);
      select.setAttribute("aria-label", t("Rina face") + " · " + modelLabel(path));
      select.setAttribute("aria-describedby", "viewer-variant-help");
      ["primary", "unmasked"].forEach(function (choice) {
        var option = document.createElement("option"); option.value = choice;
        option.textContent = t(choice === "primary" ? "Rina board" : "Normal face");
        select.appendChild(option);
      });
      select.value = variantChoices[path] || "primary";
      select.disabled = loading || lost;
      select.addEventListener("change", function () {
        if (loading || lost || (this.value !== "primary" && this.value !== "unmasked")) return;
        variantChoices[path] = this.value; variantFocus = path;
        filesChanged(); loadSelected();
      });
      label.appendChild(title); label.appendChild(select); box.appendChild(label);
      if (!loading && variantFocus === path) { focusElement(select); variantFocus = ""; }
    });
    if (offered.length) {
      var help = document.createElement("p"); help.id = "viewer-variant-help";
      help.textContent = t("Changing the face style reloads the model."); box.appendChild(help);
    }
  }
  function replaceValues(text, values) {
    return text.replace(/\{([a-z_]+)\}/g, function (_, key) {
      return values[key] === undefined ? "" : String(values[key]);
    });
  }

  function setStatus(key, isError, detail) {
    statusKey = key;
    statusError = !!isError;
    statusDetail = detail ? String(detail).slice(0, 350) : "";
    refreshStatus();
  }

  function refreshStatus() {
    var message = t(statusKey);
    if (statusKey === "Model ready." && metadata && metadata.stats) {
      message += " " + replaceValues(t("Meshes: {meshes} · Triangles: {triangles}"), metadata.stats);
    }
    node("viewer-status").textContent = message + (statusDetail ? " " + t(statusDetail) : "");
    node("viewer-status").classList.toggle("error", statusError);
    refreshInfoVisibility();
  }

  function refreshInfoVisibility() {
    var info = node("viewer-info");
    if (!info) return;
    var alert = statusError || seriousWarning || materialFailure || qualityFailure || !!layoutNotice;
    var keys = seriousWarning ? warningAlertKeys.slice() : [];
    if (statusError) keys.push("error:" + statusKey + ":" + statusDetail);
    if (materialFailure) keys.push("material:" + node("viewer-material-warning").textContent);
    if (qualityFailure) keys.push("quality:edge-smoothing-unavailable");
    if (layoutNotice) keys.push("layout:" + layoutNotice);
    info.classList.toggle("viewer-info-alert", !!alert);
    // Loading another motion refreshes the same costume diagnostics. A warning
    // already presented to the user must not reopen the full help popover.
    if (keys.some(function (key) { return !shownInfoAlerts[key]; })) {
      keys.forEach(function (key) { shownInfoAlerts[key] = true; });
      if (!info.open) { infoAutoOpened = true; info.open = true; }
    }
    else if (!alert && infoAutoOpened) { info.open = false; infoAutoOpened = false; }
    info.classList.toggle("viewer-info-automatic-alert", info.open && infoAutoOpened);
    refreshPopoverStack(info.open ? info : null);
  }

  function refreshPopoverStack(preferred) {
    var menu = node("viewer-view-menu"), info = node("viewer-info"), workspace = node("viewer-workspace-menu");
    var popovers = [menu, info, workspace].filter(function (item) { return !!item; });
    var opened = popovers.filter(function (item) { return item.open; });
    if (opened.length > 1) {
      var keep = preferred && preferred.open ? preferred : info && info.open ? info : opened[0];
      popovers.forEach(function (item) {
        if (item === keep || !item.open) return;
        item.open = false;
        if (item === info) infoAutoOpened = false;
      });
    }
    var top = node("viewer-stage-tools-top"), bottom = node("viewer-stage-tools-bottom");
    [top, bottom].forEach(function (hud) {
      if (hud) hud.classList.toggle("viewer-popover-open", popovers.some(function (item) { return item.open && hud.contains(item); }));
    });
  }

  function bindViewportPopover(details) {
    if (!details) return;
    var summary = details.querySelector("summary");
    if (summary) summary.addEventListener("click", function (event) {
      // details' toggle event is deferred. Update stacking during this actual
      // activation so another control can be hit-tested in the same turn.
      event.preventDefault();
      if (details === node("viewer-info")) {
        infoAutoOpened = false;
        details.classList.remove("viewer-info-automatic-alert");
      }
      details.open = !details.open;
      refreshPopoverStack(details.open ? details : null);
    });
    details.addEventListener("toggle", function () { refreshPopoverStack(details.open ? details : null); });
  }

  function viewportRect() {
    var visual = window.visualViewport;
    // At normal page zoom the Android host knows how much of its laid-out
    // WebView is physically visible. Its scale also transforms the WebView,
    // so Chromium's keyboard calculation can subtract that area again.
    var atDefaultZoom = !visual || Math.abs(visual.scale - 1) < .001;
    var nativeHeight = androidViewport && androidViewport.visibleFraction && atDefaultZoom ?
      window.innerHeight * androidViewport.visibleFraction : null;
    return { width: visual && visual.width || window.innerWidth,
      height: nativeHeight || visual && visual.height || window.innerHeight,
      top: visual && visual.offsetTop || 0, left: visual && visual.offsetLeft || 0 };
  }

  function setAndroidViewport(value) {
    var reported = value && value.visibleFraction;
    var fraction = Number.isFinite(reported) && reported > 0 && reported <= 1 ? reported : null;
    var imeVisible = !!(value && value.imeVisible);
    document.documentElement.classList.add("elichika-android");
    if (androidViewport && androidViewport.visibleFraction === fraction && androidViewport.imeVisible === imeVisible) return;
    androidViewport = { visibleFraction: fraction, imeVisible: imeVisible };
    scheduleResize();
    window.dispatchEvent(new Event("elichika-viewport-change"));
  }

  function androidEditor() {
    var focused = document.activeElement, tab = node("tab-viewer");
    if (!androidViewport || !focused || !tab.contains(focused)) return null;
    if (focused.isContentEditable) return focused;
    if (focused.disabled || focused.readOnly) return null;
    if (focused.tagName === "TEXTAREA" || focused.tagName === "INPUT" &&
      ["text", "search", "number", "email", "tel", "url", "password"].indexOf(focused.type) >= 0) return focused;
    return null;
  }

  function revealInViewerScrollers(element, viewport) {
    var tab = node("tab-viewer");
    if (!tab.contains(element)) return;
    for (var parent = element.parentElement; parent && parent !== tab; parent = parent.parentElement) {
      if (parent.scrollHeight <= parent.clientHeight || !/^(auto|scroll)$/.test(window.getComputedStyle(parent).overflowY)) continue;
      var container = parent.getBoundingClientRect(), item = element.getBoundingClientRect();
      var top = Math.max(container.top + parent.clientTop, viewport.top);
      var bottom = Math.min(container.top + parent.clientTop + parent.clientHeight, viewport.top + viewport.height);
      if (bottom <= top) continue;
      var taller = item.height > bottom - top;
      if (item.top < top && item.bottom <= bottom) parent.scrollTop += taller ? item.bottom - bottom : item.top - top;
      else if (item.bottom > bottom && item.top >= top) parent.scrollTop += taller ? item.top - top : item.bottom - bottom;
    }
  }

  function revealControl(element, viewport) {
    if (androidViewport && document.documentElement.matches(".elichika-embedded.viewer-lock-page-scroll")) revealInViewerScrollers(element, viewport || viewportRect());
    else element.scrollIntoView({ block: "nearest" });
  }

  function revealAndroidEditor(editor, viewport) {
    var previous = androidEditorLayout;
    androidEditorLayout = editor ? { editor: editor, width: viewport.width, height: viewport.height, imeVisible: androidViewport.imeVisible } : null;
    // A genuine size/focus change can hide the field after the browser's focus
    // scroll. Do not recenter it when the user subsequently moves the panel.
    if (editor && (!previous || previous.editor !== editor || previous.width !== viewport.width ||
      previous.height !== viewport.height || previous.imeVisible !== androidViewport.imeVisible)) revealControl(editor, viewport);
  }

  function updatePageScrollLock() {
    var sideBySide = minimized ? minimizeDirection === "width" : window.innerWidth >= 720;
    document.documentElement.classList.toggle("viewer-lock-page-scroll", active && (sideBySide || expanded || shortHeight));
  }

  function scheduleResize() {
    if (resizeFrame || destroyed || !active) return;
    resizeFrame = window.requestAnimationFrame(function () { resizeFrame = 0; resize(); });
  }

  function moveLayoutElement(element, parent, before) {
    if (!element || !parent || element.parentNode === parent) return;
    var focused = element.contains(document.activeElement) ? document.activeElement : null;
    parent.insertBefore(element, before || null);
    if (focused) focusElement(focused);
  }

  function focusViewportControl() {
    if (minimized) { focusElement(node("viewer-model-restore")); return; }
    [node("viewer-fullscreen"), node("viewer-expand"), node("viewer-view-menu") && node("viewer-view-menu").querySelector("summary")].some(function (element) {
      if (!element) return false;
      var rect = element.getBoundingClientRect();
      if (!rect.width || !rect.height || rect.left < 0 || rect.top < 0 || rect.right > window.innerWidth || rect.bottom > window.innerHeight) return false;
      var hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
      if (!hit || hit !== element && !element.contains(hit)) return false;
      focusElement(element); return document.activeElement === element;
    });
  }

  function rememberLayoutHomes() {
    if (layoutHomes.length) return;
    var tab = node("tab-viewer");
    [document.querySelector("body > header"), tab.querySelector(".viewer-files"),
      tab.querySelector(".viewer-control-panel"), tab.querySelector(".viewer-camera-actions"), node("viewer-info")].forEach(function (element) {
      if (element) layoutHomes.push({ element: element, parent: element.parentNode, next: element.nextSibling });
    });
  }

  function updateShortLayout(viewport, editor) {
    var workspace = node("viewer-workspace-menu"), content = node("viewer-workspace-menu-content");
    if (!workspace || !content) return;
    rememberLayoutHomes();
    // Enlarged text can consume the normal phone header/file rows before the
    // viewport itself is particularly short. Use only stable viewport/font
    // inputs here: testing the current stage height would alternate between
    // normal and workspace layouts after moving those rows into the drawer.
    var largeText = parseFloat(window.getComputedStyle(document.documentElement).fontSize) >= 24;
    var next = !!(viewport && active && model && !minimized && (viewport.height <= 320 ||
      viewport.width < 720 && viewport.height <= 560 && largeText));
    // Reparenting the open inspector can dismiss the IME and restore the old
    // height before the user can type. Keep the current tree during the edit.
    if (editor) next = shortHeight;
    var narrow = next && viewport.width < 720;
    var tab = node("tab-viewer"), changed = next !== shortHeight;
    var focused = document.activeElement;
    var plans = layoutHomes.map(function (home, index) {
      var parent = home.parent, before = home.next && home.next.parentNode === parent ? home.next : null;
      if (next) {
        if (index < 2 || index === 2 && (narrow || expanded)) { parent = content; before = null; }
      }
      if (editor && home.element.contains(editor)) parent = home.element.parentNode;
      return { home: home, parent: parent, before: before };
    });
    var relocating = plans.some(function (plan) { return plan.home.element.parentNode !== plan.parent; });
    // A moved page header crosses the expanded viewer's focus boundary. Restore
    // the previous isolation before moving it, then capture the new boundary.
    if (relocating && expanded) isolateViewer(false);
    if (changed && next) shortScroll = { x: window.scrollX, y: window.scrollY };
    shortHeight = next;
    tab.classList.toggle("viewer-short-height", next);
    document.body.classList.toggle("viewer-short-workspace", next);
    plans.forEach(function (plan) { moveLayoutElement(plan.home.element, plan.parent, plan.before); });
    if (relocating && expanded) isolateViewer(true);
    if (next && focused && content.contains(focused)) workspace.open = true;
    if (!next) {
      workspace.open = false;
      if (focused && (workspace.contains(focused) || expanded && !tab.contains(focused))) focusViewportControl();
      if (changed && shortScroll) {
        var scroll = shortScroll; shortScroll = null;
        window.requestAnimationFrame(function () { if (active && !destroyed && !shortHeight && !expanded) window.scrollTo(scroll.x, scroll.y); });
      }
    }
    refreshPopoverStack(workspace.open ? workspace : null);
  }

  function restoreViewerPicker() {
    if (pickerObserver) pickerObserver.disconnect();
    pickerObserver = null;
    var home = pickerHome; pickerHome = null;
    if (!home) return;
    if (expanded) isolateViewer(false);
    moveLayoutElement(home.element, home.parent, home.next && home.next.parentNode === home.parent ? home.next : null);
    if (expanded) isolateViewer(true);
    if (active && !destroyed) {
      var focus = home.focus, rect = focus && focus.isConnected ? focus.getBoundingClientRect() : null;
      var allowed = rect && rect.width && rect.height && rect.left >= 0 && rect.top >= 0 &&
        rect.right <= window.innerWidth && rect.bottom <= window.innerHeight && (!expanded || node("tab-viewer").contains(focus));
      var hit = allowed ? document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2) : null;
      allowed = allowed && hit && (hit === focus || focus.contains(hit));
      if (allowed) focusElement(focus);
      if (!allowed || document.activeElement !== focus) focusViewportControl();
    }
  }

  function containViewerPicker() {
    if (config && config.nativeFilePicker) return;
    var picker = node("picker");
    if (!picker || pickerHome) return;
    // Browser fullscreen only displays descendants of its owning element. The
    // same chooser must also remain inside the viewer's focus boundary.
    pickerHome = { element: picker, parent: picker.parentNode, next: picker.nextSibling, focus: document.activeElement };
    if (expanded) {
      isolateViewer(false);
      moveLayoutElement(picker, node("tab-viewer"), null);
      isolateViewer(true);
    }
    pickerObserver = new window.MutationObserver(function () {
      if (picker.classList.contains("hidden")) restoreViewerPicker();
    });
    pickerObserver.observe(picker, { attributes: true, attributeFilter: ["class"] });
  }

  function updateCompactControls(viewport) {
    var menu = node("viewer-view-menu"), content = node("viewer-view-menu-content");
    if (!menu || !content) return;
    // A declared costume choice stays reachable inside the same viewport menu
    // even in expanded/fullscreen mode, without adding another HUD row.
    var compact = shortHeight || (viewport.width < 760 && viewport.height <= 560) ||
      paths.some(function (path) { return !!variantOptions[path]; });
    var tab = node("tab-viewer"), top = node("viewer-stage-tools-top");
    var primary = top.querySelector(".viewer-primary-tools");
    var hasVariants = paths.some(function (path) { return !!variantOptions[path]; });
    tab.classList.add("viewer-vertical-controls");
    tab.classList.toggle("viewer-has-variants", hasVariants);
    var focusedPrimary = primary && primary.contains(document.activeElement) ? document.activeElement : null;
    var focusedSummary = !compact && menu.contains(document.activeElement) && !focusedPrimary;
    var changed = compact !== compactControls;
    if (changed) {
      menu.open = hasVariants && menu.open;
      compactControls = compact;
    }
    tab.classList.toggle("viewer-compact-controls", compact);
    // Keep pose/quality on the canvas, including short and native fullscreen
    // windows. The remaining View popover contains costume choices only.
    moveLayoutElement(primary, top, top.querySelector(".viewer-screen-actions"));
    if (!hasVariants) menu.open = false;
    if (changed && focusedPrimary) focusElement(focusedPrimary);
    else if (changed && focusedSummary) focusElement(node("viewer-expand"));
    var list = node("viewer-model-files"), options = node("viewer-file-options");
    var hideList = compact && tab.classList.contains("viewer-has-model");
    if (hideList && list && list.contains(document.activeElement)) options.open = true;
    if (list && hideList !== list.classList.contains("viewer-model-files-embedded")) {
      if (hideList) { list.dataset.wideOpen = list.open ? "1" : "0"; list.open = true; }
      else list.open = list.dataset.wideOpen === "1" || list.contains(document.activeElement);
      list.classList.toggle("viewer-model-files-embedded", hideList);
    }
    moveLayoutElement(list, hideList ? options.querySelector(".viewer-file-options-panel") : options.parentNode,
      hideList ? node("viewer-file-help") : options);
    positionModelFilePopup();
    refreshPopoverStack(menu.open ? menu : null);
  }

  function measureSafeInsets() {
    // Vertical corner controls leave the centre open all the way to the top
    // and bottom. Framing tests their individual rectangles instead of
    // reserving an entire horizontal strip for a mostly empty HUD container.
    return { top: 8, right: 8, bottom: 8, left: 8 };
  }

  function renderFiles() {
    var list = node("viewer-file-list");
    list.textContent = "";
    requestModelLabels(paths);
    var labels = displayLabels(paths);
    paths.forEach(function (path, index) {
      var item = document.createElement("li");
      var name = document.createElement("span");
      name.className = "viewer-file-label";
      var title = document.createElement("span");
      title.className = "viewer-file-title";
      title.textContent = labels[index];
      name.appendChild(title);
      // The game's names first; the file and costume number stay visible
      // below them for anyone who needs the code.
      if (labels[index] !== basename(path)) {
        var code = document.createElement("small");
        code.className = "viewer-file-code";
        code.textContent = labelDetail(path);
        name.appendChild(code);
      }
      name.title = labels[index] === basename(path) ? path : labels[index] + "\n" + labelDetail(path) + "\n" + path;
      var remove = document.createElement("button");
      remove.type = "button";
      remove.className = "viewer-remove";
      remove.textContent = "×";
      remove.setAttribute("aria-label", t("Remove") + " " + labels[index]);
      remove.disabled = loading;
      remove.addEventListener("click", function () {
        var restoreFocus = document.activeElement === remove;
        paths.splice(index, 1);
        delete variantChoices[path]; delete variantOptions[path];
        renderFiles();
        filesChanged();
        if (restoreFocus) {
          var buttons = list.querySelectorAll(".viewer-remove");
          var next = buttons[Math.min(index, buttons.length - 1)] || node("viewer-add");
          focusElement(next);
        }
      });
      item.appendChild(name);
      item.appendChild(remove);
      list.appendChild(item);
    });
    var chooser = node("viewer-model-files"), count = node("viewer-model-file-count"), badge = node("viewer-model-options-count");
    chooser.hidden = !paths.length;
    // The chip is narrow: the member's number and name on a small first
    // line, so the costume (what tells two of them apart) keeps the second.
    var chipName = node("viewer-model-file-name"), chip = paths.length ? memberLine(paths[0], labels[0]) : null;
    chipName.textContent = ""; chipName.classList.toggle("viewer-chip-split", !!chip);
    if (chip) {
      var who = document.createElement("small"), what = document.createElement("span");
      who.className = "viewer-chip-member"; who.textContent = chip[0];
      what.className = "viewer-chip-costume"; what.textContent = chip[1];
      chipName.appendChild(who); chipName.appendChild(what);
    } else chipName.textContent = paths.length ? labels[0] : t("Model files");
    chooser.querySelector("summary").title = t("Model files") + " (" + paths.length + ")" + (paths.length ? "\n" + labels[0] + (labels[0] !== basename(paths[0]) ? "\n" + labelDetail(paths[0]) : "") : "");
    count.textContent = String(paths.length); count.hidden = paths.length < 2;
    badge.textContent = String(paths.length); badge.hidden = paths.length < 2;
    var workspaceBadge = node("viewer-workspace-model-count");
    workspaceBadge.textContent = String(paths.length); workspaceBadge.hidden = paths.length < 2;
    node("viewer-workspace-menu").querySelector("summary").setAttribute("aria-label", t("Files and app controls") + " · " + t("Model files") + " " + paths.length);
    node("viewer-file-options").querySelector("summary").setAttribute("aria-label", t("Model options") + " · " + t("Model files") + " " + paths.length);
    node("viewer-add").textContent = t(paths.length ? "Add file" : "Choose costume file");
    node("viewer-add").disabled = loading || paths.length >= MAX_FILES;
    node("viewer-add-motion").disabled = loading || motionLibraryPaths.length >= MAX_MOTION_FILES;
    node("viewer-load").disabled = loading || !paths.length;
    refreshMotionLibrary();
    renderVariantOptions();
    scheduleResize();
  }

  function positionModelFilePopup() {
    var chooser = node("viewer-model-files");
    if (!chooser || !chooser.open || chooser.classList.contains("viewer-model-files-embedded")) return;
    var popup = chooser.querySelector(".viewer-model-file-popup"), viewport = viewportRect();
    popup.style.left = "0px";
    var rect = popup.getBoundingClientRect(), left = 0;
    if (rect.right > viewport.left + viewport.width - 8) left -= rect.right - (viewport.left + viewport.width - 8);
    if (rect.left + left < viewport.left + 8) left += viewport.left + 8 - (rect.left + left);
    popup.style.left = left + "px";
  }

  function filesChanged() {
    if (!paths.length) setStatus("Choose a costume file to begin.");
    else if (model && JSON.stringify(paths) !== JSON.stringify(loadedPaths)) {
      setStatus("Files changed. Press Open model to refresh the preview.");
    } else if (model && node("viewer-auto-face").checked !== loadedAutoFace) {
      setStatus("Face option changed. Press Open model to refresh the preview.");
    } else if (model && !variantsLoaded()) {
      setStatus("Face style changed. Press Open model to refresh the preview.");
    } else if (!model) setStatus("Press Open model to see the costume.");
    else if (!loading) setStatus("Model ready.");
    showFaceStatus();
    if (persistenceController) persistenceController.refresh();
    if (meshToolsController) meshToolsController.refresh();
    if (textureToolsController) textureToolsController.refresh();
    if (transplantController) transplantController.refresh();
    if (accessoryController) accessoryController.refresh();
    refreshSwingSubdivision();
    if (interactionController) interactionController.refresh();
  }

  function setLoading(value) {
    loading = value;
    node("viewer-busy").hidden = !value;
    node("viewer-cancel").hidden = !value;
    node("viewer-load").hidden = value;
    node("viewer-auto-face").disabled = value;
    node("viewer-high-quality").disabled = value || lost;
    if (rigController) rigController.setInteractive(!value && !lost && !workbenchBusy() && !(persistenceController && persistenceController.getState().busy));
    if (accessoryController) accessoryController.refresh();
    renderFiles();
    showFaceStatus();
    if (persistenceController) persistenceController.refresh();
    if (meshToolsController) meshToolsController.refresh();
    if (textureToolsController) textureToolsController.refresh();
    if (transplantController) transplantController.refresh();
    if (outlineController) outlineController.refresh();
    refreshMinimizeButton();
    refreshMotionLibrary();
    refreshSwingSubdivision();
    if (interactionController) interactionController.refresh();
  }

  function cancelLoading() {
    generation += 1;
    motionLibraryPaths = loadedMotionPaths.slice();
    if (controller) controller.abort();
    controller = null;
    if (discardPendingPreview) discardPendingPreview();
    setLoading(false);
    setStatus("Loading cancelled.");
  }

  function requestRender() {
    if (frame || !active || minimized || document.hidden || !renderer || lost || destroyed) return;
    frame = window.requestAnimationFrame(draw);
  }

  function draw(time) {
    frame = 0;
    if (!active || minimized || document.hidden || !renderer || lost || destroyed) return;
    var delta = lastFrameTime ? Math.min(.1, Math.max(0, (time - lastFrameTime) / 1000)) : 0;
    lastFrameTime = time;
    var moving = rigController ? rigController.update(delta) : false;
    syncPartVisibility();
    if (meshToolsController && meshToolsController.beforeRender) meshToolsController.beforeRender();
    if (textureToolsController && textureToolsController.beforeRender) textureToolsController.beforeRender();
    if (outlineController && outlineController.beforeRender) outlineController.beforeRender();
    if (materialController && materialController.update) moving = materialController.update(delta) || moving;
    var changed = controls.update();
    if (rigController && rigController.refreshGaze) rigController.refreshGaze();
    // Keep evaluating the pose, material clock, timeline and editable state
    // while scrolling through the controls. Only the invisible GPU submission
    // is omitted; returning to the viewport must show the current pose.
    if (stageVisible || fullscreenWanted || fullscreenMode !== "none" || fullscreenPending) {
      renderScene();
      renderedFrames += 1;
    }
    if (changed || moving) requestRender();
    else lastFrameTime = 0;
  }

  function pauseRender() {
    if (frame) window.cancelAnimationFrame(frame);
    frame = 0;
    lastFrameTime = 0;
  }

  function refreshQualityStatus() {
    var status = node("viewer-quality-status");
    var quality = qualityController ? qualityController.getState() : null;
    var limited = !!(quality && quality.enabled && quality.ready && quality.effectiveSamples < 2);
    if (status.hidden !== !limited) status.hidden = !limited;
    var text = limited ? t("Device-resolution rendering is enabled; edge smoothing is unavailable on this device.") : "";
    if (status.textContent !== text) status.textContent = text;
    if (qualityFailure !== limited) { qualityFailure = limited; refreshInfoVisibility(); }
  }

  // Improve distant depth precision without changing the view. At the supported
  // minimum orbit distance (0.12 * radius), /120 preserves the original near floor.
  function updateCameraClipNear() {
    if (!camera || !controls || !model) return;
    var radius = cameraClipRadius;
    var distance = camera.position.distanceTo(controls.target);
    if (window.ViewerNearClip) {
      window.ViewerNearClip.apply(camera, { radius: radius, orbitDistance: distance,
        enabled: nearClipPreference.enabled, distance: nearClipPreference.distance });
      return;
    }
    var floor = Math.max(0.001, radius / 1000);
    var near = isFinite(distance) && distance > 0
      ? Math.max(floor, Math.min(radius / 100, distance / 120)) : floor;
    if (Math.abs(camera.near - near) > Math.max(1e-9, Math.abs(camera.near) * 1e-6)) {
      camera.near = near;
      camera.updateProjectionMatrix();
    }
  }

  function renderScene() {
    updateCameraClipNear();
    if (materialController && materialController.syncGeometry) materialController.syncGeometry();
    modelRenderInfo = qualityController.render(scene, camera);
    refreshQualityStatus();
  }

  function refreshNearClipControls(save) {
    var toggle = node("viewer-near-clip"), distance = node("viewer-near-clip-distance");
    toggle.checked = nearClipPreference.enabled; distance.value = String(nearClipPreference.distance);
    distance.disabled = !nearClipPreference.enabled;
    if (save) { try { window.localStorage.setItem(NEAR_CLIP_KEY, JSON.stringify(nearClipPreference)); } catch (_) {} }
    updateCameraClipNear(); requestRender();
  }

  function panelGap() { return 12; }

  function panelWidthLimits() {
    var inspect = node("tab-viewer").querySelector(".viewer-inspect-layout");
    return { min: 240, max: Math.min(16384, Math.floor(inspect.clientWidth - 320 - panelGap())) };
  }

  function clampPanelWidth(value) {
    var limits = panelWidthLimits();
    return Math.max(limits.min, Math.min(limits.max, Math.round(value)));
  }

  function storePanelWidth() {
    try {
      if (panelWidthPreference === null) window.localStorage.removeItem(PANEL_WIDTH_KEY);
      else window.localStorage.setItem(PANEL_WIDTH_KEY, String(panelWidthPreference));
    } catch (_) { /* The panel remains usable when preferences cannot be saved. */ }
    var platform = window.ElichikaPlatform;
    if (platform && platform.supports("setViewerPanelWidth")) {
      platform.request("setViewerPanelWidth", { width: panelWidthPreference === null ? 0 : panelWidthPreference }).catch(function () {});
    }
  }

  function filesWidthLimits() {
    var workspace = node("tab-viewer").querySelector(".viewer-workspace");
    return { min: 160, max: Math.min(360, Math.floor(workspace.clientWidth - 584)) };
  }

  function clampFilesWidth(value) {
    var limits = filesWidthLimits();
    return Math.max(limits.min, Math.min(limits.max, Math.round(value)));
  }

  function storeFilesWidth() {
    try {
      if (filesWidthPreference === null) window.localStorage.removeItem(FILES_WIDTH_KEY);
      else window.localStorage.setItem(FILES_WIDTH_KEY, String(filesWidthPreference));
    } catch (_) {}
    var platform = window.ElichikaPlatform;
    if (platform && platform.supports("setViewerFilesWidth")) {
      platform.request("setViewerFilesWidth", { width: filesWidthPreference === null ? 0 : filesWidthPreference }).catch(function () {});
    }
  }

  function finishPanelDrag(cancelled) {
    if (!panelDrag) return;
    var previous = panelDrag; panelDrag = null;
    if (cancelled) {
      if (previous.files) filesWidthPreference = previous.preference;
      else panelWidthPreference = previous.preference;
    } else if (previous.files) storeFilesWidth(); else storePanelWidth();
    var handle = node(previous.files ? "viewer-files-resizer" : "viewer-panel-resizer");
    handle.classList.remove("viewer-panel-dragging");
    try { if (handle.hasPointerCapture(previous.id)) handle.releasePointerCapture(previous.id); } catch (_) {}
    scheduleResize();
  }

  function resetPanelWidth() {
    finishPanelDrag(true);
    panelWidthPreference = null; filesWidthPreference = null;
    storePanelWidth(); storeFilesWidth(); scheduleResize();
  }

  function updateFilesWidth() {
    var tab = node("tab-viewer"), workspace = tab.querySelector(".viewer-workspace");
    var files = node("viewer-files-panel"), handle = node("viewer-files-resizer"), limits = filesWidthLimits();
    var enabled = active && window.innerWidth >= 1080 && window.innerHeight >= 480 &&
      limits.max >= limits.min && !shortHeight && !expanded && !fullscreenWanted && !fullscreenPending && fullscreenMode === "none" && files.parentNode === workspace;
    if (!enabled && panelDrag && panelDrag.files) finishPanelDrag(true);
    tab.classList.toggle("viewer-files-resizable", enabled); handle.hidden = !enabled;
    if (!enabled) return;
    var width = clampFilesWidth(filesWidthPreference === null ? 196 : filesWidthPreference), cssWidth = width + "px";
    if (tab.style.getPropertyValue("--viewer-files-width") !== cssWidth) tab.style.setProperty("--viewer-files-width", cssWidth);
    var boundary = Math.round(files.getBoundingClientRect().right - workspace.getBoundingClientRect().left + 6) + "px";
    if (tab.style.getPropertyValue("--viewer-files-boundary") !== boundary) tab.style.setProperty("--viewer-files-boundary", boundary);
    handle.setAttribute("aria-valuemin", String(limits.min)); handle.setAttribute("aria-valuemax", String(limits.max));
    handle.setAttribute("aria-valuenow", String(width)); handle.setAttribute("aria-valuetext", width + " px");
  }

  function updatePanelWidth(viewport, desiredHeight) {
    var tab = node("tab-viewer"), inspect = tab.querySelector(".viewer-inspect-layout");
    var panel = node("viewer-control-panel"), handle = node("viewer-panel-resizer");
    var limits = panelWidthLimits();
    var enabled = active && window.innerWidth >= 720 && limits.max >= limits.min && !shortHeight && !expanded && !minimized &&
      !fullscreenWanted && !fullscreenPending && fullscreenMode === "none" && panel.parentNode === inspect;
    if (!enabled && panelDrag && !panelDrag.files) finishPanelDrag(true);
    tab.classList.toggle("viewer-panel-resizable", enabled);
    handle.hidden = !enabled; node("viewer-panel-width-tools").hidden = !enabled && !tab.classList.contains("viewer-files-resizable");
    if (!enabled) return;
    var defaultWidth = window.innerWidth >= 960 ? 320 : 280;
    if (viewport.width >= 1200) {
      defaultWidth = inspect.clientWidth - panelGap() - Math.max(360, Math.min(inspect.clientWidth - 320 - panelGap(), desiredHeight * 1.25));
    }
    if (tab.classList.contains("viewer-files-resizable")) defaultWidth = 304;
    var width = clampPanelWidth(panelWidthPreference === null ? defaultWidth : panelWidthPreference);
    var cssWidth = width + "px";
    if (tab.style.getPropertyValue("--viewer-panel-width") !== cssWidth) tab.style.setProperty("--viewer-panel-width", cssWidth);
    var boundary = Math.round(panel.getBoundingClientRect().left - inspect.getBoundingClientRect().left - panelGap() / 2) + "px";
    if (tab.style.getPropertyValue("--viewer-panel-boundary") !== boundary) tab.style.setProperty("--viewer-panel-boundary", boundary);
    handle.setAttribute("aria-valuemin", String(limits.min)); handle.setAttribute("aria-valuemax", String(limits.max));
    handle.setAttribute("aria-valuenow", String(width)); handle.setAttribute("aria-valuetext", width + " px");
  }

  function bindPanelResize() {
    try {
      var stored = window.localStorage.getItem(PANEL_WIDTH_KEY);
      if (typeof stored === "string" && /^\d{3,5}$/.test(stored) && Number(stored) >= 240 && Number(stored) <= 16384) panelWidthPreference = Number(stored);
      var storedFiles = window.localStorage.getItem(FILES_WIDTH_KEY);
      if (typeof storedFiles === "string" && /^\d{3}$/.test(storedFiles) && Number(storedFiles) >= 160 && Number(storedFiles) <= 360) filesWidthPreference = Number(storedFiles);
    } catch (_) {}
    var platform = window.ElichikaPlatform;
    if (platform && platform.supports("setViewerPanelWidth")) {
      var nativeWidth = platform.info().viewerPanelWidth;
      panelWidthPreference = Number.isInteger(nativeWidth) && nativeWidth >= 240 && nativeWidth <= 16384 ? nativeWidth : null;
    }
    if (platform && platform.supports("setViewerFilesWidth")) {
      var nativeFilesWidth = platform.info().viewerFilesWidth;
      filesWidthPreference = nativeFilesWidth >= 160 && nativeFilesWidth <= 360 ? nativeFilesWidth : null;
    }
    bindWidthHandle(false); bindWidthHandle(true);
    listenLayout(node("viewer-panel-width-reset"), "click", resetPanelWidth);
  }

  function bindWidthHandle(files) {
    var handle = node(files ? "viewer-files-resizer" : "viewer-panel-resizer");
    listenLayout(handle, "pointerdown", function (event) {
      if (handle.hidden || panelDrag || event.isPrimary === false || event.button !== 0) return;
      event.preventDefault(); handle.focus();
      panelDrag = { files: files, id: event.pointerId, x: event.clientX, width: node(files ? "viewer-files-panel" : "viewer-control-panel").getBoundingClientRect().width, preference: files ? filesWidthPreference : panelWidthPreference };
      handle.classList.add("viewer-panel-dragging");
      try { handle.setPointerCapture(event.pointerId); } catch (_) { finishPanelDrag(true); }
    });
    listenLayout(handle, "pointermove", function (event) {
      if (!panelDrag || event.pointerId !== panelDrag.id) return;
      if (files) filesWidthPreference = clampFilesWidth(panelDrag.width + event.clientX - panelDrag.x);
      else panelWidthPreference = clampPanelWidth(panelDrag.width + panelDrag.x - event.clientX);
      scheduleResize();
    });
    listenLayout(handle, "pointerup", function (event) { if (panelDrag && event.pointerId === panelDrag.id) finishPanelDrag(false); });
    ["pointercancel", "lostpointercapture"].forEach(function (name) {
      listenLayout(handle, name, function (event) { if (panelDrag && event.pointerId === panelDrag.id) finishPanelDrag(true); });
    });
    listenLayout(handle, "keydown", function (event) {
      if (handle.hidden || ["ArrowLeft", "ArrowRight", "Home", "Escape"].indexOf(event.key) < 0) return;
      event.preventDefault();
      if (event.key === "Escape") { finishPanelDrag(true); return; }
      if (event.key === "Home") { resetPanelWidth(); return; }
      finishPanelDrag(true);
      var width = node(files ? "viewer-files-panel" : "viewer-control-panel").getBoundingClientRect().width;
      var delta = (event.key === "ArrowLeft" ? 1 : -1) * (files ? -1 : 1) * (event.shiftKey ? 64 : 16);
      if (files) { filesWidthPreference = clampFilesWidth(width + delta); storeFilesWidth(); }
      else { panelWidthPreference = clampPanelWidth(width + delta); storePanelWidth(); }
      // Each step starts from the laid-out width, so apply it now. Left to the
      // next frame, every further press before that frame repeated this one.
      if (resizeFrame) { window.cancelAnimationFrame(resizeFrame); resizeFrame = 0; }
      resize();
    });
    listenLayout(handle, "dblclick", resetPanelWidth);
  }

  function resize() {
    if (!active || destroyed) return;
    var viewport = viewportRect();
    var editor = androidEditor();
    var root = document.documentElement;
    if (root.classList.contains("elichika-android")) {
      // WebView can pan its compositor viewport with no document scroll range.
      root.style.setProperty("--viewer-visual-top", viewport.top + "px");
      root.style.setProperty("--viewer-visual-height", viewport.height + "px");
    }
    updateShortLayout(viewport, editor);
    updateCompactControls(viewport);
    updateFilesWidth();
    var header = document.querySelector("body > header");
    var headerStyle = header ? window.getComputedStyle(header) : null;
    var pinnedHeader = headerStyle && headerStyle.display !== "none" &&
      (headerStyle.position === "sticky" || headerStyle.position === "fixed");
    var headerBottom = pinnedHeader ? Math.max(viewport.top, header.getBoundingClientRect().bottom) : viewport.top;
    document.documentElement.style.setProperty("--viewer-sticky-top", headerBottom + "px");
    var safeInsets = measureSafeInsets();
    updateMinimizedLayout(viewport, headerBottom, safeInsets);
    if (minimized) {
      node("tab-viewer").style.setProperty("--viewer-viewport-height", Math.round(viewport.height) + "px");
      updatePanelWidth(viewport, layoutState.stage && layoutState.stage.height || 1);
      revealAndroidEditor(editor, viewport);
      // Keep the last positive stage/buffer dimensions and camera aspect.
      // The editor can resize independently while the retained canvas is hidden.
      layoutState = { viewport: viewport, stage: layoutState.stage, safeInsets: safeInsets };
      return;
    }
    var stage = node("viewer-stage");
    var sideBySide = window.innerWidth >= 720;
    // In the stacked page, scrolling into the editor must not grow the model
    // behind it. Its document origin stays stable while its screen top moves.
    var stageOrigin = stage.getBoundingClientRect().top;
    if (!sideBySide && !expanded && !shortHeight) stageOrigin += window.scrollY || 0;
    var stageTop = Math.max(viewport.top, headerBottom, stageOrigin);
    var available = Math.max(1, viewport.top + viewport.height - stageTop - 10);
    var desired = expanded || shortHeight ? viewport.height : Math.min(available, sideBySide ? viewport.height : viewport.height * .76);
    node("tab-viewer").style.setProperty("--viewer-stage-height", Math.round(desired) + "px");
    node("tab-viewer").style.setProperty("--viewer-viewport-height", Math.round(viewport.height) + "px");
    if (!expanded && !shortHeight && viewport.width >= 1200) {
      var inspect = node("tab-viewer").querySelector(".viewer-inspect-layout");
      // Give a standing model a useful portrait-shaped area, and use the freed
      // width for independent editing cards rather than another empty margin.
      var previewWidth = Math.max(360, Math.min(inspect.clientWidth - 332, desired * 1.25));
      node("tab-viewer").style.setProperty("--viewer-model-width", Math.round(previewWidth) + "px");
    } else node("tab-viewer").style.removeProperty("--viewer-model-width");
    updatePanelWidth(viewport, desired);
    revealAndroidEditor(editor, viewport);
    var width = stage.clientWidth;
    var height = stage.clientHeight;
    if (!width || !height) return;
    var box = stage.getBoundingClientRect();
    // Keep the top viewport controls inside the visible model area when the
    // stacked page scrolls beneath pinned navigation. Scroll margins alone do
    // not clear an already-visible control in older embedded Chromium builds.
    var topHud = node("viewer-stage-tools-top");
    var hudInset = parseFloat(window.getComputedStyle(topHud).top) || 0;
    var hudHeight = Math.max.apply(null, [topHud.offsetHeight].concat(
      Array.prototype.map.call(topHud.children, function (child) { return child.offsetHeight; })));
    var bottomHud = node("viewer-stage-tools-bottom");
    var bottomHudHeight = Math.max.apply(null, [bottomHud.offsetHeight].concat(
      Array.prototype.map.call(bottomHud.children, function (child) { return child.offsetHeight; })));
    var hudOffset = !expanded && !shortHeight && fullscreenMode === "none" && pinnedHeader ?
      Math.max(0, headerBottom + safeInsets.top - box.top - stage.clientTop - hudInset) : 0;
    hudOffset = Math.min(Math.max(0, height - hudInset - hudHeight - bottomHudHeight -
      safeInsets.top - safeInsets.bottom), Math.ceil(hudOffset));
    var hudTransform = hudOffset ? "translateY(" + hudOffset + "px)" : "";
    // This offset follows a scroll one frame late. While a press that began on
    // one of these controls is down, keep them where it started, or the release
    // lands on whatever moved under the pointer and the click is lost.
    if (hudPress === null && topHud.style.transform !== hudTransform) topHud.style.transform = hudTransform;
    if (!stageObserver) stageVisible = box.bottom > viewport.top && box.top < viewport.top + viewport.height &&
      box.right > viewport.left && box.left < viewport.left + viewport.width;
    // Popovers occupy the gap between corner columns, leaving every viewport
    // action reachable while a panel scrolls. These limits do not shrink the
    // model's fit; only explicit fitting tests the individual control boxes.
    function topOccupation(element) {
      var rect = element && element.getBoundingClientRect();
      return rect && rect.width && rect.height ? Math.max(0, rect.bottom - box.top) : 0;
    }
    function bottomOccupation(element) {
      var rect = element && element.getBoundingClientRect();
      return rect && rect.width && rect.height ? Math.max(0, box.bottom - rect.top) : 0;
    }
    var popupHeight = Math.max(0, height - Math.max(40, topOccupation(node("viewer-workspace-menu").querySelector("summary"))) - 12);
    node("tab-viewer").style.setProperty("--viewer-popup-height", Math.floor(popupHeight) + "px");
    var hudBox = node("viewer-stage-tools-top").getBoundingClientRect();
    var primaryBox = stage.querySelector(".viewer-primary-tools").getBoundingClientRect();
    var cameraBox = stage.querySelector(".viewer-camera-actions").getBoundingClientRect();
    var screenBox = stage.querySelector(".viewer-screen-actions").getBoundingClientRect();
    var popupLeft = primaryBox.right + 6;
    var popupRight = Math.min(cameraBox.left, screenBox.left) - 6;
    node("tab-viewer").style.setProperty("--viewer-popup-left", Math.max(0, Math.floor(popupLeft - hudBox.left)) + "px");
    node("tab-viewer").style.setProperty("--viewer-popup-width", Math.max(1, Math.floor(popupRight - popupLeft)) + "px");
    var infoHeight = Math.max(0, height - bottomOccupation(node("viewer-info").querySelector("summary")) -
      Math.max(40, topOccupation(node("viewer-view-menu").querySelector("summary"))) - 12);
    var variantHeight = Math.max(0, height - topOccupation(node("viewer-view-menu").querySelector("summary")) - 12);
    node("tab-viewer").style.setProperty("--viewer-info-popup-height", Math.floor(infoHeight) + "px");
    node("tab-viewer").style.setProperty("--viewer-variant-popup-height", Math.floor(variantHeight) + "px");
    node("tab-viewer").style.setProperty("--viewer-popup-padding", Math.max(0, Math.min(8, Math.floor((popupHeight - 46) / 2))) + "px");
    layoutState = { viewport: viewport, stage: { width: width, height: height, top: box.top, left: box.left }, safeInsets: safeInsets };
    if (renderer && qualityController) {
      qualityController.resize(width, height);
      // Layout changes preserve the user's orbit, zoom distance and pan. Only
      // the viewport aspect changes; fitting/recentring is an explicit action.
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
    }
    if (interactionController) interactionController.refreshLayout();
    requestRender();
  }

  function ensureRenderer() {
    if (renderer) {
      if (lost) setStatus("3D graphics were interrupted. Wait a moment, then open the model again.", true);
      return !lost;
    }
    if (!window.THREE || !window.THREE.OrbitControls || !window.THREE.GLTFLoader || !window.ViewerQuality) {
      setStatus("The 3D viewer files could not be loaded. Reopen the app and try again.", true);
      return false;
    }
    try {
      renderer = new window.THREE.WebGLRenderer({ antialias: true, alpha: false, powerPreference: "low-power" });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 1.75));
      renderer.outputEncoding = window.THREE.sRGBEncoding;
      renderer.toneMapping = window.THREE.NoToneMapping;
      qualityController = window.ViewerQuality.create(renderer);
      qualityController.setEnabled(node("viewer-high-quality").checked);
      renderer.domElement.setAttribute("aria-label", t("3D model"));
      renderer.domElement.id = "viewer-canvas";
      renderer.domElement.setAttribute("role", "img");
      node("viewer-stage").insertBefore(renderer.domElement, node("viewer-empty"));
      scene = new window.THREE.Scene();
      camera = new window.THREE.PerspectiveCamera(35, 1, 0.01, 1000);
      camera.position.set(0, 1, 3);
      controls = new window.THREE.OrbitControls(camera, renderer.domElement);
      controls.enableDamping = true;
      controls.dampingFactor = 0.12;
      controls.screenSpacePanning = true;
      controls.addEventListener("change", requestRender);
      ensureInteractionTools();
      if (interactionController) interactionController.refresh();
      scene.add(new window.THREE.HemisphereLight(0xffffff, 0x737b89, 0.85));
      var light = new window.THREE.DirectionalLight(0xffffff, 0.9);
      light.position.set(-2, 3, 4);
      scene.add(light);
      var fill = new window.THREE.DirectionalLight(0xffffff, 0.35);
      fill.position.set(3, 1, -3);
      scene.add(fill);
      renderer.domElement.addEventListener("webglcontextlost", function (event) {
        event.preventDefault();
        lost = true;
        pauseRender();
        qualityController.invalidateGPU();
        node("viewer-high-quality").disabled = true;
        // r128 replaces its GPU caches on restoration. Detach the old resource
        // disposal listeners while the context is lost, so a later model reload
        // cannot delete handles from the old context generation. Keep CPU data
        // and decoded source images for the restored renderer to upload again.
        if (materialController && materialController.invalidateGPU) materialController.invalidateGPU();
        if (meshToolsController && meshToolsController.beforeModelDispose) meshToolsController.beforeModelDispose();
        disposeObject(model, true);
        if (rigController) rigController.setInteractive(false);
        // Abort the client load as well. A late preparation response must not
        // replace this interruption message with a misleading ready state.
        if (loading) {
          generation += 1;
          if (controller) controller.abort();
          controller = null;
          if (discardPendingPreview) discardPendingPreview();
          setLoading(false);
        }
        if (interactionController) interactionController.refresh();
        setStatus("3D graphics were interrupted. Wait a moment, then open the model again.", true);
        renderVariantOptions();
        showFaceStatus();
      });
      renderer.domElement.addEventListener("webglcontextrestored", function () {
        lost = false;
        qualityController.restoreGPU();
        node("viewer-high-quality").disabled = loading;
        setStatus(model ? "Model ready." : "Choose a costume file to begin.");
        filesChanged();
        renderVariantOptions();
        if (rigController) rigController.setInteractive(!loading && !(persistenceController && persistenceController.getState().busy));
        resize();
      });
      setBackground();
      resize();
      return true;
    } catch (error) {
      if (renderer) {
        if (qualityController) qualityController.dispose();
        renderer.dispose();
        if (renderer.domElement.parentNode) renderer.domElement.parentNode.removeChild(renderer.domElement);
      }
      if (controls) controls.dispose();
      renderer = null;
      qualityController = null;
      setStatus("3D graphics are unavailable here. Update your system web view or use a current browser.", true);
      return false;
    }
  }

  function setBackground() {
    if (!scene) return;
    scene.background = new window.THREE.Color(node("viewer-background").value === "dark" ? 0x262c37 : 0xe7ebf1);
    requestRender();
  }

  function framingObstacles(stage) {
    var rect = stage.getBoundingClientRect(), result = [], railAdded = false;
    stage.querySelectorAll("[data-viewer-hud-control]").forEach(function (element) {
      var rail = element.closest("#viewer-interaction-tools");
      if (rail) { if (railAdded) return; railAdded = true; element = rail; }
      var box = element.getBoundingClientRect();
      if (!box.width || !box.height || window.getComputedStyle(element).visibility === "hidden") return;
      var left = Math.max(0, box.left - rect.left - 4), top = Math.max(0, box.top - rect.top - 4);
      var right = Math.min(stage.clientWidth, box.right - rect.left + 4), bottom = Math.min(stage.clientHeight, box.bottom - rect.top + 4);
      if (right > left && bottom > top) {
        var obstacle = { left: left, top: top, right: right, bottom: bottom }, reserved = element.closest("[data-viewer-framing-edge]");
        if (reserved && reserved.dataset.viewerFramingLocal !== "true") obstacle.edge = reserved.dataset.viewerFramingEdge;
        result.push(obstacle);
      }
    });
    return result;
  }

  function rectanglesOverlap(a, b) {
    return a.left <= b.right && a.right >= b.left && a.top <= b.bottom && a.bottom >= b.top;
  }

  function triangleOverlapsRectangle(ax, ay, bx, by, cx, cy, rect) {
    if (Math.max(ax, bx, cx) < rect.left || Math.min(ax, bx, cx) > rect.right ||
        Math.max(ay, by, cy) < rect.top || Math.min(ay, by, cy) > rect.bottom) return false;
    var centreX = (rect.left + rect.right) / 2, centreY = (rect.top + rect.bottom) / 2;
    var halfX = (rect.right - rect.left) / 2, halfY = (rect.bottom - rect.top) / 2;
    function separated(dx, dy) {
      var pa = ax * dx + ay * dy, pb = bx * dx + by * dy, pc = cx * dx + cy * dy;
      var centre = centreX * dx + centreY * dy, radius = halfX * Math.abs(dx) + halfY * Math.abs(dy);
      return Math.max(pa, pb, pc) < centre - radius || Math.min(pa, pb, pc) > centre + radius;
    }
    return !separated(ay - by, bx - ax) && !separated(by - cy, cx - bx) && !separated(cy - ay, ax - cx);
  }

  function fitModel(direction) {
    if (!model || !bounds || !camera) return;
    // A view preset must also clear the previous drag's damping and pan.
    var damping = controls.enableDamping;
    controls.enableDamping = false; controls.update(); controls.enableDamping = damping;
    var stage = node("viewer-stage"), previous = minimized && layoutState.stage;
    var width = Math.max(1, previous ? previous.width : stage.clientWidth), height = Math.max(1, previous ? previous.height : stage.clientHeight);
    var view = direction || camera.position.clone().sub(controls.target);
    if (!view.lengthSq()) view = new window.THREE.Vector3(0, 0, 1);
    view = view.clone().normalize();
    var right = new window.THREE.Vector3().crossVectors(camera.up, view).normalize();
    if (!right.lengthSq()) right.set(1, 0, 0);
    var up = new window.THREE.Vector3().crossVectors(view, right).normalize();
    var tanV = Math.tan(camera.fov * Math.PI / 360), tanH = tanV * width / height;
    var insets = measureSafeInsets(), obstacles = framingObstacles(stage);
    // A centered edge toolbar needs an asymmetric fit region. Keeping the
    // target at canvas center would shrink the whole model repeatedly merely
    // to lift its feet above that row, particularly in short windows.
    var fitTop = insets.top, fitBottom = insets.bottom, fitLeft = insets.left, fitRight = insets.right;
    obstacles.forEach(function (rect) {
      if (rect.edge === "left") { fitLeft = Math.max(fitLeft, rect.right + 4); return; }
      if (rect.edge === "right") { fitRight = Math.max(fitRight, width - rect.left + 4); return; }
      if (rect.left > width / 2 || rect.right < width / 2) return;
      if (rect.edge === "bottom") fitBottom = Math.max(fitBottom, height - rect.top + 4);
      else if (rect.edge === "top") fitTop = Math.max(fitTop, rect.bottom + 4);
    });
    var records = [], byMesh = Object.create(null), vertexCount = 0, triangleCount = 0, precise = true;
    model.traverseVisible(function (mesh) {
      if (!mesh.isMesh || isViewerHelper(mesh) || !mesh.geometry || !mesh.geometry.attributes.position) return;
      var geometry = mesh.geometry, count = geometry.attributes.position.count;
      vertexCount += count;
      var indexCount = geometry.index ? geometry.index.count : count, range = geometry.drawRange || { start: 0, count: Infinity };
      var start = Math.max(0, range.start), end = Math.min(indexCount, range.start + range.count);
      triangleCount += Math.max(0, Math.floor((end - start) / 3));
      if (vertexCount > MAX_FIT_VERTICES || mesh.drawMode && mesh.drawMode !== window.THREE.TrianglesDrawMode) precise = false;
      records.push({ mesh: mesh, count: count, index: geometry.index, start: start, end: end });
    });
    if (!vertexCount || triangleCount > MAX_FIT_TRIANGLE_VISITS) precise = false;
    if (precise && rigController && rigController.getBounds) records.forEach(function (record) {
      record.points = new Float64Array(record.count * 3);
      record.screen = new Float32Array(record.count * 2);
      byMesh[record.mesh.uuid] = record;
    });
    else precise = false;
    var invalid = false;
    var posed = rigController && rigController.getBounds ? rigController.getBounds(precise ? function (point, mesh, vertex) {
      var record = byMesh[mesh.uuid];
      if (!record) return;
      var at = vertex * 3;
      record.points[at] = point.dot(right); record.points[at + 1] = point.dot(up); record.points[at + 2] = point.dot(view);
      if (!isFinite(record.points[at]) || !isFinite(record.points[at + 1]) || !isFinite(record.points[at + 2])) invalid = true;
    } : null) : null;
    if (posed && !posed.isEmpty() && [posed.min.x, posed.min.y, posed.min.z, posed.max.x, posed.max.y, posed.max.z].every(isFinite)) bounds = posed;
    if (invalid) precise = false;
    var sphere = bounds.getBoundingSphere(new window.THREE.Sphere()), radius = Math.max(sphere.radius, 0.01);
    cameraClipRadius = radius;
    var centre = sphere.center, target = centre.clone(), centreR = centre.dot(right), centreU = centre.dot(up), centreV = centre.dot(view);
    var safeX = Math.max(1, width - fitLeft - fitRight) / width;
    var safeY = Math.max(1, height - fitTop - fitBottom) / height;
    var upperY = 1 - 2 * fitTop / height, lowerY = 1 - 2 * fitBottom / height;
    var leftX = 1 - 2 * fitLeft / width, rightX = 1 - 2 * fitRight / width;
    var distance = 0, visits = 0, passes = 0, summary = null;
    if (precise) records.forEach(function (record) {
      var points = record.points;
      for (var at = 0; at < points.length; at += 3) {
        // Each deformed vertex supplies its own depth. Combining the highest
        // head point with an unrelated mesh's deepest point leaves headroom.
        var depth = points[at + 2] - centreV, vertical = points[at + 1] - centreU, horizontal = points[at] - centreR;
        distance = Math.max(distance, (horizontal + rightX * depth * tanH) / (tanH * safeX),
          (-horizontal + leftX * depth * tanH) / (tanH * safeX),
          (vertical + upperY * depth * tanV) / (tanV * safeY),
          (-vertical + lowerY * depth * tanV) / (tanV * safeY));
      }
    });
    distance = Math.max(radius * .12, distance * 1.04);
    function projectSnapshot() {
      var result = { left: Infinity, top: Infinity, right: -Infinity, bottom: -Infinity, pointsOutside: 0 };
      var tr = target.dot(right), tu = target.dot(up), tv = target.dot(view);
      records.forEach(function (record) {
        var points = record.points, screen = record.screen;
        var box = { left: Infinity, top: Infinity, right: -Infinity, bottom: -Infinity };
        for (var i = 0; i < record.count; i += 1) {
          var at = i * 3, depth = distance - (points[at + 2] - tv);
          var x = width / 2 + (points[at] - tr) / (depth * tanH) * width / 2;
          var y = height / 2 - (points[at + 1] - tu) / (depth * tanV) * height / 2;
          screen[i * 2] = x; screen[i * 2 + 1] = y;
          box.left = Math.min(box.left, x); box.right = Math.max(box.right, x);
          box.top = Math.min(box.top, y); box.bottom = Math.max(box.bottom, y);
          if (depth <= 0 || x < 0 || x > width || y < 0 || y > height) result.pointsOutside += 1;
        }
        record.box = box;
        result.left = Math.min(result.left, box.left); result.right = Math.max(result.right, box.right);
        result.top = Math.min(result.top, box.top); result.bottom = Math.max(result.bottom, box.bottom);
      });
      return result;
    }
    function intersectsControls() {
      for (var meshIndex = 0; meshIndex < records.length; meshIndex += 1) {
        var record = records[meshIndex], candidates = obstacles.filter(function (rect) { return rectanglesOverlap(record.box, rect); });
        if (!candidates.length) continue;
        var screen = record.screen, index = record.index;
        for (var vertex = record.start; vertex + 2 < record.end; vertex += 3) {
          visits += 1;
          if (visits > MAX_FIT_TRIANGLE_VISITS) return null;
          var a = (index ? index.getX(vertex) : vertex) * 2;
          var b = (index ? index.getX(vertex + 1) : vertex + 1) * 2;
          var c = (index ? index.getX(vertex + 2) : vertex + 2) * 2;
          for (var rectangle = 0; rectangle < candidates.length; rectangle += 1) {
            if (triangleOverlapsRectangle(screen[a], screen[a + 1], screen[b], screen[b + 1], screen[c], screen[c + 1], candidates[rectangle])) return true;
          }
        }
      }
      return false;
    }
    var method = "posed-triangles", clear = false;
    if (precise) for (passes = 1; passes <= 8; passes += 1) {
      target.copy(centre).addScaledVector(up, (fitTop - fitBottom) / height * distance * tanV);
      target.addScaledVector(right, (fitRight - fitLeft) / width * distance * tanH);
      summary = projectSnapshot();
      var collision = intersectsControls();
      if (collision === false && !summary.pointsOutside) { clear = true; break; }
      if (collision === null) break;
      distance *= 1.12;
    }
    if (!clear) {
      // A bounded fallback needs only the existing posed box. Corner controls
      // reserve side space; the compact navigation row reserves bottom space.
      // Treating a centered row as both sides would leave only one pixel.
      method = precise ? "conservative-controls" : "conservative-large-geometry";
      var left = insets.left, rightInset = insets.right, topInset = insets.top, bottomInset = insets.bottom;
      obstacles.forEach(function (rect) {
        if (rect.edge === "bottom") bottomInset = Math.max(bottomInset, height - rect.top + 4);
        else if (rect.edge === "top") topInset = Math.max(topInset, rect.bottom + 4);
        else if (rect.edge === "left") left = Math.max(left, rect.right + 4);
        else if (rect.edge === "right") rightInset = Math.max(rightInset, width - rect.left + 4);
        else if ((rect.left + rect.right) / 2 < width / 2) left = Math.max(left, rect.right + 4);
        else rightInset = Math.max(rightInset, width - rect.left + 4);
      });
      var availableX = Math.max(1, width - left - rightInset) / width;
      var availableY = Math.max(1, height - topInset - bottomInset) / height;
      var halfWidth = 0, halfHeight = 0, halfDepth = 0;
      for (var corner = 0; corner < 8; corner += 1) {
        var point = new window.THREE.Vector3(corner & 1 ? bounds.max.x : bounds.min.x,
          corner & 2 ? bounds.max.y : bounds.min.y, corner & 4 ? bounds.max.z : bounds.min.z).sub(centre);
        halfWidth = Math.max(halfWidth, Math.abs(point.dot(right)));
        halfHeight = Math.max(halfHeight, Math.abs(point.dot(up)));
        halfDepth = Math.max(halfDepth, Math.abs(point.dot(view)));
      }
      distance = (Math.max(halfWidth / (tanH * availableX), halfHeight / (tanV * availableY)) + halfDepth) * 1.04;
      distance = Math.max(radius * .12, distance);
      target.copy(centre);
      target.addScaledVector(right, -(left - rightInset) / width * distance * tanH);
      target.addScaledVector(up, (topInset - bottomInset) / height * distance * tanV);
      if (precise) summary = projectSnapshot();
      else {
        summary = { left: Infinity, top: Infinity, right: -Infinity, bottom: -Infinity, pointsOutside: 0 };
        for (var boundCorner = 0; boundCorner < 8; boundCorner += 1) {
          var boundPoint = new window.THREE.Vector3(boundCorner & 1 ? bounds.max.x : bounds.min.x,
            boundCorner & 2 ? bounds.max.y : bounds.min.y, boundCorner & 4 ? bounds.max.z : bounds.min.z).sub(target);
          var depth = distance - boundPoint.dot(view);
          var screenX = width / 2 + boundPoint.dot(right) / (depth * tanH) * width / 2;
          var screenY = height / 2 - boundPoint.dot(up) / (depth * tanV) * height / 2;
          summary.left = Math.min(summary.left, screenX); summary.right = Math.max(summary.right, screenX);
          summary.top = Math.min(summary.top, screenY); summary.bottom = Math.max(summary.bottom, screenY);
          if (depth <= 0 || screenX < 0 || screenX > width || screenY < 0 || screenY > height) summary.pointsOutside += 1;
        }
      }
    }
    framingState = { method: method, vertices: vertexCount, triangles: triangleCount,
      passes: Math.min(passes, 8), triangleVisits: visits, obstacles: obstacles,
      snapshotVertices: precise ? vertexCount : 0, projectedBoundsKind: precise ? "posed-vertices" : "posed-box",
      projectedBounds: summary && { left: summary.left, top: summary.top, right: summary.right, bottom: summary.bottom },
      pointsOutside: summary ? summary.pointsOutside : null };
    camera.near = Math.max(0.001, radius / 1000);
    camera.far = Math.max(100, radius * 100, distance * 3);
    camera.up.set(0, 1, 0);
    camera.position.copy(target).addScaledVector(view, distance);
    camera.updateProjectionMatrix();
    controls.target.copy(target);
    controls.minDistance = radius * 0.12;
    controls.maxDistance = Math.max(radius * 30, distance * 2);
    controls.update();
    updateCameraClipNear();
    requestRender();
  }

  function setView(name) {
    if (!window.THREE) return;
    var directions = { front: [0, 0, 1], back: [0, 0, -1], left: [1, 0, 0], right: [-1, 0, 0] };
    fitModel(new window.THREE.Vector3().fromArray(directions[name] || directions.front));
  }

  function forEachMaterial(materials, callback) {
    (Array.isArray(materials) ? materials : [materials]).forEach(function (material) {
      if (material) callback(material);
    });
  }

  function isViewerHelper(object) {
    return object.userData && object.userData.viewerHelper === true;
  }

  function visibleSourceTriangles() {
    var triangles = 0;
    if (model) model.traverseVisible(function (child) {
      if (!child.isMesh || isViewerHelper(child) || !child.geometry) return;
      var geometry = child.geometry;
      var count = geometry.index ? geometry.index.count : geometry.attributes.position ? geometry.attributes.position.count : 0;
      triangles += count / 3;
    });
    return triangles;
  }

  function disposePreviewControllers(textureRebind) {
    partInputs = [];
    if (outlineController && outlineController.beforeModelDispose) outlineController.beforeModelDispose();
    if (meshToolsController && meshToolsController.beforeModelDispose) meshToolsController.beforeModelDispose();
    if (textureToolsController && textureToolsController.beforeModelDispose) textureToolsController.beforeModelDispose(textureRebind);
    if (rigController) rigController.dispose();
    if (materialController) materialController.dispose();
    rigController = null;
    if (accessoryController) accessoryController.refresh();
    materialController = null;
    lastFrameTime = 0;
  }

  function disposeObject(object, preserveImages) {
    if (!object) return;
    var geometries = new Set();
    var materials = new Set();
    var textures = new Set();
    object.traverse(function (child) {
      if (child.geometry) geometries.add(child.geometry);
      forEachMaterial(child.material, function (material) { materials.add(material); });
      forEachMaterial(child.userData.viewerOriginalMaterials, function (material) { materials.add(material); });
      forEachMaterial(child.userData.viewerSolidMaterials, function (material) { materials.add(material); });
      if (child.skeleton && child.skeleton.boneTexture) textures.add(child.skeleton.boneTexture);
    });
    materials.forEach(function (material) {
      Object.keys(material).forEach(function (key) {
        if (material[key] && material[key].isTexture) textures.add(material[key]);
      });
      material.dispose();
    });
    geometries.forEach(function (geometry) { geometry.dispose(); });
    textures.forEach(function (texture) {
      if (!preserveImages && texture.image && typeof texture.image.close === "function") texture.image.close();
      texture.dispose();
    });
  }

  function updateAppearance() {
    if (!model) return;
    var showTextures = node("viewer-textures").checked;
    var wireframe = node("viewer-wireframe").checked;
    if (materialController && materialController.setEnabled) {
      if (materialController.setRimlight) materialController.setRimlight(rimlightPreference);
      if (materialController.setMatcap) materialController.setMatcap(matcapPreference);
      materialController.setEnabled(showTextures && !wireframe && node("viewer-shader").value === "sifas");
    }
    model.traverse(function (child) {
      if (!child.isMesh || isViewerHelper(child)) return;
      if (!materialController && !child.userData.viewerOriginalMaterials) child.userData.viewerOriginalMaterials = child.material;
      if (!showTextures && !child.userData.viewerSolidMaterials) {
        var original = materialController && materialController.getMaterial ? materialController.getMaterial(child) : child.userData.viewerOriginalMaterials;
        var create = function () {
          return new window.THREE.MeshStandardMaterial({ color: 0xadb8c8, roughness: 0.85, metalness: 0,
            side: window.THREE.DoubleSide, skinning: !!child.isSkinnedMesh,
            morphTargets: !!child.morphTargetInfluences,
            morphNormals: !!(child.geometry.morphAttributes && child.geometry.morphAttributes.normal) });
        };
        child.userData.viewerSolidMaterials = Array.isArray(original) ? original.map(create) : create();
      }
      child.material = showTextures ? (materialController && materialController.getMaterial ? materialController.getMaterial(child) : child.userData.viewerOriginalMaterials) : child.userData.viewerSolidMaterials;
      forEachMaterial(child.material, function (material) { material.wireframe = wireframe; });
    });
    requestRender();
    refreshMaterialStatus();
  }

  function refreshMaterialStatus() {
    var state = materialController && materialController.getState ? materialController.getState() : null;
    node("viewer-material-status").textContent = !state ? "" : t(!state.recognizedMaterials ?
      "SIFAS material data is unavailable. Basic textures are shown." : node("viewer-shader").value === "basic" ?
      "Basic textures are shown." : "Uses the file's SIFAS material settings. In-game appearance may differ.");
    var failures = state && state.enabled && state.recognizedMaterials ? (state.limitations || []).filter(function (message) {
      return message === "A shader texture could not be loaded." || message === "Auxiliary shader texture loading is unavailable.";
    }) : [];
    materialFailure = failures.length > 0;
    var warning = node("viewer-material-warning");
    if (warning) { warning.hidden = !materialFailure; warning.textContent = failures.map(t).join("\n"); }
    if (outlineController) outlineController.refresh();
    refreshInfoVisibility();
  }

  function buildParts() {
    var list = node("viewer-parts");
    list.textContent = "";
    partInputs = [];
    var count = 0;
    model.traverse(function (child) {
      if (!child.isMesh || isViewerHelper(child)) return;
      count += 1;
      var label = document.createElement("label");
      var input = document.createElement("input");
      input.type = "checkbox";
      if (!rigController && (child.userData.hidden_default === true || child.userData.hideInPreview === true)) child.visible = false;
      input.checked = child.visible;
      var initial = rigController && rigController.getPartVisibility ? rigController.getPartVisibility(child) : null;
      var status = document.createElement("small"); status.className = "viewer-part-state";
      status.id = "viewer-part-state-" + count;
      input.setAttribute("aria-describedby", status.id);
      var entry = { object: child, input: input, status: status,
        fileVisible: initial && typeof initial.fileVisible === "boolean" ? initial.fileVisible :
          initial && typeof initial.selected === "boolean" ? initial.selected : undefined,
        userChanged: false, userVisible: undefined };
      partInputs.push(entry);
      input.addEventListener("change", function () {
        entry.userChanged = true; entry.userVisible = input.checked;
        if (rigController && rigController.setPartVisible) rigController.setPartVisible(child, input.checked);
        else child.visible = input.checked;
        syncPartVisibility();
        requestRender();
      });
      var title = document.createElement("span");
      title.textContent = child.name || t("Part") + " " + count;
      label.appendChild(input);
      label.appendChild(title);
      label.appendChild(status);
      list.appendChild(label);
    });
    syncPartVisibility();
  }

  function syncPartVisibility() {
    // Synchronize the effective result, including STEP animation changes, without
    // sending another rig change or requesting a new animation frame.
    partInputs.forEach(function (entry) {
      var state = rigController && rigController.getPartVisibility ? rigController.getPartVisibility(entry.object) : null;
      var visible = state && typeof state.visible === "boolean" ? state.visible : !!entry.object.visible;
      if (entry.input.checked !== visible) entry.input.checked = visible;
      var current = String(visible);
      if (entry.input.dataset.viewerEffectiveVisible !== current) entry.input.dataset.viewerEffectiveVisible = current;
      var messages = [];
      if (typeof entry.fileVisible === "boolean") messages.push(t("File visibility") + ": " + t(entry.fileVisible ? "Visible" : "Hidden"));
      messages.push(t("Current visibility") + ": " + t(visible ? "Visible" : "Hidden"));
      var changed = state ? state.userChanged : entry.userChanged;
      var choice = state ? state.userVisible : entry.userVisible;
      if (changed && typeof choice === "boolean") messages.push(t("Your visibility choice") + ": " + t(choice ? "Visible" : "Hidden"));
      var text = messages.join(" · ");
      if (entry.status) {
        var hideStatus = !changed && (typeof entry.fileVisible !== "boolean" || entry.fileVisible === visible);
        if (entry.status.hidden !== hideStatus) entry.status.hidden = hideStatus;
        if (entry.status.textContent !== text) entry.status.textContent = text;
      }
    });
  }

  function rigChanged() {
    syncPartVisibility();
    requestRender();
    if (persistenceController) persistenceController.refresh();
    if (transplantController) transplantController.refresh();
    if (accessoryController) accessoryController.refresh();
    if (outlineController) outlineController.refresh();
    syncMotionAudio();
  }

  function syncMotionAudio() {
    if (!rigController || !metadata || !window.ViewerMotionAudio || window.ViewerMotionAudio.getState().source !== "game") return;
    var playback = rigController.getPlaybackState(), key = metadata.id + ":" + playback.selectedClip;
    if (key === audioBindingKey) return;
    audioBindingKey = key;
    var audio;
    if (rigController.getMotionAudio) audio = rigController.getMotionAudio(playback.selectedClip);
    else {
      var timelines = rigController.getMotionTimelines ? rigController.getMotionTimelines() : metadata.rig && metadata.rig.motionTimelines || [];
      var descriptor = timelines.filter(function (item) {
        return "game-timeline:" + String(item.category) + ":" + String(item.motion) + ":" + String(item.performerPosition || 1) === playback.selectedClip;
      })[0];
      audio = descriptor && descriptor.audio;
    }
    if (audio) window.ViewerMotionAudio.load(audio, { modelId: metadata.id, clipNames: [playback.selectedClip] });
    else window.ViewerMotionAudio.clear();
  }

  function refreshMotionLibrary() {
    var clear = node("viewer-clear-motion-library"), status = node("viewer-motion-library-status");
    if (clear) clear.disabled = !motionLibraryPaths.length || loading || lost || workbenchBusy() || meshDraftPending() ||
      !!(persistenceController && persistenceController.getState().busy) || !sameSelection(loadedPaths, loadedAutoFace, loadedVariants);
    if (status) status.textContent = motionLibraryPaths.length ? t("Imported motions are kept when opening another model.") : "";
    var files = node("viewer-motion-files"), list = node("viewer-motion-file-list"), count = node("viewer-motion-file-count");
    if (!files || !list || !count) return;
    files.hidden = !motionLibraryPaths.length;
    count.textContent = String(motionLibraryPaths.length);
    var pathsKey = JSON.stringify(motionLibraryPaths);
    if (list.dataset.paths === pathsKey) {
      Array.prototype.forEach.call(list.querySelectorAll("button"), function (button, index) {
        button.disabled = !clear || clear.disabled;
        button.setAttribute("aria-label", t("Remove") + " " + basename(motionLibraryPaths[index]));
      });
      return;
    }
    list.dataset.paths = pathsKey;
    list.textContent = "";
    motionLibraryPaths.forEach(function (path) {
      var item = document.createElement("li"), label = document.createElement("span"), remove = document.createElement("button");
      label.textContent = basename(path); label.title = path;
      remove.type = "button"; remove.className = "viewer-remove"; remove.textContent = "×";
      remove.setAttribute("aria-label", t("Remove") + " " + basename(path));
      remove.disabled = !clear || clear.disabled;
      remove.addEventListener("click", async function () {
        if (remove.disabled) return;
        try { await loadMotionLibrary(motionLibraryPaths.filter(function (entry) { return entry !== path; })); }
        catch (error) { if (error.name !== "AbortError") setStatus(error.message || String(error), true); }
      });
      item.appendChild(label); item.appendChild(remove); list.appendChild(item);
    });
  }

  function showWarnings(warnings) {
    var box = node("viewer-warning");
    var messages = (warnings || []).map(function (warning) {
      if (typeof warning === "string") return t(warning);
      return warning && warning.message ? t(warning.message) : "";
    }).filter(function (message, index, values) { return message && values.indexOf(message) === index; });
    box.hidden = !messages.length;
    box.textContent = messages.join("\n");
    seriousWarning = !!messages.length && (warnings || []).some(function (warning) {
      return typeof warning === "string" || warning && /missing|unavailable|failed|invalid|unsupported|partial|incomplete|limit|timeout|unmatched|conflict/i.test(warning.code || "");
    });
    warningAlertKeys = (warnings || []).filter(function (warning) {
      return typeof warning === "string" || warning && warning.message && /missing|unavailable|failed|invalid|unsupported|partial|incomplete|limit|timeout|unmatched|conflict/i.test(warning.code || "");
    }).map(function (warning) {
      return "warning:" + (typeof warning === "string" ? warning : warning.code + ":" + warning.message);
    });
    refreshInfoVisibility();
  }

  function showFaceStatus() {
    var box = node("viewer-face-status");
    var faces = metadata && metadata.faces;
    var hasFaceWarning = metadata && (metadata.warnings || []).some(function (warning) {
      return warning && typeof warning.code === "string" && /^(face_|facial_)/.test(warning.code);
    });
    var message = "";
    if (!loading && !lost && faces && faces.enabled &&
        JSON.stringify(paths) === JSON.stringify(loadedPaths) &&
        node("viewer-auto-face").checked === loadedAutoFace && variantsLoaded()) {
      if (faces.status === "added" && Number(faces.added) > 0) message = "Missing face parts were added automatically.";
      else if (faces.status === "already_present") message = "The model already includes its face.";
      else if (faces.status === "partial" && Number(faces.added) > 0) {
        message = "Some face parts were added; other parts are still missing.";
      } else if (!hasFaceWarning && (faces.status === "partial" || faces.status === "unavailable")) {
        message = "The original face could not be added. The available costume parts are shown.";
      }
    }
    box.hidden = !message;
    box.textContent = message ? t(message) : "";
  }

  function restoreVariantPose(previous) {
    if (!previous || !rigController) return;
    var next = rigController.getState(), clip = previous.selectedClip;
    if (clip && next.clipNames.indexOf(clip) < 0) return;
    var motion = node("viewer-motion");
    motion.value = clip;
    motion.dispatchEvent(new Event("change", { bubbles: true }));
    if (clip && isFinite(previous.time)) {
      node("viewer-time").value = String(previous.time);
      node("viewer-time").dispatchEvent(new Event("input", { bubbles: true }));
      if (previous.playing && !node("viewer-play").disabled) node("viewer-play").click();
    }
  }

  function cloneCheckpoint(value) {
    // Texture documents contain bounded typed RGBA buffers. Keep this opaque
    // runtime snapshot outside JSON; portable recipes still contain flat PNGs.
    var documents = value && value.textureDocuments, plain = value;
    if (documents) { plain = Object.assign({}, value); delete plain.textureDocuments; }
    var cloned = JSON.parse(JSON.stringify(plain));
    if (documents) cloned.textureDocuments = documents;
    return cloned;
  }

  function captureViewerCheckpoint() {
    if (textureToolsController && textureToolsController.hasPending()) {
      throw new Error(t("Apply or cancel the texture preview before saving."));
    }
    if (!model || loading || lost || !metadata || !metadata.editing || !metadata.editing.available ||
        !sameSelection(loadedPaths, loadedAutoFace, loadedVariants) || meshSelectionPending()) {
      throw new Error(t("Save mesh edits and finish loading before restoring a transplant."));
    }
    var fingerprint = metadata.editing.sourceFingerprint;
    if (typeof fingerprint !== "string" || !/^[a-f0-9]{64}$/.test(fingerprint)) throw new Error(t("The model has no verified source identity."));
    var authoring = authoringState();
    if (!authoring || (authoring.unsupported || []).length) throw new Error(t("Correct invalid body values before transplanting."));
    var choices = {};
    loadedPaths.forEach(function (path, index) {
      if (variantOptions[path] || Object.prototype.hasOwnProperty.call(variantChoices, path)) choices[index] = loadedVariants[index];
    });
    return cloneCheckpoint({ version: 1, modelId: metadata.id, loadEpoch: generation,
      textureDocuments: textureToolsController && textureToolsController.captureDocuments ? textureToolsController.captureDocuments(true) : null,
      textureRevision: textureToolsController && textureToolsController.getRevision ? textureToolsController.getRevision() : null,
      sourceFingerprint: fingerprint, paths: loadedPaths.slice(), variants: loadedVariants.slice(), archiveChoices: choices,
      gameSource: gameSource && loadedPaths.indexOf(gameSource.path) >= 0 ? gameSource : null,
      autoFace: loadedAutoFace, authoring: authoring, meshState: meshToolsController && meshToolsController.getEdits ? meshToolsController.getEdits() : null,
      meshRevision: meshToolsController && meshToolsController.getEditRevision ? meshToolsController.getEditRevision() : null,
      pose: rigController && rigController.getState(),
      camera: camera && controls ? { position: camera.position.toArray(), target: controls.target.toArray(), up: camera.up.toArray(), fov: camera.fov } : null,
      importedGameMotionPaths: importedGameMotionPaths.slice(),
      motionLibraryPaths: motionLibraryPaths.slice(),
      completeFace: !!(metadata.faces && ["added", "already_present"].indexOf(metadata.faces.status) >= 0) });
  }

  function checkpointIsCurrent(value) {
    return !!value && !!model && !loading && !lost && !destroyed && value.modelId === (metadata && metadata.id) &&
      value.loadEpoch === generation && value.sourceFingerprint === (metadata && metadata.editing && metadata.editing.sourceFingerprint) &&
      JSON.stringify(value.paths) === JSON.stringify(loadedPaths) && value.autoFace === loadedAutoFace &&
      JSON.stringify(value.variants) === JSON.stringify(loadedVariants) && sameSelection(loadedPaths, loadedAutoFace, loadedVariants) &&
      (value.meshRevision === undefined || value.meshRevision === null || !meshToolsController || value.meshRevision === meshToolsController.getEditRevision()) &&
      (value.textureRevision === undefined || value.textureRevision === null || !textureToolsController || value.textureRevision === textureToolsController.getRevision());
  }

  function selectCheckpointInputs(value) {
    if (!value || !Array.isArray(value.paths) || !value.paths.length || value.paths.length > MAX_FILES ||
        value.paths.some(function (path) { return typeof path !== "string" || !path; }) || typeof value.autoFace !== "boolean") {
      throw new Error(t("The model inspection snapshot is invalid."));
    }
    var nextChoices = {};
    Object.keys(value.archiveChoices || {}).forEach(function (key) {
      if (!/^(0|[1-9][0-9]*)$/.test(key) || Number(key) >= value.paths.length || ["primary", "unmasked"].indexOf(value.archiveChoices[key]) < 0) {
        throw new Error(t("The saved costume variant choices are invalid."));
      }
      nextChoices[value.paths[Number(key)]] = value.archiveChoices[key];
    });
    var nextMotions = motionLibraryPaths.slice();
    if (value.motionLibraryPaths !== undefined) {
      if (!Array.isArray(value.motionLibraryPaths) || value.motionLibraryPaths.length > MAX_MOTION_FILES ||
          value.motionLibraryPaths.some(function (path, index, all) { return typeof path !== "string" || !path || all.indexOf(path) !== index; })) throw new Error(t("The model inspection snapshot is invalid."));
      nextMotions = value.motionLibraryPaths.slice();
    }
    gameSource = value.gameSource || null;
    paths = value.paths.slice(); variantChoices = nextChoices; variantOptions = {}; motionLibraryPaths = nextMotions;
    node("viewer-auto-face").checked = value.autoFace;
    importedGameMotionPaths = (value.importedGameMotionPaths || []).filter(function (path) { return motionLibraryPaths.indexOf(path) >= 0; });
    renderFiles();
  }

  async function loadViewerCheckpoint(value, expectedCurrent, options) {
    options = options || {};
    if (expectedCurrent && !checkpointIsCurrent(expectedCurrent)) return false;
    if (textureToolsController && textureToolsController.hasPending()) throw new Error(t("Apply or cancel the texture preview before saving."));
    if (meshSelectionPending() || persistenceController && persistenceController.getState().busy) throw new Error(t("Apply selected face deletions before saving."));
    var before = expectedCurrent || captureViewerCheckpoint();
    var oldSelection = { paths: paths.slice(), gameSource: gameSource, choices: cloneCheckpoint(variantChoices), options: cloneCheckpoint(variantOptions),
      autoFace: node("viewer-auto-face").checked, imported: importedGameMotionPaths.slice(), motions: motionLibraryPaths.slice() };
    selectCheckpointInputs(value);
    var promise = loadSelected({ preserveMotionInputs: true, throwOnFailure: true,
      expectedSourceFingerprint: options.graft ? null : value.sourceFingerprint,
      priorCompleteFace: value.completeFace, authoring: options.graft ? null : value.authoring,
      textureDocuments: options.graft ? null : value.textureDocuments,
      faceErrorMessage: "The original face could not be restored. The displayed model was kept.",
      pose: value.pose, inspection: value.pose, strictInspection: !options.graft, camera: value.camera });
    var requestEpoch = generation;
    try {
      var committed = await promise;
      if (requestEpoch !== generation || destroyed || !sameSelection(value.paths, value.autoFace, value.variants)) return false;
      if (committed !== true) throw new Error(statusDetail || t(statusKey) || t("The model could not be displayed."));
      if (!options.graft && value.meshState && meshToolsController && meshToolsController.restoreEdits) {
        await meshToolsController.restoreEdits(value.meshState);
        if (requestEpoch !== generation || destroyed) return false;
      }
      importedGameMotionPaths = (value.importedGameMotionPaths || []).filter(function (path) { return loadedMotionPaths.indexOf(path) >= 0; });
      requestRender(); return true;
    } catch (error) {
      // A later user open owns the selection. Never roll it back when an old
      // asynchronous operation fails or finishes after it.
      if (requestEpoch !== generation || destroyed) return false;
      if (metadata && metadata.id === before.modelId && metadata.editing && metadata.editing.sourceFingerprint === before.sourceFingerprint) {
        paths = oldSelection.paths; gameSource = oldSelection.gameSource; variantChoices = oldSelection.choices; variantOptions = oldSelection.options;
        node("viewer-auto-face").checked = oldSelection.autoFace; importedGameMotionPaths = oldSelection.imported;
        motionLibraryPaths = oldSelection.motions;
        renderFiles(); setLoading(false);
      } else if (!options.rollback) {
        // The usual failures occur before commit. If an inspection restore
        // fails after a new rig was created, rebuild the previous checkpoint.
        try { await loadViewerCheckpoint(before, null, { rollback: true }); }
        catch (rollbackError) { error.message += " " + t("The previous model could not be reloaded.") + " " + rollbackError.message; }
      }
      throw error;
    }
  }

  async function openTransplantFiles(nextPaths, nextVariants, before) {
    before = before || captureViewerCheckpoint();
    if (!checkpointIsCurrent(before)) return false;
    var target = cloneCheckpoint(before); target.paths = nextPaths.slice(); target.archiveChoices = nextVariants || {};
    target.variants = nextPaths.map(function (_, index) { return target.archiveChoices[index] || "primary"; });
    return loadViewerCheckpoint(target, before, { graft: true });
  }

  async function loadSelected(retain) {
    retain = retain && retain.preserveMotionInputs ? retain : null;
    if (!paths.length) { setStatus("Choose a costume file to begin.", true); return; }
    if (!ensureRenderer()) return;
    if (!swingSubdividing) swingMessage = null;
    var current = ++generation;
    if (controller) controller.abort();
    if (discardPendingPreview) discardPendingPreview();
    controller = new window.AbortController();
    var requestController = controller;
    var selected = paths.slice();
    var selectedMotions = motionLibraryPaths.slice();
    var loadContext = { operation: t("3D model"), stage: t("Preparing model…"),
      filename: selected.map(function (path) {
        var file = String(path).replace(/\\/g, "/").split("/").pop(), label = modelLabel(path);
        return label !== basename(path) ? label + " (" + file + ")" : file;
      }).join(", ") };
    // The response names the costume in every page language (modPackaging
    // nameBases), so a language switch needs no reload.
    var loadEndpoint = "/api/viewer/prepare", loadMethod = "POST", loadStatus = 0;
    var requests = window.ElichikaPlatform;
    var selectedAutoFace = node("viewer-auto-face").checked;
    var selectedVariants = variantsFor(selected);
    var archiveVariants = {};
    selected.forEach(function (path, index) {
      if (variantOptions[path] || Object.prototype.hasOwnProperty.call(variantChoices, path)) archiveVariants[index] = selectedVariants[index];
    });
    var payload = { paths: selected, auto_face: selectedAutoFace, rigged: true };
    if (gameSource && selected.indexOf(gameSource.path) >= 0) payload.game_platform = gameSource.platform;
    if (node("viewer-reimport") && node("viewer-reimport").checked) payload.reimport = true;
    if (selectedMotions.length) payload.motion_paths = selectedMotions;
    if (Object.keys(archiveVariants).length) payload.archive_variants = archiveVariants;
    var pendingModel = null;
    var pendingMaterials = null;
    var committedVariants = null;
    function discard() {
      if (pendingMaterials) pendingMaterials.dispose();
      if (pendingModel) disposeObject(pendingModel);
      pendingMaterials = null; pendingModel = null;
      if (discardPendingPreview === discard) discardPendingPreview = null;
    }
    setLoading(true);
    setStatus(selectedAutoFace ? "Checking model and face…" : "Preparing model…");
    try {
      var prepared;
      if (requests && requests.requestJSON) {
        prepared = await requests.requestJSON(loadEndpoint, payload, Object.assign({ signal: requestController.signal, maxRequestBytes: 256 * 1024 }, loadContext));
      } else {
        var response = await window.fetch(loadEndpoint, {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload), signal: requestController.signal
        });
        loadStatus = response.status;
        prepared = await response.json();
        if (!response.ok || prepared.error) throw new Error(prepared.error || "The costume file could not be opened.");
      }
      if (!prepared || typeof prepared !== "object") throw new Error(t("The model preparation response is empty or invalid."));
      if (current !== generation || !sameSelection(selected, selectedAutoFace, selectedVariants)) return;
      if (retain && retain.expectedSourceFingerprint && (!prepared.editing || prepared.editing.sourceFingerprint !== retain.expectedSourceFingerprint)) {
        throw new Error(t("The original model files changed. The displayed model was kept."));
      }
      if (retain && retain.priorCompleteFace && (!prepared.faces || ["added", "already_present"].indexOf(prepared.faces.status) < 0)) {
        throw new Error(t(retain.faceErrorMessage || "The motion could not be added without losing the current face. The current model was kept."));
      }
      // Omitted archive choices may use the server's declared default. Keep
      // that resolution local until every asynchronous stale-result guard passes.
      var resolved = readVariantOptions(prepared.variants, selected, selectedVariants, archiveVariants);
      var nextVariantOptions = resolved.options, resolvedVariants = resolved.variants;
      if (typeof prepared.url !== "string" || !/^\/api\/viewer\/model\/[a-zA-Z0-9_-]+\.glb$/.test(prepared.url)) {
        throw new Error(t("The model could not be displayed. Try another costume file."));
      }
      setStatus("Loading 3D model…");
      loadContext.stage = t("Loading 3D model…"); loadEndpoint = prepared.url; loadMethod = "GET"; loadStatus = 0;
      var data;
      if (requests && requests.requestBytes) {
        data = await requests.requestBytes(prepared.url, Object.assign({ signal: requestController.signal, maxBytes: MAX_GLB_BYTES }, loadContext));
      } else {
        var modelResponse = await window.fetch(prepared.url, { signal: requestController.signal });
        loadStatus = modelResponse.status;
        if (!modelResponse.ok) throw new Error(t("The preview expired. Open the model again."));
        var length = Number(modelResponse.headers.get("Content-Length"));
        if (length > MAX_GLB_BYTES) throw new Error(t("This model is too large to preview on this device."));
        data = await modelResponse.arrayBuffer();
        if (data.byteLength > MAX_GLB_BYTES) throw new Error(t("This model is too large to preview on this device."));
      }
      if (current !== generation || !sameSelection(selected, selectedAutoFace, selectedVariants)) return;
      loadContext.stage = t("Decode model preview"); loadStatus = 200;
      var gltf = await new Promise(function (resolve, reject) {
        new window.THREE.GLTFLoader().parse(data, "", resolve, reject);
      });
      if (window.ViewerMotionTimeline && window.ViewerMotionTimeline.loadUnityEuler) await window.ViewerMotionTimeline.loadUnityEuler(gltf);
      if (current !== generation || !sameSelection(selected, selectedAutoFace, selectedVariants)) {
        disposeObject(gltf.scene); return;
      }
      gltf.scene.traverse(function (mesh) {
        (Array.isArray(mesh.material) ? mesh.material : [mesh.material]).forEach(function (material) {
          if (!material) return;
          Object.keys(material).forEach(function (name) {
            var texture = material[name];
            if (!texture || !texture.isTexture) return;
            var association = gltf.parser.associations && gltf.parser.associations.get(texture);
            var textureIndex = association && (association.textures !== undefined ? association.textures : association.type === "textures" ? association.index : undefined);
            var definition = textureIndex !== undefined && gltf.parser.json.textures && gltf.parser.json.textures[textureIndex];
            var identity = definition && definition.extras && definition.extras.viewerTexture;
            if (identity) {
              texture.userData = texture.userData || {};
              texture.userData.viewerTexture = Object.assign({}, identity);
            }
          });
        });
      });
      var next = gltf.scene;
      pendingModel = next;
      discardPendingPreview = discard;
      var nextBounds = new window.THREE.Box3().setFromObject(next);
      var restBounds = prepared.rig && prepared.rig.bounds;
      if (restBounds && Array.isArray(restBounds.min) && Array.isArray(restBounds.max) &&
          restBounds.min.concat(restBounds.max).length === 6 && restBounds.min.concat(restBounds.max).every(isFinite)) {
        nextBounds.set(new window.THREE.Vector3().fromArray(restBounds.min), new window.THREE.Vector3().fromArray(restBounds.max));
      }
      if (nextBounds.isEmpty() || !isFinite(nextBounds.min.x) || !isFinite(nextBounds.max.x)) {
        throw new Error(t("No visible model was found in these files."));
      }
      if (window.SifasMaterial && window.SifasMaterial.apply) {
        loadContext.stage = t("Prepare model materials");
        pendingMaterials = window.SifasMaterial.apply(next, renderer, {
          parser: gltf.parser, enabled: node("viewer-shader").value === "sifas", onChange: requestRender,
          rimlight: rimlightPreference, previewRimlight: true, matcap: matcapPreference,
          mouthCentroidDepth: renderer.capabilities.isWebGL2 === true
        });
        if (pendingMaterials.ready) await pendingMaterials.ready;
      }
      if (current !== generation || !sameSelection(selected, selectedAutoFace, selectedVariants)) return;
      var keepView = !!retain || !!model && JSON.stringify(selected) === JSON.stringify(loadedPaths) &&
        selectedAutoFace === loadedAutoFace && JSON.stringify(resolvedVariants) !== JSON.stringify(loadedVariants);
      var previousPose = retain ? retain.pose : keepView && rigController ? rigController.getState() : null;
      loadContext.stage = t("Restore model editing state");
      var textureRebind = retain && retain.preserveTextureSession && textureToolsController && textureToolsController.prepareModelRebind ?
        await textureToolsController.prepareModelRebind({ model: next, metadata: prepared }, prepared.editing && prepared.editing.token) : null;
      if (current !== generation || !sameSelection(selected, selectedAutoFace, selectedVariants)) return;
      disposePreviewControllers(textureRebind);
      if (model) { scene.remove(model); disposeObject(model); }
      model = next;
      bounds = nextBounds;
      framingState = null;
      metadata = prepared;
      loadedPaths = selected;
      loadedMotionPaths = selectedMotions;
      loadedAutoFace = selectedAutoFace;
      Object.keys(nextVariantOptions).forEach(function (path) { variantChoices[path] = nextVariantOptions[path].selected; });
      loadedVariants = resolvedVariants.slice();
      committedVariants = loadedVariants;
      variantOptions = nextVariantOptions;
      node("tab-viewer").classList.add("viewer-has-model");
      scene.add(model);
      materialController = pendingMaterials;
      if (materialController && outlineVisibility !== "original") materialController.setOutlineVisibility(outlineVisibility);
      pendingMaterials = null;
      pendingModel = null;
      if (window.ViewerRig) {
        rigController = window.ViewerRig.create(model, gltf.animations || [], prepared.rig || {}, { translate: t, onChange: rigChanged, editing: prepared.editing || {},
          getGazeContext: function () { return { camera: camera ? camera.position.toArray() : null }; },
          // A Rina variant change recreates the rig within the same model.
          // Preserve the user's folds; initial defaults belong to a new model.
          initializeNodeCards: !keepView,
          onSelection: function () { if (persistenceController) persistenceController.refresh(); } });
        if (retain && retain.allowRemovedMotion && previousPose && previousPose.selectedClip &&
            rigController.getState().clipNames.indexOf(previousPose.selectedClip) < 0) {
          previousPose = Object.assign({}, previousPose, { selectedClip: "", time: 0, playing: false });
          retain.inspection = previousPose;
        }
        restoreVariantPose(previousPose);
        if (prepared.editing && prepared.editing.initialState) {
          rigController.restoreAuthoringState(prepared.editing.initialState, { initializeNodeCards: !keepView });
        }
        if (retain && retain.authoring) rigController.restoreAuthoringState(retain.authoring, { initializeNodeCards: false });
        if (textureRebind) textureToolsController.commitModelRebind(textureRebind);
        else {
          if (textureToolsController) await textureToolsController.refresh();
          if (retain && retain.authoring) await restoreTextureState(retain.authoring);
          else if (prepared.editing && prepared.editing.initialState) await restoreTextureState(prepared.editing.initialState);
          if (retain && retain.textureDocuments && textureToolsController && textureToolsController.restoreDocuments) await textureToolsController.restoreDocuments(retain.textureDocuments);
        }
        if (current !== generation || !sameSelection(selected, selectedAutoFace, selectedVariants)) return;
        if ((retain || keepView) && previousPose && previousPose.physics && rigController.restorePhysicsPreview) rigController.restorePhysicsPreview(previousPose.physics);
        if (retain && retain.inspection && rigController.restoreInspectionState) rigController.restoreInspectionState(retain.inspection, { strict: retain.strictInspection !== false });
      }
      var materialState = materialController && materialController.getState ? materialController.getState() : null;
      node("viewer-shader").disabled = !materialState || !materialState.recognizedMaterials;
      node("viewer-shader").value = materialState && materialState.recognizedMaterials ? materialPreference : "basic";
      node("viewer-empty").hidden = true;
      buildParts();
      updateAppearance();
      showWarnings(prepared.warnings);
      if (interactionController) interactionController.refresh();
      resize();
      if (!keepView) setView("front");
      if (retain && retain.camera && camera && controls) {
        camera.position.fromArray(retain.camera.position); controls.target.fromArray(retain.camera.target);
        if (Array.isArray(retain.camera.up)) camera.up.fromArray(retain.camera.up);
        camera.fov = retain.camera.fov; camera.updateProjectionMatrix(); controls.update();
        node("viewer-fov").value = String(camera.fov);
      }
      setStatus("Model ready.");
      syncMotionAudio();
      document.dispatchEvent(new CustomEvent("viewer:model-loaded", { detail: { modelId: prepared.id } }));
      return true;
    } catch (error) {
      if (current !== generation) return;
      if (requests && requests.requestError && error && error.name !== "AbortError") {
        error = requests.requestError(error, loadContext, { method: loadMethod, url: loadEndpoint, status: loadStatus, code: "model_load_error" });
      }
      if (retain) retain.loadError = error;
      if (error && error.name === "AbortError") setStatus("Loading cancelled.");
      else setStatus("The model could not be displayed.", true, error && error.message ? error.message : "");
      if (retain && retain.throwOnFailure) { error.viewerLoadEpoch = current; throw error; }
    } finally {
      discard();
      if (current === generation) {
        controller = null;
        setLoading(false);
        refreshMotionLibrary();
        if (!sameSelection(selected, selectedAutoFace, committedVariants || selectedVariants)) filesChanged();
      }
    }
  }

  function focusElement(element) {
    if (!element || !element.focus || !element.isConnected) return;
    try { element.focus({ preventScroll: true }); } catch (_) { element.focus(); }
  }

  function isolateViewer(value) {
    if (!value) {
      outsideFocus.forEach(function (record) {
        if (record.aria === null) record.element.removeAttribute("aria-hidden");
        else record.element.setAttribute("aria-hidden", record.aria);
        if (record.inert !== null) record.element.inert = record.inert;
        record.tabs.forEach(function (entry) {
          if (entry.value === null) entry.element.removeAttribute("tabindex");
          else entry.element.setAttribute("tabindex", entry.value);
        });
      });
      outsideFocus = []; return;
    }
    var current = node("tab-viewer");
    while (current && current.parentElement) {
      Array.prototype.forEach.call(current.parentElement.children, function (element) {
        if (element === current || /^(SCRIPT|STYLE|LINK)$/.test(element.tagName)) return;
        var record = { element: element, aria: element.getAttribute("aria-hidden"), inert: "inert" in element ? element.inert : null, tabs: [] };
        var candidates = Array.prototype.slice.call(element.querySelectorAll("a[href],button,input,select,textarea,[tabindex],[contenteditable]"));
        if (element.matches("a[href],button,input,select,textarea,[tabindex],[contenteditable]")) candidates.unshift(element);
        candidates.forEach(function (item) { record.tabs.push({ element: item, value: item.getAttribute("tabindex") }); item.setAttribute("tabindex", "-1"); });
        element.setAttribute("aria-hidden", "true");
        if (record.inert !== null) element.inert = true;
        outsideFocus.push(record);
      });
      if (current.parentElement === document.body) break;
      current = current.parentElement;
    }
  }

  function setExpanded(value) {
    value = !!value;
    if (value && (destroyed || !active)) return;
    if (value && minimized) applyMinimized(false);
    if (expanded === value) { scheduleResize(); return; }
    if (value) {
      lastFullscreenExit = 0;
      expandedSnapshot = { x: window.scrollX, y: window.scrollY, focus: document.activeElement };
      isolateViewer(true);
    }
    expanded = value;
    node("tab-viewer").classList.toggle("viewer-expanded", value);
    var label = t(value ? "Close expanded view" : "Expand view");
    node("viewer-expand").textContent = label;
    node("viewer-expand").title = label;
    node("viewer-expand").setAttribute("aria-label", label);
    node("viewer-expand").setAttribute("aria-pressed", String(value));
    document.body.classList.toggle("viewer-is-expanded", value);
    resize();
    if (value) focusElement(node("viewer-expand"));
    else {
      var snapshot = expandedSnapshot;
      expandedSnapshot = null;
      isolateViewer(false);
      if (snapshot) window.requestAnimationFrame(function () {
        if (expanded) return;
        if (!destroyed && active) focusElement(minimized ? node("viewer-model-restore") : snapshot.focus);
        window.scrollTo(snapshot.x, snapshot.y);
        alignMinimizedPortrait();
        if (!destroyed) scheduleResize();
      });
    }
  }

  function refreshMinimizeButton() {
    var button = node("viewer-minimize"), restore = node("viewer-model-restore");
    if (!button || !restore) return;
    var label = t(minimizeAfterFullscreen ? "Closing full screen…" : minimized ? "Show model" : "Minimize model");
    button.textContent = label; button.title = label; button.setAttribute("aria-label", label);
    button.setAttribute("aria-pressed", String(minimized));
    button.setAttribute("aria-busy", String(minimizeAfterFullscreen));
    button.disabled = !model || loading || minimizeAfterFullscreen;
    restore.hidden = !minimized;
    restore.title = t("Show model"); restore.setAttribute("aria-label", t("Show model"));
    restore.setAttribute("aria-pressed", String(minimized));
    var text = restore.querySelector("[data-i18n]"); if (text) text.textContent = t("Show model");
  }

  function updateMinimizedLayout(viewport, headerBottom, safeInsets) {
    var width = Math.max(1, viewport.width - safeInsets.left - safeInsets.right);
    var height = Math.max(1, viewport.top + viewport.height - headerBottom - safeInsets.top - safeInsets.bottom);
    minimizeDirection = width > height ? "width" : "height";
    updatePageScrollLock();
    var tab = node("tab-viewer"), inspect = tab.querySelector(".viewer-inspect-layout");
    tab.dataset.viewerMinimizeDirection = minimizeDirection;
    tab.classList.toggle("viewer-minimize-width", minimized && minimizeDirection === "width");
    tab.classList.toggle("viewer-minimize-height", minimized && minimizeDirection === "height");
    var top = Math.max(headerBottom + 8, inspect.getBoundingClientRect().top);
    var available = Math.max(44, viewport.top + viewport.height - top - safeInsets.bottom);
    tab.style.setProperty("--viewer-minimized-height", Math.floor(available) + "px");
    refreshMinimizeButton();
    if (minimized && minimizeDirection === "height") tab.style.setProperty("--viewer-minimize-bar-height", node("viewer-model-restore").getBoundingClientRect().height + "px");
  }

  function alignMinimizedPortrait() {
    if (destroyed || !active || !minimized || minimizeDirection !== "height" || shortHeight) return;
    // Align an explicit layout transition once, without pinning editor content
    // or growing padding as the user later scrolls through the inspector.
    var inspect = node("tab-viewer").querySelector(".viewer-inspect-layout");
    var visibleTop = parseFloat(document.documentElement.style.getPropertyValue("--viewer-sticky-top")) || 0;
    var overlap = visibleTop + 8 - inspect.getBoundingClientRect().top;
    if (overlap > 0) window.scrollBy(0, -overlap);
  }

  function clearMinimizeExit() {
    if (minimizeExitTimer) window.clearTimeout(minimizeExitTimer);
    minimizeExitTimer = 0;
  }

  function applyMinimized(value) {
    if (destroyed || !active) return;
    if (minimized === !!value) { refreshMinimizeButton(); scheduleResize(); return; }
    clearMinimizeExit(); minimizeAfterFullscreen = false; minimizeExitWait = "";
    finishPanelDrag(true);
    ["viewer-view-menu", "viewer-info", "viewer-workspace-menu"].forEach(function (id) { if (node(id)) node(id).open = false; });
    infoAutoOpened = false; refreshPopoverStack(null);
    minimized = !!value;
    updatePageScrollLock();
    if (controls) {
      if (minimized) { minimizedControlsEnabled = controls.enabled; controls.enabled = false; }
      else controls.enabled = minimizedControlsEnabled;
    }
    node("tab-viewer").classList.toggle("viewer-model-minimized", minimized);
    node("viewer-stage").setAttribute("aria-hidden", String(minimized));
    pauseRender(); refreshMinimizeButton(); resize();
    alignMinimizedPortrait();
    focusElement(node(minimized ? "viewer-model-restore" : "viewer-minimize"));
    if (!minimized) requestRender();
  }

  function completePendingMinimize() {
    if (!minimizeAfterFullscreen || destroyed || !active || minimizeExitWait || browserFullscreenElement() === node("tab-viewer")) return;
    applyMinimized(true);
  }

  function minimizeModel() {
    if (!model || loading || destroyed || !active || minimizeAfterFullscreen) return;
    if (minimized) { applyMinimized(false); return; }
    if (fullscreenWanted || fullscreenMode !== "none" || fullscreenPending || browserFullscreenElement() === node("tab-viewer")) {
      minimizeAfterFullscreen = true;
      minimizeExitWait = fullscreenMode === "native" || nativeFullscreenBridge() && fullscreenPending ? "native" : browserFullscreenElement() === node("tab-viewer") || fullscreenPending === "enter" ? "browser" : "";
      refreshMinimizeButton(); exitFullscreen(true); completePendingMinimize();
      if (minimizeAfterFullscreen) minimizeExitTimer = window.setTimeout(function () {
        minimizeAfterFullscreen = false; minimizeExitWait = ""; minimizeExitTimer = 0;
        setLayoutNotice("Exit full screen before minimizing the model."); refreshMinimizeButton(); scheduleResize();
      }, 4500);
      return;
    }
    if (expanded) setExpanded(false);
    applyMinimized(true);
  }

  function browserFullscreenElement() { return document.fullscreenElement || document.webkitFullscreenElement || null; }
  function nativeFullscreenBridge() {
    var bridge = window.ElichikaViewerFullscreen;
    return bridge && typeof bridge.postMessage === "function" ? bridge : null;
  }
  function refreshFullscreenButton() {
    var button = node("viewer-fullscreen");
    if (!button) return;
    var on = fullscreenWanted || fullscreenMode !== "none";
    var label = t(on ? "Exit full screen" : "Full screen");
    button.textContent = label; button.title = label; button.setAttribute("aria-label", label);
    button.setAttribute("aria-pressed", String(on));
    node("tab-viewer").classList.toggle("viewer-fullscreen", fullscreenMode !== "none");
  }
  function setLayoutNotice(message) {
    layoutNotice = message || "";
    var status = node("viewer-layout-status");
    if (status) { status.hidden = !layoutNotice; status.textContent = layoutNotice ? t(layoutNotice) : ""; }
    refreshInfoVisibility();
  }
  function clearFullscreenTimer() {
    if (fullscreenTimer) window.clearTimeout(fullscreenTimer);
    fullscreenTimer = 0;
  }
  function finishFullscreenExit(forceCollapse) {
    clearFullscreenTimer();
    var snapshot = fullscreenSnapshot;
    fullscreenSnapshot = null; fullscreenWanted = false; fullscreenPending = ""; fullscreenMode = "none";
    lastFullscreenExit = Date.now();
    refreshFullscreenButton();
    setExpanded(forceCollapse ? false : snapshot ? snapshot.expanded : expanded);
    if (snapshot && active && !destroyed && !document.hidden) focusElement(snapshot.focus);
    scheduleResize();
  }
  function fullscreenFailed() {
    if (!fullscreenWanted || destroyed || !active) return;
    clearFullscreenTimer(); fullscreenWanted = false; fullscreenPending = ""; fullscreenMode = "none"; fullscreenSnapshot = null;
    refreshFullscreenButton();
    setLayoutNotice("Full screen is unavailable here. Expanded view is open.");
    scheduleResize();
  }
  function acceptFullscreen(mode) {
    if (!fullscreenWanted || !active || destroyed) { exitFullscreen(!active || destroyed); return; }
    clearFullscreenTimer(); fullscreenPending = ""; fullscreenMode = mode;
    refreshFullscreenButton(); setLayoutNotice(""); scheduleResize();
  }
  function enterFullscreen() {
    if (!active || destroyed) return;
    if (fullscreenWanted || fullscreenMode !== "none") { exitFullscreen(false); return; }
    fullscreenSnapshot = { expanded: expanded, focus: document.activeElement };
    lastFullscreenExit = 0;
    fullscreenWanted = true; fullscreenPending = "enter";
    setLayoutNotice(""); setExpanded(true); refreshFullscreenButton();
    focusElement(node("viewer-fullscreen"));
    fullscreenTimer = window.setTimeout(fullscreenFailed, 4000);
    var bridge = nativeFullscreenBridge();
    if (bridge) {
      try { bridge.postMessage("enter"); } catch (_) { fullscreenFailed(); }
      return;
    }
    var viewer = node("tab-viewer"), request = viewer.requestFullscreen || viewer.webkitRequestFullscreen;
    if (!request) { fullscreenFailed(); return; }
    try {
      var result = request.call(viewer, { navigationUI: "hide" });
      if (result && result.then) result.then(function () {
        if (browserFullscreenElement() === viewer) acceptFullscreen("browser");
      }, function () {
        if (minimizeAfterFullscreen && minimizeExitWait === "browser" && browserFullscreenElement() !== node("tab-viewer")) { minimizeExitWait = ""; completePendingMinimize(); }
        else fullscreenFailed();
      });
    } catch (_) { fullscreenFailed(); }
  }
  function exitFullscreen(forceCollapse) {
    fullscreenWanted = false;
    if (fullscreenSnapshot && forceCollapse) fullscreenSnapshot.expanded = false;
    clearFullscreenTimer();
    var bridge = nativeFullscreenBridge();
    if (bridge && (fullscreenMode === "native" || fullscreenPending)) {
      fullscreenPending = "exit";
      try { bridge.postMessage("exit"); } catch (_) { /* Native lifecycle also restores chrome on navigation. */ }
    }
    var element = browserFullscreenElement();
    if (element === node("tab-viewer")) {
      var exit = document.exitFullscreen || document.webkitExitFullscreen;
      if (exit) try { var result = exit.call(document); if (result && result.catch) result.catch(function () {}); } catch (_) {}
    }
    // Restore the web layout immediately. A delayed acknowledgement may only
    // confirm exit; it must never bring back an inactive/disposed viewer.
    finishFullscreenExit(!!forceCollapse);
  }
  function fullscreenChanged() {
    if (minimizeAfterFullscreen && minimizeExitWait === "browser" && browserFullscreenElement() !== node("tab-viewer")) {
      minimizeExitWait = ""; finishFullscreenExit(true); completePendingMinimize(); return;
    }
    if (browserFullscreenElement() === node("tab-viewer")) acceptFullscreen("browser");
    else if (fullscreenMode === "browser" || fullscreenPending === "exit") finishFullscreenExit(false);
  }
  function nativeFullscreenChanged(event) {
    var detail = event && event.detail;
    if (!detail || typeof detail.active !== "boolean") return;
    // Page-finished broadcasts describe initialization, not command settlement.
    // A delayed initial false must not cancel a newer pending/accepted entry.
    if (!detail.active && detail.settled === false) return;
    if (!detail.active && minimizeAfterFullscreen && minimizeExitWait === "native") {
      minimizeExitWait = ""; finishFullscreenExit(true); completePendingMinimize(); return;
    }
    if (detail.active) {
      if (!fullscreenWanted || destroyed || !active) {
        var bridge = nativeFullscreenBridge();
        if (bridge) try { bridge.postMessage("exit"); } catch (_) {}
        return;
      }
      acceptFullscreen("native");
    } else if (fullscreenMode === "native" || fullscreenPending === "enter" || fullscreenPending === "exit" || document.hidden) finishFullscreenExit(false);
  }
  function listenLayout(target, event, handler, capture) {
    target.addEventListener(event, handler, !!capture);
    layoutListeners.push(function () { target.removeEventListener(event, handler, !!capture); });
  }

  function mount(options) {
    config = options;
    if (mounted) { updateLanguage(); return; }
    mounted = true;
    var platform = window.ElichikaPlatform, host = platform && platform.info();
    if (host && host.native && host.platform === "macos") {
      // Move the live cards, retaining their fields, disclosure state and
      // listeners. Other hosts keep the original right-hand editor layout.
      [["viewer-display-options", "viewer-macos-display-slot"], ["viewer-save-panel", "viewer-macos-save-slot"]].forEach(function (pair) {
        var slot = node(pair[1]);
        if (slot) { moveLayoutElement(node(pair[0]), slot); slot.hidden = false; }
      });
    }
    try { rimlightPreference = window.localStorage.getItem(RIMLIGHT_KEY) === "true"; } catch (_) {}
    node("viewer-rimlight").checked = rimlightPreference;
    try { matcapPreference = window.localStorage.getItem(MATCAP_KEY) !== "false"; } catch (_) {}
    node("viewer-matcap").checked = matcapPreference;
    try {
      var savedOutlineVisibility = window.localStorage.getItem(OUTLINE_VISIBILITY_KEY);
      if (savedOutlineVisibility === "character" || savedOutlineVisibility === "silhouette") outlineVisibility = savedOutlineVisibility;
    } catch (_) {}
    try {
      var savedClip = JSON.parse(window.localStorage.getItem(NEAR_CLIP_KEY) || "null");
      if (savedClip && typeof savedClip.enabled === "boolean" && Number.isFinite(savedClip.distance) && savedClip.distance >= 0.001 && savedClip.distance <= 10)
        nearClipPreference = { enabled: savedClip.enabled, distance: savedClip.distance };
    } catch (_) {}
    refreshNearClipControls(false);
    if (window.ViewerOutlines) outlineController = window.ViewerOutlines.create({
      translate: t,
      getVisibility: function () { return outlineVisibility; },
      setVisibility: function (value) {
        outlineVisibility = value;
        try { window.localStorage.setItem(OUTLINE_VISIBILITY_KEY, value); } catch (_) {}
        if (materialController) materialController.setOutlineVisibility(value);
      },
      onChange: function () {
        if (outlineController && outlineController.isSceneEditing && outlineController.isSceneEditing() && textureToolsController) textureToolsController.setSceneMode("orbit");
        if (interactionController) interactionController.refresh();
        requestRender(); if (persistenceController) persistenceController.refresh();
      },
      getRuntime: function () { return { model: model, renderer: renderer, camera: camera, scene: scene,
        controls: controls, domElement: renderer && renderer.domElement, requestRender: requestRender }; },
      context: function () { return { rig: rigController, editing: bodyEditingMetadata(),
        materials: materialController, busy: workbenchBusy() || !!(persistenceController && persistenceController.getState().busy),
        current: !!model && !loading && !lost && sameSelection(loadedPaths, loadedAutoFace, loadedVariants) }; }
    });
    if (window.ViewerAccessories) accessoryController = window.ViewerAccessories.create({
      translate: t,
      context: function () {
        var saved = persistenceController && persistenceController.getState();
        return { modelId: metadata && metadata.id, editing: bodyEditingMetadata(), rig: rigController,
          busy: !!(saved && saved.busy), reviewingSaved: !!(saved && saved.reviewingSaved),
          current: !!model && !loading && !lost && !swingSubdividing && sameSelection(loadedPaths, loadedAutoFace, loadedVariants) };
      },
      onChange: function () { requestRender(); if (persistenceController) persistenceController.refresh(); }
    });
    if (window.ViewerPersistence && node("viewer-save")) persistenceController = window.ViewerPersistence.create({
      translate: t, labelFor: labelFor, language: pageLanguage,
      context: function () { return { modelId: metadata && metadata.id, editing: metadata && metadata.editing, rig: rigController,
        accessories: accessoryController && accessoryController.getState(),
        meshTools: meshToolsController,
        textureTools: textureToolsController,
        transplantEdits: transplantController && transplantController.getEditHistory ? transplantController.getEditHistory() : [],
        loadedPaths: loadedPaths.slice(), loadedVariants: loadedVariants.slice(), pendingMeshEdits: meshDraftPending(), pendingMeshSelection: meshSelectionPending(),
        current: !!model && !loading && !lost && !workbenchBusy() && sameSelection(loadedPaths, loadedAutoFace, loadedVariants) }; },
      busyChanged: function (busy) {
        if (rigController) rigController.setInteractive(!busy && !loading && !lost && !workbenchBusy());
        if (transplantController) transplantController.refresh();
        if (meshToolsController) meshToolsController.refresh();
        if (textureToolsController) textureToolsController.refresh();
        if (accessoryController) accessoryController.refresh();
        if (outlineController) outlineController.refresh();
        refreshSwingSubdivision();
        if (interactionController) interactionController.refresh();
      },
      restoreTextureState: function (rows) { return restoreTextureState({ textures: rows }); },
      captureTextureDocuments: function () { return textureToolsController && textureToolsController.captureDocuments ? textureToolsController.captureDocuments(false) : null; },
      restoreTextureDocuments: function (value) { return textureToolsController && textureToolsController.restoreDocuments ? textureToolsController.restoreDocuments(value) : Promise.resolve(); },
      pickFile: function (callback) {
        containViewerPicker();
        try { config.pickFile(function (path) { if (!destroyed) callback(path); }); }
        catch (error) { restoreViewerPicker(); throw error; }
      },
      captureInspection: function () {
        var pose = rigController && rigController.getState();
        return { textureDocuments: textureToolsController && textureToolsController.captureDocuments ? textureToolsController.captureDocuments(true) : null,
          pose: pose ? { selectedClip: pose.selectedClip, time: pose.time, playing: pose.playing, evaluationMode: pose.evaluation && pose.evaluation.mode, editorGroup: pose.editorGroup, selectedNode: pose.selectedNode } : null,
          camera: camera && controls ? { position: camera.position.toArray(), target: controls.target.toArray(), fov: camera.fov } : null };
      },
      restoreMeshState: function (state) {
        if (!meshToolsController || !meshToolsController.restoreEdits) throw new Error(t("Mesh editing is unavailable for this model."));
        return meshToolsController.restoreEdits(state);
      },
      openFiles: async function (nextPaths, nextVariants, inspection, openOptions) {
        var previousPose = inspection ? inspection.pose : rigController && rigController.getState();
        // Re-edit reopens a body whose face the saved preview completed
        // automatically: complete it again (it is found beside the body).
        if (openOptions && typeof openOptions.autoFace === "boolean" && node("viewer-auto-face")) node("viewer-auto-face").checked = openOptions.autoFace;
        var view = inspection ? inspection.camera : camera && controls ? { position: camera.position.toArray(), target: controls.target.toArray(), fov: camera.fov } : null;
        if (nextVariants && typeof nextVariants === "object") {
          if (Array.isArray(nextVariants) && nextVariants.length !== nextPaths.length || Object.keys(nextVariants).some(function (key) {
            return !/^(0|[1-9][0-9]*)$/.test(key) || Number(key) >= nextPaths.length || ["primary", "unmasked"].indexOf(nextVariants[key]) < 0;
          })) throw new Error("The saved costume variant choices are invalid.");
          nextPaths.forEach(function (path, index) {
            // Raw export results supply an empty map, not an explicit archive
            // choice. Do not turn their fallback primary into a ZIP-only option.
            if (Object.prototype.hasOwnProperty.call(nextVariants, index)) variantChoices[path] = nextVariants[index];
          });
        }
        await open(nextPaths);
        if (destroyed || loading || JSON.stringify(loadedPaths) !== JSON.stringify(nextPaths)) return;
        restoreVariantPose(previousPose);
        if (rigController && previousPose) {
          rigController.setEvaluationMode(previousPose.evaluationMode || previousPose.evaluation && previousPose.evaluation.mode || "authoring");
          if (previousPose.editorGroup) rigController.setEditorGroup(previousPose.editorGroup);
          var bone = node("viewer-node");
          if (bone && previousPose.selectedNode && Array.prototype.some.call(bone.options, function (option) { return option.value === previousPose.selectedNode; })) {
            bone.value = previousPose.selectedNode; bone.dispatchEvent(new Event("change", { bubbles: true }));
          }
        }
        if (view && camera && controls) {
          camera.position.fromArray(view.position); controls.target.fromArray(view.target); camera.fov = view.fov;
          camera.updateProjectionMatrix(); controls.update(); requestRender();
        }
      }
    });
    if (window.ViewerMeshTools) meshToolsController = window.ViewerMeshTools.create({
      translate: t, sourceLabel: sourceLabel,
      isSceneInteractive: function () { return !(outlineController && outlineController.isSceneEditing && outlineController.isSceneEditing()) && !(textureToolsController && (textureToolsController.getSceneMode ? textureToolsController.getSceneMode() : textureToolsController.getState().sceneMode) !== "orbit"); },
      onSceneModeChange: function (mode) { if (mode !== "orbit") { if (outlineController && outlineController.setSceneEditing) outlineController.setSceneEditing(false); if (textureToolsController) textureToolsController.setSceneMode("orbit"); } if (interactionController) interactionController.refresh(); },
      getToken: function () {
        var editing = metadata && metadata.editing;
        return editing && editing.available && (editing.meshEditingAvailable === true ||
          editing.meshEditingAvailable === undefined && editing.bodyEditingAvailable !== false) ? editing.token : null;
      },
      getUnavailableReason: function () {
        if (!metadata) return "Open a model first.";
        return metadata.editing && metadata.editing.reason || "Mesh editing is unavailable for this model.";
      },
      getBodyState: authoringState,
      getRuntime: function () { return { model: model, scene: scene, renderer: renderer, camera: camera,
        controls: controls, rig: rigController, stage: node("viewer-stage"),
        domElement: renderer && renderer.domElement, requestRender: requestRender }; },
      isInteractive: function () { return !!model && !loading && !lost && !swingSubdividing &&
        !(persistenceController && persistenceController.getState().busy) &&
        !(textureToolsController && textureToolsController.hasPending()) &&
        !(transplantController && transplantController.getState().busy) && sameSelection(loadedPaths, loadedAutoFace, loadedVariants); },
      onChange: workbenchChanged,
      onSaved: async function (result, sourceToken) {
        if (loading || !metadata || !metadata.editing || sourceToken && metadata.editing.token !== sourceToken ||
            !sameSelection(loadedPaths, loadedAutoFace, loadedVariants)) return false;
        // The live preview already contains these edits. Keep its immutable
        // source session and history so Undo also works after saving a copy.
        return true;
      }
    });
    if (window.ViewerTextureTools) textureToolsController = window.ViewerTextureTools.create({
      translate: t, sourceLabel: sourceLabel,
      pickProject: function (callback) {
        containViewerPicker();
        var choose = config.pickTextureProject || config.pickFile;
        try { choose(function (path) { if (!destroyed) callback(path); }); }
        catch (error) { restoreViewerPicker(); throw error; }
      },
      pickPNG: function (callback) {
        containViewerPicker();
        var choose = config.pickTexture || config.pickFile;
        try { choose(function (path) { if (!destroyed) callback(path); }); }
        catch (error) { restoreViewerPicker(); throw error; }
      },
      getToken: function () { return metadata && metadata.editing && metadata.editing.available ? metadata.editing.token : null; },
      getBodyState: authoringState,
      saveUVMove: function (mesh, move) {
        if (meshDraftPending()) throw new Error(t("Save mesh edits before changing UVs."));
        var before = captureViewerCheckpoint();
        return window.fetch("/api/viewer/mesh/uv-move", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ token: metadata.editing.token, mesh: mesh, move: move, bodyState: before.authoring })
        }).then(async function (response) {
          var result = await response.json();
          if (!response.ok || result.error) throw new Error(result.error || response.statusText);
          return async function () {
            var path = result.preview_paths[mesh.source] || result.preview_paths[0];
            try {
              return { loaded: await openTransplantFiles(result.preview_paths, result.preview_variants, before), path: path };
            } catch (error) {
              return { loaded: false, path: path, warning: error.message };
            }
          };
        });
      },
      getRuntime: function () { return { model: model, scene: scene, renderer: renderer, camera: camera,
        controls: controls, rig: rigController, materialController: materialController, metadata: metadata,
        domElement: renderer && renderer.domElement, requestRender: requestRender }; },
      isInteractive: function () { return !loading && !lost && !swingSubdividing && !(persistenceController && persistenceController.getState().busy) &&
        !(transplantController && transplantController.getState().busy); },
      isReadOnly: function () { return !!(persistenceController && persistenceController.getState().reviewingSaved); },
      isSceneInteractive: function () { return !loading && !lost && !!model; },
      onSelectionChange: function () { if (interactionController) interactionController.refresh(); },
      onSceneModeChange: function (mode) { if (mode !== "orbit" && outlineController && outlineController.setSceneEditing) outlineController.setSceneEditing(false); if (interactionController) interactionController.refresh(); },
      onChange: function () { workbenchChanged(); if (meshToolsController) meshToolsController.refresh(); requestRender(); }
    });
    var textureLaunch = node("texture-editor-launch");
    if (textureLaunch) listenLayout(textureLaunch, "click", function () {
      var tab = document.querySelector('.tab[data-tab="viewer"]'); if (tab) tab.click();
      if (textureToolsController && textureToolsController.openPaint) textureToolsController.openPaint();
    });
    if (window.ViewerTransplants) transplantController = window.ViewerTransplants.create({
      translate: t, labelFor: labelFor, loadLabel: function (path) { return requestModelLabels([path]).then(function () { return modelLabel(path); }); },
      context: function () {
        var targetMeshes = [], rendererIds = {};
        if (model) model.traverse(function (mesh) {
          if (!mesh.isSkinnedMesh || isViewerHelper(mesh)) return;
          var mapping = mesh.geometry && mesh.geometry.userData && mesh.geometry.userData.viewerMesh || mesh.userData && mesh.userData.viewerMesh;
          if (!mapping || !mapping.writable || mapping.graftTarget === false || rendererIds[String(mapping.renderer)]) return;
          rendererIds[String(mapping.renderer)] = true;
          targetMeshes.push({ value: String(mapping.renderer), label: mesh.name, mesh: mapping.mesh, head: mapping.headMesh === true });
        });
        return { modelId: metadata && metadata.id, editing: bodyEditingMetadata(), targetMeshes: targetMeshes,
        authoring: authoringState(), loadedPaths: loadedPaths.slice(),
        loadedVariants: loadedVariants.slice(), autoFace: loadedAutoFace, loadEpoch: generation,
        persistence: persistenceController && persistenceController.getState(),
        getMeshEdits: function () { return meshToolsController && meshToolsController.getEdits ? meshToolsController.getEdits() : null; },
        meshTools: meshToolsController && (meshToolsController.getStatus ? meshToolsController.getStatus() : meshToolsController.getState()),
        texturePending: !!(textureToolsController && textureToolsController.hasPending()),
        current: !!model && !loading && !lost && !swingSubdividing && sameSelection(loadedPaths, loadedAutoFace, loadedVariants) }; },
      pickFile: function (callback) { containViewerPicker(); config.pickFile(callback); },
      busyChanged: workbenchChanged,
      captureCheckpoint: captureViewerCheckpoint,
      restoreCheckpoint: function (target, current) { return loadViewerCheckpoint(target, current); },
      openFiles: openTransplantFiles
    });
    ensureInteractionTools();
    ["viewer-swing-garment", "viewer-swing-segments"].forEach(function (id) {
      listenLayout(node(id), "change", function () { swingMessage = null; refreshSwingSubdivision(); });
    });
    listenLayout(node("viewer-swing-save"), "click", saveSwingSubdivision);
    function pickCompanion() {
      if (paths.length >= MAX_FILES) return;
      containViewerPicker();
      try {
        config.pickFile(function (path) {
          if (destroyed) return;
          if (paths.indexOf(path) < 0) paths.push(path);
          renderFiles();
          filesChanged();
        });
        var picker = node("picker");
        if (picker && !picker.classList.contains("hidden")) focusElement(node("picker-cancel"));
      } catch (error) { restoreViewerPicker(); throw error; }
    }
    node("viewer-add").addEventListener("click", pickCompanion);
    node("viewer-add-motion").addEventListener("click", function () {
      if (!model) { pickCompanion(); return; }
      containViewerPicker();
      try {
        config.pickFile(function (path) {
          if (!destroyed) addMotion([path]).catch(function (error) { if (error.name !== "AbortError") setStatus("The motion could not be loaded.", true, error.message); });
        });
        var picker = node("picker");
        if (picker && !picker.classList.contains("hidden")) focusElement(node("picker-cancel"));
      } catch (error) { restoreViewerPicker(); throw error; }
    });
    node("viewer-load").addEventListener("click", loadSelected);
    node("viewer-clear-motion-library").addEventListener("click", function () {
      if (!model || loading || lost || workbenchBusy() || !motionLibraryPaths.length || meshDraftPending()) return;
      loadMotionLibrary([]).then(function () { importedGameMotionPaths = []; }).catch(function (error) {
        if (error.name !== "AbortError") setStatus("The motion could not be loaded.", true, error.message);
      });
    });
    node("viewer-cancel").addEventListener("click", cancelLoading);
    node("viewer-auto-face").addEventListener("change", filesChanged);
    node("viewer-high-quality").addEventListener("change", function () {
      if (qualityController) { qualityController.setEnabled(this.checked); resize(); }
      refreshQualityStatus();
    });
    node("viewer-fit").addEventListener("click", function () { fitModel(); });
    listenLayout(node("viewer-minimize"), "click", minimizeModel);
    listenLayout(node("viewer-model-restore"), "click", function () { applyMinimized(false); });
    node("viewer-expand").addEventListener("click", function () {
      if (expanded && (fullscreenWanted || fullscreenMode !== "none")) exitFullscreen(true);
      else setExpanded(!expanded);
    });
    if (node("viewer-fullscreen")) node("viewer-fullscreen").addEventListener("click", enterFullscreen);
    bindPanelResize();
    bindViewportPopover(node("viewer-view-menu"));
    bindViewportPopover(node("viewer-info"));
    bindViewportPopover(node("viewer-workspace-menu"));
    listenLayout(node("viewer-model-files"), "toggle", positionModelFilePopup);
    listenLayout(document, "pointerdown", function (event) {
      var chooser = node("viewer-model-files");
      if (chooser.open && !chooser.classList.contains("viewer-model-files-embedded") && !chooser.contains(event.target)) chooser.open = false;
    });
    document.querySelectorAll("[data-viewer-view]").forEach(function (button) {
      button.addEventListener("click", function () { setView(button.dataset.viewerView); });
    });
    node("viewer-textures").addEventListener("change", updateAppearance);
    node("viewer-wireframe").addEventListener("change", updateAppearance);
    node("viewer-shader").addEventListener("change", function () { materialPreference = this.value; updateAppearance(); });
    node("viewer-rimlight").addEventListener("change", function () {
      rimlightPreference = this.checked;
      try { window.localStorage.setItem(RIMLIGHT_KEY, String(rimlightPreference)); } catch (_) {}
      updateAppearance();
    });
    node("viewer-matcap").addEventListener("change", function () {
      matcapPreference = this.checked;
      try { window.localStorage.setItem(MATCAP_KEY, String(matcapPreference)); } catch (_) {}
      updateAppearance();
    });
    node("viewer-background").addEventListener("change", setBackground);
    node("viewer-near-clip").addEventListener("change", function () { nearClipPreference.enabled = this.checked; refreshNearClipControls(true); });
    node("viewer-near-clip-distance").addEventListener("change", function () {
      var value = Number(this.value);
      if (Number.isFinite(value) && value >= 0.001 && value <= 10) nearClipPreference.distance = value;
      refreshNearClipControls(true);
    });
    node("viewer-fov").addEventListener("input", function () {
      node("viewer-fov-value").textContent = this.value + "°";
      if (camera) { camera.fov = Number(this.value); camera.updateProjectionMatrix(); requestRender(); }
    });
    listenLayout(window, "resize", scheduleResize);
    listenLayout(window, "orientationchange", scheduleResize);
    listenLayout(window, "scroll", scheduleResize);
    ["focusin", "focusout"].forEach(function (name) {
      listenLayout(node("tab-viewer"), name, function () { if (androidViewport) scheduleResize(); });
    });
    // A press on a top viewport control holds that bar's scroll offset until
    // the press ends (see resize), then the pending offset is applied.
    listenLayout(window, "pointerdown", function (event) {
      if (event.isPrimary === false) return;
      // A primary press starts a new gesture; it also ends a press whose
      // release this page never saw. Only the main button holds the bar: a
      // right-press can lose its release to the context menu.
      var topHud = node("viewer-stage-tools-top"), held = hudPress !== null;
      hudPress = topHud && event.button === 0 && event.target instanceof Node && topHud.contains(event.target) ? event.pointerId : null;
      if (held && hudPress === null) scheduleResize();
    }, true);
    ["pointerup", "pointercancel"].forEach(function (name) {
      listenLayout(window, name, function (event) {
        if (hudPress === null || event.pointerId !== hudPress) return;
        hudPress = null; scheduleResize();
      }, true);
    });
    listenLayout(window, "blur", function () { if (hudPress !== null) { hudPress = null; scheduleResize(); } });
    if (window.visualViewport) {
      listenLayout(window.visualViewport, "resize", scheduleResize);
      listenLayout(window.visualViewport, "scroll", scheduleResize);
    }
    listenLayout(document, "fullscreenchange", fullscreenChanged);
    listenLayout(document, "webkitfullscreenchange", fullscreenChanged);
    listenLayout(window, "elichika-native-fullscreen", nativeFullscreenChanged);
    listenLayout(document, "visibilitychange", function () { if (document.hidden) pauseRender(); else { scheduleResize(); requestRender(); } });
    listenLayout(document, "keydown", function (event) {
      if (!active || destroyed || event.defaultPrevented || event.key !== "Escape") return;
      var picker = node("picker");
      if ((shortHeight || pickerHome) && picker && !picker.classList.contains("hidden")) {
        event.preventDefault(); node("picker-cancel").click(); return;
      }
      var modelFiles = node("viewer-model-files");
      if (modelFiles && modelFiles.open && !modelFiles.classList.contains("viewer-model-files-embedded")) {
        event.preventDefault(); modelFiles.open = false; focusElement(modelFiles.querySelector("summary")); return;
      }
      var workspaceMenu = node("viewer-workspace-menu");
      if (workspaceMenu && workspaceMenu.open) {
        event.preventDefault(); workspaceMenu.open = false; refreshPopoverStack(null); focusElement(workspaceMenu.querySelector("summary")); return;
      }
      var viewMenu = node("viewer-view-menu");
      if (viewMenu && viewMenu.open) {
        event.preventDefault(); viewMenu.open = false; refreshPopoverStack(null); focusElement(viewMenu.querySelector("summary")); return;
      }
      var infoMenu = node("viewer-info");
      if (infoMenu && infoMenu.open) {
        event.preventDefault(); infoMenu.open = false; infoAutoOpened = false; refreshPopoverStack(null); focusElement(infoMenu.querySelector("summary")); return;
      }
      if (fullscreenWanted || fullscreenMode !== "none") { event.preventDefault(); exitFullscreen(false); }
      else if (expanded && Date.now() - lastFullscreenExit > 200) { event.preventDefault(); setExpanded(false); }
    });
    if (window.ResizeObserver) {
      resizeObserver = new window.ResizeObserver(scheduleResize);
      resizeObserver.observe(node("viewer-stage"));
      var header = document.querySelector("body > header");
      if (header) resizeObserver.observe(header);
      var files = node("tab-viewer").querySelector(".viewer-files");
      if (files) resizeObserver.observe(files);
      node("viewer-stage").querySelectorAll("[data-viewer-hud-edge], .viewer-primary-tools, .viewer-camera-actions, .viewer-info, .viewer-screen-actions").forEach(function (hud) { resizeObserver.observe(hud); });
    }
    if (window.IntersectionObserver) {
      stageObserver = new window.IntersectionObserver(function (entries) {
        if (destroyed) return;
        entries.forEach(function (entry) {
          if (entry.target !== node("viewer-stage")) return;
          var visible = !!entry.isIntersecting && entry.intersectionRect.width > 0 && entry.intersectionRect.height > 0;
          var changed = stageVisible !== visible;
          stageVisible = visible;
          if (changed && visible) requestRender();
        });
      }, { threshold: 0 });
      stageObserver.observe(node("viewer-stage"));
    }
    window.addEventListener("pagehide", function (event) { if (!event.persisted) dispose(); });
    updateLanguage();
    if (pendingOpen) {
      var pending = pendingOpen;
      pendingOpen = null;
      Promise.resolve(open(pending.paths, pending.variants, pending.importOptions)).then(pending.resolve, pending.resolve);
    }
  }

  function updateLanguage() {
    if (!mounted) return;
    node("viewer-rimlight").parentNode.title = t("Preview lighting only; saved model materials stay unchanged.");
    node("viewer-matcap").parentNode.title = t("Preview lighting only; saved model materials stay unchanged.");
    renderFiles();
    refreshStatus();
    var expandLabel = t(expanded ? "Close expanded view" : "Expand view");
    node("viewer-expand").textContent = expandLabel;
    node("viewer-expand").title = expandLabel; node("viewer-expand").setAttribute("aria-label", expandLabel);
    refreshFullscreenButton();
    refreshMinimizeButton();
    node("viewer-panel-resizer").setAttribute("aria-label", t("Adjustment panel width"));
    node("viewer-files-resizer").setAttribute("aria-label", t("File panel width"));
    node("viewer-panel-width-reset").setAttribute("aria-label", t("Restore default layout"));
    node("viewer-panel-width-reset").title = t("Restore default layout");
    node("viewer-panel-resize-help").textContent = t("Drag to resize. Left and right arrows adjust the width; Home restores the default layout.");
    node("viewer-files-resize-help").textContent = t("Drag to resize files. Left and right arrows adjust the width; Home restores the default layout.");
    var notice = node("viewer-layout-status");
    if (notice) notice.textContent = layoutNotice ? t(layoutNotice) : "";
    if (renderer) renderer.domElement.setAttribute("aria-label", t("3D model"));
    if (metadata) showWarnings(metadata.warnings);
    showFaceStatus();
    if (rigController) rigController.updateLanguage();
    refreshMotionLibrary();
    refreshSwingSubdivision();
    if (persistenceController) persistenceController.updateLanguage();
    if (meshToolsController) meshToolsController.updateLanguage();
    if (textureToolsController) textureToolsController.updateLanguage();
    if (transplantController) transplantController.updateLanguage();
    if (accessoryController) accessoryController.updateLanguage();
    if (outlineController) outlineController.updateLanguage();
    if (interactionController) interactionController.updateLanguage();
    if (window.TexturePanelExpand) window.TexturePanelExpand.updateLanguage();
    syncPartVisibility();
    refreshMaterialStatus();
    refreshQualityStatus();
    scheduleResize();
  }

  function setVisible(value) {
    if (destroyed) return;
    active = !!value;
    if (interactionController) interactionController.refresh();
    if (!active) finishPanelDrag(true);
    document.body.classList.toggle("viewer-active-page", active);
    updatePageScrollLock();
    if (!active) {
      clearMinimizeExit(); minimizeAfterFullscreen = false; minimizeExitWait = "";
      pauseRender();
      restoreViewerPicker();
      if (node("viewer-view-menu")) node("viewer-view-menu").open = false;
      if (fullscreenWanted || fullscreenMode !== "none" || fullscreenPending) exitFullscreen(true);
      if (expanded) setExpanded(false);
      updateShortLayout(null);
      return;
    }
    window.requestAnimationFrame(function () { resize(); requestRender(); });
  }

  function open(nextPaths, nextVariants, importOptions) {
    if (!mounted) return new Promise(function (resolve) {
      if (pendingOpen) pendingOpen.resolve();
      pendingOpen = { paths: nextPaths, variants: nextVariants, importOptions: importOptions, resolve: resolve };
    });
    var unique = [];
    if (importOptions && typeof importOptions.reimport === "boolean" && node("viewer-reimport")) node("viewer-reimport").checked = importOptions.reimport;
    (Array.isArray(nextPaths) ? nextPaths : [nextPaths]).forEach(function (path) {
      if (typeof path === "string" && path.trim() && unique.indexOf(path) < 0) unique.push(path);
    });
    if (unique.length > MAX_FILES) { setStatus("Choose up to eight costume files at a time.", true); return Promise.resolve(); }
    if (loading) motionLibraryPaths = loadedMotionPaths.slice();
    paths = unique;
    if (paths.length === 1 && importOptions && ["android", "ios"].indexOf(importOptions.gamePlatform) >= 0) {
      gameSource = { path: paths[0], platform: importOptions.gamePlatform };
    } else if (gameSource && paths.indexOf(gameSource.path) < 0) {
      gameSource = null;
    }
    if (nextVariants && typeof nextVariants === "object") {
      paths.forEach(function (path, index) {
        if (Object.prototype.hasOwnProperty.call(nextVariants, index) &&
            ["primary", "unmasked"].indexOf(nextVariants[index]) >= 0) variantChoices[path] = nextVariants[index];
      });
    }
    Object.keys(variantChoices).forEach(function (path) { if (paths.indexOf(path) < 0) delete variantChoices[path]; });
    Object.keys(variantOptions).forEach(function (path) { if (paths.indexOf(path) < 0) delete variantOptions[path]; });
    renderFiles();
    return loadSelected();
  }

  async function addMotion(nextPaths, options) {
    if (!model || !rigController || loading || lost) throw new Error(t("Open a model before adding motion."));
    if (workbenchBusy() || persistenceController && persistenceController.getState().busy) throw new Error(t("Wait for model saving to finish."));
    if (meshDraftPending()) throw new Error(t("Save mesh edits before adding motion."));
    var replaceGame = options && options.replaceGame === true;
    var basePaths = motionLibraryPaths;
    var additions = (Array.isArray(nextPaths) ? nextPaths : [nextPaths]).filter(function (path) {
      return typeof path === "string" && path.trim() && basePaths.indexOf(path) < 0 && loadedPaths.indexOf(path) < 0;
    });
    var selected = basePaths.concat(additions.filter(function (path, index, all) { return all.indexOf(path) === index; }));
    if (selected.length > MAX_MOTION_FILES) {
      var limitError = new Error(t("The motion library allows at most {limit} source files. Selected: {count}.")
        .replace("{limit}", String(MAX_MOTION_FILES)).replace("{count}", String(selected.length)));
      limitError.code = "motion_source_limit"; limitError.limit = MAX_MOTION_FILES; limitError.selectedFiles = selected.length;
      throw limitError;
    }
    if (JSON.stringify(selected) === JSON.stringify(loadedMotionPaths)) return;
    await loadMotionLibrary(selected);
    if (replaceGame) importedGameMotionPaths = importedGameMotionPaths.concat(additions).filter(function (path, index, all) { return all.indexOf(path) === index; });
  }

  async function loadMotionLibrary(selected) {
    if (textureToolsController && textureToolsController.hasPending()) throw new Error(t("Apply or cancel the texture preview before changing motions."));
    if (!sameSelection(loadedPaths, loadedAutoFace, loadedVariants)) throw new Error(t("Open the selected model before adding motion."));
    var previous = { preserveMotionInputs: true, preserveTextureSession: true, pose: rigController.getState(), authoring: authoringState(),
      textureDocuments: textureToolsController && textureToolsController.captureDocuments ? textureToolsController.captureDocuments(false) : null,
      priorCompleteFace: !!(metadata && metadata.faces && metadata.faces.enabled && ["added", "already_present"].indexOf(metadata.faces.status) >= 0),
      camera: { position: camera.position.toArray(), target: controls.target.toArray(), fov: camera.fov } };
    previous.inspection = previous.pose;
    previous.allowRemovedMotion = loadedMotionPaths.some(function (path) { return selected.indexOf(path) < 0; });
    if (previous.allowRemovedMotion) previous.strictInspection = false;
    previous.expectedSourceFingerprint = metadata && metadata.editing && metadata.editing.sourceFingerprint || null;
    var oldPaths = loadedPaths.slice(), oldMotions = loadedMotionPaths.slice();
    motionLibraryPaths = selected.slice(); renderFiles();
    var completion = loadSelected(previous), motionGeneration = generation;
    var completed = await completion;
    if (generation !== motionGeneration || JSON.stringify(paths) !== JSON.stringify(oldPaths) || JSON.stringify(motionLibraryPaths) !== JSON.stringify(selected)) {
      var interrupted = new Error(t("Loading cancelled.")); interrupted.name = "AbortError"; throw interrupted;
    }
    if (!completed || JSON.stringify(loadedMotionPaths) !== JSON.stringify(selected)) {
      motionLibraryPaths = oldMotions; renderFiles(); filesChanged(); refreshMotionLibrary();
      throw previous.loadError || new Error(statusDetail || t("The motion could not be loaded."));
    }
    importedGameMotionPaths = importedGameMotionPaths.filter(function (path) { return selected.indexOf(path) >= 0; });
    refreshMotionLibrary();
  }

  function dispose() {
    if (destroyed) return;
    active = false;
    finishPanelDrag(true);
    document.body.classList.remove("viewer-active-page");
    updatePageScrollLock();
    restoreViewerPicker();
    if (node("viewer-view-menu")) node("viewer-view-menu").open = false;
    if (fullscreenWanted || fullscreenMode !== "none" || fullscreenPending) exitFullscreen(true);
    if (expanded) setExpanded(false);
    updateShortLayout(null);
    destroyed = true;
    if (interactionController) interactionController.dispose();
    if (persistenceController) persistenceController.dispose();
    if (meshToolsController) meshToolsController.dispose();
    if (textureToolsController) textureToolsController.dispose();
    if (transplantController) transplantController.dispose();
    if (accessoryController) accessoryController.dispose();
    if (outlineController) outlineController.dispose();
    generation += 1;
    if (controller) controller.abort();
    if (discardPendingPreview) discardPendingPreview();
    pauseRender();
    if (resizeFrame) window.cancelAnimationFrame(resizeFrame);
    resizeFrame = 0;
    clearFullscreenTimer();
    clearMinimizeExit();
    layoutListeners.forEach(function (remove) { remove(); }); layoutListeners = [];
    if (resizeObserver) resizeObserver.disconnect();
    if (stageObserver) stageObserver.disconnect();
    stageObserver = null;
    if (controls) controls.dispose();
    disposePreviewControllers();
    disposeObject(model);
    if (qualityController) qualityController.dispose();
    if (renderer) renderer.dispose();
    model = null;
  }

  window.ModelViewer = {
    mount: mount, open: open, addMotion: addMotion, labelFor: labelFor, setVisible: setVisible, updateLanguage: updateLanguage, dispose: dispose,
    setAndroidViewport: setAndroidViewport,
    getViewportRect: viewportRect,
    revealControl: revealControl,
    captureCheckpoint: captureViewerCheckpoint,
    restoreCheckpoint: function (target, expectedCurrent) { return loadViewerCheckpoint(target, expectedCurrent || captureViewerCheckpoint()); },
    getAuthoringState: authoringState,
    getTextureTools: function () { return textureToolsController; },
    getInteractionTools: function () { return interactionController; },
    setInteractionMode: function (mode) { return interactionController ? interactionController.setMode(mode) : false; },
    openTextureEditor: function () { if (textureToolsController && textureToolsController.openPaint) textureToolsController.openPaint(); },
    restoreAuthoringState: function (state) {
      if (!rigController || !rigController.restoreAuthoringState) throw new Error("Open the original model before loading its recipe.");
      rigController.restoreAuthoringState(state);
      var restored = restoreTextureState(state).catch(function (error) {
        // Legacy callers restore body state synchronously and may issue a newer
        // restore without awaiting texture work. Supersession is a normal no-op.
        if (error && error.name === "AbortError") return false;
        throw error;
      });
      if (persistenceController) persistenceController.refresh();
      return restored;
    },
    getEditingMetadata: function () { return metadata && metadata.editing || null; },
    projectMeshVertex: function (identity, index) { return meshToolsController && meshToolsController.projectVertex ? meshToolsController.projectVertex(identity, index) : null; },
    projectOutlineVertex: function (identity, index) { return outlineController && outlineController.projectVertex ? outlineController.projectVertex(identity, index) : null; },
    executeMeshShortcut: function (event) {
      if (textureToolsController && textureToolsController.handleShortcut && textureToolsController.handleShortcut(event)) return true;
      if (outlineController && outlineController.handleShortcut && outlineController.handleShortcut(event)) return true;
      return meshToolsController && meshToolsController.handleShortcut ? meshToolsController.handleShortcut(event) : false;
    },
    saveMeshIfPending: function () {
      var state = meshToolsController && meshToolsController.getStatus();
      if (!state || !state.canSave) return false;
      Promise.resolve(meshToolsController.save()).catch(function (error) { setStatus(error.message || "Mesh edits could not be saved.", true); });
      return true;
    },
    setMotionTimeline: function (descriptor) {
      if (!rigController || !rigController.setMotionTimeline) throw new Error(t("Open a model before adding motion."));
      var result = rigController.setMotionTimeline(descriptor);
      requestRender(); return result;
    },
    getMotionState: function () {
      return { modelId: metadata && metadata.id, visible: active, loading: loading, contextLost: lost, layout: { minimized: minimized },
        rig: rigController ? (rigController.getPlaybackState ? rigController.getPlaybackState() : rigController.getState()) : null };
    },
    getState: function () {
      var names = [];
      if (model) model.traverse(function (child) { if (child.isMesh && !isViewerHelper(child)) names.push(child.name); });
      return { paths: paths.slice(), loadedPaths: loadedPaths.slice(), motionLibraryPaths: motionLibraryPaths.slice(), loadedMotionPaths: loadedMotionPaths.slice(), loading: loading, loaded: !!model,
        autoFace: node("viewer-auto-face") ? node("viewer-auto-face").checked : true,
        loadedAutoFace: loadedAutoFace, faces: metadata && metadata.faces ? metadata.faces : null,
        archiveVariants: variantsFor(paths), loadedArchiveVariants: loadedVariants.slice(),
        visible: active, contextLost: lost, hasRenderer: !!renderer, stats: metadata ? metadata.stats : null,
        meshNames: names, trianglesRendered: renderer ? modelRenderInfo.triangles : 0,
        sourceTriangles: visibleSourceTriangles(),
        framing: framingState, renderedFrames: renderedFrames, error: statusError ? statusDetail || statusKey : "",
        modelId: metadata ? metadata.id : null,
        modelPlatform: metadata && ["android", "ios"].indexOf(metadata.model_platform) >= 0 ? metadata.model_platform : null,
        persistence: persistenceController ? persistenceController.getState() : null,
        meshTools: meshToolsController ? meshToolsController.getState() : null,
        textureTools: textureToolsController ? textureToolsController.getState() : null,
        interaction: interactionController ? interactionController.getState() : null,
        nearClip: { enabled: nearClipPreference.enabled, distance: nearClipPreference.distance, near: camera ? camera.near : null, far: camera ? camera.far : null },
        transplants: transplantController ? transplantController.getState() : null,
        accessories: accessoryController ? accessoryController.getState() : null,
        outlines: outlineController ? outlineController.getState() : null,
        quality: qualityController ? qualityController.getState() : null,
        layout: { expanded: expanded, minimized: minimized, minimizeDirection: minimizeDirection, fullscreen: fullscreenMode, fullscreenPending: !!fullscreenPending, stageVisible: stageVisible,
          compactControls: compactControls, shortHeight: shortHeight,
          viewport: layoutState.viewport, stage: layoutState.stage, safeInsets: layoutState.safeInsets },
        camera: camera ? { position: camera.position.toArray(), target: controls.target.toArray(), fov: camera.fov } : null,
        rig: rigController ? rigController.getState() : null,
        materials: materialController && materialController.getState ? materialController.getState() : null };
    },
    // Device QA only: an optional denser grid can inspect small colored details.
    // Keep the original 11x11 samples by default, and read the framebuffer once
    // rather than issuing a GPU read for each sample. No model data is changed.
    // triangles/drawTriangles count actual GPU passes; sourceTriangles excludes
    // tagged preview helpers such as the separate SIFAS outline pass.
    renderProbe: function (gridSize) {
      if (!renderer || !model || lost || minimized) return { ready: false };
      renderScene();
      renderedFrames += 1;
      var gl = renderer.getContext();
      var size = renderer.getDrawingBufferSize(new window.THREE.Vector2());
      var width = Math.floor(size.x);
      var height = Math.floor(size.y);
      var bytes = width * height * 4;
      var maximumBytes = 32 * 1024 * 1024;
      if (width < 2 || height < 2 || bytes > maximumBytes) {
        return { ready: false, reason: "Framebuffer exceeds diagnostic read limits",
          width: width, height: height, maxReadBytes: maximumBytes };
      }
      var grid = typeof gridSize === "number" && isFinite(gridSize)
        ? Math.max(1, Math.min(65, Math.floor(gridSize))) : 11;
      var pixels = new Uint8Array(bytes);
      gl.readPixels(0, 0, width, height, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
      var background = (width + 1) * 4;
      var changed = 0;
      var chromatic = 0;
      for (var row = 1; row <= grid; row += 1) {
        var y = Math.floor(height * row / (grid + 1));
        for (var column = 1; column <= grid; column += 1) {
          var x = Math.floor(width * column / (grid + 1));
          var offset = (y * width + x) * 4;
          var red = pixels[offset];
          var green = pixels[offset + 1];
          var blue = pixels[offset + 2];
          if (Math.abs(red - pixels[background]) + Math.abs(green - pixels[background + 1]) +
              Math.abs(blue - pixels[background + 2]) > 24) changed += 1;
          if (Math.max(red, green, blue) - Math.min(red, green, blue) > 64) chromatic += 1;
        }
      }
      return { ready: true, nonBackgroundSamples: changed, chromaticSamples: chromatic, samples: grid * grid,
        gridSize: grid, readPixelsCalls: 1, bytesRead: bytes,
        triangles: modelRenderInfo.triangles, sourceTriangles: visibleSourceTriangles(),
        drawTriangles: modelRenderInfo.triangles, renderedFrames: renderedFrames,
        width: width, height: height, glError: qualityController.readGLError() };
    }
  };
}());
