from django.conf import settings
from django.urls import path, re_path
from django.views.generic import RedirectView

from connect_labs.supply_chain import api_views, cells, delivery_views, handout_views, llo_views, start_here, views
from connect_labs.supply_chain.alerts import views as alert_views
from connect_labs.supply_chain.distribution import views as distribution_views
from connect_labs.supply_chain.fulfilment import views as fulfilment_views
from connect_labs.supply_chain.history.as_of import as_of_view
from connect_labs.supply_chain.market import views as market_views
from connect_labs.supply_chain.network import views as network_views
from connect_labs.supply_chain.partners import views as partner_views
from connect_labs.supply_chain.plan import views as plan_views
from connect_labs.supply_chain.portfolio import views as portfolio_views
from connect_labs.supply_chain.procurement import purchase_views, split_screens
from connect_labs.supply_chain.procurement import views as procurement_views
from connect_labs.supply_chain.quality import views as quality_views
from connect_labs.supply_chain.reference import people as people_views
from connect_labs.supply_chain.reference import views as reference_views
from connect_labs.supply_chain.runner import views as runner_views
from connect_labs.supply_chain.stock import issue_views
from connect_labs.supply_chain.stock import views as stock_views
from connect_labs.supply_chain.stock import visit_views
from connect_labs.supply_chain.update_links import field as field_views
from connect_labs.supply_chain.update_links import views as update_link_views
from connect_labs.supply_chain.workflow_views import views as workflow_page_views

app_name = "supply_chain"

