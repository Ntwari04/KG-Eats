# Kigali Eats — development guide and code

Prepared for Brian Tuyishimire • 11 November 2026

Kigali Eats is a proposed food-ordering marketplace for Rwanda. Multiple restaurants list food, customers place orders, and delivery drivers collect and deliver meals. The business earns restaurant commissions and customer delivery fees.

This package contains two **separate** working learning pieces:

1. `frontend/`: the actual HTML, CSS, and JavaScript from your Kigali Eats preview. It runs in a browser using sample restaurants and browser-local orders.
2. `backend_lab/`: a new Python and SQLite business-logic example, with 16 automated tests. It demonstrates server-side pricing, permissions, order history, duplicate-request handling, and exclusive driver assignment.

**These pieces are not connected.** The backend lab is not deployed, exposes no HTTP API, and has no real authentication or payment integration. It is a learning foundation, not a completed commercial service. Your existing preview was not changed by this package.

## 1. Run the code

Extract this ZIP on a computer. Open a terminal in `Kigali_Eats_Developer_Package`.

### Website preview

With Python 3 installed:

```bash
python3 -m http.server 8000 --bind 127.0.0.1 --directory frontend
```

Open `http://127.0.0.1:8000` in your browser. On Windows, use `py` instead of `python3` if that is your installed Python command. Press Ctrl+C in the terminal to stop the server. This command serves static files for local development only.

Try this sequence:

1. Open a restaurant menu and add food.
2. Open Your basket, enter a fictional address, and place a sample order.
3. Select Restaurant, then Accept order, Start preparing, and Mark ready.
4. Select Driver, then Accept delivery, Confirm pickup, and Confirm delivered.
5. Select Admin to inspect the example revenue.

The role tabs are demonstration controls, not separate authenticated accounts.

### Backend lab

There are no third-party Python dependencies. Use Python 3.10 or newer.

```bash
python3 backend_lab/demo.py
python3 -m unittest discover -s backend_lab -v
```

The demo creates an in-memory database, processes one fictional order, prints the stages, and closes the database. It does not contact any payment provider or modify the website.

## 2. The product, in plain words

A customer chooses meals from one restaurant per basket. The platform calculates the bill, records payment progress, and sends the order to that restaurant. The restaurant accepts or rejects it, prepares the food, and marks it ready. A driver accepts the delivery, collects the food, and confirms arrival. The customer sees updates throughout.

Start with a defined Kigali service area. A small operating area makes delivery pricing, driver availability, restaurant support, and delivery estimates easier to manage. Expansion to other areas should follow actual delivery performance.

The example uses 15% commission and 1,500 RWF delivery. These are placeholders, not your approved business rates, provider charges, or statements about Rwanda's market prices. Restaurant agreements, driver compensation, taxes, payment fees, and refund rules still need decisions.

## 3. Four experiences connected to one system

| Experience | Main screens | Core responsibilities |
|---|---|---|
| Customer | Restaurants, menu, basket, checkout, tracking, order history | Buy food, give delivery instructions, see order progress, request support |
| Restaurant | Incoming orders, preparation queue, menu editor, availability, statements | Accept orders, prepare meals, maintain accurate menus |
| Driver | Available jobs, assigned delivery, directions, delivery confirmation, earnings | Collect and deliver orders, report problems |
| Admin | Operations board, restaurant management, driver management, payments, support | Manage the business and investigate exceptions |

The important idea is that these experiences share authoritative data. Four independent apps with separate order lists would not be sufficient.

### Suggested production topology

```mermaid
flowchart TD
    C[Customer app] --> API[Authenticated API]
    R[Restaurant dashboard] --> API
    D[Driver app] --> API
    A[Admin dashboard] --> API
    API --> DB[Order database]
    API --> Q[Background jobs]
    Q --> P[Payment provider]
    Q --> N[Notifications]
    P --> W[Verified payment events]
    W --> DB
```

The API checks permissions and business rules. The database stores committed records. Background jobs handle work that can fail or take time, such as notifications and payment reconciliation. Maps and location services are a separate integration used by the apps and backend as appropriate.

## 4. What exists and what is still needed

