---
name: "Super Agent Harness"
description: "Cursor Operational Calm for a dense, warm-neutral agent operations workspace."
colors:
  primary: "#f54e00"
  primary-active: "#d04200"
  on-primary: "#ffffff"
  ink: "#26251e"
  body: "#5a5852"
  muted: "#807d72"
  canvas: "#f7f7f4"
  canvas-soft: "#fafaf7"
  surface-card: "#ffffff"
  surface-muted: "#efeee8"
  surface-strong: "#e6e5e0"
  hairline: "#e6e5e0"
  hairline-soft: "#efeee8"
  hairline-strong: "#cfcdc4"
  rail: "#26251e"
  rail-foreground: "#cfcdc4"
  semantic-error: "#cf2d56"
  semantic-success: "#1f8a65"
  semantic-warning: "#b45309"
typography:
  display-lg:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "36px"
    fontWeight: 400
    lineHeight: 1.2
    letterSpacing: "-0.02em"
  display-md:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "26px"
    fontWeight: 400
    lineHeight: 1.25
    letterSpacing: "-0.0125em"
  display-sm:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "22px"
    fontWeight: 400
    lineHeight: 1.3
    letterSpacing: "-0.005em"
  title-md:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "18px"
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: "0em"
  title-sm:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "16px"
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: "0em"
  body-md:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "16px"
    fontWeight: 400
    lineHeight: 1.5
    letterSpacing: "0em"
  body-sm:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "14px"
    fontWeight: 400
    lineHeight: 1.5
    letterSpacing: "0em"
  caption:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.4
    letterSpacing: "0em"
  caption-uppercase:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "11px"
    fontWeight: 600
    lineHeight: 1.4
    letterSpacing: "0.08em"
    textTransform: "uppercase"
  timeline-label:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.4
    letterSpacing: "0em"
  code:
    fontFamily: "'JetBrains Mono', 'Fira Code', monospace"
    fontSize: "13px"
    fontWeight: 400
    lineHeight: 1.5
    letterSpacing: "0em"
  button:
    fontFamily: "'Inter', system-ui, 'Helvetica Neue', Helvetica, Arial, sans-serif"
    fontSize: "14px"
    fontWeight: 500
    lineHeight: 1
    letterSpacing: "0em"
rounded:
  none: "0px"
  xs: "4px"
  sm: "6px"
  md: "8px"
  lg: "12px"
  xl: "16px"
  pill: "9999px"
spacing:
  xxs: "4px"
  xs: "8px"
  sm: "12px"
  base: "16px"
  md: "20px"
  lg: "24px"
  xl: "32px"
  xxl: "48px"
  section: "80px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    typography: "{typography.button}"
    rounded: "{rounded.md}"
    padding: "10px 18px"
    height: "40px"
  button-primary-active:
    backgroundColor: "{colors.primary-active}"
    textColor: "{colors.on-primary}"
    typography: "{typography.button}"
    rounded: "{rounded.md}"
    height: "40px"
  button-secondary:
    backgroundColor: "{colors.surface-card}"
    textColor: "{colors.ink}"
    typography: "{typography.button}"
    rounded: "{rounded.md}"
    padding: "9px 17px"
    height: "40px"
  text-input:
    backgroundColor: "{colors.surface-card}"
    textColor: "{colors.ink}"
    typography: "{typography.body-md}"
    rounded: "{rounded.md}"
    padding: "12px 16px"
    height: "44px"
  card:
    backgroundColor: "{colors.surface-card}"
    textColor: "{colors.ink}"
    typography: "{typography.body-sm}"
    rounded: "{rounded.lg}"
    padding: "24px"
  composer:
    backgroundColor: "{colors.surface-card}"
    textColor: "{colors.ink}"
    typography: "{typography.body-md}"
    rounded: "{rounded.lg}"
    padding: "0 12px"
    height: "auto"
  badge-pill:
    backgroundColor: "{colors.surface-strong}"
    textColor: "{colors.ink}"
    typography: "{typography.caption-uppercase}"
    rounded: "{rounded.pill}"
    padding: "4px 10px"
  navigation-rail:
    backgroundColor: "{colors.rail}"
    textColor: "{colors.rail-foreground}"
    typography: "{typography.body-sm}"
    rounded: "{rounded.none}"
    width: "64px"
  timeline-stage:
    backgroundColor: "transparent"
    textColor: "{colors.body}"
    typography: "{typography.timeline-label}"
    rounded: "{rounded.none}"
    padding: "0"
    height: "20px"
  timeline-stage-done:
    backgroundColor: "transparent"
    textColor: "{colors.semantic-success}"
    typography: "{typography.timeline-label}"
    rounded: "{rounded.none}"
    padding: "0"
    height: "20px"
