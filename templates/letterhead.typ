// ============================================================================
// SpatialOps Flight Deck — Multi-Brand Business Letterhead Template (Typst 0.15.1)
// Reuses templates/brand_theme.typ tokens & components with zero hardcoded brand marks.
//
// Usage:
//   Standalone default:
//     typst compile templates/letterhead.typ letterhead.pdf
//   With payload_file (root-relative POSIX path):
//     typst compile --root . --input payload_file=/templates/examples/letterhead_sample.json templates/letterhead.typ letterhead.pdf
//   With inline JSON payload:
//     typst compile --root . --input payload='{"subject":"Project Kickoff"}' templates/letterhead.typ letterhead.pdf
// ============================================================================

#import "brand_theme.typ": *

// ----------------------------------------------------------------------------
// 1. Safe Payload Loading (payload_file > payload > default-data)
// ----------------------------------------------------------------------------
#let is_white_label = (
  lower(sys.inputs.at("white_label", default: "false")) == "true"
    or brand_entity == "it_whitelabel"
)

#let default-data = (
  header_style: "dark",
  doc_label: "OFFICIAL CORRESPONDENCE",
  title: "Business Correspondence",
  subtitle: "",
  date: "December 26, 2026",
  matter_id: "MAT-20261226-001",
  reference: "",
  document_number: "LTR-2026-001",
  rev: "v1.0",
  classification: "CLIENT-ISOLATED",
  status: "",
  watermark_image: "",
  watermark_text: "",
  stamp_image: "",
  sender: (
    organization: brand_name,
    tagline: brand_tagline,
    address: brand_issuer,
    phone: "",
    email: "",
    website: "",
    name: "Operations Director",
    title: "Authorized Representative",
    credentials: "",
  ),
  recipient: (
    name: "Valued Client",
    title: "Project Sponsor",
    organization: "Client Organization",
    address: ("100 Main Street, Suite 400", "Salt Lake City, UT 84101"),
    email: "",
    attention: "",
  ),
  subject: "Project Engagement & Deliverable Confirmation",
  salutation: "Dear Valued Client,",
  paragraphs: (
    "Thank you for engaging our team. This letter confirms the scope, milestone schedule, and communication protocol for the referenced matter.",
    "All deliverables are prepared under deterministic version control and isolated client handling procedures. Please review the summary below and reach out with any adjustments prior to execution.",
  ),
  sections: (),
  callouts: (),
  tables: (),
  closing: "Sincerely,",
  signature_image: "",
  enclosures: (),
  cc: (),
  footer_note: "",
)

#let raw_payload_file = sys.inputs.at("payload_file", default: "").trim()
#let raw_payload_json = sys.inputs.at("payload", default: "").trim()

#let input_data = if raw_payload_file != "" {
  json(raw_payload_file)
} else if raw_payload_json != "" {
  json(bytes(raw_payload_json))
} else {
  (:)
}

// ----------------------------------------------------------------------------
// 2. Defensive Value Extractors (handles missing/null JSON fields gracefully)
// ----------------------------------------------------------------------------
#let get_str(dict, key, fallback: "") = {
  let val = dict.at(key, default: none)
  if val == none {
    fallback
  } else {
    str(val).trim()
  }
}

#let get_dict(dict, key, fallback: (:)) = {
  let val = dict.at(key, default: none)
  if type(val) == dictionary {
    val
  } else {
    fallback
  }
}

#let get_list(dict, key, fallback: ()) = {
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

#let parse_col_width(spec) = {
  if type(spec) == length or type(spec) == fraction or type(spec) == relative or spec == auto {
    spec
  } else {
    let s = lower(str(spec).trim())
    if s == "" or s == "auto" {
      auto
    } else if s.ends-with("fr") {
      let n = float(s.slice(0, s.len() - 2))
      n * 1fr
    } else if s.ends-with("pt") {
      let n = float(s.slice(0, s.len() - 2))
      n * 1pt
    } else if s.ends-with("in") {
      let n = float(s.slice(0, s.len() - 2))
      n * 1in
    } else if s.ends-with("mm") {
      let n = float(s.slice(0, s.len() - 2))
      n * 1mm
    } else if s.ends-with("%") {
      let n = float(s.slice(0, s.len() - 1))
      n * 1%
    } else {
      1fr
    }
  }
}

#let parse_align(spec) = {
  let s = lower(str(spec).trim())
  if s == "right" {
    right
  } else if s == "center" {
    center
  } else {
    left
  }
}

