# Kigali Eats

Food delivery marketplace for Rwanda. Customers, restaurants and independent couriers (we employ none).
Anyone who passes KYC can deliver, including motorbike riders who keep doing their own transport work.

## Read first
- `docs/build-plan.md`: scope, stack, money rules with test vectors, API, phased tasks. This is the plan; follow it.
- `design-mockups/`: the 32 design boards (`.dc.html` source). `StyleGuide.dc.html` holds colours, type and hover rules. `LivePrototype.dc.html` is the behaviour reference. The published copy is https://claude.ai/artifact/4pDQMTM8UeFcUBnzVKgKAS
- `backend_lab/`: the starting backend (Python, SQLite, 16 tests). Port it, do not rewrite it.
- `frontend/` is the old static preview. It is NOT the design. Do not extend it.

## Rules
- Money is whole RWF integers. Percentages are basis points. Never use floats for money.
- All rates (commission, delivery fee, courier pay) come from config, never hard-coded.
- The server calculates every price. The front end only displays server numbers.
- Order states: placed, accepted, preparing, ready, picked_up, delivered (plus cancelled). Payment status is a separate field.
- Every order-creating call needs an Idempotency-Key.
- A courier claim is one atomic conditional update. Exactly one courier wins.
- Payments go through PaymentProvider. Use the simulated provider until told otherwise.
- The lab's role `driver` becomes `courier`. Rename it in schema, service and tests together.
- Design (the food-delivery UI-kit palette, which replaced the old dark green): white, ink #171717 for buttons, chips and links, orange #F4511E as the accent on icons, prices, the current tab and the focus ring, never as small text (about 3.6:1 on white); errors #9A3B1F only; Bricolage Grotesque for headings, Inter for text; every button at least 44 px tall; hover, focus and disabled states as in the style guide.

## Commands
- Run the tests: `python -m unittest discover -s backend_lab -v` (Python 3.10+). All 16 must pass before and after every change.

## Workflow
- One task at a time from `docs/build-plan.md`. Write the test first.
- Run the whole suite before saying a task is done. Describe the change in 2 or 3 lines.
- Ask before adding a dependency, changing the schema outside a migration, or touching pricing rules.
- Commit in small steps. The repo has no commits yet: make the first commit from the current state before changing anything.
