"""
Echoes of Home API server — thin HTTP adapter.

Business logic lives in pipeline/. This file handles:
  - HTTP transport (FastAPI routes, multipart forms, JSON responses)
  # deploy trigger 2026-07-17
  - Auth (Supabase JWT validation)
  - Rate limiting (in-memory, per-user-per-day)
  - Static file serving

Local dev:
    python -m scripts.serve         → http://localhost:8080

Production (Railway):
    Reads PORT from environment. Set env vars in Railway dashboard.
"""

import base64
import json as _json
import json as _json_stdlib
import logging
import contextvars
import functools
import os
import tempfile
import time
from contextlib import asynccontextmanager, contextmanager
from typing import NoReturn
import uuid
from datetime import datetime, timezone
from pathlib import Path
from dotenv import load_dotenv

# Load .env from project root — no-op in production (Railway sets env vars directly)
load_dotenv(Path(__file__).parent.parent / ".env")

from fastapi import FastAPI, UploadFile, File, Form, HTTPException, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel
import httpx

from pipeline.transcribe import run_transcribe
from pipeline.transform import run_transform, VALID_CATEGORIES
from pipeline.persist import run_persist
from pipeline.models import RecipeData
from tools.storage import check_rate_limit_db, refund_rate_limit_db
from tools.errors import classify_failure
from tools.features import capture_jobs_configured, capture_jobs_enabled_for
from tools.jobs import CaptureJobStore
from scripts.capture_jobs_api import Availability, JobDeps, JobRunner, build_router
from scripts.capture_video_api import build_video_router
from scripts.save_video_api import build_save_video_router
from prompts.translate_audio import translate_to_english
from prompts.llm import OpenAIProvider
from tools.config import load_config

_FRONTEND_OUT = Path(__file__).parent.parent / "frontend" / "out"
_WWW = Path(__file__).parent.parent / "www"

# ── Structured logging ────────────────────────────────────────────────────────

_request_id: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")


class _JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return _json_stdlib.dumps({
            "ts":    datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "level": record.levelname,
            "req":   _request_id.get("-"),
            "event": record.getMessage(),
        }, ensure_ascii=False)


def _setup_logging() -> logging.Logger:
    handler = logging.StreamHandler()
    handler.setFormatter(_JSONFormatter())
    logger = logging.getLogger("serve")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    return logger


_logger = _setup_logging()

# CORS — allow localhost in dev, Railway URL in prod via ALLOWED_ORIGINS env var
_ALLOWED_ORIGINS = os.environ.get(
    "ALLOWED_ORIGINS",
    "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8080"
).split(",")


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """Start and stop the background capture runner with the server.

    Written as a lifespan handler because app.add_event_handler was removed in Starlette 1.x, which
    crashed the server on import in production. The runner is resolved when the server starts, so it
    can be defined further down this file. It does nothing unless background capture is configured.
    """
    await _job_runner.start()
    try:
        yield
    finally:
        await _job_runner.stop()


app = FastAPI(title="RecipeKeepsake API", lifespan=_lifespan)

_bearer = HTTPBearer(auto_error=False)

# ── Rate limiting (Postgres — accurate across instances, survives restarts) ──
_LIMITS = {
    "capture":         int(os.environ.get("MAX_CAPTURE_PER_DAY",   "9999")),
    "translate":       int(os.environ.get("MAX_TRANSLATE_PER_DAY", "9999")),
    "generate-image":  int(os.environ.get("MAX_IMAGE_PER_DAY",     "9999")),
}


def _user_id(user: dict) -> str:
    return user.get("sub") or user.get("id", "")


def _check_rate_limit_db_or_raise(user_id: str, endpoint: str, limit: int) -> None:
    """Increment Postgres counter and raise 429 if daily limit exceeded."""
    count = check_rate_limit_db(user_id, endpoint)
    if count > limit:
        raise HTTPException(
            status_code=429,
            detail=f"Daily limit of {limit} {endpoint} requests reached. Try again tomorrow.",
        )


def _check_memory_cap_or_raise(user_id: str) -> None:
    """Raise 403 if a free user has reached the FREE_MEMORY_LIMIT."""
    from tools.storage import count_memories, is_pro_user, FREE_MEMORY_LIMIT
    if not is_pro_user(user_id) and count_memories(user_id) >= FREE_MEMORY_LIMIT:
        raise HTTPException(status_code=403, detail="memory_cap_reached")


# ── Quota that is handed back when the request fails ─────────────────────────

_current_charge: contextvars.ContextVar = contextvars.ContextVar("current_charge", default=None)


class _Charge:
    """One unit of a user's daily quota, refundable exactly once."""

    def __init__(self, user_id: str, endpoint: str):
        self.user_id = user_id
        self.endpoint = endpoint
        self._refunded = False

    def refund(self) -> None:
        if self._refunded:
            return
        self._refunded = True
        try:
            refund_rate_limit_db(self.user_id, self.endpoint)
        except Exception as e:  # a missed refund must never break the response
            _logger.warning(f"event=quota_refund_failed error={type(e).__name__} msg={e}")


@contextmanager
def _quota(user_id: str, endpoint: str, limit: int):
    """Charge one unit of today's quota. Hand it back if the body raises.

    A provider outage (or a rejected upload, or the user hanging up) is not the
    user's fault, so it must not cost them one of their daily captures. The
    429 for being over the limit is raised before the charge exists, so it is
    never refunded.
    """
    _check_rate_limit_db_or_raise(user_id, endpoint, limit)
    charge = _Charge(user_id, endpoint)
    token = _current_charge.set(charge)
    try:
        yield charge
    except BaseException:
        charge.refund()
        raise
    finally:
        _current_charge.reset(token)


def _refund_quota() -> None:
    """Refund the charge of the request being served (for paths that cost us nothing)."""
    charge = _current_charge.get()
    if charge is not None:
        charge.refund()


def _with_quota(endpoint: str, limit_key: str):
    """Decorator: run the endpoint inside _quota(). Keeps the endpoint's signature for FastAPI."""
    def decorator(fn):
        @functools.wraps(fn)
        async def wrapper(*args, **kwargs):
            with _quota(_user_id(kwargs["user"]), endpoint, _LIMITS[limit_key]):
                return await fn(*args, **kwargs)
        return wrapper
    return decorator


# ── Failures: friendly to the user, loud to the operator ─────────────────────

class ServiceFailure(Exception):
    """A server-side failure with a message that is safe to show to any user."""

    def __init__(self, status_code: int, message: str, alert: tuple | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.alert = alert      # (key, subject, body) for the operator, or None


def _send_operator_alert(key: str, subject: str, body: str) -> None:
    from tools.alerts import send_alert
    send_alert(key, subject, body)


@app.exception_handler(ServiceFailure)
async def _service_failure_handler(request: Request, exc: ServiceFailure):
    # The alert rides on the response (BackgroundTask): raising an HTTPException
    # would silently drop a task added any other way.
    background = BackgroundTask(_send_operator_alert, *exc.alert) if exc.alert else None
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.message}, background=background)


def _describe_failure(exc: Exception, where: str, user_id: str = ""):
    """Classify a failure, log it, and build the operator alert if it needs a human.

    Returns (Failure, alert) where alert is (key, subject, body) or None. Shared by request
    handlers (_fail) and the background capture runner, which has no response to answer.
    """
    failure = classify_failure(exc)
    _logger.error(f"event=request_failed where={where} kind={failure.kind} error={type(exc).__name__} msg={exc}")
    alert = None
    if failure.alert:
        key = failure.kind if failure.kind.startswith("provider_") else f"{failure.kind}:{where}"
        subject = f"Echoes of Home: {failure.kind.replace('_', ' ')} ({where})"
        body = (
            f"What: {failure.kind} while handling {where}\n"
            f"User id: {user_id or 'unknown'}\n"
            f"Request id: {_request_id.get('-')}\n"
            f"Time (UTC): {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"Error: {type(exc).__name__}: {str(exc)[:800]}\n\n"
            "The user saw only a generic message. Check the Railway logs for this request id."
        )
        alert = (key, subject, body)
    return failure, alert


def _fail(exc: Exception, where: str, user_id: str = "") -> NoReturn:
    """Turn any exception into a safe response; tell the operator when it needs a human.

    Deliberate user-facing errors (HTTPException) pass through untouched.
    """
    if isinstance(exc, (HTTPException, ServiceFailure)):
        raise exc
    failure, alert = _describe_failure(exc, where, user_id)
    raise ServiceFailure(failure.status_code, failure.message, alert)


# ── Who owns what ────────────────────────────────────────────────────────────

def _owns(recipe: dict, user_id: str) -> bool:
    """True only when the memory has an owner and it is this user.

    A memory with no owner belongs to nobody. Treating "no owner" as "anyone may
    touch it" let every signed-in user edit or delete such memories.
    """
    return bool(user_id) and recipe.get("user_id") == user_id


# ── Upload safety ─────────────────────────────────────────────────────────────

# Maximum audio file size accepted (bytes). 25 MB covers ~2 h of compressed audio.
_MAX_AUDIO_BYTES = int(os.environ.get("MAX_AUDIO_BYTES", str(25 * 1024 * 1024)))

_VALID_MEMORY_TYPES = {"recipe", "song", "story", "fable", "wisdom", "poem"}

# Allowed file extensions.
_ALLOWED_AUDIO_EXTS = {
    ".mp3", ".mp4", ".m4a", ".wav", ".webm",
    ".ogg", ".oga", ".opus", ".flac", ".aac", ".aiff",
}

