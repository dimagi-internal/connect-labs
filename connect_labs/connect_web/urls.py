from django.db import transaction
from django.urls import path

from . import api, inbox, views

app_name = "connect_web"


def _view(view_class):
    # Labs runs with ATOMIC_REQUESTS. A sign-in must keep what it learned (a rotated PersonalID
    # password, a pause after a rejected backup code) even when the request then fails, so these
    # views manage their own transactions (service.ensure_signed_in).
    return transaction.non_atomic_requests(view_class.as_view())


urlpatterns = [
    path("", _view(views.HomeView), name="home"),
    path("workers/", _view(views.WorkerPickerView), name="workers"),
    path("workers/release/", _view(views.ReleaseView), name="release"),
    path("opportunities/", _view(views.OpportunityListView), name="opportunities"),
    path("opportunities/<str:opportunity_id>/", _view(views.OpportunityDetailView), name="opportunity"),
    path(
        "opportunities/<str:opportunity_id>/start-learning/",
        _view(views.StartLearningView),
        name="start_learning",
    ),
    path("opportunities/<str:opportunity_id>/claim/", _view(views.ClaimView), name="claim"),
    path("opportunities/<str:opportunity_id>/payments/", _view(views.ConfirmPaymentView), name="confirm_payment"),
    path(
        "opportunities/<str:opportunity_id>/form/<str:app_kind>/",
        _view(views.FormEntryView),
        name="form_entry",
    ),
    # The Inbox: PersonalID messages and notifications (messaging.py, inbox.py).
    path("inbox/", _view(views.InboxPageView), name="inbox"),
    path("inbox/<str:channel_id>/", _view(views.ChannelPageView), name="inbox_channel"),
    path("api/messages/", _view(inbox.PollView), name="api_messages"),
    path("api/messages/notifications/", _view(inbox.NotificationsView), name="api_notifications"),
    path("api/messages/<str:channel_id>/", _view(inbox.ConversationView), name="api_conversation"),
    path("api/messages/<str:channel_id>/send/", _view(inbox.SendView), name="api_send"),
    path("api/messages/<str:channel_id>/consent/", _view(inbox.ConsentView), name="api_consent"),
    path(
        "api/messages/<str:channel_id>/<str:message_id>/attachments/<str:attachment_id>/",
        _view(inbox.AttachmentView),
        name="api_attachment",
    ),
    # The form player's JSON API (api.py): a proxy to Formplayer, scoped on the server.
    path("api/opportunities/<str:opportunity_id>/progress/", _view(api.ProgressView), name="api_progress"),
    path(
        "api/opportunities/<str:opportunity_id>/work-areas/",
        _view(api.WorkAreasView),
        name="api_work_areas",
    ),
    path(
        "api/opportunities/<str:opportunity_id>/<str:app_kind>/media/",
        _view(api.MediaView),
        name="api_media",
    ),
    *[
        path(f"api/opportunities/<str:opportunity_id>/<str:app_kind>/{route}/", _view(view), name=f"api_{name}")
        for route, view, name in (
            ("navigate", api.NavigateView, "navigate"),
            ("details", api.DetailsView, "details"),
            ("answer", api.AnswerView, "answer"),
            ("answer-media", api.AnswerMediaView, "answer_media"),
            ("new-repeat", api.NewRepeatView, "new_repeat"),
            ("delete-repeat", api.DeleteRepeatView, "delete_repeat"),
            ("change-locale", api.ChangeLocaleView, "change_locale"),
            ("submit", api.SubmitView, "submit"),
            ("sync", api.SyncView, "sync"),
        )
    ],
]
