---
name: "Agentic Job OS Workbench"
description: "Flat, high-density dark-mode engineering console modeled strictly after GitHub PR lists, Linear issue lists, and a SQL table client."
---

## Overview

Agentic Job OS is a flat, high-density dark-mode operations console for local human-in-the-loop job search workflows. Modeled strictly after GitHub PR lists, Linear issue lists, and SQL table clients: edge-to-edge layout, zero outer padding, 1px hairline dividers, and zero decorative clutter.

- **Strict Constraints:** No light mode, no white/off-white surfaces, no gradients, no glows, no drop shadows, no cards or rounded container boxes around tables, no nested borders, no KPI stat cards, no donut/sparkline charts, no colored pill badges (use plain text + 6px flat status dot), and no AI/robot/sparkle/brain icons.

## Colors

Exact flat dark-mode engineering console palette:

- **Canvas:** `#0D1117`
- **Sidebar / Bars / Docks:** `#010409`
- **Active Row / Hover:** `#161B22`
- **Hairline Dividers (1px solid ONLY):** `#21262D`
- **Primary Text:** `#E6EDF3` | **Secondary:** `#7D8590` | **Muted:** `#484F58`
- **Primary Button:** `#238636` (flat, `#FFFFFF` text, 4px radius)
- **Semantic Dots/Text ONLY:** `#3FB950` (Tier A / SHORTLISTED / OK), `#D29922` (DRAFTED / cooldown / WARN), `#F85149` (FILTERED_OUT / stop / ERR)

```yaml
colors:
  primary: "#238636"
  on-primary: "#FFFFFF"
  canvas: "#0D1117"
  on-canvas: "#E6EDF3"
  surface: "#010409"
  on-surface: "#E6EDF3"
  surface-subtle: "#161B22"
  on-surface-subtle: "#E6EDF3"
  surface-hover: "#161B22"
  on-surface-hover: "#E6EDF3"
  on-surface-secondary: "#7D8590"
  on-surface-muted: "#484F58"
  border: "#21262D"
  border-strong: "#30363D"
  tier-a: "#0D1117"
  on-tier-a: "#3FB950"
  tier-a-border: "#21262D"
  tier-b: "#0D1117"
  on-tier-b: "#E6EDF3"
  tier-b-border: "#21262D"
  tier-c: "#0D1117"
  on-tier-c: "#D29922"
  tier-c-border: "#21262D"
  tier-d: "#0D1117"
  on-tier-d: "#F85149"
  tier-d-border: "#21262D"
  success-solid: "#3FB950"
  on-success-solid: "#0D1117"
  info-solid: "#7D8590"
  on-info-solid: "#0D1117"
  warning-solid: "#D29922"
  on-warning-solid: "#0D1117"
  danger-solid: "#F85149"
  on-danger-solid: "#0D1117"
```

## Typography

**Inter** handles all UI navigation, table copy, and headings with tight, calm legibility. **JetBrains Mono** is used for all operational telemetry: match scores (`88.4`), SQLite statuses (`jobs.db · WAL`), timestamps (`14:02:18`), gate versions, and structured log lines, always paired with `tabular-nums`.

```yaml
typography:
  headline-lg:
    fontFamily: "Inter"
    fontSize: 20px
    fontWeight: 600
    lineHeight: 28px
    letterSpacing: -0.02em
  headline-md:
    fontFamily: "Inter"
    fontSize: 15px
    fontWeight: 600
    lineHeight: 22px
    letterSpacing: -0.015em
  headline-sm:
    fontFamily: "Inter"
    fontSize: 13px
    fontWeight: 600
    lineHeight: 18px
    letterSpacing: -0.01em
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
  label-md:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0em
  label-sm:
    fontFamily: "Inter"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 14px
    letterSpacing: 0.02em
  mono-md:
    fontFamily: "JetBrains Mono"
    fontSize: 13px
    fontWeight: 500
    lineHeight: 18px
    letterSpacing: 0em
  mono-sm:
    fontFamily: "JetBrains Mono"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 16px
    letterSpacing: 0em
  mono-xs:
    fontFamily: "JetBrains Mono"
    fontSize: 12px
    fontWeight: 500
    lineHeight: 14px
    letterSpacing: 0em
```

## Layout & Spacing

A desktop-first operational shell built on a strict **4px / 8px grid**, targeting `1440px` primary viewports and scaling cleanly down to `1280px` without horizontal table overflow.

- **Persistent Left Sidebar:** Fixed `240px` width with monochrome icon + label navigation and a pinned bottom system status footer.
- **Data Table Density:** Compact `40px–44px` row heights for high-speed scanning; generous `20px–24px` horizontal padding inside slide-over inspector drawers (`480px–540px`).

```yaml
spacing:
  xs: 4px
  sm: 8px
  md: 12px
  lg: 16px
  xl: 24px
  2xl: 32px
```

## Elevation & Depth

**Low-contrast hairline outlines.** Hierarchy is established through flat tonal contrast (`#F8F9FA` canvas vs. `#FFFFFF` surface) and crisp `1px solid #E5E7EB` borders. Drop shadows are omitted on cards and table rows; only the slide-over Inspector Drawer uses a subtle structural left border (`1px solid #E5E7EB`) and minimal edge separation.

## Shapes

Restrained, crisp corners that reinforce an engineering workbench feel. Avoid oversized pills or rounded-full spam on rectangular containers; use `4px` for compact badges/tags, `6px` for buttons and inputs, and `8px` for cards and panels.

```yaml
rounded:
  xs: 4px
  sm: 6px
  DEFAULT: 6px
  md: 8px
  lg: 10px
  full: 9999px
```

## Motion & Micro-interaction

Fast, deterministic state transitions (`100ms`–`180ms`) for row hover highlights, tab switches, and drawer slides. No looping animations, no decorative pulses, and full respect for `prefers-reduced-motion`.

```yaml
motion:
  state-change:
    duration: 100ms
    delay: 0ms
    timingFunction: ease-out
  surface-enter:
    duration: 180ms
    delay: 0ms
    timingFunction: cubic-bezier(0.2, 0, 0, 1)
  surface-exit:
    duration: 120ms
    delay: 0ms
    timingFunction: cubic-bezier(0.3, 0, 1, 1)
```

## Voice & Content Strategy

- **Tone of Voice:** Direct, technical, and factual. Labels describe exact system actions (`Run Score`, `Draft Letter`, `Restore to NEW`, `Track Export (.xlsx)`).
- **Capitalisation:** Sentence case for headings, buttons, and descriptions; uppercase monospace or compact caps only for explicit pipeline enum states (`SHORTLISTED`, `CLEANED`, `DRAFTED`, `FILTERED_OUT`, `APPLIED`).
- **Domain Realism:** All sample data reflects the French entry-level CDI/CDD market (Paris, Lyon, Toulouse, Rennes; `welcometothejungle`, `hellowork`, `stationf`, `ats_boards`; EN/FR language tags; real French company names and realistic TF-IDF / skill-diff breakdowns).

## Components

Component implementations live as individual HTML sticker sheet files in
`components/`. Each file contains the canonical, styled HTML components with
`<!-- COMPONENT: name -->` comment markers. Read each file before use.

- **Badge** → `@components/badge.html` — `badge-numeric`, `badge-dot`
- **Button** → `@components/button.html` — `button-primary`, `button-icon`, `button-with-icon`
- **Input Field** → `@components/input-field.html` — `input-field-text`, `input-field-icon`
- **Table** → `@components/table.html` — `table-standard`, `table-interactive`, `table-selectable`
- **Tabs** → `@components/tabs.html` — `tabs-horizontal`, `tabs-with-icon`
