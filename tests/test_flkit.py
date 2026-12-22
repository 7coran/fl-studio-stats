"""Tests for flkit.py. Standard library only:  python -m unittest discover -s tests"""
import datetime as dt
import os
import re
import shutil
import struct
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET

TMP = tempfile.mkdtemp(prefix="flkit_test_")
os.environ["FLKIT_HOME"] = TMP                      # keep config/cache out of the repo
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import flkit as F  # noqa: E402


# ---------------------------------------------------------------- synthetic FLP files
def ev(eid, payload=b""):
    if eid < 64:
        assert len(payload) == 1
    elif eid < 128:
        assert len(payload) == 2
    elif eid < 192:
        assert len(payload) == 4 or eid in F.QUIRK_SIZES
    else:
        n, size = len(payload), b""
        while True:
            b = n & 0x7F
            n >>= 7
            size += bytes([b | (0x80 if n else 0)])
            if not n:
                break
        return bytes([eid]) + size + payload
    return bytes([eid]) + payload


def text(eid, s):
    return ev(eid, s.encode("utf-16-le") + b"\x00\x00")


def wrapper_blob(name, vendor="", path=""):
    out = struct.pack("<I", 10)
    for rid, val in ((54, name), (56, vendor), (55, path)):
        b = val.encode() + b"\x00"
        out += struct.pack("<IQ", rid, len(b)) + b
    return out


def delphi_days(d):
    return (d - dt.datetime(1899, 12, 30)).total_seconds() / 86400


def flp(events, version="25.2.5.5319", quirk_flag=1, created=dt.datetime(2026, 6, 1, 12), spent_h=12.0,
        tempo=140.0):
    body = ev(199, version.encode() + b"\x00")
    body += ev(159, struct.pack("<I", 5319))
    body += bytes([172]) + (b"\x01\x01\x00" if quirk_flag else b"\x00\x01\x00\x00\x00")   # FL 25+ quirk
    body += ev(237, struct.pack("<dd", delphi_days(created), spent_h / 24))
    body += ev(156, struct.pack("<I", int(tempo * 1000)))
    body += b"".join(events)
    head = b"FLhd" + struct.pack("<I", 6) + struct.pack("<HHH", 0, 4, 96)
    return head + b"FLdt" + struct.pack("<I", len(body)) + body


def standard_project(**kw):
    return flp([
        text(201, "Fruity Wrapper"), ev(213, wrapper_blob("Serum2", "Xfer Records", r"C:\VST\Serum2.dll")),
        text(201, "FLEX"),
        ev(236, b"\x00" * 8),                         # mixer starts: what follows are effects
        text(201, "Fruity Parametric EQ 2"),
        text(201, "Fruity Wrapper"), ev(213, wrapper_blob("FabFilter Pro-Q 4", "FabFilter")),
        text(201, ""),                                # empty slot
    ], **kw)


