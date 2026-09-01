# Northstar DMG Install Experience Design

**Date:** 2026-09-01
**Status:** Approved visual direction; pending written-spec review

## Goal

Replace the current default Finder volume view with a deliberate, compact macOS drag-install experience. The installer must make one action immediately obvious: drag `Northstar.app` to the `Applications` alias.

The selected direction is **B: dark and branded**. It should feel like a calm research terminal, not a game launcher, and must preserve the familiar macOS installation model.

## Current Problem

The current build creates a DMG with `Northstar.app` and an `Applications` symlink using a plain `hdiutil create -srcfolder` command. Finder therefore chooses its own window size and icon placement and shows the sidebar, toolbar, and status bar. The two items appear in the upper-left corner with no drag direction or install copy.

This is a packaging-presentation defect only. The application, local Core, Agent, credentials, and onboarding behavior are outside this change.

## Selected Visual Design

The mounted volume opens as a fixed **680 × 420 point** Finder window in icon view.

- Background: near-black navy gradient (`#0A111D` to `#111B2B`) with restrained blue light centered behind the drag path.
- Texture: sparse, low-contrast star points; no stock imagery, charts, decorative dashboards, or animated content.
- Brand label: small uppercase `NORTHSTAR` with generous tracking in muted blue.
- Headline: `投资研究，从这里开始` in white system typography.
- Instruction: `将 Northstar 拖到“应用程序”文件夹` in secondary gray-blue text.
- App icon: left at `(180, 260)`.
- Applications alias: right at `(500, 260)`.
- Direction: a single blue horizontal arrow is part of the background image, aligned between the two icons.
- Finder chrome: sidebar, toolbar, path bar, tab bar, and status bar are hidden.
- Icon labels remain visible and use Finder's native behavior.

The interface contains no button, license text, promotional claims, version string, or second call to action.

## Technical Design

Use the existing Tauri 2 bundler instead of maintaining custom Finder AppleScript or introducing a third-party DMG package.

### Tauri configuration

Add `bundle.macOS.dmg` configuration to `frontend/src-tauri/tauri.conf.json`:

- `background`: a committed PNG under `frontend/src-tauri/dmg/`
- `windowSize`: `680 × 420`
- `appPosition`: left icon location
- `applicationFolderPosition`: right icon location

The background is a deterministic 680 × 420 PNG so the visible composition matches the configured Finder coordinates. A source SVG is committed beside it for future edits; the PNG is the release input accepted by Tauri.

### Build flow

Keep the existing clean-tree, Apple Silicon, Python 3.12, secret-environment, sidecar self-test, and application-signature gates.

1. Build the frontend and frozen Core/Agent resources.
2. Build `Northstar.app` with Tauri.
3. Apply and verify the existing ad-hoc signature.
4. Ask Tauri's DMG bundler to package the already-built application using the configured layout and background.
5. Copy/rename the generated candidate to `dist/Northstar-0.2.0-arm64.dmg`.
6. Only after the DMG exists, regenerate SHA-256, manifest, and acceptance helper.

The custom `dmg-root` plus raw `hdiutil create -srcfolder` path is removed. No new npm, Homebrew, Python, or network dependency is introduced.

## Failure Handling

The release build must fail before publishing checksums when any of these are true:

- the background source or PNG is missing;
- the PNG dimensions are not exactly 680 × 420;
- the Tauri DMG bundle command fails;
- the expected Tauri DMG output cannot be resolved unambiguously;
- the mounted volume lacks either `Northstar.app` or the `Applications` alias;
- the app inside the mounted DMG fails architecture, signature, or sidecar self-tests.

No fallback to the old unstyled DMG is allowed.

## Verification Strategy

### Automated regression

- Add a focused test that parses `tauri.conf.json` and asserts the background, window size, and both icon positions.
- Assert the build script uses Tauri's DMG bundle and no longer constructs the final volume with the raw default `hdiutil create -srcfolder` flow.
- Validate the background PNG dimensions and presence of its editable source.
- Run existing frontend, backend, Rust, Clippy, secret scan, `desktop-verify`, and `desktop-acceptance` gates.

### Real macOS acceptance

- Mount the produced DMG read-only.
- Open the volume in Finder and capture the actual window.
- Confirm the window is compact, dark, branded, and free of Finder sidebar/toolbar/status chrome.
- Confirm the app is left, Applications is right, the background arrow aligns with both, and labels do not overlap copy.
- Confirm the `Applications` item resolves to `/Applications` without performing an installation during automated acceptance.
- Confirm no Northstar or mounted-volume process remains afterward.

## Out of Scope

- Apple Developer ID signing, notarization, or stapling
- changing the Northstar application icon
- modifying onboarding, credential storage, Core behavior, or product screens
- adding an installer wizard or `.pkg`
- automatically copying the app into `/Applications`

## Acceptance Criteria

The change is complete only when a newly generated DMG passes all automated package gates and its real Finder window matches the selected B direction. A screenshot of a standalone mockup is not sufficient evidence.
