# Test run 0 (Phase 0, task 1)

Baseline run of the existing backend lab. No code was changed.

- Date: 2026-12-03
- Command: `python -m unittest discover -s backend_lab -v`
- Python: 3.14.7 (CLAUDE.md requires 3.10+)
- Result: **16 run, 16 passed, 0 failed, 0 errors, 0 skipped**
- Time: 0.053 s, exit code 0

## Results

| # | Test | Result |
|---|------|--------|
| 1 | test_assigned_driver_only | ok |
| 2 | test_cannot_skip_steps | ok |
| 3 | test_changed_retry_rejected | ok |
| 4 | test_client_price_rejected | ok |
| 5 | test_customer_cannot_accept | ok |
| 6 | test_failed_order_rolls_back | ok |
| 7 | test_full_flow_and_payment_separation | ok |
| 8 | test_idempotent_retry | ok |
| 9 | test_invalid_quantity_rejected | ok |
| 10 | test_mixed_restaurant_rejected | ok |
| 11 | test_other_customer_cannot_read | ok |
| 12 | test_other_owner_cannot_accept | ok |
| 13 | test_price_snapshot | ok |
| 14 | test_totals | ok |
| 15 | test_two_drivers_only_one_wins | ok |
| 16 | test_unavailable_item_rejected | ok |

All tests are in `test_service.OrderTests`.

## Failures

None.

## Notes

- `docs/build-plan.md` did not exist when this run was made. It was added afterwards from text pasted into the chat. The run did not depend on it.
- The repo still has no commits. CLAUDE.md asks for a first commit from the current state before any change.
- Test names still say `driver`. CLAUDE.md says the lab's `driver` role becomes `courier`.
