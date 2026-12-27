// ============================================================================
// FieldIT / White-Label Field Dispatch & Cutover Runsheet (Typst 0.15.1)
// Dual JSON input via --input payload='<json>' or --input payload_file='<path>'
// Standalone compile supported via default-data fallback.
// ============================================================================
#import "brand_theme.typ": *

#let default-data = (
  doc_code: "FIELD-RUNSHEET-001",
  matter_id: "MAT-20261226-002",
  rev: "v1.0",
  classification: "CLIENT-ISOLATED",
  timestamp: "1970-01-01T00:00:00Z",
  dispatch_title: "IDF Switch Refresh & Off-Hours Cutover Runsheet",
  site_name: "Site A — Regional Operations Suite",
  site_code: "SLC-IDF-02",
  site_address: "420 E South Temple, Suite 310, Salt Lake City, UT 84111",
  closet_location: "Floor 3 · North Telecom Closet (IDF-3N)",
  rack_position: "Rack R01 · Units U18–U24 (2-Post 45U Open Frame)",
  access_instructions: "Check in with Building Security Desk (Photo ID required); request IDF-3N keycard #K-14. Escort required after 19:00 local.",
  maintenance_window: "Saturday 22:00 – Sunday 02:00 MST (4h approved)",
  power_ups_notes: "Dual 20A NEMA 5-20R circuits on Smart-UPS 3000VA (current load 38%, headroom 62%). Verify rear exhaust clearance >= 18 in.",
  contacts: (
    (role: "Lead Field Engineer", name: "Jordan Reyes", phone: "+1 (801) 555-0142", channel: "NOC-Bridge #401", tier: "L1 On-Site"),
    (role: "Remote Network Ops", name: "Priya Nair", phone: "+1 (801) 555-0198", channel: "noc@itfieldservices.example", tier: "L2 Escalation"),
    (role: "Client Site Facilities", name: "Marcus Holt", phone: "+1 (801) 555-0117", channel: "Security Desk Ext. 440", tier: "Access / Power"),
    (role: "Incident Commander", name: "Elena Vance", phone: "+1 (801) 555-0101", channel: "On-Call Pager #09", tier: "L3 Rollback Auth"),
  ),
  vlans: (
    (vlan_id: "10", name: "MGMT_INFRA", subnet: "10.20.10.0/24", gateway: "10.20.10.1", allocation: "Static", purpose: "Switch, AP & UPS out-of-band management"),
    (vlan_id: "20", name: "CORP_DATA", subnet: "10.20.20.0/23", gateway: "10.20.20.1", allocation: "DHCP", purpose: "Workstations, printers & wired conference rooms"),
    (vlan_id: "30", name: "VOICE_SIP", subnet: "10.20.30.0/24", gateway: "10.20.30.1", allocation: "DHCP + LLDP-MED", purpose: "Desk VoIP handsets (QoS DSCP EF)"),
    (vlan_id: "40", name: "SEC_CAM_IOT", subnet: "10.20.40.0/24", gateway: "10.20.40.1", allocation: "Static", purpose: "Isolated PoE+ cameras & badge readers"),
  ),
  poe_ports: (
    (port: "Gi1/0/1", drop: "PP1-01", device: "AP-3N-LOBBY (Wi-Fi 6E)", vlans: "10(U), 20(T)", poe_w: "22.5 W", speed: "2.5G / Full"),
    (port: "Gi1/0/2", drop: "PP1-02", device: "AP-3N-CONF (Wi-Fi 6E)", vlans: "10(U), 20(T)", poe_w: "22.5 W", speed: "2.5G / Full"),
    (port: "Gi1/0/3", drop: "PP1-03", device: "CAM-3N-ENTRY (4K Dome)", vlans: "40(U)", poe_w: "14.2 W", speed: "1G / Full"),
    (port: "Gi1/0/4", drop: "PP1-04", device: "VOIP-RECEPT-01", vlans: "20(U), 30(V)", poe_w: "6.8 W", speed: "1G / Full"),
    (port: "Te1/1/1", drop: "FO-MDF-A", device: "MDF Core Uplink (10G-SR)", vlans: "Trunk 10,20,30,40", poe_w: "0.0 W", speed: "10G / Full"),
  ),
  cutover_steps: (
    (done: false, step: "CUT-01", target_time: "22:00", action: "Capture pre-cutover MAC/ARP tables, LLDP neighbors & rack photos", owner: "On-Site Tech", verify: "Baseline logs archived"),
    (done: false, step: "CUT-02", target_time: "22:20", action: "Verify staged switch config hash, firmware parity & UPS power feed", owner: "Remote NOC", verify: "SHA-256 config match"),
    (done: false, step: "CUT-03", target_time: "22:45", action: "Rack new PoE+ switch in U20, connect dual PSUs & 10G fiber uplink", owner: "On-Site Tech", verify: "Te1/1/1 link up, STP root ok"),
    (done: false, step: "CUT-04", target_time: "23:10", action: "Migrate Cat6A patch cables PP1-01..PP1-24 per port map with labels", owner: "On-Site Tech", verify: "PoE+ draw < 70% budget"),
    (done: false, step: "CUT-05", target_time: "23:45", action: "Run DHCP, DNS, VoIP call, Wi-Fi roaming & camera stream tests", owner: "On-Site + NOC", verify: "100% endpoints online"),
    (done: false, step: "CUT-06", target_time: "00:30", action: "Capture post-cutover rack photos, update CMDB & obtain sign-off", owner: "Lead Engineer", verify: "Handoff packet signed"),
  ),
  rollback_trigger: "Initiate immediate rollback if 10G uplink fails to stabilize within 15 minutes, PoE+ budget faults occur, or >10% of critical endpoints remain unreachable at T+90 minutes (23:30 MST).",
  rollback_steps: (
    (done: false, step: "RB-01", action: "Notify Incident Commander & NOC Bridge of rollback decision and timestamp."),
    (done: false, step: "RB-02", action: "Move 10G fiber uplink (FO-MDF-A) back to legacy switch in U22."),
    (done: false, step: "RB-03", action: "Re-patch Cat6A drops PP1-01..PP1-24 to legacy switch ports using pre-cutover labels."),
    (done: false, step: "RB-04", action: "Confirm management reachability, DHCP leases, and VoIP dial tone across all VLANs."),
    (done: false, step: "RB-05", action: "Power down new switch cleanly, document root cause & schedule follow-up window."),
  ),
)

