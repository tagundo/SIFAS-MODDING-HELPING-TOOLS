"""Real UnityFS costume grafts and source-bound workspace validation."""
import os
import hashlib
import copy
import json
from pathlib import Path
import secrets
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import UnityPy

from webtools.core import model_edits, model_viewer, viewer_transplants
from webtools.jobs import Job
from viewer_scene_fixture import bundle_fixture


def costume_fixture(platform=13, body_owner=None):
    """Give original neutral geometry the game's three-stream skin layout.

    One visible triangle at Y=.60–.70 is leg-weighted. Other independently
    weighted triangles exercise the real tool's anatomical region filtering.
    """
    env = UnityPy.load(bundle_fixture(platform=platform))
    mesh = next(obj for obj in env.objects if obj.type.name == "Mesh")
    tree = mesh.read_typetree(); vertex = tree["m_VertexData"]
    channels = vertex["m_Channels"]; count = vertex["m_VertexCount"]
    raw = vertex["m_DataSize"]; stride = len(raw) // count
    streams = [bytearray(), bytearray(), bytearray()]
    for index in range(count):
        row = raw[index * stride:(index + 1) * stride]
        position = struct.pack("<3f", *[(-.2, .6, 0), (.2, .7, 0), (0, .65, .1)][index]) if index < 3 else row[:12]
        streams[0] += position + row[12:24] + row[52:56]
        streams[1] += row[24:32]
        bones = (8, 0, 0, 0) if index < 3 else struct.unpack("<4B", row[48:52])
        streams[2] += row[32:48] + struct.pack("<4i", *bones)
    for stream in streams:
        stream += bytes(-len(stream) % 16)
    channels[3]["offset"] = 24
    channels[4].update(stream=1, offset=0)
    channels[12].update(stream=2, offset=0)
    channels[13].update(stream=2, offset=16, format=10)
    vertex["m_DataSize"] = b"".join(streams)
    if body_owner is not None:
        tree["m_Name"] = "Body"
    mesh.save_typetree(tree)
    if body_owner is not None:
        for obj in env.objects:
            current = obj.read_typetree()
            if isinstance(current.get("m_Name"), str) and "ch9999" in current["m_Name"]:
                current["m_Name"] = current["m_Name"].replace("ch9999", f"ch{body_owner:04}")
                obj.save_typetree(current)
        renderer = next(obj for obj in env.objects if obj.type.name == "SkinnedMeshRenderer")
        game_object = renderer.assets_file.objects[renderer.read_typetree()["m_GameObject"]["m_PathID"]]
        current = game_object.read_typetree(); current["m_Name"] = "Body"; game_object.save_typetree(current)
    return env.file.save()


class ViewerTransplantTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = costume_fixture()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "costume.unity"
            path.write_bytes(cls.raw)
            cls.rig = model_viewer.prepare([str(path)], rigged=True,
                face_context={"enabled": False, "allow_download": False})["rig"]

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.environment = patch.dict(os.environ, {"SUKUSTA_DIR": str(self.root)})
        self.environment.start(); self.addCleanup(self.environment.stop)
        self.source = self.root / "extracted/wearer.unity"
        self.source.parent.mkdir(); self.source.write_bytes(self.raw)
        self.donor = self.source.with_name("donor.unity"); self.donor.write_bytes(self.raw)
        self.token = secrets.token_hex(16)
        self.metadata = model_edits.register_session(self.token, [str(self.source)], self.rig)
        self.node = next(row["node"] for row in self.metadata["nodes"] if row["name"] == "BreastSize")

    def request(self, **changes):
        value = {"token": self.token, "state": {"version": 1, "savedSettingsEnabled": True, "edits": []},
                 "donor": str(self.donor), "variant": "primary", "operation": "costume", "partRoot": "",
                 "cutLow": .5, "cutHigh": .96, "region": "lower"}
        value.update(changes); return value

    def run_graft(self, request):
        validated = viewer_transplants.validate_request(request)
        job = Job(secrets.token_hex(6), "viewer_transplant")
        viewer_transplants.run_transplant(job, validated,
            output_root=self.root / "modded/viewer", cache_root=self.root / ".viewer-cache")
        self.assertEqual(len(job.output_paths()), 1)
        output = Path(job.output_paths()[0]); self.assertTrue(output.is_file())
        self.assertNotEqual(output, self.source)
        self.assertEqual(self.source.read_bytes(), self.raw)
        self.assertEqual(self.donor.read_bytes(), self.raw)
        self.assertTrue(any(obj.type.name == "SkinnedMeshRenderer" for obj in UnityPy.load(str(output)).objects))
        self.last_job = job
        return output

    def test_real_full_transplant_preserves_current_breast_body_edit(self):
        state = {"version": 1, "savedSettingsEnabled": True,
                 "edits": [{"node": self.node, "method": "node", "scale": [1.25, 1.1, .9]}]}
        output = self.run_graft(self.request(state=state))
        inspected = model_edits._inspect(output.read_bytes())
        key = next(key for key, name in inspected["names"].items() if name == "BreastSize")
        for actual, expected in zip(inspected["effective"][key]["scale"], [1.25, 1.1, .9]):
            self.assertAlmostEqual(actual, expected, places=5)

    def test_real_part_transplant_supports_an_unedited_wearer(self):
        output = self.run_graft(self.request(operation="part", partRoot="BreastSize"))
        self.assertGreater(output.stat().st_size, 0)

    def test_part_uv_options_defaults_and_values_are_forwarded_unchanged(self):
        import costume_part_transplant as part
        for options, reuse, relocate, upscale in (({}, True, False, True), ({"reuseEmptyUV": False}, False, False, True),
                                                  ({"relocateEmptyUV": True}, True, True, True),
                                                  ({"upscaleTexturesForUVReuse": False}, True, False, False)):
            with self.subTest(options=options), patch.object(part, "transplant_part", wraps=part.transplant_part) as transplant:
                request = self.request(operation="part", partRoot="BreastSize", **options)
                validated = viewer_transplants.validate_request(request)
                self.assertIs(validated["reuseEmptyUV"], reuse)
                self.assertIs(validated["relocateEmptyUV"], relocate)
                self.assertIs(validated["upscaleTexturesForUVReuse"], upscale)
                self.run_graft(request)
                self.assertIs(transplant.call_args.kwargs["reuse_empty_uv"], reuse)
                self.assertIs(transplant.call_args.kwargs["relocate_empty_uv"], relocate)
                self.assertIs(transplant.call_args.kwargs["upscale_textures_for_uv_reuse"], upscale)

    def test_explicit_uv_placement_is_strict_and_overrides_old_flag_combinations(self):
        import costume_part_transplant as part
        from graft_uv_reuse import UV_PLACEMENTS
        for invalid in ('', 'unknown', None, False, 0, 1, [], {}):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, 'UV placement'):
                viewer_transplants.validate_request(self.request(operation='part', uvPlacement=invalid))
        for placement in UV_PLACEMENTS:
            with self.subTest(placement=placement), patch.object(part, 'transplant_part', wraps=part.transplant_part) as transplant:
                request = self.request(operation='part', partRoot='BreastSize', uvPlacement=placement,
                                       reuseEmptyUV=False, relocateEmptyUV=True)
                validated = viewer_transplants.validate_request(request)
                self.assertEqual(validated['uvPlacement'], placement)
                self.run_graft(request)
                self.assertEqual(transplant.call_args.kwargs['uv_placement'], placement)

    def test_real_lower_body_swap_replaces_only_the_selected_vertical_band(self):
        import costume_part_transplant as part
        from graft_uv_reuse import UV_PLACEMENTS
        default_bundle = None
        for placement in (None, *UV_PLACEMENTS):
            with self.subTest(placement=placement), patch.object(part, "transplant_part", wraps=part.transplant_part) as transplant:
                options = {"uvPlacement": placement} if placement is not None else {}
                output = self.run_graft(self.request(operation="lower", cutLow=.5, cutHigh=.96, **options))
                logs = "\n".join(event.get("line", "") for event in self.last_job._events)
                self.assertIn("one game-compatible submesh", logs)
                self.assertGreater(output.stat().st_size, 0)
                self.assertEqual(transplant.call_args.kwargs["uv_placement"], placement)
                self.assertIs(transplant.call_args.kwargs["reuse_empty_uv"], False)
                if placement is None:
                    default_bundle = output.read_bytes()
                elif placement == "atlas":
                    self.assertEqual(output.read_bytes(), default_bundle)

    def test_legacy_lower_body_swap_rejects_explicit_uv_reuse(self):
        import lower_body_swap as lower
        for placement in ("same_position", "move_to_empty"):
            for legacy_options in ({"open_cap_lift": .1}, {"preserve_materials": False}):
                with self.subTest(placement=placement, **legacy_options), self.assertRaisesRegex(ValueError, "UV reuse requires"):
                    lower.graft_one("wearer.unity", "donor.unity", "output.unity", uv_placement=placement, **legacy_options)

    def test_mesh_edits_are_baked_before_each_graft_and_retained_outside_replaced_geometry(self):
        from webtools.core import viewer_mesh_tools as mesh, viewer_mod_flow as flow
        import numpy as np
        identity = mesh.inspect(self.token)['meshes'][0]['mesh']
        state = {'version': 1, 'meshes': [{'mesh': identity, 'deleteFaces': [6],
            'positions': [{'vertex': 21, 'position': [.7, 1.7, .2]}],
            'weights': [{'vertex': 21, 'influences': [[6, .25], [7, .75]]}]}]}
        original_export = flow.export_current
        for operation in ('costume', 'part', 'lower'):
            exported = []
            def capture(*args, **kwargs):
                result = original_export(*args, **kwargs)
                exported.append(result)
                return result
            with self.subTest(operation=operation), patch.object(flow, 'export_current', side_effect=capture):
                output = self.run_graft(self.request(operation=operation, partRoot='BreastSize',
                    cutHigh=.92, mesh_state=state))
                self.assertEqual(len(exported), 1)
                _, records = mesh._mesh_records(Path(exported[0]['preview_paths'][0]).read_bytes(), 0)
                record = records[0]
                positions, _, weights, indices = mesh._arrays(record[1], record[2])
                self.assertEqual(len(mesh._triangles(record[2], len(positions))[0]), 19)
                np.testing.assert_allclose(positions[21], [.7, 1.7, .2], atol=1e-6)
                influences = {int(i): float(w) for i, w in zip(indices[21], weights[21]) if w > 0}
                self.assertEqual(influences, {6: .25, 7: .75})
                self.assertEqual(exported[0]['recipe']['state'], state)
                if operation != 'costume':
                    _, final_records = mesh._mesh_records(output.read_bytes(), 0)
                    record = final_records[0]
                    positions, _, weights, indices = mesh._arrays(record[1], record[2])
                    np.testing.assert_allclose(positions[21], [.7, 1.7, .2], atol=1e-6)
                    self.assertFalse(any(set(face) == {18, 19, 20}
                        for face in mesh._triangles(record[2], len(positions))[0]))
                    influences = {int(i): float(w) for i, w in zip(indices[21], weights[21]) if w > 0}
                    self.assertEqual(influences, {6: .25, 7: .75})

    def test_invalid_mesh_channel_is_rejected_before_donor_or_output_writes(self):
        for state in ({'version': 2, 'meshes': []}, {'version': True, 'meshes': []},
                      {'version': 1, 'meshes': [], 'path': '/outside'},
                      {'version': 1, 'meshes': [{'position': float('nan')}]}):
            with self.subTest(state=state), self.assertRaises(ValueError):
                viewer_transplants.validate_request(self.request(mesh_state=state))
        self.assertFalse((self.root / 'modded').exists())

    def test_verified_auto_face_outline_companion_survives_body_and_mesh_preexport(self):
        from test_model_outlines import colored_fixture, colors
        from webtools.core import viewer_mesh_tools as mesh
        face = self.source.with_name('custom-edited-face.unity')
        original_face = colored_fixture(); face.write_bytes(original_face)
        self.metadata = model_edits.register_session(self.token, [str(self.source)], self.rig,
            companions=[{'path': str(face), 'sha256': hashlib.sha256(original_face).hexdigest(), 'sourceIndex': 1}])
        outline = next(row for row in self.metadata['outlines']['meshes'] if row['sourceIndex'] == 1)
        state = {'version': 1, 'savedSettingsEnabled': True, 'edits': [],
            'outlines': [{'id': outline['id'], 'factor': 1, 'absolute': 19}]}
        identity = mesh.inspect(self.token)['meshes'][0]['mesh']
        for mesh_state in (None, {'version': 1, 'meshes': [{'mesh': identity, 'deleteFaces': [6]}]}):
            with self.subTest(mesh=mesh_state is not None):
                output = self.run_graft(self.request(operation='part', partRoot='BreastSize',
                    state=state, mesh_state=mesh_state))
                hint = json.loads((output.parent / viewer_transplants.COMPANION_HINT).read_text())
                self.assertEqual(hint['body'], {'file': output.name,
                    'sha256': hashlib.sha256(output.read_bytes()).hexdigest()})
                self.assertEqual(len(hint['companions']), 1)
                copied = output.parent / hint['companions'][0]['file']
                self.assertEqual(copied.name, face.name)
                self.assertEqual(hashlib.sha256(copied.read_bytes()).hexdigest(), hint['companions'][0]['sha256'])
                saved_mesh = next(obj for obj in UnityPy.load(str(copied)).objects if obj.type.name == 'Mesh')
                self.assertTrue((colors(saved_mesh)[:, 0] == 19).all())
                self.assertEqual(face.read_bytes(), original_face)
                self.assertFalse((output.parent.parent / 'inputs').exists())

    def test_saved_notarget_costumes_keep_baked_ios_face_through_reopen_and_repeated_part_graft(self):
        from test_model_faces import FaceTests
        from webtools.core import model_faces
        raw = costume_fixture(platform=-2, body_owner=207)
        self.source.write_bytes(raw); self.donor.write_bytes(raw)
        # Author a tiny original iOS face fixture with an already-baked pixel
        # edit. The unassigned wearer keeps its companion's native header.
        helper = FaceTests(); helper.UnityPy = UnityPy
        environment = UnityPy.load(helper.donor(owner=207))
        for asset in environment.assets:
            asset.target_platform = 9; asset._m_target_platform = 9
        for obj in environment.objects:
            if obj.type.name == 'Texture2D':
                tree = obj.read_typetree(); tree['image data'] = bytes([210, 30, 80, 255]) * 4; obj.save_typetree(tree)
        face_raw = environment.file.save()
        face = self.source.with_name('baked-ios-face.unity'); face.write_bytes(face_raw)
        # Both costume inputs really pass through the body-edit exporter first.
        edited = []
        for index, path in enumerate((self.source, self.donor)):
            rig = model_viewer.prepare([str(path)], rigged=True, face_context={'enabled':False})['rig']
            token = secrets.token_hex(16)
            metadata = model_edits.register_session(token, [str(path)], rig)
            node = next(row['node'] for row in metadata['nodes'] if row['name'] == 'BreastSize')
            saved = model_edits.export(token, {'version':1, 'savedSettingsEnabled':True,
                'edits':[{'node':node, 'method':'node', 'scale':[1.1 + index * .1, 1, 1]}]},
                str(self.root / ('saved-' + str(index))))
            edited.append(Path(saved['preview_paths'][0]))
        self.source, self.donor = edited
        original_body, original_donor = self.source.read_bytes(), self.donor.read_bytes()
        for ordinal in range(2):
            preview = model_viewer.prepare([str(self.source)], rigged=True,
                face_context={'enabled': ordinal > 0, 'allow_download':False,
                              'cache_dir':str(self.root / 'face-cache'), 'library_roots':[str(self.root)]})
            companions = (model_viewer.get_editing_companions(preview['id']) if ordinal else
                [{'path':str(face), 'sha256':hashlib.sha256(face_raw).hexdigest(), 'sourceIndex':1}])
            self.assertEqual(len(companions), 1)
            self.assertEqual(Path(companions[0]['path']).read_bytes(), face_raw)
            self.token = secrets.token_hex(16)
            model_edits.register_session(self.token, [str(self.source)], preview['rig'], companions=companions)
            request = viewer_transplants.validate_request(self.request(operation='part', partRoot='BreastSize'))
            job = Job(secrets.token_hex(6), 'viewer_transplant')
            viewer_transplants.run_transplant(job, request, output_root=self.root / 'modded/viewer', cache_root=self.root / '.viewer-cache')
            self.assertEqual(len(job.output_paths()), 1)
            output = Path(job.output_paths()[0])
            self.assertEqual(viewer_transplants._platform(output), -2)
            hint = json.loads((output.parent / viewer_transplants.COMPANION_HINT).read_text())
            self.assertEqual(hint['body']['sha256'], hashlib.sha256(output.read_bytes()).hexdigest())
            copied = output.parent / hint['companions'][0]['file']
            self.assertEqual(copied.read_bytes(), face_raw)
            self.assertEqual(viewer_transplants._platform(copied), 9)
            self.source = output
        self.assertEqual(edited[0].read_bytes(), original_body)
        self.assertEqual(self.donor.read_bytes(), original_donor)
        self.assertEqual(face.read_bytes(), face_raw)

    def test_explicit_opposite_face_is_relabelled_without_rewriting_assets_in_both_directions(self):
        from test_model_faces import FaceTests, bundle
        from webtools.core import viewer_mod_flow, viewer_mod_package, viewer_mod_sources

        helper = FaceTests()
        helper.UnityPy = UnityPy
        pixels = bytes([210, 30, 80, 255]) * 4

        def serialized_objects(raw):
            return {asset.name: {obj.path_id: (obj.type.name, obj.get_raw_data()) for obj in asset.objects.values()}
                    for asset in UnityPy.load(raw).assets}

        for body_platform, face_platform in ((13, 9), (9, 13)):
            with self.subTest(wearer=body_platform, face=face_platform):
                directory = self.source.parent / str(body_platform)
                directory.mkdir()
                wearer, donor, face = (directory / name for name in ('wearer.unity', 'donor.unity', 'baked-face.unity'))
                body_raw = costume_fixture(platform=body_platform, body_owner=207)
                wearer.write_bytes(body_raw)
                donor.write_bytes(body_raw)
                environment = UnityPy.load(bundle([(name + '.assets', helper.scene(name, 207, face_platform))
                                                    for name in ('Face', 'Eyes')]))
                for obj in environment.objects:
                    if obj.type.name == 'Texture2D':
                        tree = obj.read_typetree()
                        tree['image data'] = pixels
                        obj.save_typetree(tree)
                face_raw = environment.file.save(packer='original')
                face.write_bytes(face_raw)
                original_objects = serialized_objects(face_raw)
                original_textures = [bytes(obj.read().get_image_data()) for obj in UnityPy.load(face_raw).objects
                                     if obj.type.name == 'Texture2D']
                self.assertEqual(original_textures, [pixels, pixels])

                # An existing saved association previews the exact opposite-platform face.
                sidecar = directory / viewer_transplants.COMPANION_HINT
                face_sha256 = hashlib.sha256(face_raw).hexdigest()
                sidecar.write_text(json.dumps({'version': 1,
                    'body': {'file': wearer.name, 'sha256': hashlib.sha256(body_raw).hexdigest()},
                    'companions': [{'file': face.name, 'sha256': face_sha256}]}))
                associated = model_viewer.prepare([str(wearer)], rigged=True,
                    face_context={'enabled': True, 'allow_download': False})
                verified = model_viewer.get_editing_companions(associated['id'])
                self.assertEqual([(row['path'], row['sha256']) for row in verified], [(str(face), face_sha256)])
                sidecar.unlink()

                # The normal picker selects the body and loose face together.
                # Only reopening the graft relies on its saved companion hint.
                selected = [str(wearer), str(face)]
                preview = model_viewer.prepare(selected, rigged=True, face_context={'enabled': False})
                self.assertEqual(model_viewer.get_editing_companions(preview['id']), [])
                token = preview['id']
                model_edits.register_session(token, selected, preview['rig'])

                for iteration in range(2):
                    request = viewer_transplants.validate_request(self.request(token=token, donor=str(donor),
                        operation='part', partRoot='BreastSize'))
                    job = Job(secrets.token_hex(6), 'viewer_transplant')
                    viewer_transplants.run_transplant(job, request, output_root=self.root / 'modded/viewer',
                                                      cache_root=self.root / '.viewer-cache')
                    self.assertEqual(len(job.output_paths()), 1)
                    output = Path(job.output_paths()[0])
                    self.assertEqual(viewer_transplants._platform(output), body_platform)
                    hint = json.loads((output.parent / viewer_transplants.COMPANION_HINT).read_text())
                    self.assertEqual(hint['body']['sha256'], hashlib.sha256(output.read_bytes()).hexdigest())
                    self.assertEqual(len(hint['companions']), 1)
                    companion = hint['companions'][0]
                    copied = output.parent / companion['file']
                    rewritten = copied.read_bytes()
                    self.assertEqual(companion['sha256'], hashlib.sha256(rewritten).hexdigest())
                    self.assertEqual(viewer_transplants._platform(copied), body_platform)
                    self.assertEqual(serialized_objects(rewritten), original_objects)
                    self.assertEqual([bytes(obj.read().get_image_data()) for obj in UnityPy.load(rewritten).objects
                                      if obj.type.name == 'Texture2D'], original_textures)

                    selected = [str(output)]
                    reopened = model_viewer.prepare(selected, rigged=True,
                        face_context={'enabled': True, 'allow_download': False, 'library_roots': [str(directory)]})
                    verified = model_viewer.get_editing_companions(reopened['id'])
                    self.assertEqual([(row['path'], row['sha256']) for row in verified],
                                     [(str(copied), companion['sha256'])], iteration)
                    token = reopened['id']
                    model_edits.register_session(token, selected, reopened['rig'], companions=verified)

                self.assertIsNone(viewer_mod_sources._model_facts(rewritten)['owner'])
                context = model_edits.mod_source_context(token)
                exported = model_edits.export(token, self.request()['state'], self.root / 'install-preview', allow_empty=True)
                exported['metadata'] = {}  # Identify this face by its prefabs, without a costume hint.
                body_export, face_inputs = viewer_mod_flow._package_inputs(context, exported)
                records = viewer_mod_package._verified_face_companions(body_export, face_inputs)
                self.assertEqual([(row['owner'], row['platform']) for row in records],
                                 [(207, 'android' if body_platform == 13 else 'ios')])
                self.assertEqual(wearer.read_bytes(), body_raw)
                self.assertEqual(donor.read_bytes(), body_raw)
                self.assertEqual(face.read_bytes(), face_raw)
                self.assertEqual(viewer_transplants._platform(face), face_platform)

    def test_concrete_wrong_face_rejected_before_part_graft_with_names_and_platforms(self):
        self.source.write_bytes(costume_fixture(platform=9)); self.donor.write_bytes(costume_fixture(platform=9))
        rig = model_viewer.prepare([str(self.source)], rigged=True, face_context={'enabled':False})['rig']
        face = self.source.with_name('android-face.unity'); face.write_bytes(bundle_fixture(platform=13))
        model_edits.register_session(self.token, [str(self.source)], rig,
            companions=[{'path':str(face), 'sha256':hashlib.sha256(face.read_bytes()).hexdigest(), 'sourceIndex':1}])
        request = viewer_transplants.validate_request(self.request(operation='part', partRoot='BreastSize'))
        job = Job(secrets.token_hex(6), 'viewer_transplant')
        with patch('webtools.tools.costume.run_costume_part_transplant') as graft:
            with self.assertRaises(ValueError) as failure:
                viewer_transplants.run_transplant(job, request, output_root=self.root / 'modded/viewer', cache_root=self.root / '.viewer-cache')
            graft.assert_not_called()
        self.assertIn('wearer.unity', str(failure.exception)); self.assertIn('android-face.unity', str(failure.exception))
        self.assertIn('iOS (9)', str(failure.exception)); self.assertIn('Android (13)', str(failure.exception))
        self.assertEqual(job.output_paths(), [])

    def test_ambiguous_or_unsupported_platform_is_specific_without_retagging(self):
        from test_model_faces import bundle
        first = UnityPy.load(bundle_fixture(platform=9)); second = UnityPy.load(bundle_fixture(platform=13))
        mixed = bundle([('ios.assets', first.assets[0].save()), ('android.assets', second.assets[0].save())])
        with self.assertRaisesRegex(ValueError, "mixed.unity.*ambiguous.*iOS.*Android"):
            viewer_transplants._platform('mixed.unity', environment=UnityPy.load(mixed))
        raw = bundle_fixture(platform=5)
        with self.assertRaisesRegex(ValueError, "desktop.unity.*unsupported.*5"):
            viewer_transplants._platform('desktop.unity', environment=UnityPy.load(raw))

    def test_runtime_receipt_binds_the_published_output_and_original_sources(self):
        validated = viewer_transplants.validate_request(self.request())
        job = Job(secrets.token_hex(6), 'viewer_transplant')
        physics_cache = self.root / 'extracted/game-models'
        observed = {}
        def record(output, **values):
            self.assertTrue(Path(output).is_file())
            self.assertFalse(any(p.name == 'inputs' for p in Path(output).parents))
            self.assertEqual(Path(values['donor_path']), self.donor)
            self.assertEqual(values['donor_sha256'], hashlib.sha256(self.raw).hexdigest())
            self.assertEqual(values['cache_root'], physics_cache)
            self.assertIsNone(values['donor_member'])
            observed.update(values)
        with patch('webtools.core.viewer_physics_runtime.record_transplant', side_effect=record):
            viewer_transplants.run_transplant(job, validated, output_root=self.root / 'modded/viewer',
                cache_root=self.root / '.viewer-cache', repo_root=self.root, physics_cache_root=physics_cache)
        self.assertEqual(len(job.output_paths()), 1)
        self.assertEqual(observed['operation'], 'costume')
        self.assertEqual(observed['wearer_source'], validated['sourceIndex'])
        self.assertIsInstance(observed['component_origins'], list)

    def test_failed_runtime_receipt_does_not_publish_a_partial_graft(self):
        validated = viewer_transplants.validate_request(self.request())
        job = Job(secrets.token_hex(6), 'viewer_transplant')
        output_root = self.root / 'modded/viewer'
        with patch('webtools.core.viewer_physics_runtime.record_transplant', side_effect=ValueError('The donor changed')):
            with self.assertRaisesRegex(ValueError, 'donor changed'):
                viewer_transplants.run_transplant(job, validated, output_root=output_root,
                    cache_root=self.root / '.viewer-cache', repo_root=self.root)
        self.assertEqual(job.output_paths(), [])
        self.assertEqual(list(output_root.glob('transplant-*')), [])
        self.assertEqual(self.source.read_bytes(), self.raw)
        self.assertEqual(self.donor.read_bytes(), self.raw)

    def test_inspection_returns_real_donor_part_roots(self):
        result = viewer_transplants.inspect_donor(str(self.donor), cache_root=self.root / ".viewer-cache")
        self.assertIn("BreastSize", [part["value"] for part in result["parts"]])
        self.assertEqual(result["platform"], 13)
        self.assertEqual(self.donor.read_bytes(), self.raw)

    def selected_request(self, **changes):
        inspected = viewer_transplants.inspect_donor(str(self.donor), cache_root=self.root / ".viewer-cache")
        return self.request(operation="part", partSelectionMode="bones", partRoots=["LeftArm", "RightLeg"],
            includeDescendants=True, triangleIndices=[], donorSha256=inspected["sha256"],
            donorSelectionFingerprint=inspected["selectionFingerprint"],
            donorRenderer=inspected["geometry"]["renderer"], donorMesh=inspected["geometry"]["mesh"], **changes)

    def output_mesh(self, path):
        import costume_part_transplant as part
        env = UnityPy.load(str(path)); objects, index = part._index(env)
        renderer = part._body_smr(objects).read_typetree()
        return index[renderer["m_Mesh"]["m_PathID"]].read_typetree()

    def test_complete_bone_hierarchy_and_original_skin_are_available(self):
        result = viewer_transplants.inspect_donor(str(self.donor), cache_root=self.root / ".viewer-cache")
        rows = {row["value"]: row for row in result["parts"]}
        self.assertEqual(set(rows), set(result["geometry"]["boneNames"]))
        self.assertEqual(rows["LeftForeArm"]["parent"], "LeftArm")
        self.assertEqual(rows["LeftHandIndex1"]["parent"], "LeftHand")
        self.assertEqual(rows["LeftHandIndex1"]["depth"], rows["LeftArm"]["depth"] + 3)
        self.assertEqual(rows["LeftArm"]["bones"], ["LeftArm", "LeftForeArm", "LeftHand", "LeftHandIndex1"])
        self.assertEqual(rows["Move"]["ownVertices"], 0)
        self.assertEqual(rows["Move"]["vertices"], 60)
        self.assertEqual(len(result["geometry"]["skin"]), 60)
        self.assertEqual(result["geometry"]["skin"][0], [[8, 1.], [0, 0.], [0, 0.], [0, 0.]])
        self.assertEqual(result["sha256"], hashlib.sha256(self.raw).hexdigest())

    def test_explicit_renderer_identity_is_kept_when_two_renderers_share_one_mesh(self):
        env = UnityPy.load(self.raw)
        original = next(obj for obj in env.objects if obj.type.name == 'SkinnedMeshRenderer')
        sibling = copy.copy(original); sibling.path_id = 1000; original.assets_file.objects[1000] = sibling
        tree = copy.deepcopy(original.read_typetree()); tree['m_Bones'].reverse(); sibling.save_typetree(tree)
        self.donor.write_bytes(env.file.save())
        result = viewer_transplants.inspect_donor(str(self.donor), renderer='1000', cache_root=self.root / '.viewer-cache')
        self.assertEqual(result['geometry']['renderer'], '1000')
        self.assertEqual(result['geometry']['mesh'], '1')
        self.assertEqual(result['geometry']['boneNames'][0], 'BreastSize')
        self.assertEqual(result['geometry']['boneNames'][-1], 'Move')
        indices = {row['value']: row['index'] for row in result['parts']}
        self.assertEqual(indices['BreastSize'], 0)
        self.assertEqual(indices['Move'], 19)

    def test_rigid_accessory_has_exact_preview_and_selectable_source_faces(self):
        from test_graft_rigid import rigid_fixture

        raw = rigid_fixture().file.save(packer="original")
        self.donor.write_bytes(raw)
        cache = self.root / ".viewer-cache"
        default = viewer_transplants.inspect_donor(str(self.donor), cache_root=cache)
        self.assertFalse(default["geometry"].get("rigid", False))
        rows = {row["label"]: row for row in default["renderers"]}
        accessory = rows["Neutral ornament"]
        self.assertTrue(accessory["rigid"])
        self.assertNotIn("reason", accessory)
        lower = viewer_transplants.inspect_donor(str(self.donor), cache_root=cache, operation="lower")
        self.assertFalse(any(row.get("rigid") for row in lower["renderers"]))

        selected = viewer_transplants.inspect_donor(str(self.donor), cache_root=cache, renderer=accessory["value"])
        geometry = selected["geometry"]
        self.assertTrue(geometry["rigid"])
        self.assertEqual(geometry["anchor"], "Head")
        self.assertEqual(geometry["triangles"], [[0, 1, 2]])
        self.assertEqual(selected["parts"], [])
        preview = model_viewer.prepare([str(self.donor)], rigged=True, face_context={"enabled": False, "allow_download": False})
        glb = model_viewer.get_model(preview["id"])
        length, = struct.unpack_from("<I", glb, 12)
        document = json.loads(glb[20:20 + length])
        primitives = [item["extras"]["viewerMesh"] for mesh in document["meshes"] for item in mesh["primitives"]
                      if item.get("extras", {}).get("viewerMesh", {}).get("renderer") == geometry["renderer"]]
        self.assertEqual([(mesh["mesh"]["source"], mesh["mesh"]["id"], mesh["firstFace"], mesh["faceCount"])
                          for mesh in primitives], [(0, geometry["mesh"], 0, 1)])

        request = self.request(operation="part", partSelectionMode="triangles", triangleIndices=[0],
                               donorSha256=selected["sha256"], donorSelectionFingerprint=selected["selectionFingerprint"],
                               donorRenderer=geometry["renderer"], donorMesh=geometry["mesh"])
        verified = viewer_transplants.validate_request(request)
        self.assertEqual((verified["donorRenderer"], verified["triangleIndices"], verified["partBones"]),
                         (geometry["renderer"], [0], []))
        with self.assertRaisesRegex(ValueError, "outside the original donor mesh"):
            viewer_transplants.validate_request({**request, "triangleIndices": [1]})
        with self.assertRaisesRegex(ValueError, "variant or mesh changed"):
            viewer_transplants.validate_request({**request, "donorSelectionFingerprint": "0" * 64})
        with self.assertRaisesRegex(ValueError, "Select donor faces for a rigid accessory"):
            viewer_transplants.validate_request({**request, "partSelectionMode": "bones", "partRoot": "Head",
                                                 "triangleIndices": []})
        self.assertEqual(self.donor.read_bytes(), raw)

        self.donor.write_bytes(rigid_fixture(attached=False).file.save(packer="original"))
        unsupported = viewer_transplants.inspect_donor(str(self.donor), cache_root=cache)
        loose = next(row for row in unsupported["renderers"] if row["value"] == accessory["value"])
        self.assertIn("bone hierarchy", loose["reason"])
        with self.assertRaisesRegex(ValueError, "bone hierarchy"):
            viewer_transplants.inspect_donor(str(self.donor), cache_root=cache, renderer=loose["value"])

    def test_multiple_roots_copy_the_union_with_real_children_once(self):
        import costume_part_transplant as part
        request = self.selected_request()
        request["partRoots"] += ["LeftHand"]  # overlapping roots do not duplicate geometry
        validated = viewer_transplants.validate_request(request)
        self.assertEqual(validated["partBones"], ["RightLeg", "RightFoot", "LeftArm", "LeftForeArm", "LeftHand", "LeftHandIndex1"])
        output = self.run_graft(request)
        self.assertEqual(sum(len(group) for group in part.submesh_triangles(self.output_mesh(output))), 26)

    def test_turning_off_child_selection_copies_only_the_selected_bones(self):
        import costume_part_transplant as part
        request = self.selected_request(); request["includeDescendants"] = False
        validated = viewer_transplants.validate_request(request)
        self.assertEqual(validated["partBones"], ["RightLeg", "LeftArm"])
        output = self.run_graft(request)
        self.assertEqual(sum(len(group) for group in part.submesh_triangles(self.output_mesh(output))), 22)

    def test_separate_surface_patches_preserve_exact_source_uvs(self):
        import costume_part_transplant as part
        request = self.selected_request(); request.update(partSelectionMode="triangles", triangleIndices=[0, 5, 19])
        output = self.run_graft(request)
        result = self.output_mesh(output)
        self.assertEqual(sum(len(group) for group in part.submesh_triangles(result)), 23)
        source = self.output_mesh(self.donor)
        def uv(tree):
            import numpy as np
            count, channels, strides, starts, _ = part.stream_layout(tree)
            raw = np.frombuffer(bytes(tree["m_VertexData"]["m_DataSize"]), np.uint8)
            return part.read_attr(raw, 4, channels, strides, starts, count)
        import numpy as np
        np.testing.assert_array_equal(uv(result)[60:], uv(source)[[0, 1, 2, 15, 16, 17, 57, 58, 59]])

    def test_surface_patches_bake_each_source_texture_into_original_game_material(self):
        import costume_part_transplant as part
        env = UnityPy.load(self.raw); objects, index = part._index(env)
        asset = index[13].assets_file
        for old_id, new_id in ((13, 1000), (14, 1001)):
            obj = copy.copy(index[old_id]); obj.path_id = new_id; asset.objects[new_id] = obj
            tree = copy.deepcopy(index[old_id].read_typetree())
            tree['m_Name'] = 'Second Donor Material' if old_id == 13 else 'Second Donor Texture'
            if old_id == 13:
                tree['m_SavedProperties']['m_TexEnvs'][0][1]['m_Texture']['m_PathID'] = 1001
            obj.save_typetree(tree)
        texture = asset.objects[1001].read_typetree()
        texture.update(m_Width=2, m_Height=2, m_TextureFormat=4,
                       m_MipCount=1, m_CompleteImageSize=16)
        texture['image data'] = bytes((20, 180, 60, 255)) * 4
        texture['m_StreamData'] = {'offset': 0, 'size': 0, 'path': ''}
        asset.objects[1001].save_typetree(texture)
        mesh = index[1].read_typetree(); first = copy.deepcopy(mesh['m_SubMeshes'][0]); second = copy.deepcopy(first)
        first['indexCount'] = 30; second.update(firstByte=60, indexCount=30)
        mesh['m_SubMeshes'] = [first, second]; index[1].save_typetree(mesh)
        renderer = index[12].read_typetree(); renderer['m_Materials'].append({'m_FileID': 0, 'm_PathID': 1000})
        index[12].save_typetree(renderer)
        self.donor.write_bytes(env.file.save())
        donor_raw = self.donor.read_bytes()
        request = self.selected_request(); request.update(partSelectionMode='triangles', triangleIndices=[0, 19])
        job = Job(secrets.token_hex(6), 'viewer_transplant')
        viewer_transplants.run_transplant(job, viewer_transplants.validate_request(request),
            output_root=self.root / 'modded/viewer', cache_root=self.root / '.viewer-cache')
        output = Path(job.output_paths()[0]); saved = UnityPy.load(str(output)); saved_objects, saved_index = part._index(saved)
        result_renderer = part._body_smr(saved_objects).read_typetree()
        result_mesh = saved_index[result_renderer['m_Mesh']['m_PathID']].read_typetree()
        self.assertEqual([len(group) for group in part.submesh_triangles(result_mesh)], [22])
        materials = [saved_index[p['m_PathID']].read_typetree() for p in result_renderer['m_Materials']]
        self.assertEqual([m['m_Name'] for m in materials], ['Neutral AS Member test material'])
        self.assertEqual(result_renderer['m_Materials'], [{'m_FileID': 0, 'm_PathID': 13}])
        self.assertEqual(materials[0]['m_Shader'], index[13].read_typetree()['m_Shader'])
        tex_id = dict(materials[0]['m_SavedProperties']['m_TexEnvs'])['_MainTex']['m_Texture']['m_PathID']
        atlas = saved_index[tex_id].read().image.convert('RGBA')
        count, channels, strides, starts, _ = part.stream_layout(result_mesh)
        import numpy as np
        uv = part.read_attr(np.frombuffer(bytes(result_mesh['m_VertexData']['m_DataSize']), np.uint8),
                            4, channels, strides, starts, count)
        # Sample inside the donor's second patch using its saved, remapped UVs.
        face = part.submesh_triangles(result_mesh)[0][-1]
        u, v = uv[face, :2].mean(axis=0)
        x = min(atlas.width - 1, max(0, int(u * atlas.width)))
        y = min(atlas.height - 1, max(0, int((1 - v) * atlas.height)))
        self.assertEqual(atlas.getpixel((x, y)), (20, 180, 60, 255))
        self.assertEqual(self.donor.read_bytes(), donor_raw)
        self.assertEqual(self.source.read_bytes(), self.raw)

    def test_surface_and_bone_selections_are_bound_to_the_original_donor(self):
        valid = self.selected_request()
        for changes in ({"donorSha256": "0" * 64}, {"donorSelectionFingerprint": "0" * 64}, {"donorSelectionFingerprint": ""},
                        {"variant": "unmasked"}, {"donorMesh": "123456"}, {"donorRenderer": "1"},
                        {"partRoots": ["NoSuchBone"]}, {"partRoots": ["LeftArm", "LeftArm"]},
                        {"includeDescendants": 1}, {"donorSha256": ""}, {"donorMesh": ""},
                        {"partSelectionMode": "triangles", "triangleIndices": []},
                        {"partSelectionMode": "triangles", "triangleIndices": [20]},
                        {"partSelectionMode": "triangles", "triangleIndices": [0, 0]},
                        {"partSelectionMode": "triangles", "triangleIndices": [True]},
                        {"partSelectionMode": "triangles", "triangleIndices": [0.0]},
                        {"partSelectionMode": "triangles", "triangleIndices": [-1]},
                        {"partSelectionMode": "triangles", "triangleIndices": list(range(200001))}):
            with self.subTest(changes=changes.keys()), self.assertRaises(ValueError):
                viewer_transplants.validate_request({**valid, **changes})
        self.assertFalse((self.root / "modded").exists())
        self.assertEqual(self.source.read_bytes(), self.raw)
        self.assertEqual(self.donor.read_bytes(), self.raw)

    def test_zip_surface_selection_uses_the_zip_identity_and_one_selected_model(self):
        archive = self.donor.with_suffix(".zip")
        with zipfile.ZipFile(archive, "w") as output:
            output.writestr("costume.unity", self.raw)
        self.donor = archive
        request = self.selected_request(); request.update(partSelectionMode="triangles", triangleIndices=[0, 19])
        self.assertEqual(request["donorSha256"], hashlib.sha256(archive.read_bytes()).hexdigest())
        validated = viewer_transplants.validate_request(request)
        self.assertEqual(validated["triangleIndices"], [0, 19])
        self.assertEqual(validated["donorRaw"], archive.read_bytes())

    def test_invalid_cut_values_and_extra_paths_are_rejected_before_writes(self):
        for changes in ({"cutLow": 1., "cutHigh": .5}, {"cutLow": float("nan")},
                        {"cutHigh": True}, {"out_dir": "/tmp/attacker"}, {"operation": "unknown"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                viewer_transplants.validate_request(self.request(**changes))
        self.assertFalse((self.root / "modded").exists())

    def test_colour_matching_is_opt_in_and_options_are_strict(self):
        defaults = viewer_transplants.validate_request(self.request())
        self.assertFalse(defaults["matchSkin"])
        self.assertTrue(defaults["skinOnly"])
        self.assertTrue(defaults["reuseEmptyUV"])
        self.assertFalse(defaults["relocateEmptyUV"])
        self.assertTrue(defaults["upscaleTexturesForUVReuse"])
        self.assertIsNone(defaults["uvPlacement"])
        for changes in ({"matchSkin": "false"}, {"skinOnly": 1}, {"selectionScope": "all"},
                        {"donorRenderer": "not-a-renderer"}, {"excludeAccessories": None},
                        {"reuseEmptyUV": "false"}, {"reuseEmptyUV": 0}, {"reuseEmptyUV": 1},
                        {"reuseEmptyUV": None}, {"reuseEmptyUV": []}, {"relocateEmptyUV": "false"},
                        {"relocateEmptyUV": 0}, {"relocateEmptyUV": 1}, {"relocateEmptyUV": None},
                        {"relocateEmptyUV": []}, {"reuseEmptyUV": False, "relocateEmptyUV": True},
                        *({"upscaleTexturesForUVReuse": value} for value in ("false", 0, 1, None, [], {}))):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                viewer_transplants.validate_request(self.request(**changes))

    def test_donor_bytes_are_snapshotted_before_the_background_job(self):
        validated = viewer_transplants.validate_request(self.request())
        self.donor.write_bytes(b"changed after donor selection")
        self.assertEqual(validated["donorRaw"], self.raw)
        job = Job(secrets.token_hex(6), "viewer_transplant")
        viewer_transplants.run_transplant(job, validated,
            output_root=self.root / "modded/viewer", cache_root=self.root / ".viewer-cache")
        self.assertEqual(len(job.output_paths()), 1)
        self.assertEqual(self.source.read_bytes(), self.raw)

    def test_ios_installer_graft_replaces_only_the_declared_body(self):
        from test_model_faces import FaceTests, bundle
        from webtools.core import viewer_archive

        archive = self.root / "extracted/legacy-ios.zip"
        body = costume_fixture(platform=9, body_owner=207)
        self.donor.write_bytes(body)
        face_author = FaceTests()
        face_author.UnityPy = UnityPy
        members = {
            "costume.unity": body,
            "existing-face.unity": bundle([("Eyes.assets", face_author.scene("Eyes", 207, 13))]),
            "thumbnail.unity": bundle_fixture(platform=13),
            "modinstall.txt": (b"chara_id=207\ncostume_file='costume.unity'\n"
                               b"costume_facedynamic_file='existing-face.unity'\n"
                               b"thumbnail_file='thumbnail.unity'\n"),
        }
        with zipfile.ZipFile(archive, "w") as writer:
            for name, raw in members.items():
                writer.writestr(name, raw)
        original = archive.read_bytes()
        cache = self.root / ".viewer-cache"
        with viewer_archive.expand_inputs([str(archive)], cache) as expanded:
            self.assertEqual([expanded.archive_members[path] for path in expanded.paths],
                             ["costume.unity", "existing-face.unity"])
            rig = model_viewer.prepare(expanded.paths, rigged=True, face_context={"enabled": False})["rig"]
            model_edits.register_session(self.token, expanded.paths, rig, originals=[str(archive)],
                                         origins=expanded.origins, archive_members=expanded.archive_members)
        request = viewer_transplants.validate_request(self.request(operation="part", partRoot="BreastSize"))
        job = Job(secrets.token_hex(6), "viewer_transplant")
        viewer_transplants.run_transplant(job, request, output_root=self.root / "modded/viewer",
                                          cache_root=cache, repo_root=self.root)
        self.assertEqual(len(job.output_paths()), 1)
        receipts = list((cache / "viewer-derived-physics").glob("*.json"))
        self.assertEqual(len(receipts), 1)
        self.assertEqual(json.loads(receipts[0].read_text())["sources"][0]["member"], "costume.unity")
        self.assertEqual(archive.read_bytes(), original)
        self.assertEqual(self.donor.read_bytes(), body)
        with zipfile.ZipFile(job.output_paths()[0]) as result:
            self.assertEqual(result.namelist(), list(members))
            changed = result.read("costume.unity")
            self.assertNotEqual(changed, body)
            self.assertEqual({int(asset.target_platform) for asset in UnityPy.load(changed).assets}, {9})
            for name in ("existing-face.unity", "thumbnail.unity", "modinstall.txt"):
                self.assertEqual(result.read(name), members[name])

    def test_face_inside_the_wearer_archive_is_read_for_a_head_mesh_part_graft(self):
        """The archive keeps its face; the part graft still reads its eye and mouth UVs."""
        from test_model_faces import FaceTests, bundle
        from webtools.core import viewer_archive
        from webtools.tools import costume
        import graft_game_compat

        archive = self.root / "extracted/zipped-face.zip"
        body = costume_fixture(platform=9, body_owner=207)
        self.donor.write_bytes(body)
        face_author = FaceTests()
        face_author.UnityPy = UnityPy
        members = {
            "costume.unity": body,
            "existing-face.unity": bundle([("Eyes.assets", face_author.scene("Eyes", 207, 13))]),
            "thumbnail.unity": bundle_fixture(platform=13),
            "modinstall.txt": (b"chara_id=207\ncostume_file='costume.unity'\n"
                               b"costume_facedynamic_file='existing-face.unity'\n"
                               b"thumbnail_file='thumbnail.unity'\n"),
        }
        with zipfile.ZipFile(archive, "w") as writer:
            for name, raw in members.items():
                writer.writestr(name, raw)
        cache = self.root / ".viewer-cache"
        with viewer_archive.expand_inputs([str(archive)], cache) as expanded:
            rig = model_viewer.prepare(expanded.paths, rigged=True, face_context={"enabled": False})["rig"]
            model_edits.register_session(self.token, expanded.paths, rig, originals=[str(archive)],
                                         origins=expanded.origins, archive_members=expanded.archive_members)
        seen = []
        real = costume.run_costume_part_transplant
        staging = patch.object(viewer_transplants, "_archive_face_inputs", wraps=viewer_transplants._archive_face_inputs)

        def graft(job, params):
            # What a head-mesh target asks for. The staged copies are removed
            # with the job inputs: read them now.
            faces = params["face_companions"]
            self.assertTrue(callable(faces))
            self.assertEqual(staged.call_count, 0, "nothing is extracted before the graft asks")
            for path in faces():
                seen.append((Path(path).read_bytes(),
                             len(graft_game_compat.companion_footprints([UnityPy.load(path)]))))
            self.assertEqual(faces(), faces())
            self.assertEqual(staged.call_count, 1, "the archive is read once")
            return real(job, params)

        request = viewer_transplants.validate_request(self.request(operation="part", partRoot="BreastSize"))
        job = Job(secrets.token_hex(6), "viewer_transplant")
        with staging as staged, patch.object(costume, "run_costume_part_transplant", side_effect=graft):
            viewer_transplants.run_transplant(job, request, output_root=self.root / "modded/viewer", cache_root=cache)
        self.assertEqual([raw for raw, _ in seen], [members["existing-face.unity"]],
                         "only the archive's face is read; the thumbnail is not a face")
        self.assertGreater(seen[0][1], 0, "its renderers give eye/mouth UV footprints")
        with zipfile.ZipFile(job.output_paths()[0]) as result:
            self.assertEqual(result.namelist(), list(members))
            self.assertEqual(result.read("existing-face.unity"), members["existing-face.unity"])

        # A Body graft never asks: the archive's members are not extracted or parsed.
        request = viewer_transplants.validate_request(self.request(operation="part", partRoot="BreastSize"))
        job = Job(secrets.token_hex(6), "viewer_transplant")
        with staging as staged:
            viewer_transplants.run_transplant(job, request, output_root=self.root / "modded/viewer", cache_root=cache)
        self.assertEqual(len(job.output_paths()), 1)
        self.assertEqual(staged.call_count, 0)

    def test_archive_members_above_the_face_limit_are_skipped_not_refused(self):
        from test_model_faces import FaceTests, bundle
        face_author = FaceTests()
        face_author.UnityPy = UnityPy
        face = bundle([("Eyes.assets", face_author.scene("Eyes", 207, 13))])
        archive = self.root / "wearer-with-motion.zip"
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as writer:
            writer.writestr("costume.unity", costume_fixture(platform=9, body_owner=207))
            writer.writestr("dance.unity", bytes(len(face) + 1))
            writer.writestr("existing-face.unity", face)
        sources = [{"name": name, "container": 0, "member": name}
                   for name in ("costume.unity", "dance.unity", "existing-face.unity")]
        context = {"sources": sources, "containers": [{"name": archive.name, "sha256": "0" * 64}]}
        with patch.object(viewer_transplants, "FACE_PREVIEW_BYTES", len(face)):
            paths = viewer_transplants._archive_face_inputs(context, {"preview_paths": [str(archive)]}, 0,
                                                            self.root / "archive-faces")
        self.assertEqual([path.read_bytes() for path in paths], [face])
        self.assertEqual(sorted(path.name for path in (self.root / "archive-faces").iterdir()), ["archive-face-2.unity"])

    def test_paired_target_archive_is_refused_instead_of_leaving_stale_models(self):
        archive = self.root / "extracted/paired.zip"
        with zipfile.ZipFile(archive, "w") as output:
            output.writestr("android.unity", self.raw)
            output.writestr("ios.unity", self.raw)
        context = model_edits.mod_source_context(self.token)
        context["containers"][0]["raw"] = archive.read_bytes()
        context["sources"][0]["member"] = "android.unity"
        with patch.object(model_edits, "mod_source_context", return_value=context), self.assertRaisesRegex(ValueError, "Paired platform"):
            viewer_transplants.validate_request(self.request())

    def test_mismatched_platform_donor_does_not_publish_a_result(self):
        self.donor.write_bytes(bundle_fixture(platform=9))
        request = viewer_transplants.validate_request(self.request())
        job = Job(secrets.token_hex(6), "viewer_transplant")
        with self.assertRaisesRegex(ValueError, "matching Unity platforms"):
            viewer_transplants.run_transplant(job, request,
                output_root=self.root / "modded/viewer", cache_root=self.root / ".viewer-cache")
        self.assertEqual(job.output_paths(), [])
        self.assertFalse(any((self.root / "modded/viewer").glob(".viewer-transplant-*")))
        self.assertEqual(self.source.read_bytes(), self.raw)


if __name__ == "__main__":
    unittest.main()
