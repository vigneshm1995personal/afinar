"""Afinar AI logo and favicon assets (CHOE-58 PR3)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "web" / "public"
WEB_STATIC = ROOT / "src" / "afinar" / "web_static"
PLUGIN_LOGO = ROOT / "plugin" / "assets" / "logo.svg"
ICON_SHA256 = {
    "apple-touch-icon.png": "31bb6357ba8e9fbb6b7dec6a6792e2f5810c7d460d860d39a65cea58f9be3373",
    "favicon-16.png": "54941acde1d2d1c0cd7122c1ea83e3c5592eaf4329395cbec4b93d693d1389ad",
    "favicon-32.png": "47af668f32805cf31d1f9b7b6dadc9a66a306453fbfd33ea9c105841b31c13ac",
    "favicon.ico": "738ac3e7362908aacd2f8e29c53341ae64cd0781cafb72b1ed882e8bb6e4a998",
    "favicon.svg": "de742cf94fc185a44beb96d4992ad9366bdaab17a240e3cdd99f72952be480de",
    "icon-192.png": "9f1c89c979c61de1322b94dfbbbd7550ee77271996150e5ee980367056011f33",
    "icon-512.png": "dea77636265600d9e8ca5a72d10eb93220bdb8737632bb9cb033eb68e6a9fe15",
}
_TITLE = re.compile(r"<title>([^<]*)</title>")


def test_favicon_assets_match_pinned_hashes() -> None:
    for name, expect in ICON_SHA256.items():
        digest = hashlib.sha256((PUBLIC / name).read_bytes()).hexdigest()
        assert digest == expect, name


def test_plugin_logo_is_favicon_svg() -> None:
    assert PLUGIN_LOGO.read_bytes() == (PUBLIC / "favicon.svg").read_bytes()


def test_web_static_icons_match_public() -> None:
    for name in ICON_SHA256:
        public = (PUBLIC / name).read_bytes()
        static = (WEB_STATIC / name).read_bytes()
        assert public == static, name


def test_site_webmanifest_names() -> None:
    data = json.loads((PUBLIC / "site.webmanifest").read_text(encoding="utf-8"))
    assert data["name"] == "Afinar AI"
    assert data["short_name"] == "Afinar AI"
    for entry in data["icons"]:
        src = entry["src"].lstrip("/")
        assert (PUBLIC / src).is_file(), src


def test_logo_titles_say_afinar() -> None:
    paths = [
        PUBLIC / "favicon.svg",
        PUBLIC / "sg-mark.svg",
        PUBLIC / "sg-mark-dark.svg",
        PUBLIC / "sg-mark-light.svg",
        PLUGIN_LOGO,
    ]
    for path in paths:
        text = path.read_text(encoding="utf-8")
        match = _TITLE.search(text)
        assert match, path
        assert match.group(1).startswith("Afinar AI"), path
