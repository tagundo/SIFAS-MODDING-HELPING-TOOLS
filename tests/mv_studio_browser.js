/* Shared MV workbench, a real local GLB/ZIP round-trip and a synthetic game catalog. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const net = require('node:net');
const path = require('node:path');
const { spawn } = require('node:child_process');
const { chromium } = require('playwright');
const { fixture } = require('./viewer_rig_browser');

const library = fs.mkdtempSync(path.join(os.tmpdir(), 'mv-studio-library-'));
const modded = path.join(library, 'modded');
const evidence = process.env.EVIDENCE_DIR || fs.mkdtempSync(path.join(os.tmpdir(), 'mv-studio-browser-'));
const modelName = 'stage-fixture.glb';
const stageTimelineName = 'authored-stage.btlb';
fs.mkdirSync(modded, { recursive: true });
fs.mkdirSync(evidence, { recursive: true });
fs.writeFileSync(path.join(modded, modelName), fixture({ stageTakes: true }).glb);
const btlb = Buffer.alloc(92);
btlb.write('BTL\0');
// Header, one track, and two event references. The first command holds four raw payload bytes.
[1, 2, 2, 0, 0, 6, 42, 2, 0, 1, 0, 1, 20].forEach((value, index) => btlb.writeUInt32LE(value, 4 + index * 4));
btlb.writeUInt32LE(90, 56); btlb.writeUInt32LE(45, 60);
btlb.writeUInt16LE(50, 64); btlb.writeUInt16LE(4, 66); btlb.writeUInt32LE(892, 68);
btlb.writeUInt32LE(0x00070002, 72);
btlb.writeUInt32LE(240, 76); btlb.writeUInt16LE(317, 84);
fs.writeFileSync(path.join(modded, stageTimelineName), btlb);
const wav = Buffer.alloc(44 + 160000);
wav.write('RIFF', 0); wav.writeUInt32LE(wav.length - 8, 4); wav.write('WAVEfmt ', 8);
wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
wav.writeUInt32LE(8000, 24); wav.writeUInt32LE(16000, 28); wav.writeUInt16LE(2, 32);
wav.writeUInt16LE(16, 34); wav.write('data', 36); wav.writeUInt32LE(wav.length - 44, 40);
fs.writeFileSync(path.join(modded, 'soundtrack.wav'), wav);

async function startServer() {
  const socket = net.createServer();
  await new Promise(resolve => socket.listen(0, '127.0.0.1', resolve));
  const port = socket.address().port;
  await new Promise(resolve => socket.close(resolve));
  const processLog = fs.openSync(path.join(evidence, 'server.log'), 'w');
  const processHandle = spawn(process.env.VIEWER_PYTHON || 'python3', ['-B', '-m', 'webtools', '--no-browser', '--port', String(port)], {
    cwd: path.resolve(__dirname, '..'), env: { ...process.env, SUKUSTA_DIR: library }, stdio: ['ignore', processLog, processLog],
  });
  fs.closeSync(processLog);
  const url = 'http://127.0.0.1:' + port;
  for (let count = 0; count < 100; count++) {
    try { if ((await fetch(url + '/api/tools')).ok) return { processHandle, url }; } catch (_) {}
    if (processHandle.exitCode !== null) break;
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  processHandle.kill();
  throw new Error('Isolated workbench did not start');
}

async function chooseLocal(page, folder, file) {
  await page.locator('#mv-open').click();
  await chooseFile(page, folder, file);
}

async function chooseFile(page, folder, file) {
  await page.waitForFunction(expected => document.getElementById('picker-crumb').textContent === expected, folder);
  await page.locator('#picker-entries li').filter({ hasText: file }).click();
}

// MV-only song registration panel (mv-studio-register.js) on mocked routes: defaults, project audio
// decoded and uploaded as 44.1 kHz stereo PCM with the offset trimmed, the missing-iOS consent,
// the register-job payload, the success text, "fix" for a legacy song and the base MV picker.
async function registrationControls(page) {
  const project = await page.evaluate(() => MVStudio.getState().project);
  const soundtrack = { origin: 'project', offset: project.soundtrack.offset, duration: project.soundtrack.duration,
    url: project.soundtrack.url };
  let unbased = false, modBase = false;
  // A mod project on a chosen base: both originals are local, the iOS bake fails (OTHER_PLATFORM_FAILED).
  const modPlan = () => ({
    region: 'gl', base: { liveId: 13, assetId: 35, title: '다른 노래', stage: '별빛 무대', fixed: false, registered: false },
    song: null, targets: [], target: 'new', title: 'MV Studio sample', credit: '',
    platforms: { android: { status: 'local' }, ios: { status: 'local' } }, projectPlatform: 'android',
    timeline: { native: true, kind: 'mod', unchanged: false, bake: ['android', 'ios'], download: [], missing: [], keep: [] },
    edits: { cameraShots: 0, values: 1, timing: 0, clips: 1, follow: false }, notInGame: [], blocked: [], warnings: [],
    audio: { default: 'base', encoder: true, soundtrack, beat: null, previewStart: 0 }, jacket: { default: 'base' },
    encoder: true, managedRestart: false,
  });
  const plan = () => modBase ? modPlan() : unbased ? {
    region: 'gl', base: null, song: null, targets: [], target: 'new', title: 'MV Studio sample', credit: '', platforms: {},
    projectPlatform: null, timeline: { native: false, unchanged: true, bake: [], download: [], missing: [], keep: [] },
    edits: {}, notInGame: [], blocked: [{ message: 'Choose the base MV.' }], warnings: [],
    audio: { default: 'base', encoder: true, soundtrack, beat: null, previewStart: 0 }, jacket: { default: 'base' }, encoder: true,
  } : {
    region: 'gl', base: { liveId: 12, assetId: 34, title: 'MV Studio sample', stage: '별빛 무대', fixed: true, registered: false },
    song: null, targets: [], target: 'new', title: 'MV Studio sample', credit: '',
    platforms: { android: { status: 'project' }, ios: { status: 'download', bytes: 314572 } }, projectPlatform: 'android',
    timeline: { native: true, unchanged: false, bake: ['android', 'ios'], download: ['ios'], missing: [], keep: [] },
    edits: { cameraShots: 1, values: 2, timing: 1, clips: 3, follow: false }, notInGame: [{ message: 'Member positions' }],
    blocked: [], warnings: [], audio: { default: 'project', encoder: true, soundtrack, beat: null, previewStart: 0 },
    jacket: { default: 'base' }, encoder: true, managedRestart: false,
  };
  const plans = [], jobs = [], sequence = [];
  let pcm = null;
  await page.route('**/api/mv-studio/registration-plan?*', (route) => { plans.push(route.request().postDataJSON()); sequence.push('plan');
    return route.fulfill({ json: plan() }); });
  await page.route('**/api/mv-studio/songs?*', (route) => route.fulfill({ json: { region: 'gl', encoder: true, managedRestart: false,
    songs: [{ liveId: 93000, region: 'gl', title: '옛 등록 곡', visible: false, actions: ['fix', 'remove'], templateAssetId: 34,
      platforms: { android: 'stock', ios: 'stock' }, updatedAt: 1764000000 }] } }));
  await page.route('**/api/mv-studio/pcm?*', (route) => { pcm = route.request().postDataBuffer();
    return route.fulfill({ json: { name: 'a'.repeat(32) + '.wav', duration: 9.25 } }); });
  await page.route('**/api/mv-studio/register-job?*', (route) => { jobs.push(route.request().postDataJSON()); sequence.push('job');
    return route.fulfill({ json: { job_id: 'job' + jobs.length } }); });
  const stream = (events) => events.map((event) => 'data: ' + JSON.stringify(event) + '\n\n').join('');
  await page.route('**/api/jobs/job1/events', (route) => route.fulfill({ headers: { 'Content-Type': 'text/event-stream' }, body: stream([
    { type: 'mv-stage', stage: 'check', label: 'Checking the base MV originals', index: 0, total: 3 },
    { type: 'mv-stage', stage: 'android', label: 'Building the Android timeline', index: 1, total: 3 },
    { type: 'mv-song', mode: 'new', changed: true, restart: 'manual', warnings: [],
      song: { liveId: 93001, region: 'gl', title: 'MV Studio sample' } },
    { type: 'done', status: 'done', summary: 'ok' }]) }));
  await page.route('**/api/jobs/job2/events', (route) => route.fulfill({ headers: { 'Content-Type': 'text/event-stream' }, body: stream([
    { type: 'mv-song', mode: 'update', changed: true, restart: 'manual', warnings: [], song: { liveId: 93000, region: 'gl', title: '옛 등록 곡' } },
    { type: 'done', status: 'done', summary: 'ok' }]) }));
  const otherFailed = 'The edits could not be baked into the iOS original MV. Register for Android only to play the original MV on iOS.';
  await page.route('**/api/jobs/job3/events', (route) => route.fulfill({ headers: { 'Content-Type': 'text/event-stream' }, body: stream([
    { type: 'mv-stage', stage: 'check', label: 'Checking the base MV originals', index: 0, total: 3 },
    { type: 'done', status: 'error', summary: otherFailed }]) }));
  // job4: the Android-only job, held open (no 'done') until finishJob4, then cancelled. job5: the next
  // normal submit, whose iOS bake fails again. job6: Android only again, registered.
  let finishJob4 = false;
  await page.route('**/api/jobs/job4/events', (route) => route.fulfill({ headers: { 'Content-Type': 'text/event-stream' },
    body: 'retry: 100\n\n' + stream([
      { type: 'mv-stage', stage: 'android', label: 'Building the Android timeline', index: 1, total: 3 },
      ...(finishJob4 ? [{ type: 'done', status: 'cancelled', summary: 'MV registration was cancelled.' }] : [])]) }));
  await page.route('**/api/jobs/job5/events', (route) => route.fulfill({ headers: { 'Content-Type': 'text/event-stream' }, body: stream([
    { type: 'mv-stage', stage: 'check', label: 'Checking the base MV originals', index: 0, total: 3 },
    { type: 'done', status: 'error', summary: otherFailed }]) }));
  await page.route('**/api/jobs/job6/events', (route) => route.fulfill({ headers: { 'Content-Type': 'text/event-stream' }, body: stream([
    { type: 'mv-song', mode: 'new', changed: true, restart: 'manual', warnings: [], song: { liveId: 93002, region: 'gl', title: 'MV Studio sample' } },
    { type: 'done', status: 'done', summary: 'ok' }]) }));
  const panel = page.locator('#mv-panel-register');
  assert.equal(await panel.locator(':scope > summary').textContent(), 'MV 전용 곡으로 등록');
  await panel.locator(':scope > summary').click();
  await page.locator('#mv-register-base').filter({ hasText: '별빛 무대' }).waitFor();
  assert.equal(plans[0].project.source.liveId, 12);
  assert.deepEqual(plans[0].unbaked, []);
  assert.equal(await page.locator('#mv-register-title').inputValue(), 'MV Studio sample');
  assert(await page.locator('input[name=mv-register-audio][value=project]').isChecked());
  assert(await page.locator('#mv-register-submit').isDisabled(), 'Project audio needs its BPM first');
  assert.match(await page.locator('#mv-register-plan').textContent(), /카메라 1컷 수정/);
  assert.match(await page.locator('#mv-register-plan').textContent(), /게임에 들어가지 않음: 멤버 위치/);
  assert.doesNotMatch(await page.locator('#mv-register-plan').textContent(), /의상/, 'The outfit hint belongs to the costume note only');
  assert(!(await page.locator('#mv-register-download').isChecked()));
  await page.locator('#mv-register-bpm').fill('120');
  await page.locator('#mv-register-first-beat').fill('0.5');
  const planned = sequence.length;
  await page.locator('#mv-register-submit').click();
  const consent = page.locator('#mv-register-confirm');
  await consent.waitFor();
  assert.equal(await consent.locator('p').textContent(), 'iOS에서는 원래 MV가 재생됩니다. 계속할까요?');
  await page.locator('#mv-register-confirm-yes').click();
  await page.locator('#mv-register-result').filter({ hasText: '등록했습니다' }).waitFor();
  assert.match(await page.locator('#mv-register-result').textContent(), /'MV Studio sample'\(93001\)를 등록했습니다\..*게임 서버를 다시 시작해야 적용됩니다\./);
  // 16-bit 44.1 kHz stereo PCM; the 10 s soundtrack starts 0.75 s in (audio time = director time + offset).
  assert.equal(pcm.toString('ascii', 0, 4), 'RIFF');
  assert.equal(pcm.toString('ascii', 8, 16), 'WAVEfmt ');
  assert.deepEqual([pcm.readUInt16LE(20), pcm.readUInt16LE(22), pcm.readUInt32LE(24), pcm.readUInt16LE(34)], [1, 2, 44100, 16]);
  assert.equal(pcm.readUInt32LE(40), pcm.length - 44);
  assert(Math.abs((pcm.length - 44) / 4 - (10 - 0.75) * 44100) <= 1, String(pcm.length));
  assert.deepEqual(sequence.slice(planned, planned + 2), ['plan', 'job'], 'Each submit checks the posted project again before the job');
  const { project: posted, ...request } = jobs[0];
  assert.equal(posted.source.liveId, 12);
  assert.deepEqual(request, { mode: 'new', title: 'MV Studio sample', credit: null, jacket: { kind: 'base' },
    audio: { kind: 'project', pcm: 'a'.repeat(32) + '.wav', bpm: 120, firstBeat: 0.5, previewStart: 0 },
    platforms: ['android'], download: false, unbaked: [] });
  assert.deepEqual(await page.evaluate(() => MVStudio.getState().project.registration), { region: 'gl', liveId: 93001 });
  // A legacy song without its Advanced chart: "Fix" runs an update that only adds the placeholder.
  unbased = true;
  await page.locator('#mv-register-songs > summary').click();
  const legacy = page.locator('[data-mv-song="93000"]');
  await legacy.waitFor();
  assert.match(await legacy.textContent(), /게임에 보이지 않음 \(상급 채보 없음\)/);
  await legacy.locator('[data-mv-song-action=fix]').click();
  await page.waitForFunction(() => document.querySelector('#mv-register-base-change'));
  assert.deepEqual(jobs[1], { mode: 'update', region: 'gl', liveId: 93000, addPlaceholder: true });
  // A project without a game base: Register stays disabled until a base MV is chosen from the catalog.
  assert(await page.locator('#mv-register-submit').isDisabled());
  assert.match(await page.locator('#mv-register-plan').textContent(), /기본 MV를 고르세요\./);
  await page.locator('#mv-register-base-change').click();
  await page.locator('#mv-register-base-song option').first().waitFor({ state: 'attached' });
  assert.deepEqual(await page.locator('#mv-register-base-song option').allTextContents(), ['다른 노래 (13)']);
  const before = plans.length;
  unbased = false;
  modBase = true;
  await page.locator('#mv-register-base-use').click();
  await page.waitForFunction(() => !document.querySelector('#mv-register-picker'));
  for (let tries = 0; tries < 100 && plans.length === before; tries++) await page.waitForTimeout(50);
  assert.deepEqual(plans[plans.length - 1].template, { region: 'gl', liveId: 13, assetId: 35 });
  // The edits do not fit the iOS original: the panel offers to register for Android only.
  await page.waitForFunction(() => { const submit = document.querySelector('#mv-register-submit'); return submit && !submit.disabled; });
  await page.locator('#mv-register-submit').click();
  await page.locator('#mv-register-error').filter({ hasText: 'iOS 원본 MV에 넣지 못했습니다' }).waitFor();
  assert.deepEqual(jobs[2].platforms, ['android', 'ios']);
  assert.deepEqual(jobs[2].template, { region: 'gl', liveId: 13, assetId: 35 });
  const only = page.locator('#mv-register-only');
  await page.waitForFunction(() => { const button = document.querySelector('#mv-register-only'); return button && !button.disabled; });
  assert.equal(await only.textContent(), 'Android에만 등록');
  await only.click();
  // While the one-platform choice holds, the check list shows the platform it leaves out.
  await page.locator('#mv-register-stage').filter({ hasText: 'Android 타임라인' }).waitFor();
  assert.deepEqual(jobs[3].platforms, ['android']);
  assert.equal(await page.locator('#mv-register-excluded').textContent(), '⚠iOS: 이번 등록에서 빠지며 원래 MV가 재생됩니다');
  assert.match(await page.locator('#mv-register-plan').textContent(), /Android에 적용/);
  assert.doesNotMatch(await page.locator('#mv-register-plan').textContent(), /Android · iOS 모두 적용/);
  await panel.screenshot({ path: path.join(evidence, 'register-excluded-ko.png') });
  // The Android-only job is cancelled: the choice ends with it, and the next Register sends both platforms.
  finishJob4 = true;
  await page.locator('#mv-register-error').filter({ hasText: 'MV 등록을 취소했습니다.' }).waitFor();
  assert.equal(await page.locator('#mv-register-excluded').count(), 0);
  await page.waitForFunction(() => { const submit = document.querySelector('#mv-register-submit'); return submit && !submit.disabled; });
  await page.locator('#mv-register-submit').click();
  await page.locator('#mv-register-error').filter({ hasText: 'iOS 원본 MV에 넣지 못했습니다' }).waitFor();
  assert.deepEqual(jobs[4].platforms, ['android', 'ios'], 'A cancelled one-platform job does not leave iOS out of the next one');
  await page.waitForFunction(() => { const button = document.querySelector('#mv-register-only'); return button && !button.disabled; });
  await page.locator('#mv-register-only').click();
  await page.locator('#mv-register-result').filter({ hasText: '93002' }).waitFor();
  assert.deepEqual(jobs[5].platforms, ['android']);
  assert.equal(await page.locator('#mv-register-excluded').count(), 0);
  // A store refusal after the game server stopped: Cancel is off from the stop on, and the error
  // comes with the server's state. The stream stays open (without 'done') until finishJob7.
  let finishJob7 = false;
  const refused = 'The selected music ID or cue already belongs to a song in this region.';
  await page.route('**/api/jobs/job7/events', (route) => route.fulfill({ headers: { 'Content-Type': 'text/event-stream' },
    body: 'retry: 100\n\n' + stream([
      { type: 'mv-stage', stage: 'check', label: 'Checking the base MV originals', index: 0, total: 4 },
      { type: 'mv-stage', stage: 'stop', label: 'Stopping the game server', index: 1, total: 4 },
      ...(finishJob7 ? [{ type: 'mv-failed', message: refused, restart: 'done' },
        { type: 'done', status: 'error', summary: refused }] : [])]) }));
  await page.waitForFunction(() => { const submit = document.querySelector('#mv-register-submit'); return submit && !submit.disabled; });
  await page.locator('#mv-register-submit').click();
  await page.locator('#mv-register-stage').filter({ hasText: '게임 서버 정지' }).waitFor();
  assert(await page.locator('#mv-register-cancel').isDisabled(), 'No cancel once the server stops');
  finishJob7 = true;
  await page.locator('#mv-register-error').filter({ hasText: '이 지역의 다른 곡이 이미 쓰고 있습니다' }).waitFor();
  assert.equal(await page.locator('#mv-register-error-server').textContent(), '게임 서버를 다시 시작했습니다.');
  // An update that stopped the server but changed nothing: the result says both.
  await page.route('**/api/jobs/job8/events', (route) => route.fulfill({ headers: { 'Content-Type': 'text/event-stream' }, body: stream([
    { type: 'mv-stage', stage: 'stop', label: 'Stopping the game server', index: 1, total: 4 },
    { type: 'mv-song', mode: 'update', changed: false, restart: 'done', warnings: [],
      song: { liveId: 93002, region: 'gl', title: 'MV Studio sample' } },
    { type: 'done', status: 'done', summary: 'No changes to apply.' }]) }));
  await page.waitForFunction(() => { const submit = document.querySelector('#mv-register-submit'); return submit && !submit.disabled; });
  await page.locator('#mv-register-submit').click();
  await page.locator('#mv-register-result').filter({ hasText: '바뀐 내용이 없습니다.' }).waitFor();
  assert.equal(jobs.length, 8);
  assert.deepEqual(await page.locator('#mv-register-result p').allTextContents(), ['바뀐 내용이 없습니다.', '게임 서버를 다시 시작했습니다.']);
  assert.equal(await page.locator('#mv-register-result-server').textContent(), '게임 서버를 다시 시작했습니다.');
  assert.equal(await page.locator('#mv-register-error').count(), 0);
  // Deleting on a standalone PC: the server was stopped and must be started again; the store's
  // warning and the backup are shown with the result.
  await page.route('**/api/mv-studio/songs/remove-plan?*', (route) => route.fulfill({ json: { reviewToken: 'a'.repeat(64),
    summary: { users: { u_live_mv_deck: 2 } }, blocked: [] } }));
  await page.route('**/api/mv-studio/songs/remove-job?*', (route) => route.fulfill({ json: { job_id: 'remove1' } }));
  const notCleaned = "The song was removed, but players' records for it could not be cleaned. The game ignores records of songs it no longer has.";
  await page.route('**/api/jobs/remove1/events', (route) => route.fulfill({ headers: { 'Content-Type': 'text/event-stream' }, body: stream([
    { type: 'mv-stage', stage: 'remove', label: 'Removing the song from the game', index: 2, total: 3 },
    { type: 'mv-song-removed', liveId: 93000, region: 'gl', title: '옛 등록 곡', restart: 'stopped', warnings: [notCleaned],
      backup: '/backups/mv-studio-remove-93000', managed: false },
    { type: 'done', status: 'done', summary: 'ok' }]) }));
  await page.locator('[data-mv-song="93000"] [data-mv-song-action=remove]').click();
  await page.locator('#mv-register-remove-dialog [data-mv-remove=confirm]').click();
  const removed = page.locator('#mv-register-removed');
  await removed.waitFor();
  assert.match(await removed.textContent(), /'옛 등록 곡'\(93000\)를 삭제했습니다\./);
  assert.equal(await page.locator('#mv-register-removed-server').textContent(), '게임 서버를 멈췄습니다. 다시 시작하세요.');
  assert.match(await removed.textContent(), /플레이어 기록을 정리하지 못했습니다/);
  assert.match(await removed.textContent(), /백업: \/backups\/mv-studio-remove-93000/);
  await page.unroute('**/api/mv-studio/songs/remove-plan?*');
  await page.unroute('**/api/mv-studio/songs/remove-job?*');
  modBase = false;
  await page.unroute('**/api/mv-studio/registration-plan?*');
  await page.unroute('**/api/mv-studio/songs?*');
  await page.unroute('**/api/mv-studio/pcm?*');
  await page.unroute('**/api/mv-studio/register-job?*');
  await panel.locator(':scope > summary').click();
}