#let render_json_table(tbl) = {
  let headers = get_list(tbl, "headers").map(h => str(h))
  let raw_rows = get_list(tbl, "rows")
  let col_count = headers.len()
  if col_count == 0 {
    return none
  }

  let raw_cols = get_list(tbl, "columns")
  let cols = if raw_cols.len() == col_count {
    raw_cols.map(parse_col_width)
  } else {
    (1fr,) * col_count
  }

  let raw_aligns = get_list(tbl, "aligns")
  let aligns = if raw_aligns.len() == col_count {
    raw_aligns.map(parse_align)
  } else {
    (left,) * col_count
  }

  let rows = raw_rows.map(r => {
    let arr = if type(r) == array { r } else { (r,) }
    range(col_count).map(i => {
      if i < arr.len() and arr.at(i) != none { str(arr.at(i)) } else { "" }
    })
  })

  let total_idx = tbl.at("total_row_idx", default: -1)
  if type(total_idx) != int {
    total_idx = -1
  }

  let tbl_title = get_str(tbl, "title")
  if tbl_title != "" {
    v(4pt)
    text(font: mono_stack, size: 7.2pt, weight: "bold", fill: text_secondary, tracking: 0.05em)[#upper(tbl_title)]
    v(3pt)
  }

  brand_table(
    columns: cols,
    aligns: aligns,
    headers: headers,
    rows: rows,
    total_row_idx: total_idx,
  )
  v(6pt)
}

// ----------------------------------------------------------------------------
// 3. Resolve Effective Fields
// ----------------------------------------------------------------------------
#let effective_white_label = (
  is_white_label or (input_data.at("white_label", default: false) == true)
)

#let header_style = lower(get_str(input_data, "header_style", fallback: default-data.header_style))
#let doc_label = get_str(input_data, "doc_label", fallback: default-data.doc_label)
#let doc_title = get_str(input_data, "title", fallback: default-data.title)
#let doc_subtitle = get_str(input_data, "subtitle", fallback: default-data.subtitle)
#let letter_date = get_str(input_data, "date", fallback: default-data.date)
#let matter_id = get_str(input_data, "matter_id", fallback: default-data.matter_id)
#let reference = get_str(input_data, "reference", fallback: "")
#let effective_ref = if reference != "" { reference } else { matter_id }
#let document_number = get_str(input_data, "document_number", fallback: default-data.document_number)
#let rev = get_str(input_data, "rev", fallback: default-data.rev)
#let classification = get_str(input_data, "classification", fallback: default-data.classification)
#let status_badge = upper(get_str(input_data, "status", fallback: ""))
#let watermark_image = get_str(input_data, "watermark_image", fallback: "")
#let watermark_text = get_str(input_data, "watermark_text", fallback: "")
#let stamp_image = get_str(input_data, "stamp_image", fallback: "")
#let footer_note = get_str(input_data, "footer_note", fallback: "")

#let sender_in = get_dict(input_data, "sender")
#let sender_org = get_str(sender_in, "organization", fallback: brand_name)
#let sender_tagline = get_str(sender_in, "tagline", fallback: brand_tagline)
#let sender_address_list = get_list(sender_in, "address", fallback: (brand_issuer,))
#let sender_phone = get_str(sender_in, "phone", fallback: "")
#let sender_email = get_str(sender_in, "email", fallback: "")
#let sender_website = get_str(sender_in, "website", fallback: "")
#let sender_name = get_str(sender_in, "name", fallback: default-data.sender.name)
#let sender_title = get_str(sender_in, "title", fallback: default-data.sender.title)
#let sender_credentials = get_str(sender_in, "credentials", fallback: "")

#let recipient_in = get_dict(input_data, "recipient")
#let recipient_has_input = recipient_in.len() > 0
#let recipient_name = get_str(
  recipient_in,
  "name",
  fallback: if recipient_has_input { "" } else { default-data.recipient.name },
)
#let recipient_title = get_str(
  recipient_in,
  "title",
  fallback: if recipient_has_input { "" } else { default-data.recipient.title },
)
#let recipient_org = get_str(
  recipient_in,
  "organization",
  fallback: if recipient_has_input { "" } else { default-data.recipient.organization },
)
#let recipient_address = get_list(
  recipient_in,
  "address",
  fallback: if recipient_has_input { () } else { default-data.recipient.address },
)
#let recipient_email = get_str(recipient_in, "email", fallback: "")
#let recipient_attention = get_str(recipient_in, "attention", fallback: "")

