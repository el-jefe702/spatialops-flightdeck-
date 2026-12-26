// ============================================================================
// Stage 03-M1 — Commercial Quote / SOW & Acceptance Proposal (Typst 0.15.1)
// Reuses templates/brand_theme.typ helpers & multi-brand sys.inputs tokens.
// Supports:
//   --input payload='<json string>'
//   --input payload_file='/path/to/payload.json'
//   --input stamp_image='/path/to/stamp-verified-cyan.png' (optional)
//   Standalone compilation with built-in default-data fallback.
// ============================================================================

#import "brand_theme.typ": *

#let default-data = (
  matter_id: "MAT-20261225-002",
  quote_number: "QTE-MAT-20261225-002-v1.1",
  title: "Commercial Quote & Statement of Work",
  subtitle: "Edge Telemetry Enclosure Fabrication & Validation",
  rev: "v1.1",
  classification: "CLIENT-ISOLATED",
  timestamp: "1970-01-01T00:00:00Z",
  status: "DRAFT",
  stamp_image: "",
  client_name: "Meridian Field Operations",
  client_contact: "Procurement & Engineering Lead",
  provider_rep: "Authorized Commercial Representative",
  pricing_tier: "PARTNER_25",
  valid_until: "30 Calendar Days from Issue",
  payment_terms: "50% mobilization deposit upon SOW signature; 50% net-15 upon Stage 04 acceptance sign-off.",
  currency_symbol: "$",
  scope_summary: "End-to-end engineering specification, parametric CAD modeling, prototype fabrication, QA verification, and final client handoff package under strict client-isolated matter governance.",
  scope_tiers: (
    (tier: "FULL_VALUE", label: "Full Custom Value", scope: "Standard commercial rate for turnkey design & build", amount: "$1,480.00", selected: false),
    (tier: "PARTNER_25", label: "Partner Tier (-25%)", scope: "Preferred partner rate with full deliverable parity", amount: "$1,110.00", selected: true),
    (tier: "FF_50", label: "Friends & Family (-50%)", scope: "Sponsored pilot pricing (limited slot allocation)", amount: "$740.00", selected: false),
  ),
  line_items: (
    (item: "Stage 01–02a Discovery & Architecture Spec", category: "Engineering", qty: "4.0 hrs", unit_rate: "$145.00", line_total: "$580.00"),
    (item: "Stage 02b Parametric CAD & Fit-Check Models", category: "CAD / CAM", qty: "4.0 hrs", unit_rate: "$145.00", line_total: "$580.00"),
    (item: "ASA Enclosure + Bead-Blasted Rear Plate & Inserts", category: "BOM / Mat", qty: "1 lot", unit_rate: "$220.00", line_total: "$220.00"),
    (item: "Stage 02c QA Compilation & Deterministic Verification", category: "QA / Ops", qty: "1.0 lot", unit_rate: "$100.00", line_total: "$100.00"),
  ),
  credits: (
    (label: "Partner Tier Courtesy Credit (PARTNER_25 · -25%)", amount: "-$370.00"),
  ),
  subtotal: "$1,480.00",
  credit_total: "-$370.00",
  tax_label: "Estimated Tax (0.0%)",
  tax_amount: "$0.00",
  net_total: "$1,110.00",
  deliverables: (
    "Stage 01 Discovery & Solution Architecture Brief (PDF + SHA-256 sidecar).",
    "Parametric CAD source, production STL/SVG files, and itemized BOM CSV.",
    "Stage 04 Client Handoff & Acceptance Sign-Off Pack with verified artifact checksums.",
  ),
  terms: (
    (clause: "Validity Window", detail: "Pricing and schedule remain valid for 30 calendar days from the issue timestamp."),
    (clause: "Payment Schedule", detail: "50% upon written SOW acceptance; remaining 50% due Net-15 after Stage 04 sign-off."),
    (clause: "Change Control", detail: "Material or dimensional changes after Stage 02a spec lock require a written revision addendum."),
    (clause: "Data Isolation", detail: "All matter artifacts remain isolated within the designated matter workspace."),
  ),
  acceptance_statement: "Signature below authorizes commencement of Stage 02 execution under the selected commercial tier, itemized BOM/labor schedule, and terms stated in this Statement of Work.",
)

