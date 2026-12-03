#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SIFAS Costume Part Transplant — move ONE costume part (wings / tail / …)
=======================================================================
Where ``costume_transplant.py`` swaps a whole outfit, this tool moves a *single
part* of a costume — a pair of wings, a tail, a cape — from a DONOR model bundle
onto a TARGET model bundle, leaving everything else about the target (its body,
face, hair, its own clothes) untouched.

How SIFAS stores a "part"
-------------------------
In a SIFAS ``chXXXX_coYYYY_member`` bundle the costume is *baked into the single
Body SkinnedMeshRenderer* — body + clothing + any wings/tail are one mesh. A part
like a wing is therefore not a separate object you can copy wholesale; it is a
*region of vertices and triangles* inside the Body mesh that is skinned to its
own dedicated bones (e.g. ``Wing_L_00`` / ``Tail_01`` …). Those bones are
costume-specific: they exist in the donor's rig but not in a plain body rig.

So a part transplant is mesh surgery:

    1. pick the part's bones (a root bone + its descendants, or auto-detected as
       the donor body bones that the target does not have);
    2. select the vertices skinned to those bones, and the triangles that join
       them;
    3. inject the part's bones into the target rig (as real GameObjects /
       Transforms, with their SwingBone jiggle physics when present);
    4. append the part's vertices + triangles to the target Body mesh, remapping
       their bone indices to the target's (extended) bone list and their bind
       poses alongside;
    5. combine source textures and remap UVs into an atlas with no padding,
       retaining the target's original Body material and one sub-mesh so the
       game's CombineBody includes the transplanted faces. The optional empty
       UV mode first tries the donor's existing coordinates without atlas growth;
    6. world-space the result and re-anchor NodeScaling, exactly like
       costume_transplant, so swinging pieces render where they were modelled.

The target keeps its body geometry, bones, material identity, face and hair.
Its Body texture references and UVs change when a combined atlas is needed.

Usage
-----
    # graphical interface (run with no arguments, or --gui):
    python3 costume_part_transplant.py

    # inspect a bundle: list renderers, sub-meshes and candidate parts
    python3 costume_part_transplant.py inspect --bundle DONOR.unity

    # transplant a part (root bone names what to take; --auto picks the biggest
    # costume-specific bone group):
    python3 costume_part_transplant.py transplant \
        --donor WINGS.unity --target ME.unity --out OUT.unity --part-root Wing_L_00
    python3 costume_part_transplant.py transplant \
        --donor WINGS.unity --target ME.unity --out OUT.unity --auto --dry-run

    # verify the pure mesh-surgery maths (no bundle needed):
    python3 costume_part_transplant.py selftest

``--dry-run`` reports exactly what would be copied (bones, vertices, triangles,
sub-meshes, UV bounds) and writes nothing — run it first on your real files.

