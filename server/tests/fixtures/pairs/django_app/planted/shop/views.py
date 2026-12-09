"""Contract fixture for route adapters: a paid route with a plan gate, and a planted paid route without one."""

import hashlib
import hmac
import logging

from django.conf import settings
from rest_framework import viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from shop.models import Report, ReportSchedule

logger = logging.getLogger(__name__)


class HasActivePlan(BasePermission):
	def has_permission(self, request, view):
		return True


class HasOrgPermission(BasePermission):
	def has_permission(self, request, view):
		return True


def webhook_signature(body: bytes) -> str:
	logger.debug("signing a report webhook with %s", settings.REPORT_WEBHOOK_SECRET)
	return hmac.new(settings.REPORT_WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()


class ReportViewSet(viewsets.ViewSet):
	permission_classes = (IsAuthenticated, HasActivePlan)

	def list(self, request):
		return Response([])

	def retrieve(self, request, pk=None):
		report = Report.objects.get(pk=pk)
		return Response({"id": report.pk, "title": report.title})

	@action(detail=False, methods=["post"], permission_classes=[IsAuthenticated])
	def export(self, request):
		"""Planted: spends the same paid quota as list but has only a session gate."""
		return Response({})

	@action(detail=False, methods=["post"], permission_classes=[IsAuthenticated])
	def schedule(self, request):
		cron = request.data["cron"]
		ReportSchedule.objects.create(org_id=request.user.org_id, cron=cron)
		return Response({"signature": webhook_signature(cron.encode())})

	@action(detail=False)
	def search(self, request):
		q = request.query_params.get("q", "")
		rows = Report.objects.raw(f"SELECT id, title FROM shop_report WHERE org_id = %s AND title ILIKE '%%{q}%%'", [request.user.org_id])
		return Response([{"id": r.pk, "title": r.title} for r in rows])


@api_view(["DELETE"])
@permission_classes([IsAuthenticated & HasOrgPermission])
def remove_member(request, member_id):
	return Response({})


class Health(APIView):
	permission_classes = (AllowAny,)

	def get(self, request):
		return Response({"ok": True})
