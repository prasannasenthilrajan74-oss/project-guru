import { FormEvent, useState } from "react";
import { AuditEntry } from "../types";
import { apiUrl, fmtDate, rupees } from "../lib/api";
import { IconMoon, IconSun } from "./Icons";
import { PasswordInput } from "./PasswordInput";

export function Badge({ label, tone }: { label: string; tone?: "green" | "amber" | "red" | "blue" | "slate" }) {
  const autoTone =
    tone ||
    (["active", "approved", "healthy", "paid", "standard", "completed", "charged"].includes(label.toLowerCase())
      ? "green"
      : ["trial", "pending", "warning", "expiring", "needs_review"].includes(label.toLowerCase())
        ? "amber"
        : ["suspended", "revoked", "expired", "rejected", "critical", "erased", "failed"].includes(label.toLowerCase())
          ? "red"
          : ["custom", "complimentary", "info", "prepaid", "postpaid"].includes(label.toLowerCase())
            ? "blue"
            : "slate");
  return <span className={`status-pill pill-${autoTone}`}>{label}</span>;
}

export function Metric({
  title,
  value,
  detail,
  icon,
  tone,
}: {
  title: string;
  value: string;
  detail: string;
  icon: string;
  tone: string;
}) {
  return (
    <div className="metric-card">
      <div className={`metric-icon ${tone}`}>{icon}</div>
      <div className="metric-title">{title}</div>
      <div className="metric-value">{value}</div>
      <div className="metric-detail">{detail}</div>
    </div>
  );
}

export function Step({ number, title, detail, done }: { number: string; title: string; detail: string; done: boolean }) {
  return (
    <div className="step-row">
      <div className={`step-number ${done ? "done" : ""}`}>{done ? "✓" : number}</div>
      <div>
        <strong>{title}</strong>
        <small>{detail}</small>
      </div>
      <span className="step-arrow">→</span>
    </div>
  );
}

export function Metadata({ metadata }: { metadata: Record<string, unknown> }) {
  const entries: [string, unknown][] = [
    ["Account holder", metadata.account_holder],
    ["Bank", metadata.bank_name],
    ["Branch", metadata.branch_name],
    ["Account number", metadata.account_number_unmasked || metadata.account_number_masked],
    ["IFSC", metadata.ifsc_code],
    ["Period", metadata.statement_period],
    ["Opening balance", rupees(metadata.opening_balance_paise as number | null)],
    ["Closing balance", rupees(metadata.closing_balance_paise as number | null)],
    ["Confidence", metadata.confidence != null ? `${Math.round(Number(metadata.confidence) * 100)}%` : "—"],
  ];
  return (
    <div className="metadata-grid">
      {entries.map(([label, value]) => (
        <div key={label}>
          <small>{label}</small>
          <strong>{value ? String(value) : "Not detected"}</strong>
        </div>
      ))}
    </div>
  );
}

export function AuditRow({ entry, onSelect }: { entry: AuditEntry; onSelect?: (entry: AuditEntry) => void }) {
  return (
    <div className={`audit-row ${onSelect ? "clickable-row" : ""}`} onClick={() => onSelect?.(entry)}>
      <div className="step-number done">•</div>
      <div>
        <div className="audit-title-line">
          <strong>{entry.action}</strong>
          {entry.actor_portal && <Badge label={entry.actor_portal} tone="slate" />}
        </div>
        <small>
          {entry.resource_type}
          {entry.resource_id ? ` · ${entry.resource_id}` : ""} · Actor {entry.actor_id} · {fmtDate(entry.created_at)}
        </small>
        {entry.reason && <small className="audit-reason">Reason: {entry.reason}</small>}
      </div>
    </div>
  );
}

