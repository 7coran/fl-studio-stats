#!/usr/bin/env python3
"""FL Studio Stats - your FL Studio stats + one-key plugin loading.

Windows, Python 3.8+, standard library only.
  GUI:  python flkit.py
  CLI:  python flkit.py scan|import|preview|apply|restore --help
"""
import argparse
import csv
import ctypes
import datetime as dt
import errno
import functools
import json
import os
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
from collections import defaultdict

APP = "FL Studio Stats"
VERSION = "1.3.0"
FROZEN = getattr(sys, "frozen", False)          # running as the packaged .exe
HERE = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
if FROZEN and os.name == "nt":
    _default_data = os.path.join(os.environ.get("APPDATA", HERE), "FL Studio Stats")
    os.makedirs(_default_data, exist_ok=True)
else:
    _default_data = HERE
DATA_DIR = os.environ.get("FLKIT_HOME", _default_data)
CONFIG_PATH = os.path.join(DATA_DIR, "flkit_config.json")
CACHE_PATH = os.path.join(DATA_DIR, "flkit_cache.json")
KINDS = ("Effects", "Generators")

# Hotkeys: hand-optimal order (left hand / WASD first). C S T M P are FL's own menu keys.
RESERVED = "CSTMP"
KEY_ORDER = "DWAEFQRXZ2314GVB5HY6UJN7IK8OL90"
assert len(set(KEY_ORDER)) == 31 and not set(KEY_ORDER) & set(RESERVED)

CATEGORIES = {
    "Effects": ["Creative", "Delay", "Dynamics", "EQ & Filter", "Modulation", "Other FX",
                "Reverb", "Saturation", "Stereo & Utility", "Vocal & Pitch", "Tools"],
    "Generators": ["Drums", "MIDI & Utility", "Samplers & ROMplers", "Synths", "Tools"],
}
SPECIAL = {"Tools", "Not Noise"}              # shown after the normal folders ("›› ")

DEFAULTS = {
    "projects_dirs": [],
    "include_backups": False,
    "db": "",
    "keys": {"Effects": {}, "Generators": {}},
    "folders": {},                   # plugin id -> category (overrides the rules)
    "style": "Mixed symbols  ° ※ ⊕ □ ☆",
    "custom_chars": "◇◆○●",
    "sep": " · ",
    "equalise": True,
    "strip_fruity": False,
    "shorten_vendor": False,
    "font": "Segoe UI",
    "px": 0,                         # 0 = from Windows DPI
    "vendor_subfolders": ["Antares", "FabFilter", "iZotope"],
    "vendor_folders": {"Kilohearts": "Kilohearts"},
    "ignore": ["Fruity Wrapper"],
    "prefer_format": ["VST3", "CLAP", "VST"],
}


# ===========================================================================
# Config / paths
# ===========================================================================
def wine_prefixes():
    """Wine/Bottles/Lutris prefixes that may hold FL Studio (Linux, macOS)."""
    home = os.path.expanduser("~")
    cands = [os.environ.get("WINEPREFIX", ""), os.path.join(home, ".wine")]
    for pat in (".local/share/bottles/bottles", "Games", ".var/app/com.usebottles.bottles/data/bottles/bottles",
                ".local/share/lutris/prefixes", ".PlayOnLinux/wineprefix"):
        base = os.path.join(home, pat)
        if os.path.isdir(base):
            cands += [os.path.join(base, d) for d in os.listdir(base)]
    return [p for p in cands if p and os.path.isdir(os.path.join(p, "drive_c"))]


def documents_dir():
    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(1024)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:
                return buf.value
        except Exception:
            pass
        return os.path.join(os.path.expanduser("~"), "Documents")
    # Linux/macOS: FL under Wine keeps Image-Line in the prefix's Documents (often linked to ~/Documents)
    found = []
    for pre in wine_prefixes():
        users = os.path.join(pre, "drive_c", "users")
        for u in (os.listdir(users) if os.path.isdir(users) else []):
            for docs in ("Documents", "My Documents"):
                p = os.path.join(users, u, docs)
                if os.path.isdir(os.path.join(p, "Image-Line")):
                    found.append(p)
    home_docs = os.path.join(os.path.expanduser("~"), "Documents")
    if os.path.isdir(os.path.join(home_docs, "Image-Line")) or not found:
        return home_docs
    return found[0]


def open_path(path, reveal=False):
    """Open a file (or its folder) with the system's default app."""
    if os.name == "nt":
        if reveal:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        else:
            os.startfile(path)
        return
    target = os.path.dirname(path) if reveal else path
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        subprocess.Popen([opener, target])
    except OSError:
        pass


def fl_data_dir():
    """FL's "FL Studio" data folder: where its settings say, else Documents."""
    cands = []
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Image-Line\Shared\Paths") as k:
                i = 0
                while True:
                    v = winreg.EnumValue(k, i)[1]
                    i += 1
                    if isinstance(v, str):
                        cands += [os.path.join(v, "FL Studio"), v, os.path.join(v, "Image-Line", "FL Studio")]
        except OSError:
            pass
    cands.append(os.path.join(documents_dir(), "Image-Line", "FL Studio"))
    return next((c for c in cands if os.path.isdir(os.path.join(c, "Presets", "Plugin database", "Installed"))),
                cands[-1])


def default_db():
    return os.path.join(fl_data_dir(), "Presets", "Plugin database")


def default_projects():
    return os.path.join(fl_data_dir(), "Projects")


def backups_root(db):
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.normpath(db)))),
                        "Plugin database backups")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def load_config(path=CONFIG_PATH):
    cfg = json.loads(json.dumps(DEFAULTS))
    saved = load_json(path, {})
    if isinstance(saved, dict):                   # ignore values of the wrong type (hand edits, old versions)
        for k, v in saved.items():
            if k not in DEFAULTS or isinstance(v, type(DEFAULTS[k])) or (k == "px" and isinstance(v, int)):
                cfg[k] = v
    if cfg["style"] not in STYLES:                # e.g. a style removed since
        cfg["style"] = DEFAULTS["style"]
    for k in KINDS:
        if not isinstance(cfg["keys"].get(k), dict):
            cfg["keys"][k] = {}
    cfg["db"] = cfg["db"] or default_db()
    cfg["projects_dirs"] = cfg["projects_dirs"] or [default_projects()]
    return cfg


def screen_px():
    """FL's menu text in pixels: 9 pt at the current display DPI."""
    dpi = 96
    if os.name == "nt":
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
        except Exception:
            pass
    else:
        try:
            dpi = int(os.environ.get("FLKIT_DPI", "0")) or 96
        except ValueError:
            pass
    return max(8, round(9 * dpi / 72))


# ===========================================================================
# FLP parsing (project time + plugins)
# ===========================================================================
EV_VERSION, EV_INSERT, EV_INTERNAL, EV_TIME, EV_TEMPO, EV_PLUGIN_DATA = 199, 236, 201, 237, 156, 213
VST_NAME, VST_PATH, VST_VENDOR = 54, 55, 56
NOT_PLUGINS = {"", "Fruity NoteBook", "Fruity NoteBook 2", "Fruity Wrapper"}
# FL 25+ writes event 172 as a flag byte + 2 or 4 bytes; the standard id ranges get it wrong.
QUIRK_SIZES = {172: {0: 5, 1: 3}}
DELPHI_EPOCH = dt.datetime(1899, 12, 30)


class FLPError(Exception):
    pass


def iter_events(data):
    if data[:4] != b"FLhd":
        raise FLPError("not an FL Studio project")
    p = 8 + struct.unpack_from("<I", data, 4)[0]
    if data[p:p + 4] != b"FLdt":
        raise FLPError("no data chunk")
    p += 8
    end = len(data)
    while p < end:
        eid = data[p]
        p += 1
        if eid < 64:
            size = 1
        elif eid < 128:
            size = 2
        elif eid < 192:
            size = 4
        else:
            size = shift = 0
            while True:
                if p >= end:
                    raise FLPError("truncated")
                c = data[p]
                p += 1
                size |= (c & 0x7F) << shift
                shift += 7
                if not c & 0x80:
                    break
        if eid in QUIRK_SIZES and p < end:
            size = QUIRK_SIZES[eid].get(data[p], size)
        if p + size > end:
            raise FLPError("truncated")
        yield eid, data[p:p + size]
        p += size


PATH_RE = re.compile(rb"([A-Za-z]:[\\/][^\x00-\x1f\"*?<>|]{1,240}?\.(?:dll|vst3|clap))", re.I)


def _records(blob, start):
    info, p = {}, start
    while p + 12 <= len(blob):
        rid, n = struct.unpack_from("<IQ", blob, p)
        p += 12
        if rid > 10000 or n > len(blob) - p:
            return None
        if rid in (VST_NAME, VST_PATH, VST_VENDOR):
            info[rid] = blob[p:p + n].split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        p += n
    return info


def parse_wrapper(blob):
    if len(blob) < 16:
        return {}
    for start in (4, 0, 8):
        info = _records(blob, start)
        if info and info.get(VST_NAME):
            return info
    for raw in (blob, blob.replace(b"\x00", b"")):
        m = PATH_RE.search(raw)
        if m:
            pth = m.group(1).decode("utf-8", "replace")
            return {VST_NAME: re.split(r"[\\/]", pth)[-1].rsplit(".", 1)[0], VST_PATH: pth}
    return {}


def _valid_time(created, spent):
    return 30000 < created < 80000 and 0 <= spent < 3650


def project_info(path):
    """-> dict(version, created, spent_h, plugins=[(name, vendor, role)])"""
    with open(path, "rb") as f:
        data = f.read()
    utf16, in_mixer = True, False
    version, created, spent, bpm = "", None, None, None
    plugins, wrappers, named = [], defaultdict(int), defaultdict(int)
    others = []                    # other data events, only parsed if some VST stays unnamed
    events = iter_events(data)
    first = next(events, None)     # a bad header raises here, before anything is read
    def lenient():
        if first:
            yield first
        try:
            yield from events
        except FLPError:           # damaged or unknown tail: keep what was read
            return
    for eid, val in lenient():
        role = "Effect" if in_mixer else "Instrument"
        if eid == EV_VERSION:
            version = val.split(b"\x00", 1)[0].decode("ascii", "replace")
            try:
                utf16 = tuple(int(x) for x in version.split(".")[:2]) >= (11, 5)
            except ValueError:
                pass
        elif eid == EV_TIME and len(val) >= 16 and created is None:
            c, s = struct.unpack_from("<dd", val)
            if _valid_time(c, s):
                created, spent = c, s
        elif eid == EV_TEMPO and bpm is None and len(val) == 4:
            bpm = struct.unpack("<I", val)[0] / 1000
        elif eid == EV_INSERT:
            in_mixer = True
        elif eid == EV_INTERNAL:
            raw = val.decode("utf-16-le" if utf16 else "latin-1", "replace")
            name = raw.split("\x00", 1)[0].strip()
            if name == "Fruity Wrapper":
                wrappers[role] += 1
            elif name not in NOT_PLUGINS:
                plugins.append((name, "Image-Line", role))
        elif eid == EV_PLUGIN_DATA and len(val) >= 16:
            info = parse_wrapper(val)
            if info.get(VST_NAME):
                plugins.append((info[VST_NAME].replace(" (failed to load)", "").strip(),
                                info.get(VST_VENDOR, ""), role))
                named[role] += 1
        elif eid >= 210 and len(val) >= 16:
            others.append((val, role))
    if any(wrappers[r] > named[r] for r in wrappers):    # older layouts: look in the other blobs
        for val, role in others:
            if wrappers[role] <= named[role]:
                continue
            info = parse_wrapper(val)
            if info.get(VST_NAME):
                plugins.append((info[VST_NAME].replace(" (failed to load)", "").strip(),
                                info.get(VST_VENDOR, ""), role))
                named[role] += 1
    if created is None:                                   # stream desync: scan raw bytes
        for m in re.finditer(rb"\xed\x10", data):
            if m.end() + 16 <= len(data):
                c, s = struct.unpack_from("<dd", data, m.end())
                if _valid_time(c, s):
                    created, spent = c, s
                    break
    for role in wrappers:
        plugins += [("Unknown VST", "", role)] * max(0, wrappers[role] - named[role])
    return {
        "version": version,
        "created": (DELPHI_EPOCH + dt.timedelta(days=created)).isoformat(timespec="minutes")
        if created else "",
        "cid": repr(created) if created else "",
        "spent_h": round(spent * 24, 4) if spent is not None else None,
        "plugins": plugins,
        "bpm": bpm if bpm and 10 < bpm < 1000 else None,
    }


def is_backup(path):
    low = path.lower().replace("\\", "/")
    base = os.path.basename(low)
    return "/backup/" in low or "(autosaved" in base or "(overwritten " in base or base.startswith("~")


def walk_flps(folders):
    """Every .flp under the folders: [(path, mtime, size)]. One pass with os.scandir, whose
    entries already carry the file times on Windows (no extra call per file)."""
    out, seen = [], set()

    def add(path, st):
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            out.append((path, st.st_mtime, st.st_size))

    def walk(d):
        try:
            it = os.scandir(d)
        except OSError:
            return
        with it:
            for e in it:
                try:
                    if e.is_dir(follow_symlinks=False):
                        walk(e.path)
                    elif e.name.lower().endswith(".flp") and e.is_file():
                        add(e.path, e.stat())
                except OSError:
                    pass
    for top in folders:
        if os.path.isfile(top) and top.lower().endswith(".flp"):
            try:
                add(top, os.stat(top))
            except OSError:
                pass
        else:
            walk(top)
    return out


def find_flps(folders, include_backups=False):
    for path, _mt, _sz in walk_flps(folders):
        if include_backups or not is_backup(path):
            yield path


def scan_projects(folders, include_backups=False, progress=None, cache_path=CACHE_PATH, saves=None):
    """Read every project (cached by mtime+size). If `saves` is a list, every save FL made
    (projects + Backup copies) is appended to it as (path, mtime), from the same walk."""
    cache = load_json(cache_path, {}) if cache_path else {}
    entries = walk_flps(folders)
    if saves is not None:
        saves.extend((p, mt) for p, mt, _sz in entries)
    files = [e for e in entries if include_backups or not is_backup(e[0])]
    out, errors, fresh = [], [], {}
    for i, (path, mtime, size) in enumerate(files):
        try:
            sig = [mtime, size]
            hit = cache.get(path) if isinstance(cache, dict) else None
            if (isinstance(hit, list) and len(hit) == 2 and hit[0] == sig and isinstance(hit[1], dict)
                    and "cid" in hit[1]):
                info = hit[1]
            else:
                info = project_info(path)
            fresh[path] = [sig, info]
            out.append(dict(info, path=path, saved=dt.datetime.fromtimestamp(mtime)
                            .isoformat(timespec="minutes")))
        except (OSError, FLPError, struct.error, ValueError) as e:
            errors.append((path, str(e)))
        if progress and (i % 10 == 0 or i == len(files) - 1):
            progress(i + 1, len(files))
    if cache_path:
        try:
            save_json(cache_path, fresh)
        except OSError:
            pass
    return out, errors


