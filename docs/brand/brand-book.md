# AstraCore brand book

AstraCore is a command center for EVE Online pilots who run more than one character. It reads your characters from ESI and turns them into plans you can fly: what to build, where to haul, what to train next. The brand should feel like ship equipment, not a SaaS dashboard: a dark hull, one hot orange core, hard 45° cuts and numbers you can trust.

## Who it is for

Capsuleers of **Dutch Legions** and the wider Imperium, mostly running two to ten alts, comfortable with spreadsheets and EVE's own UI. They know the game better than the app does. Write and design for someone who will notice a wrong number, a missing tax or a wasted click.

## The idea: the core

Everything in AstraCore is quiet hull, with one point of heat in the middle: the **core**. In the logo it is the orange square inside the frame and inside the O of the wordmark. On a screen it is the one thing the pilot should act on: the primary button, the current step, the recommended option, the live figure. If a screen has three orange things, it has no core.

## Name and modules

- Write **AstraCore**: one word, capital A and C. Never "Astracore", "Astra Core" or "ASTRACORE" in running text (the wordmark is uppercase; prose is not).
- Modules are **AstraCore + a plain name**: AstraCore PI is available today. Fittings, PvP, fleets, logistics, industry, markets, skills and intel are possible community directions, not promised modules. The module registry decides availability. Inside the app, drop the prefix: "PI", "Skills".
- Each module has a **code** set in `label` inside an `ac-tag--code`: PI, SKL, LOG, IND, MKT, INT, FLT. Codes lead panel heads and nav tabs that belong to a module.
- Each module has a **glyph**: the frame of the mark with a different core shape. PI is a disc (a planet). The platform itself is the square. New modules get one simple solid shape (diamond, triangle, bar), always `signal`.

## Voice

AstraCore talks like a good fleet logistics officer: short, specific, calm, a bit dry. It assumes competence.

