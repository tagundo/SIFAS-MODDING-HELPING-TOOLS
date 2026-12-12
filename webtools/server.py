"""Standard-library HTTP server for the modding-tools WebUI.

No third-party web framework: a ThreadingHTTPServer + BaseHTTPRequestHandler
with a small hand-rolled router. Long-running tool runs execute on background
threads (JobManager) and stream their log/progress to the browser over SSE.
"""
import ipaddress
import json
import mimetypes
import os
import posixpath
import select
import socket
import time
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from webtools import filebrowser
from webtools import i18n
from webtools.core import decode
from webtools.core.viewer_cache import game_models_dir
from webtools.jobs import MANAGER
from webtools.tools import registry

WEB_DIR = Path(__file__).resolve().parent / "web"
_MV_STREAM_WRITE_TIMEOUT = 20
_MV_STREAM_FIRST_RECORD_BYTES = 4096


# MV-only song registration (webtools/core/mv_studio_register.py) and apply to game
# (webtools/core/mv_studio_apply.py): the same local-host, same-origin and job-slot rules.
_MV_REGISTRATION_ROUTES = {
    "/api/mv-studio/registration-plan": "plan",
    "/api/mv-studio/pcm": "pcm",
    "/api/mv-studio/jacket-preview": "jacket-preview",
    "/api/mv-studio/register-job": "register-job",
    "/api/mv-studio/songs/remove-plan": "remove-plan",
    "/api/mv-studio/songs/remove-job": "remove-job",
    "/api/mv-studio/apply-plan": "apply-plan",
    "/api/mv-studio/apply-job": "apply-job",
    "/api/mv-studio/restore-job": "restore-job",
    # MV timeline packs (webtools/core/mv_studio_pack.py, Elichika's mv_timeline_pack).
    "/api/mv-studio/pack-export": "pack-export",
    "/api/mv-studio/pack-open": "pack-open",
}


class _MVStreamClosed(Exception):
    """Stop the import when the stream can no longer deliver its preview."""


def _run_later(tasks):
    """Run work an MV import deferred until its result was delivered; it only saves time later."""
    for task in tasks:
        try:
            task()
        except Exception:  # never let deferred cache writes fail a delivered response
            pass


class _PeerWatch:
    """Notice, without writing, that the client of a long request went away.

    The request body has been read in full, so the socket only turns readable
    when the peer closes (EOF or reset). A browser never half-closes a
    request it still reads. Checks run at most every ``interval`` seconds.
    """

    def __init__(self, connection, interval=.1):
        self._connection, self._interval, self._next, self.closed = connection, interval, 0., False

    def _readable(self):
        # poll() has no descriptor limit; select() cannot watch descriptors above
        # FD_SETSIZE, which a long-running server can reach.
        if hasattr(select, "poll"):
            poller = select.poll()
            poller.register(self._connection, select.POLLIN | select.POLLPRI)
            return bool(poller.poll(0))
        readable, _, _ = select.select([self._connection], [], [], 0)
        return bool(readable)

    def check(self):
        now = time.monotonic()
        if self.closed or now < self._next:
            return self.closed
        self._next = now + self._interval
        try:
            if self._readable():
                self.closed = not self._connection.recv(1, socket.MSG_PEEK)
        except OSError:
            self.closed = True  # reset by the peer
        except ValueError:
            pass  # this descriptor cannot be watched: keep importing
        return self.closed


