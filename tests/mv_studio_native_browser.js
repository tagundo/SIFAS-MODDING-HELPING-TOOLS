/* Exercise the real MV Studio page with a mock native bridge, not a mock editor. */
"use strict";
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { chromium } = require("playwright");

async function testAppleRenderer(browser, url, fullProject, host) {
  const page = await browser.newPage({ viewport: { width: 800, height: 840 } });
  try {
    const imports = [];
    const bridge = ["legacy", "preferred", "composited"].includes(host);
    await page.addInitScript((host) => {
      if (host === "macos") {
        window.ElichikaDesktop = { platform: "macos", version: 1 };
        window.webkit = { messageHandlers: { elichika: { postMessage() {} } } };
        return;
      }
      let adapter;
      Object.defineProperty(window, "ElichikaPlatform", {
        get: () => adapter,
        set: (platform) => {
          adapter = Object.freeze({ ...platform, info: () => ({ ...platform.info(), platform: "ios", native: true }) });
        }
      });
      if (host === "web") return;
      const calls = window.appleNativeCalls = [];
      let phase = "idle", viewportAttached = false;
      window.appleAttachmentAllowed = host !== "composited";
      window.ElichikaOriginalMvNative = {
        postMessage(raw) {
          const request = JSON.parse(raw);
          calls.push(request);
          if (request.command === "open") phase = "ready";
          if (request.command === "viewport") {
            viewportAttached = request.viewport.visible && (host !== "composited" ||
              (request.viewport.composited === true && window.appleAttachmentAllowed));
          }
          if (request.command === "close") { viewportAttached = false; phase = "closed"; }
          if (request.command === "status" && phase === "closed") phase = "idle";
          const actions = ["status", ...(phase !== "closed" ? ["open"] : []),
            ...(phase === "ready" ? ["close", "seek", "pause", "viewport"] : [])];
          const result = { available: true, platform: "ios", region: "gl", phase, actions,
            session: phase === "ready" ? "ios-preview" : null, duration: 25, time: 0, viewportAttached,
            ...(host === "preferred" ? { preferredRenderer: "original" } : {}),
            ...(host === "composited" ? { viewportComposited: true } : {}) };
          setTimeout(() => this.onmessage({ data: JSON.stringify({ version: 1, id: request.id, ok: true, result }) }), 0);
        }
      };
    }, host);
    await page.route("**/api/mv-studio/catalog?*", (route) => {
      const query = new URL(route.request().url()).searchParams;
      assert.equal(query.get("platform"), "ios");
      return route.fulfill({ json: { region: "gl", platform: "ios", regions: [{ id: "gl", label: "Global" }],
        platforms: [{ id: "ios", label: "iOS" }], songs: [{ id: 7, title: "Apple MV", performance: "solo",
          variants: [{ id: 71, label: "Apple stage", source: "mv", pickerStageId: 5, nativeDifficultyId: 70003 }] }] } });
    });
    await page.route("**/api/mv-studio/game-stream?*", (route) => {
      const request = route.request().postDataJSON();
      imports.push(request);
      const project = { ...fullProject, stage: null, soundtrack: null,
        quality: { ...fullProject.quality, mode: 10 },
        ...(request.timelineOnly ? { webPreviewPending: true } : {}),
        source: { ...fullProject.source, platform: "ios", pickerStageId: request.pickerStageId } };
      return route.fulfill({ contentType: "application/x-ndjson", body: JSON.stringify({ type: "complete", project }) + "\n" });
    });
    await page.goto(url + "/#mv");
    if (bridge) await page.waitForFunction(() => MVStudio.getState().native?.available);
    const renderer = () => page.evaluate(() => MVStudio.getState().renderer);
    const toggle = page.locator("#mv-native-toggle");
    assert.equal(await renderer(), host === "preferred" ? "native" : "web");
    assert.equal(await toggle.isVisible(), bridge);
    if (host === "legacy" || host === "composited") await toggle.click();
    await page.locator("#mv-import-game").click();
    await page.locator("#mv-game-song option").first().waitFor({ state: "attached" });
    assert.equal(await page.locator("#mv-game-platform").inputValue(), "ios");
    await page.locator("#mv-game-deck").selectOption("1");
    await page.locator("#mv-game-load").click();
    await page.waitForFunction(() => MVStudio.getState().project?.source.platform === "ios");
    assert.deepEqual(imports, [{ region: "gl", platform: "ios", liveId: 7, assetId: 71, download: false,
      pickerStageId: 5, deck: { deckType: 1 }, ...(bridge && host !== "legacy" ? { timelineOnly: true } : {}) }]);
    assert(await page.locator("#mv-stock-view").isHidden());
    if (!bridge) return;
    if (host === "legacy" || host === "composited") {
      assert.equal(await page.evaluate(() => appleNativeCalls.some(({ command }) => command === "open")), false);
      await page.locator("#mv-native-open").click();
    }
    if (host === "composited") {
      await page.waitForFunction(() => appleNativeCalls.some(({ command }) => command === "viewport"));
      assert.equal(await page.locator("body.mv-composited-preview").count(), 0);
      await page.evaluate(() => { window.appleAttachmentAllowed = true; window.dispatchEvent(new Event("resize")); });
      // Change actual geometry to send a second viewport request.
      await page.setViewportSize({ width: 810, height: 840 });
      await page.locator("body.mv-composited-preview").waitFor();
    }
    await page.waitForFunction(() => MVStudio.getState().native?.viewportAttached);
    const launch = await page.evaluate(() => appleNativeCalls.find(({ command }) => command === "open"));
    assert.deepEqual(launch.target, { region: "gl", liveId: 7, nativeDifficultyId: 70003, pickerStageId: 5, assetId: 71 });
    assert(!Object.hasOwn(launch, "qualityMode"));
    const composited = host === "composited";
    assert.equal(await page.locator("body.mv-composited-preview").count(), Number(composited));
    const panelMenu = page.locator("#mv-panel-menu > summary");
    await panelMenu.click();
    await page.waitForFunction((composited) => MVStudio.getState().native?.viewportAttached === composited, composited);
    await panelMenu.click();
    await page.waitForFunction(() => MVStudio.getState().native?.viewportAttached);
    await page.locator("#mv-import-game").click();
    await page.waitForFunction((composited) => MVStudio.getState().native?.viewportAttached === composited, composited);
    await page.locator("#mv-game-close").click();
    await page.waitForFunction(() => MVStudio.getState().native?.viewportAttached);
    await toggle.click();
    await page.waitForFunction(() => MVStudio.getState().renderer === "web");
    assert.equal(await page.locator("body.mv-composited-preview").count(), 0);
    if (host === "preferred" || composited) {
      await page.waitForFunction(() => !MVStudio.getState().project?.webPreviewPending);
      assert.equal(imports.length, 2);
      assert.equal(imports.at(-1).previewOf, fullProject.token);
      assert.equal(imports.at(-1).timelineOnly, undefined);
      assert.equal(await page.evaluate(() => sessionStorage.getItem("elichika.mv.iosRenderer")), host === "preferred" ? "web" : null);
      assert.equal(await page.evaluate(() => sessionStorage.getItem("elichika.mv.androidRenderer")), null);
    }
  } finally {
    await page.close();
  }
}

