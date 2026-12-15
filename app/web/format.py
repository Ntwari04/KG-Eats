"""Display formatting only. Takes server numbers and turns them into text; never calculates money."""


def rwf(value):
    """11900 -> '11,900 RWF'."""
    if type(value) is not int:
        raise ValueError(f'Amount must be a whole number of RWF, got {value!r}')
    return f'{value:,} RWF'


def km(metres):
    """1250 -> '1.2 km' (one decimal, cut not rounded, as the boards show it)."""
    if type(metres) is not int or metres < 0:
        raise ValueError(f'Distance must be whole metres, 0 or more, got {metres!r}')
    return f'{metres // 1000}.{metres % 1000 // 100} km'


def phone(value):
    """'+250788123456' -> '+250 788 123 456'. Anything else is shown as it is."""
    if isinstance(value, str) and len(value) == 13 and value.startswith('+250'):
        return f'{value[:4]} {value[4:7]} {value[7:10]} {value[10:]}'
    return value or ''


def percent(bps):
    """1500 -> '15%', 1050 -> '10.5%'. Basis points in, text out."""
    if type(bps) is not int or bps < 0:
        raise ValueError(f'Rate must be whole basis points, 0 or more, got {bps!r}')
    whole, part = divmod(bps, 100)
    return f'{whole}%' if not part else f'{whole}.{part:02d}'.rstrip('0') + '%'
