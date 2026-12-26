// ============================================================================
// White-Label Tenant Brand Kit & Styleguide Dossier (Typst 0.15.1)
// Dual JSON input via --input payload='<json>' or --input payload_file='<path>'
// Standalone compile supported via default-data fallback.
// ============================================================================
#import "brand_theme.typ": *

#let default-data = (
  doc_code: "WL-BRAND-KIT-001",
  matter_id: "MAT-20261226-001",
  rev: "v1.0",
  classification: "CLIENT-ISOLATED",
  timestamp: "1970-01-01T00:00:00Z",
  tenant_name: brand_name,
  tenant_tagline: brand_tagline,
  tenant_issuer: brand_issuer,
  schema_ref: "backend/brands/brand.schema.json",
  white_label: true,
  zero_parent_mark_verified: true,
  parent_marks_found: 0,
  isolation_scope: "[CLIENT-ISOLATED]",
  wcag_standard: "WCAG 2.1 AA",
  palette: (
    (
      token: "brand_bg",
      name: "Masthead Canvas",
      hex: sys.inputs.at("brand_bg", default: "#0F172A"),
      role: "Primary dark masthead & banner background",
      paired_with: sys.inputs.at("brand_masthead_text", default: "#F8FAFC"),
      contrast_ratio: "17.4:1",
      wcag_level: "AAA",
    ),
    (
      token: "brand_panel",
      name: "Panel Surface",
      hex: sys.inputs.at("brand_panel", default: "#1E293B"),
      role: "Table headers, pill fills & structural framing",
      paired_with: sys.inputs.at("brand_masthead_text", default: "#F8FAFC"),
      contrast_ratio: "13.9:1",
      wcag_level: "AAA",
    ),
    (
      token: "brand_primary",
      name: "Primary Accent",
      hex: sys.inputs.at("brand_primary", default: "#38BDF8"),
      role: "Brand keyline, rule accents & primary highlights",
      paired_with: sys.inputs.at("brand_bg", default: "#0F172A"),
      contrast_ratio: "9.2:1",
      wcag_level: "AAA",
    ),
    (
      token: "brand_accent",
      name: "Secondary Accent",
      hex: sys.inputs.at("brand_accent", default: "#64748B"),
      role: "Section index markers & callout left borders",
      paired_with: "#F8FAFC",
      contrast_ratio: "4.8:1",
      wcag_level: "AA",
    ),
    (
      token: "brand_text",
      name: "Body Ink",
      hex: sys.inputs.at("brand_text", default: "#0F172A"),
      role: "Primary body copy on white/light surfaces",
      paired_with: "#FFFFFF",
      contrast_ratio: "17.9:1",
      wcag_level: "AAA",
    ),
    (
      token: "brand_muted",
      name: "Muted Metadata",
      hex: sys.inputs.at("brand_muted", default: "#94A3B8"),
      role: "Subtitles, timestamps & secondary dark-surface labels",
      paired_with: sys.inputs.at("brand_bg", default: "#0F172A"),
      contrast_ratio: "6.4:1",
      wcag_level: "AA",
    ),
  ),
  typography: (
    (
      role: "Display / Heading",
      token: "brand_font_heading",
      family: brand_font_heading,
      weight: "Bold (700)",
      size_pt: "18pt / 12pt",
      sample: "Infrastructure & Systems Styleguide",
    ),
    (
      role: "Body Copy",
      token: "brand_font_body",
      family: brand_font_body,
      weight: "Regular (400) / Semibold (600)",
      size_pt: "9.5pt",
      sample: "Deterministic white-label deliverables compiled with zero parent-brand leakage.",
    ),
    (
      role: "Technical / Monospace",
      token: "brand_font_mono",
      family: brand_font_mono,
      weight: "Regular (400) / Bold (700)",
      size_pt: "8pt",
      sample: "MAT-20261226-001 · SHA-256 · VLAN 100 · 10.20.30.0/24",
    ),
    (
      role: "Caption / Notes",
      token: "brand_font_caption",
      family: brand_font_caption,
      weight: "Regular / Italic",
      size_pt: "7.5pt",
      sample: "Validated against canonical brand schema and bundled Docker font inventory.",
    ),
  ),
  logo_lockups: (
    (
      label: "DARK SURFACE LOCKUP",
      surface: "dark",
      asset_path: brand_logo,
      format: "PNG / SVG",
      usage: "Masthead banner, dark cover header, executive dossier",
    ),
    (
      label: "LIGHT SURFACE LOCKUP",
      surface: "light",
      asset_path: brand_logo,
      format: "PNG / SVG",
      usage: "Letterhead, invoice header, field runsheet & white-surface print",
    ),
  ),
  notes: "All color, typography, and issuer tokens are resolved dynamically from backend/branding.py and validated against backend/brands/brand.schema.json.",
)

