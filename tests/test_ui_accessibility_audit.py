import functools
from html.parser import HTMLParser
import http.server
import json
from pathlib import Path
import re
import socketserver
import threading

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = REPO_ROOT / "stitch_spatialops_flightdeck_dashboard"
INDEX_HTML = DASHBOARD_DIR / "index.html"
PIPELINE_HTML = DASHBOARD_DIR / "pipeline.html"
STAGE_HTML_FILES = sorted(DASHBOARD_DIR.glob("*/code.html"))
ALL_DASHBOARD_HTML = [INDEX_HTML, PIPELINE_HTML, *STAGE_HTML_FILES]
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
                or (attr_map.get("tabindex", "") not in ("", "-1"))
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
    assert len(STAGE_HTML_FILES) == 7, f"Expected 7 stage views, found {len(STAGE_HTML_FILES)}"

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
            "pipeline.html",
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
    pre_region_count = 0
    for html_path in ALL_DASHBOARD_HTML:
        rel = html_path.relative_to(REPO_ROOT)
        parsed = _parse_html(html_path)
        seen_labels: set[str] = set()
        for attrs in parsed.pre_tags:
            classes = set(attrs.get("class", "").split())
            assert "overflow-x-auto" not in classes, (
                f"{rel}: <pre> (id={attrs.get('id', '<none>')}) must soft-wrap instead of using overflow-x-auto"
            )
            pre_region_count += 1
            assert attrs.get("tabindex") == "0", (
                f"{rel}: <pre> (id={attrs.get('id', '<none>')}) must have tabindex=\"0\""
            )
            assert attrs.get("role") == "region", (
                f"{rel}: <pre> (id={attrs.get('id', '<none>')}) must have role=\"region\""
            )
            label = attrs.get("aria-label", "").strip()
            assert label, (
                f"{rel}: <pre> (id={attrs.get('id', '<none>')}) must have a non-empty aria-label"
            )
            assert label not in seen_labels, (
                f"{rel}: duplicate <pre> aria-label {label!r}"
            )
            seen_labels.add(label)

    assert pre_region_count == 7, (
        f"Expected 7 <pre> blocks in HTML views, found {pre_region_count}"
    )

    stages_js = STAGES_JS.read_text(encoding="utf-8")
    rsi_match = re.search(r"<pre\s+[^>]*id=\"rsi-ledger-log\"[^>]*>", stages_js)
    assert rsi_match is not None, "Could not locate #rsi-ledger-log <pre> in flightdeck-stages.js"
    rsi_tag = rsi_match.group(0)
    assert 'tabindex="0"' in rsi_tag
    assert 'role="region"' in rsi_tag
    assert "overflow-x-auto" not in rsi_tag
    assert "whitespace-pre-wrap" in rsi_tag
    assert "break-words" in rsi_tag
    label_match = re.search(r'aria-label="([^"]+)"', rsi_tag)
    assert label_match is not None and label_match.group(1).strip()


def test_polish_css_styles_focusable_pre_and_region_focus_ring() -> None:
    css = POLISH_CSS.read_text(encoding="utf-8")
    assert 'pre[tabindex="0"]:focus-visible' in css
    assert '[role="region"][tabindex="0"]:focus-visible' in css
    assert "outline: 2px solid #00F2FF !important;" in css
    assert re.search(r"pre\s*\{[^}]*white-space:\s*pre-wrap;", css, re.DOTALL) is not None
    assert re.search(r"pre\s*\{[^}]*overflow-wrap:\s*anywhere;", css, re.DOTALL) is not None
    assert re.search(r"pre\s*\{[^}]*overflow-x:\s*auto;", css, re.DOTALL) is None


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
    flight_deck_html = PIPELINE_HTML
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


def test_pre_viewers_soft_wrap_without_horizontal_scroll() -> None:
    polish_css = (DASHBOARD_DIR / "assets" / "flightdeck-polish.css").read_text(encoding="utf-8")

    focus_rule = re.search(r"a:focus-visible[^{]*\{[^}]*\}", polish_css, re.DOTALL)
    assert focus_rule is not None, "Global :focus-visible rule not found in flightdeck-polish.css"
    assert '[role="region"][tabindex="0"]:focus-visible' in focus_rule.group(0)
    assert "outline: 2px solid #00F2FF" in focus_rule.group(0)

    pre_rule = re.search(r"(?:^|\n)pre\s*\{[^}]*\}", polish_css, re.DOTALL)
    assert pre_rule is not None, "Global pre rule not found in flightdeck-polish.css"
    assert "white-space: pre-wrap;" in pre_rule.group(0)
    assert "overflow-wrap: anywhere;" in pre_rule.group(0)
    assert "overflow-x: auto" not in pre_rule.group(0)

    pre_tag_re = re.compile(r"<pre\b[^>]*>", re.IGNORECASE)
    class_attr_re = re.compile(r'class="([^"]*)"')
    id_attr_re = re.compile(r'id="([^"]*)"')

    expected_wrapped_ids = {
        "qa-stdout-log",
        "gmail-draft-preview",
        "rsi-ledger-log",
        "intake-canonical-json",
        "intake-raw-json",
        "json-preview-00",
        "drawer-json-content",
    }
    found_ids: set[str] = set()

    sources = [
        *ALL_DASHBOARD_HTML,
        DASHBOARD_DIR / "assets" / "flightdeck-stages.js",
    ]
    for src_path in sources:
        rel = src_path.relative_to(REPO_ROOT)
        text = src_path.read_text(encoding="utf-8")
        for match in pre_tag_re.finditer(text):
            tag = match.group(0)
            class_m = class_attr_re.search(tag)
            classes = set(class_m.group(1).split()) if class_m else set()
            assert "overflow-x-auto" not in classes, f"{rel}: <pre> must not use overflow-x-auto ({tag})"
            assert "whitespace-pre-wrap" in classes, f"{rel}: <pre> must include whitespace-pre-wrap ({tag})"

            id_m = id_attr_re.search(tag)
            if id_m and id_m.group(1) in expected_wrapped_ids:
                found_ids.add(id_m.group(1))
                assert "break-words" in classes, f"{rel}: #{id_m.group(1)} must include break-words"

    assert found_ids == expected_wrapped_ids, f"Missing expected <pre> viewers: {expected_wrapped_ids - found_ids}"

    stage05_html = (DASHBOARD_DIR / "stage_05_self_improvement_architect" / "code.html").read_text(encoding="utf-8")
    stage05_pres = pre_tag_re.findall(stage05_html)
    assert stage05_pres, "Expected Release Manifest <pre> in Stage 05"
    for tag in stage05_pres:
        class_m = class_attr_re.search(tag)
        classes = set(class_m.group(1).split()) if class_m else set()
        assert "whitespace-pre-wrap" in classes and "break-words" in classes


class _LaunchpadToggleAuditParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._stack: list[str] = []
        self.iso_btn_attrs: dict[str, str] | None = None
        self.iso_btn_ancestors: list[str] = []
        self.iso_btn_icon_attrs: list[dict[str, str]] = []
        self._inside_iso_btn = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag_l == "button" and attr_map.get("id") == "new-matter-iso-btn":
            self.iso_btn_attrs = attr_map
            self.iso_btn_ancestors = list(self._stack)
            self._inside_iso_btn = True
        elif self._inside_iso_btn and "material-symbols-outlined" in attr_map.get("class", "").split():
            self.iso_btn_icon_attrs.append(attr_map)
        if tag_l not in VOID_TAGS:
            self._stack.append(tag_l)

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "button" and self._inside_iso_btn:
            self._inside_iso_btn = False
        for i in range(len(self._stack) - 1, -1, -1):
            if self._stack[i] == tag_l:
                self._stack.pop(i)
                break


def test_launchpad_contrast_shortcut_modifier_and_toggle_semantics() -> None:
    content = INDEX_HTML.read_text(encoding="utf-8")

    # SC 1.4.3: muted text and placeholders upgraded from #64748B to #94A3B8
    assert "#64748B" not in content, "index.html must not use low-contrast #64748B tokens"
    assert "#64748b" not in content, "index.html must not use low-contrast #64748b tokens"
    assert "placeholder-[#94A3B8]" in content
    assert "text-[#94A3B8]" in content

    # SC 2.1.4: brief shortcut requires Alt modifier (without Ctrl/Meta), guards contentEditable, and updates footer hint
    assert "[ALT+N]" in content
    assert "[N] Focus New Brief" not in content
    assert "e.target.isContentEditable" in content
    assert "e.altKey && !e.ctrlKey && !e.metaKey && (e.key === 'n' || e.key === 'N')" in content

    # SC 4.1.2: #new-matter-iso-btn is not nested inside <label>, exposes aria-pressed and aria-labelledby,
    # hides its decorative icon, and syncs aria-pressed on click
    parser = _LaunchpadToggleAuditParser()
    parser.feed(content)
    assert parser.iso_btn_attrs is not None, "#new-matter-iso-btn not found in index.html"
    assert "label" not in parser.iso_btn_ancestors, "#new-matter-iso-btn must not be wrapped in a <label>"
    assert parser.iso_btn_attrs.get("aria-pressed") == "true"
    labelledby = parser.iso_btn_attrs.get("aria-labelledby", "").split()
    assert "new-matter-iso-heading" in labelledby
    assert 'id="new-matter-iso-heading"' in content
    assert parser.iso_btn_icon_attrs, "Expected decorative icon inside #new-matter-iso-btn"
    assert all(icon.get("aria-hidden") == "true" for icon in parser.iso_btn_icon_attrs)
    assert "isoBtn.setAttribute('aria-pressed', String(next));" in content


def test_injected_stage_form_controls_have_explicit_persistent_labels() -> None:
    expected_controls = [
        ("flightdeck-shell.js", "fd-stage00-scope", "textarea"),
        ("flightdeck-stages.js", "fd-voice-prompt-box", "textarea"),
        ("flightdeck-actions.js", "fd-voice-textarea", "textarea"),
        ("flightdeck-stage02.js", "fd-s02-revise-input", "textarea"),
        ("flightdeck-stage02.js", "fd-stage02-editor", "textarea"),
    ]
    tailwind_css = (DASHBOARD_DIR / "assets" / "vendor" / "tailwind.min.css").read_text(encoding="utf-8")

    for filename, control_id, tag in expected_controls:
        js = (DASHBOARD_DIR / "assets" / filename).read_text(encoding="utf-8")
        control_matches = re.findall(rf"<{tag}\b[^>]*\bid=\"{re.escape(control_id)}\"", js)
        assert len(control_matches) == 1, f"{filename}: expected exactly one <{tag} id=\"{control_id}\">"

        label_match = re.search(
            rf"<label\b([^>]*\bfor=\"{re.escape(control_id)}\"[^>]*)>([^<]+)</label>",
            js,
        )
        assert label_match is not None, f"{filename}: missing explicit <label for=\"{control_id}\">"

        label_attrs, label_text = label_match.group(1), label_match.group(2).strip()
        assert label_text, f"{filename}: <label for=\"{control_id}\"> must have visible descriptive text"

        class_match = re.search(r'class="([^"]+)"', label_attrs)
        assert class_match is not None, f"{filename}: <label for=\"{control_id}\"> must declare Tailwind classes"
        classes = class_match.group(1).split()
        assert "sr-only" not in classes, f"{filename}: <label for=\"{control_id}\"> must remain visually persistent"
        assert (
            ("font-label" in classes and "text-label-sm" in classes)
            or ("font-mono" in classes and "text-mono-sm" in classes)
        ), f"{filename}: <label for=\"{control_id}\"> must use FlightDeck label typography tokens"
        for cls in classes:
            assert cls in tailwind_css, f"{filename}: class '{cls}' on <label for=\"{control_id}\"> missing from tailwind.min.css"


