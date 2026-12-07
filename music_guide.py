"""
Music Guide - a visual guide to the music in your folders (a sister app to Movie Guide).

Album covers, artist photos and bios, synced lyrics, your own playlists and pins,
a built-in player (with gapless-style preloading) and "Open in VLC".

Online data (all free, no keys):
  MusicBrainz + Cover Art Archive   album covers, release info, artist links
  Wikipedia / Wikidata              artist photos and bios, album write-ups
  LRCLIB                            synced lyrics (a .lrc file next to the song wins)

Run:   pythonw music_guide.py      (or double-click "Music Guide.bat")
Needs: pip install pywebview mutagen pillow   (the .bat installs them on first run)
"""

import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_NAME = "Music Guide"
VERSION = "3.3.0"
FROZEN = getattr(sys, "frozen", False)
HERE = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
BUNDLE = Path(getattr(sys, "_MEIPASS", HERE))
# the tag reader (mutagen) comes with Music Guide too, so song names, albums and lengths are read whichever Python runs it
for _whl in sorted((HERE / "vendor").glob("*.whl")):
    sys.path.append(str(_whl))
UI_FILE = BUNDLE / "music_ui.html"

_base = os.environ.get("APPDATA") or str(Path.home() / ".config")
DATA_DIR = Path(os.environ.get("MUSICGUIDE_DATA", Path(_base) / "MusicGuide"))
ART_DIR = DATA_DIR / "art"
PL_ART_DIR = DATA_DIR / "playlist pictures"     # your own picture for a playlist: pl_<playlist id>.jpg
LYRICS_DIR = DATA_DIR / "lyrics"
CONFIG_FILE = DATA_DIR / "config.json"
LIB_FILE = DATA_DIR / "library.json"
USER_FILE = DATA_DIR / "user.json"
INFO_FILE = DATA_DIR / "online.json"
CUSTOM_ART_DIR = HERE / "custom covers"          # custom covers\<album id>.jpg beats everything
PORT = int(os.environ.get("MUSICGUIDE_PORT", 48721))
BACKGROUND = "--background" in sys.argv or "--server" in sys.argv   # no window: just keeps serving the phone
PHONE_UI = BUNDLE / "phone_ui.html"
PHONE_DIR = next((d for d in (HERE / "phone", BUNDLE / "phone") if (d / "MusicGuide.apk").exists()), HERE / "phone")
PAIRS = {}                                      # phones asking to connect: id -> {device, secret, state, token, at}
PAIR_LOCK = threading.Lock()

UA = {"User-Agent": f"MusicGuide/{VERSION} ( https://github.com/AAmbrose123 )"}
LIB_VERSION = 2          # bump to re-read every file's tags once (2: singles vs albums)
ART_VERSION = 3          # bump to look for every missing album cover again (2: Deezer + iTunes)
PHOTO_VERSION = 3        # bump to look every artist photo up again (3: Spotify photos, checked matches)
MB = "https://musicbrainz.org/ws/2/"
CAA = "https://coverartarchive.org/"
LRCLIB = "https://lrclib.net/api/"

AUDIO_EXT = {".mp3", ".flac", ".m4a", ".m4b", ".aac", ".mp4", ".ogg", ".oga", ".opus", ".wav", ".wma",
             ".aif", ".aiff", ".aifc", ".ape", ".wv", ".mpc", ".alac", ".dsf", ".dff", ".webm", ".weba", ".mka"}
# what the app window (Edge WebView2 / Chromium) plays by itself; everything else goes through ffmpeg or VLC
PLAYABLE = {".mp3", ".flac", ".m4a", ".m4b", ".aac", ".mp4", ".ogg", ".oga", ".opus", ".wav", ".webm", ".weba"}
PHONE_PLAYS = {".mp3", ".flac", ".m4a", ".mp4", ".aac", ".ogg", ".oga", ".opus", ".wav"}
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")
COVER_WORDS = ("cover", "folder", "front", "album", "albumart", "albumartlarge", "albumartsmall", "art", "artwork")
SKIP_DIRS = {"$recycle.bin", "system volume information", "@eadir", "#recycle", ".trash", ".trashes",
             "#snapshot", ".@__thumb", "lost+found"}
DISC_DIR_RE = re.compile(r"(?i)^(cd|dis[ck]|dvd|side)[ ._-]*\d+\b")
FEAT_RE = re.compile(r"(?i)\s*[\(\[]?\s*\b(feat\.?|ft\.?|featuring|with)\s+.*$")
TRACKNO_RE = re.compile(r"^\s*(?:\d{1,2}[-.])?(\d{1,3})\s*[-._)\]]*\s+")
VARIOUS = "Various Artists"
MIME = {".mp3": "audio/mpeg", ".flac": "audio/flac", ".m4a": "audio/mp4", ".m4b": "audio/mp4", ".mp4": "audio/mp4",
        ".aac": "audio/aac", ".ogg": "audio/ogg", ".oga": "audio/ogg", ".opus": "audio/ogg", ".wav": "audio/wav",
        ".webm": "audio/webm", ".weba": "audio/webm"}


# --------------------------------------------------------------------------- small helpers

def _setup_tls():
    """Trust Windows' certificates plus certifi's list (same fix as Movie Guide)."""
    try:
        ctx = ssl.create_default_context()
        try:
            import certifi
            ctx.load_verify_locations(certifi.where())
        except Exception:
            pass
        urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx)))
    except Exception:
        pass


_setup_tls()


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def hid(s):
    return hashlib.sha1(s.encode("utf-8", "replace")).hexdigest()[:12]


def norm(s):
    s = (s or "").lower().strip()
    s = re.sub(r"^the\s+", "", s)
    s = s.replace("&", "and")
    return re.sub(r"[^0-9a-z\u00c0-\uffff]+", "", s)


def artist_key(name):
    return norm(FEAT_RE.sub("", name or "")) or norm(name)


def pkey(p):
    return os.path.normcase(os.path.normpath(p))


def under(path, root):
    r = pkey(root).rstrip("\\/")
    p = pkey(path)
    return p == r or p.startswith(r + os.sep)


def first(v):
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    if hasattr(v, "value"):
        v = v.value
    return str(v).strip().strip("\x00")


def to_int(s):
    m = re.match(r"\s*(\d+)", str(s or ""))
    return int(m.group(1)) if m else 0


def to_year(s):
    m = re.search(r"(1[89]\d\d|20\d\d)", str(s or ""))
    return int(m.group(1)) if m else 0


