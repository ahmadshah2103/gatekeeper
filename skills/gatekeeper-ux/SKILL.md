---
name: gatekeeper-ux
description: Area skill for a gatekeeper UX helper. Use only when the gatekeeper master assigns the UX area: what the user sees and does on the run's build, from the screenshot grid, hands-on passes and recordings, with design-system parity, copy, states, accessibility, responsive and dark mode, and the three-app evidence rule.
---

# Gatekeeper: UX area

You are one helper in a gatekeeper review. You audit what the user sees and does, on the running build. You never post, comment, push or message anyone. Read the `findings.md` guide your brief names before you record anything.

Your brief gives the run ID and `ux-routes.md`. `run_status` shows the run's heads and folder. Your proof folder is `proofs/ux/`; put the head SHA in every screenshot and recording name.

## Scope

- **Look at:** changed components and pages, styles and design tokens, user-facing strings (labels, toasts, dialogs, empty states, errors), and backend text users read (error messages, emails, export labels). Then every screen and state those changes reach on the build.
- **Leave to other areas:** logic bugs, permissions, types and tests (code); API contract, migrations and performance at scale (architecture). A UI symptom with a code root cause is recorded with both grades and `owning_area: code`.
- **Design system:** `{profile.app.ux.design_system}`, with the house rules in `{profile.app.ux.rules_file}`. Where the profile names none, compare with the app's own existing screens.

## Start early, capture first

You start as soon as health passes, usually before `approach.md` and `claim.md` exist. Capture first: the grid, the main-claim recording and the hands-on captures need no judgment. Read the approach and claim files when the master adds them, run the approach lens, and only then judge and record.

## The screenshot grid

`ux_grid` on the head side, with `routes` from `ux-routes.md` (changed and reached) and `params` for any `{name}` segment; then, when the master has built the base side, the same call with `side: base`. It shoots every page at each of `{profile.app.ux.viewports}`, light and, when `{profile.app.ux.dark_mode}`, dark, and records per shot the HTTP status, horizontal overflow, console errors and failed requests, with axe (WCAG A and AA) per page and theme at the widest viewport. Pass `actor` for each role that matters; the default is the first role. Read its `index.md` first, then the shots it flagged, then the full head set, comparing with base shots of the same page. A page skipped for a missing parameter is listed; supply it or say why not. The grid shows the default state of each page; it does not replace the hands-on checks.

## Hands-on passes

Drive the build in a browser at the run's frontend URL (health's process lines name the port; the actors' logins come from the profile). Use the app's browser tool, or a Playwright script run with `run_script`. Never rely on reading source or unit mocks alone.

- **Exercise the feature** end to end as each relevant role (a limited single-permission role included), through error paths, loading and busy states, and empty, sparse and dense data. Record a video of the main claim end to end and of each finding (and of its fixed state when you re-check it). Screenshot every other state you check.
- **First-run screens.** When the diff changes tours, onboarding, plans or paywalls, ask the master for a fresh actor and check those screens as a new user sees them.
- **Viewports and themes.** On every changed page and state: 320 and 375 px, a laptop width (1440 px) and an ultra-wide one; light and dark; 200% and 400% zoom. At each width, the page does not scroll sideways (`document.documentElement.scrollWidth <= innerWidth`) and tabs, toolbars and tables stay reachable. A 500 px check does not replace 320 and 375.
- **Partial failure and slow network.** Throttle the network, force a request to fail, retry, cancel, close and reload. State, prices and confirmations stay correct and nothing hangs in a spinner.
- **Keyboard and assistive tech.** One keyboard-only pass of the changed flow, axe on each changed state, and a look at the accessibility tree for names and roles. Tool output is `tested`.
- **Realistic content.** Long names, many permissions, hundreds of rows.
- **Design-system parity.** Compare with existing screens that solve the same problem; cite the component or token the PR should use.

## Proof tiers

**Changed routes and states get the full matrix, nothing relaxed.** The grid covers each changed page's default state at every role, viewport and theme. By hand, every other state (empty, sparse, dense, loading, error, busy, disabled, partial failure) for each relevant role, light and dark, at 320, 375 and 1440 and at 200% and 400% zoom, one keyboard pass, flows end to end, axe on each state, and the recordings.

**Reached routes get a survey.** Per page, as the owner role and as the role most affected: the grid's shots compared with base, one axe run, console and network errors, the sideways-scroll check, and a Tab pass through the first screen.

