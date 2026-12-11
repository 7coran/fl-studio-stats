# FL Kit

FL Studio project time, plugin usage and hotkeyed plugin menus in one app. Windows, Python 3.8+, no installs.

![Plugin menus tab](docs/menus.png)

## Run
`FL Kit.bat` (or `python flkit.py`). Close FL before **Apply**. Restart FL to see the menus.

## Tabs
| Tab | Does |
|---|---|
| **Projects** | Reads every `.flp` (backups skipped): time spent, created, saved, FL version, plugin count. Sort, filter, CSV, double-click opens in FL. Cached, so rescans are quick. |
| **Plugins** | Every installed plugin with usage (projects / uses / last used), key and folder. Right-click to **Set key** or **Move to folder**. |
| **Plugin menus** | 31 hotkeys per menu (Mixer FX, Instruments), names style, live preview, **Apply** / **Restore backup**. |

## Hotkeys
- Open FL's add-plugin menu and press the key to load that plugin.
- Keys in hand order: `D W A E F Q R X Z 2 3 1 4 G V B 5 H Y 6 U J N 7 I K 8 O L 9 0`.
- **C S T M P are never used** (FL's own menu keys).
- **Fill empty by usage** / **Re-rank all by usage** use the Projects scan. **Import current FL menus** reads the existing layout, including the old `sort_plugins.py` one.

## Names
- **Folder entries start with**: 18 styles (mixed symbols, shapes, stars, dots, arrows, suits, fill bars, braille, tree `├ … ╰`, numbers, circled ①②, one fixed symbol, none, custom). The preview shows the result.
- **Line names up** (on by default): pads each symbol (and each hotkey letter) with Unicode spaces to the same width, measured from the real font files (Segoe UI + Windows fallback fonts) and rounded to whole pixels at the set px size. Names start in one column.
- **A–Z kept**: symbols are given out in the order Windows sorts them (`CompareStringEx`). If a style would break A–Z in a folder, that folder falls back to another style and the preview says so.
- Full names by default. Optional: remove `Fruity `; shorten names in vendor folders (`kHs`, `RX 11`, `AVOX`, `Valhalla`…).
- Folders: `› Category`, vendor subfolders (Antares, FabFilter, iZotope), `›› kHz` (Kilohearts), `›› Not Noise` (non-audio tools).

## Safety
- Only reads `.flp` files and `Plugin database\Installed`.
- **Apply** first moves the current `Effects`/`Generators` menus to `Documents\Image-Line\Plugin database backups\<date>`. **Restore backup** puts any of them back. The oldest is FL's original.

## CLI
```
python flkit.py scan [FOLDER…] [--csv out.csv]   time + plugin usage
python flkit.py import                           read current FL menus into settings
python flkit.py preview [--kind Generators] [--all]
python flkit.py apply [--yes]
python flkit.py restore [STAMP]
```
Settings: `flkit_config.json` next to the script (`FLKIT_HOME` to move it).

## Notes
- FL 25+ writes FLP event 172 with a non-standard size; the parser handles it (other FLP readers lose sync there).
- If a folder still shows out of A–Z in FL, use **Numbers**, **Tree** or a **Same:** style. Those sort correctly under any rule.
- Replaces `flp_plugin_stats.py` and `sort_plugins.py`.

MIT licence.