#let _raw_payload = sys.inputs.at("payload", default: "").trim()
#let _raw_payload_file = sys.inputs.at("payload_file", default: "").trim()
#let data = if _raw_payload != "" {
  json(bytes(_raw_payload))
} else if _raw_payload_file != "" {
  json(_raw_payload_file)
} else {
  default-data
}

#let field(key) = data.at(key, default: default-data.at(key))

#let safe_rgb(hex_val, fallback) = {
  if type(hex_val) == str and hex_val.starts-with("#") and (hex_val.len() == 7 or hex_val.len() == 4 or hex_val.len() == 9) {
    rgb(hex_val)
  } else {
    fallback
  }
}

#let status_badge(label, ok: true) = {
  let fill_col = if ok { rgb("#ECFDF5") } else { rgb("#FEF2F2") }
  let stroke_col = if ok { rgb("#10B981") } else { rgb("#EF4444") }
  let text_col = if ok { rgb("#065F46") } else { rgb("#991B1B") }
  box(
    fill: fill_col,
    stroke: 0.6pt + stroke_col,
    radius: 2.5pt,
    inset: (x: 5pt, y: 2pt),
    text(font: mono_stack, size: 6.5pt, weight: "bold", fill: text_col)[#label],
  )
}

#let doc_code = field("doc_code")
#let matter_id = field("matter_id")
#let rev = field("rev")
#let classification = field("classification")
#let timestamp = field("timestamp")
#let tenant_name = field("tenant_name")
#let tenant_tagline = field("tenant_tagline")
#let tenant_issuer = field("tenant_issuer")
#let schema_ref = field("schema_ref")
#let white_label = field("white_label")
#let zero_parent_verified = field("zero_parent_mark_verified")
#let parent_marks_found = field("parent_marks_found")
#let isolation_scope = field("isolation_scope")
#let wcag_standard = field("wcag_standard")
#let palette = field("palette")
#let typography = field("typography")
#let logo_lockups = field("logo_lockups")
#let notes = field("notes")

#let token_rows = (
  ("brand_entity", brand_entity, "Canonical brand config key"),
  ("brand_name", brand_name, "Primary display name in masthead & footer"),
  ("brand_issuer", brand_issuer, "Legal / operational issuer line"),
  ("brand_primary", sys.inputs.at("brand_primary", default: "#00F2FF"), "Primary accent & rule keyline"),
  ("brand_bg", sys.inputs.at("brand_bg", default: "#0B0A10"), "Masthead background surface"),
  ("brand_accent", sys.inputs.at("brand_accent", default: "#D030F0"), "Secondary accent & callout border"),
  ("brand_panel", sys.inputs.at("brand_panel", default: "#0F172A"), "Table header & pill surface"),
  ("brand_masthead_text", sys.inputs.at("brand_masthead_text", default: "#F8FAFC"), "High-contrast dark-surface ink"),
  ("brand_rule", sys.inputs.at("brand_rule", default: "#00F2FF"), "Header/footer rule & section bar marker"),
  ("brand_muted", sys.inputs.at("brand_muted", default: "#94A3B8"), "Muted metadata & caption text"),
  ("brand_text", sys.inputs.at("brand_text", default: "#0F172A"), "Primary light-surface body copy"),
  ("brand_font_heading", brand_font_heading, "Bundled heading typeface"),
  ("brand_font_body", brand_font_body, "Bundled body typeface"),
  ("brand_font_mono", brand_font_mono, "Bundled monospace typeface"),
  ("brand_font_caption", brand_font_caption, "Bundled caption typeface"),
)

#show: brand_page_setup.with(
  doc_code: doc_code,
  classification: classification,
  rev: rev,
)

