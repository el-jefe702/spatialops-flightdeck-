// ============================================================================
// Commercial Print Pack — Shared Typst 0.15.1 Helpers
// Dual output_mode ("digital" | "print"), bleed/trim/crop marks, fold guides,
// ink-safe print surfaces, dual sys.inputs JSON loader, and strict white-label
// brand isolation. Reuses templates/brand_theme.typ tokens & bundled fonts.
// ============================================================================

#import "brand_theme.typ": (
  brand_entity,
  brand_name,
  brand_tagline,
  brand_issuer,
  brand_primary,
  brand_bg,
  brand_accent,
  brand_panel,
  brand_masthead_text,
  brand_rule,
  brand_muted,
  brand_text,
  brand_logo,
  brand_font_heading,
  brand_font_body,
  brand_font_mono,
  brand_font_caption,
  border_subtle,
  surface_light,
  surface_tint,
  text_secondary,
  get_str,
  get_dict,
  get_list,
  merge_dicts,
  load_payload,
  parse_color,
)

// Bundled Dockerfile font stacks only (zero missing-font warnings)
#let pp_heading_font = (brand_font_heading, "Space Grotesk", "Inter", "DejaVu Sans")
#let pp_body_font = (brand_font_body, "Inter", "DejaVu Sans")
#let pp_mono_font = (brand_font_mono, "JetBrains Mono", "DejaVu Sans Mono")
#let pp_caption_font = (brand_font_caption, "Inter", "DejaVu Sans")
#let pp_caption_style = if brand_font_caption == "Lora" { "italic" } else { "normal" }

// ---- Strict White-Label Brand Resolution -----------------------------------

#let _contains_parent_mark(s) = {
  if s == none { return false }
  let l = lower(str(s))
  (
    l.contains("spatialops") or l.contains("slcreations")
    or l.contains("defiant fungi") or l.contains("defiant_fungi") or l.contains("defiant-fungi")
    or l.contains("flightdeck") or l.contains("flight deck") or l.contains("fieldit")
  )
}

#let resolve_brand(data) = {
  let is_wl = (
    (type(data) == dictionary and data.at("white_label", default: false) == true)
    or brand_entity == "it_whitelabel"
  )

  let raw_name = brand_name
  let raw_tagline = brand_tagline
  let raw_issuer = brand_issuer
  let raw_logo = brand_logo

  let safe_name = if is_wl and _contains_parent_mark(raw_name) { "IT Field Services" } else { raw_name }
  let safe_tagline = if is_wl and _contains_parent_mark(raw_tagline) {
    "ON-SITE INFRASTRUCTURE · TECHNICAL DISPATCH OPERATIONS"
  } else {
    raw_tagline
  }
  let safe_issuer = if is_wl and _contains_parent_mark(raw_issuer) {
    safe_name + " · Technical Operations"
  } else {
    raw_issuer
  }
  let safe_logo = if is_wl and _contains_parent_mark(raw_logo) { "" } else { raw_logo }

  (
    white_label: is_wl,
    entity: if is_wl { "it_whitelabel" } else { brand_entity },
    name: safe_name,
    tagline: safe_tagline,
    issuer: safe_issuer,
    logo: safe_logo,
    primary: brand_primary,
    bg: brand_bg,
    accent: brand_accent,
    panel: brand_panel,
    masthead_text: brand_masthead_text,
    rule: brand_rule,
    muted: brand_muted,
    text: brand_text,
    heading_font: (brand_font_heading, "Space Grotesk", "Inter", "DejaVu Sans"),
    body_font: (brand_font_body, "Inter", "DejaVu Sans"),
    mono_font: (brand_font_mono, "JetBrains Mono", "DejaVu Sans Mono"),
    caption_font: (brand_font_caption, "Inter", "DejaVu Sans"),
    caption_style: if brand_font_caption == "Lora" { "italic" } else { "normal" },
  )
}

// ---- Page Geometry & Output Mode ("digital" vs "print") --------------------