#let subject = get_str(input_data, "subject", fallback: default-data.subject)
#let salutation = get_str(input_data, "salutation", fallback: default-data.salutation)

#let raw_paragraphs = get_list(input_data, "paragraphs")
#let raw_body = get_list(input_data, "body")
#let body_paragraphs = if raw_paragraphs.len() > 0 {
  raw_paragraphs
} else if raw_body.len() > 0 {
  raw_body
} else if input_data.len() == 0 {
  default-data.paragraphs
} else {
  ()
}

#let sections = get_list(input_data, "sections")
#let callouts = get_list(input_data, "callouts")
#let tables = get_list(input_data, "tables")
#let closing = get_str(input_data, "closing", fallback: default-data.closing)
#let signature_image = get_str(input_data, "signature_image", fallback: "")
#let enclosures = get_list(input_data, "enclosures")
#let cc_list = get_list(input_data, "cc")

#let doc_code = if document_number != "" and effective_ref != "" {
  document_number + " · " + effective_ref
} else if document_number != "" {
  document_number
} else if effective_ref != "" {
  effective_ref + " LETTERHEAD"
} else {
  "CORRESPONDENCE"
}

// ----------------------------------------------------------------------------
// 4. Page Setup (reuses brand_page_setup + optional watermark & status stamp)
// ----------------------------------------------------------------------------
#show: brand_page_setup.with(
  doc_code: doc_code,
  classification: classification,
  rev: rev,
)

#set page(
  background: if watermark_image != "" {
    place(
      center + horizon,
      image(watermark_image, width: 5.4in),
    )
  } else if watermark_text != "" {
    place(
      center + horizon,
      rotate(
        -32deg,
        text(
          font: heading_stack,
          size: 56pt,
          weight: "bold",
          fill: rgb("#CBD5E1").transparentize(65%),
          tracking: 0.14em,
        )[#upper(watermark_text)],
      ),
    )
  },
  foreground: if stamp_image != "" {
    place(
      bottom + right,
      dx: -0.62in,
      dy: -0.95in,
      image(stamp_image, width: 1.6in),
    )
  } else if status_badge != "" {
    place(
      bottom + right,
      dx: -0.62in,
      dy: -0.92in,
      rotate(
        -8deg,
        box(
          stroke: 1.8pt + brand_rule,
          radius: 4pt,
          inset: (x: 10pt, y: 4pt),
          fill: white.transparentize(12%),
        )[
          #text(
            font: mono_stack,
            size: 10pt,
            weight: "bold",
            fill: brand_panel,
            tracking: 0.12em,
          )[#status_badge]
        ],
      ),
    )
  },
)

// ----------------------------------------------------------------------------
// 5. Branded Letterhead Header (Dark Masthead or Clean Light Letterhead)
// ----------------------------------------------------------------------------
#let contact_parts = ()
#for addr_line in sender_address_list {
  let clean_addr = str(addr_line).trim()
  if clean_addr != "" {
    contact_parts.push(clean_addr)
  }
}
#if sender_phone != "" { contact_parts.push(sender_phone) }
#if sender_email != "" { contact_parts.push(sender_email) }
#if sender_website != "" { contact_parts.push(sender_website) }

#if header_style == "light" {
  block(
    width: 100%,
    inset: (bottom: 10pt),
    stroke: (bottom: 2.2pt + brand_rule),
    breakable: false,
  )[
    #grid(
      columns: if brand_logo != "" { (48pt, 1fr, auto) } else { (1fr, auto) },
      gutter: 12pt,
      align: (left + horizon, left + horizon, right + horizon),
      ..if brand_logo != "" {
        (
          box(
            width: 46pt,
            height: 46pt,
            fill: brand_bg,
            radius: 4pt,
            inset: 4pt,
            align(center + horizon, image(brand_logo, width: 38pt, height: 38pt, fit: "contain")),
          ),
        )
      } else { () },
      [
        #text(font: mono_stack, size: 6.5pt, weight: "bold", fill: brand_accent, tracking: 0.08em)[#doc_label]
        #v(2pt)
        #text(font: heading_stack, size: 17pt, weight: "bold", fill: brand_panel)[#sender_org]
        #if sender_tagline != "" [
          #v(1.5pt)
          #text(font: mono_stack, size: 6.3pt, fill: text_secondary, tracking: 0.05em)[#sender_tagline]
        ]
      ],
      [
        #set align(right)
        #set par(leading: 0.45em, spacing: 0.25em)
        #for part in contact_parts [
          #text(font: body_stack, size: 7.8pt, fill: text_secondary)[#part] \
        ]
      ],
    )
  ]
  v(8pt)
} else {
  doc_masthead(
    doc_label,
    if doc_title != "" { doc_title } else { subject },
    subtitle: doc_subtitle,
    matter_id: effective_ref,
    rev: rev,
    classification: classification,
    timestamp: letter_date,
  )
  if contact_parts.len() > 0 {
    block(
      width: 100%,
      fill: surface_light,
      stroke: 0.5pt + border_subtle,
      radius: 4pt,
      inset: (x: 10pt, y: 5.5pt),
      breakable: false,
    )[
      #text(font: mono_stack, size: 6.6pt, fill: text_secondary)[#contact_parts.join(" · ")]
    ]
    v(8pt)
  }
}

