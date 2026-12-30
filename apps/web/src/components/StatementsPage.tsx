import { DragEvent, FormEvent, useEffect, useState } from "react";
import { downloadWithAuth, fmtDate, rupees } from "../lib/api";
import { Doc, Folder, ReportMode, Statement } from "../types";
import { IconDownload, IconExternal, IconSend, IconTrash, IconUpload } from "./Icons";
import { PasswordInput } from "./PasswordInput";

type ApiFn = (path: string, init?: RequestInit) => Promise<Response>;

const STARTER_QUESTIONS = [
  "What are the main expenses by category?",
  "Summarize the monthly cash flow trend",
  "Are there any loans, EMIs, or recurring payments?",
  "Explain the opening, closing balances and any flagged rows",
];

interface StatementsPageProps {
  api: ApiFn;
  statements: Statement[];
  folders: Folder[];
  selected: Doc | null;
  pendingBatch: { ids: string[]; names: string[] } | null;
  loading: boolean;
  readOnly?: boolean;
  readOnlyReason?: string;
  includeAi: boolean;
  setIncludeAi: (v: boolean) => void;
  reportMode: ReportMode;
  setReportMode: (m: ReportMode) => void;
  chatQuestion: string;
  setChatQuestion: (q: string) => void;
  chat: { role: string; text: string }[];
  onUploadFiles: (files: File[], password?: string, folder?: string) => Promise<void>;
  onRunPendingBatch: () => Promise<void>;
  onOpenStatement: (id: string) => Promise<void>;
  onDeleteStatement: (id: string, filename: string) => Promise<void>;
  onAnalyze: () => Promise<void>;
  onAskChat: (event: FormEvent<HTMLFormElement>) => Promise<void>;
  onQuickChat: (question: string) => Promise<void>;
  onNewChat: () => void;
}

