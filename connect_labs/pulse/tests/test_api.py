"""Read API.

The behaviour most worth protecting: the server, not the page, decides whether
anything may be called LIVE. A display that decides for itself will show a
green badge over data that stopped arriving days ago — the single worst thing
this system could do in front of a funder.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from connect_labs.pulse import ingest
from connect_labs.pulse.models import PulseEvent, PulseIngestHealth, PulseOpportunity, PulseScalar, PulseWork


def make_event(vid, *, field_ts=None, status="approved", usd="0.70", flagged=False, country="NG"):
    now = timezone.now()
    ts = field_ts or now
    return PulseEvent.objects.create(
        connect_visit_id=vid,
        opportunity_id=765,
        field_ts=ts,
        sync_ts=ts + timedelta(minutes=9),
        lat=11.03,
        lon=7.63,
        country=country,
        status=status,
        flagged=flagged,
        flag_type="duration" if flagged else "",
        service_slug="mbw",
        worker_hash="985770f1bf2079f58119",
        usd_to_worker=usd if status == "approved" else None,
    )


@pytest.fixture
def populated(db, settings, django_user_model):
    # A configured poller is part of a working system, not an extra: without
    # one there is no ingest, and the API says so instead of badging LIVE.
    django_user_model.objects.create(username="poller-account")
    settings.PULSE_POLLER_USERNAME = "poller-account"
    PulseOpportunity.objects.create(
        opportunity_id=765, name="Mother Baby Wellness (Nigeria)", lifetime_visit_count=120351, is_active=True
    )
    PulseScalar.objects.create(key="scope", value={"opportunities": 494, "lifetime_visits": 1647855, "programs": 108})
    for i in range(1, 11):
        make_event(i, field_ts=timezone.now() - timedelta(hours=i))
    make_event(50, status="rejected", usd=None)
    make_event(51, flagged=True)
    ingest.rebuild_rollups()


@pytest.mark.django_db
class TestSummary:
    def test_returns_scope_and_totals(self, client, populated):
        data = client.get(reverse("pulse:api_summary")).json()
        assert data["scope"]["lifetime_visits"] == 1647855
        assert data["stored"]["events"] == 12
        assert data["by_status"]["approved"] == 11
        assert data["by_status"]["rejected"] == 1

    def test_exposes_labels_so_cards_need_no_hardcoded_copy(self, client, populated):
        labels = client.get(reverse("pulse:api_summary")).json()["labels"]
        assert labels["countries"]["NG"] == "Nigeria"
        assert labels["flags"]["duration"] == "form filled too fast"

    def test_summary_carries_no_pii(self, client, populated):
        body = client.get(reverse("pulse:api_summary")).content.decode()
        assert "entity_name" not in body
        assert "phone" not in body


@pytest.mark.django_db
class TestIngestHonesty:
    def test_live_not_ok_when_ingest_never_ran(self, client, populated):
        data = client.get(reverse("pulse:api_summary")).json()
        assert data["ingest"]["live_ok"] is False
        assert "never" in data["ingest"]["message"].lower()

    def test_live_ok_after_recent_success(self, client, populated):
        ingest.record_success("tail")
        ingest.record_success("cheap")
        state = client.get(reverse("pulse:api_summary")).json()["ingest"]
        assert state["live_ok"] is True
        assert state["poller"] == "poller-account"

    def test_names_the_account_it_polls_as(self, client, populated):
        """Scope follows the poller's org membership, so a wrong account rescales
        every figure on screen. Prod proved it: the numbers came out ~5x low and
        nothing errored. Naming the account on the page makes that visible from
        the display rather than only from arithmetic nobody does."""
        state = client.get(reverse("pulse:api_summary")).json()["ingest"]
        assert state["poller"] == "poller-account"
        assert state["poller_error"] == ""

    def test_unconfigured_poller_cannot_be_badged_live(self, client, populated, settings):
        """No poller means no further ingest, so the last data received is all
        there will ever be — the badge must drop immediately rather than wait
        for staleness to accumulate."""
        settings.PULSE_POLLER_USERNAME = ""
        ingest.record_success("tail")
        ingest.record_success("cheap")

        state = client.get(reverse("pulse:api_summary")).json()["ingest"]
        assert state["live_ok"] is False
        assert state["poller"] == ""
        assert "no pulse poller configured" in state["poller_error"].lower()
        assert "poller" in state["message"].lower()

    def test_stale_ingest_refuses_to_claim_live(self, client, populated):
        """The failure that matters: the poller's refresh token died hours ago
        and nothing arrived since, but the page would still badge itself LIVE."""
        ingest.record_success("tail")
        health = PulseIngestHealth.objects.get(tier="tail")
        health.last_success_at = timezone.now() - timedelta(hours=5)
        health.save()

        state = client.get(reverse("pulse:api_summary")).json()["ingest"]
        assert state["live_ok"] is False
        assert "not live" in state["message"].lower()
        assert state["staleness_seconds"] > 3600

    def test_one_dead_tier_makes_the_whole_display_not_live(self, client, populated):
        ingest.record_success("tail")
        PulseIngestHealth.objects.create(tier="cheap")  # never succeeded
        assert client.get(reverse("pulse:api_summary")).json()["ingest"]["live_ok"] is False

    def test_events_endpoint_also_reports_ingest_state(self, client, populated):
        """Cards that only poll events must be able to tell they're stale too."""
        assert "ingest" in client.get(reverse("pulse:api_events")).json()


def make_work(key, *, service="mbw", country="NG", status="approved", worker="1.00", org="0.50"):
    return PulseWork.objects.create(
        work_key=f"{key:0>64}",
        opportunity_id=765,
        service_slug=service,
        country=country,
        status=status,
        created_ts=timezone.now(),
        usd_to_worker=worker,
        usd_to_org=org,
    )


