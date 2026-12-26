// ============================================================================
// Commercial Print Pack — Template 01: 2-Page Product / Service Spec & Sell Sheet
// Supports output_mode: "digital" | "print", page_size: "us-letter" | "a4",
// show_crop_marks, dual sys.inputs (payload / payload_file), and white-label isolation.
// ============================================================================

#import "print_pack_helpers.typ": *

#let default_data = (
  output_mode: "digital",
  page_size: "us-letter",
  white_label: false,
  doc_code: "DS-2026-01",
  rev: "v1.0",
  classification: "COMMERCIAL RELEASE",
  doc_label: "PRODUCT & SERVICE DATASHEET",
  title: "Modular Field Telemetry & Fabrication Suite",
  subtitle: "Deterministic hardware, CAD-ready enclosures, and rapid on-site deployment",
  sku: "SKU-MOD-400",
  release_date: "2026-Q4",
  executive_summary: "Engineered for commercial operations requiring repeatable turnaround, tight dimensional tolerances, and verifiable QA documentation. Available as standalone digital deliverables or turnkey fabricated hardware packages.",
  kpis: (
    (label: "TURNAROUND", value: "72 HRS", note: "Standard production SLA"),
    (label: "TOLERANCE", value: "+/- 0.15mm", note: "Verified metrology gate"),
    (label: "UPTIME SLA", value: "99.9%", note: "Managed field telemetry"),
    (label: "ISOLATION", value: "100%", note: "Dedicated tenant silo"),
  ),
  value_props: (
    (
      tag: "01 · DETERMINISTIC BUILD",
      title: "Zero-Drift Production Pipeline",
      body: "Every deliverable is version-locked with SHA-256 verification sidecars, parametric CAD source files, and standardized assembly documentation.",
    ),
    (
      tag: "02 · PRINT & DIGITAL READY",
      title: "Dual-Format Commercial Delivery",
      body: "Includes screen-optimized interactive PDFs alongside press-ready CMYK-safe layouts with 0.125 in bleed and trim registration marks.",
    ),
    (
      tag: "03 · MULTI-TENANT ISOLATION",
      title: "Strict White-Label Compliance",
      body: "Client-isolated branding, typography, and asset directories ensure partner dispatches carry zero upstream vendor marks.",
    ),
    (
      tag: "04 · FIELD VERIFIED",
      title: "Rapid Site Commissioning",
      body: "Pre-labeled hardware kits, port maps, and step-by-step SOP checklists eliminate on-site guesswork during cutover windows.",
    ),
  ),
  specs_headers: ("PARAMETER", "STANDARD TIER", "PRO TIER", "ENTERPRISE TIER"),
  specs_rows: (
    ("Enclosure & Stock", "PETG / 3mm Acrylic", "ASA / CNC Aluminum", "Custom Alloy + Anodize"),
    ("Dimensional Tolerance", "+/- 0.25 mm", "+/- 0.15 mm", "+/- 0.05 mm CMM"),
    ("Documentation Pack", "Digital Spec + BOM", "Digital + Print Pack", "Full White-Label Suite"),
    ("Verification Sidecar", "SHA-256 Manifest", "SHA-256 + Photo QA", "Audit Certificate + SLA"),
    ("Lead Time", "5 Business Days", "72 Hours Priority", "24-48 Hours Dedicated"),
    ("Support Window", "Business Hours", "Extended 12x6", "24x7 Field Dispatch"),
  ),
  pricing: (
    headline: "Commercial Licensing & Turnkey Pricing",
    sku_badge: "SKU-MOD-400-PRO",
    price: "$1,450",
    unit: "per deployment kit",
    details: "Includes full digital master package, print-ready production PDFs, parametric source files, and 90-day revision support. Volume discounts available for 5+ units.",
    bullets: (
      "No recurring per-seat royalties for printed materials",
      "Optional rush 48-hour fabrication and overnight courier",
      "White-label tenant kit included at no extra charge on Pro & Enterprise",
    ),
  ),
  compliance_note: "All deliverables undergo automated pre-flight QA, deterministic hash verification, and strict client data isolation prior to release.",
  cta: (
    heading: "Ready to Deploy or Request a Custom Sample Pack?",
    subtext: "Scan the verification code or contact our operations desk with the SKU reference above for same-day scoping.",
    url: "https://operations.example.com/datasheet/sku-mod-400",
    email: "ops@example.com",
    phone: "+1 (801) 555-0194",
    location: "Salt Lake City, UT · Nationwide Dispatch",
  ),
)

#let data = load_payload(default_data)
#let b = resolve_brand(data)
#let cfg = resolve_output_config(data, landscape: false)

