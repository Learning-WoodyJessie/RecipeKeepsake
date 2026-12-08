"""
Purpose: Let a video be saved from "Their voice" (songs, stories, poems), keeping only its sound.

What: `build_save_video_router()` adds `POST /save-video`. It checks the video, pulls out the sound
with ffmpeg, and hands that small MP3 to the existing direct-save handler (`/save-audio`) exactly as
if the person had uploaded an audio file.

How: the existing handler is passed in and called as it is, so the direct-save code (validation, storage,
transcription, the memory row) is not changed. The video is copied to a private temporary folder,
converted, and the folder is always removed. The checks and the conversion limits are the ones the recipe
video path uses.

Why: "Their voice" used to take a video as if it were audio, storing the whole file and sending all of it
to transcription. Keeping only the sound matches the recipe flow, keeps storage small, and avoids large
uploads that could fail or time out.
"""
from __future__ import annotations

import io
import logging
import os
import shutil
import tempfile
from typing import Awaitable, Callable

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile

from scripts.capture_video_api import (
    Busy, ExtractionSlots, _FORM_OVERHEAD_BYTES, _SOUND_NAME, _extract_and_read, _save_upload, _too_large,
    default_slots,
)
from starlette.concurrency import run_in_threadpool
from tools import video
from tools.errors import _MSG_BUSY

_logger = logging.getLogger(__name__)


def build_save_video_router(
    *,
    require_auth: Callable,
    enabled_for: Callable[[dict], bool],
    save_audio: Callable[..., Awaitable],
    describe_failure: Callable,
    slots: ExtractionSlots | None = None,
) -> APIRouter:
    router = APIRouter()
    slots = slots or default_slots()

    async def gate(user: dict = Depends(require_auth)) -> dict:
        """Signed in AND switched on for this user. Everyone else sees a plain 404, as if it did not exist."""
        if not enabled_for(user):
            raise HTTPException(status_code=404, detail="Not found")
        return user

    @router.post("/save-video")
    async def save_video(request: Request, user: dict = Depends(gate)):
        limit = video.max_video_bytes()

        # Turn away an oversized body before it is read at all.
        declared = request.headers.get("content-length", "")
        if declared.isdigit() and int(declared) > limit + _FORM_OVERHEAD_BYTES:
            raise _too_large()

        form = await request.form()
        try:
            upload = form.get("video")
            if not hasattr(upload, "filename") or not hasattr(upload, "file"):
                raise HTTPException(status_code=400, detail="Please choose a video.")

            ext = os.path.splitext(upload.filename or "")[1].lower()
            if ext not in video.VIDEO_EXTS:
                raise HTTPException(status_code=400, detail=video.MSG_UNSUPPORTED_TYPE.format(ext=ext))
            if (upload.size or 0) > limit:
                raise _too_large()
            if not video.looks_like_video(await upload.read(16)):
                _logger.warning(f"event=video_magic_fail where=save-video filename={upload.filename} size={upload.size}")
                raise HTTPException(status_code=400, detail=video.MSG_NOT_VIDEO)

            workdir = tempfile.mkdtemp(prefix="echoes-video-")
            try:
                try:
                    src, dst = os.path.join(workdir, "in" + ext), os.path.join(workdir, _SOUND_NAME)
                    await run_in_threadpool(_save_upload, upload, src)
                    async with slots.hold():
                        data = await run_in_threadpool(_extract_and_read, src, dst)
                except Busy as exc:
                    raise HTTPException(status_code=503, detail=_MSG_BUSY) from exc
                except video.VideoError as exc:
                    if exc.kind == "unavailable":
                        describe_failure(exc, "save-video", str(user.get("sub", "")))
                        raise HTTPException(status_code=503, detail=exc.message) from exc
                    raise HTTPException(status_code=400, detail=exc.message) from exc

                # From here it is an ordinary audio upload: the existing handler does the rest, unchanged.
                return await save_audio(
                    audio=UploadFile(file=io.BytesIO(data), filename=_SOUND_NAME),
                    title=str(form.get("title") or ""),
                    narrator=str(form.get("narrator") or ""),
                    description=str(form.get("description") or ""),
                    original_text="",
                    memory_type=str(form.get("memory_type") or "song"),
                    language=str(form.get("language") or "auto"),
                    user=user,
                )
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
        finally:
            await form.close()

    return router