export function StatementsPage(props: StatementsPageProps) {
  const {
    api,
    statements,
    folders,
    selected,
    pendingBatch,
    loading,
    readOnly = false,
    readOnlyReason,
    includeAi,
    setIncludeAi,
    reportMode,
    setReportMode,
    chatQuestion,
    setChatQuestion,
    chat,
    onUploadFiles,
    onRunPendingBatch,
    onOpenStatement,
    onDeleteStatement,
    onAnalyze,
    onAskChat,
    onQuickChat,
    onNewChat,
  } = props;

  const [pickedFiles, setPickedFiles] = useState<File[]>([]);
  const [pdfPassword, setPdfPassword] = useState("");
  const [folderName, setFolderName] = useState("Root");
  const [dragActive, setDragActive] = useState(false);
  const [pdfPreviewUrl, setPdfPreviewUrl] = useState<string>("");
  const [pdfPreviewLoading, setPdfPreviewLoading] = useState(false);

  const reportUrl =
    selected && selected.analysis
      ? selected.analysis_id
        ? `/local/analyses/${selected.analysis_id}/report?format=pdf&mode=${reportMode}`
        : `/local/statements/${selected.id}/report?format=pdf&mode=${reportMode}`
      : "";

  // Load authenticated PDF report blob for the right-hand split pane ONLY after analysis completes
  useEffect(() => {
    if (!reportUrl) {
      setPdfPreviewUrl((prev) => {
        if (prev) URL.revokeObjectURL(prev);
        return "";
      });
      return;
    }
    let cancelled = false;
    let activeUrl = "";
    setPdfPreviewLoading(true);
    api(reportUrl)
      .then((res) => {
        if (!res.ok) throw new Error("Failed to load PDF preview");
        return res.blob();
      })
      .then((blob) => {
        if (cancelled) return;
        activeUrl = URL.createObjectURL(blob);
        setPdfPreviewUrl((prev) => {
          if (prev) URL.revokeObjectURL(prev);
          return activeUrl;
        });
      })
      .catch(() => {
        if (!cancelled) setPdfPreviewUrl("");
      })
      .finally(() => {
        if (!cancelled) setPdfPreviewLoading(false);
      });
    return () => {
      cancelled = true;
      if (activeUrl) URL.revokeObjectURL(activeUrl);
    };
  }, [api, reportUrl]);

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragActive(false);
    const list = e.dataTransfer.files ? Array.from(e.dataTransfer.files) : [];
    if (list.length) setPickedFiles(list.slice(0, 5));
  }

  async function submitUpload(e: FormEvent) {
    e.preventDefault();
    if (!pickedFiles.length) return;
    await onUploadFiles(pickedFiles, pdfPassword.trim() || undefined, folderName);
    setPickedFiles([]);
    setPdfPassword("");
  }

  function handleComposerSubmit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const q = chatQuestion.trim().toLowerCase();
    if (pendingBatch && (!q || q.includes("run") || q.includes("analy"))) {
      setChatQuestion("");
      void onRunPendingBatch();
      return;
    }
    if (selected && !selected.analysis && (q.includes("run") || q.includes("analy"))) {
      setChatQuestion("");
      void onAnalyze();
      return;
    }
    void onAskChat(e);
  }

  function exportCsv() {
    if (!selected) return;
    const rowsData = selected.transactions || selected.extraction.transactions || [];
    const meta = selected.extraction.bank_metadata || {};
    const cell = (v: unknown) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const header =
      "transaction_id,page,row,txn_date,value_date,description_masked,payment_channel,payment_purpose,category,classification_evidence,reference_number,cheque_number,debit_inr,credit_inr,balance_inr,direction_verified,confidence,needs_review,review_reason\n";
    const body = rowsData
      .map((t) =>
        [
          cell(t.transaction_id || `P${t.page_number}-R${t.row_index}`),
          t.page_number,
          t.row_index,
          t.txn_date || "",
          t.value_date || "",
          cell(t.description_masked || ""),
          cell(t.payment_channel || "Other"),
          cell(t.payment_purpose || ""),
          cell(t.category),
          cell(t.classification_evidence || ""),
          cell(t.reference_number || ""),
          cell(t.cheque_number || ""),
          (t.debit_paise / 100).toFixed(2),
          (t.credit_paise / 100).toFixed(2),
          t.balance_paise != null ? (t.balance_paise / 100).toFixed(2) : "",
          Boolean(t.direction_verified),
          t.confidence.toFixed(2),
          t.needs_review,
          cell(t.review_reason || ""),
        ].join(",")
      )
      .join("\n");
    const blob = new Blob([header + body], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${selected.filename.replace(/\.[^.]+$/, "")}-transactions.csv`;
    a.click();
    URL.revokeObjectURL(url);
    void meta;
  }

  const analysis = selected?.analysis;
  const meta = (selected?.extraction?.bank_metadata || {}) as Record<string, unknown>;
  const bankLabel = String(meta.bank_name || "Bank Statement");
  const periodLabel = selected?.extraction?.bank_metadata?.statement_period
    ? String(selected.extraction.bank_metadata.statement_period)
    : "";
  const folderOptions = Array.from(new Set(["Root", ...folders.map((f) => f.full_path)]));

  // State 1: Clean Upload Welcome Screen ("+ New Chat" / Nothing selected yet)
  if (!selected && !pendingBatch) {
    return (
      <div className="chat-workspace">
        <div className="chat-welcome-card">
          <h2>Start a New Financial Analysis</h2>
          <p className="chat-lead">
            Upload your bank statement PDF (or up to 5 accounts together). After uploading, click{" "}
            <strong>Run Analysis</strong> to generate your report and ask any questions in simple plain English.
          </p>

          <form className="chat-upload-form" onSubmit={submitUpload}>
            <div
              className={`chat-dropzone ${dragActive ? "drag-active" : ""}`}
              onDragOver={(e) => {
                e.preventDefault();
                setDragActive(true);
              }}
              onDragLeave={() => setDragActive(false)}
              onDrop={handleDrop}
            >
              <div className="metric-icon" style={{ marginBottom: 4 }}>
                <IconUpload size={22} />
              </div>
              <strong>
                {pickedFiles.length
                  ? `${pickedFiles.length} file(s) ready: ${pickedFiles.map((f) => f.name).join(", ")}`
                  : "Drag & drop 1 to 5 bank statements here"}
              </strong>
              <small>Supports PDF (including scanned PDFs), CSV, TXT, PNG, and JPG · Max 25 MB per file</small>
              <input
                type="file"
                accept=".pdf,.csv,.txt,.png,.jpg,.jpeg"
                multiple
                onChange={(e) => {
                  const list = e.target.files ? Array.from(e.target.files).slice(0, 5) : [];
                  setPickedFiles(list);
                }}
              />
            </div>

            <div className="chat-upload-options">
              <label className="field-label">
                Password (only if PDF is locked)
                <PasswordInput
                  placeholder="Leave blank if no password"
                  value={pdfPassword}
                  onChange={setPdfPassword}
                />
              </label>
              <label className="field-label">
                Save in folder
                <select value={folderName} onChange={(e) => setFolderName(e.target.value)}>
                  {folderOptions.map((f) => (
                    <option key={f} value={f}>
                      {f}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <button className="primary-button chat-big-btn" disabled={loading || readOnly || !pickedFiles.length} title={readOnly ? readOnlyReason : undefined}>
              {readOnly
                ? "Read-only access (renew to upload)"
                : loading
                  ? "Reading bank statement…"
                  : pickedFiles.length > 1
                    ? `Upload ${pickedFiles.length} Statements`
                    : "Upload Statement"}
            </button>
          </form>

          {statements.length > 0 && (
            <div className="chat-recent-box">
              <div className="chat-recent-title">Or open a saved report from history:</div>
              <div className="chat-recent-list">
                {statements.slice(0, 4).map((s) => (
                  <button
                    key={s.id}
                    type="button"
                    className="chat-recent-item"
                    onClick={() => void onOpenStatement(s.id)}
                  >
                    <span>
                      <strong>{s.filename}</strong>
                      <small>
                        {s.analyzed ? "Report Ready" : "Waiting for Analysis"} · {s.transaction_count} transactions ·{" "}
                        {fmtDate(s.created_at)}
                      </small>
                    </span>
                    <span className="muted">Open →</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    );
  }

  // State 2: Pending Multi-File Upload Batch (2 to 5 statements uploaded together)
  if (pendingBatch) {
    return (
      <div className="chat-workspace">
        <div className="chat-thread">
          <div className="chat-bubble user">
            <div className="chat-sender">You</div>
            <p>
              Uploaded <strong>{pendingBatch.names.length} bank statements</strong> for consolidated analysis:
            </p>
            <ul className="chat-file-list">
              {pendingBatch.names.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          </div>

          <div className="chat-bubble assistant">
            <div className="chat-sender">BankIntel Assistant</div>
            <p>
              All {pendingBatch.names.length} statements are uploaded and ready. Please click{" "}
              <strong>Run Combined Analysis</strong> to calculate totals across these accounts and save the report in
              your chat history.
            </p>
            <div className="chat-action-row">
              <label className="ai-toggle">
                <input
                  type="checkbox"
                  checked={includeAi}
                  onChange={(e) => setIncludeAi(e.target.checked)}
                />
                Include plain-language summary narrative
              </label>
              <div className="button-row">
                <button type="button" className="secondary-button" onClick={onNewChat} disabled={loading}>
                  Cancel
                </button>
                <button
                  type="button"
                  className="primary-button chat-big-btn"
                  onClick={() => void onRunPendingBatch()}
                  disabled={loading || readOnly}
                >
                  {readOnly ? "Read-only access" : loading ? "Generating Combined Report…" : "Run Combined Analysis"}
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>
    );
  }

  // State 3: Single or Combined Statement Conversation
  // - Pre-analysis: simple single chat view
  // - Post-analysis: automatic Split View (Chatbot LEFT, Live Report PDF RIGHT)
  const txnCount = selected!.transactions?.length ?? selected!.extraction.transactions.length;
  const flaggedCount = selected!.extraction.needs_review_count || 0;

  if (analysis) {
    return (
      <div className="claude-split-grid">
        {/* LEFT PANE: AI Chatbot & Summary */}
        <section className="panel claude-chat-pane">
          <div className="chat-header-strip">
            <div>
              <strong>{selected!.filename}</strong>
              <small className="muted">
                {selected!.source_document_names?.length
                  ? `Accounts: ${selected!.source_document_names.join(", ")}`
                  : `${bankLabel}${periodLabel ? ` · ${periodLabel}` : ""} · ${txnCount.toLocaleString()} transactions`}
              </small>
            </div>
            {!selected!.analysis_id && !readOnly && (
              <button
                type="button"
                className="secondary-button danger-btn"
                disabled={loading}
                onClick={() => void onDeleteStatement(selected!.id, selected!.filename)}
                title="Delete statement"
              >
                <IconTrash size={17} /> Delete
              </button>
            )}
          </div>

          <div className="claude-chat-stream chat-thread">
            <div className="chat-bubble assistant">
              <div className="chat-sender">BankIntel Assistant</div>
              <p>
                Report ready and saved to chat history. Balances{" "}
                <strong>
                  {analysis.balance_reconciliation_available === false
                    ? "calculated across combined accounts"
                    : analysis.reconciled
                      ? "reconciled cleanly (₹0.00 difference)"
                      : `show a difference of ${rupees(analysis.discrepancy_paise)}`}
                </strong>
                . Read the report on the right or ask questions below.
              </p>

              <div className="report-summary-card">
                <div className="report-summary-grid">
                  <div>
                    <small>Opening Balance</small>
                    <strong>{rupees(analysis.opening_balance_paise)}</strong>
                  </div>
                  <div>
                    <small>Total Money In</small>
                    <strong>{rupees(analysis.total_credits_paise)}</strong>
                  </div>
                  <div>
                    <small>Total Money Out</small>
                    <strong>{rupees(analysis.total_debits_paise)}</strong>
                  </div>
                  <div>
                    <small>Closing Balance</small>
                    <strong>{rupees(analysis.closing_balance_paise)}</strong>
                  </div>
                </div>
                {selected!.ai_insight && (
                  <div className="report-summary-note">
                    <strong>Key Notes:</strong> {selected!.ai_insight}
                  </div>
                )}
              </div>

              <div className="prompt-chips">
                {STARTER_QUESTIONS.map((q) => (
                  <button
                    key={q}
                    type="button"
                    className="prompt-chip"
                    disabled={loading}
                    onClick={() => void onQuickChat(q)}
                  >
                    {q}
                  </button>
                ))}
              </div>
            </div>

            {chat.map((turn, idx) => (
              <div key={idx} className={`chat-bubble ${turn.role === "you" ? "user" : "assistant"}`}>
                <div className="chat-sender">{turn.role === "you" ? "You" : "BankIntel Assistant"}</div>
                <p>{turn.text}</p>
              </div>
            ))}
          </div>

          <form className="chat-composer" onSubmit={handleComposerSubmit}>
            <input
              value={chatQuestion}
              onChange={(e) => setChatQuestion(e.target.value)}
              placeholder="Ask anything about this report (e.g. Why was a transaction flagged?)"
              disabled={loading}
            />
            <button className="primary-button chat-send-btn" disabled={loading || !chatQuestion.trim()}>
              <IconSend size={17} /> {loading ? "Working…" : "Send"}
            </button>
          </form>
        </section>

        {/* RIGHT PANE: Embedded PDF Report Viewer & Downloads */}
        <section className="panel claude-pdf-pane">
          <div className="report-download-bar">
            <label className="report-mode-control">
              Format
              <select value={reportMode} onChange={(e) => setReportMode(e.target.value as ReportMode)}>
                <option value="executive">Executive Report</option>
                <option value="credit">Credit Assessment</option>
                <option value="forensic">Forensic Audit</option>
              </select>
            </label>
            <div className="report-toolbar-actions">
              {pdfPreviewUrl && (
                <button
                  type="button"
                  className="secondary-button"
                  onClick={() => window.open(pdfPreviewUrl, "_blank", "noopener,noreferrer")}
                  title="Open full report in new tab"
                >
                  <IconExternal size={16} /> Open
                </button>
              )}
              <button
                type="button"
                className="primary-button"
                onClick={() =>
                  void downloadWithAuth(
                    api,
                    reportUrl,
                    `${selected!.filename.replace(/\.[^.]+$/, "")}-${reportMode}-report.pdf`
                  )
                }
              >
                <IconDownload size={16} /> Download PDF
              </button>
              <button
                type="button"
                className="secondary-button"
                onClick={() =>
                  void downloadWithAuth(
                    api,
                    selected!.analysis_id
                      ? `/local/analyses/${selected!.analysis_id}/report?format=xlsx`
                      : `/local/statements/${selected!.id}/report?format=xlsx`,
                    `${selected!.filename.replace(/\.[^.]+$/, "")}-report.xlsx`
                  )
                }
              >
                Excel
              </button>
              <button type="button" className="secondary-button" onClick={exportCsv}>
                CSV
              </button>
            </div>
          </div>

          {pdfPreviewLoading ? (
            <div className="empty-state" style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center" }}>
              Loading live PDF report…
            </div>
          ) : pdfPreviewUrl ? (
            <iframe
              className="pdf-embed-frame"
              src={`${pdfPreviewUrl}#navpanes=0&view=FitH&toolbar=1`}
              title={`BankIntel ${reportMode} PDF Report`}
            />
          ) : (
            <div className="empty-state" style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center" }}>
              Preview unavailable — click Download PDF to view the generated report.
            </div>
          )}
        </section>
      </div>
    );
  }

  return (
    <div className="chat-workspace">
      <div className="chat-header-strip">
        <div>
          <strong>{selected!.filename}</strong>
          <small className="muted">
            {selected!.source_document_names?.length
              ? `Accounts: ${selected!.source_document_names.join(", ")}`
              : `${bankLabel}${periodLabel ? ` · ${periodLabel}` : ""} · ${txnCount.toLocaleString()} transactions`}
          </small>
        </div>
        {!selected!.analysis_id && !readOnly && (
          <button
            type="button"
            className="secondary-button danger-btn"
            disabled={loading}
            onClick={() => void onDeleteStatement(selected!.id, selected!.filename)}
          >
            Delete Chat
          </button>
        )}
      </div>

      <div className="chat-thread">
        {/* Turn 1: User Uploaded Document */}
        <div className="chat-bubble user">
          <div className="chat-sender">You</div>
          <p>
            {selected!.source_document_names?.length
              ? `Uploaded ${selected!.source_document_names.length} statements: ${selected!.source_document_names.join(", ")}`
              : `Uploaded ${selected!.filename} (${txnCount.toLocaleString()} transactions detected${
                  flaggedCount > 0 ? `, ${flaggedCount} flagged for verification` : ""
                }).`}
          </p>
        </div>

        {/* Turn 2A: Waiting for user to Run Analysis */}
        <div className="chat-bubble assistant">
          <div className="chat-sender">BankIntel Assistant</div>
          <p>
            I have finished reading your bank statement. Would you like me to{" "}
            <strong>run the financial analysis</strong> and open your report alongside this chat?
          </p>
          <div className="chat-action-row">
            <label className="ai-toggle">
              <input
                type="checkbox"
                checked={includeAi}
                onChange={(e) => setIncludeAi(e.target.checked)}
              />
              Include written AI observations in report
            </label>
            <button
              type="button"
              className="primary-button chat-big-btn"
              onClick={() => void onAnalyze()}
              disabled={loading || readOnly || txnCount === 0}
              title={readOnly ? readOnlyReason : undefined}
            >
              {readOnly ? "Read-only access" : loading ? "Analyzing statement…" : "Run Analysis & Generate Report"}
            </button>
          </div>
        </div>

        {/* Saved Q&A Chat Turns */}
        {chat.map((turn, idx) => (
          <div key={idx} className={`chat-bubble ${turn.role === "you" ? "user" : "assistant"}`}>
            <div className="chat-sender">{turn.role === "you" ? "You" : "BankIntel Assistant"}</div>
            <p>{turn.text}</p>
          </div>
        ))}
      </div>

      {/* Bottom Chat Composer */}
      <form className="chat-composer" onSubmit={handleComposerSubmit}>
        <input
          value={chatQuestion}
          onChange={(e) => setChatQuestion(e.target.value)}
          placeholder="Type 'Run analysis' or click the Run Analysis button above…"
          disabled={loading || readOnly}
        />
        <button className="primary-button chat-send-btn" disabled={loading || readOnly}>
          {loading ? "Please wait…" : "Send"}
        </button>
      </form>
    </div>
  );
}
