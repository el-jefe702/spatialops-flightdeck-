// ============================================================================
// Commercial Print Pack — Template 02: Printable Client Workbook / SOP Field Manual
// Cover page, Table of Contents, structured modules with printable checklists,
// lined fill-in / notes boxes, callout boxes, numbered pages & running header/footer.
// Supports output_mode: "digital" | "print", page_size: "us-letter" | "a4".
// ============================================================================

#import "print_pack_helpers.typ": *

#let default_data = (
  output_mode: "digital",
  page_size: "us-letter",
  white_label: false,
  doc_code: "WB-SOP-01",
  rev: "v1.0",
  classification: "CLIENT WORKBOOK",
  edition: "2026 FIELD EDITION",
  title: "Operations & Deployment Field Workbook",
  subtitle: "Standard Operating Procedures, Pre-Flight Checklists & On-Site Sign-Off Manual",
  prepared_for: "Operations & Commissioning Team",
  cover_summary: "Use this structured manual to guide site intake, hardware commissioning, quality verification, and final client handoff. Designed for both digital annotation and physical three-ring binder or spiral-bound printing.",
  how_to_use: "Complete each module sequentially. Check off every verification gate box in ink or PDF annotation, record site measurements in the ruled field-notes section, and sign off each stage before proceeding.",
  modules: (
    (
      number: "01",
      title: "Site Readiness & Pre-Flight Inspection",
      duration: "20 MIN",
      objective: "Confirm physical access, power headroom, environmental clearances, and safety boundaries before staging hardware.",
      steps: (
        "Verify site access credentials, escort badge, and approved maintenance window",
        "Inspect power circuits, UPS load headroom, and grounding continuity",
        "Confirm rack/enclosure mounting envelope and thermal exhaust clearance",
        "Photograph pre-work baseline state and log serial numbers in notes below",
      ),
      callout_title: "SAFETY & ISOLATION GATE",
      callout_body: "Do not energize staging hardware until breaker labeling and UPS capacity are verified. Keep client network segments isolated during initial bench testing.",
      notes_title: "MODULE 01 · SITE MEASUREMENTS & SERIAL LOG",
      notes_lines: 5,
    ),
    (
      number: "02",
      title: "Assembly, Commissioning & Functional QA",
      duration: "45 MIN",
      objective: "Execute deterministic assembly, verify mechanical/electrical tolerances, and validate end-to-end telemetry.",
      steps: (
        "Validate BOM hardware count and inspect fasteners, gaskets, and cable harnesses",
        "Complete mechanical assembly to torque and clearance specifications",
        "Power on subsystem and run automated health check / link throughput test",
        "Capture final QA photo log and record SHA-256 verification digest",
      ),
      callout_title: "VERIFICATION TIP",
      callout_body: "If any functional test fails twice, halt commissioning, document the fault code below, and escalate via the dispatch runbook before modifying production cabling.",
      notes_title: "MODULE 02 · TEST READINGS & COMMISSIONING NOTES",
      notes_lines: 6,
    ),
  ),
  signoff: (
    heading: "Final Workbook Completion & Handoff Sign-Off",
    statement: "I certify that all checklists and verification gates documented in this workbook have been completed and inspected according to specification.",
    fields: ("Lead Technician / Operator", "Client Representative", "Completion Date & Time", "Site / Matter Reference"),
  ),
)

#let data = load_payload(default_data)
#let b = resolve_brand(data)
#let cfg = resolve_output_config(data, landscape: false)

