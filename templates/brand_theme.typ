// ============================================================================
// Flight Deck — Multi-Avenue & White-Label Brand Theme (Typst 0.15+)
// Reads all colors, typography, and logos from --input flags (backend/branding.py)
// Standalone defaults are strictly white-label neutral (zero parent marks).
// ============================================================================

#let brand_entity = sys.inputs.at("brand_entity", default: "it_whitelabel")
#let brand_name = sys.inputs.at("brand_name", default: "White-Label Operations")
#let brand_tagline = sys.inputs.at("brand_tagline", default: "OPERATIONAL DELIVERY · VERIFIED DOCUMENTATION")
#let brand_issuer = sys.inputs.at("brand_issuer", default: brand_name)
#let brand_primary = rgb(sys.inputs.at("brand_primary", default: "#38BDF8"))
#let brand_bg = rgb(sys.inputs.at("brand_bg", default: "#0F172A"))
#let brand_accent = rgb(sys.inputs.at("brand_accent", default: "#64748B"))
#let brand_panel = rgb(sys.inputs.at("brand_panel", default: "#1E293B"))
#let brand_masthead_text = rgb(sys.inputs.at("brand_masthead_text", default: "#F8FAFC"))
#let brand_rule = rgb(sys.inputs.at("brand_rule", default: "#38BDF8"))
#let brand_muted = rgb(sys.inputs.at("brand_muted", default: "#94A3B8"))
#let brand_text = rgb(sys.inputs.at("brand_text", default: "#0F172A"))
#let brand_logo = sys.inputs.at("brand_logo", default: "")
#let brand_font_heading = sys.inputs.at("brand_font_heading", default: "Inter")
#let brand_font_body = sys.inputs.at("brand_font_body", default: "Inter")
#let brand_font_mono = sys.inputs.at("brand_font_mono", default: "JetBrains Mono")
#let brand_font_caption = sys.inputs.at("brand_font_caption", default: "Inter")

#let heading_stack = (brand_font_heading, "Space Grotesk", "Inter", "DejaVu Sans", "Libertinus Serif")
#let body_stack = (brand_font_body, "Inter", "DejaVu Sans", "Libertinus Serif")
#let mono_stack = (brand_font_mono, "JetBrains Mono", "DejaVu Sans Mono")
#let caption_stack = (brand_font_caption, "Inter", "DejaVu Sans", "Libertinus Serif")
#let caption_style = if brand_font_caption == "Lora" { "italic" } else { "normal" }

#let border_subtle = rgb("#CBD5E1")
#let surface_light = rgb("#F8FAFC")
#let surface_tint = rgb("#F1F5F9")
#let text_secondary = rgb("#475569")

// Shared none-safe JSON value extractors (handles missing/null JSON fields)
#let get_str(dict, key, fallback: "") = {
  if type(dict) != dictionary {
    return fallback
  }
  let val = dict.at(key, default: none)
  if val == none {
    fallback
  } else {
    str(val).trim()
  }
}

#let get_dict(dict, key, fallback: (:)) = {
  if type(dict) != dictionary {
    return fallback
  }
  let val = dict.at(key, default: none)
  if type(val) == dictionary {
    val
  } else {
    fallback
  }
}

#let get_list(dict, key, fallback: ()) = {
  if type(dict) != dictionary {
    return fallback
  }
  let val = dict.at(key, default: none)
  if val == none {
    fallback
  } else if type(val) == array {
    val
  } else if type(val) == str {
    let trimmed = val.trim()
    if trimmed == "" { () } else { (trimmed,) }
  } else {
    (str(val),)
  }
}