def similar(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return min(len(a), len(b)) / max(len(a), len(b)) * 0.95 + 0.05
    import difflib
    return difflib.SequenceMatcher(None, a, b).ratio()


def http_get(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers=dict(UA, **(headers or {})))
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_json(url, timeout=15):
    if "api.deezer.com" in url:
        for attempt in range(4):
            DEEZER_RATE.wait()
            js = json.loads(http_get(url, {"Accept": "application/json"}, timeout).decode("utf-8", "replace"))
            if isinstance(js, dict) and (js.get("error") or {}).get("code") == 4:      # over Deezer's limit
                time.sleep(1.5 + attempt)
                continue
            return js
        return {}
    return json.loads(http_get(url, {"Accept": "application/json"}, timeout).decode("utf-8", "replace"))


class RateLimit:
    """At most `n` calls in any `per` seconds (shared by every thread)."""

    def __init__(self, n, per):
        self.n, self.per, self.times, self.lock = n, per, deque(), threading.Lock()

    def wait(self):
        while True:
            with self.lock:
                now = time.time()
                while self.times and now - self.times[0] > self.per:
                    self.times.popleft()
                if len(self.times) < self.n:
                    self.times.append(now)
                    return
                d = self.per - (now - self.times[0]) + 0.01
            time.sleep(max(0.01, d))


DEEZER_RATE = RateLimit(45, 5.0)        # Deezer allows 50 requests per 5 seconds


class Pacer:
    """MusicBrainz allows about one request a second."""

    def __init__(self, gap):
        self.gap, self.last, self.lock = gap, 0.0, threading.Lock()

    def wait(self):
        with self.lock:
            d = self.last + self.gap - time.time()
            if d > 0:
                time.sleep(d)
            self.last = time.time()


MB_PACE = Pacer(1.1)
ITUNES_PACE = Pacer(3.2)                                # iTunes allows about 20 searches a minute


ODD_VERSION = re.compile(r"(?i)\b(remix|rmx|mix|live|acoustic|karaoke|instrumental|tribute|cover|sped up|slowed|"
                         r"reverb|lullaby|piano|cover|version|edit|demo|8-bit|in the style of)\b")


def release_rank(want, song, release):
    """Prefer the original release of a song over remixes, live takes, karaoke and tributes."""
    odd_ok = bool(ODD_VERSION.search(want or ""))
    r = 0.0
    if not odd_ok:
        if ODD_VERSION.search(song or ""):
            r -= 3
        if ODD_VERSION.search(release or ""):
            r -= 2
    r += similar(clean_title(want), clean_title(release))          # the single named after the song
    if norm(want) == norm(release):
        r += 1
    return r


def clean_title(t):
    """Album / song title without edition extras: "Abbey Road (2019 Mix) [Deluxe]" -> "Abbey Road"."""
    t = t or ""
    t = re.sub(r"(?i)\s*[\(\[][^\)\]]*(deluxe|edition|remaster|expanded|anniversary|bonus|explicit|clean|version|"
               r"mix\b|mono|stereo|disc|cd\s*\d|reissue|special|collector|super|live at|flac|mp3|kbps|web|\d{4})[^\)\]]*[\)\]]", "", t)
    t = re.sub(r"(?i)\s*-\s*(single|ep|deluxe.*|remaster.*|\d{4} remaster.*)$", "", t)
    t = re.sub(r"(?i)\s*\b(cd|disc)\s*\d+$", "", t)
    t = re.sub(r"(?i)\s+((\d+(st|nd|rd|th)\s+)?anniversary|deluxe|expanded|special|super deluxe|collector'?s)( edition)?$", "", t)
    t = re.sub(r"(?i)\s+(remastered|remaster)( \d{4})?$", "", t)
    return t.strip() or (t if t else "")


def mb(path, params=None):
    MB_PACE.wait()
    q = dict(params or {}, fmt="json")
    for attempt in range(3):
        try:
            return http_json(MB + path + "?" + urllib.parse.urlencode(q))
        except urllib.error.HTTPError as e:
            if e.code in (503, 429) and attempt < 2:
                time.sleep(2 + attempt * 2)
                MB_PACE.wait()
                continue
            raise


def lucene(s):
    return re.sub(r'([+\-!(){}\[\]^"~*?:\\/]|&&|\|\|)', r"\\\1", s or "")


# --------------------------------------------------------------------------- tags & covers

def _tag(tags, *keys):
    if not tags:
        return ""
    for k in keys:
        try:
            v = tags.get(k)
        except Exception:
            v = None
        if v is None and hasattr(tags, "keys"):
            try:
                low = {str(x).lower(): x for x in tags.keys()}
                if k.lower() in low:
                    v = tags.get(low[k.lower()])
            except Exception:
                v = None
        s = first(v)
        if s:
            return s
    return ""


def read_tags(path):
    """Title / artist / album ... from the file's tags (mutagen). Missing fields are filled from the path later."""
    out = {}
    try:
        import mutagen
        f = mutagen.File(path, easy=True)
    except Exception:
        f = None
    if f is None:
        return out
    t = f.tags
    out["t"] = _tag(t, "title", "Title", "TITLE")
    out["a"] = _tag(t, "artist", "Artist", "Author", "ARTIST")
    out["aa"] = _tag(t, "albumartist", "Album Artist", "WM/AlbumArtist", "ALBUMARTIST", "album artist")
    out["al"] = _tag(t, "album", "Album", "WM/AlbumTitle", "ALBUM")
    out["n"] = to_int(_tag(t, "tracknumber", "Track", "WM/TrackNumber", "TRACKNUMBER"))
    out["d"] = to_int(_tag(t, "discnumber", "Disc", "WM/PartOfSet", "DISCNUMBER"))
    out["y"] = to_year(_tag(t, "date", "originaldate", "Year", "WM/Year", "WM/OriginalReleaseYear", "DATE"))
    out["g"] = _tag(t, "genre", "Genre", "WM/Genre", "GENRE")
    out["rt"] = _tag(t, "releasetype", "RELEASETYPE", "MusicBrainz Album Type", "MUSICBRAINZ_ALBUMTYPE",
                     "----:com.apple.iTunes:MusicBrainz Album Type", "WM/MusicBrainz Album Type").lower()
    info = getattr(f, "info", None)
    out["du"] = round(float(getattr(info, "length", 0) or 0), 2)
    codec = str(getattr(info, "codec", "") or "").lower()
    if "alac" in codec:
        out["x"] = 1                                     # Apple Lossless in .m4a: the app window can't play it
    return {k: v for k, v in out.items() if v not in ("", 0, None)}


def fill_from_path(rec, path, root):
    """Fill gaps from a Music\\Artist\\Album\\01 - Title.ext layout."""
    stem = Path(path).stem
    if not rec.get("al"):
        rec["alx"] = 1                                   # album name not in the tags
        if not rec.get("n") and not TRACKNO_RE.match(stem):
            rec["loose"] = 1                             # an unnumbered, album-less song: treat it as a single
    d = Path(path).parent
    if DISC_DIR_RE.match(d.name) and d.parent != d:
        if not rec.get("d"):
            rec["d"] = to_int(re.sub(r"\D+", " ", d.name))
        d = d.parent
    if not rec.get("n"):
        m = TRACKNO_RE.match(stem)
        if m:
            rec["n"] = int(m.group(1))
    if not rec.get("t"):
        t = TRACKNO_RE.sub("", stem).strip() or stem
        if " - " in t and not rec.get("a"):
            a, t = t.split(" - ", 1)
            rec["a"] = a.strip()
        rec["t"] = t.replace("_", " ").strip()
    at_root = pkey(str(d)) == pkey(root)
    if not rec.get("al") and not at_root:
        al = d.name
        al = re.sub(r"\s*[\[(](19|20)\d\d[\])]\s*", " ", al)
        al = re.sub(r"(?i)\s*[\[(](flac|mp3|320|v0|web|cd|24bit|16bit|lossless)[^\])]*[\])]", "", al).strip()
        if " - " in al:
            a, rest = al.split(" - ", 1)
            if not rec.get("a") and not rec.get("aa"):
                rec["aa"] = a.strip()
            al = rest
        rec["al"] = re.sub(r"^(19|20)\d\d\s*[-.]\s*", "", al).strip() or d.name
        if not rec.get("y"):
            y = to_year(d.name)
            if y:
                rec["y"] = y
    if not rec.get("a") and not rec.get("aa") and not at_root and pkey(str(d.parent)) != pkey(root) and d.parent != d:
        rec["aa"] = d.parent.name
    if not rec.get("a"):
        rec["a"] = rec.get("aa") or "Unknown Artist"
    if not rec.get("al"):
        rec["al"] = "Singles" if at_root else d.name


def embedded_art(path):
    """Picture bytes stored inside an audio file, or None."""
    try:
        import mutagen
        f = mutagen.File(path)
    except Exception:
        return None
    if f is None:
        return None
    pics = getattr(f, "pictures", None)                   # FLAC
    if pics:
        front = [p for p in pics if getattr(p, "type", 0) == 3]
        return (front or pics)[0].data
    tags = f.tags
    if not tags:
        return None
    try:
        if hasattr(tags, "getall"):                      # ID3 (mp3, wav, aiff)
            ap = tags.getall("APIC")
            if ap:
                front = [p for p in ap if getattr(p, "type", 0) == 3]
                return (front or ap)[0].data
    except Exception:
        pass
    try:
        covr = tags.get("covr")                          # MP4 / m4a
        if covr:
            return bytes(covr[0])
    except Exception:
        pass
    try:
        b64 = tags.get("metadata_block_picture")         # Ogg / Opus
        if b64:
            from mutagen.flac import Picture
            return Picture(base64.b64decode(b64[0])).data
    except Exception:
        pass
    try:
        for k in tags.keys():                            # APEv2: "Cover Art (Front)" = name \0 data
            if str(k).lower().startswith("cover art"):
                v = tags[k].value
                return v.split(b"\x00", 1)[1] if b"\x00" in v else v
    except Exception:
        pass
    try:
        pic = tags.get("WM/Picture")                     # WMA
        if pic:
            raw = pic[0].value
            i = 5
            for _ in range(2):                           # skip mime and description (UTF-16, null-terminated)
                while raw[i:i + 2] != b"\x00\x00":
                    i += 2
                i += 2
            return raw[i:]
    except Exception:
        pass
    return None


def image_kind(b):
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    if b[:3] == b"GIF":
        return "image/gif"
    if b[:2] == b"BM":
        return "image/bmp"
    return None


def thumb(src, size):
    """Smaller JPEG of an art file (cached); the original when Pillow isn't there."""
    if not size:
        return src
    dest = ART_DIR / f"t{size}" / src.name
    try:
        if dest.exists() and dest.stat().st_mtime >= src.stat().st_mtime:
            return dest
        from PIL import Image
        with Image.open(src) as im:
            im = im.convert("RGB")
            im.thumbnail((size, size), Image.LANCZOS)
            dest.parent.mkdir(parents=True, exist_ok=True)
            im.save(dest, "JPEG", quality=86)
        return dest
    except Exception:
        return src


def find_ffmpeg():
    if getattr(find_ffmpeg, "hit", None) and os.path.isfile(find_ffmpeg.hit):
        return find_ffmpeg.hit
    cands = [HERE / "ffmpeg.exe", DATA_DIR / "ffmpeg" / "ffmpeg.exe", Path(_base) / "MovieGuide" / "ffmpeg" / "ffmpeg.exe",
             Path(r"C:\ffmpeg\bin\ffmpeg.exe")]
    w = shutil.which("ffmpeg")
    if w:
        cands.append(Path(w))
    for c in cands:
        if c.is_file():
            find_ffmpeg.hit = str(c)
            return find_ffmpeg.hit
    try:                                         # the copy that comes with Music Guide (imageio-ffmpeg)
        import imageio_ffmpeg
        c = imageio_ffmpeg.get_ffmpeg_exe()
        if c and os.path.isfile(c):
            find_ffmpeg.hit = c
            return c
    except Exception:
        pass
    return None


def log_line(msg):
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with open(DATA_DIR / "phone.log", "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg + "\n")
    except OSError:
        pass


def ensure_ffmpeg():
    """The phone needs the converter to skip around in songs: if it's missing, fetch it (the same ffmpeg build that
    the imageio-ffmpeg package ships, straight from PyPI) into Music Guide's own folder. No installer, no pip."""
    if find_ffmpeg() or os.name != "nt":
        return
    import zipfile, io
    dest = DATA_DIR / "ffmpeg" / "ffmpeg.exe"
    for attempt in range(3):
        try:
            meta = json.loads(http_get("https://pypi.org/pypi/imageio-ffmpeg/json", timeout=20))
            url = next(f["url"] for f in meta["urls"] if f["filename"].endswith("win_amd64.whl"))
            data = http_get(url, timeout=300)
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                exe = next(n for n in z.namelist() if n.startswith("imageio_ffmpeg/binaries/ffmpeg") and n.endswith(".exe"))
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_suffix(".part")
                tmp.write_bytes(z.read(exe))
                os.replace(tmp, dest)
            find_ffmpeg.hit = None
            if find_ffmpeg():
                log_line("Audio converter ready: " + str(dest))
                return
        except Exception as e:
            log_line(f"Couldn't get the audio converter (try {attempt + 1}): {e}")
        time.sleep(60)


def find_vlc():
    if os.name != "nt":
        return shutil.which("vlc")
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for key in (r"SOFTWARE\VideoLAN\VLC", r"SOFTWARE\WOW6432Node\VideoLAN\VLC"):
                try:
                    with winreg.OpenKey(hive, key) as k:
                        for name in (None, "InstallDir"):
                            try:
                                v = winreg.QueryValueEx(k, name)[0]
                            except OSError:
                                continue
                            p = Path(v) if str(v).lower().endswith(".exe") else Path(v) / "vlc.exe"
                            if p.exists():
                                return str(p)
                except OSError:
                    pass
    except ImportError:
        pass
    for b in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"), os.environ.get("LOCALAPPDATA")):
        if b:
            p = Path(b) / "VideoLAN" / "VLC" / "vlc.exe"
            if p.exists():
                return str(p)
    return shutil.which("vlc")


NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def release_kind(recs, override=None):
    """"album", "ep" or "single". Your own choice wins, then the release-type tag, then Spotify's rule:
    1-3 songs under 30 min is a single, up to 6 songs under 30 min is an EP, anything else is an album."""
    if override in ("album", "single", "ep"):
        return override
    tags = Counter(r.get("rt", "").split("/")[0].split(";")[0].strip() for _, r in recs if r.get("rt"))
    if tags:
        t = tags.most_common(1)[0][0]
        if t in ("single", "ep"):
            return t
        if t in ("album", "compilation", "soundtrack", "live", "mixtape/street", "mixtape"):
            return "album"
    n = len(recs)
    total = sum(r.get("du", 0) for _, r in recs)
    longest = max((r.get("du", 0) for _, r in recs), default=0)
    if total and total >= 30 * 60:
        return "album"
    if n <= 3:
        return "ep" if longest >= 10 * 60 else "single"
    if n <= 6:
        return "ep"
    return "album"


# --------------------------------------------------------------------------- the library

class Library:
    def __init__(self, app):
        self.app = app
        self.lock = threading.RLock()
        c = load_json(LIB_FILE, {})
        for rec in c.get("files", {}).values():
            if c.get("v") != LIB_VERSION or not rec.get("du"):
                rec["s"] = -1                            # older cache, or no song length yet: read the tags again
        self.files = c.get("files", {})          # path -> tag record (+ s size, m mtime)
        self.dirimgs = c.get("dirimgs", {})      # folder -> image file names in it (for covers)
        self.last = c.get("last", 0)
        self.status = {"scanning": False, "phase": "", "found": 0, "read": 0, "toread": 0,
                       "offline": [], "error": "", "last": self.last}
        self.rev = int(time.time() * 1000)        # never repeats after a restart, so phones always notice a changed library
        self.view = None
        self.payload = None
        self.build()

    def save(self):
        with self.lock:
            data = {"v": LIB_VERSION, "files": dict(self.files), "dirimgs": dict(self.dirimgs), "last": self.last}
        save_json(LIB_FILE, data)

    # ---- scanning
    def scan(self, roots=None):
        with self.lock:
            if self.status["scanning"]:
                return False
            self.status.update(scanning=True, phase="Looking for music", found=0, read=0, toread=0, error="")
        threading.Thread(target=self._scan, args=(roots,), daemon=True).start()
        return True

    def _walk(self, root, seen, imgs):
        stack = [root]
        while stack:
            d = stack.pop()
            try:
                it = list(os.scandir(d))
            except OSError:
                continue
            pics = []
            for e in it:
                name = e.name
                try:
                    if e.is_dir(follow_symlinks=False):
                        if name.lower() not in SKIP_DIRS and not name.startswith("."):
                            stack.append(e.path)
                        continue
                except OSError:
                    continue
                low = name.lower()
                ext = os.path.splitext(low)[1]
                if ext in AUDIO_EXT and not low.startswith("._"):
                    try:
                        st = e.stat()
                    except OSError:
                        continue
                    seen[e.path] = (st.st_size, int(st.st_mtime))
                    self.status["found"] += 1
                elif ext in IMAGE_EXT:
                    pics.append(name)
            if pics:
                imgs[d] = pics

    def _scan(self, roots):
        try:
            cfg_roots = [l["path"] for l in self.app.config.get("libraries", [])]
            roots = roots or cfg_roots
            seen, imgs, offline = {}, {}, []
            for r in roots:
                if not os.path.isdir(r):
                    offline.append(r)
                    continue
                self.status["phase"] = f"Looking in {r}"
                self._walk(r, seen, imgs)
            online_roots = [r for r in roots if r not in offline]
            with self.lock:
                old = self.files
                keep = {}
                for p, rec in old.items():
                    if not any(under(p, r) for r in cfg_roots):
                        continue                              # folder was removed from the app
                    if any(under(p, r) for r in online_roots) and p not in seen:
                        continue                              # file is gone
                    keep[p] = rec
                todo = [p for p, (s, m) in seen.items()
                        if not (p in keep and keep[p].get("s") == s and keep[p].get("m") == m)]
                for d in list(self.dirimgs):
                    if any(under(d, r) for r in online_roots) or not any(under(d, r) for r in cfg_roots):
                        self.dirimgs.pop(d, None)
                self.dirimgs.update(imgs)
                self.files = keep
            self.status.update(phase="Reading tags", toread=len(todo), read=0, offline=offline)

            def one(p):
                root = next((r for r in roots if under(p, r)), os.path.dirname(p))
                rec = read_tags(p)
                fill_from_path(rec, p, root)
                rec["s"], rec["m"] = seen[p]
                return p, rec

            done = 0
            with ThreadPoolExecutor(16) as pool:
                for p, rec in pool.map(one, todo):
                    with self.lock:
                        self.files[p] = rec
                    done += 1
                    self.status["read"] = done
                    if done % 400 == 0:
                        self.build()
                        self.save()
            self.last = time.time()
            self.status["last"] = self.last
            self.build()
            self.save()
            self.app.info.queue_missing_art()
        except Exception as e:
            self.status["error"] = str(e)
        finally:
            self.status.update(scanning=False, phase="")

    # ---- grouping into albums and artists
    def build(self):
        with self.lock:
            files = dict(self.files)
        roots = [l["path"] for l in self.app.config.get("libraries", [])]
        kinds = self.app.user.get("kinds", {}) if hasattr(self.app, "user") else {}
        groups = {}
        for p, r in files.items():
            d = os.path.dirname(p)
            if DISC_DIR_RE.match(os.path.basename(d)):
                d = os.path.dirname(d)
            key = pkey(p) + "|loose" if r.get("loose") else pkey(d) + "|" + norm(r.get("al"))
            groups.setdefault(key, []).append(p)
        tracks, albums, artists = {}, {}, {}

        def art_entry(name):
            k = artist_key(name)
            if not k:
                return None
            a = artists.get(k)
            if not a:
                a = artists[k] = {"id": hid("ar|" + k), "names": Counter(), "albums": [], "tracks": [], "genres": Counter()}
            a["names"][name] += 1
            return a

        for key, paths in groups.items():
            recs = [(p, files[p]) for p in paths]
            recs.sort(key=lambda x: (x[1].get("d", 0), x[1].get("n", 0), os.path.basename(x[0]).lower()))
            aid = hid("al|" + key)
            loose = key.endswith("|loose")
            title = recs[0][1].get("t", "") if loose else Counter(r.get("al", "") for _, r in recs).most_common(1)[0][0]
            aas = Counter(r["aa"] for _, r in recs if r.get("aa"))
            tas = Counter(artist_key(r.get("a")) for _, r in recs)
            if aas:
                aartist = aas.most_common(1)[0][0]
            elif len(tas) == 1 or tas.most_common(1)[0][1] >= len(recs) * 0.7:
                main = tas.most_common(1)[0][0]
                aartist = Counter(FEAT_RE.sub("", r.get("a", "")) or r.get("a", "")
                                  for _, r in recs if artist_key(r.get("a")) == main).most_common(1)[0][0]
            else:
                aartist = VARIOUS
            years = [r["y"] for _, r in recs if r.get("y")]
            genres = Counter(r["g"] for _, r in recs if r.get("g"))
            d = os.path.dirname(recs[0][0])
            if DISC_DIR_RE.match(os.path.basename(d)):
                d = os.path.dirname(d)
            root_i = next((i for i, rt in enumerate(roots) if under(d, rt)), -1)
            ids = []
            for p, r in recs:
                tid = hid("tr|" + pkey(p))
                ids.append(tid)
                tracks[tid] = {"id": tid, "t": r.get("t", ""), "a": r.get("a", ""), "al": aid, "n": r.get("n", 0),
                               "d": r.get("d", 0), "du": r.get("du", 0), "y": r.get("y", 0), "g": r.get("g", ""),
                               "m": r.get("m", 0), "p": p, "r": root_i}
                ext = os.path.splitext(p)[1].lower()
                if r.get("x") or ext not in PLAYABLE:
                    tracks[tid]["x"] = 1
            album = {"id": aid, "t": title, "a": aartist, "k": release_kind(recs, kinds.get(aid)), "y": min(years) if years else 0,
                     "g": genres.most_common(1)[0][0] if genres else "", "tracks": ids, "dir": d, "r": root_i,
                     "du": round(sum(r.get("du", 0) for _, r in recs)), "m": max(r.get("m", 0) for _, r in recs),
                     "discs": len({r.get("d", 0) for _, r in recs if r.get("d")})}
            if aartist != VARIOUS:
                a = art_entry(aartist)
                if a:
                    a["albums"].append(aid)
                    album["aid"] = a["id"]
                    for g, c in genres.items():
                        a["genres"][g] += c
            albums[aid] = album
            for tid in ids:
                t = tracks[tid]
                a = art_entry(FEAT_RE.sub("", t["a"]) or t["a"])
                if a:
                    a["tracks"].append(tid)
                    t["aid"] = a["id"]
        arts = {}
        for k, a in artists.items():
            arts[a["id"]] = {"id": a["id"], "name": a["names"].most_common(1)[0][0], "albums": a["albums"],
                             "tracks": a["tracks"], "g": a["genres"].most_common(1)[0][0] if a["genres"] else "",
                             "key": k}
        with self.lock:
            self.view = {"tracks": tracks, "albums": albums, "artists": arts}
            self.rev += 1
            self.payload = None

    def get_payload(self):
        with self.lock:
            if self.payload is None:
                v = self.view
                data = {"rev": self.rev,
                        "tracks": list(v["tracks"].values()),
                        "albums": [{k: x for k, x in a.items() if k != "dir"} for a in v["albums"].values()],
                        "artists": [{k: x for k, x in a.items() if k != "key"} for a in v["artists"].values()]}
                raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self.payload = (raw, gzip.compress(raw, 5))
            return self.payload

    def track(self, tid):
        with self.lock:
            return self.view["tracks"].get(tid)

    def album(self, aid):
        with self.lock:
            return self.view["albums"].get(aid)

    def artist(self, aid):
        with self.lock:
            return self.view["artists"].get(aid)


# --------------------------------------------------------------------------- covers, photos, bios, lyrics

class Online:
    def __init__(self, app):
        self.app = app
        self.cache = load_json(INFO_FILE, {"album": {}, "artist": {}})
        self.cache.setdefault("album", {})
        self.cache.setdefault("artist", {})
        # covers are looked up in three passes that run side by side: Deezer (fast, several at once),
        # then iTunes / Apple Music, then Cover Art Archive; artist photos share the MusicBrainz worker
        self.qs = {"deezer": deque(), "itunes": deque(), "caa": deque(), "artist": deque()}
        self.pending = set()
        self.busy = 0
        self.cv = threading.Condition()
        self.rev = 0
        self.dirty = 0
        self.slock = threading.Lock()
        self.locks = {}
        for _ in range(16):          # reading folder/embedded art over the network is the slow part: do lots at once
            threading.Thread(target=self._worker, args=(("deezer",),), daemon=True).start()
        threading.Thread(target=self._worker, args=(("itunes",),), daemon=True).start()
        threading.Thread(target=self._worker, args=(("artist", "caa"),), daemon=True).start()

    def enabled(self):
        return self.app.config.get("online", True)

    def save(self):
        with self.slock:
            save_json(INFO_FILE, self.cache)
            self.dirty = 0

    def _lock(self, key):
        with self.slock:
            return self.locks.setdefault(key, threading.Lock())

    def _fresh_miss(self, rec, days=14):
        return rec is not None and rec.get("miss") and time.time() - rec.get("at", 0) < days * 86400

    # ---- queues (grids ask for art; background workers fetch it)
    def queued(self):
        with self.cv:
            return len(self.pending)

    def want(self, kind, oid, front=True):
        if not self.enabled():
            return
        lane = "artist" if kind == "artist" else "deezer"
        with self.cv:
            k = (kind, oid)
            if k in self.pending:
                if front:
                    for q in self.qs.values():
                        if k in q:
                            q.remove(k)
                            q.appendleft(k)
                            break
                return
            self.pending.add(k)
            (self.qs[lane].appendleft if front else self.qs[lane].append)(k)
            self.cv.notify_all()

    def queue_missing_art(self):
        lib = self.app.lib
        with lib.lock:
            albums = list(lib.view["albums"].values())
        for a in albums:
            if not self._have_art(a["id"]) and not self._album_done(self.cache["album"].get(a["id"])):
                self.want("album", a["id"], front=False)

    def _have_art(self, aid):
        return (ART_DIR / f"al_{aid}.img").exists() or any((CUSTOM_ART_DIR / f"{aid}{e}").exists() for e in (".jpg", ".png", ".webp"))

    def _worker(self, lanes):
        nxt = {"deezer": "itunes", "itunes": "caa", "caa": None}
        while True:
            with self.cv:
                while not any(self.qs[l] for l in lanes):
                    self.cv.wait()
                lane = next(l for l in lanes if self.qs[l])
                kind, oid = self.qs[lane].popleft()
                self.busy += 1
            done = True
            try:
                if kind == "album":
                    a = self.app.lib.album(oid)
                    if a:
                        r = self.album_stage(a, lane)
                        if r is None and nxt[lane]:
                            with self.cv:
                                self.qs[nxt[lane]].append((kind, oid))
                                self.cv.notify_all()
                            done = False
                elif kind == "artist":
                    a = self.app.lib.artist(oid)
                    if a:
                        self.artist_info(a)
            except Exception:
                pass
            finally:
                with self.cv:
                    self.busy -= 1
                    if done:
                        self.pending.discard((kind, oid))
                if done:
                    self.rev += 1
                    self.dirty += 1
                    if self.dirty >= 15 or not self.pending:
                        self.save()

    # ---- album covers
    def cached_art(self, album):
        """Cover already on this PC (instant). If there isn't one, the search is queued at the front."""
        aid = album["id"]
        for ext in (".jpg", ".png", ".webp"):
            c = CUSTOM_ART_DIR / f"{aid}{ext}"
            if c.exists():
                return c
        dest = ART_DIR / f"al_{aid}.img"
        if dest.exists():
            return dest
        if not self._album_done(self.cache["album"].get(aid)):
            self.want("album", aid)
        return None

    def album_art_path(self, album, allow_online=True):
        """Path of the cover file for this album, finding/copying it on first use."""
        aid = album["id"]
        for ext in (".jpg", ".png", ".webp"):
            c = CUSTOM_ART_DIR / f"{aid}{ext}"
            if c.exists():
                return c
        dest = ART_DIR / f"al_{aid}.img"
        if dest.exists():
            return dest
        with self._lock("al" + aid):
            if dest.exists():
                return dest
            data = self._local_cover(album)
            if data and image_kind(data):
                ART_DIR.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
                return dest
        if allow_online and not self._album_done(self.cache["album"].get(aid)):
            self.want("album", aid)
        return None

    def _local_cover(self, album):
        d = album.get("dir", "")
        names = list(self.app.lib.dirimgs.get(d, []))
        for sub in self.app.lib.dirimgs:
            if os.path.dirname(sub) == d and DISC_DIR_RE.match(os.path.basename(sub)):
                names += [os.path.join(os.path.basename(sub), n) for n in self.app.lib.dirimgs[sub]]

        def score(n):
            stem = os.path.splitext(os.path.basename(n))[0].lower()
            s = 0
            for i, w in enumerate(COVER_WORDS):
                if stem == w or stem.startswith(w):
                    s = 100 - i
                    break
            if "back" in stem or "cd" == stem[:2] or "inlay" in stem or "tray" in stem:
                s -= 60
            if "small" in stem:
                s -= 20
            return s
        for n in sorted(names, key=score, reverse=True):
            try:
                with open(os.path.join(d, n), "rb") as f:
                    b = f.read()
                if image_kind(b) and len(b) > 1500:
                    return b
            except OSError:
                continue
        lib = self.app.lib
        for tid in album["tracks"][:3]:
            t = lib.track(tid)
            if t:
                b = embedded_art(t["p"])
                if b and image_kind(b):
                    return b
        return None

    def _mb_release_group(self, album):
        title, artist = album["t"], album["a"]
        q = f'releasegroup:"{lucene(title)}"'
        if artist and artist != VARIOUS:
            q += f' AND artist:"{lucene(artist)}"'
        js = mb("release-group/", {"query": q, "limit": "10"})
        best, bs = None, 0
        for rg in js.get("release-groups", []):
            s = similar(title, rg.get("title")) * 100
            cred = " ".join(c.get("name", "") + c.get("joinphrase", "") for c in rg.get("artist-credit", []))
            if artist and artist != VARIOUS:
                s += similar(artist, cred) * 40
            elif "various" in cred.lower():
                s += 30
            s += {"Album": 15, "EP": 8, "Single": 4}.get(rg.get("primary-type"), 0)
            s += rg.get("score", 0) / 10
            if album.get("y") and to_year(rg.get("first-release-date")) == album["y"]:
                s += 10
            if s > bs:
                best, bs = rg, s
        if best and bs >= 120:
            return best
        return None

    def _album_done(self, rec):
        return bool(rec) and rec.get("av") == ART_VERSION and bool(rec.get("art") or self._fresh_miss(rec, 7))

    def _merge(self, aid, **kw):
        with self.slock:
            rec = dict(self.cache["album"].get(aid) or {})
            rec.update(kw)
            for k, v in list(kw.items()):
                if v is None:
                    rec.pop(k, None)
            self.cache["album"][aid] = rec
            return rec

    def album_stage(self, album, stage):
        """One pass of the cover search. True = found, False = given up, None = try the next source."""
        aid = album["id"]
        if self._have_art(aid):
            self._merge(aid, art=(self.cache["album"].get(aid) or {}).get("art") or "file", av=ART_VERSION, miss=None)
            return True
        if stage == "deezer":
            f = self.album_art_path(album, allow_online=False)                     # folder / embedded art
            if f:
                thumb(f, 300)
                self._merge(aid, art="file", av=ART_VERSION, miss=None)
                return True
        if not self.enabled():
            return False
        find = {"deezer": self._deezer_cover, "itunes": self._itunes_cover, "caa": self._caa_cover}[stage]
        extra = {}
        try:
            url = find(album, extra)
            if url:
                b = http_get(url, timeout=25)
                if image_kind(b) and len(b) > 3000:
                    ART_DIR.mkdir(parents=True, exist_ok=True)
                    (ART_DIR / f"al_{aid}.img").write_bytes(b)
                    thumb(ART_DIR / f"al_{aid}.img", 300)
                    self._merge(aid, art=stage, av=ART_VERSION, at=time.time(), miss=None, **extra)
                    return True
        except Exception:
            pass
        if extra:
            self._merge(aid, **extra)
        if stage == "caa":
            self._merge(aid, miss=1, av=ART_VERSION, at=time.time(), art=None)
            return False
        return None

    def album_online(self, album):
        """Run every pass now (used by "Find the cover online again")."""
        for stage in ("deezer", "itunes", "caa"):
            if self.album_stage(album, stage) is not None:
                break
        self.rev += 1
        return self.cache["album"].get(album["id"])

    @staticmethod
    def _who(album):
        a = album.get("a", "")
        return "" if a in (VARIOUS, "Unknown Artist") else a

    def _score(self, album, title, artist, ntracks=0, year=0):
        """How well an online release matches ours (None = not the same release)."""
        want = clean_title(album["t"])
        ts = similar(want, clean_title(title))
        if ts < 0.8:
            return None
        who = self._who(album)
        if who:
            ars = max(similar(who, artist), similar(artist_key(who), artist_key(artist)))
            if ars < 0.75:
                return None
        else:
            ars = 1.0 if album["a"] != VARIOUS or "various" in (artist or "").lower() else 0.4
        sc = ts * 3 + ars * 2 + release_rank(album["t"], title, title)
        n = len(album.get("tracks", []))
        if ntracks and n > 2:
            sc -= min(abs(int(ntracks) - n), 12) * 0.07              # deluxe vs standard: closest track count
        if year and album.get("y"):
            sc += 0.4 if abs(int(year) - album["y"]) <= 1 else -0.4
        return sc if sc >= 5.0 else None

    def _best(self, album, items):
        """items: (title, artist, track count, year, picture url)"""
        scored = [(self._score(album, t, a, n, y), url) for t, a, n, y, url in items if url]
        scored = [x for x in scored if x[0] is not None]
        return max(scored)[1] if scored else None

    def _single_track(self, album):
        if len(album.get("tracks", [])) <= 3:
            t = self.app.lib.track(album["tracks"][0])
            return t
        return None

    def _deezer_cover(self, album, rec):
        who, title = self._who(album), clean_title(album["t"])
        js = http_json("https://api.deezer.com/search/album?" + urllib.parse.urlencode({"q": f"{who} {title}".strip(), "limit": "25"}))
        url = self._best(album, [(a.get("title", ""), (a.get("artist") or {}).get("name", ""), a.get("nb_tracks", 0), 0,
                                  a.get("cover_xl") or a.get("cover_big")) for a in js.get("data", [])])
        if url:
            return url
        if who and title.lower() != album["t"].lower():          # second try with the exact title
            js = http_json("https://api.deezer.com/search/album?" + urllib.parse.urlencode({"q": f"{who} {album['t']}", "limit": "25"}))
            url = self._best(album, [(a.get("title", ""), (a.get("artist") or {}).get("name", ""), a.get("nb_tracks", 0), 0,
                                      a.get("cover_xl") or a.get("cover_big")) for a in js.get("data", [])])
            if url:
                return url
        t = self._single_track(album)                    # singles: find the song, use its release's cover
        if t:
            js = http_json("https://api.deezer.com/search?" + urllib.parse.urlencode(
                {"q": f"{FEAT_RE.sub('', t['a'])} {clean_title(t['t'])}".strip(), "limit": "25"}))
            hits = [x for x in js.get("data", [])
                    if similar(clean_title(t["t"]), clean_title(x.get("title", ""))) >= 0.85
                    and similar(FEAT_RE.sub("", t["a"]), (x.get("artist") or {}).get("name", "")) >= 0.8]
            hits.sort(key=lambda x: -release_rank(t["t"], x.get("title", ""), (x.get("album") or {}).get("title", "")))
            if hits:
                alb = hits[0].get("album") or {}
                return alb.get("cover_xl") or alb.get("cover_big")
        return None

    def _itunes_cover(self, album, rec):
        who, title = self._who(album), clean_title(album["t"])
        big = lambda u: re.sub(r"/\d+x\d+bb\.", "/1000x1000bb.", u or "")
        ITUNES_PACE.wait()
        js = http_json("https://itunes.apple.com/search?" + urllib.parse.urlencode(
            {"term": f"{who} {title}".strip(), "entity": "album", "limit": "25"}))
        url = self._best(album, [(a.get("collectionName", ""), a.get("artistName", ""), a.get("trackCount", 0),
                                  to_year(a.get("releaseDate")), big(a.get("artworkUrl100"))) for a in js.get("results", [])])
        if url:
            return url
        t = self._single_track(album)
        if t:
            ITUNES_PACE.wait()
            js = http_json("https://itunes.apple.com/search?" + urllib.parse.urlencode(
                {"term": f"{FEAT_RE.sub('', t['a'])} {clean_title(t['t'])}".strip(), "entity": "song", "limit": "25"}))
            hits = [x for x in js.get("results", [])
                    if similar(clean_title(t["t"]), clean_title(x.get("trackName", ""))) >= 0.85
                    and similar(FEAT_RE.sub("", t["a"]), x.get("artistName", "")) >= 0.8]
            hits.sort(key=lambda x: -release_rank(t["t"], x.get("trackName", ""), x.get("collectionName", "")))
            if hits:
                return big(hits[0].get("artworkUrl100"))
        return None

    def _caa_cover(self, album, rec):
        rg = self._mb_release_group(album)
        rec["mb_tried"] = 1
        if not rg:
            return None
        rec.update(mbid=rg["id"], date=rg.get("first-release-date", ""), type=rg.get("primary-type", ""))
        return f"{CAA}release-group/{rg['id']}/front-1200"

    def album_details(self, album):
        """Release date, type, genres and a Wikipedia write-up (opened album page)."""
        rec = self.cache["album"].get(album["id"]) or {}
        if not self.enabled():
            return rec
        if not rec.get("mbid") and not rec.get("mb_tried"):
            try:
                rg = self._mb_release_group(album)
                rec = self._merge(album["id"], mb_tried=1, **({"mbid": rg["id"], "date": rg.get("first-release-date", ""),
                                                                 "type": rg.get("primary-type", "")} if rg else {}))
            except Exception:
                return rec
        if not rec.get("mbid") or rec.get("detail"):
            return rec
        with self._lock("ald" + album["id"]):
            if rec.get("detail"):
                return rec
            try:
                js = mb(f"release-group/{rec['mbid']}", {"inc": "url-rels+genres+tags"})
                upd = {"genres": [g["name"] for g in sorted(js.get("genres", []), key=lambda g: -g.get("count", 0))][:5]}
                wd = self._wikidata_id(js.get("relations", []))
                if wd:
                    wp = self._wiki_from_wikidata(wd)
                    if wp.get("failed"):
                        return self._merge(album["id"], **upd)
                    upd.update(about=wp.get("extract", ""), wiki=wp.get("url", ""))
                upd["detail"] = 1
                rec = self._merge(album["id"], **upd)
            except Exception:
                pass
            self.dirty += 1
            return rec

    # ---- artists
    def _wikidata_id(self, relations):
        for r in relations or []:
            if r.get("type") == "wikidata":
                m = re.search(r"(Q\d+)", r.get("url", {}).get("resource", ""))
                if m:
                    return m.group(1)
        return None

    def _wiki_from_wikidata(self, q):
        js = http_json(f"https://www.wikidata.org/wiki/Special:EntityData/{q}.json")
        ent = js.get("entities", {}).get(q, {})
        out = {}
        title = ent.get("sitelinks", {}).get("enwiki", {}).get("title")
        try:
            out["p18"] = ent["claims"]["P18"][0]["mainsnak"]["datavalue"]["value"]
        except Exception:
            pass
        if title:
            try:
                s = http_json("https://en.wikipedia.org/api/rest_v1/page/summary/" + urllib.parse.quote(title.replace(" ", "_")))
            except Exception:
                out["failed"] = 1
                return out
            out["extract"] = s.get("extract", "")
            out["url"] = s.get("content_urls", {}).get("desktop", {}).get("page", "")
            th = (s.get("thumbnail") or {}).get("source")
            if th:
                out["thumb"] = re.sub(r"/\d+px-", "/600px-", th)
        return out

    def artist_info(self, artist, wait=True):
        aid = artist["id"]
        rec = self.cache["artist"].get(aid)
        if self._artist_done(rec):
            return rec
        if not self.enabled():
            return rec or {}
        with self._lock("ar" + aid):
            rec = self.cache["artist"].get(aid)
            if self._artist_done(rec):
                return rec
            name = artist["name"]
            try:
                js = mb("artist/", {"query": f'artist:"{lucene(name)}"', "limit": "8"})
            except Exception:
                return rec or {}
            titles = self._titles(artist)
            cands = []
            for a in js.get("artists", []):
                s = max(similar(name, a.get("name")), similar(name, a.get("sort-name"))) * 100 + a.get("score", 0) / 5
                if s >= 110:
                    cands.append((s, a))
            cands.sort(key=lambda x: -x[0])
            best = None
            for _, a in cands[:3]:                      # same name isn't enough: they must have one of your releases
                if self._mb_owns(a["id"], titles):
                    best = a
                    break
            if not best:
                rec = {"miss": 1, "at": time.time(), "pv": PHOTO_VERSION}
                self._find_photo(aid, name, None, rec, titles=titles)
                self.cache["artist"][aid] = rec
                return rec
            rec = {"mbid": best["id"], "name": best.get("name"), "type": best.get("type", ""),
                   "country": best.get("country", "") or (best.get("area") or {}).get("name", ""),
                   "begin": (best.get("life-span") or {}).get("begin", ""),
                   "end": (best.get("life-span") or {}).get("end", ""),
                   "disamb": best.get("disambiguation", ""), "at": time.time(), "pv": PHOTO_VERSION}
            rels, wp = [], {}
            try:
                full = mb(f"artist/{best['id']}", {"inc": "url-rels+genres"})
                rels = full.get("relations", [])
                rec["genres"] = [g["name"] for g in sorted(full.get("genres", []), key=lambda g: -g.get("count", 0))][:6]
                wd = self._wikidata_id(rels)
                if wd:
                    wp = self._wiki_from_wikidata(wd)
                    if wp.get("failed"):
                        rec["partial"] = 1
                    rec["about"] = wp.get("extract", "")
                    rec["wiki"] = wp.get("url", "")
            except Exception:
                rec["partial"] = 1
            self._find_photo(aid, name, rels, rec, wp, titles=titles)
            self.cache["artist"][aid] = rec
            self.dirty += 1
            return rec

    def _titles(self, artist):
        """Normalised album and song titles this artist has in your library (to check online matches)."""
        lib = self.app.lib
        out = []
        for i in artist.get("albums", []):
            a = lib.album(i)
            if a and a["a"] != VARIOUS:
                out.append(a["t"])
        for i in artist.get("tracks", [])[:200]:
            t = lib.track(i)
            if t:
                out.append(t["t"])
        seen, res = set(), []
        for x in out:
            k = norm(re.sub(r"\s*[(\[].*?[)\]]", "", x))     # "Song (Remastered)" -> "song"
            if len(k) >= 2 and k not in seen:
                seen.add(k)
                res.append(x)
        return res

    def _mb_owns(self, mbid, titles):
        """Does this MusicBrainz artist have a release or recording named like one of ours?"""
        if not titles:
            return True
        picks = titles[:8]
        clean = [re.sub(r"[()\[\]]", " ", t) for t in picks]
        q = " OR ".join('"' + lucene(t) + '"' for t in clean)
        try:
            for kind, key, field in (("release-group/", "release-groups", "releasegroup"), ("recording/", "recordings", "recording")):
                js = mb(kind, {"query": f"arid:{mbid} AND {field}:({q})", "limit": "25"})
                for x in js.get(key, []):
                    if any(similar(t, x.get("title")) >= 0.85 for t in picks):
                        return True
            return False
        except Exception:
            return True                                  # can't check right now: trust the name match

    @staticmethod
    def _deezer_owns(did, titles):
        if not titles:
            return True
        try:
            got = []
            for path in (f"artist/{did}/albums?limit=200", f"artist/{did}/top?limit=50"):
                got += [x.get("title", "") for x in http_json("https://api.deezer.com/" + path).get("data", [])]
            return any(similar(t, g) >= 0.85 for t in titles[:60] for g in got)
        except Exception:
            return False

    def _find_photo(self, aid, name, rels, rec, wp=None, titles=None):
        """Artist photo: Spotify first (its page is linked from MusicBrainz), then Deezer, then Wikipedia."""
        tries = []
        sp = self._spotify_url(rels or [])
        if sp:
            rec["spotify"] = sp
            tries.append(("spotify", lambda: self._spotify_photo(sp)))
        tries.append(("deezer", lambda: self._deezer_photo(name, titles)))
        if wp:
            img = wp.get("thumb") or ("https://commons.wikimedia.org/wiki/Special:FilePath/" + urllib.parse.quote(wp["p18"])
                                      + "?width=600" if wp.get("p18") else "")
            if img:
                tries.append(("wikipedia", lambda: img))
        for src, get in tries:
            try:
                url = get()
                if not url:
                    continue
                b = http_get(url, timeout=25)
                if image_kind(b) and len(b) > 2000:
                    ART_DIR.mkdir(parents=True, exist_ok=True)
                    (ART_DIR / f"ar_{aid}.img").write_bytes(b)
                    rec["photo"] = src
                    return True
            except Exception:
                continue
        return False

    @staticmethod
    def _spotify_url(rels):
        for r in rels:
            u = (r.get("url") or {}).get("resource", "")
            m = re.search(r"open\.spotify\.com/(?:intl-[a-z]+/)?artist/([A-Za-z0-9]{22})", u)
            if m:
                return "https://open.spotify.com/artist/" + m.group(1)
        return None

    @staticmethod
    def _spotify_photo(url):
        """The artist's Spotify photo (640 px) via Spotify's public embed info, or the page's preview image."""
        try:
            js = http_json("https://open.spotify.com/oembed?" + urllib.parse.urlencode({"url": url}), timeout=15)
            th = js.get("thumbnail_url", "")
            if th:
                return re.sub(r"ab6761610000(5174|f178|1e02)", "ab6761610000e5eb", th)    # 320 px -> 640 px
        except Exception:
            pass
        html = http_get(url, timeout=20).decode("utf-8", "replace")
        m = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', html) or \
            re.search(r'<meta[^>]+content="([^"]+)"[^>]+property="og:image"', html)
        return m.group(1) if m and ("scdn.co" in m.group(1) or "spotifycdn" in m.group(1)) else None

    @classmethod
    def _deezer_photo(cls, name, titles=None):
        js = http_json("https://api.deezer.com/search/artist?" + urllib.parse.urlencode({"q": name, "limit": "10"}))
        cands = [a for a in js.get("data", []) if similar(name, a.get("name")) >= 0.92]
        cands.sort(key=lambda a: -a.get("nb_fan", 0))
        best = next((a for a in cands[:3] if cls._deezer_owns(a["id"], titles)), None)
        if not best:
            return None
        url = best.get("picture_xl") or best.get("picture_big") or ""
        if not url or "/artist//" in url:                # Deezer's grey placeholder
            return None
        return url

    def _artist_done(self, rec):
        if not rec or rec.get("pv") != PHOTO_VERSION:
            return False
        if rec.get("mbid"):
            return not (rec.get("partial") and time.time() - rec.get("at", 0) > 6 * 3600)
        return self._fresh_miss(rec)

    def artist_photo_path(self, artist):
        p = ART_DIR / f"ar_{artist['id']}.img"
        if not self._artist_done(self.cache["artist"].get(artist["id"])):
            self.want("artist", artist["id"])            # (also swaps old Wikipedia photos for Spotify ones)
        return p if p.exists() else None

    # ---- lyrics
    def lyrics(self, track):
        p = Path(track["p"])
        for lrc in (p.with_suffix(".lrc"), p.with_suffix(".LRC"), p.with_suffix(".txt")):
            try:
                if lrc.exists():
                    txt = lrc.read_text(encoding="utf-8", errors="replace")
                    synced = bool(re.search(r"^\s*\[\d+:\d+", txt, re.M))
                    return {"synced": txt if synced else "", "plain": "" if synced else txt, "source": "file"}
            except OSError:
                pass
        if not self.app.config.get("lyrics", True):
            return {"off": 1}
        cache = LYRICS_DIR / f"{track['id']}.json"
        rec = load_json(cache, None)
        if rec and not (rec.get("miss") and time.time() - rec.get("at", 0) > 7 * 86400):
            return rec
        album = self.app.lib.album(track["al"]) or {}
        artist = FEAT_RE.sub("", track["a"]) or track["a"]
        rec = None
        try:
            q = {"artist_name": artist, "track_name": track["t"], "album_name": album.get("t", "")}
            if track.get("du"):
                q["duration"] = str(int(round(track["du"])))
            try:
                js = http_json(LRCLIB + "get?" + urllib.parse.urlencode(q), timeout=12)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    raise
                js = None
            if not js:
                res = http_json(LRCLIB + "search?" + urllib.parse.urlencode(
                    {"artist_name": artist, "track_name": track["t"]}), timeout=12)
                good = [r for r in res if similar(r.get("trackName"), track["t"]) > 0.8
                        and (not track.get("du") or abs((r.get("duration") or 0) - track["du"]) < 6)]
                good.sort(key=lambda r: (not r.get("syncedLyrics"), abs((r.get("duration") or 0) - track.get("du", 0))))
                js = good[0] if good else None
            if js:
                rec = {"synced": js.get("syncedLyrics") or "", "plain": js.get("plainLyrics") or "",
                       "instrumental": bool(js.get("instrumental")), "source": "lrclib", "at": time.time()}
            else:
                rec = {"miss": 1, "at": time.time()}
        except Exception as e:
            return {"error": str(e)}
        try:
            save_json(cache, rec)
        except Exception:
            pass
        return rec


