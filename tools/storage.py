import logging
import os
import re
import subprocess
import mimetypes
import tempfile
import unicodedata
import uuid as _uuid
from datetime import datetime, timezone
from pathlib import Path
from supabase import create_client, Client
import httpx

_logger = logging.getLogger(__name__)


_supabase: "Client | None" = None


def _client() -> Client:
    global _supabase
    if _supabase is None:
        url = os.environ["SUPABASE_URL"]
        key = os.environ["SUPABASE_SERVICE_KEY"]
        _supabase = create_client(url, key)
    return _supabase


_SIGNED_URL_EXPIRY = 3600  # 1 hour


def _audio_filename(audio_url: str) -> str:
    """Extract the storage filename from an audio_url (works for both old public URLs and bare filenames)."""
    # Bare filename: "abc123.webm"
    if not audio_url.startswith("http"):
        return audio_url
    # Legacy public URL: https://.../object/public/audio/FILENAME
    # Signed URL:        https://.../object/sign/audio/FILENAME?token=...
    for marker in ("/public/audio/", "/sign/audio/"):
        if marker in audio_url:
            return audio_url.split(marker)[-1].split("?")[0]
    # Fallback: last path segment
    return audio_url.rstrip("/").split("/")[-1].split("?")[0]


def _sign_audio(audio_url: str, sb) -> str:
    """Return a fresh signed URL for an audio file. Falls back to original on error."""
    if not audio_url:
        return audio_url
    try:
        filename = _audio_filename(audio_url)
        result = sb.storage.from_("audio").create_signed_url(filename, _SIGNED_URL_EXPIRY)
        return result.get("signedURL") or result.get("signed_url") or audio_url
    except Exception:
        return audio_url


def store_image(image_url: str) -> str:
    """Download a DALL-E image and store it permanently in Supabase 'images' bucket (public).
    Returns the permanent public URL. Falls back to the original URL on any error —
    image failure must never crash the capture pipeline.
    """
    if not image_url:
        return image_url
    try:
        resp = httpx.get(image_url, timeout=30, follow_redirects=True)
        resp.raise_for_status()
        sb = _client()
        filename = f"{_uuid.uuid4()}.png"
        sb.storage.from_("images").upload(
            path=filename,
            file=resp.content,
            file_options={"content-type": "image/png", "upsert": "false"},
        )
        return sb.storage.from_("images").get_public_url(filename)
    except Exception:
        return image_url  # graceful fallback


def upload_user_photo(data: bytes, ext: str, content_type: str) -> str:
    """Upload a user-provided photo (e.g. a narrator's picture) to the public
    'images' bucket. Unlike store_image(), this is a direct upload of bytes
    already in hand — no download step, no fallback-to-original since there
    is no "original URL" to fall back to. Raises on failure rather than
    swallowing it, since a narrator photo upload failing should be visible
    to the user, not silently dropped the way a DALL-E image failure is.
    """
    sb = _client()
    filename = f"{_uuid.uuid4()}{ext}"
    sb.storage.from_("images").upload(
        path=filename,
        file=data,
        file_options={"content-type": content_type, "upsert": "false"},
    )
    return sb.storage.from_("images").get_public_url(filename)


def upload_memory_photo(image_bytes: bytes, content_type: str) -> str:
    """Upload a memory photo to the public 'memory-photos' bucket. Returns the public URL."""
    sb = _client()
    ext = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}.get(content_type, ".jpg")
    filename = f"{_uuid.uuid4()}{ext}"
    sb.storage.from_("memory-photos").upload(
        path=filename,
        file=image_bytes,
        file_options={"content-type": content_type, "upsert": "false"},
    )
    return sb.storage.from_("memory-photos").get_public_url(filename)


# Python's mimetypes returns video/webm and video/mp4 for these extensions.
# Supabase then serves stored files with those content-types, causing Chrome on
# Windows/Android to refuse to decode them in an <audio> element (shows correct
# duration but produces no sound). Map explicitly to audio/* types instead.
_AUDIO_MIME: dict[str, str] = {
    ".webm": "audio/webm",
    ".mp4":  "audio/mp4",
    ".m4a":  "audio/mp4",
    ".ogg":  "audio/ogg",
    ".oga":  "audio/ogg",
    ".opus": "audio/ogg",
    ".wav":  "audio/wav",
    ".flac": "audio/flac",
    ".mp3":  "audio/mpeg",
    ".aac":  "audio/aac",
}


