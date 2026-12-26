// ============================================================================
// Commercial Print Pack — Template 04: Tri-Fold / Executive Overview Brochure
// - "print" mode: 2-page landscape tri-fold (Outside: Back / Flap / Front Cover;
//   Inside: 3-column spread) with 0.125in / 3mm bleed, trim marks & fold guides.
// - "digital" mode: Clean linear portrait reading layout for screen & download.
// ============================================================================

#import "print_pack_helpers.typ": *

#let default_data = (
  output_mode: "digital",
  page_size: "us-letter",
  white_label: false,
  doc_code: "BR-2026-01",
  rev: "v1.0",
  classification: "EXECUTIVE OVERVIEW",
  cover: (
    eyebrow: "COMMERCIAL CAPABILITIES",
    title: "Precision Systems & Turnkey Delivery",
    subtitle: "From scoping and parametric CAD to print-ready documentation and field deployment.",
    badge: "2026 EDITION",
  ),
  flap: (
    eyebrow: "WHY PARTNERS CHOOSE US",
    heading: "Built for Repeatability",
    quote: "Every project ships with deterministic documentation, verified cost breakdowns, and zero vendor lock-in.",
    highlights: (
      "72-hour standard production turnaround",
      "Strict client-isolated brand & data firewall",
      "SHA-256 verified digital & print masters",
      "Transparent fixed-scope tier pricing",
    ),
  ),
  back: (
    eyebrow: "CONTACT & DISPATCH",
    heading: "Start Your Next Project",
    address: "Operations Desk · Salt Lake City, UT",
    email: "ops@example.com",
    phone: "+1 (801) 555-0194",
    website: "https://operations.example.com",
    qr_url: "https://operations.example.com/start",
    hours: "Mon-Fri · 08:00 - 18:00 MT",
  ),
  inside_panels: (
    (
      num: "01",
      eyebrow: "THE CHALLENGE",
      title: "Eliminating Handoff Friction",
      body: "Fragmented vendors, inconsistent documentation, and uncontrolled revisions stall commercial launches. Teams waste days reconciling CAD files, BOMs, and print specs across disconnected tools.",
      bullets: (
        "No more mismatched spec sheets and pricing tables",
        "Eliminate print-shop rejection from missing bleed or fonts",
        "Prevent cross-client brand leaks in white-label engagements",
      ),
    ),
    (
      num: "02",
      eyebrow: "OUR PROCESS",
      title: "Four-Stage Verified Execution",
      body: "Our integrated pipeline converts raw project briefs into locked engineering specifications, fabricated hardware, and press-ready commercial collateral in a single traceable workflow.",
      bullets: (
        "Stage 01: Rapid discovery & locked requirements",
        "Stage 02: Parametric CAD, BOM & visual verification",
        "Stage 03: Dual digital + print deliverable compilation",
        "Stage 04: Field commissioning & archived SHA-256 audit",
      ),
    ),
    (
      num: "03",
      eyebrow: "PACKAGES & NEXT STEPS",
      title: "Flexible Commercial Tiers",
      body: "Engage us for standalone digital print packs, bespoke prototyping, or recurring white-label partner fulfillment tailored to your brand standards.",
      bullets: (
        "Starter Pack — $650: Digital datasheet + workbook suite",
        "Commercial Print Pack — $1,450: Full 4-template print + digital bundle",
        "Enterprise Partner — Custom: Dedicated white-label pipeline & SLA",
      ),
    ),
  ),
)

#let data = load_payload(default_data)
#let b = resolve_brand(data)
#let is_print_mode = lower(str(data.at("output_mode", default: "digital"))) == "print"
#let cfg = resolve_output_config(data, landscape: is_print_mode)

#let cover = data.at("cover", default: (:))
#let flap = data.at("flap", default: (:))
#let back = data.at("back", default: (:))
#let panels = data.at("inside_panels", default: ())
#let doc_code = str(data.at("doc_code", default: "BR-2026-01"))
#let rev = str(data.at("rev", default: "v1.0"))