# --------------------------------------------------------------------------- the app

class App:
    window = None

    def __init__(self):
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.config = load_json(CONFIG_FILE, {})
        self.config.setdefault("libraries", [])
        self.config.setdefault("online", True)
        self.config.setdefault("lyrics", True)
        self.user = load_json(USER_FILE, {})
        self.user.setdefault("playlists", [])
        self.user.setdefault("pins", {"tracks": [], "albums": [], "artists": []})
        self.user.setdefault("player", {})
        self.ulock = threading.Lock()
        self.info = None
        self.lib = Library(self)
        self.info = Online(self)
        threading.Thread(target=self.info.queue_missing_art, daemon=True).start()

    def save_config(self):
        save_json(CONFIG_FILE, self.config)

    def save_user(self):
        with self.ulock:
            save_json(USER_FILE, self.user)

    def status(self):
        s = dict(self.lib.status)
        s.update(rev=self.lib.rev, art=self.info.rev, queue=self.info.queued())
        with PAIR_LOCK:
            s["pairs"] = [{"id": k, "device": r["device"]} for k, r in PAIRS.items()
                          if r["state"] == "pending" and time.time() - r["at"] < 300]
        return s

    def state(self, local=True):
        cfg = {k: v for k, v in self.config.items() if k not in ("phone_key", "devices")}
        out = {"version": VERSION, "config": cfg, "user": self.user, "status": self.status(),
               "vlc": bool(find_vlc()) and local, "ffmpeg": bool(find_ffmpeg()), "pillow": _has_pil(),
               "window": App.window is not None, "os": os.name}
        if local:
            out["phone"] = {"port": PORT, "lan": lan_addresses(), "away": away_url(self), "awayOn": bool(self.config.get("away")),
                            "awayState": dict(AWAY), "awayPort": AWAY_PORT, "awayManual": bool(self.config.get("awayManual")),
                            "devices": [{k: d.get(k) for k in ("id", "name", "added", "last")} for d in self.config.get("devices", [])],
                            "apk": (PHONE_DIR / "MusicGuide.apk").exists(),
                            "keep": self.config.get("keepForPhone", True), "startup": startup_on()}
        return out

    def device_for(self, token):
        import hmac
        token = (token or "").strip()
        if len(token) < 20:
            return None
        for d in self.config.get("devices", []):
            if hmac.compare_digest(d.get("token", ""), token):
                if time.time() - d.get("last", 0) > 300:          # remember when each phone was last here
                    d["last"] = int(time.time())
                    self.save_config()
                return d
        return None

    def add_device(self, name):
        import secrets
        d = {"id": secrets.token_hex(4), "name": (name or "Phone")[:60], "token": secrets.token_urlsafe(32),
             "added": int(time.time()), "last": int(time.time())}
        self.config.setdefault("devices", []).append(d)
        self.save_config()
        return d

    # ---- actions called from the page
    def add_library(self, path, name=""):
        path = (path or "").strip().strip('"')
        if not path:
            return {"error": "No folder given"}
        if not os.path.isdir(path):
            return {"error": f"Can't open {path}. Check the PC is on and the folder is shared."}
        path = os.path.normpath(path)
        if any(pkey(l["path"]) == pkey(path) for l in self.config["libraries"]):
            return {"error": "That folder is already in the app"}
        self.config["libraries"].append({"path": path, "name": name or os.path.basename(path.rstrip("\\/")) or path})
        self.save_config()
        self.lib.scan()
        return {"ok": True}

    def pick_folder(self):
        if App.window is None:
            return {"error": "Type the folder path instead"}
        import webview
        r = App.window.create_file_dialog(webview.FOLDER_DIALOG)
        if not r:
            return {"cancel": True}
        return {"path": r[0] if isinstance(r, (list, tuple)) else r}

    def vlc(self, ids):
        exe = find_vlc()
        if not exe:
            return {"error": "VLC isn't installed on this PC"}
        paths = [t["p"] for t in (self.lib.track(i) for i in ids) if t]
        if not paths:
            return {"error": "Nothing to play"}
        m3u = DATA_DIR / "vlc_queue.m3u8"
        with open(m3u, "w", encoding="utf-8") as f:
            f.write("#EXTM3U\n")
            for i in ids:
                t = self.lib.track(i)
                if t:
                    f.write(f"#EXTINF:{int(t.get('du', 0))},{t['a']} - {t['t']}\n{t['p']}\n")
        subprocess.Popen([exe, "--one-instance", "--no-playlist-enqueue", str(m3u)], creationflags=NOWIN)
        return {"ok": True}

    def reveal(self, tid=None, folder=None):
        p = folder
        if tid:
            t = self.lib.track(tid)
            p = t["p"] if t else None
        if not p:
            return {"error": "Not found"}
        if os.name == "nt":
            if os.path.isfile(p):
                subprocess.Popen(["explorer", "/select,", p])
            else:
                os.startfile(p)
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(p) if os.path.isfile(p) else p])
        return {"ok": True}

    def set_cover(self, aid):
        a = self.lib.album(aid or "")
        if not a:
            return {"error": "Album not found"}
        if App.window is None:
            return {"error": f"Put the picture at {CUSTOM_ART_DIR}\\{aid}.jpg"}
        import webview
        r = App.window.create_file_dialog(webview.OPEN_DIALOG, directory=a.get("dir", ""),
                                          file_types=("Pictures (*.jpg;*.jpeg;*.png;*.webp)",))
        if not r:
            return {"cancel": True}
        src = r[0] if isinstance(r, (list, tuple)) else r
        try:
            b = Path(src).read_bytes()
        except OSError as e:
            return {"error": str(e)}
        kind = image_kind(b)
        if not kind:
            return {"error": "That file isn't a picture"}
        CUSTOM_ART_DIR.mkdir(parents=True, exist_ok=True)
        for ext in (".jpg", ".png", ".webp"):
            try:
                (CUSTOM_ART_DIR / f"{aid}{ext}").unlink()
            except OSError:
                pass
        ext = {"image/png": ".png", "image/webp": ".webp"}.get(kind, ".jpg")
        (CUSTOM_ART_DIR / f"{aid}{ext}").write_bytes(b)
        self.info.rev += 1
        return {"ok": True}

    def playlist_picture(self, pid, data):
        """Set (data: a data: URL or base64 image) or remove (no data) a playlist's own picture."""
        import base64
        pid = re.sub(r"[^A-Za-z0-9_-]", "", str(pid))
        with self.ulock:
            pl = next((x for x in self.user["playlists"] if x.get("id") == pid), None)
        if not pl:
            return {"error": "Playlist not found"}
        dest = PL_ART_DIR / f"pl_{pid}.jpg"
        if not data:
            try:
                dest.unlink()
            except OSError:
                pass
            with self.ulock:
                pl.pop("img", None)
            self.save_user()
            return {"ok": True, "img": 0}
        try:
            raw = base64.b64decode(data.split(",", 1)[-1])
            PL_ART_DIR.mkdir(parents=True, exist_ok=True)
            try:
                from PIL import Image
                import io
                with Image.open(io.BytesIO(raw)) as im:
                    im = im.convert("RGB")
                    w, h = im.size
                    s = min(w, h)
                    im = im.crop(((w - s) // 2, (h - s) // 2, (w - s) // 2 + s, (h - s) // 2 + s))   # square, from the middle
                    im.thumbnail((1000, 1000), Image.LANCZOS)
                    im.save(dest, "JPEG", quality=88)
            except ImportError:
                dest.write_bytes(raw)
        except Exception as e:
            return {"error": f"Couldn't use that picture ({e})"}
        v = int(time.time())
        with self.ulock:
            pl["img"] = v
        self.save_user()
        return {"ok": True, "img": v}

    def export_playlist(self, pid):
        pl = next((x for x in self.user["playlists"] if x["id"] == pid), None)
        if not pl:
            return {"error": "Playlist not found"}
        out = Path.home() / "Music" / "Playlists"
        out.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r'[<>:"/\\|?*]+', " ", pl["name"]).strip() or "Playlist"
        dest = out / f"{safe}.m3u8"
        with open(dest, "w", encoding="utf-8") as f:
            f.write("#EXTM3U\n")
            for i in pl["tracks"]:
                t = self.lib.track(i)
                if t:
                    f.write(f"#EXTINF:{int(t.get('du', 0))},{t['a']} - {t['t']}\n{t['p']}\n")
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", str(dest)])
        return {"ok": True, "path": str(dest)}


def html_esc(x):
    import html
    return html.escape(str(x))


# --------------------------------------------------------------------------- away from home (built in)
# The phone reaches this PC from anywhere through the home router: Music Guide asks the router to forward one port
# (UPnP), and that port only speaks HTTPS with this PC's own certificate. The phone learns the certificate's
# fingerprint when it pairs at home and refuses anything else, and every request needs that phone's own key.
AWAY_PORT = int(os.environ.get("MUSICGUIDE_AWAY_PORT", 48722))
CERT_DIR = DATA_DIR / "https"


def https_cert():
    """(cert file, key file, SHA-256 fingerprint) - made once, kept in Music Guide's data folder."""
    cert, key = CERT_DIR / "cert.pem", CERT_DIR / "key.pem"
    if not (cert.exists() and key.exists()):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
        import datetime
        import socket
        k = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"Music Guide on {socket.gethostname()}")])
        now = datetime.datetime.now(datetime.timezone.utc)
        c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(k.public_key())
             .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
             .not_valid_after(now + datetime.timedelta(days=36500)).sign(k, hashes.SHA256()))
        CERT_DIR.mkdir(parents=True, exist_ok=True)
        key.write_bytes(k.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption()))
        cert.write_bytes(c.public_bytes(serialization.Encoding.PEM))
    import ssl
    der = ssl.PEM_cert_to_DER_cert(cert.read_text())
    return cert, key, hashlib.sha256(der).hexdigest()


