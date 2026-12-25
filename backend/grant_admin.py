"""Promote an existing verified-by-operator account from the backend console."""
import argparse
import asyncio

from app.database import lifespan
from app.main import app


async def grant_admin(db, email: str):
    user = await db.get_user_by_email(email.strip().lower())
    if not user or user.get("status") != "active":
        raise SystemExit("No active account with that email in this database.")
    if user["role"] == "admin":
        print("This account is already a platform admin.")
        return
    user_id = str(user["id"])
    updated = await db.update_user_by_id(user_id, {"role": "admin"})
    if not updated or updated.get("role") != "admin":
        raise SystemExit("Promotion failed. Check the database schema.")
    await db.record_audit_log(
        business_id=str(user["business_id"]), user_id=None, action="console_admin_granted",
        entity_type="user", entity_id=user_id, details={"previous_role": user["role"]},
    )
    print("Admin access granted. Sign out and sign in again.")


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email", help="Existing account to grant access to ALL businesses")
    args = parser.parse_args()
    async with lifespan(app):
        await grant_admin(app.state.db, args.email)


if __name__ == "__main__":
    asyncio.run(main())
