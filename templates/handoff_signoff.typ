// ============================================================================
// Stage 04 — Client Handoff & Acceptance Sign-Off Pack (Typst 0.15.1)
// Reuses templates/brand_theme.typ helpers & multi-brand sys.inputs tokens.
// Supports:
//   --input payload='<json string>'
//   --input payload_file='/path/to/payload.json'
//   Standalone compilation with built-in default-data fallback.
// ============================================================================

#import "brand_theme.typ": *

#let default-data = (
  matter_id: "MAT-20261225-003",
  handoff_id: "HND-MAT-20261225-003-v1.1",
  title: "Client Handoff & Final Acceptance Pack",
  subtitle: "Stage 04 Verified Deliverables, Checksums & Sign-Off",
  rev: "v1.1",
  classification: "CLIENT-ISOLATED",
  timestamp: "1970-01-01T00:00:00Z",
  client_name: "Meridian Field Operations",
  client_contact: "Operations Engineering Lead",
  provider_rep: "Delivery & QA Lead",
  handoff_summary: "All contracted deliverables for this matter have been compiled, verified against Stage 01 locked specifications, and packaged with deterministic SHA-256 integrity checksums for client acceptance.",
  kpis: (
    (label: "DELIVERABLE ARTIFACTS", value: "4 Verified", note: "Full SHA-256 manifest"),
    (label: "ACCEPTANCE TESTS", value: "4 / 4 PASS", note: "100% gate compliance"),
    (label: "ISOLATION AUDIT", value: "CLIENT-ISOLATED", note: "Zero cross-matter leakage"),
    (label: "WARRANTY WINDOW", value: "90 Days", note: "Workmanship & defect coverage"),
  ),
  artifacts: (
    (
      name: "MAT-20261225-003_Deliverable_v1.1.pdf",
      scope: "WORKSPACE",
      size: "148,920 B",
      sha256: "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    ),
    (
      name: "MAT-20261225-003_Spec_v1.1.md",
      scope: "WORKSPACE",
      size: "6,412 B",
      sha256: "8f434346648f6b96df89dda901c5176b10a6d83961dd3c1ac88b59b2dc327aa4",
    ),
    (
      name: "MAT-20261225-003_BOM_Pricing_v1.1.csv",
      scope: "WORKSPACE",
      size: "1,840 B",
      sha256: "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae",
    ),
    (
      name: "MAT-20261225-003_Enclosure_v1.1.scad",
      scope: "WORKSPACE",
      size: "9,105 B",
      sha256: "4e07408562bedb8b60ce05c1decfe3ad16b72230967de01f640b7e4729b49fce",
    ),
  ),
  acceptance_tests: (
    (
      id: "AT-01",
      gate: "Dimensional Tolerance Check",
      criteria: "Outer envelope within +/-0.20mm of SPEC-02",
      result: "Max deviation +0.11mm",
      status: "PASS",
    ),
    (
      id: "AT-02",
      gate: "I/O & Fastener Fit Verification",
      criteria: "All M3 inserts & rear I/O ports seat cleanly",
      result: "4/4 inserts & ports verified",
      status: "PASS",
    ),
    (
      id: "AT-03",
      gate: "Deterministic Build Parity",
      criteria: "Back-to-back PDF builds yield identical SHA-256",
      result: "Byte-identical digest confirmed",
      status: "PASS",
    ),
    (
      id: "AT-04",
      gate: "Client Isolation & Brand Audit",
      criteria: "Zero forbidden markers or cross-entity leaks",
      result: "Clean audit (0 findings)",
      status: "PASS",
    ),
  ),
  warranty_window: "90 Calendar Days from Final Acceptance",
  support_window: "30 Calendar Days of Post-Handoff Technical Support (Business Hours, 1 Business Day Response SLA)",
  warranty_terms: (
    (clause: "Workmanship & Defect Coverage", detail: "Provider warrants fabricated deliverables and documentation against material defects in workmanship for 90 calendar days following client sign-off."),
    (clause: "Post-Handoff Support Window", detail: "Includes 30 calendar days of configuration Q&A, checksum re-verification, and minor documentation clarifications via the designated support channel."),
    (clause: "Exclusions & Modifications", detail: "Warranty excludes damage resulting from unauthorized field modifications, operating outside rated thermal/power limits, or third-party component failures."),
    (clause: "Artifact Retention & Custody", detail: "Client assumes operational custody of all delivered artifacts listed in Section 01 upon execution of this sign-off pack."),
  ),
  signoff_statement: "By signing below, the Client acknowledges receipt of the verified deliverables listed in Section 01, confirms satisfactory completion of the acceptance criteria in Section 02, and accepts the warranty and support terms in Section 03.",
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
#let handoff_id = get_str(data, "handoff_id", fallback: "HND-" + matter_id)
#let doc_title = get_str(data, "title", fallback: default-data.title)
#let doc_subtitle = get_str(data, "subtitle", fallback: default-data.subtitle)
#let doc_rev = get_str(data, "rev", fallback: default-data.rev)
#let classification = get_str(data, "classification", fallback: default-data.classification)
#let build_ts = get_str(data, "timestamp", fallback: default-data.timestamp)
#let client_name = get_str(data, "client_name", fallback: default-data.client_name)
#let client_contact = get_str(data, "client_contact", fallback: default-data.client_contact)
#let provider_rep = get_str(data, "provider_rep", fallback: default-data.provider_rep)
#let handoff_summary = get_str(data, "handoff_summary", fallback: default-data.handoff_summary)
#let warranty_window = get_str(data, "warranty_window", fallback: default-data.warranty_window)
#let support_window = get_str(data, "support_window", fallback: default-data.support_window)
#let signoff_statement = get_str(data, "signoff_statement", fallback: default-data.signoff_statement)

#let kpis = get_list(data, "kpis", fallback: default-data.kpis)
#let artifacts = get_list(data, "artifacts", fallback: default-data.artifacts)
#let acceptance_tests = get_list(data, "acceptance_tests", fallback: default-data.acceptance_tests)
#let warranty_terms = get_list(data, "warranty_terms", fallback: default-data.warranty_terms)

#show: brand_page_setup.with(
  doc_code: handoff_id,
  classification: classification,
  rev: doc_rev,
)