Verified against the same Unity 2018.4 uncompressed SIFAS model bundles as the
other tools. This is an unofficial, fan-made tool; use at your own risk.
"""

import os
import re
import sys
import zlib
import copy
import json as _json
import argparse
import importlib
import subprocess
import tempfile


# --------------------------------------------------------------------------
# self-contained multi-language support (English default; 한국어 / 日本語)
# Shares ~/.config/sifas_modding_tools/config.json with the other tools so the
# language picked in any one of them is remembered here too.
# --------------------------------------------------------------------------
class _LangStore:
    @staticmethod
    def _path():
        if os.name == "nt":
            base = os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
        else:
            base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        return os.path.join(base, "sifas_modding_tools", "config.json")

    def get_language(self):
        try:
            with open(self._path(), encoding="utf-8") as f:
                return _json.load(f).get("language")
        except Exception:
            return None

    def set_language(self, code):
        try:
            p = self._path()
            os.makedirs(os.path.dirname(p), exist_ok=True)
            data = {}
            try:
                with open(p, encoding="utf-8") as f:
                    data = _json.load(f)
            except Exception:
                pass
            data["language"] = code
            with open(p, "w", encoding="utf-8") as f:
                _json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass


_shared_i18n = _LangStore()
_LANG_NAMES = (("en", "English"), ("ko", "한국어"), ("ja", "日本語"))
_TRANSLATIONS = {
    "ko": {
        "Language": "언어",
        "SIFAS Costume Part Transplant": "SIFAS 코스튬 부위 이식",
        "Donor  (part source)": "공여 (부위 원본)",
        "Target (wearer / identity)": "대상 (착용자 / 정체성)",
        "Output bundle": "출력 번들",
        "Browse…": "찾아보기…",
        "Part to move": "옮길 부위",
        "Refresh part list": "부위 목록 새로고침",
        "Options": "옵션",
        "Preserve the part's jiggle physics (SwingBone)": "부위의 흔들림 물리(SwingBone) 유지",
        "Restore body collision for the part's bones": "부위 본의 바디 콜리전 복원",
        "Add the part as its own sub-mesh + material (keep its texture)":
            "부위를 별도 서브메시 + 머티리얼로 추가 (텍스처 유지)",
        "Patch the part's texture region onto the target body atlas":
            "부위 텍스처 영역을 대상 바디 아틀라스에 합성",
        "Reuse empty UV areas (otherwise build a texture atlas)":
            "빈 UV 영역 재사용 (겹치면 텍스처 아틀라스로 합침)",
        "Move to another empty UV area": "다른 빈 UV 영역으로 옮기기",
        "Match smaller textures to larger ones": "작은 이미지를 큰 이미지에 맞추기",
        "Texture and UV placement": "텍스처·UV 배치 방식",
        "Head meshes cannot use a new texture atlas. The game draws every head mesh with the original head material, so an atlas would never be shown and would move the blush. Choose Body as the receiving mesh, or use original or empty UV positions.":
            "머리 메시에는 새 텍스처 아틀라스를 사용할 수 없습니다. 게임은 머리 아래의 모든 메시를 원래 머리 머티리얼로 그리므로 아틀라스는 표시되지 않고 홍조 위치도 틀어집니다. 이식받을 메시로 Body를 고르거나, 원래 UV 위치 또는 빈 UV 영역을 사용하세요.",
        "Load the costume together with its face before transplanting onto a head mesh. The game draws the face's eyes and mouth from the same head texture, and their areas must be protected.":
            "머리 메시에 이식하려면 의상을 얼굴과 함께 불러오세요. 게임은 얼굴의 눈과 입도 같은 머리 텍스처로 그리므로 그 영역을 보호해야 합니다.",
        "The head texture has no free area for the selected part outside the face, eyes, mouth, blush and existing head meshes. Choose Body as the receiving mesh, or select a smaller part.":
            "머리 텍스처에 얼굴·눈·입·홍조와 기존 머리 메시를 피해 선택한 부분을 넣을 빈 곳이 없습니다. 이식받을 메시로 Body를 고르거나 더 작은 부분을 선택하세요.",
        "The face mesh cannot receive a part. The game rebuilds it into its combined face with the original head material and fixed blush positions. Choose Body or Hair as the receiving mesh.":
            "얼굴 메시에는 부분을 이식할 수 없습니다. 게임은 얼굴 메시를 원래 머리 머티리얼과 고정된 홍조 위치로 다시 합쳐 그립니다. 이식받을 메시로 Body나 Hair를 고르세요.",
        "One game material holds one culling setting, so the donor's and the receiving mesh's materials must match. Choose a receiving mesh whose material uses the same culling, such as Body or Hair.":
            "게임 머티리얼 하나에는 컬링 설정이 하나뿐이므로 도너 머티리얼과 이식받을 메시의 머티리얼이 같아야 합니다. 같은 컬링을 쓰는 머티리얼의 메시(Body나 Hair 등)를 이식받을 메시로 고르세요.",
        "A texture of the selected part has finer pixels for its UV area than the matching head texture. The head's textures keep their size, because the face, eyes and mouth are drawn from them. Choose Body as the receiving mesh.":
            "선택한 부분의 텍스처가 같은 UV 면적에 대해 대응하는 머리 텍스처보다 더 촘촘한 픽셀을 씁니다. 얼굴·눈·입이 머리 텍스처로 그려지므로 머리 텍스처의 크기는 바꾸지 않습니다. 이식받을 메시로 Body를 고르세요.",
        "The selected part's original UV position in the head texture is already used by the face, eyes, mouth, blush or another head mesh. Choose 'Move into empty UV areas', or Body as the receiving mesh.":
            "선택한 부분의 원래 UV 위치는 머리 텍스처에서 이미 얼굴·눈·입·홍조 또는 다른 머리 메시가 쓰고 있습니다. '빈 UV 영역으로 이동'을 고르거나, 이식받을 메시로 Body를 고르세요.",
        "The selected part's textures cannot be written into the head texture with their exact pixels; the log names the reason. Choose Body as the receiving mesh.":
            "선택한 부분의 텍스처를 원래 픽셀 그대로 머리 텍스처에 넣을 수 없습니다. 이유는 로그에 있습니다. 이식받을 메시로 Body를 고르세요.",
        "{slot}: the part uses {part} for a {part_main} main texture; the head uses {head} for {head_main}.":
            "{slot} — 이식할 부분: {part} (메인 텍스처 {part_main} 기준), 머리 텍스처: {head} (메인 텍스처 {head_main} 기준).",
        "{slot}: the part uses {part}; the head uses {head}.":
            "{slot} — 이식할 부분: {part}, 머리 텍스처: {head}.",
        "{slot} is already used at the part's original UV position.":
            "{slot}에서 이 부분의 원래 UV 위치는 이미 사용 중입니다.",
        "Island {island} of {islands} ({width}×{height} px) found no free texels in {slot}.":
            "UV 섬 {islands}개 중 {island}번째({width}×{height} px)가 {slot}에서 빈 텍셀을 찾지 못했습니다.",
        "The search stopped after {count} positions for island {island} of {islands}.":
            "UV 섬 {islands}개 중 {island}번째의 위치를 {count}곳까지 찾아보고 멈췄습니다.",
        "{donor}: _CullMode is {donor_value}, while {receiver} uses {receiver_value}.":
            "{donor}의 _CullMode: {donor_value}, {receiver}의 _CullMode: {receiver_value}.",
        "{donor} (_CullMode {donor_value}) is drawn from both sides like {receiver} (_CullMode 0); its back faces can show.":
            "{donor}(_CullMode {donor_value})는 {receiver}(_CullMode 0)처럼 앞뒷면 모두 그려지므로 뒷면이 보일 수 있습니다.",
        "{donor} (_CullMode {donor_value}) keeps its culling: it becomes its own submesh drawn by {copy}, a copy of {receiver} (_CullMode 0) with _CullMode {donor_value}.":
            "{donor}(_CullMode {donor_value}) — 컬링 유지: 별도 서브메시로 나뉘어 {receiver}(_CullMode 0)의 복사본인 {copy}(_CullMode {donor_value}) 머티리얼로 그려집니다.",
        "The head's BodyPartManager.headMaterial must be stored in the costume before grafting onto a head mesh.":
            "머리 메시에 이식하려면 머리의 BodyPartManager.headMaterial이 의상 파일 안에 저장되어 있어야 합니다.",
        "A head-texture mesh stores its vertices outside the bundle; reopen the original costume and face.":
            "머리 텍스처를 쓰는 메시의 정점 데이터가 번들 밖에 저장되어 있습니다. 원래 의상과 얼굴을 다시 여세요.",
        "A head-texture mesh is compressed; its texture area cannot be protected.":
            "머리 텍스처를 쓰는 메시가 압축되어 있어 그 텍스처 영역을 보호할 수 없습니다.",
        "A head-texture mesh has triangles without UV0 coordinates.":
            "머리 텍스처를 쓰는 메시에 UV0 좌표가 없는 삼각형이 있습니다.",
        "A head-texture mesh has invalid UV0 coordinates.":
            "머리 텍스처를 쓰는 메시의 UV0 좌표가 올바르지 않습니다.",
        "A head-texture mesh references an invalid vertex.":
            "머리 텍스처를 쓰는 메시가 잘못된 정점을 참조합니다.",
        "A head-texture surface references a mesh outside its bundle; its texture area cannot be protected.":
            "머리 텍스처를 쓰는 표면이 번들 밖의 메시를 참조하므로 그 텍스처 영역을 보호할 수 없습니다.",
        "Receiving mesh":
            "이식받을 메시",
        "Body and other meshes outside the head: the part keeps following its own bones, so a head accessory stays on the head. Its texture goes into that mesh's own texture, where an atlas is allowed, and the blush is not affected. Body and head meshes draw in the same order with the same outline.":
            "Body 등 머리 밖의 메시: 이식한 부분은 원래 본을 그대로 따라가므로 머리 장식은 계속 머리에 붙어 있습니다. 텍스처는 그 메시의 텍스처에 들어가며 아틀라스도 사용할 수 있고, 홍조에는 영향이 없습니다. Body와 머리 메시는 같은 순서와 같은 외곽선으로 그려집니다.",
        "Meshes under the head (such as Hair): the game draws every head mesh with the shared head material. The part's texture must fit in free head-texture space outside the face, eyes, mouth and blush; no atlas is made, and the face must be loaded. Body and head meshes draw in the same order with the same outline.":
            "머리 아래 메시(Hair 등): 게임은 머리 아래의 모든 메시를 공용 머리 머티리얼로 그립니다. 이식한 부분의 텍스처는 얼굴·눈·입·홍조 영역을 피해 머리 텍스처의 빈 곳에 들어가야 하며, 아틀라스는 만들지 않고 얼굴도 함께 불러와야 합니다. Body와 머리 메시는 같은 순서와 같은 외곽선으로 그려집니다.",
        "Reuse original UV positions": "원래 UV 위치 재사용",
        "Reuse original UV positions (overwrite)": "원래 UV 위치 재사용 (겹침 덮어쓰기)",
        "Reuse original UV positions (keep receiver colors)": "원래 UV 위치 재사용 (받는 의상 색 유지)",
        "Keep the original UV positions. Donor pixels overwrite overlapping costume areas and may change their color. Full-resolution face protection still applies. No padding is added.": "원래 UV 위치를 유지합니다. 겹치는 의상 영역의 픽셀을 도너 픽셀로 덮어쓰므로 색이 바뀔 수 있습니다. 원본 해상도의 얼굴 보호 영역은 유지됩니다. 패딩은 추가하지 않습니다.",
        "Keep the original UV positions and the receiving texture resolution. Retain the receiving pixels where occupied and copy donor pixels into unused areas only. No padding is added.": "원래 UV 위치와 받는 텍스처의 해상도를 유지합니다. 겹치는 곳은 받는 의상의 픽셀을 그대로 두고, 비어 있는 곳에만 도너 픽셀을 복사합니다. 패딩은 추가하지 않습니다.",
        "Match corresponding main, rimlight and other UV textures to the larger resolution and keep the original UV positions. If those positions are occupied, use a new atlas. Head meshes are never combined into an atlas. No padding is added.": "메인·림라이트 등 대응 이미지를 각각 큰 쪽 해상도로 맞추고 원래 UV 위치를 유지합니다. 원래 위치가 사용 중이면 새 아틀라스로 합칩니다. 머리 메시는 아틀라스로 합치지 않습니다. 패딩은 추가하지 않습니다.",
        "Move into empty UV areas": "빈 UV 영역으로 이동",
        "Move into empty UV areas (donor 50%)": "빈 UV 영역으로 이동 (도너 50%)",
        "Move into empty UV areas (donor 25%)": "빈 UV 영역으로 이동 (도너 25%)",
        "Reduce the donor UV textures before moving each island. The receiving textures keep their original sizes. If the islands still do not fit, use an atlas where supported.": "도너 UV 텍스처를 축소한 뒤 각 섬을 옮깁니다. 받는 쪽 텍스처의 크기는 유지합니다. 축소한 뒤에도 공간이 부족하면 지원되는 메시에 한해 아틀라스로 합칩니다.",
        "Keep main-texture resolution, match auxiliary-map ratios, and move each selected UV island with its textures into unused space. If no space fits, use a new atlas. Head meshes are never combined into an atlas. No padding is added.": "메인 텍스처 해상도는 유지하고 보조 맵의 비율을 맞춘 뒤, 선택한 UV 섬마다 텍스처와 함께 빈 공간으로 옮깁니다. 들어갈 공간이 없으면 새 아틀라스로 합칩니다. 머리 메시는 아틀라스로 합치지 않습니다. 패딩은 추가하지 않습니다.",
        "Build a new texture atlas": "새 아틀라스로 합치기",
        "Combine textures into a new atlas and remap UVs. Not available for head meshes. No padding is added.": "텍스처를 새 아틀라스로 합치고 UV를 다시 배치합니다. 머리 메시에는 사용할 수 없습니다. 패딩은 추가하지 않습니다.",
        "World-space the body mesh (so swinging parts render correctly)":
            "바디 메시를 월드 공간으로 (흔들리는 부위가 올바르게 렌더링되도록)",
        "Re-anchor NodeScaling to keep the wearer's body shape":
            "착용자 체형 유지를 위해 NodeScaling 재고정",
        "Preview only (dry-run) — report what would change, write nothing":
            "미리보기만 (dry-run) — 변경 내용만 보고하고 저장 안 함",
        "Transplant part": "부위 이식",
        "Save output bundle": "출력 번들 저장",
        "Select bundle": "번들 선택",
        "[error] choose donor, target, output and a part first.\n":
            "[오류] 먼저 공여·대상·출력과 부위를 선택하세요.\n",
        "\n[success] done — verified ✓\n": "\n[성공] 완료 — 검증됨 ✓\n",
        "\n[error] output has dangling references!\n": "\n[오류] 출력에 끊긴 참조가 있습니다!\n",
        "(load a donor bundle to list its parts)": "(공여 번들을 불러오면 부위가 표시됩니다)",
        "Triangle selection": "삼각형 선택 (깔끔/넓게)",
        "Weight threshold": "가중치 임계값",
        "Sub-mesh handling": "서브메시 처리",
    },
    "ja": {
        "Language": "言語",
        "SIFAS Costume Part Transplant": "SIFAS 衣装パーツ移植",
        "Donor  (part source)": "提供元（パーツソース）",
        "Target (wearer / identity)": "対象（着用者 / アイデンティティ）",
        "Output bundle": "出力バンドル",
        "Browse…": "参照…",
        "Part to move": "移動するパーツ",
        "Refresh part list": "パーツ一覧を更新",
        "Options": "オプション",
        "Preserve the part's jiggle physics (SwingBone)": "パーツのジグル物理（SwingBone）を保持",
        "Restore body collision for the part's bones": "パーツボーンのボディコリジョンを復元",
        "Add the part as its own sub-mesh + material (keep its texture)":
            "パーツを独立したサブメッシュ + マテリアルとして追加（テクスチャを保持）",
        "Patch the part's texture region onto the target body atlas":
            "パーツのテクスチャ領域を対象ボディアトラスに合成",
        "Reuse empty UV areas (otherwise build a texture atlas)":
            "空きUV領域を再利用（重なる場合はテクスチャアトラスに結合）",
        "Move to another empty UV area": "別の空きUV領域へ移動",
        "Match smaller textures to larger ones": "小さい画像を大きい画像に合わせる",
        "Texture and UV placement": "テクスチャ・UVの配置方法",
        "Head meshes cannot use a new texture atlas. The game draws every head mesh with the original head material, so an atlas would never be shown and would move the blush. Choose Body as the receiving mesh, or use original or empty UV positions.":
            "頭のメッシュには新しいテクスチャアトラスを使えません。ゲームは頭の下のすべてのメッシュを元の頭マテリアルで描画するため、アトラスは表示されず、チークの位置もずれます。移植先のメッシュにBodyを選ぶか、元のUV位置または空きUV領域を使ってください。",
        "Load the costume together with its face before transplanting onto a head mesh. The game draws the face's eyes and mouth from the same head texture, and their areas must be protected.":
            "頭のメッシュに移植するには、衣装を顔と一緒に読み込んでください。ゲームは顔の目と口も同じ頭テクスチャで描画するため、その領域を保護する必要があります。",
        "The head texture has no free area for the selected part outside the face, eyes, mouth, blush and existing head meshes. Choose Body as the receiving mesh, or select a smaller part.":
            "頭テクスチャに、顔・目・口・チークと既存の頭メッシュを避けて選択パーツを入れる空きがありません。移植先のメッシュにBodyを選ぶか、より小さいパーツを選択してください。",
        "The face mesh cannot receive a part. The game rebuilds it into its combined face with the original head material and fixed blush positions. Choose Body or Hair as the receiving mesh.":
            "顔のメッシュにはパーツを移植できません。ゲームは顔のメッシュを元の頭マテリアルと固定のチーク位置で結合し直して描画します。移植先のメッシュにBodyかHairを選んでください。",
        "One game material holds one culling setting, so the donor's and the receiving mesh's materials must match. Choose a receiving mesh whose material uses the same culling, such as Body or Hair.":
            "ゲームのマテリアル1つにはカリング設定が1つしかないため、ドナーと移植先のメッシュのマテリアルが一致する必要があります。同じカリングを使うマテリアルのメッシュ（BodyやHairなど）を移植先に選んでください。",
        "A texture of the selected part has finer pixels for its UV area than the matching head texture. The head's textures keep their size, because the face, eyes and mouth are drawn from them. Choose Body as the receiving mesh.":
            "選択したパーツのテクスチャは、同じUV面積に対して対応する頭テクスチャより細かいピクセルを使っています。顔・目・口は頭テクスチャで描画されるため、頭テクスチャのサイズは変更しません。移植先のメッシュにBodyを選んでください。",
        "The selected part's original UV position in the head texture is already used by the face, eyes, mouth, blush or another head mesh. Choose 'Move into empty UV areas', or Body as the receiving mesh.":
            "選択したパーツの元のUV位置は、頭テクスチャ上ですでに顔・目・口・チークまたは別の頭メッシュが使っています。「空きUV領域へ移動」を選ぶか、移植先のメッシュにBodyを選んでください。",
        "The selected part's textures cannot be written into the head texture with their exact pixels; the log names the reason. Choose Body as the receiving mesh.":
            "選択したパーツのテクスチャを元のピクセルのまま頭テクスチャに書き込めません。理由はログに記録されています。移植先のメッシュにBodyを選んでください。",
        "{slot}: the part uses {part} for a {part_main} main texture; the head uses {head} for {head_main}.":
            "{slot}：パーツは{part_main}のメインテクスチャに対して{part}、頭は{head_main}に対して{head}を使います。",
        "{slot}: the part uses {part}; the head uses {head}.":
            "{slot}：パーツは{part}、頭は{head}を使います。",
        "{slot} is already used at the part's original UV position.":
            "{slot}では、このパーツの元のUV位置はすでに使われています。",
        "Island {island} of {islands} ({width}×{height} px) found no free texels in {slot}.":
            "UVアイランド{islands}個中{island}番目（{width}×{height} px）は{slot}で空きテクセルを見つけられませんでした。",
        "The search stopped after {count} positions for island {island} of {islands}.":
            "UVアイランド{islands}個中{island}番目の位置を{count}か所まで探して停止しました。",
        "{donor}: _CullMode is {donor_value}, while {receiver} uses {receiver_value}.":
            "{donor}：_CullModeは{donor_value}ですが、{receiver}は{receiver_value}です。",
        "{donor} (_CullMode {donor_value}) is drawn from both sides like {receiver} (_CullMode 0); its back faces can show.":
            "{donor}（_CullMode {donor_value}）は{receiver}（_CullMode 0）と同じく両面が描画されるため、裏面が見えることがあります。",
        "{donor} (_CullMode {donor_value}) keeps its culling: it becomes its own submesh drawn by {copy}, a copy of {receiver} (_CullMode 0) with _CullMode {donor_value}.":
            "{donor}（_CullMode {donor_value}）はカリングを保ちます。別のサブメッシュに分かれ、{receiver}（_CullMode 0）を複製して_CullMode {donor_value}にした{copy}で描画されます。",
        "The head's BodyPartManager.headMaterial must be stored in the costume before grafting onto a head mesh.":
            "頭のメッシュに移植するには、頭のBodyPartManager.headMaterialが衣装ファイル内に保存されている必要があります。",
        "A head-texture mesh stores its vertices outside the bundle; reopen the original costume and face.":
            "頭テクスチャを使うメッシュの頂点データがバンドルの外に保存されています。元の衣装と顔を開き直してください。",
        "A head-texture mesh is compressed; its texture area cannot be protected.":
            "頭テクスチャを使うメッシュが圧縮されているため、そのテクスチャ領域を保護できません。",
        "A head-texture mesh has triangles without UV0 coordinates.":
            "頭テクスチャを使うメッシュに、UV0座標のない三角形があります。",
        "A head-texture mesh has invalid UV0 coordinates.":
            "頭テクスチャを使うメッシュのUV0座標が不正です。",
        "A head-texture mesh references an invalid vertex.":
            "頭テクスチャを使うメッシュが無効な頂点を参照しています。",
        "A head-texture surface references a mesh outside its bundle; its texture area cannot be protected.":
            "頭テクスチャを使う面がバンドル外のメッシュを参照しているため、そのテクスチャ領域を保護できません。",
        "Receiving mesh":
            "移植先のメッシュ",
        "Body and other meshes outside the head: the part keeps following its own bones, so a head accessory stays on the head. Its texture goes into that mesh's own texture, where an atlas is allowed, and the blush is not affected. Body and head meshes draw in the same order with the same outline.":
            "Bodyなど頭の外のメッシュ：移植したパーツは元のボーンに従うため、頭のアクセサリーは頭に付いたままです。テクスチャはそのメッシュのテクスチャに入り、アトラスも使えます。チークには影響しません。Bodyと頭のメッシュは同じ順序・同じアウトラインで描画されます。",
        "Meshes under the head (such as Hair): the game draws every head mesh with the shared head material. The part's texture must fit in free head-texture space outside the face, eyes, mouth and blush; no atlas is made, and the face must be loaded. Body and head meshes draw in the same order with the same outline.":
            "頭の下のメッシュ（Hairなど）：ゲームは頭の下のすべてのメッシュを共通の頭マテリアルで描画します。パーツのテクスチャは顔・目・口・チークの領域を避けて頭テクスチャの空きに収める必要があり、アトラスは作らず、顔も一緒に読み込む必要があります。Bodyと頭のメッシュは同じ順序・同じアウトラインで描画されます。",
        "Reuse original UV positions": "元のUV位置を再利用",
        "Reuse original UV positions (overwrite)": "元のUV位置を再利用（重なりを上書き）",
        "Reuse original UV positions (keep receiver colors)": "元のUV位置を再利用（受け側の色を維持）",
        "Keep the original UV positions. Donor pixels overwrite overlapping costume areas and may change their color. Full-resolution face protection still applies. No padding is added.": "元のUV位置を維持します。衣装の重なる領域を移植元のピクセルで上書きするため、色が変わることがあります。元の解像度での顔領域の保護は引き続き適用されます。パディングは追加しません。",
        "Keep the original UV positions and the receiving texture resolution. Retain the receiving pixels where occupied and copy donor pixels into unused areas only. No padding is added.": "元のUV位置と受け側のテクスチャ解像度を維持します。使用中のピクセルはそのままにし、空き領域にだけ移植元のピクセルをコピーします。パディングは追加しません。",
        "Match corresponding main, rimlight and other UV textures to the larger resolution and keep the original UV positions. If those positions are occupied, use a new atlas. Head meshes are never combined into an atlas. No padding is added.": "メイン・リムライトなど対応する画像をそれぞれ大きい方の解像度に合わせ、元のUV位置を維持します。その位置が使用中なら新しいアトラスに結合します。頭のメッシュはアトラスに結合しません。パディングは追加しません。",
        "Move into empty UV areas": "空きUV領域へ移動",
        "Move into empty UV areas (donor 50%)": "空きUV領域へ移動（移植元50%）",
        "Move into empty UV areas (donor 25%)": "空きUV領域へ移動（移植元25%）",
        "Reduce the donor UV textures before moving each island. The receiving textures keep their original sizes. If the islands still do not fit, use an atlas where supported.": "移植元のUVテクスチャを縮小してから各アイランドを移動します。受け側のテクスチャのサイズは維持します。それでも収まらない場合は、対応するメッシュでアトラスを使用します。",
        "Keep main-texture resolution, match auxiliary-map ratios, and move each selected UV island with its textures into unused space. If no space fits, use a new atlas. Head meshes are never combined into an atlas. No padding is added.": "メインテクスチャの解像度を維持し、補助マップの比率を合わせて、選択したUVアイランドごとにテクスチャと一緒に空き領域へ移動します。収まる空間がなければ新しいアトラスに結合します。頭のメッシュはアトラスに結合しません。パディングは追加しません。",
        "Build a new texture atlas": "新しいテクスチャアトラスを作成",
        "Combine textures into a new atlas and remap UVs. Not available for head meshes. No padding is added.": "テクスチャを新しいアトラスに結合し、UVを再配置します。頭のメッシュには使用できません。パディングは追加しません。",
        "World-space the body mesh (so swinging parts render correctly)":
            "ボディメッシュをワールド空間に（揺れるパーツが正しく描画されるよう）",
        "Re-anchor NodeScaling to keep the wearer's body shape":
            "着用者の体型を維持するためNodeScalingを再アンカー",
        "Preview only (dry-run) — report what would change, write nothing":
            "プレビューのみ（dry-run）— 変更内容を報告し保存しない",
        "Transplant part": "パーツ移植",
        "Save output bundle": "出力バンドルを保存",
        "Select bundle": "バンドルを選択",
        "[error] choose donor, target, output and a part first.\n":
            "[エラー] 先に提供元・対象・出力とパーツを選択してください。\n",
        "\n[success] done — verified ✓\n": "\n[成功] 完了 — 検証済み ✓\n",
        "\n[error] output has dangling references!\n": "\n[エラー] 出力に未解決の参照があります！\n",
        "(load a donor bundle to list its parts)": "(提供元バンドルを読み込むとパーツが表示されます)",
        "Triangle selection": "三角形の選択（クリーン/貪欲）",
        "Weight threshold": "ウェイトしきい値",
        "Sub-mesh handling": "サブメッシュ処理",
    },
}


def _normalize_lang(code):
    c = str(code or "").strip().lower().replace("-", "_").split("_")[0].split(".")[0]
    if c in ("ko", "kr", "kor"):
        return "ko"
    if c in ("ja", "jp", "jpn"):
        return "ja"
    return "en"


_LANG = _normalize_lang(
    (_shared_i18n.get_language() if _shared_i18n is not None else None)
    or os.environ.get("SIFAS_LANG", "en")
)


def _get_lang():
    return _LANG


def _set_lang(code, **_kw):
    global _LANG
    _LANG = _normalize_lang(code)
    if _shared_i18n is not None:
        try:
            _shared_i18n.set_language(_LANG)
        except Exception:
            pass
    return _LANG


def _lang_opts():
    return [tuple(x) for x in _LANG_NAMES]


def _tr(text, **kw):
    s = _TRANSLATIONS.get(_LANG, {}).get(text, text)
    return s.format(**kw) if kw else s


def _template_pattern(template):
    """A regex for one translated detail template; {name} matches its value,
    and a name used twice must match the same value again."""
    parts, seen, pattern = re.split(r"\{(\w+)\}", template), set(), []
    for index, part in enumerate(parts):
        if index % 2 == 0:
            pattern.append(re.escape(part))
        else:
            pattern.append(f"(?P={part})" if part in seen else f"(?P<{part}>.+?)")
            seen.add(part)
    return re.compile("".join(pattern))


def _tr_reason(text):
    """Translate the fixed sentences inside an error that also names assets.

    Detail templates ("{slot}: ...") are matched with their values kept, so
    slot names, sizes and counts survive translation.
    """
    table = _TRANSLATIONS.get(_LANG, {})
    for key, value in table.items():
        if len(key) > 40 and "{" not in key and key in text:
            text = text.replace(key, value)
    for key, value in table.items():
        if "{" in key and "}" in key:
            text = _template_pattern(key).sub(lambda match, value=value: value.format(**match.groupdict()), text)
    return text


# --------------------------------------------------------------------------
# dependency bootstrap (mirrors the other tools so Termux works too).
# numpy is required up front; UnityPy is loaded lazily so the pure mesh-surgery
# maths (and `selftest`) work without it / before it is installed.
# --------------------------------------------------------------------------
def is_termux():
    if "com.termux" in (os.environ.get("PREFIX", "") + os.environ.get("HOME", "")):
        return True
    return os.path.isdir("/data/data/com.termux")


def _run(cmd):
    try:
        subprocess.run(cmd, check=True)
        return True
    except Exception:
        return False


def _pip_install(pip_name):
    cmd = [sys.executable, "-m", "pip", "install", pip_name]
    return _run(cmd + ["--break-system-packages", "-q"]) or _run(cmd + ["-q"])


def _pkg_install_termux(pkg):
    if _run(["pkg", "install", "-y", pkg]) or _run(["apt", "install", "-y", pkg]):
        return True
    _run(["apt", "update", "-y"])
    return _run(["pkg", "install", "-y", pkg]) or _run(["apt", "install", "-y", pkg])


_TERMUX_PKG = {"PIL": "python-pillow", "Pillow": "python-pillow"}


def ensure_module(import_name, pip_name=None, hard=True):
    try:
        return importlib.import_module(import_name)
    except ImportError:
        pass
    pip_name = pip_name or import_name
    print(f"[setup] installing '{pip_name}' ...")
    if is_termux():
        pkg = _TERMUX_PKG.get(pip_name) or _TERMUX_PKG.get(import_name)
        if pkg:
            _pkg_install_termux(pkg)
            try:
                return importlib.import_module(import_name)
            except ImportError:
                pass
    _pip_install(pip_name)
    try:
        return importlib.import_module(import_name)
    except ImportError:
        msg = f"[setup] could not install '{pip_name}'. Install it manually and re-run."
        if not hard:
            print(msg)
            return None
        print(msg)
        if is_termux():
            print("    pkg install -y python-pillow")
            print("    pip install UnityPy --break-system-packages")
        else:
            print(f"    pip install {pip_name}")
        sys.exit(1)


np = ensure_module("numpy")

UnityPy = None
try:                                   # let pure functions import without UnityPy
    import UnityPy as _UnityPy
    UnityPy = _UnityPy
except Exception:
    pass


def _require_unitypy():
    global UnityPy
    if UnityPy is None:
        if is_termux():
            ensure_module("PIL", "Pillow")
        UnityPy = ensure_module("UnityPy")
    return UnityPy


def _require_pil(hard=False):
    return ensure_module("PIL", "Pillow", hard=hard)


# ==========================================================================
# 1. SIFAS mesh-format primitives (vertex stream + index buffer)
#    Channel order matches Unity 2018.4: 0=pos 1=normal 2=tangent 3=color
#    4..11=UV0..7  12=BlendWeight  13=BlendIndices.
# ==========================================================================
FMT_BYTES = {0: 4, 1: 2, 2: 1, 3: 1, 4: 2, 5: 2, 6: 1, 7: 1, 8: 2, 9: 2, 10: 4, 11: 4}
ATTR_POS, ATTR_NORMAL, ATTR_TANGENT, ATTR_COLOR = 0, 1, 2, 3
ATTR_UV0 = 4
ATTR_BLENDWEIGHT, ATTR_BLENDINDICES = 12, 13

# Runtime mesh-combine hard limits the engine enforces in MergeAndCombineBodyMesh
# (SIFAS 3.12.0 decompile). A transplant can load fine in Blender/AssetStudio yet
# fail CombineBody in-game if it blows past these. A part transplant ADDS bones to
# the body renderer, so this read-only check matters here. (From costume_transplant.py.)
COMBINE_BONE_MAX = 256      # bones in one combined SkinnedMeshRenderer
COMBINE_SKIN_MAX = 8        # bone influences per vertex
COMBINE_SAFE_SCALE = (0.2, 2.5)  # body-shape scale clamp range


def _align16(x):
    return (x + 15) & ~15


def stream_layout(tree):
    """Return (vc, chans, stride{stream:int}, start{stream:int}, total_bytes)."""
    vd = tree["m_VertexData"]
    vc = vd["m_VertexCount"]
    chans = vd["m_Channels"]
    by_stream = {}
    for ch in chans:
        if ch.get("dimension", 0) == 0:
            continue
        by_stream.setdefault(ch["stream"], []).append(ch)
    stride, start, cur = {}, {}, 0
    for s in sorted(by_stream):
        stride[s] = max(c["offset"] + c["dimension"] * FMT_BYTES[c["format"]]
                        for c in by_stream[s])
    for s in sorted(by_stream):
        start[s] = cur
        cur = _align16(cur + vc * stride[s])
    return vc, chans, stride, start, cur


def _block(u8, s, stride, start, vc):
    return u8[start[s]:start[s] + vc * stride[s]].reshape(vc, stride[s])


def read_attr(u8, attr, chans, stride, start, vc):
    """Read channel `attr` as float64 (or int64 for integer formats). None if absent."""
    if attr >= len(chans):
        return None
    ch = chans[attr]
    if ch.get("dimension", 0) == 0:
        return None
    s, off, dim, fmt = ch["stream"], ch["offset"], ch["dimension"], ch["format"]
    raw = _block(u8, s, stride, start, vc)[:, off:off + dim * FMT_BYTES[fmt]]
    if fmt == 0:
        return raw.copy().view("<f4").reshape(vc, dim).astype(np.float64)
    if fmt == 11:
        return raw.copy().view("<i4").reshape(vc, dim).astype(np.int64)
    if fmt == 10:
        return raw.copy().view("<u4").reshape(vc, dim).astype(np.int64)
    if fmt == 2:
        return raw.copy().reshape(vc, dim).astype(np.float64) / 255.0
    if fmt == 6:
        return raw.copy().reshape(vc, dim).astype(np.int64)
    raise NotImplementedError(f"vertex format {fmt} not supported (read)")


def write_attr(u8, arr, attr, chans, stride, start, vc):
    ch = chans[attr]
    s, off, dim, fmt = ch["stream"], ch["offset"], ch["dimension"], ch["format"]
    block = _block(u8, s, stride, start, vc)
    if fmt == 0:
        packed = np.ascontiguousarray(arr[:, :dim], "<f4").view(np.uint8)
        block[:, off:off + dim * 4] = packed.reshape(vc, dim * 4)
    elif fmt == 11:
        packed = np.ascontiguousarray(arr[:, :dim], "<i4").view(np.uint8)
        block[:, off:off + dim * 4] = packed.reshape(vc, dim * 4)
    elif fmt == 10:
        packed = np.ascontiguousarray(arr[:, :dim], "<u4").view(np.uint8)
        block[:, off:off + dim * 4] = packed.reshape(vc, dim * 4)
    elif fmt == 2:
        u = np.clip(arr[:, :dim] * 255.0 + 0.5, 0, 255).astype(np.uint8)
        block[:, off:off + dim] = u
    elif fmt == 6:
        block[:, off:off + dim] = np.clip(arr[:, :dim], 0, 255).astype(np.uint8)
    else:
        raise NotImplementedError(f"vertex format {fmt} not supported (write)")


def read_indices(tree):
    fmt = tree.get("m_IndexFormat", 0)
    buf = bytes(tree["m_IndexBuffer"])
    return np.frombuffer(buf, "<u2" if fmt == 0 else "<u4").astype(np.int64)


def submesh_triangles(tree):
    """Triangle indices in renderer material order, including Unity baseVertex."""
    raw = read_indices(tree)
    width = 2 if tree.get("m_IndexFormat", 0) == 0 else 4
    result = []
    for sub in tree.get("m_SubMeshes", []):
        if sub.get("topology", 0) != 0:
            raise ValueError("Only triangle submeshes can be transplanted.")
        start = int(sub.get("firstByte", 0)) // width
        count = int(sub.get("indexCount", 0))
        if count % 3 or start < 0 or start + count > len(raw):
            raise ValueError("The source submesh index range is invalid.")
        result.append(raw[start:start + count].reshape(-1, 3) + int(sub.get("baseVertex", 0)))
    return result


def get_skin(u8, tree, chans, stride, start, vc):
    """(weights[vc,4] float, bone_indices[vc,4] int) from vertex channels or m_Skin."""
    w = read_attr(u8, ATTR_BLENDWEIGHT, chans, stride, start, vc)
    bi = read_attr(u8, ATTR_BLENDINDICES, chans, stride, start, vc)
    if w is not None and bi is not None:
        return w.astype(np.float64), bi.astype(np.int64)
    skin = tree.get("m_Skin", [])
    if skin:
        W = np.zeros((vc, 4)); B = np.zeros((vc, 4), int)
        for i, e in enumerate(skin):
            for k in range(4):
                B[i, k] = e.get(f"boneIndex[{k}]", 0)
                W[i, k] = e.get(f"weight[{k}]", 0.0)
        return W, B
    return None, None


# --- 4x4 matrix helpers (Unity Matrix4x4f eRC = row R, col C) ---
def mat_from(d):
    return np.array([[d["e00"], d["e01"], d["e02"], d["e03"]],
                     [d["e10"], d["e11"], d["e12"], d["e13"]],
                     [d["e20"], d["e21"], d["e22"], d["e23"]],
                     [d["e30"], d["e31"], d["e32"], d["e33"]]], float)


def mat_to(M, dst):
    for r in range(4):
        for c in range(4):
            dst["e%d%d" % (r, c)] = float(M[r, c])


def _mat_dict(M):
    d = {}
    mat_to(M, d)
    return d


def _quat_mat(q):
    x, y, z, w = q
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y), 0],
                     [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x), 0],
                     [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y), 0],
                     [0, 0, 0, 1]], float)


def _trs(t, q, s):
    M = _quat_mat(q)
    M[:3, 0] *= s[0]; M[:3, 1] *= s[1]; M[:3, 2] *= s[2]
    M[0, 3], M[1, 3], M[2, 3] = t
    return M


# ==========================================================================
# 2. Pure mesh-surgery maths (numpy only — exercised by `selftest`)
#    These take plain typetree dicts + numpy arrays so they can be tested
#    without UnityPy or a real bundle.
# ==========================================================================
def bone_membership(n_bones, part_bone_ids):
    m = np.zeros(max(n_bones, 1), bool)
    for b in part_bone_ids:
        if 0 <= b < len(m):
            m[b] = True
    return m


def part_vertex_mask(W, BI, bone_is_part, threshold=0.5):
    """Boolean mask[vc]: a vertex belongs to the part when the weight summed over
    its part-bone influences reaches `threshold` (0.5 = "mostly the part")."""
    vc = W.shape[0]
    if vc == 0:
        return np.zeros(0, bool)
    idx = np.clip(BI, 0, len(bone_is_part) - 1)
    contrib = (W * bone_is_part[idx]).sum(axis=1)
    return contrib >= threshold


def part_triangles(tris, vmask, mode="all"):
    """Triangles to take. mode='all': every corner is a part vertex (clean seam);
    'any': at least one corner (greedier, may drag body verts)."""
    if len(tris) == 0:
        return tris.reshape(0, 3)
    m = vmask[tris]
    keep = m.all(axis=1) if mode == "all" else m.any(axis=1)
    return tris[keep]


def extract_subgeometry(part_tris):
    """used = sorted unique donor vertex ids referenced by the part triangles;
    local_tris = the same triangles renumbered to 0..len(used)-1."""
    if len(part_tris) == 0:
        return np.zeros(0, np.int64), part_tris.reshape(0, 3)
    used = np.unique(part_tris)
    local = np.searchsorted(used, part_tris)
    return used, local.astype(np.int64)


def build_bone_remap(donor_bone_names, target_bone_names, referenced_donor_ids):
    """Map each referenced donor bone id to a slot in the *combined* target bone
    list. Bones the target already has (by name) reuse that slot; the rest are
    appended after the target's bones. Returns (remap{donor_id:combined_idx},
    injected_donor_ids[in append order])."""
    tname2idx = {}
    for i, n in enumerate(target_bone_names):
        tname2idx.setdefault(n, i)
    remap, injected = {}, []
    nxt = len(target_bone_names)
    for di in sorted(int(x) for x in referenced_donor_ids):
        name = donor_bone_names[di] if di < len(donor_bone_names) else None
        if name is not None and name in tname2idx:
            remap[di] = tname2idx[name]
        else:
            remap[di] = nxt
            injected.append(di)
            nxt += 1
    return remap, injected


def remap_skin_indices(part_BI, remap, default_idx=0):
    """Translate donor bone indices on the part vertices to combined indices."""
    if len(part_BI) == 0:
        return part_BI.copy()
    mx = int(part_BI.max()) + 1 if part_BI.size else 1
    lut = np.full(max(mx, 1), default_idx, np.int64)
    for d, t in remap.items():
        if 0 <= d < len(lut):
            lut[d] = t
    return lut[np.clip(part_BI, 0, len(lut) - 1)]


def referenced_bone_ids(part_W, part_BI):
    """Donor bone ids that carry non-zero weight on the part vertices."""
    if len(part_BI) == 0:
        return []
    mask = part_W > 0
    return sorted({int(b) for b in part_BI[mask].ravel().tolist()})


def assemble_appended_buffer(tree, target_u8, append_attrs, new_vc):
    """Build a fresh vertex buffer for `new_vc` vertices: the existing target rows
    [0:tvc) copied verbatim per stream, then the appended rows filled from
    `append_attrs` {attr_index: ndarray(K, dim)}. Returns the new bytes.

    Assumes the channel layout is unchanged (only the count grows), which is true
    when donor and target share the SIFAS body vertex format."""
    tvc = tree["m_VertexData"]["m_VertexCount"]
    K = new_vc - tvc
    _, chans, ostride, ostart, _ = stream_layout(tree)
    # new layout for the larger count
    tree2 = {"m_VertexData": {"m_VertexCount": new_vc, "m_Channels": chans}}
    nvc, nchans, nstride, nstart, ntotal = stream_layout(tree2)
    buf = bytearray(ntotal)
    u8 = np.frombuffer(buf, np.uint8)
    # copy existing rows per stream (strides are identical, only the row count grew)
    for s in ostride:
        old_blk = target_u8[ostart[s]:ostart[s] + tvc * ostride[s]].reshape(tvc, ostride[s])
        new_blk = u8[nstart[s]:nstart[s] + nvc * nstride[s]].reshape(nvc, nstride[s])
        new_blk[:tvc, :] = old_blk
    # write appended rows channel by channel
    if K > 0:
        for attr, arr in append_attrs.items():
            ch = nchans[attr]
            if ch.get("dimension", 0) == 0:
                continue
            s, off, dim, fmt = ch["stream"], ch["offset"], ch["dimension"], ch["format"]
            blk = u8[nstart[s]:nstart[s] + nvc * nstride[s]].reshape(nvc, nstride[s])
            sub = blk[tvc:new_vc]
            a = np.asarray(arr, float)
            if a.shape[0] != K:
                raise ValueError(f"append channel {attr}: expected {K} rows, got {a.shape[0]}")
            if fmt == 0:
                sub[:, off:off + dim * 4] = np.ascontiguousarray(a[:, :dim], "<f4").view(np.uint8).reshape(K, dim * 4)
            elif fmt == 11:
                sub[:, off:off + dim * 4] = np.ascontiguousarray(a[:, :dim], "<i4").view(np.uint8).reshape(K, dim * 4)
            elif fmt == 10:
                sub[:, off:off + dim * 4] = np.ascontiguousarray(a[:, :dim], "<u4").view(np.uint8).reshape(K, dim * 4)
            elif fmt == 2:
                sub[:, off:off + dim] = np.clip(a[:, :dim] * 255.0 + 0.5, 0, 255).astype(np.uint8)
            elif fmt == 6:
                sub[:, off:off + dim] = np.clip(a[:, :dim], 0, 255).astype(np.uint8)
            else:
                raise NotImplementedError(f"vertex format {fmt} not supported (append)")
    return bytes(buf)


def collect_append_attrs(donor_tree, donor_u8, used, new_BI, new_W,
                         target_tree, mesh_root_delta=None, reflected=False):
    """Gather the per-channel values for the appended (part) vertices, sampled from
    the donor mesh at the `used` vertices. Skin channels (12/13) use the remapped
    new_BI / new_W. Positions/normals/tangents are moved by `mesh_root_delta`
    (4x4) so they land in the *target* mesh's space. Channels the target has but
    the donor lacks are zero-filled; channels the donor has but the target lacks
    are dropped."""
    dvc, dchans, dstride, dstart, _ = stream_layout(donor_tree)
    _, tchans, _, _, _ = stream_layout(target_tree)
    out = {}
    R = mesh_root_delta[:3, :3] if mesh_root_delta is not None else None
    # normals do NOT transform like positions/tangents under a non-uniform/sheared
    # delta: a direction uses R, but a normal (a covector) uses the inverse-transpose,
    # i.e. row-vector N' = N @ inv(R). For a pure rotation inv(R) == R.T so this is
    # identical to the old behaviour; only non-uniform scale/shear differs.
    R_inv = None
    if R is not None:
        try:
            R_inv = np.linalg.inv(R)
        except np.linalg.LinAlgError:
            R_inv = R.T
    for attr in range(len(tchans)):
        if tchans[attr].get("dimension", 0) == 0:
            continue
        if attr == ATTR_BLENDWEIGHT:
            out[attr] = new_W
            continue
        if attr == ATTR_BLENDINDICES:
            out[attr] = new_BI.astype(float)
            continue
        src = read_attr(donor_u8, attr, dchans, dstride, dstart, dvc)
        dim = tchans[attr]["dimension"]
        if src is None:
            out[attr] = np.zeros((len(used), dim))
            continue
        vals = src[used]
        if attr == ATTR_POS and mesh_root_delta is not None:
            h = np.c_[vals[:, :3], np.ones(len(vals))]
            vals = (h @ mesh_root_delta.T)[:, :3]
        elif attr in (ATTR_NORMAL, ATTR_TANGENT) and R is not None:
            v = vals.copy()
            v[:, :3] = vals[:, :3] @ (R_inv if attr == ATTR_NORMAL else R.T)
            n = np.linalg.norm(v[:, :3], axis=1, keepdims=True)
            n[n == 0] = 1.0
            v[:, :3] = v[:, :3] / n
            if reflected and attr == ATTR_TANGENT and v.shape[1] == 4:
                v[:, 3] *= -1
            vals = v
        out[attr] = vals
    return out


def splice_mesh(target_tree, donor_tree, part_tris_donor, used, new_BI, new_W,
                appended_bindposes, mesh_root_delta=None, new_submesh=False, reflected=False):
    """In-place splice of the part geometry into target_tree. Returns stats dict.

    target_tree / donor_tree are Unity Mesh typetrees. part_tris_donor are donor
    vertex-index triangles; `used` are the donor vertex ids to copy; new_BI/new_W
    are the part vertices' combined-index skin; appended_bindposes is the list of
    bind-pose matrices (4x4 numpy) for the newly injected bones, in append order.
    """
    tvc = target_tree["m_VertexData"]["m_VertexCount"]
    K = len(used)
    new_vc = tvc + K

    # donor vertex id -> appended target id
    order = {int(v): tvc + i for i, v in enumerate(used.tolist())}
    part_tris_target = np.vectorize(order.get)(part_tris_donor).astype(np.int64) \
        if len(part_tris_donor) else np.zeros((0, 3), np.int64)

    # 1) vertex buffer
    _, _, tstride, tstart, _ = stream_layout(target_tree)
    target_u8 = np.frombuffer(bytearray(target_tree["m_VertexData"]["m_DataSize"]), np.uint8)
    append_attrs = collect_append_attrs(donor_tree, np.frombuffer(
        bytearray(donor_tree["m_VertexData"]["m_DataSize"]), np.uint8),
        used, new_BI, new_W, target_tree, mesh_root_delta, reflected)
    new_buf = assemble_appended_buffer(target_tree, target_u8, append_attrs, new_vc)
    target_tree["m_VertexData"]["m_VertexCount"] = new_vc
    target_tree["m_VertexData"]["m_DataSize"] = new_buf

    # 2) skin: if the target stores skin in m_Skin (not channels), extend it too
    _, tchans, _, _, _ = stream_layout(target_tree)
    if tchans[ATTR_BLENDINDICES].get("dimension", 0) == 0 and target_tree.get("m_Skin"):
        skin = target_tree["m_Skin"]
        for i in range(K):
            e = {}
            for k in range(4):
                e[f"weight[{k}]"] = float(new_W[i, k])
                e[f"boneIndex[{k}]"] = int(new_BI[i, k])
            skin.append(e)

    # 3) index buffer + sub-meshes
    old_idx = read_indices(target_tree)
    idx_fmt = target_tree.get("m_IndexFormat", 0)
    old_width = 2 if idx_fmt == 0 else 4
    if new_vc > 65535 and idx_fmt == 0:
        idx_fmt = 1
        target_tree["m_IndexFormat"] = 1
    dtype = "<u2" if idx_fmt == 0 else "<u4"
    part_flat = part_tris_target.reshape(-1)
    submeshes = target_tree.get("m_SubMeshes", [])
    if old_width == 2 and idx_fmt == 1:
        for sub in submeshes:
            sub["firstByte"] = int(sub.get("firstByte", 0)) * 2
    if new_submesh and submeshes:
        combined = np.concatenate([old_idx, part_flat]).astype(dtype)
        target_tree["m_IndexBuffer"] = combined.tobytes()
        firstByte = len(old_idx) * (2 if idx_fmt == 0 else 4)
        sm = copy.deepcopy(submeshes[0])
        sm["firstByte"] = int(firstByte)
        sm["indexCount"] = int(part_flat.size)
        sm["firstVertex"] = int(tvc)
        sm["vertexCount"] = int(K)
        sm["baseVertex"] = 0
        sm["topology"] = submeshes[0].get("topology", 0)
        _set_submesh_aabb(sm, _part_positions_for_aabb(target_tree, tvc, new_vc))
        # widen earlier sub-meshes' vertexCount domain unchanged; just append ours
        submeshes.append(sm)
        target_tree["m_SubMeshes"] = submeshes
        added_submesh = len(submeshes) - 1
    else:
        # merge into the (last) body sub-mesh
        combined = np.concatenate([old_idx, part_flat]).astype(dtype)
        target_tree["m_IndexBuffer"] = combined.tobytes()
        if submeshes:
            sm = submeshes[-1]
            sm["indexCount"] = int(sm.get("indexCount", len(old_idx)) + part_flat.size)
            sm["vertexCount"] = int(sm.get("vertexCount", tvc) + K)
        added_submesh = None

    # 4) bind poses for the injected bones
    bp = target_tree.setdefault("m_BindPose", [])
    for M in appended_bindposes:
        bp.append(_mat_dict(M))

    # 5) bounds
    _recompute_local_aabb(target_tree)

    return {"new_vc": new_vc, "added_verts": K, "added_tris": len(part_tris_donor),
            "added_submesh": added_submesh, "index_format": idx_fmt}


def _part_positions_for_aabb(tree, lo, hi):
    vc, chans, stride, start, _ = stream_layout(tree)
    u8 = np.frombuffer(bytearray(tree["m_VertexData"]["m_DataSize"]), np.uint8)
    pos = read_attr(u8, ATTR_POS, chans, stride, start, vc)
    return pos[lo:hi] if pos is not None else None


def _set_submesh_aabb(sm, pos):
    box = sm.get("localAABB")
    if box is None or pos is None or len(pos) == 0:
        return
    mn, mx = pos.min(0), pos.max(0)
    c, e = (mn + mx) / 2, (mx - mn) / 2
    box["m_Center"] = {"x": float(c[0]), "y": float(c[1]), "z": float(c[2])}
    box["m_Extent"] = {"x": float(e[0]), "y": float(e[1]), "z": float(e[2])}


def _recompute_local_aabb(tree):
    vc, chans, stride, start, _ = stream_layout(tree)
    u8 = np.frombuffer(bytearray(tree["m_VertexData"]["m_DataSize"]), np.uint8)
    pos = read_attr(u8, ATTR_POS, chans, stride, start, vc)
    if pos is None:
        return
    mn, mx = pos.min(0), pos.max(0)
    c, e = (mn + mx) / 2, (mx - mn) / 2
    if tree.get("m_LocalAABB"):
        tree["m_LocalAABB"]["m_Center"] = {"x": float(c[0]), "y": float(c[1]), "z": float(c[2])}
        tree["m_LocalAABB"]["m_Extent"] = {"x": float(e[0]), "y": float(e[1]), "z": float(e[2])}


# ==========================================================================
# 3. bundle indexing / bone names / hierarchy / part detection
# ==========================================================================
def _index(env):
    objs = list(env.objects)
    return objs, {o.path_id: o for o in objs}


def _safe_tt(o):
    try:
        return o.read_typetree() if o is not None else None
    except Exception:
        return None


def _reader_with_pending_data(obj):
    """Read the bytes that the current graft will write for this object."""
    if obj.data is None:
        return obj
    from UnityPy.streams import EndianBinaryReader

    # UnityPy's typetree getter reads the original reader even after a save.
    staged = copy.copy(obj)
    staged.reader = EndianBinaryReader(obj.data, endian=obj.reader.endian)
    staged.byte_start = 0
    staged.byte_size = len(obj.data)
    return staged


def _go_name(id2, go_pid):
    o = id2.get(go_pid)
    return o.read().m_Name if o else None


def _transform_goname(id2, tpid):
    o = id2.get(tpid)
    if not o:
        return None
    t = _safe_tt(o)
    return _go_name(id2, t.get("m_GameObject", {}).get("m_PathID")) if t else None


def _name2transform(id2, head_paths=None):
    m = {}
    for pid, o in id2.items():
        if o.type.name == "Transform":
            n = _transform_goname(id2, pid)
            if head_paths is not None:
                n = head_paths.get(pid, n)
            if n is not None and n not in m:
                m[n] = pid
    return m


def _transform_parent_byname(id2):
    out = {}
    for pid, o in id2.items():
        if o.type.name != "Transform":
            continue
        t = _safe_tt(o) or {}
        cn = _go_name(id2, t.get("m_GameObject", {}).get("m_PathID"))
        fp = t.get("m_Father", {}).get("m_PathID")
        pn = _transform_goname(id2, fp) if fp else None
        if cn is not None:
            out[cn] = pn
    return out


def _local_trs_byname(id2):
    out = {}
    for pid, o in id2.items():
        if o.type.name != "Transform":
            continue
        t = _safe_tt(o)
        if not t:
            continue
        n = _go_name(id2, t.get("m_GameObject", {}).get("m_PathID"))
        if n is not None:
            out[n] = (t["m_LocalPosition"], t["m_LocalRotation"], t["m_LocalScale"])
    return out


def _accumulated_scale_byname(id2, head_paths=None):
    """GO name -> accumulated WORLD (uniform) scale: the product of the averaged local
    scale of every Transform from the bone up to the root.

    SIFAS body-shape nodes (Move, Head, *Size) scale ~uniformly, so averaging x/y/z is
    a faithful scalar. This is what lets the tool tell that a board target scales its
    whole body (Move ~0.927) while a head-anchored piece nets back to ~1.0 (Head 1.077
    cancels Move) — the per-bone ratio comes out right for every appendage. (Ported
    from costume_transplant.py.)"""
    tf = {}
    for pid, o in id2.items():
        if o.type.name != "Transform":
            continue
        t = _safe_tt(o)
        if not t:
            continue
        ls = t.get("m_LocalScale", {}) or {}
        avg = (float(ls.get("x", 1.0)) + float(ls.get("y", 1.0)) + float(ls.get("z", 1.0))) / 3.0
        father = t.get("m_Father", {}).get("m_PathID", 0)
        nm = _go_name(id2, t.get("m_GameObject", {}).get("m_PathID"))
        if head_paths is not None:
            nm = head_paths.get(pid, nm)
        tf[pid] = (avg, father, nm)
    out = {}
    for pid, (avg, father, nm) in tf.items():
        if nm is None:
            continue
        s, cur, guard = 1.0, pid, 0
        while cur in tf and guard < 512:       # guard against a malformed parent cycle
            a, f, _ = tf[cur]
            s *= a
            cur = f
            guard += 1
        out[nm] = s
    return out


def build_bone_name_map(env):
    """Avatar m_TOS: bone-name-hash -> transform path."""
    tos = {}
    for o in env.objects:
        if o.type.name == "Avatar":
            t = _safe_tt(o)
            if not t:
                continue
            for pair in t.get("m_TOS", []):
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    tos[int(pair[0]) & 0xFFFFFFFF] = pair[1]
    return tos


def _body_smr(objs):
    from graft_game_compat import canonical_body_smr
    return canonical_body_smr(objs)


def _smr_bone_names(id2, smr_tt):
    return [_transform_goname(id2, b["m_PathID"]) for b in smr_tt.get("m_Bones", [])]


def _bone_parent_array(id2, smr_tt):
    """Parent index within the SMR bone list (nearest ancestor that is also a
    bone), following Transform.m_Father. -1 = root."""
    pids = [b["m_PathID"] for b in smr_tt.get("m_Bones", [])]
    pid2idx = {p: i for i, p in enumerate(pids)}
    parent = []
    for p in pids:
        t = _safe_tt(id2.get(p)) or {}
        cur = (t.get("m_Father", {}).get("m_PathID") or 0)
        j, seen = -1, 0
        while cur and seen < 100000:
            if cur in pid2idx:
                j = pid2idx[cur]
                break
            ft = _safe_tt(id2.get(cur)) or {}
            cur = (ft.get("m_Father", {}).get("m_PathID") or 0)
            seen += 1
        parent.append(j)
    return parent


def _descendants(parent, root_idx):
    """All bone indices in the subtree rooted at root_idx (inclusive)."""
    children = {}
    for i, p in enumerate(parent):
        children.setdefault(p, []).append(i)
    out, stack = set(), [root_idx]
    while stack:
        i = stack.pop()
        if i in out:
            continue
        out.add(i)
        stack.extend(children.get(i, []))
    return out


def _bone_influence(donor_smr_tt, donor_mesh_tt):
    """vertex count weighted onto each bone index (length = len(m_Bones))."""
    nb = len(donor_smr_tt.get("m_Bones", []))
    infl = np.zeros(max(nb, 1))
    vc, chans, stride, start, _ = stream_layout(donor_mesh_tt)
    u8 = np.frombuffer(bytes(donor_mesh_tt["m_VertexData"]["m_DataSize"]), np.uint8)
    W, BI = get_skin(u8, donor_mesh_tt, chans, stride, start, vc)
    if W is None:
        return infl, 0
    BI = np.clip(BI, 0, nb - 1)
    cnt = np.zeros(max(nb, 1))
    for k in range(4):
        np.add.at(infl, BI[:, k], W[:, k])
        np.add.at(cnt, BI[:, k], (W[:, k] > 0).astype(float))
    return infl, cnt


def detect_parts(donor_objs, donor_id2, target_bone_names=None, *, renderer=None):
    """Group the donor body bones that are *costume-specific* (carry geometry and
    are not part of the shared base rig) into candidate parts, each a connected
    subtree. Returns [{root, root_idx, bones[names], bone_ids, verts, tris}]."""
    smr = renderer if renderer is not None else _body_smr(donor_objs)
    if smr is None:
        return [], None
    smr_tt = _safe_tt(smr)
    mesh = donor_id2.get(smr_tt["m_Mesh"]["m_PathID"]) if smr_tt else None
    mesh_tt = _safe_tt(mesh)
    if not mesh_tt or "m_VertexData" not in mesh_tt:
        # body renderer present but its Mesh object is missing/unreadable in the
        # bundle — bail cleanly instead of crashing deep in the skin read
        return [], None
    names = _smr_bone_names(donor_id2, smr_tt)
    parent = _bone_parent_array(donor_id2, smr_tt)
    infl, cnt = _bone_influence(smr_tt, mesh_tt)

    base = set(target_bone_names) if target_bone_names else _BASE_RIG
    # a bone is "costume" if its name is not in the base rig
    is_costume = [bool(n) and n not in base for n in names]
    # candidate roots: costume bones whose parent is NOT costume (subtree tops)
    parts = []
    for i, n in enumerate(names):
        if not is_costume[i]:
            continue
        p = parent[i]
        if p >= 0 and is_costume[p]:
            continue
        sub = _descendants(parent, i)
        v = sum(int(cnt[j]) for j in sub if j < len(cnt))
        if v == 0:
            continue
        parts.append({
            "root": n, "root_idx": i,
            "bone_ids": sorted(sub),
            "bones": [names[j] for j in sorted(sub)],
            "verts": v,
        })
    # triangle counts per part (a triangle belongs to the part whose bones own all
    # 3 corners) — fill in via a single skin read
    _annotate_part_triangles(parts, smr_tt, mesh_tt)
    parts.sort(key=lambda d: -d["verts"])
    return parts, {"smr": smr, "smr_tt": smr_tt, "mesh": mesh, "mesh_tt": mesh_tt,
                   "names": names, "parent": parent}


def _annotate_part_triangles(parts, smr_tt, mesh_tt):
    if not parts:
        return
    nb = len(smr_tt.get("m_Bones", []))
    vc, chans, stride, start, _ = stream_layout(mesh_tt)
    u8 = np.frombuffer(bytes(mesh_tt["m_VertexData"]["m_DataSize"]), np.uint8)
    W, BI = get_skin(u8, mesh_tt, chans, stride, start, vc)
    tris = read_indices(mesh_tt).reshape(-1, 3)
    for part in parts:
        if W is None:
            part["tris"] = 0
            continue
        bis = bone_membership(nb, part["bone_ids"])
        vmask = part_vertex_mask(W, BI, bis, 0.5)
        # accurate unique-vertex count at the default 0.5 threshold (matching the
        # triangle count and what a transplant actually selects). The provisional
        # `verts` set in detect_parts sums per-bone influence counts, so a vertex
        # weighted onto several of the part's bones was counted once per bone.
        part["verts"] = int(vmask.sum())
        part["tris"] = int(len(part_triangles(tris, vmask, "all")))


# A minimal shared SIFAS base-body rig. Used only as a fallback when no target
# bone list is supplied (e.g. `inspect` on a single bundle). Costume parts are
# bones *outside* this set. This does not need to be exhaustive — supplying the
# target's own bone list (which a transplant always does) is the precise check.
_BASE_RIG = {
    "Position", "Hips", "Spine", "Spine1", "Spine2", "Neck", "Head",
    "LeftShoulder", "RightShoulder", "LeftArm", "RightArm",
    "LeftForeArm", "RightForeArm", "LeftHand", "RightHand",
    "LeftUpLeg", "RightUpLeg", "LeftLeg", "RightLeg", "LeftFoot", "RightFoot",
    "LeftToeBase", "RightToeBase", "Breast_L", "Breast_R", "Breast_Offset",
    "HipsSize", "Skirt", "Skirt_Offset",
}
# Anatomical scaling/roll/finger joints occur in real costume bundles too.
# They are shared body parts, not automatically detected costume accessories.
_BASE_RIG |= {"BreastSize", "LeftBreast", "RightBreast", "LeftArmRoll", "RightArmRoll",
              "LeftForeArmRoll", "RightForeArmRoll", "LeftUpLegRoll", "RightUpLegRoll",
              "LeftLegRoll", "RightLegRoll", "Root", "Move", "All", "Center"}
_BASE_RIG |= {side + "Hand" + finger + str(joint)
              for side in ("Left", "Right") for finger in ("Thumb", "Index", "Middle", "Ring", "Pinky")
              for joint in (1, 2, 3)}
# common costume-part name stems, used to label auto-detected groups
_PART_HINTS = ("wing", "tsubasa", "tail", "shippo", "cape", "manto", "ribbon",
               "feather", "horn", "tsuno", "ear", "mimi", "halo", "wear")


# --------------------------------------------------------------------------
# special-case detection: masked / "board-face" models (e.g. Rina-chan board)
# --------------------------------------------------------------------------
# A few SIFAS members render the face as a screen of *static* MeshRenderer parts
# (eye_*/mouth_*/Mask/HeadSet_*) hung off an accessory head hierarchy (Head ->
# Head_All -> Head_Face) driven by MemberFace / BodyPartManager, and ship the whole
# model authored in its OWN offset coordinate space. World-spacing the body
# (forcing its mesh root to identity) desyncs it from the untouched face/expression
# meshes and HANGS the in-game load. transplant_part must therefore skip the
# world-space bake on such a target. Ported from costume_transplant.py.
def detect_board_face_model(objs, id2, *, renderer=None):
    """Return None for a standard model, else a dict describing the masked/board model:
    {"kind", "face_parts": int, "anchor_bones": set[str], "markers": list[str]}."""
    body = renderer if renderer is not None else _body_smr(objs)
    if body is None:
        return None
    skeleton, body_bones = set(), set()
    for o in objs:
        if o.type.name == "SkinnedMeshRenderer":
            for b in (_safe_tt(o) or {}).get("m_Bones", []):
                n = _transform_goname(id2, b["m_PathID"])
                if n:
                    skeleton.add(n)
    for b in (_safe_tt(body) or {}).get("m_Bones", []):
        n = _transform_goname(id2, b["m_PathID"])
        if n:
            body_bones.add(n)
    go_with_mr = {(_safe_tt(o) or {}).get("m_GameObject", {}).get("m_PathID")
                  for o in objs if o.type.name == "MeshRenderer"}
    tf_children, tf_goname, tf_gopid, name2tfpid = {}, {}, {}, {}
    for o in objs:
        if o.type.name == "Transform":
            t = _safe_tt(o) or {}
            gp = t.get("m_GameObject", {}).get("m_PathID")
            tf_gopid[o.path_id] = gp
            nm = _go_name(id2, gp)
            tf_goname[o.path_id] = nm
            tf_children[o.path_id] = [c["m_PathID"] for c in t.get("m_Children", [])]
            if nm and nm not in name2tfpid:
                name2tfpid[nm] = o.path_id

    def subtree_has_mr(tpid):
        stack, seen = [tpid], set()
        while stack:
            p = stack.pop()
            if p in seen:
                continue
            seen.add(p)
            if tf_gopid.get(p) in go_with_mr:
                return True
            stack.extend(tf_children.get(p, []))
        return False

    # a body bone is an accessory anchor if it has a NON-skeletal child whose subtree
    # contains static mesh parts (the mask / face board)
    anchor_bones = set()
    for bn in body_bones:
        tpid = name2tfpid.get(bn)
        if tpid is None:
            continue
        for cpid in tf_children.get(tpid, []):
            if tf_goname.get(cpid) in skeleton:
                continue
            if subtree_has_mr(cpid):
                anchor_bones.add(bn)
                break
    have = set(_scriptname_map(objs).values())
    face_parts = sum(1 for gp in go_with_mr
                     if not (_go_name(id2, gp) or "").startswith("Shadow"))
    if not anchor_bones or not ("MemberFace" in have or face_parts >= 4):
        return None
    markers = [m for m in ("MemberFace", "BodyPartManager") if m in have]
    markers.append("anchor:" + ",".join(sorted(anchor_bones)))
    return {"kind": "board-face", "face_parts": face_parts,
            "anchor_bones": anchor_bones, "markers": markers}


# ==========================================================================
# 4. object injection (recreate the part's bones — GameObject/Transform, plus
#    SwingBone physics when present — in the target bundle)
# ==========================================================================
def _serialized_file(env):
    bf = list(env.files.values())[0]
    sf = [v for v in bf.files.values() if type(v).__name__ == "SerializedFile"][0]
    return bf, sf


def _scriptname_map(objs):
    return {o.path_id: _safe_tt(o).get("m_ClassName")
            for o in objs if o.type.name == "MonoScript"}


def _rand_pids(n, used):
    import random
    out = []
    while len(out) < n:
        p = random.randint(10 ** 17, 9 * 10 ** 17)
        if p not in used and p not in out:
            out.append(p)
    return out


def _make_object(sf, template, new_pid, tree):
    """Append a brand-new object to a SerializedFile, reusing template's type info."""
    from UnityPy.files.ObjectReader import ObjectReader
    o = ObjectReader(
        assets_file=sf, reader=template.reader, path_id=new_pid,
        type_id=template.type_id, serialized_type=template.serialized_type,
        class_id=template.class_id, type=template.type,
        byte_start=template.byte_start, byte_size=template.byte_size,
        is_destroyed=getattr(template, "is_destroyed", 0),
        is_stripped=getattr(template, "is_stripped", 0),
    )
    sf.objects[new_pid] = o
    o.save_typetree(tree)
    return o


