/* Original-bound accessory corrections; derived offsets never become body edits. */
(function (global) {
  "use strict";
  function node(id) { return document.getElementById(id); }
  function create(options) {
    var enabled = node("viewer-accessory-enabled"), strength = node("viewer-accessory-strength");
    var overlap = node("viewer-accessory-overlap"), gaps = node("viewer-accessory-close-gaps");
    var message = node("viewer-accessory-status"), retry = node("viewer-accessory-retry");
    var targets = node("viewer-accessory-targets"), targetList = node("viewer-accessory-target-list");
    var clearSelection = node("viewer-accessory-clear-selection"), targetLabel = node("viewer-accessory-target-label");
    var individual = node("viewer-accessory-individual"), defaults = node("viewer-accessory-defaults");
    var individualLabel = node("viewer-accessory-individual-label");
    if (!enabled || !strength || !overlap || !gaps || !message || !retry || !targets || !targetList || !clearSelection || !targetLabel || !individual || !defaults || !individualLabel) return null;
    var disposed = false, refreshing = false, timer = null, flight = null, wanted = null;
    var currentRig = null, lastKey = "", lastResult = null, failedKey = "", error = "", draftError = "";
    var phase = "idle", count = 0, lastNotification = "", events = [], accessories = [], targetKey = "", resetInputs = false;
    var selectedAnchors = new Set(), targetControls = new Map(), invalidNumbers = new Set();
    var numberError = "Enter a correction strength from 0 to 3 and an overlap from 0 to 1.";
    var translate = options.translate;
    function translatedMessage(value) {
      var prefix = "The accessory skin cannot be analyzed safely: ";
      return value.indexOf(prefix) === 0 ? translate(prefix.trim()) + " " + translate(value.slice(prefix.length)) : translate(value);
    }
    function snapshot() {
      return { enabled: !!(currentRig && currentRig.getAccessoryUnclip && currentRig.getAccessoryUnclip()),
        pending: phase === "pending", error: error || draftError, errorText: error || draftError ? translatedMessage(error || draftError) : "", status: phase, changed: count };
    }
    function notify() {
      var value = JSON.stringify(snapshot());
      if (value === lastNotification) return;
      lastNotification = value;
      if (options.onChange) options.onChange();
    }
    function stopTimer() { if (timer !== null) global.clearTimeout(timer); timer = null; }
    function clearPreview(rig) { if (rig && rig.setAccessoryCorrections) rig.setAccessoryCorrections([]); }
    function display(key, detail) {
      message.textContent = translatedMessage(key) + (detail ? " " + detail : "");
      message.classList.toggle("error", phase === "error");
      retry.hidden = phase !== "error";
      retry.disabled = !wanted || !!flight;
    }
    function resultDisplay() {
      if (count) display("Corrected accessory anchors", ": " + count);
      else {
        var status = lastResult && lastResult.summary && lastResult.summary.status;
        display(status === "no_scaling" ? "No resized saved body regions were found." :
          "No overlapping accessories need correction for these settings.");
      }
    }
    function overridesOf(config) {
      return new Map((config && config.overrides || []).map(function (row) { return [row.node, row]; }));
    }
    function syncTargets(config, locked, metadata, overrides) {
      var available = new Set(accessories.concat(Array.from(overrides.keys())));
      var entries = (metadata.nodes || []).filter(function (row) { return available.has(row.node); });
      var names = new Map(), key = JSON.stringify(entries.map(function (row) { return [row.node, row.name]; }));
      if (targetKey !== key) {
        entries.forEach(function (row) { names.set(row.name, (names.get(row.name) || 0) + 1); });
        var content = document.createDocumentFragment();
        clearDraft(); targetControls.clear();
        entries.forEach(function (entry) {
          var id = entry.node, name = names.get(entry.name) > 1 ? entry.name + " (" + id + ")" : entry.name;
          var row = document.createElement("li"), label = document.createElement("label");
          var choose = document.createElement("input"), value = document.createElement("input");
          choose.type = "checkbox"; choose.dataset.anchorSelection = id;
          label.append(choose, document.createTextNode(name));
          value.type = "number"; value.min = "0"; value.max = "3"; value.step = ".05"; value.inputMode = "decimal";
          value.dataset.anchorStrength = id;
          row.append(label, value); content.append(row);
          targetControls.set(id, { choose: choose, strength: value, name: name });
        });
        targetList.textContent = ""; targetList.append(content); targetKey = key;
        selectedAnchors.forEach(function (id) { if (!targetControls.has(id)) selectedAnchors.delete(id); });
      }
      targets.hidden = !config || !entries.length;
      targetLabel.textContent = translate("Accessory anchors");
      clearSelection.hidden = !selectedAnchors.size;
      clearSelection.disabled = locked;
      targetControls.forEach(function (row, id) {
        var values = Object.assign({}, config, overrides.get(id));
        row.choose.checked = selectedAnchors.has(id); row.choose.disabled = locked || !config;
        row.strength.disabled = locked || !config;
        row.strength.setAttribute("aria-label", translate("Correction strength") + ": " + row.name);
        syncNumber(row.strength, values.strength);
      });
    }
    function syncNumber(input, value) {
      input.placeholder = value === undefined ? translate("Mixed values") : "";
      if (resetInputs || document.activeElement !== input && !invalidNumbers.has(input)) input.value = value === undefined ? "" : String(value);
    }
    function syncControls(config, locked, metadata) {
      var overrides = overridesOf(config);
      syncTargets(config, locked, metadata, overrides);
      var ids = Array.from(selectedAnchors), selected = !!config && !!ids.length;
      var values = selected ? ids.map(function (id) { return Object.assign({}, config, overrides.get(id)); }) : config ? [config] : [];
      var enabledCount = values.filter(function (row) { return row.enabled !== false; }).length;
      individual.closest("label").hidden = !selected;
      individual.disabled = locked || !selected;
      individual.checked = !!values.length && enabledCount === values.length;
      individual.indeterminate = enabledCount > 0 && enabledCount < values.length;
      individualLabel.textContent = translate(ids.length > 1 ? "Correct selected accessories" : "Correct this accessory");
      defaults.hidden = !selected;
      defaults.disabled = locked || !ids.some(function (id) { return overrides.has(id); });
      [strength, overlap, gaps].forEach(function (input) { input.disabled = locked || !config; });
      if (config) {
        function common(field) { return values.every(function (row) { return row[field] === values[0][field]; }) ? values[0][field] : undefined; }
        syncNumber(strength, common("strength"));
        syncNumber(overlap, common("overlap"));
        var closeGaps = common("closeGaps");
        gaps.indeterminate = closeGaps === undefined;
        gaps.checked = closeGaps === true;
      }
      resetInputs = false;
    }
    function validResponse(value) {
      return value && Array.isArray(value.corrections) && value.summary && typeof value.summary === "object";
    }
    async function dispatch() {
      timer = null;
      if (disposed || flight || !wanted || draftError || failedKey === wanted.key || wanted.key === lastKey) return;
      var request = wanted;
      var controller = new AbortController();
      flight = { key: request.key, controller: controller };
      try {
        var response = await global.fetch("/api/viewer/edit/accessories", { method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ token: request.token, state: request.state }), signal: controller.signal });
        var data = await response.json();
        if (!response.ok || data.error) throw new Error(data.error || "Accessory correction could not be checked.");
        if (!validResponse(data)) throw new Error("The accessory preview response is invalid.");
        if (data.summary.status === "no_skin" || (data.summary.sources || []).some(function (source) { return source.status === "no_skin"; })) {
          throw new Error("This model's skinning cannot be checked safely. Turn accessory correction off to save other edits.");
        }
        if (disposed || !wanted || wanted.key !== request.key || currentRig !== request.rig) return;
        // A successful key is installed before the rig's change callback. Its
        // replacement overlay cannot recursively enqueue the same calculation.
        lastKey = request.key; lastResult = data; failedKey = ""; error = "";
        accessories = Array.isArray(data.accessories) ? data.accessories : data.corrections.map(function (row) { return row.node; });
        phase = "ready"; count = data.corrections.length;
        request.rig.setAccessoryCorrections(data.corrections);
        refresh();
      } catch (failure) {
        if (disposed || !wanted || wanted.key !== request.key || currentRig !== request.rig) return;
        lastKey = ""; lastResult = null; failedKey = request.key;
        error = String(failure.message || failure); phase = "error"; count = 0;
        clearPreview(request.rig); display(error);
      } finally {
        flight = null;
        if (!disposed) {
          retry.disabled = !wanted;
          notify();
          // Do not abort then immediately issue another parse: aborting fetch
          // does not stop UnityPy on the server. Let one request finish first.
          if (wanted && wanted.key !== lastKey && wanted.key !== failedKey && !draftError && timer === null) dispatch();
        }
      }
    }
    function refresh() {
      if (disposed || refreshing) return;
      refreshing = true;
      try {
        var context = options.context() || {}, rig = context.rig, metadata = context.editing || {};
        if (currentRig !== rig) {
          currentRig = rig || null; wanted = null; lastKey = ""; lastResult = null;
          failedKey = ""; error = ""; clearDraft(); count = 0; stopTimer();
          accessories = []; selectedAnchors.clear();
        }
        var config = rig && rig.getAccessoryUnclip && rig.getAccessoryUnclip();
        var ready = !!(context.current && !context.reviewingSaved && metadata.available && metadata.token &&
          rig && rig.getAuthoringState && rig.getState().authoringEnabled !== false);
        var locked = !ready || context.busy;
        enabled.disabled = locked; enabled.checked = !!config;
        syncControls(config, locked, metadata);
        if (!ready || !config) {
          wanted = null; stopTimer(); failedKey = ""; error = ""; draftError = ""; count = 0;
          phase = !ready ? "idle" : "off"; clearPreview(rig);
          display(!ready ? context.reviewingSaved ? "Reviewing the saved copy. Re-edit from original to continue." :
            context.current ? "Accessory correction is unavailable for this model." : "Open a model to check accessories." : "Accessory correction is off.");
          return;
        }
        var authored = rig.getAuthoringState();
        if (draftError || authored.unsupported && authored.unsupported.length) {
          wanted = null; stopTimer(); clearPreview(rig); phase = "error";
          error = draftError || authored.unsupported[0]; display(error); return;
        }
        delete authored.unsupported;
        var key = JSON.stringify([context.modelId, metadata.token, authored]);
        if (wanted && wanted.key === key) {
          if (phase === "ready") {
            // Restoring the same recipe clears the rig's derived overlay.
            // Reinstall the cached replacement without another server parse.
            if (lastResult) rig.setAccessoryCorrections(lastResult.corrections);
            resultDisplay();
          }
          else display(phase === "error" ? error : "Checking accessory clipping…");
          return;
        }
        wanted = { key: key, token: metadata.token, state: authored, rig: rig };
        error = ""; failedKey = ""; count = 0; clearPreview(rig); stopTimer();
        if (key === lastKey && lastResult) {
          phase = "ready"; count = lastResult.corrections.length;
          rig.setAccessoryCorrections(lastResult.corrections); resultDisplay();
        } else {
          phase = "pending"; display("Checking accessory clipping…");
          timer = global.setTimeout(dispatch, 300);
        }
      } finally { refreshing = false; notify(); }
    }
    function listen(target, name, callback) {
      target.addEventListener(name, callback);
      events.push(function () { target.removeEventListener(name, callback); });
    }
    function clearDraft() {
      draftError = "";
      resetInputs = true;
      invalidNumbers.forEach(function (input) { input.setCustomValidity(""); input.removeAttribute("aria-invalid"); });
      invalidNumbers.clear();
    }
    function writeOverrides(config, ids, update) {
      var overrides = overridesOf(config);
      ids.forEach(function (id) {
        var row = Object.assign({}, overrides.get(id));
        delete row.node;
        var fields = update(row);
        if (Object.keys(fields).length) overrides.set(id, Object.assign({ node: id }, fields));
        else overrides.delete(id);
      });
      currentRig.setAccessoryUnclip(Object.assign({}, config, { overrides: Array.from(overrides.values()) }));
    }
    function readInputs(event) {
      var input = event.target, anchor = input.dataset.anchorStrength;
      var saved = currentRig && currentRig.getAccessoryUnclip();
      if (!saved || input.disabled || (input !== strength && input !== overlap && input !== gaps && anchor === undefined)) return;
      var field = input === gaps ? "closeGaps" : input === overlap ? "overlap" : "strength";
      var value = input === gaps ? input.checked : Number(input.value);
      if (input !== gaps) {
        var invalid = !input.value.trim() || !isFinite(value) || value < 0 || value > Number(input.max);
        input.setCustomValidity(invalid ? translate(numberError) : "");
        if (invalid) { invalidNumbers.add(input); input.setAttribute("aria-invalid", "true"); }
        else { invalidNumbers.delete(input); input.removeAttribute("aria-invalid"); }
        draftError = invalidNumbers.size ? numberError : "";
        if (invalid) { refresh(); return; }
      }
      var ids = anchor === undefined ? Array.from(selectedAnchors) : [Number(anchor)];
      if (ids.length) writeOverrides(saved, ids, function (row) { row[field] = value; return row; });
      else currentRig.setAccessoryUnclip(Object.assign({}, saved, { [field]: value }));
      refresh();
    }
    listen(enabled, "change", function () {
      if (!currentRig || enabled.disabled) return;
      clearDraft();
      selectedAnchors.clear();
      if (enabled.checked) {
        node("viewer-accessory-card").open = true;
        strength.value = "1"; overlap.value = "0.15"; gaps.checked = false;
        currentRig.setAccessoryUnclip({ strength: 1, overlap: .15, closeGaps: false });
      } else currentRig.setAccessoryUnclip(null);
      refresh();
    });
    [strength, overlap].forEach(function (input) { listen(input, "input", readInputs); });
    listen(gaps, "change", readInputs);
    listen(targetList, "input", readInputs);
    listen(targetList, "change", function (event) {
      var input = event.target;
      if (input.dataset.anchorSelection === undefined || input.disabled) return;
      var id = Number(input.dataset.anchorSelection);
      if (input.checked) { selectedAnchors.add(id); strength.closest("details").open = true; }
      else selectedAnchors.delete(id);
      clearDraft(); refresh();
    });
    listen(clearSelection, "click", function () { selectedAnchors.clear(); clearDraft(); refresh(); });
    listen(individual, "change", function () {
      var config = currentRig && currentRig.getAccessoryUnclip();
      if (!config || !selectedAnchors.size || individual.disabled) return;
      clearDraft();
      var enable = individual.checked;
      writeOverrides(config, selectedAnchors, function (row) {
        if (enable) delete row.enabled;
        else row.enabled = false;
        return row;
      });
      refresh();
    });
    listen(defaults, "click", function () {
      var config = currentRig && currentRig.getAccessoryUnclip();
      if (!config || !selectedAnchors.size || defaults.disabled) return;
      clearDraft(); writeOverrides(config, selectedAnchors, function () { return {}; }); refresh();
    });
    listen(retry, "click", function () { failedKey = ""; error = ""; wanted = null; refresh(); });
    refresh();
    return { refresh: refresh, getState: snapshot,
      updateLanguage: function () { translate = options.translate; refresh(); },
      dispose: function () {
        if (disposed) return;
        disposed = true; stopTimer(); wanted = null;
        if (flight) flight.controller.abort();
        events.forEach(function (remove) { remove(); }); clearPreview(currentRig); currentRig = null;
      } };
  }
  global.ViewerAccessories = { create: create };
})(window);
