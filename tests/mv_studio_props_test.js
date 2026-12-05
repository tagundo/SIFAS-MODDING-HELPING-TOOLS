"use strict";

const assert = require("node:assert/strict");
const T = require("../webtools/web/static/vendor/three-r128/three.min.js");
global.window = global;
require("../webtools/web/static/mv-studio-props.js");

const root = new T.Group(), geometry = new T.BufferGeometry();
const positions = new T.Float32BufferAttribute([1, 0, 0, 1, 0, 0], 3);
geometry.setAttribute("position", positions);
geometry.setAttribute("_mv_fan_uv", new T.Float32BufferAttribute([0, 0, .25, 0], 2));
root.add(new T.Mesh(geometry));
const path = "Reference/Move/RightHand";
const actor = { root: new T.Group(), rig: { bones: [{ path: "Model/" + path, node: 42 }] } };
const hand = new T.Bone();
hand.userData.elichika_node = 42;
actor.root.add(hand);

const prop = MVStudioProps.create(root, {
  kind: "fan", bone: path, track: "motion", activation: ["active"], limit: 135,
  defaultVisible: true, defaultAngle: 0,
  curves: { cue: { mode: "cubic", first: 0, last: 1,
    keys: [[0, [0, 0, 90, 0]], [1, [0, 0, 0, 90]]] } }
});
assert.ok(prop);
prop.setTracks([
  { id: "motion", events: [{ id: "cue", start: 0, duration: 2, values: {} }] },
  { id: "active", events: [{ start: 0, duration: 2 }] }
]);
prop.bind(actor);
assert.equal(root.parent, hand);
prop.evaluate(0);
assert.equal(root.visible, true);
assert.deepEqual([...positions.array], [1, 0, 0, 1, 0, 0]);
prop.evaluate(1);
assert.ok(Math.abs(positions.getX(0)) < 1e-7);
assert.ok(Math.abs(positions.getZ(0) - 1) < 1e-7);
assert.ok(Math.abs(positions.getZ(1) - Math.sin(7 * Math.PI / 180)) < 1e-7);
prop.evaluate(2);
assert.equal(root.visible, false);
prop.detach(actor);
assert.equal(root.parent, null);
prop.bind({ root: actor.root, rig: { bones: [
  { path, node: 42 }, { path: "Model/" + path, node: 77 }
] } });
prop.evaluate(0);
assert.equal(root.parent, null);
assert.equal(root.visible, false);

// LiveCoreMember.Initialize merges the ske_ prop skeleton into the member:
// the renderer follows its own merged node (chp*/Attach_*/Decor), which the
// member's dance clip animates, never the bare hand bone.
const hand2 = "Reference/Move/RightHand";
const decorPath = hand2 + "/chp0001/Attach_01/Attach_02/Attach_03/Decor";
const merged = { root: new T.Group(), rig: { bones: [
  { path: hand2, node: 5 }, { path: hand2 + "/chp0001", node: 6, propSkeleton: true },
  { path: hand2 + "/chp0001/Attach_01", node: 7, propSkeleton: true },
  { path: decorPath, node: 8, propSkeleton: true }
] } };
const handNode = new T.Bone(), attach = new T.Object3D(), decor = new T.Object3D();
handNode.userData.elichika_node = 5; attach.userData.elichika_node = 7; decor.userData.elichika_node = 8;
merged.root.add(handNode); handNode.add(attach); attach.add(decor);
handNode.position.set(0, 1, 0);
const fanRoot = new T.Group(), fanGeometry = new T.BufferGeometry();
fanGeometry.setAttribute("position", new T.Float32BufferAttribute([0, 0, 0], 3));
fanGeometry.setAttribute("_mv_fan_uv", new T.Float32BufferAttribute([0, 0], 2));
fanRoot.add(new T.Mesh(fanGeometry));
const fan = MVStudioProps.create(fanRoot, {
  kind: "fan", bone: decorPath, track: "motion", activation: ["active"], limit: 135,
  defaultVisible: true, defaultAngle: 0, curves: {}
});
fan.setTracks([{ id: "active", events: [{ start: 0, duration: 2 }] }]);
fan.bind(merged);
assert.equal(fanRoot.parent, decor);
// The dance clip moves Attach_01 (here 7 cm out of the fist): the fan follows.
attach.position.set(.0718, .0338, .0082);
attach.quaternion.setFromEuler(new T.Euler(.5, -1.2, 1.1));
merged.root.updateMatrixWorld(true);
const world = new T.Vector3().setFromMatrixPosition(fanRoot.matrixWorld);
assert.ok(world.distanceTo(new T.Vector3(.0718, 1.0338, .0082)) < 1e-6);
assert.ok(new T.Quaternion().setFromRotationMatrix(fanRoot.matrixWorld).angleTo(attach.quaternion) < 1e-6);
// An actor whose rig has no merged node shows no prop rather than one at the hand.
fan.detach(merged);
fan.bind({ root: merged.root, rig: { bones: [{ path: hand2, node: 5 }] } });
fan.evaluate(0);
assert.equal(fanRoot.parent, null);
assert.equal(fanRoot.visible, false);