def _transcode_to_mp3(local_path: str) -> tuple[str, bool]:
    """Convert audio to MP3 via ffmpeg for universal browser playback (iOS Safari compatibility).
    Returns (mp3_path, True) on success or (local_path, False) if ffmpeg is unavailable/fails.
    Caller is responsible for deleting the returned mp3_path when done.
    """
    mp3_tmp = tempfile.NamedTemporaryFile(suffix='.mp3', delete=False)
    mp3_path = mp3_tmp.name
    mp3_tmp.close()
    try:
        result = subprocess.run(
            ['ffmpeg', '-y', '-i', local_path, '-ar', '44100', '-ac', '1', '-b:a', '32k', mp3_path],
            capture_output=True,
            timeout=60,
        )
        if result.returncode == 0 and Path(mp3_path).stat().st_size > 0:
            return mp3_path, True
        _logger.warning(f'event=transcode_failed returncode={result.returncode} stderr={result.stderr[:200]}')
    except FileNotFoundError:
        _logger.warning('event=transcode_skip reason=ffmpeg_not_found')
    except Exception as e:
        _logger.warning(f'event=transcode_error error={e}')
    try:
        os.unlink(mp3_path)
    except Exception:  # noqa: S110 — best-effort cleanup of the temp mp3 file
        pass
    return local_path, False


def upload_audio(local_path: str, filename: str, user_id: str = "") -> str:
    """Upload an audio file to the private 'audio' bucket. Returns the stored filename.
    WebM and OGG files are transcoded to MP3 first for iOS Safari compatibility.
    """
    ext = Path(filename).suffix.lower()

    mp3_path = None
    if ext in ('.webm', '.ogg'):
        transcoded, ok = _transcode_to_mp3(local_path)
        if ok:
            mp3_path = transcoded
            local_path = mp3_path
            filename = Path(filename).stem + '.mp3'
            ext = '.mp3'

    mime = _AUDIO_MIME.get(ext) or mimetypes.guess_type(filename)[0] or "audio/mpeg"
    with open(local_path, "rb") as f:
        data = f.read()

    _logger.info(f"event=upload_audio filename={filename} ext={ext} mime={mime} size={len(data)} user_id={user_id}")
    sb = _client()
    sb.storage.from_("audio").upload(
        path=filename,
        file=data,
        file_options={"content-type": mime, "upsert": "true"},
    )

    if mp3_path:
        try:
            os.unlink(mp3_path)
        except Exception:  # noqa: S110 — best-effort cleanup of the temp mp3 file
            pass

    # Store just the filename — signed URLs are generated at serve time
    return filename


def _to_slug(text: str) -> str:
    r"""Convert a title to a URL-safe kebab-case slug (max 80 chars).

    Keeps Unicode marks (category M) alongside letters and digits, not just
    the base letters \w alone would match. Abugida scripts like Telugu carry
    vowel sounds via combining vowel signs and the virama — those are
    category Mn, invisible to \w, so a naive \w-based strip silently drops
    them and produces a different, wrong word rather than just trimming
    punctuation (e.g. "కోకోనట్" -> "కకనట" instead of staying "కోకోనట్").
    """
    text = text.lower().strip()
    text = ''.join(
        ch for ch in text
        if unicodedata.category(ch)[0] in ('L', 'M', 'N') or ch in ' \t-'
    )
    text = re.sub(r'[\s_]+', '-', text)
    text = re.sub(r'-{2,}', '-', text)
    return text.strip('-')[:80]


def _unique_slug(base: str, sb) -> str:
    """Return base slug if unclaimed in the memories table, else base-2, base-3, …"""
    slug = base or 'memory'
    i = 2
    while True:
        exists = sb.table("memories").select("id").eq("slug", slug).execute()
        if not exists.data:
            return slug
        slug = f"{base}-{i}"
        i += 1


FREE_MEMORY_LIMIT = 9999


def count_memories(user_id: str) -> int:
    """Return the number of memories saved by this user."""
    result = _client().table("memories").select("id", count="exact").eq("user_id", user_id).execute()
    return result.count or 0


def is_pro_user(user_id: str) -> bool:
    """Return True if the user has an active pro profile row."""
    rows = _client().table("profiles").select("is_pro").eq("user_id", user_id).execute().data
    return bool(rows and rows[0].get("is_pro"))


