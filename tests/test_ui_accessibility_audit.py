from html.parser import HTMLParser
from pathlib import Path
import re

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
INDEX_HTML = DASHBOARD_DIR / "index.html"
STAGE_HTML_FILES = sorted(DASHBOARD_DIR.glob("*/code.html"))
ALL_DASHBOARD_HTML = [INDEX_HTML, *STAGE_HTML_FILES]
ACTIONS_JS = DASHBOARD_DIR / "assets" / "flightdeck-actions.js"
STAGES_JS = DASHBOARD_DIR / "assets" / "flightdeck-stages.js"
POLISH_CSS = DASHBOARD_DIR / "assets" / "flightdeck-polish.css"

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
        self.pre_tags: list[dict[str, str]] = []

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
        elif tag_l == "pre":
            self.pre_tags.append(attr_map)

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


def test_shared_a11y_helpers_and_widget_wiring() -> None:
    core_js = (DASHBOARD_DIR / "assets" / "flightdeck-core.js").read_text(encoding="utf-8")
    actions_js = ACTIONS_JS.read_text(encoding="utf-8")
    shell_js = (DASHBOARD_DIR / "assets" / "flightdeck-shell.js").read_text(encoding="utf-8")
    stage02_js = (DASHBOARD_DIR / "assets" / "flightdeck-stage02.js").read_text(encoding="utf-8")
    polish_css = (DASHBOARD_DIR / "assets" / "flightdeck-polish.css").read_text(encoding="utf-8")

    # Requirement 1: Shared dialog helper + modal wiring
    assert "function createAccessibleDialog(" in core_js
    assert "setAttribute('role', 'dialog')" in core_js
    assert "setAttribute('aria-modal', 'true')" in core_js
    assert "setAttribute('aria-labelledby'" in core_js
    assert "createAccessibleDialog(modal" in actions_js
    assert 'id="fd-new-matter-title"' in actions_js
    assert 'aria-label="Close new matter dialog"' in actions_js
    assert '<span class="material-symbols-outlined" aria-hidden="true">close</span>' in actions_js

    # Requirement 2: Shared disclosure dropdown helper + Matter Portfolio Drawer trigger ARIA
    assert "function wireDisclosureDropdown(" in core_js
    assert "setAttribute('aria-haspopup', 'true')" in core_js
    assert "setAttribute('aria-controls'" in core_js
    assert "setAttribute('aria-expanded'" in core_js
    assert "listBtn.setAttribute('aria-haspopup', 'dialog')" in actions_js
    assert "listBtn.setAttribute('aria-controls', 'fd-matter-portfolio-drawer')" in actions_js
    assert "listBtn.setAttribute('aria-expanded', 'true')" in actions_js
    assert "listBtn.setAttribute('aria-expanded', 'false')" in actions_js

    # Requirement 3: Shared tablist helper + startup + HTML aria-controls / roving tabindex
    assert "function initAccessibleTablists(" in core_js
    assert "initAccessibleTablists();" in actions_js
    for rel_html, expected_controls in (
        (
            "spatialops_flight_deck/code.html",
            ["panel-checklist", "panel-json", "panel-artifacts", "panel-logs"],
        ),
        (
            "stage_00_intake_router_canonical_json/code.html",
            ["intake-panel-canonical", "intake-panel-constants", "intake-panel-raw"],
        ),
    ):
        html = (DASHBOARD_DIR / rel_html).read_text(encoding="utf-8")
        for panel_id in expected_controls:
            assert f'aria-controls="{panel_id}"' in html, f"{rel_html} missing aria-controls={panel_id}"
        assert 'tabindex="0"' in html
        assert 'tabindex="-1"' in html

    # Requirement 4: Stage 02b sr-only file upload input + :focus-within ring
    assert 'id="fd-s02-upload-input" type="file" multiple class="sr-only"' in stage02_js
    assert 'id="fd-s02-upload-input" type="file" multiple class="hidden"' not in stage02_js
    assert ".fd-file-upload-label:focus-within" in polish_css

    # Requirement 5: Brand lockup uses semantic anchor link
    assert "document.createElement('a')" in shell_js
    assert "brandLink.href = targetHref" in shell_js
    assert "brandContainer.replaceWith(brandLink)" in shell_js


