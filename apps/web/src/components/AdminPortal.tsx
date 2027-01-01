import { FormEvent, useEffect, useMemo, useState } from "react";
import { downloadWithAuth, fmtBytes, fmtDate, rupees } from "../lib/api";
import {
  ActiveSession,
  AdminFileRow,
  AdminHealth,
  ArchiveFile,
  ArchiveRequest,
  AuditEntry,
  Company,
  CompanyUsageRow,
  GstInvoice,
  InspectedFile,
  LedgerEntry,
  ManagedUser,
  Page,
  SecurityAlert,
  SupportedBank,
  User,
} from "../types";
import { PasswordInput } from "./PasswordInput";
import { AuditRow, Badge, Metadata, Metric, Step } from "./Shared";

const ALL_PERMS = [
  { id: "platform_manage", label: "Platform & Billing" },
  { id: "file_access", label: "Audited File Access" },
  { id: "archive_retrieve", label: "Archive Retrieval" },
  { id: "security_audit", label: "Security Audit" },
];

type ApiFn = (path: string, init?: RequestInit) => Promise<Response>;

interface AdminPortalProps {
  page: Page;
  setPage: (p: Page) => void;
  user: User;
  api: ApiFn;
  onMessage: (msg: string) => void;
  onError: (err: string) => void;
  onRefreshCore: () => Promise<void>;
  companies: Company[];
  managedUsers: ManagedUser[];
  adminSummary: Record<string, any>;
  auditEntries: AuditEntry[];
}

