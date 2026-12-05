from pathlib import Path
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
        with patch.object(cache.game, "_remote_pack", return_value=self.raw):
            cache.prepare_native_mv_packs(self.root, **self.start, catalog_path=private)
        self.catalogue.assert_called_once_with(
            self.root, 1, 2, 3, private / "masterdata.db", private / "asset_a_en.db", deck_type=2,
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