def test_diagnostics_drawer_focus_trap_contrast_and_stage_live_regions() -> None:
    shell_js = (DASHBOARD_DIR / "assets" / "flightdeck-shell.js").read_text(encoding="utf-8")
    assert "function ensureShellLiveRegion()" in shell_js
    assert "function announceStatus(" in shell_js
    assert "function createShellAccessibleDialog(" in shell_js
    assert "createShellAccessibleDialog(drawer," in shell_js
    assert "text-slate-500" not in shell_js, "flightdeck-shell.js must not use low-contrast text-slate-500"

    assert len(STAGE_HTML_FILES) == 7
    for html_path in STAGE_HTML_FILES:
        rel = html_path.relative_to(REPO_ROOT)
        content = html_path.read_text(encoding="utf-8")
        assert 'id="fd-shell-live-region"' in content, f"{rel}: missing static #fd-shell-live-region"
        assert 'aria-live="polite"' in content, f"{rel}: missing static aria-live=\"polite\" region"
        assert "w-10 h-5" not in content, f"{rel}: switch control must meet >=24px desktop height (h-6)"


def test_branding_html_uses_fieldsets_and_one_to_one_color_labels() -> None:
    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")
    for pair in (
        ("color-primary", "hex-primary"),
        ("color-secondary", "hex-secondary"),
        ("color-canvas", "hex-canvas"),
        ("color-surface", "hex-surface"),
    ):
        for input_id in pair:
            assert f'for="{input_id}"' in branding_html, f"branding.html missing explicit <label for=\"{input_id}\">"
            assert f'id="{input_id}"' in branding_html

    # Verify zero <label> elements wrap more than one labelable control
    class _LabelControlCountParser(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self._in_label = False
            self._count = 0
            self.violations: list[int] = []

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            tag_l = tag.lower()
            if tag_l == "label":
                self._in_label = True
                self._count = 0
            elif self._in_label and tag_l in {"input", "select", "textarea", "button"}:
                self._count += 1

        def handle_endtag(self, tag: str) -> None:
            if tag.lower() == "label" and self._in_label:
                if self._count > 1:
                    self.violations.append(self._count)
                self._in_label = False

    parser = _LabelControlCountParser()
    parser.feed(branding_html)
    assert not parser.violations, f"branding.html has <label> elements wrapping multiple controls: {parser.violations}"


def test_tma_semantic_nav_skip_link_and_aa_light_tokens() -> None:
    tma_html_path = DASHBOARD_DIR / "tma.html"
    tma_css_path = DASHBOARD_DIR / "assets" / "flightdeck-tma.css"
    tma_app_js_path = DASHBOARD_DIR / "assets" / "flightdeck-tma-app.js"

    tma_html = tma_html_path.read_text(encoding="utf-8")
    tma_css = tma_css_path.read_text(encoding="utf-8")
    tma_app_js = tma_app_js_path.read_text(encoding="utf-8")

    # Skip link is the first focusable element inside <body> and targets #main-content
    parsed = _parse_html(tma_html_path)
    assert parsed.skip_links, "tma.html: missing <a href=\"#main-content\"> skip link"
    assert parsed.first_focusable is not None, "tma.html: no focusable element in <body>"
    first_tag, first_attrs = parsed.first_focusable
    assert first_tag == "a" and first_attrs.get("href") == "#main-content", (
        "tma.html: skip link must be the first focusable element inside <body>"
    )
    assert "tma-skip-link" in set(first_attrs.get("class", "").split())

    matching_mains = [
        m for m in parsed.main_tags
        if m.get("id") == "main-content" and m.get("tabindex") == "-1"
    ]
    assert len(matching_mains) == 1, 'tma.html: expected exactly one <main id="main-content" tabindex="-1">'

    # Semantic <nav> with native buttons and aria-current="page" (no role="tablist"/"tab" or aria-selected)
    assert 'role="tablist"' not in tma_html
    assert 'role="tab"' not in tma_html
    assert "aria-selected=" not in tma_html
    assert '<nav class="tma-tabbar" aria-label="Mini App navigation">' in tma_html
    assert tma_html.count('aria-current="page"') == 1
    assert "aria-selected" not in tma_app_js
    assert "btn.setAttribute('aria-current', 'page');" in tma_app_js
    assert "btn.removeAttribute('aria-current');" in tma_app_js

    # AA light-theme tokens and dark-theme preservation
    root_block = re.search(r":root\s*\{[^}]*\}", tma_css, re.DOTALL)
    light_block = re.search(r"html\.fd-tma-light\s*\{[^}]*\}", tma_css, re.DOTALL)
    iso_block = re.search(r"\.tma-badge-isolated\s*\{[^}]*\}", tma_css, re.DOTALL)
    assert root_block is not None and light_block is not None and iso_block is not None

    assert "--tma-isolated-text: #E879F9;" in root_block.group(0)
    assert "--tma-accent: #0369A1;" in light_block.group(0)
    assert "--tg-theme-" not in root_block.group(0)
    assert "--tg-theme-" not in light_block.group(0)
    assert "--tma-border-strong: rgba(3, 105, 161, 0.55);" in light_block.group(0)
    assert "--tma-isolated-text: #86198F;" in light_block.group(0)
    assert "--tma-success: #15803D;" in light_block.group(0)
    assert "--tma-warn: #B45309;" in light_block.group(0)
    assert "--tma-danger: #B91C1C;" in light_block.group(0)
    assert "--fd-accent-cyan: var(--tma-accent);" in light_block.group(0)
    assert "color: var(--tma-isolated-text);" in iso_block.group(0)
    assert "#E879F9" not in iso_block.group(0)
    assert ".tma-skip-link:focus" in tma_css


def _parse_css_custom_properties(block: str) -> dict[str, str]:
    props: dict[str, str] = {}
    for match in re.finditer(r"(--[a-zA-Z0-9_-]+)\s*:\s*([^;]+);", block):
        props[match.group(1).strip()] = match.group(2).strip()
    return props


def _resolve_css_color(
    value: str,
    tokens: dict[str, str],
    *,
    backdrop: tuple[int, int, int] = (11, 10, 16),
    depth: int = 0,
) -> tuple[int, int, int]:
    assert depth < 8, f"Cyclic CSS token reference while resolving {value!r}"
    raw = value.strip()
    if raw.startswith("var(") and raw.endswith(")"):
        inner = raw[4:-1].strip()
        # Split on the first top-level comma (respecting nested var(...) calls)
        paren_depth = 0
        comma_idx = -1
        for idx, ch in enumerate(inner):
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth -= 1
            elif ch == "," and paren_depth == 0:
                comma_idx = idx
                break
        if comma_idx >= 0:
            var_name = inner[:comma_idx].strip()
            fallback = inner[comma_idx + 1 :].strip()
        else:
            var_name = inner
            fallback = ""
        if var_name in tokens:
            return _resolve_css_color(tokens[var_name], tokens, backdrop=backdrop, depth=depth + 1)
        assert fallback, f"Unresolved CSS variable {var_name!r} with no fallback"
        return _resolve_css_color(fallback, tokens, backdrop=backdrop, depth=depth + 1)

    hex_match = re.fullmatch(r"#([0-9a-fA-F]{6})", raw)
    if hex_match:
        h = hex_match.group(1)
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))

    rgba_match = re.fullmatch(
        r"rgba\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*,\s*([0-9]*\.?[0-9]+)\s*\)",
        raw,
    )
    if rgba_match:
        r, g, b = (int(rgba_match.group(i)) for i in (1, 2, 3))
        alpha = float(rgba_match.group(4))
        br, bg, bb = backdrop
        return (
            round(r * alpha + br * (1.0 - alpha)),
            round(g * alpha + bg * (1.0 - alpha)),
            round(b * alpha + bb * (1.0 - alpha)),
        )

    raise AssertionError(f"Unsupported CSS color format: {raw!r}")


def _wcag22_contrast_ratio(fg_rgb: tuple[int, int, int], bg_rgb: tuple[int, int, int]) -> float:
    def _relative_luminance(rgb: tuple[int, int, int]) -> float:
        linear = []
        for channel in rgb:
            c = channel / 255.0
            linear.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    l1 = _relative_luminance(fg_rgb)
    l2 = _relative_luminance(bg_rgb)
    hi, lo = max(l1, l2), min(l1, l2)
    return (hi + 0.05) / (lo + 0.05)