export function AdminPortal({
  page,
  setPage,
  user,
  api,
  onMessage,
  onError,
  onRefreshCore,
  companies,
  managedUsers,
  adminSummary,
  auditEntries,
}: AdminPortalProps) {
  const perms = user.permissions || [];
  const hasPerm = (p: string) => perms.includes(p);

  const [health, setHealth] = useState<AdminHealth | null>(null);
  const [usageRows, setUsageRows] = useState<CompanyUsageRow[]>([]);
  const [ocrEngines, setOcrEngines] = useState<Record<string, number>>({});
  const [sessions, setSessions] = useState<ActiveSession[]>([]);
  const [ledger, setLedger] = useState<LedgerEntry[]>([]);
  const [invoices, setInvoices] = useState<GstInvoice[]>([]);
  const [files, setFiles] = useState<AdminFileRow[]>([]);
  const [archiveFiles, setArchiveFiles] = useState<ArchiveFile[]>([]);
  const [archiveRequests, setArchiveRequests] = useState<ArchiveRequest[]>([]);
  const [alerts, setAlerts] = useState<SecurityAlert[]>([]);
  const [supportedBanks, setSupportedBanks] = useState<SupportedBank[]>([]);
  const [busy, setBusy] = useState(false);

  // Filters & local modals
  const [companySearch, setCompanySearch] = useState("");
  const [companyStatusFilter, setCompanyStatusFilter] = useState("all");
  const [editingCompany, setEditingCompany] = useState<Company | null>(null);
  const [creditTarget, setCreditTarget] = useState<Company | null>(null);

  const [userSearch, setUserSearch] = useState("");
  const [userRoleFilter, setUserRoleFilter] = useState<"all" | "user" | "admin">("all");
  const [newUserRole, setNewUserRole] = useState<"user" | "admin">("user");
  const [newAdminPerms, setNewAdminPerms] = useState<string[]>(["platform_manage"]);
  const [issuedLicense, setIssuedLicense] = useState("");
  const [licenseModalUser, setLicenseModalUser] = useState<ManagedUser | null>(null);
  const [manageLicenseUser, setManageLicenseUser] = useState<ManagedUser | null>(null);
  const [licenseAction, setLicenseAction] = useState<"renew" | "suspend" | "revoke" | "reactivate" | "convert_to_paid" | "transfer">("renew");
  const [editingUser, setEditingUser] = useState<ManagedUser | null>(null);
  const [editUserPerms, setEditUserPerms] = useState<string[]>([]);

  // MFA state
  const [mfaSetup, setMfaSetup] = useState<{ secret: string; otpauth_uri: string; demo_current_code?: string } | null>(null);
  const [mfaCode, setMfaCode] = useState("");
  const [showMfaDisableModal, setShowMfaDisableModal] = useState(false);
  const [mfaDisablePassword, setMfaDisablePassword] = useState("");
  const [mfaDisableCode, setMfaDisableCode] = useState("");

  // Billing filters
  const [ledgerCompanyFilter, setLedgerCompanyFilter] = useState("all");
  const [ledgerTypeFilter, setLedgerTypeFilter] = useState("all");

  // Files & Archive state
  const [filesTab, setFilesTab] = useState<"active" | "archive">("active");
  const [fileSearch, setFileSearch] = useState("");
  const [fileCompanyFilter, setFileCompanyFilter] = useState("all");
  const [inspectPromptFile, setInspectPromptFile] = useState<AdminFileRow | null>(null);
  const [inspectReason, setInspectReason] = useState("");
  const [inspectUnmask, setInspectUnmask] = useState(false);
  const [inspected, setInspected] = useState<InspectedFile | null>(null);
  const [editingProfile, setEditingProfile] = useState(false);

  const [archiveReqTarget, setArchiveReqTarget] = useState<ArchiveFile | null>(null);
  const [archiveReason, setArchiveReason] = useState("");

  // Audit filters
  const [auditSearch, setAuditSearch] = useState("");
  const [auditCompanyFilter, setAuditCompanyFilter] = useState("all");
  const [selectedAudit, setSelectedAudit] = useState<AuditEntry | null>(null);

  async function loadExtendedAdminData(targetPage: Page = page, forceAll = false) {
    const errors: string[] = [];
    const fetchJson = async (label: string, path: string) => {
      try {
        const res = await api(path);
        return await res.json();
      } catch (e) {
        errors.push(`${label}: ${(e as Error).message}`);
        throw e;
      }
    };

    const tasks: Promise<void>[] = [];

    if (forceAll || targetPage === "Overview") {
      tasks.push(
        fetchJson("System health", "/local/admin/health")
          .then((h) => setHealth(h))
          .catch(() => undefined)
      );
      if (forceAll || supportedBanks.length === 0) {
        tasks.push(
          fetchJson("Supported banks", "/local/admin/supported-banks")
            .then((sb) => setSupportedBanks(sb))
            .catch(() => undefined)
        );
      }
    }

    if (forceAll || targetPage === "Reports & usage") {
      tasks.push(
        fetchJson("Usage", "/local/admin/reports-usage")
          .then((u) => {
            setUsageRows(u.companies || []);
            setOcrEngines(u.ocr_engines || {});
          })
          .catch(() => undefined)
      );
    }

    if (forceAll || targetPage === "Users & licenses") {
      tasks.push(
        fetchJson("Sessions", "/local/admin/sessions")
          .then((s) => setSessions(s))
          .catch(() => undefined)
      );
    }

    if (forceAll || targetPage === "Billing & ledger") {
      tasks.push(
        fetchJson("Ledger", "/local/admin/ledger")
          .then((l) => setLedger(l))
          .catch(() => undefined),
        fetchJson("Invoices", "/local/admin/invoices")
          .then((inv) => setInvoices(inv))
          .catch(() => undefined)
      );
    }

    if (forceAll || targetPage === "Activity") {
      tasks.push(
        fetchJson("Alerts", "/local/admin/alerts")
          .then((al) => setAlerts(al))
          .catch(() => undefined)
      );
    }

    if (forceAll || targetPage === "Files & archive") {
      if (hasPerm("file_access")) {
        tasks.push(
          fetchJson("Files", "/local/admin/files")
            .then((f) => setFiles(f))
            .catch(() => undefined)
        );
      }
      if (hasPerm("archive_retrieve")) {
        tasks.push(
          fetchJson("Archive", "/local/admin/archive")
            .then((arch) => {
              setArchiveFiles(arch.archived_files || []);
              setArchiveRequests(arch.retrieval_requests || []);
            })
            .catch(() => undefined)
        );
      }
    }

    if (tasks.length) await Promise.allSettled(tasks);

    if (errors.length) {
      onError(`Some panels could not refresh — ${errors[0]}${errors.length > 1 ? ` (+${errors.length - 1} more)` : ""}`);
    }
  }

  useEffect(() => {
    void loadExtendedAdminData(page, false);
  }, [page]);

  async function refreshAll() {
    await Promise.all([onRefreshCore(), loadExtendedAdminData(page, false)]);
  }

  // --- Company Handlers ---
  async function handleCreateCompany(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const formEl = e.currentTarget;
    const form = new FormData(formEl);
    setBusy(true);
    onError("");
    try {
      await api("/local/admin/companies", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: form.get("name"),
          gstin: form.get("gstin") || null,
          billing_mode: form.get("billing_mode"),
          operation_price_paise: Math.round(Number(form.get("op_price_inr") || 200) * 100),
          daily_token_budget: Number(form.get("daily_budget") || 200000),
          monthly_token_budget: Number(form.get("monthly_budget") || 3000000),
          notify_on_archive_retrieval: form.get("notify_archive") === "on",
          notes: form.get("notes") || null,
        }),
      });
      formEl.reset();
      await refreshAll();
      onMessage("Company tenant registered.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveCompany(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!editingCompany) return;
    const form = new FormData(e.currentTarget);
    setBusy(true);
    onError("");
    try {
      await api(`/local/admin/companies/${editingCompany.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: form.get("name"),
          status: form.get("status"),
          gstin: form.get("gstin") || null,
          billing_mode: form.get("billing_mode"),
          operation_price_paise: Math.round(Number(form.get("op_price_inr") || 200) * 100),
          daily_token_budget: Number(form.get("daily_budget") || 200000),
          monthly_token_budget: Number(form.get("monthly_budget") || 3000000),
          notify_on_archive_retrieval: form.get("notify_archive") === "on",
          notes: form.get("notes") || null,
          reason: form.get("reason") || null,
        }),
      });
      setEditingCompany(null);
      await refreshAll();
      onMessage("Company settings updated and audited.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleCreditAdjustment(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!creditTarget) return;
    const form = new FormData(e.currentTarget);
    const amountPaise = Math.round(Number(form.get("amount_inr") || 0) * 100);
    setBusy(true);
    onError("");
    try {
      await api(`/local/admin/companies/${creditTarget.id}/credits`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          entry_type: form.get("entry_type"),
          amount_paise: amountPaise,
          description: form.get("description"),
          reason: form.get("reason"),
          issue_gst_invoice: form.get("issue_gst_invoice") === "on",
          razorpay_payment_id: form.get("razorpay_payment_id") || null,
        }),
      });
      setCreditTarget(null);
      await refreshAll();
      onMessage("Ledger entry recorded and wallet balance updated.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // --- User, RBAC, MFA & License Handlers ---
  async function handleCreateUser(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const formEl = e.currentTarget;
    const form = new FormData(formEl);
    setBusy(true);
    onError("");
    try {
      await api("/local/admin/users", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: form.get("name"),
          email: form.get("email"),
          password: form.get("password"),
          phone: form.get("phone") || null,
          role: newUserRole,
          company_id: newUserRole === "user" ? form.get("company_id") : null,
          permissions: newUserRole === "admin" ? newAdminPerms : [],
        }),
      });
      formEl.reset();
      await refreshAll();
      onMessage(newUserRole === "admin" ? "Admin account created with scoped permissions." : "Customer user created. Issue a license to enable login.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveUserEdit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!editingUser) return;
    const form = new FormData(e.currentTarget);
    setBusy(true);
    onError("");
    try {
      await api(`/local/admin/users/${editingUser.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: form.get("name"),
          email: form.get("email"),
          role: editingUser.role,
          company_id: editingUser.role === "user" ? form.get("company_id") : null,
          status: form.get("status"),
          phone: form.get("phone") || null,
          password: form.get("password") || "",
          permissions: editingUser.role === "admin" ? editUserPerms : [],
          reason: form.get("reason") || "Admin user update",
        }),
      });
      setEditingUser(null);
      await refreshAll();
      onMessage("User account updated.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleIssueLicense(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!licenseModalUser || !licenseModalUser.company_id) return;
    const form = new FormData(e.currentTarget);
    const opsLimitRaw = String(form.get("operations_limit") || "").trim();
    const customPriceRaw = String(form.get("custom_price_inr") || "").trim();
    setBusy(true);
    onError("");
    try {
      const res = await api(`/local/admin/users/${licenseModalUser.id}/license`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          user_id: licenseModalUser.id,
          company_id: licenseModalUser.company_id,
          days: Number(form.get("days") || 365),
          operations_limit: opsLimitRaw ? Number(opsLimitRaw) : null,
          license_type: form.get("license_type"),
          custom_price_paise: customPriceRaw ? Math.round(Number(customPriceRaw) * 100) : null,
          reason: form.get("reason") || "Issued via Admin Portal",
        }),
      });
      const data = await res.json();
      setIssuedLicense(data.key);
      setLicenseModalUser(null);
      await refreshAll();
      onMessage("License issued. Copy the one-time key shown above.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleManageLicense(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!manageLicenseUser?.license_id) return;
    const form = new FormData(e.currentTarget);
    const opsLimitRaw = String(form.get("operations_limit") || "").trim();
    setBusy(true);
    onError("");
    try {
      await api(`/local/admin/licenses/${manageLicenseUser.license_id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action: licenseAction,
          days: Number(form.get("days") || 365),
          operations_limit: opsLimitRaw ? Number(opsLimitRaw) : null,
          target_user_id: licenseAction === "transfer" ? form.get("target_user_id") : null,
          reason: form.get("reason"),
        }),
      });
      setManageLicenseUser(null);
      await refreshAll();
      onMessage(`License action (${licenseAction}) completed and audited.`);
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleTerminateSession(sessionId: string) {
    setBusy(true);
    try {
      await api(`/local/admin/sessions/${sessionId}?reason=${encodeURIComponent("Admin terminated active session")}`, {
        method: "DELETE",
      });
      await refreshAll();
      onMessage("Session terminated.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // --- MFA Handlers ---
  async function handleMfaSetup() {
    try {
      const data = await api("/local/admin/mfa/setup", { method: "POST" }).then((r) => r.json());
      setMfaSetup(data);
    } catch (err) {
      onError((err as Error).message);
    }
  }

  async function handleMfaVerify(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    try {
      await api("/local/admin/mfa/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code: mfaCode }),
      });
      setMfaSetup(null);
      setMfaCode("");
      await refreshAll();
      onMessage("Mandatory TOTP MFA enabled for your admin account.");
    } catch (err) {
      onError((err as Error).message);
    }
  }

  async function handleMfaDisable(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    try {
      await api("/local/admin/mfa/disable", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: mfaDisablePassword, code: mfaDisableCode }),
      });
      setShowMfaDisableModal(false);
      setMfaDisablePassword("");
      setMfaDisableCode("");
      await refreshAll();
      onMessage("MFA disabled.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // --- File Inspection & Bank Profile Handlers ---
  async function handleInspectFile(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!inspectPromptFile) return;
    setBusy(true);
    onError("");
    try {
      const data: InspectedFile = await api(`/local/admin/files/${inspectPromptFile.id}/inspect`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: inspectReason, unmask_account: inspectUnmask }),
      }).then((r) => r.json());
      setInspected(data);
      setInspectPromptFile(null);
      setEditingProfile(false);
      await refreshAll();
      onMessage("File accessed and recorded in append-only audit log.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveBankProfile(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!inspected) return;
    const form = new FormData(e.currentTarget);
    setBusy(true);
    onError("");
    try {
      const res = await api(`/local/admin/files/${inspected.id}/bank-profile`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          account_holder: form.get("account_holder"),
          bank_name: form.get("bank_name"),
          branch_name: form.get("branch_name"),
          ifsc_code: form.get("ifsc_code"),
          account_type: form.get("account_type"),
          statement_period: form.get("statement_period"),
          reason: form.get("reason"),
        }),
      }).then((r) => r.json());
      setInspected({ ...inspected, bank_metadata: { ...inspected.bank_metadata, ...res.bank_metadata } });
      setEditingProfile(false);
      await refreshAll();
      onMessage("Bank profile metadata corrected with before/after audit trail.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // --- Archive Vault Handlers ---
  async function handleRequestArchive(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!archiveReqTarget) return;
    setBusy(true);
    onError("");
    try {
      await api(`/local/admin/archive/${archiveReqTarget.id}/request`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: archiveReason }),
      });
      setArchiveReqTarget(null);
      setArchiveReason("");
      await refreshAll();
      onMessage("Archive retrieval requested. A second admin approver must approve (two-person rule).");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDecideArchive(req: ArchiveRequest, decision: "approved" | "rejected") {
    setBusy(true);
    onError("");
    try {
      await api(`/local/admin/archive/requests/${req.id}/decide`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision, reason: `${decision} by ${user.email}` }),
      });
      await refreshAll();
      onMessage(`Archive retrieval request ${decision}.`);
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleRestoreArchive(statementId: string) {
    setBusy(true);
    onError("");
    try {
      await api(`/local/admin/archive/${statementId}/restore`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason: "Restored after two-person approval" }),
      });
      await refreshAll();
      onMessage("Statement restored to customer active workspace.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleEraseArchive(statementId: string) {
    if (!window.confirm("Permanently erase this statement and all extracted transactions? This cannot be undone.")) return;
    setBusy(true);
    onError("");
    try {
      await api(`/local/admin/archive/${statementId}/erase?reason=${encodeURIComponent("Retention purge / verified erasure")}`, {
        method: "DELETE",
      });
      await refreshAll();
      onMessage("Statement permanently erased.");
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // --- Filtered Datasets ---
  const filteredCompanies = useMemo(
    () =>
      companies.filter((c) => {
        if (companyStatusFilter !== "all" && c.status !== companyStatusFilter) return false;
        if (companySearch && !c.name.toLowerCase().includes(companySearch.toLowerCase()) && !(c.gstin || "").toLowerCase().includes(companySearch.toLowerCase()))
          return false;
        return true;
      }),
    [companies, companySearch, companyStatusFilter]
  );

  const filteredUsers = useMemo(
    () =>
      managedUsers.filter((u) => {
        if (userRoleFilter !== "all" && u.role !== userRoleFilter) return false;
        if (
          userSearch &&
          !u.name.toLowerCase().includes(userSearch.toLowerCase()) &&
          !u.email.toLowerCase().includes(userSearch.toLowerCase()) &&
          !(u.company_name || "").toLowerCase().includes(userSearch.toLowerCase())
        )
          return false;
        return true;
      }),
    [managedUsers, userRoleFilter, userSearch]
  );

  const filteredLedger = useMemo(
    () =>
      ledger.filter((l) => {
        if (ledgerCompanyFilter !== "all" && l.company_id !== ledgerCompanyFilter) return false;
        if (ledgerTypeFilter !== "all" && l.entry_type !== ledgerTypeFilter) return false;
        return true;
      }),
    [ledger, ledgerCompanyFilter, ledgerTypeFilter]
  );

  const filteredFiles = useMemo(
    () =>
      files.filter((f) => {
        if (fileCompanyFilter !== "all" && f.company_id !== fileCompanyFilter) return false;
        if (
          fileSearch &&
          !f.filename.toLowerCase().includes(fileSearch.toLowerCase()) &&
          !(f.bank_name || "").toLowerCase().includes(fileSearch.toLowerCase()) &&
          !(f.company_name || "").toLowerCase().includes(fileSearch.toLowerCase())
        )
          return false;
        return true;
      }),
    [files, fileCompanyFilter, fileSearch]
  );

  const filteredAudit = useMemo(
    () =>
      auditEntries.filter((e) => {
        if (auditCompanyFilter !== "all" && e.company_id !== auditCompanyFilter) return false;
        if (
          auditSearch &&
          !e.action.toLowerCase().includes(auditSearch.toLowerCase()) &&
          !(e.reason || "").toLowerCase().includes(auditSearch.toLowerCase()) &&
          !e.actor_id.toLowerCase().includes(auditSearch.toLowerCase())
        )
          return false;
        return true;
      }),
    [auditEntries, auditCompanyFilter, auditSearch]
  );

  function exportCompaniesCsv() {
    const header = "id,name,status,gstin,billing_mode,operation_price_inr,credit_balance_inr,users,statements\n";
    const rows = filteredCompanies
      .map(
        (c) =>
          `"${c.id}","${c.name.replace(/"/g, '""')}",${c.status},"${c.gstin || ""}",${c.billing_mode},${(c.operation_price_paise / 100).toFixed(2)},${(c.credit_balance_paise / 100).toFixed(2)},${c.users},${c.statements}`
      )
      .join("\n");
    const blob = new Blob([header + rows], { type: "text/csv" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "bankintel-companies.csv";
    a.click();
    URL.revokeObjectURL(url);
  }

  return (
    <>
      {/* 1. OVERVIEW */}
      {page === "Overview" && (
        <>
          <div className="metrics-grid admin-metrics-6">
            <Metric
              title="Companies"
              value={String(adminSummary.companies ?? 0)}
              detail={`${adminSummary.active_companies ?? 0} active · ${adminSummary.suspended_companies ?? 0} suspended`}
              icon="▦"
              tone="blue"
            />
            <Metric
              title="Users & sessions"
              value={`${adminSummary.active_users ?? 0} / ${adminSummary.users ?? 0}`}
              detail={`${adminSummary.active_sessions ?? 0} active session(s)`}
              icon="◉"
              tone="violet"
            />
            <Metric
              title="Active licenses"
              value={String(adminSummary.licenses ?? 0)}
              detail={`${adminSummary.trial_licenses ?? 0} trial · ${adminSummary.expiring_licenses ?? 0} expiring · ${adminSummary.expired_licenses ?? 0} expired`}
              icon="◇"
              tone="green"
            />
            <Metric
              title="Statements & vault"
              value={String(adminSummary.active_statements ?? 0)}
              detail={`${adminSummary.analyses_count ?? 0} combined · ${adminSummary.archived_statements ?? 0} archived`}
              icon="▤"
              tone="blue"
            />
            <Metric
              title="GST invoiced revenue"
              value={rupees(adminSummary.total_revenue_paise ?? 0)}
              detail={`Wallet pool: ${rupees(adminSummary.total_credits_paise ?? 0)}`}
              icon="₹"
              tone="green"
            />
            <Metric
              title="Security & AI spend"
              value={`${adminSummary.open_alerts ?? 0} alerts`}
              detail={`${(adminSummary.total_tokens_used ?? 0).toLocaleString()} tokens · ₹${adminSummary.total_ai_cost_inr ?? 0}`}
              icon="!"
              tone={(adminSummary.open_alerts ?? 0) > 0 ? "amber" : "violet"}
            />
          </div>

          {health && (
            <section className="panel health-strip">
              <div className="health-item">
                <small>Environment</small>
                <Badge label={health.environment} tone={health.environment === "production" ? "green" : "blue"} />
              </div>
              <div className="health-item">
                <small>Database</small>
                <strong>{health.database.driver} ({health.database.size_kb} KB)</strong>
              </div>
              <div className="health-item">
                <small>AI Privacy Gateway</small>
                <strong>{health.ai_gateway.provider}</strong>
              </div>
              <div className="health-item">
                <small>Razorpay Gateway</small>
                <Badge label={health.payments.mode} tone={health.payments.mode === "live" ? "green" : "amber"} />
              </div>
              <div className="health-item">
                <small>Review Queue</small>
                <strong>{health.review_queue_documents} doc(s)</strong>
              </div>
              <div className="health-item">
                <small>Storage Free</small>
                <strong>{health.storage.free_gb} GB · {health.storage.retention_days}d archive</strong>
              </div>
            </section>
          )}

          <div className="content-grid">
            <section className="panel">
              <div className="panel-heading">
                <div>
                  <h2>Operational controls & attention queue</h2>
                  <p>Items requiring admin action before client operations</p>
                </div>
                <button className="text-button" onClick={() => void refreshAll()}>
                  Refresh metrics ↻
                </button>
              </div>
              <div className="step-list">
                <Step
                  number="01"
                  title="Expiring & expired licenses"
                  detail={`${adminSummary.expiring_licenses ?? 0} expiring in 30d · ${adminSummary.expired_licenses ?? 0} expired`}
                  done={(adminSummary.expiring_licenses ?? 0) === 0 && (adminSummary.expired_licenses ?? 0) === 0}
                />
                <Step
                  number="02"
                  title="Two-person archive approvals"
                  detail={`${adminSummary.pending_archive_requests ?? 0} pending retrieval request(s)`}
                  done={(adminSummary.pending_archive_requests ?? 0) === 0}
                />
                <Step
                  number="03"
                  title="Admin MFA compliance"
                  detail={user.mfa_enabled ? "TOTP MFA is enabled on your account" : "Enable TOTP MFA in Users & licenses"}
                  done={Boolean(user.mfa_enabled)}
                />
                <Step
                  number="04"
                  title="Security & operational alerts"
                  detail={`${adminSummary.open_alerts ?? 0} unacknowledged alert(s)`}
                  done={(adminSummary.open_alerts ?? 0) === 0}
                />
              </div>
              <div className="button-row" style={{ marginTop: 16 }}>
                <button className="secondary-button" onClick={() => setPage("Companies")}>Manage Companies</button>
                <button className="secondary-button" onClick={() => setPage("Users & licenses")}>Users & MFA</button>
                <button className="secondary-button" onClick={() => setPage("Files & archive")}>Files & Archive</button>
                <button className="primary-button" onClick={() => setPage("Activity")}>Audit & Alerts</button>
              </div>
            </section>

            <section className="panel">
              <div className="panel-heading">
                <div>
                  <h2>Recent admin activity</h2>
                  <p>Append-only tamper-resistant trail</p>
                </div>
                <button className="text-button" onClick={() => setPage("Activity")}>
                  Full log →
                </button>
              </div>
              {auditEntries.length ? (
                auditEntries.slice(0, 7).map((entry) => <AuditRow key={entry.id} entry={entry} />)
              ) : (
                <p className="muted empty-list">No administrative activity recorded yet.</p>
              )}
            </section>
          </div>

          <section className="panel" style={{ marginTop: 18 }}>
            <div className="panel-heading">
              <div>
                <h2>Supported banks &amp; OCR profiles</h2>
                <p>Live statement parsers registered in the Python extraction engine ({supportedBanks.length} profiles)</p>
              </div>
              <Badge label={`${supportedBanks.filter((b) => b.profile_id !== "GENERIC_V1").length} named banks + fallback`} tone="blue" />
            </div>
            <div className="table-wrap">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Bank name</th>
                    <th>Profile ID</th>
                    <th>IFSC prefix</th>
                    <th>Parser type</th>
                    <th>Date formats</th>
                  </tr>
                </thead>
                <tbody>
                  {supportedBanks.map((bank) => (
                    <tr key={bank.profile_id}>
                      <td><strong>{bank.bank_name}</strong></td>
                      <td><code>{bank.profile_id}</code></td>
                      <td>{bank.ifsc_prefix ? <code>{bank.ifsc_prefix}</code> : <span className="muted">—</span>}</td>
                      <td>
                        <Badge
                          label={bank.parser_mode}
                          tone={bank.parser_mode.startsWith("Dedicated") ? "green" : bank.profile_id === "GENERIC_V1" ? "amber" : "blue"}
                        />
                      </td>
                      <td className="muted" style={{ fontSize: 12 }}>{bank.date_formats.join(", ")}</td>
                    </tr>
                  ))}
                  {!supportedBanks.length && (
                    <tr>
                      <td colSpan={5} className="muted">Loading supported bank profiles...</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      {/* 2. COMPANIES */}
      {page === "Companies" && (
        <div className="admin-stack">
          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>Register tenant company</h2>
                <p>Configure GSTIN, billing mode (prepaid/postpaid), ₹200 default per-operation price, and token budgets</p>
              </div>
            </div>
            <form className="admin-grid-form" onSubmit={handleCreateCompany}>
              <label className="field-label">
                Company name
                <input name="name" placeholder="Acme FinTech Pvt Ltd" required />
              </label>
              <label className="field-label">
                GSTIN (optional)
                <input name="gstin" placeholder="29AABCA1234F1Z5" maxLength={15} />
              </label>
              <label className="field-label">
                Billing mode
                <select name="billing_mode" defaultValue="prepaid">
                  <option value="prepaid">Prepaid credits</option>
                  <option value="postpaid">Postpaid invoicing</option>
                </select>
              </label>
              <label className="field-label">
                Operation price (INR)
                <input name="op_price_inr" type="number" min="0" step="1" defaultValue="200" required />
              </label>
              <label className="field-label">
                Daily AI token budget
                <input name="daily_budget" type="number" min="1000" defaultValue="200000" required />
              </label>
              <label className="field-label">
                Monthly AI token budget
                <input name="monthly_budget" type="number" min="1000" defaultValue="3000000" required />
              </label>
              <label className="field-label" style={{ gridColumn: "1 / -1" }}>
                Contract / notes
                <input name="notes" placeholder="Onboarding notes, SLA tier, or custom terms" />
              </label>
              <label className="ai-toggle">
                <input type="checkbox" name="notify_archive" defaultChecked /> Notify company admin on archive retrieval
              </label>
              <div className="button-row">
                <button className="primary-button" disabled={busy || !hasPerm("platform_manage")}>
                  Create company
                </button>
              </div>
            </form>
          </section>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>Registered companies ({filteredCompanies.length})</h2>
                <p>Each tenant is strictly isolated by company ID</p>
              </div>
              <div className="filter-bar">
                <input
                  className="search-input"
                  placeholder="Search name or GSTIN…"
                  value={companySearch}
                  onChange={(e) => setCompanySearch(e.target.value)}
                />
                <select value={companyStatusFilter} onChange={(e) => setCompanyStatusFilter(e.target.value)}>
                  <option value="all">All statuses</option>
                  <option value="active">Active</option>
                  <option value="suspended">Suspended</option>
                </select>
                <button className="secondary-button" onClick={exportCompaniesCsv}>Export CSV</button>
              </div>
            </div>
            <div className="table-wrap" style={{ marginTop: 14 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Company</th>
                    <th>GSTIN</th>
                    <th>Status</th>
                    <th>Billing</th>
                    <th>Op Price</th>
                    <th>Wallet Balance</th>
                    <th>Users / Docs</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredCompanies.map((c) => (
                    <tr key={c.id}>
                      <td>
                        <strong>{c.name}</strong>
                        <br />
                        <small className="muted">{c.id}</small>
                      </td>
                      <td>{c.gstin || "—"}</td>
                      <td><Badge label={c.status} /></td>
                      <td><Badge label={c.billing_mode} /></td>
                      <td>{rupees(c.operation_price_paise)}</td>
                      <td><strong>{rupees(c.credit_balance_paise)}</strong></td>
                      <td>{c.users} users · {c.statements} docs</td>
                      <td>
                        <div className="button-row">
                          <button className="secondary-button" onClick={() => setCreditTarget(c)}>Credits / Refund</button>
                          <button className="secondary-button" onClick={() => setEditingCompany(c)}>Edit & Override</button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}

      {/* 3. USERS, RBAC, MFA & LICENSES */}
      {page === "Users & licenses" && (
        <div className="admin-stack">
          <div className="content-grid">
            <section className="panel">
              <div className="panel-heading">
                <div>
                  <h2>Create user or privileged admin</h2>
                  <p>Separated admin permissions; super-admin does not grant invisible file access</p>
                </div>
              </div>
              <form className="admin-grid-form" onSubmit={handleCreateUser}>
                <label className="field-label">
                  Account role
                  <select value={newUserRole} onChange={(e) => setNewUserRole(e.target.value as "user" | "admin")}>
                    <option value="user">Customer user</option>
                    <option value="admin">Platform administrator</option>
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
                  Temporary password (min 10 chars)
                  <PasswordInput name="password" placeholder="Enter temporary password" minLength={10} required autoComplete="new-password" />
                </label>
                {newUserRole === "user" ? (
                  <label className="field-label">
                    Company
                    <select name="company_id" required>
                      <option value="">Select company</option>
                      {companies.map((c) => (
                        <option key={c.id} value={c.id}>{c.name}</option>
                      ))}
                    </select>
                  </label>
                ) : (
                  <div className="field-label" style={{ gridColumn: "1 / -1" }}>
                    Admin RBAC permissions
                    <div className="perm-grid">
                      {ALL_PERMS.map((p) => (
                        <label key={p.id} className="ai-toggle">
                          <input
                            type="checkbox"
                            checked={newAdminPerms.includes(p.id)}
                            onChange={(e) =>
                              setNewAdminPerms((prev) => (e.target.checked ? [...prev, p.id] : prev.filter((x) => x !== p.id)))
                            }
                          />
                          {p.label}
                        </label>
                      ))}
                    </div>
                  </div>
                )}
                <div className="button-row" style={{ gridColumn: "1 / -1" }}>
                  <button className="primary-button" disabled={busy || !hasPerm("platform_manage")}>Create account</button>
                </div>
              </form>
            </section>

            <section className="panel">
              <div className="panel-heading">
                <div>
                  <h2>Admin MFA security (TOTP)</h2>
                  <p>Mandatory MFA safeguard for privileged accounts</p>
                </div>
                <Badge label={user.mfa_enabled ? "MFA Enabled" : "MFA Not Set"} tone={user.mfa_enabled ? "green" : "amber"} />
              </div>
              <div style={{ marginTop: 14 }}>
                <p className="muted">
                  Signed in as <strong>{user.email}</strong>. Permissions:{" "}
                  {perms.length ? perms.join(", ") : "None"}
                </p>
                {!user.mfa_enabled ? (
                  !mfaSetup ? (
                    <button className="primary-button" onClick={() => void handleMfaSetup()}>
                      Setup TOTP Authenticator
                    </button>
                  ) : (
                    <form className="upload-form" onSubmit={handleMfaVerify}>
                      <div className="credential-hint" style={{ marginTop: 0 }}>
                        <strong>Authenticator Secret</strong>
                        <code>{mfaSetup.secret}</code>
                        {mfaSetup.demo_current_code && (
                          <small>Current verification code (local dev only): <b>{mfaSetup.demo_current_code}</b></small>
                        )}
                      </div>
                      <label className="field-label">
                        Enter 6-digit code from Authenticator
                        <input value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} pattern="[0-9]{6}" required />
                      </label>
                      <button className="primary-button">Verify & Enable MFA</button>
                    </form>
                  )
                ) : (
                  <button className="secondary-button" onClick={() => setShowMfaDisableModal(true)}>
                    Reset / Disable MFA
                  </button>
                )}
              </div>
            </section>
          </div>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>Users, RBAC & license directory ({filteredUsers.length})</h2>
                <p>One license per customer identity · One active session across web & desktop</p>
              </div>
              <div className="filter-bar">
                <input
                  className="search-input"
                  placeholder="Search user, email, company…"
                  value={userSearch}
                  onChange={(e) => setUserSearch(e.target.value)}
                />
                <select value={userRoleFilter} onChange={(e) => setUserRoleFilter(e.target.value as "all" | "user" | "admin")}>
                  <option value="all">All roles</option>
                  <option value="user">Customer users</option>
                  <option value="admin">Admins</option>
                </select>
              </div>
            </div>

            {issuedLicense && (
              <div className="notice success-notice" style={{ marginTop: 12 }}>
                <span>
                  Copy this one-time license key now (stored hashed; never shown again): <strong>{issuedLicense}</strong>
                </span>
                <button onClick={() => setIssuedLicense("")}>Dismiss</button>
              </div>
            )}

            <div className="table-wrap" style={{ marginTop: 14 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>User</th>
                    <th>Role / Company</th>
                    <th>Status & MFA</th>
                    <th>License & Type</th>
                    <th>Usage / Expiry</th>
                    <th>Sessions</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredUsers.map((u) => (
                    <tr key={u.id}>
                      <td>
                        <strong>{u.name}</strong>
                        <br />
                        <small className="muted">{u.email}</small>
                      </td>
                      <td>
                        <Badge label={u.role} tone={u.role === "admin" ? "blue" : "slate"} />
                        <div style={{ marginTop: 4 }}>
                          <small>{u.role === "admin" ? u.permissions.join(", ") || "—" : u.company_name || "—"}</small>
                        </div>
                      </td>
                      <td>
                        <Badge label={u.status} />
                        {u.role === "admin" && (
                          <div style={{ marginTop: 4 }}>
                            <Badge label={u.mfa_enabled ? "MFA On" : "No MFA"} tone={u.mfa_enabled ? "green" : "amber"} />
                          </div>
                        )}
                      </td>
                      <td>
                        {u.role === "user" ? (
                          u.license_status ? (
                            <>
                              <Badge label={u.license_status} /> <Badge label={u.license_type || "standard"} />
                              <br />
                              <small className="muted">Key ••••{u.key_last4}</small>
                            </>
                          ) : (
                            <span className="muted">Not issued</span>
                          )
                        ) : (
                          "—"
                        )}
                      </td>
                      <td>
                        {u.role === "user" && u.license_status ? (
                          <>
                            <small>{u.operations_used ?? 0} / {u.operations_limit ?? "∞"} ops</small>
                            <br />
                            <small className="muted">Exp {u.expires_at ? new Date(u.expires_at).toLocaleDateString() : "—"}</small>
                          </>
                        ) : (
                          <small className="muted">{u.last_login ? `Login ${fmtDate(u.last_login)}` : "Never logged in"}</small>
                        )}
                      </td>
                      <td>{u.active_sessions ?? 0} active</td>
                      <td>
                        <div className="button-row">
                          <button
                            className="secondary-button"
                            onClick={() => {
                              setEditingUser(u);
                              setEditUserPerms(u.permissions || []);
                            }}
                          >
                            Edit
                          </button>
                          {u.role === "user" && (
                            <>
                              <button className="secondary-button" onClick={() => setLicenseModalUser(u)}>
                                {u.license_id ? "Replace Key" : "Issue License"}
                              </button>
                              {u.license_id && (
                                <button
                                  className="secondary-button"
                                  onClick={() => {
                                    setManageLicenseUser(u);
                                    setLicenseAction("renew");
                                  }}
                                >
                                  Lifecycle
                                </button>
                              )}
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>Active sessions across Web & Desktop ({sessions.length})</h2>
                <p>Single-session enforcement revokes prior tokens automatically</p>
              </div>
            </div>
            {sessions.length ? (
              <div className="table-wrap" style={{ marginTop: 12 }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>User</th>
                      <th>Company</th>
                      <th>Client</th>
                      <th>Signed In</th>
                      <th>Last Seen</th>
                      <th>Action</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sessions.map((s) => (
                      <tr key={s.id}>
                        <td>{s.name} ({s.email})</td>
                        <td>{s.company_name || "Platform"}</td>
                        <td><Badge label={s.client_type} tone="blue" /></td>
                        <td>{fmtDate(s.created_at)}</td>
                        <td>{fmtDate(s.last_seen_at)}</td>
                        <td>
                          <button className="secondary-button" onClick={() => void handleTerminateSession(s.id)}>
                            Force Sign Out
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="muted empty-list">No active sessions.</p>
            )}
          </section>
        </div>
      )}

      {/* 4. BILLING, LEDGER & GST INVOICES */}
      {page === "Billing & ledger" && (
        <div className="admin-stack">
          <div className="metrics-grid">
            <Metric title="Total GST invoiced" value={rupees(adminSummary.total_revenue_paise ?? 0)} detail={`${invoices.length} invoice(s)`} icon="₹" tone="green" />
            <Metric title="Prepaid wallet pool" value={rupees(adminSummary.total_credits_paise ?? 0)} detail="Across all tenants" icon="◉" tone="blue" />
            <Metric title="Ledger entries" value={String(ledger.length)} detail="Append-only immutable log" icon="▤" tone="violet" />
            <Metric
              title="Licensing model"
              value="Annual Plan"
              detail="Custom & annual subscriptions"
              icon="⚙"
              tone="amber"
            />
          </div>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>Append-only financial ledger</h2>
                <p>Idempotent record of top-ups, operation charges, refunds, waivers, and adjustments</p>
              </div>
              <div className="filter-bar">
                <select value={ledgerCompanyFilter} onChange={(e) => setLedgerCompanyFilter(e.target.value)}>
                  <option value="all">All companies</option>
                  {companies.map((c) => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </select>
                <select value={ledgerTypeFilter} onChange={(e) => setLedgerTypeFilter(e.target.value)}>
                  <option value="all">All entry types</option>
                  <option value="topup">Top-up</option>
                  <option value="charge">Charge</option>
                  <option value="refund">Refund</option>
                  <option value="waiver">Waiver</option>
                  <option value="adjustment">Adjustment</option>
                </select>
              </div>
            </div>
            <div className="table-wrap" style={{ marginTop: 14 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Timestamp</th>
                    <th>Company</th>
                    <th>Type</th>
                    <th>Amount</th>
                    <th>Description</th>
                    <th>Idempotency / Ref</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredLedger.map((entry) => (
                    <tr key={entry.id}>
                      <td>{fmtDate(entry.created_at)}</td>
                      <td>{entry.company_name || entry.company_id}</td>
                      <td><Badge label={entry.entry_type} /></td>
                      <td><strong>{rupees(entry.amount_paise)}</strong></td>
                      <td>{entry.description}</td>
                      <td><small className="muted">{entry.idempotency_key}</small></td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>GST Tax Invoices (SAC 998314)</h2>
                <p>Generated on verified top-ups and credit settlements</p>
              </div>
            </div>
            <div className="table-wrap" style={{ marginTop: 14 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Invoice #</th>
                    <th>Company</th>
                    <th>GSTIN</th>
                    <th>Subtotal</th>
                    <th>CGST + SGST (18%)</th>
                    <th>Total</th>
                    <th>Issued</th>
                    <th>PDF</th>
                  </tr>
                </thead>
                <tbody>
                  {invoices.map((inv) => (
                    <tr key={inv.id}>
                      <td><strong>{inv.invoice_number}</strong></td>
                      <td>{inv.company_name || inv.company_id}</td>
                      <td>{inv.company_gstin || "B2C"}</td>
                      <td>{rupees(inv.subtotal_paise)}</td>
                      <td>{rupees(inv.cgst_paise + inv.sgst_paise + inv.igst_paise)}</td>
                      <td><strong>{rupees(inv.total_paise)}</strong></td>
                      <td>{fmtDate(inv.issued_at)}</td>
                      <td>
                        <button
                          className="secondary-button"
                          onClick={() => void downloadWithAuth(api, `/local/admin/invoices/${inv.id}/pdf`, `${inv.invoice_number}.pdf`)}
                        >
                          Download PDF
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}

      {/* 5. AUDITED FILES, BANK PROFILE EXTRACTOR & 2-PERSON ARCHIVE VAULT */}
      {page === "Files & archive" && (
        <div className="admin-stack">
          <div className="subtabs">
            <button className={filesTab === "active" ? "active" : ""} onClick={() => setFilesTab("active")}>
              Active Customer Files & Bank Profile Extractor ({files.length})
            </button>
            <button className={filesTab === "archive" ? "active" : ""} onClick={() => setFilesTab("archive")}>
              Archive Vault & Two-Person Approval ({archiveFiles.length})
            </button>
          </div>

          {filesTab === "active" && (
            <>
              {!hasPerm("file_access") ? (
                <div className="notice error-notice">Your admin role does not include the `file_access` permission.</div>
              ) : (
                <section className="panel">
                  <div className="panel-heading">
                    <div>
                      <h2>Customer files (reason-audited access)</h2>
                      <p>Viewing or unmasking bank account numbers requires a recorded reason</p>
                    </div>
                    <div className="filter-bar">
                      <input
                        className="search-input"
                        placeholder="Search file, bank, company…"
                        value={fileSearch}
                        onChange={(e) => setFileSearch(e.target.value)}
                      />
                      <select value={fileCompanyFilter} onChange={(e) => setFileCompanyFilter(e.target.value)}>
                        <option value="all">All companies</option>
                        {companies.map((c) => (
                          <option key={c.id} value={c.id}>{c.name}</option>
                        ))}
                      </select>
                    </div>
                  </div>
                  <div className="table-wrap" style={{ marginTop: 14 }}>
                    <table className="data-table">
                      <thead>
                        <tr>
                          <th>Filename</th>
                          <th>Company / Owner</th>
                          <th>Bank & Masked Acct</th>
                          <th>Rows / Review</th>
                          <th>Billing</th>
                          <th>Uploaded</th>
                          <th>Actions</th>
                        </tr>
                      </thead>
                      <tbody>
                        {filteredFiles.map((f) => (
                          <tr key={f.id}>
                            <td>
                              <strong>{f.filename}</strong>
                              <br />
                              <small className="muted">{fmtBytes(f.file_size_bytes)} · Folder: {f.folder_name}</small>
                            </td>
                            <td>
                              {f.company_name}
                              <br />
                              <small className="muted">{f.owner_email}</small>
                            </td>
                            <td>
                              {f.bank_name || "—"}
                              <br />
                              <small className="muted">{f.account_number_masked || "****"}</small>
                            </td>
                            <td>{f.transaction_count} txns · {f.needs_review_count} flagged</td>
                            <td><Badge label={f.billing_status} /></td>
                            <td>{fmtDate(f.created_at)}</td>
                            <td>
                              <button
                                className="secondary-button"
                                onClick={() => {
                                  setInspectPromptFile(f);
                                  setInspectReason("");
                                  setInspectUnmask(false);
                                }}
                              >
                                Inspect Bank Profile
                              </button>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </section>
              )}

              {inspected && (
                <section className="panel">
                  <div className="panel-heading">
                    <div>
                      <h2>Bank Profile Extractor — {inspected.filename}</h2>
                      <p>100% inside BankIntel infrastructure · {inspected.page_count} page(s) · {inspected.ocr_engine}</p>
                    </div>
                    <div className="button-row">
                      <button className="secondary-button" onClick={() => setEditingProfile((v) => !v)}>
                        {editingProfile ? "Cancel Edit" : "Correct Bank Profile"}
                      </button>
                      <button
                        className="primary-button"
                        onClick={() =>
                          void downloadWithAuth(
                            api,
                            `/local/admin/files/${inspected.id}/bank-profile-pdf?reason=${encodeURIComponent(inspectReason || "Admin Bank Details PDF export")}`,
                            `bank-profile-${inspected.id.slice(0, 8)}.pdf`
                          )
                        }
                      >
                        Download Bank Details PDF
                      </button>
                    </div>
                  </div>
                  <Metadata metadata={inspected.bank_metadata} />
                  {inspected.tamper_signals.length > 0 && (
                    <ul className="issue-list">
                      {inspected.tamper_signals.map((sig, i) => (
                        <li key={i}><b>Observation</b> · {sig}</li>
                      ))}
                    </ul>
                  )}
                  {editingProfile && (
                    <form className="admin-grid-form" style={{ marginTop: 14 }} onSubmit={handleSaveBankProfile}>
                      <label className="field-label">
                        Account holder
                        <input name="account_holder" defaultValue={String(inspected.bank_metadata.account_holder || "")} />
                      </label>
                      <label className="field-label">
                        Bank name
                        <input name="bank_name" defaultValue={String(inspected.bank_metadata.bank_name || "")} />
                      </label>
                      <label className="field-label">
                        Branch
                        <input name="branch_name" defaultValue={String(inspected.bank_metadata.branch_name || "")} />
                      </label>
                      <label className="field-label">
                        IFSC code
                        <input name="ifsc_code" defaultValue={String(inspected.bank_metadata.ifsc_code || "")} />
                      </label>
                      <label className="field-label">
                        Account type
                        <input name="account_type" defaultValue={String(inspected.bank_metadata.account_type || "")} />
                      </label>
                      <label className="field-label">
                        Statement period
                        <input name="statement_period" defaultValue={String(inspected.bank_metadata.statement_period || "")} />
                      </label>
                      <label className="field-label" style={{ gridColumn: "1 / -1" }}>
                        Correction reason (audited)
                        <input name="reason" placeholder="Reason for correcting bank profile record" required minLength={4} />
                      </label>
                      <button className="primary-button" disabled={busy}>Save correction</button>
                    </form>
                  )}
                </section>
              )}
            </>
          )}

          {filesTab === "archive" && (
            <>
              {!hasPerm("archive_retrieve") ? (
                <div className="notice error-notice">Your admin role does not include the `archive_retrieve` permission.</div>
              ) : (
                <>
                  <section className="panel">
                    <div className="panel-heading">
                      <div>
                        <h2>Customer-deleted Archive Vault (1-year retention)</h2>
                        <p>Retrievals require a recorded reason and a second admin approver (two-person rule)</p>
                      </div>
                    </div>
                    <div className="table-wrap" style={{ marginTop: 14 }}>
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>Filename</th>
                            <th>Company</th>
                            <th>State</th>
                            <th>Archived At</th>
                            <th>Auto-Erasure Date</th>
                            <th>Actions</th>
                          </tr>
                        </thead>
                        <tbody>
                          {archiveFiles.map((a) => (
                            <tr key={a.id}>
                              <td><strong>{a.filename}</strong><br /><small className="muted">{a.owner_email}</small></td>
                              <td>{a.company_name}</td>
                              <td><Badge label={a.deletion_state} /></td>
                              <td>{fmtDate(a.deleted_at)}</td>
                              <td>{fmtDate(a.archive_expires_at)}</td>
                              <td>
                                {a.deletion_state !== "erased" && (
                                  <div className="button-row">
                                    <button
                                      className="secondary-button"
                                      onClick={() => {
                                        setArchiveReqTarget(a);
                                        setArchiveReason("");
                                      }}
                                    >
                                      Request Retrieval
                                    </button>
                                    <button className="secondary-button" onClick={() => void handleRestoreArchive(a.id)}>
                                      Restore
                                    </button>
                                    <button className="secondary-button danger-btn" onClick={() => void handleEraseArchive(a.id)}>
                                      Erase Now
                                    </button>
                                  </div>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>

                  <section className="panel">
                    <div className="panel-heading">
                      <div>
                        <h2>Two-person retrieval approval queue ({archiveRequests.length})</h2>
                        <p>Approver must be a different admin from the requester ({user.email})</p>
                      </div>
                    </div>
                    <div className="table-wrap" style={{ marginTop: 14 }}>
                      <table className="data-table">
                        <thead>
                          <tr>
                            <th>File / Company</th>
                            <th>Requested By</th>
                            <th>Reason</th>
                            <th>Status</th>
                            <th>Approver</th>
                            <th>Actions / Short-Lived Link</th>
                          </tr>
                        </thead>
                        <tbody>
                          {archiveRequests.map((req) => (
                            <tr key={req.id}>
                              <td><strong>{req.filename}</strong><br /><small className="muted">{req.company_name}</small></td>
                              <td>{req.requested_by_email || req.requested_by}</td>
                              <td>{req.reason}</td>
                              <td><Badge label={req.approval_status} /></td>
                              <td>{req.approved_by_email || "Pending"}</td>
                              <td>
                                {req.approval_status === "pending" && (
                                  <div className="button-row">
                                    <button
                                      className="primary-button"
                                      disabled={req.requested_by === user.id || busy}
                                      title={req.requested_by === user.id ? "Two-person rule: another admin must approve" : "Approve retrieval"}
                                      onClick={() => void handleDecideArchive(req, "approved")}
                                    >
                                      Approve (2nd Person)
                                    </button>
                                    <button
                                      className="secondary-button"
                                      disabled={req.requested_by === user.id || busy}
                                      onClick={() => void handleDecideArchive(req, "rejected")}
                                    >
                                      Reject
                                    </button>
                                  </div>
                                )}
                                {req.approval_status === "approved" && req.download_token && (
                                  <button
                                    className="secondary-button"
                                    onClick={() =>
                                      void downloadWithAuth(
                                        api,
                                        `/local/admin/archive/download/${req.download_token}`,
                                        `archived-${req.filename}.json`
                                      )
                                    }
                                  >
                                    Download (15m link)
                                  </button>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                </>
              )}
            </>
          )}
        </div>
      )}

      {/* 6. REPORTS, USAGE & AI TELEMETRY */}
      {page === "Reports & usage" && (
        <div className="admin-stack">
          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>Company operations, revenue & AI token usage</h2>
                <p>Monitor OCR review queue, billed operations, and Gemini Privacy Gateway budgets</p>
              </div>
            </div>
            <div className="table-wrap" style={{ marginTop: 14 }}>
              <table className="data-table">
                <thead>
                  <tr>
                    <th>Company</th>
                    <th>Billing</th>
                    <th>Wallet Balance</th>
                    <th>Statements (Analyzed / Active)</th>
                    <th>Needs Review</th>
                    <th>Billed Ops / Revenue</th>
                    <th>AI Tokens / Budget</th>
                    <th>Est. AI Cost</th>
                  </tr>
                </thead>
                <tbody>
                  {usageRows.map((row) => (
                    <tr key={row.company_id}>
                      <td><strong>{row.company_name}</strong></td>
                      <td><Badge label={row.billing_mode} /></td>
                      <td>{rupees(row.credit_balance_paise)}</td>
                      <td>{row.statements_analyzed} / {row.statements_active}</td>
                      <td>{row.needs_review_docs}</td>
                      <td>{row.operations_billed} ops · {rupees(row.billed_revenue_paise)}</td>
                      <td>{row.tokens_used.toLocaleString()} / {row.monthly_token_budget.toLocaleString()}</td>
                      <td>₹{row.ai_cost_inr.toFixed(4)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>OCR & Extraction Engine Breakdown</h2>
                <p>Processed documents by parser backend</p>
              </div>
            </div>
            <div className="metadata-grid">
              {Object.keys(ocrEngines).length ? (
                Object.entries(ocrEngines).map(([eng, count]) => (
                  <div key={eng}>
                    <small>{eng}</small>
                    <strong>{count} document(s)</strong>
                  </div>
                ))
              ) : (
                <div>
                  <small>OCR Telemetry</small>
                  <strong>No documents processed yet</strong>
                </div>
              )}
            </div>
          </section>
        </div>
      )}

      {/* 7. AUDIT & SECURITY ALERTS */}
      {page === "Activity" && (
        <div className="admin-stack">
          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>Security & operational alerts ({alerts.filter((a) => !a.acknowledged).length} open)</h2>
                <p>Brute-force attempts, cross-tenant blocks, two-person archive events</p>
              </div>
            </div>
            {alerts.length ? (
              <div className="table-wrap" style={{ marginTop: 12 }}>
                <table className="data-table">
                  <thead>
                    <tr>
                      <th>Severity</th>
                      <th>Category</th>
                      <th>Message</th>
                      <th>Time</th>
                      <th>Status</th>
                    </tr>
                  </thead>
                  <tbody>
                    {alerts.map((al) => (
                      <tr key={al.id}>
                        <td><Badge label={al.severity} /></td>
                        <td>{al.category}</td>
                        <td style={{ whiteSpace: "normal", minWidth: 260 }}>{al.message}</td>
                        <td>{fmtDate(al.created_at)}</td>
                        <td>
                          {al.acknowledged ? (
                            <Badge label="Acknowledged" tone="slate" />
                          ) : (
                            <button
                              className="secondary-button"
                              onClick={async () => {
                                await api(`/local/admin/alerts/${al.id}/ack`, { method: "POST" });
                                await refreshAll();
                              }}
                            >
                              Acknowledge
                            </button>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <p className="muted empty-list">No security alerts recorded.</p>
            )}
          </section>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h2>Append-only administrative audit log ({filteredAudit.length})</h2>
                <p>Click any event to inspect before/after state changes</p>
              </div>
              <div className="filter-bar">
                <input
                  className="search-input"
                  placeholder="Filter action, actor, reason…"
                  value={auditSearch}
                  onChange={(e) => setAuditSearch(e.target.value)}
                />
                <select value={auditCompanyFilter} onChange={(e) => setAuditCompanyFilter(e.target.value)}>
                  <option value="all">All companies</option>
                  {companies.map((c) => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </select>
                {hasPerm("security_audit") && (
                  <button
                    className="secondary-button"
                    onClick={() => void downloadWithAuth(api, "/local/admin/audit/export", "bankintel-audit-log.csv")}
                  >
                    Export CSV
                  </button>
                )}
              </div>
            </div>
            {filteredAudit.length ? (
              filteredAudit.map((entry) => <AuditRow key={entry.id} entry={entry} onSelect={setSelectedAudit} />)
            ) : (
              <p className="muted empty-list">No matching audit entries.</p>
            )}
          </section>
        </div>
      )}

      {/* MODALS */}
      {editingCompany && (
        <div className="modal-backdrop" onClick={() => setEditingCompany(null)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={handleSaveCompany}>
            <h3>Edit Company & Pricing Override — {editingCompany.name}</h3>
            <label className="field-label">
              Company name
              <input name="name" defaultValue={editingCompany.name} required />
            </label>
            <label className="field-label">
              Status
              <select name="status" defaultValue={editingCompany.status}>
                <option value="active">Active</option>
                <option value="suspended">Suspended</option>
              </select>
            </label>
            <label className="field-label">
              GSTIN
              <input name="gstin" defaultValue={editingCompany.gstin || ""} />
            </label>
            <label className="field-label">
              Billing mode
              <select name="billing_mode" defaultValue={editingCompany.billing_mode}>
                <option value="prepaid">Prepaid credits</option>
                <option value="postpaid">Postpaid invoicing</option>
              </select>
            </label>
            <label className="field-label">
              Per-operation price (INR)
              <input name="op_price_inr" type="number" min="0" step="1" defaultValue={editingCompany.operation_price_paise / 100} required />
            </label>
            <label className="field-label">
              Daily / Monthly Token Budgets
              <div className="button-row">
                <input name="daily_budget" type="number" defaultValue={editingCompany.daily_token_budget} />
                <input name="monthly_budget" type="number" defaultValue={editingCompany.monthly_token_budget} />
              </div>
            </label>
            <label className="field-label">
              Override / Audit reason (required if changing price or billing mode)
              <input name="reason" placeholder="Contractual rate adjustment or account update" />
            </label>
            <label className="ai-toggle">
              <input type="checkbox" name="notify_archive" defaultChecked={Boolean(editingCompany.notify_on_archive_retrieval)} /> Notify on archive retrieval
            </label>
            <div className="button-row" style={{ marginTop: 14 }}>
              <button type="button" className="secondary-button" onClick={() => setEditingCompany(null)}>Cancel</button>
              <button className="primary-button" disabled={busy}>Save & Audit</button>
            </div>
          </form>
        </div>
      )}

      {creditTarget && (
        <div className="modal-backdrop" onClick={() => setCreditTarget(null)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={handleCreditAdjustment}>
            <h3>Wallet Top-up / Ledger Adjustment — {creditTarget.name}</h3>
            <p className="muted">Current balance: <strong>{rupees(creditTarget.credit_balance_paise)}</strong></p>
            <label className="field-label">
              Ledger entry type
              <select name="entry_type" defaultValue="topup">
                <option value="topup">Prepaid Top-up (+)</option>
                <option value="refund">Razorpay Refund Credit (+)</option>
                <option value="waiver">Fee Waiver (+)</option>
                <option value="adjustment">Manual Adjustment (+/-)</option>
              </select>
            </label>
            <label className="field-label">
              Amount (INR)
              <input name="amount_inr" type="number" step="0.01" defaultValue="2000" required />
            </label>
            <label className="field-label">
              Razorpay Payment / Refund Ref (optional)
              <input name="razorpay_payment_id" placeholder="pay_..." />
            </label>
            <label className="field-label">
              Ledger description
              <input name="description" defaultValue="Prepaid credits settlement" required />
            </label>
            <label className="field-label">
              Audit reason
              <input name="reason" placeholder="Verified payment / SLA waiver" required minLength={3} />
            </label>
            <label className="ai-toggle">
              <input type="checkbox" name="issue_gst_invoice" defaultChecked /> Generate GST Tax Invoice (18% SAC 998314) for top-up
            </label>
            <div className="button-row" style={{ marginTop: 14 }}>
              <button type="button" className="secondary-button" onClick={() => setCreditTarget(null)}>Cancel</button>
              <button className="primary-button" disabled={busy}>Post to Ledger</button>
            </div>
          </form>
        </div>
      )}

      {editingUser && (
        <div className="modal-backdrop" onClick={() => setEditingUser(null)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={handleSaveUserEdit}>
            <h3>Edit Account — {editingUser.email}</h3>
            <label className="field-label">
              Full name
              <input name="name" defaultValue={editingUser.name} required />
            </label>
            <label className="field-label">
              Email
              <input name="email" type="email" defaultValue={editingUser.email} required />
            </label>
            <label className="field-label">
              Status
              <select name="status" defaultValue={editingUser.status}>
                <option value="active">Active</option>
                <option value="suspended">Suspended</option>
                <option value="inactive">Inactive</option>
              </select>
            </label>
            {editingUser.role === "user" && (
              <label className="field-label">
                Company
                <select name="company_id" defaultValue={editingUser.company_id || ""}>
                  {companies.map((c) => (
                    <option key={c.id} value={c.id}>{c.name}</option>
                  ))}
                </select>
              </label>
            )}
            {editingUser.role === "admin" && (
              <div className="field-label">
                RBAC Permissions
                <div className="perm-grid">
                  {ALL_PERMS.map((p) => (
                    <label key={p.id} className="ai-toggle">
                      <input
                        type="checkbox"
                        checked={editUserPerms.includes(p.id)}
                        onChange={(e) =>
                          setEditUserPerms((prev) => (e.target.checked ? [...prev, p.id] : prev.filter((x) => x !== p.id)))
                        }
                      />
                      {p.label}
                    </label>
                  ))}
                </div>
              </div>
            )}
            <label className="field-label">
              Reset password (leave blank to keep current)
              <PasswordInput name="password" placeholder="Leave blank to keep current" minLength={10} autoComplete="new-password" />
            </label>
            <label className="field-label">
              Reason (audited)
              <input name="reason" defaultValue="Admin account maintenance" required />
            </label>
            <div className="button-row" style={{ marginTop: 14 }}>
              <button type="button" className="secondary-button" onClick={() => setEditingUser(null)}>Cancel</button>
              <button className="primary-button" disabled={busy}>Save changes</button>
            </div>
          </form>
        </div>
      )}

      {licenseModalUser && (
        <div className="modal-backdrop" onClick={() => setLicenseModalUser(null)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={handleIssueLicense}>
            <h3>Issue License Key — {licenseModalUser.name}</h3>
            <label className="field-label">
              License type
              <select name="license_type" defaultValue="standard">
                <option value="standard">Standard (Paid)</option>
                <option value="trial">Trial (Time/Ops Limited)</option>
                <option value="custom">Custom Terms</option>
                <option value="complimentary">Complimentary</option>
              </select>
            </label>
            <label className="field-label">
              Validity (days)
              <input name="days" type="number" min="1" max="3650" defaultValue="365" required />
            </label>
            <label className="field-label">
              Operations cap (blank = unlimited up to wallet credits)
              <input name="operations_limit" type="number" min="1" placeholder="e.g. 100" />
            </label>
            <label className="field-label">
              Custom per-operation price override (INR, optional)
              <input name="custom_price_inr" type="number" min="0" placeholder="Leave blank for company default" />
            </label>
            <label className="field-label">
              Audit reason
              <input name="reason" defaultValue="New license issuance" required />
            </label>
            <div className="button-row" style={{ marginTop: 14 }}>
              <button type="button" className="secondary-button" onClick={() => setLicenseModalUser(null)}>Cancel</button>
              <button className="primary-button" disabled={busy}>Generate & Issue Key</button>
            </div>
          </form>
        </div>
      )}

      {manageLicenseUser && (
        <div className="modal-backdrop" onClick={() => setManageLicenseUser(null)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={handleManageLicense}>
            <h3>License Lifecycle — {manageLicenseUser.name}</h3>
            <label className="field-label">
              Action
              <select value={licenseAction} onChange={(e) => setLicenseAction(e.target.value as any)}>
                <option value="renew">Renew validity</option>
                <option value="convert_to_paid">Convert Trial → Paid Standard</option>
                <option value="suspend">Suspend temporarily (revokes session)</option>
                <option value="reactivate">Reactivate suspended license</option>
                <option value="revoke">Revoke permanently</option>
                <option value="transfer">Transfer to replacement user</option>
              </select>
            </label>
            {(licenseAction === "renew" || licenseAction === "convert_to_paid") && (
              <>
                <label className="field-label">
                  Extend validity (days)
                  <input name="days" type="number" defaultValue="365" required />
                </label>
                <label className="field-label">
                  Operations limit (optional)
                  <input name="operations_limit" type="number" placeholder="Leave blank for unlimited" />
                </label>
              </>
            )}
            {licenseAction === "transfer" && (
              <label className="field-label">
                Replacement user (same company, unlicensed)
                <select name="target_user_id" required>
                  <option value="">Select replacement user</option>
                  {managedUsers
                    .filter((u) => u.role === "user" && u.company_id === manageLicenseUser.company_id && u.id !== manageLicenseUser.id && !u.license_id)
                    .map((u) => (
                      <option key={u.id} value={u.id}>{u.name} ({u.email})</option>
                    ))}
                </select>
              </label>
            )}
            <label className="field-label">
              Mandatory audit reason
              <input name="reason" placeholder="Staff handover / renewal / non-payment" required minLength={3} />
            </label>
            <div className="button-row" style={{ marginTop: 14 }}>
              <button type="button" className="secondary-button" onClick={() => setManageLicenseUser(null)}>Cancel</button>
              <button className="primary-button" disabled={busy}>Execute Action</button>
            </div>
          </form>
        </div>
      )}

      {inspectPromptFile && (
        <div className="modal-backdrop" onClick={() => setInspectPromptFile(null)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={handleInspectFile}>
            <h3>Audited File Access — {inspectPromptFile.filename}</h3>
            <p className="muted">All admin access to customer files requires a recorded justification.</p>
            <label className="field-label">
              Access reason (recorded in audit log)
              <input value={inspectReason} onChange={(e) => setInspectReason(e.target.value)} placeholder="Customer support ticket / OCR review" required minLength={4} />
            </label>
            <label className="ai-toggle" style={{ marginTop: 10 }}>
              <input type="checkbox" checked={inspectUnmask} onChange={(e) => setInspectUnmask(e.target.checked)} /> Unmask full account number (separately audited)
            </label>
            <div className="button-row" style={{ marginTop: 14 }}>
              <button type="button" className="secondary-button" onClick={() => setInspectPromptFile(null)}>Cancel</button>
              <button className="primary-button" disabled={busy}>Confirm & Open</button>
            </div>
          </form>
        </div>
      )}

      {archiveReqTarget && (
        <div className="modal-backdrop" onClick={() => setArchiveReqTarget(null)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={handleRequestArchive}>
            <h3>Request Archive Retrieval — {archiveReqTarget.filename}</h3>
            <p className="muted">Two-person approval is required before a short-lived download link is issued.</p>
            <label className="field-label">
              Legal / compliance reason
              <input value={archiveReason} onChange={(e) => setArchiveReason(e.target.value)} placeholder="Audit subpoena / customer restoration request" required minLength={4} />
            </label>
            <div className="button-row" style={{ marginTop: 14 }}>
              <button type="button" className="secondary-button" onClick={() => setArchiveReqTarget(null)}>Cancel</button>
              <button className="primary-button" disabled={busy}>Submit Request</button>
            </div>
          </form>
        </div>
      )}

      {showMfaDisableModal && (
        <div className="modal-backdrop" onClick={() => setShowMfaDisableModal(false)}>
          <form className="modal-card" onClick={(e) => e.stopPropagation()} onSubmit={(e) => void handleMfaDisable(e)}>
            <h3>Verify Identity to Disable MFA</h3>
            <p className="muted">Enter your current password and 6-digit authenticator code to reset MFA.</p>
            <label className="field-label">
              Current password
              <PasswordInput value={mfaDisablePassword} onChange={setMfaDisablePassword} placeholder="Enter current password" required autoComplete="current-password" />
            </label>
            <label className="field-label">
              6-digit Authenticator code
              <input value={mfaDisableCode} onChange={(e) => setMfaDisableCode(e.target.value)} inputMode="numeric" pattern="[0-9]{6}" placeholder="123456" required />
            </label>
            <div className="button-row" style={{ marginTop: 14 }}>
              <button type="button" className="secondary-button" onClick={() => setShowMfaDisableModal(false)}>Cancel</button>
              <button className="danger-solid-button" disabled={busy}>Disable MFA</button>
            </div>
          </form>
        </div>
      )}

      {selectedAudit && (
        <div className="modal-backdrop" onClick={() => setSelectedAudit(null)}>
          <div className="modal-card" onClick={(e) => e.stopPropagation()}>
            <h3>Audit Event Detail — {selectedAudit.action}</h3>
            <p className="muted">{fmtDate(selectedAudit.created_at)} · Actor: {selectedAudit.actor_id}</p>
            {selectedAudit.reason && <p><strong>Reason:</strong> {selectedAudit.reason}</p>}
            {selectedAudit.before_state && (
              <div>
                <small className="muted">Before state</small>
                <pre className="json-diff">{selectedAudit.before_state}</pre>
              </div>
            )}
            {selectedAudit.after_state && (
              <div>
                <small className="muted">After state</small>
                <pre className="json-diff">{selectedAudit.after_state}</pre>
              </div>
            )}
            <div className="button-row" style={{ marginTop: 12 }}>
              <button className="primary-button" onClick={() => setSelectedAudit(null)}>Close</button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