urlpatterns = [
    # A request for quotes was a "round" until 2026-09-25; it is a tender now.
    # Old links (shared, bookmarked, in emails) land on the same page.
    re_path(
        r"^(?P<area>procurement|market)/rounds/(?P<rest>.*)$",
        RedirectView.as_view(url="/supply/%(area)s/tenders/%(rest)s", permanent=True, query_string=True),
    ),
    # the domain shell — sub-components and their state
    # The front door: the tab this programme opens on (landing.py), or Overview
    # right here. Overview's own tab links to overview/, so it never bounces on.
    path("", views.supply_front_door, name="home"),
    path("overview/", views.DomainHomeView.as_view(), name="overview"),
    path("start-here/", start_here.StartHereView.as_view(), name="start_here"),
    path("runner/", runner_views.ProgrammeRunnerView.as_view(), name="programme_runner"),
    path("team/", runner_views.ProgrammeTeamView.as_view(), name="programme_team"),
    path("team/add/", runner_views.ProgrammeTeamAddView.as_view(), name="programme_team_add"),
    path("team/<int:user_id>/remove/", runner_views.ProgrammeTeamRemoveView.as_view(), name="programme_team_remove"),
    # The one address here that is NOT programme-scoped. It sits at the top
    # rather than under a sub-component because it is above all of them: one
    # row per programme, each linking down into its own chain. The slug is the
    # portfolio's, so a link to one names which.
    path("portfolios/<slug:slug>/", portfolio_views.PortfolioView.as_view(), name="portfolio"),
    path("portfolios/<slug:slug>/map/", portfolio_views.PortfolioMapView.as_view(), name="portfolio_map"),
    # The programme in view on the same map: no portfolio needed. Live, like the
    # portfolio map, which it is (rewinding a map is not something it offers).
    path("map/", portfolio_views.ProgrammeMapView.as_view(), name="programme_map"),
    path("map/cover/", portfolio_views.ProgrammeMapCoverView.as_view(), name="programme_map_cover"),
    path(
        "portfolios/<slug:slug>/map/cover/",
        portfolio_views.PortfolioMapCoverView.as_view(),
        name="portfolio_map_cover",
    ),
    # The supplier marketplace. Browsing is public and needs no program; every
    # write needs a labs sign-in and an organisation (see market/views.py).
    # "tenders", "bids", "register", "organisation" and "invites" are literals
    # under market/, so none can be read as an id.
    path("market/", market_views.MarketHomeView.as_view(), name="market"),
    path("market/tenders/<int:tender_id>/", market_views.MarketTenderView.as_view(), name="market_tender"),
    # An organisation's own tender, at an address it can hand out.
    path("market/t/<slug:slug>/", market_views.TenderListingView.as_view(), name="market_tender_listing"),
    path("market/t/<slug:slug>/manage/", market_views.TenderManageView.as_view(), name="market_tender_manage"),
    path("market/tenders/<int:tender_id>/bid/<slug:slug>/", market_views.BidView.as_view(), name="market_bid"),
    path("market/bids/", market_views.MyBidsView.as_view(), name="market_bids"),
    path("market/bids/<int:quote_id>/revise/", market_views.ReviseView.as_view(), name="market_revise"),
    path("market/bids/<int:quote_id>/withdraw/", market_views.WithdrawView.as_view(), name="market_withdraw"),
    path("market/register/", market_views.RegisterView.as_view(), name="market_register"),
    path("market/organisation/", market_views.OrganisationView.as_view(), name="market_organisation"),
    # "accept" before the token route, so the literal is never read as a token.
    path("market/invites/accept/", market_views.AcceptInviteView.as_view(), name="market_invite_accept"),
    path("market/invites/<str:token>/", market_views.OpenInviteView.as_view(), name="market_invite"),
    # the master item list is domain-level reference data, not procurement's:
    # tracking and distribution will both read it
    path("catalogue/", views.CatalogueView.as_view(), name="catalogue"),
    # Write screens for the catalogue. Both literals sit above the slug route
    # for the reason the comment below gives: "new" and "items" are valid
    # slugs and would otherwise be looked up as products.
    path("catalogue/new/", reference_views.ProductCreateView.as_view(), name="product_create"),
    path("catalogue/items/new/", reference_views.ItemCreateView.as_view(), name="item_create"),
    path("catalogue/items/<int:item_id>/edit/", reference_views.ItemUpdateView.as_view(), name="item_edit"),
    # Before the slug route: "items" is itself a valid slug, so the literal
    # would otherwise lose to the converter and every trade item would 404
    # looking for a product called "items".
    path("catalogue/items/<int:item_id>/", views.ItemDetailView.as_view(), name="item_detail"),
    path("catalogue/<slug:slug>/", views.ProductDetailView.as_view(), name="product_detail"),
    path("catalogue/<slug:slug>/edit/", reference_views.ProductUpdateView.as_view(), name="product_edit"),
    # Suppliers are reference data reused across tenders, so they sit at the
    # domain level rather than under procurement -- orders and receipts name
    # them too.
    path("suppliers/", views.SupplierDirectoryView.as_view(), name="suppliers"),
    path("suppliers/new/", reference_views.SupplierCreateView.as_view(), name="supplier_create"),
    path("suppliers/<int:supplier_id>/", views.SupplierDetailView.as_view(), name="supplier_detail"),
    path("suppliers/<int:supplier_id>/edit/", reference_views.SupplierUpdateView.as_view(), name="supplier_edit"),
    path(
        "suppliers/<int:supplier_id>/contacts/",
        people_views.SupplierContactsView.as_view(),
        name="supplier_contacts",
    ),
    path(
        "suppliers/<int:supplier_id>/qualifications/",
        people_views.SupplierQualificationsView.as_view(),
        name="supplier_qualifications",
    ),
    path(
        "suppliers/<int:supplier_id>/reviewed/",
        reference_views.SupplierMarkReviewedView.as_view(),
        name="supplier_mark_reviewed",
    ),
    path(
        "suppliers/<int:supplier_id>/market-invite/",
        reference_views.SupplierMarketInviteView.as_view(),
        name="supplier_market_invite",
    ),
    # Organisations are labs-wide rather than programme-scoped, and they sit
    # under Suppliers in the nav because you visit them to bind a partner or
    # fold a duplicate away, not daily. "merge" and "new" precede the int
    # route so neither can be read as an id.
    path("organisations/", network_views.OrganisationDirectoryView.as_view(), name="organisations"),
    path("organisations/new/", network_views.OrgCreateView.as_view(), name="org_create"),
    path("organisations/merge/", network_views.OrgMergeView.as_view(), name="org_merge"),
    path("organisations/<int:org_id>/edit/", network_views.OrgUpdateView.as_view(), name="org_edit"),
    # shared API: one endpoint for the whole domain, because the registry is shared
    path("api/operations/", api_views.OperationListView.as_view(), name="api_operations"),
    path("api/<str:name>/", api_views.OperationDispatchView.as_view(), name="api_operation"),
    # sub-component one: procurement
    # Purchases (round 3, "organise Supply around workflows"): the list, and one page per purchase from
    # sizing to payment. Sourcing's list and the Orders list live here now; each old address still answers.
    path("stock-by-llo/", llo_views.StockByLLOView.as_view(), name="stock_by_llo"),
    path("stock-by-llo/<int:org_id>/", llo_views.LLOStockView.as_view(), name="llo_stock"),
    path("this-week/", llo_views.ThisWeekView.as_view(), name="this_week"),
    path("this-week/<int:org_id>/", llo_views.LLOWeekView.as_view(), name="llo_week"),
    # Every delivery on one page: supplier to store, then store to each partner, with its photos.
    path("handouts/", handout_views.HandoutsView.as_view(), name="handouts"),
    path("deliveries/", delivery_views.DeliveriesView.as_view(), name="deliveries"),
    path(
        "deliveries/<int:consignment_id>/photo/",
        delivery_views.ConsignmentPhotoView.as_view(),
        name="consignment_photo",
    ),
    path("purchases/", purchase_views.PurchasesView.as_view(), name="purchases"),
    path("purchases/<int:tender_id>/", purchase_views.PurchaseView.as_view(), name="purchase"),
    path(
        "purchases/<int:tender_id>/quotes/",
        purchase_views.QuotesSideBySideView.as_view(),
        name="purchase_quotes",
    ),
    path(
        "purchases/outside-a-tender/",
        fulfilment_views.DirectPurchaseView.as_view(),
        name="purchase_outside_tender",
    ),
    path(
        "procurement/",
        RedirectView.as_view(pattern_name="supply_chain:purchases", query_string=True),
        name="procurement_tender_board",
    ),
    path(
        "procurement/tenders/<int:tender_id>/",
        procurement_views.TenderDetailView.as_view(),
        name="procurement_tender_detail",
    ),
    path(
        "procurement/tenders/<int:tender_id>/compare/",
        procurement_views.ComparisonView.as_view(),
        name="procurement_comparison",
    ),
    # write screens: the sourcing lifecycle a person could not previously
    # complete in a browser — create a tender, open it, invite, record a reply,
    # correct a mistake.
    path(
        "procurement/tenders/new/",
        procurement_views.TenderCreateView.as_view(),
        name="procurement_tender_create",
    ),
    path(
        "procurement/tenders/<int:tender_id>/edit/",
        procurement_views.TenderUpdateView.as_view(),
        name="procurement_tender_edit",
    ),
    path(
        "procurement/tenders/<int:tender_id>/split/",
        split_screens.TenderSplitsView.as_view(),
        name="procurement_tender_splits",
    ),
    path(
        "procurement/tenders/<int:tender_id>/sizing/",
        split_screens.PurchaseSizingView.as_view(),
        name="procurement_tender_sizing",
    ),
    path(
        "procurement/tenders/<int:tender_id>/sizing/apply/",
        split_screens.TenderSizingApplyView.as_view(),
        name="procurement_tender_sizing_apply",
    ),
    path(
        "procurement/tenders/<int:tender_id>/open/",
        procurement_views.TenderOpenView.as_view(),
        name="procurement_tender_open",
    ),
    path(
        "procurement/tenders/<int:tender_id>/invite-org/",
        procurement_views.TenderInviteOrgView.as_view(),
        name="procurement_tender_invite_org",
    ),
    path(
        "procurement/tenders/<int:tender_id>/uninvite-org/",
        procurement_views.TenderUninviteOrgView.as_view(),
        name="procurement_tender_uninvite_org",
    ),
    path(
        "procurement/tenders/<int:tender_id>/close/",
        procurement_views.TenderCloseView.as_view(),
        name="procurement_tender_close",
    ),
    path("procurement/signed-as/", procurement_views.SignedAsView.as_view(), name="procurement_signed_as"),
    path(
        "procurement/tenders/<int:tender_id>/duty-terms/",
        procurement_views.TenderDutyTermsView.as_view(),
        name="procurement_tender_duty_terms",
    ),
    path(
        "procurement/tenders/<int:tender_id>/import-estimates/",
        procurement_views.TenderImportEstimatesView.as_view(),
        name="procurement_tender_import_estimates",
    ),
    path(
        "procurement/tenders/<int:tender_id>/reply-sent/",
        procurement_views.ReplySentView.as_view(),
        name="procurement_reply_sent",
    ),
    path(
        "procurement/tenders/<int:tender_id>/invite/",
        procurement_views.OutreachLogView.as_view(),
        name="procurement_outreach_log",
    ),
    path(
        "procurement/outreach/<int:outreach_id>/reply/",
        procurement_views.OutreachReplyView.as_view(),
        name="procurement_outreach_reply",
    ),
    path(
        "procurement/outreach/<int:outreach_id>/chase/",
        procurement_views.OutreachChaseView.as_view(),
        name="procurement_outreach_chase",
    ),
    path(
        "procurement/outreach/<int:outreach_id>/delete/",
        procurement_views.OutreachDeleteView.as_view(),
        name="procurement_outreach_delete",
    ),
    path(
        "procurement/quotes/<int:quote_id>/void/",
        procurement_views.QuoteVoidView.as_view(),
        name="procurement_quote_void",
    ),
    path(
        "procurement/quotes/<int:quote_id>/correct/",
        distribution_views.QuoteCorrectView.as_view(),
        name="procurement_quote_correct",
    ),
    path(
        "procurement/quotes/new/",
        procurement_views.QuoteEntryView.as_view(),
        name="procurement_quote_entry",
    ),
    # After "quotes/new/" so the literal never loses to the int converter.
    path(
        "procurement/quotes/<int:quote_id>/",
        procurement_views.QuoteDetailView.as_view(),
        name="procurement_quote_detail",
    ),
    # Every check with its facts. The overview only counts them.
    path("checks/", views.ChecksView.as_view(), name="checks"),
    path(
        "procurement/awards/<int:award_id>/",
        procurement_views.AwardDetailView.as_view(),
        name="award_detail",
    ),
    path(
        "procurement/awards/<int:award_id>/orders/",
        procurement_views.AwardOrdersCreateView.as_view(),
        name="award_orders_create",
    ),
    path(
        "procurement/awards/<int:award_id>/approvals/new/",
        procurement_views.ApprovalRequestView.as_view(),
        name="approval_request",
    ),
    path(
        "procurement/approvals/<int:approval_id>/documents/new/",
        procurement_views.ApprovalDocumentAttachView.as_view(),
        name="approval_document_attach",
    ),
    path(
        "procurement/tenders/<int:tender_id>/documents/new/",
        procurement_views.TenderDocumentAttachView.as_view(),
        name="tender_document_attach",
    ),
    path(
        "procurement/quotes/<int:quote_id>/documents/new/",
        procurement_views.QuoteDocumentAttachView.as_view(),
        name="quote_document_attach",
    ),
    path(
        "procurement/approvals/<int:approval_id>/decide/",
        procurement_views.ApprovalDecideView.as_view(),
        name="approval_decide",
    ),
    # One table cell, edited in place (cells.py): every supply table posts here.
    path("cells/", cells.CellEditView.as_view(), name="cell_edit"),
    path("orders/", views.OrdersView.as_view(), name="orders"),
    # "new" before the int route, so the literal cannot be read as an id.
    path("orders/new/", fulfilment_views.ContractCreateView.as_view(), name="contract_create"),
    path("orders/<int:contract_id>/", views.OrderDetailView.as_view(), name="order_detail"),
    path("orders/<int:contract_id>/edit/", fulfilment_views.ContractUpdateView.as_view(), name="contract_edit"),
    # Everything below hangs off the order it belongs to: an invoice with no
    # contract is an invoice against nothing, and the URL is where that is said.
    path(
        "orders/<int:contract_id>/invoices/new/",
        fulfilment_views.InvoiceRecordView.as_view(),
        name="invoice_record",
    ),
    path(
        "orders/<int:contract_id>/payments/new/",
        fulfilment_views.AdvancePaymentRecordView.as_view(),
        name="advance_payment_record",
    ),
    path(
        "orders/<int:contract_id>/owed/new/",
        procurement_views.CommitmentRecordView.as_view(),
        name="contract_commitment_record",
    ),
    path(
        "procurement/tenders/<int:tender_id>/owed/new/",
        procurement_views.CommitmentRecordView.as_view(),
        name="tender_commitment_record",
    ),
    path(
        "owed/<int:commitment_id>/resolve/",
        procurement_views.CommitmentResolveView.as_view(),
        name="commitment_resolve",
    ),
    path(
        "orders/<int:contract_id>/documents/new/",
        fulfilment_views.DocumentAttachView.as_view(),
        name="document_attach",
    ),
    path(
        "orders/<int:contract_id>/shipments/new/",
        stock_views.ShipmentRecordView.as_view(),
        name="shipment_record",
    ),
    path(
        "orders/<int:contract_id>/receipts/new/",
        stock_views.ReceiptRecordView.as_view(),
        name="receipt_record",
    ),
    path("documents/new/", fulfilment_views.ProgramDocumentAttachView.as_view(), name="program_document_attach"),
    path("documents/<int:document_id>/", views.document_open, name="document_open"),
    path("shipments/<int:shipment_id>/", views.ShipmentDetailView.as_view(), name="shipment_detail"),
    path("shipments/<int:shipment_id>/status/", stock_views.ShipmentStatusView.as_view(), name="shipment_status"),
    path(
        "shipments/<int:shipment_id>/documents/require/",
        stock_views.ShipmentRequireDocumentView.as_view(),
        name="shipment_require_document",
    ),
    path(
        "shipments/<int:shipment_id>/documents/unrequire/",
        stock_views.ShipmentRequirementRemoveView.as_view(),
        name="shipment_unrequire_document",
    ),
    path(
        "shipments/<int:shipment_id>/documents/new/",
        stock_views.ShipmentDocumentAttachView.as_view(),
        name="shipment_document_attach",
    ),
    path("shipments/<int:shipment_id>/charges/new/", stock_views.ChargeRecordView.as_view(), name="charge_record"),
    path("invoices/<int:invoice_id>/edit/", fulfilment_views.InvoiceUpdateView.as_view(), name="invoice_edit"),
    path(
        "invoices/<int:invoice_id>/dispute/",
        fulfilment_views.InvoiceDisputeView.as_view(),
        name="invoice_dispute",
    ),
    path(
        "invoices/<int:invoice_id>/payments/new/",
        fulfilment_views.PaymentRecordView.as_view(),
        name="payment_record",
    ),
    path(
        "payments/<int:payment_id>/confirm/",
        fulfilment_views.PaymentConfirmView.as_view(),
        name="payment_confirm",
    ),
    # Before Stock, the way the work runs: stock has to have somewhere to rest
    # before there is any to look at.
    path("network/", network_views.NetworkView.as_view(), name="network"),
    path("network/new/", network_views.SupplyPointCreateView.as_view(), name="supply_point_create"),
    path(
        "network/<int:supply_point_id>/edit/",
        network_views.SupplyPointUpdateView.as_view(),
        name="supply_point_edit",
    ),
    path("stock/", views.StockView.as_view(), name="stock"),
    # No edit screen for a movement, deliberately: the ledger is append-only,
    # and a correction is another movement naming its cause.
    path("stock/movements/", views.MovementsView.as_view(), name="movements"),
    path("stock/movements/new/", stock_views.MovementRecordView.as_view(), name="movement_record"),
    path(
        "stock/movements/<int:movement_id>/remove/",
        stock_views.MovementRemoveView.as_view(),
        name="movement_remove",
    ),
    path("stock/counts/new/", stock_views.StockCountRecordView.as_view(), name="stock_count_record"),
    # What a visit gives out, per opportunity and item. "new" before the id.
    path("stock/dispensing/", visit_views.DispensingRulesView.as_view(), name="dispensing_rules"),
    path("stock/dispensing/new/", visit_views.DispensingRuleCreateView.as_view(), name="dispensing_rule_create"),
    path(
        "stock/dispensing/<int:rule_id>/edit/",
        visit_views.DispensingRuleUpdateView.as_view(),
        name="dispensing_rule_edit",
    ),
    # What we believe each field worker holds, and one worker's page.
    path("workers/", visit_views.WorkersView.as_view(), name="workers"),
    path("workers/<int:supply_point_id>/", visit_views.WorkerDetailView.as_view(), name="worker_detail"),
    path("flow/", visit_views.StockFlowView.as_view(), name="flow"),
    # A workflow pinned into this programme's supply navigation (workflow_views/), in the supply frame.
    path("views/<slug:slug>/", workflow_page_views.SupplyWorkflowPageView.as_view(), name="workflow_view"),
    # Our own stock on the road between two of our places. "new" before the
    # int route, so the literal cannot be read as an id.
    path("stock/consignments/new/", stock_views.ConsignmentDispatchView.as_view(), name="consignment_dispatch"),
    path(
        "stock/consignments/<int:consignment_id>/receive/",
        stock_views.ConsignmentReceiveView.as_view(),
        name="consignment_receive",
    ),
    path("distribution/", views.DistributionView.as_view(), name="distribution"),
    # What to issue, who is running short, enough until the next delivery, and what to buy next.
    path("plan/", plan_views.PlanView.as_view(), name="plan"),
    path("plan/stores/", plan_views.PlanStoresView.as_view(), name="plan_stores"),
    path("plan/programme/", plan_views.PlanProgrammeView.as_view(), name="plan_programme"),
    path("plan/change/", plan_views.PlanInputsView.as_view(), name="plan_inputs"),
    path("plan/buffer/", plan_views.PlanBufferPlaceView.as_view(), name="plan_buffer_place"),
    # Stock that is missing, taken, damaged or expired, and who is responsible where it rests.
    path("issues/", issue_views.IssuesView.as_view(), name="issues"),
    path("issues/new/", issue_views.IssueReportView.as_view(), name="issue_report"),
    path("issues/<int:issue_id>/follow-up/", issue_views.IssueFollowUpView.as_view(), name="issue_follow_up"),
    path("issues/<int:issue_id>/log/", issue_views.IssueLogView.as_view(), name="issue_log"),
    path("issues/<int:issue_id>/close/", issue_views.IssueResolveView.as_view(), name="issue_resolve"),
    path("issues/<int:issue_id>/evidence/", issue_views.IssueEvidenceView.as_view(), name="issue_evidence"),
    path("issues/custodian/", issue_views.CustodianAssignView.as_view(), name="custodian_assign"),
    # Quality tests a supervisor or store keeper carried out: a batch in store, a dispenser sample, storage.
    path("tests/", quality_views.TestsView.as_view(), name="tests"),
    path("tests/download/", quality_views.TestsDownloadView.as_view(), name="tests_download"),
    path("tests/new/<slug:kind>/", quality_views.TestRecordView.as_view(), name="test_record"),
    path("tests/<int:test_id>/withdraw/", quality_views.TestWithdrawView.as_view(), name="test_withdraw"),
    path("distribution/new/", distribution_views.DistributionRecordView.as_view(), name="distribution_record"),
    # How each partner distributes, and who runs which place.
    path("partners/", partner_views.PartnersView.as_view(), name="partners"),
    path("partners/plan/", partner_views.PartnerPlanView.as_view(), name="partner_plan"),
    path("partners/deliveries/", partner_views.DeliverySuggestionsView.as_view(), name="partner_deliveries"),
    path("partners/contact/", partner_views.PartnerProfileView.as_view(), name="partner_contact"),
    path("partners/places/", partner_views.AssignPlacesView.as_view(), name="partner_places"),
    path("distribution/plan/", distribution_views.DistributionPlanView.as_view(), name="distribution_plan"),
    path(
        "distribution/<int:distribution_id>/confirm-as-planned/",
        distribution_views.DistributionConfirmAsPlannedView.as_view(),
        name="distribution_confirm_as_planned",
    ),
    path(
        "distribution/<int:distribution_id>/from-message/",
        distribution_views.DistributionFromMessageView.as_view(),
        name="distribution_from_message",
    ),
    path(
        "distribution/<int:distribution_id>/received-all/",
        distribution_views.DistributionReceivedAllView.as_view(),
        name="distribution_received_all",
    ),
    path(
        "distribution/lines/<int:line_id>/received/",
        distribution_views.DistributionReceivedView.as_view(),
        name="distribution_received",
    ),
    # Alerts: who is told about what, and the log of what they were told.
    path("alerts/", alert_views.AlertListView.as_view(), name="alerts"),
    path("alerts/new/", alert_views.AlertCreateView.as_view(), name="alert_create"),
    path("alerts/partners/", alert_views.AlertPartnerSetupView.as_view(), name="alert_partner_setup"),
    path("alerts/check-now/", alert_views.AlertCheckNowView.as_view(), name="alert_check_now"),
    path("alerts/<int:subscription_id>/edit/", alert_views.AlertUpdateView.as_view(), name="alert_edit"),
    path("alerts/<int:subscription_id>/delete/", alert_views.AlertDeleteView.as_view(), name="alert_delete"),
    # Supplier update links: the programme's screens for issuing them...
    path("links/", update_link_views.UpdateLinkListView.as_view(), name="update_links"),
    path("links/new/", update_link_views.UpdateLinkIssueView.as_view(), name="update_link_issue"),
    path(
        "links/<int:link_id>/revoke/",
        update_link_views.UpdateLinkRevokeView.as_view(),
        name="update_link_revoke",
    ),
    # ...and the page behind one. Unauthenticated and token-gated: the only
    # route in the domain without login_required, and skip-listed in
    # labs/oauth_session.py for the same reason Pulse's public displays are.
    path("u/<str:token>/", update_link_views.UpdateLinkPublicView.as_view(), name="update_link_public"),
    path("u/<str:token>/field/", field_views.FieldPageView.as_view(), name="update_link_field"),
    path("u/<str:token>/field/data.json", field_views.FieldDataView.as_view(), name="update_link_field_data"),
    path("u/<str:token>/field/count/", field_views.FieldCountView.as_view(), name="update_link_field_count"),
    path("u/<str:token>/field/photo/", field_views.FieldPhotoView.as_view(), name="update_link_field_photo"),
    path("u/<str:token>/field/sw.js", field_views.FieldServiceWorkerView.as_view(), name="update_link_field_sw"),
    path(
        "u/<str:token>/field/manifest.webmanifest",
        field_views.FieldManifestView.as_view(),
        name="update_link_field_manifest",
    ),
]

