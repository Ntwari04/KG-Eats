# One image for all four Kigali Eats sites; KE_SURFACE picks which site a container is. See docs/deploy.md.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv/kigali-eats

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alembic.ini run_supabase.py ./
COPY app ./app
COPY config ./config
COPY migrations ./migrations
COPY deploy/make_admin.py ./deploy/make_admin.py
# make_admin.py reuses run_supabase.py checks, and run_supabase.py imports helpers from run_demo.py
COPY run_demo.py ./

RUN useradd --system --uid 10001 --home /srv/kigali-eats kigali && chown -R kigali /srv/kigali-eats
USER kigali

EXPOSE 8000
# Behind Caddy on a private network: trust its X-Forwarded-Proto so cookies are Secure and HSTS is sent.
# The app's own ports are never published (see deploy/compose.yaml), so only Caddy can reach them.
CMD ["uvicorn", "--factory", "app.main:create", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]