#let doc_code = get_str(data, "doc_code", fallback: "WB-SOP-01")
#let rev = get_str(data, "rev", fallback: "v1.0")
#let classification = get_str(data, "classification", fallback: "CLIENT WORKBOOK")
#let modules = get_list(data, "modules")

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
          text(font: b.heading_font, size: 8pt, weight: "bold", fill: b.panel)[#get_str(data, "title")],
          text(font: b.mono_font, size: 6.8pt, fill: text_secondary)[#doc_code · #rev],
        )
      ]
    }
  },
  footer: context {
    if counter(page).get().first() > 1 {
      block(
        width: 100%,
        inset: (top: 5pt),
        stroke: (top: 0.75pt + b.rule),
      )[
        #grid(
          columns: (1fr, auto, auto),
          gutter: 10pt,
          align: (left + horizon, center + horizon, right + horizon),
          text(font: b.body_font, size: 7.2pt, weight: "semibold", fill: b.panel)[#b.name],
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
    }
  },
)

#set text(font: b.body_font, size: 9pt, fill: b.text, lang: "en")
#set par(leading: 0.60em, spacing: 0.8em)

// ============================ PAGE 1: COVER =================================

#block(
  width: 100%,
  fill: if cfg.is_print { surface_light } else { b.bg },
  radius: if cfg.is_print { 4pt } else { 8pt },
  inset: (x: 20pt, y: 22pt),
  stroke: if cfg.is_print {
    (top: 5pt + b.panel, bottom: 2pt + b.rule, rest: 0.7pt + border_subtle)
  } else {
    (bottom: 4pt + b.rule, rest: 0.8pt + b.panel)
  },
)[
  #let c_title = if cfg.is_print { b.panel } else { b.masthead_text }
  #let c_sub = if cfg.is_print { text_secondary } else { b.muted }
  #let c_label = if cfg.is_print { b.accent } else { b.rule }

  #grid(
    columns: (1fr, auto),
    align: (left + horizon, right + horizon),
    text(font: b.mono_font, size: 7.5pt, weight: "bold", fill: c_label, tracking: 0.10em)[#get_str(data, "edition", fallback: "FIELD EDITION")],
    text(font: b.mono_font, size: 7pt, fill: c_sub)[#doc_code · #rev · #upper(cfg.mode)],
  )
  #v(18pt)
  #if b.logo != "" [
    #box(
      width: 54pt,
      height: 54pt,
      radius: 5pt,
      fill: if cfg.is_print { b.panel } else { none },
      inset: if cfg.is_print { 4pt } else { 0pt },
      image(b.logo, width: 46pt, height: 46pt, fit: "contain"),
    )
    #v(12pt)
  ]
  #text(font: b.heading_font, size: 25pt, weight: "bold", fill: c_title)[#get_str(data, "title")]
  #v(6pt)
  #text(font: b.body_font, size: 11.5pt, fill: c_sub)[#get_str(data, "subtitle")]
  #v(16pt)
  #line(length: 100%, stroke: 0.6pt + if cfg.is_print { border_subtle } else { b.panel })
  #v(10pt)
  #text(font: b.mono_font, size: 7.5pt, weight: "bold", fill: c_title)[#b.name]
  #if b.tagline != "" [
    #linebreak()
    #text(font: b.mono_font, size: 6.5pt, fill: c_sub, tracking: 0.06em)[#b.tagline]
  ]
]

#v(14pt)
#pp_callout(b, "WORKBOOK SCOPE & PURPOSE", get_str(data, "cover_summary"))
#v(14pt)

// Printable Fill-in Cover Metadata Block
#block(
  width: 100%,
  fill: white,
  stroke: 0.8pt + border_subtle,
  radius: 4pt,
  inset: 14pt,
)[
  #text(font: b.mono_font, size: 7pt, weight: "bold", fill: b.panel, tracking: 0.06em)[FIELD COPY ASSIGNMENT & TRACKING]
  #v(8pt)
  #grid(
    columns: (1fr, 1fr),
    gutter: 14pt,
    ..("PREPARED FOR", "OPERATOR / OWNER", "SITE / LOCATION", "DATE ISSUED").enumerate().map(((idx, lbl)) => [
      #text(font: b.mono_font, size: 6.4pt, weight: "bold", fill: text_secondary)[#lbl]
      #v(4pt)
      #if idx == 0 [
        #text(font: b.body_font, size: 9pt, weight: "semibold", fill: b.text)[#get_str(data, "prepared_for")]
        #v(2pt)
      ] else [
        #v(13pt)
      ]
      #line(length: 100%, stroke: 0.6pt + rgb("#94A3B8"))
    ]),
  )
]

#v(1fr)
#align(center)[
  #text(font: b.mono_font, size: 7pt, fill: text_secondary)[#b.issuer · #classification · #doc_code #rev]
]

// ============================ PAGE 2: TABLE OF CONTENTS =====================
#pagebreak()

#pp_section_bar(b, "00", "Table of Contents & Field Instructions")
#pp_callout(b, "HOW TO USE THIS WORKBOOK", get_str(data, "how_to_use"))
#v(8pt)

#let toc_rows = modules.enumerate().map(((idx, m)) => (
  "MODULE " + get_str(m, "number", fallback: str(idx + 1)),
  get_str(m, "title"),
  get_str(m, "duration", fallback: "30 MIN"),
  "Page " + str(idx + 3),
))

