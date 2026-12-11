#!/usr/bin/env python3
"""FL Kit - FL Studio project time, plugin usage and hotkeyed plugin menus.

Windows, Python 3.8+, standard library only.
  GUI:  python flkit.py
  CLI:  python flkit.py scan|import|preview|apply|restore --help
"""
import argparse
import csv
import ctypes
import datetime as dt
import functools
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
from collections import defaultdict

APP = "FL Kit"
VERSION = "1.0.0"
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("FLKIT_HOME", HERE)
CONFIG_PATH = os.path.join(DATA_DIR, "flkit_config.json")
CACHE_PATH = os.path.join(DATA_DIR, "flkit_cache.json")
KINDS = ("Effects", "Generators")

# Hotkeys: hand-optimal order (left hand / WASD first). C S T M P are FL's own menu keys.
RESERVED = "CSTMP"
KEY_ORDER = "DWAEFQRXZ2314GVB5HY6UJN7IK8OL90"
assert len(set(KEY_ORDER)) == 31 and not set(KEY_ORDER) & set(RESERVED)

CATEGORIES = {
    "Effects": ["Creative", "Delay", "Dynamics", "EQ & Filter", "Modulation", "Other FX",
                "Reverb", "Saturation", "Stereo & Utility", "Vocal & Pitch", "Not Noise"],
    "Generators": ["Drums", "MIDI & Utility", "Samplers & ROMplers", "Synths", "Not Noise"],
}
SPECIAL = {"Not Noise"}              # shown after the normal folders ("›› ")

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
    "vendor_folders": {"Kilohearts": "kHz"},
    "ignore": ["Fruity Wrapper"],
    "prefer_format": ["VST3", "CLAP", "VST"],
}


# ===========================================================================
# Config / paths
# ===========================================================================
def documents_dir():
    if os.name == "nt":
        try:
            buf = ctypes.create_unicode_buffer(1024)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:
                return buf.value
        except Exception:
            pass
    return os.path.join(os.path.expanduser("~"), "Documents")


def default_db():
    return os.path.join(documents_dir(), "Image-Line", "FL Studio", "Presets", "Plugin database")


def default_projects():
    return os.path.join(documents_dir(), "Image-Line", "FL Studio", "Projects")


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
    cfg.update(load_json(path, {}))
    for k in KINDS:
        cfg["keys"].setdefault(k, {})
    cfg["db"] = cfg["db"] or default_db()
    cfg["projects_dirs"] = cfg["projects_dirs"] or [default_projects()]
    return cfg


def screen_px():
    """FL's menu text in pixels: 9 pt at the current Windows DPI."""
    dpi = 96
    if os.name == "nt":
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
        except Exception:
            pass
    return max(8, round(9 * dpi / 72))


# ===========================================================================
# FLP parsing (project time + plugins)
# ===========================================================================
EV_VERSION, EV_INSERT, EV_INTERNAL, EV_TIME = 199, 236, 201, 237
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
    version, created, spent = "", None, None
    plugins, wrappers, named = [], defaultdict(int), defaultdict(int)
    for eid, val in iter_events(data):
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
        elif eid == EV_INSERT:
            in_mixer = True
        elif eid == EV_INTERNAL:
            raw = val.decode("utf-16-le" if utf16 else "latin-1", "replace")
            name = raw.split("\x00", 1)[0].strip()
            if name == "Fruity Wrapper":
                wrappers[role] += 1
            elif name not in NOT_PLUGINS:
                plugins.append((name, "Image-Line", role))
        elif eid >= 210 and len(val) >= 16:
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
        "spent_h": round(spent * 24, 4) if spent is not None else None,
        "plugins": plugins,
    }


def is_backup(path):
    low = path.lower().replace("\\", "/")
    base = os.path.basename(low)
    return "/backup/" in low or "autosave" in base or "overwritten at" in base or base.startswith("~")


def find_flps(folders, include_backups=False):
    seen = set()
    for top in folders:
        if os.path.isfile(top) and top.lower().endswith(".flp"):
            yield top
            continue
        for root, _dirs, files in os.walk(top):
            for fn in files:
                full = os.path.join(root, fn)
                if fn.lower().endswith(".flp") and full not in seen:
                    if include_backups or not is_backup(full):
                        seen.add(full)
                        yield full