def insert_recipe(recipe: dict) -> dict:
    """Insert a recipe row into Supabase. Generates a slug from title+token8 if not already set."""
    sb = _client()
    # Pre-generate token so the slug can embed it as a unique suffix before the DB insert.
    # Supabase accepts an explicit token value and uses it instead of gen_random_uuid().
    if not recipe.get("token"):
        recipe = {**recipe, "token": str(_uuid.uuid4())}
    if not recipe.get("slug") and recipe.get("title"):
        base = _to_slug(recipe["title"])
        token8 = recipe["token"][:8]
        recipe = {**recipe, "slug": f"{base}-{token8}"}
    result = sb.table("memories").insert(recipe).execute()
    return result.data[0]


def get_recipe_by_token(token: str) -> dict:
    """Fetch a single recipe by its share token. audio_url is replaced with a fresh signed URL."""
    sb = _client()
    result = sb.table("memories").select("*").eq("token", token).single().execute()
    recipe = result.data
    if recipe.get("audio_url"):
        recipe["audio_url"] = _sign_audio(recipe["audio_url"], sb)
    return recipe


def get_recipe_by_token_prefix(prefix: str) -> dict:
    """Fetch a memory by the first 8 chars of its token (used by short share URLs)."""
    sb = _client()
    result = sb.table("memories").select("*").like("token", f"{prefix}%").limit(1).execute()
    if not result.data:
        raise ValueError(f"No memory found for token prefix {prefix!r}")
    recipe = result.data[0]
    if recipe.get("audio_url"):
        recipe["audio_url"] = _sign_audio(recipe["audio_url"], sb)
    return recipe


def get_recipe_by_slug(slug: str) -> dict:
    """Fetch a single recipe by its human-readable slug. audio_url replaced with a fresh signed URL."""
    sb = _client()
    result = sb.table("memories").select("*").eq("slug", slug).single().execute()
    recipe = result.data
    if recipe.get("audio_url"):
        recipe["audio_url"] = _sign_audio(recipe["audio_url"], sb)
    return recipe


# Fields shown on the public, no-auth memory page (/public/memory/{shortcode}).
# Deliberately narrow: never user_id, review_flags, cook_notes, user_notes, or
# anything else on the row — sharing one memory must not leak the owner's
# identity or content they didn't choose to make link-public. See
# decisions.log 2026-09-22 [Public memory sharing].
_PUBLIC_MEMORY_FIELDS = (
    "token", "slug", "title", "narrator", "type", "recorded_at",
    "image_url", "audio_url", "transcript_raw", "transcript_english",
    "ingredients", "steps",
)


def get_public_memory_view(shortcode: str) -> dict | None:
    """Resolve a share shortcode (slug, or `memory-{token8}`) to the safelisted
    public fields only. Returns None if not found — never raises, so the
    caller can 404 without leaking whether a differently-shaped code exists.
    """
    recipe = None
    try:
        recipe = get_recipe_by_slug(shortcode)
    except Exception:  # noqa: S110 — an unknown shortcode resolves to None so the caller can 404 without leaking
        pass
    if not recipe:
        prefix = shortcode.split("-")[-1]
        if len(prefix) == 8:
            try:
                recipe = get_recipe_by_token_prefix(prefix)
            except Exception:  # noqa: S110 — an unknown shortcode resolves to None so the caller can 404 without leaking
                pass
    if not recipe:
        return None
    # get_recipe_by_slug/get_recipe_by_token_prefix already replace audio_url
    # with a fresh signed URL — safelist after, so a future column addition
    # can't leak through unnoticed.
    return {k: recipe.get(k) for k in _PUBLIC_MEMORY_FIELDS}


def patch_recipe(token: str, fields: dict) -> dict:
    """Update specific fields on a recipe row by token. Returns updated row."""
    result = (
        _client().table("memories").update(fields).eq("token", token).execute()
    )
    return result.data[0]


def list_recipes(user_id: str) -> list:
    """Fetch recipes for a specific user, ordered by recorded_at desc."""
    sb = _client()
    result = (
        sb.table("memories")
        .select("id, token, title, narrator, recorded_at, image_url, audio_url, tags, type, language, portal_visible, slug")
        .eq("user_id", user_id)
        .order("recorded_at", desc=True)
        .execute()
    )
    recipes = result.data
    for r in recipes:
        if r.get("audio_url"):
            r["audio_url"] = _sign_audio(r["audio_url"], sb)
    # For records with no ASCII in the title, fetch the English dish name from content
    _enrich_content_titles(recipes, sb)
    return recipes


