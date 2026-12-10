/* Actual picker -> donor WebGL -> Unity graft -> immutable output -> reopen. */
const assert = require('assert');
const fs = require('fs');
const net = require('net');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const { spawn, spawnSync } = require('child_process');
const { chromium } = require('playwright');
const product = path.resolve(__dirname, '..');
const python = process.env.VIEWER_PYTHON || 'python3';
const evidence = process.env.EVIDENCE_DIR || fs.mkdtempSync(path.join(os.tmpdir(), 'viewer-transplants-evidence-'));
const library = fs.mkdtempSync(path.join(os.tmpdir(), 'viewer-transplants-library-'));
const models = path.join(library, 'extracted/3d_model');
fs.mkdirSync(models, { recursive: true }); fs.mkdirSync(evidence, { recursive: true });
const source = path.join(models, 'wearer.unity'), donor = path.join(models, 'donor.unity');
const realRoot = process.env.VIEWER_REAL_COSTUME_ROOT;
const meshGrafts = process.env.VIEWER_GRAFT_MESH_EDITS === '1';
let realModels = null;
if (realRoot) {
  const find = suit => path.join(realRoot, fs.readdirSync(realRoot).find(name => name.startsWith('gl-' + suit + '-')), 'ch0101_suit' + suit + '_primary.unity');
  realModels = { wearer: find('101011001'), donor: find('310109'), part: find('401013001') };
}
const generated = spawnSync(python, ['-c', 'import sys;from pathlib import Path;from test_viewer_transplants import costume_fixture;raw=costume_fixture();Path(sys.argv[1]).write_bytes(raw);Path(sys.argv[2]).write_bytes(raw)', source, donor],
  { cwd: product, encoding: 'utf8', env: { ...process.env, PYTHONPATH: product + path.delimiter + __dirname } });