#pp_table(
  b,
  cfg,
  columns: (72pt, 1fr, 66pt, 54pt),
  aligns: (left, left, center, right),
  headers: ("SECTION", "MODULE TITLE", "EST. TIME", "START"),
  rows: toc_rows,
)

#v(12pt)
#pp_section_bar(b, "LOG", "Quick Reference & Revision Tracking")
#ruled_notes_box(b, title: "PRE-SESSION NOTES, KEY CONTACTS & SITE ACCESS CODES", lines: 7, line_spacing: 20pt)

// ============================ MODULE PAGES ==================================

#for (idx, mod) in modules.enumerate() [
  #pagebreak()
  #let m_num = get_str(mod, "number", fallback: str(idx + 1))
  #let m_title = get_str(mod, "title")
  #let m_dur = get_str(mod, "duration")
  #let m_obj = get_str(mod, "objective")

  #block(
    width: 100%,
    fill: surface_light,
    stroke: (left: 4pt + b.panel, rest: 0.6pt + border_subtle),
    radius: (right: 4pt, left: 1pt),
    inset: (x: 11pt, y: 9pt),
    breakable: false,
  )[
    #grid(
      columns: (1fr, auto),
      align: (left + horizon, right + horizon),
      text(font: b.mono_font, size: 7pt, weight: "bold", fill: b.accent, tracking: 0.06em)[MODULE #m_num],
      if m_dur != "" {
        box(
          fill: white,
          stroke: 0.5pt + border_subtle,
          radius: 2.5pt,
          inset: (x: 6pt, y: 2pt),
          text(font: b.mono_font, size: 6.5pt, weight: "bold", fill: b.panel)[EST. #m_dur],
        )
      },
    )
    #v(2pt)
    #text(font: b.heading_font, size: 14pt, weight: "bold", fill: b.panel)[#m_title]
    #if m_obj != "" [
      #v(3pt)
      #text(font: b.body_font, size: 8.6pt, fill: text_secondary)[*Objective:* #m_obj]
    ]
  ]

  #v(8pt)
  #pp_section_bar(b, m_num + ".1", "Operational Checklist")

  #let steps = get_list(mod, "steps")
  #block(
    width: 100%,
    fill: white,
    stroke: 0.6pt + border_subtle,
    radius: 3.5pt,
    inset: (x: 10pt, y: 8pt),
  )[
    #stack(
      dir: ttb,
      spacing: 8pt,
      ..steps.enumerate().map(((s_idx, s)) => {
        let label = if type(s) == dictionary { get_str(s, "text") } else if s == none { "" } else { str(s) }
        let note = if type(s) == dictionary { get_str(s, "note") } else { "Step " + str(s_idx + 1) }
        checklist_item(b, label, note: note)
      }),
    )
  ]

  #let c_title = get_str(mod, "callout_title")
  #let c_body = get_str(mod, "callout_body")
  #if c_body != "" [
    #v(8pt)
    #pp_callout(b, c_title, c_body)
  ]

  #v(8pt)
  #pp_section_bar(b, m_num + ".2", "Fill-In Field Notes")
  #let _raw_nl = if type(mod) == dictionary { mod.at("notes_lines", default: none) } else { none }
  #let _notes_lines = if type(_raw_nl) == int { calc.max(0, _raw_nl) } else { 5 }
  #ruled_notes_box(
    b,
    title: get_str(mod, "notes_title", fallback: "FIELD NOTES & OBSERVATIONS"),
    lines: _notes_lines,
    line_spacing: 19pt,
  )

  #if idx == modules.len() - 1 [
    #let so = get_dict(data, "signoff")
    #v(10pt)
    #block(
      width: 100%,
      fill: surface_light,
      stroke: 0.7pt + b.panel,
      radius: 4pt,
      inset: 10pt,
      breakable: false,
    )[
      #text(font: b.heading_font, size: 10pt, weight: "bold", fill: b.panel)[#get_str(so, "heading", fallback: "Completion Sign-Off")]
      #v(3pt)
      #text(font: b.body_font, size: 8.2pt, fill: text_secondary)[#get_str(so, "statement")]
      #v(8pt)
      #let fields = get_list(so, "fields", fallback: ("Operator Signature", "Date"))
      #grid(
        columns: (1fr, 1fr),
        gutter: 12pt,
        ..fields.map(f => [
          #v(12pt)
          #line(length: 100%, stroke: 0.6pt + b.panel)
          #v(2pt)
          #text(font: b.mono_font, size: 6.4pt, fill: text_secondary)[#(if f == none { "" } else { str(f) })]
        ]),
      )
    ]
  ]
]
