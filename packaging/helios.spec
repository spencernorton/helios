# The Mac and Windows apps: pyinstaller packaging/helios.spec
import platform
import re
import subprocess
import sys
from pathlib import Path

from PIL import Image
from PyInstaller.utils.hooks import collect_data_files, collect_submodules
from PyInstaller.utils.hooks.gi import GiModuleInfo

MAC = sys.platform == "darwin"
ROOT = Path(SPECPATH).parent
VERSION = re.search(r'^__version__ = "(.+)"$', (ROOT / "src/helios/__init__.py").read_text(), re.M)[1]

binaries, datas, imports = [], collect_data_files("helios"), collect_submodules("helios")
datas += [(str(ROOT / "scripts/helios-estate-mcp"), "."), (str(ROOT / "LICENSE"), ".")]
# PyInstaller knows GTK, libadwaita and GtkSourceView, but not these.
for name, version in [("Vte", "3.91"), ("GdkMacos", "4.0")] if MAC else [("GdkWin32", "4.0")]:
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
else:
    art.save(icon, sizes=[(size, size) for size in (16, 20, 24, 32, 40, 48, 64, 256)])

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
# Both systems draw their own mouse pointers.
analysis.datas = [entry for entry in analysis.datas if "/cursors/" not in entry[0].replace("\\", "/")]
exe = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    exclude_binaries=True,
    name="Helios",
    icon=str(icon),
    console=False,
    contents_directory="_internal" if MAC else ".",
)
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
