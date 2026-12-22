<div align="center">

# FL Studio Stats

**See your FL Studio stats. Load plugins with one key.**

[![Download for Windows](https://img.shields.io/badge/Download-Windows%20.exe-f0962f?style=for-the-badge)](https://github.com/7coran/fl-studio-stats/releases/latest/download/FL-Studio-Stats.exe)
[![Download for Linux](https://img.shields.io/badge/Download-Linux-3a3d42?style=for-the-badge)](https://github.com/7coran/fl-studio-stats/releases/latest/download/FL-Studio-Stats-linux-x86_64)

[![Version](https://img.shields.io/github/v/release/7coran/fl-studio-stats?label=version&color=3a3d42)](https://github.com/7coran/fl-studio-stats/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/7coran/fl-studio-stats/total?color=3a3d42)](https://github.com/7coran/fl-studio-stats/releases)
[![Tests](https://img.shields.io/github/actions/workflow/status/7coran/fl-studio-stats/release.yml?branch=main&label=tests)](https://github.com/7coran/fl-studio-stats/actions)

Free · offline · no account

</div>

- **Stats:** shows how long you've spent in FL, when you work most, and which plugins you use.
- **Projects:** lists every project with the time you've spent on it.
- **One-key plugins:** puts your most-used plugins on single keys in FL's plugin menu, and sorts the rest into folders.

## Stats

![Hours, streaks, daily calendar, busiest hours, hours per month, top plugins and tempo](docs/stats-card-1.3.png)

Pick a year, or all time. Save it as a picture to share.

## One-key plugins

Open FL's add-plugin menu and press a key. Here, **D** loads Parametric EQ 2.

<img src="docs/fl-menu-1.3.png" width="754" alt="FL's add-plugin menu: 31 plugins on single keys, the rest sorted under category headings">

You pick the keys, or let the app fill them from your most-used plugins:

![Plugin menus tab: keys on the left, name styles and a preview on the right](docs/plugin-menus-1.3.png)

<sub>Pictures use a made-up producer's projects. The FL menu is drawn from the app's output in FL's own layout.</sub>

## Get started

1. Download and run it. If Windows says it's unrecognised: **More info → Run anyway**.
2. Click **Scan projects**.
3. For one-key plugins: **Plugin menus → Fill empty by usage**, close FL, **Apply to FL**, reopen FL.

**Restore backup** puts your old menus back at any time.

## Good to know

- Hours come from FL's own counter in each project, not an estimate. Copies of a song aren't counted twice.
- C, S, T, M and P are left free because FL uses them.
- Your menus are backed up before any change, and presets you saved in them are kept.
- 17 ways to mark folder entries: symbols, numbers, tree and more.
- Linux: finds FL under Wine, Bottles or Lutris.

<details>
<summary>Run from source</summary>

Needs Python 3.8+ (Linux: `sudo apt install python3-tk`). Saving the card as a picture also needs `pip install pillow`.

```
git clone https://github.com/7coran/fl-studio-stats
cd fl-studio-stats
python flkit.py            # app  (Linux: ./flkit.sh)
python flkit.py --help     # command line
```
</details>

MIT licence
