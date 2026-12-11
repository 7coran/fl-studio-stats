# FL Kit — FL Studio stats & one-key plugin hotkeys

Your FL Studio stats + one-key plugin loading. Free, open source, offline. Windows and Linux (FL under Wine). Python 3.8+, no installs.

![Stats](docs/stats.png)

## Run
- **Windows:** `FL Kit.bat` (or `python flkit.py`)
- **Linux/macOS:** `./flkit.sh`. Needs `python3-tk`. Finds FL in `~/.wine`, `$WINEPREFIX`, Bottles, Lutris and PlayOnLinux prefixes, or in `~/Documents/Image-Line`.

Close FL before **Apply**, then restart FL to see the new menus.

## Tabs
| Tab | Does |
|---|---|
| **Stats** | Hours in FL, active days, streaks, sessions, a 12-month daily calendar, a day × hour activity heatmap, hours per month, top effects/instruments and a tempo histogram. Hover for values. **Save stats card** writes a standalone HTML page to share; **Copy summary** copies a one-line text version. |
| **Projects** | Every `.flp`: time spent, created, saved, FL version, plugins. Sort, filter, export CSV. Double-click opens the project. |
| **Plugins** | Every installed plugin with usage (projects / uses / last used), its key and its folder. Right-click to **Set key** or **Move to folder**. |
| **Plugin menus** | 31 hotkeys per menu (Mixer FX, Instruments), name styles, live preview, **Apply** / **Restore backup**. |

## How the stats work
- **Hours:** FL's own per-project time counter, read from the project file. Not an estimate.
- **Activity:** every save FL made, including the thousands of copies in the `Backup` folders, gives a real timeline for the calendar, heatmap, streaks and sessions (a new session starts after a 45-minute gap). Each project's hours are spread over the days it was saved on, so the daily totals add up exactly to the total.
- Everything is computed on your PC. No account, no upload, no tracking.

## Hotkeys
- Open FL's add-plugin menu and press a key to load that plugin.
- Keys in hand order: `D W A E F Q R X Z 2 3 1 4 G V B 5 H Y 6 U J N 7 I K 8 O L 9 0`.
- **C S T M P are never used**, so FL's own menu keys keep working.
- **Fill empty by usage** and **Re-rank all by usage** use your scan. **Import current FL menus** reads your existing layout, including one made by the old `sort_plugins.py`.

## Names
- **18 entry styles**: mixed symbols, shapes, stars, dots, arrows, suits, fill bars, braille, tree `├ … ╰`, numbers, circled ①②, one fixed symbol, none, custom.
- **Line names up** (on by default): pads symbols and hotkey letters with Unicode spaces to equal width, measured from the font files and rounded to whole pixels, so names start in one column.
- **A–Z kept**: on Windows, symbols are handed out in the order Windows sorts them (`CompareStringEx`). Any folder where a style would break A–Z falls back to another style, and the preview says so.
- Full plugin names by default. Optional: drop `Fruity `; shorten names in vendor folders (`kHs`, `RX 11`, `AVOX`, `Valhalla`…).
- Folders: `› Category`, vendor subfolders (Antares, FabFilter, iZotope), `›› kHz` (Kilohearts), `›› Not Noise` (non-audio tools).

## Safety
- Read-only for `.flp` files and `Plugin database/Installed`.
- **Apply** first moves the current menus to `Image-Line/Plugin database backups/<date>`. **Restore backup** puts any of them back; the oldest is FL's original.

## CLI
```
python flkit.py stats [FOLDER…] [--html card.html]   summary + stats card
python flkit.py scan  [FOLDER…] [--csv out.csv]      per-project time + plugin usage
python flkit.py import | preview [--kind Generators] [--all] | apply [--yes] | restore [STAMP]
```
Settings and cache are saved next to the script (set `FLKIT_HOME` to move them).

## Notes
- FL 25+ writes FLP event 172 with a non-standard size. FL Kit handles it; other FLP readers lose sync there (that's how project time was found in 240/240 test projects instead of 100).
- Under Wine, menu order follows Wine's sorting. If a folder shows out of A–Z, use **Numbers**, **Tree** or a **Same:** style; those sort correctly everywhere.
- Replaces `flp_plugin_stats.py` and `sort_plugins.py`.

![Plugin menus](docs/menus.png)

MIT licence.