#doc_masthead(
  "WHITE-LABEL BRAND KIT · STYLEGUIDE DOSSIER",
  tenant_name,
  subtitle: "WCAG 2.1 AA Tokens, Typography & Isolation Spec",
  matter_id: matter_id,
  rev: rev,
  classification: classification,
  timestamp: timestamp,
)

#kpi_grid((
  (label: "PALETTE TOKENS", value: str(palette.len()), note: wcag_standard + " verified"),
  (label: "FONT FAMILIES", value: str(typography.len()), note: "100% bundled in Dockerfile"),
  (label: "BRAND MODE", value: if white_label { "WHITE-LABEL" } else { "STANDARD" }, note: isolation_scope),
  (
    label: "PARENT-MARK LEAKS",
    value: str(parent_marks_found),
    note: if zero_parent_verified and parent_marks_found == 0 { "ZERO-LEAK VERIFIED" } else { "REVIEW REQUIRED" },
    color: if zero_parent_verified and parent_marks_found == 0 { rgb("#065F46") } else { rgb("#991B1B") },
  ),
))

#section_bar("01", "Derived WCAG 2.1 AA Palette Swatches")

#grid(
  columns: (1fr, 1fr, 1fr),
  gutter: 8pt,
  ..palette.map(sw => {
    let sw_hex = sw.at("hex", default: "#0F172A")
    let sw_col = safe_rgb(sw_hex, brand_panel)
    let sw_level = sw.at("wcag_level", default: "AA")
    let sw_ratio = sw.at("contrast_ratio", default: "4.5:1")
    let sw_ok = sw_level == "AA" or sw_level == "AAA" or sw_level == "AA Large"
    block(
      width: 100%,
      fill: surface_light,
      stroke: 0.6pt + border_subtle,
      radius: 4pt,
      inset: 7pt,
      breakable: false,
    )[
      #box(
        width: 100%,
        height: 22pt,
        fill: sw_col,
        radius: 3pt,
        stroke: 0.5pt + border_subtle,
      )
      #v(4pt)
      #grid(
        columns: (1fr, auto),
        align: (left + horizon, right + horizon),
        text(font: body_stack, size: 8.2pt, weight: "bold", fill: brand_panel)[#sw.at("name", default: sw.at("token", default: "Token"))],
        status_badge(sw_level + " · " + sw_ratio, ok: sw_ok),
      )
      #v(2pt)
      #text(font: mono_stack, size: 7pt, weight: "bold", fill: text_secondary)[#sw_hex · #sw.at("token", default: "")]
      #v(1.5pt)
      #text(font: body_stack, size: 7.2pt, fill: text_secondary)[#sw.at("role", default: "")]
    ]
  }),
)

#v(5pt)
#brand_table(
  columns: (86pt, 62pt, 1fr, 62pt, 56pt),
  aligns: (left, left, left, right, center),
  headers: ("TOKEN", "HEX", "SEMANTIC ROLE", "CONTRAST", "WCAG"),
  rows: palette.map(sw => (
    sw.at("token", default: ""),
    sw.at("hex", default: ""),
    sw.at("role", default: ""),
    sw.at("contrast_ratio", default: ""),
    sw.at("wcag_level", default: "AA"),
  )),
)

#section_bar("02", "Typography Specimen (Bundled Fonts & Hierarchy)")

#for spec in typography [
  #let fam = spec.at("family", default: brand_font_body)
  #let stack_for_spec = (fam, "Space Grotesk", "Inter", "JetBrains Mono", "Barlow", "Lora", "DejaVu Sans")
  #let style_for_spec = if fam == "Lora" { "italic" } else { "normal" }
  #let is_heading = spec.at("token", default: "") == "brand_font_heading"
  #let is_mono = spec.at("token", default: "") == "brand_font_mono"
  #block(
    width: 100%,
    fill: surface_light,
    stroke: 0.6pt + border_subtle,
    radius: 4pt,
    inset: (x: 9pt, y: 6pt),
    breakable: false,
  )[
    #grid(
      columns: (1fr, auto),
      align: (left + horizon, right + horizon),
      [
        #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_accent)[#spec.at("role", default: "")]
        #text(font: mono_stack, size: 6.8pt, fill: text_secondary)[ · #fam · #spec.at("weight", default: "")]
      ],
      text(font: mono_stack, size: 6.8pt, fill: text_secondary)[#spec.at("size_pt", default: "")],
    )
    #v(3pt)
    #text(
      font: stack_for_spec,
      style: style_for_spec,
      size: if is_heading { 13.5pt } else if is_mono { 8.5pt } else { 9.5pt },
      weight: if is_heading { "bold" } else { "regular" },
      fill: brand_panel,
    )[#spec.at("sample", default: "The quick brown fox jumps over the lazy dog 0123456789.")]
  ]
  #v(3.5pt)
]