@pytest.mark.django_db
class TestMoneyTotals:
    """Money out the door means BOTH streams.

    The works spine records a worker payout and an org payout on every unit of
    approved work. A headline built from ``usd_to_worker`` alone understates
    what verified delivery moved by the whole org share — on real data a
    comparable amount of money, not a rounding error — so every money figure
    the display leads with must be the sum, with the split still visible.
    """

    def test_headline_is_workers_plus_orgs(self, client, populated):
        """The two streams are ADDITIVE, not nested.

        Verified against Connect's own source rather than assumed: the worker
        figure is `approved_count * payment_unit.amount` and the org figure is
        `approved_count * payment_unit.org_amount` — separate fields — and
        Connect's invoice generator bills `total_amount_usd = flw_usd +
        org_usd`. Had they been nested, this sum would double-count and the
        headline would be wrong in the safest-looking way possible.
        """
        make_work(1, worker="1.00", org="0.50")
        make_work(2, worker="2.00", org="1.00")

        m = client.get(reverse("pulse:api_summary")).json()["money"]
        assert m["to_workers"] == 3.0
        assert m["to_orgs"] == 1.5
        assert m["total_paid"] == 4.5

    def test_the_split_survives_beside_the_total(self, client, populated):
        """The total must never replace the split.

        `to_orgs` is only populated for *managed* opportunities, so the total
        covers a subset differently from the worker figure. A funder reading one
        blended number could not tell how much reached the worker, which is the
        claim this screen exists to make."""
        make_work(1, worker="1.00", org="0.50")

        m = client.get(reverse("pulse:api_summary")).json()["money"]
        assert m["to_workers"] and m["to_orgs"] and m["total_paid"]

    def test_cost_per_service_has_an_all_in_figure(self, client, populated):
        make_work(1, worker="1.00", org="0.50")
        make_work(2, worker="1.00", org="0.50")
        make_work(3, status="pending", worker="0.00", org="0.00")

        m = client.get(reverse("pulse:api_summary")).json()["money"]
        assert m["approved_works"] == 2
        assert m["usd_per_approved_work"] == 1.0
        assert m["total_per_approved_work"] == 1.5

    def test_service_breakdown_carries_both_streams(self, client, populated):
        make_work(1, service="mbw", worker="1.00", org="0.50")
        make_work(2, service="kmc", worker="0.10", org="4.00")

        rows = {r["service"]: r for r in client.get(reverse("pulse:api_summary")).json()["money"]["by_service"]}
        assert rows["mbw"]["usd"] == 1.0
        assert rows["mbw"]["usd_org"] == 0.5
        assert rows["mbw"]["usd_total"] == 1.5
        assert rows["kmc"]["usd_total"] == 4.1
        assert rows["kmc"]["total_rate"] == 4.1

    def test_breakdowns_rank_on_the_total_not_the_worker_share(self, client, populated):
        """A service can be org-heavy (KMC's payment units span visits). Ranking
        on the worker share alone would bury it below smaller programs."""
        make_work(1, service="mbw", country="NG", worker="1.00", org="0.00")
        make_work(2, service="kmc", country="UG", worker="0.10", org="4.00")

        data = client.get(reverse("pulse:api_summary")).json()["money"]
        assert [r["service"] for r in data["by_service"]] == ["kmc", "mbw"]
        assert [r["country"] for r in data["by_country"]] == ["UG", "NG"]

    def test_country_coverage_note_reconciles_against_the_total(self, client, populated):
        make_work(1, country="NG", worker="1.00", org="0.50")
        make_work(2, country="", worker="2.00", org="1.00")  # country never resolved

        cov = client.get(reverse("pulse:api_summary")).json()["money"]["by_country_unattributed"]
        assert cov["usd_total"] == 3.0
        assert cov["usd_total_share"] == pytest.approx(1.5 / 4.5)


@pytest.mark.django_db
class TestEvents:
    def test_returns_positional_rows_with_a_field_map(self, client, populated):
        data = client.get(reverse("pulse:api_events")).json()
        assert data["fields"][0] == "visit_id"
        assert len(data["events"]) == 12
        assert data["cursor"] == 51

    def test_since_cursor_returns_only_newer(self, client, populated):
        data = client.get(reverse("pulse:api_events"), {"since": 10}).json()
        ids = [row[0] for row in data["events"]]
        assert ids == [50, 51]

    def test_events_carry_no_worker_identity(self, client, populated):
        data = client.get(reverse("pulse:api_events")).json()
        worker_idx = data["fields"].index("worker")
        # Truncated hash only — never a name, never the full identifier.
        assert all(len(row[worker_idx] or "") <= 6 for row in data["events"])