def _enrich_content_titles(recipes: list, sb) -> None:
    """Fetch content->>'title' for records whose stored title has no ASCII letters.

    Runs a single targeted query rather than pulling full JSONB blobs for every card.
    """
    def _needs_english(r: dict) -> bool:
        t = r.get("title") or ""
        return bool(t) and not any(c.isalpha() and c.isascii() for c in t)

    tokens = [r["token"] for r in recipes if _needs_english(r)]
    if not tokens:
        return
    try:
        rows = (
            sb.table("memories")
            .select("token, content")
            .in_("token", tokens)
            .execute()
        ).data
        title_map = {}
        for row in rows:
            c = row.get("content")
            if isinstance(c, dict):
                title_map[row["token"]] = c.get("title")
        for r in recipes:
            if r["token"] in title_map:
                r["content_title"] = title_map[r["token"]]
    except Exception:  # noqa: S110 — non-fatal: the card falls back to the bowl without a letter
        pass


def get_cached_translation(token: str, lang: str) -> dict | None:
    """Return a cached translation for (token, lang) or None if not yet translated."""
    sb = _client()
    result = sb.table("memories").select("translations").eq("token", token).single().execute()
    translations = result.data.get("translations") or {}
    return translations.get(lang)


def delete_recipe(token: str) -> None:
    """Hard-delete a recipe row by share token."""
    _client().table("memories").delete().eq("token", token).execute()


def cache_translation(token: str, lang: str, data: dict) -> None:
    """Atomically set one language in the recipe translations JSONB.

    Uses a Postgres RPC function with the || merge operator so two concurrent
    writes for different languages never overwrite each other.
    Requires set_recipe_translation() to be created in Supabase SQL editor first.
    """
    _client().rpc(
        "set_recipe_translation",
        {"p_token": token, "p_lang": lang, "p_data": data},
    ).execute()


def clear_translation_cache(lang: str) -> int:
    """Wipe cached translations for a given language across ALL recipes.

    Used when translation quality changes (e.g. prompt fixes) so stale
    cached translations are regenerated on next request.
    Returns the number of rows updated.
    """
    sb = _client()
    # Fetch all recipes that have a cached translation for this lang
    result = (
        sb.table("memories")
        .select("token, translations")
        .not_.is_("translations", "null")
        .execute()
    )
    updated = 0
    for row in result.data:
        translations = row.get("translations") or {}
        if lang in translations:
            del translations[lang]
            sb.table("memories").update({"translations": translations}).eq("token", row["token"]).execute()
            updated += 1
    return updated


# ── People (narrator profiles) ────────────────────────────────────────────────

def list_people(user_id: str) -> list:
    """Return all narrator profiles belonging to this user."""
    result = (
        _client().table("people")
        .select("*")
        .eq("user_id", user_id)
        .order("created_at", desc=False)
        .execute()
    )
    return result.data


def create_person(user_id: str, data: dict) -> dict:
    """Insert a narrator profile. Returns the created row."""
    payload = {**data, "user_id": user_id}
    result = _client().table("people").insert(payload).execute()
    return result.data[0]


def ensure_person_exists(user_id: str, name: str) -> None:
    """Create a minimal person profile if no person with this name exists for this user.

    Called after every memory save so that a narrator typed in the ReviewWizard
    (free-text field) always produces a corresponding entry in Our People —
    even when the user never went through the explicit + New person flow.
    Case-insensitive to avoid duplicate rows for 'grandma' vs 'Grandma'.
    """
    name = (name or "").strip()
    if not name:
        return
    existing = (
        _client().table("people")
        .select("id")
        .eq("user_id", user_id)
        .ilike("name", name)
        .execute()
    )
    if not existing.data:
        _client().table("people").insert({"name": name, "user_id": user_id}).execute()


def update_person(person_id: str, data: dict) -> dict:
    """Update a narrator profile by id. Returns the updated row."""
    result = _client().table("people").update(data).eq("id", person_id).execute()
    return result.data[0]


def delete_person(person_id: str) -> None:
    """Hard-delete a narrator profile by id."""
    _client().table("people").delete().eq("id", person_id).execute()


# ── Account deletion ──────────────────────────────────────────────────────────