#let doc_code = str(data.at("doc_code", default: "DS-2026-01"))
#let rev = str(data.at("rev", default: "v1.0"))
#let classification = str(data.at("classification", default: "COMMERCIAL RELEASE"))

#set page(
  width: cfg.page_w,
  height: cfg.page_h,
  margin: (top: cfg.margin_top, bottom: cfg.margin_bottom, left: cfg.margin_x, right: cfg.margin_x),
  header-ascent: 24%,
  footer-descent: 24%,
  foreground: crop_marks_overlay(cfg),
  header: context {
    if counter(page).get().first() > 1 {
      block(
        width: 100%,
        inset: (bottom: 4pt),
        stroke: (bottom: 0.75pt + b.rule),
      )[
        #grid(
          columns: (1fr, auto),
          align: (left + horizon, right + horizon),
          text(font: b.heading_font, size: 8pt, weight: "bold", fill: b.panel)[#b.name],
          text(font: b.mono_font, size: 6.8pt, fill: text_secondary)[#doc_code · #rev · #upper(cfg.mode)],
        )
      ]
    }
  },
  footer: context {
    block(
      width: 100%,
      inset: (top: 5pt),
      stroke: (top: 0.75pt + b.rule),
    )[
      #grid(
        columns: (1fr, auto, auto),
        gutter: 10pt,
        align: (left + horizon, center + horizon, right + horizon),
        text(font: b.body_font, size: 7.2pt, weight: "semibold", fill: b.panel)[#b.issuer],
        box(
          fill: surface_tint,
          stroke: 0.5pt + border_subtle,
          radius: 2pt,
          inset: (x: 5pt, y: 1.8pt),
          text(font: b.mono_font, size: 6.2pt, weight: "bold", fill: b.panel)[#classification],
        ),
        text(font: b.mono_font, size: 7pt, fill: text_secondary)[Page #counter(page).display("1 of 1", both: true)],
      )
    ]
  },
)

#set text(font: b.body_font, size: 9pt, fill: b.text, lang: "en")
#set par(leading: 0.60em, spacing: 0.8em)

// ============================ PAGE 1 ========================================

#pp_masthead(
  b,
  cfg,
  str(data.at("doc_label", default: "PRODUCT & SERVICE DATASHEET")),
  str(data.at("title", default: "")),
  subtitle: str(data.at("subtitle", default: "")),
  pills: (
    (k: "SKU", v: str(data.at("sku", default: ""))),
    (k: "DOC", v: doc_code),
    (k: "REV", v: rev),
    (k: "RELEASE", v: str(data.at("release_date", default: ""))),
  ),
)

#v(6pt)
#pp_callout(b, "EXECUTIVE OVERVIEW", str(data.at("executive_summary", default: "")))
#v(6pt)

// KPI Grid
#let kpis = data.at("kpis", default: ())
#if kpis.len() > 0 [
  #grid(
    columns: (1fr,) * calc.min(4, kpis.len()),
    gutter: 8pt,
    ..kpis.map(k => block(
      width: 100%,
      fill: surface_light,
      radius: 3.5pt,
      inset: (x: 9pt, y: 8pt),
      stroke: (top: 2.4pt + if cfg.is_print { b.panel } else { b.rule }, rest: 0.6pt + border_subtle),
      breakable: false,
    )[
      #text(font: b.mono_font, size: 6.2pt, weight: "bold", fill: text_secondary, tracking: 0.05em)[#k.at("label", default: "")]
      #v(2.5pt)
      #text(font: b.heading_font, size: 13pt, weight: "bold", fill: b.panel)[#k.at("value", default: "")]
      #if str(k.at("note", default: "")) != "" [
        #v(1.5pt)
        #text(font: b.caption_font, style: b.caption_style, size: 7pt, fill: text_secondary)[#k.at("note", default: "")]
      ]
    ]),
  )
  #v(6pt)
]

#pp_section_bar(b, "01", "Key Value Propositions & Operational Highlights")

#let props = data.at("value_props", default: ())
#grid(
  columns: (1fr, 1fr),
  gutter: 9pt,
  ..props.map(p => block(
    width: 100%,
    fill: white,
    radius: 4pt,
    inset: (x: 10pt, y: 9pt),
    stroke: (left: 2.8pt + b.accent, rest: 0.6pt + border_subtle),
    breakable: false,
  )[
    #text(font: b.mono_font, size: 6.4pt, weight: "bold", fill: b.accent, tracking: 0.05em)[#p.at("tag", default: "")]
    #v(2.5pt)
    #text(font: b.heading_font, size: 10pt, weight: "bold", fill: b.panel)[#p.at("title", default: "")]
    #v(3pt)
    #text(font: b.body_font, size: 8.4pt, fill: b.text)[#p.at("body", default: "")]
  ]),
)