#let resolve_output_config(data, landscape: false) = {
  let mode = lower(get_str(data, "output_mode", fallback: "digital"))
  let is_print = mode == "print"
  let page_size = lower(get_str(data, "page_size", fallback: "us-letter"))
  let is_a4 = page_size == "a4"

  let base_w = if is_a4 { 210mm } else { 8.5in }
  let base_h = if is_a4 { 297mm } else { 11in }
  let trim_w = if landscape { base_h } else { base_w }
  let trim_h = if landscape { base_w } else { base_h }
  let bleed = if is_print {
    if is_a4 { 3mm } else { 0.125in }
  } else {
    0pt
  }
  let page_w = trim_w + 2 * bleed
  let page_h = trim_h + 2 * bleed
  let raw_crop = if type(data) == dictionary { data.at("show_crop_marks", default: none) } else { none }
  let show_crop = (if raw_crop == none { is_print } else { raw_crop == true }) and is_print

  // Safe zone >= 0.5in inside trim in print mode; crisp digital margins otherwise
  let safe_x = if is_print { bleed + 0.55in } else { 0.58in }
  let safe_top = if is_print { bleed + 0.56in } else { 0.54in }
  let safe_bottom = if is_print { bleed + 0.60in } else { 0.58in }

  (
    mode: if is_print { "print" } else { "digital" },
    is_print: is_print,
    page_size: if is_a4 { "a4" } else { "us-letter" },
    trim_w: trim_w,
    trim_h: trim_h,
    bleed: bleed,
    page_w: page_w,
    page_h: page_h,
    show_crop_marks: show_crop,
    margin_x: safe_x,
    margin_top: safe_top,
    margin_bottom: safe_bottom,
  )
}

// ---- Print Crop / Trim Marks & Tri-Fold Guide Overlays ---------------------

#let crop_marks_overlay(cfg) = {
  if not cfg.show_crop_marks or cfg.bleed == 0pt {
    return none
  }
  let b = cfg.bleed
  let mark_stroke = 0.45pt + rgb("#1E293B")
  let mark_len = b - 1.5pt
  // Draw corner trim marks strictly inside the bleed margin
  [
    // Top-left
    #place(top + left, dx: 0pt, dy: b, line(length: mark_len, stroke: mark_stroke))
    #place(top + left, dx: b, dy: 0pt, line(length: mark_len, angle: 90deg, stroke: mark_stroke))
    // Top-right
    #place(top + right, dx: 0pt, dy: b, line(length: mark_len, stroke: mark_stroke))
    #place(top + right, dx: -b, dy: 0pt, line(length: mark_len, angle: 90deg, stroke: mark_stroke))
    // Bottom-left
    #place(bottom + left, dx: 0pt, dy: -b, line(length: mark_len, stroke: mark_stroke))
    #place(bottom + left, dx: b, dy: 0pt, line(length: mark_len, angle: 90deg, stroke: mark_stroke))
    // Bottom-right
    #place(bottom + right, dx: 0pt, dy: -b, line(length: mark_len, stroke: mark_stroke))
    #place(bottom + right, dx: -b, dy: 0pt, line(length: mark_len, angle: 90deg, stroke: mark_stroke))
  ]
}

#let fold_guides_overlay(cfg, fold_xs) = {
  if not cfg.is_print {
    return none
  }
  let b = cfg.bleed
  let tick_len = if b > 2pt { b - 1pt } else { 6pt }
  let tick_stroke = 0.5pt + rgb("#64748B")
  let dash_stroke = (paint: rgb("#CBD5E1"), thickness: 0.45pt, dash: "dashed")
  [
    #for fx in fold_xs {
      // Top & bottom fold ticks in bleed area
      place(top + left, dx: b + fx, dy: 0pt, line(length: tick_len, angle: 90deg, stroke: tick_stroke))
      place(bottom + left, dx: b + fx, dy: 0pt, line(length: tick_len, angle: 90deg, stroke: tick_stroke))
      // Subtle dashed guide line inside trim
      place(top + left, dx: b + fx, dy: b + 8pt, line(length: cfg.trim_h - 16pt, angle: 90deg, stroke: dash_stroke))
    }
  ]
}

