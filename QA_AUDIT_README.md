# Vantage AI COO — Browser QA & Vulnerability Audit Report

**Business Tested:** Taaha Shoes (Business Owner session)  
**Environment:** Frontend `http://localhost:5173/` · Backend `http://127.0.0.1:8001` (Supabase)  
**Date:** 2026-11-29  

---

## 1. Critical & High-Severity Bugs (Must Fix First)

| # | Module | Issue | Observed Behavior / Error |
|---|---|---|---|
| 1 | **HR Payroll (`FR-5.4`)** | **Draft Payroll fails with HTTP 502 (silent failure)** | Clicking **Draft Payroll** for `2026-11` sends `POST /api/hr/payroll/runs` → returns **502 Bad Gateway**. UI shows no error toast or banner and stays on `"No payroll runs created yet"`. |
| 2 | **Finance Ledger (`FR-2.1`)** | **Void Ledger Entry fails with HTTP 404** | Clicking **Void** on a newly created entry sends `POST /api/finance/ledger/{id}/void` → returns **404 Not Found** (`"Ledger entry not found"`), leaving the test entry unvoided. |
| 3 | **Finance Ledger (`FR-2.1`)** | **Blank Date, `"—"` Contact, & broken Search** | Newly saved ledger entry (`2026-11-29`, `"QA Vendor"`) renders a **blank Date cell** and `"—"` for Contact/Party. Searching `"QA Test"` returns no table (`NO_TABLE`). |
| 4 | **Communication** | **Edits / Regenerate / Send do not persist to backend** | Clicking **Regenerate** and **Send** fires **zero** backend requests. Regenerate appends a hardcoded tip string locally; Send only updates local state. No **+ New Draft** button or **Delete/Discard** button exists. |
| 5 | **Connect POS** | **Infinite loading state** | Opening **Connect POS** stays stuck indefinitely on `"Pulling today's sales… This only takes a moment."` |
| 6 | **Cross-Module Revenue** | **POS sales not reflected in Dashboard 14D or Ledger** | Dashboard shows `Revenue (14D): Rs 0` despite 2 completed POS sales (`Rs 3,499`, `Rs 1,850`), while Analytics & Finance Overview show `Revenue MTD: Rs 0.1L`. POS sales do not appear in Finance Ledger. |
| 7 | **AI Query Meter & Seat Limits** | **Inconsistent quota counters & unenforced seat limit** | Planner reports `499` remaining (of `500`), HR Assistant reports `500 / 500`, Billing reports `0 / 100` (Standard). Standard plan states `"Up to 5 team seats"`, yet Manage Roles has **7 accounts** (6 Active). |

---

## 2. Security, Validation & UI/UX Vulnerabilities

1. **Internal Requirement IDs & Architecture Exposed in Production UI:**
   - Headings & subtitles expose internal specs (`FR-2.1`, `FR-2.5`, `UC-3`, `UC-10`, `FR-5.1`–`FR-5.5`, `UC-7`, `FR-P.1`–`FR-P.5`, `SEC-4`, `SEC-7`), technical internals (`"Supabase pgvector embeddings"`, `"RAG"`), and a local webhook URL (`http://localhost:5173/api/whatsapp/webhook`).
2. **Error Toasts Use Success Green Checkmark Icon:**
   - Validation/API errors in Finance Ledger (`"Please enter a valid transaction amount."`) and Attendance (`"No employee profile linked to your user account."`) display a green checkmark icon inside the toast, confusing errors with successes.
3. **Silent Validation Rejections:**
   - POS `+ Custom Item` rejects negative price (`-50`) and `0` quantity with no visible error message.
   - Payroll Draft `502` error is swallowed silently without notifying the user.
4. **Drawer / Sidebar Hit-Testing & Clipping (Responsive/Narrow Widths):**
   - When the sidebar opens in drawer mode, the backdrop overlay intercepts pointer events (`ELEMENT_OCCLUDED`), blocking navigation clicks. Section labels clip on the left (`"PERATIONS"`, `"INANCE"`, `"MPLOYEES"`).
5. **Deactivated Employees Still Appear in Dropdowns:**
   - Deactivated employees (`"QA Test Emp"`) still show up in **Attendance** filter and **Leave Request** employee dropdowns.
6. **Hardcoded Grocery Seed Copy in Non-Grocery Stores:**
   - POS category tabs (`Grains & Staples`, `Oils & Ghee`), Planner suggestion (`"add 5 units of Sultan Ghee"`), Inventory modal placeholders (`Basmati Rice 5kg`, `Al-Baraka Grain Mills`), Ledger placeholders, and Communication draft signatures (`"Vantage Store"`) ignore the active business (`Taaha Shoes`).

---

## 3. Module-by-Module Audit Summary

### 1. Dashboard
- **Working:** KPI cards, Recent POS Orders, timeframe toggles (`7D`, `14D`, `30D`, `MTD`), Quick Actions (`Open POS`), Notifications bell popover. Zero `4xx`/`5xx` errors.
- **Issues:** `Revenue (14D)` shows `Rs 0` despite recent POS sales; Refresh starts disabled on initial load; Notifications popover does not close on `Escape`.

