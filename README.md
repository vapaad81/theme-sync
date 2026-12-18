<img src="assets/icon.svg" width="64" height="64" alt="">

# Theme Sync

Keeps FreeCAD in step with the current [Omarchy](https://omarchy.org/) theme, using that theme's actual colors, not just light or dark mode.

## What it does

`freecad_mode.py` reads the applied theme's `~/.local/state/omarchy/current/theme/colors.toml`:

| Omarchy color | FreeCAD setting |
| --- | --- |
| `mode` (`dark` or `light`) | Theme `FreeCAD Dark` or `FreeCAD Light` |
| `background` | Window chrome (`PrimaryColor`) |
| `foreground` | Text (`TextForegroundColor`) |
| `accent` | Accent (`ThemeAccentColor1`) |
| `darker_background` | Solid 3D view background (`BackgroundColor`) |

If `darker_background` is missing, it falls back to `dark_background`, then `background`. The stock stylesheets stay `FreeCAD.qss` and `Freecad Overlay.qss`.

An Omarchy `theme-set` hook runs the script after every theme change. A small FreeCAD startup add-on, the `ThemeSync` mod, applies the palette when FreeCAD starts and watches the theme directory, so a FreeCAD that is already open follows the next theme change too.

## Requirements

- Omarchy (for the theme files and `omarchy hook install`)
- FreeCAD 1.1 or newer, with its per-version settings folders (`~/.config/FreeCAD/v*/`)
- Python 3.11 or newer (uses `tomllib`)

## Install

```bash
git clone https://github.com/vapaad81/theme-sync.git
cd theme-sync
./install.sh
```

`install.sh`:

1. copies `freecad_mode.py` to `~/.local/share/theme-sync/` (or `$XDG_DATA_HOME/theme-sync/`)
2. installs `hooks/theme-set.d/20-freecad-mode` with `omarchy hook install theme-set`
3. applies the current theme and installs the `ThemeSync` startup mod into each `~/.local/share/FreeCAD/v*/Mod/ThemeSync/`

Run `./install.sh` again after updating the checkout. Restart FreeCAD to load a new version of the startup mod.

## Uninstall

```bash
./uninstall.sh
```

This removes the hook, `~/.local/share/theme-sync/`, and the `ThemeSync` mod folders. FreeCAD keeps the colors of the last theme that was applied.

## Usage

It runs by itself whenever the Omarchy theme changes. To apply the current theme by hand:

```bash
python3 ~/.local/share/theme-sync/freecad_mode.py
python3 ~/.local/share/theme-sync/freecad_mode.py --dry-run   # show changes without writing
```

`--colors PATH` reads a different `colors.toml`, and `--config PATH` edits one `user.cfg` instead of every installed FreeCAD version.

## How it works

- **FreeCAD closed:** the hook edits each `~/.config/FreeCAD/v*/user.cfg`. Before changing a file it saves a copy under `~/.local/state/omarchy/agent-backups/`.
- **FreeCAD open:** `user.cfg` is left alone, because FreeCAD rewrites it when it closes. If the FreeCAD MCP add-on's server is listening on `127.0.0.1:9875`, the script applies the palette through it. Otherwise the startup mod's watcher notices the changed theme files and applies the palette inside FreeCAD.
- **Startup mod:** `install` writes `InitGui.py` and a copy of `freecad_mode.py` into each version's `Mod/ThemeSync/` folder. `InitGui.py` loads that copy through `FreeCAD.getUserAppDataDir()`, so it does not depend on your user name or on where this repository lives. FreeCAD runs `InitGui.py` with `exec()` from inside a function and does not define `__file__`, and names assigned at the top of the file are not visible inside functions defined there. All imports and variables in the generated `InitGui.py` therefore live inside its `_load()` function.

## Limitations

- Dialogs, buttons, and other widgets use FreeCAD's own lighter or darker shades derived from the background color, so they will not be exactly the theme's background color.
- Only the colors listed above are mapped. Other theme colors, such as red or green, are not used.
- The startup mod is loaded when FreeCAD starts, so a newly installed or updated mod takes effect the next time FreeCAD starts.
- Tested with FreeCAD 1.1 on Omarchy.

## License

[MIT](LICENSE) (c) 2026 Garrett Peebles