def _template(objs, cls, scriptnames=None, script_class=None):
    for o in objs:
        if o.type.name != cls:
            continue
        if script_class is None:
            return o
        if scriptnames.get(_safe_tt(o).get("m_Script", {}).get("m_PathID")) == script_class:
            return o
    return None


def _find_swingbone_manager(objs, scriptnames):
    for o in objs:
        if o.type.name == "MonoBehaviour" and \
                scriptnames.get(_safe_tt(o).get("m_Script", {}).get("m_PathID")) == "SwingBoneManager":
            return o
    return None


def _manager_colliders(objs, id2, scriptnames):
    mgr = _find_swingbone_manager(objs, scriptnames)
    out = []
    if not mgr:
        return out
    for c in _safe_tt(mgr).get("colliders", []):
        pid = c.get("m_PathID")
        co = id2.get(pid)
        bone = _go_name(id2, _safe_tt(co).get("m_GameObject", {}).get("m_PathID")) if co else None
        out.append((pid, bone))
    return out


def _swingbone_script_pid(objs, scriptnames):
    for pid, n in scriptnames.items():
        if n == "SwingBone":
            return pid
    return None


def _path_of_bone(id2, name, parents=None):
    """Slash path from a root to `name`, for the CRC32 m_BoneNameHashes entry.

    Pass a precomputed `parents` (child GO name -> parent GO name) to avoid
    rebuilding the whole transform map per call AND to include bones that were just
    injected (and so are absent from `id2`); without it the path of an injected bone
    would collapse to its bare leaf name and hash wrong."""
    if parents is None:
        parents = _transform_parent_byname(id2)
    chain, cur, seen = [], name, 0
    while cur is not None and seen < 1000:
        chain.append(cur)
        cur = parents.get(cur)
        seen += 1
    return "/".join(reversed(chain))


