# UI themes and design tokens (Iteration 2)

All colors, type sizes and radii are CSS variables in `app/design.css`. A theme is one `html[data-theme="..."]` block that only redefines tokens.

- **evergreen** (default, warm): ivory surfaces, deep evergreen accent and focal card, terracotta for strength.
- **slate** (cool): cool-white surfaces, deep navy text, teal accent, violet for strength.
- **night** (dark): charcoal surfaces, mint accent, coral for strength. The older SVG charts keep a light panel in this theme.

Compare: use the Theme menu in the top bar, or open any page with `?theme=evergreen`, `?theme=slate` or `?theme=night`. The choice is a cookie (`cc-theme`) read by `app/layout.js`.
To drop the switcher: delete `app/ThemeSwitcher.js`, its use in `app/SiteNav.js`, the cookie read in `app/layout.js`, and the unwanted theme blocks.

Meaning of color: run = `--run`, strength = `--strength`, evidence and good = `--accent`, Garmin as a source = `--info`, estimated = `--est` (cool gray-blue), caution or genuinely uncounted = `--caution` (amber).
Nutrition certainty wording (`lib/nutritionView.js` `certainty`) is presentation only: stored statuses are untouched and shown under "Stored status" in each meal's details.

## Iteration 3: Night is the default

- **Default.** With no saved `cc-theme` cookie the app renders Night. A saved choice (switcher or `?theme=`) always wins. System light/dark is deliberately not consulted. Evergreen and Slate remain available in the switcher.
- **Depth.** Night steps surfaces (`--bg` < `--surface` < `--surface-2`) and separates them with borders, no gradients or glow. Muted text (`--ink-3`) is about 7:1 on `--surface`.
- **Charts follow the theme.** `app/chartKit.js` `VIZ` values are CSS variables (`--run`, `--hr`, `--recovery`, `--grid`, ...), so every chart is Night-native. No `filter: invert()`. Tooltips use `--surface-2`.
- **Meaning of color.** Run = `--run`, strength = `--strength`, recovery = `--recovery` (calm cyan), heart rate = `--hr`, Garmin source = `--info`, estimated = `--est`, amber `--caution` only for real caution. Critical states also carry text, never color alone.
- **Mobile nav.** Under 760px the links collapse behind a Menu button (44px targets).

## Where things live

- `/activities`: browser (month groups, URL filters `type`, `place`, `link`, `from`, `to`, `min`, `max`, `limit`), table behind a disclosure. `lib/activityView.js` (pure formatting and filters), `lib/activities.js` (read-only queries).
- `/activities/[id]`: identity and key numbers, distance-source note when `garmin_adjusted`, HR/pace timeline from recorded samples with lap marks, planned/recorded/reported, notes, laps and technical details behind disclosures.
- `/trends`: mileage, aerobic efficiency (exploratory), recovery vs own baseline and Garmin's HRV range, consistency. `lib/trendMath.js` (pure, tested in `tests/test_trends_math.py`), `lib/trends.js` (read-only queries).