# Whisper doesn't recognise .opus as an extension even though it's OGG/Opus.
# Map any such extensions to the equivalent Whisper-accepted extension.
_WHISPER_EXT_MAP = {".opus": ".ogg"}


def _whisper_suffix(ext: str) -> str:
    """Return the extension Whisper will accept for this audio file."""
    return _WHISPER_EXT_MAP.get(ext, ext)

# Magic-byte signatures for the same formats.
# Each entry: (byte_offset, bytes_to_match)
_MAGIC: list[tuple[int, bytes]] = [
    (0, b"ID3"),           # MP3 with ID3 tag
    (0, b"\xff\xfb"),      # MP3 frame sync (MPEG1 Layer3 CBR)
    (0, b"\xff\xfa"),      # MP3 frame sync (MPEG1 Layer3 VBR)
    (0, b"\xff\xf3"),      # MP3 frame sync variant
    (0, b"\xff\xf2"),      # MP3 frame sync variant
    (0, b"\xff\xe3"),      # MP3 frame sync variant
    (0, b"\xff\xe2"),      # MP3 frame sync variant
    (0, b"RIFF"),          # WAV / AIFF container
    (0, b"\x1aE\xdf\xa3"), # WebM / MKV
    (0, b"OggS"),          # OGG
    (0, b"fLaC"),          # FLAC
    (4, b"ftyp"),          # MP4 / M4A (ISO base media box at offset 4)
    (0, b"\xff\xf1"),      # AAC ADTS
    (0, b"\xff\xf9"),      # AAC ADTS variant
    (0, b"FORM"),          # AIFF
]


def _is_model_overloaded(e: Exception) -> bool:
    """Return True if the exception is a transient AI-model capacity error."""
    msg = str(e).lower()
    return any(k in msg for k in ("unavailable", "high demand", "try again later", "resource_exhausted", "overloaded"))


def _validate_audio_upload(audio: UploadFile, data: bytes) -> None:
    """
    Raise HTTP 400/413 if the uploaded file looks unsafe.

    Checks (in order):
      1. Extension is in the allowlist — rejects .exe, .html, .php, etc.
      2. File size ≤ MAX_AUDIO_BYTES — rejects oversized payloads.
      3. Magic bytes match a known audio/video container — rejects renamed
         executables or HTML files that happen to have an audio extension.
    """
    ext = Path(audio.filename or "").suffix.lower()
    if ext not in _ALLOWED_AUDIO_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext}'. Upload MP3, M4A, WAV, WebM, OGG, Opus, FLAC, AAC, or MP4.",
        )

    if len(data) > _MAX_AUDIO_BYTES:
        mb = _MAX_AUDIO_BYTES // (1024 * 1024)
        raise HTTPException(status_code=413, detail=f"File too large. Maximum size is {mb} MB.")

    matched = any(data[offset: offset + len(sig)] == sig for offset, sig in _MAGIC)
    if not matched:
        _logger.warning(f"event=upload_magic_fail filename={audio.filename} size={len(data)}")
        raise HTTPException(
            status_code=400,
            detail="File does not appear to be a valid audio file. Please upload an actual audio recording.",
        )


# ── Image upload validation ───────────────────────────────────────────────────

# Maximum photo upload size (bytes). 8 MB comfortably covers a phone camera photo.
_MAX_IMAGE_BYTES = int(os.environ.get("MAX_IMAGE_UPLOAD_BYTES", str(8 * 1024 * 1024)))

# (magic bytes, extension, content-type) — checked in order; magic bytes are
# the authoritative check, the declared data-URI MIME type is not trusted.
_IMAGE_MAGIC: list[tuple[bytes, str, str]] = [
    (b"\xff\xd8\xff", ".jpg", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", ".png", "image/png"),
    (b"RIFF", ".webp", "image/webp"),
]
_IMAGE_MAGIC_OFFSET4 = (b"ftyp", ".heic", "image/heic")  # ISO base media box at offset 4


def _sniff_image(data: bytes) -> tuple[str, str]:
    """Identify (ext, content_type) from magic bytes, or raise HTTP 400."""
    for sig, ext, content_type in _IMAGE_MAGIC:
        if data[: len(sig)] == sig:
            return ext, content_type
    if data[4:4 + len(_IMAGE_MAGIC_OFFSET4[0])] == _IMAGE_MAGIC_OFFSET4[0]:
        return _IMAGE_MAGIC_OFFSET4[1], _IMAGE_MAGIC_OFFSET4[2]
    raise HTTPException(
        status_code=400,
        detail="File does not appear to be a valid image. Please upload an actual photo (JPG, PNG, HEIC, or WebP).",
    )


def _decode_photo_data(photo_data: str) -> tuple[bytes, str, str]:
    """Decode a `data:<mime>;base64,<...>` URI into (bytes, ext, content_type).

    The declared MIME in the URI is ignored for validation purposes — ext/
    content_type are derived from sniffing the decoded bytes' magic number,
    same discipline as audio uploads.
    """
    if "," not in photo_data:
        raise HTTPException(status_code=400, detail="Invalid photo data.")
    _, _, b64 = photo_data.partition(",")
    try:
        data = base64.b64decode(b64)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid photo data.")

    if len(data) > _MAX_IMAGE_BYTES:
        mb = _MAX_IMAGE_BYTES // (1024 * 1024)
        raise HTTPException(status_code=413, detail=f"Photo too large. Maximum size is {mb} MB.")

    ext, content_type = _sniff_image(data)
    return data, ext, content_type


_ALLOWED_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic"}


def _validate_image_upload(photo: UploadFile, data: bytes) -> None:
    """Raise HTTP 400/413 for multipart image uploads that look unsafe."""
    ext = Path(photo.filename or "").suffix.lower()
    if ext not in _ALLOWED_IMAGE_EXTS:
        raise HTTPException(status_code=400, detail=f"Unsupported file type '{ext}'. Upload JPEG, PNG, WebP, or HEIC.")
    if len(data) > _MAX_IMAGE_BYTES:
        mb = _MAX_IMAGE_BYTES // (1024 * 1024)
        raise HTTPException(status_code=413, detail=f"Photo too large. Maximum size is {mb} MB.")
    _sniff_image(data)  # raises HTTP 400 if not a recognised image format


# ── Content moderation ────────────────────────────────────────────────────────

def _moderate_transcript(text: str) -> None:
    """
    Run the OpenAI Moderation API on the English transcript.

    Raises HTTP 422 if the content is flagged (hate, harassment, violence,
    sexual, self-harm). Free endpoint — no token cost. Non-fatal if the API
    itself errors (transient failures should not block legitimate recordings).
    """
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key or not text.strip():
        return
    try:
        from openai import OpenAI as _OAI
        result = _OAI(api_key=api_key).moderations.create(input=text)
        flagged_cats = [
            cat for cat, flagged in result.results[0].categories.__dict__.items() if flagged
        ]
        if flagged_cats:
            _logger.warning(f"event=moderation_flagged categories={flagged_cats}")
            raise HTTPException(
                status_code=422,
                detail=(
                    "This recording contains content that can't be saved on Echoes of Home. "
                    "Please keep recordings focused on family recipes and stories."
                ),
            )
    except HTTPException:
        raise
    except Exception as exc:
        # Moderation API failure is non-fatal — log and continue rather than
        # blocking a legitimate recording due to a transient API error.
        _logger.warning(f"event=moderation_api_error error={type(exc).__name__} msg={exc}")


def _generate_image(
    title: str,
    ingredients: list | None = None,
    steps: list | None = None,
    cook_notes: str | None = None,
) -> str:
    """Generate + store a DALL-E image for the dish. Returns URL or empty string."""
    try:
        from prompts.image import generate_dish_image
        from tools.storage import store_image
        t0 = time.perf_counter()
        raw_url = generate_dish_image(
            title or "Indian dish",
            ingredients=ingredients,
            steps=steps,
            cook_notes=cook_notes,
        )
        if raw_url and os.environ.get("SUPABASE_URL"):
            result = store_image(raw_url)
        else:
            result = raw_url or ""
        _logger.info(f"event=image_done duration={time.perf_counter()-t0:.2f}s")
        return result
    except Exception as e:
        _logger.warning(f"event=image_failed error={type(e).__name__} msg={e}")
        return ""


# Serve Next.js static export — mounted last so API routes take priority
if _FRONTEND_OUT.exists():
    app.mount("/_next", StaticFiles(directory=_FRONTEND_OUT / "_next"), name="nextjs-assets")


async def decode_auth_user(creds: HTTPAuthorizationCredentials) -> dict:
    """Validate Supabase JWT from bearer credentials (non-optional)."""
    token = creds.credentials
    jwt_secret = os.environ.get("SUPABASE_JWT_SECRET", "")
    supabase_url = os.environ.get("SUPABASE_URL", "")
    anon_key = os.environ.get("SUPABASE_ANON_KEY", "")

    if jwt_secret:
        try:
            import jwt as pyjwt
            payload = pyjwt.decode(token, jwt_secret, algorithms=["HS256"])
            return payload
        except Exception:  # noqa: S110 — a JWT that fails local verification falls through to the Supabase check
            pass

    if not supabase_url:
        env = os.environ.get("ENV", "production")
        if env == "production":
            raise HTTPException(status_code=500, detail="Auth not configured")
        return {}
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                f"{supabase_url}/auth/v1/user",
                headers={"apikey": anon_key, "Authorization": f"Bearer {token}"},
                timeout=5,
            )
        if resp.status_code != 200:
            raise HTTPException(status_code=401, detail="Invalid or expired session")
        return resp.json()
    except httpx.RequestError:
        raise HTTPException(status_code=401, detail="Could not verify session")


