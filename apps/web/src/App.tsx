import { FormEvent, useEffect, useMemo, useState } from "react";
import { AdminPortal } from "./components/AdminPortal";
import { Badge, Login, Metric, Step } from "./components/Shared";
import { StatementsPage } from "./components/StatementsPage";
import { apiUrl, createApiClient, downloadWithAuth, fmtDate, rupees } from "./lib/api";
import {
  AuditEntry,
  CombinedReport,
  Company,
  CustomerBilling,
  Doc,
  Folder,
  ManagedUser,
  Page,
  ReportMode,
  Statement,
  Txn,
  User,
} from "./types";

const customerPages: Page[] = ["Overview", "Statements", "Reports", "Usage & billing"];
const adminPages: Page[] = [
  "Overview",
  "Companies",
  "Users & licenses",
  "Billing & ledger",
  "Files & archive",
  "Reports & usage",
  "Activity",
];

const isDesktopClient = (): boolean =>
  typeof window !== "undefined" && Boolean((window as unknown as Record<string, unknown>).__TAURI_INTERNALS__);

function App() {
  const [token, setToken] = useState(() => sessionStorage.getItem("bankintel_token") || "");
  const [user, setUser] = useState<User | null>(null);
  const [page, setPage] = useState<Page>("Overview");
  const [statements, setStatements] = useState<Statement[]>([]);
  const [folders, setFolders] = useState<Folder[]>([]);
  const [overview, setOverview] = useState<{
    statements: number;
    reports: number;
    needs_review: number;
    operations_balance?: number | string;
    recent: { id: string; filename: string; analyzed: boolean }[];
  }>({ statements: 0, reports: 0, needs_review: 0, recent: [] });
  const [billing, setBilling] = useState<CustomerBilling | null>(null);
  const [selected, setSelected] = useState<Doc | null>(null);
  const [transactions, setTransactions] = useState<Txn[]>([]);
  const [txnsDirty, setTxnsDirty] = useState(false);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [mfaPrompt, setMfaPrompt] = useState(false);
  const [includeAi, setIncludeAi] = useState(false);
  const [reportMode, setReportMode] = useState<ReportMode>("executive");
  const [chatQuestion, setChatQuestion] = useState("");
  const [chat, setChat] = useState<{ role: string; text: string }[]>([]);
  const [pendingBatch, setPendingBatch] = useState<{ ids: string[]; names: string[] } | null>(null);
  const [showPasswordModal, setShowPasswordModal] = useState(false);

  const chatStorageKey = selected
    ? selected.analysis_id
      ? `bankintel_chat_comb_${selected.analysis_id}`
      : `bankintel_chat_stmt_${selected.id}`
    : "";

  useEffect(() => {
    try {
      localStorage.removeItem("bankintel_token");
      const legacyChatKeys: string[] = [];
      for (let i = 0; i < localStorage.length; i += 1) {
        const key = localStorage.key(i);
        if (key && key.startsWith("bankintel_chat_")) {
          legacyChatKeys.push(key);
        }
      }
      for (const key of legacyChatKeys) {
        localStorage.removeItem(key);
      }
    } catch {
      // ignore storage access errors
    }
  }, []);

  useEffect(() => {
    if (!chatStorageKey) return;
    try {
      const saved = sessionStorage.getItem(chatStorageKey);
      if (saved) setChat(JSON.parse(saved));
    } catch {
      // ignore malformed saved history
    }
  }, [chatStorageKey]);

  function appendChatTurns(turns: { role: string; text: string }[]) {
    setChat((prev) => {
      const next = [...prev, ...turns];
      if (chatStorageKey) {
        try {
          sessionStorage.setItem(chatStorageKey, JSON.stringify(next.slice(-60)));
        } catch {
          // ignore storage quota errors
        }
      }
      return next;
    });
  }

  // Admin shared state
  const [companies, setCompanies] = useState<Company[]>([]);
  const [managedUsers, setManagedUsers] = useState<ManagedUser[]>([]);
  const [adminSummary, setAdminSummary] = useState<Record<string, any>>({});
  const [auditEntries, setAuditEntries] = useState<AuditEntry[]>([]);
  const [combinedReports, setCombinedReports] = useState<CombinedReport[]>([]);

  function signOut() {
    if (token) {
      void fetch(apiUrl("/local/logout"), {
        method: "POST",
        headers: { Authorization: `Bearer ${token}` },
      }).catch(() => undefined);
    }
    sessionStorage.removeItem("bankintel_token");
    localStorage.removeItem("bankintel_token");
    setToken("");
    setUser(null);
    setSelected(null);
    setMfaPrompt(false);
  }

  const api = useMemo(() => createApiClient(token, signOut), [token]);

  async function refresh() {
    if (!token) return;
    const me: User = await api("/local/me").then((r) => r.json());
    setUser(me);
    if (me.role === "admin") {
      const [companyRows, userRows, summary, audit] = await Promise.all([
        api("/local/admin/companies").then((r) => r.json()),
        api("/local/admin/users").then((r) => r.json()),
        api("/local/admin/summary").then((r) => r.json()),
        api("/local/admin/audit").then((r) => r.json()),
      ]);
      setCompanies(companyRows);
      setManagedUsers(userRows);
      setAdminSummary(summary);
      setAuditEntries(audit);
    } else {
      const [stats, docs, flds, bills, analyses] = await Promise.all([
        api("/local/overview").then((r) => r.json()),
        api("/local/statements").then((r) => r.json()),
        api("/local/folders").then((r) => r.json()),
        api("/local/billing").then((r) => r.json()),
        api("/local/analyses").then((r) => r.json()),
      ]);
      setOverview(stats);
      setStatements(docs);
      setFolders(flds);
      setBilling(bills);
      setCombinedReports(analyses);
    }
  }

  useEffect(() => {
    if (token) {
      refresh().catch((e) => setError((e as Error).message));
    }
  }, [token]);

  async function login(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setLoading(true);
    const form = new FormData(event.currentTarget);
    try {
      const res = await fetch(apiUrl("/local/login"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: form.get("email"),
          password: form.get("password"),
          mfa_code: form.get("mfa_code") || null,
          client_type: isDesktopClient() ? "desktop" : "web",
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        if (String(data.detail || "").includes("MFA_REQUIRED")) {
          setMfaPrompt(true);
        }
        throw new Error(data.detail || "Could not sign in");
      }
      sessionStorage.setItem("bankintel_token", data.token);
      setToken(data.token);
      setUser(data.user);
      setPage(data.user?.role === "admin" ? "Overview" : "Statements");
      setMfaPrompt(false);
      if (data.session_notice) setMessage(data.session_notice);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function activateLicense(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setLoading(true);
    const form = new FormData(event.currentTarget);
    try {
      const res = await fetch(apiUrl("/local/activate-license"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          email: form.get("email"),
          password: form.get("password"),
          license_key: form.get("license_key"),
          client_type: isDesktopClient() ? "desktop" : "web",
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "License activation failed");
      sessionStorage.setItem("bankintel_token", data.token);
      setToken(data.token);
      setUser(data.user);
      setMessage("License activated successfully.");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function handleChangePassword(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setError("");
    setLoading(true);
    try {
      await api("/local/change-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_password: form.get("current_password"),
          new_password: form.get("new_password"),
        }),
      });
      setShowPasswordModal(false);
      setMessage("Password updated successfully.");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function uploadFiles(files: File[], pdfPassword?: string, folderName?: string) {
    if (!files.length) return;
    if (files.length > 5) {
      setError("You can upload up to 5 bank statements for a single financial analysis.");
      return;
    }
    setError("");
    setMessage("");
    setLoading(true);
    try {
      const uploadedDocs: { id: string; filename: string; txns: number; dup?: string | null }[] = [];
      for (const file of files) {
        const fd = new FormData();
        fd.append("file", file);
        if (pdfPassword) fd.append("pdf_password", pdfPassword);
        if (folderName) fd.append("folder_name", folderName);
        const res = await api("/local/statements", { method: "POST", body: fd });
        const data = await res.json();
        uploadedDocs.push({
          id: data.id,
          filename: data.filename,
          txns: data.extraction?.transactions?.length ?? 0,
          dup: data.duplicate_warning,
        });
      }
      await refresh();
      if (uploadedDocs.length === 1) {
        setPendingBatch(null);
        await openStatement(uploadedDocs[0].id);
        setPage("Statements");
        setMessage(
          uploadedDocs[0].dup
            ? `${uploadedDocs[0].dup} (${uploadedDocs[0].txns} transactions extracted).`
            : `Uploaded ${uploadedDocs[0].filename} (${uploadedDocs[0].txns} transactions). Click Run Analysis below when ready.`
        );
      } else {
        setSelected(null);
        setTransactions([]);
        setPendingBatch({
          ids: uploadedDocs.map((d) => d.id),
          names: uploadedDocs.map((d) => d.filename),
        });
        setPage("Statements");
        setMessage(`Uploaded ${uploadedDocs.length} statements. Click Run Combined Analysis below to generate your consolidated report.`);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function openStatement(id: string) {
    setError("");
    setLoading(true);
    setPendingBatch(null);
    try {
      const doc: Doc = await (await api(`/local/statements/${id}`)).json();
      setSelected(doc);
      setTransactions(doc.transactions || doc.extraction.transactions);
      setTxnsDirty(false);
      try {
        const saved = sessionStorage.getItem(`bankintel_chat_stmt_${id}`);
        setChat(saved ? JSON.parse(saved) : []);
      } catch {
        setChat([]);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function deleteStatement(id: string, filename: string) {
    if (
      !window.confirm(
        `Delete "${filename}" from your workspace?\n\nPer BankIntel's retention policy, deleted statements are hidden from your view and moved to an encrypted Archive Vault for 1 year before automatic permanent erasure.`
      )
    )
      return;
    setLoading(true);
    setError("");
    try {
      await api(`/local/statements/${id}`, { method: "DELETE" });
      if (selected?.id === id) setSelected(null);
      await refresh();
      setMessage(`"${filename}" removed from active view and moved to the 1-year Archive Vault.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function analyze() {
    if (!selected) return;
    setLoading(true);
    setError("");
    setMessage("");
    try {
      if (txnsDirty) {
        await api(`/local/statements/${selected.id}/transactions`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ transactions }),
        });
        setTxnsDirty(false);
      }
      const result = await (
        await api(`/local/statements/${selected.id}/analyze`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ include_ai_insights: includeAi }),
        })
      ).json();
      setSelected({
        ...selected,
        analysis: result.analysis,
        transactions: result.transactions,
        ai_insight: result.ai_insight,
      });
      setTransactions(result.transactions);
      setMessage("Analysis complete. Your report is ready.");
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function openCombinedAnalysis(analysisId: string) {
    setError("");
    setLoading(true);
    setPendingBatch(null);
    try {
      const result = await api(`/local/analyses/${analysisId}`).then((r) => r.json());
      setSelected({
        id: result.id,
        filename: `Consolidated Analysis · ${result.document_count} File(s)`,
        analysis_id: result.id,
        source_document_names: result.document_names,
        account_summaries: result.account_summaries,
        extraction: {
          bank_metadata: {},
          transactions: result.transactions || [],
          needs_review_count: 0,
          page_count: 0,
          ocr_engine: "consolidated",
          tamper_signals: [],
        },
        analysis: result.analysis,
        transactions: result.transactions,
        ai_insight: result.ai_insight,
      });
      setTransactions(result.transactions || []);
      setTxnsDirty(false);
      try {
        const saved = sessionStorage.getItem(`bankintel_chat_comb_${analysisId}`);
        setChat(saved ? JSON.parse(saved) : []);
      } catch {
        setChat([]);
      }
      setPage("Statements");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function runPendingBatchAnalysis() {
    if (!pendingBatch || pendingBatch.ids.length < 2) return;
    setLoading(true);
    setError("");
    setMessage("");
    try {
      const response = await api("/local/analyses", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ statement_ids: pendingBatch.ids, include_ai_insights: includeAi }),
      });
      const result = await response.json();
      const first: Doc = await (await api(`/local/statements/${pendingBatch.ids[0]}`)).json();
      setSelected({
        ...first,
        filename: `Consolidated Analysis · ${result.document_count} File(s)`,
        analysis_id: result.id,
        source_document_names: result.document_names,
        account_summaries: result.account_summaries,
        analysis: result.analysis,
        transactions: result.transactions,
        ai_insight: result.ai_insight,
      });
      setTransactions(result.transactions);
      setPendingBatch(null);
      setChat([]);
      setMessage(`Consolidated report saved for ${result.document_count} statement(s).`);
      await refresh();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function handleTopup(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const amountPaise = Math.round(Number(form.get("amount_inr") || 1000) * 100);
    setLoading(true);
    setError("");
    try {
      const res = await api("/local/billing/topup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ amount_paise: amountPaise, payment_method: "razorpay_checkout" }),
      }).then((r) => r.json());
      await refresh();
      setMessage(`Added ${rupees(amountPaise)} credits. Invoice ${res.invoice?.invoice_number} generated.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function sendChatQuestion(rawQuestion: string) {
    if (!selected || !rawQuestion.trim()) return;
    const question = rawQuestion.trim();
    appendChatTurns([{ role: "you", text: question }]);
    setLoading(true);
    try {
      const data = await (
        await api(selected.analysis_id ? `/local/analyses/${selected.analysis_id}/chat` : `/local/statements/${selected.id}/chat`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            question,
            recent_turns: chat.slice(-6).map((m) => ({ role: m.role, content: m.text })),
          }),
        })
      ).json();
      appendChatTurns([{ role: "assistant", text: data.answer + (data.disclaimer ? `\n\n${data.disclaimer}` : "") }]);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  async function askChat(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!chatQuestion.trim()) return;
    const q = chatQuestion;
    setChatQuestion("");
    await sendChatQuestion(q);
  }

  const navLabels: Record<Page, string> = {
    Overview: "Home",
    Statements: "Analysis Chat",
    Reports: "Saved Reports",
    "Usage & billing": "Usage & billing",
    Companies: "Companies",
    "Users & licenses": "Users & licenses",
    "Billing & ledger": "Billing & ledger",
    "Files & archive": "Files & archive",
    "Reports & usage": "Reports & usage",
    Activity: "Activity",
  };
  const navIcons: Record<Page, string> = {
    Overview: "◉",
    Statements: "▤",
    Reports: "▥",
    "Usage & billing": "₹",
    Companies: "▦",
    "Users & licenses": "◈",
    "Billing & ledger": "₹",
    "Files & archive": "◫",
    "Reports & usage": "▥",
    Activity: "⚑",
  };

  if (!token || !user) {
    return <Login onSubmit={login} onActivate={activateLicense} error={error} mfaPrompt={mfaPrompt} loading={loading} />;
  }

  return (
    <div className={`app-shell ${user.role === "admin" ? "admin-portal" : "customer-portal"}`}>
      <aside className="sidebar">
        <a
          className="brand"
          href="#home"
          onClick={(e) => {
            e.preventDefault();
            setPage("Overview");
          }}
        >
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
        <div className="workspace-label">{user.role === "admin" ? "ADMIN CONSOLE" : "CUSTOMER WORKSPACE"}</div>
        <div className="company-switcher">
          <div className="company-avatar">{user.role === "admin" ? "A" : "B"}</div>
          <div className="company-copy">
            <strong>{user.role === "admin" ? "BankIntel Control" : "Company Portal"}</strong>
            <small>{isDesktopClient() ? "Windows Desktop" : "Web Workspace"}</small>
          </div>
          <span className="chevron">⌄</span>
        </div>

        <nav className="navigation" aria-label={user.role === "admin" ? "Admin navigation" : "Customer navigation"}>
          {(user.role === "admin" ? adminPages : customerPages).map((item) => (
            <button
              key={item}
              className={`nav-item ${page === item ? "active" : ""}`}
              onClick={() => {
                setPage(item);
                setError("");
              }}
            >
              <span className="nav-icon">{navIcons[item]}</span>
              {navLabels[item]}
              {item === "Statements" && <span className="nav-count">{statements.length + combinedReports.length}</span>}
              {item === "Activity" && (adminSummary.open_alerts ?? 0) > 0 && (
                <span className="nav-count alert-count">{adminSummary.open_alerts}</span>
              )}
            </button>
          ))}
        </nav>

        {user.role !== "admin" && (
          <div className="sidebar-catalogue">
            <div className="sidebar-cat-head">
              <span>CHAT HISTORY</span>
              <button
                type="button"
                className="text-button"
                onClick={() => {
                  setSelected(null);
                  setPendingBatch(null);
                  setChat([]);
                  setPage("Statements");
                }}
              >
                + New chat
              </button>
            </div>
            <div className="sidebar-cat-list">
              {combinedReports.map((r) => (
                <button
                  key={r.id}
                  className={`sidebar-cat-item ${selected?.analysis_id === r.id ? "active" : ""}`}
                  onClick={() => void openCombinedAnalysis(r.id)}
                  title={r.document_names.join(", ")}
                >
                  <span>✓ {r.document_names[0]} (+{r.document_count - 1})</span>
                </button>
              ))}
              {statements.map((s) => (
                <button
                  key={s.id}
                  className={`sidebar-cat-item ${selected?.id === s.id && !selected?.analysis_id ? "active" : ""}`}
                  onClick={() => {
                    setPage("Statements");
                    void openStatement(s.id);
                  }}
                  title={s.filename}
                >
                  <span>{s.analyzed ? "✓" : "○"} {s.filename}</span>
                </button>
              ))}
              {statements.length === 0 && combinedReports.length === 0 && (
                <small className="muted" style={{ padding: "6px 8px" }}>No saved chats yet.</small>
              )}
            </div>
          </div>
        )}

        <div className="sidebar-spacer" />
        <div className="local-note">
          <strong>{user.role === "admin" ? "Audited Admin Session" : "7-Day Auto-Delete & Backup"}</strong>
          <p>
            {user.role === "admin"
              ? "Sensitive file access & overrides are logged with mandatory reasons."
              : "Uploaded files are backed up for recovery and automatically purged every 7 days per policy."}
          </p>
        </div>
        <button className="secondary-button" style={{ marginBottom: 10 }} onClick={() => setShowPasswordModal(true)}>
          Change password
        </button>
        <button className="profile-button" onClick={signOut}>
          <div className="profile-avatar">
            {user.name
              .split(" ")
              .map((x) => x[0])
              .join("")}
          </div>
          <div className="profile-copy">
            <strong>{user.name}</strong>
            <small>{user.role} · Sign out</small>
          </div>
          <span className="chevron">↗</span>
        </button>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumb">
            <span>{user.role === "admin" ? "Admin" : "Workspace"}</span>
            <b>/</b>
            <strong>{page}</strong>
          </div>
          <div className="top-actions">
            <div className="engine-status online">
              <span className="status-dot online" />
              Engine & Privacy Gateway online
            </div>
            <span className="role-chip">{user.role}</span>
          </div>
        </header>
        {user.read_only && (
          <div className="notice warning" role="status" style={{ margin: "12px 24px 0" }}>
            <strong>Read-only access:</strong>{" "}
            {user.read_only_reason || "Your subscription or trial has expired. You can view and download saved reports; renew to run new analyses."}
          </div>
        )}

        <div className="page-content">
          <div className="welcome-row">
            <div>
              <div className="eyebrow">{user.role === "admin" ? "BANKINTEL ENTERPRISE ADMIN PORTAL" : "BANKINTEL FINANCIAL ASSISTANT"}</div>
              <h1>{page === "Overview" ? `Welcome, ${user.name.split(" ")[0]}` : navLabels[page]}</h1>
              <p className="page-subtitle">
                {user.role === "admin"
                  ? "Multi-tenant governance, licensing, GST ledger, audited Bank Profile Extractor & two-person archive vault."
                  : page === "Overview"
                    ? "Upload statements, run analysis, and download reports."
                    : page === "Statements"
                      ? "Upload 1 to 5 bank statements, run your analysis, download your report, and ask questions."
                      : page === "Reports"
                        ? "Download Executive, Credit, or Forensic PDFs and Excel workbooks."
                        : "Manage prepaid credits, per-operation usage, ledger entries, and GST tax invoices."}
              </p>
            </div>
            {user.role !== "admin" && page !== "Statements" && (
              <button
                className="primary-button"
                onClick={() => {
                  setSelected(null);
                  setPendingBatch(null);
                  setPage("Statements");
                }}
              >
                ＋ New analysis chat
              </button>
            )}
            {user.role !== "admin" && page === "Statements" && (selected || pendingBatch) && (
              <button
                className="secondary-button"
                onClick={() => {
                  setSelected(null);
                  setPendingBatch(null);
                  setChat([]);
                }}
              >
                ＋ New analysis chat
              </button>
            )}
          </div>

          {error && (
            <div className="notice error-notice">
              <span>{error}</span>
              <button onClick={() => setError("")}>Dismiss</button>
            </div>
          )}
          {message && (
            <div className="notice success-notice">
              <span>{message}</span>
              <button onClick={() => setMessage("")}>Dismiss</button>
            </div>
          )}

          {user.role === "admin" ? (
            <AdminPortal
              page={page}
              setPage={setPage}
              user={user}
              api={api}
              onMessage={setMessage}
              onError={setError}
              onRefreshCore={refresh}
              companies={companies}
              managedUsers={managedUsers}
              adminSummary={adminSummary}
              auditEntries={auditEntries}
            />
          ) : (
            <>
              {page === "Overview" && (
                <>
                  <div className="metrics-grid">
                    <Metric title="Statements" value={String(overview.statements)} detail="Active workspace files" icon="▤" tone="blue" />
                    <Metric title="Reports generated" value={String(overview.reports)} detail="Deterministic analysis" icon="▥" tone="violet" />
                    <Metric title="Needs review" value={String(overview.needs_review)} detail="Low-confidence flags" icon="⌕" tone="amber" />
                    <Metric
                      title="Operations remaining"
                      value={String(overview.operations_balance ?? billing?.operations_remaining ?? 0)}
                      detail={`Wallet: ${rupees(billing?.credit_balance_paise ?? 0)}`}
                      icon="₹"
                      tone="green"
                    />
                  </div>
                  <div className="content-grid">
                    <section className="panel">
                      <div className="panel-heading">
                        <div>
                          <h2>Recent statements</h2>
                          <p>Open a statement to inspect transactions and reports</p>
                        </div>
                        <button className="text-button" onClick={() => setPage("Statements")}>
                          All statements →
                        </button>
                      </div>
                      {overview.recent.length ? (
                        <div className="recent-list">
                          {overview.recent.map((d) => (
                            <button
                              key={d.id}
                              className="recent-row"
                              onClick={() => {
                                setPage("Statements");
                                void openStatement(d.id);
                              }}
                            >
                              <span className="file-icon">PDF</span>
                              <span>
                                <strong>{d.filename}</strong>
                                <small>{d.analyzed ? "Analysis complete" : "Ready to analyze"}</small>
                              </span>
                              <b>›</b>
                            </button>
                          ))}
                        </div>
                      ) : (
                        <div className="empty-activity">
                          <div className="empty-illustration">
                            <div className="paper back" />
                            <div className="paper front">
                              <span />
                              <span />
                              <span />
                            </div>
                          </div>
                          <h3>Your workspace is ready</h3>
                          <p>Upload a PDF, CSV, or TXT bank statement to extract transactions and generate your first report.</p>
                          <button className="secondary-button" onClick={() => setPage("Statements")}>
                            Start with a statement →
                          </button>
                        </div>
                      )}
                    </section>
                    <section className="panel">
                      <div className="panel-heading">
                        <div>
                          <h2>Analysis pipeline</h2>
                          <p>Deterministic arithmetic with privacy-masked AI</p>
                        </div>
                      </div>
                      <div className="step-list">
                        <Step number="01" title="Upload statement" detail="PDF, CSV, or TXT · up to 25 MB" done={overview.statements > 0} />
                        <Step
                          number="02"
                          title="Review & analyze"
                          detail="Deterministic balance reconciliation"
                          done={overview.statements > 0 && overview.needs_review === 0}
                        />
                        <Step number="03" title="Download report" detail="Executive, Credit, Forensic PDF & Excel" done={overview.reports > 0} />
                      </div>
                      <div className="privacy-note">
                        <span>⌑</span>
                        <div>
                          <strong>Privacy guarantee</strong>
                          <p>Original PDFs and full account numbers never leave BankIntel-controlled servers.</p>
                        </div>
                      </div>
                    </section>
                  </div>
                </>
              )}

              {page === "Statements" && (
                <StatementsPage
                  api={api}
                  statements={statements}
                  folders={folders}
                  selected={selected}
                  pendingBatch={pendingBatch}
                  loading={loading}
                  readOnly={Boolean(user.read_only)}
                  readOnlyReason={user.read_only_reason || undefined}
                  includeAi={includeAi}
                  setIncludeAi={setIncludeAi}
                  reportMode={reportMode}
                  setReportMode={setReportMode}
                  chatQuestion={chatQuestion}
                  setChatQuestion={setChatQuestion}
                  chat={chat}
                  onUploadFiles={uploadFiles}
                  onRunPendingBatch={runPendingBatchAnalysis}
                  onOpenStatement={openStatement}
                  onDeleteStatement={deleteStatement}
                  onAnalyze={analyze}
                  onAskChat={askChat}
                  onQuickChat={sendChatQuestion}
                  onNewChat={() => {
                    setSelected(null);
                    setPendingBatch(null);
                    setChat([]);
                  }}
                />
              )}

              {page === "Reports" && (
                <>
                  <section className="panel">
                    <div className="panel-heading">
                      <div>
                        <h2>Generated reports</h2>
                        <p>Choose Executive, Credit, or Forensic PDF, or download the raw Excel workbook.</p>
                      </div>
                      <label className="report-mode-control">
                        PDF report type
                        <select value={reportMode} onChange={(e) => setReportMode(e.target.value as ReportMode)}>
                          <option value="executive">Executive summary</option>
                          <option value="credit">Credit assessment</option>
                          <option value="forensic">Forensic analysis</option>
                        </select>
                      </label>
                    </div>
                    {statements.filter((s) => s.analyzed).length ? (
                      <div className="statement-list">
                        {statements
                          .filter((s) => s.analyzed)
                          .map((s) => (
                            <div key={s.id} className="report-row">
                              <span className="file-icon">PDF</span>
                              <span className="statement-name">
                                <strong>{s.filename}</strong>
                                <small>Analysis report · {s.transaction_count} transactions</small>
                              </span>
                              <button
                                className="secondary-button"
                                onClick={() =>
                                  void downloadWithAuth(api, `/local/statements/${s.id}/report?format=xlsx`, "bankintel-report.xlsx")
                                }
                              >
                                Excel
                              </button>
                              <button
                                className="primary-button"
                                onClick={() =>
                                  void downloadWithAuth(
                                    api,
                                    `/local/statements/${s.id}/report?format=pdf&mode=${reportMode}`,
                                    `bankintel-${reportMode}-report.pdf`
                                  )
                                }
                              >
                                PDF
                              </button>
                            </div>
                          ))}
                      </div>
                    ) : (
                      <p className="muted empty-list">Reports appear here after you analyze a statement.</p>
                    )}
                  </section>

                  <section className="panel" style={{ marginTop: 15 }}>
                    <div className="panel-heading">
                      <div>
                        <h2>Combined analyses</h2>
                        <p>Reports created from multiple PDFs</p>
                      </div>
                    </div>
                    {combinedReports.length ? (
                      <div className="statement-list">
                        {combinedReports.map((report) => (
                          <div className="report-row" key={report.id}>
                            <span className="file-icon">{report.document_count}×</span>
                            <span className="statement-name">
                              <strong>{report.document_names.join(", ")}</strong>
                              <small>
                                {report.transaction_count} transactions · {fmtDate(report.created_at)}
                              </small>
                            </span>
                            <button
                              className="secondary-button"
                              onClick={() =>
                                void downloadWithAuth(
                                  api,
                                  `/local/analyses/${report.id}/report?format=xlsx`,
                                  "bankintel-combined-report.xlsx"
                                )
                              }
                            >
                              Excel
                            </button>
                            <button
                              className="primary-button"
                              onClick={() =>
                                void downloadWithAuth(
                                  api,
                                  `/local/analyses/${report.id}/report?format=pdf&mode=${reportMode}`,
                                  "bankintel-combined-report.pdf"
                                )
                              }
                            >
                              PDF
                            </button>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <p className="muted empty-list">Combined analysis reports will appear here.</p>
                    )}
                  </section>
                </>
              )}

              {page === "Usage & billing" && (
                <div className="admin-stack">
                  <section className="billing-grid">
                    <div className="panel">
                      <div className="panel-heading">
                        <div>
                          <h2>{billing?.plan || "Standard"} plan · {billing?.mode || "prepaid"}</h2>
                          <p>Per-operation rate: {rupees(billing?.operation_price_paise ?? 20000)}</p>
                        </div>
                        <Badge label="Active" />
                      </div>
                      <div className="billing-number">{rupees(billing?.credit_balance_paise ?? 0)}</div>
                      <p className="muted">
                        Prepaid credit balance · <strong>{billing?.operations_remaining ?? 0}</strong> operations remaining
                      </p>
                      <form className="chat-form" onSubmit={handleTopup} style={{ marginTop: 18 }}>
                        <input name="amount_inr" type="number" min="200" step="100" defaultValue="2000" required />
                        <button className="primary-button" disabled={loading}>
                          Top up credits (Razorpay)
                        </button>
                      </form>
                    </div>

                    <div className="panel">
                      <div className="panel-heading">
                        <div>
                          <h2>GST Tax Invoices ({billing?.invoices.length ?? 0})</h2>
                          <p>SAC 998314 · 18% GST breakup</p>
                        </div>
                      </div>
                      {billing?.invoices.length ? (
                        <div className="statement-list">
                          {billing.invoices.map((inv) => (
                            <div className="report-row" key={inv.id}>
                              <span className="file-icon">INV</span>
                              <span className="statement-name">
                                <strong>{inv.invoice_number}</strong>
                                <small>
                                  {rupees(inv.total_paise)} · {fmtDate(inv.issued_at)}
                                </small>
                              </span>
                              <button
                                className="secondary-button"
                                onClick={() => void downloadWithAuth(api, `/local/invoices/${inv.id}/pdf`, `${inv.invoice_number}.pdf`)}
                              >
                                PDF
                              </button>
                            </div>
                          ))}
                        </div>
                      ) : (
                        <p className="muted empty-list">No GST invoices issued yet.</p>
                      )}
                    </div>
                  </section>

                  <section className="panel">
                    <div className="panel-heading">
                      <div>
                        <h2>Credits & Operations Ledger</h2>
                        <p>Append-only record of top-ups and completed analyses</p>
                      </div>
                    </div>
                    {billing?.ledger.length ? (
                      <div className="table-wrap" style={{ marginTop: 12 }}>
                        <table className="data-table">
                          <thead>
                            <tr>
                              <th>Date</th>
                              <th>Type</th>
                              <th>Amount</th>
                              <th>Description</th>
                            </tr>
                          </thead>
                          <tbody>
                            {billing.ledger.map((l) => (
                              <tr key={l.id}>
                                <td>{fmtDate(l.created_at)}</td>
                                <td><Badge label={l.entry_type} /></td>
                                <td>{rupees(l.amount_paise)}</td>
                                <td>{l.description}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    ) : (
                      <p className="muted empty-list">No ledger activity yet.</p>
                    )}
                  </section>
                </div>
              )}
            </>
          )}

          <footer className="page-footer">
            <span>
              BankIntel <span className="footer-dot">·</span> Production Platform v1.0
            </span>
            <span>
              Role: {user.role} · Single-session active
            </span>
          </footer>
        </div>
      </main>

      {showPasswordModal && (
        <div className="modal-backdrop" onClick={() => setShowPasswordModal(false)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={handleChangePassword}>
            <h3>Change Password</h3>
            <label className="field-label">
              Current password
              <input name="current_password" type="password" required />
            </label>
            <label className="field-label">
              New password (min 10 characters)
              <input name="new_password" type="password" minLength={10} required />
            </label>
            <div className="button-row" style={{ marginTop: 14 }}>
              <button type="button" className="secondary-button" onClick={() => setShowPasswordModal(false)}>
                Cancel
              </button>
              <button className="primary-button" disabled={loading}>
                Update password
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}

export default App;
