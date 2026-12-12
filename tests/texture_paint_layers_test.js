/* Independent public-API fixtures for layered pixels and floating selections.
 * Expected bytes below are deliberately tiny fixed examples, not a copy of the
 * production compositor. Canvas/clipboard permissions are not test shortcuts.
 */
"use strict";
const assert = require("node:assert/strict");
const { create } = require("../webtools/web/static/texture-paint-engine.js");
const cases = [];
function test(name, run) { run(); cases.push(name); }
function image(width, height, pixels) {
  const values = pixels.length === 4 ? Array.from({ length: width * height }, () => pixels).flat() : pixels.flat();
  assert.equal(values.length, width * height * 4);
  return { width, height, data: new Uint8ClampedArray(values) };
}
function bytes(value) { return Array.from(value.data); }
function pixel(value, x, y) { const offset = (y * value.width + x) * 4; return Array.from(value.data.subarray(offset, offset + 4)); }
function engine(value) { const instance = create(); instance.setImage(value); return instance; }
function active(instance) { return instance.getState().activeLayerId; }
function layers(instance) { return instance.getLayers().map(row => ({ id: row.id, name: row.name, visible: row.visible, opacity: row.opacity })); }
function region(instance, selected) { instance.setMask(new Uint8Array(selected)); }
function add(instance, name, pixels) { instance.addLayer({ name, ...(pixels ? { image: pixels } : {}) }); return active(instance); }

test("resizing layers and replacing with a differently sized PNG keep undo coherent", () => {
  const original = { width: 2, height: 2, data: new Uint8ClampedArray([23, 46, 19, 0, 70, 50, 80, 255, 11, 33, 99, 255, 4, 5, 6, 255]) };
  const editor = engine(original), top = add(editor, "Detail", image(2, 2, [71, 15, 123, 128]));
  editor.setLayerVisible(top, false);
  region(editor, [255, 0, 0, 0]);
  const before = layers(editor);
  editor.resize(4, 2);
  assert.deepEqual(layers(editor), before);
  assert.equal(editor.getMask(), null);
  assert.deepEqual(pixel(editor.getImage(), 1, 0), [23, 46, 19, 0]);
  assert.deepEqual(pixel(editor.getImage(), 2, 0), [70, 50, 80, 255]);
  editor.setDisplayOverride(original);
  assert.equal(editor.getDisplayImage().width, 2);
  assert.equal(editor.getImage().width, 4);
  editor.undo();
  assert.deepEqual(bytes(editor.getImage()), bytes(original));
  assert.deepEqual([...editor.getMask()], [255, 0, 0, 0]);
  editor.redo();
  editor.replaceImageData(image(1, 1, [9, 2, 5, 0]));
  assert.deepEqual(bytes(editor.getImage()), [9, 2, 5, 0]);
  editor.undo();
  assert.equal(editor.getImage().width, 4);
  assert.deepEqual(layers(editor), before);
});

test("transparent upper layers preserve every original hidden and partial-alpha byte", () => {
  const original = image(3, 1, [[9, 8, 7, 0], [30, 160, 70, 128], [240, 90, 33, 255]]);
  const editor = engine(original), originalLayer = active(editor);
  const blank = add(editor, "Blank");
  assert.notEqual(blank, originalLayer);
  assert.deepEqual(bytes(editor.getImage()), bytes(original));
  assert.deepEqual(bytes(editor.getActiveImage()), new Array(12).fill(0));
  editor.setLayerOpacity(blank, .37);
  assert.deepEqual(bytes(editor.getImage()), bytes(original));
  editor.setLayerVisible(blank, false);
  assert.deepEqual(bytes(editor.getImage()), bytes(original));
  const clone = editor.getImage(); clone.data.fill(0);
  assert.deepEqual(bytes(editor.getImage()), bytes(original), "Public pixel copies must not mutate the document");
});

