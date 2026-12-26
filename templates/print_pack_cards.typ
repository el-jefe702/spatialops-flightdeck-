// ============================================================================
// Commercial Print Pack — Template 03: Business Card & Rack / Quick-Ref Card Sheet
// 8.5"x11" (or A4 / bleed-expanded) imposition grid with cut/crop marks.
// Configurable card_mode:
//   - "business_card"   : 3.5" x 2.0" (10-up: 2 cols x 5 rows)
//   - "rack_card"       : 4.0" x 9.0" (2-up:  2 cols x 1 row)
//   - "reference_card"  : 3.5" x 5.0" (4-up:  2 cols x 2 rows)
// Renders Front sheet (Page 1) + horizontally mirrored Back sheet (Page 2).
// ============================================================================

#import "print_pack_helpers.typ": *

#let default_data = (
  output_mode: "print",
  page_size: "us-letter",
  white_label: false,
  card_mode: "business_card",
  show_crop_marks: true,
  doc_code: "CRD-2026-01",
  person_name: "Jordan Mercer",
  person_title: "Principal Systems Engineer",
  department: "Field Operations & Fabrication",
  email: "j.mercer@example.com",
  phone: "+1 (801) 555-0148",
  website: "https://operations.example.com",
  location: "Salt Lake City, UT",
  qr_url: "https://operations.example.com/card/j-mercer",
  back_headline: "Deterministic Systems & Rapid Field Execution",
  back_subtext: "Scan to access technical specifications, service catalog, and direct dispatch intake.",
  back_bullets: (
    "Rapid prototyping & precision fabrication",
    "Client-isolated documentation & QA verification",
    "On-site commissioning & structured support",
  ),
  rack_headline: "Turnkey Technical Operations",
  rack_kpis: (
    (k: "SLA", v: "72 HR"),
    (k: "QA", v: "SHA-256"),
    (k: "SCOPE", v: "ISOLATED"),
  ),
)

#let data = load_payload(default_data)
#let b = resolve_brand(data)
#let cfg = resolve_output_config(data, landscape: false)
#let card_mode = lower(str(data.at("card_mode", default: "business_card")))

// Imposition geometry per card mode
#let imp = if card_mode == "rack_card" {
  (cols: 2, rows: 1, w: 4.0in, h: 9.0in, gap_x: 0.15in, gap_y: 0in, label: "RACK CARD · 4.0x9.0 IN · 2-UP")
} else if card_mode == "reference_card" {
  (cols: 2, rows: 2, w: 3.5in, h: 5.0in, gap_x: 0.25in, gap_y: 0.25in, label: "QUICK-REF CARD · 3.5x5.0 IN · 4-UP")
} else {
  (cols: 2, rows: 5, w: 3.5in, h: 2.0in, gap_x: 0.20in, gap_y: 0.12in, label: "BUSINESS CARD · 3.5x2.0 IN · 10-UP")
}

#let grid_w = imp.cols * imp.w + (imp.cols - 1) * imp.gap_x
#let grid_h = imp.rows * imp.h + (imp.rows - 1) * imp.gap_y
#let start_x = (cfg.page_w - grid_w) / 2
#let start_y = (cfg.page_h - grid_h) / 2

#let draw_cut_marks() = {
  if not cfg.show_crop_marks and cfg.is_print == false {
    return none
  }
  let tick = 8pt
  let off = 2.5pt
  let st = 0.4pt + rgb("#475569")
  [
    #for r in range(imp.rows) {
      let y0 = start_y + r * (imp.h + imp.gap_y)
      let y1 = y0 + imp.h
      for c in range(imp.cols) {
        let x0 = start_x + c * (imp.w + imp.gap_x)
        let x1 = x0 + imp.w
        // Top-left corner marks
        place(top + left, dx: x0 - off - tick, dy: y0, line(length: tick, stroke: st))
        place(top + left, dx: x0, dy: y0 - off - tick, line(length: tick, angle: 90deg, stroke: st))
        // Top-right corner marks
        place(top + left, dx: x1 + off, dy: y0, line(length: tick, stroke: st))
        place(top + left, dx: x1, dy: y0 - off - tick, line(length: tick, angle: 90deg, stroke: st))
        // Bottom-left corner marks
        place(top + left, dx: x0 - off - tick, dy: y1, line(length: tick, stroke: st))
        place(top + left, dx: x0, dy: y1 + off, line(length: tick, angle: 90deg, stroke: st))
        // Bottom-right corner marks
        place(top + left, dx: x1 + off, dy: y1, line(length: tick, stroke: st))
        place(top + left, dx: x1, dy: y1 + off, line(length: tick, angle: 90deg, stroke: st))
      }
    }
  ]
}

// ---- Card Face Renderers ---------------------------------------------------