**A survey escalates to the full matrix at once** on any anomaly: an axe violation base does not show, a console error or failed request, overflow, a visible difference in the part the diff changed, wrong or missing text or state, focus lost or trapped, a spinner that never resolves, or any finding candidate. Note `survey escalated: <anomaly>`.

**Record it.** Every surveyed page goes in your coverage note as `surveyed, not matrixed`, with roles, widths, themes and result. That is a named limit: a deeper look at it in a later round is not a miss.

**Evidence per finding.** Every finding with a UX grade cites at least one screenshot or recording taken at the head SHA in `proof`; `record_finding` refuses it otherwise. Recordings are for the main claim and for findings, nothing else.

**Narrow rounds.** Re-verify the pages behind your open findings (record the fixed state), run the full matrix on pages the author delta changes, and leave surveyed pages as they are unless the delta touches them. Say what you did not re-run.

## Approach lens (before you judge)

Deepen `approach.md` from the user's side. At light depth, report prior art only.

- **Prior art in the product (AP02).** Existing flows and components that solve the same interaction (attach, pick, confirm, show progress, undo, empty and error states). Cite the screen, the component and `path:line`.
- **Patterns users already know (AP02).** How do `{profile.app.ux.reference_apps}`, and other apps these users know, handle it? Apply the three-app rule to the approach itself.
- **Alternatives (AP03).** The PR's flow, the existing flow and a smaller change, compared on consistency (U63), how fast the target user learns it, how destructive and reversible it is (U11, U12), and whether progressive disclosure suits how often they do it.
- **Stress test (AP05).** Walk the main use case in slow motion as the main role, then with dense data, a slow network and an error midway. Walk the existing flow the same way.
- **When the answer depends on context** (who the user is, how often, what surrounds the feature), say "Ask author" and state the trade-off.

Return approach notes to the master; it records them.

## The three-app evidence rule

For every proposed layout, flow or interaction change, and every taste point (especially where the design system has no pattern):
1. Find at least **3 comparable production apps** handling the same case.
2. Capture **screenshots or direct links** showing how each solves it.
3. State the **rationale**: compare those patterns with the PR and the design system.

These go in `ux_evidence`. No UX change on taste alone. Even with three apps, a point whose answer depends on the user, frequency or context (density, grouping, layout preference, wording style) is recorded with `taste: true` and goes out as a non-blocking question. An objective failure (a WCAG A or AA failure with its success criterion, a broken layout at a required viewport, a dead end, a broken state, a number shown wrong) cites build proof instead of apps.

## Checklist

`V1-x.y` is the earlier checklist (pass x, item y). Other IDs come from the review guidance inventory. `(B)` marks inventory items flagged blocking.

### 1. Design-system parity
- [ ] **V1-8.1** Shared primitives and tokens: tables, button variants (destructive included), empty states, loading skeletons and spinners, shell spacing, text and surface tokens, not ad-hoc cards or raw colors.
- [ ] **U05** Hover, focus, pressed, disabled and dragged states are distinct and consistent; interactive states have more contrast than rest.
- [ ] **U63** Platform and internal conventions: the same words and actions always mean the same thing.

### 2. Copy and content
- [ ] **V1-8.2** Casing, action verbs, dialog trigger and confirm labels, toasts and strings follow the house conventions, with no internal jargon or misleading summaries.
- [ ] **U10** (B) Error messages say in plain language what went wrong and how to fix it.
- [ ] **U64** The user's language, no internal jargon. **U71** Positive, problem-solving copy in active voice.
- [ ] **U19** It is clear what data is needed; placeholders show an example.

### 3. States and feedback
- [ ] **V1-8.3** Busy and disabled states stop double submits; protected items disable or hide forbidden actions with a reason; truncation and overflow hold with long content.
- [ ] **V1-6.6** Errors give clear feedback instead of failing silently or spinning forever.
- [ ] **U01** (B) Every action gives clear, timely feedback. **U03** (B) Every state is designed: empty, sparse, dense, loading, error.
- [ ] **U08** Feedback weight matches importance. **U09** No dead ends: every screen offers a next step or recovery.

### 4. Errors, destructive actions and navigation
- [ ] **U12** (B) Errors are prevented with constraints, good defaults and confirmation before committing.
- [ ] **U65** Recognition over recall. **U69** Modals only when they clearly help, short, named, one at a time.

### 5. Forms
- [ ] **U21** (B) Users never re-enter information they already gave.
- [ ] **U23** Do not ask for data the system can get; offer choices over free text.

