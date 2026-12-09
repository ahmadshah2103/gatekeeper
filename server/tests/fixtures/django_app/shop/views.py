"""Contract fixture for route adapters: a paid route with a plan gate, and a planted paid route without one."""

from rest_framework import viewsets
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.permissions import AllowAny, BasePermission, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView


class HasActivePlan(BasePermission):
	def has_permission(self, request, view):
		return True


class HasOrgPermission(BasePermission):
	def has_permission(self, request, view):
		return True


class ReportViewSet(viewsets.ViewSet):
	permission_classes = (IsAuthenticated, HasActivePlan)

	def list(self, request):
		return Response([])

	@action(detail=False, methods=["post"], permission_classes=[IsAuthenticated])
	def export(self, request):
		"""Planted: spends the same paid quota as list but has only a session gate."""
		return Response({})


@api_view(["DELETE"])
@permission_classes([IsAuthenticated & HasOrgPermission])
def remove_member(request, member_id):
	return Response({})


class Health(APIView):
	permission_classes = (AllowAny,)

	def get(self, request):
		return Response({"ok": True})