#let render_business_front() = {
  let fill_bg = if cfg.is_print { white } else { b.bg }
  let primary_txt = if cfg.is_print { b.panel } else { b.masthead_text }
  let sub_txt = if cfg.is_print { text_secondary } else { b.muted }
  let acc_txt = if cfg.is_print { b.accent } else { b.rule }
  box(
    width: imp.w,
    height: imp.h,
    fill: fill_bg,
    stroke: if cfg.is_print { (top: 3pt + b.panel, rest: 0.35pt + border_subtle) } else { 0.5pt + b.panel },
    inset: (x: 11pt, y: 9pt),
    clip: true,
  )[
    #grid(
      columns: (1fr, auto),
      align: (left + top, right + top),
      [
        #text(font: b.heading_font, size: 10.5pt, weight: "bold", fill: primary_txt)[#b.name]
        #linebreak()
        #text(font: b.mono_font, size: 5.5pt, fill: acc_txt, tracking: 0.05em)[#data.at("department", default: "")]
      ],
      if b.logo != "" {
        box(
          width: 24pt,
          height: 24pt,
          radius: 3pt,
          fill: if cfg.is_print { b.panel } else { none },
          inset: if cfg.is_print { 2pt } else { 0pt },
          image(b.logo, width: 20pt, height: 20pt, fit: "contain"),
        )
      },
    )
    #v(1fr)
    #text(font: b.heading_font, size: 11.5pt, weight: "bold", fill: primary_txt)[#data.at("person_name", default: "")]
    #linebreak()
    #text(font: b.body_font, size: 7.5pt, weight: "medium", fill: sub_txt)[#data.at("person_title", default: "")]
    #v(5pt)
    #line(length: 100%, stroke: 0.6pt + if cfg.is_print { border_subtle } else { b.rule })
    #v(4pt)
    #grid(
      columns: (1fr, auto),
      align: (left + bottom, right + bottom),
      [
        #text(font: b.mono_font, size: 6.4pt, fill: primary_txt)[#data.at("email", default: "")]
        #linebreak()
        #text(font: b.mono_font, size: 6.4pt, fill: sub_txt)[#data.at("phone", default: "") · #data.at("location", default: "")]
      ],
      text(font: b.mono_font, size: 5.8pt, weight: "bold", fill: acc_txt)[#data.at("website", default: "").replace("https://", "")],
    )
  ]
}

#let render_business_back() = {
  box(
    width: imp.w,
    height: imp.h,
    fill: surface_light,
    stroke: (left: 3.5pt + b.rule, rest: 0.35pt + border_subtle),
    inset: (x: 11pt, y: 9pt),
    clip: true,
  )[
    #grid(
      columns: (1fr, auto),
      gutter: 8pt,
      align: (left + horizon, right + horizon),
      [
        #text(font: b.mono_font, size: 5.8pt, weight: "bold", fill: b.accent, tracking: 0.06em)[#upper(b.name)]
        #v(3pt)
        #text(font: b.heading_font, size: 9.2pt, weight: "bold", fill: b.panel)[#data.at("back_headline", default: "")]
        #v(4pt)
        #text(font: b.body_font, size: 6.8pt, fill: text_secondary)[#data.at("back_subtext", default: "")]
        #v(6pt)
        #text(font: b.mono_font, size: 6pt, weight: "bold", fill: b.panel)[#data.at("website", default: "")]
      ],
      qr_badge(str(data.at("qr_url", default: data.at("website", default: b.name))), size: 48pt, dark: b.panel, light: white),
    )
  ]
}