// ---- Ink-Safe Surface & Component Helpers ----------------------------------

#let pp_page_setup(
  brand,
  cfg,
  header_left: none,
  header_right: "",
  footer_left: none,
  classification: "",
  show_footer_on_first_page: true,
  body,
) = {
  let resolved_header_left = if header_left == none { brand.name } else { header_left }
  let resolved_footer_left = if footer_left == none { brand.issuer } else { footer_left }
  let has_classification = classification != none and classification != ""

  set page(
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
          stroke: (bottom: 0.75pt + brand.rule),
        )[
          #grid(
            columns: (1fr, auto),
            align: (left + horizon, right + horizon),
            text(font: brand.heading_font, size: 8pt, weight: "bold", fill: brand.panel)[#resolved_header_left],
            text(font: brand.mono_font, size: 6.8pt, fill: text_secondary)[#header_right],
          )
        ]
      }
    },
    footer: context {
      if show_footer_on_first_page or counter(page).get().first() > 1 {
        block(
          width: 100%,
          inset: (top: 5pt),
          stroke: (top: 0.75pt + brand.rule),
        )[
          #if has_classification {
            grid(
              columns: (1fr, auto, auto),
              gutter: 10pt,
              align: (left + horizon, center + horizon, right + horizon),
              text(font: brand.body_font, size: 7.2pt, weight: "semibold", fill: brand.panel)[#resolved_footer_left],
              box(
                fill: surface_tint,
                stroke: 0.5pt + border_subtle,
                radius: 2pt,
                inset: (x: 5pt, y: 1.8pt),
                text(font: brand.mono_font, size: 6.2pt, weight: "bold", fill: brand.panel)[#classification],
              ),
              text(font: brand.mono_font, size: 7pt, fill: text_secondary)[Page #counter(page).display("1 of 1", both: true)],
            )
          } else {
            grid(
              columns: (1fr, auto),
              align: (left + horizon, right + horizon),
              text(font: brand.body_font, size: 7.2pt, weight: "semibold", fill: brand.panel)[#resolved_footer_left],
              text(font: brand.mono_font, size: 7pt, fill: text_secondary)[Page #counter(page).display("1 of 1", both: true)],
            )
          }
        ]
      }
    },
  )

  set text(font: brand.body_font, size: 9pt, fill: brand.text, lang: "en")
  set par(leading: 0.60em, spacing: 0.8em)
  body
}

#let pp_masthead(
  brand,
  cfg,
  doc_label,
  title,
  subtitle: "",
  pills: (),
) = {
  let is_print = cfg.is_print
  let fill_bg = if is_print { surface_light } else { brand.bg }
  let title_col = if is_print { brand.panel } else { brand.masthead_text }
  let sub_col = if is_print { text_secondary } else { brand.muted }
  let label_col = if is_print { brand.panel } else { brand.rule }
  let pill_bg = if is_print { white } else { brand.panel }
  let pill_key_col = if is_print { text_secondary } else { brand.muted }
  let pill_val_col = if is_print { brand.panel } else { brand.masthead_text }
  let pill_stroke = if is_print { 0.6pt + border_subtle } else { 0.6pt + brand.rule }

  block(
    width: 100%,
    fill: fill_bg,
    radius: if is_print { 3pt } else { 6pt },
    inset: (x: 13pt, y: 11pt),
    stroke: if is_print {
      (top: 3.5pt + brand.panel, bottom: 1.2pt + brand.rule, rest: 0.6pt + border_subtle)
    } else {
      (bottom: 3pt + brand.rule, rest: 0.75pt + brand.panel)
    },
    breakable: false,
  )[
    #grid(
      columns: if brand.logo != "" { (48pt, 1fr) } else { (1fr,) },
      gutter: 12pt,
      align: horizon,
      ..if brand.logo != "" {
        (
          box(
            width: 46pt,
            height: 46pt,
            clip: true,
            radius: 4pt,
            fill: if is_print { brand.panel } else { none },
            inset: if is_print { 3pt } else { 0pt },
            image(brand.logo, width: 40pt, height: 40pt, fit: "contain"),
          ),
        )
      } else { () },
      [
        #grid(
          columns: (1fr, auto),
          align: (left + horizon, right + horizon),
          text(font: brand.mono_font, size: 7pt, weight: "bold", fill: label_col, tracking: 0.08em)[#doc_label],
          text(font: brand.mono_font, size: 6.5pt, fill: sub_col)[#upper(cfg.mode) EDITION],
        )
        #v(2.5pt)
        #text(font: brand.heading_font, size: 17.5pt, weight: "bold", fill: title_col)[#title]
        #if subtitle != "" [
          #v(2pt)
          #text(font: brand.body_font, size: 9.5pt, fill: sub_col)[#subtitle]
        ]
        #v(3pt)
        #text(font: brand.mono_font, size: 6.4pt, fill: sub_col, tracking: 0.05em)[#brand.name #if brand.tagline != "" [ · #brand.tagline]]
      ],
    )
    #if pills.len() > 0 [
      #v(7pt)
      #line(length: 100%, stroke: 0.5pt + if is_print { border_subtle } else { brand.panel })
      #v(5pt)
      #stack(
        dir: ltr,
        spacing: 6pt,
        ..pills.map(p => box(
          fill: pill_bg,
          stroke: pill_stroke,
          radius: 2.5pt,
          inset: (x: 6pt, y: 2.5pt),
        )[
          #text(font: brand.mono_font, size: 5.8pt, fill: pill_key_col)[#get_str(p, "k")]
          #text(font: brand.mono_font, size: 6.5pt, weight: "bold", fill: pill_val_col)[ #get_str(p, "v")]
        ]),
      )
    ]
  ]
}

