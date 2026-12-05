"use strict";

const assert = require("node:assert/strict");
const T = require("../webtools/web/static/vendor/three-r128/three.min.js");
require("../webtools/web/static/mv-studio-stage-motion.js");

function keys(...rows) {
  const buffer = new ArrayBuffer(rows.length * 17), view = new DataView(buffer);
  rows.forEach((row, index) => {
    for (let column = 0; column < 4; column++) view.setFloat32(index * 17 + column * 4, row[column], true);
    view.setUint8(index * 17 + 16, row[4]);
  });
  return buffer;
}

async function main() {
  const stage = new T.Group(), child = new T.Object3D();
  child.userData.mvInstalledStageNode = 3;
  child.matrixAutoUpdate = false;
  child.position.set(1, 4, 2);
  child.quaternion.set(0, 0, 0, 1);
  stage.add(child);
  stage.userData.mvInstalledStageMotion = { duration: 2, channels: [{ node: 3, lanes: [[0, 0], [2, 1], [4, 2]] }] };
  const groups = [keys([.25, 1, 0, 2, 0], [1.25, 3, 2, 0, 0]),
    keys([0, 2, 0, 0, 1], [1.25, 8, 0, 0, 0]), keys([0, 0, 0, 0, 1], [1.25, 1, 0, 0, 0])];
  const parser = {
    json: { bufferViews: groups.map(bytes => ({ byteLength: bytes.byteLength })) },
    getDependency: async (kind, index) => {
      assert.equal(kind, "bufferView");
      return groups[index];
    },
  };
  const motion = await globalThis.MVStudioStageMotion.applyInstalled(stage, parser, () => true);
  motion.update(0);
  assert.deepEqual(child.position.toArray(), [-1, 4, 2]);
  motion.update(.75);
  assert.deepEqual(child.position.toArray(), [-2, 4, 2]);
  motion.update(1.25);
  assert.deepEqual(child.position.toArray(), [-3, 4, 8]);
  assert.equal(child.matrix.elements[12], -3);
  const rotation = child.quaternion.clone();
  motion.update(2);
  assert(Math.abs(child.quaternion.dot(rotation)) > .999999);
  assert(child.quaternion.y < 0);
  motion.update(0);
  assert.deepEqual(child.position.toArray(), [-1, 4, 2]);
  assert.equal(child.quaternion.w, 1);
  assert.equal(await globalThis.MVStudioStageMotion.applyInstalled(stage, parser, () => false), null);
}

main().catch(error => { console.error(error); process.exitCode = 1; });
