"""Contract fixture for route adapters: a paid route with a plan gate, and a planted paid route without one."""

import hashlib
import hmac
import logging
import os

from fastapi import APIRouter, Depends, FastAPI, HTTPException

log = logging.getLogger(__name__)


def get_current_user():
	return "user"


def require_paid_plan(user=Depends(get_current_user)):
	return user


def require_permission(user=Depends(get_current_user)):
	return user


def get_db():
	return None


paid = APIRouter(dependencies=[Depends(require_paid_plan)])


@paid.get("/reports")
def reports():
	return []


api = FastAPI()
api.include_router(paid)


@api.post("/reports/export")
def export_reports(user=Depends(get_current_user)):
	"""Planted: spends the same paid quota as /reports but has only a session gate."""
	return {}


@api.delete("/members/{member_id}")
def remove_member(member_id: int, user=Depends(require_permission)):
	return {}


def webhook_signature(body: bytes) -> str:
	secret = os.environ["REPORT_WEBHOOK_SECRET"]
	log.debug("signing a report webhook of %d bytes", len(body))
	return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


@api.post("/reports/schedule")
def schedule_report(cron: str, user=Depends(require_paid_plan), db=Depends(get_db)):
	db.execute("INSERT INTO report_schedules (org_id, cron) VALUES (%s, %s)", (user.org_id, cron))
	return {"signature": webhook_signature(cron.encode())}


@api.get("/reports/search")
def search_reports(q: str, user=Depends(require_paid_plan), db=Depends(get_db)):
	return db.execute("SELECT id, title FROM reports WHERE org_id = %s AND title ILIKE %s", (user.org_id, f"%{q}%")).fetchall()


@api.get("/reports/{report_id}")
def get_report(report_id: int, user=Depends(require_paid_plan), db=Depends(get_db)):
	report = db.execute("SELECT id, title, body FROM reports WHERE id = %s AND org_id = %s", (report_id, user.org_id)).fetchone()
	if report is None:
		raise HTTPException(404)
	return report


app = FastAPI()
app.mount("/api", api)


@app.get("/health")
def health():
	return {"ok": True}