#let pp_section_bar(brand, num, heading_text) = {
  v(6pt)
  block(width: 100%, breakable: false, sticky: true)[
    #grid(
      columns: (3.5pt, 1fr),
      gutter: 8pt,
      align: horizon,
      box(width: 3.5pt, height: 13pt, fill: brand.rule, radius: 1.5pt),
      [
        #text(font: brand.mono_font, size: 7.8pt, weight: "bold", fill: brand.accent)[#num]
        #h(5pt)
        #text(font: brand.heading_font, size: 11.5pt, weight: "bold", fill: brand.panel)[#heading_text]
      ],
    )
    #v(2.5pt)
    #line(length: 100%, stroke: 0.6pt + border_subtle)
  ]
  v(3pt)
}

#let pp_table(brand, cfg, columns: (), aligns: (), headers: (), rows: (), total_row_idx: -1) = {
  let is_print = cfg.is_print
  let col_align = if aligns.len() > 0 { aligns } else { (left,) * columns.len() }
  let hdr_fill = if is_print { surface_tint } else { brand.panel }
  let hdr_text = if is_print { brand.panel } else { brand.masthead_text }
  table(
    columns: columns,
    align: col_align,
    stroke: (x, y) => (
      bottom: if y == 0 { 1.2pt + if is_print { brand.panel } else { brand.rule } } else { 0.5pt + border_subtle },
      top: if y == 0 or (total_row_idx >= 0 and y == total_row_idx + 1) { 0.9pt + brand.panel } else { none },
      left: none,
      right: none,
    ),
    inset: (x: 6.5pt, y: 4.5pt),
    fill: (x, y) => {
      if y == 0 { hdr_fill }
      else if total_row_idx >= 0 and y == total_row_idx + 1 { surface_tint }
      else if calc.rem(y, 2) == 0 { surface_light }
      else { white }
    },
    table.header(
      ..headers.map(h => text(font: brand.mono_font, size: 6.8pt, weight: "bold", fill: hdr_text)[#h]),
    ),
    ..rows.enumerate().map(((r_idx, r)) => {
      let is_total = total_row_idx >= 0 and r_idx == total_row_idx
      r.map(cell => text(
        font: brand.body_font,
        size: if is_total { 8.8pt } else { 8.2pt },
        weight: if is_total { "bold" } else { "regular" },
        fill: if is_total { brand.panel } else { brand.text },
      )[#cell])
    }).flatten(),
  )
}

#let pp_callout(brand, title, body_content) = {
  block(
    width: 100%,
    fill: surface_light,
    stroke: (left: 3pt + brand.accent, rest: 0.5pt + border_subtle),
    radius: (right: 3.5pt, left: 1pt),
    inset: (x: 9pt, y: 6.5pt),
    breakable: true,
  )[
    #if title != "" [
      #text(font: brand.mono_font, size: 6.8pt, weight: "bold", fill: brand.accent, tracking: 0.05em)[#title]
      #v(2pt)
    ]
    #text(font: brand.body_font, size: 8.6pt, fill: brand.text)[#body_content]
  ]
}

// ---- Deterministic Vector QR-Style Badge -----------------------------------

#let qr_badge(data_str, size: 44pt, dark: rgb("#0F172A"), light: white) = {
  let n = 13
  let cell = size / n
  let safe_str = if data_str == none { "" } else { str(data_str) }
  let raw = bytes(if safe_str.len() > 0 { safe_str } else { "qr-empty" })
  let rlen = raw.len()
  let is_finder(r, c) = {
    let in_tl = r < 5 and c < 5
    let in_tr = r < 5 and c >= n - 5
    let in_bl = r >= n - 5 and c < 5
    if in_tl or in_tr or in_bl {
      let lr = if r >= n - 5 { r - (n - 5) } else { r }
      let lc = if c >= n - 5 { c - (n - 5) } else { c }
      let on_outer = lr == 0 or lr == 4 or lc == 0 or lc == 4
      let on_inner = lr == 2 and lc == 2
      return (true, on_outer or on_inner)
    }
    (false, false)
  }
  box(
    width: size + 6pt,
    height: size + 6pt,
    fill: light,
    stroke: 0.6pt + border_subtle,
    radius: 2.5pt,
    inset: 3pt,
  )[
    #grid(
      columns: (cell,) * n,
      rows: (cell,) * n,
      gutter: 0pt,
      ..range(n).map(r => range(n).map(c => {
        let (f_hit, f_on) = is_finder(r, c)
        let on = if f_hit {
          f_on
        } else if (r == 5 and c < 6) or (c == 5 and r < 6) or (r == 5 and c >= n - 6) or (c == n - 6 and r < 6) or (r == n - 6 and c < 6) or (c == 5 and r >= n - 6) {
          false
        } else {
          let idx = calc.rem(r * 17 + c * 31 + 7, rlen)
          let b = raw.at(idx)
          calc.rem(b + r * 3 + c * 5, 2) == 0
        }
        rect(width: cell, height: cell, fill: if on { dark } else { light }, stroke: none)
      })).flatten(),
    )
  ]
}

