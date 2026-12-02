/* Original-bound accessory corrections; derived offsets never become body edits. */
(function (global) {
  "use strict";
  function node(id) { return document.getElementById(id); }
  function create(options) {
    var enabled = node("viewer-accessory-enabled"), strength = node("viewer-accessory-strength");
    var overlap = node("viewer-accessory-overlap"), gaps = node("viewer-accessory-close-gaps");
    var message = node("viewer-accessory-status"), retry = node("viewer-accessory-retry");
    var targets = node("viewer-accessory-targets"), scope = node("viewer-accessory-scope");
    var individual = node("viewer-accessory-individual"), defaults = node("viewer-accessory-defaults");
    if (!enabled || !strength || !overlap || !gaps || !message || !retry || !scope || !individual || !defaults) return null;
    var disposed = false, refreshing = false, timer = null, flight = null, wanted = null;
    var currentRig = null, lastKey = "", lastResult = null, failedKey = "", error = "", draftError = "";
    var phase = "idle", count = 0, lastNotification = "", events = [], accessories = [], scopeKey = "", resetInputs = false;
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
      if (targets) { targets.hidden = true; targets.textContent = ""; }
    }
    function resultDisplay() {
      if (count) {
        display("Corrected accessory anchors", ": " + count);
        if (targets && wanted) {
          var metadata = (options.context() || {}).editing || {};
          var names = lastResult.corrections.map(function (correction) {
            var target = (metadata.nodes || []).filter(function (entry) { return entry.node === correction.node; })[0];
            return target ? target.name : String(correction.node);
          });
          targets.textContent = translate("Affected anchors") + ": " + names.slice(0, 8).join(", ") + (names.length > 8 ? "…" : "");
          targets.hidden = false;
        }
      }
      else {
        var status = lastResult && lastResult.summary && lastResult.summary.status;
        display(status === "no_scaling" ? "No resized saved body regions were found." :
          "No overlapping accessories need correction for these settings.");
      }
    }
    function overrideFor(config) {
      var id = scope.value;
      return id && (config.overrides || []).find(function (row) { return String(row.node) === id; });
    }
    function syncControls(config, locked, metadata) {
      var overrides = config && config.overrides || [];
      var available = new Set(accessories.concat(overrides.map(function (row) { return row.node; })));
      var entries = (metadata.nodes || []).filter(function (row) { return available.has(row.node); });
      var names = new Map();
      entries.forEach(function (row) { names.set(row.name, (names.get(row.name) || 0) + 1); });
      var rows = [["", translate("All accessories (defaults)")]].concat(entries.map(function (row) {
        return [String(row.node), names.get(row.name) > 1 ? row.name + " (" + row.node + ")" : row.name];
      }));
      var key = JSON.stringify(rows);
      if (scopeKey !== key) {
        var previous = scope.value;
        scope.replaceChildren(...rows.map(function (row) { return new Option(row[1], row[0]); }));
        scope.value = rows.some(function (row) { return row[0] === previous; }) ? previous : "";
        scopeKey = key;
      }
      var selected = !!config && !!scope.value;
      var current = selected && overrideFor(config);
      var effective = Object.assign({}, config, current);
      scope.closest("label").hidden = !config || rows.length === 1;
      scope.disabled = locked || !config;
      individual.closest("label").hidden = !selected;
      individual.disabled = locked || !selected;
      individual.checked = effective.enabled !== false;
      defaults.hidden = !selected;
      defaults.disabled = locked || !current;
      [strength, overlap, gaps].forEach(function (input) { input.disabled = locked || !config || !individual.checked; });
      if (config) {
        if (resetInputs || document.activeElement !== strength) strength.value = String(effective.strength);
        if (resetInputs || document.activeElement !== overlap) overlap.value = String(effective.overlap);
        gaps.checked = effective.closeGaps;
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
          accessories = []; scope.value = "";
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
      [strength, overlap].forEach(function (input) { input.setCustomValidity(""); input.removeAttribute("aria-invalid"); });
    }
    function writeOverride(config, fields) {
      var id = Number(scope.value);
      var rows = (config.overrides || []).filter(function (row) { return row.node !== id; });
      if (Object.keys(fields).length) rows.push(Object.assign({ node: id }, fields));
      currentRig.setAccessoryUnclip(Object.assign({}, config, { overrides: rows }));
    }
    function readInputs(event) {
      var config = { strength: Number(strength.value), overlap: Number(overlap.value), closeGaps: gaps.checked };
      draftError = "";
      [[strength, config.strength, 3], [overlap, config.overlap, 1]].forEach(function (entry) {
        var invalid = !entry[0].value.trim() || !isFinite(entry[1]) || entry[1] < 0 || entry[1] > entry[2];
        var text = invalid ? "Enter a correction strength from 0 to 3 and an overlap from 0 to 1." : "";
        entry[0].setCustomValidity(translate(text));
        if (invalid) { entry[0].setAttribute("aria-invalid", "true"); draftError = text; }
        else entry[0].removeAttribute("aria-invalid");
      });
      var saved = currentRig && currentRig.getAccessoryUnclip();
      if (!draftError && saved) {
        if (scope.value) {
          var row = Object.assign({}, overrideFor(saved));
          delete row.node;
          var field = event.target === strength ? "strength" : event.target === overlap ? "overlap" : "closeGaps";
          row[field] = config[field];
          writeOverride(saved, row);
        } else currentRig.setAccessoryUnclip(Object.assign({}, saved, config));
      }
      refresh();
    }
    listen(enabled, "change", function () {
      if (!currentRig || enabled.disabled) return;
      clearDraft();
      scope.value = "";
      if (enabled.checked) {
        node("viewer-accessory-card").open = true;
        strength.value = "1"; overlap.value = "0.15"; gaps.checked = false;
        currentRig.setAccessoryUnclip({ strength: 1, overlap: .15, closeGaps: false });
      } else currentRig.setAccessoryUnclip(null);
      refresh();
    });
    [strength, overlap].forEach(function (input) { listen(input, "input", readInputs); });
    listen(gaps, "change", readInputs);
    listen(scope, "change", function () {
      if (scope.value) strength.closest("details").open = true;
      clearDraft(); refresh();
    });
    listen(individual, "change", function () {
      var config = currentRig && currentRig.getAccessoryUnclip();
      if (!config || !scope.value || individual.disabled) return;
      clearDraft();
      var row = Object.assign({}, overrideFor(config));
      delete row.node;
      if (individual.checked) delete row.enabled;
      else row.enabled = false;
      writeOverride(config, row); refresh();
    });
    listen(defaults, "click", function () {
      var config = currentRig && currentRig.getAccessoryUnclip();
      if (!config || !scope.value || defaults.disabled) return;
      clearDraft(); writeOverride(config, {}); refresh();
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
