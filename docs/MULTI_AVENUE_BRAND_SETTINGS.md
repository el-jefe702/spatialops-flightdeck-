# Multi-Avenue Brand Settings (FlightDeck & Typst)

Canonical brand configuration across **SpatialOps, LLC**, **SLCreations, LLC**, and **Defiant Fungi** for `backend/brands/*.json`, `backend/branding.py`, and `templates/brand_theme.typ`.

## Quick-Reference Matrix

| Avenue | Entity Key | Config File | Container `logo_path` | Primary | Background | Accent |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **SpatialOps, LLC** | `spatialops` | `backend/brands/spatialops.json` | `/usr/share/nginx/html/assets/brand/spatialops-compass-emblem.png` | `#00F2FF` | `#0B0A10` | `#D030F0` |
| **SLCreations, LLC** | `slcreations` | `backend/brands/slcreations.json` | `/usr/share/nginx/html/assets/brand/slcreations-emblem.png` | `#D4AF37` | `#121212` | `#D97736` |
| **Defiant Fungi** | `defiant_fungi` | `backend/brands/defiant_fungi.json` | `/usr/share/nginx/html/assets/brand/defiant-fungi-logo.png` | `#1C3A2A` | `#0B0B0B` | `#E06A26` |
| **IT Field Services (White-Label)** | `it_whitelabel` | `backend/brands/it_whitelabel.json` | `""` (no logo) | `#38BDF8` | `#0F172A` | `#64748B` |

> **Fallback behavior:** If any logo file is absent at container build/runtime, `logo_path` remains `""` and `templates/brand_theme.typ` compiles safely with text fallback.
> **Repo asset staging folder:** `stitch_spatialops_flightdeck_dashboard/assets/brand/`

---

## 1. SpatialOps, LLC

* **Entity Key:** `spatialops`
* **Config:** `backend/brands/spatialops.json`
* **Logo File (Repo):** `stitch_spatialops_flightdeck_dashboard/assets/brand/spatialops-compass-emblem.png`
* **Logo Path (Container):** `/usr/share/nginx/html/assets/brand/spatialops-compass-emblem.png`
* **Mark:** Transparent-background compass rose emblem (Electric Cyan and Signal Magenta) with Blueprint Alabaster `SpatialOps` and Metallic Chrome `LLC` wordmark for dark backgrounds.

### Color Palette
| Role | Name | Hex | Usage |
| :--- | :--- | :--- | :--- |
| Background | Deep Obsidian | `#0B0A10` | Primary dark ground, headers, document covers |
| Primary | Electric Cyan | `#00F2FF` | Primary accents, active states, schematic highlights |
| Secondary / Accent | Signal Magenta | `#D030F0` | Secondary accents, rim lighting, callouts |
| Panel / Surface | Midnight Navy | `#0F172A` | Cards, panels, dark surface separation |
| Text / Light | Blueprint Alabaster | `#F8FAFC` | Primary text on dark, wordmark |
| Neutral / Trim | Metallic Chrome | `#CBD5E1` | Secondary text, dividers, subtle chrome trim |
| Highlight | Ice Blue | `#7DD3FC` | Secondary cyan highlight, links, subtle glow |

### Typography
* **Heading / Display:** `Space Grotesk` (700) — primary UI/doc display (`Grechen Fuemen` reserved for stylized display variants)
* **Body:** `Inter` (400)
* **Monospace / Specs:** `JetBrains Mono` (500)

### Visual & Usage Rules
* Keep **Noir Documentation** (key + cyan/magenta rim light, 35mm grain, zero baked text) strictly for field installs and physical hardware.
* Keep **Style 3 Ligne Claire** (uniform 1px–2px ink contours, flat/micro-gradient washes, isometric or single-point framing) strictly for schematics, enclosures, and spatial maps.
* Keep third-party client files strictly isolated from shared memory and brand assets.

---

## 2. SLCreations, LLC

* **Entity Key:** `slcreations`
* **Config:** `backend/brands/slcreations.json`
* **Website:** `https://SLCreations.llc`
* **Studio:** `663 W 100 S, STE A1, SLC, UT 84104`
* **Established:** `EST. 2023`
* **Logo File (Repo):** `stitch_spatialops_flightdeck_dashboard/assets/brand/slcreations-emblem.png`
* **Logo Path (Container):** `/usr/share/nginx/html/assets/brand/slcreations-emblem.png`
* **Mark:** Colorized circular bas-relief engraving emblem with an ornate Antique Gold baroque border, arched `SLCreations, LLC` and `EST. 2023` Old German blackletter lettering, setting sun over mountain peaks, meandering river, pine valley, and three ivory lilies on a transparent background.

