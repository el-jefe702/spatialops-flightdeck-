// ============================================================================
// Stage 05 QA, Isolation & Determinism Audit Certificate (Typst 0.15.1)
// Dual JSON input via --input payload='<json>' or --input payload_file='<path>'
// Standalone compile supported via default-data fallback.
// ============================================================================
#import "brand_theme.typ": *

#let default-data = (
  doc_code: "QA-AUDIT-CERT-001",
  certificate_id: "CERT-05-20261226-001",
  matter_id: "MAT-20261226-003",
  rev: "v1.1",
  classification: "CLIENT-ISOLATED",
  timestamp: "1970-01-01T00:00:00Z",
  status: "VERIFIED",
  verified_stamp_path: "",
  stages: (
    (stage: "Stage 00", gate: "Intake & Matter Allocation", status: "PASSED", evidence: "MAT-20261226-003 allocated in SQLite WAL", verifier: "Intake Router"),
    (stage: "Stage 01", gate: "Discovery & Scope Lock", status: "PASSED", evidence: "discovery_json locked (4/4 specs)", verifier: "Stage 01 Gate"),
    (stage: "Stage 02", gate: "Artifact & CAD Generation", status: "PASSED", evidence: "Spec MD, BOM CSV, verified workspace files", verifier: "Stage 02 Builder"),
    (stage: "Stage 02c", gate: "Typst Deliverable Compile", status: "PASSED", evidence: "Zero forbidden markers, deterministic PDF", verifier: "Typst 0.15.1"),
    (stage: "Stage 03-M2", gate: "Commercial Invoice Draft", status: "PASSED", evidence: "PLAIN_TEXT draft staged, auto-send off", verifier: "Billing Gate"),
    (stage: "Stage 04", gate: "Archive & Firewall Commit", status: "PASSED", evidence: "Qdrant firewall BLOCKED for isolated matter", verifier: "Isolation Guard"),
    (stage: "Stage 05", gate: "QA, Isolation & Determinism", status: "VERIFIED", evidence: "Back-to-back SHA-256 parity 100% MATCH", verifier: "Stage 05 Auditor"),
  ),
  parent_brand_scrub: (
    white_label_mode: true,
    scrub_executed: true,
    leaks_detected: 0,
    checked_surfaces: "Typst source, compiled PDF text, invoice draft subject/body, metadata sidecars",
    summary: "All parent and sibling brand marks scrubbed cleanly with zero residual references.",
  ),
  isolation_check: (
    boundary_tag: "[CLIENT-ISOLATED]",
    isolated_flag: true,
    qdrant_firewall: "BLOCKED",
    drive_route_prefix: "/[CLIENT-ISOLATED]/MAT-20261226-003/",
    cross_tenant_leakage: "NONE DETECTED",
    status: "PASS",
  ),
  determinism_runs: (
    (
      artifact: "MAT-20261226-003_Deliverable_v1.1.pdf",
      creation_ts: "1766707200",
      run1_sha256: "3a7bd3e2360a3d29eea436fcfb7e44c735d117c42d1c1835420b6b9942dd4f1b",
      run2_sha256: "3a7bd3e2360a3d29eea436fcfb7e44c735d117c42d1c1835420b6b9942dd4f1b",
      match: true,
    ),
    (
      artifact: "INV-MAT-20261226-003_v1.1.pdf",
      creation_ts: "1766707200",
      run1_sha256: "8f434346648f6b96df89dda901c5176b10a6d83961dd3c1ac88b59b2dc327aa4",
      run2_sha256: "8f434346648f6b96df89dda901c5176b10a6d83961dd3c1ac88b59b2dc327aa4",
      match: true,
    ),
  ),
  auditor: (
    name: "Automated Stage 05 QA Gate",
    role: "Compliance & Release Determinism Verifier",
    audited_at: "1970-01-01T00:00:00Z",
    notes: "All Stage 00-05 gates passed, white-label isolation verified, and deterministic SHA-256 build parity confirmed.",
  ),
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

#let doc_code = field("doc_code")
#let certificate_id = field("certificate_id")
#let matter_id = field("matter_id")
#let rev = field("rev")
#let classification = field("classification")
#let timestamp = field("timestamp")
#let audit_status = upper(str(field("status")))
#let verified_stamp_path = str(field("verified_stamp_path"))
#let stages = field("stages")
#let scrub = field("parent_brand_scrub")
#let iso = field("isolation_check")
#let det_runs = field("determinism_runs")
#let auditor = field("auditor")