async def require_auth(creds: HTTPAuthorizationCredentials = Depends(_bearer)) -> dict:
    """Validate Supabase JWT. Local PyJWT verification first; Supabase network call as fallback."""
    if not creds:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return await decode_auth_user(creds)


# ── Background capture (dark launch) ──────────────────────────────────────────
# Off unless CAPTURE_JOBS_ENABLED or CAPTURE_JOBS_ALLOWLIST is set. The old /capture/*
# endpoints below are untouched. See docs/plans/2026-10-26-capture-jobs-design.md.
_job_store = CaptureJobStore()
_job_deps = JobDeps(
    require_auth=require_auth,
    user_id_of=_user_id,
    enabled_for=capture_jobs_enabled_for,
    configured=capture_jobs_configured,
    validate_audio=_validate_audio_upload,
    check_memory_cap=_check_memory_cap_or_raise,
    charge_quota=lambda user_id: _check_rate_limit_db_or_raise(user_id, "capture", _LIMITS["capture"]),
    refund_quota=lambda user_id: refund_rate_limit_db(user_id, "capture"),
    moderate=_moderate_transcript,
    generate_image=_generate_image,
    describe_failure=_describe_failure,
    send_alert=_send_operator_alert,
    transcription_suffix=_whisper_suffix,
)
_job_runner = JobRunner(
    _job_store, _job_deps, max_concurrent=int(os.environ.get("CAPTURE_JOBS_MAX_CONCURRENT", "3")),
)
_job_availability = Availability(_job_store.is_available)
app.include_router(build_router(_job_deps, _job_store, _job_runner, availability=_job_availability))
app.include_router(build_video_router(_job_deps, _job_store, _job_runner))   # video in, sound out; see docs/plans/2026-10-26-capture-jobs-design.md


_BOT_UA_FRAGMENTS = ("whatsapp", "facebookexternalhit", "twitterbot", "telegrambot", "linkedinbot", "slackbot", "discordbot")


def _is_bot(request: Request) -> bool:
    ua = (request.headers.get("user-agent") or "").lower()
    return any(frag in ua for frag in _BOT_UA_FRAGMENTS)


def _static_child(folder: str, name: str) -> Path | None:
    """A real file named `name` inside out/<folder>/, or None.

    Next's client navigation fetches helper files such as /m/index.txt and
    /m/__next.*.txt. Routes shaped like /m/{shortcode} would otherwise read
    those names as a share code, find no memory, and redirect to the landing
    page — which breaks the page change and strands the user on Home.
    """
    base = (_FRONTEND_OUT / folder).resolve()
    candidate = (base / name).resolve()
    if candidate.parent == base and candidate.is_file():
        return candidate
    return None


def _og_html(title: str, description: str, image_url: str, canonical_url: str) -> str:
    """Minimal HTML page with OG meta tags for social media crawlers."""
    def esc(s: str) -> str:
        return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
    return f"""<!doctype html><html><head>
<meta charset="utf-8">
<title>{esc(title)}</title>
<meta property="og:title" content="{esc(title)}">
<meta property="og:description" content="{esc(description)}">
<meta property="og:image" content="{esc(image_url)}">
<meta property="og:url" content="{esc(canonical_url)}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Echoes of Home">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{esc(title)}">
<meta name="twitter:description" content="{esc(description)}">
<meta name="twitter:image" content="{esc(image_url)}">
<meta http-equiv="refresh" content="0;url={esc(canonical_url)}">
</head><body></body></html>"""


class _RequestIDMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        request_id = uuid.uuid4().hex[:8]
        request.state.request_id = request_id
        _request_id.set(request_id)
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        if response.status_code >= 400:
            _logger.warning(
                f"event=request_error status={response.status_code} "
                f"method={request.method} path={request.url.path}"
            )
        return response


class _SpaMiddleware(BaseHTTPMiddleware):
    """Serve Next.js static pages for browser navigations before API route matching.

    Browser navigations (Accept: text/html, no Authorization header) to paths
    that have a built static file are served directly here, before FastAPI's
    router runs. This prevents API routes like GET /recipes from shadowing the
    frontend /recipes/ page when a user navigates there in a browser.

    API calls from the frontend always carry an Authorization header, so they
    pass straight through to the API routes.
    """
    _PASSTHROUGH_PREFIXES = ("/_next/", "/api/", "/auth/", "/static/")

    async def dispatch(self, request, call_next):
        accept = request.headers.get("accept", "")
        has_auth = bool(request.headers.get("authorization"))

        if "text/html" in accept and not has_auth:
            url_path = request.url.path
            path = url_path.lstrip("/")

            # Social bots visiting /join?invite=... get OG-tag HTML so the
            # WhatsApp/Telegram/etc. preview shows the family group name and
            # the full invite URL rather than the generic Echoes of Home card.
            if (url_path == "/join" or url_path == "/join/") and _is_bot(request):
                invite_token = request.query_params.get("invite")
                base = os.environ.get("NEXT_PUBLIC_APP_URL", "https://www.theechoesofhome.com")
                og_title = "You've been invited to a family memory group | Echoes of Home"
                og_desc = "Join your family's private archive of voices, recipes, and memories. Accept the invite to listen and share together."
                og_image = f"{base}/og-image.png"
                canonical = f"{base}/join{f'?invite={invite_token}' if invite_token else ''}"
                if invite_token:
                    try:
                        from tools.groups import get_group_by_invite
                        group = get_group_by_invite(invite_token)
                        if group:
                            name = group.get("name", "")
                            og_title = f"Join {name} on Echoes of Home"
                            og_desc = f"You've been invited to the {name} family memory group. Tap to listen to voices, recipes, and stories shared by your family."
                    except Exception:  # noqa: S110 — an unresolvable invite still gets the generic preview card
                        pass
                return HTMLResponse(content=_og_html(og_title, og_desc, og_image, canonical))

            # Skip paths that should never be served as static pages
            if not any(url_path.startswith(p) for p in self._PASSTHROUGH_PREFIXES):
                # Rewrite /memory/<slug> → serve the /memory page (client resolves slug)
                # This is the Railway equivalent of the Vercel rewrite in vercel.json
                parts = path.split("/")
                if len(parts) == 2 and parts[0] == "memory":
                    path = "memory"

                # /m/<shortcode> is a real backend route (link preview for
                # bots, redirect to /m?code= for people). There is no static
                # file per shortcode, so without this the SPA fallback below
                # would answer with the landing page and the route would
                # never run.
                m_parts = path.rstrip("/").split("/")
                if len(m_parts) == 2 and m_parts[0] == "m":
                    if path.endswith("/"):
                        # The route only matches the slash-less form, and the
                        # catch-all would otherwise take /m/x/ — canonicalise.
                        from urllib.parse import quote
                        return RedirectResponse(url=f"/m/{quote(m_parts[1])}", status_code=307)
                    return await call_next(request)

                candidate = _FRONTEND_OUT / path / "index.html"
                if candidate.exists():
                    return FileResponse(str(candidate), headers=_NO_CACHE_HEADERS)
                # SPA fallback — let the React app handle routing client-side
                root = _FRONTEND_OUT / "index.html"
                if root.exists():
                    return FileResponse(str(root), headers=_NO_CACHE_HEADERS)

        return await call_next(request)


class _ApexRedirectMiddleware(BaseHTTPMiddleware):
    """301-redirect the bare apex domain to www, preserving path and query.

    GoDaddy's domain forwarding only redirects the root path ("/"), not
    subpaths like "/capture/" - those 404 directly against GoDaddy's
    forwarding servers without ever reaching this app. This middleware only
    takes effect once the apex domain's DNS A records point here (Railway)
    instead of GoDaddy's forwarding IPs - it guarantees every route redirects
    correctly, since path-preserving redirect logic lives in code we control
    rather than a third-party forwarding product's UI.
    """
    async def dispatch(self, request, call_next):
        host = request.url.hostname or ""
        if host == "theechoesofhome.com":
            target = f"https://www.theechoesofhome.com{request.url.path}"
            if request.url.query:
                target += f"?{request.url.query}"
            return RedirectResponse(target, status_code=301)
        return await call_next(request)


app.add_middleware(_RequestIDMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_methods=["GET", "HEAD", "POST", "PATCH", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "apikey", "X-Client-Info", "X-Request-ID"],
)
app.add_middleware(_ApexRedirectMiddleware)
app.add_middleware(_SpaMiddleware)


_NO_CACHE_HEADERS = {
    "Cache-Control": "no-cache, no-store, must-revalidate",
    "Pragma": "no-cache",
    "Expires": "0",
}


@app.get("/health")
async def health():
    """Public, no sign-in. On a database failure the caller sees only "unavailable"; the
    exception (which can name hosts, tables and columns) goes to the server log (EOH-9)."""
    from tools.storage import _client
    try:
        _client().table("memories").select("id").limit(1).execute()
        return {"status": "ok", "db": "ok", "version": "1"}
    except Exception as e:
        _logger.error(f"event=health_db_failed error={type(e).__name__} msg={e}")
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "db": "unavailable"},
        )


@app.post("/admin/clear-translation-cache")
async def admin_clear_translation_cache(lang: str, secret: str):
    """Clear cached translations for one language across all recipes.

    Protected by ADMIN_SECRET env var (operator action, not user JWT).
    Usage: POST /admin/clear-translation-cache?lang=te&secret=xxx
    """
    admin_secret = os.environ.get("ADMIN_SECRET")
    if not admin_secret:
        raise HTTPException(status_code=503, detail="ADMIN_SECRET not configured")
    if secret != admin_secret:
        raise HTTPException(status_code=403, detail="Forbidden")
    from tools.storage import clear_translation_cache
    cleared = clear_translation_cache(lang)
    _logger.info(f"event=cache_cleared lang={lang} rows={cleared}")
    return {"cleared": cleared, "lang": lang}


