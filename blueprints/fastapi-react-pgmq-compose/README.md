# Blueprint: FastAPI + React/Vite + PostgreSQL (`pgmq`) + Caddy + GCP KMS

Golden-path single-VM pilot stack managed by **Havcon** Software Factory rules.

## Stack
- **Reverse Proxy:** Caddy (single HTTPS origin: `/api/*` -> FastAPI, `/*` -> static Vite build)
- **API:** Python 3.12, FastAPI, Pydantic v2, SQLAlchemy 2.0, `psycopg`, Alembic
- **Durable Jobs:** PostgreSQL + `pgmq` (separate `worker` and `scheduler` containers; zero Redis)
- **Database & Auth:** Supabase managed PostgreSQL + JWT auth
- **Key Protection:** Google Cloud Secret Manager + GCP KMS envelope encryption
- **Web:** React + TypeScript + Vite + Tailwind static bundle