def scan_projects(folders, include_backups=False, progress=None, cache_path=CACHE_PATH):
    cache = load_json(cache_path, {}) if cache_path else {}
    files = list(find_flps(folders, include_backups))
    out, errors, fresh = [], [], {}
    for i, path in enumerate(files):
        try:
            st = os.stat(path)
            sig = [st.st_mtime, st.st_size]
            hit = cache.get(path)
            if hit and hit[0] == sig:
                info = hit[1]
            else:
                info = project_info(path)
            fresh[path] = [sig, info]
            out.append(dict(info, path=path, saved=dt.datetime.fromtimestamp(st.st_mtime)
                            .isoformat(timespec="minutes")))
        except (OSError, FLPError, struct.error) as e:
            errors.append((path, str(e)))
        if progress and (i % 10 == 0 or i == len(files) - 1):
            progress(i + 1, len(files))
    if cache_path:
        try:
            save_json(cache_path, fresh)
        except OSError:
            pass
    return out, errors


def usage_stats(projects):
    """name -> dict(projects, uses, fx, inst, vendor, last)"""
    st = defaultdict(lambda: {"projects": 0, "uses": 0, "fx": 0, "inst": 0, "vendor": "", "last": ""})
    for pr in projects:
        seen = set()
        for name, vendor, role in pr["plugins"]:
            s = st[name]
            s["uses"] += 1
            s["fx" if role == "Effect" else "inst"] += 1
            s["vendor"] = s["vendor"] or vendor
            s["last"] = max(s["last"], pr["saved"])
            if name not in seen:
                seen.add(name)
                s["projects"] += 1
    return dict(st)


def fmt_hours(h):
    if h is None:
        return "–"
    m = int(round(h * 60))
    return f"{m // 60}:{m % 60:02d}"


# ===========================================================================
# Plugin database
# ===========================================================================
def norm(s):
    s = re.sub(r"[^a-z0-9]", "", s.lower())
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
    __slots__ = ("id", "kind", "fmt", "name", "vendor", "cat", "file", "nfo", "fst")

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
                if k not in best or rank(p.fmt) < rank(best[k].fmt):
                    best[k] = p
    # vendor-less aliases of real plugins (iZOzoneImager2 = Ozone Imager 2)
    norms = {n for (_k, n) in best}
    for k, p in list(best.items()):
        if not p.vendor and any(k[1] != n and len(n) >= 6 and k[1].endswith(n) for n in norms):
            del best[k]
    return {p.id: p for p in best.values()}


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
        ("Not Noise", r"notebook|big clock|razer|zgame|video"),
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
        ("Not Noise", r"dance|video"),
        ("Drums", r"drum|kick|fpc|beat"),
        ("Samplers & ROMplers", r"sampl|slice|directwave|kontakt|soundfont|splice|symphony|orchestra|"
                                r"flex|keys|piano|guitar"),
        ("MIDI & Utility", r"controller|midi|patcher|dashboard|rewire|vsti"),
    ],
}
NFO_CATS = [("Reverb", "Reverb"), ("Delay", "Delay"), ("Dynamics", "Dynamics"), ("EQ", "EQ & Filter"),
            ("Filter", "EQ & Filter"), ("Distortion", "Saturation"), ("Modulation", "Modulation"),
            ("Pitch", "Vocal & Pitch"), ("Restoration", "Vocal & Pitch"), ("Spatial", "Stereo & Utility"),
            ("Tools", "Stereo & Utility"), ("Analyzer", "Stereo & Utility")]


def category_of(p, cfg):
    vf = cfg.get("vendor_folders", {})
    v = vendor_of(p)
    if v in vf:
        return vf[v]
    if p.id in cfg.get("folders", {}):
        return cfg["folders"][p.id]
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


