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

#let data = default-data + (if type(raw-payload) == dictionary { raw-payload } else { (:) })

#let matter_id = get_str(data, "matter_id", fallback: default-data.matter_id)
#let quote_number = get_str(data, "quote_number", fallback: "QTE-" + matter_id)
#let doc_title = get_str(data, "title", fallback: default-data.title)
#let doc_subtitle = get_str(data, "subtitle", fallback: default-data.subtitle)
#let doc_rev = get_str(data, "rev", fallback: default-data.rev)
#let classification = get_str(data, "classification", fallback: default-data.classification)
#let build_ts = get_str(data, "timestamp", fallback: default-data.timestamp)
#let quote_status = upper(get_str(data, "status", fallback: default-data.status))
#let stamp_from_input = sys.inputs.at("stamp_image", default: "")
#let stamp_image = if stamp_from_input != "" {
  stamp_from_input
} else {
  get_str(data, "stamp_image")
}

#let client_name = get_str(data, "client_name", fallback: default-data.client_name)
#let client_contact = get_str(data, "client_contact", fallback: default-data.client_contact)
#let provider_rep = get_str(data, "provider_rep", fallback: default-data.provider_rep)
#let pricing_tier = get_str(data, "pricing_tier", fallback: default-data.pricing_tier)
#let valid_until = get_str(data, "valid_until", fallback: default-data.valid_until)
#let payment_terms = get_str(data, "payment_terms", fallback: default-data.payment_terms)
#let scope_summary = get_str(data, "scope_summary", fallback: default-data.scope_summary)
#let subtotal = get_str(data, "subtotal", fallback: default-data.subtotal)
#let credit_total = get_str(data, "credit_total", fallback: default-data.credit_total)
#let tax_label = get_str(data, "tax_label", fallback: default-data.tax_label)
#let tax_amount = get_str(data, "tax_amount", fallback: default-data.tax_amount)
#let net_total = get_str(data, "net_total", fallback: default-data.net_total)
#let acceptance_statement = get_str(data, "acceptance_statement", fallback: default-data.acceptance_statement)

#let scope_tiers = get_list(data, "scope_tiers", fallback: default-data.scope_tiers)
#let line_items = get_list(data, "line_items", fallback: default-data.line_items)
#let credits = get_list(data, "credits", fallback: default-data.credits)
#let deliverables = get_list(data, "deliverables", fallback: default-data.deliverables)
#let terms = get_list(data, "terms", fallback: default-data.terms)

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
      get_str(t, "tier"),
      get_str(t, "label"),
      get_str(t, "scope"),
      get_str(t, "amount"),
      if type(t) == dictionary and t.at("selected", default: false) == true { "SELECTED" } else { "Option" },
    )),
  )
}

#section_bar("02", "Itemized BOM, Labor & Commercial Summary")

#let table_rows = (
  ..line_items.map(li => (
    get_str(li, "item"),
    get_str(li, "category"),
    get_str(li, "qty"),
    get_str(li, "unit_rate"),
    get_str(li, "line_total"),
  )),
  ("Subtotal (BOM + Labor)", "Subtotal", "-", "-", subtotal),
  ..credits.map(cr => (
    get_str(cr, "label", fallback: "Courtesy / Tier Credit"),
    "Credit",
    "-",
    "-",
    get_str(cr, "amount", fallback: "$0.00"),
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
      - #text(font: body_stack, size: 8.5pt, fill: brand_text)[#(if d == none { "" } else { str(d) })]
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
      get_str(tm, "clause"),
      get_str(tm, "detail"),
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