#let brand_page_setup(doc_code: "", classification: "CLIENT-ISOLATED", rev: "v1.1", body) = {
  set page(
    paper: "us-letter",
    margin: (top: 0.56in, bottom: 0.64in, left: 0.62in, right: 0.62in),
    header-ascent: 28%,
    footer-descent: 28%,
    header: context {
      if counter(page).get().first() > 1 {
        block(
          width: 100%,
          inset: (bottom: 5pt),
          stroke: (bottom: 0.75pt + brand_rule),
        )[
          #grid(
            columns: (1fr, auto),
            align: (left + horizon, right + horizon),
            text(font: heading_stack, size: 8pt, weight: "bold", fill: brand_panel)[#brand_name],
            text(font: mono_stack, size: 7pt, fill: text_secondary)[#doc_code #h(6pt)·#h(6pt) #rev],
          )
        ]
      }
    },
    footer: context {
      block(
        width: 100%,
        inset: (top: 6pt),
        stroke: (top: 0.75pt + brand_rule),
      )[
        #grid(
          columns: (1fr, auto, auto),
          gutter: 10pt,
          align: (left + horizon, center + horizon, right + horizon),
          [
            #text(font: body_stack, size: 7.5pt, weight: "semibold", fill: brand_panel)[#brand_name]
            #text(font: mono_stack, size: 6.8pt, fill: text_secondary)[ #h(4pt)·#h(4pt) #doc_code]
          ],
          box(
            fill: surface_tint,
            stroke: 0.5pt + border_subtle,
            radius: 2pt,
            inset: (x: 5pt, y: 2pt),
            text(font: mono_stack, size: 6.5pt, weight: "bold", fill: brand_panel)[#classification],
          ),
          text(font: mono_stack, size: 7.2pt, fill: text_secondary)[
            Page #counter(page).display("1 of 1", both: true)
          ],
        )
      ]
    },
  )

  set text(font: body_stack, size: 9.5pt, fill: brand_text, lang: "en")
  set par(leading: 0.62em, spacing: 0.9em)
  show raw: set text(font: mono_stack, size: 8pt)
  body
}

#let doc_masthead(
  doc_label,
  title,
  subtitle: "",
  matter_id: "",
  rev: "v1.1",
  classification: "CLIENT-ISOLATED",
  timestamp: "",
) = {
  let meta_pill(k, v) = {
    if v != "" {
      box(
        fill: brand_panel,
        stroke: 0.6pt + brand_rule,
        radius: 3pt,
        inset: (x: 6pt, y: 3pt),
      )[
        #text(font: mono_stack, size: 6pt, fill: brand_muted)[#k]
        #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[ #v]
      ]
    }
  }

  block(
    width: 100%,
    fill: brand_bg,
    radius: 6pt,
    inset: 13pt,
    stroke: (bottom: 3pt + brand_rule, rest: 0.75pt + brand_panel),
    breakable: false,
  )[
    #grid(
      columns: if brand_logo != "" { (58pt, 1fr) } else { (1fr,) },
      gutter: 14pt,
      align: horizon,
      ..if brand_logo != "" {
        (
          box(
            width: 56pt,
            height: 56pt,
            clip: true,
            radius: 4pt,
            image(brand_logo, width: 56pt, height: 56pt, fit: "contain"),
          ),
        )
      } else { () },
      [
        #grid(
          columns: (1fr, auto),
          align: (left + horizon, right + horizon),
          text(font: mono_stack, size: 7pt, weight: "bold", fill: brand_rule, tracking: 0.08em)[#doc_label],
          if timestamp != "" {
            text(font: mono_stack, size: 6.8pt, fill: brand_muted)[#timestamp]
          },
        )
        #v(3pt)
        #text(font: heading_stack, size: 19pt, weight: "bold", fill: brand_masthead_text)[#brand_name]
        #if brand_tagline != "" [
          #v(1.5pt)
          #text(font: mono_stack, size: 6.5pt, fill: brand_muted, tracking: 0.06em)[#brand_tagline]
        ]
        #v(5pt)
        #text(font: body_stack, size: 11.5pt, weight: "semibold", fill: brand_masthead_text)[#title]
        #if subtitle != "" [
          #text(font: caption_stack, style: caption_style, size: 9.5pt, fill: brand_muted)[ — #subtitle]
        ]
      ],
    )
    #v(7pt)
    #line(length: 100%, stroke: 0.5pt + brand_panel)
    #v(5pt)
    #let pills = (
      meta_pill("MATTER", matter_id),
      meta_pill("REV", rev),
      meta_pill("SCOPE", classification),
      meta_pill("ISSUER", brand_name),
    ).filter(p => p != none)
    #if pills.len() > 0 {
      block(width: 100%, spacing: 0pt)[
        #set par(leading: 5pt, spacing: 0pt)
        #pills.join([#h(6pt, weak: true)#sym.zws])
      ]
    }
  ]
  v(7pt)
}