def write(path, data, mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if mtime:
        os.utime(path, (mtime, mtime))


# ---------------------------------------------------------------- mock plugin database
EFFECTS = {"Fruity": ["Fruity Parametric EQ 2", "Fruity Limiter", "Fruity Compressor", "Fruity Soft Clipper",
                      "Fruity Reeverb 2", "Fruity Delay 3", "Fruity Chorus", "Maximus", "Gross Beat",
                      "Fruity NoteBook 2", "Edison", "Fruity Wrapper"],
           "VST3": ["Pro-Q 4|FabFilter", "Pro-C 2|FabFilter", "Timeless 3|FabFilter", "Auto-Tune Pro|Antares",
                    "Auto-Key 2|Antares", "AVOX CHOIR|Antares", "RX 11 De-ess|iZotope", "OTT|Xfer Records",
                    "ValhallaRoom|Valhalla DSP", "Crystalline|BABY Audio", "kHs Gain|Kilohearts",
                    "kHs Chorus|Kilohearts", "soothe2|oeksound", "Ozone Imager 2|iZotope"],
           "VST": ["OTT|Xfer Records", "iZOzoneImager2|"]}
GENERATORS = {"Fruity": ["FLEX", "FPC", "Sytrus", "3x Osc", "Fruity Dance"],
              "VST3": ["Serum 2|Xfer Records", "Kontakt 8|Native Instruments", "Atoms|BABY Audio"],
              "VST": ["Purity|SonicCat", "Purity_x64|SonicCat"]}


def make_db(root):
    db = os.path.join(root, "Image-Line", "FL Studio", "Presets", "Plugin database")
    for kind, groups in (("Effects", EFFECTS), ("Generators", GENERATORS)):
        for fmt, items in groups.items():
            d = os.path.join(db, "Installed", kind, fmt)
            os.makedirs(d, exist_ok=True)
            for item in items:
                name, _, vendor = item.partition("|")
                vendor = vendor if "|" in item else "Image-Line"
                with open(os.path.join(d, name + ".fst"), "wb") as f:
                    f.write(b"fst:" + name.encode())
                with open(os.path.join(d, name + ".nfo"), "w", encoding="utf-8") as f:
                    f.write(f"ps_presetfilename=%FLPluginDBPath%\\Installed\\{kind}\\{fmt}\\{name}.fst\n"
                            f"ps_file_vendorname_0={vendor}\nps_file_filename_0=C:\\x\\{name}.dll\n")
        # FL's default menus, so there is something to back up and restore
        menu = os.path.join(db, kind, "Misc")
        os.makedirs(menu, exist_ok=True)
        with open(os.path.join(menu, "Original.nfo"), "w") as f:
            f.write("ps_presetfilename=x\n")
        os.makedirs(os.path.join(db, kind, "New"), exist_ok=True)
    return db


def tree_snapshot(path):
    out = {}
    for root, _d, files in os.walk(path):
        for fn in files:
            p = os.path.join(root, fn)
            with open(p, "rb") as f:
                out[os.path.relpath(p, path)] = f.read()
    return out


def fresh_cfg(db):
    cfg = F.load_config(os.path.join(TMP, "nope.json"))
    cfg["db"] = db
    return cfg


# ================================================================== tests
class TestFLP(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=TMP)

    def test_parse_project(self):
        p = os.path.join(self.dir, "a.flp")
        write(p, standard_project())
        info = F.project_info(p)
        self.assertEqual(info["version"], "25.2.5.5319")
        self.assertAlmostEqual(info["spent_h"], 12.0, places=3)
        self.assertEqual(info["created"], "2026-06-01T12:00")
        self.assertEqual(info["bpm"], 140.0)
        self.assertEqual(info["plugins"], [("Serum2", "Xfer Records", "Instrument"),
                                           ("FLEX", "Image-Line", "Instrument"),
                                           ("Fruity Parametric EQ 2", "Image-Line", "Effect"),
                                           ("FabFilter Pro-Q 4", "FabFilter", "Effect")])

    def test_quirk_both_flag_values_stay_in_sync(self):
        for flag in (0, 1):
            p = os.path.join(self.dir, f"q{flag}.flp")
            write(p, standard_project(quirk_flag=flag, tempo=95))
            info = F.project_info(p)
            self.assertEqual(info["bpm"], 95.0)
            self.assertEqual(len(info["plugins"]), 4)

    def test_time_found_even_if_stream_desyncs(self):
        # event 237 hidden after an undecodable stretch: raw-byte fallback must still find it
        data = standard_project()
        bad = data.replace(b"\xed\x10", b"\xee\x10", 1)          # break the real event id
        bad += b"\x00\xed\x10" + struct.pack("<dd", delphi_days(dt.datetime(2026, 1, 2)), 0.25)
        p = os.path.join(self.dir, "d.flp")
        write(p, bad)
        self.assertAlmostEqual(F.project_info(p)["spent_h"], 6.0, places=3)

    def test_rejects_non_flp_keeps_truncated(self):
        p = os.path.join(self.dir, "x.flp")
        write(p, b"RIFF....")
        with self.assertRaises(F.FLPError):
            F.project_info(p)
        write(p, standard_project()[:-5])                 # cut off mid-event: keep what was read
        info = F.project_info(p)
        self.assertAlmostEqual(info["spent_h"], 12.0, places=3)
        self.assertEqual(info["plugins"][0][0], "Serum2")

    def test_scan_skips_backups_but_counts_their_saves(self):
        root = os.path.join(self.dir, "Projects")
        t0 = dt.datetime(2026, 6, 1, 20).timestamp()
        write(os.path.join(root, "song", "song.flp"), standard_project(), t0 + 7200)
        write(os.path.join(root, "song", "Backup", "song (overwritten at 20h00).flp"), standard_project(), t0)
        write(os.path.join(root, "song", "Backup", "song (overwritten on 02-06-2026 at 21h00).flp"),
              standard_project(), t0 + 86400)
        write(os.path.join(root, "Backup", "untitled (autosaved on 01-06-2026 at 20h30).flp"),
              standard_project(), t0 + 1800)
        write(os.path.join(root, "broken.flp"), b"junk", t0)
        saves = []
        projs, errs = F.scan_projects([root], saves=saves, cache_path=os.path.join(self.dir, "c.json"))
        self.assertEqual(sorted(os.path.basename(p["path"]) for p in projs), ["song.flp"])
        self.assertEqual(len(errs), 1)
        self.assertEqual(len(saves), 5)
        again, _ = F.scan_projects([root], cache_path=os.path.join(self.dir, "c.json"))   # from cache
        self.assertEqual(again[0]["spent_h"], projs[0]["spent_h"])
        d = F.compute_dashboard(projs, saves, F.usage_stats(projs), today=dt.date(2026, 6, 3))
        self.assertAlmostEqual(sum(d["daily"].values()), d["total"], places=6)
        self.assertEqual(sorted(d["daily"]), [dt.date(2026, 6, 1), dt.date(2026, 6, 2)])  # song's own saves
        self.assertEqual(d["active_days"], 2)
        self.assertEqual(d["longest_streak"], 2)
        self.assertEqual(d["current_streak"], 2)


class TestPlugins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = tempfile.mkdtemp(dir=TMP)
        cls.db = make_db(cls.root)
        cls.cfg = fresh_cfg(cls.db)
        cls.plugins = F.load_installed(cls.db, cls.cfg)

    def test_installed_dedupe(self):
        names = sorted(p.name for p in self.plugins.values())
        self.assertNotIn("Fruity Wrapper", names)
        self.assertNotIn("Purity_x64", names)          # same plugin as Purity
        self.assertNotIn("iZOzoneImager2", names)      # vendor-less alias of Ozone Imager 2
        ott = [p for p in self.plugins.values() if p.name == "OTT"]
        self.assertEqual([p.fmt for p in ott], ["VST3"])   # VST3 preferred over VST

    def test_usage_merges_spellings(self):
        projs = [{"saved": "2026-01-01T00:00", "plugins": [("Serum2", "", "Instrument")]},
                 {"saved": "2026-01-02T00:00", "plugins": [("Serum 2", "", "Instrument"),
                                                          ("Serum 2", "", "Instrument")]}]
        st = F.usage_stats(projs)
        self.assertEqual(list(st), ["Serum 2"])
        self.assertEqual((st["Serum 2"]["projects"], st["Serum 2"]["uses"]), (2, 3))

    def test_stats_use_installed_names(self):
        projs = [{"path": "/p/a.flp", "spent_h": 1.0, "saved": "2026-06-01T20:00", "bpm": None,
                  "plugins": [("Serum2", "", "Instrument"), ("FabFilter Pro-Q 4", "", "Effect")]}]
        d = F.compute_dashboard(projs, [], F.usage_stats(projs), plugins=self.plugins)
        self.assertEqual(d["inst"], [("Serum 2", 1)])
        self.assertEqual(d["fx"], [("Pro-Q 4", 1)])

    def test_matching(self):
        idx = F.PluginIndex(self.plugins)
        name = lambda n, k: self.plugins[idx.match(n, k)].name if idx.match(n, k) else None  # noqa: E731
        self.assertEqual(name("Fruity Parametric EQ 2", "Effects"), "Fruity Parametric EQ 2")
        self.assertEqual(name("FabFilter Pro-Q 4", "Effects"), "Pro-Q 4")
        self.assertEqual(name("Auto-Key", "Effects"), "Auto-Key 2")
        self.assertEqual(name("Serum2", "Generators"), "Serum 2")
        self.assertIsNone(name("Totally Unknown Thing", "Effects"))

    def plan(self, **over):
        cfg = dict(self.cfg, **over)
        return {k: F.build_plan(cfg, self.plugins, k, F.Metrics(cfg["font"], 15)) for k in F.KINDS}

    def test_plan_invariants_every_style(self):
        keys = {"Effects": {"D": "Effects/Fruity/Fruity Parametric EQ 2", "W": "Effects/Fruity/Fruity Limiter",
                            "M": "Effects/VST3/OTT", "C": "Effects/VST3/Pro-Q 4",          # reserved keys
                            "A": "Effects/Fruity/Fruity Limiter",                          # duplicate
                            "Q": "Generators/Fruity/FLEX"},                                # wrong kind
                "Generators": {"W": "Generators/VST3/Serum 2"}}
        for style in F.STYLES:
            for eq in (True, False):
                plans = self.plan(keys=keys, style=style, equalise=eq)
                for kind, plan in plans.items():
                    with self.subTest(style=style, eq=eq, kind=kind):
                        placed = [pid for _d, _s, pid in plan.files]
                        expected = [pid for pid, p in self.plugins.items() if p.kind == kind]
                        self.assertEqual(sorted(placed), sorted(expected))   # every plugin exactly once
                        top = [(s, pid) for d, s, pid in plan.files if d == ()]
                        for stem, _pid in top:
                            self.assertNotIn(stem[0], F.RESERVED)
                        if kind == "Effects":
                            self.assertEqual(len(top), 2)                    # D and W only
                        by_dir = {}
                        for d, s, _pid in plan.files:
                            by_dir.setdefault(d, []).append(s)
                            self.assertFalse(F.BAD_CHARS.search(s), s)
                            self.assertFalse(s.endswith((" ", ".")), s)
                        for d, stems in by_dir.items():
                            self.assertEqual(len({s.lower() for s in stems}), len(stems))
                        for d, rows in plan.menus.items():
                            if not d:
                                continue
                            files = [lab for lab, isf in rows if not isf]
                            self.assertEqual(files, F.fl_sorted(files))

    def test_folders(self):
        plans = self.plan(keys={"Effects": {}, "Generators": {}})
        eff = plans["Effects"].menus
        self.assertIn(("›› Kilohearts",), eff)                         # Kilohearts get their own folder
        self.assertIn(("›› Tools",), eff)
        vendor_dirs = {d[1].split()[-1] for d in eff if len(d) == 2}
        self.assertTrue({"FabFilter", "Antares", "iZotope"} <= vendor_dirs, vendor_dirs)
        names = {s for _d, s, _p in plans["Effects"].files}
        self.assertTrue(any(s.endswith("Fruity Parametric EQ 2") for s in names))   # full names by default

    def test_alignment(self):
        m = F.Metrics("DejaVu Sans", 15)
        if not m.ok:
            self.skipTest("no font files on this machine")
        plan = F.build_plan(dict(self.cfg, font="DejaVu Sans"), self.plugins, "Effects", m)
        names = {F.safe(p.name) for p in self.plugins.values()} | {"FabFilter", "Antares", "iZotope", "Kilohearts"}
        widths = []
        for d, rows in plan.menus.items():
            for lab, _isf in rows:
                if d:
                    nm = max((n for n in names if lab.endswith(n)), key=len)
                    widths.append(m.w(lab[:-len(nm)]))
        self.assertLess(max(widths) - min(widths), 0.03)

    def test_widths_match_a_real_fl_menu(self):
        """Advances (em) read off a screenshot of FL Studio's own menu on Windows."""
        m = F.Metrics("Segoe UI", 16)
        if not all(F.find_font(f) for f in ["segoeui.ttf"] + F.FL_FALLBACK_FILES):
            self.skipTest("needs Windows' fonts")
        seen = {"\u00b0": .38, "\u25a1": .60, "\u25ab": .35, "\u25ca": .58, "\u2295": .82, "\u2298": .50,
                "\u229d": .50, "\u2217": .50, "\u22c8": .50, "\u25b9": .50, "\u25c7": .62, "\u25ce": .62,
                "\u2606": .85, "\u2729": 1.0, "\u2730": 1.0, "\u273c": 1.0, "\u25b7": 1.0, "\u25c1": 1.0,
                "\u2299": 1.0, "\u2318": 1.0, "\u2058": .77, "\u2059": .77, "\u204e": .57}
        for ch, em in seen.items():
            self.assertAlmostEqual(m.w(ch), em, delta=0.05, msg=ch)
        for ch in "\u2b2b\u2b26\u232c\u2311":                    # shown as empty boxes
            self.assertFalse(m.has(ch), ch)
        for ch in F.MIXED:
            self.assertTrue(m.has(ch), ch)

    def test_sorts_like_a_real_fl_menu(self):
        if os.name != "nt":
            self.skipTest("Windows' sort order")
        seen = ["\u229d bubblegum", "\u2298 BattleFX", "\u2217 BA-1 FX Strip", "\u22c8 Cataclysm", "\u25a1 Cramit",
                "\u25b9 Endless Smile", "\u25c7 FL Studio Mobile Rack FX", "\u25ce Gross Beat", "\u00b0 ANINA",
                "\u2729 LOCD", "\u2730 Scintillate", "\u273c Serum 2 FX"]
        self.assertEqual(F.fl_sorted(sorted(seen)), seen)

    def test_apply_import_restore_roundtrip(self):
        root = tempfile.mkdtemp(dir=TMP)
        db = make_db(root)
        plugins = F.load_installed(db, self.cfg)
        before = {k: tree_snapshot(os.path.join(db, k)) for k in F.KINDS}
        cfg = dict(fresh_cfg(db), keys={"Effects": {"D": "Effects/Fruity/Fruity Parametric EQ 2"},
                                        "Generators": {"W": "Generators/VST3/Serum 2"}},
                   folders={"Effects/Fruity/Gross Beat": "Creative"})
        plans = {k: F.build_plan(cfg, plugins, k, F.Metrics(cfg["font"], 15)) for k in F.KINDS}
        b1, n = F.apply_plans(db, plans, plugins)
        b2, _ = F.apply_plans(db, plans, plugins)        # same second: must not nest backups
        self.assertNotEqual(b1, b2)
        self.assertEqual(n, len(plugins))
        self.assertFalse(os.path.exists(os.path.join(db, ".flkit_staging")))
        self.assertTrue(os.path.isdir(os.path.join(db, "Effects", "New")))      # FL's own folder kept
        back = dict(fresh_cfg(db), keys={"Effects": {}, "Generators": {}}, folders={})
        F.import_layout(db, back, plugins)
        self.assertEqual(back["keys"], cfg["keys"])
        self.assertEqual(back["folders"]["Effects/Fruity/Gross Beat"], "Creative")
        F.restore_backup(db, os.path.basename(b1))
        self.assertEqual({k: tree_snapshot(os.path.join(db, k)) for k in F.KINDS}, before)

    def test_failed_apply_leaves_menus_untouched(self):
        root = tempfile.mkdtemp(dir=TMP)
        db = make_db(root)
        plugins = F.load_installed(db, self.cfg)
        before = {k: tree_snapshot(os.path.join(db, k)) for k in F.KINDS}
        plans = {k: F.build_plan(fresh_cfg(db), plugins, k) for k in F.KINDS}
        os.remove(next(iter(plugins.values())).fst)                       # simulate a vanished file
        with self.assertRaises(OSError):
            F.apply_plans(db, plans, plugins)
        self.assertEqual({k: tree_snapshot(os.path.join(db, k)) for k in F.KINDS}, before)
        self.assertFalse(os.path.exists(os.path.join(db, ".flkit_staging")))
        self.assertEqual(F.list_backups(db), [])


    def test_swap_rolls_back_if_a_folder_is_locked(self):
        root = tempfile.mkdtemp(dir=TMP)
        db = make_db(root)
        plugins = F.load_installed(db, self.cfg)
        before = {k: tree_snapshot(os.path.join(db, k)) for k in F.KINDS}
        plans = {k: F.build_plan(fresh_cfg(db), plugins, k) for k in F.KINDS}
        real, calls = F.os.replace, []

        def flaky(a, b):                                   # second swap fails, like a file FL holds open
            calls.append(a)
            if len(calls) == 2:
                raise PermissionError("in use")
            return real(a, b)
        F.os.replace = flaky
        try:
            with self.assertRaises(PermissionError):
                F.apply_plans(db, plans, plugins)
        finally:
            F.os.replace = real
        self.assertEqual({k: tree_snapshot(os.path.join(db, k)) for k in F.KINDS}, before)
        self.assertEqual(F.list_backups(db), [])
        self.assertFalse(os.path.exists(os.path.join(db, ".flkit_staging")))


class TestKeepsWhatIsInTheMenus(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(dir=TMP)
        self.db = make_db(self.root)
        self.entry("Generators", "Sampler", "Sampler", b"smp")            # FL's own: not under Installed
        self.entry("Generators", "Misc", "Audio Clip", b"clip")
        self.entry("Effects", "Dynamics", "Fruity Limiter", b"my own limiter defaults")
        self.entry("Effects", "My chains", "Vocal chain", b"chain", png=False)

    def entry(self, kind, folder, name, data, png=True):
        d = os.path.join(self.db, kind, folder, name)
        write(d + ".fst", data)
        if png:
            write(d + ".nfo", f"Bitmap={name}.png\r\n".encode())
            write(d + ".png", b"PNG" + name.encode())

    def apply(self, **over):
        cfg = dict(fresh_cfg(self.db), folders={}, **over)
        plugins = F.load_installed(self.db, cfg)
        F.import_layout(self.db, cfg, plugins)
        F.apply_plans(self.db, {k: F.build_plan(cfg, plugins, k) for k in F.KINDS}, plugins)
        return cfg

    def find(self, kind, name):
        return [(segs, open(fst, "rb").read(), png) for k, segs, stem, fst, _n, png, _p in F.menu_entries(self.db)
                if k == kind and stem.endswith(name)]

    def test_built_ins_presets_and_thumbnails_survive_repeated_applies(self):
        for style in list(F.STYLES)[:3] + ["Numbers  01 02 03", "Circled  \u2460 \u2461 \u2462", "None (plain names)"]:
            for _ in range(2):
                self.apply(style=style, keys={"Effects": {}, "Generators": {}})
                for kind, name, data in (("Generators", "Sampler", b"smp"), ("Generators", "Audio Clip", b"clip"),
                                         ("Effects", "Fruity Limiter", b"my own limiter defaults"),
                                         ("Effects", "Vocal chain", b"chain")):
                    got = self.find(kind, name)
                    self.assertEqual([g[1] for g in got], [data], (style, name))
                    self.assertEqual(bool(got[0][2]), name != "Vocal chain", (style, name))
        self.assertIn("My chains", self.find("Effects", "Vocal chain")[0][0][0])

    def test_built_ins_come_back_from_the_oldest_backup(self):
        plugins = F.load_installed(self.db, fresh_cfg(self.db))
        F.apply_plans(self.db, {k: F.build_plan(fresh_cfg(self.db), plugins, k) for k in F.KINDS}, plugins)
        for k, _s, stem, fst, *_ in list(F.menu_entries(self.db)):
            if stem.endswith(("Sampler", "Vocal chain")):              # dropped by an older version
                os.remove(fst)
        names = {p.name for p in F.load_installed(self.db, fresh_cfg(self.db)).values()}
        self.assertIn("Sampler", names)
        self.assertNotIn("Vocal chain", names)                         # someone's own deletion is respected

    def test_open_file_never_costs_an_entry(self):
        plugins = F.load_installed(self.db, fresh_cfg(self.db))
        plans = {k: F.build_plan(fresh_cfg(self.db), plugins, k) for k in F.KINDS}
        before = {k: tree_snapshot(os.path.join(self.db, k)) for k in F.KINDS}
        real = os.rename

        def held(a, b, **kw):                                          # Windows: a file inside is open
            if a == os.path.join(self.db, "Generators"):
                raise PermissionError(13, "in use")
            return real(a, b, **kw)
        os.rename = held
        try:
            with self.assertRaises(PermissionError):
                F.apply_plans(self.db, plans, plugins)
        finally:
            os.rename = real
        self.assertEqual({k: tree_snapshot(os.path.join(self.db, k)) for k in F.KINDS}, before)


class TestCounting(unittest.TestCase):
    def pr(self, path, h, cid, plugins=()):
        return {"path": path, "spent_h": h, "cid": cid, "saved": "2026-06-01T20:00", "bpm": None,
                "plugins": list(plugins)}

    def test_versions_of_a_song_are_not_added_up(self):
        projs = [self.pr("/a.flp", 5, "1"), self.pr("/a_2.flp", 6, "1"), self.pr("/b.flp", 2, "2"), self.pr("/c.flp", 1, "")]
        d = F.compute_dashboard(projs, [], F.usage_stats(projs), today=dt.date(2026, 6, 2))
        self.assertEqual(d["total"], 9)
        self.assertAlmostEqual(sum(d["daily"].values()), 9)

    def test_plugin_used_both_ways_and_under_two_names(self):
        projs = [self.pr("/a", 1, "1", [("Patcher", "", "Effect"), ("Patcher", "", "Instrument"),
                                        ("Pro-Q 4", "", "Effect"), ("FabFilter Pro-Q 4", "", "Effect")])]
        def p(kind, name):
            x = F.Plugin()
            x.kind, x.fmt, x.name, x.id = kind, "VST3", name, kind + name
            return x
        pl = {x.id: x for x in (p("Effects", "Patcher"), p("Generators", "Patcher"), p("Effects", "Pro-Q 4"),
                                p("Effects", "Micro"))}
        u = F.usage_by_id(F.usage_stats(projs), pl)
        self.assertEqual({k: v["projects"] for k, v in u.items()},
                         {"EffectsPatcher": 1, "GeneratorsPatcher": 1, "EffectsPro-Q 4": 1})
        self.assertIsNone(F.match_installed("MicroShift", "Effects", pl))

    def test_similar_and_non_latin_names_stay_apart(self):
        names = ["Auto-Tune EFX", "Auto-Tune EFX+", "\u0414\u0438\u043b\u0435\u0439", "\u30b3\u30fc\u30e9\u30b9"]
        self.assertEqual(len({F.norm(n) for n in names}), 4)

    def test_one_year(self):
        projs = [dict(self.pr("/p/a.flp", 4, "1", [("OTT", "", "Effect")]), saved="2025-03-01T20:00"),
                 dict(self.pr("/p/b.flp", 2, "2", [("Maximus", "", "Effect")]), saved="2026-02-01T20:00")]
        ts = lambda *a: dt.datetime(*a).timestamp()  # noqa: E731
        saves = [("/p/a.flp", ts(2025, 3, 1, 20)), ("/p/Backup/a (overwritten at 1h).flp", ts(2024, 12, 31, 20)),
                 ("/p/b.flp", ts(2026, 2, 1, 20))]
        st, today = F.usage_stats(projs), dt.date(2026, 2, 2)
        whole = F.compute_dashboard(projs, saves, st, today=today)
        self.assertEqual(whole["years"], [2026, 2025, 2024])
        by = {y: F.compute_dashboard(projs, saves, st, today=today, year=y) for y in whole["years"]}
        self.assertEqual([by[y]["total"] for y in (2024, 2025, 2026)], [2, 2, 2])
        self.assertEqual([by[y]["projects"] for y in (2024, 2025, 2026)], [1, 1, 1])
        self.assertEqual(by[2026]["fx"], [("Maximus", 1)])
        self.assertEqual(sum(d["total"] for d in by.values()), whole["total"])
        for y, d in by.items():                                        # draws, inside its width, for every year
            shapes, _h = F.dashboard_shapes(d)
            self.assertLessEqual(max(s[1] + s[3] for s in shapes if s[0] == "rect"), 1180)
            ET.fromstring(re.search(r"<svg.*</svg>", F.dashboard_html(d), re.S).group())
        nye = [("/p/b.flp", ts(2025, 12, 31, 20)), ("/p/b.flp", ts(2026, 1, 1, 20))]     # a streak over New Year
        d = F.compute_dashboard(projs, nye, st, today=dt.date(2026, 1, 1), year=2026)
        self.assertEqual((d["current_streak"], d["longest_streak"]), (2, 1))
        empty = F.compute_dashboard(projs, saves, st, today=today, year=2019)
        F.dashboard_html(empty)

    def test_png_card(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("needs Pillow")
        projs = [self.pr("/a", 1, "1", [("\u30b3\u30fc\u30e9\u30b9", "", "Effect")])]
        out = os.path.join(TMP, "card.png")
        F.dashboard_png(F.compute_dashboard(projs, [], F.usage_stats(projs), today=dt.date(2026, 6, 2)), out)
        with Image.open(out) as im:
            self.assertEqual(im.size[0], 2360)
            self.assertGreater(len(im.getcolors(1 << 24)), 20)

    def test_known_plugins(self):
        want = {"Effects": {"Decapitator": "Saturation", "RC-20 Retro Color": "Saturation", "Little AlterBoy": "Vocal & Pitch",
                            "EchoBoy": "Delay", "MicroShift": "Modulation", "FabFilter Micro": "EQ & Filter", "CLA-76": "Dynamics",
                            "Portal": "Creative", "SPAN": "Stereo & Utility", "VFX Sequencer": "Stereo & Utility",
                            "Fruity Parametric EQ 2": "EQ & Filter", "Fruity Big Clock": "Tools", "Something Else": "Other FX"},
                "Generators": {"Battery 4": "Drums", "LABS": "Samplers & ROMplers", "Vital": "Synths", "Nexus": "Samplers & ROMplers"}}
        for kind, names in want.items():
            for name, cat in names.items():
                p = F.Plugin()
                p.kind, p.name, p.id = kind, name, name
                self.assertEqual(F.category_of(p, F.DEFAULTS), cat, name)

    def test_old_folder_names_are_kept(self):
        x = F.Plugin()
        x.kind, x.name, x.id = "Effects", "Razer Chroma", "r"
        self.assertEqual(F.category_of(x, dict(F.DEFAULTS, folders={"n": "Not Noise"})), "Not Noise")

    def test_moving_a_kilohearts_plugin(self):
        x = F.Plugin()
        x.kind, x.name, x.vendor, x.id = "Effects", "kHs Gain", "Kilohearts", "g"
        cfg = dict(F.DEFAULTS, folders={})
        self.assertEqual(F.folder_path(x, cfg), ("Kilohearts", "Kilohearts"))
        self.assertEqual(F.folder_path(x, dict(cfg, folders={"g": "Dynamics"})), ("Dynamics",))


class TestRobustness(unittest.TestCase):
    def test_bad_config_and_cache(self):
        d = tempfile.mkdtemp(dir=TMP)
        conf, cache = os.path.join(d, "c.json"), os.path.join(d, "cache.json")
        F.save_json(conf, {"keys": {"Effects": "oops"}, "style": 5, "equalise": "yes", "px": 14, "extra": 1})
        cfg = F.load_config(conf)
        self.assertEqual(cfg["keys"]["Effects"], {})
        self.assertEqual(cfg["style"], F.DEFAULTS["style"])
        self.assertIs(cfg["equalise"], True)
        self.assertEqual(cfg["px"], 14)
        with open(conf, "w") as f:
            f.write("{not json")
        self.assertEqual(F.load_config(conf)["sep"], F.DEFAULTS["sep"])
        proj = os.path.join(d, "p", "a.flp")
        write(proj, standard_project())
        for junk in ({proj: "x"}, {proj: [1]}, [1, 2], {proj: [[0, 0], "info"]}):
            F.save_json(cache, junk)
            projs, errs = F.scan_projects([os.path.dirname(proj)], cache_path=cache)
            self.assertEqual((len(projs), errs), (1, []))


class TestStyles(unittest.TestCase):
    def test_prefixes_keep_order(self):
        names = ["alpha", "Beta", "gamma", "Delta", "epsilon", "zeta"] * 8
        names = F.fl_sorted([f"{n}{i}" for i, n in enumerate(names)])
        for style in F.STYLES:
            pre, _fell = F.assign_prefixes([[], names], style, "◇◆○●")
            full = [f"{p} {n}" if p else n for p, n in zip(pre, names)]
            self.assertEqual(full, F.fl_sorted(full), style)

    def test_spread(self):
        self.assertEqual(F.spread(list("abc"), 0), [])
        self.assertEqual(F.spread(list("abc"), 1), ["b"])
        self.assertEqual(F.spread(list("abcde"), 3), ["a", "c", "e"])
        s = F.spread(list("ab"), 5)
        self.assertEqual(s, sorted(s))


class TestDashboardAndCLI(unittest.TestCase):
    def test_card_is_valid_svg(self):
        projs = [{"path": "/p/a.flp", "spent_h": 3.0, "saved": "2026-06-01T20:00", "bpm": 140,
                  "plugins": [("Fruity Limiter", "", "Effect"), ("Serum 2", "", "Instrument")]}]
        d = F.compute_dashboard(projs, [], F.usage_stats(projs), today=dt.date(2026, 6, 2))
        html = F.dashboard_html(d)
        svg = html[html.index("<svg"):html.index("</svg>") + 6]
        ET.fromstring(svg)                                # well-formed
        self.assertIn("3:00", html)
        self.assertIn("top FX: Limiter", F.dashboard_summary(d))

    def test_cli(self):
        root = tempfile.mkdtemp(dir=TMP)
        db = make_db(root)
        projects = os.path.join(root, "Projects")
        write(os.path.join(projects, "a", "a.flp"), standard_project())
        conf = os.path.join(root, "cfg.json")
        html = os.path.join(root, "card.html")
        for argv in (["stats", projects, "--html", html], ["scan", projects], ["import"], ["preview", "--all"]):
            with self.subTest(argv=argv):
                self.assertEqual(F.main(["--db", db, "--config", conf] + argv), 0)
        self.assertTrue(os.path.getsize(html) > 1000)
        self.assertEqual(F.main(["--db", db, "--config", conf, "apply", "--yes"]), 0)
        self.assertEqual(F.main(["--db", db, "--config", conf, "restore"]), 0)


@unittest.skipUnless(os.environ.get("DISPLAY") or os.name == "nt", "needs a display")
class TestGUI(unittest.TestCase):
    def test_window_builds_and_previews(self):
        import tkinter
        root = tempfile.mkdtemp(dir=TMP)
        db = make_db(root)
        F.save_json(F.CONFIG_PATH, dict(fresh_cfg(db), projects_dirs=[root]))
        orig = tkinter.Tk.mainloop
        seen = {}

        def loop(self_):
            app = F.run_gui.app
            self_.update()
            seen["tabs"] = len(app.nb.tabs())
            app.v["style"].set("Tree  ├ … ╰")
            app.refresh_preview()
            seen["menus"] = len(app.cur_plans["Effects"].menus)
            top = app.cur_plans["Effects"].menus[()]
            row = next(i for i, (_lab, isf) in enumerate(top) if isf)     # double-click opens a folder
            app.nb.select(3)
            self_.update()
            box = app.ptext.bbox(f"{row + 1}.0")
            app.preview_open(type("E", (), {"x": box[0] + 1, "y": box[1] + 1})())
            seen["opened"], seen["wanted"] = app.pv_folder.get(), top[row][0]
            self_.destroy()
        tkinter.Tk.mainloop = loop
        try:
            F.run_gui()
        finally:
            tkinter.Tk.mainloop = orig
        self.assertEqual(seen["tabs"], 4)
        self.assertGreater(seen["menus"], 3)
        self.assertEqual(seen["opened"], seen["wanted"])


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