def test_scrollable_pre_regions_are_keyboard_focusable_and_named() -> None:
    scrollable_pre_count = 0
    for html_path in ALL_DASHBOARD_HTML:
        rel = html_path.relative_to(REPO_ROOT)
        parsed = _parse_html(html_path)
        seen_labels: set[str] = set()
        for attrs in parsed.pre_tags:
            classes = set(attrs.get("class", "").split())
            if "overflow-x-auto" not in classes:
                continue
            scrollable_pre_count += 1
            assert attrs.get("tabindex") == "0", (
                f"{rel}: scrollable <pre> (id={attrs.get('id', '<none>')}) must have tabindex=\"0\""
            )
            assert attrs.get("role") == "region", (
                f"{rel}: scrollable <pre> (id={attrs.get('id', '<none>')}) must have role=\"region\""
            )
            label = attrs.get("aria-label", "").strip()
            assert label, (
                f"{rel}: scrollable <pre> (id={attrs.get('id', '<none>')}) must have a non-empty aria-label"
            )
            assert label not in seen_labels, (
                f"{rel}: duplicate scrollable <pre> aria-label {label!r}"
            )
            seen_labels.add(label)

    assert scrollable_pre_count == 7, (
        f"Expected 7 horizontally scrollable <pre> blocks in HTML views, found {scrollable_pre_count}"
    )

    stages_js = STAGES_JS.read_text(encoding="utf-8")
    rsi_match = re.search(r"<pre\s+[^>]*id=\"rsi-ledger-log\"[^>]*>", stages_js)
    assert rsi_match is not None, "Could not locate #rsi-ledger-log <pre> in flightdeck-stages.js"
    rsi_tag = rsi_match.group(0)
    assert 'tabindex="0"' in rsi_tag
    assert 'role="region"' in rsi_tag
    assert 'overflow-x-auto' in rsi_tag
    label_match = re.search(r'aria-label="([^"]+)"', rsi_tag)
    assert label_match is not None and label_match.group(1).strip()


def test_polish_css_styles_focusable_pre_and_region_focus_ring() -> None:
    css = POLISH_CSS.read_text(encoding="utf-8")
    assert 'pre[tabindex="0"]:focus-visible' in css
    assert '[role="region"][tabindex="0"]:focus-visible' in css
    assert "outline: 2px solid #00F2FF !important;" in css
    assert re.search(r"pre\s*\{[^}]*overflow-x:\s*auto;", css, re.DOTALL) is not None


class _StageCardAuditParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stage_cards: list[tuple[str, dict[str, str]]] = []
        self.triggers: list[tuple[str, dict[str, str], str]] = []
        self._stack: list[tuple[str, str | None]] = []
        self._current_stage: str | None = None
        self._in_trigger = False
        self._trigger_attrs: dict[str, str] = {}
        self._trigger_buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())
        stage_marker: str | None = None

        if "stage-card" in classes:
            self.stage_cards.append((tag_l, attr_map))
            stage_marker = attr_map.get("data-stage", "")
            self._current_stage = stage_marker

        if tag_l == "button" and "stage-select-trigger" in classes:
            self._in_trigger = True
            self._trigger_attrs = dict(attr_map)
            self._trigger_buf = []

        if tag_l not in VOID_TAGS:
            self._stack.append((tag_l, stage_marker))

    def handle_data(self, data: str) -> None:
        if self._in_trigger:
            self._trigger_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "button" and self._in_trigger:
            self.triggers.append((
                self._current_stage or "",
                self._trigger_attrs,
                "".join(self._trigger_buf).strip(),
            ))
            self._in_trigger = False
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i][0] == tag_l:
                _, popped_stage = self._stack.pop(i)
                if popped_stage is not None:
                    self._current_stage = None
                break


def test_flight_deck_stage_cards_use_native_title_buttons() -> None:
    flight_deck_html = DASHBOARD_DIR / "spatialops_flight_deck" / "code.html"
    content = flight_deck_html.read_text(encoding="utf-8")
    parser = _StageCardAuditParser()
    parser.feed(content)

    assert len(parser.stage_cards) == 10, f"Expected 10 stage cards, found {len(parser.stage_cards)}"
    for tag, attrs in parser.stage_cards:
        assert tag in {"article", "div"}
        assert attrs.get("role") != "button", f"Stage card {attrs.get('data-stage')} must not carry role='button'"
        assert "tabindex" not in attrs, f"Stage card {attrs.get('data-stage')} must not carry tabindex"

    assert len(parser.triggers) == 10, f"Expected 10 .stage-select-trigger buttons, found {len(parser.triggers)}"
    card_stages = [attrs.get("data-stage") for _, attrs in parser.stage_cards]
    trigger_stages = [stage for stage, _, _ in parser.triggers]
    assert trigger_stages == card_stages

    trigger_ids: set[str] = set()
    for stage, attrs, label in parser.triggers:
        assert attrs.get("type") == "button", f"Trigger for {stage} must have type='button'"
        assert attrs.get("aria-pressed") in {"true", "false"}, f"Trigger for {stage} must declare aria-pressed"
        assert attrs.get("id", "").startswith("stage-title-"), f"Trigger for {stage} must have stage-title-* id"
        trigger_ids.add(attrs["id"])
        assert label, f"Trigger for {stage} must have non-empty accessible text"
    assert len(trigger_ids) == 10

    assert "event.stopPropagation()" not in content, "Unnecessary event.stopPropagation() should be removed from stage card controls"

    shell_js = (DASHBOARD_DIR / "assets" / "flightdeck-shell.js").read_text(encoding="utf-8")
    assert "trigger.setAttribute('aria-pressed'" in shell_js
    assert "link.setAttribute('aria-labelledby'" in shell_js
    wire_main_match = re.search(
        r"function wireMainFlightDeck\(\)\s*\{.*?(?=\nfunction |\Z)",
        shell_js,
        re.DOTALL,
    )
    assert wire_main_match is not None, "wireMainFlightDeck() not found in flightdeck-shell.js"
    assert "stopPropagation()" not in wire_main_match.group(0)

