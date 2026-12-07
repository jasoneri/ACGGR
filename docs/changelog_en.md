<!-- Release notes single source (en_US). Do NOT create docs/_github/release_notes*.md; keep versions and bullets 1:1 with docs/changelog.md (verified by res/i18n/build.py --check). -->

# Changelog

**English** · [简体中文](changelog.md)

## `v0.1.2`

### 🍢 Feat/Fix

First-launch setup supports importing from CGS, including configuration, Danbooru, Kemono/Pawchive, and CBG data.

Extracted the `scriptWin` toolset into a standalone `acggr-py` package (isolated `conf_dir`, entry points `acggr` / `acggr-cli --check`, built-in preview-channel in-app updates).

+ Startup & UI
  + ✨ Added interactive guided tours for Danbooru and Pawchive (replayable anytime from Settings)
  + ✨ Added keyboard shortcut cheatsheet (`?` or `Ctrl+/`); rebuilt the in-window modal scrim layer to prevent unclickable overlays caused by native window handle propagation
  + Upgraded the splash screen to an animated SVG
  + Faster cold start and page switching: trimmed startup imports, lazy-loaded config and settings tabs, pre-warmed WebEngine disk cache in the background, and mounted pages asynchronously after a lightweight placeholder
  + Web / AriaNg now open instantly from local cache with silent background refresh
  + Raised the viewer zoom limit in Settings to 100%; anchored global async task toasts to the bottom-right so top-right action buttons stay unobstructed

+ danbooru
  + ✨ Added Tag bookmark sharing and import merge preview (share codes, file export/import, and Discord Webhook push)
  + ✨ Upgraded waterfall pagination bars to interactive horizontal dividers (hover micro-interactions and per-page card collapse/expand)
  + Hide unpreviewable items
  + `pin-tab`: right-click a tag tab to move it into the pinned group and auto-load pinned tabs on launch
  + Optimized rendering and loading throughput for large image sets
  + Fixed middle-click sticky accidental tab close; restricted viewer wheel image switching strictly to the image canvas area
  + Added two additional card zoom levels

+ Viewer / Video Playback
  + Unified Pawchive and Danbooru under a local streaming range proxy for consistent progressive MP4/WEBM playback
  + Refined the video buffering ring to a strict three-state lifecycle (appear on load / spin smoothly / hide when ready) without loading jitter
  + Fixed an occasional duplicate trigger in Danbooru video preview that required reopening the viewer to play

+ pawchive
  + ✨ Added the YAML global filter rules engine and built-in Markdown help panel migrated from CGS; rule edits and sorting apply live while preserving loaded waterfall thumbnails
  + ✨ Refined post detail overlay spacing and added paginated comments (`Post` / `Comments` on-demand tab switch)
  + Aligned the interface with Fluent 2 styling (table avatar delegate, tri-state group checkboxes, detail preview, and filter panels)
  + Linked the top-right "Open Folder" action to the active creator tab's directory, falling back to the default save root when no creator tab is active
  + Added two more card zoom levels; video cards without server thumbnails now render a play placeholder icon and a bottom-right `▶ MP4` / `▶ WEBM` badge
  + Restored the dual-ring progress indicator on the batch download button
  + Connected `pawchive.db` to scheduled builds on the fixed `pyapp-updater` release with silent 7-day background refresh on clients

+ cbg
  + Upgraded the userscript to v0.2: added `@noframes`, automatic bypass on common CAPTCHA domains, and refined default overlay size and z-index

+ aria2 Monitor
  + Added download history records

---

> [!Info] Entries below omit routine bug-fix records unless they carry user-facing guidance.

::: details v0.0.0
empty
:::