| Capability | Website in this package | Backend lab | Production work remaining |
|---|---|---|---|
| Menus and restaurant browsing | Sample menus, search, category filters | Sample database records | Restaurant onboarding and menu editor |
| Basket | Add/remove items, one restaurant | Validates item ownership and quantities | Connect checkout to API |
| Pricing | Calculated in the browser | Recalculated from stored menu prices | Delivery quotes, offers, tax policy |
| Orders | Browser-local records | SQLite records and events | Authenticated HTTP endpoints and shared deployment |
| User access | Anyone in demo can switch roles | Role checks against seeded users | Real login, session verification, account lifecycle |
| Delivery | Simulated assignment and status | Exclusive assignment and role checks | Dispatch policy, GPS, navigation, proof of delivery |
| Payment | Payment preference only | Separate unpaid status | Provider onboarding, collection, verification, refunds |
| Revenue | Illustrative dashboard | Commission snapshot | Reconciliation, ledgers, driver and restaurant payouts |
| Reliability | Basic demo | Transactions and tests | Monitoring, backup recovery, queues, retries, load testing |

Do not accept real orders merely because the preview is online. The website currently saves orders to one browser's storage; a restaurant on another device will not receive them.

## 5. Understanding the frontend files

`index.html` defines the page structure: header, role navigation, main content area, basket panel, notification message, and footer. `style.css` controls colour, spacing, cards, typography, and responsive layout. `app.js` owns menu data, state, rendering, basket calculations, and the demo order workflow.

The complete files are included, not screenshots or pseudocode. Their compact formatting reflects the original preview implementation.

### Application state

```javascript
let cart = [];
let selected = null;
let view = 'customer';
let category = 'All';
let query = '';
```

`cart` contains item references and quantities. `selected` identifies the opened restaurant. `view` controls which demonstration screen is shown. `category` and `query` filter the restaurant list.

The prototype has a hardcoded `restaurants` array. Each restaurant has a name, category, area, illustration, estimated time, and menu. In a production app this information comes from the backend and can be edited by authorized restaurant staff.

### Important functions

| Function | Purpose |
|---|---|
| `render()` | Refreshes the selected role screen and basket count |
| `customer()` | Shows the restaurant list or a restaurant's menu |
| `cards()` | Applies search/category filters and renders restaurant cards |
| `add(r, i)` | Adds an item; blocks mixing restaurants in one basket |
| `basket()` | Displays quantities, totals, address and demo checkout |
| `orderHTML()` | Generates an order card and role-specific demo buttons |
| `dashboard()` | Shows restaurant, driver, or admin information |
| `advance()` | Moves a demonstration order to its next stage |
| `assign()` | Marks a demonstration driver assigned |
| `cancel()` | Marks a demo order cancelled |
| `save()` | Writes orders to localStorage |
| `esc()` | Escapes text before inserting certain values into HTML |

### Browser storage

The key is still `katu-orders` internally, preserving sample orders after the visible rename to Kigali Eats. It is an implementation name, not visible branding.

```javascript
localStorage.setItem('katu-orders', JSON.stringify(orders));
```

localStorage persists data for a website origin across browser sessions. It is not a shared server database. It is appropriate here for demo convenience, but not for authoritative orders or secure sessions. See MDN reference [1].

### Production frontend changes

Replace local order creation with an API request. Use stable restaurant and item IDs, not array positions. Fetch the customer's own orders from the server. Show loading states, unavailable meals, network errors and safe retries. Escape all untrusted content; restaurant-entered menu descriptions must not become executable HTML. Use accessible dialog behaviour for the basket, keyboard focus management, and screen-reader announcements.

## 6. Database design

A relational database connects entities through identifiers. An order references a customer and restaurant, has multiple order items, and may have an assigned driver.

The runnable schema in `backend_lab/schema.sql` includes:

| Table | Why it exists |
|---|---|
| `users` | Seeded identities and roles for the lab |
| `restaurants` | Restaurant owner and commission rate |
| `menu_items` | Prices, names, restaurant ownership and availability |
| `orders` | Customer, address, totals, delivery assignment and states |
| `order_items` | Quantity plus a snapshot of the name and price at purchase |
| `order_events` | History of who changed the order and what happened |

A snapshot matters. If rice costs 4,500 RWF today and 5,000 RWF tomorrow, yesterday's receipt must still show 4,500 RWF.

A fuller system also needs restaurant staff memberships, opening hours, delivery zones, payment attempts, provider events, refunds, driver locations, support cases, notification jobs, financial ledger entries and payout batches. One restaurant owner and one user role per account are simplifications in the lab. Real businesses may have several staff members and users with several roles.

Example schema pattern:

```sql
CREATE TABLE order_items (
  order_id TEXT NOT NULL REFERENCES orders(id),
  item_id TEXT NOT NULL REFERENCES menu_items(id),
  name_snapshot TEXT NOT NULL,
  unit_price_rwf INTEGER NOT NULL CHECK(unit_price_rwf >= 0),
  quantity INTEGER NOT NULL CHECK(quantity BETWEEN 1 AND 20),
  PRIMARY KEY(order_id, item_id)
);
```