// ============================ PAGE 2 ========================================
#pagebreak()

#pp_section_bar(b, "02", "Technical Specifications & Tier Comparison")

#let s_headers = data.at("specs_headers", default: ())
#let s_rows = data.at("specs_rows", default: ())
#if s_headers.len() > 0 [
  #let col_spec = (1.15fr,) + (1fr,) * (s_headers.len() - 1)
  #pp_table(
    b,
    cfg,
    columns: col_spec,
    headers: s_headers,
    rows: s_rows,
  )
]

#v(8pt)
#pp_section_bar(b, "03", "Pricing, SKU & Commercial Licensing")

#let pr = data.at("pricing", default: (:))
#block(
  width: 100%,
  fill: if cfg.is_print { surface_light } else { surface_tint },
  radius: 4.5pt,
  inset: 12pt,
  stroke: (left: 4pt + b.panel, rest: 0.7pt + border_subtle),
  breakable: false,
)[
  #grid(
    columns: (1fr, auto),
    gutter: 12pt,
    align: (left + top, right + top),
    [
      #text(font: b.mono_font, size: 6.8pt, weight: "bold", fill: b.accent, tracking: 0.06em)[#pr.at("sku_badge", default: "")]
      #v(2pt)
      #text(font: b.heading_font, size: 11.5pt, weight: "bold", fill: b.panel)[#pr.at("headline", default: "")]
      #v(4pt)
      #text(font: b.body_font, size: 8.5pt, fill: b.text)[#pr.at("details", default: "")]
    ],
    block(
      fill: white,
      stroke: 0.8pt + b.panel,
      radius: 4pt,
      inset: (x: 12pt, y: 8pt),
    )[
      #align(center)[
        #text(font: b.heading_font, size: 18pt, weight: "bold", fill: b.panel)[#pr.at("price", default: "")]
        #linebreak()
        #text(font: b.mono_font, size: 6.4pt, fill: text_secondary)[#pr.at("unit", default: "")]
      ]
    ],
  )
  #let p_bullets = pr.at("bullets", default: ())
  #if p_bullets.len() > 0 [
    #v(6pt)
    #line(length: 100%, stroke: 0.5pt + border_subtle)
    #v(5pt)
    #grid(
      columns: (1fr,) * calc.min(3, p_bullets.len()),
      gutter: 8pt,
      ..p_bullets.map(item => [
        #text(font: b.mono_font, size: 7.5pt, weight: "bold", fill: b.accent)[+]
        #h(3pt)
        #text(font: b.body_font, size: 8pt, fill: b.text)[#item]
      ]),
    )
  ]
]

#v(7pt)
#pp_callout(b, "QUALITY ASSURANCE & ISOLATION", str(data.at("compliance_note", default: "")))

#v(1fr)

// QR / CTA Contact Footer Block
#let cta = data.at("cta", default: (:))
#block(
  width: 100%,
  fill: if cfg.is_print { surface_light } else { b.bg },
  radius: if cfg.is_print { 3.5pt } else { 5pt },
  inset: 11pt,
  stroke: if cfg.is_print {
    (top: 2.5pt + b.panel, rest: 0.6pt + border_subtle)
  } else {
    (top: 2.5pt + b.rule, rest: 0.6pt + b.panel)
  },
  breakable: false,
)[
  #let cta_title_col = if cfg.is_print { b.panel } else { b.masthead_text }
  #let cta_sub_col = if cfg.is_print { text_secondary } else { b.muted }
  #let cta_accent_col = if cfg.is_print { b.panel } else { b.rule }
  #grid(
    columns: (1fr, auto),
    gutter: 12pt,
    align: (left + horizon, right + horizon),
    [
      #text(font: b.heading_font, size: 11pt, weight: "bold", fill: cta_title_col)[#cta.at("heading", default: "")]
      #v(2.5pt)
      #text(font: b.body_font, size: 8.2pt, fill: cta_sub_col)[#cta.at("subtext", default: "")]
      #v(5pt)
      #text(font: b.mono_font, size: 7.2pt, weight: "bold", fill: cta_accent_col)[#cta.at("email", default: "")]
      #text(font: b.mono_font, size: 7pt, fill: cta_sub_col)[ · #cta.at("phone", default: "")]
      #linebreak()
      #text(font: b.mono_font, size: 6.6pt, fill: cta_sub_col)[#cta.at("url", default: "") · #cta.at("location", default: "")]
    ],
    qr_badge(
      str(cta.at("url", default: b.name)),
      size: 46pt,
      dark: b.panel,
      light: white,
    ),
  )
]