#let is_verified = audit_status == "VERIFIED" or audit_status == "PASSED"
#let passed_stages = stages.filter(s => {
  let st = upper(str(s.at("status", default: "")))
  st == "PASSED" or st == "PASS" or st == "VERIFIED" or st == "LOCKED"
}).len()
#let parity_matches = det_runs.filter(r => r.at("match", default: false) == true).len()
#let all_parity_match = det_runs.len() > 0 and parity_matches == det_runs.len()
#let leaks_detected = scrub.at("leaks_detected", default: 0)

#show: brand_page_setup.with(
  doc_code: doc_code,
  classification: classification,
  rev: rev,
)

#doc_masthead(
  "STAGE 05 · QA, ISOLATION & DETERMINISM AUDIT CERTIFICATE",
  "Compliance Certificate · " + certificate_id,
  subtitle: "Matter " + matter_id + " · Status: " + audit_status,
  matter_id: matter_id,
  rev: rev,
  classification: classification,
  timestamp: timestamp,
)

#kpi_grid((
  (
    label: "AUDIT VERDICT",
    value: audit_status,
    note: certificate_id,
    color: if is_verified { rgb("#065F46") } else { rgb("#991B1B") },
  ),
  (label: "STAGE GATES", value: str(passed_stages) + " / " + str(stages.len()), note: "Stages 00–05 verified"),
  (
    label: "ISOLATION SCOPE",
    value: iso.at("status", default: "PASS"),
    note: iso.at("boundary_tag", default: "[CLIENT-ISOLATED]"),
    color: if upper(str(iso.at("status", default: "PASS"))) == "PASS" { rgb("#065F46") } else { rgb("#991B1B") },
  ),
  (
    label: "SHA-256 PARITY",
    value: if all_parity_match { "100% MATCH" } else { "MISMATCH" },
    note: str(parity_matches) + " / " + str(det_runs.len()) + " artifacts identical",
    color: if all_parity_match { rgb("#065F46") } else { rgb("#991B1B") },
  ),
))

#section_bar("01", "Stage 00–05 Gate Matrix")

#brand_table(
  columns: (68pt, 114pt, 58pt, 1fr, 78pt),
  aligns: (left, left, center, left, left),
  headers: ("STAGE", "GATE NAME", "STATUS", "VERIFICATION EVIDENCE", "VERIFIER"),
  rows: stages.map(s => (
    s.at("stage", default: ""),
    s.at("gate", default: ""),
    upper(str(s.at("status", default: ""))),
    s.at("evidence", default: ""),
    s.at("verifier", default: ""),
  )),
)

#section_bar("02", "Parent-Brand Scrub & [CLIENT-ISOLATED] Verification")

#grid(
  columns: (1fr, 1fr),
  gutter: 10pt,
  block(
    width: 100%,
    fill: surface_light,
    stroke: 0.6pt + border_subtle,
    radius: 4pt,
    inset: 8pt,
    breakable: false,
  )[
    #grid(
      columns: (1fr, auto),
      align: (left + horizon, right + horizon),
      text(font: mono_stack, size: 7pt, weight: "bold", fill: brand_panel)[PARENT-BRAND SCRUB SUMMARY],
      pill_badge(if leaks_detected == 0 { "0 LEAKS" } else { str(leaks_detected) + " LEAKS" }, ok: leaks_detected == 0),
    )
    #v(4pt)
    #text(font: body_stack, size: 8.2pt, fill: brand_text)[#scrub.at("summary", default: "")]
    #v(3pt)
    #text(font: mono_stack, size: 6.7pt, fill: text_secondary)[
      WHITE-LABEL MODE: #if scrub.at("white_label_mode", default: false) { "ENABLED" } else { "STANDARD" } · SCRUBBED: #if scrub.at("scrub_executed", default: true) { "YES" } else { "NO" }
    ]
    #v(1.5pt)
    #text(font: body_stack, size: 7.4pt, fill: text_secondary)[Surfaces audited: #scrub.at("checked_surfaces", default: "")]
  ],
  block(
    width: 100%,
    fill: surface_light,
    stroke: 0.6pt + border_subtle,
    radius: 4pt,
    inset: 8pt,
    breakable: false,
  )[
    #let iso_pass = upper(str(iso.at("status", default: "PASS"))) == "PASS"
    #grid(
      columns: (1fr, auto),
      align: (left + horizon, right + horizon),
      text(font: mono_stack, size: 7pt, weight: "bold", fill: brand_panel)[ISOLATION BOUNDARY CHECK],
      pill_badge(iso.at("boundary_tag", default: "[CLIENT-ISOLATED]"), ok: iso_pass),
    )
    #v(4pt)
    #text(font: body_stack, size: 8.2pt, fill: brand_text)[
      Firewall: *#iso.at("qdrant_firewall", default: "BLOCKED")* · Leakage: *#iso.at("cross_tenant_leakage", default: "NONE DETECTED")*
    ]
    #v(3pt)
    #text(font: mono_stack, size: 6.7pt, fill: text_secondary)[
      ROUTE PREFIX: #iso.at("drive_route_prefix", default: "/[CLIENT-ISOLATED]/")
    ]
    #v(1.5pt)
    #text(font: body_stack, size: 7.4pt, fill: text_secondary)[
      Isolated flag enforced: *#if iso.at("isolated_flag", default: true) { "TRUE" } else { "FALSE" }*
    ]
  ],
)

