# The Mac and Windows apps: pyinstaller packaging/helios.spec
import platform
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata
from PyInstaller.utils.hooks.gi import GiModuleInfo

MAC = sys.platform == "darwin"
ROOT = Path(SPECPATH).parent
VERSION = re.search(r'^__version__ = "(.+)"$', (ROOT / "src/helios/__init__.py").read_text(), re.M)[1]

sys.path.insert(0, str(ROOT / "src"))  # collect_* look for Helios there
binaries, datas, imports = [], collect_data_files("helios"), collect_submodules("helios")
datas += [(str(ROOT / "scripts/helios-estate-mcp"), "."), (str(ROOT / "LICENSE"), ".")]
# PyInstaller knows GTK, libadwaita and GtkSourceView, but not these.
for name, version in [("Vte", "3.91"), ("GdkMacos", "4.0")] if MAC else [("GdkWin32", "4.0"), ("win32", "1.0")]:
    for found, wanted in zip(GiModuleInfo(name, version).collect_typelib_data(), (binaries, datas, imports)):
        wanted += found

made = Path(workpath)
made.mkdir(parents=True, exist_ok=True)
art = Image.open(ROOT / "data/icons/dev.norvi.Helios.png").convert("RGBA")
icon = made / ("Helios.icns" if MAC else "Helios.ico")
if MAC:  # Apple's icons fill 824 of 1024 points
    canvas = Image.new("RGBA", (1024, 1024))
    canvas.paste(art.resize((824, 824), Image.LANCZOS), (100, 100))
    canvas.save(icon)
    subprocess.run(["cc", "-O2", "-o", made / "setsid", ROOT / "packaging/setsid.c"], check=True)
    binaries.append((str(made / "setsid"), "."))
    datas += copy_metadata("pyobjc-framework-Cocoa") + copy_metadata("pyobjc-framework-WebKit")  # their licences
else:
    art.save(icon, sizes=[(size, size) for size in (16, 20, 24, 32, 40, 48, 64, 256)])
    # The browser pane's engine, and the message bus that lets a second start find the open window.
    binaries += [(str(Path(sys.executable).with_name(name)), ".") for name in ("WebView2Loader.dll", "gdbus.exe")]

analysis = Analysis(
    [str(ROOT / "packaging/entry.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=imports,
    hooksconfig={"gi": {
        "module-versions": {"Gtk": "4.0", "Gdk": "4.0", "GtkSource": "5"},
        "icons": ["Adwaita", "hicolor"], "themes": [], "languages": [],
    }},
    # As files, like every other package of Helios: some modules start others by path.
    module_collection_mode={"helios": "py"},
)
# Both systems draw their own mouse pointers, and Windows brings its own C library.
analysis.datas = [entry for entry in analysis.datas if "/cursors/" not in entry[0].replace("\\", "/")]
analysis.binaries = [entry for entry in analysis.binaries if not re.match("api-ms-win-|ucrtbase", entry[0], re.I)]
# The licence of every library that comes along: Homebrew keeps it at the top of the
# library's folder, MSYS2 keeps all of them in one place.
sources = {Path(source).resolve() for _, source, _ in analysis.binaries}
folders = {Path(*path.parts[:6]) for path in sources if "Cellar" in path.parts} if MAC else set(
    (Path(sys.base_prefix) / "share/licenses").iterdir())
analysis.datas += [
    (f"licenses/{folder.parent.name if MAC else folder.name}/{text.name}", str(text), "DATA")
    for folder in folders for text in folder.iterdir()
    if text.is_file() and (not MAC or re.match("copying|copyright|licen[cs]e|l?gpl|notice", text.name, re.I))
]
exe = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    [("X utf8", None, "OPTION")],  # text is UTF-8, also where the system's own is not
    exclude_binaries=True,
    name="Helios",
    icon=str(icon),
    console=False,
    contents_directory="_internal" if MAC else ".",
)
if MAC:
    # PyInstaller's program says that it was built for macOS 15. For such a program macOS keeps
    # its look of that time, in the sidebar, the menus and the dialogs. The code is the same.
    subprocess.run(["vtool", "-set-build-version", "macos", "11.0", "27.0", "-replace",
                    "-output", exe.name, exe.name], check=True)
    subprocess.run(["codesign", "--force", "--sign", "-", exe.name], check=True)  # the old signature is void now
files = COLLECT(exe, analysis.binaries, analysis.datas, name="Helios")
if MAC:
    BUNDLE(
        files,
        name="Helios.app",
        icon=str(icon),
        bundle_identifier="dev.norvi.Helios",
        version=VERSION,
        info_plist={
            "CFBundleVersion": VERSION,
            # Homebrew builds its libraries for the system it runs on.
            "LSMinimumSystemVersion": platform.mac_ver()[0].split(".")[0] + ".0",
            "LSApplicationCategoryType": "public.app-category.developer-tools",
            # The browser pane opens whatever the person is working on.
            "NSAppTransportSecurity": {"NSAllowsArbitraryLoadsInWebContent": True, "NSAllowsLocalNetworking": True},
            "NSAppleEventsUsageDescription": "An agent you are running in Helios wants to control another app.",
        },
    )
