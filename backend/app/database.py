from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
import json
import logging
import sqlite3
from typing import Any
import uuid

from fastapi import FastAPI, HTTPException, Request
import httpx

from .config import Settings, get_settings

logger = logging.getLogger("vantage.database")


class SupabaseAdapter:
    """Async client for Supabase using PostgREST REST API via httpx."""

    USER_COLUMNS = {
        "id",
        "business_id",
        "full_name",
        "email",
        "phone_number",
        "password_hash",
        "role",
        "status",
        "failed_login_count",
        "plan",
        "owner_id",
        "created_at",
    }

    def __init__(self, settings: Settings):
        self.project_url = settings.supabase_url.rstrip("/")
        self.base_url = f"{self.project_url}/rest/v1"
        self.api_key = settings.effective_supabase_key
        self.headers = {
            "apikey": self.api_key,
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        self.client: httpx.AsyncClient | None = None

    async def connect(self) -> None:
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=self.headers,
            timeout=20.0,
        )
        logger.info("Connected to Supabase at %s", self.base_url)

    async def close(self) -> None:
        if self.client:
            await self.client.aclose()
            self.client = None

    # Helper generic query methods
    async def _get(self, table: str, params: dict[str, Any]) -> list[dict[str, Any]]:
        assert self.client is not None
        resp = await self.client.get(f"/{table}", params=params)
        if resp.status_code == 200:
            return resp.json()
        logger.error("Supabase GET /%s error: %s %s", table, resp.status_code, resp.text)
        return []

    async def _post(self, table: str, payload: dict[str, Any] | list[dict[str, Any]]) -> Any:
        assert self.client is not None
        headers = {**self.headers, "Prefer": "return=representation"}
        current_payload = payload
        for _ in range(6):
            resp = await self.client.post(f"/{table}", json=current_payload, headers=headers)
            if resp.status_code in (200, 201):
                return resp.json()
            if resp.status_code == 400 and "PGRST204" in resp.text:
                import re
                m = re.search(r"Could not find the '([^']+)' column", resp.text)
                if m:
                    bad_col = m.group(1)
                    logger.warning("Supabase POST /%s stripping missing column '%s'", table, bad_col)
                    if isinstance(current_payload, list):
                        current_payload = [{k: v for k, v in row.items() if k != bad_col} for row in current_payload]
                    elif isinstance(current_payload, dict):
                        current_payload = {k: v for k, v in current_payload.items() if k != bad_col}
                    continue
            logger.error("Supabase POST /%s error: %s %s", table, resp.status_code, resp.text)
            raise HTTPException(
                status_code=502,
                detail="The database could not save this record. Please try again.",
            )
        raise HTTPException(
            status_code=502,
            detail="The database could not save this record. Please try again.",
        )

    async def _patch(self, table: str, params: dict[str, Any], payload: dict[str, Any]) -> Any:
        assert self.client is not None
        headers = {**self.headers, "Prefer": "return=representation"}
        resp = await self.client.patch(f"/{table}", params=params, json=payload, headers=headers)
        if resp.status_code in (200, 204):
            return resp.json() if resp.status_code == 200 else True
        logger.error("Supabase PATCH /%s error: %s %s", table, resp.status_code, resp.text)
        return None

    # Users & Auth
    async def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        rows = await self._get("users", {"email": f"eq.{email.lower()}", "select": "*"})
        return rows[0] if rows else None

    async def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        rows = await self._get("users", {"id": f"eq.{user_id}", "select": "*"})
        return rows[0] if rows else None

    async def get_user_by_phone(self, phone: str) -> dict[str, Any] | None:
        rows = await self._get("users", {"phone_number": f"eq.{phone}", "select": "*"})
        return rows[0] if rows else None

    async def _create_supabase_auth_user(self, email: str, password: str) -> str:
        """Create the matching Supabase Auth identity for schemas that link users.id to auth.users."""
        assert self.client is not None
        response = await self.client.post(
            f"{self.project_url}/auth/v1/admin/users",
            json={"email": email, "password": password, "email_confirm": True},
            headers=self.headers,
        )
        if response.status_code not in (200, 201):
            logger.error("Supabase Auth user creation failed: %s %s", response.status_code, response.text)
            raise HTTPException(status_code=502, detail="The authentication service could not create this account.")
        auth_user = response.json()
        if not auth_user.get("id"):
            logger.error("Supabase Auth user creation returned no user id")
            raise HTTPException(status_code=502, detail="The authentication service returned an invalid account.")
        return str(auth_user["id"])

    async def _delete_supabase_auth_user(self, user_id: str) -> None:
        """Remove an Auth identity if its corresponding application row cannot be saved."""
        assert self.client is not None
        response = await self.client.delete(
            f"{self.project_url}/auth/v1/admin/users/{user_id}",
            headers=self.headers,
        )
        if response.status_code not in (200, 204):
            logger.error("Supabase Auth cleanup failed for user %s: %s %s", user_id, response.status_code, response.text)

    async def create_user(self, user_data: dict[str, Any], auth_password: str | None = None) -> dict[str, Any]:
        doc = {**user_data}
        if "id" not in doc:
            doc["id"] = str(uuid.uuid4())
        if "created_at" in doc and isinstance(doc["created_at"], datetime):
            doc["created_at"] = doc["created_at"].isoformat()
        # Some deployed Supabase schemas retain users.id -> auth.users.id. Create
        # the Auth identity first and use its UUID for the application row.
        auth_user_id = None
        if auth_password is not None:
            auth_user_id = await self._create_supabase_auth_user(doc["email"].lower(), auth_password)
            doc["id"] = auth_user_id
        # The SQL schema stores a user's name in full_name and the tenant
        # display name in businesses.name. Legacy API aliases such as
        # business/owner must not be sent as non-existent users columns.
        database_doc = {key: value for key, value in doc.items() if key in self.USER_COLUMNS}
        try:
            res = await self._post("users", database_doc)
        except Exception:
            if auth_user_id:
                await self._delete_supabase_auth_user(auth_user_id)
            raise
        if res and isinstance(res, list):
            return {**doc, **res[0]}
        return doc

    async def update_user(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        res = await self._patch("users", {"id": f"eq.{user_id}"}, updates)
        return res[0] if res and isinstance(res, list) else None

    async def get_team_members(self, business_id: str) -> list[dict[str, Any]]:
        return await self._get(
            "users",
            {
                "business_id": f"eq.{business_id}",
                "select": "id,business_id,full_name,email,phone_number,role,status,plan,created_at",
                "order": "created_at.desc",
            },
        )

    # Businesses
    async def get_business(self, business_id: str) -> dict[str, Any] | None:
        rows = await self._get("businesses", {"id": f"eq.{business_id}", "select": "*"})
        return rows[0] if rows else None

    async def create_business(self, biz_data: dict[str, Any]) -> dict[str, Any]:
        res = await self._post("businesses", biz_data)
        return res[0] if res and isinstance(res, list) else biz_data

    async def update_business(self, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        res = await self._patch("businesses", {"id": f"eq.{business_id}"}, updates)
        return res[0] if res and isinstance(res, list) else None

    async def list_all_businesses(self) -> list[dict[str, Any]]:
        return await self._get("businesses", {"select": "*", "order": "created_at.desc"})

    async def list_all_users_global(self) -> list[dict[str, Any]]:
        return await self._get("users", {"select": "*", "order": "created_at.desc"})

    async def list_all_subscriptions_global(self) -> list[dict[str, Any]]:
        rows = await self._get("subscriptions", {"select": "*"})
        return [self._normalize_subscription(r) for r in rows if r]

    async def list_recent_audit_logs_global(self, limit: int = 50) -> list[dict[str, Any]]:
        return await self._get("audit_logs", {"select": "*", "order": "created_at.desc", "limit": str(limit)})

    async def update_user_by_id(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        res = await self._patch("users", {"id": f"eq.{user_id}"}, updates)
        return res[0] if res and isinstance(res, list) else None

    # Subscriptions & AI Meter
    @staticmethod
    def _normalize_subscription(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row:
            return None
        plan = row.get("plan") or row.get("tier") or "standard"
        used = int(row.get("ai_queries_used") if row.get("ai_queries_used") is not None else (row.get("queries_used") or 0))
        allowance = int(row.get("ai_query_allowance") if row.get("ai_query_allowance") is not None else 500)
        return {
            **row,
            "plan": plan,
            "tier": row.get("tier") or plan,
            "ai_query_allowance": allowance,
            "ai_queries_used": used,
            "queries_used": used,
        }

    async def get_subscription(self, business_id: str) -> dict[str, Any] | None:
        rows = await self._get("subscriptions", {"business_id": f"eq.{business_id}", "select": "*"})
        return self._normalize_subscription(rows[0]) if rows else None

    @staticmethod
    def _to_supabase_tier(plan: str | None) -> str:
        p = str(plan or "free").strip().lower()
        return "free" if p in ("standard", "free", "") else p

    async def create_subscription(self, sub_data: dict[str, Any]) -> dict[str, Any]:
        plan = sub_data.get("plan") or sub_data.get("tier") or "standard"
        used = int(sub_data.get("ai_queries_used") if sub_data.get("ai_queries_used") is not None else (sub_data.get("queries_used") or 0))
        payload = {
            "id": sub_data.get("id") or str(uuid.uuid4()),
            "business_id": sub_data["business_id"],
            "tier": self._to_supabase_tier(plan),
            "status": sub_data.get("status", "active"),
            "ai_query_allowance": int(sub_data.get("ai_query_allowance", 500)),
            "queries_used": used,
        }
        if sub_data.get("current_period_start"):
            payload["current_period_start"] = sub_data["current_period_start"]
        if sub_data.get("current_period_end"):
            payload["current_period_end"] = sub_data["current_period_end"]
        res = await self._post("subscriptions", payload)
        row = res[0] if res and isinstance(res, list) else payload
        return self._normalize_subscription(row) or payload

    async def update_subscription(self, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        existing = await self.get_subscription(business_id)
        if not existing:
            return await self.create_subscription({"business_id": business_id, **updates})
        payload: dict[str, Any] = {}
        for k, v in updates.items():
            if k in ("plan", "tier"):
                payload["tier"] = self._to_supabase_tier(v)
            elif k == "ai_queries_used":
                payload["queries_used"] = v
            else:
                payload[k] = v
        res = await self._patch("subscriptions", {"business_id": f"eq.{business_id}"}, payload)
        if res and isinstance(res, list):
            return self._normalize_subscription(res[0])
        return await self.get_subscription(business_id)

    async def get_ai_usage_logs(self, business_id: str, limit: int = 100) -> list[dict[str, Any]]:
        rows = await self._get(
            "ai_usage_logs",
            {"business_id": f"eq.{business_id}", "select": "*", "order": "created_at.desc", "limit": str(limit)},
        )
        return [
            {
                **r,
                "agent_type": r.get("agent_type") or r.get("module") or "planner",
                "total_tokens": int(r.get("total_tokens") or (int(r.get("prompt_tokens") or 0) + int(r.get("completion_tokens") or 0))),
            }
            for r in rows
        ]

    async def record_ai_usage(self, usage_data: dict[str, Any]) -> None:
        log_payload = {
            "business_id": usage_data["business_id"],
            "user_id": usage_data.get("user_id"),
            "module": usage_data.get("module") or usage_data.get("agent_type") or "planner",
            "prompt_tokens": int(usage_data.get("prompt_tokens") or 0),
            "completion_tokens": int(usage_data.get("completion_tokens") or usage_data.get("total_tokens") or 0),
            "cost": float(usage_data.get("cost") or 0.0),
        }
        try:
            await self._post("ai_usage_logs", log_payload)
        except Exception as exc:
            logger.warning("Skipping ai_usage_logs insert due to error: %s", exc)
        if usage_data.get("success", True):
            sub = await self.get_subscription(usage_data["business_id"])
            if sub:
                used = int(sub.get("ai_queries_used", 0)) + 1
                await self._patch("subscriptions", {"business_id": f"eq.{usage_data['business_id']}"}, {"queries_used": used})

    # Employees & HR
    async def get_employees(self, business_id: str) -> list[dict[str, Any]]:
        return await self._get(
            "employees",
            {"business_id": f"eq.{business_id}", "select": "*", "order": "created_at.desc"},
        )

    async def get_employee_by_id(self, employee_id: str, business_id: str) -> dict[str, Any] | None:
        rows = await self._get("employees", {"id": f"eq.{employee_id}", "business_id": f"eq.{business_id}", "select": "*"})
        return rows[0] if rows else None

    async def get_employee_by_user_id(self, user_id: str, business_id: str) -> dict[str, Any] | None:
        rows = await self._get("employees", {"user_id": f"eq.{user_id}", "business_id": f"eq.{business_id}", "select": "*"})
        return rows[0] if rows else None

    async def create_employee(self, data: dict[str, Any]) -> dict[str, Any]:
        res = await self._post("employees", data)
        return res[0] if res and isinstance(res, list) else data

    async def update_employee(self, employee_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        assert self.client is not None
        headers = {**self.headers, "Prefer": "return=representation"}
        current = dict(updates)
        for _ in range(4):
            resp = await self.client.patch(
                "/employees",
                params={"id": f"eq.{employee_id}", "business_id": f"eq.{business_id}"},
                json=current,
                headers=headers,
            )
            if resp.status_code in (200, 204):
                rows = resp.json() if resp.status_code == 200 else []
                return rows[0] if isinstance(rows, list) and rows else await self.get_employee_by_id(employee_id, business_id)
            if resp.status_code == 400 and "PGRST204" in resp.text:
                import re
                m = re.search(r"Could not find the '([^']+)' column", resp.text)
                if m:
                    bad_col = m.group(1)
                    current = {k: v for k, v in current.items() if k != bad_col}
                    if not current:
                        return await self.get_employee_by_id(employee_id, business_id)
                    continue
            logger.error("Supabase PATCH /employees error: %s %s", resp.status_code, resp.text)
            return None
        return None

    async def delete_employee_permanently(self, employee_id: str, business_id: str) -> dict[str, Any] | None:
        assert self.client is not None
        emp = await self.get_employee_by_id(employee_id, business_id)
        if not emp:
            return None
        for table in ("attendance_records", "leave_requests", "payslips"):
            await self.client.delete(
                f"/{table}",
                params={"employee_id": f"eq.{employee_id}", "business_id": f"eq.{business_id}"},
            )
        resp = await self.client.delete(
            "/employees",
            params={"id": f"eq.{employee_id}", "business_id": f"eq.{business_id}"},
        )
        if resp.status_code not in (200, 204):
            logger.error("Supabase DELETE /employees error: %s %s", resp.status_code, resp.text)
            return None
        if emp.get("user_id"):
            user_row = await self.get_user_by_id(str(emp["user_id"]))
            if user_row and user_row.get("role") != "owner":
                await self.update_user_status(str(emp["user_id"]), business_id, "suspended")
        return emp

    # Attendance
    async def get_attendance(
        self,
        business_id: str,
        from_date: str | None = None,
        to_date: str | None = None,
        employee_id: str | None = None,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"business_id": f"eq.{business_id}", "select": "*", "order": "work_date.desc"}
        if from_date:
            params["work_date"] = f"gte.{from_date}"
        if to_date:
            params["work_date"] = f"lte.{to_date}"
        if employee_id:
            params["employee_id"] = f"eq.{employee_id}"
        return await self._get("attendance_records", params)

    async def get_today_attendance(self, employee_id: str, work_date: str) -> dict[str, Any] | None:
        rows = await self._get(
            "attendance_records",
            {"employee_id": f"eq.{employee_id}", "work_date": f"eq.{work_date}", "select": "*"},
        )
        return rows[0] if rows else None

    async def create_attendance(self, data: dict[str, Any]) -> dict[str, Any]:
        res = await self._post("attendance_records", data)
        return res[0] if res and isinstance(res, list) else data

    async def update_attendance(self, record_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        res = await self._patch("attendance_records", {"id": f"eq.{record_id}", "business_id": f"eq.{business_id}"}, updates)
        return res[0] if res and isinstance(res, list) else None

    # Leave Requests
    async def get_leave_requests(self, business_id: str, employee_id: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"business_id": f"eq.{business_id}", "select": "*", "order": "start_date.desc"}
        if employee_id:
            params["employee_id"] = f"eq.{employee_id}"
        return await self._get("leave_requests", params)

    async def get_leave_request_by_id(self, leave_id: str, business_id: str) -> dict[str, Any] | None:
        rows = await self._get("leave_requests", {"id": f"eq.{leave_id}", "business_id": f"eq.{business_id}", "select": "*"})
        return rows[0] if rows else None

    async def create_leave_request(self, data: dict[str, Any]) -> dict[str, Any]:
        res = await self._post("leave_requests", data)
        return res[0] if res and isinstance(res, list) else data

    async def update_leave_request(self, leave_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        res = await self._patch("leave_requests", {"id": f"eq.{leave_id}", "business_id": f"eq.{business_id}"}, updates)
        return res[0] if res and isinstance(res, list) else None

    # Payroll Runs & Payslips
    @staticmethod
    def _normalize_payroll_run(row: dict[str, Any]) -> dict[str, Any]:
        if not row:
            return row
        if "total_net_salary" not in row and "total_net" in row:
            return {**row, "total_net_salary": float(row.get("total_net") or 0.0)}
        return row

    async def get_payroll_runs(self, business_id: str) -> list[dict[str, Any]]:
        rows = await self._get("payroll_runs", {"business_id": f"eq.{business_id}", "select": "*", "order": "payroll_month.desc"})
        return [self._normalize_payroll_run(r) for r in rows]

    async def get_payroll_run_by_id(self, run_id: str, business_id: str) -> dict[str, Any] | None:
        rows = await self._get("payroll_runs", {"id": f"eq.{run_id}", "business_id": f"eq.{business_id}", "select": "*"})
        return self._normalize_payroll_run(rows[0]) if rows else None

    async def create_payroll_run(self, data: dict[str, Any]) -> dict[str, Any]:
        res = await self._post("payroll_runs", data)
        row = res[0] if res and isinstance(res, list) else data
        return self._normalize_payroll_run(row)

    async def update_payroll_run(self, run_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        assert self.client is not None
        headers = {**self.headers, "Prefer": "return=representation"}
        params = {"id": f"eq.{run_id}", "business_id": f"eq.{business_id}"}
        resp = await self.client.patch("/payroll_runs", params=params, json=updates, headers=headers)
        if resp.status_code in (200, 204):
            rows = resp.json() if resp.status_code == 200 else []
            return self._normalize_payroll_run(rows[0]) if isinstance(rows, list) and rows else updates
        if resp.status_code == 400 and "PGRST204" in resp.text and "total_net_salary" in updates:
            mapped = {k: v for k, v in updates.items() if k != "total_net_salary"}
            mapped["total_net"] = updates["total_net_salary"]
            res = await self._patch("payroll_runs", params, mapped)
            return self._normalize_payroll_run(res[0]) if res and isinstance(res, list) else mapped
        logger.error("Supabase PATCH /payroll_runs error: %s %s", resp.status_code, resp.text)
        return None

    @staticmethod
    def _normalize_payslip(row: dict[str, Any]) -> dict[str, Any]:
        if not row:
            return row
        if "leave_deduction" not in row and "leave_deductions" in row:
            return {**row, "leave_deduction": float(row.get("leave_deductions") or 0.0)}
        return row

    async def get_payslips_for_run(self, run_id: str) -> list[dict[str, Any]]:
        rows = await self._get("payslips", {"payroll_run_id": f"eq.{run_id}", "select": "*"})
        return [self._normalize_payslip(r) for r in rows]

    async def get_payslips_for_employee(self, employee_id: str) -> list[dict[str, Any]]:
        rows = await self._get("payslips", {"employee_id": f"eq.{employee_id}", "select": "*"})
        return [self._normalize_payslip(r) for r in rows]

    async def get_payslip_by_id(self, payslip_id: str) -> dict[str, Any] | None:
        rows = await self._get("payslips", {"id": f"eq.{payslip_id}", "select": "*"})
        return self._normalize_payslip(rows[0]) if rows else None

    async def create_payslip(self, data: dict[str, Any]) -> dict[str, Any]:
        payload = {**data}
        if "leave_deduction" in payload and "leave_deductions" not in payload:
            payload["leave_deductions"] = payload["leave_deduction"]
        res = await self._post("payslips", payload)
        row = res[0] if res and isinstance(res, list) else payload
        return self._normalize_payslip(row)

    async def delete_payslips_for_run(self, run_id: str) -> None:
        assert self.client is not None
        await self.client.delete("/payslips", params={"payroll_run_id": f"eq.{run_id}"})

    async def update_payslip(self, payslip_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        res = await self._patch("payslips", {"id": f"eq.{payslip_id}"}, updates)
        return res[0] if res and isinstance(res, list) else None

    # HR Policies RAG
    async def insert_hr_policy_chunk(self, chunk: dict[str, Any]) -> dict[str, Any]:
        res = await self._post("hr_policy_chunks", chunk)
        return res[0] if res and isinstance(res, list) else chunk

    async def get_hr_policy_documents(self, business_id: str) -> list[dict[str, Any]]:
        assert self.client is not None
        resp = await self.client.get(
            "/hr_policy_chunks",
            params={"business_id": f"eq.{business_id}", "select": "document_name,created_at"},
        )
        if resp.status_code == 200:
            docs = resp.json()
            seen = {}
            for d in docs:
                name = d["document_name"]
                if name not in seen:
                    seen[name] = d
            return list(seen.values())
        return []

    async def delete_hr_policy_document(self, document_name: str, business_id: str) -> bool:
        assert self.client is not None
        resp = await self.client.delete(
            "/hr_policy_chunks",
            params={"business_id": f"eq.{business_id}", "document_name": f"eq.{document_name}"},
        )
        return resp.status_code in (200, 204)

    async def search_hr_policies(
        self,
        query_vector: list[float] | None,
        business_id: str,
        count: int = 4,
        query_text: str = "",
    ) -> list[dict[str, Any]]:
        assert self.client is not None
        results: list[dict[str, Any]] = []
        if query_vector:
            payload = {
                "query_embedding": query_vector,
                "match_threshold": 0.25,
                "match_count": count,
                "filter_business_id": business_id,
            }
            resp = await self.client.post("/rpc/match_hr_policies", json=payload)
            if resp.status_code == 200:
                results = resp.json() or []
            else:
                logger.warning("RPC match_hr_policies returned %s: %s", resp.status_code, resp.text)

        # Fallback / supplement with keyword match over business chunks if vector search returned nothing
        if not results and query_text:
            all_chunks = await self._get(
                "hr_policy_chunks",
                {"business_id": f"eq.{business_id}", "select": "id,business_id,document_name,chunk_index,content"},
            )
            tokens = [w for w in "".join(c if c.isalnum() else " " for c in query_text.lower()).split() if len(w) > 2]
            scored = []
            for ch in all_chunks:
                txt = str(ch.get("content") or "").lower()
                hits = sum(1 for t in tokens if t in txt)
                if hits > 0:
                    scored.append((hits, ch))
            scored.sort(key=lambda x: x[0], reverse=True)
            results = [{**c, "similarity": round(min(0.95, 0.4 + h * 0.1), 2)} for h, c in scored[:count]]
        return results

    # Ledger & Accounting
    @staticmethod
    def _normalize_ledger_row(row: dict[str, Any]) -> dict[str, Any]:
        import re
        desc = str(row.get("description") or "")
        voided_reason = row.get("voided_reason")
        is_voided = bool(row.get("is_voided", False)) or row.get("reference_type") == "voided"
        m_void = re.match(r"^\[VOIDED:\s*([^\]]+)\]\s*(.*)$", desc)
        if m_void:
            is_voided = True
            if not voided_reason:
                voided_reason = m_void.group(1).strip()
            desc = m_void.group(2).strip()
        contact_name = row.get("contact_name")
        m_party = re.search(r"\s*\[Party:\s*([^\]]+)\]$", desc)
        if m_party:
            if not contact_name:
                contact_name = m_party.group(1).strip()
            desc = desc[:m_party.start()].strip()

        if "entry_date" in row and "amount" in row and "entry_type" in row:
            return {**row, "description": desc, "contact_name": contact_name, "is_voided": is_voided, "voided_reason": voided_reason}
        debit = float(row.get("debit") or 0.0)
        credit = float(row.get("credit") or 0.0)
        entry_type = row.get("entry_type") or ("revenue" if credit > 0 and debit == 0 else "expense")
        amount = float(row.get("amount") if row.get("amount") is not None else (credit if entry_type == "revenue" else debit))
        return {
            **row,
            "description": desc,
            "contact_name": contact_name,
            "entry_date": str(row.get("entry_date") or row.get("transaction_date") or datetime.now(UTC).date().isoformat()),
            "entry_type": entry_type,
            "category": row.get("category") or row.get("account_type") or "General",
            "amount": amount,
            "source": row.get("source") or row.get("reference_type") or "manual",
            "is_voided": is_voided,
            "voided_reason": voided_reason,
        }

    async def get_ledger_entries(
        self,
        business_id: str,
        from_date: str | None = None,
        to_date: str | None = None,
        entry_type: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "business_id": f"eq.{business_id}",
            "select": "*",
            "order": "created_at.desc",
            "limit": str(limit),
        }
        rows = await self._get("ledger_entries", params)
        normalized = [self._normalize_ledger_row(r) for r in rows]
        if from_date:
            normalized = [r for r in normalized if str(r.get("entry_date", "")) >= from_date]
        if to_date:
            normalized = [r for r in normalized if str(r.get("entry_date", "")) <= to_date]
        if entry_type:
            normalized = [r for r in normalized if r.get("entry_type") == entry_type]
        return normalized

    async def create_ledger_entry(self, data: dict[str, Any]) -> dict[str, Any]:
        assert self.client is not None
        headers = {**self.headers, "Prefer": "return=representation"}
        resp = await self.client.post("/ledger_entries", json=data, headers=headers)
        if resp.status_code in (200, 201):
            rows = resp.json()
            return self._normalize_ledger_row(rows[0]) if rows else self._normalize_ledger_row(data)
        # Fallback for legacy Supabase ledger_entries schema (transaction_date, account_type, debit, credit)
        if resp.status_code == 400 and "PGRST204" in resp.text:
            amt = float(data.get("amount") or 0.0)
            is_rev = data.get("entry_type") == "revenue"
            desc = data.get("description") or data.get("category") or "Ledger entry"
            party = str(data.get("contact_name") or "").strip()
            if party:
                desc = f"{desc} [Party: {party}]"
            legacy_doc = {
                "id": data.get("id") or str(uuid.uuid4()),
                "business_id": data["business_id"],
                "transaction_date": str(data.get("entry_date") or datetime.now(UTC).date().isoformat()),
                "description": desc,
                "account_type": data.get("category") or ("Revenue" if is_rev else "Expense"),
                "debit": 0.0 if is_rev else amt,
                "credit": amt if is_rev else 0.0,
                "reference_type": data.get("source") or "manual",
            }
            res = await self._post("ledger_entries", legacy_doc)
            row = res[0] if res and isinstance(res, list) else legacy_doc
            return self._normalize_ledger_row({**data, **row})
        logger.error("Supabase POST /ledger_entries error: %s %s", resp.status_code, resp.text)
        raise HTTPException(status_code=502, detail="The database could not save this record. Please try again.")

    async def void_ledger_entry(self, entry_id: str, business_id: str, reason: str) -> dict[str, Any] | None:
        assert self.client is not None
        headers = {**self.headers, "Prefer": "return=representation"}
        params = {"id": f"eq.{entry_id}", "business_id": f"eq.{business_id}"}
        updates = {"is_voided": True, "voided_reason": reason}
        resp = await self.client.patch("/ledger_entries", params=params, json=updates, headers=headers)
        if resp.status_code in (200, 204):
            rows = resp.json() if resp.status_code == 200 else []
            return self._normalize_ledger_row(rows[0]) if isinstance(rows, list) and rows else {"id": entry_id, **updates}
        # Legacy ledger_entries schema lacks is_voided/voided_reason columns
        if resp.status_code == 400 and "PGRST204" in resp.text:
            existing_rows = await self._get("ledger_entries", {**params, "select": "*"})
            if not existing_rows:
                return None
            existing = existing_rows[0]
            old_desc = str(existing.get("description") or "Ledger entry")
            if not old_desc.startswith("[VOIDED:"):
                old_desc = f"[VOIDED: {reason}] {old_desc}"
            legacy_updates = {
                "reference_type": "voided",
                "description": old_desc,
                "debit": 0.0,
                "credit": 0.0,
            }
            res = await self._patch("ledger_entries", params, legacy_updates)
            row = res[0] if res and isinstance(res, list) else {**existing, **legacy_updates}
            return self._normalize_ledger_row(row)
        logger.error("Supabase PATCH /ledger_entries error: %s %s", resp.status_code, resp.text)
        return None

    # Anomalies & Recommendations
    async def get_anomalies(self, business_id: str) -> list[dict[str, Any]]:
        return await self._get("anomalies", {"business_id": f"eq.{business_id}", "select": "*", "order": "detected_at.desc"})

    async def create_anomaly(self, data: dict[str, Any]) -> dict[str, Any]:
        res = await self._post("anomalies", data)
        return res[0] if res and isinstance(res, list) else data

    async def update_anomaly(self, anomaly_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        res = await self._patch("anomalies", {"id": f"eq.{anomaly_id}", "business_id": f"eq.{business_id}"}, updates)
        return res[0] if res and isinstance(res, list) else None

    async def get_financial_recommendations(self, business_id: str) -> list[dict[str, Any]]:
        return await self._get("finance_recommendations", {"business_id": f"eq.{business_id}", "select": "*", "order": "created_at.desc"})

    async def create_financial_recommendation(self, data: dict[str, Any]) -> dict[str, Any]:
        res = await self._post("financial_recommendations", data)
        return res[0] if res and isinstance(res, list) else data

    async def update_financial_recommendation(self, rec_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        res = await self._patch("financial_recommendations", {"id": f"eq.{rec_id}", "business_id": f"eq.{business_id}"}, updates)
        return res[0] if res and isinstance(res, list) else None

    # Audit Logs (Append-Only SEC-10)
    async def record_audit_log(
        self,
        business_id: str,
        user_id: str | None,
        action: str,
        entity_type: str,
        entity_id: str,
        channel: str = "web",
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        log_entry = {
            "id": str(uuid.uuid4()),
            "business_id": business_id,
            "user_id": user_id,
            "action": action,
            "entity_type": entity_type,
            "entity_id": str(entity_id),
            "channel": channel,
            "details": details or {},
            "created_at": datetime.now(UTC).isoformat(),
        }
        try:
            await self._post("audit_logs", log_entry)
        except Exception as exc:
            if action == "admin_workspace_opened":
                raise
            logger.warning("Skipping audit_logs insert due to error: %s", exc)
        return log_entry

    async def get_audit_logs(self, business_id: str, limit: int = 100) -> list[dict[str, Any]]:
        return await self._get(
            "audit_logs",
            {"business_id": f"eq.{business_id}", "select": "*", "order": "created_at.desc", "limit": str(limit)},
        )

    # POS Atomic Checkout
    async def record_pos_sale(
        self,
        business_id: str,
        sale_data: dict[str, Any],
        items_data: list[dict[str, Any]],
    ) -> dict[str, Any]:
        # 1. Insert pos_sales
        sale_res = await self._post("pos_sales", sale_data)
        created_sale = sale_res[0] if sale_res and isinstance(sale_res, list) else sale_data
        sale_id = created_sale["id"]

        # 2. Snapshot cost_price for historical COGS accuracy & decrement stock
        inv_items = await self.get_inventory_items(business_id)
        cost_by_id = {str(x["id"]): float(x.get("cost_price") or 0.0) for x in inv_items}
        stock_by_id = {str(x["id"]): int(x.get("stock") or 0) for x in inv_items}
        for it in items_data:
            it["sale_id"] = sale_id
            pid = str(it.get("product_id") or "")
            if it.get("cost_price") is None:
                it["cost_price"] = cost_by_id.get(pid, 0.0)
        try:
            await self._post("pos_sale_items", items_data)
        except Exception:
            # Fallback if Supabase pos_sale_items table lacks cost_price column
            stripped = [{k: v for k, v in it.items() if k != "cost_price"} for it in items_data]
            await self._post("pos_sale_items", stripped)

        for it in items_data:
            pid = str(it.get("product_id") or "")
            if pid and pid in stock_by_id:
                new_qty = max(0, stock_by_id[pid] - abs(int(it.get("quantity", 1))))
                try:
                    await self.update_inventory_item(pid, business_id, {"stock": new_qty})
                    stock_by_id[pid] = new_qty
                except Exception:
                    pass

        # 3. Insert ledger revenue entry
        ledger_entry = {
            "id": str(uuid.uuid4()),
            "business_id": business_id,
            "entry_date": datetime.now(UTC).date().isoformat(),
            "entry_type": "revenue",
            "category": "Sales",
            "amount": float(sale_data.get("total", 0.0)),
            "description": f"POS Sale {sale_data.get('invoice_number')}",
            "source": "pos",
            "created_at": datetime.now(UTC).isoformat(),
        }
        await self._post("ledger_entries", ledger_entry)

        # 4. Write stock history (audit trail only: the sale, line items, stock and
        # ledger are already saved, so a schema mismatch here must not fail checkout)
        for it in items_data:
            if it.get("product_id"):
                pid = str(it["product_id"])
                qty = abs(int(it.get("quantity", 1)))
                new_stock = stock_by_id.get(pid, 0)
                sh = {
                    "id": str(uuid.uuid4()),
                    "business_id": business_id,
                    "product_id": it["product_id"],
                    "change_qty": -qty,
                    "new_stock": new_stock,
                    # Legacy column names used by older Supabase schemas
                    "quantity_change": -qty,
                    "previous_quantity": new_stock + qty,
                    "new_quantity": new_stock,
                    "change_type": "sale",
                    "reason": "sale",
                    "reference_id": sale_data.get("invoice_number"),
                    "created_at": datetime.now(UTC).isoformat(),
                }
                try:
                    await self._post("stock_history", sh)
                except Exception as exc:
                    logger.warning("Skipping stock_history insert for %s: %s", pid, exc)

        return created_sale

    async def get_pos_sales(self, business_id: str, limit: int = 100) -> list[dict[str, Any]]:
        # record_pos_sale writes to pos_sales (the table the schema defines). Read the
        # same table; fall back to the legacy pos_orders table only if it has nothing.
        params = {
            "business_id": f"eq.{business_id}",
            "select": "*",
            "order": "created_at.desc",
            "limit": str(limit),
        }
        orders = await self._get("pos_sales", params)
        if not orders:
            orders = await self._get("pos_orders", params)
        return [
            {
                **o,
                "invoice_number": o.get("invoice_number") or o.get("order_number") or str(o.get("id", ""))[:8],
                "total": float(o.get("total") if o.get("total") is not None else o.get("total_amount", 0.0)),
                "customer_name": o.get("customer_name") or "Walk-in Customer",
            }
            for o in orders
        ]

    async def get_pos_sale_items(self, business_id: str) -> list[dict[str, Any]]:
        try:
            sales = await self._get("pos_sales", {"business_id": f"eq.{business_id}", "select": "id"})
            sale_ids = [str(s["id"]) for s in sales if s.get("id")]
            if not sale_ids:
                return []
            items = await self._get("pos_sale_items", {"sale_id": f"in.({','.join(sale_ids)})", "select": "*"})
            return [dict(it) for it in items]
        except Exception:
            return []

    # Inventory & Suppliers
    async def get_suppliers(self, business_id: str) -> list[dict[str, Any]]:
        return await self._get("suppliers", {"business_id": f"eq.{business_id}", "select": "*", "order": "name.asc"})

    async def create_supplier(self, data: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "id": data.get("id") or str(uuid.uuid4()),
            "business_id": data["business_id"],
            "name": data["name"],
            "contact_person": data.get("contact_person") or data["name"],
            "email": data.get("email") or "",
            "phone": data.get("phone") or "",
            "categories": data.get("categories") or [],
            "payment_terms": data.get("payment_terms") or "Net 15",
            "lead_time": int(data.get("lead_time") or 3),
        }
        res = await self._post("suppliers", payload)
        return res[0] if res and isinstance(res, list) else payload

    async def get_inventory_items(self, business_id: str) -> list[dict[str, Any]]:
        items = await self._get("inventory_items", {"business_id": f"eq.{business_id}", "select": "*", "order": "created_at.desc"})
        suppliers = await self.get_suppliers(business_id)
        sup_map = {str(s["id"]): s for s in suppliers}
        normalized = []
        for it in items:
            sup = sup_map.get(str(it.get("supplier_id") or ""))
            normalized.append({
                "id": str(it["id"]),
                "business_id": str(it["business_id"]),
                "name": it.get("name", ""),
                "sku": it.get("sku") or "",
                "category": it.get("category") or "General",
                "stock": int(it.get("stock") or 0),
                "threshold": int(it.get("threshold") or 10),
                "price": float(it.get("price") or 0.0),
                "cost_price": float(it.get("cost_price") or 0.0),
                "unit": it.get("unit") or "units",
                "trend": it.get("trend") or "flat",
                "reordered": bool(it.get("reordered", False)),
                "supplier_id": it.get("supplier_id"),
                "supplierName": (sup or {}).get("name") or "Local Supplier",
                "supplierEmail": (sup or {}).get("email") or "",
                "supplierPhone": (sup or {}).get("phone") or "",
                "created_at": it.get("created_at"),
            })
        return normalized

    async def create_inventory_item(self, data: dict[str, Any]) -> dict[str, Any]:
        business_id = str(data["business_id"])
        supplier_id = data.get("supplier_id")
        sup_name = str(data.get("supplierName") or data.get("supplier_name") or "").strip()
        sup_email = str(data.get("supplierEmail") or data.get("supplier_email") or "").strip()
        sup_phone = str(data.get("supplierPhone") or data.get("supplier_phone") or "").strip()
        if not supplier_id and sup_name:
            suppliers = await self.get_suppliers(business_id)
            match = next((s for s in suppliers if s.get("name", "").strip().lower() == sup_name.lower()), None)
            if match:
                supplier_id = match["id"]
            else:
                created_sup = await self.create_supplier({
                    "business_id": business_id,
                    "name": sup_name,
                    "email": sup_email,
                    "phone": sup_phone,
                })
                supplier_id = created_sup["id"]

        payload = {
            "id": data.get("id") or str(uuid.uuid4()),
            "business_id": business_id,
            "sku": data.get("sku") or f"SKU-{uuid.uuid4().hex[:6].upper()}",
            "name": data["name"],
            "category": data.get("category") or "General",
            "price": float(data.get("price") or 0.0),
            "cost_price": float(data["cost_price"] if data.get("cost_price") is not None else (data.get("price") or 0.0)),
            "stock": int(data.get("stock") or 0),
            "threshold": int(data.get("threshold") or 10),
            "unit": data.get("unit") or "units",
            "trend": data.get("trend") or "flat",
            "reordered": bool(data.get("reordered", False)),
        }
        if supplier_id:
            payload["supplier_id"] = supplier_id
        res = await self._post("inventory_items", payload)
        row = res[0] if res and isinstance(res, list) else payload
        return {
            **payload,
            **row,
            "id": str(row.get("id") or payload["id"]),
            "supplierName": sup_name or "Local Supplier",
            "supplierEmail": sup_email,
            "supplierPhone": sup_phone,
            "description": data.get("description") or "",
        }

    async def update_inventory_item(self, item_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        allowed = {k: v for k, v in updates.items() if k in ("name", "sku", "category", "price", "cost_price", "stock", "threshold", "unit", "trend", "reordered", "supplier_id")}
        if not allowed:
            return None
        res = await self._patch("inventory_items", {"id": f"eq.{item_id}", "business_id": f"eq.{business_id}"}, allowed)
        return res[0] if res and isinstance(res, list) else None

    async def delete_inventory_item(self, item_id: str, business_id: str) -> bool:
        assert self.client is not None
        resp = await self.client.delete("/inventory_items", params={"id": f"eq.{item_id}", "business_id": f"eq.{business_id}"})
        return resp.status_code in (200, 204)

    # Purchase Orders
    async def get_purchase_orders(self, business_id: str) -> list[dict[str, Any]]:
        return await self._get("purchase_orders", {"business_id": f"eq.{business_id}", "select": "*", "order": "created_at.desc"})

    async def create_purchase_order(self, data: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "id": data.get("id") or str(uuid.uuid4()),
            "business_id": data["business_id"],
            "supplier_name": data["supplier_name"],
            "supplier_email": data.get("supplier_email") or "",
            "supplier_phone": data.get("supplier_phone") or "",
            "status": data.get("status") or "pending_approval",
            "total_amount": float(data.get("total_amount") or 0.0),
            "notes": data.get("notes") or "",
            "requested_by": data.get("requested_by"),
        }
        res = await self._post("purchase_orders", payload)
        row = res[0] if res and isinstance(res, list) else payload
        if data.get("product_id") and data.get("quantity"):
            try:
                await self._post("purchase_order_items", {
                    "id": str(uuid.uuid4()),
                    "business_id": data["business_id"],
                    "purchase_order_id": row["id"],
                    "product_id": data["product_id"],
                    "quantity": int(data["quantity"]),
                    "unit_cost": float(data.get("unit_cost") or 0.0),
                })
            except Exception as exc:
                logger.warning("Skipping purchase_order_items insert: %s", exc)
        return row

    async def update_purchase_order(self, po_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        res = await self._patch("purchase_orders", {"id": f"eq.{po_id}", "business_id": f"eq.{business_id}"}, updates)
        return res[0] if res and isinstance(res, list) else None

    # Communications (stored in customer_messages with structured JSON envelope for full metadata)
    @staticmethod
    def _decode_comm(row: dict[str, Any]) -> dict[str, Any]:
        raw_msg = str(row.get("message") or "")
        meta: dict[str, Any] = {}
        body = raw_msg
        if raw_msg.startswith("<!--COMM_META:") and "-->" in raw_msg:
            end_idx = raw_msg.index("-->")
            try:
                meta = json.loads(raw_msg[len("<!--COMM_META:"):end_idx])
                body = raw_msg[end_idx + 3:].lstrip("\n")
            except Exception:
                pass
        return {
            "id": str(row["id"]),
            "business_id": str(row["business_id"]),
            "channel": row.get("channel") or meta.get("channel") or "email",
            "direction": row.get("direction") or "outbound",
            "recipient_name": meta.get("recipient_name") or "Recipient",
            "recipient_email": meta.get("recipient_email") or "",
            "recipient_phone": meta.get("recipient_phone") or "",
            "subject": meta.get("subject") or "",
            "message": body,
            "draft_type": meta.get("draft_type") or "Follow-up",
            "po_id": meta.get("po_id"),
            "po_reference": meta.get("po_reference"),
            "error_message": meta.get("error_message"),
            "status": row.get("status") or meta.get("status") or "draft",
            "sent_at": row.get("sent_at"),
            "created_at": row.get("created_at"),
        }

    @staticmethod
    def _encode_comm_message(data: dict[str, Any]) -> str:
        meta = {
            "recipient_name": data.get("recipient_name") or "Recipient",
            "recipient_email": data.get("recipient_email") or "",
            "recipient_phone": data.get("recipient_phone") or "",
            "subject": data.get("subject") or "",
            "draft_type": data.get("draft_type") or "Follow-up",
            "po_id": data.get("po_id"),
            "po_reference": data.get("po_reference"),
            "error_message": data.get("error_message"),
            "status": data.get("status") or "draft",
        }
        return f"<!--COMM_META:{json.dumps(meta)}-->\n{data.get('message') or ''}"

    async def get_communications(self, business_id: str) -> list[dict[str, Any]]:
        rows = await self._get("customer_messages", {"business_id": f"eq.{business_id}", "select": "*", "order": "created_at.desc"})
        return [self._decode_comm(r) for r in rows]

    async def create_communication(self, data: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "id": data.get("id") or str(uuid.uuid4()),
            "business_id": data["business_id"],
            "channel": data.get("channel") or "email",
            "direction": data.get("direction") or "outbound",
            "message": self._encode_comm_message(data),
            "status": data.get("status") or "draft",
        }
        if data.get("customer_id"):
            payload["customer_id"] = data["customer_id"]
        if data.get("sent_at"):
            payload["sent_at"] = data["sent_at"]
        res = await self._post("customer_messages", payload)
        row = res[0] if res and isinstance(res, list) else payload
        return self._decode_comm(row)

    async def update_communication(self, comm_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        rows = await self._get("customer_messages", {"id": f"eq.{comm_id}", "business_id": f"eq.{business_id}", "select": "*"})
        if not rows:
            return None
        current = self._decode_comm(rows[0])
        merged = {**current, **updates}
        patch_payload: dict[str, Any] = {
            "message": self._encode_comm_message(merged),
            "status": merged.get("status", "draft"),
        }
        if "channel" in updates:
            patch_payload["channel"] = updates["channel"]
        if "sent_at" in updates:
            patch_payload["sent_at"] = updates["sent_at"]
        if "approved_by" in updates:
            patch_payload["approved_by"] = updates["approved_by"]
        res = await self._patch("customer_messages", {"id": f"eq.{comm_id}", "business_id": f"eq.{business_id}"}, patch_payload)
        row = res[0] if res and isinstance(res, list) else {**rows[0], **patch_payload}
        return self._decode_comm(row)

    async def delete_communication(self, comm_id: str, business_id: str) -> bool:
        assert self.client is not None
        resp = await self.client.delete("/customer_messages", params={"id": f"eq.{comm_id}", "business_id": f"eq.{business_id}"})
        return resp.status_code in (200, 204)

    # Compatibility methods
    async def get_workspace(self, business_id: str) -> dict[str, Any] | None:
        rows = await self._get("workspaces", {"business_id": f"eq.{business_id}", "select": "*"})
        return rows[0] if rows else None

    async def save_workspace(self, business_id: str, state: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "business_id": business_id,
            "state": state,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        headers = {**self.headers, "Prefer": "resolution=merge-duplicates,return=representation"}
        assert self.client is not None
        resp = await self.client.post("/workspaces", json=payload, headers=headers)
        if resp.status_code in (200, 201):
            rows = resp.json()
            return rows[0] if isinstance(rows, list) and rows else payload
        return payload

    async def get_conversation(self, conversation_id: str, user_id: str) -> dict[str, Any] | None:
        rows = await self._get("conversations", {"id": f"eq.{conversation_id}", "user_id": f"eq.{user_id}", "select": "*"})
        return rows[0] if rows else None

    async def save_conversation(self, conversation_id: str, user_id: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        payload = {
            "id": conversation_id,
            "user_id": user_id,
            "messages": messages,
            "updated_at": datetime.now(UTC).isoformat(),
        }
        headers = {**self.headers, "Prefer": "resolution=merge-duplicates,return=representation"}
        assert self.client is not None
        await self.client.post("/conversations", json=payload, headers=headers)
        return payload

    async def insert_knowledge(self, doc: dict[str, Any]) -> dict[str, Any]:
        res = await self._post("business_knowledge", doc)
        return res[0] if res and isinstance(res, list) else doc

    async def search_knowledge(
        self,
        query_embedding: list[float],
        *,
        business_id: str,
        threshold: float = 0.5,
        count: int = 4,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        assert self.client is not None
        rpc_payload: dict[str, Any] = {
            "query_embedding": query_embedding,
            "match_business_id": business_id,
            "match_threshold": threshold,
            "match_count": count,
        }
        if category is not None:
            rpc_payload["filter_category"] = category
        resp = await self.client.post("/rpc/match_business_knowledge", json=rpc_payload)
        if resp.status_code == 200:
            return resp.json()
        logger.warning("Supabase RPC match_business_knowledge returned %s: %s", resp.status_code, resp.text)
        return []


class SQLiteAdapter:
    """Complete SQLite implementation supporting all 24 SMEO tables."""

    def __init__(self, db_path: str = "vantage.sqlite3"):
        self.db_path = db_path
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        conn = self._get_conn()
        cur = conn.cursor()
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS businesses (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                industry TEXT DEFAULT 'Retail',
                currency TEXT DEFAULT 'PKR',
                tax_rate REAL DEFAULT 0.0,
                annual_leave_days INTEGER DEFAULT 14,
                working_days_per_month INTEGER DEFAULT 26,
                low_stock_threshold_default INTEGER DEFAULT 20,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                business_id TEXT,
                full_name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                phone_number TEXT UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                status TEXT DEFAULT 'active',
                failed_login_count INTEGER DEFAULT 0,
                plan TEXT DEFAULT 'standard',
                owner_id TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
        """)
        conn.commit()

        # Migrate existing businesses table if created by previous version
        biz_cols = {col[1] for col in conn.execute("PRAGMA table_info(businesses)").fetchall()}
        for col_name, col_type in [
            ("annual_leave_allowance", "INTEGER DEFAULT 14"),
            ("annual_leave_days", "INTEGER DEFAULT 14"),
            ("working_days_per_month", "INTEGER DEFAULT 26"),
            ("low_stock_threshold_default", "INTEGER DEFAULT 10"),
            ("tax_rate", "REAL DEFAULT 0.0"),
            ("currency", "TEXT DEFAULT 'PKR'"),
            ("industry", "TEXT DEFAULT 'Retail'"),
            ("updated_at", "TEXT DEFAULT ''"),
        ]:
            if col_name not in biz_cols:
                try:
                    conn.execute(f"ALTER TABLE businesses ADD COLUMN {col_name} {col_type}")
                except Exception:
                    pass

        # Migrate existing users table if created by previous version
        user_cols = {col[1] for col in conn.execute("PRAGMA table_info(users)").fetchall()}
        if "business_id" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN business_id TEXT")
        if "full_name" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN full_name TEXT DEFAULT ''")
        if "phone_number" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN phone_number TEXT")
        if "status" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN status TEXT DEFAULT 'active'")
        if "failed_login_count" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN failed_login_count INTEGER DEFAULT 0")
        if "updated_at" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN updated_at TEXT DEFAULT ''")
        conn.commit()

        cur.executescript("""

            CREATE TABLE IF NOT EXISTS subscriptions (
                id TEXT PRIMARY KEY,
                business_id TEXT UNIQUE NOT NULL,
                plan TEXT DEFAULT 'standard',
                ai_query_allowance INTEGER DEFAULT 500,
                ai_queries_used INTEGER DEFAULT 0,
                status TEXT DEFAULT 'active',
                current_period_end TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ai_usage_logs (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                user_id TEXT,
                agent_type TEXT,
                model TEXT,
                prompt_tokens INTEGER DEFAULT 0,
                completion_tokens INTEGER DEFAULT 0,
                total_tokens INTEGER DEFAULT 0,
                endpoint TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS contacts (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                name TEXT NOT NULL,
                type TEXT NOT NULL,
                contact_person TEXT,
                phone TEXT,
                email TEXT,
                address TEXT,
                debit REAL DEFAULT 0.0,
                credit_limit REAL DEFAULT 0.0,
                payment_terms TEXT,
                lead_time_days INTEGER DEFAULT 3,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS products (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                sku TEXT NOT NULL,
                barcode TEXT,
                name TEXT NOT NULL,
                category TEXT DEFAULT 'General',
                cost_price REAL DEFAULT 0.0,
                selling_price REAL DEFAULT 0.0,
                stock_units INTEGER DEFAULT 0,
                max_capacity INTEGER DEFAULT 200,
                reorder_threshold INTEGER DEFAULT 20,
                supplier_id TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(business_id, sku)
            );

            CREATE TABLE IF NOT EXISTS stock_history (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                product_id TEXT NOT NULL,
                change_qty INTEGER NOT NULL,
                new_stock INTEGER NOT NULL,
                reason TEXT NOT NULL,
                reference_id TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS reorder_actions (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                product_id TEXT NOT NULL,
                supplier_id TEXT,
                recommended_qty INTEGER NOT NULL,
                status TEXT DEFAULT 'draft',
                approved_by TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS ledger_entries (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                entry_date TEXT NOT NULL,
                entry_type TEXT NOT NULL,
                category TEXT NOT NULL,
                amount REAL NOT NULL,
                contact_id TEXT,
                description TEXT,
                source TEXT NOT NULL,
                is_voided INTEGER DEFAULT 0,
                voided_reason TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS anomalies (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                type TEXT NOT NULL,
                category TEXT,
                description TEXT NOT NULL,
                amount REAL,
                baseline_amount REAL,
                status TEXT DEFAULT 'open',
                detected_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS financial_recommendations (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                title TEXT NOT NULL,
                detail TEXT NOT NULL,
                estimated_saving_pkr REAL DEFAULT 0.0,
                runway_boost_months REAL DEFAULT 0.0,
                status TEXT DEFAULT 'pending',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS communication_drafts (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                customer_id TEXT,
                recipient_name TEXT NOT NULL,
                recipient_contact TEXT NOT NULL,
                channel TEXT DEFAULT 'email',
                subject TEXT,
                content TEXT NOT NULL,
                draft_type TEXT DEFAULT 'follow_up',
                status TEXT DEFAULT 'pending',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS dispatch_log (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                draft_id TEXT,
                channel TEXT NOT NULL,
                recipient TEXT NOT NULL,
                status TEXT NOT NULL,
                error_message TEXT,
                dispatched_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS employees (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                user_id TEXT,
                full_name TEXT NOT NULL,
                email TEXT NOT NULL,
                phone TEXT,
                role TEXT NOT NULL,
                base_salary REAL DEFAULT 0.0,
                employment_status TEXT DEFAULT 'active',
                join_date TEXT NOT NULL,
                department TEXT DEFAULT 'Operations',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS attendance_records (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                work_date TEXT NOT NULL,
                check_in TEXT,
                check_out TEXT,
                net_hours REAL DEFAULT 0.0,
                status TEXT DEFAULT 'incomplete',
                correction_reason TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(employee_id, work_date)
            );

            CREATE TABLE IF NOT EXISTS leave_requests (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                leave_type TEXT NOT NULL,
                reason TEXT,
                status TEXT DEFAULT 'pending',
                is_flagged INTEGER DEFAULT 0,
                flag_reason TEXT,
                reviewed_by TEXT,
                review_comment TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS payroll_runs (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                payroll_month TEXT NOT NULL,
                status TEXT DEFAULT 'draft',
                total_net_salary REAL DEFAULT 0.0,
                approved_by TEXT,
                approved_at TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(business_id, payroll_month)
            );

            CREATE TABLE IF NOT EXISTS payslips (
                id TEXT PRIMARY KEY,
                payroll_run_id TEXT NOT NULL,
                employee_id TEXT NOT NULL,
                base_salary REAL NOT NULL,
                unpaid_leave_days INTEGER DEFAULT 0,
                leave_deduction REAL DEFAULT 0.0,
                bonus_overtime REAL DEFAULT 0.0,
                net_salary REAL NOT NULL,
                status TEXT DEFAULT 'complete',
                notes TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(payroll_run_id, employee_id)
            );

            CREATE TABLE IF NOT EXISTS hr_policy_chunks (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                document_name TEXT NOT NULL,
                content TEXT NOT NULL,
                chunk_index INTEGER DEFAULT 0,
                embedding_json TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pos_sales (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                invoice_number TEXT NOT NULL,
                cashier_id TEXT,
                customer_id TEXT,
                customer_name TEXT,
                subtotal REAL DEFAULT 0.0,
                discount REAL DEFAULT 0.0,
                tax REAL DEFAULT 0.0,
                total REAL DEFAULT 0.0,
                payment_method TEXT DEFAULT 'cash',
                status TEXT DEFAULT 'completed',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pos_sale_items (
                id TEXT PRIMARY KEY,
                sale_id TEXT NOT NULL,
                product_id TEXT,
                item_name TEXT NOT NULL,
                quantity INTEGER NOT NULL,
                unit_price REAL NOT NULL,
                cost_price REAL DEFAULT 0.0,
                subtotal REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS whatsapp_message_log (
                id TEXT PRIMARY KEY,
                business_id TEXT,
                sender_phone TEXT NOT NULL,
                message_direction TEXT NOT NULL,
                message_text TEXT,
                raw_payload TEXT,
                status TEXT DEFAULT 'processed',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_logs (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                user_id TEXT,
                action TEXT NOT NULL,
                entity_type TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                channel TEXT NOT NULL,
                details TEXT DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS workspaces (
                business_id TEXT PRIMARY KEY,
                state TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL,
                messages TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS purchase_orders (
                id TEXT PRIMARY KEY,
                business_id TEXT NOT NULL,
                supplier_name TEXT NOT NULL,
                supplier_email TEXT,
                supplier_phone TEXT,
                status TEXT DEFAULT 'pending_approval',
                total_amount REAL DEFAULT 0.0,
                notes TEXT,
                requested_by TEXT,
                approved_by TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT
            );
        """)
        for ddl in (
            "ALTER TABLE products ADD COLUMN description TEXT",
            "ALTER TABLE products ADD COLUMN supplier_name TEXT",
            "ALTER TABLE products ADD COLUMN supplier_email TEXT",
            "ALTER TABLE products ADD COLUMN supplier_phone TEXT",
            "ALTER TABLE products ADD COLUMN reordered INTEGER DEFAULT 0",
            "ALTER TABLE subscriptions ADD COLUMN current_period_start TEXT",
            "ALTER TABLE communication_drafts ADD COLUMN po_id TEXT",
            "ALTER TABLE communication_drafts ADD COLUMN po_reference TEXT",
            "ALTER TABLE communication_drafts ADD COLUMN error_message TEXT",
            "ALTER TABLE communication_drafts ADD COLUMN sent_at TEXT",
            "ALTER TABLE pos_sale_items ADD COLUMN cost_price REAL DEFAULT 0.0",
            "ALTER TABLE businesses ADD COLUMN status TEXT DEFAULT 'active'",
        ):
            try:
                cur.execute(ddl)
            except Exception:
                pass
        conn.commit()
        conn.close()

    async def connect(self) -> None:
        self._init_db()

    async def close(self) -> None:
        pass

    # Users
    async def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM users WHERE lower(email) = lower(?)", (email.strip(),)).fetchone()
        conn.close()
        if not row:
            return None
        d = dict(row)
        d["business"] = d.get("business_id", "")
        d["owner"] = d.get("full_name", "")
        return d

    async def get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        conn.close()
        if not row:
            return None
        d = dict(row)
        d["business"] = d.get("business_id", "")
        d["owner"] = d.get("full_name", "")
        return d

    async def get_user_by_phone(self, phone: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM users WHERE phone_number = ?", (phone,)).fetchone()
        conn.close()
        return dict(row) if row else None

    async def create_user(self, user_data: dict[str, Any], auth_password: str | None = None) -> dict[str, Any]:
        conn = self._get_conn()
        user_id = user_data.get("id") or str(uuid.uuid4())
        created_at = str(user_data.get("created_at") or datetime.now(UTC).isoformat())
        full_name = user_data.get("full_name") or user_data.get("owner", "")
        biz_id = user_data.get("business_id") or user_data.get("business", user_id)

        try:
            cursor = conn.execute("PRAGMA table_info(users)")
            existing_cols = {row[1] for row in cursor.fetchall()}
            
            insert_data = {
                "id": user_id,
                "business_id": biz_id,
                "full_name": full_name,
                "email": user_data["email"].lower(),
                "phone_number": user_data.get("phone_number"),
                "password_hash": user_data["password_hash"],
                "role": user_data["role"],
                "status": user_data.get("status", "active"),
                "plan": user_data.get("plan", "standard"),
                "owner_id": user_data.get("owner_id"),
                "created_at": created_at,
                "updated_at": created_at,
            }
            if "business" in existing_cols:
                insert_data["business"] = user_data.get("business", "My Business")
            if "owner" in existing_cols:
                insert_data["owner"] = full_name

            cols = [k for k in insert_data.keys() if k in existing_cols]
            placeholders = ", ".join(["?"] * len(cols))
            col_names = ", ".join(cols)
            vals = [insert_data[c] for c in cols]

            conn.execute(
                f"INSERT INTO users ({col_names}) VALUES ({placeholders})",
                vals,
            )
            # Create business record if not exists
            conn.execute(
                """
                INSERT OR IGNORE INTO businesses (id, name, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                """,
                (biz_id, user_data.get("business", "My Business"), created_at, created_at),
            )
            # Create default subscription
            conn.execute(
                """
                INSERT OR IGNORE INTO subscriptions (id, business_id, plan, ai_query_allowance, ai_queries_used, created_at)
                VALUES (?, ?, ?, 500, 0, ?)
                """,
                (str(uuid.uuid4()), biz_id, user_data.get("plan", "standard"), created_at),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            conn.close()
            err_msg = str(exc).lower()
            if "phone_number" in err_msg:
                raise HTTPException(status_code=409, detail="An account with this phone number already exists") from exc
            raise HTTPException(status_code=409, detail="An account with this email already exists") from exc
        conn.close()
        return {
            **user_data,
            "id": user_id,
            "business_id": biz_id,
            "business": user_data.get("business", "My Business"),
            "owner": full_name,
            "created_at": created_at,
        }

    async def update_user(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.append(user_id)
        conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", vals)
        conn.commit()
        conn.close()
        return await self.get_user_by_id(user_id)

    async def get_team_members(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT id, business_id, full_name, email, phone_number, role, status, plan, created_at FROM users WHERE business_id = ? OR owner_id = ?",
            (business_id, business_id),
        ).fetchall()
        conn.close()
        return [
            {
                "id": r["id"],
                "business_id": r["business_id"],
                "business": r["business_id"],
                "owner": r["full_name"],
                "email": r["email"],
                "phone_number": r["phone_number"],
                "role": r["role"],
                "status": r["status"],
                "plan": r["plan"],
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    # Business Setup
    async def get_business(self, business_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM businesses WHERE id = ?", (business_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

    async def create_business(self, biz_data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        biz_id = biz_data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT OR REPLACE INTO businesses (id, name, industry, currency, tax_rate, annual_leave_days, working_days_per_month, low_stock_threshold_default, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                biz_id,
                biz_data.get("name", "Store"),
                biz_data.get("industry", "Retail"),
                biz_data.get("currency", "PKR"),
                float(biz_data.get("tax_rate", 0.0)),
                int(biz_data.get("annual_leave_days", 14)),
                int(biz_data.get("working_days_per_month", 26)),
                int(biz_data.get("low_stock_threshold_default", 20)),
                now,
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**biz_data, "id": biz_id}

    async def update_business(self, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.append(business_id)
        conn.execute(f"UPDATE businesses SET {', '.join(fields)} WHERE id = ?", vals)
        conn.commit()
        conn.close()
        return await self.get_business(business_id)

    async def list_all_businesses(self) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM businesses ORDER BY created_at DESC").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    async def list_all_users_global(self) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    async def list_all_subscriptions_global(self) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM subscriptions").fetchall()
        conn.close()
        return [dict(r) for r in rows]

    async def list_recent_audit_logs_global(self, limit: int = 50) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM audit_logs ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    async def update_user_by_id(self, user_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        if not updates:
            return None
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.append(user_id)
        conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", vals)
        conn.commit()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

    # Subscriptions & AI Usage
    async def get_subscription(self, business_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM subscriptions WHERE business_id = ?", (business_id,)).fetchone()
        conn.close()
        if not row:
            # create default
            sub = {
                "id": str(uuid.uuid4()),
                "business_id": business_id,
                "plan": "standard",
                "ai_query_allowance": 500,
                "ai_queries_used": 0,
                "status": "active",
                "created_at": datetime.now(UTC).isoformat(),
            }
            conn = self._get_conn()
            conn.execute(
                "INSERT OR IGNORE INTO subscriptions (id, business_id, plan, ai_query_allowance, ai_queries_used, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (sub["id"], business_id, sub["plan"], sub["ai_query_allowance"], sub["ai_queries_used"], sub["created_at"]),
            )
            conn.commit()
            conn.close()
            return sub
        return dict(row)

    async def create_subscription(self, sub_data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        sub_id = sub_data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT OR REPLACE INTO subscriptions (id, business_id, plan, ai_query_allowance, ai_queries_used, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sub_id,
                sub_data["business_id"],
                sub_data.get("plan", "standard"),
                int(sub_data.get("ai_query_allowance", 500)),
                int(sub_data.get("ai_queries_used", 0)),
                sub_data.get("status", "active"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**sub_data, "id": sub_id, "created_at": now}

    async def update_subscription(self, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        if not updates:
            return await self.get_subscription(business_id)
        conn = self._get_conn()
        fields = [f"{k} = ?" for k in updates.keys()]
        vals = list(updates.values()) + [business_id]
        conn.execute(f"UPDATE subscriptions SET {', '.join(fields)} WHERE business_id = ?", vals)
        conn.commit()
        conn.close()
        return await self.get_subscription(business_id)

    async def record_ai_usage(self, usage_data: dict[str, Any]) -> None:
        conn = self._get_conn()
        usage_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO ai_usage_logs (id, business_id, user_id, agent_type, model, prompt_tokens, completion_tokens, total_tokens, endpoint, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                usage_id,
                usage_data["business_id"],
                usage_data.get("user_id"),
                usage_data.get("agent_type", "general"),
                usage_data.get("model", "gpt-4o"),
                usage_data.get("prompt_tokens", 0),
                usage_data.get("completion_tokens", 0),
                usage_data.get("total_tokens", 0),
                usage_data.get("endpoint", ""),
                now,
            ),
        )
        conn.execute(
            "UPDATE subscriptions SET ai_queries_used = ai_queries_used + 1 WHERE business_id = ?",
            (usage_data["business_id"],),
        )
        conn.commit()
        conn.close()

    # Employees
    async def get_employees(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM employees WHERE business_id = ? ORDER BY created_at DESC", (business_id,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    async def get_employee_by_id(self, employee_id: str, business_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM employees WHERE id = ? AND business_id = ?", (employee_id, business_id)).fetchone()
        conn.close()
        return dict(row) if row else None

    async def get_employee_by_user_id(self, user_id: str, business_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM employees WHERE user_id = ? AND business_id = ?", (user_id, business_id)).fetchone()
        conn.close()
        return dict(row) if row else None

    async def create_employee(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        emp_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO employees (id, business_id, user_id, full_name, email, phone, role, base_salary, employment_status, join_date, department, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                emp_id,
                data["business_id"],
                data.get("user_id"),
                data["full_name"],
                data["email"].lower(),
                data.get("phone"),
                data["role"],
                float(data.get("base_salary", 0.0)),
                data.get("employment_status", "active"),
                str(data.get("join_date", date.today().isoformat())),
                data.get("department", "Operations"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": emp_id, "created_at": now}

    async def update_employee(self, employee_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.extend([employee_id, business_id])
        conn.execute(f"UPDATE employees SET {', '.join(fields)} WHERE id = ? AND business_id = ?", vals)
        conn.commit()
        conn.close()
        return await self.get_employee_by_id(employee_id, business_id)

    async def delete_employee_permanently(self, employee_id: str, business_id: str) -> dict[str, Any] | None:
        emp = await self.get_employee_by_id(employee_id, business_id)
        if not emp:
            return None
        conn = self._get_conn()
        try:
            conn.execute("DELETE FROM attendance_records WHERE employee_id = ? AND business_id = ?", (employee_id, business_id))
            conn.execute("DELETE FROM leave_requests WHERE employee_id = ? AND business_id = ?", (employee_id, business_id))
            conn.execute("DELETE FROM payslips WHERE employee_id = ?", (employee_id,))
            cur = conn.execute("DELETE FROM employees WHERE id = ? AND business_id = ?", (employee_id, business_id))
            if emp.get("user_id"):
                conn.execute("UPDATE users SET status = 'suspended' WHERE id = ? AND role != 'owner'", (emp["user_id"],))
            conn.commit()
            deleted = cur.rowcount > 0
        finally:
            conn.close()
        return emp if deleted else None

    # Attendance
    async def get_attendance(
        self,
        business_id: str,
        from_date: str | None = None,
        to_date: str | None = None,
        employee_id: str | None = None,
    ) -> list[dict[str, Any]]:
        conn = self._get_conn()
        sql = "SELECT a.*, e.full_name as employee_name FROM attendance_records a LEFT JOIN employees e ON a.employee_id = e.id WHERE a.business_id = ?"
        params: list[Any] = [business_id]
        if from_date:
            sql += " AND a.work_date >= ?"
            params.append(from_date)
        if to_date:
            sql += " AND a.work_date <= ?"
            params.append(to_date)
        if employee_id:
            sql += " AND a.employee_id = ?"
            params.append(employee_id)
        sql += " ORDER BY a.work_date DESC"
        rows = conn.execute(sql, params).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    async def get_today_attendance(self, employee_id: str, work_date: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM attendance_records WHERE employee_id = ? AND work_date = ?", (employee_id, work_date)).fetchone()
        conn.close()
        return dict(row) if row else None

    async def create_attendance(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        rec_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO attendance_records (id, business_id, employee_id, work_date, check_in, check_out, net_hours, status, correction_reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec_id,
                data["business_id"],
                data["employee_id"],
                data["work_date"],
                data.get("check_in"),
                data.get("check_out"),
                float(data.get("net_hours", 0.0)),
                data.get("status", "incomplete"),
                data.get("correction_reason"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": rec_id, "created_at": now}

    async def update_attendance(self, record_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.extend([record_id, business_id])
        conn.execute(f"UPDATE attendance_records SET {', '.join(fields)} WHERE id = ? AND business_id = ?", vals)
        conn.commit()
        row = conn.execute("SELECT * FROM attendance_records WHERE id = ?", (record_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

    # Leave Requests
    async def get_leave_requests(self, business_id: str, employee_id: str | None = None) -> list[dict[str, Any]]:
        conn = self._get_conn()
        sql = "SELECT l.*, e.full_name as employee_name FROM leave_requests l LEFT JOIN employees e ON l.employee_id = e.id WHERE l.business_id = ?"
        params: list[Any] = [business_id]
        if employee_id:
            sql += " AND l.employee_id = ?"
            params.append(employee_id)
        sql += " ORDER BY l.start_date DESC"
        rows = conn.execute(sql, params).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    async def get_leave_request_by_id(self, leave_id: str, business_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM leave_requests WHERE id = ? AND business_id = ?", (leave_id, business_id)).fetchone()
        conn.close()
        return dict(row) if row else None

    async def create_leave_request(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        leave_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO leave_requests (id, business_id, employee_id, start_date, end_date, leave_type, reason, status, is_flagged, flag_reason, reviewed_by, review_comment, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                leave_id,
                data["business_id"],
                data["employee_id"],
                str(data["start_date"]),
                str(data["end_date"]),
                data.get("leave_type", "annual"),
                data.get("reason"),
                data.get("status", "pending"),
                1 if data.get("is_flagged") else 0,
                data.get("flag_reason"),
                data.get("reviewed_by"),
                data.get("review_comment"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": leave_id, "created_at": now}

    async def update_leave_request(self, leave_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.extend([leave_id, business_id])
        conn.execute(f"UPDATE leave_requests SET {', '.join(fields)} WHERE id = ? AND business_id = ?", vals)
        conn.commit()
        conn.close()
        return await self.get_leave_request_by_id(leave_id, business_id)

    # Payroll Runs & Payslips
    async def get_payroll_runs(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM payroll_runs WHERE business_id = ? ORDER BY payroll_month DESC", (business_id,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    async def get_payroll_run_by_id(self, run_id: str, business_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM payroll_runs WHERE id = ? AND business_id = ?", (run_id, business_id)).fetchone()
        conn.close()
        return dict(row) if row else None

    async def create_payroll_run(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        run_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO payroll_runs (id, business_id, payroll_month, status, total_net_salary, approved_by, approved_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                data["business_id"],
                data["payroll_month"],
                data.get("status", "draft"),
                float(data.get("total_net_salary", 0.0)),
                data.get("approved_by"),
                data.get("approved_at"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": run_id, "created_at": now}

    async def update_payroll_run(self, run_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.extend([run_id, business_id])
        conn.execute(f"UPDATE payroll_runs SET {', '.join(fields)} WHERE id = ? AND business_id = ?", vals)
        conn.commit()
        conn.close()
        return await self.get_payroll_run_by_id(run_id, business_id)

    async def get_payslips_for_run(self, run_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT p.*, e.full_name as employee_name
            FROM payslips p
            LEFT JOIN employees e ON p.employee_id = e.id
            WHERE p.payroll_run_id = ?
            """,
            (run_id,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]
    async def get_payslips_for_employee(self, employee_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT p.*, e.full_name as employee_name, r.payroll_month
            FROM payslips p
            LEFT JOIN employees e ON p.employee_id = e.id
            LEFT JOIN payroll_runs r ON p.payroll_run_id = r.id
            WHERE p.employee_id = ?
            ORDER BY r.payroll_month DESC
            """,
            (employee_id,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    async def get_payslip_by_id(self, payslip_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute(
            """
            SELECT p.*, e.full_name as employee_name
            FROM payslips p
            LEFT JOIN employees e ON p.employee_id = e.id
            WHERE p.id = ?
            """,
            (payslip_id,),
        ).fetchone()
        conn.close()
        return dict(row) if row else None

    async def create_payslip(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        slip_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO payslips (id, payroll_run_id, employee_id, base_salary, unpaid_leave_days, leave_deduction, bonus_overtime, net_salary, status, notes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                slip_id,
                data["payroll_run_id"],
                data["employee_id"],
                float(data["base_salary"]),
                int(data.get("unpaid_leave_days", 0)),
                float(data.get("leave_deduction", 0.0)),
                float(data.get("bonus_overtime", 0.0)),
                float(data["net_salary"]),
                data.get("status", "complete"),
                data.get("notes"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": slip_id}

    async def update_payslip(self, payslip_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.append(payslip_id)
        conn.execute(f"UPDATE payslips SET {', '.join(fields)} WHERE id = ?", vals)
        conn.commit()
        conn.close()
        return await self.get_payslip_by_id(payslip_id)

    # HR Policies RAG
    async def insert_hr_policy_chunk(self, chunk: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        chunk_id = chunk.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO hr_policy_chunks (id, business_id, document_name, content, chunk_index, embedding_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chunk_id,
                chunk["business_id"],
                chunk["document_name"],
                chunk["content"],
                chunk.get("chunk_index", 0),
                json.dumps(chunk.get("embedding", [])),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**chunk, "id": chunk_id}

    async def get_hr_policy_documents(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT DISTINCT document_name, min(created_at) as created_at FROM hr_policy_chunks WHERE business_id = ? GROUP BY document_name",
            (business_id,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    async def delete_hr_policy_document(self, document_name: str, business_id: str) -> bool:
        conn = self._get_conn()
        conn.execute("DELETE FROM hr_policy_chunks WHERE business_id = ? AND document_name = ?", (business_id, document_name))
        conn.commit()
        conn.close()
        return True

    async def search_hr_policies(
        self,
        query_vector: list[float] | None,
        business_id: str,
        count: int = 4,
        query_text: str = "",
    ) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT id, business_id, document_name, chunk_index, content, embedding_json FROM hr_policy_chunks WHERE business_id = ?",
            (business_id,),
        ).fetchall()
        conn.close()
        if not rows:
            return []

        tokens = [w for w in "".join(c if c.isalnum() else " " for c in (query_text or "").lower()).split() if len(w) > 2]
        scored: list[tuple[float, dict[str, Any]]] = []
        for r in rows:
            content = str(r["content"] or "")
            sim = 0.0
            if query_vector and r["embedding_json"]:
                try:
                    emb = json.loads(r["embedding_json"])
                    dot = sum(a * b for a, b in zip(query_vector, emb))
                    na = sum(a * a for a in query_vector) ** 0.5
                    nb = sum(b * b for b in emb) ** 0.5
                    if na > 0 and nb > 0:
                        sim = dot / (na * nb)
                except Exception:
                    pass
            kw_hits = sum(1 for t in tokens if t in content.lower())
            score = sim + (kw_hits * 0.15)
            if not tokens or sim >= 0.25 or kw_hits > 0:
                scored.append((score, {
                    "id": r["id"],
                    "business_id": r["business_id"],
                    "document_name": r["document_name"],
                    "chunk_index": r["chunk_index"],
                    "content": content,
                    "similarity": round(score, 3),
                }))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [item for _, item in scored[:count]]

    # Ledger & Accounting
    async def get_ledger_entries(
        self,
        business_id: str,
        from_date: str | None = None,
        to_date: str | None = None,
        entry_type: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        conn = self._get_conn()
        sql = "SELECT * FROM ledger_entries WHERE business_id = ?"
        params: list[Any] = [business_id]
        if from_date:
            sql += " AND entry_date >= ?"
            params.append(from_date)
        if to_date:
            sql += " AND entry_date <= ?"
            params.append(to_date)
        if entry_type:
            sql += " AND entry_type = ?"
            params.append(entry_type)
        sql += " ORDER BY entry_date DESC, created_at DESC LIMIT ?"
        params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    async def create_ledger_entry(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        entry_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO ledger_entries (id, business_id, entry_date, entry_type, category, amount, contact_id, description, source, is_voided, voided_reason, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry_id,
                data["business_id"],
                str(data.get("entry_date", date.today().isoformat())),
                data["entry_type"],
                data.get("category", "General"),
                float(data["amount"]),
                data.get("contact_id"),
                data.get("description"),
                data.get("source", "manual"),
                1 if data.get("is_voided") else 0,
                data.get("voided_reason"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": entry_id, "created_at": now}

    async def void_ledger_entry(self, entry_id: str, business_id: str, reason: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        conn.execute(
            "UPDATE ledger_entries SET is_voided = 1, voided_reason = ? WHERE id = ? AND business_id = ?",
            (reason, entry_id, business_id),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM ledger_entries WHERE id = ?", (entry_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

    # Anomalies & Recommendations
    async def get_anomalies(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM anomalies WHERE business_id = ? ORDER BY detected_at DESC", (business_id,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    async def create_anomaly(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        anomaly_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO anomalies (id, business_id, type, category, description, amount, baseline_amount, status, detected_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                anomaly_id,
                data["business_id"],
                data["type"],
                data.get("category"),
                data["description"],
                data.get("amount"),
                data.get("baseline_amount"),
                data.get("status", "open"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": anomaly_id, "detected_at": now}

    async def update_anomaly(self, anomaly_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.extend([anomaly_id, business_id])
        conn.execute(f"UPDATE anomalies SET {', '.join(fields)} WHERE id = ? AND business_id = ?", vals)
        conn.commit()
        row = conn.execute("SELECT * FROM anomalies WHERE id = ?", (anomaly_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

    async def get_financial_recommendations(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM financial_recommendations WHERE business_id = ? ORDER BY created_at DESC", (business_id,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    async def create_financial_recommendation(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        rec_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO financial_recommendations (id, business_id, title, detail, estimated_saving_pkr, runway_boost_months, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec_id,
                data["business_id"],
                data["title"],
                data["detail"],
                float(data.get("estimated_saving_pkr", 0.0)),
                float(data.get("runway_boost_months", 0.0)),
                data.get("status", "pending"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": rec_id, "created_at": now}

    async def update_financial_recommendation(self, rec_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        conn = self._get_conn()
        fields = []
        vals = []
        for k, v in updates.items():
            fields.append(f"{k} = ?")
            vals.append(v)
        vals.extend([rec_id, business_id])
        conn.execute(f"UPDATE financial_recommendations SET {', '.join(fields)} WHERE id = ? AND business_id = ?", vals)
        conn.commit()
        row = conn.execute("SELECT * FROM financial_recommendations WHERE id = ?", (rec_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

    # Audit Logs (Append-Only SEC-10)
    async def record_audit_log(
        self,
        business_id: str,
        user_id: str | None,
        action: str,
        entity_type: str,
        entity_id: str,
        channel: str = "web",
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        conn = self._get_conn()
        log_id = str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO audit_logs (id, business_id, user_id, action, entity_type, entity_id, channel, details, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                log_id,
                business_id,
                user_id,
                action,
                entity_type,
                str(entity_id),
                channel,
                json.dumps(details or {}),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {
            "id": log_id,
            "business_id": business_id,
            "user_id": user_id,
            "action": action,
            "entity_type": entity_type,
            "entity_id": str(entity_id),
            "channel": channel,
            "details": details or {},
            "created_at": now,
        }

    async def get_audit_logs(self, business_id: str, limit: int = 100) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM audit_logs WHERE business_id = ? ORDER BY created_at DESC LIMIT ?", (business_id, limit)).fetchall()
        conn.close()
        return [dict(r) for r in rows]


    # POS Atomic Checkout
    async def record_pos_sale(
        self,
        business_id: str,
        sale_data: dict[str, Any],
        items_data: list[dict[str, Any]],
    ) -> dict[str, Any]:
        conn = self._get_conn()
        sale_id = sale_data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        inv_num = sale_data.get("invoice_number") or f"INV-{int(datetime.now().timestamp())}"

        # 1. Sale
        conn.execute(
            """
            INSERT INTO pos_sales (id, business_id, invoice_number, cashier_id, customer_id, customer_name, subtotal, discount, tax, total, payment_method, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                sale_id,
                business_id,
                inv_num,
                sale_data.get("cashier_id"),
                sale_data.get("customer_id"),
                sale_data.get("customer_name", "Walk-in Customer"),
                float(sale_data.get("subtotal", 0.0)),
                float(sale_data.get("discount", 0.0)),
                float(sale_data.get("tax", 0.0)),
                float(sale_data.get("total", 0.0)),
                sale_data.get("payment_method", "cash"),
                sale_data.get("status", "completed"),
                now,
            ),
        )

        # 2. Sale Items (with historical cost_price snapshot) & stock decrement
        for it in items_data:
            item_id = str(uuid.uuid4())
            pid = it.get("product_id")
            unit_cost = it.get("cost_price")
            if unit_cost is None and pid:
                prod_row = conn.execute(
                    "SELECT cost_price FROM products WHERE id = ? AND business_id = ?",
                    (pid, business_id),
                ).fetchone()
                unit_cost = float(prod_row["cost_price"] or 0.0) if prod_row else 0.0
            unit_cost = float(unit_cost or 0.0)
            qty_sold = int(it["quantity"])
            conn.execute(
                """
                INSERT INTO pos_sale_items (id, sale_id, product_id, item_name, quantity, unit_price, cost_price, subtotal)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_id,
                    sale_id,
                    pid,
                    it["item_name"],
                    qty_sold,
                    float(it["unit_price"]),
                    unit_cost,
                    float(it["subtotal"]),
                ),
            )
            # 3. Stock history & decrement product stock
            if pid:
                conn.execute(
                    "UPDATE products SET stock_units = MAX(0, stock_units - ?) WHERE id = ? AND business_id = ?",
                    (abs(qty_sold), pid, business_id),
                )
                sh_id = str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO stock_history (id, business_id, product_id, change_qty, new_stock, reason, reference_id, created_at)
                    VALUES (?, ?, ?, ?, 0, 'sale', ?, ?)
                    """,
                    (sh_id, business_id, pid, -abs(qty_sold), inv_num, now),
                )

        # 4. Ledger entry
        ledger_id = str(uuid.uuid4())
        conn.execute(
            """
            INSERT INTO ledger_entries (id, business_id, entry_date, entry_type, category, amount, description, source, created_at)
            VALUES (?, ?, ?, 'revenue', 'Sales', ?, ?, 'pos', ?)
            """,
            (
                ledger_id,
                business_id,
                datetime.now(UTC).date().isoformat(),
                float(sale_data.get("total", 0.0)),
                f"POS Sale {inv_num}",
                now,
            ),
        )

        conn.commit()
        conn.close()
        return {**sale_data, "id": sale_id, "invoice_number": inv_num, "created_at": now}

    async def get_pos_sales(self, business_id: str, limit: int = 100) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM pos_sales WHERE business_id = ? ORDER BY created_at DESC LIMIT ?",
            (business_id, limit),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    async def get_pos_sale_items(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            """
            SELECT psi.* FROM pos_sale_items psi
            INNER JOIN pos_sales ps ON ps.id = psi.sale_id
            WHERE ps.business_id = ?
            """,
            (business_id,),
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    # Compatibility methods
    async def get_workspace(self, business_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM workspaces WHERE business_id = ?", (business_id,)).fetchone()
        conn.close()
        if not row:
            return None
        return {"business_id": row["business_id"], "state": json.loads(row["state"]), "updated_at": row["updated_at"]}

    async def save_workspace(self, business_id: str, state: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        now = datetime.now(UTC).isoformat()
        conn.execute(
            "INSERT OR REPLACE INTO workspaces (business_id, state, updated_at) VALUES (?, ?, ?)",
            (business_id, json.dumps(state), now),
        )
        conn.commit()
        conn.close()
        return {"business_id": business_id, "state": state, "updated_at": now}

    async def get_conversation(self, conversation_id: str, user_id: str) -> dict[str, Any] | None:
        conn = self._get_conn()
        row = conn.execute("SELECT * FROM conversations WHERE id = ? AND user_id = ?", (conversation_id, user_id)).fetchone()
        conn.close()
        if not row:
            return None
        return {"id": row["id"], "user_id": row["user_id"], "messages": json.loads(row["messages"]), "updated_at": row["updated_at"]}

    async def save_conversation(self, conversation_id: str, user_id: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
        conn = self._get_conn()
        now = datetime.now(UTC).isoformat()
        conn.execute(
            "INSERT OR REPLACE INTO conversations (id, user_id, messages, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (conversation_id, user_id, json.dumps(messages), now, now),
        )
        conn.commit()
        conn.close()
        return {"id": conversation_id, "user_id": user_id, "messages": messages, "updated_at": now}

    async def insert_knowledge(self, doc: dict[str, Any]) -> dict[str, Any]:
        return doc

    async def search_knowledge(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    async def get_ai_usage_logs(self, business_id: str, limit: int = 100) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute(
            "SELECT * FROM ai_usage_logs WHERE business_id = ? ORDER BY created_at DESC LIMIT ?",
            (business_id, limit),
        ).fetchall()
        conn.close()
        return [
            {
                **dict(r),
                "module": dict(r).get("agent_type") or "planner",
            }
            for r in rows
        ]

    async def get_suppliers(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM contacts WHERE business_id = ? AND type = 'supplier' ORDER BY name ASC", (business_id,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    async def create_supplier(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        sup_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            "INSERT INTO contacts (id, business_id, name, type, contact_person, phone, email, created_at) VALUES (?, ?, ?, 'supplier', ?, ?, ?, ?)",
            (sup_id, data["business_id"], data["name"], data.get("contact_person") or data["name"], data.get("phone") or "", data.get("email") or "", now),
        )
        conn.commit()
        conn.close()
        return {**data, "id": sup_id, "created_at": now}

    async def get_inventory_items(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM products WHERE business_id = ? ORDER BY created_at DESC", (business_id,)).fetchall()
        conn.close()
        return [
            {
                "id": r["id"],
                "business_id": r["business_id"],
                "sku": r["sku"],
                "name": r["name"],
                "category": r["category"] or "General",
                "price": float(r["selling_price"] or 0.0),
                "cost_price": float(r["cost_price"] or 0.0),
                "stock": int(r["stock_units"] or 0),
                "threshold": int(r["reorder_threshold"] or 10),
                "supplier_id": r["supplier_id"],
                "supplierName": r["supplier_name"] if "supplier_name" in r.keys() and r["supplier_name"] else "Local Supplier",
                "supplierEmail": r["supplier_email"] if "supplier_email" in r.keys() and r["supplier_email"] else "",
                "supplierPhone": r["supplier_phone"] if "supplier_phone" in r.keys() and r["supplier_phone"] else "",
                "description": r["description"] if "description" in r.keys() and r["description"] else "",
                "reordered": bool(r["reordered"]) if "reordered" in r.keys() else False,
                "trend": "flat",
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    async def create_inventory_item(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        item_id = data.get("id") or str(uuid.uuid4())
        sku = data.get("sku") or f"SKU-{uuid.uuid4().hex[:6].upper()}"
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO products (id, business_id, sku, name, category, cost_price, selling_price, stock_units, reorder_threshold, supplier_id, description, supplier_name, supplier_email, supplier_phone, reordered, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                data["business_id"],
                sku,
                data["name"],
                data.get("category") or "General",
                float(data["cost_price"] if data.get("cost_price") is not None else (data.get("price") or 0.0)),
                float(data.get("price") or 0.0),
                int(data.get("stock") or 0),
                int(data.get("threshold") or 10),
                data.get("supplier_id"),
                data.get("description") or "",
                data.get("supplierName") or "Local Supplier",
                data.get("supplierEmail") or "",
                data.get("supplierPhone") or "",
                1 if data.get("reordered") else 0,
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {
            "id": item_id,
            "business_id": data["business_id"],
            "sku": sku,
            "name": data["name"],
            "category": data.get("category") or "General",
            "price": float(data.get("price") or 0.0),
            "cost_price": float(data["cost_price"] if data.get("cost_price") is not None else (data.get("price") or 0.0)),
            "stock": int(data.get("stock") or 0),
            "threshold": int(data.get("threshold") or 10),
            "supplierName": data.get("supplierName") or "Local Supplier",
            "supplierEmail": data.get("supplierEmail") or "",
            "supplierPhone": data.get("supplierPhone") or "",
            "description": data.get("description") or "",
            "reordered": bool(data.get("reordered", False)),
            "trend": "flat",
            "created_at": now,
        }

    async def update_inventory_item(self, item_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        field_map = {
            "name": "name",
            "sku": "sku",
            "category": "category",
            "price": "selling_price",
            "cost_price": "cost_price",
            "stock": "stock_units",
            "threshold": "reorder_threshold",
            "supplierName": "supplier_name",
            "supplierEmail": "supplier_email",
            "supplierPhone": "supplier_phone",
            "description": "description",
            "reordered": "reordered",
        }
        cols = []
        vals = []
        for k, v in updates.items():
            if k in field_map:
                cols.append(f"{field_map[k]} = ?")
                vals.append(1 if (k == "reordered" and v) else (0 if k == "reordered" else v))
        if not cols:
            return None
        vals.extend([item_id, business_id])
        conn = self._get_conn()
        conn.execute(f"UPDATE products SET {', '.join(cols)} WHERE id = ? AND business_id = ?", vals)
        conn.commit()
        conn.close()
        items = await self.get_inventory_items(business_id)
        return next((i for i in items if i["id"] == item_id), None)

    async def delete_inventory_item(self, item_id: str, business_id: str) -> bool:
        conn = self._get_conn()
        cur = conn.execute("DELETE FROM products WHERE id = ? AND business_id = ?", (item_id, business_id))
        conn.commit()
        deleted = cur.rowcount > 0
        conn.close()
        return deleted

    async def get_purchase_orders(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM purchase_orders WHERE business_id = ? ORDER BY created_at DESC", (business_id,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]

    async def create_purchase_order(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        po_id = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        conn.execute(
            """
            INSERT INTO purchase_orders (id, business_id, supplier_name, supplier_email, supplier_phone, status, total_amount, notes, requested_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                po_id,
                data["business_id"],
                data["supplier_name"],
                data.get("supplier_email") or "",
                data.get("supplier_phone") or "",
                data.get("status") or "pending_approval",
                float(data.get("total_amount") or 0.0),
                data.get("notes") or "",
                data.get("requested_by"),
                now,
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": po_id, "created_at": now, "updated_at": now}

    async def update_purchase_order(self, po_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        if not updates:
            return None
        conn = self._get_conn()
        cols = [f"{k} = ?" for k in updates.keys()] + ["updated_at = ?"]
        vals = list(updates.values()) + [datetime.now(UTC).isoformat(), po_id, business_id]
        conn.execute(f"UPDATE purchase_orders SET {', '.join(cols)} WHERE id = ? AND business_id = ?", vals)
        conn.commit()
        row = conn.execute("SELECT * FROM purchase_orders WHERE id = ? AND business_id = ?", (po_id, business_id)).fetchone()
        conn.close()
        return dict(row) if row else None

    async def get_communications(self, business_id: str) -> list[dict[str, Any]]:
        conn = self._get_conn()
        rows = conn.execute("SELECT * FROM communication_drafts WHERE business_id = ? ORDER BY created_at DESC", (business_id,)).fetchall()
        conn.close()
        return [
            {
                "id": r["id"],
                "business_id": r["business_id"],
                "recipient_name": r["recipient_name"],
                "recipient_email": r["recipient_contact"] if "@" in str(r["recipient_contact"] or "") else "",
                "recipient_phone": "" if "@" in str(r["recipient_contact"] or "") else (r["recipient_contact"] or ""),
                "channel": r["channel"] or "email",
                "direction": "outbound",
                "subject": r["subject"] or "",
                "message": r["content"],
                "draft_type": r["draft_type"] or "Follow-up",
                "status": r["status"] or "draft",
                "po_id": r["po_id"] if "po_id" in r.keys() else None,
                "po_reference": r["po_reference"] if "po_reference" in r.keys() else None,
                "error_message": r["error_message"] if "error_message" in r.keys() else None,
                "sent_at": r["sent_at"] if "sent_at" in r.keys() else None,
                "created_at": r["created_at"],
            }
            for r in rows
        ]

    async def create_communication(self, data: dict[str, Any]) -> dict[str, Any]:
        conn = self._get_conn()
        cid = data.get("id") or str(uuid.uuid4())
        now = datetime.now(UTC).isoformat()
        contact = data.get("recipient_email") or data.get("recipient_phone") or ""
        conn.execute(
            """
            INSERT INTO communication_drafts (id, business_id, customer_id, recipient_name, recipient_contact, channel, subject, content, draft_type, status, po_id, po_reference, error_message, sent_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cid,
                data["business_id"],
                data.get("customer_id"),
                data.get("recipient_name") or "Recipient",
                contact,
                data.get("channel") or "email",
                data.get("subject") or "",
                data.get("message") or "",
                data.get("draft_type") or "Follow-up",
                data.get("status") or "draft",
                data.get("po_id"),
                data.get("po_reference"),
                data.get("error_message"),
                data.get("sent_at"),
                now,
            ),
        )
        conn.commit()
        conn.close()
        return {**data, "id": cid, "created_at": now}

    async def update_communication(self, comm_id: str, business_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        col_map = {
            "recipient_name": "recipient_name",
            "recipient_email": "recipient_contact",
            "channel": "channel",
            "subject": "subject",
            "message": "content",
            "draft_type": "draft_type",
            "status": "status",
            "error_message": "error_message",
            "sent_at": "sent_at",
        }
        cols = []
        vals = []
        for k, v in updates.items():
            if k in col_map:
                cols.append(f"{col_map[k]} = ?")
                vals.append(v)
        if not cols:
            return None
        vals.extend([comm_id, business_id])
        conn = self._get_conn()
        conn.execute(f"UPDATE communication_drafts SET {', '.join(cols)} WHERE id = ? AND business_id = ?", vals)
        conn.commit()
        conn.close()
        items = await self.get_communications(business_id)
        return next((c for c in items if c["id"] == comm_id), None)

    async def delete_communication(self, comm_id: str, business_id: str) -> bool:
        conn = self._get_conn()
        cur = conn.execute("DELETE FROM communication_drafts WHERE id = ? AND business_id = ?", (comm_id, business_id))
        conn.commit()
        deleted = cur.rowcount > 0
        conn.close()
        return deleted


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if settings.supabase_configured:
        logger.info("⚡ Supabase configured. Initializing Supabase REST adapter.")
        db = SupabaseAdapter(settings)
    else:
        logger.warning("Running on SQLite fallback adapter.")
        db = SQLiteAdapter()

    await db.connect()
    app.state.db = db
    yield
    await db.close()


_default_db: SupabaseAdapter | SQLiteAdapter | None = None


async def get_database(request: Request) -> SupabaseAdapter | SQLiteAdapter:
    global _default_db
    if hasattr(request.app.state, "db") and request.app.state.db is not None:
        return request.app.state.db
    if _default_db is None:
        settings = get_settings()
        if settings.supabase_configured:
            _default_db = SupabaseAdapter(settings)
        else:
            _default_db = SQLiteAdapter()
        await _default_db.connect()
    return _default_db