def test_tma_sync_recovery_modal_semantic_contrast_tokens() -> None:
    polish_css = POLISH_CSS.read_text(encoding="utf-8")
    tma_css = (DASHBOARD_DIR / "assets" / "flightdeck-tma.css").read_text(encoding="utf-8")

    polish_root_match = re.search(r":root\s*\{([^}]*)\}", polish_css, re.DOTALL)
    tma_root_match = re.search(r":root\s*\{([^}]*)\}", tma_css, re.DOTALL)
    tma_light_match = re.search(r"html\.fd-tma-light\s*\{([^}]*)\}", tma_css, re.DOTALL)
    assert polish_root_match is not None
    assert tma_root_match is not None
    assert tma_light_match is not None

    dark_tokens = {
        **_parse_css_custom_properties(polish_root_match.group(1)),
        **_parse_css_custom_properties(tma_root_match.group(1)),
    }
    light_tokens = {
        **dark_tokens,
        **_parse_css_custom_properties(tma_light_match.group(1)),
    }

    required_polish_tokens = (
        "--fd-on-error",
        "--fd-conflict-local-fg",
        "--fd-conflict-local-bg",
        "--fd-conflict-server-fg",
        "--fd-conflict-server-bg",
        "--fd-conflict-error-fg",
        "--fd-conflict-error-bg",
    )
    for token in required_polish_tokens:
        assert token in dark_tokens, f"Missing {token} in :root"
        assert token in _parse_css_custom_properties(tma_light_match.group(1)), (
            f"Missing {token} override in html.fd-tma-light"
        )

    for token in ("--tma-secondary-text", "--tma-danger-text"):
        assert token in dark_tokens, f"Missing {token} in flightdeck-tma.css :root"
        assert token in _parse_css_custom_properties(tma_light_match.group(1)), (
            f"Missing {token} override in html.fd-tma-light"
        )

    dark_canvas_rgb = _resolve_css_color(dark_tokens["--fd-bg-canvas"], dark_tokens)
    dark_panel_rgb = _resolve_css_color(dark_tokens["--fd-bg-panel"], dark_tokens)
    light_canvas_rgb = _resolve_css_color(light_tokens["--fd-bg-canvas"], light_tokens)
    light_panel_rgb = _resolve_css_color(light_tokens["--fd-bg-panel"], light_tokens)

    # Every dark and light foreground/background pair must meet WCAG 2.2 AA (>= 4.5:1)
    pairs: list[tuple[str, str, str, tuple[int, int, int], tuple[int, int, int]]] = [
        ("secondary-confirm", "--tma-secondary-text", "--tma-secondary", dark_panel_rgb, light_panel_rgb),
        ("danger-confirm", "--tma-danger-text", "--tma-danger", dark_panel_rgb, light_panel_rgb),
        ("keep-mine-btn", "--fd-on-error", "--fd-accent-error", dark_panel_rgb, light_panel_rgb),
        ("conflict-local", "--fd-conflict-local-fg", "--fd-conflict-local-bg", dark_canvas_rgb, light_canvas_rgb),
        ("conflict-server", "--fd-conflict-server-fg", "--fd-conflict-server-bg", dark_canvas_rgb, light_canvas_rgb),
        ("conflict-error", "--fd-conflict-error-fg", "--fd-conflict-error-bg", dark_panel_rgb, light_panel_rgb),
        ("conflict-empty", "--fd-text-secondary", "--fd-bg-canvas", dark_canvas_rgb, light_canvas_rgb),
    ]

    for label, fg_token, bg_token, dark_backdrop, light_backdrop in pairs:
        dark_fg = _resolve_css_color(dark_tokens[fg_token], dark_tokens, backdrop=dark_backdrop)
        dark_bg = _resolve_css_color(dark_tokens[bg_token], dark_tokens, backdrop=dark_backdrop)
        dark_ratio = _wcag22_contrast_ratio(dark_fg, dark_bg)
        assert dark_ratio >= 4.5, (
            f"Dark mode {label} ({fg_token} on {bg_token}) contrast {dark_ratio:.2f}:1 < 4.5:1"
        )

        light_fg = _resolve_css_color(light_tokens[fg_token], light_tokens, backdrop=light_backdrop)
        light_bg = _resolve_css_color(light_tokens[bg_token], light_tokens, backdrop=light_backdrop)
        light_ratio = _wcag22_contrast_ratio(light_fg, light_bg)
        assert light_ratio >= 4.5, (
            f"Light mode {label} ({fg_token} on {bg_token}) contrast {light_ratio:.2f}:1 < 4.5:1"
        )

    # Verify CSS rules consume semantic tokens rather than hardcoded unadapted colors
    assert "background:var(--fd-conflict-error-bg" in polish_css
    assert "color:var(--fd-conflict-error-fg" in polish_css
    assert "color:var(--fd-conflict-local-fg" in polish_css
    assert "background:var(--fd-conflict-local-bg" in polish_css
    assert "color:var(--fd-conflict-server-fg" in polish_css
    assert "background:var(--fd-conflict-server-bg" in polish_css
    assert "color:var(--fd-on-error" in polish_css
    assert "color:var(--fd-text-secondary, #CBD5E1)" in polish_css

    secondary_confirm_rule = re.search(
        r'body\[data-tma-app="true"\]\s+\.fd-modal-panel\.border-secondary\s+\.fd-modal-confirm\s*\{([^}]*)\}',
        tma_css,
        re.DOTALL,
    )
    error_confirm_rule = re.search(
        r'body\[data-tma-app="true"\]\s+\.fd-modal-panel\.border-error\s+\.fd-modal-confirm\s*\{([^}]*)\}',
        tma_css,
        re.DOTALL,
    )
    tma_empty_rule = re.search(
        r'body\[data-tma-app="true"\]\s+\.fd-modal-body\s+\.fd-conflict-table-wrap\s+\.fd-conflict-empty\s*\{([^}]*)\}',
        tma_css,
        re.DOTALL,
    )
    assert secondary_confirm_rule is not None and "color: var(--tma-secondary-text);" in secondary_confirm_rule.group(1)
    assert error_confirm_rule is not None and "color: var(--tma-danger-text);" in error_confirm_rule.group(1)
    assert tma_empty_rule is not None and "color: var(--fd-text-secondary);" in tma_empty_rule.group(1)


def test_pipeline_progressbar_name_and_footer_link_target_size() -> None:
    content = PIPELINE_HTML.read_text(encoding="utf-8")
    polish_css = POLISH_CSS.read_text(encoding="utf-8")
    tailwind_css = (DASHBOARD_DIR / "assets" / "vendor" / "tailwind.min.css").read_text(encoding="utf-8")

    class _PipelineProgressAndFooterParser(HTMLParser):
        def __init__(self) -> None:
            super().__init__()
            self._stack: list[tuple[str, dict[str, str]]] = []
            self.progressbar_attrs: dict[str, str] | None = None
            self.progressbar_parent_attrs: dict[str, str] | None = None
            self.footer_links: list[dict[str, str]] = []
            self._in_page_footer = False

        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            tag_l = tag.lower()
            attr_map = {k.lower(): (v or "") for k, v in attrs}
            if attr_map.get("id") == "fd-rail-progress-bar":
                self.progressbar_attrs = attr_map
                if self._stack:
                    self.progressbar_parent_attrs = self._stack[-1][1]
            if tag_l == "footer" and "fd-hairline-t" in attr_map.get("class", "").split():
                self._in_page_footer = True
            elif self._in_page_footer and tag_l == "a":
                self.footer_links.append(attr_map)
            if tag_l not in VOID_TAGS:
                self._stack.append((tag_l, attr_map))

        def handle_endtag(self, tag: str) -> None:
            tag_l = tag.lower()
            if tag_l == "footer" and self._in_page_footer:
                self._in_page_footer = False
            for i in range(len(self._stack) - 1, -1, -1):
                if self._stack[i][0] == tag_l:
                    self._stack.pop(i)
                    break

    parser = _PipelineProgressAndFooterParser()
    parser.feed(content)

    # SC 4.1.2: #fd-rail-progress-bar itself must expose an accessible name (not its wrapper div)
    assert parser.progressbar_attrs is not None, "#fd-rail-progress-bar not found in pipeline.html"
    assert parser.progressbar_attrs.get("role") == "progressbar"
    has_label = bool(parser.progressbar_attrs.get("aria-label", "").strip())
    has_labelledby = bool(parser.progressbar_attrs.get("aria-labelledby", "").strip())
    assert has_label or has_labelledby, (
        "#fd-rail-progress-bar must define aria-label or aria-labelledby for WCAG 2.2 SC 4.1.2"
    )
    assert parser.progressbar_parent_attrs is not None
    assert not parser.progressbar_parent_attrs.get("aria-label", "").strip(), (
        "Parent wrapper of #fd-rail-progress-bar should not carry the progressbar aria-label"
    )

    # SC 2.5.8: Both footer links in pipeline.html must enforce >=24px desktop target height
    assert ".py-1{" in tailwind_css, "Expected .py-1 utility in precompiled tailwind.min.css"
    assert len(parser.footer_links) == 2, f"Expected 2 page footer links in pipeline.html, found {len(parser.footer_links)}"
    hrefs = {link.get("href") for link in parser.footer_links}
    assert hrefs == {"/", "/branding.html"}, f"Unexpected footer link hrefs: {hrefs}"
    for link in parser.footer_links:
        classes = set(link.get("class", "").split())
        assert "py-1" in classes, f"Footer link {link.get('href')!r} must include py-1"

    interactive_min_rule = re.search(
        r"footer\s+a[^{]*\{[^}]*min-height:\s*var\(--fd-interactive-min\);",
        polish_css,
        re.DOTALL,
    )
    assert interactive_min_rule is not None, (
        "flightdeck-polish.css must include footer a in the --fd-interactive-min target-size rule"
    )


