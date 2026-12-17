# Design: ReachLoop console

The locked system for the web console. Every screen shares it; change it on purpose, here first.

Changed on 2026-12-17: section titles moved out of their panels, open figure strips, a grouped sidebar, soft badges, and motion from "still" to "brisk, state only".

## System
- Genre: modern-minimal, app screens (a tool people work in all day)
- Tone: utilitarian. Hairlines over boxes, tables before cards, colour only for actions and state
- Theme: brand. The teal of the ReachLoop logo is the one accent
- Axes: light / grotesk-sans (system face) / chromatic-teal · posture: restrained

## Tokens
`src/tokens.css` is the source of truth, written as a Tailwind 4 `@theme static` block, so every role is a utility (`bg-paper`, `text-muted`, `border-rule`, `rounded-control`). Tailwind's stock palette is switched off: a `slate-*` or `emerald-*` class renders nothing.

| Role | Token | Use |
| --- | --- | --- |
| Canvas, panels | `paper` | the page and every bordered panel |
| Rail, wells, table heads | `paper-2` | sidebar, tinted wells, dialog footers |
| Hover, pressed, chips | `paper-3` | control states, meter tracks |
| Text | `ink`, `ink-2`, `muted` | heads and values, body, meta |
| Lines | `rule` (hairlines), `edge` (field edges, 3:1) | |
| Accent | `accent`, `accent-strong`, `accent-soft`, `accent-ink`, `focus` | primary action, current selection, focus ring, the funnel |
| State | `success`, `warning`, `error`, `info`, `note`, each with `-soft` | badges, notices, figures that went wrong |

Faces: the system sans (with Noto Devanagari and Malayalam fallbacks for transcripts) for everything; mono only for code and phone numbers.
Radii: `card` 8px (panels, dialogs), `control` 6px (buttons, inputs, notices), `tag` 4px (badges, counts).

## Surfaces
- Whitespace first, then a hairline, then a tinted well, then a bordered panel. Never a shadow and a border together; never a panel inside a panel.
- A section's title, description and actions sit on the page above its panel (`Card` lifts a first-child `CardHeader` out of the frame); the panel holds only the content. Section titles are `text-lg` semibold, page titles `text-2xl`.
- Sibling figures sit in one open strip (`StatRow`): a hairline above and below and between, no box; figures `text-3xl`, the first in each row flush with the page edge.
- Tables: sentence-case heads with no band, horizontal rules only, tabular figures; a row that links somewhere tints on hover; the first column pins on phones.
- Badges are soft fills with no outline. Empty values read "None", never a dash.
- One filled button per screen. Row actions are secondary or ghost, however many rows there are.

## Navigation
- The sidebar groups its destinations under plain labels (Follow-up, Outreach, Workspace), sentence case, never tracked capitals. The account sits at its foot: an initial, the name, the plan, and an icon button to sign out.

## Controls
- Primary: accent fill, `accent-ink` text, 38px tall (32px small), 6px radius, one per screen or dialog.
- Secondary: paper with a `rule` border; ghost for tertiary actions. Every button has a 44px hit target.
- Fields: 36px, a constant 1px `edge` border, an inset `focus` outline; disabled is opacity, `not-allowed` and the native attribute.

## Motion
- Character: brisk, state only. Colour and a 1px press at 120ms; dialogs, the phone drawer and toasts ease in over 220ms (`.dialog`, `.drawer`, `.toast` in `index.css`); no reveals on load, nothing moves on its own. Everything ends at once under reduced motion.
- Loading regions show quiet skeleton bars (`Spinner`) that pulse only when motion is allowed; button spinners keep turning (`keep-motion`).

## Exports
`src/tokens.css` (Tailwind 4 `@theme static` plus `:root`). Other formats on request.