async function localAndGame(page, url) {
  const firstTake = 'Synthetic test motion', alternateTake = 'Synthetic alternate stage take';
  const stageSourceCue = { id: 7, name: 'Synthetic rotating cue', clip: firstTake,
    attachment: 'StageRoot/BreastSize', index: 0 };
  const missingSourceCue = { id: 7, name: 'Synthetic unmatched cue', kind: 3,
    clip: firstTake.toLowerCase(), attachment: 'UnresolvedSocket', index: null };
  await page.goto(url + '/#mv');
  await page.waitForFunction(() => MVStudio.getState().visible);
  // Keeps the scene the editor creates (on the first load), so the scrub checks can watch its seeks.
  await page.evaluate(() => {
    const create = MVStudioScene.create;
    MVStudioScene.create = (...options) => (window.mvSceneProbe = create(...options));
    const gltfTake = MVStudioStageMotion.gltfTake;
    MVStudioStageMotion.gltfTake = (three, root, clip) => {
      window.mvStageTakeProbe = root.getObjectByName('BreastSize');
      return gltfTake(three, root, clip);
    };
  });
  let releaseModel;
  const waitingForModel = new Promise(resolve => { releaseModel = resolve; });
  const delayedModel = async route => { await waitingForModel; await route.continue(); };
  // Exercise the named-take receipt used by PAC stages with real synthetic glTF takes.
  const openWithTakes = async route => {
    const response = await route.fetch();
    const project = await response.json();
    project.stage.takeOptions = [{ name: firstTake, duration: 1 }, { name: alternateTake, duration: 2 }];
    project.stage.sourceCues = [missingSourceCue, { ...stageSourceCue, kind: 2, unknownIds: [-1, 0, 1] }];
    return route.fulfill({ response, json: project });
  };
  await page.route('**/api/mv-studio/open?*', openWithTakes);
  await page.route('**/api/mv-studio/media/*.glb', delayedModel);
  try {
    await chooseLocal(page, modded, modelName);
    await page.waitForFunction(() => !!MVStudio.getState().project?.stage?.glb);
    assert.equal(await page.locator('#mv-project-title').textContent(), 'stage-fixture');
    assert(await page.locator('#mv-timeline-scroll').isVisible());
    assert(await page.locator('#mv-save').isDisabled());
    assert(!(await page.locator('#mv-camera-mode').isVisible()));
  } finally { releaseModel(); }
  await page.locator('#mv-camera-mode').waitFor();
  await page.unroute('**/api/mv-studio/open?*', openWithTakes);
  await page.unroute('**/api/mv-studio/media/*.glb', delayedModel);
  const local = await page.evaluate(() => MVStudio.getState().project);
  assert(local.assets.find(asset => asset.kind === 'stage'));
  assert.equal(local.duration, 1, 'an animated stage can play without a soundtrack');
  assert.equal(local.stage.animationDuration, 1);
  const scrubTo = (seconds) => page.locator('#mv-seek').evaluate((input, time) => {
    input.value = String(time);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
  }, seconds);
  for (const [seconds, expected] of [[0.5, 0.258819], [1, 0.5], [0, 0]]) {
    await scrubTo(seconds);
    await page.waitForFunction((turn) => {
      const node = window.mvStageTakeProbe;
      if (!node) return false;
      node.updateWorldMatrix(true, false);
      return Math.abs(node.quaternion.z - turn) < 1e-5 &&
        Math.abs(node.matrixWorld.elements[0] - (1 - 2 * turn * turn)) < 1e-5;
    }, expected);
  }
  const assets = page.locator('#mv-assets');
  if (!(await assets.evaluate(panel => panel.open))) await assets.locator(':scope > summary').click();
  const stageTake = page.locator('#mv-stage-take');
  assert.deepEqual(await stageTake.locator('option').allTextContents(), [firstTake, alternateTake]);
  assert.equal(await stageTake.inputValue(), firstTake);
  let reloadedStage = false;
  const modelReload = route => { reloadedStage = true; return route.continue(); };
  await page.route('**/api/mv-studio/media/*.glb', modelReload);
  await scrubTo(.5);
  await stageTake.selectOption(alternateTake);
  const alternatePose = x => page.waitForFunction((expected) => {
    const node = window.mvStageTakeProbe;
    return node && Math.abs(node.position.x - expected) < 1e-5 && Math.abs(node.quaternion.z) < 1e-5;
  }, x);
  await alternatePose(1);
  assert.equal(await page.evaluate(() => MVStudio.getState().time), .5);
  assert.equal(await page.locator('#mv-seek').getAttribute('max'), '2');
  await scrubTo(2);
  await alternatePose(4);
  await stageTake.selectOption(firstTake);
  await page.waitForFunction(() => window.mvStageTakeProbe.position.x === 0 &&
    Math.abs(window.mvStageTakeProbe.quaternion.z - .5) < 1e-5);
  assert.equal(await page.evaluate(() => MVStudio.getState().time), 1);
  assert.equal(await page.locator('#mv-seek').getAttribute('max'), '1');
  assert.equal(reloadedStage, false, 'switching the take keeps the already-loaded stage');
  await page.unroute('**/api/mv-studio/media/*.glb', modelReload);

  const assetKind = page.locator('#mv-asset-kind');
  const extensions = page.locator('#picker-device-input');
  for (const [kind, pac] of [['stage', true], ['props', false]]) {
    await assetKind.selectOption(kind);
    await page.locator('#mv-add-asset').click();
    await page.locator('#picker').waitFor();
    assert.equal((await extensions.getAttribute('accept')).split(',').includes('.pac'), pac);
    await page.keyboard.press('Escape');
    await page.locator('#picker').waitFor({ state: 'hidden' });
  }
  await stageTake.selectOption(alternateTake);
  const savedTake = page.locator('#mv-save-result a');
  const reopenSaved = async () => {
    const previous = await page.evaluate(() => MVStudio.getState().project.token);
    const lastPath = await savedTake.count() ? await savedTake.getAttribute('title') : null;
    await page.locator('#mv-save').click();
    await page.waitForFunction(last => {
      const link = document.querySelector('#mv-save-result a');
      return link?.title && link.title !== last;
    }, lastPath);
    const savedPath = await savedTake.getAttribute('title');
    await page.locator('#mv-open').click();
    assert((await page.locator('#picker-device-input').getAttribute('accept')).split(',').includes('.pac'));
    await page.locator('#picker-entries li').filter({ hasText: path.basename(path.dirname(savedPath)) }).click();
    let releaseOpen, reportOpen, reportContinued, received = false;
    const opening = new Promise(resolve => { reportOpen = resolve; });
    const openingGate = new Promise(resolve => { releaseOpen = resolve; });
    const continued = new Promise(resolve => { reportContinued = resolve; });
    const heldOpen = async route => {
      received = true;
      reportOpen();
      await openingGate;
      try { await route.continue(); }
      finally { reportContinued(); }
    };
    await page.route('**/api/mv-studio/open?*', heldOpen);
    try {
      await chooseFile(page, path.dirname(savedPath), path.basename(savedPath));
      await opening;
      assert(await page.locator('#mv-play').isDisabled());
    } finally {
      releaseOpen();
      if (received) await continued;
      await page.unroute('**/api/mv-studio/open?*', heldOpen);
    }
    await page.waitForFunction(token => MVStudio.getState().project?.token !== token, previous);
    await page.locator('#mv-camera-mode').waitFor();
  };
  await reopenSaved();
  assert.equal(await stageTake.inputValue(), alternateTake);
  await scrubTo(.5);
  await alternatePose(1);

  const stageEvents = () => page.evaluate(() => MVStudio.getState().project.tracks
    .filter(track => track.kind === 'stage').flatMap(track => track.events));
  assert.deepEqual(await stageEvents(), [], 'source cue names do not create a schedule');
  const sourceCue = page.locator('#mv-stage-source-cue');
  const sourceCueInfo = page.locator('#mv-stage-source-cue-info');
  const addSourceCue = page.locator('#mv-add-stage-source-cue');
  assert.deepEqual(await sourceCue.locator('option').allTextContents(), [missingSourceCue.name, stageSourceCue.name]);
  assert.equal(await sourceCue.inputValue(), '1', 'the first exact playable match is selected');
  await sourceCue.selectOption('0');
  assert(await addSourceCue.isDisabled());
  assert.match(await sourceCueInfo.textContent(), /UnresolvedSocket.*재생할 수 없습니다/);
  await sourceCue.selectOption('1');
  assert(await addSourceCue.isEnabled());
  assert.match(await sourceCueInfo.textContent(), /Synthetic test motion.*StageRoot\/BreastSize.*원본 인덱스 0/);
  const addStageTake = page.locator('#mv-add-stage-take');
  await addStageTake.click();
  let stageClips = await stageEvents();
  assert.deepEqual(stageClips.map(({ start, duration, values }) => ({ start, duration, values })),
    [{ start: .5, duration: 2, values: { animationTake: alternateTake } }]);
  assert.equal(await page.locator('#mv-seek').getAttribute('max'), '2.5');
  await scrubTo(.25);
  await alternatePose(0);
  await scrubTo(.75);
  await alternatePose(.5);
  await stageTake.selectOption(firstTake);
  assert.equal(await page.locator('#mv-seek').getAttribute('max'), '2.5');
  await addSourceCue.click();
  stageClips = await stageEvents();
  assert.deepEqual(stageClips.map(({ start, duration, values }) => ({ start, duration, values })), [
    { start: .5, duration: 2, values: { animationTake: alternateTake } },
    { start: .75, duration: 1, values: { animationTake: firstTake } },
  ]);
  assert.equal(stageClips[1].label, stageSourceCue.name);
  assert.deepEqual(stageClips[1].stageSourceCue, stageSourceCue);
  const selectedCueInfo = page.locator('[data-mv-note="stage-source-cue"]');
  assert.match(await selectedCueInfo.textContent(), /StageRoot\/BreastSize.*원본 인덱스 0/);
  const cueStart = page.locator('#mv-event-fields [data-mv-field="start"]');
  await cueStart.fill('1');
  await cueStart.press('Tab');
  assert.equal((await stageEvents())[1].start, 1);
  assert.deepEqual((await stageEvents())[1].stageSourceCue, stageSourceCue);
  await page.locator('#mv-undo').click();
  assert.deepEqual(await stageEvents(), stageClips);
  const blendedPose = () => page.waitForFunction(() => {
    const node = window.mvStageTakeProbe;
    return Math.abs(node.position.x - 1.5) < 1e-5 && Math.abs(node.quaternion.z - .258819) < 1e-5;
  });
  await scrubTo(1.25);
  await blendedPose();
  await scrubTo(1.75);
  await alternatePose(2.5);
  await scrubTo(2.5);
  await alternatePose(4);
  await page.locator('#mv-undo').click();
  assert.deepEqual(await stageEvents(), stageClips.slice(0, 1));
  await stageTake.selectOption(alternateTake);
  await page.locator('#mv-undo').click();
  assert.deepEqual(await stageEvents(), []);
  assert.equal(await page.locator('#mv-seek').getAttribute('max'), '2');
  await scrubTo(.5);
  await alternatePose(1);
  await page.locator('#mv-redo').click();
  await page.locator('#mv-redo').click();
  assert.deepEqual(await stageEvents(), stageClips);
  await reopenSaved();
  assert.deepEqual(await stageEvents(), stageClips);
  await scrubTo(1.25);
  await blendedPose();

  await assetKind.selectOption('stageTimeline');
  const sourceFrame = page.locator('#mv-stage-timeline-source-frame');
  assert.equal(await sourceFrame.inputValue(), '0');
  await sourceFrame.fill('60');
  await sourceFrame.press('Tab');
  await page.locator('#mv-add-asset').click();
  assert.equal(await extensions.getAttribute('accept'), '.btlb');
  await chooseFile(page, modded, stageTimelineName);
  await page.waitForFunction(() => MVStudio.getState().project.tracks.some(track => track.sourceFormat === 'sifac-btlb'));
  await sourceCue.waitFor();
  const stageTimeline = () => page.evaluate(() => MVStudio.getState().project.tracks.find(track => track.sourceFormat === 'sifac-btlb'));
  const stageTimelineAsset = () => page.evaluate(() => MVStudio.getState().project.assets.find(asset => asset.kind === 'stageTimeline'));
  assert.deepEqual((await stageTimelineAsset()).sourceTiming, { firstFrame: 60, fps: 60 });
  const rawTrack = await stageTimeline();
  assert.deepEqual(rawTrack.sourceTrack, { index: 0, kind: 6, id: 42 });
  assert.deepEqual(rawTrack.events.map(({ start, duration, values }) => ({ start, duration, values })), [
    { start: .5, duration: .75, values: { sourceFrame: 90, sourceDuration: 45, opcode: 50, flags: 892, payload: '02000700' } },
    { start: 3, duration: 0, values: { sourceFrame: 240, sourceDuration: 0, opcode: 317, flags: 0, payload: '' } },
  ]);
  assert.equal(await page.locator('#mv-seek').getAttribute('max'), '3');
  await scrubTo(1.25);
  await blendedPose();
  await scrubTo(3);
  await alternatePose(0);
  const bindCue = page.locator('#mv-bind-stage-source-cue');
  assert(await bindCue.isDisabled());
  const selectTimelineCue = index => page.locator(`.mv-clip[data-event="${rawTrack.events[index].id}"]`).click();
  await selectTimelineCue(0);
  await bindCue.click();
  assert.equal((await stageTimeline()).events[0].duration, .75);
  await page.locator('#mv-revert-clip').click();
  assert.deepEqual(await stageTimeline(), rawTrack);
  await selectTimelineCue(1);
  assert(await bindCue.isEnabled());
  await bindCue.click();
  const boundTrack = await stageTimeline(), boundCue = boundTrack.events[1];
  assert.deepEqual(boundTrack.events[0], rawTrack.events[0]);
  assert.deepEqual(boundCue.values, { ...rawTrack.events[1].values, animationTake: firstTake });
  assert.deepEqual(boundCue.stageSourceCue, stageSourceCue);
  assert.equal(boundCue.start, 3);
  assert.equal(boundCue.duration, 1);
  assert.equal(await page.locator('#mv-seek').getAttribute('max'), '4');
  await page.locator('#mv-undo').click();
  assert.deepEqual(await stageTimeline(), rawTrack);
  assert.equal(await page.locator('#mv-seek').getAttribute('max'), '3');
  await page.locator('#mv-redo').click();
  await reopenSaved();
  assert.deepEqual(await stageTimeline(), boundTrack);
  await scrubTo(3.5);
  await page.waitForFunction(() => Math.abs(window.mvStageTakeProbe.quaternion.z - .258819) < 1e-5);
  await selectTimelineCue(1);
  await page.locator('#mv-revert-clip').click();
  assert.deepEqual(await stageTimeline(), rawTrack);

  assert(await page.locator('#mv-scene canvas').isVisible());
  assert(await page.locator('#mv-camera-mode').isVisible());
  await page.locator('#mv-camera-mode').selectOption('orbit');
  await page.locator('#mv-frame-scene').click();
  const soundtrack = await page.request.post(url + '/api/mv-studio/asset', {
    data: { path: path.join(modded, 'soundtrack.wav'), kind: 'audio' },
  }).then(response => response.json());
  assert(soundtrack.soundtrack.url);

  const pendingStageNote = 'Synthetic stage cue dependency is unresolved.';
  const gameProject = { ...local, name: 'MV Studio sample', duration: 35,
    stage: { ...local.stage, sourceCoverage: { pending: [pendingStageNote] } },
    performers: [{ id: 'actor-1', label: 'Actor 1', position: 1, glb: local.stage.glb, transform: { position: [0, 0, 0] },
      costumeId: 51, viewStatus: 1, suitSource: 'memberInit',
      costumes: [{ id: 51, name: 'Winter uniform', asset: 'a' }, { id: 52, name: 'Stage suit', asset: 'b' },
        { id: 52, name: 'Stage suit', asset: 'c', viewStatus: 2 }] }],
    soundtrack: soundtrack.soundtrack,
    source: { kind: 'game', region: 'gl', platform: 'android', liveId: 12, assetId: 34, mvOnly: true },
    tracks: [{ id: 'camera', label: 'Camera', kind: 'camera', binding: 'MainCamera', events: [{ id: 'sample-clip',
      label: 'Opening camera', start: 2, duration: 8, values: { fov: 40, fixed: 1 }, editableValues: ['fov'] }] },
    { id: 'light', label: 'Light', kind: 'lighting', events: [{ id: 'light-clip', label: 'Opening light',
      start: 0, duration: 4, values: {} }] }],
    quality: { mode: 1, modes: [{ id: 1, label: 'Medium', values: { shadow: true } }],
      options: [{ key: 'shadow', label: 'Shadow', type: 'boolean' }], values: { shadow: true } },
  };
  let catalogRequests = 0, catalogPlayers = [], showPickerFixtures = true;
  await page.route('**/api/mv-studio/catalog?*', route => {
    catalogRequests++;
    return route.fulfill({ json: { region: 'gl', platform: 'android',
      regions: [{ id: 'gl', label: 'Global (GL)' }], platforms: [{ id: 'android', label: 'Android' }],
      songs: [{ id: 12, title: 'MV Studio sample', mvOnly: true, inMvList: true, performance: 'solo',
        group: { id: 'group:1', label: 'μ’s' }, variants: [
        { id: 34, label: 'MV', source: 'mv' }, { id: 36, label: '라이브 전용 무대', source: 'difficulty' }] },
        { id: 13, title: '다른 노래', performance: 'group', group: { id: 'group:1', label: 'μ’s' },
          unit: { id: 'unit:2', label: 'BiBi' }, variants: [{ id: 35, label: '별빛 무대' }] },
        ...(showPickerFixtures ? [{ id: 14, title: '목록 밖 곡', inMvList: false, performance: 'group', group: { id: 'group:2', label: 'Aqours' },
          variants: [{ id: 37, label: '라이브', source: 'difficulty' }] },
        { id: 15, title: '선택 불가', variants: [{ id: 38, label: 'MV', source: 'mv', available: false }] },
        { id: 16, title: '편성 미확인', variants: [{ id: 39, label: 'MV', source: 'mv' }] }] : [])],
      players: catalogPlayers,
    } });
  });
  let request;
  await page.route('**/api/mv-studio/game-stream?*', route => route.fulfill({ status: 404 }));
  await page.route('**/api/mv-studio/game?*', route => {
    request = route.request().postDataJSON();
    return route.fulfill({ json: gameProject });
  });
  await page.locator('#mv-import-game').click();
  await page.locator('#mv-game-song option').first().waitFor({ state: 'attached' });
  const search = page.locator('#mv-game-search'), hideUnlisted = page.locator('#mv-game-hide-unlisted');
  const optionIds = (name) => page.locator(`#mv-game-${name} option`).evaluateAll(options => options.map(option => option.value));
  assert(await hideUnlisted.isChecked());
  assert.deepEqual(await optionIds('song'), ['12', '13', '16']);
  assert.deepEqual(await optionIds('variant'), ['34']);
  await search.fill('라이브 전용 무대');
  assert.deepEqual(await optionIds('song'), []);
  assert(await page.locator('#mv-game-load').isDisabled());
  await search.clear();
  await hideUnlisted.uncheck();
  assert.deepEqual(await optionIds('song'), ['12', '13', '14', '16']);
  assert.deepEqual(await optionIds('variant'), ['34', '36']);
  assert.equal(await page.locator('#mv-game-variant').inputValue(), '34');
  await page.locator('#mv-game-song').selectOption('14');
  assert.equal(await page.locator('#mv-game-variant').inputValue(), '37');
  await hideUnlisted.check();
  assert.equal(await page.locator('#mv-game-song').inputValue(), '12');
  assert.equal(await page.locator('#mv-game-variant').inputValue(), '34');
  const performance = page.locator('#mv-game-performance'), act = page.locator('#mv-game-act');
  assert.deepEqual((await optionIds('act')).sort(), ['', 'group:1', 'group:2', 'unit:2']);
  await performance.selectOption('solo');
  assert.deepEqual(await optionIds('song'), ['12']);
  await act.selectOption('unit:2');
  assert.deepEqual(await optionIds('song'), []);
  assert(await page.locator('#mv-game-load').isDisabled());
  await performance.selectOption('group');
  assert.deepEqual(await optionIds('song'), ['13']);
  await performance.selectOption('');
  await act.selectOption('group:1');
  assert.deepEqual(await optionIds('song'), ['12', '13']);
  await act.selectOption('group:2');
  assert.deepEqual(await optionIds('song'), []);
  await hideUnlisted.uncheck();
  assert.deepEqual(await optionIds('song'), ['14']);
  await hideUnlisted.check();
  await act.selectOption('');
  assert.deepEqual(await optionIds('song'), ['12', '13', '16']);
  await search.fill('별빛');
  assert.equal(await page.locator('#mv-game-song').inputValue(), '13');
  await search.fill('ｍｖ studio');
  assert.equal(await page.locator('#mv-game-song').inputValue(), '12');
  assert.match(await page.locator('#mv-game-song option').textContent(), /MV 전용/);
  await page.locator('#mv-game-load').click();
  await page.locator('.mv-clip[data-event=sample-clip]').waitFor();
  assert.equal(await assets.locator('ul[aria-label="불러오기 결과"] li').textContent(), pendingStageNote);
  assert.equal(catalogRequests, 1);
  assert.deepEqual(request, { region: 'gl', platform: 'android', liveId: 12, assetId: 34, download: false });
  showPickerFixtures = false;
  await page.locator('#mv-performers summary').click();
  // The costume override re-imports the game MV with the suit and m_suit_view model pinned.
  const costume = page.locator('#mv-performer-costume');
  assert.equal(await costume.inputValue(), '0');
  assert.deepEqual(await costume.locator('option').allTextContents(),
    ['Winter uniform (51)', 'Stage suit (52)', 'Stage suit (52 · 뷰 상태 2)']);
  request = null;
  await costume.selectOption('2');
  await page.waitForFunction(() => !document.querySelector('#mv-import-game').disabled);
  await page.locator('.mv-clip[data-event=sample-clip]').waitFor();
  assert.deepEqual(request, { region: 'gl', platform: 'android', liveId: 12, assetId: 34, download: false,
    costumes: { 1: { suit: 52, viewStatus: 2 } } });
  // The deck tab and player choice travel with the next picker import.
  await page.locator('#mv-import-game').click();
  await page.locator('#mv-game-song option').first().waitFor({ state: 'attached' });
  assert(await page.locator('#mv-game-player-field').isHidden(), 'No player database, no player choice');
  await page.locator('#mv-game-deck').selectOption('1');
  request = null;
  await page.locator('#mv-game-load').click();
  await page.waitForFunction(() => !document.querySelector('#mv-import-game').disabled);
  await page.locator('.mv-clip[data-event=sample-clip]').waitFor();
  assert.deepEqual(request, { region: 'gl', platform: 'android', liveId: 12, assetId: 34, download: false, deck: { deckType: 1 } });
  // A lone local player is preselected until a choice is made; a catalog reload keeps "New player".
  catalogPlayers = [{ id: 7, name: 'Player' }];
  const pickerImport = async (choose) => {
    await page.locator('#mv-import-game').click();
    await page.locator('#mv-game-player-field').waitFor();
    await page.waitForFunction(() => !document.querySelector('#mv-game-load').disabled);
    if (choose !== undefined) await page.locator('#mv-game-player').selectOption(choose);
    const chosen = await page.locator('#mv-game-player').inputValue();
    request = null;
    await page.locator('#mv-game-load').click();
    await page.waitForFunction(() => !document.querySelector('#mv-import-game').disabled);
    await page.locator('.mv-clip[data-event=sample-clip]').waitFor();
    return chosen;
  };
  assert.equal(await pickerImport(), '7');
  assert.deepEqual(request.deck, { deckType: 1, userId: 7 });
  assert.deepEqual(await page.locator('#mv-game-player option').allTextContents(), ['새 플레이어', 'Player (7)']);
  assert.equal(await pickerImport(''), '');
  assert.deepEqual(request.deck, { deckType: 1 });
  assert.equal(await pickerImport(), '', 'A reload must not re-preselect after "New player" was chosen');
  assert.deepEqual(request.deck, { deckType: 1 });
  if (!(await page.locator('#mv-performers[open]').count())) await page.locator('#mv-performers summary').click();
  const position = page.locator('[data-mv-performer-axis=X]');
  await position.fill('1.25'); await position.press('Tab');
  await page.locator('#mv-performers summary').click();
  await page.locator('#mv-soundtrack summary').click();
  const soundtrackOffset = page.locator('#mv-soundtrack-offset');
  await soundtrackOffset.fill('0.75'); await soundtrackOffset.press('Tab');
  await page.locator('#mv-soundtrack summary').click();
  // Scrubbing: the time follows every slider event, while the 3D scene and the soundtrack seek
  // once per frame, to the latest time (soundtrack offset .75 above). The log records each
  // scene.seek, scene.setPlaying and media currentTime write in order.
  const scrubbed = await page.evaluate(async () => {
    const scene = window.mvSceneProbe, range = document.getElementById('mv-seek');
    const frame = () => new Promise(resolve => requestAnimationFrame(resolve));
    const log = [], take = () => log.splice(0);
    const { seek, setPlaying } = scene;
    scene.seek = function (seconds, ...rest) { log.push(['scene', seconds]); return seek.call(this, seconds, ...rest); };
    scene.setPlaying = function (value) { log.push(['playing', value]); return setPlaying.call(this, value); };
    const media = Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, 'currentTime');
    Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', { ...media,
      set(value) { log.push(['audio', value]); media.set.call(this, value); } });
    const scrub = value => {
      range.value = value;
      range.dispatchEvent(new Event('input', { bubbles: true }));
      return MVStudio.getState().time;
    };
    try {
      await frame();
      take();
      const inputs = [scrub(1.25), scrub(3), scrub(4.75)];
      const beforeFrame = take();
      await frame();
      const coalesced = { log: take(), scene: scene.inspect().time };
      await frame();
      const idle = take();
      // The end of a scrub (change) seeks to the latest time at once; its pending frame does nothing more.
      scrub(5.5); scrub(6.25);
      range.dispatchEvent(new Event('change', { bubbles: true }));
      const committed = { time: MVStudio.getState().time, log: take(), scene: scene.inspect().time };
      await frame();
      const afterCommit = take();
      // Play straight after a scrub starts from the scrubbed time; the pause seeks there again.
      scrub(3.5);
      document.getElementById('mv-play').click();
      const play = { playing: MVStudio.getState().playing, log: take() };
      document.getElementById('mv-play').click();
      take();
      // A clip click while a scrub is pending: the clip's start wins in the scene and the soundtrack.
      scrub(30);
      document.querySelector('.mv-clip[data-event=sample-clip]').click();
      const clicked = take();
      await frame();
      await frame();
      const selected = { time: MVStudio.getState().time, log: take(), scene: scene.inspect().time };
      return { inputs, beforeFrame, coalesced, idle, committed, afterCommit, play, clicked, selected };
    } finally {
      Object.assign(scene, { seek, setPlaying });
      Object.defineProperty(HTMLMediaElement.prototype, 'currentTime', media);
    }
  });
  assert.deepEqual(scrubbed.inputs, [1.25, 3, 4.75]);
  assert.deepEqual(scrubbed.beforeFrame, [], 'Slider events seek neither the scene nor the soundtrack before the frame');
  assert.deepEqual(scrubbed.coalesced, { log: [['audio', 5.5], ['scene', 4.75]], scene: 4.75 });
  assert.deepEqual(scrubbed.idle, []);
  assert.deepEqual(scrubbed.committed, { time: 6.25, log: [['audio', 7], ['scene', 6.25]], scene: 6.25 });
  assert.deepEqual(scrubbed.afterCommit, []);
  assert.deepEqual(scrubbed.play, { playing: true, log: [['audio', 4.25], ['scene', 3.5], ['playing', true]] });
  assert.deepEqual(scrubbed.clicked, [['audio', 2.75], ['scene', 2]]);
  assert.deepEqual(scrubbed.selected, { time: 2, log: [], scene: 2 });
  assert.equal(await page.locator('[data-mv-field=fixed]').count(), 0);
  const untouched = await page.locator('.mv-clip[data-event=light-clip]').elementHandle();
  const clip = page.locator('.mv-clip[data-event=sample-clip]');
  const originalWidth = await clip.evaluate(element => element.style.width);
  const start = page.locator('[data-mv-field=start]');
  await start.fill('7.5');
  await start.press('Tab');
  assert.equal(await page.evaluate(() => MVStudio.getState().time), 7.5);
  const duration = page.locator('[data-mv-field=duration]');
  await duration.fill('11.5');
  await duration.press('Tab');
  assert(await untouched.evaluate(element => element.isConnected));
  assert.notEqual(await clip.evaluate(element => element.style.width), originalWidth);
  assert.equal(await clip.getAttribute('aria-pressed'), 'true');
  const fov = page.locator('[data-mv-field=fov]');
  await fov.fill('60');
  await fov.press('Tab');
  await page.locator('#mv-quality summary').click();
  const shadow = page.locator('[data-mv-quality=shadow]');
  await shadow.uncheck();
  // The device option is offered off by default and is not saved with the project.
  const refresh = page.locator('#mv-refresh-rate-mode');
  assert.equal(await refresh.inputValue(), '0');
  assert.deepEqual(await refresh.locator('option').evaluateAll(options => options.map(option => option.value)), ['0', '60', '90', '120']);
  await refresh.selectOption('120');
  assert.equal(await page.locator('#mv-refresh-rate-mode').inputValue(), '120');
  await page.locator('#mv-refresh-rate-mode').selectOption('0');
  // So is the player's anti-aliasing option.
  const antiAliasing = page.locator('#mv-anti-aliasing');
  assert.equal(await antiAliasing.isChecked(), false);
  await antiAliasing.check();
  assert.equal(await page.locator('#mv-anti-aliasing').isChecked(), true);
  await page.locator('#mv-anti-aliasing').uncheck();
  await page.locator('#mv-panel-menu summary').click();
  await page.locator('[data-mv-panel-option=quality]').uncheck();
  assert(!(await shadow.isVisible()));
  await page.locator('[data-mv-panel-option=quality]').check();
  assert(await shadow.isVisible());
  await page.locator('#mv-panel-menu summary').click();
  // The time readout, the play label and the timeline playhead follow playback; the playhead
  // sits at time × the clip scale (the camera clip starts at 7.5 s).
  const transport = () => page.evaluate(() => {
    const clip = document.querySelector('.mv-clip[data-event=sample-clip]');
    const playhead = document.querySelector('.mv-playhead');
    return { time: MVStudio.getState().time, readout: document.getElementById('mv-time').textContent,
      play: document.getElementById('mv-play').textContent, playhead: playhead.style.transform,
      x: Number(/^translateX\((-?[\d.e+-]+)px\)$/.exec(playhead.style.transform)?.[1]), scale: parseFloat(clip.style.left) / 7.5 };
  });
  const clock = seconds => {
    const centiseconds = Math.max(0, Math.round(seconds * 100)), rest = centiseconds % 6000;
    return `${Math.floor(centiseconds / 6000)}:${String(Math.floor(rest / 100)).padStart(2, '0')}.${String(rest % 100).padStart(2, '0')}`;
  };
  const shown = (state) => {
    assert.equal(state.readout, `${clock(state.time)} / 0:35.00`);
    assert(Math.abs(state.x - state.time * state.scale) < .05, `playhead ${state.playhead} at ${state.time} s`);
  };
  const atRest = await transport();
  assert.equal(atRest.time, 7.5);
  assert.equal(atRest.play, '재생');
  shown(atRest);
  await page.locator('#mv-play').click();
  await page.waitForFunction(() => MVStudio.getState().time > 7.55);
  assert.equal(await page.locator('#mv-play').textContent(), '일시 정지');
  await page.waitForFunction(before => document.getElementById('mv-time').textContent !== before.readout &&
    document.querySelector('.mv-playhead').style.transform !== before.playhead, atRest, { timeout: 10000 });
  await page.locator('[data-tab=tools]').click();
  assert.equal(await page.evaluate(() => MVStudio.getState().playing), false);
  const paused = await transport();
  assert(paused.time > 7.55);
  assert.equal(paused.play, '재생');
  shown(paused);
  await page.locator('[data-tab=mv]').click();
  // Showing the MV again rebuilds the timeline: the new playhead is placed at the same time.
  assert.equal((await transport()).playhead, paused.playhead);

  await page.locator('#mv-save').click();
  const link = page.locator('#mv-save-result a');
  await link.waitFor();
  const saved = await link.getAttribute('title');
  assert.match(saved, /\.mv-project\.zip$/);
  assert(await page.request.get(await link.getAttribute('href')).then(response => response.ok()));
  const restored = await page.request.post(url + '/api/mv-studio/open', { data: { path: saved } }).then(response => response.json());
  assert.equal(restored.tracks[0].events[0].start, 7.5);
  assert.equal(restored.tracks[0].events[0].duration, 11.5);
  assert.equal(restored.tracks[0].events[0].values.fov, 60);
  assert.equal(restored.quality.values.shadow, false);
  assert.deepEqual(restored.performers[0].transform.position, [1.25, 0, 0]);
  assert.equal(restored.soundtrack.offset, .75);
  await page.screenshot({ path: path.join(evidence, 'mv-landscape-ko.png') });
  await registrationControls(page);
}