@pytest.mark.django_db
class TestReplay:
    def test_window_is_selected_on_field_time(self, client, populated):
        """Selecting on arrival time while pacing on field time makes a window
        span far wider than its label claims — the prototype's 'last 48h'
        actually covered nine days because of the offline-sync tail."""
        data = client.get(reverse("pulse:api_replay"), {"hours": 6}).json()
        assert data["window"]["basis"] == "field_ts"
        assert data["window"]["hours"] == 6

    def test_window_excludes_events_outside_it(self, client, populated):
        make_event(900, field_ts=timezone.now() - timedelta(days=9))
        data = client.get(reverse("pulse:api_replay"), {"hours": 48}).json()
        assert 900 not in [row[0] for row in data["events"]]

    def test_events_are_ordered_by_field_time(self, client, populated):
        data = client.get(reverse("pulse:api_replay"), {"hours": 72}).json()
        ts_idx = data["fields"].index("field_ts")
        stamps = [row[ts_idx] for row in data["events"]]
        assert stamps == sorted(stamps)

    def test_truncation_is_declared(self, client, populated):
        """Silent truncation reads as 'that's all there was'."""
        data = client.get(reverse("pulse:api_replay"), {"hours": 72, "limit": 3}).json()
        assert data["sampled"] is True
        assert len(data["events"]) == 3

    def test_a_capped_window_is_sampled_across_not_cut_at_the_head(self, client, db):
        """Slicing an ordered queryset returns the window's *head*.

        On prod this made a longer window show less: 336h returned 2000 rows
        spanning 12.8h, 94% from one country, because whichever program
        submitted first monopolised the head. Four of the eight countries with
        delivery never appeared, so the map read as one country at any zoom.
        """
        now = timezone.now()
        # Two countries, interleaved in time: NG early, KE late. A head-slice
        # would return only NG; a sample must reach both ends.
        for i in range(60):
            make_event(2000 + i, field_ts=now - timedelta(hours=47 - (i // 2)), country="NG")
        for i in range(60):
            make_event(3000 + i, field_ts=now - timedelta(hours=20 - (i // 4)), country="KE")

        data = client.get(reverse("pulse:api_replay"), {"hours": 48, "limit": 20}).json()
        assert data["sampled"] is True
        assert data["sample_stride"] > 1
        assert data["matched"] > len(data["events"])

        ts_idx = data["fields"].index("field_ts")
        cty_idx = data["fields"].index("country")
        stamps = [r[ts_idx] for r in data["events"]]
        span_hours = (max(stamps) - min(stamps)) / 3600
        assert span_hours > 20, f"sample covers only {span_hours:.1f}h of a 48h window"
        assert {"NG", "KE"} <= {r[cty_idx] for r in data["events"]}, "sample missed a country entirely"

    def test_sampling_is_deterministic_so_replay_does_not_reshuffle(self, client, populated):
        """The viewer polls repeatedly; a re-sampled window would make points
        appear and vanish between frames."""
        now = timezone.now()
        for i in range(50):
            make_event(4000 + i, field_ts=now - timedelta(hours=i % 40))

        a = client.get(reverse("pulse:api_replay"), {"hours": 48, "limit": 10}).json()
        b = client.get(reverse("pulse:api_replay"), {"hours": 48, "limit": 10}).json()
        assert [r[0] for r in a["events"]] == [r[0] for r in b["events"]]

    def test_an_uncapped_window_is_neither_sampled_nor_truncated(self, client, populated):
        data = client.get(reverse("pulse:api_replay"), {"hours": 72}).json()
        assert data["sampled"] is False
        assert data["sample_stride"] == 1
        assert data["truncated"] is False


@pytest.mark.django_db
class TestPublicAccess:
    def test_unknown_token_is_404(self, client):
        assert client.get(reverse("pulse:public", args=["nope"])).status_code == 404

    def test_revoked_token_is_404_and_indistinguishable_from_unknown(self, client, django_user_model):
        from connect_labs.pulse.views import mint_public_token

        user = django_user_model.objects.create(username="jj")
        token = mint_public_token(user, label="A funder")
        assert client.get(reverse("pulse:public", args=[token.token])).status_code == 200

        token.revoked = True
        token.save()
        revoked = client.get(reverse("pulse:public", args=[token.token]))
        unknown = client.get(reverse("pulse:public", args=["definitely-not-a-token"]))
        assert revoked.status_code == unknown.status_code == 404

    def test_public_page_sets_noindex(self, client, django_user_model):
        from connect_labs.pulse.views import mint_public_token

        user = django_user_model.objects.create(username="jj2")
        token = mint_public_token(user)
        response = client.get(reverse("pulse:public", args=[token.token]))
        assert "noindex" in response["X-Robots-Tag"]

    def test_tokens_are_unguessable(self, django_user_model):
        from connect_labs.pulse.views import mint_public_token

        user = django_user_model.objects.create(username="jj3")
        tokens = {mint_public_token(user).token for _ in range(5)}
        assert len(tokens) == 5
        assert all(len(t) >= 24 for t in tokens)

    def test_authenticated_display_requires_login(self, client):
        response = client.get(reverse("pulse:display", args=["nightmap"]))
        assert response.status_code in (302, 403)


@pytest.mark.django_db
class TestGestureControl:
    """Webcam gesture control is a demo toy: opt-in by URL, never on a public link.

    The ordinary display must not even load the script, so nobody meets a
    camera button they did not ask for.
    """

    def test_absent_from_the_ordinary_display(self, client, django_user_model):
        client.force_login(django_user_model.objects.create(username="demo1"))
        body = client.get(reverse("pulse:display", args=["nightmap"])).content.decode()
        assert "pulse/gestures.js" not in body
        assert 'id="btn-gestures"' not in body

    def test_loaded_when_the_url_asks_for_it(self, client, django_user_model):
        client.force_login(django_user_model.objects.create(username="demo2"))
        body = client.get(reverse("pulse:display", args=["nightmap"]) + "?gestures=1").content.decode()
        assert "pulse/gestures.js" in body
        assert 'id="btn-gestures"' in body
        assert "{#" not in body

    def test_never_on_a_public_link(self, client, django_user_model):
        from connect_labs.pulse.views import mint_public_token

        token = mint_public_token(django_user_model.objects.create(username="demo3"))
        body = client.get(reverse("pulse:public", args=[token.token]) + "?gestures=1").content.decode()
        assert "pulse/gestures.js" not in body
        assert 'id="btn-gestures"' not in body


@pytest.mark.django_db
class TestOperatorIndex:
    """The operator page, where a wrong poller has to be catchable by eye."""

    def test_names_the_poller_and_never_on_the_public_page(self, client, populated, django_user_model):
        from connect_labs.pulse.views import mint_public_token

        operator = django_user_model.objects.create(username="operator")
        client.force_login(operator)
        body = client.get(reverse("pulse:index")).content.decode()
        assert "poller-account" in body

        # The account we poll as is an operational detail, not something a
        # funder holding a public link should ever be shown.
        client.logout()
        token = mint_public_token(operator, label="A funder")
        public = client.get(reverse("pulse:public", args=[token.token])).content.decode()
        assert "poller-account" not in public

    def test_unconfigured_poller_is_called_out_on_the_page(self, client, populated, settings, django_user_model):
        settings.PULSE_POLLER_USERNAME = ""
        client.force_login(django_user_model.objects.create(username="operator2"))
        body = client.get(reverse("pulse:index")).content.decode()
        assert "No poller configured" in body

    def test_template_comments_do_not_leak_into_the_page(self, client, populated, django_user_model):
        """`{# ... #}` only comments out a single line; a multi-line one renders
        its tail as visible text on the page."""
        client.force_login(django_user_model.objects.create(username="operator3"))
        assert "{#" not in client.get(reverse("pulse:index")).content.decode()

    @pytest.mark.advisory
    def test_operator_page_uses_no_bootstrap_only_classes(self):
        """base.html ships Tailwind, so Bootstrap class names are silent no-ops.

        This page was written entirely in them — card / card-body / row / col /
        badge bg-success / table-sm / btn-primary — and rendered as unstyled
        semantic HTML on prod for its whole life. Nothing caught it, because
        every other test here asserts strings are *present in the body*, and a
        substring check passes identically with no CSS at all. Only a screenshot
        showed it.

        So this asserts on the class vocabulary rather than on appearance, which
        is the part that can be checked without eyes. Scanned against the
        template source, not the rendered page, so base.html's own markup can't
        muddy the result.
        """
        import re
        from pathlib import Path

        from django.conf import settings

        src = Path(settings.APPS_DIR) / "templates" / "pulse" / "index.html"
        # Drop Django comments — they legitimately *name* these classes to
        # explain the bug, and `{# #}` is single-line so this is exact.
        body = "\n".join(line for line in src.read_text().splitlines() if not line.strip().startswith("{#"))

        bootstrap_only = [
            "card-body",
            "text-muted",
            "table-sm",
            "btn-primary",
            "btn-sm",
            "col-md-",
            "text-uppercase",
            "d-flex",
            "flex-grow-1",
            "bg-success",
            "bg-warning",
            "text-success",
            "text-danger",
            "text-dark",
        ]
        found = [c for c in bootstrap_only if c in body]
        assert not found, (
            f"Bootstrap-only classes in a template that extends base.html (Tailwind): {found}. "
            "These render as nothing. Use the Tailwind/audit_trail house style instead."
        )
        # And confirm it is positively styled, not merely free of the wrong classes.
        assert re.search(r"class=\"[^\"]*\brounded-lg\b", body), "expected Tailwind styling"


class TestDisplayCopy:
    """The funder-facing act copy.

    A figure written into a headline cannot be checked by eye — it looks exactly
    as authoritative when it is stale. The Financial view shipped
    `'$663,682 has reached frontline workers'` as a literal against a live
    $478,490: 39% high, on the same screen as two correct copies of the real
    number. Titles quoting money must be functions of the summary.
    """

    def test_no_currency_amount_is_hardcoded_in_act_copy(self):
        import re
        from pathlib import Path

        from django.conf import settings

        src = (Path(settings.APPS_DIR) / "static" / "pulse" / "display.js").read_text()
        # Block comments are stripped first: the note above the ledger title
        # quotes the offending figures on purpose, and a comment cannot reach a
        # screen. Everything that can render is still scanned.
        src = re.sub(r"/\*.*?\*/", "", src, flags=re.DOTALL)

        # A currency literal is `$` immediately followed by a digit. Interpolation
        # (`${usd(...)}`) and the DOM helper (`$('#id')`) are `$` followed by `{`
        # or `(`, so this discriminates cleanly without parsing JS.
        offenders = re.findall(r"\$\d[\d,\.]*", src)
        assert not offenders, (
            f"Hardcoded currency in display copy: {offenders}. "
            "Make the title a function of the summary so the figure tracks the data."
        )


class TestPhoneLayout:
    """A public Pulse link is shareable, so a funder may well open it on a phone.

    The stylesheet's smallest breakpoint was 900px — a small laptop. Below it
    the shell stacked, but the top-bar scope block and the KPI row never
    wrapped, so a 390px screen laid out 756px wide and had to be dragged
    sideways. Measured in a real browser; asserted here on the stylesheet so a
    later edit can't quietly drop it.
    """

    def _css(self):
        from pathlib import Path

        from django.conf import settings

        return (Path(settings.APPS_DIR) / "static" / "pulse" / "pulse.css").read_text()

    def test_the_privacy_note_survives_on_a_phone(self):
        """It states that household coordinates and names are never shown. It is
        a compliance statement, so shrinking the layout must not drop it.

        The note lives in the bottom bar as .pulse-privacy-line (it moved off
        the map when the overlays were cleared); it must exist, and no phone
        rule may hide it the way .pulse-kbd legitimately is hidden."""
        css = self._css()
        assert ".pulse-privacy-line" in css
        phone = css[css.index("@media (max-width: 620px)") :]
        for chunk in phone.split(".pulse-privacy-line")[1:]:
            assert "display: none" not in chunk.split("}")[0]


class TestStylesheetStructuralClasses:
    """The classes that own the page's layout must be defined exactly once.

    A partner-window meter was added as ``.pulse-bar`` — which is already the
    top status bar. Being later in the file it won, and the whole header was
    restyled as a 46x4px progress meter: the clock, Pause, Go live, both filters
    and the scope figures were crushed to ~10px and overlapped each other.

    Nothing failed. The elements were present, ``visible``, opacity 1 — only
    their box was wrong, which no assertion about markup would have caught.
    These names are the grid-area owners, so redefining one silently destroys
    the shell.
    """

    STRUCTURAL = ["pulse-shell", "pulse-bar", "pulse-kpi", "pulse-map", "pulse-act", "pulse-tick"]

    def _css(self):
        from pathlib import Path as P

        from django.conf import settings

        return (P(settings.APPS_DIR) / "static" / "pulse" / "pulse.css").read_text()

    def test_each_structural_class_is_defined_once(self):
        import re

        src = re.sub(r"/\*.*?\*/", "", self._css(), flags=re.DOTALL)
        for name in self.STRUCTURAL:
            hits = re.findall(r"(?m)^\." + re.escape(name) + r"\s*\{", src)
            assert len(hits) == 1, (
                f".{name} is defined {len(hits)} times as a bare class rule. It owns page "
                "layout, so a second definition silently restyles the shell — this is exactly "
                "how the top bar became a 46px progress meter."
            )


class TestTopBarFitsAndTickerAligns:
    """Two regressions the stylesheet can be checked for directly.

    The bar's content needs ~1580px at full size, so every laptop narrower than
    1600 clipped its right-hand end — the scope figures first, then the filters.
    Nothing errored; the controls were simply off-screen.

    Separately, the responsive ticker grid still declared six columns after a
    seventh (Partner) was added to the base grid, so below 1180px every cell
    landed one column left of its heading.
    """

    def _css(self):
        from pathlib import Path as P

        from django.conf import settings

        return (P(settings.APPS_DIR) / "static" / "pulse" / "pulse.css").read_text()

    def _cols(self, block):
        import re

        m = re.search(r"grid-template-columns:([^;]+);", block)
        return len(m.group(1).split()) if m else 0

    # The seven cells a ticker row renders, in order. The outcome cell carries
    # no class of its own, so it is named here rather than detected.
    CELLS = ["t-time", "t-place", "t-svc", "t-org", "(outcome)", "t-worker", "t-usd"]

    def _tracks(self, block):
        """Grid tracks, treating `minmax(0, 1fr)` as the single track it is."""
        import re

        m = re.search(r"grid-template-columns:([^;]+);", block)
        if not m:
            return None
        text, depth, token, out = m.group(1).strip(), 0, "", []
        for ch in text:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            if ch.isspace() and depth == 0:
                if token:
                    out.append(token)
                    token = ""
            else:
                token += ch
        if token:
            out.append(token)
        return out

    def test_every_ticker_grid_accounts_for_every_cell(self):
        """A row renders seven cells, and each layout has to account for all of
        them: a track per visible cell, plus a zero-width track for any hidden
        cell it chose to keep a slot for.

        Both idioms are in use — the 1180px layout keeps seven tracks and zeroes
        the worker's, the 900px layout drops the tracks it hides. What is never
        valid is a track count that matches neither, which is what happened when
        a Partner cell was added and only the base grid was updated: every cell
        below 1180px landed one column left of its heading.
        """
        import re

        src = re.sub(r"/\*.*?\*/", "", self._css(), flags=re.DOTALL)
        # Split into the base stylesheet plus each media block.
        chunks = [("base", src.split("@media")[0])]
        for m in re.finditer(r"@media([^{]*)\{(.*?)\n\}", src, flags=re.DOTALL):
            chunks.append((m.group(1).strip(), m.group(2)))

        checked = 0
        for label, chunk in chunks:
            for block in re.findall(r"\.pulse-tick-head,\s*\.trow\s*\{([^}]*)\}", chunk):
                tracks = self._tracks(block)
                if tracks is None:
                    continue
                zeroed = sum(1 for t in tracks if t in ("0", "0px"))
                hidden = sum(
                    1
                    for cell in self.CELLS
                    if re.search(r"\." + re.escape(cell) + r"\b[^{}]*\{[^}]*display:\s*none", chunk)
                )
                visible = len(self.CELLS) - hidden
                assert len(tracks) - zeroed == visible, (
                    f"[{label}] ticker grid declares {len(tracks)} tracks ({zeroed} zero-width) "
                    f"for {visible} visible cells. Every cell lands under the wrong heading."
                )
                checked += 1
        assert checked >= 2, "expected the base grid and at least one responsive override"


@pytest.mark.django_db
class TestReplayRange:
    """Choosing the replay window explicitly.

    The loop a viewer sees is DERIVED, not configured: the store paces between
    the first and last event it received, so a partner with two visits ten
    minutes apart loops over ten minutes however many hours were requested.
    An explicit range is the only way to hold the window open over a quiet
    stretch — and the server has to honour it exactly, or the same collapse
    happens again one layer down.
    """

    def test_an_explicit_range_is_honoured(self, client, populated):
        now = timezone.now()
        make_event(700, field_ts=now - timedelta(days=6))
        frm = int((now - timedelta(days=7)).timestamp())
        to = int((now - timedelta(days=5)).timestamp())

        data = client.get(reverse("pulse:api_replay"), {"from": frm, "to": to}).json()
        ids = [r[0] for r in data["events"]]
        assert 700 in ids
        # Events inside the default rolling window but outside the range are out.
        assert 1 not in ids

    def test_the_declared_window_matches_what_was_asked_for(self, client, populated):
        now = timezone.now()
        frm = int((now - timedelta(hours=6)).timestamp())
        to = int((now - timedelta(hours=2)).timestamp())
        w = client.get(reverse("pulse:api_replay"), {"from": frm, "to": to}).json()["window"]
        assert w["hours"] == pytest.approx(4, abs=0.05)

    def test_a_reversed_range_falls_back_rather_than_returning_nothing(self, client, populated):
        now = int(timezone.now().timestamp())
        data = client.get(reverse("pulse:api_replay"), {"from": now, "to": now - 3600}).json()
        assert data["events"], "a nonsense range should degrade to the rolling window"

    def test_a_malformed_range_falls_back(self, client, populated):
        data = client.get(reverse("pulse:api_replay"), {"from": "banana", "to": "pear"}).json()
        assert data["events"]

    def test_summary_carries_an_activity_strip_for_the_picker(self, client, populated):
        """The picker is brushed over this. Without it you would be dragging a
        range across an empty axis with no idea where the work is."""
        data = client.get(reverse("pulse:api_summary")).json()
        assert data["activity"], "expected hourly activity across the retention window"
        assert {"t", "n"} <= set(data["activity"][0])
        # Every visit row is kept (retention 0), so there is no retention window to report.
        assert data["retention_days"] is None


class TestShareableUrlContract:
    """A pasted Pulse link has to open on what the sender was looking at.

    The page reads its state from the query string using the SAME names the API
    uses, so a URL built by hand behaves the way the API would suggest. These
    check the contract from the page side, since the params are consumed in JS.

    Every assertion below runs against a source form with whitespace collapsed
    AND quote style normalised. Three earlier versions of these tests failed on
    nothing but prettier — first a wrapped call, then single vs double quotes.
    A formatter reflowing a line is not a regression, and a test that says it is
    trains people to ignore it.
    """

    def _js(self):
        import re
        from pathlib import Path as P

        from django.conf import settings

        src = (P(settings.APPS_DIR) / "static" / "pulse" / "display.js").read_text()
        return re.sub(r"\s+", "", src).replace("'", '"')

    def test_the_page_reads_every_filter_it_can_apply(self):
        src = self._js()
        for param in ("service", "program", "org"):
            assert f'q.get("{param}")' in src, f"{param} is not read from the URL"

    def test_a_partner_link_opens_the_record_not_just_a_filtered_map(self):
        """Sharing a partner means sharing its dossier. `org` scopes the display
        AND opens the window, so a recipient does not have to know to click."""
        src = self._js()
        assert 'constpartner=q.get("partner")||org;' in src
        assert "openPartner(store,partner" in src

    def test_a_link_can_land_on_one_engagement_and_one_worker(self):
        src = self._js()
        assert 'q.get("opp")' in src
        assert 'q.get("worker")' in src

    def test_the_url_is_replaced_not_pushed(self):
        """This runs on wall displays that re-filter for minutes at a time.
        pushState would make every act change a history entry, and bury the way
        out of the page under dozens of them."""
        src = self._js()
        assert "history.replaceState" in src
        assert "history.pushState" not in src

    def test_absent_state_is_removed_from_the_url_rather_than_left_blank(self):
        """Otherwise closing a window leaves `?worker=` behind and the next
        person to copy the link shares a broken one."""
        assert "q.delete(k)" in self._js()


@pytest.mark.django_db
class TestHealthThresholdFollowsEachTiersCadence:
    """A tier is judged against its OWN beat, not the fastest tier's.

    The threshold was a single `6 x hot interval` = 6 minutes, which held only
    while every ingest tier ran at least every five. Moving the cheap tier to
    every fifteen made it spend nine minutes out of every fifteen "unhealthy",
    and the whole display showed "Data is not live" over data that was thirty
    seconds old. Confirmed on prod: cheap at 443s against a 360s threshold while
    tail was 30s and works 87s.

    The existing staleness test did not catch it because it ages a tier by five
    HOURS, which is stale under any threshold.
    """

    def test_the_cheap_tier_is_healthy_between_its_own_runs(self, client, populated):
        """Seven minutes is normal for a fifteen-minute beat and must not raise
        an alarm on a funder-facing screen."""
        ingest.record_success("tail")
        ingest.record_success("works")
        ingest.record_success("cheap")
        row = PulseIngestHealth.objects.get(tier="cheap")
        row.last_success_at = timezone.now() - timedelta(minutes=7)
        row.save()

        assert PulseIngestHealth.objects.get(tier="cheap").is_healthy is True
        assert client.get(reverse("pulse:api_summary")).json()["ingest"]["live_ok"] is True

    def test_a_genuinely_dead_cheap_tier_is_still_caught(self):
        """Generosity must stay bounded — a dead token cannot look live."""
        row = PulseIngestHealth.objects.create(tier="cheap", last_success_at=timezone.now() - timedelta(hours=3))
        assert row.is_healthy is False

    def test_the_fast_tiers_keep_a_tight_threshold(self):
        """The tail carries the display's freshness, so it must not inherit the
        cheap tier's slack."""
        row = PulseIngestHealth.objects.create(tier="tail", last_success_at=timezone.now() - timedelta(minutes=7))
        assert row.is_healthy is False
        assert row.stale_after_seconds == 6 * 60

    def test_the_thresholds_stay_in_step_with_the_beat_schedule(self):
        """The root cause: the schedule moved and the threshold did not. These
        are two places that have to agree, so assert they do."""
        from django.conf import settings

        from connect_labs.pulse.models import TIER_CADENCE_SECONDS

        beat = settings.CELERY_BEAT_SCHEDULE
        for tier, entry in (("tail", "pulse-visit-tail"), ("works", "pulse-works"), ("cheap", "pulse-cheap-tier")):
            minutes = beat[entry]["schedule"].minute
            # A crontab firing N times an hour has a cadence of 3600/N seconds.
            expected = int(3600 / len(minutes))
            assert TIER_CADENCE_SECONDS[tier] == expected, (
                f"{tier} runs every {expected}s per CELERY_BEAT_SCHEDULE but its health "
                f"threshold assumes {TIER_CADENCE_SECONDS[tier]}s. A tier judged against the "
                "wrong cadence reports the whole display as not live."
            )


@pytest.mark.django_db
class TestTheNotLiveMessageNamesWhatIsWrong:
    def test_it_names_the_stale_stream(self, client, populated):
        ingest.record_success("tail")
        ingest.record_success("works")
        ingest.record_success("cheap")
        row = PulseIngestHealth.objects.get(tier="cheap")
        row.last_success_at = timezone.now() - timedelta(hours=3)
        row.save()

        msg = client.get(reverse("pulse:api_summary")).json()["ingest"]["message"]
        assert "cheap" in msg, msg
        assert "180 minutes" in msg, msg

    def test_it_never_claims_zero_minutes(self, client, populated):
        """It used to quote the age of the NEWEST success across all tiers, so a
        stale stream rendered as "No successful ingest for 0 minutes" — alarming
        and self-contradicting at the same time."""
        ingest.record_success("tail")  # fresh
        PulseIngestHealth.objects.create(tier="cheap", last_success_at=timezone.now() - timedelta(seconds=30))
        row = PulseIngestHealth.objects.get(tier="cheap")
        row.consecutive_failures = 9  # unhealthy despite a recent success
        row.save()

        msg = client.get(reverse("pulse:api_summary")).json()["ingest"]["message"]
        assert "0 minutes" not in msg, msg
        assert "under a minute" in msg or "cheap" in msg, msg


@pytest.mark.django_db
class TestSummaryCache:
    """The summary is cached briefly, keyed by scope AND naming entitlement.

    The endpoint aggregates the full-history event table (~18s at 1.6M rows),
    so repeat loads must not recompute -- but a cached entitled payload leaking
    to an anonymous caller would be a partner-naming hole, so the variants may
    never share an entry.
    """

    def _spy(self, monkeypatch):
        from connect_labs.pulse import api

        calls = []
        orig = api.SummaryView._build

        def spy(self, request, *a, **kw):
            calls.append(1)
            return orig(self, request, *a, **kw)

        monkeypatch.setattr(api.SummaryView, "_build", spy)
        return calls

    def test_one_warm_scans_the_history_once_for_all_four_variants(self, populated, settings, monkeypatch):
        # The four variants differ only in names and cost view; building each
        # from scratch ran every full-history scan four times (~54s a warm).
        from django.core.cache import cache

        from connect_labs.pulse import api, tasks

        settings.PULSE_SUMMARY_CACHE_SECONDS = 60
        cache.clear()
        scans = []
        orig = api.SummaryView._scope_payload

        def spy(self, request, sc):
            scans.append(1)
            return orig(self, request, sc)

        monkeypatch.setattr(api.SummaryView, "_scope_payload", spy)
        assert tasks.warm_summary_cache() == 4
        assert len(scans) == 1

    def test_repeat_loads_hit_the_cache(self, client, populated, settings, monkeypatch):
        from django.core.cache import cache

        settings.PULSE_SUMMARY_CACHE_SECONDS = 60
        cache.clear()
        calls = self._spy(monkeypatch)
        url = reverse("pulse:api_summary")

        first = client.get(url).content
        second = client.get(url).content

        assert len(calls) == 1, "the second load should be served from cache"
        assert first == second

    def test_entitlement_variants_never_share_an_entry(
        self, client, populated, settings, monkeypatch, django_user_model
    ):
        from django.core.cache import cache

        settings.PULSE_SUMMARY_CACHE_SECONDS = 60
        cache.clear()
        calls = self._spy(monkeypatch)
        url = reverse("pulse:api_summary")

        client.get(url)  # anonymous -- no partner names
        client.force_login(django_user_model.objects.create_user("staff", password="pw"))
        client.get(url)  # entitled -- must not receive the anonymous entry

        assert len(calls) == 2, "an entitled caller must never be served the anonymous payload"
        client.get(url)
        assert len(calls) == 2, "but its own variant is cached like any other"

    def test_warmer_precomputes_both_variants(self, populated, settings, client, monkeypatch):
        from django.core.cache import cache

        from connect_labs.pulse import tasks

        settings.PULSE_SUMMARY_CACHE_SECONDS = 60
        cache.clear()
        # Names on/off x fixed costs separate/spread.
        assert tasks.warm_summary_cache() == 4

        calls = self._spy(monkeypatch)
        client.get(reverse("pulse:api_summary"))
        client.get(reverse("pulse:api_summary") + "?costs=spread")
        assert calls == [], "a warmed cache means the first viewer never computes, in either view"

    def test_unwatched_warmer_does_not_recompute_every_beat(self, populated, settings, monkeypatch):
        # The regression this pins: 4 variants x ~13s on a 60s beat kept a DB
        # core busy around the clock for a summary nobody had requested.
        from django.core.cache import cache

        from connect_labs.pulse import tasks

        settings.PULSE_SUMMARY_CACHE_SECONDS = 60
        settings.PULSE_SUMMARY_IDLE_WARM_SECONDS = 900
        cache.clear()
        assert tasks.warm_summary_cache() == 4, "the first warm still fills the cache"

        calls = self._spy(monkeypatch)
        for _ in range(5):
            assert tasks.warm_summary_cache() == 0
        assert calls == [], "with nobody watching, the next beats must not touch the event table"

    def test_idle_warm_outlives_its_gap_so_a_cold_link_still_hits(self, populated, settings, client, monkeypatch):
        from django.core.cache import cache

        from connect_labs.pulse import tasks

        settings.PULSE_SUMMARY_CACHE_SECONDS = 60
        settings.PULSE_SUMMARY_IDLE_WARM_SECONDS = 900
        cache.clear()
        ttls = []
        orig_set = cache.set

        def spy_set(key, value, timeout=None, *a, **kw):
            if str(key).startswith("pulse:summary:") and len(str(key)) > 30:
                ttls.append(timeout)
            return orig_set(key, value, timeout, *a, **kw)

        monkeypatch.setattr(cache, "set", spy_set)
        tasks.warm_summary_cache()
        assert ttls and min(ttls) > 900, "an idle entry must not expire before the next idle warm"

    def test_a_viewer_puts_the_warmer_back_on_every_beat(self, populated, settings, client, monkeypatch):
        from django.core.cache import cache

        from connect_labs.pulse import tasks

        settings.PULSE_SUMMARY_CACHE_SECONDS = 60
        settings.PULSE_SUMMARY_IDLE_WARM_SECONDS = 900
        cache.clear()
        tasks.warm_summary_cache()
        client.get(reverse("pulse:api_summary"))  # a viewer arrives

        calls = self._spy(monkeypatch)
        assert tasks.warm_summary_cache() == 4
        assert tasks.warm_summary_cache() == 4
        assert len(calls) == 8, "while watched, every beat refreshes every variant"

    def test_watched_warms_share_the_full_history_scans(self, populated, settings, client, monkeypatch):
        # While a display is open the warmer rebuilds every 60s; the works-spine and
        # connectivity scans behind money and the weekly trends (~15s of database time)
        # must not run on every one of those beats.
        from django.core.cache import cache

        from connect_labs.pulse import connectivity, tasks

        settings.PULSE_SUMMARY_CACHE_SECONDS = 60
        settings.PULSE_SUMMARY_IDLE_WARM_SECONDS = 900
        settings.PULSE_SUMMARY_SLOW_SECONDS = 600
        cache.clear()
        passes = []
        orig = connectivity.worker_weeks

        def spy(events):
            passes.append(1)
            return orig(events)

        monkeypatch.setattr(connectivity, "worker_weeks", spy)
        client.get(reverse("pulse:api_summary"))  # a viewer: every beat warms
        first = client.get(reverse("pulse:api_summary") + "?costs=spread").json()
        assert tasks.warm_summary_cache() == 4
        assert tasks.warm_summary_cache() == 4
        assert len(passes) == 1, "one connectivity pass serves every warm inside the slow window"
        again = client.get(reverse("pulse:api_summary") + "?costs=spread").json()
        assert again["money"] == first["money"]
        assert again["weekly"] == first["weekly"]

        settings.PULSE_SUMMARY_SLOW_SECONDS = 0
        tasks.warm_summary_cache()
        assert len(passes) == 2, "0 turns the shared scans off"

    def test_watched_warms_share_the_partner_menu_scans(self, populated, settings, client, monkeypatch):
        # The entitled variants each built the partner menu from grouped scans of the
        # whole works spine, on every 60s beat.
        from django.core.cache import cache

        from connect_labs.pulse import api, tasks

        settings.PULSE_SUMMARY_CACHE_SECONDS = 60
        settings.PULSE_SUMMARY_IDLE_WARM_SECONDS = 900
        settings.PULSE_SUMMARY_SLOW_SECONDS = 600
        cache.clear()
        scans = []
        orig = api._weekly_spark_by

        def spy(*a, **kw):
            scans.append(1)
            return orig(*a, **kw)

        monkeypatch.setattr(api, "_weekly_spark_by", spy)
        client.get(reverse("pulse:api_summary"))  # a viewer: every beat warms
        assert tasks.warm_summary_cache() == 4
        assert tasks.warm_summary_cache() == 4
        assert len(scans) == 1, "the menu's scans are shared across variants and beats"


@pytest.mark.django_db
class TestTrendSeries:
    """Weekly full-history trends: pass rate and worker connectivity.

    Connectivity is judged per worker-week by whether each visit was sent
    before the next was started (see test_connectivity.py for the pair rules).
    One slow sync must not flip an online worker, and vice versa.
    """

    def _mk(self, vid, worker, lag_hours, weeks_ago=1, at=None):
        ts = at or timezone.now() - timedelta(weeks=weeks_ago)
        return PulseEvent.objects.create(
            connect_visit_id=vid,
            opportunity_id=765,
            field_ts=ts,
            sync_ts=ts + timedelta(hours=lag_hours),
            status="approved",
            service_slug="mbw",
            worker_hash=worker,
        )

    def test_online_is_judged_per_worker_week(self, client, populated):
        # Four visits 30 minutes apart each. fast-worker sends each within 10
        # minutes: every pair prompt. slow-worker holds them for hours, with
        # one lucky prompt send -- which must not make them online.
        #
        # Two weeks back, not one, so the bucket holds ONLY these two workers:
        # the `populated` fixture reaches at most 10 hours back. Wednesday
        # morning, so the four visits cannot straddle a week boundary.
        two_weeks = timezone.now() - timedelta(weeks=2)
        wednesday = (two_weeks - timedelta(days=two_weeks.weekday())).replace(
            hour=8, minute=0, second=0, microsecond=0
        ) + timedelta(days=2)
        for i in range(4):
            self._mk(9000 + i, "fast-worker", 1 / 6, at=wednesday + timedelta(minutes=30 * i))
        for i, lag in enumerate((6, 1 / 6, 5, 4)):
            self._mk(9100 + i, "slow-worker", lag, at=wednesday + timedelta(minutes=30 * i))

        trends = client.get(reverse("pulse:api_summary")).json()["trends"]
        week = [w for w in trends if w["workers"] >= 2][-1]

        assert week["workers"] == 2
        assert week["online"] == 1, "only the promptly-sending worker is online"
        assert week["online_rate"] == 0.5

    def test_pass_rate_comes_from_the_works_spine(self, client, populated):
        now = timezone.now()
        for i, status in enumerate(("approved", "approved", "rejected")):
            PulseWork.objects.create(
                work_key=f"trend-{i}",
                opportunity_id=765,
                status=status,
                created_ts=now - timedelta(weeks=2),
            )
        trends = client.get(reverse("pulse:api_summary")).json()["trends"]
        week = [w for w in trends if w["works"] == 3]
        assert week and week[0]["approved"] == 2
        assert week[0]["pass_rate"] == pytest.approx(2 / 3)

    def test_the_partial_week_is_flagged(self, client, populated):
        # Four visits early this Monday, so they are in the current week's
        # bucket whatever time the suite runs (a visit dated a little ahead of
        # now still belongs to this week, which is not dropped as future).
        now = timezone.now()
        monday = (now - timedelta(days=now.weekday())).replace(hour=1, minute=0, second=0, microsecond=0)
        for i in range(4):
            self._mk(9500 + i, "worker-now", 1, at=monday + timedelta(minutes=10 * i))
        trends = client.get(reverse("pulse:api_summary")).json()["trends"]
        assert trends and trends[-1]["partial"] is True

    def test_future_dated_visits_do_not_stretch_the_axis(self, client, populated):
        """A wrong device clock produces visits dated months ahead (observed:
        October 2027). They must not become buckets -- each empty future week
        would stretch every trend chart's axis toward it."""
        ahead = timezone.now() + timedelta(weeks=60)
        for i in range(4):
            self._mk(9600 + i, "time-traveller", 1, at=ahead + timedelta(minutes=10 * i))
        trends = client.get(reverse("pulse:api_summary")).json()["trends"]
        horizon = timezone.now() + timedelta(days=7)
        assert all(w["t"] < horizon.timestamp() for w in trends)


@pytest.mark.django_db
class TestLifeReplayScope:
    """The sampled replay must honour EVERY scope axis.

    The strided ROW_NUMBER path restated only the program filter, so a
    single-opportunity life replay whose history exceeded the point budget
    would have sampled the whole estate's time range and painted other
    partners' lights over one engagement's minute.
    """

    def test_sampling_stays_inside_the_opportunity(self, client, populated):
        now = timezone.now()
        for i in range(30):
            for opp_id, base in ((765, 20000), (999, 30000)):
                PulseEvent.objects.create(
                    connect_visit_id=base + i,
                    opportunity_id=opp_id,
                    field_ts=now - timedelta(days=200 + i),
                    sync_ts=now - timedelta(days=200 + i),
                    status="approved",
                    service_slug="mbw",
                    worker_hash="w",
                )
        PulseOpportunity.objects.get_or_create(opportunity_id=999, defaults={"name": "Other"})

        d = client.get(
            reverse("pulse:api_replay"),
            {"from": 1, "to": int(now.timestamp()), "limit": 10, "opportunity": 765},
        ).json()

        assert d["sampled"] is True
        opp_i = d["fields"].index("opportunity_id")
        assert d["events"], "the scoped sample must not come back empty"
        assert {row[opp_i] for row in d["events"]} == {765}, "another opportunity's rows leaked into the sample"
