# Kigali Eats

Food delivery marketplace for Rwanda. Customers, restaurants and independent couriers (we employ none).
Anyone who passes KYC can deliver, including motorbike riders who keep doing their own transport work.

## Read first
- `docs/build-plan.md`: scope, stack, money rules with test vectors, API, phased tasks. This is the plan; follow it.
- `docs/design-system.md`: the design (indigo and lime, Plus Jakarta Sans). The tokens live in `app/web/static/style.css` `:root` and nowhere else.
- `design-mockups/`: the 32 older design boards (`.dc.html` source). Their colours and fonts are superseded by `docs/design-system.md`; `LivePrototype.dc.html` is still the behaviour reference.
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
- Design (indigo and lime, which replaced the orange UI kit in December 2026; see `docs/design-system.md`): Electric Indigo #5145E5 is the primary colour for buttons, links, the current tab and the focus ring; Fresh Lime #C6F36B is for highlights, promotions, online status and badges, always with ink #191927 on it, never as text on white; Soft Cloud #F8F8FC backgrounds; Midnight Ink #191927 for dark surfaces. Muted, error, success and warning colours are for icons and fills; small text uses their darker -ink shades. Plus Jakarta Sans for everything; compact glass surfaces (see the design doc); every button at least 44 px tall on touch screens (with a mouse, 38 to 42 px); hover only under `(hover: hover)`, motion only under `prefers-reduced-motion: no-preference`.

## Commands
- Run the tests: `python -m unittest discover -s backend_lab -v` (Python 3.10+). All 16 must pass before and after every change.

## Workflow
- One task at a time from `docs/build-plan.md`. Write the test first.
- Run the whole suite before saying a task is done. Describe the change in 2 or 3 lines.
- Ask before adding a dependency, changing the schema outside a migration, or touching pricing rules.
- Commit in small steps. The repo has no commits yet: make the first commit from the current state before changing anything.
