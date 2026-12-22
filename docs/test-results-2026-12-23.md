# Manual test run, 23 December 2026

Code at commit 554d3ce, on throwaway local copies with demo data and simulated payments. Full results per case: [test-results-2026-12-23.xlsx](test-results-2026-12-23.xlsx).

| Area | Cases | Pass | Fail | Blocked |
|---|---|---|---|---|
| Customer ordering | 229 | 228 | 1 | 0 |
| Account and More | 261 | 244 | 5 | 12 |
| Restaurant and courier | 312 | 284 | 1 | 27 |
| Admin and security | 484 | 473 | 5 | 6 |
| **All** | 1286 | 1229 | 12 | 45 |

## Bugs in the app (fixed after this run)

The results above are from before the fixes. The fixes are covered by `backend_lab/test_manual_run_fixes.py`; layouts were rechecked in a browser at 320 px.

| Case | Problem | Checked by |
|---|---|---|
| ACC-258 | A long address label with no spaces widens the card off a phone screen; Delete cannot be reached. | Test run, then reproduced in a browser |
| ADM-004 | A cancelled paid order disappears from the admin live list instead of showing as Cancelled. | Test run, then reproduced |
| RES-164 | The restaurant's Track courier page does not reload after delivery and says the location "has not arrived yet". | Test run, then confirmed in the code |
| ACC-252, ACC-253 | In French on a phone, the Personal info tab "Sécurité" is cut off. | Test run, then seen in a browser |
| ACC-209 | Minor: Back on the privacy page does not return to About us. | Test run; the fixed link is in the code |

## Test cases that were wrong (the app behaved safely)

- CUS-001: the phone field is on the sign-in page, not the welcome page.
- ACC-230: the design says the Cart button is not raised.
- ADM-037: "Platform keeps" already includes commission, so the four figures do not add to the total.
- SEC-090: the sample address and key are shorter than the minimum.
- SEC-109: a 10 MB photo gets a per-photo message.
- SEC-111: the refusal message differs.

## Blocked (45)

Android app and a real phone dialer (restaurant and courier), real push notifications, installing as an app, external maps and search, and a 24-hour wait.

## Passed, but worth a look

- The owner menu says turning a dish off hides it; customers still see it as Sold out.
- After 4 rejections a courier applicant cannot reapply for up to 30 days.
- The restaurant dashboard says "Placed" where the board says "New".
- At 360 px on the restaurant site, Sign out is partly off screen (the bar scrolls).
- The Rating and review text stays in English when French is chosen.

## How far to trust the passes

Four agents ran the cases with scripts and a headless browser; only the failures were reproduced again. Some preconditions were set directly in the test database, and some requests were posted without the page. Colours and animation were not judged on every screen.
