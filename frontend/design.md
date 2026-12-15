# Design: ReachLoop console

The locked system for the web console. Every screen shares it; change it on purpose, here first.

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
- Sibling figures sit in one ruled strip (`StatRow`), not a box each.
- Tables: sentence-case heads, horizontal rules only, tabular figures; the first column pins on phones.

## Controls
- Primary: accent fill, `accent-ink` text, 38px tall (32px small), 6px radius, one per screen or dialog.
- Secondary: paper with a `rule` border; ghost for tertiary actions. Every button has a 44px hit target.
- Fields: 36px, a constant 1px `edge` border, an inset `focus` outline; disabled is opacity, `not-allowed` and the native attribute.

## Motion
- Character: still. Colour and a 1px press at 120ms; no reveals; everything ends at once under reduced motion. Only the loaders keep turning (`keep-motion`).

## Exports
`src/tokens.css` (Tailwind 4 `@theme static` plus `:root`). Other formats on request.
