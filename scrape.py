# --- top of file ---
import asyncio, re, os, pandas as pd
from urllib.parse import urljoin
from playwright.async_api import async_playwright, TimeoutError as PWTimeout

# env overrides so the workflow can control settings
TARGET_CREATORS = int(os.getenv("TARGET_CREATORS", 5))
MAX_VIDEOS = int(os.getenv("MAX_VIDEOS", 30))
MODE = os.getenv("MODE", "discover")
VERIFY_FULL_THUMB = True

# --- VIDEO_COLS: add the new column ---
VIDEO_COLS = ["creator_path", "video_id", "title", "description", "hashtags",
              "watch_url", "thumbnail_url", "thumbnail_full_url", "uploaded_at"]

# --- TILE_JS: replace with this ---
TILE_JS = """els => els.map(e => {
    const img = e.querySelector('img.thumbnail');
    const srcset = img?.getAttribute('srcset') || '';
    // last srcset entry is normally the largest
    const best = srcset ? srcset.split(',').map(s => s.trim().split(/\\s+/)[0]).filter(Boolean).pop() : '';
    return {
        id: e.getAttribute('data-feed-item-id'),
        href: e.querySelector('a.clickArea')?.getAttribute('href'),
        thumb: img?.getAttribute('src'),
        thumb_best: best || img?.getAttribute('data-src') || '',
        label: e.querySelector('a.clickArea')?.getAttribute('aria-label')
    };
})"""

# --- new helper (put with the other helpers) ---
def thumb_candidates(url):
    """Likely full-size variants of a '-mobile' thumbnail, best first."""
    if not url:
        return []
    base, ext = os.path.splitext(url)
    root = re.sub(r"-(mobile|small|thumb)$", "", base)
    return [f"{root}{ext}", f"{root}-large{ext}", f"{root}-poster{ext}",
            f"{root}-1280x720{ext}"]

_thumb_cache = {}
async def full_thumb(ctx_request, t):
    thumb = t.get("thumb") or ""
    if t.get("thumb_best") and t["thumb_best"] != thumb:
        return urljoin(BASE, t["thumb_best"])          # page already offers a bigger one
    if not VERIFY_FULL_THUMB or not thumb:
        return thumb
    if thumb in _thumb_cache:
        return _thumb_cache[thumb]
    result = thumb                                      # fallback
    for c in thumb_candidates(thumb):
        if c == thumb:
            continue
        try:
            r = await ctx_request.head(c, timeout=8000)
            if r.ok:
                result = c
                break
        except Exception:
            pass
    _thumb_cache[thumb] = result
    return result

# --- inside run(), in the `for t in todo:` loop, replace the videos.loc line ---
                full = await full_thumb(page.context.request, t)
                videos.loc[len(videos)] = [path, t["id"], title, desc,
                                           tags_from(f"{title} {desc}"),
                                           watch_url, t["thumb"], full, uploaded]

# --- last line of file ---
if __name__ == "__main__":
    asyncio.run(run())