- **Second person, active, plain.** "Restart the extractors on Tash-Murkon V before downtime." Not "It is recommended that extractors be restarted."
- **Numbers first, and real.** Every ISK figure is after customs tax, broker fees and sales tax; say so once, then just give the number. "48.2M ISK/day", not "great returns".
- **EVE words, used correctly.** Capsuleer, pilot, alt, ISK, ESI, CCU, ECU, P0–P4, Jita 4-4, haul, courier contract, downtime. Don't explain them unless the pilot asks.
- **Sentence case** everywhere in source text. Labels, tabs, tags and buttons are uppercased by CSS (`label` style), never typed in caps.
- **No hype, no emoji, no exclamation marks.** No "supercharge", "unlock", "seamless", "AI-powered". No "Oops!". Errors say what happened and the fix: "Mira Vantor's EVE login expired. Log in again to keep her planets in the plan."
- **Trust lines are literal.** "Read-only by default. We only change something in your game if you switch on Send routes to EVE for a character."
- **Dutch audience, English product.** UI copy is English (EVE's lingua franca). A Dutch aside is fine in community posts, never in the UI.

| Write | Not |
| --- | --- |
| Build this plan | Let's get started! |
| 3 extractors stop in 6 hours | Heads up: some of your stuff needs attention |
| Needs login | Error 401 |
| Skip for now | Maybe later 🙂 |

## Logo

The mark is a square **frame with two cut corners** (top-right, bottom-left: the same 45° cut the UI uses) around a solid **core**. The wordmark is custom chamfered lettering; its O carries the same core. Files are in the Logos asset group.

- Use the **wordmark** wherever the name needs to be read: the top bar, the landing page, social cards. Use the **mark** alone where space is square: favicon, app icon, avatars, loading states.
- **Never set the mark beside the wordmark.** The O already holds the core; two cores compete.
- Clear space: the height of the wordmark on all sides. Minimum size: wordmark 12px tall, mark 16px.
- On `void`/`hull` (Hull theme) use the `-on-dark` files; on Chart grounds the `-on-light` files. Mono files for one-colour print, engraving and in-game bios.
- The core is always `#ff6a1a` (`signal` at full strength) in colour versions, on both grounds.
- Don't: round the frame, rotate it, outline the core, add a glow or gradient, recolour the frame orange, or place it on a photo without a `void` plate.

## Color

Two themes. **Hull** (dark) is the default and the brand's home; **Chart** (light, warm paper) is for daylight use and print. Every token has a value in both.

- Grounds: page on `void`; content on `hull`; lifted things (menus, hovered rows, table heads) on `hull-raised`. Edges are `line` (decorative) and `line-strong` (controls, 3:1).
- Text: `ink` for everything that matters, `ink-muted` for labels and meta, `ink-faint` only for disabled and placeholders.
- **`signal` is the core.** Primary button, current step, active tab underline, selected option, the mark's core. One or two per screen. Text on a `signal` fill is `on-signal`.
- **`scan`** is the cold second voice: links inside prose, a second chart series, "you are here". Never a button.
- **Status is blue/amber/red, and always worded.** `status-ok` is deliberately blue, so good and bad never depend on red/green vision. `status-danger` sits close to `signal` in lightness; that is acceptable only because every danger state carries a word and an icon. Text on status fills is `on-status`.
- No gradients on operational surfaces. Restrained image blending may support cinematic marketing art. No translucent glass. The only shadow is `shadow-lift`, for floating layers.
- **Depth comes from quiet grounds and a few doodles, not lines.** Panels stay opaque `hull` with a short `sheen` at the top; the key panel of a screen may hold one `core-glow` corner. The landing page is one continuous ground, never a stack of slides: every other section gets a soft pool of `band` light that rises out of `void` and sinks back into it, with no hard edge across the page, and lit sections that follow each other share one pool. Section headings carry the section marker instead of a rule: a small chamfered plate with the `signal` core (the logo's frame in miniature), leading the eyebrow of a landing section or the title of a content section. Character comes from AstraCore's own space doodles (`templates/_doodles.html`: ringed planet, frigate, station, probe, capsule, constellation, asteroids): line art in `doodle-ink` with `doodle-fill` bodies, `doodle-soft` shading and one `signal` core. Use at most one per section, in white space beside content, never behind text, never animated, hidden from assistive tech and from print. On wide screens (1840px and up) the empty side margins carry larger gutter art (`templates/_gutter_art.html`, drawn by `scripts/draw_gutter_art.py`: a planet with a customs office, a stargate, a mining barge at an asteroid field, a station, a fleet in warp), centred in the margin and alternating left and right down the landing page. Below that width the scene joins its section heading on the right, beside the copy, so it never reaches into the section above or leaves an empty strip over the heading. No grids, extra hairlines or stock space art.

## Typography

Three families, all on Google Fonts:

- **Barlow Condensed** (`display`): headings, titles, and the uppercase `label` style for tabs, tags, buttons and table headers. Its narrow, engineered shapes are the closest open match to EVE's own UI type.
- **Barlow** (`sans`): all running text in `body`, `body-strong`, `small`.
- **IBM Plex Mono** (`mono`): every number a pilot compares: `figure-xl` for readouts, `figure` in tables and metrics, `code` for scopes and pasted in-game text. Numbers are tabular and right-aligned in columns.

Rules: headings in sentence case; `label` in uppercase with its 0.12em tracking; no italics in UI; one `display-xl` per page at most. The static platform hero uses “All your alts. One operation.” and scales from 54px on narrow phones to 128px on wide desktops. Operational headings stay compact. The root size is 15px.

## Shape: cuts, not curves

- **Nothing is rounded.** `radius-0` everywhere; `radius-dot` only for the 8px live dot.
- **The chamfer** is the signature: cut the top-right and bottom-left corners of panels (`chamfer-md`), readouts and option cards (`chamfer-sm`), hero blocks and large images (`chamfer-lg`). Use `.ac-chamfer`, which redraws the hairline across both cuts. Buttons, inputs and tags stay square (their focus rings must not be clipped).
- **Hairlines, not shadows.** Panels are `hull` with a 1px `line` frame on `void`. Selected things get a `signal` edge; current tabs a 2px `signal` underline (`stroke-bar`).

## Layout and spacing

- A 4px grid: `space-1` to `space-12`. Panels pad `space-6` (desktop) / `space-4` (phone) and sit `space-6` apart; sections `space-8`; major bands `space-12`.
- Content max width `container`; planner pages use a fixed `rail` on the left for controls and a fluid result column.
- Controls are `control-h` tall; the top bar is `bar-h`.

Use the shared `layout.css` primitives: `ac-stack` separates sections by 32px, `ac-stack--major` separates major bands by 48px, and `ac-stack--panels` separates panels by 24px. Stacks own their gaps and reset direct child margins. `ac-page-header` groups the title and introduction; `ac-section` separates a section heading from its content. Shared panels pad 24px on desktop and 16px on phones. Keep compact readouts and dense table cells on their existing spacing scale.

The guided planner exposes the value of an hour with a native money slider, an immediate ISK/hour readout, and exact numeric entry. Goal defaults remain explicit. Preview the value while dragging, then save when the pilot commits a change; do not send a save request for every input event.
- Density is a feature: pilots compare a lot of numbers. Prefer a table to a grid of cards when there are more than six of something.

## Numbers

- ISK: full with thousands separators in tables (`9,812,400`); abbreviated in readouts (`48.2M`, `1.32B`), one decimal. Always say the unit once per block ("ISK/day").
- Time: `6h 12m`, `3d 4h`; EVE time (UTC) when it refers to downtime or contracts.
- Deltas lead with ▲, ▼ or — and use `status-ok` / `status-danger` / `ink-muted`.
- Never show a number you would not defend; when data is stale, say how stale ("last ESI refresh 3 days ago").

## Iconography

- **Lucide** (ISC) for interface icons: the Icons asset group holds the app's set. Inline them as SVG so they take `currentColor`; size 16px (`.ac-ic`) next to text, stroke 1.75. Icons lead their label; icon-only buttons need an `aria-label`.
- **EVE's own icons** for anything that exists in the game: item and commodity icons, planet types, ship renders, corporation and alliance logos, all from the EVE Image Server (`images.evetech.net`). Show game items, planets, ships, and corporation/alliance marks square at 24/32/64px. Public contributor and founder portraits are the exception: small circular identity images, paired where a pilot has opted in to an EVE/GitHub credit.
- No emoji, no illustrations of people, no stock space art.

## Imagery

The approved Orbital Command direction permits original generated marketing artwork for cinematic landing scenes, compact context headers, community storytelling and share covers. These illustrations establish atmosphere; they are not official EVE screenshots, named ships, planet types or accurate colony schematics.

- Specific game items, ships, planets, structures and valid production chains continue to use official EVE images and game data. Preserve CCP attribution.
- The broad platform hero uses `hero-platform` with its separately composed portrait source on phones. Keep headline, actions and permission language in HTML. Only the hero loads eagerly.
- PI is available today. Fittings and fleet preparation imagery illustrates clearly marked community directions linking to `/roadmap` and `/feedback?kind=idea`; artwork never registers modules.
- Operational context images occupy reserved compact regions. Every heading, description and action stays in the text column on an opaque Hull / Chart surface, including links to other planner views. Keep long labels wrapping within that column; never rely on the image gradient to make controls readable. Verify both themes and widths on either side of the 760px artwork breakpoint with `scripts/audit_context_headers.js`, then inspect the result visually. Controls and comparison tables stay on opaque Hull / Chart surfaces. CSS blending is permitted for image readability; glass and neon are not.
- Selected responsive WebP exports live in `static/img/brand/orbital-command/`, with native dimensions and provenance in its manifest. The full source kit stays in the local asset library. Jinja uses `asset()` for every source, including `srcset`.
- Original generated artwork is credited separately from CCP material in the footer and Credits page.
- The general 1200 × 630 share cover uses the supplied `platform-og.png`; PI metadata uses `pi-og.png`. Both retain the real vector wordmark and outlined self-hosted fonts.

## Motion

Instrument-like and short: 120ms linear for colour changes, 200ms ease-out for bars filling and panels opening. Nothing bounces, nothing floats on hover (no `translateY` lifts). Progress bars fill; numbers do not count up. The platform headline and controls stay still. Its cinematic image uses bounded scroll parallax (up to 48px on desktop, 12px on phones); PI story and possible-direction images use up to 24px on desktop. Only visible artwork updates, at most once per animation frame, and hidden pages pause updates. There is no automatic ambient drift. Below it, the existing illustrated PI walkthrough tells the operation in four scenes: every character and colony system, a valid P1–P2–P3 production plan, the next operating actions and consolidated pickup, then the selected sale route. Give each scene ten seconds; its headline and artwork change together with a 550ms gradient reveal and restrained crossfade. Keep the call to action and scene frame stable. Feature tabs, keyboard navigation, and pause/resume give the pilot control; choosing a feature stops automatic advancement. Pause advancement during focus and stop motion when offscreen or the document is hidden. Routes follow actual source and destination ports across desktop and mobile layouts, with cargo completing one leg before the next begins. Use real schematics, valid planet resources, and supported courier destinations; label illustrative systems, player actions, and compressed time. The selling scene offers Jita, Amarr, and local RF-K9W routes; the local route bypasses the jump freighter. It never implies live ESI activity. Respect `prefers-reduced-motion` by disabling automatic advancement, transitions, animations, and smooth scrolling. The first scene and primary action remain visible without JavaScript.

Navigation uses the AstraCore mark as a 48px disclosure control on every page. Keep the original 28px icon and 48px button geometry in every state. Show a readable Menu caption below the button while the page header is visible. Once the header leaves view, retain the compact mark; opening the menu always exposes Close. Without JavaScript, the text remains visible. Only this control stays fixed while scrolling; the wordmark and account controls scroll with the page. At widths of 1080px and above, reserve a 96px navigation gutter beside the content pane. On smaller screens, keep the full content width and reserve the control’s place in the header. After the header leaves view, blend a theme-aware gradient from the top edge through the safe area and around the control; never give this decorative layer pointer events. Protect content and controls from screen cutouts with safe-area spacing. Give Safari an opaque fixed edge in the same page colour beneath the fully opaque beginning of the gradient, so its status-bar tint can meet the fade without a seam. A touch release activates once, with its compatibility click ignored; cancel scrolling gestures and preserve keyboard activation. The frame turns, the orange core resolves into a close mark, and the menu reveals over a softened backdrop in 320ms; closing takes 180ms. Keep the wordmark as a separate home link. Group operation, account, and information links, mark the current page, and preserve the same header dimensions on mobile. The native disclosure remains usable without JavaScript. Escape restores focus to the icon; outside clicks and keyboard focus leaving the menu dismiss it. The menu stays below the control and scrolls within short viewports. Reduced motion removes the reveal and mark animation.

Marketing sections reveal over 650ms from a 24px offset after entering the reading area; application sections and new planner questions use a 300ms fade with a 10px offset. Skip entrances containing keyboard focus. Content is never pre-hidden, and artwork transforms never affect data or controls; opening disclosures use a brief fade. Comparison rows and controls respond to hover and keyboard focus in 120ms. Content remains visible without JavaScript. These transitions stop under reduced-motion preferences and never imply that cached operation data is updating live.

## States and focus

Signed-in navigation follows the pilot's work: Home, Plan, Operate, Characters. The wordmark links to Home. Plan opens the guided wizard; Area and planning Settings sit under Plan and remain reachable on phones. Keep the advanced planner available from the guided view. Community groups the project, people, release notes, roadmap and feedback without competing with the operation's four primary destinations. Signed-out navigation introduces PI and the public project pages.

The header always exposes theme switching beside the profile or login action. A sun invites Chart (light); a moon invites Hull (dark). Rotate and crossfade the icons while page colours settle in 350ms, preserve the choice across pages and tabs, and remove all motion for reduced-motion preferences. Keep both controls separate from the navigation disclosure.

The introduction follows the available PI product and possible community directions with the people building AstraCore. The credits page preserves the same contribution credit. Show public GitHub contributors in alphabetical order as a compact wrapping row, with 36px circular portraits and readable profile links. Opt-in EVE character portraits overlap the GitHub avatar slightly; the character name leads and the GitHub handle remains visible with its mark. Unlinked contributors keep their GitHub name and avatar. The origin plate uses a 48px circular founder portrait and explicitly links CosmicCarrot to @gwnmikedus. Preserve the shared typography, colour and focus tokens; avoid large contributor cards. Avoid commit-count rankings: code, documentation, testing, ideas and bug reports all help the project. Link to the contribution guide and GitHub discussion so newcomers have a clear way to join.

The origin plate follows the contributor showcase and introduces CosmicCarrot as the founding capsuleer with the official EVE portrait and verified corporation/alliance names. Keep its coffee and permanent-hosting contributions optional, link both to the same Revolut destination, and describe hosting as a funding goal while the app still runs from the founder's own machine. The plate lives on the credits page; the short landing page links to it from the hero's “Run by” line, and the footer carries a compact contributor link and support action (#316). Keep the existing `/credits#creator` link available for the origin story.

- Hover: edges step from `line` to `line-strong`; secondary buttons fill `hull-raised`; primary goes `signal-strong`.
- Selected: `signal-tint` fill plus a `signal` edge or bar.
- Disabled: `ink-faint` on `hull-raised`, no edge.
- **Focus:** a solid 2px `focus` ring (`signal`) with a 2px offset on every interactive element; inside a chamfered card it is drawn as an inset ring so the cut cannot clip it. It holds at least 3:1 on `void`, `hull` and `hull-raised` in both themes.

## Accessibility

All text pairs named in token notes are at least 4.5:1 in both themes; `line-strong`, icons and the focus ring at least 3:1. Status always has a word and an icon. Touch targets are at least `control-h` (36px) with `space-2` between them; on phones primary actions grow to 44px.

## Co-branding with Dutch Legions

AstraCore is built for these pilots, but it is not their official tool. Show the corporation logo (Partners asset group, from the EVE Image Server) only as a membership mark: "Open to members of Dutch Legions" at the size of a 32px portrait, after the AstraCore wordmark, never merged with it, never recoloured, never larger than it.

## Replacing the MVP styles

The current app (Pico + `astracore.css`, navy and cyan, rounded cards, pills and left-border alerts) is the MVP look and is retired by this system. Map old to new when migrating: `--ac-bg` → `void`, `--ac-surface` → `hull`, `--ac-surface-2` → `hull-raised`, `--ac-border` → `line`, `--ac-text` → `ink`, `--ac-muted` → `ink-muted`, `--ac-accent` → `signal` (primary actions) or `scan` (links), `--ac-gold` → `signal`, `--ac-ok`/`--ac-warn`/`--ac-bad` → `status-ok`/`status-warn`/`status-danger`, `--ac-radius` → `radius-0` plus `.ac-chamfer`. `.pill`, `.status` and `.badge` become `ac-tag`; `.flash` and `.warnbox` become `ac-notice`; `.card` becomes `ac-readout`; `.page-guide .opt` becomes `ac-option`; `.track` becomes `ac-steps`. Drop Pico rather than re-theming it.

## Community finishing details

GitHub destinations use the official Octicons GitHub mark (MIT) in `currentColor`; bug-report actions use Lucide's bug, and ideas use its lightbulb. All outbound text links use the shared `_links.html` macro: a leading destination or action symbol where appropriate, a small trailing external-link icon, and screen-reader text identifying an external site and, when applicable, a new tab. Keep each link's existing navigation behavior. This component renders without JavaScript and never adds duplicate indicators. Browser-rendered colony-template links use its `AC.externalLink` counterpart in `static/js/links.js`; VOC courier and buyback links use the same template macro.

The contribution page offers three equally weighted routes for ideas, bug reports, and source contributions using the existing hull, line, scan, and type tokens. A brief bug twitch and lightbulb glint respond to hover or keyboard focus; they run once and disappear under reduced-motion preferences. The footer shows capsuleer tips: a random one on each page, a new one every 20 seconds while the footer is on screen, and another on a press of the button. Tips are static humour, never operation status or advice based on account data. Rotation pauses while the pointer or focus is on the tip, stops in background tabs and is off under reduced-motion preferences; automatic changes are not announced to screen readers, a pressed one is. Room for two lines (three on phones) is kept so a change never moves the footer. With JavaScript unavailable, the first tip remains readable and its inactive button stays hidden. See [easter eggs](../easter-eggs.md).
