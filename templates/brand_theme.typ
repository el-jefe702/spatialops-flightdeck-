#let brand_name = sys.inputs.at("brand_name", default: "SpatialOps, LLC")
#let brand_primary = rgb(sys.inputs.at("brand_primary", default: "#00F2FF"))
#let brand_bg = rgb(sys.inputs.at("brand_bg", default: "#0B0A10"))
#let brand_accent = rgb(sys.inputs.at("brand_accent", default: "#1E293B"))
#let brand_logo = sys.inputs.at("brand_logo", default: "")

#let doc_header(title, subtitle: "") = [
  #grid(
    columns: (auto, 1fr),
    gutter: 12pt,
    align: horizon,
    if brand_logo != "" { image(brand_logo, width: 42pt) },
    [
      #text(size: 16pt, weight: "bold", fill: brand_primary)[#brand_name] \
      #text(size: 11pt, weight: "semibold")[#title]
      #if subtitle != "" [ — #subtitle ]
    ]
  )
  #line(length: 100%, stroke: 1.5pt + brand_primary)
]
