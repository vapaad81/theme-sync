#!/usr/bin/env python3
"""Match FreeCAD's chrome, text, accent, and 3D background to the Omarchy theme.

Reads the applied theme's colors.toml:

- mode dark or light selects FreeCAD Dark or FreeCAD Light
- background becomes PrimaryColor (panels, toolbars, menus)
- foreground becomes TextForegroundColor
- accent becomes ThemeAccentColor1
- darker_background becomes the solid 3D view background

Stock stylesheets stay FreeCAD.qss and Freecad Overlay.qss. A FreeCAD
startup mod watches the theme directory, so a theme change updates an
open FreeCAD without the MCP add-on. The hook still writes user.cfg
when FreeCAD is closed.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import tempfile
import time
import xmlrpc.client
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - Python 3.11+ ships tomllib
    tomllib = None  # type: ignore[assignment]

STOCK_STYLESHEET = "FreeCAD.qss"
STOCK_OVERLAY = "Freecad Overlay.qss"
THEME_BY_MODE = {
    "dark": "FreeCAD Dark",
    "light": "FreeCAD Light",
}
GUI_NAMES = {"freecad", "FreeCAD"}
RPC_URL = "http://127.0.0.1:9875"
TOKEN_NAMES = ("PrimaryColor", "TextForegroundColor", "StylesheetIconsColor")
VIEW_FLAGS = {"Gradient": "0", "RadialGradient": "0", "Simple": "1"}

# Held so Qt does not garbage-collect the watcher while FreeCAD is open.
_WATCHER = None


def default_colors_path() -> Path:
    return Path.home() / ".local/state/omarchy/current/theme/colors.toml"


def user_config_paths() -> list[Path]:
    """Every versioned FreeCAD user.cfg. 26.3 uses v26-3; 1.1 uses v1-1."""
    root = Path.home() / ".config/FreeCAD"
    found = sorted(path for path in root.glob("v*/user.cfg") if path.is_file())
    legacy = root / "user.cfg"
    if not found and legacy.is_file():
        found = [legacy]
    return found


def read_colors(colors_path: Path) -> dict:
    if tomllib is None:
        raise SystemExit("Python 3.11 or newer is required (tomllib)")
    if not colors_path.is_file():
        raise SystemExit(f"theme colors not found: {colors_path}")
    with colors_path.open("rb") as handle:
        data = tomllib.load(handle)
    mode = data.get("mode")
    if not isinstance(mode, str):
        raise SystemExit(f"{colors_path} has no mode string")
    mode = mode.strip().lower()
    if mode not in THEME_BY_MODE:
        raise SystemExit(
            f"{colors_path} mode is {mode!r}; expected 'dark' or 'light'"
        )
    for key in ("background", "foreground", "accent"):
        value = data.get(key)
        if not isinstance(value, str) or not _hex6(value):
            raise SystemExit(f"{colors_path} {key} must be a #rrggbb color")
    view = data.get("darker_background") or data.get("dark_background") or data["background"]
    if not isinstance(view, str) or not _hex6(view):
        raise SystemExit(f"{colors_path} 3D background must be a #rrggbb color")
    return {
        "mode": mode,
        "theme": THEME_BY_MODE[mode],
        "background": data["background"].lower(),
        "foreground": data["foreground"].lower(),
        "accent": data["accent"].lower(),
        "view": view.lower(),
        "icons": "white" if mode == "dark" else "black",
    }


def _hex6(value: str) -> bool:
    if len(value) != 7 or not value.startswith("#"):
        return False
    try:
        int(value[1:], 16)
    except ValueError:
        return False
    return True


def pack_color(value: str) -> int:
    """FreeCAD unsigned RGBA, red in the high byte. Alpha is opaque."""
    red = int(value[1:3], 16)
    green = int(value[3:5], 16)
    blue = int(value[5:7], 16)
    return (red << 24) | (green << 16) | (blue << 8) | 0xFF


def tokens_for(colors: dict) -> dict[str, str]:
    return {
        "PrimaryColor": colors["background"],
        "TextForegroundColor": colors["foreground"],
        "StylesheetIconsColor": colors["icons"],
    }


def gui_running() -> bool:
    proc = Path("/proc")
    if not proc.is_dir():
        return False
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if not raw:
            continue
        argv0 = raw.split(b"\0", 1)[0].decode(errors="replace")
        if Path(argv0).name in GUI_NAMES:
            return True
    return False


def _only(text: str, needle: str, label: str) -> int:
    at = text.find(needle)
    if at < 0:
        raise SystemExit(f"user.cfg has no {label}")
    if text.find(needle, at + len(needle)) >= 0:
        raise SystemExit(f"user.cfg has more than one {label}")
    return at


def set_fc_text(text: str, name: str, value: str) -> str:
    start_tag = f'<FCText Name="{name}">'
    at = _only(text, start_tag, name)
    value_at = at + len(start_tag)
    end = text.find("</FCText>", value_at)
    if end < 0:
        raise SystemExit(f"user.cfg {name} entry is not closed")
    return text[:value_at] + value + text[end:]


def set_fc_attr(text: str, kind: str, name: str, value: str) -> str:
    prefix = f'<{kind} Name="{name}" Value="'
    at = _only(text, prefix, name)
    value_at = at + len(prefix)
    end = text.find('"', value_at)
    if end < 0:
        raise SystemExit(f"user.cfg {name} value is not closed")
    return text[:value_at] + value + text[end:]


def write_user_parameters(text: str, tokens: dict[str, str]) -> str:
    """Rewrite the UserParameters group so its color lines stay evenly indented.

    Inserting before a closing tag used to swallow that tag's indent. Rebuilding
    the group keeps the file tidy on every theme change.
    """
    empty = '<FCParamGroup Name="UserParameters"/>'
    open_tag = '<FCParamGroup Name="UserParameters">'
    close_tag = "</FCParamGroup>"
    if empty in text:
        at = _only(text, empty, "UserParameters")
        end = at + len(empty)
        existing: dict[str, str] = {}
    else:
        at = _only(text, open_tag, "UserParameters")
        close = text.find(close_tag, at)
        if close < 0:
            raise SystemExit("user.cfg UserParameters group is not closed")
        end = close + len(close_tag)
        existing = {
            name: value
            for name, value in re.findall(r'<FCText Name="([^"]+)">([^<]*)</FCText>', text[at:close])
        }
    line_start = text.rfind("\n", 0, at) + 1
    indent = text[line_start:at]
    if indent.strip():
        raise SystemExit("user.cfg UserParameters group is not on its own line")
    merged = dict(existing)
    merged.update(tokens)
    names = list(tokens) + [name for name in existing if name not in tokens]
    lines = [f"{indent}{open_tag}"]
    lines.extend(
        f'{indent}  <FCText Name="{name}">{merged[name]}</FCText>' for name in names
    )
    lines.append(f"{indent}{close_tag}")
    return text[:line_start] + "\n".join(lines) + text[end:]


def apply_to_text(text: str, colors: dict) -> str:
    text = set_fc_text(text, "Theme", colors["theme"])
    text = set_fc_text(text, "StyleSheet", STOCK_STYLESHEET)
    text = set_fc_text(text, "OverlayActiveStyleSheet", STOCK_OVERLAY)
    text = write_user_parameters(text, tokens_for(colors))
    text = set_fc_attr(text, "FCUInt", "ThemeAccentColor1", str(pack_color(colors["accent"])))
    text = set_fc_attr(text, "FCUInt", "BackgroundColor", str(pack_color(colors["view"])))
    for name, value in VIEW_FLAGS.items():
        text = set_fc_attr(text, "FCBool", name, value)
    return text


def describe_changes(before: str, after: str, colors: dict) -> list[str]:
    if before == after:
        return []
    changes = [f"Theme -> {colors['theme']}"]
    for name, value in tokens_for(colors).items():
        changes.append(f"{name} -> {value}")
    changes.append(f"ThemeAccentColor1 -> {colors['accent']}")
    changes.append(f"BackgroundColor -> {colors['view']}")
    return changes


def backup_config(path: Path) -> Path:
    root = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    backup_root = root / "omarchy" / "agent-backups"
    backup_root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    directory = Path(tempfile.mkdtemp(prefix=f"{stamp}.", dir=backup_root))
    destination = directory / path.name
    shutil.copy2(path, destination)
    return destination


def write_through(path: Path, text: str) -> None:
    """Write the file itself. A symlink stays a symlink; its target is replaced."""
    destination = path.resolve() if path.is_symlink() else path
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="",
        dir=destination.parent,
        prefix=f".{destination.name}.",
        suffix=".theme-sync-tmp",
        delete=False,
    )
    tmp_name = handle.name
    try:
        handle.write(text)
        handle.close()
        os.chmod(tmp_name, destination.stat().st_mode & 0o777)
        os.replace(tmp_name, destination)
    except Exception:
        handle.close()
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def apply_to_file(path: Path, colors: dict, dry_run: bool) -> list[str]:
    original = path.read_text(encoding="utf-8")
    updated = apply_to_text(original, colors)
    changes = describe_changes(original, updated, colors)
    if not changes:
        print(f"{path}: already matches {colors['theme']} {colors['background']}")
        return []
    for line in changes:
        print(f"{path}: {line}")
    if dry_run:
        print(f"dry run: left {path} unchanged")
        return changes
    saved = backup_config(path)
    write_through(path, updated)
    print(f"updated {path}")
    print(f"backup {saved}")
    return changes


def apply_inside_freecad(colors: dict) -> None:
    """Set the running FreeCAD's parameters and repaint. Used by the startup mod."""
    import FreeCAD as App
    import FreeCADGui as Gui

    window = App.ParamGet("User parameter:BaseApp/Preferences/MainWindow")
    window.SetString("Theme", colors["theme"])
    window.SetString("StyleSheet", STOCK_STYLESHEET)
    window.SetString("OverlayActiveStyleSheet", STOCK_OVERLAY)

    parameters = App.ParamGet("User parameter:BaseApp/Preferences/Themes/UserParameters")
    for name, value in tokens_for(colors).items():
        parameters.SetString(name, value)

    themes = App.ParamGet("User parameter:BaseApp/Preferences/Themes")
    themes.SetUnsigned("ThemeAccentColor1", pack_color(colors["accent"]))

    view = App.ParamGet("User parameter:BaseApp/Preferences/View")
    view.SetUnsigned("BackgroundColor", pack_color(colors["view"]))
    view.SetBool("Gradient", False)
    view.SetBool("RadialGradient", False)
    view.SetBool("Simple", True)

    Gui.runCommand("Std_ReloadStyleSheet")
    _paint_views(colors["view"])
    App.Console.PrintMessage(
        f"theme-sync: {colors['theme']} background {colors['background']} "
        f"accent {colors['accent']} 3D {colors['view']}\n"
    )