#let doc_header(title, subtitle: "") = doc_masthead("DOCUMENT", title, subtitle: subtitle)

#let section_bar(num, heading_text) = {
  v(7pt)
  block(width: 100%, breakable: false, sticky: true)[
    #grid(
      columns: (3.5pt, 1fr),
      gutter: 8pt,
      align: horizon,
      box(width: 3.5pt, height: 14pt, fill: brand_rule, radius: 1.5pt),
      [
        #text(font: mono_stack, size: 8pt, weight: "bold", fill: brand_accent)[#num]
        #h(6pt)
        #text(font: heading_stack, size: 12pt, weight: "bold", fill: brand_panel)[#heading_text]
      ],
    )
    #v(2.5pt)
    #line(length: 100%, stroke: 0.6pt + border_subtle)
  ]
  v(3.5pt)
}

#let kpi_grid(cards) = {
  let safe_cards = if type(cards) == array { cards } else { () }
  let n = safe_cards.len()
  if n == 0 {
    return none
  }
  grid(
    columns: (1fr,) * n,
    gutter: 8pt,
    ..safe_cards.map(c => {
      let card = if type(c) == dictionary { c } else { (:) }
      let raw_color = card.at("color", default: none)
      let val_color = if type(raw_color) == color { raw_color } else { brand_panel }
      let label = get_str(card, "label", fallback: "")
      let value = get_str(card, "value", fallback: "")
      let note = get_str(card, "note", fallback: "")
      block(
        width: 100%,
        fill: surface_light,
        radius: 4pt,
        inset: (x: 10pt, y: 8pt),
        stroke: (top: 2.2pt + brand_rule, rest: 0.6pt + border_subtle),
        breakable: false,
      )[
        #text(font: mono_stack, size: 6.4pt, weight: "bold", fill: text_secondary, tracking: 0.05em)[#label]
        #v(3pt)
        #text(font: body_stack, size: 13pt, weight: "bold", fill: val_color)[#value]
        #if note != "" [
          #v(1.5pt)
          #text(font: caption_stack, style: caption_style, size: 7pt, fill: text_secondary)[#note]
        ]
      ]
    }),
  )
  v(6pt)
}