class Upnp:
    """Asks the home router (Internet Gateway Device) to forward a port to this PC."""
    ST = ("urn:schemas-upnp-org:device:InternetGatewayDevice:2", "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
          "urn:schemas-upnp-org:service:WANIPConnection:2", "urn:schemas-upnp-org:service:WANIPConnection:1",
          "urn:schemas-upnp-org:service:WANPPPConnection:1", "upnp:rootdevice")

    def __init__(self, location=None):
        self.location, self.control, self.stype = location, None, None

    @staticmethod
    def discover(lan_ip=None, timeout=3.0):
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        try:
            if lan_ip:
                s.bind((lan_ip, 0))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(lan_ip))
        except OSError:
            pass
        s.settimeout(0.5)
        for st in Upnp.ST:
            msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
                   f"MX: 2\r\nST: {st}\r\n\r\n").encode()
            try:
                s.sendto(msg, ("239.255.255.250", 1900))
            except OSError:
                pass
        found, end = [], time.time() + timeout
        while time.time() < end:
            try:
                data, _ = s.recvfrom(4096)
            except OSError:
                continue
            m = re.search(rb"(?im)^location:\s*(\S+)", data)
            if m and m.group(1).decode() not in found:
                found.append(m.group(1).decode())
        s.close()
        return found

    def load(self):
        """Find the WAN connection service on the router's description page."""
        import xml.etree.ElementTree as ET
        root = ET.fromstring(http_get(self.location, timeout=6))

        def tag(e):
            return e.tag.rsplit("}", 1)[-1]
        base = self.location
        for e in root.iter():
            if tag(e) == "URLBase" and (e.text or "").strip():
                base = e.text.strip()
        for svc in root.iter():
            if tag(svc) != "service":
                continue
            f = {tag(c): (c.text or "").strip() for c in svc}
            if "WANIPConnection" in f.get("serviceType", "") or "WANPPPConnection" in f.get("serviceType", ""):
                self.stype = f["serviceType"]
                self.control = urllib.parse.urljoin(base, f.get("controlURL", ""))
                return True
        return False

    def call(self, action, **args):
        body = "".join(f"<{k}>{html_esc(v)}</{k}>" for k, v in args.items())
        env = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
               's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
               f'<u:{action} xmlns:u="{self.stype}">{body}</u:{action}></s:Body></s:Envelope>')
        req = urllib.request.Request(self.control, data=env.encode("utf-8"), method="POST", headers={
            "Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{self.stype}#{action}"'})
        try:
            with urllib.request.urlopen(req, timeout=8) as r:
                text = r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            text = e.read().decode("utf-8", "replace")
            m = re.search(r"<errorDescription>([^<]*)", text)
            raise OSError(m.group(1) if m else f"router said {e.code}")
        return {m.group(1): m.group(2) for m in re.finditer(r"<(?:\w+:)?(New\w+)>([^<]*)<", text)}

    def external_ip(self):
        return self.call("GetExternalIPAddress").get("NewExternalIPAddress", "")

    def add(self, port, lan_ip, lease=7 * 86400):
        args = dict(NewRemoteHost="", NewExternalPort=port, NewProtocol="TCP", NewInternalPort=port,
                    NewInternalClient=lan_ip, NewEnabled=1, NewPortMappingDescription="Music Guide (phone)")
        try:
            self.call("AddPortMapping", NewLeaseDuration=lease, **args)
        except OSError:
            self.call("AddPortMapping", NewLeaseDuration=0, **args)      # some routers only take "forever"

    def remove(self, port):
        self.call("DeletePortMapping", NewRemoteHost="", NewExternalPort=port, NewProtocol="TCP")


AWAY = {"state": "off", "ip": "", "detail": "", "at": 0, "manual": False}
AWAY_LOCK = threading.Lock()


def public_ip():
    """This home's address on the internet, as the outside world sees it."""
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip", "https://icanhazip.com"):
        try:
            ip = http_get(url, timeout=6).decode().strip()
            if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip):
                return ip
        except Exception:
            continue
    return ""


def away_refresh(app):
    """Open (or re-open) the router port and find the address the phone should use away from home."""
    with AWAY_LOCK:
        lan = (lan_addresses() or [""])[0]
        pub = public_ip()
        st = {"ip": pub, "at": time.time(), "lan": lan, "manual": bool(app.config.get("awayManual"))}
        if not lan:
            st.update(state="error", detail="This PC isn't on a home network.")
        elif app.config.get("awayManual"):
            st.update(state="on" if pub else "error", detail="" if pub else "Couldn't find this home's internet address.")
        else:
            routers = [l for l in Upnp.discover(lan) if l]
            gw = None
            for loc in routers:
                u = Upnp(loc)
                try:
                    if u.load():
                        gw = u
                        break
                except Exception:
                    continue
            if not gw:
                st.update(state="norouter", detail="Your router didn't answer (UPnP is off or not supported).")
            else:
                try:
                    gw.add(AWAY_PORT, lan)
                    wan = gw.external_ip()
                    if wan and not is_public(wan):
                        st.update(state="cgnat", detail=f"Your router's internet address ({wan}) is shared by your internet "
                                                        f"provider, so nobody can reach it from outside.")
                    elif pub and wan and wan != pub:
                        st.update(state="cgnat", detail="There's a second router between this one and the internet.")
                    else:
                        st.update(state="on", ip=pub or wan, detail="")
                except Exception as e:
                    st.update(state="norouter", detail=f"Your router said no: {e}")
        AWAY.update(st)
        if st["state"] == "on" and st["ip"] and app.config.get("awayIp") != st["ip"]:
            app.config["awayIp"] = st["ip"]
            app.save_config()
        return dict(AWAY)


def away_url(app):
    if not app.config.get("away"):
        return None
    ip = AWAY.get("ip") if AWAY.get("state") == "on" else app.config.get("awayIp")
    return f"https://{ip}:{AWAY_PORT}" if ip else None


def away_off(app):
    app.config["away"] = False
    app.save_config()
    if not app.config.get("awayManual"):
        for loc in Upnp.discover((lan_addresses() or [None])[0]):
            try:
                u = Upnp(loc)
                if u.load():
                    u.remove(AWAY_PORT)
                    break
            except Exception:
                continue
    AWAY.update(state="off", detail="")


def away_loop(app):
    """Keep the router port open (routers forget) and notice when the home's internet address changes."""
    while True:
        if app.config.get("away"):
            try:
                away_refresh(app)
            except Exception as e:
                AWAY.update(state="error", detail=str(e))
        time.sleep(1800)


def start_https(app):
    """The away-from-home door: HTTPS on AWAY_PORT with this PC's own certificate."""
    import ssl
    try:
        cert, key, fp = https_cert()
    except Exception as e:
        AWAY.update(state="error", detail=f"Couldn't make the security certificate: {e}")
        return None
    app.cert_fp = fp
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(cert), str(key))
    for attempt in range(30):
        try:
            srv = ThreadingHTTPServer(("0.0.0.0", AWAY_PORT), make_handler(app, secure=True))
            break
        except OSError:
            time.sleep(0.5 if attempt < 20 else 3)
    else:
        return None
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def is_public(ip):
    import ipaddress
    try:
        a = ipaddress.ip_address(ip)
        return a.is_global and a not in ipaddress.ip_network("100.64.0.0/10")
    except ValueError:
        return False