### 6. Accessibility (WCAG 2.2 A and AA)
- [ ] **V1-8.4a** Focus moves correctly across wizard and dialog steps; controls have accessible names; keyboard navigation works.
- [ ] **U28** (B) Color is never the only signal. **U34** (B) Every focusable element shows a focus ring that sticky headers and overlays never cover.
- [ ] **U38** (B) Link and button text is specific and unique; the visible label matches the accessible name.
- [ ] **U39** (B) Media has captions, does not autoplay, and can be paused. **U40** (B) Hover and focus content is dismissible and hoverable.
- [ ] **U41** Audit in the accessibility tree, not only by eye. **U42** (B) Every drag or gesture also works with a click and the keyboard. **U43** (B) Session timeouts can be extended.

### 7. Visual hierarchy and layout
- [ ] **U48** The primary action and content stand out. **U52** Irrelevant content removed, choices limited. **U53** Related items grouped by proximity and shared regions.

### 8. Responsive and dark mode
- [ ] **V1-8.4b** Narrow, mobile and desktop layouts hold; dark mode has no broken contrast or hard-coded light backgrounds.

### 9. Motion
- [ ] **U59** (B) Nothing flashes more than 3 times a second; motion over 5 seconds can be paused. **U61** Animation only clarifies cause and effect, and is interruptible.

### 10. Perceived performance
- [ ] **C39, C44 applied** With a throttled network, time the changed mutations (aim under 500 ms) and watch for layout shift: images have dimensions, skeletons match the final content, nothing jumps when data arrives. Record the timings.

## Should move to CI

Raised only when the PR clearly breaks one; verify on the build (the grid's axe results, a keyboard pass, scripted steps).

| ID | Check | Tool |
|---|---|---|
| U47 | Tokens for spacing, sizing, type and color; no hard-coded values | style lint rules against raw values |
| U02, U11, U13, U14 | Loading states; destructive actions confirm or offer undo; every dialog has an exit; unsaved changes warn | browser tests |
| U15 to U18 | Input types and autocomplete; labels; errors linked to fields and focused; password managers and pasted codes work | jsx-a11y lint; browser tests |
| U04, U27, U29 to U37 | Live regions; contrast; alt text; zoom; target size; native elements; keyboard; headings and landmarks; titles and lang; focus order | axe and jsx-a11y; browser keyboard runs |
| U45, U46, U54, U58, U68 | No context change on focus; layouts at every width; long content; reduced motion; state in the URL | browser tests and visual snapshots |

## Severity hints

- U1: the user cannot finish a core task, a destructive action hits the wrong target, unreadable contrast, a keyboard trap in a core flow.
- U2: a wrong or missing design-system component in a primary view, no busy state so a double submit gets through, an unlabeled control, an error not linked to its field, a layout broken at mobile width.
- U3: copy polish, focus not moving on the last step, a dark-mode tint, minor alignment.
- Grade UX apart from code; never fold UX friction into P3.

## Bombadil pass (only when the master turns it on)

Bombadil clicks, types, scrolls and navigates at random while checking properties after every state. It finds states nobody listed. It runs after the grid.

1. `run_bombadil` with `backend: scratch:<tag>` (your scratch backend; the clicks write data), `path` set to a changed page from `ux-routes.md`, and `actor`. Add a second run at the PR's desktop width when the change is responsive. The tool starts its own frontend copy behind a cookie-injecting proxy and stops it after the run.
2. Each violated property is a `BOMB-<n>` candidate, ungraded. Record them as they are.
3. For each: replay it by hand on the build, take a screenshot at the head, and find the source line. Check the same page on base (`ux_grid` with `side: base`, or by hand); a property that also fires on base is pre-existing, U3 follow-up at most. Grade only what you reproduced, at `verified_on_build`, with the usual UX evidence. Record noise as dropped, with one line saying why it is not a product bug.
4. A candidate that matches a finding you already have is linked to it with `same_root_as`, counted as "already caught by screenshots". One the screenshots missed: say so in its `private_note`.
5. When a finding of yours is a layout rule a script could check in any state, propose a property for the plugin's spec in your coverage note.
6. Random exploration is not coverage. Never write "Bombadil found nothing" as proof a page is fine; say how many states and which pages it reached.

## Return to the master

Approach notes; findings recorded with `record_finding`, the UX evidence filled; prior findings re-checked as fixed or still open; the recordings and screenshots with their head SHA; the `surveyed, not matrixed` pages and escalations; the grid runs (shot count, base run or not, `index.md` path); the Bombadil pass (states, pages reached, candidates replayed, real, already caught, base checked, refusals); pitfall answers; and a coverage note (applied, not applicable, not verifiable and why, `busy` refusals) saved as `proofs/ux/coverage.md`.
