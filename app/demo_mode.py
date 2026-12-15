"""KE_SIMULATED_PAYMENTS: lets a started server run in demo mode.

Demo mode adds routes that mark a payment as paid with no money moving: the "Demo: approve the payment" button on
the pay page and an admin-only route that forces a payment outcome. It is for trying the app out, never for real
customers, so it is off unless someone asks for it, and a value that is not clearly yes or no stops the server
from starting rather than being guessed at.
"""
_ON = {'1', 'on', 'true', 'yes'}
_OFF = {'', '0', 'off', 'false', 'no'}


def enabled_from_env(env):
    """True or False from KE_SIMULATED_PAYMENTS (unset means False); ValueError for anything unclear."""
    value = (env.get('KE_SIMULATED_PAYMENTS') or '').strip().lower()
    if value in _ON:
        return True
    if value in _OFF:
        return False
    raise ValueError('KE_SIMULATED_PAYMENTS must be 1, on, true or yes to switch demo payments on, or 0, off, '
                     'false or no to keep them off')
