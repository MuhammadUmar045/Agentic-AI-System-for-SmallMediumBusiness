// Accept either the Render service origin or the documented /api/v1 base URL.
// Some routers are mounted at /api/... while core routes use /api/v1/..., so
// keep the configured base at the service origin before joining either path.
const API_BASE_URL = (import.meta.env.VITE_API_URL || "http://localhost:8000")
  .replace(/\/+$/, "")
  .replace(/\/api(?:\/v1)?$/i, "");
const TOKEN_KEY = "vantage_access_token";
const REQUEST_TIMEOUT_MS = 120000;

export function getAccessToken() { return localStorage.getItem(TOKEN_KEY); }
export function setAccessToken(token) {
  if (token) localStorage.setItem(TOKEN_KEY, token);
  else localStorage.removeItem(TOKEN_KEY);
}

// FastAPI returns `detail` as a string for HTTPException but as a list of
// {loc, msg} objects for validation errors (422). Turn either into readable text.
export function errorDetail(detail) {
  if (!detail) return "";
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    return detail.map((d) => {
      if (typeof d === "string") return d;
      const field = Array.isArray(d?.loc) ? d.loc.filter((p) => p !== "body").join(".") : "";
      const msg = String(d?.msg || "Invalid value").replace(/^Value error,\s*/i, "");
      return field ? `${field}: ${msg}` : msg;
    }).join("; ");
  }
  if (typeof detail === "object") return detail.msg || detail.message || JSON.stringify(detail);
  return String(detail);
}