#let raw-payload = if "payload" in sys.inputs and sys.inputs.at("payload") != "" {
  json(bytes(sys.inputs.at("payload")))
} else if "payload_file" in sys.inputs and sys.inputs.at("payload_file") != "" {
  json(sys.inputs.at("payload_file"))
} else {
  (:)
}

#let data = default-data + raw-payload

#let matter_id = str(data.at("matter_id", default: default-data.matter_id))
#let quote_number = str(data.at("quote_number", default: "QTE-" + matter_id))
#let doc_title = str(data.at("title", default: default-data.title))
#let doc_subtitle = str(data.at("subtitle", default: default-data.subtitle))
#let doc_rev = str(data.at("rev", default: default-data.rev))
#let classification = str(data.at("classification", default: default-data.classification))
#let build_ts = str(data.at("timestamp", default: default-data.timestamp))
#let quote_status = upper(str(data.at("status", default: default-data.status)))
#let stamp_from_input = sys.inputs.at("stamp_image", default: "")
#let stamp_image = if stamp_from_input != "" {
  stamp_from_input
} else {
  str(data.at("stamp_image", default: ""))
}

#let client_name = str(data.at("client_name", default: default-data.client_name))
#let client_contact = str(data.at("client_contact", default: default-data.client_contact))
#let provider_rep = str(data.at("provider_rep", default: default-data.provider_rep))
#let pricing_tier = str(data.at("pricing_tier", default: default-data.pricing_tier))
#let valid_until = str(data.at("valid_until", default: default-data.valid_until))
#let payment_terms = str(data.at("payment_terms", default: default-data.payment_terms))
#let scope_summary = str(data.at("scope_summary", default: default-data.scope_summary))
#let subtotal = str(data.at("subtotal", default: default-data.subtotal))
#let credit_total = str(data.at("credit_total", default: default-data.credit_total))
#let tax_label = str(data.at("tax_label", default: default-data.tax_label))
#let tax_amount = str(data.at("tax_amount", default: default-data.tax_amount))
#let net_total = str(data.at("net_total", default: default-data.net_total))
#let acceptance_statement = str(data.at("acceptance_statement", default: default-data.acceptance_statement))

#let scope_tiers = data.at("scope_tiers", default: default-data.scope_tiers)
#let line_items = data.at("line_items", default: default-data.line_items)
#let credits = data.at("credits", default: default-data.credits)
#let deliverables = data.at("deliverables", default: default-data.deliverables)
#let terms = data.at("terms", default: default-data.terms)

#let is_stamped = quote_status in ("VERIFIED", "APPROVED", "ACCEPTED")

#show: brand_page_setup.with(
  doc_code: quote_number,
  classification: classification,
  rev: doc_rev,
)

#doc_masthead(
  "STAGE 03-M1 · COMMERCIAL QUOTE / SOW & PROPOSAL",
  doc_title,
  subtitle: doc_subtitle,
  matter_id: matter_id,
  rev: doc_rev,
  classification: classification,
  timestamp: build_ts,
)

#grid(
  columns: (1fr, 1fr),
  gutter: 10pt,
  callout_box("ISSUED BY", brand_issuer),
  callout_box("PREPARED FOR", client_name + " · " + client_contact),
)

#kpi_grid((
  (label: "FULL VALUE SUBTOTAL", value: subtotal, note: "Pre-credit baseline"),
  (label: "TIER / COURTESY CREDIT", value: credit_total, note: pricing_tier),
  (label: "NET LOCKED QUOTE", value: net_total, note: tax_label + ": " + tax_amount),
  (label: "COMMERCIAL STATUS", value: quote_status, note: valid_until),
))

#section_bar("01", "Scope Summary & Commercial Tier Options")

#if scope_summary != "" {
  callout_box("STATEMENT OF WORK SUMMARY", scope_summary)
}

#if scope_tiers.len() > 0 {
  brand_table(
    columns: (88pt, 112pt, 1fr, 78pt, 62pt),
    aligns: (left, left, left, right, center),
    headers: ("TIER CODE", "OPTION", "COMMERCIAL COVERAGE", "QUOTED TOTAL", "SELECTION"),
    rows: scope_tiers.map(t => (
      str(t.at("tier", default: "")),
      str(t.at("label", default: "")),
      str(t.at("scope", default: "")),
      str(t.at("amount", default: "")),
      if t.at("selected", default: false) { "SELECTED" } else { "Option" },
    )),
  )
}

#section_bar("02", "Itemized BOM, Labor & Commercial Summary")

