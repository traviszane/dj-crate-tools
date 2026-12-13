"""The public site (docs/) locks itself down with a Content-Security-Policy. Editing an inline
script changes its hash, so this test catches a page whose own scripts would be blocked."""

import base64
import hashlib
import re
from pathlib import Path

SITE = Path(__file__).resolve().parents[1] / "docs" / "index.html"


def test_site_csp_allows_exactly_its_own_scripts():
    html = SITE.read_text()
    csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', html).group(1)
    scripts = re.findall(r"<script>(.*?)</script>", html, re.S)
    hashes = {"'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'" for s in scripts}
    allowed = set(re.search(r"script-src ([^;]+)", csp).group(1).split())
    assert scripts and hashes == allowed, "Update the script-src hashes in docs/index.html"
    assert "default-src 'none'" in csp and "unsafe-inline" not in re.search(r"script-src [^;]+", csp).group(0)
    assert "<script src=" not in html and not re.search(r"\son[a-z]+=\"", html)


def test_site_links_that_open_new_tabs_do_not_leak():
    html = SITE.read_text()
    for tag in re.findall(r"<a [^>]*target=\"_blank\"[^>]*>", html):
        assert "noopener" in tag and "noreferrer" in tag, tag
