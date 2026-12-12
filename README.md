# FL Studio Stats

See your FL Studio stats and load plugins with one key. Free, offline, open source.

### [⬇ Download for Windows (.exe)](https://github.com/7coran/fl-studio-stats/releases/latest/download/FL-Studio-Stats.exe) · [⬇ Linux](https://github.com/7coran/fl-studio-stats/releases/latest/download/FL-Studio-Stats-linux-x86_64)

![Stats](docs/stats.png)

## What it does
- **Stats:** shows how long you've spent in FL, when you work most, and which plugins you use.
- **Projects:** lists every project with the time you've spent on it.
- **One-key plugins:** puts your most-used plugins on single keys in FL's plugin menu, and sorts the rest into folders.

Nothing is uploaded and there's no account.

## How to use it
1. Download and run it. If Windows says it's unrecognised, click **More info → Run anyway**.
2. Click **Scan projects**.
3. For one-key plugins: open **Plugin menus**, click **Fill empty by usage**, close FL, click **Apply**, then reopen FL.
4. In FL, open the add-plugin menu and press a key.

**Restore backup** undoes the menu change at any time.

## Linux
Download the Linux file, then run `chmod +x FL-Studio-Stats-linux-x86_64 && ./FL-Studio-Stats-linux-x86_64`. FL under Wine, Bottles or Lutris is found automatically.

From source instead: `sudo apt install python3-tk`, then `./flkit.sh`.

## Good to know
- Hours come from FL's own counter in each project, not an estimate.
- Keys C, S, T, M and P are left free because FL uses them.
- Your current menus are backed up before any change, and nothing changes if FL is holding a file open.
- You can choose how folder entries look (symbols, numbers, tree…). Names are padded so they line up.
- Tested automatically on Windows and Linux on every change.
- Runs from source on Windows too: `python flkit.py`. For the command line: `python flkit.py --help`.

![Plugin menus](docs/menus.png)

MIT licence.
