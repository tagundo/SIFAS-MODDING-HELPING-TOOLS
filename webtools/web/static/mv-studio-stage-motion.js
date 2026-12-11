(function (global) {
  "use strict";

  const kinds = { translation: "position", rotation: "quaternion", euler: "quaternion", scale: "scale", visibility: "visible",
    overlayTint: "overlayTint", overlayUV: "overlayUV", overlayColor: "overlayColor", overlayScalar: "overlayScalar",
    overlayAmbient: "overlayAmbient" };
  const materialKinds = new Set(["overlayTint", "overlayUV", "overlayColor", "overlayScalar", "overlayAmbient"]);
  // Unity RotationOrder (0 XYZ ... 4 ZXY, the default) -> three.js Euler order. Unity
  // names the axes in the order they apply (XYZ: q = qZ*qY*qX); three.js names
  // the product left to right, so the string reverses. The X mirror keeps it.
  const eulerOrders = ["ZYX", "YZX", "XZY", "ZXY", "YXZ", "XYZ"];
  const clamp = (x, low, high) => Math.min(high, Math.max(low, x));
  const number = (value, fallback) => Number.isFinite(value) ? value : fallback;
  const modulo = (x, divisor) => ((x % divisor) + divisor) % divisor;

  function clipTime(event, mix, time) {
    const { start, duration, values } = event;
    if (!Number.isFinite(start) || !(duration > 0) || !Number.isFinite(duration)) return null;
    let local = time - start;
    const pre = local < 0;
    const post = time >= start + duration;
    if (pre || post) {
      const mode = pre ? values.preExtrapolationMode : values.postExtrapolationMode;
      const limit = pre
        ? mix.preInfinite ? Infinity : values.preExtrapolationTime
        : mix.postInfinite ? Infinity : values.postExtrapolationTime;
      if (!mode || !(limit > 0) || (pre ? -local > limit : local - duration >= limit)) return null;
      if (mode === 1) local = pre ? 0 : duration;
      else if (mode === 2) local = pre ? duration - ((-local) % duration) : local % duration;
      else if (mode === 3) {
        const phase = modulo(local, 2 * duration);
        local = duration - Math.abs(phase - duration);
      } else if (mode !== 4) return null;
    }
    return local * number(values.timeScale, 1) + number(values.clipIn, 0);
  }

  function sampleTime(clip, local) {
    const seconds = clip.loop && clip.duration > 0 ? modulo(local, clip.duration) : clamp(local, 0, clip.duration);
    const duration = Math.fround(clip.duration);
    // The native AnimationClipPlayable sends a normalized float that the
    // packed curves convert back to local seconds in float32.
    return clip.sampleTimeF32 === true && duration > 0
      ? Math.fround(Math.fround(Math.fround(seconds / duration) * duration) + Math.fround(clip.start))
      : clip.start + seconds;
  }

  function weightedEvent(event, mix) {
    return { ...event, values: { ...event.values, mixIn: mix.mixIn, mixOut: mix.mixOut,
      postExtrapolationTime: mix.postInfinite ? Number.MAX_VALUE : event.values.postExtrapolationTime,
      preExtrapolationTime: mix.preInfinite ? Number.MAX_VALUE : event.values.preExtrapolationTime } };
  }

  function nativeActive(value) {
    // The native Animator's GameObject binding converts a float to bool.
    return Math.abs(Math.fround(value)) > Math.fround(.001);
  }

  function evaluate(curve, time) {
    const [mode, keys] = curve;
    if (mode === "constant") return keys;
    let left = 0, right = keys.length;
    while (left + 1 < right) {
      const middle = (left + right) >> 1;
      if (keys[middle][0] <= time) left = middle;
      else right = middle;
    }
    const [start, value] = keys[left], next = keys[left + 1];
    if (mode === "cubic") {
      if (Math.abs(start) > 1e20) return value[3];
      const delta = Math.max(0, time - start);
      return ((value[0] * delta + value[1]) * delta + value[2]) * delta + value[3];
    }
    if (next && next[0] > start) return value + (next[1] - value) * clamp((time - start) / (next[0] - start), 0, 1);
    return value;
  }

  function validCurve(curve) {
    if (!Array.isArray(curve)) return false;
    const [mode, keys] = curve;
    if (mode === "constant") return Number.isFinite(keys);
    return (mode === "linear" || mode === "cubic") && Array.isArray(keys) && keys.length > 0 &&
      keys.every((pair) => Array.isArray(pair) && Number.isFinite(pair[0]) &&
        (mode === "linear" ? Number.isFinite(pair[1]) :
          Array.isArray(pair[1]) && pair[1].length === 4 && pair[1].every(Number.isFinite)));
  }

  function activationTarget(track, group, stageMotion) {
    if (track.nativeClass !== "ActivationTrack" || !Object.hasOwn(stageMotion?.activations || {}, track.id)) return null;
    const original = group.nodes.get(0), ids = stageMotion.activations[track.id];
    if (!original || !Array.isArray(ids)) return null;
    const allowed = new Set(ids);
    return { node: original, base: original.userData.mvStageNode.active, track,
      events: track.events.filter((event) => allowed.has(event.sourceEvent || event.id)) };
  }

  function materialValue(node, source, scope, requiresMaterial) {
    const { kind, rendererClass, property } = source;
    if (kind === "overlayColor" || kind === "overlayScalar") {
      if (scope !== "world" || (rendererClass !== undefined && rendererClass !== 23)) return;
      const color = kind === "overlayColor";
      const value = global.MVStudioSoftBillboards?.materialChannel?.(node, kind, color ? "_Color" : property);
      if (color ? value?.isVector4 : Number.isFinite(value?.value)) return value;
      // A world MeshRenderer scalar of its own stage material (AS/Blend/Opaque _BlendRate).
      const own = color ? null : global.MVStudioStageMaterial?.materialChannel?.(node, kind, property);
      if (Number.isFinite(own?.value)) return own;
      return;
    }
    if (requiresMaterial) {
      const overlay = global.MVStudioStageOverlay?.materialChannel?.(node, kind, rendererClass, scope);
      if (overlay || scope !== "world" || rendererClass !== undefined) return overlay;
      // A world MeshRenderer without an overlay pass: its own stage material.
      return global.MVStudioStageMaterial?.materialChannel?.(node, kind, property);
    }
    if (rendererClass === undefined) return node.userData.mvStageOverlayChannels?.[kind];
  }

  function apply(T, root) {
    const groups = new Map(), acceptedEvents = new Set();
    root.traverse((node) => {
      const data = node.userData.mvStageNode;
      if (typeof data?.active !== "boolean") return;
      node.visible = data.active;
      if (typeof data.binding !== "string" || !Number.isInteger(data.path)) return;
      if (!groups.has(data.binding)) groups.set(data.binding, { nodes: new Map(), channels: new Map(), events: [] });
      const group = groups.get(data.binding);
      group.nodes.set(data.path, group.nodes.has(data.path) ? null : node);
    });
    if (!groups.size) return null;

    const euler = new T.Euler(0, 0, 0, "YXZ"), quaternion = new T.Quaternion();
    const radians = Math.PI / 180;
    let stageMotion, sourceTracks;
    function restore(channel) {
      const { node, kind, base, value, material } = channel;
      if (kind === "visible") node.visible = base;
      else if (kind === "overlayScalar") value.value = base;
      else {
        value.copy(base);
        if (!material) node.updateMatrix();
      }
    }

    function bind(project) {
      acceptedEvents.clear();
      for (const [binding, group] of groups) {
        for (const channel of group.channels.values()) if (channel.changed) restore(channel);
        group.channels.clear();
        group.events.length = 0;
        if (group.activation) group.activation.node.visible = group.activation.base;
        if (group.animation?.node) group.animation.node.visible = group.animation.node.userData.mvStageNode.active;
        group.animation = null;
        const tracks = (project?.tracks || []).filter((track) => track.binding === binding);
        const activations = tracks.map((track) => activationTarget(track, group, stageMotion)).filter(Boolean);
        group.activation = activations.length === 1 ? activations[0] : null;
        const animations = tracks.filter((track) => track.nativeClass === "AnimationTrack");
        if (animations.length !== 1) continue;
        const track = animations[0];
        group.animation = { node: group.nodes.get(0), quality: stageMotion?.quality?.[track.id] };
        for (const event of track.events || []) {
          const source = event.sourceEvent || event.id;
          if (!event.values || !Object.hasOwn(stageMotion?.mix || {}, source)) continue;
          const clip = stageMotion.clips?.[event.values.animation], mix = stageMotion.mix[source];
          if (!clip || !mix || !Array.isArray(clip.channels) || !Number.isFinite(clip.start) ||
              !Number.isFinite(clip.duration) || clip.duration < 0) continue;
          const materialScope = mix.materialScope === undefined ? "overlay" : mix.materialScope;
          if (materialScope !== "overlay" && materialScope !== "world") continue;
          const particleColors = clip.particleStartColors;
          if (particleColors !== undefined) {
            if (materialScope !== "world" || !Array.isArray(particleColors) || !particleColors.length ||
                !particleColors.every(row => group.nodes.get(row?.path) &&
                  Array.isArray(row.curves) && [3, 4].includes(row.curves.length) && row.curves.every(validCurve) &&
                  global.MVStudioStageLaserCores?.hasEmitter?.(group.nodes.get(row.path))) ||
                new Set(particleColors.map(row => row.path)).size !== particleColors.length) continue;
          }
          const samples = [], targets = [];
          if (materialScope !== "world" && clip.channels.some(row => row?.kind === "overlayColor" || row?.kind === "overlayScalar")) continue;
          const requiresMaterial = clip.requiresOverlayMaterial === true || materialScope === "world";
          for (const source of clip.channels) {
            if (!Object.hasOwn(kinds, source?.kind)) continue;
            const kind = kinds[source.kind], node = group.nodes.get(source.path);
            const material = materialKinds.has(kind), numeric = kind === "visible" || kind === "overlayScalar";
            if (!node || !Array.isArray(source.curves) || !source.curves.every(validCurve) ||
                source.curves.length !== (numeric ? 1 : material || source.kind === "rotation" ? 4 : 3) ||
                (source.kind === "euler" && source.rotationOrder !== undefined && !(Number.isInteger(source.rotationOrder) &&
                  eulerOrders[source.rotationOrder]))) continue;
            const value = material ? materialValue(node, source, materialScope, requiresMaterial) : node[kind];
            if (material && !value) continue;
            targets.push({source, kind, node, material, numeric, value});
          }
          // A missing material target must not leave a partial animation.
          if (requiresMaterial && (targets.length !== clip.channels.length || !targets.some(target => target.material))) continue;
          for (const {source, kind, node, material, numeric, value} of targets) {
            const id = material ? value : `${source.path}:${kind}`;
            if (!group.channels.has(id)) group.channels.set(id, {
              node, kind, value, material, numeric,
              base: kind === "overlayScalar" ? value.value : numeric ? value : value.clone(),
              nativeVisibility: clip.sampleTimeF32 === true &&
                (requiresMaterial || group.animation.quality === "stage_display" && source.visibilityType === "gameObject" ||
                  binding === "/EntryPoint/Live/Stages/MainStage/Effect/fx_par_so2056_05/root"),
              sum: numeric ? 0 : value.clone(), weight: 0, changed: false,
            });
            samples.push({ source, target: group.channels.get(id), values: new Array(source.curves.length) });
          }
          group.events.push({ track, event, clip, mix, samples });
          acceptedEvents.add(event);
        }
      }
    }

    function sample({ source, target, values }, time, weight) {
      for (let i = 0; i < values.length; i++) values[i] = evaluate(source.curves[i], time);
      if (target.numeric) target.sum += values[0] * weight;
      else if (target.kind === "quaternion") {
        if (source.kind === "euler") quaternion.setFromEuler(euler.set(values[0] * radians, -values[1] * radians, -values[2] * radians,
          eulerOrders[source.rotationOrder ?? 4]));
        else {
          quaternion.set(values[0], -values[1], -values[2], values[3]);
          if (!(quaternion.lengthSq() > 0)) return;
          quaternion.normalize();
        }
        if (target.weight > 0) target.sum.slerp(quaternion, weight / (target.weight + weight));
        else target.sum.copy(quaternion);
      } else {
        target.sum.x += values[0] * weight * (source.kind === "translation" ? -1 : 1);
        target.sum.y += values[1] * weight;
        target.sum.z += values[2] * weight;
        if (target.material) target.sum.w += values[3] * weight;
      }
      target.weight += weight;
    }

    function update(time, project) {
      if (project?.stageMotion !== stageMotion || project?.tracks !== sourceTracks) {
        stageMotion = project?.stageMotion;
        sourceTracks = project?.tracks;
        bind(project);
      }
      const quality = project?.quality?.values || {};
      for (const group of groups.values()) {
        const enabled = quality[group.animation?.quality] !== false;
        if (group.animation?.node) group.animation.node.visible = enabled && group.animation.node.userData.mvStageNode.active;
        for (const channel of group.channels.values()) {
          channel.weight = 0;
          if (channel.numeric) channel.sum = 0;
          else if (channel.kind !== "quaternion") channel.sum.set(0, 0, 0, 0);
        }
        if (enabled) for (const input of group.events) {
          const { track, event, clip, mix, samples } = input;
          if (track.muted) continue;
          const local = clipTime(event, mix, time);
          if (local === null) continue;
          const weight = global.MVStudioLighting.nativeWeight(weightedEvent(event, mix), time);
          if (!(weight > 0)) continue;
          const curveTime = sampleTime(clip, local);
          for (const row of samples) sample(row, curveTime, weight);
        }
        for (const channel of group.channels.values()) {
          if (!channel.weight) {
            if (channel.changed) restore(channel);
            channel.changed = false;
            continue;
          }
          const { node, kind, base, sum, weight, value, material } = channel, remainder = Math.max(0, 1 - weight);
          if (kind === "visible") {
            const active = (sum + Number(base) * remainder) / (weight + remainder);
            node.visible = channel.nativeVisibility ? nativeActive(active) : active > .5;
          } else if (kind === "overlayScalar") value.value = (sum + base * remainder) / (weight + remainder);
          else {
            if (kind === "quaternion") value.copy(base).slerp(sum, weight / (weight + remainder));
            else value.copy(sum).addScaledVector(base, remainder).multiplyScalar(1 / (weight + remainder));
            if (!material) node.updateMatrix();
          }
          channel.changed = true;
        }
        const activation = group.activation;
        if (activation) {
          const { node, base, track, events } = activation;
          node.visible = track.muted ? base :
            events.some((event) => time >= event.start && time < event.start + event.duration);
        }
      }
    }

    // The material values an AnimationTrack curve drives (a MaterialPropertyBlock in the game), read-only.
    function curveTargets() {
      const result = new Set();
      for (const group of groups.values()) for (const channel of group.channels.values()) if (channel.material) result.add(channel.value);
      return result;
    }

    return { update, curveTargets, accepts: event => acceptedEvents.has(event) };
  }

  const installedKeyBytes = 17;
  const installedLanes = [
    ["position", "x", -1], ["position", "y", 1], ["position", "z", 1],
    ["quaternion", "x", 1], ["quaternion", "y", -1], ["quaternion", "z", -1], ["quaternion", "w", 1],
    ["scale", "x", 1], ["scale", "y", 1], ["scale", "z", 1],
  ];

  function sampleInstalled(data, seconds) {
    const count = data.byteLength / installedKeyBytes;
    let left = 0, right = count;
    while (left + 1 < right) {
      const middle = (left + right) >> 1;
      if (data.getFloat32(middle * installedKeyBytes, true) <= seconds) left = middle;
      else right = middle;
    }
    const index = left * installedKeyBytes;
    const from = data.getFloat32(index + 4, true);
    if (right >= count || data.getUint8(index + 16) === 1) return from;
    const start = data.getFloat32(index, true), next = index + installedKeyBytes;
    if (seconds <= start) return from;
    const span = data.getFloat32(next, true) - start;
    const at = (seconds - start) / span, squared = at * at, cubed = squared * at;
    return (2 * cubed - 3 * squared + 1) * from +
      (cubed - 2 * squared + at) * span * data.getFloat32(index + 12, true) +
      (-2 * cubed + 3 * squared) * data.getFloat32(next + 4, true) +
      (cubed - squared) * span * data.getFloat32(next + 8, true);
  }

  async function applyInstalled(root, parser, active) {
    const motion = root.userData.mvInstalledStageMotion;
    if (!motion || !Number.isFinite(motion.duration) || motion.duration <= 0 || motion.duration > 900 ||
        !Array.isArray(motion.channels) || motion.channels.length > 5120) return null;
    const nodes = new Map(), targets = [];
    root.traverse((node) => {
      const index = node.userData.mvInstalledStageNode;
      if (Number.isInteger(index)) nodes.set(index, nodes.has(index) ? null : node);
    });
    let total = 0;
    for (const { node: index, lanes } of motion.channels) {
      const node = nodes.get(index);
      if (!node || !Array.isArray(lanes) || !lanes.length || lanes.length > installedLanes.length) return null;
      const runtime = [], seen = new Set();
      for (const [lane, viewIndex] of lanes) {
        const mapping = installedLanes[lane], view = parser.json.bufferViews?.[viewIndex];
        if (!Number.isInteger(lane) || !mapping || seen.has(lane) || !Number.isInteger(viewIndex) || !view ||
            !Number.isInteger(view.byteLength) || view.byteLength < installedKeyBytes || view.byteLength % installedKeyBytes) return null;
        seen.add(lane);
        total += view.byteLength / installedKeyBytes;
        if (total > 100000) return null;
        const bytes = await parser.getDependency("bufferView", viewIndex);
        if (!active()) return null;
        const [property, axis, sign] = mapping;
        runtime.push({ target: node[property], axis, sign, data: new DataView(bytes) });
      }
      const rotation = seen.has(3) || seen.has(4) || seen.has(5) || seen.has(6);
      targets.push({ node, runtime, restRotation: rotation ? node.quaternion.clone() : null });
    }
    let previous = NaN;
    return {
      update(seconds) {
        if (!Number.isFinite(seconds)) return;
        const time = Math.fround(clamp(seconds, 0, motion.duration));
        if (time === previous) return;
        previous = time;
        for (const { node, runtime, restRotation } of targets) {
          if (restRotation) node.quaternion.copy(restRotation);
          for (const { target, axis, sign, data } of runtime) target[axis] = sign * sampleInstalled(data, time);
          if (restRotation) node.quaternion.normalize();
          node.updateMatrix();
        }
      },
    };
  }

  // A local stage GLB's selected take uses the MV clock. Sampling the
  // action directly also allows rewinding from its last frame without looping.
  function gltfTake(T, root, clip) {
    if (!Number.isFinite(clip?.duration) || clip.duration <= 0 || clip.duration > 3600) return null;
    const mixer = new T.AnimationMixer(root), action = mixer.clipAction(clip).play();
    action.paused = true;
    return {
      update(time) {
        action.time = Number.isFinite(time) ? Math.max(0, Math.min(clip.duration, time)) : 0;
        mixer.update(0);
      },
      dispose() {
        mixer.stopAllAction();
        mixer.uncacheRoot(root);
      },
    };
  }

  function gltfCues(T, root) {
    let mixer = null;
    const actions = new Map();
    return {
      update(time, cues, end) {
        const active = new Map();
        for (const { event, clip } of cues) {
          const stop = event.start + event.duration;
          if (event.duration > 0 && time >= event.start && (time < stop || time === stop && stop === end)) {
            active.set(event, clip);
          }
        }
        if (active.size !== actions.size || [...active].some(([event, clip]) => actions.get(event)?.source !== clip)) {
          // r128 can remove a binding still shared by another action when uncaching one clip.
          mixer?.stopAllAction();
          mixer = active.size ? new T.AnimationMixer(root) : null;
          actions.clear();
          for (const [event, clip] of active) {
            // A take can be used in two overlapping clips with different local times.
            const instance = new T.AnimationClip(clip.name, clip.duration, clip.tracks, clip.blendMode);
            const action = mixer.clipAction(instance).play();
            action.paused = true;
            actions.set(event, { action, source: clip });
          }
        }
        for (const [event, entry] of actions) {
          const clip = entry.source;
          const local = (time - event.start) * number(event.values.timeScale, 1) + number(event.values.clipIn, 0);
          entry.action.time = event.values.repeat === true ? modulo(local, clip.duration) : clamp(local, 0, clip.duration);
        }
        mixer?.update(0);
      },
      dispose() {
        mixer?.stopAllAction();
        mixer = null;
        actions.clear();
      },
    };
  }

  function sifacUvOffset(T, material) {
    if (material.sifacUvOffset) return;
    material.sifacUvOffset = new T.Vector2();
    const previous = material.onBeforeCompile;
    const key = material.customProgramCacheKey();
    material.customProgramCacheKey = () => `${key}:sifac-stage-uv`;
    material.onBeforeCompile = function (shader, renderer) {
      previous.call(this, shader, renderer);
      shader.uniforms.sifacUvOffset = { value: this.sifacUvOffset };
      shader.vertexShader = "uniform vec2 sifacUvOffset;\n" + shader.vertexShader.replace("#include <uv_vertex>",
        "#include <uv_vertex>\n#ifdef USE_UV\n vUv += mod(sifacUvOffset + 64.0, 128.0) - 64.0;\n#endif");
    };
    material.needsUpdate = true;
  }

  function sifacMaterialTrack(T, mesh, channel, fps) {
    const { code, frames, values, frameExtras } = channel;
    const modes = frames?.map((_, index) => (frameExtras?.[index]?.[1] || 0) & 255);
    const color = code === 9;
    if (![4, 5, 6, 9].includes(code) || !frames?.length || frames.length !== values?.length ||
        !frames.every((frame, index) => Number.isFinite(frame) && frame >= 0 && (!index || frame > frames[index - 1])) ||
        !modes.every((mode, index) => mode === 0 || mode === 2 || index === frames.length - 1) ||
        !values.every(row => Array.isArray(row) && row.length === (color ? 3 : 1) && row.every(Number.isFinite))) return null;

    const material = mesh.material;
    let property;
    if (code === 4 || code === 5) {
      if (!material.map) return null;
      sifacUvOffset(T, material);
      property = code === 4 ? "sifacUvOffset[x]" : "sifacUvOffset[y]";
    } else if (code === 6) {
      // Three r128 reads a direct material scalar from the mesh when it snapshots a binding.
      material.sifacAlpha ||= { get byte() { return material.opacity; }, set byte(value) { material.opacity = value; } };
      property = "sifacAlpha[byte]";
      if (!material.transparent && values.some(row => (Math.trunc(row[0]) & 255) < 255)) {
        material.transparent = true;
        material.needsUpdate = true;
      }
    } else property = "color";

    const byteColor = code === 6 || color;
    const Track = color ? T.ColorKeyframeTrack : T.NumberKeyframeTrack;
    const track = new Track(`${mesh.uuid}.material.${property}`, frames.map(frame => frame / fps), values.flat());
    if (byteColor || modes.includes(2)) {
      track.createInterpolant = function (buffer) {
        const interpolant = new T.LinearInterpolant(this.times, this.values, this.getValueSize(), buffer);
        const linear = interpolant.interpolate_;
        interpolant.interpolate_ = function (right, t0, time, t1) {
          return modes[right - 1] === 2 ? this.copySampleValue_(right - 1) : linear.call(this, right, t0, time, t1);
        };
        if (byteColor) {
          const evaluate = interpolant.evaluate;
          interpolant.evaluate = function (time) {
            const sample = evaluate.call(this, time);
            for (let index = 0; index < this.valueSize; index++) sample[index] = (Math.trunc(sample[index]) & 255) / 255;
            return sample;
          };
        }
        return interpolant;
      };
    }
    return track;
  }

  function sifacMaterialClips(T, root, clips, takes) {
    if (!takes?.length) return clips;
    const meshes = new Map(), seen = new Set();
    root.traverse(mesh => {
      const material = mesh.material;
      if (!mesh.isMesh || !material?.name || !material.color || seen.has(material)) return;
      seen.add(material);
      if (!meshes.has(material.name)) meshes.set(material.name, []);
      meshes.get(material.name).push(mesh);
    });
    const byName = new Map(clips.map(clip => [clip.name, clip]));
    for (const take of takes) {
      if (!take.name || !(take.fps > 0) || !Number.isFinite(take.endFrame) || !(take.endFrame > 0)) continue;
      const clip = byName.get(take.name);
      const tracks = [...(clip?.tracks || [])];
      const count = tracks.length;
      for (const material of take.tracks || []) {
        for (const mesh of meshes.get(material.material) || []) {
          for (const channel of material.channels || []) {
            const track = sifacMaterialTrack(T, mesh, channel, take.fps);
            if (track) tracks.push(track);
          }
        }
      }
      if (tracks.length !== count) {
        byName.set(take.name, new T.AnimationClip(take.name, Math.max(clip?.duration || 0, take.endFrame / take.fps), tracks));
      }
    }
    return [...byName.values()];
  }

  const beamVertex = `
    attribute vec3 ray;
    attribute float offset;
    attribute float opacity;
    varying float beamAlpha;
    void main() {
      vec3 point = (modelViewMatrix * vec4(position, 1.0)).xyz;
      vec3 direction = normalize(mat3(modelViewMatrix) * ray);
      vec3 perpendicular = cross(direction, -point);
      if (dot(perpendicular, perpendicular) < 0.000001) {
        vec3 reference = abs(direction.y) > 0.9 ? vec3(1.0, 0.0, 0.0) : vec3(0.0, 1.0, 0.0);
        perpendicular = cross(direction, reference);
      }
      point += normalize(perpendicular) * offset;
      beamAlpha = opacity;
      gl_Position = projectionMatrix * vec4(point, 1.0);
    }`;
  const beamFragment = `
    uniform vec3 beamColor;
    varying float beamAlpha;
    void main() {
      gl_FragColor = vec4(beamColor, beamAlpha);
      #include <encodings_fragment>
    }`;

  function beamMesh(T, config) {
    const geometry = new T.BufferGeometry(), size = config.rayCount * 6;
    geometry.setAttribute("position", new T.BufferAttribute(new Float32Array(size * 3), 3).setUsage(T.DynamicDrawUsage));
    geometry.setAttribute("ray", new T.BufferAttribute(new Float32Array(size * 3), 3).setUsage(T.DynamicDrawUsage));
    const offsets = [], opacity = [];
    for (let index = 0; index < config.rayCount; index++) {
      const [near, far] = [config.nearWidth, config.farWidth];
      const [a, b] = [config.color[3] / 255, config.farAlpha / 255];
      offsets.push(-near, near, far, -near, far, -far);
      opacity.push(a, a, b, a, b, b);
    }
    geometry.setAttribute("offset", new T.Float32BufferAttribute(offsets, 1));
    geometry.setAttribute("opacity", new T.Float32BufferAttribute(opacity, 1));
    const material = new T.ShaderMaterial({ vertexShader: beamVertex, fragmentShader: beamFragment,
      uniforms: { beamColor: { value: new T.Color(...config.color.slice(0, 3).map(value => value / 255)).convertSRGBToLinear() } },
      transparent: true, blending: T.AdditiveBlending, depthWrite: false, side: T.DoubleSide });
    const mesh = new T.Mesh(geometry, material);
    mesh.frustumCulled = false;
    return mesh;
  }

  function sifacLasers(T, root, effects, records) {
    const basis = root.children.find(node => node.name === "Stage");
    if (!basis || !records?.length) return null;
    const fixtures = new Map(), configs = new Map(records.filter(row => row.beam).map(row => [row.index, row.beam]));
    const local = new T.Matrix4(), inverse = new T.Matrix4(), orientation = new T.Quaternion();
    const forward = new T.Vector3(), z = new T.Vector3(0, 0, 1), up = new T.Vector3(0, 1, 0);
    const origin = new T.Vector3(), endpoint = new T.Vector3(), direction = new T.Vector3();
    const radians = Math.PI / 180;

    function updateFixture({ anchor, config, mesh }, elapsed) {
      const tick = Math.max(0, Math.floor(elapsed * 60 + 1e-8));
      const interval = config.visibleInterval;
      if (interval && tick % (2 * interval) >= interval) return;
      anchor.updateWorldMatrix(true, false);
      inverse.copy(basis.matrixWorld).invert();
      local.multiplyMatrices(inverse, anchor.matrixWorld);
      forward.setFromMatrixColumn(local, 2);
      const length = config.length * forward.length();
      if (!(length > 0)) return;
      forward.normalize();
      if (forward.z >= .999989986) orientation.identity();
      else if (forward.z <= -1 + 1e-12) orientation.setFromAxisAngle(up, Math.PI);
      else orientation.setFromUnitVectors(z, forward);
      origin.setFromMatrixPosition(local);
      const tilt = config.tilt * radians, sinTilt = Math.sin(tilt), cosTilt = Math.cos(tilt);
      const positions = mesh.geometry.getAttribute("position"), rays = mesh.geometry.getAttribute("ray");
      for (let index = 0; index < config.rayCount; index++) {
        const angle = (135 + tick * config.rotation + index * config.spread / config.rayCount) * radians;
        direction.set(sinTilt * Math.cos(angle), sinTilt * Math.sin(angle), cosTilt).applyQuaternion(orientation);
        endpoint.copy(direction).multiplyScalar(length).add(origin).applyMatrix4(basis.matrixWorld);
        direction.transformDirection(basis.matrixWorld);
        for (let vertex = 0; vertex < 6; vertex++) {
          positions.setXYZ(index * 6 + vertex, endpoint.x, endpoint.y, endpoint.z);
          rays.setXYZ(index * 6 + vertex, direction.x, direction.y, direction.z);
        }
      }
      origin.applyMatrix4(basis.matrixWorld);
      for (let index = 0; index < config.rayCount; index++) {
        for (const vertex of [0, 1, 3]) positions.setXYZ(index * 6 + vertex, origin.x, origin.y, origin.z);
      }
      positions.needsUpdate = rays.needsUpdate = true;
      mesh.visible = true;
    }

    // A laser attachment is a joint name prefix: the loader (0x22c2e0) creates one emitter for every stage joint
    // whose name starts with it, and none when no joint does. Draw nodes (meshes) are not joints.
    function anchorsOf(attachment) {
      const anchors = [];
      if (typeof attachment === "string" && attachment) {
        basis.traverse(node => {
          if (node !== basis && !node.isMesh && node.name.startsWith(attachment)) anchors.push(node);
        });
      }
      return anchors;
    }

    return {
      update(time, project) {
        for (const group of fixtures.values()) for (const fixture of group) fixture.mesh.visible = false;
        for (const track of project.tracks || []) {
          if (track.sourceFormat !== "sifac-stage-program" || track.muted) continue;
          const event = track.events.find(row => Number.isInteger(row.values?.laserIndex) &&
            row.start <= time && time < row.start + row.duration);
          if (!event) continue;
          const key = `${event.values.laserIndex}:${event.stageSourceCue?.attachment}`;
          if (!fixtures.has(key)) {
            const config = configs.get(event.values.laserIndex);
            fixtures.set(key, config ? anchorsOf(event.stageSourceCue?.attachment).map(anchor => {
              const mesh = beamMesh(T, config);
              mesh.visible = false;
              effects.add(mesh);
              return { anchor, config, mesh };
            }) : []);
          }
          const elapsed = time - event.start + number(event.values.clipIn, 0);
          for (const fixture of fixtures.get(key)) updateFixture(fixture, elapsed);
        }
      },
      dispose() {
        for (const group of fixtures.values()) for (const fixture of group) {
          effects.remove(fixture.mesh);
          fixture.mesh.geometry.dispose();
          fixture.mesh.material.dispose();
        }
        fixtures.clear();
      },
    };
  }

  global.MVStudioStageMotion = { apply, applyInstalled, clipTime, evaluate, gltfCues, gltfTake, nativeActive, sampleTime,
    sifacLasers, sifacMaterialClips, validCurve, weightedEvent };
})(typeof window !== "undefined" ? window : globalThis);