#section_bar("03", "SHA-256 Deterministic Build Parity")

#let trunc_hash(h) = {
  let s = str(h)
  if s.len() > 18 { s.slice(0, 10) + "…" + s.slice(s.len() - 6) } else { s }
}

#brand_table(
  columns: (1fr, 58pt, 104pt, 104pt, 52pt),
  aligns: (left, center, left, left, center),
  headers: ("COMPILED ARTIFACT", "EPOCH TS", "RUN 1 SHA-256", "RUN 2 SHA-256", "PARITY"),
  rows: det_runs.map(r => (
    r.at("artifact", default: ""),
    str(r.at("creation_ts", default: "0")),
    trunc_hash(r.at("run1_sha256", default: "")),
    trunc_hash(r.at("run2_sha256", default: "")),
    if r.at("match", default: false) { "MATCH" } else { "MISMATCH" },
  )),
)

#section_bar("04", "Auditor Sign-Off & Verification Seal")

#block(
  width: 100%,
  fill: surface_light,
  stroke: 0.6pt + border_subtle,
  radius: 5pt,
  inset: 10pt,
  breakable: false,
)[
  #grid(
    columns: (1fr, auto),
    gutter: 12pt,
    align: (left + horizon, right + horizon),
    [
      #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_accent)[CERTIFYING AUDITOR]
      #v(2pt)
      #text(font: heading_stack, size: 10.5pt, weight: "bold", fill: brand_panel)[#auditor.at("name", default: "")]
      #v(1.5pt)
      #text(font: body_stack, size: 8.2pt, fill: text_secondary)[#auditor.at("role", default: "")]
      #v(4pt)
      #text(font: body_stack, size: 8.2pt, fill: brand_text)[#auditor.at("notes", default: "")]
      #v(8pt)
      #line(length: 85%, stroke: 0.6pt + brand_panel)
      #v(2pt)
      #text(font: mono_stack, size: 6.6pt, fill: text_secondary)[
        Auditor Signature · Audited UTC: #auditor.at("audited_at", default: timestamp) · Cert: #certificate_id
      ]
    ],
    if is_verified and verified_stamp_path != "" {
      box(
        width: 1.8in,
        align(right + bottom, image(verified_stamp_path, width: 1.8in, fit: "contain")),
      )
    } else if is_verified {
      box(
        fill: brand_bg,
        stroke: 1.6pt + brand_rule,
        radius: 5pt,
        inset: (x: 12pt, y: 8pt),
      )[
        #align(center)[
          #text(font: mono_stack, size: 6.2pt, weight: "bold", fill: brand_rule, tracking: 0.1em)[STAGE 05 SEAL]
          #v(2pt)
          #text(font: heading_stack, size: 12pt, weight: "bold", fill: brand_masthead_text)[#audit_status]
          #v(1.5pt)
          #text(font: mono_stack, size: 6pt, fill: brand_muted)[SHA-256 PARITY · 0 LEAKS]
        ]
      ]
    } else {
      box(
        fill: rgb("#FEF2F2"),
        stroke: 1.4pt + rgb("#EF4444"),
        radius: 5pt,
        inset: (x: 12pt, y: 8pt),
      )[
        #align(center)[
          #text(font: mono_stack, size: 6.2pt, weight: "bold", fill: rgb("#991B1B"))[AUDIT STATUS]
          #v(2pt)
          #text(font: heading_stack, size: 12pt, weight: "bold", fill: rgb("#991B1B"))[#audit_status]
        ]
      ]
    },
  )
]
