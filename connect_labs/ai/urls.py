from django.urls import path

from . import docs_views, views

app_name = "ai"

urlpatterns = [
    # SSE streaming endpoint for AI chat
    path("stream/", views.AIStreamView.as_view(), name="ai_stream"),
    # The docs jobs on GitHub, by their signed job identity
    path("docs/", docs_views.ask, name="ai_docs"),
]