test("layer opacity and source-over use straight-alpha pixels with predictable native bytes", () => {
  const editor = engine(image(2, 1, [[20, 40, 60, 255], [20, 40, 60, 128]]));
  const top = add(editor, "Color", image(2, 1, [[220, 140, 80, 255], [220, 140, 80, 128]]));
  assert.deepEqual(pixel(editor.getImage(), 1, 0), [154, 107, 73, 192]);
  editor.setLayerOpacity(top, .5);
  assert.deepEqual(pixel(editor.getImage(), 0, 0), [120, 90, 70, 255]);
  assert.deepEqual(pixel(editor.getActiveImage(), 0, 0), [220, 140, 80, 255], "Opacity must not destructively rewrite layer pixels");
  editor.setLayerVisible(top, false);
  assert.deepEqual(bytes(editor.getImage()), [20, 40, 60, 255, 20, 40, 60, 128]);
});

test("painting, filling and erasing stay inside the selection on the active layer", () => {
  const original = image(4, 1, [10, 20, 30, 255]), editor = engine(original);
  add(editor, "Paint"); region(editor, [0, 255, 0, 0]);
  editor.paintStroke([{ x: 1.5, y: .5 }], { size: 1, softness: 0, opacity: 1, color: [200, 100, 50, 255] });
  assert.deepEqual(bytes(editor.getImage()), [10, 20, 30, 255, 200, 100, 50, 255, 10, 20, 30, 255, 10, 20, 30, 255]);
  assert.deepEqual(pixel(editor.getActiveImage(), 0, 0), [0, 0, 0, 0]);
  editor.setBrush({ color: [4, 180, 210, 255], opacity: 1, tolerance: 255 });
  editor.fillAt(0, 0);
  assert.deepEqual(pixel(editor.getImage(), 0, 0), [10, 20, 30, 255]);
  editor.fillAt(1, 0);
  assert.deepEqual(pixel(editor.getImage(), 1, 0), [4, 180, 210, 255]);
  editor.paintStroke([{ x: 1.5, y: .5 }], { size: 1, opacity: 1, softness: 0, erase: true });
  assert.deepEqual(bytes(editor.getImage()), bytes(original));
  editor.undo(); assert.deepEqual(pixel(editor.getImage(), 1, 0), [4, 180, 210, 255]);
  assert.deepEqual(pixel(editor.getActiveImage(), 2, 0), [0, 0, 0, 0]);
});

test("pixel undo targets its original layer after another layer becomes active", () => {
  const original = image(2, 1, [25, 35, 45, 255]), editor = engine(original), base = active(editor);
  const paint = add(editor, "Paint");
  editor.paintStroke([{ x: .5, y: .5 }], { size: 1, softness: 0, color: [201, 31, 99, 255] });
  editor.selectLayer(base); editor.undo();
  assert.deepEqual(bytes(editor.getImage()), bytes(original));
  editor.selectLayer(paint); assert.deepEqual(pixel(editor.getActiveImage(), 0, 0), [0, 0, 0, 0]);
  editor.redo(); assert.deepEqual(pixel(editor.getActiveImage(), 0, 0), [201, 31, 99, 255]);
  editor.selectLayer(base); assert.deepEqual(bytes(editor.getActiveImage()), bytes(original));
});

test("reorder, remove, duplicate and merge remain reversible without sharing layer buffers", () => {
  const editor = engine(image(2, 1, [[9, 8, 7, 0], [40, 80, 120, 128]]));
  const base = active(editor), upper = add(editor, "Upper", image(2, 1, [[6, 5, 4, 0], [200, 100, 50, 190]]));
  editor.setLayerOpacity(upper, .65);
  const before = editor.getImage(), structure = layers(editor);
  editor.mergeLayerDown(upper);
  assert.equal(editor.getLayers().length, 1); assert.deepEqual(bytes(editor.getImage()), bytes(before));
  editor.undo(); assert.deepEqual(layers(editor), structure); assert.deepEqual(bytes(editor.getImage()), bytes(before));
  editor.moveLayer(upper, 0); assert.deepEqual(editor.getLayers().map(row => row.id), [upper, base]);
  editor.undo(); assert.deepEqual(editor.getLayers().map(row => row.id), [base, upper]);
  editor.removeLayer(upper); assert.equal(editor.getLayers().length, 1);
  editor.undo(); assert.deepEqual(layers(editor), structure);
  editor.duplicateLayer(upper); const duplicate = active(editor);
  assert.notEqual(duplicate, upper);
  editor.paintStroke([{ x: 1.5, y: .5 }], { size: 1, softness: 0, color: [12, 233, 80, 255] });
  editor.selectLayer(upper); assert.deepEqual(pixel(editor.getActiveImage(), 1, 0), [200, 100, 50, 190]);
});