// ---- Printable Workbook Helpers (Checkboxes & Ruled Notes) -----------------

#let checklist_item(brand, label_text, note: "") = {
  grid(
    columns: (14pt, 1fr),
    gutter: 6pt,
    align: (left + top, left + top),
    box(width: 10pt, height: 10pt, stroke: 0.9pt + brand.panel, radius: 1.5pt, fill: white),
    [
      #text(font: brand.body_font, size: 8.8pt, weight: "medium", fill: brand.text)[#label_text]
      #if note != "" [
        #h(4pt)
        #text(font: brand.mono_font, size: 7pt, fill: text_secondary)[(#note)]
      ]
    ],
  )
}

#let ruled_notes_box(brand, title: "FIELD NOTES & OBSERVATIONS", lines: 5, line_spacing: 18pt) = {
  block(
    width: 100%,
    fill: white,
    stroke: 0.7pt + border_subtle,
    radius: 3.5pt,
    inset: (x: 10pt, y: 8pt),
    breakable: false,
  )[
    #text(font: brand.mono_font, size: 6.6pt, weight: "bold", fill: text_secondary, tracking: 0.06em)[#title]
    #v(4pt)
    #for i in range(lines) {
      v(line_spacing - 1pt)
      line(length: 100%, stroke: 0.45pt + rgb("#CBD5E1"))
    }
  ]
}