def _nicer(a, b):
    """Of two spellings of one plugin, the more readable ("Serum 2" over "Serum2", "SKY Keys" over "SKY_Keys")."""
    score = lambda n: (n.count(" ") - n.count("_"), -n.count("."), len(n))  # noqa: E731
    return a if score(a) >= score(b) else b


def usage_stats(projects):
    """name -> dict(projects, uses, fx, inst, vendor, last). Spellings that differ only in
    spaces/punctuation/case are one plugin."""
    st = {}
    for i, pr in enumerate(projects):
        for name, vendor, role in pr["plugins"]:
            k = norm(name) or name
            s = st.get(k)
            if s is None:
                s = st[k] = {"name": name, "projects": 0, "uses": 0, "fx": 0, "inst": 0, "vendor": "", "last": "",
                             "in": {"fx": set(), "inst": set()}}
            s["name"] = _nicer(s["name"], name)
            s["uses"] += 1
            r = "fx" if role == "Effect" else "inst"
            s[r] += 1
            s["in"][r].add(i)
            s["vendor"] = s["vendor"] or vendor
            s["last"] = max(s["last"], pr["saved"])
    for s in st.values():
        s["projects"] = len(s["in"]["fx"] | s["in"]["inst"])
    return {s.pop("name"): s for s in st.values()}


def own_hours(projects):
    """path -> hours to count. "Save as" and backup copies carry the song's time counter (and its
    creation time) along, so within such a group each file only adds what it has over the one before."""
    groups, out = defaultdict(list), {}
    for pr in projects:
        groups[pr.get("cid") or pr["path"]].append((pr["spent_h"] or 0, pr["path"]))
    for g in groups.values():
        done = 0
        for h, path in sorted(g):
            out[path] = h - done
            done = h
    return out


def fmt_hours(h):
    if h is None:
        return "–"
    m = int(round(h * 60))
    return f"{m // 60}:{m % 60:02d}"


# ===========================================================================
# Stats dashboard (computed locally, nothing uploaded)
# ===========================================================================
SAVE_TAG = re.compile(r"\s*\((?:overwritten|autosaved)\b.*\)$", re.I)


def collect_saves(folders):
    """Every save FL made (projects + Backup copies): [(path, mtime)]. Stat only, no parsing."""
    return [(p, mt) for p, mt, _sz in walk_flps(folders)]


def compute_dashboard(projects, saves, stats, today=None, plugins=None, year=None):
    """`plugins` (optional, from load_installed): label plugins with their installed names.
    `year`: only what happened in that year (projects = those saved in it)."""
    today = today or dt.date.today()
    by_key = {}
    for pr in projects:
        d, f = os.path.split(pr["path"])
        by_key[(os.path.normcase(d), os.path.splitext(f)[0].casefold())] = pr["path"]
    events = defaultdict(list)                     # project path -> save times
    times = []
    for path, mt in saves:
        times.append(mt)
        d, f = os.path.split(path)
        stem = os.path.splitext(f)[0]
        if os.path.basename(d).lower() == "backup":
            key = (os.path.normcase(os.path.dirname(d)), SAVE_TAG.sub("", stem).casefold())
        else:
            key = (os.path.normcase(d), stem.casefold())
        if key in by_key:
            events[by_key[key]].append(mt)
    # spread each project's FL-measured time over the days it was saved on
    daily, own, active = defaultdict(float), own_hours(projects), defaultdict(set)
    for pr in projects:
        h = own[pr["path"]]
        ev = events.get(pr["path"]) or [dt.datetime.fromisoformat(pr["saved"]).timestamp()]
        for t in ev:
            day = dt.date.fromtimestamp(t)
            daily[day] += h / len(ev)
            active[day.year].add(pr["path"])
    if not times:                                  # no save history found: use each project's last save
        times = [dt.datetime.fromisoformat(pr["saved"]).timestamp() for pr in projects]
    years = sorted(set(active) | {dt.date.fromtimestamp(t).year for t in times}, reverse=True)
    days = sorted({dt.date.fromtimestamp(t) for t in times})
    cur = 0
    if days and (today - days[-1]).days <= 1:
        dset, d = set(days), days[-1]
        while d in dset:
            cur, d = cur + 1, d - dt.timedelta(days=1)
    if year:                                       # (the current streak above may have begun last year)
        projects = [pr for pr in projects if pr["path"] in active[year]]
        stats = usage_stats(projects)
        daily = {d: h for d, h in daily.items() if d.year == year}
        times = [t for t in times if dt.date.fromtimestamp(t).year == year]
    heat = [[0] * 24 for _ in range(7)]
    for t in times:
        x = dt.datetime.fromtimestamp(t)
        heat[x.weekday()][x.hour] += 1
    days = sorted({dt.date.fromtimestamp(t) for t in times})
    longest = run = 0
    prev = None
    for d in days:
        run = run + 1 if prev and (d - prev).days == 1 else 1
        longest, prev = max(longest, run), d
    sessions, last = [], None
    for t in sorted(times):
        if last is None or t - last > 45 * 60:
            sessions.append([t, t])
        else:
            sessions[-1][1] = t
        last = t
    monthly = defaultdict(float)
    for d, h in daily.items():
        monthly[(d.year, d.month)] += h
    tempos = [pr["bpm"] for pr in projects if pr.get("bpm")]
    index = PluginIndex(plugins) if plugins else None
    used = {"fx": defaultdict(set), "inst": defaultdict(set)}
    for n, s in stats.items():
        for role, kind in (("fx", "Effects"), ("inst", "Generators")):
            if n != "Unknown VST" and s["in"][role]:
                pid = index.match(n, kind) if index else None
                used[role][plugins[pid].name if pid else n] |= s["in"][role]
    fx, inst = (sorted(((n, len(v)) for n, v in used[r].items()), key=lambda t: (-t[1], t[0].lower()))
                for r in ("fx", "inst"))
    wd, hr = max(((w, h) for w in range(7) for h in range(24)), key=lambda t: heat[t[0]][t[1]], default=(0, 0))
    total = sum(daily.values()) if year else sum(own.values())
    longest_proj = max(projects, key=lambda p: p["spent_h"] or 0, default=None)
    return {
        "year": year, "years": years, "today": today, "daily": dict(daily),
        "heat": heat, "monthly": dict(monthly), "tempos": tempos,
        "fx": fx, "inst": inst, "total": total, "projects": len(projects), "active_days": len(days),
        "longest_streak": longest, "current_streak": cur, "sessions": len(sessions),
        "avg_session": (sum(b - a for a, b in sessions) / len(sessions) / 3600 + 0.25) if sessions else 0,
        "busiest": f"{'Mon Tue Wed Thu Fri Sat Sun'.split()[wd]} {hr:02d}:00" if times else "–",
        "longest_proj": (os.path.splitext(os.path.basename(longest_proj["path"]))[0], longest_proj["spent_h"])
        if longest_proj else ("–", 0),
        "saves": len(times),
    }


# one-hue (FL orange) sequential ramp on a dark surface; level 0 = no activity
DASH = {"bg": "#1e1f22", "panel": "#26282c", "empty": "#33363b", "ink": "#e9e9ea", "muted": "#9a9ca1",
        "grid": "#3a3d42", "ramp": ["#5a3a1a", "#8a5520", "#c07426", "#ee962f", "#ffc070"]}


def _level(v, cuts):
    return sum(v >= c for c in cuts)


def dashboard_shapes(d, W=1180):
    """Layout as primitives so the app canvas and the HTML card draw the same thing.
    ("rect", x, y, w, h, fill, tip) / ("text", x, y, str, px, color, anchor, bold)"""
    C, P, out = DASH, 20, []
    rect = lambda x, y, w, h, f, tip="": out.append(("rect", x, y, w, h, f, tip))  # noqa: E731
    text = lambda x, y, s, px=12, c=C["muted"], a="w", b=False: out.append(("text", x, y, s, px, c, a, b))  # noqa
    y = P
    tiles = [(fmt_hours(d["total"]), "hours in FL"), (str(d["projects"]), "projects"),
             (str(d["active_days"]), "active days"), (f"{d['longest_streak']} d", "longest streak"),
             (f"{d['current_streak']} d", "current streak") if not d["year"] or d["year"] == d["today"].year
             else (str(d["saves"]), "saves"), (str(d["sessions"]), "sessions"),
             (fmt_hours(d["avg_session"]), "avg session"), (d["busiest"], "busiest hour")]
    gap = 10
    tw = (W - 2 * P - gap * (len(tiles) - 1)) / len(tiles)
    for i, (v, lab) in enumerate(tiles):
        x = P + i * (tw + gap)
        rect(x, y, tw, 64, C["panel"])
        text(x + 12, y + 24, v, 20, C["ink"], b=True)
        text(x + 12, y + 48, lab, 11)
    y += 64 + 28

    # calendar: last 53 weeks, daily hours
    yr = d["year"]
    text(P, y, f"Hours per day — {yr or 'last 12 months'}", 13, C["ink"], b=True)
    y += 18
    end = min(d["today"], dt.date(yr, 12, 31)) if yr else d["today"]
    first = dt.date(yr, 1, 1) if yr else None
    start = first - dt.timedelta(days=first.weekday()) if yr else end - dt.timedelta(days=end.weekday() + 52 * 7)
    cell = min(16.0, (W - 2 * P - 34) / 54 - 3)      # a year can touch 54 weeks
    cuts = [0.01, 0.5, 1, 2, 4]
    gx = P + 34
    for i, lab in enumerate(["Mon", "", "Wed", "", "Fri", "", "Sun"]):
        if lab:
            text(P, y + 16 + i * (cell + 3) + cell / 2, lab, 10)
    last_m = None
    day = first or start
    while day <= end:
        wk = (day - start).days // 7
        x = gx + wk * (cell + 3)
        if day.month != last_m and day.day <= 7:
            text(x, y + 6, day.strftime("%b"), 10)
            last_m = day.month
        h = d["daily"].get(day, 0)
        lv = _level(h, cuts)
        rect(x, y + 16 + day.weekday() * (cell + 3), cell, cell, C["ramp"][lv - 1] if lv else C["empty"],
             f"{day:%a %d %b %Y} · {fmt_hours(h)}")
        day += dt.timedelta(days=1)
    ly = y + 16 + 7 * (cell + 3) + 6
    lx = W - P - 6 * (cell + 3) - 32
    text(lx - 4, ly + cell / 2, "Less", 10, a="e")
    for i, c in enumerate([C["empty"]] + C["ramp"]):
        rect(lx + i * (cell + 3), ly, cell, cell, c)
    text(lx + 6 * (cell + 3) + 2, ly + cell / 2, "More", 10)
    y = ly + cell + 26

    # day x hour heatmap  |  hours per month
    half = (W - 2 * P - 30) / 2
    text(P, y, "When you produce (saves by day and hour)", 13, C["ink"], b=True)
    text(P + half + 30, y, "Hours per month", 13, C["ink"], b=True)
    y += 18
    hx = P + 34
    cw = (half - 34) / 24 - 2
    mx = max((v for row in d["heat"] for v in row), default=0) or 1
    for w, lab in enumerate("Mon Tue Wed Thu Fri Sat Sun".split()):
        text(P, y + w * 20 + 8, lab, 10)
        for h in range(24):
            v = d["heat"][w][h]
            lv = 0 if not v else 1 + min(4, int(5 * (v / mx) ** 0.5))
            rect(hx + h * (cw + 2), y + w * 20, cw, 17, C["ramp"][lv - 1] if lv else C["empty"],
                 f"{lab} {h:02d}:00 · {v} saves")
    for h in (0, 6, 12, 18, 23):
        text(hx + h * (cw + 2) + cw / 2, y + 7 * 20 + 8, f"{h:02d}", 10, a="center")
    months = []
    m = (yr, 12) if yr else (end.year, end.month)
    for _ in range(12):
        months.insert(0, m)
        m = (m[0] - 1, 12) if m[1] == 1 else (m[0], m[1] - 1)
    vals = [d["monthly"].get(k, 0) for k in months]
    vm = max(vals) or 1
    bx, bh = P + half + 30, 7 * 20 - 4
    bw = half / 12 - 6
    for i, (k, v) in enumerate(zip(months, vals)):
        h = max(2, (bh - 12) * v / vm) if v else 0      # 12: room for the label
        x = bx + i * (bw + 6)
        rect(x, y + bh - h, bw, h, C["ramp"][3], f"{dt.date(k[0], k[1], 1):%b %Y} · {fmt_hours(v)}")
        text(x + bw / 2, y + bh + 12, dt.date(k[0], k[1], 1).strftime("%b"), 10, a="center")
        if v == vm and v:
            text(x + bw / 2, y + bh - h - 8, fmt_hours(v), 10, C["ink"], a="center")
    rect(bx, y + bh, half, 1, C["grid"])
    y += 7 * 20 + 40

    # top effects | top instruments | tempo
    col = (W - 2 * P - 60) / 3
    n = 12
    for ci, (title, rows) in enumerate((("Top effects (projects)", d["fx"][:n]),
                                         ("Top instruments (projects)", d["inst"][:n]))):
        x0 = P + ci * (col + 30)
        text(x0, y, title, 13, C["ink"], b=True)
        vm = max((v for _, v in rows), default=1) or 1
        lw = 150
        for i, (name, v) in enumerate(rows):
            yy = y + 20 + i * 20
            short = name[:22] + ("…" if len(name) > 22 else "")
            text(x0, yy + 7, short, 11, C["ink"])
            w = max(3, (col - lw - 36) * v / vm)
            rect(x0 + lw, yy, w, 14, C["ramp"][3], f"{name} · {v} projects")
            text(x0 + lw + w + 5, yy + 7, str(v), 10)
    x0 = P + 2 * (col + 30)
    text(x0, y, "Tempo (BPM)", 13, C["ink"], b=True)
    bins = list(range(60, 200, 10))
    counts = [sum(1 for t in d["tempos"] if b <= t < b + 10 or (b == 60 and t < 60) or (b == 190 and t >= 200))
              for b in bins]
    vm = max(counts) or 1
    bh, bw = n * 20 - 20, col / len(bins) - 3
    for i, (b, c) in enumerate(zip(bins, counts)):
        h = (bh - 12) * c / vm if c else 0
        x = x0 + i * (bw + 3)
        rect(x, y + 20 + bh - h, bw, h, C["ramp"][3], f"{b}–{b + 9} BPM · {c} projects")
        if c and c == vm:
            text(x + bw / 2, y + 20 + bh - h - 8, f"{b}–{b + 9}", 10, C["ink"], a="center")
        if b % 40 == 0:
            text(x, y + 20 + bh + 12, str(b), 10)
    rect(x0, y + 20 + bh, col, 1, C["grid"])
    y += 20 + n * 20 + 16
    text(P, y, f"Made with {APP} · github.com/7coran/fl-studio-stats · computed on this PC, nothing uploaded", 10)
    return out, y + 16


