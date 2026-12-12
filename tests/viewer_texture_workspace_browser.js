/* Canvas-first texture workspace: actual HTTP/Unity/WebGL, pointer editing and
 * persistent accessible layout controls. No preparation/export success mocks. */
'use strict';
const assert = require('assert/strict'), fs = require('fs'), path = require('path'), os = require('os'), net = require('net'), crypto = require('crypto');
const { spawn, execFileSync } = require('child_process');
const { chromium } = require('playwright');
const product = path.resolve(__dirname, '..'), repo = path.dirname(product);
const python = process.env.VIEWER_PYTHON || '/workspace/.venv-elichika/bin/python';
const evidence = process.env.EVIDENCE_DIR || fs.mkdtempSync(path.join(os.tmpdir(), 'texture-workspace-'));
const library = fs.mkdtempSync(path.join(os.tmpdir(), 'texture-workspace-library-'));
const source = path.join(library, 'extracted/3d_model/workspace-uv-islands.unity');
fs.mkdirSync(evidence, { recursive: true }); fs.mkdirSync(path.dirname(source), { recursive: true });
const hash = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
function py(code, args = []) { return JSON.parse(execFileSync(python, ['-B', '-c', code, ...args], { cwd: product, env: { ...process.env, PYTHONPATH: product + path.delimiter + repo }, encoding: 'utf8', maxBuffer: 8 * 1024 * 1024 })); }
const fixture = py(`import json,struct,sys,UnityPy
from pathlib import Path
from PIL import Image
env=UnityPy.load(Path('tests/fixtures/viewer_persistence.unity').read_bytes())
im=Image.new('RGBA',(16,16),(70,120,190,255));im.putpixel((15,14),(30,160,70,128));im.putpixel((15,15),(9,8,7,0))
uv=[(.1,.1),(.4,.1),(.1,.4),(.4,.4),(.65,.65),(.9,.65),(.65,.9)]
for obj in env.objects:
 if obj.type.name=='Texture2D':
  texture=obj.read();texture.image=im;texture.m_Name='ch0001_co0001_body';texture.save()
 elif obj.type.name=='Mesh':
  tree=obj.read_typetree();data=tree['m_VertexData'];old=data['m_DataSize'];stride=len(old)//data['m_VertexCount'];assert stride==56
  buffer=bytearray(old+old[-stride:]);struct.pack_into('<3f',buffer,6*stride,.15,1.0,0)
  assert data['m_Channels'][4]['offset']==24 and data['m_Channels'][4]['format']==0
  for i,p in enumerate(uv):struct.pack_into('<2f',buffer,i*stride+24,*p)
  data['m_DataSize']=bytes(buffer);data['m_VertexCount']=7;tree['m_IndexBuffer']=struct.pack('<9H',0,1,2,1,3,2,4,5,6)
  tree['m_SubMeshes'][0]['indexCount']=9;tree['m_SubMeshes'][0]['vertexCount']=7;obj.save_typetree(tree)
Path(sys.argv[1]).write_bytes(env.file.save(packer='original'))
print(json.dumps({'width':16,'height':16,'rgba':list(im.tobytes()),'uv':uv,'triangles':[[0,1,2],[1,3,2],[4,5,6]],'islands':[[0,1],[2]]}))`, [source]);
const fixtureHash = hash(fs.readFileSync(source));
const files = ['viewer-texture-tools.js', 'viewer-texture-tools.css', 'texture-paint-engine.js', 'texture-uv-selection.js'];
const sourceHashes = () => Object.fromEntries(files.filter(file => fs.existsSync(path.join(product, 'webtools/web/static', file))).map(file => [file, hash(fs.readFileSync(path.join(product, 'webtools/web/static', file)))]));
const report = { status: 'RUNNING', scope: 'Actual generated Unity model/real Python HTTP/Chromium WebGL; UI geometry and exact selected-pixel export checks; no native-device claim', evidence, sourceBefore: sourceHashes(), fixture: { sha256: fixtureHash, width: 16, height: 16, islands: fixture.islands }, cases: [], profiles: [], errors: [] };
let server, browser, currentPage;
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
async function frames(page) { await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))); }
async function state(page) { return page.evaluate(() => ModelViewer.getTextureTools().getState()); }
async function idle(page) { await page.waitForFunction(() => { const t = ModelViewer.getTextureTools(), s = t && t.getState(); return s && !s.loading && (!s.pending || s.selection && s.selection.floatingSelection); }); await frames(page); }
async function reveal(page, selector) { const target = page.locator(selector); await target.evaluate(e => { for (let p = e.parentElement; p; p = p.parentElement) if (p.tagName === 'DETAILS') p.open = true; }); return target; }
async function field(page, selector, value) { const target = await reveal(page, selector); await target.evaluate((e, value) => { e.value = String(value); e.dispatchEvent(new Event('input', { bubbles: true })); e.dispatchEvent(new Event('change', { bubbles: true })); }, value); await idle(page); }
async function snapshot(page) {
  return page.evaluate(() => {
    const box = selector => { const e = document.querySelector(selector); if (!e) return null; const r = e.getBoundingClientRect(); return { x: r.x, y: r.y, width: r.width, height: r.height, right: r.right, bottom: r.bottom }; };
    const canvas = box('#viewer-texture-canvas-host canvas:not([hidden])'), workbench = box('#viewer-texture-workbench');
    const visibleArea = canvas ? Math.max(0, Math.min(innerWidth, canvas.right) - Math.max(0, canvas.x)) * Math.max(0, Math.min(innerHeight, canvas.bottom) - Math.max(0, canvas.y)) : 0;
    return { viewport: { width: innerWidth, height: innerHeight }, canvas, workbench, rail: box('.viewer-texture-tool-rail'), paint: box('#viewer-texture-paint-tool'), selection: box('#viewer-texture-selection-tool'), selectionMode: box('#viewer-texture-selection-mode'), inspector: box('#viewer-texture-inspector'), inspectorOpen: document.getElementById('viewer-texture-inspector').open, visibleCanvasAreaFraction: visibleArea / (innerWidth * innerHeight), canvasWorkbenchAreaFraction: canvas.width * canvas.height / (workbench.width * workbench.height), overflow: document.documentElement.scrollWidth > innerWidth + 1 };
  });
}
function canvasFirst(value, name) {
  const c = value.canvas, v = value.viewport;
  assert(c.width > 0 && c.height > 0 && c.x >= -1 && c.y >= -1 && c.right <= v.width + 1 && c.bottom <= v.height + 1, name + ': canvas is initially wholly visible: ' + JSON.stringify(value));
  assert(value.canvasWorkbenchAreaFraction > .5, name + ': canvas occupies over half the workbench: ' + JSON.stringify(value));
  assert(value.visibleCanvasAreaFraction >= .4, name + ': canvas occupies at least40% of viewport: ' + JSON.stringify(value));
  assert(!value.overflow, name + ': no horizontal document overflow');
  const activeTool = value.paint && value.paint.width ? value.paint : value.selection;
  for (const [label, control] of [['selectionMode', value.selectionMode], ['activeTool', activeTool]]) {
    assert(control && control.width > 0 && control.height > 0 && control.y >= 0 && control.bottom <= v.height + 1, name + ': ' + label + ' remains visible beside the canvas');
    const distance = Math.max(0, c.y - control.bottom, control.y - c.bottom, c.x - control.right, control.x - c.right);
    assert(distance <= 160, name + ': ' + label + ' is adjacent to canvas, not a page of scrolling away: ' + distance);
  }
}
async function mode(page, name) {
  const buttons = page.locator('#viewer-texture-tools [data-texture-tool="' + name + '"]'); assert.equal(await buttons.count(), 1, 'each texture interaction has one authoritative button'); const button = buttons.first();
  const hit = await button.evaluate(e => { const r = e.getBoundingClientRect(), target = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2); return { visible: r.width > 0 && r.height > 0 && r.x >= 0 && r.y >= 0 && r.right <= innerWidth + 1 && r.bottom <= innerHeight + 1, hit: target === e || e.contains(target) }; });
  assert(hit.visible && hit.hit, name + ': interaction button is initially visible and directly hittable'); await button.click(); await idle(page);
  assert.equal((await state(page)).selection.tool, name, 'rail updates real engine mode');
  assert.equal(await page.locator('#viewer-texture-paint-tool').inputValue(), name, 'legacy/current mode controls share one state');
  assert.equal(await button.getAttribute('aria-pressed'), 'true', 'active interaction mode is exposed');
  return button;
}
async function point(page, x, y) { const c = await page.locator('#viewer-texture-canvas-host canvas:visible').boundingBox(), v = (await state(page)).selection.view; return { x: c.x + v.x + x * v.zoom, y: c.y + v.y + y * v.zoom }; }
async function pixel(page, x, y) { const p = await point(page, x, y); await page.mouse.click(p.x, p.y); await idle(page); }
async function rectangle(page, r) { await mode(page, 'select-rectangle'); const a = await point(page, r[0], r[1]), b = await point(page, r[2], r[3]); await page.mouse.move(a.x, a.y); await page.mouse.down(); await page.mouse.move(b.x, b.y, { steps: 6 }); await page.mouse.up(); await idle(page); }
async function shortcut(page, key) { await page.locator('#viewer-texture-canvas-host canvas:visible').evaluate(e => e.focus({ preventScroll: true })); await page.keyboard.press(key); await idle(page); }
async function exportedPixels(page) { const edits = await page.evaluate(() => ModelViewer.getTextureTools().getEdits()); assert.equal(edits.length, 1); return py("import base64,io,json,sys;from PIL import Image;im=Image.open(io.BytesIO(base64.b64decode(sys.argv[1].split(',',1)[-1]))).convert('RGBA');print(json.dumps(list(im.tobytes())))", [edits[0].png]); }
async function toolHelp(page, touch) {
  const help = page.locator('#viewer-texture-tooltip');
  const wand = page.locator('[data-texture-tool="select-wand"]');
  if (touch) {
    await wand.scrollIntoViewIfNeeded(); const box = await wand.boundingBox();
    const x = Math.round(box.x + box.width / 2), y = Math.round(box.y + box.height / 2);
    const cdp = await page.context().newCDPSession(page), initial = (await state(page)).selection.tool;
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
    await help.waitFor({ state: 'visible' });
    assert.match(await help.textContent(), /색이 비슷한 인접 픽셀/);
    const tooltip = await help.boundingBox();
    assert(tooltip.y >= 0 && tooltip.y + tooltip.height <= box.y - 8, 'touch help appears above the button and its finger');
    await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] }); await frames(page);
    assert.equal((await state(page)).selection.tool, initial, 'releasing a long press does not activate the tool');
    assert(await help.isVisible(), 'the explanation stays readable after releasing the touch');
    await page.touchscreen.tap(x, y); await frames(page);
    assert.equal((await state(page)).selection.tool, 'select-wand', 'a subsequent quick tap activates the tool');
    assert(!(await help.isVisible())); await cdp.detach();
  } else {
    await wand.hover(); await help.waitFor({ state: 'visible' });
    assert.match(await help.textContent(), /색이 비슷한 인접 픽셀/);
    assert.match(await wand.getAttribute('aria-describedby'), /viewer-texture-tooltip/);
    const box = await help.boundingBox(); assert(box.x >= 0 && box.x + box.width <= 1440 && box.y >= 0 && box.y + box.height <= 900);
    await page.mouse.move(2, 2); await help.waitFor({ state: 'hidden' });
    assert.equal(await wand.getAttribute('aria-describedby'), null);
    await page.locator('[data-texture-tool="brush"]').focus(); await page.keyboard.press('Tab');
    await help.waitFor({ state: 'visible' }); assert.match(await help.textContent(), /지우개/);
    await page.keyboard.press('Escape'); await help.waitFor({ state: 'hidden' });
    assert((await state(page)).expanded, 'dismissing the tooltip leaves the workspace open');
  }
  report.cases.push({ name: touch ? 'touch hold reveals localized tool help without activating, quick tap activates' : 'hover and keyboard reveal localized tool help above editor content' });
}
async function startServer() {
  const socket = net.createServer(); await new Promise(r => socket.listen(0, '127.0.0.1', r)); const port = socket.address().port; await new Promise(r => socket.close(r));
  const stream = fs.createWriteStream(path.join(evidence, 'server.log')); const child = spawn(python, ['-B', '-m', 'webtools', '--no-browser', '--host', '127.0.0.1', '--port', String(port)], { cwd: repo, env: { ...process.env, PYTHONPATH: product + path.delimiter + repo, SUKUSTA_DIR: library }, stdio: ['ignore', 'pipe', 'pipe'] }); child.stdout.pipe(stream); child.stderr.pipe(stream); const url = 'http://127.0.0.1:' + port;
  for (let i = 0; i < 150; i++) { if (child.exitCode !== null) throw Error('Product server exited'); try { if ((await fetch(url + '/api/tools')).ok) return { child, stream, url }; } catch (_) {} await wait(100); } throw Error('Product server not ready');
}
async function observeScene(page) {
  await page.route('**/static/viewer-quality.js', async route => {
    const response = await route.fetch(), source = await response.text();
    await route.fulfill({ response, body: source + '\n(()=>{const create=ViewerQuality.create;ViewerQuality.create=function(){const c=create.apply(this,arguments),render=c.render;c.render=function(scene,camera){window.__workspaceObserved={scene,camera};return render.apply(this,arguments);};return c;};})();' });
  });
}
async function load(page, paintFirst) {
  await page.goto(server.url); await page.waitForFunction(() => window.ModelViewer && ModelViewer.getTextureTools && ModelViewer.getTextureTools());
  await page.evaluate(source => { document.getElementById('viewer-auto-face').checked = false; openModelViewer([source]); }, source);
  await page.waitForFunction(() => ModelViewer.getState().loaded && !ModelViewer.getState().loading && window.__workspaceObserved);
  await reveal(page, '#viewer-texture-select');
  if (paintFirst) await page.locator('#viewer-texture-tab-paint').click();
  await page.locator('#viewer-texture-select').selectOption({ index: 1 }); await idle(page);
  if (!paintFirst) await page.locator('#viewer-texture-tab-paint').click();
  await idle(page);
}
async function paintFirstOnTouch(page) {
  assert.equal((await state(page)).selection.selectionActive, false, 'a texture opened from Paint starts with an unrestricted brush');
  for (const tool of ['brush', 'fill']) {
    await mode(page, tool);
    const location = await point(page, 5.5, 6.5);
    await page.touchscreen.tap(location.x, location.y); await idle(page);
    const rgba = await exportedPixels(page), center = (6 * fixture.width + 5) * 4;
    assert.deepEqual(rgba.slice(center, center + 4), [232, 78, 118, 255], tool + ' changes the tapped texture pixel');
    await page.locator('#viewer-texture-undo').tap(); await idle(page);
    assert.equal((await state(page)).editedTextures.length, 0);
  }
  report.cases.push({ name: 'opening Paint before choosing the texture allows touch brush and fill with exact pixels' });
}
async function embeddedInspectorLayout() {
  const context = await browser.newContext({ viewport: { width: 940, height: 850 }, hasTouch: true });
  try {
    const page = await context.newPage();
    await page.addInitScript(() => {
      localStorage.setItem('elichika.viewer.panel-width.v1', '450');
      // Simulate the shorter visual viewport reported by scaled Android WebViews.
      Object.defineProperty(visualViewport, 'height', { get: () => Math.floor(innerHeight * .8) });
      Object.defineProperty(visualViewport, 'offsetTop', { get: () => window.__reportedViewportTop || 0 });
      Object.defineProperty(visualViewport, 'scale', { get: () => window.__reportedViewportScale || 1 });
    });
    await page.goto(server.url + '/?embedded=1&lang=en#viewer');
    await page.waitForFunction(() => window.ModelViewer && ModelViewer.getState().layout.stage);
    const oldBottom = await page.locator('#viewer-stage').evaluate(e => innerHeight - e.getBoundingClientRect().bottom);
    assert(oldBottom >= 100, 'the simulated WebView reproduces the unused bottom area');
    await page.evaluate(() => ModelViewer.setAndroidViewport({ visibleFraction: 1, imeVisible: false })); await frames(page);
    const layout = await page.evaluate(() => {
      const stage = document.getElementById('viewer-stage').getBoundingClientRect();
      const panel = document.getElementById('viewer-control-panel').getBoundingClientRect();
      const body = document.querySelector('#viewer-editor-node-panel > .viewer-control-section').getBoundingClientRect();
      const card = document.getElementById('viewer-breast-card').getBoundingClientRect();
      const targets = ['#viewer-adjustments > summary', '#viewer-body-adjustments > summary', '#viewer-editor-mesh-tab'];
      return { bottomGap: innerHeight - stage.bottom, aligned: Math.abs(stage.bottom - panel.bottom),
        bodyGap: body.width - card.width, viewport: ModelViewer.getViewportRect().height,
        targetHeights: targets.map(selector => document.querySelector(selector).getBoundingClientRect().height) };
    });
    assert(layout.bottomGap >= 0 && layout.bottomGap <= 12 && layout.aligned <= 2, JSON.stringify(layout));
    assert(layout.bodyGap >= 0 && layout.bodyGap <= 2, 'the body card fills the right panel: ' + JSON.stringify(layout));
    assert(layout.targetHeights.every(height => height >= 44), 'compact Android panels keep usable touch targets');
    const viewerBounds = () => page.evaluate(() => {
      const top = visualViewport.offsetTop;
      const bounds = id => {
        const rect = document.getElementById(id).getBoundingClientRect();
        return { top: rect.top - top, bottom: rect.bottom - top };
      };
      const body = document.body.getBoundingClientRect(), workspace = bounds('tab-viewer');
      return { files: bounds('viewer-files-panel'), stage: bounds('viewer-stage'), scroll: scrollY,
        body: { top: body.top - top, bottom: body.bottom - top }, workspace };
    });
    const anchored = await viewerBounds();
    await page.locator('#viewer-display-options > summary').evaluate(element => {
      element.addEventListener('click', () => {
        // WebView can pan its shorter compositor viewport while focusing a
        // newly opened control, without changing the document scroll offset.
        window.__reportedViewportTop = innerHeight - visualViewport.height;
        visualViewport.dispatchEvent(new Event('scroll'));
      }, { once: true });
    });
    await page.locator('#viewer-display-options > summary').tap();
    await frames(page);
    assert(await page.locator('#viewer-display-options').evaluate(element => element.open));
    assert.deepEqual(await viewerBounds(), anchored, 'A visual viewport pan on menu open keeps the toolbar and the model in place');
    assert.deepEqual(anchored.body, anchored.workspace, 'The ancestor clip follows the same visual window as the workspace');
    await page.locator('#viewer-add').tap();
    await page.locator('#picker').waitFor({ state: 'visible' });
    const picker = await page.locator('#picker').evaluate(element => {
      const box = element.getBoundingClientRect(), dialog = element.querySelector('.modal-box').getBoundingClientRect();
      return { start: box.top - visualViewport.offsetTop, height: box.height,
        fits: dialog.top >= box.top && dialog.bottom <= box.bottom };
    });
    assert.deepEqual(picker, { start: 0, height: 850, fits: true }, 'The file chooser uses the same screen bounds as the workspace');
    await page.locator('#picker-cancel').tap();
    await page.locator('#viewer-game-assets').tap();
    const assets = page.locator('#viewer-game-assets-dialog[open]');
    await assets.waitFor({ state: 'visible' });
    assert(await assets.evaluate(dialog => {
      const box = dialog.getBoundingClientRect(), centre = (box.top + box.bottom) / 2 - visualViewport.offsetTop;
      return Math.abs(centre - innerHeight / 2) <= 1 && box.height <= innerHeight - 24;
    }), 'The game asset menu is centred in the same viewport');
    await page.keyboard.press('Escape');
    await assets.waitFor({ state: 'hidden' });
    await page.evaluate(() => { window.__reportedViewportTop = 0; visualViewport.dispatchEvent(new Event('scroll')); });
    await frames(page);
    assert.deepEqual(await viewerBounds(), anchored, 'Closing the chooser preserves the initial viewport');
    await page.evaluate(() => {
      window.__reportedViewportScale = 1.25;
      visualViewport.dispatchEvent(new Event('resize'));
    }); await frames(page);
    assert(await page.evaluate(() => ModelViewer.getState().layout.viewport.height === visualViewport.height), 'Pinch zoom still follows the real visual viewport');
    await page.evaluate(() => {
      window.__reportedViewportScale = .99999994;
      visualViewport.dispatchEvent(new Event('resize'));
    }); await frames(page);
    assert(await page.evaluate(() => ModelViewer.getState().layout.viewport.height === innerHeight), 'Numeric scale rounding at normal zoom uses native bounds');
    await page.setViewportSize({ width: 752, height: 680 });
    await page.locator('#viewer-panel-width-reset').click();
    await page.locator('#viewer-texture-tools > summary').click(); await frames(page);
    const header = await page.locator('.viewer-texture-header').evaluate(e => {
      const bounds = e.getBoundingClientRect();
      const tabs = Array.from(e.querySelectorAll('[role=tab]'), tab => tab.getBoundingClientRect());
      const inspector = document.getElementById('viewer-control-panel');
      return { width: bounds.width, rows: new Set(tabs.map(tab => tab.top)).size,
        fits: tabs.length === 4 && tabs.every(tab => tab.width >= 62 && tab.height <= 49 && tab.left >= bounds.left && tab.right <= bounds.right + 1),
        overflow: inspector.scrollWidth - inspector.clientWidth };
    });
    assert(header.rows === 2 && header.fits && header.overflow <= 1, 'narrow texture controls fit the actual inspector: ' + JSON.stringify(header));
    for (const tab of ['skin', 'blush', 'paint', 'costume']) {
      const button = page.locator('#viewer-texture-tab-' + tab);
      await button.tap(); assert.equal(await button.getAttribute('aria-selected'), 'true');
    }
    assert.equal(await page.locator('#viewer-texture-brush-size').inputValue(), '15');
    const move = page.locator('#viewer-control-panel > #viewer-uv-move-panel');
    await move.locator('summary').tap();
    assert(await move.evaluate(e => {
      const panel = e.parentElement.getBoundingClientRect();
      return e.open && [...e.querySelectorAll('button, select')].every(control => {
        const box = control.getBoundingClientRect();
        return box.left >= panel.left && box.right <= panel.right + 1;
      });
    }), 'the independently opened UV move panel fits the narrow right sidebar');
    assert(await move.getByRole('button', { name: 'Save and open UV copy' }).isDisabled());
    await page.locator('#viewer-texture-expand').tap(); await frames(page);
    const expandedGap = await page.locator('#viewer-texture-tools').evaluate(e => innerHeight - e.getBoundingClientRect().bottom);
    assert(expandedGap >= 0 && expandedGap <= 14, 'expanded texture tools fill the corrected viewport');
    report.cases.push({ name: 'scaled Android viewport and narrow texture inspector layout', layout, header, expandedGap, picker });
  } finally { await context.close(); }
}
async function embeddedInspectorScroll() {
  const context = await browser.newContext({ viewport: { width: 940, height: 850 }, hasTouch: true });
  try {
    const page = await context.newPage();
    await page.addInitScript(() => {
      // A transformed WebView may subtract keyboard coverage a second time.
      Object.defineProperty(visualViewport, 'height', { get: () => Math.floor(innerHeight * .75) });
    });
    await observeScene(page);
    await page.goto(server.url + '/?embedded=1&lang=en#viewer');
    await page.waitForFunction(() => window.ModelViewer && ModelViewer.getTextureTools());
    await page.evaluate(source => {
      ModelViewer.setAndroidViewport({ visibleFraction: 1, imeVisible: false });
      document.getElementById('viewer-auto-face').checked = false;
      openModelViewer([source]);
    }, source);
    await page.waitForFunction(() => ModelViewer.getState().loaded && !ModelViewer.getState().loading && window.__workspaceObserved);
    const cdp = await context.newCDPSession(page);
    try {
      const panel = page.locator('#viewer-control-panel');
      const keyboardCases = [];
      await page.locator('#viewer-node-editor').evaluate(details => { details.open = true; });
      for (const profile of [
        { selector: 'input[data-viewer-node-kind=scale][data-axis=X]', height: 460, fraction: 1 },
        { selector: '#viewer-node-search', height: 850, fraction: .27 }
      ]) {
        const field = page.locator(profile.selector);
        assert(await field.isEnabled());
        const measuredHeight = profile.height * profile.fraction;
        const priorBottom = await field.evaluate(input => {
          const panel = input.closest('#viewer-control-panel');
          panel.scrollTop += input.getBoundingClientRect().bottom - panel.getBoundingClientRect().bottom + 8;
          input.focus({ preventScroll: true });
          return input.getBoundingClientRect().bottom;
        });
        assert(priorBottom > measuredHeight + 50, 'The keyboard would cover the original editor position');
        await frames(page);
        await page.setViewportSize({ width: 940, height: profile.height });
        await page.evaluate(fraction => ModelViewer.setAndroidViewport({ visibleFraction: fraction, imeVisible: true }), profile.fraction);
        await frames(page);
        const layout = await field.evaluate(input => {
          const panel = input.closest('#viewer-control-panel'), panelBox = panel.getBoundingClientRect();
          const stage = document.getElementById('viewer-stage').getBoundingClientRect(), item = input.getBoundingClientRect();
          return { height: ModelViewer.getViewportRect().height, visualHeight: visualViewport.height,
            focused: document.activeElement === input, inside: item.top >= panelBox.top - 1 && item.bottom <= panelBox.bottom + 1,
            hittable: document.elementFromPoint(item.left + item.width / 2, item.top + item.height / 2) === input,
            panelGap: ModelViewer.getViewportRect().height - panelBox.bottom, alignment: Math.abs(stage.bottom - panelBox.bottom),
            tabScrolled: scrollY, parent: panel.parentElement.className };
        });
        assert(layout.focused && layout.inside && layout.hittable, JSON.stringify(layout));
        assert.equal(layout.height, measuredHeight);
        assert.notEqual(layout.height, layout.visualHeight, 'Native layout bounds override the doubled keyboard overlap');
        assert(layout.panelGap >= 0 && layout.panelGap <= 12 && layout.alignment <= 2 && layout.tabScrolled === 0, JSON.stringify(layout));
        assert.match(layout.parent, /viewer-inspect-layout/, 'The IME preserves the active inspector instead of moving it to the workspace menu');
        await panel.evaluate(panel => { panel.scrollTop = 0; visualViewport.dispatchEvent(new Event('scroll')); });
        await frames(page);
        assert.equal(await panel.evaluate(panel => panel.scrollTop), 0, 'A later manual scroll may move away from the still-focused field');
        assert(await field.evaluate(input => document.activeElement === input));
        await field.blur();
        await page.setViewportSize({ width: 940, height: 850 });
        await page.evaluate(() => ModelViewer.setAndroidViewport({ visibleFraction: 1, imeVisible: false }));
        await frames(page);
        assert(await page.evaluate(() => innerHeight - document.getElementById('viewer-stage').getBoundingClientRect().bottom <= 12));
        keyboardCases.push({ field: profile.selector, ...layout });
      }
      report.cases.push({ name: 'Android numeric and search focus survive native resize and IME overlap with local-only scrolling', keyboardCases });
      await page.locator('#viewer-node-editor').evaluate(details => { details.open = false; });
      await panel.evaluate(panel => { panel.scrollTop = 0; });
      const uv = panel.locator(':scope > #viewer-uv-move-panel');
      const texture = panel.locator('#viewer-texture-tools');
      await uv.locator('summary').tap();
      assert.equal(await texture.evaluate(element => element.open), false);
      await page.locator('#viewer-uv-move-scene-mode').selectOption('face');
      const point = await page.locator('#viewer-canvas').evaluate(canvas => {
        const { scene, camera } = __workspaceObserved;
        const mesh = scene.getObjectByProperty('isSkinnedMesh', true);
        const index = mesh.geometry.index;
        const centre = [0, 1, 2].reduce((p, slot) => p.add(ViewerMeshRuntime.vertexWorld(mesh, index.getX(slot))), new THREE.Vector3());
        const position = centre.divideScalar(3).project(camera);
        const rect = canvas.getBoundingClientRect();
        return { x: rect.left + (position.x + 1) * rect.width / 2, y: rect.top + (1 - position.y) * rect.height / 2 };
      });
      await page.touchscreen.tap(point.x, point.y);
      await page.waitForFunction(() => ModelViewer.getTextureTools().getState().lastModelSelection?.faceCount === 1);
      assert.equal(await texture.evaluate(element => element.open), false, 'Selecting a 3D face never opens the texture editing panel');
      assert(await uv.locator('#viewer-texture-uv-move-apply').isEnabled(), 'A 3D face is ready to move in the separate panel');
      await page.locator('#viewer-uv-move-pick-texture').tap();
      assert.equal(await texture.evaluate(element => element.open), true);
      assert.equal((await state(page)).selection.tool, 'select-uv-face');
      await idle(page);

      const scrollTop = () => panel.evaluate(element => element.scrollTop);
      async function align(selector) {
        const target = page.locator(selector);
        await target.evaluate(element => {
          const panel = element.closest('#viewer-control-panel');
          panel.scrollTop += element.getBoundingClientRect().top - panel.getBoundingClientRect().top - 210;
        });
        await frames(page);
        return target.boundingBox();
      }
      async function swipe(x, y, dx, dy) {
        await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
        for (let step = 1; step <= 6; step++) {
          await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: x + dx * step / 6, y: y + dy * step / 6 }] });
          await wait(18);
        }
        await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
        await wait(250);
      }
      const railSelector = '.viewer-texture-tool-rail';
      const rail = await align(railSelector);
      const railLeft = () => page.locator(railSelector).evaluate(element => element.scrollLeft);
      await page.locator(railSelector).evaluate(element => { element.scrollLeft = 0; });
      const railScroll = await scrollTop();
      await swipe(rail.x + rail.width * .6, rail.y + rail.height / 2, 0, -95);
      const afterRail = await scrollTop();
      assert(afterRail - railScroll > 40, 'A vertical swipe across the texture tool buttons scrolls the side panel: ' + JSON.stringify({ railScroll, afterRail }));
      const horizontalRail = await align(railSelector);
      const beforeHorizontal = await scrollTop();
      await swipe(horizontalRail.x + horizontalRail.width * .8, horizontalRail.y + horizontalRail.height / 2, -100, 0);
      assert(await railLeft() > 30, 'A horizontal swipe still reveals the remaining texture tools');
      assert.equal(await scrollTop(), beforeHorizontal);

      const canvas = await align('#viewer-texture-canvas-host canvas:visible');
      await page.mouse.move(canvas.x + canvas.width / 2, canvas.y + 70);
      const wheelScroll = await scrollTop();
      const view = (await state(page)).selection.view;
      await page.mouse.wheel(0, 105);
      await wait(250);
      assert(await scrollTop() - wheelScroll > 70, 'Wheel events over the inline canvas scroll the panel');
      assert.deepEqual((await state(page)).selection.view, view, 'Scrolling does not zoom the texture');
      const wheelCanvas = await align('#viewer-texture-canvas-host canvas:visible');
      await page.mouse.move(wheelCanvas.x + wheelCanvas.width / 2, wheelCanvas.y + 70);
      const beforeZoom = await scrollTop();
      await page.keyboard.down('Control');
      try { await page.mouse.wheel(0, -105); } finally { await page.keyboard.up('Control'); }
      await frames(page);
      assert((await state(page)).selection.view.zoom > view.zoom, 'Ctrl+wheel still zooms the inline texture');
      assert.equal(await scrollTop(), beforeZoom);

      const laneCanvas = await align('#viewer-texture-canvas-host canvas:visible');
      const panelBox = await panel.boundingBox(), beforeLane = await scrollTop();
      await swipe(panelBox.x + panelBox.width - 17, laneCanvas.y + 80, 0, -95);
      assert(await scrollTop() - beforeLane > 40, 'A vertical swipe beside the inline canvas scrolls the panel');
      assert.equal(await page.evaluate(() => scrollY), 0, 'The outer page stays in place during panel scrolling');

      await page.locator('#viewer-texture-tab-paint').tap();
      await page.locator('.viewer-texture-navigator, .viewer-texture-brush-options').evaluateAll(details => details.forEach(element => { element.open = true; }));
      const addLayer = page.locator('#viewer-texture-layer-add');
      for (let i = 0; i < 7; i++) await addLayer.click();
      const layerBox = await align('.viewer-texture-layer-list');
      await frames(page);
      const layerScroll = await scrollTop();
      await swipe(layerBox.x + layerBox.width / 2, layerBox.y + 55, 0, -90);
      assert(await scrollTop() - layerScroll > 40, 'A vertical swipe over texture layers scrolls the outer panel without an inner stop');
      assert(await page.locator('.viewer-texture-properties, .viewer-texture-layer-list').evaluateAll(elements => elements.every(element => element.scrollHeight <= element.clientHeight + 1)));
      // Provide outer scroll range, as on a host with a shorter visual viewport.
      // Reaching the bottom of the editor must never spend that outer range.
      await page.evaluate(() => { document.body.style.minHeight = innerHeight + 160 + 'px'; window.scrollTo(0, 0); });
      await panel.evaluate(element => { element.scrollTop = element.scrollHeight - element.clientHeight - 30; });
      await frames(page);
      const lower = await panel.boundingBox();
      const stage = await page.locator('#viewer-stage').boundingBox();
      const fileBar = await page.locator('#viewer-files-panel').boundingBox();
      for (let swipeNumber = 0; swipeNumber < 2; swipeNumber++) await swipe(lower.x + lower.width / 2, lower.y + lower.height - 30, 0, -125);
      const end = await panel.evaluate(element => ({ remaining: element.scrollHeight - element.clientHeight - element.scrollTop, pageScroll: scrollY }));
      assert(end.remaining <= 1 && end.pageScroll === 0, 'The last panel item stops the gesture without shifting the whole viewer: ' + JSON.stringify(end));
      assert.deepEqual(await page.locator('#viewer-stage').boundingBox(), stage);
      assert.deepEqual(await page.locator('#viewer-files-panel').boundingBox(), fileBar);
      // Flicks can also start in the gap just outside the inspector when the
      // finger goes back to the bottom of the screen for another swipe.
      const gap = lower.y + lower.height + 3;
      assert(gap < await page.evaluate(() => innerHeight - 1));
      assert(await page.evaluate(({ x, y }) => !document.elementFromPoint(x, y).closest('#viewer-control-panel'),
        { x: lower.x + lower.width / 2, y: gap }));
      await swipe(lower.x + lower.width / 2, gap, 0, -220);
      assert.equal(await page.evaluate(() => scrollY), 0, 'A swipe beginning below the inspector cannot scroll the Android workspace');
      assert.deepEqual(await page.locator('#viewer-stage').boundingBox(), stage);
      assert.deepEqual(await page.locator('#viewer-files-panel').boundingBox(), fileBar);
      report.cases.push({ name: 'independent UV move and bounded Android inspector scrolling, including swipes starting below the last item' });

      // The same chooser also opens over the scrollable, stacked Android viewer.
      // A swipe in the list or in the backdrop must stay inside the dialog.
      await page.evaluate(() => { document.body.style.minHeight = ''; });
      await page.setViewportSize({ width: 600, height: 850 });
      await page.locator('#viewer-part-transplant').evaluate(element => { element.open = true; });
      const donor = page.locator('#viewer-part-transplant').getByRole('button', { name: 'Choose donor costume' });
      await donor.scrollIntoViewIfNeeded();
      const folder = path.dirname(source);
      for (let i = 1; i <= 36; i++) fs.copyFileSync(source, path.join(folder, 'donor-' + String(i).padStart(2, '0') + '.unity'));
      await donor.tap();
      const list = page.locator('#picker-entries');
      await list.getByText('donor-36.unity', { exact: true }).waitFor();
      const edges = () => list.evaluate(element => {
        const picker = document.getElementById('picker').getBoundingClientRect();
        return { y: scrollY, available: document.scrollingElement.scrollHeight - innerHeight - scrollY,
          top: picker.top, bottom: picker.bottom, listY: element.scrollTop,
          remaining: element.scrollHeight - element.clientHeight - element.scrollTop };
      });
      const start = await edges();
      assert(start.available > 100 && start.remaining > 100, 'The list and background both have scrollable content: ' + JSON.stringify(start));
      const listBox = await list.boundingBox(), x = listBox.x + listBox.width / 2;
      await swipe(x, listBox.y + listBox.height - 24, 0, -150);
      assert((await edges()).listY > start.listY, 'Rows scroll normally on touch');
      await list.evaluate(element => { element.scrollTop = element.scrollHeight; });
      const endList = await edges();
      assert(endList.remaining <= 1 && endList.y === start.y);
      await swipe(x, listBox.y + listBox.height - 20, 0, -190);
      await swipe(x, start.bottom - 7, 0, -210);
      assert.deepEqual(await edges(), endList, 'Swiping past the last donor file or in the backdrop does not move the page');
      await page.locator('#picker-cancel').tap();
      assert.equal(await page.evaluate(() => scrollY), start.y, 'Closing restores the same background position');
      await swipe(560, 800, 0, -120);
      assert(await page.evaluate(() => scrollY) > start.y, 'Stacked viewer scrolling resumes once the picker closes');
      report.cases.push({ name: 'Donor picker contains touch scrolling at the last row and in the backdrop', start, end: endList });
    } finally { await cdp.detach(); }
  } finally { await context.close(); }
}
async function sampleUVs(page) {
  return page.evaluate(() => {
    let found = null; __workspaceObserved.scene.traverse(mesh => { if (found || !mesh.isMesh || !mesh.geometry || !mesh.geometry.attributes.uv || mesh.userData && mesh.userData.viewerHelper) return; const material = Array.isArray(mesh.material) ? mesh.material[0] : mesh.material; const texture = material && (material.uniforms && material.uniforms.uMainTex && material.uniforms.uMainTex.value || material.map); if (!texture) return; if (texture.matrixAutoUpdate) texture.updateMatrix(); const index = mesh.geometry.index, uv = mesh.geometry.attributes.uv; const triangles = []; for (let face = 0; face < 3; face++) { const points = []; for (let k = 0; k < 3; k++) { const v = index ? index.getX(face * 3 + k) : face * 3 + k, p = new THREE.Vector2(uv.getX(v), uv.getY(v)); texture.transformUv(p); points.push([p.x, p.y]); } triangles.push(points); } found = triangles; }); if (!found) throw Error('No rendered source UV mesh'); return found;
  });
}
const centroid = points => [points.reduce((sum, p) => sum + p[0], 0) / 3 * fixture.width, points.reduce((sum, p) => sum + p[1], 0) / 3 * fixture.height];
function coveredCell(points, x, y) {
  for (const [axis, boundary, above] of [[0,x,true],[0,x+1,false],[1,y,true],[1,y+1,false]]) {
    const output=[]; if(!points.length)return false;
    let previous=points[points.length-1],wasInside=above?previous[axis]>=boundary:previous[axis]<=boundary;
    for(const point of points){const inside=above?point[axis]>=boundary:point[axis]<=boundary;
      if(inside!==wasInside){const fraction=(boundary-previous[axis])/(point[axis]-previous[axis]);output.push([previous[0]+fraction*(point[0]-previous[0]),previous[1]+fraction*(point[1]-previous[1])]);}
      if(inside)output.push(point);previous=point;wasInside=inside;
    }points=output;
  }
  let area=0;for(let i=0;i<points.length;i++){const next=points[(i+1)%points.length];area+=points[i][0]*next[1]-points[i][1]*next[0];}
  return Math.abs(area)>2e-8;
}
function growCoverage(mask) {
  const grown=new Uint8Array(mask.length);
  for(let y=0;y<fixture.height;y++)for(let x=0;x<fixture.width;x++){
    let hit=0;for(let dy=-1;dy<=1&&!hit;dy++)for(let dx=-1;dx<=1&&!hit;dx++){const nx=x+dx,ny=y+dy;if(nx>=0&&ny>=0&&nx<fixture.width&&ny<fixture.height&&mask[ny*fixture.width+nx])hit=1;}
    grown[y*fixture.width+x]=hit;
  }
  return grown;
}
function islandPixelCoverage(triangles) {
  const mask=new Uint8Array(fixture.width*fixture.height),pixels=triangles.map(triangle=>triangle.map(p=>[p[0]*fixture.width,p[1]*fixture.height]));
  for(let y=0;y<fixture.height;y++)for(let x=0;x<fixture.width;x++)if(pixels.some(points=>coveredCell(points,x,y)))mask[y*fixture.width+x]=1;
  return mask;
}
async function uvSelection(page) {
  const triangles = await sampleUVs(page), a = centroid(triangles[0]), b = centroid(triangles[2]);
  await page.locator('#viewer-texture-selection-mode').selectOption('replace'); await mode(page, 'select-uv-face'); await pixel(page, ...a); const face = await state(page); assert(face.selection.selectionActive && face.selection.selectedPixels > 0); assert.equal(face.lastUVSelection.faceCount, 1, 'actual face tool selected exactly one source triangle');
  await mode(page, 'select-uv-island'); await pixel(page, ...a); const island = await state(page); assert(island.selection.selectedPixels > face.selection.selectedPixels, 'UV island adds the connected neighboring triangle'); assert.equal(island.lastUVSelection.faceCount, 2, 'island follows the shared UV edge and excludes the separate triangle');
  await page.evaluate(() => { document.getElementById('viewer-uv-move-panel').open = true; });
  assert.match(await page.locator('#viewer-texture-uv-move-count').textContent(), /\b2$/);
  assert(await page.locator('#viewer-texture-uv-move-apply').isEnabled());
  await page.evaluate(() => { document.getElementById('viewer-uv-move-panel').open = false; });
  const exact=islandPixelCoverage(triangles.slice(0,2)),exactPixels=exact.reduce((sum,value)=>sum+value,0),coverage=growCoverage(exact),coveredPixels=coverage.reduce((sum,value)=>sum+value,0);
  assert.equal(island.lastUVSelection.grow,1,'UV island selection grows one texel'); assert.equal(face.lastUVSelection.grow,0,'UV face selection keeps the exact covered texels');
  assert(coveredPixels>exactPixels); assert.equal(island.selection.selectedPixels,coveredPixels,'UV island selects its partially covered texels plus a one-texel ring');
  await page.locator('#viewer-texture-selection-mode').selectOption('add'); await pixel(page, ...b); const both = (await state(page)).selection.selectedPixels; assert(both > island.selection.selectedPixels, 'add selects the separate UV island');
  await page.locator('#viewer-texture-selection-mode').selectOption('subtract'); await pixel(page, ...b); assert.equal((await state(page)).selection.selectedPixels, island.selection.selectedPixels, 'subtract removes only the second UV island');
  await page.locator('#viewer-texture-undo').click(); await idle(page); assert.equal((await state(page)).selection.selectedPixels, both, 'UV selection remains undoable'); await page.locator('#viewer-texture-redo').click(); await idle(page); assert.equal((await state(page)).selection.selectedPixels, island.selection.selectedPixels);
  await field(page, '#viewer-texture-paint-color', '#ff0000'); await field(page, '#viewer-texture-opacity', 100); await mode(page, 'fill'); await pixel(page, ...a);
  const rgba = await exportedPixels(page); const read = p => rgba.slice((Math.floor(p[1]) * fixture.width + Math.floor(p[0])) * 4, (Math.floor(p[1]) * fixture.width + Math.floor(p[0])) * 4 + 4);
  assert.deepEqual(read(a), [255, 0, 0, 255], 'fill edits selected UV island pixels'); assert.deepEqual(read(b), [70, 120, 190, 255], 'separate UV island pixels remain unchanged');
  let editedBoundaryPixels=0;
  for(let index=0;index<coverage.length;index++){
    const expected=coverage[index]?[255,0,0,255]:fixture.rgba.slice(index*4,index*4+4);
    assert.deepEqual(rgba.slice(index*4,index*4+4),expected,'actual UV-scoped PNG pixel '+index);
    if(coverage[index])editedBoundaryPixels++;
  }
  await shortcut(page, 'Control+z'); assert.equal((await state(page)).editedTextures.length, 0, 'undo restores original texture bytes after UV-scoped fill');
  report.cases.push({ name: 'actual UV face/island selection with add/subtract/undo/redo and scoped PNG pixels', facePixels: face.selection.selectedPixels, islandPixels: island.selection.selectedPixels, bothPixels: both, displayedTriangles: triangles, exactCoveredPixels:exactPixels,islandWithRingPixels:coveredPixels,allCoveredPNGPixelsEdited:editedBoundaryPixels,reference:'positive triangle/pixel intersection area, plus a one-texel ring for UV island' });
}
async function editSmoke(page) {
  const fileSummary = page.locator('.viewer-texture-file-menu > summary'); await fileSummary.click(); assert(await page.locator('.viewer-texture-file-menu').evaluate(e => e.open)); await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.querySelector('.viewer-texture-file-menu').open); await page.waitForFunction(() => document.activeElement === document.querySelector('.viewer-texture-file-menu > summary'));
  assert((await state(page)).expanded, 'Escape closes the active file menu and restores its summary focus without closing the editor');
  await page.locator('#viewer-texture-selection-mode').selectOption('replace'); await rectangle(page, [2, 3, 6, 7]); assert.equal((await state(page)).selection.selectedPixels, 16);
  await shortcut(page, 'Control+c'); assert.equal((await state(page)).editedTextures.length, 0); await shortcut(page, 'Control+x'); assert.equal((await state(page)).editedTextures.length, 1, 'cut still edits selected pixels after UI reparenting');
  await shortcut(page, 'Control+z'); assert.equal((await state(page)).editedTextures.length, 0); await shortcut(page, 'Control+v'); assert((await state(page)).selection.floatingSelection); await shortcut(page, 'Escape'); assert(!(await state(page)).selection.floatingSelection && (await state(page)).expanded, 'Escape cancels pending paste without closing workspace');
  await mode(page, 'brush'); await page.locator('#viewer-texture-open-brush-options').click();
  const hex = page.locator('#viewer-texture-paint-hex'); await hex.fill('#2382BC'); await hex.press('Enter');
  assert.deepEqual((await state(page)).selection.brush.color, [35, 130, 188, 255], 'hex and native swatch share the active brush color');
  await field(page, '#viewer-texture-brush-size', 1); await field(page, '#viewer-texture-softness', 0); await field(page, '#viewer-texture-opacity', 100);
  await pixel(page, 3.5, 4.5); assert.equal((await state(page)).editedTextures.length, 1, 'brush still paints');
  await page.waitForFunction(() => {
    const canvas = document.querySelector('.viewer-texture-layer-thumbnail');
    const rgba = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
    for (let i = 0; i < rgba.length; i += 4) if (rgba[i] === 35 && rgba[i + 1] === 130 && rgba[i + 2] === 188 && rgba[i + 3] === 255) return true;
    return false;
  });
  await shortcut(page, 'Control+z'); assert.equal((await state(page)).editedTextures.length, 0);
  report.cases.push({ name: 'canvas-local marquee/brush, clipboard cut/copy/paste, undo and floating Escape preserve existing editing flows', fileMenuEscapeRestoresInvokerWithoutClosingEditor: true });
  await page.locator('.viewer-texture-navigator > summary').click(); await frames(page);
  const navigator = page.locator('#viewer-texture-navigator-preview');
  assert.deepEqual(await navigator.locator('canvas').evaluate(canvas => Array.from(canvas.getContext('2d').getImageData(108,54,1,1).data)), [70,120,190,255], 'navigator shows the committed composite after Undo');
  const zoomBefore = (await state(page)).selection.view.zoom;
  const preview = await navigator.boundingBox(); await navigator.click({ position: { x: preview.width * .62, y: preview.height / 2 } }); await frames(page);
  const recentered = (await state(page)).selection.view;
  assert.equal(recentered.zoom, zoomBefore);
  const canvasWidth = (await page.locator('#viewer-texture-canvas-host canvas:visible').boundingBox()).width;
  assert(Math.abs((canvasWidth / 2 - recentered.x) / (16 * recentered.zoom) - .74) < .04, 'navigator moves the real canvas to the clicked image coordinate');
  await navigator.press('ArrowLeft'); assert((await state(page)).selection.view.x > recentered.x, 'arrow keys move the view from the navigator');
  await page.locator('#viewer-texture-zoom-actual-size').click(); assert.equal((await state(page)).selection.view.zoom, 1);
  await page.locator('.viewer-texture-navigator .viewer-texture-actions > button').first().click();
  await page.locator('.viewer-texture-navigator > summary').click();
  report.cases.push({ name: 'quick brush options with exact hex painting, live layer thumbnail, clickable and keyboard-operated navigator, and 100% zoom' });
}
async function resizeInspector(page) {
  const handle = page.locator('#viewer-texture-inspector-resizer'); await handle.focus(); const before = await snapshot(page); await page.keyboard.press('ArrowLeft'); await page.keyboard.press('ArrowLeft'); await page.keyboard.press('ArrowLeft'); await frames(page); const after = await snapshot(page);
  assert(Math.abs(after.inspector.width - before.inspector.width) >= 16 && Math.abs(after.canvas.width - before.canvas.width) >= 16, 'inspector separator resizes actual canvas and inspector dimensions');
  for (let i = 0; i < 7; i++) { await reveal(page, '#viewer-texture-layer-add'); await page.locator('#viewer-texture-layer-add').click(); await idle(page); }
  await page.locator('#viewer-texture-inspector').evaluate(root => root.querySelectorAll('details').forEach(e => e.open = true)); await frames(page); const stationary = await snapshot(page);
  const scrolled = await page.locator('#viewer-texture-inspector').evaluate(root => { const nodes = [root, ...root.querySelectorAll('*')].filter(e => e.clientHeight && e.scrollHeight > e.clientHeight + 4 && /auto|scroll/.test(getComputedStyle(e).overflowY)); nodes.sort((a, b) => b.scrollHeight - b.clientHeight - (a.scrollHeight - a.clientHeight)); const target = nodes[0]; if (!target) return null; target.scrollTop = target.scrollHeight; return { tag: target.tagName, id: target.id, top: target.scrollTop, max: target.scrollHeight - target.clientHeight }; });
  assert(scrolled && scrolled.top > 0, 'layer/inspector contents scroll independently'); await frames(page); const later = await snapshot(page); assert(Math.abs(later.canvas.y - stationary.canvas.y) < 1 && Math.abs(later.rail.y - stationary.rail.y) < 1, 'inspector scrolling does not move canvas or mode rail');
  report.cases.push({ name: 'accessible inspector separator and independent property/layer scrolling', before, after, scrolled });
  for (let i = 0; i < 7; i++) { await page.locator('#viewer-texture-undo').click(); await idle(page); }
}
async function resizeCanvasPersistence(page) {
  await page.evaluate(() => ModelViewer.getTextureTools().setExpanded(false)); await frames(page); const handle = page.locator('#viewer-texture-canvas-resizer'); await handle.scrollIntoViewIfNeeded(); await handle.focus(); const before = (await snapshot(page)).canvas.height;
  for (let i = 0; i < 3; i++) await page.keyboard.press('ArrowDown'); await frames(page); let after = (await snapshot(page)).canvas.height;
  if (Math.abs(after - before) < 16) { for (let i = 0; i < 3; i++) await page.keyboard.press('ArrowUp'); await frames(page); after = (await snapshot(page)).canvas.height; }
  assert(Math.abs(after - before) >= 16, 'canvas separator changes actual visible canvas height');
  await load(page); await frames(page); const reloaded = (await snapshot(page)).canvas.height; assert(Math.abs(reloaded - after) <= 2, 'canvas height persists across reload/reopening the model');
  report.cases.push({ name: 'keyboard canvas-height resizing persists across app-page reload', before, after, reloaded });
}
async function compactWorkspace(page) {
  await page.evaluate(() => localStorage.setItem('elichika.texture.workspace.v2', JSON.stringify({ expandedHeight: 360 })));
  await load(page);
  const expand = page.locator('#viewer-texture-expand');
  const settings = page.locator('#viewer-texture-toggle-inspector');
  for (const viewport of [{ width: 390, height: 620 }, { width: 740, height: 360 }, { width: 844, height: 390 }]) {
    await page.setViewportSize(viewport);
    await (await reveal(page, '#viewer-texture-expand')).click();
    await frames(page);
    const editor = await page.locator('#viewer-texture-tools').boundingBox();
    const before = await snapshot(page);
    assert(editor.height >= viewport.height - 16, 'compact expansion uses the viewport despite a saved desktop height: ' + JSON.stringify(editor));
    canvasFirst(before, viewport.width + '×' + viewport.height);
    assert(before.canvas.height >= viewport.height * .52, 'the expanded image has room to work');
    const view = (await state(page)).selection.view;
    assert(Math.abs(view.zoom * fixture.width - (Math.min(before.canvas.width, before.canvas.height) - 16)) < 2, 'the image is fitted to the available canvas');
    await settings.click();
    await frames(page);
    const after = await snapshot(page);
    assert(after.inspectorOpen, 'the settings overlay is accessible');
    assert.deepEqual(after.canvas, before.canvas, 'opening settings does not push or resize the canvas');
    assert(await page.locator('#viewer-texture-brush-size').isVisible(), 'compact brush controls remain accessible');
    await page.keyboard.press('Escape');
    await frames(page);
    assert.deepEqual((await snapshot(page)).canvas, before.canvas);
    assert(!(await snapshot(page)).inspectorOpen && (await state(page)).expanded, 'Escape dismisses the drawer before exiting the editor');
    assert(await settings.evaluate(e => document.activeElement === e));
    await expand.click();
    await frames(page);
    report.cases.push({ name: 'compact viewport ignores desktop height and keeps the canvas stable with settings open', viewport, canvas: before.canvas });
  }
  await page.setViewportSize({ width: 390, height: 620 });
  await (await reveal(page, '#viewer-texture-expand')).click();
  await frames(page);
  const before = await snapshot(page);
  await page.setViewportSize({ width: 844, height: 390 });
  await frames(page);
  const after = await snapshot(page);
  assert((await state(page)).expanded && after.canvas.width > before.canvas.width, 'rotating leaves the expanded editor open');
  const fitted = (await state(page)).selection.view;
  assert(Math.abs(fitted.zoom * fixture.width - (Math.min(after.canvas.width, after.canvas.height) - 16)) < 2, 'Fit follows the rotated canvas');
  await page.locator('.viewer-texture-view-bar').getByRole('button', { name: '확대', exact: true }).click();
  await frames(page);
  const zoomed = (await state(page)).selection.view;
  assert(zoomed.zoom > fitted.zoom, 'manual zoom overrides Fit');
  await page.setViewportSize({ width: 390, height: 620 });
  await frames(page);
  assert.deepEqual((await state(page)).selection.view, zoomed, 'viewport changes preserve manual zoom and pan');
  report.cases.push({ name: 'rotation refits the image or preserves a manually adjusted view', before: before.canvas, after: after.canvas });

  const tablet = { width: 800, height: 840 };
  await page.setViewportSize(tablet);
  await page.locator('#viewer-texture-tab-costume').click();
  await frames(page);
  const costume = await snapshot(page);
  canvasFirst(costume, 'touch tablet costume color');
  assert(costume.canvas.height >= tablet.height * .60, 'the costume color actions leave most of the tablet height to the image');
  assert(await page.locator('#viewer-texture-apply').isVisible(), 'Apply color stays beside the canvas');
  const viewMenu = page.locator('.viewer-texture-view-options > summary');
  await viewMenu.click();
  await page.locator('#viewer-texture-show-selection').uncheck();
  assert(!(await state(page)).selection.selectionVisible, 'selection display remains operable in the compact View menu');
  report.cases.push({ name: 'tablet costume color leaves most of the screen for editing, with working View options', viewport: tablet, canvas: costume.canvas });
}
(async () => { try {
  server = await startServer(); browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_EXECUTABLE || '/usr/bin/chromium', args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
  await embeddedInspectorLayout();
  await embeddedInspectorScroll();
  for (const profile of [{ name: 'desktop', width: 1440, height: 900 }, { name: 'phone', width: 390, height: 844, touch: true }]) {
    const context = await browser.newContext({ viewport: { width: profile.width, height: profile.height }, hasTouch: !!profile.touch }); const page = await context.newPage(); currentPage = page; page.setDefaultTimeout(25000); page.on('pageerror', e => report.errors.push(String(e.stack || e))); await page.addInitScript(() => localStorage.setItem('sifas_lang', 'ko'));
    await observeScene(page);
    await load(page, profile.touch); await page.locator('#viewer-texture-workbench').waitFor(); await page.evaluate(() => ModelViewer.getTextureTools().setExpanded(true)); await frames(page); const initial = await snapshot(page); canvasFirst(initial, profile.name); assert.equal(initial.inspectorOpen, !profile.touch, 'expanded inspector defaults suit the screen size'); await page.screenshot({ path: path.join(evidence, profile.name + '-workspace-initial.png') });
    report.profiles.push({ profile, initial }); report.cases.push({ name: profile.name + ': initial dominant canvas and adjacent visible interaction tools', visibleCanvasAreaFraction: initial.visibleCanvasAreaFraction, canvasWorkbenchAreaFraction: initial.canvasWorkbenchAreaFraction });
    await toolHelp(page, !!profile.touch);
    if (profile.touch) await paintFirstOnTouch(page);
    if (!profile.touch) { await uvSelection(page); await editSmoke(page); await page.screenshot({ path: path.join(evidence, 'desktop-workspace-editing.png') }); await resizeInspector(page); await resizeCanvasPersistence(page); }
    else { await mode(page, 'pan'); const c = await page.locator('#viewer-texture-canvas-host canvas:visible').boundingBox(), before = (await state(page)).selection.view; await page.mouse.move(c.x + c.width / 2, c.y + c.height / 2); await page.mouse.down(); await page.mouse.move(c.x + c.width / 2 + 20, c.y + c.height / 2 + 15, { steps: 5 }); await page.mouse.up(); await frames(page); const after = (await state(page)).selection.view; assert(before.x !== after.x || before.y !== after.y, 'phone local pan mode moves the actual texture view'); report.cases.push({ name: 'phone canvas-local pan switches interaction without scrolling away' }); await compactWorkspace(page); }
    if (profile.touch) {
      const blush = page.locator('#viewer-texture-tab-blush'); await blush.tap(); await frames(page);
      assert((await state(page)).blush.tabVisible && !(await state(page)).blush.eligible.length);
      assert.match(await page.locator('#viewer-texture-blush-status').textContent(), /머리 텍스쳐가 없습니다/);
      assert(await page.locator('#viewer-texture-blush-apply').isDisabled());
      report.cases.push({ name: 'phone shows the blush tab and explains why a body-only model cannot use it' });
    }
    await context.close(); currentPage = null;
  }
  assert.deepEqual(report.errors, []); assert.equal(hash(fs.readFileSync(source)), fixtureHash); report.sourceAfter = sourceHashes(); assert.deepEqual(report.sourceAfter, report.sourceBefore, 'relevant production source stayed fixed during proof'); report.status = 'PASS';
} catch (error) { report.status = 'FAIL'; report.error = String(error.stack || error); if (currentPage) { try { report.failureState = await state(currentPage); await currentPage.screenshot({ path: path.join(evidence, 'failure.png') }); } catch (_) {} } throw error;
} finally { if (browser) await browser.close(); if (server) { server.child.kill('SIGTERM'); server.stream.end(); } fs.writeFileSync(path.join(evidence, 'report.json'), JSON.stringify(report, null, 2) + '\n'); console.log(JSON.stringify({ status: report.status, cases: report.cases.length, evidence, error: report.error })); }
})().catch(() => process.exitCode = 1);