// An authored rigid prop preserves its local grip while the performer animates.
const gripPath = "Rig/Arm/Hand";
const grip = new T.Bone(), rehearsal = new T.Group(), marker = new T.Group();
grip.name = "RehearsalHand";
rehearsal.add(grip);
marker.position.set(0, .25, 0);
marker.updateMatrix();
marker.matrixAutoUpdate = false;
const performer = { root: rehearsal, rig: { bones: [
  { path: gripPath, gltfNode: 2 }, { path: "Other/" + gripPath, gltfNode: 3 }
] }, gltfNodes: new Map([[2, grip]]) };
assert.equal(MVStudioProps.create(marker, { kind: "rigid", bone: gripPath }), null);
const rigid = MVStudioProps.create(marker, { kind: "rigid", performer: "rehearsal", bone: gripPath });
assert.ok(rigid);
rigid.bind(performer);
assert.equal(marker.parent, grip, "exact authored path selects the GLB joint even with a shared suffix");
rigid.setTracks([]);
const mixer = new T.AnimationMixer(rehearsal);
const turn = new T.Quaternion().setFromAxisAngle(new T.Vector3(0, 0, 1), Math.PI / 2);
mixer.clipAction(new T.AnimationClip("Rehearsal arm", 2, [
  new T.VectorKeyframeTrack("RehearsalHand.position", [0, 2], [0, 1, 0, 2, 2, 0]),
  new T.QuaternionKeyframeTrack("RehearsalHand.quaternion", [0, 2], [0, 0, 0, 1, ...turn.toArray()])
])).play();
for (const time of [0, 1.5, .5, 1.75]) {
  mixer.setTime(time);
  rigid.evaluate(time);
  rehearsal.updateMatrixWorld(true);
  const world = marker.getWorldPosition(new T.Vector3());
  const expected = new T.Vector3(0, .25, 0).applyQuaternion(grip.quaternion).add(grip.position);
  assert.ok(world.distanceTo(expected) < 1e-6, "authored prop follows hand pose across forward and backward seeks");
  assert.equal(marker.visible, true);
}
rigid.bind({ ...performer, rig: { bones: [{ path: "Other/" + gripPath, gltfNode: 2 }] } });
rigid.evaluate(1);
assert.equal(marker.parent, null, "rigid attachments never select a suffix-only path after outfit replacement");
assert.equal(marker.visible, false);

const skinRoot = new T.Group(), originalRibbon = new T.Bone(), animatedRibbon = new T.Bone();
const ribbonPath = gripPath + "/Prop/Grip/Ribbon";
originalRibbon.userData.elichika_node = 10;
originalRibbon.position.x = 1;
animatedRibbon.userData.elichika_node = 11;
animatedRibbon.position.x = 1;
animatedRibbon.name = "AnimatedRibbon";
skinRoot.add(originalRibbon);
grip.add(animatedRibbon);
performer.rig.bones.push({ path: ribbonPath, node: 11 });
const ribbon = new T.BufferGeometry();
ribbon.setAttribute("position", new T.Float32BufferAttribute([2, 0, 0], 3));
ribbon.setAttribute("skinIndex", new T.Uint16BufferAttribute([0, 0, 0, 0], 4));
ribbon.setAttribute("skinWeight", new T.Float32BufferAttribute([1, 0, 0, 0], 4));
const mesh = new T.SkinnedMesh(ribbon);
const inverseBind = new T.Matrix4().makeTranslation(-1, 0, 0);
mesh.bind(new T.Skeleton([originalRibbon], [inverseBind]), new T.Matrix4());
skinRoot.add(mesh);
assert.equal(MVStudioProps.create(skinRoot, { kind: "rigid", bone: gripPath, performer: "rehearsal", skinBindings: {} }), null);
const skinned = MVStudioProps.create(skinRoot, { kind: "rigid", bone: gripPath, performer: "rehearsal",
  skinBindings: { 10: ribbonPath } });
skinned.bind(performer);
assert.equal(mesh.skeleton.bones[0], animatedRibbon);
assert.equal(mesh.skeleton.boneInverses[0], inverseBind);
assert.equal(mesh.frustumCulled, false);
const ribbonMixer = new T.AnimationMixer(rehearsal);
ribbonMixer.clipAction(new T.AnimationClip("Authored ribbon", 2, [
  new T.QuaternionKeyframeTrack("AnimatedRibbon.quaternion", [0, 2], [0, 0, 0, 1, ...turn.toArray()])
])).play();
for (const time of [0, 1.5, .5, 1.75]) {
  mixer.setTime(time);
  ribbonMixer.setTime(time);
  skinned.evaluate(time);
  rehearsal.updateMatrixWorld(true);
  const world = mesh.localToWorld(mesh.boneTransform(0, new T.Vector3(2, 0, 0)));
  const expected = new T.Vector3(1, 0, 0).applyQuaternion(animatedRibbon.quaternion)
    .add(animatedRibbon.position).applyQuaternion(grip.quaternion).add(grip.position);
  assert.ok(world.distanceTo(expected) < 1e-6, "authored grip and ribbon motion enter the skin once each");
}
skinned.bind({ ...performer, rig: { bones: [{ path: gripPath, gltfNode: 2 }] } });
skinned.evaluate(1);
assert.equal(skinRoot.visible, false);
assert.equal(mesh.skeleton.bones[0], originalRibbon, "changing performers releases the previous skeleton");
console.log("MV props: native fan, rigid hand attachment, and authored skin binding through forward and backward seeks.");
