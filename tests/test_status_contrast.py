"""Status colours stay readable as small text on every ground they sit on, the selected tint included (#413)."""
import re
from pathlib import Path

import pytest

CSS = (Path(__file__).resolve().parents[1] / "src/astracore/static/css/astracore.css").read_text(encoding="utf-8")


def theme(selector):
    block = CSS[CSS.index(selector + " {"):]
    block = block[:block.index("}")]
    return dict(re.findall(r"--([a-z-]+):\s*(#[0-9a-f]{6})", block))


def luminance(colour):
    channels = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


@pytest.mark.parametrize("selector", [':root[data-theme="dark"]', ':root[data-theme="light"]'])
@pytest.mark.parametrize("ink", ["status-ok", "status-warn", "status-danger", "signal"])
@pytest.mark.parametrize("ground", ["void", "hull", "hull-raised", "signal-tint"])
def test_status_text_meets_aa_on_every_ground(selector, ink, ground):
    tokens = theme(selector)
    assert contrast(tokens[ink], tokens[ground]) >= 4.5, (selector, ink, ground)