### 2. Point of Sale (POS)
- **Working:** Cart add/qty `+/-`, `10%` Discount + `17%` GST calculation, `Exact` tender, Charge disabled on `0`/negative tender, `+ Custom Item` blocks negative price/`0` qty, Today's Completed Sales & Receipt modal (`Print`, `Download Slip`, `Send Follow-up`, `New Sale`).
- **Issues:** Hardcoded grocery category tabs (all `0`); search input overflows card; semi-transparent modal backdrops bleed underlying UI; Receipt header says `"Payment Successful"` for past sales and clips bottom buttons at `800px` height; no **Void/Refund** option; silent custom-item validation.

### 3. Planner (AI Chat)
- **Working:**
  - `"what is python"` → `200 OK`, `agents=[]`, polite business-scoped refusal (no fake routing, no external tutorial).
  - `"check my inventory stock"` → `200 OK`, routed to **Inventory Agent** (`0.8s`), returned live `TS-001`–`TS-015` data + CTA.
- **Issues:** Hardcoded `"Sultan Ghee"` suggestion/subtitle; textarea shows scrollbar arrows when empty/focused.

### 4. Inventory
- **Working:** Product list (`15` items, `0` failed requests), Create (`"QA Test Shoe"`), Edit (`"QA Test Shoe Edited"`), Delete, and centered **Talk to Agent Inventory** dialog (no TopBar overlap, clean close).
- **Issues:** `"Actions"` header misaligned; alert banner says `4` low-stock items while `5` rows have `"low"` badge; grocery placeholders; Edit modal says `"Initial Stock Units"`.

### 5. Communication
- **Working:** `Unsent` / `Sent history` tabs, draft editor, local `Regenerate` and `Send`.
- **Issues:** No backend persistence on edit/regenerate/send; no **+ New Draft** or **Delete/Discard** buttons; right pane retains previous Sent PO when switching to `Unsent`; `"Vantage Store"` signature.

### 6. Analytics
- **Working:** Timeframe selector, `Generate report`, KPIs, `Performance by area` chart, Report history, `Export latest report` (`.txt`).
- **Issues:** Blank until `Generate report` is clicked; changing timeframe doesn't reset/refresh report; inner scroll ignores wheel; hardcoded `vantage-report-...` filename.

### 7. Finance & Transactions
- **Working:** Overview KPIs, `Export data` (`.csv`), centered **Talk to Agent Finance** dialog, Ledger load (`200`), negative amount validation, creating Expense entry.
- **Issues:**
  - `POST /api/finance/ledger/{id}/void` → **404 Not Found**.
  - Ledger search returns `NO_TABLE`; new row shows blank Date and `"—"` Contact/Party.
  - Green checkmark on error toast; flat Jan–Jun chart; Khata table missing empty state.

### 8. HR & People
- **HR Dashboard:** Loads (`Active Staff 5`, `Present Today 0`, `Pending Leaves 0`); minor `$` icon overlap on Payroll card.
- **Employees & Roles:** List (`200`), Create (`POST /api/hr/employees` → `201`), Search, Deactivate (`DELETE /api/hr/employees/{id}` → `200`). Missing **Edit** button; `Actions` column clips (`"Deac..."`) at narrow widths.
- **Attendance:** Owner **Check In** → `400 Bad Request` (`"No employee profile linked to your user account."`) with green checkmark toast; no manual HR attendance marking UI; deactivated staff remain in filter dropdown.
- **Leave Requests:** `+ Request Leave` modal + date validation work; deactivated staff remain in Employee dropdown.
- **Payroll:** **Draft Payroll** → `POST /api/hr/payroll/runs` → **502 Bad Gateway** (silent failure).
- **HR Assistant:** Policy Q&A (`200 OK`), meter renders `500 / 500` (no `NaN`), exposes internal terms (`FR-5.5`, `RAG`, `Supabase pgvector embeddings`).

### 9. Account & Settings
- **Profile / Business Setup / Manage Roles:** Functional; expose internal `FR-*` / `SEC-*` IDs.
- **Billing & AI Meter:** Monthly/Annual toggle works; AI quota (`0/100`) mismatches Planner (`499`) and HR (`500/500`); Standard seat limit (`5`) exceeded (`7` accounts); Premium lists `"Admin monitoring dashboard"` which is not in sidebar.
- **Connections:** Exposes `http://localhost:5173/api/whatsapp/webhook` and req IDs.
- **Connect POS:** Stuck on loading spinner.

---

## 4. Test Data Cleanup Status
- **Inventory (`QA Test Shoe`):** Created, edited, and **deleted**.
- **HR Employees (`QA Test Emp`):** Created and **deactivated**.
- **Finance Ledger (`QA Test Ledger Entry`, 500 PKR):** **Left unvoided** due to `404` on `/void`.
- **Communication (`QA Customer` draft):** **Left in local Sent history** (no backend persistence / no delete button).
