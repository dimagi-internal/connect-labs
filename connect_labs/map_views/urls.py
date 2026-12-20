from django.urls import path

from . import views

app_name = "map_views"

urlpatterns = [
    path("", views.MapViewListView.as_view(), name="list"),
    path("<slug:slug>/", views.MapViewPage.as_view(), name="view"),
]