def test_wcag22_shared_shell_dropzone_and_contrast_remediation() -> None:
    core_js = (DASHBOARD_DIR / "assets" / "flightdeck-core.js").read_text(encoding="utf-8")
    upload_js = (DASHBOARD_DIR / "assets" / "flightdeck-upload.js").read_text(encoding="utf-8")
    stage02_js = (DASHBOARD_DIR / "assets" / "flightdeck-stage02.js").read_text(encoding="utf-8")
    shell_js = (DASHBOARD_DIR / "assets" / "flightdeck-shell.js").read_text(encoding="utf-8")
    tma_css = (DASHBOARD_DIR / "assets" / "flightdeck-tma.css").read_text(encoding="utf-8")
    polish_css = POLISH_CSS.read_text(encoding="utf-8")
    stage00_html = (DASHBOARD_DIR / "stage_00_intake_router_canonical_json" / "code.html").read_text(encoding="utf-8")
    pipeline_html = PIPELINE_HTML.read_text(encoding="utf-8")
    branding_html = (DASHBOARD_DIR / "branding.html").read_text(encoding="utf-8")

    # Req 1: #fd-health-pill-btn is a native <button> with phrasing children and aria-describedby (no aria-label override)
    health_pill_views = [
        PIPELINE_HTML,
        DASHBOARD_DIR / "stage_00_intake_router_canonical_json" / "code.html",
        DASHBOARD_DIR / "stage_01_build_solution_planner_01b" / "code.html",
        DASHBOARD_DIR / "stage_02_build_doc_executor_02b" / "code.html",
        DASHBOARD_DIR / "stage_02c_pre_compile_qa_colab_status" / "code.html",
        DASHBOARD_DIR / "stage_03_rev_invoicer_mode_1_mode_2" / "code.html",
        DASHBOARD_DIR / "stage_04_drive_catalog_architect" / "code.html",
        DASHBOARD_DIR / "stage_05_self_improvement_architect" / "code.html",
    ]
    for view_path in health_pill_views:
        view_html = view_path.read_text(encoding="utf-8")
        btn_match = re.search(
            r'<button\b[^>]*id="fd-health-pill-btn"[^>]*>(.*?)</button>',
            view_html,
            re.DOTALL,
        )
        assert btn_match is not None, f"{view_path.name} missing native <button id='fd-health-pill-btn'>"
        open_tag = btn_match.group(0).split(">", 1)[0]
        inner_html = btn_match.group(1)
        assert 'type="button"' in open_tag, f"{view_path.name} #fd-health-pill-btn missing type='button'"
        assert 'aria-haspopup="dialog"' in open_tag, f"{view_path.name} #fd-health-pill-btn missing aria-haspopup='dialog'"
        assert "aria-label=" not in open_tag, f"{view_path.name} #fd-health-pill-btn must not set aria-label"
        assert "<div" not in inner_html, f"{view_path.name} #fd-health-pill-btn must only contain phrasing content"
    assert "fd-health-pill-desc" in core_js
    assert "pill.setAttribute('aria-describedby'" in core_js
    assert "pill.setAttribute('aria-label'" not in core_js
    assert "pill.setAttribute('role', 'button')" not in core_js
    assert "pill.setAttribute('tabindex', '0')" not in core_js

    # Req 2 & 3: flat dropzone (no nested <button>), named .sr-only file inputs, aligned caller ariaLabels
    assert '<button type="button" class="fd-dropzone-browse-btn">' not in upload_js
    assert '<span class="fd-dropzone-browse-link">Browse files</span>' in upload_js
    assert "fileInput.setAttribute('aria-label'" in upload_js
    assert "ariaLabel: 'Drop an intake .json payload here or browse'" in stage00_html
    assert "ariaLabel: 'Drop CAD, SVG, PDF, or JSON files here (max 10 MiB) Browse files'" in stage02_js

    # Req 4: TMA light-mode --tma-accent meets 4.5:1 contrast (#0369A1)
    assert "--tma-accent: #0369A1;" in tma_css
    assert "#0284C7" not in tma_css

    # Req 5: Stage 00 desktop rail backdrop does not use low-contrast opacity-35 fading
    assert "opacity-35" not in stage00_html

    # Req 6: #fd-rail-progress-bar carries aria-label directly
    pb_match = re.search(r'<div\b[^>]*id="fd-rail-progress-bar"[^>]*>', pipeline_html)
    assert pb_match is not None
    assert 'role="progressbar"' in pb_match.group(0)
    assert 'aria-label="Pipeline completion progress"' in pb_match.group(0)

    # Req 7: >=24x24px target size rules for dropzone, footer links, and Stage 03 order column
    assert ".fd-dropzone {" in polish_css and "min-height: 44px;" in polish_css
    assert "footer a," in polish_css
    assert "#fd-line-items-table td:nth-child(1) { width: 64px;" in polish_css

    # Req 8: branding.html wraps header links in a <nav> landmark
    assert '<nav aria-label="Brand Studio navigation"' in branding_html

    # Req 9: tma.html exposes first-focusable skip link and <main id="main-content" tabindex="-1">
    tma_parsed = _parse_html(DASHBOARD_DIR / "tma.html")
    assert tma_parsed.first_focusable is not None
    first_tag, first_attrs = tma_parsed.first_focusable
    assert first_tag == "a" and first_attrs.get("href") == "#main-content"
    assert any(m.get("id") == "main-content" and m.get("tabindex") == "-1" for m in tma_parsed.main_tags)
    assert ".tma-skip-link" in tma_css

    # Req 10: setPopoverOpen moves focus into #fd-header-actions-popover on open and restores on Escape
    popover_fn = re.search(r"function setPopoverOpen\(open,\s*restoreFocus\)\s*\{.*?\n  \}", shell_js, re.DOTALL)
    assert popover_fn is not None
    assert "firstFocusable.focus()" in popover_fn.group(0)
    assert "actionsBtn.focus()" in popover_fn.group(0)


class _Stage00BackdropParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.found_backdrop = False
        self.backdrop_classes: list[str] = []
        self.descendant_classes: list[str] = []
        self.text_nodes: list[str] = []
        self._depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        classes = attr_map.get("class", "").split()

        if self._depth == 0:
            if (
                tag_l == "div"
                and attr_map.get("aria-hidden", "").lower() == "true"
                and "hidden" in classes
                and "lg:flex" in classes
            ):
                self.found_backdrop = True
                self.backdrop_classes = classes
                self._depth = 1
            return

        self.descendant_classes.extend(classes)
        if tag_l not in VOID_TAGS:
            self._depth += 1

    def handle_data(self, data: str) -> None:
        if self._depth > 0 and data.strip():
            self.text_nodes.append(data.strip())

    def handle_endtag(self, tag: str) -> None:
        if self._depth > 0 and tag.lower() not in VOID_TAGS:
            self._depth -= 1


def _css_selector_pattern(cls: str) -> str:
    escaped = "".join(
        f"\\{ch}" if ch in {":", "/", ".", "[", "]", "#", "%"} else ch
        for ch in cls
    )
    return r"\." + re.escape(escaped) + r"(?=[\s{,:])"


def test_stage00_backdrop_uses_non_text_wireframe_silhouettes() -> None:
    stage00_html = (
        DASHBOARD_DIR / "stage_00_intake_router_canonical_json" / "code.html"
    ).read_text(encoding="utf-8")
    tailwind_css = (
        DASHBOARD_DIR / "assets" / "vendor" / "tailwind.min.css"
    ).read_text(encoding="utf-8")
    polish_css = POLISH_CSS.read_text(encoding="utf-8")

    parser = _Stage00BackdropParser()
    parser.feed(stage00_html)

    assert parser.found_backdrop, "Stage 00 aria-hidden desktop backdrop container not found"
    all_classes = parser.backdrop_classes + parser.descendant_classes
    assert "opacity-35" not in all_classes, "Stage 00 backdrop must not apply opacity-35"
    assert not parser.text_nodes, f"Stage 00 backdrop must contain zero visible text nodes, found: {parser.text_nodes}"

    for cls in sorted(set(all_classes)):
        pattern = _css_selector_pattern(cls)
        in_tailwind = re.search(pattern, tailwind_css) is not None
        in_polish = cls == "panel-elevation" and re.search(pattern, polish_css) is not None
        assert in_tailwind or in_polish, (
            f"Stage 00 backdrop class '{cls}' is missing from tailwind.min.css"
        )


def test_shared_base_css_consolidated_in_polish_and_not_duplicated_inline() -> None:
    polish_css = POLISH_CSS.read_text(encoding="utf-8")
    branding_css = (DASHBOARD_DIR / "assets" / "flightdeck-branding.css").read_text(encoding="utf-8")

    # 1. Shared body font-family, .font-display, .font-mono, [hidden], and Material Symbols layout rules
    assert "font-family: var(--fd-font-body, 'Inter', sans-serif);" in polish_css
    assert re.search(
        r"\.font-display\s*\{\s*font-family:\s*var\(--fd-font-heading,\s*'Space Grotesk',\s*sans-serif\);\s*\}",
        polish_css,
    ), "flightdeck-polish.css must define .font-display using --fd-font-heading"
    assert re.search(
        r"\.font-mono\s*\{\s*font-family:\s*var\(--fd-font-mono,\s*'JetBrains Mono',\s*monospace\);\s*\}",
        polish_css,
    ), "flightdeck-polish.css must define .font-mono using --fd-font-mono"
    assert re.search(
        r"\[hidden\]\s*\{\s*display:\s*none\s*!important;\s*\}",
        polish_css,
    ), "flightdeck-polish.css must define [hidden] { display: none !important; }"

    ms_match = re.search(
        r"\.material-symbols-outlined,\s*\.material-symbols-rounded,\s*\.material-symbols-sharp,\s*\.material-icons\s*\{([^}]*)\}",
        polish_css,
        re.DOTALL,
    )
    assert ms_match is not None, "flightdeck-polish.css must define consolidated Material Symbols selector block"
    ms_body = ms_match.group(1)
    for prop in (
        "display: inline-block;",
        "width: 1em;",
        "height: 1em;",
        "line-height: 1 !important;",
        "box-sizing: content-box;",
        "overflow: hidden;",
        "white-space: nowrap;",
        "direction: ltr;",
        "vertical-align: middle;",
        "flex-shrink: 0;",
    ):
        assert prop in ms_body, f"flightdeck-polish.css Material Symbols block missing '{prop}'"

    # 2. Branding Studio desktop safe-area padding lives in flightdeck-branding.css before the mobile override
    desktop_pad_idx = branding_css.find('body[data-branding-studio="true"] {')
    mobile_mq_idx = branding_css.find("@media (max-width: 767px)")
    assert desktop_pad_idx != -1, "flightdeck-branding.css must define desktop body[data-branding-studio=\"true\"] padding"
    assert mobile_mq_idx != -1 and desktop_pad_idx < mobile_mq_idx, (
        "Desktop body[data-branding-studio=\"true\"] padding must appear before @media (max-width: 767px)"
    )
    desktop_block = branding_css[desktop_pad_idx:mobile_mq_idx]
    for side in ("top", "right", "bottom", "left"):
        assert f"padding-{side}: calc(1.25rem + var(--fd-safe-{side}, 0px));" in desktop_block

    # 3. None of the ten dashboard HTML templates duplicate shared rules inline
    ten_templates = [INDEX_HTML, PIPELINE_HTML, DASHBOARD_DIR / "branding.html", *STAGE_HTML_FILES]
    assert len(ten_templates) == 10, f"Expected 10 dashboard HTML templates, found {len(ten_templates)}"

    duplicated_markers = (
        ".font-display",
        ".font-mono",
        ".material-symbols-outlined",
        "[hidden]",
    )
    for html_path in ten_templates:
        rel = html_path.relative_to(REPO_ROOT)
        html = html_path.read_text(encoding="utf-8")
        assert "flightdeck-polish.css" in html, f"{rel} must load flightdeck-polish.css"
        inline_styles = re.findall(r"<style\b[^>]*>(.*?)</style>", html, re.DOTALL | re.IGNORECASE)
        if html_path == INDEX_HTML:
            assert inline_styles, "index.html must retain its page-specific <style> block"
            combined = "\n".join(inline_styles)
            for marker in duplicated_markers:
                assert marker not in combined, (
                    f"{rel}: inline <style> must not duplicate shared '{marker}' rule"
                )
            assert re.search(r"(^|[\s}])body\s*\{", combined) is None, (
                f"{rel}: inline <style> must not duplicate shared 'body' rule"
            )
            assert ".fd-launchpad-topbar" in combined, "index.html must retain page-specific styles"
        else:
            assert not inline_styles, (
                f"{rel}: expected no inline <style> blocks after consolidating shared CSS"
            )


