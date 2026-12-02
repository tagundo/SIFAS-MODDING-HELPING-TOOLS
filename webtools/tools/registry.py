"""Tool metadata + form field schemas, consumed by the frontend to render UIs and
by the server to dispatch runs. Field `mode` (single|batch|None) lets the UI show
the right inputs for the chosen run mode; `required` fields are validated client-
and server-side.

Field types: path (file picker), dir (folder picker), text, number, checkbox, select.
"""
from webtools.tools.breast import (
    DEFAULT_BREAST_NAME, DEFAULT_DYNA_PATTERNS, run_dyna, run_size,
)
from webtools.tools.skirt import DEFAULT_SKIRT_PATTERNS, run_skirt
from webtools.tools.texture import TEXTURE_FORMATS, run_texture
from webtools.tools.bodymod import (
    DEFAULT_HIPS_NAME, DEFAULT_UPLEG_PATTERNS, NODE_SCALING_MODES,
    run_accessory_unclip, run_hips, run_node_scaling, run_upleg,
)
from webtools.tools.costume import (
    part_root_options, run_costume_packer, run_costume_part_transplant,
    run_costume_recolour, run_costume_transplant, run_iosapk_import,
    run_lower_body_swap,
)
from webtools.tools.mv_timeline import run_mv_timeline_platform
from webtools.tools.mesh import inspect_body_parts, inspect_bones, run_fix_export, run_mesh_baker
from webtools.tools.renamer import run_renamer
from webtools.tools.skintone import SRC_TONES, TONES, run_skintone
from webtools.tools.info import run_charinfo
from webtools.tools.thumbnail import run_thumbnail_replace
from webtools.core.charinfo import NAMES as _CHAR_NAMES
from webtools.core.bodymatch import is_android as _is_android

from webtools import i18n


# Character options for the info tool: "all" plus every idol by name.
_CHAR_INFO_OPTIONS = [{"value": "all", "label": "All characters"}] + [
    {"value": str(cid), "label": _CHAR_NAMES[cid]} for cid in sorted(_CHAR_NAMES)
]


# ---- reusable field fragments ------------------------------------------------
def _in_single():
    return {"name": "in_path", "label": "Input bundle", "type": "path", "required": True,
            "mode": "single", "root": "extracted", "help": "A single UnityFS asset bundle."}


def _in_batch():
    return {"name": "in_dir", "label": "Input folder", "type": "dir", "required": True,
            "mode": "batch", "root": "extracted", "help": "All bundles under here are processed."}


def _in_multi(root="extracted"):
    return {"name": "in_paths", "label": "Input bundles", "type": "paths", "required": True,
            "mode": "multi", "root": root,
            "help": "Pick several bundles; each is processed like Single."}


def _match_fields():
    """Optional 'match the donor's costume to the target character' fields, shared
    by full/part/lower costume tools. Matching is explicitly opt-in."""
    return [
        {"name": "match_thigh", "label": "Match thigh to target character", "type": "checkbox",
         "default": False,
         "help": "Scale the costume's thighs from the donor's body type to the target's (mesh baker)."},
        {"name": "match_skin", "label": "Match skin tone to target character", "type": "checkbox",
         "default": False,
         "help": "Recolour the body skin from the donor's tone to the wearer's, so the "
         "transplanted costume shows the target character's skin (skin tone changer). "
         "Off by default to preserve the donor's original colours. It covers the "
         "whole skin now; the shift lands on the target's official tone class (same as "
         "the standalone Skin Tone Changer)."},
        {"name": "donor_tone", "label": "Donor skin tone", "type": "select",
         "options": ["auto", "bright", "default", "slight", "medium_tone"],
         "default": "auto",
         "help": "auto = the donor character's official tone (pixel detection only "
         "when that is unknown). Set explicitly if the donor bundle was already "
         "recoloured."},
        {"name": "skin_only", "label": "Recolour skin only", "type": "checkbox",
         "default": True,
         "help": "Restrict the recolour to the skin region, using the mesh's bone "
         "weights when available (excludes skirt / sleeves / ribbon / accessories) "
         "and never dropping real skin. NOTE: torso-tight clothing on body bones "
         "(a bodice) can't be told from chest skin, so its colour may still shift. "
         "For an exact result, export the texture and edit it with the Skin Tone "
         "Changer. Enabled by default when matching is requested."},
        {"name": "skin_colour_guard", "label": "Also restrict by skin colour", "type": "checkbox",
         "default": True,
         "help": "Additionally require skin-like colour, so non-skin-coloured "
         "body-bone clothing (e.g. a blue bodice) is left alone. May drop deeply "
         "shadowed skin — leave off if any real skin gets missed."},
    ]


def _uv_placement_field(default):
    return {
        "name": "uv_placement", "label": "Texture and UV placement", "type": "select",
        "default": default,
        "options": [
            {"value": "same_position", "label": "Reuse original UV positions",
             "help": "Match corresponding main, rimlight and other UV textures to the larger resolution "
                     "and keep the original UV positions. If those positions are occupied, use a new atlas. "
                     "Head meshes are never combined into an atlas. No padding is added."},
            {"value": "same_position_overwrite", "label": "Reuse original UV positions (overwrite)",
             "help": "Keep the original UV positions. Donor pixels overwrite overlapping costume areas and "
                     "may change their color. Full-resolution face protection still applies. No padding is added."},
            {"value": "same_position_keep_receiver", "label": "Reuse original UV positions (keep receiver colors)",
             "help": "Keep the original UV positions and the receiving texture resolution. Retain the receiving "
                     "pixels where occupied and copy donor pixels into unused areas only. No padding is added."},
            {"value": "move_to_empty", "label": "Move into empty UV areas",
             "help": "Keep main-texture resolution, match auxiliary-map ratios, and move each selected UV island "
                     "with its textures into unused space. If no space fits, use a new atlas. Head meshes are "
                     "never combined into an atlas. No padding is added."},
            *({"value": value, "label": label,
               "help": "Reduce the donor UV textures before moving each island. The receiving textures keep "
                       "their original sizes. If the islands still do not fit, use an atlas where supported."}
              for value, label in (("move_to_empty_half", "Move into empty UV areas (donor 50%)"),
                                   ("move_to_empty_quarter", "Move into empty UV areas (donor 25%)"))),
            {"value": "atlas", "label": "Build a new texture atlas",
             "help": "Combine textures into a new atlas and remap UVs. Not available for head meshes. "
                     "No padding is added."},
        ],
    }