def dashboard_html(d, W=1180):
    shapes, H = dashboard_shapes(d, W)
    esc = lambda s: (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))  # noqa: E731
    parts = []
    for s in shapes:
        if s[0] == "rect":
            _, x, y, w, h, f, tip = s
            t = f"<title>{esc(tip)}</title>" if tip else ""
            parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="2" fill="{f}">{t}</rect>')
        else:
            _, x, y, st, px, c, a, b = s
            anchor = {"w": "start", "e": "end", "center": "middle"}[a]
            weight = ' font-weight="600"' if b else ""
            parts.append(f'<text x="{x:.1f}" y="{y:.1f}" font-size="{px}" fill="{c}" text-anchor="{anchor}" '
                         f'dominant-baseline="middle"{weight}>{esc(st)}</text>')
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>My FL Studio stats</title>'
            f'<style>body{{margin:0;background:{DASH["bg"]};font-family:"Segoe UI",system-ui,sans-serif}}'
            f'svg{{display:block;margin:24px auto;max-width:100%;height:auto}}rect:hover{{stroke:#fff;stroke-width:1}}'
            f'</style></head><body><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H:.0f}" width="{W}">'
            + "".join(parts) + "</svg></body></html>")


def dashboard_png(d, path, W=1180, scale=2):
    """The stats card as a picture. Needs Pillow (built into the downloads)."""
    from PIL import Image, ImageDraw, ImageFont
    shapes, H = dashboard_shapes(d, W)
    im = Image.new("RGB", (W * scale, int(H) * scale), DASH["bg"])
    dr, k = ImageDraw.Draw(im), scale
    regular = ["segoeui.ttf", "Inter-Regular.ttf", "NotoSans-Regular.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf",
               "arial.ttf"]
    bold = ["seguisb.ttf", "Inter-SemiBold.ttf", "NotoSans-Bold.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf",
            "arialbd.ttf"]
    other = ["msgothic.ttc", "malgun.ttf", "msjh.ttc", "msyh.ttc", "NotoSansCJK-Regular.ttc"]        # other scripts
    files = {b: [f for f in map(find_font, (bold if b else regular) + other) if f] for b in (False, True)}
    cover, fonts = {}, {}

    def font(st, px, b):
        pick = None
        for f in files[b]:
            if f not in cover:
                try:
                    cover[f] = TTF(f)
                except Exception:
                    cover[f] = None
            if cover[f] and all(cover[f].width(c) is not None for c in st):
                pick = f
                break
        pick = pick or next((f for f in files[b] if cover.get(f)), None)
        if (pick, px) not in fonts:
            fonts[(pick, px)] = ImageFont.truetype(pick, px * k) if pick else ImageFont.load_default()
        return fonts[(pick, px)]
    for s in shapes:
        if s[0] == "rect":
            _, x, y, w, h, fill, _tip = s
            if w > 0 and h > 0:
                box = [round(x * k), round(y * k), round((x + w) * k) - 1, round((y + h) * k) - 1]
                if min(w, h) > 6:
                    dr.rounded_rectangle(box, 2 * k, fill=fill)
                else:
                    dr.rectangle([box[0], box[1], max(box[2], box[0]), max(box[3], box[1])], fill=fill)
        else:
            _, x, y, st, px, c, a, b = s
            # baseline from the size, so every text on a row sits level whatever its letters
            dr.text((x * k, (y + px * 0.35) * k), str(st), font=font(str(st), px, b), fill=c,
                    anchor={"w": "ls", "e": "rs", "center": "ms"}[a])
    im.save(path)


def dashboard_summary(d):
    when = f" in {d['year']}" if d["year"] else ""
    fx = ", ".join(n.replace("Fruity ", "") for n, _ in d["fx"][:3])
    ins = ", ".join(n for n, _ in d["inst"][:3])
    return (f"{fmt_hours(d['total'])} hours in FL Studio{when} across {d['projects']} projects · {d['active_days']} active "
            f"days · longest streak {d['longest_streak']} days · busiest {d['busiest']} · top FX: {fx} · "
            f"top instruments: {ins}  ({APP}: github.com/7coran/fl-studio-stats)")


# ===========================================================================
# Plugin database
# ===========================================================================
def norm(s):
    """Compare key: letters and digits of any script, plus "+" (EFX and EFX+ are two plugins)."""
    s = re.sub(r"[^\w+]|_", "", s.lower())
    return s[:-3] if s.endswith("x64") and len(s) > 5 else s


def read_nfo(path):
    d = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if "=" in line:
                k, v = line.rstrip("\r\n").split("=", 1)
                d[k] = v
    return d


class Plugin:
    __slots__ = ("id", "kind", "fmt", "name", "vendor", "cat", "file", "nfo", "fst", "png", "folder")

    def __init__(self):
        self.vendor = self.cat = self.file = self.folder = ""
        self.nfo = self.png = None

    def __repr__(self):
        return f"<{self.id}>"


def load_installed(db, cfg):
    """Every plugin FL has scanned (Plugin database/Installed), one entry per name."""
    root = os.path.join(db, "Installed")
    if not os.path.isdir(root):
        raise FileNotFoundError(f"No 'Installed' folder in {db}")
    prefer = cfg.get("prefer_format", ["VST3", "CLAP", "VST"])
    rank = lambda fmt: prefer.index(fmt) if fmt in prefer else len(prefer)  # noqa: E731
    ignore = {norm(x) for x in cfg.get("ignore", [])}
    best = {}
    for kind in KINDS:
        base = os.path.join(root, kind)
        for dp, dirs, files in os.walk(base):
            rel = os.path.relpath(dp, base).replace("\\", "/")
            if rel.split("/")[0].lower() == "new":
                dirs[:] = []
                continue
            for fn in files:
                if not fn.lower().endswith(".nfo") or fn.lower() == "verifiedids.nfo":
                    continue
                stem = fn[:-4]
                fst = os.path.join(dp, stem + ".fst")
                if not os.path.exists(fst) or norm(stem) in ignore:
                    continue
                d = read_nfo(os.path.join(dp, fn))
                p = Plugin()
                p.kind, p.fmt, p.name = kind, rel.split("/")[0], stem
                p.id = f"{kind}/{rel}/{stem}" if rel != "." else f"{kind}/{stem}"
                p.vendor = d.get("ps_file_vendorname_0", "")
                p.cat = d.get("ps_file_category_0", "")
                p.file = d.get("ps_file_filename_0", "")
                p.nfo, p.fst = os.path.join(dp, fn), fst
                k = (kind, norm(stem))
                if k not in best or (rank(p.fmt), len(stem)) < (rank(best[k].fmt), len(best[k].name)):
                    best[k] = p                    # preferred format, then the plain name (not "_x64")
    # vendor-less aliases of real plugins (iZOzoneImager2 = Ozone Imager 2)
    norms = {n for (_k, n) in best}
    for k, p in list(best.items()):
        if not p.vendor and any(len(n) >= 6 and k[1].endswith(n) and 0 < len(k[1]) - len(n) <= 3 for n in norms):
            del best[k]
    out = {p.id: p for p in best.values()}
    add_menu_entries(db, out)
    return out


# FL's own menu folders, and its instruments that aren't plugins (so never under "Installed")
STOCK_FOLDERS = {"Controller", "Delay reverb", "Distortion", "Dynamics", "Filter", "Flanger", "Gain", "Misc", "Patcher",
                 "Visual", "Drum", "MIDI", "Sampler", "Synth classic", "Synth special"}
BUILT_IN = {"sampler": "Samplers & ROMplers", "layer": "Samplers & ROMplers", "audioclip": "MIDI & Utility",
            "automationclip": "MIDI & Utility"}


def menu_entries(base_dir):
    """Every entry in a set of FL menus (current ones or a backup), FL's "New" folder aside:
    (kind, folders, file stem, fst, nfo or None, png or None, Installed id or "")"""
    for kind in KINDS:
        base = os.path.join(base_dir, kind)
        for dp, dirs, files in os.walk(base):
            rel = os.path.relpath(dp, base)
            segs = [] if rel == "." else rel.replace("\\", "/").split("/")
            if segs and segs[0].lower() == "new":
                dirs[:] = []
                continue
            low = {f.lower(): os.path.join(dp, f) for f in files}
            for fn in files:
                if not fn.lower().endswith(".fst"):
                    continue
                nfo = low.get(fn[:-4].lower() + ".nfo")
                info = read_nfo(nfo) if nfo else {}
                m = re.search(r"Installed[\\/](.+)\.fst$", info.get("ps_presetfilename", ""), re.I)
                png = low.get(info.get("Bitmap", "").strip().lower()) or low.get(fn[:-4].lower() + ".png")
                yield (kind, segs, fn[:-4], os.path.join(dp, fn), nfo, png, m.group(1).replace("\\", "/") if m else "")


def entry_name(stem, segs):
    """A menu entry's plugin name without the hotkey (top level only) or symbol this app put in front."""
    m = None if segs else KEY_FILE.match(stem)
    if m:
        return stem[m.end():].strip()
    number = r"|\d{1,3}" if segs and segs[0].startswith("›") else ""       # numbered only in this app's folders
    m = re.match(r"^(?:[^\w\s(]|[\u2460-\u32bf]" + number + ")" + _WS + "+", stem)
    return stem[m.end():] if m else stem


def add_menu_entries(db, plugins):
    """Things in FL's menus that aren't scanned plugins: Sampler, Layer, the clips, presets people saved
    there, and FL's thumbnails. Adds them to `plugins`, so rebuilding the menus keeps them."""
    names = {(p.kind, norm(p.name)): p for p in plugins.values()}
    root = backups_root(db)
    oldest = [os.path.join(root, b) for b in reversed(list_backups(db))]
    pngs = {}
    for src in [db] + oldest[:1]:
        for kind, segs, stem, fst, nfo, png, pid in menu_entries(src):
            name = entry_name(stem, segs)
            p = plugins.get(pid) or names.get((kind, norm(name))) or names.get((kind, "fruity" + norm(name)))
            if png:
                pngs.setdefault((kind, norm(p.name if p else name)), png)
            built_in = BUILT_IN.get(norm(name))
            if pid or (src != db and not (built_in and kind == "Generators")):
                continue
            if p:                                          # FL's own or a customised entry: keep that version
                if src == db and p.fmt != "Menu" and not same_file(fst, p.fst):
                    p.fst, p.nfo = fst, nfo
                continue
            p = Plugin()
            p.kind, p.fmt, p.name, p.fst, p.nfo = kind, "Menu", name, fst, nfo
            p.id = f"{kind}/Menu/{name}"
            top = clean_segment(segs[0]) if segs else ""
            p.folder = built_in or (top if top not in STOCK_FOLDERS else "")
            plugins[p.id] = names[(kind, norm(name))] = p
    for p in plugins.values():
        p.png = pngs.get((p.kind, norm(p.name)))


def same_file(a, b):
    try:
        if os.path.getsize(a) != os.path.getsize(b):
            return False
        with open(a, "rb") as f, open(b, "rb") as g:
            return f.read() == g.read()
    except OSError:
        return False


def vendor_of(p):
    if p.vendor:
        return p.vendor
    low = (p.file + " " + p.name).lower()
    for v, pats in (("FabFilter", ["fabfilter", "pro-q", "pro-l", "pro-c", "saturn", "timeless"]),
                    ("Antares", ["antares", "auto-tune", "avox"]), ("iZotope", ["izotope", "rx ", "ozone"]),
                    ("Kilohearts", ["kilohearts", "khs "])):
        if any(x in low for x in pats):
            return v
    return ""


RULES = {
    "Effects": [
        ("Tools", r"notebook|big clock|razer|zgame|video"),
        ("Vocal & Pitch", r"auto-?tune|avox|harmony engine|mic mod|vocal|melodyne|newtone|pitch|tuner|"
                          r"vocod|humanoid|\brx\b|dxrevive|de-?ess|pro-ds|soundsoap|vovious"),
        ("Reverb", r"verb|plate|room|convolver|raum|supermassive|shimmer|spaces|domain|pro-r"),
        ("Delay", r"delay|echo|timeless|replika|spaced out|comeback"),
        ("Dynamics", r"comp|limit|maximus|\bott\b|gate|transient|squeeze|pro-[lcg]\b|pro-mb|supercharger|"
                     r"god particle|emphasis\b|aggressor|opto|dynamics"),
        ("EQ & Filter", r"\beq|eq\b|filter|philter|lifter|splitter|pro-q|micro|simplon|volcano|"
                        r"smooth operator|soothe|equo"),
        ("Saturation", r"dist|satur|overdrive|waveshap|saturn|crush|hardcore|emphasizer|sausage|cassette|"
                       r"crisp|taip|vhs|soundgoodizer|clip"),
        ("Modulation", r"chorus|flang|phaser|shifter|lfo|ensemble|ring mod|modulat"),
        ("Stereo & Utility", r"balance|stereo|send|peak controller|spectro|wave candy|panomatic|patcher|edison|"
                             r"formula|x-y|db meter|phase|imager|gain|haas|channel mixer|control surface"),
        ("Creative", r"gross beat|shaperbox|endless smile|cataclysm|battlefx|autochroma|bubblegum|scintillate|"
                     r"locd|anina|digitalis|cramit|serum 2 fx|fx strip|mobile rack|glitch|stutter"),
    ],
    "Generators": [
        ("Tools", r"dance|video"),
        ("Drums", r"drum|kick|fpc|beat"),
        ("Samplers & ROMplers", r"sampl|slice|directwave|kontakt|soundfont|splice|symphony|orchestra|"
                                r"flex|keys|piano|guitar"),
        ("MIDI & Utility", r"\bvfx\b|controller|midi|patcher|dashboard|rewire|vsti"),
    ],
}
# Well-known plugins whose names don't say what they do. Whole words, checked before RULES.
KNOWN = {k: [(cat, re.compile(r"(?<![a-z0-9])(?:" + pat + r")(?![a-z])", re.I)) for cat, pat in v] for k, v in {
    "Effects": [
        ("Vocal & Pitch", r"(?:little )?alterboy|metatune|waves tune|nectar|vocalsynth|auto-?key|revoice|clarity vx|"
                          r"r-?vox|manipulator|sibilance"),
        ("Stereo & Utility", r"vfx|panman|s1|span|msed|youlean|insight|decoda|metric ab|levels|wider|center|mute|spreader|"
                             r"bx_solo|scope|trackspacer"),
        ("Creative", r"portal|effectrix|looperator|infiltrator|movement|halftime|crystallizer|turnado|transit|fracture|"
                     r"scratcher|newtime|transporter|effector|lsd|prism|reaktor|lair|thermal|rift"),
        ("Saturation", r"decapitator|rc-?20|devil-?loc|radiator|camelcrusher|trash|black box|hg-2|spectre|krush|j37|"
                       r"decimort|redoptor|culture vulture|vinyl|tape|ivgi|inflator|kelvin"),
        ("Reverb", r"blackhole|crystalline|altiverb|seventh heaven|lx480|adaptiverb|teufelsberg"),
        ("Delay", r"echoboy|primal tap|h-delay|dubstation|colour copy|cocoa delay"),
        ("Dynamics", r"ihny|cla-?\d+a?|la-?[23]a|1176|glue|l[123]|ultramaximizer|kickstart|elevate|distressor|arouser|"
                     r"shadow hills|unisum|dbx|smasher|spiff|soft limit"),
        ("EQ & Filter", r"pultec|fresh air|gullfoss|kirchhoff|nova|maag|q10|teote|filterfreak|claro|curves|bass boost|"
                        r"fast lp"),
        ("Modulation", r"microshift|ubermod|valhallaubermod|phase ?mistress|tremolator|dimension|leslie|roto|cyclone"),
    ],
    "Generators": [
        ("Drums", r"battery|superior|ezdrummer|bfd\d*|xo|sitala|punchbox|breaktweaker|geist\d*|maschine|ssd\d*"),
        ("Samplers & ROMplers", r"labs|spitfire|keyscape|trilian|nexus|xpand|halion|arcade|decent sampler|swam|noire|"
                                r"ample|purity|stage-73|una corda"),
    ]}.items()}