def match_installed(name, kind, plugins, _cache={}):
    """FLP plugin name -> installed plugin id (or None)."""
    key = (name, kind, id(plugins))
    if key in _cache:
        return _cache[key]
    n = norm(name)
    pool = [p for p in plugins.values() if p.kind == kind] + \
           [p for p in plugins.values() if p.kind != kind]
    hit = next((p for p in pool if norm(p.name) == n), None)
    if not hit and n.startswith("fruity"):
        hit = next((p for p in pool if norm(p.name) == n[6:]), None)
    if not hit:
        nv = norm(re.sub(r"^(fabfilter|izotope|antares|valhalla|xfer|baby audio)\s*", "", name, flags=re.I))
        hit = next((p for p in pool if norm(p.name) == nv), None)
    if not hit and len(n) >= 4:
        cands = [p for p in pool if len(norm(p.name)) >= 4 and norm(p.name) in n]
        hit = max(cands, key=lambda p: len(p.name)) if cands else None
    if not hit and len(n) >= 4:                           # "Auto-Key" -> "Auto-Key 2"
        cands = [p for p in pool if norm(p.name).startswith(n) and len(norm(p.name)) - len(n) <= 2]
        hit = min(cands, key=lambda p: len(p.name)) if cands else None
    _cache[key] = hit.id if hit else None
    return _cache[key]


def usage_by_id(stats, plugins):
    out = defaultdict(lambda: {"projects": 0, "uses": 0, "last": ""})
    for name, s in stats.items():
        kind = "Effects" if s["fx"] >= s["inst"] else "Generators"
        pid = match_installed(name, kind, plugins)
        if pid:
            o = out[pid]
            o["projects"] += s["projects"]
            o["uses"] += s["uses"]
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
              "Verdana": "verdana.ttf", "Calibri": "calibri.ttf", "DejaVu Sans": "DejaVuSans.ttf"}
FALLBACK_FILES = ["seguisym.ttf", "seguiemj.ttf", "segoeui.ttf", "arial.ttf", "msgothic.ttc",
                  "DejaVuSans.ttf"]
PAD_CHARS = "\u200a\u202f\u2006\u2009\u2008\u205f\u2005\u0020\u2004\u2002\u2007"