---

# Design System: Super Agent Harness

## Overview

**Creative North Star: "Cursor Operational Calm"**

Cursor Operational Calm keeps a dense Agent workspace familiar and readable while giving it a warm editorial material. The canvas is cream rather than white, the ink is warm rather than absolute black, and hairlines replace elevation. Existing navigation, task flows, API contracts, bilingual content, and native web controls remain intact; this is an Operate system, not a marketing-page layout.

Cursor Orange is deliberately scarce: it identifies primary actions and the product mark, never general selection or decoration. Quiet line icons and muted labels make thinking, reading, searching, editing, and completion scannable without turning the execution record into a row of colored buttons. Inter implements the documented open substitute for the licensed CursorGothic; JetBrains Mono handles code and machine-oriented data.

**Key Characteristics:**

- Warm cream canvas, warm near-black ink, and white cards separated by hairlines.
- One Cursor Orange action color used only for primary CTAs and the brand mark.
- Display typography at weight 400, with 500 for controls and 600 for component titles.
- Eight-pixel controls, twelve-pixel cards and composer, and pills reserved for badges.
- Neutral line-icon stage labels scoped to the in-product Agent timeline, with Semantic Success reserved for completion.
- No UI shadows, decorative gradients, or marketing-style page organization.

## Colors

The palette is restrained and functional: warm neutrals carry structure, orange marks direct primary action, and semantic colors appear only in their assigned contexts.

### Primary

- **Cursor Orange** (`{colors.primary}`): Primary CTA fill, active send action, primary creation actions, and brand mark.
- **Cursor Orange Active** (`{colors.primary-active}`): Pressed primary-action background.
- **On Primary White** (`{colors.on-primary}`): Text and icons on orange or gold fills.

### Neutral

- **Warm Ink** (`{colors.ink}`): Display, body emphasis, navigation rail, and strong structural controls.
- **Running Text** (`{colors.body}`): Readable secondary copy and supporting values; also the muted-foreground token for accessible small text.
- **Muted Warm Gray** (`{colors.muted}`): Incidental labels and disabled-adjacent content where contrast permits.
- **Canvas Cream** (`{colors.canvas}`): Application page floor and main conversation surface; never replaced by a pure-white page floor.
- **Canvas Soft** (`{colors.canvas-soft}`): Contextual navigation and quiet secondary panes.
- **Card White** (`{colors.surface-card}`): Inputs, cards, dialogs, menus, and the composer against the cream canvas.
- **Muted Surface** (`{colors.surface-muted}`): User bubbles, hover states, tab tracks, and subtle tonal grouping.
- **Strong Surface** (`{colors.surface-strong}`): Neutral badge fills and stronger inactive control backgrounds.
- **Hairline**, **Hairline Soft**, and **Hairline Strong** (`{colors.hairline}`, `{colors.hairline-soft}`, `{colors.hairline-strong}`): Dividers, card outlines, and field borders.
- **Rail Ink** and **Rail Foreground** (`{colors.rail}`, `{colors.rail-foreground}`): The persistent 64px application rail and its muted icons.

### Timeline

- **Thinking, Reading, Grepping, and Editing:** Muted Foreground text and 14px neutral line icons distinguish the stage without a filled surface.
- **Done:** Semantic Success text and a check icon mark successfully completed tool groups, runs, and events.

### Semantic

- **Semantic Success** (`{colors.semantic-success}`): Healthy connections, successful tool states, and completed-status indicators.
- **Semantic Error** (`{colors.semantic-error}`): Failures, validation errors, and destructive actions.
- **Semantic Warning** (`{colors.semantic-warning}`): Attention-needed run states, partial or review-required deliveries, and step-limit notices. Never improvise amber outside this token.

**The One Voltage Rule.** Cursor Orange is reserved for primary CTAs and the brand mark. Navigation selection uses warm neutral washes; timeline labels never become buttons, links, or general status colors.

