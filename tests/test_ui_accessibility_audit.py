from html.parser import HTMLParser
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
INDEX_HTML = DASHBOARD_DIR / "index.html"
STAGE_HTML_FILES = sorted(DASHBOARD_DIR.glob("*/code.html"))
ALL_DASHBOARD_HTML = [INDEX_HTML, *STAGE_HTML_FILES]
ACTIONS_JS = DASHBOARD_DIR / "assets" / "flightdeck-actions.js"

FOCUSABLE_TAGS = {"a", "button", "input", "select", "textarea"}
VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}


class _LandmarkAuditParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.in_body = False
        self.first_focusable: tuple[str, dict[str, str]] | None = None
        self.skip_links: list[dict[str, str]] = []
        self.main_tags: list[dict[str, str]] = []
        self._aria_hidden_depth = 0
        self._tag_stack: list[tuple[str, bool]] = []
        self.h1_texts: list[str] = []
        self._in_h1 = False
        self._h1_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag_l == "body":
            self.in_body = True
            return
        if not self.in_body:
            return

        is_aria_hidden = attr_map.get("aria-hidden", "").lower() == "true"
        if tag_l not in VOID_TAGS:
            if is_aria_hidden:
                self._aria_hidden_depth += 1
            self._tag_stack.append((tag_l, is_aria_hidden))

        if self.first_focusable is None:
            is_focusable = (
                (tag_l == "a" and "href" in attr_map)
                or tag_l in (FOCUSABLE_TAGS - {"a"})
                or (attr_map.get("tabindex") not in ("", "-1"))
            )
            if is_focusable:
                self.first_focusable = (tag_l, attr_map)

        if tag_l == "a" and attr_map.get("href") == "#main-content":
            self.skip_links.append(attr_map)
        elif tag_l == "main":
            attr_map["_in_aria_hidden"] = "true" if self._aria_hidden_depth > 0 else "false"
            self.main_tags.append(attr_map)
        elif tag_l == "h1":
            self._in_h1 = True
            self._h1_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_h1:
            self._h1_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "body":
            self.in_body = False
        elif tag_l == "h1" and self._in_h1:
            self.h1_texts.append("".join(self._h1_buf).strip())
            self._in_h1 = False
        for i in range(len(self._tag_stack) - 1, -1, -1):
            if self._tag_stack[i][0] == tag_l:
                _, was_hidden = self._tag_stack.pop(i)
                if was_hidden:
                    self._aria_hidden_depth = max(0, self._aria_hidden_depth - 1)
                break


def _parse_html(path: Path) -> _LandmarkAuditParser:
    parser = _LandmarkAuditParser()
    parser.feed(path.read_text(encoding="utf-8"))
    return parser


def test_all_dashboard_views_have_skip_link_and_main_landmark() -> None:
    assert len(STAGE_HTML_FILES) == 8, f"Expected 8 stage views, found {len(STAGE_HTML_FILES)}"

    for html_path in ALL_DASHBOARD_HTML:
        rel = html_path.relative_to(REPO_ROOT)
        parsed = _parse_html(html_path)

        assert parsed.skip_links, f"{rel}: missing <a href=\"#main-content\"> skip link"
        assert parsed.first_focusable is not None, f"{rel}: no focusable element in <body>"
        first_tag, first_attrs = parsed.first_focusable
        assert first_tag == "a" and first_attrs.get("href") == "#main-content", (
            f"{rel}: skip link must be the first focusable element inside <body>"
        )

        skip_classes = set(first_attrs.get("class", "").split())
        assert "sr-only" in skip_classes, f"{rel}: skip link must include sr-only"
        assert "focus:not-sr-only" in skip_classes, f"{rel}: skip link must include focus:not-sr-only"

        assert parsed.main_tags, f"{rel}: missing <main> landmark"
        matching_mains = [
            m for m in parsed.main_tags
            if m.get("id") == "main-content" and m.get("tabindex") == "-1"
        ]
        assert len(matching_mains) == 1, (
            f"{rel}: expected exactly one <main id=\"main-content\" tabindex=\"-1\">"
        )
        main_attrs = matching_mains[0]
        assert main_attrs.get("aria-hidden", "").lower() != "true", (
            f"{rel}: <main id=\"main-content\"> must not have aria-hidden=\"true\""
        )
        assert main_attrs.get("_in_aria_hidden") != "true", (
            f"{rel}: <main id=\"main-content\"> must not be inside an aria-hidden=\"true\" element"
        )


def test_index_html_has_h1_and_safe_recent_matters_dom_rendering() -> None:
    parsed = _parse_html(INDEX_HTML)
    assert any(text for text in parsed.h1_texts), "index.html must contain a non-empty <h1> landmark"

    content = INDEX_HTML.read_text(encoding="utf-8")
    assert "row.innerHTML" not in content, "index.html must not interpolate recent matters via row.innerHTML"
    assert "document.createElement('span')" in content
    assert "labelSpan.textContent = label" in content


def test_matter_switcher_dropdown_uses_responsive_viewport_width() -> None:
    js = ACTIONS_JS.read_text(encoding="utf-8")
    match = re.search(
        r"drawer\.id\s*=\s*['\"]fd-matter-portfolio-drawer['\"].*?drawer\.className\s*=\s*['\"]([^'\"]+)['\"]",
        js,
        re.DOTALL,
    )
    assert match is not None, "Could not locate fd-matter-portfolio-drawer className assignment"
    class_list = match.group(1).split()
    assert "w-[min(760px,100vw)]" in class_list
    assert "w-80" not in class_list