test("active-layer preview composites with other layers and never edits committed pixels", () => {
  const editor = engine(image(1, 1, [20, 40, 60, 255]));
  add(editor, "Upper", image(1, 1, [220, 140, 80, 255]));
  editor.setLayerOpacity(active(editor), .5);
  const committed = editor.getImage(), activeBefore = editor.getActiveImage();
  editor.setPreviewImage(image(1, 1, [100, 200, 240, 255]));
  assert.deepEqual(bytes(editor.getImage()), bytes(committed));
  assert.deepEqual(bytes(editor.getActiveImage()), bytes(activeBefore));
  assert.deepEqual(bytes(editor.getDisplayImage()), [60, 120, 150, 255]);
  editor.setPreviewImage(null); assert.deepEqual(bytes(editor.getDisplayImage()), bytes(committed));
  editor.setDisplayOverride(image(1, 1, [3, 2, 1, 128]));
  assert.deepEqual(bytes(editor.getDisplayImage()), [3, 2, 1, 128]);
  assert.deepEqual(bytes(editor.getImage()), bytes(committed));
  editor.setDisplayOverride(null);
});

test("flattened recipe replacement replaces the whole stack and undo restores all layers", () => {
  const editor = engine(image(2, 1, [20, 40, 60, 255]));
  add(editor, "Upper", image(2, 1, [220, 140, 80, 128]));
  editor.setLayerOpacity(active(editor), .5);
  const before = editor.getImage(), structure = layers(editor), replacement = image(2, 1, [[9, 8, 7, 0], [60, 70, 80, 123]]);
  editor.replaceImageData(replacement, { label: "Restore flattened recipe" });
  assert.equal(editor.getLayers().length, 1); assert.deepEqual(bytes(editor.getImage()), bytes(replacement));
  editor.undo(); assert.deepEqual(layers(editor), structure); assert.deepEqual(bytes(editor.getImage()), bytes(before));
  editor.redo(); assert.equal(editor.getLayers().length, 1); assert.deepEqual(bytes(editor.getImage()), bytes(replacement));
});

test("color application updates only the active layer and leaves the stack intact", () => {
  const editor = engine(image(1, 1, [20, 40, 60, 255])), base = active(editor);
  const upper = add(editor, "Upper", image(1, 1, [220, 140, 80, 255]));
  editor.setLayerOpacity(upper, .5);
  const before = editor.getImage(), structure = layers(editor);
  editor.applyImageData(image(1, 1, [100, 200, 240, 255]), { label: "OKLCH active layer" });
  assert.deepEqual(layers(editor), structure);
  assert.deepEqual(bytes(editor.getActiveImage()), [100, 200, 240, 255]);
  assert.deepEqual(bytes(editor.getImage()), [60, 120, 150, 255]);
  editor.selectLayer(base); assert.deepEqual(bytes(editor.getActiveImage()), [20, 40, 60, 255]);
  editor.undo(); assert.deepEqual(bytes(editor.getImage()), bytes(before));
});

test("project import is one undoable stack replacement and public snapshots own their pixels", () => {
  const source = engine(image(2, 1, [[9, 8, 7, 0], [60, 70, 80, 123]]));
  const upper = add(source, "Skin accent", image(2, 1, [180, 120, 90, 128]));
  source.setLayerOpacity(upper, .35); source.renameLayer(upper, "피부 · Skin");
  const snapshot = source.getProject(), target = engine(image(2, 1, [13, 24, 35, 255]));
  const before = target.getImage(), structure = layers(target);
  target.restoreProject(snapshot);
  assert.deepEqual(layers(target), layers(source)); assert.equal(active(target), active(source));
  assert.deepEqual(bytes(target.getImage()), bytes(source.getImage()));
  snapshot.layers[0].image.data.fill(0);
  assert.deepEqual(pixel(source.getProject().layers[0].image, 0, 0), [9, 8, 7, 0]);
  assert.deepEqual(pixel(target.getProject().layers[0].image, 0, 0), [9, 8, 7, 0]);
  target.undo(); assert.deepEqual(layers(target), structure); assert.deepEqual(bytes(target.getImage()), bytes(before));
  target.redo(); assert.deepEqual(bytes(target.getImage()), bytes(source.getImage()));
});