NFO_CATS = [("Reverb", "Reverb"), ("Delay", "Delay"), ("Dynamics", "Dynamics"), ("EQ", "EQ & Filter"),
            ("Filter", "EQ & Filter"), ("Distortion", "Saturation"), ("Modulation", "Modulation"),
            ("Pitch", "Vocal & Pitch"), ("Restoration", "Vocal & Pitch"), ("Spatial", "Stereo & Utility"),
            ("Tools", "Stereo & Utility"), ("Analyzer", "Stereo & Utility")]


def category_of(p, cfg):
    if p.id in cfg.get("folders", {}):
        return cfg["folders"][p.id]
    vf = cfg.get("vendor_folders", {})
    v = vendor_of(p)
    if v in vf:
        return vf[v]
    if p.folder:
        return p.folder
    cat = auto_category(p)
    if cat == "Tools" and "Not Noise" in cfg.get("folders", {}).values():
        return "Not Noise"                          # menus made when that folder had this name
    return cat


def auto_category(p):
    for cat, pat in KNOWN[p.kind]:
        if pat.search(p.name):
            return cat
    low = p.name.lower()
    for cat, pat in RULES[p.kind]:
        if re.search(pat, low):
            return cat
    if p.kind == "Effects":
        for tag, cat in NFO_CATS:
            if tag.lower() in p.cat.lower():
                return cat
        return "Other FX"
    return "Synths"


def folder_path(p, cfg):
    cat = category_of(p, cfg)
    v = vendor_of(p)
    if cfg.get("vendor_folders", {}).get(v) == cat:
        return (cat, cat)                           # its own submenu: FL lists a plain category in full
    if v in cfg.get("vendor_subfolders", []) and cat not in cfg.get("vendor_folders", {}).values():
        return (cat, v)
    return (cat,)


SHORTEN = re.compile(r"^(?:kHs |RX \d+ |AVOX |Auto-Tune |Apogee (?:Clearmountain )?|Valhalla(?=[A-Z])|"
                     r"FabFilter |iZotope )")


def display_name(p, cfg, in_vendor_folder=False):
    n = p.name
    if cfg.get("strip_fruity") and n.startswith("Fruity "):
        n = n[7:]
    if in_vendor_folder and cfg.get("shorten_vendor"):
        n = SHORTEN.sub("", n) or n
    return n


class PluginIndex:
    """FLP plugin name -> installed plugin id. Build once per plugin set."""

    def __init__(self, plugins):
        self.by_kind = {k: [(norm(p.name), p) for p in plugins.values() if p.kind == k and
                            (p.fmt != "Menu" or norm(p.name) in BUILT_IN)] for k in KINDS}
        self.cache = {}

    def match(self, name, kind):
        key = (name, kind)
        if key not in self.cache:
            self.cache[key] = self._match(name, kind)
        return self.cache[key]

    def _match(self, name, kind):
        other = "Generators" if kind == "Effects" else "Effects"
        return self._find(name, self.by_kind[kind]) or self._find(name, self.by_kind[other])

    @staticmethod
    def _find(name, pool):
        n = norm(re.sub(r"\s*\(.*?\)\s*$", "", name)) or norm(name)       # "... (64 Bit)"
        exact = {}
        for pn, p in pool:
            exact.setdefault(pn, p)
        for cand in (n, n[6:] if n.startswith("fruity") else None,
                     norm(re.sub(r"^(fabfilter|izotope|antares|valhalla|xfer|baby audio)\s*", "", name, flags=re.I))):
            if cand and cand in exact:
                return exact[cand].id
        if len(n) >= 4:
            cands = [(pn, p) for pn, p in pool if len(pn) >= 4 and n.endswith(pn)]      # "Maker Plugin"
            if cands:
                return max(cands, key=lambda t: len(t[0]))[1].id
            cands = [(pn, p) for pn, p in pool if pn.startswith(n) and len(pn) - len(n) <= 2]  # "Auto-Key" -> 2
            if cands:
                return min(cands, key=lambda t: len(t[0]))[1].id
        return None


def match_installed(name, kind, plugins):
    """FLP plugin name -> installed plugin id (or None)."""
    return PluginIndex(plugins).match(name, kind)


def usage_by_id(stats, plugins):
    out = defaultdict(lambda: {"projects": 0, "uses": 0, "last": "", "in": set()})
    index = PluginIndex(plugins)
    for name, s in stats.items():
        for role, kind in (("fx", "Effects"), ("inst", "Generators")):    # Patcher etc. are both
            pid = index.match(name, kind) if s[role] else None
            if pid:
                o = out[pid]
                o["in"] |= s["in"][role]
                o["projects"] = len(o["in"])
                o["uses"] += s[role]
                o["last"] = max(o["last"], s["last"])
    return out


def rank_by_usage(kind, plugins, usage):
    ids = [pid for pid, p in plugins.items() if p.kind == kind and usage.get(pid, {}).get("projects")]
    return sorted(ids, key=lambda i: (-usage[i]["projects"], -usage[i]["uses"], plugins[i].name.lower()))


