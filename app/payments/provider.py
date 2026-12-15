"""The payment provider interface, and a simulated provider.

Orders and payments only ever talk to a PaymentProvider. A real MTN or Airtel
provider drops in later by implementing charge(); nothing else changes.

Mobile money is asynchronous: charge() asks the provider to request payment
from the customer's phone and returns straight away with the provider's own
reference. The result (success, failure or timeout) arrives later and is
applied by app.payments.service.apply_outcome.

`reference` is our payment id. Providers must treat the same reference as the
same charge, so retrying a call after a network error never charges twice.
"""
import hashlib
import threading

from app.auth import normalize_phone


class ProviderError(Exception):
    """The provider refused or could not take the request."""


class PaymentProvider:
    name = 'abstract'

    def charge(self, payer_phone, amount_rwf, reference):
        """Request payment. Returns the provider's reference. Raises ProviderError."""
        raise NotImplementedError


class SimulatedProvider(PaymentProvider):
    """Stands in for mobile money. Takes no money and talks to no one.

    It only records the request; the outcome is forced separately (see the
    test-only admin route), so every payment path can be tested.
    """
    name = 'simulated'

    def __init__(self):
        self.charges = []
        self._lock = threading.Lock()

    def charge(self, payer_phone, amount_rwf, reference):
        try:
            normalize_phone(payer_phone)
        except ValueError as exc:
            raise ProviderError(f'Invalid payer number: {exc}') from exc
        if type(amount_rwf) is not int or amount_rwf <= 0:
            raise ProviderError('Amount must be a positive whole number of RWF')
        if not isinstance(reference, str) or not reference:
            raise ProviderError('A reference is required')
        with self._lock:
            self.charges.append((payer_phone, amount_rwf, reference))
        return 'SIM-' + hashlib.sha256(reference.encode()).hexdigest()[:12]
