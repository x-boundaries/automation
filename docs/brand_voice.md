# X-Boundaries brand voice and visual guide

DRAFT for owner review. Status: G0 proposal, not yet adopted.

This guide is the one source for how X-Boundaries frontends read and look: staff dashboards, email reports, artifacts, how-to text and customer-facing pages. It is derived from the public website x-boundaries.com as it stood on 6 Dec 2026 (Shopify theme Expanse 5.1.0). Load it before building or restyling any frontend in this repository.

Facts read from the site are marked **(site)**. Choices this guide makes on top of them are marked **(proposal)**.

## 1. Voice in one paragraph

X-Boundaries talks like a well-travelled specialist behind the counter: plain, practical and quietly confident. It says what the gear does, where it works and what to watch out for, in short sentences and Singapore (British) spelling. It speaks as "we" to "you", leads with function, and lets real specs carry the weight instead of adjectives. It does not shout: no exclamation marks, no emoji, no hype.

## 2. Voice rules

1. **Function first.** Say what it does, then where it helps. **(site)** "Warmth that packs small." / "Gear earns its keep on the trail, not the shelf."
2. **Short sentences.** Most site sentences run 6 to 20 words. Headings are 2 to 6 words. **(site)**
3. **We and you.** "We" is X-Boundaries; the reader is "you". **(site)** "We want you to be confident in every X-Boundaries purchase."
4. **Singapore English.** British spelling: colour, travellers, maximise, authorised, personalised. **(site)**
5. **Specs are facts, not adjectives.** Use labelled spec lines with units, as on product pages: `Weight: 423g`, `Insulation: 800 Fill Power EX Down`. **(site)**
6. **Honest about limits.** Name what can go wrong and the exclusions. **(site)** "They are also easy to get wrong" (trekking poles guide).
7. **Calls to action are verb + object, sentence case.** "Shop the sale", "View all", "Browse all trips", "Add to cart". **(site)**
8. **No exclamation marks, no emoji** in X-Boundaries' own copy. **(site)** The only ones on the home page come from the customer review widget.
9. **Dates day-first, money with the currency.** "31 Dec", "31 December 2026", "S$123.45". **(site)** Always write S$, never a bare $. **(proposal: the signup form uses a bare $; see section 9.)**
10. **Middle dot for compact facts.** "Authorised distributor · Singapore", "25% off in cart · ends 31 Dec". **(site)**

### Two registers, one voice (proposal)

| | Customer register | Staff register |
|---|---|---|
| Used for | Shopify pages, customer emails, product copy, XT trip text | Dashboards, ops and accounts emails, artifacts, how-to text |
| Goal | Help the customer choose and feel ready | Help staff act quickly and correctly |
| Tone | Warm, outdoorsy, a little evocative in headings | Plain, direct, no flourish |
| Headings | Short image or benefit ("Light & Fast.") | Short label of what is shown ("Top sellers", "Needs attention") |
| Body | 1 to 3 short sentences, then specs or a list | One-line status first, then the detail |
| Shared | We/you, British spelling, S$, day-first dates, no "!" or emoji, verb-first buttons, sentence case | |

## 3. Do and don't

| Do | Don't |
|---|---|
| "Warmth that packs small." | "Experience unparalleled, next-level warmth!!" |
| "Discount applied in your cart. Ends 31 December 2026." | "Hurry, limited time only, don't miss out!" |
| "Weight: 423g" as its own spec line | "Super lightweight" with no figure |
| "Reload" / "Shop the sale" / "View all" | "Click here", "Submit", "Go!" |
| "Stock export failed this hour. The dashboard still shows the 13:00 figures." | "ERROR run_failed:sql_connect" as the only words a person sees |
| Sentence case: "Top sellers by category" | Title Case Everywhere Or ALL CAPS SENTENCES |
| S$123.45, 31 Dec 2026, 14:05 SGT | $123.45, 12/31/26, 2pm-ish |
| "Montbell", "icebreaker", "Kolon Sport", "Leatherman" written the same way every time | "montbell" in one button and "Montbell" in the next line |
| Say what to do next: "Forward this email to Claude." | Leave the reader to guess the next step |
| Machine codes in a small muted line under the plain sentence | Machine codes in headings or subject lines on their own |

## 4. Vocabulary

**Use (site words):** gear, kit, kit up, trail, trek, layers, base layers, down, waterproof shell, packs small, light and fast, authorised distributor, authentic, specialist, adventure, outdoors, travel, in store, online order, exchange, pick up.

**Use (staff register, proposal):** item code (SKU), units, on hand, reload, needs attention, period, ex-GST, before fees / after fees, latest run, last updated.

**Avoid:** unparalleled, revolutionary, game-changing, epic, insane, must-have, hurry, act now, deal of the century, click here, submit (for anything that is not a form), "Dear valued customer", "kindly be informed".

**Brand and product names:** write each brand the way the site's body copy writes it: Montbell, icebreaker (lower case), Kolon Sport, Smartwool, Leatherman, BioLite, GORE-TEX. The company is **X-Boundaries** (capital X, capital B, hyphen); the sister travel company is **X-Trekkers**. In a letter-spaced wordmark line it may be set as X-BOUNDARIES.

