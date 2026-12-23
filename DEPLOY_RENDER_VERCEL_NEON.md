# BankIntel — Render + Vercel + Neon DB Deployment Checklist

1. **Neon DB (Serverless PostgreSQL)**
   - Create a project on [Neon](https://neon.tech) (pick Singapore / closest region to India).
   - Copy the **pooled/direct connection string** (`postgresql://user:pass@ep-xxx.aws.neon.tech/neondb?sslmode=require`).
   - BankIntel automatically creates all tables on first boot via `app/db_adapter.py` (with `BIGINT` 64-bit paise columns and `sslmode=require`).

2. **Render (Backend API + OCR + AI Privacy Gateway)**
   - Push this repo to GitHub (`origin main`).
   - In [Render](https://render.com), click **New → Blueprint** and select this repository (`render.yaml` is already configured).
   - Fill in the required secrets:
     - `DATABASE_URL` = your Neon `postgresql://...?sslmode=require` string
     - `FIELD_ENCRYPTION_KEY` = random 64-char hex string (`python -c "import secrets; print(secrets.token_hex(32))"`)
     - `BOOTSTRAP_ADMIN_EMAIL` & `BOOTSTRAP_ADMIN_PASSWORD` (min 12 chars — creates your first admin safely, zero demo accounts seeded)
     - `WEB_ALLOWED_ORIGINS` = your Vercel production URL (e.g. `https://your-app.vercel.app`)
     - `ANTHROPIC_API_KEY` = your Anthropic Claude API key (optional; falls back deterministically if blank)
     - `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` (when enabling live payments)
   - Render auto-generates `LOCAL_SESSION_SECRET` and `SERVICE_HMAC_SECRET`.
   - Confirm `https://<your-render-service>.onrender.com/health` returns `{"status":"ok",...}`.

3. **Vercel (React Frontend SPA)**
   - In [Vercel](https://vercel.com), import the same GitHub repository.
   - Root `vercel.json` automatically runs `npm install`, `npm --workspace=apps/web run build`, serves `apps/web/dist`, and handles SPA rewrites + security headers.
   - Set environment variable:
     - `VITE_API_BASE_URL` = `https://<your-render-service>.onrender.com` (no trailing slash)
   - Deploy, then copy the live Vercel URL into Render's `WEB_ALLOWED_ORIGINS`.

> **Note:** On Render Starter/Free, ensure you keep `DB_DRIVER=postgres` + `DATABASE_URL` pointing to Neon DB so no data lives on Render's ephemeral disk.