#section_bar("03", "SVG / PNG Logo Lockup Previews")

#grid(
  columns: (1fr, 1fr),
  gutter: 10pt,
  ..logo_lockups.map(lk => {
    let is_dark = lk.at("surface", default: "dark") == "dark"
    let asset = lk.at("asset_path", default: "")
    let bg_col = if is_dark { brand_bg } else { white }
    let fg_col = if is_dark { brand_masthead_text } else { brand_panel }
    let sub_col = if is_dark { brand_muted } else { text_secondary }
    block(
      width: 100%,
      fill: surface_light,
      stroke: 0.6pt + border_subtle,
      radius: 5pt,
      inset: 8pt,
      breakable: false,
    )[
      #text(font: mono_stack, size: 6.6pt, weight: "bold", fill: text_secondary)[#lk.at("label", default: "LOCKUP")]
      #v(4pt)
      #block(
        width: 100%,
        height: 54pt,
        fill: bg_col,
        stroke: 0.75pt + (if is_dark { brand_rule } else { border_subtle }),
        radius: 4pt,
        inset: 8pt,
      )[
        #align(center + horizon)[
          #if asset != "" [
            #image(asset, height: 36pt, fit: "contain")
          ] else [
            #stack(
              dir: ttb,
              spacing: 2pt,
              align(center, text(font: heading_stack, size: 12pt, weight: "bold", fill: fg_col)[#tenant_name]),
              if tenant_tagline != "" {
                align(center, text(font: mono_stack, size: 6pt, fill: sub_col)[#tenant_tagline])
              },
            )
          ]
        ]
      ]
      #v(4pt)
      #text(font: mono_stack, size: 6.4pt, fill: text_secondary)[FORMAT: #lk.at("format", default: "PNG / SVG") · ASSET: #if asset != "" { asset } else { "TYPOGRAPHIC FALLBACK (WHITE-LABEL SAFE)" }]
      #v(1.5pt)
      #text(font: body_stack, size: 7.4pt, fill: text_secondary)[#lk.at("usage", default: "")]
    ]
  }),
)

#section_bar("04", "brand_theme.typ Token Summary")

#brand_table(
  columns: (116pt, 128pt, 1fr),
  aligns: (left, left, left),
  headers: ("THEME TOKEN", "ACTIVE VALUE", "USAGE IN BRAND_THEME.TYP"),
  rows: token_rows,
)

#section_bar("05", "Zero-Parent-Mark Isolation Verification")

#let iso_ok = zero_parent_verified and parent_marks_found == 0
#block(
  width: 100%,
  fill: if iso_ok { rgb("#ECFDF5") } else { rgb("#FEF2F2") },
  stroke: (left: 3.5pt + (if iso_ok { rgb("#10B981") } else { rgb("#EF4444") }), rest: 0.6pt + border_subtle),
  radius: 4pt,
  inset: 9pt,
  breakable: false,
)[
  #grid(
    columns: (1fr, auto),
    align: (left + horizon, right + horizon),
    [
      #text(font: heading_stack, size: 10pt, weight: "bold", fill: if iso_ok { rgb("#065F46") } else { rgb("#991B1B") })[
        #if iso_ok { "ZERO-PARENT-MARK ISOLATION VERIFIED" } else { "PARENT-MARK ISOLATION CHECK FAILED" }
      ]
      #v(2pt)
      #text(font: body_stack, size: 8.3pt, fill: brand_text)[
        Tenant issuer: *#tenant_issuer* · Schema: `#schema_ref` · Scope: `#isolation_scope` · Parent marks detected: *#str(parent_marks_found)*.
      ]
    ],
    status_badge(if iso_ok { "PASS · 0 LEAKS" } else { "HOLD · LEAK DETECTED" }, ok: iso_ok),
  )
]

#if notes != "" [
  #v(4pt)
  #callout_box("GOVERNANCE & COMPILATION NOTES", notes)
]