## Typography

**Display Font:** Inter, with system-ui, Helvetica Neue, Helvetica, Arial, and sans-serif fallbacks.
**Body Font:** Inter at weights 400, 500, and 600.
**Code and Data Font:** JetBrains Mono, with Fira Code and monospace fallbacks.

**Character:** Display text is editorial rather than bombastic: weight 400 with slight negative tracking. Component titles use weight 600, controls use 500, and reading text stays at 400. Chinese text uses the system fallback after Inter while retaining the same scale and weights.

### Hierarchy

- **Display Large** (400, 36px, 1.2 line-height): Empty-chat greeting and connection statement; 32px on mobile.
- **Display Medium** (400, 26px, 1.25 line-height): Management-page headings and setup card headings.
- **Display Small** (400, 22px, 1.3 line-height): Dialog titles and focused section headings.
- **Title Medium** (600, 18px, 1.4 line-height): Card titles and major component labels.
- **Title Small** (600, 16px, 1.4 line-height): List labels and compact grouped headings.
- **Body Medium** (400, 16px, 1.5 line-height): Conversation, Markdown, forms, and composer text.
- **Body Small** (400, 14px, 1.5 line-height): Dense management content, buttons, menus, and tabs.
- **Caption** (400, 13px, 1.4 line-height): Supporting labels and compact descriptions.
- **Caption Uppercase** (600, 11px, 0.08em tracking): Badges.
- **Timeline Label** (400, 12px, normal tracking): Inline stage names paired with 14px line icons.
- **Code** (400, 13px, JetBrains Mono): Code, paths, hashes, timestamps, counts, and machine values.

**The Display Four-Hundred Rule.** Display typography never uses bold weights. Reserve 600 for component titles and emphasized labels, and 500 for buttons and navigation.

## Layout

The application fills the viewport and delegates scrolling to navigation, conversation, or management regions. A 4px base rhythm supports alignment; recurring gaps are 8, 12, 16, 20, 24, 32, and 48px. Dense task flows do not import the marketing page's 80px section spacing.

On wide screens, a 64px application rail and approximately 256px contextual sidebar sit beside a fluid cream workspace. Chat reading content caps near 768px; management content caps near 1200px where a reading container is useful. The chat toolbar remains at least 64px high. Master-detail pages retain their existing split layouts and panel docks.

Below 768px, contextual navigation becomes an off-canvas sheet and docked chat panels become sheets. Below 640px, example tasks become a single column and the empty-chat display drops from 36px to 32px. Coarse-pointer controls have a minimum 44px target, including icon actions. The composer remains stable in both empty and active conversation states; its text area grows to six 24px lines before scrolling internally.

## Elevation & Depth

The system is flat. Cards, dialogs, menus, tabs, navigation, and buttons use no drop shadows. White-on-cream contrast, warm tonal surfaces, and one-pixel hairlines establish hierarchy. Overlays use functional dimming and optional backdrop blur for occlusion, not decorative elevation. Focus rings communicate keyboard state rather than depth.

**The Hairline-Only Rule.** Do not introduce elevation tiers, ghost borders with shadows, or soft floating-card mosaics. Structure comes from surface changes and hairlines alone.

## Shapes

Use 4px for inline tags, 6px for compact rows, 8px for buttons, inputs, selects, menus, disclosure rows, and rail items, and 12px for cards, dialogs, execution panels, approval surfaces, and the chat composer. Sixteen-pixel rounding is rare. Pills are reserved for badges, switches, progress tracks, and avatar silhouettes.

Cards clip their content to a 12px outline. Buttons are rectangular with gently curved corners, not capsule actions. Circular geometry remains limited to avatars, radio indicators, and small status dots.

## Components

### Buttons

- **Primary:** Cursor Orange fill, white label, 40px height, 18px horizontal padding, 14px/500 label, and 8px radius. Press state uses Cursor Orange Active.
- **Secondary:** White fill, warm ink label, strong hairline border, and 8px radius.
- **Ghost:** Transparent at rest and muted warm surface on hover or expansion; used for dense utility actions.
- **Destructive:** Semantic Error text on a low-opacity error surface.
- **Focus and disabled:** Two-pixel orange focus ring with offset; disabled controls reduce opacity and reject pointer input.

### Inputs / Fields