// ----------------------------------------------------------------------------
// 6. Correspondence Metadata Bar
// ----------------------------------------------------------------------------
#let meta_cells = ()
#if letter_date != "" { meta_cells.push(("DATE", letter_date)) }
#if effective_ref != "" { meta_cells.push(("REFERENCE / MATTER", effective_ref)) }
#if document_number != "" { meta_cells.push(("DOCUMENT NO.", document_number)) }
#if classification != "" { meta_cells.push(("CLASSIFICATION", classification)) }

#if meta_cells.len() > 0 {
  block(
    width: 100%,
    fill: surface_light,
    stroke: (left: 2.5pt + brand_rule, rest: 0.5pt + border_subtle),
    radius: (right: 4pt, left: 1pt),
    inset: (x: 10pt, y: 6.5pt),
    breakable: false,
  )[
    #grid(
      columns: (1fr,) * meta_cells.len(),
      gutter: 10pt,
      ..meta_cells.map(((k, v_text)) => [
        #text(font: mono_stack, size: 6.2pt, weight: "bold", fill: text_secondary, tracking: 0.06em)[#k] \
        #text(font: body_stack, size: 8.6pt, weight: "semibold", fill: brand_panel)[#v_text]
      ]),
    )
  ]
  v(10pt)
}

// ----------------------------------------------------------------------------
// 7. Recipient Block
// ----------------------------------------------------------------------------
#let has_recipient = (
  recipient_name != ""
    or recipient_title != ""
    or recipient_org != ""
    or recipient_address.len() > 0
    or recipient_email != ""
    or recipient_attention != ""
)

#if has_recipient {
  block(width: 100%, breakable: false)[
    #set par(leading: 0.5em, spacing: 0.25em)
    #if recipient_attention != "" [
      #text(font: mono_stack, size: 7.2pt, weight: "bold", fill: brand_accent)[ATTN: #upper(recipient_attention)] \
    ]
    #if recipient_name != "" [
      #text(font: body_stack, size: 10pt, weight: "bold", fill: brand_panel)[#recipient_name] \
    ]
    #if recipient_title != "" [
      #text(font: body_stack, size: 9pt, fill: text_secondary)[#recipient_title] \
    ]
    #if recipient_org != "" [
      #text(font: body_stack, size: 9.2pt, weight: "semibold", fill: brand_text)[#recipient_org] \
    ]
    #for line_item in recipient_address [
      #let clean_line = str(line_item).trim()
      #if clean_line != "" [
        #text(font: body_stack, size: 9pt, fill: brand_text)[#clean_line] \
      ]
    ]
    #if recipient_email != "" [
      #text(font: mono_stack, size: 7.8pt, fill: text_secondary)[#recipient_email]
    ]
  ]
  v(10pt)
}

// ----------------------------------------------------------------------------
// 8. Subject / Re: Line & Salutation
// ----------------------------------------------------------------------------
#if subject != "" {
  block(
    width: 100%,
    inset: (y: 5pt),
    stroke: (top: 0.6pt + border_subtle, bottom: 0.6pt + border_subtle),
    breakable: false,
  )[
    #text(font: mono_stack, size: 7.8pt, weight: "bold", fill: brand_accent)[RE: ]
    #text(font: heading_stack, size: 10.5pt, weight: "bold", fill: brand_panel)[#subject]
  ]
  v(9pt)
}

#if salutation != "" {
  text(font: body_stack, size: 9.8pt, weight: "semibold", fill: brand_text)[#salutation]
  v(6pt)
}

