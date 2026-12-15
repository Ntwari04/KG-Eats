"""Server-rendered web screens (Jinja2), mobile first. Mounted under /app by app.api.create_app.

Pages call the same service functions as the JSON API, in process. They show server
numbers only: nothing here calculates a price, fee, distance or total.
"""