def test_semantic_control_border_tokens_defined_in_desktop_and_tma_css() -> None:
    polish_css = POLISH_CSS.read_text(encoding="utf-8")
    tma_css = (DASHBOARD_DIR / "assets" / "flightdeck-tma.css").read_text(encoding="utf-8")

    # Desktop tokens in :root (hairline divider token unchanged)
    assert "--fd-border-hairline: var(--fd-brand-border, #1E293B);" in polish_css
    assert "--fd-border-control: #64748B;" in polish_css
    assert "--fd-border-control-hover: #94A3B8;" in polish_css

    # Shared desktop controls use --fd-border-control at rest and --fd-border-control-hover on hover
    assert ".fd-li-input { background-color: transparent; border: 1px solid transparent;" not in polish_css
    for snippet in (
        "select.fd-input { background-color: var(--fd-bg-canvas); border: 1px solid var(--fd-border-control);",
        "select.fd-input:hover { border-color: var(--fd-border-control-hover); }",
        ".fd-auth-token-input{",
        "border:1px solid var(--fd-border-control);",
        ".fd-li-input { background-color: transparent; border: 1px solid var(--fd-border-control);",
        ".fd-li-select { background-color: #0F172A; border: 1px solid var(--fd-border-control);",
        ".fd-portfolio-search{width:100%;padding:8px 36px 8px 34px;background:var(--fd-bg-canvas);border:1px solid var(--fd-border-control);",
        ".fd-portfolio-select{padding:4px 8px;border-radius:4px;border:1px solid var(--fd-border-control);",
        ".fd-brand-select { appearance: auto; padding: 5px 10px; border-radius: 4px; background: #111C33; color: #F8FAFC; border: 1px solid var(--fd-border-control);",
        ".fd-brand-select:hover { border-color: var(--fd-border-control-hover); }",
        'button[role="switch"].border-outline-variant{border-color:var(--fd-border-control)}',
        'button[role="switch"].border-outline-variant:hover',
    ):
        assert snippet in polish_css, f"flightdeck-polish.css missing expected control border rule: {snippet}"

    # TMA dark and light themes define --tma-border-control and apply it to controls
    root_block = re.search(r":root\s*\{[^}]*\}", tma_css, re.DOTALL)
    light_block = re.search(r"html\.fd-tma-light\s*\{[^}]*\}", tma_css, re.DOTALL)
    assert root_block is not None and light_block is not None
    assert "--tma-border-control: #64748B;" in root_block.group(0)
    assert "--tma-border-control: #64748B;" in light_block.group(0)
    assert "border: 1px solid var(--tma-border-control);" in tma_css
    assert re.search(
        r"html\.fd-tma-light\s+\.fd-auth-token-input\s*\{[^}]*border-color:\s*var\(--tma-border-control\);",
        tma_css,
        re.DOTALL,
    ) is not None
    assert re.search(
        r"\.tma-select:focus\s*\{[^}]*border-color:\s*var\(--tma-accent\);",
        tma_css,
        re.DOTALL,
    ) is not None