class AccountDeletionIncomplete(Exception):
    """Raised when account deletion could not finish.

    The login is deliberately kept in that case: everything that was left is
    still keyed by user_id, so signing in again and retrying finishes the job.
    Deleting the login first would strand that data with no way to remove it.
    """

    def __init__(self, failures: list[str]):
        self.failures = failures
        super().__init__("account deletion incomplete: " + ", ".join(failures))


def _storage_object_name(url: str, bucket: str) -> str | None:
    """Object name inside `bucket` for one of this project's own storage URLs.

    Returns None for anything else (an external image URL, an empty value) so
    callers never try to delete a file this app doesn't own.
    """
    if not url or not url.startswith("http"):
        return None
    from urllib.parse import unquote, urlparse
    path = urlparse(url).path
    for marker in (f"/object/public/{bucket}/", f"/object/sign/{bucket}/"):
        if marker in path:
            name = unquote(path.split(marker, 1)[1]).strip("/")
            return name or None
    return None


def download_stored_audio(name: str) -> bytes:
    """Bytes of a file in the private audio bucket (used by the background capture worker)."""
    return _client().storage.from_("audio").download(name)


def delete_stored_audio(names: list[str]) -> None:
    """Remove files from the private audio bucket. Raises if storage refuses, so callers keep their rows and retry."""
    if names:
        _remove_in_chunks(_client(), "audio", list(names))


def attach_generated_image(token: str, image_url: str) -> bool:
    """Give a memory its generated image, but only if it still has none.

    The picture is made after the memory is saved; by then the owner may already have
    added their own photo, which must not be overwritten. Returns True if the image was set.
    """
    if not image_url:
        return False
    sb = _client()
    for still_empty in (lambda q: q.is_("image_url", "null"), lambda q: q.eq("image_url", "")):
        rows = still_empty(sb.table("memories").update({"image_url": image_url}).eq("token", token)).execute().data
        if rows:
            return True
    return False


def _is_missing_table(exc: Exception) -> bool:
    """True when a query failed only because a migration has not been run yet."""
    text = str(exc).lower()
    return "pgrst205" in text or "could not find the table" in text or "does not exist" in text


def _remove_in_chunks(sb, bucket: str, names: list[str], size: int = 100) -> None:
    for i in range(0, len(names), size):
        sb.storage.from_(bucket).remove(names[i:i + size])