### Color Palette
| Role | Name | Hex | Usage |
| :--- | :--- | :--- | :--- |
| Background | Deep Charcoal | `#121212` | Primary dark ground, recessed emblem backing |
| Primary | Antique Gold | `#D4AF37` | Baroque borders, headings, key highlights |
| Accent | Sunset Amber | `#D97736` | Warm highlights, CTAs, sunset accents |
| Secondary | Alpine Pine | `#2D4F3C` | Secondary panels, foliage accents |
| Text / Light | Ivory Silver | `#EDEAE0` | Primary text on dark, wordmark, lilies |
| Muted | Parchment Tan | `#B7A88E` | Secondary text, metadata, captions |

### Typography
* **Heading / Display:** `UnifrakturMaguntia` (700, fallback `serif`) — emblem wordmark and heritage callouts
* **Body:** `Inter` (400, fallback `sans-serif`) — clean body copy, quotes, and invoices

### Visual & Usage Rules
* Preserve the engraved bas-relief and embossed metal depth; do not flatten into neon or pastel vector styles.
* Keep the circular baroque border and lettering intact without cropping or stretching.

---

## 3. Defiant Fungi

* **Entity Key:** `defiant_fungi`
* **Config:** `backend/brands/defiant_fungi.json`
* **Brand Promise:** Strength grows in the dark.
* **Logo File (Repo):** `stitch_spatialops_flightdeck_dashboard/assets/brand/defiant-fungi-logo.png`
* **Logo Path (Container):** `/usr/share/nginx/html/assets/brand/defiant-fungi-logo.png`
* **Mark:** Circular hand-engraved woodcut badge with arched Bone Cream blackletter `DEFIANT FUNGI` wordmark, double metallic Gold Ring border, Oyster (*Pleurotus ostreatus*), Golden Oyster (*Pleurotus citrinopileatus*), and Lion's Mane (*Hericium erinaceus*) clusters over moonlit snow-capped peaks, dark pines, white trillium flowers, and radiating mycelial roots on a transparent background.

### Color Palette
*Ratio guidance: ~50% black/forest, 20% bone/parchment, 15% gold, 10% ember orange (sparingly), 5% moon white.*

| Role | Name | Hex | Usage |
| :--- | :--- | :--- | :--- |
| Background | Night Black | `#0B0B0B` | Primary background, shadows, outlines |
| Primary | Forest Deep | `#1C3A2A` | Pine trees, ground, panels |
| Secondary | Pine Shadow | `#10241A` | Deep fills, subtle shading |
| Highlight | Gold Ring | `#C99A3B` | Borders, double rings, roots, key accents |
| Highlight Light | Gold Glow | `#E7B95A` | Moon halo, light edges |
| Accent | Ember Orange | `#E06A26` | Oyster caps, CTAs, energy accents (~10% max) |
| Text / Light | Bone Cream | `#EDE5CF` | Wordmark, tendrils, primary text on dark |
| Muted | Parchment Tan | `#B7A88E` | Mushroom gills, secondary text, captions |
| Light Accent | Moon White | `#F5F0E1` | Full moon, snow, trillium flowers |

### Typography
* **Heading / Display:** `UnifrakturCook` (700, fallback `Pirata One`, `serif`) — title case only
* **Body:** `Barlow` (400, fallback `Roboto Condensed`, `Source Sans`, `sans-serif`) — sentence case, min 1.5 line height
* **Captions & Latin Names:** `Lora` (400 italic, fallback `serif`)

### Visual & Copy Rules
* Write **Defiant Fungi** in title case in running text; reserve all-caps (`DEFIANT FUNGI`) strictly for the circular logo wordmark.
* Format every species as **Common Name (*Latin name*)**: Oyster (*Pleurotus ostreatus*), Golden Oyster (*Pleurotus citrinopileatus*), Lion's Mane (*Hericium erinaceus*).
* Maintain clear space equal to the inner gold ring width around the circular logo; minimum size 48 px digital / 15 mm print.
* Forbidden colors: pure saturated blue, pastels, neon green, crimson, and flat grey backgrounds.
* Exclude stars in the night sky, cartoon faces, Amanita/fly agaric toadstools, human figures, flat vector art, photography, exclamation points, emojis, hype words, and unapproved medical claims.