class _AuditStaticHandler(http.server.SimpleHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/") or path == "/healthz":
            if path == "/api/matters":
                payload: dict[str, object] = {
                    "matters": [
                        {
                            "matter_id": "MAT-20261228-001",
                            "nickname": "Alpha Site",
                            "entity": "SpatialOps",
                            "selectedStage": "03",
                            "isolated": False,
                        }
                    ]
                }
            elif path in ("/api/health", "/healthz"):
                payload = {"status": "ok", "ok": True}
            elif path == "/api/templates":
                payload = {"templates": []}
            else:
                payload = {"ok": True}
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/":
            self.path = "/index.html"
        super().do_GET()

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


class _AuditThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


_SC1411_CONTROL_AUDIT_JS = r"""
() => {
  const parseRgba = (str) => {
    if (!str || str === 'transparent') return [0, 0, 0, 0];
    const m = str.match(/rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)(?:\s*,\s*([\d.]+))?\s*\)/i);
    if (!m) return null;
    return [parseFloat(m[1]), parseFloat(m[2]), parseFloat(m[3]), m[4] === undefined ? 1 : parseFloat(m[4])];
  };
  const composite = (fg, bg) => {
    const a = fg[3];
    return [
      fg[0] * a + bg[0] * (1 - a),
      fg[1] * a + bg[1] * (1 - a),
      fg[2] * a + bg[2] * (1 - a),
      1,
    ];
  };
  const relLum = ([r, g, b]) => {
    const f = (c) => {
      const s = c / 255;
      return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
    };
    return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
  };
  const contrast = (c1, c2) => {
    const l1 = relLum(c1);
    const l2 = relLum(c2);
    return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
  };
  const effectiveBg = (el) => {
    const chain = [];
    let cur = el;
    while (cur && cur.nodeType === 1) {
      const bg = parseRgba(getComputedStyle(cur).backgroundColor);
      if (bg && bg[3] > 0) chain.push(bg);
      if (bg && bg[3] >= 1) break;
      cur = cur.parentElement;
    }
    let acc = [11, 10, 16, 1];
    for (let i = chain.length - 1; i >= 0; i--) {
      acc = composite(chain[i], acc);
    }
    return acc;
  };
  const isVisible = (el) => {
    const cs = getComputedStyle(el);
    if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 1 || r.height <= 1) return false;
    if (el.classList.contains('sr-only')) return false;
    return true;
  };

  const exemptNativeTypes = new Set(['hidden', 'checkbox', 'radio', 'file', 'range', 'color', 'submit', 'button']);
  const results = [];
  let exemptNativeCount = 0;

  for (const el of document.querySelectorAll('input, select, textarea, [role="switch"]')) {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && exemptNativeTypes.has(type)) {
      if (type === 'checkbox' || type === 'radio') exemptNativeCount += 1;
      continue;
    }
    if (!isVisible(el)) continue;

    const cs = getComputedStyle(el);
    const bw = parseFloat(cs.borderTopWidth) || 0;
    const bc = parseRgba(cs.borderTopColor);
    const ownBg = effectiveBg(el);
    const parentBg = el.parentElement ? effectiveBg(el.parentElement) : ownBg;
    const borderEff = bc ? composite(bc, parentBg) : ownBg;
    const ratioOwn = bw > 0 ? contrast(borderEff, ownBg) : contrast(ownBg, parentBg);
    const ratioParent = bw > 0 ? contrast(borderEff, parentBg) : contrast(ownBg, parentBg);
    results.push({
      tag,
      type,
      role: el.getAttribute('role') || '',
      id: el.id || '',
      borderWidth: bw,
      borderColor: cs.borderTopColor,
      ratioOwn: Number(ratioOwn.toFixed(2)),
      ratioParent: Number(ratioParent.toFixed(2)),
      ratio: Number(Math.max(ratioOwn, ratioParent).toFixed(2)),
    });
  }
  return { controls: results, exemptNativeCount };
}
"""


def test_sc1411_control_border_nontext_contrast_all_views_and_tma_themes() -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")

    handler = functools.partial(_AuditStaticHandler, directory=str(DASHBOARD_DIR))
    server = _AuditThreadingServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    views: list[tuple[str, str, str | None]] = [
        ("index", "/index.html", None),
        ("pipeline", "/pipeline.html", None),
        ("branding", "/branding.html", None),
        ("stage_00", "/stage_00_intake_router_canonical_json/code.html", None),
        ("stage_01", "/stage_01_build_solution_planner_01b/code.html", None),
        ("stage_02", "/stage_02_build_doc_executor_02b/code.html", None),
        ("stage_02c", "/stage_02c_pre_compile_qa_colab_status/code.html", None),
        ("stage_03", "/stage_03_rev_invoicer_mode_1_mode_2/code.html", None),
        ("stage_04", "/stage_04_drive_catalog_architect/code.html", None),
        ("stage_05", "/stage_05_self_improvement_architect/code.html", None),
        ("tma_dark", "/tma.html", "dark"),
        ("tma_light", "/tma.html", "light"),
    ]

    failures: list[tuple[str, dict[str, object]]] = []
    switch_ratios: dict[str, float] = {}
    total_controls = 0
    total_exempt_native = 0

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                for view_name, route, tma_theme in views:
                    if tma_theme is not None:
                        page.set_viewport_size({"width": 390, "height": 844})
                    else:
                        page.set_viewport_size({"width": 1440, "height": 900})

                    page.goto(base_url + route, wait_until="load")
                    page.wait_for_timeout(200)

                    if tma_theme == "light":
                        page.evaluate("document.documentElement.classList.add('fd-tma-light')")
                    elif tma_theme == "dark":
                        page.evaluate("document.documentElement.classList.remove('fd-tma-light')")

                    if tma_theme is not None:
                        intake_btn = page.locator("nav.tma-tabbar button", has_text="Intake")
                        if intake_btn.count() > 0:
                            intake_btn.first.click()
                            page.wait_for_timeout(120)

                    audit = page.evaluate(_SC1411_CONTROL_AUDIT_JS)
                    controls = audit["controls"]
                    total_controls += len(controls)
                    total_exempt_native += audit["exemptNativeCount"]

                    for ctrl in controls:
                        if ctrl["ratio"] < 3.0:
                            failures.append((view_name, ctrl))
                        if ctrl["role"] == "switch" and ctrl["id"]:
                            switch_ratios[ctrl["id"]] = ctrl["ratio"]

                    # Verify keyboard focus indicator preserved on Stage 03 switch & TMA input
                    if view_name == "stage_03":
                        page.locator("#m1-pilot-zero").focus()
                        page.keyboard.press("Shift+Tab")
                        page.keyboard.press("Tab")
                        focus_info = page.evaluate(
                            "() => { const el = document.activeElement; const cs = getComputedStyle(el); return { outlineStyle: cs.outlineStyle, outlineWidth: cs.outlineWidth, outlineColor: cs.outlineColor }; }"
                        )
                        assert focus_info["outlineStyle"] == "solid" and focus_info["outlineWidth"] == "2px", (
                            f"Expected 2px solid keyboard focus outline on Stage 03, got {focus_info}"
                        )
                    elif view_name == "tma_light":
                        tma_input = page.locator(".tma-input").first
                        if tma_input.count() > 0:
                            tma_input.focus()
                            focused_border = page.evaluate(
                                "() => getComputedStyle(document.querySelector('.tma-input')).borderTopColor"
                            )
                            assert focused_border == "rgb(3, 105, 161)", (
                                f"TMA light-mode focus border should use --tma-accent (#0369A1), got {focused_border}"
                            )
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()

    assert total_controls >= 44, f"Expected at least 44 audited controls across 11 views, found {total_controls}"
    assert total_exempt_native >= 1, "Expected native checkbox/radio controls to be recognized and exempted"
    assert not failures, f"WCAG 2.2 SC 1.4.11 non-text contrast failures (< 3.0:1): {failures}"

    for switch_id in ("planner-lock-switch", "m1-pilot-zero", "freeze-toggle"):
        assert switch_id in switch_ratios, f"Expected switch #{switch_id} to be audited"
        assert switch_ratios[switch_id] >= 3.75, (
            f"Switch #{switch_id} track contrast {switch_ratios[switch_id]}:1 below expected >= 3.75:1"
        )


def test_stage01_discovery_notes_replaces_voice_interview_chrome() -> None:
    stage01_html = (
        DASHBOARD_DIR / "stage_01_build_solution_planner_01b" / "code.html"
    ).read_text(encoding="utf-8")
    actions_js = (DASHBOARD_DIR / "assets" / "flightdeck-actions.js").read_text(encoding="utf-8")

    for forbidden in (
        "Start Voice Interview",
        "Optional Voice Interview",
        "VOICE / NOTES",
        'data-recording="false"',
        "Live browser voice transcription is unavailable",
    ):
        assert forbidden not in stage01_html, f"Stage 01 HTML must not contain misleading copy/attr: {forbidden}"
        assert forbidden not in actions_js, f"flightdeck-actions.js must not contain misleading copy/attr: {forbidden}"

    assert "SpeechRecognition" not in actions_js, "Dead SpeechRecognition branch must be removed from flightdeck-actions.js"

    # Preserved DOM hooks and honest discovery notes copy
    for expected in (
        'id="voice-metric-state"',
        'id="voice-interview-btn"',
        'id="voice-btn-icon"',
        'id="voice-btn-label"',
        'id="voice-transcript-box"',
        "DISCOVERY NOTES",
        "NOTES OR SPEC REINJECT",
        "Discovery Notes &amp; Transcript Paste",
        "Add Discovery Notes",
        "openReinjectModal",
    ):
        assert expected in stage01_html, f"Stage 01 HTML missing expected hook/copy: {expected}"

    for expected_js in (
        'id="fd-voice-textarea"',
        'for="fd-voice-textarea"',
        "Discovery notes or pasted transcript",
        "Paste a call transcript or type discovery notes here...",
        "window.__fdStage01VoiceTracker",
        "window.__fdHydrateStage01Voice",
        "/api/stage01/voice",
    ):
        assert expected_js in actions_js, f"flightdeck-actions.js missing expected hook/copy: {expected_js}"


def test_header_sync_badge_preserves_native_button_role_and_reuses_live_region() -> None:
    shell_js = (DASHBOARD_DIR / "assets" / "flightdeck-shell.js").read_text(encoding="utf-8")
    match = re.search(
        r"function mountSyncStatusBadge\(\)\s*\{.*?\n\}\nfunction wireResponsiveHeader\(\)",
        shell_js,
        re.DOTALL,
    )
    assert match is not None, "mountSyncStatusBadge() not found in flightdeck-shell.js"
    fn_body = match.group(0)

    # SC 4.1.2: #fd-sync-status-badge must keep native <button> role (no role="status" or aria-live on the button)
    assert "badge.setAttribute('role', 'status')" not in fn_body
    assert 'badge.setAttribute("role", "status")' not in fn_body
    assert "badge.setAttribute('aria-live'" not in fn_body
    assert 'badge.setAttribute("aria-live"' not in fn_body

    # Preserved children structure, click handler, and shared shell live-region wiring (SC 4.1.3)
    assert "ensureShellLiveRegion();" in fn_body
    assert "announceStatus('Sync status: ' + label.textContent, 'polite');" in fn_body
    assert "dot.className = 'fd-sync-dot';" in fn_body
    assert "dot.setAttribute('aria-hidden', 'true');" in fn_body
    assert "label.className = 'fd-sync-label';" in fn_body
    assert "badge.appendChild(dot);" in fn_body
    assert "badge.appendChild(label);" in fn_body
    assert "badge.addEventListener('click'" in fn_body


def test_header_sync_badge_axtree_button_role_and_live_announcements() -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")

    handler = functools.partial(_AuditStaticHandler, directory=str(DASHBOARD_DIR))
    server = _AuditThreadingServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    views = [
        ("pipeline", "/pipeline.html"),
        ("stage_00", "/stage_00_intake_router_canonical_json/code.html"),
        ("stage_01", "/stage_01_build_solution_planner_01b/code.html"),
        ("stage_02", "/stage_02_build_doc_executor_02b/code.html"),
        ("stage_02c", "/stage_02c_pre_compile_qa_colab_status/code.html"),
        ("stage_03", "/stage_03_rev_invoicer_mode_1_mode_2/code.html"),
        ("stage_04", "/stage_04_drive_catalog_architect/code.html"),
        ("stage_05", "/stage_05_self_improvement_architect/code.html"),
    ]

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                context = browser.new_context(viewport={"width": 1440, "height": 900})
                page = context.new_page()
                cdp = context.new_cdp_session(page)
                cdp.send("DOM.enable")
                cdp.send("Accessibility.enable")

                for view_name, route in views:
                    page.goto(base_url + route, wait_until="load")
                    page.wait_for_selector("#fd-sync-status-badge", state="attached", timeout=5000)
                    page.wait_for_timeout(150)

                    dom_info = page.evaluate(
                        """() => {
                            const badge = document.getElementById('fd-sync-status-badge');
                            const live = document.getElementById('fd-shell-live-region');
                            return {
                                tag: badge ? badge.tagName : null,
                                roleAttr: badge ? badge.getAttribute('role') : null,
                                ariaLiveAttr: badge ? badge.getAttribute('aria-live') : null,
                                child0Class: badge && badge.children[0] ? badge.children[0].className : null,
                                child0Hidden: badge && badge.children[0] ? badge.children[0].getAttribute('aria-hidden') : null,
                                child1Class: badge && badge.children[1] ? badge.children[1].className : null,
                                child1Text: badge && badge.children[1] ? badge.children[1].textContent : null,
                                liveExists: Boolean(live),
                                liveRole: live ? live.getAttribute('role') : null,
                                livePoliteness: live ? live.getAttribute('aria-live') : null,
                                liveText: live ? live.textContent.trim() : null,
                            };
                        }"""
                    )
                    assert dom_info["tag"] == "BUTTON", f"{view_name}: expected BUTTON, got {dom_info}"
                    assert dom_info["roleAttr"] is None, f"{view_name}: badge must not set role attribute"
                    assert dom_info["ariaLiveAttr"] is None, f"{view_name}: badge must not set aria-live attribute"
                    assert dom_info["child0Class"] == "fd-sync-dot"
                    assert dom_info["child0Hidden"] == "true"
                    assert dom_info["child1Class"] == "fd-sync-label"
                    assert dom_info["child1Text"] == "ONLINE"
                    assert dom_info["liveExists"], f"{view_name}: #fd-shell-live-region must exist after mount"
                    assert dom_info["liveRole"] == "status"
                    assert dom_info["livePoliteness"] == "polite"
                    assert dom_info["liveText"] == "", (
                        f"{view_name}: initial hydration must not emit redundant ONLINE announcement, got {dom_info['liveText']!r}"
                    )

                    doc_node = cdp.send("DOM.getDocument", {"depth": -1})["root"]
                    badge_node = cdp.send(
                        "DOM.querySelector",
                        {"nodeId": doc_node["nodeId"], "selector": "#fd-sync-status-badge"},
                    )
                    ax_tree = cdp.send(
                        "Accessibility.getPartialAXTree",
                        {"nodeId": badge_node["nodeId"], "fetchRelatives": False},
                    )
                    ax_nodes = ax_tree.get("nodes", [])
                    assert ax_nodes, f"{view_name}: no AXTree node returned for #fd-sync-status-badge"
                    ax_role = ax_nodes[0].get("role", {}).get("value")
                    ax_name = ax_nodes[0].get("name", {}).get("value")
                    assert ax_role == "button", f"{view_name}: expected AXTree role 'button', got {ax_role!r}"
                    assert ax_name == "ONLINE", f"{view_name}: expected AXTree name 'ONLINE', got {ax_name!r}"

                # Verify live-region announcement on offline -> online transition without moving focus
                page.goto(base_url + "/pipeline.html", wait_until="load")
                page.wait_for_selector("#fd-sync-status-badge", state="attached", timeout=5000)
                page.wait_for_timeout(150)
                page.locator("#fd-sync-status-badge").focus()
                context.set_offline(True)
                page.evaluate("window.dispatchEvent(new Event('offline'))")
                page.wait_for_function(
                    "() => (document.getElementById('fd-shell-live-region')?.textContent || '').includes('OFFLINE')",
                    timeout=3000,
                )
                active_after_offline = page.evaluate("document.activeElement && document.activeElement.id")
                assert active_after_offline == "fd-sync-status-badge"

                context.set_offline(False)
                page.evaluate("window.dispatchEvent(new Event('online'))")
                page.wait_for_function(
                    "() => (document.getElementById('fd-shell-live-region')?.textContent || '').includes('ONLINE')",
                    timeout=3000,
                )
                active_after_online = page.evaluate("document.activeElement && document.activeElement.id")
                assert active_after_online == "fd-sync-status-badge"
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_all_modal_dialogs_use_shared_focus_trapping() -> None:
    core_js = (DASHBOARD_DIR / "assets" / "flightdeck-core.js").read_text(encoding="utf-8")
    upload_js = (DASHBOARD_DIR / "assets" / "flightdeck-upload.js").read_text(encoding="utf-8")
    tma_app_js = (DASHBOARD_DIR / "assets" / "flightdeck-tma-app.js").read_text(encoding="utf-8")

    # 1. createAccessibleDialog supports destroy() listener cleanup and optional isActive guard
    dialog_fn = re.search(
        r"function createAccessibleDialog\(modal,\s*options\)\s*\{.*?\n\}\nfunction wireDisclosureDropdown",
        core_js,
        re.DOTALL,
    )
    assert dialog_fn is not None, "createAccessibleDialog() not found in flightdeck-core.js"
    dialog_src = dialog_fn.group(0)
    assert "typeof opts.isActive === 'function' && !opts.isActive()" in dialog_src
    assert "function destroy()" in dialog_src
    assert "document.removeEventListener('keydown', onKeyDown);" in dialog_src
    assert "return { open: open, close: close, destroy: destroy };" in dialog_src
    assert "trapTabFocus(e, modal, modal);" in dialog_src

    # 2. #fd-reinject-modal uses createAccessibleDialog with destroy() cleanup and no manual Escape-only handler
    reinject_fn = re.search(
        r"function openReinjectModal\(options\)\s*\{.*?\n  \}\n\n  global\.MAX_STAGE02_UPLOAD_BYTES",
        upload_js,
        re.DOTALL,
    )
    assert reinject_fn is not None, "openReinjectModal() not found in flightdeck-upload.js"
    reinject_src = reinject_fn.group(0)
    assert "global.createAccessibleDialog(backdrop," in reinject_src
    assert "labelledBy: 'fd-reinject-modal-title'" in reinject_src
    assert "initialFocus: '#fd-reinject-payload-input'" in reinject_src
    assert "dialogCtrl.destroy()" in reinject_src
    assert "backdrop.setAttribute('role', 'dialog')" in reinject_src
    assert "backdrop.setAttribute('aria-modal', 'true')" in reinject_src
    assert "backdrop.setAttribute('aria-labelledby', 'fd-reinject-modal-title')" in reinject_src
    assert "backdrop.setAttribute('tabindex', '-1')" in reinject_src
    assert "document.addEventListener('keydown'" not in reinject_src

    # 3. #tma-photo-preview-modal initializes createAccessibleDialog once with nested-modal isActive guard
    assert "function ensurePhotoPreviewDialog()" in tma_app_js
    assert "labelledBy: 'tma-photo-preview-title'" in tma_app_js
    assert "initialFocus: '#tma-photo-preview-close'" in tma_app_js
    assert "return !$('tma-photo-delete-confirm-modal');" in tma_app_js
    assert "onClose: resetPhotoPreviewState" in tma_app_js
    assert "evt.key === 'ArrowLeft'" in tma_app_js
    assert "evt.key === 'ArrowRight'" in tma_app_js
    assert "evt.key === 'Escape'" not in tma_app_js
    assert "prevFocus.focus()" not in tma_app_js

    # 4. Every role="dialog" implementation across dashboard HTML/JS wires createAccessibleDialog or trapTabFocus
    role_dialog_re = re.compile(
        r"""role\s*=\s*["']dialog["']|setAttribute\(\s*["']role["']\s*,\s*["']dialog["']\s*\)"""
    )
    focus_trap_re = re.compile(r"\b(?:createAccessibleDialog|trapTabFocus)\s*\(")

    dialog_files: list[Path] = []
    for path in sorted(DASHBOARD_DIR.rglob("*")):
        if not path.is_file() or path.suffix not in {".html", ".js"}:
            continue
        if "vendor" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if not role_dialog_re.search(text):
            continue
        dialog_files.append(path)
        has_trap = bool(focus_trap_re.search(text))
        if not has_trap and path.name == "tma.html":
            has_trap = bool(focus_trap_re.search(tma_app_js))
        assert has_trap, (
            f"{path.relative_to(REPO_ROOT)} declares role='dialog' without createAccessibleDialog or trapTabFocus"
        )

    assert len(dialog_files) >= 7, f"Expected at least 7 files declaring role='dialog', found {len(dialog_files)}"


class _ModalAuditStaticHandler(_AuditStaticHandler):
    _ONE_BY_ONE_PNG = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
        b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
    )

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/api/stage02/files":
            payload = {
                "matter_id": "MAT-20261228-001",
                "files": [
                    {"name": "site-photo-01.png", "bytes": 2048},
                    {"name": "site-photo-02.png", "bytes": 4096},
                ],
            }
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/stage02/file":
            body = self._ONE_BY_ONE_PNG
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/state":
            payload = {
                "matter_id": "MAT-20261228-001",
                "nickname": "Alpha Site",
                "entity": "SpatialOps",
                "selectedStage": "02c",
                "isolated": False,
                "gates": {"00": "LOCKED", "01": "LOCKED", "03-m1": "APPROVED"},
            }
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


