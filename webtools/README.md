# webtools — local WebUI for the SIFAS modding tools

A small browser UI that wraps the existing modding scripts, so you can run them
from your phone or PC with clicks instead of text menus. It runs a tiny local
web server on your own device and opens in your browser — nothing is uploaded
anywhere.

## What it does

| Tool | Wraps |
|------|-------|
| Breast Physics (Dyna) | `sifas_breast_tuner.py` swing-bone physics |
| Breast Size (LiveCore) | `sifas_breast_tuner.py` scale editing |
| Skirt Length | `skirt_length_changer.py` |
| Texture Importer | replace Texture2D images from a folder |
| 3D model | inspect costume geometry and textures with touch rotation, zoom and camera presets |
| Texture previews | view one representative texture image per costume file |
| Mesh Baker | bake scale, rotation and movement into model vertices |

Each tool runs in **Single file** or **Batch folder** mode, shows a live log and
progress bar, and can be cancelled mid-run.

The main sections are **Asset editing tools** and **3D model**. **Texture
previews** is an item in the tools list. In the Android and macOS apps the native
navigation selects these sections in one retained page, so switching sections
keeps the loaded model, edits, camera, tool form and texture-preview results.
The duplicate web header is hidden in the apps; their global language setting
controls the interface. A standalone browser retains the two section buttons
and its language picker. Existing `#gallery` links open the texture-preview tool.

## Requirements

- Python 3.11+ (already bundled in the Elichika apps)
- `UnityPy` (the tools install this on first run)
- `numpy` — needed for the **3D model** viewer and mesh editing
- `Pillow` — needed for model textures, **Texture Importer** and thumbnails
  - Termux: `pkg install python-pillow`
  - Desktop: `pip install Pillow`

No web framework is required — the server is built on Python's standard library.

### SIFAC sources in 3D MV

