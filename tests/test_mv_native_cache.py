from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from webtools.core import mv_native_cache as cache


class NativeMVPackPlanTests(unittest.TestCase):
    def test_missing_performer_model_stops_pack_planning(self):
        root = Path.cwd()
        catalog = root / "assets/db/gl"
        for model in (None, {"available": False}):
            with self.subTest(model=model):
                selection = {
                    "assetCatalog": "asset_a_en.db",
                    "timeline": {"available": True},
                    "stage": {"model": {"available": True}},
                    "audio": {"acb": {"available": True}},
                    "performers": [{"memberId": 9, "model": model}],
                }
                with patch.object(cache.studio, "resolve", return_value=selection):
                    with self.assertRaisesRegex(ValueError, "original MV model for member 9 is unavailable"):
                        cache._catalogue_packs(root, 1, 2, 3, catalog / "masterdata.db", catalog / "asset_a_en.db")

    def test_validates_order_and_sends_exact_custom_members_and_costumes(self):
        first = {"position": 1, "memberId": 9, "suitId": 51, "viewStatus": 2}
        second = {"position": 3, "memberId": 1, "suitId": 61, "viewStatus": 1}
        deck, costumes, rows = cache._lineup_selection([first, second], cache.suits.DECK_CUSTOM)
        self.assertEqual(deck["custom"]["members"][:3], [9, None, 1])
        self.assertEqual(deck["custom"]["suits"][:3], [51, None, 61])
        self.assertEqual(costumes, {1: {"suit": 51, "viewStatus": 2}, 3: {"suit": 61, "viewStatus": 1}})
        self.assertEqual(rows, {1: (9, 51, 2), 3: (1, 61, 1)})
        for bad in ([], [second, first], [first, first], [{**first, "position": 13}],
                    [{**first, "viewStatus": 3}], [{**first, "suitId": True}], [first, {**second, "memberId": 9}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                cache._lineup_selection(bad, cache.suits.DECK_CUSTOM)

    def test_rejects_a_resolved_original_slot_that_differs_from_the_request(self):
        root = Path.cwd()
        catalog = root / "assets/db/gl"
        selection = {
            "assetCatalog": "asset_a_en.db", "timeline": {"available": True},
            "stage": {"id": 3, "model": {"available": True}}, "audio": {"acb": {"available": True}},
            "performers": [{"position": 1, "memberId": 9, "costumeId": 51, "viewStatus": 1,
                            "model": {"available": True}}],
        }
        with patch.object(cache.studio, "resolve", return_value=selection) as resolve:
            with self.assertRaisesRegex(ValueError, "no longer matches the installed catalog"):
                cache._catalogue_packs(root, 1, 2, 3, catalog / "masterdata.db", catalog / "asset_a_en.db",
                                       deck_type=cache.suits.DECK_ORIGINAL,
                                       lineup=[{"position": 1, "memberId": 1, "suitId": 51, "viewStatus": 2}])
        self.assertEqual(resolve.call_args.kwargs["deck"], {"deckType": cache.suits.DECK_ORIGINAL})
        self.assertEqual(resolve.call_args.kwargs["costumes"], {1: {"suit": 51, "viewStatus": 2}})

    def test_plans_exact_face_model_companion_and_shared_shader_packs(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        master_path, catalog_path = (root / f for f in ("masterdata.db", "asset_a_en.db"))
        with closing(sqlite3.connect(master_path)) as master, master:
            master.executescript("""
                CREATE TABLE m_member (id INTEGER PRIMARY KEY);
                INSERT INTO m_member VALUES (9);
                CREATE TABLE m_member_override_facial_animation
                    (member_id INTEGER, view_status INTEGER, animation_type INTEGER, animation_asset_path TEXT);
                INSERT INTO m_member_override_facial_animation VALUES (9, 2, 1, 'face'), (9, 1, 1, 'not-selected');
            """)
        with closing(sqlite3.connect(catalog_path)) as catalog, catalog:
            catalog.execute("CREATE TABLE m_asset_package_mapping (package_key, pack_name, file_size, metapack_name, metapack_offset)")
            for table, asset, pack in (("member_model", "selected", "costume"), ("shader", "shader", "shared"),
                                       ("member_facial", "companion", "shared"), ("member_facial_animation", "face", "facepack")):
                catalog.execute(f"CREATE TABLE {table} (asset_path, pack_name, head, size, key1, key2)")
                catalog.execute(f"CREATE TABLE {table}_dependency (asset_path, dependency)")
                catalog.execute(f"INSERT INTO {table} VALUES (?, ?, ?, 10, 0, 0)",
                                (asset, pack, 10 if table == "member_facial" else 0))
            catalog.executescript("""
                INSERT INTO member_model_dependency VALUES ('selected', 'shader'), ('selected', 'companion');
                INSERT INTO member_facial_animation_dependency VALUES ('face', 'shader');
                INSERT INTO m_asset_package_mapping VALUES
                    ('suit:51', 'costume', 10, NULL, 0), ('suit:51', 'shared', 20, NULL, 0),
                    ('custom:face', 'facepack', 10, NULL, 0);
            """)
            model = cache.studio._resource(catalog, "member_model", "selected", "costume")
        selection = {
            "assetCatalog": catalog_path.name, "timeline": {"available": True},
            "stage": {"id": 3, "model": {"available": True}}, "audio": {"acb": {"available": True}},
            "performers": [{"position": 1, "memberId": 9, "costumeId": 51, "viewStatus": 2, "model": model}],
        }
        lineup = [{"position": 1, "memberId": 9, "suitId": 51, "viewStatus": 2}]
        with (patch.object(cache.studio, "resolve", return_value=selection),
              patch.object(cache, "_loading_sections", return_value=()),
              patch.object(cache, "_cutin_sections", return_value=())):
            plan = cache._catalogue_packs(root, 1, 2, 3, master_path, catalog_path, lineup=lineup)
            self.assertEqual(plan.keys(), {"costume", "facepack", "shared"})
            self.assertEqual(plan["shared"]["probes"], {(0, (b"UnityFS\0",), 0, 0), (10, (b"UnityFS\0",), 0, 0)})
            with closing(sqlite3.connect(catalog_path)) as catalog, catalog:
                catalog.execute("DELETE FROM shader")
            with self.assertRaisesRegex(ValueError, "missing model or facial dependencies"):
                cache._catalogue_packs(root, 1, 2, 3, master_path, catalog_path, lineup=lineup)

    def test_prepares_the_global_mv_shader_without_stage_effect_dependencies(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        master_path, catalog_path = (root / f for f in ("masterdata.db", "asset_a_en.db"))
        with closing(sqlite3.connect(master_path)) as master, master:
            master.executescript("""
                CREATE TABLE m_shader_variant (type INTEGER PRIMARY KEY, asset_path TEXT NOT NULL);
                INSERT INTO m_shader_variant VALUES (1, 'outside-mv'), (2, 'shared-mv');
            """)
        with closing(sqlite3.connect(catalog_path)) as catalog, catalog:
            catalog.executescript("""
                CREATE TABLE m_asset_package_mapping (package_key, pack_name, file_size, metapack_name, metapack_offset);
                INSERT INTO m_asset_package_mapping VALUES
                    ('live:2', 'effect', 10, NULL, 0), ('main', 'variant', 10, NULL, 0),
                    ('main', 'shader', 20, NULL, 0), ('main', 'shared', 10, NULL, 0);
                CREATE TABLE stage_effect (asset_path, pack_name, head, size, key1, key2);
                INSERT INTO stage_effect VALUES ('neutral', 'effect', 0, 10, 0, 0);
                CREATE TABLE stage_effect_dependency (asset_path, dependency);
                CREATE TABLE shader (asset_path, pack_name, head, size, key1, key2);
                INSERT INTO shader VALUES ('shared-mv', 'variant', 0, 10, 0, 0),
                    ('render', 'shader', 10, 10, 7, 8), ('common', 'shared', 0, 10, 0, 0);
                CREATE TABLE shader_dependency (asset_path, dependency);
                INSERT INTO shader_dependency VALUES ('shared-mv', 'render'), ('render', 'common');
            """)
            effect = cache.studio._resource(catalog, "stage_effect", "neutral", "stageEffect")
        selection = {
            "assetCatalog": catalog_path.name, "timeline": {"available": True},
            "stage": {"id": 3, "model": {"available": True}, "effect": effect},
            "audio": {"acb": {"available": True}}, "performers": [],
        }
        with (patch.object(cache.studio, "resolve", return_value=selection),
              patch.object(cache, "_loading_sections", return_value=()),
              patch.object(cache, "_cutin_sections", return_value=())):
            plan = cache._catalogue_packs(root, 1, 2, 3, master_path, catalog_path)
            self.assertEqual(plan.keys(), {"effect", "variant", "shader", "shared"})
            self.assertEqual(plan["shader"]["probes"], {(10, (b"UnityFS\0",), 7, 8)})
            with closing(sqlite3.connect(catalog_path)) as catalog, catalog:
                catalog.execute("DELETE FROM shader WHERE asset_path='common'")
            with self.assertRaisesRegex(ValueError, "shared shader collection or a shader it uses is missing"):
                cache._catalogue_packs(root, 1, 2, 3, master_path, catalog_path)


class NativeMVCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.target = self.root / "unity"
        self.target.mkdir()
        assets = self.root / "assets/db/gl"
        assets.mkdir(parents=True)
        for name in ("masterdata.db", "asset_a_en.db"):
            (assets / name).write_bytes(b"catalog")
        raw = b"@UTFaudio"
        self.packs = {name: {"pack_name": name, "size": len(raw), "probes": {(0, (b"@UTF",), None, None)}}
                      for name in ("abc123", "def456")}
        self.raw = raw
        self.start = dict(live_id=1, asset_id=2, stage_id=3, destination=self.target)
        self.catalogue = self.enterContext(patch.object(cache, "_catalogue_packs", return_value=self.packs))
        self.enterContext(patch.object(cache.game, "_extractor", return_value=object()))
        self.enterContext(patch.object(cache.game, "_source", return_value=(None, None)))

    def test_publishes_only_matching_packs_and_reuses_exact_buckets(self):
        with patch.object(cache.game, "_remote_pack", return_value=self.raw) as remote:
            self.assertEqual(cache.prepare_native_mv_packs(self.root, **self.start),
                             {"packCount": 2, "cacheHits": 0, "installed": 2})
            self.assertEqual((self.target / "pkga/abc123").read_bytes(), self.raw)
            self.assertEqual((self.target / "pkgd/def456").read_bytes(), self.raw)
            self.assertEqual(cache.prepare_native_mv_packs(self.root, **self.start),
                             {"packCount": 2, "cacheHits": 2, "installed": 0})
            self.assertEqual(remote.call_count, 2)

    def test_uses_the_selected_costume_deck_for_the_pack_plan(self):
        with patch.object(cache.game, "_remote_pack", return_value=self.raw):
            cache.prepare_native_mv_packs(self.root, **self.start, deck_type=1)
        self.catalogue.assert_called_once_with(
            self.root, 1, 2, 3, self.root / "assets/db/gl/masterdata.db",
            self.root / "assets/db/gl/asset_a_en.db", deck_type=1,
        )

    def test_uses_the_private_catalog_but_keeps_the_installed_pack_source(self):
        private = self.root / "snapshot" / "gl"
        private.mkdir(parents=True)
        for name in ("masterdata.db", "asset_a_en.db"):
            (private / name).write_bytes(b"private catalog")
        lineup = [{"position": 1, "memberId": 9, "suitId": 51, "viewStatus": 2}]
        with patch.object(cache.game, "_remote_pack", return_value=self.raw):
            cache.prepare_native_mv_packs(self.root, **self.start, catalog_path=private, lineup=lineup)
        self.catalogue.assert_called_once_with(
            self.root, 1, 2, 3, private / "masterdata.db", private / "asset_a_en.db", deck_type=2, lineup=lineup,
        )

    def test_corrupt_or_cancelled_download_leaves_no_published_files(self):
        with patch.object(cache.game, "_remote_pack", side_effect=(self.raw, b"!UTFaudio")):
            with self.assertRaisesRegex(ValueError, "asset header"):
                cache.prepare_native_mv_packs(self.root, **self.start)
        self.assertEqual(list(self.target.iterdir()), [])

        flags = []

        def fetch(*_, **kwargs):
            self.assertFalse(kwargs["cancelled"]())
            flags.append(True)
            return self.raw

        with patch.object(cache.game, "_remote_pack", side_effect=fetch):
            with self.assertRaises(InterruptedError):
                cache.prepare_native_mv_packs(self.root, **self.start, cancelled=lambda: bool(flags))
        self.assertEqual(list(self.target.iterdir()), [])

    def test_refuses_an_existing_link_without_reading_or_writing_its_target(self):
        original = self.root / "unrelated"
        original.write_bytes(b"ordinary data")
        bucket = self.target / "pkga"
        bucket.mkdir()
        (bucket / "abc123").symlink_to(original)
        with patch.object(cache.game, "_remote_pack", side_effect=AssertionError("A linked target must fail before downloading")):
            with self.assertRaisesRegex(ValueError, "linked"):
                cache.prepare_native_mv_packs(self.root, **self.start)
        self.assertEqual(original.read_bytes(), b"ordinary data")