#let _raw_payload = sys.inputs.at("payload", default: "").trim()
#let _raw_payload_file = sys.inputs.at("payload_file", default: "").trim()
#let _parsed_data = if _raw_payload != "" {
  json(bytes(_raw_payload))
} else if _raw_payload_file != "" {
  json(_raw_payload_file)
} else {
  default-data
}
#let data = if type(_parsed_data) == dictionary { _parsed_data } else { default-data }

#let checkbox_cell(done) = {
  let is_done = done == true
  box(
    width: 9pt,
    height: 9pt,
    stroke: 0.9pt + brand_panel,
    fill: if is_done { brand_panel } else { white },
    radius: 1.5pt,
  )[
    #if is_done [
      #align(center + horizon, text(font: mono_stack, size: 6.5pt, weight: "bold", fill: brand_masthead_text)[X])
    ]
  ]
}

#let doc_code = get_str(data, "doc_code", fallback: default-data.doc_code)
#let matter_id = get_str(data, "matter_id", fallback: default-data.matter_id)
#let rev = get_str(data, "rev", fallback: default-data.rev)
#let classification = get_str(data, "classification", fallback: default-data.classification)
#let timestamp = get_str(data, "timestamp", fallback: default-data.timestamp)
#let dispatch_title = get_str(data, "dispatch_title", fallback: default-data.dispatch_title)
#let site_name = get_str(data, "site_name", fallback: default-data.site_name)
#let site_code = get_str(data, "site_code", fallback: default-data.site_code)
#let site_address = get_str(data, "site_address", fallback: default-data.site_address)
#let closet_location = get_str(data, "closet_location", fallback: default-data.closet_location)
#let rack_position = get_str(data, "rack_position", fallback: default-data.rack_position)
#let access_instructions = get_str(data, "access_instructions", fallback: default-data.access_instructions)
#let maintenance_window = get_str(data, "maintenance_window", fallback: default-data.maintenance_window)
#let power_ups_notes = get_str(data, "power_ups_notes", fallback: default-data.power_ups_notes)
#let contacts = get_list(data, "contacts", fallback: default-data.contacts)
#let vlans = get_list(data, "vlans", fallback: default-data.vlans)
#let poe_ports = get_list(data, "poe_ports", fallback: default-data.poe_ports)
#let cutover_steps = get_list(data, "cutover_steps", fallback: default-data.cutover_steps)
#let rollback_trigger = get_str(data, "rollback_trigger", fallback: default-data.rollback_trigger)
#let rollback_steps = get_list(data, "rollback_steps", fallback: default-data.rollback_steps)