#let table_rows = (
  ..line_items.map(li => (
    str(li.at("item", default: "")),
    str(li.at("category", default: "")),
    str(li.at("qty", default: "")),
    str(li.at("unit_rate", default: "")),
    str(li.at("line_total", default: "")),
  )),
  ("Subtotal (BOM + Labor)", "Subtotal", "-", "-", subtotal),
  ..credits.map(cr => (
    str(cr.at("label", default: "Courtesy / Tier Credit")),
    "Credit",
    "-",
    "-",
    str(cr.at("amount", default: "$0.00")),
  )),
  (tax_label, "Tax", "-", "-", tax_amount),
  ("Net Locked Commercial Total", "TOTAL", "-", "-", net_total),
)

#brand_table(
  columns: (1fr, 74pt, 54pt, 68pt, 76pt),
  aligns: (left, left, right, right, right),
  headers: ("LINE ITEM", "CATEGORY", "QTY/HRS", "UNIT RATE", "LINE TOTAL"),
  rows: table_rows,
  total_row_idx: table_rows.len() - 1,
)

#section_bar("03", "Deliverables, Validity Window & Payment Terms")

#if deliverables.len() > 0 {
  block(
    width: 100%,
    fill: surface_light,
    stroke: 0.5pt + border_subtle,
    radius: 4pt,
    inset: (x: 10pt, y: 7pt),
    breakable: false,
  )[
    #text(font: mono_stack, size: 7pt, weight: "bold", fill: brand_panel, tracking: 0.05em)[CONTRACTED DELIVERABLES]
    #v(3pt)
    #for d in deliverables [
      - #text(font: body_stack, size: 8.5pt, fill: brand_text)[#str(d)]
    ]
  ]
  v(5pt)
}

#if terms.len() > 0 {
  brand_table(
    columns: (110pt, 1fr),
    aligns: (left, left),
    headers: ("COMMERCIAL CLAUSE", "TERMS & CONDITIONS"),
    rows: terms.map(tm => (
      str(tm.at("clause", default: "")),
      str(tm.at("detail", default: "")),
    )),
  )
} else if payment_terms != "" {
  callout_box("PAYMENT TERMS", payment_terms)
}

#section_bar("04", "Commercial Acceptance & Authorization")

#block(
  width: 100%,
  fill: surface_light,
  stroke: 0.6pt + border_subtle,
  radius: 4pt,
  inset: 10pt,
  breakable: false,
)[
  #text(font: body_stack, size: 8.4pt, fill: text_secondary)[#acceptance_statement]
  #v(10pt)
  #grid(
    columns: (1fr, 1fr),
    gutter: 18pt,
    [
      #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_panel)[ACCEPTED BY CLIENT · #client_name]
      #v(18pt)
      #line(length: 100%, stroke: 0.6pt + brand_panel)
      #v(2pt)
      #grid(
        columns: (1fr, auto),
        text(font: body_stack, size: 7.5pt, fill: text_secondary)[#client_contact],
        text(font: mono_stack, size: 7pt, fill: text_secondary)[Date: \_\_\_\_\_\_\_\_\_\_\_\_],
      )
    ],
    [
      #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_panel)[AUTHORIZED BY PROVIDER · #brand_name]
      #v(18pt)
      #line(length: 100%, stroke: 0.6pt + brand_panel)
      #v(2pt)
      #grid(
        columns: (1fr, auto),
        text(font: body_stack, size: 7.5pt, fill: text_secondary)[#provider_rep],
        text(font: mono_stack, size: 7pt, fill: text_secondary)[Date: \_\_\_\_\_\_\_\_\_\_\_\_],
      )
    ],
  )
]

#if is_stamped {
  place(bottom + right, dx: -0.05in, dy: -0.05in)[
    #if stamp_image != "" {
      image(stamp_image, width: 1.8in)
    } else {
      rotate(-8deg)[
        #block(
          fill: white,
          stroke: 2pt + brand_rule,
          radius: 4pt,
          inset: (x: 10pt, y: 6pt),
        )[
          #align(center)[
            #text(font: mono_stack, size: 9pt, weight: "bold", fill: brand_panel, tracking: 0.1em)[#quote_status]
            #v(1.5pt)
            #text(font: mono_stack, size: 6.2pt, fill: text_secondary)[#quote_number]
          ]
        ]
      ]
    }
  ]
}