## 5. Visual identity

### 5.1 What the site uses (site)

| Element | Value |
|---|---|
| Page and surfaces | White `#ffffff`; dimmed `#f2f2f2`; trust bar sand `#f6f4ee` with border `#e3dfd2` |
| Text | Body `#000000`; prices `#1c1d1d`; nav and toolbar text charcoal `#343230` |
| Buttons | Primary `#393939`, white text, square corners (radius 0), padding 11px 20px; on photos a white button with dark text |
| Brand dark band | Navy `#0f1e3d` (seasonal sale section) |
| Footer | Charcoal `#343230`, text `#e8e8e1`, rule `#504d4b` |
| Sale and savings | Rendered sale price `#c0392b`; theme sale tag and cart dot `#ff6600` |
| Theme colour schemes (defined, little used) | Red `#ba4444`, brown `#453321`, forest green `#1f513f` |
| Headings font | Abel 400, letter-spacing 0.02em, line height 1.4; nav links Abel 15px upper case, 1.8px tracking |
| Body font | Open Sans 400, 16px, line height 1.7 |
| Inputs | Square corners (radius 0) |
| Product cards | Light grey image well, radius 10px |
| Layout | Page width 1500px (narrow 1000px), gutters 17px small / 40px large |
| Logo | Hand-drawn brush "X" with a mountain-ridge line and "-BOUNDARIES" in spaced capitals; charcoal on light backgrounds, white over photos |
| Photography | Real outdoor scenes in natural, soft light (mist, forest, water, mountains); one person in motion, small in the frame; products as clean packshots on white or light grey |

### 5.2 Design principles (proposal)

- **Quiet and functional.** Mostly white and warm neutrals, one dark brand band (navy) per screen, colour reserved for status and sale.
- **Square edges for actions.** Buttons, inputs, tabs and badges use radius 0, like the site. Cards and panels may use up to 10px, like product cards.
- **Abel for headings, Open Sans for everything else.** Abel only at 18px and above (it is thin). Numbers in Open Sans with tabular figures.
- **Status never by colour alone.** Every status colour sits next to a word (OK, WARN, FAIL) or an icon with a label.

## 6. Tokens

Copy this block as-is into dashboards and artifacts. Email renderers use the same hex values inline (email clients ignore CSS variables).

```css
/* X-Boundaries tokens. Source: docs/brand_voice.md. */
:root {
  /* Fonts. Abel and Open Sans are Google Fonts; the system stacks are the fallback. */
  --xb-font-display: "Abel", "Arial Narrow", "Helvetica Neue", Arial, sans-serif;
  --xb-font-body: "Open Sans", -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  --xb-font-num: "Open Sans", -apple-system, "Segoe UI", Roboto, Arial, sans-serif; /* with font-variant-numeric: tabular-nums */

  /* Surfaces and text (light) */
  --xb-page: #f6f4ee;       /* sand, from the site's trust bar */
  --xb-surface: #ffffff;
  --xb-surface-dim: #f2f2f2;
  --xb-ink: #1c1d1d;        /* site price colour */
  --xb-charcoal: #343230;   /* site nav text and footer */
  --xb-muted: #6b6661;      /* proposal: warm grey between charcoal and line */
  --xb-line: #e3dfd2;       /* site trust-bar border; decorative only */
  --xb-line-strong: #8c867d;/* proposal: input borders and dividers that must be seen (3:1) */

  /* Brand */
  --xb-navy: #0f1e3d;       /* site dark band: headers, email bands */
  --xb-on-navy: #ffffff;
  --xb-on-navy-muted: #c9d2e3;
  --xb-accent-text: #0f1e3d;/* links and selected tabs on light */
  --xb-action: #393939;     /* site primary button */
  --xb-on-action: #ffffff;
  --xb-sale: #c0392b;       /* site sale price */
  --xb-orange: #ff6600;     /* site sale tag and cart dot: dots and bars only, never under white text */

  /* Status (proposal; good is the site's forest green scheme) */
  --xb-good: #1f513f;  --xb-good-soft: #e4efe9;
  --xb-warn: #8a5300;  --xb-warn-soft: #fbf0dc;
  --xb-crit: #b3261e;  --xb-crit-soft: #fbe4e2;
  --xb-focus: #0f1e3d;

  /* Shape and space */
  --xb-radius-control: 0;   /* buttons, inputs, tabs, badges: square like the site */
  --xb-radius-card: 10px;   /* panels and cards: like product cards */
  --xb-space: 8px;          /* multiples: 4, 8, 12, 16, 24, 32, 48 */
  --xb-page-width: 1500px;
}

@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --xb-page: #141312;  --xb-surface: #1e1c1b;  --xb-surface-dim: #262422;
    --xb-ink: #e8e8e1;   /* site footer text */
    --xb-charcoal: #e8e8e1;  --xb-muted: #a8a29a;
    --xb-line: #34312e;  --xb-line-strong: #6e6862;
    --xb-accent-text: #9fb4dd;
    --xb-action: #e8e8e1;  --xb-on-action: #141312;
    --xb-sale: #f08a7e;
    --xb-good: #7fc4a3;  --xb-good-soft: #1b2f26;
    --xb-warn: #e6b35c;  --xb-warn-soft: #33260f;
    --xb-crit: #f28b82;  --xb-crit-soft: #3d1d1b;
    --xb-focus: #9fb4dd;
    /* --xb-navy stays #0f1e3d: the header band is the same in both modes */
  }
}
```

