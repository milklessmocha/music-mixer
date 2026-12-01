"""Song info for a downloaded track. The link (or file) says roughly what it is; MusicBrainz, Deezer and SoundCloud
are searched for it, and a result counts only on a strict match: its title and one of its artists appear in what the
link says, and its length is within max(3 s, 2%) of the downloaded audio. Matching results are merged field by field,
most trusted source first. Nothing here fails a flow: a source that errors or times out adds nothing."""
import asyncio
import logging
import re
import ssl
import subprocess
import time
import unicodedata

import aiohttp
import certifi
import yt_dlp

UA = "music-mixer/1.0 ( https://github.com/milklessmocha/music-mixer )"  # MusicBrainz asks for a contact
TIMEOUT = 20  # seconds per source; MusicBrainz retries need most of it
MB_GAP = 1.1  # MusicBrainz allows one request per second
SSL = ssl.create_default_context(cafile=certifi.where())

BRACKETS = re.compile(r"\([^)]*\)|\[[^\]]*\]|【[^】]*】")  # "(Official Video)", "[HD]", ...
FEAT = re.compile(r"\b(feat|ft|featuring)\b.*", re.I)
SEPARATOR = re.compile(r"\s+[-–—]\s+")
# a different recording, not just a cut of the same one ("radio edit" and "album version" are fine: length decides)
OTHER_VERSION = re.compile(r"\b(remix|mix|live|dub|instrumental|acoustic|rework|bootleg|cover|karaoke|demo|extended|"
                           r"vip|reprise|session|slowed|sped up|nightcore)\b")
CHANNEL_JUNK = re.compile(r"\s*(- topic|vevo|official)\s*$", re.I)

_mb_lock = asyncio.Lock()
_mb_last = 0.0


def norm(text):
    """Lowercase words only: accents, punctuation and spacing dropped, any script kept."""
    text = "".join(c for c in unicodedata.normalize("NFKD", str(text or "").lower()) if not unicodedata.combining(c))
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


def song_title(title):
    """A source's title reduced for matching: no bracketed parts, no 'feat. ...'."""
    return norm(FEAT.sub("", BRACKETS.sub(" ", title or "")))


def contains(hay, needle):
    return bool(needle) and f" {needle} " in f" {hay} "


def matches(cand, hint, duration):
    """Strict: the candidate's title and one of its artists appear in what the link says, the lengths agree, and a
    remix/live/... candidate only matches a link that says so too."""
    hay = hint["haystack"]
    versions = OTHER_VERSION.findall(norm(" ".join(BRACKETS.findall(cand.get("title") or ""))))
    return (cand.get("duration") is not None and abs(cand["duration"] - duration) <= max(3, duration * 0.02)
            and contains(hay, song_title(cand.get("title")))
            and any(contains(hay, norm(a)) for a in cand.get("artists") or [])
            and all(contains(hay, v) for v in versions))


def hint(title, artist="", uploader="", extra="", **own):
    """What the source says. 'Artist - Song (Official Video)' titles are split; the uploader stands in for a missing
    artist. own: fields the source itself has (album, year, genres, cover), used when no database matches."""
    cleaned = re.sub(r"\s+", " ", BRACKETS.sub(" ", title or "").split("|")[0]).strip(" -–—")
    parts = SEPARATOR.split(cleaned, maxsplit=1)
    if not artist and len(parts) == 2:
        artist, cleaned = parts
    # searched without featured artists ("Song ft. X" finds "Song (feat. X)"); the haystack keeps them
    artist, cleaned = FEAT.sub("", artist).strip(" ,&"), FEAT.sub("", cleaned).strip(" ,&")
    artist = artist or uploader
    return {"title": cleaned, "artist": artist, "query": f"{artist} {cleaned}".strip(),
            "haystack": norm(" ".join([title or "", artist, uploader, extra or ""])), **own}


def hint_from_info(info):
    """From a yt-dlp result. Sites like SoundCloud or YouTube Music fill track/artists; most YouTube videos don't."""
    return hint(info.get("track") or info.get("title") or "", ", ".join(info.get("artists") or []),
                CHANNEL_JUNK.sub("", info.get("uploader") or info.get("channel") or ""), info.get("title"),
                album=info.get("album"), year=info.get("release_year"), genres=info.get("genres") or [],
                cover=info.get("thumbnail"))


def hint_from_telegram(media):
    """From a file sent in Telegram: its title/performer tags, else its file name. None for voice notes."""
    title = getattr(media, "title", None)
    if not title:
        name = re.sub(r"\.\w{2,4}$", "", getattr(media, "file_name", None) or "")
        title = re.sub(r"^\d{1,3}[\s._-]+", "", name.replace("_", " "))  # "01. Artist - Song" -> "Artist - Song"
    return hint(title, getattr(media, "performer", None) or "") if title else None


async def mb_get(session, path, **params):
    global _mb_last
    for attempt in range(3):  # MusicBrainz often answers 503 "busy"
        async with _mb_lock:  # ponytail: one process-wide gap, enough for a few users
            await asyncio.sleep(_mb_last + MB_GAP * (1 + attempt) - time.monotonic())
            _mb_last = time.monotonic()
            async with session.get(f"https://musicbrainz.org/ws/2/{path}", params={**params, "fmt": "json"}) as r:
                if r.status == 200:
                    return await r.json()
                logging.warning("MusicBrainz answered %s for %s", r.status, path)
    return None


def phrase(text):
    """A Lucene phrase for the MusicBrainz query."""
    return '"' + re.sub(r'[\\"]', " ", text) + '"'