- **Style:** White surface, strong hairline border, 8px radius, 44px default height, 16px text, and 16px horizontal padding.
- **Composer:** White 12px container on the cream work surface, with writing above a separate action row. The leading + menu groups attachments and capabilities; voice, stop, and send actions sit at the trailing edge.
- **Focus and error:** Orange border and restrained focus ring; Semantic Error identifies invalid fields.
- **Code and data:** JetBrains Mono is used for paths, code, hashes, model metadata, and numeric measurements rather than as decoration.

### Cards / Containers

- **Style:** White surface, 12px clipped radius, hairline border, and no shadow.
- **Padding:** Twenty-four pixels for standard cards, 16–20px for compact task surfaces.
- **Execution:** The run record is a transparent inline timeline with a single text-and-icon disclosure, not a filled button or card. Intermediate replies and completed thinking stay available inside it; final prose remains outside and appears once.
- **Approvals and delivery:** Use the same white 12px surface and hairline, with action hierarchy carried by button variants.

### Navigation

- **Application rail:** A fixed 64px warm-ink column with 8px icon cells, muted warm-gray icons, and a translucent white active wash. The product mark uses Cursor Orange.
- **Contextual sidebar:** Canvas Soft background, hairline separation, neutral selected rows, and 14px labels. Primary creation actions may use orange.
- **Toolbar:** Sixty-four-pixel minimum height with native select, button, tab, and menu affordances. Navigation and selection do not use orange as a substitute for hierarchy.

### Badges and Agent Timeline

- **Neutral badges:** Strong Surface fill, warm ink text, 11px/600 uppercase labels with 0.08em tracking, and pill geometry.
- **Thinking:** Sparkles icon and muted text for reasoning and active execution.
- **Reading:** Book icon and muted text for source and file reads.
- **Grepping:** Search icon and muted text for search and retrieval.
- **Editing:** File-pen icon and muted text for edits and writes.
- **Done:** Check icon and Semantic Success text for successful completion.
- **System:** Info icon and muted text for run lifecycle events in the event log.
- **Tool:** Wrench icon and muted text for generic or partially failed tool groups; never label tool work as Thinking.
- **Behavior:** Tool type determines the stage; successful generic tool groups use Done, others use Tool. Event-log stages come from the recorded run state, never from guessing against prose. Stage rows stay transparent at rest and brighten to foreground on hover, without pill or button surfaces.

### Dialogs and Overlays

- **Style:** White surface, 12px radius, hairline border, 24px padding, 22px/400 title, and no shadow.
- **Footer:** Muted warm surface with a top divider; actions stack on narrow screens and align right on wider screens.
- **Mobile:** Preserve viewport gutters, visible close controls, and 44px coarse-pointer targets.

### Motion

Routine state transitions use 150–200ms color changes. The empty and active chat share one restrained 240ms arrival with a 4px vertical offset while the composer remains stationary. Reduced-motion mode collapses animation and transition durations and disables smooth scrolling.

## Do's and Don'ts

### Do:

- **Do** use the warm cream page floor and white cards rather than a pure-white application floor.
- **Do** reserve Cursor Orange for primary CTAs and the brand mark.
- **Do** keep display typography at weight 400 and use Inter as the documented CursorGothic substitute.
- **Do** render code and machine data in JetBrains Mono.
- **Do** keep buttons and inputs at 8px and cards, dialogs, and the composer at 12px.
- **Do** use neutral line icons and text for Agent timeline stages, reserving Semantic Success for completion.
- **Do** preserve native controls, 44px coarse-pointer targets, visible focus, and reduced-motion support.
- **Do** keep final answers outside process disclosures and preserve intermediate execution content inside them.

### Don't:

- **Don't** introduce a second brand action color or use orange for ordinary selection and decoration.
- **Don't** use bold display typography or replace Inter with a different personality font without changing the pinned brief.
- **Don't** add drop shadows, decorative gradients, glass surfaces, or floating-card dashboard mosaics.
- **Don't** use filled or pastel stage labels in the execution timeline.
- **Don't** turn buttons back into capsules or enlarge cards beyond the established 12px radius.
- **Don't** duplicate final prose or hide intermediate replies and completed thinking outside the execution record.
- **Don't** shrink touch targets, remove keyboard focus, or change routes and API behavior for visual reasons.