test("invalid project layers fail atomically instead of partly replacing the active stack", () => {
  const editor = engine(image(2, 1, [31, 42, 53, 164])); add(editor, "Upper");
  const before = editor.getImage(), structure = layers(editor), undo = editor.getState().undoCount;
  for (const mutate of [project => { project.activeLayer = "missing-layer"; },
    project => { project.layers[1].id = project.layers[0].id; },
    project => { project.layers[0].opacity = NaN; },
    project => { project.layers[0].image = image(1, 1, [1, 2, 3, 4]); }]) {
    const invalid = editor.getProject(); mutate(invalid);
    assert.throws(() => editor.restoreProject(invalid));
    assert.deepEqual(layers(editor), structure); assert.deepEqual(bytes(editor.getImage()), bytes(before));
    assert.equal(editor.getState().undoCount, undo);
  }
});

test("cut copies original partial alpha, clears only selected pixels and is reversible", () => {
  const original = image(2, 1, [[100, 20, 30, 128], [20, 100, 30, 255]]), editor = engine(original);
  region(editor, [255, 0]); editor.cutSelection();
  assert.deepEqual(bytes(editor.getImage()), [100, 20, 30, 0, 20, 100, 30, 255]);
  editor.undo(); assert.deepEqual(bytes(editor.getImage()), bytes(original));
  editor.redo(); assert.deepEqual(bytes(editor.getImage()), [100, 20, 30, 0, 20, 100, 30, 255]);
});

test("floating cut-move cancels exactly, zero-distance commit is a no-op and a move is one undo", () => {
  const original = image(2, 1, [[100, 20, 30, 128], [20, 100, 30, 255]]), editor = engine(original);
  region(editor, [255, 0]); const history = editor.getState().undoCount;
  editor.startMoveSelection(); editor.moveFloating(1, 0);
  assert.deepEqual(bytes(editor.getImage()), bytes(original), "Uncommitted movement must not enter model exports");
  assert.deepEqual(bytes(editor.getDisplayImage()), [100, 20, 30, 0, 60, 60, 30, 255]);
  editor.cancelFloating(); assert.deepEqual(bytes(editor.getImage()), bytes(original));
  assert.equal(editor.getState().undoCount, history);
  editor.startMoveSelection(); editor.commitFloating();
  assert.deepEqual(bytes(editor.getImage()), bytes(original)); assert.equal(editor.getState().undoCount, history);
  editor.startMoveSelection(); editor.moveFloating(1, 0); editor.commitFloating();
  assert.deepEqual(bytes(editor.getImage()), [100, 20, 30, 0, 60, 60, 30, 255]);
  assert.equal(editor.getState().undoCount, history + 1);
  editor.undo(); assert.deepEqual(bytes(editor.getImage()), bytes(original));
  editor.redo(); assert.deepEqual(bytes(editor.getImage()), [100, 20, 30, 0, 60, 60, 30, 255]);
});

test("portable internal clipboard pastes with destination clipping and one undo", () => {
  const source = engine(image(3, 1, [[9, 8, 7, 0], [200, 30, 40, 128], [20, 220, 80, 255]]));
  region(source, [0, 255, 255]); const beforeCopy = source.getState().undoCount;
  source.copySelection(); assert.equal(source.getState().undoCount, beforeCopy);
  const targetOriginal = image(3, 2, [33, 44, 55, 0]), target = engine(targetOriginal);
  target.importClipboard(source.exportClipboard()); target.pasteClipboard(); target.moveFloating(-1, 1);
  assert.deepEqual(bytes(target.getImage()), bytes(targetOriginal));
  assert.deepEqual(pixel(target.getDisplayImage(), 0, 1), [20, 220, 80, 255]);
  target.commitFloating();
  assert.deepEqual(pixel(target.getImage(), 0, 1), [20, 220, 80, 255]);
  assert.deepEqual(pixel(target.getImage(), 1, 1), [33, 44, 55, 0]);
  target.undo(); assert.deepEqual(bytes(target.getImage()), bytes(targetOriginal));
  target.redo(); assert.deepEqual(pixel(target.getImage(), 0, 1), [20, 220, 80, 255]);
});

