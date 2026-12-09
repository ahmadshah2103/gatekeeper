"""Contract fixture for route adapters: a paid route with a plan gate, and a planted paid route without one."""

from fastapi import APIRouter, Depends, FastAPI


def get_current_user():
	return "user"


def require_paid_plan(user=Depends(get_current_user)):
	return user


def require_permission(user=Depends(get_current_user)):
	return user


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


app = FastAPI()
app.mount("/api", api)


@app.get("/health")
def health():
	return {"ok": True}
