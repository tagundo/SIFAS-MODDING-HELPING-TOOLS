/* Live AS/Member rim and cheek rules in the reconstructed material.

   - CommonCoreMember.Initialize -> LiveCoreMemberRimlight.ApplyIntensity(0):
     a live performer starts with rim intensity 0, so an always-evaluated rim
     term draws exactly what a material without rim draws.
   - ApplyIntensity -> ApplyEnable(final > 0), non-legacy shader:
     _OutlineStencilComp = 3 (Equal) while lit, 8 (Always) otherwise. The MAIN
     pass writes stencil 1 (Replace), so an Equal outline survives only over
     member pixels.
   - MemberCheekBase.ApplyCheek(type, value): _CheekTexArrayIndex selects the
     exported slice of the cheek array (clamped into the array like
     sampler2DArray); intensity 0 is the untinted surface. */
const assert = require('assert');
const path = require('path');
const { chromium } = require('playwright');

const root = path.resolve(__dirname, '..');

(async () => {
  const options = { headless: true, args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'] };
  if (process.env.CHROMIUM_EXECUTABLE) options.executablePath = process.env.CHROMIUM_EXECUTABLE;
  const browser = await chromium.launch(options);
  try {
    const page = await browser.newPage({ viewport: { width: 300, height: 300 } });
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    await page.setContent('<!doctype html><html><body></body></html>');
    await page.addScriptTag({ path: path.join(root, 'webtools/web/static/vendor/three-r128/three.min.js') });
    await page.addScriptTag({ path: path.join(root, 'webtools/web/static/sifas-material.js') });
    const result = await page.evaluate(async () => {
      const T = window.THREE;
      function image(rgba) {
        const result = new T.DataTexture(new Uint8Array(rgba), 1, 1, T.RGBAFormat);
        result.encoding = T.sRGBEncoding; result.magFilter = result.minFilter = T.NearestFilter;
        result.generateMipmaps = false; result.needsUpdate = true;
        return result;
      }
      const canvas = document.createElement('canvas'); document.body.appendChild(canvas);
      const renderer = new T.WebGLRenderer({ canvas, antialias: false, stencil: true });
      renderer.setSize(64, 64); renderer.outputEncoding = T.sRGBEncoding; renderer.toneMapping = T.NoToneMapping;
      const gl = renderer.getContext();
      const camera = new T.PerspectiveCamera(35, 1, .01, 10); camera.position.set(0, 0, 3); camera.lookAt(0, 0, 0);
      // GLB textures: 0 main, 1 rim mask, 2/3 cheek array slices 0/1.
      const textures = [image([200, 180, 160, 255]), image([255, 0, 0, 255]), image([128, 64, 255, 255]), image([255, 128, 64, 255])];
      async function build({ live, rimlight = true, backFacing = false, keywords = [], cheek = 'layers', authoredRim = 1, authoredStencil = 8, shared }) {
        const scene = new T.Scene(); scene.background = new T.Color(0x202020);
        const geometry = new T.PlaneBufferGeometry(1, 1);
        geometry.setAttribute('_sifas_color', new T.Float32BufferAttribute(Array(4).fill([1, 1, 1, 1]).flat(), 4));
        const original = new T.MeshBasicMaterial({ map: textures[0] });
        original.name = 'head';
        const floats = { _RimglightIntensity: authoredRim, _RimglightPower: 1, _CullMode: 2, _OutlineStencilComp: authoredStencil,
          _CheekIntensity: 0, _CheekTexArrayIndex: 0 };
        const cheekSlot = cheek === 'layers' ? { _CheekTex: { index: 2, arrayLayer: 0, name: 'cheek_array', depth: 2,
          layers: [{ index: 2, arrayLayer: 0, name: 'cheek_array' }, { index: 3, arrayLayer: 1, name: 'cheek_array' }],
          ...(shared === undefined ? {} : { sharedArray: { resource: 'Live/Characters/facialAssets/cheek_array', matches: shared } }) } } : {};
        original.userData.sifas = { version: 1, shader: 'AS/Member', keywords, limitations: [],
          colors: { _RimlightColor: [0, 1, 0, 1], _RimlightDirection: [0, 0, 0, 0] }, floats,
          features: { rimlight: true, cheek: cheek === 'layers', outline: true },
          textures: { _MainTex: { index: 0 }, _RimlightTex: { index: 1, name: 'head_rim' }, ...cheekSlot } };
        const mesh = new T.Mesh(geometry, original); scene.add(mesh);
        if (backFacing) mesh.rotation.y = Math.PI;
        const controller = SifasMaterial.apply(scene, renderer, { parser: { getDependency: async (_, index) => textures[index] },
          rimlight, liveMember: live });
        await controller.ready;
        const outline = mesh.children.find((child) => child.userData.sifasOutline);
        function draw(x = 32, y = 32) {
          renderer.render(scene, camera);
          const pixel = new Uint8Array(4); gl.readPixels(x, y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
          return Array.from(pixel.slice(0, 3));
        }
        return { controller, scene, mesh, draw, uniforms: mesh.material.uniforms,
          stencil: () => [outline.material.stencilFunc, mesh.material.userData.sifasRuntime.outlineStencilComp],
          defined: (name) => !!mesh.material.defines[name] };
      }
      const out = { Equal: T.EqualStencilFunc, Always: T.AlwaysStencilFunc };
      // 1. Live baseline: rim evaluated at intensity 0 == no rim at all.
      const noRim = await build({ live: true, rimlight: false });
      const live = await build({ live: true });
      out.baseline = { rimOff: noRim.draw(), rimZero: live.draw(), intensity: live.uniforms.uRimglightIntensity.value,
        defined: live.defined('SIFAS_RIMLIGHT'), stencil: live.stencil() };
      const rimState = (built) => ({ color: built.uniforms.uRimlightColor.value.toArray(), direction: built.uniforms.uRimlightDirection.value.toArray(),
        intensity: built.uniforms.uRimglightIntensity.value, power: built.uniforms.uRimglightPower.value });
      out.resetState = rimState(live);
      // Static viewer keeps the authored intensity.
      const authored = await build({ live: false });
      out.authored = { intensity: authored.uniforms.uRimglightIntensity.value, stencil: authored.stencil() };
      // 2. ApplyEnable(final > 0): Equal while lit, Always at 0; the static viewer never changes it.
      // A direction behind the surface makes the rim term 1 at the plane centre.
      const rim = { color: [0, 1, 0, 1], direction: [0, 0, 10, 0], intensity: .5, power: 1 };
      live.controller.setLiveLighting({ rim });
      out.lit = { stencil: live.stencil(), pixel: live.draw() };
      live.controller.setLiveLighting({ rim: { ...rim, intensity: 0 } });
      out.unlit = { stencil: live.stencil(), pixel: live.draw() };
      live.controller.setLiveLighting(null);
      out.noLighting = { stencil: live.stencil(), intensity: live.uniforms.uRimglightIntensity.value };
      out.noLightingState = rimState(live);
      live.controller.setLiveLighting({ rim: { intensity: 0 } });
      out.intensityOnlyState = rimState(live);
      out.authoredState = rimState(authored);
      authored.controller.setLiveLighting({ rim });
      out.authoredLit = authored.stencil();
      // 2b. member_rim_light off mutes only the rim tracks: the base light alone
      //     (ApplyBaseIntensity -> ApplyEnable(base > 0)) lights the rim, the
      //     define stays on and the stencil is Equal. A rim switched off in the
      //     material draws as intensity 0, so its stencil stays Always.
      const based = await build({ live: true });
      based.controller.setLiveLighting({ rim: { ...rim, intensity: .4 } });
      out.baseLit = { stencil: based.stencil(), pixel: based.draw(), defined: based.defined('SIFAS_RIMLIGHT') };
      based.controller.setRimlight(false);
      out.baseOff = { stencil: based.stencil(), pixel: based.draw(), defined: based.defined('SIFAS_RIMLIGHT') };
      based.controller.setLiveLighting({ rim: { ...rim, intensity: .4 } });
      out.baseOffRelit = based.stencil();
      based.controller.setRimlight(true);
      out.baseOn = { stencil: based.stencil(), pixel: based.draw() };
      // 3. An outline-only pixel (back-facing plane: MAIN culled, OUTLINE drawn,
      //    no stencil written) is drawn with Always and dropped with Equal.
      const shell = await build({ live: true, backFacing: true });
      shell.controller.setLiveLighting({ rim: { ...rim, intensity: 0 } });
      out.shellAlways = shell.draw();
      shell.controller.setLiveLighting({ rim });
      out.shellEqual = shell.draw();
      const preview = await build({ live: false, backFacing: true, authoredStencil: 3 });
      out.preview = { original: preview.draw() };
      preview.controller.setOutlineVisibility('silhouette');
      out.preview.silhouette = preview.draw();
      preview.controller.setOutlineVisibility('character');
      out.preview.characterOnBackground = preview.draw();
      const body = new T.Mesh(new T.PlaneBufferGeometry(1, 1), new T.MeshBasicMaterial({
        color: 0x445566, stencilWrite: true, stencilRef: 1, stencilZPass: T.ReplaceStencilOp
      }));
      body.renderOrder = -1; body.position.z = -.2; preview.scene.add(body);
      out.preview.characterOnBody = preview.draw();
      body.position.z = .2;
      out.preview.characterOccluded = preview.draw();
      preview.scene.remove(body);
      preview.controller.setOutlineVisibility('original');
      out.preview.restored = [preview.stencil(), preview.draw()];
      // 4. Cheek slices: a stock head (no _CHEEK_ON) starts without the term.
      out.cheekInitial = live.defined('SIFAS_CHEEK');
      live.controller.setLiveLighting({ rim: { ...rim, intensity: 0 } });
      const plain = live.draw();
      const cheek = (state) => { live.controller.setCheek('head', state);
        return { pixel: live.draw(), slice: live.uniforms.uCheekTex.value.image.data.slice(0, 3).join(','), defined: live.defined('SIFAS_CHEEK') }; };
      out.cheek = { plain, zero: cheek({ index: 0, intensity: 0 }), first: cheek({ index: 0, intensity: .5 }),
        second: cheek({ index: 1, intensity: .5 }), clamped: cheek({ index: 5, intensity: .5 }),
        off: cheek({ index: 1, intensity: .5, enabled: false }) };
      // PostProcess keeps the last floats; ResetComponentsState -> ResetAll (the
      // state before any clip, null) clears them.
      out.cheekKept = [live.uniforms.uCheekTexArrayIndex.value, live.uniforms.uCheekIntensity.value];
      out.cheekReset = { ...cheek(null), floats: [live.uniforms.uCheekTexArrayIndex.value, live.uniforms.uCheekIntensity.value] };
      // The game binds the client's shared Resources cheek_array; the head's copy
      // is exact only when its recorded identity matches that array.
      const cheekNotes = async (shared) => {
        const head = await build({ live: true, shared });
        head.controller.setCheek('head', { index: 0, intensity: .5 });
        return head.controller.getState().limitations.filter((item) => /cheek_array/.test(item));
      };
      out.sharedNotes = { unknown: await cheekNotes(undefined), copy: await cheekNotes(true), modded: await cheekNotes(false) };
      // A head without a cheek array reports it instead of tinting with the placeholder.
      const bare = await build({ live: true, cheek: 'none' });
      bare.controller.setLiveLighting({ rim: { ...rim, intensity: 0 } });
      const barePlain = bare.draw();
      bare.controller.setCheek('head', { index: 0, intensity: .5 });
      out.bare = { plain: barePlain, pixel: bare.draw(), defined: bare.defined('SIFAS_CHEEK'),
        limitations: bare.controller.getState().limitations };
      // The authored keyword still selects the static variant.
      const keyed = await build({ live: false, keywords: ['_CHEEK_ON'] });
      out.keyed = keyed.defined('SIFAS_CHEEK');
      out.textureName = live.uniforms.uRimlightTex.value.name;
      out.glError = gl.getError();
      return out;
    });
    assert.deepEqual(errors, []);
    const near = (actual, expected, label, tolerance = 2) => actual.forEach((value, index) =>
      assert(Math.abs(value - expected[index]) <= tolerance, `${label}: ${actual} vs ${expected}`));
    // 1
    assert.deepEqual(result.baseline.rimZero, result.baseline.rimOff, 'rim at intensity 0 draws exactly the unlit surface');
    assert.equal(result.baseline.intensity, 0, 'CommonCoreMember.Initialize -> ApplyIntensity(0)');
    assert.equal(result.baseline.defined, true, 'every AS/Member variant evaluates the rim');
    assert.deepEqual(result.baseline.stencil, [result.Always, 8], 'ApplyEnable(false) at initialization');
    assert.deepEqual(result.authored, { intensity: 1, stencil: [result.Always, 8] }, 'the static viewer keeps authored values');
    // ResetComponentsState -> LiveCoreMemberRimlight.ResetAll: colour UtilColor.Clear, direction (Up3, 0),
    // power base 0 + 1 + InitMemberRimSharpness 1, intensity 0, instead of the material's serialized rim.
    const resetAll = { color: [0, 0, 0, 0], direction: [0, 1, 0, 0], intensity: 0, power: 2 };
    assert.deepEqual(result.resetState, resetAll, 'a live performer starts from ResetAll');
    assert.deepEqual(result.noLightingState, resetAll, 'no lighting writes leave the ResetAll state');
    assert.deepEqual(result.intensityOnlyState, resetAll, 'ApplyIntensity(0) alone changes nothing else');
    assert.deepEqual(result.authoredState, { color: [0, 1, 0, 1], direction: [0, 0, 0, 0], intensity: 1, power: 1 },
      'the static viewer keeps the serialized rim');
    // 2
    assert.deepEqual(result.lit.stencil, [result.Equal, 3]);
    assert(result.lit.pixel[1] > result.baseline.rimOff[1] + 20, `lit rim adds green: ${result.lit.pixel}`);
    assert.deepEqual(result.unlit.stencil, [result.Always, 8]);
    assert.deepEqual(result.unlit.pixel, result.baseline.rimOff);
    assert.deepEqual(result.noLighting, { stencil: [result.Always, 8], intensity: 0 });
    assert.deepEqual(result.authoredLit, [result.Always, 8], 'only a live performer runs LiveCoreMemberRimlight');
    // 2b
    assert.deepEqual(result.baseLit.stencil, [result.Equal, 3], 'a base-light rim alone keeps the outline Equal');
    assert.equal(result.baseLit.defined, true);
    assert(result.baseLit.pixel[1] > result.baseline.rimOff[1] + 20, `the base rim is drawn: ${result.baseLit.pixel}`);
    assert.deepEqual(result.baseOff, { stencil: [result.Always, 8], pixel: result.baseline.rimOff, defined: false },
      'a rim that is not drawn never hides the silhouette outline');
    assert.deepEqual(result.baseOffRelit, [result.Always, 8]);
    assert.deepEqual(result.baseOn, { stencil: [result.Equal, 3], pixel: result.baseLit.pixel });
    // 3: outline color is the main texel * .35 (70, 63, 56) over a 32-grey background.
    near(result.shellAlways, [70, 63, 56], 'Always draws the outline-only pixel', 3);
    near(result.shellEqual, [32, 32, 32], 'Equal drops the outline outside stencil-1 pixels', 1);
    assert.deepEqual(result.preview.original, result.shellEqual, 'original mode uses the file stencil');
    assert.deepEqual(result.preview.silhouette, result.shellAlways, 'silhouette preview draws against the background');
    assert.deepEqual(result.preview.characterOnBackground, result.shellEqual, 'character preview clips against the background');
    assert.deepEqual(result.preview.characterOnBody, result.shellAlways, 'character preview draws over a body pixel');
    assert.notDeepEqual(result.preview.characterOccluded, result.shellAlways, 'foreground geometry still occludes an outline');
    assert.deepEqual(result.preview.restored, [[result.Equal, 3], result.shellEqual], 'original mode restores the file stencil');
    // 4
    assert.equal(result.cheekInitial, false, 'no authored _CHEEK_ON: the static variant has no cheek term');
    assert.deepEqual(result.cheek.zero.pixel, result.cheek.plain, 'cheek intensity 0 draws the untinted surface');
    assert.equal(result.cheek.zero.defined, true);
    const tint = (slice) => [200, 180, 160].map((value, index) => Math.round(value * (1 + (slice[index] / 255 - 1) * .5)));
    near(result.cheek.first.pixel, tint([128, 64, 255]), 'type 0 selects slice 0');
    assert.equal(result.cheek.first.slice, '128,64,255');
    near(result.cheek.second.pixel, tint([255, 128, 64]), 'type 1 selects slice 1');
    assert.equal(result.cheek.second.slice, '255,128,64');
    assert.equal(result.cheek.clamped.slice, '255,128,64', 'the index is clamped into the complete array');
    assert.deepEqual(result.cheek.off.pixel, result.cheek.plain, 'ApplyEnable(false) removes the term');
    assert.equal(result.cheek.off.defined, false);
    assert.deepEqual(result.cheekKept, [1, .5], 'ApplyEnable(false) keeps the floats');
    assert.deepEqual(result.cheekReset.floats, [0, 0], 'ResetAll clears index and intensity');
    assert.deepEqual(result.cheekReset.pixel, result.cheek.plain);
    assert.equal(result.cheekReset.defined, false);
    assert.equal(result.sharedNotes.copy.length, 0, 'a verified copy of the shared array needs no note');
    assert.equal(result.sharedNotes.unknown.length, 1);
    assert(/own cheek_array/.test(result.sharedNotes.unknown[0]), result.sharedNotes.unknown[0]);
    assert(/identical on the stock heads checked\.$/.test(result.sharedNotes.unknown[0]), 'only the stock heads checked are claimed identical');
    assert.equal(result.sharedNotes.modded.length, 1);
    assert(/differs/.test(result.sharedNotes.modded[0]), result.sharedNotes.modded[0]);
    assert.deepEqual(result.bare.pixel, result.bare.plain, 'no array: never tinted by the placeholder');
    assert.equal(result.bare.defined, false);
    assert(result.bare.limitations.some((item) => /cheek_array/.test(item)), 'the missing shared array is reported');
    assert.equal(result.keyed, true, 'an authored _CHEEK_ON keeps the static cheek variant');
    assert.equal(result.textureName, 'head_rim', 'textures carry their Unity asset name');
    assert.equal(result.glError, 0);
    console.log('PASS: live rim baseline 0, ApplyEnable outline stencil, Equal drops outline-only pixels, cheek slice selection, cheek reset and shared-array notes');
  } finally {
    await browser.close();
  }
})().catch((error) => { console.error(error); process.exit(1); });