def lan_addresses():
    """This PC's home-network addresses (what the phone uses at home)."""
    import socket
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.168.1.1", 9))                   # no packet is sent: this just picks the main network card
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for ip in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(ip[4][0])
    except Exception:
        pass
    good = [ip for ip in ips if is_private(ip) and not ip.startswith("100.")]
    return sorted(good, key=lambda ip: (not ip.startswith("192.168."), ip))


def is_private(ip):
    import ipaddress
    try:
        a = ipaddress.ip_address(ip.replace("::ffff:", ""))
        return (a.is_private or a in ipaddress.ip_network("100.64.0.0/10")) and not a.is_loopback
    except ValueError:
        return False


STARTUP_FILE = Path(os.environ.get("APPDATA", str(Path.home()))) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Music Guide (for the phone).vbs"


def _self_cmd(*extra):
    if FROZEN:
        return [sys.executable, *extra]
    py = sys.executable
    if os.name == "nt" and py.lower().endswith("python.exe") and os.path.exists(py[:-10] + "pythonw.exe"):
        py = py[:-10] + "pythonw.exe"
    return [py, str(Path(__file__).resolve()), *extra]


def startup_on():
    return STARTUP_FILE.exists()


def set_startup(on):
    """Start the phone server (no window) when this PC starts, so the phone works even before the app is opened."""
    if on:
        cmd = " ".join(f'""{c}""' for c in _self_cmd("--background"))
        STARTUP_FILE.parent.mkdir(parents=True, exist_ok=True)
        STARTUP_FILE.write_text(f'CreateObject("WScript.Shell").Run "{cmd}", 0, False\r\n', encoding="utf-16")
    else:
        try:
            STARTUP_FILE.unlink()
        except OSError:
            pass


