(function (global) {
  "use strict";

  const radians = Math.PI / 180;
  const active = (event, time) => event.start <= time && time < event.start + event.duration;

  function sample(curve, time) {
    if (curve.mode === "constant") return curve.keys;
    let left = 0, right = curve.keys.length;
    while (left < right) {
      const middle = Math.floor((left + right) / 2);
      if (curve.keys[middle][0] > time) right = middle;
      else left = middle + 1;
    }
    const index = Math.max(0, left - 1), [start, value] = curve.keys[index];
    const delta = Math.max(0, time - start);
    if (curve.mode === "cubic") {
      return Math.abs(start) > 1e20 ? value[3] : ((value[0] * delta + value[1]) * delta + value[2]) * delta + value[3];
    }
    const next = curve.keys[index + 1];
    return next && next[0] > start ? value + (next[1] - value) * Math.min(1, delta / (next[0] - start)) : value;
  }

  // The prop renderer's own node in the member rig: LiveCoreMember.Initialize
  // merges the ske_ prop skeleton into the member (MergeHierarchy keeps each
  // moved node's authored local TRS), and the member's dance clips animate
  // the merged chp*/Attach_* nodes. Rigid props use the selected rig's exact path.
  function findNode(actor, path, exact) {
    if (!Array.isArray(actor.rig?.bones)) return null;
    const bones = actor.rig.bones.filter((bone) => bone?.path === path ||
      (!exact && typeof bone?.path === "string" && bone.path.endsWith("/" + path)));
    if (bones.length !== 1) return null;
    const { node: nativeId, gltfNode } = bones[0];
    if (!Number.isInteger(nativeId)) return actor.gltfNodes?.get(gltfNode) || null;
    let found = null, ambiguous = false;
    actor.root.traverse((node) => {
      if (node.userData.elichika_node !== nativeId) return;
      if (found) ambiguous = true;
      found = node;
    });
    return exact && ambiguous ? null : found;
  }

  function linkedSkins(root, skinBindings) {
    const skins = new Map();
    let invalid = false;
    root.traverse((mesh) => {
      if (!mesh.isSkinnedMesh) return;
      const skeleton = mesh.skeleton;
      if (mesh.bindMode !== "attached" || !skeleton?.bones.length) { invalid = true; return; }
      mesh.frustumCulled = false;
      if (skins.has(skeleton)) return;
      const paths = skeleton.bones.map((bone) => skinBindings[bone.userData.elichika_node]);
      if (paths.some((path) => typeof path !== "string" || !path)) { invalid = true; return; }
      skins.set(skeleton, { skeleton, paths, original: skeleton.bones });
    });
    return invalid || !skins.size ? null : [...skins.values()];
  }

  function deformation(root, limit) {
    const geometries = new Set(), updates = [];
    root.traverse((node) => {
      if (!node.isMesh) return;
      const geometry = node.geometry, positions = geometry.attributes.position;
      const uv = geometry.attributes._mv_fan_uv;
      if (!positions || !uv || positions.count !== uv.count || uv.itemSize !== 2) return;
      // Fan blades can move beyond the folded mesh's original bounds.
      node.frustumCulled = false;
      if (geometries.has(geometry)) return;
      geometries.add(geometry);
      const original = new Float32Array(positions.count * 3), limits = new Float32Array(positions.count);
      for (let index = 0; index < positions.count; index++) {
        original[index * 3] = positions.getX(index);
        original[index * 3 + 1] = positions.getY(index);
        original[index * 3 + 2] = positions.getZ(index);
        limits[index] = limit - Math.abs(uv.getX(index)) * 512;
      }
      updates.push({ positions, original, limits });
    });
    let previous;
    return updates.length ? (angle) => {
      angle = Math.fround(Math.max(angle, 0));
      if (angle === previous) return;
      previous = angle;
      for (const { positions, original, limits } of updates) {
        for (let index = 0; index < positions.count; index++) {
          const theta = Math.min(limits[index], angle) * radians;
          const sine = Math.sin(theta), cosine = Math.cos(theta), offset = index * 3;
          const x = original[offset], z = original[offset + 2];
          // The exported geometry mirrors Unity's X coordinate.
          positions.setXYZ(index, cosine * x - sine * z, original[offset + 1], sine * x + cosine * z);
        }
        positions.needsUpdate = true;
      }
    } : null;
  }

  function create(root, spec) {
    if (typeof spec?.bone !== "string" || !spec.bone) return null;
    const rigid = spec.kind === "rigid";
    if (rigid && (typeof spec.performer !== "string" || !spec.performer)) return null;
    const skins = rigid && spec.skinBindings ? linkedSkins(root, spec.skinBindings) : [];
    if (!skins) return null;
    let deform = null;
    if (!rigid) {
      if (spec.kind !== "fan" || !Number.isFinite(spec.limit) || !Number.isFinite(spec.defaultAngle) ||
          !Array.isArray(spec.activation) || !spec.curves) return null;
      deform = deformation(root, spec.limit);
      if (!deform) return null;
    }
    let owner = null, motion = null, activation = [];
    root.visible = false;
    function detach(actor = owner) {
      if (!owner || actor !== owner) return;
      for (const { skeleton, original } of skins) skeleton.bones = original;
      if (root.parent) root.parent.remove(root);
      owner = null;
      root.visible = false;
    }
    return {
      bind(actor) {
        if (owner === actor) return;
        detach();
        const node = actor && findNode(actor, spec.bone, rigid);
        if (!node) return;
        const joints = skins.map(({ paths }) => paths.map((path) => findNode(actor, path, true)));
        if (joints.some((bones) => bones.some((bone) => !bone))) return;
        // The attached skin's inverse mesh matrix cancels the hand parenting
        // during skinning. Reuse the authored inverse binds against the actor's
        // actual animated bones, so the hand and prop grip each apply once.
        skins.forEach(({ skeleton }, index) => { skeleton.bones = joints[index]; });
        owner = actor;
        node.add(root);
      },
      detach,
      setTracks(tracks) {
        if (rigid) return;
        motion = tracks.find((track) => track.id === spec.track && !track.muted) || null;
        activation = tracks.filter((track) => spec.activation.includes(track.id) && !track.muted);
      },
      evaluate(time) {
        root.visible = !!owner && (rigid || (activation.length
          ? activation.some((track) => track.events.some((event) => active(event, time))) : !!spec.defaultVisible));
        if (rigid || !root.visible) return;
        const event = motion?.events.find((candidate) => active(candidate, time) && spec.curves[candidate.sourceEvent || candidate.id]);
        if (!event) {
          deform(spec.defaultAngle);
          return;
        }
        const curve = spec.curves[event.sourceEvent || event.id], timing = event.values || {};
        if (curve.mode !== "constant" && (!Array.isArray(curve.keys) || !curve.keys.length)) {
          deform(spec.defaultAngle);
          return;
        }
        const sourceTime = curve.first + (timing.clipIn || 0) + (time - event.start) * (timing.timeScale ?? 1);
        const angle = sample(curve, Math.max(curve.first, Math.min(curve.last, sourceTime)));
        deform(Number.isFinite(angle) ? angle : spec.defaultAngle);
      }
    };
  }

  global.MVStudioProps = { create };
})(window);
