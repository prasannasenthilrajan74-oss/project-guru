# Local testing

The local workspace runs the web UI on Vite and the processing/customer API on FastAPI. No AWS account, database server, or payment provider is needed.

## Start the services

Run these in two terminals from the project root:

```powershell
npm.cmd run dev:engine
npm.cmd run dev:web
```

Open <http://127.0.0.1:5173>. The engine API and interactive API reference are at <http://127.0.0.1:8001> and <http://127.0.0.1:8001/docs>.

## Seeded local accounts

| Role | Email | Password |
| --- | --- | --- |
| Admin | `admin@bankintel.local` | `AdminDemo123!` |
| User | `user@bankintel.local` | `UserDemo123!` |

The local SQLite file is `data/bankintel.db`. Users can access their own uploads; admins can access all uploads. Only admins can download the bank profile PDF. These seeded credentials and the local session secret are for local testing only. The customer workspace routes and seeded accounts are disabled unless the dedicated local runner is used; they are not mounted by a normal API deployment.

## Available local workflow

- Upload PDF, CSV, or TXT statements (up to 25 MB), including password protected PDFs.
- Extract transactions and bank profile metadata, then edit transaction dates, descriptions, amounts, categories, and review flags.
- Run deterministic analysis and inspect reconciliation, cash flow, categories, and validation notes.
- Download analysis reports as PDF or Excel. Admins can also download the bank profile PDF.
- Ask statement questions through the constrained chatbot. Without a Gemini key, it uses a deterministic local answer provider. AI summaries also use the local constrained provider unless a Gemini key is configured.
- View local trial billing data. Payment processing and invoices are demo placeholders.

Uploaded statement data and extracted transaction data are kept in the local SQLite database so the workflow survives a restart. To reset the local workspace, stop the API and remove `data/bankintel.db`.