def _paint_views(view_color: str) -> None:
    import FreeCAD as App
    import FreeCADGui as Gui

    red = int(view_color[1:3], 16) / 255
    green = int(view_color[3:5], 16) / 255
    blue = int(view_color[5:7], 16) / 255
    for doc in App.listDocuments().values():
        gui_doc = Gui.getDocument(doc.Name)
        if gui_doc is None:
            continue
        views = gui_doc.getMDIViews() if hasattr(gui_doc, "getMDIViews") else []
        for gui_view in views:
            viewer = getattr(gui_view, "getViewer", None)
            if viewer is None:
                continue
            try:
                viewer().setBackgroundColor(red, green, blue)
            except (AttributeError, RuntimeError, TypeError):
                continue


def _read_theme_signature(
    colors_path: Path, generation_path: Path
) -> tuple[str | None, int, int, int] | None:
    """Return a lightweight fingerprint for the active Omarchy theme files."""
    try:
        st = colors_path.stat()
    except OSError:
        return None
    generation: str | None = None
    try:
        generation = generation_path.read_text(encoding="utf-8").strip()
    except OSError:
        generation = None
    return (generation, st.st_ino, st.st_mtime_ns, st.st_size)


def watch() -> None:
    """Apply once, then follow every Omarchy theme change while FreeCAD is open.

    omarchy-theme-set replaces ~/.local/state/omarchy/current/theme with
    rm -rf + mv and then writes theme.generation in the parent directory.
    Watching only the theme directory loses the inotify watch on the first
    deletion, so we watch the parent directory and theme.generation as well,
    re-arm paths whenever they reappear, and keep a 1 s polling fallback.
    """
    global _WATCHER
    from PySide import QtCore

    colors_path = default_colors_path()
    theme_dir = colors_path.parent
    state_dir = theme_dir.parent
    generation_path = state_dir / "theme.generation"

    watcher = QtCore.QFileSystemWatcher()
    debounce = QtCore.QTimer()
    debounce.setSingleShot(True)
    debounce.setInterval(200)
    poll = QtCore.QTimer()
    poll.setInterval(1000)

    state: dict[str, object] = {
        "signature": None,
        "colors": None,
        "last_error": None,
    }

    def arm() -> None:
        watched_dirs = set(watcher.directories())
        for directory in (state_dir, theme_dir):
            key = str(directory)
            if directory.is_dir() and key not in watched_dirs:
                watcher.addPath(key)
        watched_files = set(watcher.files())
        for file_path in (generation_path, colors_path):
            key = str(file_path)
            if file_path.is_file() and key not in watched_files:
                watcher.addPath(key)

    def check_and_apply(force: bool = False) -> None:
        arm()
        signature = _read_theme_signature(colors_path, generation_path)
        if signature is None:
            # Theme directory is mid-swap (between rm -rf and mv); retry on next event/poll.
            return
        if not force and signature == state["signature"] and state["colors"] is not None:
            return
        try:
            colors = read_colors(colors_path)
        except (OSError, ValueError):
            # File disappeared or was half-written during theme swap; retry on next event/poll.
            return
        except SystemExit as exc:
            msg = str(exc)
            if msg != state["last_error"]:
                import FreeCAD as App

                App.Console.PrintWarning(f"theme-sync: {msg}\n")
                state["last_error"] = msg
            return

        state["signature"] = signature
        state["last_error"] = None
        if force or colors != state["colors"]:
            apply_inside_freecad(colors)
            state["colors"] = colors

    def on_fs_change(_path: str) -> None:
        arm()
        debounce.start()

    watcher.directoryChanged.connect(on_fs_change)
    watcher.fileChanged.connect(on_fs_change)
    debounce.timeout.connect(check_and_apply)
    poll.timeout.connect(check_and_apply)

    check_and_apply(force=True)
    poll.start()
    _WATCHER = (watcher, debounce, poll)