def delete_account(user_id: str, email: str | None = None, phone: str | None = None) -> None:
    """Delete everything tied to a user, then the login itself.

    Order matters. Files go first, while the rows that point at them still
    exist, and any file failure stops the run before a row is touched so a
    retry can still find them. Row deletions then each run independently so as
    much as possible is removed in one pass. The login is deleted last, and
    only if everything before it succeeded. Every step is safe to repeat.

    email/phone are the user's own identifiers, used to remove the entries
    other owners made when approving them as a viewer.

    Raises AccountDeletionIncomplete listing what failed.
    """
    from tools.groups import remove_user_from_groups

    sb = _client()

    try:
        memories = sb.table("memories").select("token, audio_url, image_url").eq("user_id", user_id).execute().data or []
        people = sb.table("people").select("photo_url").eq("user_id", user_id).execute().data or []
    except Exception as e:
        _logger.error(f"event=delete_account_lookup_failed error={type(e).__name__} msg={e}")
        raise AccountDeletionIncomplete(["could not read account data"]) from e

    # Background-capture drafts hold audio nobody else points at. The table only exists
    # once migration 006 has run; before that there is nothing to remove.
    capture_jobs: list[dict] = []
    jobs_table_exists = True
    try:
        capture_jobs = sb.table("capture_jobs").select("audio_path").eq("user_id", user_id).execute().data or []
    except Exception as e:
        if not _is_missing_table(e):
            _logger.error(f"event=delete_account_lookup_failed table=capture_jobs error={type(e).__name__} msg={e}")
            raise AccountDeletionIncomplete(["could not read account data"]) from e
        jobs_table_exists = False

    # 1. Files in Storage: audio, plus photos in both image buckets.
    files: dict[str, list[str]] = {"audio": [], "images": [], "memory-photos": []}
    for m in memories:
        if m.get("audio_url"):
            files["audio"].append(_audio_filename(m["audio_url"]))
    for job in capture_jobs:
        if job.get("audio_path") and job["audio_path"] not in files["audio"]:
            files["audio"].append(job["audio_path"])
    photo_urls = [m["image_url"] for m in memories if m.get("image_url")]
    photo_urls += [p["photo_url"] for p in people if p.get("photo_url")]
    for url in photo_urls:
        for bucket in ("images", "memory-photos"):
            name = _storage_object_name(url, bucket)
            if name:
                files[bucket].append(name)
                break

    failures: list[str] = []
    for bucket, names in files.items():
        if not names:
            continue
        try:
            _remove_in_chunks(sb, bucket, names)
        except Exception as e:
            _logger.error(f"event=delete_account_files_failed bucket={bucket} error={type(e).__name__} msg={e}")
            failures.append(f"files in {bucket}")
    if failures:
        raise AccountDeletionIncomplete(failures)

    # 2. Database rows. Each step is independent; collect failures and continue.
    def attempt(label: str, fn) -> None:
        try:
            fn()
        except Exception as e:
            _logger.error(f"event=delete_account_step_failed step={label} error={type(e).__name__} msg={e}")
            failures.append(label)

    def delete_reactions_on_memories() -> None:
        tokens = [m["token"] for m in memories if m.get("token")]
        for i in range(0, len(tokens), 100):
            sb.table("reactions").delete().in_("memory_token", tokens[i:i + 100]).execute()

    attempt("reactions on your memories", delete_reactions_on_memories)
    attempt("your reactions", lambda: sb.table("reactions").delete().eq("user_id", user_id).execute())
    if jobs_table_exists:
        attempt("capture drafts", lambda: sb.table("capture_jobs").delete().eq("user_id", user_id).execute())
    attempt("memories", lambda: sb.table("memories").delete().eq("user_id", user_id).execute())
    attempt("people", lambda: sb.table("people").delete().eq("user_id", user_id).execute())
    attempt("family groups", lambda: remove_user_from_groups(sb, user_id))
    attempt("viewer invites you sent", lambda: sb.table("viewers").delete().eq("owner_user_id", user_id).execute())
    if email:
        attempt("viewer invites for your email", lambda: sb.table("viewers").delete().eq("email", email).execute())
    if phone:
        attempt("viewer invites for your phone", lambda: sb.table("viewers").delete().eq("phone", phone).execute())
    attempt("profile", lambda: sb.table("profiles").delete().eq("user_id", user_id).execute())
    attempt("usage counters", lambda: sb.table("rate_limits").delete().eq("user_id", user_id).execute())
    if failures:
        raise AccountDeletionIncomplete(failures)

    # 3. The login, last.
    try:
        sb.auth.admin.delete_user(user_id)
    except Exception as e:
        _logger.error(f"event=delete_account_auth_failed error={type(e).__name__} msg={e}")
        raise AccountDeletionIncomplete(["login"]) from e


def check_rate_limit_db(user_id: str, endpoint: str) -> int:
    """Atomically increment the rate limit counter for (user, today, endpoint).

    Returns the new count, or 0 on DB failure (fail open — rate limiting is
    abuse prevention, not billing enforcement).
    """
    try:
        sb = _client()
        result = sb.rpc(
            "increment_rate_limit",
            {"p_user_id": user_id, "p_endpoint": endpoint},
        ).execute()
        return result.data or 0
    except Exception as e:
        _logger.warning(f"event=rate_limit_db_error error={type(e).__name__} msg={e}")
        return 0


def refund_rate_limit_db(user_id: str, endpoint: str) -> None:
    """Give back one unit of today's quota after a request failed through no fault of the user.

    Never raises: a missed refund must not turn a handled failure into a crash.
    Uses the `decrement_rate_limit` function (migration 005); if that is not
    installed yet, falls back to a read-then-write, which is not atomic but is
    good enough for a rare refund.
    """
    try:
        _client().rpc(
            "decrement_rate_limit",
            {"p_user_id": user_id, "p_endpoint": endpoint},
        ).execute()
        return
    except Exception as e:
        _logger.warning(f"event=rate_limit_refund_rpc_error error={type(e).__name__} msg={e}")
    try:
        sb = _client()
        today = datetime.now(timezone.utc).date().isoformat()
        rows = (
            sb.table("rate_limits").select("count")
            .eq("user_id", user_id).eq("endpoint", endpoint).eq("date", today)
            .execute().data or []
        )
        if rows and rows[0].get("count", 0) > 0:
            (
                sb.table("rate_limits").update({"count": rows[0]["count"] - 1})
                .eq("user_id", user_id).eq("endpoint", endpoint).eq("date", today)
                .execute()
            )
    except Exception as e:
        _logger.warning(f"event=rate_limit_refund_failed error={type(e).__name__} msg={e}")