class ClientErrorRequest(BaseModel):
    error: str
    component_stack: str = ""
    url: str = ""


_client_error_ip_hits: dict[str, tuple[int, str]] = {}


@app.post("/client-error")
async def client_error_endpoint(body: ClientErrorRequest, request: Request):
    """Receive frontend error reports and log them to Railway stdout.

    Called by ErrorBoundary.componentDidCatch — no auth required,
    fire-and-forget from the browser.
    """
    # IP-keyed rate limit: max 20 reports per IP per day
    ip = request.headers.get("X-Forwarded-For", "unknown").split(",")[0].strip()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    count, day = _client_error_ip_hits.get(ip, (0, today))
    if day != today:
        count = 0
    count += 1
    _client_error_ip_hits[ip] = (count, today)
    if count > 20:
        raise HTTPException(status_code=429, detail="Too many error reports")

    # Truncate fields to prevent log flooding / injection
    _logger.error(
        f"event=client_error error={body.error[:2000]!r} "
        f"url={body.url[:500]!r} component_stack={body.component_stack[:2000]!r}"
    )
    return {"ok": True}


@app.api_route("/", methods=["GET", "HEAD"])
async def index():
    root = _FRONTEND_OUT / "index.html"
    if root.exists():
        return FileResponse(root, headers=_NO_CACHE_HEADERS)
    return JSONResponse(content={"status": "Echoes of Home API"})


