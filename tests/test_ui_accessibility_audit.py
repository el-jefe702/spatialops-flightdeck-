from html.parser import HTMLParser
from pathlib import Path
import re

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
    assert "--tma-accent: var(--tg-theme-button-color, #0369A1);" in light_block.group(0)
    assert "--tma-border-strong: rgba(3, 105, 161, 0.55);" in light_block.group(0)
    assert "--tma-isolated-text: #86198F;" in light_block.group(0)
    assert "--tma-success: #15803D;" in light_block.group(0)
    assert "--tma-warn: #B45309;" in light_block.group(0)
    assert "--tma-danger: #B91C1C;" in light_block.group(0)
    assert "--fd-accent-cyan: var(--tma-accent);" in light_block.group(0)
    assert "color: var(--tma-isolated-text);" in iso_block.group(0)
    assert "#E879F9" not in iso_block.group(0)
    assert ".tma-skip-link:focus" in tma_css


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
    assert "--tma-accent: var(--tg-theme-button-color, #0369A1);" in tma_css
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