def font_dirs():
    dirs = [os.environ.get("FLKIT_FONT_DIR", "")]
    if os.name == "nt":
        dirs += [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")]
    dirs += ["/usr/share/fonts/truetype/dejavu"]
    return [d for d in dirs if d and os.path.isdir(d)]


class Metrics:
    """Text width in em using the menu font plus Windows' usual fallback fonts."""

    def __init__(self, family="Segoe UI", px=0):
        self.px = px or screen_px()       # menus are drawn with whole-pixel glyph advances
        self.fonts, self.primary = [], None
        files = [FONT_FILES.get(family, family.lower().replace(" ", "") + ".ttf")] + FALLBACK_FILES
        for fn in files:
            for d in font_dirs():
                path = os.path.join(d, fn)
                if os.path.exists(path):
                    try:
                        f = TTF(path)
                    except Exception:
                        continue
                    self.fonts.append(f)
                    self.primary = self.primary or f
                    break
        self.ok = self.primary is not None
        self._combos = None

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
        if not hasattr(self, "_pxc"):
            self._pxc = [(em, self.pxw(st), st) for em, st in self.combos()]
        w, p = self.w(text), self.pxw(text)
        return min(self._pxc, key=lambda t: abs(p + t[1] - target_px) * 4 +
                   abs(w + t[0] - target_em) * self.px + 0.05 * len(t[2]))[2]


# ===========================================================================
# Entry name styles
# ===========================================================================
MIXED = ("°·⁂⁎⁑⁕⁘⁙∗∘⊕⊖⊗⊘⊙⊚⊛⊜⊝⊹⋄⋆⋈⌑⌘⌬⍟□▢▫△▵▷▹▽▿◁◃◇◊○◌◎◦"
         "☆✧✩✫✬✭✮✰✲✳✻✼❁⟡⬦⬨⬫")              # nothing wider than ~0.9 em in Segoe UI
CIRCLED = "".join(chr(c) for c in list(range(0x2460, 0x2474)) + list(range(0x3251, 0x3260)) +
                  list(range(0x32B1, 0x32C0)))
STYLES = {
    "Mixed symbols  ° ※ ⊕ □ ☆": ("spread", MIXED),
    "Shapes  △ ▷ ◇ ○ ■": ("spread", "△▲▵▷►▹▽▼▿◁◄◃◇◆◈○◎●□■◘◙⬦⬨"),
    "Stars  ☆ ✧ ✩ ✮ ❁": ("spread", "☆✧✩✫✬✭✮✰✲✳✻✼❁"),
    "Dots  · • ◦ ○ ●": ("spread", "·•◦∘○◌◎●"),
    "Arrows  → ▸ ➔ ➜ ➤": ("spread", "→⇒▸►➔➜➝➞➢➤"),
    "Suits  ♠ ♣ ♥ ♦": ("spread", "♠♤♣♧♥♡♦♢"),
    "Fill bars  ▏▎▍▌█": ("spread", "▏▎▍▌▋▊▉█"),
    "Braille fill  ⠁⠃⠇⡇⣿": ("spread", "⠁⠃⠇⡇⣇⣧⣷⣿"),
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


def ordered_pool(chars):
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


def style_prefixes(n, style, custom=""):
    kind, chars = STYLES.get(style, STYLES[DEFAULTS["style"]])
    if kind == "custom":
        kind, chars = "spread", custom or "•"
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
    return spread(ordered_pool(chars), n)


def assign_prefixes(groups, style, custom):
    """groups of names (each in FL order, listed one after another) -> one prefix per name,
    numbered/spread across all groups, keeping each group's order once prepended."""
    names = [n for g in groups for n in g]
    for st in (style, "Same: bullet  •", "Numbers  01 02 03"):
        pre = style_prefixes(len(names), st, custom)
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
    return ("›› " if special else "› ") + cat


class Plan:
    """files: [(dirs tuple, stem, plugin id)]   menus: {dirs: [(label, is_folder)] in FL order}"""

    def __init__(self):
        self.files, self.dirs, self.menus, self.notes = [], [], {}, []


def build_plan(cfg, plugins, kind, metrics=None):
    plan = Plan()
    keys = {k: v for k, v in cfg["keys"].get(kind, {}).items() if k in KEY_ORDER and v in plugins}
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
        pre, fell = assign_prefixes([subs, fnames], style, custom)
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
            stem = label(path, name, False)
            while stem.lower() in used:
                stem += " 2"
            used.add(stem.lower())
            plan.files.append((d, stem, pid))
            rows.append((stem, False))
        plan.menus[d] = fl_sorted(subs, key=lambda t: t[0]) + fl_sorted(rows, key=lambda t: t[0])
    dropped = [k for k in cfg["keys"].get(kind, {}) if k in RESERVED]
    if dropped:
        plan.notes.append(f"Keys {', '.join(dropped)} are FL's own; those plugins go to folders")
    if cfg.get("equalise") and not eq:
        plan.notes.append("Font files not found: names not width-equalised")
    return plan


# ===========================================================================
# Import / apply / restore
# ===========================================================================
_WS = r"[\s\u2000-\u200a\u202f\u205f]"
KEY_FILE = re.compile(r"^([0-9A-Z])(?:" + _WS + r"*[·•|│:▸›)\-–]|" + _WS + r"{2,})")


def clean_segment(s):
    s = s.lstrip("› ").strip()
    m = re.match(r"^[^\w(]+\s+(.+)$", s)
    return m.group(1) if m else s


def import_layout(db, cfg, plugins):
    """Read the current FL menus (made by this tool or the old sorter) into cfg. -> summary"""
    got = {"keys": 0, "folders": 0}
    for kind in KINDS:
        base = os.path.join(db, kind)
        if not os.path.isdir(base):
            continue
        keys = {}
        for dp, dirs, files in os.walk(base):
            rel = os.path.relpath(dp, base)
            segs = [] if rel == "." else rel.replace("\\", "/").split("/")
            if segs and segs[0].lower() == "new":
                dirs[:] = []
                continue
            for fn in files:
                if not fn.lower().endswith(".nfo"):
                    continue
                pf = read_nfo(os.path.join(dp, fn)).get("ps_presetfilename", "")
                m = re.search(r"Installed[\\/](.+)\.fst$", pf, re.I)
                if not m:
                    continue
                pid = m.group(1).replace("\\", "/")
                if pid not in plugins:
                    alt = [q for q in plugins if norm(q.split("/")[-1]) == norm(pid.split("/")[-1])
                           and q.startswith(kind)]
                    if not alt:
                        continue
                    pid = alt[0]
                if not segs:
                    km = KEY_FILE.match(fn)
                    if km and km.group(1) not in RESERVED:
                        keys[km.group(1)] = pid
                else:
                    cat = clean_segment(segs[0])
                    if cat not in cfg.get("vendor_folders", {}).values():
                        cfg["folders"][pid] = cat
                        got["folders"] += 1
        if keys:
            cfg["keys"][kind] = keys
            got["keys"] += len(keys)
    return got


def fl_running():
    if os.name != "nt":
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
    return sorted((d for d in os.listdir(root) if any(os.path.isdir(os.path.join(root, d, k))
                                                      for k in KINDS)), reverse=True)


def _backup_current(db, tag=""):
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M%S") + tag
    dest = os.path.join(backups_root(db), stamp)
    os.makedirs(dest, exist_ok=True)
    for kind in KINDS:
        src = os.path.join(db, kind)
        if os.path.isdir(src):
            shutil.move(src, os.path.join(dest, kind))
    return dest


def apply_plans(db, plans, plugins):
    """Back up Effects/Generators, then write the new menus. -> backup folder"""
    dest = _backup_current(db)
    n = 0
    for kind, plan in plans.items():
        base = os.path.join(db, kind)
        os.makedirs(base, exist_ok=True)
        old_new = os.path.join(dest, kind, "New")
        if os.path.isdir(old_new):
            shutil.copytree(old_new, os.path.join(base, "New"))
        for d in plan.dirs:
            os.makedirs(os.path.join(base, *d), exist_ok=True)
        for d, stem, pid in plan.files:
            p = plugins[pid]
            tgt = os.path.join(base, *d, stem)
            shutil.copyfile(p.fst, tgt + ".fst")
            shutil.copyfile(p.nfo, tgt + ".nfo")
            n += 1
        with open(os.path.join(base, "_made_by_flkit.txt"), "w", encoding="utf-8") as f:
            f.write(f"Made by {APP} {VERSION} on {dt.datetime.now():%Y-%m-%d %H:%M}. "
                    f"Undo: Restore in {APP}. Backup: {dest}\n")
    return dest, n


def restore_backup(db, stamp):
    src = os.path.join(backups_root(db), stamp)
    if not os.path.isdir(src):
        raise FileNotFoundError(src)
    _backup_current(db, "_before_restore")
    for kind in KINDS:
        if os.path.isdir(os.path.join(src, kind)):
            shutil.copytree(os.path.join(src, kind), os.path.join(db, kind))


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
            self.cfg = load_config()
            self.px = self.cfg.get("px") or screen_px()
            self.projects, self.stats, self.usage = [], {}, {}
            self.plugins = {}
            self.metrics = None
            self.sortvals = {}
            root.title(f"{APP} {VERSION}")
            root.geometry("1280x800")
            root.minsize(980, 620)
            st = ttk.Style()
            if "vista" in st.theme_names():
                st.theme_use("vista")
            st.configure("Treeview", rowheight=int(self.px * 1.65))
            self.nb = ttk.Notebook(root)
            self.nb.pack(fill="both", expand=True, padx=6, pady=(6, 0))
            self.status = tk.StringVar(value="")
            ttk.Label(root, textvariable=self.status, anchor="w").pack(fill="x", padx=8, pady=3)
            self.build_projects()
            self.build_plugins()
            self.build_menus()
            self.load_db(first=True)
            self.load_cached_scan()

        # ---------------- helpers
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
                tv.column(c, width=w, stretch=(w >= 200),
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
            self.ptv.bind("<Double-1>", lambda e: self.open_flp())

        def add_dir(self):
            d = filedialog.askdirectory()
            if d:
                cur = [x for x in self.dirs_var.get().split(";") if x.strip()]
                self.dirs_var.set("; ".join([x.strip() for x in cur] + [os.path.normpath(d)]))

        def load_cached_scan(self):
            cache = load_json(CACHE_PATH, {})
            if not cache:
                return
            projs = []
            for path, (sig, info) in cache.items():
                if os.path.exists(path):
                    projs.append(dict(info, path=path, saved=dt.datetime.fromtimestamp(sig[0])
                                      .isoformat(timespec="minutes")))
            self.after_scan(projs, [], cached=True)

        def scan(self):
            dirs = [d.strip() for d in self.dirs_var.get().split(";") if d.strip()]
            self.cfg["projects_dirs"], self.cfg["include_backups"] = dirs, self.bk_var.get()
            self.save()
            self.status.set("Scanning…")

            def prog(i, n):
                self.root.after(0, lambda: (self.prog.configure(maximum=n, value=i),
                                            self.status.set(f"Reading projects {i}/{n}")))

            def work():
                res = scan_projects(dirs, self.bk_var.get(), prog)
                self.root.after(0, lambda: self.after_scan(*res))
            threading.Thread(target=work, daemon=True).start()

        def after_scan(self, projects, errors, cached=False):
            self.projects = projects
            self.stats = usage_stats(projects)
            self.usage = usage_by_id(self.stats, self.plugins) if self.plugins else {}
            self.fill_projects()
            self.fill_plugins()
            self.fill_keys()
            msg = f"{len(projects)} projects" + (" (cached — Scan to refresh)" if cached else "")
            if errors:
                msg += f" · {len(errors)} unreadable: " + ", ".join(os.path.basename(p) for p, _ in errors[:3])
            self.status.set(msg)

        def fill_projects(self):
            tv, q = self.ptv, self.pfilter.get().lower()
            tv.delete(*tv.get_children())
            sv = self.sortvals[tv] = {}
            tot, n = 0.0, 0
            roots = [os.path.normpath(d) for d in self.cfg["projects_dirs"]]
            for pr in self.projects:
                name = os.path.splitext(os.path.basename(pr["path"]))[0]
                folder = os.path.dirname(pr["path"])
                for r in roots:
                    if folder.startswith(r):
                        folder = os.path.relpath(folder, r)
                        break
                if q and q not in (name + " " + folder).lower():
                    continue
                h = pr["spent_h"]
                tot += h or 0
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
                if os.name == "nt":
                    os.startfile(p)

        def reveal(self):
            for p in self.sel_paths()[:1]:
                if os.name == "nt":
                    subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])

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
                if cat:
                    self.cfg["folders"][pid] = cat
                else:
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
            self.ktv.bind("<Double-1>", lambda e: self.pick_plugin())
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
                self.status.set(f"Plugin database not found: {e}")
                return
            if first and not os.path.exists(CONFIG_PATH):
                got = import_layout(self.cfg["db"], self.cfg, self.plugins)
                self.status.set(f"Imported current FL menus: {got['keys']} hotkeys, {got['folders']} folder "
                                f"placements")
            self.save()
            self.usage = usage_by_id(self.stats, self.plugins) if self.stats else {}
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
            fnt = tkfont.Font(family=self.cfg["font"], size=-int(self.cfg["px"] or self.px))
            t = self.ptext
            t.configure(state="normal", font=fnt)
            t.tag_configure("folder", foreground="#9fc6ff")
            t.tag_configure("dim", foreground="#7a7a7a")
            t.delete("1.0", "end")
            for label, isf in rows:
                t.insert("end", label, ("folder",) if isf else ())
                t.insert("end", "   ›\n" if isf else "\n", ("dim",))
            t.configure(state="disabled")
            nf = sum(1 for _, f in rows if not f)
            self.pv_count.set(f"{nf} plugins, {len(rows) - nf} folders")

        def preview_open(self, e):
            line = self.ptext.get(f"@{e.x},{e.y} linestart", f"@{e.x},{e.y} lineend").rstrip(" ›")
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
                messagebox.showerror(APP, f"Failed: {e}\nUse Restore backup to undo.")
                return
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
                try:
                    restore_backup(self.cfg["db"], stamp)
                except OSError as e:
                    messagebox.showerror(APP, str(e))
                    return
                top.destroy()
                self.status.set(f"Restored {stamp}. Restart FL Studio.")
            ttk.Button(top, text="Restore selected", command=go).pack(pady=(0, 8))

    root = tk.Tk()
    run_gui.app = App(root)
    root.mainloop()


# ===========================================================================
# CLI
# ===========================================================================
def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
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
        tot = sum(p["spent_h"] or 0 for p in projs)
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
