import React, { useState, useEffect } from "react";
import { createPortal } from "react-dom";
import { Plus, Search, Pencil, Trash2 } from "lucide-react";
import { C, PERMISSIONS } from "../../data/constants.js";
import { Card, Btn, Badge, ConfirmDialog } from "../Primitives.jsx";
import ViewWrap from "../ViewWrap.jsx";
import { hrListEmployees, hrCreateEmployee, hrUpdateEmployee, hrDeactivateEmployee } from "../../utils/api.js";

const BLANK_FORM = {
  full_name: "",
  email: "",
  phone: "",
  role: "staff",
  base_salary: 45000,
  department: "Operations",
  employment_status: "active",
  create_login: false,
  login_password: "Password123!",
};

export default function EmployeesView({ showToast, role }) {
  const [employees, setEmployees] = useState([]);
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [showModal, setShowModal] = useState(false);
  const [editingEmp, setEditingEmp] = useState(null);
  const [deletingEmp, setDeletingEmp] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState("");

  const [form, setForm] = useState(BLANK_FORM);

  const canManage = PERMISSIONS.canManageEmployees(role);
  const canEditSalary = PERMISSIONS.canEditSalaryOrRole(role);

  const fetchEmployees = async () => {
    try {
      setLoading(true);
      const data = await hrListEmployees();
      setEmployees(data || []);
    } catch (err) {
      showToast(err.message || "Failed to load employees", "error");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchEmployees();
  }, []);

  const openAddModal = () => {
    setEditingEmp(null);
    setFormError("");
    setForm(BLANK_FORM);
    setShowModal(true);
  };

  const openEditModal = (emp) => {
    setEditingEmp(emp);
    setFormError("");
    setForm({
      full_name: emp.full_name || "",
      email: emp.email || "",
      phone: emp.phone || "",
      role: emp.role || "staff",
      base_salary: emp.base_salary ?? 0,
      department: emp.department || "Operations",
      employment_status: emp.employment_status || "active",
      create_login: false,
      login_password: "",
    });
    setShowModal(true);
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (submitting) return;
    setFormError("");

    if (!form.full_name.trim() || (!editingEmp && !form.email.trim())) {
      const msg = "Full name and email are required.";
      setFormError(msg);
      showToast(msg, "error");
      return;
    }
    const salaryNum = Number(form.base_salary);
    if (Number.isNaN(salaryNum) || salaryNum < 0) {
      const msg = "Base salary must be a valid non-negative number.";
      setFormError(msg);
      showToast(msg, "error");
      return;
    }

    try {
      setSubmitting(true);
      if (editingEmp) {
        const updates = {
          full_name: form.full_name.trim(),
          phone: form.phone.trim(),
          department: form.department.trim() || "Operations",
          employment_status: form.employment_status || "active",
        };
        if (canEditSalary) {
          updates.base_salary = salaryNum;
          updates.role = form.role;
        }
        await hrUpdateEmployee(editingEmp.id, updates);
        showToast(`Updated employee "${updates.full_name}".`);
      } else {
        await hrCreateEmployee({
          ...form,
          full_name: form.full_name.trim(),
          email: form.email.trim(),
          base_salary: salaryNum,
        });
        showToast(`Employee "${form.full_name.trim()}" created successfully.`);
      }
      setShowModal(false);
      setEditingEmp(null);
      setFormError("");
      setForm(BLANK_FORM);
      await fetchEmployees();
    } catch (err) {
      const msg = err.message || (editingEmp ? "Failed to update employee" : "Failed to create employee");
      setFormError(msg);
      showToast(msg, "error");
    } finally {
      setSubmitting(false);
    }
  };

  const handlePermanentDelete = async () => {
    if (!deletingEmp || submitting) return;
    try {
      setSubmitting(true);
      await hrDeactivateEmployee(deletingEmp.id);
      showToast(`Permanently deleted "${deletingEmp.full_name}" from database.`);
      setDeletingEmp(null);
      await fetchEmployees();
    } catch (err) {
      showToast(err.message || "Permanent deletion failed", "error");
    } finally {
      setSubmitting(false);
    }
  };

  const filtered = employees.filter((e) =>
    (e.full_name || "").toLowerCase().includes(search.toLowerCase()) ||
    (e.email || "").toLowerCase().includes(search.toLowerCase()) ||
    (e.role || "").toLowerCase().includes(search.toLowerCase())
  );

  return (
    <ViewWrap title="Employees & Roles" subtitle="Manage business workforce records, salary structures, and permissions.">
      {/* Search & Action Header */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 12, marginBottom: 16 }}>
        <div style={{ position: "relative", minWidth: 260, flex: "1 1 280px", maxWidth: 400 }}>
          <Search size={15} color={C.inkFaint} style={{ position: "absolute", left: 12, top: "50%", transform: "translateY(-50%)" }} />
          <input
            type="text"
            placeholder="Search by name, email, or role..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            style={{
              width: "100%",
              padding: "9px 12px 9px 36px",
              borderRadius: 10,
              border: `1.5px solid ${C.line}`,
              fontSize: 13.5,
              background: "#fff",
            }}
          />
        </div>

        {canManage && (
          <Btn variant="primary" onClick={openAddModal}>
            <Plus size={15} /> Add Employee
          </Btn>
        )}
      </div>

      {/* Employees Table */}
      <Card style={{ padding: 0, overflow: "hidden" }}>
        <div style={{ overflowX: "auto" }}>
          <table style={{ width: "100%", borderCollapse: "collapse", textAlign: "left", fontSize: 13, minWidth: 680 }}>
            <thead>
              <tr style={{ background: C.bg, borderBottom: `1px solid ${C.line}` }}>
                <th style={{ padding: "12px 16px", color: C.inkFaint, fontWeight: 700 }}>Employee</th>
                <th style={{ padding: "12px 16px", color: C.inkFaint, fontWeight: 700 }}>Role</th>
                <th style={{ padding: "12px 16px", color: C.inkFaint, fontWeight: 700 }}>Department</th>
                <th style={{ padding: "12px 16px", color: C.inkFaint, fontWeight: 700 }}>Base Salary</th>
                <th style={{ padding: "12px 16px", color: C.inkFaint, fontWeight: 700 }}>Status</th>
                {canManage && <th style={{ padding: "12px 16px", color: C.inkFaint, fontWeight: 700, textAlign: "right" }}>Actions</th>}
              </tr>
            </thead>
            <tbody>
              {filtered.length === 0 ? (
                <tr>
                  <td colSpan={canManage ? 6 : 5} style={{ padding: 24, textAlign: "center", color: C.inkFaint }}>
                    {loading ? "Loading workforce records..." : "No employees found."}
                  </td>
                </tr>
              ) : (
                filtered.map((emp) => (
                  <tr key={emp.id} style={{ borderBottom: `1px solid ${C.line}` }}>
                    <td style={{ padding: "12px 16px" }}>
                      <div style={{ fontWeight: 700, color: C.ink }}>{emp.full_name}</div>
                      <div style={{ fontSize: 11.5, color: C.inkSoft }}>{emp.email} &bull; {emp.phone || "No phone"}</div>
                    </td>
                    <td style={{ padding: "12px 16px" }}>
                      <Badge tone={emp.role === "owner" ? "info" : (emp.role === "manager" ? "low" : "neutral")}>
                        {emp.role.replace("_", " ").toUpperCase()}
                      </Badge>
                    </td>
                    <td style={{ padding: "12px 16px", color: C.inkSoft }}>{emp.department || "Operations"}</td>
                    <td style={{ padding: "12px 16px", fontWeight: 600, color: C.navy }}>
                      {emp.base_salary != null ? `PKR ${Number(emp.base_salary).toLocaleString()}` : "•••••• (Restricted)"}
                    </td>
                    <td style={{ padding: "12px 16px" }}>
                      {emp.employment_status === "active" ? (
                        <span style={{ color: "#0A7873", fontWeight: 700, fontSize: 12 }}>● Active</span>
                      ) : (
                        <span style={{ color: C.coral, fontWeight: 700, fontSize: 12 }}>○ Inactive</span>
                      )}
                    </td>
                    {canManage && (
                      <td style={{ padding: "12px 16px", textAlign: "right", whiteSpace: "nowrap" }}>
                        <div style={{ display: "inline-flex", gap: 8, alignItems: "center" }}>
                          <Btn variant="ghost" size="sm" onClick={() => openEditModal(emp)} title={`Edit ${emp.full_name}`}>
                            <Pencil size={13} /> Edit
                          </Btn>
                          {emp.role !== "owner" && (
                            <Btn variant="ghost" size="sm" onClick={() => setDeletingEmp(emp)} title={`Delete ${emp.full_name}`}>
                              <Trash2 size={13} color={C.coral} /> <span style={{ color: C.coral }}>Delete</span>
                            </Btn>
                          )}
                        </div>
                      </td>
                    )}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </Card>

      {/* Add / Edit Employee Modal */}
      {showModal && createPortal(
        <div
          style={{ position: "fixed", inset: 0, background: "rgba(19, 26, 44, 0.52)", backdropFilter: "blur(3px)", zIndex: 1200, display: "flex", alignItems: "center", justifyContent: "center", padding: 16 }}
          onClick={() => !submitting && setShowModal(false)}
        >
          <div
            style={{ background: "#fff", borderRadius: 14, width: "100%", maxWidth: 520, padding: 24, boxShadow: "0 20px 40px rgba(0,0,0,0.22)" }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ fontWeight: 700, fontSize: 18, marginBottom: 14, color: C.navy }}>
              {editingEmp ? `Edit Employee — ${editingEmp.full_name}` : "Add New Employee"}
            </div>
            {formError && (
              <div style={{ marginBottom: 12, padding: "10px 12px", borderRadius: 8, background: C.coralSoft, color: C.coral, fontSize: 13, fontWeight: 600 }}>
                {formError}
              </div>
            )}
            <form onSubmit={handleSubmit} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
              <div>
                <label style={{ fontSize: 12, fontWeight: 600, color: C.inkFaint }}>Full Name *</label>
                <input
                  required
                  value={form.full_name}
                  onChange={(e) => setForm({ ...form, full_name: e.target.value })}
                  style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, marginTop: 4, fontSize: 13.5 }}
                />
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: C.inkFaint }}>Email Address *</label>
                  <input
                    required
                    type="email"
                    disabled={Boolean(editingEmp)}
                    value={form.email}
                    onChange={(e) => setForm({ ...form, email: e.target.value })}
                    style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, marginTop: 4, fontSize: 13.5, background: editingEmp ? C.bg : "#fff" }}
                  />
                </div>
                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: C.inkFaint }}>Phone (WhatsApp)</label>
                  <input
                    value={form.phone}
                    placeholder="+92 300 1234567"
                    onChange={(e) => setForm({ ...form, phone: e.target.value })}
                    style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, marginTop: 4, fontSize: 13.5 }}
                  />
                </div>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 10 }}>
                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: C.inkFaint }}>Assigned Role / Designation</label>
                  <select
                    value={form.role}
                    disabled={!canEditSalary}
                    onChange={(e) => setForm({ ...form, role: e.target.value })}
                    style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, marginTop: 4, fontSize: 13.5, background: "#fff" }}
                  >
                    <option value="staff">Staff Member</option>
                    <option value="cashier">Cashier Counter</option>
                    <option value="hr_officer">HR Officer</option>
                    <option value="manager">Store Manager</option>
                  </select>
                </div>
                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: C.inkFaint }}>Base Salary (PKR) *</label>
                  <input
                    required
                    type="number"
                    min="0"
                    disabled={!canEditSalary}
                    value={form.base_salary}
                    onChange={(e) => setForm({ ...form, base_salary: e.target.value })}
                    style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, marginTop: 4, fontSize: 13.5 }}
                  />
                </div>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: editingEmp ? "1fr 1fr" : "1fr", gap: 10 }}>
                <div>
                  <label style={{ fontSize: 12, fontWeight: 600, color: C.inkFaint }}>Department</label>
                  <input
                    value={form.department}
                    onChange={(e) => setForm({ ...form, department: e.target.value })}
                    style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, marginTop: 4, fontSize: 13.5 }}
                  />
                </div>
                {editingEmp && (
                  <div>
                    <label style={{ fontSize: 12, fontWeight: 600, color: C.inkFaint }}>Employment Status</label>
                    <select
                      value={form.employment_status}
                      onChange={(e) => setForm({ ...form, employment_status: e.target.value })}
                      style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: `1px solid ${C.line}`, marginTop: 4, fontSize: 13.5, background: "#fff" }}
                    >
                      <option value="active">Active</option>
                      <option value="inactive">Inactive</option>
                    </select>
                  </div>
                )}
              </div>

              {!editingEmp && (
                <div style={{ padding: "10px 12px", background: C.bg, borderRadius: 8, marginTop: 4 }}>
                  <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13, fontWeight: 600, cursor: "pointer" }}>
                    <input
                      type="checkbox"
                      checked={form.create_login}
                      onChange={(e) => setForm({ ...form, create_login: e.target.checked })}
                    />
                    <span>Create App Login Credentials for this Employee</span>
                  </label>
                  {form.create_login && (
                    <div style={{ marginTop: 8 }}>
                      <label style={{ fontSize: 11.5, color: C.inkSoft }}>Initial Password:</label>
                      <input
                        type="password"
                        value={form.login_password}
                        onChange={(e) => setForm({ ...form, login_password: e.target.value })}
                        style={{ width: "100%", padding: "6px 8px", borderRadius: 6, border: `1px solid ${C.line}`, marginTop: 2, fontSize: 13 }}
                      />
                    </div>
                  )}
                </div>
              )}

              <div style={{ display: "flex", justifyContent: "flex-end", gap: 8, marginTop: 12 }}>
                <Btn variant="ghost" onClick={() => { setFormError(""); setShowModal(false); }} disabled={submitting}>Cancel</Btn>
                <Btn variant="primary" type="submit" disabled={submitting}>
                  {submitting ? "Saving..." : editingEmp ? "Save Changes" : "Create Record"}
                </Btn>
              </div>
            </form>
          </div>
        </div>,
        document.body
      )}

      {/* Permanent Delete Confirmation */}
      <ConfirmDialog
        open={Boolean(deletingEmp)}
        title="Permanently Delete Employee?"
        body={
          deletingEmp
            ? `Are you sure you want to permanently delete "${deletingEmp.full_name}" (${deletingEmp.email})? This action cannot be undone and will permanently remove their employee record and related attendance, leave, and payslip history from the database.`
            : ""
        }
        confirmLabel={submitting ? "Deleting..." : "Permanently Delete"}
        danger
        onConfirm={handlePermanentDelete}
        onCancel={() => !submitting && setDeletingEmp(null)}
      />
    </ViewWrap>
  );
}