// ----------------------------------------------------------------------------
// 9. Body Paragraphs, Structured Sections, Callouts & Tables
// ----------------------------------------------------------------------------
#for para in body_paragraphs {
  let clean_p = str(para).trim()
  if clean_p != "" {
    par(justify: false)[#clean_p]
  }
}

#for (idx, sec) in sections.enumerate() {
  if type(sec) == dictionary {
    let sec_num = get_str(sec, "number", fallback: if idx < 9 { "0" + str(idx + 1) } else { str(idx + 1) })
    let sec_heading = get_str(sec, "heading")
    if sec_heading != "" {
      section_bar(sec_num, sec_heading)
    }
    for sp in get_list(sec, "paragraphs") {
      let clean_sp = str(sp).trim()
      if clean_sp != "" {
        par[#clean_sp]
      }
    }
    let bullets = get_list(sec, "bullets")
    if bullets.len() > 0 {
      for b in bullets {
        let clean_b = str(b).trim()
        if clean_b != "" {
          [- #clean_b]
        }
      }
      v(4pt)
    }
    let sec_callout = get_dict(sec, "callout")
    if sec_callout.len() > 0 {
      callout_box(get_str(sec_callout, "title"), get_str(sec_callout, "body"))
    }
    let sec_table = get_dict(sec, "table")
    if sec_table.len() > 0 {
      render_json_table(sec_table)
    }
  }
}

#for box_item in callouts {
  if type(box_item) == dictionary {
    let box_body = get_str(box_item, "body")
    if box_body != "" {
      callout_box(get_str(box_item, "title"), box_body)
    }
  }
}

#for tbl in tables {
  if type(tbl) == dictionary {
    render_json_table(tbl)
  }
}

// ----------------------------------------------------------------------------
// 10. Closing & Signature Block
// ----------------------------------------------------------------------------
#v(10pt)
#block(width: 100%, breakable: false)[
  #if closing != "" [
    #text(font: body_stack, size: 9.8pt, fill: brand_text)[#closing]
    #v(10pt)
  ]
  #if signature_image != "" [
    #image(signature_image, height: 34pt, fit: "contain")
    #v(4pt)
  ] else [
    #v(18pt)
    #line(length: 2.2in, stroke: 0.75pt + border_subtle)
    #v(4pt)
  ]
  #if sender_name != "" [
    #text(font: heading_stack, size: 10.5pt, weight: "bold", fill: brand_panel)[#sender_name]
    #if sender_credentials != "" [
      #text(font: mono_stack, size: 7.8pt, fill: text_secondary)[, #sender_credentials]
    ] \
  ]
  #if sender_title != "" [
    #text(font: body_stack, size: 8.8pt, fill: text_secondary)[#sender_title] \
  ]
  #if sender_org != "" [
    #text(font: body_stack, size: 8.8pt, weight: "semibold", fill: brand_text)[#sender_org] \
  ]
  #let sig_contact = ()
  #if sender_email != "" { sig_contact.push(sender_email) }
  #if sender_phone != "" { sig_contact.push(sender_phone) }
  #if sig_contact.len() > 0 [
    #text(font: mono_stack, size: 7.5pt, fill: text_secondary)[#sig_contact.join("  ·  ")]
  ]
]

// ----------------------------------------------------------------------------
// 11. Enclosures, CC & Optional Legal/Footer Note
// ----------------------------------------------------------------------------
#if enclosures.len() > 0 or cc_list.len() > 0 {
  v(10pt)
  block(
    width: 100%,
    inset: (top: 6pt),
    stroke: (top: 0.5pt + border_subtle),
    breakable: false,
  )[
    #if enclosures.len() > 0 [
      #text(font: mono_stack, size: 7.2pt, weight: "bold", fill: text_secondary)[ENCLOSURES: ]
      #text(font: body_stack, size: 8.5pt, fill: brand_text)[#enclosures.map(e => str(e)).join("; ")] \
    ]
    #if cc_list.len() > 0 [
      #text(font: mono_stack, size: 7.2pt, weight: "bold", fill: text_secondary)[CC: ]
      #text(font: body_stack, size: 8.5pt, fill: brand_text)[#cc_list.map(c => str(c)).join("; ")]
    ]
  ]
}

#if footer_note != "" {
  v(8pt)
  text(font: caption_stack, style: caption_style, size: 7.6pt, fill: text_secondary)[#footer_note]
}