test("moving a selection moves its mask and undo restores both mask and source pixels", () => {
  const original = image(3, 1, [[100, 20, 30, 128], [20, 100, 30, 255], [7, 8, 9, 0]]), editor = engine(original);
  region(editor, [255, 0, 0]); editor.startMoveSelection(); editor.moveFloating(2, 0); editor.commitFloating();
  assert.deepEqual(Array.from(editor.getMask()), [0, 0, 255]);
  assert.deepEqual(pixel(editor.getImage(), 2, 0), [100, 20, 30, 128]);
  editor.undo(); assert.deepEqual(Array.from(editor.getMask()), [255, 0, 0]);
  assert.deepEqual(bytes(editor.getImage()), bytes(original));
  editor.redo(); assert.deepEqual(Array.from(editor.getMask()), [0, 0, 255]);
  assert.deepEqual(pixel(editor.getImage(), 2, 0), [100, 20, 30, 128]);
});

test("duplicating a hidden translucent layer preserves metadata and separate pixel ownership", () => {
  const editor = engine(image(2, 1, [30, 40, 50, 255]));
  const source = add(editor, "Accent", image(2, 1, [190, 120, 70, 144]));
  editor.setLayerOpacity(source, .35); editor.setLayerVisible(source, false); editor.duplicateLayer(source);
  const duplicate = active(editor), row = editor.getLayers().find(layer => layer.id === duplicate);
  assert.notEqual(duplicate, source); assert.equal(row.visible, false); assert.equal(row.opacity, .35);
  editor.setLayerVisible(duplicate, true); editor.setLayerOpacity(duplicate, 1);
  editor.paintStroke([{ x: .5, y: .5 }], { size: 1, softness: 0, color: [10, 220, 230, 255] });
  editor.selectLayer(source); assert.deepEqual(pixel(editor.getActiveImage(), 0, 0), [190, 120, 70, 144]);
});

test("hidden and zero-opacity active layers reject destructive edits", () => {
  const editor = engine(image(2, 1, [30, 40, 50, 255]));
  const upper = add(editor, "Hidden", image(2, 1, [190, 120, 70, 144]));
  editor.setLayerVisible(upper, false); const before = editor.getActiveImage(), history = editor.getState().undoCount;
  assert.throws(() => editor.paintStroke([{ x: .5, y: .5 }]));
  assert.throws(() => editor.fillAt(0, 0));
  assert.throws(() => editor.applyImageData(image(2, 1, [1, 2, 3, 4])));
  assert.deepEqual(bytes(editor.getActiveImage()), bytes(before)); assert.equal(editor.getState().undoCount, history);
  editor.setLayerVisible(upper, true); editor.setLayerOpacity(upper, 0);
  assert.throws(() => editor.paintStroke([{ x: .5, y: .5 }], { erase: true }));
  assert.deepEqual(bytes(editor.getActiveImage()), bytes(before));
});

test("structural undo retains the proper image owners across add, paint and remove", () => {
  const original = image(2, 1, [11, 22, 33, 255]), editor = engine(original), base = active(editor);
  const upper = add(editor, "Paint");
  editor.paintStroke([{ x: .5, y: .5 }], { size: 1, softness: 0, color: [200, 100, 50, 255] });
  editor.removeLayer(base); assert.deepEqual(editor.getLayers().map(layer => layer.id), [upper]);
  editor.undo(); assert.deepEqual(editor.getLayers().map(layer => layer.id), [base, upper]);
  editor.undo(); assert.deepEqual(bytes(editor.getImage()), bytes(original));
  editor.undo(); assert.deepEqual(editor.getLayers().map(layer => layer.id), [base]);
  assert.deepEqual(bytes(editor.getImage()), bytes(original));
  editor.redo(); assert.deepEqual(editor.getLayers().map(layer => layer.id), [base, upper]);
  editor.redo(); assert.deepEqual(pixel(editor.getImage(), 0, 0), [200, 100, 50, 255]);
  editor.redo(); assert.deepEqual(editor.getLayers().map(layer => layer.id), [upper]);
  assert.deepEqual(pixel(editor.getImage(), 0, 0), [200, 100, 50, 255]);
});

