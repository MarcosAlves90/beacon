"""Static contracts for the dependency-free dashboard shell."""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).parents[2] / "src" / "beacon" / "web"


class _HTMLIndex(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.page_panels: set[str] = set()
        self.module_scripts: list[str] = []
        self.has_viewport = False
        self.has_color_scheme = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if values.get("id"):
            self.ids.add(values["id"] or "")
        if values.get("data-page-panel"):
            self.page_panels.add(values["data-page-panel"] or "")
        if tag == "script" and values.get("type") == "module" and values.get("src"):
            self.module_scripts.append(values["src"] or "")
        if tag == "meta" and values.get("name") == "viewport":
            self.has_viewport = True
        if tag == "meta" and values.get("name") == "color-scheme":
            self.has_color_scheme = True


def _index() -> _HTMLIndex:
    parser = _HTMLIndex()
    parser.feed((WEB / "index.html").read_text())
    return parser


def test_dashboard_shell_has_all_primary_pages_and_adaptive_metadata():
    index = _index()
    assert index.page_panels == {"overview", "traffic", "usage", "diagnostics", "data", "settings"}
    assert index.has_viewport
    assert index.has_color_scheme
    assert index.module_scripts == ["/dashboard/static/app.js"]


def test_direct_id_selectors_used_by_app_exist_in_html():
    index = _index()
    app_js = (WEB / "static" / "app.js").read_text()
    referenced = set(re.findall(r'\$\("#([A-Za-z0-9_-]+)"\)', app_js))
    dynamic_ids = set(re.findall(r'id=["\']([A-Za-z0-9_-]+)["\']', app_js))
    missing = sorted(referenced - index.ids - dynamic_ids)
    assert not missing, f"JavaScript references missing HTML ids: {missing}"


def test_upstream_url_is_environment_managed():
    html = (WEB / "index.html").read_text()
    app_js = (WEB / "static" / "app.js").read_text()

    assert re.search(r'<input id="upstream-url"[^>]*\breadonly\b', html)
    assert 'upstream_url: $("#upstream-url").value' not in app_js


def test_dashboard_controls_have_accessible_names_and_switch_state():
    html = (WEB / "index.html").read_text()
    app_js = (WEB / "static" / "app.js").read_text()

    assert '<nav class="sidebar-nav" aria-label="Primary sections">' in html
    assert '<output id="config-status" aria-live="polite"></output>' in html
    assert html.count('role="switch" aria-checked="false"') == 2
    assert "setSwitch(" in app_js
    assert 'setAttribute("aria-checked"' in app_js
    assert "Search traffic" in html
    assert "Search commands" in html


def test_styles_are_semantic_dark_mode_and_reduced_motion_aware():
    source = (WEB / "styles.css").read_text()
    built = (WEB / "static" / "styles.css").read_text()
    assert source == built
    for token in ("--background", "--surface", "--label", "--separator", "--accent"):
        assert token in source
    assert "prefers-color-scheme: dark" in source
    assert "prefers-reduced-motion: reduce" in source


def test_dashboard_assets_do_not_depend_on_remote_runtime_resources():
    html = (WEB / "index.html").read_text()
    assert "https://" not in html
    assert "http://" not in html
    assert "cdn." not in html.lower()