async def musicbrainz(session, h, duration):
    margin = max(3, duration * 0.02)
    q = f"recording:{phrase(h['title'])} AND dur:[{int((duration - margin) * 1000)} TO {int((duration + margin) * 1000)}]"
    if h["artist"]:
        q += f" AND artist:{phrase(h['artist'])}"
    found = await mb_get(session, "recording", query=q, limit=25)
    hits = [r for r in (found or {}).get("recordings", [])
            if r.get("length") and matches({"title": r["title"], "duration": r["length"] / 1000,
                                             "artists": [c["name"] for c in r.get("artist-credit", [])]}, h, duration)]
    if not hits:
        return None
    rec = min(hits, key=lambda r: r.get("first-release-date") or "9999")  # the original, not a compilation copy
    albums = sorted((rel.get("date") or "9999", rel["title"]) for rel in rec.get("releases", [])
                    if rel.get("release-group", {}).get("primary-type") == "Album"
                    and not rel["release-group"].get("secondary-types"))
    full = await mb_get(session, f"recording/{rec['id']}", inc="genres")
    genres = sorted((full or {}).get("genres", []), key=lambda g: -g["count"])
    return {"title": rec["title"], "artist": "".join(c["name"] + c.get("joinphrase", "") for c in rec["artist-credit"]),
            "album": albums[0][1] if albums else None, "year": (rec.get("first-release-date") or "")[:4] or None,
            "genres": [g["name"] for g in genres]}


async def deezer(session, h, duration):
    async with session.get("https://api.deezer.com/search", params={"q": h["query"]}) as r:
        data = (await r.json(content_type=None)).get("data", [])
    hit = next((t for t in data[:10] if matches({"title": t["title"], "artists": [t["artist"]["name"]],
                                                 "duration": t["duration"]}, h, duration)), None)
    if not hit:
        return None
    async with session.get(f"https://api.deezer.com/album/{hit['album']['id']}") as r:
        album = await r.json(content_type=None)
    return {"title": hit["title"], "artist": hit["artist"]["name"], "album": hit["album"]["title"],
            "year": (album.get("release_date") or "")[:4] or None,
            "genres": [g["name"] for g in album.get("genres", {}).get("data", [])], "cover": hit["album"].get("cover_xl")}


def _soundcloud_search(query):
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "ignoreerrors": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return [e for e in (ydl.extract_info(f"scsearch3:{query}", download=False) or {}).get("entries", []) if e]


async def soundcloud(session, h, duration):
    for e in await asyncio.to_thread(_soundcloud_search, h["query"]):
        title, artists = e.get("track") or e.get("title"), e.get("artists") or [e.get("uploader")]
        if matches({"title": title, "artists": artists, "duration": e.get("duration")}, h, duration):
            return {"title": title, "artist": ", ".join(a for a in artists if a), "year": e.get("release_year"),
                    "genres": e.get("genres") or [], "cover": e.get("thumbnail")}
    return None


SOURCES = {"MusicBrainz": musicbrainz, "Deezer": deezer, "SoundCloud": soundcloud}  # most trusted first


def merge(found, h):
    """Per field, the first source that has it. The link itself comes last."""
    mb, dz, sc = (found.get(k) or {} for k in ("MusicBrainz", "Deezer", "SoundCloud"))
    h = h or {}

    def first(key, *sources):
        return next((s[key] for s in sources if s.get(key)), None)

    year = first("year", mb, dz, sc, h)
    return {"title": first("title", mb, dz, sc, h), "artist": first("artist", mb, dz, sc, h),
            "album": first("album", mb, dz, h), "year": str(year) if year else None,
            "genre": " / ".join((first("genres", mb, dz, sc, h) or [])[:3]) or None,
            "cover_url": first("cover", dz, sc, h), "sources": [k for k, v in found.items() if v]}


async def lookup(h, duration, cover_path):
    """Merged song info for audio of this duration; the cover (if any) is saved as JPEG at cover_path."""
    found = {}
    if h and h["query"]:
        async with aiohttp.ClientSession(headers={"User-Agent": UA}, connector=aiohttp.TCPConnector(ssl=SSL),
                                         timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as session:
            results = await asyncio.gather(*(asyncio.wait_for(f(session, h, duration), TIMEOUT)
                                             for f in SOURCES.values()), return_exceptions=True)
        for name, result in zip(SOURCES, results):
            if isinstance(result, BaseException):
                logging.warning("%s lookup failed: %r", name, result)
            elif result:
                found[name] = result
    meta = merge(found, h)
    meta["cover"] = await save_cover(meta.pop("cover_url"), cover_path)
    return meta


async def save_cover(url, path):
    """Download an image and store it as JPEG (YouTube thumbnails are webp). None if anything fails."""
    if not url:
        return None
    try:
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=SSL),
                                         timeout=aiohttp.ClientTimeout(total=TIMEOUT)) as s, s.get(url) as r:
            r.raise_for_status()
            data = await r.read()
        await asyncio.to_thread(jpeg, data, path, 1000)
        return str(path)
    except Exception as e:
        logging.warning("cover download failed: %r", e)
        return None


def jpeg(src, dst, size):
    """Image (bytes or a path) -> JPEG at dst, at most size×size."""
    data, inp = (src, "-") if isinstance(src, bytes) else (None, str(src))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", inp, "-frames:v", "1", "-q:v", "3", "-vf",
                    f"scale={size}:{size}:force_original_aspect_ratio=decrease", str(dst)],
                   input=data, check=True, capture_output=True)


def display(meta):
    """'Artist - Title', or whatever part is known."""
    return " - ".join(x for x in (meta.get("artist"), meta.get("title")) if x) or None
