"""
Purpose: Specify `POST /save-video`, the video way into "Their voice" (songs, stories, poems).

What: mounts the router with a stand-in for the existing direct-save handler and uploads real
generated videos, checking what that handler receives, what the user is told on each failure, and
that nothing is left behind.

Why: "Their voice" used to take a video as if it were audio and store the whole thing. This path keeps
only the sound, like the recipe flow, and hands it to the unchanged direct-save code.
"""
import shutil
import subprocess
import tempfile
from unittest.mock import patch

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from scripts import save_video_api
from scripts.capture_video_api import Busy
from scripts.save_video_api import build_save_video_router
from tools import video

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")


def _make(path, *, sound=True):
    cmd = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=10"]
    if sound:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=440"]
    cmd += ["-t", "2", "-c:v", "mpeg4"] + (["-c:a", "aac"] if sound else [])
    subprocess.run(cmd + [str(path)], check=True)
    return path.read_bytes()


@pytest.fixture(scope="module")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("clips")
    return {"mp4": _make(d / "a.mp4"), "silent": _make(d / "s.mp4", sound=False)}


class Calls(list):
    raises: Exception | None = None


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    calls = Calls()
    disabled = set()

    async def auth(x_user: str | None = Header(default=None)):
        if not x_user:
            raise HTTPException(status_code=401, detail="Not authenticated")
        return {"sub": x_user, "email": f"{x_user}@example.com"}

    async def fake_save_audio(**kw):
        if calls.raises:
            raise calls.raises
        upload = kw["audio"]
        calls.append({**kw, "content": await upload.read(), "filename": upload.filename})
        return JSONResponse(content={"token": "tok123", "audio_url": "signed", "transcript_raw": "r", "transcript_english": "e"})

    router = build_save_video_router(
        require_auth=auth, enabled_for=lambda u: u["sub"] not in disabled,
        save_audio=fake_save_audio, describe_failure=lambda *a: None,
    )
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    client.calls, client.disabled = calls, disabled
    return client


def send(client, data, name="clip.mp4", headers=None, **form):
    return client.post(
        "/save-video",
        files={"video": (name, data, "video/mp4")},
        data={"title": "Ammamma's song", "memory_type": "song", "language": "te", "narrator": "Pav",
              "description": "Sung at bedtime", **form},
        headers={"X-User": "alice"} if headers is None else headers,
    )


class TestWhoMayUseIt:
    def test_signed_out_people_are_turned_away(self, env, clips):
        assert send(env, clips["mp4"], headers={}).status_code == 401
        assert env.calls == []

    def test_someone_without_the_video_feature_sees_a_plain_404(self, env, clips):
        env.disabled.add("alice")
        res = send(env, clips["mp4"])
        assert res.status_code == 404 and res.json() == {"detail": "Not found"}
        assert env.calls == []


class TestTheSoundGoesToTheExistingSaveCode:
    def test_the_handler_gets_a_small_mp3_never_the_video(self, env, clips):
        res = send(env, clips["mp4"])
        assert res.status_code == 200
        assert res.json() == {"token": "tok123", "audio_url": "signed", "transcript_raw": "r", "transcript_english": "e"}
        (call,) = env.calls
        assert call["filename"] == "sound.mp3"
        assert not video.looks_like_video(call["content"])
        assert 0 < len(call["content"]) < len(clips["mp4"])

    def test_every_form_field_is_passed_along_unchanged(self, env, clips):
        send(env, clips["mp4"], title="Lullaby", memory_type="poem", narrator="Atthamma", description="d", language="en")
        (call,) = env.calls
        assert (call["title"], call["memory_type"], call["narrator"], call["description"], call["language"]) == \
            ("Lullaby", "poem", "Atthamma", "d", "en")
        assert call["original_text"] == "" and call["user"]["sub"] == "alice"

    def test_a_missing_title_is_fine_the_review_screen_asks_for_it(self, env, clips):
        assert send(env, clips["mp4"], title="").status_code == 200
        assert env.calls[0]["title"] == ""

    def test_the_existing_handlers_own_refusals_come_through(self, env, clips):
        env.calls.raises = HTTPException(status_code=403, detail="memory_cap_reached")
        res = send(env, clips["mp4"])
        assert res.status_code == 403 and res.json()["detail"] == "memory_cap_reached"


class TestRefusedBeforeAnythingHappens:
    def test_a_file_type_that_is_not_a_phone_video(self, env):
        res = send(env, b"\x00" * 100, name="program.exe")
        assert res.status_code == 400
        assert res.json()["detail"] == "Unsupported file type '.exe'. Upload an MP4, MOV or M4V video."
        assert env.calls == []

    def test_a_video_extension_on_something_that_is_not_a_video(self, env):
        res = send(env, b"<html>not a video at all</html>" * 10)
        assert res.status_code == 400
        assert res.json()["detail"] == "File does not appear to be a valid video file. Please upload an actual video."
        assert env.calls == []

    def test_a_video_over_the_limit(self, env, clips, monkeypatch):
        monkeypatch.setenv("VIDEO_MAX_MB", "1")
        res = send(env, clips["mp4"] + b"\x00" * (1100 * 1024))
        assert res.status_code == 413 and res.json()["detail"] == "File too large. Maximum size is 1 MB."
        assert env.calls == []

    def test_no_video_at_all(self, env):
        res = env.post("/save-video", data={"title": "x"}, headers={"X-User": "alice"}) if hasattr(env, "post") else None
        assert res.status_code == 400 and res.json()["detail"] == "Please choose a video."


class TestFailuresAreSpecific:
    def test_a_video_with_no_sound(self, env, clips):
        res = send(env, clips["silent"])
        assert res.status_code == 400 and res.json()["detail"] == "We couldn't find any sound in this video."
        assert env.calls == []

    def test_a_video_ffmpeg_cannot_read(self, env):
        res = send(env, b"\x00\x00\x00\x14ftypmp42" + b"\x01" * 4000)
        assert res.status_code == 400
        assert res.json()["detail"] == "We couldn't read this video. Please try a different file."
        assert env.calls == []

    def test_ffmpeg_missing_is_our_problem_and_says_so_calmly(self, env, clips):
        with patch.object(save_video_api.video, "extract_audio", side_effect=video.VideoError("unavailable", video.MSG_UNAVAILABLE)):
            res = send(env, clips["mp4"])
        assert res.status_code == 503 and res.json()["detail"] == "Something went wrong on our side. Please try again."

    def test_too_many_at_once_is_a_calm_try_again(self, clips):
        class Full:
            def hold(self):
                raise Busy()

        async def auth():
            return {"sub": "alice"}

        async def never(**kw):
            raise AssertionError("must not be reached")

        app = FastAPI()
        app.include_router(build_save_video_router(
            require_auth=auth, enabled_for=lambda u: True, save_audio=never, describe_failure=lambda *a: None, slots=Full()))
        res = TestClient(app).post("/save-video", files={"video": ("c.mp4", clips["mp4"], "video/mp4")}, data={"title": "t"})
        assert res.status_code == 503
        assert res.json()["detail"] == "Our processing is busy right now. Please try again in a minute."


class TestNothingIsLeftBehind:
    @pytest.mark.parametrize("case", ["ok", "silent", "junk"])
    def test_temporary_files_are_removed(self, env, clips, tmp_path, case):
        data = {"ok": clips["mp4"], "silent": clips["silent"], "junk": b"\x00\x00\x00\x14ftypmp42" + b"\x01" * 4000}[case]
        send(env, data)
        assert list(tmp_path.iterdir()) == []
