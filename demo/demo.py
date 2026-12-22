import os, sys, random, datetime as dt, json, subprocess, time
HOME = r"C:\Users\Producer\Documents"; DATA = r"C:\demo"
os.makedirs(DATA, exist_ok=True); os.makedirs(HOME, exist_ok=True)
here = os.path.dirname(os.path.abspath(__file__)); root = os.path.join(here, "..")
sys.path.insert(0, root); sys.path.insert(0, os.path.join(root, "tests"))
import test_flkit as T
os.environ["FLKIT_HOME"] = DATA
import flkit as F
F.DATA_DIR, F.CONFIG_PATH, F.CACHE_PATH = DATA, DATA + r"\flkit_config.json", DATA + r"\flkit_cache.json"
random.seed(11)
IL_FX = """Fruity Parametric EQ 2:.92,Fruity Limiter:.74,Fruity Compressor:.5,Fruity Soft Clipper:.36,Fruity Reeverb 2:.34,Fruity Delay 3:.3,Fruity Chorus:.16,
Fruity Fast Dist:.17,Fruity Blood Overdrive:.12,Fruity Stereo Shaper:.2,Fruity WaveShaper:.12,Fruity Multiband Compressor:0,Fruity Love Philter:0,Fruity Convolver:0,
Fruity Flanger:0,Fruity Phaser:0,Fruity Squeeze:0,Fruity Balance:.12,Fruity Peak Controller:.14,Fruity NoteBook 2:0,Fruity Bass Boost:0,Fruity Delay Bank:0,Fruity Filter:0,
Maximus:.24,Soundgoodizer:.26,Gross Beat:.28,Edison:.14,Pitcher:0,Newtone:0,Vintage Chorus:0,Vintage Phaser:0,Luxeverb:0,Transient Processor:.1,Hardcore:0,Distructor:0,
Patcher:.1,Wave Candy:0,Frequency Shifter:0,Low Lifter:0,Hyper Chorus:0,Multiband Delay:0,Spreader:0,Vocodex:0,Tuner:0,Emphasis:0"""
V_FX = """Pro-Q 4|FabFilter:.56,Pro-C 2|FabFilter:.3,Pro-L 2|FabFilter:.32,Pro-MB|FabFilter:.13,Pro-G|FabFilter:0,Saturn 2|FabFilter:.22,Timeless 3|FabFilter:0,Pro-R 2|FabFilter:0,
Auto-Tune Pro|Antares:.4,Auto-Key 2|Antares:.18,RX 11 De-ess|iZotope:.2,RX 11 Voice De-noise|iZotope:0,RX 11 De-click|iZotope:0,Ozone Imager 2|iZotope:0,
OTT|Xfer Records:.46,ValhallaVintageVerb|Valhalla DSP, LLC:.44,ValhallaRoom|Valhalla DSP, LLC:0,ValhallaDelay|Valhalla DSP, LLC:.2,ValhallaSupermassive|Valhalla DSP, LLC:.24,
Crystalline|BABY Audio:.15,Super VHS|BABY Audio:.16,Smooth Operator Pro|BABY Audio:0,soothe2|oeksound:.26,ShaperBox 3|Cableguys:.18,Endless Smile|Dada Life:0,SausageFattener|Dada Life:0,
Decapitator|Soundtoys:.17,Melodyne|Celemony:0"""
IL_IN = "FLEX:.42,FPC:.55,Sytrus:.14,Harmor:.12,3x Osc:.2,FL Keys:.18,Kepler:.08,MIDI Out:0,Sakura:0,PoiZone:0,DirectWave:0,Fruit Kick:0,Drumaxx:0,Fruity Slicer 2:.2,Slicex:.1,Transistor Bass:0"
V_IN = "Serum 2|Xfer Records:.72,Kontakt 8|Native Instruments:.34,Addictive Drums 2|XLN Audio:.2,Pianoteq 9|Modartt:.26,Vital|Vital Audio:.24,Omnisphere|Spectrasonics:.16,Twin 3|FabFilter:0"
def parse(s):
    out = []
    for e in s.replace("\n", "").replace("DSP, LLC", "DSP LLC").split(","):
        n, w = e.rsplit(":", 1); out.append((n, float(w)))
    return out