Set `SIFAC_TOOLS_DIR` to the `tools` folder of the Noesis decoder checkout. Start WebUI from that environment. Open a stage `.pac` in 3D MV, select a named motion in MV Assets, and use **Add event at playhead** to place it on the stage track. The editor saves a verified local reference to the PAC. [Noesis decoder](https://github.com/tagundo/noesis-llsifac/tree/2a26ecacfea9082a6e17dad010c953101ced6a58)

For a standalone project, import a `.bscam` using the SIFAC camera asset type. The start frame can be set explicitly, and the camera can stop at the soundtrack's end while retaining its source frame rate. The performer panel also accepts an original hand-prop `.bmarc` with its adjacent `.btx` textures, attached to the selected bone.

To use the source choreography with a rigged SIFAS performer, choose **Import SIFAC dance** and select the motion `.bmarc` and the original SIFAC actor's rest model. A rest model can be a `.bmarc` or a character `.pac` with one model in its `model.pac`. Set the same source start frame for the camera and the dance when their source timing matches.

For a PS4 stage, import the untrimmed source soundtrack and choose **SIFAC stage timeline** in MV Assets. With **Use original score timing** selected, open the stage `.btlb` and then the matching channel 1 song score `.scd` or `score.pac`. The editor uses the score's audio lead and tempo to schedule the ordinary stage cue track. Supported material motion and laser geometry play on that clock. Additional commands remain visible in the source timeline with their original data. The source cue selector also lets you place supported motions manually.

## Run it

From the repo root:

```bash
python -m webtools
```

Then open the printed URL (default `http://127.0.0.1:8770/`). On desktop a
browser opens automatically.

Options:

```
--host 0.0.0.0     expose on your LAN (default 127.0.0.1, loopback only)
--port 8770        change the port
--no-browser       don't auto-open a browser
```

### Termux tip (one-tap launch)

Install **Termux:Widget**, then create `~/.shortcuts/SIFAS WebUI`:

```bash
#!/data/data/com.termux/files/usr/bin/bash
cd ~/SIFAS-MODDING-HELPING-TOOLS && python -m webtools --no-browser
```

The home-screen widget then starts the server with one tap; open the URL in your
browser.

## Where files live

The file browser is limited to your sukusta library and home folder:

- `extracted` — `~/sukusta/extracted` (Termux: `~/storage/downloads/sukusta/extracted`)
- `models` — `extracted/3d_model`, the asset extractor's model output; Mesh Baker
  opens here by default, falling back to `extracted` for older libraries
- `modded` — `~/sukusta/modded`
- override the base with the `SUKUSTA_DIR` environment variable

Game assets loaded for the viewer are derived files. New models are written to
`cache/viewer/game-models` under the same library; motions and decoded motion
audio use `cache/viewer/game-motions`. They are kept outside `extracted`, which
contains the source bundles used by editing tools. Automatic recursive source
scans skip only the old `extracted/game-models` and `extracted/game-motions`
cache trees. A file you explicitly select remains usable, including a file in
an old cache or an unrelated user folder with the same name.

Existing cache files are never moved or deleted by this change. A legacy entry
is reused only when its current source/selection receipt and file hashes pass
validation. Otherwise load the asset again to derive a fresh cache entry; do
not copy whole legacy cache directories into `extracted` or the new cache.

For **Costume Mod Packer**, select Rina's masked and unmasked bundles together
in **Selected files**, or put both in one **Batch folder**. They produce one
installer with its unmasked companion. Content and validated cache receipts
identify the costume and variant; renaming files does not establish a pair.
Missing or ambiguous companions and different native platforms are reported
before packing. A Unity `NoTarget` export must be exported again with its
native Android or iOS platform preserved before it can be packaged for the game.

## Editor navigation

The browser and Android use **Tools** and **3D model** tabs. **Texture previews**
is an entry in the Tools list, beside Texture Importer; its folder and thumbnails
remain available when switching tools. On macOS, the native sidebar provides
**Asset editing tools** and **3D model** instead of duplicating those controls in
the web header. Both native destinations share the same model session.

Every tool with **Selected files** can add several files from one picker.
Checkbox selections survive folder navigation until **Add selected files**;
Cancel leaves the existing input list unchanged. The native Mac file panel also
allows multiple selection. Inputs still have individual Remove controls.

The model file summary shows the first filename and total count. Its full list
opens over the viewer without adding a toolbar row. Compact file/workspace
buttons also show the count. Motion filenames live under **Pose and motion**,
where individual imported sources can be removed.

**Automatic high-quality 3D** thumbnails are available in both **Costume Mod
Packer** and the viewer's **Save mod ZIP** flow. An independent renderer uses
the SDK orthographic camera, source rest pose, member colors and PSD layers;
the costume is composited above Gradient. It uses the existing SIFAS materials
and high-quality renderer without changing the live camera, pose or physics.
Blender and Photoshop are reference sources only. Main costume textures must
decode successfully, and the render receipt binds source bytes, edits, target
member, variant, size, template and quality before packaging.

**Replace existing Mod thumbnail** applies the same renderer to an existing
costume Mod ZIP. Single and Selected files modes produce new copies, preserving
models, settings and other assets. Literal legacy installers and validated
scene-role packages are supported; the active thumbnail reference is updated
for the chosen/default costume variant.

Game asset pickers initially use Japan for a Japanese app language and Global
for the other app languages. An explicit region choice is retained when the
picker opens again; the server's game-data locale does not override this choice.

## Notes

- Asset processing uses the **same** functions as the command-line tools.
  Automatic 3D thumbnails are rendered by the app before those packaging calls.
- If a texture thumbnail can't be decoded (some Termux/ARM codec builds), the
  gallery just shows a "no preview" placeholder — it never crashes the server.

## Mesh Baker

1. Choose an input model and an output folder.
2. Choose a body-part button, such as **Waist thickness**, **Upper arm thickness**,
   or **Head size**, then adjust its slider. Only the chosen part's controls are
   shown; percentage badges keep the other edits visible. 100% is the original
   size, and both sides change together. The −5% / +5% buttons and Reset offer
   simple adjustments.
3. Press **Save model** in the bottom bar to save a new model. Press **View saved
   model** in the result panel to inspect that exact output in the 3D viewer.

The tool reads the chosen model to enable supported body parts and resolves the
same parts separately for each file in a batch. Thickness keeps limb length and
neighboring sizes; hands, feet and head use overall size. Clothing attached to
these parts can also change. For a batch folder, choose one example model to
enable the controls. Input choices and edits survive mode and language changes.

**Expert options** contains individual bone rows with X/Y/Z scale, rotation and
movement, thigh body-type presets, mesh filters and filename settings. Raw target
specifications are supported by the API and CLI; the browser does not require or
display their syntax. The preview opens an input or saved file; save new edits
before viewing their result.

## 3D model

### Workspace panels, motions and mesh tools

**Panel settings** in the file actions selects visible editing panels and moves
them up or down. All panels start visible; **Pose and motion** starts folded.
The same settings button is available in the asset tool list and Server content.
Visibility and order are saved on this browser/device and restored after a
restart. Hidden panels retain their editing values.

**Pose and motion** contains **Add custom motion** and **Load game motion**.
The game picker uses the installed region's catalog relationships for home/idle,
click, member voice, MV, and dated/login actions. Availability dates are shown
when the catalog supplies them; login actions include their bonus type. Missing
packs can be downloaded with the existing game asset connection. Adding a clip
retains the current body edits and camera. MV selection follows the original
formation's performer binding and imports its dance together with authored
mouth/eye tracks and the target character's original facial pose banks. Solo
songs have their own filter, and page controls expose the complete catalog.
**Load linked game voice or music** decodes the catalog's original ACB/AWB cues
locally and follows the authored timing, play, pause and seek. A local audio file
can also be selected under **Accompanying voice or music**.
Imported motion sources have their own bounded library. Opening another model
retains that library and binds its clips to the new model; incompatible tracks
are still reported. **Clear imported motions** removes the added sources.
With accompanying audio enabled, continuous audio playback supplies the motion
clock. Explicit seeking and looping still reposition both, while render delays
do not repeatedly rewind the sound. Original decode sample rates are preserved.

**Gaze** in the expression panel can follow the motion, look at the preview
camera, look forward or use horizontal/vertical direction controls. It blends
the character's original eye poses independently of eyelids and mouth. Authored
camera targets use the preview camera. Audience positions and other performers
that are absent from a single-character preview are reported as unavailable.

**Physics preview** offers **Original game calculation** and **Additional
clipping correction** as separate modes. The original mode ports SIFAS 3.12's
single and grouped SwingBone jobs, four collision routines, initialization,
rotation constraints and conditional skirt correction. The preview follows the
display refresh rate by default; select 30 FPS for the normal game cadence or
60 FPS for maximum game quality. Animation and physics sample
together, with one original update per accepted frame and no catch-up substeps.
Pausing freezes the physical result; seeking starts new dynamic history while
retaining the model's authored rest pose.
SwingBone and SwingCollider are enabled on newly opened supported models.
Restoring an inspection preserves an explicit choice to disable either one.

The screen selector uses the selected imported game's motion category, or an
explicit Home/member or MV override. MV also uses the game's selected quality,
verified costume-specific `skirtsafe_disable`, and song-specific
`safe_swing_bone` setting. Game imports obtain those settings from the matching
master data. A manual file has no inferred costume/song identity; missing
settings are shown and require an explicit choice before that MV profile runs.

The additional mode retains the separate mesh/triangle contact correction. It
can reduce clipping while deliberately changing the original motion. Original
mode does not add those repairs or promise zero penetration for every mesh.
Both modes are previews: exports change the original Unity component fields,
not the simulated pose. The port does not reproduce Unity's whole animation,
rendering or OS scheduler. Numeric reference coverage and float-rounding limits
are recorded in `tests/fixtures/game_physics_native_provenance.md`.

**Bone and collider editing** in Pose and motion lists every supported source
SwingBone and SwingCollider, with type, body-region and name filters. Edit bone
stiffness, drag and rotation limits, or collider radius and XYZ offsets.
**Breast dynamics** retains the original tuner's presets and can automatically
set rotation limits from the closest breast-size reference tier. Each size
change starts from the same manual baseline, so the limits do not accumulate.
Turning automatic limits off restores that manual baseline. Collider
recommendations restore each component's own source values. Saving writes the
edited Unity fields, rather than baking simulated bone motion.

**Character outline** includes verified separate face meshes such as the jaw.
The detailed editor paints individual vertices in 3D or edits an exact vertex's
width, with a brush cursor, edited-vertex markers and Undo/Redo. Sparse local
widths are applied before the whole-mesh percentage; vertices whose original
width was zero can also be enlarged. Save writes original vertex-color red
values into new model/face copies and preserves other color channels and
textures. Paired variants accept local edits only when vertex correspondence
is verified. Automatically added face positions and skin weights remain
protected even when their outline can be saved.

**Mesh deleter** shows the source texture and UV triangles for the selected
material/submesh. Paint the faces to
remove, erase or undo the selection, then save a new copy. It removes triangle
indices while retaining vertex identities, skin channels and morph data.
Both mesh tools support 1–16× texture zoom, wheel/pinch zoom, panning and Fit.
Connected selection follows shared face edges in the current material, from a
UV/3D click or an existing selection. Optional seam joining verifies matching
positions and skin weights. This selects topology islands, not anatomical parts.
**Mesh modify** selects vertices by UV painting or index and edits their local
XYZ positions and skin weights. Weight tools include set/add/subtract, neighbor
smoothing, transfer between bones, bone locks, and normalized four-bone
influences. Saving from either mesh panel includes current body and physics
edits. Original files are preserved. Save pending mesh edits before adding a
motion or starting a transplant. Use individual bundles for multi-model
platform/Rina archives; mesh edits do not infer vertex correspondence between
different models.

**Costume transplant**, **Costume part transplant**, and **Lower body
replacement** operate on the displayed wearer and a separately selected donor.
Load the donor from a bundle/ZIP or the game asset picker; its own preview and
available part roots appear in the panel. Lower-body replacement shows the two
cut planes and lets you choose the band and anatomical region. The existing
Unity graft tools run on copies that include the wearer's current body and
physics edits, and successful results open in the main viewer. Donor and wearer
must use the same Unity platform. Transplants currently accept single-model
bundles/ZIPs; paired platform or Rina ZIPs require editing individual bundles.
New grafts retain unweighted endpoint dependencies, typed physics references
and separate LOD manager indices. Older graft files that already lost endpoint
bones need to be transplanted again from the original donor for exact recovery.
Part transplantation lists the donor's complete bone hierarchy and supports
multiple bones with child selection enabled by default. Alternatively, select
faces directly on its 3D model or texture/UV preview. Green faces form one
source-bound transplant selection across materials within the selected
renderer. UV overlaps select every matching face; the 3D brush selects visible
surfaces. Selection Undo/Redo is separate from undoing a completed transplant.

### Model viewer controls

Open the **3D model** tab, choose a Unity costume file or costume ZIP from
`models`, `modded` or `suit`, and press **Open model**. Extensionless UnityFS
members in costume ZIPs are supported. ZIP contents are read into a bounded
temporary folder which is removed after conversion.
The viewer keeps the original files unchanged. On Android the editing tabs
prepare their local tools automatically; the game server can remain stopped.

In an Elichika installation, **Load from game assets** opens a character and
costume picker using the same game catalogs as **Server content → Asset
extraction/decryption**. It reuses downloaded packs and metapacks, optionally
downloads missing data, and opens a separate extracted copy directly in the
viewer. Colour costumes follow their exact game attachment; Rina's unmasked
variant is offered when the selected costume provides one.

**Costume Transplant** offers the same picker beside its **Donor (costume)** and
**Target (wearer)** inputs. Choose the game region, character, costume, Rina
variant and Android or iOS platform to fill that input with one extracted body
bundle. Each button updates its own field while retaining the other input and
the current 3D preview. The last successfully selected platform becomes the
next picker's default; each input can still use the regular file picker. Packs
and databases are read as sources, and transplantation starts only when you
press the tool's Run button.

**Body and outfit** has a Node Scaling **Hip size** (`HipsSize`, not the parent
`Hips`) card and Mesh Baker **Thigh thickness** and **Waist thickness** cards.
100% restores the loaded shape. Thickness changes the local Y/Z cross-section
and keeps the bone's original local X length; it does not add a height control.
The thigh cards compensate their child bones, and the waist card compensates
at `Spine2`, preserving the upper chest, shoulders and head. The shorter
**Detail body parts** list excludes these dedicated controls; individual fingers,
toes and other bones remain searchable under **All bones** in advanced editing.

Child compensation can also be useful for Node Scaling, but the current Node
exporter does not write it. Uniform or suitably aligned scaling can be expressed
with compensating child position/scale endpoints; rotated nonuniform transforms
can require shear, and game motion may overwrite either endpoint. Use the
supported Mesh Baker compensation when descendants must retain their shape.
The size, breast and skirt Node controls keep their ordinary inheritance.

**Accessory Un-clip** in **Body and outfit** moves detected ornament anchors
onto the scaled body regions defined by the original costume. Enable it after
adjusting the body, check the affected-anchor count, then use the usual edited
copy, Mod ZIP or game-install action. **Advanced options** exposes strength,
minimum overlap and closing gaps after shrinking. Ambiguous skin or unsupported
bindings report a reason and require disabling this option before saving.
Preview and export calculate the correction from the session's preserved source
for Node Scaling and Mesh Baker; paired platforms and Rina variants use their
own original geometry. For further edits, use the saved recipe or **Edit from
original**. Opening an already corrected bundle as a fresh original cannot
identify corrections previously applied outside that recipe.

**Automatically add the original face** is on by default. The viewer identifies
the character from the selected Unity data and validated costume metadata,
searches same-character originals in the local library, and can reuse or
download their original facial packs using Elichika's asset database. Only
missing Face/Eyes parts are added; the mod's body and hair stay selected.
Downloads are bounded and cached. If a facial source cannot be obtained, the
costume remains visible with a warning. Disable this option to inspect the
selected files alone. Standalone installations can use local originals; online
lookup also needs Elichika's asset database and bundled asset extractor.
This lookup uses the costume's character, across the installed GL/JP and
Android/iOS catalogs; it is not limited to one member. Users do not need to
select or upload facial files. Existing game downloads are reused before CDN
downloads, and subsequent previews reuse the private cache.
The face that the body's own BodyPartManager names is preferred: the selected
game costume's own face (an installed costume's private face), a cached
original, a face saved next to the body file, and the bundled extractor's
output in a library folder are used at once. Extractor output is a file with
the extractor's own name (`chNNNN_facedynamic.unity` or `chNNNN_face.unity`) at
the top of a library folder or in its `3d_model` or `extracted/3d_model`
folder, or any member model in one of those `3d_model` folders that the
folder's `_extract_manifest.csv` lists with its size, or whose size is that of
one of the character's catalog faces. A library made by the extractor therefore
needs no download when it holds that face. The trade-off: an edited copy saved
there under such a name, or with the stock size, is trusted as the original,
as in earlier versions. The face found anywhere else in the library can be an
edited copy of a stock face with the same Unity names, so the catalog's own
copy (a local pack first) is tried first; after the first answer from the
asset server (or none), the library face is used.
Otherwise the earlier order is kept: local faces, then catalog downloads in
the earlier order, each with the whole face time while no other face of the
character is at hand (the selected game costume's own faces, when not local,
are downloaded first and always measured as below, so they cannot hold up the
earlier order). Once one is, a further download is made only if it may
still be the named face, skipping the default costume's body and another
region's copy of an original already checked. It is measured for a second and
continues only while its rate brings it in 3 seconds before the face time
ends; one that has sent nothing in that second, is too slow or meets an asset
server that does not answer ends these downloads, and the face at hand (the
earlier order's choice) is used. A download that keeps that pace but turns out
not to be the named face still costs its time. Each pack is requested at most
once per preview. An original the viewer downloaded keeps
the place of a download in later previews of a body that names its face, and
one downloaded without being used keeps that place for every body until it is
used, so the face cache does not change which face is chosen.
Face, Mouth and Eye outlines
are editable only with the face the body names. Another face of the same character is shown as a fallback, and its
face meshes are listed as not editable. To reopen a copied body alone, copy
the face saved beside it as well; Game assets also finds an installed
costume's private face.
Original LZMA-compressed facial bundles are decoded with bounded memory; manual
repacking is unnecessary and the source files remain unchanged.

- Drag to rotate, pinch/scroll to zoom, or use two fingers to pan.
- **Front**, **Back**, side views and **Fit model** reset the camera.
- Pose, quality and camera controls sit along the viewport edges. The centre
  remains available for rotating, zooming and moving the model.
- The regular tablet layout keeps the model beside a bounded editing panel;
  taller viewports give a standing character more visible space. **Expand view**
  fills the page with the viewport. **Full screen** also hides the Android app
  chrome and system bars, or uses browser fullscreen when available. Exit with
  the viewport control, Escape or Android Back. Changing view size preserves
  the current pose, edits and camera.
- In the single-column layout, the model scrolls with the page so the editor
  can use the screen below the header. Scrolling does not resize the model or
  change the camera. Wider layouts keep the independent model column visible.
- **Breast size**, **Skirt scale** and **Common adjustments** can be collapsed
  independently. Collapsing a section keeps its selected profile, selected bone,
  saved-setting choices and edited values.
- **Node Scaling** and **Mesh Baker** share the same viewport but have separate
  editing sections. The node section contains breast/skirt controls and its
  recommended bones; the mesh section starts with bones whose scale is animated
  in the audited MV clips. Switching sections changes the available controls,
  not existing edits. Advanced selection can show all bones and choose either
  storage method explicitly. These recommendations cover observed clips, not
  every song or every original-game animation.
- **Thigh thickness** also offers the existing tool's six explicit
  **slim / standard / thick** source-to-target conversions. Choose the original
  and target body types; the app does not guess the costume's source type.
  These profiles retain their exact, unequal width/depth factors and preserve
  bone length with child compensation. Profiles and the uniform percentage are
  alternative adjustments of the same axes: the last applied choice replaces
  the other, always from the loaded original shape. Repeated Apply does not
  compound changes. Choosing no conversion leaves existing edits intact;
  **Undo this size adjustment** explicitly resets those axes.
- **Basic pose** shows the model's authored pose; **Posed view** switches to the
  verified original suit-preview pose. Both buttons pause at the first frame
  and preserve body adjustments, saved-setting choices and individual edits.
  The verified common suit-preview motion is included with the app and works
  offline without selecting a motion file. Posed view stays disabled for
  incompatible skeletons rather than applying partially bound tracks.
- **Panel settings**, beside the costume file actions, lets you hide/show panels
  and move them up or down. Body cards move within their own editing tool. All
  panels are shown by default; visibility and order are saved on this device
  across restarts. The asset tool list and Server content have the same settings
  button. Restore defaults makes every panel available again.
- **Pose and motion**, **Body and outfit**, and **Facial expression** are separate
  collapsible panels. Pose and motion starts collapsed. Closing one preserves
  its values and leaves the other panels usable. **Pose and motion** selects
  available clips, plays/pauses or seeks them. **Add custom motion**, inside
  this panel, selects another Unity
  animation bundle. Same-character local eye-animation companions can also be
  discovered within the bounded trusted library search.
- The verified **SIFAS costume preview** starts at its first frame, paused; press
  Play for the original motion. **Saved pose** selects the model's authored
  placement. The shared preview motion does not change the costume's character.
- **Breast size** selects the breast tool's exact reference profiles, including
  its irregular smaller profiles. Each choice sets all three local scale axes;
  it does not interpolate a percentage or infer a physical cup size. **No extra
  edits** uses the authored shape plus whichever saved corrections are enabled.
  Undo clears this section's scale edits while respecting the saved-setting
  toggles. Choosing a profile clears earlier manual scale edits to `BreastSize`,
  while keeping its placement and rotation. Custom XYZ editing remains available
  under **Individual bones**.
- Node Scaling's breast, hip and skirt cards initially collapse when every
  controlled current XYZ scale is exactly `1 / 1 / 1`. Non-unit or unavailable
  values stay open. Your fold choices remain during editing; opening another
  model or restoring a recipe sets these initial folds from its actual values.
- **Minimize model**, beside the expanded/full-screen controls, gives the
  editing panel more room without unloading the model. Tall windows keep a
  horizontal **Show model** bar; wide windows keep a narrow restore rail.
  Animation drawing pauses at its current time while hidden. Restoring keeps
  the camera, body values, selection and playback choice, without fitting the
  model again. Body editing and saving remain available while minimized.
- **Height** shows the file's original settings for reference. A natural stature
  formula has not been verified, so there is no extra height slider or vertical
  stretching. The original model and head corrections remain intact. `Move` is
  labelled **Whole model** in advanced editing, rather than presented as a human
  height parameter.
- **Skirt scale** shows the actual local factor stored in the file and the
  current editing value. A file with `0.85` corrections starts at `0.85`.
  **Apply** assigns the entered absolute XYZ factor to each identified skirt
  root, matching the skirt tool; it does not multiply the existing corrections.
  Different per-bone or per-axis values remain distinct in the expanded table.
  Undo clears skirt scale edits, including manual root-scale overrides, without
  changing saved-setting toggles or manual position/rotation edits.
- **File values** are immutable stored NodeScaling endpoints, or explicitly
  labelled authored fallbacks when no saved entry exists. Switching a correction
  off changes **Current editing values**, not the file readout. Conflicting and
  unsupported records are labelled rather than replaced by an apparent file value.
- Saved body and outfit settings are applied by default:
  supported LiveCore scale, position and rotation records cover every exported
  target, including skirt bones. Part groups let you include or exclude settings
  without editing raw bone data; the global checkbox shows the authored shape.
  Saved values are absolute local endpoints, so repeated pose changes do not
  multiply them again. Conflicting or unsupported entries are reported.
  **Individual bones** uses absolute local factors, positions and Unity Euler
  angles. Only explicitly edited axes are pinned; untouched axes inherit the
  active settings and pose. Entering an axis value pins it even when it equals
  the file value. Reset clears those pins. Static editing fields do not animate;
  separate read-only rows show the current pose when it differs. Local X/Y/Z
  do not necessarily correspond to model width, height and depth.
- **Child inverse compensation** is an optional, per-bone switch in advanced
  editing. It cancels the extra inherited scale at the selected descendant
  frames, following Mesh Baker's full-frame compensation; it does not undo
  imported NodeScaling or cancel the parent's translation and rotation. The
  active baseline supplies the ratio for absolute scale edits. Targets can be
  immediate children or the available spine boundaries, with the actual target
  list and any unavailable reason shown beside the control. Child edits remain
  independent. Disabling the switch restores ordinary hierarchy propagation
  without deleting manual values. Undoing the selected bone, or resetting the
  preview, clears the corresponding compensation settings. Automatic affine
  corrections are reported separately from the file and manual TRS values.
- **Reset preview adjustments** restores the verified suit-preview first frame
  when compatible, or otherwise the saved pose, and resets the controls and saved
  settings and part visibility to their loaded defaults. These
  preview changes do not write to the source bundle until **Save edited copy**
  is used. The separate tool forms remain available; Node Scaling Fix also
  exposes the optional raw game `heightScale` setting for single-file runs.
- **Save edited copy** writes the selected body changes to new Unity files or
  updates the relevant model members of a costume ZIP. Other ZIP members and
  installer manifests are retained. Original copies and a
  content-bound `recipe.json` are saved beside the models under
  `sukusta/modded/viewer/body-edit-…/`. Reopening preserved originals and importing
  the recipe rebuilds from those originals rather than repeatedly baking a
  previous result. Camera, animation playhead, expression preview and part
  visibility are viewing choices and are not silently written as body edits.
  If one mod ZIP already contains Android and iOS bundles, **Save edited copy**
  and **Save mod ZIP** apply the same body edits to both platform versions.
  A single bundle keeps its input platform. This also applies on Mac: saving
  does not convert Android bundles to iOS or iOS bundles to Android.
- **Save mod ZIP** creates a package for the costume mod installer. **Add to
  game** packages the current valid edits and installs that package in one
  action; it does not reuse an older download after you change the model or
  its body values. Once installation starts, its progress stays attached to
  that saved package until completion; changing the preview does not retarget
  the installation. After success, **Add to game** stays disabled for the same
  edits and mod name; editing them enables a new copy. **Save edited copy** and
  the native Save shortcut
  still create editable model copies and a recipe.
  Both actions keep their ZIPs together in `sukusta/mods/`.
  The **Mod ZIP** download appears first; the edited preview copy and recipe
  keep separate labels. Use the Mod ZIP for the installer.
  **Mod name** starts with the member's three-digit number, the member and the
  costume in the page language (for example `004 소노다 우미 · 오토노키자카 고교
  교복(동복)`), then the actual edited parts, relative factors or selected thigh
  conversion. An edited copy keeps the name of the costume it was made from;
  a costume transplant result is named after its wearer in the donor's costume
  (`004 소노다 우미 · <donor costume> · 코스튬 이식`), also when the wearer is
  a Mod ZIP; when the donor can no longer be named, only the member and the
  operation (never the costume it replaced). A part or lower-body transplant is
  named after the wearer's costume and that operation; an added costume uses
  the name it was installed with. Choosing another **Costume character** puts
  that member's number and name first instead (`101 타카미 치카 · …`). Names
  read from the game's dictionaries are shown as the game shows them: their
  HTML entities are decoded (`KOKORO Magic "A to Z"`, never `&quot;`), in the
  Game assets list, the title chip, the Mod name and the installed names; the
  saved ZIP's file name keeps only letters, digits, `.`, `-` and `_`. You can
  change it; **Automatic name** restores the suggestion. An untouched
  automatic name is installed in English, Korean and Japanese (Chinese uses
  English); a typed name is installed as typed. A Rina board scene package is
  the exception: the installer stores one name for every language, so it is
  installed with the name as shown on the page. The saved ZIP is named
  date-first, then that name (`2026-11-28_0119_004_소노다_우미_…_android.zip`);
  a typed name gets the member's number and romanised given name first. Loaded
  models, the texture and mesh pickers and the transplant donor read the same
  way; their cache file names (`ch0004_suit<id>_primary.unity`) stay on disk
  and in each tooltip. The title chip shows the member on a small first line
  and the costume below it, wrapped rather than cut. Game assets lists one
  member's costumes by costume name only; search results start with the
  member's number and are listed by member. A viewer Mod ZIP keeps an inert
  record of its game costume that platform conversion verifies against the
  body; a re-save that records its costume replaces it (never a second copy).
  An older ZIP whose name still contains `ch0004_suit<id>_primary` for its own
  member reads as that game costume (its edit labels in each language), and a
  re-save records that costume, so the readable name converts as the code
  did. The optional target settings let you identify an otherwise
  unknown character or supply the other Rina model and the edited variant.
  Rina mod packages apply the same source-relative body changes to both board
  and unmasked models, including when you edit only one variant. Each variant
  uses its own original transforms and validated editing session. Missing or mismatched counterpart data prevents
  packaging instead of producing an incomplete installable costume. Outline
  and physics edits of a part the other variant does not have at all (the
  board's Mask, HeadSet, eye_* and mouth_* meshes, or the Normal face's hair
  swing bones) stay on the edited variant, and the other variant keeps its
  original model; the save status names those parts. A reopened costume keeps
  them in the other view too: a Mod ZIP made there writes them back unchanged,
  together with the other variant's own texture edits. A part the other variant
  has but cannot be matched exactly, a Node edit of a bone it lacks, and any
  part missing from the same variant's Android/iOS alternative are still
  refused. These refusals name the part after a fixed, translated sentence.
  Rina **BreastSize/HipsSize Node Scaling** packages also include a separate
  board model for Home/outfit preview, alongside the two MV models. The MV
  body edits are not applied again. Supplied Android/iOS versions each keep
  their native format; missing versions are not generated. Canonical originals,
  source-bound recipes and exact source ZIP metadata stay inside the package
  for later editing, so reopening, changing Node to Mesh, or resetting starts
  from the original shape. Other Node controls retain their existing behavior.
  A Rina costume reopened with **Rina face: Rina board** draws the board over
  the face, so its face outlines are not editable there. Its saved face
  outline edits are kept: the costume's own **Normal face** body proves that
  face, and **Save** and the Mod ZIP write those edits unchanged and list them
  in the saved recipe. The save panel says how many face outline edits are
  kept, and they count in **Model changes**, the suggested mod name and the
  "already added" check. Loading a recipe keeps them unless that recipe sets
  the face itself (it has outline, texture or other rows for that face); then
  its own face rows replace them and the status says how many were released
  and which kind of rows did it. An outline edit of only the face keeps both
  board and unmasked bodies original.
  A costume ZIP that ships its own face (a reopened Mod ZIP saved with
  **Include face and mouth edits for this costume**, or a Rina scene costume
  whose Mod ZIP included the face, and their **Re-edit from original**) has the
  option on by default, so **Save mod ZIP** keeps that face. A Rina scene
  saved with the option off keeps its face only to author face edits and
  reopens, also after **Save** and **Re-edit from original**, with the option
  off: its Mod ZIP uses the game's face unless you tick it. Turning the option
  off is refused, with a note to tick it again, only where the body uses a
  face the game does not have: a face the ZIP ships, or one whose bytes are
  not the game's original. The original is the face cache's copy, or, when
  the cache has none, the catalog copy read as automatic faces are read (local
  packs first, then a download when the costume opens with downloads allowed).
  When it still cannot be read, the option's note and the refusal say that the
  game's original face could not be checked on this device: opening the
  costume once with **Load from game assets** lets it be checked, and ticking
  the option includes the face edits.
  A face the preview completed automatically stays off by default when it is
  the game's catalog original (every official costume of a member shares it).
  An installed costume that was added with its own face (**Add to game** with
  the option ticked) depends on that private face; reopened from **Load from
  game assets** it completes that face, whose bytes differ from the game's
  original, so it counts as the costume's own face: the option starts on with
  the own-face note and turning it off is refused, since the new costume would
  otherwise lose those face edits and point at a face it does not have.
  Previously installed Rina mods are not rewritten automatically. Reopen the
  original ZIP or saved edited source, choose **Save mod ZIP** or **Add to game**,
  then select the newly installed costume. Old app versions cannot install
  these scene-aware ZIPs.
- **Open saved result** inspects the actual serialized output. Persistent body
  controls stay locked while inspecting it; pose, motion, camera and expressions
  remain available. **Re-edit from original** restores the saved editing recipe
  on its preserved original files. It reopens the originals you selected; a
  face the preview completed automatically is completed again from its saved
  copy beside the body, so **Save mod ZIP** and **Add to game** still package
  one costume with its face: the save names that face beside the body
  (`originals/viewer-companions.json`), so exactly that copy is completed
  first, not another face with the same Unity names. Re-editing a save of a
  reopened Rina scene costume (either face view) keeps it a scene costume with
  its name, source, face edits and the other variant's own edits, also after
  the app restarts: the save keeps the scene beside its originals copy
  (`originals/viewer-scene.json`, bound to that file's name and bytes). The same
  original opened without that file beside it is a new costume. Save newer body changes before inspecting an
  older result so returning to its recipe cannot discard unsaved edits.
- **Animation priority** shows the loaded clip's own track values after node
  adjustments, including constant scale tracks. It helps expose competing keys;
  it is not a complete SIFAS renderer or a guarantee about unselected MV clips.
  Mesh baking preserves the requested reference-frame shape, but a rotated,
  multiply weighted skin can differ from the live node-edit preview. Inspect
  the saved result when checking its animation. Unsafe rigid-face or read-only
  attachment changes are refused rather than exporting only part of a model.
  Baking currently requires Float32 positions and any normal/tangent channels
  it rewrites; packed geometry can still use saved-node edits when available.
- Expression controls show immutable file and current morph weights. A stored
  negative or over-100% weight is preserved and represented by the raw controls;
  weights are absolute blend weights, not extra bone multipliers. Motion choices
  identify partially supported bindings, and part visibility follows the pose
  until an explicit user visibility choice overrides it.
- **Display options** contains perspective, background, wireframe, textures and
  individual part visibility. **SIFAS material preview** reconstructs supported
  AS/Member equations; **Basic textures** retains the simpler texture view.
  Switching tabs pauses drawing and motion without discarding the current pose.
- **High-quality 3D** uses the device's native display density and requests the
  game's two-sample edge smoothing, retaining stronger existing antialiasing
  where available. It changes rendering only; original mesh and texture pixels
  remain unchanged. The default keeps the existing display-density limit.
  Unsupported devices use their available antialiasing at native density;
  graphics hardware limits still apply. Changing quality preserves the camera,
  pose, motion playback and body/outfit adjustments.

Interactive previews retain named skeletons, bind poses, skin weights and
supported morph/animation data, including edited models with recentered vertices.
Meshes without valid rig data remain viewable with their saved placement;
unsupported controls stay disabled. The bundled 8,826-byte suit-preview clip is
verified by its content hash and exact asset identity, and every track must bind
uniquely before it can become the default pose. A clip name alone cannot select
the default pose, and no neutral expression is guessed.
The separate game `heightScale` normalization formula is not inferred by the
preview. Saved Euler rotations use Unity's Z-X-Y rotation order and the exported
coordinate reflection. The reference evaluator interpolates the original Euler
vectors before conversion, matching the verified native operation; the viewer
applies the file's endpoint values. Individual bone controls remain available.

Supported AS/Member materials use the APK's gamma-space mask, ambient/tint,
rim-light, matcap, cheek, emissive and outline equations with the source material
flags and available textures. Supported authored mip levels are decoded without
generating or resampling pixels. Known member materials ignore the unused generic
`_Color` field. Unknown materials keep their normal texture fallback. This is not
a claim of pixel-identical game rendering: runtime lighting/controller values,
camera, shadows and postprocessing have not all been captured from the game.
Some SIFAS base costumes contain only the face shell; missing facial geometry is
resolved automatically from original assets. Missing parts or unsupported
textures are reported above the model. Supported raw and ASTC texture images
retain their original dimensions and pixels. Android includes the ASTC decoder;
desktop users can point `ASTCENC_BIN` at an executable `astcenc`/`astcdec` CLI.

### Bake blush (홍조 굽기)

In Live and Navi the game ignores a costume's own blush settings: it binds the
APK's shared `cheek_array` and only the song's cheek clips drive the blush
(median intensity 0.255, maximum 1.0). The per-costume way to get a stronger
blush is to bake it into that costume's head texture. **Texture and color
tools → Bake blush** appears when the model has a head material
(`BodyPartManager.headMaterial`) or a recolour-suit texture bound to it, and
opens that face texture.

- Pick the blush type by its shape: **Cheeks (Ppo)** / 볼 홍조(Ppo) (the stock
  default, two round patches on the cheeks; 3105 of 3141 MV clips) or **Cheeks
  and nose (Akarame)** / 볼·콧등 홍조(Akarame) (one band across both cheeks and the
  bridge of the nose). The types differ in shape, not strength: strength is
  only one of the five levels below. The 3D view previews the choice at once;
  **Show before** toggles it off; **Apply blush** is one undo step (the history
  buttons, Ctrl+Z / Ctrl+Y and Ctrl+Shift+Z anywhere in the texture tools).
  **Cancel preview** drops the previewed choice entirely: the next change starts
  from the applied bake (or the defaults). The two types sit side by side, the
  five levels in a grid after the "No blush" swatch, and Apply / Show before /
  Remove in one row right under them, followed by one line that says what Save
  will write for this face (exact pixels and how much larger the texture data
  gets, or that keeping ASTC is requested; Save itself reports what it wrote).
  Above Apply sits only what changes the choice. The notes that ask for more
  than this choice (bake the other platform's bundle, or the recolour suits'
  texture) follow the save line in full, and one line above the types counts
  them and brings them into view (“3 notes — see below” / 알림 3개 — 아래 참고),
  so no number of notes can push Apply down. At 1366×900 the status, all five
  levels, Apply and the save line are in view together when the tab opens and
  with the longest status (Akarame, Very strong and Keep ASTC, or a custom k),
  in English, Korean and Japanese, also on a costume with recolour suits.
- Each level shows the texture's own cheek-centre colour. Strength k is a
  permanent blush of intensity k (k = 1 is the strongest stock clip):
  Very light 0.5, Light 1.05, Medium 1.65 (default), Strong 2.3, Very strong 3
  (so Light is the closest to the game's own strongest song blush, which the
  panel says right under the strength heading).
  Neighbouring levels differ by CIEDE2000 4.6–5.0 at the darkest stock texel on
  a typical cheek (4.2 or more on every head sampled); the strongest keeps
  every channel far from 0. **Advanced** accepts any k up to 4.
- The bake is the shader's own rule: RGB × (1 + k·(cheek − 1)), cheek sampled
  bilinearly with Clamp at `uv·2.22 + (0, −1.221)` (Unity v up), alpha
  untouched. Only texels whose rounded colour changes are written. Every authored
  mip is baked in place at its own texel centres; mips are never regenerated.
- Saving, by default **exact pixels**: the face is written as lossless RGBA32
  at its authored mip count, so every texel the bake does not change keeps its
  decoded value and every baked texel is exactly the shader result (an ASTC
  6×6 face's texture data grows about nine times, as with the other texture
  tools). **Advanced → Keep the game's compression (ASTC)** /
  게임 압축 형식(ASTC) 유지 is the opt-in alternative: the face keeps its ASTC
  format, size and mip count; in every level each compressed block without a
  changed texel keeps its original bytes, and only the blocks that contain one
  are encoded again from the exact bake (the app's `astcenc` 4.8, LDR,
  `-exhaustive -decode_unorm8`). ASTC is lossy, so every texel inside those
  blocks, including ones the bake does not change, approximates the bake (real
  1024² ASTC 6×6 face with astcenc 4.8.0: 509 of 29 241 blocks re-encoded at full
  size, mean error 0.14 and at most 4 levels per channel there, up to 25 in the
  16×16 mip; 532 texels the rule leaves alone change over all levels). Each
  spliced level is decoded again; the save falls back to exact pixels unless
  every texel outside the re-encoded blocks and every alpha value is unchanged.
  Paint on the same texture, a non-ASTC texture, an `astcenc` without an
  encoder and any other failure of the re-encode (its own 60 s budget, or the
  decoder failing on a re-encoded level: `astcenc` exiting with an error or
  timing out, or output it cannot read) also save exact pixels; the save itself
  never fails because of the ASTC option. After saving, the save status says which mode
  each baked face used and, for a fallback, why. The tests use a stand-in
  encoder; `REAL_ASTCENC_BIN=/path/to/astcenc` (4.8.0) runs the astc-keep save
  with the real CLI as well (with `REAL_MV_SAMPLES`, on a real head too).
- The recipe stores the bake as `blush: {layer, k, encoding}` with encoding
  `exact` (default; a row without the field loads as exact) or `astc-keep`.
  It is an operation on the original pixels, so applying
  another strength replaces the bake instead of adding to it. **Export PNG**
  writes the texture as the game shows it (bake included); **Import PNG** treats
  the file as the final pixels and removes the bake operation in the same undo
  step, so a retouched export is never baked twice.
- The blush pattern is read from the costume bundle (or a verified copy cached
  from a costume you opened before, under `cache/viewer/cheek-array`) and checked
  against the stock array's SHA-256. No game texture data ships with the tools.
- Recolour suits (`m_suit_attach`, key `c1`) replace the head texture at runtime:
  open the attach bundle with the costume and bake its texture too. While the
  blush tab edits a recolour texture, the 3D view shows it on the head material
  it replaces; leaving the tab or choosing another texture restores the face. Matcap faces
  can look slightly different in game; the song blush still appears on top in
  blush scenes; masked heads never get the song blush. Android and iOS bundles
  are separate files.

Three.js r128 and its matching controls/loader are bundled under `static/vendor`
with their MIT license, so rendering scripts work offline. The local server converts
selected Unity data to a self-contained GLB in a bounded, temporary memory cache.
Generated previews expire; opening a file again rebuilds them. The converter
keeps implicit Unity filesystem dependency loading disabled. Optional original
facial sources are resolved separately within trusted library/cache roots.

The supplied GL client APK and these projects informed camera/material handling:
[SIFAS-Model-Viewer](https://github.com/a2561024/SIFAS-Model-Viewer) and
[SIFAS-Model-Viewer-Server](https://github.com/a2561024/SIFAS-Model-Viewer-Server).
Those projects serve pre-exported FBX/PNG data. Their application code and game
assets are not included in this implementation.