def _out_dir():
    return {"name": "out_dir", "label": "Output folder", "type": "dir", "required": True,
            "root": "modded", "help": "Where modified bundles are written."}


def _prefix_suffix(suffix_default="_mod"):
    return [
        {"name": "prefix", "label": "Filename prefix", "type": "text", "default": ""},
        {"name": "suffix", "label": "Filename suffix", "type": "text", "default": suffix_default},
    ]


def _common_io(suffix_default="_mod", root="extracted"):
    single, batch = _in_single(), _in_batch()
    single["root"] = batch["root"] = root
    return [single, batch, _out_dir(), *_prefix_suffix(suffix_default)]


def _mesh_io():
    fields = _common_io("_baked", root="models")
    fields[0].update(label="Costume file", help="Choose the costume model file you want to change.")
    fields[1].update(label="Costume folder")
    fields[2].update(label="Save folder", help="The changed costume is saved as a new file here.")
    for field in fields[3:]:
        field["expert"] = True
    fields.insert(1, dict(_in_multi("models"), label="Costume files"))
    return fields


def _xyz(prefix_label, names, default="", help_first=None):
    # One compact row of three small X/Y/Z number inputs under a single label,
    # instead of three full-width fields stacked vertically. Each input keeps its
    # own name (set_x/set_y/set_z) so the server still receives them separately.
    f = {"type": "vec3", "label": prefix_label, "default": default,
         "name_x": names[0], "name_y": names[1], "name_z": names[2]}
    if help_first:
        f["help"] = help_first
    return [f]


