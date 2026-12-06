"""
Targeted tests for HR Module Fixes:
1. Employee Edit & Permanent Delete (including RBAC and cascading DB cleanup)
2. 5-Role Permission Matrix (owner, hr_officer, manager, staff, cashier)
3. Attendance employee_name resolution (All Employees & filtered)
4. HR RAG policy upload (TXT/DOCX), 18-day policy vs 14-day DB balance, document listing, fallback
"""

import io
import os
import sys
import zipfile
from datetime import date

import httpx
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.database import SQLiteAdapter
from app.main import app


@pytest.fixture
async def isolated_sqlite_db(tmp_path):
    db_file = str(tmp_path / "test_hr_rbac_rag.sqlite3")
    db = SQLiteAdapter(db_file)
    await db.connect()
    prev_db = getattr(app.state, "db", None)
    app.state.db = db
    try:
        yield db
    finally:
        app.state.db = prev_db
        await db.close()


async def _register_owner(client: httpx.AsyncClient, email: str = "owner@hrtest.pk"):
    resp = await client.post(
        "/api/auth/register",
        json={
            "email": email,
            "password": "Password123!",
            "full_name": "Owner Admin",
            "business_name": "Taha Shoes",
            "country": "Pakistan",
            "currency": "PKR",
        },
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    return data["access_token"], data["user"]["business_id"]


async def _create_and_login_employee(
    client: httpx.AsyncClient,
    owner_headers: dict[str, str],
    full_name: str,
    email: str,
    role: str,
    salary: float = 40000.0,
):
    res = await client.post(
        "/api/hr/employees",
        json={
            "full_name": full_name,
            "email": email,
            "role": role,
            "base_salary": salary,
            "create_login": True,
            "login_password": "Password123!",
        },
        headers=owner_headers,
    )
    assert res.status_code == 201, res.text
    emp = res.json()

    login = await client.post(
        "/api/auth/login",
        json={"email": email, "password": "Password123!"},
    )
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    assert login.json()["user"]["role"] == role
    return emp, {"Authorization": f"Bearer {token}"}


def _build_minimal_docx(paragraphs: list[str]) -> bytes:
    buf = io.BytesIO()
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


@pytest.mark.anyio
async def test_employee_edit_and_permanent_delete_rbac(isolated_sqlite_db):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        owner_token, business_id = await _register_owner(client)
        owner_headers = {"Authorization": f"Bearer {owner_token}"}

        hr_emp, hr_headers = await _create_and_login_employee(
            client, owner_headers, "Sara HR", "sara@hrtest.pk", "hr_officer", 60000
        )
        mgr_emp, mgr_headers = await _create_and_login_employee(
            client, owner_headers, "Bilal Manager", "bilal@hrtest.pk", "manager", 55000
        )
        staff_emp, staff_headers = await _create_and_login_employee(
            client, owner_headers, "Zain Staff", "zain@hrtest.pk", "staff", 30000
        )
        cashier_emp, cashier_headers = await _create_and_login_employee(
            client, owner_headers, "Ali Cashier", "ali@hrtest.pk", "cashier", 28000
        )

        # Create an employee to test edit & permanent delete
        target_emp, target_headers = await _create_and_login_employee(
            client, owner_headers, "Target Worker", "target@hrtest.pk", "staff", 35000
        )
        target_id = target_emp["id"]

        # Add attendance & leave via HTTP to verify cascading cleanup
        ci_res = await client.post("/api/hr/attendance/check-in", json={}, headers=target_headers)
        assert ci_res.status_code == 200, ci_res.text
        lv_res = await client.post(
            "/api/hr/leave",
            json={
                "leave_type": "annual",
                "start_date": "2026-04-10",
                "end_date": "2026-04-11",
                "reason": "Family event",
            },
            headers=target_headers,
        )
        assert lv_res.status_code == 201, lv_res.text

        # Manager CANNOT edit salary or role
        mgr_edit = await client.patch(
            f"/api/hr/employees/{target_id}",
            json={"base_salary": 99999, "role": "manager"},
            headers=mgr_headers,
        )
        assert mgr_edit.status_code == 403

        # Staff & Cashier CANNOT edit employees
        for h in (staff_headers, cashier_headers):
            r = await client.patch(
                f"/api/hr/employees/{target_id}",
                json={"full_name": "Hacked"},
                headers=h,
            )
            assert r.status_code == 403

        # HR Officer CAN edit name, salary, role, department
        hr_edit = await client.patch(
            f"/api/hr/employees/{target_id}",
            json={
                "full_name": "Target Worker Promoted",
                "base_salary": 48000,
                "role": "manager",
                "department": "Operations",
            },
            headers=hr_headers,
        )
        assert hr_edit.status_code == 200, hr_edit.text
        updated = hr_edit.json()
        assert updated["full_name"] == "Target Worker Promoted"
        assert float(updated["base_salary"]) == 48000.0
        assert updated["role"] == "manager"
        assert updated["department"] == "Operations"

        # Manager, Staff, Cashier CANNOT permanently delete
        for h in (mgr_headers, staff_headers, cashier_headers):
            del_blocked = await client.delete(
                f"/api/hr/employees/{target_id}",
                headers=h,
            )
            assert del_blocked.status_code == 403

        # HR Officer CAN permanently delete
        hr_del = await client.delete(
            f"/api/hr/employees/{target_id}",
            headers=hr_headers,
        )
        assert hr_del.status_code == 200, hr_del.text
        assert hr_del.json()["ok"] is True

        # Verify employee and related records are gone
        emp_list = await client.get("/api/hr/employees", headers=owner_headers)
        assert emp_list.status_code == 200
        ids = [e["id"] for e in emp_list.json()]
        assert target_id not in ids

        att_rows = await isolated_sqlite_db.get_attendance(business_id, employee_id=target_id)
        assert att_rows == []
        leave_rows = await isolated_sqlite_db.get_leave_requests(business_id, employee_id=target_id)
        assert leave_rows == []


@pytest.mark.anyio
async def test_five_role_permission_matrix(isolated_sqlite_db):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        owner_token, _ = await _register_owner(client, "owner2@hrtest.pk")
        owner_headers = {"Authorization": f"Bearer {owner_token}"}

        _, hr_headers = await _create_and_login_employee(
            client, owner_headers, "HR Two", "hr2@hrtest.pk", "hr_officer", 50000
        )
        _, mgr_headers = await _create_and_login_employee(
            client, owner_headers, "Mgr Two", "mgr2@hrtest.pk", "manager", 50000
        )
        _, staff_headers = await _create_and_login_employee(
            client, owner_headers, "Staff Two", "staff2@hrtest.pk", "staff", 30000
        )
        _, cashier_headers = await _create_and_login_employee(
            client, owner_headers, "Cashier Two", "cashier2@hrtest.pk", "cashier", 25000
        )

        # Owner-only admin endpoints
        for endpoint in ("/api/account/business-setup", "/api/account/billing"):
            assert (await client.get(endpoint, headers=owner_headers)).status_code == 200
            for h in (hr_headers, mgr_headers, staff_headers, cashier_headers):
                assert (await client.get(endpoint, headers=h)).status_code == 403

        # HR Policies & Assistant: Owner + HR Officer only
        assert (await client.get("/api/hr/policies", headers=owner_headers)).status_code == 200
        assert (await client.get("/api/hr/policies", headers=hr_headers)).status_code == 200
        for h in (mgr_headers, staff_headers, cashier_headers):
            assert (await client.get("/api/hr/policies", headers=h)).status_code == 403
            assert (
                await client.post("/api/hr/assistant/ask", json={"question": "test"}, headers=h)
            ).status_code == 403

        # Payroll runs: Owner + HR Officer only
        assert (await client.get("/api/hr/payroll/runs", headers=owner_headers)).status_code == 200
        assert (await client.get("/api/hr/payroll/runs", headers=hr_headers)).status_code == 200
        for h in (mgr_headers, staff_headers, cashier_headers):
            assert (await client.get("/api/hr/payroll/runs", headers=h)).status_code == 403

        # Finance ledger: Owner + Manager only
        assert (await client.get("/api/finance/ledger", headers=owner_headers)).status_code == 200
        assert (await client.get("/api/finance/ledger", headers=mgr_headers)).status_code == 200
        for h in (hr_headers, staff_headers, cashier_headers):
            assert (await client.get("/api/finance/ledger", headers=h)).status_code == 403

        # HR Officer sees all salaries; Manager does not see other employees' salaries
        hr_emps = (await client.get("/api/hr/employees", headers=hr_headers)).json()
        assert all(e["base_salary"] is not None for e in hr_emps)
        mgr_emps = (await client.get("/api/hr/employees", headers=mgr_headers)).json()
        other_emps = [e for e in mgr_emps if e["email"] != "mgr2@hrtest.pk"]
        assert len(other_emps) > 0
        assert all(e["base_salary"] is None for e in other_emps)


@pytest.mark.anyio
async def test_attendance_employee_names_and_hr_rag_upload(isolated_sqlite_db):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        owner_token, _ = await _register_owner(client, "owner3@hrtest.pk")
        owner_headers = {"Authorization": f"Bearer {owner_token}"}

        emp, emp_headers = await _create_and_login_employee(
            client, owner_headers, "Ayesha Khan", "ayesha@hrtest.pk", "staff", 35000
        )

        # Check-in as Ayesha
        ci = await client.post("/api/hr/attendance/check-in", json={}, headers=emp_headers)
        assert ci.status_code == 200, ci.text

        # All Employees filter
        att_all = await client.get("/api/hr/attendance", headers=owner_headers)
        assert att_all.status_code == 200
        records_all = att_all.json()
        assert len(records_all) == 1
        assert records_all[0]["employee_name"] == "Ayesha Khan"

        # Specific employee filter
        att_one = await client.get(
            f"/api/hr/attendance?employee_id={emp['id']}", headers=owner_headers
        )
        assert att_one.status_code == 200
        records_one = att_one.json()
        assert len(records_one) == 1
        assert records_one[0]["employee_name"] == "Ayesha Khan"

        # Upload DOCX policy with 18-day annual leave entitlement
        docx_bytes = _build_minimal_docx(
            [
                "Taha Shoes Employee HR Policy Handbook",
                "Section 1 Annual Leave Entitlement: Full-time employees are entitled to 18 days of paid annual leave per calendar year.",
                "Section 2 Sick Leave: Employees receive 10 days of paid sick leave annually.",
            ]
        )
        up_docx = await client.post(
            "/api/hr/policies/upload-file",
            data={"document_name": "Taha Shoes HR Policy"},
            files={
                "file": (
                    "taha_policy.docx",
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                )
            },
            headers=owner_headers,
        )
        assert up_docx.status_code == 200, up_docx.text
        assert up_docx.json()["chunks_indexed"] >= 1

        # 1. Ask which documents are uploaded
        q_docs = await client.post(
            "/api/hr/assistant/ask",
            json={"question": "Which documents are currently uploaded?"},
            headers=owner_headers,
        )
        assert q_docs.status_code == 200
        assert "Taha Shoes HR Policy" in q_docs.json()["answer"]

        # 2. Ask about annual leave in policy -> must retrieve 18 days chunk (even if DB default is 14)
        from unittest.mock import AsyncMock, MagicMock, patch

        captured_messages = []

        async def _fake_create(**kwargs):
            captured_messages.append(kwargs.get("messages", []))
            msg = MagicMock()
            msg.content = "According to Taha Shoes HR Policy, full-time employees are entitled to 18 days of paid annual leave per calendar year."
            choice = MagicMock()
            choice.message = msg
            resp = MagicMock()
            resp.choices = [choice]
            return resp

        fake_client = MagicMock()
        fake_client.__aenter__ = AsyncMock(return_value=fake_client)
        fake_client.__aexit__ = AsyncMock(return_value=False)
        fake_client.embeddings.create = AsyncMock(side_effect=Exception("offline test"))
        fake_client.chat.completions.create = AsyncMock(side_effect=_fake_create)

        with patch("app.routers.hr.AsyncOpenAI", return_value=fake_client):
            q_leave = await client.post(
                "/api/hr/assistant/ask",
                json={"question": "How many annual leaves are allowed in the HR policy?"},
                headers=owner_headers,
            )
            assert q_leave.status_code == 200, q_leave.text
            ans_leave = q_leave.json()["answer"]
            assert "18" in ans_leave
            assert "Taha Shoes HR Policy" in q_leave.json()["sources"]
            assert any("18 days" in str(m) for m in captured_messages[0])

            # 3. Unrelated question -> clean fallback without calling LLM
            q_unrelated = await client.post(
                "/api/hr/assistant/ask",
                json={"question": "What is the planetary orbit of Jupiter?"},
                headers=owner_headers,
            )
            assert q_unrelated.status_code == 200
            assert "none of them contain" in q_unrelated.json()["answer"].lower() or "do not cover" in q_unrelated.json()["answer"].lower()