# ===========================================================================
# Sorting (as FL / Windows sorts) and text widths (to line names up)
# ===========================================================================
def make_cmp():
    """Windows' own string compare (FL sorts menus with it); casefold elsewhere."""
    if os.name == "nt":
        try:
            f = ctypes.windll.kernel32.CompareStringEx
            f.argtypes = [ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.c_int,
                          ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
            if f(None, 1, "a", -1, "B", -1, None, None, None) == 1:
                return lambda a, b: f(None, 1, a, -1, b, -1, None, None, None) - 2
        except Exception:
            pass
    return lambda a, b: (a.casefold() > b.casefold()) - (a.casefold() < b.casefold())


CMP = make_cmp()


def fl_sorted(items, key=lambda x: x):
    return sorted(items, key=functools.cmp_to_key(lambda a, b: CMP(key(a), key(b))))


class TTF:
    """Advance widths straight from a .ttf/.ttc (cmap format 4/12 + hmtx)."""

    def __init__(self, path):
        with open(path, "rb") as f:
            d = self.d = f.read()
        off = struct.unpack_from(">I", d, 12)[0] if d[:4] == b"ttcf" else 0
        n = struct.unpack_from(">H", d, off + 4)[0]
        t = {}
        for i in range(n):
            tag, _c, o, ln = struct.unpack_from(">4sIII", d, off + 12 + 16 * i)
            t[tag] = o
        self.upm = struct.unpack_from(">H", d, t[b"head"] + 18)[0]
        self.nh = struct.unpack_from(">H", d, t[b"hhea"] + 34)[0]
        self.hmtx = t[b"hmtx"]
        cm = t[b"cmap"]
        subs = {}
        for i in range(struct.unpack_from(">H", d, cm + 2)[0]):
            pid, eid, o = struct.unpack_from(">HHI", d, cm + 4 + 8 * i)
            subs[(pid, eid)] = cm + o
        self.sub = subs.get((3, 10)) or subs.get((3, 1)) or subs.get((0, 4)) or subs.get((0, 3))
        self.cache = {}

    def gid(self, cp):
        d, s = self.d, self.sub
        if s is None:
            return 0
        fmt = struct.unpack_from(">H", d, s)[0]
        if fmt == 12:
            n = struct.unpack_from(">I", d, s + 12)[0]
            lo, hi = 0, n - 1
            while lo <= hi:
                mid = (lo + hi) // 2
                a, b, g = struct.unpack_from(">III", d, s + 16 + 12 * mid)
                if cp < a:
                    hi = mid - 1
                elif cp > b:
                    lo = mid + 1
                else:
                    return g + cp - a
            return 0
        if fmt == 4 and cp <= 0xFFFF:
            seg = struct.unpack_from(">H", d, s + 6)[0] // 2
            ends = s + 14
            for i in range(seg):
                end = struct.unpack_from(">H", d, ends + 2 * i)[0]
                if cp <= end:
                    starts = ends + 2 * seg + 2
                    start = struct.unpack_from(">H", d, starts + 2 * i)[0]
                    if cp < start:
                        return 0
                    delta = struct.unpack_from(">h", d, starts + 2 * seg + 2 * i)[0]
                    ro_pos = starts + 4 * seg + 2 * i
                    ro = struct.unpack_from(">H", d, ro_pos)[0]
                    if ro == 0:
                        return (cp + delta) & 0xFFFF
                    g = struct.unpack_from(">H", d, ro_pos + ro + 2 * (cp - start))[0]
                    return (g + delta) & 0xFFFF if g else 0
            return 0
        return 0

    def width(self, ch):
        cp = ord(ch)
        if cp not in self.cache:
            g = self.gid(cp)
            if not g:
                self.cache[cp] = None
            else:
                i = min(g, self.nh - 1)
                self.cache[cp] = struct.unpack_from(">H", self.d, self.hmtx + 4 * i)[0] / self.upm
        return self.cache[cp]


FONT_FILES = {"Segoe UI": "segoeui.ttf", "Tahoma": "tahoma.ttf", "Arial": "arial.ttf",
              "Verdana": "verdana.ttf", "Calibri": "calibri.ttf", "DejaVu Sans": "DejaVuSans.ttf",
              "Liberation Sans": "LiberationSans-Regular.ttf", "Noto Sans": "NotoSans-Regular.ttf"}
FALLBACK_FILES = ["seguisym.ttf", "seguiemj.ttf", "segoeui.ttf", "arial.ttf", "tahoma.ttf", "msgothic.ttc",
                  "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "NotoSans-Regular.ttf",
                  "NotoSansSymbols-Regular.ttf", "NotoSansSymbols2-Regular.ttf"]
# Where FL Studio on Windows takes symbols that Segoe UI lacks, in order. Worked out from a real
# FL menu; it is not Windows' usual order, and FL never reaches Segoe UI Symbol: a symbol in none
# of these shows as an empty box.
FL_FALLBACK_FILES = ["tahoma.ttf", "msjh.ttc", "malgun.ttf", "msgothic.ttc"]
PAD_CHARS = "\u200a\u202f\u2006\u2009\u2008\u205f\u2005\u0020\u2004\u2002\u2007"


_FONT_INDEX = None


def font_dirs():
    dirs = [os.environ.get("FLKIT_FONT_DIR", "")]
    if os.name == "nt":
        dirs += [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")]
    else:   # Wine prefix fonts first (what FL draws with), then system/user fonts
        dirs += [os.path.join(p, "drive_c", "windows", "Fonts") for p in wine_prefixes()]
        dirs += ["/usr/share/wine/fonts", os.path.expanduser("~/.local/share/fonts"),
                 os.path.expanduser("~/.fonts"), "/usr/share/fonts", "/usr/local/share/fonts",
                 "/Library/Fonts", os.path.expanduser("~/Library/Fonts")]
    return [d for d in dirs if d and os.path.isdir(d)]


def find_font(fn):
    """Case-insensitive search of the font folders (recursive off Windows)."""
    global _FONT_INDEX
    if _FONT_INDEX is None:
        _FONT_INDEX = {}
        for d in reversed(font_dirs()):          # earlier dirs win
            if os.name == "nt":
                walk = [(d, [], os.listdir(d))]
            else:
                walk = os.walk(d)
            for root, _ds, files in walk:
                for f in files:
                    _FONT_INDEX[f.lower()] = os.path.join(root, f)
    return _FONT_INDEX.get(fn.lower())


class Metrics:
    """Text width in em using the menu font plus the fonts FL falls back to for symbols."""

    def __init__(self, family="Segoe UI", px=0):
        self.px = px or screen_px()       # menus are drawn with whole-pixel glyph advances
        self.fonts, self.primary = [], None
        real = all(find_font(f) for f in ["segoeui.ttf"] + FL_FALLBACK_FILES)    # a full set of Windows fonts
        files = ([FONT_FILES.get(family, family.lower().replace(" ", "") + ".ttf")] +
                 (FL_FALLBACK_FILES if real else FALLBACK_FILES))
        for fn in dict.fromkeys(files):
            path = find_font(fn)
            if path:
                try:
                    f = TTF(path)
                except Exception:
                    continue
                self.fonts.append(f)
                self.primary = self.primary or f
        self.ok = self.primary is not None
        self._combos = None

    def has(self, ch):
        """Can FL draw this character (is it in one of the fonts)?"""
        return any(f.width(ch) is not None for f in self.fonts)

    def w(self, s):
        total = 0.0
        for ch in s:
            for f in self.fonts:
                x = f.width(ch)
                if x is not None:
                    total += x
                    break
            else:
                total += 0.6
        return total

    def combos(self):
        if self._combos is None:
            chars = [(c, self.primary.width(c)) for c in PAD_CHARS] if self.ok else []
            chars = [(c, x) for c, x in chars if x]
            out = {0.0: ""}

            def walk(start, s, width, depth):
                if depth == 4:
                    return
                for i in range(start, len(chars)):
                    c, x = chars[i]
                    nw = round(width + x, 4)
                    ns = s + c
                    if nw not in out or len(ns) < len(out[nw]):
                        out[nw] = ns
                    walk(i, ns, nw, depth + 1)
            walk(0, "", 0.0, 0)
            self._combos = sorted(out.items())
        return self._combos

    def pxw(self, s):
        return sum(round(self.w(c) * self.px) for c in s)

    def fit(self, text, target_em, target_px):
        """Whitespace that brings `text` to target width: exact in whole pixels first, then in em."""
        if not self.ok:
            return " "
        key = (text, round(target_em, 5), target_px)
        memo = self.__dict__.setdefault("_fit", {})
        if key not in memo:
            if not hasattr(self, "_pxc"):
                self._pxc = [(em, self.pxw(st), st) for em, st in self.combos()]
            w, p = self.w(text), self.pxw(text)
            memo[key] = min(self._pxc, key=lambda t: abs(p + t[1] - target_px) * 4 +
                            abs(w + t[0] - target_em) * self.px + 0.05 * len(t[2]))[2]
        return memo[key]


# ===========================================================================
# Entry name styles
# ===========================================================================
MIXED = ("°·⁎⁕⁘⁙∗∘⊕⊖⊗⊘⊙⊚⊛⊜⊝⊹⋄⋆⋈⌘□▢▫△▵▷▹▽▿◁◃◇◊○◌◎◦"
         "☆✧✩✫✬✭✮✰✲✳✻✼❁")                  # only symbols FL can draw
CIRCLED = "".join(chr(c) for c in list(range(0x2460, 0x2474)) + list(range(0x3251, 0x3260)) +
                  list(range(0x32B1, 0x32C0)))
STYLES = {
    "Mixed symbols  ° ※ ⊕ □ ☆": ("spread", MIXED),
    "Shapes  △ ▷ ◇ ○ ■": ("spread", "△▲▵▷►▹▽▼▿◁◄◃◇◆◈○◎●□■◘◙"),
    "Stars  ☆ ✧ ✩ ✮ ❁": ("spread", "☆✧✩✫✬✭✮✰✲✳✻✼❁"),
    "Dots  · • ◦ ○ ●": ("spread", "·•◦∘○◌◎●"),
    "Arrows  → ▸ ➔ ➜ ➤": ("spread", "→⇒▸►➔➜➝➞➢➤"),
    "Suits  ♠ ♣ ♥ ♦": ("spread", "♠♤♣♧♥♡♦♢"),
    "Fill bars  ▏▎▍▌█": ("spread", "▏▎▍▌▋▊▉█"),
    "Tree  ├ … ╰": ("tree", None),
    "Numbers  01 02 03": ("num", None),
    "Circled  ① ② ③": ("circled", None),
    "Same: bullet  •": ("single", "•"),
    "Same: dot  ·": ("single", "·"),
    "Same: triangle  ▸": ("single", "▸"),
    "Same: dash  –": ("single", "–"),
    "Same: diamond  ◇": ("single", "◇"),
    "None (plain names)": ("none", None),
    "Custom symbols…": ("custom", None),
}
SEPARATORS = [" · ", " │ ", " ▸ ", " – ", " : ", "  ", " ) ", " › "]


@functools.lru_cache(maxsize=64)
def ordered_pool(chars):
    """The symbols in the order Windows sorts them, minus ones it ignores or ties."""
    pool, seen = [], set()
    for c in fl_sorted(set(chars)):
        if c in seen or not c.strip():
            continue
        if pool and CMP(pool[-1], c) == 0:
            continue
        if CMP(c, "") == 0:                     # Windows ignores this symbol when sorting
            continue
        pool.append(c)
        seen.add(c)
    return pool


def spread(pool, n):
    if n <= 0 or not pool:
        return [""] * n
    if n == 1:
        return [pool[len(pool) // 2]]
    if n <= len(pool):
        return [pool[round(i * (len(pool) - 1) / (n - 1))] for i in range(n)]
    return [pool[i * len(pool) // n] for i in range(n)]


def style_prefixes(n, style, custom="", usable=None):
    """`usable(ch)`: optional filter for symbols (drop ones whose width can't be measured)."""
    kind, chars = STYLES.get(style, STYLES[DEFAULTS["style"]])
    if kind == "custom":
        kind, chars = "spread", custom or "•"
    if kind == "spread" and usable:
        chars = "".join(c for c in chars if usable(c)) or chars
    if kind == "none":
        return [""] * n
    if kind == "single":
        return [chars] * n
    if kind == "num":
        return [str(i + 1).zfill(len(str(n))) for i in range(n)]
    if kind == "circled":
        return list(CIRCLED[:n]) if n <= len(CIRCLED) else style_prefixes(n, "Numbers  01 02 03")
    if kind == "tree":
        last = next((c for c in "╰└┗╘" if CMP("x" + c, "x├") > 0 and CMP(c, "├") > 0), "├")
        return ["├"] * (n - 1) + [last] if n else []
    return spread(ordered_pool("".join(sorted(set(chars)))), n)


def assign_prefixes(groups, style, custom, usable=None):
    """groups of names (each in FL order, listed one after another) -> one prefix per name,
    numbered/spread across all groups, keeping each group's order once prepended."""
    names = [n for g in groups for n in g]
    for st in (style, "Same: bullet  •", "Numbers  01 02 03"):
        pre = style_prefixes(len(names), st, custom, usable)
        full = [f"{p} {n}" if p else n for p, n in zip(pre, names)]
        i, ok = 0, True
        for g in groups:
            part = full[i:i + len(g)]
            ok = ok and fl_sorted(part) == part
            i += len(g)
        if ok:
            return pre, (None if st == style else st)
    return [""] * len(names), "None"


# ===========================================================================
# Menu plan
# ===========================================================================
BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe(name):
    return BAD_CHARS.sub("_", name).rstrip(" .") or "_"


def folder_label(cat, cfg):
    special = cat in SPECIAL or cat in cfg.get("vendor_folders", {}).values()
    return ("›› " if special else "› ") + cat.replace(" & ", " + ")        # FL doesn't show "&"


class Plan:
    """files: [(dirs tuple, stem, plugin id)]   menus: {dirs: [(label, is_folder)] in FL order}"""

    def __init__(self):
        self.files, self.dirs, self.menus, self.notes = [], [], {}, []


def build_plan(cfg, plugins, kind, metrics=None):
    plan = Plan()
    keys, taken = {}, set()
    for k in KEY_ORDER:                                   # one key per plugin, valid keys only
        v = cfg["keys"].get(kind, {}).get(k)
        if v in plugins and plugins[v].kind == kind and v not in taken:
            keys[k] = v
            taken.add(v)
    hot = set(keys.values())
    tree = defaultdict(list)                       # logical path -> [(name, pid)]
    for p in plugins.values():
        if p.kind != kind or p.id in hot:
            continue
        path = folder_path(p, cfg)
        tree[path].append((display_name(p, cfg, len(path) > 1 or path[0] in
                                        cfg.get("vendor_folders", {}).values()), p.id))
    for path in list(tree):
        for i in range(1, len(path)):
            tree.setdefault(path[:i], [])
    style, custom = cfg["style"], cfg.get("custom_chars", "")
    eq = cfg.get("equalise", True) and metrics is not None and metrics.ok

    # prefixes per folder: subfolders and plugins are listed (and sorted) separately by FL
    pref = {}                                       # (path, name, is_folder) -> prefix
    for path, items in tree.items():
        subs = fl_sorted({q[-1] for q in tree if len(q) == len(path) + 1 and q[:-1] == path})
        files = fl_sorted(items, key=lambda t: t[0])
        fnames = [n for n, _ in files]
        pre, fell = assign_prefixes([subs, fnames], style, custom, metrics.has if metrics is not None and metrics.ok else None)
        if fell:
            plan.notes.append(f"{'/'.join(path)}: '{style}' would break A–Z here, used '{fell}'")
        for (n, isf), p in zip([(n, True) for n in subs] + [(n, False) for n in fnames], pre):
            pref[(path, n, isf)] = p
    if eq:   # every gap is >= one space wide, so it can be matched finely
        tw = max((metrics.w(p) for p in pref.values() if p), default=0) + metrics.w(" ")
        tp = max((metrics.pxw(p) for p in pref.values() if p), default=0) + metrics.pxw(" ")

    def label(path, name, isf):
        p = pref.get((path, name, isf), "")
        if not p:
            return safe(name)
        if not eq:
            return safe(p + " " + name)
        return safe(p + metrics.fit(p, tw, tp) + name)              # the pad replaces the space

    disp = {(): ()}
    for path in sorted(tree, key=len):
        if len(path) == 1:
            disp[path] = (folder_label(path[0], cfg),)
        else:
            disp[path] = disp[path[:-1]] + (label(path[:-1], path[-1], True),)

    # top level: hotkeys + category folders
    if eq:
        kw = max((metrics.w(k) for k in keys), default=0) + metrics.w(" ")
        kp = max((metrics.pxw(k) for k in keys), default=0) + metrics.pxw(" ")
    top = []
    for k in sorted(keys):
        p = plugins[keys[k]]
        sep = cfg.get("sep", " · ")
        if eq and sep.startswith(" "):
            stem = k + metrics.fit(k, kw, kp) + sep[1:]
        else:
            stem = k + sep
        stem = safe(stem + display_name(p, cfg))
        plan.files.append(((), stem, p.id))
        top.append((stem, False))
    folders = fl_sorted([disp[q][0] for q in tree if len(q) == 1])
    plan.menus[()] = fl_sorted(top, key=lambda t: t[0]) + [(f, True) for f in folders]
    for path, items in tree.items():
        d = disp[path]
        plan.dirs.append(d)
        subs = [(disp[q][-1], True) for q in tree if len(q) == len(path) + 1 and q[:-1] == path]
        used = set()
        rows = []
        for name, pid in items:
            base = stem = label(path, name, False)
            n = 2
            while stem.lower() in used:
                stem, n = f"{base} ({n})", n + 1
            used.add(stem.lower())
            plan.files.append((d, stem, pid))
            rows.append((stem, False))
        plan.menus[d] = fl_sorted(subs, key=lambda t: t[0]) + fl_sorted(rows, key=lambda t: t[0])
    dropped = [k for k in cfg["keys"].get(kind, {}) if k in RESERVED]
    if dropped:
        plan.notes.append(f"Keys {', '.join(dropped)} are FL's own; those plugins go to folders")
    if hot and (style.startswith(("None", "Numbers")) or
                (style.startswith("Custom") and re.search(r"[0-9A-Za-z]", custom))):
        plan.notes.append("With this style, entries start with letters or numbers, so FL may not load a hotkey's "
                          "plugin: it only does when one entry starts with that key")
    if cfg.get("equalise") and not eq:
        plan.notes.append("Font files not found: names not width-equalised")
    return plan


# ===========================================================================
# Import / apply / restore
# ===========================================================================
_WS = r"[\s\u2000-\u200a\u202f\u205f]"
KEY_FILE = re.compile(r"^([0-9A-Z])(?:" + _WS + r"*[·•|│:▸›)\-–]|" + _WS + r"{2,})")


LEAD = re.compile(r"^([0-9A-Z]|[^\w\s])" + _WS + "+")           # a hotkey or symbol, then its padding


def clean_segment(s):
    s = s.lstrip("› ").strip()
    m = re.match(r"^[^\w(]+\s+(.+)$", s)
    s = m.group(1) if m else s
    amp = s.replace(" + ", " & ")
    return amp if any(amp in c for c in CATEGORIES.values()) else s


def import_layout(db, cfg, plugins):
    """Read the current FL menus (made by this tool or the old sorter) into cfg. -> summary"""
    got, keys = {"keys": 0, "folders": 0}, {k: {} for k in KINDS}
    names = {(p.kind, norm(p.name)): p.id for p in plugins.values()}
    for kind, segs, stem, _fst, _nfo, _png, pid in menu_entries(db):
        if pid not in plugins:
            n = norm(pid.split("/")[-1]) if pid else norm(entry_name(stem, segs))
            pid = names.get((kind, n)) or names.get((kind, "fruity" + n))
        if not pid:
            continue
        if not segs:
            km = KEY_FILE.match(stem)
            if km and km.group(1) not in RESERVED:
                keys[kind][km.group(1)] = pid
        elif segs[0] not in STOCK_FOLDERS:                 # FL's own folders: sort those by type instead
            cat, v = clean_segment(segs[0]), vendor_of(plugins[pid])
            if v in cfg.get("vendor_folders", {}) and len(segs) > 1 and clean_segment(segs[1]) == cat:
                cfg["vendor_folders"][v] = cat             # that maker's folder, under the name it has now
            if cat not in cfg.get("vendor_folders", {}).values():
                cfg["folders"][pid] = cat
                got["folders"] += 1
    for kind in KINDS:
        if keys[kind]:
            cfg["keys"][kind] = keys[kind]
            got["keys"] += len(keys[kind])
    return got


def fl_running():
    if os.name != "nt":
        try:
            out = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True).stdout.lower()
            return any(x in out for x in ("fl64.exe", "fl.exe", "fl studio.exe"))
        except Exception:
            return False
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                             creationflags=0x08000000).stdout.lower()
        return any(x in out for x in ('"fl64.exe"', '"fl.exe"', '"fl studio.exe"'))
    except Exception:
        return False


def list_backups(db):
    root = backups_root(db)
    if not os.path.isdir(root):
        return []
    names = [d for d in os.listdir(root) if any(os.path.isdir(os.path.join(root, d, k)) for k in KINDS)]
    return sorted(names, key=lambda d: (d[:17], d), reverse=True)   # newest first, by the date-time stamp


def _new_backup_dir(db, tag=""):
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S") + tag
    dest, n = os.path.join(backups_root(db), stamp), 2
    while os.path.exists(dest):                           # two backups in the same second
        dest, n = os.path.join(backups_root(db), f"{stamp}-{n}"), n + 1
    os.makedirs(dest)
    return dest


def _move_dir(src, dst):
    """Rename a folder. Never shutil.move: if a file inside is open, that copies the folder and then
    deletes the original file by file, stopping half way."""
    try:
        os.rename(src, dst)
    except OSError as e:
        if e.errno != errno.EXDEV and getattr(e, "winerror", 0) != 17:
            raise
        aside = src + ".flkit_old"                         # backups on another drive: copy, then step aside
        shutil.copytree(src, dst)
        os.rename(src, aside)
        shutil.rmtree(aside, ignore_errors=True)


def _swap_in(db, staged, tag=""):
    """Move the current menus (for the kinds in `staged`) into a new backup folder and the
    staged folders into their place. Undoes itself if anything fails (e.g. FL holds a file).
    -> backup folder"""
    dest = _new_backup_dir(db, tag)
    moved, placed = [], []
    try:
        for kind in staged:
            cur = os.path.join(db, kind)
            if os.path.isdir(cur):
                _move_dir(cur, os.path.join(dest, kind))
                moved.append(kind)
        for kind, path in staged.items():
            os.replace(path, os.path.join(db, kind))
            placed.append(kind)
    except BaseException:
        for kind in placed:
            os.replace(os.path.join(db, kind), staged[kind])
        for kind in moved:
            _move_dir(os.path.join(dest, kind), os.path.join(db, kind))
        shutil.rmtree(dest, ignore_errors=True)            # only reached with every menu back in place
        raise
    return dest


def write_nfo(p, target):
    """The entry's .nfo, with FL's thumbnail (named as in FL's own menus) when there is one."""
    data = b""
    if p.nfo:
        with open(p.nfo, "rb") as f:
            data = f.read()
    if p.png:
        name = os.path.basename(p.png)
        shutil.copyfile(p.png, os.path.join(os.path.dirname(target), name))
        if b"Bitmap=" not in data:
            data = data.rstrip(b"\r\n") + (b"\r\n" if data else b"") + b"Bitmap=" + name.encode("utf-8") + b"\r\n"
    if data:
        with open(target, "wb") as f:
            f.write(data)


def apply_plans(db, plans, plugins):
    """Write the new menus into a staging folder, then swap them in (old ones go to a backup).
    A failure at any point leaves FL's menus as they were. -> (backup folder, entries written)"""
    stage = os.path.join(db, ".flkit_staging")
    shutil.rmtree(stage, ignore_errors=True)
    n = 0
    try:
        for kind, plan in plans.items():
            base = os.path.join(stage, kind)
            os.makedirs(base)
            old_new = os.path.join(db, kind, "New")
            if os.path.isdir(old_new):                     # keep FL's own "New" folder
                shutil.copytree(old_new, os.path.join(base, "New"))
            for d in plan.dirs:
                os.makedirs(os.path.join(base, *d), exist_ok=True)
            for d, stem, pid in plan.files:
                p = plugins[pid]
                tgt = os.path.join(base, *d, stem)
                shutil.copyfile(p.fst, tgt + ".fst")
                write_nfo(p, tgt + ".nfo")
                n += 1
            with open(os.path.join(base, "_made_by_flkit.txt"), "w", encoding="utf-8") as f:
                f.write(f"Made by {APP} {VERSION} on {dt.datetime.now():%Y-%m-%d %H:%M}. "
                        f"Undo: Restore backup in {APP}.\n")
        dest = _swap_in(db, {k: os.path.join(stage, k) for k in plans})
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return dest, n


def restore_backup(db, stamp):
    """Put a backup's menus back (the current ones are backed up first)."""
    src = os.path.join(backups_root(db), stamp)
    kinds = [k for k in KINDS if os.path.isdir(os.path.join(src, k))]
    if not kinds:
        raise FileNotFoundError(src)
    stage = os.path.join(db, ".flkit_staging")
    shutil.rmtree(stage, ignore_errors=True)
    try:
        for k in kinds:
            shutil.copytree(os.path.join(src, k), os.path.join(stage, k))
        return _swap_in(db, {k: os.path.join(stage, k) for k in kinds}, "_before_restore")
    finally:
        shutil.rmtree(stage, ignore_errors=True)


# ===========================================================================
# GUI
# ===========================================================================
def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from tkinter import font as tkfont

    if os.name == "nt":
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    class App:
        def __init__(self, root):
            self.root = root
            self.jobs = queue.Queue()                      # work handed over by the scan thread
            dpi = root.winfo_fpixels("1i") if os.name == "nt" else float(os.environ.get("FLKIT_DPI") or 96)
            self.scale = max(1.0, dpi / 96)
            self.cfg = load_config()
            self.px = self.cfg.get("px") or screen_px()
            self.projects, self.stats, self.usage = [], {}, {}
            self.plugins = {}
            self.metrics = None
            self.sortvals = {}
            root.title(f"{APP} {VERSION}")
            w, h = int(1280 * self.scale), int(800 * self.scale)
            root.geometry(f"{min(w, root.winfo_screenwidth() - 40)}x{min(h, root.winfo_screenheight() - 90)}")
            root.minsize(980, 620)
            st = ttk.Style()
            for th in ("vista", "clam"):
                if th in st.theme_names():
                    st.theme_use(th)
                    break
            st.configure("Treeview", rowheight=int(self.px * 1.65))
            self.nb = ttk.Notebook(root)
            self.nb.pack(fill="both", expand=True, padx=6, pady=(6, 0))
            # small link in the top-right corner, beside the tabs
            gh = tk.Label(root, text="GitHub \u2197", fg="#1f6fd1", cursor="hand2",
                          font=("Segoe UI", 8, "underline") if os.name == "nt" else ("TkDefaultFont", 8, "underline"))
            gh.place(relx=1.0, x=-10, y=8, anchor="ne")
            gh.bind("<Button-1>", lambda e: __import__("webbrowser").open("https://github.com/7coran/fl-studio-stats"))
            self.status = tk.StringVar(value="")
            ttk.Label(root, textvariable=self.status, anchor="w").pack(fill="x", padx=8, pady=3)
            self.saves, self.dash = [], None
            self.build_stats()
            self.build_projects()
            self.build_plugins()
            self.build_menus()
            self.load_db(first=True)
            self.load_cached_scan()
            self.poll()

        # ---------------- helpers
        def poll(self):
            """Run what the scan thread queued (Tk may only be touched from this thread)."""
            try:
                while True:
                    self.jobs.get_nowait()()
            except queue.Empty:
                pass
            self.root.after(60, self.poll)

        def row_double(self, tv, fn):
            """Double-click on a row, not on a column heading."""
            tv.bind("<Double-1>", lambda e: fn() if tv.identify_region(e.x, e.y) == "cell" else None)

        def save(self):
            try:
                save_json(CONFIG_PATH, self.cfg)
            except OSError as e:
                self.status.set(f"Couldn't save settings: {e}")

        def tree(self, parent, cols, widths, anchors=None):
            fr = ttk.Frame(parent)
            tv = ttk.Treeview(fr, columns=cols, show="headings", selectmode="extended")
            sb = ttk.Scrollbar(fr, orient="vertical", command=tv.yview)
            tv.configure(yscrollcommand=sb.set)
            tv.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            self.sortvals[tv] = {}
            for c, w in zip(cols, widths):
                tv.heading(c, text=c, command=lambda c=c, tv=tv: self.sort(tv, c))
                tv.column(c, width=int(w * self.scale), stretch=(w >= 200),
                          anchor=(anchors or {}).get(c, "w"))
            return fr, tv

        def sort(self, tv, col, desc=None):
            prev = getattr(tv, "_sorted", (None, False))
            desc = (not prev[1]) if (desc is None and prev[0] == col) else bool(desc)
            vals = self.sortvals[tv]
            rows = list(tv.get_children(""))
            def k(i):
                v = vals.get(i, {}).get(col, tv.set(i, col))
                return (0, v) if isinstance(v, (int, float)) else (1, str(v).casefold())
            rows.sort(key=k, reverse=desc)
            for n, i in enumerate(rows):
                tv.move(i, "", n)
            tv._sorted = (col, desc)

        # ---------------- Stats tab
        def build_stats(self):
            f = ttk.Frame(self.nb, padding=6)
            self.nb.add(f, text="  Stats  ")
            bar = ttk.Frame(f)
            bar.pack(fill="x", pady=(0, 4))
            ttk.Button(bar, text="Scan projects", command=self.scan).pack(side="left")
            ttk.Button(bar, text="Save stats card…", command=self.save_card).pack(side="left", padx=4)
            ttk.Button(bar, text="Copy summary", command=self.copy_summary).pack(side="left")
            ttk.Label(bar, text="Show").pack(side="left", padx=(14, 4))
            self.year = tk.StringVar(value="All time")
            self.year_box = ttk.Combobox(bar, textvariable=self.year, values=["All time"], width=9, state="readonly")
            self.year_box.pack(side="left")
            self.year_box.bind("<<ComboboxSelected>>", lambda e: (self.make_dash(), self.draw_stats()))
            ttk.Label(bar, text="Hover for values · calculated on this PC, nothing uploaded",
                      foreground="#777").pack(side="right")
            fr = ttk.Frame(f)
            fr.pack(fill="both", expand=True)
            self.cv = tk.Canvas(fr, background=DASH["bg"], highlightthickness=0)
            sb = ttk.Scrollbar(fr, orient="vertical", command=self.cv.yview)
            self.cv.configure(yscrollcommand=sb.set)
            self.cv.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            self.cv.bind("<Configure>", self.on_stats_resize)
            self.cv.bind("<Motion>", self.stats_tip)
            self.cv.bind("<Leave>", lambda e: self.cv.delete("tipbox"))
            self.cv.bind("<MouseWheel>", lambda e: self.cv.yview_scroll(-1 if e.delta > 0 else 1, "units"))
            self.cv.bind("<Button-4>", lambda e: self.cv.yview_scroll(-1, "units"))      # Linux wheel
            self.cv.bind("<Button-5>", lambda e: self.cv.yview_scroll(1, "units"))
            self.tips = {}

        def make_dash(self):
            """Stats for the chosen year (or all time)."""
            y = int(self.year.get()) if self.year.get().isdigit() else None
            self.dash = compute_dashboard(self.projects, self.saves, self.stats, plugins=self.plugins, year=y) \
                if self.projects else None
            years = [str(v) for v in self.dash["years"]] if self.dash else []
            self.year_box["values"] = ["All time"] + years
            if y and str(y) not in years:                  # e.g. another projects folder was scanned
                self.year.set("All time")
                self.make_dash()

        def on_stats_resize(self, e):
            if e.width == getattr(self, "_stats_w", None):
                return
            self._stats_w = e.width
            if getattr(self, "_stats_job", None):
                self.root.after_cancel(self._stats_job)
            self._stats_job = self.root.after(120, self.draw_stats)

        def draw_stats(self):
            self._stats_job = None
            cv = self.cv
            cv.delete("all")
            self.tips = {}
            k = self.scale                                  # sizes are for 96 dpi
            W = max(900, cv.winfo_width() / k)
            if not self.dash:
                cv.create_text(W * k / 2, 80 * k, text="Scan your projects to see your stats.", fill=DASH["muted"],
                               font=("Segoe UI", 13))
                return
            shapes, H = dashboard_shapes(self.dash, W)
            for s in shapes:
                if s[0] == "rect":
                    _, x, y, w, h, fill, tip = s
                    if w <= 0 or h <= 0:
                        continue
                    i = cv.create_rectangle(x * k, y * k, (x + w) * k, (y + h) * k, fill=fill, width=0)
                    if tip:
                        self.tips[i] = tip
                else:
                    _, x, y, st, px, c, a, b = s
                    cv.create_text(x * k, y * k, text=st, fill=c, anchor={"w": "w", "e": "e", "center": "center"}[a],
                                   font=("Segoe UI", -round(px * k), "bold" if b else "normal"))
            cv.configure(scrollregion=(0, 0, W * k, H * k))

        def stats_tip(self, e):
            cv = self.cv
            cv.delete("tipbox")
            x, y = cv.canvasx(e.x), cv.canvasy(e.y)
            hit = [i for i in cv.find_overlapping(x, y, x, y) if i in self.tips]
            if not hit:
                return
            t = cv.create_text(x + 14, y - 14, text=self.tips[hit[-1]], anchor="w", fill="#111",
                               font=("Segoe UI", -round(12 * self.scale)), tags="tipbox")
            x0, y0, x1, y1 = cv.bbox(t)
            if x1 > cv.winfo_width() - 8:
                cv.move(t, -(x1 - x0) - 28, 0)
                x0, y0, x1, y1 = cv.bbox(t)
            r = cv.create_rectangle(x0 - 6, y0 - 3, x1 + 6, y1 + 3, fill="#f2f2f2", outline="", tags="tipbox")
            cv.tag_lower(r, t)

        def save_card(self):
            if not self.dash:
                return
            types = [("Web page", "*.html")]
            try:
                import PIL
                types.insert(0, ("Picture", "*.png"))
            except ImportError:                            # running from source without Pillow
                pass
            ext = types[0][1][1:]
            path = filedialog.asksaveasfilename(defaultextension=ext, filetypes=types, initialfile="my_fl_stats" +
                                                (f"_{self.dash['year']}" if self.dash["year"] else "") + ext)
            if not path:
                return
            try:
                if ext == ".png" and not path.lower().endswith((".html", ".htm")):
                    dashboard_png(self.dash, path)
                else:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(dashboard_html(self.dash))
            except (OSError, ValueError) as e:       # ValueError: a picture type Pillow doesn't know
                messagebox.showerror(APP, f"Couldn't save the card: {e}")
                return
            self.status.set(f"Saved {path}")
            open_path(path)

        def copy_summary(self):
            if self.dash:
                self.root.clipboard_clear()
                self.root.clipboard_append(dashboard_summary(self.dash))
                self.status.set("Summary copied")

        # ---------------- Projects tab
        def build_projects(self):
            f = ttk.Frame(self.nb, padding=6)
            self.nb.add(f, text="  Projects  ")
            bar = ttk.Frame(f)
            bar.pack(fill="x")
            ttk.Label(bar, text="Folders").pack(side="left")
            self.dirs_var = tk.StringVar(value="; ".join(self.cfg["projects_dirs"]))
            ttk.Entry(bar, textvariable=self.dirs_var).pack(side="left", fill="x", expand=True, padx=4)
            ttk.Button(bar, text="Add…", command=self.add_dir).pack(side="left")
            self.bk_var = tk.BooleanVar(value=self.cfg["include_backups"])
            ttk.Checkbutton(bar, text="Include backups", variable=self.bk_var).pack(side="left", padx=6)
            ttk.Button(bar, text="Scan", command=self.scan).pack(side="left")
            bar2 = ttk.Frame(f)
            bar2.pack(fill="x", pady=4)
            ttk.Label(bar2, text="Filter").pack(side="left")
            self.pfilter = tk.StringVar()
            self.pfilter.trace_add("write", lambda *a: self.fill_projects())
            ttk.Entry(bar2, textvariable=self.pfilter, width=30).pack(side="left", padx=4)
            self.prog = ttk.Progressbar(bar2, length=200)
            self.prog.pack(side="left", padx=8)
            self.ptotal = tk.StringVar()
            ttk.Label(bar2, textvariable=self.ptotal, font=("Segoe UI", 10, "bold")).pack(side="left", padx=8)
            ttk.Button(bar2, text="Export CSV", command=self.export_projects).pack(side="right")
            ttk.Button(bar2, text="Show in folder", command=self.reveal).pack(side="right", padx=4)
            cols = ("Project", "Folder", "Time", "Created", "Saved", "FL", "Plugins")
            fr, self.ptv = self.tree(f, cols, (240, 240, 70, 145, 145, 95, 60),
                                     {"Time": "e", "Plugins": "e"})
            fr.pack(fill="both", expand=True)
            self.row_double(self.ptv, self.open_flp)

        def add_dir(self):
            d = filedialog.askdirectory()
            if d:
                cur = [x for x in self.dirs_var.get().split(";") if x.strip()]
                self.dirs_var.set("; ".join([x.strip() for x in cur] + [os.path.normpath(d)]))

        def load_cached_scan(self):
            """Start-up: rescan in the background. The cache makes unchanged projects instant."""
            if os.path.exists(CACHE_PATH):
                self.scan(startup=True)

        def scan(self, startup=False):
            if getattr(self, "_scanning", False):
                return
            dirs = [d.strip() for d in self.dirs_var.get().split(";") if d.strip()]
            self.cfg["projects_dirs"], self.cfg["include_backups"] = dirs, self.bk_var.get()
            self.save()
            self._scanning = True
            self.status.set("Loading projects…" if startup else "Scanning…")
            inc = self.bk_var.get()

            def prog(i, n):
                self.jobs.put(lambda: (self.prog.configure(maximum=n, value=i),
                                       self.status.set(f"Reading projects {i}/{n}")))

            def work():
                try:
                    saves = []
                    res = scan_projects(dirs, inc, prog, saves=saves)
                    self.jobs.put(lambda: self.after_scan(*res, saves=saves))
                except Exception as e:                    # never leave the status stuck
                    msg = f"Scan failed: {e}"
                    self.jobs.put(lambda: (self.status.set(msg), setattr(self, "_scanning", False)))
            threading.Thread(target=work, daemon=True).start()

        def after_scan(self, projects, errors, cached=False, saves=None):
            self._scanning = False
            self.projects = projects
            self.stats = usage_stats(projects)
            self.saves = saves or []
            self.make_dash()
            self.draw_stats()
            self.usage = usage_by_id(self.stats, self.plugins) if self.plugins else {}
            self.fill_projects()
            self.fill_plugins()
            self.fill_keys()
            msg = f"{len(projects)} projects"
            gone = [d for d in self.cfg["projects_dirs"] if not os.path.exists(d)]
            if gone:
                msg += " · folder not found: " + "; ".join(gone)
            if not self.plugins:
                msg += " · FL's plugin database not found: set it at the bottom of Plugin menus"
            if errors:
                msg += f" · {len(errors)} unreadable: " + ", ".join(os.path.basename(p) for p, _ in errors[:3])
            self.status.set(msg)

        def fill_projects(self):
            tv, q = self.ptv, self.pfilter.get().lower()
            tv.delete(*tv.get_children())
            sv = self.sortvals[tv] = {}
            tot, n = 0.0, 0
            roots, own = [os.path.normpath(d) for d in self.cfg["projects_dirs"]], own_hours(self.projects)
            for pr in self.projects:
                name = os.path.splitext(os.path.basename(pr["path"]))[0]
                folder = os.path.dirname(pr["path"])
                for r in roots:
                    if os.path.normcase(folder + os.sep).startswith(os.path.normcase(r.rstrip("\\/") + os.sep)):
                        folder = os.path.relpath(folder, r)
                        break
                if q and q not in (name + " " + folder).lower():
                    continue
                h = pr["spent_h"]
                tot += own[pr["path"]]
                n += 1
                iid = tv.insert("", "end", values=(name, folder, fmt_hours(h), pr["created"].replace("T", " "),
                                                   pr["saved"].replace("T", " "), pr["version"],
                                                   len(pr["plugins"])))
                sv[iid] = {"Time": h or 0, "Plugins": len(pr["plugins"]), "_path": pr["path"]}
            self.sort(tv, *(getattr(tv, "_sorted", None) or ("Time", True)))
            avg = tot / n if n else 0
            self.ptotal.set(f"{n} projects · {fmt_hours(tot)} total · {fmt_hours(avg)} avg")

        def sel_paths(self):
            return [self.sortvals[self.ptv][i]["_path"] for i in self.ptv.selection()]

        def open_flp(self):
            for p in self.sel_paths()[:1]:
                open_path(p)

        def reveal(self):
            for p in self.sel_paths()[:1]:
                open_path(p, reveal=True)

        def export_projects(self):
            path = filedialog.asksaveasfilename(defaultextension=".csv", initialfile="fl_projects.csv")
            if not path:
                return
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["project", "path", "hours", "created", "saved", "fl_version", "plugins"])
                for pr in self.projects:
                    w.writerow([os.path.splitext(os.path.basename(pr["path"]))[0], pr["path"],
                                pr["spent_h"], pr["created"], pr["saved"], pr["version"], len(pr["plugins"])])
            self.status.set(f"Saved {path}")

        # ---------------- Plugins tab
        def build_plugins(self):
            f = ttk.Frame(self.nb, padding=6)
            self.nb.add(f, text="  Plugins  ")
            bar = ttk.Frame(f)
            bar.pack(fill="x", pady=(0, 4))
            self.kfilter = tk.StringVar(value="All")
            ttk.Combobox(bar, textvariable=self.kfilter, values=("All",) + KINDS, width=11,
                         state="readonly").pack(side="left")
            self.kfilter.trace_add("write", lambda *a: self.fill_plugins())
            ttk.Label(bar, text="Filter").pack(side="left", padx=(8, 0))
            self.plfilter = tk.StringVar()
            self.plfilter.trace_add("write", lambda *a: self.fill_plugins())
            ttk.Entry(bar, textvariable=self.plfilter, width=30).pack(side="left", padx=4)
            ttk.Label(bar, text="Right-click: set key / move folder", foreground="#777").pack(side="right")
            cols = ("Plugin", "Type", "Vendor", "Key", "Folder", "Projects", "Uses", "Last used")
            fr, self.ltv = self.tree(f, cols, (260, 80, 150, 45, 180, 70, 60, 130),
                                     {"Key": "center", "Projects": "e", "Uses": "e"})
            fr.pack(fill="both", expand=True)
            self.ltv.bind("<Button-3>", self.plugin_menu)

        def key_of(self, pid):
            for kind in KINDS:
                for k, v in self.cfg["keys"][kind].items():
                    if v == pid:
                        return k
            return ""

        def fill_plugins(self):
            tv = self.ltv
            tv.delete(*tv.get_children())
            sv = self.sortvals[tv] = {}
            kf, q = self.kfilter.get(), self.plfilter.get().lower()
            for pid, p in self.plugins.items():
                if kf != "All" and p.kind != kf:
                    continue
                if q and q not in (p.name + " " + p.vendor).lower():
                    continue
                u = self.usage.get(pid, {})
                key = self.key_of(pid)
                folder = "(top level)" if key else "/".join(folder_path(p, self.cfg))
                iid = tv.insert("", "end", iid=pid, values=(p.name, p.kind[:-1].replace("Generator", "Instrument"),
                                                            vendor_of(p), key, folder, u.get("projects", 0),
                                                            u.get("uses", 0), u.get("last", "")[:10]))
                sv[iid] = {"Projects": u.get("projects", 0), "Uses": u.get("uses", 0)}
            self.sort(tv, *(getattr(tv, "_sorted", None) or ("Projects", True)))

        def plugin_menu(self, e):
            iid = self.ltv.identify_row(e.y)
            if not iid:
                return
            if iid not in self.ltv.selection():
                self.ltv.selection_set(iid)
            p = self.plugins[iid]
            m = tk.Menu(self.root, tearoff=0)
            km = tk.Menu(m, tearoff=0)
            keys = self.cfg["keys"][p.kind]
            km.add_command(label="(none)", command=lambda: self.set_key(p.kind, None, iid))
            for k in KEY_ORDER:
                occ = self.plugins[keys[k]].name if keys.get(k) in self.plugins else ""
                km.add_command(label=f"{k}   {occ}", command=lambda k=k: self.set_key(p.kind, k, iid))
            m.add_cascade(label="Set key", menu=km)
            fm = tk.Menu(m, tearoff=0)
            fm.add_command(label="(auto)", command=lambda: self.set_folder(None))
            for c in CATEGORIES[p.kind]:
                fm.add_command(label=c, command=lambda c=c: self.set_folder(c))
            m.add_cascade(label="Move to folder", menu=fm)
            m.tk_popup(e.x_root, e.y_root)

        def set_folder(self, cat):
            for pid in self.ltv.selection():
                if cat and cat in CATEGORIES[self.plugins[pid].kind]:
                    self.cfg["folders"][pid] = cat
                elif not cat:
                    self.cfg["folders"].pop(pid, None)
            self.save()
            self.fill_plugins()
            self.refresh_preview()

        def set_key(self, kind, key, pid):
            keys = self.cfg["keys"][kind]
            for k in [k for k, v in keys.items() if v == pid]:
                del keys[k]
            if key:
                keys[key] = pid
            self.save()
            self.fill_plugins()
            self.fill_keys()

        # ---------------- Menus tab
        def build_menus(self):
            f = ttk.Frame(self.nb, padding=6)
            self.nb.add(f, text="  Plugin menus  ")
            left = ttk.Frame(f)
            left.pack(side="left", fill="y")
            self.kind = tk.StringVar(value="Effects")
            kb = ttk.Frame(left)
            kb.pack(fill="x")
            for k, lab in (("Effects", "Mixer effects"), ("Generators", "Instruments")):
                ttk.Radiobutton(kb, text=lab, value=k, variable=self.kind,
                                command=self.fill_keys).pack(side="left", padx=(0, 10))
            fr, self.ktv = self.tree(left, ("Key", "Plugin", "Projects"), (40, 220, 64),
                                     {"Key": "center", "Projects": "e"})
            fr.pack(fill="y", expand=True, pady=4)
            self.row_double(self.ktv, self.pick_plugin)
            self.ktv.bind("<Delete>", lambda e: self.clear_key())
            b = ttk.Frame(left)
            b.pack(fill="x")
            ttk.Button(b, text="Fill empty by usage", command=lambda: self.autofill(False)).pack(fill="x")
            ttk.Button(b, text="Re-rank all by usage", command=lambda: self.autofill(True)).pack(fill="x", pady=2)
            ttk.Button(b, text="Import current FL menus", command=self.do_import).pack(fill="x")
            ttk.Label(left, text="Double-click: change · Del: clear\nC S T M P are FL's own keys",
                      foreground="#777").pack(anchor="w", pady=4)

            right = ttk.Frame(f)
            right.pack(side="left", fill="both", expand=True, padx=(12, 0))
            opt = ttk.LabelFrame(right, text="Names", padding=6)
            opt.pack(fill="x")
            self.v = {}

            def row(r, label, widget):
                ttk.Label(opt, text=label).grid(row=r, column=0, sticky="w", pady=2)
                widget.grid(row=r, column=1, sticky="w", padx=6, pady=2)

            self.v["style"] = tk.StringVar(value=self.cfg["style"])
            row(0, "Folder entries start with", ttk.Combobox(opt, textvariable=self.v["style"], width=30,
                                                             values=list(STYLES), state="readonly"))
            self.v["custom_chars"] = tk.StringVar(value=self.cfg["custom_chars"])
            row(1, "Custom symbols", ttk.Entry(opt, textvariable=self.v["custom_chars"], width=32))
            self.v["sep"] = tk.StringVar(value=self.cfg["sep"])
            row(2, "Hotkey separator", ttk.Combobox(opt, textvariable=self.v["sep"], width=8,
                                                     values=SEPARATORS))
            chk = ttk.Frame(opt)
            chk.grid(row=0, column=2, rowspan=3, sticky="nw", padx=16)
            for key, lab in (("equalise", "Line names up (pad symbols to equal width)"),
                             ("strip_fruity", "Remove “Fruity ” from names"),
                             ("shorten_vendor", "Shorten names in vendor folders (kHs, RX 11, AVOX…)")):
                self.v[key] = tk.BooleanVar(value=self.cfg[key])
                ttk.Checkbutton(chk, text=lab, variable=self.v[key]).pack(anchor="w")
            ff = ttk.Frame(chk)
            ff.pack(anchor="w", pady=(4, 0))
            ttk.Label(ff, text="FL menu font").pack(side="left")
            self.v["font"] = tk.StringVar(value=self.cfg["font"])
            ttk.Combobox(ff, textvariable=self.v["font"], width=12,
                         values=list(FONT_FILES)).pack(side="left", padx=4)
            self.v["px"] = tk.IntVar(value=self.px)
            ttk.Spinbox(ff, from_=8, to=40, textvariable=self.v["px"], width=4).pack(side="left")
            ttk.Label(ff, text="px").pack(side="left")
            for var in self.v.values():
                var.trace_add("write", lambda *a: self.on_option())

            pv = ttk.LabelFrame(right, text="Preview (sorted the way Windows/FL sorts)", padding=6)
            pv.pack(fill="both", expand=True, pady=6)
            pb = ttk.Frame(pv)
            pb.pack(fill="x")
            ttk.Label(pb, text="Menu").pack(side="left")
            self.pv_folder = tk.StringVar()
            self.pv_combo = ttk.Combobox(pb, textvariable=self.pv_folder, width=44, state="readonly")
            self.pv_combo.pack(side="left", padx=4)
            self.pv_combo.bind("<<ComboboxSelected>>", lambda e: self.draw_preview())
            self.pv_count = tk.StringVar()
            ttk.Label(pb, textvariable=self.pv_count, foreground="#777").pack(side="left", padx=6)
            txf = ttk.Frame(pv)
            txf.pack(fill="both", expand=True, pady=4)
            self.ptext = tk.Text(txf, wrap="none", relief="solid", borderwidth=1, background="#2b2b2b",
                                 foreground="#e8e8e8", padx=10, pady=6, cursor="arrow")
            sb = ttk.Scrollbar(txf, command=self.ptext.yview)
            self.ptext.configure(yscrollcommand=sb.set)
            self.ptext.pack(side="left", fill="both", expand=True)
            sb.pack(side="right", fill="y")
            self.ptext.bind("<Double-1>", self.preview_open)
            self.notes = tk.StringVar()
            ttk.Label(pv, textvariable=self.notes, foreground="#b35c00", wraplength=760).pack(anchor="w")

            act = ttk.Frame(right)
            act.pack(fill="x")
            ttk.Label(act, text="Plugin database").pack(side="left")
            self.db_var = tk.StringVar(value=self.cfg["db"])
            ttk.Entry(act, textvariable=self.db_var).pack(side="left", fill="x", expand=True, padx=4)
            ttk.Button(act, text="…", width=3, command=self.pick_db).pack(side="left")
            ttk.Button(act, text="Restore backup…", command=self.restore).pack(side="right", padx=(6, 0))
            ttk.Button(act, text="Apply to FL", command=self.apply).pack(side="right", padx=(6, 0))

        def on_option(self):
            try:
                for k, var in self.v.items():
                    self.cfg[k] = var.get()
            except tk.TclError:
                return
            self.px = self.cfg["px"]
            self.save()
            if getattr(self, "_pending", None):
                self.root.after_cancel(self._pending)
            self._pending = self.root.after(150, self.refresh_preview)

        def pick_db(self):
            d = filedialog.askdirectory(initialdir=self.db_var.get())
            if d:
                self.db_var.set(os.path.normpath(d))
                self.load_db()

        def load_db(self, first=False):
            self.cfg["db"] = self.db_var.get()
            try:
                self.plugins = load_installed(self.cfg["db"], self.cfg)
            except OSError as e:
                self.plugins = {}
                self.fill_plugins()
                self.status.set(f"Plugin database not found: {e}")
                return
            if first and not os.path.exists(CONFIG_PATH):
                got = import_layout(self.cfg["db"], self.cfg, self.plugins)
                self.status.set(f"Imported current FL menus: {got['keys']} hotkeys, {got['folders']} folder "
                                f"placements")
            self.save()
            self.usage = usage_by_id(self.stats, self.plugins) if self.stats else {}
            if self.projects:                              # relabel stats with installed names
                self.make_dash()
                self.draw_stats()
            self.fill_plugins()
            self.fill_keys()

        def fill_keys(self):
            tv = self.ktv
            tv.delete(*tv.get_children())
            keys = self.cfg["keys"][self.kind.get()]
            for k in KEY_ORDER:
                pid = keys.get(k)
                p = self.plugins.get(pid)
                tv.insert("", "end", iid=k, values=(k, p.name if p else ("?" + pid.split("/")[-1] if pid else ""),
                                                     self.usage.get(pid, {}).get("projects", "") if p else ""))
            self.refresh_preview()

        def clear_key(self):
            keys = self.cfg["keys"][self.kind.get()]
            for k in self.ktv.selection():
                keys.pop(k, None)
            self.save()
            self.fill_keys()
            self.fill_plugins()

        def autofill(self, everything):
            kind = self.kind.get()
            keys = self.cfg["keys"][kind]
            if not self.usage:
                messagebox.showinfo(APP, "Scan your projects first (Projects tab).")
                return
            if everything:
                if not messagebox.askyesno(APP, f"Replace all {len(keys)} {kind.lower()} hotkeys with your "
                                                f"most-used plugins?"):
                    return
                keys.clear()
            ranked = [i for i in rank_by_usage(kind, self.plugins, self.usage) if i not in keys.values()]
            for k in KEY_ORDER:
                if k not in keys and ranked:
                    keys[k] = ranked.pop(0)
            self.save()
            self.fill_keys()
            self.fill_plugins()

        def do_import(self):
            got = import_layout(self.cfg["db"], self.cfg, self.plugins)
            self.save()
            self.fill_keys()
            self.fill_plugins()
            self.status.set(f"Imported {got['keys']} hotkeys, {got['folders']} folder placements")

        def pick_plugin(self):
            sel = self.ktv.selection()
            if not sel:
                return
            key, kind = sel[0], self.kind.get()
            top = tk.Toplevel(self.root)
            top.title(f"Key {key}")
            top.transient(self.root)
            q = tk.StringVar()
            ent = ttk.Entry(top, textvariable=q, width=50)
            ent.pack(fill="x", padx=8, pady=8)
            lb = tk.Listbox(top, height=22, activestyle="none")
            lb.pack(fill="both", expand=True, padx=8)
            ids = sorted((i for i, p in self.plugins.items() if p.kind == kind),
                         key=lambda i: (-self.usage.get(i, {}).get("projects", 0), self.plugins[i].name.lower()))
            shown = []

            def fill(*_):
                lb.delete(0, "end")
                shown.clear()
                for i in ids:
                    p = self.plugins[i]
                    if q.get().lower() in p.name.lower():
                        n = self.usage.get(i, {}).get("projects", 0)
                        k = self.key_of(i)
                        lb.insert("end", f"{p.name}   ·  {n} projects" + (f"  [{k}]" if k else ""))
                        shown.append(i)
            q.trace_add("write", fill)
            fill()

            def ok(*_):
                cur = lb.curselection() or ((0,) if shown else ())
                if cur:
                    self.set_key(kind, key, shown[cur[0]])
                top.destroy()
            lb.bind("<Double-1>", ok)
            ent.bind("<Return>", ok)
            ent.bind("<Down>", lambda e: (lb.focus_set(), lb.selection_set(0)))
            lb.bind("<Return>", ok)
            top.bind("<Escape>", lambda e: top.destroy())
            ent.focus_set()

        def plans(self):
            fam = (self.cfg["font"], int(self.cfg["px"] or self.px))
            if not self.metrics or self.metrics_family != fam:
                self.metrics, self.metrics_family = Metrics(*fam), fam
            return {k: build_plan(self.cfg, self.plugins, k, self.metrics) for k in KINDS}

        def refresh_preview(self):
            if not self.plugins:
                return
            self.cur_plans = self.plans()
            plan = self.cur_plans[self.kind.get()]
            names = ["Top level"] + ["  /  ".join(d) for d in sorted(plan.menus) if d]
            self.pv_keys = [()] + [d for d in sorted(plan.menus) if d]
            self.pv_combo["values"] = names
            if self.pv_folder.get() not in names:
                self.pv_folder.set(names[0])
            self.notes.set("\n".join(plan.notes))
            self.draw_preview()

        def draw_preview(self):
            plan = self.cur_plans[self.kind.get()]
            names = list(self.pv_combo["values"])
            d = self.pv_keys[names.index(self.pv_folder.get())] if self.pv_folder.get() in names else ()
            rows = plan.menus.get(d, [])
            spec = (self.cfg["font"], -int(self.cfg["px"] or self.px))
            if getattr(self, "_pv_spec", None) != spec:
                self._pv_font, self._pv_spec = tkfont.Font(family=spec[0], size=spec[1]), spec
            fnt = self._pv_font
            t = self.ptext
            t.configure(state="normal", font=fnt)
            t.tag_configure("folder", foreground="#9fc6ff")
            t.tag_configure("dim", foreground="#7a7a7a")
            t.delete("1.0", "end")
            for label, isf in rows:
                tags = ("folder",) if isf else ()
                m = LEAD.match(label)
                if m and self.metrics.ok:      # put the name where FL will: this window falls back to other fonts
                    x = self.metrics.pxw(m.group())
                    t.tag_configure(f"x{x}", tabs=(x,))
                    label, tags = m.group(1) + "\t" + label[m.end():], tags + (f"x{x}",)
                t.insert("end", label, tags)
                t.insert("end", "   ›\n" if isf else "\n", ("dim",))
            self.pv_rows = rows
            t.configure(state="disabled")
            nf = sum(1 for _, f in rows if not f)
            self.pv_count.set(f"{nf} plugins, {len(rows) - nf} folders")

        def preview_open(self, e):
            i = int(self.ptext.index(f"@{e.x},{e.y}").split(".")[0]) - 1
            if i >= len(self.pv_rows):
                return
            line = self.pv_rows[i][0]
            plan = self.cur_plans[self.kind.get()]
            names = list(self.pv_combo["values"])
            cur = self.pv_keys[names.index(self.pv_folder.get())]
            tgt = cur + (line,)
            if tgt in plan.menus:
                self.pv_folder.set(names[self.pv_keys.index(tgt)])
                self.draw_preview()

        def apply(self):
            if not self.plugins:
                return
            plans = self.plans()
            n = sum(len(p.files) for p in plans.values())
            warn = "\n\nFL Studio looks open — close it first." if fl_running() else ""
            if not messagebox.askyesno(APP, f"Rebuild FL's plugin menus ({n} entries)?\n\nYour current menus are "
                                            f"moved to a backup first; Restore undoes this.{warn}"):
                return
            try:
                dest, n = apply_plans(self.cfg["db"], plans, self.plugins)
            except OSError as e:
                messagebox.showerror(APP, f"Couldn't apply: {e}\n\nYour menus weren't changed. If FL Studio "
                                          f"is open, close it and try again.")
                return
            self.load_db()                                 # entries that live in the menus have moved
            self.status.set(f"Done: {n} entries written. Backup: {dest}. Restart FL Studio to see them.")

        def restore(self):
            bks = list_backups(self.cfg["db"])
            if not bks:
                messagebox.showinfo(APP, "No backups yet.")
                return
            top = tk.Toplevel(self.root)
            top.title("Restore plugin menus")
            top.transient(self.root)
            lb = tk.Listbox(top, width=48, height=min(16, len(bks)))
            for i, b in enumerate(bks):
                lb.insert("end", b + ("   (oldest — likely FL's original)" if i == len(bks) - 1 else ""))
            lb.pack(padx=8, pady=8)
            lb.selection_set(0)

            def go():
                if not lb.curselection():
                    return
                stamp = bks[lb.curselection()[0]]
                if fl_running() and not messagebox.askyesno(APP, "FL Studio looks open. Restore anyway?",
                                                            parent=top):
                    return
                try:
                    restore_backup(self.cfg["db"], stamp)
                except OSError as e:
                    messagebox.showerror(APP, f"Couldn't restore: {e}\n\nYour menus weren't changed.", parent=top)
                    return
                top.destroy()
                self.load_db()
                self.status.set(f"Restored {stamp}. Restart FL Studio.")
            ttk.Button(top, text="Restore selected", command=go).pack(pady=(0, 8))

    root = tk.Tk()
    run_gui.app = App(root)
    root.mainloop()


# ===========================================================================
# CLI
# ===========================================================================
def _safe_console():
    """Symbols must not crash printing: Windows consoles default to cp1252, and the windowed
    .exe has no console at all."""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name)
        if stream is None:
            setattr(sys, name, open(os.devnull, "w", encoding="utf-8"))
        else:
            try:
                stream.reconfigure(errors="replace")
            except (AttributeError, ValueError):
                pass


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    _safe_console()
    if not argv:
        return run_gui()
    ap = argparse.ArgumentParser(prog="flkit", description=f"{APP} {VERSION}")
    ap.add_argument("--db", help="Plugin database folder")
    ap.add_argument("--config", default=CONFIG_PATH)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="project time + plugin usage")
    s.add_argument("folders", nargs="*")
    s.add_argument("--backups", action="store_true")
    s.add_argument("--csv")
    s.add_argument("--top", type=int, default=15)
    sc = sub.add_parser("stats", help="dashboard: summary + HTML stats card")
    sc.add_argument("folders", nargs="*")
    sc.add_argument("--html", default="my_fl_stats.html")
    sc.add_argument("--png", help="also save the card as a picture (needs Pillow)")
    sc.add_argument("--year", type=int)
    sub.add_parser("import", help="read current FL menus into the config")
    p = sub.add_parser("preview", help="print the menus that apply would write")
    p.add_argument("--kind", choices=KINDS, default="Effects")
    p.add_argument("--all", action="store_true", help="every folder, not just top level")
    a = sub.add_parser("apply", help="back up and rebuild FL's menus")
    a.add_argument("--yes", action="store_true")
    r = sub.add_parser("restore", help="restore a backup (newest if none given)")
    r.add_argument("stamp", nargs="?")
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    if args.db:
        cfg["db"] = args.db

    if args.cmd == "scan":
        folders = args.folders or cfg["projects_dirs"]
        projs, errs = scan_projects(folders, args.backups,
                                    lambda i, n: print(f"\r{i}/{n}", end="", file=sys.stderr))
        print(file=sys.stderr)
        projs.sort(key=lambda p: -(p["spent_h"] or 0))
        tot = sum(own_hours(projs).values())
        print(f"{len(projs)} projects, {fmt_hours(tot)} total, {len(errs)} unreadable")
        for pr in projs[:args.top]:
            print(f"{fmt_hours(pr['spent_h']):>8}  {pr['version']:<12} {os.path.basename(pr['path'])}")
        st = usage_stats(projs)
        print("\nMost used plugins (projects / uses):")
        for name, s_ in sorted(st.items(), key=lambda t: -t[1]["projects"])[:args.top]:
            print(f"{s_['projects']:>5} {s_['uses']:>5}  {name}")
        if args.csv:
            with open(args.csv, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(["project", "path", "hours", "created", "saved", "fl_version", "plugins"])
                for pr in projs:
                    w.writerow([os.path.splitext(os.path.basename(pr["path"]))[0], pr["path"], pr["spent_h"],
                                pr["created"], pr["saved"], pr["version"], len(pr["plugins"])])
        return 0

    if args.cmd == "stats":
        folders = args.folders or cfg["projects_dirs"]
        saves = []
        projs, _ = scan_projects(folders, saves=saves)
        if not projs:
            print("No projects found in " + ", ".join(folders), file=sys.stderr)
            return 1
        try:
            plugins = load_installed(cfg["db"], cfg)
        except OSError:
            plugins = None
        d = compute_dashboard(projs, saves, usage_stats(projs), plugins=plugins, year=args.year)
        with open(args.html, "w", encoding="utf-8") as f:
            f.write(dashboard_html(d))
        print(dashboard_summary(d))
        print("Wrote", args.html)
        if args.png:
            try:
                dashboard_png(d, args.png)
            except ImportError:
                print("--png needs Pillow: pip install pillow", file=sys.stderr)
                return 1
            print("Wrote", args.png)
        return 0

    plugins = load_installed(cfg["db"], cfg)
    if args.cmd == "import":
        got = import_layout(cfg["db"], cfg, plugins)
        save_json(args.config, cfg)
        print(f"Imported {got['keys']} hotkeys, {got['folders']} folder placements -> {args.config}")
        return 0
    metrics = Metrics(cfg["font"], cfg.get("px", 0))
    plans = {k: build_plan(cfg, plugins, k, metrics) for k in KINDS}
    if args.cmd == "preview":
        plan = plans[args.kind]
        for d in sorted(plan.menus, key=lambda d: (len(d), d)):
            if d and not args.all:
                continue
            print("/".join(d) or "[top]")
            for label, isf in plan.menus[d]:
                print("   ", label + ("  ›" if isf else ""))
        for n in plan.notes:
            print("NOTE:", n)
        return 0
    if args.cmd == "apply":
        n = sum(len(p.files) for p in plans.values())
        if fl_running():
            print("FL Studio is running - close it first.")
            return 1
        if not args.yes and input(f"Rebuild {n} menu entries (current menus get backed up)? [y/N] ").lower() != "y":
            return 1
        dest, n = apply_plans(cfg["db"], plans, plugins)
        print(f"Wrote {n} entries. Backup: {dest}")
        return 0
    if args.cmd == "restore":
        bks = list_backups(cfg["db"])
        stamp = args.stamp or (bks[0] if bks else None)
        if not stamp:
            print("No backups.")
            return 1
        restore_backup(cfg["db"], stamp)
        print(f"Restored {stamp}")
        return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