A page with its own light/dark switch repeats the dark values under `:root[data-theme="dark"]`.

### Type scale (proposal)

| Role | Font | Size / line height | Notes |
|---|---|---|---|
| Display (page title) | Abel | 32px / 1.2 | Customer pages may go to 50px like the site |
| Page heading | Abel | 24px / 1.3 | |
| Section heading | Abel | 20px / 1.3 | Sentence case, no upper case |
| Eyebrow / wordmark line | Open Sans 600 | 12px, letter-spacing 0.12em, upper case | e.g. X-BOUNDARIES · STOCK |
| Body | Open Sans 400 | 15px / 1.55 (staff), 16px / 1.7 (customer) | |
| Label, caption | Open Sans 400 | 13px / 1.4 | `--xb-muted` |
| Numbers in tables and KPIs | Open Sans | as body | `font-variant-numeric: tabular-nums`, right-aligned |
| Code, IDs | system monospace | 13px | Only where a person must copy it |

### Email reports

Gmail and Outlook do not load web fonts or CSS variables. Emails use inline hex values from this page and `Arial, Helvetica, sans-serif` throughout, with the eyebrow line letter-spaced to echo the site's nav. Header band: `--xb-navy` with white title and `--xb-on-navy-muted` eyebrow and period. Do not embed remote logo images in staff emails (many mail apps block remote images by default); use the text wordmark line.

## 7. Accessibility contrast check

WCAG 2.x ratios, computed 6 Dec 2026. AA needs 4.5:1 for body text and 3:1 for large text and UI boundaries.

| Pair (light) | Ratio | | Pair (dark) | Ratio |
|---|---|---|---|---|
| ink `#1c1d1d` on surface | 16.9 | | ink `#e8e8e1` on surface `#1e1c1b` | 13.8 |
| ink on page `#f6f4ee` | 15.4 | | ink on page `#141312` | 15.1 |
| muted `#6b6661` on surface | 5.7 | | muted `#a8a29a` on surface | 6.7 |
| muted on page | 5.2 | | accent text `#9fb4dd` on surface | 8.1 |
| white on navy `#0f1e3d` | 16.5 | | white on navy band | 16.5 |
| `#c9d2e3` on navy | 10.9 | | action text on action `#e8e8e1` | 15.1 |
| white on action `#393939` | 11.6 | | sale `#f08a7e` on surface | 7.0 |
| sale `#c0392b` on surface | 5.4 | | good `#7fc4a3` on surface | 8.4 |
| good `#1f513f` on surface / soft | 9.1 / 7.7 | | warn `#e6b35c` on surface | 8.9 |
| warn `#8a5300` on surface / soft | 6.3 / 5.6 | | crit `#f28b82` on surface | 7.1 |
| crit `#b3261e` on surface / soft | 6.5 / 5.4 | | line-strong `#6e6862` on surface (UI) | 3.1 |
| line-strong `#8c867d` on surface (UI) | 3.6 | | focus `#9fb4dd` on surface | 8.1 |
| **white on orange `#ff6600`** | **2.9 FAIL** | | | |

The site's sale tag and cart dot put white text on `#ff6600`, which fails AA for small text. In our frontends use orange only for dots and bars, or with `--xb-ink` text (5.8:1).

Also: visible focus ring (2px `--xb-focus`, 2px offset), touch targets at least 44px, `prefers-reduced-motion` respected, and every chart has a one-line text summary.

## 8. Checklist for builders

- [ ] Tokens block copied from section 6; no other hex values except chart series.
- [ ] Abel only for headings 18px and above; Open Sans elsewhere; tabular numbers.
- [ ] Buttons, inputs and tabs square; cards at most 10px radius.
- [ ] One navy band per screen at most; status colour always paired with a word.
- [ ] Copy passes section 3: sentence case, verb-first buttons, no "!" or emoji, S$ and day-first dates.
- [ ] Light and dark mode both checked; contrast pairs from section 7 not changed without rechecking.
- [ ] No customer, supplier, staff or pricing data in examples; fake data uses example.com.

## 9. Known inconsistencies on the site (for the website team, not this repo)

- The email signup offer writes a bare "$" while the rest of the site writes "S$".
- Brand case varies: "Shop montbell" on the home page, "Montbell" in most other copy.
- The product page option label is "Color" (Shopify default) while specs say "Colour".
- The older blog hub intro is looser and less precise than the newer guides.
- White text on `#ff6600` (sale tag, cart dot) is below AA contrast.
