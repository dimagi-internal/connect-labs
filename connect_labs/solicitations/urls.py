from django.urls import path

from connect_labs.marketplace import views as review_views

from . import geography_views, views

app_name = "solicitations"

urlpatterns = [
    # Readable without a labs login: the directory, a call, an organisation's calls.
    path("", views.PublicSolicitationListView.as_view(), name="public_list"),
    path("<int:pk>/", views.PublicSolicitationDetailView.as_view(), name="public_detail"),
    path("o/<str:org_slug>/", views.OrgSolicitationsView.as_view(), name="org_page"),
    # A past call: one of the marketplace's historical rounds, read-only (slug or id).
    path("past/<str:slug>/", views.PastCallDetailView.as_view(), name="past_detail"),
    # An owner's workspace (login; members of the owning organisation, or staff).
    path("manage/", views.ManageSolicitationsView.as_view(), name="manage_list"),
    path("o/<str:org_slug>/manage/", views.OrgManageView.as_view(), name="org_manage"),
    path("create/", views.SolicitationCreateView.as_view(), name="create"),
    path("<int:pk>/edit/", views.SolicitationEditView.as_view(), name="edit"),
    path("<int:pk>/responses/", views.ResponsesListView.as_view(), name="responses_list"),
    # The call's Review tab: the marketplace round's steps (criteria -> AI review -> AI analysis ->
    # human review), for the call's managers only; 404 to everyone else (marketplace/views.call_review).
    path("<int:pk>/review/", review_views.call_review, name="review_tab"),
    path("<int:pk>/review/<slug:step>/", review_views.call_review, name="review_step"),
    path("<int:pk>/review-summary/", review_views.call_review_summary, name="review_summary"),
    # The Labs AI review of every submitted response, queued by the AI Review step's button (managers only).
    path("<int:pk>/review-run/", review_views.call_review_run, name="review_run"),
    # A response in the call's Review tab, and a reviewer's own review of it (managers only).
    path("<int:pk>/review/response/<int:response_pk>/", views.ResponseDetailView.as_view(), name="review_response"),
    path(
        "<int:pk>/review/response/<int:response_pk>/review/",
        views.ReviewView.as_view(),
        name="review_response_form",
    ),
    # A round's messages to its applicants (the outbox, communications/).
    path("<int:pk>/contact/", views.contact_applicants, name="contact_applicants"),
    # Responding (login).
    path("<int:pk>/respond/", views.RespondView.as_view(), name="respond"),
    path("response/<int:pk>/", views.ResponseDetailView.as_view(), name="response_detail"),
    # Your organisations' applications, and changing one while its call is open (login).
    path("applications/", views.ApplicationsView.as_view(), name="applications"),
    path("response/<int:pk>/update/", views.AmendResponseView.as_view(), name="response_update"),
    # An invitation to act for an organisation: the link (token), then a token-free page to accept.
    path("join/", views.JoinView.as_view(), name="join"),
    path("join/<str:token>/", views.JoinLinkView.as_view(), name="join_link"),
    # Award and blind review (owner or staff, never on your own side).
    path("response/<int:pk>/award/", views.AwardView.as_view(), name="award"),
    path("response/<int:pk>/review/", views.ReviewView.as_view(), name="review"),
    path("review/<int:pk>/delete/", views.DeleteReviewView.as_view(), name="review_delete"),
    # Where an organisation works (members), and links that set it or a call's area limits (managers).
    path("o/<str:org_slug>/areas/", geography_views.OrgAreasView.as_view(), name="org_areas"),
    path("area-links/", geography_views.BulkAreaLinksView.as_view(), name="bulk_area_links"),
    path("who-works-where/", geography_views.WhoWorksWhereView.as_view(), name="who_works_where"),
    path("targeting/map/", geography_views.TargetingMapView.as_view(), name="targeting_map"),
    path("<int:pk>/area-links/", geography_views.CallAreaLinksView.as_view(), name="call_area_links"),
    path("<int:pk>/area-answers/", geography_views.AreaAnswersView.as_view(), name="area_answers"),
    path("<int:pk>/area-answers/form/", geography_views.AreaAnswerFormView.as_view(), name="area_answer_form"),
    # The page behind a geography link, and the boundary endpoints its map reads (token, no login).
    path("g/<str:token>/", geography_views.GeographyLinkPage.as_view(), name="geography_link"),
    path(
        "g/<str:token>/boundaries/viewport/",
        geography_views.LinkBoundaryViewportView.as_view(),
        name="geography_link_viewport",
    ),
    path(
        "g/<str:token>/boundaries/levels/",
        geography_views.LinkBoundaryLevelsView.as_view(),
        name="geography_link_levels",
    ),
    path(
        "g/<str:token>/boundaries/areas/", geography_views.LinkBoundaryAreasView.as_view(), name="geography_link_areas"
    ),
    path(
        "g/<str:token>/boundaries/geometry/",
        geography_views.LinkBoundaryGeometryView.as_view(),
        name="geography_link_geometry",
    ),
    path(
        "g/<str:token>/boundaries/places/",
        geography_views.LinkBoundaryPlacesView.as_view(),
        name="geography_link_places",
    ),
    path("g/<str:token>/boundaries/tree/", geography_views.LinkBoundaryTreeView.as_view(), name="geography_link_tree"),
    path(
        "g/<str:token>/boundaries/match/", geography_views.LinkBoundaryMatchView.as_view(), name="geography_link_match"
    ),
    # AI-assisted criteria generation for the create form.
    path("api/generate-criteria/", views.generate_criteria_api, name="generate_criteria"),
]