async function run() {
  const library = fs.mkdtempSync(path.join(os.tmpdir(), "mv-native-editor-"));
  fs.mkdirSync(path.join(library, "modded"));
  fs.writeFileSync(path.join(library, "modded/original.json"), "{}");
  fs.writeFileSync(path.join(library, "modded/external-stage.json"), "{}");
  fs.writeFileSync(path.join(library, "modded/local.json"), "{}");
  fs.writeFileSync(path.join(library, "modded/song-pack.sifasmv"), "");
  fs.writeFileSync(path.join(library, "modded/timeline-pack.sifasmv"), "");
  fs.writeFileSync(path.join(library, "modded/stale-review.json"), "{}");
  fs.writeFileSync(path.join(library, "modded/replacement.pac"), "");
  const socket = net.createServer();
  await new Promise((resolve) => socket.listen(0, "127.0.0.1", resolve));
  const port = socket.address().port, url = `http://127.0.0.1:${port}`;
  await new Promise((resolve) => socket.close(resolve));
  const server = spawn(process.env.VIEWER_PYTHON || "python3",
    ["-B", "-m", "webtools", "--no-browser", "--port", String(port)],
    { cwd: path.resolve(__dirname, ".."), env: { ...process.env, SUKUSTA_DIR: library }, stdio: "ignore" });
  let browser;
  try {
    let ready = false;
    for (let attempt = 0; attempt < 100; attempt += 1) {
      try { if ((await fetch(url + "/api/tools")).ok) { ready = true; break; } } catch (_) {}
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    assert(ready, "Local editor did not start");
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE || undefined,
      headless: true, args: ["--no-sandbox"] });
    const page = await browser.newPage({ viewport: { width: 800, height: 840 } });
    const errors = [], browserPreview = [], writes = [], imports = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript(() => {
      const calls = window.nativeCalls = [];
      const controls = window.nativeControls = {};
      const actions = ["open", "close", "play", "pause", "seek", "viewport", "previewEdits"];
      const preferOriginal = new URLSearchParams(location.search).get("preferOriginal") === "1";
      let session = null, playing = false, time = 0, serial = 0, phase = "idle", viewportAttached = false;
      let qualityMode = 40, duration = 25;
      const authoredCamera = [1, 2, -5, 0, 0, 0, 1, 43];
      let cameraRequestId = 20, freeCamera = { pose: authoredCamera, active: false, completedRequestId: 0, commandResult: 0 };
      const release = (nextPhase) => {
        phase = nextPhase;
        playing = false;
        viewportAttached = false;
        if (nextPhase === "closed") session = null;
      };
      controls.loseRuntime = () => release("error");
      controls.advanceTimeline = (position) => {
        if (!playing) throw new Error("The native timeline is paused.");
        time = position;
      };
      controls.timelineViewport = () => {
        const scroll = document.querySelector("#mv-timeline-scroll");
        const bounds = scroll.getBoundingClientRect();
        const labels = scroll.querySelector(".mv-lane-label").getBoundingClientRect();
        const playhead = scroll.querySelector(".mv-playhead").getBoundingClientRect();
        const left = Math.max(bounds.left + scroll.clientLeft, labels.right);
        const right = bounds.left + scroll.clientLeft + scroll.clientWidth;
        return { leftGap: playhead.left - left, rightGap: right - playhead.right, width: right - left,
          offset: scroll.scrollLeft, range: scroll.scrollWidth - scroll.clientWidth };
      };
      window.ElichikaOriginalMvNative = {
        postMessage(raw) {
          const request = JSON.parse(raw);
          calls.push(request);
          const snapshot = () => ({ available: true, phase, session, playing, time,
            duration: controls.deferSeekReadiness ? 0 : duration,
            region: "gl", platform: "android", viewportAttached, previewEdits: [1, 2, 3, 4, 5],
            viewportComposited: controls.compositeViewport === true,
            stockCatalogAvailable: controls.stockCatalog === true,
            costumeSelection: controls.costumeSelection === true,
            ...(preferOriginal ? { preferredRenderer: "original" } : {}),
            ...(controls.reportQuality ? { qualityModes: [10, 20, 30, 40, "20", 20, 50], qualityMode,
              stageControl: qualityMode !== 40 } : {}),
            ...(controls.reportCamera ? { freeCamera } : {}),
            actions: [...actions.filter((action) => !controls.deferSeekReadiness || action !== "seek"),
              ...(window.nativeUseReload ? ["reload"] : []), ...(controls.reportCamera ? ["camera"] : [])] });
          const reply = (result, ok = true, error = "Native bridge could not acknowledge close") => setTimeout(() =>
            this.onmessage({ data: JSON.stringify({ version: 1, id: request.id, ok, result, error: ok ? undefined : error }) }), 0);
          if (request.command === "open" || request.command === "reload") {
            session = "native-" + ++serial;
            duration = request.target.liveId === 93004 ? 100 : request.target.liveId === 93000 ? 90 : 25;
            phase = controls.deferStartup ? "opening" : "ready";
            controls.finishStartup = () => { phase = "ready"; };
            playing = false;
            time = .25;
            viewportAttached = false;
            freeCamera = { pose: authoredCamera, active: false, completedRequestId: 0, commandResult: 0 };
            if (controls.reportQuality) qualityMode = controls.ignoreQuality ? 40 : request.qualityMode ?? 40;
          } else if (request.command === "close") {
            if (controls.deferClose) {
              controls.finishClose = (outcome) => {
                if (outcome === "attached") reply({ ...snapshot(), phase: "closed", viewportAttached: true });
                else { release("closed"); reply(null, false); }
              };
              return;
            }
            release("closed");
          } else if (request.command === "previewEdits" && controls.deferPreview) {
            controls.finishPreview = (valid = true) => reply(valid ? snapshot() : null);
            return;
          } else if (request.command === "status" && controls.deferStatus) {
            controls.deferStatus = false;
            controls.rejectStatus = () => reply(null, false, "The original MV engine did not respond.");
            return;
          } else if (request.command === "camera") {
            const id = ++cameraRequestId, accepted = !controls.rejectCamera;
            setTimeout(() => {
              if (request.session !== session || phase !== "ready") return;
              freeCamera = { ...(accepted ? { pose: request.pose || authoredCamera, active: request.pose !== null } : freeCamera),
                completedRequestId: id, commandResult: accepted ? 1 : -1 };
            }, 50);
            reply({ status: snapshot(), cameraRequestId: id });
            return;
          } else if (request.command === "viewport") viewportAttached = request.viewport.visible && phase === "ready";
          else if (request.command === "play") playing = true;
          else if (request.command === "pause") playing = false;
          else if (request.command === "seek") time = request.time;
          reply(snapshot());
        }
      };
    });
    const packagedSong = { name: "Mahotsukai Hajimemashita! (SIFAC 0540)", region: "gl", platform: "android",
      liveId: 93000, assetId: 9300001, pickerStageId: 1000601, nativeDifficultyId: 93000301 };
    const daringReview = process.env.SIFAC_DARING_REVIEW && JSON.parse(fs.readFileSync(process.env.SIFAC_DARING_REVIEW, "utf8"));
    const daring = { title: "Daring!! (SIFAC 0510)", liveId: 93004, assetId: 9300401, pickerStageId: 1000601, nativeDifficultyId: 93004301 };
    let pickerStages = [0, 5], deferredCatalog, installedPackage = false;
    await page.route("**/api/mv-studio/catalog?*", async (route) => {
      const query = new URL(route.request().url()).searchParams;
      assert.equal(query.get("region"), "gl");
      assert.equal(query.get("platform"), "android");
      const native = query.get("native") === "1";
      const optionalHold = native ? deferredCatalog : null;
      if (optionalHold) await optionalHold;
      const stages = native ? pickerStages : [pickerStages.at(-1)];
      const songs = [{ id: 7, title: "Test MV", variants: stages.map((pickerStageId) => ({
        id: 71, label: "Same stage", source: "mv", pickerStageId, nativeDifficultyId: 70003
      })) }];
      if (installedPackage) songs.push({ id: packagedSong.liveId, title: packagedSong.name, preferredDeckType: 1,
        variants: [{ id: packagedSong.assetId, label: "Special Stage", source: "mv", pickerStageId: packagedSong.pickerStageId,
          nativeDifficultyId: packagedSong.nativeDifficultyId }] });
      if (daringReview) songs.push({ id: daring.liveId, title: daring.title, preferredDeckType: 1,
        variants: [{ id: daring.assetId, label: "Special Stage", source: "mv", pickerStageId: daring.pickerStageId,
          nativeDifficultyId: daring.nativeDifficultyId }] });
      const response = { json: { region: "gl", platform: "android", songs,
        regions: [{ id: "gl", label: "Global" }], platforms: [{ id: "android", label: "Android" }] } };
      if (optionalHold) await route.fulfill(response).catch(() => {});
      else await route.fulfill(response);
    });
    const fullProject = {
      version: 1, duration: 25, name: "Original engine test", nativeTimeline: true, token: "a".repeat(32), warnings: [],
      source: { kind: "game", region: "gl", liveId: 7, assetId: 71, platform: "android" },
      quality: { mode: 30, values: { stage_control: true }, options: [{ key: "stage_control", label: "Stage controls", type: "boolean" }],
        modes: [[10, "Max 3D"], [20, "High 3D"], [30, "Normal 3D"], [40, "Performance 3D"], [50, "2D"]]
          .map(([id, label]) => ({ id, label, values: { stage_control: id < 40 } })) },
      stage: { glb: "/api/unused-native-browser-model.glb", name: "Stage" },
      soundtrack: { url: "/api/unused-native-browser-audio.wav" }, performers: [], assets: [], tracks: [{ id: "camera",
        kind: "camera", label: "CameraMotion/Camera1", nativeClass: "AnimationTrack",
        events: [{ id: "camera:0", label: "Shot", start: 1, duration: 4, values: {} }] },
      { id: "floor", kind: "effects", label: "StageEffect/Expert/Control/Floor", nativeClass: "CustomControlTrack",
        events: [{ id: "floor:0", label: "Floor effect", start: 8, duration: 2,
          values: { asset: "local-effect", playableClass: "CustomControlClip" } }] }]
    };
    const archives = new Map();
    archives.set("external-stage.json", {
      ...fullProject,
      assets: [{ id: "deadbeefdeadbeef", kind: "stage", label: "External stage", previewUrl: fullProject.stage.glb }],
    });
    const localProject = {
      ...fullProject, nativeTimeline: false, source: { kind: "mod" }, tracks: [{ id: "source-cue", kind: "stage",
        label: "Source stage timing", sourceFormat: "sifac-stage-program", events: [
          { id: "raw-known", label: "Raw laser", start: 10, duration: 2, values: {},
            stageSourceCue: { name: "Raw laser", kind: 2, attachment: "laser_control", index: 1 } },
          { id: "raw-unresolved", label: "Raw effect", start: 11, duration: 2, values: {},
            stageSourceCue: { name: "Raw effect", kind: 5 } },
        ] }],
    };
    let installedImport = false, rejectStockImport = false;
    await page.route("**/api/mv-studio/game-stream?*", (route) => {
      const request = route.request().postDataJSON();
      imports.push(request);
      if (request.originalBeforeMod && rejectStockImport) {
        return route.fulfill({ status: 400, json: { error: "The stock timeline is temporarily unavailable." } });
      }
      const source = { ...fullProject.source, deck: { deckType: request.deck?.deckType ?? 2, userId: null, saved: false },
        liveId: request.liveId, assetId: request.assetId,
        ...(request.liveId === packagedSong.liveId ? { registered: true } : {}),
        ...(Number.isInteger(request.pickerStageId) ? { pickerStageId: request.pickerStageId } : {}),
        ...(request.pack ? { pack: { name: "Timeline edits" } } : {}),
        ...(request.originalBeforeMod ? { originalBeforeMod: true }
          : installedImport ? { timelineKey: "modified-timeline", timelineOverride: { revision: 1 } } : {}) };
      const project = { ...fullProject, source,
        ...(request.timelineOnly ? { webPreviewPending: true, stage: null, soundtrack: null } : {}) };
      if (request.liveId === packagedSong.liveId) {
        project.duration = 90;
        project.stageReview = { schema: 1, stage: "st013", effects: [
          { id: "efx88", name: "EFX88", kind: "particle", start: 65.5, end: 69, state: "bound",
            source: "effect/efx88.efx", target: "Native display overlay", checkpoints: [
              { time: 66.8, label: "Display overlay witness", evidence: "gles3" },
            ] },
          { id: "unresolved-laser", name: "Custom laser palette", kind: "laser", start: 72, end: 74,
            state: "unresolved", note: "Needs palette binding." },
        ] };
        const pinned = request.costumes?.[1];
        project.performers = [
          { id: "member-1", position: 1, memberId: 9, label: "Nico", costumeId: pinned?.suit ?? 1000930001,
            viewStatus: pinned?.viewStatus ?? 1, suitSource: pinned ? "pinned" : "mapping", costumes: [
              { id: 1000930001, name: "Same outfit", asset: "elichika_mv_suit_93000_1" },
              { id: 400092002, name: "Same outfit", asset: "zd", viewStatus: 2 },
              { id: 1000930011, name: "Other MV costume", asset: "elichika_mv_suit_93001_1" }
            ] },
          { id: "member-2", position: 2, memberId: 1, label: "Honoka", costumeId: 400012002, viewStatus: 1, suitSource: "mapping" },
          { id: "member-3", position: 3, memberId: 2050, label: "Guest", costumeId: 50001, viewStatus: 1,
            nonPlayable: true, suitSource: "mapping", costumes: [
              { id: 50001, name: "Guest outfit" }, { id: 50002, name: "Alternate guest outfit" }
            ] }
        ];
        source.suits = project.performers.map(({ position, memberId, costumeId, viewStatus, suitSource }) =>
          ({ position, memberId, costumeId, viewStatus, suitSource }));
      }
      if (daringReview && request.liveId === daring.liveId) {
        Object.assign(project, { name: daring.title, duration: 100, stageReview: daringReview });
        source.registered = true;
      }
      return route.fulfill({ contentType: "application/x-ndjson", body: JSON.stringify({ type: "complete", project }) + "\n" });
    });
    await page.route("**/api/mv-studio/open?*", (route) => {
      const name = path.basename(route.request().postDataJSON().path);
      const project = archives.get(name) || (name === "original.json" ? fullProject : localProject);
      return route.fulfill({ json: { project } });
    });
    await page.route("**/api/mv-studio/save?*", (route) => {
      const { project } = route.request().postDataJSON();
      const name = `backup-${archives.size}.zip`;
      archives.set(name, project);
      return route.fulfill({ json: { path: path.join(library, "modded", name) } });
    });
    await page.route("**/api/unused-native-browser-*", (route) => {
      browserPreview.push(route.request().url()); return route.abort();
    });
    await page.route("**/api/mv-studio/apply-job?*", (route) => {
      writes.push(route.request().url()); return route.abort();
    });

    await page.goto(url + "/#mv");
    await page.waitForFunction(() => MVStudio.getState().native?.available);
    assert.equal(await page.evaluate(() => MVStudio.getState().renderer), "web");
    await page.locator("#mv-native-toggle").click();
    assert.equal(await page.evaluate(() => MVStudio.getState().renderer), "native");

    await page.goto(url + "/?preferOriginal=1#mv");
    await page.waitForFunction(() => MVStudio.getState().renderer === "native");
    assert.equal(await page.locator("#mv-native-toggle").getAttribute("aria-pressed"), "true");
    assert.equal(await page.evaluate(() => nativeCalls.some(({ command }) => command === "open")), false);
    const wire = await page.evaluate(() => {
      const camera = { id: "camera:0", label: "Original camera", start: 1, duration: 4, values: { keyframes: [{ fov: 40 }] } };
      const deletedCamera = { ...camera, id: "camera:1", start: 5 };
      const floor = { id: "floor:0", label: "Original effect", start: 8, duration: 2, values: { asset: "floor" } };
      const deleted = { ...floor, id: "floor:1", start: 19 };
      const clone = { ...floor, id: "floor:u2", sourceEvent: floor.id, start: 16, duration: 3 };
      const project = { editor: { originals: { [camera.id]: camera, [deletedCamera.id]: deletedCamera,
        [floor.id]: floor, [deleted.id]: deleted, [clone.id]: null } }, tracks: [
        { id: "camera", label: "CameraMotion/Camera1", nativeClass: "AnimationTrack",
          events: [{ ...camera, values: { keyframes: [{ fov: 42 }] } }] },
        { id: "floor", label: "StageEffect/Expert/Control/Floor", nativeClass: "CustomControlTrack",
          events: [{ ...floor, start: 12, duration: 1.5 }, clone] }
      ] };
      return [MVStudioNative.liveTimelineEdits(project, [1, 2, 3, 4, 5]),
        MVStudioNative.liveTimelineEdits(project, [1, 2, 3, 4])];
    });
    assert.deepEqual(wire[0], { remaining: false, edits: [
      { kind: 1, track: 1, sourceStartSeconds: 1, sourceDurationSeconds: 4, startSeconds: 0, durationSeconds: 0, value: 42 },
      { kind: 5, track: 1, sourceStartSeconds: 5, sourceDurationSeconds: 4, startSeconds: 0, durationSeconds: 0, value: 0 },
      { kind: 2, track: 2, sourceStartSeconds: 8, sourceDurationSeconds: 2, startSeconds: 12, durationSeconds: 1.5, value: 0 },
      { kind: 3, track: 2, sourceStartSeconds: 8, sourceDurationSeconds: 2, startSeconds: 16, durationSeconds: 3, value: 0 },
      { kind: 4, track: 2, sourceStartSeconds: 19, sourceDurationSeconds: 2, startSeconds: 0, durationSeconds: 0, value: 0 }
    ] });
    assert.deepEqual(wire[1], { remaining: true, edits: wire[0].edits.filter(({ kind }) => kind !== 5) });
    await page.locator("#mv-import-game").click();
    await page.waitForFunction(() => document.querySelector("#mv-game-platform")?.value === "android");
    await page.locator("#mv-game-song").selectOption("7");
    await page.locator("#mv-game-deck").selectOption("1");
    await page.evaluate(() => { nativeControls.deferStartup = true; });
    await page.locator("#mv-game-load").click();
    await page.waitForFunction(() => MVStudio.getState().project?.source.assetId === 71);
    assert.equal(imports.length, 1);
    assert.equal(imports[0].timelineOnly, true);
    assert.deepEqual(imports[0].deck, { deckType: 1 });
    assert.equal(imports[0].pickerStageId, 5);
    assert.equal(await page.evaluate(() => MVStudio.getState().project.webPreviewPending), true);
    await page.locator("#mv-native-stage").waitFor({ state: "visible" });
    assert.equal(await page.locator('#mv-native-stage option[value="0"]').count(), 1);
    assert.equal(await page.locator("#mv-native-stage").inputValue(), "5");
    await page.waitForFunction(() => MVStudio.getState().native?.phase === "opening" && nativeCalls.some((call) =>
      call.command === "viewport" && call.session === "native-1" && call.viewport.visible));
    await page.evaluate(() => { nativeControls.deferStatus = true; });
    await page.waitForFunction(() => typeof nativeControls.rejectStatus === "function");
    const beforeBackground = await page.evaluate(() => {
      const index = nativeCalls.length;
      Object.defineProperty(document, "hidden", { configurable: true, value: true });
      document.dispatchEvent(new Event("visibilitychange"));
      return index;
    });
    await page.evaluate(() => {
      nativeControls.deferStartup = false;
      nativeControls.finishStartup();
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
      nativeControls.rejectStatus();
    });
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-1" &&
      MVStudio.getState().native?.phase === "ready");
    await page.locator("#mv-native-status").getByText("Original engine ready").waitFor();
    assert(await page.evaluate((index) => nativeCalls.slice(index).every((call) =>
      call.command !== "close" && (call.command !== "viewport" || call.viewport.visible)), beforeBackground));
    assert.equal(await page.evaluate(() => MVStudio.getState().renderer), "native");
    assert.equal(await page.locator("#mv-scene canvas").count(), 0);
    await page.evaluate(() => { nativeControls.compositeViewport = true; });
    await page.locator("body.mv-composited-preview").waitFor();
    await page.locator("#mv-panel-menu > summary").click();
    const samples = await page.evaluate(() => {
      const stage = document.querySelector("#mv-scene").getBoundingClientRect();
      const menu = document.querySelector("#mv-panel-options").getBoundingClientRect();
      const left = Math.max(stage.left, menu.left), top = Math.max(stage.top, menu.top);
      const right = Math.min(stage.right, menu.right), bottom = Math.min(stage.bottom, menu.bottom);
      return { overlaps: right - left > 4 && bottom - top > 4, points: [
        [stage.left + stage.width / 4, stage.top + stage.height * .75],
        [(left + right) / 2, (top + bottom) / 2], [stage.left + 10, stage.top - 4]
      ] };
    });
    assert(samples.overlaps, "The real editor menu must overlap the scene for the composition check");
    const capture = await page.screenshot({ omitBackground: true });
    const opacity = await page.evaluate(async ({ png, points }) => {
      const image = new Image();
      image.src = `data:image/png;base64,${png}`;
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = image.width; canvas.height = image.height;
      const context = canvas.getContext("2d");
      context.drawImage(image, 0, 0);
      return points.map(([x, y]) => context.getImageData(Math.floor(x), Math.floor(y), 1, 1).data[3]);
    }, { png: capture.toString("base64"), points: samples.points });
    assert.deepEqual(opacity, [0, 255, 255], "Only the stage behind editor controls is transparent");
    await page.locator("#mv-panel-menu > summary").click();
    const beforeDialog = await page.evaluate(() => {
      document.querySelector("#mv-game-picker").showModal();
      return nativeCalls.length;
    });
    await page.waitForFunction((index) => nativeCalls.slice(index).some(({ command }) => command === "status"), beforeDialog);
    assert(await page.evaluate((index) => document.body.classList.contains("mv-composited-preview") && !nativeCalls.slice(index)
      .some(({ command, viewport }) => command === "viewport" && !viewport.visible), beforeDialog));
    await page.evaluate(() => document.querySelector("#mv-game-picker").close());
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => MVStudio.getState().playing);
    await page.locator("#mv-seek").evaluate((input) => {
      input.value = "8.25";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await page.waitForFunction(() => MVStudio.getState().time === 8.25);
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => !MVStudio.getState().playing);
    const follow = page.getByRole("button", { name: "Follow playhead" });
    assert.equal(await follow.getAttribute("id"), "mv-follow-playhead");
    assert.equal(await follow.getAttribute("aria-pressed"), "false");
    await page.locator("#mv-zoom").selectOption("96");
    const moveTimeline = async (end) => {
      await page.locator("#mv-timeline-scroll").hover();
      await page.mouse.wheel(end ? 4000 : -4000, 0);
      await page.waitForFunction((far) => {
        const view = nativeControls.timelineViewport();
        return view.range > view.width && (far ? view.offset > view.range * .9 : view.offset < view.range * .1);
      }, end);
    };
    const seekTimeline = async (position) => {
      await page.locator("#mv-seek").evaluate((input, value) => {
        input.value = String(value);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      }, position);
      await page.waitForFunction((value) => MVStudio.getState().time === value, position);
    };
    const advanceTimeline = async (position) => {
      await page.evaluate((value) => nativeControls.advanceTimeline(value), position);
      await page.waitForFunction((value) => MVStudio.getState().time === value, position);
    };
    const visiblePlayhead = () => page.waitForFunction(() => {
      const { leftGap, rightGap } = nativeControls.timelineViewport();
      return Math.min(leftGap, rightGap) >= 0;
    });

    await moveTimeline(true);
    const offOffset = await page.evaluate(() => nativeControls.timelineViewport().offset);
    await seekTimeline(2);
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => MVStudio.getState().playing);
    await advanceTimeline(3);
    const disabledView = await page.evaluate(() => nativeControls.timelineViewport());
    assert(disabledView.leftGap < 0 && Math.abs(disabledView.offset - offOffset) < 1,
      "Seeking and playback leave a manual scroll alone when follow is off");
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => !MVStudio.getState().playing);

    await follow.click();
    assert.equal(await follow.getAttribute("aria-pressed"), "true");
    await moveTimeline(true);
    await seekTimeline(4);
    await visiblePlayhead();
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => MVStudio.getState().playing);
    await advanceTimeline(18);
    await page.waitForFunction(() => {
      const { leftGap, rightGap, width } = nativeControls.timelineViewport();
      return Math.min(leftGap, rightGap) > Math.min(8, width * .02);
    });

    await moveTimeline(false);
    await advanceTimeline(19);
    assert((await page.evaluate(() => nativeControls.timelineViewport())).rightGap < 0,
      "Manual horizontal scrolling suspends following during playback");
    await seekTimeline(20);
    await visiblePlayhead();
    await moveTimeline(false);
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => !MVStudio.getState().playing);
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => MVStudio.getState().playing);
    await advanceTimeline(21);
    await visiblePlayhead();
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => !MVStudio.getState().playing);
    await page.locator("#mv-zoom").selectOption("fit");
    await seekTimeline(8.25);

    assert(await page.locator("#mv-native-camera-controls").isHidden());
    const beforeCamera = await page.evaluate(() => MVStudio.getState());
    await page.evaluate(() => { nativeControls.reportCamera = true; });
    const gameCameraButton = page.locator("#mv-native-camera-game"), freeCameraButton = page.locator("#mv-native-camera-free");
    const lens = page.locator("#mv-native-camera-fov"), resetView = page.locator("#mv-native-camera-reset");
    await gameCameraButton.waitFor();
    assert.equal(await gameCameraButton.getAttribute("aria-pressed"), "true");
    assert(await lens.isDisabled());
    const gameViewport = await page.locator("#mv-scene").boundingBox();
    await freeCameraButton.click();
    await page.waitForFunction(() => MVStudio.getState().native.freeCamera?.active);
    assert.equal(await freeCameraButton.getAttribute("aria-pressed"), "true");
    assert.equal(await lens.inputValue(), "43");
    const startupCamera = await page.evaluate(() => MVStudio.getState().native.freeCamera);
    assert.deepEqual(startupCamera.pose, [1, 2, -5, 0, 0, 0, 1, 43]);
    const viewport = await page.locator("#mv-scene").boundingBox();
    assert.deepEqual(viewport, gameViewport, "The free camera tools should not push or resize the preview");
    await page.mouse.move(viewport.x + viewport.width / 2, viewport.y + viewport.height / 2);
    await page.mouse.down();
    await page.mouse.move(viewport.x + viewport.width / 2 + 37, viewport.y + viewport.height / 2 - 13, { steps: 5 });
    await page.mouse.up();
    await page.waitForFunction((id) => MVStudio.getState().native.freeCamera?.completedRequestId > id &&
      Math.abs(MVStudio.getState().native.freeCamera.pose[4]) > .075, startupCamera.completedRequestId);
    const orbitCamera = await page.evaluate(() => MVStudio.getState().native.freeCamera);
    assert.notDeepEqual(orbitCamera.pose.slice(0, 3), startupCamera.pose.slice(0, 3));
    assert.equal(orbitCamera.pose[7], startupCamera.pose[7]);
    await page.mouse.down({ button: "right" });
    await page.mouse.move(viewport.x + viewport.width / 2 + 50, viewport.y + viewport.height / 2 - 20);
    await page.mouse.up({ button: "right" });
    await page.waitForFunction((id) => MVStudio.getState().native.freeCamera?.completedRequestId > id, orbitCamera.completedRequestId);
    const panCamera = await page.evaluate(() => MVStudio.getState().native.freeCamera);
    assert.notDeepEqual(panCamera.pose.slice(0, 3), orbitCamera.pose.slice(0, 3));
    assert.deepEqual(panCamera.pose.slice(3), orbitCamera.pose.slice(3));
    await page.mouse.wheel(0, -80);
    await page.waitForFunction((id) => MVStudio.getState().native.freeCamera?.completedRequestId > id, panCamera.completedRequestId);
    const dollyCamera = await page.evaluate(() => MVStudio.getState().native.freeCamera);
    assert.notDeepEqual(dollyCamera.pose.slice(0, 3), panCamera.pose.slice(0, 3));
    assert.deepEqual(dollyCamera.pose.slice(3), panCamera.pose.slice(3));
    await lens.press("End");
    await page.waitForFunction((id) => MVStudio.getState().native.freeCamera?.completedRequestId > id &&
      MVStudio.getState().native.freeCamera.pose[7] === 120, dollyCamera.completedRequestId);
    assert.equal(await page.locator("#mv-native-camera-fov-value").textContent(), "120°");
    const zoomedCamera = await page.evaluate(() => MVStudio.getState().native.freeCamera);
    await resetView.click();
    await page.waitForFunction(({ id, pose }) => {
      const camera = MVStudio.getState().native.freeCamera;
      return camera?.active && camera.completedRequestId > id && camera.pose.every((value, index) => value === pose[index]);
    }, { id: zoomedCamera.completedRequestId, pose: startupCamera.pose });
    await page.setViewportSize({ width: 360, height: 840 });
    assert(await page.locator("#mv-native-camera-controls").evaluate((toolbar) => {
      const { left, right } = toolbar.getBoundingClientRect();
      return left >= 0 && right <= document.documentElement.clientWidth && toolbar.scrollWidth <= toolbar.clientWidth;
    }), "The camera toolbar should fit a narrow screen");
    await page.setViewportSize({ width: 800, height: 840 });
    await gameCameraButton.click();
    await page.waitForFunction(() => MVStudio.getState().native.freeCamera?.active === false && nativeCalls.some((call) =>
      call.command === "camera" && call.session === "native-1" && call.pose === null));
    assert.equal(await gameCameraButton.getAttribute("aria-pressed"), "true");
    assert(await lens.isDisabled());
    await page.evaluate(() => { nativeControls.rejectCamera = true; });
    await freeCameraButton.click();
    await page.waitForFunction(() => MVStudio.getState().native.freeCamera?.commandResult === -1 &&
      document.querySelector("#mv-camera-mode").value === "live");
    const afterCamera = await page.evaluate(() => MVStudio.getState());
    assert.deepEqual(afterCamera.project, beforeCamera.project);
    assert.deepEqual(afterCamera.history, beforeCamera.history);
    assert.equal(afterCamera.time, beforeCamera.time);
    await page.evaluate(() => { nativeControls.reportCamera = false; });
    await page.locator('.mv-clip[data-event="floor:0"]').click();
    await page.waitForFunction(() => MVStudio.getState().time === 8);
    await page.locator("#mv-seek").evaluate((input) => {
      input.value = "10";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await page.waitForFunction(() => MVStudio.getState().time === 10);
    await page.locator("#mv-event-header .mv-add-event").click();
    await page.waitForFunction(() => nativeCalls.some((call) => call.command === "previewEdits"
      && call.session === "native-1" && call.edits[0]?.kind === 3 && call.edits[0]?.startSeconds === 10));
    await page.locator("#mv-undo").click();
    await page.waitForFunction(() => nativeCalls.some((call) => call.command === "previewEdits"
      && call.session === "native-1" && call.edits.length === 0));
    await page.evaluate(() => { nativeControls.deferPreview = true; });
    await page.locator('.mv-clip[data-event="floor:0"]').click();
    await page.locator("#mv-delete-clip").click();
    await page.waitForFunction(() => typeof nativeControls.finishPreview === "function" && nativeCalls.some((call) =>
      call.command === "previewEdits" && call.session === "native-1" && call.edits[0]?.kind === 4
        && call.edits[0]?.sourceStartSeconds === 8));
    await page.locator("#mv-undo").click();
    await page.evaluate(() => { nativeControls.deferPreview = false; nativeControls.finishPreview(false); });
    await page.waitForFunction(() => nativeCalls.filter((call) => call.command === "previewEdits"
      && call.session === "native-1" && call.edits.length === 0).length === 2);
    assert(!(await page.locator("#mv-native-status").textContent()).includes("preview updated"),
      "An empty success payload did not prove that the deletion was previewed");
    await page.locator('.mv-clip[data-event="camera:0"]').click();
    await page.locator("#mv-delete-clip").click();
    await page.waitForFunction(() => nativeCalls.some((call) => call.command === "previewEdits"
      && call.session === "native-1" && call.edits.some(({ kind }) => kind === 5)));
    const cameraDeletion = await page.evaluate(() => nativeCalls.find((call) => call.command === "previewEdits"
      && call.session === "native-1" && call.edits.some(({ kind }) => kind === 5)));
    assert.deepEqual(cameraDeletion.edits, [
      { kind: 5, track: 1, sourceStartSeconds: 1, sourceDurationSeconds: 4, startSeconds: 0, durationSeconds: 0, value: 0 }
    ]);
    await page.locator("#mv-undo").click();
    await page.waitForFunction((id) => nativeCalls.slice(nativeCalls.findIndex((call) => call.id === id) + 1)
      .some((call) => call.command === "previewEdits" && call.session === "native-1" && call.edits.length === 0), cameraDeletion.id);
    await page.locator('.mv-clip[data-event="camera:0"]').waitFor();
    await page.locator("#mv-native-apply").click();
    assert(await page.locator("#mv-panel-apply").evaluate((element) => element.open));
    await page.locator("#mv-native-open").click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-2");
    await page.evaluate(() => { window.nativeUseReload = true; nativeControls.reportQuality = true; });
    await page.waitForFunction(() => MVStudio.getState().native?.qualityMode === 40 && MVStudio.getState().native?.actions.includes("reload"));
    assert.deepEqual(await page.evaluate(() => MVStudio.getState().native.qualityModes), [10, 20, 30, 40]);
    await page.locator("#mv-quality summary").click();
    await page.locator("#mv-quality-mode").selectOption("40");
    await page.getByText("Stage controls are disabled in the original MV.").waitFor();
    await page.locator("#mv-quality-mode").selectOption("50");
    assert(await page.locator("#mv-native-open").isDisabled());
    await page.getByText("Choose a supported 3D preset in MV quality settings.").waitFor();
    await page.locator("#mv-quality-mode").selectOption("20");
    await page.getByText("Reopen the original MV to use the selected quality preset.").waitFor();
    await page.locator("#mv-quality summary").click();
    await page.locator("#mv-native-open").click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-3");
    await page.getByText("Original MV quality: High 3D").waitFor();
    await page.locator('.tab[data-tab="viewer"]').click();
    await page.waitForFunction(() => window.nativeCalls.some((call) =>
      call.command === "viewport" && call.session === "native-3" && !call.viewport.visible));
    assert.equal(await page.locator("body.mv-composited-preview").count(), 0);
    const calls = await page.evaluate(() => window.nativeCalls);
    const launches = calls.filter(({ command }) => command === "open");
    assert.equal(launches.length, 2);
    assert(launches.every((request) => !Object.hasOwn(request, "qualityMode")), "Legacy native receivers keep the existing envelope");
    assert.deepEqual(launches.map(({ target }) => target), Array.from({ length: 2 }, () =>
      ({ region: "gl", liveId: 7, nativeDifficultyId: 70003, pickerStageId: 5, assetId: 71, deckType: 1 })));
    assert(calls.some(({ command, session, time }) => command === "seek" && session === "native-1" && time === 8.25));
    assert(calls.some(({ command, viewport }) => command === "viewport" && viewport.visible &&
      viewport.width > 0 && viewport.width <= viewport.viewportWidth));
    assert(calls.some(({ command, session }) => command === "close" && session === "native-1"));
    assert(calls.some(({ command, session, target, qualityMode }) =>
      command === "reload" && session === "native-2" && target.pickerStageId === 5 && qualityMode === 20 && !Object.hasOwn(target, "qualityMode")));
    assert(!calls.some(({ command, session }) => command === "close" && session === "native-2"));
    assert.deepEqual({ errors, browserPreview, writes }, { errors: [], browserPreview: [], writes: [] });

    await page.locator('.tab[data-tab="mv"]').click();
    await page.locator('.mv-clip[data-event="floor:0"]').click();
    await page.evaluate(() => { nativeControls.deferClose = true; nativeControls.deferPreview = true; nativeControls.finishPreview = null; });
    await page.locator("#mv-delete-clip").click();
    await page.waitForFunction(() => typeof nativeControls.finishPreview === "function");
    const edited = await page.evaluate(() => MVStudio.getState());
    await page.locator("#mv-native-toggle").click();
    await page.locator("#mv-native-status").getByText("Closing original engine…").waitFor();
    const closing = await page.evaluate(() => ({ state: MVStudio.getState(), calls: nativeCalls.slice() }));
    assert.equal(closing.state.renderer, "native");
    assert.deepEqual(closing.state.project, edited.project);
    assert(!closing.calls.some(({ command, session }) => command === "close" && session === "native-3"),
      "Close waited behind the actual in-flight editor command");
    await page.evaluate(() => { nativeControls.deferPreview = false; nativeControls.finishPreview(); });
    await page.waitForFunction(() => typeof nativeControls.finishClose === "function");
    await page.evaluate(() => { nativeControls.finishClose("attached"); nativeControls.finishClose = null; });
    await page.getByText("The original engine has not confirmed that it closed.").waitFor();
    const closeRequests = await page.evaluate((index) => nativeCalls.slice(index).map(({ command }) => command), closing.calls.length);
    assert.deepEqual(closeRequests.slice(0, 2), ["close", "status"]);
    assert(!closeRequests.includes("pause"));
    assert.equal(await page.evaluate(() => MVStudio.getState().renderer), "native");
    assert.equal(await page.locator("#mv-scene canvas").count(), 0);
    assert.deepEqual(browserPreview, []);

    await page.evaluate(() => nativeControls.loseRuntime());
    await page.getByText("The original MV session ended. Your timeline edits are still here.").waitFor({ timeout: 5000 }).catch(async (error) => {
      const details = await page.evaluate(() => ({ status: MVStudio.getState().native,
        notice: document.getElementById("mv-native-status").textContent, last: nativeCalls.slice(-8).map(({ command }) => command) }));
      throw new Error(`Expected the runtime loss notice: ${JSON.stringify(details)}`, { cause: error });
    });
    const afterLoss = await page.evaluate(() => MVStudio.getState());
    assert.equal(afterLoss.renderer, "native");
    assert.deepEqual(afterLoss.project, edited.project);
    assert.deepEqual(afterLoss.history, edited.history);
    await page.evaluate(() => { nativeControls.ignoreQuality = true; });
    await page.locator("#mv-native-open").click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-4");
    await page.getByText("Reopen the original MV to use the selected quality preset.").waitFor();
    assert(await page.evaluate(() => nativeCalls.some((request) => request.command === "open"
      && request.qualityMode === 20 && !Object.hasOwn(request.target, "qualityMode"))));
    await page.evaluate(() => { window.nativeUseReload = false; nativeControls.ignoreQuality = false; });
    await page.waitForFunction(() => !MVStudio.getState().native?.actions.includes("reload"));
    await page.locator("#mv-native-open").click();
    await page.waitForFunction(() => typeof nativeControls.finishClose === "function");
    assert.equal(await page.evaluate(() => nativeCalls.filter(({ command }) => command === "open").length), 3);
    await page.evaluate(() => { nativeControls.finishClose("closed"); nativeControls.finishClose = null; });
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-5");
    await page.getByText("Original MV quality: High 3D").waitFor();
    await page.locator("#mv-native-toggle").click();
    await page.waitForFunction(() => typeof nativeControls.finishClose === "function");
    assert.equal(await page.evaluate(() => MVStudio.getState().renderer), "native");
    await page.evaluate(() => nativeControls.finishClose("closed"));
    await page.waitForFunction(() => MVStudio.getState().renderer === "web");
    await page.waitForFunction(() => MVStudio.getState().project?.stage?.glb);
    assert.equal(imports.length, 2);
    assert.equal(imports[1].previewOf, fullProject.token);
    assert.equal(imports[1].pickerStageId, 5);
    assert.equal(imports[1].timelineOnly, undefined);
    assert.equal(imports[1].download, false, "Ordinary Web hydration preserves the original download choice");
    const restored = await page.evaluate(() => MVStudio.getState());
    assert.deepEqual(restored.project.tracks, edited.project.tracks);
    assert.deepEqual(restored.project.editor, edited.project.editor);
    assert.deepEqual(restored.project.quality, edited.project.quality);
    assert.equal(restored.project.stage.glb, fullProject.stage.glb);
    assert.equal(restored.project.soundtrack.url, fullProject.soundtrack.url);
    assert.equal(restored.project.webPreviewPending, undefined);
    assert.deepEqual(restored.history, edited.history);
    assert.deepEqual({ errors, writes }, { errors: [], writes: [] });
    await page.locator('.tab[data-tab="viewer"]').click();
    await page.locator('.tab[data-tab="mv"]').click();
    assert.equal(await page.evaluate(() => MVStudio.getState().renderer), "web");
    await page.reload();
    await page.waitForFunction(() => MVStudio.getState().native?.preferredRenderer === "original");
    assert.equal(await page.evaluate(() => MVStudio.getState().renderer), "web");
    assert.equal(await follow.getAttribute("aria-pressed"), "true", "The follow preference survives reload");
    const openDraft = async (name) => {
      await page.locator("#mv-open").click();
      await page.locator("#picker-entries li").filter({ hasText: name }).click();
    };
    await openDraft("external-stage.json");
    await page.waitForFunction(() => MVStudio.getState().project?.assets[0]?.label === "External stage");
    await page.locator("#mv-native-toggle").click();
    await page.getByText("Use Web preview to play the imported media in this project.").waitFor();
    assert(await page.locator("#mv-native-open").isHidden());
    assert.equal(await page.evaluate(() => nativeCalls.some(({ command }) => command === "open")), false);
    await page.locator("#mv-native-toggle").click();
    await openDraft("original.json");
    await page.waitForFunction(() => MVStudio.getState().project?.source.kind === "game");
    assert(await page.locator("#mv-stage-review").isHidden());
    assert.equal(await page.evaluate(() => nativeCalls.some(({ command }) => command === "open")), false);
    await page.locator("#mv-native-toggle").click();
    await page.locator("#mv-native-open").waitFor();

    let releaseCatalog;
    deferredCatalog = new Promise((resolve) => { releaseCatalog = resolve; });
    const started = page.waitForRequest((request) => request.url().includes("/api/mv-studio/catalog?")
      && new URL(request.url()).searchParams.get("native") === "1");
    await openDraft("original.json");
    await started;
    await openDraft("local.json");
    await page.waitForFunction(() => MVStudio.getState().project?.source.kind === "mod");
    const stageReview = page.locator("#mv-stage-review");
    await stageReview.locator("summary").click();
    await stageReview.getByText("Read from source", { exact: false }).waitFor();
    await stageReview.getByText("Binding unresolved", { exact: false }).waitFor();
    await stageReview.getByText("Install a prepared MV package", { exact: false }).waitFor();
    assert.equal(await stageReview.getByRole("button").count(), 0);
    await stageReview.locator("summary").click();
    assert(await page.locator("#mv-stock-view").isHidden());
    deferredCatalog = null;
    releaseCatalog();
    assert.equal(await page.evaluate(() => nativeCalls.some(({ command }) => command === "open")), false);

    await openDraft("original.json");
    await page.locator("#mv-native-stage").waitFor({ state: "visible" });
    assert(await page.locator("#mv-native-open").isDisabled(), "An ambiguous old draft needs an explicit stage selection");
    assert.equal(await page.evaluate(() => nativeCalls.some(({ command }) => command === "open")), false);
    await page.locator("#mv-native-stage").selectOption("5");
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-1");
    assert.deepEqual(await page.evaluate(() => nativeCalls.filter(({ command }) => command === "open").map(({ target }) => target)), [
      { region: "gl", liveId: 7, nativeDifficultyId: 70003, pickerStageId: 5, assetId: 71, deckType: 2 }
    ]);
    await page.evaluate(() => { nativeControls.stockCatalog = true; });
    installedImport = true;
    await page.locator("#mv-import-game").click();
    await page.locator("#mv-game-song").selectOption("7");
    await page.locator("#mv-game-deck").selectOption("2");
    await page.locator("#mv-game-download").check();
    await page.locator("#mv-game-load").click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-2");
    assert.equal(imports.at(-1).download, true);
    await page.locator('.mv-clip[data-event="floor:0"]').click();
    await page.locator("#mv-delete-clip").click();
    const beforeComparison = await page.evaluate(() => MVStudio.getState().project);
    rejectStockImport = true;
    await page.getByRole("button", { name: "Open pre-mod MV" }).click();
    await page.getByText("The stock timeline is temporarily unavailable.").waitFor();
    assert.deepEqual(await page.evaluate(() => MVStudio.getState().project), beforeComparison);
    assert.equal(imports.at(-1).download, true);
    rejectStockImport = false;
    await page.getByRole("button", { name: "Open pre-mod MV" }).click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-3");
    assert.deepEqual(archives.get("backup-1.zip"), beforeComparison);
    assert.equal(imports.at(-1).originalBeforeMod, true);
    assert.equal(imports.at(-1).download, true, "A failed comparison must keep the current import's download choice");
    assert.deepEqual(imports.at(-1).deck, { deckType: 1 });
    await page.getByRole("heading", { name: /Before modding/ }).waitFor();
    await page.locator('.mv-clip[data-event="floor:0"]').waitFor();
    assert(await page.evaluate(() => nativeCalls.some(({ command, target }) => command === "open" && target.stockCatalog === true)));
    await page.getByRole("button", { name: "Return to saved edits" }).click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-4");
    assert.deepEqual(await page.evaluate(() => MVStudio.getState().project), beforeComparison);
    await page.getByRole("button", { name: "Open pre-mod MV" }).click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-5");
    assert.equal(imports.at(-1).download, true, "Returning to the saved draft must restore its picker download choice");
    assert.deepEqual(writes, []);
    console.log("PASS: automatic original open, playhead follow, native free camera, and pre-mod draft recovery");

    const packageRequests = [];
    const { name, region, platform, liveId, assetId, pickerStageId, nativeDifficultyId } = packagedSong;
    await page.route("**/api/mv-studio/open?*", (route) => {
      const request = route.request().postDataJSON(), name = path.basename(request.path);
      if (!name.endsWith(".sifasmv")) return route.fallback();
      packageRequests.push(request);
      const json = name === "timeline-pack.sifasmv" ? { timelinePack: true }
        : request.installSongPack ? { job_id: "song-pack-test" } : { songPack: packagedSong, reviewToken: "reviewed-pack" };
      return route.fulfill({ json });
    });
    let failedInstall = true;
    await page.route("**/api/jobs/song-pack-test/events", (route) => {
      if (!failedInstall) installedPackage = true;
      const items = [{ type: "installed-mv", installedMv: packagedSong },
        failedInstall ? { type: "done", status: "error", summary: "The game server could not restart." }
          : { type: "done", status: "done" }];
      return route.fulfill({ contentType: "text/event-stream", body: items.map((item) => `data: ${JSON.stringify(item)}\n\n`).join("") });
    });
    const previousProject = await page.evaluate(() => MVStudio.getState().project);
    const previousImports = imports.length;
    const confirmation = page.getByRole("dialog", { name: "Install MV?" });
    const confirmInstall = confirmation.getByRole("button", { name: "Install MV" });
    await page.locator("#mv-open").click();
    assert((await page.locator("#picker-device-input").getAttribute("accept")).split(",").includes(".sifasmv"));
    await page.locator("#picker-entries li").filter({ hasText: "song-pack.sifasmv" }).click();
    await confirmation.getByText(name).waitFor();
    await confirmation.getByRole("button", { name: "Cancel" }).click();
    assert.deepEqual(packageRequests, [{ path: path.join(library, "modded/song-pack.sifasmv") }]);
    assert.equal(imports.length, previousImports);
    assert.deepEqual(await page.evaluate(() => MVStudio.getState().project), previousProject);

    await openDraft("song-pack.sifasmv");
    await confirmInstall.click();
    await page.getByText("The game server could not restart.").waitFor();
    assert.equal(imports.length, previousImports, "A receipt before unsuccessful completion must not start playback");
    assert.deepEqual(await page.evaluate(() => MVStudio.getState().project), previousProject);

    failedInstall = false;
    await openDraft("song-pack.sifasmv");
    await confirmInstall.click();
    await page.waitForFunction((id) => nativeCalls.some(({ command, target }) => command === "open" && target.liveId === id), liveId);
    const nativeOpen = await page.evaluate(() => nativeCalls.filter(({ command }) => command === "open").at(-1).target);
    assert.deepEqual(nativeOpen, { region, liveId, assetId, nativeDifficultyId, pickerStageId, deckType: 1 });
    assert.deepEqual(packageRequests.at(-1), { path: path.join(library, "modded/song-pack.sifasmv"),
      installSongPack: true, reviewToken: "reviewed-pack" });
    assert.deepEqual(imports.at(-1), { region, platform, liveId, assetId,
      pickerStageId, download: false, deck: { deckType: 1 }, timelineOnly: true });

    await page.locator("#mv-native-toggle").click();
    await page.waitForFunction(() => MVStudio.getState().renderer === "web" && !!MVStudio.getState().project.stage?.glb);
    assert.deepEqual(imports.at(-1), { region, platform, liveId, assetId, pickerStageId,
      deck: { deckType: 1 }, costumes: {}, download: true, previewOf: fullProject.token });

    await stageReview.locator("summary").click();
    await stageReview.getByText("Source stage st013").waitFor();
    await stageReview.getByText("Bound for original playback", { exact: false }).waitFor();
    await stageReview.getByText("GLES3 test draw").waitFor();
    await stageReview.getByText("Select a cue time to open the original engine and jump to it.").waitFor();
    const witness = stageReview.getByRole("button", { name: "Display overlay witness · Jump to 1:06.80 in the original engine" });
    await page.evaluate(() => { nativeControls.deferStartup = true; });
    await witness.click();
    await page.waitForFunction(() => MVStudio.getState().native?.phase === "opening");
    assert(await witness.isDisabled());
    assert.equal(await page.evaluate(() => nativeCalls.some(({ command, time }) => command === "seek" && time === 66.8)), false);
    await page.evaluate(() => {
      nativeControls.deferSeekReadiness = true;
      nativeControls.deferStartup = false;
      nativeControls.finishStartup();
    });
    await page.waitForFunction(() => {
      const { native } = MVStudio.getState();
      return native?.phase === "ready" && native.duration === 0 && !native.actions.includes("seek");
    });
    await stageReview.getByText("Wait for the original-engine controls before jumping.").waitFor();
    assert(await witness.isDisabled());
    assert.equal(await page.evaluate(() => nativeCalls.some(({ command, time }) => command === "seek" && time === 66.8)), false);
    await page.evaluate(() => { nativeControls.deferSeekReadiness = false; });
    await page.waitForFunction(() => MVStudio.getState().renderer === "native" && MVStudio.getState().time === 66.8);
    assert.equal(await page.evaluate(() => MVStudio.getState().playing), false);
    const cueSeek = (start) => page.evaluate((start) => nativeCalls.filter(({ command, time }) => command === "seek" && time === start), start);
    assert.equal((await cueSeek(66.8)).length, 1);
    const playingSession = await page.evaluate(() => MVStudio.getState().native.session);
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => MVStudio.getState().playing);
    await stageReview.getByRole("button", { name: "Jump to 1:05.50 in the original engine" }).click();
    await page.waitForFunction(() => MVStudio.getState().playing && MVStudio.getState().time === 65.5);
    assert.equal((await cueSeek(65.5)).length, 1);
    assert.equal(await page.evaluate(() => MVStudio.getState().native.session), playingSession);
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => !MVStudio.getState().playing);
    await stageReview.locator("summary").click();
    if (!(await page.locator("#mv-performers[open]").count())) await page.locator("#mv-performers summary").click();
    const outfit = page.locator("#mv-performer-costume");
    assert.deepEqual(await outfit.locator("option").allTextContents(), [
      "Same outfit (1000930001 · MV lighting)", "Same outfit (400092002 · View status 2)",
    ]);
    const importsWithNoSupport = imports.length;
    await outfit.selectOption("1");
    await page.getByText("Use Web preview to change costumes on this device.").waitFor();
    assert.equal(await outfit.inputValue(), "0");
    assert.equal(imports.length, importsWithNoSupport);

    await page.evaluate(() => { nativeControls.costumeSelection = true; });
    await page.waitForFunction(() => MVStudio.getState().native?.costumeSelection);
    const performer = page.locator("#mv-performer");
    await performer.selectOption("member-3");
    await outfit.selectOption("1");
    await page.getByText("Use Web preview to change this performer's costume.").waitFor();
    assert.equal(await outfit.inputValue(), "0");
    assert.equal(imports.length, importsWithNoSupport);
    await performer.selectOption("member-1");
    await page.locator('.mv-clip[data-event="floor:0"]').click();
    await page.locator("#mv-delete-clip").click();
    await page.locator("#mv-seek").evaluate((input) => {
      input.value = 6;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await page.waitForFunction(() => MVStudio.getState().time === 6);
    const originalSession = await page.evaluate(() => MVStudio.getState().native.session);
    const priorUndo = await page.evaluate(() => MVStudio.getState().history.undo);
    await outfit.selectOption("1");
    await page.waitForFunction((previous) => {
      const { native, time, playing } = MVStudio.getState();
      return native.phase === "ready" && native.session !== previous && time === 6 && !playing;
    }, originalSession);
    assert.deepEqual(imports.at(-1), { region, platform, liveId, assetId, pickerStageId,
      deck: { deckType: 1 }, costumes: { 1: { suit: 400092002, viewStatus: 2 } }, download: false, timelineOnly: true });
    const outfitTarget = await page.evaluate(() => nativeCalls.filter(({ command }) => command === "open").at(-1).target);
    assert.deepEqual(outfitTarget, { ...nativeOpen, lineup: [
      { position: 1, memberId: 9, suitId: 400092002, viewStatus: 2 },
      { position: 2, memberId: 1, suitId: 400012002, viewStatus: 1 },
    ] });
    assert.equal(await page.evaluate(() => MVStudio.getState().history.undo), priorUndo);
    assert.equal(await page.locator('.mv-clip[data-event="floor:0"]').count(), 0);
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => MVStudio.getState().playing);
    await page.evaluate(() => nativeControls.advanceTimeline(9));
    await page.waitForFunction(() => MVStudio.getState().time === 9);
    const changedSession = await page.evaluate(() => MVStudio.getState().native.session);
    await outfit.selectOption("0");
    await page.waitForFunction((previous) => {
      const { native, time, playing } = MVStudio.getState();
      return native.phase === "ready" && native.session !== previous && time === 9 && playing;
    }, changedSession);
    assert.equal(await page.evaluate(() => nativeCalls.filter(({ command }) => command === "open").at(-1).target.lineup[0].suitId),
      1000930001);
    await page.locator("#mv-native-toggle").click();
    await page.waitForFunction(() => MVStudio.getState().renderer === "web" && !!MVStudio.getState().project.stage?.glb);
    await outfit.locator("option", { hasText: "Other MV costume" }).waitFor({ state: "attached" });

    const pickerSong = page.locator("#mv-game-song"), pickerDeck = page.locator("#mv-game-deck");
    await page.locator("#mv-import-game").click();
    await pickerSong.selectOption(String(liveId));
    assert.equal(await pickerDeck.inputValue(), "1", "Registered MV defaults to Original");
    await pickerSong.selectOption("7");
    assert.equal(await pickerDeck.inputValue(), "2", "Stock MV still defaults to Customize");
    await pickerSong.selectOption(String(liveId));
    assert.equal(await pickerDeck.inputValue(), "1");
    await pickerDeck.selectOption("2");
    await page.locator("#mv-game-load").click();
    await page.waitForFunction(() => MVStudio.getState().project.source.deck.deckType === 2);
    assert.deepEqual(imports.at(-1), { region, platform, liveId, assetId, pickerStageId, download: false, deck: { deckType: 2 } });
    await page.locator("#mv-import-game").click();
    await pickerSong.selectOption(String(liveId));
    assert.equal(await pickerDeck.inputValue(), "2", "An explicit Customize selection is retained for the registered MV");
    await page.locator("#mv-game-close").click();

    const beforeLegacy = packageRequests.length;
    const pack = "b".repeat(64);
    await page.route("**/api/mv-studio/pack-open?*", (route) => {
      assert.deepEqual(route.request().postDataJSON(), { path: path.join(library, "modded/timeline-pack.sifasmv"),
        region: "gl", platform: "android" });
      return route.fulfill({ json: { region: "gl", platform: "android", liveId: 7, assetId: 71, pack } });
    });
    await openDraft("timeline-pack.sifasmv");
    await page.waitForFunction(() => MVStudio.getState().project.source.pack?.name === "Timeline edits");
    assert.deepEqual(packageRequests.slice(beforeLegacy), [{ path: path.join(library, "modded/timeline-pack.sifasmv") }]);
    assert.deepEqual(imports.at(-1), { region: "gl", platform: "android", liveId: 7, assetId: 71, pack, download: false });
    assert(await confirmation.isHidden());
    assert.deepEqual(errors, []);
    console.log("PASS: .sifasmv installation, original playback and costume changes, and legacy timeline opening");

    if (daringReview) {
      const loadDaring = async () => {
        await page.locator("#mv-import-game").click();
        await pickerSong.selectOption(String(daring.liveId));
        await page.locator("#mv-game-load").click();
        await page.waitForFunction(() => MVStudio.getState().project?.stageReview?.stage === "st013");
      };
      await loadDaring();
      assert.equal(await page.evaluate(() => MVStudio.getState().renderer), "web");
      if (!(await page.locator("#mv-stage-review[open]").count())) await stageReview.locator("summary").click();
      const markedCue = stageReview.locator('li[data-mv-review-state="bound"]').filter({ hasText: "EFX88 stars and motion streaks" })
        .filter({ hasText: "Reported monitor pattern" });
      await markedCue.getByText("GLES3 test draw").first().waitFor();
      await markedCue.getByRole("button", { name: "Reported monitor pattern · Jump to 1:06.80 in the original engine" }).click();
      await page.waitForFunction(() => MVStudio.getState().renderer === "native" && MVStudio.getState().time === 66.8);
      const daringTarget = await page.evaluate(() => nativeCalls.filter(({ command }) => command === "open").at(-1).target);
      assert.equal(daringTarget.liveId, daring.liveId);
      assert.equal(daringTarget.pickerStageId, daring.pickerStageId);
      assert.equal(daringTarget.nativeDifficultyId, daring.nativeDifficultyId);
      archives.set("stale-review.json", await page.evaluate(() => MVStudio.getState().project));
      await openDraft("stale-review.json");
      await page.waitForFunction(() => MVStudio.getState().project?.source.liveId === 93004 && !MVStudio.getState().project.stageReview);
      assert(await stageReview.isHidden());

      await loadDaring();
      await page.route("**/api/mv-studio/asset?*", (route) => route.fulfill({ json: {
        asset: { id: "deadbeefdeadbeef", kind: "stage", label: "Replacement", previewUrl: fullProject.stage.glb },
        stage: { ...fullProject.stage, stageSource: { kind: "sifac-pac" } },
      } }));
      if (!(await page.locator("#mv-assets[open]").count())) await page.locator("#mv-assets summary").click();
      await page.locator("#mv-asset-kind").selectOption("stage");
      await page.locator("#mv-add-asset").click();
      await page.locator("#picker-entries li").filter({ hasText: "replacement.pac" }).click();
      await page.waitForFunction(() => MVStudio.getState().project?.stage?.stageSource?.kind === "sifac-pac");
      assert(await stageReview.isHidden());
      assert.deepEqual(errors, []);
      console.log("PASS: real Daring R13 review metadata with mocked native open and cue seek, stale drafts, and stage replacement");
    }

    for (const host of ["macos", "web", "legacy", "preferred", "composited"]) await testAppleRenderer(browser, url, fullProject, host);
    console.log("PASS: Apple bundles, capability-gated native playback, and supported inline viewport composition");
  } finally {
    if (browser) await browser.close();
    server.kill();
    fs.rmSync(library, { recursive: true, force: true });
  }
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
