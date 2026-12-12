"""Optional stage previews preserve the complete game import."""
from copy import deepcopy
from hashlib import sha256
import json
import os
import sys
import tempfile
from pathlib import Path
from types import ModuleType
import unittest
from unittest.mock import Mock, patch

from webtools.core import cri_audio_decode, mv_studio, mv_studio_actor_cache, mv_studio_game, mv_studio_quality


class StagePreviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.history = []
        self.download_flags = []
        self.missing = set()
        self.failed = set()
        self.quality = {"values": {"rendering_resolution": 720}}
        light = self.track("light", "lighting")
        light["events"].extend([
            dict(light["events"][0], id="held-light", start=-2.0, duration=2.0),
            dict(light["events"][0], id="future-light", start=4.0),
        ])
        late_light = self.track("late-light", "lighting")
        late_light["events"][0]["start"] = 5.0
        self.tracks = [
            self.track("live", "camera", binding="/EntryPoint/Live/MainCamera"),
            self.track("unbound", "camera"),
            self.track("other-camera", "camera", binding="/EntryPoint/Live/Other"),
            light,
            self.track("audience", "crowd", nativeClass="LivePenlightTrack",
                       binding="/EntryPoint/Live/Stages/MainStage/Effect/aud_root/aud_01"),
            late_light,
            self.track("muted-light", "lighting", muted=True),
            self.track("mouth", "mouth"),
        ]
        self.selection = {
            "name": "Stage fixture", "region": "gl", "platform": "android", "liveId": 10, "assetId": 11,
            "timeline": self.asset("timeline"),
            "stage": {
                "name": "Original stage", "sceneName": "native_stage",
                "model": self.asset("stage"), "effect": self.asset("effect"),
                "props": self.asset("props"), "background": self.asset("background"),
            },
            "performers": [{"position": 1, "memberId": 210, "model": self.asset("actor")}],
            "audio": {"cue": "song", "acb": self.asset("audio")},
        }
        self.addCleanup(patch.stopall)
        patch.object(mv_studio_game, "resolve", return_value=self.selection).start()
        patch.object(mv_studio_game, "load_asset", side_effect=self.load_asset).start()
        patch.object(mv_studio_quality, "read_quality", side_effect=lambda *a, **kw: deepcopy(self.quality)).start()
        patch.object(mv_studio_actor_cache, "open_cache", return_value=None).start()
        patch.object(mv_studio, "_root", return_value=self.root).start()
        patch.object(mv_studio, "_timeline", side_effect=lambda path, **_: (path.read_bytes(), {
            "duration": 12.0, "tracks": deepcopy(self.tracks),
        })).start()
        patch.object(mv_studio, "_preview", side_effect=self.preview).start()
        patch.object(mv_studio, "_motion", side_effect=self.motion).start()
        patch.object(cri_audio_decode, "decode_cue").start()
        patch.object(mv_studio, "_song_audio", return_value={"url": "/api/mv-studio/media/test.wav", "duration": 14.0}).start()
        patch.object(mv_studio, "_register", side_effect=lambda project, native: {
            **project, "token": native.hex(), "nativeTimeline": True,
        }).start()

    @staticmethod
    def asset(name):
        return {"table": "test-assets", "asset": name, "available": True}

    @staticmethod
    def track(identity, kind, **fields):
        return {
            "id": identity, "kind": kind, "label": identity,
            "events": [{"id": identity + "-event", "start": 0.0, "duration": 12.0,
                        "values": {"keyframes": [{"time": 0, "position": [1, 2, 3]}]}}],
            **fields,
        }

    def load_asset(self, root, descriptor, *, download, deadline):
        name = descriptor["asset"]
        self.download_flags.append(download)
        self.history.append(("load", name))
        return None if name in self.missing else name.encode()

    def preview(self, path, **kwargs):
        name = path.read_bytes().decode()
        self.history.append(("preview", name))
        if name in self.failed:
            raise ValueError("Invalid preview")
        media = sha256(name.encode()).hexdigest()[:32]
        return f"/api/mv-studio/media/{media}.glb", {}

    def motion(self, *args):
        self.history.append(("motion", "actor"))
        return [], {"bodySegments": []}

    def import_game(self, **kwargs):
        return mv_studio.load_game(self.root, region="gl", platform="android", live_id=10,
                                   asset_id=11, language="en", **kwargs)

    def test_project_source_records_the_resolved_deck_and_suit_sources(self):
        self.selection["deck"] = {"deckType": 1, "userId": 7, "saved": True}
        self.selection["performers"][0].update(costumeId=102111001, viewStatus=1, suitSource="deck", attachKey="c1")
        source = self.import_game()["source"]
        self.assertEqual((source["kind"], source["liveId"], source["assetId"]), ("game", 10, 11))
        self.assertEqual(source["deck"], {"deckType": 1, "userId": 7, "saved": True})
        self.assertEqual(source["suits"], [{"position": 1, "memberId": 210, "costumeId": 102111001, "viewStatus": 1,
                                            "suitSource": "deck", "attachKey": "c1"}])

    def test_snapshot_is_detached_before_cast_and_uses_existing_download_consent(self):
        baseline = self.import_game(download=True)
        original_history = self.history[:]
        self.history.clear()
        self.download_flags.clear()
        received = []

        def on_stage(snapshot):
            self.assertEqual(self.history, original_history[:original_history.index(("load", "actor"))])
            self.assertEqual(set(snapshot), {"duration", "stage", "assets", "tracks", "quality", "source"})
            self.assertEqual(snapshot["source"], {"kind": "game"})
            self.assertEqual([track["id"] for track in snapshot["tracks"]], ["light", "audience"])
            self.assertEqual([event["id"] for event in snapshot["tracks"][0]["events"]], ["light-event", "held-light"])
            self.assertEqual([asset["kind"] for asset in snapshot["assets"]], ["effect", "props"])
            self.assertEqual(snapshot["duration"], 12.0)
            json.dumps(snapshot)
            received.append(snapshot)
            snapshot["stage"]["label"] = "changed stage"
            snapshot["assets"][0]["label"] = "changed effect"
            snapshot["quality"]["values"]["rendering_resolution"] = 300
            snapshot["tracks"][0]["events"][0]["values"]["keyframes"][0]["position"][0] = 100

        project = self.import_game(download=True, on_stage=on_stage)
        self.assertEqual(len(received), 1)
        self.assertEqual(self.history, original_history)
        self.assertEqual(project, baseline)
        self.assertEqual(project["duration"], 14.0)
        self.assertEqual(self.download_flags, [True] * len(self.download_flags))
        self.assertGreater(len(self.download_flags), 0)

    def test_missing_or_unrenderable_stage_does_not_publish_a_preview(self):
        for missing, failed in (({"stage"}, set()), (set(), {"stage"})):
            with self.subTest(missing=missing, failed=failed):
                self.missing, self.failed = missing, failed
                callback = Mock()
                project = self.import_game(on_stage=callback)
                callback.assert_not_called()
                self.assertIsNone(project["stage"])
                self.assertTrue(project["performers"][0]["glb"])
                self.assertIn("The original stage model is unavailable for preview.", project["warnings"])

    def test_audience_uses_original_palette_and_preview_cast_positions(self):
        first, second = {"position": 1, "memberId": 201, "themeColor": [.1, .2, .3, 1]}, {
            "position": 2, "memberId": 210, "themeColor": [.4, .5, .6, 1],
        }
        self.selection["performers"] = [first, second]
        for position, member in ((1, 210), (2, 201)):
            track = self.track("dance-" + str(position), "dance",
                               binding=f"/EntryPoint/Live/Members/Member{position}/Model")
            track["events"][0]["values"]["animationName"] = f"ch{member:04d}_dance"
            self.tracks.append(track)
        callback = Mock()
        project = self.import_game(on_stage=callback)
        partial, = callback.call_args.args
        original = {"1": first["themeColor"], "2": second["themeColor"]}
        self.assertEqual(project["stage"]["originalMemberThemeColors"], original)
        self.assertEqual(partial["stage"]["originalMemberThemeColors"], original)
        self.assertEqual(partial["stage"]["memberThemeColors"], {"1": second["themeColor"], "2": first["themeColor"]})
        self.assertEqual([entry["themeColor"] for entry in project["performers"]],
                         [second["themeColor"], first["themeColor"]])

    def test_valid_stage_is_published_when_effect_preview_fails(self):
        self.failed = {"effect"}
        callback = Mock()
        project = self.import_game(on_stage=callback)
        callback.assert_called_once()
        preview, = callback.call_args.args
        self.assertEqual(preview["stage"], project["stage"])
        self.assertEqual([asset["kind"] for asset in preview["assets"]], ["props"])
        self.assertIn("Stage effects: Invalid preview", project["warnings"])
        self.assertIn(("motion", "actor"), self.history)

    def test_missing_timeline_does_not_publish_a_preview(self):
        self.missing = {"timeline"}
        callback = Mock()
        with self.assertRaisesRegex(ValueError, "original MV timeline pack is missing"):
            self.import_game(on_stage=callback)
        callback.assert_not_called()
        self.assertNotIn(("preview", "stage"), self.history)

    def test_original_import_keeps_the_timeline_and_defers_web_media(self):
        callback = Mock()
        project = self.import_game(timeline_only=True, download=True, on_stage=callback)
        self.assertTrue(project["webPreviewPending"])
        self.assertEqual(project["tracks"], self.tracks)
        self.assertEqual(project["quality"], self.quality)
        self.assertEqual(project["performers"][0]["memberId"], 210)
        self.assertNotIn("glb", project["performers"][0])
        self.assertIsNone(project["stage"])
        self.assertIsNone(project["soundtrack"])
        self.assertEqual(self.history, [("load", "timeline")])
        callback.assert_not_called()
        mv_studio._timeline.assert_called_once()
        self.assertTrue(mv_studio._timeline.call_args.kwargs["timeline_only"])

    def test_original_apple_mv_defers_web_assets_and_keeps_its_catalog(self):
        for region, language in (("gl", "ko"), ("jp", "ja")):
            with self.subTest(region=region):
                self.history.clear()
                self.selection.update(region=region, platform="ios", pickerStageId=0)
                options = dict(region=region, platform="ios", language=language, live_id=10, asset_id=11,
                               picker_stage_id=0, deck={"deckType": 1})
                original = mv_studio.load_game(self.root, timeline_only=True, **options)
                self.assertIs(original["webPreviewPending"], True)
                self.assertEqual(self.history, [("load", "timeline")])
                self.assertNotIn("catalog_language", mv_studio_game.resolve.call_args.kwargs)
                with patch.object(mv_studio, "_native", return_value=b"timeline"):
                    preview = mv_studio.load_game(self.root, preview_of="a" * 32, **options)
                self.assertEqual(preview["source"], original["source"])
                self.assertNotIn("webPreviewPending", preview)
                self.assertTrue(preview["stage"]["glb"])
                with self.assertRaisesRegex(ValueError, "supported game MV"):
                    mv_studio.load_game(self.root, timeline_only=True, original_before_mod=True, **options)

    def test_pre_mod_import_resolves_private_stock_catalog_and_retains_source(self):
        store = ModuleType("mv_studio_stock")
        destinations = []
        shared_cache = self.root / "shared-viewer-cache"
        shared_cache.mkdir()

        def prepare(root, *, asset_id, destination, cancelled):
            self.assertEqual((root, asset_id), (self.root, 11))
            self.assertTrue(callable(cancelled))
            self.assertEqual(destination.parent.parent, self.root.resolve())
            if os.name == "posix":
                self.assertEqual(destination.parent.stat().st_mode & 0o077, 0)
            destination.mkdir()
            destinations.append(destination)

        def resolve(root, **selection):
            self.assertEqual(root, self.root)
            self.assertEqual(selection["catalog_path"], destinations[-1])
            self.assertTrue(destinations[-1].is_dir())
            self.assertEqual(selection["catalog_language"], "en")
            return {**self.selection, "pickerStageId": 0}

        store.prepare_stock_mv_snapshot = prepare
        with (patch.dict(sys.modules, {"mv_studio_stock": store}),
              patch.object(mv_studio_game, "resolve", side_effect=resolve),
              patch.object(mv_studio, "_root", return_value=shared_cache)):
            project = self.import_game(timeline_only=True, original_before_mod=True)
            with patch.object(mv_studio, "_native", return_value=b"timeline"):
                preview = self.import_game(preview_of="a" * 32, picker_stage_id=0, original_before_mod=True)
        self.assertEqual(project["source"], preview["source"])
        self.assertIs(project["source"]["originalBeforeMod"], True)
        self.assertEqual(project["source"]["pickerStageId"], 0)
        self.assertTrue(all(not path.exists() for path in destinations))
        self.assertFalse(self.import_game()["source"].get("originalBeforeMod", False))

    def test_web_preview_keeps_a_resolved_picker_stage_including_zero(self):
        self.selection["pickerStageId"] = 0
        original = self.import_game(timeline_only=True, picker_stage_id=0)
        self.assertEqual(original["source"]["pickerStageId"], 0)
        self.assertEqual(mv_studio_game.resolve.call_args.kwargs["picker_stage_id"], 0)
        with patch.object(mv_studio, "_native", return_value=b"timeline"):
            preview = self.import_game(preview_of="a" * 32, picker_stage_id=0)
            legacy = self.import_game(preview_of="a" * 32)
        self.assertEqual(preview["source"], original["source"])
        self.assertNotIn("pickerStageId", legacy["source"])
        self.assertEqual(self.import_game()["source"]["pickerStageId"], 0)

    def test_web_preview_requires_the_original_timeline_before_conversion(self):
        with patch.object(mv_studio, "_native", return_value=b"updated timeline"):
            with self.assertRaisesRegex(ValueError, "installed MV changed"):
                self.import_game(preview_of="a" * 32)
        self.assertEqual(self.history, [("load", "timeline")])
        with patch.object(mv_studio, "_native", return_value=b"timeline"):
            project = self.import_game(preview_of="a" * 32)
        self.assertNotIn("webPreviewPending", project)
        self.assertTrue(project["stage"]["glb"])
        self.assertTrue(project["performers"][0]["glb"])
        self.assertTrue(project["soundtrack"]["url"])

    def test_callback_failure_releases_import_and_does_not_continue_cast(self):
        callback = Mock(side_effect=BrokenPipeError("preview client disconnected"))
        with self.assertRaisesRegex(BrokenPipeError, "preview client disconnected"):
            self.import_game(on_stage=callback)
        self.assertNotIn(("load", "actor"), self.history)
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertTrue(self.import_game()["performers"][0]["glb"])

    def test_game_import_keeps_up_to_twelve_performers(self):
        # LiveCoreMemberManager.MemberMax = 12 (12074, 12096, 12097, 12121 and 12128 cast 12).
        self.selection["performers"] = [{"position": slot, "memberId": 200 + slot, "model": self.asset(f"actor-{slot}")}
                                        for slot in range(1, 14)]
        project = self.import_game()
        self.assertEqual([performer["position"] for performer in project["performers"]], list(range(1, 13)))