#show: brand_page_setup.with(
  doc_code: doc_code,
  classification: classification,
  rev: rev,
)

#doc_masthead(
  "FIELD DISPATCH · OFF-HOURS CUTOVER RUNSHEET",
  dispatch_title,
  subtitle: site_name + " (" + site_code + ")",
  matter_id: matter_id,
  rev: rev,
  classification: classification,
  timestamp: timestamp,
)

#kpi_grid((
  (label: "SITE CODE", value: site_code, note: closet_location),
  (label: "VLANS MAPPED", value: str(vlans.len()), note: "Segmented L2/L3 plan"),
  (label: "POE+ PORTS", value: str(poe_ports.len()), note: "Labeled patch drops"),
  (label: "CUTOVER STEPS", value: str(cutover_steps.len()), note: str(rollback_steps.len()) + " rollback checks"),
))

#section_bar("01", "Site & Rack / Closet Access Details")

#brand_table(
  columns: (118pt, 1fr),
  aligns: (left, left),
  headers: ("SITE PARAMETER", "DISPATCH SPECIFICATION"),
  rows: (
    ("Site Name & Code", site_name + " · " + site_code),
    ("Physical Address", site_address),
    ("Telecom Closet / Room", closet_location),
    ("Rack / Cabinet Units", rack_position),
    ("Maintenance Window", maintenance_window),
    ("Badge / Escort Access", access_instructions),
    ("Power, UPS & Airflow", power_ups_notes),
  ),
)

#section_bar("02", "Emergency & Escalation Contacts")

#brand_table(
  columns: (96pt, 88pt, 96pt, 1fr, 70pt),
  aligns: (left, left, left, left, center),
  headers: ("ROLE", "CONTACT NAME", "PHONE", "BRIDGE / EMAIL", "TIER"),
  rows: contacts.map(c => (
    get_str(c, "role"),
    get_str(c, "name"),
    get_str(c, "phone"),
    get_str(c, "channel"),
    get_str(c, "tier"),
  )),
)

#section_bar("03", "VLAN & IP Addressing Plan")

#brand_table(
  columns: (42pt, 78pt, 86pt, 78pt, 66pt, 1fr),
  aligns: (center, left, left, left, left, left),
  headers: ("VLAN", "NAME", "SUBNET / CIDR", "GATEWAY", "ALLOC", "PURPOSE"),
  rows: vlans.map(v => (
    get_str(v, "vlan_id"),
    get_str(v, "name"),
    get_str(v, "subnet"),
    get_str(v, "gateway"),
    get_str(v, "allocation"),
    get_str(v, "purpose"),
  )),
)

#section_bar("04", "PoE+ Switch Port Map")

#brand_table(
  columns: (54pt, 58pt, 1fr, 88pt, 54pt, 64pt),
  aligns: (left, left, left, left, right, left),
  headers: ("PORT", "PATCH DROP", "CONNECTED DEVICE", "VLAN(S)", "POE+ (W)", "LINK"),
  rows: poe_ports.map(p => (
    get_str(p, "port"),
    get_str(p, "drop"),
    get_str(p, "device"),
    get_str(p, "vlans"),
    get_str(p, "poe_w"),
    get_str(p, "speed"),
  )),
)

#section_bar("05", "Off-Hours Cutover Sequence")