def test_reinject_and_tma_photo_preview_modals_trap_focus_and_restore_opener() -> None:
    playwright_sync = pytest.importorskip("playwright.sync_api")

    handler = functools.partial(_ModalAuditStaticHandler, directory=str(DASHBOARD_DIR))
    server = _AuditThreadingServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                # 1. Desktop #fd-reinject-modal focus trap, Escape close, focus restore, and listener cleanup
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.goto(base_url + "/stage_01_build_solution_planner_01b/code.html", wait_until="load")
                page.wait_for_function("() => typeof window.openReinjectModal === 'function'", timeout=5000)

                page.evaluate(
                    """() => {
                        window.__keydownDelta = 0;
                        const origAdd = document.addEventListener.bind(document);
                        const origRemove = document.removeEventListener.bind(document);
                        document.addEventListener = function (type, fn, opts) {
                            if (type === 'keydown') window.__keydownDelta += 1;
                            return origAdd(type, fn, opts);
                        };
                        document.removeEventListener = function (type, fn, opts) {
                            if (type === 'keydown') window.__keydownDelta -= 1;
                            return origRemove(type, fn, opts);
                        };
                        const btn = document.createElement('button');
                        btn.id = 'test-reinject-opener';
                        btn.type = 'button';
                        btn.textContent = 'Open Reinject';
                        document.body.appendChild(btn);
                        btn.focus();
                        window.openReinjectModal({ triggerEl: btn });
                    }"""
                )
                page.wait_for_selector("#fd-reinject-modal", state="visible", timeout=5000)

                reinject_attrs = page.evaluate(
                    """() => {
                        const m = document.getElementById('fd-reinject-modal');
                        return {
                            role: m.getAttribute('role'),
                            ariaModal: m.getAttribute('aria-modal'),
                            labelledBy: m.getAttribute('aria-labelledby'),
                            tabindex: m.getAttribute('tabindex'),
                            activeId: document.activeElement && document.activeElement.id,
                        };
                    }"""
                )
                assert reinject_attrs == {
                    "role": "dialog",
                    "ariaModal": "true",
                    "labelledBy": "fd-reinject-modal-title",
                    "tabindex": "-1",
                    "activeId": "fd-reinject-payload-input",
                }

                # Tab forward across the modal until wrapping from #fd-reinject-submit -> #fd-reinject-close
                wrapped_forward = False
                for _ in range(12):
                    prev_id = page.evaluate("document.activeElement && document.activeElement.id")
                    page.keyboard.press("Tab")
                    step = page.evaluate(
                        """() => {
                            const m = document.getElementById('fd-reinject-modal');
                            const a = document.activeElement;
                            return { inside: Boolean(m && m.contains(a)), id: a ? a.id : null };
                        }"""
                    )
                    assert step["inside"], f"Focus escaped #fd-reinject-modal to {step['id']!r}"
                    if prev_id == "fd-reinject-submit" and step["id"] == "fd-reinject-close":
                        wrapped_forward = True
                        break
                assert wrapped_forward, "Expected Tab to wrap from #fd-reinject-submit to #fd-reinject-close"

                # Shift+Tab from #fd-reinject-close wraps back to #fd-reinject-submit
                page.keyboard.press("Shift+Tab")
                assert page.evaluate("document.activeElement && document.activeElement.id") == "fd-reinject-submit"

                # Escape closes modal, restores opener focus, and removes keydown listener
                page.keyboard.press("Escape")
                page.wait_for_selector("#fd-reinject-modal", state="detached", timeout=3000)
                assert page.evaluate("document.activeElement && document.activeElement.id") == "test-reinject-opener"
                assert page.evaluate("window.__keydownDelta") == 0

                # Repeated open/close including detached trigger fails safely with zero leaked listeners
                page.evaluate(
                    """() => {
                        const opener = document.getElementById('test-reinject-opener');
                        window.openReinjectModal({ triggerEl: opener });
                        window.openReinjectModal({ triggerEl: opener });
                        opener.remove();
                    }"""
                )
                page.wait_for_selector("#fd-reinject-modal", state="visible", timeout=3000)
                page.keyboard.press("Escape")
                page.wait_for_selector("#fd-reinject-modal", state="detached", timeout=3000)
                assert page.evaluate("window.__keydownDelta") == 0
                page.close()

                # 2. Mobile TMA #tma-photo-preview-modal focus trap, arrow navigation, and nested confirm modal
                tma_page = browser.new_page(viewport={"width": 390, "height": 844})
                tma_page.goto(
                    base_url + "/tma.html?view=pipeline&stage=02c&matter=MAT-20261228-001",
                    wait_until="load",
                )
                tma_page.wait_for_selector("#tma-site-photos-list .tma-photo-row", state="visible", timeout=5000)

                first_photo_row = tma_page.locator("#tma-site-photos-list .tma-photo-row").first
                first_photo_row.click()
                tma_page.wait_for_selector("#tma-photo-preview-modal", state="visible", timeout=5000)

                preview_attrs = tma_page.evaluate(
                    """() => {
                        const m = document.getElementById('tma-photo-preview-modal');
                        return {
                            role: m.getAttribute('role'),
                            ariaModal: m.getAttribute('aria-modal'),
                            labelledBy: m.getAttribute('aria-labelledby'),
                            tabindex: m.getAttribute('tabindex'),
                            activeId: document.activeElement && document.activeElement.id,
                            counter: document.getElementById('tma-photo-preview-counter')?.textContent?.trim(),
                        };
                    }"""
                )
                assert preview_attrs == {
                    "role": "dialog",
                    "ariaModal": "true",
                    "labelledBy": "tma-photo-preview-title",
                    "tabindex": "-1",
                    "activeId": "tma-photo-preview-close",
                    "counter": "1 / 2",
                }

                # Tab forward past #tma-photo-preview-done wraps back to #tma-photo-preview-close (tab_escaped: false)
                preview_wrapped = False
                for _ in range(10):
                    prev_id = tma_page.evaluate("document.activeElement && document.activeElement.id")
                    tma_page.keyboard.press("Tab")
                    step = tma_page.evaluate(
                        """() => {
                            const m = document.getElementById('tma-photo-preview-modal');
                            const a = document.activeElement;
                            return { inside: Boolean(m && m.contains(a)), id: a ? a.id : null };
                        }"""
                    )
                    assert step["inside"], f"Focus escaped #tma-photo-preview-modal to {step['id']!r}"
                    if prev_id == "tma-photo-preview-done" and step["id"] == "tma-photo-preview-close":
                        preview_wrapped = True
                        break
                assert preview_wrapped, "Expected Tab to wrap from #tma-photo-preview-done to #tma-photo-preview-close"

                # Shift+Tab from #tma-photo-preview-close wraps to #tma-photo-preview-done
                tma_page.keyboard.press("Shift+Tab")
                assert tma_page.evaluate("document.activeElement && document.activeElement.id") == "tma-photo-preview-done"

                # ArrowRight / ArrowLeft photo navigation still works
                tma_page.keyboard.press("ArrowRight")
                assert tma_page.locator("#tma-photo-preview-counter").inner_text().strip() == "2 / 2"
                tma_page.keyboard.press("ArrowLeft")
                assert tma_page.locator("#tma-photo-preview-counter").inner_text().strip() == "1 / 2"

                # Opening #tma-photo-delete-confirm-modal on top takes precedence for Tab and Escape
                tma_page.locator("#tma-photo-preview-delete").click()
                tma_page.wait_for_selector("#tma-photo-delete-confirm-modal", state="visible", timeout=5000)

                for _ in range(5):
                    tma_page.keyboard.press("Tab")
                    in_confirm = tma_page.evaluate(
                        """() => {
                            const c = document.getElementById('tma-photo-delete-confirm-modal');
                            return Boolean(c && c.contains(document.activeElement));
                        }"""
                    )
                    assert in_confirm, "Focus escaped #tma-photo-delete-confirm-modal"

                # Escape dismisses only #tma-photo-delete-confirm-modal, keeping #tma-photo-preview-modal open
                tma_page.keyboard.press("Escape")
                tma_page.wait_for_selector("#tma-photo-delete-confirm-modal", state="detached", timeout=3000)
                assert tma_page.evaluate("document.getElementById('tma-photo-preview-modal').hidden") is False

                # Second Escape closes #tma-photo-preview-modal and restores focus to opener
                tma_page.keyboard.press("Escape")
                tma_page.wait_for_selector("#tma-photo-preview-modal", state="hidden", timeout=3000)
                restored_in_list = tma_page.evaluate(
                    """() => {
                        const list = document.getElementById('tma-site-photos-list');
                        return Boolean(list && list.contains(document.activeElement));
                    }"""
                )
                assert restored_in_list, "Expected Escape on #tma-photo-preview-modal to restore focus to opener"
                tma_page.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()