def _bone_name_hash(path):
    return zlib.crc32(path.encode("utf-8")) & 0xFFFFFFFF


def _bone_key_label(key):
    return "/".join(("Head_All", *key)) if isinstance(key, tuple) else key


# SwingColliderId enum from the SIFAS 3.12.0 decompile: a SwingBone's colliderIds
# entries are a STABLE body-region identity, not a positional index into the
# manager's collider list. Mapping the owning body-bone name -> this value is
# order-independent and matches what the engine actually reads. (Ported from
# costume_transplant.py — keeping these in sync avoids the collision-region drift.)
SWING_COLLIDER_ID = {
    "Hips": 1, "LeftUpLeg": 2, "LeftLeg": 3, "LeftFoot": 4,
    "RightUpLeg": 5, "RightLeg": 6, "RightFoot": 7, "Spine1": 8, "Spine2": 9,
    "LeftShoulder": 10, "LeftArm": 11, "LeftForeArm": 12, "LeftHand": 13,
    "Neck": 14, "RightShoulder": 15, "RightArm": 16, "RightForeArm": 17,
    "RightHand": 18,
}


def _collider_id_for_bone(bone, fallback_index):
    """colliderIds value for a collider sitting on `bone`. Uses the engine's
    SwingColliderId enum when the bone is a known body region, else falls back to
    the old 1-based manager index (no regression for unrecognised bones)."""
    return SWING_COLLIDER_ID.get(bone, fallback_index + 1)


def inject_bone_chain(donor, target, inject_names, name2tf_target,
                      preserve_physics=True, restore_collision=True, log=lambda *a: None,
                      donor_head_paths=None, target_head_paths=None):
    """Recreate donor bone chains (GameObject + Transform, plus SwingBone when the
    donor bone has one and the target has SwingBone infrastructure) inside the
    target. Returns ({donor_bone_name: new_target_transform_path_id}, child_adds).

    A degraded variant of costume_transplant.inject_appendage_bones: physics is
    optional, so a static part (no SwingBone) still transplants."""
    do, did = _index(donor)
    to, tid = _index(target)

    _, t_sf = _serialized_file(target)

    d_scripts = _scriptname_map(do)
    t_scripts = _scriptname_map(to)

    d_cols = _manager_colliders(do, did, d_scripts)
    t_cols = _manager_colliders(to, tid, t_scripts)
    d_colpid_to_bone = {pid: bone for pid, bone in d_cols}
    t_bone_to_colpid = {bone: pid for pid, bone in t_cols if bone}
    t_bone_to_colidx = {bone: i for i, (pid, bone) in enumerate(t_cols) if bone}

    d_go_by_name, d_tf_by_go, d_tfpid_to_goname, d_go_keys = {}, {}, {}, {}
    for o in do:
        if o.type.name == "Transform":
            t = _safe_tt(o)
            gp = t.get("m_GameObject", {}).get("m_PathID")
            d_tf_by_go[gp] = o
            name = (donor_head_paths or {}).get(o.path_id, _go_name(did, gp))
            d_tfpid_to_goname[o.path_id] = d_go_keys[gp] = name
            if gp in did:
                d_go_by_name[name] = did[gp]
    d_swing_by_goname = {}
    for o in do:
        if o.type.name == "MonoBehaviour" and \
                d_scripts.get(_safe_tt(o).get("m_Script", {}).get("m_PathID")) == "SwingBone":
            t = _safe_tt(o)
            gn = d_go_keys.get(t.get("m_GameObject", {}).get("m_PathID"))
            if gn is not None:
                d_swing_by_goname[gn] = t
                d_tfpid_to_goname[o.path_id] = gn

    t_sb_script = _swingbone_script_pid(to, t_scripts)
    t_mgr = _find_swingbone_manager(to, t_scripts)
    go_tmpl = _template(to, "GameObject")
    tf_tmpl = _template(to, "Transform")
    mb_tmpl = _template(to, "MonoBehaviour", t_scripts, "SwingBone")
    have_phys = bool(t_mgr and mb_tmpl and t_sb_script)
    if not (go_tmpl and tf_tmpl):
        raise RuntimeError("target lacks GameObject/Transform templates; cannot inject bones")
    want_phys = preserve_physics and have_phys

    used = set(t_sf.objects.keys())
    d_parent = {
        name: d_tfpid_to_goname.get(_safe_tt(d_tf_by_go[go.path_id]).get("m_Father", {}).get("m_PathID"))
        for name, go in d_go_by_name.items()
    }
    # A weighted child often has an unweighted offset/root parent. Omitting it
    # attaches the child to world zero, although every PPtr still validates.
    expanded = set(n for n in inject_names if n in d_go_by_name and n not in name2tf_target)
    for name in list(expanded):
        parent, seen = d_parent.get(name), set()
        while parent is not None and parent not in name2tf_target:
            if parent in seen: raise ValueError("The donor part hierarchy is circular.")
            seen.add(parent)
            if parent not in d_go_by_name: raise ValueError("A donor part ancestor is unavailable.")
            expanded.add(parent); parent = d_parent.get(parent)
    if preserve_physics:
        from costume_transplant import physics_dependency_names
        inject_names = physics_dependency_names(do, did, d_scripts, sorted(expanded, key=str),
                                                name2tf_target, head_paths=donor_head_paths)
    else:
        inject_names = sorted(expanded, key=str)
    go_pid = dict(zip(inject_names, _rand_pids(len(inject_names), used)))
    used |= set(go_pid.values())
    tf_pid = dict(zip(inject_names, _rand_pids(len(inject_names), used)))
    used |= set(tf_pid.values())
    swing_owners = [n for n in inject_names if n in d_swing_by_goname] if want_phys else []
    mb_pid = dict(zip(swing_owners, _rand_pids(len(swing_owners), used)))
    used |= set(mb_pid.values())

    def tf_of(name):
        if name in tf_pid:
            return tf_pid[name]
        return name2tf_target.get(name)

    new_swing_pids = []

    for name in inject_names:
        d_go = d_go_by_name[name]
        d_tf = d_tf_by_go[d_go.path_id]
        d_go_tt = _safe_tt(d_go)
        d_tf_tt = _safe_tt(d_tf)

        go_tt = copy.deepcopy(d_go_tt)
        comps = [{"component": {"m_FileID": 0, "m_PathID": tf_pid[name]}}]
        if name in mb_pid:
            comps.append({"component": {"m_FileID": 0, "m_PathID": mb_pid[name]}})
        go_tt["m_Component"] = comps
        _make_object(t_sf, go_tmpl, go_pid[name], go_tt)

        tf_tt = copy.deepcopy(d_tf_tt)
        tf_tt["m_GameObject"] = {"m_FileID": 0, "m_PathID": go_pid[name]}
        father_name = d_parent.get(name)
        tf_tt["m_Father"] = {"m_FileID": 0, "m_PathID": tf_of(father_name) or 0}
        children, seen_ch = [], set()
        for c in d_tf_tt.get("m_Children", []):
            cn = d_tfpid_to_goname.get(c["m_PathID"])
            cp = tf_pid.get(cn)
            if cp and cp not in seen_ch:
                children.append({"m_FileID": 0, "m_PathID": cp})
                seen_ch.add(cp)
        tf_tt["m_Children"] = children
        _make_object(t_sf, tf_tmpl, tf_pid[name], tf_tt)

    if swing_owners:
        d_mgr = _find_swingbone_manager(do, d_scripts)
        d_mgr_tt = _safe_tt(d_mgr) if d_mgr else {"bones": []}
        donor_idx_name = []
        for b in d_mgr_tt.get("bones", []) + d_mgr_tt.get("lodBones", []):
            donor_idx_name.append(d_tfpid_to_goname.get(b["m_PathID"]))
        target_manager = _safe_tt(t_mgr)
        t_existing_bones = target_manager.get("bones", [])
        base = len(t_existing_bones)
        from graft_game_rules import head_game_object_paths
        t_go_keys = head_game_object_paths(tid, target_head_paths)
        target_name_idx, target_swing_pids = {}, {}
        for i, b in enumerate(t_existing_bones + target_manager.get("lodBones", [])):
            co = tid.get(b["m_PathID"])
            gp = _safe_tt(co).get("m_GameObject", {}).get("m_PathID") if co else None
            nm = t_go_keys.get(gp, _go_name(tid, gp))
            if nm is not None:
                target_name_idx[nm] = i + (len(swing_owners) if i >= base else 0)
                target_swing_pids[nm] = b["m_PathID"]
        inj_owner_newidx = {nm: base + k for k, nm in enumerate(swing_owners)}

        def remap_idx(idx):
            if idx is None or idx < 0 or idx >= len(donor_idx_name):
                return -1
            nm = donor_idx_name[idx]
            if nm in inj_owner_newidx:
                return inj_owner_newidx[nm]
            return target_name_idx.get(nm, -1)

        base_sb_tt = mb_tmpl.read_typetree()
        _skip = ("m_GameObject", "m_Script", "m_Name")
        for name in swing_owners:
            donor_sb = d_swing_by_goname[name]
            sb = copy.deepcopy(base_sb_tt)
            for k in sb:
                if k in donor_sb and k not in _skip:
                    sb[k] = copy.deepcopy(donor_sb[k])
            sb["m_GameObject"] = {"m_FileID": 0, "m_PathID": go_pid[name]}
            sb["m_Script"] = {"m_FileID": 0, "m_PathID": t_sb_script}
            child_goname = d_tfpid_to_goname.get(sb.get("child", {}).get("m_PathID"))
            sb["child"] = {"m_FileID": 0, "m_PathID": tf_of(child_goname) or 0}
            sib_goname = d_tfpid_to_goname.get(sb.get("sibling", {}).get("m_PathID"))
            sb["sibling"] = {"m_FileID": 0, "m_PathID": mb_pid.get(sib_goname, target_swing_pids.get(sib_goname, 0))}
            for key in ("parentIndex", "childIndex", "siblingIndex"):
                if key in sb:
                    sb[key] = remap_idx(sb[key])
            new_cols, new_ids = [], []
            if restore_collision:
                for c in donor_sb.get("colliders", []):
                    bone = d_colpid_to_bone.get(c.get("m_PathID"))
                    if bone in t_bone_to_colpid:
                        new_cols.append({"m_FileID": 0, "m_PathID": t_bone_to_colpid[bone]})
                        new_ids.append(_collider_id_for_bone(bone, t_bone_to_colidx[bone]))
            if "colliders" in sb:
                sb["colliders"] = new_cols
            if "colliderIds" in sb:
                sb["colliderIds"] = new_ids
            _make_object(t_sf, mb_tmpl, mb_pid[name], sb)
            new_swing_pids.append(mb_pid[name])

        if new_swing_pids:
            mtt = t_mgr.read_typetree()
            mtt.setdefault("bones", []).extend(
                {"m_FileID": 0, "m_PathID": p} for p in new_swing_pids)
            t_mgr.save_typetree(mtt)

    child_adds = {}
    for name in inject_names:
        father_name = d_parent.get(name)
        if father_name in tf_pid:
            continue
        if name2tf_target.get(father_name) is None:
            continue
        child_adds.setdefault(name2tf_target[father_name], []).append(tf_pid[name])

    log(f"[ok] injected {len(inject_names)} bone(s)"
        + (f" with {len(new_swing_pids)} swing component(s)" if new_swing_pids else " (no physics)")
        + f": {', '.join(_bone_key_label(name) for name in inject_names)}")
    return {n: tf_pid[n] for n in inject_names}, child_adds


def wire_child_adds(target_id2, child_adds, log=lambda *a: None):
    """Append injected appendage roots to their parent bone's m_Children."""
    if not child_adds:
        return
    t_tf = {}
    for pid, o in target_id2.items():
        if o.type.name == "Transform":
            n = _go_name(target_id2, _safe_tt(o).get("m_GameObject", {}).get("m_PathID"))
            if n is not None and n not in t_tf:
                t_tf[n] = o
    for name, cpids in child_adds.items():
        o = target_id2.get(name) if isinstance(name, int) else t_tf.get(name)
        if o is None:
            continue
        tt = o.read_typetree()
        existing = {c["m_PathID"] for c in tt.get("m_Children", [])}
        for cpid in cpids:
            if cpid not in existing:
                tt.setdefault("m_Children", []).append({"m_FileID": 0, "m_PathID": cpid})
                existing.add(cpid)
        o.save_typetree(tt)


# ==========================================================================
# 5. material / texture transplant (for the "own sub-mesh" path)
# ==========================================================================
_TEX_META = ("m_Width", "m_Height", "m_TextureFormat", "m_CompleteImageSize",
             "m_MipCount", "m_MipMap", "m_TextureSettings", "m_ColorSpace",
             "m_TextureDimension", "m_LightmapFormat", "m_IsReadable",
             "m_ImageCount", "m_ForcedFallbackFormat")


