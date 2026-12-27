// ============================================================================
// Stage 01 — Discovery & Solution Architecture Brief (Typst 0.15.1)
// Reuses templates/brand_theme.typ helpers & multi-brand sys.inputs tokens.
// Supports:
//   --input payload='<json string>'
//   --input payload_file='/path/to/payload.json'
//   Standalone compilation with built-in default-data fallback.
// ============================================================================

#import "brand_theme.typ": *

#let default-data = (
  matter_id: "MAT-20261225-001",
  title: "Edge Telemetry Enclosure & Deployment Architecture",
  subtitle: "Stage 01 Discovery & Solution Architecture Brief",
  rev: "v1.1",
  classification: "CLIENT-ISOLATED",
  timestamp: "1970-01-01T00:00:00Z",
  client_name: "Meridian Field Operations",
  client_contact: "Operations Engineering Lead",
  provider_rep: "Lead Systems Architect",
  scope_brief: "Design, fabricate, and validate a compact edge-telemetry console enclosure with integrated thermal venting, serviceable rear I/O plate, and isolated deployment documentation.",
  discovery_notes: "All tolerances verified against mechanical envelope constraints; client-isolated artifact routing enforced across all downstream stages.",
  kpis: (
    (label: "DISCOVERY SPECS", value: "4 Locked", note: "SPEC-01 through SPEC-04"),
    (label: "ISOLATION BOUNDARY", value: "CLIENT-ISOLATED", note: "Zero shared vector egress"),
    (label: "TARGET DELIVERABLES", value: "4 Artifacts", note: "Spec, BOM, CAD, Verification PDF"),
    (label: "ARCHITECTURE STATUS", value: "READY FOR 03-M1", note: "Pending scope sign-off"),
  ),
  discovery_qa: (
    (
      id: "SPEC-01",
      question: "Core electronics, display size & mounting hardware?",
      answer: "Embedded compute module, 7-inch MIPI-DSI touchscreen, M3 brass heat-set inserts, removable rear service plate.",
    ),
    (
      id: "SPEC-02",
      question: "Outer enclosure envelope (W x D x H in mm) & bezel clearance?",
      answer: "210mm x 145mm x 52mm angled desk console; 165mm x 100mm active display window with 1.5mm perimeter clearance.",
    ),
    (
      id: "SPEC-03",
      question: "I/O cutouts, thermal venting & environmental constraints?",
      answer: "Rear USB-C power/data, recessed Ethernet jack, passive top/bottom convection louvers rated for 0C to 45C indoor duty.",
    ),
    (
      id: "SPEC-04",
      question: "Material, fabrication method & surface finish?",
      answer: "ASA matte textured enclosure (3.0mm wall thickness), chamfered front bezel, bead-blasted aluminum rear access plate.",
    ),
  ),
  environment_constraints: (
    (category: "Site & Mounting", constraint: "Benchtop / control-room console placement", requirement: "Non-slip silicone feet; 18-degree viewing tilt; rear cable strain relief."),
    (category: "Power & Thermal", constraint: "5V/3A USB-C PD continuous operation", requirement: "Passive louver airflow maintaining internal delta-T under 12C."),
    (category: "Security & Isolation", constraint: "Client-isolated matter firewall", requirement: "Local-only artifact storage; zero external telemetry or shared embeddings."),
    (category: "Serviceability", constraint: "Field-replaceable compute & display", requirement: "Tool-accessible rear plate with 4x M3 machine screws into brass inserts."),
  ),
  architecture_overview: "The proposed architecture separates the mechanical shell into two interlocked assemblies: a front bezel housing with integrated display bosses and a rigid rear chassis plate carrying I/O pass-throughs and mounting points. All geometry is parametrically driven to support rapid revision parity between CAD, BOM, and assembly documentation.",
  deliverables: (
    (id: "DEL-01", name: "Locked Engineering Specification", format: "Markdown + PDF", gate: "Stage 01 / 02a"),
    (id: "DEL-02", name: "Parametric CAD & Manufacturing Package", format: "SCAD / STL / SVG", gate: "Stage 02b"),
    (id: "DEL-03", name: "Itemized BOM & Commercial Schedule", format: "CSV + Quote/SOW", gate: "Stage 03-M1"),
    (id: "DEL-04", name: "Verified Handoff & Checksum Pack", format: "PDF + SHA-256", gate: "Stage 04"),
  ),
  risks_dependencies: (
    (id: "RSK-01", severity: "MEDIUM", item: "Display ribbon bend radius clearance", mitigation: "Validate 1:1 cardboard/3D fit-check fixture prior to final production run."),
    (id: "DEP-01", severity: "HIGH", item: "Client confirmation of final PCB revision", mitigation: "Freeze PCB mechanical drawing before releasing Stage 02b fabrication files."),
    (id: "RSK-02", severity: "LOW", item: "Lead-time variance on anodized aluminum plate", mitigation: "Maintain pre-qualified ASA rear-plate fallback option with identical bolt pattern."),
  ),
  in_scope: (
    "Discovery specification lock (SPEC-01 through SPEC-04) and architectural baseline.",
    "Parametric enclosure CAD, fit-check drawings, and itemized BOM / labor estimate.",
    "Deterministic PDF deliverables with SHA-256 verification sidecars.",
  ),
  out_of_scope: (
    "Custom PCB schematic redesign, UL/FCC regulatory lab certification, or firmware authoring.",
    "On-site electrical wiring modifications outside the defined benchtop console envelope.",
  ),
  signoff_statement: "By signing below, both parties confirm that the discovery specifications, environment constraints, proposed architecture, and scope boundaries documented in this brief accurately represent the Stage 01 baseline required to proceed to commercial quoting (Stage 03-M1).",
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
#let doc_title = get_str(data, "title", fallback: default-data.title)
#let doc_subtitle = get_str(data, "subtitle", fallback: default-data.subtitle)
#let doc_rev = get_str(data, "rev", fallback: default-data.rev)
#let classification = get_str(data, "classification", fallback: default-data.classification)
#let build_ts = get_str(data, "timestamp", fallback: default-data.timestamp)
#let scope_brief = get_str(data, "scope_brief", fallback: default-data.scope_brief)
#let discovery_notes = get_str(data, "discovery_notes", fallback: "")
#let arch_overview = get_str(data, "architecture_overview", fallback: default-data.architecture_overview)
#let client_name = get_str(data, "client_name", fallback: default-data.client_name)
#let client_contact = get_str(data, "client_contact", fallback: default-data.client_contact)
#let provider_rep = get_str(data, "provider_rep", fallback: default-data.provider_rep)
#let signoff_statement = get_str(data, "signoff_statement", fallback: default-data.signoff_statement)