class Handler(BaseHTTPRequestHandler):
    server_version = "webtools/0.1"

    # keep the console quiet-ish; one line per request
    def log_message(self, fmt, *args):  # noqa: A003
        pass

    # ------------------------------------------------------------------ utils
    def _send_json(self, obj, status=200):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_bytes(self, data, content_type, status=200, extra_headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def _query(self):
        return parse_qs(urlsplit(self.path).query)

    def _lang(self):
        """Requested UI language (``?lang=``), normalised; falls back to English."""
        raw = (self._query().get("lang") or [""])[0]
        return i18n.normalize(raw) or i18n.DEFAULT_LANGUAGE

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            return {}

    # -------------------------------------------------------------------- GET
    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        try:
            if path == "/" or path == "/index.html":
                return self._serve_file(WEB_DIR / "index.html")
            if path.startswith("/static/"):
                return self._serve_static(path[len("/static/"):])
            if path == "/api/texture/editor/resize":
                from webtools.core.viewer_uv_move import waifu_available
                return self._send_json({"waifu2xAvailable": waifu_available()})
            if path == "/api/tools":
                return self._send_json({"tools": registry.public_tools(self._lang()),
                                        "roots": filebrowser.allowed_roots()})
            if path == "/api/i18n":
                lang = self._lang()
                return self._send_json({"lang": lang,
                                        "languages": i18n.language_options(),
                                        "strings": i18n.all_strings(lang)})
            if path.startswith("/api/options/"):
                return self._api_options(path[len("/api/options/"):])
            if path == "/api/fs/roots":
                return self._send_json(filebrowser.roots_listing())
            if path == "/api/fs/list":
                return self._api_fs_list()
            if path == "/api/fs/image-preview":
                return self._api_fs_image_preview()
            if path == "/api/thumb":
                return self._api_thumb()
            if path == "/api/download":
                return self._api_download()
            if path.startswith("/api/viewer/model/"):
                return self._api_viewer_model(path[len("/api/viewer/model/"):])
            if path == "/api/viewer/game/catalog":
                return self._api_viewer_game_catalog()
            if path == "/api/viewer/game/motions/catalog":
                return self._api_viewer_motion_catalog()
            if path.startswith("/api/viewer/game/motions/audio/"):
                return self._api_viewer_motion_audio(path.rsplit("/", 1)[1])
            if path == "/api/mv-studio/catalog":
                return self._api_mv_studio_catalog()
            if path == "/api/mv-studio/chart-templates":
                return self._api_mv_chart_templates()
            if path == "/api/mv-studio/songs":
                return self._api_mv_registration("songs")
            if path == "/api/mv-studio/timelines":
                return self._api_mv_registration("timelines")
            if path.startswith("/api/mv-studio/media/"):
                from webtools.core import mv_studio
                try:
                    result = mv_studio.media(path.rsplit("/", 1)[1])
                except FileNotFoundError:
                    return self._send_json({"error": "MV preview asset unavailable."}, status=404)
                return self._serve_preview_media(*result)
            if path.startswith("/api/viewer/edit/result/"):
                return self._api_viewer_edit_result(path[len("/api/viewer/edit/result/"):])
            if path.startswith("/api/jobs/") and path.endswith("/events"):
                job_id = path[len("/api/jobs/"):-len("/events")]
                return self._api_events(job_id)
            return self._send_json({"error": "not found"}, status=404)
        except (BrokenPipeError, ConnectionResetError):
            return None
        except Exception as exc:  # noqa: BLE001
            return self._send_json({"error": str(exc)}, status=500)

    # ------------------------------------------------------------------- POST
    def do_POST(self):  # noqa: N802
        path = urlsplit(self.path).path
        try:
            if path == "/api/fs/import-file":
                return self._api_fs_import_file()
            if path == "/api/viewer/prepare":
                return self._api_viewer_prepare()
            if path == "/api/viewer/model-labels":
                return self._api_viewer_model_labels()
            if path == "/api/viewer/game/import":
                return self._api_viewer_game_import()
            if path == "/api/costume-platform/match":
                return self._api_costume_platform_match()
            if path == "/api/viewer/game/motions/import":
                return self._api_viewer_motion_import()
            if path in _MV_REGISTRATION_ROUTES:
                return self._api_mv_registration(_MV_REGISTRATION_ROUTES[path])
            if path.startswith("/api/mv-studio/"):
                return self._api_mv_studio(path.rsplit("/", 1)[1])
            if path in ("/api/viewer/mesh/inspect", "/api/viewer/mesh/data", "/api/viewer/mesh/export", "/api/viewer/mesh/uv-move"):
                return self._api_viewer_mesh(path.rsplit("/", 1)[1])
            if path in ("/api/viewer/texture/inspect", "/api/viewer/texture/data", "/api/viewer/texture/decode", "/api/viewer/texture/cheek"):
                return self._api_viewer_texture(path.rsplit("/", 1)[1])
            if path == "/api/texture/editor/decode":
                return self._api_viewer_texture("image")
            if path == "/api/texture/editor/resize":
                return self._api_texture_resize()
            if path in ("/api/texture/editor/open", "/api/texture/editor/save"):
                return self._api_texture_image_file(path.rsplit("/", 1)[1])
            if path in ("/api/texture/editor/project/open", "/api/texture/editor/project/save"):
                return self._api_texture_project(path.rsplit("/", 1)[1])
            if path in ("/api/viewer/transplant/inspect", "/api/viewer/transplant/run"):
                return self._api_viewer_transplant(path.rsplit("/", 1)[1])
            if path in ("/api/viewer/thumbnail/plan", "/api/viewer/thumbnail/model", "/api/viewer/thumbnail/render"):
                return self._api_viewer_thumbnail(path.rsplit("/", 1)[1])
            if path == "/api/viewer/edit/export":
                return self._api_viewer_edit_export()
            if path == "/api/viewer/edit/package":
                return self._api_viewer_edit_package()
            if path == "/api/viewer/edit/install":
                return self._api_viewer_edit_install()
            if path == "/api/viewer/edit/restore":
                return self._api_viewer_edit_restore()
            if path == "/api/viewer/edit/accessories":
                return self._api_viewer_edit_accessories()
            if path.startswith("/api/run/"):
                return self._api_run(path[len("/api/run/"):])
            if path.startswith("/api/jobs/") and path.endswith("/cancel"):
                job_id = path[len("/api/jobs/"):-len("/cancel")]
                ok = MANAGER.cancel(job_id)
                return self._send_json({"ok": ok})
            return self._send_json({"error": "not found"}, status=404)
        except Exception as exc:  # noqa: BLE001
            return self._send_json({"error": str(exc)}, status=500)

    # --------------------------------------------------------------- handlers
    def _api_viewer_motion_audio(self, name):
        import re
        from webtools.core.game_motion_audio import get_audio
        if not re.fullmatch(r"[0-9a-f]{32}\.wav", name):
            return self._send_json({"error": "not found"}, status=404)
        try:
            result = get_audio(name[:-4])
        except (ValueError, FileNotFoundError):
            result = None
        if not result:
            return self._send_json({"error": "audio expired"}, status=404)
        return self._serve_preview_media(*result)

    def _serve_preview_media(self, path, content_type):
        import re
        size = path.stat().st_size
        start, end, status = 0, size - 1, 200
        requested = self.headers.get("Range")
        if requested:
            match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", requested.strip())
            if not match or not any(match.groups()):
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            left, right = match.groups()
            if left:
                start = int(left)
                end = min(int(right), size - 1) if right else size - 1
            else:
                start = max(0, size - int(right))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", "bytes */%d" % size)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", "private, max-age=3600")
        if status == 206:
            self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
        self.end_headers()
        with path.open("rb") as stream:
            stream.seek(start)
            remaining = end - start + 1
            while remaining:
                chunk = stream.read(min(remaining, 128 * 1024))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _api_mv_studio_catalog(self):
        from sqlite3 import Error as SQLiteError
        from webtools.core import mv_studio_game
        query = self._query()
        try:
            if (len(urlsplit(self.path).query) > 1024 or set(query) - {"region", "platform", "search", "lang", "native"}
                    or any(len(values) != 1 for values in query.values()) or query.get("native", ["1"]) != ["1"]):
                raise ValueError("Choose a valid MV search.")
            return self._send_json(mv_studio_game.catalog(Path.cwd(), language=self._lang(),
                region=query.get("region", ["gl"])[0], platform=query.get("platform", ["android"])[0],
                search=query.get("search", [""])[0], native_only="native" in query))
        except (OSError, ValueError, SQLiteError) as error:
            return self._send_json({"error": str(error)}, status=400)

    def _label_mv_costume(self, result, path):
        """An imported costume asset is listed by its member and costume name."""
        asset = result.get("asset") if isinstance(result, dict) else None
        if not isinstance(asset, dict) or asset.get("kind") not in {"performer", "outfit"}:
            return
        try:
            from webtools.core import model_labels
            real = os.path.realpath(os.path.expanduser(path))
            if not filebrowser.is_within_allowed(real):
                return
            parts = model_labels.describe(real, repo_root=Path.cwd(), cache_root=game_models_dir())
        except (OSError, ValueError, TypeError):
            return
        label = (parts.get("label") or {}).get(self._lang())
        if isinstance(label, str) and label:
            asset["label"] = label
            if isinstance(result.get("performer"), dict):
                result["performer"]["label"] = label

    def _api_mv_studio(self, action):
        from sqlite3 import Error as SQLiteError
        from webtools.core import mv_studio
        try:
            if action in {"game", "game-stream"}:
                data = self._viewer_feature_request({"region", "platform", "liveId", "assetId"}, token=False,
                                                    optional_fields={"download", "costumes", "deck", "pack", "timelineOnly", "previewOf",
                                                                     "pickerStageId", "originalBeforeMod"})
                options = {"language": self._lang(), "region": data["region"], "platform": data["platform"],
                           "live_id": data["liveId"], "asset_id": data["assetId"], "download": data.get("download", False),
                           **({"timeline_only": data["timelineOnly"]} if "timelineOnly" in data else {}),
                           **({"preview_of": data["previewOf"]} if "previewOf" in data else {}),
                           **({"picker_stage_id": data["pickerStageId"]} if "pickerStageId" in data else {}),
                           **({"original_before_mod": data["originalBeforeMod"]} if "originalBeforeMod" in data else {}),
                           **{field: data[field] for field in ("costumes", "deck", "pack") if field in data}}
                native_pack_roots = getattr(self.server, "native_mv_pack_roots", None)
                if native_pack_roots is not None and (options["region"], options["platform"]) == ("gl", "android"):
                    options["native_pack_roots"] = tuple(native_pack_roots())
                if action == "game-stream":
                    # ?progress=1 adds plan/progress records. Older servers ignore the
                    # query, so a newer page still works with them (without progress).
                    progress = self._query().get("progress") == ["1"]
                    return self._stream_mv_game(mv_studio.load_game, progress=progress, **options)
                from webtools.core.mv_studio_progress import ImportCancelled
                watch = _PeerWatch(self.connection)

                def cancelled(_event):
                    if watch.check():
                        raise ImportCancelled()
                later = []
                try:
                    project = mv_studio.load_game(Path.cwd(), **options, on_progress=cancelled, later=later)
                except ImportCancelled:
                    self.close_connection = True
                    return None
                try:
                    return self._send_json(project)
                finally:
                    _run_later(later)
            if action == "open":
                return self._api_mv_open()
            if action == "asset":
                data = self._viewer_feature_request({"path", "kind"}, token=False,
                                                    optional_fields={"motionSource", "cameraTiming", "stageTiming", "stageProgram"})
                result = mv_studio.import_asset(data["path"], data["kind"], motion_source=data.get("motionSource"),
                                                camera_timing=data.get("cameraTiming"), stage_timing=data.get("stageTiming"),
                                                stage_program=data.get("stageProgram"))
                self._label_mv_costume(result, data["path"])
                return self._send_json(result)
            if action == "sifac-motion":
                data = self._viewer_feature_request({"restPath", "motionPath", "targetGlb", "sourceStartFrame"},
                                                    token=False, optional_fields={"duration"})
                result = mv_studio.import_sifac_motion(data["restPath"], data["motionPath"], data["targetGlb"],
                                                      source_start_frame=data["sourceStartFrame"],
                                                      duration=data.get("duration"))
                return self._send_json(result)
            if action == "camera-track":
                from webtools.core import mv_studio_camera_import
                limit = mv_studio_camera_import.MAX_FILE_BYTES
                data = self._viewer_feature_request({"path", "shot", "fitToShot"}, token=False, max_bytes=limit)
                path = mv_studio._path(data["path"])
                if path.suffix.lower() != ".json":
                    raise ValueError("Choose a camera track JSON file up to 16 MiB.")
                with path.open("rb") as source:
                    samples = mv_studio_camera_import.replace_shot_keyframes(
                        source.read(limit + 1), data["shot"], fit_to_shot=data["fitToShot"])
                return self._send_json({"keyframes": samples})
            if action in {"save", "export-timeline"}:
                data = self._viewer_feature_request({"project"}, token=False, max_bytes=mv_studio.PROJECT_BYTES + 4096,
                                                    optional_fields={"name"} if action == "save" else ())
                result = mv_studio.save(data["project"], data.get("name")) if action == "save" else mv_studio.export_timeline(data["project"])
                return self._send_json(result)
            if action == "charts":
                return self._api_mv_charts()
            return self._send_json({"error": "not found"}, status=404)
        # The fixed MV messages are translated here, in the request's ?lang=: the page shows
        # this reason inside ElichikaPlatform's wrapped request error, where it cannot match.
        except PermissionError as error:
            return self._send_json({"error": i18n.tr(str(error), self._lang())}, status=403)
        except (OSError, ValueError, TypeError, OverflowError, SQLiteError) as error:
            return self._send_json({"error": i18n.tr(str(error), self._lang())}, status=400)

    def _api_mv_open(self):
        import re

        from webtools.core import mv_studio

        data = self._viewer_feature_request({"path"}, token=False,
                                            optional_fields={"installSongPack", "reviewToken"})
        path = data["path"]
        install = "installSongPack" in data or "reviewToken" in data
        suffix = Path(path).suffix.lower() if isinstance(path, str) else ""
        archive = suffix in {".zip", ".sifasmv"}
        review = data.get("reviewToken")
        if install and (not archive or data.get("installSongPack") is not True
                        or not isinstance(review, str) or not re.fullmatch(r"[0-9a-f]{64}", review)):
            raise ValueError("Open and review the MV package before installing it.")
        if not archive:
            return self._send_json(mv_studio.open_project(path))

        try:
            import mv_song_pack
        except ImportError:
            if install:
                return self._send_json({"error": "Installing MV packages requires the Elichika server app."},
                                       status=501)
        else:
            selected = mv_studio._path(path, max_size=mv_song_pack.MAX_ARCHIVE)
            if install or mv_song_pack.is_song_pack(selected):
                self._require_local_tools_host("Open 3D MV at the local app address before installing an MV package.")
                if install:
                    return self._start_mv_song_install(selected, review)
                metadata = mv_song_pack.describe(selected, include_sha256=True)
                review_token = metadata.pop("sha256")
                return self._send_json({"songPack": metadata, "reviewToken": review_token})
            if suffix == ".zip":
                from webtools.core import mv_studio_pack

                if mv_studio_pack.is_legacy_zip(selected):
                    return self._send_json({"timelinePack": True})

        if suffix == ".sifasmv":
            mv_studio._path(path)
            return self._send_json({"timelinePack": True})
        return self._send_json(mv_studio.open_project(path))

    def _start_mv_song_install(self, selected, review):
        try:
            from adminui.jobs import JobManager as GuardedJobManager
            from adminui.serverctl import whole_job_server
            from adminui.tools.mv_timeline import install_song_path
            from database_maintenance import guard
        except ImportError:
            return self._send_json({"error": "Installing MV packages requires the Elichika server app."}, status=501)

        root = Path(getattr(MANAGER, "_runtime_root", Path.cwd())).resolve()
        language = self._lang()
        job = MANAGER.create("mv_song_install")

        def install(current):
            result = install_song_path(current, selected, lang=language, root=root, expected_sha256=review)
            if result is None:
                return i18n.tr("MV installation cancelled.", language)
            target = {key: result[key] for key in ("region", "platform", "liveId", "assetId", "pickerStageId",
                                                   "nativeDifficultyId", "target")}
            current.emit({"type": "installed-mv", "installedMv": target})
            return i18n.tr("MV installed.", language)

        if isinstance(MANAGER, GuardedJobManager):
            MANAGER.run_async(job, install)
        else:
            # The standalone WebUI normally uses the lightweight jobs manager.
            def guarded_install(current):
                with whole_job_server(current.log) as lifecycle:
                    with guard(root):
                        summary = install(current)
                        lifecycle.successful = not current.should_stop()
                return summary

            MANAGER.run_async(job, guarded_install)
        return self._send_json({"job_id": job.id})

    def _stream_mv_game(self, load_game, progress=False, **options):
        from webtools.core.mv_studio_progress import ImportCancelled
        started = False
        watch = _PeerWatch(self.connection)

        def send(event):
            nonlocal started
            line = json.dumps(event, separators=(",", ":"), allow_nan=False).encode("utf-8")
            if event["type"] == "stage" or (progress and not started):
                # Let even small previews pass browser response buffering before the cast is ready.
                line = line.ljust(_MV_STREAM_FIRST_RECORD_BYTES - 1, b" ")
            try:
                if not started:
                    started = True
                    self.close_connection = True
                    self.connection.settimeout(_MV_STREAM_WRITE_TIMEOUT)
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Connection", "close")
                    self.end_headers()
                self.wfile.write(line + b"\n")
                self.wfile.flush()
            except OSError as error:
                raise _MVStreamClosed() from error

        def on_progress(event):
            # The import stops at its next report or check (event None) once the client
            # has gone, also when that client did not ask for progress records.
            try:
                if watch.check():
                    raise _MVStreamClosed()
                if progress and event is not None:
                    send(event)
            except _MVStreamClosed as error:
                raise ImportCancelled() from error

        # Restart-safe receipt writes of a finished import, run once the project went out.
        later = []
        try:
            project = load_game(Path.cwd(), **options, on_progress=on_progress, later=later,
                                on_stage=lambda preview: send({"type": "stage", "preview": preview}))
            try:
                send({"type": "complete", "project": project})
                # The page reads this stream to its end (Connection: close, no length)
                # before it shows the project: end it now, not after the receipt writes.
                try:
                    self.connection.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
            finally:
                _run_later(later)
        except (_MVStreamClosed, ImportCancelled):
            return
        except Exception as error:
            if not started:
                raise
            try:
                send({"type": "error", "error": str(error)})
            except _MVStreamClosed:
                return

    def _api_mv_chart_templates(self):
        from sqlite3 import Error as SQLiteError
        try:
            from mv_studio_live import chart_templates
            query = self._query()
            if (len(urlsplit(self.path).query) > 512 or {"region", "liveId"} - set(query)
                    or set(query) - {"region", "liveId", "lang"}
                    or any(len(values) != 1 for values in query.values())):
                raise ValueError("Choose a registered MV.")
            rows = chart_templates(Path.cwd(), region=query["region"][0], live_id=int(query["liveId"][0]))
            names = {10: ("Beginner", "초급", "初級"), 20: ("Intermediate", "중급", "中級"),
                     30: ("Advanced", "상급", "上級"), 40: ("Advanced+", "상급+", "上級+"),
                     50: ("Challenge", "챌린지", "チャレンジ")}
            index = {"ko": 1, "ja": 2}.get(self._lang(), 0)
            response = []
            for row in rows:
                identity, difficulty = row["live_difficulty_id"], row["live_difficulty_type"]
                title = names.get(difficulty, (str(difficulty),) * 3)[index]
                response.append({"id": identity, "difficultyType": difficulty, "label": f"{title} ({identity})"})
            return self._send_json({"templates": response})
        except ImportError:
            return self._send_json({"error": "MV registration requires the Elichika server app."}, status=501)
        except (OSError, ValueError, SQLiteError) as error:
            return self._send_json({"error": str(error)}, status=400)

    def _api_mv_charts(self):
        from webtools.core import mv_studio
        try:
            import database_maintenance
            from mv_studio_live import attach_live_charts
        except ImportError:
            return self._send_json({"error": "MV registration requires the Elichika server app."}, status=501)
        self._require_local_tools_host("Open 3D MV at the local app address before changing the game catalog.")
        root = Path.cwd()
        try:
            data = self._viewer_feature_request({"region", "liveId", "charts"}, token=False)
            entries = data["charts"]
            if not isinstance(entries, dict) or not 1 <= len(entries) <= 6:
                raise ValueError("Provide one or more native chart files.")
            charts = {}
            for key, entry in entries.items():
                if (not isinstance(entry, dict) or set(entry) != {"path", "template_difficulty_id"}
                        or not key.isdecimal() or not 1 <= len(key) <= 2 or key.startswith("0")):
                    raise ValueError("Provide a matching chart and difficulty template.")
                charts[int(key)] = {"path": mv_studio._path(entry["path"]),
                                    "template_difficulty_id": entry["template_difficulty_id"]}
            with database_maintenance.guard(root):
                result = attach_live_charts(root, region=data["region"], live_id=data["liveId"], charts=charts)
        except (database_maintenance.BusyError, database_maintenance.LockError) as error:
            return self._send_json({"error": str(error)}, status=409)
        return self._send_json({"liveId": result["live_id"], "assetId": result["asset_3d_id"],
                                "mvOnly": result["mv_only"], "title": result["title"],
                                "difficulties": result["difficulties"], "restartRequired": True})

    def _require_editor_origin(self):
        """Refuse a cross-site page; a same-origin request may omit Origin (GET) or send this host's."""
        origins = self.headers.get_all("Origin", [])
        if len(origins) > 1 or self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise PermissionError("Open the editor from this app before saving changes.")
        if origins:
            origin = urlsplit(origins[0])
            if (origin.scheme not in ("http", "https") or origin.username or origin.password
                    or origin.path not in ("", "/") or origin.query or origin.fragment
                    or origin.netloc.lower() != (self.headers.get("Host") or "").lower()):
                raise PermissionError("Open the editor from this app before saving changes.")

    def _mv_raw_body(self, limit):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Invalid editing request size.") from None
        if self.headers.get("Transfer-Encoding") or not 0 < length <= limit:
            raise ValueError("The converted audio is empty or larger than 96 MiB.")
        kind = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if kind not in ("audio/wav", "audio/x-wav", "audio/wave", "application/octet-stream"):
            raise ValueError("Send the converted audio as a WAV file.")
        chunks, remaining = [], length
        while remaining:
            chunk = self.rfile.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise ValueError("The converted audio upload was interrupted.")
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _api_mv_registration(self, route):
        """MV-only song registration (songs, plan, PCM upload, jacket preview, register and remove jobs) and
        apply to game (apply plan, apply and restore jobs, applied timelines)."""
        from sqlite3 import Error as SQLiteError
        from webtools.core import mv_studio, mv_studio_apply as apply, mv_studio_register as register
        try:
            register.store()
            import database_maintenance
        except ImportError:
            return self._send_json({"error": register.NO_ELICHIKA}, status=501)
        root = Path.cwd()
        try:
            self._require_local_tools_host("Open 3D MV at the local app address before changing the game catalog.")
            self._require_editor_origin()
            if route == "songs":
                query = self._query()
                if set(query) - {"region", "lang"} or any(len(values) != 1 for values in query.values()):
                    raise ValueError("Select the GL or JP catalog.")
                return self._send_json(register.songs(root, region=query.get("region", ["gl"])[0]))
            if route == "timelines":
                query = self._query()
                if set(query) - {"region", "lang"} or any(len(values) != 1 for values in query.values()):
                    raise ValueError("Select the GL or JP catalog.")
                return self._send_json(apply.list_timelines(root, region=query.get("region", ["gl"])[0]))
            if route == "apply-plan":
                data = self._viewer_feature_request({"project"}, token=False, max_bytes=mv_studio.PROJECT_BYTES + 65536,
                                                    optional_fields={"unbaked", "target"})
                unbaked = data.get("unbaked", [])
                if not isinstance(unbaked, list) or len(unbaked) > 4096:
                    raise ValueError(apply.REQUEST)
                return self._send_json(apply.plan(root, data["project"], unbaked=unbaked, language=self._lang(),
                                                  target=data.get("target")))
            if route == "pack-open":
                from webtools.core import mv_studio_pack
                data = self._viewer_feature_request({"path"}, token=False, max_bytes=8192,
                                                    optional_fields={"region", "platform"})
                return self._send_json(mv_studio_pack.open_pack(root, data["path"], region=data.get("region"),
                                                                platform=data.get("platform")))
            if route == "pack-export":
                from webtools.core import mv_studio_pack
                data = self._viewer_feature_request({"project", "name"}, token=False,
                                                    max_bytes=mv_studio.PROJECT_BYTES + 65536,
                                                    optional_fields={"note", "target", "platforms", "download"})
                request = mv_studio_pack.validate_export(data)
                return self._send_json(mv_studio_pack.export_pack(root, request, language=self._lang()))
            if route == "pcm":
                return self._send_json(register.store_pcm(self._mv_raw_body(register.PCM_BYTES)))
            if route == "jacket-preview":
                data = self._viewer_feature_request({"path"}, token=False, max_bytes=16 * 1024)
                return self._send_json(register.jacket_preview(data["path"]))
            if route == "plan":
                data = self._viewer_feature_request({"project"}, token=False, max_bytes=mv_studio.PROJECT_BYTES + 65536,
                                                    optional_fields={"template", "target", "unbaked", "soundtrackDuration"})
                unbaked = data.get("unbaked", [])
                if not isinstance(unbaked, list) or len(unbaked) > 4096:
                    raise ValueError(register.REQUEST)
                return self._send_json(register.plan(root, data["project"], template=data.get("template"),
                                                     target=data.get("target"), unbaked=unbaked, language=self._lang(),
                                                     soundtrack_duration=data.get("soundtrackDuration")))
            if route == "remove-plan":
                data = self._viewer_feature_request({"region", "liveId"}, token=False, max_bytes=4096)
                return self._send_json(register.remove_plan(root, region=data["region"], live_id=data["liveId"]))
            if route == "register-job":
                data = self._viewer_feature_request(
                    {"mode"}, token=False, max_bytes=mv_studio.PROJECT_BYTES + 65536,
                    optional_fields={"project", "liveId", "region", "template", "title", "credit", "jacket", "audio",
                                     "platforms", "download", "unbaked", "addPlaceholder"})
                request = register.validate_register(root, data)
                # Read now: the job thread outlives this request (the handler may serve another one).
                language = self._lang()
                body, tool = (lambda job: register.run_register(job, root, request, language=language)), "mv_register"
            elif route == "apply-job":
                data = self._viewer_feature_request({"mode", "project", "platforms", "expected"}, token=False,
                                                    max_bytes=mv_studio.PROJECT_BYTES + 65536,
                                                    optional_fields={"download", "unbaked", "target"})
                request = apply.validate_apply(root, data)
                language = self._lang()
                body, tool = (lambda job: apply.run_apply(job, root, request, language=language)), "mv_apply"
            elif route == "restore-job":
                data = self._viewer_feature_request({"assetId"}, token=False, max_bytes=4096,
                                                    optional_fields={"region", "expected", "regions"})
                request = apply.validate_restore(data)
                language = self._lang()
                body, tool = (lambda job: apply.run_restore(job, root, request, language=language)), "mv_restore"
            else:
                data = self._viewer_feature_request({"region", "liveId", "reviewToken"}, token=False, max_bytes=4096)
                request = register.validate_remove(data)
                body, tool = (lambda job: register.run_remove(job, root, request)), "mv_remove"
            # The job body takes the one-job slot itself (a job manager may refuse a job before
            # calling it); a running job answers 409 here already.
            if register.busy():
                return self._send_json({"error": register.BUSY}, status=409)
            # Another tool holding the database lease answers 409 now instead of failing in the job.
            with database_maintenance.guard(root):
                pass
            job = MANAGER.create(tool)
            MANAGER.run_async(job, body)
            return self._send_json({"job_id": job.id})
        except PermissionError as error:
            return self._send_json({"error": str(error)}, status=403)
        except (database_maintenance.BusyError, database_maintenance.LockError) as error:
            return self._send_json({"error": str(error)}, status=409)
        except (OSError, ValueError, TypeError, OverflowError, SQLiteError) as error:
            return self._send_json({"error": str(error)}, status=400)

    def _serve_file(self, fpath: Path, content_type=None):
        if not fpath.is_file():
            return self._send_json({"error": "not found"}, status=404)
        if content_type is None:
            content_type = mimetypes.guess_type(str(fpath))[0] or "application/octet-stream"
        self._send_bytes(fpath.read_bytes(), content_type)

    def _serve_static(self, rel):
        # jail static serving inside WEB_DIR/static
        rel = posixpath.normpath(unquote(rel)).lstrip("/")
        if rel.startswith(".."):
            return self._send_json({"error": "forbidden"}, status=403)
        return self._serve_file(WEB_DIR / "static" / rel)

    def _api_fs_list(self):
        query = self._query()
        path = (query.get("path") or [""])[0]
        try:
            return self._send_json(filebrowser.list_dir(path, directories_only=query.get("dirs") == ["1"]))
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (NotADirectoryError, FileNotFoundError) as exc:
            return self._send_json({"error": str(exc)}, status=404)

    def _api_fs_image_preview(self):
        try:
            self._require_editor_origin()
            preview = filebrowser.image_preview((self._query().get("path") or [""])[0])
            return self._send_bytes(preview, "image/png", extra_headers={"Cache-Control": "private, max-age=60"})
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (OSError, ValueError) as exc:
            return self._send_json({"error": str(exc)}, status=404)

    def _api_fs_import_file(self):
        try:
            local_only = "Open the editor at its local app address before importing files."
            self._require_local_tools_host(local_only)
            self._require_editor_origin()
            if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                raise PermissionError(local_only)
            names = self._query().get("name") or []
            if (len(names) != 1 or self.headers.get("Transfer-Encoding") or
                    self.headers.get_content_type() != "application/octet-stream"):
                raise ValueError("Choose files to import.")
            directory = self._viewer_feature_output("modded/imported")
            self.connection.settimeout(45)
            copied = filebrowser.import_device_file(self.rfile, int(self.headers.get("Content-Length") or 0), names[0], directory)
            return self._send_json({"path": copied})
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (OSError, ValueError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_thumb(self):
        path = (self._query().get("path") or [""])[0]
        if not filebrowser.is_within_allowed(path):
            return self._send_json({"error": "forbidden"}, status=403)
        data = decode.thumbnail(path)
        if not data:
            return self._send_json({"error": "no thumbnail"}, status=404)
        self._send_bytes(data, "image/png",
                         extra_headers={"Cache-Control": "max-age=600"})

    def _api_download(self):
        path = (self._query().get("path") or [""])[0]
        if not filebrowser.is_within_allowed(path):
            return self._send_json({"error": "forbidden"}, status=403)
        real = os.path.realpath(os.path.expanduser(path))
        if not os.path.isfile(real):
            return self._send_json({"error": "not found"}, status=404)
        name = os.path.basename(real)
        with open(real, "rb") as f:
            data = f.read()
        # HTTP headers are Latin-1. Keep the original Unicode filename in the
        # RFC 5987 parameter, with an ASCII fallback for older download clients.
        import re
        fallback = re.sub(r"[^A-Za-z0-9._-]", "_", name.encode("ascii", "ignore").decode("ascii"))
        if not fallback or fallback.startswith("."):
            fallback = "download" + fallback
        self._send_bytes(data, "application/octet-stream",
                         extra_headers={"Content-Disposition":
                                        f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(name, safe="")}'})

    def _api_viewer_prepare(self):
        # Keep selected paths and feature flags bounded before loading assets.
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._send_json({"error": "Invalid request size."}, status=400)
        # Model and motion contents retain their independent byte budgets.
        # Long native macOS paths can legitimately exceed the former 16 KiB
        # limit even though the assets themselves remain independently bounded.
        max_request_bytes = 256 * 1024
        if length <= 0 or length > max_request_bytes:
            return self._send_json({"error": f"Model request size is {length} bytes; allowed range is 1–{max_request_bytes} bytes.",
                                    "error_code": "request_size", "request_bytes": length,
                                    "max_request_bytes": max_request_bytes}, status=400)
        params = self._read_json_body()
        if not isinstance(params, dict):
            return self._send_json({"error": "Choose at least one model file."}, status=400)
        if set(params) - {"paths", "motion_paths", "auto_face", "rigged", "archive_variants", "preview_only", "reimport", "game_platform"}:
            return self._send_json({"error": "Unsupported model viewer option."}, status=400)
        game_platform = params.get("game_platform")
        if game_platform is not None and game_platform not in ("android", "ios"):
            return self._send_json({"error": "Choose Android or iOS game assets."}, status=400)
        auto_face = params.get("auto_face", True)
        if not isinstance(auto_face, bool):
            return self._send_json({"error": "Automatic face loading must be on or off."}, status=400)
        rigged = params.get("rigged", False)
        if not isinstance(rigged, bool):
            return self._send_json({"error": "Interactive model loading must be on or off."}, status=400)
        preview_only = params.get("preview_only", False)
        if not isinstance(preview_only, bool):
            return self._send_json({"error": "Preview-only loading must be on or off."}, status=400)
        reimport = params.get("reimport", False)
        if not isinstance(reimport, bool):
            return self._send_json({"error": "Reimport must be on or off."}, status=400)
        paths = params.get("paths")
        if not isinstance(paths, list) or not 1 <= len(paths) <= 8:
            return self._send_json({"error": "Choose between one and eight model files."}, status=400)
        for index, path in enumerate(paths):
            if not isinstance(path, str) or not path.strip():
                return self._send_json({"error": f"Model source {index + 1} has no file path.", "error_code": "model_path"}, status=400)
            if len(path) > 4096:
                return self._send_json({"error": f"Model source {index + 1} path has {len(path)} characters; the limit is 4096.",
                                        "error_code": "model_path_size"}, status=400)
        motion_paths = params.get("motion_paths", [])
        from webtools.core import model_viewer, viewer_archive
        if not isinstance(motion_paths, list):
            return self._send_json({"error": "The motion source list must be a list of file paths.", "error_code": "motion_paths"}, status=400)
        if len(motion_paths) > model_viewer.MAX_MOTION_FILES:
            return self._send_json({"error": f"The motion library allows at most {model_viewer.MAX_MOTION_FILES} source files. Selected: {len(motion_paths)}.",
                                    "error_code": "motion_source_limit", "motion_files": len(motion_paths),
                                    "max_motion_files": model_viewer.MAX_MOTION_FILES}, status=400)
        if motion_paths and not rigged:
            return self._send_json({"error": "Enable interactive model loading before attaching motion source files.",
                                    "error_code": "motion_requires_rig"}, status=400)
        for index, path in enumerate(motion_paths):
            if not isinstance(path, str) or not path.strip():
                return self._send_json({"error": f"Motion source {index + 1} has no file path.", "error_code": "motion_path"}, status=400)
            if len(path) > 4096:
                return self._send_json({"error": f"Motion source {index + 1} path has {len(path)} characters; the limit is 4096.",
                                        "error_code": "motion_path_size"}, status=400)
        choices = params.get("archive_variants", {})
        indices = {str(index): index for index in range(len(paths))}
        if (not isinstance(choices, dict) or len(choices) > len(paths)
                or any(key not in indices for key in choices)):
            return self._send_json({"error": "Costume variant choices must use selected file numbers."}, status=400)
        if any(not isinstance(value, str) or value not in ("primary", "unmasked")
               for value in choices.values()):
            return self._send_json({"error": "Choose primary or unmasked for the costume variant."}, status=400)
        resolved = []
        input_paths = []
        for path in paths:
            real = os.path.realpath(os.path.expanduser(path))
            if not filebrowser.is_within_allowed(real):
                return self._send_json({"error": "Model file is outside the allowed folders."}, status=403)
            if not os.path.isfile(real):
                return self._send_json({"error": "Model file was not found."}, status=404)
            if real not in resolved:
                resolved.append(real)
            input_paths.append(real)
        resolved_motions = []
        for path in motion_paths:
            real = os.path.realpath(os.path.expanduser(path))
            if not filebrowser.is_within_allowed(real):
                return self._send_json({"error": "Motion file is outside the allowed folders."}, status=403)
            if not os.path.isfile(real):
                return self._send_json({"error": "Motion file was not found."}, status=404)
            if real not in resolved_motions and real not in resolved:
                resolved_motions.append(real)
        variant_choices = {}
        for index, choice in choices.items():
            original = input_paths[indices[index]]
            if original in variant_choices and variant_choices[original] != choice:
                return self._send_json({"error": "Conflicting costume variant choices refer to the same file."}, status=400)
            variant_choices[original] = choice
        from webtools.core.sukusta import default_sukusta_dir
        # The UI may select inputs and enable the feature; filesystem and CDN
        # context always come from this application, never from request JSON.
        cache_dir = os.path.join(os.path.realpath(default_sukusta_dir("")), ".viewer-cache")
        context = {
            "enabled": auto_face,
            "allow_download": auto_face,
            "repo_root": str(Path.cwd()),
            "library_roots": list(dict.fromkeys(
                os.path.realpath(root) for root in filebrowser.allowed_roots().values())),
            "cache_dir": cache_dir,
            # Game-assets import receipts survive a restart; face completion
            # reads them only for the exact imported model bytes.
            "game_models_dir": str(game_models_dir()),
        }
        try:
            with ExitStack() as opened:
                expanded = opened.enter_context(viewer_archive.expand_inputs(resolved, cache_dir, variant_choices=variant_choices,
                                                                             game_platform=game_platform))
                expanded_motions = []
                for source in resolved_motions:
                    motion_inputs = opened.enter_context(viewer_archive.expand_inputs([source], cache_dir))
                    expanded_motions.extend(path for path in motion_inputs.paths if path not in expanded_motions)
                if len(expanded_motions) > model_viewer.MAX_MOTION_FILES:
                    raise ValueError(f"The expanded motion library allows at most {model_viewer.MAX_MOTION_FILES} source files. Selected: {len(expanded_motions)}.")
                context.update(manifest_paths=expanded.manifest_paths, origins=expanded.origins)
                options = {"face_context": context}
                if reimport:
                    options["reimport"] = True
                if rigged:
                    options["rigged"] = True
                if expanded_motions:
                    options["motion_paths"] = expanded_motions
                result = model_viewer.prepare(expanded.paths, **options)
                native_platform = (result.get("rig") or {}).get("modelPlatform")
                if game_platform and native_platform and native_platform != game_platform:
                    raise ValueError("The game costume does not match the selected native platform.")
                if native_platform:
                    result["model_platform"] = native_platform
                result["source_names"] = expanded.source_names
                # Indices select among the caller's already jailed inputs, never
                # arbitrary archive members or temporary extracted paths.
                result["variants"] = [
                    {"source_index": input_paths.index(item["source_path"]),
                     "source_name": item["source_name"], "selected": item["selected"],
                     "choices": item["choices"]}
                    for item in expanded.variants]
                # Snapshot selected inputs and the completed preview's verified
                # facial sources while archive members still exist. Retained
                # motion sources never become persistent model-edit inputs.
                if rigged and not preview_only:
                    from webtools.core import model_edits
                    try:
                        result["editing"] = model_edits.register_session(
                            result["id"], expanded.paths, result.get("rig") or {},
                            originals=getattr(expanded, "editing_originals", None) or resolved, origins=expanded.origins,
                            archive_members=getattr(expanded, "archive_members", {}),
                            variants=(expanded.editing_variants if getattr(expanded, "editing_variants", None) is not None else
                                      {item["source_path"]: item["selected"] for item in expanded.variants}),
                            cache_dir=cache_dir, companions=model_viewer.get_editing_companions(result["id"]))
                        if result["editing"].get("available"):
                            from webtools.core import viewer_mod_flow
                            editing_context = model_edits.mod_source_context(result["editing"]["token"])
                            result["editing"]["modPackaging"] = viewer_mod_flow.metadata(
                                editing_context,
                                repo_root=Path.cwd(),
                                cache_root=game_models_dir(),
                                language=self._lang())
                            physics = result["editing"].get("physics")
                            if isinstance(physics, dict) and isinstance(physics.get("native"), dict):
                                from webtools.core import viewer_physics_runtime
                                physics["native"]["runtime"] = viewer_physics_runtime.describe(
                                    editing_context,
                                    physics, repo_root=Path.cwd(),
                                    cache_root=game_models_dir())
                            from webtools.core import viewer_scene_roles
                            if (result["editing"]["modPackaging"].get("characterId") == 209 and
                                    viewer_scene_roles.pending_supported_nodes(editing_context)):
                                model_edits._session(result["id"])["allowEmptySceneReset"] = True
                                result["editing"]["allowEmptyScenePackage"] = True
                            if getattr(expanded, "scene_context", None):
                                from webtools.core import viewer_scene_roles
                                result["editing"]["initialState"] = viewer_scene_roles.register_reopened(
                                    result["id"], expanded.scene_context)
                                # Face rows a Rina board view holds but cannot edit.
                                result["editing"]["heldFaceOutlines"] = model_edits.held_summary(
                                    model_edits._session(result["id"]))
                                result["editing"]["allowEmptySceneReset"] = True
                                # A scene package names its own target member
                                # (Rina's board shared with another member).
                                # The scene keeps its face for authoring; it is
                                # included by default only if its Mod ZIP shipped it.
                                scene_names = viewer_mod_flow.scene_name_bases(Path.cwd(), expanded.scene_context["metadata"])
                                result["editing"]["modPackaging"].update(
                                    nameBase=scene_names.get(self._lang(), scene_names["en"]),
                                    nameBases=scene_names, nameTexts=None, nameOwner=None,
                                    characterId=209, requiresCounterpart=False, sceneRoles=True)
                            else:
                                # Re-edit from original: the saved copy of a
                                # reopened scene's canonical originals.
                                preserved = viewer_scene_roles.register_preserved(result["id"], editing_context)
                                if preserved is not None:
                                    result["editing"]["allowEmptySceneReset"] = True
                                    # Named after the scene's target member, as
                                    # reopening the scene ZIP is.
                                    scene_names = viewer_mod_flow.scene_name_bases(Path.cwd(), preserved)
                                    result["editing"]["modPackaging"].update(
                                        nameBase=scene_names.get(self._lang(), scene_names["en"]),
                                        nameBases=scene_names, nameTexts=None, nameOwner=None,
                                        characterId=209, requiresCounterpart=False, sceneRoles=True)
                            # The face option as the costume opens (its scene
                            # registered above): on for a face of its own, and
                            # whether a kept face could be checked against the
                            # game's original, read as automatic faces are.
                            result["editing"]["modPackaging"].update(viewer_mod_flow.face_option(
                                editing_context, repo_root=Path.cwd(), face_cache_root=cache_dir, face_context=context,
                                download=bool(context.get("allow_download")),
                                owner_hint=result["editing"]["modPackaging"].get("characterId")))
                    except (ValueError, OSError) as exc:
                        if getattr(expanded, "scene_context", None):
                            raise
                        # A bounded editing-cache failure must not prevent
                        # opening an otherwise valid read-only model.
                        result["editing"] = {"available": False, "reason": str(exc)}
            return self._send_json(result)
        except (ValueError, TypeError) as exc:
            return self._send_json({"error": str(exc)}, status=400)
        except FileNotFoundError:
            return self._send_json({"error": "Model file was not found."}, status=404)
        except TimeoutError:
            return self._send_json({"error": "Model preparation timed out. Try fewer files."}, status=503)

    def _api_viewer_model_labels(self):
        """Readable member/costume names for chosen model files (display only).

        Labels come from the same verified receipts as the viewer's game
        bindings, or from a Mod ZIP's own names; identities stay paths/hashes.
        """
        try:
            params = self._viewer_feature_request({"paths"}, max_bytes=128 * 1024, token=False)
            paths = params["paths"]
            from webtools.core import model_labels
            if (not isinstance(paths, list) or not 1 <= len(paths) <= model_labels.MAX_PATHS
                    or any(not isinstance(path, str) or not path or len(path) > 4096 or "\0" in path for path in paths)):
                raise ValueError("Choose between one and sixteen model files.")
            allowed, rows = [], []
            for path in paths:
                real = os.path.realpath(os.path.expanduser(path))
                allowed.append(real if filebrowser.is_within_allowed(real) and os.path.isfile(real) else None)
            described = model_labels.describe_paths([path for path in allowed if path], repo_root=Path.cwd(),
                                                    cache_root=game_models_dir())
            found = iter(described)
            for path, real in zip(paths, allowed):
                parts = next(found) if real else {"file": os.path.basename(path)}
                rows.append({"path": path, **(model_labels.safe_parts(parts) or {})})
            return self._send_json({"labels": rows})
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_viewer_model(self, name):
        import re
        match = re.fullmatch(r"([a-f0-9]{32})\.glb", name)
        if not match:
            return self._send_json({"error": "Model preview was not found."}, status=404)
        from webtools.core import model_viewer
        data = model_viewer.get_model(match.group(1))
        if data is None:
            return self._send_json({"error": "Model preview expired. Load the model again."}, status=404)
        return self._send_bytes(data, "model/gltf-binary",
                                extra_headers={"Cache-Control": "no-store"})

    def _api_viewer_game_catalog(self):
        from webtools.core import game_models
        from sqlite3 import Error as SQLiteError
        try:
            query = self._query()
            if len(urlsplit(self.path).query) > 2048 or set(query) - {"region", "character", "search", "lang"} or any(len(values) != 1 for values in query.values()):
                raise ValueError("Unsupported game asset search.")
            result = game_models.catalog(Path.cwd(), language=self._lang(),
                region=(query.get("region") or [""])[0],
                character=(query.get("character") or [""])[0],
                search=(query.get("search") or [""])[0])
            return self._send_json(result)
        except (ValueError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)
        except SQLiteError:
            return self._send_json({"error": "Game assets are unavailable. Start or prepare the server data first."}, status=400)

    def _api_viewer_game_import(self):
        from webtools.core import game_models
        from webtools.core.sukusta import default_sukusta_dir
        from sqlite3 import Error as SQLiteError
        try:
            origins = self.headers.get_all("Origin", [])
            if len(origins) > 1 or self.headers.get("Sec-Fetch-Site") == "cross-site":
                raise PermissionError("Open the editor from this app before loading game assets.")
            if origins:
                origin = urlsplit(origins[0])
                if (origin.scheme not in ("http", "https") or origin.username or origin.password
                        or origin.path not in ("", "/") or origin.query or origin.fragment
                        or origin.netloc.lower() != (self.headers.get("Host") or "").lower()):
                    raise PermissionError("Open the editor from this app before loading game assets.")
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise ValueError("Invalid game asset request size.") from None
            if self.headers.get("Transfer-Encoding") or not 0 < length <= 4096:
                raise ValueError("The game asset request is too large or empty.")
            selection = self._read_json_body()
            if not isinstance(selection, dict):
                raise ValueError("Choose a valid costume and download option.")
            reimport = selection.pop("reimport", False)
            if not isinstance(reimport, bool):
                raise ValueError("Reimport must be on or off.")
            record = game_models.validate_selection(Path.cwd(), selection, self._lang())
            output_root = game_models_dir()
            if record.get("purpose") == "transplant":
                output_root = output_root / "transplant-bodies"
            if output_root.is_symlink() or not filebrowser.is_within_allowed(output_root):
                raise PermissionError("The game model cache is outside the allowed folders.")
            job = MANAGER.create("viewer_game_assets")
            MANAGER.run_async(job, lambda active: game_models.run_import(active,
                repo_root=Path.cwd(), output_root=output_root, record=record,
                **({"reimport": True} if reimport else {})))
            return self._send_json({"job_id": job.id})
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)
        except SQLiteError:
            return self._send_json({"error": "Game assets are unavailable. Start or prepare the server data first."}, status=400)

    def _api_costume_platform_match(self):
        from sqlite3 import Error as SQLiteError
        from webtools.core import costume_platform_source

        try:
            payload = self._viewer_feature_request(
                {"path", "direction", "region"}, max_bytes=12288, token=False, optional_fields={"packs_dir"})
            return self._send_json(costume_platform_source.match(Path.cwd(), payload, language=self._lang()))
        except PermissionError:
            return self._send_json({"error": "Open the editor from this app and choose files in the allowed library."}, status=403)
        except (OSError, SQLiteError):
            return self._send_json({"error": "The costume or game catalog could not be read."}, status=400)
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _viewer_feature_request(self, fields, *, max_bytes=512 * 1024, token=True, optional_fields=()):
        """Validate same-origin feature requests before doing work or starting jobs."""
        self._require_editor_origin()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Invalid editing request size.") from None
        if self.headers.get("Transfer-Encoding") or not 0 < length <= max_bytes:
            raise ValueError("The editing request is too large or empty.")
        params = self._read_json_body()
        if (not isinstance(params, dict) or not set(fields).issubset(params)
                or set(params) - set(fields) - set(optional_fields)):
            raise ValueError("Unsupported editing request.")
        if token:
            import re
            if not isinstance(params.get("token"), str) or not re.fullmatch(r"[a-f0-9]{32}", params["token"]):
                raise ValueError("Load the original model before editing it.")
        return params

    def _viewer_feature_output(self, relative):
        from webtools.core.sukusta import default_sukusta_dir
        result = Path(default_sukusta_dir(relative)).resolve()
        if not filebrowser.is_within_allowed(result):
            raise PermissionError("The model output folder is outside the allowed folders.")
        return result

    def _api_viewer_motion_catalog(self):
        from webtools.core import game_motions
        from sqlite3 import Error as SQLiteError
        try:
            query = self._query()
            if (len(urlsplit(self.path).query) > 2048 or
                    set(query) - {"region", "character", "category", "search", "lang", "offset", "song_type"} or
                    any(len(values) != 1 for values in query.values())):
                raise ValueError("Unsupported game motion search.")
            return self._send_json(game_motions.catalog(Path.cwd(), language=self._lang(),
                **{key: (query.get(key) or [default])[0] for key, default in
                   (("region", ""), ("character", ""), ("category", "home"), ("search", ""),
                    ("offset", "0"), ("song_type", "all"))}))
        except (ValueError, OSError, SQLiteError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_viewer_motion_import(self):
        from webtools.core import game_motions
        from sqlite3 import Error as SQLiteError
        try:
            params = self._viewer_feature_request({"region", "character", "category", "motion", "download"},
                optional_fields={"performer", "audio", "target_character", "platform"}, max_bytes=4096, token=False)
            record = game_motions.validate_selection(Path.cwd(), params, self._lang())
            output = self._viewer_feature_output("cache/viewer/game-motions")
            job = MANAGER.create("viewer_game_motions")
            MANAGER.run_async(job, lambda current: game_motions.run_import(current,
                repo_root=Path.cwd(), output_root=output, record=record))
            return self._send_json({"job_id": job.id})
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, OSError, SQLiteError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_viewer_mesh(self, operation):
        from webtools.core import viewer_mesh_tools
        try:
            fields = {"inspect": {"token"}, "data": {"token", "mesh"},
                      "export": {"token", "state", "bodyState"}, "uv-move": {"token", "mesh", "move", "bodyState"}}[operation]
            params = self._viewer_feature_request(fields, max_bytes=(32 * 1024 * 1024 if operation in ("export", "uv-move") else 64 * 1024))
            if operation == "inspect":
                result = viewer_mesh_tools.inspect(params["token"])
            elif operation == "data":
                result = viewer_mesh_tools.data(params["token"], params["mesh"])
            elif operation == "uv-move":
                state = {"version": 1, "meshes": [{"mesh": params["mesh"], "uvMove": params["move"]}]}
                result = viewer_mesh_tools.export(params["token"], state, self._viewer_feature_output("modded/viewer"),
                                                  body_state=params["bodyState"])
            else:
                from webtools.core import viewer_mod_flow
                runtime_root = Path(getattr(MANAGER, "_runtime_root", Path.cwd())).resolve()
                body_state = params["bodyState"] if params["bodyState"] is not None else {"version": 1, "edits": []}
                result = viewer_mod_flow.export_current(params["token"], body_state,
                    self._viewer_feature_output("modded/viewer"), mesh_state=params["state"],
                    allow_empty=True, repo_root=runtime_root,
                    cache_root=self._viewer_feature_output("cache/viewer/game-models"))
            return self._send_json(result)
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except TimeoutError as exc:
            return self._send_json({"error": str(exc)}, status=503)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_texture_project(self, operation):
        from webtools.core import texture_project_io
        try:
            fields = {"path"} if operation == "open" else {"project", "name"}
            params = self._viewer_feature_request(fields, token=False,
                max_bytes=64 * 1024 if operation == "open" else texture_project_io.MAX_BYTES + 64 * 1024)
            if operation == "open":
                source = params["path"]
                if not isinstance(source, str) or not 0 < len(source) <= 4096:
                    raise ValueError("Choose a texture project file.")
                source = os.path.realpath(os.path.expanduser(source))
                if not filebrowser.is_within_allowed(source):
                    raise PermissionError("The texture project is outside the allowed folders.")
                result = {"project": texture_project_io.open_project(source)}
            else:
                result = texture_project_io.save_project(params["project"], params["name"],
                    self._viewer_feature_output("modded/textures/projects"))
                result["url"] = "/api/download?path=" + quote(result["path"], safe="")
            return self._send_json(result)
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_texture_image_file(self, operation):
        from webtools.core import texture_image_io
        try:
            fields = {"path"} if operation == "open" else {"png", "name"}
            params = self._viewer_feature_request(fields, token=False,
                max_bytes=64 * 1024 if operation == "open" else 12 * 1024 * 1024)
            if operation == "open":
                source = params["path"]
                if not isinstance(source, str) or not 0 < len(source) <= 4096:
                    raise ValueError("Choose a PNG image file.")
                source = os.path.realpath(os.path.expanduser(source))
                if not filebrowser.is_within_allowed(source):
                    raise PermissionError("The PNG image is outside the allowed folders.")
                result = texture_image_io.open_png(source)
            else:
                result = texture_image_io.save_png(params["png"], params["name"],
                    self._viewer_feature_output("modded/textures"))
                result["url"] = "/api/download?path=" + quote(result["path"], safe="")
            return self._send_json(result)
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_texture_resize(self):
        from webtools.core import texture_resize
        try:
            self._require_editor_origin()
            query = self._query()
            fields = ("sourceWidth", "sourceHeight", "width", "height")
            if set(query) != set(fields) or any(len(query[key]) != 1 for key in fields):
                raise ValueError("Choose the original and target texture dimensions.")
            sizes = tuple(int(query[key][0]) for key in fields)
            source, target = sizes[:2], sizes[2:]
            texture_resize.validate_sizes(source, target)
            length = int(self.headers.get("Content-Length") or 0)
            if (self.headers.get("Transfer-Encoding") or self.headers.get_content_type() != "application/octet-stream"
                    or length != source[0] * source[1] * 4):
                raise ValueError("Send exactly the original texture's RGBA pixels.")
            if not texture_resize.waifu_available():
                raise ValueError("Local Waifu2x is unavailable.")
            if not texture_resize.RESIZE_SLOT.acquire(blocking=False):
                return self._send_json({"error": "Another texture is being upscaled. Try again after it finishes."}, status=409)
            try:
                data = self.rfile.read(length)
                result = texture_resize.upscale_rgba(data, source, target)
                return self._send_bytes(result, "application/octet-stream")
            finally:
                texture_resize.RESIZE_SLOT.release()
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_viewer_texture(self, operation):
        from webtools.core import viewer_texture_tools
        try:
            fields = {"inspect": {"token"}, "data": {"token", "texture"}, "cheek": {"token"},
                      "decode": {"token", "texture", "png"}, "image": {"png"}}[operation]
            params = self._viewer_feature_request(fields, max_bytes=(12 * 1024 * 1024 if operation in ("decode", "image") else 64 * 1024), token=operation != "image")
            if operation == "inspect":
                result = viewer_texture_tools.inspect(params["token"])
            elif operation == "data":
                result = viewer_texture_tools.data(params["token"], params["texture"])
            elif operation == "cheek":
                result = viewer_texture_tools.cheek(params["token"])
            elif operation == "decode":
                result = viewer_texture_tools.decode(params["token"], params["texture"], params["png"])
            else:
                result = viewer_texture_tools.decode_image(params["png"])
            return self._send_json(result)
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except TimeoutError as exc:
            return self._send_json({"error": str(exc)}, status=503)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_viewer_transplant(self, operation):
        from webtools.core import viewer_transplants
        try:
            if operation == "inspect":
                params = self._viewer_feature_request({"donor", "variant"}, token=False, optional_fields={"renderer", "operation"})
                arguments = {"cache_root": self._viewer_feature_output(".viewer-cache")}
                for key in ("renderer", "operation"):
                    if key in params:
                        arguments[key] = params[key]
                return self._send_json(viewer_transplants.inspect_donor(params["donor"], params["variant"], **arguments))
            params = self._viewer_feature_request({"token", "state", "donor", "variant", "operation", "partRoot", "cutLow", "cutHigh", "region"},
                optional_fields=viewer_transplants.OPTIONAL_FIELDS, max_bytes=32 * 1024 * 1024)
            request = viewer_transplants.validate_request(params)
            output = self._viewer_feature_output("modded/viewer")
            cache = self._viewer_feature_output(".viewer-cache")
            job = MANAGER.create("viewer_transplant")
            MANAGER.run_async(job, lambda current: viewer_transplants.run_transplant(current,
                request, output_root=output, cache_root=cache, repo_root=Path.cwd(),
                physics_cache_root=self._viewer_feature_output("cache/viewer/game-models")))
            return self._send_json({"job_id": job.id})
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_viewer_thumbnail(self, operation):
        from webtools.core import model_viewer, viewer_thumbnails
        try:
            optional = {"kind", "params", "token", "state", "character_id", "counterpart_path",
                        "selected_variant", "item_id", "cache_key", "profile_digest", "png", "render",
                        "mesh_state", "include_face_edits", "thumbnail_fit_full"}
            params = self._viewer_feature_request(set(), optional_fields=optional,
                max_bytes=(16 if operation == "plan" else 4) * 1024 * 1024, token=False)
            handler = {"plan": viewer_thumbnails.plan, "model": viewer_thumbnails.model,
                       "render": viewer_thumbnails.store}[operation]
            return self._send_json(handler(params))
        except model_viewer.ViewerBusyError as exc:
            return self._send_json({"error": str(exc)}, status=409)
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _viewer_edit_request(self, fields, *, optional_fields=(), max_bytes=512 * 1024):
        """Bound writes to source-bound sessions, without caller output paths."""
        origin = self.headers.get("Origin")
        if origin:
            parsed = urlsplit(origin)
            if (parsed.scheme not in ("http", "https") or parsed.username
                    or parsed.password or parsed.path not in ("", "/")
                    or parsed.query or parsed.fragment
                    or parsed.netloc.lower() != (self.headers.get("Host") or "").lower()):
                raise PermissionError("Open the editor from this app before saving changes.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Invalid editing request size.") from None
        if not 0 < length <= max_bytes:
            raise ValueError("The editing request is too large or empty.")
        params = self._read_json_body()
        if not isinstance(params, dict) or not set(fields).issubset(params) or set(params) - set(fields) - set(optional_fields):
            raise ValueError("Unsupported editing request.")
        import re
        if not isinstance(params.get("token"), str) or not re.fullmatch(r"[a-f0-9]{32}", params["token"]):
            raise ValueError("Load the original model before editing it.")
        return params

    def _api_viewer_edit_export(self):
        try:
            params = self._viewer_edit_request({"token", "state"}, optional_fields={"mesh_state"}, max_bytes=32 * 1024 * 1024)
            if not isinstance(params["state"], dict):
                raise ValueError("Invalid model editing values.")
            from webtools.core import model_edits
            from webtools.core.sukusta import default_sukusta_dir
            # Validate before creating a background job so expired sessions and
            # invalid input remain actionable errors beside the save control.
            validator = getattr(model_edits, "validate_state", None)
            validated_state = params["state"]
            if validator is not None:
                validated_state = validator(params["token"], params["state"], allow_empty=True)
            output_dir = os.path.realpath(default_sukusta_dir("modded/viewer"))
            if not filebrowser.is_within_allowed(output_dir):
                raise PermissionError("The model output folder is outside the allowed folders.")
            job = MANAGER.create("viewer_body_edit")

            def save(current):
                if current.should_stop():
                    return "Model saving was cancelled."
                current.progress(0, 1)
                from webtools.core import viewer_mod_pair_edits, viewer_mod_flow
                context = model_edits.mod_source_context(params["token"])
                source_cache = game_models_dir()
                runtime_root = Path(getattr(MANAGER, "_runtime_root", Path.cwd())).resolve()
                mesh_state = viewer_mod_flow.normalize_mesh_state(params.get("mesh_state"))
                result = viewer_mod_flow.export_current(params["token"], params["state"], output_dir,
                    mesh_state=mesh_state, allow_empty=True, repo_root=runtime_root,
                    cache_root=source_cache, log=current.log)
                # A declared costume family includes the platform alternatives
                # stored in the same ZIP. Apply the edit intent to each original
                # rig before exposing the saved copy, regardless of host OS.
                try:
                    paired = (viewer_mod_pair_edits.apply_pair_edits(
                        context, result, validated_state, pair=None, job=current)
                        if mesh_state is None else {"result": result, "summary": []})
                except Exception:
                    viewer_mod_flow.discard_failed_export(result, output_dir)
                    raise
                result = paired["result"]
                if paired.get("summary"):
                    result["paired_edits"] = paired["summary"]
                from webtools.core import viewer_physics_runtime
                result["derived_runtime"] = viewer_physics_runtime.inherit_export(context, result["preview_paths"],
                    repo_root=runtime_root, cache_root=source_cache)
                # Re-editing opens these immutable original copies, so retain
                # their verified game selection without relying on filenames.
                source_cache = game_models_dir()
                if filebrowser.is_within_allowed(source_cache):
                    try:
                        viewer_mod_flow.remember_export_sources(context, result,
                            repo_root=Path(getattr(MANAGER, "_runtime_root", Path.cwd())).resolve(), cache_root=source_cache)
                    except (OSError, ValueError, TypeError):
                        current.log("The model was saved, but its automatic game-pairing receipt could not be retained.")
                # Only fully written copies are exposed. The source files are
                # never replaced, and each export owns a distinct directory.
                current._viewer_edit_result = result
                for path in result.get("output_paths", []):
                    current.add_output(path)
                recipe_path = result.get("recipe_path")
                if recipe_path:
                    current.add_output(recipe_path)
                current.progress(1, 1)
                return "Edited model and editing recipe saved."

            MANAGER.run_async(job, save)
            return self._send_json({"job_id": job.id})
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError) as exc:
            return self._send_json({"error": str(exc)}, status=400)
        except FileNotFoundError:
            return self._send_json({"error": "The original model is no longer available. Load it again."}, status=404)
        except TimeoutError:
            return self._send_json({"error": "Another model is saving. Try again shortly."}, status=503)

    def _require_local_tools_host(self, message):
        try:
            if len(self.headers.get_all("Host", [])) != 1:
                raise ValueError()
            host = urlsplit("//" + (self.headers.get("Host") or ""))
            address, port = self.server.server_address[:2]
            bound = ipaddress.ip_address(address)
            hostname = host.hostname or ""
            if host.username or host.password or host.path or host.query or host.fragment or (host.port or 80) != port:
                raise ValueError()
            if hostname.lower() == "localhost":
                allowed_host = bound.is_loopback or bound.is_unspecified
            else:
                literal = ipaddress.ip_address(hostname)
                allowed_host = bound.is_unspecified or literal == bound or bound.is_loopback and literal.is_loopback
            if not allowed_host:
                raise ValueError()
        except ValueError:
            raise PermissionError(message) from None

    def _viewer_mod_request(self, fields, *, optional_fields=(), max_bytes=512 * 1024):
        """Validate app-origin writes; Mod installation accepts an opaque token."""
        import re
        self._require_local_tools_host("Open the editor at its local app address before creating or adding a Mod ZIP.")
        origins = self.headers.get_all("Origin", [])
        if len(origins) > 1 or self.headers.get("Sec-Fetch-Site") == "cross-site":
            raise PermissionError("Open the editor from this app before creating or adding a Mod ZIP.")
        if origins:
            origin = urlsplit(origins[0])
            if (origin.scheme not in ("http", "https") or origin.username or origin.password
                    or origin.path not in ("", "/") or origin.query or origin.fragment
                    or origin.netloc.lower() != (self.headers.get("Host") or "").lower()):
                raise PermissionError("Open the editor from this app before creating or adding a Mod ZIP.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise ValueError("Invalid Mod ZIP request size.") from None
        if self.headers.get("Transfer-Encoding") or not 0 < length <= max_bytes:
            raise ValueError("The Mod ZIP request is too large or empty.")
        params = self._read_json_body()
        if (not isinstance(params, dict) or not set(fields).issubset(params)
                or set(params) - set(fields) - set(optional_fields)):
            raise ValueError("Unsupported Mod ZIP request.")
        key = "token" if "token" in fields else "package_token"
        if not isinstance(params.get(key), str) or not re.fullmatch(r"[a-f0-9]{32}", params[key]):
            raise ValueError("Open the original model or create a fresh Mod ZIP first.")
        return params

    def _api_viewer_edit_package(self):
        try:
            from webtools.core import model_edits, viewer_mod_flow
            from webtools.core.sukusta import default_sukusta_dir
            params = self._viewer_mod_request({"token", "state", "display_name", "character_id", "counterpart_path", "selected_variant"}, optional_fields={"thumbnail_token", "mesh_state", "include_face_edits", "name_parts"}, max_bytes=32 * 1024 * 1024)
            name_parts = viewer_mod_flow.validate_name_parts(params.get("name_parts"))
            language = self._lang()
            include_face_edits = params.get("include_face_edits")
            if "include_face_edits" in params and type(include_face_edits) is not bool:
                raise ValueError("Choose whether to include face and mouth edits for this costume.")
            thumbnail_token = params.get("thumbnail_token", "")
            import re
            if not isinstance(thumbnail_token, str) or thumbnail_token and not re.fullmatch(r"[a-f0-9]{32}", thumbnail_token):
                raise ValueError("Prepare a valid automatic thumbnail before saving its Mod ZIP.")
            viewer_mod_flow.validate_options(params["display_name"], params["character_id"], params["counterpart_path"], params["selected_variant"])
            model_edits.validate_state(params["token"], params["state"], allow_empty=True)
            mesh_state = viewer_mod_flow.normalize_mesh_state(params.get("mesh_state"))
            counterpart = params["counterpart_path"]
            if counterpart:
                if len(counterpart) > 4096:
                    raise ValueError("Choose a valid Rina counterpart file.")
                counterpart = os.path.realpath(counterpart)
                if not filebrowser.is_within_allowed(counterpart) or not os.path.isfile(counterpart):
                    raise PermissionError("The Rina counterpart is outside the allowed model folders.")
            output_root = Path(default_sukusta_dir("modded/viewer")).resolve()
            mods_root = Path(default_sukusta_dir("")).resolve() / viewer_mod_flow.MODS_FOLDER
            cache_root = game_models_dir()
            if not all(filebrowser.is_within_allowed(path) for path in (output_root, mods_root, cache_root)):
                raise PermissionError("The Mod ZIP output folder is outside the allowed folders.")
            runtime_root = Path(getattr(MANAGER, "_runtime_root", Path.cwd())).resolve()
            # The face cache prepare completes faces into (catalog originals).
            face_cache_root = os.path.join(os.path.realpath(default_sukusta_dir("")), ".viewer-cache")
            # Whether the game provides a face left out is checked again from
            # that cache and the local packs; opening the costume tried the
            # asset server already.
            face_context = {"repo_root": str(runtime_root), "cache_dir": face_cache_root, "allow_download": False,
                            "library_roots": list(dict.fromkeys(
                                os.path.realpath(root) for root in filebrowser.allowed_roots().values()))}
            job = MANAGER.create("viewer_body_mod")

            def package(current):
                current.progress(0, 3)
                result = viewer_mod_flow.create_package(params["token"], params["state"],
                    output_root=output_root, mods_root=mods_root, repo_root=runtime_root, cache_root=cache_root,
                    display_name=params["display_name"], character_id=params["character_id"],
                    counterpart_path=counterpart, selected_variant=params["selected_variant"],
                    thumbnail_token=thumbnail_token, mesh_state=mesh_state,
                    include_face_edits=include_face_edits, name_parts=name_parts, language=language,
                    face_cache_root=face_cache_root, face_context=face_context, job=current)
                current._viewer_edit_result = result
                for path in result["output_paths"]:
                    current.add_output(path)
                current.progress(3, 3)
                return "Mod ZIP and editing recipe saved."

            MANAGER.run_async(job, package)
            return self._send_json({"job_id": job.id})
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_viewer_edit_install(self):
        try:
            from webtools.core import viewer_mod_flow
            from webtools.core.sukusta import default_sukusta_dir
            params = self._viewer_mod_request({"package_token"})
            viewer_mod_flow.validate_install(params["package_token"])
            runtime_root = Path(getattr(MANAGER, "_runtime_root", Path.cwd())).resolve()
            library_root = Path(default_sukusta_dir("")).resolve()
            if not filebrowser.is_within_allowed(library_root):
                raise PermissionError("The costume library is outside the allowed folders.")
            job = MANAGER.create("viewer_mod_install")

            def install(current):
                result = viewer_mod_flow.install_package(params["package_token"],
                    repo_root=runtime_root, library_root=library_root, job=current)
                current._viewer_edit_result = result
                current.add_output(result["mod_package"]["package_path"])
                return result["summary"]

            from adminui.jobs import JobManager as GuardedJobManager
            if isinstance(MANAGER, GuardedJobManager):
                MANAGER.run_async(job, install)
            else:
                # The standalone editor normally has a lighter job manager.
                # Give this database mutation the same lifecycle/lease order
                # as the native apps, including deferred restart after unlock.
                def guarded_install(current):
                    from adminui.serverctl import whole_job_server
                    from database_maintenance import guard
                    with whole_job_server(current.log) as lifecycle:
                        with guard(runtime_root):
                            summary = install(current)
                            lifecycle.successful = not current.should_stop()
                    return summary
                MANAGER.run_async(job, guarded_install)
            return self._send_json({"job_id": job.id})
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_viewer_edit_accessories(self):
        """Read-only, original-bound accessory corrections for the live preview."""
        try:
            params = self._viewer_edit_request({"token", "state"})
            if not isinstance(params["state"], dict):
                raise ValueError("Invalid model editing values.")
            from webtools.core import model_edits
            result = model_edits.accessory_preview(params["token"], params["state"])
            return self._send_json(result)
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError, OSError) as exc:
            return self._send_json({"error": str(exc)}, status=400)

    def _api_viewer_edit_restore(self):
        try:
            params = self._viewer_edit_request({"token", "recipe"}, max_bytes=64 * 1024 * 1024)
            if not isinstance(params["recipe"], dict):
                raise ValueError("Choose an editing recipe for this original model.")
            from webtools.core import model_edits, viewer_mod_flow
            snapshot = getattr(model_edits, "held_snapshot", None)
            before = snapshot(params["token"]) if snapshot is not None else None
            if params["recipe"].get("tool") == "mesh-tools":
                result = viewer_mod_flow.restore_current(params["token"], params["recipe"])
            else:
                result = {"state": model_edits.restore(params["token"], params["recipe"])}
            if before is not None:
                # Face rows a Rina board view holds (it cannot edit them): what
                # is held now, and a notice when this recipe released some.
                result.update(model_edits.held_response(params["token"], before))
            return self._send_json(result)
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)
        except (ValueError, TypeError, KeyError) as exc:
            return self._send_json({"error": str(exc)}, status=400)
        except FileNotFoundError:
            return self._send_json({"error": "The original model is no longer available. Load it again."}, status=404)

    def _api_viewer_edit_result(self, job_id):
        import re
        if not re.fullmatch(r"[a-f0-9]{12}", job_id):
            return self._send_json({"error": "The saved model was not found."}, status=404)
        job = MANAGER.get(job_id)
        if job is None or job.tool_id not in ("viewer_body_edit", "viewer_body_mod", "viewer_mod_install"):
            return self._send_json({"error": "The saved model was not found."}, status=404)
        if not job.is_done:
            return self._send_json({"status": job.status}, status=202)
        result = getattr(job, "_viewer_edit_result", None)
        if job.status != "done" or not isinstance(result, dict):
            return self._send_json({"error": "The model was not saved. Check the save status and try again."}, status=400)
        return self._send_json(result)

    def _api_options(self, spec):
        """Serve a dynamic_select field's options: /api/options/<tool>/<field>.
        The field's `options_fn` is called with the query params (its `depends`
        field values, e.g. the donor path). Path dependencies are jailed to the
        allowed roots, exactly like a run."""
        tool_id, _, field_name = spec.partition("/")
        tool = registry.get_tool(tool_id)
        if not tool:
            return self._send_json({"error": "unknown tool", "options": []}, status=404)
        field = next((f for f in tool.get("fields", []) if f.get("name") == field_name), None)
        fn = field.get("options_fn") if field else None
        if not callable(fn):
            return self._send_json({"error": "no options for field", "options": []}, status=404)
        q = {k: v[0] for k, v in self._query().items()}
        by_name = {f.get("name"): f for f in tool.get("fields", [])}
        for dep in field.get("depends", []):
            val = q.get(dep)
            depf = by_name.get(dep)
            if val and depf and depf.get("type") in ("path", "dir") \
                    and not filebrowser.is_within_allowed(val):
                return self._send_json({"error": f"{dep} is outside the allowed roots",
                                        "options": []}, status=403)
        try:
            return self._send_json({"options": fn(q) or []})
        except Exception as exc:  # noqa: BLE001
            return self._send_json({"error": str(exc), "options": []})

    def _validate_run_paths(self, tool, params):
        """Reject any path/dir param that points outside the allowed roots."""
        for field in tool.get("fields", []):
            if field["type"] in ("path", "dir"):
                val = params.get(field["name"])
                if val and not filebrowser.is_within_allowed(val):
                    raise PermissionError(f"{field['name']} is outside the allowed roots")
            elif field["type"] == "paths":
                for p in str(params.get(field["name"]) or "").split("\n"):
                    p = p.strip()
                    if p and not filebrowser.is_within_allowed(p):
                        raise PermissionError(f"{field['name']} is outside the allowed roots")

    def _api_run(self, tool_id):
        tool = registry.get_tool(tool_id)
        if not tool:
            return self._send_json({"error": f"unknown tool: {tool_id}"}, status=404)
        params = self._read_json_body()
        try:
            self._validate_run_paths(tool, params)
        except PermissionError as exc:
            return self._send_json({"error": str(exc)}, status=403)

        job = MANAGER.create(tool_id)
        run_fn = tool["run"]
        if params.get("mode") == "multi" and not tool.get("group_selected_inputs"):
            from webtools.tools.common import run_multi
            MANAGER.run_async(job, lambda j: run_multi(run_fn, j, params))
        else:
            MANAGER.run_async(job, lambda j: run_fn(j, params))
        return self._send_json({"job_id": job.id})

    def _api_events(self, job_id):
        job = MANAGER.get(job_id)
        if not job:
            return self._send_json({"error": "unknown job"}, status=404)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Accel-Buffering", "no")  # disable any proxy buffering
        self.send_header("Connection", "close")
        self.end_headers()
        # Some Android WebViews buffer a streamed response until a few KB have
        # arrived, which makes every log line appear at once only when the job
        # finishes. A padding comment flushed up front primes the pipe so events
        # are delivered live from the first one.
        self.wfile.write(b":" + b" " * 2048 + b"\n\n")
        self.wfile.flush()

        index = 0
        try:
            while True:
                event = job.event_at(index, timeout=2.0)
                if event is None:
                    if job.is_done and index >= job.event_count:
                        break
                    # heartbeat comment keeps proxies/WebViews from dropping us
                    # (and keeps their buffer flushing) — kept short for liveness
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                payload = json.dumps(event)
                self.wfile.write(f"data: {payload}\n\n".encode("utf-8"))
                self.wfile.flush()
                index += 1
                if event.get("type") == "done":
                    break
        except (BrokenPipeError, ConnectionResetError):
            return None


def serve(host: str, port: int):
    mimetypes.add_type("application/javascript", ".js")
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