# ---- the tools ---------------------------------------------------------------
TOOLS = [
    {
        "id": "character_info",
        "label": "Character Body Info",
        "description": ("Reference: character ID, skin tone, breast size + jiggle tier, thigh type, "
                        "and body scaling (Summer Splash 2020 costume; Mia/Lanzhu = Fest 3rd UR). "
                        "Output appears in the log."),
        "run": run_charinfo,
        "fields": [
            {"name": "character", "label": "Character", "type": "select",
             "options": _CHAR_INFO_OPTIONS, "default": "all"},
        ],
    },
    {
        "id": "breast_dyna",
        "label": "Breast Physics (Dyna)",
        "description": "Edit SwingBone physics (stiffness / drag / rotation limits) on breast bones.",
        "modes": ["single", "batch"],
        "run": run_dyna,
        "fields": [
            *_common_io("_jiggle"),
            {"name": "patterns", "label": "Bone name patterns", "type": "text",
             "default": ", ".join(DEFAULT_DYNA_PATTERNS),
             "help": "Comma/space separated SwingBone GameObject name patterns."},
            {"name": "_phys_preset", "label": "Physics feel (preset)", "type": "preset",
             "options": [
                 {"label": "(custom)", "set": {}},
                 {"label": "Softer (0.01 / 0.2)", "set": {"stiff": "0.01", "drag": "0.2"}},
                 {"label": "Soft (0.02 / 0.3)", "set": {"stiff": "0.02", "drag": "0.3"}},
                 {"label": "Firm (0.05 / 0.5)", "set": {"stiff": "0.05", "drag": "0.5"}},
             ],
             "help": "Fills stiffnessForce / dragForce below; you can still fine-tune."},
            {"name": "stiff", "label": "stiffnessForce", "type": "number", "default": "0.02",
             "help": "Blank = leave unchanged. Desktop default 0.02 (the Soft feel)."},
            {"name": "drag", "label": "dragForce", "type": "number", "default": "0.3",
             "help": "Blank = leave unchanged. Desktop default 0.3 (the Soft feel)."},
            {"name": "low_dy", "label": "low RotationLimit Δy", "type": "number", "default": "-1"},
            {"name": "low_dz", "label": "low RotationLimit Δz", "type": "number", "default": "-1"},
            {"name": "high_dy", "label": "high RotationLimit Δy", "type": "number", "default": "1"},
            {"name": "high_dz", "label": "high RotationLimit Δz", "type": "number", "default": "1"},
            {"name": "jiggle_auto", "label": "Auto jiggle", "type": "select",
             "options": [
                 {"value": "off", "label": "Off"},
                 {"value": "size", "label": "Match current breast size"},
                 {"value": "character", "label": "Follow character (stock)"},
             ], "default": "off",
             "help": "Match current breast size = follow the size already in the bundle "
             "(best after resizing). Follow character = the character's stock tier."},
        ],
    },
    {
        "id": "breast_size",
        "label": "Breast Size (LiveCore)",
        "description": "Edit LiveCoreMemberNodeScaling.scaleValues on the BreastSize node.",
        "modes": ["single", "batch"],
        "run": run_size,
        "fields": [
            *_common_io("_bust"),
            {"name": "breast_name", "label": "Scale node name", "type": "text",
             "default": DEFAULT_BREAST_NAME},
            {"name": "_size_preset", "label": "Size preset (by character)", "type": "preset",
             # canonical in-game sizes; see BREAST_*_PRESETS in sifas_breast_tuner.py
             "options": [
                 {"label": "(custom)", "set": {}},
                 {"label": "Rina  (0.61, 0.91, 0.85)", "set": {"set_x": "0.61", "set_y": "0.91", "set_z": "0.85"}},
                 {"label": "Nico  (0.64, 0.94, 0.88)", "set": {"set_x": "0.64", "set_y": "0.94", "set_z": "0.88"}},
                 {"label": "Rin  (0.72, 0.95, 0.90)", "set": {"set_x": "0.72", "set_y": "0.95", "set_z": "0.90"}},
                 {"label": "Umi / Ruby / Kasumi  (0.80, 0.96, 0.92)", "set": {"set_x": "0.80", "set_y": "0.96", "set_z": "0.92"}},
                 {"label": "Honoka / Maki  (0.90, 0.98, 0.96)", "set": {"set_x": "0.90", "set_y": "0.98", "set_z": "0.96"}},
                 {"label": "Yoshiko / Shioriko  (0.95, 0.99, 0.98)", "set": {"set_x": "0.95", "set_y": "0.99", "set_z": "0.98"}},
                 {"label": "Chika / You / Ayumu  (1.04, 1.02, 1.04)", "set": {"set_x": "1.04", "set_y": "1.02", "set_z": "1.04"}},
                 {"label": "Hanayo / Setsuna  (1.08, 1.04, 1.08)", "set": {"set_x": "1.08", "set_y": "1.04", "set_z": "1.08"}},
                 {"label": "Hanamaru / Ai  (1.12, 1.06, 1.12)", "set": {"set_x": "1.12", "set_y": "1.06", "set_z": "1.12"}},
                 {"label": "Lanzhu  (1.14, 1.07, 1.14)", "set": {"set_x": "1.14", "set_y": "1.07", "set_z": "1.14"}},
                 {"label": "Eli / Kanan / Kanata  (1.16, 1.08, 1.16)", "set": {"set_x": "1.16", "set_y": "1.08", "set_z": "1.16"}},
                 {"label": "Mari  (1.20, 1.10, 1.20)", "set": {"set_x": "1.20", "set_y": "1.10", "set_z": "1.20"}},
                 {"label": "Karin  (1.22, 1.11, 1.22)", "set": {"set_x": "1.22", "set_y": "1.11", "set_z": "1.22"}},
                 {"label": "Nozomi  (1.30, 1.15, 1.30)", "set": {"set_x": "1.30", "set_y": "1.15", "set_z": "1.30"}},
                 {"label": "Emma  (1.30, 1.18, 1.30)", "set": {"set_x": "1.30", "set_y": "1.18", "set_z": "1.30"}},
             ],
             "help": "Fills the X/Y/Z scale below with a character's in-game breast size."},
            *_xyz("set scale", ("set_x", "set_y", "set_z"),
                  help_first="Absolute scale; blank to skip this axis."),
            *_xyz("add Δ", ("add_x", "add_y", "add_z"), default="0"),
        ],
    },
    {
        "id": "skirt",
        "label": "Skirt Length",
        "description": "Scale skirt bone Transforms to lengthen or shorten skirts.",
        "modes": ["single", "batch"],
        "run": run_skirt,
        "fields": [
            *_common_io("_skirt"),
            {"name": "patterns", "label": "Skirt GO name patterns", "type": "text",
             "default": ", ".join(DEFAULT_SKIRT_PATTERNS)},
            {"name": "_len_preset", "label": "Length preset", "type": "preset",
             "options": [
                 {"label": "(custom)", "set": {}},
                 {"label": "Shorter (0.85)", "set": {"set_x": "0.85", "set_y": "0.85", "set_z": "0.85"}},
                 {"label": "Longer (1.15)", "set": {"set_x": "1.15", "set_y": "1.15", "set_z": "1.15"}},
                 {"label": "Reset (1.0)", "set": {"set_x": "1.0", "set_y": "1.0", "set_z": "1.0"}},
             ],
             "help": "Skirts usually scale uniformly; this fills X/Y/Z together."},
            *_xyz("set scale", ("set_x", "set_y", "set_z"),
                  help_first="Absolute scale; blank to skip. Uniform 0.85 = shorter, 1.15 = longer."),
            *_xyz("add Δ", ("add_x", "add_y", "add_z"), default="0"),
        ],
    },
    {
        "id": "texture",
        "label": "Texture Importer",
        "description": "Replace Texture2D images inside bundles from a folder of PNG/JPG files.",
        "modes": ["single", "batch"],
        "run": run_texture,
        "fields": [
            _in_single(), _in_batch(), _out_dir(), *_prefix_suffix("_tex"),
            {"name": "img_folder", "label": "Image folder", "type": "dir", "required": True, "root": "home",
             "help": "Replacement images named after the texture (e.g. ch0107_co0001_body.png)."},
            {"name": "format", "label": "Texture format", "type": "select",
             "options": TEXTURE_FORMATS, "default": "Keep Original",
             "help": "In the phone app pick RGBA32 (uncompressed) or an ASTC format "
                     "(what SIFAS uses — encoded on-device). ETC/DXT/BC and Keep "
                     "Original need the desktop tools."},
            {"name": "recursive", "label": "Recurse subfolders", "type": "checkbox",
             "default": True, "mode": "batch"},
        ],
    },
    {
        "id": "hips_size",
        "label": "Hips Size",
        "description": "Edit LiveCore scaling on the HipsSize node.",
        "modes": ["single", "batch"],
        "run": run_hips,
        "fields": [
            *_common_io("_hips"),
            {"name": "target_go_name", "label": "Scale node name", "type": "text",
             "default": DEFAULT_HIPS_NAME},
            *_xyz("set scale", ("set_x", "set_y", "set_z"),
                  help_first="Absolute scale; blank to skip this axis."),
            *_xyz("add Δ", ("add_x", "add_y", "add_z"), default="0"),
        ],
    },
    {
        "id": "node_scaling",
        "label": "Node Scaling Fix",
        "description": "Repair LiveCoreMemberNodeScaling entries that don't match the bone's local transform.",
        "modes": ["single", "batch"],
        "run": run_node_scaling,
        "fields": [
            *_common_io("_nodefix"),
            {"name": "mode_select", "label": "Repair mode", "type": "select",
             "options": NODE_SCALING_MODES, "default": "rebase",
             "help": "rebase = re-anchor to current local; neutralize = reset; none = scan only."},
            {"name": "height_scale", "label": "Saved height setting", "type": "number",
             "default": "", "min": 0.1, "max": 3, "step": 0.001, "mode": "single",
             "help": "Sets the game's saved heightScale value (0.1–3). Blank keeps it. "
             "This is separate from the viewer's height percentage."},
            {"name": "set_entries", "label": "Edit entries (advanced, single-file)", "type": "textarea",
             "default": "",
             "help": "One per line, same grammar as the desktop --set: "
             "'Bone;scaled=x,y,z;origin=x,y,z;kind=pos'. Edits existing entries. "
             "Ignored in batch (auto-repair only)."},
            {"name": "add_entries", "label": "Add entries (advanced, single-file)", "type": "textarea",
             "default": "",
             "help": "One per line, same grammar as the desktop --add: "
             "'Bone;scaled=x,y,z;kind=scale'. Adds a new entry for another bone "
             "(kind defaults to scale; origin defaults to the bone's current local)."},
        ],
    },
    {
        "id": "upleg_collider",
        "label": "UpLeg Swing Collider",
        "description": "Edit SwingCollider radius/offset on upper-leg bones.",
        "modes": ["single", "batch"],
        "run": run_upleg,
        "fields": [
            *_common_io("_collider"),
            {"name": "patterns", "label": "Bone name patterns", "type": "text",
             "default": ", ".join(DEFAULT_UPLEG_PATTERNS)},
            {"name": "set_radius", "label": "set radius", "type": "number", "default": "",
             "help": "Blank = leave unchanged."},
            {"name": "add_radius", "label": "add radius Δ", "type": "number", "default": "0"},
            *_xyz("set offset", ("set_off_x", "set_off_y", "set_off_z")),
            *_xyz("add offset Δ", ("add_off_x", "add_off_y", "add_off_z"), default="0"),
            {"name": "radius_min", "label": "clamp radius min", "type": "number", "default": "",
             "help": "Blank = no lower bound."},
            {"name": "radius_max", "label": "clamp radius max", "type": "number", "default": "",
             "help": "Blank = no upper bound."},
            *_xyz("clamp offset min", ("off_min_x", "off_min_y", "off_min_z"),
                  help_first="Per-axis lower bound; blank = free."),
            *_xyz("clamp offset max", ("off_max_x", "off_max_y", "off_max_z"),
                  help_first="Per-axis upper bound; blank = free."),
        ],
    },
    {
        "id": "costume_packer",
        "label": "Costume Mod Packer",
        "description": ("Package costume bundles into installer .zip packs (with thumbnail). "
                        "Rina (209) needs BOTH the masked and no-mask bundles selected "
                        "together or in one Batch folder. Costume content and verified "
                        "source receipts identify companions on the same native platform. "
                        "Ambiguous or missing companions are reported before packing."),
        "modes": ["single", "batch"],
        "group_selected_inputs": True,
        "run": run_costume_packer,
        "fields": [
            _in_single(), _in_batch(),
            {"name": "out_dir", "label": "Output folder (zips)", "type": "dir", "required": True,
             "root": "suit", "help": "Defaults to the installer's suit/ drop folder, so "
             "Install Costume picks the pack up right away."},
            {"name": "auto_chara_id", "label": "Auto-detect character ID", "type": "checkbox", "default": True},
            {"name": "manual_chara_id", "label": "Manual character ID", "type": "number", "default": "0",
             "help": "Used when auto-detect is off or fails."},
            {"name": "thumbnail_mode", "label": "Costume thumbnail", "type": "select", "default": "texture",
             "options": [{"value": "texture", "label": "Texture thumbnail"},
                         {"value": "3d", "label": "Automatic high-quality 3D"}],
             "help": "Automatically render the SDK costume camera and member-colored template when packing."},
            {"name": "thumbnail_fit_full", "label": "Fit full character", "type": "checkbox", "default": False,
             "help": "Include the whole character. Off keeps the face and upper costume larger."},
            {"name": "thumbnail_size", "label": "Thumbnail size", "type": "number", "default": "256"},
            {"name": "combine_pairs", "label": "Combine Android+iOS pairs", "type": "checkbox",
             "default": True},
        ],
    },
    {
        "id": "costume_thumbnail_replace",
        "label": "Replace existing Mod thumbnail",
        "description": "Create new copies of costume Mod ZIPs with automatic high-quality 3D thumbnails, preserving their models and other settings.",
        "modes": ["single"],
        "run": run_thumbnail_replace,
        "fields": [
            {"name": "in_path", "label": "Input costume Mod ZIP", "type": "path", "required": True,
             "mode": "single", "root": "suit", "help": "An existing costume Mod ZIP; the original remains unchanged."},
            {"name": "out_dir", "label": "Output folder", "type": "dir", "required": True,
             "root": "modded", "help": "New costume ZIP copies are saved here; existing files are never overwritten."},
            {"name": "thumbnail_size", "label": "Thumbnail size", "type": "number", "default": "256", "min": 64, "max": 1024, "step": 1},
            {"name": "thumbnail_fit_full", "label": "Fit full character", "type": "checkbox", "default": False,
             "help": "Include the whole character. Off keeps the face and upper costume larger."},
            {"name": "variant", "label": "Thumbnail costume variant", "type": "select", "default": "auto",
             "options": [{"value": "auto", "label": "Use Mod default variant"},
                         {"value": "primary", "label": "Primary costume"},
                         {"value": "unmasked", "label": "Rina unmasked costume"}]},
        ],
    },
    {
        "id": "costume_transplant",
        "label": "Costume Transplant",
        "description": "Graft a donor costume's body mesh onto a target wearer model.",
        "modes": ["single"],
        "run": run_costume_transplant,
        "fields": [
            {"name": "donor", "label": "Donor (costume) bundle", "type": "path", "required": True,
             "root": "extracted", "game_asset": True},
            {"name": "target", "label": "Target (wearer) bundle", "type": "path", "required": True,
             "root": "extracted", "game_asset": True},
            {"name": "out_dir", "label": "Output folder", "type": "dir", "required": True, "root": "modded"},
            {"name": "suffix", "label": "Filename suffix", "type": "text", "default": "_transplant"},
            # option surface + defaults mirror the desktop tool's GUI (costume_transplant.py run_gui)
            {"name": "preserve_physics",
             "label": "Preserve appendage jiggle physics (collar / tie / wings)",
             "type": "checkbox", "default": True},
            {"name": "restore_collision",
             "label": "Restore body collision for those bones",
             "type": "checkbox", "default": True,
             "help": "Only takes effect when appendage jiggle physics is preserved."},
            {"name": "realign",
             "label": "Realign body bones to the costume's rest pose (fixes offset ribbon/skirt)",
             "type": "checkbox", "default": True},
            {"name": "worldspace",
             "label": "World-space the body mesh (so swinging ribbon/skirt render correctly)",
             "type": "checkbox", "default": True},
            {"name": "fix_nodescaling",
             "label": "Re-anchor NodeScaling to realigned bones (keeps body shaping; "
                      "stops the in-game ribbon dropping to the chest)",
             "type": "checkbox", "default": True},
            {"name": "donor_costume_physics",
             "label": "Use the donor's swing physics for shared costume parts (skirt / "
                      "ribbon) — the bust always stays the wearer's",
             "type": "checkbox", "default": True},
            {"name": "mask_handling",
             "label": "Special handling for masked / board-face models (Rina-chan board): "
                      "auto-detect, protect head + body-shape scaling",
             "type": "checkbox", "default": True},
            {"name": "no_textures",
             "label": "Transplant without the body textures (keep the wearer's own texture; "
                      "only the costume mesh + bones are grafted)",
             "type": "checkbox", "default": False},
            {"name": "scale_swing_physics",
             "label": "Scale swing physics to a body-scaled target (keeps skirt/ribbon/wing/"
                      "tail proportions on the Rina board; no-op on normal targets)",
             "type": "checkbox", "default": True},
            *_match_fields(),
        ],
    },
    {
        "id": "mesh_baker",
        "label": "Mesh Baker",
        "description": "Choose a body part and adjust its size with a percentage. Both sides change together.",
        "modes": ["single", "multi", "batch"],
        "run": run_mesh_baker,
        "fields": [
            *_mesh_io(),
            {"name": "reference_path", "label": "Example model for batch controls", "type": "path",
             "root": "models", "mode": "batch",
             "help": "Choose one model from the batch folder to show the available body parts. Each file is checked again when saving."},
            {"name": "body_parts", "label": "Adjust body parts", "type": "body_parts",
             "depends": ["reference_path"], "options_fn": inspect_body_parts,
             "help": "100% keeps the original size. Thickness controls keep the length and nearby body parts unchanged. Press Save model to write a new model file."},
            {"name": "thigh", "label": "Thigh preset", "type": "select", "default": "",
             "expert": True,
             "options": [
                 {"value": "", "label": "(none)"},
                 {"value": "slim:default", "label": "slim → default"},
                 {"value": "slim:thick", "label": "slim → thick"},
                 {"value": "default:slim", "label": "default → slim"},
                 {"value": "default:thick", "label": "default → thick"},
                 {"value": "thick:slim", "label": "thick → slim"},
                 {"value": "thick:default", "label": "thick → default"},
             ],
             "help": "One-click thigh resize: scales both UpLeg bones with child compensation."},
            {"name": "targets", "label": "Bone transforms", "type": "bone_targets",
             "expert": True,
             "depends": ["reference_path"], "options_fn": inspect_bones,
             "help": "Select or type a bone, then add a transform. Scale is a multiplier; rotation is in degrees; movement uses bone-local units."},
            {"name": "spine_comp", "label": "Spine compensation target", "type": "select",
             "expert": True,
             "default": "spine2",
             "options": [
                 {"value": "spine2", "label": "Spine2 (widens Spine+Spine1)"},
                 {"value": "spine1", "label": "Spine1"},
                 {"value": "both", "label": "Spine1 + Spine2"},
                 {"value": "auto", "label": "Auto"},
             ],
             "help": "Which child bone absorbs the inverse scale for compensated Spine* "
             "targets. Only affects Spine* bakes."},
            {"name": "recompute_normals", "label": "Recompute normals", "type": "checkbox", "default": True, "expert": True},
            {"name": "hierarchical", "label": "Hierarchical skinning", "type": "checkbox", "default": True, "expert": True},
            {"name": "include_hidden", "label": "Include hidden meshes (foot_shadow · Hair · Face)",
             "type": "checkbox", "default": False, "expert": True},
            {"name": "mesh_names", "label": "Only these meshes (advanced)", "type": "textarea",
             "expert": True,
             "default": "",
             "help": "Comma/newline separated mesh names; blank = all skinned, non-hidden meshes."},
        ],
    },
    {
        "id": "iosapk_import",
        "label": "Costume platform conversion",
        "description": "Convert a modified costume body for Android (APK) or iOS using the same costume from the output platform.",
        "modes": ["single", "batch"],
        "run": run_iosapk_import,
        "fields": [
            {"name": "direction", "label": "Conversion direction", "type": "select", "default": "android_to_ios",
             "options": [{"value": "android_to_ios", "label": "Android (APK) → iOS"},
                         {"value": "ios_to_android", "label": "iOS → Android (APK)"}]},
            {"name": "donor", "label": "Modified costume (.unity or ZIP)", "type": "path", "required": True,
             "mode": "single", "root": "modded",
             "help": "Select a Unity bundle or a Mod ZIP containing a costume for the source platform."},
            {"name": "donor_dir", "label": "Folder of modified costumes", "type": "dir", "required": True,
             "mode": "batch", "root": "modded", "default": ""},
            {"name": "base_mode", "label": "Where to find the matching costume", "type": "select", "default": "library",
             "options": [{"value": "library", "label": "Find the same costume in game data"},
                         {"value": "manual", "label": "Choose the original manually"}]},
            {"name": "region", "label": "Game region", "type": "select", "default": "gl",
             "options": [{"value": "gl", "label": "Global (GL)"}, {"value": "jp", "label": "Japan (JP)"}]},
            {"name": "packs_dir", "label": "Game packs folder (optional)", "type": "dir", "root": "sukusta", "default": "",
             "help": "Leave blank to use the configured packs folder. Only packs for the matching costume are read."},
            {"name": "download_missing", "label": "Download any missing packs for the matching costume", "type": "checkbox", "default": False},
            {"name": "target", "label": "Original costume bundle for the output platform", "type": "path",
             "mode": "single", "root": "extracted", "game_asset": True},
            {"name": "target_dir", "label": "Folder of extracted original costumes for the output platform", "type": "dir",
             "mode": "batch", "root": "extracted", "default": ""},
            {"name": "out_dir", "label": "Output folder", "type": "dir", "required": True, "root": "modded"},
            {"name": "prefix", "label": "Filename prefix", "type": "text", "default": "", "mode": "batch"},
            {"name": "suffix", "label": "Filename suffix", "type": "text", "default": "",
             "help": "Leave blank to name the file for the output platform."},
            {"name": "physics_source", "label": "Swing settings for existing bones and colliders", "type": "select", "default": "target",
             "options": [{"value": "target", "label": "Use swing settings from the output platform’s original costume"},
                         {"value": "donor", "label": "Bring over the modified costume’s swing settings"}],
             "help": "Both options keep new objects and physics added by a costume transplant."},
        ],
    },
    {
        "id": "mv_timeline_platform",
        "label": "MV timeline platform conversion",
        "description": "Convert an MV timeline (.unity) or an MV timeline pack (.sifasmv) for Android (APK) or iOS "
                       "using the same 3D MV's original timeline from the output platform.",
        "modes": ["single"],
        "run": run_mv_timeline_platform,
        "fields": [
            {"name": "direction", "label": "Conversion direction", "type": "select", "default": "android_to_ios",
             "options": [{"value": "android_to_ios", "label": "Android (APK) → iOS"},
                         {"value": "ios_to_android", "label": "iOS → Android (APK)"}]},
            {"name": "source", "label": "MV timeline (.unity) or MV timeline pack (.sifasmv)", "type": "path",
             "required": True, "root": "modded",
             "help": "A pack names its own region and 3D MV; the platform it lacks is added."},
            {"name": "region", "label": "Game region", "type": "select", "default": "gl",
             "options": [{"value": "gl", "label": "Global (GL)"}, {"value": "jp", "label": "Japan (JP)"}]},
            {"name": "asset_id", "label": "3D asset ID of the timeline's MV", "type": "text", "default": "",
             "help": "For a .unity timeline: the 3D MV it was made from (MV Studio shows it, e.g. 3D 1012003)."},
            {"name": "download_missing", "label": "Download the original timeline for the output platform if missing",
             "type": "checkbox", "default": False},
            {"name": "out_dir", "label": "Output folder", "type": "dir", "required": True, "root": "modded"},
        ],
    },
    {
        "id": "renamer",
        "label": "Bundle Renamer (by texture)",
        "description": "Copy bundles into a folder, renamed by their ch####_co#### texture name (originals untouched).",
        "modes": ["batch"],
        "run": run_renamer,
        "fields": [
            {"name": "in_dir", "label": "Input folder", "type": "dir", "required": True, "root": "modded",
             "help": "Folder of bundles to rename."},
            {"name": "out_dir", "label": "Output folder", "type": "dir", "required": True, "root": "modded",
             "help": "Renamed copies go here."},
            {"name": "include_costume_id", "label": "Include costume ID", "type": "checkbox", "default": False},
            {"name": "remove_special_chars", "label": "Remove special characters", "type": "checkbox", "default": False},
            {"name": "remove_original_name", "label": "Remove original filename completely",
             "type": "checkbox", "default": False,
             "help": "Name purely from the texture; collisions are auto-numbered so nothing is overwritten."},
            {"name": "filename_length_limit", "label": "Filename length limit", "type": "number", "default": "",
             "help": "Blank = no limit."},
        ],
    },
    {
        "id": "fix_export",
        "label": "Fix Bundle Export (world-space)",
        "description": "Normalize skinned meshes to world space for correct FBX export (in-game rendering unchanged).",
        "modes": ["single", "batch"],
        "run": run_fix_export,
        "fields": [
            *_common_io("_fixed"),
        ],
    },
    {
        "id": "accessory_unclip",
        "label": "Accessory Un-clip",
        "description": "Stop accessories transplanted onto a resized body from sinking in (lifts chest ornaments to match the bust).",
        "modes": ["single"],
        "run": run_accessory_unclip,
        "fields": [
            _in_single(), _out_dir(),
            {"name": "suffix", "label": "Filename suffix", "type": "text", "default": "_unclip"},
            {"name": "strength", "label": "Lift strength", "type": "number", "default": "1.0",
             "help": "1.0 = match the bust exactly."},
            {"name": "overlap", "label": "Min bust overlap", "type": "number", "default": "0.15",
             "help": "Only lift parts overlapping the bust by at least this fraction."},
            {"name": "close_gaps", "label": "Also pull in when shrunk", "type": "checkbox", "default": False},
            {"name": "anchors", "label": "Force anchors (optional)", "type": "text", "default": "",
             "help": "Comma-separated bone names to force; blank = auto-detect."},
        ],
    },
    {
        "id": "skin_tone",
        "label": "Skin Tone Changer",
        "description": "Recolour a body/hand texture image from one official skin-tone class to another (works on PNG images, not bundles).",
        "modes": ["single", "batch"],
        "run": run_skintone,
        "fields": [
            {"name": "in_path", "label": "Input image", "type": "path", "required": True,
             "mode": "single", "root": "modded", "help": "A texture PNG/JPG (not a bundle)."},
            {"name": "in_dir", "label": "Input folder", "type": "dir", "required": True,
             "mode": "batch", "root": "modded"},
            _out_dir(),
            {"name": "suffix", "label": "Filename suffix", "type": "text", "default": "_tone"},
            {"name": "src", "label": "From tone", "type": "select", "options": SRC_TONES, "default": "auto",
             "help": "auto = detect from the image."},
            {"name": "dst", "label": "To tone", "type": "select", "options": TONES, "default": "bright"},
            {"name": "skin_only", "label": "Skin only (keep costume colours)", "type": "checkbox", "default": False},
            {"name": "strength", "label": "Strength (0–1)", "type": "number", "default": "1.0"},
            {"name": "recursive", "label": "Recurse subfolders", "type": "checkbox", "default": True, "mode": "batch"},
        ],
    },
    {
        "id": "costume_recolour",
        "label": "Costume Recolour (irochi)",
        "description": "Apply a colour-variant (irochi) texture bundle onto its base costume "
                       "model, so the model shows the alt colour (the _cN textures are a "
                       "separate texture-only bundle in SIFAS).",
        "modes": ["single", "batch"],
        "run": run_costume_recolour,
        "fields": [
            {"name": "base", "label": "Base costume model bundle", "type": "path", "required": True,
             "mode": "single", "root": "extracted",
             "help": "The full model bundle (has the mesh + base textures chXXXX_coYYYY_body/head)."},
            {"name": "variant", "label": "Colour-variant texture bundle (irochi)", "type": "path",
             "required": True, "mode": "single", "root": "extracted",
             "help": "The texture-only bundle with the _cN textures (chXXXX_coYYYY_body_c1 …). "
                     "Must be the SAME costume as the base."},
            {"name": "in_dir", "label": "Folder of decrypted bundles", "type": "dir", "required": True,
             "mode": "batch", "root": "extracted",
             "help": "Auto-pairs every texture-only colour variant (_cN) with its complete model "
                     "by the chXXXX_coYYYY code INSIDE the bundles and composites them all — no "
                     "need to pick pairs. Just decrypt a costume pair (or a whole batch) into a "
                     "folder and point here."},
            _out_dir(),
            {"name": "suffix", "label": "Filename suffix", "type": "text", "default": "_recolour",
             "mode": "single"},
        ],
    },
    {
        "id": "costume_part_transplant",
        "label": "Costume Part Transplant",
        "description": "Move ONE costume part (wings / tail / cape) from a donor model onto a target wearer.",
        "modes": ["single"],
        "run": run_costume_part_transplant,
        "fields": [
            {"name": "donor", "label": "Donor bundle (has the part)", "type": "path", "required": True,
             "root": "extracted"},
            {"name": "target", "label": "Target bundle (wearer)", "type": "path", "required": True,
             "root": "extracted"},
            _out_dir(),
            {"name": "suffix", "label": "Filename suffix", "type": "text", "default": "_part"},
            {"name": "part_root", "label": "Part root bone", "type": "dynamic_select",
             "depends": ["donor"], "options_fn": part_root_options,
             "blank_label": "(auto — biggest part)",
             "help": "Pick a part from the donor bundle (press Load to read its parts). "
                     "Blank / auto = the biggest costume-specific part."},
            _uv_placement_field("same_position"),
            {"name": "preserve_physics", "label": "Preserve part physics", "type": "checkbox", "default": True},
            {"name": "restore_collision", "label": "Restore collision", "type": "checkbox", "default": True},
            {"name": "worldspace", "label": "World-space the body mesh (so swinging parts render correctly)",
             "type": "checkbox", "default": True},
            {"name": "fix_nodescaling", "label": "Re-anchor NodeScaling (keep the wearer's body shaping)",
             "type": "checkbox", "default": True},
            *_match_fields(),
        ],
    },
    {
        "id": "lower_body_swap",
        "label": "Lower Body Swap",
        "description": "Graft a good lower body from a donor onto a target that has deleted hip/thigh skin (the 'detached thighs' fix).",
        "modes": ["single", "batch"],
        "run": run_lower_body_swap,
        "fields": [
            {"name": "donor", "label": "Donor bundle (good lower body)", "type": "path", "required": True,
             "root": "extracted"},
            {"name": "target", "label": "Target bundle (to fix)", "type": "path", "required": True,
             "mode": "single", "root": "extracted"},
            {"name": "in_dir", "label": "Target folder", "type": "dir", "required": True,
             "mode": "batch", "root": "extracted"},
            _out_dir(),
            {"name": "suffix", "label": "Filename suffix", "type": "text", "default": "_lower"},
            {"name": "cut", "label": "Cut preset", "type": "select",
             "options": [
                 {"value": "hip_fix", "label": "Fix detached thighs (hip/crotch) — recommended"},
                 {"value": "above_thigh", "label": "Thigh & up (keep calf/shoes)"},
                 {"value": "calf_part", "label": "Calf part & up"},
                 {"value": "from_calf", "label": "From calf & up (keep feet)"},
                 {"value": "whole", "label": "Whole lower body"},
                 {"value": "custom", "label": "Custom range (use Cut low/high Y below)"},
             ], "default": "hip_fix",
             "help": "Named band presets, like the desktop tool. 'Custom' uses the Cut "
                     "low/high Y + Region fields below. Y guide: ankle .11 · calf .30 · "
                     "knee .50 · thigh .67 · crotch .85 · belly .92 · waist 1.05."},
            {"name": "region", "label": "Region (custom only)", "type": "select",
             "options": ["lower", "lower_belly", "central"], "default": "lower",
             "help": "Which bones may be replaced (used when Cut preset = Custom). 'lower' "
                     "keeps the target's torso; 'lower_belly'/'central' reach up into the belly."},
            {"name": "cut_low", "label": "Cut low Y (custom)", "type": "number", "default": "",
             "help": "Used when Cut preset = Custom. World-space Y of the lower cut; blank = floor. e.g. 0.50 = knee."},
            {"name": "cut_high", "label": "Cut high Y (custom)", "type": "number", "default": "",
             "help": "Used when Cut preset = Custom. Blank = no upper limit. e.g. 0.96 = just below waist."},
            {"name": "exclude_accessories", "label": "Exclude donor accessories", "type": "checkbox", "default": True,
             "help": "Keep only the donor's main body component (drops a thigh dagger, garter rings). "
                     "Turn OFF if the donor's hips/thighs are a SEPARATE mesh piece and got left out "
                     "(a cause of 'nothing to graft')."},
            _uv_placement_field("atlas"),
            {"name": "open_cap", "label": "Open skirt cap lift (0 = off)", "type": "number", "default": "0",
             "help": "Lift the open cap to close gaps above a shorter lower body. "
                     "Open caps require a new texture atlas. Use 0 for a flat cap."},
            {"name": "open_cap_edge", "label": "Cap edge lift — all sides", "type": "number", "default": "0",
             "help": "Raise the cap's rim on every side (used together with the lift above)."},
            {"name": "cap_edge_front", "label": "Cap edge — front (blank = all)", "type": "number", "default": ""},
            {"name": "cap_edge_back", "label": "Cap edge — back (blank = all)", "type": "number", "default": ""},
            {"name": "cap_edge_left", "label": "Cap edge — left (blank = all)", "type": "number", "default": ""},
            {"name": "cap_edge_right", "label": "Cap edge — right (blank = all)", "type": "number", "default": ""},
            {"name": "merge_rim", "label": "Merge rim map too", "type": "checkbox", "default": True},
            {"name": "mipmaps", "label": "Generate mipmaps", "type": "checkbox", "default": True},
            {"name": "dry_run", "label": "Dry run (no write)", "type": "checkbox", "default": False,
             "help": "Report the drop/take triangle counts without writing — use to diagnose 'nothing to graft'."},
            *_match_fields(),
        ],
    },
]