# ── Viewer role (Phase 5, Epic 16) ────────────────────────────────────────────

def add_viewer(owner_user_id: str, email: str | None, phone: str | None) -> dict:
    """Approve an email or phone for read-only access to owner_user_id's archive."""
    result = (
        _client()
        .table("viewers")
        .insert({"owner_user_id": owner_user_id, "email": email or None, "phone": phone or None})
        .execute()
    )
    return result.data[0]


def list_viewers(owner_user_id: str) -> list:
    """List this owner's viewer invites (active and revoked)."""
    result = (
        _client()
        .table("viewers")
        .select("id, email, phone, created_at, revoked_at")
        .eq("owner_user_id", owner_user_id)
        .order("created_at", desc=True)
        .execute()
    )
    return result.data


def revoke_viewer(owner_user_id: str, viewer_id: str) -> None:
    """Revoke a viewer invite. Scoped to owner_user_id so one owner can't revoke another's invite."""
    from datetime import datetime, timezone
    (
        _client()
        .table("viewers")
        .update({"revoked_at": datetime.now(timezone.utc).isoformat()})
        .eq("id", viewer_id)
        .eq("owner_user_id", owner_user_id)
        .execute()
    )


def get_owners_for_viewer(email: str | None, phone: str | None) -> list[str]:
    """Return owner_user_ids that have approved this email or phone, and not revoked it."""
    sb = _client()
    owner_ids: set[str] = set()
    if email:
        result = sb.table("viewers").select("owner_user_id").eq("email", email).is_("revoked_at", "null").execute()
        owner_ids.update(r["owner_user_id"] for r in result.data)
    if phone:
        result = sb.table("viewers").select("owner_user_id").eq("phone", phone).is_("revoked_at", "null").execute()
        owner_ids.update(r["owner_user_id"] for r in result.data)
    return list(owner_ids)


def list_recipes_for_owners(owner_user_ids: list[str]) -> list:
    """Read-only recipe list across multiple owners — used for the viewer's shared-with-me view."""
    if not owner_user_ids:
        return []
    sb = _client()
    result = (
        sb.table("memories")
        .select("id, token, title, narrator, recorded_at, image_url, audio_url, tags, type, language")
        .in_("user_id", owner_user_ids)
        .order("recorded_at", desc=True)
        .execute()
    )
    recipes = result.data
    for r in recipes:
        if r.get("audio_url"):
            r["audio_url"] = _sign_audio(r["audio_url"], sb)
    return recipes


# ── Reactions ─────────────────────────────────────────────────────────────────

_VALID_EMOJIS = {"😊", "🥹", "🏆", "🙏"}


def get_reactions(memory_token: str, user_id: str | None = None) -> dict:
    """Return emoji counts and the current user's reactions for a memory."""
    sb = _client()
    rows = (
        sb.table("reactions")
        .select("emoji, user_id")
        .eq("memory_token", memory_token)
        .execute()
        .data
    ) or []
    counts: dict[str, int] = {e: 0 for e in _VALID_EMOJIS}
    for row in rows:
        if row["emoji"] in counts:
            counts[row["emoji"]] += 1
    user_reactions = (
        [r["emoji"] for r in rows if r.get("user_id") == user_id] if user_id else []
    )
    return {"counts": counts, "user_reactions": user_reactions}


def toggle_reaction(memory_token: str, user_id: str, emoji: str) -> dict:
    """Toggle an emoji reaction. Inserts if absent, deletes if present. Returns updated counts."""
    if emoji not in _VALID_EMOJIS:
        raise ValueError(f"Invalid emoji: {emoji!r}")
    sb = _client()
    existing = (
        sb.table("reactions")
        .select("id")
        .eq("memory_token", memory_token)
        .eq("user_id", user_id)
        .eq("emoji", emoji)
        .execute()
    )
    if existing.data:
        sb.table("reactions").delete().eq("id", existing.data[0]["id"]).execute()
    else:
        sb.table("reactions").insert(
            {"memory_token": memory_token, "user_id": user_id, "emoji": emoji}
        ).execute()
    return get_reactions(memory_token, user_id)