async function timelineResize(page) {
  const grip = page.getByRole('separator', { name: '타임라인 높이' });
  const scroll = page.locator('#mv-timeline-scroll');
  const timeline = page.locator('#mv-timeline-grid');
  const clip = await timeline.locator('.mv-clip').first().elementHandle();
  const height = () => scroll.evaluate(element => element.clientHeight);
  const positions = () => page.evaluate(() => {
    const bounds = selector => document.querySelector(selector).getBoundingClientRect();
    return { top: bounds('.mv-timeline').top, bottom: bounds('.mv-timeline').bottom,
      grip: bounds('#mv-timeline-resizer').top, tools: bounds('.mv-timeline-toolbar').top,
      preview: bounds('.mv-preview').height, workspaceBottom: bounds('#mv-workspace').bottom,
      viewportBottom: innerHeight - parseFloat(getComputedStyle(document.querySelector('main')).paddingBottom) };
  });
  const near = (actual, expected) => assert(Math.abs(actual - expected) <= 1, `${actual} differs from ${expected}`);
  const before = await positions();
  const initial = await height();
  assert(initial > 62);
  near(before.bottom, before.workspaceBottom);
  near(before.bottom, before.viewportBottom);
  assert(before.grip < before.tools);
  assert.equal(await grip.getAttribute('aria-orientation'), 'horizontal');
  const rect = await grip.boundingBox();
  const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
  await page.mouse.move(x, y);
  await page.mouse.down();
  await page.mouse.move(x, y - 24, { steps: 8 });
  await page.mouse.up();
  const dragged = initial + 24;
  assert.equal(await height(), dragged);
  const afterDrag = await positions();
  near(afterDrag.bottom, before.bottom);
  near(afterDrag.top, before.top - 24);
  near(afterDrag.grip, before.grip - 24);
  near(afterDrag.preview, before.preview - 24);
  assert.equal(await grip.getAttribute('aria-valuenow'), String(dragged));
  assert(await clip.evaluate(element => element.isConnected));
  await grip.press('ArrowUp');
  assert.equal(await height(), dragged + 16);
  await grip.press('Shift+ArrowDown');
  assert.equal(await height(), Math.max(62, dragged + 16 - 48));
  await grip.press('Shift+ArrowDown');
  assert.equal(await height(), 62);
  near((await positions()).bottom, before.bottom);
  assert(await clip.evaluate(element => element.isConnected));

  await page.locator('#mv-zoom').selectOption('96');
  await scroll.hover();
  await page.mouse.wheel(120, 120);
  await page.waitForFunction(() => {
    const pane = document.getElementById('mv-timeline-scroll');
    return pane.scrollTop > 0 && pane.scrollLeft > 0;
  });
  await grip.press('End');
  const wide = Number(await grip.getAttribute('aria-valuemax'));
  assert.equal(await height(), wide);
  const expanded = await positions();
  near(expanded.bottom, before.bottom);
  assert(expanded.preview >= 143);
  await page.reload();
  await grip.waitFor();
  assert.equal(await height(), wide);

  await page.setViewportSize({ width: 408, height: 600 });
  await page.waitForFunction(wideHeight => {
    const grip = document.getElementById('mv-timeline-resizer');
    const height = document.getElementById('mv-timeline-scroll').clientHeight;
    return height < wideHeight && height === Number(grip.getAttribute('aria-valuemax')) &&
      height === Number(grip.getAttribute('aria-valuenow'));
  }, wide);
  const portrait = await positions();
  near(portrait.bottom, portrait.workspaceBottom);
  near(portrait.bottom, portrait.viewportBottom);
  assert(portrait.preview >= 107);
  await page.setViewportSize({ width: 1180, height: 820 });
  await page.waitForFunction(expected => document.getElementById('mv-timeline-scroll').clientHeight === expected, wide);
  await grip.press('Home');
  assert.equal(await height(), 62);
  assert.equal(await scroll.evaluate(element => element.style.getPropertyValue('--mv-timeline-height')), '');
}

