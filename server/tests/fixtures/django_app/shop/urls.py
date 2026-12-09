from django.urls import include, path
from rest_framework.routers import DefaultRouter

from shop import views

router = DefaultRouter()
router.register("reports", views.ReportViewSet, basename="report")

urlpatterns = [
	path("api/", include(router.urls)),
	path("api/members/<int:member_id>/", views.remove_member),
	path("health/", views.Health.as_view()),
]