fx, vfx, inn, vin = map(parse, (IL_FX, V_FX, IL_IN, V_IN))
T.EFFECTS = {"Fruity": [n for n, _ in fx], "VST3": [n for n, _ in vfx]}
T.GENERATORS = {"Fruity": [n for n, _ in inn], "VST3": [n for n, _ in vin]}
db = T.make_db(HOME)
import shutil
for k in F.KINDS: shutil.rmtree(os.path.join(db, k, "Misc"), ignore_errors=True)
for n in ("Sampler", "Layer", "Audio Clip", "Automation Clip"): T.write(os.path.join(db, "Generators", "Misc", n + ".fst"), n.encode())
P = os.path.join(HOME, "Image-Line", "FL Studio", "Projects")
names = "midnight drive,glass hearts,808 study,late bloom,pressure,afterglow,low tide,neon rain,orbit,static,velvet,lost signal,overcast,ember,daylight,nightshift,halo,undertow,paper planes,slow burn,satellite,drift,mirage,cold open,gravity,tunnel vision,shoreline,ghost notes,daydream,outro".split(",")
today = dt.datetime.combine(dt.date.today(), dt.time()); start = today - dt.timedelta(days=345)
def plugs(lst, vst):
    ev = []
    for n, w in lst:
        if random.random() < w:
            if vst:
                nm, v = n.split("|"); full = ("FabFilter " + nm) if v == "FabFilter" else nm
                ev += [T.text(201, "Fruity Wrapper"), T.ev(213, T.wrapper_blob(full, v))]
            else: ev.append(T.text(201, n))
    return ev
N = 64
for i in range(N):
    name = names[i % len(names)] + ("" if i < len(names) else f" v{i // len(names) + 1}")
    d = min(345 * (i / (N - 1)) ** .85 + random.uniform(-6, 6), 344)
    t = start + dt.timedelta(days=max(0, int(d)), hours=random.choice([14, 16, 18, 19, 19, 20, 20, 21, 21, 22]), minutes=random.randint(0, 59))
    if t.weekday() >= 5 and random.random() < .5: t -= dt.timedelta(hours=random.choice([3, 5, 6]))
    hours = min(max(random.lognormvariate(.75, .8), .3), 14)
    evs = plugs(inn, 0) + plugs(vin, 1) + [T.ev(236, b"\0" * 8)] + plugs(fx, 0) + plugs(vfx, 1)
    bpm = max(70, min(178, random.choice([random.gauss(142, 9), random.gauss(142, 9), random.gauss(92, 6), random.gauss(126, 4), random.gauss(160, 7)])))
    data = T.flp(evs, version="26.1.6.5639", spent_h=hours, tempo=round(bpm), created=t)
    k = max(2, int(hours * random.uniform(3, 6))); last = t
    for j in range(k):
        s = t + dt.timedelta(days=random.choice([0, 0, 0, 1, 1, 2, 3, 4, 6]), minutes=random.randint(0, 200))
        if s > today + dt.timedelta(hours=1): s = t
        last = max(last, s)
        T.write(os.path.join(P, name, "Backup", f"{name} (overwritten at {j}h).flp"), b"x", s.timestamp())
    T.write(os.path.join(P, name, name + ".flp"), data, last.timestamp())
for back in range(0, 6):                                   # a current streak
    s = today - dt.timedelta(days=back) + dt.timedelta(hours=(0.2 if back == 0 else 21 + back % 2))
    T.write(os.path.join(P, "outro v2", "Backup", f"outro v2 (overwritten at s{back}).flp"), b"x", s.timestamp())
cfg = F.load_config(); cfg.update(db=db, projects_dirs=[P], px=int(sys.argv[1]) if len(sys.argv) > 1 else 16)
plugins = F.load_installed(db, cfg); saves = []
projs, errs = F.scan_projects([P], saves=saves, cache_path=F.CACHE_PATH)
st = F.usage_stats(projs); usage = F.usage_by_id(st, plugins)
for kind in F.KINDS: cfg["keys"][kind] = dict(zip(F.KEY_ORDER, F.rank_by_usage(kind, plugins, usage)))   # = "Fill empty by usage"
F.save_json(F.CONFIG_PATH, cfg)
M = F.Metrics(cfg["font"], cfg["px"]); out = {}
for kind in F.KINDS:
    plan = F.build_plan(cfg, plugins, kind, M); print("notes", kind, plan.notes)
    F.os.makedirs(os.path.join(db, kind), exist_ok=True)
    out[kind] = [[list(d), rows] for d, rows in plan.menus.items()]
json.dump(out, open(DATA + r"\menus.json", "w", encoding="ascii"))
d = F.compute_dashboard(projs, saves, st, plugins=plugins)
open(DATA + r"\card.html", "w", encoding="utf-8").write(F.dashboard_html(d))
print(F.dashboard_summary(d), len(errs), "errors", {k: len(v) for k, v in cfg["keys"].items()})

F.dashboard_png(d, DATA + r"\card.png")