def test_mobile_switches_preserve_pill_geometry_and_stage03_tiers_stack() -> None:
    """Regression test: mobile switches keep 40x24 pill tracks with 44x44 ::after hit areas and Stage 03 tiers stack cleanly."""
    playwright_sync = pytest.importorskip("playwright.sync_api")

    handler = functools.partial(_AuditStaticHandler, directory=str(DASHBOARD_DIR))
    server = _AuditThreadingServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"

    switch_probe_js = r"""
    (switchId) => {
      const btn = document.getElementById(switchId);
      if (!btn) return { missing: true };
      btn.scrollIntoView({ block: 'center', inline: 'nearest' });
      const rect = btn.getBoundingClientRect();
      const thumb = btn.querySelector('.switch-thumb');
      const thumbRect = thumb ? thumb.getBoundingClientRect() : null;
      const afterStyle = getComputedStyle(btn, '::after');
      const afterW = parseFloat(afterStyle.width) || 0;
      const afterH = parseFloat(afterStyle.height) || 0;
      const parentRect = btn.parentElement ? btn.parentElement.getBoundingClientRect() : null;
      const topHit = document.elementFromPoint(rect.left + rect.width / 2, rect.top - 8);
      return {
        missing: false,
        width: Number(rect.width.toFixed(1)),
        height: Number(rect.height.toFixed(1)),
        thumbWidth: thumbRect ? Number(thumbRect.width.toFixed(1)) : 0,
        thumbHeight: thumbRect ? Number(thumbRect.height.toFixed(1)) : 0,
        afterContent: afterStyle.content,
        afterPointerEvents: afterStyle.pointerEvents,
        afterWidth: Number(afterW.toFixed(1)),
        afterHeight: Number(afterH.toFixed(1)),
        parentHeight: parentRect ? Number(parentRect.height.toFixed(1)) : 0,
        topHitMatchesSwitch: topHit === btn || (topHit !== null && btn.contains(topHit)),
      };
    }
    """

    try:
        with playwright_sync.sync_playwright() as p:
            browser = p.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                mobile_ctx = browser.new_context(
                    viewport={"width": 390, "height": 844},
                    is_mobile=True,
                    has_touch=True,
                )
                page = mobile_ctx.new_page()

                # Stage 01: #planner-lock-switch pill geometry + shared baseline with label
                page.goto(base_url + "/stage_01_build_solution_planner_01b/code.html", wait_until="load")
                page.wait_for_timeout(200)
                s01_sw = page.evaluate(switch_probe_js, "planner-lock-switch")
                assert not s01_sw["missing"]
                assert s01_sw["width"] == 40.0 and s01_sw["height"] == 24.0, f"Stage 01 switch deformed: {s01_sw}"
                assert s01_sw["thumbWidth"] == 14.0 and s01_sw["thumbHeight"] == 14.0, f"Stage 01 thumb mismatch: {s01_sw}"
                assert s01_sw["afterWidth"] >= 44.0 and s01_sw["afterHeight"] >= 44.0, f"Stage 01 ::after hit area < 44x44: {s01_sw}"
                assert s01_sw["afterPointerEvents"] == "auto" and s01_sw["topHitMatchesSwitch"], f"Stage 01 ::after not clickable: {s01_sw}"
                assert s01_sw["parentHeight"] >= 44.0, f"Stage 01 switch row height < 44px: {s01_sw}"

                s01_alignment = page.evaluate(
                    r"""() => {
                      const sw = document.getElementById('planner-lock-switch');
                      const label = sw.parentElement.querySelector('span');
                      const sr = sw.getBoundingClientRect();
                      const lr = label.getBoundingClientRect();
                      return {
                        labelText: label.textContent.trim(),
                        centerDeltaY: Math.abs((sr.top + sr.height / 2) - (lr.top + lr.height / 2)),
                        labelLeftOfSwitch: lr.right <= sr.left + 1,
                      };
                    }"""
                )
                assert s01_alignment["labelText"] == "Pre-Work Lock Gate"
                assert s01_alignment["centerDeltaY"] <= 4.0, f"Stage 01 label and switch split across rows: {s01_alignment}"
                assert s01_alignment["labelLeftOfSwitch"], f"Stage 01 label not beside switch: {s01_alignment}"

                # Stage 03: Step 2 stacked 2x2 tier grid above PILOT-ZERO bar + #m1-pilot-zero pill geometry
                page.goto(base_url + "/stage_03_rev_invoicer_mode_1_mode_2/code.html", wait_until="load")
                page.wait_for_timeout(200)
                step2_btn = page.locator("#fd-s03-step2-btn")
                if step2_btn.is_visible() and step2_btn.get_attribute("aria-expanded") != "true":
                    step2_btn.click()
                    page.wait_for_timeout(150)

                s03_sw = page.evaluate(switch_probe_js, "m1-pilot-zero")
                assert not s03_sw["missing"]
                assert s03_sw["width"] == 40.0 and s03_sw["height"] == 24.0, f"Stage 03 switch deformed: {s03_sw}"
                assert s03_sw["thumbWidth"] == 14.0 and s03_sw["thumbHeight"] == 14.0, f"Stage 03 thumb mismatch: {s03_sw}"
                assert s03_sw["afterWidth"] >= 44.0 and s03_sw["afterHeight"] >= 44.0, f"Stage 03 ::after hit area < 44x44: {s03_sw}"
                assert s03_sw["afterPointerEvents"] == "auto" and s03_sw["topHitMatchesSwitch"], f"Stage 03 ::after not clickable: {s03_sw}"
                assert s03_sw["parentHeight"] >= 44.0, f"Stage 03 PILOT-ZERO row height < 44px: {s03_sw}"

                s03_layout = page.evaluate(
                    r"""() => {
                      const row = document.querySelector('#fd-s03-step2-body .fd-s03-tier-row');
                      const grid = row.children[0];
                      const pilotBar = row.children[1];
                      const gr = grid.getBoundingClientRect();
                      const pr = pilotBar.getBoundingClientRect();
                      const tiers = Array.from(grid.querySelectorAll('button.tier-btn')).map((btn) => {
                        const br = btn.getBoundingClientRect();
                        const lbl = btn.querySelector('span');
                        const lr = lbl.getBoundingClientRect();
                        return {
                          label: lbl.textContent.trim(),
                          scrollWidth: btn.scrollWidth,
                          clientWidth: btn.clientWidth,
                          labelOverflows: lr.right > br.right + 1,
                        };
                      });
                      return {
                        gridWidth: Number(gr.width.toFixed(1)),
                        pilotWidth: Number(pr.width.toFixed(1)),
                        stacked: gr.bottom <= pr.top + 1,
                        tiers,
                      };
                    }"""
                )
                assert s03_layout["stacked"], f"Stage 03 Step 2 should stack tier grid above PILOT-ZERO on mobile: {s03_layout}"
                assert abs(s03_layout["gridWidth"] - s03_layout["pilotWidth"]) <= 2.0, (
                    f"Stage 03 tier grid and PILOT-ZERO bar should span full width on mobile: {s03_layout}"
                )
                expected_labels = ["Full Value", "Partner (-25%)", "F&F Floor (-50%)", "Overhead"]
                assert [t["label"] for t in s03_layout["tiers"]] == expected_labels
                for tier in s03_layout["tiers"]:
                    assert tier["scrollWidth"] <= tier["clientWidth"] + 1 and not tier["labelOverflows"], (
                        f"Stage 03 tier label clipped at 390px: {tier}"
                    )

                # Stage 05: #freeze-toggle pill geometry
                page.goto(base_url + "/stage_05_self_improvement_architect/code.html", wait_until="load")
                page.wait_for_timeout(200)
                s05_sw = page.evaluate(switch_probe_js, "freeze-toggle")
                assert not s05_sw["missing"]
                assert s05_sw["width"] == 40.0 and s05_sw["height"] == 24.0, f"Stage 05 switch deformed: {s05_sw}"
                assert s05_sw["thumbWidth"] == 14.0 and s05_sw["thumbHeight"] == 14.0, f"Stage 05 thumb mismatch: {s05_sw}"
                assert s05_sw["afterWidth"] >= 44.0 and s05_sw["afterHeight"] >= 44.0, f"Stage 05 ::after hit area < 44x44: {s05_sw}"
                assert s05_sw["afterPointerEvents"] == "auto" and s05_sw["topHitMatchesSwitch"], f"Stage 05 ::after not clickable: {s05_sw}"
                assert s05_sw["parentHeight"] >= 44.0, f"Stage 05 switch row height < 44px: {s05_sw}"
                mobile_ctx.close()

                # Desktop (>= 640px): Stage 03 Step 2 stays side-by-side in a row
                desktop_page = browser.new_page(viewport={"width": 1440, "height": 900})
                desktop_page.goto(base_url + "/stage_03_rev_invoicer_mode_1_mode_2/code.html", wait_until="load")
                desktop_page.wait_for_timeout(200)
                desktop_layout = desktop_page.evaluate(
                    r"""() => {
                      const row = document.querySelector('#fd-s03-step2-body .fd-s03-tier-row');
                      const gr = row.children[0].getBoundingClientRect();
                      const pr = row.children[1].getBoundingClientRect();
                      const sw = document.getElementById('m1-pilot-zero').getBoundingClientRect();
                      return {
                        sideBySide: gr.right <= pr.left + 1 && gr.top < pr.bottom && pr.top < gr.bottom,
                        swWidth: Number(sw.width.toFixed(1)),
                        swHeight: Number(sw.height.toFixed(1)),
                      };
                    }"""
                )
                assert desktop_layout["sideBySide"], f"Desktop Stage 03 Step 2 should stay side-by-side: {desktop_layout}"
                assert desktop_layout["swWidth"] == 40.0 and desktop_layout["swHeight"] == 24.0, (
                    f"Desktop Stage 03 switch size changed: {desktop_layout}"
                )
                desktop_page.close()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