@app.get("/memory/short/{prefix}")
async def get_memory_by_short_token(prefix: str, user: dict = Depends(require_auth)):
    """Resolve a short 8-char token prefix to a full memory. Used by /memory/{narrator}-{type}-{prefix} share URLs."""
    if not (os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY")):
        raise HTTPException(status_code=503, detail="Storage not configured")
    from tools.storage import get_recipe_by_token_prefix
    try:
        recipe = get_recipe_by_token_prefix(prefix)
        return JSONResponse(content=recipe)
    except Exception:
        raise HTTPException(status_code=404, detail="Memory not found")


@app.get("/memory/{shortcode}")
async def memory_shortcode_redirect(shortcode: str, request: Request):
    """Resolve share URLs like /memory/dads-song-3da38e4f.

    - Social bots (WhatsApp etc.): return OG-tag HTML so the link preview
      shows the memory title and image instead of the generic site card.
    - Real users: redirect to /memory?token=<full-token>.
    - Falls back to /recipes if the slug/token can't be resolved.

    No auth required — the memory page itself enforces auth after redirect.
    """
    # Next.js 16 prefetches /memory/__next._tree.txt during client-side navigation.
    static_file = _static_child("memory", shortcode)
    if static_file:
        return FileResponse(static_file)
    if shortcode.startswith("__next"):
        raise HTTPException(status_code=404, detail="not found")

    from tools.storage import get_recipe_by_slug, get_recipe_by_token_prefix

    # Try exact slug lookup first (handles all slug formats stored in DB),
    # then fall back to 8-char token prefix from the last hyphen segment.
    recipe = None
    try:
        recipe = get_recipe_by_slug(shortcode)
    except Exception:  # noqa: S110 — a failed slug lookup falls through to the token-prefix lookup
        pass
    if not recipe:
        prefix = shortcode.split("-")[-1]
        if len(prefix) == 8:
            try:
                recipe = get_recipe_by_token_prefix(prefix)
            except Exception:  # noqa: S110 — an unresolvable shortcode just redirects to /recipes below
                pass

    if not recipe:
        return RedirectResponse(url="/recipes", status_code=302)

    base = os.environ.get("NEXT_PUBLIC_APP_URL", "https://www.theechoesofhome.com")
    slug = recipe.get("slug") or shortcode
    canonical = f"{base}/memory/{slug}"
    share_url = f"{base}/memory/{slug}"

    if _is_bot(request):
        title_val = recipe.get("title") or "A family memory"
        narrator = recipe.get("narrator")
        mem_type = recipe.get("type") or "memory"
        type_labels = {"song": "song", "recipe": "recipe", "story": "story", "fable": "fable", "wisdom": "wisdom", "poem": "poem"}
        kind = type_labels.get(mem_type, "memory")
        og_title = f"{title_val}{f' · {narrator}' if narrator else ''} | Echoes of Home"
        og_desc = f"A family {kind} preserved forever. Listen and share with your family."
        og_image = recipe.get("image_url") or f"{base}/og-image.png"
        return HTMLResponse(content=_og_html(og_title, og_desc, og_image, share_url))

    return RedirectResponse(url=canonical, status_code=302)


@app.get("/m/{shortcode}")
async def public_memory_pretty_link(shortcode: str, request: Request):
    """Pretty, no-auth share link for a single memory: /m/dads-song-3da38e4f.

    Mirrors /memory/{shortcode} exactly, one rung down in privilege: that one
    resolves to the sign-in-gated app, this one resolves to the public,
    read-only /m?code= page. Social bots get an OG-tag preview; real visitors
    get redirected to the static page (this app ships as a Next static
    export, which can't serve /m/{shortcode} as a real per-value route).
    """
    static_file = _static_child("m", shortcode)
    if static_file:
        return FileResponse(static_file)
    if shortcode.startswith("__next"):
        raise HTTPException(status_code=404, detail="not found")

    ip = request.headers.get("X-Forwarded-For", "unknown").split(",")[0].strip()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    count, day = _public_memory_ip_hits.get(ip, (0, today))
    if day != today:
        count = 0
    count += 1
    _public_memory_ip_hits[ip] = (count, today)
    if count > 60:
        raise HTTPException(status_code=429, detail="Too many requests")

    from tools.storage import get_public_memory_view
    memory = get_public_memory_view(shortcode)
    if not memory:
        return RedirectResponse(url="/", status_code=302)

    base = os.environ.get("NEXT_PUBLIC_APP_URL", "https://www.theechoesofhome.com")
    code = memory.get("slug") or shortcode
    destination = f"{base}/m?code={code}"

    if _is_bot(request):
        title_val = memory.get("title") or "A family memory"
        narrator = memory.get("narrator")
        mem_type = memory.get("type") or "memory"
        type_labels = {"song": "song", "recipe": "recipe", "story": "story", "fable": "fable", "wisdom": "wisdom", "poem": "poem"}
        kind = type_labels.get(mem_type, "memory")
        og_title = f"{title_val}{f' · {narrator}' if narrator else ''} | Echoes of Home"
        og_desc = f"A family {kind} preserved forever. Listen and share with your family."
        og_image = memory.get("image_url") or f"{base}/og-image.png"
        return HTMLResponse(content=_og_html(og_title, og_desc, og_image, destination))

    return RedirectResponse(url=destination, status_code=302)


_public_memory_ip_hits: dict[str, tuple[int, str]] = {}


@app.get("/public/memory/{shortcode}")
async def get_public_memory_endpoint(shortcode: str, request: Request):
    """Public — returns a safelisted view of one memory, no auth. Backs the
    read-only /m/{shortcode} page. Sharing is opt-in and per-memory: the
    collection/portal stays behind sign-in (decisions.log 2026-09-22).
    """
    # IP-keyed rate limit: max 60 lookups per IP per day, same pattern as the
    # invite-preview endpoint — this is a lookup-by-guessable-8-char-token
    # surface, unlike the UUID portal/invite tokens.
    ip = request.headers.get("X-Forwarded-For", "unknown").split(",")[0].strip()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    count, day = _public_memory_ip_hits.get(ip, (0, today))
    if day != today:
        count = 0
    count += 1
    _public_memory_ip_hits[ip] = (count, today)
    if count > 60:
        raise HTTPException(status_code=429, detail="Too many requests")

    from tools.storage import get_public_memory_view
    memory = get_public_memory_view(shortcode)
    if not memory:
        raise HTTPException(status_code=404, detail="Memory not found")
    return JSONResponse(content=memory)


def _can_read_recipe(recipe: dict, user: dict, user_id: str) -> bool:
    """
    True when the caller is allowed to open this memory.

    Mirrors the predicates the listing endpoints already use, so anything the
    app shows in a list can also be opened. Without this the two disagree:
    /family/recipes lists every group member's memories while the detail
    routes accepted only the owner, so shared memories rendered in the list
    and then 404'd on tap.

    Three ways in: you own it, you share a family group with the owner, or
    the owner approved you as a viewer.
    """
    owner_id = recipe.get("user_id")
    if not owner_id:
        return False        # no owner means nobody may open it
    if owner_id == user_id:
        return True

    try:
        from tools.groups import get_group_for_user
        mine = get_group_for_user(user_id)
        theirs = get_group_for_user(owner_id)
        if mine and theirs and mine.get("id") and mine["id"] == theirs.get("id"):
            return True
    except Exception as e:
        _logger.warning(f"event=can_read_group_check_failed error={e}")

    try:
        from tools.storage import get_owners_for_viewer
        if owner_id in (get_owners_for_viewer(user.get("email"), user.get("phone")) or []):
            return True
    except Exception as e:
        _logger.warning(f"event=can_read_viewer_check_failed error={e}")

    return False


@app.get("/recipe/by-slug/{slug}")
async def get_recipe_by_slug_endpoint(slug: str, user: dict = Depends(require_auth)):
    """Fetch a single recipe by its human-readable slug. Caller must own the recipe."""
    if not (os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY")):
        raise HTTPException(status_code=503, detail="Storage not configured")
    user_id = _user_id(user)
    if not user_id:
        raise HTTPException(status_code=403, detail="Cannot identify user")
    from tools.storage import get_recipe_by_slug
    try:
        recipe = get_recipe_by_slug(slug)
    except Exception:
        raise HTTPException(status_code=404, detail="Memory not found")
    if not _can_read_recipe(recipe, user, user_id):
        # 404 not 403: never reveal which slugs exist to non-members.
        raise HTTPException(status_code=404, detail="Memory not found")
    return JSONResponse(content=recipe)


@app.get("/recipe/{token}")
async def get_recipe_endpoint(token: str, user: dict = Depends(require_auth)):
    """Fetch a single recipe by share token. Caller must own the recipe."""
    if not (os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY")):
        raise HTTPException(status_code=503, detail="Storage not configured")
    user_id = _user_id(user)
    if not user_id:
        raise HTTPException(status_code=403, detail="Cannot identify user")
    from tools.storage import get_recipe_by_token
    try:
        recipe = get_recipe_by_token(token)
    except Exception:
        raise HTTPException(status_code=404, detail="Recipe not found")
    if not _can_read_recipe(recipe, user, user_id):
        # 404 not 403: never reveal which tokens exist to non-members.
        raise HTTPException(status_code=404, detail="Recipe not found")
    return JSONResponse(content=recipe)


@app.get("/recipes")
async def list_recipes_endpoint(user: dict = Depends(require_auth)):
    """Return recipes belonging to the authenticated user."""
    if not (os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY")):
        return JSONResponse(content={"recipes": []})
    from tools.storage import list_recipes
    user_id = _user_id(user)
    return JSONResponse(content={"recipes": list_recipes(user_id)})


@app.post("/capture")
@_with_quota("capture", "capture")
async def capture_endpoint(audio: UploadFile = File(...), language: str = Form("auto"), user: dict = Depends(require_auth)):
    """
    Full pipeline: transcribe → translate → structure → image → save.
    Returns saved recipe JSON. Use /capture/process for review-before-save flow.
    """
    _check_memory_cap_or_raise(_user_id(user))
    if not os.environ.get("OPENAI_API_KEY"):
        raise HTTPException(status_code=500, detail="OPENAI_API_KEY not set")

    data = await audio.read()
    _validate_audio_upload(audio, data)

    suffix = Path(audio.filename or "").suffix.lower() or ".webm"
    with tempfile.NamedTemporaryFile(suffix=_whisper_suffix(suffix), delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    def _work():
        _logger.info(f"event=capture_start file={audio.filename}")

        transcript = run_transcribe(tmp_path, language=language)
        _moderate_transcript(transcript.english)
        recipe_data = run_transform(transcript)
        recipe_data.image_url = _generate_image(
            recipe_data.title,
            ingredients=recipe_data.ingredients,
            steps=recipe_data.steps,
            cook_notes=recipe_data.cook_notes,
        )

        recipe = {
            "transcript_raw": recipe_data.transcript_raw,
            "transcript_english": recipe_data.transcript_english,
            "title": recipe_data.title,
            "ingredients": recipe_data.ingredients,
            "steps": recipe_data.steps,
            "cook_notes": recipe_data.cook_notes,
            "review_flags": recipe_data.review_flags,
            "image_url": recipe_data.image_url,
        }

        if os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY"):
            audio_filename = f"{uuid.uuid4()}{suffix}"
            saved = run_persist(
                recipe_data,
                audio_path=tmp_path,
                audio_filename=audio_filename,
                user_id=_user_id(user),
                recorded_by_email=user.get("email", ""),
                recorded_by_name=(user.get("user_metadata") or {}).get("full_name", ""),
            )
            recipe["id"] = saved.id
            recipe["token"] = saved.token
            # Return signed URL so browser can play immediately
            if saved.audio_url:
                from tools.storage import _sign_audio, _client as _sb
                recipe["audio_url"] = _sign_audio(saved.audio_url, _sb())
            _logger.info(f"event=capture_saved id={saved.id} dish={recipe_data.title} user_id={_user_id(user)}")
        else:
            _logger.warning("event=capture_no_db")

        return JSONResponse(content=recipe)

    try:
        return await run_in_threadpool(_work)
    except Exception as e:
        _logger.error(f"event=capture_failed stage=persist error={type(e).__name__} msg={e}")
        _fail(e, "capture", _user_id(user))
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:  # noqa: S110 — temp-file cleanup must not mask the response
            pass


@app.post("/capture/process")
@_with_quota("capture", "capture")
async def capture_process_endpoint(
    audio: UploadFile = File(...),
    language: str = Form("auto"),
    user: dict = Depends(require_auth),
):
    """
    Stage 1 + 2 only: transcribe → translate → structure → image.
    Does NOT save to Supabase. Returns structured JSON for client review.
    Client calls /capture/save after user edits.
    """
    if not os.environ.get("OPENAI_API_KEY"):
        raise HTTPException(status_code=500, detail="OPENAI_API_KEY not set")

    data = await audio.read()
    _validate_audio_upload(audio, data)

    suffix = Path(audio.filename or "").suffix.lower() or ".webm"
    with tempfile.NamedTemporaryFile(suffix=_whisper_suffix(suffix), delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    def _work():
        _logger.info(f"event=process_start file={audio.filename}")

        transcript = run_transcribe(tmp_path, language=language)
        _moderate_transcript(transcript.english)
        recipe_data = run_transform(transcript)
        recipe_data.image_url = _generate_image(
            recipe_data.title,
            ingredients=recipe_data.ingredients,
            steps=recipe_data.steps,
            cook_notes=recipe_data.cook_notes,
        )

        result = {
            "transcript_raw": recipe_data.transcript_raw,
            "transcript_english": recipe_data.transcript_english,
            "title": recipe_data.title,
            "ingredients": recipe_data.ingredients,
            "steps": recipe_data.steps,
            "cook_notes": recipe_data.cook_notes,
            "review_flags": recipe_data.review_flags,
            "image_url": recipe_data.image_url,
            "category": recipe_data.category,
        }
        _logger.info(f"event=process_done dish={recipe_data.title}")
        return JSONResponse(content=result)

    try:
        return await run_in_threadpool(_work)
    except Exception as e:
        _logger.error(f"event=process_failed error={type(e).__name__} msg={e}")
        _fail(e, "capture/process", _user_id(user))
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:  # noqa: S110 — temp-file cleanup must not mask the response
            pass


@app.post("/capture/save")
async def capture_save_endpoint(
    audio: UploadFile = File(...),
    recipe: str = File(...),
    narrator: str = File(default="Grandma"),
    user: dict = Depends(require_auth),
):
    """
    Stage 3 only: save a reviewed + edited recipe to Supabase.
    Receives: audio file + recipe JSON string (edited by user) + narrator name.
    """
    _check_memory_cap_or_raise(_user_id(user))
    try:
        recipe_dict = _json.loads(recipe)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid recipe JSON")

    if not os.environ.get("SUPABASE_URL") or not os.environ.get("SUPABASE_SERVICE_KEY"):
        raise HTTPException(status_code=500, detail="Supabase not configured")

    data = await audio.read()
    _validate_audio_upload(audio, data)

    suffix = Path(audio.filename or "").suffix.lower() or ".webm"
    with tempfile.NamedTemporaryFile(suffix=_whisper_suffix(suffix), delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name

    def _work():
        # Rebuild a RecipeData from the client-edited dict
        raw_category = recipe_dict.get("category", "Other")
        recipe_data = RecipeData(
            title=recipe_dict.get("title", ""),
            ingredients=recipe_dict.get("ingredients", []),
            steps=recipe_dict.get("steps", []),
            cook_notes=recipe_dict.get("cook_notes", ""),
            review_flags=recipe_dict.get("review_flags", []),
            transcript_raw=recipe_dict.get("transcript_raw", ""),
            transcript_english=recipe_dict.get("transcript_english", ""),
            image_url=recipe_dict.get("image_url", ""),
            category=raw_category if raw_category in VALID_CATEGORIES else "Other",
        )

        audio_filename = f"{uuid.uuid4()}{suffix}"
        saved = run_persist(
            recipe_data,
            audio_path=tmp_path,
            audio_filename=audio_filename,
            narrator=narrator,
            user_id=_user_id(user),
            recorded_by_email=user.get("email", ""),
            recorded_by_name=(user.get("user_metadata") or {}).get("full_name", ""),
        )

        result = {**recipe_dict, "id": saved.id, "token": saved.token}
        if saved.audio_url:
            from tools.storage import _sign_audio, _client as _sb
            result["audio_url"] = _sign_audio(saved.audio_url, _sb())

        from tools.storage import ensure_person_exists
        ensure_person_exists(_user_id(user), narrator)

        _logger.info(f"event=save_done id={saved.id} user_id={_user_id(user)}")
        return JSONResponse(content=result)

    try:
        return await run_in_threadpool(_work)
    except Exception as e:
        _logger.error(f"event=save_failed error={type(e).__name__} msg={e}")
        _fail(e, "capture/save", _user_id(user))
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:  # noqa: S110 — temp-file cleanup must not mask the response
            pass


# ── Direct tale/song save (no pipeline) ──────────────────────────────────────

@app.post("/save-audio")
async def save_audio_endpoint(
    audio: UploadFile | None = File(default=None),
    title: str = File(default=""),
    narrator: str = File(default=""),
    description: str = File(default=""),
    original_text: str = File(default=""),
    memory_type: str = File(default="song"),
    language: str = Form("auto"),
    user: dict = Depends(require_auth),
):
    """
    Save a tale/song/poem directly — no transcription or LLM pipeline.
    Use for AI-generated audio (e.g. Suno), any recording the user wants to
    store and share without processing, or a piece of writing with no audio
    at all (e.g. a poem typed out, with or without an English translation).

    At least one of `audio` or `original_text`/`description` must be given —
    an entry with no audio and no text would have nothing to preserve.
    """
    _check_memory_cap_or_raise(_user_id(user))
    if not os.environ.get("SUPABASE_URL") or not os.environ.get("SUPABASE_SERVICE_KEY"):
        raise HTTPException(status_code=500, detail="Supabase not configured")

    if audio is None and not original_text.strip() and not description.strip():
        raise HTTPException(status_code=400, detail="Provide audio, original_text, or description.")

    tmp_path = None
    audio_filename = None
    if audio is not None:
        data = await audio.read()
        _validate_audio_upload(audio, data)
        suffix = Path(audio.filename or "").suffix.lower() or ".mp3"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        audio_filename = f"{uuid.uuid4()}{suffix}"

    def _work():
        nonlocal audio_filename
        from tools.storage import upload_audio, insert_recipe, _sign_audio, _client as _sb

        tags = ["tale"]
        if audio_filename:
            audio_filename = upload_audio(tmp_path, audio_filename, user_id=_user_id(user))
            tags.append("audio")

        # Auto-transcribe when audio is present, no user-supplied text, and not a recipe
        # (recipes use /capture/process which runs the full 3-step pipeline)
        transcript_raw = original_text.strip()
        transcript_english = description.strip()
        if tmp_path and not transcript_raw and memory_type != "recipe":
            try:
                result = run_transcribe(tmp_path, language=language)
                transcript_raw = result.raw
                transcript_english = result.english
            except Exception as _te:
                _logger.warning(f"event=save_audio_transcribe_failed error={type(_te).__name__} msg={_te}")
                # Non-fatal — audio is saved regardless; user can see it on the memory page

        row = insert_recipe({
            "type": memory_type if memory_type in _VALID_MEMORY_TYPES else "song",
            "title": title.strip() or "Untitled",
            "narrator": narrator.strip() or None,
            "user_id": _user_id(user),
            "recorded_by_email": user.get("email", ""),
            "recorded_by_name": (user.get("user_metadata") or {}).get("full_name", ""),
            "audio_url": audio_filename,
            "tags": tags,
            "ingredients": [],
            "steps": [],
            "cook_notes": "",
            "transcript_raw": transcript_raw,
            "transcript_english": transcript_english,
        })

        audio_url = _sign_audio(row.get("audio_url", ""), _sb()) if audio_filename else None

        from tools.storage import ensure_person_exists
        ensure_person_exists(_user_id(user), narrator)

        _logger.info(f"event=save_audio_done id={row.get('id')} has_audio={bool(audio_filename)} user_id={_user_id(user)}")
        return JSONResponse(content={
            "token": row["token"],
            "audio_url": audio_url,
            "transcript_raw": transcript_raw,
            "transcript_english": transcript_english,
        })

    try:
        return await run_in_threadpool(_work)
    except Exception as e:
        _logger.error(f"event=save_audio_failed error={type(e).__name__} msg={e}")
        _fail(e, "save-audio", _user_id(user))
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except Exception:  # noqa: S110 — temp-file cleanup must not mask the response
                pass


# Video for "Their voice": keeps only the sound and hands it to save_audio_endpoint above, unchanged.
app.include_router(build_save_video_router(
    require_auth=require_auth, enabled_for=_job_deps.enabled_for,
    save_audio=save_audio_endpoint, describe_failure=_job_deps.describe_failure,
))


# ── Text-only memory endpoint ─────────────────────────────────────────────────

class SaveTextRequest(BaseModel):
    title: str
    text: str
    memory_type: str = "poem"
    narrator: str = ""


@app.post("/save-text")
async def save_text_endpoint(body: SaveTextRequest, user: dict = Depends(require_auth)):
    user_id = _user_id(user)
    _check_memory_cap_or_raise(user_id)
    if not body.title.strip():
        raise HTTPException(status_code=400, detail="title is required")
    if not body.text.strip():
        raise HTTPException(status_code=400, detail="text is required")
    if body.memory_type not in _VALID_MEMORY_TYPES:
        raise HTTPException(status_code=400, detail=f"invalid memory_type: {body.memory_type}")

    # Charged only once the input is known to be valid; handed back if saving fails.
    with _quota(user_id, "capture", _LIMITS["capture"]):
        return await _save_text(body, user_id)


async def _save_text(body: SaveTextRequest, user_id: str):
    from tools.storage import insert_recipe, ensure_person_exists

    def _translate() -> str:
        config = load_config()
        model = config["llm"].get("translate_model", config["llm"]["model"])
        provider = OpenAIProvider(model=model)
        return translate_to_english(body.text.strip(), provider)

    english = ""
    try:
        english = await run_in_threadpool(_translate)
    except Exception:  # noqa: S110 — the English translation is optional; the memory is still saved
        pass

    try:
        row = await run_in_threadpool(insert_recipe, {
            "title": body.title.strip(),
            "narrator": body.narrator.strip() or None,
            "transcript_raw": body.text.strip(),
            "transcript_english": english,
            "type": body.memory_type,
            "user_id": user_id,
        })
        await run_in_threadpool(ensure_person_exists, user_id, body.narrator)
    except Exception as e:
        _fail(e, "save-text", user_id)

    return JSONResponse(content={
        "token": row["token"],
        "transcript_raw": body.text.strip(),
        "transcript_english": english,
    })


# ── People endpoints ─────────────────────────────────────────────────────────

class PersonRequest(BaseModel):
    name: str
    relationship: str | None = None
    emoji: str | None = None
    photo_data: str | None = None   # base64-encoded photo
    bio: str | None = None
    notes: str | None = None


def _people_spa_path() -> Path:
    """Static Next export for the People UI (same path as JSON list — see handler)."""
    return _FRONTEND_OUT / "people" / "index.html"


@app.api_route("/people", methods=["GET", "HEAD"])
async def list_people_endpoint(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
):
    """JSON list when Bearer auth is present; static People page for typical browser requests.

    Next uses ``trailingSlash: true`` (``/people/``) for the UI, but users often open ``/people``.
    Without this split, ``GET /people`` hit the API and showed raw ``Not authenticated`` JSON.
    """
    from tools.storage import list_people

    if creds is not None:
        user = await decode_auth_user(creds)
        return JSONResponse(content={"people": list_people(_user_id(user))})

    accept = request.headers.get("accept", "")
    if request.method == "HEAD" or request.headers.get("sec-fetch-dest") == "document" or "text/html" in accept:
        spa = _people_spa_path()
        if spa.exists():
            return FileResponse(spa, headers=_NO_CACHE_HEADERS)
        raise HTTPException(status_code=404, detail="Not found")

    raise HTTPException(status_code=401, detail="Not authenticated")


def _person_payload(body: "PersonRequest") -> dict:
    """Build the dict to persist, uploading photo_data (base64) to storage and
    swapping it for a real photo_url - the people table has no photo_data
    column, so this must never be passed through as-is.
    """
    from tools.storage import upload_user_photo
    payload = body.model_dump(exclude_none=True, exclude={"photo_data"})
    if body.photo_data:
        data, ext, content_type = _decode_photo_data(body.photo_data)
        payload["photo_url"] = upload_user_photo(data, ext, content_type)
    return payload


@app.post("/people")
async def create_person_endpoint(body: PersonRequest, user: dict = Depends(require_auth)):
    """Create a narrator profile."""
    from tools.storage import create_person
    user_id = _user_id(user)
    person = create_person(user_id, _person_payload(body))
    return JSONResponse(content={"person": person})


@app.put("/people/{person_id}")
async def update_person_endpoint(person_id: str, body: PersonRequest, user: dict = Depends(require_auth)):
    """Update a narrator profile (ownership enforced)."""
    from tools.storage import update_person, list_people
    user_id = _user_id(user)
    people = list_people(user_id)
    if not any(p["id"] == person_id for p in people):
        raise HTTPException(status_code=403, detail="Not your record")
    person = update_person(person_id, _person_payload(body))
    return JSONResponse(content={"person": person})


@app.delete("/people/{person_id}")
async def delete_person_endpoint(person_id: str, user: dict = Depends(require_auth)):
    """Delete a narrator profile (ownership enforced)."""
    from tools.storage import delete_person, list_people
    user_id = _user_id(user)
    people = list_people(user_id)
    if not any(p["id"] == person_id for p in people):
        raise HTTPException(status_code=403, detail="Not your record")
    delete_person(person_id)
    return JSONResponse(content={"deleted": person_id})


# ── Account deletion ──────────────────────────────────────────────────────────

@app.delete("/account")
async def delete_account_endpoint(user: dict = Depends(require_auth)):
    """Permanently delete all data for the authenticated user.

    Only answers {"deleted": true} when everything — including the login — is
    gone. If anything failed the login is kept so the user can retry; the user
    sees a deliberately generic message, and the operator is emailed the
    details (user id and which steps failed) after the response is sent.
    """
    from starlette.background import BackgroundTask
    from tools.alerts import send_alert
    from tools.storage import delete_account, AccountDeletionIncomplete
    user_id = _user_id(user)
    if not user_id:
        raise HTTPException(status_code=400, detail="Cannot identify user")
    try:
        delete_account(user_id, email=user.get("email"), phone=user.get("phone"))
    except Exception as e:
        failures = e.failures if isinstance(e, AccountDeletionIncomplete) else [f"unexpected {type(e).__name__}"]
        request_id = _request_id.get("-")
        _logger.error(f"event=delete_account_incomplete user_id={user_id} failures={failures}")
        alert = BackgroundTask(
            send_alert,
            f"delete-account:{user_id}",
            "Account deletion failed",
            (
                f"An account deletion did not finish.\n\n"
                f"user id: {user_id}\n"
                f"failed steps: {', '.join(failures)}\n"
                f"request id: {request_id}\n"
                f"time (UTC): {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                f"The user's login was kept, so they can retry. Look this id up in Supabase "
                f"(Authentication > Users) to see what remains, and search the Railway logs "
                f"for event=delete_account_step_failed or the request id."
            ),
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "Something went wrong while deleting your account. Please try again, or contact support if it keeps happening."},
            background=alert,
        )
    return JSONResponse(content={"deleted": True})


# ── Viewer role (Phase 5, Epic 16) ───────────────────────────────────────────
# Read-only access to an owner's whole archive for a pre-approved email or
# phone, no full account needed — but still a real, revocable, authenticated
# identity (via Supabase OTP), not a public link.

class ViewerRequest(BaseModel):
    email: str | None = None
    phone: str | None = None


@app.post("/viewers")
async def add_viewer_endpoint(body: ViewerRequest, user: dict = Depends(require_auth)):
    """Owner approves an email or phone for read-only access to their archive."""
    if not body.email and not body.phone:
        raise HTTPException(status_code=400, detail="Provide an email or phone.")
    from tools.storage import add_viewer
    viewer = add_viewer(_user_id(user), body.email, body.phone)
    return JSONResponse(content={"viewer": viewer})


@app.get("/viewers")
async def list_viewers_endpoint(user: dict = Depends(require_auth)):
    """Owner lists everyone they've approved to view their archive."""
    from tools.storage import list_viewers
    return JSONResponse(content={"viewers": list_viewers(_user_id(user))})


@app.delete("/viewers/{viewer_id}")
async def revoke_viewer_endpoint(viewer_id: str, user: dict = Depends(require_auth)):
    """Owner revokes a previously approved viewer."""
    from tools.storage import revoke_viewer
    revoke_viewer(_user_id(user), viewer_id)
    return JSONResponse(content={"revoked": viewer_id})


@app.get("/viewers/shared-with-me")
async def shared_with_me_endpoint(user: dict = Depends(require_auth)):
    """Read-only archive for whichever owner(s) approved the signed-in user's email/phone."""
    from tools.storage import get_owners_for_viewer, list_recipes_for_owners
    owner_ids = get_owners_for_viewer(user.get("email"), user.get("phone"))
    return JSONResponse(content={"recipes": list_recipes_for_owners(owner_ids), "is_viewer": bool(owner_ids)})


# ── Family groups ─────────────────────────────────────────────────────────────

@app.post("/family/groups")
async def create_family_group_endpoint(request: Request, user: dict = Depends(require_auth)):
    """Create a new family group. Body: {name: string}"""
    from tools.groups import create_group, get_group_for_user
    body = await request.json()
    user_id = _user_id(user)
    if get_group_for_user(user_id):
        raise HTTPException(status_code=409, detail="Already in a family group.")
    name = (body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Group name is required.")
    group = create_group(owner_id=user_id, name=name)
    base = os.environ.get("NEXT_PUBLIC_APP_URL", "https://www.theechoesofhome.com")
    return JSONResponse(content={
        "group": group,
        "portal_url": f"{base}/family?p={group['portal_token']}",
        "invite_url": f"{base}/join?invite={group['invite_token']}",
    })


@app.get("/family/groups/me")
async def get_my_family_group_endpoint(user: dict = Depends(require_auth)):
    """Return the authenticated user's family group. Returns group: null when not in a group."""
    from tools.groups import get_group_for_user
    group = get_group_for_user(_user_id(user))
    if not group:
        return JSONResponse(content={"group": None, "portal_url": None, "invite_url": None})
    base = os.environ.get("NEXT_PUBLIC_APP_URL", "https://www.theechoesofhome.com")
    return JSONResponse(content={
        "group": group,
        "portal_url": f"{base}/family?p={group['portal_token']}",
        "invite_url": f"{base}/join?invite={group['invite_token']}",
    })



_invite_preview_ip_hits: dict[str, tuple[int, str]] = {}


@app.get("/family/invite/{invite_token}/preview")
async def family_invite_preview_endpoint(invite_token: str, request: Request):
    """Public — returns group name for an invite token. Used for OG meta tags (no auth needed)."""
    # IP-keyed rate limit: max 30 lookups per IP per day to prevent token enumeration
    ip = request.headers.get("X-Forwarded-For", "unknown").split(",")[0].strip()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    count, day = _invite_preview_ip_hits.get(ip, (0, today))
    if day != today:
        count = 0
    count += 1
    _invite_preview_ip_hits[ip] = (count, today)
    if count > 30:
        raise HTTPException(status_code=429, detail="Too many requests")
    from tools.groups import get_group_by_invite
    group = get_group_by_invite(invite_token)
    if not group:
        raise HTTPException(status_code=404, detail="Invite not found.")
    return JSONResponse(content={"group_name": group["name"]})


@app.post("/family/groups/join/{invite_token}")
async def join_family_group_endpoint(invite_token: str, user: dict = Depends(require_auth)):
    """Join a family group via invite token."""
    from tools.groups import get_group_by_invite, join_group, get_group_for_user
    user_id = _user_id(user)
    _check_rate_limit_db_or_raise(user_id, "join", 10)
    group = get_group_by_invite(invite_token)
    if not group:
        raise HTTPException(status_code=404, detail="Invite link not found.")
    if get_group_for_user(user_id):
        base = os.environ.get("NEXT_PUBLIC_APP_URL", "https://www.theechoesofhome.com")
        return JSONResponse(content={
            "already_member": True,
            "group_name": group["name"],
            "portal_url": f"{base}/family?p={group['portal_token']}",
        })
    join_group(group_id=group["id"], user_id=user_id)
    return JSONResponse(content={"joined": True, "group_name": group["name"]})


@app.get("/family/members")
async def list_family_members_endpoint(user: dict = Depends(require_auth)):
    """List all members of the authenticated user's family group. Returns empty list when not in a group."""
    from tools.groups import get_group_for_user, list_group_members
    group = get_group_for_user(_user_id(user))
    if not group:
        return JSONResponse(content={"members": []})
    members = list_group_members(group["id"])
    # Strip internal Supabase UUIDs — callers have no legitimate need for peer user_ids
    safe = [{k: v for k, v in m.items() if k != "user_id"} for m in members]
    return JSONResponse(content={"members": safe})


@app.get("/family/recipes")
async def list_family_recipes_endpoint(user: dict = Depends(require_auth)):
    """List all recipes from all members of the user's family group."""
    from tools.groups import get_group_for_user, list_group_recipes
    group = get_group_for_user(_user_id(user))
    if not group:
        return JSONResponse(content={"recipes": []})
    recipes = list_group_recipes(group["id"])
    # Sign audio like /portal and list_recipes already do — the bucket is
    # private, so an unsigned filename plays back as a 400 for the member.
    try:
        from tools.storage import _client as _storage_client, _sign_audio
        sb = _storage_client()
        for r in recipes:
            if r.get("audio_url"):
                r["audio_url"] = _sign_audio(r["audio_url"], sb)
    except Exception as e:
        _logger.warning(f"event=family_recipes_sign_audio_error error={e}")
    return JSONResponse(content={"recipes": recipes})


@app.get("/portal/{portal_token}")
async def get_portal_endpoint(portal_token: str, user: dict = Depends(require_auth)):
    """Auth-required. Returns group name + all group recipes for the family portal."""
    from tools.groups import get_portal_group, list_group_recipes
    group = get_portal_group(portal_token)
    if not group:
        raise HTTPException(status_code=404, detail="Portal not found.")
    try:
        recipes = list_group_recipes(group["id"], group.get("owner_id"))
    except Exception as e:
        _logger.error(f"event=portal_recipes_error error={e}")
        recipes = []
    try:
        from tools.storage import _client as _storage_client, _sign_audio
        sb = _storage_client()
        for r in recipes:
            if r.get("audio_url"):
                r["audio_url"] = _sign_audio(r["audio_url"], sb)
    except Exception as e:
        _logger.warning(f"event=portal_sign_audio_error error={e}")
    return JSONResponse(content={
        "group_name": group.get("name", ""),
        "recipes": recipes,
    })


# ── Image generation ──────────────────────────────────────────────────────────

class ImageRequest(BaseModel):
    title: str
    ingredients: list | None = None
    steps: list | None = None
    cook_notes: str | None = None


@app.post("/generate-image")
@_with_quota("generate-image", "generate-image")
async def generate_image_endpoint(body: ImageRequest, user: dict = Depends(require_auth)):
    """Generate a DALL-E image for a dish. Accepts full recipe fields for enriched prompt."""
    if not os.environ.get("OPENAI_API_KEY"):
        raise HTTPException(status_code=500, detail="OPENAI_API_KEY not set")
    url = await run_in_threadpool(
        _generate_image, body.title,
        ingredients=body.ingredients, steps=body.steps, cook_notes=body.cook_notes,
    )
    if not url:
        _refund_quota()      # no image was produced, so the attempt costs the user nothing
    return JSONResponse(content={"image_url": url})


class PatchRecipeRequest(BaseModel):
    title: str | None = None
    narrator: str | None = None
    user_notes: str | None = None
    tags: list[str] | None = None
    ingredients: list | None = None
    steps: list[str] | None = None
    cook_notes: str | None = None
    portal_visible: bool | None = None


@app.patch("/recipe/{token}")
async def patch_recipe_endpoint(token: str, body: PatchRecipeRequest, user: dict = Depends(require_auth)):
    """Update editable fields on a recipe. Only non-None fields are written. Caller must own the recipe."""
    if not (os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY")):
        raise HTTPException(status_code=503, detail="Storage not configured")
    from tools.storage import get_recipe_by_token, patch_recipe
    # Build patch dict from only the fields that were explicitly provided
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update")
    try:
        recipe = get_recipe_by_token(token)
    except Exception:
        raise HTTPException(status_code=404, detail="Recipe not found")
    user_id = _user_id(user)
    if not user_id:
        raise HTTPException(status_code=403, detail="Cannot identify user")
    if not _owns(recipe, user_id):
        raise HTTPException(status_code=403, detail="Not your recipe")
    try:
        updated = await run_in_threadpool(patch_recipe, token, fields)
        return JSONResponse(content=updated)
    except Exception as e:
        _fail(e, "recipe/patch", user_id)


@app.delete("/recipe/{token}")
async def delete_recipe_endpoint(token: str, user: dict = Depends(require_auth)):
    """Hard-delete a recipe. Caller must own the recipe (user_id check)."""
    if not (os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY")):
        raise HTTPException(status_code=503, detail="Storage not configured")
    from tools.storage import get_recipe_by_token, delete_recipe
    try:
        recipe = get_recipe_by_token(token)
    except Exception:
        raise HTTPException(status_code=404, detail="Recipe not found")
    user_id = _user_id(user)
    if not user_id:
        raise HTTPException(status_code=403, detail="Cannot identify user")
    if not _owns(recipe, user_id):
        raise HTTPException(status_code=403, detail="Not your recipe")
    try:
        await run_in_threadpool(delete_recipe, token)
        return JSONResponse(content={"deleted": token})
    except Exception as e:
        _fail(e, "recipe/delete", user_id)


@app.post("/memories/{token}/photo")
async def upload_memory_photo_endpoint(
    token: str,
    photo: UploadFile = File(...),
    user: dict = Depends(require_auth),
):
    """Attach or replace a user photo on any memory. Validates, uploads to storage, patches image_url."""
    data = await photo.read()
    _validate_image_upload(photo, data)

    check_rate_limit_db(_user_id(user), "image")

    from tools.storage import get_recipe_by_token, patch_recipe, upload_memory_photo
    try:
        recipe = get_recipe_by_token(token)
    except Exception:
        raise HTTPException(status_code=404, detail="Memory not found")

    if not _owns(recipe, _user_id(user)):
        raise HTTPException(status_code=403, detail="Not your memory")

    content_type = photo.content_type or "image/jpeg"
    try:
        image_url = await run_in_threadpool(upload_memory_photo, data, content_type)
        await run_in_threadpool(patch_recipe, token, {"image_url": image_url})
    except Exception as e:
        _fail(e, "memory/photo", _user_id(user))

    return JSONResponse(content={"image_url": image_url})


_TRANSLATE_SUPPORTED = {"en", "te", "hi", "kn", "es", "fr"}


@app.get("/recipe/{token}/translate")
@_with_quota("translate", "translate")
async def translate_recipe_endpoint(token: str, lang: str = "en", force: bool = False, user: dict = Depends(require_auth)):
    """
    Return recipe fields translated into the requested language.

    First call per language translates via LLM (~2-3s); subsequent calls
    return from Supabase cache instantly. English always returns stored
    fields directly — no LLM call.
    Pass ?force=true to bypass cache and re-translate (useful after prompt fixes).
    """
    lang = lang.lower()
    if lang not in _TRANSLATE_SUPPORTED:
        raise HTTPException(status_code=400, detail=f"Unsupported language: {lang}")

    if not (os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY")):
        raise HTTPException(status_code=503, detail="Storage not configured")

    from tools.storage import get_recipe_by_token, get_cached_translation, cache_translation
    from prompts.translate_fields import translate_recipe_fields
    from prompts.llm import OpenAIProvider
    from tools.config import load_config

    try:
        recipe = get_recipe_by_token(token)
    except Exception:
        raise HTTPException(status_code=404, detail="Recipe not found")
    if not _owns(recipe, _user_id(user)):
        raise HTTPException(status_code=404, detail="Recipe not found")

    # English is always available — return stored fields directly, no LLM call
    if lang == "en":
        _refund_quota()      # no AI work was done, so it must not eat the daily translate quota
        return JSONResponse(content={
            "lang": "en",
            "title": recipe.get("title", ""),
            "ingredients": recipe.get("ingredients", []),
            "steps": recipe.get("steps", []),
            "cook_notes": recipe.get("cook_notes", ""),
        })

    # Check server-side cache first (skip if ?force=true)
    if not force:
        try:
            cached = get_cached_translation(token, lang)
            if cached:
                _logger.info(f"event=translation_cache_hit lang={lang} token={token}")
                _refund_quota()      # served from cache: no AI cost
                return JSONResponse(content={"lang": lang, **cached})
        except Exception as e:
            _logger.warning(f"event=translation_cache_read_error error={type(e).__name__} msg={e}")

    _logger.info(f"event=translation_cache_miss lang={lang} token={token}")

    # Translate via LLM
    if not os.environ.get("OPENAI_API_KEY"):
        raise HTTPException(status_code=503, detail="OPENAI_API_KEY not set")

    config = load_config()
    model = config.get("llm", {}).get("model", "gpt-4o")
    provider = OpenAIProvider(model=model)

    fields = {
        "title": recipe.get("title", ""),
        "ingredients": recipe.get("ingredients", []),
        "steps": recipe.get("steps", []),
        "cook_notes": recipe.get("cook_notes", ""),
    }

    t_llm = time.perf_counter()
    try:
        translated = await run_in_threadpool(translate_recipe_fields, fields, lang, provider)
        _logger.info(f"event=translation_llm_done lang={lang} duration={time.perf_counter()-t_llm:.2f}s")
    except Exception as e:
        _logger.error(f"event=translation_llm_error error={type(e).__name__} msg={e}")
        _fail(e, "recipe/translate", _user_id(user))

    # Write to cache — non-fatal, don't fail the request if Supabase write fails
    try:
        cache_translation(token, lang, translated)
    except Exception as e:
        _logger.warning(f"event=translation_cache_write_error error={type(e).__name__} msg={e}")

    return JSONResponse(content={"lang": lang, **translated})


@app.api_route("/privacy-policy", methods=["GET", "HEAD"])
async def public_privacy_policy():
    """Public privacy policy HTML for App Store Connect (no authentication)."""
    path = _WWW / "privacy-policy.html"
    if path.is_file():
        return FileResponse(path, media_type="text/html", headers=_NO_CACHE_HEADERS)
    raise HTTPException(status_code=503, detail="Privacy policy unavailable")


@app.api_route("/support", methods=["GET", "HEAD"])
async def public_support_page():
    """Public support page for App Store Connect (no authentication)."""
    path = _WWW / "support.html"
    if path.is_file():
        return FileResponse(path, media_type="text/html", headers=_NO_CACHE_HEADERS)
    raise HTTPException(status_code=503, detail="Support page unavailable")


# ── Emoji reactions ────────────────────────────────────────────────────────────


class ReactionRequest(BaseModel):
    emoji: str


@app.get("/reactions/{memory_token}")
async def get_reactions_endpoint(memory_token: str, user: dict = Depends(require_auth)):
    """Return emoji reaction counts and the current user's reactions for a memory."""
    from tools.storage import get_reactions
    user_id = _user_id(user)
    return JSONResponse(content=get_reactions(memory_token, user_id=user_id))


@app.post("/reaction/{memory_token}")
async def toggle_reaction_endpoint(
    memory_token: str, body: ReactionRequest, user: dict = Depends(require_auth)
):
    """Toggle an emoji reaction on a memory. Returns updated counts."""
    from tools.storage import toggle_reaction
    user_id = _user_id(user)
    if not user_id:
        raise HTTPException(status_code=401, detail="Authentication required")
    try:
        result = toggle_reaction(memory_token, user_id, body.emoji)
        return JSONResponse(content=result)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# ── Frontend catch-all — must be last so all API routes take priority ──────
# Next.js prefetches <Link> targets with HEAD; plain @app.get does not register HEAD (405).
@app.api_route("/{path:path}", methods=["GET", "HEAD"])
async def serve_frontend(path: str):
    """Serve Next.js static export pages and public assets.

    Priority:
    1. Direct file in out/ (images, fonts, icons, manifests, etc.)
    2. out/{path}/index.html  (Next.js page directory)
    3. out/index.html          (SPA fallback)
    """
    # 1. Direct file (e.g. hero-people.png, favicon.ico, echoes-logo.png)
    direct = _FRONTEND_OUT / path
    if direct.is_file():
        return FileResponse(direct)

    # 2. Next.js page
    candidate = _FRONTEND_OUT / path / "index.html"
    if candidate.exists():
        return FileResponse(candidate, headers=_NO_CACHE_HEADERS)

    # 3. SPA fallback
    root = _FRONTEND_OUT / "index.html"
    if root.exists():
        return FileResponse(root, headers=_NO_CACHE_HEADERS)

    raise HTTPException(status_code=404, detail="Not found")


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8080))
    uvicorn.run("scripts.serve:app", host="0.0.0.0", port=port, reload=False)