The lab uses SQLite to make local learning simple. This is not a claim that it is the only database choice for the commercial product. The Python/SQLite code does not run directly in the current static Sites deployment; deploying a real backend requires a suitable runtime or a rewritten service for the chosen hosting environment.

## 7. Prices, commissions and earnings

Store amounts as integer RWF values for this product's whole-franc pricing policy. Do not let the browser dictate the payable total. The server should read current menu prices and calculate the quote itself.

For a simple order:

```text
Food subtotal = sum(unit price × quantity)
Customer total = food subtotal + delivery fee
Restaurant commission = rounded(food subtotal × commission rate)
Restaurant amount before other adjustments = food subtotal − commission
Platform gross revenue = commission + delivery fee
```

Example only:

| Component | Amount |
|---|---:|
| Food subtotal | 10,000 RWF |
| Delivery charged to customer | 1,500 RWF |
| Customer total | 11,500 RWF |
| Restaurant commission at 15% | 1,500 RWF |
| Restaurant amount before other adjustments | 8,500 RWF |
| Platform gross revenue | 3,000 RWF |

The 3,000 RWF is not profit. Driver compensation, payment fees, promotions, refunds, operating expenses and applicable taxes still affect the result. Receiving the entire customer payment also does not mean the entire payment is platform revenue; part belongs to the restaurant and potentially other parties.

The lab stores commission in basis points: 1,500 basis points = 15%. For non-negative amounts it rounds half upward using integers:

```python
commission = (subtotal * commission_bps + 5000) // 10000
```

Define your commission base and rounding rule in the business agreement, especially when discounts, taxes or refunds are introduced.

## 8. Order creation, with code

Call the lab like this:

```python
order = create_order(
    db,
    actor_id='customer-1',
    restaurant_id='r1',
    items=[{'item_id': 'm1', 'quantity': 2}],
    address='Demo address near Kimironko market',
    key='checkout-attempt-0001',
)
```

The function checks that the actor is a customer, validates the address and quantities, rejects duplicate item IDs, confirms that all meals belong to the selected restaurant, and checks availability. It reads prices from `menu_items`, snapshots them, calculates the totals and inserts an order and its event in one transaction.

An idempotency key identifies one intended checkout. If a phone loses its connection after submitting, retrying the same request with the same key returns the same order instead of creating another. If the same key is reused with a different basket or address, the lab rejects it. The key is scoped to the customer by a unique database constraint.

The lab has no quote screen or quote expiry. A commercial checkout should return a server-generated quote first. If a price changes before confirmation, show the updated price and ask the customer to accept it; do not silently charge a changed total.

## 9. Order states and permissions

The normal progression is placed, accepted, preparing, ready, picked_up, delivered.

| From | To | Who can make the change |
|---|---|---|
| placed | accepted | Owner/staff of the ordered restaurant |
| accepted | preparing | Owner/staff of the ordered restaurant |
| preparing | ready | Owner/staff of the ordered restaurant |
| ready | picked_up | Driver assigned to that order |
| picked_up | delivered | Driver assigned to that order |

The `transition()` function enforces both the allowed pair of states and the actor's relationship to the order. A restaurant owner cannot change another restaurant's order, and a driver cannot complete another driver's delivery.

The backend lab intentionally does not implement cancellation or refunds, although `cancelled` is reserved in its schema and the frontend demo has a cancellation button. Production cancellation needs rules for timing, food preparation, driver involvement, collected funds and support decisions. It should record a reason and coordinate any refund separately.

`actor_id` in this lab is passed directly by test/demo code. **This is not authentication.** A future API must derive it from a verified session, never from a client-provided role or customer ID. Hiding buttons is not an authorization control.

## 10. Preventing two drivers from claiming one order

This is a concurrency problem: two drivers can tap Accept at nearly the same time. A read followed by an unguarded write can assign both incorrectly.

The lab performs a conditional update inside a write transaction:

```sql
UPDATE orders
SET driver_id = ?
WHERE id = ?
  AND status = 'ready'
  AND driver_id IS NULL;
```

The first successful claim changes one row. The next claim changes zero rows and is rejected. The included test opens independent connections from two threads and checks that exactly one wins.

SQLite's `BEGIN IMMEDIATE` obtains write access at the beginning of the transaction. Another writer may wait or receive `SQLITE_BUSY`; production code needs a bounded retry/error strategy. See SQLite reference [2]. This lab has a five-second connection timeout and no API-level retry policy.

A production dispatch system also needs driver eligibility, online status, service area, current workload, assignment expiry and reassignment. Browsable available-job summaries should not reveal complete customer addresses to every driver; disclose only what is needed before assignment.

