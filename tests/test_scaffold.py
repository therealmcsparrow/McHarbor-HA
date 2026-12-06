"""Scaffold checks: manifest fields and brand image sizes."""

import json
from pathlib import Path

from PIL import Image

COMPONENT = Path(__file__).parent.parent / "custom_components" / "mcharbor"
MANIFEST = COMPONENT / "manifest.json"
BRAND = COMPONENT / "brand"


def open_png(name: str) -> Image.Image:
    return Image.open(BRAND / name)


def test_every_workflow_has_read_only_token_permissions():
    import yaml

    workflows = sorted((Path(__file__).parent.parent / ".github" / "workflows").glob("*.yml"))
    assert workflows
    for path in workflows:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert doc.get("permissions") == {"contents": "read"}, path.name


def test_manifest_fields():
    m = json.loads(MANIFEST.read_text())
    assert m["domain"] == "mcharbor"
    assert m["config_flow"] is True
    assert m["iot_class"] == "local_push"
    assert m["integration_type"] == "hub"
    assert m["requirements"] == []
    for key in ("version", "issue_tracker", "documentation", "codeowners"):
        assert m[key]


def test_brand_images_sizes():
    # Shortest side 128-256 px for 1x, double for @2x.
    icon, icon2 = open_png("icon.png"), open_png("icon@2x.png")
    assert icon.size == (256, 256) and icon2.size == (512, 512)
    logo, logo2 = open_png("logo.png"), open_png("logo@2x.png")
    assert 128 <= min(logo.size) <= 256 and min(logo2.size) == 2 * min(logo.size)
    assert icon.mode == "RGBA" and logo.mode == "RGBA"