export function Login({
  onSubmit,
  onActivate,
  error,
  mfaPrompt,
  loading,
  theme = "light",
  onToggleTheme,
}: {
  onSubmit: (e: FormEvent<HTMLFormElement>) => void;
  onActivate: (e: FormEvent<HTMLFormElement>) => void;
  error: string;
  mfaPrompt: boolean;
  loading: boolean;
  theme?: "light" | "dark";
  onToggleTheme?: () => void;
}) {
  const [mode, setMode] = useState<"signin" | "activate" | "enquiry">("signin");
  const [enquirySent, setEnquirySent] = useState("");
  const [enquiryErr, setEnquiryErr] = useState("");

  async function submitEnquiry(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setEnquiryErr("");
    setEnquirySent("");
    const formEl = e.currentTarget;
    const form = new FormData(formEl);
    try {
      const res = await fetch(apiUrl("/local/enquiry"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          customer_type: form.get("customer_type"),
          name: form.get("name"),
          email: form.get("email"),
          phone: form.get("phone") || null,
          organization: form.get("organization") || null,
          notes: form.get("notes") || null,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not submit enquiry");
      setEnquirySent(data.message || "Enquiry submitted.");
      formEl.reset();
    } catch (err) {
      setEnquiryErr((err as Error).message);
    }
  }

  return (
    <main className="login-screen">
      <div className="login-card">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 14 }}>
          <a className="brand login-brand">
            <span className="brand-mark">
              <span />
              <span />
              <span />
              <span />
            </span>
            <span className="brand-name">
              bankintel<span>.</span>
            </span>
          </a>
          {onToggleTheme && (
            <button
              type="button"
              className="theme-toggle-btn"
              onClick={onToggleTheme}
              aria-label={`Switch to ${theme === "light" ? "dark" : "light"} mode`}
            >
              {theme === "light" ? <IconMoon size={18} /> : <IconSun size={18} />}
              <span>{theme === "light" ? "Dark" : "Light"}</span>
            </button>
          )}
        </div>
        <div className="eyebrow">PRIVATE FINANCIAL INTELLIGENCE</div>
        <div className="auth-tabs auth-tabs-3">
          <button type="button" className={mode === "signin" ? "active" : ""} onClick={() => setMode("signin")}>
            Sign in
          </button>
          <button type="button" className={mode === "activate" ? "active" : ""} onClick={() => setMode("activate")}>
            Activate Key
          </button>
          <button type="button" className={mode === "enquiry" ? "active" : ""} onClick={() => setMode("enquiry")}>
            Request Trial
          </button>
        </div>

        {error && mode !== "enquiry" && <div className="notice error-notice">{error}</div>}
        {enquiryErr && mode === "enquiry" && <div className="notice error-notice">{enquiryErr}</div>}
        {enquirySent && mode === "enquiry" && <div className="notice success-notice">{enquirySent}</div>}

        {mode === "signin" ? (
          <form onSubmit={onSubmit}>
            <h1>Sign in to BankIntel</h1>
            <p className="page-subtitle">Single active session enforced across Web and Desktop portals.</p>
            <label className="field-label">
              Email address
              <input name="email" type="email" placeholder="you@company.com" required autoComplete="username" />
            </label>
            <label className="field-label">
              Password
              <PasswordInput name="password" placeholder="Enter your password" required autoComplete="current-password" />
            </label>
            {mfaPrompt && (
              <label className="field-label">
                6-digit Authenticator Code
                <input name="mfa_code" type="text" inputMode="numeric" pattern="[0-9]{6}" placeholder="123456" required autoFocus />
              </label>
            )}
            <button className="primary-button login-submit" disabled={loading}>
              {loading ? "Signing in…" : mfaPrompt ? "Verify Code & Sign In" : "Sign In"}
            </button>
          </form>
        ) : mode === "activate" ? (
          <form onSubmit={onActivate}>
            <h1>Activate Customer License</h1>
            <p className="page-subtitle">Bind your issued license key to your individual or company identity.</p>
            <label className="field-label">
              Email
              <input name="email" type="email" required autoComplete="username" />
            </label>
            <label className="field-label">
              Password
              <PasswordInput name="password" placeholder="Enter your password" required autoComplete="current-password" />
            </label>
            <label className="field-label">
              License Key
              <input name="license_key" type="text" placeholder="BI-..." required />
            </label>
            <button className="primary-button login-submit" disabled={loading}>
              {loading ? "Activating…" : "Activate & Sign in"}
            </button>
          </form>
        ) : (
          <form onSubmit={submitEnquiry}>
            <h1>Request Trial / Demo</h1>
            <p className="page-subtitle">For individual private financiers, finance companies, NBFCs, and CAs.</p>
            <label className="field-label">
              Customer type
              <select name="customer_type" defaultValue="individual">
                <option value="individual">Individual Private Financier</option>
                <option value="company">Company / Finance Firm</option>
              </select>
            </label>
            <label className="field-label">
              Full name
              <input name="name" required />
            </label>
            <label className="field-label">
              Email
              <input name="email" type="email" required />
            </label>
            <label className="field-label">
              Phone (optional)
              <input name="phone" placeholder="+91 9876543210" />
            </label>
            <label className="field-label">
              Business / Firm name (if applicable)
              <input name="organization" placeholder="Optional for individual financiers" />
            </label>
            <label className="field-label">
              Notes / Requirements
              <input name="notes" placeholder="Monthly statement volume or trial request" />
            </label>
            <button className="primary-button login-submit">Submit Enquiry</button>
          </form>
        )}
      </div>
    </main>
  );
}