test("layer count and aggregate image budgets reject additions before changing the stack", () => {
  const tiny = engine(image(1, 1, [11, 22, 33, 255]));
  for (let layer = 1; layer < 8; layer++) add(tiny, "Layer " + layer);
  const structure = layers(tiny), history = tiny.getState().undoCount;
  assert.throws(() => add(tiny, "Excess"));
  assert.deepEqual(layers(tiny), structure); assert.equal(tiny.getState().undoCount, history);
  // Exactly two 4096² layers fill the 32-megapixel/128 MiB image budget.
  const large = engine({ width: 4096, height: 4096, data: new Uint8ClampedArray(4096 * 4096 * 4) });
  add(large, "Second"); const before = layers(large), largeHistory = large.getState().undoCount;
  assert.equal(large.getState().layerBytes, 128 * 1024 * 1024);
  assert.throws(() => add(large, "Too much image memory"));
  assert.deepEqual(layers(large), before); assert.equal(large.getState().undoCount, largeHistory);
  large.destroy(); tiny.destroy();
});

test("every undo step carries the host's value back on undo and redo, also after the oldest are dropped", () => {
  const calls = [], editor = create({ maxHistoryEntries: 4,
    onHistoryRecord: label => { calls.push(["record", label]); return { label }; },
    onHistoryTravel: (value, redo) => calls.push([redo ? "redo" : "undo", value.label]) });
  editor.setImage(image(2, 1, [11, 22, 33, 255]));
  assert.deepEqual(calls, [], "opening an image is no step");
  editor.applyImageData(image(2, 1, [11, 22, 33, 255]), { label: "Skin tone" });
  assert.deepEqual(calls, [], "an edit that changes nothing is no step");
  editor.applyImageData(image(2, 1, [40, 22, 33, 255]), { label: "Skin tone" });
  editor.paintStroke([{ x: .5, y: .5 }], { size: 1, softness: 0, color: [200, 100, 50, 255] });
  const layer = add(editor, "Paint");
  editor.recordState("Bake blush", () => calls.push(["custom"]));
  editor.replaceImageData(image(2, 1, [1, 2, 3, 255]), { label: "Import PNG", custom: () => calls.push(["custom"]) });
  assert.deepEqual(calls, [["record", "Skin tone"], ["record", "Brush"], ["record", "Add layer"], ["record", "Bake blush"], ["record", "Import PNG"]]);
  // Four steps are kept: the skin tone is dropped and never comes back.
  calls.length = 0;
  while (editor.undo());
  assert.deepEqual(calls, [["undo", "Import PNG"], ["custom"], ["undo", "Bake blush"], ["custom"], ["undo", "Add layer"], ["undo", "Brush"]],
    "each step's value comes back before its own change");
  calls.length = 0;
  while (editor.redo());
  assert.deepEqual(calls, [["redo", "Brush"], ["redo", "Add layer"], ["redo", "Bake blush"], ["custom"], ["redo", "Import PNG"], ["custom"]]);
  // A step refused before it changes anything is never recorded.
  calls.length = 0; editor.undo(); editor.undo();
  assert.equal(editor.getLayers().length, 2); assert.equal(active(editor), layer);
  calls.length = 0;
  for (let count = editor.getLayers().length; count < 8; count++) add(editor, "Layer " + count);
  const recorded = calls.length; assert.throws(() => add(editor, "Excess")); assert.equal(calls.length, recorded);
  editor.destroy();
});