assert.equal(generated.status, 0, generated.stderr);
if (realModels) { fs.copyFileSync(realModels.wearer, source); fs.copyFileSync(realModels.donor, donor); }
const hash = file => crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
const original = hash(source); let donorOriginal = hash(donor);
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const report = { status: 'RUNNING', scope: realModels ? 'Actual downloaded GL Summer Splash / Winter Uniform / Midnight Wolf; real HTTP, UnityFS and Chromium WebGL' : 'Real local HTTP, neutral UnityFS, Chromium WebGL and legacy graft algorithms', cases: [] };
let server, browser, page;
async function start() {
  const socket = net.createServer(); await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port; await new Promise(resolve => socket.close(resolve));
  const logs = fs.createWriteStream(path.join(evidence, 'server.log'));
  const child = spawn(python, ['-m', 'webtools', '--no-browser', '--host', '127.0.0.1', '--port', String(port)],
    { cwd: realModels ? path.dirname(product) : product, env: { ...process.env, PYTHONPATH: product + path.delimiter + path.dirname(product), SUKUSTA_DIR: library }, stdio: ['ignore', 'pipe', 'pipe'] });
  child.stdout.pipe(logs); child.stderr.pipe(logs); const url = 'http://127.0.0.1:' + port;
  for (let i = 0; i < 100; i++) {
    if (child.exitCode !== null) throw Error('Server exited');
    try { if ((await fetch(url + '/api/tools')).ok) return { child, url, logs }; } catch (_) {}
    await wait(100);
  }
  child.kill(); throw Error('Server did not become ready');
}
(async () => {
  try {
    server = await start();
    browser = await chromium.launch({ headless: true, executablePath: process.env.CHROMIUM_EXECUTABLE || undefined,
      args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
    page = await browser.newPage({ viewport: { width: 1440, height: 1000 } }); const errors = [], requests = [];
    if (meshGrafts) await page.addInitScript(() => {
      let api;
      Object.defineProperty(window, 'ViewerMeshTools', { configurable: true, get: () => api, set: value => {
        api = value; const create = value.create;
        value.create = function () { const tool = create.apply(this, arguments); window.__graftMeshTool = tool; return tool; };
      } });
    });
    page.on('pageerror', error => errors.push(String(error)));
    page.on('request', request => { if (request.url().endsWith('/api/viewer/transplant/run')) requests.push(JSON.parse(request.postData())); });
    page.setDefaultTimeout(45000); await page.goto(server.url);
    await page.waitForFunction(() => window.ModelViewer && typeof openModelViewer === 'function');
    report.uvOptionsForm = { defaultPlacement: 'same_position', locales: [] };
    const placementChoices = ['same_position', 'same_position_overwrite', 'same_position_keep_receiver', 'move_to_empty', 'move_to_empty_half', 'move_to_empty_quarter', 'atlas'];
    const oldUVFields = ['reuse_empty_uv', 'relocate_empty_uv', 'upscale_textures_for_uv_reuse'];
    for (const [language, fieldLabel, labels, noPadding, keepReceiver] of [
      ['ko', '텍스처·UV 배치 방식', ['원래 UV 위치 재사용', '원래 UV 위치 재사용 (겹침 덮어쓰기)', '원래 UV 위치 재사용 (받는 의상 색 유지)', '빈 UV 영역으로 이동', '빈 UV 영역으로 이동 (도너 50%)', '빈 UV 영역으로 이동 (도너 25%)', '새 아틀라스로 합치기'], '패딩은 추가하지 않습니다.', '크기는 유지합니다'],
      ['ja', 'テクスチャ・UVの配置方法', ['元のUV位置を再利用', '元のUV位置を再利用（重なりを上書き）', '元のUV位置を再利用（受け側の色を維持）', '空きUV領域へ移動', '空きUV領域へ移動（移植元50%）', '空きUV領域へ移動（移植元25%）', '新しいテクスチャアトラスを作成'], 'パディングは追加しません。', 'サイズは維持します'],
      ['en', 'Texture and UV placement', ['Reuse original UV positions', 'Reuse original UV positions (overwrite)', 'Reuse original UV positions (keep receiver colors)', 'Move into empty UV areas', 'Move into empty UV areas (donor 50%)', 'Move into empty UV areas (donor 25%)', 'Build a new texture atlas'], 'No padding is added.', 'keep their original sizes']
    ]) {
      await page.evaluate(async language => { await changeLang(language); selectTool('costume_part_transplant'); }, language);
      const form = page.locator('#tool-form'), placement = form.locator('#f_uv_placement');
      assert.equal(await form.locator('label[for="f_uv_placement"]').innerText(), fieldLabel);
      assert.equal(await placement.inputValue(), 'same_position');
      assert.deepEqual(await placement.locator('option').evaluateAll(options => options.map(option => option.value)), placementChoices);
      assert.deepEqual(await placement.locator('option').allTextContents(), labels);
      for (const name of oldUVFields) assert.equal(await form.locator('#f_' + name).count(), 0, 'Legacy UV checkboxes are absent from the new form');
      const hints = {};
      for (const choice of placementChoices) {
        await placement.selectOption(choice);
        const params = await page.evaluate(() => collectParams());
        assert.equal(params.uv_placement, choice);
        for (const name of oldUVFields) assert.equal(Object.hasOwn(params, name), false, 'New form sends only the chosen UV method');
        hints[choice] = await placement.locator('xpath=..').locator('.help').innerText();
        assert(hints[choice].includes(choice.endsWith('_half') || choice.endsWith('_quarter') ? keepReceiver : noPadding));
      }
      assert.equal(new Set(Object.values(hints)).size, placementChoices.length - 1, 'The two donor sizes share help and the other methods describe their distinct behavior');
      await placement.selectOption('same_position');
      report.uvOptionsForm.locales.push({ language, fieldLabel, choices: labels, hints, defaultPlacement: 'same_position', legacyCheckboxesAbsent: true, valuesCollected: true });
      await page.evaluate(() => selectTool('lower_body_swap'));
      const lowerPlacement = form.locator('#f_uv_placement');
      assert.equal(await form.locator('label[for="f_uv_placement"]').innerText(), fieldLabel);
      assert.equal(await lowerPlacement.inputValue(), 'atlas');
      assert.deepEqual(await lowerPlacement.locator('option').allTextContents(), labels);
      for (const choice of placementChoices) {
        await lowerPlacement.selectOption(choice);
        assert.equal(await page.evaluate(() => collectParams().uv_placement), choice);
      }
    }
    if (process.env.VIEWER_UV_OPTIONS_ONLY === '1') { assert.deepEqual(errors, []); report.pageErrors = errors; report.status = 'PASS'; return; }
    await page.evaluate(() => { document.getElementById('viewer-auto-face').checked = false; });
    for (const operation of [
      { id: 'viewer-costume-transplant', value: 'costume', button: 'Transplant' },
      { id: 'viewer-part-transplant', value: 'part', button: 'Transplant' },
      { id: 'viewer-lower-transplant', value: 'lower', button: 'Replace lower body' }
    ]) {
      let previewSelectedTriangles = 0, selectedPart = '';
      let chosenPlacement;
      await page.evaluate(source => openModelViewer([source]), source);
      await page.waitForFunction(() => ModelViewer.getState().loaded && !ModelViewer.getState().loading && ModelViewer.getEditingMetadata().available);
      await page.evaluate(() => {
        const fov = document.getElementById('viewer-fov'); fov.value = '47'; fov.dispatchEvent(new Event('input', { bubbles: true }));
        const metadata = ModelViewer.getEditingMetadata(), state = ModelViewer.getAuthoringState();
        const breast = metadata.nodes.find(entry => entry.name === 'BreastSize');
        if (breast) { state.edits.push({ node: breast.node, method: 'node', scale: [1.08, 1.04, .98] }); ModelViewer.restoreAuthoringState(state); }
      });
      if (meshGrafts) {
        assert(!realModels, 'The optional exact mesh regression uses neutral, known original vertices and skin');
        await page.evaluate(async () => {
          const token = ModelViewer.getEditingMetadata().token;
          const response = await fetch('/api/viewer/mesh/inspect', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ token }) });
          if (!response.ok) throw Error(await response.text());
          const mesh = (await response.json()).meshes.find(row => row.available).mesh;
          await __graftMeshTool.restoreEdits({ version: 1, meshes: [{ mesh, deleteFaces: [6],
            positions: [{ vertex: 21, position: [.7, 1.7, .2] }],
            weights: [{ vertex: 21, influences: [[6, .25], [7, .75]] }] }] });
        });
        const applied = await page.evaluate(() => ModelViewer.getState().meshTools);
        assert(applied.dirty); assert.equal(applied.hasUnappliedSelection, false);
        assert.equal(applied.runtime.bindings.reduce((count, mesh) => count + mesh.triangles, 0), 19);
      }
      const before = await page.evaluate(() => ({ state: ModelViewer.getState(), edits: ModelViewer.getAuthoringState() }));
      assert(before.edits.edits.length > 0, 'The pre-transplant body draft must be restored by Undo');
      const panel = page.locator('#' + operation.id);
      if (realModels) { fs.copyFileSync(operation.value === 'part' ? realModels.part : realModels.donor, donor); donorOriginal = hash(donor); }
      await page.evaluate(() => {
        if (window.__captureDonorScenes) return;
        window.__captureDonorScenes = [];
        const Renderer = THREE.WebGLRenderer;
        THREE.WebGLRenderer = new Proxy(Renderer, { construct(target, args) {
          const renderer = Reflect.construct(target, args), render = renderer.render;
          renderer.render = function (scene, camera) {
            const canvas = renderer.domElement;
            if (canvas.closest('.viewer-transplant-stage') && !window.__captureDonorScenes.some(entry => entry.canvas === canvas)) window.__captureDonorScenes.push({ canvas, scene, camera });
            return render.apply(renderer, arguments);
          };
          return renderer;
        } });
      });
      await panel.evaluate(element => { element.open = true; });
      await panel.getByRole('button', { name: 'Choose donor costume', exact: true }).click();
      await page.locator('#picker-entries li').filter({ hasText: 'donor.unity' }).click();
      await page.waitForFunction(({ operation }) => ModelViewer.getState().transplants.donors.some(entry => entry.operation === operation && entry.donor), { operation: operation.value });
      await panel.locator('.viewer-transplant-stage canvas').waitFor({ state: 'visible' });
      if (operation.value === 'part') {
        const targetHint = panel.locator('#viewer-part-transplant-target-mesh-help');
        assert.equal(await panel.locator('label:has(#viewer-part-transplant-target-mesh) > span').innerText(), 'Receiving mesh');
        assert.equal(await targetHint.getAttribute('data-target-kind'), 'body', 'Body stays the default receiving mesh');
        const bodyHint = await targetHint.innerText();
        assert(bodyHint.includes('support an atlas'), 'Body hint says Body meshes support an atlas: ' + bodyHint);
        assert(bodyHint.includes('fixed to the Head bone'), 'Body hint says head-group vertices follow the Head bone: ' + bodyHint);
        assert.equal(await panel.locator('#viewer-part-transplant-target-mesh').getAttribute('aria-describedby'), 'viewer-part-transplant-target-mesh-help');
        const placement = panel.locator('#viewer-part-transplant-uv-placement');
        assert.equal(await placement.inputValue(), 'same_position', 'Original UV position reuse is the default');
        assert.deepEqual(await placement.locator('option').evaluateAll(options => options.map(option => option.value)), placementChoices);
        assert.equal(await page.evaluate(() => ModelViewer.getState().transplants.donors.find(entry => entry.operation === 'part').uvPlacement), 'same_position');
        for (const suffix of ['reuse-empty-uv', 'relocate-empty-uv', 'upscale-textures-for-uv-reuse']) {
          assert.equal(await panel.locator('#viewer-part-transplant-' + suffix).count(), 0, 'The model panel has one UV method selector instead of legacy checkboxes');
        }
        assert.equal(await placement.isDisabled(), false);
        const hint = panel.locator('#viewer-part-transplant-uv-placement-help');
        const sameHint = await hint.innerText();
        assert(sameHint.includes('keep the original UV positions.'));
        assert(sameHint.includes('If those positions are occupied, use a new atlas.'));
        await placement.selectOption('same_position_overwrite');
        assert((await hint.innerText()).includes('overwrite overlapping costume areas'));
        await placement.selectOption('same_position_keep_receiver');
        assert((await hint.innerText()).includes('Retain the receiving pixels where occupied'));
        assert.equal(await page.evaluate(() => ModelViewer.getState().transplants.donors.find(entry => entry.operation === 'part').uvPlacement), 'same_position_keep_receiver');
        await placement.selectOption('atlas');
        assert.equal(await page.evaluate(() => ModelViewer.getState().transplants.donors.find(entry => entry.operation === 'part').uvPlacement), 'atlas');
        const atlasHint = await hint.innerText();
        assert(atlasHint.includes('Combine textures into a new atlas and remap UVs.'));
        await placement.selectOption('move_to_empty');
        assert.equal(await page.evaluate(() => ModelViewer.getState().transplants.donors.find(entry => entry.operation === 'part').uvPlacement), 'move_to_empty');
        const moveHint = await hint.innerText();
        assert(moveHint.includes('Keep main-texture resolution, match auxiliary-map ratios'));
        assert(moveHint.includes('If no space fits, use a new atlas.'));
        chosenPlacement = realModels ? 'move_to_empty' : 'move_to_empty_half';
        await placement.selectOption(chosenPlacement);
        if (!realModels) assert((await hint.innerText()).includes('receiving textures keep their original sizes'));
        assert.equal(new Set([sameHint, atlasHint, moveHint]).size, 3);
        for (const text of [sameHint, atlasHint, moveHint]) assert(text.includes('No padding is added.'));
        if (!realModels) await panel.locator('#viewer-part-transplant-part').selectOption('BreastSize');
        else {
          const canvas = panel.locator('.viewer-transplant-stage canvas');
          await canvas.scrollIntoViewIfNeeded();
          const box = await canvas.boundingBox();
          await page.mouse.move(box.x + box.width * .8, box.y + box.height * .5);
          await page.mouse.down();
          await page.mouse.move(box.x + box.width * .25, box.y + box.height * .5, { steps: 16 });
          await page.mouse.up();
          // Locate an actual visible triangle of the tail using deformed skin
          // positions and verify ray visibility before generating a real tap.
          const target = await page.evaluate(() => {
            const capture = window.__captureDonorScenes.find(entry => entry.canvas.closest('#viewer-part-transplant'));
            if (!capture) return null;
            const meshes = []; capture.scene.traverse(object => { if (object.isSkinnedMesh) meshes.push(object); });
            const rect = capture.canvas.getBoundingClientRect();
            for (const mesh of meshes) {
              const indices = mesh.geometry.index, si = mesh.geometry.attributes.skinIndex, sw = mesh.geometry.attributes.skinWeight;
              for (let i = 0; i < indices.count; i += 3) {
                const face = [0, 1, 2].map(v => indices.getX(i + v));
                const onTail = face.every(v => ['X', 'Y', 'Z', 'W'].reduce((total, axis) => { const bone = mesh.skeleton.bones[si['get' + axis](v)]; return total + (/TailA/.test(bone.userData.originalName || bone.name) ? sw['get' + axis](v) : 0); }, 0) >= .5);
                if (!onTail) continue;
                const world = face.reduce((sum, v) => sum.add(ViewerMeshRuntime.vertexWorld(mesh, v)), new THREE.Vector3()).divideScalar(3);
                const point = world.clone().project(capture.camera);
                const ray = new THREE.Raycaster(); ray.setFromCamera(new THREE.Vector2(point.x, point.y), capture.camera);
                const hits = meshes.map(candidate => ViewerMeshRuntime.raycastMesh(ray.ray, candidate)).filter(Boolean).sort((a, b) => a.distance - b.distance);
                if (hits[0] && hits[0].object === mesh && hits[0].point.distanceTo(world) < .005) return { x: rect.left + (point.x + 1) / 2 * rect.width, y: rect.top + (1 - point.y) / 2 * rect.height };
              }
            }
            return null;
          });
          if (!target) console.log(JSON.stringify(await page.evaluate(() => window.__captureDonorScenes.map(entry => {
            const meshes = []; entry.scene.traverse(o => { if (o.isSkinnedMesh) meshes.push({ name: o.name, boneCount: o.skeleton.bones.length, tails: o.skeleton.bones.filter(b => /Tail/.test(b.userData.originalName || b.name)).map(b => ({ name: b.name, data: b.userData })), map: o.geometry.userData.viewerMesh || o.userData.viewerMesh }); });
            return { connected: entry.canvas.isConnected, parent: entry.canvas.closest('details').id, meshes };
          }))));
          assert(target, 'A visible real donor tail must be pickable');
          await page.mouse.click(target.x, target.y);
          await page.waitForFunction(() => ModelViewer.getState().transplants.donors.some(entry => entry.operation === 'part' && entry.selectedBones.some(name => /^TailA/.test(name)) && entry.selectedTriangles > 0));
          await page.screenshot({ path: path.join(evidence, 'part-direct-pick-preview.png') });
        }
        selectedPart = await page.evaluate(() => ModelViewer.getState().transplants.donors.find(entry => entry.operation === 'part').partRoots[0]);
      }
      if (operation.value === 'lower') {
        const placement = panel.locator('#viewer-lower-transplant-uv-placement');
        assert.equal(await placement.inputValue(), 'atlas', 'Lower-body replacement defaults to its existing atlas layout');
        assert.deepEqual(await placement.locator('option').evaluateAll(options => options.map(option => option.value)), placementChoices);
        assert.equal(await placement.isDisabled(), false);
        await placement.selectOption('same_position');
        assert((await panel.locator('#viewer-lower-transplant-uv-placement-help').innerText()).includes('keep the original UV positions.'));
        chosenPlacement = realModels ? 'same_position' : 'move_to_empty_quarter';
        await placement.selectOption(chosenPlacement);
        assert.equal(await panel.locator('#' + operation.id + '-high').inputValue(), '.92', 'The default upper cut is .92');
        await panel.locator('#' + operation.id + '-low').fill(realModels ? '.38' : '.5');
        if (realModels) await panel.locator('.viewer-transplant-cuts select').nth(1).selectOption('lower_belly');
        const cuts = await page.evaluate(() => ModelViewer.getState().transplants.donors.find(entry => entry.operation === 'lower'));
        assert.equal(cuts.cutLow, realModels ? .38 : .5); assert.equal(cuts.cutHigh, .92);
        assert.equal(cuts.uvPlacement, chosenPlacement);
        assert(cuts.selectedTriangles > 0, 'Exact highlighted donor selection must be nonempty');
        previewSelectedTriangles = cuts.selectedTriangles;
        await panel.scrollIntoViewIfNeeded(); await page.screenshot({ path: path.join(evidence, 'lower-cut-preview.png') });
      }
      await page.waitForFunction(({ id }) => !document.querySelector('#' + id + ' .viewer-primary').disabled, { id: operation.id });
      await panel.getByRole('button', { name: operation.button, exact: true }).click();
      await page.waitForFunction(previous => {
        const state = ModelViewer.getState(); return state.loaded && !state.loading && state.modelId !== previous && state.loadedPaths[0].includes('/transplant-');
      }, before.state.modelId);
      const after = await page.evaluate(() => ModelViewer.getState());
      const output = after.loadedPaths[0]; assert(fs.existsSync(output)); assert.notEqual(output, source);
      assert.equal(hash(source), original, 'The original wearer remains byte-identical');
      assert.equal(hash(donor), donorOriginal, 'The original donor remains byte-identical');
      assert.equal(requests.at(-1).state.edits.length, before.edits.edits.length);
      assert.equal(requests.at(-1).operation, operation.value);
      assert.equal(requests.at(-1).matchSkin, false, 'Colour correction is opt-in');
      assert.equal(requests.at(-1).skinOnly, true);
      if (meshGrafts) {
        assert.deepEqual(requests.at(-1).mesh_state, before.state.meshTools.edits, 'The actual HTTP request includes every source-bound mesh change');
        assert.deepEqual(after.meshTools.edits.meshes, [], 'Reloaded graft contains baked mesh data and no duplicate live draft');
        const mesh = await page.evaluate(async () => {
          const token = ModelViewer.getEditingMetadata().token;
          async function request(endpoint, value) { const response = await fetch('/api/viewer/mesh/' + endpoint, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(value) }); if (!response.ok) throw Error(await response.text()); return response.json(); }
          const identity = (await request('inspect', { token })).meshes.find(row => row.available).mesh;
          return request('data', { token, mesh: identity });
        });
        if (operation.value !== 'costume') {
          mesh.positions[21].forEach((actual, index) => assert(Math.abs(actual - [.7, 1.7, .2][index]) < 1e-6, 'Retained wearer vertex position is serialized'));
          assert(!mesh.triangles.some(face => face.slice().sort((a, b) => a - b).join(',') === '18,19,20'), 'Deleted wearer head triangle remains absent');
          assert(mesh.skin[21].some(([bone, weight]) => bone === 6 && Math.abs(weight - .25) < 1e-6));
          assert(mesh.skin[21].some(([bone, weight]) => bone === 7 && Math.abs(weight - .75) < 1e-6));
        } else assert.equal(mesh.triangles.length, 20, 'A full costume transplant replaces Body geometry with the chosen donor');
      }
      if (operation.value === 'part') {
        assert.equal(requests.at(-1).partRoot, selectedPart); assert.equal(requests.at(-1).partSelectionMode, 'bones'); assert(requests.at(-1).partRoots.includes(selectedPart));
        assert.equal(requests.at(-1).uvPlacement, chosenPlacement, 'The chosen move method reaches the actual graft request');
        for (const name of ['reuseEmptyUV', 'relocateEmptyUV', 'upscaleTexturesForUVReuse']) assert.equal(Object.hasOwn(requests.at(-1), name), false, 'The new request carries one UV method');
      }
      if (operation.value === 'lower') {
        assert.equal(requests.at(-1).cutLow, realModels ? .38 : .5); assert.equal(requests.at(-1).cutHigh, .92);
        assert.equal(requests.at(-1).uvPlacement, chosenPlacement, 'Lower-body placement reaches the actual graft request');
        assert((await panel.locator('.viewer-transplant-log').innerText()).includes('one game-compatible submesh'));
        const selected = (await panel.locator('.viewer-transplant-log').innerText()).match(/donor take: (\d+) tris/);
        assert(selected); assert.equal(Number(selected[1]), previewSelectedTriangles, 'Preview and written donor triangle counts match');
      }
      await page.screenshot({ path: path.join(evidence, operation.value + '-result.png') });
      await page.waitForFunction(() => ModelViewer.getState().transplants.undoCount === 1 && !ModelViewer.getState().transplants.busy);
      await panel.getByRole('button', { name: 'Undo transplant', exact: true }).click();
      await page.waitForFunction(source => ModelViewer.getState().loadedPaths[0] === source && !ModelViewer.getState().loading && !ModelViewer.getState().transplants.busy, source);
      const undone = await page.evaluate(() => ({ state: ModelViewer.getState(), edits: ModelViewer.getAuthoringState() }));
      assert.deepEqual(undone.state.loadedPaths, before.state.loadedPaths, 'Undo restores original inputs');
      assert.deepEqual(undone.state.loadedArchiveVariants, before.state.loadedArchiveVariants, 'Undo restores costume variant');
      assert.equal(undone.state.loadedAutoFace, before.state.loadedAutoFace, 'Undo restores automatic face selection');
      assert.equal(undone.state.stats.triangles, before.state.stats.triangles);
      assert.deepEqual(undone.edits, before.edits, 'Undo restores unsaved body authoring');
      if (meshGrafts) {
        assert.deepEqual(undone.state.meshTools.edits, before.state.meshTools.edits, 'Undo restores unsaved deletion, positions and weights');
        assert.equal(undone.state.meshTools.runtime.bindings.reduce((count, mesh) => count + mesh.triangles, 0), 19, 'Undo restores the applied GPU deletion');
      }
      assert.deepEqual(undone.state.rig.bones, before.state.rig.bones, 'Undo restores actual live bone transforms');
      assert.deepEqual(undone.state.camera, before.state.camera, 'Undo restores camera');
      assert.equal(undone.state.transplants.undoCount, 0); assert.equal(undone.state.transplants.redoCount, 1);
      assert.equal(hash(source), original); assert.equal(hash(donor), donorOriginal);
      await page.screenshot({ path: path.join(evidence, operation.value + '-undo.png') });
      await panel.getByRole('button', { name: 'Redo transplant', exact: true }).click();
      await page.waitForFunction(output => ModelViewer.getState().loadedPaths[0] === output && !ModelViewer.getState().loading && !ModelViewer.getState().transplants.busy, output);
      assert.equal((await page.evaluate(() => ModelViewer.getState())).stats.triangles, after.stats.triangles);
      if (meshGrafts) assert.deepEqual((await page.evaluate(() => ModelViewer.getState())).meshTools.edits.meshes, [], 'Redo opens the baked graft once');
      report.cases.push({ operation: operation.value, currentEdits: requests.at(-1).state.edits.length, output, triangles: after.stats.triangles, previewSelectedTriangles, undoRestoredOriginal: true, authoringRestored: true, cameraRestored: true, redoRestoredOutput: true, originalUnchanged: true, donorUnchanged: true,
        ...(operation.value === 'part' ? { uvPlacement: requests.at(-1).uvPlacement, defaultPlacement: 'same_position', legacyCheckboxesAbsent: true, atlasChoiceVerified: true, uvMethodHelpChanged: true } : {}),
        ...(operation.value === 'lower' ? { uvPlacement: requests.at(-1).uvPlacement, defaultPlacement: 'atlas' } : {}),
        ...(meshGrafts ? { meshChannelSent: true, meshDraftRestoredByUndo: true, bakedOnceOnRedo: true, retainedGeometryVerified: operation.value !== 'costume' } : {}) });
    }
    if (!realModels) {
      await page.evaluate(source => openModelViewer([source]), source);
      await page.waitForFunction(() => ModelViewer.getState().loaded && !ModelViewer.getState().loading);
      assert.equal((await page.evaluate(() => ModelViewer.getState())).transplants.undoCount, 0, 'External model open resets transplant history');
      const panel = page.locator('#viewer-costume-transplant'); await panel.evaluate(node => { node.open = true; });
      const chain = [];
      for (let index = 0; index < 9; index++) {
        const previous = await page.evaluate(() => ModelViewer.getState().modelId);
        await panel.getByRole('button', { name: 'Transplant', exact: true }).click();
        await page.waitForFunction(previous => { const s = ModelViewer.getState(); return s.loaded && !s.loading && !s.transplants.busy && s.modelId !== previous; }, previous);
        chain.push((await page.evaluate(() => ModelViewer.getState())).loadedPaths[0]);
      }
      assert.equal((await page.evaluate(() => ModelViewer.getState())).transplants.undoCount, 8);
      // Fail one actual restore request. It must keep both displayed geometry
      // and the history entry so the user can retry.
      const originalResult = chain.at(-1);
      await page.route('**/api/viewer/prepare', route => route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ error: 'Injected restore transport failure' }) }), { times: 1 });
      await panel.getByRole('button', { name: 'Undo transplant', exact: true }).click();
      await page.waitForFunction(() => !ModelViewer.getState().loading && !ModelViewer.getState().transplants.busy);
      const failed = await page.evaluate(() => ModelViewer.getState());
      assert.equal(failed.loadedPaths[0], originalResult); assert.equal(failed.transplants.undoCount, 8);
      const changedSource = chain.at(-2), unchangedSource = fs.readFileSync(changedSource);
      const altered = spawnSync(python, ['-c', 'import sys,UnityPy;env=UnityPy.load(sys.argv[1]);o=next(o for o in env.objects if o.type.name=="GameObject");t=o.read_typetree();t["m_Name"]+="_changed";o.save_typetree(t);open(sys.argv[1],"wb").write(env.file.save(packer="original"))', changedSource], { encoding: 'utf8' });
      assert.equal(altered.status, 0, altered.stderr);
      await panel.getByRole('button', { name: 'Undo transplant', exact: true }).click();
      await page.waitForFunction(() => !ModelViewer.getState().loading && !ModelViewer.getState().transplants.busy);
      const mismatched = await page.evaluate(() => ModelViewer.getState());
      assert.equal(mismatched.loadedPaths[0], originalResult); assert.equal(mismatched.transplants.undoCount, 8);
      assert((await panel.locator('[role="status"]').innerText()).includes('original model files changed'));
      fs.writeFileSync(changedSource, unchangedSource);
      for (let index = 0; index < 8; index++) {
        const previous = await page.evaluate(() => ModelViewer.getState().loadedPaths[0]);
        await panel.getByRole('button', { name: 'Undo transplant', exact: true }).click();
        await page.waitForFunction(previous => { const s = ModelViewer.getState(); return !s.loading && !s.transplants.busy && s.loadedPaths[0] !== previous; }, previous);
      }
      const bounded = await page.evaluate(() => ModelViewer.getState());
      assert.equal(bounded.loadedPaths[0], chain[0]); assert.equal(bounded.transplants.undoCount, 0); assert.equal(bounded.transplants.redoCount, 8);
      // A job completing after a separate source was opened stays a saved file.
      await page.evaluate(source => openModelViewer([source]), source);
      await page.waitForFunction(() => !ModelViewer.getState().loading);
      const started = page.waitForRequest(request => request.url().endsWith('/api/viewer/transplant/run'));
      await panel.getByRole('button', { name: 'Transplant', exact: true }).click(); await started;
      await page.evaluate(donor => openModelViewer([donor]), donor);
      await page.waitForFunction(donor => { const s = ModelViewer.getState(); return !s.loading && !s.transplants.busy && s.loadedPaths[0] === donor; }, donor);
      const stale = await page.evaluate(() => ModelViewer.getState());
      assert.equal(stale.transplants.undoCount, 0);
      report.history = { limit: 8, repeatedGrafts: 9, undid: 8, failedRestoreRetainedModelAndHistory: true, changedSourceRefusedBeforeCommit: true, externalOpenClearedHistory: true, staleJobKeptNewSelection: true };
    }
    assert.deepEqual(errors, []); report.pageErrors = errors; report.status = 'PASS';
  } catch (error) {
    report.status = 'FAIL'; report.error = error.stack || String(error); process.exitCode = 1;
    if (page) {
      report.failureState = await page.evaluate(() => ({ state: ModelViewer.getState(), panels: Array.from(document.querySelectorAll('.viewer-transplant-panel')).map(node => ({ id: node.id, text: node.innerText })) })).catch(() => null);
      await page.screenshot({ path: path.join(evidence, 'failure.png') }).catch(() => {});
    }
  }
  finally {
    if (browser) await browser.close(); if (server) { server.child.kill('SIGTERM'); server.logs.end(); }
    fs.writeFileSync(path.join(evidence, 'report.json'), JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify({ status: report.status, evidence, error: report.error }));
  }
})();