MOD_SCRIPT_NAME = "freecad_mode.py"


def mod_source() -> str:
    """InitGui.py for the ThemeSync startup mod.

    FreeCAD runs InitGui.py with exec() from inside a function and does not
    define __file__, so names assigned at the top of InitGui.py are invisible
    to functions defined there. Every name _load() uses is therefore imported
    or assigned inside _load() itself.

    The mod loads the copy of this script that sits next to InitGui.py in the
    same ThemeSync directory, found through FreeCAD's own user data path, so
    it does not depend on a user name or on where the project was checked out.
    """
    return (
        "# Installed by theme-sync. Loads the Omarchy palette into FreeCAD\n"
        "# at startup and whenever the theme files change.\n"
        "# FreeCAD runs this file with exec() and does not define __file__, and\n"
        "# names assigned at the top level are not visible inside functions, so\n"
        "# every import and variable lives inside _load().\n"
        "\n"
        "def _load():\n"
        "    import importlib.util\n"
        "    import os\n"
        "\n"
        "    import FreeCAD\n"
        "\n"
        f"    path = os.path.join(FreeCAD.getUserAppDataDir(), 'Mod', 'ThemeSync', {MOD_SCRIPT_NAME!r})\n"
        "    if not os.path.isfile(path):\n"
        "        raise RuntimeError('theme-sync script missing: ' + path)\n"
        "    spec = importlib.util.spec_from_file_location('theme_sync_freecad', path)\n"
        "    if spec is None or spec.loader is None:\n"
        "        raise RuntimeError('theme-sync script could not be loaded: ' + path)\n"
        "    module = importlib.util.module_from_spec(spec)\n"
        "    spec.loader.exec_module(module)\n"
        "    return module\n"
        "\n"
        "\n"
        "_load().watch()\n"
    )


