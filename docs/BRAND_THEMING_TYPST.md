# Per-Avenue Typst Brand Theming

To ensure every compiled PDF automatically attaches the right **logo, color palette, and specs** for each avenue (`spatialops`, `slcreations`, `defiant_fungi`), keep brand identity in a single config map and inject it into Typst via `--input` flags (or a generated `#let brand = ...` header).

## 1. Single Source of Truth (`backend/brands/<entity>.json`)

Create one JSON config per avenue (no hardcoded colors scattered across `.typ` templates):

```json
{
  "entity": "spatialops",
  "display_name": "SpatialOps, LLC",
  "logo_path": "/app/assets/brands/spatialops-compass-emblem.png",
  "primary": "#00F2FF",
  "background": "#0B0A10",
  "accent": "#1E293B",
  "text": "#0F172A"
}
```

Example mapping:
- `spatialops` → **SpatialOps, LLC** (obsidian `#0B0A10` + electric cyan `#00F2FF` + compass emblem)
- `slcreations` → **SLCreations, LLC** (your studio palette + SLCreations mark)
- `defiant_fungi` → **Defiant Fungi** (your fungi palette + Defiant Fungi logo)

## 2. Shared Typst Theme Partial (`templates/brand_theme.typ`)

Use `sys.inputs` so one template compiles cleanly for any entity:

```typst
#let brand_name = sys.inputs.at("brand_name", default: "SpatialOps, LLC")
#let brand_primary = rgb(sys.inputs.at("brand_primary", default: "#00F2FF"))
#let brand_bg = rgb(sys.inputs.at("brand_bg", default: "#0B0A10"))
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
```

## 3. Pass the Entity at Compile Time

When calling `typst compile` from Python:

```python
subprocess.run([
    "typst", "compile",
    "--input", f"brand_name={brand['display_name']}",
    "--input", f"brand_primary={brand['primary']}",
    "--input", f"brand_bg={brand['background']}",
    "--input", f"brand_logo={brand['logo_path']}",
    input_typ,
    output_pdf,
], check=True)
```

## 4. Why This Scales

- **Zero drift:** Changing a logo or hex color updates every future PDF for that avenue immediately.
- **Fail-safe defaults:** Unknown entities fall back to `spatialops` cleanly.
- **Already matches Flight Deck:** `push_two_tier` already normalizes `entity` to `{"spatialops", "slcreations", "defiant_fungi"}`, so the exact same key drives both Qdrant routing and Typst PDF branding.