## 11. Proposed API contract — not implemented yet

An API is a set of server endpoints the apps call. The following is a proposed contract for the next implementation stage, not a list of endpoints currently available in the preview.

| Method/path | Authorized caller | Purpose |
|---|---|---|
| GET /api/restaurants | Visitor/customer | List available restaurants |
| GET /api/restaurants/{id}/menu | Visitor/customer | Retrieve menu and availability |
| POST /api/quotes | Customer | Calculate a current server-side quote |
| POST /api/orders | Customer | Confirm a quote and create an order |
| GET /api/orders/{id} | Customer, owning restaurant, assigned driver, admin as appropriate | Read role-filtered order information |
| POST /api/orders/{id}/transitions | Owning restaurant or assigned driver | Request an allowed state change |
| POST /api/deliveries/{id}/claim | Eligible driver | Claim an available delivery |
| POST /api/orders/{id}/payment-attempts | Order's customer | Begin payment collection |
| POST /api/payment-events/{provider} | Verified provider event path | Receive payment notifications |
| POST /api/refunds | Authorized support/admin | Request a controlled refund |

Illustrative browser request after that API is built:

```javascript
const response = await fetch('/api/orders', {
  method: 'POST',
  credentials: 'same-origin',
  headers: {
    'Content-Type': 'application/json',
    'Idempotency-Key': checkoutAttemptId,
    'X-CSRF-Token': csrfToken,
  },
  body: JSON.stringify({ quoteId, deliveryAddressId }),
});
if (!response.ok) {
  throw new Error('The order could not be confirmed. Please review and retry.');
}
const order = await response.json();
```

`checkoutAttemptId`, `csrfToken`, `quoteId` and `deliveryAddressId` must be supplied by the implemented checkout/session system. This snippet cannot be pasted into the existing demo and expected to work. Retain the same idempotency key when retrying the same checkout. Use a new key only for a new intended order.

## 12. Mobile-money payment integration

The current payment selector records a preference. Selecting Mobile money does not collect funds or verify payment.

For a provider such as MTN MoMo, the general design is: create a payment attempt on your server, request collection using server-held credentials, record the provider reference, show Pending to the customer, and confirm the outcome through the provider's supported verification mechanism. MTN documents RequestToPay as asynchronous; an accepted request is not itself confirmation that payment succeeded. See reference [3].

A production integration must follow the selected provider's current onboarding, environment, authentication, callback and transaction-status documentation. Confirm Rwanda merchant availability, settlement arrangements and fees directly with the provider. This package does not establish an account or provide live payment credentials.

Keep payment state separate from delivery state:

- Order: placed, accepted, preparing, ready, picked_up, delivered, cancelled.
- Payment: unpaid, pending, paid, failed, refund_pending, refunded.

A delivered cash order may still require cash reconciliation. A cancelled order can still have a pending refund. One status field cannot safely represent both.

Treat callbacks as input to verify, not a browser message to trust. Use the provider's supported authenticity controls and server-side transaction checks; reconcile reference, amount, currency and final result. Deduplicate provider events, reject mismatches, handle delayed/out-of-order events, and periodically reconcile pending attempts when callbacks are missing. Do not assume every provider uses the same signature mechanism.

Never collect a customer's mobile-money PIN in Kigali Eats. Keep provider secrets on the server. Do not mark an order paid just because the frontend navigated to a success screen. Payment integration, refunds and reconciliation are deliberately absent from the runnable lab.

## 13. Maps, addresses and notifications

For Kigali, design address collection around a map pin plus a useful written landmark, neighbourhood, building details and a contact number. Validate delivery-zone eligibility before quoting. Do not rely solely on free-text addresses or assume that straight-line distance represents the driving route.

A driver experience needs permission-based location updates while working. The server should accept location updates only from the assigned, authorized driver; the customer should see only their own active delivery. Limit precision, visibility and retention to the operational need. Stale locations must be labelled rather than shown as live.

For notifications, record an order event first and queue the notification for retry. A failed notification should not erase a valid order. An outbox record written in the same database transaction as the order change helps avoid the gap where an order is committed but its notification job is lost. Delivery channels may include in-app updates, push notifications and SMS, depending on your provider choices.

## 14. Accounts and access

Use an established authentication system with verified sessions rather than designing password handling from scratch. Customers, restaurant staff, drivers and administrators need different permissions. Administrator and payout-related operations need stronger access controls and audit history.

For each order operation, check authentication, account status, role, ownership or assignment, and the requested transition. Read endpoints need authorization too; otherwise another customer could obtain an order merely by changing its identifier.

