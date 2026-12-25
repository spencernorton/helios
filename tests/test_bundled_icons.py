"""macOS and Windows have no icon theme, so Helios brings the symbols Ubuntu shows."""

import re
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "src/helios"
ICONS = SOURCE / "resources/icons"


def test_every_symbol_in_the_code_comes_along() -> None:
    used = {
        name
        for path in [*SOURCE.rglob("*.py"), *SOURCE.rglob("*.css")]
        for name in re.findall(r"""["']([a-z0-9-]+-symbolic)["']""", path.read_text(encoding="utf-8"))
    }
    assert len(used) > 60, "the search for icon names finds nothing any more"
    assert used - {icon.stem for icon in ICONS.rglob("*.svg")} == set()


def test_windows_falls_back_to_the_same_symbols() -> None:
    assert "Inherits=HeliosYaru,Adwaita" in (ICONS / "HeliosWindows/index.theme").read_text()
    assert "Inherits=Adwaita" in (ICONS / "HeliosYaru/index.theme").read_text()
    assert "Attribution-ShareAlike 4.0" in (ICONS / "HeliosYaru/LICENSE").read_text()
