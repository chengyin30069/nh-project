---
name: NH Library
description: A compact, dark workspace for browsing, downloading, and reading galleries.
colors:
  background: "#10101b"
  rail: "#151522"
  surface: "#1c1d30"
  raised: "#262940"
  hover: "#303450"
  ink: "#f0efff"
  muted: "#b4b7d4"
  quiet: "#a1a4c5"
  line: "#333553"
  brand: "#66e4ce"
  brand-ink: "#072723"
  brand-surface: "#1c3b3e"
  danger: "#ff9aa5"
  danger-surface: "#432631"
  success: "#8cdec1"
  warning: "#f0c784"
  violet: "#dbc6ff"
typography:
  headline:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", "Noto Sans CJK TC", "Noto Sans CJK JP", "Microsoft JhengHei", sans-serif'
    fontSize: "clamp(1.6rem, 4vw, 2.25rem)"
    fontWeight: 720
    lineHeight: 1.13
    letterSpacing: "-.032em"
  section:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", "Noto Sans CJK TC", "Noto Sans CJK JP", "Microsoft JhengHei", sans-serif'
    fontSize: "1.125rem"
    lineHeight: 1.25
    letterSpacing: "-.018em"
  body:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", "Noto Sans CJK TC", "Noto Sans CJK JP", "Microsoft JhengHei", sans-serif'
    fontSize: "0.9375rem"
    fontWeight: 400
    lineHeight: 1.5
  tile-title:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", "Noto Sans CJK TC", "Noto Sans CJK JP", "Microsoft JhengHei", sans-serif'
    fontSize: "0.8125rem"
    fontWeight: 650
    lineHeight: 1.35
  control:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", "Noto Sans CJK TC", "Noto Sans CJK JP", "Microsoft JhengHei", sans-serif'
    fontSize: "0.8125rem"
    fontWeight: 620
  metadata:
    fontFamily: 'system-ui, -apple-system, "Segoe UI", "Noto Sans CJK TC", "Noto Sans CJK JP", "Microsoft JhengHei", sans-serif'
    fontSize: "0.75rem"
rounded:
  badge: "4px"
  control: "7px"
  panel: "12px"
spacing:
  space-1: "4px"
  space-2: "8px"
  space-3: "12px"
  space-4: "16px"
  space-5: "24px"
  space-6: "32px"
components:
  button-default:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    typography: "{typography.control}"
    rounded: "{rounded.control}"
    padding: "6px 12px"
  button-primary:
    backgroundColor: "{colors.brand}"
    textColor: "{colors.brand-ink}"
    typography: "{typography.control}"
    rounded: "{rounded.control}"
    padding: "6px 12px"
  button-danger:
    backgroundColor: "{colors.danger-surface}"
    textColor: "{colors.danger}"
    typography: "{typography.control}"
    rounded: "{rounded.control}"
    padding: "6px 12px"
  button-ghost:
    backgroundColor: transparent
    textColor: "{colors.ink}"
    typography: "{typography.control}"
    rounded: "{rounded.control}"
    padding: "6px 12px"
  field:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    padding: "6px 10px"
  navigation-active:
    backgroundColor: "{colors.brand-surface}"
    textColor: "{colors.brand}"
    rounded: "{rounded.control}"
    padding: "6px 10px"
  badge:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.muted}"
    rounded: "{rounded.badge}"
    padding: "3px 6px"
  gallery-card:
    backgroundColor: "{colors.rail}"
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
  batch-menu:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
    padding: "{spacing.space-2}"
    width: "min(264px, calc(100vw - 16px))"
  delete-dialog:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.panel}"
    width: "min(430px, calc(100% - 32px))"
---

# Design System: NH Library

## Overview

**Creative North Star — The Gallery Grid**

The gallery grid is the working surface. Covers, titles, and actions follow the same order on every card so people can scan rows and act on selected galleries. The dark violet chrome and compact controls leave most of the viewport for the collection.

The interface uses English labels and pairs the official nhentai logo with the NH Library wordmark. An optional `logo.png` overrides the default. Production covers and pages come from the upstream catalog or local library. The synthetic artwork in review captures comes from `tests/e2e/spa_fixture.py` and is used only in that fixture.

- The top bar keeps search and queue access together.
- The top navigation groups sources and keeps classifications in a dropdown.
- Selection and download states use symbols or text alongside color.

## Colors

- **Mint** marks primary actions, focus, and selection. Active navigation pairs it with the tinted brand surface.
- **Ink violet** grounds the workspace. The rail and cards share a lighter violet, while fields and dialogs use the surface tone. The border and hover tokens provide local separation.
- **Ink**, **muted**, and **quiet** distinguish text, metadata, and placeholders.
- **Pale green**, **amber**, **rose**, and **violet** identify success, warning, danger, and decensored badges.

## Typography

Use the system UI stack with Traditional Chinese and Japanese fallbacks. Titles retain their source language, and tabular figures align counts and IDs. Page headings use the fluid headline size. Section headings organize the grid. Cards wrap complete titles at 0.8125rem, with 0.75rem metadata below.

## Layout

The sticky header places search and status above top navigation in a full-width shell capped at 1720px. A faint animated grid fades behind the page heading. A cover density slider starts at five covers per row. Available width caps the slider at eight columns or fewer. The grid uses 12px gaps and the detail preview grid caps each row at five pages.

At 680px and below, search spans a separate row and primary navigation keeps compact text labels. The reader puts page controls above a scrollable canvas and reflows its header at 690px and below.

## Elevation & Depth

Cards, the shell, and fields use solid tones and 1px borders. Menus, dialogs, and toasts use the shared shadow (`0 12px 32px #02081280`). The modal backdrop dims the workspace while keeping the gallery context visible.

## Shapes

Use 7px corners on controls, 12px on cards and overlays, and 4px on badges. Contain covers within a 5:7 frame with clipped top corners. The same frame holds the unavailable-cover state.

## Components

- **Buttons and fields.** Standard controls have a 36px minimum height. Neutral controls gain a brighter border on hover. The shared mint focus outline is 2px with a 3px offset. Search marks focus on the containing field. Disabled controls reduce opacity.
- **Navigation.** Icon and label pairs share a row. Hover lightens the row and its text. The active item uses mint on a tinted surface and sets `aria-current`.
- **Gallery card.** The cover and title form the gallery link. A separate footer holds the ID or download status and one download, retry, or delete action. Download uses mint, and delete uses rose on a tinted surface. Selected cards use a mint outline and a checkmark. Card actions and selection targets reach 44px on coarse pointers.
- **Batch bar and delete dialog.** Press S to enter selection mode. The sticky bar shows the selected count and the available download and deletion actions. The deletion dialog explains what will be removed and focuses Cancel on open.

## Do's and Don'ts

### Do

- **Do** preserve the cover ratio and keep titles, status, and actions in their assigned positions.
- **Do** pair semantic colors with labels, icons, or both.

### Don't

- **Don't** crop cover art to fill the tile.
- **Don't** use a destructive control's rose treatment for routine navigation.