def _write_if_changed(path: Path, data: bytes) -> bool:
    if path.is_file() and path.read_bytes() == data:
        return False
    tmp = path.with_name(f".{path.name}.theme-sync-tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True


def install_mod(data_root: Path | None = None) -> list[Path]:
    """Install the startup mod, with a copy of this script, for each FreeCAD version."""
    script = Path(__file__).resolve()
    root = data_root if data_root is not None else Path.home() / ".local/share/FreeCAD"
    versions = sorted(path for path in root.glob("v*") if path.is_dir())
    if not versions and root.is_dir():
        versions = [root]
    written = []
    source = mod_source().encode("utf-8")
    script_bytes = script.read_bytes()
    for version in versions:
        mod_dir = version / "Mod" / "ThemeSync"
        mod_dir.mkdir(parents=True, exist_ok=True)
        copy = mod_dir / MOD_SCRIPT_NAME
        if copy.resolve() != script and _write_if_changed(copy, script_bytes):
            print(f"installed {copy}")
        init_gui = mod_dir / "InitGui.py"
        if _write_if_changed(init_gui, source):
            print(f"installed {init_gui}")
        written.append(init_gui)
    if not written:
        print(f"no FreeCAD user-data directory under {root}; startup watcher not installed")
    return written


def apply_live(colors: dict, dry_run: bool) -> None:
    print("FreeCAD is open; leaving user.cfg alone")
    if dry_run:
        print(
            "dry run: would apply "
            f"{colors['theme']} background {colors['background']} "
            f"text {colors['foreground']} accent {colors['accent']} "
            f"3D {colors['view']} through {RPC_URL}"
        )
        return
    script_path = str(Path(__file__).resolve())
    code = (
        "import importlib.util\n"
        f"spec = importlib.util.spec_from_file_location('theme_sync_freecad', {script_path!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "module.apply_inside_freecad(module.read_colors(module.default_colors_path()))\n"
        "print('applied')\n"
    )
    try:
        proxy = xmlrpc.client.ServerProxy(RPC_URL, allow_none=True)
        result = proxy.execute_code(code, 30)
    except OSError:
        print(
            "FreeCAD is open without an MCP server on "
            f"{RPC_URL}; leaving user.cfg alone for the in-app ThemeSync watcher"
        )
        return
    except xmlrpc.client.Error as exc:
        raise SystemExit(f"FreeCAD refused the theme update: {exc}") from exc
    if not isinstance(result, dict) or not result.get("success", True):
        raise SystemExit(f"FreeCAD refused the theme update: {result}")
    output = str(result.get("output") or result.get("message") or "").strip()
    if output:
        print(output)
    print("reloaded the FreeCAD stylesheet")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "theme_slug",
        nargs="?",
        help="theme slug passed by the Omarchy theme-set hook (informational)",
    )
    parser.add_argument("--colors", type=Path, default=None)
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="edit this user.cfg instead of every installed FreeCAD version",
    )
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    colors_path = args.colors or default_colors_path()
    colors = read_colors(colors_path)
    if args.theme_slug:
        print(f"theme {args.theme_slug}")
    print(
        f"mode {colors['mode']} -> {colors['theme']}; "
        f"background {colors['background']}; text {colors['foreground']}; "
        f"accent {colors['accent']}; 3D {colors['view']}"
    )
    live = args.config is None
    if live and gui_running():
        if not args.dry_run:
            install_mod()
        apply_live(colors, args.dry_run)
        return 0
    paths = [args.config] if args.config is not None else user_config_paths()
    if not paths or any(path is None or not path.is_file() for path in paths):
        raise SystemExit(
            "FreeCAD user.cfg not found under ~/.config/FreeCAD/v*/user.cfg"
        )
    changed = False
    for path in paths:
        if apply_to_file(path, colors, args.dry_run):
            changed = True
    if live and not args.dry_run:
        install_mod()
        if changed:
            print("FreeCAD will use this the next time it starts")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except BrokenPipeError:
        raise SystemExit(0) from None