def firewall_fix():
    """Let the phone reach this PC on the home network (Windows asks once: Yes/No)."""
    if os.name != "nt":
        return {"ok": True}
    rule = (f'netsh advfirewall firewall delete rule name=\"Music Guide (phone)\" & netsh advfirewall firewall add rule '
            f'name=\"Music Guide (phone)\" dir=in action=allow protocol=TCP localport={PORT},{AWAY_PORT} profile=any')
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"Start-Process cmd -ArgumentList '/c {rule}' -Verb RunAs -WindowStyle Hidden -Wait"],
                       creationflags=NOWIN, timeout=120)
        return {"ok": True}
    except Exception as e:
        return {"error": str(e)}


def _has_pil():
    try:
        import PIL  # noqa
        return True
    except Exception:
        return False


# --------------------------------------------------------------------------- web server

GET_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Get Music Guide</title><style>
*{box-sizing:border-box}body{margin:0;min-height:100vh;background:#0a0b0f;color:#f3f1ec;font-family:Roboto,system-ui,sans-serif;padding:40px 22px;text-align:center;overflow-x:hidden}
.bg{position:fixed;inset:0;z-index:-1}.bg i{position:absolute;border-radius:50%;filter:blur(70px);opacity:.45}
.a{width:120vw;height:120vw;left:-40vw;top:-50vw;background:radial-gradient(circle,#ff5c8a,transparent 65%)}
.b{width:110vw;height:110vw;right:-50vw;bottom:-40vw;background:radial-gradient(circle,#7a5cff,transparent 65%)}
.logo{width:88px;height:88px;border-radius:28px;margin:10px auto 22px;display:grid;place-items:center;background:linear-gradient(140deg,#ff5c8a,#ff8a5c);box-shadow:0 18px 44px rgba(255,92,138,.4)}
h1{margin:0 0 8px;font-size:30px}p{color:#a7a7b2;line-height:1.5;margin:0 0 26px}
a.btn{display:block;height:58px;line-height:58px;border-radius:29px;background:#ff5c8a;color:#1d0710;font-weight:800;font-size:18px;text-decoration:none;box-shadow:0 12px 30px rgba(255,92,138,.4)}
.box{margin-top:26px;background:rgba(255,255,255,.06);border-radius:18px;padding:16px 18px;text-align:left;color:#cfcdd6;line-height:1.6}
.box b{color:#fff}ol{padding-left:20px;margin:0}
</style></head><body><div class="bg"><i class="a"></i><i class="b"></i></div>
<div class="logo"><svg viewBox="0 0 24 24" width="46" height="46" fill="#fff"><path d="M9 17.5a3 3 0 1 1-2-2.83V5.6c0-.5.37-.93.87-1l10-1.5A1 1 0 0 1 19 4.1v11.4a3 3 0 1 1-2-2.83V8.2l-8 1.2z"/></svg></div>
<h1>Music Guide</h1><p>Your music, anywhere.</p>
<a class="btn" id="dl" href="{APK}" download="MusicGuide.apk">Download the app</a>
<div class="box"><ol>
<li>Tap <b>Download the app</b>, then open the file. If Android asks, allow your browser to <b>install unknown apps</b>.</li>
<li>Open <b>Music Guide</b>. It finds <b>{PC}</b> on your Wi-Fi by itself &mdash; tap it.</li>
<li>Click <b>Allow</b> on your PC. That's it: it works away from home too.</li>
</ol></div>
<script>
if(!"{HAVE}"){const d=document.getElementById("dl");d.removeAttribute("href");d.textContent="The app file isn't on this PC yet";d.style.opacity=.5}
if(!/android/i.test(navigator.userAgent)){document.querySelector("p").textContent="This app is for Android phones."}
</script></body></html>"""


def make_handler(app, secure=False):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, body=b"", ctype="application/json; charset=utf-8", headers=None):
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
            except (ConnectionError, OSError):
                pass

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), headers={"Cache-Control": "no-store"})

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n).decode("utf-8"))
            except Exception:
                return {}

        def _file(self, path, ctype=None, cache=True):
            try:
                b = Path(path).read_bytes()
            except OSError:
                return self._send(404, b"")
            self._send(200, b, ctype or image_kind(b) or "application/octet-stream",
                       {"Cache-Control": "max-age=86400" if cache else "no-store"})

        def do_HEAD(self):
            self.do_GET()

        def _proxied(self):
            # the away-from-home link (Tailscale Funnel) hands requests over from 127.0.0.1 - never treat those as this PC
            h = self.headers
            return bool(h.get("Tailscale-Funnel-Request") or h.get("X-Forwarded-For") or h.get("Forwarded")
                        or h.get("Tailscale-User-Login") or ".ts.net" in (h.get("Host") or ""))

        def _local(self):
            if secure:                                   # the away-from-home door: never "this PC"
                return False
            if self.client_address[0] not in ("127.0.0.1", "::1", "::ffff:127.0.0.1") or self._proxied():
                return False
            host = (self.headers.get("Host") or "").split(":")[0].strip("[]").lower()
            return host in ("127.0.0.1", "localhost", "::1", "")

        def _lan(self):
            """A phone on the home network (pairing and the app download only work from there)."""
            return not secure and not self._proxied() and (self._local() or is_private(self.client_address[0]))

        def _token(self, q):
            got = q.get("k") or self.headers.get("X-Key") or ""
            if not got:
                for part in (self.headers.get("Cookie") or "").split(";"):
                    n, _, v = part.strip().partition("=")
                    if n == "mgk":
                        got = urllib.parse.unquote(v)
            return got

        def _key_ok(self, q):
            """This PC itself, or a paired phone (its own token: ?k=, an X-Key header, or the mgk cookie)."""
            if self._local():
                return True
            return app.device_for(self._token(q)) is not None

        def _denied(self):
            time.sleep(0.4)                              # slows down anyone guessing
            return self._send(401, json.dumps({"error": "This phone isn't paired"}).encode(), headers={"Cache-Control": "no-store"})

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
            p = u.path
            if p == "/api/ping":
                import socket
                ok = self._key_ok(q) and not self._local()
                return self._json({"app": APP_NAME, "version": VERSION, "name": socket.gethostname() if (self._lan() or ok) else "",
                                   "background": BACKGROUND, "paired": ok})
            if p == "/api/pair/status" and self._lan():
                with PAIR_LOCK:
                    r = PAIRS.get(q.get("id", ""))
                    if not r or q.get("secret") != r["secret"]:
                        return self._json({"state": "gone"})
                    out = {"state": r["state"], "window": App.window is not None}
                    if r["state"] == "allowed":
                        import socket
                        out.update(token=r["token"], name=socket.gethostname(), lan=lan_addresses(), port=PORT,
                                   away=away_url(app), fp=getattr(app, "cert_fp", ""))
                        PAIRS.pop(q["id"], None)
                return self._json(out)
            if p in ("/phone/get", "/phone/MusicGuide.apk", "/phone/apk_version") and self._lan() and not self._key_ok(q):
                q["_lanok"] = "1"                         # the app download page works on the home network without pairing
            elif not self._key_ok(q):
                return self._denied()
            if p in ("/phone", "/phone/"):
                try:
                    body = PHONE_UI.read_bytes()
                except OSError:
                    return self._send(500, b"phone_ui.html is missing")
                hdr = {"Cache-Control": "no-store"}
                if q.get("k"):                         # remember the code so pictures and songs load without it
                    hdr["Set-Cookie"] = f"mgk={urllib.parse.quote(q['k'])}; Path=/; Max-Age=315360000; SameSite=Lax"
                return self._send(200, body, "text/html; charset=utf-8", hdr)
            if p == "/phone/get":                          # what the QR code opens on the phone
                have = (PHONE_DIR / "MusicGuide.apk").exists()
                import socket
                html = GET_PAGE.replace("{PC}", html_esc(socket.gethostname())).replace(
                    "{APK}", "/phone/MusicGuide.apk" if have else "").replace("{HAVE}", "1" if have else "")
                return self._send(200, html.encode("utf-8"), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            if p == "/api/phone/info":                      # a paired phone refreshing its home + away addresses
                import socket
                return self._json({"name": socket.gethostname(), "lan": lan_addresses(), "port": PORT, "away": away_url(app),
                                   "fp": getattr(app, "cert_fp", "")})
            if p == "/api/away" and self._local():
                return self._json(dict(AWAY, url=away_url(app), on=bool(app.config.get("away"))))
            if p == "/phone/apk_version":
                try:
                    code = int((PHONE_DIR / "apk_version.txt").read_text().strip())
                except Exception:
                    code = 0
                return self._json({"code": code})
            if p == "/phone/MusicGuide.apk":
                return self._file(PHONE_DIR / "MusicGuide.apk", "application/vnd.android.package-archive", cache=False)
            if p in ("/", "/index.html"):
                try:
                    return self._send(200, UI_FILE.read_bytes(), "text/html; charset=utf-8", {"Cache-Control": "no-store"})
                except OSError:
                    return self._send(500, b"music_ui.html is missing")
            if p == "/api/state":
                return self._json(app.state(self._local()))
            if p == "/api/status":
                st = app.status()
                st["conv"] = bool(find_ffmpeg())         # phones only ask for converted songs when the PC can convert
                if not self._local():
                    st.pop("pairs", None)
                return self._json(st)
            if p == "/api/library":
                raw, gz = app.lib.get_payload()
                if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                    return self._send(200, gz, headers={"Content-Encoding": "gzip", "Cache-Control": "no-store"})
                return self._send(200, raw, headers={"Cache-Control": "no-store"})
            if p.startswith("/art/playlist/"):              # /art/playlist/<id>/<version>
                parts = p.split("/")
                f = PL_ART_DIR / f"pl_{re.sub(r'[^A-Za-z0-9_-]', '', parts[3] if len(parts) > 3 else '')}.jpg"
                if not f.is_file():
                    return self._send(404, b"", headers={"Cache-Control": "no-store"})
                return self._file(thumb(f, to_int(q.get("s"))))
            if p.startswith("/art/album/"):
                a = app.lib.album(p.rsplit("/", 1)[1])
                f = app.info.cached_art(a) if a else None
                if not f:
                    return self._send(404, b"", headers={"Cache-Control": "no-store"})
                return self._file(thumb(f, to_int(q.get("s"))) if not str(f).startswith(str(CUSTOM_ART_DIR)) else f)
            if p.startswith("/art/artist/"):
                a = app.lib.artist(p.rsplit("/", 1)[1])
                f = app.info.artist_photo_path(a) if a else None
                if not f:
                    return self._send(404, b"", headers={"Cache-Control": "no-store"})
                return self._file(thumb(f, to_int(q.get("s"))))
            if p == "/api/album_info":
                a = app.lib.album(q.get("id", ""))
                if not a:
                    return self._json({"error": "not found"}, 404)
                if not app.info.enabled():
                    return self._json({})
                r = dict(app.info.album_details(a) or {})
                r["hasArt"] = bool(app.info.album_art_path(a, allow_online=False))
                return self._json(r)
            if p == "/api/artist_info":
                a = app.lib.artist(q.get("id", ""))
                if not a:
                    return self._json({"error": "not found"}, 404)
                r = dict(app.info.artist_info(a) or {})
                r["hasPhoto"] = (ART_DIR / f"ar_{a['id']}.img").exists()
                return self._json(r)
            if p == "/api/lyrics":
                t = app.lib.track(q.get("id", ""))
                if not t:
                    return self._json({"error": "not found"}, 404)
                return self._json(app.info.lyrics(t))
            if p.startswith("/audio/"):
                return self._audio(p.rsplit("/", 1)[1], q)
            return self._send(404, b"not found", "text/plain")

        def _audio(self, tid, q):
            log_line(f"song {tid} from {self.client_address[0]}: " + " ".join(f"{k}={v}" for k, v in q.items() if k != "k")
                     + (" range=" + self.headers.get("Range") if self.headers.get("Range") else "")
                     + (" converter=yes" if find_ffmpeg() else " converter=MISSING"))
            t = app.lib.track(tid)
            if not t:
                return self._send(404, b"", headers={"X-Error": "notinlib"})
            path = t["p"]
            jump = 0
            if q.get("tc") and not find_ffmpeg() and os.path.splitext(path)[1].lower() in PHONE_PLAYS:
                if path.lower().endswith(".mp3") and float(q.get("start") or 0) > 0 and t.get("du"):
                    jump = float(q["start"]) / t["du"]   # can't convert right now: start an MP3 about the right spot
                q = {}                                   # the original plays on phones anyway
            if q.get("tc"):
                return self._transcode(path, float(q.get("start") or 0), to_int(q.get("br")) or 320)
            try:
                size = os.path.getsize(path)
            except OSError:
                return self._send(404, b"", headers={"X-Error": "offline"})
            ext = os.path.splitext(path)[1].lower()
            ctype = MIME.get(ext, "application/octet-stream")
            start, end = 0, size - 1
            if jump:
                start = min(size - 1, int(size * min(jump, 0.999)))
            rng = None if jump else self.headers.get("Range")
            code = 200
            if rng:
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                if m:
                    if m.group(1):
                        start = int(m.group(1))
                        if m.group(2):
                            end = min(int(m.group(2)), size - 1)
                    elif m.group(2):
                        start = max(0, size - int(m.group(2)))
                    code = 206
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            try:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                if code == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if self.command == "HEAD":
                    return
                with open(path, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = f.read(min(262144, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (ConnectionError, OSError):
                pass

        def _transcode(self, path, start, br=320):
            ff = find_ffmpeg()
            if not ff:
                return self._send(415, b"", headers={"X-Error": "This song's format needs converting, and the converter isn't set up on your PC - restart Music Guide with Music Guide.bat"})
            cmd = [ff, "-hide_banner", "-loglevel", "error"]
            if start > 0:
                cmd += ["-ss", f"{start:.2f}"]
            cmd += ["-i", path, "-vn", "-map", "0:a:0", "-c:a", "libmp3lame", "-b:a", f"{max(64, min(br, 320))}k", "-f", "mp3", "-"]
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NOWIN)
            except OSError:
                return self._send(500, b"")
            try:
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                while True:
                    chunk = proc.stdout.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (ConnectionError, OSError):
                pass
            finally:
                try:
                    proc.kill()
                except Exception:
                    pass

        def do_POST(self):
            u = urllib.parse.urlparse(self.path)
            p = u.path
            b = self._body()                             # always read it, even when the answer is "no"
            if p == "/api/pair/request" and self._lan():
                import secrets
                with PAIR_LOCK:
                    for k in [k for k, r in PAIRS.items() if time.time() - r["at"] > 300]:
                        PAIRS.pop(k, None)
                    if sum(1 for r in PAIRS.values() if r["state"] == "pending") >= 3:
                        return self._json({"error": "Too many phones asking at once - try again in a minute"}, 429)
                    rid, sec = secrets.token_hex(6), secrets.token_urlsafe(16)
                    PAIRS[rid] = {"device": str(b.get("device") or "Phone")[:60], "secret": sec, "state": "pending",
                                  "token": None, "at": time.time(), "ip": self.client_address[0]}
                _show_window()
                return self._json({"id": rid, "secret": sec, "window": App.window is not None})
            if not self._key_ok({k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}):
                return self._denied()
            if self._local():
                if p == "/api/pair/answer":
                    with PAIR_LOCK:
                        r = PAIRS.get(b.get("id", ""))
                        if r and r["state"] == "pending":
                            if b.get("allow"):
                                r["token"] = app.add_device(r["device"])["token"]
                                r["state"] = "allowed"
                            else:
                                r["state"] = "denied"
                    return self._json({"ok": True})
                if p == "/api/phone/remove":
                    app.config["devices"] = [d for d in app.config.get("devices", []) if d.get("id") != b.get("id")]
                    app.save_config()
                    return self._json({"ok": True})
                if p == "/api/phone/rename":
                    for d in app.config.get("devices", []):
                        if d.get("id") == b.get("id"):
                            d["name"] = str(b.get("name") or d["name"])[:60]
                    app.save_config()
                    return self._json({"ok": True})
                if p == "/api/away/on":
                    app.config["away"] = True
                    if "manual" in b:
                        app.config["awayManual"] = bool(b["manual"])
                    app.save_config()
                    if not getattr(app, "cert_fp", ""):
                        return self._json({"state": "error", "detail": AWAY.get("detail") or "The secure connection isn't running."})
                    return self._json(dict(away_refresh(app), url=away_url(app)))
                if p == "/api/away/off":
                    away_off(app)
                    return self._json({"ok": True})
                if p == "/api/phone/startup":
                    set_startup(bool(b.get("on")))
                    return self._json({"ok": True, "on": startup_on()})
                if p == "/api/phone/keep":
                    app.config["keepForPhone"] = bool(b.get("on"))
                    app.save_config()
                    return self._json({"ok": True})
                if p == "/api/phone/firewall":
                    return self._json(firewall_fix())
                if p == "/api/quit":                     # the app window taking over from the background copy
                    threading.Thread(target=lambda: (time.sleep(0.3), os._exit(0)), daemon=True).start()
                    return self._json({"ok": True})
            if not self._local() and p in ("/api/pick_folder", "/api/reveal", "/api/vlc", "/api/show", "/api/fullscreen",
                                            "/api/library/add", "/api/library/remove", "/api/set_cover"):
                return self._json({"error": "Do that on the music PC itself"}, 403)
            if p == "/api/library/add":
                return self._json(app.add_library(b.get("path"), b.get("name", "")))
            if p == "/api/library/remove":
                app.config["libraries"] = [l for l in app.config["libraries"] if pkey(l["path"]) != pkey(b.get("path", ""))]
                app.save_config()
                with app.lib.lock:
                    app.lib.files = {k: v for k, v in app.lib.files.items()
                                     if any(under(k, l["path"]) for l in app.config["libraries"])}
                app.lib.build()
                app.lib.save()
                return self._json({"ok": True})
            if p == "/api/library/rename":
                for l in app.config["libraries"]:
                    if pkey(l["path"]) == pkey(b.get("path", "")):
                        l["name"] = b.get("name") or l["name"]
                app.save_config()
                return self._json({"ok": True})
            if p == "/api/pick_folder":
                return self._json(app.pick_folder())
            if p == "/api/rescan":
                return self._json({"ok": app.lib.scan()})
            if p == "/api/settings":
                for k in ("online", "lyrics", "lib", "artistsAll", "sort", "crossfade", "theme"):
                    if k in b:
                        app.config[k] = b[k]
                app.save_config()
                return self._json({"ok": True})
            if p == "/api/playlist_picture":
                return self._json(app.playlist_picture(b.get("id", ""), b.get("data", "")))
            if p == "/api/user":
                with app.ulock:
                    if isinstance(b.get("playlists"), list):  # a device that hasn't heard about a new playlist picture yet keeps it
                        old = {x.get("id"): x.get("img") for x in app.user.get("playlists", []) if x.get("img")}
                        for x in b["playlists"]:
                            if isinstance(x, dict) and not x.get("img") and old.get(x.get("id")) \
                                    and (PL_ART_DIR / f"pl_{x.get('id')}.jpg").is_file():
                                x["img"] = old[x["id"]]
                    for k in ("playlists", "pins", "player"):
                        if k in b:
                            app.user[k] = b[k]
                app.save_user()
                return self._json({"ok": True})
            if p == "/api/set_cover":
                return self._json(app.set_cover(b.get("id")))
            if p == "/api/find_art":
                for rec in app.info.cache["album"].values():
                    if rec.get("miss"):
                        rec["at"] = 0                    # forget earlier misses
                app.info.queue_missing_art()
                return self._json({"ok": True, "queued": app.info.queued()})
            if p == "/api/kind":
                with app.ulock:
                    kinds = app.user.setdefault("kinds", {})
                    if b.get("kind") in ("album", "single", "ep"):
                        kinds[b.get("id")] = b["kind"]
                    else:
                        kinds.pop(b.get("id"), None)
                app.save_user()
                app.lib.build()
                return self._json({"ok": True})
            if p == "/api/vlc":
                return self._json(app.vlc(b.get("ids") or []))
            if p == "/api/reveal":
                return self._json(app.reveal(b.get("id"), b.get("folder")))
            if p == "/api/export":
                return self._json(app.export_playlist(b.get("id")))
            if p == "/api/refetch":
                kind, oid = b.get("kind"), b.get("id")
                if kind == "album":
                    app.info.cache["album"].pop(oid, None)
                    try:
                        (ART_DIR / f"al_{oid}.img").unlink()
                    except OSError:
                        pass
                    for d in ART_DIR.glob(f"t*/al_{oid}.img"):
                        try:
                            d.unlink()
                        except OSError:
                            pass
                    a = app.lib.album(oid)
                    if a and b.get("online"):
                        app.info.album_online(a)
                elif kind == "artist":
                    app.info.cache["artist"].pop(oid, None)
                app.info.rev += 1
                app.info.save()
                return self._json({"ok": True})
            if p == "/api/show":
                _show_window()
                return self._json({"ok": True})
            if p == "/api/fullscreen":
                if App.window:
                    App.window.toggle_fullscreen()
                return self._json({"ok": True})
            return self._json({"error": "unknown"}, 404)

    return H


def _show_window():
    w = App.window
    if not w:
        return
    try:
        w.restore()
        w.show()
        w.on_top = True
        w.on_top = False
    except Exception:
        pass


def _ping_local():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/ping", timeout=1.5) as r:
            info = json.loads(r.read())
            return info if info.get("app") == APP_NAME else None
    except Exception:
        return None


def _post_local(path):
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=b"{}", method="POST")
        urllib.request.urlopen(req, timeout=2).read()
        return True
    except Exception:
        return False


def _already_running():
    """Another copy with a window: bring it forward. The no-window copy kept for the phone: ask it to step aside."""
    info = _ping_local()
    if not info:
        return False
    if info.get("background") or info.get("version") != VERSION:     # older copy still running: this one takes over
        _post_local("/api/quit")
        for _ in range(40):
            time.sleep(0.15)
            if not _ping_local():
                break
        return False
    return _post_local("/api/show")


def _bind(app, tries=40):
    """Listen on the home network too (so the phone can connect); fall back to this PC only."""
    for attempt in range(tries):
        for host in ("0.0.0.0", "127.0.0.1"):
            try:
                return ThreadingHTTPServer((host, PORT), make_handler(app))
            except OSError:
                continue
        time.sleep(0.5 if attempt < 30 else 5)
    return ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))


def main():
    if BACKGROUND:
        return run_background()
    if "--replace" not in sys.argv and _already_running():
        return
    app = App()
    server = _bind(app, tries=8)
    start_away(app)
    threading.Thread(target=ensure_ffmpeg, daemon=True).start()
    try:
        import mutagen
        log_line(f"Tag reader ready (mutagen {mutagen.version_string})")
    except Exception as e:
        log_line(f"Tag reader MISSING: {e}")
    server.daemon_threads = True
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    if app.config["libraries"]:
        app.lib.scan()                                   # quick check for new / changed files
    if "--no-window" in sys.argv:
        print(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            return
    try:
        import webview
    except ImportError:
        print("pywebview not installed - opening in your browser instead.")
        webbrowser.open(url)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        return
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = (
        os.environ.get("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", "") + " --autoplay-policy=no-user-gesture-required").strip()
    title = f"{APP_NAME} {VERSION}" + ("" if FROZEN else " (test copy)")
    App.window = webview.create_window(title, url, width=1440, height=920, maximized=True,
                                       min_size=(960, 620), background_color="#0a0b10")
    webview.start(private_mode=False, storage_path=str(DATA_DIR / "webview"))
    try:
        app.save_user()
        app.info.save()
    except Exception:
        pass
    # window closed: keep serving paired phones with a copy that has no window
    if app.config.get("keepForPhone", True) and app.config.get("devices"):
        try:
            server.server_close()
            kw = {"creationflags": 0x00000008 | 0x00000200} if os.name == "nt" else {"start_new_session": True}
            subprocess.Popen(_self_cmd("--background"), close_fds=True, **kw)
        except Exception:
            pass
    os._exit(0)


def start_away(app):
    start_https(app)
    threading.Thread(target=away_loop, args=(app,), daemon=True).start()


def run_background():
    """No window: serves the phone app (home Wi-Fi and the away-from-home link). Started when the window closes,
    or when Windows starts if that's switched on. Opening the app takes over from it."""
    if _ping_local():
        return                                           # the app (or another background copy) is already serving
    log = DATA_DIR / "phone.log"
    if sys.stdout is None or "pythonw" in sys.executable.lower() or FROZEN:
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            sys.stdout = sys.stderr = open(log, "a", encoding="utf-8", buffering=1)
        except OSError:
            pass
    app = App()
    server = _bind(app)
    server.daemon_threads = True
    start_away(app)
    threading.Thread(target=ensure_ffmpeg, daemon=True).start()
    try:
        import mutagen
        log_line(f"Tag reader ready (mutagen {mutagen.version_string})")
    except Exception as e:
        log_line(f"Tag reader MISSING: {e}")
    print(time.strftime("%Y-%m-%d %H:%M:%S"), f"Music Guide {VERSION} serving the phone on port {server.server_address[1]}")
    if app.config["libraries"]:
        app.lib.scan()

    def rescan_loop():                                   # pick up new music by itself every 30 minutes
        while True:
            time.sleep(1800)
            try:
                app.lib.scan()
            except Exception:
                pass
    threading.Thread(target=rescan_loop, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