async function request(path, options = {}) {
  const token = getAccessToken();
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  // Normalize path if missing /api prefix
  const urlPath = path.startsWith("/api") ? path : `/api/v1${path}`;
  const url = new URL(urlPath, `${API_BASE_URL}/`).toString();

  try {
    const response = await fetch(url, {
      ...options,
      signal: controller.signal,
      headers: {
        "Content-Type": "application/json",
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...options.headers,
      },
    });

    // Check for PDF or HTML blob downloads
    if (options.asBlob) {
      if (!response.ok) throw new Error("Failed to download document");
      return await response.blob();
    }

    const body = await response.json().catch(() => ({}));
    if (response.status === 401) {
      localStorage.removeItem(TOKEN_KEY);
      const err = new Error(errorDetail(body.detail) || "Session expired. Please sign in again.");
      err.status = 401;
      throw err;
    }
    if (!response.ok) {
      const err = new Error(errorDetail(body.detail) || "The server could not complete the request.");
      err.status = response.status;
      throw err;
    }
    return body;
  } catch (error) {
    if (error?.name === "AbortError") {
      throw new Error("The server took too long to respond. Please try again.");
    }
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

// ==================== AUTH & CORE ====================
export const me = () => request("/auth/me");
export const signUp = (form) => request("/auth/register", {
  method: "POST",
  body: JSON.stringify({
    business: form.business,
    owner: form.owner,
    email: form.email,
    password: form.password,
    phone_number: form.phone_number,
  }),
});
export const signIn = (form) => request("/auth/login", {
  method: "POST",
  body: JSON.stringify({ email: form.email, password: form.password }),
});

export const getWorkspace = () => request("/workspace");
export const saveWorkspace = (state) => request("/workspace", {
  method: "PUT",
  body: JSON.stringify({ state }),
});

export const agentChat = (message, conversationId, workspaceState, agentRole = "planner") => request("/agent/chat", {
  method: "POST",
  body: JSON.stringify({ message, conversation_id: conversationId, workspace_state: workspaceState, agent_role: agentRole }),
});
export const agentMapCsv = (targetSchema, csvText) => request("/agent/map-csv", {
  method: "POST",
  body: JSON.stringify({ target_schema: targetSchema, csv_text: csvText }),
});

// ==================== HR & EMPLOYEES ====================
export const hrListEmployees = () => request("/api/hr/employees");
export const hrCreateEmployee = (emp) => request("/api/hr/employees", {
  method: "POST",
  body: JSON.stringify(emp),
});
export const hrUpdateEmployee = (id, updates) => request(`/api/hr/employees/${id}`, {
  method: "PATCH",
  body: JSON.stringify(updates),
});
export const hrDeactivateEmployee = (id) => request(`/api/hr/employees/${id}`, {
  method: "DELETE",
});

// Attendance
export const hrCheckIn = (employeeId) => request("/api/hr/attendance/check-in", {
  method: "POST",
  body: JSON.stringify({ employee_id: employeeId }),
});
export const hrCheckOut = (employeeId) => request("/api/hr/attendance/check-out", {
  method: "POST",
  body: JSON.stringify({ employee_id: employeeId }),
});
export const hrListAttendance = (params = {}) => {
  const q = new URLSearchParams(params).toString();
  return request(`/api/hr/attendance${q ? `?${q}` : ""}`);
};
export const hrCorrectAttendance = (id, checkIn, checkOut, reason) => request(`/api/hr/attendance/${id}`, {
  method: "PATCH",
  body: JSON.stringify({ check_in: checkIn, check_out: checkOut, correction_reason: reason }),
});

// Leave
export const hrSubmitLeave = (leave) => request("/api/hr/leave", {
  method: "POST",
  body: JSON.stringify(leave),
});
export const hrCreateLeave = hrSubmitLeave;
export const hrListLeave = () => request("/api/hr/leave");
export const hrReviewLeave = (id, status, comment) => request(`/api/hr/leave/${id}`, {
  method: "PATCH",
  body: JSON.stringify({ status, review_comment: comment }),
});

// Payroll
export const hrListPayrollRuns = () => request("/api/hr/payroll/runs");
export const hrListMyPayslips = () => request("/api/hr/payroll/my-payslips");
export const hrCreatePayrollRun = (month) => request("/api/hr/payroll/runs", {
  method: "POST",
  body: JSON.stringify({ payroll_month: month }),
});
export const hrGetPayrollRun = (id) => request(`/api/hr/payroll/runs/${id}`);
export const hrUpdatePayslip = (payslipId, bonus, notes) => request(`/api/hr/payroll/payslips/${payslipId}`, {
  method: "PATCH",
  body: JSON.stringify({ bonus_overtime: bonus, notes }),
});
export const hrSubmitPayrollRun = (id) => request(`/api/hr/payroll/runs/${id}/submit`, {
  method: "POST",
});
export const hrApprovePayrollRun = (id) => request(`/api/hr/payroll/runs/${id}/approve`, {
  method: "POST",
});
export const hrDownloadPayslipBlob = (payslipId) => request(`/api/hr/payroll/payslips/${payslipId}/pdf`, {
  asBlob: true,
});

// Policies & Assistant
export const hrUploadPolicy = (docName, content) => request("/api/hr/policies", {
  method: "POST",
  body: JSON.stringify({ document_name: docName, content }),
});
export const hrUploadPolicyFile = async (file, docName = "") => {
  const token = getAccessToken();
  const fd = new FormData();
  fd.append("file", file);
  if (docName) fd.append("document_name", docName);
  const url = new URL("/api/hr/policies/upload-file", `${API_BASE_URL}/`).toString();
  const res = await fetch(url, {
    method: "POST",
    headers: token ? { Authorization: `Bearer ${token}` } : {},
    body: fd,
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(errorDetail(body.detail) || "Failed to upload policy file.");
  return body;
};
export const hrListPolicies = () => request("/api/hr/policies");
export const hrDeletePolicy = (docName) => request(`/api/hr/policies/${encodeURIComponent(docName)}`, {
  method: "DELETE",
});
export const hrAskAssistant = (question) => request("/api/hr/assistant/ask", {
  method: "POST",
  body: JSON.stringify({ question }),
});

// ==================== FINANCE & ACCOUNTING ====================
export const financeListLedger = (params = {}) => {
  const q = new URLSearchParams(params).toString();
  return request(`/api/finance/ledger${q ? `?${q}` : ""}`);
};
export const financeCreateLedger = (entry) => request("/api/finance/ledger", {
  method: "POST",
  body: JSON.stringify(entry),
});
export const financeVoidLedger = (id, reason) => request(`/api/finance/ledger/${id}/void`, {
  method: "POST",
  body: JSON.stringify({ voided_reason: reason }),
});
export const financeImportCsv = (rows) => request("/api/finance/import", {
  method: "POST",
  body: JSON.stringify({ rows }),
});
export const financeGetMetrics = () => request("/api/finance/metrics");
export const financeGetOverview = (params = {}) => {
  const qs = new URLSearchParams();
  if (params.from_date) qs.set("from_date", params.from_date);
  if (params.to_date) qs.set("to_date", params.to_date);
  const query = qs.toString();
  return request(`/api/finance/overview${query ? `?${query}` : ""}`);
};
export const financeGetAnomalies = () => request("/api/finance/anomalies");
export const financeTriggerAnomalies = () => request("/api/finance/anomalies/detect", {
  method: "POST",
});
export const financeGetRecommendations = () => request("/api/finance/recommendations");
export const financeDecideRecommendation = (id, action) => request(`/api/finance/recommendations/${id}?action=${action}`, {
  method: "PATCH",
});
export const financeGenerateReport = (startDate, endDate) => request("/api/finance/report", {
  method: "POST",
  body: JSON.stringify({ start_date: startDate, end_date: endDate }),
});

// ==================== ACCOUNT & BUSINESS SETUP ====================
export const accountGetProfile = () => request("/api/account/profile");
export const accountUpdateProfile = (updates) => request("/api/account/profile", {
  method: "PUT",
  body: JSON.stringify(updates),
});
export const accountChangePassword = (currentPassword, newPassword) => request("/api/account/password", {
  method: "POST",
  body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
});

export const accountListRoles = () => request("/api/account/roles");
export const accountInviteRole = (member) => request("/api/account/roles", {
  method: "POST",
  body: JSON.stringify(member),
});
export const accountToggleRoleStatus = (userId, status) => request(`/api/account/roles/${userId}/status`, {
  method: "PATCH",
  body: JSON.stringify({ status }),
});
export const accountUpdateUserRole = (userId, role) => request(`/api/account/roles/${userId}/role`, {
  method: "PATCH",
  body: JSON.stringify({ role }),
});

export const accountGetBusinessSetup = () => request("/api/account/business-setup");
export const accountUpdateBusinessSetup = (setup) => request("/api/account/business-setup", {
  method: "PUT",
  body: JSON.stringify(setup),
});

export const accountGetBilling = () => request("/api/account/billing");
export const accountGetBillingDetails = () => request("/api/account/billing/details");
export const accountUpgradePlan = (targetPlan) => request(`/api/account/billing/upgrade?target_plan=${targetPlan}`, {
  method: "POST",
});
export const accountPolarCheckout = (targetPlan, billingCycle = "annual") => request("/api/account/billing/polar/checkout", {
  method: "POST",
  body: JSON.stringify({ target_plan: targetPlan, billing_cycle: billingCycle }),
});
export const accountPolarVerify = (checkoutId) => request("/api/account/billing/polar/verify", {
  method: "POST",
  body: JSON.stringify({ checkout_id: checkoutId }),
});

// ==================== INVENTORY & PROCUREMENT ====================
export const inventoryList = () => request("/api/inventory/items");
export const inventoryCreate = (item) => request("/api/inventory/items", {
  method: "POST",
  body: JSON.stringify(item),
});
export const inventoryUpdate = (id, updates) => request(`/api/inventory/items/${id}`, {
  method: "PATCH",
  body: JSON.stringify(updates),
});
export const inventoryDelete = (id) => request(`/api/inventory/items/${id}`, {
  method: "DELETE",
});
export const inventoryReorder = (payload) => request("/api/inventory/reorder", {
  method: "POST",
  body: JSON.stringify(payload),
});
export const inventoryPurchaseOrders = () => request("/api/inventory/purchase-orders");

// ==================== COMMUNICATIONS ====================
export const commList = () => request("/api/communications");
export const commCreate = (payload) => request("/api/communications", {
  method: "POST",
  body: JSON.stringify(payload),
});
export const commUpdate = (id, updates) => request(`/api/communications/${id}`, {
  method: "PATCH",
  body: JSON.stringify(updates),
});
export const commApprove = (id) => request(`/api/communications/${id}/approve`, { method: "POST" });
export const commSend = (id) => request(`/api/communications/${id}/send`, { method: "POST" });
export const commDelete = (id) => request(`/api/communications/${id}`, { method: "DELETE" });

// ==================== REPORTS & PDF EXPORT ====================
export const reportsGenerate = (period, workspaceInventory = []) => request("/api/reports/generate", {
  method: "POST",
  body: JSON.stringify({ period, workspace_inventory: workspaceInventory }),
});
export const reportsExportPdf = (period, workspaceInventory = []) => request("/api/reports/export-pdf", {
  method: "POST",
  body: JSON.stringify({ period, workspace_inventory: workspaceInventory }),
  asBlob: true,
});

export const accountGetConnections = () => request("/api/account/connections");
export const accountUpdateConnections = (connections) => request("/api/account/connections", {
  method: "PUT",
  body: JSON.stringify(connections),
});
export const accountGoogleStatus = () => request("/api/account/google/status");
export const accountGoogleAuthUrl = () => request("/api/account/google/auth-url");
export const accountGoogleDisconnect = () => request("/api/account/google/disconnect", { method: "POST" });
export const accountGetAutoReorder = () => request("/api/account/settings/auto-reorder");
export const accountSetAutoReorder = (enabled) => request("/api/account/settings/auto-reorder", {
  method: "PUT",
  body: JSON.stringify({ enabled: Boolean(enabled) }),
});

export const inventoryProfitability = (params = {}) => {
  const qs = new URLSearchParams();
  if (params.sort_by) qs.set("sort_by", params.sort_by);
  if (params.order) qs.set("order", params.order);
  if (params.category) qs.set("category", params.category);
  const query = qs.toString();
  return request(`/api/inventory/profitability${query ? `?${query}` : ""}`);
};

// ==================== POS ATOMIC CHECKOUT ====================
export const posListSales = (limit = 100) => request(`/api/pos/sales?limit=${limit}`);
export const posAtomicCheckout = (salePayload) => request("/api/pos/checkout", {
  method: "POST",
  body: JSON.stringify(salePayload),
});

// ==================== PLATFORM ADMIN ====================
export const adminGetOverview = () => request("/api/admin/overview");
export const adminGetBusinessUsers = (businessId) => request(`/api/admin/businesses/${businessId}/users`);
export const adminUpdateBusinessStatus = (businessId, statusVal) => request(`/api/admin/businesses/${businessId}/status`, {
  method: "PATCH",
  body: JSON.stringify({ status: statusVal }),
});
export const adminUpdateBusinessPlan = (businessId, plan, aiQueryAllowance) => request(`/api/admin/businesses/${businessId}/plan`, {
  method: "PATCH",
  body: JSON.stringify({ plan, ...(aiQueryAllowance ? { ai_query_allowance: Number(aiQueryAllowance) } : {}) }),
});
export const adminUpdateUserStatus = (userId, statusVal) => request(`/api/admin/users/${userId}/status`, {
  method: "PATCH",
  body: JSON.stringify({ status: statusVal }),
});
export const adminUpdateUserRole = (userId, role) => request(`/api/admin/users/${userId}/role`, {
  method: "PATCH",
  body: JSON.stringify({ role }),
});
export const adminGetAuditLogs = (limit = 50) => request(`/api/admin/audit-logs?limit=${limit}`);

// Legacy aliases for backward compatibility
export const getTeamMembers = accountListRoles;
export const addTeamMember = accountInviteRole;
export const removeTeamMember = (id) => accountToggleRoleStatus(id, "suspended");