#let brand_table(columns: (), aligns: (), headers: (), rows: (), total_row_idx: -1) = {
  let col_align = if aligns.len() > 0 { aligns } else { (left,) * columns.len() }
  table(
    columns: columns,
    align: col_align,
    stroke: (x, y) => (
      bottom: if y == 0 { 1.2pt + brand_rule } else { 0.5pt + border_subtle },
      top: if y == 0 or (total_row_idx >= 0 and y == total_row_idx + 1) { 0.9pt + brand_panel } else { none },
      left: none,
      right: none,
    ),
    inset: (x: 7pt, y: 4.4pt),
    fill: (x, y) => {
      if y == 0 { brand_panel }
      else if total_row_idx >= 0 and y == total_row_idx + 1 { surface_tint }
      else if calc.rem(y, 2) == 0 { surface_light }
      else { white }
    },
    table.header(
      ..headers.map(h => text(font: mono_stack, size: 7pt, weight: "bold", fill: brand_masthead_text)[#h]),
    ),
    ..rows.enumerate().map(((r_idx, r)) => {
      let is_total = total_row_idx >= 0 and r_idx == total_row_idx
      r.map(cell => text(
        font: body_stack,
        size: if is_total { 9pt } else { 8.4pt },
        weight: if is_total { "bold" } else { "regular" },
        fill: if is_total { brand_panel } else { brand_text },
      )[#cell])
    }).flatten(),
  )
}

#let callout_box(title, body_content) = {
  block(
    width: 100%,
    fill: surface_light,
    stroke: (left: 3pt + brand_accent, rest: 0.5pt + border_subtle),
    radius: (right: 4pt, left: 1pt),
    inset: (x: 9pt, y: 6.5pt),
    breakable: true,
  )[
    #if title != "" [
      #text(font: mono_stack, size: 7pt, weight: "bold", fill: brand_accent, tracking: 0.05em)[#title]
      #v(2.5pt)
    ]
    #text(font: body_stack, size: 9pt, fill: brand_text)[#body_content]
  ]
  v(3pt)
}

#let merge_dicts(base, over) = {
  if type(over) != dictionary {
    return if over == none { base } else { over }
  }
  if type(base) != dictionary {
    return over
  }
  let res = base
  for (k, v) in over.pairs() {
    if v == none {
      continue
    }
    if k in res and type(res.at(k)) == dictionary and type(v) == dictionary {
      res.insert(k, merge_dicts(res.at(k), v))
    } else {
      res.insert(k, v)
    }
  }
  res
}

#let load_payload(default_data) = {
  let raw_str = sys.inputs.at("payload", default: "").trim()
  let file_path = sys.inputs.at("payload_file", default: "").trim()
  let parsed = if raw_str != "" {
    json(bytes(raw_str))
  } else if file_path != "" {
    json(file_path)
  } else {
    (:)
  }
  if type(parsed) == dictionary {
    merge_dicts(default_data, parsed)
  } else {
    default_data
  }
}

#let parse_color(val, fallback) = {
  if type(val) == color {
    val
  } else if type(val) == str and val.match(regex("^#([0-9A-Fa-f]{3}|[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")) != none {
    rgb(val)
  } else {
    fallback
  }
}

#let pill_badge(label, ok: true) = {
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

#let dual_signoff_block(
  statement: "",
  left_heading: "",
  right_heading: "",
  left_caption: "",
  right_caption: "",
  show_date: true,
  compact: false,
) = {
  let block_inset = if compact { 9pt } else { 10pt }
  let col_gutter = if compact { 16pt } else { 18pt }
  let heading_size = if compact { 6.6pt } else { 6.8pt }
  let heading_fill = if compact { text_secondary } else { brand_panel }
  let sig_gap = if compact { 14pt } else { 18pt }
  let caption_font = if compact { mono_stack } else { body_stack }
  let caption_size = if compact { 6.6pt } else { 7.5pt }

  let render_party(heading_text, caption_text) = [
    #text(font: mono_stack, size: heading_size, weight: "bold", fill: heading_fill)[#heading_text]
    #v(sig_gap)
    #line(length: 100%, stroke: 0.6pt + brand_panel)
    #v(2pt)
    #if show_date [
      #grid(
        columns: (1fr, auto),
        text(font: caption_font, size: caption_size, fill: text_secondary)[#caption_text],
        text(font: mono_stack, size: 7pt, fill: text_secondary)[Date: \_\_\_\_\_\_\_\_\_\_\_\_],
      )
    ] else [
      #text(font: caption_font, size: caption_size, fill: text_secondary)[#caption_text]
    ]
  ]

  block(
    width: 100%,
    fill: surface_light,
    stroke: 0.6pt + border_subtle,
    radius: 4pt,
    inset: block_inset,
    breakable: false,
  )[
    #if statement != none and statement != "" [
      #text(font: body_stack, size: 8.4pt, fill: text_secondary)[#statement]
      #v(10pt)
    ]
    #grid(
      columns: (1fr, 1fr),
      gutter: col_gutter,
      render_party(left_heading, left_caption),
      render_party(right_heading, right_caption),
    )
  ]
}
