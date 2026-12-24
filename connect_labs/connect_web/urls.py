from django.db import transaction
from django.urls import path

from . import api, inbox, present, views

app_name = "connect_web"


def _view(view_class):
    # Labs runs with ATOMIC_REQUESTS. A sign-in must keep what it learned (a rotated PersonalID
    # password, a pause after a rejected backup code) even when the request then fails, so these
    # views manage their own transactions (service.ensure_signed_in).
    return transaction.non_atomic_requests(view_class.as_view())


def _page(view_class):
    # A page a person opens (not the JSON API): present mode can show it inside a phone (present.py).
    return present.presentable(_view(view_class))


urlpatterns = [
    path("", _page(views.HomeView), name="home"),
    path("workers/", _page(views.WorkerPickerView), name="workers"),
    path("workers/release/", _page(views.ReleaseView), name="release"),
    path("opportunities/", _page(views.OpportunityListView), name="opportunities"),
    path("opportunities/<str:opportunity_id>/", _page(views.OpportunityDetailView), name="opportunity"),
    path(
        "opportunities/<str:opportunity_id>/start-learning/",
        _page(views.StartLearningView),
        name="start_learning",
    ),
    path("opportunities/<str:opportunity_id>/claim/", _page(views.ClaimView), name="claim"),
    path("opportunities/<str:opportunity_id>/payments/", _page(views.ConfirmPaymentView), name="confirm_payment"),
    path(
        "opportunities/<str:opportunity_id>/form/<str:app_kind>/",
        _page(views.FormEntryView),
        name="form_entry",
    ),
    # Custom pages on Connect Web (headless.py underneath): Sprouts newborn screening.
    path("x/sprouts/", _view(views.SproutsPageView), name="sprouts"),
    *[
        path(
            f"x/sprouts/{route}", transaction.non_atomic_requests(views.SproutsPageView.as_view(page=page)), name=name
        )
        for route, page, name in (
            ("report/<str:case_id>/", "report", "sprouts_report"),
            ("child/<str:case_id>/", "child", "sprouts_child"),
            # A child's hearing follow-up: reads and saves without Formplayer (direct.py).
            ("followup/<str:case_id>/", "followup", "sprouts_followup"),
            ("list/<str:key>/", "list", "sprouts_list"),
            ("records/", "records", "sprouts_records"),
            ("reports/", "reports", "sprouts_reports"),
            ("partners/", "partners", "sprouts_partners"),
            ("partners/<str:key>/", "partner", "sprouts_partner"),
            ("settings/", "settings", "sprouts_settings"),
            ("help/", "help", "sprouts_help"),
        )
    ],
    # The Inbox: PersonalID messages and notifications (messaging.py, inbox.py).
    path("inbox/", _page(views.InboxPageView), name="inbox"),
    path("inbox/<str:channel_id>/", _page(views.ChannelPageView), name="inbox_channel"),
    path("api/messages/", _view(inbox.PollView), name="api_messages"),
    # The Aiki assistant's quick questions, from the worker's state (worker_day.quick_asks).
    path("api/aiki/asks/", _view(api.AikiAsksView), name="api_aiki_asks"),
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
            # The headless API (headless.py): a module's cases as data; a form filled by question id.
            ("cases", api.CasesView, "cases"),
            ("fill-form", api.FillFormView, "fill_form"),
            # Aiki's "Start visit": a Connect family's CommCare case (family_cases.py).
            ("family-case", api.FamilyCaseView, "family_case"),
            # The direct path (direct.py): no Formplayer; the app's XForm compiled to a contract.
            ("direct/project", api.DirectProjectView, "direct_project"),
            ("direct/forms", api.DirectFormsView, "direct_forms"),
            ("direct/contract", api.DirectContractView, "direct_contract"),
            ("direct/cases", api.DirectCasesView, "direct_cases"),
            ("direct/case", api.DirectCaseView, "direct_case"),
            ("direct/search", api.DirectSearchView, "direct_search"),
            ("direct/query", api.DirectQueryView, "direct_query"),
            ("direct/form-search", api.DirectFormSearchView, "direct_form_search"),
            ("direct/check", api.DirectCheckView, "direct_check"),
            ("direct/submit", api.DirectSubmitView, "direct_submit"),
        )
    ],
]