#doc_masthead(
  "STAGE 04 · CLIENT HANDOFF & ACCEPTANCE SIGN-OFF PACK",
  doc_title,
  subtitle: doc_subtitle,
  matter_id: matter_id,
  rev: doc_rev,
  classification: classification,
  timestamp: build_ts,
)

#if handoff_summary != "" {
  callout_box("HANDOFF EXECUTIVE SUMMARY", handoff_summary)
}

#if kpis.len() > 0 {
  kpi_grid(kpis)
}

#section_bar("01", "Deliverable & Artifact Manifest (SHA-256 Verified)")

#if artifacts.len() > 0 {
  brand_table(
    columns: (1.2fr, 62pt, 64pt, 1.25fr),
    aligns: (left, center, right, left),
    headers: ("ARTIFACT FILENAME", "SCOPE", "SIZE", "SHA-256 CHECKSUM"),
    rows: artifacts.map(a => {
      let digest = get_str(a, "sha256")
      let formatted_digest = if digest.len() == 64 {
        digest.slice(0, 32) + "\n" + digest.slice(32)
      } else {
        digest
      }
      (
        get_str(a, "name"),
        get_str(a, "scope", fallback: "WORKSPACE"),
        get_str(a, "size", fallback: "-"),
        text(font: mono_stack, size: 6.4pt, fill: brand_text)[#formatted_digest],
      )
    }),
  )
} else {
  callout_box("ARTIFACT MANIFEST", "No deliverable artifacts recorded for this matter yet.")
}

#section_bar("02", "Acceptance Test Summary & Verification Gates")

#if acceptance_tests.len() > 0 {
  brand_table(
    columns: (44pt, 108pt, 1fr, 104pt, 46pt),
    aligns: (left, left, left, left, center),
    headers: ("ID", "VERIFICATION GATE", "ACCEPTANCE CRITERIA", "OBSERVED RESULT", "STATUS"),
    rows: acceptance_tests.map(t => (
      get_str(t, "id", fallback: "AT"),
      get_str(t, "gate"),
      get_str(t, "criteria"),
      get_str(t, "result"),
      text(font: mono_stack, size: 7.4pt, weight: "bold", fill: brand_panel)[#get_str(t, "status", fallback: "PASS")],
    )),
  )
} else {
  callout_box("ACCEPTANCE TESTS", "No acceptance test records provided.")
}

#section_bar("03", "Warranty & Support Window Terms")

#block(width: 100%, breakable: false)[
  #grid(
    columns: (1fr, 1fr),
    gutter: 10pt,
    callout_box("WARRANTY COVERAGE", warranty_window),
    callout_box("SUPPORT WINDOW & SLA", support_window),
  )
]

#if warranty_terms.len() > 0 {
  brand_table(
    columns: (126pt, 1fr),
    aligns: (left, left),
    headers: ("WARRANTY / SUPPORT CLAUSE", "TERMS & OPERATIONAL BOUNDARIES"),
    rows: warranty_terms.map(w => (
      get_str(w, "clause"),
      get_str(w, "detail"),
    )),
  )
}

#section_bar("04", "Final Client & Provider Acceptance Sign-Off")

#block(
  width: 100%,
  fill: surface_light,
  stroke: 0.6pt + border_subtle,
  radius: 4pt,
  inset: 10pt,
  breakable: false,
)[
  #text(font: body_stack, size: 8.4pt, fill: text_secondary)[#signoff_statement]
  #v(10pt)
  #grid(
    columns: (1fr, 1fr),
    gutter: 18pt,
    [
      #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_panel)[CLIENT FINAL ACCEPTANCE · #client_name]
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
      #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_panel)[PROVIDER HANDOFF ATTESTATION · #brand_name]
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