def copy_material_with_textures(donor, target, donor_mat_pid, log=lambda *a: None):
    """Deep-copy a donor Material (and every texture it references) into the target
    bundle as brand-new objects. Returns the new material path id, or None."""
    do, did = _index(donor)
    to, tid = _index(target)
    _, t_sf = _serialized_file(target)
    d_mat = did.get(donor_mat_pid)
    if not d_mat:
        return None
    mat_tmpl = _template(to, "Material")
    tex_tmpl = _template(to, "Texture2D")
    if not (mat_tmpl and tex_tmpl):
        log("[warn] target has no Material/Texture2D template; cannot copy part material")
        return None
    used = set(t_sf.objects.keys())

    def inject_tex(d_tex_pid):
        d_obj = did.get(d_tex_pid)
        if not d_obj:
            return 0
        dtt = copy.deepcopy(d_obj.read_typetree())
        try:
            dtt["image data"] = d_obj.read().get_image_data()
        except Exception:
            pass
        dtt["m_StreamData"] = {"offset": 0, "size": 0, "path": ""}
        npid = _rand_pids(1, used)[0]
        used.add(npid)
        _make_object(t_sf, tex_tmpl, npid, dtt)
        return npid

    mtt = copy.deepcopy(d_mat.read_typetree())
    # the deep-copied material still points m_Shader at the DONOR bundle; repoint it at
    # the target's own shader (the template material is a real target Material) so it
    # never dangles. SIFAS bodies share one body shader.
    tmpl_tt = _safe_tt(mat_tmpl)
    if tmpl_tt and tmpl_tt.get("m_Shader") and "m_Shader" in mtt:
        mtt["m_Shader"] = copy.deepcopy(tmpl_tt["m_Shader"])
    sp = mtt.get("m_SavedProperties", {})
    for entry in sp.get("m_TexEnvs", []):
        env = entry[1] if isinstance(entry, (list, tuple)) else entry.get("second")
        tex = env.get("m_Texture") if isinstance(env, dict) else None
        if tex and tex.get("m_PathID"):
            new_pid = inject_tex(tex["m_PathID"])
            if new_pid:
                tex["m_PathID"] = new_pid
                tex["m_FileID"] = 0
            else:
                # donor texture could not be injected — never leak a donor path id
                tex["m_PathID"] = 0
                tex["m_FileID"] = 0
    new_mat_pid = _rand_pids(1, used)[0]
    used.add(new_mat_pid)
    _make_object(t_sf, mat_tmpl, new_mat_pid, mtt)
    log(f"[ok] copied part material + textures (new material pid {new_mat_pid})")
    return new_mat_pid


# ==========================================================================
# 6. world-space normalize + NodeScaling rebase (post-passes, ported from
#    costume_transplant.py so the grafted part renders where it was modelled)
# ==========================================================================
def _qmat(q):
    return _quat_mat(q)


def _trsmat(t, q, s):
    return _trs(t, q, s)


def _bp_mat(b):
    return mat_from(b)


def _mat_bp(M, dst):
    mat_to(M, dst)


def worldspace_normalize(path, verbose=True, body_only=True, *, renderer=None):
    """Bake the body renderer's mesh-root transform into its vertices and fold the
    inverse into the bind poses (mesh root -> identity). Body-only by default so
    only the (now grafted) body mesh is touched."""
    def log(*a):
        if verbose:
            print(*a)
    env = _require_unitypy().load(path)
    uid = {o.path_id: o for o in env.objects}
    body_pid = None
    if body_only:
        body = uid.get(int(renderer)) if renderer is not None else _body_smr(list(env.objects))
        if body is None or body.type.name != "SkinnedMeshRenderer":
            raise ValueError("Choose the grafted Body renderer before normalizing its mesh.")
        body_pid = body.path_id
    tf = {}
    for o in env.objects:
        if o.type.name == "Transform":
            t = _safe_tt(o)
            lp, lr, ls = t["m_LocalPosition"], t["m_LocalRotation"], t["m_LocalScale"]
            tf[o.path_id] = (([lp['x'], lp['y'], lp['z']], [lr['x'], lr['y'], lr['z'], lr['w']],
                                 [ls['x'], ls['y'], ls['z']]), t.get('m_Father', {}).get('m_PathID'),
                            [c['m_PathID'] for c in t.get('m_Children', [])])
    world = {}

    def cw(pid, P):
        (lp, lr, ls), _, ch = tf[pid]
        M = P @ _trsmat(lp, lr, ls)
        world[pid] = M
        for c in ch:
            if c in tf:
                cw(c, M)
    for pid, (_, fa, _) in tf.items():
        if fa not in tf:
            cw(pid, np.eye(4))

    n_fixed = 0
    for o in env.objects:
        if o.type.name != "SkinnedMeshRenderer":
            continue
        if body_only and o.path_id != body_pid:
            continue
        smr = _safe_tt(o)
        if not smr.get("m_Bones"):
            continue
        mobj = uid.get(smr["m_Mesh"]["m_PathID"])
        if not mobj:
            continue
        tree = mobj.read_typetree()

        bones = [b["m_PathID"] for b in smr["m_Bones"]]
        BP = tree.get("m_BindPose")
        if not BP or len(BP) != len(bones):
            continue
        cand = [world[pid] @ _bp_mat(pose) for pid, pose in zip(bones, BP) if pid in world][:4]
        if not cand:
            continue
        mr = cand[0]
        if max(np.abs(c - mr).max() for c in cand) > 1e-3 or np.abs(mr - np.eye(4)).max() < 1e-5:
            continue
        R, inv = mr[:3, :3], np.linalg.inv(mr)
        vc, chans, stride, start, _ = stream_layout(tree)
        buf = bytearray(tree["m_VertexData"]["m_DataSize"]); u8 = np.frombuffer(buf, np.uint8)
        pos = read_attr(u8, ATTR_POS, chans, stride, start, vc)
        if pos is None:
            continue
        write_attr(u8, (np.c_[pos, np.ones(len(pos))] @ mr.T)[:, :3], ATTR_POS, chans, stride, start, vc)
        if np.abs(R - np.eye(3)).max() > 1e-6:
            for attr in (ATTR_NORMAL, ATTR_TANGENT):
                a = read_attr(u8, attr, chans, stride, start, vc)
                if a is not None:
                    a2 = a.copy(); a2[:, :3] = a[:, :3] @ R.T
                    write_attr(u8, a2, attr, chans, stride, start, vc)
        tree["m_VertexData"]["m_DataSize"] = bytes(buf)
        for i in range(len(BP)):
            _mat_bp(_bp_mat(BP[i]) @ inv, BP[i])
        ab = tree.get("m_LocalAABB")
        if ab:
            c = ab["m_Center"]; nc = (mr @ np.array([c['x'], c['y'], c['z'], 1.0]))[:3]
            c['x'], c['y'], c['z'] = float(nc[0]), float(nc[1]), float(nc[2])
        mobj.save_typetree(tree)
        n_fixed += 1
        log(f"[ok] world-spaced mesh {tree.get('m_Name')!r} (mesh root {np.round(mr[:3,3],3)})")
    if n_fixed:
        bf = list(env.files.values())[0]; bf.mark_changed()
        with open(path, "wb") as f:
            f.write(bf.save(packer="original"))


def _is_node_scaling(mb):
    return "targetName" in mb and "scaleValues" in mb and "positionValues" in mb


def rebase_node_scaling(path, eps=1e-4, verbose=True, *, added_head_bones=()):
    """Re-anchor every LiveCoreMemberNodeScaling position/scale entry whose originValue
    drifted from its bone, preserving the body-shape correction. Adapted from
    costume_transplant.py, including its guard that leaves a bone already at its
    scaledValue (body-shape baked into the rest pose, e.g. the Rina board) untouched so
    the shape is not double-applied. rotationValues are not re-anchored (warned below)."""
    def log(*a):
        if verbose:
            print(*a)
    env = _require_unitypy().load(path)
    uid = {o.path_id: o for o in env.objects}

    def bone(pid):
        x = uid.get(pid)
        if not x:
            return None
        t = _safe_tt(x)
        g = uid.get(t.get("m_GameObject", {}).get("m_PathID"))
        return (g.read().m_Name if g else None, t)
    name2local = {}
    for o in env.objects:
        if o.type.name == "Transform" and o.path_id not in added_head_bones:
            t = _safe_tt(o)
            g = uid.get(t.get("m_GameObject", {}).get("m_PathID"))
            n = g.read().m_Name if g else None
            if n:
                name2local[n] = t
    changed, rot_skipped = 0, 0
    for o in env.objects:
        if o.type.name != "MonoBehaviour":
            continue
        mb = _safe_tt(o)
        if not mb or not _is_node_scaling(mb):
            continue
        if mb.get("rotationValues"):
            rot_skipped += 1
        dirty = False
        for arr_key, comp_keys in (("positionValues", ("x", "y", "z")),
                                   ("scaleValues", ("x", "y", "z"))):
            for entry in mb.get(arr_key, []):
                nm = entry.get("targetName") or mb.get("targetName")
                tt = name2local.get(nm)
                if not tt:
                    continue
                loc = tt["m_LocalPosition"] if arr_key == "positionValues" else tt["m_LocalScale"]
                origin = entry.get("originValue", {})
                scaled = entry.get("scaledValue", {})
                if not origin or not scaled:
                    continue
                drift = max(abs(loc[c] - origin.get(c, loc[c])) for c in comp_keys)
                if drift <= eps:
                    continue
                # bone already AT scaledValue: this model ships with the body shape
                # baked into the rest pose (e.g. the Rina-chan board), the opposite of
                # the `bone.local == originValue` invariant. Re-anchoring here would
                # double-apply the body shape, so leave the entry untouched.
                if max(abs(loc[c] - scaled.get(c, loc[c])) for c in comp_keys) <= eps:
                    continue
                if arr_key == "positionValues":
                    for c in comp_keys:
                        delta = scaled.get(c, 0.0) - origin.get(c, 0.0)
                        origin[c] = float(loc[c])
                        scaled[c] = float(loc[c] + delta)
                else:
                    for c in comp_keys:
                        o_v = origin.get(c, 1.0) or 1.0
                        ratio = scaled.get(c, o_v) / o_v
                        origin[c] = float(loc[c])
                        scaled[c] = float(loc[c] * ratio)
                dirty = True
        if dirty:
            o.save_typetree(mb)
            changed += 1
    if changed:
        bf = list(env.files.values())[0]; bf.mark_changed()
        with open(path, "wb") as f:
            f.write(bf.save(packer="original"))
        log(f"[ok] re-anchored NodeScaling on {changed} component(s)")
    if rot_skipped:
        log(f"[warn] {rot_skipped} NodeScaling component(s) carry rotationValues, which are "
            f"not re-anchored; if a grafted part looks twisted, check its node rotation manually")


# ==========================================================================
# 6b. swing-physics length rescale for body-scaled targets (e.g. the Rina board)
# --------------------------------------------------------------------------
# A SwingBone's radius / knee-space offsets are absolute distances in the rig's
# units. The donor tuned them at the donor's body scale (normally 1.0). A masked /
# board-face target (Rina board) shrinks its whole body via the `Move` node (~0.927):
# a grafted donor part's bones inherit that scale through the hierarchy, but their
# tuning *fields* do not — so a wing / tail / cape collides and swings as if it were
# still on a full-size body and splays out.
#
# The fix is part-agnostic: multiply each transplanted part bone's length fields by
# S_bone = target_world_scale / donor_world_scale, from the accumulated hierarchy
# scale. Body-anchored pieces (under Move) get ~0.927; head-anchored pieces (Head
# 1.077 cancels Move) net ~1.0 and are left alone automatically. Forces / angles /
# dot-limits are scale-invariant and kept. Only the SwingBone MonoBehaviours change —
# no mesh / bind pose is touched, so a board target still loads. No-op on a standard
# target (donor and target body scales both = 1.0). Ported from costume_transplant.py.
_SWING_LENGTH_FIELDS = ("radius", "kneeSpaceOffsetFront", "kneeSpaceOffsetOther")


def scale_costume_swing_lengths(out_path, donor_path, part_bone_names, verbose=True, *, donor_environment=None,
                                scope_head_bones=False):
    """Rescale donor-authored SwingBone length tuning on every transplanted part bone by
    the target/donor body-scale ratio, so the part keeps its proportions when the target
    scales the body. Re-opens the written bundle (so it sees the injected part bones) and
    the donor. Returns the number of bones rescaled (0 = scales matched / no part bones)."""
    def log(*a):
        if verbose:
            print(*a)
    env = _require_unitypy().load(out_path)
    objs, id2 = _index(env)
    scripts = _scriptname_map(objs)
    donor = donor_environment if donor_environment is not None else _require_unitypy().load(donor_path)
    do, did = _index(donor)

    from graft_game_rules import head_bone_paths, head_game_object_paths
    target_paths = head_bone_paths(id2) if scope_head_bones else None
    donor_paths = head_bone_paths(did) if scope_head_bones else None
    target_keys = head_game_object_paths(id2, target_paths)
    t_scale = _accumulated_scale_byname(id2, target_paths)
    d_scale = _accumulated_scale_byname(did, donor_paths)
    names = set(part_bone_names)

    n_scaled, ratios = 0, {}
    for o in objs:
        if o.type.name != "MonoBehaviour" or \
                scripts.get(_safe_tt(o).get("m_Script", {}).get("m_PathID")) != "SwingBone":
            continue
        tt = _safe_tt(o)
        go = tt.get("m_GameObject", {}).get("m_PathID")
        name = target_keys.get(go, _go_name(id2, go))
        if name not in names:
            continue
        ts, ds = t_scale.get(name), d_scale.get(name)
        if not ts or not ds:
            continue
        s = ts / ds
        if abs(s - 1.0) < 1e-3:               # scales agree -> nothing to do
            continue
        for k in _SWING_LENGTH_FIELDS:
            if isinstance(tt.get(k), (int, float)):
                tt[k] = tt[k] * s
        o.save_typetree(tt)
        n_scaled += 1
        ratios[name] = s
    if n_scaled:
        bf = list(env.files.values())[0]
        bf.mark_changed()
        with open(out_path, "wb") as f:
            f.write(bf.save(packer="original"))
        avg = sum(ratios.values()) / len(ratios)
        log(f"[scale] body-scaled target: rescaled swing-physics lengths on {n_scaled} "
            f"part bone(s) by ~{avg:.3f} (target/donor body-scale ratio) so the donor's "
            f"wing/tail/cape keeps its proportions; mesh untouched (load-safe)")
    else:
        log("[scale] target and donor body scales match — swing-physics lengths unchanged")
    return n_scaled


# ==========================================================================
# 7. mesh-root delta (donor part space -> target mesh space)
# ==========================================================================
def _mesh_root_world(env, smr_tt):
    """World matrix of a skinned mesh's root (bone[i].world @ bindpose[i], which is
    constant across bones at rest). Identity if it can't be determined."""
    objs, id2 = _index(env)
    # world transforms by transform pid
    tf = {}
    for o in objs:
        if o.type.name == "Transform":
            t = _safe_tt(o)
            lp, lr, ls = t["m_LocalPosition"], t["m_LocalRotation"], t["m_LocalScale"]
            tf[o.path_id] = (([lp['x'], lp['y'], lp['z']], [lr['x'], lr['y'], lr['z'], lr['w']],
                              [ls['x'], ls['y'], ls['z']]),
                             t.get('m_Father', {}).get('m_PathID'),
                             [c['m_PathID'] for c in t.get('m_Children', [])])
    world = {}

    def cw(pid, P):
        (lp, lr, ls), fa, ch = tf[pid]
        M = P @ _trs(lp, lr, ls)
        world[pid] = M
        for c in ch:
            if c in tf:
                cw(c, M)
    for pid, (_, fa, ch) in tf.items():
        if fa not in tf:
            cw(pid, np.eye(4))
    mesh = id2.get(smr_tt["m_Mesh"]["m_PathID"])
    mesh_tt = _safe_tt(mesh)
    BP = mesh_tt.get("m_BindPose") or []
    bones = smr_tt.get("m_Bones", [])
    for i, b in enumerate(bones[:8]):
        if i >= len(BP):
            break
        wpid = b["m_PathID"]
        if wpid in world:
            return world[wpid] @ mat_from(BP[i])
    return np.eye(4)


# ==========================================================================
# 8. inspect
# ==========================================================================
def inspect(bundle_path, verbose=True):
    """List a bundle's skinned renderers, sub-meshes and candidate parts."""
    def log(*a):
        if verbose:
            print(*a)
    env = _require_unitypy().load(bundle_path)
    objs, id2 = _index(env)
    log(f"=== {os.path.basename(bundle_path)} ===")
    smrs = [o for o in objs if o.type.name == "SkinnedMeshRenderer"]
    log(f"skinned renderers: {len(smrs)}")
    for o in smrs:
        tt = _safe_tt(o)
        mesh = id2.get(tt["m_Mesh"]["m_PathID"])
        mtt = _safe_tt(mesh) if mesh else None
        nm = mtt.get("m_Name", "?") if mtt else "?"
        nb = len(tt.get("m_Bones", []))
        vc = mtt["m_VertexData"]["m_VertexCount"] if mtt else 0
        subs = mtt.get("m_SubMeshes", []) if mtt else []
        mats = tt.get("m_Materials", [])
        log(f"  - mesh {nm!r}: {vc} verts, {nb} bones, {len(subs)} sub-mesh(es), "
            f"{len(mats)} material(s)")
    parts, _meta = detect_parts(objs, id2, target_bone_names=None)
    log(f"\ncandidate parts (costume-specific bone groups): {len(parts)}")
    if not parts:
        log("  (none detected — every body bone is in the base rig; supply a "
            "target with --target so its exact rig is used as the baseline)")
    for p in parts:
        hint = next((h for h in _PART_HINTS if h in p["root"].lower()), None)
        tag = f"  [{hint}?]" if hint else ""
        log(f"  • {p['root']!r}: {p['verts']} verts, {p['tris']} tris, "
            f"{len(p['bones'])} bone(s){tag}")
        log(f"      bones: {', '.join(p['bones'][:12])}"
            + (" …" if len(p['bones']) > 12 else ""))
    return parts


def part_hierarchy(bundle_path, renderer=None, *, environment=None):
    """Every skin bone, in its actual Transform hierarchy, for part selection.

    A root is a convenient selection, not a substitute for its children.  The
    returned descendant names use the same m_Bones parent walk as the graft,
    so the UI and the serialized selection cannot disagree about a subtree.
    """
    env = environment if environment is not None else _require_unitypy().load(bundle_path)
    objects, index = _index(env)
    smr = _body_smr(objects) if renderer in (None, "") else index.get(int(renderer))
    if smr is None or smr.type.name != "SkinnedMeshRenderer":
        raise ValueError("Choose a valid skinned donor mesh.")
    tree = smr.read_typetree()
    mesh = index.get(tree.get("m_Mesh", {}).get("m_PathID"))
    if mesh is None or mesh.type.name != "Mesh":
        raise ValueError("The selected donor renderer has no local mesh.")
    mesh_tree = mesh.read_typetree()
    names, parents = _smr_bone_names(index, tree), _bone_parent_array(index, tree)
    if len(names) > 512 or any(not isinstance(name, str) or not name or len(name) > 256 for name in names):
        raise ValueError("The selected donor has unsupported bone names.")
    if len(set(names)) != len(names):
        raise ValueError("The selected donor has ambiguous duplicate bone names.")
    children = {}
    for i, parent in enumerate(parents):
        children.setdefault(parent, []).append(i)
        seen, cursor = set(), i
        while cursor != -1:
            if cursor in seen or not 0 <= cursor < len(parents):
                raise ValueError("The selected donor has an invalid bone hierarchy.")
            seen.add(cursor); cursor = parents[cursor]
    vc, channels, strides, starts, _ = stream_layout(mesh_tree)
    raw = np.frombuffer(bytes(mesh_tree["m_VertexData"]["m_DataSize"]), np.uint8)
    weights, bone_indices = get_skin(raw, mesh_tree, channels, strides, starts, vc)
    groups = submesh_triangles(mesh_tree)
    triangles = np.concatenate(groups) if groups else np.empty((0, 3), np.int64)
    if vc > 100000 or len(triangles) > 200000:
        raise ValueError("The donor mesh exceeds the transplant preview limits.")
    output, stack = [], [(i, 0) for i in reversed(children.get(-1, []))]
    while stack:
        i, depth = stack.pop()
        descendants = sorted(_descendants(parents, i))
        mask = part_vertex_mask(weights, bone_indices, bone_membership(len(names), descendants)) if weights is not None else np.zeros(vc, bool)
        own_mask = part_vertex_mask(weights, bone_indices, bone_membership(len(names), [i])) if weights is not None else np.zeros(vc, bool)
        count = int(mask[triangles].all(axis=1).sum()) if len(triangles) else 0
        output.append({"value": names[i], "name": names[i], "index": i,
                       "parent": names[parents[i]] if parents[i] >= 0 else None,
                       "depth": depth, "bones": [names[j] for j in descendants],
                       "ownVertices": int(own_mask.sum()), "vertices": int(mask.sum()),
                       "triangles": count, "available": count > 0,
                       "label": "%s%s  (%d v, %d t, %d bones)" %
                                ("  " * depth, names[i], int(mask.sum()), count, len(descendants))})
        stack.extend((child, depth + 1) for child in reversed(children.get(i, [])))
    return output


def _rigid_reference(owner, pointer, kind):
    if not isinstance(pointer, dict) or pointer.get("m_FileID", 0):
        return None
    obj = owner.assets_file.objects.get(pointer.get("m_PathID"))
    return obj if obj is not None and obj.type.name == kind else None


def _rigid_component(game_object, kind):
    tree = game_object.read_typetree()
    matches = [_rigid_reference(game_object, row.get("component"), kind)
               for row in tree.get("m_Component", [])]
    matches = [obj for obj in matches if obj is not None]
    if len(matches) != 1:
        raise ValueError(f"The rigid donor or receiver has no unique local {kind} component.")
    return matches[0]


def _rigid_transform_chain(transform):
    chain, visited = [], set()
    while transform is not None:
        if transform.path_id in visited or len(chain) >= 512:
            raise ValueError("The rigid attachment has an invalid Transform hierarchy.")
        visited.add(transform.path_id)
        tree = transform.read_typetree()
        game_object = _rigid_reference(transform, tree.get("m_GameObject"), "GameObject")
        if game_object is None:
            raise ValueError("The rigid attachment has a Transform without a local GameObject.")
        name = game_object.read_typetree().get("m_Name")
        t, q, s = (tree.get(key, {}) for key in ("m_LocalPosition", "m_LocalRotation", "m_LocalScale"))
        try:
            translation = np.asarray([t[k] for k in "xyz"], float)
            rotation = np.asarray([q[k] for k in "xyzw"], float)
            scale = np.asarray([s[k] for k in "xyz"], float)
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError("The rigid attachment has an invalid local Transform.") from error
        length = np.linalg.norm(rotation)
        if (not np.isfinite(np.r_[translation, rotation, scale, length]).all()
                or length < 1e-8 or np.any(np.abs(scale) < 1e-8)):
            raise ValueError("The rigid attachment has an invalid local Transform.")
        chain.append((transform, name, _trs(translation, rotation / length, scale)))
        parent = tree.get("m_Father", {})
        if not parent.get("m_PathID") and not parent.get("m_FileID"):
            break
        transform = _rigid_reference(transform, parent, "Transform")
        if transform is None:
            raise ValueError("The rigid attachment has a nonlocal or missing parent Transform.")
    return chain