if settings.DEBUG:
    # Local iteration only: the labs OAuth middleware cannot be satisfied on a
    # laptop. Raises Http404 on its own if DEBUG is ever off. See dev_views.
    from connect_labs.supply_chain import dev_views

    urlpatterns += [path("dev-login/", dev_views.dev_login, name="dev_login")]


# Every program page can be viewed as of a past date (history/as_of.py). One
# pass over the finished list rather than a decorator on each of ~100 lines,
# so a route added later is covered without anyone remembering to.
#
# Left live: the market (cross-program, and public), the login-free update
# link (no program in the labs context -- the token decides), the API
# (operations are the write path; an as-of read belongs to the pages), the
# portfolios (above programs: rewinding the one program in context would show
# it in the past beside every other one live), the programme map (the same
# page as a portfolio's), a pinned workflow (its runner reads live, and carries
# as_of to its supply sources itself), the dev login and the old-URL redirect.
_LIVE_PREFIXES = ("market/", "u/", "api/", "portfolios/", "map/", "views/", "dev-login/")

# The stock pages: a past day means what had HAPPENED by then, read live with
# the day passed to every stock read, not what the records said that evening
# (history/as_of.py, #2343). Exact routes: the forms and dispensing rules under
# stock/ are records, and rewind like every other record.
_HAPPENED_ROUTES = {
    "network/",
    "stock/",
    "stock/movements/",
    "workers/",
    "workers/<int:supply_point_id>/",
    "flow/",
    "plan/",
    "plan/stores/",
    "plan/programme/",
}


def _is_live(pattern, prefix="") -> bool:
    route = prefix + str(pattern.pattern).lstrip("^")
    # The front door wraps the Overview it serves itself (views.supply_front_door).
    if route == "" or route.startswith(_LIVE_PREFIXES):
        return True
    return getattr(pattern.callback, "view_class", None) is RedirectView


def _wrap(pattern, prefix=""):
    # None today; here so a future nested include() is wrapped, under its prefix.
    if hasattr(pattern, "url_patterns"):
        for child in pattern.url_patterns:
            _wrap(child, prefix + str(pattern.pattern).lstrip("^"))
        return pattern
    if not _is_live(pattern, prefix):
        route = prefix + str(pattern.pattern).lstrip("^")
        pattern.callback = as_of_view(pattern.callback, rewind=route not in _HAPPENED_ROUTES)
    return pattern


urlpatterns = [_wrap(p) for p in urlpatterns]