#let render_tall_front() = {
  let fill_hdr = if cfg.is_print { surface_light } else { b.bg }
  let hdr_txt = if cfg.is_print { b.panel } else { b.masthead_text }
  let hdr_sub = if cfg.is_print { text_secondary } else { b.muted }
  let is_rack = card_mode == "rack_card"
  box(
    width: imp.w,
    height: imp.h,
    fill: white,
    stroke: 0.45pt + border_subtle,
    clip: true,
  )[
    #block(
      width: 100%,
      fill: fill_hdr,
      inset: (x: 13pt, y: if is_rack { 16pt } else { 11pt }),
      stroke: (bottom: 2.5pt + b.rule),
    )[
      #text(font: b.mono_font, size: 6.4pt, weight: "bold", fill: if cfg.is_print { b.accent } else { b.rule }, tracking: 0.08em)[#upper(b.name)]
      #v(4pt)
      #text(font: b.heading_font, size: if is_rack { 16pt } else { 13pt }, weight: "bold", fill: hdr_txt)[#data.at("rack_headline", default: data.at("back_headline", default: ""))]
      #v(3pt)
      #text(font: b.body_font, size: 8pt, fill: hdr_sub)[#data.at("department", default: "")]
    ]
    #pad(x: 13pt, y: 10pt)[
      #let kpis = data.at("rack_kpis", default: ())
      #if kpis.len() > 0 [
        #grid(
          columns: (1fr,) * kpis.len(),
          gutter: 5pt,
          ..kpis.map(item => block(
            width: 100%,
            fill: surface_light,
            stroke: 0.5pt + border_subtle,
            radius: 2.5pt,
            inset: 5pt,
          )[
            #align(center)[
              #text(font: b.mono_font, size: 5.8pt, fill: text_secondary)[#item.at("k", default: "")]
              #linebreak()
              #text(font: b.heading_font, size: 9pt, weight: "bold", fill: b.panel)[#item.at("v", default: "")]
            ]
          ]),
        )
        #v(8pt)
      ]
      #text(font: b.body_font, size: 8.2pt, fill: b.text)[#data.at("back_subtext", default: "")]
      #v(8pt)
      #for item in data.at("back_bullets", default: ()) [
        #grid(
          columns: (10pt, 1fr),
          gutter: 4pt,
          text(font: b.mono_font, size: 8pt, weight: "bold", fill: b.accent)[+],
          text(font: b.body_font, size: 8pt, fill: b.text)[#item],
        )
        #v(4pt)
      ]
      #v(1fr)
      #line(length: 100%, stroke: 0.6pt + border_subtle)
      #v(6pt)
      #grid(
        columns: (1fr, auto),
        align: (left + horizon, right + horizon),
        [
          #text(font: b.heading_font, size: 9pt, weight: "bold", fill: b.panel)[#data.at("person_name", default: "")]
          #linebreak()
          #text(font: b.mono_font, size: 6.5pt, fill: text_secondary)[#data.at("email", default: "")]
          #linebreak()
          #text(font: b.mono_font, size: 6.5pt, fill: text_secondary)[#data.at("phone", default: "")]
        ],
        qr_badge(str(data.at("qr_url", default: b.name)), size: 42pt, dark: b.panel, light: white),
      )
    ]
  ]
}

#let render_tall_back() = {
  box(
    width: imp.w,
    height: imp.h,
    fill: surface_light,
    stroke: (top: 3.5pt + b.panel, rest: 0.45pt + border_subtle),
    inset: 14pt,
    clip: true,
  )[
    #text(font: b.mono_font, size: 6.5pt, weight: "bold", fill: b.accent, tracking: 0.08em)[QUICK REFERENCE & DISPATCH]
    #v(4pt)
    #text(font: b.heading_font, size: 12pt, weight: "bold", fill: b.panel)[#b.name]
    #v(4pt)
    #text(font: b.body_font, size: 8pt, fill: text_secondary)[#b.tagline]
    #v(10pt)
    #pp_callout(b, "DIRECT OPERATIONS DESK", str(data.at("email", default: "")) + " · " + str(data.at("phone", default: "")))
    #v(1fr)
    #align(center)[
      #qr_badge(str(data.at("qr_url", default: b.name)), size: 62pt, dark: b.panel, light: white)
      #v(6pt)
      #text(font: b.mono_font, size: 6.8pt, weight: "bold", fill: b.panel)[#data.at("website", default: "")]
      #linebreak()
      #text(font: b.mono_font, size: 6pt, fill: text_secondary)[#b.issuer]
    ]
  ]
}

#let render_front_card() = if card_mode == "business_card" { render_business_front() } else { render_tall_front() }
#let render_back_card() = if card_mode == "business_card" { render_business_back() } else { render_tall_back() }

#let render_sheet(side_label, card_fn) = {
  // Subtle sheet slug outside imposition grid
  place(
    top + center,
    dy: 6pt,
    text(font: b.mono_font, size: 6pt, fill: text_secondary)[
      #b.name · #imp.label · #side_label · #upper(cfg.mode) · #data.at("doc_code", default: "CRD-2026-01")
    ],
  )
  draw_cut_marks()
  for r in range(imp.rows) {
    let y0 = start_y + r * (imp.h + imp.gap_y)
    for c in range(imp.cols) {
      let x0 = start_x + c * (imp.w + imp.gap_x)
      place(top + left, dx: x0, dy: y0, card_fn())
    }
  }
}

#set page(
  width: cfg.page_w,
  height: cfg.page_h,
  margin: 0pt,
  foreground: crop_marks_overlay(cfg),
)
#set text(font: b.body_font, size: 8.5pt, fill: b.text, lang: "en")

// Page 1: Front Imposition Sheet
#render_sheet("SIDE A (FRONT)", render_front_card)

// Page 2: Back Imposition Sheet (duplex-aligned)
#pagebreak()
#render_sheet("SIDE B (BACK · DUPLEX ALIGNED)", render_back_card)