Production work includes session expiry, secure cookie configuration, CSRF protection where applicable, login rate limits, account recovery, server-side validation, restrictive cross-origin policy, secret handling and appropriate logging. Remove personal and payment information from error logs. These are concrete requirements for the proposed paid service, not features already delivered by this package.

## 15. Operating the business

Technology needs operational rules behind it:

- Restaurant onboarding: owner verification, menu approval, opening hours, commission agreement and settlement details.
- Driver onboarding: eligibility checks, service zones, compensation policy, availability and delivery procedures.
- Support: unavailable meals, wrong addresses, missing items, customer unreachable, restaurant delays and driver breakdowns.
- Finance: distinguish money collected from revenue, record liabilities to partners, reconcile collections and issue traceable payouts.
- Launch area: define which neighbourhoods are served, operating hours and who responds when delivery fails.

Obtain current local advice on business registration, taxes, food-delivery obligations, privacy and partner agreements before commercial launch. This is an engineering guide and does not state legal requirements or rates.

## 16. Testing and verification

The backend lab passed 16 tests when this package was created:

1. Correct subtotal, total and commission.
2. Identical checkout retry returns the same order.
3. Changed request with reused idempotency key is rejected.
4. Menu items from a different restaurant are rejected.
5. Invalid quantities are rejected, including booleans and fractional quantities.
6. Client-supplied item price is rejected.
7. Unavailable food is rejected.
8. Another customer cannot read the order.
9. Another restaurant owner cannot accept the order.
10. The customer cannot accept the restaurant's order.
11. Order states cannot skip required steps.
12. Historical prices remain unchanged after a menu price change.
13. Only the assigned driver can progress delivery.
14. Delivery completion does not falsely mark payment paid.
15. Failed creation leaves no partial order.
16. Two competing driver claims produce one winner.

These tests check the local example, not a deployed production system. The original browser preview's happy path was tested through checkout, preparation, driver assignment and delivery. This package adds no new browser integration.

Before launch also test mobile layouts and accessibility, weak connectivity and retries, provider sandbox outcomes, duplicate callbacks, delayed refunds, cash reconciliation, staff isolation, notification retries, backup restoration and expected simultaneous usage.

## 17. Build sequence and completion criteria

| Stage | Deliverable | Ready when |
|---|---|---|
| 1. Product decisions | Agreed launch area, rates, driver model, support policies | Business rules are written and approved |
| 2. Accounts and data | Real identity, shared database, restaurant/staff records | Users can access only their authorized data |
| 3. Ordering | Menus, server quotes, checkout API, restaurant workflow | Orders persist across devices without duplicate checkout |
| 4. Delivery | Driver eligibility, assignment, status and location | Only one driver owns a job and updates reach the customer |
| 5. Payments | Provider sandbox integration, verification, refunds and reconciliation | Success/failure/retry cases reconcile accurately |
| 6. Operations | Admin controls, audit logs, settlements, support | Exceptions can be resolved with a traceable history |
| 7. Pilot | Limited restaurant/driver/customer group | Complete deliveries and exception cases succeed reliably |
| 8. Release | Public web access and/or native mobile distribution | Monitoring, recovery, support and release checks are complete |

No fixed cost or delivery date is asserted here. Those depend on the chosen platforms, team, integrations, feature scope and operational requirements. A web app and separately distributed Android/iPhone apps are different release deliverables; the supplied frontend is a website.

## 18. Next coding task

The most useful next technical step is to choose the production backend environment and implement real authentication plus the order API. Then replace browser-local orders with authenticated requests, using the rules in this lab as a reference. Payment integration should follow the provider's current approved onboarding and sandbox testing path.

## References

These references support specific platform behaviour, not a claim that this implementation is production-ready. Accessed 11 November 2026.

[1] MDN, Web Storage API: https://developer.mozilla.org/en-US/docs/Web/API/Web_Storage_API

[2] SQLite, Transactions: https://www.sqlite.org/lang_transaction.html

[3] MTN MoMo developer documentation, RequestToPay and asynchronous callback behaviour: https://momodeveloper.mtn.co.rw/content/html_widgets/y6m1i.html

## File index

- `START_HERE.md` — this full guide.
- `frontend/index.html` — page structure and branding.
- `frontend/style.css` — responsive visual styling.
- `frontend/app.js` — complete current browser demo behaviour.
- `backend_lab/schema.sql` — educational database schema.
- `backend_lab/service.py` — pricing, orders, access checks and transitions.
- `backend_lab/demo.py` — runnable fictional order walkthrough.
- `backend_lab/test_service.py` — 16 business-rule and concurrency tests.
