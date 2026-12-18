# Kigali Eats design system

Indigo and lime, set in December 2026. It replaced the orange UI kit used before that. Every colour, radius, shadow and font is a token in the `:root` block of `app/web/static/style.css`, and nowhere else: templates and rules use `var(--token)`. `backend_lab/test_web.py` (`DesignRuleTests`) enforces the rules below, so a change that breaks one fails the suite.

## Colour

| Token | Hex | Use |
|---|---|---|
| `--indigo` | #5145E5 | Primary: buttons, links, the current tab, the focus ring, charts |
| `--lime` | #C6F36B | Highlights: promotions, online status, badges, the raised cart badge, money stats on dark cards |
| `--cloud` | #F8F8FC | Page background |
| `--ink` | #191927 | Text, dark heroes, sidebars, the courier bar |
| `--white` | #FFFFFF | Cards and surfaces |
| `--success` | #16A36A | Icons, dots and fills only |
| `--warning` | #F3A712 | Icons, dots and fills only |
| `--error` | #E05252 | Icons, dots and fills only |
| `--muted` | #77778A | Icons and placeholders only |
| `--border` | #E8E8F0 | Hairlines and input borders |

Shades for text and states: `--indigo-strong` #4338CA (hover), `--indigo-soft` #EEEDFD (selected fills), `--indigo-on-dark` #A59FF5 (indigo text on ink), `--indigo-deep` #2E2580 (hero gradient), `--lime-strong` #B5E655 (lime hover), `--ink-2` #24243A (raised dark surfaces), `--muted-ink` #6A6A7E (small grey text), `--on-dark-muted` #A9A9BD (grey text on ink), and `--success-ink`, `--warning-ink`, `--error-ink` with their `-soft` fills for status pills and messages.

### Contrast rules (WCAG AA, 4.5:1 for body text)

| Pair | Ratio |
|---|---|
| White on indigo (buttons) | 6.3:1 |
| Indigo on cloud (links) | 6.0:1 |
| Ink on lime (badges, lime buttons) | 13.6:1 |
| Ink on white | 17.4:1 |
| `--muted-ink` on white / cloud | 5.3:1 / 5.0:1 |
| `--error-ink` on white | 5.1:1 |
| `--success-ink` on white | 5.4:1 |
| `--warning-ink` on `--warning-soft` | 5.4:1 |
| `--on-dark-muted` on ink | 7.5:1 |

The rules that follow from these numbers:

- Lime is 1.3:1 on white, so it never carries text on a light surface. On lime, text is ink, never white.
- `--muted` is 4.4:1 on white, just under AA, so small text uses `--muted-ink`. The same goes for error, success and warning: the brand hex is for icons and dots, the `-ink` shade for words.
- Indigo is 2.75:1 on ink, so on dark surfaces (`.on-dark`) the focus ring is lime.
- Error colours appear only on error, destructive and cancel rules.

## Type

Plus Jakarta Sans for everything, served by the app from `app/web/static/fonts/`: latin and latin-ext subsets, weights 400 to 800, with only the latin file preloaded. Body text is 16 px on a 1.5 line height. Headings are weight 800 with slightly tight tracking. Numbers in tables and stats use tabular figures.

## Shape and depth

- Radii: `--r-sm` 12, `--r-md` 16, `--r-lg` 20 (every card), `--r-xl` 28 (heroes and sheets), `--r-pill` (buttons, chips, pills).
- Shadows: `--shadow-1` on cards, `--shadow-2` on floating things (nav, menus), `--shadow-indigo` under primary buttons.
- One gradient, `--hero`: ink to deep indigo to indigo, with a faint lime glow. It is used for dark heroes only.

## Components

- **Buttons**: `.btn` is an indigo pill, at least 48 px tall. The variants are `.btn-lime` (the main action on a screen: place order, picked up, delivered), `.btn-secondary`, `.btn-dark`, `.btn-light` and `.btn-destructive`. `.btn-pill` is 56 px tall, `.btn-small` 44 px. `.btn-add` and `.btn-step` are 44 px circles.
- **Status pills**: `.pill-placed` (warning), `.pill-live` (indigo), `.pill-delivered` (success), `.pill-cancelled` (error) and `.pill-quiet`. Each pairs a soft fill with a readable ink and always has a text label. The macro is `status_pill` in `_ui.html`.
- **Icons**: line icons from `_icons.html` (`icon(name)`), drawn with `currentColor`, so they take the link's colour. They are decorative (`aria-hidden`) and always sit beside a text label or an `aria-label`.
- **Charts**: drawn on the server as SVG by `app/web/charts.py` and the `_charts.html` macros. They are built only from real data. Each has an `aria-label` summary and an empty state when there is no data.
- **States**: every list has an empty state (`.empty`), `.skeleton` gives a shimmer while loading, errors use `.error` with `role="alert"`, and a submitting button shows `aria-busy` and ignores a second tap.

## Navigation

- **Customer (phone)**: a floating, frosted bottom bar with Home, Dishes, a raised indigo Cart in the middle, Orders and More. A lime badge counts the items in the cart. Orders shows a dot while an order is live, with a visually hidden "n active" for screen readers. The bar respects the safe area.
- **Courier (phone)**: a dark bar with Deliveries, Earnings and Profile. The current tab is an indigo pill. Deliveries carries an online or offline dot on the other tabs. The online switch is in the header of the Deliveries page.
- **Restaurant and admin (desk)**: a dark sidebar with grouped links, lime badges for new orders, alerts and couriers waiting, and tooltips when collapsed. `shell.js` collapses it to an icon rail and keeps that choice in `localStorage` (`ke-sidebar`). Below 1024 px it is an icon rail; below 640 px it becomes a top bar.

## Interaction and motion

- Hover styles live only under `@media (hover: hover)`, so a tap never leaves a stuck hover.
- Transforms and animations (entrance rise, shimmer, chart draw, live pulse) live only under `prefers-reduced-motion: no-preference`. They last 150 to 350 ms on `--ease`.
- Every control is at least 44 px tall. Disabled controls drop to 45% opacity and get `cursor: not-allowed`.
