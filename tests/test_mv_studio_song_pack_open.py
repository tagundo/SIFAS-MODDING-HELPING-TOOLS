"""Exercise full song archives through MV Studio's real HTTP and job routes."""

from hashlib import sha256
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile

from webtools import filebrowser, server

try:
    from adminui.jobs import JobManager
    from adminui.tools import mv_timeline
    import mv_song_pack
except ImportError:
    JobManager = None


@unittest.skipUnless(JobManager, "The Elichika server app is not importable")
class SongPackOpenTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.enterContext(patch.object(filebrowser, "is_within_allowed", side_effect=lambda path: path.is_relative_to(self.root)))
        self.enterContext(patch.object(server, "MANAGER", JobManager(self.root)))
        http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        Thread(target=http.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{http.server_port}"

    def post_open(self, path, *, headers=None, **fields):
        request = Request(self.base + "/api/mv-studio/open", data=json.dumps({"path": str(path), **fields}).encode(),
                          headers={"Content-Type": "application/json", **(headers or {})})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def song_pack(self, name):
        path = self.root / name
        assets = {"assets/stages/93000301.json": b'{"live_difficulty_id":93000301}'}
        for index in range(3):
            assets[f"static/mvstudio_{index:016x}_{index:012x}"] = bytes([index])
        catalog = b"{}"

        def descriptor(raw):
            return {"bytes": len(raw), "sha256": sha256(raw).hexdigest()}

        files = {name: descriptor(raw) for name, raw in assets.items()}
        manifest = {"schema": mv_song_pack.SCHEMA, "name": "Example MV", "liveId": 93000, "assetId": 9300001,
                    "region": "gl", "nativeAssetPlatform": "android",
                    "targets": {"standalone": {"files": files, "catalog": descriptor(catalog)}}}
        with ZipFile(path, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("catalog/standalone.json", catalog)
            for name, raw in assets.items():
                archive.writestr("payload/" + files[name]["sha256"], raw)
        return path

    def test_full_song_review_and_confirm_use_shared_job_and_exact_identity(self):
        path = self.song_pack("song.sifasmv")
        identity = {"region": "gl", "platform": "android", "liveId": 93000, "assetId": 9300001,
                    "pickerStageId": 1000601, "nativeDifficultyId": 93000301, "target": "standalone"}
        with patch.object(mv_timeline, "install_song_path", return_value=identity) as install:
            status, review = self.post_open(path)
            self.assertEqual(status, 200, review)
            self.assertEqual(review["songPack"], {"name": "Example MV", "liveId": 93000, "assetId": 9300001,
                                                  "region": "gl", "platform": "android", "targets": ["standalone"]})
            self.assertEqual(review["reviewToken"], sha256(path.read_bytes()).hexdigest())
            self.assertEqual(list(self.root.iterdir()), [path])
            self.assertEqual(self.post_open(path, installSongPack=True)[0], 400)
            self.assertEqual(self.post_open(path, headers={"Origin": "http://another.example"},
                                            installSongPack=True, reviewToken=review["reviewToken"])[0], 403)
            install.assert_not_called()

            status, result = self.post_open(path, installSongPack=True, reviewToken=review["reviewToken"])
            self.assertEqual(status, 200, result)
            with urlopen(f"{self.base}/api/jobs/{result['job_id']}/events", timeout=5) as events:
                rows = [json.loads(line[6:]) for line in events if line.startswith(b"data: ")]
            self.assertEqual(rows[0], {"type": "installed-mv", "installedMv": identity})
            self.assertEqual(rows[-1]["status"], "done")
            self.assertEqual(install.call_args.args[1], path)
            self.assertEqual(install.call_args.kwargs["root"], self.root)
            self.assertEqual(install.call_args.kwargs["expected_sha256"], review["reviewToken"])

    def test_zip_song_and_timeline_are_distinct_from_the_project_open(self):
        full = self.song_pack("song.zip")
        timeline = self.root / "timeline.sifasmv"
        timeline.write_bytes(b"timeline request")
        legacy = self.root / "legacy.zip"
        with ZipFile(legacy, "w") as archive:
            archive.writestr("livetimeline.txt", "")
        project = self.root / "draft.zip"
        with ZipFile(project, "w") as archive:
            archive.writestr("modinstall.txt", "")
            archive.writestr("model.unity", b"UnityFS\0")
        with patch("webtools.core.mv_studio.open_project", return_value={"title": "Draft"}) as open_project:
            status, review = self.post_open(full)
            self.assertEqual(status, 200, review)
            self.assertEqual(review["songPack"]["name"], "Example MV")
            self.assertEqual(self.post_open(timeline), (200, {"timelinePack": True}))
            self.assertEqual(self.post_open(legacy), (200, {"timelinePack": True}))
            open_project.assert_not_called()
            self.assertEqual(self.post_open(project), (200, {"title": "Draft"}))
            open_project.assert_called_once_with(str(project))


if __name__ == "__main__":
    unittest.main()
