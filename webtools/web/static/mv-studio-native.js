/* MV Studio transport for the host's original SIFAS runtime. */
(function (global) {
  "use strict";

  const actions = new Set(["open", "reload", "close", "play", "pause", "seek", "previewEdits", "viewport", "camera"]);
  const phases = new Set(["idle", "opening", "ready", "closed", "error"]);
  const qualityModes = new Set([10, 20, 30, 40]);
  const commandTimeout = 6000;
  const closeTimeout = 15000;
  const byId = (id) => document.getElementById(id);
  const int = (value, min) => Number.isInteger(value) && value >= min && value <= 2147483647;
  const cameraPose = (pose) => Array.isArray(pose) && pose.length === 8 && pose.every(Number.isFinite)
    && Math.hypot(...pose.slice(3, 7)) > 0 && pose[7] > 0 && pose[7] < 180;
  const labels = {
    "Original renderer": ["원본 엔진", "元のゲームエンジン"],
    "Web preview": ["웹 미리보기", "Webプレビュー"],
    "Open native MV": ["원본 엔진으로 열기", "ゲームエンジンで開く"],
    "Native MV stage": ["원본 MV 스테이지", "元のMVステージ"],
    "Choose a stage": ["스테이지를 선택하세요", "ステージを選択"],
    "Loading original engine…": ["원본 엔진 불러오는 중…", "元のゲームエンジンを読み込み中…"],
    "Original engine ready": ["원본 엔진 준비됨", "元のゲームエンジンの準備完了"],
    "Choose a supported 3D preset in MV quality settings.": ["MV 화질 설정에서 지원되는 3D 프리셋을 선택하세요.", "MV画質設定で対応する3Dプリセットを選んでください。"],
    "Reopen the original MV to use the selected quality preset.": ["선택한 화질 프리셋을 사용하려면 원본 MV를 다시 여세요.", "選択した画質プリセットを使うには元のMVを開き直してください。"],
    "Stage controls are disabled in the original MV.": ["현재 원본 MV의 무대 제어가 꺼져 있습니다.", "現在、元のMVのステージ制御は無効です。"],
    "Original MV quality: {preset}": ["원본 MV 화질 · {preset}", "元のMV画質 · {preset}"],
    "Closing original engine…": ["원본 엔진 닫는 중…", "元のゲームエンジンを閉じています…"],
    "The original engine has not confirmed that it closed.": ["원본 엔진이 종료를 확인하지 않았습니다.", "元のゲームエンジンの終了を確認できませんでした。"],
    "This MV has no available game stage.": ["이 MV에 실행할 수 있는 게임 스테이지가 없습니다.", "このMVには再生できるゲームステージがありません。"],
    "Load a game MV to use the original renderer.": ["원본 엔진을 사용하려면 게임 MV를 불러오세요.", "元のゲームエンジンを使うにはゲームのMVを読み込んでください。"],
    "Use Web preview to play the imported media in this project.": ["이 프로젝트에 가져온 에셋을 재생하려면 웹 미리보기를 사용하세요.", "このプロジェクトの取り込み素材を再生するにはWebプレビューを使ってください。"],
    "Use Web preview to change costumes on this device.": ["이 기기에서 의상을 바꾸려면 웹 미리보기를 사용하세요.", "この端末で衣装を変更するにはWebプレビューを使ってください。"],
    "Use Web preview to change this performer's costume.": ["이 출연자의 의상을 바꾸려면 웹 미리보기를 사용하세요.", "この出演者の衣装を変更するにはWebプレビューを使ってください。"],
    "The selected costumes are unavailable in the original renderer.": ["선택한 의상을 원본 엔진에서 사용할 수 없습니다.", "選択した衣装を元のゲームエンジンで使用できません。"],
    "Import this MV for the connected game's region and platform.": ["연결된 게임의 리전과 플랫폼으로 이 MV를 불러오세요.", "接続中のゲームと同じ地域・プラットフォームのMVを読み込んでください。"],
    "Reload native MV": ["원본 MV 다시 열기", "ゲームのMVを再読み込み"],
    "Reopen native preview": ["원본 미리보기 다시 열기", "ゲームのプレビューを開き直す"],
    "Apply edits to game": ["게임에 편집 적용", "編集をゲームに適用"],
    "Apply your timeline edits to the game, then reload the native MV.": ["타임라인 편집을 게임에 적용한 다음 원본 MV를 다시 여세요.", "タイムラインの編集をゲームに適用してから、MVを再読み込みしてください。"],
    "After applying the edits, restart the game to load the updated catalog.": ["편집을 적용한 뒤 게임을 재시작하면 새 카탈로그를 불러올 수 있습니다.", "編集を適用したあと、ゲームを再起動して更新済みカタログを読み込んでください。"],
    "Original engine preview updated": ["원본 엔진 미리보기에 편집을 반영했습니다", "元のゲームエンジンのプレビューを更新しました"],
    "Some edits need Apply edits to game.": ["일부 편집은 ‘게임에 편집 적용’으로 반영할 수 있습니다.", "一部の編集は「編集をゲームに適用」で反映できます。"],
    "The original MV engine did not respond.": ["원본 MV 엔진이 응답하지 않았습니다.", "元のMVエンジンが応答しませんでした。"],
    "The original MV session ended. Your timeline edits are still here.": ["원본 MV 세션이 종료됐습니다. 타임라인 편집은 그대로 남아 있습니다.", "元のMVセッションが終了しました。タイムラインの編集は保持されています。"],
    "Choose a native MV stage before jumping to a cue.": ["큐로 이동하기 전에 원본 MV 무대를 선택하세요.", "キューに移動する前にオリジナルMVのステージを選択してください。"],
    "The original engine cannot seek to this cue.": ["원본 엔진에서 이 큐로 이동할 수 없습니다.", "オリジナルエンジンでこのキューに移動できません。"],
    "The original MV engine is unavailable.": ["원본 MV 엔진을 사용할 수 없습니다.", "元のMVエンジンを利用できません。"]
  };

  function nativeSource(project) {
    const source = project?.source;
    return source?.kind === "game" && ["gl", "jp"].includes(source.region)
      && int(source.liveId, 1) && int(source.assetId, 1) ? source : null;
  }

  function hasImportedMedia(project) {
    return project?.assets?.some((asset) => {
      // Catalog assets have sequential IDs. Individual file imports use 16 hex digits.
      const url = asset?.previewUrl;
      if (!url || !/^[0-9a-f]{16}$/.test(asset.id)) return false;
      if (asset.kind === "stage") return project.stage?.glb === url;
      if (asset.kind === "audio") return project.soundtrack?.url === url;
      if (asset.kind === "performer" || asset.kind === "outfit") return project.performers?.some((actor) => actor.glb === url);
      return ["effect", "props", "background"].includes(asset.kind);
    }) === true;
  }

  const androidSource = (source) => source?.platform === "android" && source.region === "gl";
  const nativeDeck = (source) => source.deck?.deckType === 1 ? 1 : 2;
  const nonPlayable = (actor) => actor?.nonPlayable === true || actor?.suitSource === "nonPlayable";

  function nativeLineup(project) {
    const actors = project?.performers || [];
    if (!actors.some((actor) => actor?.suitSource === "pinned")) return [];
    if (actors.length > 12 || actors.some((actor) => actor?.suitSource === "pinned" && nonPlayable(actor))) return null;
    const lineup = actors.filter((actor) => !nonPlayable(actor)).map((actor) => ({ position: actor?.position, memberId: actor?.memberId,
      suitId: actor?.costumeId, viewStatus: actor?.viewStatus ?? 1 }));
    if (lineup.some(({ position, memberId, suitId, viewStatus }) => !int(position, 1) || position > 12 ||
      !int(memberId, 1) || !int(suitId, 1) || ![1, 2].includes(viewStatus)) ||
      new Set(lineup.map(({ position }) => position)).size !== lineup.length) return null;
    return lineup.sort((a, b) => a.position - b.position);
  }

  function nativeTargets(catalog, source, lineup = []) {
    if (catalog?.region !== source.region || !Array.isArray(catalog?.songs)) return [];
    const song = catalog.songs.find((value) => value?.id === source.liveId);
    const androidDeck = androidSource(source)
      ? { deckType: nativeDeck(source), ...(lineup.length ? { lineup } : {}),
          ...(source.originalBeforeMod === true ? { stockCatalog: true } : {}) } : {};
    const seen = new Set();
    return (Array.isArray(song?.variants) ? song.variants : []).filter((stage) => {
      if (stage?.source !== "mv" || stage.id !== source.assetId || !int(stage.nativeDifficultyId, 1)
          || !int(stage.pickerStageId, 0) || seen.has(stage.pickerStageId)) return false;
      seen.add(stage.pickerStageId);
      return true;
    }).map((stage) => ({ stage, target: { region: source.region, liveId: source.liveId,
      nativeDifficultyId: stage.nativeDifficultyId, pickerStageId: stage.pickerStageId, assetId: source.assetId,
      ...androidDeck } }));
  }

  function nativeViewport(element, shown, rect = element.getBoundingClientRect()) {
    const viewport = global.visualViewport;
    const viewportWidth = viewport?.width || global.innerWidth || 0;
    const viewportHeight = viewport?.height || global.innerHeight || 0;
    const clamp = (value, total) => Math.max(0, Math.min(total, value));
    const left = viewport?.offsetLeft || 0, top = viewport?.offsetTop || 0;
    const x = clamp(rect.left - left, viewportWidth);
    const y = clamp(rect.top - top, viewportHeight);
    const width = Math.max(0, clamp(rect.right - left, viewportWidth) - x);
    const height = Math.max(0, clamp(rect.bottom - top, viewportHeight) - y);
    return { x, y, width, height, viewportWidth, viewportHeight, visible: shown && width > 0 && height > 0 };
  }

  function compositeViewport(rect) {
    const body = document.body;
    if (rect) {
      body.style.setProperty("--mv-native-left", `${rect.left}px`);
      body.style.setProperty("--mv-native-top", `${rect.top}px`);
      body.style.setProperty("--mv-native-right", `${rect.right}px`);
      body.style.setProperty("--mv-native-bottom", `${rect.bottom}px`);
    }
    body.classList.toggle("mv-composited-preview", !!rect);
  }

  const liveTrack = (track) => {
    if (track?.label === "CameraMotion/Camera1" && track.nativeClass === "AnimationTrack") return 1;
    if (track?.label === "StageEffect/Expert/Control/Floor" && track.nativeClass === "CustomControlTrack") return 2;
    return 0;
  };
  const sameJSON = (first, second) => JSON.stringify(first) === JSON.stringify(second);
  const framesExceptFov = (frames) => frames?.map(({ fov, ...frame }) => frame);
  const derivedTiming = new Set(["blendIn", "blendOut", "preExtrapolationTime", "postExtrapolationTime"]);
  const floorValues = (values) => Object.fromEntries(Object.entries(values || {}).filter(([key]) => !derivedTiming.has(key)));
  const validSpan = (event) => event && Number.isFinite(event.start) && event.start >= 0
    && Number.isFinite(event.duration) && event.duration > 0;

  function liveTimelineEdits(project, supported) {
    const originals = project?.editor?.originals || {};
    const edits = [];
    const originalEntries = Object.entries(originals);
    if (!originalEntries.length) return { edits, remaining: false };
    let remaining = false;
    const include = (kind, track, source, destination = null, value = 0) => {
      if (!supported.includes(kind) || !validSpan(source) || (destination && !validSpan(destination))) {
        remaining = true;
        return;
      }
      edits.push({ kind, track, sourceStartSeconds: source.start, sourceDurationSeconds: source.duration,
        startSeconds: destination ? destination.start : 0, durationSeconds: destination ? destination.duration : 0, value });
    };
    for (const track of project?.tracks || []) {
      const trackCode = liveTrack(track);
      const current = new Map(track.events.map((event) => [event.id, event]));
      for (const event of track.events) {
        const before = originals[event.id];
        if (event.sourceEvent && before === null) {
          const source = originals[event.sourceEvent];
          if (trackCode === 2 && source && sameJSON(floorValues(event.values), floorValues(source.values))) {
            include(3, trackCode, source, event);
          } else remaining = true;
        } else if (before && !sameJSON(event, before)) {
          if (trackCode === 2 && before.label === event.label
              && sameJSON(floorValues(event.values), floorValues(before.values))) {
            if (event.start !== before.start || event.duration !== before.duration) include(2, trackCode, before, event);
          } else if (trackCode === 1 && event.start === before.start && event.duration === before.duration
              && event.label === before.label) {
            const beforeValues = before.values || {}, values = event.values || {};
            const { keyframes: oldFrames, ...oldFields } = beforeValues;
            const { keyframes: frames, ...fields } = values;
            const fov = frames?.[0]?.fov;
            if (Array.isArray(frames) && frames.length && Array.isArray(oldFrames)
                && oldFrames.length === frames.length && sameJSON(fields, oldFields)
                && sameJSON(framesExceptFov(frames), framesExceptFov(oldFrames))
                && Number.isFinite(fov) && fov >= 1 && fov <= 179 && frames.every((key) => key.fov === fov)) {
              include(1, trackCode, before, null, fov);
            } else remaining = true;
          } else remaining = true;
        }
      }
      for (const [id, before] of originalEntries) {
        if (!before || !id.startsWith(track.id + ":") || current.has(id)) continue;
        if (trackCode === 2) include(4, trackCode, before);
        else if (trackCode === 1) include(5, trackCode, before);
        else remaining = true;
      }
    }
    return { edits: edits.length > 8 ? [] : edits, remaining: remaining || edits.length > 8 };
  }

  function receiveStatus(value) {
    value = value?.status || value;
    if (!value || typeof value.available !== "boolean" || !phases.has(value.phase) || !Array.isArray(value.actions)) return null;
    const session = typeof value.session === "string" && value.session.length > 0 && value.session.length <= 128 ? value.session : null;
    if (value.available && ["opening", "ready"].includes(value.phase) && !session) return null;
    const duration = Number.isFinite(value.duration) && value.duration > 0 ? value.duration : 0;
    const time = Number.isFinite(value.time) ? Math.max(0, duration ? Math.min(value.time, duration) : value.time) : 0;
    const live = value.available && value.phase === "ready";
    const camera = value.freeCamera;
    const platform = ["android", "ios"].includes(value.platform) ? value.platform : null;
    const freeCamera = live && cameraPose(camera?.pose) && typeof camera.active === "boolean"
      && Number.isSafeInteger(camera.completedRequestId) && camera.completedRequestId >= 0
      && [-1, 0, 1].includes(camera.commandResult) ? { pose: camera.pose.slice(), active: camera.active,
        completedRequestId: camera.completedRequestId, commandResult: camera.commandResult } : null;
    return { available: value.available, phase: value.phase, session, time, duration,
      playing: value.phase === "ready" && value.playing === true,
      platform,
      region: ["gl", "jp"].includes(value.region) ? value.region : null,
      preferredRenderer: value.available && platform && value.preferredRenderer === "original" ? "original" : null,
      viewportComposited: value.available && !!platform && value.viewportComposited === true,
      stockCatalogAvailable: value.available && value.platform === "android" && value.stockCatalogAvailable === true,
      costumeSelection: value.available && platform === "android" && value.region === "gl" && value.costumeSelection === true,
      viewportAttached: typeof value.viewportAttached === "boolean" ? value.viewportAttached : null,
      qualityModes: Array.isArray(value.qualityModes) ? [...new Set(value.qualityModes.filter((mode) => qualityModes.has(mode)))] : [],
      qualityMode: live && qualityModes.has(value.qualityMode) ? value.qualityMode : null,
      stageControl: live && typeof value.stageControl === "boolean" ? value.stageControl : null,
      previewEdits: Array.isArray(value.previewEdits) ? value.previewEdits.filter((kind) => int(kind, 1)) : [], freeCamera,
      actions: value.actions.filter((action) => actions.has(action)) };
  }

  function releasedSession(value, session) {
    return value && value.viewportAttached !== true && (!value.session || value.session === session)
      && (value.phase === "closed" || value.phase === "error" || !value.session && (!value.available || value.phase === "idle"));
  }

  function confirmedClose(value, session) {
    return releasedSession(value, session) && (value.phase === "closed" || value.viewportAttached === false);
  }

  function createTransport(bridge) {
    let next = 0;
    const pending = new Map();
    function receive(event) {
      let reply;
      try { reply = JSON.parse(event.data); } catch (_) { return; }
      if (reply?.version !== 1 || typeof reply.ok !== "boolean") return;
      const request = pending.get(reply.id);
      if (!request) return;
      pending.delete(reply.id);
      global.clearTimeout(request.timeout);
      if (reply.ok) request.resolve(reply.result);
      else request.reject(new Error(typeof reply.error === "string" ? reply.error.slice(0, 512) : "The original MV engine is unavailable."));
    }
    if (typeof bridge.addEventListener === "function") bridge.addEventListener("message", receive);
    else bridge.onmessage = receive;
    return function send(command, values = {}, timeout = commandTimeout) {
      return new Promise((resolve, reject) => {
        const id = ++next;
        const cancel = () => {
          pending.delete(id);
          reject(new Error("The original MV engine did not respond."));
        };
        const timer = global.setTimeout(cancel, timeout);
        pending.set(id, { resolve, reject, timeout: timer });
        try { bridge.postMessage(JSON.stringify({ version: 1, id, command, ...values })); }
        catch (_) { global.clearTimeout(timer); cancel(); }
      });
    };
  }

  function create(options) {
    const controls = byId("mv-native-controls"), toggle = byId("mv-native-toggle");
    const choices = byId("mv-native-stage"), chooseRow = byId("mv-native-stage-row");
    const open = byId("mv-native-open"), apply = byId("mv-native-apply"), message = byId("mv-native-status");
    let send, status, visible = false, active = false, locked = false;
    let preferredPlatform = null, rendererChosen = false;
    const rendererChoiceKey = () => preferredPlatform === "ios" ? "elichika.mv.iosRenderer" : "elichika.mv.androidRenderer";
    let source, project, list = [], selected = null, opened = null, catalog, pending = false, closing = false, notice = "";
    let importedMedia = false;
    let autoOpen = null, restorePlayback = null, lineup = [];
    let generation = 0, sequence = 0, applied = 0, pollTimer = 0, viewportFrame = 0, viewportKey = "";
    let visibilityVersion = 0, transportNotice = "";
    let queuedSeek = null, seeking = false, commandQueue = Promise.resolve();
    let previewTimer = 0, previewPending = false, previewMayNeedClear = false;
    let previewSignature = "", previewAttempt = "", previewNotice = "";
    const tr = (key) => labels[key]?.[options.language() === "ko" ? 0 : options.language() === "ja" ? 1 : -1] || key;
    const capable = (name) => status?.available && status.actions.includes(name);
    const matchingProfile = () => source && (!status?.platform || status.platform === source.platform)
      && (!status?.region || status.region === source.region) && (!source.originalBeforeMod || status?.stockCatalogAvailable);
    const costumeLimitation = (actor) => {
      if (!active) return "";
      if (!status?.costumeSelection || !androidSource(source)) return tr("Use Web preview to change costumes on this device.");
      return nonPlayable(actor) ? tr("Use Web preview to change this performer's costume.") : "";
    };
    const ready = () => active && !importedMedia && status?.available && status.phase === "ready" && status.session && opened
      && matchingProfile() && opened.region === source.region && opened.liveId === source.liveId && opened.assetId === source.assetId
      && (opened.stockCatalog === true) === (source.originalBeforeMod === true)
      && lineup !== null && (!lineup.length || status.costumeSelection && androidSource(source))
      && (!androidSource(source) || opened.deckType === nativeDeck(source) && sameJSON(opened.lineup || [], lineup));
    const can = (command) => Boolean(!closing && ready() && capable(command));
    const sameStage = () => ready() && opened.pickerStageId === selected?.pickerStageId
      && opened.nativeDifficultyId === selected.nativeDifficultyId;
    const selectedQuality = () => project?.quality?.mode ?? null;
    const canChooseQuality = (mode) => status?.qualityModes.includes(mode);
    const unsupportedQuality = () => status?.qualityModes.length && selectedQuality() !== null && !canChooseQuality(selectedQuality());

    function reviewMode(value) {
      if (value !== project || value?.nativeTimeline !== true || !source || source.pack || importedMedia || !matchingProfile()) return "unavailable";
      if (lineup === null || lineup.length && (!status?.costumeSelection || !androidSource(source))) return "unavailable";
      if (!visible || locked || pending || closing || status?.phase === "opening" || restorePlayback?.playback.review) return "busy";
      if (sameStage()) return seekTransportReady() ? "seek" : "unavailable";
      return capable("open") ? "open" : "unavailable";
    }

    function seekTransportReady() {
      return can("seek") && status.duration > 0;
    }

    function reviewAt(value, time) {
      if (!Number.isFinite(time) || time < 0) return false;
      const mode = reviewMode(value);
      if (mode === "seek") {
        if (time <= status.duration) { seek(time); return true; }
        notice = "The original engine cannot seek to this cue.";
        render();
      } else if (mode === "open") {
        if (unsupportedQuality()) {
          notice = "Choose a supported 3D preset in MV quality settings.";
          render();
          return false;
        }
        autoOpen = { project, playback: { time, playing: false, review: true } };
        if (!active) selectOriginalRenderer();
        else if (!selected) prepare();
        else render();
        return true;
      }
      return false;
    }

    function render() {
      if (closing || !visible || !ready() || !status.viewportComposited ||
          (status.platform === "ios" && status.viewportAttached !== true)) compositeViewport(null);
      controls.hidden = !active && !capable("open");
      toggle.textContent = tr(active ? "Web preview" : "Original renderer");
      toggle.disabled = locked || pending;
      toggle.setAttribute("aria-pressed", String(active));
      chooseRow.hidden = !active || !list.length || list.length === 1 && !!selected;
      choices.disabled = pending || locked;
      open.hidden = !active || !list.length;
      open.textContent = tr(sameStage()
        ? capable("reload") ? "Reload native MV" : "Reopen native preview"
        : "Open native MV");
      const canOpen = capable("open") && (!opened || capable("close"));
      open.disabled = pending || locked || importedMedia || !selected || !matchingProfile() || unsupportedQuality()
        || status?.phase === "opening" || !(canOpen || sameStage() && capable("reload"));
      apply.hidden = !active || !project?.nativeTimeline || !matchingProfile();
      apply.disabled = pending || locked;
      apply.textContent = tr("Apply edits to game");
      const currentPreset = status?.qualityMode;
      const presets = project?.quality?.modes;
      const presetName = currentPreset != null && Array.isArray(presets)
        && presets.find((preset) => preset?.id === currentPreset)?.label;
      const qualityNotice = sameStage() && currentPreset != null && canChooseQuality(selectedQuality())
        && currentPreset !== selectedQuality() ? "Reopen the original MV to use the selected quality preset."
        : status?.stageControl === false ? "Stage controls are disabled in the original MV." : "";
      const key = active && source && !matchingProfile() ? "Import this MV for the connected game's region and platform."
        : closing ? "Closing original engine…"
        : active && unsupportedQuality() ? "Choose a supported 3D preset in MV quality settings."
        : notice || transportNotice || (active && (pending || status?.phase === "opening") ? "Loading original engine…"
        : ready() ? qualityNotice || (capable("previewEdits") && previewNotice)
          || (presetName ? "Original MV quality: {preset}" : "Original engine ready") : "");
      message.textContent = key === "Original MV quality: {preset}" ? tr(key).replace("{preset}", () => presetName) : tr(key);
      message.hidden = !key;
      options.onControls();
      // A successful import can reach this point before its catalog or stage selection is ready.
      if (autoOpen && autoOpen.project === project && visible && !closing && !open.hidden && !open.disabled) openStage();
    }

    function resetSession() {
      queuedSeek = null;
      restorePlayback = null;
      compositeViewport(null);
      global.cancelAnimationFrame(viewportFrame);
      viewportFrame = 0; viewportKey = "";
      global.clearTimeout(previewTimer);
      previewSignature = ""; previewAttempt = ""; previewNotice = ""; previewMayNeedClear = false;
    }

    function setStatus(value, owner, order, allowNewSession = false) {
      if (owner !== generation || !allowNewSession && order < applied) return;
      const next = receiveStatus(value);
      if (!next) return;
      if (!allowNewSession && opened && status?.session) {
        if (releasedSession(next, status.session)) {
          opened = null;
          resetSession();
          if (!closing) notice = "The original MV session ended. Your timeline edits are still here.";
        } else if (next.session !== status.session || !next.available && !visible) {
          return;
        }
      }
      if (next.viewportAttached === false && status?.viewportAttached === true) viewportKey = "";
      status = next;
      if (next.preferredRenderer === "original") preferredPlatform = next.platform;
      applied = Math.max(applied, order);
      transportNotice = "";
      chooseDefaultRenderer();
      render();
      if (ready()) options.onTime(status);
      restorePosition();
      if (can("previewEdits") && !previewSignature) schedulePreviewEdits();
      updateViewport();
    }

    function connect() {
      if (!send && typeof global.ElichikaOriginalMvNative?.postMessage === "function") {
        send = createTransport(global.ElichikaOriginalMvNative);
      }
      return send;
    }

    async function poll() {
      if (!visible || closing || !connect()) return;
      const owner = generation, visibility = visibilityVersion, order = ++sequence;
      try {
        const session = status?.session;
        const value = await send("status", active && session ? { session } : {});
        if (visibility === visibilityVersion) setStatus(value, owner, order);
      } catch (error) {
        if (owner === generation && visibility === visibilityVersion && active && order >= applied) {
          transportNotice = error.message;
          render();
        }
      }
      if (visible && active && !closing && owner === generation && visibility === visibilityVersion) schedulePoll();
    }

    function schedulePoll() {
      global.clearTimeout(pollTimer);
      pollTimer = global.setTimeout(poll, 250);
    }

    function fillChoices() {
      const first = document.createElement("option");
      byId("mv-native-stage-label").textContent = tr("Native MV stage");
      first.value = ""; first.textContent = tr("Choose a stage");
      choices.replaceChildren(first);
      const titles = list.map(({ stage }) => options.stageLabel(stage));
      for (const [index, { target }] of list.entries()) {
        const option = document.createElement("option");
        option.value = String(target.pickerStageId);
        const title = titles[index];
        option.textContent = titles.indexOf(title) !== titles.lastIndexOf(title) ? `${title} · #${target.pickerStageId}` : title;
        choices.appendChild(option);
      }
      choices.value = selected ? String(selected.pickerStageId) : "";
    }

    async function prepare() {
      catalog?.abort();
      const owner = ++generation;
      list = []; selected = null; fillChoices();
      notice = importedMedia ? "Use Web preview to play the imported media in this project."
        : source ? "" : "Load a game MV to use the original renderer.";
      if (lineup === null) notice = "The selected costumes are unavailable in the original renderer.";
      else if (lineup.length && costumeLimitation()) notice = "Use Web preview to change costumes on this device.";
      pending = !notice && Boolean(matchingProfile());
      render();
      if (!pending) return;
      const request = catalog = new AbortController(), expected = source;
      try {
        const data = await options.catalog(expected.region, request.signal);
        if (owner !== generation) return;
        list = nativeTargets(data, expected, lineup);
        selected = int(expected.pickerStageId, 0)
          ? list.find(({ target }) => target.pickerStageId === expected.pickerStageId)?.target || null
          : list.length === 1 ? list[0].target : null;
        fillChoices();
        if (!list.length) notice = "This MV has no available game stage.";
      } catch (error) {
        if (owner === generation && error.name !== "AbortError") notice = error.message;
      } finally {
        if (owner === generation) {
          if (autoOpen?.playback?.review && !selected) {
            autoOpen = null;
            if (!notice && list.length) notice = "Choose a native MV stage before jumping to a cue.";
          }
          pending = false; catalog = null; render();
        }
      }
    }

    async function closeSession() {
      const previous = opened, session = previous && status?.session;
      if (!session) return;
      const owner = generation;
      const unconfirmed = "The original engine has not confirmed that it closed.";
      closing = true;
      render();
      try {
        await commandQueue;
        if (owner !== generation || opened !== previous) return;
        let next, failure;
        try {
          if (!capable("close")) throw new Error(unconfirmed);
          next = receiveStatus(await send("close", { session }, closeTimeout));
        } catch (error) { failure = error; }
        // A reply can be lost after the host has released the surface.
        if (!confirmedClose(next, session)) {
          next = receiveStatus(await send("status", { session }).catch(() => null));
        }
        if (owner !== generation || opened !== previous) return;
        if (!confirmedClose(next, session)) throw failure || new Error(unconfirmed);
        setStatus(next, owner, ++sequence);
      } finally {
        closing = false;
      }
    }

    async function openStage() {
      if (open.disabled || !selected || !connect()) return;
      const playback = autoOpen?.playback;
      autoOpen = null;
      const target = selected, owner = ++generation, visibility = visibilityVersion;
      const session = sameStage() && capable("reload") ? status.session : null;
      const request = session ? { session, target } : { target };
      const mode = selectedQuality();
      const negotiatedQuality = status.qualityModes.length > 0;
      if (canChooseQuality(mode)) request.qualityMode = mode;
      pending = true; notice = "";
      render();
      try {
        if (!session) await closeSession();
        if (owner !== generation) return;
        if (!session && negotiatedQuality && (!capable("open")
            || request.qualityMode != null && !canChooseQuality(request.qualityMode))) {
          throw new Error("The original MV engine is unavailable.");
        }
        const order = ++sequence;
        const value = await send(session ? "reload" : "open", request, 125000);
        const next = receiveStatus(value);
        if (owner !== generation) {
          if (next?.session && next.actions.includes("close")) send("close", { session: next.session }).catch(() => {});
          return;
        }
        if (!next || !next.available || !next.session || !["opening", "ready"].includes(next.phase)) {
          throw new Error("The original MV engine is unavailable.");
        }
        if (next.session !== status?.session) resetSession();
        opened = target;
        if (playback && (!playback.review || visible && visibility === visibilityVersion)) {
          restorePlayback = { playback, owner, session: next.session };
        }
        setStatus(value, owner, order, true);
        if (!visible && can("pause")) command("pause");
      } catch (error) {
        if (owner === generation) notice = error.message;
      } finally {
        if (owner === generation) { pending = false; render(); schedulePoll(); }
      }
    }

    function selectOriginalRenderer() {
      active = true;
      options.onMode(true);
      prepare();
    }

    function chooseDefaultRenderer() {
      if (rendererChosen || locked || pending || !preferredPlatform || !capable("open")) return;
      rendererChosen = true;
      try { if (global.sessionStorage.getItem(rendererChoiceKey()) === "web") return; } catch (_) {}
      selectOriginalRenderer();
    }

    function rememberRenderer() {
      rendererChosen = true;
      if (preferredPlatform) {
        try { global.sessionStorage.setItem(rendererChoiceKey(), active ? "original" : "web"); } catch (_) {}
      }
    }

    async function changeMode() {
      if (locked || pending) return;
      if (!active) {
        if (!capable("open")) return;
        selectOriginalRenderer();
        rememberRenderer();
      } else {
        autoOpen = null;
        restorePlayback = null;
        const owner = ++generation;
        catalog?.abort(); catalog = null;
        global.clearTimeout(pollTimer);
        pending = true; notice = "";
        render();
        try { await closeSession(); }
        catch (error) {
          if (owner !== generation) return;
          pending = false; notice = error.message;
          render(); schedulePoll(); return;
        }
        if (owner !== generation) return;
        pending = false; active = false;
        rememberRenderer();
        options.onMode(false);
        render(); poll();
      }
    }

    function command(name, values = {}) {
      const owner = generation, visibility = visibilityVersion, session = status?.session;
      const result = commandQueue.then(async () => {
        if (owner !== generation || visibility !== visibilityVersion || session !== status?.session || !can(name)) return false;
        const order = ++sequence;
        try {
          const next = receiveStatus(await send(name, { session, ...values }));
          if (!next) throw new Error("The original MV engine did not respond.");
          setStatus(next, owner, order);
          return next.available && next.phase === "ready" && next.session === session
            && owner === generation && session === status?.session && Boolean(ready());
        } catch (error) {
          if (owner === generation && visibility === visibilityVersion) { notice = error.message; render(); }
          return false;
        }
      });
      commandQueue = result;
      return result;
    }

    async function setCamera(pose) {
      if (!visible || !can("camera") || !status.freeCamera || pose !== null && !cameraPose(pose)) return null;
      const owner = generation, visibility = visibilityVersion, session = status.session, order = ++sequence;
      try {
        const response = await send("camera", { session, pose });
        if (owner !== generation || visibility !== visibilityVersion || session !== status?.session || !can("camera")) return null;
        const next = receiveStatus(response);
        const id = response?.cameraRequestId;
        if (next?.session !== session || !next.freeCamera || !Number.isSafeInteger(id) || id <= 0) {
          throw new Error("The original MV engine did not respond.");
        }
        setStatus(next, owner, order);
        return id;
      } catch (error) {
        if (owner === generation && visibility === visibilityVersion && order >= applied) {
          notice = error.message;
          render();
        }
        return null;
      }
    }

    function schedulePreviewEdits() {
      if (!can("previewEdits") || previewPending) return;
      global.clearTimeout(previewTimer);
      previewTimer = global.setTimeout(flushPreviewEdits, 80);
    }

    async function flushPreviewEdits() {
      if (!can("previewEdits") || previewPending) return;
      const owner = generation;
      const { edits, remaining } = liveTimelineEdits(project, status.previewEdits);
      const signature = status.session + JSON.stringify(edits);
      if (signature === previewSignature && (!previewMayNeedClear || previewAttempt === previewSignature)) {
        previewNotice = remaining ? "Some edits need Apply edits to game." : edits.length ? "Original engine preview updated" : "";
        render();
        return;
      }
      if (signature === previewAttempt) return;
      previewAttempt = signature;
      if (!edits.length && !previewMayNeedClear) {
        previewSignature = signature;
        previewNotice = remaining ? "Some edits need Apply edits to game." : "";
        render();
        return;
      }
      previewPending = true;
      // An unacknowledged packet may still have reached the engine.
      if (edits.length) previewMayNeedClear = true;
      const accepted = await command("previewEdits", { edits });
      previewPending = false;
      if (accepted && owner === generation) {
        previewMayNeedClear = edits.length > 0;
        previewSignature = signature;
        previewNotice = remaining ? "Some edits need Apply edits to game." : edits.length ? "Original engine preview updated" : "";
        notice = "";
        render();
      }
      schedulePreviewEdits();
    }

    async function seek(seconds) {
      if (!can("seek")) return;
      queuedSeek = Math.max(0, Math.min(status.duration, seconds));
      if (seeking) return;
      seeking = true;
      try {
        while (queuedSeek !== null && can("seek")) {
          const time = queuedSeek;
          queuedSeek = null;
          await command("seek", { time });
        }
      } finally { seeking = false; }
    }

    async function restorePosition() {
      if (!restorePlayback || !visible || !ready() || restorePlayback.session !== status.session) return;
      const { playback, owner, session } = restorePlayback;
      // Android can present the first frame before its snapshot exposes a playback clock.
      if (playback.review && !seekTransportReady()) {
        const now = global.performance.now();
        restorePlayback.seekDeadline ??= now + commandTimeout;
        if (now < restorePlayback.seekDeadline) return;
      }
      restorePlayback = null;
      const current = () => visible && ready() && owner === generation && session === status.session;
      if (playback.review && (!seekTransportReady() || playback.time > status.duration)) {
        notice = "The original engine cannot seek to this cue.";
        render();
        return;
      }
      if (status.playing) await command("pause");
      if (current()) await seek(playback.time);
      if (current() && playback.playing) await command("play");
    }

    function updateViewport() {
      const canPublish = () => !closing && !importedMedia && opened && capable("viewport") && status?.session
        && (status.phase === "opening" || status.phase === "ready");
      if (!visible || !active || !canPublish()) compositeViewport(null);
      if (status?.platform === "android" && document.hidden) {
        // Activity lifecycle owns the viewport while the Android task is in the background.
        global.cancelAnimationFrame(viewportFrame);
        viewportFrame = 0;
        viewportKey = "";
        return;
      }
      if (!canPublish() || viewportFrame && visible) return;
      const publish = () => {
        viewportFrame = 0;
        if (!canPublish()) return;
        const rect = options.surface.getBoundingClientRect();
        const composited = status.viewportComposited;
        // Older hosts place a native hole above the entire web layer. Release it while editor overlays are open.
        const overlay = !composited && document.querySelector("dialog[open], #mv-panel-menu[open]");
        const shown = visible && active && !overlay;
        const viewport = nativeViewport(options.surface, shown, rect);
        const apple = status.platform === "ios";
        if (composited && apple) viewport.composited = true;
        compositeViewport(composited && viewport.visible && ready() && (!apple || status.viewportAttached === true) ? rect : null);
        const session = status.session;
        const key = session + JSON.stringify(viewport);
        if (key === viewportKey) return;
        viewportKey = key;
        const owner = generation, visibility = visibilityVersion, order = ++sequence;
        send("viewport", { session, viewport }).then((response) => {
          if (closing || owner !== generation || visibility !== visibilityVersion || viewportKey !== key) return;
          const next = receiveStatus(response);
          if (next?.session === session) setStatus(next, owner, order);
          else viewportKey = "";
        }).catch((error) => {
          if (owner !== generation || visibility !== visibilityVersion || viewportKey !== key) return;
          viewportKey = "";
          if (apple) compositeViewport(null);
          if (visible && order >= applied) { transportNotice = error.message; render(); }
        });
      };
      if (visible) viewportFrame = global.requestAnimationFrame(publish);
      else {
        if (viewportFrame) global.cancelAnimationFrame(viewportFrame);
        publish();
      }
    }

    toggle.addEventListener("click", changeMode);
    open.addEventListener("click", openStage);
    apply.addEventListener("click", () => {
      options.openApply();
      notice = capable("reload")
        ? "Apply your timeline edits to the game, then reload the native MV."
        : "After applying the edits, restart the game to load the updated catalog.";
      render();
    });
    choices.addEventListener("change", () => {
      selected = list.find(({ target }) => String(target.pickerStageId) === choices.value)?.target || null;
      render();
    });
    if (global.ResizeObserver) new global.ResizeObserver(updateViewport).observe(options.surface);
    if (global.MutationObserver) {
      new global.MutationObserver(updateViewport).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["open"] });
    }
    global.addEventListener("resize", updateViewport);
    global.addEventListener("scroll", updateViewport, true);
    global.visualViewport?.addEventListener("resize", updateViewport);
    global.visualViewport?.addEventListener("scroll", updateViewport);
    global.addEventListener("pagehide", (event) => { if (!event.persisted) closeSession().catch(() => {}); });

    return {
      get active() { return active; }, get status() { return status; }, costumeLimitation, can, editsChanged: schedulePreviewEdits,
      qualityChanged: render,
      seek: (time) => { if (Number.isFinite(time)) return seek(time); }, command, setCamera, reviewMode, reviewAt,
      openImported: (value, playback = null) => {
        if (value !== project || value?.nativeTimeline !== true || !active || !preferredPlatform || !matchingProfile() || source.pack) return;
        autoOpen = { project: value, playback };
        render();
      },
      setLocked: (value) => {
        if (locked === value) return;
        locked = value;
        chooseDefaultRenderer();
        render();
      },
      setProject: (value) => {
        if (project === value) return;
        autoOpen = null;
        restorePlayback = null;
        project = value; source = nativeSource(value); importedMedia = hasImportedMedia(value);
        lineup = nativeLineup(value);
        if (!active) return;
        if (!opened) { prepare(); return; }
        list = []; selected = null; fillChoices();
        const owner = ++generation;
        pending = true; render();
        closeSession().then(() => {
          if (owner === generation) prepare();
        }).catch((error) => {
          if (owner === generation) { pending = false; notice = error.message; render(); }
        });
      },
      setVisible: (value) => {
        if (visible === value) return;
        visible = value;
        visibilityVersion++;
        transportNotice = "";
        global.clearTimeout(pollTimer);
        if (visible) {
          render();
          restorePosition();
          poll();
        } else {
          if (autoOpen?.playback?.review) autoOpen = null;
          if (restorePlayback?.playback.review) restorePlayback = null;
          if (can("pause") && !(status?.platform === "android" && document.hidden)) command("pause");
        }
        updateViewport();
      },
      updateLanguage: () => { fillChoices(); render(); }
    };
  }

  global.MVStudioNative = Object.freeze({ create, nativeTargets, nativeViewport, liveTimelineEdits, receiveStatus, createTransport });
})(window);