test("each new undo step says what it changed: pixels, the selection only, layers (flattened or not) or host state", () => {
  const steps = [], flat = [11, 22, 33, 255];
  const editor = create({ onHistoryRecord: (label, change) => {
    steps.push({ label, pixels: change.pixels, selection: change.selection, layers: change.layers, state: change.state, flattened: change.flattenedChanged() });
    return change;
  } });
  editor.setImage(image(2, 1, flat));
  const last = () => steps[steps.length - 1];
  const expect = (label, wanted) => assert.deepEqual(last(), Object.assign({ label, pixels: false, selection: false, layers: false, state: false, flattened: false }, wanted), label);
  // A selection changes no pixels, whatever its label.
  editor.setMask(new Uint8Array([255, 0])); expect("Selection", { selection: true });
  editor.setMask(null); expect("Selection", { selection: true });
  editor.applyImageData(image(2, 1, [40, 22, 33, 255]), { label: "Skin tone" }); expect("Skin tone", { pixels: true, flattened: true });
  editor.paintStroke([{ x: .5, y: .5 }], { size: 1, softness: 0, color: [200, 100, 50, 255] }); expect("Brush", { pixels: true, flattened: true });
  // Layer steps that leave the flattened image as it was, and ones that change it.
  const empty = add(editor, "Empty"); expect("Add layer", { layers: true });
  editor.setLayerOpacity(empty, .5); expect("Layer opacity", { layers: true });
  editor.setLayerVisible(empty, false); expect("Layer visibility", { layers: true });
  editor.setLayerVisible(empty, true); expect("Layer visibility", { layers: true });
  editor.renameLayer(empty, "Renamed"); expect("Rename layer", { layers: true });
  editor.duplicateLayer(empty); expect("Duplicate layer", { layers: true });
  editor.mergeLayerDown(active(editor)); expect("Merge layer down", { layers: true });
  editor.moveLayer(active(editor), 0); expect("Reorder layer", { layers: true });
  editor.moveLayer(active(editor), 1); editor.removeLayer(active(editor)); expect("Remove layer", { layers: true });
  const painted = add(editor, "Painted", image(2, 1, [[250, 0, 0, 255], [0, 0, 0, 0]])); expect("Add layer", { layers: true, flattened: true });
  editor.setLayerOpacity(painted, .5); expect("Layer opacity", { layers: true, flattened: true });
  editor.setLayerVisible(painted, false); expect("Layer visibility", { layers: true, flattened: true });
  editor.setLayerVisible(painted, true); editor.removeLayer(painted); expect("Remove layer", { layers: true, flattened: true });
  // Two painted layers swapped: the same images at the same opacities, in another order.
  const lower = add(editor, "Lower", image(2, 1, [[0, 200, 0, 255], [0, 0, 0, 0]])), upper = add(editor, "Upper", image(2, 1, [[0, 0, 200, 255], [0, 0, 0, 0]]));
  editor.moveLayer(upper, editor.getLayers().findIndex(row => row.id === lower)); expect("Reorder layer", { layers: true, flattened: true });
  editor.removeLayer(upper); editor.removeLayer(lower);
  editor.recordState("Bake blush", () => {}); expect("Bake blush", { state: true });
  editor.replaceImageData(image(2, 1, flat), { label: "Restore original texture" }); expect("Restore original texture", { layers: true, flattened: true });
  // The comparison belongs to the step's own call: later it would compare other layers.
  let kept = null; const late = create({ onHistoryRecord: (label, change) => { kept = change; } });
  late.setImage(image(1, 1, flat)); add(late, "Late");
  assert.throws(() => kept.flattenedChanged(), /during onHistoryRecord only/);
  editor.destroy(); late.destroy();
});

