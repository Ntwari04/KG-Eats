"""A NUL character (0x00) in typed text.

Postgres cannot store it, so a form field or id that holds one made the database refuse the statement and the visitor
got a plain 500. It is bad input, not a fault: this handler turns that one database refusal into a 400 with plain words
(a branded page under /app, JSON elsewhere). Any other database error is not touched and still shows as a 500.
"""
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DataError

MESSAGE = 'Some of the text contains a character that cannot be saved. Remove it and try again.'


def is_nul_refusal(exc):
    return isinstance(exc, DataError) and 'NUL' in str(getattr(exc, 'orig', None) or exc)


def handler(request, exc):
    if not is_nul_refusal(exc):
        raise exc
    if request.url.path.startswith('/app'):
        return request.app.state.error_page(request, 400, MESSAGE)
    return JSONResponse(status_code=400, content={'detail': MESSAGE})
