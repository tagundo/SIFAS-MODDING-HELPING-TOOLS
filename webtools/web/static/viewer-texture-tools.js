/* Source-bound texture colouring and painting. Canvas is only a display: exact
 * RGBA comes from TexturePNG and persistent PNGs use its lossless encoder.
 * getEdits() returns the body recipe's textures ARRAY. Loading/colour previews
 * and PNG encoding are explicit pending work; the host must block export then.
 */
(function (global) {
  "use strict";
  function key(identity) {
    return identity && Number.isInteger(identity.source) && Number.isInteger(identity.file) && typeof identity.id === "string"
      ? identity.source + ":" + identity.file + ":" + identity.id : "";
  }
  function same(left, right) { return !!key(left) && key(left) === key(right); }
  function clamp(value, low, high) { return Math.max(low, Math.min(high, value)); }
  function viewportRect() {
    if (global.ModelViewer && global.ModelViewer.getViewportRect) return global.ModelViewer.getViewportRect();
    var view = global.visualViewport;
    return view ? { left: view.offsetLeft, top: view.offsetTop, width: view.width, height: view.height }
      : { left: 0, top: 0, width: global.innerWidth, height: global.innerHeight };
  }
  function copyImage(value) { return { width: value.width, height: value.height, data: new Uint8ClampedArray(value.data) }; }
  var SIZE_ERROR = "Choose power-of-two texture dimensions up to 4096 pixels per side.";
  function powerOfTwoSize(value) { return Number.isInteger(value) && value >= 1 && value <= 4096 && (value & (value - 1)) === 0; }
  function checkModelSize(width, height, original) {
    if (original && width === original.width && height === original.height) return;
    if (!powerOfTwoSize(width) || !powerOfTwoSize(height)) throw new Error(SIZE_ERROR);
  }
  function equalPixels(left, right) {
    if (!left || !right || left.width !== right.width || left.height !== right.height || left.data.length !== right.data.length) return false;
    for (var index = 0; index < left.data.length; index++) if (left.data[index] !== right.data[index]) return false;
    return true;
  }
  function hex(rgba) { return "#" + [0, 1, 2].map(function (i) { return clamp(Math.round(rgba[i]), 0, 255).toString(16).padStart(2, "0"); }).join(""); }
  function wrapped(value, wrap) {
    if (wrap === 1000 || wrap === "repeat") return value - Math.floor(value);
    if (wrap === 1002 || wrap === "mirror") { var tile = Math.floor(value), unit = value - tile; return Math.abs(tile % 2) ? 1 - unit : unit; }
    return clamp(value, 0, 1);
  }
  // Matrix3 elements follow THREE's column-major layout. GLB UVs are already
  // V-flipped; only Texture.flipY is applied, exactly as Texture.transformUv.
  function rawUv(texture, uv) {
    if (texture.matrixAutoUpdate && texture.updateMatrix) texture.updateMatrix();
    var m = texture.matrix && texture.matrix.elements;
    return m ? [m[0] * uv[0] + m[3] * uv[1] + m[6], m[1] * uv[0] + m[4] * uv[1] + m[7]] : uv.slice();
  }
  function sampledUv(texture, uv) {
    var value = rawUv(texture, uv), u = wrapped(value[0], texture.wrapS), v = wrapped(value[1], texture.wrapT);
    return [u, texture.flipY ? 1 - v : v];
  }
  function tiles(low, high, wrap) {
    if (wrap !== 1000 && wrap !== 1002 && wrap !== "repeat" && wrap !== "mirror") return [0];
    var start = Math.floor(low), end = Math.floor(high), result = [];
    if (end - start > 32) throw new Error("This UV triangle repeats too many times to select safely.");
    for (var i = start; i <= end; i++) result.push(i);
    return result;
  }
  function tilePoint(value, tile, wrap) {
    if (wrap === 1000 || wrap === "repeat") return value - tile;
    if (wrap === 1002 || wrap === "mirror") return Math.abs(tile % 2) ? 1 - (value - tile) : value - tile;
    return clamp(value, 0, 1);
  }
  function triangleCopies(texture, vertices) {
    var raw = vertices.map(function (uv) { return rawUv(texture, uv); }), xs = raw.map(function (v) { return v[0]; }), ys = raw.map(function (v) { return v[1]; }), copies = [];
    var tx = tiles(Math.min.apply(null, xs), Math.max.apply(null, xs), texture.wrapS), ty = tiles(Math.min.apply(null, ys), Math.max.apply(null, ys), texture.wrapT);
    if (tx.length * ty.length > 64) throw new Error("This UV triangle repeats too many times to select safely.");
    tx.forEach(function (x) { ty.forEach(function (y) { copies.push(raw.map(function (uv) {
      var v = tilePoint(uv[1], y, texture.wrapT); return [tilePoint(uv[0], x, texture.wrapS), texture.flipY ? 1 - v : v];
    })); }); });
    return copies;
  }
  function rasterTriangle(mask, width, height, vertices) {
    var p = vertices.map(function (v) { return [v[0] * width, v[1] * height]; }), a = p[0], b = p[1], c = p[2];
    var area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    if (!Number.isFinite(area)) return;
    if (Math.abs(area) < 1e-10) {
      // Clamped UVs can sample a single border texel or line.
      for (var edge = 0; edge < 3; edge++) {
        var from = p[edge], to = p[(edge + 1) % 3], steps = Math.min(width + height, Math.ceil(Math.max(Math.abs(from[0] - to[0]), Math.abs(from[1] - to[1]))));
        for (var n = 0; n <= steps; n++) { var t = steps ? n / steps : 0, x = clamp(Math.floor(from[0] + (to[0] - from[0]) * t), 0, width - 1), y = clamp(Math.floor(from[1] + (to[1] - from[1]) * t), 0, height - 1); mask[y * width + x] = 255; }
      }
      return;
    }
    var minY = Math.max(0, Math.floor(Math.min(a[1], b[1], c[1]))), maxY = Math.min(height - 1, Math.ceil(Math.max(a[1], b[1], c[1])) - 1);
    // Include every texel whose area overlaps the triangle. Testing only its
    // centre leaves a thin unselected border and loses subpixel UV details.
    // A triangle clipped to one pixel-high strip is convex: its X projection
    // is one span. Fill that span without adding a padding ring or examining
    // every pixel separately. Cells that only touch an edge stay unselected.
    for (var y = minY; y <= maxY; y++) {
      var low = Infinity, high = -Infinity, bottom = y + 1;
      for (var edge = 0; edge < 3; edge++) {
        var from = p[edge], to = p[(edge + 1) % 3];
        if (from[1] >= y && from[1] <= bottom) { low = Math.min(low, from[0]); high = Math.max(high, from[0]); }
        if (from[1] < y && to[1] > y || to[1] < y && from[1] > y) {
          var atTop = from[0] + (y - from[1]) * (to[0] - from[0]) / (to[1] - from[1]);
          low = Math.min(low, atTop); high = Math.max(high, atTop);
        }
        if (from[1] < bottom && to[1] > bottom || to[1] < bottom && from[1] > bottom) {
          var atBottom = from[0] + (bottom - from[1]) * (to[0] - from[0]) / (to[1] - from[1]);
          low = Math.min(low, atBottom); high = Math.max(high, atBottom);
        }
      }
      if (!Number.isFinite(low) || !Number.isFinite(high)) continue;
      var tolerance = 1e-10 + Number.EPSILON * 16 * Math.max(width, height, Math.abs(low), Math.abs(high));
      var left = Math.max(0, Math.floor(low + tolerance)), right = Math.min(width, Math.ceil(high - tolerance));
      if (right > left) mask.fill(255, y * width + left, y * width + right);
    }
  }
  // Grow a selection mask by one texel in all eight directions, clamped at the
  // texture border. UV island selection uses it so the island's outer ring is
  // selected too: the area-overlap raster alone can leave edge texels that
  // still show on the model unselected. It changes the selection only, never
  // the texture pixels.
  function growMask(mask, width, height) {
    var across = new Uint8Array(mask.length), grown = new Uint8Array(mask.length), x, y, i;
    for (y = 0; y < height; y++) for (x = 0, i = y * width; x < width; x++, i++) across[i] = mask[i] || x > 0 && mask[i - 1] || x + 1 < width && mask[i + 1] ? 255 : 0;
    for (y = 0; y < height; y++) for (x = 0, i = y * width; x < width; x++, i++) grown[i] = across[i] || y > 0 && across[i - width] || y + 1 < height && across[i + width] ? 255 : 0;
    return grown;
  }
  function rasterFaces(width, height, triangles, uvs, faces, texture) {
    var mask = new Uint8Array(width * height);
    faces.forEach(function (face) {
      var indices = triangles[face]; if (!indices) return;
      var points = indices.map(function (index) { return uvs[index]; });
      if (points.some(function (p) { return !p || !Number.isFinite(p[0]) || !Number.isFinite(p[1]); })) return;
      triangleCopies(texture, points).forEach(function (copy) { rasterTriangle(mask, width, height, copy); });
    });
    return mask;
  }
  // Brush masks use texture-pixel coordinates, independent of model distance.
  // The source mask remains immutable for intersect strokes and cancellation.
  function stampMaskCircle(mask, source, width, height, x, y, radius, mode) {
    radius = Math.max(.5, radius); var left = clamp(Math.floor(x - radius), 0, width - 1), right = clamp(Math.ceil(x + radius), 0, width - 1);
    var top = clamp(Math.floor(y - radius), 0, height - 1), bottom = clamp(Math.ceil(y + radius), 0, height - 1), changed = false, covered = false;
    for (var py = top; py <= bottom; py++) for (var px = left; px <= right; px++) {
      if ((px + .5 - x) * (px + .5 - x) + (py + .5 - y) * (py + .5 - y) > radius * radius) continue;
      covered = true; var index = py * width + px, value = mode === "subtract" ? 0 : mode === "intersect" ? source ? source[index] : 255 : 255;
      if (mask[index] !== value) { mask[index] = value; changed = true; }
    }
    // A one-pixel brush on a UV grid corner must still select its sampled texel.
    if (!covered) { var nearest = clamp(Math.floor(y), 0, height - 1) * width + clamp(Math.floor(x), 0, width - 1), next = mode === "subtract" ? 0 : mode === "intersect" ? source ? source[nearest] : 255 : 255; if (mask[nearest] !== next) { mask[nearest] = next; changed = true; } }
    return changed ? { left: left, top: top, right: right, bottom: bottom } : null;
  }
  function brushMask(source, size, mode) {
    if (mode === "add" || mode === "subtract") { var mask = source ? new Uint8Array(source) : new Uint8Array(size); if (!source && mode === "subtract") mask.fill(255); return mask; }
    return new Uint8Array(size);
  }
  // The texture operations the automatic Mod name lists, in its order. The
  // baked blush is a recipe operation (entry.blush); the others are what a
  // texture's pixels went through, kept per undo step (entry.applied).
  var NAME_OPERATIONS = ["costume", "skin", "blush", "paint"], PIXEL_OPERATIONS = ["costume", "skin", "paint"];
  function pixelOperations(values) { return PIXEL_OPERATIONS.filter(function (kind) { return values.indexOf(kind) >= 0; }); }
  // What one undo step does to them, decided by what the step changed (the
  // engine's onHistoryRecord change), never by its label alone: a step that
  // replaces every layer starts again; a step that changed no pixels (any
  // selection, the selection brush included, the bake) or a layer step whose
  // flattened image is unchanged (an empty layer added, hidden, moved, merged
  // or deleted) keeps what was there; a colour step adds its own and every other
  // step is painting. "Restore texture" (a recipe) brings its own (entry.nextApplied).
  // A step only ever adds its own operation, so once that one is listed the
  // step keeps the list as it is without comparing the layers' images.
  var STEP_OPERATION = { "OKLCH color": "costume", "Skin tone": "skin" };
  var REPLACING_STEPS = { "Restore original texture": [], "Import PNG": ["paint"], "Open texture project": ["paint"] };
  function stepOperations(before, label, change) {
    if (Object.prototype.hasOwnProperty.call(REPLACING_STEPS, label)) return REPLACING_STEPS[label].slice();
    var kind = STEP_OPERATION[label] || "paint";
    if (!change || change.state || before.indexOf(kind) >= 0 || (change.layers ? !change.flattenedChanged() : !change.pixels)) return before.slice();
    return pixelOperations(before.concat([kind]));
  }
  // A saved texture row's pixel operations, in the name's order (recipe rows
  // carry them as "operations" since they were added; the server ignores them
  // for the export). A row without them has one kind; "blush" alone changes no pixels.
  function validOperations(value) { return Array.isArray(value) && value.length > 0 && value.length <= PIXEL_OPERATIONS.length && value.every(function (kind, index) { return typeof kind === "string" && PIXEL_OPERATIONS.indexOf(kind) >= 0 && (!index || PIXEL_OPERATIONS.indexOf(value[index - 1]) < PIXEL_OPERATIONS.indexOf(kind)); }); }
  function rowOperations(kind) { return PIXEL_OPERATIONS.indexOf(kind) >= 0 ? [kind] : []; }
  function recipeOperations(row) { return row.kind !== "blush" && validOperations(row.operations) ? row.operations.slice() : rowOperations(row.kind); }
  function nameOperations(pixels, blush) { return NAME_OPERATIONS.filter(function (kind) { return kind === "blush" ? !!blush : pixels.indexOf(kind) >= 0; }); }
  // An in-memory key for a layer project's exact content (the server keeps
  // every layer PNG byte), so one saved in this session opens with its operations.
  function projectKey(project) {
    var first = 2166136261, second = 5381, length = 0;
    function add(text) { text = String(text) + "\u0000"; length += text.length; for (var i = 0; i < text.length; i++) { var code = text.charCodeAt(i); first = Math.imul(first ^ code, 16777619) >>> 0; second = (Math.imul(second, 33) + code) >>> 0; } }
    add(JSON.stringify([project.width, project.height, project.activeLayer]));
    project.layers.forEach(function (layer) { add(JSON.stringify([layer.id, layer.name, layer.visible, layer.opacity])); add(layer.png); });
    return first.toString(16) + ":" + second.toString(16) + ":" + length;
  }
  var WORDS = {
    "Layers": ["레이어", "レイヤー"], "Layer": ["레이어", "レイヤー"], "Layer name": ["레이어 이름", "レイヤー名"], "Layer opacity": ["레이어 불투명도", "レイヤーの不透明度"],
    "Add layer": ["레이어 추가", "レイヤーを追加"], "Duplicate layer": ["레이어 복제", "レイヤーを複製"], "Delete layer": ["레이어 삭제", "レイヤーを削除"], "Layer up": ["위로", "上へ"], "Layer down": ["아래로", "下へ"], "Merge down": ["아래 레이어와 합치기", "下のレイヤーと結合"],
    "Show layer": ["레이어 표시", "レイヤーを表示"], "Copy": ["복사", "コピー"], "Cut": ["잘라내기", "切り取り"], "Paste": ["붙여넣기", "貼り付け"], "Move selected pixels": ["선택 영역 이동", "選択範囲を移動"], "Draw rectangle": ["사각형 그리기", "四角形を描く"],
    "Apply moved pixels": ["이동 적용", "移動を適用"], "Cancel move": ["이동 취소", "移動を取り消す"], "Apply or cancel moved pixels first.": ["이동 중인 영역을 먼저 적용하거나 취소하세요.", "移動中の範囲を先に適用または取り消してください。"],
    "Rectangle selection clips fill and paint. Move drags selected pixels.": ["사각형으로 선택한 안쪽만 채우거나 그릴 수 있습니다. 이동 도구로 선택한 픽셀을 끌어 옮기세요.", "矩形選択の内側だけ塗りつぶしたり描画できます。移動ツールで選択したピクセルをドラッグします。"],
    "Ctrl/Cmd+C copy · X cut · V paste · Enter apply · Esc cancel": ["Ctrl/Cmd+C 복사 · X 잘라내기 · V 붙여넣기 · Enter 적용 · Esc 취소", "Ctrl/Cmd+C コピー・X 切り取り・V 貼り付け・Enter 適用・Esc 取り消し"],
    "PNG and game saves flatten visible layers. Save a layer project to keep layers editable.": ["PNG와 게임 저장은 보이는 레이어를 합칩니다. 레이어를 계속 편집하려면 레이어 프로젝트로 저장하세요.", "PNGやゲームへの保存では表示中のレイヤーを結合します。再編集するにはレイヤープロジェクトで保存してください。"],
    "Open layer project": ["레이어 프로젝트 열기", "レイヤープロジェクトを開く"], "Save layer project": ["레이어 프로젝트 저장", "レイヤープロジェクトを保存"], "Opening layer project…": ["레이어 프로젝트를 여는 중…", "レイヤープロジェクトを読み込み中…"], "Saving layer project…": ["레이어 프로젝트를 저장하는 중…", "レイヤープロジェクトを保存中…"], "Layer project saved on this device.": ["이 기기에 레이어 프로젝트를 저장했습니다.", "この端末にレイヤープロジェクトを保存しました。"], "Download layer project": ["레이어 프로젝트 다운로드", "レイヤープロジェクトをダウンロード"],
    "Opening a project replaces this texture's layers and can be undone.": ["프로젝트를 열면 이 텍스쳐의 레이어를 교체합니다. 되돌리기로 복구할 수 있습니다.", "プロジェクトを開くとこのテクスチャのレイヤーを置き換えます。「元に戻す」で復元できます。"],
    "Layer memory is full. Save layer projects before opening another model.": ["레이어 메모리가 가득 찼습니다. 레이어 프로젝트를 저장한 뒤 다른 모델을 열어 주세요.", "レイヤーのメモリがいっぱいです。レイヤープロジェクトを保存してから別のモデルを開いてください。"],
    "Invalid layer project.": ["올바른 레이어 프로젝트가 아닙니다.", "正しいレイヤープロジェクトではありません。"], "Apply or cancel the color preview first.": ["색상 미리보기를 먼저 적용하거나 취소하세요.", "色のプレビューを先に適用または取り消してください。"],
    "This saved copy is read-only. Reopen the original to edit.": ["저장한 사본은 읽기 전용입니다. 편집하려면 원본을 다시 여세요.", "保存したコピーは読み取り専用です。編集するには元のモデルを開き直してください。"], "Texture and color tools": ["텍스쳐·컬러 편집", "テクスチャ・色編集"], "Costume color": ["의상 컬러", "衣装カラー"], "Skin tone": ["스킨톤", "肌色"], "Paint": ["그림판", "ペイント"],
    "Texture": ["텍스쳐", "テクスチャ"], "Choose a texture": ["텍스쳐 선택", "テクスチャを選択"], "Open a model to edit textures.": ["텍스쳐를 편집할 모델을 열어 주세요.", "テクスチャを編集するモデルを開いてください。"],
    "Loading textures…": ["텍스쳐 목록을 불러오는 중…", "テクスチャ一覧を読み込み中…"], "Loading texture…": ["텍스쳐를 불러오는 중…", "テクスチャを読み込み中…"],
    "3D selection brush": ["3D 선택 브러시", "3D選択ブラシ"], "Model selection": ["모델에서 선택", "モデルで選択"], "Orbit": ["회전·이동", "回転・移動"], "Face": ["면 선택", "面を選択"], "Connected faces": ["연결된 면", "つながった面"],
    "Skin sample": ["피부 표본", "肌のサンプル"], "Exclude sample": ["제외 표본", "除外サンプル"], "Selection tool": ["영역 선택", "範囲選択"],
    "Selection brush": ["선택 브러시", "選択ブラシ"], "Rectangle selection": ["사각형 선택", "矩形選択"], "Lasso selection": ["올가미 선택", "投げ縄選択"], "Magic wand": ["마술봉", "自動選択"],
    "Replace": ["새로 선택", "置換"], "Add": ["추가", "追加"], "Subtract": ["제외", "除外"], "Intersect": ["교집합", "共通範囲"],
    "Select all": ["모두 선택", "すべて選択"], "Select none": ["선택 없음", "選択なし"], "Clear selection": ["선택 제한 해제", "選択制限を解除"], "Invert selection": ["선택 반전", "選択反転"],
    "Undo": ["되돌리기", "元に戻す"], "Redo": ["다시 실행", "やり直す"], "Fit": ["화면에 맞춤", "全体を表示"], "Zoom": ["확대", "ズーム"], "Show UV": ["UV 표시", "UV表示"], "Show selection": ["선택 영역 표시", "選択範囲を表示"],
    "Selection kept; tint hidden.": ["선택 유지 · 색상 확인 중", "選択保持・色を確認中"],
    "Color adjustments hide selection tint without clearing the selection.": ["색을 조절하면 선택 영역을 유지한 채 표시 색만 숨깁니다.", "色の調整時は選択範囲を保持したまま表示色だけを隠します。"],
    "Complete the number before applying color.": ["숫자 입력을 마친 뒤 색상을 적용하세요.", "数値の入力を完了してから色を適用してください。"],
    "Adjust existing colors (OKLCH)": ["기존 색상 조절 (OKLCH)", "元の色を調整 (OKLCH)"], "Target color, keep shading": ["목표색 · 명암 보존", "指定色・陰影を保持"], "Mode": ["방식", "方式"], "Target color": ["목표색", "指定色"],
    "Preview adjustment": ["조정 미리보기", "調整をプレビュー"], "Reset adjustments": ["조정값 초기화", "調整値をリセット"],
    "Fine adjustments": ["미세 조정", "微調整"], "Sampling options": ["표본 설정", "サンプル設定"],
    "Collect skin pixels of a similar color on the model or texture.": ["모델이나 텍스처에서 찍은 피부색과 비슷한 픽셀을 선택합니다.", "モデルやテクスチャで指定した肌色に近いピクセルを選択します。"],
    "Exclude similar colors from the skin selection.": ["찍은 색과 비슷한 픽셀을 피부 선택 영역에서 뺍니다.", "指定した色に近いピクセルを肌の選択範囲から除きます。"],
    "Select a UV island joined in the texture.": ["텍스처에서 이어진 UV 섬 하나를 선택합니다.", "テクスチャ上でつながったUVアイランドを選択します。"],
    "Select a single UV face.": ["UV 면 하나를 선택합니다.", "UV面を1つ選択します。"],
    "Paint the selection with a brush.": ["브러시로 선택 영역을 칠합니다.", "ブラシで選択範囲を描きます。"],
    "Select neighboring pixels of a similar color.": ["색이 비슷한 인접 픽셀을 선택합니다.", "色が近い隣接ピクセルを選択します。"],
    "Pick a color from the texture.": ["텍스처에서 색상을 가져옵니다.", "テクスチャから色を取得します。"],
    "Drag to move the canvas view.": ["드래그해서 캔버스 보기 위치를 옮깁니다.", "ドラッグしてキャンバスの表示位置を移動します。"],
    "Fit the whole texture in the canvas.": ["텍스처 전체가 캔버스에 들어오도록 맞춥니다.", "テクスチャ全体がキャンバスに収まるように表示します。"],
    "Zoom in": ["확대", "拡大"], "Zoom out": ["축소", "縮小"], "Show texture at actual size.": ["텍스처를 실제 크기로 표시합니다.", "テクスチャを等倍で表示します。"],
    "Bake blush into a compatible face texture.": ["호환되는 얼굴 텍스처에 홍조를 굽습니다.", "対応する顔テクスチャに頬紅を焼き込みます。"],
    "Open a model with a compatible face texture to bake blush.": ["홍조를 구우려면 호환되는 얼굴 텍스처가 있는 모델을 여세요.", "頬紅を焼き込むには対応する顔テクスチャのあるモデルを開いてください。"],
    "Lightness": ["명도", "明度"], "Chroma": ["채도", "彩度"], "Hue": ["색상각", "色相"], "Strength": ["강도", "強度"], "Apply color": ["색상 적용", "色を適用"],
    "Cancel preview": ["미리보기 취소", "プレビューを取り消す"], "Compare original": ["원본 비교", "元画像を比較"], "Restore original texture": ["편집 전 텍스쳐로 되돌리기", "編集前のテクスチャに戻す"],
    "Restore the image loaded before editing? This replaces all its layers and can be undone.": ["처음 불러온 편집 전 이미지로 되돌릴까요? 이 텍스쳐의 모든 레이어를 교체하며, 되돌리기로 복구할 수 있습니다.", "読み込み時の編集前画像に戻しますか？ このテクスチャの全レイヤーを置き換えます。「元に戻す」で復元できます。"],
    "Restore texture": ["편집 전으로 되돌리기", "編集前に戻す"], "Keep editing": ["계속 편집", "編集を続ける"],
    "The texture changed. Review it before restoring.": ["텍스쳐가 변경되었습니다. 현재 내용을 확인한 뒤 다시 되돌리기를 선택하세요.", "テクスチャが変更されました。現在の内容を確認してから、もう一度戻す操作を選択してください。"],
    "Original texture restored. Undo restores your edited layers.": ["편집 전 텍스쳐로 되돌렸습니다. 되돌리기를 누르면 편집한 레이어를 복구합니다.", "編集前のテクスチャに戻しました。「元に戻す」で編集したレイヤーを復元できます。"],
    "Source tone": ["원본 스킨톤", "元の肌色"], "Target tone": ["목표 스킨톤", "変換先の肌色"], "Auto from selection": ["선택 영역에서 추정", "選択範囲から推定"], "Slight (approximate)": ["살짝 어두운 톤 (근사)", "やや暗め（近似）"],
    "Default skin tone": ["기본 톤", "標準"], "Bright skin tone": ["밝은 톤", "明るめ"], "Medium skin tone": ["미디엄 톤", "中間色"],
    "Apply skin tone": ["스킨톤 적용", "肌色を適用"], "Sample tolerance": ["표본 허용치", "サンプル許容差"], "Connected pixels only": ["연결된 픽셀만", "つながったピクセルのみ"],
    "Limit samples to current selection": ["표본 찾기를 현재 선택 범위로 제한", "サンプルを現在の選択範囲内に制限"], "Feather inward": ["선택 안쪽 경계 흐림", "選択範囲の内側をぼかす"],
    "Pick skin on the model or texture, then refine with the selection brush.": ["모델 또는 텍스쳐에서 피부를 찍은 뒤 선택 브러시로 영역을 보정하세요.", "モデルやテクスチャの肌をクリックし、選択ブラシで範囲を調整してください。"],
    "Skin changes require an explicit selection.": ["스킨톤을 바꾸려면 피부 영역을 먼저 선택하세요.", "肌色を変更する範囲を先に選択してください。"],
    "Brush": ["브러시", "ブラシ"], "Eraser": ["지우개", "消しゴム"], "Fill": ["채우기", "塗りつぶし"], "Line": ["직선", "直線"], "Rectangle": ["사각형", "矩形"], "Ellipse": ["타원", "楕円"], "Eyedropper": ["스포이드", "スポイト"], "Pan": ["이동", "移動"],
    "Brush size": ["브러시 크기", "ブラシの大きさ"], "Opacity": ["불투명도", "不透明度"], "Softness": ["부드러움", "ぼかし"], "Color": ["색상", "色"], "Color alpha": ["색상 알파", "色のアルファ"],
    "Filled shapes": ["도형 내부 채우기", "図形を塗りつぶす"], "Import PNG": ["PNG 불러오기", "PNGを読み込む"], "Export PNG": ["PNG 저장", "PNGを書き出す"],
    "Shared UV pixels also change every face using those pixels.": ["UV를 공유하는 면은 같은 픽셀이 함께 바뀝니다. 모델 미리보기에서 확인하세요.", "UVを共有する面は同じピクセルが一緒に変わります。モデルで確認してください。"],
    "Choose faces or a texture region before applying color.": ["색상을 적용할 면 또는 텍스쳐 영역을 선택하세요.", "色を適用する面またはテクスチャ範囲を選択してください。"],
    "Preparing exact texture pixels…": ["정확한 텍스쳐 픽셀을 준비하는 중…", "正確なテクスチャピクセルを準備中…"], "Preparing color preview…": ["색상 미리보기를 준비하는 중…", "色のプレビューを準備中…"],
    "Preview ready. Apply to keep this change.": ["미리보기가 준비됐습니다. 적용하면 편집 내용에 남습니다.", "プレビューできました。適用すると編集に保存されます。"],
    "Texture edits ready. Save model edits or a Mod ZIP to export.": ["텍스쳐 편집이 준비됐습니다. 모델 편집 저장 또는 모드 ZIP으로 내보내세요.", "テクスチャを編集しました。モデル編集やMod ZIPで保存してください。"],
    "Layer dimensions must match the texture.": ["레이어 크기는 텍스쳐 크기와 같아야 합니다.", "レイヤーのサイズはテクスチャと同じにしてください。"],
    "Choose power-of-two texture dimensions up to 4096 pixels per side.": ["가로와 세로를 각각 4096 이하의 2의 거듭제곱으로 지정하세요.", "幅と高さをそれぞれ4096以下の2の累乗に指定してください。"],
    "Resize texture": ["텍스쳐 크기 변경", "テクスチャのサイズを変更"], "Width (px)": ["가로 (px)", "幅 (px)"], "Height (px)": ["세로 (px)", "高さ (px)"],
    "Apply size": ["크기 적용", "サイズを適用"],
    "Waifu2x needs a larger texture without shrinking either side.": ["Waifu2x는 가로·세로를 줄이지 않고 한쪽 이상을 늘릴 때 사용할 수 있습니다.", "Waifu2xは、どちらの辺も縮めずに少なくとも一方を拡大する場合に使用できます。"],
    "Upscaling texture with local Waifu2x…": ["로컬 Waifu2x로 텍스처 확대 중…", "ローカルWaifu2xでテクスチャを拡大中…"],
    "Brush options": ["브러시 설정", "ブラシ設定"],
    "Hex color": ["HEX 색상", "HEXカラー"],
    "Texture navigator": ["텍스처 전체 미리보기", "テクスチャ全体プレビュー"],
    "Reposition the canvas view": ["캔버스 보기 위치 이동", "キャンバスの表示位置を移動"],
    "Enlarge and move UVs": ["UV 확대 이동", "UVを拡大して移動"],
    "Pick UV faces or islands on the model or texture.": ["모델이나 텍스처에서 UV 면 또는 섬을 선택하세요.", "モデルまたはテクスチャでUV面やアイランドを選択してください。"],
    "Select on texture": ["텍스처에서 선택", "テクスチャで選択"],
    "UV scale": ["UV 확대 배율", "UVの拡大率"],
    "Upscaling": ["업스케일링", "アップスケーリング"],
    "Original sampling": ["원본 샘플링", "元のサンプリング"],
    "Local Waifu2x": ["로컬 Waifu2x", "ローカルWaifu2x"],
    "Preserve original edge samples": ["경계에 원본 샘플 유지", "境界の元のサンプルを保持"],
    "Smooth edge transition": ["부드러운 경계 전환", "境界をなだらかに切り替える"],
    "Local Waifu2x is unavailable.": ["로컬 Waifu2x를 사용할 수 없습니다.", "ローカルWaifu2xを利用できません。"],
    "Local Waifu2x model files are invalid.": ["로컬 Waifu2x 모델 파일을 읽을 수 없습니다.", "ローカルWaifu2xのモデルファイルを読み込めません。"],
    "Save and open UV copy": ["UV 편집본 저장 후 열기", "UV編集コピーを保存して開く"],
    "Select faces from one original mesh. Use the 3D view to separate overlapping UVs.": ["원본 메시 하나에서 면을 선택하세요. UV가 겹치면 3D 뷰에서 분리해 선택할 수 있습니다.", "元のメッシュを1つ選択してください。重なるUVは3Dビューで分けて選択できます。"],
    "Placing the enlarged UVs…": ["확대한 UV를 빈 공간에 배치하는 중…", "拡大したUVを空き領域に配置しています…"],
    "UV copy opened. Paint on the enlarged area.": ["UV 편집본을 열었습니다. 확대된 영역에 그릴 수 있습니다.", "UV編集コピーを開きました。拡大した領域に描画できます。"],
    "UV copy saved; reopen it from the saved model path.": ["UV 편집본을 저장했습니다. 저장된 모델 경로에서 열 수 있습니다.", "UV編集コピーを保存しました。保存先から開けます。"],
    "No common empty area fits these UV maps. Choose a smaller selection or scale.": ["모든 UV 맵에 공통으로 맞는 빈 공간이 없습니다. 선택 범위나 확대 배율을 줄이세요.", "すべてのUVマップに共通する空き領域がありません。選択範囲か拡大率を小さくしてください。"],
    "The enlarged selection is too large. Choose a smaller selection or scale.": ["확대한 선택 영역이 텍스처보다 큽니다. 선택 범위나 확대 배율을 줄이세요.", "拡大した選択範囲がテクスチャより大きくなります。選択範囲か拡大率を小さくしてください。"],
    "The enlarged selection overlaps another face at the requested texture resolution.": ["확대한 선택 영역이 이 텍스처 해상도에서 다른 면과 겹칩니다.", "拡大した選択範囲が、このテクスチャ解像度で別の面と重なります。"],
    "Another part of the costume draws one of these UV textures in a way UV enlargement cannot protect.": ["의상의 다른 부분이 이 UV 텍스처를 함께 쓰는데, UV 확대 이동으로는 그 부분을 보호할 수 없는 방식입니다.", "衣装の別の部分がこのUVテクスチャを、UV拡大移動では保護できない方法で使っています。"],
    "The head and the body share one of these UV textures, so UV enlargement cannot protect the head.": ["머리와 몸이 이 UV 텍스처를 함께 쓰고 있어, UV 확대 이동으로는 머리 부분을 보호할 수 없습니다.", "頭と体がこのUVテクスチャを共有しているため、UV拡大移動では頭の部分を保護できません。"],
    "A script or animation in the costume refers to a material that reads one of these UV textures, so UV enlargement cannot protect it.": ["의상의 스크립트나 애니메이션이 이 UV 텍스처를 쓰는 재질을 참조하고 있어, UV 확대 이동으로는 그 재질을 보호할 수 없습니다.", "衣装のスクリプトかアニメーションが、このUVテクスチャを使うマテリアルを参照しているため、UV拡大移動では保護できません。"],
    "Another part of the costume also uses this mesh, so UV enlargement would change how that part looks.": ["의상의 다른 부분도 이 메시를 쓰고 있어, UV 확대 이동을 하면 그 부분의 모습이 바뀝니다.", "衣装の別の部分もこのメッシュを使っているため、UV拡大移動でその部分の見た目が変わります。"],
    "Another object in the costume, such as a projector, sprite, light or script, uses the selected material or one of these UV textures directly, so UV enlargement cannot protect it.": ["의상의 다른 오브젝트(프로젝터, 스프라이트, 라이트, 스크립트 등)가 선택한 재질이나 이 UV 텍스처를 직접 쓰고 있어, UV 확대 이동으로는 그것을 보호할 수 없습니다.", "衣装の別のオブジェクト(プロジェクター、スプライト、ライト、スクリプトなど)が、選択したマテリアルかこのUVテクスチャを直接使っているため、UV拡大移動では保護できません。"],
    "A script or animation in the costume can change this part's material, so UV enlargement cannot tell which textures it draws.": ["의상의 스크립트나 애니메이션이 이 부분의 재질을 바꿀 수 있어, UV 확대 이동으로는 어떤 텍스처가 그려질지 알 수 없습니다.", "衣装のスクリプトかアニメーションがこの部分のマテリアルを変えられるため、UV拡大移動ではどのテクスチャが描かれるか判断できません。"],
    "This material's MatCap uses one of its UV textures, so UV enlargement would change the MatCap shading.": ["이 재질의 맷캡이 UV 텍스처를 함께 쓰고 있어, UV 확대 이동을 하면 맷캡 음영이 바뀝니다.", "このマテリアルのマットキャップがUVテクスチャを使っているため、UV拡大移動でマットキャップの陰影が変わります。"],
    "The selected material is shared by another renderer.": ["선택한 재질을 다른 렌더러도 함께 쓰고 있습니다.", "選択したマテリアルは別のレンダラーでも使われています。"],
    "UV enlargement requires a mesh with one original renderer.": ["UV 확대 이동은 원본 렌더러가 하나인 메시에서만 할 수 있습니다.", "UV拡大移動は、元のレンダラーが1つのメッシュでのみ使えます。"],
    "UV enlargement requires one local SIFAS material.": ["UV 확대 이동은 의상 파일 안의 SIFAS 재질 하나만 쓰는 메시에서만 할 수 있습니다.", "UV拡大移動は、衣装ファイル内のSIFASマテリアルを1つだけ使うメッシュでのみ使えます。"],
    "Open a Body or accessory texture for UV enlargement.": ["UV 확대 이동은 Body 또는 액세서리 텍스처에서 하세요.", "UV拡大移動はBodyまたはアクセサリーのテクスチャで行ってください。"],
    "UV enlargement cannot preserve this material's cheek or emissive mapping.": ["UV 확대 이동으로는 이 재질의 홍조·발광 매핑을 유지할 수 없습니다.", "UV拡大移動では、このマテリアルのチーク・発光のマッピングを保てません。"],
    "UV enlargement requires local Main, Rimlight and MatCap mask textures.": ["UV 확대 이동에는 의상 파일 안의 메인·림라이트·맷캡 마스크 텍스처가 필요합니다.", "UV拡大移動には、衣装ファイル内のメイン・リムライト・マットキャップマスクのテクスチャが必要です。"],
    "UV enlargement requires material textures with ordinary UV scale and offset.": ["UV 확대 이동은 재질 텍스처의 UV 배율과 오프셋이 기본값일 때만 할 수 있습니다.", "UV拡大移動は、マテリアルのテクスチャのUVスケールとオフセットが既定値の場合にのみ使えます。"],
    "Select faces on this material's original main texture.": ["이 재질의 원본 메인 텍스처에서 면을 선택하세요.", "このマテリアルの元のメインテクスチャで面を選択してください。"],
    "A UI element in the costume draws the selected material or a material that reads one of these UV textures, so UV enlargement cannot protect it.": ["의상의 UI 요소가 선택한 재질이나 이 UV 텍스처를 쓰는 재질을 그리고 있어, UV 확대 이동으로는 그것을 보호할 수 없습니다.", "衣装のUI要素が、選択したマテリアルかこのUVテクスチャを使うマテリアルを描画しているため、UV拡大移動では保護できません。"],
    "An animation in the costume moves the texture coordinates of a part that draws one of these UV textures, so UV enlargement cannot protect it.": ["의상의 애니메이션이 이 UV 텍스처를 쓰는 부분의 텍스처 좌표를 움직이고 있어, UV 확대 이동으로는 그 부분을 보호할 수 없습니다.", "衣装のアニメーションが、このUVテクスチャを使う部分のテクスチャ座標を動かしているため、UV拡大移動では保護できません。"],
    "This material uses a shader stored in the costume file, so UV enlargement cannot tell which of its textures it reads.": ["이 재질은 의상 파일 안에 든 셰이더를 쓰고 있어, UV 확대 이동으로는 어떤 텍스처를 읽는지 알 수 없습니다.", "このマテリアルは衣装ファイル内のシェーダーを使っているため、UV拡大移動ではどのテクスチャを読むか判断できません。"],
    "UV enlargement requires the verified AS/Member shader.": ["UV 확대 이동은 검증된 AS/Member 셰이더를 쓰는 재질에서만 할 수 있습니다.", "UV拡大移動は、検証済みのAS/Memberシェーダーを使うマテリアルでのみ使えます。"],
    "UV enlargement cannot read this mesh's vertex layout.": ["UV 확대 이동으로는 이 메시의 정점 데이터 구성을 읽을 수 없습니다.", "UV拡大移動では、このメッシュの頂点データの構成を読み取れません。"],
    "UV enlargement requires UV coordinates inside the original texture.": ["UV 확대 이동은 UV 좌표가 원본 텍스처 범위 안에 있을 때만 할 수 있습니다.", "UV拡大移動は、UV座標が元のテクスチャの範囲内にある場合にのみ使えます。"],
    "Select valid faces on a single-submesh original model.": ["서브메시가 하나인 원본 모델에서 올바른 면을 선택하세요.", "サブメッシュが1つの元のモデルで、有効な面を選択してください。"],
    "The texture maps exceed the UV enlargement memory limit.": ["텍스처 맵이 UV 확대 이동의 메모리 한도를 넘습니다.", "テクスチャマップがUV拡大移動のメモリ上限を超えています。"],
    "Local Waifu2x could not upscale the selected texture area.": ["로컬 Waifu2x로 선택한 텍스처 영역을 확대하지 못했습니다.", "ローカルWaifu2xで選択したテクスチャ範囲を拡大できませんでした。"],
    "Local Waifu2x returned an unexpected image size.": ["로컬 Waifu2x가 예상과 다른 크기의 이미지를 돌려주었습니다.", "ローカルWaifu2xが想定と異なるサイズの画像を返しました。"],
    "Lossless pixels; saved texture data can use more memory.": ["픽셀을 손실 없이 저장하므로 텍스쳐 데이터 용량이 늘어날 수 있습니다.", "ピクセルを可逆保存するためテクスチャ容量が増える場合があります。"],
    "Selected pixels": ["선택 픽셀", "選択ピクセル"], "Estimated source": ["추정 원본", "推定元"], "Saved changes": ["편집 텍스쳐", "編集テクスチャ"],
    "Expand editor": ["편집창 확대", "編集画面を拡大"], "Collapse editor": ["편집창 축소", "編集画面を縮小"],
    "UV island": ["UV 섬 선택", "UVアイランド選択"], "UV face": ["UV 면 선택", "UV面選択"],
    "Texture tools": ["텍스쳐 조작 도구", "テクスチャ操作ツール"], "File": ["파일", "ファイル"], "View": ["보기", "表示"], "Selection": ["선택", "選択"],
    "Color and layers": ["색상·레이어", "色・レイヤー"], "Help": ["도움말", "ヘルプ"],
    "Resize texture canvas": ["텍스쳐 표시 크기 조절", "テクスチャ表示サイズを調整"], "Resize tool settings": ["설정 패널 너비 조절", "設定パネルの幅を調整"],
    "Open a model texture to select UV regions.": ["UV 영역을 선택하려면 모델의 텍스쳐를 여세요.", "UV範囲を選ぶにはモデルのテクスチャを開いてください。"],
    "Opening PNG…": ["PNG를 불러오는 중…", "PNGを読み込み中…"], "Saving PNG…": ["PNG를 저장하는 중…", "PNGを保存中…"],
    "PNG saved on this device.": ["이 기기에 PNG를 저장했습니다.", "この端末にPNGを保存しました。"], "Download PNG": ["PNG 다운로드", "PNGをダウンロード"],
    "Import a PNG to start painting, or choose a model texture.": ["PNG를 불러와 그리거나 모델 텍스쳐를 선택하세요.", "PNGを読み込むか、モデルのテクスチャを選択してください。"],
    "Image changes ready. Use Export PNG to save.": ["이미지 편집이 준비됐습니다. PNG 저장으로 내보내세요.", "画像を編集しました。PNGで書き出してください。"],
    "Include this costume's face/mouth edits when saving a Mod ZIP to save these face textures.": ["이 얼굴 텍스쳐를 모드에 넣으려면 저장할 때 ‘이 코스튬의 얼굴·입 편집 포함’을 켜세요.", "この顔テクスチャをModに保存するには、この衣装の顔・口の編集を含める設定を有効にしてください。"],
    "The texture source changed. Reload the original model.": ["텍스쳐 원본이 달라졌습니다. 원본 모델을 다시 열어 주세요.", "テクスチャの元データが変わりました。元モデルを開き直してください。"],
    // Baked cheek blush (texture-blush.js). Every string is shown in the blush panel or its status.
    // Korean uses 세기 (never 강도) and 뺨/볼 for the cheek, Japanese 強さ, for one control.
    "Bake blush": ["홍조 굽기", "頬紅の焼き込み"], "Blush type": ["홍조 종류", "頬紅の種類"], "Blush strength": ["홍조 세기", "頬紅の強さ"],
    // Blush types name the pattern's shape; strength words belong only to the levels.
    // Japanese names the place only: 頬紅 is the one word for blush in this panel.
    "Cheeks (Ppo)": ["볼 홍조(Ppo)", "頬(Ppo)"], "Cheeks and nose (Akarame)": ["볼·콧등 홍조(Akarame)", "頬・鼻すじ(Akarame)"],
    // One short line each: the two type buttons sit side by side.
    "Round cheek patches": ["양 볼의 동그란 무늬", "両頬の丸い模様"], "Band across the nose": ["코를 가로지르는 띠", "鼻をまたぐ帯"],
    "Very light": ["아주 약하게", "ごく薄く"], "Light": ["약하게", "薄く"], "Medium": ["보통", "普通"], "Strong": ["진하게", "濃く"], "Very strong": ["아주 진하게", "とても濃く"],
    "Custom": ["직접 입력", "カスタム"], "No blush": ["홍조 없음", "頬紅なし"],
    "Swatches show this face at the centre of the chosen type's pattern.": ["색 견본은 고른 종류의 무늬 중심에서 이 얼굴이 보일 색입니다.", "色見本は、選んだ種類の模様の中心でこの顔がどう見えるかを示します。"],
    // One line under the "Blush strength" heading: where the game's own blush is.
    "Light ≈ the game's strongest song blush": ["‘약하게’ ≈ 게임 곡의 가장 진한 홍조", "「薄く」≈ ゲームの楽曲で最も濃い頬紅"],
    "Apply blush": ["홍조 적용", "頬紅を適用"], "Remove blush": ["홍조 제거", "頬紅を外す"], "Show before": ["적용 전 보기", "適用前を表示"],
    // The Remove button (its undo step is "Remove blush"): short in English so
    // Apply, Show before and Remove share one row of the settings column.
    "Remove": ["홍조 제거", "頬紅を外す"],
    // The Advanced summary names what is inside it.
    "Advanced: strength value, keep ASTC": ["고급 설정: 세기 값·ASTC 유지", "詳細設定: 強さの値・ASTCの保持"], "Advanced: strength value": ["고급 설정: 세기 값", "詳細設定: 強さの値"],
    "Strength value": ["세기 값", "強さの値"],
    "Fine-tune": ["세부 조절", "微調整"],
    "1 = the strongest blush the game uses in songs.": ["1은 게임 곡에서 쓰는 가장 진한 홍조와 같습니다.", "1 はゲームの楽曲で使われる最も濃い頬紅と同じです。"],
    // Saving: exact pixels by default; keeping the ASTC compression is the opt-in choice.
    "Saved as exact pixels by default (lossless RGBA32): only the blush pixels change, but a compressed face texture gets larger.": ["기본 저장은 정확한 픽셀(무손실 RGBA32)입니다. 홍조 픽셀만 바뀌지만, 압축된 얼굴 텍스쳐는 용량이 커집니다.", "既定では正確なピクセル（可逆RGBA32）で保存します。頬紅のピクセルだけが変わりますが、圧縮された顔テクスチャは容量が大きくなります。"],
    "Keep the game's compression (ASTC)": ["게임 압축 형식(ASTC) 유지", "ゲームの圧縮形式（ASTC）を保つ"],
    "Smaller file and memory, but the 6×6 blocks the blush touches are compressed again, so nearby pixels change slightly too.": ["파일·메모리가 작지만, 홍조가 닿는 6×6 블록은 다시 압축되어 주변 픽셀도 조금 달라집니다.", "ファイルとメモリは小さくなりますが、頬紅がかかる6×6ブロックは再圧縮されるため、周りのピクセルも少し変わります。"],
    "This texture is not ASTC-compressed, so it is always saved as exact pixels.": ["이 텍스쳐는 ASTC 압축이 아니므로 항상 정확한 픽셀로 저장합니다.", "このテクスチャはASTC圧縮ではないため、常に正確なピクセルで保存します。"],
    "Save mode": ["저장 방식", "保存方法"], "Keep ASTC when saving": ["저장 시 ASTC 유지", "保存時にASTCを保持"],
    // The always-visible one-line save sentence ({n}: how many times larger the
    // texture data gets). Keeping ASTC is only a request until Save reports it.
    "Save: exact pixels (data about {n}× larger)": ["저장: 정확한 픽셀(데이터 약 {n}배)", "保存: 正確なピクセル（データ約{n}倍）"],
    "Save: keeping ASTC is requested": ["저장 시 ASTC 유지 요청", "保存: ASTCの保持を要求"],
    "Save: exact pixels (also painted)": ["저장: 정확한 픽셀(그림판 편집 있음)", "保存: 正確なピクセル（ペイントあり）"],
    "Save: exact pixels": ["저장: 정확한 픽셀", "保存: 正確なピクセル"], "Save: exact pixels (larger texture data)": ["저장: 정확한 픽셀(데이터가 커짐)", "保存: 正確なピクセル（データが増加）"],
    "Choose how to save the baked blush: exact pixels or the game's ASTC compression.": ["홍조 저장 방식을 정확한 픽셀 또는 게임 압축 형식(ASTC) 유지 중에서 고르세요.", "頬紅の保存方法を、正確なピクセルかゲームの圧縮形式（ASTC）を保つかから選んでください。"],
    "Changes only the cheek pixels, the same way the game draws its blush.": ["게임이 홍조를 그리는 방식 그대로 뺨 픽셀만 바꿉니다.", "ゲームが頬紅を描くのと同じ方法で、頬のピクセルだけを変えます。"],
    "Pick a strength, check the 3D preview, then apply.": ["세기를 고르고 3D 미리보기를 확인한 뒤 적용하세요.", "強さを選んで3Dプレビューを確認し、適用してください。"],
    "Pick a strength, check the 2D canvas, then apply.": ["세기를 고르고 2D 캔버스를 확인한 뒤 적용하세요.", "強さを選んで2Dキャンバスを確認し、適用してください。"],
    "Face texture": ["얼굴 텍스쳐", "顔テクスチャ"], "Recolour face texture": ["리컬러 얼굴 텍스쳐", "カラー違いの顔テクスチャ"],
    "Preview, not applied": ["미리보기 · 미적용", "プレビュー・未適用"], "Applied": ["적용됨", "適用済み"], "Showing before": ["적용 전 표시 중", "適用前を表示中"],
    "Loading the blush pattern…": ["홍조 무늬를 불러오는 중…", "頬紅パターンを読み込み中…"],
    "Choose a face texture to bake a blush.": ["홍조를 구울 얼굴 텍스쳐를 선택하세요.", "頬紅を焼き込む顔テクスチャを選択してください。"],
    "Blush applied. Save model edits or a Mod ZIP to export.": ["홍조를 적용했습니다. 모델 편집 저장 또는 모드 ZIP으로 내보내세요.", "頬紅を適用しました。モデル編集やMod ZIPで保存してください。"],
    "Blush removed.": ["홍조를 제거했습니다.", "頬紅を外しました。"],
    "The imported PNG is used as the final pixels, so the blush bake was removed. Apply a blush again only if the PNG has none.": ["불러온 PNG를 최종 픽셀로 쓰므로 홍조 굽기를 해제했습니다. PNG에 홍조가 없을 때만 다시 적용하세요.", "読み込んだPNGを最終的なピクセルとして使うため、頬紅の焼き込みを解除しました。PNGに頬紅が入っていない場合だけ、もう一度適用してください。"],
    "The 3D view shows this recolour texture on the face while this tab is open.": ["이 탭이 열려 있는 동안 3D 보기의 얼굴에 이 리컬러 텍스쳐를 표시합니다.", "このタブを開いている間、3D表示の顔にこのカラー違いテクスチャを表示します。"],
    "The 3D view cannot show this recolour texture (open it with its costume); check it on the 2D canvas.": ["이 리컬러 텍스쳐는 3D 보기에 표시할 수 없습니다(의상과 함께 여세요). 2D 캔버스에서 확인하세요.", "このカラー違いテクスチャは3D表示に出せません（衣装と一緒に開いてください）。2Dキャンバスで確認してください。"],
    "The game's own song blush still appears on top during blush scenes.": ["곡의 홍조 장면에서는 게임 자체 홍조가 그 위에 더해집니다.", "楽曲の頬紅シーンでは、ゲーム本来の頬紅がさらに重なります。"],
    "Android and iOS bundles are separate: bake each platform's file.": ["Android와 iOS 번들은 따로입니다. 플랫폼별 파일에 각각 적용하세요.", "AndroidとiOSのバンドルは別です。それぞれのファイルに適用してください。"],
    "This file is the Android bundle.": ["이 파일은 Android 번들입니다.", "このファイルはAndroid用バンドルです。"], "This file is the iOS bundle.": ["이 파일은 iOS 번들입니다.", "このファイルはiOS用バンドルです。"],
    // One line above the types when the notes below the save line ask for
    // more than this choice ({n}: how many there are).
    "1 note — see below": ["알림 1개 — 아래 참고", "お知らせ1件 — 下を参照"], "{n} notes — see below": ["알림 {n}개 — 아래 참고", "お知らせ{n}件 — 下を参照"],
    "Recolour suits of this costume replace this texture in the game: bake their recolour texture too.": ["이 의상의 리컬러 의상은 게임에서 이 텍스쳐를 바꿔 씁니다. 리컬러 텍스쳐에도 적용하세요.", "この衣装のカラー違いはゲーム内でこのテクスチャを差し替えます。カラー違いのテクスチャにも適用してください。"],
    "This recolour texture replaces the face texture of its recolour suit, so bake it as well as the costume's own face texture.": ["이 리컬러 텍스쳐는 리컬러 의상의 얼굴 텍스쳐를 대신하므로, 의상 본래 얼굴 텍스쳐와 함께 적용하세요.", "このテクスチャはカラー違い衣装の顔テクスチャを置き換えるため、元の顔テクスチャと一緒に適用してください。"],
    "This face uses a matcap, so it can look slightly different in the game.": ["이 얼굴은 매트캡을 써서 게임에서는 조금 다르게 보일 수 있습니다.", "この顔はマットキャップを使うため、ゲームでは少し違って見えることがあります。"],
    "Masked heads never show the game's blush, so baking is the only way to add one.": ["가면을 쓴 머리에는 게임 홍조가 나오지 않으므로 굽기가 유일한 방법입니다.", "マスクを着けた頭にはゲームの頬紅が出ないため、焼き込みが唯一の方法です。"],
    "Using the verified blush pattern saved from a costume you opened before.": ["전에 연 의상에서 저장해 둔 검증된 홍조 무늬를 사용합니다.", "以前開いた衣装から保存した検証済みの頬紅パターンを使います。"],
    "No verified stock blush pattern (cheek_array) is available. Open another costume that contains it once (most costume bundles do) so it is kept automatically, then reopen this model.": ["확인된 기본 홍조 무늬(cheek_array)가 없습니다. 홍조 무늬가 들어 있는 다른 의상을 한 번 열면 자동으로 보관되니(대부분의 의상 번들에 있음), 그다음 이 모델을 다시 여세요.", "検証済みの標準の頬紅パターン（cheek_array）がありません。頬紅パターンを含む別の衣装を一度開くと自動で保管されます（ほとんどの衣装バンドルに含まれます）。その後、このモデルを開き直してください。"],
    "Baked blush is available only for a head material's main texture or its recolour texture.": ["홍조 굽기는 머리 재질의 메인 텍스쳐나 그 리컬러 텍스쳐에만 쓸 수 있습니다.", "頬紅の焼き込みは頭マテリアルのメインテクスチャかそのカラー違いテクスチャにのみ使えます。"],
    "Choose a blush strength between 0 and 4.": ["홍조 세기는 0보다 크고 4 이하로 정하세요.", "頬紅の強さは0より大きく4以下にしてください。"],
    "Choose the Ppo or Akarame blush type.": ["홍조 종류를 Ppo 또는 Akarame 중에서 고르세요.", "頬紅の種類を Ppo か Akarame から選んでください。"],
    "The blush bake takes only a blush type, a strength and a save mode.": ["홍조 굽기에는 홍조 종류, 세기, 저장 방식만 들어갈 수 있습니다.", "頬紅の焼き込みに指定できるのは種類、強さ、保存方法だけです。"],
    "This model has no head texture that can take a baked blush.": ["이 모델에는 홍조를 구울 수 있는 머리 텍스쳐가 없습니다.", "このモデルには頬紅を焼き込める頭テクスチャがありません。"]
  };
  var LOCAL_FIRST = { "Light": true, "Remove": true, "Medium": true };
  function create(options) {
    options = options || {};
    var document = global.document, holder = options.holder || document && document.getElementById("viewer-texture-tool-slot");
    if (!holder || !global.TexturePaintEngine || !global.TextureColorMath) return null;
    var T = global.THREE, math = global.TextureColorMath, processor = math.createProcessor ? math.createProcessor({ workerUrl: "/static/texture-color-worker.js" }) : null;
    var disposed = false, currentToken = null, epoch = 0, revision = 0, sequence = 0, previewTimer = null, previewJobs = 0, loading = 0;
    var catalogue = [], entries = new Map(), active = null, activeTab = "costume", sceneMode = "orbit", labels = [], units = [], listeners = [], overlays = [], genericMaps = new Map();
    var overlayState = null, brushStroke = null, hoverAt = 0, lastEditable = null, selectionAutoHidden = false;
    var requestControllers = new Set(), sceneElement = null, pointer = null, space = false, geometryCache = new WeakMap(), lastModel = null, pendingRestore = null, cataloguePromise = null, restoringDocuments = 0, suppressed = 0, notifiedPending = false;
    var modelRebindOwner = {}, rebindingModel = false, projectOperations = new Map();
    var statusText = "", error = "", performance = { previewsStarted: 0, previewsDiscarded: 0, textureUploads: 0, maskOverlays: 0, encodes: 0 };
    function t(text) {
      // "Light" is also the viewer's background-brightness label, "Medium" a DOF
      // kernel size (中) in MV Studio and "Remove"
      // a generic viewer word; the blush panel keeps its own wording for both.
      var translated = !LOCAL_FIRST[text] && options.translate && options.translate(text); if (translated && translated !== text) return translated;
      var lang = document.documentElement.lang || global.SIFAS_LANG || "en", pair = WORDS[text];
      return pair ? pair[lang.slice(0, 2) === "ko" ? 0 : lang.slice(0, 2) === "ja" ? 1 : -1] || text : text;
    }
    function node(tag, parent, text, className) {
      var item = document.createElement(tag); if (className) item.className = className;
      if (text) {
        var target = item;
        if (tag === "label") { target = document.createElement("span"); item.appendChild(target); }
        labels.push([target, text]); target.textContent = t(text);
      }
      if (parent) parent.appendChild(item); return item;
    }
    function listen(item, event, fn, capture) { item.addEventListener(event, fn, capture || false); listeners.push(function () { item.removeEventListener(event, fn, capture || false); }); }
    function runtime() { return options.getRuntime ? options.getRuntime() || {} : {}; }
    function requestRender() { var r = runtime(); if (r.requestRender) r.requestRender(); }
    function canEdit(entry) { return !!(entry && (entry.standalone || (!options.isReadOnly || !options.isReadOnly()) && (!options.isInteractive || options.isInteractive()))); }
    function changed() { revision++; if (options.onChange) options.onChange(); refreshButtons(); requestRender(); }
    function say(text, detail) { statusText = text || ""; error = detail || ""; status.textContent = (text ? t(text) : "") + (detail ? " " + t(detail) : ""); status.classList.toggle("viewer-texture-error", !!detail); }
    function api(path, value) {
      var controller = new AbortController(); requestControllers.add(controller);
      return global.fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(value), signal: controller.signal }).then(function (response) {
        return response.json().then(function (data) { if (!response.ok || data.error) throw new Error(data.error || response.statusText); return data; });
      }).finally(function () { requestControllers.delete(controller); });
    }
    function exact(data) {
      if (!global.TexturePNG || !global.TexturePNG.decodeRGBA) throw new Error("The lossless texture pixel reader is unavailable.");
      return global.TexturePNG.decodeRGBA(data);
    }
    function encode(image) {
      if (!global.TexturePNG || !global.TexturePNG.encodeRGBA) return Promise.reject(new Error("The lossless texture PNG writer is unavailable."));
      performance.encodes++; return Promise.resolve(global.TexturePNG.encodeRGBA(image));
    }
    function decodePatch(entry, png) { return api("/api/viewer/texture/decode", { token: currentToken, texture: entry.record.texture, png: png }).then(exact); }
    var section = node("details", holder, null, "viewer-control-section viewer-adjustments viewer-texture-tools"); section.id = "viewer-texture-tools";
    node("summary", section, "Texture and color tools");
    var content = node("div", section, null, "viewer-texture-content"), tabs = node("div", content, null, "viewer-texture-tabs"); tabs.setAttribute("role", "tablist");
    var expanded = false, expandAnchor = null, pickerStackCleanup = null, expandButton = button(content, "Expand editor", function () { setExpanded(!expanded); }, "viewer-texture-expand");
    expandButton.setAttribute("aria-pressed", "false");
    var tabButtons = {};
    [["costume", "Costume color"], ["skin", "Skin tone"], ["paint", "Paint"], ["blush", "Bake blush"]].forEach(function (pair) {
      var button = node("button", tabs, pair[1]); button.type = "button"; button.id = "viewer-texture-tab-" + pair[0]; button.setAttribute("role", "tab"); tabButtons[pair[0]] = button;
      listen(button, "click", function () {
        setTab(pair[0]);
        if (activeTab === pair[0] && activeTab !== "paint") workspace.inspector.open = true;
      });
    });
    tabButtons.blush.dataset.textureHint = "Bake blush into a compatible face texture.";
    var textureLabel = node("label", content, "Texture", "viewer-texture-field"); var textureSelect = node("select", textureLabel); textureSelect.id = "viewer-texture-select"; textureSelect.setAttribute("aria-label", t("Texture"));
    var sceneRow = node("div", content, null, "viewer-texture-row");
    function select(parent, label, choices, id) {
      var wrap = node("label", parent, label, "viewer-texture-field"), input = node("select", wrap); if (id) input.id = id;
      choices.forEach(function (pair) { var option = node("option", input, pair[1]); option.value = pair[0]; }); return input;
    }
    function check(parent, label, value, id) { var wrap = node("label", parent, null, "viewer-texture-check"), input = node("input", wrap); input.type = "checkbox"; input.checked = value; if (id) input.id = id; node("span", wrap, label); return input; }
    function button(parent, label, fn, id) { var b = node("button", parent, label); b.type = "button"; if (id) b.id = id; listen(b, "click", fn); return b; }
    function number(parent, label, value, min, max, step, id) {
      var wrap = node("label", parent, label, "viewer-texture-field"), field = node("input", wrap); field.type = "number"; field.value = value; field.min = min; field.max = max; field.step = step; if (id) field.id = id; return field;
    }
    function hexField(parent, color, id, onColor) {
      var field = node("input", node("label", parent, "Hex color", "viewer-texture-field"));
      field.id = id; field.type = "text"; field.maxLength = 7; field.value = color.value.toUpperCase();
      field.spellcheck = false; field.autocapitalize = "off";
      function commit() {
        var value = field.value.trim().replace(/^#/, ""), before = color.value;
        if (/^[0-9a-f]{6}$/i.test(value)) color.value = "#" + value;
        field.value = color.value.toUpperCase();
        if (before !== color.value) onColor();
      }
      listen(field, "change", commit);
      listen(field, "keydown", function (event) { if (event.key === "Enter") { event.preventDefault(); commit(); } });
      return field;
    }
    function slider(parent, label, value, min, max, step, id, callback) {
      var wrap = node("label", parent, null, "viewer-texture-slider"), title = node("span", wrap, label), range = node("input", wrap), field = node("input", wrap);
      var unit = label === "Lightness" ? " Δ (%p)" : ["Chroma", "Strength", "Opacity", "Softness"].indexOf(label) >= 0 ? " (%)" : label === "Hue" ? " (°)" : ["Brush size", "Feather inward"].indexOf(label) >= 0 ? " (px)" : "";
      if (unit) { units.push([title, unit]); title.textContent += unit; }
      title.className = "viewer-texture-slider-title"; range.type = "range"; field.type = "number"; range.min = field.min = min; range.max = field.max = max; range.step = field.step = step; field.defaultValue = value; range.value = field.value = value; field.id = id; range.setAttribute("aria-label", t(label));
      if (min < 0 && global.ViewerSignedInputs) global.ViewerSignedInputs.attach(field, { signButton: false });
      function incomplete() { return !field.value.trim() || field.validity && field.validity.badInput || !isFinite(Number(field.value)); }
      function change(from, to) {
        if (from === field && incomplete()) {
          // Keep the browser's '-' / '-.' draft and last valid preview intact.
          if (callback === schedulePreview) { sequence++; if (previewTimer) global.clearTimeout(previewTimer); previewTimer = null; refreshButtons(); }
          return;
        }
        var raw = Number(from.value), value = Math.round(clamp(raw, min, max) * 1000) / 1000;
        to.value = String(value); if (from === range || raw !== value) from.value = String(value);
        if (callback) callback();
      }
      listen(range, "input", function () { change(range, field); }); listen(field, "input", function () { change(field, range); });
      listen(field, "change", function () { if (incomplete()) { field.value = range.value; if (callback) callback(); } });
      return { field: field, range: range, value: function () { return Number(incomplete() ? range.value : field.value); }, set: function (v) { field.value = range.value = String(v); } };
    }
    var sceneSelect = select(sceneRow, "Model selection", [["orbit", "Orbit"], ["brush", "3D selection brush"], ["face", "UV face"], ["uv-island", "UV island"], ["connected", "Connected faces"], ["skin", "Skin sample"], ["exclude", "Exclude sample"]], "viewer-texture-scene-mode");
    var selectTool = select(sceneRow, "Selection tool", [["select-uv-island", "UV island"], ["select-uv-face", "UV face"], ["select-brush", "Selection brush"], ["select-rectangle", "Rectangle selection"], ["select-lasso", "Lasso selection"], ["select-wand", "Magic wand"], ["pan", "Pan"]], "viewer-texture-selection-tool");
    selectTool.value = "select-brush";
    var selectionMode = select(sceneRow, "Mode", [["replace", "Replace"], ["add", "Add"], ["subtract", "Subtract"], ["intersect", "Intersect"]], "viewer-texture-selection-mode");
    var selectionActions = node("div", content, null, "viewer-texture-actions");
    button(selectionActions, "Select all", function () { if (active && active.engine && canEdit(active)) { cancelPreview(); active.engine.selectAll(); } }, "viewer-texture-select-all");
    button(selectionActions, "Select none", function () { if (active && active.engine && canEdit(active)) { cancelPreview(); active.engine.selectNone(); } }, "viewer-texture-select-none");
    button(selectionActions, "Clear selection", function () { if (active && active.engine && canEdit(active)) { cancelPreview(); active.engine.clearSelection(); } }, "viewer-texture-selection-clear");
    button(selectionActions, "Invert selection", function () { if (active && active.engine && canEdit(active)) { cancelPreview(); active.engine.invertSelection(); } });
    var colorPanel = node("div", content, null, "viewer-texture-panel"); colorPanel.id = "viewer-texture-costume-panel";
    var colorSelectionHint = node("p", colorPanel, "Choose faces or a texture region before applying color.", "viewer-texture-hint");
    var colorMode = select(colorPanel, "Mode", [["relative", "Adjust existing colors (OKLCH)"], ["colorize", "Target color, keep shading"]], "viewer-texture-color-mode");
    var targetColorRow = node("div", colorPanel, null, "viewer-texture-row viewer-texture-target-color-row");
    var targetLabel = node("label", targetColorRow, "Target color", "viewer-texture-field"), targetColor = node("input", targetLabel); targetColor.type = "color"; targetColor.value = "#ce416a"; targetColor.id = "viewer-texture-target-color";
    var targetHex = hexField(targetColorRow, targetColor, "viewer-texture-target-hex", schedulePreview);
    var colorL = slider(colorPanel, "Lightness", 0, -100, 100, .1, "viewer-texture-lightness", schedulePreview), colorC = slider(colorPanel, "Chroma", 100, 0, 300, 1, "viewer-texture-chroma", schedulePreview), colorH = slider(colorPanel, "Hue", 0, -180, 180, 1, "viewer-texture-hue", schedulePreview), colorStrength = slider(colorPanel, "Strength", 100, 0, 100, 1, "viewer-texture-color-strength", schedulePreview);
    var skinPanel = node("div", content, null, "viewer-texture-panel"); skinPanel.id = "viewer-texture-skin-panel"; skinPanel.hidden = true;
    var tones = [["auto", "Auto from selection"], ["default", "Default skin tone"], ["bright", "Bright skin tone"], ["slight", "Slight (approximate)"], ["medium_tone", "Medium skin tone"]];
    var skinSelectionHint = node("p", skinPanel, "Pick skin on the model or texture, then refine with the selection brush.", "viewer-texture-hint");
    var seedRow = node("div", skinPanel, null, "viewer-texture-actions");
    var skinSampleButton = button(seedRow, "Skin sample", function () { setSceneMode(sceneMode === "skin" ? "orbit" : "skin"); }, "viewer-texture-skin-sample");
    var excludeSampleButton = button(seedRow, "Exclude sample", function () { setSceneMode(sceneMode === "exclude" ? "orbit" : "exclude"); }, "viewer-texture-exclude-sample");
    skinSampleButton.dataset.textureHint = "Collect skin pixels of a similar color on the model or texture.";
    excludeSampleButton.dataset.textureHint = "Exclude similar colors from the skin selection.";
    var sampling = adjustmentDetails(skinPanel, "Sampling options");
    var tolerance = slider(sampling, "Sample tolerance", .08, .01, .3, .01, "viewer-texture-sample-tolerance", function () { if (active && active.seeds.length) growSelection(active); });
    var connected = check(sampling, "Connected pixels only", true, "viewer-texture-connected-pixels"), sampleGate = check(sampling, "Limit samples to current selection", false, "viewer-texture-sample-gate");
    var skinRow = node("div", skinPanel, null, "viewer-texture-row"), sourceTone = select(skinRow, "Source tone", tones, "viewer-texture-source-tone"), targetTone = select(skinRow, "Target tone", tones.slice(1), "viewer-texture-target-tone"); targetTone.value = "bright";
    function toneSwatch(field) {
      var swatch = node("span", null, null, "viewer-texture-tone-swatch");
      swatch.setAttribute("aria-hidden", "true"); field.parentNode.classList.add("viewer-texture-tone-field"); field.before(swatch); return swatch;
    }
    var sourceToneSwatch = toneSwatch(sourceTone), targetToneSwatch = toneSwatch(targetTone);
    var toneEstimate = node("output", skinPanel, null, "viewer-texture-hint"); toneEstimate.id = "viewer-texture-tone-estimate";
    var skinStrength = slider(skinPanel, "Strength", 100, 0, 100, 1, "viewer-texture-skin-strength", schedulePreview);
    var skinFine = adjustmentDetails(skinPanel, "Fine adjustments");
    var skinL = slider(skinFine, "Lightness", 0, -100, 100, .1, "viewer-texture-skin-lightness", schedulePreview), skinC = slider(skinFine, "Chroma", 100, 0, 300, 1, "viewer-texture-skin-chroma", schedulePreview), skinH = slider(skinFine, "Hue", 0, -180, 180, 1, "viewer-texture-skin-hue", schedulePreview);
    var feather = slider(skinFine, "Feather inward", 0, 0, 8, 1, "viewer-texture-feather", schedulePreview);
    function adjustmentDetails(panel, label) {
      var details = node("details", panel, null, "viewer-texture-adjustment-details"); node("summary", details, label);
      return node("div", details, null, "viewer-texture-adjustment-fields");
    }
    function adjustmentControls(panel, controls) {
      var row = node("div", panel, null, "viewer-texture-actions");
      var preview = button(row, "Preview adjustment", function () { preparePreview(); }, panel.id + "-preview");
      var reset = button(row, "Reset adjustments", function () {
        controls.forEach(function (control) { control.set(control.field.defaultValue); });
        if (validSelection(active)) schedulePreview(); else refreshButtons();
      }, panel.id + "-reset");
      return { preview: preview, reset: reset };
    }
    var costumeControls = adjustmentControls(colorPanel, [colorL, colorC, colorH, colorStrength]);
    var skinControls = adjustmentControls(skinPanel, [skinL, skinC, skinH, skinStrength, feather]);
    var paintPanel = node("div", content, null, "viewer-texture-panel"); paintPanel.id = "viewer-texture-paint-panel"; paintPanel.hidden = true;
    var paintRow = node("div", paintPanel, null, "viewer-texture-row");
    var paintTool = select(paintRow, "Paint", [["brush", "Brush"], ["eraser", "Eraser"], ["fill", "Fill"], ["select-uv-island", "UV island"], ["select-uv-face", "UV face"], ["select-rectangle", "Rectangle selection"], ["select-lasso", "Lasso selection"], ["select-wand", "Magic wand"], ["select-brush", "Selection brush"], ["move", "Move selected pixels"], ["line", "Line"], ["rectangle", "Draw rectangle"], ["ellipse", "Ellipse"], ["picker", "Eyedropper"], ["pan", "Pan"]], "viewer-texture-paint-tool");
    var colorLabel = node("label", paintRow, "Color", "viewer-texture-field"), paintColor = node("input", colorLabel); paintColor.type = "color"; paintColor.value = "#e84e76"; paintColor.id = "viewer-texture-paint-color";
    var paintHex = hexField(paintRow, paintColor, "viewer-texture-paint-hex", syncBrush);
    var paintAlpha = number(paintRow, "Color alpha", 100, 0, 100, 1, "viewer-texture-paint-alpha");
    var brushSize = slider(content, "Brush size", 15, 1, 512, 1, "viewer-texture-brush-size", syncBrush), opacity = slider(content, "Opacity", 100, 0, 100, 1, "viewer-texture-opacity", syncBrush), softness = slider(paintPanel, "Softness", 20, 0, 100, 1, "viewer-texture-softness", syncBrush);
    var filled = check(paintPanel, "Filled shapes", true), imageActions = node("div", paintPanel, null, "viewer-texture-actions"), fileInput = node("input", paintPanel); fileInput.type = "file"; fileInput.accept = "image/png"; fileInput.hidden = true;
    button(imageActions, "Import PNG", choosePNG, "viewer-texture-import"); var exportButton = button(imageActions, "Export PNG", exportPNG, "viewer-texture-export");
    var resizeMenu = node("details", paintPanel, null, "viewer-texture-resize-menu");
    node("summary", resizeMenu, "Resize texture");
    var resizeFields = node("div", resizeMenu, null, "viewer-texture-row");
    var resizeWidth = number(resizeFields, "Width (px)", 1, 1, 4096, 1, "viewer-texture-resize-width");
    var resizeHeight = number(resizeFields, "Height (px)", 1, 1, 4096, 1, "viewer-texture-resize-height");
    var resizeUpscale = select(resizeFields, "Upscaling", [["original", "Original sampling"], ["waifu2x", "Local Waifu2x"]], "viewer-texture-resize-upscale");
    var resizeApply = button(resizeFields, "Apply size", async function () {
      if (await resizeActive(Number(resizeWidth.value), Number(resizeHeight.value), resizeUpscale.value)) {
        resizeMenu.open = false; workspace.fileMenu.open = false;
      }
    }, "viewer-texture-resize-apply");
    var resizeCapability = null;
    listen(resizeMenu, "toggle", function () {
      if (!resizeMenu.open || !active || !active.engine) return;
      var state = active.engine.getState();
      resizeWidth.value = state.width; resizeHeight.value = state.height;
      if (!waifuAvailable && !resizeCapability) {
        resizeCapability = global.fetch("/api/texture/editor/resize").then(function (response) {
          if (!response.ok) throw new Error(response.statusText);
          return response.json();
        }).then(function (result) { if (result.waifu2xAvailable === true) waifuAvailable = true; refreshButtons(); })
          .catch(function () { resizeCapability = null; });
      }
    });
    var uvMoveMenu = node("details", null, null, "viewer-adjustments viewer-uv-move-panel"), waifuAvailable = false, uvMovePicking = false;
    uvMoveMenu.id = "viewer-uv-move-panel"; holder.after(uvMoveMenu);
    node("summary", uvMoveMenu, "Enlarge and move UVs").id = "viewer-texture-uv-move-toggle";
    var uvMoveBody = node("div", uvMoveMenu, null, "viewer-uv-move-controls");
    node("p", uvMoveBody, "Pick UV faces or islands on the model or texture.", "viewer-texture-hint");
    var uvSelectionRow = node("div", uvMoveBody, null, "viewer-texture-row");
    var uvMoveScene = select(uvSelectionRow, "Model selection", [["orbit", "Orbit"], ["face", "UV face"], ["uv-island", "UV island"]], "viewer-uv-move-scene-mode");
    var uvMoveSelectionMode = select(uvSelectionRow, "Mode", [["replace", "Replace"], ["add", "Add"], ["subtract", "Subtract"], ["intersect", "Intersect"]], "viewer-uv-move-selection-mode");
    var uvSelectionActions = node("div", uvMoveBody, null, "viewer-texture-actions");
    var uvMoveOnTexture = button(uvSelectionActions, "Select on texture", pickUVOnTexture, "viewer-uv-move-pick-texture");
    var uvMoveClear = button(uvSelectionActions, "Clear selection", clearSelection, "viewer-uv-move-clear");
    var uvMoveCount = node("output", uvMoveBody, null, "viewer-texture-hint"); uvMoveCount.id = "viewer-texture-uv-move-count";
    var uvMoveOptions = node("div", uvMoveBody, null, "viewer-texture-row");
    var uvMoveScale = select(uvMoveOptions, "UV scale", [["2", "2×"], ["3", "3×"], ["4", "4×"]], "viewer-texture-uv-move-scale");
    uvMoveScale.value = "3";
    var uvMoveUpscale = select(uvMoveOptions, "Upscaling", [["original", "Original sampling"], ["waifu2x", "Local Waifu2x"]], "viewer-texture-uv-move-upscale");
    var uvMoveEdgeOptions = node("div", uvMoveBody); uvMoveEdgeOptions.hidden = true;
    var uvMovePreserveEdges = check(uvMoveEdgeOptions, "Preserve original edge samples", true, "viewer-texture-uv-move-preserve-edges");
    var uvMoveSmoothOptions = node("div", uvMoveEdgeOptions); uvMoveSmoothOptions.hidden = true;
    var uvMoveSmoothEdges = check(uvMoveSmoothOptions, "Smooth edge transition", false, "viewer-texture-uv-move-smooth-edges");
    listen(uvMoveUpscale, "change", refreshButtons);
    listen(uvMovePreserveEdges, "change", refreshButtons);
    listen(uvMoveScene, "change", function () { setSceneMode(uvMoveScene.value, true); });
    listen(uvMoveMenu, "toggle", function () {
      if (!uvMoveMenu.open && uvMovePicking) setSceneMode("orbit");
      updateOverlay(); requestRender();
    });
    var waifuStatus = node("p", uvMoveBody, "Local Waifu2x is unavailable.", "viewer-texture-hint");
    var uvMoveApply = button(node("div", uvMoveBody, null, "viewer-texture-actions"), "Save and open UV copy", moveUVSelection, "viewer-texture-uv-move-apply");
    var uvMoveStatus = node("p", uvMoveBody, null, "viewer-texture-hint"); uvMoveStatus.setAttribute("role", "status");
    var uvMoveMessage = "", uvMoveError = "";
    var clipboardActions = node("div", paintPanel, null, "viewer-texture-actions"), clipboardButtons = {};
    [["copy", "Copy", "copySelection"], ["cut", "Cut", "cutSelection"], ["paste", "Paste", "pasteClipboard"], ["move", "Move selected pixels", "startMoveSelection"], ["commit", "Apply moved pixels", "commitFloating"], ["cancel", "Cancel move", "cancelFloating"]].forEach(function (row) {
      clipboardButtons[row[0]] = button(clipboardActions, row[1], function () { clipboardAction(row[2]); }, "viewer-texture-" + (row[0] === "cancel" ? "cancel-move" : row[0]));
    });
    var floatingHint = node("output", paintPanel, null, "viewer-texture-hint"); floatingHint.id = "viewer-texture-floating-info";
    node("p", paintPanel, "Rectangle selection clips fill and paint. Move drags selected pixels.", "viewer-texture-hint");
    node("p", paintPanel, "Ctrl/Cmd+C copy · X cut · V paste · Enter apply · Esc cancel", "viewer-texture-hint");
    var layerPanel = node("div", paintPanel, null, "viewer-texture-layers"); node("strong", layerPanel, "Layers");
    var layerList = node("div", layerPanel, null, "viewer-texture-layer-list"); layerList.id = "viewer-texture-layer-list"; layerList.setAttribute("role", "list");
    var layerEdit = node("div", layerPanel, null, "viewer-texture-row"), layerNameLabel = node("label", layerEdit, "Layer name", "viewer-texture-field"), layerName = node("input", layerNameLabel); layerName.id = "viewer-texture-layer-name"; layerName.type = "text"; layerName.maxLength = 128;
    var layerOpacityLabel = node("label", layerEdit, "Layer opacity", "viewer-texture-field"), layerOpacity = node("input", layerOpacityLabel); layerOpacity.type = "range"; layerOpacity.min = 0; layerOpacity.max = 100; layerOpacity.step = 1; layerOpacity.id = "viewer-texture-layer-opacity";
    var layerOpacityValue = node("output", layerOpacityLabel); layerOpacityValue.id = "viewer-texture-layer-opacity-value";
    var layerActions = node("div", layerPanel, null, "viewer-texture-actions"), layerButtons = {}, layerSignature = "";
    [["add", "Add layer"], ["duplicate", "Duplicate layer"], ["remove", "Delete layer"], ["up", "Layer up"], ["down", "Layer down"], ["merge", "Merge down"]].forEach(function (row) { layerButtons[row[0]] = button(layerActions, row[1], function () { changeLayer(row[0]); }, "viewer-texture-layer-" + row[0]); });
    node("p", layerPanel, "PNG and game saves flatten visible layers. Save a layer project to keep layers editable.", "viewer-texture-hint");
    var projectActions = node("div", layerPanel, null, "viewer-texture-actions"), projectFile = node("input", layerPanel); projectFile.type = "file"; projectFile.accept = "application/json,.json"; projectFile.hidden = true;
    var projectOpenButton = button(projectActions, "Open layer project", chooseProject, "viewer-texture-project-open"), projectSaveButton = button(projectActions, "Save layer project", saveProject, "viewer-texture-project-save");
    node("p", layerPanel, "Opening a project replaces this texture's layers and can be undone.", "viewer-texture-hint");
    // Baked cheek blush: one panel, defaults that work, named levels with the
    // resulting cheek-centre colour, a live 3D preview and one Apply. Above
    // Apply sits only what changes the current choice: the status, the types,
    // the strength heading with its hint and the levels; Apply and the
    // one-line save sentence follow them in normal flow, so they fit the
    // settings column together (440 px at 1366x900) however many notes a face
    // has. The notes that ask for more than this choice (other platform,
    // recolour suits) follow the save line, counted by one line above the
    // types; explanations come after them.
    var B = global.TextureBlush, blushInfo = null, cheek = null, cheekPromise = null, cheekError = "";
    tabButtons.blush.hidden = !B;
    var blushChoice = { layer: B ? B.DEFAULT_LAYER : 0, k: B ? B.levelK(B.DEFAULT_LEVEL) : 1, level: B ? B.DEFAULT_LEVEL : "medium", encoding: B ? B.DEFAULT_ENCODING : "exact" }, blushPending = false, blushBefore = false, blushSwatches = null;
    var blushPanel = node("div", content, null, "viewer-texture-panel viewer-texture-blush"); blushPanel.id = "viewer-texture-blush-panel"; blushPanel.hidden = true;
    var blushTarget = node("output", blushPanel, null, "viewer-texture-blush-target"); blushTarget.id = "viewer-texture-blush-target";
    var blushStatus = node("output", blushPanel, null, "viewer-texture-blush-status"); blushStatus.id = "viewer-texture-blush-status"; blushStatus.setAttribute("aria-live", "polite");
    // One line, never wrapped: how many notes follow the save line; a click
    // brings them into view. Filled in refreshBlush, hidden without notes.
    var blushAlertLink = button(blushPanel, "", function () { showBlushAlerts(); }, "viewer-texture-blush-alert-link"); blushAlertLink.className = "viewer-texture-blush-alert-link"; blushAlertLink.hidden = true;
    // The two types side by side, each with its shape in one short line.
    var blushTypes = node("div", blushPanel, null, "viewer-texture-blush-group viewer-texture-blush-types"); blushTypes.setAttribute("role", "radiogroup"); blushTypes.id = "viewer-texture-blush-types";
    var blushTypeTitle = node("span", blushTypes, "Blush type", "viewer-texture-blush-heading"); blushTypeTitle.id = "viewer-texture-blush-type-title"; blushTypes.setAttribute("aria-labelledby", blushTypeTitle.id);
    var blushTypeButtons = (B ? B.LAYERS : []).map(function (row) {
      var item = node("button", blushTypes, null, "viewer-texture-blush-layer"); item.type = "button"; item.id = "viewer-texture-blush-layer-" + row.id; item.setAttribute("role", "radio"); item.dataset.blushLayer = String(row.id);
      node("span", item, row.label, "viewer-texture-blush-name"); node("span", item, row.hint, "viewer-texture-blush-shape");
      listen(item, "click", function () { chooseBlushType(row.id); }); return item;
    });
    var blushLevels = node("div", blushPanel, null, "viewer-texture-blush-group viewer-texture-blush-levels"); blushLevels.setAttribute("role", "radiogroup"); blushLevels.id = "viewer-texture-blush-levels";
    var blushLevelTitle = node("span", blushLevels, "Blush strength", "viewer-texture-blush-heading"); blushLevelTitle.id = "viewer-texture-blush-level-title"; blushLevels.setAttribute("aria-labelledby", blushLevelTitle.id);
    // Where the game itself is, right under the heading a first-time user reads.
    var blushGameLevel = node("span", blushLevels, "Light ≈ the game's strongest song blush", "viewer-texture-hint viewer-texture-blush-game-level"); blushGameLevel.id = "viewer-texture-blush-game-level";
    blushLevels.setAttribute("aria-describedby", blushGameLevel.id);
    // "No blush" is the first cell of the grid, a reference swatch, not a choice.
    var blushBase = node("div", blushLevels, null, "viewer-texture-blush-base"), blushBaseSwatch = node("span", blushBase, null, "viewer-texture-blush-swatch"); node("span", blushBase, "No blush");
    blushBase.id = "viewer-texture-blush-base"; blushBaseSwatch.setAttribute("aria-hidden", "true");
    var blushLevelButtons = (B ? B.LEVELS : []).map(function (level) {
      var item = node("button", blushLevels, null, "viewer-texture-blush-level"); item.type = "button"; item.id = "viewer-texture-blush-level-" + level.id; item.setAttribute("role", "radio"); item.dataset.blushLevel = level.id;
      var swatch = node("span", item, null, "viewer-texture-blush-swatch"); swatch.setAttribute("aria-hidden", "true"); node("span", item, level.label, "viewer-texture-blush-name");
      listen(item, "click", function () { chooseBlushLevel(level.id); }); return { node: item, swatch: swatch, level: level };
    });
    var blushCommit = node("div", blushPanel, null, "viewer-texture-blush-commit"); blushCommit.id = "viewer-texture-blush-commit";
    var blushActions = node("div", blushCommit, null, "viewer-texture-actions viewer-texture-blush-actions");
    var applyBlushButton = button(blushActions, "Apply blush", function () { applyBlush(); }, "viewer-texture-blush-apply"); applyBlushButton.classList.add("viewer-texture-primary");
    var blushBeforeButton = button(blushActions, "Show before", function () { setBlushBefore(!blushBefore); }, "viewer-texture-blush-before"); blushBeforeButton.setAttribute("aria-pressed", "false");
    var removeBlushButton = button(blushActions, "Remove", function () { removeBlush(); }, "viewer-texture-blush-remove");
    // How Save writes this face, in one line: always visible, filled in refreshBlush.
    var blushSaveMode = node("output", blushCommit, null, "viewer-texture-hint viewer-texture-blush-save-mode"); blushSaveMode.id = "viewer-texture-blush-save-mode";
    // Fine strength: any k between the named levels (0.05 steps), ticks at the levels.
    // Below Apply, so the levels, the status and Apply still fit one screen.
    var blushFine = node("label", blushPanel, null, "viewer-texture-blush-fine"); blushFine.id = "viewer-texture-blush-fine";
    node("span", blushFine, "Fine-tune", "viewer-texture-blush-heading");
    var blushKRange = node("input", blushFine); blushKRange.type = "range"; blushKRange.id = "viewer-texture-blush-k-range";
    blushKRange.min = "0.05"; blushKRange.max = String(B ? B.MAX_K : 4); blushKRange.step = "0.05"; blushKRange.value = String(blushChoice.k);
    var blushKTicks = node("datalist", blushFine); blushKTicks.id = "viewer-texture-blush-k-ticks"; blushKRange.setAttribute("list", blushKTicks.id);
    (B ? B.LEVELS : []).forEach(function (level) { var tick = node("option", blushKTicks); tick.value = String(level.k); });
    var blushKValue = node("output", blushFine, null, "viewer-texture-blush-k-value"); blushKValue.id = "viewer-texture-blush-k-value"; blushKValue.htmlFor = blushKRange.id;
    // The notes about other files to bake, right under the save line.
    var blushAlerts = node("ul", blushPanel, null, "viewer-texture-blush-notes viewer-texture-blush-alerts"); blushAlerts.id = "viewer-texture-blush-alerts"; blushAlerts.tabIndex = -1;
    blushAlertLink.setAttribute("aria-controls", blushAlerts.id);
    node("p", blushPanel, "Swatches show this face at the centre of the chosen type's pattern.", "viewer-texture-hint");
    node("p", blushPanel, "Changes only the cheek pixels, the same way the game draws its blush.", "viewer-texture-hint");
    // The summary names what is inside (filled in refreshBlush: keeping ASTC
    // is offered only for an ASTC face).
    var blushAdvanced = node("details", blushPanel, null, "viewer-texture-blush-advanced"), blushAdvancedSummary = node("summary", blushAdvanced);
    blushAdvancedSummary.id = "viewer-texture-blush-advanced-summary";
    var blushKField = number(blushAdvanced, "Strength value", blushChoice.k, 0.05, B ? B.MAX_K : 4, 0.05, "viewer-texture-blush-k");
    var blushCustomSwatch = node("span", blushKField.parentNode, null, "viewer-texture-blush-swatch"); blushCustomSwatch.setAttribute("aria-hidden", "true");
    node("p", blushAdvanced, "1 = the strongest blush the game uses in songs.", "viewer-texture-hint");
    // Save mode: exact pixels (the default, CLAUDE.md: only the blush texels
    // change) or, opted in, the game's ASTC compression with re-encoded blocks.
    var blushSaveTitle = node("span", blushAdvanced, "Save mode", "viewer-texture-blush-heading"); blushSaveTitle.id = "viewer-texture-blush-save-title";
    node("p", blushAdvanced, "Saved as exact pixels by default (lossless RGBA32): only the blush pixels change, but a compressed face texture gets larger.", "viewer-texture-hint");
    var blushKeep = check(blushAdvanced, "Keep the game's compression (ASTC)", false, "viewer-texture-blush-astc-keep");
    // Filled in refreshBlush: names the texture's own ASTC block size.
    var blushKeepHint = node("p", blushAdvanced, null, "viewer-texture-hint"); blushKeepHint.id = "viewer-texture-blush-astc-keep-hint";
    var blushNotes = node("ul", blushPanel, null, "viewer-texture-blush-notes"); blushNotes.id = "viewer-texture-blush-notes";
    // End of the blush panel strings.
    var adjustmentActions = node("div", content, null, "viewer-texture-actions");
    var applyButton = button(adjustmentActions, "Apply color", applyPreview, "viewer-texture-apply"), cancelButton = button(adjustmentActions, "Cancel preview", cancelPreview, "viewer-texture-cancel");
    var compare = check(adjustmentActions, "Compare original", false, "viewer-texture-compare");
    var restoreTextureButton = button(adjustmentActions, "Restore original texture", requestTextureRestore, "viewer-texture-reset");
    var restoreTexturePrompt = node("div", adjustmentActions, null, "viewer-texture-hint"); restoreTexturePrompt.id = "viewer-texture-restore-prompt"; restoreTexturePrompt.hidden = true;
    restoreTexturePrompt.setAttribute("role", "alertdialog"); restoreTexturePrompt.setAttribute("aria-labelledby", "viewer-texture-restore-question");
    var restoreTextureQuestion = node("p", restoreTexturePrompt, "Restore the image loaded before editing? This replaces all its layers and can be undone."); restoreTextureQuestion.id = "viewer-texture-restore-question";
    var restoreTextureActions = node("div", restoreTexturePrompt, null, "viewer-texture-actions");
    var restoreTextureConfirm = button(restoreTextureActions, "Restore texture", confirmTextureRestore, "viewer-texture-restore-confirm");
    button(restoreTextureActions, "Keep editing", function () { closeTextureRestore(); restoreTextureButton.focus({ preventScroll: true }); }, "viewer-texture-restore-cancel");
    var textureRestoreRequest = null;
    restoreTextureButton.setAttribute("aria-controls", restoreTexturePrompt.id); restoreTextureButton.setAttribute("aria-expanded", "false");
    var views = node("div", content, null, "viewer-texture-actions");
    var undoButton = button(views, "Undo", undo, "viewer-texture-undo"), redoButton = button(views, "Redo", redo, "viewer-texture-redo");
    button(views, "Fit", function () { if (active && active.engine) active.engine.fit(); }).dataset.textureHint = "Fit the whole texture in the canvas.";
    var zoomOut = button(views, "−", function () { if (active && active.engine) zoomAtCenter(active.engine.getView().zoom / 1.4); });
    var zoomIn = button(views, "+", function () { if (active && active.engine) zoomAtCenter(active.engine.getView().zoom * 1.4); });
    zoomOut.setAttribute("aria-label", t("Zoom out")); zoomIn.setAttribute("aria-label", t("Zoom in"));
    var showSelection = check(views, "Show selection", true, "viewer-texture-show-selection");
    var showUV = check(views, "Show UV", true, "viewer-texture-show-uv"), uvControl = global.ViewerUVColor ? global.ViewerUVColor.control(views, { id: "viewer-texture-uv-color", translate: t, onChange: function () { if (active && active.engine) active.engine.render(); } }) : null;
    var canvasHost = node("div", content, null, "viewer-texture-canvas-host"); canvasHost.id = "viewer-texture-canvas-host";
    var information = node("output", content, null, "viewer-texture-info"); information.id = "viewer-texture-info";
    var status = node("output", content, null, "viewer-texture-status"); status.id = "viewer-texture-status"; status.setAttribute("aria-live", "polite");
    var readonlyNote = node("p", content, "This saved copy is read-only. Reopen the original to edit.", "viewer-texture-hint"); readonlyNote.id = "viewer-texture-readonly-note"; readonlyNote.hidden = true;
    var savedFile = node("div", content, null, "viewer-texture-hint"); savedFile.id = "viewer-texture-saved-file"; savedFile.hidden = true;
    node("span", savedFile, "PNG saved on this device."); node("br", savedFile);
    var savedPath = node("code", savedFile); savedPath.id = "viewer-texture-saved-path"; node("br", savedFile);
    var savedDownload = node("a", savedFile, "Download PNG"); savedDownload.id = "viewer-texture-download"; savedDownload.rel = "noopener";
    var savedProjectFile = node("div", content, null, "viewer-texture-hint"); savedProjectFile.id = "viewer-texture-project-saved"; savedProjectFile.hidden = true;
    node("span", savedProjectFile, "Layer project saved on this device."); node("br", savedProjectFile);
    var savedProjectPath = node("code", savedProjectFile); savedProjectPath.id = "viewer-texture-project-saved-path"; node("br", savedProjectFile);
    var savedProjectDownload = node("a", savedProjectFile, "Download layer project"); savedProjectDownload.id = "viewer-texture-project-download";
    var faceNote = node("p", content, "Include this costume's face/mouth edits when saving a Mod ZIP to save these face textures.", "viewer-texture-hint"); faceNote.id = "viewer-texture-face-note"; faceNote.hidden = true;
    node("p", content, "Shared UV pixels also change every face using those pixels.", "viewer-texture-hint");
    node("p", content, "Lossless pixels; saved texture data can use more memory.", "viewer-texture-hint");
    var modelCursor = node("div", document.body, null, "viewer-texture-model-brush-cursor"); modelCursor.id = "viewer-texture-model-brush-cursor"; modelCursor.hidden = true; modelCursor.setAttribute("aria-hidden", "true");
    // Keep the same stateful controls and canvas, but give the image its own
    // workspace. Tool choice never requires scrolling through the inspector.
    var workspace = {}, toolButtons = [], workspacePreferences = {}, previewFrame = null;
    try { workspacePreferences = JSON.parse(global.localStorage.getItem("elichika.texture.workspace.v2") || "{}"); } catch (_) {}
    buildWorkspace();
    var hideTooltip = installTooltips();
    function move(parent, items) { items.forEach(function (item) { if (item) parent.appendChild(item); }); }
    function compact(button, symbol) { button.classList.add("viewer-texture-icon-button"); button.dataset.symbol = symbol; return button; }
    function buildWorkspace() {
      var header = node("div", content, null, "viewer-texture-header"), fileMenu = node("details", header, null, "viewer-texture-file-menu");
      node("summary", fileMenu, "File"); var fileMenuBody = node("div", fileMenu, null, "viewer-texture-menu-body"); move(fileMenuBody, [imageActions, resizeMenu, projectActions]);
      header.appendChild(textureLabel);
      var settingsButton = button(header, "Color and layers", function () { workspace.inspector.open = !workspace.inspector.open; }, "viewer-texture-toggle-inspector"); compact(settingsButton, ""); settingsButton.setAttribute("aria-expanded", "true"); settingsButton.setAttribute("aria-label", t("Color and layers"));
      move(header, [expandButton, tabs]); compact(expandButton, "↗︎");
      var workbench = node("div", content, null, "viewer-texture-workbench"); workbench.id = "viewer-texture-workbench";
      var stage = node("div", workbench, null, "viewer-texture-stage-column");
      var bars = node("div", stage, null, "viewer-texture-stage-bars");
      var tools = node("div", bars, null, "viewer-texture-context-bar"); tools.id = "viewer-texture-toolstrip";
      move(tools, [selectTool.parentNode, paintTool.parentNode, selectionMode.parentNode]);
      var more = node("details", tools, null, "viewer-texture-selection-menu"); node("summary", more, "Selection"); var selectionBody = node("div", more, null, "viewer-texture-menu-body"); move(selectionBody, [selectionActions, clipboardActions]);
      var viewBar = node("div", bars, null, "viewer-texture-view-bar"); move(viewBar, [views]);
      var viewOptions = node("details", views, null, "viewer-texture-view-options"); node("summary", viewOptions, "View");
      var viewMenuBody = node("div", viewOptions, null, "viewer-texture-menu-body");
      Array.from(views.children).forEach(function (item) { if (item !== viewOptions && item.tagName !== "BUTTON") viewMenuBody.appendChild(item); });
      showSelection.parentNode.classList.add("viewer-texture-selection-toggle");
      showSelection.parentNode.title = t("Color adjustments hide selection tint without clearing the selection.");
      showSelection.setAttribute("aria-describedby", "viewer-texture-info");
      compact(undoButton, "↶"); compact(redoButton, "↷");
      var quick = node("div", stage, null, "viewer-texture-quick-options");
      move(quick, [brushSize.field.parentNode, opacity.field.parentNode, colorLabel]);
      var brushOptionsButton = button(quick, "Brush options", openBrushOptions, "viewer-texture-open-brush-options");
      var frame = node("div", stage, null, "viewer-texture-canvas-frame"), rail = node("div", frame, null, "viewer-texture-tool-rail"); rail.setAttribute("role", "toolbar"); rail.setAttribute("aria-label", t("Texture tools"));
      var icons = { "select-uv-island": "M3 4h7l2 4 7 1 2 8-6 4-5-4-7 1z M10 4v13 M3 10l16-1 M10 17l9-8", "select-uv-face": "M4 20 11 3l10 17z M4 20l11-9", "select-rectangle": "M3 8V3h5 M16 3h5v5 M21 16v5h-5 M8 21H3v-5", "select-lasso": "M7 18c-8-3-5-13 4-14 10-1 15 9 7 13-4 2-11 3-11 0 0-4 8-3 7 1-1 4-4 4-5 3", "select-wand": "m4 20 12-12 M12 4l1 3 M17 3l-1 3 M21 7l-3 1 M20 12l-3-1 M7 4v4 M5 6h4", "select-brush": "M5 9V5h4 M15 5h4v4 M19 15v4h-4 M9 19H5v-4 M9 12h6 M12 9v6", "brush": "m9 14 9-11 3 3-11 9 M10 15c2 6-4 7-7 6 3-1 0-6 4-6z", "eraser": "m3 15 10-11 8 7-10 10H8z M8 10l8 7 M11 21h10", "fill": "m4 12 8-8 8 8-8 8z M9 2l7 7 M3 22h18 M21 16c-3 4-3 5 0 5s3-1 0-5", "move": "M12 3v18 M3 12h18 M8 7l4-4 4 4 M8 17l4 4 4-4 M7 8l-4 4 4 4 M17 8l4 4-4 4", "picker": "m4 16 11-11 4 4L8 20H4z M13 3l8 8 M17 3l4 4", "pan": "M5 13V9c0-2 3-2 3 0V5c0-2 3-2 3 0v5-7c0-2 3-2 3 0v7-5c0-2 3-2 3 0v8l2-3c2-2 4 0 2 3l-4 7H9l-6-7c-1-2 1-3 2 0z", "line": "M4 20 20 4", "rectangle": "M4 4h16v16H4z", "ellipse": "M21 12a9 7 0 1 1-18 0 9 7 0 1 1 18 0" };
      var names = { "select-uv-island": "UV island", "select-uv-face": "UV face", "select-rectangle": "Rectangle selection", "select-lasso": "Lasso selection", "select-wand": "Magic wand", "select-brush": "Selection brush", "brush": "Brush", "eraser": "Eraser", "fill": "Fill", "move": "Move selected pixels", "picker": "Eyedropper", "pan": "Pan", "line": "Line", "rectangle": "Draw rectangle", "ellipse": "Ellipse" };
      var hints = { "select-uv-island": "Select a UV island joined in the texture.", "select-uv-face": "Select a single UV face.", "select-wand": "Select neighboring pixels of a similar color.", "select-brush": "Paint the selection with a brush.", picker: "Pick a color from the texture.", pan: "Drag to move the canvas view." };
      ["pan", "brush", "eraser", "fill", "picker", "select-rectangle", "select-uv-island", "select-uv-face", "select-lasso", "select-wand", "select-brush", "move", "line", "rectangle", "ellipse"].forEach(function (tool) {
        var b = button(rail, "", function () { setCanvasTool(tool); }); b.className = "viewer-texture-icon-button viewer-texture-svg-button";
        if (hints[tool]) b.dataset.textureHint = hints[tool];
        var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"), path = document.createElementNS("http://www.w3.org/2000/svg", "path"); svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("aria-hidden", "true"); svg.classList.add("viewer-texture-tool-icon"); path.setAttribute("d", icons[tool]); svg.appendChild(path); b.appendChild(svg); node("span", b, names[tool], "viewer-texture-tool-label");
        b.dataset.textureTool = tool; b.setAttribute("aria-label", t(names[tool])); b.setAttribute("aria-pressed", "false"); toolButtons.push({ node: b, tool: tool, name: names[tool], paintOnly: ["brush", "eraser", "fill", "move", "line", "rectangle", "ellipse"].indexOf(tool) >= 0 });
        if (tool === "pan") { b.id = "viewer-texture-pan"; views.insertBefore(b, viewOptions); }
      });
      move(frame, [canvasHost]);
      var floatingBar = node("div", stage, null, "viewer-texture-floating-actions"); floatingBar.hidden = true; move(floatingBar, [clipboardButtons.commit, clipboardButtons.cancel, floatingHint]);
      var sizeHandle = node("div", stage, null, "viewer-texture-canvas-resizer"); sizeHandle.id = "viewer-texture-canvas-resizer"; sizeHandle.tabIndex = 0; sizeHandle.setAttribute("role", "separator"); sizeHandle.setAttribute("aria-orientation", "horizontal"); sizeHandle.setAttribute("aria-label", t("Resize texture canvas"));
      var dockHandle = node("div", workbench, null, "viewer-texture-inspector-resizer"); dockHandle.id = "viewer-texture-inspector-resizer"; dockHandle.tabIndex = 0; dockHandle.setAttribute("role", "separator"); dockHandle.setAttribute("aria-orientation", "vertical"); dockHandle.setAttribute("aria-label", t("Resize tool settings"));
      var inspector = node("details", workbench, null, "viewer-texture-inspector"); inspector.id = "viewer-texture-inspector"; inspector.open = true; node("summary", inspector, "Color and layers");
      var properties = node("div", inspector, null, "viewer-texture-properties"); move(properties, [colorPanel, skinPanel, paintPanel, blushPanel, adjustmentActions]);
      paintPanel.insertBefore(layerPanel, paintPanel.firstChild);
      var brushOptions = node("details", paintPanel, null, "viewer-texture-brush-options");
      node("summary", brushOptions, "Brush options");
      var brushOptionsBody = node("div", brushOptions, null, "viewer-texture-brush-fields");
      move(brushOptionsBody, [paintHex.parentNode, paintAlpha.parentNode, softness.field.parentNode, filled.parentNode]);
      var navigator = node("details", paintPanel, null, "viewer-texture-navigator");
      node("summary", navigator, "Texture navigator");
      paintPanel.insertBefore(navigator, layerPanel);
      var navigatorButton = button(navigator, "", function (event) { if (event.detail) panFromNavigator(event); else positionCanvasView(.5, .5); }, "viewer-texture-navigator-preview");
      navigatorButton.className = "viewer-texture-navigator-preview viewer-texture-checkerboard";
      navigatorButton.setAttribute("aria-label", t("Reposition the canvas view"));
      var navigatorCanvas = node("canvas", navigatorButton); navigatorCanvas.width = 216; navigatorCanvas.height = 108;
      var navigatorWindow = node("span", navigatorButton, null, "viewer-texture-navigator-window");
      navigatorCanvas.setAttribute("aria-hidden", "true"); navigatorWindow.setAttribute("aria-hidden", "true");
      var navigatorActions = node("div", navigator, null, "viewer-texture-actions");
      button(navigatorActions, "Fit", function () { if (active && active.engine) active.engine.fit(); }).dataset.textureHint = "Fit the whole texture in the canvas.";
      button(navigatorActions, "100%", function () { zoomAtCenter(1); }, "viewer-texture-zoom-actual-size").dataset.textureHint = "Show texture at actual size.";
      [["add", "+"], ["duplicate", "⧉"], ["remove", "−"], ["up", "↑"], ["down", "↓"], ["merge", "⇩"]].forEach(function (row) { compact(layerButtons[row[0]], row[1]); });
      var modelOptions = node("details", properties, null, "viewer-texture-model-options"); node("summary", modelOptions, "Model selection"); move(modelOptions, [sceneSelect.parentNode]);
      var help = node("details", properties, null, "viewer-texture-help"); node("summary", help, "Help");
      Array.from(paintPanel.querySelectorAll("p.viewer-texture-hint")).forEach(function (item) { help.appendChild(item); });
      Array.from(content.children).forEach(function (item) { if (item.classList.contains("viewer-texture-hint") && item !== savedFile && item !== savedProjectFile && item !== faceNote && item !== readonlyNote) help.appendChild(item); });
      var colorActions = node("div", stage, null, "viewer-texture-color-actions"); move(colorActions, [showSelection.parentNode, applyButton, cancelButton, compare.parentNode]);
      var statusBar = node("div", content, null, "viewer-texture-status-bar"); move(statusBar, [information, status]);
      var feedback = node("div", content, null, "viewer-texture-feedback");
      move(feedback, [statusBar, readonlyNote, faceNote, savedFile, savedProjectFile]);
      move(content, [header, workbench, feedback]);
      sceneRow.remove();
      workspace = { header: header, fileMenu: fileMenu, workbench: workbench, stage: stage, frame: frame, rail: rail, inspector: inspector, properties: properties, quick: quick,
        brushOptions: brushOptions, brushOptionsButton: brushOptionsButton, navigator: navigator, navigatorButton: navigatorButton, navigatorCanvas: navigatorCanvas, navigatorWindow: navigatorWindow,
        colorActions: colorActions, viewMenuBody: viewMenuBody, resizer: sizeHandle, dockResizer: dockHandle, settingsButton: settingsButton, floatingBar: floatingBar };
      section.classList.add("viewer-texture-inspector-open");
      applyWorkspaceSize();
      listen(inspector, "toggle", function () { section.classList.toggle("viewer-texture-inspector-open", inspector.open); settingsButton.setAttribute("aria-expanded", String(inspector.open)); scheduleWorkspacePreview(); });
      listen(navigator, "toggle", scheduleWorkspacePreview);
      listen(section, "toggle", scheduleWorkspacePreview);
      if (global.ResizeObserver) {
        var previewObserver = new global.ResizeObserver(scheduleWorkspacePreview);
        previewObserver.observe(canvasHost);
        listeners.push(function () { previewObserver.disconnect(); });
      }
      var navigatorPointer = null;
      listen(navigatorButton, "pointerdown", function (event) {
        if (event.button !== 0 || !workspace.navigatorBounds) return;
        navigatorPointer = { id: event.pointerId, x: event.clientX, y: event.clientY, dragging: false };
        navigatorButton.setPointerCapture(event.pointerId);
      });
      listen(navigatorButton, "pointermove", function (event) {
        if (!navigatorPointer || event.pointerId !== navigatorPointer.id) return;
        if (navigatorPointer.dragging || Math.hypot(event.clientX - navigatorPointer.x, event.clientY - navigatorPointer.y) > 8) {
          navigatorPointer.dragging = true; panFromNavigator(event);
        }
      });
      listen(navigatorButton, "lostpointercapture", function () { navigatorPointer = null; });
      listen(navigatorButton, "keydown", function (event) {
        var dx = event.key === "ArrowLeft" ? -1 : event.key === "ArrowRight" ? 1 : 0;
        var dy = event.key === "ArrowUp" ? -1 : event.key === "ArrowDown" ? 1 : 0;
        if (!(dx || dy) || !active || !active.engine) return;
        event.preventDefault();
        var view = active.engine.getView(), size = active.canvas.getBoundingClientRect();
        active.engine.setView({ x: view.x - dx * size.width / 8, y: view.y - dy * size.height / 8 });
      });
      bindWorkspaceResize(sizeHandle, "height"); bindWorkspaceResize(dockHandle, "width");
      var menus = [fileMenu, viewOptions, more];
      menus.forEach(function (menu) {
        listen(menu, "toggle", function () { if (menu.open) menus.forEach(function (other) { if (other !== menu && other.open) other.open = false; }); });
        listen(menu, "click", function (event) { var action = event.target.closest && event.target.closest("button"); if (action && !action.disabled && action !== resizeApply) { menu.open = false; if (menu !== fileMenu && active && active.canvas) active.canvas.focus({ preventScroll: true }); } });
        listen(menu, "keydown", function (event) { if (event.key === "Escape" && menu.open) { menu.open = false; menu.querySelector("summary").focus({ preventScroll: true }); event.preventDefault(); event.stopPropagation(); } });
      });
      listen(section, "pointerdown", function (event) { menus.forEach(function (menu) { if (menu.open && !menu.contains(event.target)) menu.open = false; }); });
      listen(section, "keydown", function (event) {
        if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)) return;
        var shortcuts = { b: "brush", e: "eraser", f: "fill", m: "select-rectangle", l: "select-lasso", w: "select-wand", u: event.shiftKey ? "select-uv-face" : "select-uv-island", v: "move", h: "pan", i: "picker" }, tool = shortcuts[String(event.key || "").toLowerCase()];
        if (tool && setCanvasTool(tool)) { event.preventDefault(); event.stopPropagation(); }
      });
    }
    function installTooltips() {
      var tip = node("div", document.body, null, "viewer-texture-tooltip");
      tip.id = "viewer-texture-tooltip"; tip.setAttribute("role", "tooltip"); tip.hidden = true;
      var anchor = null, timer = null, touch = null, suppressedClick = null, mousePress = null;
      function control(target) {
        var item = target && target.closest && target.closest("button, summary, a[href]");
        return item && section.contains(item) ? item : null;
      }
      function hide() {
        global.clearTimeout(timer); timer = null; tip.hidden = true;
        if (anchor) {
          var descriptions = (anchor.getAttribute("aria-describedby") || "").split(/\s+/).filter(function (id) { return id && id !== tip.id; });
          if (descriptions.length) anchor.setAttribute("aria-describedby", descriptions.join(" ")); else anchor.removeAttribute("aria-describedby");
        }
        anchor = null;
      }
      function show(item, preferAbove) {
        if (!item.getClientRects().length) return false;
        var name = item.getAttribute("aria-label") || item.textContent.trim();
        var hint = item.dataset.textureHint ? t(item.dataset.textureHint) : item.dataset.textureDetail;
        if (!name && !hint) return false;
        var parent = document.fullscreenElement || document.webkitFullscreenElement || document.body;
        if (tip.parentNode !== parent) parent.appendChild(tip);
        tip.textContent = hint ? name + (name ? " — " : "") + hint : name;
        tip.style.left = tip.style.top = "0px"; tip.hidden = false;
        var rect = item.getBoundingClientRect(), box = tip.getBoundingClientRect(), view = viewportRect();
        var minX = view.left + 6, minY = view.top + 6;
        var maxX = Math.max(minX, view.left + view.width - box.width - 6);
        var maxY = Math.max(minY, view.top + view.height - box.height - 6);
        var gap = preferAbove ? 12 : 7;
        var above = rect.top - box.height - gap, below = rect.bottom + gap;
        var x = clamp(rect.left + (rect.width - box.width) / 2, minX, maxX);
        var y = preferAbove && above >= minY || below > maxY ? clamp(above, minY, maxY) : below;
        if (preferAbove && above < minY) {
          var side = rect.right + gap <= maxX ? rect.right + gap : rect.left - gap - box.width;
          if (side >= minX && side <= maxX) {
            x = side;
            y = clamp(rect.top + (rect.height - box.height) / 2, minY, maxY);
          }
        }
        var scale = box.width / tip.offsetWidth || 1;
        tip.style.left = (x - box.left) / scale + "px"; tip.style.top = (y - box.top) / scale + "px";
        var describedBy = item.getAttribute("aria-describedby");
        if (hint) item.setAttribute("aria-describedby", describedBy ? describedBy + " " + tip.id : tip.id);
        anchor = item; return true;
      }
      function delay(item) { hide(); timer = global.setTimeout(function () { show(item); }, 450); }
      listen(section, "pointerover", function (event) {
        if (event.pointerType === "touch" || event.buttons || mousePress) return;
        var item = control(event.target); if (item && item !== control(event.relatedTarget)) delay(item);
      });
      listen(section, "pointerout", function (event) {
        if (event.pointerType !== "touch" && control(event.target) !== control(event.relatedTarget)) hide();
      });
      listen(section, "focusin", function (event) { var item = control(event.target); if (item && item.matches(":focus-visible")) delay(item); });
      listen(section, "focusout", function () { if (!touch && !suppressedClick) hide(); });
      listen(document, "pointerdown", function (event) {
        hide(); touch = null; suppressedClick = null;
        mousePress = event.pointerType === "touch" ? null : { x: event.clientX, y: event.clientY };
        var item = event.pointerType === "touch" && event.isPrimary !== false && control(event.target);
        if (!item) return;
        touch = { id: event.pointerId, x: event.clientX, y: event.clientY };
        timer = global.setTimeout(function () { if (show(item, true)) suppressedClick = item; }, 500);
      }, true);
      listen(document, "pointermove", function (event) {
        if (touch && touch.id === event.pointerId && Math.hypot(event.clientX - touch.x, event.clientY - touch.y) > 10) { touch = null; hide(); }
        // Opening a panel can put a different button under a stationary cursor.
        if (mousePress && event.pointerType !== "touch" && !event.buttons && (event.clientX !== mousePress.x || event.clientY !== mousePress.y)) {
          mousePress = null;
          var item = control(event.target); if (item) delay(item);
        }
      }, true);
      function endTouch(event) {
        if (!touch || touch.id !== event.pointerId) return;
        touch = null; global.clearTimeout(timer);
        if (!tip.hidden) timer = global.setTimeout(function () { suppressedClick = null; hide(); }, 2200);
      }
      listen(document, "pointerup", endTouch, true);
      listen(document, "pointercancel", endTouch, true);
      listen(section, "contextmenu", function (event) { if ((touch || event.pointerType === "touch") && control(event.target)) event.preventDefault(); }, true);
      listen(section, "click", function (event) {
        if (event.detail && suppressedClick && control(event.target) === suppressedClick) { suppressedClick = null; event.preventDefault(); event.stopImmediatePropagation(); }
      }, true);
      listen(document, "keydown", function (event) {
        if (event.key === "Escape" && !tip.hidden) { hide(); event.preventDefault(); }
      }, true);
      listen(document, "scroll", hide, true); listen(global, "resize", hide); listen(global, "elichika-viewport-change", hide); listen(global, "blur", hide);
      listen(section, "toggle", hide);
      listeners.push(function () { hide(); tip.remove(); });
      return hide;
    }
    function openBrushOptions() {
      workspace.inspector.open = workspace.brushOptions.open = true;
      global.requestAnimationFrame(function () {
        if (disposed || !workspace.inspector.open || activeTab !== "paint") return;
        var box = workspace.properties.getBoundingClientRect(), heading = workspace.brushOptions.querySelector("summary");
        if (heading.getBoundingClientRect().top < box.top || workspace.brushOptions.getBoundingClientRect().bottom > box.bottom) {
          workspace.properties.scrollTop += heading.getBoundingClientRect().top - box.top;
        }
        heading.focus({ preventScroll: true });
      });
    }
    function applyWorkspaceSize() {
      var height = clamp(+workspacePreferences.canvasHeight || 360, 220, 1200), width = clamp(+workspacePreferences.inspectorWidth || 268, 190, 420);
      section.style.setProperty("--texture-canvas-height", height + "px"); section.style.setProperty("--texture-inspector-width", width + "px");
      if (workspacePreferences.expandedHeight) section.style.setProperty("--texture-editor-height", clamp(+workspacePreferences.expandedHeight, 360, Math.max(360, global.innerHeight - 24)) + "px");
      if (workspace.resizer) workspace.resizer.setAttribute("aria-valuenow", String(Math.round(height)));
      if (workspace.dockResizer) workspace.dockResizer.setAttribute("aria-valuenow", String(Math.round(width)));
    }
    function zoomAtCenter(zoom) {
      if (!active || !active.engine) return;
      var view = active.engine.getView(), size = active.canvas.getBoundingClientRect();
      zoom = clamp(zoom, .025, 128);
      var ratio = zoom / view.zoom;
      active.engine.setView({ zoom: zoom, x: size.width / 2 + (view.x - size.width / 2) * ratio,
        y: size.height / 2 + (view.y - size.height / 2) * ratio });
    }
    function positionCanvasView(u, v) {
      if (!active || !active.engine) return;
      var state = active.engine.getState(), size = active.canvas.getBoundingClientRect();
      active.engine.setView({ x: size.width / 2 - clamp(u, 0, 1) * state.width * state.view.zoom,
        y: size.height / 2 - clamp(v, 0, 1) * state.height * state.view.zoom });
    }
    function panFromNavigator(event) {
      var image = workspace.navigatorBounds, rect = workspace.navigatorCanvas.getBoundingClientRect();
      if (!image || !active || workspace.previewEngine !== active.engine || !rect.width || !rect.height) return;
      positionCanvasView(((event.clientX - rect.left) / rect.width - image.left) / image.width,
        ((event.clientY - rect.top) / rect.height - image.top) / image.height);
    }
    function drawThumbnail(canvas, image) {
      var scale = Math.min(canvas.width / image.width, canvas.height / image.height);
      var width = Math.max(1, Math.round(image.width * scale)), height = Math.max(1, Math.round(image.height * scale));
      var x = Math.floor((canvas.width - width) / 2), y = Math.floor((canvas.height - height) / 2);
      var context = canvas.getContext("2d"), preview = context.createImageData(width, height);
      // Sample the live read-only pixels into a small buffer, including alpha.
      for (var row = 0; row < height; row++) {
        var sourceRow = Math.min(image.height - 1, Math.floor((row + .5) * image.height / height)) * image.width;
        for (var column = 0; column < width; column++) {
          var source = (sourceRow + Math.min(image.width - 1, Math.floor((column + .5) * image.width / width))) * 4;
          var target = (row * width + column) * 4;
          for (var channel = 0; channel < 4; channel++) preview.data[target + channel] = image.data[source + channel];
        }
      }
      context.clearRect(0, 0, canvas.width, canvas.height);
      context.putImageData(preview, x, y);
      return { left: x / canvas.width, top: y / canvas.height, width: width / canvas.width, height: height / canvas.height };
    }
    function scheduleWorkspacePreview() {
      if (previewFrame !== null || disposed || activeTab !== "paint" || !section.open || !workspace.inspector || !workspace.inspector.open) return;
      previewFrame = global.requestAnimationFrame(function () {
        previewFrame = null;
        var engine = active && active.engine;
        if (!engine || !workspace.inspector.open || !section.open || activeTab !== "paint") return;
        var state = engine.getState(), signature = state.revision + ":" + state.projectRevision;
        var thumbs = workspace.layerThumbnails, fresh = workspace.previewEngine !== engine || workspace.previewRevision !== signature;
        if (thumbs && (fresh || workspace.renderedThumbnails !== thumbs)) {
          engine.getProject(false).layers.forEach(function (layer) {
            var canvas = thumbs.get(layer.id);
            if (canvas) drawThumbnail(canvas, layer.image);
          });
          workspace.renderedThumbnails = thumbs;
        }
        if (fresh) workspace.navigatorBounds = null;
        workspace.previewEngine = engine; workspace.previewRevision = signature;
        if (!workspace.navigator.open) return;
        if (!workspace.navigatorBounds) workspace.navigatorBounds = drawThumbnail(workspace.navigatorCanvas, engine.getImage(false));
        var bounds = workspace.navigatorBounds, view = state.view, screen = active.canvas.getBoundingClientRect();
        var left = clamp(-view.x / (state.width * view.zoom), 0, 1), right = clamp((screen.width - view.x) / (state.width * view.zoom), 0, 1);
        var top = clamp(-view.y / (state.height * view.zoom), 0, 1), bottom = clamp((screen.height - view.y) / (state.height * view.zoom), 0, 1);
        var viewportBox = workspace.navigatorWindow;
        viewportBox.hidden = right <= left || bottom <= top;
        viewportBox.style.left = (bounds.left + left * bounds.width) * 100 + "%";
        viewportBox.style.top = (bounds.top + top * bounds.height) * 100 + "%";
        viewportBox.style.width = Math.max(0, right - left) * bounds.width * 100 + "%";
        viewportBox.style.height = Math.max(0, bottom - top) * bounds.height * 100 + "%";
      });
    }
    function saveWorkspaceSize() { try { global.localStorage.setItem("elichika.texture.workspace.v2", JSON.stringify(workspacePreferences)); } catch (_) {} }
    function bindWorkspaceResize(handle, direction) {
      var drag = null;
      function resize(value) { if (direction === "height") { if (expanded) workspacePreferences.expandedHeight = clamp(value + (drag ? drag.chrome : section.getBoundingClientRect().height - workspace.frame.getBoundingClientRect().height), 360, Math.max(360, global.innerHeight - 24)); else workspacePreferences.canvasHeight = clamp(value, 220, 1200); } else workspacePreferences.inspectorWidth = clamp(value, 190, 420); applyWorkspaceSize(); }
      listen(handle, "pointerdown", function (event) { event.preventDefault(); event.stopPropagation(); handle.focus({ preventScroll: true }); drag = { id: event.pointerId, start: direction === "height" ? event.clientY : event.clientX, value: direction === "height" ? workspace.frame.getBoundingClientRect().height : workspace.inspector.getBoundingClientRect().width, chrome: section.getBoundingClientRect().height - workspace.frame.getBoundingClientRect().height }; handle.setPointerCapture(event.pointerId); });
      listen(handle, "pointermove", function (event) { if (drag && drag.id === event.pointerId) resize(drag.value + (direction === "height" ? event.clientY - drag.start : drag.start - event.clientX)); });
      ["pointerup", "pointercancel", "lostpointercapture"].forEach(function (name) { listen(handle, name, function () { if (drag) { drag = null; saveWorkspaceSize(); } }); });
      listen(handle, "keydown", function (event) { var delta = event.key === "ArrowDown" || event.key === "ArrowRight" ? 20 : event.key === "ArrowUp" || event.key === "ArrowLeft" ? -20 : 0; if (delta) { event.preventDefault(); resize((direction === "height" ? expanded ? workspace.frame.getBoundingClientRect().height : +workspacePreferences.canvasHeight || 360 : +workspacePreferences.inspectorWidth || 268) + delta); saveWorkspaceSize(); } });
    }
    function setCanvasTool(tool) {
      var choices = activeTab === "paint" ? paintTool : selectTool;
      if (!Array.from(choices.options).some(function (option) { return option.value === tool; })) { if (activeTab !== "paint") setTab("paint"); choices = paintTool; }
      var option = Array.from(choices.options).filter(function (option) { return option.value === tool; })[0]; if (!option || option.disabled) return false;
      choices.value = tool; cancelPreview(); useSelectionTool(); syncBrush(); return true;
    }
    function refreshToolstrip() {
      if (!workspace.inspector) return;
      var chosen = activeTab === "paint" ? paintTool.value : activeTab === "skin" && samplingSkin() ? null : activeTab === "blush" ? "pan" : selectTool.value;
      var uvAvailable = !!(active && !active.standalone && bindings(active).length), blocked = !active || !active.engine || !canEdit(active) || !!loading || !!pendingRestore;
      selectTool.parentNode.hidden = activeTab === "paint" || activeTab === "blush"; selectionMode.parentNode.hidden = activeTab === "blush"; paintTool.parentNode.hidden = activeTab !== "paint"; colorLabel.hidden = activeTab !== "paint"; compare.parentNode.hidden = activeTab === "paint" || activeTab === "blush";
      workspace.brushOptionsButton.hidden = activeTab !== "paint";
      workspace.brushOptionsButton.disabled = blocked;
      paintHex.disabled = paintColor.disabled = paintAlpha.disabled = filled.disabled = blocked;
      softness.field.disabled = softness.range.disabled = blocked;
      var inspectorLabel = t(activeTab === "paint" ? "Layers" : "Color and layers");
      workspace.settingsButton.setAttribute("aria-label", inspectorLabel);
      workspace.settingsButton.classList.toggle("viewer-texture-layers-toggle", activeTab === "paint");
      showSelection.parentNode.hidden = activeTab === "blush";  // the bake uses no selection
      workspace.floatingBar.hidden = !floating(active);
      toolButtons.forEach(function (item) { var pressed = item.tool === chosen, disabled = blocked || item.tool.indexOf("select-uv-") === 0 && !uvAvailable; item.node.hidden = item.paintOnly && activeTab !== "paint" || activeTab === "blush" && item.tool !== "pan"; if (item.node.disabled !== disabled) item.node.disabled = disabled; if (item.node.getAttribute("aria-pressed") !== String(pressed)) item.node.setAttribute("aria-pressed", String(pressed)); item.node.classList.toggle("active", pressed); });
      [selectTool, paintTool].forEach(function (select) { Array.from(select.options).forEach(function (option) { if (option.value.indexOf("select-uv-") === 0 && option.disabled !== !uvAvailable) option.disabled = !uvAvailable; }); });
      if (workspace.lastTool !== chosen) {
        workspace.lastTool = chosen;
        var selected = toolButtons.filter(function (item) { return item.tool === chosen; })[0], rail = workspace.rail;
        if (selected && !selected.node.hidden && selected.node.parentNode === rail) {
          if (rail.scrollWidth > rail.clientWidth) { if (selected.node.offsetLeft + selected.node.offsetWidth > rail.scrollLeft + rail.clientWidth) rail.scrollLeft = selected.node.offsetLeft + selected.node.offsetWidth - rail.clientWidth; else if (selected.node.offsetLeft < rail.scrollLeft + 46) rail.scrollLeft = Math.max(0, selected.node.offsetLeft - 46); }
          else if (selected.node.offsetTop + selected.node.offsetHeight > rail.scrollTop + rail.clientHeight) rail.scrollTop = selected.node.offsetTop + selected.node.offsetHeight - rail.clientHeight;
        }
      }
    }
    function getOriginalMaterials(mesh) {
      var r = runtime(), controller = r.materialController;
      return controller && controller.getOriginalMaterials ? controller.getOriginalMaterials(mesh) : mesh.userData && mesh.userData.viewerOriginalMaterials || mesh.material;
    }
    function bindings(entry) {
      var r = runtime(), list = []; if (!r.model) return list;
      if (entry.standalone) return list;
      r.model.traverse(function (mesh) {
        if (!mesh.isMesh || mesh.userData && mesh.userData.viewerHelper) return;
        var original = getOriginalMaterials(mesh), materials = Array.isArray(original) ? original : [original];
        materials.forEach(function (material, index) {
          var texture = material && (genericMaps.get(material) || material.map);
          if (texture && texture.userData && same(texture.userData.viewerTexture, entry.record.texture)) list.push({ mesh: mesh, material: material, materialIndex: index, texture: texture });
        });
      }); return list;
    }
    // ``target`` is the catalogue record whose meshes show ``image``: the
    // entry's own texture, or the head texture a recolour texture replaces
    // (the blush tab's 3D preview, showProxy).
    function liveImage(entry, image, target) {
      if (!T || !entry || !image || entry.standalone) return;
      target = target || entry.record;
      // While the face shows a recolour texture preview, the head entry's own
      // pixels wait; clearProxy uploads them again.
      if (target === entry.record && proxyState && proxyState.entry !== entry && same(proxyState.head.texture, entry.record.texture)) return;
      var r = runtime(), matches = bindings({ record: target, standalone: false }), template = matches.length ? matches[0].texture : null, targetKey = key(target.texture);
      if (entry.liveTexture && entry.liveTarget !== targetKey) {
        var previous = entry.liveTexture;
        genericMaps.forEach(function (original, material) { if (material.map === previous) { material.map = original; material.needsUpdate = true; genericMaps.delete(material); } });
        previous.dispose(); entry.liveTexture = null;
      }
      if (!entry.liveTexture) {
        // Never round-trip texture bytes through a premultiplied canvas.
        entry.liveTexture = new T.DataTexture(image.data, image.width, image.height, T.RGBAFormat, T.UnsignedByteType); entry.liveTarget = targetKey;
        if (template) {
          ["wrapS", "wrapT", "minFilter", "magFilter", "anisotropy", "flipY", "encoding", "colorSpace", "mapping", "channel", "rotation", "matrixAutoUpdate"].forEach(function (name) { if (template[name] !== undefined) entry.liveTexture[name] = template[name]; });
          ["offset", "repeat", "center", "matrix"].forEach(function (name) { if (entry.liveTexture[name] && template[name]) entry.liveTexture[name].copy(template[name]); });
        } else { entry.liveTexture.flipY = false; if (T.sRGBEncoding !== undefined) entry.liveTexture.encoding = T.sRGBEncoding; }
        entry.liveTexture.unpackAlignment = 1;
        entry.liveTexture.userData = Object.assign({}, entry.liveTexture.userData, { viewerTexture: Object.assign({}, entry.record.texture) });
        entry.liveTexture.mipmaps = []; entry.liveTexture.generateMipmaps = true;
      }
      entry.liveTexture.userData.viewerTexture = Object.assign({}, entry.record.texture);
      entry.liveTexture.image = { data: image.data, width: image.width, height: image.height }; entry.liveTexture.needsUpdate = true;
      matches.forEach(function (binding) {
        if (!genericMaps.has(binding.material)) genericMaps.set(binding.material, binding.material.map);
        binding.material.map = entry.liveTexture; binding.material.needsUpdate = true;
      });
      if (r.materialController && r.materialController.setTextureOverride) r.materialController.setTextureOverride(target.texture, entry.liveTexture);
      performance.textureUploads++; requestRender();
    }
    function restoreLive(entry, keepTexture) {
      if (!entry) return;
      if (proxyState && proxyState.entry === entry) clearProxy(rebindingModel);
      genericMaps.forEach(function (original, material) { if (material.map === entry.liveTexture) { material.map = original; material.needsUpdate = true; genericMaps.delete(material); } });
      // The head texture's override currently shows a recolour preview.
      var proxied = proxyState && same(proxyState.head.texture, entry.record.texture);
      var r = runtime(); if (!proxied && r.materialController && r.materialController.setTextureOverride) r.materialController.setTextureOverride(entry.record.texture, null);
      if (entry.liveTexture && !keepTexture) { entry.liveTexture.dispose(); entry.liveTexture = null; } requestRender();
    }
    // A recolour (attach) face texture is not on the costume's meshes: the
    // game puts it on the head material it replaces (replaceBindName). While
    // the blush tab edits it, the 3D view shows it there, then restores the
    // head's own texture.
    var proxyState = null;
    function proxyHead(entry) {
      var rule = blushRule(entry); if (!rule || rule.role !== "attach") return null;
      var model = runtime().model || null, cached = entry.proxyHeadCache;
      if (cached && cached.epoch === epoch && cached.model === model) return cached.value;
      var head = catalogue.filter(function (row) { return row.blush && row.blush.role === "head" && row.blush.material === rule.material && row.available !== false; })[0] || null;
      if (head && !bindings({ record: head, standalone: false }).length) head = null;
      entry.proxyHeadCache = { epoch: epoch, model: model, value: head }; return head;
    }
    function attachProxyFor(entry) { return entry && entry === active && activeTab === "blush" && !entry.standalone && entry.engine ? proxyHead(entry) : null; }
    function showProxy(entry, head, image) {
      if (proxyState && (proxyState.entry !== entry || proxyState.head !== head)) clearProxy();
      proxyState = { entry: entry, head: head }; liveImage(entry, image, head);
    }
    function clearProxy(quiet) {
      var state = proxyState; if (!state) return; proxyState = null;
      var texture = state.entry.liveTexture, r = runtime();
      genericMaps.forEach(function (original, material) { if (texture && material.map === texture) { material.map = original; material.needsUpdate = true; genericMaps.delete(material); } });
      if (r.materialController && r.materialController.setTextureOverride) r.materialController.setTextureOverride(state.head.texture, null);
      var head = entries.get(key(state.head.texture)); if (!quiet && head && head.engine) upload(head);
      requestRender();
    }
    function floating(entry) { return entry && entry.engine && entry.engine.getState().floatingSelection || null; }
    function colorImage(entry) { return entry.engine.getActiveImage ? entry.engine.getActiveImage(false) : entry.engine.getImage(false); }
    function layerStamp(entry) { var state = entry.engine.getState(); return [state.activeLayerId || state.activeLayer || "", state.revision, state.projectRevision, state.selectionRevision].join(":"); }
    function replaceImage(entry, image, config) {
      var result = entry.engine.replaceImageData ? entry.engine.replaceImageData(image, config || {}) : entry.engine.applyImageData(image, config || {});
      if (entry === active && compare.checked && entry.engine.setDisplayOverride) entry.engine.setDisplayOverride(entry.original);
      entry.savedProject = null; if (entry.engine.getLayers) entry.initialLayerSignature = JSON.stringify(entry.engine.getLayers()); return result;
    }
    function canRestoreTexture() {
      return !!(active && active.engine && active.original && canEdit(active) && !hasPending());
    }
    function closeTextureRestore() {
      textureRestoreRequest = null; restoreTexturePrompt.hidden = true; restoreTextureButton.setAttribute("aria-expanded", "false");
    }
    function requestTextureRestore() {
      if (!canRestoreTexture()) return;
      textureRestoreRequest = { entry: active, epoch: epoch, stamp: layerStamp(active) };
      restoreTexturePrompt.hidden = false; restoreTextureButton.setAttribute("aria-expanded", "true"); restoreTextureConfirm.focus({ preventScroll: true });
    }
    function confirmTextureRestore() {
      var request = textureRestoreRequest;
      if (!request) return;
      if (request.entry !== active || request.epoch !== epoch || request.stamp !== layerStamp(request.entry)) { closeTextureRestore(); say("The texture changed. Review it before restoring."); return; }
      if (!canRestoreTexture()) return;
      var entry = request.entry, previousKind = entry.kind;
      try {
        entry.kind = activeTab === "blush" ? previousKind : activeTab;
        // The engine keeps the complete prior stack as one undoable operation.
        // Never pass history:false or change the loaded original image. A
        // baked blush is removed in that same undo step.
        var previousBlush = copyBlush(entry.blush);
        replaceImage(entry, entry.original, { label: "Restore original texture", custom: blushStep(entry, previousBlush, null) });
        if (previousBlush) setEntryBlush(entry, null);
        cancelPreview(); closeTextureRestore(); say("Original texture restored. Undo restores your edited layers.");
      } catch (err) { entry.kind = previousKind; say("", err.message); }
      refreshButtons();
    }
    function displayed(entry) {
      if (compare.checked && entry.original) return entry.original;
      if (!entry.engine) return null;
      // The blush tab draws its own bake as the canvas override; bake from the
      // committed layers there so a preview is never baked twice.
      var params = blushParams(entry), image = params && entry === active && activeTab === "blush" ? entry.engine.getImage(false) : entry.engine.getDisplayImage ? entry.engine.getDisplayImage() : entry.preview || entry.engine.getImage(false);
      return params && image ? bakeFor(image, params) : image;
    }
    function upload(entry) {
      if (!entry || !entry.engine || entry.standalone) return;
      if (entry === active) syncBlushCanvas();
      if (proxyState && attachProxyFor(proxyState.entry) !== proxyState.head) clearProxy();
      var head = attachProxyFor(entry);
      if (head) { showProxy(entry, head, displayed(entry)); return; }
      if (compare.checked || !entry.modified && !entry.preview && !entry.strokePreview && !floating(entry) && !blushParams(entry)) restoreLive(entry);
      else liveImage(entry, displayed(entry));
    }
    function removeOverlays() {
      overlays.forEach(function (row) { if (row.mesh.parent) row.mesh.parent.remove(row.mesh); if (row.previewGeometry) row.previewGeometry.dispose(); row.materials.forEach(function (material) { material.dispose(); }); row.textures.forEach(function (texture) { texture.dispose(); }); });
      overlays = []; overlayState = null;
    }
    function syncSelectionDisplay() {
      entries.forEach(function (entry) { if (entry.engine && entry.engine.setSelectionVisible) entry.engine.setSelectionVisible(showSelection.checked); });
      updateOverlay(); updateInformation(); requestRender();
    }
    function hideSelectionForColor() {
      if (!showSelection.checked) return;
      selectionAutoHidden = true; showSelection.checked = false; syncSelectionDisplay();
    }
    function restoreAutomaticSelectionDisplay() {
      if (!selectionAutoHidden) return false;
      selectionAutoHidden = false; showSelection.checked = true; syncSelectionDisplay(); return true;
    }
    function updateOverlay(maskOverride, dirty) {
      if (!active || !active.engine || !T || active.standalone) { removeOverlays(); return; }
      var exactFaces = !maskOverride && !active.modelBrushMask && exactUVFaces(active);
      if (exactFaces && exactFaces.size && uvMoveMenu.open && !uvMoveMenu.classList.contains("panel-setting-hidden")) { showExactOverlay(exactFaces); return; }
      if (!section.open || !showSelection.checked) { removeOverlays(); return; }
      if (exactFaces && exactFaces.size) { showExactOverlay(exactFaces); return; }
      var mask = maskOverride || active.modelBrushMask || active.engine.getMask(), image = active.engine.getImage(false);
      if (!mask || !image || !maskOverride && !active.modelBrushMask && !active.engine.getState().selectedPixels) { removeOverlays(); return; }
      var matches = bindings(active), signature = key(active.record.texture) + ":" + image.width + ":" + image.height + ":" + matches.map(function (b) { return b.mesh.uuid + ":" + b.mesh.geometry.uuid + ":" + b.materialIndex + ":" + b.texture.uuid; }).join(";");
      if (!overlayState || overlayState.signature !== signature) {
        removeOverlays();
        var pixels = new Uint8Array(image.width * image.height * 4);
        for (var rgb = 0; rgb < mask.length; rgb++) { pixels[rgb * 4] = 255; pixels[rgb * 4 + 1] = 190; pixels[rgb * 4 + 2] = 32; }
        overlayState = { signature: signature, pixels: pixels, textures: [] }; dirty = null;
        var groups = new Map(); matches.forEach(function (binding) { if (!groups.has(binding.mesh)) groups.set(binding.mesh, []); groups.get(binding.mesh).push(binding); });
        groups.forEach(function (rows, mesh) {
          var originals = getOriginalMaterials(mesh), array = Array.isArray(originals), count = array ? originals.length : 1, materials = [], textures = [];
          for (var slot = 0; slot < count; slot++) {
            var binding = rows.filter(function (r) { return r.materialIndex === slot; })[0], material;
            if (binding) {
              var texture = new T.DataTexture(pixels, image.width, image.height, T.RGBAFormat, T.UnsignedByteType), template = binding.texture;
              ["wrapS", "wrapT", "flipY", "rotation", "matrixAutoUpdate"].forEach(function (name) { if (template[name] !== undefined) texture[name] = template[name]; });
              ["offset", "repeat", "center", "matrix"].forEach(function (name) { if (texture[name] && template[name]) texture[name].copy(template[name]); });
              texture.mipmaps = []; texture.generateMipmaps = false; texture.minFilter = texture.magFilter = T.LinearFilter; texture.unpackAlignment = 1; textures.push(texture); overlayState.textures.push(texture);
              material = new T.MeshBasicMaterial({ map: texture, skinning: !!mesh.isSkinnedMesh, morphTargets: !!mesh.morphTargetInfluences, transparent: true, alphaTest: .005, depthTest: true, depthWrite: false, side: T.DoubleSide, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2, toneMapped: false });
            } else { material = new T.MeshBasicMaterial(); material.visible = false; }
            materials.push(material);
          }
          var overlay = mesh.isSkinnedMesh ? new T.SkinnedMesh(mesh.geometry, array ? materials : materials[0]) : new T.Mesh(mesh.geometry, array ? materials : materials[0]);
          overlay.userData.viewerHelper = true; overlay.userData.viewerTextureSelection = true; overlay.name = "Texture selection"; overlay.frustumCulled = false; overlay.renderOrder = 980;
          if (mesh.isSkinnedMesh) { overlay.bindMode = mesh.bindMode; overlay.bind(mesh.skeleton, mesh.bindMatrix); }
          overlay.morphTargetInfluences = mesh.morphTargetInfluences; overlay.morphTargetDictionary = mesh.morphTargetDictionary; mesh.add(overlay);
          overlays.push({ mesh: overlay, original: mesh, materials: materials, textures: textures });
        });
      }
      var left = dirty ? dirty.left : 0, right = dirty ? dirty.right : image.width - 1, top = dirty ? dirty.top : 0, bottom = dirty ? dirty.bottom : image.height - 1;
      for (var y = top; y <= bottom; y++) for (var x = left; x <= right; x++) { var index = y * image.width + x; overlayState.pixels[index * 4 + 3] = Math.round(mask[index] * .55); }
      overlayState.textures.forEach(function (texture) { texture.needsUpdate = true; }); performance.maskOverlays++; requestRender();
    }
    function showExactOverlay(faces) {
      if (overlayState && overlayState.exact === faces) return;
      removeOverlays(); overlayState = { exact: faces };
      var selection = new Map();
      faces.forEach(function (row) {
        if (!selection.has(row.mesh)) selection.set(row.mesh, []);
        var data = geometryData(row.mesh);
        if (data && data.triangles[row.face]) selection.get(row.mesh).push.apply(selection.get(row.mesh), data.triangles[row.face]);
      });
      selection.forEach(function (indices, source) {
        if (!indices.length) return;
        var geometry = source.geometry.clone(); geometry.clearGroups(); geometry.setIndex(indices); geometry.setDrawRange(0, indices.length);
        var material = new T.MeshBasicMaterial({ color: 0xffbe20, skinning: !!source.isSkinnedMesh, morphTargets: !!source.morphTargetInfluences,
          transparent: true, opacity: .55, depthWrite: false, side: T.DoubleSide, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2 });
        var mesh = source.isSkinnedMesh ? new T.SkinnedMesh(geometry, material) : new T.Mesh(geometry, material);
        mesh.userData.viewerHelper = mesh.userData.viewerTextureSelection = true;
        mesh.name = "Texture selection"; mesh.frustumCulled = false; mesh.renderOrder = 980;
        if (source.isSkinnedMesh) { mesh.bindMode = source.bindMode; mesh.bind(source.skeleton, source.bindMatrix); }
        mesh.morphTargetInfluences = source.morphTargetInfluences; mesh.morphTargetDictionary = source.morphTargetDictionary;
        source.add(mesh); overlays.push({ mesh: mesh, original: source, previewGeometry: geometry, materials: [material], textures: [] });
      });
      performance.maskOverlays++; requestRender();
    }
    function exactUVFaces(entry) {
      return entry && entry.engine && entry.uvFaces && entry.uvSelectionRevision === entry.engine.getState().selectionRevision ? entry.uvFaces : null;
    }
    function rememberUVFaces(entry, rows, mode, mask) {
      var old = exactUVFaces(entry) || new Map(), picked = new Map();
      rows.forEach(function (row) { picked.set(row.mesh.uuid + ":" + row.face, row); });
      var result = mode === "replace" ? picked : new Map(old);
      if (mode === "add") picked.forEach(function (row, id) { result.set(id, row); });
      if (mode === "subtract") picked.forEach(function (_, id) { result.delete(id); });
      if (mode === "intersect") old.forEach(function (_, id) { if (!picked.has(id)) result.delete(id); });
      entry.engine.selectRegion(mask, mode);
      entry.uvFaces = result;
      entry.uvSelectionRevision = entry.engine.getState().selectionRevision;
      updateOverlay(); refreshButtons();
    }
    function geometryData(mesh) {
      var geometry = mesh.geometry, cached = geometryCache.get(geometry), position = geometry.attributes.position, uv = geometry.attributes.uv, index = geometry.index;
      if (!position || !uv) return null;
      if (cached && cached.position === position && cached.positionVersion === position.version && cached.uv === uv && cached.uvVersion === uv.version && cached.index === index && cached.version === (index && index.version || 0)) return cached;
      var positions = [], uvs = [], triangles = [], skin = [], indices = geometry.attributes.skinIndex, weights = geometry.attributes.skinWeight;
      for (var vertex = 0; vertex < position.count; vertex++) {
        positions.push([position.getX(vertex), position.getY(vertex), position.getZ(vertex)]); uvs.push([uv.getX(vertex), uv.getY(vertex)]);
        if (indices && weights) { var row = []; for (var channel = 0; channel < 4; channel++) row.push([indices.array[vertex * indices.itemSize + channel], weights.array[vertex * weights.itemSize + channel]]); skin.push(row); }
      }
      var count = index ? index.count : position.count;
      for (var offset = 0; offset + 2 < count; offset += 3) triangles.push(index ? [index.getX(offset), index.getX(offset + 1), index.getX(offset + 2)] : [offset, offset + 1, offset + 2]);
      cached = { positions: positions, uvs: uvs, triangles: triangles, skin: skin, graph: null, position: position, positionVersion: position.version, uv: uv, uvVersion: uv.version, index: index, version: index && index.version || 0 }; geometryCache.set(geometry, cached); return cached;
    }
    function edgeGraph(triangles) {
      var edges = new Map(), graph = triangles.map(function () { return []; });
      triangles.forEach(function (triangle, face) { for (var edge = 0; edge < 3; edge++) { var a = triangle[edge], b = triangle[(edge + 1) % 3], k = Math.min(a, b) + ":" + Math.max(a, b), previous = edges.get(k); if (previous === undefined) edges.set(k, face); else { graph[face].push(previous); graph[previous].push(face); } } }); return graph;
    }
    function faceAllowed(geometry, face, materialIndex) {
      var first = face * 3, range = geometry.drawRange || { start: 0, count: Infinity }, groups = geometry.groups || [];
      return first >= range.start && first + 2 < range.start + range.count && (!groups.length || groups.some(function (g) { return (g.materialIndex || 0) === materialIndex && first >= g.start && first + 2 < g.start + g.count; }));
    }
    function uvSelectionData(entry) {
      var matches = bindings(entry), signature = matches.map(function (binding) {
        var g = binding.mesh.geometry, texture = binding.texture; if (texture.matrixAutoUpdate && texture.updateMatrix) texture.updateMatrix();
        return [binding.mesh.uuid, g.uuid, g.index && g.index.version, g.attributes.uv && g.attributes.uv.version, JSON.stringify(g.drawRange), JSON.stringify(g.groups), binding.materialIndex, texture.matrix && texture.matrix.elements.join(","), texture.wrapS, texture.wrapT, texture.flipY].join("|");
      }).join(";");
      if (entry.uvSelectionData && entry.uvSelectionSignature === signature) return entry.uvSelectionData;
      var polygons = [];
      matches.forEach(function (binding) {
        var data = geometryData(binding.mesh); if (!data) return;
        data.triangles.forEach(function (triangle, face) {
          if (!faceAllowed(binding.mesh.geometry, face, binding.materialIndex)) return;
          triangleCopies(binding.texture, triangle.map(function (vertex) { return data.uvs[vertex]; })).forEach(function (points) { polygons.push({ points: points, mesh: binding.mesh, meshId: binding.mesh.uuid, group: binding.materialIndex, face: face }); });
        });
      });
      entry.uvSelectionData = { polygons: polygons, index: global.TextureUVSelection.build(polygons) }; entry.uvSelectionSignature = signature;
      return entry.uvSelectionData;
    }
    function selectUVAt(entry, point, tool, mode) {
      if (entry !== active || !canEdit(entry) || loading || pendingRestore) return false;
      if (entry.standalone || !global.TextureUVSelection || !bindings(entry).length) { say("Open a model texture to select UV regions."); return false; }
      var image = entry.engine.getImage(false), data = uvSelectionData(entry), hits = data.index.hit(point.x / image.width, point.y / image.height, tool), mask = new Uint8Array(image.width * image.height), faces = new Set();
      hits.forEach(function (index) { var polygon = data.polygons[index]; rasterTriangle(mask, image.width, image.height, polygon.points); faces.add(polygon.meshId + ":" + polygon.face); });
      var grow = tool === "select-uv-island" && hits.length ? 1 : 0; if (grow) mask = growMask(mask, image.width, image.height);
      cancelPreview(); entry.lastUVSelection = { mode: tool, polygonCount: hits.length, faceCount: faces.size, grow: grow };
      rememberUVFaces(entry, hits.map(function (index) { return data.polygons[index]; }), mode, mask); return true;
    }
    function drawUV(entry, context, view) {
      if (!showUV.checked || entry !== active || !entry.engine) return;
      var image = entry.engine.getImage(false), matches = bindings(entry); if (!image || !matches.length) return;
      context.save(); context.translate(view.x, view.y); context.scale(view.zoom, view.zoom); context.beginPath(); context.rect(0, 0, image.width, image.height); context.clip();
      context.strokeStyle = global.ViewerUVColor ? global.ViewerUVColor.stroke(.75) : "rgba(230,245,255,.75)"; context.lineWidth = 1 / view.zoom;
      var signature = image.width + ":" + image.height + ":" + matches.map(function (binding) {
        var g = binding.mesh.geometry, texture = binding.texture; if (texture.matrixAutoUpdate && texture.updateMatrix) texture.updateMatrix();
        return [g.uuid, g.index && g.index.version, g.attributes.uv && g.attributes.uv.version, JSON.stringify(g.drawRange), JSON.stringify(g.groups), binding.materialIndex, texture.matrix && texture.matrix.elements.join(","), texture.wrapS, texture.wrapT, texture.flipY].join("|");
      }).join(";");
      if (entry.uvPath && entry.uvPathSignature === signature) { context.stroke(entry.uvPath); context.restore(); return; }
      var path = global.Path2D ? new global.Path2D() : null, drawing = path || context; if (!path) context.beginPath();
      var seen = new Set();
      matches.forEach(function (binding) {
        var data = geometryData(binding.mesh); if (!data) return;
        data.triangles.forEach(function (triangle, face) {
          if (!faceAllowed(binding.mesh.geometry, face, binding.materialIndex)) return;
          triangleCopies(binding.texture, triangle.map(function (vertex) { return data.uvs[vertex]; })).forEach(function (copy) {
            for (var edge = 0; edge < 3; edge++) {
              var a = copy[edge], b = copy[(edge + 1) % 3], signature = a.join(",") + ":" + b.join(","); if (seen.has(signature)) continue; seen.add(signature);
              drawing.moveTo(a[0] * image.width, a[1] * image.height); drawing.lineTo(b[0] * image.width, b[1] * image.height);
            }
          });
        });
      }); if (path) { entry.uvPath = path; entry.uvPathSignature = signature; context.stroke(path); } else context.stroke(); context.restore();
    }
    function layerChanged(entry, state) {
      if (setEditDimensions(entry, state.width, state.height)) {
        entry.seeds = []; entry.exclusions = []; entry.lastUVSelection = null; entry.lastModelSelection = null;
        removeOverlays();
      }
      if (entry.loading || suppressed) return;
      entry.stats = null; entry.featherCache = null; cancelPreview();
      if (entry === active && compare.checked && entry.engine.setDisplayOverride) entry.engine.setDisplayOverride(entry.original);
      if (entry === active) { layerSignature = ""; refreshLayers(); updateTone(); }
      upload(entry); refreshButtons();
    }
    function floatingChanged(entry) {
      if (!entry || entry.loading || suppressed) return;
      entry.strokePreview = !!floating(entry); entry.needsLiveUpdate = true;
      if (entry === active) refreshButtons(); requestRender();
    }
    function flushLiveUpdate() {
      var entry = active; if (!entry || !entry.needsLiveUpdate) return;
      var remaining = 100 - (Date.now() - (entry.lastLiveUpdate || 0));
      if (remaining <= 0) { if (entry.liveTimer) global.clearTimeout(entry.liveTimer); entry.liveTimer = null; entry.lastLiveUpdate = Date.now(); entry.needsLiveUpdate = false; upload(entry); }
      else if (!entry.liveTimer) {
        var born = epoch;
        entry.liveTimer = global.setTimeout(function () { entry.liveTimer = null; if (!disposed && born === epoch && entry === active && entry.needsLiveUpdate) requestRender(); }, remaining + 1);
      }
    }
    function refreshLayers() {
      var engine = active && active.engine, rows = engine && engine.getLayers ? engine.getLayers() : [], state = engine && engine.getState(), current = state && (state.activeLayerId || state.activeLayer), blocked = !engine || !canEdit(active) || !!loading || !!pendingRestore || !!floating(active);
      workspace.navigator.hidden = !engine;
      var signature = JSON.stringify([current, blocked, rows]);
      if (signature !== layerSignature || workspace.layerEngine !== engine) {
        var focused = layerList.contains(document.activeElement) ? document.activeElement : null;
        var focusedRow = focused && focused.closest("[data-layer-id]");
        var restoreFocus = null;
        layerSignature = signature; layerList.textContent = "";
        workspace.layerEngine = engine; workspace.layerThumbnails = new Map();
        rows.slice().reverse().forEach(function (row) {
          var item = node("div", layerList, null, "viewer-texture-layer-row"), visible = node("input", item), choose = node("button", item), percent = node("span", item);
          item.setAttribute("role", "listitem"); item.dataset.layerId = row.id; item.classList.toggle("active", row.id === current);
          visible.type = "checkbox"; visible.checked = row.visible !== false; visible.disabled = blocked; visible.setAttribute("aria-label", t("Show layer") + ": " + row.name);
          visible.onchange = function () { layerOperation(function () { return engine.setLayerVisible(row.id, visible.checked); }); };
          choose.type = "button"; choose.setAttribute("aria-pressed", String(row.id === current)); choose.disabled = !!loading || !!floating(active);
          var thumbnail = node("canvas", choose, null, "viewer-texture-layer-thumbnail viewer-texture-checkerboard");
          thumbnail.width = thumbnail.height = 36; thumbnail.setAttribute("aria-hidden", "true");
          workspace.layerThumbnails.set(row.id, thumbnail);
          node("span", choose).textContent = row.name;
          choose.onclick = function () { if (!floating(active)) { cancelPreview(); engine.selectLayer(row.id); refreshLayers(); } };
          percent.textContent = Math.round(row.opacity * 100) + "%";
          if (focusedRow && focusedRow.dataset.layerId === row.id) restoreFocus = focused.tagName === "INPUT" ? visible : choose;
        });
        if (restoreFocus) restoreFocus.focus({ preventScroll: true });
      }
      scheduleWorkspacePreview();
      var selected = rows.filter(function (row) { return row.id === current; })[0], index = rows.indexOf(selected);
      layerName.disabled = layerOpacity.disabled = blocked || !selected;
      if (selected) {
        if (document.activeElement !== layerName) layerName.value = selected.name;
        if (document.activeElement !== layerOpacity) layerOpacity.value = Math.round(selected.opacity * 100);
        layerOpacityValue.textContent = Math.round(selected.opacity * 100) + "%";
      } else { layerName.value = ""; layerOpacityValue.textContent = ""; }
      Object.keys(layerButtons).forEach(function (name) { layerButtons[name].disabled = blocked || !selected || name === "add" && rows.length >= 8 || name === "remove" && rows.length <= 1 || name === "up" && index >= rows.length - 1 || (name === "down" || name === "merge") && index <= 0; });
      var pendingFloat = floating(active);
      clipboardButtons.copy.disabled = !engine || !!loading || !!pendingFloat;
      ["cut", "move"].forEach(function (name) { clipboardButtons[name].disabled = blocked || !state || state.selectionActive && !state.selectedPixels; });
      clipboardButtons.paste.disabled = blocked || !state || state.clipboardAvailable === false;
      clipboardButtons.commit.disabled = clipboardButtons.cancel.disabled = !engine || !pendingFloat || !canEdit(active);
      floatingHint.textContent = pendingFloat ? t("Apply or cancel moved pixels first.") + " (" + Math.round(pendingFloat.x) + ", " + Math.round(pendingFloat.y) + ")" : "";
      projectOpenButton.disabled = !!loading || !!pendingRestore || !!pendingFloat || !!active && !canEdit(active);
      projectSaveButton.disabled = !engine || !!loading || !!pendingRestore || !!pendingFloat || !!(active && active.preview) || !!previewTimer || !!previewJobs;
      exportButton.disabled = projectSaveButton.disabled;
    }
    function layerOperation(operation) {
      if (!active || !active.engine || !canEdit(active) || loading || pendingRestore || floating(active)) return false;
      cancelPreview();
      try { var result = operation(); layerSignature = ""; refreshLayers(); refreshButtons(); return result; }
      catch (err) { say("", err.message); refreshLayers(); return false; }
    }
    async function resizeLayerImage(image, width, height) {
      var query = new URLSearchParams({ sourceWidth: image.width, sourceHeight: image.height, width: width, height: height });
      var controller = new AbortController(); requestControllers.add(controller);
      try {
        var response = await global.fetch("/api/texture/editor/resize?" + query, {
          method: "POST", headers: { "Content-Type": "application/octet-stream" },
          body: image.data, signal: controller.signal
        });
        if (!response.ok) { var failed = await response.json(); throw new Error(failed.error || response.statusText); }
        var data = new Uint8ClampedArray(await response.arrayBuffer());
        if (data.length !== width * height * 4) throw new Error("Local Waifu2x returned an unexpected image size.");
        return { width: width, height: height, data: data };
      } finally { requestControllers.delete(controller); }
    }
    async function resizeActive(width, height, upscale) {
      if (hasPending() || !active || !active.engine || !canEdit(active)) return false;
      var entry = active, state = entry.engine.getState();
      try {
        checkModelSize(width, height, entry.original);
        if (state.width === width && state.height === height) return true;
        ensureLayerBudget(width * height * state.layers.length * 4, entry);
        if (upscale === "waifu2x" && (width < state.width || height < state.height))
          throw new Error("Waifu2x needs a larger texture without shrinking either side.");
      } catch (err) { say("", err.message); return false; }
      if (upscale !== "waifu2x") return layerOperation(function () {
        entry.nextKind = "paint";
        try { entry.engine.resize(width, height); } finally { entry.nextKind = null; }
        return true;
      });
      var born = epoch, stamp = layerStamp(entry), project = entry.engine.getProject(false);
      loading++; say("Upscaling texture with local Waifu2x…"); refreshButtons();
      try {
        for (var layer of project.layers) {
          layer.image = await resizeLayerImage(layer.image, width, height);
          if (born !== epoch || active !== entry || layerStamp(entry) !== stamp || !canEdit(entry)) throw abort();
        }
        project.width = width; project.height = height;
        entry.nextKind = "paint";
        try { entry.engine.restoreProject(project, { label: "Resize texture" }); } finally { entry.nextKind = null; }
        return true;
      } catch (err) {
        if (err.name !== "AbortError") say("", err.message);
        return false;
      } finally { if (born === epoch) { loading--; refreshButtons(); } }
    }
    function updateUVMoveStatus() {
      uvMoveStatus.textContent = [uvMoveMessage, uvMoveError].filter(Boolean).map(t).join(" ");
      uvMoveStatus.classList.toggle("viewer-texture-error", !!uvMoveError);
    }
    function sayUVMove(text, detail) {
      uvMoveMessage = text || ""; uvMoveError = detail || "";
      updateUVMoveStatus();
      say(text, detail);
    }
    function pickUVOnTexture() {
      var tool = uvMoveScene.value === "face" ? "select-uv-face" : "select-uv-island";
      setSceneMode("orbit");
      if (activeTab === "blush") setTab("costume");
      selectionMode.value = uvMoveSelectionMode.value;
      (activeTab === "paint" ? paintTool : selectTool).value = tool;
      section.open = true;
      selectCanvasTool(); syncBrush();
      var target = active && !active.standalone && active.canvas ? active.canvas : textureSelect;
      revealTextureControl(target);
      target.focus({ preventScroll: true });
    }
    async function moveUVSelection() {
      if (uvMoveApply.disabled || !active || !canEdit(active)) return;
      var rows = Array.from(exactUVFaces(active).values()), mesh = rows[0].mesh;
      var mapping = mesh.geometry.userData.viewerMesh || mesh.userData.viewerMesh;
      if (!mapping || !mapping.writable || rows.some(function (row) { return row.mesh !== mesh || row.face < 0 || row.face >= mapping.faceCount; })) {
        sayUVMove("", "Select faces from one original mesh. Use the 3D view to separate overlapping UVs."); return;
      }
      var move = { texture: Object.assign({}, active.record.texture), scale: Number(uvMoveScale.value), upscale: uvMoveUpscale.value,
        faces: rows.map(function (row) { return row.face + mapping.firstFace; }).sort(function (a, b) { return a - b; }) };
      if (move.upscale === "waifu2x") {
        move.preserveEdges = uvMovePreserveEdges.checked;
        move.smoothEdges = move.preserveEdges && uvMoveSmoothEdges.checked;
      }
      var born = epoch, pending, opened;
      try {
        pending = options.saveUVMove(mapping.mesh, move);
        loading++; sayUVMove("Placing the enlarged UVs…"); refreshButtons();
        var reopen;
        try { reopen = await pending; } finally { if (born === epoch) loading--; refreshButtons(); }
        if (born !== epoch) return;
        opened = await reopen();
        if (!opened) return;
        if (!opened.loaded) { sayUVMove("UV copy saved; reopen it from the saved model path.", [opened.path, opened.warning].filter(Boolean).join("\n")); return; }
        await selectTexture(move.texture);
        section.open = true; setTab("paint"); setSceneMode("orbit");
        var target = bindings(active).find(function (row) {
          var saved = row.mesh.geometry.userData.viewerMesh || row.mesh.userData.viewerMesh;
          return saved && same(saved.mesh, mapping.mesh) && saved.submesh === mapping.submesh;
        });
        if (target) selectFaces(target.mesh, rows.map(function (row) { return row.face; }), "replace", target.texture);
        sayUVMove("UV copy opened. Paint on the enlarged area.", opened.warning || "");
      } catch (error) {
        if (born === epoch || opened && opened.loaded) sayUVMove("", error.message);
      }
    }
    function changeLayer(action) {
      return layerOperation(function () {
        var engine = active.engine, state = engine.getState(), id = state.activeLayerId || state.activeLayer, rows = engine.getLayers(), index = rows.findIndex(function (row) { return row.id === id; });
        if (action === "add" || action === "duplicate") ensureLayerBudget(state.width * state.height * 4);
        if (action === "add") return engine.addLayer({ name: t("Layer") + " " + (rows.length + 1) });
        if (action === "duplicate") return engine.duplicateLayer(id);
        if (action === "remove") return engine.removeLayer(id);
        if (action === "up" || action === "down") return engine.moveLayer(id, index + (action === "up" ? 1 : -1));
        if (action === "merge") return engine.mergeLayerDown(id);
        return false;
      });
    }
    function layerBufferBytes(except) {
      var buffers = new Set(), bytes = 0;
      entries.forEach(function (entry) {
        if (entry === except) return;
        var project = entry.engine && entry.engine.getProject ? entry.engine.getProject(false) : entry.savedProject;
        if (project) project.layers.forEach(function (layer) { if (!buffers.has(layer.image.data)) { buffers.add(layer.image.data); bytes += layer.image.data.byteLength; } });
      }); return bytes;
    }
    function ensureLayerBudget(extra, except) {
      var limit = 128 * 1024 * 1024;
      if (layerBufferBytes(except) + extra > limit) evict(true);
      if (layerBufferBytes(except) + extra > limit) throw new Error(t("Layer memory is full. Save layer projects before opening another model."));
    }
    function clipboardAction(method) {
      if (!active || !active.engine || loading || pendingRestore || method !== "copySelection" && !canEdit(active)) return false;
      if (floating(active) && method !== "commitFloating" && method !== "cancelFloating") { say("Apply or cancel moved pixels first."); return false; }
      cancelPreview();
      try {
        var result = active.engine[method]();
        if (floating(active)) { paintTool.value = "move"; selectCanvasTool(); }
        active.strokePreview = !!floating(active); upload(active); refreshButtons();
        if (active.canvas) active.canvas.focus({ preventScroll: true }); return result;
      } catch (err) { say("", err.message); refreshButtons(); return false; }
    }
    function touchEntry(entry) {
      if (!entry || !entry.engine || suppressed || entry.loading) return;
      entry.preview = null; entry.previewMask = null; entry.strokePreview = false; sequence++; entry.encodeGeneration = (entry.encodeGeneration || 0) + 1;
      // A baked blush is a recipe operation on top of these pixels, never part
      // of them: the PNG keeps the unbaked layers so a re-bake never compounds.
      entry.pixelModified = !equalPixels(entry.engine.getImage(false), entry.original); entry.modified = entry.pixelModified || !!entry.blush;
      entry.kind = entry.nextKind || (activeTab === "blush" ? entry.kind : activeTab); entry.nextKind = null; entry.used = Date.now(); entry.encodeError = null;
      upload(entry); changed();
      if (!entry.modified || entry.standalone) { entry.encoding = false; if (!entry.modified) entry.png = null; if (entry.standalone) say("Image changes ready. Use Export PNG to save."); return; }
      encodeEntry(entry);
    }
    function encodeEntry(entry) {
      var generation = entry.encodeGeneration = (entry.encodeGeneration || 0) + 1, born = epoch;
      entry.encoding = true; entry.encodeError = null; refreshButtons(); say("Preparing exact texture pixels…");
      encode(entry.engine.getImage()).then(function (png) {
        if (disposed || born !== epoch || generation !== entry.encodeGeneration) return;
        var notice = entry.notice; entry.notice = null;
        entry.png = png; entry.encoding = false; evict(); say(notice || (entry.blush && !entry.pixelModified ? "Blush applied. Save model edits or a Mod ZIP to export." : "Texture edits ready. Save model edits or a Mod ZIP to export.")); changed();
      }).catch(function (err) { if (born === epoch && generation === entry.encodeGeneration) { entry.encoding = false; entry.encodeError = err.message; say("", err.message); changed(); } });
    }
    function selectionChanged(entry) {
      if (!entry || entry.loading || suppressed) return;
      cancelPreview(); entry.userSelected = true; entry.stats = null; entry.featherCache = null; if (!restoreAutomaticSelectionDisplay()) updateOverlay(); updateInformation(); updateTone(); refreshButtons();
    }
    function canClearSelection() {
      return !!(active && active.engine && !loading && !pointer && !brushStroke && canEdit(active) &&
        (active.hasSelection || active.hasFloatingSelection));
    }
    function clearSelection() {
      if (!canClearSelection()) return false;
      cancelPreview();
      if (active.hasFloatingSelection && active.engine.cancelFloating) active.engine.cancelFloating();
      active.seeds = []; active.exclusions = []; active.lastModelSelection = null; active.lastUVSelection = null;
      active.engine.clearSelection();
      updateOverlay(); refreshButtons(); return true;
    }
    function syncDefaultSelection(entry) {
      if (!entry || !entry.engine || entry.userSelected) return;
      var state = entry.engine.getState(), selectionRequired = activeTab !== "paint";
      // Paint can edit the whole texture before a selection is made. Color
      // adjustments require an explicit selection instead.
      if (state.selectionActive === selectionRequired) return;
      suppressed++;
      try { entry.engine.setMask(selectionRequired ? new Uint8Array(state.width * state.height) : null, { history: false }); }
      finally { suppressed--; }
    }
    function makeEngine(entry, image) {
      var pane = node("div", canvasHost, null, "viewer-texture-canvas-pane"), canvas = node("canvas", pane); canvas.tabIndex = 0; canvas.setAttribute("aria-label", t("Texture"));
      entry.pane = pane; entry.canvas = canvas;
      entry.engine = global.TexturePaintEngine.create({ canvas: canvas, maxHistoryBytes: 64 * 1024 * 1024, maxHistoryEntries: 40,
        zoomOnWheel: function (event) { return expanded || event.ctrlKey || event.metaKey; },
        onChange: function () { touchEntry(entry); }, onSelectionChange: function (event) { entry.hasSelection = !!(event.state.selectionActive && event.state.selectedPixels); selectionChanged(entry); }, onHistoryChange: refreshButtons,
        onLayerChange: function (event) { layerChanged(entry, event.state); }, onFloatingChange: function (event) { entry.hasFloatingSelection = !!event.state.floatingSelection; floatingChanged(entry); },
        onSelectUV: function (point, tool, mode) { return selectUVAt(entry, point, tool, mode); },
        // Each undo step keeps the operations before and after it, so Undo, Redo
        // and steps dropped from the history never mix them up.
        onHistoryRecord: function (label, change) {
          var before = (entry.applied || []).slice(), after = entry.nextApplied ? pixelOperations(entry.nextApplied) : stepOperations(before, label, change);
          entry.applied = after; return { before: before, after: after.slice() };
        },
        onHistoryTravel: function (step, redo) { if (step) entry.applied = (redo ? step.after : step.before).slice(); },
        onPick: function (rgba, point) { if (activeTab === "skin" && (sceneMode === "skin" || sceneMode === "exclude")) seed(entry, point, sceneMode === "exclude"); else { paintColor.value = hex(rgba); paintAlpha.value = Math.round(rgba[3] / 255 * 100); syncBrush(); } },
        onViewChange: updateInformation, onError: function (err) { say("", err.message || String(err)); }, drawOverlay: function (context, view) { drawUV(entry, context, view); } });
      entry.events = [];
      function protect(event) {
        if (entry.engine && entry.engine.setReadOnly) entry.engine.setReadOnly(!canEdit(entry));
        if (event.type === "pointerdown" && canEdit(entry) && entry.engine.getState().tool.indexOf("select-") === 0) restoreAutomaticSelectionDisplay();
      }
      ["pointerdown", "keydown"].forEach(function (name) { canvas.addEventListener(name, protect, true); entry.events.push(function () { canvas.removeEventListener(name, protect, true); }); });
      function liveStroke(event) {
        if (entry !== active || entry.standalone || activeTab !== "paint" || !entry.engine || !canEdit(entry)) return;
        var tool = entry.engine.getState().tool; if (["brush", "eraser", "fill", "line", "rectangle", "ellipse", "move"].indexOf(tool) < 0) return;
        if (event.type === "pointermove" && !event.buttons) return;
        entry.strokePreview = event.type === "pointerdown" || event.type === "pointermove";
        entry.needsLiveUpdate = true; requestRender();
      }
      ["pointerdown", "pointermove", "pointerup", "pointercancel"].forEach(function (name) { canvas.addEventListener(name, liveStroke); entry.events.push(function () { canvas.removeEventListener(name, liveStroke); }); });
      entry.hasSelection = false; entry.hasFloatingSelection = false;
      setEditDimensions(entry, image.width, image.height);
      entry.engine.setImage(image); syncDefaultSelection(entry);
      entry.initialLayerSignature = entry.engine.getLayers ? JSON.stringify(entry.engine.getLayers()) : "";
      if (entry.engine.setSelectionVisible) entry.engine.setSelectionVisible(showSelection.checked); entry.pane.hidden = entry !== active; return entry.engine;
    }
    function destroyEngine(entry) { if (entry.liveTimer) global.clearTimeout(entry.liveTimer); entry.liveTimer = null; (entry.events || []).forEach(function (remove) { remove(); }); entry.events = []; if (entry.engine) entry.engine.destroy(); entry.engine = null; if (entry.pane) entry.pane.remove(); entry.pane = null; entry.canvas = null; }
    function entryBytes(entry) {
      var state = entry.engine && entry.engine.getState(), image = entry.engine && entry.engine.getImage(false), arrays = new Set(), total = 0;
      var project = entry.engine && entry.engine.getProject ? entry.engine.getProject(false) : entry.savedProject;
      var buffers = [entry.original && entry.original.data, image && image.data, entry.preview && entry.preview.data, entry.savedMask, entry.liveTexture && entry.liveTexture.image && entry.liveTexture.image.data, entry.modelBrushMask];
      if (project) project.layers.forEach(function (layer) { buffers.push(layer.image.data); });
      buffers.forEach(function (array) { if (array && !arrays.has(array)) { arrays.add(array); total += array.byteLength; } });
      return total + (state ? state.historyBytes + (state.selectionActive ? state.width * state.height : 0) : 0);
    }
    function evict(force) {
      if (pendingRestore || restoringDocuments) return;
      var loaded = Array.from(entries.values()).filter(function (e) { return e.engine && e !== active && !e.standalone && !e.encoding && !e.loading; }).sort(function (a, b) { return a.used - b.used; });
      var bytes = Array.from(entries.values()).reduce(function (total, entry) { return total + entryBytes(entry); }, 0), budget = 192 * 1024 * 1024;
      // An active maximum-size document can exceed this budget on its own. Keep
      // it usable, and release all inactive engines before retaining more data.
      while (loaded.length && (force || loaded.length > 2 || bytes > budget)) {
        var entry = loaded.shift(); if (entry.modified && !entry.png) continue;
        var before = entryBytes(entry); entry.savedMask = entry.engine.getMask(); entry.savedView = entry.engine.getView();
        if (entry.engine.getProject && JSON.stringify(entry.engine.getLayers()) !== entry.initialLayerSignature) entry.savedProject = entry.engine.getProject(false);
        destroyEngine(entry); entry.original = null; entry.preview = null;
        bytes -= before - entryBytes(entry);
      }
    }
    function load(record) {
      var id = key(record.texture), entry = entries.get(id), born = epoch;
      if (!entry) { entry = { record: record, loading: false, encoding: false, modified: false, kind: "paint", applied: [], png: null, sourceSha256: "", seeds: [], exclusions: [], used: Date.now() }; entries.set(id, entry); }
      if (entry.engine) return Promise.resolve(entry);
      if (entry.promise) return entry.promise;
      entry.loading = true; loading++; say("Loading texture…"); refreshButtons();
      entry.promise = api("/api/viewer/texture/data", { token: currentToken, texture: record.texture }).then(function (data) {
        if (disposed || born !== epoch) throw abort();
        entry.sourceSha256 = data.sourceSha256; var image = exact(data); entry.original = copyImage(image); makeEngine(entry, image);
        if (entry.savedProject && entry.engine.restoreProject) { suppressed++; try { entry.engine.restoreProject(entry.savedProject, { history: false }); entry.savedProject = null; } finally { suppressed--; } return; }
        if (entry.png) return decodePatch(entry, entry.png).then(function (restored) { if (born !== epoch) throw abort(); suppressed++; try { replaceImage(entry, restored, { label: "Restore texture", history: false }); } finally { suppressed--; } });
      }).then(function () {
        if (born !== epoch) throw abort();
        if (entry.savedMask) { suppressed++; entry.engine.setMask(entry.savedMask); suppressed--; entry.savedMask = null; }
        entry.loading = false; entry.promise = null; entry.used = Date.now(); if (entry === active) { entry.pane.hidden = false; syncBrush(); selectCanvasTool(); if (entry.savedView) { entry.engine.setView(entry.savedView); entry.savedView = null; } else entry.engine.fit(); upload(entry); updateOverlay(); }
        evict(); return entry;
      }).catch(function (err) { entry.loading = false; entry.promise = null; if (err.name !== "AbortError" && born === epoch) say("", err.message); throw err; }).finally(function () { if (born === epoch) loading = Math.max(0, loading - 1); refreshButtons(); });
      return entry.promise;
    }
    function abort() { var err = new Error("Texture request was replaced."); err.name = "AbortError"; return err; }
    function selectTexture(identity) {
      if (floating(active) && !same(active.record.texture, identity)) { textureSelect.value = key(active.record.texture); say("Apply or cancel moved pixels first."); return Promise.reject(new Error(t("Apply or cancel moved pixels first."))); }
      var record = catalogue.filter(function (r) { return same(r.texture, identity); })[0]; if (!record || record.available === false) return Promise.reject(new Error(record && record.reason || "Choose an editable texture."));
      cancelPreview(); if (compare.checked && active && active.engine) { compare.checked = false; if (active.engine.setDisplayOverride) active.engine.setDisplayOverride(null); else active.engine.setPreviewImage(active.preview); upload(active); }
      if (active && active.pane) active.pane.hidden = true;
      active = entries.get(key(identity)) || { record: record, loading: false, encoding: false, modified: false, kind: "paint", applied: [], png: null, sourceSha256: "", seeds: [], exclusions: [], used: Date.now() };
      entries.set(key(identity), active); textureSelect.value = key(identity); removeOverlays(); var selected = active;
      return load(record).then(function (entry) {
        if (entry !== active) { if (entry.pane) entry.pane.hidden = true; return entry; }
        entry.pane.hidden = false;
        syncDefaultSelection(entry);
        if (activeTab === "blush") { initBlushChoice(entry); upload(entry); sayBlushHint(entry); }
        else say("Choose faces or a texture region before applying color.");
        updateInformation(); updateTone(); refreshButtons(); return entry;
      });
    }
    function syncBrush() {
      if (document.activeElement !== paintHex) paintHex.value = paintColor.value.toUpperCase();
      if (sceneMode === "brush") modelCursor.hidden = true;
      if (!active || !active.engine) return;
      var rgb = [1, 3, 5].map(function (start) { return parseInt(paintColor.value.slice(start, start + 2), 16); }); rgb.push(Math.round(clamp(+paintAlpha.value || 0, 0, 100) * 2.55));
      active.engine.setBrush({ size: brushSize.value(), opacity: opacity.value() / 100, softness: softness.value() / 100, color: rgb, tolerance: Math.round(tolerance.value() * 255), contiguous: connected.checked, fill: filled.checked });
      active.engine.setSelectionMode(selectionMode.value);
    }
    function samplingSkin() { return sceneMode === "skin" || sceneMode === "exclude"; }
    function useSelectionTool() {
      if (activeTab === "skin" && samplingSkin()) setSceneMode("orbit"); else selectCanvasTool();
    }
    function selectCanvasTool() { if (active && active.engine) active.engine.setTool(activeTab === "paint" ? paintTool.value : activeTab === "blush" ? "pan" : activeTab === "skin" && samplingSkin() ? "picker" : selectTool.value); refreshToolstrip(); }
    function revealTextureControl(element) {
      if (global.ModelViewer && global.ModelViewer.revealControl) global.ModelViewer.revealControl(element);
      else element.scrollIntoView({ block: "nearest" });
    }
    function setTab(tab) {
      if (["costume", "skin", "paint", "blush"].indexOf(tab) < 0) return;
      if (floating(active) && tab !== activeTab) { say("Apply or cancel moved pixels first."); return; }
      if ((tab === "paint" || tab === "blush") && compare.checked) { compare.checked = false; if (active && active.engine && active.engine.setDisplayOverride) active.engine.setDisplayOverride(null); }
      var entering = tab === "blush" && activeTab !== "blush";
      // Choosing the blush tab again keeps its preview (it is the tab's state).
      if (tab !== "blush" || entering) cancelPreview();
      activeTab = tab; colorPanel.hidden = tab !== "costume"; skinPanel.hidden = tab !== "skin"; paintPanel.hidden = tab !== "paint"; blushPanel.hidden = tab !== "blush"; applyButton.hidden = tab === "paint" || tab === "blush"; cancelButton.hidden = tab === "paint";
      if (entering) {
        initBlushChoice(active); if (workspace.inspector) workspace.inspector.open = true;
        // The panel sits at the top of the settings column: show the column
        // from its top (status, levels and Apply) and bring it into view.
        var column = workspace.properties && workspace.properties.contains(blushPanel) ? workspace.properties : blushPanel;
        if (column !== blushPanel) column.scrollTop = 0;
        if (section.open) revealTextureControl(column);
      }
      if (tab === "blush") focusBlushTexture();
      if (active) upload(active); else syncBlushCanvas();
      if (tab !== "skin" && samplingSkin()) setSceneMode("orbit");
      targetColorRow.hidden = colorMode.value !== "colorize";
      Object.keys(tabButtons).forEach(function (name) { tabButtons[name].setAttribute("aria-selected", String(name === tab)); tabButtons[name].classList.toggle("active", name === tab); });
      syncDefaultSelection(active); updateOverlay();
      selectCanvasTool(); syncBrush(); updateInformation(); updateTone(); refreshButtons();
    }
    function setSceneMode(mode, fromUVMove) {
      if (["orbit", "brush", "face", "uv-island", "connected", "skin", "exclude"].indexOf(mode) < 0) return sceneMode;
      var pickingUV = fromUVMove === true && (mode === "face" || mode === "uv-island");
      if (mode !== sceneMode || pickingUV !== uvMovePicking) releaseModelPointer();
      if (brushStroke) cancelModelBrush();
      uvMovePicking = pickingUV; sceneMode = mode;
      sceneSelect.value = pickingUV ? "orbit" : mode;
      uvMoveScene.value = pickingUV ? mode : "orbit";
      modelCursor.hidden = true;
      skinSampleButton.setAttribute("aria-pressed", String(mode === "skin"));
      excludeSampleButton.setAttribute("aria-pressed", String(mode === "exclude"));
      if (options.onSceneModeChange) options.onSceneModeChange(mode);
      selectCanvasTool(); requestRender(); return mode;
    }
    function meanLightness(entry) {
      var state = entry.engine.getState(), signature = layerStamp(entry);
      if (entry.stats && entry.stats.signature === signature) return entry.stats.lightness;
      var image = colorImage(entry), mask = entry.engine.getMask(), sum = [0, 0, 0], total = 0;
      for (var index = 0; index < image.width * image.height; index++) {
        var weight = (mask ? mask[index] / 255 : 1) * image.data[index * 4 + 3] / 255; if (!weight) continue;
        total += weight; for (var channel = 0; channel < 3; channel++) sum[channel] += image.data[index * 4 + channel] * weight;
      }
      var value = total ? math.rgbToOklch(sum.map(function (n) { return n / total; }))[0] : .5; entry.stats = { signature: signature, lightness: value }; return value;
    }
    function adjustment(entry) {
      if (activeTab === "skin") return { source: sourceTone.value, target: targetTone.value, strength: skinStrength.value() / 100, fine: { lightness: skinL.value() / 100, chroma: skinC.value() / 100, hue: skinH.value() } };
      var value = { mode: colorMode.value, lightness: colorL.value() / 100, chroma: colorC.value() / 100, hue: colorH.value(), strength: colorStrength.value() / 100 };
      if (value.mode === "colorize") {
        value.color = targetColor.value; value.preserveLightness = true;
        var rgb = [1, 3, 5].map(function (start) { return parseInt(targetColor.value.slice(start, start + 2), 16); });
        value.lightness = clamp(value.lightness + math.rgbToOklch(rgb)[0] - meanLightness(entry), -1, 1);
      }
      return value;
    }
    function validSelection(entry) { var state = entry && entry.engine && entry.engine.getState(); return !!(state && state.selectionActive && state.selectedPixels); }
    function incompleteAdjustment() {
      var fields = activeTab === "skin" ? [skinL, skinC, skinH, skinStrength, feather] : activeTab === "costume" ? [colorL, colorC, colorH, colorStrength] : [];
      for (var i = 0; i < fields.length; i++) { var field = fields[i].field; if (!field.value.trim() || field.validity && field.validity.badInput || !isFinite(Number(field.value))) return field; }
      return null;
    }
    function schedulePreview() {
      if (!canEdit(active)) return;
      if (previewTimer) global.clearTimeout(previewTimer); sequence++;
      if (activeTab === "paint") return;
      if (incompleteAdjustment()) { previewTimer = null; refreshButtons(); return; }
      if (validSelection(active)) hideSelectionForColor();
      previewTimer = global.setTimeout(function () { previewTimer = null; preparePreview(true); }, 100); refreshButtons();
    }
    function preparePreview(keepSelectionDisplay) {
      if (!canEdit(active)) return Promise.resolve(false);
      if (previewTimer) global.clearTimeout(previewTimer); previewTimer = null;
      if (loading || pendingRestore || floating(active)) return Promise.resolve(false);
      if (incompleteAdjustment()) return Promise.resolve(false);
      var entry = active; if (!entry || !entry.engine || !validSelection(entry)) { say(activeTab === "skin" ? "Skin changes require an explicit selection." : "Choose faces or a texture region before applying color."); refreshButtons(); return Promise.resolve(false); }
      if (!keepSelectionDisplay) hideSelectionForColor();
      var born = epoch, serial = ++sequence, tab = activeTab, stamp = layerStamp(entry), image = colorImage(entry), mask = entry.engine.getMask(), optionsValue = adjustment(entry);
      if (tab === "skin" && feather.value()) {
        var signature = entry.engine.getState().selectionRevision + ":" + feather.value();
        if (!entry.featherCache || entry.featherCache.signature !== signature) entry.featherCache = { signature: signature, mask: math.featherMask(mask, image.width, image.height, feather.value()) };
        mask = entry.featherCache.mask;
      }
      previewJobs++; performance.previewsStarted++; say("Preparing color preview…"); refreshButtons();
      var promise = processor ? processor.process(tab === "skin" ? "skin" : "adjust", image.data, image.width, image.height, mask, optionsValue) : Promise.resolve().then(function () { return (tab === "skin" ? math.skinRGBA : math.adjustRGBA)(image.data, image.width, image.height, mask, optionsValue); });
      return promise.then(function (rgba) {
        if (disposed || born !== epoch || serial !== sequence || entry !== active || tab !== activeTab || stamp !== layerStamp(entry) || floating(entry)) { performance.previewsDiscarded++; return false; }
        entry.preview = { width: image.width, height: image.height, data: rgba }; entry.previewKind = tab; entry.previewStamp = stamp; entry.engine.setPreviewImage(entry.preview); upload(entry); say("Preview ready. Apply to keep this change."); return true;
      }).catch(function (err) {
        if (err.name !== "AbortError" && born === epoch && serial === sequence) { entry.preview = null; entry.engine.setPreviewImage(null); upload(entry); say("", err.message); }
        return false;
      }).finally(function () { if (born === epoch) previewJobs = Math.max(0, previewJobs - 1); refreshButtons(); });
    }
    function cancelPreview() {
      sequence++; if (previewTimer) global.clearTimeout(previewTimer); previewTimer = null;
      if (blushPending || blushBefore) { blushPending = false; blushBefore = false; settleBlushChoice(); if (active) upload(active); }
      entries.forEach(function (entry) { entry.previewStamp = null; if (entry.preview) { entry.preview = null; if (entry.engine) entry.engine.setPreviewImage(null); upload(entry); } }); refreshButtons();
    }
    function applyPreview() {
      if (!active || !active.engine || !canEdit(active) || floating(active)) return Promise.resolve(false);
      var incomplete = incompleteAdjustment();
      if (incomplete) { say("Complete the number before applying color."); incomplete.focus(); if (incomplete.reportValidity) incomplete.reportValidity(); return Promise.resolve(false); }
      var entry = active;
      if (previewTimer || previewJobs) { if (previewTimer) global.clearTimeout(previewTimer); previewTimer = null; entry.preview = null; entry.engine.setPreviewImage(null); return preparePreview().then(function (ready) { return ready && applyPreview(); }); }
      if (!entry.preview) return preparePreview().then(function (ready) { return ready && applyPreview(); });
      if (entry.previewStamp && entry.previewStamp !== layerStamp(entry)) { cancelPreview(); return Promise.resolve(false); }
      sequence++; if (previewTimer) global.clearTimeout(previewTimer); previewTimer = null;
      var image = entry.preview; entry.preview = null; entry.nextKind = entry.previewKind || activeTab; entry.engine.setPreviewImage(null);
      try { entry.engine.applyImageData(image, { label: activeTab === "skin" ? "Skin tone" : "OKLCH color" }); }
      catch (err) { entry.nextKind = null; entry.preview = image; entry.engine.setPreviewImage(image); upload(entry); say("", err.message); refreshButtons(); return Promise.resolve(false); }
      entry.nextKind = null; colorL.set(0); colorC.set(100); colorH.set(0); skinL.set(0); skinC.set(100); skinH.set(0);
      // An identity adjustment produces no engine change event; still release
      // its pending preview and restore the ordinary material/save state.
      upload(entry); refreshButtons(); return Promise.resolve(true);
    }
    function seed(entry, point, exclude) {
      if (!entry || !entry.engine || !canEdit(entry)) return Promise.resolve(false);
      cancelPreview(); var image = colorImage(entry), seedPoint = [clamp(Math.floor(point.x), 0, image.width - 1), clamp(Math.floor(point.y), 0, image.height - 1)];
      (exclude ? entry.exclusions : entry.seeds).push(seedPoint); return growSelection(entry);
    }
    function growSelection(entry) {
      if (!canEdit(entry)) return Promise.resolve(false);
      if (!entry.seeds.length || !entry.engine) return Promise.resolve(false);
      var born = epoch, serial = ++sequence, stamp = layerStamp(entry), image = colorImage(entry), gate = sampleGate.checked ? entry.engine.getMask() : null;
      var opts = { seeds: entry.seeds.slice(), tolerance: tolerance.value(), connected: connected.checked, excludeSeeds: entry.exclusions.slice() };
      previewJobs++; refreshButtons(); var promise = processor ? processor.process("grow", image.data, image.width, image.height, gate, opts) : Promise.resolve(math.growMask(image.data, image.width, image.height, opts.seeds, Object.assign({}, opts, { gate: gate })));
      return promise.then(function (mask) { if (disposed || born !== epoch || serial !== sequence || entry !== active || stamp !== layerStamp(entry) || floating(entry)) return false; entry.engine.setMask(mask); return true; }).catch(function (err) { if (err.name !== "AbortError" && born === epoch) say("", err.message); return false; }).finally(function () { if (born === epoch) previewJobs = Math.max(0, previewJobs - 1); refreshButtons(); });
    }
    function updateTone() {
      if (activeTab !== "skin") return;
      var reference = math.referenceSkinMean, source = reference[sourceTone.value], target = reference[targetTone.value];
      toneEstimate.hidden = !!source || !validSelection(active);
      if (!toneEstimate.hidden) {
        try {
          var stamp = layerStamp(active);
          if (!active.toneEstimate || active.toneEstimate.stamp !== stamp) {
            var image = colorImage(active);
            active.toneEstimate = { stamp: stamp, result: math.analyzeToneFromMask(image.data, image.width, image.height, active.engine.getMask()) };
          }
          var result = active.toneEstimate.result, tone = tones.find(function (pair) { return pair[0] === result.tone; });
          source = result.meanRGB;
          toneEstimate.textContent = t("Estimated source") + " · " + t(tone[1]) + " · " + Math.round(result.confidence * 100) + "%";
        } catch (err) { toneEstimate.textContent = t(err.message); }
      }
      sourceToneSwatch.style.backgroundColor = source ? hex(source) : "";
      targetToneSwatch.style.backgroundColor = target ? hex(target) : "";
    }
    function updateInformation() {
      scheduleWorkspacePreview();
      var faceToggle = document.getElementById("viewer-mod-include-face");
      faceNote.hidden = !(active && active.record.automaticFace && faceToggle && !faceToggle.checked);
      if (!active || !active.engine) { information.textContent = ""; return; }
      var state = active.engine.getState(); information.textContent = state.width + " × " + state.height + " · " + t("Selected pixels") + ": " + (state.selectionActive ? state.selectedPixels.toLocaleString() : state.width * state.height) + " · " + t("Zoom") + ": " + (Math.round(state.view.zoom * 1000) / 10) + "% · " + t("Saved changes") + ": " + getEdits().length + (selectionAutoHidden && state.selectionActive ? " · " + t("Selection kept; tint hidden.") : "");
    }
    function hasPending() { return !!(loading || pendingRestore || restoringDocuments || previewTimer || previewJobs || brushStroke || blushPreviewPending() || Array.from(entries.values()).some(function (e) { return e.encoding || e.encodeError || e.preview || floating(e); })); }
    // --- baked cheek blush -------------------------------------------------
    function blushRule(entry) { return entry && !entry.standalone && entry.record && entry.record.blush || null; }
    function blushRecords() { return catalogue.filter(function (row) { return row.blush && row.available !== false; }); }
    function cheekAvailable() { return !!(blushInfo && blushInfo.cheek && blushInfo.cheek.available); }
    function cheekReason() { return blushInfo && blushInfo.cheek && blushInfo.cheek.reason || "This model has no head texture that can take a baked blush."; }
    function sameBlush(a, b) { return B ? B.sameOperation(a, b) : !a && !b; }
    function copyBlush(value) { return B ? B.copyOperation(value) : null; }
    function selectedBlush() { return copyBlush({ layer: blushChoice.layer, k: blushChoice.k, encoding: blushChoice.encoding }); }
    // Every blush change starts from what the panel shows: the unapplied
    // choice while it is previewed, else the applied bake, else the defaults.
    // A preview that is cancelled or dropped leaves nothing of itself behind.
    function defaultBlushChoice() { return { layer: B.DEFAULT_LAYER, k: B.levelK(B.DEFAULT_LEVEL), level: B.DEFAULT_LEVEL, encoding: B.DEFAULT_ENCODING }; }
    function choiceOf(value) { var op = copyBlush(value); return { layer: op.layer, k: op.k, level: B.levelFor(op.k) || "custom", encoding: op.encoding }; }
    function shownBlush(entry) { return blushPending ? blushChoice : entry && entry.blush ? choiceOf(entry.blush) : null; }
    function baseBlush(entry) { return Object.assign({}, shownBlush(entry) || defaultBlushChoice()); }
    function settleBlushChoice() { if (B && !blushPending) blushChoice = baseBlush(active); }
    // ASTC block edge of the texture (from its catalogue format), or 0.
    function astcBlock(entry) { var match = /^ASTC_(?:RGB|RGBA)_(4|5|6|8|10|12)x\1$/.exec(entry && entry.record && entry.record.format || ""); return match ? Number(match[1]) : 0; }
    function validBlush(value) { if (!B) return false; try { B.checkedOperation(value); return true; } catch (_) { return false; } }
    function blushEditable(entry) { return !!(B && blushRule(entry) && entry.engine && canEdit(entry) && cheekAvailable() && !loading && !pendingRestore && !floating(entry)); }
    // What the 3D view and the canvas show: the unapplied choice while it is
    // previewed in the blush tab, nothing while "Show before" is pressed,
    // otherwise the applied bake.
    function blushParams(entry) {
      if (!B || !cheek || !blushRule(entry)) return null;
      if (entry === active && activeTab === "blush" && canEdit(entry)) { if (blushBefore) return null; if (blushPending) return selectedBlush(); }
      return entry.blush || null;
    }
    function blushPreviewPending() { return !!(activeTab === "blush" && blushPending && active && blushRule(active) && cheek && !sameBlush(active.blush, selectedBlush())); }
    function bakeFor(image, params) { return B.bakeImage(image, cheek.layers[params.layer], params.k, cheek.bounds[params.layer]); }
    function syncBlushCanvas() {
      var entry = active; if (!entry || !entry.engine || !entry.engine.setDisplayOverride || entry.standalone) return;
      if (activeTab === "blush" && blushRule(entry) && !compare.checked) {
        var params = blushParams(entry);
        if (params || entry.blushOverride) entry.engine.setDisplayOverride(params ? bakeFor(entry.engine.getImage(false), params) : null);
        entry.blushOverride = !!params;
      } else if (entry.blushOverride) { entry.blushOverride = false; if (!compare.checked) entry.engine.setDisplayOverride(null); }
    }
    function loadCheek() {
      if (cheekPromise) return cheekPromise;
      if (!B || cheek || !cheekAvailable() || !currentToken || !blushRecords().length) return Promise.resolve(cheek);
      var born = epoch;
      cheekPromise = api("/api/viewer/texture/cheek", { token: currentToken }).then(function (data) {
        if (disposed || born !== epoch) throw abort();
        // 256x512 RGBA: both stock layers in Unity row order (server-verified hash).
        var image = exact(data), payload = new Uint8Array(image.data.buffer, image.data.byteOffset, image.data.byteLength), layers = [B.layerView(payload, 0), B.layerView(payload, 1)];
        cheek = { source: data.source, layers: layers, bounds: layers.map(B.layerBounds) }; cheekError = ""; blushSwatches = null;
        entries.forEach(function (entry) { if (entry.blush || entry === active) upload(entry); });
        refreshButtons(); return cheek;
      }).catch(function (err) { if (err.name !== "AbortError" && born === epoch) { cheekError = err.message; refreshButtons(); } return null; })
        .finally(function () { if (born === epoch) cheekPromise = null; });
      return cheekPromise;
    }
    // The general status line in the blush tab: what to do next, or why the
    // bake is unavailable (never an instruction that cannot work).
    function blushTextureHint() {
      if (cataloguePromise && !catalogue.length && !blushInfo) return "Loading textures…";
      if (blushRecords().length) return "Choose a face texture to bake a blush.";
      return currentToken ? "This model has no head texture that can take a baked blush." : "Open a model with a compatible face texture to bake blush.";
    }
    function sayBlushHint(entry) {
      var rule = blushRule(entry);
      if (!rule) say(blushTextureHint());
      else if (blushInfo && !cheekAvailable()) say("", cheekReason());
      else say(rule.role === "attach" && !proxyHead(entry) ? "Pick a strength, check the 2D canvas, then apply." : "Pick a strength, check the 3D preview, then apply.");
    }
    // The blush tab always works on a face texture: open the head's own one
    // (before a recolour texture) when another texture is active.
    function focusBlushTexture() {
      loadCheek();
      var target = !blushRule(active) && blushRecords().sort(function (a, b) { return (a.blush.role === "head" ? 0 : 1) - (b.blush.role === "head" ? 0 : 1); })[0];
      if (target && !floating(active)) selectTexture(target.texture).catch(function (err) { if (err.name !== "AbortError") say("", err.message); });
      else sayBlushHint(active);
    }
    function initBlushChoice(entry) {
      if (!B) return;
      blushPending = false; blushChoice = baseBlush(entry); blushPending = !(entry && entry.blush) && !!blushRule(entry);
      blushBefore = false; blushSwatches = null; blushKField.value = blushKRange.value = String(blushChoice.k); blushKeep.checked = blushChoice.encoding === "astc-keep";
    }
    // One change (a level, a type, a strength or the save mode) on top of the shown state.
    function changeBlush(change) {
      blushChoice = Object.assign(baseBlush(active), change); blushPending = true; blushBefore = false;
      blushKField.value = String(blushChoice.k); if (document.activeElement !== blushKRange) blushKRange.value = String(blushChoice.k); blushKeep.checked = blushChoice.encoding === "astc-keep"; if (active) upload(active); refreshButtons(); return true;
    }
    function chooseBlushLevel(id) { if (!blushEditable(active)) return false; return changeBlush({ k: B.levelK(id), level: id }); }
    function chooseBlushType(layer) { if (!blushEditable(active)) return false; return changeBlush({ layer: B.checkedLayer(layer) }); }
    // "exact" (default) or "astc-keep"; keeping ASTC needs an ASTC texture.
    function setBlushEncoding(value) {
      var keep = baseBlush(active).encoding === "astc-keep", encoding;
      if (!blushEditable(active) || value === "astc-keep" && !astcBlock(active)) { blushKeep.checked = keep; return false; }
      try { encoding = B.checkedEncoding(value); } catch (err) { blushKeep.checked = keep; say("", err.message); return false; }
      return changeBlush({ encoding: encoding });
    }
    function setBlushStrength(value) {
      if (!blushEditable(active)) return false;
      var k = typeof value === "number" ? value : Number(String(value).trim());
      try { B.checkedK(k); } catch (err) { say("", err.message); return false; }
      return changeBlush({ k: k, level: B.levelFor(k) || "custom" });
    }
    function setBlushBefore(value) { blushBefore = !!value && !!blushRule(active); if (active) upload(active); refreshButtons(); return blushBefore; }
    function setEntryBlush(entry, value) {
      entry.blush = copyBlush(value);
      if (entry === active) { blushPending = false; blushBefore = false; settleBlushChoice(); blushKField.value = blushKRange.value = String(blushChoice.k); blushKeep.checked = blushChoice.encoding === "astc-keep"; }
      entry.modified = !!entry.pixelModified || !!entry.blush;
      if (!entry.modified) { entry.encodeGeneration = (entry.encodeGeneration || 0) + 1; entry.encoding = false; entry.encodeError = null; entry.png = null; }
      else if (!entry.png && !entry.encoding && entry.engine) encodeEntry(entry);
      upload(entry); changed();
    }
    // Undo callback for a history step that also changes the bake: redo sets
    // ``next``, undo restores ``previous`` (either may be null).
    function blushStep(entry, previous, next) {
      previous = copyBlush(previous); next = copyBlush(next);
      return sameBlush(previous, next) ? undefined : function (redo) { setEntryBlush(entry, redo ? next : previous); };
    }
    // One click: the choice becomes the texture's bake (an undo step of its
    // own). Re-baking replaces the operation; the pixels never compound.
    function applyBlush() {
      var entry = active;
      if (!blushEditable(entry)) { if (blushRule(entry) && !cheekAvailable()) say("", cheekReason()); return false; }
      var next = selectedBlush(); try { B.checkedOperation(next); } catch (err) { say("", err.message); return false; }
      if (sameBlush(entry.blush, next)) { blushPending = false; blushBefore = false; settleBlushChoice(); upload(entry); refreshButtons(); return false; }
      try { entry.engine.recordState("Bake blush", blushStep(entry, entry.blush, next)); } catch (err) { say("", err.message); return false; }
      setEntryBlush(entry, next); say("Blush applied. Save model edits or a Mod ZIP to export.");
      revealTextureControl(blushStatus);
      return true;
    }
    function removeBlush() {
      var entry = active; if (!entry || !entry.engine || !canEdit(entry) || !entry.blush || loading || pendingRestore || floating(entry)) return false;
      try { entry.engine.recordState("Remove blush", blushStep(entry, entry.blush, null)); } catch (err) { say("", err.message); return false; }
      setEntryBlush(entry, null); say("Blush removed."); return true;
    }
    function rgbText(colour) { return "rgb(" + colour[0] + ", " + colour[1] + ", " + colour[2] + ")"; }
    function levelName(choice) {
      var level = B.LEVELS.filter(function (row) { return row.id === choice.level; })[0];
      return t(level ? level.label : "Custom") + " (k " + Math.round(choice.k * 1000) / 1000 + ")";
    }
    // The save mode is named only when it is not the default exact pixels,
    // as a request: Save may still write exact pixels (and says why).
    function blushSummary(choice) { return levelName(choice) + " · " + t(B.LAYERS[choice.layer].label) + (choice.encoding === "astc-keep" ? " · " + t("Keep ASTC when saving") : ""); }
    // The always-visible one-line save sentence: what Save will write for this face.
    function blushSaveText(entry, choice) {
      var block = astcBlock(entry), format = entry && entry.record && entry.record.format || "";
      // A request: Save may still write exact pixels, and its status says why.
      if (choice.encoding === "astc-keep" && block) return t(entry.pixelModified ? "Save: exact pixels (also painted)" : "Save: keeping ASTC is requested");
      // RGBA32 is 32 bits a texel, an ASTC block 128 bits for block² texels.
      if (block) return t("Save: exact pixels (data about {n}× larger)").replace("{n}", String(Math.round(block * block / 4)));
      return t(format === "RGBA32" ? "Save: exact pixels" : "Save: exact pixels (larger texture data)");
    }
    function blushNote(list, key) { var item = document.createElement("li"); item.dataset.note = key; item.textContent = t(key); list.push(item); }
    function fillNotes(list, notes) {
      var signature = notes.map(function (item) { return item.dataset.note; }).join("|") + ":" + (document.documentElement.lang || "");
      if (list.dataset.signature !== signature) { list.textContent = ""; notes.forEach(function (item) { list.appendChild(item); }); list.dataset.signature = signature; }
    }
    function refreshBlush() {
      if (!B || !tabButtons.blush) return;
      var entry = active, rule = blushRule(entry), editable = blushEditable(entry);
      if (proxyState && attachProxyFor(proxyState.entry) !== proxyState.head) clearProxy();
      if (activeTab !== "blush") return;
      // Levels light up only for a shown blush; the type, the strength value
      // and the save mode show what the next change starts from.
      var shown = shownBlush(entry), base = baseBlush(entry), layerIndex = base.layer;
      // One line: a long name is cut with an ellipsis and shown whole on hover.
      blushTarget.hidden = !rule;
      blushTarget.textContent = blushTarget.title = rule ? t(rule.role === "attach" ? "Recolour face texture" : "Face texture") + ": " + entry.record.name : "";
      blushTypeButtons.forEach(function (item) { var on = Number(item.dataset.blushLayer) === layerIndex; item.setAttribute("aria-checked", String(on)); item.disabled = !editable; });
      if (rule && cheek && entry.engine) {
        var stamp = layerStamp(entry) + ":" + layerIndex + ":" + base.k;
        if (!blushSwatches || blushSwatches.entry !== entry || blushSwatches.stamp !== stamp) blushSwatches = { entry: entry, stamp: stamp, value: B.swatches(entry.engine.getImage(false), cheek.layers[layerIndex], B.LEVELS.map(function (level) { return level.k; }).concat([base.k])) };
      } else blushSwatches = null;
      var colours = blushSwatches && blushSwatches.value.colours;
      blushLevelButtons.forEach(function (row, index) {
        var on = !!shown && shown.level === row.level.id, colour = colours && colours[index];
        row.node.setAttribute("aria-checked", String(on)); row.node.disabled = !editable;
        row.swatch.style.background = colour ? rgbText(colour) : ""; row.node.dataset.colour = colour ? hex(colour) : "";
        row.node.dataset.textureDetail = "k " + row.level.k + (colour ? " · " + hex(colour) : "");
      });
      blushBaseSwatch.style.background = blushSwatches ? rgbText(blushSwatches.value.base) : ""; blushBase.dataset.colour = blushSwatches ? hex(blushSwatches.value.base) : "";
      blushCustomSwatch.style.background = colours ? rgbText(colours[colours.length - 1]) : "";
      var block = astcBlock(entry);
      blushKField.disabled = !editable; blushKeep.disabled = !editable || !block; if (document.activeElement !== blushKField) blushKField.value = String(base.k);
      blushKRange.disabled = !editable; if (document.activeElement !== blushKRange) blushKRange.value = String(base.k);
      blushKValue.value = blushKValue.textContent = "k " + Math.round(base.k * 100) / 100;
      blushKeep.checked = base.encoding === "astc-keep";
      blushSaveMode.hidden = !rule; blushSaveMode.textContent = rule ? blushSaveText(entry, base) : "";
      blushAdvancedSummary.textContent = t(!rule || block ? "Advanced: strength value, keep ASTC" : "Advanced: strength value");
      blushKeepHint.textContent = !rule || block ? t("Smaller file and memory, but the 6×6 blocks the blush touches are compressed again, so nearby pixels change slightly too.").replace(/6×6/g, (block || 6) + "×" + (block || 6))
        : t("This texture is not ASTC-compressed, so it is always saved as exact pixels.");
      applyBlushButton.disabled = !editable || !blushPending || sameBlush(entry.blush, selectedBlush());
      removeBlushButton.disabled = !(entry && entry.blush && entry.engine && canEdit(entry) && !loading && !floating(entry));
      blushBeforeButton.disabled = !(rule && cheek && (blushPending || entry.blush)); blushBeforeButton.setAttribute("aria-pressed", String(blushBefore));
      var text = "";
      if (!rule) text = t(blushTextureHint());
      else if (!cheekAvailable()) text = t(cheekReason());
      else if (!cheek) text = cheekError ? t(cheekError) : t("Loading the blush pattern…");
      else if (blushBefore) text = t("Showing before");
      else if (blushPreviewPending()) text = t("Preview, not applied") + ": " + blushSummary(blushChoice);
      else if (entry.blush) text = t("Applied") + ": " + blushSummary({ level: B.levelFor(entry.blush.k) || "custom", k: entry.blush.k, layer: entry.blush.layer, encoding: entry.blush.encoding });
      else text = t("No blush");
      blushStatus.textContent = text; blushStatus.classList.toggle("viewer-texture-error", !!rule && (!cheekAvailable() || !!cheekError));
      // Alerts ask for more than this choice (another file to bake, where to
      // look); they follow the save line and the line above the types counts them.
      var alerts = [], notes = [];
      if (rule) {
        if (rule.role === "attach") {
          blushNote(alerts, "This recolour texture replaces the face texture of its recolour suit, so bake it as well as the costume's own face texture.");
          blushNote(alerts, proxyHead(entry) ? "The 3D view shows this recolour texture on the face while this tab is open." : "The 3D view cannot show this recolour texture (open it with its costume); check it on the 2D canvas.");
        }
        if (rule.recolourSuits) blushNote(alerts, "Recolour suits of this costume replace this texture in the game: bake their recolour texture too.");
        blushNote(alerts, "Android and iOS bundles are separate: bake each platform's file.");
        if (rule.platform === "android") blushNote(alerts, "This file is the Android bundle."); else if (rule.platform === "ios") blushNote(alerts, "This file is the iOS bundle.");
        if (rule.masked) blushNote(notes, "Masked heads never show the game's blush, so baking is the only way to add one.");
        else blushNote(notes, "The game's own song blush still appears on top during blush scenes.");
        if (rule.matcap) blushNote(notes, "This face uses a matcap, so it can look slightly different in the game.");
        if (blushInfo && blushInfo.cheek && blushInfo.cheek.source === "cache") blushNote(notes, "Using the verified blush pattern saved from a costume you opened before.");
      }
      fillNotes(blushAlerts, alerts); fillNotes(blushNotes, notes);
      var count = alerts.length === 1 ? t("1 note — see below") : t("{n} notes — see below").replace("{n}", String(alerts.length));
      blushAlertLink.hidden = !alerts.length; if (blushAlertLink.textContent !== count) blushAlertLink.textContent = count;
    }
    function showBlushAlerts() {
      revealTextureControl(blushAlerts);
      blushAlerts.focus({ preventScroll: true });
    }
    function blushState() {
      var entry = active, rule = blushRule(entry);
      return { tabVisible: !!tabButtons.blush && !tabButtons.blush.hidden, eligible: blushRecords().map(function (row) { return Object.assign({ texture: Object.assign({}, row.texture) }, row.blush); }),
        rule: rule ? Object.assign({}, rule) : null, cheek: blushInfo && blushInfo.cheek ? Object.assign({}, blushInfo.cheek, { loaded: !!cheek, error: cheekError }) : null,
        committed: copyBlush(entry && entry.blush), choice: Object.assign({}, blushChoice), pending: blushPending, before: blushBefore,
        previewing: blushPreviewPending(), displayed: entry ? blushParams(entry) : null,
        swatches: blushSwatches ? { base: blushSwatches.value.base.slice(), colours: blushSwatches.value.colours.map(function (colour) { return colour.slice(); }), point: Object.assign({}, blushSwatches.value.point) } : null,
        status: blushStatus.textContent, alerts: Array.from(blushAlerts.children).map(function (item) { return item.dataset.note; }), notes: Array.from(blushNotes.children).map(function (item) { return item.dataset.note; }),
        proxy: proxyState ? { texture: Object.assign({}, proxyState.entry.record.texture), head: Object.assign({}, proxyState.head.texture) } : null };
    }
    function refreshButtons() {
      if (disposed) return;
      restoreTextureButton.disabled = restoreTextureConfirm.disabled = !canRestoreTexture();
      if (textureRestoreRequest && (textureRestoreRequest.entry !== active || textureRestoreRequest.epoch !== epoch || textureRestoreRequest.stamp !== layerStamp(textureRestoreRequest.entry))) closeTextureRestore();
      var state = active && active.engine && active.engine.getState(); undoButton.disabled = !state || !state.undoCount || !!loading || !canEdit(active); redoButton.disabled = !state || !state.redoCount || !!loading || !canEdit(active);
      var hasSelection = !!(state && state.selectionActive && state.selectedPixels);
      var adjustmentBlocked = !state || !canEdit(active) || !!loading || !!pendingRestore || !!brushStroke || !!floating(active);
      var previewBlocked = adjustmentBlocked || !hasSelection || !!incompleteAdjustment() || !!previewTimer || !!previewJobs;
      applyButton.disabled = previewBlocked || !!(active && active.encoding); cancelButton.disabled = !previewTimer && !(active && active.preview) && !previewJobs && !blushPreviewPending();
      costumeControls.preview.disabled = skinControls.preview.disabled = previewBlocked;
      costumeControls.reset.disabled = skinControls.reset.disabled = skinSampleButton.disabled = excludeSampleButton.disabled = adjustmentBlocked;
      colorSelectionHint.hidden = skinSelectionHint.hidden = hasSelection;
      labels.forEach(function (pair) { if (pair[0] === applyButton) pair[0].textContent = t(activeTab === "skin" ? "Apply skin tone" : "Apply color"); });
      var blocked = !!active && !canEdit(active); lastEditable = !blocked; readonlyNote.hidden = !(active && !active.standalone && options.isReadOnly && options.isReadOnly());
      [colorL, colorC, colorH, colorStrength, skinL, skinC, skinH, skinStrength, tolerance, feather].forEach(function (control) { control.field.disabled = control.range.disabled = blocked; });
      [colorMode, targetColor, targetHex, sourceTone, targetTone].forEach(function (control) { control.disabled = blocked; });
      textureSelect.disabled = !catalogue.length || !!loading || !!floating(active); section.classList.toggle("viewer-texture-busy", !!loading || !!previewJobs); updateInformation(); refreshLayers();
      entries.forEach(function (entry) { if (entry.engine && entry.engine.setReadOnly) entry.engine.setReadOnly(!canEdit(entry)); if (entry.canvas) { entry.canvas.style.pointerEvents = loading || pendingRestore ? "none" : ""; entry.canvas.setAttribute("aria-disabled", String(!!loading || !!pendingRestore)); } });
      var pending = hasPending();
      resizeApply.disabled = resizeWidth.disabled = resizeHeight.disabled = resizeUpscale.disabled = !state || blocked || pending;
      resizeUpscale.options[1].disabled = !waifuAvailable;
      if (!waifuAvailable) resizeUpscale.value = "original";
      var uvFaces = exactUVFaces(active);
      uvMoveCount.textContent = uvFaces && uvFaces.size ? t("Faces") + " " + uvFaces.size : "";
      uvMoveScene.disabled = uvMoveOnTexture.disabled = uvMoveSelectionMode.disabled =
        !catalogue.some(function (row) { return row.available !== false && row.texture.id !== "standalone"; }) || pending ||
        options.isReadOnly && options.isReadOnly() || options.isInteractive && !options.isInteractive();
      uvMoveClear.disabled = !uvFaces || !uvFaces.size || !canClearSelection();
      uvMoveApply.disabled = !options.saveUVMove || !uvFaces || !uvFaces.size || blocked || pending;
      uvMoveUpscale.options[1].disabled = !waifuAvailable;
      if (!waifuAvailable) uvMoveUpscale.value = "original";
      uvMoveEdgeOptions.hidden = uvMoveUpscale.value !== "waifu2x";
      uvMovePreserveEdges.disabled = uvMoveEdgeOptions.hidden || blocked || pending;
      uvMoveSmoothOptions.hidden = uvMoveEdgeOptions.hidden || !uvMovePreserveEdges.checked;
      uvMoveSmoothEdges.disabled = uvMoveSmoothOptions.hidden || blocked || pending;
      waifuStatus.hidden = waifuAvailable || !active || active.standalone;
      refreshToolstrip();
      if (pending !== notifiedPending) { notifiedPending = pending; if (options.onPendingChange) options.onPendingChange(pending); else if (options.onChange) options.onChange(); }
      if (options.onSelectionChange) options.onSelectionChange(canClearSelection());
      refreshBlush();
    }
    function getEdits() {
      if (pendingRestore) return pendingRestore.map(function (row) { var copy = Object.assign({}, row, { texture: Object.assign({}, row.texture) }); if (row.blush) copy.blush = copyBlush(row.blush); if (row.operations) copy.operations = row.operations.slice(); return copy; });
      return Array.from(entries.values()).filter(function (entry) { return !entry.standalone && entry.modified && entry.png; }).map(function (entry) {
        var row = { texture: Object.assign({}, entry.record.texture), sourceSha256: entry.sourceSha256, png: entry.png, kind: entry.pixelModified ? entry.kind === "blush" ? "paint" : entry.kind : entry.blush ? "blush" : entry.kind };
        if (entry.blush) row.blush = copyBlush(entry.blush);
        // The recipe keeps what the changed pixels went through, so a recipe
        // reopened later names them as now. The kind stays the legacy one.
        if (entry.pixelModified) row.operations = pixelOperationsOf(entry);
        return row;
      });
    }
    // The pixel operations a texture with changed pixels carries now, in the
    // Mod name's order. Changed pixels without a known step (an older
    // snapshot) count as the row's own kind, else as painting.
    function pixelOperationsOf(entry) {
      var pixels = (entry.applied || []).slice();
      return pixels.length ? pixels : PIXEL_OPERATIONS.indexOf(entry.kind) >= 0 ? [entry.kind] : ["paint"];
    }
    function textureOperations(entry) { return nameOperations(entry.pixelModified ? pixelOperationsOf(entry) : [], entry.blush); }
    function getAppliedOperations() {
      if (pendingRestore) return pendingRestore.map(function (row) { return { texture: Object.assign({}, row.texture), operations: nameOperations(recipeOperations(row), row.blush) }; });
      return Array.from(entries.values()).filter(function (entry) { return !entry.standalone && entry.modified && entry.png; }).map(function (entry) {
        return { texture: Object.assign({}, entry.record.texture), operations: textureOperations(entry) };
      });
    }
    function applyImported(entry, image, born) {
      if (born !== epoch || entry !== active || !canEdit(entry) || floating(entry)) return false;
      checkModelSize(image.width, image.height, entry.original);
      ensureLayerBudget(image.data.byteLength, entry);
      entry.nextKind = "paint";
      // The PNG is the final pixels (Export PNG includes an applied bake), so
      // a bake kept on top would apply twice. Clear it in the same undo step.
      var previousBlush = copyBlush(entry.blush);
      try { replaceImage(entry, image, { label: "Import PNG", custom: blushStep(entry, previousBlush, null) }); } finally { entry.nextKind = null; }
      if (previousBlush) {
        // Kept until the encoded PNG is ready, which would otherwise replace it.
        entry.notice = "The imported PNG is used as the final pixels, so the blush bake was removed. Apply a blush again only if the PNG has none.";
        setEntryBlush(entry, null); say(entry.notice); if (!entry.encoding) entry.notice = null;
      }
      upload(entry); refreshButtons(); return true;
    }
    function finishPickerStack() { if (pickerStackCleanup) { var cleanup = pickerStackCleanup; pickerStackCleanup = null; cleanup(); } }
    function elevatePicker() {
      finishPickerStack();
      var picker = document.getElementById("picker"), platform = global.ElichikaPlatform;
      if (!picker || platform && platform.supports && platform.supports("openFiles")) return;
      var value = picker.style.getPropertyValue("z-index"), priority = picker.style.getPropertyPriority("z-index"), opened = false, observer = null;
      pickerStackCleanup = function () { if (observer) observer.disconnect(); if (value) picker.style.setProperty("z-index", value, priority); else picker.style.removeProperty("z-index"); };
      function update() {
        var visible = !picker.hidden && !picker.classList.contains("hidden");
        if (visible) { opened = true; picker.style.setProperty("z-index", "1301"); }
        else if (opened) finishPickerStack();
      }
      if (global.MutationObserver) { observer = new global.MutationObserver(update); observer.observe(picker, { attributes: true, attributeFilter: ["class", "hidden"] }); }
      update();
    }
    function choosePNG() {
      if (floating(active)) { say("Apply or cancel moved pixels first."); return; }
      if (loading || pendingRestore || active && !canEdit(active)) return;
      if (document.documentElement.classList.contains("elichika-android") || typeof options.pickPNG !== "function") { fileInput.click(); return; }
      elevatePicker();
      try {
        var picked = options.pickPNG(function (path) { finishPickerStack(); if (path) importPNGPath(path).catch(function (err) { if (err.name !== "AbortError") say("", err.message); }); });
        if (picked && typeof picked.finally === "function") picked.finally(finishPickerStack).catch(function (err) { say("", err.message); });
        else if (picked && typeof picked.catch === "function") picked.catch(function (err) { finishPickerStack(); say("", err.message); });
      } catch (err) { finishPickerStack(); say("", err.message); }
    }
    function importPNGPath(path) {
      if (typeof path !== "string" || !path.trim() || loading || pendingRestore || floating(active) || active && !canEdit(active)) return Promise.resolve(false);
      var entry = active && !active.standalone ? active : null, born = epoch;
      cancelPreview(); loading++; say("Opening PNG…"); refreshButtons();
      return api("/api/texture/editor/open", { path: path }).then(function (response) {
        if (born !== epoch) return false;
        if (!entry) return openImage(response, response.name || path.split(/[\\/]/).pop());
        return applyImported(entry, exact(response), born);
      }).finally(function () { if (born === epoch) loading = Math.max(0, loading - 1); refreshButtons(); });
    }
    function importPNG(file) {
      if (!file || loading || pendingRestore || floating(active) || active && !canEdit(active)) return Promise.resolve(false);
      if (file.size > 8 * 1024 * 1024 || file.type !== "image/png" && !/\.png$/i.test(file.name)) return Promise.reject(new Error("Choose a PNG smaller than 8 MiB."));
      var entry = active && !active.standalone ? active : null, born = epoch; cancelPreview(); loading++; refreshButtons();
      return file.arrayBuffer().then(function (buffer) {
        var bytes = new Uint8Array(buffer), text = ""; for (var offset = 0; offset < bytes.length; offset += 32768) text += String.fromCharCode.apply(null, bytes.subarray(offset, offset + 32768));
        var png = "data:image/png;base64," + global.btoa(text);
        return entry ? decodePatch(entry, png).then(function (image) { return { image: image }; }) : api("/api/texture/editor/decode", { png: png }).then(function (response) { return { response: response }; });
      }).then(function (result) {
        if (born !== epoch) return false;
        if (!entry) return openImage(result.response, file.name);
        return applyImported(entry, result.image, born);
      }).finally(function () { if (born === epoch) loading = Math.max(0, loading - 1); refreshButtons(); });
    }
    function openImage(data, name) {
      return openImageData(exact(data), name);
    }
    function openImageData(image, name) {
      var identity = { source: -1, file: 0, id: "standalone" }, id = key(identity), previous = entries.get(id);
      cancelPreview(); removeOverlays(); if (previous) { destroyEngine(previous); entries.delete(id); }
      if (active && active.pane) active.pane.hidden = true;
      var record = { texture: identity, name: (name || "image").replace(/\.png$/i, ""), sourceName: "PNG", width: image.width, height: image.height, format: "RGBA", available: true };
      catalogue = catalogue.filter(function (r) { return key(r.texture) !== id; }); catalogue.unshift(record);
      active = { record: record, standalone: true, sourceSha256: "", loading: true, encoding: false, modified: false, kind: "paint", applied: [], png: null, seeds: [], exclusions: [], used: Date.now(), original: copyImage(image) };
      entries.set(id, active); makeEngine(active, image); active.loading = false; rebuildTextureSelect(); textureSelect.value = id; section.open = true; setTab("paint"); active.engine.fit(); say("Image changes ready. Use Export PNG to save."); changed(); return active;
    }
    function chooseProject() {
      if (loading || pendingRestore || floating(active) || active && !canEdit(active)) return;
      if (typeof options.pickProject !== "function") { projectFile.click(); return; }
      elevatePicker();
      try {
        var picked = options.pickProject(function (path) { finishPickerStack(); if (path) openProjectPath(path).catch(function (err) { if (err.name !== "AbortError") say("", err.message); }); });
        if (picked && typeof picked.finally === "function") picked.finally(finishPickerStack).catch(function (err) { say("", err.message); });
      } catch (err) { finishPickerStack(); say("", err.message); }
    }
    function validateProject(project) {
      if (!project || project.format !== "elichika-texture-project" || project.version !== 1 || !Number.isInteger(project.width) || !Number.isInteger(project.height) || project.width < 1 || project.height < 1 || project.width * project.height > 16777216 || !Array.isArray(project.layers) || !project.layers.length || project.layers.length > 8 || project.width * project.height * project.layers.length > 33554432) throw new Error(t("Invalid layer project."));
      var seen = new Set(), encodedBytes = 0;
      project.layers.forEach(function (layer) {
        if (!layer || typeof layer.id !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(layer.id) || seen.has(layer.id) || typeof layer.name !== "string" || !layer.name.trim() || Array.from(layer.name).length > 128 || /[\u0000-\u001f\u007f]/.test(layer.name) || typeof layer.visible !== "boolean" || !Number.isFinite(layer.opacity) || layer.opacity < 0 || layer.opacity > 1 || typeof layer.png !== "string" || layer.png.indexOf("data:image/png;base64,") !== 0 || layer.png.length > 11184840) throw new Error(t("Invalid layer project."));
        seen.add(layer.id); encodedBytes += layer.png.length + layer.name.length * 4 + 256;
      });
      if (!seen.has(project.activeLayer) || encodedBytes > 32 * 1024 * 1024) throw new Error(t("Invalid layer project."));
      return project;
    }
    function loadProject(read, name) {
      if (loading || pendingRestore || floating(active) || active && !canEdit(active)) return Promise.resolve(false);
      var initial = active, entry = active && !active.standalone ? active : null, born = epoch;
      cancelPreview(); loading++; say("Opening layer project…"); refreshButtons();
      var remembered = null;
      return Promise.resolve().then(read).then(validateProject).then(function (project) {
        if (born !== epoch || active !== initial) throw abort();
        remembered = projectOperations.get(projectKey(project)) || null;
        if (entry) checkModelSize(project.width, project.height, entry.original);
        ensureLayerBudget(project.width * project.height * project.layers.length * 4, initial);
        var raw = { format: project.format, version: project.version, width: project.width, height: project.height, activeLayer: project.activeLayer, layers: [] }, chain = Promise.resolve();
        project.layers.forEach(function (layer) { chain = chain.then(function () {
          if (born !== epoch || active !== initial) throw abort();
          return api("/api/texture/editor/decode", { png: layer.png }).then(function (response) {
            var image = exact(response); if (image.width !== project.width || image.height !== project.height) throw new Error("Layer dimensions must match the texture.");
            raw.layers.push({ id: layer.id, name: layer.name, visible: layer.visible, opacity: layer.opacity, image: image });
          });
        }); }); return chain.then(function () { return raw; });
      }).then(function (raw) {
        if (born !== epoch || active !== initial || entry && !canEdit(entry)) throw abort();
        // A project saved in this session opens with the operations it was saved with.
        if (entry) { entry.nextKind = "paint"; entry.nextApplied = remembered; try { entry.engine.restoreProject(raw); } finally { entry.nextKind = null; entry.nextApplied = null; } }
        else {
          entry = openImageData(raw.layers[0].image, name || "project"); entry.loading = true; suppressed++;
          try { entry.engine.restoreProject(raw, { history: false }); } finally { suppressed--; entry.loading = false; }
          entry.original = entry.engine.getImage(); entry.modified = false;
        }
        setTab("paint"); layerSignature = ""; upload(entry); refreshButtons(); return true;
      }).finally(function () { if (born === epoch) loading = Math.max(0, loading - 1); refreshButtons(); });
    }
    function openProject(project, name) { return loadProject(function () { return project; }, name); }
    function openProjectPath(path) { if (typeof path !== "string" || !path.trim()) return Promise.resolve(false); return loadProject(function () { return api("/api/texture/editor/project/open", { path: path }).then(function (response) { return response.project; }); }, path.split(/[\\/]/).pop().replace(/\.elichika-texture\.json$/i, "")); }
    function importProject(file) {
      if (!file) return Promise.resolve(false);
      if (file.size > 32 * 1024 * 1024) return Promise.reject(new Error(t("Invalid layer project.")));
      return loadProject(function () { return file.text().then(JSON.parse); }, file.name.replace(/\.elichika-texture\.json$/i, ""));
    }
    function autoDownload(link) {
      var agent = global.navigator && global.navigator.userAgent || "";
      if (!(/Android/.test(agent) && /; wv\)|Version\/4\.0/.test(agent))) link.click();
    }
    function saveProject() {
      if (!active || !active.engine || loading || pendingRestore) return Promise.resolve(false);
      if (floating(active)) { say("Apply or cancel moved pixels first."); return Promise.resolve(false); }
      if (active.preview || previewTimer || previewJobs) return Promise.resolve(false);
      var entry = active, born = epoch, project = entry.engine.getProject(false), payload = { format: project.format, version: project.version, width: project.width, height: project.height, activeLayer: project.activeLayer, layers: [] }, chain = Promise.resolve();
      loading++; say("Saving layer project…"); refreshButtons();
      project.layers.forEach(function (layer) { chain = chain.then(function () { if (born !== epoch) throw abort(); return encode(layer.image).then(function (png) { payload.layers.push({ id: layer.id, name: layer.name, visible: layer.visible, opacity: layer.opacity, png: png }); }); }); });
      return chain.then(function () {
        if (born !== epoch) throw abort();
        if (!entry.standalone) {
          if (projectOperations.size >= 32) projectOperations.delete(projectOperations.keys().next().value);
          projectOperations.set(projectKey(payload), pixelOperations(entry.applied || []));
        }
        return api("/api/texture/editor/project/save", { project: payload, name: entry.record.name || "texture" });
      }).then(function (saved) {
        if (born !== epoch) return false;
        if (!saved || typeof saved.path !== "string" || typeof saved.url !== "string" || !/^\/api\/download\?/.test(saved.url)) throw new Error(t("Invalid layer project."));
        savedProjectPath.textContent = saved.path; savedProjectDownload.href = saved.url; savedProjectDownload.download = saved.name; savedProjectFile.hidden = false; say("Layer project saved on this device."); autoDownload(savedProjectDownload); return saved;
      }).catch(function (err) { if (err.name !== "AbortError") say("", err.message); return false; }).finally(function () { if (born === epoch) loading = Math.max(0, loading - 1); refreshButtons(); });
    }
    function openPaint() { section.open = true; setTab("paint"); setExpanded(true); if (active && active.engine) active.engine.fit(); else say("Import a PNG to start painting, or choose a model texture."); return true; }
    function expandedParent() {
      var fullscreen = document.fullscreenElement || document.webkitFullscreenElement, owner = holder.closest && holder.closest("#tab-viewer");
      return fullscreen && fullscreen !== section ? fullscreen : owner && owner.classList.contains("viewer-expanded") ? owner : document.body;
    }
    function positionExpandedEditor() {
      var view = viewportRect(), width = view.width, height = view.height;
      var touchLayout = global.matchMedia("(pointer: coarse)").matches && width < 1024;
      var compactLayout = expanded && (width < 760 || height < 540 || touchLayout);
      if (expanded) {
        var target = expandedParent();
        if (section.parentNode !== target) target.appendChild(section);
        section.style.setProperty("--texture-viewport-width", width + "px");
        section.style.setProperty("--texture-viewport-height", height + "px");
        section.style.setProperty("--texture-viewport-left", view.left + "px");
        section.style.setProperty("--texture-viewport-top", view.top + "px");
      }
      section.classList.toggle("viewer-texture-compact", compactLayout);
      section.classList.toggle("viewer-texture-short", compactLayout && height < 540 && width >= 600);
      // Keep the same inputs on small screens, inside the settings drawer.
      var quickParent = compactLayout ? workspace.properties : workspace.stage;
      if (workspace.quick.parentNode !== quickParent) {
        quickParent.insertBefore(workspace.quick, compactLayout ? quickParent.firstChild : workspace.frame);
        if (compactLayout) move(workspace.viewMenuBody, [showSelection.parentNode, compare.parentNode]);
        else move(workspace.colorActions, [showSelection.parentNode, applyButton, cancelButton, compare.parentNode]);
      }
    }
    function setExpanded(value) {
      var entering = !!value && !expanded;
      expanded = !!value;
      // Escape the viewer sidebar's stacking context so file panels cannot cover
      // the expanded editor. The same nodes/listeners are moved and restored.
      if (expanded && !expandAnchor) { expandAnchor = document.createComment("texture editor location"); section.parentNode.insertBefore(expandAnchor, section); }
      positionExpandedEditor();
      if (!expanded && expandAnchor) { if (expandAnchor.parentNode) expandAnchor.parentNode.insertBefore(section, expandAnchor); expandAnchor.remove(); expandAnchor = null; }
      section.classList.toggle("viewer-texture-expanded", expanded); expandButton.setAttribute("aria-pressed", String(expanded)); expandButton.textContent = t(expanded ? "Collapse editor" : "Expand editor");
      expandButton.dataset.symbol = expanded ? "↙︎" : "↗︎";
      if (entering) workspace.inspector.open = !section.classList.contains("viewer-texture-compact");
      if (expanded) section.open = true;
      var fit = function () { if (active && active.engine) active.engine.fit(); };
      if (global.requestAnimationFrame) global.requestAnimationFrame(fit); else global.setTimeout(fit, 0);
    }
    function exportPNG() {
      if (!active || !active.engine) return Promise.resolve(false);
      if (floating(active)) { say("Apply or cancel moved pixels first."); return Promise.resolve(false); }
      if (active.preview || previewTimer || previewJobs) { say("Apply or cancel the color preview first."); return Promise.resolve(false); }
      var entry = active, name = (entry.record.name || "texture").replace(/[\\/:*?"<>|]/g, "_") + ".png";
      say("Saving PNG…");
      // A PNG is the texture as the game will show it: include an applied bake.
      return encode(entry.blush && cheek && blushRule(entry) ? bakeFor(entry.engine.getImage(false), entry.blush) : entry.engine.getImage()).then(function (png) {
        return api("/api/texture/editor/save", { png: png, name: name }).then(function (saved) {
          if (!saved || typeof saved.path !== "string" || typeof saved.url !== "string" || !/^\/api\/download\?/.test(saved.url)) throw new Error("The PNG was not saved to a downloadable file.");
          savedPath.textContent = saved.path; savedDownload.href = saved.url; savedDownload.download = saved.name || name; savedFile.hidden = false; say("PNG saved on this device.");
          if (options.onDownloadPNG) return options.onDownloadPNG(png, saved.name || name, saved);
          // Android's embedded WebView has no DownloadListener. The file is
          // already stored in shared Downloads: keep the editor open and show
          // its path/link rather than navigating the WebView to a download.
          autoDownload(savedDownload);
          return saved;
        });
      }).catch(function (err) { if (err.name !== "AbortError") say("", err.message); return false; });
    }
    function undo() { if (!active || !active.engine || loading || !canEdit(active)) return false; cancelPreview(); var result = active.engine.undo(); refreshButtons(); return result; }
    function redo() { if (!active || !active.engine || loading || !canEdit(active)) return false; cancelPreview(); var result = active.engine.redo(); refreshButtons(); return result; }
    function selectFaces(mesh, faces, mode, texture) {
      if (!active || !active.engine || !canEdit(active)) return false;
      var data = geometryData(mesh); if (!data) return false;
      var binding = bindings(active).filter(function (b) { return b.mesh === mesh; })[0]; texture = texture || binding && binding.texture; if (!texture) return false;
      cancelPreview(); var image = active.engine.getImage(false), mask = rasterFaces(image.width, image.height, data.triangles, data.uvs, faces, texture);
      active.lastModelSelection = { mesh: mesh.name || "Mesh", faceCount: faces.length, faces: faces.slice(0, 32) };
      rememberUVFaces(active, faces.map(function (face) { return { mesh: mesh, face: face }; }), mode || selectionMode.value, mask); return true;
    }
    function faceMaterial(mesh, hit) {
      var original = getOriginalMaterials(mesh), index = hit.face && hit.face.materialIndex || 0, material = Array.isArray(original) ? original[index] : original;
      return { material: material, index: index, texture: material && (genericMaps.get(material) || material.map) };
    }
    function sceneHit(event) {
      var r = runtime(); if (!T || !r.model || !r.camera || !r.domElement || options.isInteractive && !options.isInteractive()) return null;
      var rect = r.domElement.getBoundingClientRect(); if (!rect.width || !rect.height) return null;
      var ray = new T.Raycaster(); ray.setFromCamera(new T.Vector2((event.clientX - rect.left) / rect.width * 2 - 1, 1 - (event.clientY - rect.top) / rect.height * 2), r.camera);
      var hits = ray.intersectObject(r.model, true).filter(function (hit) { for (var p = hit.object; p; p = p.parent) { if (!p.visible || p.userData && p.userData.viewerHelper) return false; if (p === r.model) break; } return !!hit.uv && (!global.ViewerNearClip || global.ViewerNearClip.visiblePoint(r.camera, hit.point)); });
      if (!hits.length) return null;
      var hit = hits[0], binding = faceMaterial(hit.object, hit), identity = binding.texture && binding.texture.userData && binding.texture.userData.viewerTexture;
      if (!identity || !catalogue.some(function (row) { return same(row.texture, identity) && row.available !== false; })) return { invalid: true };
      return { hit: hit, binding: binding, identity: identity };
    }
    function scenePick(event) {
      var picked = sceneHit(event); if (!picked) return;
      var pickingUV = uvMovePicking, report = pickingUV ? sayUVMove : say;
      if (picked.invalid) { report("", "This face has no editable original main texture."); return; }
      var hit = picked.hit, binding = picked.binding, identity = picked.identity;
      var born = epoch, operation = sceneMode, mode = event.altKey ? "subtract" : event.shiftKey ? "add" :
        (pickingUV ? uvMoveSelectionMode : selectionMode).value;
      var ready = active && same(active.record.texture, identity) && active.engine ? Promise.resolve(active) : selectTexture(identity);
      ready.then(function (entry) {
        if (born !== epoch || entry !== active || !canEdit(entry) || pickingUV &&
            (!uvMovePicking || !uvMoveMenu.open || sceneMode !== operation)) return;
        if (operation === "skin" || operation === "exclude") {
          setTab("skin"); var uv = sampledUv(binding.texture, [hit.uv.x, hit.uv.y]), image = entry.engine.getImage(false); return seed(entry, { x: uv[0] * image.width, y: uv[1] * image.height }, operation === "exclude");
        }
        var data = geometryData(hit.object), faces = [hit.faceIndex];
        if (!data) return false;
        if (operation === "connected" || operation === "uv-island") {
          if (operation === "uv-island" && !data.uvGraph) data.uvGraph = edgeGraph(data.triangles);
          if (operation === "connected" && !data.graph) data.graph = global.ViewerMeshTools && global.ViewerMeshTools.buildFaceConnectivity ? global.ViewerMeshTools.buildFaceConnectivity({ positions: data.positions, triangles: data.triangles, skin: data.skin }, true) : edgeGraph(data.triangles);
          var graph = operation === "uv-island" ? data.uvGraph : data.graph;
          var accept = function (face) { return faceAllowed(hit.object.geometry, face, binding.index); };
          if (global.ViewerMeshTools && global.ViewerMeshTools.connectedFaces) faces = global.ViewerMeshTools.connectedFaces(graph, faces, accept);
          else { var seen = new Set(faces); for (var i = 0; i < faces.length; i++) graph[faces[i]].forEach(function (face) { if (!seen.has(face) && accept(face)) { seen.add(face); faces.push(face); } }); }
        }
        var result = selectFaces(hit.object, faces, mode, binding.texture);
        if (result && pickingUV) report("");
        return result;
      }).catch(function (err) { if (err.name !== "AbortError") report("", err.message); });
    }
    function showModelCursor(event, picked) {
      if (sceneMode !== "brush" || !section.open || !picked || picked.invalid || space) { modelCursor.hidden = true; return; }
      var r = runtime(), rect = r.domElement.getBoundingClientRect(), hit = picked.hit, geometry = hit.object.geometry, uv = geometry.attributes.uv, position = geometry.attributes.position;
      var indices = [hit.face.a, hit.face.b, hit.face.c], projected = [], texels = [], record = catalogue.filter(function (row) { return same(row.texture, picked.identity); })[0];
      if (!record) { modelCursor.hidden = true; return; }
      var entry = entries.get(key(picked.identity));
      var width = entry && entry.editWidth || record.width, height = entry && entry.editHeight || record.height;
      indices.forEach(function (index) {
        var point = new T.Vector3().fromBufferAttribute(position, index), morphs = geometry.morphAttributes.position, influence = hit.object.morphTargetInfluences;
        if (morphs && influence) morphs.forEach(function (attribute, slot) { if (!influence[slot]) return; var delta = new T.Vector3().fromBufferAttribute(attribute, index); if (!geometry.morphTargetsRelative) delta.sub(new T.Vector3().fromBufferAttribute(position, index)); point.addScaledVector(delta, influence[slot]); });
        if (hit.object.isSkinnedMesh && hit.object.boneTransform) hit.object.boneTransform(index, point);
        point.applyMatrix4(hit.object.matrixWorld).project(r.camera); projected.push([point.x * rect.width / 2, point.y * rect.height / 2]);
        var transformed = rawUv(picked.binding.texture, [uv.getX(index), uv.getY(index)]); texels.push([transformed[0] * width, transformed[1] * height]);
      });
      var ratios = []; for (var edge = 0; edge < 3; edge++) { var next = (edge + 1) % 3, length = Math.hypot(texels[edge][0] - texels[next][0], texels[edge][1] - texels[next][1]); if (length > .001) ratios.push(Math.hypot(projected[edge][0] - projected[next][0], projected[edge][1] - projected[next][1]) / length); }
      ratios.sort(function (a, b) { return a - b; }); var radius = clamp(brushSize.value() / 2 * (ratios[Math.floor(ratios.length / 2)] || 1), 2, 180);
      modelCursor.style.left = event.clientX + "px"; modelCursor.style.top = event.clientY + "px"; modelCursor.style.width = modelCursor.style.height = radius * 2 + "px"; modelCursor.classList.toggle("subtract", event.altKey || selectionMode.value === "subtract"); modelCursor.hidden = false;
    }
    function cancelModelBrush() {
      var stroke = brushStroke; if (!stroke) return;
      brushStroke = null; stroke.cancelled = true;
      if (stroke.entry) stroke.entry.modelBrushMask = null; updateOverlay(); refreshButtons();
    }
    function stampModelBrush(stroke, picked) {
      if (!picked || picked.invalid || !same(picked.identity, stroke.identity)) { stroke.last = null; return; }
      if (!stroke.entry) { if (stroke.queue.length < 2048) stroke.queue.push(picked); return; }
      var entry = stroke.entry, image = entry.engine.getImage(false), sample = sampledUv(picked.binding.texture, [picked.hit.uv.x, picked.hit.uv.y]), x = sample[0] * image.width, y = sample[1] * image.height, radius = stroke.radius;
      var previous = stroke.last, distance = previous ? Math.hypot(x - previous.x, y - previous.y) : 0;
      // Interpolate only neighbouring UV samples. Never bridge an atlas seam.
      var steps = previous && previous.mesh === picked.hit.object && distance <= radius * 4 ? Math.max(1, Math.ceil(distance / Math.max(.5, radius * .35))) : 1;
      for (var step = 1; step <= steps; step++) {
        var amount = step / steps, dirty = stampMaskCircle(stroke.mask, stroke.source, image.width, image.height, steps > 1 ? previous.x + (x - previous.x) * amount : x, steps > 1 ? previous.y + (y - previous.y) * amount : y, radius, stroke.mode);
        if (dirty) { stroke.dirty = stroke.dirty ? { left: Math.min(stroke.dirty.left, dirty.left), top: Math.min(stroke.dirty.top, dirty.top), right: Math.max(stroke.dirty.right, dirty.right), bottom: Math.max(stroke.dirty.bottom, dirty.bottom) } : dirty; }
      }
      stroke.last = { x: x, y: y, mesh: picked.hit.object }; stroke.faces.add(picked.hit.faceIndex); stroke.mesh = picked.hit.object;
      entry.modelBrushMask = stroke.mask;
      if (Date.now() - (stroke.uploaded || 0) > 75) { updateOverlay(stroke.mask, stroke.dirty); stroke.dirty = null; stroke.uploaded = Date.now(); }
    }
    function finishModelBrush(stroke) {
      if (stroke !== brushStroke || !stroke.entry || stroke.cancelled || stroke.born !== epoch || stroke.entry !== active) return;
      brushStroke = null; stroke.entry.modelBrushMask = null;
      if (canEdit(stroke.entry)) {
        stroke.entry.lastModelSelection = { mesh: stroke.mesh && stroke.mesh.name || "Mesh", faceCount: stroke.faces.size, faces: Array.from(stroke.faces).slice(0, 32), brush: true };
        stroke.entry.engine.setMask(stroke.mask);
      }
      updateOverlay(); refreshButtons();
    }
    function beginModelBrush(event, picked) {
      if (!picked || picked.invalid) { if (picked && picked.invalid) say("", "This face has no editable original main texture."); return; }
      cancelModelBrush(); cancelPreview(); restoreAutomaticSelectionDisplay();
      var stroke = { born: epoch, identity: picked.identity, mode: event.altKey ? "subtract" : event.shiftKey ? "add" : selectionMode.value, radius: brushSize.value() / 2, queue: [], faces: new Set(), entry: null, done: false };
      brushStroke = stroke; stampModelBrush(stroke, picked);
      var ready = active && same(active.record.texture, picked.identity) && active.engine ? Promise.resolve(active) : selectTexture(picked.identity);
      ready.then(function (entry) {
        if (stroke !== brushStroke || stroke.born !== epoch || entry !== active || !canEdit(entry)) { if (stroke === brushStroke) cancelModelBrush(); return; }
        stroke.entry = entry; stroke.source = entry.engine.getMask(); var image = entry.engine.getImage(false); stroke.mask = brushMask(stroke.source, image.width * image.height, stroke.mode);
        var queued = stroke.queue; stroke.queue = []; queued.forEach(function (hit) { stampModelBrush(stroke, hit); });
        if (stroke.done) finishModelBrush(stroke); else refreshButtons();
      }).catch(function (err) { if (stroke === brushStroke) cancelModelBrush(); if (err.name !== "AbortError") say("", err.message); });
    }
    function releaseModelPointer() {
      var previous = pointer; pointer = null;
      if (!previous) return;
      if (previous.controls) previous.controls.enabled = previous.enabled;
      if (sceneElement && sceneElement.hasPointerCapture && sceneElement.hasPointerCapture(previous.id)) sceneElement.releasePointerCapture(previous.id);
    }
    function cancelSceneGesture() {
      releaseModelPointer(); cancelModelBrush(); modelCursor.hidden = true;
    }
    function attachScene() {
      var r = runtime(), element = r.domElement; if (!element || element === sceneElement) return;
      sceneElement = element;
      function down(event) {
        var selectionPanel = uvMovePicking ? uvMoveMenu : section;
        if (pointer || sceneMode === "orbit" || space || event.button !== 0 || !selectionPanel.open ||
            selectionPanel.classList.contains("panel-setting-hidden") || loading || pendingRestore) return;
        if (options.isInteractive && !options.isInteractive() || options.isSceneInteractive && !options.isSceneInteractive() || options.isReadOnly && options.isReadOnly()) return;
        pointer = { id: event.pointerId, x: event.clientX, y: event.clientY, controls: r.controls, enabled: r.controls && r.controls.enabled };
        if (r.controls) r.controls.enabled = false; event.preventDefault(); event.stopImmediatePropagation();
        if (element.setPointerCapture) element.setPointerCapture(event.pointerId);
        if (sceneMode === "brush") { var picked = sceneHit(event); showModelCursor(event, picked); beginModelBrush(event, picked); }
      }
      function move(event) {
        if (sceneMode !== "brush" || !section.open || space) { modelCursor.hidden = true; return; }
        if (!pointer && Date.now() - hoverAt < 32) return; hoverAt = Date.now();
        var picked = sceneHit(event); showModelCursor(event, picked);
        if (pointer && pointer.id === event.pointerId && brushStroke) { event.preventDefault(); event.stopImmediatePropagation(); stampModelBrush(brushStroke, picked); }
      }
      function up(event) {
        if (!pointer || pointer.id !== event.pointerId) return;
        var previous = pointer; releaseModelPointer();
        event.preventDefault(); event.stopImmediatePropagation();
        if (brushStroke) { stampModelBrush(brushStroke, sceneHit(event)); brushStroke.done = true; if (brushStroke.entry) finishModelBrush(brushStroke); }
        else if (sceneMode !== "brush" && Math.hypot(event.clientX - previous.x, event.clientY - previous.y) < 8) scenePick(event);
      }
      function cancel(event) { if (pointer && pointer.id === event.pointerId) cancelSceneGesture(); }
      listen(element, "pointerdown", down, true); listen(element, "pointermove", move, true); listen(element, "pointerup", up, true);
      listen(element, "pointercancel", cancel, true); listen(element, "lostpointercapture", cancel, true);
      listen(element, "pointerleave", function () { if (!pointer) modelCursor.hidden = true; }, true);
    }
    function reset(keepStandalone, silent) {
      rebindingModel = false;
      cancelModelBrush(); modelCursor.hidden = true;
      entries.forEach(function (entry) { if (entry.liveTimer) global.clearTimeout(entry.liveTimer); entry.liveTimer = null; });
      var standalone = keepStandalone !== false && entries.get("-1:0:standalone");
      epoch++; sequence++; if (previewTimer) global.clearTimeout(previewTimer); previewTimer = null; requestControllers.forEach(function (c) { c.abort(); }); requestControllers.clear();
      releaseModelPointer();
      clearProxy(true); removeOverlays(); entries.forEach(function (entry) { if (entry === standalone) return; restoreLive(entry); destroyEngine(entry); });
      genericMaps.forEach(function (map, material) { material.map = map; material.needsUpdate = true; }); genericMaps.clear();
      entries.clear(); catalogue = []; active = standalone || null; if (standalone) { entries.set("-1:0:standalone", standalone); catalogue.push(standalone.record); if (standalone.pane) standalone.pane.hidden = false; }
      pendingRestore = null; cataloguePromise = null; restoringDocuments = 0; loading = 0; previewJobs = 0; currentToken = null; lastModel = null; geometryCache = new WeakMap();
      uvMoveMessage = ""; uvMoveError = ""; updateUVMoveStatus();
      if (uvMovePicking) setSceneMode("orbit");
      blushInfo = null; cheek = null; cheekPromise = null; cheekError = ""; blushPending = false; blushBefore = false; blushSwatches = null;
      rebuildTextureSelect(); information.textContent = ""; toneEstimate.textContent = ""; say(standalone ? "Image changes ready. Use Export PNG to save." : "Open a model to edit textures."); revision++; if (!silent && options.onChange) options.onChange(); refreshButtons();
    }
    // The game's costume name (or the automatic face) instead of a cache file name.
    function sourceLabel(record) {
      var source = record && record.texture ? record.texture.source : null;
      var label = options.sourceLabel && typeof source === "number" ? options.sourceLabel(source) : "";
      return label || record && record.sourceName || "";
    }
    function labelTextureOption(option, record, entry) {
      var source = sourceLabel(record), width = entry && entry.editWidth || record.width, height = entry && entry.editHeight || record.height;
      option.textContent = record.name + " · " + width + "×" + height + (source ? " · " + source : "");
    }
    function setEditDimensions(entry, width, height) {
      if (entry.editWidth === width && entry.editHeight === height) return false;
      entry.editWidth = width; entry.editHeight = height;
      var identity = key(entry.record.texture);
      var choice = Array.from(textureSelect.options).find(function (option) { return option.value === identity; });
      if (choice) labelTextureOption(choice, entry.record, entry);
      return true;
    }
    function rebuildTextureSelect() {
      var previous = textureSelect.value;
      textureSelect.innerHTML = ""; var blank = node("option", textureSelect, "Choose a texture"); blank.value = "";
      catalogue.forEach(function (record) {
        var option = node("option", textureSelect);
        option.value = key(record.texture); labelTextureOption(option, record, entries.get(option.value));
        option.disabled = record.available === false; option.title = [record.reason || "", record.sourceName || ""].filter(Boolean).join("\n");
      });
      if (active) textureSelect.value = key(active.record.texture);
      else if (Array.from(textureSelect.options).some(function (option) { return option.value === previous; })) textureSelect.value = previous;
    }
    function refresh() {
      if (disposed) return Promise.resolve();
      if (rebindingModel) { refreshButtons(); return Promise.resolve(); }
      attachScene(); var token = options.getToken && options.getToken(), r = runtime();
      if (token === currentToken && r.model === lastModel) { refreshButtons(); return cataloguePromise || Promise.resolve(); }
      reset(true, true); currentToken = token; lastModel = r.model;
      if (!token || !r.model) return Promise.resolve();
      var born = epoch; loading++; say("Loading textures…"); refreshButtons();
      var prepared = r.metadata && r.metadata.editing && r.metadata.editing.textures;
      cataloguePromise = (prepared && Array.isArray(prepared.textures) ? Promise.resolve(prepared) : api("/api/viewer/texture/inspect", { token: token })).then(function (data) {
        if (disposed || born !== epoch) return;
        catalogue = data.textures || []; blushInfo = data.blush || null; waifuAvailable = data.waifu2xAvailable === true;
        var standalone = entries.get("-1:0:standalone"); if (standalone) catalogue.unshift(standalone.record); rebuildTextureSelect();
        say("Choose faces or a texture region before applying color.");
        if (activeTab === "blush") focusBlushTexture();
        loadCheek();
      }).catch(function (err) { if (err.name !== "AbortError" && born === epoch) say("", err.message); }).finally(function () { if (born === epoch) { loading = Math.max(0, loading - 1); cataloguePromise = null; } refreshButtons(); });
      return cataloguePromise;
    }
    // A motion-only rebuild changes scene/material objects, not source pixels.
    // Validate every open document before replacing the old model, then retain
    // its engine so layers, exact PNGs and Undo/Redo never need reconstruction.
    function prepareModelRebind(nextRuntime, token) {
      if (!Array.from(entries.values()).some(function (entry) { return !entry.standalone; })) return Promise.resolve(null);
      if (disposed || hasPending() || !nextRuntime || !nextRuntime.model || !token) return Promise.reject(new Error("Finish texture editing before changing motions."));
      if (!nextRuntime.metadata || !nextRuntime.metadata.editing || nextRuntime.metadata.editing.available !== true || nextRuntime.metadata.editing.token !== token) return Promise.reject(new Error("The texture editor is unavailable for the prepared model. The current model was kept."));
      var born = epoch, sourceModel = lastModel, sourceToken = currentToken;
      var prepared = nextRuntime.metadata && nextRuntime.metadata.editing && nextRuntime.metadata.editing.textures;
      return (prepared && Array.isArray(prepared.textures) ? Promise.resolve(prepared) : api("/api/viewer/texture/inspect", { token: token })).then(function (data) {
        if (disposed || born !== epoch || sourceModel !== lastModel || sourceToken !== currentToken) throw abort();
        if (!data || !Array.isArray(data.textures)) throw new Error("The texture catalogue could not be restored.");
        var plans = [], identities = new Set();
        entries.forEach(function (entry) {
          if (entry.standalone) return;
          var candidates = data.textures.filter(function (record) {
            return record.available !== false && record.texture && record.texture.file === entry.record.texture.file && record.texture.id === entry.record.texture.id && record.sourceSha256 === entry.sourceSha256;
          }), exactMatch = candidates.filter(function (record) { return same(record.texture, entry.record.texture); });
          var record = exactMatch.length === 1 ? exactMatch[0] : candidates.length === 1 ? candidates[0] : null;
          if (!record || !key(record.texture) || identities.has(key(record.texture)) || record.width !== entry.record.width || record.height !== entry.record.height || entry.modified && !entry.engine && !entry.liveTexture) throw new Error(t("The texture source changed. Reload the original model."));
          identities.add(key(record.texture)); plans.push({ entry: entry, record: record });
        });
        return { owner: modelRebindOwner, epoch: born, sourceModel: sourceModel, sourceToken: sourceToken,
          model: nextRuntime.model, token: token, catalogue: data.textures, blush: data.blush || null, plans: plans, used: false };
      });
    }
    function detachModelForRebind(plan) {
      if (!plan || plan.owner !== modelRebindOwner || plan.used || plan.epoch !== epoch || plan.sourceModel !== lastModel || plan.sourceToken !== currentToken || hasPending()) throw new Error("The texture documents changed while loading this motion.");
      rebindingModel = true; clearProxy(true); removeOverlays(); modelCursor.hidden = true;
      entries.forEach(function (entry) { if (entry.liveTimer) global.clearTimeout(entry.liveTimer); entry.liveTimer = null; if (!entry.standalone) restoreLive(entry, true); });
      genericMaps.clear(); geometryCache = new WeakMap();
    }
    function commitModelRebind(plan) {
      var r = runtime(), token = options.getToken && options.getToken();
      if (!rebindingModel || !plan || plan.owner !== modelRebindOwner || plan.used || plan.epoch !== epoch || r.model !== plan.model || token !== plan.token) throw new Error("The texture documents could not be bound to the new model.");
      var retained = new Map(); entries.forEach(function (entry, identity) { if (entry.standalone) retained.set(identity, entry); });
      plan.plans.forEach(function (row) { row.entry.record = row.record; row.entry.uvFaces = row.entry.uvSelectionData = row.entry.uvSelectionSignature = null; retained.set(key(row.record.texture), row.entry); });
      entries = retained; catalogue = plan.catalogue.slice(); blushInfo = plan.blush;
      var standalone = entries.get("-1:0:standalone"); if (standalone) catalogue.unshift(standalone.record);
      currentToken = plan.token; lastModel = plan.model; plan.used = true; rebindingModel = false; epoch++;
      rebuildTextureSelect();
      plan.plans.forEach(function (row) {
        var entry = row.entry;
        if (entry.engine) upload(entry);
        else if (!compare.checked && entry.modified && entry.liveTexture) liveImage(entry, entry.liveTexture.image);
      });
      updateOverlay(); updateInformation(); updateTone(); changed();
    }
    // These snapshots stay in memory; the portable project/PNG channels remain
    // explicit files. copy=false is only for an immediately frozen model reload.
    function captureDocuments(copy) {
      var clone = copy !== false, documents = [], arrays = new Set(), bytes = 0;
      entries.forEach(function (entry) {
        if (entry.standalone || !/^[a-f0-9]{64}$/.test(entry.sourceSha256 || "")) return;
        var project = entry.engine && entry.engine.getProject ? entry.engine.getProject(clone) : entry.savedProject;
        if (project && !entry.engine && clone) project = { format: project.format, version: project.version, width: project.width, height: project.height, activeLayer: project.activeLayer, layers: project.layers.map(function (layer) { return { id: layer.id, name: layer.name, visible: layer.visible, opacity: layer.opacity, image: copyImage(layer.image) }; }) };
        var mask = entry.engine ? entry.engine.getMask() : entry.savedMask ? clone ? new Uint8Array(entry.savedMask) : entry.savedMask : null;
        if (project) project.layers.forEach(function (layer) { if (!arrays.has(layer.image.data)) { arrays.add(layer.image.data); bytes += layer.image.data.byteLength; } });
        if (mask && !arrays.has(mask)) { arrays.add(mask); bytes += mask.byteLength; }
        documents.push({ texture: Object.assign({}, entry.record.texture), sourceSha256: entry.sourceSha256, sourceName: entry.record.sourceName || "", project: project || null, mask: mask, view: entry.engine ? entry.engine.getView() : entry.savedView ? Object.assign({}, entry.savedView) : null, png: entry.png, modified: !!entry.modified, pixelModified: !!entry.pixelModified, blush: copyBlush(entry.blush), kind: entry.kind, applied: (entry.applied || []).slice(), userSelected: !!entry.userSelected, seeds: entry.seeds.map(function (point) { return point.slice(); }), exclusions: entry.exclusions.map(function (point) { return point.slice(); }) });
      });
      return { version: 1, token: currentToken, epoch: epoch, activeTexture: active && !active.standalone ? Object.assign({}, active.record.texture) : null, documents: documents, bytes: bytes };
    }
    function restoreDocuments(snapshot) {
      if (!snapshot || snapshot.version !== 1 || !Array.isArray(snapshot.documents)) return Promise.reject(new Error("Invalid texture document snapshot."));
      var ready = refresh(), born = epoch, plans = [], retained = new Set(); restoringDocuments++; loading++; refreshButtons();
      return ready.then(function () {
        var chain = Promise.resolve();
        snapshot.documents.forEach(function (row) { chain = chain.then(function () {
          if (born !== epoch) throw abort();
          if (!row || !key(row.texture) || row.texture.source < 0 || retained.has(key(row.texture)) || !/^[a-f0-9]{64}$/.test(row.sourceSha256 || "") || typeof row.modified !== "boolean" || ["costume", "skin", "paint", "blush"].indexOf(row.kind) < 0 || row.applied !== undefined && !(Array.isArray(row.applied) && row.applied.every(function (kind, index) { return PIXEL_OPERATIONS.indexOf(kind) >= 0 && row.applied.indexOf(kind) === index; })) || row.blush !== undefined && row.blush !== null && !validBlush(row.blush) || row.png !== null && (typeof row.png !== "string" || row.png.indexOf("data:image/png;base64,") !== 0) || row.modified && !row.png) throw new Error("Invalid texture document snapshot.");
          retained.add(key(row.texture));
          var candidates = catalogue.filter(function (record) { return record.available !== false && record.texture.file === row.texture.file && record.texture.id === row.texture.id && (!record.sourceSha256 || record.sourceSha256 === row.sourceSha256); }), exactMatch = candidates.filter(function (record) { return same(record.texture, row.texture); });
          var record = exactMatch.length === 1 ? exactMatch[0] : candidates.length === 1 ? candidates[0] : null;
          if (!record || plans.some(function (plan) { return same(plan.record.texture, record.texture); })) throw new Error(t("The texture source changed. Reload the original model."));
          return load(record).then(function (entry) {
            if (born !== epoch) throw abort();
            if (entry.sourceSha256 !== row.sourceSha256) throw new Error(t("The texture source changed. Reload the original model."));
            if (row.view && (!Number.isFinite(row.view.x) || !Number.isFinite(row.view.y) || !Number.isFinite(row.view.zoom) || row.view.zoom <= 0)) throw new Error("Invalid texture document snapshot.");
            function checkMask(size) {
              if (row.mask && (!(row.mask instanceof Uint8Array) || row.mask.length !== size)) throw new Error("Invalid texture document snapshot.");
            }
            if (row.project) {
              var project = row.project, size = project.width * project.height;
              checkModelSize(project.width, project.height, entry.original); checkMask(size);
              if (!Array.isArray(project.layers) || !project.layers.length || project.layers.length > 8) throw new Error("Invalid texture document snapshot.");
              validateProject({ format: project.format, version: project.version, width: project.width, height: project.height, activeLayer: project.activeLayer, layers: project.layers.map(function (layer) { return { id: layer.id, name: layer.name, visible: layer.visible, opacity: layer.opacity, png: "data:image/png;base64," }; }) });
              project.layers.forEach(function (layer) { if (!layer.image || layer.image.width !== project.width || layer.image.height !== project.height || !(layer.image.data instanceof Uint8ClampedArray || layer.image.data instanceof Uint8Array) || layer.image.data.length !== size * 4) throw new Error("Invalid texture document snapshot."); });
              plans.push({ row: row, record: record, entry: entry, project: row.project }); return;
            }
            var image = row.png ? decodePatch(entry, row.png) : Promise.resolve(entry.original);
            return image.then(function (value) { if (born !== epoch) throw abort(); checkModelSize(value.width, value.height, entry.original); checkMask(value.width * value.height); plans.push({ row: row, record: record, entry: entry, image: value }); });
          });
        }); }); return chain.then(function () { return snapshot.documents.some(function (row) { return row && row.blush; }) ? loadCheek() : null; });
      }).then(function () {
        if (born !== epoch) throw abort();
        // All identities, immutable hashes and payload dimensions have passed.
        // No editor is replaced until the entire transaction is ready.
        cancelPreview(); var wanted = new Set(plans.map(function (plan) { return key(plan.record.texture); }));
        entries.forEach(function (entry) {
          if (entry.standalone || wanted.has(key(entry.record.texture))) return;
          entry.encodeGeneration = (entry.encodeGeneration || 0) + 1; entry.encoding = false; entry.encodeError = null;
          if (entry.engine && entry.original) { suppressed++; try { if (floating(entry)) entry.engine.cancelFloating(); replaceImage(entry, entry.original, { history: false }); } finally { suppressed--; } }
          else setEditDimensions(entry, entry.record.width, entry.record.height);
          entry.savedProject = null; entry.png = null; entry.modified = false; entry.pixelModified = false; entry.blush = null; entry.applied = []; restoreLive(entry);
        });
        plans.forEach(function (plan) {
          var entry = plan.entry, row = plan.row;
          entry.encodeGeneration = (entry.encodeGeneration || 0) + 1; entry.encoding = false; entry.encodeError = null; suppressed++;
          try {
            if (floating(entry)) entry.engine.cancelFloating();
            if (plan.project) entry.engine.restoreProject(plan.project, { history: false }); else replaceImage(entry, plan.image, { history: false });
            entry.engine.setMask(row.mask || null, { history: false }); if (row.view) entry.engine.setView(row.view);
          } finally { suppressed--; }
          entry.savedProject = null; entry.modified = !!row.modified; entry.png = row.png || null; entry.kind = row.kind || "paint"; entry.userSelected = row.userSelected;
          // Snapshots from before entry.applied existed name their one kind.
          entry.applied = Array.isArray(row.applied) ? pixelOperations(row.applied) : rowOperations(row.kind); entry.stats = null; entry.featherCache = null;
          entry.blush = copyBlush(row.blush); entry.pixelModified = typeof row.pixelModified === "boolean" ? row.pixelModified : !!row.modified && !entry.blush;
          entry.seeds = (row.seeds || []).map(function (point) { return point.slice(); }); entry.exclusions = (row.exclusions || []).map(function (point) { return point.slice(); });
          if (entry === active && compare.checked && entry.engine.setDisplayOverride) entry.engine.setDisplayOverride(entry.original);
          upload(entry);
        });
        var selected = snapshot.activeTexture && plans.filter(function (plan) { return same(plan.row.texture, snapshot.activeTexture); })[0];
        if (selected) { if (active && active.pane) active.pane.hidden = true; active = selected.entry; active.pane.hidden = false; textureSelect.value = key(active.record.texture); syncBrush(); selectCanvasTool(); }
        layerSignature = ""; updateOverlay(); changed(); return true;
      }).catch(function (err) { if (err.name !== "AbortError" && born === epoch) say("", err.message); throw err; }).finally(function () { if (born === epoch) { restoringDocuments = Math.max(0, restoringDocuments - 1); loading = Math.max(0, loading - 1); evict(); } refreshButtons(); });
    }
    function restoreEdits(rows) {
      rows = rows || []; if (!Array.isArray(rows)) return Promise.reject(new Error("Invalid texture recipe."));
      var identities = new Set();
      for (var index = 0; index < rows.length; index++) {
        var value = rows[index], identity = value && key(value.texture);
        if (!identity || value.texture.source < 0 || value.texture.file < 0 || identities.has(identity) || typeof value.sourceSha256 !== "string" || !/^[a-f0-9]{64}$/.test(value.sourceSha256) || typeof value.png !== "string" || value.png.indexOf("data:image/png;base64,") !== 0 || ["costume", "skin", "paint", "blush"].indexOf(value.kind) < 0 || value.blush !== undefined && !validBlush(value.blush) || value.kind === "blush" && !value.blush || value.operations !== undefined && (value.kind === "blush" || !validOperations(value.operations))) return Promise.reject(new Error("Invalid texture recipe."));
        identities.add(identity);
      }
      var ready = refresh();
      pendingRestore = rows.map(function (row) { var copy = Object.assign({}, row, { texture: Object.assign({}, row.texture) }); if (row.blush) copy.blush = copyBlush(row.blush); if (row.operations) copy.operations = row.operations.slice(); return copy; }); var retained = pendingRestore, born = epoch, plans = [];
      loading++; refreshButtons();
      return ready.then(function () {
        var chain = Promise.resolve();
        rows.forEach(function (row) { chain = chain.then(function () {
          if (born !== epoch) throw abort();
          var record = catalogue.filter(function (r) { return same(r.texture, row.texture); })[0]; if (!record) throw new Error("The texture source changed. Reload the original model.");
          return load(record).then(function (entry) {
            if (born !== epoch) throw abort(); if (entry.sourceSha256 !== row.sourceSha256) throw new Error("The texture source changed. Reload the original model.");
            var layerRows = entry.engine.getLayers ? entry.engine.getLayers() : [], flatBase = !layerRows.length || layerRows.length === 1 && layerRows[0].visible && layerRows[0].opacity === 1;
            if (entry.png === row.png && !entry.encoding && !entry.preview && flatBase && !floating(entry)) { plans.push({ entry: entry, row: row, image: entry.engine.getImage(false), same: true }); return; }
            return decodePatch(entry, row.png).then(function (image) {
              if (born !== epoch) throw abort();
              checkModelSize(image.width, image.height, entry.original);
              plans.push({ entry: entry, row: row, image: image });
            });
          });
        }); });
        return chain.then(function () { return rows.some(function (row) { return row.blush; }) ? loadCheek() : null; });
      }).then(function () {
        if (born !== epoch || pendingRestore !== retained) throw abort();
        cancelPreview(); var wanted = new Set(plans.map(function (p) { return key(p.entry.record.texture); }));
        entries.forEach(function (entry) { if (entry.engine) { suppressed++; try { if (floating(entry)) entry.engine.cancelFloating(); entry.engine.setTool(entry.engine.getState().tool); } finally { suppressed--; } } });
        entries.forEach(function (entry) {
          if (entry.standalone) return;
          entry.encodeGeneration = (entry.encodeGeneration || 0) + 1; entry.encoding = false; entry.encodeError = null;
          if (wanted.has(key(entry.record.texture))) return;
          // Undoing the restore brings back the previous pixels and bake together.
          if (entry.engine && entry.original) { suppressed++; try { replaceImage(entry, entry.original, { label: "Restore original texture", custom: blushStep(entry, entry.blush, null) }); } finally { suppressed--; } }
          else setEditDimensions(entry, entry.record.width, entry.record.height);
          entry.savedProject = null; entry.png = null; entry.modified = false; entry.pixelModified = false; entry.blush = null; entry.preview = null; entry.applied = []; restoreLive(entry);
        });
        plans.forEach(function (plan) {
          var entry = plan.entry, nextBlush = copyBlush(plan.row.blush), step = blushStep(entry, entry.blush, nextBlush);
          // A recipe row names its operations (an older one its one kind). The
          // same pixels keep what this session knows about them.
          if (!plan.same) { suppressed++; entry.nextApplied = recipeOperations(plan.row); try { replaceImage(entry, plan.image, { label: "Restore texture", custom: step }); } finally { suppressed--; entry.nextApplied = null; } }
          else if (step) entry.engine.recordState("Restore texture", step);
          entry.png = plan.row.png; entry.kind = plan.row.kind || "paint"; entry.blush = nextBlush;
          entry.pixelModified = !equalPixels(plan.image, entry.original); entry.modified = entry.pixelModified || !!entry.blush; upload(entry);
        });
        pendingRestore = null; if (active && activeTab === "blush") initBlushChoice(active); evict(); updateOverlay(); changed();
      }).catch(function (err) {
        if (born === epoch && pendingRestore === retained) { pendingRestore = null; evict(); changed(); }
        if (err.name !== "AbortError" && born === epoch) say("", err.message); throw err;
      }).finally(function () { if (born === epoch) loading = Math.max(0, loading - 1); refreshButtons(); });
    }
    function handleShortcut(event) {
      if (!active || !active.engine || event.defaultPrevented || loading || !canEdit(active)) return false;
      if (event.target && /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)) return false;
      if (!section.contains(event.target) && sceneMode === "orbit") return false;
      return active.engine.handleShortcut(event);
    }
    listen(textureSelect, "change", function () { var record = catalogue.filter(function (r) { return key(r.texture) === textureSelect.value; })[0]; if (record) selectTexture(record.texture).catch(function () {}); });
    listen(sceneSelect, "change", function () { setSceneMode(sceneSelect.value); });
    listen(selectTool, "change", function () { cancelPreview(); useSelectionTool(); });
    listen(selectionMode, "change", syncBrush); listen(paintTool, "change", function () { cancelPreview(); selectCanvasTool(); });
    listen(layerName, "change", function () { var name = layerName.value; layerOperation(function () { var state = active.engine.getState(); return active.engine.renameLayer(state.activeLayerId || state.activeLayer, name); }); });
    listen(layerOpacity, "input", function () { layerOpacityValue.textContent = Math.round(+layerOpacity.value) + "%"; });
    listen(layerOpacity, "change", function () { var value = +layerOpacity.value / 100; layerOperation(function () { var state = active.engine.getState(); return active.engine.setLayerOpacity(state.activeLayerId || state.activeLayer, value); }); });
    listen(colorMode, "change", function () { targetColorRow.hidden = colorMode.value !== "colorize"; schedulePreview(); });
    listen(targetColor, "input", function () { targetHex.value = targetColor.value.toUpperCase(); schedulePreview(); });
    listen(blushKField, "change", function () { if (!setBlushStrength(blushKField.value)) blushKField.value = String(blushChoice.k); });
    listen(blushKRange, "input", function () { setBlushStrength(Number(blushKRange.value)); });
    listen(blushKeep, "change", function () { setBlushEncoding(blushKeep.checked ? "astc-keep" : "exact"); });
    listen(blushKField, "input", function () { var value = Number(blushKField.value); if (blushKField.value.trim() && Number.isFinite(value) && value > 0 && value <= (B ? B.MAX_K : 4)) setBlushStrength(value); });
    [sourceTone, targetTone].forEach(function (item) { listen(item, "change", function () { updateTone(); schedulePreview(); }); });
    [connected, sampleGate].forEach(function (item) { listen(item, "change", function () { syncBrush(); if (active && active.seeds.length) growSelection(active); }); });
    [paintColor, paintAlpha, filled].forEach(function (item) { listen(item, "input", syncBrush); });
    listen(compare, "change", function () { if (active) { if (active.engine) { if (active.engine.setDisplayOverride) active.engine.setDisplayOverride(compare.checked ? active.original : null); else active.engine.setPreviewImage(compare.checked ? active.original : active.preview); } upload(active); } });
    listen(showUV, "change", function () { if (active && active.engine) active.engine.render(); });
    listen(showSelection, "change", function () { selectionAutoHidden = false; syncSelectionDisplay(); });
    var faceToggle = document.getElementById("viewer-mod-include-face"); if (faceToggle) listen(faceToggle, "change", updateInformation);
    listen(fileInput, "change", function () { var file = fileInput.files && fileInput.files[0]; fileInput.value = ""; importPNG(file).catch(function (err) { say("", err.message); }); });
    listen(projectFile, "change", function () { var file = projectFile.files && projectFile.files[0]; projectFile.value = ""; importProject(file).catch(function (err) { if (err.name !== "AbortError") say("", err.message); }); });
    // Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z anywhere in the texture tools, not only on
    // the 2D canvas (which handles its own and stops the event). A click on
    // plain text in the panel leaves focus on the page body, so the last
    // pointer press decides whether the shortcut belongs to these tools.
    var pointerInTools = false;
    listen(document, "pointerdown", function (event) { pointerInTools = section.contains(event.target); }, true);
    listen(document, "keydown", function (event) {
      if (event.defaultPrevented || !(event.ctrlKey || event.metaKey) || event.altKey) return;
      var target = event.target, name = String(event.key || "").toLowerCase();
      if (name !== "z" && name !== "y" || target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
      var page = !target || target === document.body || target === document.documentElement;
      if (!section.open || !(section.contains(target) || page && pointerInTools)) return;
      event.preventDefault(); event.stopPropagation();
      if (name === "y" || event.shiftKey) redo(); else undo();
    });
    listen(section, "toggle", function () {
      if (section.open) { refresh(); if (active && active.engine) { active.engine.fit(); updateOverlay(); } }
      else { if (!uvMovePicking) setSceneMode("orbit"); updateOverlay(); setExpanded(false); }
    });
    listen(document, "keydown", function (event) {
      if (event.defaultPrevented) return;
      if (floating(active) && (event.key === "Escape" || event.key === "Enter") && section.contains(event.target)) { clipboardAction(event.key === "Escape" ? "cancelFloating" : "commitFloating"); event.preventDefault(); event.stopPropagation(); return; }
      if (event.code === "Space" && !/^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)) space = true;
      if (event.key === "Escape" && expanded) {
        if (workspace.inspector.open && section.classList.contains("viewer-texture-compact")) {
          workspace.inspector.open = false;
          workspace.settingsButton.focus({ preventScroll: true });
        } else setExpanded(false);
        event.preventDefault();
      }
    });
    function updateExpandedLayout() { if (expanded) positionExpandedEditor(); }
    listen(global, "resize", updateExpandedLayout);
    listen(global, "elichika-viewport-change", updateExpandedLayout);
    if (global.visualViewport) {
      listen(global.visualViewport, "resize", updateExpandedLayout);
      listen(global.visualViewport, "scroll", updateExpandedLayout);
    }
    ["fullscreenchange", "webkitfullscreenchange"].forEach(function (name) { listen(document, name, function () { if (global.requestAnimationFrame) global.requestAnimationFrame(positionExpandedEditor); else positionExpandedEditor(); }); });
    listen(document, "keyup", function (event) { if (event.code === "Space") space = false; });
    listen(global, "blur", function () { space = false; cancelSceneGesture(); });
    listen(document, "visibilitychange", function () { if (document.hidden) { space = false; cancelSceneGesture(); } });
    setTab("costume"); say("Open a model to edit textures.");
    return {
      getEdits: getEdits, getAppliedOperations: getAppliedOperations, restoreEdits: restoreEdits, captureDocuments: captureDocuments, restoreDocuments: restoreDocuments, prepareModelRebind: prepareModelRebind, commitModelRebind: commitModelRebind, hasPending: hasPending, getRevision: function () { return revision; }, refresh: refresh, reset: reset,
      beforeModelDispose: function (rebind) { if (rebind) detachModelForRebind(rebind); else reset(true, true); }, beforeRender: function () { attachScene(); if (lastEditable !== (!active || canEdit(active))) refreshButtons(); flushLiveUpdate(); overlays.forEach(function (row) { row.mesh.geometry = row.previewGeometry || row.original.geometry; row.mesh.morphTargetInfluences = row.original.morphTargetInfluences; row.mesh.morphTargetDictionary = row.original.morphTargetDictionary; }); },
      getState: function () { return { available: !!currentToken || !!(active && active.standalone), token: currentToken, activeTexture: active ? Object.assign({}, active.record.texture) : null, activeTab: activeTab, sceneMode: sceneMode, standalone: !!(active && active.standalone), expanded: expanded, pending: hasPending(), loading: loading, preview: !!(active && active.preview), revision: revision, editedTextures: getEdits().map(function (row) { return { texture: row.texture, kind: row.kind }; }), appliedOperations: getAppliedOperations(), textureCount: catalogue.length, sourceSha256: active && active.sourceSha256 || "", selection: active && active.engine ? active.engine.getState() : null, lastModelSelection: active && active.lastModelSelection || null, lastUVSelection: active && active.lastUVSelection || null, workspace: { inspectorOpen: workspace.inspector.open, preferences: Object.assign({}, workspacePreferences) }, blush: blushState(), status: statusText, error: error, performance: Object.assign({ loadedTextureBytes: Array.from(entries.values()).reduce(function (total, entry) { return total + entryBytes(entry); }, 0), loadedEngines: Array.from(entries.values()).filter(function (entry) { return !!entry.engine; }).length }, performance) }; },
      getSceneMode: function () { return sceneMode; }, canClearSelection: canClearSelection, clearSelection: clearSelection, setCanvasTool: setCanvasTool, undo: undo, redo: redo, handleShortcut: handleShortcut, selectTexture: selectTexture, setTab: setTab, setSceneMode: setSceneMode, selectFaces: selectFaces, preparePreview: preparePreview, applyPreview: applyPreview, cancelPreview: cancelPreview, importPNG: importPNG, importPNGPath: importPNGPath, exportPNG: exportPNG, openPaint: openPaint, openImage: openImage, setExpanded: setExpanded,
      openProject: openProject, openProjectPath: openProjectPath, importProject: importProject, saveProject: saveProject, getProject: function (copy) { return active && active.engine && active.engine.getProject ? active.engine.getProject(copy !== false) : null; },
      changeLayer: changeLayer, clipboardAction: clipboardAction,
      openBlush: function () { section.open = true; setTab("blush"); return true; }, chooseBlushLevel: chooseBlushLevel, chooseBlushType: chooseBlushType, setBlushStrength: setBlushStrength,
      setBlushBefore: setBlushBefore, setBlushEncoding: setBlushEncoding, applyBlush: applyBlush, removeBlush: removeBlush,
      updateLanguage: function () {
        hideTooltip(); labels.forEach(function (pair) { pair[0].textContent = t(pair[1]); }); rebuildTextureSelect();
        units.forEach(function (pair) { pair[0].textContent += pair[1]; });
        expandButton.textContent = t(expanded ? "Collapse editor" : "Expand editor");
        toolButtons.forEach(function (item) { item.node.setAttribute("aria-label", t(item.name)); });
        zoomOut.setAttribute("aria-label", t("Zoom out")); zoomIn.setAttribute("aria-label", t("Zoom in"));
        workspace.navigatorButton.setAttribute("aria-label", t("Reposition the canvas view"));
        showSelection.parentNode.title = t("Color adjustments hide selection tint without clearing the selection.");
        workspace.resizer.setAttribute("aria-label", t("Resize texture canvas")); workspace.dockResizer.setAttribute("aria-label", t("Resize tool settings"));
        if (uvControl) uvControl.updateLanguage(); layerSignature = ""; updateInformation(); updateTone(); refreshButtons(); updateUVMoveStatus(); if (statusText || error) say(statusText, error);
      },
      dispose: function () { if (disposed) return; reset(false, true); disposed = true; if (previewFrame !== null) global.cancelAnimationFrame(previewFrame); listeners.forEach(function (remove) { remove(); }); finishPickerStack(); if (expanded) setExpanded(false); if (uvControl) uvControl.dispose(); if (processor) processor.dispose(); modelCursor.remove(); section.remove(); uvMoveMenu.remove(); }
    };
  }
  var exported = { create: create, key: key, sameIdentity: same, equalPixels: equalPixels, sampledUv: sampledUv, triangleCopies: triangleCopies, rasterTriangle: rasterTriangle, rasterFaces: rasterFaces, growMask: growMask, stampMaskCircle: stampMaskCircle, brushMask: brushMask,
    operationsAfterStep: stepOperations, nameOperations: nameOperations, rowOperations: rowOperations, recipeOperations: recipeOperations };
  global.ViewerTextureTools = exported;
  if (typeof module === "object" && module.exports) module.exports = exported;
}(typeof window !== "undefined" ? window : globalThis));