#let kpis = get_list(data, "kpis", fallback: default-data.kpis)
#let discovery_qa = get_list(data, "discovery_qa", fallback: default-data.discovery_qa)
#let env_constraints = get_list(data, "environment_constraints", fallback: default-data.environment_constraints)
#let deliverables = get_list(data, "deliverables", fallback: default-data.deliverables)
#let risks = get_list(data, "risks_dependencies", fallback: default-data.risks_dependencies)
#let in_scope = get_list(data, "in_scope", fallback: default-data.in_scope)
#let out_of_scope = get_list(data, "out_of_scope", fallback: default-data.out_of_scope)

#show: brand_page_setup.with(
  doc_code: matter_id + " DISCOVERY BRIEF",
  classification: classification,
  rev: doc_rev,
)

#doc_masthead(
  "STAGE 01 · DISCOVERY & SOLUTION ARCHITECTURE BRIEF",
  doc_title,
  subtitle: doc_subtitle,
  matter_id: matter_id,
  rev: doc_rev,
  classification: classification,
  timestamp: build_ts,
)

#if kpis.len() > 0 {
  kpi_grid(kpis)
}

#section_bar("01", "Executive Scope & Locked Discovery Q&A")

#if scope_brief != "" {
  callout_box("EXECUTIVE SCOPE BRIEF", scope_brief)
}