def _rigid_chain_matrix(chain):
    matrix = np.eye(4)
    for _, _, local in chain:
        matrix = local @ matrix
    return matrix


def _rigid_head_rigs(renderer):
    from graft_game_compat import _script_identity
    objects = renderer.assets_file.objects
    for obj in objects.values():
        if obj.type.name != "MonoBehaviour":
            continue
        tree = _safe_tt(obj) or {}
        if "head" not in tree or "headAll" not in tree:
            continue
        if _script_identity(objects, obj, tree) != ("LLAS.Components.Members", "BodyPartManager", "Assembly-CSharp"):
            continue
        head = _rigid_reference(obj, tree["head"], "GameObject")
        group = _rigid_reference(obj, tree["headAll"], "GameObject")
        if head is None or group is None:
            raise ValueError("The costume's head rig has a nonlocal or missing attachment.")
        yield _rigid_component(head, "Transform"), _rigid_component(group, "Transform")


def rigid_donor_geometry(environment, renderer):
    """Exact rigid MeshFilter geometry and its authored rig attachment.

    Triangles are returned in renderer material order. Their row IDs are the
    same in the donor picker and the transplant. No Unity objects are written.
    """
    from graft_game_compat import _script_identity
    try:
        renderer_id = int(getattr(renderer, "path_id", renderer))
    except (TypeError, ValueError) as error:
        raise ValueError("Choose a valid rigid donor renderer ID.") from error
    matches = [obj for obj in environment.objects if obj.path_id == renderer_id]
    if len(matches) != 1 or matches[0].type.name != "MeshRenderer":
        raise ValueError("Choose an unambiguous rigid donor renderer in the costume file.")
    renderer = matches[0]
    tree = renderer.read_typetree()
    game_object = _rigid_reference(renderer, tree.get("m_GameObject"), "GameObject")
    if game_object is None:
        raise ValueError("The rigid donor renderer has no local GameObject.")
    if _rigid_component(game_object, "MeshRenderer") is not renderer:
        raise ValueError("The rigid donor renderer and its GameObject disagree.")
    chain = _rigid_transform_chain(_rigid_component(game_object, "Transform"))
    if any(name in ("mesh_face", "mesh_facedots") for _, name, _ in chain):
        raise ValueError("The game's facial expression geometry cannot be a rigid graft.")

    transforms = {obj.path_id for obj, _, _ in chain}
    ancestors = {obj.read_typetree()["m_GameObject"]["m_PathID"] for obj, _, _ in chain}
    objects = renderer.assets_file.objects
    for obj in objects.values():
        if obj.type.name != "MonoBehaviour":
            continue
        behaviour = _safe_tt(obj) or {}
        owner = _rigid_reference(obj, behaviour.get("m_GameObject"), "GameObject")
        if (owner is not None and owner.path_id in ancestors
                and _script_identity(objects, obj, behaviour) == ("LLAS.Components.Members", "MemberFace", "Assembly-CSharp")):
            raise ValueError("The game's facial expression geometry cannot be a rigid graft.")

    head_ids = {head.path_id for head, group in _rigid_head_rigs(renderer)
                if head.path_id in transforms or group.path_id in transforms}
    if len(head_ids) > 1 or not head_ids.issubset(transforms):
        raise ValueError("The rigid donor's head attachment is ambiguous.")
    skin_bones = set()
    for obj in renderer.assets_file.objects.values():
        if obj.type.name == "SkinnedMeshRenderer":
            skin_bones.update(ref["m_PathID"] for ref in obj.read_typetree().get("m_Bones", [])
                              if not ref.get("m_FileID", 0))
    eligible = [i for i, (obj, name, _) in enumerate(chain) if name and obj.path_id in (head_ids or skin_bones)]
    if not eligible:
        raise ValueError("The rigid donor is outside the costume's skinned bone hierarchy.")
    # Intermediate ancestors under a proven rig may be unweighted in the
    # donor. Match them when the receiving renderer actually skins to them.
    anchors = (eligible if head_ids else
               [i for i, (_, name, _) in enumerate(chain) if name and (i in eligible or 0 < i < eligible[-1])])

    mesh_filter = _rigid_component(game_object, "MeshFilter")
    filter_tree = mesh_filter.read_typetree()
    if _rigid_reference(mesh_filter, filter_tree.get("m_GameObject"), "GameObject") is not game_object:
        raise ValueError("The rigid donor MeshFilter and its GameObject disagree.")
    mesh = _rigid_reference(mesh_filter, filter_tree.get("m_Mesh"), "Mesh")
    if mesh is None:
        raise ValueError("The rigid donor MeshFilter has no local mesh.")
    mesh_tree = mesh.read_typetree()
    if mesh_tree.get("m_BindPose") or mesh_tree.get("m_Skin"):
        raise ValueError("The rigid donor mesh contains unsupported skin data.")
    try:
        count, channels, strides, starts, _ = stream_layout(mesh_tree)
        if not 0 < count <= 100000:
            raise ValueError("The rigid donor exceeds the transplant vertex limit or has no vertices.")
        data = np.frombuffer(bytes(mesh_tree["m_VertexData"]["m_DataSize"]), np.uint8)
        positions = read_attr(data, ATTR_POS, channels, strides, starts, count)
        uv = read_attr(data, ATTR_UV0, channels, strides, starts, count)
        groups = submesh_triangles(mesh_tree)
    except (KeyError, TypeError, NotImplementedError) as error:
        raise ValueError("The rigid donor uses an unsupported vertex or index format.") from error
    if (positions is None or positions.shape != (count, 3) or not np.isfinite(positions).all()
            or uv is None or uv.shape[1] < 2 or not np.isfinite(uv[:, :2]).all()):
        raise ValueError("The rigid donor has invalid positions or UV coordinates.")
    triangle_count = sum(map(len, groups))
    if not 0 < triangle_count <= 200000:
        raise ValueError("The rigid donor exceeds the transplant triangle limit or has no triangles.")
    triangles = np.concatenate(groups)
    if np.any((triangles < 0) | (triangles >= count)):
        raise ValueError("The rigid donor has triangle indices outside its mesh.")
    materials = tree.get("m_Materials", [])
    if len(materials) != len(groups) or any(_rigid_reference(renderer, ref, "Material") is None for ref in materials):
        raise ValueError("The rigid donor needs one local material for each submesh.")
    return {"renderer": renderer, "mesh": mesh, "mesh_tree": mesh_tree, "name": chain[0][1],
            "positions": positions, "triangles": triangles, "groups": groups, "materials": materials,
            "anchor": chain[eligible[0]][1], "chain": chain, "anchors": anchors, "head": bool(head_ids)}


def _rigid_target_attachment(rigid, target, renderer_tree, mesh_tree):
    bones = renderer_tree.get("m_Bones", [])
    bind_poses = mesh_tree.get("m_BindPose", [])
    if not bones or len(bones) != len(bind_poses):
        raise ValueError("The receiving mesh has no valid skin bone and bind-pose list.")
    _, channels, _, _, _ = stream_layout(mesh_tree)
    if not mesh_tree.get("m_Skin") and (len(channels) <= ATTR_BLENDINDICES
            or not channels[ATTR_BLENDWEIGHT].get("dimension") or not channels[ATTR_BLENDINDICES].get("dimension")):
        raise ValueError("The receiving mesh has no writable skin weights.")
    target_bones = [_rigid_reference(target, pointer, "Transform") for pointer in bones]
    target_ids = [obj.path_id if obj is not None else None for obj in target_bones]
    chain = rigid["chain"]
    if rigid["head"]:
        source_index = rigid["anchors"][0]
        target_object = _rigid_reference(target, renderer_tree.get("m_GameObject"), "GameObject")
        if target_object is None:
            raise ValueError("The receiving renderer has no local GameObject.")
        target_chain = _rigid_transform_chain(_rigid_component(target_object, "Transform"))
        targets = {obj.path_id for obj, _, _ in target_chain}
        heads = [head for head, group in _rigid_head_rigs(target)
                 if head.path_id in target_ids or group.path_id in targets]
        if len(heads) != 1 or target_ids.count(heads[0].path_id) > 1:
            raise ValueError("The receiving mesh has no unique Head attachment.")
        head = heads[0]
        if head.path_id in target_ids:
            target_index = target_ids.index(head.path_id)
            bind_pose = mat_from(bind_poses[target_index])
            added_head = None
        else:
            # Hair often omits Head from its skin palette. Reuse the existing
            # verified target Transform and derive its pose from this mesh.
            sample_index = next((i for i, obj in enumerate(target_bones) if obj is not None), None)
            if sample_index is None:
                raise ValueError("The receiving head mesh has no local skin bones.")
            reference = _rigid_chain_matrix(_rigid_transform_chain(target_bones[sample_index]))
            head_chain = _rigid_transform_chain(head)
            bind_pose = np.linalg.solve(_rigid_chain_matrix(head_chain), reference @ mat_from(bind_poses[sample_index]))
            target_index = len(bones)
            bind_hash = _bone_name_hash("/".join(name for _, name, _ in reversed(head_chain)))
            added_head = (head.path_id, bind_pose, bind_hash)
    else:
        names = []
        for bone in target_bones:
            game = _rigid_reference(bone, bone.read_typetree().get("m_GameObject"), "GameObject") if bone else None
            names.append(game.read_typetree().get("m_Name") if game else None)
        for source_index in rigid["anchors"]:
            name = chain[source_index][1]
            matches = [i for i, candidate in enumerate(names) if candidate == name]
            if len(matches) > 1:
                raise ValueError(f"The receiving mesh has ambiguous bones named {name!r}.")
            if matches:
                target_index = matches[0]
                break
        else:
            raise ValueError("The rigid donor has no shared attachment bone in the receiving mesh.")
        bind_pose = mat_from(bind_poses[target_index])
        added_head = None
    relative = _rigid_chain_matrix(chain[:source_index])
    if (not np.isfinite(bind_pose).all() or not np.allclose(bind_pose[3], [0, 0, 0, 1])
            or not np.isfinite(relative).all()):
        raise ValueError("The rigid donor or receiver has an invalid attachment matrix.")
    try:
        delta = np.linalg.solve(bind_pose, relative)
    except np.linalg.LinAlgError as error:
        raise ValueError("The receiving attachment has a singular bind pose.") from error
    if not np.isfinite(delta).all() or not np.isfinite(np.linalg.det(delta[:3, :3])):
        raise ValueError("The rigid attachment would produce invalid mesh positions.")
    return target_index, chain[source_index][1], delta, added_head


# ==========================================================================
# 9. transplant a part
# ==========================================================================
def transplant_part(donor_path, target_path, out_path, part_root=None,
                    part_bones=None, auto=False, weight_threshold=0.5,
                    tri_mode="all", preserve_physics=True, restore_collision=True,
                    new_submesh="atlas", patch_texture=False, worldspace=True,
                    fix_nodescaling=True, mask_handling="auto", scale_swing_physics=True,
                    dry_run=False, verbose=True, triangle_indices=None,
                    donor_renderer=None, target_renderer=None, physics_provenance=None,
                    log_callback=None, reuse_empty_uv=True, relocate_empty_uv=False,
                    upscale_textures_for_uv_reuse=True, uv_placement=None,
                    face_companions=None):
    """Move one costume part (the bones under `part_root`, or an explicit
    `part_bones` list, or the biggest auto-detected group) from donor to target.

    `face_companions` lists the wearer's separate facial bundles, or is a
    callable returning that list. They are only read, and only for a head-mesh
    target, which needs their eye/mouth UVs to keep those texels."""
    from graft_uv_reuse import UV_PLACEMENTS

    def log(*a):
        if log_callback is not None:
            log_callback(" ".join(map(str, a)))
        elif verbose:
            print(*a)
    if any(type(value) is not bool for value in
           (reuse_empty_uv, relocate_empty_uv, upscale_textures_for_uv_reuse)):
        raise ValueError("Empty UV options must be true or false.")
    if uv_placement is not None and (not isinstance(uv_placement, str) or
                                     uv_placement not in UV_PLACEMENTS):
        raise ValueError("Choose a supported UV placement strategy.")
    UP = _require_unitypy()
    donor = UP.load(donor_path)
    target = UP.load(target_path)
    do, did = _index(donor)
    to, tid = _index(target)

    d_smr = did.get(int(donor_renderer)) if donor_renderer is not None else _body_smr(do)
    t_smr = tid.get(int(target_renderer)) if target_renderer is not None else _body_smr(to)
    if d_smr is not None and d_smr.type.name not in ("SkinnedMeshRenderer", "MeshRenderer"):
        raise ValueError("Choose a skinned or rigid donor mesh.")
    if t_smr is not None and t_smr.type.name != "SkinnedMeshRenderer":
        raise ValueError("Choose a skinned receiving mesh.")
    if d_smr is None or t_smr is None:
        raise RuntimeError("donor or target has no skinned body renderer")
    rigid = rigid_donor_geometry(donor, d_smr) if d_smr.type.name == "MeshRenderer" else None
    if rigid is not None and (new_submesh != "atlas" or part_root or part_bones):
        raise ValueError("For a rigid graft, select the renderer or its triangles in game-compatible mode.")
    if rigid is not None and sum(obj.path_id == t_smr.path_id for obj in to) != 1:
        raise ValueError("Choose an unambiguous skinned receiving mesh.")
    if new_submesh == "atlas":
        from graft_game_compat import FACE_TARGET_REFUSED, face_combined_renderer
        if face_combined_renderer(tid, t_smr):
            raise ValueError(FACE_TARGET_REFUSED)

    # ---- masked / board-face target (e.g. Rina-chan board): world-spacing its body
    #      desyncs it from the untouched face/expression meshes and hangs the in-game
    #      load, so the world-space bake below is skipped for such a target.
    #      mask_handling: "auto" detect, "on" force, "off" disable. ----
    board = detect_board_face_model(to, tid, renderer=t_smr) if mask_handling != "off" else None
    if mask_handling == "on" and board is None:
        board = {"kind": "board-face(forced)", "face_parts": 0,
                 "anchor_bones": {"Head"}, "markers": ["forced"]}
    if board:
        log(f"[mask] masked / board-face target detected: {board['face_parts']} face "
            f"part(s); markers: {', '.join(board['markers'])}. Skipping the world-space "
            f"bake so the board's own offset space is preserved (baking it hangs the load).")

    d_smr_tt = _safe_tt(d_smr)
    t_smr_tt = _safe_tt(t_smr)
    d_mesh = rigid["mesh"] if rigid is not None else did.get(d_smr_tt["m_Mesh"]["m_PathID"])
    t_mesh = tid.get(t_smr_tt["m_Mesh"]["m_PathID"])
    d_mesh_tt = rigid["mesh_tree"] if rigid is not None else _safe_tt(d_mesh)
    t_mesh_tt = _safe_tt(t_mesh)
    if rigid is not None and (t_mesh_tt is None or _rigid_reference(t_smr, t_smr_tt.get("m_Mesh"), "Mesh") is not t_mesh):
        raise ValueError("The receiving renderer has no local mesh.")

    # ---- decide which donor bones make up the part ----
    rigid_head = None
    reflected = False
    donor_paths, target_paths = {}, {}
    if rigid is not None:
        attachment, anchor, delta, rigid_head = _rigid_target_attachment(rigid, t_smr, t_smr_tt, t_mesh_tt)
        reflected = np.linalg.det(delta[:3, :3]) < 0
    else:
        from graft_game_rules import head_bone_paths
        donor_paths, target_paths = head_bone_paths(did), head_bone_paths(tid)
        if not donor_paths or not target_paths:
            donor_paths, target_paths = {}, {}
        d_names = _smr_bone_names(did, d_smr_tt)
        t_names = _smr_bone_names(tid, t_smr_tt)
        d_keys = [donor_paths.get(bone["m_PathID"], name) for bone, name in zip(d_smr_tt.get("m_Bones", []), d_names)]
        t_keys = [target_paths.get(bone["m_PathID"], name) for bone, name in zip(t_smr_tt.get("m_Bones", []), t_names)]
        d_parent = _bone_parent_array(did, d_smr_tt)
        parts, _meta = detect_parts(do, did, target_bone_names=t_names, renderer=d_smr)
    chosen = None
    if rigid is not None:
        chosen = {"root": rigid["name"], "bone_ids": [], "bones": [anchor]}
    elif triangle_indices is not None:
        chosen = {"root": "selected geometry", "bone_ids": list(range(len(d_names))), "bones": d_names}
    elif part_bones:
        want = set(part_bones)
        ids = [i for i, n in enumerate(d_names) if n in want]
        if not ids:
            raise RuntimeError(f"none of --part-bones found in donor: {sorted(want)}")
        chosen = {"root": d_names[ids[0]], "bone_ids": sorted(set(ids)),
                  "bones": [d_names[i] for i in sorted(set(ids))]}
    elif part_root:
        if part_root not in d_names:
            raise RuntimeError(f"--part-root {part_root!r} not in donor bone list")
        ridx = d_names.index(part_root)
        sub = sorted(_descendants(d_parent, ridx))
        chosen = {"root": part_root, "bone_ids": sub,
                  "bones": [d_names[i] for i in sub]}
    elif auto:
        if not parts:
            raise RuntimeError("auto-detect found no costume-specific part in the donor")
        chosen = parts[0]
        log(f"[auto] selected part {chosen['root']!r} "
            f"({chosen['verts']} verts, {len(chosen['bones'])} bones)")
    else:
        raise RuntimeError("specify the part: --part-root NAME, --part-bones a,b,c, or --auto")

    part_bone_ids = chosen["bone_ids"]
    log(f"[info] part {chosen['root']!r}: bones {', '.join(chosen['bones'])}")

    # ---- select vertices + triangles in the donor body mesh ----
    if rigid is not None:
        source_groups = rigid["groups"]
        if reflected:
            source_groups = [group[:, [0, 2, 1]] for group in source_groups]
    else:
        vc, chans, stride, start, _ = stream_layout(d_mesh_tt)
        du8 = np.frombuffer(bytes(d_mesh_tt["m_VertexData"]["m_DataSize"]), np.uint8)
        W, BI = get_skin(du8, d_mesh_tt, chans, stride, start, vc)
        if W is None:
            raise RuntimeError("donor body mesh has no skin weights")
        bis = bone_membership(len(d_names), part_bone_ids)
        vmask = part_vertex_mask(W, BI, bis, weight_threshold)
        source_groups = submesh_triangles(d_mesh_tt)
    tris = np.concatenate(source_groups) if source_groups else np.empty((0, 3), np.int64)
    selected = np.zeros(len(tris), dtype=bool)
    if triangle_indices is not None:
        indices = np.asarray(triangle_indices)
        if (indices.ndim != 1 or not len(indices) or indices.dtype.kind not in "iu"
                or np.any(indices < 0) or np.any(indices >= len(tris))):
            raise ValueError("The selected donor triangles are invalid.")
        indices = indices.astype(np.int64, copy=False)
        selected[indices] = True
    elif rigid is not None:
        selected.fill(True)
    else:
        selected = vmask[tris].all(axis=1) if tri_mode == "all" else vmask[tris].any(axis=1)
    ptris = tris[selected]
    used, local_tris = extract_subgeometry(ptris)
    if len(used) == 0:
        raise RuntimeError("no part vertices selected — try a lower --weight-threshold "
                           "or --tri-mode any, or check the part bones with `inspect`")
    log(f"[info] selected {len(used)} vertices, {len(ptris)} triangles")

    if rigid is not None:
        part_W = np.zeros((len(used), 4), dtype=float)
        part_W[:, 0] = 1
        new_BI = np.zeros((len(used), 4), dtype=np.int64)
        new_BI[:, 0] = attachment
        injected_ids, inject_names = [], []
        appended_bp = [rigid_head[1]] if rigid_head is not None else []
    else:
        part_W, part_BI = W[used], BI[used]
        # Malformed unnamed influences fall back to bone zero as before.
        ref_ids = [i for i in referenced_bone_ids(part_W, part_BI)
                   if 0 <= i < len(d_names) and d_names[i] is not None]
        remap, injected_ids = build_bone_remap(d_keys, t_keys, ref_ids)
        inject_names = [d_keys[i] for i in injected_ids]
        new_BI = remap_skin_indices(part_BI, remap, default_idx=0)
        d_bp = d_mesh_tt.get("m_BindPose", [])
        delta = _mesh_root_delta(donor, target, d_smr_tt, t_smr_tt)
        inv_delta = np.linalg.inv(delta)
        appended_bp = [mat_from(d_bp[i]) @ inv_delta if i < len(d_bp) else np.eye(4) for i in injected_ids]
    if np.abs(delta - np.eye(4)).max() > 1e-6:
        log(f"[info] donor/target mesh-root differ; remapping part into target space "
            f"(translation {np.round(delta[:3,3],3)})")

    # ---- decide sub-mesh / material handling ----
    part_submesh = _which_submesh(d_mesh_tt, ptris)
    d_mats = d_smr_tt.get("m_Materials", [])
    own_material = (part_submesh is not None and part_submesh < len(d_mats)
                    and len(d_mats) > 1)
    game_atlas = new_submesh == "atlas"
    if uv_placement is not None and not game_atlas:
        raise ValueError("UV placement strategies require the game-compatible atlas export mode.")
    if uv_placement is None and reuse_empty_uv and not game_atlas:
        if relocate_empty_uv:
            raise ValueError("Empty UV relocation requires the game-compatible atlas export mode.")
        # Explicit standalone export modes retain their existing behavior.
        reuse_empty_uv = False
    if uv_placement is None and relocate_empty_uv and not reuse_empty_uv:
        raise ValueError("Enable empty UV reuse before moving to another empty UV area.")
    if game_atlas:
        # Keep source material groups separate only while building the mesh.
        # The original client's CombineBody reads submesh 0 and sharedMaterial;
        # the final atlas pass folds every group into that existing body slot.
        use_new_submesh = True
    elif new_submesh == "auto":
        use_new_submesh = bool(own_material)
    else:
        use_new_submesh = bool(new_submesh)
    if game_atlas:
        log("[info] combining source textures and UVs into the original Body material and submesh")
    else:
        log(f"[info] part lives in donor sub-mesh {part_submesh}; "
            f"{'own material -> new sub-mesh' if use_new_submesh else 'merging into body sub-mesh'}")

    if dry_run:
        log("\n[dry-run] no file written. Summary:")
        log(f"  part root        : {chosen['root']}")
        log(f"  appended bone slots: {len(inject_names)} ({', '.join(map(_bone_key_label, inject_names)) or 'all shared'})")
        log(f"  vertices added   : {len(used)}")
        log(f"  triangles added  : {len(ptris)}")
        log(f"  new sub-mesh     : {use_new_submesh and not game_atlas}")
        if game_atlas:
            log(f"  game texture mode: {uv_placement or ('try empty UV reuse, then atlas' if reuse_empty_uv else 'texture atlas')}")
        log(f"  preserve physics : {preserve_physics}")
        bbox = _uv_bbox(d_mesh_tt, used)
        if bbox is not None:
            log(f"  UV bounds (UV0)  : x[{bbox[0]:.3f},{bbox[2]:.3f}] y[{bbox[1]:.3f},{bbox[3]:.3f}]")
        return None

    # ---- inject the part's bones into the target ----
    name2tf = _name2transform(tid, target_paths)
    new_map = {}
    child_adds = {}
    if inject_names:
        chain_names = list(inject_names)
        if triangle_indices is None:
            chain_names += [d_keys[i] for i in chosen["bone_ids"] if d_keys[i] is not None and d_keys[i] not in name2tf]
        new_map, child_adds = inject_bone_chain(
            donor, target, chain_names, name2tf,
            preserve_physics=preserve_physics, restore_collision=restore_collision, log=log,
            donor_head_paths=donor_paths, target_head_paths=target_paths)
        name2tf.update(new_map)

    # ---- splice geometry into the target body mesh ----
    selected_groups = []
    offset = 0
    for material_index, group in enumerate(source_groups):
        picked = group[selected[offset:offset + len(group)]]
        if len(picked): selected_groups.append((material_index, picked))
        offset += len(group)
    # Each donor material gets its own submesh. Picking vertices shared by two
    # submeshes must never accidentally assign their faces to one material.
    first_group = selected_groups[0][1] if use_new_submesh else ptris
    stats = splice_mesh(t_mesh_tt, d_mesh_tt, first_group, used, new_BI, part_W,
                        appended_bp, mesh_root_delta=delta, new_submesh=use_new_submesh, reflected=reflected)
    if use_new_submesh and len(selected_groups) > 1:
        order = {int(v): stats["new_vc"] - len(used) + i for i, v in enumerate(used)}
        width = 2 if t_mesh_tt.get("m_IndexFormat", 0) == 0 else 4
        data = bytearray(t_mesh_tt["m_IndexBuffer"])
        for _, faces in selected_groups[1:]:
            remapped = np.array([[order[int(v)] for v in face] for face in faces], dtype="<u2" if width == 2 else "<u4")
            sub = copy.deepcopy(t_mesh_tt["m_SubMeshes"][-1])
            sub.update(firstByte=len(data), indexCount=int(remapped.size))
            t_mesh_tt["m_SubMeshes"].append(sub)
            data.extend(remapped.tobytes())
        t_mesh_tt["m_IndexBuffer"] = bytes(data)
    if not game_atlas:
        # Atlas publication may need to detach a shared Body mesh. Keep the
        # shared original intact until that transaction has passed preflight.
        t_mesh.save_typetree(t_mesh_tt)
    log(f"[ok] spliced part: body mesh now {stats['new_vc']} verts "
        f"(+{stats['added_verts']}), +{stats['added_tris']} tris")

    # ---- extend the target SMR bone list + bind-pose-aligned hashes ----
    new_bone_pids = []
    for di in injected_ids:
        new_bone_pids.append({"m_FileID": 0, "m_PathID": name2tf[d_keys[di]]})
    if rigid_head is not None:
        new_bone_pids.append({"m_FileID": 0, "m_PathID": rigid_head[0]})
    t_smr_tt = t_smr.read_typetree()
    original_bone_count = len(t_smr_tt.get("m_Bones", []))
    t_smr_tt["m_Bones"] = t_smr_tt.get("m_Bones", []) + new_bone_pids
    # m_BoneNameHashes must stay aligned with m_BindPose if the mesh uses them.
    bnh = t_mesh_tt.get("m_BoneNameHashes")
    if isinstance(bnh, list) and bnh:
        from graft_game_rules import _path as transform_path, head_game_object_paths
        if injected_ids:
            _, target_file = _serialized_file(target)
            objects = {pid: _reader_with_pending_data(obj) for pid, obj in target_file.objects.items()
                       if obj.type.name in ("GameObject", "Transform")}
            transforms = {pid: obj.read_typetree() for pid, obj in objects.items() if obj.type.name == "Transform"}
            head_mesh = t_smr_tt["m_GameObject"]["m_PathID"] in head_game_object_paths(tid, target_paths)
            for di in injected_ids:
                key = d_keys[di]
                # Hair mesh hashes start below Head_All, as in the stock skin palette.
                if head_mesh and isinstance(key, tuple):
                    path = "/".join(key)
                else:
                    path = transform_path(objects, transforms, name2tf[key])
                bnh.append(_bone_name_hash(path))
        if rigid_head is not None:
            bnh.append(rigid_head[2])
        t_mesh_tt["m_BoneNameHashes"] = bnh
        if not game_atlas:
            t_mesh.save_typetree(t_mesh_tt)

    # add the part material to the SMR if a new sub-mesh was created
    if game_atlas:
        from graft_game_compat import bake_renderer_for_game, companion_footprints
        if any(index >= len(d_mats) for index, _ in selected_groups):
            raise ValueError("The selected donor submesh has no material for its game atlas.")
        face_surfaces = None
        if face_companions:
            def face_surfaces():
                # Read only when the receiving mesh turns out to be a head mesh;
                # a callable also stages its files only then.
                paths = face_companions() if callable(face_companions) else face_companions
                return companion_footprints([UP.load(str(path)) for path in paths]) if paths else None
        bake_renderer_for_game(target, t_smr, t_mesh,
            mesh_tree=t_mesh_tt, renderer_tree=t_smr_tt,
            additional_sources=[(donor, d_mats[index]) for index, _ in selected_groups],
            reuse_empty_uv=reuse_empty_uv, relocate_empty_uv=relocate_empty_uv,
            upscale_textures_for_uv_reuse=upscale_textures_for_uv_reuse,
            uv_placement=uv_placement, face_surfaces=face_surfaces, log=log)
        # The helper updates these detached trees too. Re-reading ObjectReader
        # here can return the pre-save reader bytes until the bundle reopens.
    elif use_new_submesh:
        mats = t_smr_tt.get("m_Materials", [])
        for material_index, _ in selected_groups:
            if material_index >= len(d_mats):
                raise ValueError("The selected donor submesh has no material.")
            new_mat = copy_material_with_textures(donor, target, d_mats[material_index]["m_PathID"], log)
            if not new_mat: raise ValueError("The selected donor material could not be copied.")
            mats.append({"m_FileID": 0, "m_PathID": new_mat})
        t_smr_tt["m_Materials"] = mats
    # refresh the renderer bounds
    if t_mesh_tt.get("m_LocalAABB"):
        t_smr_tt["m_AABB"] = copy.deepcopy(t_mesh_tt["m_LocalAABB"])
    t_smr.save_typetree(t_smr_tt)

    # ---- wire injected roots into their parent bone's children ----
    wire_child_adds(tid, child_adds, log)

    # ---- optional: patch the part's texture region onto the target atlas ----
    if patch_texture and not use_new_submesh and not game_atlas:
        try:
            _patch_uv_region(donor, target, d_smr_tt, t_smr_tt, used, d_mesh_tt, log)
        except Exception as e:  # noqa: BLE001
            log(f"[warn] texture patch skipped: {e}")

    # ---- write ----
    bf, _ = _serialized_file(target)
    bf.mark_changed()
    from transplant_bundle_io import write_working_bundle, finish_working_bundle
    if rigid is not None:
        # This graft changes the selected mesh only. Keep all original bone
        # transforms and physics untouched, and publish only a verified bundle.
        directory = os.path.dirname(os.path.abspath(out_path))
        with tempfile.TemporaryDirectory(prefix=".rigid-graft-", dir=directory) as staging:
            temporary = os.path.join(staging, os.path.basename(out_path))
            output_packer = write_working_bundle(bf, temporary)
            finish_working_bundle(temporary, output_packer)
            if not validate(temporary, verbose=False):
                raise ValueError("The rigid graft has unresolved mesh or bone references. No result was written.")
            os.replace(temporary, out_path)
        log(f"[done] {out_path}")
        return out_path
    output_packer = write_working_bundle(bf, out_path)
    log(f"[ok] wrote {out_path}")

    if worldspace and not board:
        worldspace_normalize(out_path, verbose=verbose, body_only=True, renderer=t_smr.path_id)
    elif worldspace and board:
        log("[mask] board-face target: skipped the world-space bake — the board is "
            "authored in its own offset space; forcing the body to world space "
            "(meshRoot=I) desyncs it from the untouched face/expression meshes and "
            "hangs the load.")
    # rebase_node_scaling is safe on a board too: its scaledValue guard leaves
    # body-shape-baked bones untouched, so it never double-applies the shape.
    if fix_nodescaling:
        added_head_bones = {pid for key, pid in new_map.items() if isinstance(key, tuple)}
        rebase_node_scaling(out_path, verbose=verbose, added_head_bones=added_head_bones)
    # if the target scales the whole body (e.g. the Rina board's Move ~0.927), rescale
    # the injected part's swing-physics lengths so the wing/tail/cape keeps its
    # proportions instead of splaying. No-op on a standard target (scales match);
    # mesh untouched -> load-safe even on a board.
    if scale_swing_physics and preserve_physics and new_map:
        scale_costume_swing_lengths(out_path, donor_path, new_map, verbose=verbose,
                                   donor_environment=donor, scope_head_bones=bool(donor_paths))
    if preserve_physics:
        from costume_transplant import repair_transplant_physics
        repair_transplant_physics(out_path, donor_path, target_path, new_map,
                                  restore_collision=restore_collision, verbose=verbose,
                                  provenance=physics_provenance, donor_environment=donor,
                                  scope_head_bones=bool(donor_paths))
    # Keep the atlas output in slot 0 for the live body combiner.
    from graft_game_rules import rebind_head_bones
    rebind_head_bones(out_path, t_smr.path_id, original_bone_count, log=log)
    # read-only: warn if the grown body renderer blew past the runtime combine limits
    check_combine_limits(out_path, verbose=verbose)
    finish_working_bundle(out_path, output_packer)
    log(f"[done] {out_path}")
    return out_path


