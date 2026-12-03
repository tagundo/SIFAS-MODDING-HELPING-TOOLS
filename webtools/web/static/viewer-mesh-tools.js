/* UV paint deletion and vertex/skin editing. Edits save to new source-bound copies. */
(function () {
  'use strict';
  var DEFAULT_BRUSH_RADIUS = 15;
  var WORDS = {
    'Rotate': ['회전', '回転'],
    'Rotate vertices': ['정점 회전', '頂点を回転'],
    'Rotate selected vertices': ['선택한 정점 회전', '選択した頂点を回転'],
    'Transform selected vertices': ['선택한 정점 변형', '選択した頂点を変形'],
    'Apply': ['적용', '適用'],
    'Apply rotation': ['회전 적용', '回転を適用'],
    'Rotation axis': ['회전축', '回転軸'],
    'Angle (°)': ['각도 (°)', '角度（°）'],
    'Rotation uses a mesh-local axis through the center of the selected vertices’ bounds.': ['메시의 로컬 축을 기준으로 선택한 정점 영역의 중심에서 회전합니다.', '選択した頂点の外接範囲の中心を通るメッシュのローカル軸で回転します。'],
    'This mesh does not support vertex rotation.': ['이 메시는 정점 회전을 지원하지 않습니다.', 'このメッシュは頂点の回転に対応していません。'],
    'The rotated positions exceed the mesh editing range.': ['회전한 정점 위치가 메시 편집 범위를 넘습니다.', '回転後の頂点位置がメッシュ編集の範囲を超えています。'],
    'Rotated vertices': ['회전한 정점', '回転した頂点'],
    'Selection size (%)': ['선택한 부분 크기 (%)', '選択範囲のサイズ (%)'],
    'Apply size': ['크기 적용', 'サイズを適用'],
    'Enter a percentage above 0. 100% keeps the current size.': ['0보다 큰 퍼센트를 입력하세요. 100%는 현재 크기를 유지합니다.', '0より大きい割合を入力してください。100%で現在のサイズを維持します。'],
    'The resized positions exceed the mesh editing range.': ['크기를 조절한 정점이 메시의 편집 범위를 넘습니다.', 'サイズ変更後の頂点がメッシュ編集の範囲を超えています。'],
    'Mesh deleter': ['메시 삭제 도구', 'メッシュ削除'], 'Mesh modify': ['메시 수정 도구', 'メッシュ編集'],
    'Load meshes': ['메시 목록 불러오기', 'メッシュ一覧を読み込む'], 'Mesh': ['메시', 'メッシュ'], 'Material / submesh': ['머티리얼 / 서브메시', 'マテリアル / サブメッシュ'],
    'Choose a mesh': ['메시 선택', 'メッシュを選択'], 'Brush radius': ['브러시 반경', 'ブラシ半径'],
    '{count} meshes': ['메시 {count}개', 'メッシュ{count}件'],
    'Paint': ['칠하기', '塗る'], 'Erase': ['지우기', '消す'], 'Undo': ['실행 취소', '元に戻す'],
    'Redo': ['다시 실행', 'やり直す'], 'Clear selection': ['선택 해제', '選択解除'],
    'Invert selection': ['선택 반전', '選択を反転'], 'Select all': ['모두 선택', 'すべて選択'],
    'Select connected': ['연결된 면 선택', 'つながった面を選択'], 'Connected faces': ['연결된 면 선택', 'つながった面を選択'],
    'UV island': ['UV 섬 선택', 'UVアイランド選択'],
    'Across UV seams': ['UV 경계도 연결', 'UV境界もつなぐ'],
    'Choose a face or vertex first.': ['먼저 면이나 정점을 선택하세요.', '先に面または頂点を選択してください。'],
    'Texture interaction': ['텍스처 조작', 'テクスチャ操作'], 'Move texture': ['텍스처 이동', 'テクスチャを移動'],
    'Brush': ['브러시', 'ブラシ'], 'Linked': ['연결', '接続'], 'Pan': ['이동', '移動'], 'Selection': ['선택', '選択'], 'Tool settings': ['도구 설정', 'ツール設定'],
    'Texture zoom': ['텍스처 확대', 'テクスチャ拡大'], 'Zoom in': ['확대', '拡大'], 'Zoom out': ['축소', '縮小'], 'Fit texture': ['텍스처 맞춤', 'テクスチャを全体表示'],
    'Scroll or pinch to zoom. Use Move texture, Alt-drag or right-drag to pan.': ['스크롤이나 두 손가락으로 확대합니다. 텍스처 이동 모드, Alt+드래그 또는 오른쪽 드래그로 이동합니다.', 'スクロールまたはピンチで拡大します。移動モード、Altドラッグまたは右ドラッグで移動します。'],
    'Connected selection stays in the selected material. Use the model to distinguish overlapping UVs.': ['연결 선택은 선택한 머티리얼 안에서 확장합니다. UV가 겹친 부분은 모델에서 직접 선택하면 구분할 수 있습니다.', '接続選択は選択中のマテリアル内で広がります。UVが重なる部分はモデル上で直接選択して区別できます。'],
    'Show UV lines': ['UV 선 표시', 'UV線を表示'], 'Texture image': ['텍스처 이미지', 'テクスチャ画像'],
    'Save mesh edits and open copy': ['메시 편집 저장 후 사본 열기', 'メッシュ編集を保存してコピーを開く'],
    'Open a model first.': ['먼저 모델을 여세요.', '先にモデルを開いてください。'],
    'Paint texture areas to remove their triangles. Overlapping UVs select all matching faces.': ['텍스처 위에 칠하면 해당 삼각형이 삭제 대상으로 선택됩니다. UV가 겹치는 면은 함께 선택됩니다.', 'テクスチャ上に塗って削除する三角形を選択します。UVが重なる面は一緒に選択されます。'],
    'Paint to select vertices, then edit positions or normalized weights.': ['칠해서 정점을 선택한 후 위치 또는 정규화된 웨이트를 편집하세요.', '塗って頂点を選択し、位置または正規化ウェイトを編集します。'],
    'Selected faces': ['선택된 면', '選択面'], 'Selected vertices': ['선택된 정점', '選択頂点'],
    'Position and weight edits': ['위치 및 웨이트 변경', '位置・ウェイト変更'],
    'Loading…': ['불러오는 중…', '読み込み中…'], 'Saving…': ['저장 중…', '保存中…'],
    'No UV coordinates are available. Select vertices by index.': ['UV 좌표가 없습니다. 정점 번호로 선택하세요.', 'UV座標がありません。頂点番号で選択してください。'],
    'No UV coordinates are available. Select faces on the 3D model.': ['UV 좌표가 없습니다. 3D 모델에서 직접 면을 선택하세요.', 'UV座標がありません。3Dモデル上で面を選択してください。'],
    'Vertex index': ['정점 번호', '頂点番号'], 'Select vertex': ['정점 선택', '頂点を選択'],
    'Position (mesh local XYZ)': ['위치 (메시 로컬 XYZ)', '位置（メッシュローカルXYZ）'],
    'Set vertex position': ['정점 위치 설정', '頂点位置を設定'], 'Translate selected vertices': ['선택 정점 이동', '選択頂点を移動'],
    'Bone': ['본', 'ボーン'], 'Weight': ['웨이트', 'ウェイト'], 'Weight mode': ['웨이트 편집 방식', 'ウェイトモード'],
    'Set': ['설정', '設定'], 'Add': ['더하기', '加算'], 'Subtract': ['빼기', '減算'], 'Smooth': ['부드럽게', '平滑化'],
    'Transfer from bone': ['원본 본에서 옮기기', '元ボーンから移す'], 'Source bone': ['원본 본', '元ボーン'],
    'Apply weights to selection': ['선택 영역 웨이트 적용', '選択領域に適用'],
    'Lock bone weights': ['본 웨이트 잠금', 'ボーンウェイトをロック'],
    'Locked bones retain their current weights. Remaining weights normalize to a total of 1, with at most four influences.': ['잠근 본의 웨이트를 유지하고 나머지를 합계 1로 정규화합니다. 정점당 최대 4개 본을 유지합니다.', 'ロックしたボーンの値を保持し、残りを合計1に正規化します。影響ボーンは最大4個です。'],
    'Choose one vertex for an absolute position.': ['절대 위치를 설정할 정점 하나를 선택하세요.', '絶対位置を設定する頂点を1つ選択してください。'],
    'Choose vertices first.': ['먼저 정점을 선택하세요.', '先に頂点を選択してください。'],
    'Select a different unlocked bone.': ['잠겨 있지 않은 다른 본을 선택하세요.', 'ロックされていない別のボーンを選んでください。'],
    'No writable skin weights are available.': ['편집할 수 있는 스킨 웨이트가 없습니다.', '編集可能なスキンウェイトがありません。'],
    'This model uses a position format that cannot be edited.': ['이 모델의 정점 위치 형식은 편집을 지원하지 않습니다.', 'この頂点位置形式は編集できません。'],
    'Restore mesh changes': ['메시 변경 초기화', 'メッシュ変更をリセット'],
    'Changes are temporary until saved. Original files are preserved.': ['저장 전까지 변경은 임시 상태이며 원본 파일은 보존됩니다.', '保存するまで変更は一時的です。元ファイルは保持されます。'],
    '3D editing': ['3D 편집', '3D編集'], 'Orbit model': ['모델 회전', 'モデルを回転'], 'Paint on model': ['모델에 칠하기', 'モデルに塗る'],
    'Pick vertices': ['정점 선택', '頂点を選択'], 'Move vertices in 3D': ['3D에서 정점 이동', '3Dで頂点を移動'],
    'Move selected vertices': ['선택 정점 이동', '選択頂点を移動'], 'Pick': ['선택', '選択'], 'Move': ['이동', '移動'], 'Step': ['간격', '移動量'], 'Move axis': ['이동 축', '移動軸'], 'Screen plane': ['화면 평면', '画面の平面'],
    'Move step': ['이동 간격', '移動量'], 'Centre (local XYZ)': ['중심 (로컬 XYZ)', '中心（ローカルXYZ）'],
    'Drag an axis arrow, or use the step buttons. Axis values use the source mesh coordinates.': ['축 화살표를 드래그하거나 간격 버튼으로 이동합니다. 축 값은 원본 메시 좌표를 사용합니다.', '軸の矢印をドラッグするか、移動量ボタンで動かします。軸は元メッシュの座標です。'],
    'Enter a positive move distance.': ['0보다 큰 이동 간격을 입력하세요.', '0より大きい移動量を入力してください。'],
    'Move vertices at the same position together': ['같은 위치 정점 함께 이동', '同じ位置の頂点も一緒に移動'],
    '(+{count} at the same position)': ['(같은 위치 정점 +{count})', '(同じ位置の頂点 +{count})'],
    'UV seams and material borders split one point into several vertices. Moving one also moves the others, including copies in other materials or on deleted faces, so the surface stays closed. Selection and weights are unchanged.': ['UV 경계나 머티리얼 경계에서는 한 점이 여러 정점으로 나뉩니다. 하나를 옮기면 다른 머티리얼이나 삭제된 면에 있는 복사본까지 함께 옮겨 표면이 벌어지지 않습니다. 선택과 웨이트는 바뀌지 않습니다.', 'UV境界やマテリアル境界では1つの点が複数の頂点に分かれます。1つを動かすと、他のマテリアルや削除した面にあるコピーも一緒に動き、面が開きません。選択とウェイトは変わりません。'],
    'Show selection on model': ['모델에 선택 영역 표시', 'モデルに選択範囲を表示'], 'Show vertex targets': ['정점 선택점 표시', '頂点の選択点を表示'],
    'Delete selected faces': ['선택한 면 삭제', '選択面を削除'], 'Save mesh copy': ['메시 사본 저장', 'メッシュコピーを保存'],
    'Saved copies keep their version. Undo restores the live mesh; save again to create a restored copy.': ['저장한 사본은 해당 버전을 유지합니다. 실행 취소로 화면의 메시를 복구한 후 다시 저장하면 복구한 사본이 만들어집니다.', '保存コピーはそのバージョンを保持します。元に戻すと表示中のメッシュが復元され、再保存で復元コピーを作成できます。'],
    'Paint selects faces. Delete selected faces removes them from the model. Ctrl/Cmd+Z restores the mesh.': ['칠하면 면이 선택됩니다. 선택한 면 삭제를 누르면 모델에서도 삭제됩니다. Ctrl/Cmd+Z로 메시를 복구할 수 있습니다.', '塗ると面を選択します。「選択面を削除」でモデルから削除します。Ctrl/Cmd+Zでメッシュを復元します。'],
    'Use Alt or right-drag to orbit while editing. Shift-click adds or removes vertices.': ['편집 중 Alt 또는 오른쪽 드래그로 모델을 회전합니다. Shift+클릭으로 정점을 추가하거나 해제합니다.', '編集中はAltまたは右ドラッグで回転できます。Shift+クリックで頂点の選択を追加・解除します。'],
    'Deleted faces': ['삭제한 면', '削除面'], '3D mapping unavailable for this mesh. UV editing remains available.': ['이 메시의 정확한 3D 편집 연결을 사용할 수 없습니다. UV 편집은 사용할 수 있습니다.', 'このメッシュの正確な3D編集対応がありません。UV編集は利用できます。'],
    'Mesh editing failed.': ['메시 편집에 실패했습니다.', 'メッシュ編集に失敗しました。'],
    'The mesh recipe is invalid.': ['메시 편집 설정이 올바르지 않습니다.', 'メッシュ編集レシピが無効です。'],
    'The mesh recipe exceeds the undo history limit.': ['메시 편집 설정이 실행 취소 기록의 크기 제한을 넘습니다.', 'メッシュ編集レシピが元に戻す履歴の上限を超えています。'],
    'Wait for mesh editing to finish before restoring a recipe.': ['메시 작업이 끝난 뒤 편집 설정을 불러오세요.', 'メッシュの処理が完了してからレシピを復元してください。'],
    'The model changed while restoring mesh edits.': ['메시 편집을 복원하는 동안 모델이 바뀌었습니다.', 'メッシュ編集の復元中にモデルが変更されました。'],
    'This mesh exceeds the UV editor vertex limit or has no inline vertices.': ['이 메시의 정점 수가 UV 편집 한도를 초과했거나 자체 정점 데이터가 없습니다.', 'UV編集の頂点数上限を超えているか、メッシュ内に頂点データがありません。'],
    'This shared mesh has inconsistent skin bindings.': ['이 공유 메시의 스킨 바인딩이 서로 다릅니다.', 'この共有メッシュのスキンバインディングが一致しません。'],
    'This mesh has unsupported vertex positions.': ['이 메시의 정점 위치 형식은 지원되지 않습니다.', 'このメッシュの頂点位置形式には対応していません。'],
    'Open the original face file explicitly with the model to edit its geometry or skin weights.': ['얼굴의 형상이나 스킨 웨이트를 편집하려면 얼굴 원본 파일을 모델과 함께 여세요.', '顔の形状やスキンウェイトを編集するには、元の顔ファイルをモデルと一緒に開いてください。'],
    'Paint or change at least one vertex before saving.': ['저장하기 전에 칠하거나 정점을 하나 이상 변경하세요.', '保存する前に塗るか、頂点を1つ以上変更してください。'],
    'An original model changed after opening. Reopen it before saving.': ['열어 둔 원본 모델 파일이 바뀌었습니다. 다시 연 뒤 저장하세요.', '開いた後に元のモデルが変わりました。開き直してから保存してください。'],
    'This ZIP contains alternative model copies. Open an individual Unity bundle to edit mesh vertices or weights.': ['이 ZIP에는 모델의 여러 버전이 있습니다. 정점이나 웨이트를 편집하려면 개별 Unity 번들을 여세요.', 'このZIPには複数のモデル版が含まれています。頂点やウェイトを編集するには個別のUnityバンドルを開いてください。'],
    'Mesh correspondence between platform or Rina variants is not verified. Open an individual Unity bundle before mesh editing.': ['플랫폼 또는 리나 버전 간 메시 대응을 확인할 수 없습니다. 개별 Unity 번들을 열어 메시를 편집하세요.', 'プラットフォームまたは璃奈の別バージョン間でメッシュの対応を確認できません。個別のUnityバンドルを開いて編集してください。'],
    'This mesh is not bound to the editable 3D preview.': ['이 메시는 편집 가능한 3D 미리보기에 연결되어 있지 않습니다.', 'このメッシュは編集可能な3Dプレビューに関連付けられていません。']
  };
  function translated(key, external) { var text = external ? external(key) : key, lang = (document.documentElement.lang || 'en').slice(0, 2); return text !== key ? text : WORDS[key] && (lang === 'ko' || lang === 'ja') ? WORDS[key][lang === 'ko' ? 0 : 1] : key; }
  function clone(x) { return JSON.parse(JSON.stringify(x)); }
  function normalizedRotation(value) {
    var length = Math.hypot.apply(null, value);
    if (!Number.isFinite(length) || length < 1e-12) return null;
    var scale = (value[3] < 0 ? -1 : 1) / length;
    return value.map(function (part) { return part * scale; });
  }
  function composeRotation(turn, previous) {
    if (!previous) return turn;
    var x = turn[0], y = turn[1], z = turn[2], w = turn[3];
    var a = previous[0], b = previous[1], c = previous[2], d = previous[3];
    return normalizedRotation([w * a + x * d + y * c - z * b,
      w * b - x * c + y * d + z * a, w * c + x * b - y * a + z * d, w * d - x * a - y * b - z * c]);
  }
  function selectionPivot(vertices, positionOf) {
    var low = [Infinity, Infinity, Infinity], high = [-Infinity, -Infinity, -Infinity];
    vertices.forEach(function (vertex) {
      positionOf(vertex).forEach(function (value, axis) {
        low[axis] = Math.min(low[axis], value); high[axis] = Math.max(high[axis], value);
      });
    });
    return low.map(function (value, axis) { return (value + high[axis]) / 2; });
  }
  function samePoint(a, b) { return a.every(function (value, axis) { return Math.abs(value - b[axis]) <= 1e-12; }); }
  function normalize(values, locks, old) {
    var merged = {}, fixed = {}, slots = 4, fixedTotal = 0;
    (values || []).forEach(function (v) { if (v[1] > 0) merged[v[0]] = (merged[v[0]] || 0) + v[1]; });
    (old || []).forEach(function (v) { if (locks && locks[v[0]] && v[1] > 0) { fixed[v[0]] = v[1]; fixedTotal += v[1]; slots--; } });
    var candidates = Object.keys(merged).filter(function (i) { return !locks || !locks[i]; }).map(function (i) { return [+i, merged[i]]; });
    candidates.sort(function (a, b) { return b[1] - a[1] || a[0] - b[0]; }); candidates = candidates.slice(0, Math.max(0, slots));
    var total = candidates.reduce(function (sum, v) { return sum + v[1]; }, 0), remaining = Math.max(0, 1 - fixedTotal);
    if (remaining > 1e-8 && total <= 1e-12) return old ? clone(old) : [];
    var result = Object.keys(fixed).map(function (i) { return [+i, fixed[i]]; });
    candidates.forEach(function (v) { if (remaining > 1e-8 && total > 0) result.push([v[0], v[1] / total * remaining]); });
    return result.sort(function (a, b) { return b[1] - a[1] || a[0] - b[0]; });
  }
  function redistributeInfluence(old, bone, requested, locks, supplied) {
    locks = locks || {};
    if (locks[bone]) return clone(old);
    var values = {}, lockedTotal = 0;
    old.forEach(function (pair) { values[pair[0]] = pair[1]; if (locks[pair[0]]) lockedTotal += pair[1]; });
    if (old.filter(function (pair) { return locks[pair[0]] && pair[1] > 0; }).length >= 4 || lockedTotal >= 1 - 1e-8) return clone(old);
    if (supplied) Object.keys(supplied).forEach(function (i) { values[i] = supplied[i]; });
    var target = Math.max(0, Math.min(1 - lockedTotal, requested));
    var otherTotal = Object.keys(values).reduce(function (sum, i) { return sum + (+i !== bone && !locks[i] ? values[i] : 0); }, 0);
    var remainder = Math.max(0, 1 - lockedTotal - target);
    Object.keys(values).forEach(function (i) { if (+i !== bone && !locks[i]) values[i] = otherTotal ? values[i] / otherTotal * remainder : 0; }); values[bone] = target;
    var priorityLocks = {}, lockedCount = 0; Object.keys(locks).forEach(function (i) { priorityLocks[i] = true; if (values[i] > 0) lockedCount++; });
    var otherPositive = Object.keys(values).some(function (i) { return +i !== bone && !locks[i] && values[i] > 0; });
    if (target > 0) {
      // Reserve a slot and the requested weight for the painted bone. Adding
      // a fifth influence must not silently discard the newly painted bone.
      if (lockedCount >= 3) target = Math.max(0, 1 - lockedTotal);
      if (otherPositive || Math.abs(target + lockedTotal - 1) < 1e-8) {
        priorityLocks[bone] = true; values[bone] = target;
        var priorityOld = old.filter(function (pair) { return pair[0] !== bone; }).concat([[bone, target]]);
        return normalize(Object.keys(values).map(function (i) { return [+i, values[i]]; }), priorityLocks, priorityOld);
      }
      return clone(old);
    }
    return normalize(Object.keys(values).map(function (i) { return [+i, values[i]]; }), locks, old);
  }
  function pointSegment(x, y, a, b) {
    var dx = b[0] - a[0], dy = b[1] - a[1], length = dx * dx + dy * dy;
    var u = length ? Math.max(0, Math.min(1, ((x - a[0]) * dx + (y - a[1]) * dy) / length)) : 0;
    return Math.hypot(x - a[0] - u * dx, y - a[1] - u * dy);
  }
  function intersects(x, y, radius, a, b, c) {
    function sign(p, q) { return (x - q[0]) * (p[1] - q[1]) - (p[0] - q[0]) * (y - q[1]); }
    var d1 = sign(a, b), d2 = sign(b, c), d3 = sign(c, a), area = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    if (Math.abs(area) > 1e-12 && !((d1 < 0 || d2 < 0 || d3 < 0) && (d1 > 0 || d2 > 0 || d3 > 0))) return true;
    return Math.min(pointSegment(x, y, a, b), pointSegment(x, y, b, c), pointSegment(x, y, c, a)) <= radius;
  }
  // A face component crosses shared edges, never a lone touching vertex. UV
  // seams may duplicate vertices; join only a unique oppositely oriented edge
  // with the same source positions and skin bindings, not coincident shells.
  function buildFaceConnectivity(data, seams, matchUV) {
    var faces = data.triangles || [], positions = data.positions || [], skin = data.skin || [], neighbors = faces.map(function () { return []; });
    var indexed = new Map(), geometric = seams ? new Map() : null, canonical = seams ? new Map() : null, vertexKeys = [], faceKeys = [], stride = positions.length + 1;
    function vertexKey(index) {
      if (vertexKeys[index] !== undefined) return vertexKeys[index];
      var weights = (skin[index] || []).slice().sort(function (a, b) { return a[0] - b[0]; });
      var signature = JSON.stringify([positions[index], weights, matchUV ? data.uv[index] : null]), id = canonical.get(signature);
      if (id === undefined) { id = canonical.size; canonical.set(signature, id); }
      return vertexKeys[index] = id;
    }
    function add(map, key, value) { var entries = map.get(key); if (entries) entries.push(value); else map.set(key, [value]); }
    function connect(a, b) { if (a !== b) { neighbors[a].push(b); neighbors[b].push(a); } }
    faces.forEach(function (face, index) {
      var keys = seams ? face.map(vertexKey) : null; if (keys) faceKeys[index] = keys.slice().sort(function (a, b) { return a - b; }).join('|');
      for (var edge = 0; edge < 3; edge++) {
        var a = face[edge], b = face[(edge + 1) % 3]; if (a === b) continue;
        var key = Math.min(a, b) * stride + Math.max(a, b); add(indexed, key, index);
        if (geometric && keys[edge] !== keys[(edge + 1) % 3]) {
          var first = keys[edge], second = keys[(edge + 1) % 3], forward = first < second;
          add(geometric, Math.min(first, second) * stride + Math.max(first, second), { face: index, forward: forward, indexed: key });
        }
      }
    });
    indexed.forEach(function (entries) { for (var i = 1; i < entries.length; i++) connect(entries[0], entries[i]); });
    if (geometric) geometric.forEach(function (entries) {
      if (entries.length !== 2) return;
      var a = entries[0], b = entries[1];
      if (a.indexed !== b.indexed && a.forward !== b.forward && faceKeys[a.face] !== faceKeys[b.face]) connect(a.face, b.face);
    });
    return neighbors;
  }
  function connectedFaces(graph, seeds, accept) {
    var visited = new Set(), queue = [];
    (seeds || []).forEach(function (face) { if (Number.isInteger(face) && face >= 0 && face < graph.length && (!accept || accept(face)) && !visited.has(face)) { visited.add(face); queue.push(face); } });
    for (var index = 0; index < queue.length; index++) (graph[queue[index]] || []).forEach(function (face) {
      if (!visited.has(face) && (!accept || accept(face))) { visited.add(face); queue.push(face); }
    });
    return queue;
  }
  // Game meshes split a vertex wherever its UV, normal or material differs, so
  // a seam keeps two or more vertices at one point. Two vertices of one mesh
  // are at the same position when their current positions differ by at most
  // SAME_POSITION_TOLERANCE model units on every axis; groups are the
  // connected components. The tolerance is absolute: float32 steps shrink
  // towards zero (a real Hair seam pair 3.6e-9 apart is ten million steps),
  // and a move both copies share keeps their absolute gap, so a group moved
  // together stays a group. Real costumes (499 meshes in 40 models): 113,025
  // seams are bit-identical; 5e-7 adds 666 groups (1,278 of the 1,367
  // seam-like copies closer than 4e-6 join), puts no triangle edge inside a
  // group and spans at most 4.9e-7 on one axis. The closest distinct
  // vertices (two corners of one triangle) are 1.2e-6 apart on their widest
  // axis. Every pair within four float32 steps below 2 is within 5e-7.
  var SAME_POSITION_TOLERANCE = 5e-7, SAME_POSITION_CELL = 1 / 524288;
  function buildPositionGroups(count, positionAt, tolerance) {
    tolerance = tolerance === undefined ? SAME_POSITION_TOLERANCE : Math.max(0, +tolerance || 0);
    // Spatial hash over power-of-two cells wider than the tolerance, hashed to
    // an integer. A neighbour within the tolerance is in this cell or, near
    // its edge, the next one. Collisions only add candidates; every candidate
    // is compared on all three axes.
    // Each hash keeps its vertices in buckets, one per connected component
    // (components only ever merge, so a bucket stays one component). A vertex
    // skips buckets of its own component and stops a bucket at the first
    // member within the tolerance: one match joins the whole bucket. So many
    // copies at one point, or a dense cluster of near copies (a collapsed or
    // shrunken part), cost one comparison each instead of the whole cell.
    // Each bucket keeps the box of its members; a vertex farther than the
    // tolerance from the box on any axis skips the bucket (no member can
    // match: rounded differences are monotonic), so a big bucket of copies
    // costs nothing to the separate vertices beside it.
    // A vertex opens a new bucket in its cell only when it matched none of
    // the cell's vertices, so the first vertices of a cell's buckets are
    // pairwise more than the tolerance apart: a 2^-19 cell (3.8 tolerances
    // wide) holds at most 4^3 buckets, and a vertex visits at most 8 cells of
    // them (plus hash collisions), however many separate components crowd a
    // small region. `visits` counts bucket visits in scans, `compares` member
    // tests.
    // Exact copies are collapsed first: vertices whose three values are equal
    // (-0 equals +0, as in the comparison) share one point, the hash runs on
    // the `distinct` points, and every copy takes its point's group. A copy is
    // within the tolerance of exactly the vertices its point is, so the groups
    // are the same; only the work shrinks: copies inside a hollow part's box
    // (a shell shrunk around them) no longer each walk the whole part.
    // Points are numbered in order of first use, so their order follows the
    // lowest vertex of each point. A position with a non-finite value equals
    // nothing, not even itself, and keeps a point of its own.
    var cell = SAME_POSITION_CELL; while (cell <= tolerance) cell *= 2;
    var coords = new Float64Array(count * 3), pointOf = new Int32Array(count), distinct = 0, exact = new Map(), sameKey = new Int32Array(count);
    var bits = new Float64Array(1), words = new Int32Array(bits.buffer), joined = false;
    // Hashes a value's bits; adding 0 turns -0 into +0 first.
    function mix(h, value) { bits[0] = value + 0; return Math.imul(h ^ words[0], 0x5bd1e995) ^ Math.imul(words[1], 0x27d4eb2d); }
    for (var v = 0; v < count; v++) {
      var p = positionAt(v), px = +p[0], py = +p[1], pz = +p[2], finite = isFinite(px) && isFinite(py) && isFinite(pz), point = -1, key = 0, first = -1;
      if (finite) {
        key = mix(mix(mix(0x9747b28c, px), py), pz); first = exact.get(key); if (first === undefined) first = -1;
        for (var same = first; same >= 0; same = sameKey[same]) if (coords[same * 3] === px && coords[same * 3 + 1] === py && coords[same * 3 + 2] === pz) { point = same; break; }
      }
      if (point >= 0) joined = true;
      else {
        point = distinct++; coords[point * 3] = px; coords[point * 3 + 1] = py; coords[point * 3 + 2] = pz;
        sameKey[point] = first; if (finite) exact.set(key, point);
      }
      pointOf[v] = point;
    }
    var parent = new Int32Array(distinct), next = new Int32Array(distinct), heads = new Map(), compares = 0, visits = 0;
    var bucketCount = 0, bucketRep = new Int32Array(distinct), bucketHead = new Int32Array(distinct), bucketTail = new Int32Array(distinct), bucketNext = new Int32Array(distinct), box = new Float64Array(distinct * 6);
    function root(v) { while (parent[v] !== v) { parent[v] = parent[parent[v]]; v = parent[v]; } return v; }
    function join(a, b) { a = root(a); b = root(b); if (a !== b) { if (b < a) { var swap = a; a = b; b = swap; } parent[b] = a; joined = true; } }
    function hash(x, y, z) { return Math.imul(x | 0, 73856093) ^ Math.imul(y | 0, 19349663) ^ Math.imul(z | 0, 83492791); }
    function scan(v, x, y, z) {
      var first = heads.get(hash(x, y, z)), vx = coords[v * 3], vy = coords[v * 3 + 1], vz = coords[v * 3 + 2];
      for (var bucket = first === undefined ? -1 : first; bucket >= 0; bucket = bucketNext[bucket]) {
        visits++; var b = bucket * 6;
        if (root(bucketRep[bucket]) === root(v)) continue;
        if (box[b] - vx > tolerance || vx - box[b + 3] > tolerance || box[b + 1] - vy > tolerance || vy - box[b + 4] > tolerance || box[b + 2] - vz > tolerance || vz - box[b + 5] > tolerance) continue;
        for (var other = bucketHead[bucket]; other >= 0; other = next[other]) {
          compares++;
          if (Math.abs(coords[other * 3] - vx) <= tolerance && Math.abs(coords[other * 3 + 1] - vy) <= tolerance && Math.abs(coords[other * 3 + 2] - vz) <= tolerance) { join(other, v); break; }
        }
      }
    }
    // Widens bucket target's box by another box (low corner at low, high at high, in values).
    function grow(target, values, low, high) { for (var axis = 0; axis < 3; axis++) { var t = target * 6 + axis; if (values[low + axis] < box[t]) box[t] = values[low + axis]; if (values[high + axis] > box[t + 3]) box[t + 3] = values[high + axis]; } }
    // Adds v to its hash, newest first, in its component's bucket; buckets
    // that v's matches merged into one component become one bucket. (It walks
    // the list v's scan of its own cell just walked, so it adds no visits.)
    function insert(v, key) {
      var first = heads.get(key), rv = root(v), target = -1, previous = -1;
      for (var bucket = first === undefined ? -1 : first; bucket >= 0;) {
        var following = bucketNext[bucket];
        if (root(bucketRep[bucket]) === rv) {
          if (target < 0) target = bucket;
          else {
            next[bucketTail[target]] = bucketHead[bucket]; bucketTail[target] = bucketTail[bucket]; bucketNext[previous] = following;
            grow(target, box, bucket * 6, bucket * 6 + 3); bucket = following; continue;
          }
        }
        previous = bucket; bucket = following;
      }
      if (target >= 0) { next[v] = bucketHead[target]; bucketHead[target] = v; grow(target, coords, v * 3, v * 3); return; }
      target = bucketCount++; bucketRep[target] = v; bucketHead[target] = v; bucketTail[target] = v; next[v] = -1;
      for (var axis = 0; axis < 3; axis++) box[target * 6 + axis] = box[target * 6 + 3 + axis] = coords[v * 3 + axis];
      bucketNext[target] = first === undefined ? -1 : first; heads.set(key, target);
    }
    for (var d = 0; d < distinct; d++) {
      parent[d] = d; px = coords[d * 3]; py = coords[d * 3 + 1]; pz = coords[d * 3 + 2];
      // A non-finite value matches nothing: its point is never scanned or stored.
      if (!(isFinite(px) && isFinite(py) && isFinite(pz))) continue;
      // The loops count neighbour offsets, not cell numbers: beyond 2^53
      // cells (|value| > 1.7e10) cx + 1 === cx, and a cell-number loop never ended.
      var cx = Math.floor(px / cell), cy = Math.floor(py / cell), cz = Math.floor(pz / cell), x0 = 0, x1 = 0, y0 = 0, y1 = 0, z0 = 0, z1 = 0;
      if (tolerance > 0) {
        if (px - cx * cell <= tolerance) x0 = -1; if ((cx + 1) * cell - px <= tolerance) x1 = 1;
        if (py - cy * cell <= tolerance) y0 = -1; if ((cy + 1) * cell - py <= tolerance) y1 = 1;
        if (pz - cz * cell <= tolerance) z0 = -1; if ((cz + 1) * cell - pz <= tolerance) z1 = 1;
      }
      for (var x = x0; x <= x1; x++) for (var y = y0; y <= y1; y++) for (var z = z0; z <= z1; z++) scan(d, cx + x, cy + y, cz + z);
      insert(d, hash(cx, cy, cz));
    }
    // A point's root is its component's lowest point, which holds the lowest
    // vertex, so groups and members come out ascending.
    var groupOf = new Int32Array(count).fill(-1), groups = [];
    if (joined) {
      var byRoot = new Map();
      for (var vertex = 0; vertex < count; vertex++) { var r = root(pointOf[vertex]), members = byRoot.get(r); if (members) members.push(vertex); else byRoot.set(r, [vertex]); }
      byRoot.forEach(function (list) { if (list.length > 1) { list.forEach(function (member) { groupOf[member] = groups.length; }); groups.push(list); } });
    }
    return { count: count, tolerance: tolerance, groupOf: groupOf, groups: groups, compares: compares, visits: visits, distinct: distinct };
  }
  // The vertices that move with `vertices` (the chosen ones): every other
  // member of their groups. `groups` lists each touched group with its chosen
  // members; a partner copies the movement of its group's first chosen vertex.
  function samePositionPartners(index, vertices) {
    var chosen = new Set(), partners = [], seeds = new Map(), groups = [], seen = new Set();
    Array.from(vertices || []).forEach(function (v) { v = +v; if (Number.isInteger(v) && v >= 0 && v < index.count) chosen.add(v); });
    Array.from(chosen).sort(function (a, b) { return a - b; }).forEach(function (v) {
      var group = index.groupOf[v]; if (group < 0 || seen.has(group)) return; seen.add(group);
      var members = index.groups[group], picked = members.filter(function (member) { return chosen.has(member); });
      members.forEach(function (member) { if (!chosen.has(member)) { partners.push(member); seeds.set(member, picked[0]); } });
      groups.push({ members: members.slice(), chosen: picked });
    });
    return { partners: partners, seeds: seeds, groups: groups };
  }
  function clampView(view) {
    var zoom = Math.max(1, Math.min(16, +view.zoom || 1));
    return { zoom: zoom, x: Math.max(1 - zoom, Math.min(0, +view.x || 0)), y: Math.max(1 - zoom, Math.min(0, +view.y || 0)) };
  }
  function uvToView(point, view) { return [view.x + point[0] * view.zoom, view.y + (1 - point[1]) * view.zoom]; }
  function viewToUv(point, view) { return [(point[0] - view.x) / view.zoom, 1 - (point[1] - view.y) / view.zoom]; }
  function zoomView(view, zoom, anchor) {
    anchor = anchor || [.5, .5]; var uv = viewToUv(anchor, view), result = { zoom: Math.max(1, Math.min(16, zoom)) };
    result.x = anchor[0] - uv[0] * result.zoom; result.y = anchor[1] - (1 - uv[1]) * result.zoom; return clampView(result);
  }
  function create(options) {
    options = options || {};
    var holder = document.getElementById('viewer-control-panel'); if (!holder) return null;
    var token = null, records = [], cache = {}, panels = [], disposed = false, busy = false, request = 0, lastSaved = null, editRevision = 0;
    var listeners = [], labels = [], titles = [], accessibleLabels = [], history = [], future = [], historyBytes = 0, activePanel = null, runtimeEngine = null, runtimeGesture = null, savedToken = null, savedFingerprint = null, uvCursor = null;
    function t(key) { return translated(key, options.translate); }
    function interactive() { return !options.isInteractive || options.isInteractive(); }
    function el(tag, parent, key) { var e = document.createElement(tag); if (key) { e.textContent = t(key); labels.push([e, key]); } if (parent) parent.appendChild(e); return e; }
    // Tooltips follow a language switch like labels: a key, or a function for composed text.
    function titled(e, text) { e.title = typeof text === 'function' ? text() : t(text); titles.push([e, text]); return e; }
    function ariaLabel(e, key) { e.setAttribute('aria-label', t(key)); accessibleLabels.push([e, key]); }
    function on(e, type, handler) { e.addEventListener(type, handler); listeners.push(function () { e.removeEventListener(type, handler); }); }
    function button(parent, key, handler) { var b = el('button', parent, key); b.type = 'button'; on(b, 'click', handler); return b; }
    function select(parent, key, values) { var label = el('label', parent), span = el('span', label, key), s = el('select', label); span.style.display = 'block'; (values || []).forEach(function (entry) { var o = el('option', s, entry[1]); o.value = entry[0]; }); return s; }
    function numeric(parent, key, initial, min, max, step) { var label = el('label', parent); el('span', label, key); var input = el('input', label); input.type = 'number'; input.value = initial; input.min = min; input.max = max; input.step = step; if (window.ViewerSignedInputs) window.ViewerSignedInputs.attach(input, { width: '7rem' }); return input; }
    var style = el('style', document.head); style.textContent = '.viewer-mesh-tools .mesh-row{display:flex;gap:.5rem;align-items:end;flex-wrap:wrap;margin:.6rem 0}.viewer-mesh-tools label{display:flex;gap:.35rem;align-items:center;flex-wrap:wrap}.viewer-mesh-tools .mesh-row>label{min-width:0;max-width:100%}.viewer-mesh-tools select{max-width:100%;min-width:0}.viewer-mesh-tools canvas{display:block;width:100%;height:auto;max-width:640px;aspect-ratio:1;touch-action:none;background:repeating-conic-gradient(#28313f 0% 25%,#323e50 0% 50%) 50%/20px 20px;border:1px solid #667085;border-radius:.35rem;cursor:crosshair}.viewer-mesh-tools input[type=number]{max-width:7rem}.viewer-mesh-tools .mesh-weights{display:grid;grid-template-columns:repeat(auto-fit,minmax(90px,1fr));max-height:8rem;overflow:auto}.viewer-mesh-tools .mesh-weights label{font-size:.82rem}.viewer-mesh-tools .mesh-value-table{white-space:pre-wrap;font-size:.85rem;overflow-wrap:anywhere}.viewer-mesh-tools .mesh-save{width:100%;margin-top:.6rem}.viewer-mesh-tools summary{min-height:44px}.viewer-mesh-tools .mesh-error{color:#f49595}.viewer-mesh-tools fieldset{min-width:0;border:1px solid #667085;border-radius:.35rem;margin:.6rem 0;padding:.5rem}';
    style.textContent += '.viewer-mesh-tools .mesh-transform-tools{min-width:0;border:1px solid var(--line,#667085);border-radius:6px;padding:5px;display:flex;flex-direction:column;gap:4px}.viewer-mesh-tools .mesh-transform-row{display:flex;flex-wrap:wrap;align-items:center;gap:4px;min-width:0}.viewer-mesh-tools .mesh-transform-tools button{margin:0;min-width:32px;min-height:32px;padding:4px 7px;white-space:nowrap;font-size:12px;line-height:1.2}.viewer-mesh-tools .mesh-transform-tools button[aria-pressed=true]{border-color:var(--accent,#315fbc);box-shadow:inset 0 0 0 1px var(--accent,#315fbc)}.viewer-mesh-tools .mesh-transform-tools label{min-width:0;display:inline-flex;flex-wrap:nowrap;font-size:12px;gap:4px}.viewer-mesh-tools .mesh-transform-tools select{max-width:124px;min-height:32px;margin:0;padding:4px}.viewer-mesh-tools .mesh-transform-tools input{width:82px;min-width:0;min-height:32px;margin:0;padding:4px}.viewer-mesh-tools .mesh-transform-note{font-size:11px;line-height:1.3;margin:0;overflow-wrap:anywhere}.viewer-mesh-tools .mesh-transform-row[hidden]{display:none}.viewer-mesh-tools .mesh-transform-axis-x{color:#c53247}.viewer-mesh-tools .mesh-transform-axis-y{color:#147b4d}.viewer-mesh-tools .mesh-transform-axis-z{color:#255fc7}@media(pointer:coarse){.viewer-mesh-tools .mesh-transform-tools button,.viewer-mesh-tools .mesh-transform-tools select,.viewer-mesh-tools .mesh-transform-tools input{min-height:44px}.viewer-mesh-tools .mesh-transform-tools button{min-width:44px}}';
    style.textContent += '.viewer-mesh-tools.texture-pane-expanded .mesh-transform-tools,.viewer-mesh-tools .mesh-transform-tools [hidden]{display:none!important}.viewer-mesh-tools .mesh-transform-axis-label>span{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%)}';
    style.textContent += '.viewer-mesh-tools .mesh-transform-tools select{width:104px;max-width:104px;font-size:12px}.viewer-mesh-tools .mesh-transform-tools input{width:64px;font-size:12px}';
    style.textContent += '.viewer-mesh-tools .mesh-transform-modes>.mesh-transform-axis-label{flex:1 1 72px;max-width:104px}.viewer-mesh-tools .mesh-transform-modes>.mesh-transform-axis-label>select{width:100%}.viewer-mesh-tools .mesh-rotate-fields>.mesh-transform-axis-label>select{width:44px}.viewer-mesh-tools .mesh-rotate-fields .viewer-signed-number-entry{max-width:88px}';
    style.textContent += '.viewer-mesh-tools .mesh-transform-tools .mesh-together-label{display:flex;align-items:center;gap:6px;min-height:32px;max-width:100%;flex-wrap:nowrap;cursor:pointer}.viewer-mesh-tools .mesh-transform-tools input[type=checkbox]{width:16px;height:16px;min-width:16px;min-height:16px;margin:0;padding:0;flex:none}.viewer-mesh-tools .mesh-together-label>span{min-width:0;overflow-wrap:anywhere}@media(pointer:coarse){.viewer-mesh-tools .mesh-together-label,.viewer-mesh-tools .mesh-transform-tools .mesh-together-label{min-height:44px}.viewer-mesh-tools .mesh-together-label>input[type=checkbox]{width:22px;height:22px;min-width:22px;min-height:22px}}';
    style.textContent += '.viewer-mesh-tools .uv-short-workspace .uv-edit-toolbar>.mesh-reset{width:auto;min-width:0;flex:0 1 auto;font-size:12px;white-space:normal}#viewer-mesh-deleter .uv-short-rail .uv-edit-toolbar{grid-template-columns:repeat(4,minmax(0,1fr))}.viewer-mesh-tools .uv-short-rail .uv-edit-toolbar>.mesh-reset{grid-column:1/-1;width:100%}';
    async function api(route, payload) {
      var response = await fetch('/api/viewer/mesh/' + route, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
      var result = await response.json(); if (!response.ok || result.error) throw new Error(result.error || 'Mesh editing failed.'); return result;
    }
    function key(mesh) { return JSON.stringify({ source: mesh.source, file: mesh.file, id: mesh.id }); }
    function current(panel) { return cache[panel.mesh.value] || null; }
    function snapshot() { var out = {}; Object.keys(cache).forEach(function (k) { var m = cache[k]; out[k] = { deleted: Array.from(m.deleted), marked: Array.from(m.marked || []), selected: Array.from(m.selected), positions: clone(m.positions), weights: clone(m.weights), rotations: clone(m.rotations) }; }); return out; }
    function remember(value) { value = typeof value === 'string' ? value : JSON.stringify(snapshot()); history.push(value); historyBytes += value.length; while (history.length > 24 || historyBytes > 8 * 1024 * 1024) historyBytes -= history.shift().length; future = []; }
    function geometryChanged(m) { m.geometryRevision = (m.geometryRevision || 0) + 1; }
    // Counts writes of current positions only (not weights, deleted faces or
    // the selection), so the same-position groups are rebuilt only when a
    // position may have changed.
    function positionsChanged(m) { m.positionRevision = (m.positionRevision || 0) + 1; }
    // Whether two position-edit sets give every vertex the same current position.
    function samePositions(m, a, b) {
      if (a === b) return true;
      return Object.keys(a).concat(Object.keys(b)).every(function (vertex) {
        var x = a[vertex] || m.data.positions[vertex], y = b[vertex] || m.data.positions[vertex];
        return !!x && !!y && x[0] === y[0] && x[1] === y[1] && x[2] === y[2];
      });
    }
    // Same-position groups follow the current positions. The index is rebuilt
    // once per position revision; a drag freezes the groups it started with.
    var groupStats = { builds: 0, lastBuildMs: 0, lastBuildVertices: 0, lookups: 0 };
    // Vertex selections count their changes, so the partner lookup is reused
    // until the selection or the position groups change (paint strokes and
    // other redraws would otherwise repeat it on every pointer move).
    function selectionSet(values) {
      var set = new Set(values || []); set.revision = 0;
      set.add = function (value) { if (!Set.prototype.has.call(set, value)) set.revision++; return Set.prototype.add.call(set, value); };
      set.delete = function (value) { var removed = Set.prototype.delete.call(set, value); if (removed) set.revision++; return removed; };
      set.clear = function () { if (set.size) set.revision++; Set.prototype.clear.call(set); };
      return set;
    }
    function currentPosition(m, vertex) { return m.positions[vertex] || m.data.positions[vertex]; }
    function positionIndex(m) {
      if (!m.positionGroups || m.positionGroups.revision !== m.positionRevision) {
        var started = performance.now(), index = buildPositionGroups(m.data.positions.length, function (vertex) { return currentPosition(m, vertex); });
        groupStats.builds++; groupStats.lastBuildMs = performance.now() - started; groupStats.lastBuildVertices = index.count;
        m.positionGroups = { revision: m.positionRevision, index: index };
      }
      return m.positionGroups.index;
    }
    function movesTogether(panel) { return !!(panel && panel.modify && panel.moveTogether); }
    function samePosition(panel, m) {
      if (!m || !movesTogether(panel) || !m.selected.size) return null;
      if (runtimeGesture && runtimeGesture.together && runtimeGesture.together.mesh === m) return runtimeGesture.together.value;
      var index = positionIndex(m), selected = m.selected, cached = m.partnerCache;
      if (cached && cached.index === index && cached.selected === selected && selected.revision !== undefined && cached.revision === selected.revision) return cached.value;
      groupStats.lookups++; var value = samePositionPartners(index, selected);
      m.partnerCache = { index: index, selected: selected, revision: selected.revision, value: value }; return value;
    }
    // Selected vertices first, then their partners: the set a position edit writes.
    function movingVertices(panel, m) {
      var vertices = Array.from(m.selected), together = samePosition(panel, m);
      return together ? vertices.concat(together.partners) : vertices;
    }
    function assignPositionUpdates(m, updates) {
      var vertices = Object.keys(updates);
      vertices.forEach(function (vertex) {
        if (updates[vertex]) m.positions[vertex] = updates[vertex];
        else delete m.positions[vertex];
      });
      if (vertices.length) positionsChanged(m);
    }
    function restore(value) { var state = JSON.parse(value); Object.keys(cache).forEach(function (k) { var row = state[k] || { deleted: [], marked: [], selected: [], positions: {}, weights: {}, rotations: {} }, m = cache[k]; if (!samePositions(m, m.positions, row.positions)) positionsChanged(m); m.deleted = new Set(row.deleted); m.marked = new Set(row.marked || []); m.selected = selectionSet(row.selected); m.positions = row.positions; m.weights = row.weights; m.rotations = row.rotations; m.weightRevision = (m.weightRevision || 0) + 1; geometryChanged(m); }); panels.forEach(function (p) { p.positionDraft = false; }); changed(); }
    function undo() { if (busy || runtimeGesture || !interactive() || !history.length) return; future.push(JSON.stringify(snapshot())); var value = history.pop(); historyBytes -= value.length; restore(value); }
    function redo() { if (busy || runtimeGesture || !interactive() || !future.length) return; var value = JSON.stringify(snapshot()); history.push(value); historyBytes += value.length; restore(future.pop()); }
    function renderStatus(panel) {
      var text = t(panel.statusKey);
      panel.status.textContent = panel.statusCount === undefined ? text : text.replace('{count}', panel.statusCount);
    }
    function status(panel, key, error, count) {
      panel.statusKey = key; panel.statusCount = count; renderStatus(panel);
      panel.status.classList.toggle('mesh-error', !!error);
    }
    function changed() { editRevision++; Object.keys(cache).forEach(function (id) { var m = cache[id]; m.positionCount = Object.keys(m.positions).length; m.weightCount = Object.keys(m.weights).length; m.rotationCount = Object.keys(m.rotations).length; }); redraw(); if (options.onChange) options.onChange(); }
    function fillMeshes() {
      panels.forEach(function (p) { var previous = p.mesh.value; p.mesh.textContent = ''; var empty = el('option', p.mesh); empty.textContent = t('Choose a mesh'); empty.value = ''; records.forEach(function (r) { var o = el('option', p.mesh); o.value = key(r.mesh); var source = options.sourceLabel && r.mesh && typeof r.mesh.source === 'number' ? options.sourceLabel(r.mesh.source) : ''; o.textContent = r.name + ' · ' + (source || r.sourceName) + ' (' + r.vertices + ')'; o.disabled = !r.available; o.title = [r.reason ? t(r.reason) : '', r.sourceName || ''].filter(Boolean).join('\n'); }); if (Array.from(p.mesh.options).some(function (o) { return o.value === previous; })) p.mesh.value = previous; });
    }
    async function inspectMeshes(panel) {
      refresh(); if (!token || busy || !interactive()) return;
      var ticket = ++request; busy = true; status(panel, 'Loading…'); redraw(); if (options.onChange) options.onChange();
      try {
        var response = await api('inspect', { token: token }); if (disposed || ticket !== request) return;
        records = response.meshes || [];
        fillMeshes();
        status(panel, '{count} meshes', false, records.length);
      } catch (error) { if (ticket === request) status(panel, error.message, true); }
      finally { if (ticket === request) { busy = false; redraw(); if (options.onChange) options.onChange(); } }
    }
    function makeMesh(data) {
        var m = { data: data, deleted: new Set(), marked: new Set(), selected: selectionSet(), positions: {}, weights: {}, rotations: {}, adjacency: [], connectivity: {}, image: null, weightRevision: 0, geometryRevision: 0, positionRevision: 0, imageRevision: 0, grid: null, positionCount: 0, weightCount: 0, rotationCount: 0, images: [] };
        if (data.uv) {
          var grid = {}, cells = 0; data.triangles.forEach(function (face, index) {
            if (cells > 500000) return; var points = face.map(function (v) { return data.uv[v]; });
            var lowX = Math.max(0, Math.floor(Math.min.apply(null, points.map(function (p) { return p[0]; })) * 16)), highX = Math.min(15, Math.floor(Math.max.apply(null, points.map(function (p) { return p[0]; })) * 16));
            var lowY = Math.max(0, Math.floor(Math.min.apply(null, points.map(function (p) { return p[1]; })) * 16)), highY = Math.min(15, Math.floor(Math.max.apply(null, points.map(function (p) { return p[1]; })) * 16));
            for (var x = lowX; x <= highX; x++) for (var y = lowY; y <= highY; y++) { var cell = x + y * 16; if (!grid[cell]) grid[cell] = []; grid[cell].push(index); cells++; }
          }); if (cells <= 500000) m.grid = grid;
        }
        (data.textures || [data.texture]).forEach(function (uri, index) { if (!uri) return; var img = new Image(); img.onload = function () { m.imageRevision++; if (!disposed) redraw(); }; img.src = uri; m.images[index] = img; }); m.image = m.images[0] || null;
        data.triangles.forEach(function (face) { face.forEach(function (v) { if (!m.adjacency[v]) m.adjacency[v] = new Set(); face.forEach(function (other) { if (v !== other) m.adjacency[v].add(other); }); }); });
        return m;
    }
    async function chooseMesh(panel) {
      var id = panel.mesh.value; if (!id || busy || !interactive()) { redraw(); return; }
      activePanel = panel; if (cache[id]) { fillBones(panel); fillSubmeshes(panel); redraw(); return; }
      var ticket = ++request; busy = true; status(panel, 'Loading…'); redraw(); if (options.onChange) options.onChange();
      try {
        var data = await api('data', { token: token, mesh: JSON.parse(id) }); if (disposed || ticket !== request) return;
        var m = makeMesh(data);
        cache[id] = m; fillBones(panel); fillSubmeshes(panel);
        status(panel, data.uv ? 'Changes are temporary until saved. Original files are preserved.' :
          panel.modify ? 'No UV coordinates are available. Select vertices by index.' : 'No UV coordinates are available. Select faces on the 3D model.');
      } catch (error) { if (ticket === request) status(panel, error.message, true); }
      finally { if (ticket === request) { busy = false; redraw(); if (options.onChange) options.onChange(); } }
    }
    function checkedRecipe(state) {
      function fail() { throw new Error(t('The mesh recipe is invalid.')); }
      function keys(value, allowed, required) {
        if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).some(function (name) { return allowed.indexOf(name) < 0; }) ||
            (required || allowed).some(function (name) { return !Object.prototype.hasOwnProperty.call(value, name); })) fail();
      }
      var text;
      try { text = JSON.stringify(state); } catch (_) { fail(); }
      if (!text || text.length > 12 * 1024 * 1024) fail();
      state = JSON.parse(text); keys(state, ['version', 'meshes']);
      if (state.version !== 1 || !Array.isArray(state.meshes) || state.meshes.length > 128) fail();
      var seen = new Set();
      state.meshes.forEach(function (operation) {
        keys(operation, ['mesh', 'deleteFaces', 'positions', 'weights', 'rotations'], ['mesh']);
        var mesh = operation.mesh; keys(mesh, ['source', 'file', 'id']);
        if (!Number.isInteger(mesh.source) || mesh.source < 0 || !Number.isInteger(mesh.file) || mesh.file < 0 ||
            typeof mesh.id !== 'string' || !/^-?[0-9]{1,20}$/.test(mesh.id) || seen.has(key(mesh))) fail();
        seen.add(key(mesh));
        ['deleteFaces', 'positions', 'weights', 'rotations'].forEach(function (field) {
          if (operation[field] === undefined) operation[field] = [];
          if (!Array.isArray(operation[field]) || operation[field].length > (field === 'deleteFaces' ? 200000 : 60000)) fail();
        });
        if (!operation.deleteFaces.length && !operation.positions.length && !operation.weights.length && !operation.rotations.length) fail();
      });
      return state;
    }
    function checkedMeshEdits(data, operation) {
      function fail() { throw new Error(t('The mesh recipe is invalid.')); }
      function index(value, length) { if (!Number.isInteger(value) || value < 0 || value >= length) fail(); return value; }
      function number(value) { if (typeof value !== 'number' || !Number.isFinite(value) || Math.abs(value) > 1000000) fail(); return value; }
      function row(value, names) { if (!value || typeof value !== 'object' || Array.isArray(value) || Object.keys(value).length !== names.length || names.some(function (name) { return !Object.prototype.hasOwnProperty.call(value, name); })) fail(); }
      if (!data || key(data.mesh || {}) !== key(operation.mesh) || !Array.isArray(data.positions) || !Array.isArray(data.triangles) || !Array.isArray(data.bones)) fail();
      var deleted = new Set(), positions = {}, weights = {}, rotations = {}, count = data.positions.length;
      if (operation.deleteFaces.length > data.triangles.length) fail();
      operation.deleteFaces.forEach(function (face) { index(face, data.triangles.length); if (deleted.has(face)) fail(); deleted.add(face); });
      if (operation.positions.length && !data.positionWritable || operation.weights.length && !data.skinWritable ||
          operation.rotations.length && !data.rotationWritable) fail();
      operation.positions.forEach(function (value) {
        row(value, ['vertex', 'position']); var vertex = index(value.vertex, count);
        if (Object.prototype.hasOwnProperty.call(positions, vertex) || !Array.isArray(value.position) || value.position.length !== 3) fail();
        positions[vertex] = value.position.map(number);
      });
      operation.weights.forEach(function (value) {
        row(value, ['vertex', 'influences']); var vertex = index(value.vertex, count), influences = value.influences;
        if (Object.prototype.hasOwnProperty.call(weights, vertex) || !Array.isArray(influences) || influences.length < 1 || influences.length > 32) fail();
        influences.forEach(function (pair) { if (!Array.isArray(pair) || pair.length !== 2) fail(); index(pair[0], data.bones.length); number(pair[1]); if (pair[1] < 0 || pair[1] > 1) fail(); });
        var normalized = normalize(influences);
        if (!normalized.length) fail(); weights[vertex] = normalized;
      });
      operation.rotations.forEach(function (value) {
        row(value, ['vertex', 'quaternion']); var vertex = index(value.vertex, count);
        if (Object.prototype.hasOwnProperty.call(rotations, vertex) || !Array.isArray(value.quaternion) || value.quaternion.length !== 4) fail();
        var rotation = normalizedRotation(value.quaternion.map(number));
        if (!rotation) fail();
        rotations[vertex] = rotation;
      });
      return { deleted: deleted, positions: positions, weights: weights, rotations: rotations };
    }
    async function restoreEdits(state) {
      if (disposed) throw new Error(t('The model changed while restoring mesh edits.'));
      if (busy || runtimeEngine && runtimeEngine.getState().activeStroke) throw new Error(t('Wait for mesh editing to finish before restoring a recipe.'));
      state = checkedRecipe(state); refresh();
      if (!token) throw new Error(t('Open a model first.'));
      var selectedToken = token, ticket = ++request;
      function currentRequest() { return !disposed && request === ticket && token === selectedToken && (!options.getToken || options.getToken() === selectedToken); }
      function requireCurrent() { if (!currentRequest()) { var error = new Error(t('The model changed while restoring mesh edits.')); error.name = 'AbortError'; throw error; } }
      var before = JSON.stringify(snapshot());
      if (before.length > 8 * 1024 * 1024) throw new Error(t('The mesh recipe exceeds the undo history limit.'));
      busy = true; redraw(true); if (options.onChange) options.onChange();
      try {
        var listing = await api('inspect', { token: selectedToken }); requireCurrent();
        if (!listing || !Array.isArray(listing.meshes)) throw new Error(t('The mesh recipe is invalid.'));
        var available = new Map(); listing.meshes.forEach(function (record) { if (record.available && record.mesh) available.set(key(record.mesh), record); });
        var prepared = {};
        for (var i = 0; i < state.meshes.length; i++) {
          var operation = state.meshes[i], id = key(operation.mesh), record = available.get(id);
          if (!record) throw new Error(t('The mesh recipe is invalid.'));
          var data = cache[id] ? cache[id].data : await api('data', { token: selectedToken, mesh: record.mesh }); requireCurrent();
          prepared[id] = { data: data, edits: checkedMeshEdits(data, operation) };
        }
        requireCurrent();
        var previous = { cache: cache, values: {}, records: records, history: history.slice(), future: future.slice(), bytes: historyBytes, revision: editRevision, active: activePanel };
        Object.keys(cache).forEach(function (id) { previous.values[id] = Object.assign({}, cache[id]); });
        var panelState = panels.map(function (p) { return { mesh: p.mesh.value, submesh: p.submesh.value, bone: p.bone && p.bone.value, sourceBone: p.sourceBone && p.sourceBone.value }; });
        var next = {};
        Object.keys(cache).forEach(function (id) { var old = cache[id]; next[id] = Object.assign({}, old, { deleted: new Set(), marked: new Set(), selected: selectionSet(), positions: {}, weights: {}, rotations: {}, positionCount: 0, weightCount: 0, rotationCount: 0, weightRevision: old.weightRevision + 1, geometryRevision: (old.geometryRevision || 0) + 1, positionRevision: (old.positionRevision || 0) + 1 }); });
        Object.keys(prepared).forEach(function (id) { var item = prepared[id], mesh = next[id] || makeMesh(item.data); mesh.deleted = item.edits.deleted; mesh.positions = item.edits.positions; mesh.weights = item.edits.weights; mesh.rotations = item.edits.rotations; geometryChanged(mesh); next[id] = mesh; });
        function restorePanels(values, fallback) {
          fillMeshes(); panels.forEach(function (p, index) {
            var value = values[index]; p.mesh.value = cache[value.mesh] ? value.mesh : fallback || '';
            fillBones(p); fillSubmeshes(p);
            [[p.submesh, value.submesh], [p.bone, value.bone], [p.sourceBone, value.sourceBone]].forEach(function (entry) { if (entry[0] && Array.from(entry[0].options).some(function (option) { return option.value === entry[1]; })) entry[0].value = entry[1]; });
            p.baseKey = '';
          });
        }
        try {
          // Runtime bindings and pending image callbacks retain these objects.
          // Commit validated channels into them without replacing their identity.
          Object.keys(next).forEach(function (id) { if (cache[id]) { Object.assign(cache[id], next[id]); next[id] = cache[id]; } });
          cache = next; records = listing.meshes; history.push(before); historyBytes += before.length;
          while (history.length > 24 || historyBytes > 8 * 1024 * 1024) historyBytes -= history.shift().length;
          future = []; restorePanels(panelState, Object.keys(prepared)[0]);
          if (!activePanel || !current(activePanel)) activePanel = panels[0]; changed();
        } catch (error) {
          Object.keys(previous.values).forEach(function (id) { Object.assign(previous.cache[id], previous.values[id]); });
          cache = previous.cache; records = previous.records; history = previous.history; future = previous.future; historyBytes = previous.bytes; editRevision = previous.revision; activePanel = previous.active;
          restorePanels(panelState); redraw(); if (options.onChange) options.onChange(); throw error;
        }
        return clone(operationState());
      } finally { if (currentRequest()) { busy = false; redraw(); if (options.onChange) options.onChange(); } }
    }
    function fillBones(panel) {
      if (!panel.bone) return;
      var m = current(panel); panel.bone.textContent = ''; panel.sourceBone.textContent = ''; panel.locks.textContent = '';
      (m ? m.data.bones : []).forEach(function (name, index) { [panel.bone, panel.sourceBone].forEach(function (s) { var o = el('option', s); o.value = String(index); o.textContent = name + ' [' + index + ']'; }); var label = el('label', panel.locks), input = el('input', label); input.type = 'checkbox'; input.value = String(index); el('span', label).textContent = name; });
    }
    function activeSubmesh(panel, m) {
      return m && m.data.submeshes ? m.data.submeshes[+panel.submesh.value || 0] : null;
    }
    function visibleFace(panel, m, index) {
      var submesh = activeSubmesh(panel, m); return !submesh || index >= submesh.firstFace && index < submesh.firstFace + submesh.faceCount;
    }
    function visibleVertices(panel, m) {
      var result = new Set(); m.data.triangles.forEach(function (face, index) { if (visibleFace(panel, m, index)) face.forEach(function (v) { result.add(v); }); }); return result;
    }
    function visibleVertexCache(panel, m) {
      var cached = panel.visibleVertexCache, submesh = panel.submesh.value;
      if (!cached || cached.mesh !== m || cached.submesh !== submesh) cached = panel.visibleVertexCache = { mesh: m, submesh: submesh, vertices: visibleVertices(panel, m) };
      return cached.vertices;
    }
    function fillSubmeshes(panel) {
      var m = current(panel); panel.submesh.textContent = '';
      (m ? m.data.submeshes || [{ index: 0, name: 'Material 1' }] : []).forEach(function (entry) { var option = el('option', panel.submesh); option.value = entry.index; option.textContent = entry.name + ' [' + entry.index + ']'; });
    }
    function draw(panel, together) {
      var m = current(panel), canvas = panel.canvas, rect = canvas.getBoundingClientRect();
      var target = rect.width > 0 ? Math.max(128, Math.min(2048, Math.round(rect.width * Math.min(2, window.devicePixelRatio || 1)))) : canvas.width;
      if (canvas.width !== target || canvas.height !== target) { canvas.width = target; canvas.height = target; panel.baseKey = ''; }
      var ctx = canvas.getContext('2d'), size = canvas.width, density = size / Math.max(1, rect.width || size);
      ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, size, size); if (!m || !m.data.uv) return;
      var view = panel.view;
      function point(i) { var uv = m.data.uv[i]; return [uv[0] * size, (1 - uv[1]) * size]; }
      var bone = panel.bone ? +panel.bone.value : 0, submesh = activeSubmesh(panel, m), image = submesh ? (submesh.textureIndex !== null ? m.images[submesh.textureIndex] : null) : m.image;
      function path(context, face) { context.beginPath(); face.forEach(function (v, i) { var p = point(v); if (i) context.lineTo(p[0], p[1]); else context.moveTo(p[0], p[1]); }); context.closePath(); }
      var baseKey = key(m.data.mesh) + '/' + panel.lines.checked + '/' + (window.ViewerUVColor ? window.ViewerUVColor.get() : '') + '/' + (panel.modify ? bone + '/' + m.weightRevision : '') + '/' + m.imageRevision + '/' + (image && image.complete && image.naturalWidth || 0) + '/' + panel.submesh.value + '/' + size + '/' + [view.zoom, view.x, view.y].join('/');
      if (baseKey !== panel.baseKey) {
        if (!panel.base) panel.base = document.createElement('canvas');
        if (panel.base.width !== size || panel.base.height !== size) { panel.base.width = size; panel.base.height = size; }
        var base = panel.base.getContext('2d'); base.setTransform(1, 0, 0, 1, 0, 0); base.clearRect(0, 0, size, size);
        base.setTransform(view.zoom, 0, 0, view.zoom, view.x * size, view.y * size);
        // Resample the original texture into the zoomed viewport. Enlarging a
        // previously reduced 640px image would lose the detail users need.
        if (image && image.complete && image.naturalWidth) base.drawImage(image, 0, 0, size, size);
        if (panel.lines.checked || panel.modify) m.data.triangles.forEach(function (face, index) {
          if (!visibleFace(panel, m, index)) return; path(base, face);
          if (panel.modify && m.data.skin.length) { var value = face.reduce(function (total, v) { var influences = m.weights[v] || m.data.skin[v]; return total + influences.reduce(function (sum, pair) { return sum + (pair[0] === bone ? pair[1] : 0); }, 0); }, 0) / 3; base.fillStyle = 'hsla(' + (240 - value * 240) + ',100%,50%,.35)'; base.fill(); }
          if (panel.lines.checked) { base.strokeStyle = window.ViewerUVColor ? window.ViewerUVColor.stroke(.55) : 'rgba(235,245,255,.55)'; base.lineWidth = .7 * density / view.zoom; base.stroke(); }
        }); panel.baseKey = baseKey;
      }
      ctx.drawImage(panel.base, 0, 0);
      ctx.save(); ctx.setTransform(view.zoom, 0, 0, view.zoom, view.x * size, view.y * size);
      m.deleted.forEach(function (index) { if (!visibleFace(panel, m, index)) return; path(ctx, m.data.triangles[index]); ctx.fillStyle = 'rgba(0,0,0,.8)'; ctx.fill(); });
      m.marked.forEach(function (index) { if (!visibleFace(panel, m, index) || m.deleted.has(index)) return; path(ctx, m.data.triangles[index]); ctx.fillStyle = 'rgba(255,50,80,.65)'; ctx.fill(); });
      // Partners that move with the selection, only in the shown material: a
      // pink dot with a dark rim under the yellow selected dots, and a pink
      // ring above them, so a partner whose UV equals a selected vertex's UV
      // (normal splits, full copies: 19 % of real groups) shows around it.
      if (together === undefined) together = panel.modify ? samePosition(panel, m) : null;
      var marks = [];
      if (together && together.partners.length) {
        var shown = m.data.submeshes && m.data.submeshes.length > 1 ? visibleVertexCache(panel, m) : null;
        together.partners.forEach(function (v) { if (shown && !shown.has(v)) return; var p = point(v); marks.push(p); ctx.beginPath(); ctx.arc(p[0], p[1], 3.4 * density / view.zoom, 0, Math.PI * 2); ctx.fillStyle = '#ff6fd8'; ctx.fill(); ctx.lineWidth = 1.2 * density / view.zoom; ctx.strokeStyle = '#17202b'; ctx.stroke(); });
      }
      if (panel.modify) m.selected.forEach(function (v) { var p = point(v); ctx.beginPath(); ctx.arc(p[0], p[1], 3 * density / view.zoom, 0, Math.PI * 2); ctx.fillStyle = '#ffe05c'; ctx.fill(); });
      marks.forEach(function (p) { ctx.beginPath(); ctx.arc(p[0], p[1], 5.6 * density / view.zoom, 0, Math.PI * 2); ctx.lineWidth = 3 * density / view.zoom; ctx.strokeStyle = '#17202b'; ctx.stroke(); ctx.lineWidth = 1.6 * density / view.zoom; ctx.strokeStyle = '#ff6fd8'; ctx.stroke(); });
      ctx.restore();
    }
    function operationState() {
      var result = [];
      Object.keys(cache).forEach(function (id) {
        var m = cache[id], positions = Object.keys(m.positions).map(function (i) { return { vertex: +i, position: m.positions[i] }; }),
          weights = Object.keys(m.weights).map(function (i) { return { vertex: +i, influences: m.weights[i] }; }),
          rotations = Object.keys(m.rotations).map(function (i) { return { vertex: +i, quaternion: m.rotations[i] }; });
        if (!m.deleted.size && !positions.length && !weights.length && !rotations.length) return;
        var operation = { mesh: m.data.mesh, deleteFaces: Array.from(m.deleted).sort(function (a, b) { return a - b; }), positions: positions, weights: weights };
        if (rotations.length) operation.rotations = rotations;
        result.push(operation);
      });
      return { version: 1, meshes: result };
    }
    function quickStatus() { var count = 0, marked = false; Object.keys(cache).forEach(function (id) { var m = cache[id]; if (m.marked.size) marked = true; if (m.deleted.size || m.marked.size || m.positionCount || m.weightCount || m.rotationCount) count++; }); return { busy: busy, dirty: count > 0, dirtyCount: count, hasUnappliedSelection: marked, canSave: canSaveCopy(), hasHistory: history.length > 0, redoAvailable: future.length > 0, active: !!activePanel };  }
    function redraw(skipRuntime) {
      var changes = quickStatus().dirtyCount;
      panels.forEach(function (p) {
        var m = current(p); p.load.disabled = !token || busy || !interactive(); p.mesh.disabled = !token || busy || !interactive(); p.save.disabled = !token || busy || !canSaveCopy() || !interactive();
        p.undo.disabled = busy || !!runtimeGesture || !history.length; p.redo.disabled = busy || !!runtimeGesture || !future.length;
        if (p.deleteFaces) p.deleteFaces.disabled = busy || !m || !m.marked.size || !interactive();
        p.canvas.style.opacity = busy ? '.5' : '1';
        var together = p.modify ? samePosition(p, m) : null, partnerText = together && together.partners.length ? ' ' + t('(+{count} at the same position)').replace('{count}', together.partners.length) : '';
        var rotationsText = m && m.rotationCount ? ' · ' + t('Rotated vertices') + ': ' + m.rotationCount : '';
        p.count.textContent = p.modify ? t('Selected vertices') + ': ' + (m ? m.selected.size : 0) + partnerText + ' · ' + t('Position and weight edits') + ': ' + (m ? m.positionCount + m.weightCount : 0) + rotationsText : t('Selected faces') + ': ' + (m ? m.marked.size : 0) + ' · ' + t('Deleted faces') + ': ' + (m ? m.deleted.size : 0);
        p.actions.forEach(function (b) { b.disabled = busy || !m || !interactive(); });
        if (p.connected) p.connected.disabled = busy || !m || !(p.modify ? m.selected.size : m.marked.size) || !interactive();
        if (p.zoom) { p.zoom.value = p.view.zoom; p.zoomText.textContent = Math.round(p.view.zoom * 100) + '%'; p.zoom.disabled = busy || !m || !m.data.uv; }
        if (p.viewButtons) p.viewButtons.forEach(function (b) { b.disabled = busy || !m || !m.data.uv; });
        if (p.textureMode) { p.textureMode.disabled = busy || !m || !m.data.uv; p.canvas.style.cursor = p.textureMode.value === 'pan' ? 'grab' : p.textureMode.value === 'paint' ? 'crosshair' : 'pointer'; }
        if (p.syncCanvasTools) p.syncCanvasTools();
        if (p.vertex) {
          p.vertex.max = m ? m.data.positions.length - 1 : 0;
          p.weightApply.disabled = busy || !m || !m.data.skinWritable || !m.selected.size;
          p.positionSet.disabled = busy || !m || !m.data.positionWritable || m.selected.size !== 1;
          p.translate.disabled = busy || !m || !m.data.positionWritable || !m.selected.size;
          syncSizeControl(p, m);
          var selected = m && Array.from(m.selected), first = selected && selected.length ? selected[0] : null;
          p.values.textContent = first === null ? '' : '#' + first + ' · XYZ: ' + (m.positions[first] || m.data.positions[first]).map(function (v) { return (+v.toFixed(6)); }).join(' / ') + '\n' + (m.weights[first] || m.data.skin[first] || []).map(function (v) { return (m.data.bones[v[0]] || v[0]) + ': ' + (v[1] * 100).toFixed(2) + '%'; }).join(' · ');
          var selectionKey = first === null ? '' : p.mesh.value + ':' + first;
          if (p.positionSelectionKey !== selectionKey) { p.positionSelectionKey = selectionKey; p.positionDraft = false; }
          if (first !== null && !p.positionDraft) p.xyz.forEach(function (field, axis) {
            var value = String((m.positions[first] || m.data.positions[first])[axis]); if (field.value !== value) field.value = value;
          });
          syncMovementTools(p, m);
        }
        draw(p, together);
      });
      if (skipRuntime !== true) syncRuntime();
    }
    function selection(panel, mode) { var m = current(panel); if (!m || busy) return; remember(); var set = panel.modify ? m.selected : m.marked, count = panel.modify ? m.data.positions.length : m.data.triangles.length, visible = panel.modify ? visibleVertices(panel, m) : null; for (var i = 0; i < count; i++) { if (visible ? !visible.has(i) : !visibleFace(panel, m, i)) continue; if (mode === 'clear') set.delete(i); else if (mode === 'all' || !set.has(i)) set.add(i); else set.delete(i); } changed(); }
    function canClearSelection() {
      if (disposed || busy || runtimeGesture || !interactive() || !activePanel) return false;
      var m = current(activePanel), selected = m && (activePanel.modify ? m.selected : m.marked); return !!(selected && selected.size);
    }
    function clearSelection() {
      if (!canClearSelection()) return false;
      var m = current(activePanel); remember(); (activePanel.modify ? m.selected : m.marked).clear(); changed(); return true;
    }
    function beginRuntimeGesture() {
      if (runtimeGesture) return;
      var before = JSON.stringify(snapshot());
      runtimeGesture = { before: before, history: history.slice(), future: future.slice(), bytes: historyBytes };
      remember(before);
    }
    function endRuntimeGesture(cancel) {
      var gesture = runtimeGesture; runtimeGesture = null;
      if (!gesture) return;
      if (!cancel) {
        var prior = JSON.parse(gesture.before);
        Object.keys(cache).forEach(function (key) {
          var mesh = cache[key], previous = prior[key] && prior[key].positions || {}, altered = false;
          Object.keys(mesh.positions).forEach(function (vertex) {
            var stored = Object.prototype.hasOwnProperty.call(previous, vertex), original = stored ? previous[vertex] : mesh.data.positions[vertex], value = mesh.positions[vertex];
            if (!original || !value.every(function (part, axis) { return Math.abs(part - original[axis]) <= Math.max(1, Math.abs(original[axis])) * 1e-12; })) return;
            if (!stored) { delete mesh.positions[vertex]; altered = true; }
            else if (value.some(function (part, axis) { return part !== original[axis]; })) { mesh.positions[vertex] = original.slice(); altered = true; }
          });
          if (altered) { geometryChanged(mesh); positionsChanged(mesh); }
        });
      }
      if (gesture && (cancel || JSON.stringify(snapshot()) === gesture.before)) {
        history = gesture.history; future = gesture.future; historyBytes = gesture.bytes;
        if (cancel) restore(gesture.before); else changed();
      } else {
        panels.forEach(function (p) { p.positionDraft = false; }); changed();
      }
    }
    function setMovementMode(panel, mode) {
      if (busy || runtimeGesture || !interactive() || mode !== 'rotate' && panel.sceneMode.disabled) return;
      if (window.TexturePanelExpand && window.TexturePanelExpand.getState().expanded === panel.root.id) window.TexturePanelExpand.collapse({ restoreFocus: false });
      activePanel = panel; panel.sceneMode.value = mode; panel.sceneMode.dispatchEvent(new Event('change', { bubbles: true }));
      if (mode === 'rotate') panel.rotateAngle.focus({ preventScroll: true });
      else { var runtime = options.getRuntime && options.getRuntime(); if (runtime && runtime.domElement) runtime.domElement.focus({ preventScroll: true }); }
    }
    function nudgeSelection(panel, axis, sign) {
      var m = current(panel), amount = +panel.moveStep.value;
      if (!m || !m.data.positionWritable || !m.selected.size || busy || runtimeGesture || !interactive()) return;
      if (!panel.moveStep.value.trim() || !panel.moveStep.checkValidity() || !Number.isFinite(amount) || amount <= 0) return status(panel, 'Enter a positive move distance.', true);
      var updates = {}, valid = true;
      movingVertices(panel, m).forEach(function (vertex) {
        var value = (m.positions[vertex] || m.data.positions[vertex]).slice(); value[axis] += amount * sign;
        if (value.some(function (part) { return !Number.isFinite(part) || Math.abs(part) > 1000000; })) valid = false;
        updates[vertex] = value;
      });
      if (!valid) return;
      activePanel = panel; panel.positionDraft = false; remember();
      Object.keys(updates).forEach(function (vertex) { m.positions[vertex] = updates[vertex]; }); geometryChanged(m); positionsChanged(m); changed();
    }
    function rotationAngle(panel) {
      if (!panel.rotateAngle.value.trim() || !panel.rotateAngle.checkValidity()) return NaN;
      var angle = Number(panel.rotateAngle.value) % 360;
      return Math.abs(angle) > 1e-10 ? angle : NaN;
    }
    function rotateSelection(panel) {
      var m = current(panel), axis = 'xyz'.indexOf(panel.rotateAxis.value), angle = rotationAngle(panel);
      if (!m || !m.data.rotationWritable || !m.selected.size || busy || runtimeGesture || !interactive() ||
          axis < 0 || !Number.isFinite(angle) || !angle) return;
      var radians = angle * Math.PI / 180, sine = Math.sin(radians), cosine = Math.cos(radians);
      var turn = [0, 0, 0, Math.cos(radians / 2)]; turn[axis] = Math.sin(radians / 2); turn = normalizedRotation(turn);
      var pivot = selectionPivot(m.selected, function (vertex) { return currentPosition(m, vertex); });
      var u = (axis + 1) % 3, v = (axis + 2) % 3, updates = {}, turns = {}, valid = true;
      movingVertices(panel, m).forEach(function (vertex) {
        var old = currentPosition(m, vertex), value = old.slice(), x = old[u] - pivot[u], y = old[v] - pivot[v];
        value[u] = pivot[u] + cosine * x - sine * y; value[v] = pivot[v] + sine * x + cosine * y;
        if (value.some(function (part) { return !Number.isFinite(part) || Math.abs(part) > 1000000; })) valid = false;
        if (!samePoint(value, old)) updates[vertex] = samePoint(value, m.data.positions[vertex]) ? null : value;
        var rotation = composeRotation(turn, m.rotations[vertex]);
        turns[vertex] = Math.hypot(rotation[0], rotation[1], rotation[2]) <= 1e-12 ? null : rotation;
      });
      if (!valid) return status(panel, 'The rotated positions exceed the mesh editing range.', true);
      activePanel = panel; panel.positionDraft = false; remember();
      assignPositionUpdates(m, updates);
      Object.keys(turns).forEach(function (vertex) { if (turns[vertex]) m.rotations[vertex] = turns[vertex]; else delete m.rotations[vertex]; });
      geometryChanged(m); changed();
    }
    function sizeFactor(panel) {
      var factor = Number(panel.selectionSize.value) / 100;
      return Number.isFinite(factor) && factor > 0 && panel.selectionSize.checkValidity() ? factor : NaN;
    }
    function syncSizeControl(panel, m) {
      var locked = busy || !!runtimeGesture || !interactive() || !m || !m.data.positionWritable || !m.selected.size;
      var factor = sizeFactor(panel);
      if (panel.selectionSize.disabled !== locked) panel.selectionSize.disabled = locked;
      var disabled = locked || !factor || factor === 1;
      if (panel.applySize.disabled !== disabled) panel.applySize.disabled = disabled;
    }
    function resizeSelection(panel) {
      var m = current(panel), factor = sizeFactor(panel);
      if (busy || runtimeGesture || !interactive() || !m || !m.data.positionWritable || !m.selected.size || !factor || factor === 1) return;
      var vertices = movingVertices(panel, m), pivot = selectionPivot(vertices, function (vertex) { return currentPosition(m, vertex); });
      var updates = {}, valid = true;
      vertices.forEach(function (vertex) {
        var old = currentPosition(m, vertex);
        var position = old.map(function (part, axis) { return pivot[axis] + (part - pivot[axis]) * factor; });
        if (position.some(function (part) { return !Number.isFinite(part) || Math.abs(part) > 1000000; })) valid = false;
        if (!samePoint(position, old)) updates[vertex] = samePoint(position, m.data.positions[vertex]) ? null : position;
      });
      if (!valid) return status(panel, 'The resized positions exceed the mesh editing range.', true);
      if (!Object.keys(updates).length) return;
      activePanel = panel; panel.positionDraft = false; remember();
      assignPositionUpdates(m, updates); geometryChanged(m); changed();
    }
    function togetherBox(panel, parent, id) {
      var label = el('label', parent), input = el('input', label); label.className = 'mesh-together-label'; input.type = 'checkbox'; input.id = id; input.checked = panel.moveTogether;
      el('span', label, 'Move vertices at the same position together');
      titled(label, 'UV seams and material borders split one point into several vertices. Moving one also moves the others, including copies in other materials or on deleted faces, so the surface stays closed. Selection and weights are unchanged.');
      on(input, 'change', function () { setMoveTogether(panel, input.checked); }); return input;
    }
    // A movement setting, not an edit: it changes no history and no save state.
    function setMoveTogether(panel, value) {
      if (busy || runtimeGesture || !interactive()) { [panel.samePosition, panel.samePositionSettings].forEach(function (box) { if (box) box.checked = panel.moveTogether; }); return; }
      panel.moveTogether = !!value; activePanel = panel;
      [panel.samePosition, panel.samePositionSettings].forEach(function (box) { if (box && box.checked !== panel.moveTogether) box.checked = panel.moveTogether; });
      redraw(); if (options.onChange) options.onChange();
    }
    function syncMovementTools(panel, m) {
      if (!panel.moveTools) return;
      var locked = busy || !!runtimeGesture || !interactive(), count = m ? m.selected.size : 0;
      if (panel.samePosition.disabled !== locked) panel.samePosition.disabled = locked;
      if (panel.samePositionSettings && panel.samePositionSettings.disabled !== locked) panel.samePositionSettings.disabled = locked;
      panel.moveModeButtons.forEach(function (button) {
        var rotation = button.dataset.meshSceneMode === 'rotate';
        var disabled = locked || !m || (rotation ? !m.data.rotationWritable : panel.sceneMode.disabled), pressed = String(panel.sceneMode.value === button.dataset.meshSceneMode);
        if (button.disabled !== disabled) button.disabled = disabled; if (button.getAttribute('aria-pressed') !== pressed) button.setAttribute('aria-pressed', pressed);
        var title = m && !m.data.rotationWritable ? t('This mesh does not support vertex rotation.') : t('Rotate selected vertices');
        if (rotation && button.title !== title) button.title = title;
      });
      if (panel.moveAxis.disabled !== locked) panel.moveAxis.disabled = locked;
      if (panel.moveStep.disabled !== locked) panel.moveStep.disabled = locked;
      var moving = panel.sceneMode.value === 'drag', rotating = panel.sceneMode.value === 'rotate';
      if (panel.moveAxis.parentElement.hidden !== !moving) panel.moveAxis.parentElement.hidden = !moving;
      if (panel.moveNudges.hidden !== !(moving && count)) panel.moveNudges.hidden = !(moving && count);
      if (panel.moveTogetherRow.hidden === (moving || rotating)) panel.moveTogetherRow.hidden = !(moving || rotating);
      if (panel.rotateRow.hidden === rotating) panel.rotateRow.hidden = !rotating;
      var rotationDisabled = locked || !m || !m.data.rotationWritable, applyDisabled = rotationDisabled || !count || !rotationAngle(panel);
      if (panel.rotateAxis.disabled !== rotationDisabled) panel.rotateAxis.disabled = rotationDisabled;
      if (panel.rotateAngle.disabled !== rotationDisabled) panel.rotateAngle.disabled = rotationDisabled;
      if (panel.rotateApply.disabled !== applyDisabled) panel.rotateApply.disabled = applyDisabled;
      var invalidStep = !panel.moveStep.value.trim() || !panel.moveStep.checkValidity() || !Number.isFinite(+panel.moveStep.value) || +panel.moveStep.value <= 0;
      var axis = 'xyz'.indexOf(panel.moveAxis.value), name = axis < 0 ? '' : 'XYZ'[axis];
      panel.moveNudgeButtons.forEach(function (button) {
        var disabled = locked || !m || !m.data.positionWritable || !count || invalidStep || axis < 0, sign = button.dataset.meshNudgeSign === '-1' ? '−' : '+';
        if (button.disabled !== disabled) button.disabled = disabled;
        var label = name + sign; if (button.textContent !== label) button.textContent = label;
        var caption = t('Move selected vertices') + ' ' + label; if (button.getAttribute('aria-label') !== caption) button.setAttribute('aria-label', caption);
        var className = axis < 0 ? '' : 'mesh-transform-axis-' + name.toLowerCase(); if (button.className !== className) button.className = className;
      });
    }
    function selectConnected(panel, seeds, erase, toggle, saveHistory, uvIsland) {
      var m = current(panel); if (!m || busy || !interactive()) return;
      if (uvIsland && !m.data.uv) return;
      var graphKey = uvIsland ? 'uv' : panel.seams.checked ? 'seams' : 'indices';
      // The UV mode can cross a normal split with identical UVs, but cannot
      // cross a texture seam or join shells just because they overlap in UV.
      var graph = m.connectivity[graphKey] || (m.connectivity[graphKey] = buildFaceConnectivity(m.data, graphKey !== 'indices', uvIsland));
      if (!seeds) {
        seeds = panel.modify ? m.data.triangles.reduce(function (list, face, index) { if (face.some(function (vertex) { return m.selected.has(vertex); })) list.push(index); return list; }, []) : Array.from(m.marked);
      }
      var faces = connectedFaces(graph, seeds, function (face) { return visibleFace(panel, m, face) && !m.deleted.has(face); });
      if (!faces.length) { status(panel, 'Choose a face or vertex first.'); return; }
      var values = faces;
      if (panel.modify) { var vertices = new Set(); faces.forEach(function (face) { m.data.triangles[face].forEach(function (vertex) { vertices.add(vertex); }); }); values = Array.from(vertices); }
      var set = panel.modify ? m.selected : m.marked;
      if (toggle) erase = values.every(function (value) { return set.has(value); });
      if (!values.some(function (value) { return set.has(value) === !!erase; })) return;
      if (saveHistory !== false) remember();
      values.forEach(function (value) { if (erase) set.delete(value); else set.add(value); }); changed();
    }
    function stamp(panel, x, y) {
      var m = current(panel); if (!m || !m.data.uv) return;
      var radius = Math.max(2, Math.min(200, +panel.radius.value || DEFAULT_BRUSH_RADIUS)) / Math.max(1, panel.canvas.getBoundingClientRect().width) / panel.view.zoom, add = panel.mode.value === 'paint', uv = m.data.uv;
      if (panel.modify) { var visible = visibleVertices(panel, m); uv.forEach(function (p, i) { if (visible.has(i) && Math.hypot(p[0] - x, p[1] - y) <= radius) { if (add) m.selected.add(i); else m.selected.delete(i); } }); }
      else {
        var candidates = null;
        if (m.grid) { candidates = new Set(); for (var gx = Math.max(0, Math.floor((x - radius) * 16)); gx <= Math.min(15, Math.floor((x + radius) * 16)); gx++) for (var gy = Math.max(0, Math.floor((y - radius) * 16)); gy <= Math.min(15, Math.floor((y + radius) * 16)); gy++) (m.grid[gx + gy * 16] || []).forEach(function (i) { candidates.add(i); }); }
        function paint(i) { if (!visibleFace(panel, m, i)) return; var face = m.data.triangles[i]; if (intersects(x, y, radius, uv[face[0]], uv[face[1]], uv[face[2]])) { if (!m.deleted.has(i)) { if (add) m.marked.add(i); else m.marked.delete(i); } } }
        if (candidates) candidates.forEach(paint); else m.data.triangles.forEach(function (_, i) { paint(i); });
      }
    }
    function attachCanvas(panel) {
      var pointers = new Map(), stroke = null;
      function position(event) { var r = panel.canvas.getBoundingClientRect(); return [(event.clientX - r.left) / Math.max(1, r.width), (event.clientY - r.top) / Math.max(1, r.height)]; }
      function valid() { var m = current(panel); return !busy && interactive() && m && m.data.uv; }
      function view(value) { panel.view = clampView(value); redraw(true); }
      function hideCursor() { if (uvCursor) uvCursor.hidden = true; }
      function beginPaint(point) { remember(); stroke.kind = 'paint'; stroke.previous = viewToUv(point, panel.view); stamp(panel, stroke.previous[0], stroke.previous[1]); redraw(); }
      function connected(point, event, mode) {
        var m = current(panel), uv = viewToUv(point, panel.view), seeds = [];
        m.data.triangles.forEach(function (face, index) { if (visibleFace(panel, m, index) && !m.deleted.has(index) && intersects(uv[0], uv[1], 0, m.data.uv[face[0]], m.data.uv[face[1]], m.data.uv[face[2]])) seeds.push(index); });
        selectConnected(panel, seeds, panel.mode.value === 'erase', !!event.shiftKey, true, mode === 'uv-island');
      }
      function pinch() {
        if (stroke && stroke.kind === 'paint') changed();
        var points = Array.from(pointers.values()), a = points[0], b = points[1];
        stroke = { kind: 'pinch', distance: Math.max(.0001, Math.hypot(a[0] - b[0], a[1] - b[1])), centre: [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], view: Object.assign({}, panel.view) }; hideCursor();
      }
      on(panel.canvas, 'pointerdown', function (event) {
        if (!valid() || event.button > 2) return;
        event.preventDefault(); activePanel = panel; panel.canvas.focus({ preventScroll: true });
        var point = position(event); pointers.set(event.pointerId, point); panel.canvas.setPointerCapture(event.pointerId);
        if (pointers.size > 1) { pinch(); return; }
        stroke = { kind: 'pending', anchor: point, view: Object.assign({}, panel.view), event: { shiftKey: event.shiftKey } };
        if (panel.textureMode.value === 'pan' || event.altKey || event.button === 1 || event.button === 2) { stroke.kind = 'pan'; hideCursor(); }
        else if (panel.textureMode.value !== 'paint') { stroke.kind = 'connected'; stroke.mode = panel.textureMode.value; if (event.pointerType !== 'touch') connected(point, event, stroke.mode); }
        else if (event.pointerType !== 'touch') beginPaint(point);
      });
      on(panel.canvas, 'pointermove', function (event) {
        if (!pointers.has(event.pointerId) || !stroke) return;
        event.preventDefault(); var point = position(event); pointers.set(event.pointerId, point);
        if (stroke.kind === 'pinch' && pointers.size > 1) {
          var points = Array.from(pointers.values()), a = points[0], b = points[1], centre = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
          var zoom = Math.max(1, Math.min(16, stroke.view.zoom * Math.hypot(a[0] - b[0], a[1] - b[1]) / stroke.distance)), uv = viewToUv(stroke.centre, stroke.view);
          view({ zoom: zoom, x: centre[0] - uv[0] * zoom, y: centre[1] - (1 - uv[1]) * zoom }); return;
        }
        if (stroke.kind === 'pan') { view({ zoom: stroke.view.zoom, x: stroke.view.x + point[0] - stroke.anchor[0], y: stroke.view.y + point[1] - stroke.anchor[1] }); return; }
        if (stroke.kind === 'pending' && Math.hypot(point[0] - stroke.anchor[0], point[1] - stroke.anchor[1]) * panel.canvas.getBoundingClientRect().width >= 4) beginPaint(stroke.anchor);
        if (stroke.kind !== 'paint') return;
        var next = viewToUv(point, panel.view), previous = stroke.previous, distance = Math.hypot(next[0] - previous[0], next[1] - previous[1]);
        var step = Math.max(.0001, (+panel.radius.value || DEFAULT_BRUSH_RADIUS) / Math.max(1, panel.canvas.getBoundingClientRect().width) / panel.view.zoom / 2), steps = Math.min(200, Math.max(1, Math.ceil(distance / step)));
        for (var i = 1; i <= steps; i++) stamp(panel, previous[0] + (next[0] - previous[0]) * i / steps, previous[1] + (next[1] - previous[1]) * i / steps);
        stroke.previous = next; redraw();
      });
      function end(event) {
        if (!pointers.has(event.pointerId)) return;
        var point = pointers.get(event.pointerId), previous = stroke; pointers.delete(event.pointerId);
        if (previous && event.type === 'pointerup' && valid()) {
          if (previous.kind === 'pending') beginPaint(point);
          else if (previous.kind === 'connected' && event.pointerType === 'touch') connected(point, previous.event, previous.mode);
        }
        if (pointers.size) { var remaining = Array.from(pointers.values())[0]; stroke = { kind: 'pan', anchor: remaining, view: Object.assign({}, panel.view) }; }
        else { stroke = null; if (previous && (previous.kind === 'paint' || previous.kind === 'pending' || previous.kind === 'connected')) changed(); }
      }
      on(panel.canvas, 'pointerup', end); on(panel.canvas, 'pointercancel', end); on(panel.canvas, 'lostpointercapture', end);
      on(panel.canvas, 'contextmenu', function (event) { event.preventDefault(); });
      // Non-passive is required to keep a wheel gesture over the texture from
      // also scrolling the surrounding editor on Android and desktop WebViews.
      var wheel = function (event) { if (!valid()) return; event.preventDefault(); if (pointers.size) return; activePanel = panel; var delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? panel.canvas.getBoundingClientRect().height : 1); view(zoomView(panel.view, panel.view.zoom * Math.exp(-delta * .002), position(event))); hideCursor(); };
      panel.canvas.addEventListener('wheel', wheel, { passive: false }); listeners.push(function () { panel.canvas.removeEventListener('wheel', wheel); });
      on(panel.canvas, 'keydown', function (event) { if (!valid() || event.ctrlKey || event.metaKey || event.altKey) return; var zoom = event.key === '+' || event.key === '=' ? panel.view.zoom * Math.SQRT2 : event.key === '-' ? panel.view.zoom / Math.SQRT2 : event.key === '0' ? 1 : null; if (zoom === null) return; event.preventDefault(); view(event.key === '0' ? { zoom: 1, x: 0, y: 0 } : zoomView(panel.view, zoom)); hideCursor(); });
    }
    function changePosition(panel, absolute) {
      var m = current(panel); if (!m || !m.selected.size) return status(panel, 'Choose vertices first.', true);
      if (absolute && m.selected.size !== 1) return status(panel, 'Choose one vertex for an absolute position.', true);
      var fields = absolute ? panel.xyz : panel.delta, value = fields.map(function (i) { return +i.value; });
      if (fields.some(function (i) { return !i.checkValidity() || !i.value.trim(); }) || value.some(function (v) { return !Number.isFinite(v); })) return;
      // Partners of the one absolutely placed vertex take the same value.
      var vertices = movingVertices(panel, m);
      remember(); panel.positionDraft = false; vertices.forEach(function (v) { var old = m.positions[v] || m.data.positions[v]; m.positions[v] = absolute ? value.slice() : old.map(function (n, axis) { return n + value[axis]; }); }); geometryChanged(m); positionsChanged(m); changed();
    }
    function applyWeights(panel) {
      var m = current(panel); if (!m || !m.data.skinWritable || !m.selected.size) return;
      var bone = +panel.bone.value, sourceBone = +panel.sourceBone.value, amount = +panel.weight.value, mode = panel.weightMode.value, locks = {};
      Array.from(panel.locks.querySelectorAll('input:checked')).forEach(function (i) { locks[i.value] = true; });
      if (locks[bone]) return status(panel, 'Select a different unlocked bone.', true);
      if (!panel.weight.checkValidity() || !Number.isFinite(amount) || !panel.weight.value.trim()) return;
      var before = clone(m.weights), updates = {};
      m.selected.forEach(function (vertex) {
        var old = before[vertex] || m.data.skin[vertex], values = {}, lockedTotal = 0;
        old.forEach(function (pair) { values[pair[0]] = pair[1]; if (locks[pair[0]]) lockedTotal += pair[1]; });
        var target = values[bone] || 0;
        if (mode === 'smooth') { var neighbors = Array.from(m.adjacency[vertex] || []), sum = 0; neighbors.forEach(function (v) { var pairs = before[v] || m.data.skin[v]; sum += pairs.reduce(function (total, p) { return total + (p[0] === bone ? p[1] : 0); }, 0); }); target = neighbors.length ? target * (1 - amount) + sum / neighbors.length * amount : target; }
        else if (mode === 'transfer') { if (sourceBone !== bone && !locks[sourceBone]) { target += (values[sourceBone] || 0) * amount; values[sourceBone] = (values[sourceBone] || 0) * (1 - amount); } }
        else target = mode === 'set' ? amount : mode === 'add' ? target + amount : target - amount;
        updates[vertex] = redistributeInfluence(old, bone, target, locks, values);
      });
      remember(); Object.keys(updates).forEach(function (v) { if (updates[v].length) m.weights[v] = updates[v]; }); m.weightRevision++; geometryChanged(m); changed();
    }
    async function save(panel) {
      var state = operationState(); if (!token || busy || !interactive() || !canSaveCopy()) return;
      var ticket = ++request, selectedToken = token; busy = true; status(panel, 'Saving…'); redraw(); if (options.onChange) options.onChange();
      try {
        var response = await api('export', { token: selectedToken, state: state, bodyState: options.getBodyState ? options.getBodyState() : null });
        if (disposed || ticket !== request) return;
        lastSaved = response; savedToken = selectedToken; savedFingerprint = JSON.stringify(state);
        panels.forEach(function (p) { p.result.textContent = ''; (response.output_paths || []).forEach(function (path) { var item = el('li', p.result), link = el('a', item); link.textContent = String(path).split('/').pop(); link.href = '/api/download?path=' + encodeURIComponent(path); link.download = link.textContent; }); });
        status(panel, (response.output_paths || []).join('\n'));
        if (options.onSaved) await options.onSaved(response, selectedToken);
      } catch (error) { if (!disposed && ticket === request) status(panel, error.message, true); }
      finally { if (!disposed && ticket === request) { busy = false; redraw(); if (options.onChange) options.onChange(); } }
    }
    function canvasWorkspace(p) {
      var box = p.root, original = Array.from(box.children).filter(function (node) { return node.tagName !== 'SUMMARY'; });
      var workspace = el('div', box); workspace.className = 'uv-edit-workspace';
      var main = el('div', workspace); main.className = 'uv-edit-main';
      var source = el('div', main); source.className = 'uv-edit-source';
      if (p.modify) {
        p.moveTools = el('div', main); p.moveTools.className = 'mesh-transform-tools'; p.moveTools.setAttribute('role', 'group'); ariaLabel(p.moveTools, 'Transform selected vertices');
        var moveRow = el('div', p.moveTools); moveRow.className = 'mesh-transform-row mesh-transform-modes'; p.moveModeButtons = [];
        [['pick', 'Pick', 'Pick vertices'], ['drag', 'Move', 'Move vertices in 3D'], ['rotate', 'Rotate', 'Rotate selected vertices']].forEach(function (entry) {
          var quick = button(moveRow, entry[1], function () { setMovementMode(p, entry[0]); }); quick.dataset.meshSceneMode = entry[0]; quick.id = p.root.id + '-quick-' + entry[0]; quick.setAttribute('aria-pressed', 'false'); ariaLabel(quick, entry[2]); p.moveModeButtons.push(quick);
        });
        p.moveAxis = select(moveRow, 'Move axis', [['screen', 'Screen plane'], ['x', 'X'], ['y', 'Y'], ['z', 'Z']]); p.moveAxis.id = p.root.id + '-move-axis';
        p.moveAxis.parentElement.classList.add('mesh-transform-axis-label'); p.moveAxis.parentElement.hidden = true; ariaLabel(p.moveAxis, 'Move axis');
        on(p.moveAxis, 'change', function () { activePanel = p; if (options.onChange) options.onChange(); syncRuntime(); });
        p.moveNudges = el('div', p.moveTools); p.moveNudges.className = 'mesh-transform-row'; p.moveNudges.hidden = true;
        p.moveStep = numeric(p.moveNudges, 'Step', .01, .000001, 1000000, 'any'); p.moveStep.id = p.root.id + '-move-step'; ariaLabel(p.moveStep, 'Move step');
        on(p.moveStep, 'input', function () { syncMovementTools(p, current(p)); });
        p.moveNudgeButtons = [];
        [-1, 1].forEach(function (sign) {
          var quick = button(p.moveNudges, sign < 0 ? '−' : '+', function () { var axis = 'xyz'.indexOf(p.moveAxis.value); if (axis >= 0) nudgeSelection(p, axis, sign); });
          quick.id = p.root.id + '-nudge-' + (sign < 0 ? 'minus' : 'plus'); quick.dataset.meshNudgeSign = String(sign); p.moveNudgeButtons.push(quick);
        });
        p.moveTogetherRow = el('div', p.moveTools); p.moveTogetherRow.className = 'mesh-transform-row mesh-transform-together'; p.moveTogetherRow.hidden = true;
        p.samePosition = togetherBox(p, p.moveTogetherRow, p.root.id + '-same-position');
        p.rotateRow = el('div', p.moveTools); p.rotateRow.className = 'mesh-transform-row mesh-rotate-fields'; p.rotateRow.hidden = true;
        p.rotateAxis = select(p.rotateRow, 'Rotation axis', [['x', 'X'], ['y', 'Y'], ['z', 'Z']]); p.rotateAxis.id = p.root.id + '-rotate-axis';
        p.rotateAxis.parentElement.classList.add('mesh-transform-axis-label'); ariaLabel(p.rotateAxis, 'Rotation axis');
        p.rotateAngle = numeric(p.rotateRow, 'Angle (°)', 0, -1000000, 1000000, 'any'); p.rotateAngle.id = p.root.id + '-rotate-angle';
        on(p.rotateAngle, 'input', function () { syncMovementTools(p, current(p)); });
        p.rotateApply = button(p.rotateRow, 'Apply', function () { rotateSelection(p); }); p.rotateApply.id = p.root.id + '-rotate-apply'; ariaLabel(p.rotateApply, 'Apply rotation');
        titled(p.rotateApply, 'Rotation uses a mesh-local axis through the center of the selected vertices’ bounds.');
        titled(p.moveTools, 'Drag an axis arrow, or use the step buttons. Axis values use the source mesh coordinates.');
      }
      var tools = el('div', main); tools.className = 'uv-edit-toolbar'; tools.setAttribute('role', 'toolbar'); ariaLabel(tools, 'Texture interaction');
      var stage = el('div', main); stage.className = 'uv-canvas-stage'; stage.appendChild(p.canvas);
      var resize = el('div', main); resize.className = 'uv-canvas-resizer'; resize.tabIndex = 0; resize.setAttribute('role', 'separator'); resize.setAttribute('aria-orientation', 'horizontal');
      var view = el('div', main); view.className = 'uv-edit-viewbar';
      var footer = el('div', main); footer.className = 'uv-edit-footer';
      var inspector = el('aside', workspace); inspector.className = 'uv-edit-inspector'; inspector.hidden = true;
      var settings = button(tools, 'Tool settings', function () {}); settings.className = 'uv-icon-button uv-settings-button'; settings.dataset.uvSettings = ''; settings.setAttribute('aria-expanded', 'false');
      original.forEach(function (node) { if (node !== p.canvas) inspector.appendChild(node); });
      function move(control, destination) { if (!control) return; var node = control.parentElement && control.parentElement.tagName === 'LABEL' ? control.parentElement : control; destination.appendChild(node); }
      move(p.load, source); p.load.classList.add('uv-refresh-button'); titled(p.load, 'Load meshes'); move(p.mesh, source); move(p.submesh, source);
      function chooseTextureMode(mode) {
        activePanel = p; p.textureMode.value = mode === 'erase' ? 'paint' : mode; p.mode.value = mode === 'erase' ? 'erase' : 'paint';
        p.textureMode.dispatchEvent(new Event('change', { bubbles: true }));
      }
      var quick = [];
      [['paint', 'Brush', 'B'], ['erase', 'Erase', 'E'], ['uv-island', 'UV island', 'U'], ['pan', 'Pan', 'V', 'Move texture']].forEach(function (row) {
        var b = button(null, row[1], function () { chooseTextureMode(row[0]); });
        b.id = p.root.id + '-tool-' + row[0]; b.dataset.uvTool = row[0];
        titled(b, function () { return t(row[3] || row[1]) + ' (' + row[2] + ')'; }); tools.insertBefore(b, settings); quick.push(b);
      });
      move(p.radius, tools); p.radius.parentElement.classList.add('uv-compact-radius');
      tools.insertBefore(p.undo, settings); tools.insertBefore(p.redo, settings); p.undo.classList.add('uv-undo-button'); p.redo.classList.add('uv-redo-button');
      var menu = el('details', tools); menu.className = 'uv-selection-menu'; el('summary', menu, 'Selection'); var items = el('dialog', menu);
      p.actions.slice(0, 3).forEach(function (b) { items.appendChild(b); }); move(p.connected, items);
      tools.insertBefore(p.radius.parentElement, p.undo); tools.appendChild(settings);
      move(p.zoomOut, view); move(p.zoomIn, view); move(p.fitTexture, view); view.appendChild(p.zoomText); move(p.count, view);
      move(p.deleteFaces, footer); move(p.save, footer); if (!p.modify) move(p.reset, footer); move(p.status, main); move(p.result, inspector);
      Array.from(inspector.querySelectorAll('.mesh-row')).forEach(function (row) { if (!row.children.length) row.remove(); });
      p.syncCanvasTools = function () {
        var selected = p.textureMode.value === 'paint' && p.mode.value === 'erase' ? 'erase' : p.textureMode.value;
        quick.forEach(function (b) { var pressed = String(b.dataset.uvTool === selected); if (b.getAttribute('aria-pressed') !== pressed) b.setAttribute('aria-pressed', pressed); if (b.disabled !== p.textureMode.disabled) b.disabled = p.textureMode.disabled; });
      };
      on(p.mode, 'change', p.syncCanvasTools); on(p.textureMode, 'change', p.syncCanvasTools); p.syncCanvasTools();
      on(p.canvas, 'keydown', function (event) {
        if (event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return;
        var key = String(event.key).toLowerCase(), mode = { b: 'paint', e: 'erase', l: 'connected', u: 'uv-island', v: 'pan' }[key];
        if (mode) { if (!p.textureMode.disabled) { event.preventDefault(); event.stopPropagation(); chooseTextureMode(mode); } }
        else if ((key === '[' || key === ']') && !p.textureMode.disabled) { event.preventDefault(); p.radius.value = Math.max(2, Math.min(200, +p.radius.value + (key === '[' ? -2 : 2))); if (uvCursor) uvCursor.hidden = true; }
        else if (key === 'home' && !p.fitTexture.disabled) { event.preventDefault(); p.fitTexture.click(); }
      });
    }
    function build(modify) {
      var box = el('details', holder); box.id = modify ? 'viewer-mesh-modify' : 'viewer-mesh-deleter'; box.className = 'viewer-adjustments viewer-mesh-tools';
      el('summary', box, modify ? 'Mesh modify' : 'Mesh deleter');
      el('p', box, modify ? 'Paint to select vertices, then edit positions or normalized weights.' : 'Paint selects faces. Delete selected faces removes them from the model. Ctrl/Cmd+Z restores the mesh.').className = 'viewer-render-note';
      var p = { root: box, modify: modify, moveTogether: modify, actions: [], view: { zoom: 1, x: 0, y: 0 }, viewButtons: [] }, row = el('div', box); row.className = 'mesh-row';
      p.load = button(row, 'Load meshes', function () { inspectMeshes(p); }); p.mesh = select(row, 'Mesh', [['', 'Choose a mesh']]); on(p.mesh, 'change', function () { chooseMesh(p); });
      p.submesh = select(box, 'Material / submesh'); on(p.submesh, 'change', function () { activePanel = p; var m = current(p); if (m && p.modify) m.selected.clear(); p.baseKey = ''; changed(); });
      row = el('div', box); row.className = 'mesh-row'; p.mode = select(row, 'Paint', [['paint', 'Paint'], ['erase', 'Erase']]); p.radius = numeric(row, 'Brush radius', DEFAULT_BRUSH_RADIUS, 2, 200, 1);
      row = el('div', box); row.className = 'mesh-row';
      var sceneModes = [['orbit', 'Orbit model'], ['paint', 'Paint on model'], ['connected', 'Connected faces'], ['uv-island', 'UV island']];
      if (modify) sceneModes.push(['pick', 'Pick vertices'], ['drag', 'Move vertices in 3D'], ['rotate', 'Rotate vertices']);
      p.sceneMode = select(row, '3D editing', sceneModes);
      on(p.sceneMode, 'change', function () { activePanel = p; if (options.onSceneModeChange) options.onSceneModeChange(p.sceneMode.value); changed(); });
      on(p.sceneMode, 'focus', function () { if (p.sceneMode.value !== 'orbit' && options.onSceneModeChange) options.onSceneModeChange(p.sceneMode.value); });
      function check3d(title, initial) { var label = el('label', row), input = el('input', label); input.type = 'checkbox'; input.checked = initial; el('span', label, title); on(input, 'change', function () { activePanel = p; changed(); }); return input; }
      p.show3d = check3d('Show selection on model', true); p.showVertices = check3d('Show vertex targets', modify); p.liveStatus = el('p', box); p.liveStatus.className = 'viewer-render-note';
      el('p', box, 'Use Alt or right-drag to orbit while editing. Shift-click adds or removes vertices.').className = 'viewer-render-note';
      on(box, 'focusin', function () { activePanel = p; syncRuntime(); });

      var linesLabel = el('label', row); p.lines = el('input', linesLabel); p.lines.type = 'checkbox'; p.lines.checked = true; el('span', linesLabel, 'Show UV lines'); on(p.lines, 'change', redraw);
      if (window.ViewerUVColor) p.uvColor = window.ViewerUVColor.control(row, { id: p.root.id + '-uv-color', translate: t, onChange: function () { redraw(true); } });
      var seamLabel = el('label', row); p.seams = el('input', seamLabel); p.seams.type = 'checkbox'; p.seams.checked = true; el('span', seamLabel, 'Across UV seams');
      row = el('div', box); row.className = 'mesh-row'; p.textureMode = select(row, 'Texture interaction', [['paint', 'Paint'], ['pan', 'Move texture'], ['connected', 'Connected faces'], ['uv-island', 'UV island']]);
      on(p.textureMode, 'change', function () { activePanel = p; if (uvCursor) uvCursor.hidden = true; redraw(true); });
      function setView(value) { p.view = clampView(value); if (uvCursor) uvCursor.hidden = true; redraw(true); }
      p.zoomOut = button(row, 'Zoom out', function () { setView(zoomView(p.view, p.view.zoom / Math.SQRT2)); });
      p.zoomIn = button(row, 'Zoom in', function () { setView(zoomView(p.view, p.view.zoom * Math.SQRT2)); });
      p.fitTexture = button(row, 'Fit texture', function () { setView({ zoom: 1, x: 0, y: 0 }); }); p.viewButtons.push(p.zoomOut, p.zoomIn, p.fitTexture);
      var zoomLabel = el('label', row); el('span', zoomLabel, 'Texture zoom'); p.zoom = el('input', zoomLabel); p.zoom.type = 'range'; p.zoom.min = 1; p.zoom.max = 16; p.zoom.step = .25; p.zoom.value = 1;
      p.zoomText = el('output', zoomLabel); p.zoomText.textContent = '100%'; on(p.zoom, 'input', function () { setView(zoomView(p.view, +p.zoom.value)); });
      el('p', box, 'Scroll or pinch to zoom. Use Move texture, Alt-drag or right-drag to pan.').className = 'viewer-render-note';
      p.canvas = el('canvas', box); p.canvas.width = 640; p.canvas.height = 640; ariaLabel(p.canvas, modify ? 'Selected vertices' : 'Selected faces'); p.canvas.tabIndex = 0;
      on(p.canvas, 'texturepanechange', function () { if (!disposed) draw(p); });
      if (typeof ResizeObserver === 'function') {
        var textureObserver = new ResizeObserver(function () { if (!disposed && p.canvas.getBoundingClientRect().width > 0) draw(p); });
        textureObserver.observe(p.canvas); listeners.push(function () { textureObserver.disconnect(); });
      }
      var imageLabel = el('label', box); el('span', imageLabel, 'Texture image'); var imageInput = el('input', imageLabel); imageInput.type = 'file'; imageInput.accept = 'image/png,image/jpeg,image/webp';
      on(imageInput, 'change', function () { var m = current(p), file = imageInput.files[0]; if (!m || !file || file.size > 8 * 1024 * 1024) return; var url = URL.createObjectURL(file), img = new Image(); img.onload = function () { URL.revokeObjectURL(url); if (!disposed) { var entry = activeSubmesh(p, m), index = entry && entry.textureIndex !== null ? entry.textureIndex : m.images.length; m.images[index] = img; if (entry) entry.textureIndex = index; else m.image = img; m.imageRevision++; redraw(); } }; img.onerror = function () { URL.revokeObjectURL(url); }; img.src = url; });
      row = el('div', box); row.className = 'mesh-row'; p.undo = button(row, 'Undo', undo); p.redo = button(row, 'Redo', redo);
      ['clear', 'invert', 'all'].forEach(function (mode) { p.actions.push(button(row, { clear: 'Clear selection', invert: 'Invert selection', all: 'Select all' }[mode], function () { selection(p, mode); })); });
      p.connected = button(row, 'Select connected', function () { selectConnected(p); });
      el('p', box, 'Connected selection stays in the selected material. Use the model to distinguish overlapping UVs.').className = 'viewer-render-note';
      p.count = el('p', box); p.count.className = 'viewer-render-note';
      if (!modify) p.deleteFaces = button(box, 'Delete selected faces', function () { deleteMarked(p); });
      if (modify) {
        row = el('div', box); row.className = 'mesh-row'; p.vertex = numeric(row, 'Vertex index', 0, 0, 0, 1);
        var selectVertexButton = button(row, 'Select vertex', function () { var m = current(p), v = +p.vertex.value; if (!m || !Number.isInteger(v) || v < 0 || v >= m.data.positions.length) return; remember(); m.selected.clear(); m.selected.add(v); var value = m.positions[v] || m.data.positions[v]; p.xyz.forEach(function (field, axis) { field.value = value[axis]; }); changed(); }); selectVertexButton.id = box.id + '-select-vertex'; p.actions.push(selectVertexButton);
        p.values = el('p', box); p.values.className = 'mesh-value-table';
        var position = el('fieldset', box); el('legend', position, 'Position (mesh local XYZ)'); row = el('div', position); row.className = 'mesh-row'; p.xyz = ['X', 'Y', 'Z'].map(function (axis) { return numeric(row, axis, 0, -1000000, 1000000, .001); });
        p.positionSet = button(position, 'Set vertex position', function () { changePosition(p, true); });
        row = el('div', position); row.className = 'mesh-row'; p.delta = ['X', 'Y', 'Z'].map(function (axis) { return numeric(row, 'Δ ' + axis, 0, -1000000, 1000000, .001); });
        p.translate = button(position, 'Translate selected vertices', function () { changePosition(p, false); });
        p.samePositionSettings = togetherBox(p, position, box.id + '-same-position-settings');
        row = el('div', position); row.className = 'mesh-row';
        p.selectionSize = numeric(row, 'Selection size (%)', 100, 0, '', 'any'); p.selectionSize.id = box.id + '-selection-size';
        p.selectionSize.inputMode = 'decimal'; titled(p.selectionSize, 'Enter a percentage above 0. 100% keeps the current size.');
        p.applySize = button(row, 'Apply size', function () { resizeSelection(p); }); p.applySize.id = box.id + '-apply-size';
        on(p.selectionSize, 'input', function () { syncSizeControl(p, current(p)); });
        var weight = el('fieldset', box); el('legend', weight, 'Weight'); row = el('div', weight); row.className = 'mesh-row'; p.bone = select(row, 'Bone'); p.sourceBone = select(row, 'Source bone'); on(p.bone, 'change', redraw);
        row = el('div', weight); row.className = 'mesh-row'; p.weightMode = select(row, 'Weight mode', [['set', 'Set'], ['add', 'Add'], ['subtract', 'Subtract'], ['smooth', 'Smooth'], ['transfer', 'Transfer from bone']]); p.weight = numeric(row, 'Weight', .5, 0, 1, .01);
        p.weightApply = button(weight, 'Apply weights to selection', function () { applyWeights(p); });
        var lock = el('details', weight); el('summary', lock, 'Lock bone weights'); p.locks = el('div', lock); p.locks.className = 'mesh-weights';
        el('p', weight, 'Locked bones retain their current weights. Remaining weights normalize to a total of 1, with at most four influences.').className = 'viewer-render-note';
      }
      p.reset = button(box, 'Restore mesh changes', function () { var m = current(p); if (!m) return; remember(); if (Object.keys(m.positions).length) positionsChanged(m); m.deleted.clear(); m.marked.clear(); m.selected.clear(); m.positions = {}; m.weights = {}; m.rotations = {}; m.weightRevision++; geometryChanged(m); changed(); }); p.reset.className = 'mesh-reset'; p.actions.push(p.reset);
      p.save = button(box, 'Save mesh copy', function () { save(p); }); p.save.className = 'mesh-save'; el('p', box, 'Saved copies keep their version. Undo restores the live mesh; save again to create a restored copy.').className = 'viewer-render-note'; p.result = el('ul', box);
      p.status = el('p', box); status(p, 'Open a model first.'); p.status.className = 'viewer-render-note'; p.status.setAttribute('role', 'status'); p.status.setAttribute('aria-live', 'polite');
      var prefix = box.id;
      ['load', 'mesh', 'submesh', 'sceneMode', 'show3d', 'showVertices', 'deleteFaces', 'reset', 'canvas', 'save', 'undo', 'redo', 'count', 'status', 'vertex', 'weight', 'weightMode', 'bone', 'positionSet', 'translate', 'weightApply', 'mode', 'radius', 'seams', 'connected', 'textureMode', 'zoom', 'zoomIn', 'zoomOut', 'fitTexture'].forEach(function (name) {
        if (p[name]) p[name].id = prefix + '-' + ({ mesh: 'select', sceneMode: 'scene-mode', show3d: 'show-selection', showVertices: 'show-vertices', deleteFaces: 'delete', weight: 'weight-value', weightMode: 'weight-mode', bone: 'weight-bone', positionSet: 'position-set', weightApply: 'weight-apply', textureMode: 'texture-mode', zoomIn: 'zoom-in', zoomOut: 'zoom-out', fitTexture: 'fit-texture' }[name] || name);
      });
      if (p.xyz) p.xyz.forEach(function (field, axis) { field.dataset.meshPositionAxis = 'XYZ'[axis]; field.step = 'any'; });
      if (p.xyz) p.xyz.forEach(function (field) { on(field, 'input', function () { p.positionDraft = true; }); on(field, 'change', function () { p.positionDraft = true; }); });
      if (p.delta) p.delta.forEach(function (field, axis) { field.dataset.meshDeltaAxis = 'XYZ'[axis]; field.step = 'any'; });
      if (p.weight) p.weight.step = 'any';
      canvasWorkspace(p);
      panels.push(p); attachCanvas(p);
    }
    function persistentChangeCount() { var count = 0; Object.keys(cache).forEach(function (id) { var m = cache[id]; if (m.deleted.size || m.positionCount || m.weightCount || m.rotationCount) count++; }); return count; }
    function canSaveCopy() { return !runtimeGesture && (persistentChangeCount() > 0 || savedToken === token && !!savedFingerprint); }
    function deleteMarked(panel) { var m = current(panel); if (!m || !m.marked.size || busy) return; activePanel = panel; remember(); m.marked.forEach(function (face) { m.deleted.add(face); }); m.marked.clear(); geometryChanged(m); changed(); }
    function runtimeContext() {
      var p = activePanel, m = p && current(p); if (!p || !m || p.root.hidden) return null;
      return { mesh: m, modify: p.modify, mode: p.sceneMode.value === 'rotate' ? 'pick' : p.sceneMode.value, submesh: +p.submesh.value || 0,
        dragAxis: p.moveAxis ? p.moveAxis.value : 'screen',
        // Called once when a drag starts; the drag keeps these groups to its end.
        moveGroups: function () { var value = samePosition(p, m); if (value && runtimeGesture) runtimeGesture.together = { mesh: m, value: value }; return value; },
        radius: +p.radius.value || DEFAULT_BRUSH_RADIUS, erase: p.mode.value === 'erase', showSelection: p.show3d.checked,
        showVertices: p.modify && p.showVertices.checked, interactive: interactive() && !busy && (!options.isSceneInteractive || options.isSceneInteractive()) };
    }
    function syncRuntime() {
      if (!runtimeEngine) return;
      runtimeEngine.sync(Object.keys(cache).map(function (id) { return cache[id]; }));
      var state = runtimeEngine.getState(); panels.forEach(function (p) { var m = current(p), mapped = m && state.bindings.some(function (binding) { return key(binding.mesh) === key(m.data.mesh); });
        p.sceneMode.disabled = !mapped || busy || !interactive();
        var islandOption = p.sceneMode.querySelector('option[value="uv-island"]');
        islandOption.disabled = !m || !m.data.uv;
        if (islandOption.disabled && p.sceneMode.value === 'uv-island') p.sceneMode.value = 'orbit';
        p.liveStatus.textContent = m && !mapped ? t('3D mapping unavailable for this mesh. UV editing remains available.') : '';
        if (p.modify) {
          var rotate = p.sceneMode.querySelector('option[value="rotate"]');
          rotate.disabled = !m || !m.data.rotationWritable;
          if (rotate.disabled && p.sceneMode.value === 'rotate') p.sceneMode.value = 'orbit';
          syncMovementTools(p, m);
        }
      });
    }
    function chooseVertex(vertex, additive, dragging) {
      var p = activePanel, m = p && current(p); if (!m) return;
      if (additive) { if (m.selected.has(vertex)) m.selected.delete(vertex); else m.selected.add(vertex); }
      else if (!dragging || !m.selected.has(vertex)) { m.selected.clear(); m.selected.add(vertex); }
      if (p.vertex) { p.vertex.value = vertex; var value = m.positions[vertex] || m.data.positions[vertex]; p.xyz.forEach(function (field, axis) { field.value = value[axis]; }); }
      changed();
    }
    function initializeRuntime() {
      if (!window.ViewerMeshRuntime || !options.getRuntime) return;
      runtimeEngine = window.ViewerMeshRuntime.create({ getRuntime: options.getRuntime, getContext: runtimeContext,
        onBegin: beginRuntimeGesture,
        onPaint: function (indices, erase, modify) { var m = activePanel && current(activePanel); if (!m) return; var set = modify ? m.selected : m.marked, altered = false; indices.forEach(function (index) { if (erase) { if (set.delete(index)) altered = true; } else if ((modify || !m.deleted.has(index)) && !set.has(index)) { set.add(index); altered = true; } }); if (altered) redraw(); },
        onSelect: chooseVertex,
        onConnected: function (face, erase, toggle, uvIsland) { if (activePanel) selectConnected(activePanel, [face], erase, toggle, false, uvIsland); },
        onDrag: function (values) { var m = activePanel && current(activePanel); if (!m) return; Object.keys(values).forEach(function (vertex) { m.positions[vertex] = values[vertex]; }); geometryChanged(m); positionsChanged(m); changed(); },
        onEnd: endRuntimeGesture
      });
    }
    function handleShortcut(event) {
      if (disposed || busy || !interactive() || !activePanel || (!event.ctrlKey && !event.metaKey) || event.altKey) return false;
      var target = event.target || document.activeElement;
      if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return false;
      var name = String(event.key || '').toLowerCase(), action = null;
      if (name === 'z') action = event.shiftKey ? (future.length ? redo : null) : (history.length ? undo : null);
      else if (name === 'y') action = future.length ? redo : null;
      else if (name === 's' && canSaveCopy()) action = function () { save(activePanel); };
      if (!action) return false;
      event.preventDefault(); if (event.stopImmediatePropagation) event.stopImmediatePropagation(); action(); return true;
    }
    function initializeShortcuts() {
      document.addEventListener('keydown', handleShortcut, true); listeners.push(function () { document.removeEventListener('keydown', handleShortcut, true); });
      uvCursor = el('div', document.body); uvCursor.id = 'viewer-mesh-uv-cursor'; uvCursor.hidden = true; uvCursor.setAttribute('aria-hidden', 'true'); uvCursor.style.cssText = 'position:fixed;z-index:12000;pointer-events:none;border:2px solid #ffdb52;box-shadow:0 0 0 1px #17202b;border-radius:50%;box-sizing:border-box;';
      panels.forEach(function (p) {
        on(p.canvas, 'pointermove', function (event) { var radius = Math.max(2, Math.min(200, +p.radius.value || DEFAULT_BRUSH_RADIUS)); uvCursor.hidden = !current(p) || p.textureMode.value !== 'paint' || event.altKey || event.buttons > 1 || event.pointerType === 'touch'; uvCursor.style.width = radius * 2 + 'px'; uvCursor.style.height = radius * 2 + 'px'; uvCursor.style.left = event.clientX - radius + 'px'; uvCursor.style.top = event.clientY - radius + 'px'; });
        on(p.canvas, 'pointerleave', function () { uvCursor.hidden = true; });
      });
    }
    function refresh() {
      var next = options.getToken ? options.getToken() : null;
      if (next !== token) { token = next; request++; editRevision++; busy = false; records = []; cache = {}; history = []; future = []; historyBytes = 0; runtimeGesture = null; savedToken = null; savedFingerprint = null; if (runtimeEngine) runtimeEngine.reset();
        panels.forEach(function (p) { p.baseKey = ''; p.view = { zoom: 1, x: 0, y: 0 }; p.mesh.textContent = ''; var o = el('option', p.mesh); o.textContent = t('Choose a mesh'); o.value = ''; fillBones(p); fillSubmeshes(p); status(p, token ? 'Changes are temporary until saved. Original files are preserved.' : 'Open a model first.'); }); }
      if (!token && options.getUnavailableReason) {
        var reason = options.getUnavailableReason();
        panels.forEach(function (p) { if (p.statusKey !== reason) status(p, reason, reason !== 'Open a model first.'); });
      }
      redraw();
    }
    build(false); build(true);
    initializeRuntime(); initializeShortcuts(); refresh();
    return { refresh: refresh, getStatus: quickStatus, canClearSelection: canClearSelection, clearSelection: clearSelection, beforeRender: function () { if (runtimeEngine) runtimeEngine.beforeRender(); }, beforeModelDispose: function () { if (runtimeEngine) runtimeEngine.reset(); }, handleShortcut: handleShortcut, undo: undo, redo: redo, save: function () { return save(activePanel || panels[0]); }, projectVertex: function (mesh, index) { return runtimeEngine && runtimeEngine.projectVertex(mesh, index); }, updateLanguage: function () { labels.forEach(function (pair) { pair[0].textContent = t(pair[1]); }); titles.forEach(function (pair) { pair[0].title = typeof pair[1] === 'function' ? pair[1]() : t(pair[1]); }); accessibleLabels.forEach(function (pair) { pair[0].setAttribute('aria-label', t(pair[1])); }); panels.forEach(function (p) { renderStatus(p); if (p.uvColor) p.uvColor.updateLanguage(); }); fillMeshes(); redraw(); },
      getEdits: function () { return clone(operationState()); }, getEditRevision: function () { return editRevision; }, restoreEdits: restoreEdits,
      getState: function () { var state = operationState(), summary = quickStatus(); return { token: token, busy: busy, dirty: summary.dirty, dirtyCount: summary.dirtyCount, hasUnappliedSelection: summary.hasUnappliedSelection, canSave: summary.canSave, edits: state, history: history.length, future: future.length, selectedFaces: activePanel && current(activePanel) ? Array.from(current(activePanel).marked) : [], selectedVertices: activePanel && current(activePanel) ? Array.from(current(activePanel).selected) : [], textureViews: panels.map(function (p) { return { panel: p.root.id, zoom: p.view.zoom, x: p.view.x, y: p.view.y, mode: p.textureMode.value }; }), runtime: runtimeEngine && runtimeEngine.getState(), lastSaved: lastSaved,
        samePosition: (function () { var p = panels.filter(function (panel) { return panel.modify; })[0], m = activePanel && activePanel.modify ? current(activePanel) : null, together = m ? samePosition(activePanel, m) : null;
          return { enabled: !!(p && p.moveTogether), partners: together ? together.partners.slice().sort(function (a, b) { return a - b; }) : [], groups: together ? together.groups.length : 0,
            builds: groupStats.builds, lookups: groupStats.lookups, lastBuildMs: groupStats.lastBuildMs, lastBuildVertices: groupStats.lastBuildVertices,
            // The tolerance the shown mesh's groups were built with (the constant before any build).
            tolerance: m && m.positionGroups ? m.positionGroups.index.tolerance : SAME_POSITION_TOLERANCE }; })() }; },
      dispose: function () { disposed = true; request++; runtimeGesture = null; if (runtimeEngine) runtimeEngine.dispose(); if (uvCursor) uvCursor.remove(); listeners.forEach(function (remove) { remove(); }); panels.forEach(function (p) { if (p.uvColor) p.uvColor.dispose(); p.root.remove(); }); style.remove(); cache = {}; } };
  }
  window.ViewerMeshTools = { create: create, normalizeInfluences: normalize, redistributeInfluence: redistributeInfluence, circleIntersectsTriangle: intersects,
    buildFaceConnectivity: buildFaceConnectivity, connectedFaces: connectedFaces, uvToView: uvToView, viewToUv: viewToUv, zoomView: zoomView,
    buildPositionGroups: buildPositionGroups, samePositionPartners: samePositionPartners, samePositionTolerance: SAME_POSITION_TOLERANCE };
})();