test("a layer step's flattened comparison agrees with getImage before and after it over random layer stacks", () => {
  // 300 px rows make the texture two bands of rows; differences in the last
  // rows, the last pixel only and in transparent pixels' colour are all generated.
  for (const [width, height] of [[300, 70], [5, 3]]) {
    let seed = width * 7919 + height;
    const random = () => { seed = (seed + 0x6D2B79F5) | 0; let value = Math.imul(seed ^ seed >>> 15, 1 | seed); value = value + Math.imul(value ^ value >>> 7, 61 | value) ^ value; return ((value ^ value >>> 14) >>> 0) / 4294967296; };
    const pick = count => Math.floor(random() * count), size = width * height * 4;
    const content = kind => {
      const data = new Uint8ClampedArray(size);
      if (kind === 1) for (let i = 0; i < size; i += 4) data.set([pick(256), pick(256), pick(256), 0], i);
      if (kind === 2) for (let i = 0; i < size; i++) data[i] = pick(256);
      if (kind === 3) data.set([pick(256), pick(256), pick(256), 1 + pick(255)], size - 4);
      if (kind === 4) data.set([pick(256), pick(256), pick(256), 255], ((height - 1 - pick(Math.min(height, 12))) * width + pick(width)) * 4);
      if (kind === 5) for (let i = 0; i < size; i += 4) data.set([pick(256), pick(256), pick(256), 255], i);
      return { width, height, data };
    };
    let result = null;
    const editor = create({ maxHistoryEntries: 2, onHistoryRecord: (label, change) => { if (change.layers) result = change.flattenedChanged(); } });
    editor.setImage(content(5));
    const counts = { changed: 0, same: 0 }, flattened = () => Buffer.from(new Uint8ClampedArray(editor.getImage().data).buffer);
    for (let step = 0; step < 500; step++) {
      const rows = editor.getLayers(), index = pick(rows.length), row = rows[index], before = flattened();
      result = null;
      switch (pick(8)) {
        case 0: if (rows.length < 8) editor.addLayer({ name: "Random", image: content(pick(6)) }); break;
        case 1: if (rows.length < 8) editor.duplicateLayer(row.id); break;
        case 2: if (rows.length > 1) editor.removeLayer(row.id); break;
        case 3: editor.moveLayer(row.id, pick(rows.length)); break;
        case 4: editor.setLayerVisible(row.id, !row.visible); break;
        case 5: editor.setLayerOpacity(row.id, [0, 1, .5, Math.round(random() * 100) / 100][pick(4)]); break;
        case 6: if (index > 0) editor.mergeLayerDown(row.id); break;
        default: editor.renameLayer(row.id, "Name " + step);
      }
      if (result === null) continue;
      const truth = !before.equals(flattened());
      assert.equal(result, truth, `${width}x${height} step ${step}`);
      counts[truth ? "changed" : "same"]++;
    }
    assert.ok(counts.changed > 40 && counts.same > 40, JSON.stringify(counts));
    editor.destroy();
  }
});

test("the comparison never copies the whole texture, and copies nothing when only empty layers differ", () => {
  const width = 256, height = 512, full = width * height * 4, Original = Uint8ClampedArray, steps = [];
  const counting = new Proxy(Original, { construct(target, args) { steps[steps.length - 1].sizes.push(typeof args[0] === "number" ? args[0] : args[0].length); return new target(...args); } });
  const editor = create({ onHistoryRecord: (label, change) => {
    if (!change.layers) return;
    steps.push({ label, sizes: [] }); globalThis.Uint8ClampedArray = counting;
    try { steps[steps.length - 1].changed = change.flattenedChanged(); } finally { globalThis.Uint8ClampedArray = Original; }
  } });
  const base = new Original(full), paint = new Original(full);
  for (let i = 0; i < full; i += 4) { base.set([i & 255, 40, 90, 255], i); paint.set([200, 10, 10, i % 8 ? 0 : 128], i); }
  editor.setImage({ width, height, data: base });
  const painted = add(editor, "Painted", { width, height, data: paint }), empty = add(editor, "Empty");
  editor.setLayerOpacity(empty, .3); editor.moveLayer(empty, 1); editor.setLayerVisible(empty, false); editor.removeLayer(empty);
  editor.setLayerOpacity(painted, .5); editor.setLayerVisible(painted, false);
  assert.deepEqual(steps.map(step => [step.label, step.changed]), [["Add layer", true], ["Add layer", false], ["Layer opacity", false], ["Reorder layer", false], ["Layer visibility", false], ["Remove layer", false], ["Layer opacity", true], ["Layer visibility", true]]);
  // An empty layer adds nothing to the blend, so those steps compare no pixels at all.
  for (const step of steps.slice(1, 6)) assert.deepEqual(step.sizes, [], step.label);
  // The others blend a band of rows at a time into small buffers.
  for (const step of [steps[0], steps[6], steps[7]]) { assert.ok(step.sizes.length > 0, step.label); assert.ok(step.sizes.every(bytes => bytes < full / 4), `${step.label} ${step.sizes}`); }
  editor.destroy();
});

process.stdout.write(JSON.stringify({ status: "PASS", cases: cases.length, names: cases }) + "\n");
