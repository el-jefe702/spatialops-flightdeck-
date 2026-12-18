---
name: "SpatialOps Flight Deck"
description: "Crisp technical schematic / Ligne Claire-inspired dark command interface for the SpatialOps 6-stage problem-solving and delivery pipeline."
---

## Overview

**SpatialOps Flight Deck** is an internal, single-plane technical command dashboard built for a solo technical founder operating across SpatialOps, LLC, SLCreations, LLC, Defiant Fungi, and FieldIT on a 1440px+ monitor.

The visual language is **Ligne Claire Technical Schematic**: crisp 1px–2px ink-weight vector borders, flat Midnight Navy panels over a Deep Obsidian canvas with subtle micro-gradient elevation, and a strict Electric Cyan / Signal Magenta / Ice Blue signal hierarchy. Every stage card exposes its lock condition, verified vs. open state, entity routing, and commercial/isolation firewall explicitly so nothing ships or indexes before its gate clears.

- **Do:** Use sharp 4px–6px corner radii, uniform 1px–2px borders, tabular monospace figures for IDs/JSON/math, and high-contrast Blueprint Alabaster text.
- **Don't:** Use glassmorphism (`backdrop-blur`), photoreal textures, 35mm grain, muddy neon glow blobs, marketing hero banners, or placeholder copy.

## Colors

The palette uses locked SpatialOps tokens on a Deep Obsidian (`#0B0A10`) canvas and Midnight Navy (`#0F172A`) panels:

- **Primary (`#00F2FF` Electric Cyan):** Active pipeline rail, lock gates, active tabs, and primary actions.
- **Secondary (`#D030F0` Signal Magenta):** `[CLIENT-ISOLATED]` firewall badges, RAG-blocked warnings, and commercial quote brakes.
- **Tertiary (`#7DD3FC` Ice Blue):** Data accents, verified metrics, and parity indicators.
- **Outline (`#CBD5E1` Metallic Chrome):** Secondary structural borders and inactive text; `#334155` (`outline-variant`) for subtle schematic grid lines.
- **On-Surface (`#F8FAFC` Blueprint Alabaster):** Primary headings and crisp copy.

```yaml
colors:
  surface: "#0B0A10"
  on-surface: "#F8FAFC"
  surface-container: "#0F172A"
  surface-container-low: "#111C33"
  surface-container-high: "#16223D"
  on-surface-variant: "#CBD5E1"
  primary: "#00F2FF"
  on-primary: "#002022"
  primary-container: "#00363A"
  on-primary-container: "#C4FAFF"
  secondary: "#D030F0"
  on-secondary: "#30003B"
  secondary-container: "#570067"
  on-secondary-container: "#FFD6FF"
  tertiary: "#7DD3FC"
  on-tertiary: "#001E2B"
  tertiary-container: "#003547"
  on-tertiary-container: "#E1F3FF"
  outline: "#CBD5E1"
  outline-variant: "#334155"
  success: "#22C55E"
  on-success: "#052E16"
  warning: "#F59E0B"
  on-warning: "#271500"
  error: "#FF5449"
  on-error: "#410002"
```

## Typography

Three Google Fonts separate structural authority, readable controls, and machine-verifiable data:

- **Space Grotesk (700):** Display titles, stage codes (`00`–`05`), and drawer headings.
- **Inter (400, 500, 600):** Body copy, labels, checklists, and interactive controls.
- **JetBrains Mono (400, 500):** Matter IDs (`MAT-20261216-001`), JSON keys, dollar math, status enums, and Qdrant collection tags (`drive_knowledge_768d`).

```yaml
typography:
  display-lg:
    fontFamily: "Space Grotesk"
    fontSize: 24px
    fontWeight: 700
    lineHeight: 30px
    letterSpacing: -0.02em
  headline-lg:
    fontFamily: "Space Grotesk"
    fontSize: 18px
    fontWeight: 700
    lineHeight: 24px
    letterSpacing: -0.01em
  headline-md:
    fontFamily: "Space Grotesk"
    fontSize: 15px
    fontWeight: 700
    lineHeight: 20px
    letterSpacing: 0em
  title-md:
    fontFamily: "Inter"
    fontSize: 14px
    fontWeight: 600
    lineHeight: 20px
    letterSpacing: 0em
  body-md:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0em
  body-sm:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 16px
    letterSpacing: 0em
  label-lg:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 600
    lineHeight: 16px
    letterSpacing: 0.02em
  label-sm:
    fontFamily: "Inter"
    fontSize: 11px
    fontWeight: 500
    lineHeight: 14px
    letterSpacing: 0.03em
  mono-md:
    fontFamily: "JetBrains Mono"
    fontSize: 12px
    fontWeight: 400
    lineHeight: 18px
    letterSpacing: 0em
  mono-sm:
    fontFamily: "JetBrains Mono"
    fontSize: 11px
    fontWeight: 400
    lineHeight: 16px
    letterSpacing: 0em
```

## Layout & Spacing

Designed for a 1440px+ desktop workstation: dense, calm, and scannable in 2 seconds. A 4px base unit governs all internal card padding (`16px`), rail gaps (`16px`–`24px`), and drawer spacing (`20px`). The layout is a single-plane command shell: fixed Top Command Bar, horizontal connected Main Pipeline Rail with attached branch cards (`01b`, `02b`, `02c`), and a persistent Right Inspector Drawer.

```yaml
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 20px
  2xl: 24px
  3xl: 32px
```

## Elevation & Depth

**Ligne Claire Schematic Flatness:** No drop-shadow clutter, no `backdrop-blur`, and no ambient glow blobs. Depth is communicated strictly through:
1. Background step-up from Deep Obsidian (`#0B0A10`) to Midnight Navy (`#0F172A`) and subtle micro-gradient surface elevation (`#0F172A` to `#111C33`).
2. Uniform `1px`–`2px` sharp vector borders: `outline-variant` (`#334155`) for resting containers, `primary` (`#00F2FF`) for active/selected rails and cleared gates, and `secondary` (`#D030F0`) for `[CLIENT-ISOLATED]` firewall boundaries and commercial brakes.

## Shapes

Crisp, technical 4px–6px corner radii on all cards, buttons, inputs, and drawers; `9999px` reserved strictly for status pills and compact toggle switches.

```yaml
rounded:
  sm: 4px
  DEFAULT: 4px
  md: 6px
  lg: 6px
  full: 9999px
```

## Motion & Micro-interaction

Mechanical, immediate state transitions (`100ms` ease-out) for gate toggles, tab switches, and node selection. Nothing loops decoratively.

```yaml
motion:
  state-change:
    duration: 100ms
    delay: 0ms
    timingFunction: ease-out
  drawer-switch:
    duration: 150ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
```

## Voice & Content Strategy

Terse, unambiguous engineering and commercial-ops terminology. All status enums, Matter IDs, Qdrant collection names, and dollar figures use `JetBrains Mono` with `tabular-nums`. Action labels name the exact gate outcome (`Approve Gate & Advance`, `Hold / Flag Risk`, `Freeze v1.x & Ship`).

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Card** → `@components/card.html` — `card-elevated`, `card-action`, `card-interactive`, `card-interactive-2`
- **Chip** → `@components/chip.html` — `chip-action`, `chip-input`, `chip-with-icon`
- **Tabs** → `@components/tabs.html` — `tabs-horizontal`, `tabs-with-icon`
- **Toggle** → `@components/toggle.html` — `toggle-standard`, `toggle-label`, `toggle-description`
