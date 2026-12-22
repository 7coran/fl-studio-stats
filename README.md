<div align="center">

# FL Studio Stats

**See your FL Studio stats. Load plugins with one key.**

[![Download for Windows](https://img.shields.io/badge/Download-Windows%20.exe-f0962f?style=for-the-badge&logo=windows&logoColor=white)](https://github.com/7coran/fl-studio-stats/releases/latest/download/FL-Studio-Stats.exe)
[![Download for Linux](https://img.shields.io/badge/Download-Linux-3a3d42?style=for-the-badge&logo=linux&logoColor=white)](https://github.com/7coran/fl-studio-stats/releases/latest/download/FL-Studio-Stats-linux-x86_64)

[![Latest version](https://img.shields.io/github/v/release/7coran/fl-studio-stats?label=version&color=3a3d42)](https://github.com/7coran/fl-studio-stats/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/7coran/fl-studio-stats/total?color=3a3d42)](https://github.com/7coran/fl-studio-stats/releases)
[![Tests](https://img.shields.io/github/actions/workflow/status/7coran/fl-studio-stats/release.yml?branch=main&label=tests)](https://github.com/7coran/fl-studio-stats/actions)
[![MIT licence](https://img.shields.io/badge/licence-MIT-3a3d42)](LICENSE)

Free · offline · no account

</div>

![Stats tab: hours in FL, daily calendar, when you produce, hours per month, top plugins, tempo (sample data)](docs/stats.png)

## What it does

| | |
|---|---|
| **Stats** | Shows how long you've spent in FL, when you work most, and which plugins you use. |
| **Projects** | Lists every project with the time you've spent on it. |
| **One-key plugins** | Puts your most-used plugins on single keys in FL's plugin menu, and sorts the rest into folders. |

## One-key plugins

Open FL's add-plugin menu and press a key: **D** loads Parametric EQ 2, **W** loads Limiter. C, S, T, M and P stay free for FL. Names line up in one column.

<img src="docs/menu.png" width="560" alt="FL's add-plugin menu after Apply: hotkeyed plugins at the top, everything else in folders (sample data)">

## Get started

1. Download and run it. If Windows says it's unrecognised: **More info → Run anyway**.
2. Click **Scan projects**.
3. For one-key plugins: **Plugin menus → Fill empty by usage**, close FL, **Apply**, reopen FL.

**Restore backup** undoes the menu change at any time.

## Good to know

- Hours come from FL's own counter in each project, not an estimate.
- Nothing leaves your PC.
- Your menus are backed up first, and nothing changes if FL is holding a file open.
- 18 styles for folder entries (symbols, numbers, tree…), previewed before you apply.
- Linux: FL under Wine, Bottles or Lutris is found automatically.

<details>
<summary>Run from source / command line</summary>

Needs Python 3.8+ (Linux: `sudo apt install python3-tk`).

```
git clone https://github.com/7coran/fl-studio-stats
cd fl-studio-stats
python flkit.py            # app  (Linux: ./flkit.sh)
python flkit.py --help     # stats, scan, preview, apply, restore
```
</details>

<sub>Tested on Windows and Linux before every release · MIT licence</sub>