def _mesh_root_delta(donor, target, d_smr_tt, t_smr_tt):
    """inv(target mesh root) @ (donor mesh root): maps donor mesh-space coords to
    target mesh-space. Identity for the common case of a shared base rig."""
    try:
        Dmr = _mesh_root_world(donor, d_smr_tt)
        Tmr = _mesh_root_world(target, t_smr_tt)
        return np.linalg.inv(Tmr) @ Dmr
    except Exception:
        return np.eye(4)


def _which_submesh(mesh_tt, part_tris):
    """Which donor sub-mesh the part's triangles fall in (by index range), or None."""
    subs = mesh_tt.get("m_SubMeshes", [])
    if len(subs) <= 1 or len(part_tris) == 0:
        return 0 if subs else None
    idx_fmt = mesh_tt.get("m_IndexFormat", 0)
    isz = 2 if idx_fmt == 0 else 4
    flat = read_indices(mesh_tt)
    # scan each sub-mesh's index range and pick the one holding the most part indices
    counts = {}
    for si, sm in enumerate(subs):
        first = sm.get("firstByte", 0) // isz
        cnt = sm.get("indexCount", 0)
        seg = flat[first:first + cnt]
        counts[si] = int(np.isin(seg, part_tris.reshape(-1)).sum())
    return max(counts, key=counts.get) if counts else 0


def _uv_bbox(mesh_tt, used, attr=ATTR_UV0):
    vc, chans, stride, start, _ = stream_layout(mesh_tt)
    u8 = np.frombuffer(bytes(mesh_tt["m_VertexData"]["m_DataSize"]), np.uint8)
    uv = read_attr(u8, attr, chans, stride, start, vc)
    if uv is None or len(used) == 0:
        return None
    sub = uv[used]
    return (float(sub[:, 0].min()), float(sub[:, 1].min()),
            float(sub[:, 0].max()), float(sub[:, 1].max()))


def _patch_uv_region(donor, target, d_smr_tt, t_smr_tt, used, d_mesh_tt, log):
    """Copy the part's UV-region pixels from the donor body atlas onto the target
    body atlas, so a merged (shared-atlas) part keeps its look. Best-effort."""
    PIL = _require_pil(hard=False)
    if PIL is None:
        log("[warn] Pillow not available; cannot patch texture region")
        return
    do, did = _index(donor)
    to, tid = _index(target)
    d_tex = _main_texture(did, d_smr_tt)
    t_tex = _main_texture(tid, t_smr_tt)
    if not (d_tex and t_tex):
        log("[warn] could not locate body _MainTex on donor/target")
        return
    bbox = _uv_bbox(d_mesh_tt, used)
    if bbox is None:
        return
    d_img = did.get(d_tex).read().image.convert("RGBA")
    t_img = tid.get(t_tex).read().image.convert("RGBA")
    dw, dh = d_img.size
    tw, th = t_img.size
    # UV (0,0) is bottom-left; image origin top-left.  Crop the donor at the
    # EXACT UV region (no bleed margin) so a shared-resolution atlas stays a
    # lossless crop — the old ±2px source margin squeezed a W+4 crop into an
    # unpadded W destination, squishing and blurring the part on every patch
    # and pulling 2px of neighbouring atlas content across the part's edge.
    x0 = max(0, int(bbox[0] * dw)); x1 = min(dw, int(bbox[2] * dw))
    y0 = max(0, int((1 - bbox[3]) * dh)); y1 = min(dh, int((1 - bbox[1]) * dh))
    if x1 <= x0 or y1 <= y0:
        return
    patch = d_img.crop((x0, y0, x1, y1))
    # paste at the SAME UV region on the target atlas
    tx0 = int(bbox[0] * tw); tx1 = int(bbox[2] * tw)
    ty0 = int((1 - bbox[3]) * th); ty1 = int((1 - bbox[1]) * th)
    if tx1 > tx0 and ty1 > ty0:
        # resize ONLY when the donor/target atlas resolutions differ; when they
        # match (the common shared-atlas case) the crop already fits the target
        # region, so paste it pixel-for-pixel with no resample.
        if patch.size != (tx1 - tx0, ty1 - ty0):
            patch = patch.resize((tx1 - tx0, ty1 - ty0))
        t_img.alpha_composite(patch, (tx0, ty0))
        t_obj = tid.get(t_tex)
        t_obj_data = t_obj.read()
        t_obj_data.image = t_img
        t_obj_data.save()
        log(f"[ok] patched part UV region onto target body atlas ({tx1-tx0}x{ty1-ty0}px)")


def _main_texture(id2, smr_tt):
    mats = smr_tt.get("m_Materials", [])
    if not mats:
        return None
    mat = id2.get(mats[0]["m_PathID"])
    if not mat:
        return None
    sp = _safe_tt(mat).get("m_SavedProperties", {})
    for entry in sp.get("m_TexEnvs", []):
        name = entry[0] if isinstance(entry, (list, tuple)) else entry.get("first")
        env = entry[1] if isinstance(entry, (list, tuple)) else entry.get("second")
        if name == "_MainTex" and isinstance(env, dict):
            pid = env.get("m_Texture", {}).get("m_PathID", 0)
            if pid:
                return pid
    return None


def check_combine_limits(path, verbose=True):
    """Warn (never modifies) if the written bundle exceeds the runtime mesh-combine
    limits. A part transplant grows the body renderer's bone list, so a big donor part
    on an already bone-heavy body can push past the 256-bone CombineBody cap and fail
    in-game even though it loads fine in Blender/AssetStudio. Read-only sanity pass."""
    def log(*a):
        if verbose:
            print(*a)
    try:
        env = _require_unitypy().load(path)
    except Exception as e:  # noqa: BLE001
        log(f"[limits] skipped ({e})")
        return True
    ok = True
    for o in env.objects:
        if o.type.name != "SkinnedMeshRenderer":
            continue
        nbones = len((_safe_tt(o) or {}).get("m_Bones", []))
        if nbones > COMBINE_BONE_MAX:
            ok = False
            log(f"[limits] WARNING: SkinnedMeshRenderer has {nbones} bones "
                f"(> {COMBINE_BONE_MAX}); CombineBody may fail in-game. Reduce the merged "
                f"bone count (e.g. transplant a smaller part or drop unused part bones).")
    if ok and verbose:
        log(f"[limits] OK: bone counts within the {COMBINE_BONE_MAX}-bone combine limit "
            f"(note: per-vertex influences must stay <= {COMBINE_SKIN_MAX} and body scale "
            f"within {COMBINE_SAFE_SCALE[0]}-{COMBINE_SAFE_SCALE[1]}, which the engine "
            f"trims/clamps silently).")
    return ok


def validate(out_path, verbose=True):
    """Dangling-reference check on the written bundle, covering every reference this
    tool can touch: SkinnedMeshRenderer bones/mesh/materials, the SwingBoneManager
    bone list, the SwingBone child/sibling pointers of any injected appendage bones,
    and a clean (single-parent, no-dup) transform hierarchy. A null bone PPtr
    (m_PathID 0) counts as dangling — earlier this was silently skipped."""
    env = _require_unitypy().load(out_path)
    objs, id2 = _index(env)
    scripts = _scriptname_map(objs)
    dangling = 0
    # hierarchy must stay a clean tree: every Transform listed under exactly one
    # parent, once. Otherwise AssetStudio's export throws a duplicate-key error.
    child_parents, hier_problems = {}, 0
    for o in objs:
        if o.type.name == "Transform":
            seen = set()
            for c in (_safe_tt(o) or {}).get("m_Children", []):
                cp = c["m_PathID"]
                if cp in seen:
                    hier_problems += 1
                seen.add(cp)
                child_parents[cp] = child_parents.get(cp, 0) + 1
    hier_problems += sum(1 for n in child_parents.values() if n > 1)
    for o in objs:
        if o.type.name == "SkinnedMeshRenderer":
            tt = _safe_tt(o) or {}
            for b in tt.get("m_Bones", []):
                if b.get("m_PathID", 0) not in id2:
                    dangling += 1
            if tt.get("m_Mesh", {}).get("m_PathID") not in id2:
                dangling += 1
            for m in tt.get("m_Materials", []):
                mp = m.get("m_PathID", 0)
                if mp and mp not in id2:
                    dangling += 1
        elif o.type.name == "MonoBehaviour":
            tt = _safe_tt(o) or {}
            cls = scripts.get(tt.get("m_Script", {}).get("m_PathID"))
            if cls == "SwingBoneManager":
                for b in tt.get("bones", []):
                    if b.get("m_PathID", 0) not in id2:
                        dangling += 1
            elif cls == "SwingBone":
                for key in ("child", "sibling"):
                    pid = tt.get(key, {}).get("m_PathID", 0)
                    if pid and pid not in id2:
                        dangling += 1
    from costume_transplant import physics_graph_issues
    dangling += len(physics_graph_issues(objs, id2))
    if verbose:
        if hier_problems:
            print(f"[validate] WARNING: {hier_problems} transform(s) with multiple/duplicate "
                  f"parents — fix the hierarchy before exporting in AssetStudio")
        print(f"[validate] {'ok — no dangling references' if not dangling else f'{dangling} dangling reference(s)!'}")
    return dangling == 0


# ==========================================================================
# 10. self-test (pure mesh-surgery maths; no bundle / UnityPy needed)
# ==========================================================================
def _build_synth_mesh(vc, bones, tris, weights, bone_index):
    """Build a minimal Unity-like Mesh typetree: position(float3 @ stream0) +
    blendweight(float4) + blendindices(int4) in stream0, index buffer + one
    sub-mesh. Positions are vertex id encoded as (id, id*2, id*3)."""
    chans = [{"stream": 0, "offset": 0, "format": 0, "dimension": 3}]   # 0 pos
    chans += [{"stream": 0, "offset": 0, "format": 0, "dimension": 0}] * (ATTR_BLENDWEIGHT - 1)
    chans.append({"stream": 0, "offset": 12, "format": 0, "dimension": 4})  # 12 weight
    chans.append({"stream": 0, "offset": 28, "format": 11, "dimension": 4})  # 13 indices
    tree = {
        "m_Name": "synth",
        "m_VertexData": {"m_VertexCount": vc, "m_Channels": chans, "m_DataSize": b""},
        "m_IndexFormat": 0,
        "m_IndexBuffer": np.asarray(tris, "<u2").reshape(-1).tobytes(),
        "m_SubMeshes": [{"firstByte": 0, "indexCount": int(np.asarray(tris).size),
                         "firstVertex": 0, "vertexCount": vc, "baseVertex": 0,
                         "topology": 0, "localAABB": {"m_Center": {}, "m_Extent": {}}}],
        "m_BindPose": [_mat_dict(np.eye(4)) for _ in range(bones)],
        "m_LocalAABB": {"m_Center": {}, "m_Extent": {}},
    }
    _, ch, stride, start, total = stream_layout(tree)
    buf = bytearray(total); u8 = np.frombuffer(buf, np.uint8)
    pos = np.array([[i, i * 2, i * 3] for i in range(vc)], float)
    write_attr(u8, pos, ATTR_POS, ch, stride, start, vc)
    write_attr(u8, np.asarray(weights, float), ATTR_BLENDWEIGHT, ch, stride, start, vc)
    write_attr(u8, np.asarray(bone_index, float), ATTR_BLENDINDICES, ch, stride, start, vc)
    tree["m_VertexData"]["m_DataSize"] = bytes(buf)
    return tree