#if discovery_qa.len() > 0 {
  brand_table(
    columns: (62pt, 1fr, 1.25fr),
    aligns: (left, left, left),
    headers: ("SPEC ID", "DISCOVERY QUESTION", "LOCKED SPECIFICATION ANSWER"),
    rows: discovery_qa.map(q => (
      get_str(q, "id", fallback: "SPEC"),
      get_str(q, "question"),
      get_str(q, "answer"),
    )),
  )
} else {
  callout_box("DISCOVERY Q&A", "No structured discovery specification records supplied.")
}

#if discovery_notes != "" {
  v(4pt)
  callout_box("ENGINEERING NOTES", discovery_notes)
}

#section_bar("02", "Site & Environment Constraints")

#if env_constraints.len() > 0 {
  brand_table(
    columns: (96pt, 1fr, 1.25fr),
    aligns: (left, left, left),
    headers: ("DOMAIN", "OBSERVED CONSTRAINT", "DESIGN & COMPLIANCE REQUIREMENT"),
    rows: env_constraints.map(c => (
      get_str(c, "category", fallback: "General"),
      get_str(c, "constraint"),
      get_str(c, "requirement"),
    )),
  )
} else {
  callout_box("ENVIRONMENT CONSTRAINTS", "Standard controlled indoor operating envelope assumed.")
}

#section_bar("03", "Proposed Solution Architecture & Deliverables")

#if arch_overview != "" {
  callout_box("SOLUTION ARCHITECTURE OVERVIEW", arch_overview)
}

#if deliverables.len() > 0 {
  brand_table(
    columns: (58pt, 1.2fr, 100pt, 96pt),
    aligns: (left, left, left, left),
    headers: ("ID", "PROPOSED DELIVERABLE", "FORMAT / ARTIFACT", "ACCEPTANCE GATE"),
    rows: deliverables.map(d => (
      get_str(d, "id", fallback: "DEL"),
      get_str(d, "name"),
      get_str(d, "format"),
      get_str(d, "gate"),
    )),
  )
}

#section_bar("04", "Risks, Dependencies & Assumptions")

#if risks.len() > 0 {
  brand_table(
    columns: (56pt, 66pt, 1fr, 1.2fr),
    aligns: (left, center, left, left),
    headers: ("ID", "SEVERITY", "RISK / DEPENDENCY", "MITIGATION & OWNER ACTION"),
    rows: risks.map(r => (
      get_str(r, "id", fallback: "RSK"),
      get_str(r, "severity", fallback: "MEDIUM"),
      get_str(r, "item"),
      get_str(r, "mitigation"),
    )),
  )
} else {
  callout_box("RISK REGISTER", "No critical blockers or external dependencies flagged at Stage 01.")
}

#section_bar("05", "Scope Boundary & Authorization Sign-Off")

#grid(
  columns: (1fr, 1fr),
  gutter: 10pt,
  block(
    width: 100%,
    fill: surface_light,
    stroke: (top: 2pt + brand_rule, rest: 0.5pt + border_subtle),
    radius: 4pt,
    inset: 9pt,
    breakable: false,
  )[
    #text(font: mono_stack, size: 7pt, weight: "bold", fill: brand_panel, tracking: 0.05em)[INCLUDED IN SCOPE]
    #v(4pt)
    #for item in in_scope [
      - #text(font: body_stack, size: 8.5pt, fill: brand_text)[#(if item == none { "" } else { str(item) })]
    ]
  ],
  block(
    width: 100%,
    fill: surface_light,
    stroke: (top: 2pt + brand_accent, rest: 0.5pt + border_subtle),
    radius: 4pt,
    inset: 9pt,
    breakable: false,
  )[
    #text(font: mono_stack, size: 7pt, weight: "bold", fill: brand_accent, tracking: 0.05em)[EXPLICITLY OUT OF SCOPE]
    #v(4pt)
    #for item in out_of_scope [
      - #text(font: body_stack, size: 8.5pt, fill: brand_text)[#(if item == none { "" } else { str(item) })]
    ]
  ],
)

#v(6pt)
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
      #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_panel)[CLIENT AUTHORIZATION · #client_name]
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
      #text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_panel)[PROVIDER AUTHORIZATION · #brand_name]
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