// The workbench process ends before its library folder is removed.
function stopped(child) {
  return new Promise(resolve => {
    if (child.exitCode !== null || child.signalCode !== null) return resolve();
    child.once('exit', () => resolve());
    child.kill();
  });
}

async function run() {
  let server, browser;
  try {
    server = await startServer();
    browser = await chromium.launch({ executablePath: process.env.CHROMIUM_EXECUTABLE || undefined, headless: true,
      args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] });
    const page = await browser.newPage({ locale: 'ko', viewport: { width: 1180, height: 820 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await localAndGame(page, server.url);
    const layout = await page.locator('.mv-workspace').evaluate(element => {
      const rect = selector => element.querySelector(selector).getBoundingClientRect();
      const stage = rect('.mv-preview'), inspector = rect('.mv-inspector'), timeline = rect('.mv-timeline');
      return stage.right < inspector.left && stage.top === inspector.top && timeline.top > stage.bottom &&
        timeline.left === stage.left && timeline.right === inspector.right;
    });
    assert(layout, 'The timeline spans the preview and inspector columns');
    await timelineResize(page);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ status: 'PASS', evidence }));
  } finally {
    if (browser) await browser.close();
    if (server) await stopped(server.processHandle);
    fs.rmSync(library, { recursive: true, force: true });
  }
}

run().catch(error => { console.error(error); process.exitCode = 1; });