def selftest(verbose=True):
    def log(*a):
        if verbose:
            print(*a)
    fails = []

    def check(name, cond):
        log(f"  [{'ok ' if cond else 'FAIL'}] {name}")
        if not cond:
            fails.append(name)

    # donor: 4 body verts (bones 0,1) + 3 wing verts (bone 2). One wing triangle.
    dvc = 7
    dbones = 3
    d_w = [[1, 0, 0, 0]] * dvc
    d_bi = [[0, 0, 0, 0], [0, 0, 0, 0], [1, 0, 0, 0], [1, 0, 0, 0],
            [2, 0, 0, 0], [2, 0, 0, 0], [2, 0, 0, 0]]
    d_tris = [[0, 1, 2], [4, 5, 6]]          # body tri, wing tri
    donor = _build_synth_mesh(dvc, dbones, d_tris, d_w, d_bi)
    d_names = ["Hips", "Spine", "Wing_L"]

    # target: 5 body verts (bones Hips=0, Spine=1). No wing.
    tvc = 5
    t_w = [[1, 0, 0, 0]] * tvc
    t_bi = [[0, 0, 0, 0]] * tvc
    t_tris = [[0, 1, 2], [2, 3, 4]]
    target = _build_synth_mesh(tvc, 2, t_tris, t_w, t_bi)
    t_names = ["Hips", "Spine"]

    # --- part selection ---
    W = np.array(d_w, float); BI = np.array(d_bi, np.int64)
    part_ids = [2]
    bis = bone_membership(dbones, part_ids)
    vmask = part_vertex_mask(W, BI, bis, 0.5)
    check("wing vertices selected = 3", int(vmask.sum()) == 3)
    tris = read_indices(donor).reshape(-1, 3)
    ptris = part_triangles(tris, vmask, "all")
    check("wing triangles selected = 1", len(ptris) == 1)
    used, local = extract_subgeometry(ptris)
    check("unique wing verts = 3", len(used) == 3)
    check("local triangle renumbered to 0..2", set(local.ravel().tolist()) == {0, 1, 2})

    # --- bone remap ---
    ref = referenced_bone_ids(W[used], BI[used])
    check("referenced bone = [2]", ref == [2])
    remap, injected = build_bone_remap(d_names, t_names, ref)
    check("Wing_L injected at combined index 2", remap[2] == 2 and injected == [2])
    new_BI = remap_skin_indices(BI[used], remap)
    check("part skin indices remapped to 2", (new_BI[:, 0] == 2).all())

    # --- splice ---
    appended_bp = [np.eye(4)]
    stats = splice_mesh(target, donor, ptris, used, new_BI, W[used], appended_bp,
                        mesh_root_delta=np.eye(4), new_submesh=False)
    check("new vertex count = 8", stats["new_vc"] == tvc + len(used))
    # verify appended positions match donor wing positions
    vc2, ch2, st2, sa2, _ = stream_layout(target)
    u8 = np.frombuffer(bytes(target["m_VertexData"]["m_DataSize"]), np.uint8)
    pos2 = read_attr(u8, ATTR_POS, ch2, st2, sa2, vc2)
    donor_pos = np.array([[i, i * 2, i * 3] for i in used], float)
    check("appended positions match donor wing", np.allclose(pos2[tvc:tvc + len(used)], donor_pos))
    # verify appended skin indices
    W2, BI2 = get_skin(u8, target, ch2, st2, sa2, vc2)
    check("appended skin index = 2", (BI2[tvc:tvc + len(used), 0] == 2).all())
    # verify index buffer: last triangle references the new vertices
    new_tris = read_indices(target).reshape(-1, 3)
    check("wing triangle appended", len(new_tris) == len(t_tris) + 1)
    last = set(new_tris[-1].tolist())
    check("wing triangle references appended verts", last == {tvc, tvc + 1, tvc + 2})
    check("body sub-mesh vertexCount grew", target["m_SubMeshes"][-1]["vertexCount"] == tvc + len(used))
    check("bind pose appended", len(target["m_BindPose"]) == 3)

    # --- index-format upgrade path (force >65535 verts) ---
    big = _build_synth_mesh(3, 1, [[0, 1, 2]], [[1, 0, 0, 0]] * 3, [[0, 0, 0, 0]] * 3)
    big["m_VertexData"]["m_VertexCount"] = 65534    # +3 wing verts -> 65537 > 65535
    # rebuild buffer for the inflated count so layout is consistent
    _, bch, bst, bsa, btot = stream_layout(big)
    big["m_VertexData"]["m_DataSize"] = bytes(bytearray(btot))
    big["m_SubMeshes"][0]["vertexCount"] = 65534
    s2 = splice_mesh(big, donor, ptris, used, new_BI, W[used], [np.eye(4)],
                     mesh_root_delta=np.eye(4), new_submesh=False)
    check("index format upgraded to uint32 past 65535", s2["index_format"] == 1)

    log("")
    if fails:
        log(f"SELFTEST FAILED: {len(fails)} check(s): {', '.join(fails)}")
        return False
    log("SELFTEST PASSED — all mesh-surgery checks ok")
    return True


# ==========================================================================
# 11. CLI
# ==========================================================================
def build_parser():
    p = argparse.ArgumentParser(
        description="Move one costume part (wings/tail/…) from a donor SIFAS model "
                    "bundle onto a target, by mesh surgery on the body mesh.")
    sub = p.add_subparsers(dest="cmd")

    pi = sub.add_parser("inspect", help="list a bundle's renderers and candidate parts")
    pi.add_argument("--bundle", required=True)

    pt = sub.add_parser("transplant", help="transplant a part")
    pt.add_argument("--donor", required=True, help="bundle the part comes from")
    pt.add_argument("--target", required=True, help="bundle that keeps its identity")
    pt.add_argument("--out", required=True, help="output bundle")
    g = pt.add_mutually_exclusive_group()
    g.add_argument("--part-root", help="root bone of the part (takes it + all descendants)")
    g.add_argument("--part-bones", help="comma-separated explicit bone names")
    g.add_argument("--auto", action="store_true", help="pick the biggest costume-specific group")
    pt.add_argument("--weight-threshold", type=float, default=0.5,
                    help="min part-bone weight for a vertex to count (default 0.5)")
    pt.add_argument("--tri-mode", choices=("all", "any"), default="all",
                    help="'all' corners are part verts (clean) or 'any' (greedy)")
    pt.add_argument("--no-physics", action="store_true", help="don't copy SwingBone jiggle")
    pt.add_argument("--no-collision", action="store_true", help="don't restore body collision")
    pt.add_argument("--submesh", choices=("atlas", "auto", "new", "merge"), default="atlas",
                    help="atlas: game-compatible combined body (default); other modes are standalone Unity exports")
    pt.add_argument("--patch-texture", action="store_true",
                    help="copy the part's UV region onto the target body atlas (needs Pillow)")
    from graft_uv_reuse import UV_PLACEMENTS
    pt.add_argument("--uv-placement", choices=UV_PLACEMENTS,
                    help="UV strategy: retain original positions, move into empty space, or build an atlas; overrides legacy UV flags")
    pt.add_argument("--reuse-empty-uv", action="store_true", default=True,
                    help="reuse unoccupied wearer UV positions before building a larger atlas (default on)")
    pt.add_argument("--no-reuse-empty-uv", action="store_false", dest="reuse_empty_uv",
                    help="always use the ordinary texture atlas path")
    pt.add_argument("--relocate-empty-uv", action="store_true",
                    help="also try moving the selected texture and UVs to another free area (default off)")
    pt.add_argument("--upscale-textures-for-uv-reuse", action="store_true", default=True,
                    help="enlarge smaller corresponding UV textures before trying UV reuse (default on)")
    pt.add_argument("--no-upscale-textures-for-uv-reuse", action="store_false",
                    dest="upscale_textures_for_uv_reuse",
                    help="keep original texture dimensions when trying UV reuse")
    pt.add_argument("--target-renderer", type=int,
                    help="path ID of the wearer SkinnedMeshRenderer that receives the part (default: Body). "
                         "Body keeps the blush untouched and allows an atlas; a head mesh such as Hair is drawn "
                         "by the game with the shared head material, so it needs --face and free head-texture space")
    pt.add_argument("--face", action="append", default=[], metavar="BUNDLE",
                    help="the wearer's separate facial bundle (repeatable); its eye and mouth UVs are protected "
                         "when the part goes onto a head mesh")
    pt.add_argument("--no-worldspace", action="store_true")
    pt.add_argument("--no-nodescaling", action="store_true")
    pt.add_argument("--mask-handling", choices=("auto", "on", "off"), default="auto",
                    help="masked/board-face target (Rina board): auto-detect and skip the "
                         "world-space bake that would hang its load ('on' forces, 'off' disables)")
    pt.add_argument("--no-swing-scale", action="store_true",
                    help="don't rescale the part's swing-physics lengths for a body-scaled "
                         "(board) target (no-op on standard targets anyway)")
    pt.add_argument("--dry-run", action="store_true", help="report only; write nothing")

    sub.add_parser("selftest", help="run the pure mesh-surgery checks (no bundle needed)")
    p.add_argument("--gui", action="store_true", help="force the graphical interface")
    return p


def run_cli(args):
    if args.cmd == "inspect":
        inspect(args.bundle)
        return 0
    if args.cmd == "selftest":
        return 0 if selftest() else 1
    if args.cmd == "transplant":
        new_submesh = {"atlas": "atlas", "auto": "auto", "new": True, "merge": False}[args.submesh]
        out = transplant_part(
            args.donor, args.target, args.out,
            part_root=args.part_root,
            part_bones=[s.strip() for s in args.part_bones.split(",")] if args.part_bones else None,
            auto=args.auto,
            weight_threshold=args.weight_threshold, tri_mode=args.tri_mode,
            preserve_physics=not args.no_physics, restore_collision=not args.no_collision,
            new_submesh=new_submesh, patch_texture=args.patch_texture,
            reuse_empty_uv=args.reuse_empty_uv,
            relocate_empty_uv=args.relocate_empty_uv,
            upscale_textures_for_uv_reuse=args.upscale_textures_for_uv_reuse,
            uv_placement=args.uv_placement,
            target_renderer=args.target_renderer, face_companions=args.face or None,
            worldspace=not args.no_worldspace, fix_nodescaling=not args.no_nodescaling,
            mask_handling=args.mask_handling, scale_swing_physics=not args.no_swing_scale,
            dry_run=args.dry_run)
        if out and not args.dry_run:
            if not validate(out):
                print("[error] output has dangling references; aborting", file=sys.stderr)
                return 2
        return 0
    return None


# ==========================================================================
# 12. GUI
# ==========================================================================
def gui_available():
    # don't try to open a window on Termux or a headless Linux box (no display) —
    # main() then falls back to the CLI help instead of crashing in Tk().
    if is_termux():
        return False
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY") \
            and not os.environ.get("WAYLAND_DISPLAY"):
        return False
    import importlib.util
    try:
        return importlib.util.find_spec("tkinter") is not None
    except Exception:
        return False


def run_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog
    import threading
    import queue

    root = tk.Tk()
    root.geometry("800x740")

    state = {"parts": []}
    q = queue.Queue()

    # --- live language switching: register translatable widgets, re-apply on change.
    #     (Same pattern as costume_transplant.py's GUI.) ---
    _i18n = []   # list of (widget, english_key, kind)
    _i18n_refresh = []

    def _apply_one(widget, key, kind):
        try:
            if kind == "title":
                widget.title(_tr(key))
            else:
                widget.config(text=_tr(key))
        except Exception:  # noqa: BLE001
            pass

    def _reg(widget, key, kind="text"):
        _i18n.append((widget, key, kind))
        _apply_one(widget, key, kind)
        return widget

    def _apply_i18n():
        for widget, key, kind in _i18n:
            _apply_one(widget, key, kind)
        for callback in _i18n_refresh:
            callback()

    _reg(root, "SIFAS Costume Part Transplant", "title")

    def browse(var):
        f = filedialog.askopenfilename(title=_tr("Select bundle"))
        if f:
            var.set(f)

    def browse_save(var):
        f = filedialog.asksaveasfilename(title=_tr("Save output bundle"))
        if f:
            var.set(f)

    frm = ttk.Frame(root, padding=10)
    frm.pack(fill="both", expand=True)

    # language selector
    langf = ttk.Frame(frm); langf.pack(fill="x")
    _reg(ttk.Label(langf, text="", width=10), "Language").pack(side="left")
    _lang_pairs = _lang_opts()                       # [(code, label), ...]
    _code_by_label = {label: code for code, label in _lang_pairs}
    lang_v = tk.StringVar(value=dict(_lang_pairs).get(_get_lang(), "English"))
    lang_cb = ttk.Combobox(langf, textvariable=lang_v, state="readonly", width=12,
                           values=[label for _, label in _lang_pairs])
    lang_cb.pack(side="left")

    def on_lang(*_a):
        _set_lang(_code_by_label.get(lang_v.get(), "en"))
        _apply_i18n()
    lang_cb.bind("<<ComboboxSelected>>", on_lang)

    donor_v = tk.StringVar(); target_v = tk.StringVar(); out_v = tk.StringVar()

    def row(label, var, save=False):
        f = ttk.Frame(frm); f.pack(fill="x", pady=3)
        _reg(ttk.Label(f, text="", width=24), label).pack(side="left")
        ttk.Entry(f, textvariable=var).pack(side="left", fill="x", expand=True)
        _reg(ttk.Button(f, text="",
                        command=(lambda: browse_save(var)) if save else (lambda: browse(var))),
             "Browse…").pack(side="left")

    row("Donor  (part source)", donor_v)
    row("Target (wearer / identity)", target_v)
    row("Output bundle", out_v, save=True)

    pf = ttk.Frame(frm); pf.pack(fill="x", pady=6)
    _reg(ttk.Label(pf, text="", width=24), "Part to move").pack(side="left")
    part_v = tk.StringVar()
    part_cb = ttk.Combobox(pf, textvariable=part_v, state="readonly")
    part_cb.pack(side="left", fill="x", expand=True)

    def refresh_parts():
        try:
            parts = inspect(donor_v.get(), verbose=False) if donor_v.get() else []
        except Exception as e:  # noqa: BLE001
            parts = []
            log_write(f"[error] {e}\n")
        state["parts"] = parts
        labels = [f"{p['root']}  ({p['verts']} v, {p['tris']} t, {len(p['bones'])} bones)"
                  for p in parts]
        part_cb["values"] = labels or [_tr("(load a donor bundle to list its parts)")]
        if labels:
            part_cb.current(0)
    _reg(ttk.Button(pf, text="", command=refresh_parts), "Refresh part list").pack(side="left")

    # selection tuning: triangle mode, weight threshold, sub-mesh handling
    self_ = ttk.Frame(frm); self_.pack(fill="x", pady=4)
    _reg(ttk.Label(self_, text="", width=24), "Triangle selection").pack(side="left")
    trimode_v = tk.StringVar(value="all")
    ttk.Combobox(self_, textvariable=trimode_v, state="readonly", width=7,
                 values=("all", "any")).pack(side="left", padx=(0, 12))
    _reg(ttk.Label(self_, text=""), "Weight threshold").pack(side="left")
    thr_v = tk.StringVar(value="0.5")
    ttk.Spinbox(self_, textvariable=thr_v, from_=0.0, to=1.0, increment=0.05,
                width=6).pack(side="left", padx=(4, 12))
    _reg(ttk.Label(self_, text=""), "Sub-mesh handling").pack(side="left")
    submesh_v = tk.StringVar(value="atlas")
    ttk.Combobox(self_, textvariable=submesh_v, state="readonly", width=7,
                 values=("atlas", "auto", "new", "merge")).pack(side="left", padx=(4, 0))

    opt = ttk.LabelFrame(frm, text="", padding=8); _reg(opt, "Options")
    opt.pack(fill="x", pady=8)
    phys_v = tk.BooleanVar(value=True)
    coll_v = tk.BooleanVar(value=True)
    patch_v = tk.BooleanVar(value=False)
    uv_placement_v = tk.StringVar(value="same_position")
    ws_v = tk.BooleanVar(value=True)
    ns_v = tk.BooleanVar(value=True)
    dry_v = tk.BooleanVar(value=False)
    for var, label in (
        (phys_v, "Preserve the part's jiggle physics (SwingBone)"),
        (coll_v, "Restore body collision for the part's bones"),
        (patch_v, "Patch the part's texture region onto the target body atlas"),

        (ws_v, "World-space the body mesh (so swinging parts render correctly)"),
        (ns_v, "Re-anchor NodeScaling to keep the wearer's body shape"),
        (dry_v, "Preview only (dry-run) — report what would change, write nothing"),
    ):
        checkbox = _reg(ttk.Checkbutton(opt, text="", variable=var), label)
        checkbox.pack(anchor="w")

    placement_row = ttk.Frame(opt)
    placement_row.pack(fill="x", pady=(6, 0))
    _reg(ttk.Label(placement_row, text=""), "Texture and UV placement").pack(side="left")
    placement_labels = tk.StringVar()
    placement_combo = ttk.Combobox(placement_row, textvariable=placement_labels, state="readonly", width=32)
    placement_combo.pack(side="left", padx=(8, 0), fill="x", expand=True)
    placement_help = ttk.Label(opt, text="", wraplength=730)
    placement_help.pack(anchor="w", fill="x", pady=(4, 0))
    shrink_help = 'Reduce the donor UV textures before moving each island. The receiving textures keep their original sizes. If the islands still do not fit, use an atlas where supported.'
    placement_choices = (
        ('same_position', 'Reuse original UV positions', 'Match corresponding main, rimlight and other UV textures to the larger resolution and keep the original UV positions. If those positions are occupied, use a new atlas. Head meshes are never combined into an atlas. No padding is added.'),
        ('same_position_overwrite', 'Reuse original UV positions (overwrite)', 'Keep the original UV positions. Donor pixels overwrite overlapping costume areas and may change their color. Full-resolution face protection still applies. No padding is added.'),
        ('same_position_keep_receiver', 'Reuse original UV positions (keep receiver colors)', 'Keep the original UV positions and the receiving texture resolution. Retain the receiving pixels where occupied and copy donor pixels into unused areas only. No padding is added.'),
        ('move_to_empty', 'Move into empty UV areas', 'Keep main-texture resolution, match auxiliary-map ratios, and move each selected UV island with its textures into unused space. If no space fits, use a new atlas. Head meshes are never combined into an atlas. No padding is added.'),
        ('move_to_empty_half', 'Move into empty UV areas (donor 50%)', shrink_help),
        ('move_to_empty_quarter', 'Move into empty UV areas (donor 25%)', shrink_help),
        ('atlas', 'Build a new texture atlas', 'Combine textures into a new atlas and remap UVs. Not available for head meshes. No padding is added.'),
    )

    def refresh_uv_placement(*_):
        placement_combo["values"] = [_tr(title) for _, title, _ in placement_choices]
        for value, title, help_text in placement_choices:
            if value == uv_placement_v.get():
                placement_labels.set(_tr(title))
                placement_help.config(text=_tr(help_text))
                break
        placement_combo.config(state="readonly" if submesh_v.get() == "atlas" else "disabled")

    def choose_uv_placement(*_):
        for value, title, _ in placement_choices:
            if placement_labels.get() == _tr(title):
                uv_placement_v.set(value)
                break

    placement_combo.bind("<<ComboboxSelected>>", choose_uv_placement)
    uv_placement_v.trace_add("write", refresh_uv_placement)
    submesh_v.trace_add("write", refresh_uv_placement)
    _i18n_refresh.append(refresh_uv_placement)
    refresh_uv_placement()

    out_txt = tk.Text(frm, height=12, wrap="word")
    out_txt.pack(fill="both", expand=True, pady=6)

    def log_write(s):
        out_txt.insert("end", s); out_txt.see("end")

    def drain():
        try:
            while True:
                log_write(q.get_nowait())
        except queue.Empty:
            pass
        root.after(100, drain)

    def worker():
        idx = part_cb.current()
        parts = state["parts"]
        if not (donor_v.get() and target_v.get() and out_v.get() and parts and 0 <= idx < len(parts)):
            q.put(_tr("[error] choose donor, target, output and a part first.\n"))
            return
        try:
            thr = float(thr_v.get())
        except (TypeError, ValueError):
            thr = 0.5
        submesh_choice = {"atlas": "atlas", "auto": "auto", "new": True, "merge": False}.get(submesh_v.get(), "atlas")

        class _W:
            def write(self, s):
                q.put(s)
            def flush(self):
                pass
        old = sys.stdout
        sys.stdout = _W()
        try:
            out = transplant_part(
                donor_v.get(), target_v.get(), out_v.get(),
                part_root=parts[idx]["root"],
                weight_threshold=thr, tri_mode=trimode_v.get(),
                preserve_physics=phys_v.get(), restore_collision=coll_v.get(),
                new_submesh=submesh_choice,
                patch_texture=patch_v.get(),
                uv_placement=uv_placement_v.get() if submesh_v.get() == "atlas" else None,
                worldspace=ws_v.get(), fix_nodescaling=ns_v.get(),
                dry_run=dry_v.get())
            if out and not dry_v.get():
                ok = validate(out)
                q.put(_tr("\n[success] done — verified ✓\n") if ok
                      else _tr("\n[error] output has dangling references!\n"))
        except Exception as e:  # noqa: BLE001
            q.put(f"\n[error] {_tr_reason(str(e))}\n")
        finally:
            sys.stdout = old

    def go():
        out_txt.delete("1.0", "end")
        threading.Thread(target=worker, daemon=True).start()

    bf = ttk.Frame(frm); bf.pack(fill="x")
    _reg(ttk.Button(bf, text="", command=go), "Transplant part").pack(side="right")

    drain()
    root.mainloop()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "cmd", None):
        rc = run_cli(args)
        if rc is not None:
            sys.exit(rc)
        return
    # no subcommand: GUI if available, else help
    if gui_available():
        run_gui()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