// ============================================================================
// PRINT MODE: Landscape 2-Page Tri-Fold with Bleed, Crop Marks & Fold Guides
// ============================================================================
#if cfg.is_print [
  #let panel_w = cfg.trim_w / 3
  #let fold_xs = (panel_w, 2 * panel_w)
  #let pad_x = 0.34in
  #let pad_y = 0.42in

  #set page(
    width: cfg.page_w,
    height: cfg.page_h,
    margin: cfg.bleed,
    foreground: [
      #crop_marks_overlay(cfg)
      #fold_guides_overlay(cfg, fold_xs)
    ],
  )
  #set text(font: b.body_font, size: 8.6pt, fill: b.text, lang: "en")
  #set par(leading: 0.58em, spacing: 0.75em)

  // ---- PAGE 1 (OUTSIDE): [ Back Panel | Inside Flap | Front Cover ] ----
  #grid(
    columns: (1fr, 1fr, 1fr),
    rows: (cfg.trim_h,),
    gutter: 0pt,
    // Panel 1: BACK PANEL
    box(width: 100%, height: 100%, inset: (x: pad_x, y: pad_y), fill: white)[
      #text(font: b.mono_font, size: 6.5pt, weight: "bold", fill: b.accent, tracking: 0.08em)[#back.at("eyebrow", default: "CONTACT")]
      #v(4pt)
      #text(font: b.heading_font, size: 13pt, weight: "bold", fill: b.panel)[#back.at("heading", default: "")]
      #v(6pt)
      #line(length: 40pt, stroke: 2pt + b.rule)
      #v(10pt)
      #text(font: b.body_font, size: 8.5pt, weight: "semibold", fill: b.panel)[#b.name]
      #v(2pt)
      #text(font: b.body_font, size: 8pt, fill: text_secondary)[#back.at("address", default: "")]
      #v(8pt)
      #text(font: b.mono_font, size: 7.4pt, weight: "bold", fill: b.panel)[#back.at("email", default: "")]
      #linebreak()
      #text(font: b.mono_font, size: 7.4pt, fill: text_secondary)[#back.at("phone", default: "")]
      #linebreak()
      #text(font: b.mono_font, size: 7.2pt, fill: b.accent)[#back.at("website", default: "")]
      #v(6pt)
      #text(font: b.mono_font, size: 6.5pt, fill: text_secondary)[#back.at("hours", default: "")]
      #v(1fr)
      #align(center)[
        #qr_badge(str(back.at("qr_url", default: back.at("website", default: b.name))), size: 64pt, dark: b.panel, light: white)
        #v(5pt)
        #text(font: b.mono_font, size: 6.2pt, fill: text_secondary)[SCAN FOR DIGITAL EDITION]
      ]
      #v(10pt)
      #line(length: 100%, stroke: 0.5pt + border_subtle)
      #v(4pt)
      #text(font: b.mono_font, size: 6pt, fill: text_secondary)[#b.issuer · #doc_code #rev]
    ],
    // Panel 2: INSIDE FLAP
    box(width: 100%, height: 100%, inset: (x: pad_x, y: pad_y), fill: surface_light)[
      #text(font: b.mono_font, size: 6.5pt, weight: "bold", fill: b.accent, tracking: 0.08em)[#flap.at("eyebrow", default: "HIGHLIGHTS")]
      #v(4pt)
      #text(font: b.heading_font, size: 13pt, weight: "bold", fill: b.panel)[#flap.at("heading", default: "")]
      #v(8pt)
      #pp_callout(b, "CORE GUARANTEE", str(flap.at("quote", default: "")))
      #v(10pt)
      #for item in flap.at("highlights", default: ()) [
        #grid(
          columns: (12pt, 1fr),
          gutter: 4pt,
          text(font: b.mono_font, size: 8pt, weight: "bold", fill: b.accent)[+],
          text(font: b.body_font, size: 8.3pt, fill: b.text)[#item],
        )
        #v(6pt)
      ]
      #v(1fr)
      #block(
        width: 100%,
        fill: white,
        stroke: 0.6pt + border_subtle,
        radius: 3pt,
        inset: 8pt,
      )[
        #text(font: b.mono_font, size: 6.2pt, weight: "bold", fill: b.panel)[PRINT SPECIFICATION]
        #v(2pt)
        #text(font: b.mono_font, size: 6pt, fill: text_secondary)[Tri-fold landscape · 0.125 in bleed · Ink-safe surfaces]
      ]
    ],
    // Panel 3: FRONT COVER (Ink-safe high-contrast light cover with bold accent top)
    box(
      width: 100%,
      height: 100%,
      inset: (x: pad_x, y: pad_y),
      fill: white,
      stroke: (top: 6pt + b.panel),
    )[
      #grid(
        columns: (1fr, auto),
        align: (left + horizon, right + horizon),
        text(font: b.mono_font, size: 6.5pt, weight: "bold", fill: b.accent, tracking: 0.08em)[#cover.at("eyebrow", default: "")],
        box(
          fill: surface_tint,
          stroke: 0.5pt + border_subtle,
          radius: 2pt,
          inset: (x: 5pt, y: 2pt),
          text(font: b.mono_font, size: 6pt, weight: "bold", fill: b.panel)[#cover.at("badge", default: "")],
        ),
      )
      #v(24pt)
      #if b.logo != "" [
        #box(
          width: 48pt,
          height: 48pt,
          radius: 4pt,
          fill: b.panel,
          inset: 4pt,
          image(b.logo, width: 40pt, height: 40pt, fit: "contain"),
        )
        #v(14pt)
      ]
      #text(font: b.heading_font, size: 20pt, weight: "bold", fill: b.panel)[#cover.at("title", default: "")]
      #v(8pt)
      #line(length: 56pt, stroke: 2.5pt + b.rule)
      #v(10pt)
      #text(font: b.body_font, size: 9.5pt, fill: text_secondary)[#cover.at("subtitle", default: "")]
      #v(1fr)
      #block(
        width: 100%,
        fill: surface_light,
        stroke: (left: 3pt + b.rule, rest: 0.5pt + border_subtle),
        inset: 9pt,
      )[
        #text(font: b.heading_font, size: 10pt, weight: "bold", fill: b.panel)[#b.name]
        #if b.tagline != "" [
          #linebreak()
          #text(font: b.mono_font, size: 6pt, fill: text_secondary)[#b.tagline]
        ]
      ]
    ],
  )

  // ---- PAGE 2 (INSIDE): 3-Column Spread ----
  #pagebreak()
  #grid(
    columns: (1fr, 1fr, 1fr),
    rows: (cfg.trim_h,),
    gutter: 0pt,
    ..panels.enumerate().map(((idx, p)) => box(
      width: 100%,
      height: 100%,
      inset: (x: pad_x, y: pad_y),
      fill: if idx == 1 { surface_light } else { white },
    )[
      #text(font: b.mono_font, size: 7pt, weight: "bold", fill: b.accent, tracking: 0.08em)[#p.at("num", default: "") · #p.at("eyebrow", default: "")]
      #v(4pt)
      #text(font: b.heading_font, size: 13.5pt, weight: "bold", fill: b.panel)[#p.at("title", default: "")]
      #v(6pt)
      #line(length: 100%, stroke: 0.8pt + b.rule)
      #v(8pt)
      #text(font: b.body_font, size: 8.6pt, fill: b.text)[#p.at("body", default: "")]
      #v(10pt)
      #for item in p.at("bullets", default: ()) [
        #block(
          width: 100%,
          fill: if idx == 1 { white } else { surface_light },
          stroke: (left: 2.2pt + b.panel, rest: 0.45pt + border_subtle),
          radius: (right: 2.5pt),
          inset: (x: 7pt, y: 5.5pt),
        )[
          #text(font: b.body_font, size: 8pt, fill: b.text)[#item]
        ]
        #v(5pt)
      ]
      #v(1fr)
      #text(font: b.mono_font, size: 6pt, fill: text_secondary)[#b.name · INSIDE PANEL #p.at("num", default: "")]
    ]),
  )
] else [
  // ============================================================================
  // DIGITAL MODE: Clean Linear Portrait Reading Layout
  // ============================================================================
  #set page(
    width: cfg.page_w,
    height: cfg.page_h,
    margin: (top: cfg.margin_top, bottom: cfg.margin_bottom, left: cfg.margin_x, right: cfg.margin_x),
    header-ascent: 24%,
    footer-descent: 24%,
    header: context {
      if counter(page).get().first() > 1 {
        block(width: 100%, inset: (bottom: 4pt), stroke: (bottom: 0.75pt + b.rule))[
          #grid(
            columns: (1fr, auto),
            align: (left + horizon, right + horizon),
            text(font: b.heading_font, size: 8pt, weight: "bold", fill: b.panel)[#b.name],
            text(font: b.mono_font, size: 6.8pt, fill: text_secondary)[#doc_code · #rev · DIGITAL],
          )
        ]
      }
    },
    footer: context {
      block(width: 100%, inset: (top: 5pt), stroke: (top: 0.75pt + b.rule))[
        #grid(
          columns: (1fr, auto),
          align: (left + horizon, right + horizon),
          text(font: b.body_font, size: 7.2pt, weight: "semibold", fill: b.panel)[#b.issuer],
          text(font: b.mono_font, size: 7pt, fill: text_secondary)[Page #counter(page).display("1 of 1", both: true)],
        )
      ]
    },
  )
  #set text(font: b.body_font, size: 9pt, fill: b.text, lang: "en")
  #set par(leading: 0.60em, spacing: 0.8em)

  #pp_masthead(
    b,
    cfg,
    str(cover.at("eyebrow", default: "EXECUTIVE BROCHURE")),
    str(cover.at("title", default: "")),
    subtitle: str(cover.at("subtitle", default: "")),
    pills: (
      (k: "EDITION", v: str(cover.at("badge", default: "2026"))),
      (k: "DOC", v: doc_code),
      (k: "REV", v: rev),
    ),
  )

  #v(6pt)
  #pp_callout(b, str(flap.at("eyebrow", default: "HIGHLIGHTS")), str(flap.at("quote", default: "")))
  #v(6pt)

  #grid(
    columns: (1fr, 1fr),
    gutter: 8pt,
    ..flap.at("highlights", default: ()).map(item => block(
      width: 100%,
      fill: surface_light,
      stroke: (left: 2.5pt + b.rule, rest: 0.5pt + border_subtle),
      radius: (right: 3pt),
      inset: (x: 8pt, y: 6pt),
    )[
      #text(font: b.body_font, size: 8.4pt, weight: "medium", fill: b.panel)[#item]
    ]),
  )

  #for p in panels [
    #v(6pt)
    #pp_section_bar(b, str(p.at("num", default: "")), str(p.at("title", default: "")))
    #text(font: b.body_font, size: 8.8pt, fill: b.text)[#p.at("body", default: "")]
    #v(4pt)
    #for item in p.at("bullets", default: ()) [
      #grid(
        columns: (12pt, 1fr),
        gutter: 4pt,
        text(font: b.mono_font, size: 8pt, weight: "bold", fill: b.accent)[+],
        text(font: b.body_font, size: 8.5pt, fill: b.text)[#item],
      )
      #v(2.5pt)
    ]
  ]

  #v(10pt)
  #block(
    width: 100%,
    fill: b.bg,
    radius: 5pt,
    inset: 11pt,
    stroke: (top: 2.5pt + b.rule, rest: 0.6pt + b.panel),
    breakable: false,
  )[
    #grid(
      columns: (1fr, auto),
      gutter: 12pt,
      align: (left + horizon, right + horizon),
      [
        #text(font: b.mono_font, size: 6.5pt, weight: "bold", fill: b.rule, tracking: 0.08em)[#back.at("eyebrow", default: "CONTACT")]
        #v(2pt)
        #text(font: b.heading_font, size: 11.5pt, weight: "bold", fill: b.masthead_text)[#back.at("heading", default: "")]
        #v(3pt)
        #text(font: b.mono_font, size: 7.4pt, weight: "bold", fill: b.rule)[#back.at("email", default: "")]
        #text(font: b.mono_font, size: 7.2pt, fill: b.muted)[ · #back.at("phone", default: "")]
        #linebreak()
        #text(font: b.mono_font, size: 6.8pt, fill: b.muted)[#back.at("website", default: "") · #back.at("address", default: "")]
      ],
      qr_badge(str(back.at("qr_url", default: back.at("website", default: b.name))), size: 46pt, dark: b.panel, light: white),
    )
  ]
]