def _enable_multi(tools):
    """Give every tool that accepts a single-file input a 'multi' (multi-select)
    mode as well, without touching each tool: insert 'multi' after 'single' and a
    matching in_paths picker right after the in_path field. The server runs each
    selected file through the tool's own single path (see common.run_multi)."""
    for t in tools:
        modes = t.get("modes")
        fields = t.get("fields", [])
        idx = next((k for k, f in enumerate(fields) if f.get("name") == "in_path"), None)
        if not modes or "single" not in modes or "multi" in modes or idx is None:
            continue
        i = modes.index("single")
        t["modes"] = modes[:i + 1] + ["multi"] + modes[i + 1:]
        fields.insert(idx + 1, _in_multi(root=fields[idx].get("root", "extracted")))
    return tools


_enable_multi(TOOLS)

_BY_ID = {t["id"]: t for t in TOOLS}


def get_tool(tool_id):
    return _BY_ID.get(tool_id)


def public_tools(lang=None):
    """The registry without the (non-serialisable) run callables.

    Display text (tool ``label``/``description`` and each field's
    ``label``/``help``) is translated into *lang*; English is the fallback.
    Field ``options`` are left untranslated because their values double as the
    identifiers the server dispatches on.
    """
    out = []
    for t in TOOLS:
        tool = {}
        for k, v in t.items():
            if k == "run":
                continue
            if k in ("label", "description"):
                tool[k] = i18n.tr(v, lang=lang)
            elif k == "fields":
                tool[k] = [_translate_field(f, lang) for f in v]
            else:
                tool[k] = v
        out.append(tool)
    return out


def _translate_field(field, lang):
    f = dict(field)
    # `options_fn` is a runtime callable (dynamic_select provider); it is served
    # via /api/options, never serialised into the tool list.
    f.pop("options_fn", None)
    if "label" in f:
        f["label"] = i18n.tr(f["label"], lang=lang)
    if "help" in f:
        f["help"] = i18n.tr(f["help"], lang=lang)
    # Options given as {value, label} dicts carry the dispatch identifier in
    # `value`, so their `label` is display-only and safe to translate. Plain
    # string options are left as-is (the string IS the dispatch identifier).
    if isinstance(f.get("options"), list):
        f["options"] = [
            {**o, **{key: i18n.tr(o[key], lang=lang) for key in ("label", "help") if key in o}}
            if isinstance(o, dict) and "label" in o else o
            for o in f["options"]
        ]
    return f
