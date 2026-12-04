/* Exercise the real MV Studio page with a mock native bridge, not a mock editor. */
"use strict";
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const { chromium } = require("playwright");

async function run() {
  const library = fs.mkdtempSync(path.join(os.tmpdir(), "mv-native-editor-"));
  fs.mkdirSync(path.join(library, "modded"));
  fs.writeFileSync(path.join(library, "modded/original.json"), "{}");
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
    const errors = [], browserPreview = [], writes = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.addInitScript(() => {
      const calls = window.nativeCalls = [];
      const actions = ["open", "close", "play", "pause", "seek", "viewport", "previewEdits"];
      let session = null, playing = false, time = 0, serial = 0, phase = "idle";
      window.ElichikaOriginalMvNative = {
        postMessage(raw) {
          const request = JSON.parse(raw);
          calls.push(request);
          if (request.command === "open" || request.command === "reload") {
            session = "native-" + ++serial;
            phase = "ready";
            playing = false;
            time = .25;
          } else if (request.command === "close") { session = null; phase = "closed"; }
          else if (request.command === "play") playing = true;
          else if (request.command === "pause") playing = false;
          else if (request.command === "seek") time = request.time;
          const result = { available: true, phase, session, playing, time, duration: 25, region: "gl", platform: "android",
            previewEdits: [1, 2, 3, 4],
            actions: window.nativeUseReload ? [...actions, "reload"] : actions };
          setTimeout(() => this.onmessage({ data: JSON.stringify({ version: 1, id: request.id, ok: true, result }) }), 0);
        }
      };
    });
    await page.route("**/api/mv-studio/catalog?*", async (route) => {
      const query = new URL(route.request().url()).searchParams;
      assert.equal(query.get("region"), "gl");
      assert.equal(query.get("platform"), "android");
      await route.fulfill({ json: { region: "gl", platform: "android",
        regions: [{ id: "gl", label: "Global" }], platforms: [{ id: "android", label: "Android" }],
        songs: [{ id: 7, variants: [0, 5].map((pickerStageId) => ({
        id: 71, label: "Same stage", source: "mv", pickerStageId, nativeDifficultyId: 70003
      })) }] } });
    });
    await page.route("**/api/mv-studio/open?*", (route) => route.fulfill({ json: { project: {
      version: 1, duration: 25, name: "Original engine test", nativeTimeline: true,
      source: { kind: "game", region: "gl", liveId: 7, assetId: 71, platform: "android" },
      stage: { glb: "/api/unused-native-browser-model.glb", name: "Stage" },
      soundtrack: { url: "/api/unused-native-browser-audio.wav" }, performers: [], assets: [], tracks: [{ id: "camera",
        kind: "camera", label: "Camera", events: [{ id: "shot", label: "Shot", start: 0, duration: 25, values: {} }] },
      { id: "floor", kind: "effects", label: "StageEffect/Expert/Control/Floor", nativeClass: "CustomControlTrack",
        events: [{ id: "floor:0", label: "Floor effect", start: 8, duration: 2,
          values: { asset: "local-effect", playableClass: "CustomControlClip" } }] }]
    } } }));
    await page.route("**/api/unused-native-browser-*", (route) => {
      browserPreview.push(route.request().url()); return route.abort();
    });
    await page.route("**/api/mv-studio/apply-job?*", (route) => {
      writes.push(route.request().url()); return route.abort();
    });

    await page.goto(url + "/#mv");
    await page.locator("#mv-native-toggle").click();
    await page.locator("#mv-import-game").click();
    await page.waitForFunction(() => document.querySelector("#mv-game-platform")?.value === "android");
    await page.keyboard.press("Escape");
    await page.locator("#mv-open").click();
    await page.locator("#picker-entries li").filter({ hasText: "original.json" }).click();
    await page.waitForFunction(() => MVStudio.getState().project?.source.assetId === 71);
    await page.locator("#mv-native-stage").waitFor({ state: "visible" });
    assert(await page.locator("#mv-native-open").isDisabled(), "A duplicate native stage must be selected explicitly");
    assert.equal(await page.locator('#mv-native-stage option[value="0"]').count(), 1);
    await page.locator("#mv-native-stage").selectOption("5");
    await page.locator("#mv-native-open").click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-1");
    assert.equal(await page.evaluate(() => MVStudio.getState().renderer), "native");
    assert.equal(await page.locator("#mv-scene canvas").count(), 0);
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => MVStudio.getState().playing);
    await page.locator("#mv-seek").evaluate((input) => {
      input.value = "8.25";
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await page.waitForFunction(() => MVStudio.getState().time === 8.25);
    await page.locator("#mv-play").click();
    await page.waitForFunction(() => !MVStudio.getState().playing);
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
    await page.locator('.mv-clip[data-event="floor:0"]').click();
    await page.locator("#mv-delete-clip").click();
    await page.waitForFunction(() => nativeCalls.some((call) => call.command === "previewEdits"
      && call.session === "native-1" && call.edits[0]?.kind === 4 && call.edits[0]?.sourceStartSeconds === 8));
    await page.locator("#mv-undo").click();
    await page.locator("#mv-native-apply").click();
    assert(await page.locator("#mv-panel-apply").evaluate((element) => element.open));
    await page.locator("#mv-native-open").click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-2");
    await page.evaluate(() => { window.nativeUseReload = true; });
    await page.waitForFunction(() => MVStudio.getState().native?.actions.includes("reload"));
    await page.locator("#mv-native-open").click();
    await page.waitForFunction(() => MVStudio.getState().native?.session === "native-3");
    await page.locator('.tab[data-tab="viewer"]').click();
    await page.waitForFunction(() => window.nativeCalls.some((call) =>
      call.command === "viewport" && call.session === "native-3" && !call.viewport.visible));
    const calls = await page.evaluate(() => window.nativeCalls);
    const launches = calls.filter(({ command }) => command === "open");
    assert.equal(launches.length, 2);
    assert.deepEqual(launches.map(({ target }) => target), Array.from({ length: 2 }, () =>
      ({ region: "gl", liveId: 7, nativeDifficultyId: 70003, pickerStageId: 5, assetId: 71 })));
    assert(calls.some(({ command, session, time }) => command === "seek" && session === "native-1" && time === 8.25));
    assert(calls.some(({ command, viewport }) => command === "viewport" && viewport.visible &&
      viewport.width > 0 && viewport.width <= viewport.viewportWidth));
    assert(calls.some(({ command, session }) => command === "close" && session === "native-1"));
    assert(calls.some(({ command, session, target }) =>
      command === "reload" && session === "native-2" && target.pickerStageId === 5));
    assert(!calls.some(({ command, session }) => command === "close" && session === "native-2"));
    assert.deepEqual({ errors, browserPreview, writes }, { errors: [], browserPreview: [], writes: [] });
    console.log("PASS: native stage IDs, scoped playback/seek, real editor clone/delete/undo requests, apply panel, reload, no browser audio or GLB");
  } finally {
    if (browser) await browser.close();
    server.kill();
    fs.rmSync(library, { recursive: true, force: true });
  }
}

run().catch((error) => { console.error(error); process.exitCode = 1; });