#table(
  columns: (24pt, 46pt, 46pt, 1fr, 74pt, 98pt),
  align: (center + horizon, left + horizon, center + horizon, left + horizon, left + horizon, left + horizon),
  stroke: (x, y) => (
    bottom: if y == 0 { 1.2pt + brand_rule } else { 0.5pt + border_subtle },
    top: if y == 0 { 0.9pt + brand_panel } else { none },
    left: none,
    right: none,
  ),
  inset: (x: 5pt, y: 4.5pt),
  fill: (x, y) => {
    if y == 0 { brand_panel }
    else if calc.rem(y, 2) == 0 { surface_light }
    else { white }
  },
  table.header(
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[CHK],
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[STEP],
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[TIME],
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[CUTOVER ACTION],
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[OWNER],
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[VERIFICATION],
  ),
  ..cutover_steps.map(s => (
    checkbox_cell(if type(s) == dictionary { s.at("done", default: false) } else { false }),
    text(font: mono_stack, size: 7.6pt, weight: "bold", fill: brand_panel)[#get_str(s, "step")],
    text(font: mono_stack, size: 7.6pt, fill: text_secondary)[#get_str(s, "target_time")],
    text(font: body_stack, size: 8.1pt, fill: brand_text)[#get_str(s, "action")],
    text(font: body_stack, size: 7.8pt, fill: text_secondary)[#get_str(s, "owner")],
    text(font: body_stack, size: 7.8pt, fill: brand_text)[#get_str(s, "verify")],
  )).flatten(),
)

#section_bar("06", "Rollback Checklist & Field Sign-Off")

#callout_box("ROLLBACK TRIGGER CRITERIA", rollback_trigger)

#v(3pt)
#table(
  columns: (24pt, 46pt, 1fr, 76pt),
  align: (center + horizon, left + horizon, left + horizon, center + horizon),
  stroke: (x, y) => (
    bottom: if y == 0 { 1.2pt + brand_rule } else { 0.5pt + border_subtle },
    top: if y == 0 { 0.9pt + brand_panel } else { none },
    left: none,
    right: none,
  ),
  inset: (x: 5pt, y: 4.5pt),
  fill: (x, y) => {
    if y == 0 { brand_panel }
    else if calc.rem(y, 2) == 0 { surface_light }
    else { white }
  },
  table.header(
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[CHK],
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[ID],
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[ROLLBACK PROCEDURE],
    text(font: mono_stack, size: 6.8pt, weight: "bold", fill: brand_masthead_text)[COMPLETED AT],
  ),
  ..rollback_steps.map(r => (
    checkbox_cell(if type(r) == dictionary { r.at("done", default: false) } else { false }),
    text(font: mono_stack, size: 7.6pt, weight: "bold", fill: brand_panel)[#get_str(r, "step")],
    text(font: body_stack, size: 8.1pt, fill: brand_text)[#get_str(r, "action")],
    text(font: mono_stack, size: 7.4pt, fill: text_secondary, "____ : ____"),
  )).flatten(),
)

#v(8pt)
#block(
  width: 100%,
  fill: surface_light,
  stroke: 0.6pt + border_subtle,
  radius: 4pt,
  inset: 9pt,
  breakable: false,
)[
  #grid(
    columns: (1fr, 1fr),
    gutter: 16pt,
    [
      #text(font: mono_stack, size: 6.6pt, weight: "bold", fill: text_secondary)[ON-SITE FIELD ENGINEER SIGN-OFF]
      #v(14pt)
      #line(length: 100%, stroke: 0.6pt + brand_panel)
      #v(2pt)
      #text(font: mono_stack, size: 6.6pt, fill: text_secondary)[Signature · Printed Name · UTC Timestamp]
    ],
    [
      #text(font: mono_stack, size: 6.6pt, weight: "bold", fill: text_secondary)[CLIENT SITE LEAD ACCEPTANCE]
      #v(14pt)
      #line(length: 100%, stroke: 0.6pt + brand_panel)
      #v(2pt)
      #text(font: mono_stack, size: 6.6pt, fill: text_secondary)[Signature · Printed Name · UTC Timestamp]
    ],
  )
]
