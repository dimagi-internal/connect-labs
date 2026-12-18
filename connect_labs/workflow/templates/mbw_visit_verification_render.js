function WorkflowUI({
  definition,
  instance,
  workers,
  pipelines,
  links,
  actions,
  onUpdateState,
}) {
  // Production-only (opp 765's own ccc-mbw-production domain). The
  // verification block was piloted on a separate test domain while
  // production didn't have it yet; production has carried real verification
  // data for a while now, so the test-domain pipelines were retired
  // (2026-10-14) -- they were half of this template's pipeline count and a
  // meaningful share of what this dashboard streams on every load, for a
  // domain nobody reads anymore.
  //
  // The "ANC Visit" (etc.) xmlns match pulls every submission of that form
  // ever made, from any build of the production app -- CommCare's Form API
  // has no way to filter by build/version, and xmlns is stable across a
  // form's whole edit history. That's WHY hasVerificationData() below can't
  // rely on anything visit-level to mean "is this a verification-program
  // visit" -- see its own comment for the mother-eligibility gate that
  // replaces that inference. The visit pipelines DO carry a 90-day
  // form_lookback_days cutoff (see mbw_visit_verification.py,
  // PROD_LOOKBACK_DAYS) to bound how much history each load re-downloads.

  // --- Eligible-FLW set (commcare-user cases, visit_verification='yes') ---
  // entity_name is the built-in row field cchq_cases populates from each
  // case's case_name, which for commcare-user cases is the FLW's username.
  var eligibleRows =
    (pipelines &&
      pipelines.eligible_flws_prod &&
      pipelines.eligible_flws_prod.rows) ||
    [];
  var eligibleUsernames = React.useMemo(
    function () {
      var set = {};
      eligibleRows.forEach(function (row) {
        if (row.visit_verification === 'yes' && row.entity_name) {
          set[row.entity_name] = true;
        }
      });
      return set;
    },
    [eligibleRows],
  );

  // --- Exclude-registration-visit set (mother cases, conduct_visit_now) --
  // Some mothers' very first visit is conducted immediately at registration
  // -- the registration form's own conduct_visit_now question records this.
  // entity_id is the built-in row field cchq_cases populates with the
  // case's own @case_id, which for a mother case is exactly mother_case_id
  // on visit rows -- the join key. Default-on dashboard-wide toggle (not a
  // per-tab filter) excludes that first visit from every tab, since it's
  // effectively a duplicate of the registration event rather than a
  // separate follow-up visit.
  var registrationRows =
    (pipelines &&
      pipelines.mother_registration_prod &&
      pipelines.mother_registration_prod.rows) ||
    [];
  var conductedAtRegistration = React.useMemo(
    function () {
      var set = {};
      registrationRows.forEach(function (row) {
        if (row.conduct_visit_now === 'yes' && row.entity_id) {
          set[row.entity_id] = true;
        }
      });
      return set;
    },
    [registrationRows],
  );

  // Mother-level verification-program eligibility (hasVerificationData()'s
  // gate below) -- mother_reg_for_visit_verification is set once at
  // registration when a mother is randomized into the verification cohort,
  // the SAME mother-level condition CommCare's own verification_properties
  // form group checks (alongside the FLW's own eligibility, already covered
  // by eligibleUsernames above) before it will compute a visit's
  // visit_verification_outcome at all. A mother registered before the
  // feature existed, or not selected into the sample, never gets this set
  // to 'yes' -- a direct, principled replacement for inferring "is this
  // visit UAT-period" from a visit-level field's mere presence.
  var motherEligibleForVerification = React.useMemo(
    function () {
      var set = {};
      registrationRows.forEach(function (row) {
        if (row.mother_reg_for_visit_verification === 'yes' && row.entity_id) {
          set[row.entity_id] = true;
        }
      });
      return set;
    },
    [registrationRows],
  );

  // Registration GPS point per mother (GPS Map tab) -- home_gps and
  // health_facility_gps are siblings on the Register Mother form's GPS
  // block: CommCare only populates home_gps when registration happened at
  // the mother's home, and only populates health_facility_gps when it
  // happened at a health facility (mutually exclusive `relevant`
  // conditions, confirmed via commcare_hq_mcp) -- a mother only ever has
  // ONE of the two. Falling back to whichever is populated means a
  // facility-registered mother still gets a registration point (and
  // therefore lines to her visits) instead of none at all, which is what
  // this dashboard did before health_facility_gps was added here. A mother
  // registered at "others" has neither field populated -- a genuine data
  // gap (no GPS was ever captured for her registration), not something
  // resolvable client-side. Same lookup table as conductedAtRegistration
  // (entity_id === mother_case_id), kept separate since the two features
  // (exclude-visit toggle vs. map) don't share a consumer.
  var motherRegistrationGps = React.useMemo(
    function () {
      var map = {};
      registrationRows.forEach(function (row) {
        var gps = row.home_gps || row.health_facility_gps;
        if (gps && row.entity_id) {
          map[row.entity_id] = gps;
        }
      });
      return map;
    },
    [registrationRows],
  );

  // Registration timestamp per mother (GPS Map tab tooltip) --
  // registration_datetime is the mother case's own date_opened (a built-in
  // CommCare Case API v2 attribute, not a custom property), shown next to
  // the registration GPS point the same way a visit's own datetime is shown
  // next to it.
  var motherRegistrationDatetime = React.useMemo(
    function () {
      var map = {};
      registrationRows.forEach(function (row) {
        if (row.registration_datetime && row.entity_id) {
          map[row.entity_id] = row.registration_datetime;
        }
      });
      return map;
    },
    [registrationRows],
  );

  // Registration location type per mother (GPS Map tab tooltip) --
  // registration_location_type is the Register Mother form's own "Where is
  // the registration being conducted?" answer, saved as the same-named case
  // property. Kept as its own map/label function rather than reusing
  // locationTypeLabel() below -- this question uses a DIFFERENT value
  // vocabulary ('home'/'health_facility'/'others') than a visit's own
  // where_is_the_visit_being_conducted ('mothers_home'/'health_facility'/'other').
  var motherRegistrationLocationType = React.useMemo(
    function () {
      var map = {};
      registrationRows.forEach(function (row) {
        if (row.registration_location_type && row.entity_id) {
          map[row.entity_id] = row.registration_location_type;
        }
      });
      return map;
    },
    [registrationRows],
  );

  var _excludeRegistrationVisits = React.useState(true);
  var excludeRegistrationVisits = _excludeRegistrationVisits[0];
  var setExcludeRegistrationVisits = _excludeRegistrationVisits[1];

  // App version filter (all tabs). 'all' (default) / 'v1' / 'v2' / 'v3' -- see
  // verificationWorkflowVersion() below for which builds fall in each.
  var _appVersionFilter = React.useState('all');
  var appVersionFilter = _appVersionFilter[0];
  var setAppVersionFilter = _appVersionFilter[1];

  // UAT Comparison tab only -- default on ("filtered out"), since a visit
  // the FLW marked as not at the mother's home isn't comparable GPS
  // behavior (no fixed reference point to judge "did she travel far" or
  // "is this suspiciously close to her last stop"). Independent of the
  // GPS Map tab's own home-only toggle below -- each tab keeps its own.
  var _uatHomeOnlyFilter = React.useState(true);
  var uatHomeOnlyFilter = _uatHomeOnlyFilter[0];
  var setUatHomeOnlyFilter = _uatHomeOnlyFilter[1];

  // --- Per-mother expanding-window computations -------------------------
  // visit_number and prior_verification_pass_rate can't be expressed by the
  // pipeline engine's window_fields today (only lag_haversine is supported),
  // so they're computed here over the FULL (within the 90-day lookback)
  // visit set per mother -- the true 1st/2nd/3rd... sequence, independent of
  // which rows the verification-data filter below ends up keeping.
  //
  // Six pipelines -- one per visit-type form. cchq_forms fetches one
  // form_name at a time, unlike connect_csv, which merges across form types
  // automatically. Keep this list in sync with the aliases in
  // PIPELINE_SCHEMAS.
  var VISIT_PIPELINE_ALIASES = [
    'visits_prod_anc_visit',
    'visits_prod_post_delivery_visit',
    'visits_prod_1_week_visit',
    'visits_prod_1_month_visit',
    'visits_prod_3_month_visit',
    'visits_prod_6_month_visit',
  ];

  var allVisitRows = [];
  VISIT_PIPELINE_ALIASES.forEach(function (alias) {
    var rows = (pipelines && pipelines[alias] && pipelines[alias].rows) || [];
    allVisitRows = allVisitRows.concat(rows);
  });

  // Whether a visit counts as part of the verification program at all (vs.
  // a pre-cohort submission from a mother who predates the feature, or was
  // never randomized into it). The single gate this whole dashboard uses to
  // mean "is this a UAT-period visit" -- extracted as a named function since
  // the UAT Comparison tab also needs it (to split a FLW's full history into
  // UAT vs. pre-UAT), not just the displayRows filter below.
  //
  // Gates on motherEligibleForVerification -- the mother-level half of the
  // SAME eligibility condition CommCare's own verification_properties form
  // group checks before it will compute visit_verification_outcome at all
  // (the other half, FLW eligibility, is eligibleUsernames above; CommCare
  // ANDs the two as independent conditions, so neither replaces the other).
  // Two earlier, weaker proxies for this were tried and retired: the visit's
  // own where_is_the_visit_being_conducted field's mere presence (a form
  // from a build before the feature shipped could still coincidentally
  // produce a non-blank value there) and a hardcoded production app-build
  // floor (an approximation of "was this submitted after the feature
  // shipped" built on a GUESS at the build number, where the mother's own
  // eligibility flag is the actual, CommCare-maintained signal for exactly
  // that). mother_reg_for_visit_verification is set once at registration,
  // so a mother registered before the feature existed -- which is also the
  // population that would have had pre-block visit forms -- never gets it
  // set to 'yes', without needing a visit-level or build-level proxy at all.
  function hasVerificationData(row) {
    return !!motherEligibleForVerification[row.mother_case_id];
  }

  // Which verification workflow a visit's app build carries. V1 = builds
  // 26-27 (GPS, QR code, mother questions, ANC card + birth certificate
  // photos). V2 = build 30 onward (one documents_verification photo block
  // replaces the ANC card / birth certificate photos; adds the
  // hide_verification rule). V3 = build 31 onward (MBW Deliver (September
  // Cohort) version 31, released 18 Nov 2026, "releasing v3 visit
  // verification"). Builds before 26 have no verification blocks.
  var V2_MIN_APP_BUILD = 30;
  var V3_MIN_APP_BUILD = 31;
  // V4: build 32 onward (live; confirmed 12 Dec 2026).
  var V4_MIN_APP_BUILD = 32;
  function verificationWorkflowVersion(row) {
    var build = Number(row.app_build_version);
    if (!build) return null;
    if (build >= V4_MIN_APP_BUILD) return 'v4';
    if (build >= V3_MIN_APP_BUILD) return 'v3';
    return build >= V2_MIN_APP_BUILD ? 'v2' : 'v1';
  }

  // True when the App version filter hides this visit. Only verification
  // (UAT) visits are filtered -- pre-UAT history on the UAT Comparison tab
  // has no verification workflow version and stays as the baseline.
  function excludedByAppVersion(row) {
    return (
      appVersionFilter !== 'all' &&
      hasVerificationData(row) &&
      verificationWorkflowVersion(row) !== appVersionFilter
    );
  }

  // --- Photo audit results (Labs photo audits of each visit's photos) ----
  // pipelines.photo_audits_prod has one row per audited visit with the HUMAN
  // reviewers' counts; xform_id is the CommCare form id, matched to a visit
  // row's form_instance_id. A decided audit replaces the form's own
  // "Pending Audit" photo outcome (see applyPhotoAudit).
  var photoAuditRows =
    (pipelines &&
      pipelines.photo_audits_prod &&
      pipelines.photo_audits_prod.rows) ||
    [];
  // Some audits (e.g. 31708, made outside this dashboard) store no xform_id,
  // only the Connect visit id (row id). Fall back to the visit -> form id
  // lookup from pipelines.pay_status_by_visit so their verdicts still match.
  var xformByVisitRows =
    (pipelines &&
      pipelines.pay_status_by_visit &&
      pipelines.pay_status_by_visit.rows) ||
    [];
  var xformByVisit = React.useMemo(
    function () {
      var m = {};
      xformByVisitRows.forEach(function (r) {
        if (r.id != null && r.xform_id) m[String(r.id)] = r.xform_id;
      });
      return m;
    },
    [xformByVisitRows],
  );
  function auditXform(r) {
    return (
      (r && (r.xform_id || (r.id != null && xformByVisit[String(r.id)]))) ||
      null
    );
  }
  var photoAuditByForm = React.useMemo(
    function () {
      var map = {};
      photoAuditRows.forEach(function (r) {
        var x = auditXform(r);
        if (x) map[x] = r.xform_id ? r : Object.assign({}, r, { xform_id: x });
      });
      return map;
    },
    [photoAuditRows, xformByVisit],
  );

  function photoAuditVerdict(a) {
    if (!a) return null;
    if ((a.n_fail || 0) + (a.n_duplicate_fake || 0) > 0) return 'Fail';
    if ((a.n_pending || 0) === 0 && (a.n_pass || 0) > 0) return 'Pass';
    return null;
  }

  function photoAuditSummary(a) {
    var parts = [];
    if (a.n_fail) parts.push(a.n_fail + ' failed');
    if (a.n_duplicate_fake) parts.push(a.n_duplicate_fake + ' duplicate/fake');
    if (a.n_pass) parts.push(a.n_pass + ' passed');
    if (a.n_pending) parts.push(a.n_pending + ' not yet reviewed');
    return parts.join(', ');
  }

  // Overlay the audit result on a visit row: the document photo outcome
  // becomes the reviewers' Pass/Fail. The Final verification outcome only
  // changes when the form itself left it at Pending Audit -- the form gives
  // Pass whenever GPS matched, whatever the photo, so a GPS pass is never
  // overturned by a photo audit. On a Pending Audit visit the photo is the
  // fallback for GPS: a failed photo makes it Fail, a passed photo makes it
  // Pass (a failed GPS check does not hold it back -- the app only reaches
  // Pending Audit when GPS did not match).
  function applyPhotoAudit(row) {
    var a = photoAuditByForm[row.form_instance_id];
    if (!a) return row;
    var out = Object.assign({}, row, {
      photo_audit_summary: photoAuditSummary(a),
    });
    var verdict = photoAuditVerdict(a);
    if (!verdict) return out;
    out.photo_audit_verdict = verdict;
    out.document_photo_outcome = verdict;
    if (row.visit_verification_outcome !== 'Pending Audit') return out;
    out.visit_verification_outcome = verdict;
    return out;
  }

  var enrichedRows = React.useMemo(
    function () {
      // Grouped by mother_case_id -- visit_number, the prior-pass-rate, and
      // the revisit distance are all per MOTHER (how many times has this
      // mother been visited, what was her prior verification track record,
      // how far was this visit from her previous one), not per FLW. The
      // chain spans her WHOLE LOADED history (pre-UAT and UAT together,
      // every visit-type form, within the 90-day pipeline lookback -- see
      // mbw_visit_verification.py's PROD_LOOKBACK_DAYS) -- "her previous
      // visit" means exactly that within what's loaded, regardless of which
      // app version captured it, so the UAT Comparison tab's
      // revisit-distance metrics are never computed across a chain that's
      // artificially cut at the UAT boundary. A mother whose visits span
      // more than 90 days will have an incomplete chain -- her oldest
      // visits (and any pre-UAT baseline before the cutoff) are simply not
      // fetched at all.
      var byMother = {};
      allVisitRows.forEach(function (row) {
        var key = row.mother_case_id || '';
        if (!byMother[key]) byMother[key] = [];
        byMother[key].push(applyPhotoAudit(row));
      });

      var result = [];
      Object.keys(byMother).forEach(function (key) {
        var group = byMother[key].slice().sort(function (a, b) {
          return (a.visit_datetime || a.visit_date || '').localeCompare(
            b.visit_datetime || b.visit_date || '',
          );
        });

        var passCount = 0;
        var failCount = 0;
        // Chain starts at her REGISTRATION point, not null -- so her first
        // visit's distance is measured from registration (the Revisit Dist
        // metric on the UAT Comparison tab treats registration as a real
        // chain point: "2+ GPS points, registration counts"), rather than
        // always being null the way a visit-only chain's first entry was.
        var prevPoint = parseGpsLatLon(motherRegistrationGps[key]);
        group.forEach(function (row, idx) {
          var denom = passCount + failCount;
          var priorPassRate =
            denom > 0
              ? Math.round((passCount / denom) * 100) + '% (' + denom + ')'
              : 'N/A (0)';

          // meta_location (CommCare's own per-submission GPS stamp) rather
          // than gps_normalized_location, since the latter is part of the
          // verification block and blank pre-UAT -- see meta_location's
          // definition comment in the Python template.
          var point = parseGpsLatLon(row.meta_location);
          var distanceFromPrevVisitM =
            point && prevPoint
              ? haversineMeters(
                  prevPoint.lat,
                  prevPoint.lon,
                  point.lat,
                  point.lon,
                )
              : null;

          result.push(
            Object.assign({}, row, {
              visit_number: idx + 1,
              prior_verification_pass_rate: priorPassRate,
              distance_from_prev_visit_m: distanceFromPrevVisitM,
            }),
          );

          if (row.visit_verification_outcome === 'Pass') passCount += 1;
          else if (row.visit_verification_outcome === 'Fail') failCount += 1;
          if (point) prevPoint = point;
        });
      });
      return result;
    },
    [allVisitRows, motherRegistrationGps, photoAuditByForm],
  );

  // --- Row filter: eligible FLW + verification block present + optional --
  // registration-visit exclusion
  var displayRows = React.useMemo(
    function () {
      return enrichedRows.filter(function (row) {
        if (!hasVerificationData(row) || !eligibleUsernames[row.username])
          return false;
        if (excludedByAppVersion(row)) return false;
        if (
          excludeRegistrationVisits &&
          ((row.visit_number === 1 &&
            conductedAtRegistration[row.mother_case_id]) ||
            linkedToRegistration(row))
        ) {
          return false;
        }
        return true;
      });
    },
    [
      enrichedRows,
      eligibleUsernames,
      excludeRegistrationVisits,
      conductedAtRegistration,
      appVersionFilter,
    ],
  );

  // --- Verification cohort per FLW (V1 / V2 / V3 / V4) -------------------
  // When the FLW joined verification = the workflow version of their
  // EARLIEST verification visit loaded (any app version, ignoring the App
  // version filter). The visit pipelines only cover the last 90 days, so an
  // FLW whose V1 visits have all dropped out of that window reads as V2.
  var flwCohortInfo = React.useMemo(
    function () {
      var by = {};
      enrichedRows.forEach(function (row) {
        if (!hasVerificationData(row) || !eligibleUsernames[row.username])
          return;
        var v = verificationWorkflowVersion(row);
        if (!v) return;
        var d = String(row.visit_datetime || row.visit_date || '').slice(0, 10);
        var e = by[row.username];
        if (!e || v < e.cohort) by[row.username] = { cohort: v, first: d };
        else if (v === e.cohort && d && (!e.first || d < e.first)) e.first = d;
      });
      return by;
    },
    [enrichedRows, eligibleUsernames, motherEligibleForVerification],
  );
  function flwCohort(username) {
    var e = flwCohortInfo[username];
    return e ? e.cohort.toUpperCase() : '--';
  }

  // --- Minimum visits per FLW (FLW tables and charts) ---------------------
  // FLWs with very few visits otherwise top every "worst" list. Counts are
  // of the visits in the current filters (displayRows).
  var _minVisits = React.useState(5);
  var minVisits = _minVisits[0];
  var setMinVisits = _minVisits[1];
  var flwVisitCounts = React.useMemo(
    function () {
      var c = {};
      displayRows.forEach(function (row) {
        if (row.username) c[row.username] = (c[row.username] || 0) + 1;
      });
      return c;
    },
    [displayRows],
  );
  function meetsMinVisits(username) {
    return !minVisits || (flwVisitCounts[username] || 0) >= minVisits;
  }

  // --- Per-row outcome helpers -------------------------------------------
  // The ANC form's own form-linking rule: an ANC visit submitted the same
  // day as registration (reg_date_equal_to_anc_date = '1') skips the whole
  // verification block in the app, so no visit_verification_outcome is
  // recorded. That happens even when conduct_visit_now wasn't answered
  // 'yes' at registration, so it's checked separately from
  // conductedAtRegistration.
  function linkedToRegistration(row) {
    return (
      row.reg_date_equal_to_anc_date === '1' && !row.visit_verification_outcome
    );
  }

  function blankOrNA(value) {
    return value === null || value === undefined || value === '' ? 'NA' : value;
  }

  // visit_datetime is form.meta.timeEnd, an ISO string (e.g.
  // "2026-09-11T14:32:07.123000Z") -- slice rather than parse as a Date to
  // avoid any local-timezone shift, since the raw value is already in
  // whatever timezone the form was submitted in.
  function formatVisitDateTime(iso) {
    if (!iso || typeof iso !== 'string' || iso.length < 19) return 'NA';
    return iso.slice(0, 10) + ' ' + iso.slice(11, 19);
  }

  function gpsOutcome(row) {
    var locType = row.where_is_the_visit_being_conducted;
    // A blank locType means this specific form submission structurally
    // lacks the verification block (e.g. an eligible mother's FLW happened
    // to be on a stale, unsynced app build for this one visit) -- nothing
    // to evaluate, not an anomaly. Without this check, a blank locType fell
    // through to the catch-all ERROR branch below, which is reserved for a
    // genuine inconsistency (fields present but not in an expected shape),
    // not a structurally-absent block -- the original "GPS outcomes showing
    // as ERROR" report.
    if (!locType) return 'NA';
    // The app skipped verification on purpose: a first visit linked to
    // registration (see linkedToRegistration), or build 30+'s
    // hide_verification switch. Nothing to evaluate, not an anomaly.
    if (linkedToRegistration(row) || row.hide_verification === '1') return 'NA';
    // 'other' (neither the mother's home nor a health facility) has no
    // applicable prior-GPS field at all -- GPS verification doesn't apply
    // there, same as a missing prior GPS at home/health-facility.
    if (locType === 'other') return 'NA';

    var hasPrevGps =
      locType === 'mothers_home'
        ? row.visit_location_has_prev_home_gps
        : locType === 'health_facility'
          ? row.visit_location_has_prev_health_facility_gps
          : null;

    if (hasPrevGps === 'no') return 'NA';
    // Build 30+ answers 'unverifiable' when the mother has no usable
    // registration point to compare with -- nothing to evaluate.
    if (row.gps_visit_verification_matches === 'unverifiable') return 'NA';
    if (row.gps_visit_verification_matches === 'no') return 'Fail';
    if (row.gps_visit_verification_matches === 'yes') return 'Pass';
    return 'ERROR';
  }

  // Same location-based field pick as gpsOutcome() -- the distance actually
  // measured depends on whether the visit was at the mother's home or a
  // health facility, never both.
  function gpsDistanceMeters(row) {
    var locType = row.where_is_the_visit_being_conducted;
    var d =
      locType === 'mothers_home'
        ? row.gps_distance_from_home_meters
        : locType === 'health_facility'
          ? row.gps_distance_from_health_facility_meters
          : null;
    return typeof d === 'number' && !isNaN(d) ? Math.round(d) : 'NA';
  }

  function qrOutcome(row) {
    if (row.qr_code_visit_verification) return row.qr_code_visit_verification;
    // Confirmed by scanning real submissions: whenever the mother didn't
    // have her QR code photo available at the visit, qr_code_visit_verification
    // is always blank -- that's "not applicable this visit", not "NA" (which
    // otherwise reads as "no data for this row").
    if (row.mother_has_qr_code_available === 'no') return 'Not available';
    return 'NA';
  }

  function signatureOutcome(row) {
    return blankOrNA(row.mother_initial_visit_verification);
  }

  function motherQuestionsOutcome(row) {
    if (row.show_mother_questions === '0') return 'NA';
    if (row.show_mother_questions === '1')
      return blankOrNA(row.mother_questions_visit_verification);
    return 'NA';
  }

  // Build 30+ asks for one document photo per visit (ANC card,
  // immunization card, other...) in form.documents_verification; earlier
  // builds had separate ANC card / birth certificate captures. The
  // pipeline's document_photo_outcome reads whichever is present.
  function documentPhotoOutcome(row) {
    return blankOrNA(row.document_photo_outcome);
  }

  function documentUploaded(row) {
    if (row.document_provided === 'yes') return 'Yes';
    if (row.document_provided === 'no') return 'No';
    return 'NA';
  }

  var DOCUMENT_TYPE_LABELS = {
    anc_card: 'ANC card',
    immunization_card: 'Immunization card',
    birth_certificate: 'Birth certificate',
  };

  function documentType(row) {
    var sel = row.document_selection;
    if (!sel) return 'NA';
    if (sel === 'other_document_specify')
      return row.document_other_specify
        ? 'Other: ' + row.document_other_specify
        : 'Other';
    return DOCUMENT_TYPE_LABELS[sel] || sel;
  }

  // Human-readable version of where_is_the_visit_being_conducted, for the
  // GPS Map tab's visit tooltip -- the Table tab shows this field's raw
  // CommCare value ('mothers_home' etc.) directly, but a hover tooltip
  // reads better in plain words.
  function locationTypeLabel(value) {
    if (value === 'mothers_home') return 'Home';
    if (value === 'health_facility') return 'Health facility';
    if (value === 'other') return 'Other';
    return 'Unknown';
  }

  // Same idea as locationTypeLabel() above, for the Register Mother form's
  // own "Where is the registration being conducted?" answer -- a DIFFERENT
  // value vocabulary ('home'/'health_facility'/'others') than a visit's
  // where_is_the_visit_being_conducted ('mothers_home'/'health_facility'/'other'),
  // confirmed via commcare_hq_mcp, so this is deliberately a separate
  // function rather than a shared one with a combined value set.
  function registrationLocationTypeLabel(value) {
    if (value === 'home') return 'Home';
    if (value === 'health_facility') return 'Health facility';
    if (value === 'others') return 'Other';
    return 'Unknown';
  }

  // Human-readable version of home_gps_mismatch_reason's 4 option values,
  // for the Table tab column and the Failed Verification Analysis tab's
  // breakdown chart.
  function gpsMismatchReasonLabel(value) {
    if (value === 'previously_saved_location_was_incorrect')
      return 'Previously saved location was incorrect';
    if (value === 'mother_has_moved_to_a_new_home')
      return 'Mother has moved to a new home';
    if (value === 'app_or_gps_issue') return 'App or GPS issue';
    if (value === 'other_specify') return 'Other (specify)';
    if (value === 'the_mother_lives_next_to_my_home')
      return 'Mother lives next to my home';
    if (value === 'my_saved_home_location_is_not_correct')
      return 'My saved home location is not correct';
    if (value === 'the_mother_came_to_my_home_for_visit')
      return 'Mother came to my home for the visit';
    // Any other raw option value: underscores to spaces, first letter capital.
    var s = String(value || '')
      .replace(/_/g, ' ')
      .trim();
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : value;
  }

  // The FLW's reason for a failed home GPS check, from whichever question
  // the build asked: V1 builds ask one question; V2 asks one when the visit
  // was far from the mother's home and another when it was near the FLW's
  // own home.
  function gpsReasonValue(row) {
    return (
      row.home_gps_mismatch_reason ||
      row.gps_far_reason ||
      row.gps_near_reason ||
      ''
    );
  }

  // True when the FLW reported an app or GPS issue on this visit.
  function reportedAppGpsIssue(row) {
    return (
      row.reported_app_gps_issue === '1' ||
      row.gps_far_reason === 'app_or_gps_issue' ||
      row.home_gps_mismatch_reason === 'app_or_gps_issue'
    );
  }

  // Why a failed GPS check failed (V2 builds): the mother's home was not
  // within 200m, the visit was within 20m of the FLW's own home, or both.
  var GPS_FAIL_KINDS = [
    {
      key: 'far_mother_home',
      label: 'Mother home not within 200m',
      color: '#ef4444',
    },
    { key: 'near_flw_home', label: 'Within 20m of FLW home', color: '#8b5cf6' },
    { key: 'both', label: 'Both', color: '#f59e0b' },
    {
      key: 'other',
      label: 'Not classified (older app or health facility)',
      color: '#9ca3af',
    },
  ];
  function gpsFailKind(row) {
    var far = row.home_gps_within_range === 'no';
    var near = row.flw_home_gps_within_range === 'yes';
    if (row.home_gps_within_range || row.gps_fail_category) {
      if (far && near) return 'both';
      if (near) return 'near_flw_home';
      if (far) return 'far_mother_home';
      if (row.gps_fail_category === 'far from mother home')
        return 'far_mother_home';
      if (row.gps_fail_category === 'near flw home') return 'near_flw_home';
    }
    return 'other';
  }

  // toLocaleString adds thousands separators (e.g. "1,234 m") -- these are
  // raw GPS distances in meters and can run into the thousands. Shared by
  // the UAT Comparison table and the Per-FLW Method Pass Rates table below
  // it (both show the same underlying uatComparisonStats numbers).
  function fmtNum(v) {
    return Math.round(v).toLocaleString();
  }
  function fmtM(v) {
    return v === null || v === undefined ? 'N/A' : fmtNum(v) + ' m';
  }

  // Shades + arrows a UAT value against BOTH pre-UAT baselines -- only when
  // they AGREE on direction (both say "UAT is below" or both say "UAT is
  // above"), so a single noisy baseline can't manufacture a misleading
  // signal on its own. `lowerIsGood` flips which color goes with which
  // direction per metric: for Revisit Dist, UAT below both baselines is the
  // flagged (green) case; for Metres/Visit, UAT above both is.
  function uatVerdict(uatValue, matched, random, lowerIsGood) {
    if (uatValue === null || matched === null || random === null) {
      return { arrow: null, className: '' };
    }
    var belowBoth = uatValue < matched && uatValue < random;
    var aboveBoth = uatValue > matched && uatValue > random;
    if (belowBoth) {
      return lowerIsGood
        ? { arrow: '↓', className: 'bg-green-100 text-green-800' }
        : { arrow: '↓', className: 'bg-red-100 text-red-800' };
    }
    if (aboveBoth) {
      return lowerIsGood
        ? { arrow: '↑', className: 'bg-red-100 text-red-800' }
        : { arrow: '↑', className: 'bg-green-100 text-green-800' };
    }
    return { arrow: null, className: '' };
  }

  // Shared list of the 5 per-method outcomes -- drives both the "Final
  // verification method(s)" column and the summary chart, so they can never
  // drift apart on what counts as a method.
  var METHODS = [
    { label: 'GPS', getOutcome: gpsOutcome },
    { label: 'QR', getOutcome: qrOutcome },
    { label: 'Signature', getOutcome: signatureOutcome },
    { label: 'Mother Questions', getOutcome: motherQuestionsOutcome },
    { label: 'Document Photo', getOutcome: documentPhotoOutcome },
  ];

  // 'Attempted' = the FLW provided information for that method AND it
  // produced an outcome of Pass, Fail, or Pending Audit -- NA/Not
  // available/ERROR/blank all mean the method wasn't meaningfully attempted.
  function wasAttempted(value) {
    return (
      value === 'Pass' ||
      value === 'Fail' ||
      (typeof value === 'string' && value.indexOf('Pending') !== -1)
    );
  }

  function finalVerificationMethods(row) {
    var methods = [];
    METHODS.forEach(function (m) {
      if (wasAttempted(m.getOutcome(row))) methods.push(m.label);
    });
    return methods.length > 0 ? methods.join(', ') : 'NA';
  }

  // --- Cell coloring: NA grey, Pass green, Fail red, Pending* yellow -----
  function outcomeColorClass(value) {
    if (value === 'Pass') return 'bg-green-100 text-green-800';
    if (value === 'Fail') return 'bg-red-100 text-red-800';
    if (value === 'NA' || value === 'Not available')
      return 'bg-gray-100 text-gray-600';
    if (typeof value === 'string' && value.indexOf('Pending') !== -1)
      return 'bg-yellow-100 text-yellow-800';
    if (value === 'ERROR') return 'bg-orange-100 text-orange-800';
    return '';
  }

  var OUTCOME_COLUMN_KEYS = {
    gps_outcome: true,
    qr_outcome: true,
    signature_outcome: true,
    mother_questions_outcome: true,
    document_photo_outcome: true,
    visit_verification_outcome: true,
  };

  var columns = [
    { key: 'username', label: 'FLW ID' },
    { key: 'mother_case_id', label: 'Mother ID' },
    { key: 'form_instance_id', label: 'Visit ID' },
    { key: 'visit_datetime', label: 'Visit date' },
    { key: 'form_name', label: 'Visit type' },
    { key: 'app_build_version', label: 'App build' },
    { key: 'visit_number', label: 'Visit #' },
    { key: 'where_is_the_visit_being_conducted', label: 'GPS location' },
    { key: 'gps_outcome', label: 'GPS outcome' },
    { key: 'gps_distance_meters', label: 'Distance from mother home (m)' },
    {
      key: 'home_gps_mismatch_reason',
      label: 'GPS mismatch reason',
    },
    { key: 'qr_outcome', label: 'QR outcome' },
    { key: 'signature_outcome', label: 'Signature outcome' },
    { key: 'mother_questions_outcome', label: 'Mother questions outcome' },
    { key: 'document_photo_outcome', label: 'Document photo outcome' },
    { key: 'photo_audit_summary', label: 'Photo audit' },
    { key: 'document_uploaded', label: 'Document photo uploaded' },
    { key: 'document_type', label: 'Document type' },
    {
      key: 'final_verification_methods',
      label: 'Final verification method(s)',
    },
    { key: 'visit_verification_outcome', label: 'Final verification outcome' },
    {
      key: 'prior_verification_pass_rate',
      label: 'Previous verification pass rate',
    },
  ];

  function cellValue(row, key) {
    if (key === 'visit_datetime')
      return formatVisitDateTime(row.visit_datetime);
    if (key === 'gps_outcome') return gpsOutcome(row);
    if (key === 'gps_distance_meters') return gpsDistanceMeters(row);
    if (key === 'home_gps_mismatch_reason')
      return gpsReasonValue(row)
        ? gpsMismatchReasonLabel(gpsReasonValue(row))
        : 'NA';
    if (key === 'photo_audit_summary')
      return row.photo_audit_summary || 'Not audited';
    if (key === 'qr_outcome') return qrOutcome(row);
    if (key === 'signature_outcome') return signatureOutcome(row);
    if (key === 'mother_questions_outcome') return motherQuestionsOutcome(row);
    if (key === 'document_photo_outcome') return documentPhotoOutcome(row);
    if (key === 'document_uploaded') return documentUploaded(row);
    if (key === 'document_type') return documentType(row);
    if (key === 'final_verification_methods')
      return finalVerificationMethods(row);
    return row[key];
  }

  // --- Status + FLW filters --------------------------------------------
  // Status is table-only (Per FLW Verification View tab), narrowing the
  // table/CSV without touching displayRows itself. FLW is available
  // independently on all three data tabs (Verification Summary, Per FLW
  // Verification View, Failed Verification Analysis) -- each tab keeps its
  // own separate selection, so picking FLWs on one tab never silently
  // changes what another tab shows. The picker's list of names is the same
  // everywhere: every username in the eligibility-filtered set
  // (displayRows), independent of any filter.
  var STATUS_FILTER_OPTIONS = [
    { key: 'all', label: 'All' },
    { key: 'Pass', label: 'Passed' },
    { key: 'Pending Audit', label: 'Pending Audit' },
    { key: 'Fail', label: 'Failed' },
  ];
  var _statusFilter = React.useState('all');
  var statusFilter = _statusFilter[0];
  var setStatusFilter = _statusFilter[1];

  var _flwFilter = React.useState([]);
  var flwFilter = _flwFilter[0];
  var setFlwFilter = _flwFilter[1];
  var _flwSearch = React.useState('');
  var flwSearch = _flwSearch[0];
  var setFlwSearch = _flwSearch[1];
  var _flwDropdownOpen = React.useState(false);
  var flwDropdownOpen = _flwDropdownOpen[0];
  var setFlwDropdownOpen = _flwDropdownOpen[1];

  var _summaryFlwFilter = React.useState([]);
  var summaryFlwFilter = _summaryFlwFilter[0];
  var setSummaryFlwFilter = _summaryFlwFilter[1];
  var _summaryFlwSearch = React.useState('');
  var summaryFlwSearch = _summaryFlwSearch[0];
  var setSummaryFlwSearch = _summaryFlwSearch[1];
  var _summaryFlwDropdownOpen = React.useState(false);
  var summaryFlwDropdownOpen = _summaryFlwDropdownOpen[0];
  var setSummaryFlwDropdownOpen = _summaryFlwDropdownOpen[1];

  var _failedFlwFilter = React.useState([]);
  var failedFlwFilter = _failedFlwFilter[0];
  var setFailedFlwFilter = _failedFlwFilter[1];
  var _failedFlwSearch = React.useState('');
  var failedFlwSearch = _failedFlwSearch[0];
  var setFailedFlwSearch = _failedFlwSearch[1];
  var _failedFlwDropdownOpen = React.useState(false);
  var failedFlwDropdownOpen = _failedFlwDropdownOpen[0];
  var setFailedFlwDropdownOpen = _failedFlwDropdownOpen[1];

  var _gpsMapFlwFilter = React.useState([]);
  var gpsMapFlwFilter = _gpsMapFlwFilter[0];
  var setGpsMapFlwFilter = _gpsMapFlwFilter[1];
  var _gpsMapFlwSearch = React.useState('');
  var gpsMapFlwSearch = _gpsMapFlwSearch[0];
  var setGpsMapFlwSearch = _gpsMapFlwSearch[1];
  var _gpsMapFlwDropdownOpen = React.useState(false);
  var gpsMapFlwDropdownOpen = _gpsMapFlwDropdownOpen[0];
  var setGpsMapFlwDropdownOpen = _gpsMapFlwDropdownOpen[1];
  // Default off ("no filter") -- shows every visit location type (home,
  // health facility, other) on the map unless the user opts into hiding
  // the non-home ones.
  var _gpsMapHomeOnlyFilter = React.useState(false);
  var gpsMapHomeOnlyFilter = _gpsMapHomeOnlyFilter[0];
  var setGpsMapHomeOnlyFilter = _gpsMapHomeOnlyFilter[1];
  var _gpsMapHideCalibration = React.useState(false);
  var gpsMapHideCalibration = _gpsMapHideCalibration[0];
  var setGpsMapHideCalibration = _gpsMapHideCalibration[1];

  var allFlwUsernames = React.useMemo(
    function () {
      var set = {};
      displayRows.forEach(function (row) {
        if (row.username) set[row.username] = true;
      });
      return Object.keys(set).sort();
    },
    [displayRows],
  );

  // Shared toggle logic for a username multi-select array, parameterized by
  // which filter's setter to use -- keeps the three independent FLW filters
  // (table, summary, failed-analysis) from needing three near-identical
  // toggle functions.
  function toggleUsernameInFilter(setFilterFn, username) {
    setFilterFn(function (prev) {
      var idx = prev.indexOf(username);
      if (idx === -1) return prev.concat([username]);
      return prev.slice(0, idx).concat(prev.slice(idx + 1));
    });
  }
  function toggleFlwFilter(username) {
    toggleUsernameInFilter(setFlwFilter, username);
  }
  function toggleSummaryFlwFilter(username) {
    toggleUsernameInFilter(setSummaryFlwFilter, username);
  }
  function toggleFailedFlwFilter(username) {
    toggleUsernameInFilter(setFailedFlwFilter, username);
  }
  function toggleGpsMapFlwFilter(username) {
    toggleUsernameInFilter(setGpsMapFlwFilter, username);
  }

  var filteredTableRows = React.useMemo(
    function () {
      return displayRows.filter(function (row) {
        var statusOk =
          statusFilter === 'all' ||
          row.visit_verification_outcome === statusFilter;
        var flwOk =
          flwFilter.length === 0 || flwFilter.indexOf(row.username) !== -1;
        return statusOk && flwOk;
      });
    },
    [displayRows, statusFilter, flwFilter],
  );

  // Verification Summary tab's own FLW-filtered row set -- independent of
  // the table tab's filteredTableRows above.
  var summaryDisplayRows = React.useMemo(
    function () {
      if (summaryFlwFilter.length === 0) return displayRows;
      return displayRows.filter(function (row) {
        return summaryFlwFilter.indexOf(row.username) !== -1;
      });
    },
    [displayRows, summaryFlwFilter],
  );

  // Failed Verification Analysis tab's own FLW-filtered row set --
  // independent of the other two tabs' filters.
  var failedAnalysisDisplayRows = React.useMemo(
    function () {
      if (failedFlwFilter.length === 0) return displayRows;
      return displayRows.filter(function (row) {
        return failedFlwFilter.indexOf(row.username) !== -1;
      });
    },
    [displayRows, failedFlwFilter],
  );

  // Reusable FLW multi-select dropdown control (button + search + checkbox
  // list), parameterized by which filter's state to read/write. Returns
  // plain host-element JSX (div/button/input) rather than being invoked as
  // a JSX component -- it's called as a function at each use site, so React
  // reconciles by the underlying tag, not by which JS function produced it,
  // avoiding a remount (and lost search-input focus) on every keystroke.
  function renderFlwFilterDropdown(
    filter,
    setFilter,
    toggle,
    search,
    setSearch,
    open,
    setOpen,
  ) {
    return (
      <div style={{ position: 'relative' }}>
        <button
          onClick={function () {
            setOpen(!open);
          }}
          className="rounded border border-gray-300 bg-white px-3 py-1 text-sm font-medium text-gray-700 hover:bg-gray-50"
        >
          {filter.length === 0 ? 'All' : filter.length + ' selected'}
          {' ▾'}
        </button>
        {open && (
          <div
            style={{ position: 'fixed', inset: 0, zIndex: 40 }}
            onClick={function () {
              setOpen(false);
            }}
          ></div>
        )}
        {open && (
          <div
            style={{
              position: 'absolute',
              zIndex: 50,
              top: '100%',
              left: 0,
              marginTop: '4px',
              width: '260px',
            }}
            className="overflow-hidden rounded border border-gray-200 bg-white shadow-lg"
          >
            <div className="border-b border-gray-200 p-2">
              <input
                type="text"
                value={search}
                onChange={function (e) {
                  setSearch(e.target.value);
                }}
                placeholder="Search FLW ID..."
                className="w-full rounded border border-gray-300 px-2 py-1 text-sm"
              />
            </div>
            <div
              style={{ maxHeight: '220px', overflowY: 'auto' }}
              className="p-1"
            >
              {allFlwUsernames
                .filter(function (u) {
                  return u.toLowerCase().indexOf(search.toLowerCase()) !== -1;
                })
                .map(function (u) {
                  var checked = filter.indexOf(u) !== -1;
                  return (
                    <label
                      key={u}
                      className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-sm hover:bg-gray-50"
                    >
                      <input
                        type="checkbox"
                        checked={checked}
                        onChange={function () {
                          toggle(u);
                        }}
                      />
                      {u}
                    </label>
                  );
                })}
              {allFlwUsernames.length === 0 && (
                <div className="px-2 py-1 text-sm text-gray-400">No FLWs</div>
              )}
            </div>
            {filter.length > 0 && (
              <div className="border-t border-gray-200 p-2">
                <button
                  onClick={function () {
                    setFilter([]);
                  }}
                  className="text-xs text-blue-600 hover:underline"
                >
                  Clear selection
                </button>
              </div>
            )}
          </div>
        )}
      </div>
    );
  }

  // --- Sortable columns ---------------------------------------------------
  var _sort = React.useState({ key: null, dir: 'asc' });
  var sort = _sort[0];
  var setSort = _sort[1];

  function handleSortClick(key) {
    setSort(function (prev) {
      if (prev.key !== key) return { key: key, dir: 'asc' };
      return { key: key, dir: prev.dir === 'asc' ? 'desc' : 'asc' };
    });
  }

  var sortedRows = React.useMemo(
    function () {
      if (!sort.key) return filteredTableRows;
      var key = sort.key;
      var dir = sort.dir === 'asc' ? 1 : -1;
      return filteredTableRows.slice().sort(function (a, b) {
        var av = cellValue(a, key);
        var bv = cellValue(b, key);
        var an = typeof av === 'number' ? av : parseFloat(av);
        var bn = typeof bv === 'number' ? bv : parseFloat(bv);
        if (
          !isNaN(an) &&
          !isNaN(bn) &&
          av !== null &&
          bv !== null &&
          av !== '' &&
          bv !== ''
        ) {
          return (an - bn) * dir;
        }
        var as = av === null || av === undefined ? '' : String(av);
        var bs = bv === null || bv === undefined ? '' : String(bv);
        return as.localeCompare(bs) * dir;
      });
    },
    [filteredTableRows, sort],
  );

  // --- Summary metrics (over the displayed/filtered set) ------------------
  var summary = React.useMemo(
    function () {
      var total = summaryDisplayRows.length;
      var passCount = 0;
      var failCount = 0;
      var pendingCount = 0;
      // How many visits failed at least one individual method (GPS/QR/
      // Signature/Mother Questions/Document Photo), regardless of what the
      // visit's own Final verification outcome says -- the reconciling
      // number behind the "why don't the chart bars match this card"
      // question: Final verification outcome is a separately-recorded
      // field, not derived from these method checks, so a visit can fail
      // one or more methods while still being recorded Pass overall (a
      // reviewer override, or just not yet reconciled).
      var anyMethodFailCount = 0;
      var pendingPhotoNoAudit = 0;
      var pendingPhotoInAudit = 0;
      var pendingPhotoReviewed = 0;
      var pendingOther = 0;
      var pendingOtherBy = {};
      var pendingNoMethod = 0;
      summaryDisplayRows.forEach(function (row) {
        if (row.visit_verification_outcome === 'Pass') passCount += 1;
        else if (row.visit_verification_outcome === 'Fail') failCount += 1;
        else if (row.visit_verification_outcome === 'Pending Audit') {
          pendingCount += 1;
          // Why is it pending? Split the photo backlog from everything else.
          var pendingLabels = [];
          METHODS.forEach(function (m) {
            var v = m.getOutcome(row);
            if (typeof v === 'string' && v.indexOf('Pending') !== -1)
              pendingLabels.push(m.label);
          });
          // A visit with a document photo is waiting on the photo audit even
          // when the form's photo outcome field is not one the pipeline reads
          // (build 31+'s single document photo question), so count it by the
          // document itself, the same rule the Audit Queue uses.
          var photoPend =
            pendingLabels.indexOf('Document Photo') !== -1 ||
            row.document_provided === 'yes';
          var otherPend = pendingLabels.filter(function (l) {
            return l !== 'Document Photo';
          });
          if (photoPend) {
            var pa = photoAuditByForm[row.form_instance_id];
            if (pa && (Number(pa.n_pending) || 0) > 0) pendingPhotoInAudit += 1;
            else if (pa) pendingPhotoReviewed += 1;
            else pendingPhotoNoAudit += 1;
          }
          if (otherPend.length) {
            pendingOther += 1;
            otherPend.forEach(function (l) {
              pendingOtherBy[l] = (pendingOtherBy[l] || 0) + 1;
            });
          }
          if (!photoPend && !otherPend.length) pendingNoMethod += 1;
        }
        var failedAnyMethod = METHODS.some(function (m) {
          return m.getOutcome(row) === 'Fail';
        });
        if (failedAnyMethod) anyMethodFailCount += 1;
      });
      // verifiedTotal -- NOT the same denominator as `total` above. A visit
      // can have the verification block present (counted in `total`) but
      // still never get an overall Final verification outcome, because
      // CommCare's own verification_properties group (which computes
      // visit_verification_outcome) has ITS OWN separate `relevant`
      // condition -- mother_reg_for_visit_verification == 'yes' AND a
      // same-day registration/1-week-visit edge case is excluded -- on top
      // of (and independent from) where_is_the_visit_being_conducted's own
      // gate. Percentages below are of verifiedTotal (so they sum to 100%),
      // not of `total` -- using `total` here undercounts a real population
      // of "exempted" visits as if they were "Fail", which is wrong.
      var verifiedTotal = passCount + failCount + pendingCount;
      function pct(n) {
        return verifiedTotal > 0 ? Math.round((n / verifiedTotal) * 100) : 0;
      }
      return {
        total: total,
        verifiedTotal: verifiedTotal,
        passCount: passCount,
        failCount: failCount,
        pendingCount: pendingCount,
        passPct: pct(passCount),
        failPct: pct(failCount),
        pendingPct: pct(pendingCount),
        anyMethodFailCount: anyMethodFailCount,
        pendingPhotoNoAudit: pendingPhotoNoAudit,
        pendingPhotoInAudit: pendingPhotoInAudit,
        pendingPhotoReviewed: pendingPhotoReviewed,
        pendingPhoto:
          pendingPhotoNoAudit + pendingPhotoInAudit + pendingPhotoReviewed,
        pendingOther: pendingOther,
        pendingOtherBy: pendingOtherBy,
        pendingNoMethod: pendingNoMethod,
      };
    },
    [summaryDisplayRows, photoAuditByForm],
  );

  // --- Per-method Pass/Pending/Fail counts, for the summary chart --------
  var methodStats = React.useMemo(
    function () {
      return METHODS.map(function (m) {
        var pass = 0;
        var fail = 0;
        var pending = 0;
        // GPS-only: how often gpsOutcome() lands on 'NA' -- either the
        // visit was at 'other' (GPS verification doesn't apply) or there
        // was no previously-saved point for that location type to compare
        // against. Not tracked for the other 4 methods -- "no location to
        // match on" is a GPS-specific concept.
        var noMatch = 0;
        // QR-only: how often qrOutcome() lands on 'Not available' -- the
        // mother didn't have her QR code photo at this visit, so nothing
        // could be scanned. Distinct from a plain 'NA' (which would mean no
        // data at all) and not a Fail -- it genuinely couldn't be attempted.
        var notAvailable = 0;
        // Document Photo only: visits where no document was provided, so
        // there is no photo to check (otherwise missing from the bar).
        var noPhoto = 0;
        summaryDisplayRows.forEach(function (row) {
          var v = m.getOutcome(row);
          if (v === 'Pass') pass += 1;
          else if (v === 'Fail') fail += 1;
          else if (typeof v === 'string' && v.indexOf('Pending') !== -1)
            pending += 1;
          else if (m.label === 'GPS' && v === 'NA') noMatch += 1;
          else if (m.label === 'QR' && v === 'Not available') notAvailable += 1;
          else if (m.label === 'Document Photo') noPhoto += 1;
        });
        return {
          label: m.label,
          pass: pass,
          pending: pending,
          fail: fail,
          noMatch: noMatch,
          notAvailable: notAvailable,
          noPhoto: noPhoto,
        };
      });
    },
    [summaryDisplayRows],
  );

  // --- Visits over time, by Final verification outcome (Verification -----
  // Summary tab) -- same summaryDisplayRows population as the cards and the
  // per-method chart above (eligibility + exclude-registration-visits,
  // narrowed by this tab's own FLW filter). Bucketed by week (Monday-
  // aligned, UTC) rather than day -- daily bars over even a 90-day window
  // would be ~90 bars, too dense to read; weekly gives ~13 bars, enough to
  // see a trend.
  function weekStartLabel(isoDateStr) {
    var d = new Date(isoDateStr.slice(0, 10) + 'T00:00:00Z');
    var day = d.getUTCDay(); // 0=Sun..6=Sat
    var diffToMonday = day === 0 ? 6 : day - 1;
    d.setUTCDate(d.getUTCDate() - diffToMonday);
    return d.toISOString().slice(0, 10);
  }

  var visitsOverTimeStats = React.useMemo(
    function () {
      var byWeek = {};
      summaryDisplayRows.forEach(function (row) {
        if (!row.visit_datetime) return;
        var week = weekStartLabel(row.visit_datetime);
        if (!byWeek[week]) {
          byWeek[week] = { week: week, pass: 0, pending: 0, fail: 0 };
        }
        if (row.visit_verification_outcome === 'Pass') byWeek[week].pass += 1;
        else if (row.visit_verification_outcome === 'Fail')
          byWeek[week].fail += 1;
        else if (row.visit_verification_outcome === 'Pending Audit')
          byWeek[week].pending += 1;
      });
      return Object.keys(byWeek)
        .sort()
        .map(function (week) {
          return byWeek[week];
        });
    },
    [summaryDisplayRows],
  );

  // --- By-FLW failed-visit breakdown (Failed Verification Analysis tab) --
  // For every FLW with at least one failed visit (Final verification
  // outcome === 'Fail'), one bar segment per visit, colored/grouped by
  // that visit's exact "Final verification method(s)" combo string (the
  // same finalVerificationMethods() used in the table column) -- e.g. a
  // visit with both GPS and Mother Questions attempted is its own "GPS,
  // Mother Questions" category, not split across two separate segments.
  // Segments always sum to exactly the FLW's failedVisits count.
  var byFlwFailureStats = React.useMemo(
    function () {
      var byFlw = {};
      var totals = {};
      failedAnalysisDisplayRows.forEach(function (row) {
        var u = row.username || '(unknown)';
        totals[u] = (totals[u] || 0) + 1;
      });
      failedAnalysisDisplayRows.forEach(function (row) {
        if (row.visit_verification_outcome !== 'Fail') return;
        var key = row.username || '(unknown)';
        if (!meetsMinVisits(key)) return;
        if (!byFlw[key]) {
          byFlw[key] = {
            username: key,
            failedVisits: 0,
            totalVisits: totals[key] || 0,
            combos: {},
          };
        }
        byFlw[key].failedVisits += 1;
        var combo = finalVerificationMethods(row);
        byFlw[key].combos[combo] = (byFlw[key].combos[combo] || 0) + 1;
      });
      return Object.keys(byFlw)
        .map(function (k) {
          return byFlw[k];
        })
        .sort(function (a, b) {
          return b.failedVisits - a.failedVisits;
        });
    },
    [failedAnalysisDisplayRows, minVisits, flwVisitCounts],
  );

  // Every distinct combo string appearing across all FLWs' failed visits,
  // ordered by how many total visits carry it (most common first), so the
  // chart's stacked segments and legend stay in a stable, sensible order.
  // One Chart.js dataset per combo; each dataset is 0 for FLWs that don't
  // have that combo, which is how a stacked bar with a variable number of
  // categories works.
  var byFlwCombos = React.useMemo(
    function () {
      var totals = {};
      byFlwFailureStats.forEach(function (f) {
        Object.keys(f.combos).forEach(function (combo) {
          totals[combo] = (totals[combo] || 0) + f.combos[combo];
        });
      });
      return Object.keys(totals).sort(function (a, b) {
        return totals[b] - totals[a];
      });
    },
    [byFlwFailureStats],
  );

  // Stable color per combo, generated by index rather than hardcoded, so
  // any combination of the 6 methods gets a distinct color without a
  // lookup table that would need updating if new combos show up.
  function comboColor(i) {
    var hue = Math.round((i * 360) / 7) % 360;
    return 'hsl(' + hue + ', 65%, 55%)';
  }

  // --- GPS distance-vs-accuracy scatter (Failed Verification Analysis) ---
  // gps_distance_from_home_meters / gps_distance_from_health_facility_meters
  // are CommCare's own distance() XPath result (meters) between this
  // visit's captured GPS and the mother's registered home_gps /
  // health_facility_gps case property -- only populated when the visit was
  // at that location type AND a reference point existed there, i.e.
  // exactly "did a GPS check happen against a previous point". Accuracy
  // comes from gps_normalized_location, CommCare's raw geopoint string
  // ("lat lon altitude accuracy") for the SAME point the distance was
  // measured from -- parsed client-side since accuracy isn't exposed as
  // its own form field. The form's own pass/fail threshold on distance is
  // <= 200m (see gpsOutcome()/Definitions).
  function parseGpsAccuracyMeters(geopointStr) {
    if (!geopointStr || typeof geopointStr !== 'string') return null;
    var parts = geopointStr.trim().split(/\s+/);
    if (parts.length < 4) return null;
    var acc = parseFloat(parts[3]);
    return isNaN(acc) ? null : acc;
  }

  // Same raw geopoint string ("lat lon altitude accuracy"), indices 0/1 this
  // time -- used by the GPS Map tab to place markers.
  function parseGpsLatLon(geopointStr) {
    if (!geopointStr || typeof geopointStr !== 'string') return null;
    var parts = geopointStr.trim().split(/\s+/);
    if (parts.length < 2) return null;
    var lat = parseFloat(parts[0]);
    var lon = parseFloat(parts[1]);
    if (isNaN(lat) || isNaN(lon)) return null;
    return { lat: lat, lon: lon };
  }

  // Approximate a circle of a given radius (meters) around a lat/lon as a
  // closed GeoJSON polygon ring -- Mapbox GL's own 'circle' layer draws in
  // SCREEN pixels, not ground meters, so it can't represent "GPS accuracy
  // was N meters" at a fixed real-world size across zoom levels. A polygon
  // can, at the cost of being an approximation (flat-earth per-degree
  // conversion, fine at the accuracy radii -- tens of meters -- this
  // dashboard ever plots).
  function makeGeoCirclePolygon(lat, lon, radiusMeters, numPoints) {
    numPoints = numPoints || 48;
    var distanceX = radiusMeters / (111320 * Math.cos((lat * Math.PI) / 180));
    var distanceY = radiusMeters / 110540;
    var ring = [];
    for (var i = 0; i < numPoints; i++) {
      var theta = (i / numPoints) * (2 * Math.PI);
      ring.push([
        lon + distanceX * Math.cos(theta),
        lat + distanceY * Math.sin(theta),
      ]);
    }
    ring.push(ring[0]);
    return ring;
  }

  // Standard great-circle (haversine) distance in meters. Used for
  // enrichedRows' distance_from_prev_visit_m (UAT Comparison tab) -- same
  // underlying math as the pipeline engine's own lag_haversine window
  // function (used elsewhere, e.g. mbw_auditing_v5/v6), reimplemented
  // client-side here because that operation only chains WITHIN one
  // cchq_forms pipeline (one visit-type form), and this dashboard's 12
  // separate per-form pipelines need the chain to cross form-type
  // boundaries (a mother's "previous visit" can be a different visit type).
  function haversineMeters(lat1, lon1, lat2, lon2) {
    var R = 6371000;
    var toRad = Math.PI / 180;
    var dLat = (lat2 - lat1) * toRad;
    var dLon = (lon2 - lon1) * toRad;
    var a =
      Math.sin(dLat / 2) * Math.sin(dLat / 2) +
      Math.cos(lat1 * toRad) *
        Math.cos(lat2 * toRad) *
        Math.sin(dLon / 2) *
        Math.sin(dLon / 2);
    var c = 2 * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
    return R * c;
  }

  function buildGpsScatterPoints(rows, distanceKey) {
    var pass = [];
    var fail = [];
    rows.forEach(function (row) {
      var d = row[distanceKey];
      if (typeof d !== 'number' || isNaN(d)) return;
      var acc = parseGpsAccuracyMeters(row.gps_normalized_location);
      if (acc === null) return;
      // Color from the form's own gps_visit_verification_matches, not
      // re-derived from distance here, so this stays correct even if the
      // form's threshold logic ever changes. username rides along on the
      // point so the tooltip can show which FLW it belongs to.
      var point = { x: d, y: acc, username: row.username };
      if (row.gps_visit_verification_matches === 'yes') pass.push(point);
      else fail.push(point);
    });
    return { pass: pass, fail: fail };
  }

  var homeGpsScatter = React.useMemo(
    function () {
      return buildGpsScatterPoints(
        failedAnalysisDisplayRows,
        'gps_distance_from_home_meters',
      );
    },
    [failedAnalysisDisplayRows],
  );
  var facilityGpsScatter = React.useMemo(
    function () {
      return buildGpsScatterPoints(
        failedAnalysisDisplayRows,
        'gps_distance_from_health_facility_meters',
      );
    },
    [failedAnalysisDisplayRows],
  );

  // --- Final verification pass rate by GPS distance (Failed Verification --
  // Analysis) -- tests whether a visit far from the reference point is less
  // likely to pass OVERALL (visit_verification_outcome -- which can pass via
  // GPS, QR, signature, document photo, or mother questions), not just whether it
  // passes the GPS check itself. Bucketing by GPS outcome instead would be
  // circular: gps_visit_verification_matches is itself a hard <=200m
  // pass/>200m fail rule on this same distance, so plotting it against
  // distance would just redraw that threshold, not test anything.
  //
  // 200m-wide buckets out to 6000m (most visits with any failure are well
  // under this; a bucket's bar is only shown when it has at least one row,
  // so sparse far buckets don't inflate the x-axis with empty bars), then
  // one 6000-10000m bucket and one 10000m+ bucket -- the latter specifically
  // to isolate the ~55-66km outlier cluster from the single-digit-km
  // stragglers rather than lumping them together.
  //
  // 'Other location' and 'No prior GPS (first visit)' are appended as two
  // final categories, not distance buckets -- a visit with no distance to
  // measure at all (either the location type has no reference point
  // concept, or this IS the first visit to that location, so there's no
  // prior point to compare against). Same hasPrevGps/locType branching as
  // gpsOutcome(), just mapped to a bucket/category label instead of an
  // outcome.
  //
  // Pass rate is passCount / (passCount + failCount + pendingCount) per
  // bucket -- same verifiedTotal convention as summary.passPct, so a visit
  // whose Final verification outcome was never computed (see "Verification
  // Summary Tab" in Definitions) doesn't silently count as a fail here
  // either.
  var GPS_DISTANCE_BUCKET_WIDTH_M = 200;
  var GPS_DISTANCE_FAR_BUCKET_START_M = 6000;
  var GPS_DISTANCE_CATCHALL_START_M = 10000;

  function gpsDistanceBucketLabel(distanceM) {
    if (distanceM >= GPS_DISTANCE_CATCHALL_START_M) return '10,000m+';
    if (distanceM >= GPS_DISTANCE_FAR_BUCKET_START_M) return '6,000-10,000m';
    var lo =
      Math.floor(distanceM / GPS_DISTANCE_BUCKET_WIDTH_M) *
      GPS_DISTANCE_BUCKET_WIDTH_M;
    var hi = lo + GPS_DISTANCE_BUCKET_WIDTH_M;
    return lo + '-' + hi + 'm';
  }

  // Sort key so the fixed 200m buckets stay in numeric order and the two
  // wider tail buckets land after all of them, regardless of insertion
  // order (a Map preserves first-seen order, which depends on row order).
  function gpsDistanceBucketSortKey(label) {
    if (label === '10,000m+') return Infinity;
    if (label === '6,000-10,000m') return GPS_DISTANCE_FAR_BUCKET_START_M;
    return parseInt(label, 10);
  }

  var OTHER_LOCATION_CATEGORY = 'Other location';
  var NO_PRIOR_GPS_CATEGORY = 'No prior GPS (first visit)';

  var gpsDistancePassRateStats = React.useMemo(
    function () {
      var byCategory = {};
      function tally(category, row) {
        if (!byCategory[category]) {
          byCategory[category] = {
            category: category,
            pass: 0,
            fail: 0,
            pending: 0,
          };
        }
        var bucket = byCategory[category];
        if (row.visit_verification_outcome === 'Pass') bucket.pass += 1;
        else if (row.visit_verification_outcome === 'Fail') bucket.fail += 1;
        else if (row.visit_verification_outcome === 'Pending Audit')
          bucket.pending += 1;
      }

      failedAnalysisDisplayRows.forEach(function (row) {
        var locType = row.where_is_the_visit_being_conducted;
        if (locType === 'other') {
          tally(OTHER_LOCATION_CATEGORY, row);
          return;
        }
        var hasPrevGps =
          locType === 'mothers_home'
            ? row.visit_location_has_prev_home_gps
            : locType === 'health_facility'
              ? row.visit_location_has_prev_health_facility_gps
              : null;
        if (hasPrevGps === 'no') {
          tally(NO_PRIOR_GPS_CATEGORY, row);
          return;
        }
        var distance =
          locType === 'mothers_home'
            ? row.gps_distance_from_home_meters
            : locType === 'health_facility'
              ? row.gps_distance_from_health_facility_meters
              : null;
        // locType missing entirely (not a verification-era visit at all) or
        // a distance that failed to compute despite a reference point
        // existing (this visit's own GPS capture issue, not a location/
        // first-visit case) -- neither fits a bucket or either named
        // category, so skip rather than force it somewhere misleading.
        if (typeof distance !== 'number' || isNaN(distance)) return;
        tally(gpsDistanceBucketLabel(distance), row);
      });

      var buckets = Object.keys(byCategory)
        .filter(function (c) {
          return c !== OTHER_LOCATION_CATEGORY && c !== NO_PRIOR_GPS_CATEGORY;
        })
        .sort(function (a, b) {
          return gpsDistanceBucketSortKey(a) - gpsDistanceBucketSortKey(b);
        })
        .map(function (c) {
          return byCategory[c];
        });

      [OTHER_LOCATION_CATEGORY, NO_PRIOR_GPS_CATEGORY].forEach(function (c) {
        if (byCategory[c]) buckets.push(byCategory[c]);
      });

      return buckets.map(function (b) {
        var verifiedTotal = b.pass + b.fail + b.pending;
        return {
          category: b.category,
          pass: b.pass,
          fail: b.fail,
          pending: b.pending,
          verifiedTotal: verifiedTotal,
          passPct:
            verifiedTotal > 0
              ? Math.round((b.pass / verifiedTotal) * 100)
              : null,
        };
      });
    },
    [failedAnalysisDisplayRows],
  );

  // --- Home GPS mismatch reasons (Failed Verification Analysis) ----------
  // home_gps_mismatch_reason is only populated by CommCare on exactly the
  // rows this breaks down -- a home-location visit where the GPS check
  // failed -- so presence of a value IS the filter, no need to re-derive
  // "home + fail" from gpsOutcome()/where_is_the_visit_being_conducted.
  // Known options first in a stable order, then any unrecognized value
  // (a new option added to the form later) appended rather than dropped.
  var HOME_GPS_MISMATCH_REASON_ORDER = [
    'previously_saved_location_was_incorrect',
    'mother_has_moved_to_a_new_home',
    'app_or_gps_issue',
    'other_specify',
    'the_mother_lives_next_to_my_home',
    'my_saved_home_location_is_not_correct',
  ];
  var homeGpsMismatchReasonStats = React.useMemo(
    function () {
      var counts = {};
      failedAnalysisDisplayRows.forEach(function (row) {
        var v = gpsReasonValue(row);
        if (!v) return;
        counts[v] = (counts[v] || 0) + 1;
      });
      var result = HOME_GPS_MISMATCH_REASON_ORDER.filter(function (v) {
        return counts[v];
      }).map(function (v) {
        return { value: v, label: gpsMismatchReasonLabel(v), count: counts[v] };
      });
      Object.keys(counts).forEach(function (v) {
        if (HOME_GPS_MISMATCH_REASON_ORDER.indexOf(v) === -1) {
          result.push({
            value: v,
            label: gpsMismatchReasonLabel(v),
            count: counts[v],
          });
        }
      });
      return result;
    },
    [failedAnalysisDisplayRows],
  );

  // --- GPS Map tab: per-mother registration -> visit chains --------------
  // Answers "is an FLW doing visits for different mothers very close
  // together (in space and/or time)?" -- one chain per mother: her
  // registration GPS point (home_gps, captured on the Register Mother form)
  // fanned out to each of her visit GPS points still in the current filter
  // (eligibility + the exclude-registration-visits toggle above --
  // same displayRows as every other tab). Colored per FLW so one FLW's
  // activity across several mothers reads as one color on the map.
  //
  // A stable 10-color categorical palette (d3's category10) -- username ->
  // color is a deterministic hash, NOT an index into the currently-visible
  // FLW list, so a given FLW keeps the same color regardless of which
  // filter is selected or how many other FLWs are in view.
  var FLW_MAP_COLORS = [
    '#1f77b4',
    '#ff7f0e',
    '#2ca02c',
    '#d62728',
    '#9467bd',
    '#8c564b',
    '#e377c2',
    '#7f7f7f',
    '#bcbd22',
    '#17becf',
  ];
  function flwMapColor(username) {
    var s = String(username || '');
    var hash = 0;
    for (var i = 0; i < s.length; i += 1) {
      hash = (hash * 31 + s.charCodeAt(i)) >>> 0;
    }
    return FLW_MAP_COLORS[hash % FLW_MAP_COLORS.length];
  }

  // --- FLW home GPS points (the "FLW Home GPS Calibration" form) ---------
  // One row per submission of that form (pipelines.flw_calibration_prod).
  // The FLW's INITIAL home-location capture has no calibration round
  // counter; every calibration reading (after app/GPS issues were reported,
  // or after repeated GPS fails) carries round_number_optional or
  // round_number_required. A submission where the FLW said she was not at
  // home is not a reading.
  var calibrationRows =
    (pipelines &&
      pipelines.flw_calibration_prod &&
      pipelines.flw_calibration_prod.rows) ||
    [];
  var flwHomePoints = React.useMemo(
    function () {
      var out = [];
      calibrationRows.forEach(function (row) {
        if (!row.username || row.at_own_home === 'no_i_am_not_at_home') return;
        var pt = parseGpsLatLon(row.home_gps_point);
        if (!pt) return;
        var acc = parseGpsAccuracyMeters(row.home_gps_point);
        if (acc === null && typeof row.gps_accuracy_m === 'number')
          acc = row.gps_accuracy_m;
        var round =
          row.round_number_required || row.round_number_optional || '';
        out.push({
          username: row.username,
          lat: pt.lat,
          lon: pt.lon,
          accuracy: acc,
          submittedAt: row.submitted_at || '',
          isCalibration: !!round,
          round: round,
        });
      });
      out.sort(function (a, b) {
        return a.submittedAt.localeCompare(b.submittedAt);
      });
      return out;
    },
    [calibrationRows],
  );

  // Diagonal (m) of the smallest box around a set of points -- the same
  // idea as the work-area metric in the semantic layer. Null under 2 points.
  function pointsBoxDiagonalM(points) {
    if (points.length < 2) return null;
    var minLat = points[0].lat;
    var maxLat = points[0].lat;
    var minLon = points[0].lon;
    var maxLon = points[0].lon;
    points.forEach(function (p) {
      minLat = Math.min(minLat, p.lat);
      maxLat = Math.max(maxLat, p.lat);
      minLon = Math.min(minLon, p.lon);
      maxLon = Math.max(maxLon, p.lon);
    });
    var dy = (maxLat - minLat) * 111320;
    var dx =
      (maxLon - minLon) *
      111320 *
      Math.cos((((minLat + maxLat) / 2) * Math.PI) / 180);
    return Math.sqrt(dx * dx + dy * dy);
  }

  var motherGpsChains = React.useMemo(
    function () {
      var byMother = {};
      displayRows.forEach(function (row) {
        var key = row.mother_case_id || '';
        if (!key) return;
        if (!byMother[key]) byMother[key] = [];
        byMother[key].push(row);
      });

      var chains = [];
      Object.keys(byMother).forEach(function (motherCaseId) {
        var rows = byMother[motherCaseId].slice().sort(function (a, b) {
          return (a.visit_datetime || '').localeCompare(b.visit_datetime || '');
        });

        var visits = [];
        rows.forEach(function (row) {
          var pt = parseGpsLatLon(row.gps_normalized_location);
          if (!pt) return;
          visits.push({
            lat: pt.lat,
            lon: pt.lon,
            accuracy: parseGpsAccuracyMeters(row.gps_normalized_location),
            username: row.username,
            visitDatetime: row.visit_datetime,
            formName: row.form_name,
            visitNumber: row.visit_number,
            locationType: row.where_is_the_visit_being_conducted,
          });
        });

        var regPt = parseGpsLatLon(motherRegistrationGps[motherCaseId]);
        if (regPt) {
          regPt.accuracy = parseGpsAccuracyMeters(
            motherRegistrationGps[motherCaseId],
          );
        }
        if (!regPt && visits.length === 0) return; // nothing to plot

        // Color the whole chain (registration + every visit) by the FLW of
        // this mother's earliest visit STILL IN THE CURRENT FILTER -- the
        // only FLW identity available for a chain, and the one that makes
        // "one FLW, one color across her mothers" actually work.
        var flwUsername = visits.length > 0 ? visits[0].username : null;

        chains.push({
          motherCaseId: motherCaseId,
          flwUsername: flwUsername,
          color: flwMapColor(flwUsername),
          registration: regPt,
          registrationDatetime:
            motherRegistrationDatetime[motherCaseId] || null,
          registrationLocationType:
            motherRegistrationLocationType[motherCaseId] || null,
          visits: visits,
        });
      });
      return chains;
    },
    [
      displayRows,
      motherRegistrationGps,
      motherRegistrationDatetime,
      motherRegistrationLocationType,
    ],
  );

  // GPS Map tab's own FLW filter -- same independent-per-tab pattern as
  // Summary/Table/Failed Analysis above. Applied to the already-built
  // chains (not the underlying rows) since a chain already carries exactly
  // one FLW identity (flwUsername); narrowing post-chain keeps a mother's
  // registration point and all her visits together as one unit rather than
  // needing to re-derive the chain from a pre-filtered row set.
  //
  // The home-only toggle is applied second, WITHIN each surviving chain's
  // visits array -- it drops individual visit points (not whole chains), so
  // a mother's registration point and her home visits stay on the map even
  // when her non-home visits are hidden. flwUsername/color are resolved
  // upstream in motherGpsChains from the chain's full (unfiltered) visit
  // list, so a chain's identity and color never change when this toggle
  // flips, even if it happens to hide her earliest visit.
  var filteredMotherGpsChains = React.useMemo(
    function () {
      var chains = motherGpsChains;
      if (gpsMapFlwFilter.length > 0) {
        chains = chains.filter(function (chain) {
          return gpsMapFlwFilter.indexOf(chain.flwUsername) !== -1;
        });
      }
      if (gpsMapHomeOnlyFilter) {
        chains = chains.map(function (chain) {
          return Object.assign({}, chain, {
            visits: chain.visits.filter(function (visit) {
              return visit.locationType === 'mothers_home';
            }),
          });
        });
      }
      return chains;
    },
    [motherGpsChains, gpsMapFlwFilter, gpsMapHomeOnlyFilter],
  );

  // FLW home points on the map: the map's own FLW filter applies, and the
  // "Hide FLW home calibration results" toggle drops only calibration
  // readings -- the FLW's initial home-location capture always stays.
  var filteredHomePoints = React.useMemo(
    function () {
      return flwHomePoints.filter(function (p) {
        if (!eligibleUsernames[p.username]) return false;
        if (
          gpsMapFlwFilter.length > 0 &&
          gpsMapFlwFilter.indexOf(p.username) === -1
        )
          return false;
        if (gpsMapHideCalibration && p.isCalibration) return false;
        return true;
      });
    },
    [flwHomePoints, eligibleUsernames, gpsMapFlwFilter, gpsMapHideCalibration],
  );

  // --- UAT Comparison tab: per-FLW GPS metrics, UAT vs. pre-UAT -----------
  // Compares each FLW's GPS behavior during the UAT pilot (visits with the
  // verification block) against her OWN history before it -- sample-size-
  // matched rather than naively averaging "two weeks of UAT" against
  // "however many months of pre-UAT history happen to exist". Two
  // DIFFERENT series now (not the same series' mean vs. median the way
  // this started out):
  //   - Revisit Dist (mean): distance_from_prev_visit_m, one value per
  //     mother-chain step (registration counts as the chain's first point,
  //     so a mother's FIRST visit now has a real distance -- from
  //     registration -- not always null). Bucketed/matched by DISTINCT
  //     MOTHER, not day: this is the statistically honest clustering unit
  //     here, since a mother's own consecutive-visit distances are
  //     correlated with each other (her location is roughly fixed) in a
  //     way visits to a DIFFERENT mother are not.
  //   - Metres/Visit (median): a completely different, mother-independent
  //     series -- on any day this FLW had 2+ visits (to any mothers), the
  //     distance between CONSECUTIVE visits in time-of-day order that day.
  //     Directly answers "how far does she actually travel between visits
  //     on a multi-visit day" -- the same question the GPS Map tab answers
  //     visually. Bucketed/matched by DAY (since within-day correlation IS
  //     the thing being measured), but the sample-size TARGET is a VISIT
  //     count, not a day count -- see compareToPreUat's weight parameter.
  // Built from enrichedRows (not displayRows), which still respects
  // FLW eligibility (same population as every other tab)
  // but NOT the verification-block-present gate -- that gate is exactly
  // the UAT/pre-UAT split being compared, so it can't be filtered away
  // before this runs. Neither series ever consults the
  // exclude-registration-visits toggle above -- that toggle is about what
  // counts as a distinct follow-up visit for the rest of the dashboard;
  // these two series deliberately use the full physical GPS chain
  // regardless.
  var RANDOM_SAMPLE_COUNT = 20;

  function mean(values) {
    if (values.length === 0) return null;
    var sum = 0;
    for (var i = 0; i < values.length; i += 1) sum += values[i];
    return sum / values.length;
  }

  function median(values) {
    if (values.length === 0) return null;
    var sorted = values.slice().sort(function (a, b) {
      return a - b;
    });
    var mid = Math.floor(sorted.length / 2);
    return sorted.length % 2 === 0
      ? (sorted[mid - 1] + sorted[mid]) / 2
      : sorted[mid];
  }

  // Full random permutation of [0, n) -- Fisher-Yates.
  function shuffleIndices(n) {
    var pool = [];
    for (var i = 0; i < n; i += 1) pool.push(i);
    for (var i = pool.length - 1; i > 0; i -= 1) {
      var j = Math.floor(Math.random() * (i + 1));
      var tmp = pool[i];
      pool[i] = pool[j];
      pool[j] = tmp;
    }
    return pool;
  }

  // Generic "match this FLW's pre-UAT history to her UAT sample size"
  // comparison, shared by both metrics below -- they differ only in what a
  // "bucket" is (a mother for Revisit Dist, a day for Metres/Visit) and
  // what a bucket "weighs" (always 1 for Revisit Dist -- so matching by
  // bucket COUNT; a day's qualifying visit count for Metres/Visit -- so
  // matching by accumulated WEIGHT, which can overshoot the target since a
  // bucket is never split).
  //
  // `preUatBuckets`: {key: {weight, values, recencyKey}}. `targetWeight`:
  // this FLW's UAT-side total to match (a mother count, or a visit count).
  function compareToPreUat(preUatBuckets, targetWeight) {
    var keys = Object.keys(preUatBuckets);
    var totalWeight = 0;
    keys.forEach(function (k) {
      totalWeight += preUatBuckets[k].weight;
    });
    var insufficientHistory = totalWeight < targetWeight;

    function accumulate(orderedKeys) {
      var used = [];
      var w = 0;
      for (var i = 0; i < orderedKeys.length && w < targetWeight; i += 1) {
        used.push(orderedKeys[i]);
        w += preUatBuckets[orderedKeys[i]].weight;
      }
      return { used: used, weight: w };
    }

    function pool(usedKeys) {
      var values = [];
      usedKeys.forEach(function (k) {
        values = values.concat(preUatBuckets[k].values);
      });
      return values;
    }

    // Prior window: buckets ordered most-recent-first (by recencyKey),
    // accumulated until the target weight is reached/passed -- never
    // split a bucket, so the achieved weight can slightly overshoot.
    var mostRecentFirst = keys.slice().sort(function (a, b) {
      return preUatBuckets[b].recencyKey.localeCompare(
        preUatBuckets[a].recencyKey,
      );
    });
    var matchedAcc = insufficientHistory
      ? { used: keys, weight: totalWeight }
      : accumulate(mostRecentFirst);
    var matchedValues = pool(matchedAcc.used);

    var randomMeanAvg = null;
    var randomMedianAvg = null;
    var randomWeightAvg = null;
    if (insufficientHistory) {
      randomMeanAvg = mean(matchedValues);
      randomMedianAvg = median(matchedValues);
      randomWeightAvg = matchedAcc.weight;
    } else if (targetWeight > 0 && keys.length > 0) {
      var sampleMeans = [];
      var sampleMedians = [];
      var sampleWeights = [];
      for (var s = 0; s < RANDOM_SAMPLE_COUNT; s += 1) {
        var shuffled = shuffleIndices(keys.length).map(function (i) {
          return keys[i];
        });
        var acc = accumulate(shuffled);
        var values = pool(acc.used);
        sampleMeans.push(mean(values));
        sampleMedians.push(median(values));
        sampleWeights.push(acc.weight);
      }
      randomMeanAvg = mean(sampleMeans);
      randomMedianAvg = mean(sampleMedians);
      randomWeightAvg = mean(sampleWeights);
    }

    return {
      insufficientHistory: insufficientHistory,
      matchedMean: mean(matchedValues),
      matchedMedian: median(matchedValues),
      matchedWeight: matchedAcc.weight,
      randomMean: randomMeanAvg,
      randomMedian: randomMedianAvg,
      randomWeight: randomWeightAvg,
    };
  }

  var uatComparisonStats = React.useMemo(
    function () {
      // --- Pass 1: Revisit Dist -- bucketed by MOTHER ---------------------
      var byFlwMother = {};
      enrichedRows.forEach(function (row) {
        if (!eligibleUsernames[row.username]) return;
        if (excludedByAppVersion(row)) return;
        // where_is_the_visit_being_conducted is part of the verification
        // block -- it's simply ABSENT (not just blank) on every pre-UAT
        // submission, since that question didn't exist on the old form
        // version (the same reason hasVerificationData() uses this exact
        // field to tell UAT and pre-UAT apart in the first place). So this
        // only excludes a row when the FLW gave an explicit non-home
        // answer -- never a pre-UAT row, which has no answer to check at
        // all. Filtering on "!== 'mothers_home'" alone would silently drop
        // 100% of pre-UAT history whenever this toggle is on (its default).
        if (
          uatHomeOnlyFilter &&
          row.where_is_the_visit_being_conducted &&
          row.where_is_the_visit_being_conducted !== 'mothers_home'
        )
          return;
        if (row.distance_from_prev_visit_m === null) return;
        if (!row.mother_case_id) return;
        if (!byFlwMother[row.username]) {
          byFlwMother[row.username] = {
            uatMothers: {},
            uatValues: [],
            preUatBuckets: {},
          };
        }
        var entry = byFlwMother[row.username];
        if (hasVerificationData(row)) {
          entry.uatMothers[row.mother_case_id] = true;
          entry.uatValues.push(row.distance_from_prev_visit_m);
        } else {
          var mkey = row.mother_case_id;
          if (!entry.preUatBuckets[mkey]) {
            entry.preUatBuckets[mkey] = {
              weight: 1,
              values: [],
              recencyKey: '',
            };
          }
          entry.preUatBuckets[mkey].values.push(row.distance_from_prev_visit_m);
          var dt = row.visit_datetime || '';
          if (dt > entry.preUatBuckets[mkey].recencyKey) {
            entry.preUatBuckets[mkey].recencyKey = dt;
          }
        }
      });

      // --- Pass 2: Metres/Visit -- bucketed by DAY, within-day consecutive
      // visits only (any mother) ------------------------------------------
      var rowsByFlwDay = {};
      enrichedRows.forEach(function (row) {
        if (!eligibleUsernames[row.username]) return;
        if (excludedByAppVersion(row)) return;
        // See the identical guard + comment in Pass 1 above -- pre-UAT rows
        // have no where_is_the_visit_being_conducted answer at all, so only
        // an explicit non-home answer excludes a row here.
        if (
          uatHomeOnlyFilter &&
          row.where_is_the_visit_being_conducted &&
          row.where_is_the_visit_being_conducted !== 'mothers_home'
        )
          return;
        var point = parseGpsLatLon(row.meta_location);
        if (!point) return;
        var day = (row.visit_datetime || '').slice(0, 10);
        if (!day) return;
        if (!rowsByFlwDay[row.username]) rowsByFlwDay[row.username] = {};
        if (!rowsByFlwDay[row.username][day]) {
          rowsByFlwDay[row.username][day] = [];
        }
        rowsByFlwDay[row.username][day].push({
          point: point,
          dt: row.visit_datetime,
          isUat: hasVerificationData(row),
        });
      });

      var byFlwDay = {};
      Object.keys(rowsByFlwDay).forEach(function (username) {
        byFlwDay[username] = {
          uatValues: [],
          uatVisitCount: 0,
          preUatBuckets: {},
        };
        var entry = byFlwDay[username];
        Object.keys(rowsByFlwDay[username]).forEach(function (day) {
          var dayRows = rowsByFlwDay[username][day]
            .slice()
            .sort(function (a, b) {
              return (a.dt || '').localeCompare(b.dt || '');
            });
          // "Multi-visit day" is checked separately within each period's
          // OWN visits that day (not the day's raw total) -- a day with
          // exactly 1 pre-UAT visit followed by 1 UAT visit is a UAT-
          // boundary artifact, not a true multi-visit day for either
          // period, so it's deliberately dropped rather than attributed
          // to one side or the other.
          var uatValuesThisDay = [];
          var preUatValuesThisDay = [];
          var uatCountThisDay = 0;
          var preUatCountThisDay = 0;
          dayRows.forEach(function (r) {
            if (r.isUat) uatCountThisDay += 1;
            else preUatCountThisDay += 1;
          });
          for (var i = 1; i < dayRows.length; i += 1) {
            var d = haversineMeters(
              dayRows[i - 1].point.lat,
              dayRows[i - 1].point.lon,
              dayRows[i].point.lat,
              dayRows[i].point.lon,
            );
            if (dayRows[i].isUat) uatValuesThisDay.push(d);
            else preUatValuesThisDay.push(d);
          }
          if (uatCountThisDay >= 2) {
            entry.uatValues = entry.uatValues.concat(uatValuesThisDay);
            entry.uatVisitCount += uatCountThisDay;
          }
          if (preUatCountThisDay >= 2) {
            entry.preUatBuckets[day] = {
              weight: preUatCountThisDay,
              values: preUatValuesThisDay,
              recencyKey: day,
            };
          }
        });
      });

      // --- Combine: a FLW appears if she qualifies for EITHER metric ------
      var allUsernames = {};
      Object.keys(byFlwMother).forEach(function (u) {
        allUsernames[u] = true;
      });
      Object.keys(byFlwDay).forEach(function (u) {
        allUsernames[u] = true;
      });

      return Object.keys(allUsernames)
        .sort()
        .map(function (username) {
          var md = byFlwMother[username];
          var dUatMothers = md ? Object.keys(md.uatMothers).length : 0;
          var revisit =
            md && dUatMothers > 0
              ? compareToPreUat(md.preUatBuckets, dUatMothers)
              : null;

          var wd = byFlwDay[username];
          var dUatVisits = wd ? wd.uatVisitCount : 0;
          var withinDay =
            wd && dUatVisits > 0
              ? compareToPreUat(wd.preUatBuckets, dUatVisits)
              : null;

          return {
            username: username,
            revisitUatMean: md ? mean(md.uatValues) : null,
            revisitUatN: dUatMothers,
            revisitMatchedMean: revisit ? revisit.matchedMean : null,
            revisitMatchedN: revisit ? revisit.matchedWeight : null,
            revisitRandomMean: revisit ? revisit.randomMean : null,
            revisitRandomN: revisit ? revisit.randomWeight : null,
            revisitInsufficientHistory: revisit
              ? revisit.insufficientHistory
              : false,
            visitUatMedian: wd ? median(wd.uatValues) : null,
            visitUatN: dUatVisits,
            visitMatchedMedian: withinDay ? withinDay.matchedMedian : null,
            visitMatchedN: withinDay ? withinDay.matchedWeight : null,
            visitRandomMedian: withinDay ? withinDay.randomMedian : null,
            visitRandomN: withinDay ? withinDay.randomWeight : null,
            visitInsufficientHistory: withinDay
              ? withinDay.insufficientHistory
              : false,
          };
        });
    },
    [enrichedRows, eligibleUsernames, uatHomeOnlyFilter, appVersionFilter],
  );

  // Reference-only count shown alongside the two metrics -- how many
  // calendar days during UAT this FLW had ANY visit at all. No longer the
  // sampling basis for either metric (see above).
  var uatActiveDaysByFlw = React.useMemo(
    function () {
      var byFlw = {};
      enrichedRows.forEach(function (row) {
        if (!eligibleUsernames[row.username]) return;
        if (!hasVerificationData(row)) return;
        if (excludedByAppVersion(row)) return;
        var day = (row.visit_datetime || '').slice(0, 10);
        if (!day) return;
        if (!byFlw[row.username]) byFlw[row.username] = {};
        byFlw[row.username][day] = true;
      });
      var result = {};
      Object.keys(byFlw).forEach(function (u) {
        result[u] = Object.keys(byFlw[u]).length;
      });
      return result;
    },
    [enrichedRows, eligibleUsernames, appVersionFilter],
  );

  // --- Mother question fail rate (Failed Verification Analysis tab) ------
  // Up to 4 questions are randomly picked from a bank of 14 and
  // administered per visit (mother_q_pick_1..4, each holding a question
  // key like "q1" when that slot was used this visit). Each question's
  // score_qN is CommCare's own calc, and it is 0 for BOTH "answered wrong"
  // and "wasn't one of this visit's 4 picks" -- the form conflates the
  // two. Gate on mother_q_pick_1..4 (this visit's actual picks), NOT on
  // asked_qN: that field is a rolling case property that stays 'yes' on
  // every later visit once a question has ever been asked (until a reset
  // cycle clears it), so it would misreport "wrong" on visits that didn't
  // re-ask the question at all. Gating on the picks instead gives a clean
  // right/wrong/not-asked-this-visit split with no ambiguity.
  var QUESTION_LABELS = {
    q1: "Baby's father's name",
    q2: "Mother's date of birth",
    q3: "Baby's date of birth",
    q4: "Mother's education level",
    q5: 'Parity',
    q6: 'Gravidity',
    q7: "Father's occupation",
    q8: "Mother's occupation",
    q9: 'Number of living children',
    q10: "Mother's LGA",
    q11: 'Village name',
    q12: "Mother's father's name",
    q13: "Mother's mother's name",
    q14: 'Sibling count',
  };

  // Exact question wording as asked on the form -- read from each
  // question_N_* field's own "Question:" label in the CommCare app
  // (random_test_question_bank group, shared verbatim across all 6
  // visit-type forms; spot-checked identical on both ANC Visit and 1 Week
  // Visit). Only the form builder's own "**Question**:" markdown prefix and
  // an internal line break have been stripped for display -- the question
  // text itself is unedited.
  var QUESTION_TEXT = {
    q1: "Enter the full name of the baby's father.",
    q2: "What is this mother's date of birth?",
    q3: "What is this baby's date of birth?",
    q4: "What is this mother's level of education?",
    q5: 'How many live births or stillbirths after 24 weeks has this mother had?',
    q6: 'How many total pregnancies has this mother had?',
    q7: "What is this baby's father's main occupation?",
    q8: "What is this mother's main occupation?",
    q9: 'How many living children did this mother have at the time of registration, not including the current baby?',
    q10: 'Which LGA did this mother grow up in?',
    q11: 'Enter the name of the village or town where the mother grew up.',
    q12: "Enter the mother's father's first name.",
    q13: "Enter the mother's mother's first name.",
    q14: "How many children did mother's mother give birth to?",
  };

  var motherQuestionFailRateStats = React.useMemo(
    function () {
      var stats = {};
      for (var i = 1; i <= 14; i += 1) {
        stats['q' + i] = { correct: 0, incorrect: 0 };
      }
      failedAnalysisDisplayRows.forEach(function (row) {
        var picks = [
          row.mother_q_pick_1,
          row.mother_q_pick_2,
          row.mother_q_pick_3,
          row.mother_q_pick_4,
        ];
        for (var i = 1; i <= 14; i += 1) {
          var qKey = 'q' + i;
          if (picks.indexOf(qKey) === -1) continue; // not asked this visit
          var score = row['mother_q_score_' + i];
          if (score === 1) stats[qKey].correct += 1;
          else stats[qKey].incorrect += 1;
        }
      });
      return Object.keys(stats)
        .map(function (k) {
          var s = stats[k];
          var total = s.correct + s.incorrect;
          return {
            key: k,
            label: QUESTION_LABELS[k] || k,
            questionText: QUESTION_TEXT[k] || '',
            correct: s.correct,
            incorrect: s.incorrect,
            total: total,
            failRate: total > 0 ? Math.round((s.incorrect / total) * 100) : 0,
          };
        })
        .filter(function (s) {
          return s.total > 0;
        })
        .sort(function (a, b) {
          return b.failRate - a.failRate;
        });
    },
    [failedAnalysisDisplayRows],
  );

  // --- Per-FLW Method Pass Rates (UAT Comparison tab) ---------------------
  // Ties together every other per-method/per-FLW computation on this
  // dashboard into one scannable grid: one row per FLW, one column per
  // verification method, so an FLW who's weak straight across (persistently
  // suspicious) reads differently at a glance from one who's weak in just
  // one column (sporadic/isolated issue).

  // Lookup by username into the per-FLW stats uatComparisonStats already
  // computes, so the Revisit Dist / Metres per Visit columns below can
  // reuse those numbers directly instead of recomputing them.
  var uatStatsByUsername = React.useMemo(
    function () {
      var map = {};
      uatComparisonStats.forEach(function (s) {
        map[s.username] = s;
      });
      return map;
    },
    [uatComparisonStats],
  );

  // One program-wide number for the Mother Questions tooltip to compare an
  // individual FLW against ("this FLW vs. everyone"), derived from the same
  // per-question stats the Failed Verification Analysis tab's own chart
  // uses -- not a new computation, just a different rollup of it.
  var programMotherQStats = React.useMemo(
    function () {
      var correct = 0;
      var incorrect = 0;
      motherQuestionFailRateStats.forEach(function (s) {
        correct += s.correct;
        incorrect += s.incorrect;
      });
      var total = correct + incorrect;
      return {
        failRate: total > 0 ? Math.round((incorrect / total) * 100) : null,
      };
    },
    [motherQuestionFailRateStats],
  );

  // Generic per-method tally: attempted = pass+fail+pending (same
  // "attempted" definition finalVerificationMethods() uses); "other" is
  // everything that fell through (NA / Not available / ERROR / blank) --
  // for the Overall column specifically, "other" means this visit's
  // verification_properties group was never relevant at all, i.e. it never
  // got scored (see summary memo's verifiedTotal comment above).
  function tallyOutcomes(rows, getOutcome) {
    var pass = 0;
    var fail = 0;
    var pending = 0;
    var other = 0;
    rows.forEach(function (row) {
      var v = getOutcome(row);
      if (v === 'Pass') pass += 1;
      else if (v === 'Fail') fail += 1;
      else if (typeof v === 'string' && v.indexOf('Pending') !== -1)
        pending += 1;
      else other += 1;
    });
    var attempted = pass + fail + pending;
    // Pass rate is of DECIDED checks only (pass + fail). Pending audits are
    // left out and shown separately, so a backlog of unaudited photos no
    // longer drags the pass rate down.
    var decided = pass + fail;
    return {
      pass: pass,
      fail: fail,
      pending: pending,
      other: other,
      attempted: attempted,
      decided: decided,
      rate: decided > 0 ? Math.round((pass / decided) * 100) : null,
    };
  }

  function rateColorClass(rate) {
    if (rate === null) return 'bg-gray-50 text-gray-400';
    if (rate > 75) return 'bg-green-100 text-green-800';
    if (rate >= 50) return 'bg-yellow-100 text-yellow-800';
    return 'bg-red-100 text-red-800';
  }

  // Per-FLW Method Pass Rates table only -- colored on the ABSOLUTE value
  // itself (not on whether it moved up or down from this FLW's own pre-UAT
  // baseline, which is what the table above this one does via uatVerdict()).
  // Thresholds set deliberately, not borrowed from mbw_auditing_v6's
  // same-named-but-differently-defined metrics (its "Meter/Visit" is the
  // median of the SAME same-mother revisit-distance series as its own
  // Revisit Dist, not this dashboard's multi-mother-day clustering metric).
  function revisitDistColorClass(meters) {
    if (meters === null || meters === undefined)
      return 'bg-gray-50 text-gray-400';
    if (meters >= 1000) return 'bg-red-100 text-red-800';
    if (meters >= 200) return 'bg-yellow-100 text-yellow-800';
    return 'bg-green-100 text-green-800';
  }

  function metresPerVisitColorClass(meters) {
    if (meters === null || meters === undefined)
      return 'bg-gray-50 text-gray-400';
    if (meters < 100) return 'bg-red-100 text-red-800';
    if (meters <= 500) return 'bg-yellow-100 text-yellow-800';
    return 'bg-green-100 text-green-800';
  }

  function fmtRateLine(tally) {
    return (
      tally.pass +
      ' passed, ' +
      tally.fail +
      ' failed, ' +
      tally.pending +
      ' pending, ' +
      tally.other +
      ' NA/not applicable'
    );
  }

  var perFlwMethodStats = React.useMemo(
    function () {
      var byFlw = {};
      displayRows.forEach(function (row) {
        if (!byFlw[row.username]) byFlw[row.username] = [];
        byFlw[row.username].push(row);
      });

      var result = Object.keys(byFlw).map(function (username) {
        var rows = byFlw[username];

        var methodTallies = METHODS.map(function (m) {
          var t = tallyOutcomes(rows, m.getOutcome);
          t.label = m.label;
          return t;
        });

        // Final verification outcome -- same verifiedTotal-based logic as
        // the Summary tab's cards (see summary memo above): "other" here
        // means "never reached an overall outcome", not "failed".
        var overall = tallyOutcomes(rows, function (row) {
          return row.visit_verification_outcome;
        });

        // GPS home vs. health facility split -- same location-type field
        // gpsOutcome() itself branches on.
        var gpsHome = tallyOutcomes(
          rows.filter(function (row) {
            return row.where_is_the_visit_being_conducted === 'mothers_home';
          }),
          gpsOutcome,
        );
        var gpsFacility = tallyOutcomes(
          rows.filter(function (row) {
            return row.where_is_the_visit_being_conducted === 'health_facility';
          }),
          gpsOutcome,
        );

        // This FLW's single most common home-GPS-mismatch reason (mode),
        // from the same field the Failed Verification Analysis tab's
        // "Home GPS mismatch reasons" chart breaks down program-wide.
        var reasonCounts = {};
        rows.forEach(function (row) {
          var reasonValue = gpsReasonValue(row);
          if (reasonValue) {
            reasonCounts[reasonValue] = (reasonCounts[reasonValue] || 0) + 1;
          }
        });
        var topReason = null;
        var topReasonCount = 0;
        Object.keys(reasonCounts).forEach(function (r) {
          if (reasonCounts[r] > topReasonCount) {
            topReason = r;
            topReasonCount = reasonCounts[r];
          }
        });

        return {
          username: username,
          visitCount: rows.length,
          methodTallies: methodTallies,
          overall: overall,
          gpsHome: gpsHome,
          gpsFacility: gpsFacility,
          topMismatchReason: topReason,
          topMismatchReasonCount: topReasonCount,
          uatStats: uatStatsByUsername[username] || null,
        };
      });

      // Worst Overall pass rate first -- surfaces the most-suspicious FLWs
      // at the top. An FLW with no scored visits at all (rate === null)
      // sorts LAST, since there's nothing to judge them on; ties broken
      // alphabetically for a stable order.
      result.sort(function (a, b) {
        var ar = a.overall.rate;
        var br = b.overall.rate;
        if (ar === null && br === null)
          return a.username.localeCompare(b.username);
        if (ar === null) return 1;
        if (br === null) return -1;
        if (ar !== br) return ar - br;
        return a.username.localeCompare(b.username);
      });

      return result;
    },
    [displayRows, uatStatsByUsername],
  );

  function buildOverallTooltip(f) {
    var base =
      'Overall Final verification outcome -- ' +
      (f.overall.rate === null
        ? 'no scored visits'
        : f.overall.rate + '% passed') +
      ' (' +
      fmtRateLine(f.overall) +
      ').';
    if (f.overall.other > 0) {
      base +=
        '\n' +
        f.overall.other +
        ' of ' +
        f.visitCount +
        " visits never reached an overall outcome (CommCare's own eligibility rule excluded them -- see Definitions).";
    }
    return base;
  }

  function buildMethodCellTooltip(flwStat, methodLabel, tally) {
    var base =
      methodLabel +
      ' -- ' +
      (tally.rate === null ? 'no attempted visits' : tally.rate + '% passed') +
      ' (' +
      fmtRateLine(tally) +
      ').';

    if (methodLabel === 'GPS') {
      base +=
        '\nHome checks: ' +
        (flwStat.gpsHome.rate === null
          ? 'none'
          : flwStat.gpsHome.rate + '% passed') +
        ' (' +
        fmtRateLine(flwStat.gpsHome) +
        ').' +
        '\nHealth facility checks: ' +
        (flwStat.gpsFacility.rate === null
          ? 'none'
          : flwStat.gpsFacility.rate + '% passed') +
        ' (' +
        fmtRateLine(flwStat.gpsFacility) +
        ').';
      if (flwStat.topMismatchReason) {
        base +=
          '\nMost common home mismatch reason: ' +
          gpsMismatchReasonLabel(flwStat.topMismatchReason) +
          ' (' +
          flwStat.topMismatchReasonCount +
          'x).';
      }
      return base;
    }

    if (methodLabel === 'QR') {
      return (
        base +
        "\n(Not available = mother's QR photo wasn't on hand at the visit -- not counted as a fail.)"
      );
    }

    if (methodLabel === 'Mother Questions') {
      return (
        base +
        (programMotherQStats.failRate !== null
          ? '\nProgram-wide spot-check fail rate (all FLWs, all questions): ' +
            programMotherQStats.failRate +
            '%.'
          : '')
      );
    }

    return base;
  }

  function buildRevisitDistTooltip(flwStat) {
    var u = flwStat.uatStats;
    if (!u || u.revisitUatMean === null) {
      return 'Revisit Dist -- no UAT revisit-distance data for this FLW in the current filter.';
    }
    return (
      "Revisit Dist (mean distance between a visit and the mother's previous point) -- UAT: " +
      fmtM(u.revisitUatMean) +
      ' (n=' +
      u.revisitUatN +
      ').\nPre-UAT, prior window: ' +
      fmtM(u.revisitMatchedMean) +
      ' (n=' +
      u.revisitMatchedN +
      ').\nPre-UAT, 20-sample avg: ' +
      fmtM(u.revisitRandomMean) +
      ' (n≈' +
      Math.round(u.revisitRandomN || 0) +
      ').' +
      (u.revisitInsufficientHistory
        ? '\n(* insufficient pre-UAT history -- both pre-UAT columns fall back to all available data.)'
        : '')
    );
  }

  function buildMetresPerVisitTooltip(flwStat) {
    var u = flwStat.uatStats;
    if (!u || u.visitUatMedian === null) {
      return 'Metres/Visit -- no UAT multi-mother-day data for this FLW in the current filter.';
    }
    return (
      'Metres/Visit (median distance between consecutive visits on a multi-mother day) -- UAT: ' +
      fmtM(u.visitUatMedian) +
      ' (n=' +
      u.visitUatN +
      ').\nPre-UAT, prior window: ' +
      fmtM(u.visitMatchedMedian) +
      ' (n=' +
      u.visitMatchedN +
      ').\nPre-UAT, 20-sample avg: ' +
      fmtM(u.visitRandomMedian) +
      ' (n≈' +
      Math.round(u.visitRandomN || 0) +
      ').' +
      (u.visitInsufficientHistory
        ? '\n(* insufficient pre-UAT history -- both pre-UAT columns fall back to all available data.)'
        : '')
    );
  }

  // --- CSV export -----------------------------------------------------------
  function csvEscape(value) {
    var s = value === null || value === undefined ? '' : String(value);
    if (
      s.indexOf(',') !== -1 ||
      s.indexOf('"') !== -1 ||
      s.indexOf('\n') !== -1
    ) {
      s = '"' + s.replace(/"/g, '""') + '"';
    }
    return s;
  }

  function handleExportCSV() {
    var lines = [
      columns
        .map(function (c) {
          return csvEscape(c.label);
        })
        .join(','),
    ];
    sortedRows.forEach(function (row) {
      lines.push(
        columns
          .map(function (col) {
            return csvEscape(cellValue(row, col.key));
          })
          .join(','),
      );
    });
    var csvContent = lines.join('\n');
    var blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
    var url = URL.createObjectURL(blob);
    var a = document.createElement('a');
    a.href = url;
    a.download =
      'mbw_visit_verification_opp_' + (instance.opportunity_id || '') + '.csv';
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  // --- Definitions tab content --------------------------------------------
  // One place documenting exactly what each column/metric means and how it's
  // calculated, kept next to the logic it describes so the two don't drift.
  var DEFINITION_SECTIONS = [
    {
      title: 'Which visits appear in this report',
      body: "A visit only shows up if ALL are true: (1) the mother it's for is a mother case with the property mother_reg_for_visit_verification set to 'yes' -- set once at registration when she's randomized into the verification cohort, (2) the FLW who conducted it is a commcare-user case with the property visit_verification set to 'yes', and (3) if the \"Exclude visits that happened with registration\" checkbox is on (the default), it is not that mother's first visit AND conducted immediately at registration. (1) and (2) are the SAME two conditions (independently ANDed) that CommCare's own verification_properties form group checks before it will compute a visit's Final verification outcome at all -- see \"Verification Summary Tab\" below for the one additional CommCare-side condition that can still leave a visit shown here without an outcome. Visits for a mother never randomized into the cohort, or from an FLW not flagged for verification, are excluded entirely -- not shown as blank rows. This gate applies dashboard-wide -- every tab (Verification Summary, Per FLW Verification View, Failed Verification Analysis) reads from the same filtered set. Also note: the visit pipelines only cover the last 90 days (form_lookback_days, see mbw_visit_verification.py) -- a visit older than that is never fetched at all, regardless of eligibility.",
      items: [
        {
          name: 'FLW eligibility gate',
          field:
            "pipeline: eligible_flws_prod (cchq_cases, case_type='commcare-user'). Fields: visit_verification (case.properties.visit_verification), entity_name (built-in, = case_name = FLW username). Joined to each visit row on username === entity_name.",
        },
        {
          name: 'Mother eligibility gate',
          field:
            "pipeline: mother_registration_prod (cchq_cases, case_type='mother'). Field: mother_reg_for_visit_verification (case.properties.mother_reg_for_visit_verification) must equal 'yes'. Joined to each visit row on mother_case_id === entity_id -- same lookup table as the registration-exclude toggle below, built from the same pipeline.",
        },
        {
          name: 'Exclude visits that happened with registration (default ON)',
          def: "Some mothers' very first visit is conducted immediately at registration rather than as a separate follow-up -- the registration form's own \"Would you like to conduct the first visit now?\" question records this. When this checkbox is on (the default), a mother's visit #1 is dropped from every tab if that question was answered 'yes' at her registration. ANC visits the app itself linked to registration (submitted the same day, so the app skipped verification) are dropped too. Unchecking it shows those visits like any other.",
          field:
            "excludeRegistrationVisits state (default true) -- drops a row when visit_number === 1 AND conductedAtRegistration[row.mother_case_id] is true, or when linkedToRegistration(row): reg_date_equal_to_anc_date (form.show_verification_based_on_form_linking.reg_date_equal_to_anc_date) is '1' and no visit_verification_outcome was recorded. conductedAtRegistration is built from pipeline mother_registration_prod (cchq_cases, case_type='mother'). Fields: conduct_visit_now (case.properties.conduct_visit_now), entity_id (built-in, = the case's own @case_id). Joined to each visit row on mother_case_id === entity_id.",
        },
        {
          name: 'App version (default: All versions)',
          def: 'Applies to every tab. V1 verification workflow = app builds 26 and 27 (GPS, QR code, mother questions, ANC card and birth certificate photos). V2 verification workflow = app build 30 (one document photo question for any document type, plus the rule that can skip verification based on the FLW\'s home GPS). V3 verification workflow = app build 31 and later (MBW Deliver (September Cohort) version 31, released 18 Nov 2026 as \"releasing v3 visit verification\"). On the UAT Comparison tab only the UAT side is filtered; the pre-UAT baseline stays the same.',
          field:
            'appVersionFilter state (default all) -- verificationWorkflowVersion(row) maps app_build_version (form.meta.app_build_version) to v3 when >= 31, v2 when 30, otherwise v1. Applied in displayRows and in the UAT Comparison passes to hasVerificationData() rows only.',
        },
      ],
    },
    {
      title: 'Status and FLW Filters',
      body: "Status is table-only (Per FLW Verification View tab), narrowing the table and what CSV export downloads without affecting anything else on the page. FLW is available independently on all three data tabs -- Verification Summary, Per FLW Verification View, and Failed Verification Analysis -- and each tab keeps its OWN separate FLW selection: picking FLWs on one tab never changes what another tab shows. On every tab, the list of names offered is the same -- every username present in the eligibility-filtered set (displayRows), independent of any filter (so switching Status on the table tab can't make an FLW's name disappear from any picker).",
      items: [
        {
          name: 'Status (Per FLW Verification View tab only)',
          def: 'Single-select: All (default) / Passed / Pending Audit / Failed. Filters table rows by Final verification outcome.',
          field:
            'statusFilter state; row kept when row.visit_verification_outcome === statusFilter (or always, for "All").',
        },
        {
          name: 'FLW (independent selection per tab)',
          def: 'Multi-select with search: pick one or more FLW IDs to narrow that tab to just their visits, or leave empty for all.',
          field:
            'Verification Summary: summaryFlwFilter state, applied to summaryDisplayRows. Per FLW Verification View: flwFilter state, applied to filteredTableRows. Failed Verification Analysis: failedFlwFilter state, applied to failedAnalysisDisplayRows. Each is an array of usernames; a row is kept when the array is empty or indexOf(row.username) !== -1.',
        },
      ],
    },
    {
      title: 'Table Columns',
      items: [
        {
          name: 'FLW ID',
          def: "The FLW's CommCare username.",
          field: 'username (built-in row field)',
        },
        {
          name: 'Mother ID',
          def: 'The mother case this visit was made for. Drives the per-mother grouping used for Visit # and Previous verification pass rate.',
          field:
            'mother_case_id -- primary path form.parents.parent.case.@case_id, with 7 trailing fallback paths for older submissions: form.confirm_visit_information.{postnatal,one_week,one_month,three_month,six_month}_visit_logic.mother_case_id, form.visit_rescheduling.visit_rescheduling.mother_case_id, form.visit_rescheduling.postnatal_visit_logic.mother_case_id (first non-blank wins).',
        },
        {
          name: 'Visit ID',
          def: 'The form submission ID -- unique per visit.',
          field: 'form_instance_id (form.meta.instanceID)',
        },
        {
          name: 'Visit date',
          def: 'Shown as "YYYY-MM-DD HH:MM:SS" (date and time to the second, exactly as submitted -- no timezone conversion).',
          field: 'visit_datetime (form.meta.timeEnd)',
        },
        {
          name: 'Visit type',
          def: 'Which visit-type form was submitted.',
          field:
            'form_name (form.@name) -- one of: "ANC Visit ", "Post delivery visit", "1 Week Visit", "1 Month Visit", "3 Month Visit", "6 Month Visit"',
        },
        {
          name: 'Visit #',
          def: "This visit's position in the mother's own visit history, oldest first (1st, 2nd, 3rd...) -- counted per MOTHER across all her visits and visit types, not per FLW.",
          field:
            'Computed client-side (visit_number) -- not a raw pipeline field: rows are grouped by mother_case_id, sorted by visit_datetime (fallback visit_date) ascending, then 1-indexed within each group.',
        },
        {
          name: 'GPS location',
          def: "Where the FLW indicated the visit took place: the mother's home, a health facility, or other. Determines which GPS outcome logic applies (see below).",
          field:
            'where_is_the_visit_being_conducted (form.visit_location.where_is_the_visit_being_conducted) -- values: mothers_home / health_facility / other',
        },
      ],
    },
    {
      title: 'Outcome Columns & Their Logic',
      items: [
        {
          name: 'GPS outcome',
          def: "NA if the location was 'other' (GPS verification doesn't apply there), or if there was no prior-visit GPS point on record for that location type to compare against. Otherwise Pass if the visit's GPS matched the prior point on file, Fail if it didn't. Also NA when the app skipped verification on purpose: an ANC visit linked to registration (submitted the same day, form-linking rule) or build 30+'s hide_verification switch. ERROR means the location was home/health-facility with a prior GPS point on record, but the match field itself was missing -- flags a data issue worth investigating.",
          field:
            'where_is_the_visit_being_conducted (form.visit_location.where_is_the_visit_being_conducted); visit_location_has_prev_home_gps (form.gps_verification.location_check.visit_location_has_prev_home_gps); visit_location_has_prev_health_facility_gps (form.gps_verification.location_check.visit_location_has_prev_health_facility_gps); gps_visit_verification_matches (form.gps_verification.location_check.gps_visit_verification_matches); reg_date_equal_to_anc_date (form.show_verification_based_on_form_linking.reg_date_equal_to_anc_date); hide_verification (form.show_verification_based_on_flw_home_gps.hide_verification)',
        },
        {
          name: 'Distance from mother home (m)',
          def: "The same distance CommCare's own gpsOutcome threshold is based on (≤200m = Pass), rounded to the nearest meter for display. Picks the field matching GPS location (home vs health facility), same as GPS outcome. NA when the location was 'other' or there was no prior point to measure against -- i.e. whenever GPS outcome is also NA.",
          field:
            "gpsDistanceMeters(row) -- picks gps_distance_from_home_meters or gps_distance_from_health_facility_meters by where_is_the_visit_being_conducted (same fields as the GPS Verification scatter plot's X axis on the Failed Verification Analysis tab).",
        },
        {
          name: 'GPS mismatch reason',
          def: "The FLW's own single-select explanation for why a HOME GPS check failed -- NA otherwise. CommCare itself only asks this question for home-location visits where the GPS check failed and a prior point existed, so a non-blank value here already implies that. No equivalent question exists for health-facility mismatches.",
          field:
            'home_gps_mismatch_reason (form.gps_verification.location_check.select_the_reason_that_may_have_caused_the_home_location_mismatch), rendered via gpsMismatchReasonLabel() for plain words rather than the raw CommCare value.',
        },
        {
          name: 'QR outcome',
          def: "The FLW's direct answer when a value is present. If blank AND the FLW separately indicated the mother didn't have her QR code photo available at this visit, shown as 'Not available' rather than NA (it wasn't skipped -- it genuinely couldn't be done). NA otherwise.",
          field:
            'qr_code_visit_verification (form.qr_code_verification.qr_code_visit_verification); mother_has_qr_code_available (form.qr_code_verification.qr_code_scan.Does_the_mother_have__the_QR_code_photo_she_took_at_registration)',
        },
        {
          name: 'Signature outcome',
          def: "The FLW's direct answer for the mother's initial/signature verification; NA if blank.",
          field:
            'mother_initial_visit_verification (form.additional_visit_verification_block.mother_initial_visit_verification)',
        },
        {
          name: 'Mother questions outcome',
          def: "Only applicable when the form's show_mother_questions flag is '1' for this visit; the answer is shown when applicable, NA otherwise (including when the flag is '0', meaning the question block didn't apply to this visit).",
          field:
            'show_mother_questions (form.additional_visit_verification_block.show_mother_questions); mother_questions_visit_verification (form.additional_visit_verification_block.mother_questions_visit_verification)',
        },
        {
          name: 'Document photo outcome',
          def: "The verification result for the visit's document photo (from build 30, one photo per visit of whichever document the mother has: ANC card, immunization card or other); NA if blank. On earlier builds, the separate ANC card or birth certificate photo result.",
          field:
            'document_photo_outcome -- first non-blank of form.documents_verification.capture_anc_card_visit_verification / capture_immunization_card_visit_verification / capture_other_document_visit_verification / capture_birth_certificate_visit_verification (build 31+), then (earlier builds) form.additional_visit_verification_block.capture_anc_card_visit_verification / capture_birth_certificate_visit_verification',
        },
        {
          name: 'Document photo uploaded',
          def: "Yes if the FLW said a document was provided and photographed, No if not, NA when the question wasn't asked (earlier builds, or verification skipped).",
          field:
            'document_provided (form.documents_verification.document_provided_verification)',
        },
        {
          name: 'Document type',
          def: "The document the FLW selected for the photo: ANC card, Immunization card, or Other (with the FLW's own description). NA when no document was selected.",
          field:
            'document_selection (form.documents_verification.document_selection); document_other_specify (form.documents_verification.specify_the_other_document)',
        },
        {
          name: 'Final verification method(s)',
          def: "Lists every method above (GPS / QR / Signature / Mother Questions / Document Photo) that was 'attempted' for this visit -- meaning the FLW provided information for it AND it resolved to Pass, Fail, or a Pending outcome (NA / Not available / ERROR / blank don't count as an attempt). Shows 'NA' if no method was attempted.",
          field:
            'Computed client-side from the 5 outcome columns above (gpsOutcome/qrOutcome/signatureOutcome/motherQuestionsOutcome/documentPhotoOutcome) -- no raw field of its own.',
        },
        {
          name: 'Final verification outcome',
          def: 'The overall verification result recorded on the form itself -- typically Pass, Fail, or Pending Audit. This is a single value the form/reviewer sets, independent of the per-method outcomes above.',
          field:
            'visit_verification_outcome -- primary path form.verification_properties.visit_verification_outcome, fallback form.visit_verification_outcome (used on submissions where the verification_properties group is absent entirely).',
        },
        {
          name: 'Previous verification pass rate',
          def: 'For this mother, the Pass/Fail record across all her PRIOR visits only (not including the current row), shown as "X% (N)" where N is how many prior visits had a Pass/Fail final outcome. Reads "N/A (0)" for a mother\'s first visit or when no prior visit has a Pass/Fail outcome yet. Pending/blank prior outcomes don\'t count toward N.',
          field:
            "Computed client-side (prior_verification_pass_rate) from visit_verification_outcome across this mother's earlier rows (grouped by mother_case_id, ordered by visit_datetime) -- not a raw pipeline field.",
        },
      ],
    },
    {
      title: 'Color Coding',
      items: [
        { name: 'Green', def: 'Pass' },
        { name: 'Red', def: 'Fail' },
        {
          name: 'Yellow',
          def: 'Any outcome containing "Pending" (e.g. Pending Audit)',
        },
        { name: 'Grey', def: 'NA or Not available' },
        { name: 'Orange', def: 'ERROR (GPS outcome only -- see above)' },
      ],
    },
    {
      title: 'Verification Summary Tab',
      body: "The three percentages and the \"n=\" counts are computed over the eligibility-filtered visit set (see \"Which visits appear\" above), further narrowed by this tab's own FLW filter if any FLWs are selected (summaryDisplayRows), using each visit's Final verification outcome. IMPORTANT: the percentages' denominator is summary.verifiedTotal (passCount + failCount + pendingCount) -- the count of visits that actually got a Final verification outcome -- NOT summary.total (every visit in summaryDisplayRows). The two differ because visit_verification_outcome lives in CommCare's own verification_properties form group, which has ONE condition beyond the mother/FLW eligibility this dashboard already gates on: the visit must not be CommCare's own same-day registration/1-week-visit form-linking edge case (reg_date_equal_to_one_week_date == 1) -- not currently captured by any pipeline here. A visit hitting that edge case can have real GPS/QR/signature/ANC-card/birth-certificate/mother-question data (showing correctly in the per-method breakdown below and the Table tab) while still having a BLANK visit_verification_outcome, because that group was never evaluated for it -- this is CommCare's own business rule, not a dashboard bug. Using summary.total as the percentages' denominator would silently count every such visit as if it had failed, which is wrong -- confirmed via commcare_hq_mcp's get_form_questions. The tab's caption states the exact count of visits excluded this way; with the mother/FLW eligibility gate now exactly matching CommCare's own, this residual should be small and entirely attributable to that one edge case.",
      items: [
        {
          name: '% Passed Verification',
          def: 'Share of visits-that-reached-an-outcome (verifiedTotal) with Final verification outcome = Pass.',
          field:
            'visit_verification_outcome === "Pass", divided by verifiedTotal (not total).',
        },
        {
          name: '% Pending Audit',
          def: 'Share of visits-that-reached-an-outcome (verifiedTotal) with Final verification outcome = Pending Audit.',
          field:
            'visit_verification_outcome === "Pending Audit", divided by verifiedTotal (not total).',
        },
        {
          name: '% Failed Verification',
          def: 'Share of visits-that-reached-an-outcome (verifiedTotal) with Final verification outcome = Fail.',
          field:
            'visit_verification_outcome === "Fail", divided by verifiedTotal (not total).',
        },
        {
          name: 'Visits Over Time -- chart',
          def: "One bar per calendar week (Monday-aligned, UTC), stacked Passed (green, bottom) / Pending Audit (yellow) / Failed (red, top) by Final verification outcome. Same summaryDisplayRows population as the cards above it -- eligibility + exclude-registration-visits, narrowed by this tab's own FLW filter. A visit whose Final verification outcome never computed (the same CommCare-side edge case described in this section's intro) contributes to neither segment, so a week's total bar height can read lower than how many visits actually happened that week.",
          field:
            "visitsOverTimeStats -- summaryDisplayRows grouped by weekStartLabel(visit_datetime) (the Monday of that visit's week, computed client-side, not a raw pipeline field), tallied into pass/pending/fail via visit_verification_outcome. Weekly rather than daily bucketing: a 90-day lookback window would be ~90 daily bars, too dense to read as a trend.",
        },
        {
          name: 'Stacked bar chart',
          def: "One bar per verification method (GPS, QR, Signature, Mother Questions, Document Photo), showing how many visits landed Pass (green) / Pending (yellow) / Fail (red) for that specific method -- independent of the overall Final verification outcome above. A single visit can fail one method and pass another (e.g. fail GPS but pass QR), so it's counted in more than one bar. That means these counts are NOT meant to add up to the % Passed/Pending/Failed totals above -- a bar's Fail count can be, and usually is, larger than the overall Failed Verification n= at the top, since one visit's failure can show up in several bars at once. The caption above the chart states the reconciling number directly: how many visits failed at least one method vs. how many are recorded Fail overall. Hovering a segment shows a percentage alongside its count -- of THAT METHOD'S OWN row total (its own Pass+Pending+Fail, plus its grey 4th segment if it has one), NOT of the overall visit count in the filter, so a bar's own segments always sum to 100% of each other. GPS and QR have a grey 4th segment counted into their own row total (\"No location to match on\", \"Not available (QR)\"); the other 3 methods don't, so a blank/NA answer for those simply isn't counted in either the numerator or that method's denominator.",
          field:
            'Per row, per method: gpsOutcome() / qrOutcome() / signatureOutcome() / motherQuestionsOutcome() / documentPhotoOutcome() (same functions and underlying fields as the Outcome Columns section above), tallied into Pass/Pending/Fail counts. The caption reconciling number is summary.anyMethodFailCount (summaryDisplayRows where METHODS.some(m => m.getOutcome(row) === "Fail")) vs. summary.failCount (visit_verification_outcome === "Fail").',
        },
        {
          name: 'Stacked bar chart -- "No location to match on" (grey)',
          def: 'GPS-only 4th segment, after Pass/Pending/Fail. Counts visits where gpsOutcome() landed on NA -- either the visit was at a location other than the mother\'s home or a health facility (GPS verification doesn\'t apply there), or that location had no previously-saved reference point to compare against. Not tracked for the other 4 methods, since "no location to match on" is specifically a GPS concept.',
          field:
            'methodStats[gps].noMatch -- count of summaryDisplayRows where gpsOutcome(row) === "NA" (GPS method only).',
        },
        {
          name: 'Stacked bar chart -- "Not available (QR)" (grey)',
          def: "QR-only segment, after Pass/Pending/Fail. Counts visits where qrOutcome() landed on 'Not available' -- the mother didn't have her QR code photo at this visit, so nothing could be scanned. Not a Fail (nothing was attempted) and kept separate from a plain NA (which would mean no data at all). Not tracked for the other 4 methods, since this is specifically what a blank qr_code_visit_verification plus mother_has_qr_code_available = 'no' means.",
          field:
            "methodStats[qr].notAvailable -- count of summaryDisplayRows where qrOutcome(row) === 'Not available' (QR method only).",
        },
      ],
    },
    {
      title: 'Failed Verification Analysis Tab',
      body: "Reports here use the eligibility-filtered row set (mother eligibility + FLW eligibility + verification-block-present gate), further narrowed by this tab's own FLW filter if any FLWs are selected (failedAnalysisDisplayRows) -- NOT the Status/FLW filters from the Per FLW Verification View tab or the Verification Summary tab's FLW filter, which are each scoped to their own tab alone. Four sections: By FLW, GPS Verification (including Final verification pass rate by GPS distance), and Mother question fail rate.",
      items: [
        {
          name: 'By FLW -- chart',
          def: 'Every FLW with at least one failed visit (Final verification outcome = Fail), ordered most failed visits first. Each name\'s bar label includes that FLW\'s actual distinct failed-visit count in parentheses, e.g. "jdoe (7)". One bar segment per failed visit -- segments always sum to exactly that count.',
          field:
            'Computed client-side (byFlwFailureStats) from failedAnalysisDisplayRows filtered to visit_verification_outcome === "Fail", grouped by username. Not a raw pipeline field.',
        },
        {
          name: 'By FLW -- segment categories',
          def: 'Each segment is colored/grouped by that specific visit\'s exact "Final verification method(s)" combo -- the same value shown in that table column -- so a visit where both GPS and Mother Questions were attempted is its own "GPS, Mother Questions" category, distinct from a visit where only GPS was attempted. Colors are generated per distinct combo (not a fixed palette), most-common combo listed first in the legend.',
          field:
            'finalVerificationMethods(row) (same function as the table\'s "Final verification method(s)" column) used as the grouping key per visit; byFlwCombos lists every distinct combo across all FLWs, most total visits first.',
        },
        {
          name: 'GPS Verification -- scatter axes',
          def: "One dot per visit that actually ran a GPS check (only present when the visit was at the matching location type AND a reference point existed there). X is CommCare's own distance() calculation (meters) between this visit's captured GPS and the mother's registered reference point -- the SAME distance the form itself uses to decide GPS outcome. Y is the GPS accuracy (meters) of that same captured point, read from the raw geopoint string.",
          field:
            'X: gps_distance_from_home_meters / gps_distance_from_health_facility_meters (form.gps_verification.location_check.calculation_distance_from_{home,health_facility}_gps, transform: "float"). Y: parseGpsAccuracyMeters(gps_normalized_location) -- index 3 of the raw "lat lon altitude accuracy" geopoint string (form.gps_block_anc_visit.normalized_location, fallback form.gps_block_pnc_visit.normalized_location). Verified identical paths and the 200m pass/fail threshold on opp 765\'s production app.',
        },
        {
          name: 'GPS Verification -- dot color (Pass / Fail)',
          def: "Green = Pass (≤200m), red = Fail (>200m). Colored from the form's own gps_visit_verification_matches value for that visit (same field the GPS outcome column uses) -- not re-derived from distance here, so the chart stays correct even if the form's threshold logic ever changes. A visit is only plotted if BOTH distance and accuracy are available -- one without the other is dropped rather than plotted with a guessed value.",
          field: 'gps_visit_verification_matches === "yes" ? Pass : Fail',
        },
        {
          name: 'GPS Verification -- hover tooltip',
          def: 'Hovering a dot shows the distance, accuracy, and which FLW submitted that visit.',
          field:
            'Each scatter point carries username alongside {x, y}; a custom Chart.js tooltip.callbacks.label reads it back out. Same username field as the FLW ID column.',
        },
        {
          name: 'Final verification pass rate by GPS distance -- chart',
          def: "Tests whether a visit farther from the reference point is less likely to be verified OVERALL, not whether it fails the GPS check itself -- plotting the GPS-specific outcome against this same distance would be circular, since that outcome IS a <=200m/>200m rule on this distance. Bars are the Final verification outcome's pass rate (same verifiedTotal denominator as the Verification Summary tab's cards -- a visit whose outcome was never computed doesn't count as a fail), bucketed by GPS distance into 200m-wide bins out to 6,000m, then one 6,000-10,000m bucket and one 10,000m+ bucket (the latter specifically isolates a cluster of ~55-66km outliers from the single-digit-km stragglers rather than averaging them together). A bucket only appears if at least one visit falls in it, so sparse ranges don't pad the chart with empty bars.",
          field:
            'gpsDistancePassRateStats -- failedAnalysisDisplayRows grouped by gpsDistanceBucketLabel(distance), where distance is the same gps_distance_from_home_meters/gps_distance_from_health_facility_meters pair the scatter plot above uses. Pass rate per bucket is pass / (pass + fail + pending) on visit_verification_outcome.',
        },
        {
          name: 'Final verification pass rate by GPS distance -- Other location / No prior GPS bars',
          def: '"Other location" (grey bar) is every visit where where_is_the_visit_being_conducted = \'other\' -- no location type has a GPS reference point to measure against. "No prior GPS (first visit)" (grey bar) is a visit at the mother\'s home or a health facility where no prior point existed yet for that location -- the same gate gpsOutcome() uses to return NA. Both are appended after the distance buckets for direct comparison, not distance values themselves.',
          field:
            "Same locType/hasPrevGps branching as gpsOutcome(): where_is_the_visit_being_conducted === 'other' -> 'Other location'; else visit_location_has_prev_home_gps/visit_location_has_prev_health_facility_gps === 'no' -> 'No prior GPS (first visit)'.",
        },
        {
          name: 'Home GPS mismatch reasons -- chart',
          def: 'One bar per answer option the FLW could pick for why a home GPS check mismatched (Previously saved location was incorrect / Mother has moved to a new home / App or GPS issue / Other (specify)), counting how many failed home visits gave that reason. Only shown for home checks -- the form has no equivalent reason question for health-facility mismatches.',
          field:
            "homeGpsMismatchReasonStats -- failedAnalysisDisplayRows grouped by home_gps_mismatch_reason (presence of a value already implies 'home location, GPS check failed, prior point existed', per the form's own relevant condition on that question), counted per the 4 known option values in a stable order, with any unrecognized value appended rather than dropped.",
        },
        {
          name: 'Document photo outcome -- photo audit',
          def: "Where reviewers have audited the visit's photo(s) in the Labs photo audit, the document photo outcome is their decision (Fail if any photo failed or was marked duplicate/fake, Pass if every photo passed) instead of the form's own Pending Audit. The Final verification outcome changes only for visits the form left at Pending Audit: a visit that passed GPS is Pass whatever its photo audit says, because the form itself gives Pass whenever GPS matched. On a Pending Audit visit the photo is the fallback for GPS: a failed photo makes the Final verification outcome Fail, and a passed photo makes it Pass, even when the GPS check failed. Photos not yet reviewed leave the outcome as it was. The Photo audit column says what was found.",
          field:
            'pipeline photo_audits_prod (labs_audits source): xform_id matched to form_instance_id; n_pass, n_fail, n_duplicate_fake, n_pending. Human decisions only. Applied in applyPhotoAudit().',
        },
        {
          name: 'Failed GPS visits per day -- charts',
          def: 'First chart: one bar per day of visits whose GPS check failed, with the part where the FLW reported an app or GPS issue shown separately. Second chart: the same failed visits by reason -- mother home not within 200m, within 20m of the FLW home, or both (build 30 and later); older builds and health facility checks show as Not classified.',
          field:
            'gpsFailsByDay over failedAnalysisDisplayRows where gpsOutcome() = Fail. Issue reported = calibration_properties.reported_app_gps_issue = 1, or the reason question answered app_or_gps_issue. Reason from home_gps_within_range / flw_home_gps_within_range / gps_fail_category (form.gps_verification.location_check).',
        },
        {
          name: 'GPS results and home calibration by FLW -- table',
          def: "One row per FLW, sorted by GPS fail rate, highest first. GPS checks = visits where the form recorded a GPS result (pass, fail or unverifiable) and verification wasn't skipped on purpose. Unverifiable % and Failed % are of those checks. The three 'Fails' columns split that FLW's failed checks by reason: too close to the FLW's own home (within 20m), too far from the mother's home location (not within 200m), or both. Fails from older app versions and health facility checks have no recorded reason, so the three can total under 100%. Then the home calibration columns: Calibration on (Yes once the FLW has submitted a calibration reading, or any visit carries a calibration status), Forms with app/GPS issue reported, Calibration forms (calibration readings from the FLW Home GPS Calibration form, not the initial home-location capture) and Calibration area (diagonal in meters of the smallest box around those readings' GPS points, needs 2 or more).",
          field:
            'gpsFlwRows, merging gpsFailRateByFlw -- gps_visit_verification_matches (yes / no / unverifiable) over failedAnalysisDisplayRows, skipping linkedToRegistration() and hide_verification = 1; reason from gpsFailKind() (home_gps_within_range, flw_home_gps_within_range, gps_fail_category) -- and gpsCalibrationByFlw -- calib_status (form.calibration_properties.calib_status), reportedAppGpsIssue(), and the FLW Home GPS Calibration readings (flw_calibration_prod).',
        },
        {
          name: 'GPS Map -- FLW home calibration points',
          def: "A house marker per FLW home GPS capture, with a faint ring the size of its GPS accuracy, colored by FLW like the rest of the map. The larger house is the FLW's initial home-location capture; smaller ones are calibration readings. The 'Hide FLW home calibration results' checkbox removes the calibration readings only -- the initial capture always stays.",
          field:
            'pipeline flw_calibration_prod (cchq_forms, form FLW Home GPS Calibration): home_gps_point = form.gps_capture.normalized_location (lat lon altitude accuracy), submissions where confirm_that_you_are_at_your_own_home is not no_i_am_not_at_home. A reading is a calibration reading when form.capture_count.round_number_optional or round_number_required is filled; the initial capture has neither.',
        },
        {
          name: 'Mother question fail rate -- chart',
          def: "Every question from the 14-question spot-check bank that's been asked at least once across the current filter, ordered highest fail rate first. Each bar is stacked Correct (green) / Incorrect (red); the label includes the fail rate % and the response count (n=) it's based on.",
          field:
            'Computed client-side (motherQuestionFailRateStats) over failedAnalysisDisplayRows -- not a raw pipeline field on its own, built from mother_q_pick_1..4 and mother_q_score_1..14.',
        },
        {
          name: 'Mother question fail rate -- right/wrong/not-asked logic',
          def: "A question only counts toward a visit's tally when it was actually one of that visit's 4 random picks. CommCare's own score_qN calc is 0 for BOTH \"answered wrong\" AND \"wasn't picked this visit\" -- the form conflates the two -- so gating on the picks (not on asked_qN) is what makes right/wrong/not-asked-this-visit unambiguous. asked_qN was deliberately NOT used for this: it's a rolling case property that stays 'yes' on every later visit once a question has ever been asked (until a reset cycle clears it), so it would misreport \"wrong\" on visits that didn't re-ask the question at all.",
          field:
            'mother_q_pick_1..4 (form.additional_visit_verification_block.verification_page.random_test_setup_page.random_test_setup.pick_1..4 -- each holds a question key like "q1" when that slot was used this visit) gates whether mother_q_score_1..14 (…random_test_setup.expected_answer.score_q1..14, transform: "float", 1 = correct / 0 = incorrect) counts for that visit. Shared path across all 6 visit-type forms.',
        },
        {
          name: 'Mother question fail rate -- hover for exact question wording',
          def: "Hovering a question name on the chart's left-hand axis shows that question's exact wording as asked on the form, via the browser's own tooltip. The short name shown as the axis label (e.g. \"Baby's father's name\") is a paraphrase for chart readability -- the hover text is the real question text.",
          field:
            "QUESTION_TEXT[key] -- hardcoded per question key, read from each question_N_* field's own \"**Question**:\" label in the CommCare app (random_test_question_bank group inside additional_visit_verification_block.verification_page.random_test_setup_page), with only that markdown prefix and an internal line break stripped for display. Verified identical wording on both the ANC Visit and 1 Week Visit forms. Chart.js has no built-in hover tooltip for axis tick labels, so this is implemented via the chart's onHover callback: it checks whether the cursor is in the y-axis label gutter (left of chartArea) and which row (an even split of chartArea's height, one per plotted question) it's over, then sets the canvas element's native title attribute to that row's text -- cleared on canvas onMouseLeave.",
        },
      ],
    },
    {
      title: 'GPS Map Tab',
      body: 'Plots one "chain" per mother on a Mapbox GL map (window.ConnectMap.createMap, the same properly-licensed basemap pipeline the rest of this app uses -- NOT raw Leaflet + OpenStreetMap tiles, which this tab used at first until OSM\'s volunteer-run tile servers started blocking the traffic): a circle at her registration GPS point, fanned out with a straight line to a square at each of her visit GPS points. Each point also gets a faint shaded accuracy ring, sized to the GPS accuracy (meters) reported for that exact reading -- a bigger ring means the device was less sure of its own position, independent of whether the visit itself passed or failed GPS verification. Built from the SAME displayRows every other tab uses (eligibility + verification-block-present + exclude-registration-visits), so a visit excluded there is also absent here -- a mother whose only visit was excluded as "conducted at registration" shows just her registration circle, no squares, no lines.',
      items: [
        {
          name: 'FLW filter',
          def: "Multi-select with search, same control as the Per FLW Verification View / Verification Summary / Failed Verification Analysis tabs -- narrows the map (and its legend) to just the selected FLWs' mother chains. Independent of those other tabs' own FLW selections; picking FLWs here never affects them or vice versa.",
          field:
            'gpsMapFlwFilter state, applied to motherGpsChains to produce filteredMotherGpsChains -- a chain is kept when the filter is empty or includes chain.flwUsername.',
        },
        {
          name: "Hide visits not at mother's home",
          def: "Checkbox, off by default (shows every visit location type). When checked, drops just the non-home VISIT points from each mother's chain -- her registration point and any home visits stay on the map, only visits she categorized as 'Health facility' or 'Other' disappear (along with their connecting lines). Does not affect which mothers/chains appear, only which of a chain's visit points are drawn -- a mother whose every visit was non-home still shows her registration circle alone.",
          field:
            "gpsMapHomeOnlyFilter state. Applied inside filteredMotherGpsChains, after the FLW filter: each surviving chain's visits array is filtered to locationType === 'mothers_home' (locationType is where_is_the_visit_being_conducted, carried onto each visit object in motherGpsChains). flwUsername/color are resolved upstream from the chain's full, unfiltered visit list, so a chain's color never changes when this toggle flips.",
        },
        {
          name: 'Registration point (circle)',
          def: 'The GPS location captured on the Register Mother form itself, at registration time. Hovering shows the mother ID, the registration datetime, how the FLW categorized the REGISTRATION location (Home / Health facility / Other), the FLW, and (when present) the GPS accuracy of that reading.',
          field:
            "motherRegistrationGps[mother_case_id] -- pipeline mother_registration_prod, field home_gps OR health_facility_gps (case.properties.home_gps / case.properties.health_facility_gps -- mutually exclusive siblings on the Register Mother form, gated on registration_location_type being 'home' vs 'health_facility' respectively; the GPS-outcome distance calculations compare a VISIT's location against whichever one the mother's registration actually populated). Raw geopoint string, parsed client-side via parseGpsLatLon (indices 0/1 of \"lat lon altitude accuracy\" -- same string format as gps_normalized_location, parsed by parseGpsAccuracyMeters for index 3 elsewhere on this dashboard). The tooltip's datetime comes from the same pipeline's registration_datetime field (case.date_opened -- a built-in CommCare Case API v2 attribute, not a custom property). The tooltip's location comes from registration_location_type (case.properties.where_is_the_registration_being_conducted -- the Register Mother form's own \"Where is the registration being conducted?\" answer, rendered via registrationLocationTypeLabel() since it uses a DIFFERENT value vocabulary -- home/health_facility/others -- than a visit's own where_is_the_visit_being_conducted). A mother registered at 'others' has neither GPS field populated (CommCare never captured one) and plots no circle -- a real data gap, not a bug.",
        },
        {
          name: 'Visit points (squares)',
          def: "Every visit still in the current filter, for this mother. Hovering shows the visit type/number, its datetime, how the FLW categorized the visit location (Home / Health facility / Other -- see locationTypeLabel()), the mother ID, the FLW, and (when present) the GPS accuracy of that reading. A visit with no parseable GPS plots nothing (not a point at the origin) -- quietly dropped, not shown as an error, since that's governed by the same verification-block-present gate as the rest of the dashboard.",
          field:
            "gps_normalized_location per row (same field the GPS Verification scatter plot on the Failed Verification Analysis tab reads for its X-axis companion fields), parsed via parseGpsLatLon. Location type is where_is_the_visit_being_conducted (same field as the Table tab's 'GPS location' column and gpsOutcome()/gpsDistanceMeters(), carried onto the visit object as locationType), rendered via locationTypeLabel() for a plain-words tooltip rather than the raw CommCare value. Mother ID in the tooltip is chain.motherCaseId (the same chain the point belongs to), not a per-visit field.",
        },
        {
          name: 'Accuracy rings',
          def: "A faint shaded circle around every registration point and visit point, radius equal to that exact reading's GPS accuracy in meters -- device-reported uncertainty in its own position, not a pass/fail signal and not the same thing as the 200m GPS-match distance used elsewhere on this dashboard. A point with no accuracy value on its raw geopoint draws no ring (just the circle/square marker). Purely visual -- not filterable, not part of any pass/fail computation.",
          field:
            'parseGpsAccuracyMeters(gps_normalized_location) for visits / parseGpsAccuracyMeters(home_gps or health_facility_gps) for registration -- index 3 of the same raw "lat lon altitude accuracy" geopoint string parseGpsLatLon reads indices 0/1 of. Rendered as an approximated circle polygon (makeGeoCirclePolygon, ~48-sided, flat-earth per-degree conversion) in a single GeoJSON fill layer (gps-map-accuracy), colored per-feature by the same chain color as its marker, added UNDER the lines layer so lines and DOM markers draw on top of it. Mapbox GL\'s built-in circle layer type was not used because its radius is in screen pixels, not ground meters, so it can\'t hold a fixed real-world size across zoom levels the way \"accuracy was 12m\" requires.',
        },
        {
          name: 'Lines',
          def: "One line per visit, drawn straight from that mother's registration point to that visit's point -- a fan/star shape out of the registration point, not a chronological path connecting visit to visit in sequence. A mother with no registration point on file shows her visit squares with no lines at all.",
          field:
            "A single GeoJSON LineString source/layer (ConnectMap.setSource + a line layer, line-color data-driven per feature via ['get', 'color']) -- not one Mapbox layer per line.",
        },
        {
          name: 'FLW color',
          def: 'Every point and line for a mother\'s whole chain (registration circle, all her visit squares, all her lines) is colored by one FLW -- the FLW who conducted her EARLIEST visit still in the current filter (not necessarily her true first-ever visit, if an earlier one was filtered out). A mother with no visits in the filter (registration circle only) has no FLW to color by and shows as "unknown" in the legend. The color itself is a deterministic hash of the username into a fixed 10-color palette (d3\'s category10), NOT an index into the currently-visible FLW list -- so a given FLW keeps the same color across every filter combination, rather than reassigning colors whenever the visible FLW set changes.',
          field:
            'flwMapColor(username) -- FNV-ish char-code hash mod 10, indexing FLW_MAP_COLORS. Legend above the map lists every distinct FLW color actually in view (after the FLW filter above), sorted alphabetically.',
        },
      ],
    },
    {
      title: 'UAT Comparison Tab',
      body: "Per FLW, compares TWO INDEPENDENT GPS metrics -- different underlying series, each with its own sample-size-matching unit, not the same series' mean vs. median. Built from enrichedRows (FLW eligibility, same population as every other tab) rather than displayRows, because displayRows already drops every pre-UAT visit via the verification-block-present gate -- exactly the split this tab compares across. Both metrics gate UAT-vs-pre-UAT by hasVerificationData(row) on the VISIT being measured TO (the later point in a pair), same gate displayRows uses. Neither metric consults the exclude-registration-visits toggle above -- that toggle is about what counts as a distinct follow-up visit for the rest of the dashboard; these two series deliberately use the full physical GPS chain regardless, registration point included.",
      items: [
        {
          name: "Exclude visits not at mother's home",
          def: "Checkbox, ON by default -- a visit the FLW categorized as 'Health facility' or 'Other' isn't comparable GPS behavior for either metric (there's no fixed reference point to judge whether she traveled far or clustered visits suspiciously close together), so both metrics exclude it from the UAT side by default. Pre-UAT visits are NEVER excluded by this toggle, even when it's on -- where_is_the_visit_being_conducted is part of the verification block and simply doesn't exist on pre-UAT submissions, so there's no location-type answer to check; only a visit with an EXPLICIT non-home answer gets excluded. Unchecking includes every UAT location type too. Independent of the GPS Map tab's own home-only toggle -- each tab keeps its own state.",
          field:
            "uatHomeOnlyFilter state (default true). Applied as an early return inside BOTH of uatComparisonStats' row-processing passes -- Pass 1 (Revisit Dist, keyed by mother) and Pass 2 (Metres/Visit, keyed by FLW+day) -- guarded as `row.where_is_the_visit_being_conducted && row.where_is_the_visit_being_conducted !== 'mothers_home'` (the truthy check is load-bearing: without it, every pre-UAT row -- where this field is undefined -- would satisfy `!== 'mothers_home'` and get silently dropped, emptying every pre-UAT column). Does not affect uatActiveDaysByFlw (the reference-only 'UAT active days' column), which counts all UAT activity regardless of location type.",
        },
        {
          name: 'Revisit Dist (mean) -- distance_from_prev_visit_m',
          def: 'The haversine (great-circle) distance, in meters, between a mother\'s visit and the PREVIOUS point in her chain -- and her chain now starts at her REGISTRATION point, not her first visit, so her first visit has a real distance (from registration) rather than always being null. Spans her whole LOADED history (within the 90-day visit-pipeline lookback) and every visit-type form, not reset at the UAT boundary or at a form-type change (her 1 Week Visit\'s "previous point" can be her ANC Visit, or her registration if the ANC Visit was itself her first) -- but a mother active longer than 90 days has an incomplete chain, since her oldest visits are never fetched.',
          field:
            "Computed client-side in the same per-mother group-and-sort pass as visit_number/prior_verification_pass_rate (enrichedRows), seeded with parseGpsLatLon(motherRegistrationGps[mother_case_id]) instead of null before the first visit. Uses meta_location (form.meta.location, CommCare's own standard per-submission GPS stamp -- NOT gps_normalized_location, which is part of the verification block and blank on pre-UAT submissions). haversineMeters() reimplements the pipeline engine's own lag_haversine window-function math client-side, because that operation only chains WITHIN one cchq_forms pipeline (one visit-type form) and this template reads 12 separate per-form pipelines -- a mother's chain needs to cross form-type boundaries.",
        },
        {
          name: 'Revisit Dist -- sample-size unit: distinct mothers',
          def: 'Matched by MOTHER, not day or raw visit count -- the statistically honest choice here, since one mother\'s own consecutive-visit distances are correlated with each other (her location is roughly fixed) in a way distances for a DIFFERENT mother are not. A mother counts toward a FLW\'s n the moment she has >=2 total GPS points reaching into that period (registration + 1 visit, or visit + visit) -- i.e. she contributes >=1 real distance value. "Prior window" ordering uses each pre-UAT mother\'s own LATEST qualifying visit date (a mother isn\'t a single point in time the way a day is, so her most-recent contributing visit stands in for "how close to UAT start do we last see her").',
          field:
            'uatMothers = distinct mother_case_id with >=1 UAT-gated distance value (revisitUatN). preUatBuckets keyed by mother_case_id, {weight: 1, values: [...], recencyKey: her latest pre-UAT visit_datetime}. Fed into the shared compareToPreUat() helper (see below) with targetWeight = revisitUatN.',
        },
        {
          name: 'Metres/Visit (median) -- within-day consecutive-visit distance',
          def: "A COMPLETELY DIFFERENT series, independent of mother identity: on any day this FLW had 2+ visits (to any mothers), the haversine distance between consecutive visits in TIME-OF-DAY order that day. Directly answers \"how far is she actually traveling between visits on a day she saw several mothers\" -- the same question the GPS Map tab answers visually, now as a trackable number. A day with exactly 1 pre-UAT visit followed by 1 UAT visit is a boundary artifact, not a true multi-visit day for either period, so it's dropped rather than attributed to one side (checked separately per period's own visit count that day, not the day's raw total).",
          field:
            "Computed client-side (not part of enrichedRows): rows grouped by username+day (visit_datetime sliced to 10 chars), sorted by full visit_datetime, consecutive pairs haversineMeters()'d via meta_location/parseGpsLatLon. A pair's distance is gated UAT/pre-UAT by the ARRIVING (later) visit's hasVerificationData(); a day only contributes if it has >=2 visits of that SAME gate value.",
        },
        {
          name: 'Metres/Visit -- sample-size unit: visits on a multi-mother day',
          def: 'Matched by DAY (since within-day correlation IS the thing this metric measures), but the TARGET is a VISIT count, not a day count -- a day is never split, so the achieved sample can slightly overshoot the target rather than land on it exactly. "Prior window" takes pre-UAT multi-visit days most-recent-first, accumulating their visit counts until the target is reached/passed; "20-sample avg" does the same in 20 independent random day-orderings.',
          field:
            "visitUatN = sum of this FLW's UAT-gated visit counts across her UAT multi-visit days. preUatBuckets keyed by day, {weight: that day's pre-UAT visit count, values: that day's pre-UAT-gated distances, recencyKey: the day string}. Fed into compareToPreUat() with targetWeight = visitUatN.",
        },
        {
          name: 'compareToPreUat() -- shared prior-window / 20-sample logic',
          def: 'One generic comparison, used by BOTH metrics above (they differ only in what a "bucket" is and what it "weighs"). Prior window: buckets ordered most-recent-first by recencyKey, accumulated until the target weight is reached/passed. 20-sample avg: 20 independent random full shuffles of the bucket list, each accumulated the same way, then the 20 draws\' own mean/median/achieved-weight are each averaged into one number. For Revisit Dist every bucket (a mother) weighs 1, so "accumulate until weight reaches target" is exactly "take N mothers" -- the mother-count case is a special case of the same accumulation logic, not a separate code path.',
          field:
            'function compareToPreUat(preUatBuckets, targetWeight) -- shared by the Revisit Dist (mother-keyed) and Metres/Visit (day-keyed) computations.',
        },
        {
          name: 'UAT active days (reference only)',
          def: 'Simple count of calendar days during UAT on which this FLW had ANY visit at all -- no longer the sampling basis for either metric (it was, in an earlier version of this tab; both metrics now use their own more directly-matched unit -- see above). Kept as general context for how active this FLW has been in UAT.',
          field:
            "uatActiveDaysByFlw -- distinct visit_datetime dates (first 10 chars) among this FLW's hasVerificationData() rows.",
        },
        {
          name: 'Insufficient pre-UAT history ( * )',
          def: "When a FLW's total available pre-UAT weight (mothers, for Revisit Dist; multi-mother-day visits, for Metres/Visit) is SMALLER than her own UAT count for that metric, a same-size sample isn't possible. That metric's two pre-UAT cells fall back to all of her available pre-UAT data instead (becoming identical to each other), flagged with an asterisk after the figure. The two metrics flag independently -- a FLW can be insufficient on one and fully sampled on the other.",
          field:
            "insufficientHistory flag, computed separately per metric: total pre-UAT bucket weight < that metric's targetWeight.",
        },
        {
          name: 'Per-FLW Method Pass Rates -- table',
          def: "Below the comparison table: one row per FLW, one column per verification method plus Overall, Revisit Dist, and Metres/Visit, meant to be read ACROSS a row -- an FLW who's red straight across is persistently weak everywhere (more suspicious), one who's red in a single column likely has an isolated, sporadic issue there. Sorted worst Overall pass rate first. Pass-rate color bands: green >75%, yellow 50-75%, red <50%, grey = no attempted visits for that method. QR/Signature/Mother Questions/Document Photo cells show their attempted-visit count in parentheses next to the rate (e.g. \"80% (n=10)\") -- not shown when the cell is NA, since there's nothing to count. GPS and Overall don't show n= inline (GPS's home/facility split is in its tooltip instead; Overall's n is just Visits).",
          field:
            "perFlwMethodStats -- displayRows (eligibility + exclude-registration-visits, same population as the Verification Summary/Table tabs) grouped by username, tallied per method via the shared tallyOutcomes() helper (same Pass/Fail/Pending/\"other\" categorization the Summary cards and per-method chart use). Revisit Dist/Metres per Visit columns read directly from uatComparisonStats via a username lookup (uatStatsByUsername), so they show the same FLW's UAT value as the table above -- but colored on the ABSOLUTE value itself (revisitDistColorClass()/metresPerVisitColorClass()), not on whether it moved up or down from that FLW's own pre-UAT baseline the way the table above does (uatVerdict()). No arrow here, since there's no before/after being compared, just a value against a fixed threshold.",
        },
        {
          name: 'Per-FLW Method Pass Rates -- Overall column',
          def: "This FLW's Final verification outcome pass rate, using the SAME fixed verifiedTotal-based logic as the Summary tab's cards (see Verification Summary Tab section above) -- divided by scored visits only, not every visit with the block present. The hover tooltip states how many of this FLW's visits never reached an overall outcome at all.",
          field:
            "tallyOutcomes(rows, row => row.visit_verification_outcome) -- 'other' in that tally is exactly the visits CommCare's verification_properties group was never relevant for (see Verification Summary Tab section above for why).",
        },
        {
          name: 'Per-FLW Method Pass Rates -- Revisit Dist / Metres per Visit color bands',
          def: "Revisit Dist: green <200m, yellow 200-999m, red >=1000m (lower is better -- a mother's home doesn't move, so a large distance to her own previous point is the concerning direction). Metres/Visit: red <100m, yellow 100-500m, green >500m (higher is better here -- a small distance between consecutive visits to DIFFERENT mothers on a multi-mother day is the clustering/suspicious direction). Deliberately NOT borrowed from mbw_auditing_v6's thresholds for its similarly-named metrics -- that dashboard's \"Meter/Visit\" is the median of the same same-mother revisit-distance series as its own Revisit Dist, not this dashboard's multi-mother-day clustering metric, so the numbers aren't a valid reference point here.",
          field:
            'revisitDistColorClass(u.revisitUatMean) / metresPerVisitColorClass(u.visitUatMedian) -- both read the same UAT value shown in the cell, not any pre-UAT comparison.',
        },
        {
          name: 'Per-FLW Method Pass Rates -- GPS cell tooltip',
          def: "Beyond the overall GPS pass rate: a home-vs-health-facility breakdown (the two locations have different reference points, so a problem in one doesn't imply a problem in the other), and this FLW's single most common home-GPS-mismatch reason (from the Failed Verification Analysis tab's own breakdown, just scoped to one FLW instead of the whole program).",
          field:
            "gpsHome/gpsFacility (tallyOutcomes() filtered by where_is_the_visit_being_conducted before calling gpsOutcome), topMismatchReason/topMismatchReasonCount (mode of home_gps_mismatch_reason across this FLW's rows).",
        },
        {
          name: 'Per-FLW Method Pass Rates -- Mother Questions cell tooltip',
          def: "Beyond this FLW's own pass rate: the program-wide spot-check fail rate across all FLWs and all 14 questions, for an at-a-glance 'this FLW vs. everyone' comparison.",
          field:
            "programMotherQStats -- correct/incorrect summed across every row of motherQuestionFailRateStats (the same per-question stats the Failed Verification Analysis tab's chart uses), rolled up into one percentage.",
        },
      ],
    },
    {
      title: 'Audit Queue Tab',
      body: "Visits that still need a reviewer: Final verification outcome = Pending Audit AFTER the Labs photo audit results are applied (a visit whose photos have all been reviewed in Labs moves to Pass or Fail and drops off this list). Same population as the Verification Summary tab (displayRows: eligible FLW + eligible mother + exclude-registration-visits + app version filter), so the Pending Audit count here matches the Summary tab's Pending Audit card.",
      items: [
        {
          name: 'Days waiting',
          def: "Whole days from the visit's own date/time to now (the viewer's clock). The visit pipelines only load the last 90 days, so a visit older than that can't appear here even if it was never audited.",
          field:
            'visitAgeDays(row) -- floor((now - Date.parse(visit_datetime || visit_date)) / 1 day)',
        },
        {
          name: 'Age buckets',
          def: '0-3, 4-7, 8-14 and 15+ days. Click a bucket to limit the visit list to it; click it again to clear.',
        },
        {
          name: 'Photo audit status',
          def: '"Photo not audited yet" = the document photo is pending and no Labs photo audit exists for this visit. "Partly reviewed" = an audit exists but at least one photo is still undecided (counts shown). "No photo to audit" = the visit is pending on another method (e.g. Signature), so a photo audit cannot clear it. A reviewer decision on every photo takes a photo-pending visit out of the queue.',
          field:
            'pipeline photo_audits_prod, matched on xform_id = form_instance_id (photoAuditByForm)',
        },
        {
          name: 'Pending method(s)',
          def: 'Which verification methods on the visit are themselves still Pending (usually Document Photo), i.e. why CommCare set the visit to Pending Audit.',
          field: 'METHODS whose outcome contains "Pending"',
        },
        {
          name: 'Audit document photos buttons',
          def: "Creates a Labs photo audit of every document photo not yet in a Labs audit (visits from 2026-10-20, when document photos began, to today): one audit with every FLW's photos (All FLWs), or one per FLW. Same photo paths, CommCare HQ photo source and tag format as the Solina indicator report's per-worker photo audit button, plus app build 31's single document photo question (documents_verification/capture_document_photo). Photos already in an earlier Labs audit are skipped (exclude_prior_audited, the Create Audit page's \"Exclude images already audited\"), so a repeat click only builds new photos. The per-FLW table shows each FLW's backlog: photos not in any audit (document provided, no Labs audit record), photos in an audit but not yet reviewed (n_pending > 0), and visits still Pending Audit. Building runs in the background and can take a while.",
          field:
            'actions.createAudit -- granularity combined (all FLWs) or per_flw; audit_type date_range; image_audits = the 7 document photo paths (6 from earlier builds + build 31 capture_document_photo)',
        },
        {
          name: 'By FLW table',
          def: "One row per FLW with any pending visit, oldest wait first: pending count, oldest wait, how many are over 7 days, how many have a pending photo with no Labs photo audit, and the FLW's pending visits by visit type.",
        },
      ],
    },
  ];

  // --- Audit Queue tab ---------------------------------------------------
  // Visits whose Final verification outcome is still Pending Audit after the
  // Labs photo audit overlay (applyPhotoAudit) -- the reviewer backlog. Uses
  // displayRows, the same population as the Verification Summary cards.
  var AUDIT_AGE_BUCKETS = [
    { key: 'd0_3', label: '0-3 days', min: 0, max: 3, color: '#22c55e' },
    { key: 'd4_7', label: '4-7 days', min: 4, max: 7, color: '#eab308' },
    { key: 'd8_14', label: '8-14 days', min: 8, max: 14, color: '#f97316' },
    { key: 'd15', label: '15+ days', min: 15, max: Infinity, color: '#ef4444' },
  ];
  var AUDIT_LIST_LIMIT = 300;

  function visitAgeDays(row) {
    var iso = row.visit_datetime || row.visit_date;
    if (!iso) return null;
    var t = Date.parse(iso);
    if (isNaN(t)) return null;
    return Math.max(0, Math.floor((Date.now() - t) / 86400000));
  }

  function auditAgeBucketKey(age) {
    if (age === null) return null;
    for (var i = 0; i < AUDIT_AGE_BUCKETS.length; i++) {
      var b = AUDIT_AGE_BUCKETS[i];
      if (age >= b.min && age <= b.max) return b.key;
    }
    return null;
  }

  function pendingMethodLabels(row) {
    var out = [];
    METHODS.forEach(function (m) {
      var v = m.getOutcome(row);
      if (typeof v === 'string' && v.indexOf('Pending') !== -1)
        out.push(m.label);
    });
    return out.length > 0 ? out.join(', ') : 'None flagged';
  }

  function visitTypeLabel(row) {
    return (row.form_name || 'Unknown').trim();
  }

  var _auditBucket = React.useState(null);
  var auditBucketFilter = _auditBucket[0];
  var setAuditBucketFilter = _auditBucket[1];

  var auditQueue = React.useMemo(
    function () {
      var verifiedTotal = 0;
      var rows = [];
      displayRows.forEach(function (row) {
        var o = row.visit_verification_outcome;
        if (o === 'Pass' || o === 'Fail' || o === 'Pending Audit')
          verifiedTotal += 1;
        if (o !== 'Pending Audit') return;
        var age = visitAgeDays(row);
        var audit = photoAuditByForm[row.form_instance_id];
        var pm = pendingMethodLabels(row);
        var photoPending = pm.indexOf('Document Photo') !== -1;
        rows.push(
          Object.assign({}, row, {
            age_days: age,
            age_bucket: auditAgeBucketKey(age),
            audit_status: audit
              ? 'Partly reviewed (' + (row.photo_audit_summary || '') + ')'
              : photoPending
                ? 'Photo not audited yet'
                : 'No photo to audit',
            has_audit: !!audit,
            photo_needs_audit: photoPending && !audit,
            not_photo: !photoPending && !audit,
            pending_methods: pm,
          }),
        );
      });
      rows.sort(function (a, b) {
        var aa = a.age_days === null ? -1 : a.age_days;
        var bb = b.age_days === null ? -1 : b.age_days;
        return bb - aa;
      });

      var bucketCounts = {};
      AUDIT_AGE_BUCKETS.forEach(function (b) {
        bucketCounts[b.key] = 0;
      });
      var byFlw = {};
      var visitTypes = {};
      var over7 = 0;
      var notAudited = 0;
      var notPhoto = 0;
      rows.forEach(function (r) {
        if (r.age_bucket) bucketCounts[r.age_bucket] += 1;
        if (r.age_days !== null && r.age_days > 7) over7 += 1;
        if (r.photo_needs_audit) notAudited += 1;
        if (r.not_photo) notPhoto += 1;
        var vt = visitTypeLabel(r);
        visitTypes[vt] = true;
        var u = r.username || 'Unknown';
        if (!byFlw[u])
          byFlw[u] = {
            username: u,
            count: 0,
            oldest: null,
            over7: 0,
            notAudited: 0,
            byType: {},
          };
        var f = byFlw[u];
        f.count += 1;
        if (r.age_days !== null && (f.oldest === null || r.age_days > f.oldest))
          f.oldest = r.age_days;
        if (r.age_days !== null && r.age_days > 7) f.over7 += 1;
        if (r.photo_needs_audit) f.notAudited += 1;
        f.byType[vt] = (f.byType[vt] || 0) + 1;
      });
      var flws = Object.keys(byFlw)
        .map(function (k) {
          return byFlw[k];
        })
        .sort(function (a, b) {
          return (b.oldest || 0) - (a.oldest || 0) || b.count - a.count;
        });

      return {
        rows: rows,
        total: rows.length,
        verifiedTotal: verifiedTotal,
        oldest: rows.length > 0 ? rows[0].age_days : null,
        over7: over7,
        notAudited: notAudited,
        notPhoto: notPhoto,
        bucketCounts: bucketCounts,
        flws: flws,
        visitTypes: Object.keys(visitTypes).sort(),
      };
    },
    [displayRows, photoAuditByForm],
  );

  var auditListRows = React.useMemo(
    function () {
      if (!auditBucketFilter) return auditQueue.rows;
      return auditQueue.rows.filter(function (r) {
        return r.age_bucket === auditBucketFilter;
      });
    },
    [auditQueue, auditBucketFilter],
  );

  // --- Document photo audit buttons (Audit Queue tab) ----------------------
  // Same request as the Solina indicator report's per-worker photo audit
  // button (same photo paths plus build 31's capture_document_photo, CommCare
  // HQ photo source and tag format), so a
  // per-FLW audit made here lines up with the ones made there. The all-FLWs
  // button sends granularity 'combined' -- the Create Audit page's "One audit
  // for all selected opportunities". Both cover the chosen number of days
  // ending today, and a reviewer passes or fails each photo under Audits.
  var PHOTO_AUDIT_PATHS = [
    'documents_verification/capture_photo_of_last_antenatal_care_visit_documentation',
    'documents_verification/capture_photo_of_immunization_card',
    'documents_verification/capture_photo_of_other_document',
    'documents_verification/capture_birth_certificate_anc_visit',
    'additional_visit_verification_block/capture_anc_card_anc_visit',
    'additional_visit_verification_block/capture_birth_certificate_anc_visit',
    // App build 31+ (V3): one photo question for every document type.
    'documents_verification/capture_document_photo',
  ];
  var PHOTO_AUDIT_SOURCE = 'commcare_hq';
  var PHOTO_AUDIT_TITLE = 'Document photo audit';
  // Mother and baby name under each photo (Asana 1220782360458914). Visit
  // forms keep the mother as entity_name = "Name - phone": keep_before_last
  // shows the name only. display_baby_name is not on ANC visits.
  var PHOTO_AUDIT_CONTEXT = [
    {
      label: 'Mother name',
      field_path: 'entity_name',
      keep_before_last: ' - ',
    },
    { label: 'Baby name', field_path: 'display_baby_name' },
  ];
  // Every document photo not yet in a Labs audit, from the start of photo
  // verification on opp 765 to today. exclude_prior_audited keeps a repeat
  // click to the new photos only.
  // First document photo on opp 765 is 2026-10-24 (audited) / 2026-10-29
  // (document_provided). A wider range made audit creation fail.
  var PHOTO_AUDIT_START = '2026-10-20';
  var PHOTO_AUDIT_ALL = '__all_flws__';
  var canAuditPhotos = !!(actions && actions.createAudit);

  var photoAuditDays = 'all';
  var _paState = React.useState({});
  var photoAuditState = _paState[0];
  var setPhotoAuditState = _paState[1];
  var photoAuditStreams = React.useRef({});
  React.useEffect(function () {
    return function () {
      var open = photoAuditStreams.current;
      photoAuditStreams.current = {};
      Object.keys(open).forEach(function (k) {
        if (typeof open[k] === 'function') open[k]();
      });
    };
  }, []);

  // --- Saved week audits (persist across refresh) --------------------------
  // instance.state.photo_audit_weeks[weekStart] = {status, start, end, photos,
  // tag, title, task_id, saved_at}. Written by startPhotoAudit for week
  // audits; merged with any audit sessions already linked to this run.
  var _swa = React.useState(
    (instance && instance.state && instance.state.photo_audit_weeks) || {},
  );
  var savedWeekAudits = _swa[0];
  var setSavedWeekAudits = _swa[1];
  function saveWeekAudit(weekStart, info) {
    setSavedWeekAudits(function (prev) {
      var old = prev[weekStart] || {};
      var merged = Object.assign({}, old, info);
      if (!info.photos && old.photos) merged.photos = old.photos;
      if (!info.session_id && old.session_id)
        merged.session_id = old.session_id;
      var next = Object.assign({}, prev);
      next[weekStart] = merged;
      if (typeof onUpdateState === 'function') {
        try {
          Promise.resolve(onUpdateState({ photo_audit_weeks: next })).catch(
            function () {},
          );
        } catch (e) {}
      }
      return next;
    });
  }
  var _runSessions = React.useState([]);
  var runAuditSessions = _runSessions[0];
  var setRunAuditSessions = _runSessions[1];
  React.useEffect(
    function () {
      var runId = instance && instance.id;
      if (!runId || !window.LabsAudit || !window.LabsAudit.fetchSessions)
        return;
      var alive = true;
      var oppId = Number(instance && instance.opportunity_id) || 765;
      Promise.resolve(window.LabsAudit.fetchSessions(runId, [oppId]))
        .then(function (s) {
          if (alive && Array.isArray(s)) setRunAuditSessions(s);
        })
        .catch(function () {});
      return function () {
        alive = false;
      };
    },
    [instance && instance.id],
  );
  // Audited visits per week (Monday, UTC) from pipelines.audit_sessions_by_visit
  // (labs_audits: each audited visit's audit session ids + visit date). This
  // finds audits however they were made (this tab, the Solina report, the
  // Create Audit page), so a week with any audited photos shows as audited.
  var auditedByWeek = React.useMemo(
    function () {
      var rows =
        (pipelines &&
          pipelines.audit_sessions_by_visit &&
          pipelines.audit_sessions_by_visit.rows) ||
        [];
      var by = {};
      rows.forEach(function (r) {
        var iso = String(r.audited_visit_date || r.visit_date || '').slice(
          0,
          10,
        );
        if (!iso) return;
        var t = Date.parse(iso + 'T00:00:00Z');
        if (isNaN(t)) return;
        var d = new Date(t);
        var ws = new Date(t - ((d.getUTCDay() + 6) % 7) * 86400000)
          .toISOString()
          .slice(0, 10);
        if (!by[ws])
          by[ws] = { visits: 0, sessions: {}, pending: 0, pendingSessions: {} };
        by[ws].visits += 1;
        // Photos in an audit but not yet reviewed (human n_pending).
        var rx = auditXform(r);
        var a = rx && photoAuditByForm[rx];
        var np = a ? Number(a.n_pending) || 0 : 0;
        if (np) {
          by[ws].pending += np;
          // Credit the unreviewed photo to the newest audit it is in, so the
          // "Unaudited photos" link opens the audit that still needs work.
          var newest = String(r.session_ids || '')
            .split(',')
            .map(function (s) {
              return s.trim();
            })
            .filter(Boolean)
            .sort(function (x, y) {
              return Number(y) - Number(x);
            })[0];
          if (newest)
            by[ws].pendingSessions[newest] =
              (by[ws].pendingSessions[newest] || 0) + np;
        }
        String(r.session_ids || '')
          .split(',')
          .forEach(function (s) {
            s = s.trim();
            if (s) by[ws].sessions[s] = (by[ws].sessions[s] || 0) + 1;
          });
      });
      return by;
    },
    [pipelines, photoAuditByForm],
  );

  // The audit for a week, if one exists: saved in this run's state, found in
  // the audited-visit data above, or an audit session linked to this run
  // whose title/tag names that week.
  function weekAuditFor(weekStart) {
    var oppId = Number(instance && instance.opportunity_id) || 765;
    var listUrl = '/audit/?opportunity_id=' + oppId;
    // Straight into one audit's photo review screen (same link Labs' own
    // audit breakdown uses).
    var runId = instance && instance.id;
    function reviewUrl(sessionId) {
      return (
        '/audit/' +
        sessionId +
        '/bulk/?opportunity_id=' +
        oppId +
        (runId ? '&workflow_run_id=' + runId : '')
      );
    }
    var aw = auditedByWeek[weekStart];
    var saved = savedWeekAudits[weekStart];
    if (aw) {
      var ids = Object.keys(aw.sessions).sort(function (a, b) {
        return aw.sessions[b] - aw.sessions[a];
      });
      return {
        title: 'Audited',
        url: ids.length ? reviewUrl(ids[0]) : listUrl,
        sessionUrls: ids.map(reviewUrl),
        photos: aw.visits,
        status: 'found',
        sessionIds: ids,
        pending: aw.pending,
        pendingUrl: (function () {
          var ps = aw.pendingSessions || {};
          var top = Object.keys(ps).sort(function (a, b) {
            return ps[b] - ps[a];
          })[0];
          return top ? reviewUrl(top) : null;
        })(),
        reviewUrl: reviewUrl,
        pendingSessions: aw.pendingSessions || {},
      };
    }
    var matches = runAuditSessions.filter(function (s) {
      var txt = '';
      try {
        txt = JSON.stringify(s);
      } catch (e) {}
      return (
        txt.indexOf('-wk' + weekStart) !== -1 ||
        txt.indexOf('(week ' + weekStart) !== -1
      );
    });
    if (!saved && !matches.length) return null;
    var m = matches[0] || {};
    var url = m.id
      ? reviewUrl(m.id)
      : saved && saved.session_id
        ? reviewUrl(saved.session_id)
        : listUrl;
    return {
      title:
        (saved && saved.title) ||
        m.title ||
        m.name ||
        'Photo audit, week of ' + weekStart,
      url: url,
      photos:
        (saved && saved.photos) || m.total_images || m.image_count || null,
      status: saved ? saved.status : 'found',
      savedAt: saved && saved.saved_at,
      sessions: matches.length,
    };
  }

  // A short, stable hash (djb2, base 36) -- same as the Solina report's.
  function photoAuditHash(text) {
    var h = 5381;
    for (var i = 0; i < text.length; i++)
      h = ((h << 5) + h + text.charCodeAt(i)) | 0;
    return (h >>> 0).toString(36);
  }

  function photoAuditRange() {
    var end = new Date().toISOString().slice(0, 10);
    return { start: PHOTO_AUDIT_START, end: end };
  }

  function photoAuditOutcome(res) {
    res = res || {};
    if (res.error || res.success === false)
      return {
        status: 'error',
        message: String(
          res.error || (res.cancelled ? 'cancelled' : 'audit creation failed'),
        ),
      };
    var sessions = Array.isArray(res.sessions) ? res.sessions : [];
    var photos = Number(res.total_images) || 0;
    if (!sessions.length || !photos) return { status: 'empty' };
    var s0 = sessions[0];
    var sid = s0 && typeof s0 === 'object' ? s0.id || s0.session_id : s0;
    return { status: 'ready', photos: photos, session_id: sid || null };
  }

  // username: one FLW's audit; null: one audit for every FLW.
  // week ({start, end}): limit the audit to that week's visits (all FLWs).
  function startPhotoAudit(username, week) {
    if (!canAuditPhotos) return;
    var key = week ? 'week:' + week.start : username || PHOTO_AUDIT_ALL;
    var days = photoAuditDays;
    var range = week
      ? { start: week.start, end: week.end }
      : photoAuditRange(days);
    var oppId = Number(instance && instance.opportunity_id) || 765;
    var criteria = {
      audit_type: 'date_range',
      granularity: username ? 'per_flw' : 'combined',
      start_date: range.start,
      end_date: range.end,
      tag:
        'photo-audit:' +
        photoAuditHash(PHOTO_AUDIT_PATHS.slice().sort().join('|')) +
        '-' +
        (username || 'all-flws') +
        (week ? '-wk' + week.start : '') +
        '@' +
        PHOTO_AUDIT_SOURCE,
      title:
        PHOTO_AUDIT_TITLE +
        (username ? '' : ' - all FLWs') +
        (week
          ? ' (week ' + range.start + ' to ' + range.end + ')'
          : ' (all unaudited photos to ' + range.end + ')'),
      image_source: PHOTO_AUDIT_SOURCE,
      // Same as the Create Audit page's "Exclude images already audited":
      // photos already in an earlier Labs audit are left out, so a repeat
      // or longer window only builds the new photos.
      exclude_prior_audited: true,
    };
    if (username) criteria.selected_flw_user_ids = [username];
    var payload = {
      opportunities: [{ id: oppId, name: 'Mother Baby Wellness (Nigeria)' }],
      criteria: criteria,
      image_audits: PHOTO_AUDIT_PATHS.map(function (p) {
        return { image_path: p, reviewers: [] };
      }),
      // Shown under each photo so the reviewer can compare the name on the
      // document (same fields as the Solina report's photo audit, Labs PR #3330).
      context_fields: PHOTO_AUDIT_PATHS.reduce(function (all, p) {
        return all.concat(
          PHOTO_AUDIT_CONTEXT.map(function (f) {
            return Object.assign({ image_path: p }, f);
          }),
        );
      }, []),
      workflow_run_id: (instance && instance.id) || undefined,
    };
    var base = {
      days: days,
      range: range,
      name: week ? 'week of ' + week.start : username || 'all FLWs',
    };
    function set(extra) {
      setPhotoAuditState(function (prev) {
        var next = Object.assign({}, prev);
        next[key] = Object.assign({}, base, extra);
        return next;
      });
      // Week audits are saved to this run's state so the link survives a
      // page refresh (see savedWeekAudits below).
      if (
        week &&
        extra &&
        (extra.status === 'created' ||
          extra.status === 'ready' ||
          extra.status === 'building')
      ) {
        saveWeekAudit(week.start, {
          status: extra.status,
          start: range.start,
          end: range.end,
          photos: extra.photos || null,
          tag: criteria.tag,
          title: criteria.title,
          task_id: extra.task_id || null,
          session_id: extra.session_id || null,
          saved_at: new Date().toISOString(),
        });
      }
    }
    set({ status: 'running' });
    Promise.resolve(actions.createAudit(payload))
      .then(function (result) {
        if (!result || !result.success)
          throw new Error((result && result.error) || 'audit creation failed');
        if (!actions.streamAuditProgress || !result.task_id) {
          set({ status: 'created' });
          return;
        }
        set({ status: 'building', task_id: result.task_id });
        if (photoAuditStreams.current[key]) photoAuditStreams.current[key]();
        var finished = false;
        var stop = actions.streamAuditProgress(
          result.task_id,
          function (p) {
            if (p && p.message)
              set({ status: 'building', progress: String(p.message) });
          },
          function (res) {
            finished = true;
            delete photoAuditStreams.current[key];
            set(photoAuditOutcome(res));
          },
          function (err) {
            finished = true;
            delete photoAuditStreams.current[key];
            set({ status: 'error', message: String(err || 'failed') });
          },
        );
        if (!finished) photoAuditStreams.current[key] = stop;
      })
      .catch(function (err) {
        set({ status: 'error', message: String((err && err.message) || err) });
      });
  }

  // Busy while creating; off once this window's audit exists (asking again
  // in the same run returns the same audit rather than a second one).
  function photoAuditButton(key) {
    var st = photoAuditState[key];
    var s = st ? st.status : null;
    var busy = s === 'running' || s === 'building';
    var done = (s === 'created' || s === 'ready') && st.days === photoAuditDays;
    return {
      disabled: !canAuditPhotos || busy || done,
      label:
        s === 'running'
          ? 'Creating...'
          : s === 'building'
            ? 'Building...'
            : done
              ? s === 'ready'
                ? 'Audit ready'
                : 'Audit queued'
              : 'Audit document photos',
    };
  }

  function photoAuditNote(key) {
    var st = photoAuditState[key];
    if (!st || !st.status) return null;
    var span = ' (visits ' + st.range.start + ' to ' + st.range.end + ')';
    if (st.status === 'running')
      return <span className="text-gray-600">Creating the audit...</span>;
    if (st.status === 'building')
      return (
        <span className="text-gray-600">
          {'Building' + span + (st.progress ? ': ' + st.progress : '...')}
        </span>
      );
    if (st.status === 'error')
      return (
        <span className="text-red-700">
          {'Could not create the audit: ' + st.message}
        </span>
      );
    if (st.status === 'empty')
      return (
        <span className="text-gray-700">
          {'No new document photos in this window (already-audited photos are skipped)' +
            span +
            '.'}
        </span>
      );
    if (st.status === 'ready')
      return (
        <span className="text-gray-700">
          {'Ready: ' +
            st.photos +
            (st.photos === 1 ? ' photo' : ' photos') +
            span +
            '. '}
          <a
            href={
              '/audit/?opportunity_id=' +
              (instance && instance.opportunity_id
                ? instance.opportunity_id
                : 765)
            }
            className="text-blue-600 hover:underline"
          >
            Open Audits
          </a>
        </span>
      );
    return (
      <span className="text-gray-700">
        {'Queued' + span + '; it appears under Audits once built. '}
        <a
          href={
            '/audit/?opportunity_id=' +
            (instance && instance.opportunity_id
              ? instance.opportunity_id
              : 765)
          }
          className="text-blue-600 hover:underline"
        >
          Open Audits
        </a>
      </span>
    );
  }

  // Every FLW in the dashboard's population with an audit backlog: photos
  // not yet in any Labs audit, photos in an audit but not reviewed, and
  // visits whose Final verification outcome is still Pending Audit.
  var photoAuditFlws = React.useMemo(
    function () {
      var by = {};
      displayRows.forEach(function (row) {
        var u = row.username;
        if (!u) return;
        if (!by[u])
          by[u] = {
            username: u,
            notInAudit: 0,
            notReviewed: 0,
            pendingVisits: 0,
          };
        var f = by[u];
        var a = photoAuditByForm[row.form_instance_id];
        if (a) {
          if ((a.n_pending || 0) > 0) f.notReviewed += 1;
        } else if (row.document_provided === 'yes') {
          f.notInAudit += 1;
        }
        if (row.visit_verification_outcome === 'Pending Audit')
          f.pendingVisits += 1;
      });
      return Object.keys(by)
        .map(function (k) {
          return by[k];
        })
        .filter(function (f) {
          return f.notInAudit + f.notReviewed + f.pendingVisits > 0;
        })
        .sort(function (a, b) {
          return (
            b.notInAudit + b.notReviewed - (a.notInAudit + a.notReviewed) ||
            b.pendingVisits - a.pendingVisits ||
            (a.username < b.username ? -1 : 1)
          );
        });
    },
    [displayRows, photoAuditByForm],
  );
  var photoAuditTotals = photoAuditFlws.reduce(
    function (t, f) {
      t.notInAudit += f.notInAudit;
      t.notReviewed += f.notReviewed;
      t.pendingVisits += f.pendingVisits;
      return t;
    },
    { notInAudit: 0, notReviewed: 0, pendingVisits: 0 },
  );

  // --- Photo fail reasons ---------------------------------------------------
  // Labs' audit screen records only Pass / Fail / Duplicate-Fake, so the
  // reason a photo failed is picked here and kept in this run's state:
  // instance.state.photo_fail_reasons[xform_id] = {reason, note, at}.
  var PHOTO_FAIL_REASONS = [
    'Not a document',
    "Document photo doesn't contain details",
    'Document photo is too blurry to see details',
    'Other',
  ];
  var _pfr = React.useState(
    (instance && instance.state && instance.state.photo_fail_reasons) || {},
  );
  var photoFailReasons = _pfr[0];
  var setPhotoFailReasons = _pfr[1];
  var _pfrOnlyMissing = React.useState(true);
  var pfrOnlyMissing = _pfrOnlyMissing[0];
  var setPfrOnlyMissing = _pfrOnlyMissing[1];
  function savePhotoFailReason(xform, patch) {
    setPhotoFailReasons(function (prev) {
      var old = prev[xform] || {};
      var entry = Object.assign({}, old, patch, {
        at: new Date().toISOString(),
      });
      var next = Object.assign({}, prev);
      if (!entry.reason) delete next[xform];
      else next[xform] = entry;
      if (typeof onUpdateState === 'function') {
        try {
          Promise.resolve(onUpdateState({ photo_fail_reasons: next })).catch(
            function () {},
          );
        } catch (e) {}
      }
      return next;
    });
  }
  // Every visit with at least one photo a reviewer marked Fail (not
  // Duplicate/Fake, which is its own verdict), newest first, with the audit
  // it was reviewed in so the reviewer can look at the photo again.
  var photoFailList = React.useMemo(
    function () {
      var visitByForm = {};
      (enrichedRows || []).forEach(function (row) {
        if (row.form_instance_id) visitByForm[row.form_instance_id] = row;
      });
      var sessionByForm = {};
      (
        (pipelines &&
          pipelines.audit_sessions_by_visit &&
          pipelines.audit_sessions_by_visit.rows) ||
        []
      ).forEach(function (r) {
        var x = auditXform(r);
        if (!x) return;
        var newest = String(r.session_ids || '')
          .split(',')
          .map(function (s) {
            return s.trim();
          })
          .filter(Boolean)
          .sort(function (a, b) {
            return Number(b) - Number(a);
          })[0];
        if (newest) sessionByForm[x] = newest;
      });
      var oppId = Number(instance && instance.opportunity_id) || 765;
      var list = [];
      Object.keys(photoAuditByForm).forEach(function (x) {
        var a = photoAuditByForm[x];
        if (!a || !(Number(a.n_fail) > 0)) return;
        var v = visitByForm[x] || {};
        var sid = sessionByForm[x];
        list.push({
          xform: x,
          username: v.username || a.username || '',
          visit_date: String(v.visit_date || a.visit_date || '').slice(0, 10),
          n_fail: Number(a.n_fail) || 0,
          url: sid ? '/audit/' + sid + '/bulk/?opportunity_id=' + oppId : null,
        });
      });
      list.sort(function (p, q) {
        return p.visit_date < q.visit_date
          ? 1
          : p.visit_date > q.visit_date
            ? -1
            : 0;
      });
      return list;
    },
    [enrichedRows, pipelines, photoAuditByForm],
  );
  var photoFailReasonCounts = photoFailList.reduce(
    function (c, p) {
      var e = photoFailReasons[p.xform];
      if (e && e.reason) c[e.reason] = (c[e.reason] || 0) + 1;
      else c._missing += 1;
      return c;
    },
    { _missing: 0 },
  );
  function downloadPhotoFailReasons() {
    var esc = function (s) {
      return '"' + String(s == null ? '' : s).replace(/"/g, '""') + '"';
    };
    var lines = [
      ['visit_date', 'flw', 'form_id', 'photos_failed', 'reason', 'note'].join(
        ',',
      ),
    ];
    photoFailList.forEach(function (p) {
      var e = photoFailReasons[p.xform] || {};
      lines.push(
        [
          p.visit_date,
          p.username,
          p.xform,
          p.n_fail,
          e.reason || '',
          e.note || '',
        ]
          .map(esc)
          .join(','),
      );
    });
    var blob = new Blob(['﻿' + lines.join('\n')], {
      type: 'text/csv;charset=utf-8',
    });
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'photo_fail_reasons.csv';
    a.click();
  }

  // Weeks (Monday to Sunday) that still have document photos not in any
  // Labs audit, oldest first. Weeks with nothing to audit are left out.
  function photoWeekStart(iso) {
    var t = Date.parse(String(iso).slice(0, 10) + 'T00:00:00Z');
    if (isNaN(t)) return null;
    var d = new Date(t);
    var dow = (d.getUTCDay() + 6) % 7; // Monday = 0
    return new Date(t - dow * 86400000);
  }
  // Form ids that have a Connect visit (pipelines.pay_status_by_visit, from
  // Connect's visit export). null when that pipeline has no rows, so the
  // check is skipped rather than treating every form as missing.
  var connectXforms = React.useMemo(
    function () {
      if (!xformByVisitRows.length) return null;
      var m = {};
      xformByVisitRows.forEach(function (r) {
        if (r.xform_id) m[r.xform_id] = true;
      });
      return m;
    },
    [xformByVisitRows],
  );
  // Per week: document-photo forms in CommCare HQ with no Connect visit
  // (so Labs cannot audit them).
  var photoNotInConnectByWeek = React.useMemo(
    function () {
      var by = {};
      if (!connectXforms) return by;
      displayRows.forEach(function (row) {
        if (row.document_provided !== 'yes') return;
        if (photoAuditByForm[row.form_instance_id]) return;
        if (connectXforms[row.form_instance_id]) return;
        var iso = row.visit_date || row.visit_datetime;
        if (!iso || String(iso).slice(0, 10) < PHOTO_AUDIT_START) return;
        var ws = photoWeekStart(iso);
        if (!ws) return;
        var k = ws.toISOString().slice(0, 10);
        by[k] = (by[k] || 0) + 1;
      });
      return by;
    },
    [displayRows, photoAuditByForm, connectXforms],
  );
  var photoAuditWeeks = React.useMemo(
    function () {
      var today = new Date().toISOString().slice(0, 10);
      var by = {};
      displayRows.forEach(function (row) {
        if (row.document_provided !== 'yes') return;
        if (photoAuditByForm[row.form_instance_id]) return;
        // Labs audits are built from Connect visits. A form that is in
        // CommCare HQ but has no Connect visit can never go into an audit,
        // so it is counted separately (photoNotInConnectByWeek), not here.
        if (connectXforms && !connectXforms[row.form_instance_id]) return;
        var iso = row.visit_date || row.visit_datetime;
        if (!iso || String(iso).slice(0, 10) < PHOTO_AUDIT_START) return;
        var ws = photoWeekStart(iso);
        if (!ws) return;
        var start = ws.toISOString().slice(0, 10);
        if (!by[start]) {
          var end = new Date(ws.getTime() + 6 * 86400000)
            .toISOString()
            .slice(0, 10);
          by[start] = {
            start: start < PHOTO_AUDIT_START ? PHOTO_AUDIT_START : start,
            weekStart: start,
            end: end > today ? today : end,
            photos: 0,
            flws: {},
          };
        }
        by[start].photos += 1;
        if (row.username) by[start].flws[row.username] = true;
      });
      return Object.keys(by)
        .sort()
        .map(function (k) {
          var w = by[k];
          return Object.assign({}, w, { nFlws: Object.keys(w.flws).length });
        })
        .filter(function (w) {
          return w.photos > 0;
        });
    },
    [displayRows, photoAuditByForm, connectXforms],
  );

  // Weeks to list: those with photos left to audit, plus any week that
  // already has an audit (saved or found), even once all its photos are in
  // it -- so the audit link always shows.
  var photoAuditWeekRows = (function () {
    var by = {};
    photoAuditWeeks.forEach(function (w) {
      by[w.weekStart] = w;
    });
    var extraStarts = Object.keys(savedWeekAudits).concat(
      Object.keys(auditedByWeek),
    );
    runAuditSessions.forEach(function (s) {
      var txt = '';
      try {
        txt = JSON.stringify(s);
      } catch (e) {}
      var m =
        txt.match(/-wk(\d{4}-\d{2}-\d{2})/) ||
        txt.match(/\(week (\d{4}-\d{2}-\d{2})/);
      if (m) extraStarts.push(m[1]);
    });
    var today = new Date().toISOString().slice(0, 10);
    extraStarts.forEach(function (ws) {
      if (
        by[ws] ||
        Object.keys(by).some(function (k) {
          return by[k].start === ws;
        })
      )
        return;
      var saved = savedWeekAudits[ws] || {};
      var endD = new Date(Date.parse(ws + 'T00:00:00Z') + 6 * 86400000)
        .toISOString()
        .slice(0, 10);
      by[ws] = {
        start: saved.start || (ws < PHOTO_AUDIT_START ? PHOTO_AUDIT_START : ws),
        weekStart: ws,
        end: saved.end || (endD > today ? today : endD),
        photos: 0,
        nFlws: 0,
      };
    });
    return Object.keys(by)
      .sort()
      .map(function (k) {
        return by[k];
      });
  })();

  // --- Tab 1: version / cohort comparison ----------------------------------
  // Same eligibility and registration-visit rules as displayRows, but NOT
  // the App version filter (the comparison splits by version itself), and
  // narrowed by the Summary tab's own FLW filter.
  var comparisonBaseRows = React.useMemo(
    function () {
      return enrichedRows.filter(function (row) {
        if (!hasVerificationData(row) || !eligibleUsernames[row.username])
          return false;
        if (
          excludeRegistrationVisits &&
          ((row.visit_number === 1 &&
            conductedAtRegistration[row.mother_case_id]) ||
            linkedToRegistration(row))
        )
          return false;
        if (
          summaryFlwFilter.length > 0 &&
          summaryFlwFilter.indexOf(row.username) === -1
        )
          return false;
        return true;
      });
    },
    [
      enrichedRows,
      eligibleUsernames,
      excludeRegistrationVisits,
      conductedAtRegistration,
      summaryFlwFilter,
    ],
  );

  var relearnRowsAll =
    (pipelines && pipelines.relearn_tasks && pipelines.relearn_tasks.rows) ||
    [];
  // Per FLW: photo relearn and GPS relearn tasks from Connect (assigned /
  // completed, with dates), from Connect's assigned_tasks export.
  var relearnByFlw = React.useMemo(
    function () {
      var by = {};
      relearnRowsAll.forEach(function (t) {
        var u = t.username;
        if (!u) return;
        var name = String(t.task_name || '').toLowerCase();
        var kind =
          name.indexOf('photo') !== -1
            ? 'photo'
            : name.indexOf('gps') !== -1
              ? 'gps'
              : null;
        if (!kind) return;
        if (!by[u]) by[u] = { photo: null, gps: null };
        var prev = by[u][kind];
        var created = String(t.date_created || '').slice(0, 10);
        if (!prev || created > prev.assigned) {
          by[u][kind] = {
            assigned: created,
            done:
              t.status === 'completed'
                ? String(t.completed_at || '').slice(0, 10) || 'yes'
                : '',
            status: t.status || '',
          };
        }
      });
      return by;
    },
    [relearnRowsAll],
  );
  function relearnLabel(u, kind) {
    var e = relearnByFlw[u] && relearnByFlw[u][kind];
    if (!e) return '--';
    return (
      'Assigned ' + e.assigned + (e.done ? ', done ' + e.done : ', not done')
    );
  }

  var calibOnByFlw = React.useMemo(
    function () {
      var on = {};
      enrichedRows.forEach(function (row) {
        if (row.calib_status && row.username) on[row.username] = true;
      });
      flwHomePoints.forEach(function (p) {
        if (p.isCalibration && p.username) on[p.username] = true;
      });
      return on;
    },
    [enrichedRows, flwHomePoints],
  );

  function comparisonStats(rows) {
    var s = {
      visits: rows.length,
      flws: {},
      first: null,
      last: null,
      combos: {},
      pass: 0,
      pending: 0,
      fail: 0,
      gpsPass: 0,
      gpsFail: 0,
      gpsNoLoc: 0,
      gpsFar: 0,
      gpsNear: 0,
      photoPass: 0,
      photoFail: 0,
      photoPending: 0,
      noDoc: 0,
      issue: 0,
    };
    rows.forEach(function (row) {
      s.flws[row.username] = true;
      var d = String(row.visit_datetime || '').slice(0, 10);
      if (d) {
        if (!s.first || d < s.first) s.first = d;
        if (!s.last || d > s.last) s.last = d;
      }
      var combo = finalVerificationMethods(row) || 'None';
      s.combos[combo] = (s.combos[combo] || 0) + 1;
      var o = row.visit_verification_outcome;
      if (o === 'Pass') s.pass += 1;
      else if (o === 'Fail') s.fail += 1;
      else if (o === 'Pending Audit') s.pending += 1;
      var g = gpsOutcome(row);
      if (g === 'Pass') s.gpsPass += 1;
      else if (g === 'Fail') {
        s.gpsFail += 1;
        var k = gpsFailKind(row);
        if (k === 'far_mother_home' || k === 'both') s.gpsFar += 1;
        if (k === 'near_flw_home' || k === 'both') s.gpsNear += 1;
      } else if (g === 'NA') s.gpsNoLoc += 1;
      var p = documentPhotoOutcome(row);
      if (p === 'Pass') s.photoPass += 1;
      else if (p === 'Fail') s.photoFail += 1;
      else if (typeof p === 'string' && p.indexOf('Pending') !== -1)
        s.photoPending += 1;
      if (row.document_provided === 'no') s.noDoc += 1;
      if (reportedAppGpsIssue(row)) s.issue += 1;
    });
    var users = Object.keys(s.flws);
    s.nFlws = users.length;
    s.calibOn = users.filter(function (u) {
      return calibOnByFlw[u];
    }).length;
    s.relearnAssigned = users.filter(function (u) {
      return relearnByFlw[u] && relearnByFlw[u].photo;
    }).length;
    s.relearnDone = users.filter(function (u) {
      return (
        relearnByFlw[u] && relearnByFlw[u].photo && relearnByFlw[u].photo.done
      );
    }).length;
    s.topCombos = Object.keys(s.combos)
      .sort(function (a, b) {
        return s.combos[b] - s.combos[a];
      })
      .slice(0, 3)
      .map(function (c) {
        return { combo: c, n: s.combos[c] };
      });
    delete s.flws;
    delete s.combos;
    return s;
  }

  var _sameV2 = React.useState(false);
  var sameV2Only = _sameV2[0];
  var setSameV2Only = _sameV2[1];
  function isOriginalFlw(u) {
    var e = flwCohortInfo[u];
    return !!e && (e.cohort === 'v1' || e.cohort === 'v2');
  }
  var versionComparison = React.useMemo(
    function () {
      var groups = { v1: [], v2: [], v3: [], v4: [] };
      comparisonBaseRows.forEach(function (row) {
        if (sameV2Only && !isOriginalFlw(row.username)) return;
        var v = verificationWorkflowVersion(row);
        if (v && groups[v]) groups[v].push(row);
      });
      var out = {};
      Object.keys(groups).forEach(function (k) {
        out[k] = comparisonStats(groups[k]);
      });
      return out;
    },
    [comparisonBaseRows, sameV2Only, flwCohortInfo, calibOnByFlw, relearnByFlw],
  );
  var cohortComparison = React.useMemo(
    function () {
      var orig = [];
      var fresh = [];
      displayRows.forEach(function (row) {
        if (
          summaryFlwFilter.length > 0 &&
          summaryFlwFilter.indexOf(row.username) === -1
        )
          return;
        if (isOriginalFlw(row.username)) orig.push(row);
        else fresh.push(row);
      });
      return {
        orig: comparisonStats(orig),
        fresh: comparisonStats(fresh),
        all: comparisonStats(orig.concat(fresh)),
      };
    },
    [displayRows, summaryFlwFilter, flwCohortInfo, calibOnByFlw, relearnByFlw],
  );

  // Saved V1 / V2 snapshot (aggregates only), kept in this run's state so it
  // survives the 90-day visit window. Saved with the button on Tab 1.
  var _snap = React.useState(
    (instance && instance.state && instance.state.vv_version_snapshot) || null,
  );
  var versionSnapshot = _snap[0];
  var setVersionSnapshot = _snap[1];
  function saveVersionSnapshot() {
    var snap = {
      saved_at: new Date().toISOString().slice(0, 10),
      same_v2_only: sameV2Only,
      v1: versionComparison.v1,
      v2: versionComparison.v2,
    };
    setVersionSnapshot(snap);
    if (typeof onUpdateState === 'function') {
      try {
        Promise.resolve(onUpdateState({ vv_version_snapshot: snap })).catch(
          function () {},
        );
      } catch (e) {}
    }
  }

  function cmpPct(n, d) {
    if (!d) return '--';
    return Math.round((n / d) * 1000) / 10 + '% (' + n + ')';
  }
  // Rows of the comparison tables: [label, function(stats) -> cell text].
  var COMPARISON_ROWS = [
    [
      'Dates',
      function (s) {
        return s.first ? s.first + ' to ' + s.last : '--';
      },
    ],
    [
      'FLWs (#)',
      function (s) {
        return s.nFlws;
      },
    ],
    [
      'Visits (#)',
      function (s) {
        return s.visits;
      },
    ],
    [
      'Methods used (top 3)',
      function (s) {
        return (
          (s.topCombos || [])
            .map(function (c) {
              return c.combo + ' ' + c.n;
            })
            .join('; ') || '--'
        );
      },
    ],
    [
      'Overall: pass / pending / fail',
      function (s) {
        return (
          cmpPct(s.pass, s.visits) +
          ' / ' +
          cmpPct(s.pending, s.visits) +
          ' / ' +
          cmpPct(s.fail, s.visits)
        );
      },
    ],
    [
      'GPS: pass / fail / no location to match',
      function (s) {
        return (
          cmpPct(s.gpsPass, s.visits) +
          ' / ' +
          cmpPct(s.gpsFail, s.visits) +
          ' / ' +
          cmpPct(s.gpsNoLoc, s.visits)
        );
      },
    ],
    [
      "GPS fails: too far from mother's home / near FLW's home",
      function (s) {
        return cmpPct(s.gpsFar, s.visits) + ' / ' + cmpPct(s.gpsNear, s.visits);
      },
    ],
    [
      'Photo: pass / fail / pending',
      function (s) {
        return (
          cmpPct(s.photoPass, s.visits) +
          ' / ' +
          cmpPct(s.photoFail, s.visits) +
          ' / ' +
          cmpPct(s.photoPending, s.visits)
        );
      },
    ],
    [
      'No document',
      function (s) {
        return cmpPct(s.noDoc, s.visits);
      },
    ],
    [
      'App or GPS issue reports',
      function (s) {
        return cmpPct(s.issue, s.visits);
      },
    ],
    [
      'FLWs with calibration on',
      function (s) {
        return cmpPct(s.calibOn, s.nFlws);
      },
    ],
    [
      'Photo relearn: assigned / done (of FLWs)',
      function (s) {
        return (
          cmpPct(s.relearnAssigned, s.nFlws) +
          ' / ' +
          cmpPct(s.relearnDone, s.nFlws)
        );
      },
    ],
  ];
  function renderComparisonTable(cols) {
    return (
      <div className="overflow-x-auto">
        <table className="min-w-full divide-y divide-gray-200 text-sm">
          <thead className="bg-gray-50">
            <tr>
              <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                Metric
              </th>
              {cols.map(function (c) {
                return (
                  <th
                    key={c.label}
                    className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700"
                  >
                    {c.label}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-100 bg-white">
            {COMPARISON_ROWS.map(function (r) {
              return (
                <tr key={r[0]}>
                  <td className="whitespace-nowrap px-3 py-2 font-medium text-gray-800">
                    {r[0]}
                  </td>
                  {cols.map(function (c) {
                    return (
                      <td key={c.label} className="px-3 py-2 text-gray-800">
                        {c.stats && c.stats.visits
                          ? r[1](c.stats)
                          : r[0] === 'Visits (#)'
                            ? 0
                            : '--'}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    );
  }

  // Weekly chart: counts or % of that week's visits with an outcome.
  var _weeklyPct = React.useState(false);
  var weeklyPct = _weeklyPct[0];
  var setWeeklyPct = _weeklyPct[1];

  // --- Pay status by week: the app's Pay / Reject vs the visit's Connect
  // status (pipelines.pay_status_by_visit), by week and verification version.
  var payStatusRows =
    (pipelines &&
      pipelines.pay_status_by_visit &&
      pipelines.pay_status_by_visit.rows) ||
    [];
  var versionByForm = React.useMemo(
    function () {
      var m = {};
      enrichedRows.forEach(function (row) {
        if (row.form_instance_id)
          m[row.form_instance_id] = verificationWorkflowVersion(row);
      });
      return m;
    },
    [enrichedRows],
  );
  var payStatusByWeek = React.useMemo(
    function () {
      var by = {};
      payStatusRows.forEach(function (r) {
        var d = String(r.visit_date || '').slice(0, 10);
        if (!d) return;
        var v = versionByForm[r.xform_id] || '?';
        if (appVersionFilter !== 'all' && v !== appVersionFilter) return;
        var wk = weekStartLabel(d);
        var key = wk + '|' + v;
        if (!by[key])
          by[key] = {
            week: wk,
            version: v,
            pay: 0,
            reject: 0,
            rejApproved: 0,
            rejRejected: 0,
            rejOther: 0,
            payRejected: 0,
          };
        var e = by[key];
        if (r.app_pay_status === 'Reject') {
          e.reject += 1;
          if (r.status === 'approved') e.rejApproved += 1;
          else if (r.status === 'rejected') e.rejRejected += 1;
          else e.rejOther += 1;
        } else if (r.app_pay_status === 'Pay') {
          e.pay += 1;
          if (r.status === 'rejected') e.payRejected += 1;
        }
      });
      return Object.keys(by)
        .sort()
        .reverse()
        .map(function (k) {
          return by[k];
        });
    },
    [payStatusRows, versionByForm, appVersionFilter],
  );

  // --- Tabs ----------------------------------------------------------------
  var TABS = [
    { key: 'summary', label: 'Verification Summary' },
    { key: 'table', label: 'Per FLW Verification View' },
    { key: 'failed_analysis', label: 'Failed Verification Analysis' },
    { key: 'gps_map', label: 'GPS Map' },
    { key: 'uat_comparison', label: 'UAT Comparison' },
    { key: 'audit_queue', label: 'Audit Queue' },
    { key: 'limits', label: 'Visit & Registration Limits' },
    { key: 'definitions', label: 'Definitions' },
  ];
  var _tab = React.useState('summary');
  var activeTab = _tab[0];
  var setActiveTab = _tab[1];

  // --- Refresh data button (tab bar) ---------------------------------------
  // Pipeline data is cached for up to 1 hour. Refresh asks labs for a forced
  // fill (pipeline-data stream with refresh=1), then reloads the page so
  // every tab re-reads the fresh data. If the stream can't be opened from
  // the sandbox, it just reloads the page.
  var _refresh = React.useState('');
  var refreshMsg = _refresh[0];
  var setRefreshMsg = _refresh[1];
  var doReload = function () {
    if (actions && typeof actions.reload === 'function') actions.reload();
    else window.location.reload();
  };
  var refreshData = function () {
    if (refreshMsg) return;
    setRefreshMsg('Refreshing data... this can take a few minutes');
    var defId = (definition && definition.id) || 28590;
    var url =
      '/labs/workflow/api/' +
      defId +
      '/pipeline-data/stream/?opportunity_id=765&refresh=1';
    var started = Date.now();
    var tick = setInterval(function () {
      var s = Math.round((Date.now() - started) / 1000);
      setRefreshMsg('Refreshing data... ' + s + 's (can take a few minutes)');
    }, 1000);
    var fail = function (why) {
      clearInterval(tick);
      setRefreshMsg('Refresh failed: ' + String(why).slice(0, 160));
      setTimeout(function () {
        setRefreshMsg('');
      }, 20000);
    };
    // A plain fetch: in the sandbox it waits as long as the fill takes, and
    // the body is the stream's event text, read to the end.
    fetch(url, { headers: { Accept: 'text/event-stream' } })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.text();
      })
      .then(function (txt) {
        clearInterval(tick);
        var errMatch = String(txt || '').match(
          /"(?:error|auth_error)"\s*:\s*"([^"]{1,200})"/,
        );
        if (errMatch) {
          fail(errMatch[1]);
          return;
        }
        setRefreshMsg('Done, reloading...');
        doReload();
      })
      .catch(function (err) {
        fail((err && err.message) || err || 'request refused');
      });
  };

  // --- Visit & Registration Limits tab --------------------------------------
  // Visit limits: pipelines.flw_limits (27519, Connect user_data claim_limits:
  // limit_994 = MBW visits, limit_995 = Bonus). Visits used:
  // pipelines.flw_visits_used (31326) -- every visit except over_limit, per
  // deliver unit (1707 = MBW, 1708 = Bonus), which is what Connect counts
  // against the limit (checked 9 Dec 2026: 5f83bca88a34a42f81de used 1,876 of
  // 1,876). Registration limit/count: pipelines.flw_reg_limits (HQ
  // commcare-user cases) with fields reg_limit and reg_count -- optional; the
  // columns show a dash until that source is added.
  var _limSearch = React.useState('');
  var limSearch = _limSearch[0];
  var setLimSearch = _limSearch[1];
  var limitRows = React.useMemo(
    function () {
      var lim =
        (pipelines && pipelines.flw_limits && pipelines.flw_limits.rows) || [];
      var used =
        (pipelines &&
          pipelines.flw_visits_used &&
          pipelines.flw_visits_used.rows) ||
        [];
      var reg =
        (pipelines &&
          pipelines.flw_reg_limits &&
          pipelines.flw_reg_limits.rows) ||
        [];
      var num = function (v) {
        if (v === null || v === undefined || v === '') return null;
        var n = Number(v);
        return isFinite(n) ? n : null;
      };
      var usedBy = {};
      used.forEach(function (r) {
        var u = r.flw || r.username;
        if (u) usedBy[u] = r;
      });
      var motherRegs =
        (pipelines &&
          pipelines.mother_regs_by_flw &&
          pipelines.mother_regs_by_flw.rows) ||
        [];
      var regsLoaded = motherRegs.length > 0;
      var regsByOwner = {};
      motherRegs.forEach(function (m) {
        var d = String(m.registration_datetime || '').slice(0, 10);
        if (!d || d < '2026-06-28') return;
        var seen = {};
        [m.mother_owner_id, m.mother_opened_by].forEach(function (id) {
          if (id && !seen[id]) {
            seen[id] = true;
            regsByOwner[id] = (regsByOwner[id] || 0) + 1;
          }
        });
      });
      var regKey = function (v) {
        if (v === null || v === undefined) return '';
        return String(v).trim().toLowerCase().split('@')[0];
      };
      var regBy = {};
      reg.forEach(function (r) {
        [r.flw_username, r.entity_name, r.username, r.entity_id].forEach(
          function (v) {
            var k = regKey(v);
            if (k && !regBy[k]) regBy[k] = r;
          },
        );
      });
      var names = {};
      lim.forEach(function (r) {
        if (r.flw_username) names[r.flw_username] = true;
      });
      Object.keys(usedBy).forEach(function (u) {
        names[u] = true;
      });
      return Object.keys(names)
        .sort()
        .map(function (u) {
          var l = lim.find(function (r) {
            return r.flw_username === u;
          });
          var uRow = usedBy[u] || {};
          var gRow = regBy[regKey(u)];
          var vLimit = l ? num(l.limit_994) : null;
          var vUsed = num(uRow.mbw_visits_used) || 0;
          var rLimit = gRow ? num(gRow.reg_limit) : null;
          var rUsed = gRow
            ? num(gRow.reg_count) !== null
              ? num(gRow.reg_count)
              : num(gRow.reg_count_raw)
            : null;
          // Fallback: count mother cases this FLW registered on or after
          // 28 June 2026 (count_reg_after_28_june doesn't reach Labs).
          if (rUsed === null && gRow) {
            var ids = [gRow.flw_owner_id, gRow.flw_hq_user_id].filter(Boolean);
            var c = null;
            ids.forEach(function (id) {
              if (regsByOwner[id] !== undefined)
                c = Math.max(c || 0, regsByOwner[id]);
            });
            rUsed = c === null ? (ids.length && regsLoaded ? 0 : null) : c;
          }
          return {
            username: u,
            visit_limit: vLimit,
            visits_used: vUsed,
            visit_pct: vLimit ? vUsed / vLimit : null,
            visits_remaining:
              vLimit === null ? null : Math.max(vLimit - vUsed, 0),
            reg_limit: rLimit,
            regs_used: rUsed,
            reg_pct: rLimit && rUsed !== null ? rUsed / rLimit : null,
            regs_remaining:
              rLimit === null || rUsed === null
                ? null
                : Math.max(rLimit - rUsed, 0),
          };
        });
    },
    [pipelines],
  );
  var hasRegSource = !!(pipelines && pipelines.flw_reg_limits);
  var regStatus = (function () {
    var src = pipelines && pipelines.flw_reg_limits;
    var rows = (src && src.rows) || [];
    var withLimit = rows.filter(function (r) {
      return (
        r.reg_limit !== null && r.reg_limit !== undefined && r.reg_limit !== ''
      );
    }).length;
    var withCount = rows.filter(function (r) {
      return (
        r.reg_count !== null && r.reg_count !== undefined && r.reg_count !== ''
      );
    }).length;
    var matched = limitRows.filter(function (r) {
      return r.reg_limit !== null || r.regs_used !== null;
    }).length;
    return (
      'HQ data: ' +
      (src ? 'connected' : 'not loaded') +
      ' | HQ rows: ' +
      rows.length +
      ' | with reg limit: ' +
      withLimit +
      ' | with reg count: ' +
      withCount +
      ' | FLWs matched: ' +
      matched +
      ' of ' +
      limitRows.length +
      ' | mother cases loaded: ' +
      (
        (pipelines &&
          pipelines.mother_regs_by_flw &&
          pipelines.mother_regs_by_flw.rows) ||
        []
      ).length +
      ' | FLWs with a registration count: ' +
      limitRows.filter(function (r) {
        return r.regs_used !== null;
      }).length +
      (src && src.error ? ' | error: ' + String(src.error).slice(0, 120) : '') +
      (rows[0]
        ? ' | fields: ' + Object.keys(rows[0]).slice(0, 15).join(', ')
        : '')
    );
  })();

  // --- Stacked horizontal bar chart (Chart.js) ------------------------------
  var chartRef = React.useRef(null);
  var chartInstance = React.useRef(null);
  // V3 and V4 dropped QR, Signature and Mother Questions: hide those bars
  // when one of those versions is selected.
  var shownMethodStats = methodStats.filter(function (m) {
    if (appVersionFilter !== 'v3' && appVersionFilter !== 'v4') return true;
    return (
      m.label !== 'QR' &&
      m.label !== 'Signature' &&
      m.label !== 'Mother Questions'
    );
  });

  React.useEffect(
    function () {
      if (activeTab !== 'summary') return;
      if (!chartRef.current || !window.Chart) return;
      if (chartInstance.current) chartInstance.current.destroy();
      var methodStats = shownMethodStats;

      chartInstance.current = new window.Chart(chartRef.current, {
        type: 'bar',
        data: {
          labels: methodStats.map(function (m) {
            return m.label;
          }),
          datasets: [
            {
              label: 'Passed',
              data: methodStats.map(function (m) {
                return m.pass;
              }),
              backgroundColor: '#22c55e',
            },
            {
              label: 'Pending Audit',
              data: methodStats.map(function (m) {
                return m.pending;
              }),
              backgroundColor: '#eab308',
            },
            {
              label: 'Failed',
              data: methodStats.map(function (m) {
                return m.fail;
              }),
              backgroundColor: '#ef4444',
            },
            {
              label: 'No location to match on',
              data: methodStats.map(function (m) {
                return m.noMatch;
              }),
              backgroundColor: '#9ca3af',
            },
            {
              label: 'Not available (QR)',
              data: methodStats.map(function (m) {
                return m.notAvailable;
              }),
              backgroundColor: '#d1d5db',
            },
            {
              label: 'No photo (Document Photo)',
              data: methodStats.map(function (m) {
                return m.noPhoto || 0;
              }),
              backgroundColor: '#a78bfa',
            },
          ],
        },
        options: {
          indexAxis: 'y',
          responsive: true,
          maintainAspectRatio: false,
          scales: {
            x: { stacked: true, beginAtZero: true, ticks: { precision: 0 } },
            y: { stacked: true },
          },
          plugins: {
            legend: { position: 'bottom' },
            tooltip: {
              callbacks: {
                // % is of THIS METHOD'S OWN row total -- pass+pending+fail,
                // plus noMatch for GPS or notAvailable for QR (whichever
                // segments that method's bar actually draws) -- so a bar's
                // own segments sum to 100% of each other. Using
                // summary.total (every visit in the filter) here was wrong:
                // most visits aren't even GPS-applicable (wrong location
                // type, or no prior point), so they'd pile into "No
                // location to match on" and make GPS's Pass% look
                // artificially tiny relative to the whole filter instead of
                // relative to GPS checks that actually happened.
                label: function (context) {
                  var n = context.raw;
                  var m = methodStats[context.dataIndex];
                  var rowTotal =
                    m.pass +
                    m.pending +
                    m.fail +
                    m.noMatch +
                    m.notAvailable +
                    (m.noPhoto || 0);
                  var pct = rowTotal > 0 ? Math.round((n / rowTotal) * 100) : 0;
                  return context.dataset.label + ': ' + n + ' (' + pct + '%)';
                },
              },
            },
          },
        },
      });

      return function () {
        if (chartInstance.current) chartInstance.current.destroy();
      };
    },
    [methodStats, activeTab, appVersionFilter],
  );

  // --- Visits over time chart (Verification Summary tab) -----------------
  var visitsOverTimeChartRef = React.useRef(null);
  var visitsOverTimeChartInstance = React.useRef(null);

  React.useEffect(
    function () {
      if (activeTab !== 'summary') return;
      if (!visitsOverTimeChartRef.current || !window.Chart) return;
      if (visitsOverTimeChartInstance.current)
        visitsOverTimeChartInstance.current.destroy();
      // Count, or % of that week's visits with an outcome.
      var wv = function (w, k) {
        if (!weeklyPct) return w[k];
        var t = w.pass + w.pending + w.fail;
        return t ? Math.round((w[k] / t) * 1000) / 10 : 0;
      };

      visitsOverTimeChartInstance.current = new window.Chart(
        visitsOverTimeChartRef.current,
        {
          type: 'bar',
          data: {
            labels: visitsOverTimeStats.map(function (w) {
              return w.week;
            }),
            datasets: [
              {
                label: 'Passed',
                data: visitsOverTimeStats.map(function (w) {
                  return wv(w, 'pass');
                }),
                backgroundColor: '#22c55e',
              },
              {
                label: 'Pending Audit',
                data: visitsOverTimeStats.map(function (w) {
                  return wv(w, 'pending');
                }),
                backgroundColor: '#eab308',
              },
              {
                label: 'Failed',
                data: visitsOverTimeStats.map(function (w) {
                  return wv(w, 'fail');
                }),
                backgroundColor: '#ef4444',
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              x: {
                stacked: true,
                title: { display: true, text: 'Week of (Mon, UTC)' },
              },
              y: weeklyPct
                ? {
                    stacked: true,
                    beginAtZero: true,
                    max: 100,
                    title: { display: true, text: '% of visits' },
                  }
                : { stacked: true, beginAtZero: true, ticks: { precision: 0 } },
            },
            plugins: {
              legend: { position: 'bottom' },
              tooltip: {
                callbacks: {
                  label: function (context) {
                    return (
                      context.dataset.label +
                      ': ' +
                      context.raw +
                      (weeklyPct ? '%' : '')
                    );
                  },
                  footer: function (items) {
                    var w = visitsOverTimeStats[items[0].dataIndex];
                    return (
                      'Total: ' + (w.pass + w.pending + w.fail) + ' visits'
                    );
                  },
                },
              },
            },
          },
        },
      );

      return function () {
        if (visitsOverTimeChartInstance.current)
          visitsOverTimeChartInstance.current.destroy();
      };
    },
    [visitsOverTimeStats, activeTab, weeklyPct],
  );

  // --- By-FLW failed-visit chart (Failed Verification Analysis tab) ------
  var byFlwChartRef = React.useRef(null);
  var byFlwChartInstance = React.useRef(null);

  React.useEffect(
    function () {
      if (activeTab !== 'failed_analysis') return;
      if (!byFlwChartRef.current || !window.Chart) return;
      if (byFlwChartInstance.current) byFlwChartInstance.current.destroy();

      byFlwChartInstance.current = new window.Chart(byFlwChartRef.current, {
        type: 'bar',
        data: {
          labels: byFlwFailureStats.map(function (f) {
            return (
              flwCohort(f.username) +
              ' ' +
              f.username +
              ' (' +
              f.failedVisits +
              ' failed of ' +
              f.totalVisits +
              ')'
            );
          }),
          datasets: byFlwCombos.map(function (combo, i) {
            return {
              label: combo,
              data: byFlwFailureStats.map(function (f) {
                return f.combos[combo] || 0;
              }),
              backgroundColor: comboColor(i),
            };
          }),
        },
        options: {
          indexAxis: 'y',
          responsive: true,
          maintainAspectRatio: false,
          scales: {
            x: { stacked: true, beginAtZero: true, ticks: { precision: 0 } },
            y: { stacked: true },
          },
          plugins: { legend: { position: 'bottom' } },
        },
      });

      return function () {
        if (byFlwChartInstance.current) byFlwChartInstance.current.destroy();
      };
    },
    [byFlwFailureStats, byFlwCombos, activeTab],
  );

  // --- GPS distance-vs-accuracy scatter (Failed Verification Analysis) ---
  var homeGpsChartRef = React.useRef(null);
  var homeGpsChartInstance = React.useRef(null);
  var facilityGpsChartRef = React.useRef(null);
  var facilityGpsChartInstance = React.useRef(null);

  function buildGpsScatterChart(canvasEl, scatter) {
    return new window.Chart(canvasEl, {
      type: 'scatter',
      data: {
        datasets: [
          {
            label: 'Pass (≤200m)',
            data: scatter.pass,
            backgroundColor: '#22c55e',
          },
          {
            label: 'Fail (>200m)',
            data: scatter.fail,
            backgroundColor: '#ef4444',
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: {
          x: {
            beginAtZero: true,
            title: { display: true, text: 'Distance from previous point (m)' },
          },
          y: {
            beginAtZero: true,
            title: { display: true, text: 'GPS accuracy (m)' },
          },
        },
        plugins: {
          legend: { position: 'bottom' },
          tooltip: {
            callbacks: {
              label: function (context) {
                var p = context.raw;
                return (
                  context.dataset.label +
                  ': ' +
                  p.x +
                  'm, ' +
                  p.y +
                  'm accuracy -- FLW ' +
                  (p.username || 'unknown')
                );
              },
            },
          },
        },
      },
    });
  }

  React.useEffect(
    function () {
      if (activeTab !== 'failed_analysis') return;
      if (!homeGpsChartRef.current || !window.Chart) return;
      if (homeGpsChartInstance.current) homeGpsChartInstance.current.destroy();
      homeGpsChartInstance.current = buildGpsScatterChart(
        homeGpsChartRef.current,
        homeGpsScatter,
      );
      return function () {
        if (homeGpsChartInstance.current)
          homeGpsChartInstance.current.destroy();
      };
    },
    [homeGpsScatter, activeTab],
  );

  React.useEffect(
    function () {
      if (activeTab !== 'failed_analysis') return;
      if (!facilityGpsChartRef.current || !window.Chart) return;
      if (facilityGpsChartInstance.current)
        facilityGpsChartInstance.current.destroy();
      facilityGpsChartInstance.current = buildGpsScatterChart(
        facilityGpsChartRef.current,
        facilityGpsScatter,
      );
      return function () {
        if (facilityGpsChartInstance.current)
          facilityGpsChartInstance.current.destroy();
      };
    },
    [facilityGpsScatter, activeTab],
  );

  // --- GPS fails over time + per-FLW GPS/calibration table (Failed ------
  // Verification Analysis). Built from the same failedAnalysisDisplayRows.
  function visitDay(row) {
    var d = row.visit_datetime || row.visit_date || '';
    return typeof d === 'string' && d.length >= 10 ? d.slice(0, 10) : '';
  }

  // One entry per calendar day from the first to the last day that had a
  // failed GPS check (days without one included as zeros, so the time axis
  // is even). Each entry counts failed GPS visits, those where the FLW
  // reported an app or GPS issue, and the failures by reason.
  var gpsFailsByDay = React.useMemo(
    function () {
      var byDay = {};
      var minDay = null;
      var maxDay = null;
      // GPS checks per day (pass or fail), for the fail % of that day.
      var checksByDay = {};
      failedAnalysisDisplayRows.forEach(function (row) {
        var g = gpsOutcome(row);
        if (g !== 'Pass' && g !== 'Fail') return;
        var d = visitDay(row);
        if (d) checksByDay[d] = (checksByDay[d] || 0) + 1;
      });
      failedAnalysisDisplayRows.forEach(function (row) {
        if (gpsOutcome(row) !== 'Fail') return;
        var day = visitDay(row);
        if (!day) return;
        if (!byDay[day]) {
          byDay[day] = { total: 0, issue: 0, kinds: {} };
        }
        byDay[day].total += 1;
        if (reportedAppGpsIssue(row)) byDay[day].issue += 1;
        var kind = gpsFailKind(row);
        byDay[day].kinds[kind] = (byDay[day].kinds[kind] || 0) + 1;
        if (minDay === null || day < minDay) minDay = day;
        if (maxDay === null || day > maxDay) maxDay = day;
      });
      var days = [];
      if (minDay === null) return days;
      var cursor = new Date(minDay + 'T00:00:00Z');
      var end = new Date(maxDay + 'T00:00:00Z');
      while (cursor <= end) {
        var key = cursor.toISOString().slice(0, 10);
        var e = byDay[key] || { total: 0, issue: 0, kinds: {} };
        var ck = checksByDay[key] || 0;
        days.push({
          day: key,
          total: e.total,
          issue: e.issue,
          kinds: e.kinds,
          checks: ck,
          failPct: ck ? Math.round((e.total / ck) * 1000) / 10 : null,
        });
        cursor = new Date(cursor.getTime() + 86400000);
      }
      return days;
    },
    [failedAnalysisDisplayRows],
  );

  // One row per FLW with any visit in the current filter.
  var gpsCalibrationByFlw = React.useMemo(
    function () {
      var by = {};
      failedAnalysisDisplayRows.forEach(function (row) {
        var u = row.username;
        if (!u) return;
        if (!by[u]) {
          by[u] = {
            username: u,
            visits: 0,
            gpsFails: 0,
            issueForms: 0,
            calibOn: false,
            calibForms: 0,
            calibPoints: [],
          };
        }
        var e = by[u];
        e.visits += 1;
        if (gpsOutcome(row) === 'Fail') e.gpsFails += 1;
        if (reportedAppGpsIssue(row)) e.issueForms += 1;
        if (row.calib_status) e.calibOn = true;
      });
      // Calibration readings (not the FLW's initial home capture), for FLWs
      // in the current filter -- including one with no visits in it.
      flwHomePoints.forEach(function (p) {
        if (!p.isCalibration || !eligibleUsernames[p.username]) return;
        if (
          failedFlwFilter.length > 0 &&
          failedFlwFilter.indexOf(p.username) === -1
        )
          return;
        if (!by[p.username]) {
          by[p.username] = {
            username: p.username,
            visits: 0,
            gpsFails: 0,
            issueForms: 0,
            calibOn: false,
            calibForms: 0,
            calibPoints: [],
          };
        }
        by[p.username].calibOn = true;
        by[p.username].calibForms += 1;
        by[p.username].calibPoints.push(p);
      });
      return Object.keys(by)
        .map(function (u) {
          return by[u];
        })
        .sort(function (a, b) {
          return (
            b.gpsFails - a.gpsFails || a.username.localeCompare(b.username)
          );
        });
    },
    [
      failedAnalysisDisplayRows,
      flwHomePoints,
      eligibleUsernames,
      failedFlwFilter,
    ],
  );

  // Per-FLW GPS check results: how many GPS checks came back unverifiable
  // or failed, and why the failures failed. A GPS check is a visit where the
  // form recorded a GPS result (yes / no / unverifiable) and verification
  // was not skipped on purpose. Sorted highest fail rate first.
  var gpsFailRateByFlw = React.useMemo(
    function () {
      var by = {};
      failedAnalysisDisplayRows.forEach(function (row) {
        var m = row.gps_visit_verification_matches;
        if (m !== 'yes' && m !== 'no' && m !== 'unverifiable') return;
        if (linkedToRegistration(row) || row.hide_verification === '1') return;
        var u = row.username;
        if (!u) return;
        if (!by[u]) {
          by[u] = {
            username: u,
            checks: 0,
            unverifiable: 0,
            fails: 0,
            near: 0,
            far: 0,
            both: 0,
            other: 0,
          };
        }
        var e = by[u];
        e.checks += 1;
        if (m === 'unverifiable') e.unverifiable += 1;
        if (m === 'no') {
          e.fails += 1;
          var kind = gpsFailKind(row);
          if (kind === 'near_flw_home') e.near += 1;
          else if (kind === 'far_mother_home') e.far += 1;
          else if (kind === 'both') e.both += 1;
          else e.other += 1;
        }
      });
      return Object.keys(by)
        .map(function (u) {
          return by[u];
        })
        .sort(function (a, b) {
          var ra = a.fails / a.checks;
          var rb = b.fails / b.checks;
          return (
            rb - ra || b.fails - a.fails || a.username.localeCompare(b.username)
          );
        });
    },
    [failedAnalysisDisplayRows],
  );

  function pctWithN(n, d) {
    if (!d) return '--';
    return Math.round((n / d) * 1000) / 10 + '% (n=' + n + ')';
  }

  // One merged per-FLW GPS table: GPS check results plus home calibration.
  // An FLW appears if they have GPS checks or visits in the filter, or a
  // calibration reading; the GPS columns are blank when there are no checks.
  var gpsFlwRows = React.useMemo(
    function () {
      var by = {};
      gpsFailRateByFlw.forEach(function (g) {
        by[g.username] = { username: g.username, g: g, c: null };
      });
      gpsCalibrationByFlw.forEach(function (c) {
        if (!by[c.username])
          by[c.username] = { username: c.username, g: null, c: c };
        else by[c.username].c = c;
      });
      return Object.keys(by)
        .map(function (u) {
          return by[u];
        })
        .sort(function (a, b) {
          var ra = a.g ? a.g.fails / a.g.checks : -1;
          var rb = b.g ? b.g.fails / b.g.checks : -1;
          return (
            rb - ra ||
            (b.g ? b.g.fails : 0) - (a.g ? a.g.fails : 0) ||
            a.username.localeCompare(b.username)
          );
        });
    },
    [gpsFailRateByFlw, gpsCalibrationByFlw],
  );

  var gpsFailsByDayChartRef = React.useRef(null);
  var gpsFailsByDayChartInstance = React.useRef(null);
  var gpsFailReasonByDayChartRef = React.useRef(null);
  var gpsFailReasonByDayChartInstance = React.useRef(null);

  React.useEffect(
    function () {
      if (activeTab !== 'failed_analysis') return;
      if (!gpsFailsByDayChartRef.current || !window.Chart) return;
      if (gpsFailsByDayChartInstance.current)
        gpsFailsByDayChartInstance.current.destroy();
      gpsFailsByDayChartInstance.current = new window.Chart(
        gpsFailsByDayChartRef.current,
        {
          type: 'bar',
          data: {
            labels: gpsFailsByDay.map(function (d) {
              return d.day;
            }),
            datasets: [
              {
                label: 'Reported app or GPS issue',
                data: gpsFailsByDay.map(function (d) {
                  return d.issue;
                }),
                backgroundColor: '#f59e0b',
                stack: 'fails',
              },
              {
                label: 'Other failed GPS visits',
                data: gpsFailsByDay.map(function (d) {
                  return d.total - d.issue;
                }),
                backgroundColor: '#ef4444',
                stack: 'fails',
              },
              {
                type: 'line',
                label: "Fail % of that day's GPS checks",
                data: gpsFailsByDay.map(function (d) {
                  return d.failPct;
                }),
                borderColor: '#111827',
                backgroundColor: '#111827',
                yAxisID: 'pct',
                spanGaps: true,
                pointRadius: 2,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              x: { stacked: true },
              y: { stacked: true, beginAtZero: true, ticks: { precision: 0 } },
              pct: {
                position: 'right',
                beginAtZero: true,
                max: 100,
                grid: { drawOnChartArea: false },
                title: { display: true, text: 'Fail %' },
              },
            },
            plugins: {
              tooltip: {
                callbacks: {
                  footer: function (items) {
                    var d = gpsFailsByDay[items[0].dataIndex];
                    return 'Total failed GPS visits: ' + d.total;
                  },
                },
              },
            },
          },
        },
      );
      return function () {
        if (gpsFailsByDayChartInstance.current)
          gpsFailsByDayChartInstance.current.destroy();
      };
    },
    [gpsFailsByDay, activeTab],
  );

  React.useEffect(
    function () {
      if (activeTab !== 'failed_analysis') return;
      if (!gpsFailReasonByDayChartRef.current || !window.Chart) return;
      if (gpsFailReasonByDayChartInstance.current)
        gpsFailReasonByDayChartInstance.current.destroy();
      gpsFailReasonByDayChartInstance.current = new window.Chart(
        gpsFailReasonByDayChartRef.current,
        {
          type: 'bar',
          data: {
            labels: gpsFailsByDay.map(function (d) {
              return d.day;
            }),
            datasets: GPS_FAIL_KINDS.map(function (k) {
              return {
                label: k.label,
                data: gpsFailsByDay.map(function (d) {
                  return d.kinds[k.key] || 0;
                }),
                backgroundColor: k.color,
                stack: 'reasons',
              };
            }).concat([
              {
                type: 'line',
                label: "Fail % of that day's GPS checks",
                data: gpsFailsByDay.map(function (d) {
                  return d.failPct;
                }),
                borderColor: '#111827',
                backgroundColor: '#111827',
                yAxisID: 'pct',
                spanGaps: true,
                pointRadius: 2,
              },
            ]),
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              x: { stacked: true },
              y: { stacked: true, beginAtZero: true, ticks: { precision: 0 } },
              pct: {
                position: 'right',
                beginAtZero: true,
                max: 100,
                grid: { drawOnChartArea: false },
                title: { display: true, text: 'Fail %' },
              },
            },
            plugins: {
              tooltip: {
                callbacks: {
                  footer: function (items) {
                    var d = gpsFailsByDay[items[0].dataIndex];
                    return 'Total failed GPS visits: ' + d.total;
                  },
                },
              },
            },
          },
        },
      );
      return function () {
        if (gpsFailReasonByDayChartInstance.current)
          gpsFailReasonByDayChartInstance.current.destroy();
      };
    },
    [gpsFailsByDay, activeTab],
  );

  // --- Home GPS mismatch reasons chart (Failed Verification Analysis) ----
  var homeGpsMismatchReasonChartRef = React.useRef(null);
  var homeGpsMismatchReasonChartInstance = React.useRef(null);

  React.useEffect(
    function () {
      if (activeTab !== 'failed_analysis') return;
      if (!homeGpsMismatchReasonChartRef.current || !window.Chart) return;
      if (homeGpsMismatchReasonChartInstance.current)
        homeGpsMismatchReasonChartInstance.current.destroy();

      homeGpsMismatchReasonChartInstance.current = new window.Chart(
        homeGpsMismatchReasonChartRef.current,
        {
          type: 'bar',
          data: {
            labels: homeGpsMismatchReasonStats.map(function (s) {
              return s.label;
            }),
            datasets: [
              {
                label: 'Visits',
                data: homeGpsMismatchReasonStats.map(function (s) {
                  return s.count;
                }),
                backgroundColor: '#3b82f6',
              },
            ],
          },
          options: {
            indexAxis: 'y',
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              x: { beginAtZero: true, ticks: { precision: 0 } },
              y: {},
            },
            plugins: { legend: { display: false } },
          },
        },
      );
      return function () {
        if (homeGpsMismatchReasonChartInstance.current)
          homeGpsMismatchReasonChartInstance.current.destroy();
      };
    },
    [homeGpsMismatchReasonStats, activeTab],
  );

  // --- Final verification pass rate by GPS distance chart (Failed --------
  // Verification Analysis)
  var gpsDistancePassRateChartRef = React.useRef(null);
  var gpsDistancePassRateChartInstance = React.useRef(null);

  React.useEffect(
    function () {
      if (activeTab !== 'failed_analysis') return;
      if (!gpsDistancePassRateChartRef.current || !window.Chart) return;
      if (gpsDistancePassRateChartInstance.current)
        gpsDistancePassRateChartInstance.current.destroy();

      gpsDistancePassRateChartInstance.current = new window.Chart(
        gpsDistancePassRateChartRef.current,
        {
          type: 'bar',
          data: {
            labels: gpsDistancePassRateStats.map(function (s) {
              return s.category;
            }),
            datasets: [
              {
                label: 'Final verification pass rate',
                data: gpsDistancePassRateStats.map(function (s) {
                  return s.passPct;
                }),
                backgroundColor: gpsDistancePassRateStats.map(function (s) {
                  return s.category === OTHER_LOCATION_CATEGORY ||
                    s.category === NO_PRIOR_GPS_CATEGORY
                    ? '#9ca3af'
                    : '#3b82f6';
                }),
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            scales: {
              x: { ticks: { maxRotation: 60, minRotation: 60 } },
              y: {
                beginAtZero: true,
                max: 100,
                title: { display: true, text: 'Pass rate (%)' },
                ticks: {
                  callback: function (v) {
                    return v + '%';
                  },
                },
              },
            },
            plugins: {
              legend: { display: false },
              tooltip: {
                callbacks: {
                  label: function (context) {
                    var s = gpsDistancePassRateStats[context.dataIndex];
                    return (
                      s.passPct +
                      '% pass (n=' +
                      s.verifiedTotal +
                      ': ' +
                      s.pass +
                      ' pass, ' +
                      s.fail +
                      ' fail, ' +
                      s.pending +
                      ' pending)'
                    );
                  },
                },
              },
            },
          },
        },
      );
      return function () {
        if (gpsDistancePassRateChartInstance.current)
          gpsDistancePassRateChartInstance.current.destroy();
      };
    },
    [gpsDistancePassRateStats, activeTab],
  );

  // --- Mother question fail rate chart (Failed Verification Analysis) ----
  var motherQChartRef = React.useRef(null);
  var motherQChartInstance = React.useRef(null);

  React.useEffect(
    function () {
      if (activeTab !== 'failed_analysis') return;
      if (!motherQChartRef.current || !window.Chart) return;
      if (motherQChartInstance.current) motherQChartInstance.current.destroy();

      motherQChartInstance.current = new window.Chart(motherQChartRef.current, {
        type: 'bar',
        data: {
          labels: motherQuestionFailRateStats.map(function (s) {
            return s.label + ' -- ' + s.failRate + '% fail (n=' + s.total + ')';
          }),
          datasets: [
            {
              label: 'Correct',
              data: motherQuestionFailRateStats.map(function (s) {
                return s.correct;
              }),
              backgroundColor: '#22c55e',
            },
            {
              label: 'Incorrect',
              data: motherQuestionFailRateStats.map(function (s) {
                return s.incorrect;
              }),
              backgroundColor: '#ef4444',
            },
          ],
        },
        options: {
          indexAxis: 'y',
          responsive: true,
          maintainAspectRatio: false,
          scales: {
            x: {
              stacked: true,
              beginAtZero: true,
              ticks: { precision: 0 },
              title: { display: true, text: 'Responses' },
            },
            y: { stacked: true },
          },
          plugins: { legend: { position: 'bottom' } },
          // Chart.js has no built-in hover tooltip for axis tick labels
          // (its tooltip plugin only responds to bar/point elements), so
          // hovering a question name uses the browser's own native title
          // tooltip instead: on every mousemove over the canvas, check
          // whether the cursor is in the y-axis label gutter (left of
          // chartArea) and, if so, which row it's over (rows are an even
          // split of chartArea's height, one per category), then set the
          // canvas's title to that row's exact form question text. Cleared
          // via onMouseLeave on the <canvas> itself below.
          onHover: function (event, _activeElements, chart) {
            var canvas = chart.canvas;
            var area = chart.chartArea;
            var x = event.x;
            var y = event.y;
            var count = motherQuestionFailRateStats.length;
            if (
              count === 0 ||
              x === null ||
              x === undefined ||
              x >= area.left ||
              y === null ||
              y === undefined ||
              y < area.top ||
              y > area.bottom
            ) {
              canvas.title = '';
              return;
            }
            var rowHeight = (area.bottom - area.top) / count;
            var idx = Math.floor((y - area.top) / rowHeight);
            if (idx < 0 || idx >= count) {
              canvas.title = '';
              return;
            }
            canvas.title = motherQuestionFailRateStats[idx].questionText || '';
          },
        },
      });

      return function () {
        if (motherQChartInstance.current)
          motherQChartInstance.current.destroy();
      };
    },
    [motherQuestionFailRateStats, activeTab],
  );

  // --- GPS Map tab (Mapbox GL via the shared ConnectMap helper) -----------
  // NOT plain Leaflet + raw OpenStreetMap tiles -- that was this tab's
  // first cut, and OSM's volunteer-run tile servers block exactly this kind
  // of unproxied, un-registered production traffic (their usage policy,
  // osm.wiki/Blocked), so the basemap came back as a wall of 403s. Mapbox
  // GL via window.ConnectMap.createMap() is the SAME properly-licensed
  // basemap pipeline verified_monitoring_render.js already uses (a real
  // token injected server-side as window.MAPBOX_TOKEN -- see
  // connect_labs/static/maps/connect_map.js). ConnectMap/PlanLayers still
  // have no line layer or non-circle marker, so markers are hand-rolled
  // DOM elements via mapboxgl.Marker (circle = registration, square =
  // visit -- same look as the original Leaflet divIcons, just a different
  // map engine underneath); the connecting lines are a single GeoJSON line
  // layer via ConnectMap.setSource.
  //
  // The whole map is destroyed and recreated every time this effect runs
  // (not reused across redraws) -- same "tear down and rebuild" pattern
  // this file already uses for every Chart.js instance. That's deliberate:
  // this tab's container <div> is unmounted whenever the user switches to
  // another tab ({activeTab === 'gps_map' && (...)} below), so a map
  // instance saved in a ref would otherwise end up bound to a detached,
  // garbage DOM node the next time this tab is revisited.
  var gpsMapDivRef = React.useRef(null);
  var _mapLibReady = React.useState(
    typeof window !== 'undefined' && !!window.ConnectMap && !!window.mapboxgl,
  );
  var mapLibReady = _mapLibReady[0];
  var setMapLibReady = _mapLibReady[1];

  React.useEffect(
    function () {
      if (mapLibReady) return undefined;
      var t = setInterval(function () {
        if (window.ConnectMap && window.mapboxgl) {
          setMapLibReady(true);
          clearInterval(t);
        }
      }, 150);
      return function () {
        clearInterval(t);
      };
    },
    [mapLibReady],
  );

  React.useEffect(
    function () {
      if (activeTab !== 'gps_map') return undefined;
      if (!mapLibReady || !gpsMapDivRef.current) return undefined;
      var CM = window.ConnectMap;
      var map = CM.createMap(gpsMapDivRef.current, {
        center: [8.5, 9.6],
        zoom: 7,
        style: 'mapbox://styles/mapbox/light-v11',
      });
      var markers = [];

      function draw() {
        var allPoints = [];
        var lineFeatures = [];
        var accuracyFeatures = [];

        function pushAccuracyCircle(lat, lon, accuracy, color) {
          if (typeof accuracy !== 'number' || !(accuracy > 0)) return;
          accuracyFeatures.push({
            type: 'Feature',
            properties: { color: color },
            geometry: {
              type: 'Polygon',
              coordinates: [makeGeoCirclePolygon(lat, lon, accuracy)],
            },
          });
        }

        filteredMotherGpsChains.forEach(function (chain) {
          var regLngLat = chain.registration
            ? [chain.registration.lon, chain.registration.lat]
            : null;

          if (regLngLat) {
            allPoints.push({
              type: 'Feature',
              geometry: { type: 'Point', coordinates: regLngLat },
            });
            pushAccuracyCircle(
              chain.registration.lat,
              chain.registration.lon,
              chain.registration.accuracy,
              chain.color,
            );
            var regEl = document.createElement('div');
            regEl.style.cssText =
              'width:14px;height:14px;border-radius:9999px;background:' +
              chain.color +
              ';border:1.5px solid #fff;box-shadow:0 0 0 1px rgba(0,0,0,0.35);cursor:pointer;';
            regEl.title =
              'Registration -- mother ' +
              chain.motherCaseId +
              '\n' +
              formatVisitDateTime(chain.registrationDatetime) +
              '\nLocation: ' +
              registrationLocationTypeLabel(chain.registrationLocationType) +
              '\nFLW: ' +
              (chain.flwUsername || 'unknown') +
              (typeof chain.registration.accuracy === 'number'
                ? '\nGPS accuracy: ~' +
                  Math.round(chain.registration.accuracy) +
                  'm'
                : '');
            markers.push(
              new window.mapboxgl.Marker({ element: regEl, anchor: 'center' })
                .setLngLat(regLngLat)
                .addTo(map),
            );
          }

          chain.visits.forEach(function (visit) {
            var visitLngLat = [visit.lon, visit.lat];
            allPoints.push({
              type: 'Feature',
              geometry: { type: 'Point', coordinates: visitLngLat },
            });
            pushAccuracyCircle(
              visit.lat,
              visit.lon,
              visit.accuracy,
              chain.color,
            );

            if (regLngLat) {
              lineFeatures.push({
                type: 'Feature',
                properties: { color: chain.color },
                geometry: {
                  type: 'LineString',
                  coordinates: [regLngLat, visitLngLat],
                },
              });
            }

            var visitEl = document.createElement('div');
            visitEl.style.cssText =
              'width:11px;height:11px;background:' +
              chain.color +
              ';border:1px solid #fff;box-shadow:0 0 0 1px rgba(0,0,0,0.45);cursor:pointer;';
            visitEl.title =
              (visit.formName || 'Visit') +
              ' #' +
              (visit.visitNumber || '?') +
              '\n' +
              formatVisitDateTime(visit.visitDatetime) +
              '\nLocation: ' +
              locationTypeLabel(visit.locationType) +
              '\nMother: ' +
              chain.motherCaseId +
              '\nFLW: ' +
              (visit.username || 'unknown') +
              (typeof visit.accuracy === 'number'
                ? '\nGPS accuracy: ~' + Math.round(visit.accuracy) + 'm'
                : '');
            markers.push(
              new window.mapboxgl.Marker({
                element: visitEl,
                anchor: 'center',
              })
                .setLngLat(visitLngLat)
                .addTo(map),
            );
          });
        });

        // FLW home points (the initial home-location capture and any
        // calibration readings): a house marker with its GPS accuracy ring.
        filteredHomePoints.forEach(function (p) {
          var color = flwMapColor(p.username);
          allPoints.push({
            type: 'Feature',
            geometry: { type: 'Point', coordinates: [p.lon, p.lat] },
          });
          pushAccuracyCircle(p.lat, p.lon, p.accuracy, color);
          var homeEl = document.createElement('div');
          var size = p.isCalibration ? 20 : 26;
          homeEl.style.cssText =
            'width:' +
            size +
            'px;height:' +
            size +
            'px;border-radius:9999px;background:#fff;border:2px solid ' +
            color +
            ';display:flex;align-items:center;justify-content:center;font-size:' +
            (size - 9) +
            'px;line-height:1;cursor:pointer;box-shadow:0 0 0 1px rgba(0,0,0,0.25);';
          homeEl.textContent = '\u{1F3E0}';
          homeEl.title =
            (p.isCalibration
              ? 'FLW home calibration reading' + (p.round ? ' ' + p.round : '')
              : 'FLW home location (initial capture)') +
            '\nFLW: ' +
            p.username +
            '\n' +
            formatVisitDateTime(p.submittedAt) +
            (typeof p.accuracy === 'number'
              ? '\nGPS accuracy: ~' + Math.round(p.accuracy) + 'm'
              : '');
          markers.push(
            new window.mapboxgl.Marker({ element: homeEl, anchor: 'center' })
              .setLngLat([p.lon, p.lat])
              .addTo(map),
          );
        });

        CM.setSource(map, 'gps-map-accuracy', {
          type: 'FeatureCollection',
          features: accuracyFeatures,
        });
        if (!map.getLayer('gps-map-accuracy')) {
          map.addLayer({
            id: 'gps-map-accuracy',
            type: 'fill',
            source: 'gps-map-accuracy',
            paint: {
              'fill-color': ['get', 'color'],
              'fill-opacity': 0.12,
              'fill-outline-color': ['get', 'color'],
            },
          });
        }

        CM.setSource(map, 'gps-map-lines', {
          type: 'FeatureCollection',
          features: lineFeatures,
        });
        if (!map.getLayer('gps-map-lines')) {
          map.addLayer({
            id: 'gps-map-lines',
            type: 'line',
            source: 'gps-map-lines',
            paint: {
              'line-color': ['get', 'color'],
              'line-width': 2,
              'line-opacity': 0.55,
            },
          });
        }

        if (allPoints.length > 0) {
          CM.fit(map, { type: 'FeatureCollection', features: allPoints }, 40);
        }
      }

      if (map.isStyleLoaded()) draw();
      else map.on('load', draw);

      return function () {
        markers.forEach(function (m) {
          m.remove();
        });
        map.remove();
      };
    },
    [activeTab, mapLibReady, filteredMotherGpsChains, filteredHomePoints],
  );

  var summaryCards = (
    <div className="grid grid-cols-1 gap-4 sm:grid-cols-4">
      <div className="rounded-lg border border-green-200 bg-green-50 p-4 shadow-sm">
        <div className="text-3xl font-bold text-green-700">
          {summary.passPct}%
        </div>
        <div className="text-gray-600">
          Passed Verification (n={summary.passCount})
        </div>
      </div>
      <div
        className="rounded-lg border border-yellow-200 bg-yellow-50 p-4 shadow-sm"
        title="Pending Audit visits whose document photo is NOT pending: another check (GPS, QR, Signature, Mother Questions) is pending, or no check is flagged."
      >
        <div className="text-3xl font-bold text-yellow-700">
          {(summary.verifiedTotal > 0
            ? Math.round(
                ((summary.pendingCount - summary.pendingPhoto) /
                  summary.verifiedTotal) *
                  100,
              )
            : 0) + '%'}
        </div>
        <div className="text-gray-600">
          Pending Audit other (n={summary.pendingCount - summary.pendingPhoto})
        </div>
      </div>
      <div
        className="rounded-lg border border-amber-200 bg-amber-50 p-4 shadow-sm"
        title="Pending Audit visits whose document photo is still pending review."
      >
        <div className="text-3xl font-bold text-amber-700">
          {(summary.verifiedTotal > 0
            ? Math.round((summary.pendingPhoto / summary.verifiedTotal) * 100)
            : 0) + '%'}
        </div>
        <div className="text-gray-600">
          Pending Photo Audit (n={summary.pendingPhoto})
        </div>
        <div className="mt-1 text-xs text-gray-600">
          {summary.pendingPhotoNoAudit +
            ' not in an audit, ' +
            summary.pendingPhotoInAudit +
            ' in an audit, not reviewed' +
            (summary.pendingPhotoReviewed > 0
              ? ', ' + summary.pendingPhotoReviewed + ' reviewed, still pending'
              : '')}
        </div>
      </div>
      <div className="rounded-lg border border-red-200 bg-red-50 p-4 shadow-sm">
        <div className="text-3xl font-bold text-red-700">
          {summary.failPct}%
        </div>
        <div className="text-gray-600">
          Failed Verification (n={summary.failCount})
        </div>
      </div>
    </div>
  );

  // --- UAT tab: which method columns to show ------------------------------
  // V3 and V4 dropped QR, Signature and Mother Questions, so those columns
  // are hidden when V3 or V4 is selected, or when no FLW has a result.
  function uatMethodShown(label) {
    if (label !== 'QR' && label !== 'Signature' && label !== 'Mother Questions')
      return true;
    if (appVersionFilter === 'v3' || appVersionFilter === 'v4') return false;
    return perFlwMethodStats.some(function (f) {
      return f.methodTallies.some(function (mt) {
        return mt.label === label && mt.attempted > 0;
      });
    });
  }

  // --- Tab 3: FLW results table (overall, GPS and calibration) -----------
  var _gpsSort = React.useState({ key: 'overallFailRate', dir: -1 });
  var gpsSort = _gpsSort[0];
  var setGpsSort = _gpsSort[1];
  var gpsFlwTable = React.useMemo(
    function () {
      var per = {};
      failedAnalysisDisplayRows.forEach(function (row) {
        var u = row.username;
        if (!u) return;
        if (!per[u]) per[u] = { visits: 0, overallFails: 0, reasons: {} };
        per[u].visits += 1;
        if (row.visit_verification_outcome === 'Fail') per[u].overallFails += 1;
        if (gpsOutcome(row) === 'Fail') {
          var r = gpsReasonValue(row);
          if (r) per[u].reasons[r] = (per[u].reasons[r] || 0) + 1;
        }
      });
      var rows = gpsFlwRows
        .filter(function (r) {
          return meetsMinVisits(r.username);
        })
        .map(function (r) {
          var p = per[r.username] || {
            visits: 0,
            overallFails: 0,
            reasons: {},
          };
          var g = r.g || {
            checks: 0,
            unverifiable: 0,
            fails: 0,
            near: 0,
            far: 0,
            both: 0,
          };
          var top = null;
          Object.keys(p.reasons).forEach(function (k) {
            if (!top || p.reasons[k] > p.reasons[top]) top = k;
          });
          var pts = (r.c && r.c.calibPoints) || [];
          var calibFirst = pts.length
            ? String(pts[0].submittedAt || '').slice(0, 10)
            : '';
          var calibLast = pts.length
            ? String(pts[pts.length - 1].submittedAt || '').slice(0, 10)
            : '';
          return {
            username: r.username,
            cohort: flwCohort(r.username),
            visits: p.visits,
            overallFails: p.overallFails,
            overallFailRate: p.visits ? p.overallFails / p.visits : -1,
            checks: g.checks,
            gpsFails: g.fails,
            gpsFailRate: g.checks ? g.fails / g.checks : -1,
            unverifiable: g.unverifiable,
            near: g.near,
            far: g.far,
            both: g.both,
            topReason: top
              ? gpsMismatchReasonLabel(top) + ' (' + p.reasons[top] + ')'
              : '--',
            calibOn: !!(r.c && r.c.calibOn),
            calibDates: calibFirst
              ? calibFirst === calibLast
                ? calibFirst
                : calibFirst + ' to ' + calibLast
              : '',
            issueForms: r.c ? r.c.issueForms : 0,
            calibForms: r.c ? r.c.calibForms : 0,
            calibArea: r.c ? pointsBoxDiagonalM(r.c.calibPoints) : null,
            gpsRelearn: relearnLabel(r.username, 'gps'),
            photoRelearn: relearnLabel(r.username, 'photo'),
          };
        });
      var tot = { overallFails: 0, gpsFails: 0, unverifiable: 0 };
      rows.forEach(function (r) {
        tot.overallFails += r.overallFails;
        tot.gpsFails += r.gpsFails;
        tot.unverifiable += r.unverifiable;
      });
      rows.forEach(function (r) {
        r.shareOverall = tot.overallFails
          ? r.overallFails / tot.overallFails
          : 0;
        r.shareGps = tot.gpsFails ? r.gpsFails / tot.gpsFails : 0;
        r.shareUnverifiable = tot.unverifiable
          ? r.unverifiable / tot.unverifiable
          : 0;
      });
      var top5 = rows
        .slice()
        .sort(function (a, b) {
          return b.gpsFails - a.gpsFails;
        })
        .slice(0, 5)
        .reduce(function (s, r) {
          return s + r.gpsFails;
        }, 0);
      var key = gpsSort.key;
      var dir = gpsSort.dir;
      rows.sort(function (a, b) {
        var x = a[key];
        var y = b[key];
        if (typeof x === 'string' || typeof y === 'string')
          return dir * String(x).localeCompare(String(y));
        return (
          dir * ((x === null ? -1 : x) - (y === null ? -1 : y)) ||
          a.username.localeCompare(b.username)
        );
      });
      return { rows: rows, totals: tot, top5GpsFails: top5 };
    },
    [
      failedAnalysisDisplayRows,
      gpsFlwRows,
      gpsSort,
      minVisits,
      flwVisitCounts,
      flwCohortInfo,
      relearnByFlw,
    ],
  );
  function shareTxt(x) {
    return Math.round(x * 1000) / 10 + '%';
  }
  // [header, sort key, cell renderer]
  var GPS_FLW_COLUMNS = [
    [
      'FLW',
      'username',
      function (r) {
        return r.username;
      },
    ],
    [
      'Cohort',
      'cohort',
      function (r) {
        return r.cohort;
      },
    ],
    [
      'Visits',
      'visits',
      function (r) {
        return r.visits;
      },
    ],
    [
      'Overall fail rate',
      'overallFailRate',
      function (r) {
        return pctWithN(r.overallFails, r.visits);
      },
    ],
    [
      'Share of all overall fails',
      'shareOverall',
      function (r) {
        return shareTxt(r.shareOverall);
      },
    ],
    [
      'GPS checks',
      'checks',
      function (r) {
        return r.checks;
      },
    ],
    [
      'GPS failed',
      'gpsFailRate',
      function (r) {
        return pctWithN(r.gpsFails, r.checks);
      },
    ],
    [
      'Share of all GPS fails',
      'shareGps',
      function (r) {
        return shareTxt(r.shareGps);
      },
    ],
    [
      'Unverifiable',
      'unverifiable',
      function (r) {
        return pctWithN(r.unverifiable, r.checks);
      },
    ],
    [
      'Share of all unverifiable',
      'shareUnverifiable',
      function (r) {
        return shareTxt(r.shareUnverifiable);
      },
    ],
    [
      'Fails: too close to FLW home',
      'near',
      function (r) {
        return pctWithN(r.near, r.gpsFails);
      },
    ],
    [
      'Fails: too far from mother home',
      'far',
      function (r) {
        return pctWithN(r.far, r.gpsFails);
      },
    ],
    [
      'Fails: both',
      'both',
      function (r) {
        return pctWithN(r.both, r.gpsFails);
      },
    ],
    [
      'Most common mismatch reason',
      'topReason',
      function (r) {
        return r.topReason;
      },
    ],
    [
      'Calibration on',
      'calibOn',
      function (r) {
        return r.calibOn ? 'Yes' : 'No';
      },
    ],
    [
      'Calibration readings (dates)',
      'calibDates',
      function (r) {
        return r.calibDates || '--';
      },
    ],
    [
      'Forms with app/GPS issue reported',
      'issueForms',
      function (r) {
        return r.issueForms;
      },
    ],
    [
      'Calibration forms (excl. initial)',
      'calibForms',
      function (r) {
        return r.calibForms;
      },
    ],
    [
      'Calibration area (m)',
      'calibArea',
      function (r) {
        return r.calibArea !== null && r.calibArea !== undefined
          ? Math.round(r.calibArea).toLocaleString()
          : '--';
      },
    ],
    [
      'GPS relearn',
      'gpsRelearn',
      function (r) {
        return r.gpsRelearn;
      },
    ],
    [
      'Photo relearn',
      'photoRelearn',
      function (r) {
        return r.photoRelearn;
      },
    ],
  ];

  // --- Tab 3: failed GPS visits by distance band --------------------------
  var GPS_DISTANCE_BANDS = [
    { label: '200-500 m', min: 200, max: 500 },
    { label: '500 m-1 km', min: 500, max: 1000 },
    { label: '1-5 km', min: 1000, max: 5000 },
    { label: '5 km+', min: 5000, max: Infinity },
  ];
  var gpsFailDistanceBands = React.useMemo(
    function () {
      var out = GPS_DISTANCE_BANDS.map(function (b) {
        return {
          label: b.label,
          min: b.min,
          max: b.max,
          gpsFails: 0,
          overallFails: 0,
          issue: 0,
        };
      });
      var noDist = {
        label: 'No distance recorded',
        gpsFails: 0,
        overallFails: 0,
        issue: 0,
      };
      failedAnalysisDisplayRows.forEach(function (row) {
        if (gpsOutcome(row) !== 'Fail') return;
        var d = gpsDistanceMeters(row);
        var bucket = noDist;
        if (typeof d === 'number') {
          for (var i = 0; i < out.length; i++) {
            if (d > out[i].min && d <= out[i].max) bucket = out[i];
          }
          if (d <= 200) bucket = out[0];
        }
        bucket.gpsFails += 1;
        if (row.visit_verification_outcome === 'Fail') bucket.overallFails += 1;
        if (reportedAppGpsIssue(row)) bucket.issue += 1;
      });
      if (noDist.gpsFails) out.push(noDist);
      return out;
    },
    [failedAnalysisDisplayRows],
  );

  // --- Tab 3: document photos by FLW -------------------------------------
  var docPhotosByFlw = React.useMemo(
    function () {
      var by = {};
      failedAnalysisDisplayRows.forEach(function (row) {
        var u = row.username;
        if (!u || !meetsMinVisits(u)) return;
        if (!by[u])
          by[u] = {
            username: u,
            visits: 0,
            docYes: 0,
            docNo: 0,
            pass: 0,
            fail: 0,
            pending: 0,
          };
        var e = by[u];
        e.visits += 1;
        if (row.document_provided === 'yes') e.docYes += 1;
        else if (row.document_provided === 'no') e.docNo += 1;
        var p = documentPhotoOutcome(row);
        if (p === 'Pass') e.pass += 1;
        else if (p === 'Fail') e.fail += 1;
        else if (typeof p === 'string' && p.indexOf('Pending') !== -1)
          e.pending += 1;
      });
      return Object.keys(by)
        .map(function (u) {
          return by[u];
        })
        .sort(function (a, b) {
          var ra = a.pass + a.fail ? a.fail / (a.pass + a.fail) : -1;
          var rb = b.pass + b.fail ? b.fail / (b.pass + b.fail) : -1;
          return (
            rb - ra || b.docNo - a.docNo || a.username.localeCompare(b.username)
          );
        });
    },
    [failedAnalysisDisplayRows, minVisits, flwVisitCounts],
  );

  // --- Tab 3: unverifiable GPS visits ------------------------------------
  // The app marks a GPS check "unverifiable" when there is no saved GPS
  // point for that place yet (it saves this visit's point instead), so the
  // check cannot be made. Counted over visits with a GPS result (yes / no /
  // unverifiable), skipping visits where verification was skipped on purpose.
  var UNVERIF_LOCS = [
    { key: 'mothers_home', label: "Mother's home", color: '#6366f1' },
    { key: 'health_facility', label: 'Health facility', color: '#14b8a6' },
    { key: 'other', label: 'Other location', color: '#f59e0b' },
  ];
  var unverifStats = React.useMemo(
    function () {
      var byDay = {};
      var byFlw = {};
      var byType = {};
      var total = 0;
      var checks = 0;
      failedAnalysisDisplayRows.forEach(function (row) {
        var m = row.gps_visit_verification_matches;
        if (m !== 'yes' && m !== 'no' && m !== 'unverifiable') return;
        if (linkedToRegistration(row) || row.hide_verification === '1') return;
        checks += 1;
        var day = visitDay(row);
        var loc = row.where_is_the_visit_being_conducted || 'other';
        if (loc !== 'mothers_home' && loc !== 'health_facility') loc = 'other';
        var u = row.username || '(unknown)';
        var vn = Number(row.visit_number) || 0;
        var vtype =
          (row.form_name || 'Visit') +
          (vn === 1 ? ' (first visit)' : vn > 1 ? ' (later visit)' : '');
        if (day) {
          if (!byDay[day]) byDay[day] = { day: day, checks: 0, locs: {} };
          byDay[day].checks += 1;
        }
        if (!byFlw[u])
          byFlw[u] = { username: u, checks: 0, unverif: 0, locs: {}, later: 0 };
        byFlw[u].checks += 1;
        if (!byType[vtype])
          byType[vtype] = { type: vtype, checks: 0, unverif: 0, locs: {} };
        byType[vtype].checks += 1;
        if (m !== 'unverifiable') return;
        total += 1;
        if (day) byDay[day].locs[loc] = (byDay[day].locs[loc] || 0) + 1;
        byFlw[u].unverif += 1;
        byFlw[u].locs[loc] = (byFlw[u].locs[loc] || 0) + 1;
        if (vn > 1) byFlw[u].later += 1;
        byType[vtype].unverif += 1;
        byType[vtype].locs[loc] = (byType[vtype].locs[loc] || 0) + 1;
      });
      var days = Object.keys(byDay)
        .sort()
        .map(function (d) {
          var e = byDay[d];
          var n = UNVERIF_LOCS.reduce(function (s, l) {
            return s + (e.locs[l.key] || 0);
          }, 0);
          e.unverif = n;
          e.pct = e.checks ? Math.round((n / e.checks) * 1000) / 10 : null;
          return e;
        });
      var flws = Object.keys(byFlw)
        .map(function (k) {
          return byFlw[k];
        })
        .filter(function (f) {
          return f.unverif > 0 && meetsMinVisits(f.username);
        })
        .sort(function (a, b) {
          return b.unverif - a.unverif || a.username.localeCompare(b.username);
        });
      var top5 = flws.slice(0, 5).reduce(function (s, f) {
        return s + f.unverif;
      }, 0);
      var types = Object.keys(byType)
        .map(function (k) {
          return byType[k];
        })
        .sort(function (a, b) {
          return b.unverif - a.unverif;
        });
      return {
        days: days,
        flws: flws,
        types: types,
        total: total,
        checks: checks,
        top5: top5,
      };
    },
    [failedAnalysisDisplayRows, minVisits, flwVisitCounts],
  );

  var unverifDayChartRef = React.useRef(null);
  var unverifDayChartInstance = React.useRef(null);
  var unverifFlwChartRef = React.useRef(null);
  var unverifFlwChartInstance = React.useRef(null);
  React.useEffect(
    function () {
      if (activeTab !== 'failed_analysis' || !window.Chart) return;
      if (unverifDayChartInstance.current)
        unverifDayChartInstance.current.destroy();
      if (unverifFlwChartInstance.current)
        unverifFlwChartInstance.current.destroy();
      var days = unverifStats.days;
      if (unverifDayChartRef.current && days.length) {
        unverifDayChartInstance.current = new window.Chart(
          unverifDayChartRef.current,
          {
            type: 'bar',
            data: {
              labels: days.map(function (d) {
                return d.day;
              }),
              datasets: UNVERIF_LOCS.map(function (l) {
                return {
                  label: l.label,
                  data: days.map(function (d) {
                    return d.locs[l.key] || 0;
                  }),
                  backgroundColor: l.color,
                  stack: 'u',
                };
              }).concat([
                {
                  type: 'line',
                  label: "Unverifiable % of that day's GPS checks",
                  data: days.map(function (d) {
                    return d.pct;
                  }),
                  borderColor: '#111827',
                  backgroundColor: '#111827',
                  yAxisID: 'pct',
                  spanGaps: true,
                  pointRadius: 2,
                },
              ]),
            },
            options: {
              responsive: true,
              maintainAspectRatio: false,
              scales: {
                x: { stacked: true },
                y: {
                  stacked: true,
                  beginAtZero: true,
                  ticks: { precision: 0 },
                  title: { display: true, text: 'Unverifiable visits' },
                },
                pct: {
                  position: 'right',
                  beginAtZero: true,
                  max: 100,
                  grid: { drawOnChartArea: false },
                  title: { display: true, text: '%' },
                },
              },
              plugins: { legend: { position: 'bottom' } },
            },
          },
        );
      }
      var flws = unverifStats.flws.slice(0, 20);
      if (unverifFlwChartRef.current && flws.length) {
        unverifFlwChartInstance.current = new window.Chart(
          unverifFlwChartRef.current,
          {
            type: 'bar',
            data: {
              labels: flws.map(function (f) {
                return (
                  flwCohort(f.username) +
                  ' ' +
                  f.username +
                  ' (' +
                  f.unverif +
                  ' of ' +
                  f.checks +
                  ' GPS checks)'
                );
              }),
              datasets: UNVERIF_LOCS.map(function (l) {
                return {
                  label: l.label,
                  data: flws.map(function (f) {
                    return f.locs[l.key] || 0;
                  }),
                  backgroundColor: l.color,
                };
              }),
            },
            options: {
              indexAxis: 'y',
              responsive: true,
              maintainAspectRatio: false,
              scales: {
                x: {
                  stacked: true,
                  beginAtZero: true,
                  ticks: { precision: 0 },
                },
                y: { stacked: true },
              },
              plugins: { legend: { position: 'bottom' } },
            },
          },
        );
      }
      return function () {
        if (unverifDayChartInstance.current)
          unverifDayChartInstance.current.destroy();
        if (unverifFlwChartInstance.current)
          unverifFlwChartInstance.current.destroy();
      };
    },
    [unverifStats, activeTab],
  );

  // --- CSV download on every table ---------------------------------------
  // After each render, every table in the dashboard without a CSV button
  // gets one just above it. The CSV is what the table shows (current
  // filters and sort). Added outside React's own elements, so it survives
  // re-renders and covers tables added later.
  React.useEffect(function () {
    var root = document.querySelector('.vv-root');
    if (!root) return;
    var tables = root.querySelectorAll('table');
    for (var i = 0; i < tables.length; i++) {
      (function (table) {
        var wrap = table.parentElement;
        if (!wrap) return;
        for (var k = 0; k < wrap.children.length; k++) {
          if (
            wrap.children[k].getAttribute &&
            wrap.children[k].getAttribute('data-vv-csv')
          )
            return;
        }
        var btn = document.createElement('button');
        btn.setAttribute('data-vv-csv', '1');
        btn.textContent = 'Download CSV';
        btn.className =
          'vv-csv-btn mb-1 rounded border border-gray-300 bg-white px-2 py-0.5 text-xs text-gray-700 hover:bg-gray-50';
        btn.onclick = function () {
          var q = function (s) {
            s = String(s == null ? '' : s)
              .replace(/\s+/g, ' ')
              .trim();
            return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
          };
          var lines = [];
          var trs = table.querySelectorAll('tr');
          for (var r = 0; r < trs.length; r++) {
            var cells = trs[r].querySelectorAll('th,td');
            var vals = [];
            for (var c = 0; c < cells.length; c++)
              vals.push(q(cells[c].innerText));
            if (vals.length) lines.push(vals.join(','));
          }
          var box = table.closest('.rounded-lg') || wrap;
          var h = box.querySelector('h3,h4,h5');
          var name = ((h && h.innerText) || 'table')
            .toLowerCase()
            .replace(/[^a-z0-9]+/g, '_')
            .replace(/^_|_$/g, '')
            .slice(0, 60);
          var blob = new Blob(['﻿' + lines.join('\n')], {
            type: 'text/csv;charset=utf-8',
          });
          var a = document.createElement('a');
          a.href = URL.createObjectURL(blob);
          a.download =
            'mbw_' +
            name +
            '_' +
            new Date().toISOString().slice(0, 10) +
            '.csv';
          document.body.appendChild(a);
          a.click();
          setTimeout(function () {
            URL.revokeObjectURL(a.href);
            a.remove();
          }, 1000);
        };
        wrap.insertBefore(btn, table);
      })(tables[i]);
    }
  });

  // Frozen header row and first (FLW) column on every table: the table's
  // own box scrolls (up to 70% of the screen high) and the header and first
  // column stay put.
  var VV_TABLE_CSS =
    '.vv-root div:has(> table){max-height:70vh;overflow:auto}' +
    '.vv-root table thead th{position:sticky;top:0;z-index:3;background:#f9fafb}' +
    '.vv-root table tbody td:first-child{position:sticky;left:0;z-index:2;background:#fff}' +
    '.vv-root table thead th:first-child{left:0;z-index:4}' +
    '.vv-root .vv-csv-btn{position:sticky;left:0}';

  return (
    <div className="vv-root space-y-4">
      <style>{VV_TABLE_CSS}</style>
      <div>
        <h1 className="text-2xl font-bold">{definition.name}</h1>
        <p className="text-gray-600">{definition.description}</p>
      </div>

      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-gray-200 bg-white p-3 shadow-sm">
        <label className="flex cursor-pointer items-center gap-2 text-sm font-medium text-gray-700">
          <input
            type="checkbox"
            checked={excludeRegistrationVisits}
            onChange={function (e) {
              setExcludeRegistrationVisits(e.target.checked);
            }}
          />
          Exclude visits that happened with registration
        </label>
        <label className="ml-4 flex items-center gap-2 text-sm font-medium text-gray-700">
          App version
          <select
            className="rounded border border-gray-300 px-2 py-1 text-sm"
            value={appVersionFilter}
            onChange={function (e) {
              setAppVersionFilter(e.target.value);
            }}
          >
            <option value="all">All versions</option>
            <option value="v1">V1 verification workflow (builds 26-27)</option>
            <option value="v2">V2 verification workflow (build 30)</option>
            <option value="v3">V3 verification workflow (build 31)</option>
            <option value="v4">V4 verification workflow (build 32+)</option>
          </select>
        </label>
        <label className="ml-4 flex items-center gap-2 text-sm font-medium text-gray-700">
          Min visits per FLW
          <select
            className="rounded border border-gray-300 px-2 py-1 text-sm"
            value={minVisits}
            onChange={function (e) {
              setMinVisits(Number(e.target.value));
            }}
          >
            <option value={0}>Any</option>
            <option value={3}>3+</option>
            <option value={5}>5+</option>
            <option value={10}>10+</option>
            <option value={20}>20+</option>
          </select>
        </label>
        <span className="text-xs text-gray-500">
          Min visits applies to the FLW tables and the By FLW chart.
        </span>
      </div>

      {summary.total === 0 && (
        <div className="rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800">
          No verification-eligible visits loaded on this load. Production has
          real verification data -- if you expect to see it, this page most
          likely didn't fully load (a dropped connection, or data still
          loading). Try reloading before assuming there's genuinely nothing
          here.
        </div>
      )}

      <div className="flex items-end justify-between gap-4 border-b border-gray-200">
        <nav className="-mb-px flex gap-4">
          {TABS.map(function (t) {
            var isActive = activeTab === t.key;
            return (
              <button
                key={t.key}
                onClick={function () {
                  setActiveTab(t.key);
                }}
                className={
                  'whitespace-nowrap border-b-2 px-1 py-2 text-sm font-medium ' +
                  (isActive
                    ? 'border-blue-600 text-blue-700'
                    : 'border-transparent text-gray-500 hover:border-gray-300 hover:text-gray-700')
                }
              >
                {t.label}
              </button>
            );
          })}
        </nav>
        <div className="flex items-center gap-2 pb-2">
          {refreshMsg && (
            <span className="text-xs text-gray-500">{refreshMsg}</span>
          )}
          <button
            onClick={refreshData}
            disabled={!!refreshMsg}
            className={
              'whitespace-nowrap rounded border px-3 py-1 text-sm font-medium ' +
              (refreshMsg
                ? 'cursor-not-allowed border-gray-200 text-gray-400'
                : 'border-blue-600 text-blue-700 hover:bg-blue-50')
            }
          >
            {'↻'} Refresh data
          </button>
        </div>
      </div>

      {activeTab === 'summary' && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-3 rounded-lg border border-gray-200 bg-white p-3 shadow-sm">
            <span className="text-sm font-medium text-gray-700">FLW:</span>
            {renderFlwFilterDropdown(
              summaryFlwFilter,
              setSummaryFlwFilter,
              toggleSummaryFlwFilter,
              summaryFlwSearch,
              setSummaryFlwSearch,
              summaryFlwDropdownOpen,
              setSummaryFlwDropdownOpen,
            )}
            {summaryFlwFilter.length > 0 && (
              <span className="text-xs text-gray-500">
                Showing {summaryDisplayRows.length} of {displayRows.length}{' '}
                visits
              </span>
            )}
          </div>
          <div>
            <h3 className="text-sm font-semibold text-gray-900">
              Overall Verification Outcome (per visit)
            </h3>
            <p className="text-xs text-gray-500">
              Based on each visit's single Final verification outcome. The three
              percentages below are of visits that actually reached an outcome
              (so they sum to 100%) --{' '}
              {summary.total > summary.verifiedTotal ? (
                <span className="font-medium text-gray-700">
                  {summary.total - summary.verifiedTotal} of {summary.total}{' '}
                  visits in the current filter never reached one
                </span>
              ) : (
                'every visit in the current filter reached one'
              )}{' '}
              -- CommCare's own rule for who gets an overall verdict (not a
              dashboard filter) excluded them; see Definitions.
            </p>
          </div>
          {summaryCards}
          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <h3 className="text-sm font-semibold text-gray-900">
              V1, V2, V3 and V4 comparison
            </h3>
            <p className="mb-2 text-xs text-gray-500">
              Visits split by the verification workflow of the app build they
              were made on (ignores the App version filter above). Rates are %
              of that column's visits, except calibration and relearn, which are
              % of its FLWs. Visits only go back 90 days, so V1 thins out over
              time: save a snapshot to keep the V1 and V2 numbers.
            </p>
            <div className="mb-2 flex flex-wrap items-center gap-4 text-sm">
              <label className="flex cursor-pointer items-center gap-2 text-gray-700">
                <input
                  type="checkbox"
                  checked={sameV2Only}
                  onChange={function (e) {
                    setSameV2Only(e.target.checked);
                  }}
                />
                Same V2 FLWs only (original FLWs: cohort V1 or V2)
              </label>
              <button
                onClick={saveVersionSnapshot}
                className="rounded border border-gray-300 bg-white px-2 py-0.5 text-xs text-gray-700 hover:bg-gray-50"
              >
                {versionSnapshot
                  ? 'Update saved V1/V2 snapshot'
                  : 'Save V1/V2 snapshot'}
              </button>
              {versionSnapshot && (
                <span className="text-xs text-gray-500">
                  {'Snapshot saved ' +
                    versionSnapshot.saved_at +
                    (versionSnapshot.same_v2_only
                      ? ' (same V2 FLWs only)'
                      : '')}
                </span>
              )}
            </div>
            {renderComparisonTable(
              [
                { label: 'V1', stats: versionComparison.v1 },
                { label: 'V2', stats: versionComparison.v2 },
                { label: 'V3', stats: versionComparison.v3 },
                { label: 'V4', stats: versionComparison.v4 },
              ].concat(
                versionSnapshot
                  ? [
                      {
                        label: 'V1 (saved ' + versionSnapshot.saved_at + ')',
                        stats: versionSnapshot.v1,
                      },
                      {
                        label: 'V2 (saved ' + versionSnapshot.saved_at + ')',
                        stats: versionSnapshot.v2,
                      },
                    ]
                  : [],
              ),
            )}
          </div>
          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <h3 className="text-sm font-semibold text-gray-900">
              Original FLWs (V2) vs new FLWs (V3)
            </h3>
            <p className="mb-2 text-xs text-gray-500">
              Original = FLWs whose verification cohort is V1 or V2; new =
              cohort V3 or later (cohort = the version of the FLW's first
              verification visit). Uses the filters above, including App
              version. Rates are % of visits, except calibration and relearn (%
              of FLWs).
            </p>
            {renderComparisonTable([
              { label: 'Original FLWs (V2)', stats: cohortComparison.orig },
              { label: 'New FLWs (V3)', stats: cohortComparison.fresh },
              { label: 'All', stats: cohortComparison.all },
            ])}
          </div>
          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold text-gray-900">
                Visits Over Time
              </h3>
              <label className="flex cursor-pointer items-center gap-2 text-xs text-gray-700">
                <input
                  type="checkbox"
                  checked={weeklyPct}
                  onChange={function (e) {
                    setWeeklyPct(e.target.checked);
                  }}
                />
                Show as % of each week
              </label>
            </div>
            <p className="mb-2 text-xs text-gray-500">
              Weekly count of visits by Final verification outcome (Passed
              stacked at the bottom, then Pending Audit, then Failed on top). A
              visit that never reached an outcome (see the note above) isn't
              counted in any segment, so a week's bar height can be less than
              its true visit count.
            </p>
            {visitsOverTimeStats.length > 0 ? (
              <div style={{ height: '320px' }}>
                <canvas ref={visitsOverTimeChartRef}></canvas>
              </div>
            ) : (
              <p className="text-xs text-gray-400">
                No visits with a date in the current filter.
              </p>
            )}
          </div>
          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <h3 className="text-sm font-semibold text-gray-900">
              Per-Method Outcome Breakdown
            </h3>
            <p className="mb-2 text-xs text-gray-500">
              Each visit can appear in more than one bar below -- e.g. it may
              fail GPS but pass QR -- so these method counts don't need to add
              up to the totals above, and can be larger.{' '}
              {summary.total > 0 && (
                <span className="font-medium text-gray-700">
                  {summary.anyMethodFailCount} of {summary.total} visits shown
                  failed at least one individual method, but only{' '}
                  {summary.failCount} {summary.failCount === 1 ? 'is' : 'are'}{' '}
                  recorded Fail in the Final verification outcome above -- that
                  field is set independently on the form and doesn't
                  automatically follow the per-method checks (see Definitions).
                </span>
              )}{' '}
              The GPS bar's grey segment ("No location to match on") is visits
              where GPS verification couldn't run at all -- either the visit was
              somewhere other than the mother's home or a health facility, or
              there was no previously-saved point for that location to compare
              against.
            </p>
            <div style={{ height: '320px' }}>
              <canvas ref={chartRef}></canvas>
            </div>
          </div>
          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <h3 className="text-sm font-semibold text-gray-900">
              Pay status by week: app vs Connect
            </h3>
            <p className="mb-2 text-xs text-gray-500">
              The app's pay status (Pay or Reject, set by verification) against
              the visit's status in Connect, by week and verification version.
              "Reject, paid" = the app said Reject but Connect approved it.
              Follows the App version filter; choose V4 to see V4 only once V4
              visits come in.
            </p>
            {payStatusByWeek.length === 0 ? (
              <p className="text-xs text-gray-400">
                No visits with an app pay status in this filter.
              </p>
            ) : (
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-gray-200 text-sm">
                  <thead className="bg-gray-50">
                    <tr>
                      {[
                        'Week of',
                        'Version',
                        'App: Pay',
                        'App: Reject',
                        'Reject, paid (approved in Connect)',
                        'Reject, rejected in Connect',
                        'Reject, other status',
                        'Pay, rejected in Connect',
                      ].map(function (h) {
                        return (
                          <th
                            key={h}
                            className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700"
                          >
                            {h}
                          </th>
                        );
                      })}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-100 bg-white">
                    {payStatusByWeek.map(function (r) {
                      return (
                        <tr key={r.week + r.version}>
                          <td className="whitespace-nowrap px-3 py-2 text-gray-800">
                            {r.week}
                          </td>
                          <td className="px-3 py-2 text-gray-800">
                            {String(r.version).toUpperCase()}
                          </td>
                          <td className="px-3 py-2 text-gray-800">{r.pay}</td>
                          <td className="px-3 py-2 text-gray-800">
                            {r.reject}
                          </td>
                          <td
                            className={
                              'px-3 py-2 ' +
                              (r.rejApproved
                                ? 'font-medium text-red-700'
                                : 'text-gray-800')
                            }
                          >
                            {r.rejApproved}
                          </td>
                          <td className="px-3 py-2 text-gray-800">
                            {r.rejRejected}
                          </td>
                          <td className="px-3 py-2 text-gray-800">
                            {r.rejOther}
                          </td>
                          <td className="px-3 py-2 text-gray-800">
                            {r.payRejected}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      )}

      {activeTab === 'table' && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-3">
            <span className="text-sm font-medium text-gray-700">Status:</span>
            {STATUS_FILTER_OPTIONS.map(function (opt) {
              var isActive = statusFilter === opt.key;
              return (
                <button
                  key={opt.key}
                  onClick={function () {
                    setStatusFilter(opt.key);
                  }}
                  className={
                    'rounded border px-3 py-1 text-sm font-medium ' +
                    (isActive
                      ? 'border-blue-600 bg-blue-600 text-white'
                      : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50')
                  }
                >
                  {opt.label}
                </button>
              );
            })}

            <span className="ml-2 text-sm font-medium text-gray-700">FLW:</span>
            {renderFlwFilterDropdown(
              flwFilter,
              setFlwFilter,
              toggleFlwFilter,
              flwSearch,
              setFlwSearch,
              flwDropdownOpen,
              setFlwDropdownOpen,
            )}
          </div>

          <div className="flex items-start justify-between">
            <div className="text-sm text-gray-500">
              {sortedRows.length} visits shown
            </div>
            <button
              onClick={handleExportCSV}
              className="whitespace-nowrap rounded border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50"
            >
              Export CSV
            </button>
          </div>
          <div className="overflow-x-auto rounded border border-gray-200">
            <table className="min-w-full divide-y divide-gray-200 text-sm">
              <thead className="bg-gray-50">
                <tr>
                  {columns.map(function (col) {
                    var isSorted = sort.key === col.key;
                    return (
                      <th
                        key={col.key}
                        onClick={function () {
                          handleSortClick(col.key);
                        }}
                        className="cursor-pointer select-none whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700 hover:bg-gray-100"
                      >
                        {col.label}
                        {isSorted ? (sort.dir === 'asc' ? ' ▲' : ' ▼') : ''}
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100 bg-white">
                {sortedRows.map(function (row, i) {
                  return (
                    <tr key={row.form_instance_id || i}>
                      {columns.map(function (col) {
                        var v = cellValue(row, col.key);
                        var text =
                          v === null || v === undefined ? '' : String(v);
                        var colorClass = OUTCOME_COLUMN_KEYS[col.key]
                          ? outcomeColorClass(v)
                          : '';
                        return (
                          <td
                            key={col.key}
                            className={
                              'whitespace-nowrap px-3 py-2 text-gray-800 ' +
                              colorClass
                            }
                          >
                            {text}
                          </td>
                        );
                      })}
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {activeTab === 'failed_analysis' && (
        <div className="space-y-8">
          <div className="flex flex-wrap items-center gap-3 rounded-lg border border-gray-200 bg-white p-3 shadow-sm">
            <span className="text-sm font-medium text-gray-700">FLW:</span>
            {renderFlwFilterDropdown(
              failedFlwFilter,
              setFailedFlwFilter,
              toggleFailedFlwFilter,
              failedFlwSearch,
              setFailedFlwSearch,
              failedFlwDropdownOpen,
              setFailedFlwDropdownOpen,
            )}
            {failedFlwFilter.length > 0 && (
              <span className="text-xs text-gray-500">
                Showing {failedAnalysisDisplayRows.length} of{' '}
                {displayRows.length} visits
              </span>
            )}
          </div>
          <div className="space-y-4">
            <div>
              <h3 className="text-base font-semibold text-gray-900">By FLW</h3>
              <p className="text-xs text-gray-500">
                Every FLW with at least one failed visit (Final verification
                outcome = Fail), most failed visits first -- the number next to
                each name is that FLW's failed-visit count, and each bar segment
                is exactly one visit. Segments are colored/grouped by that
                visit's exact "Final verification method(s)" combo -- the same
                value shown in that table column -- so a visit where both GPS
                and Mother Questions were attempted gets its own "GPS, Mother
                Questions" category, separate from a visit with only GPS.
                Respects the eligibility filters above, plus this tab's own FLW
                filter if set.
              </p>
              <p className="mt-1 text-xs text-gray-700">
                Each label reads "cohort, FLW, failed visits of total visits",
                for example "V2 ... (26 failed of 28)". The colours show the
                methods used on a failed visit, not which method failed. "NA"
                means the form recorded no final verification method for that
                visit (usually older builds, or verification skipped). FLWs
                below the "Min visits per FLW" setting are left out.
              </p>
            </div>
            <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
              {byFlwFailureStats.length > 0 ? (
                <div
                  style={{
                    height: Math.max(240, byFlwFailureStats.length * 28) + 'px',
                  }}
                >
                  <canvas ref={byFlwChartRef}></canvas>
                </div>
              ) : (
                <p className="text-sm text-gray-500">
                  No failed visits in the current filter.
                </p>
              )}
            </div>
          </div>

          <div className="space-y-4">
            <div>
              <h3 className="text-base font-semibold text-gray-900">
                GPS Verification
              </h3>
              <p className="text-xs text-gray-500">
                Every visit that ran a GPS check against a previously-saved
                point (the mother's registered home location, or her registered
                health facility) -- one dot per visit, X is how far the visit's
                GPS was from that point, Y is the GPS accuracy of the reading.
                Pass is ≤200m, Fail is &gt;200m -- that's the form's own
                threshold. "Home GPS mismatch reasons" breaks down the FLW's own
                explanation for why a home GPS check failed -- the form only
                asks this for home location mismatches, not health facility
                ones. Respects the eligibility filters above, plus this tab's
                own FLW filter if set.
              </p>
            </div>

            {(function () {
              var homeTotal =
                homeGpsScatter.pass.length + homeGpsScatter.fail.length;
              var facilityTotal =
                facilityGpsScatter.pass.length + facilityGpsScatter.fail.length;
              return (
                <div className="space-y-4">
                  <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                    <h4 className="mb-1 text-sm font-medium text-gray-800">
                      Home GPS checks
                    </h4>
                    <p className="mb-2 text-xs text-gray-500">
                      {homeTotal > 0
                        ? homeGpsScatter.fail.length +
                          ' of ' +
                          homeTotal +
                          ' failed (>200m).'
                        : 'No home GPS checks with accuracy data in the current filter.'}
                    </p>
                    <div style={{ height: '320px' }}>
                      <canvas ref={homeGpsChartRef}></canvas>
                    </div>
                  </div>
                  <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                    <h4 className="mb-1 text-sm font-medium text-gray-800">
                      Health facility GPS checks
                    </h4>
                    <p className="mb-2 text-xs text-gray-500">
                      {facilityTotal > 0
                        ? facilityGpsScatter.fail.length +
                          ' of ' +
                          facilityTotal +
                          ' failed (>200m).'
                        : 'No health facility GPS checks with accuracy data in the current filter.'}
                    </p>
                    <div style={{ height: '320px' }}>
                      <canvas ref={facilityGpsChartRef}></canvas>
                    </div>
                  </div>
                  <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                    <h4 className="mb-1 text-sm font-medium text-gray-800">
                      Home GPS mismatch reasons
                    </h4>
                    <p className="mb-2 text-xs text-gray-500">
                      {homeGpsMismatchReasonStats.length > 0
                        ? 'What the FLW said caused the mismatch, for home GPS checks that failed. n=' +
                          homeGpsMismatchReasonStats.reduce(function (sum, s) {
                            return sum + s.count;
                          }, 0) +
                          " reasons. This can be more than the number of failed home GPS visits: V2 builds ask one question when the visit was far from the mother's home and another when it was near the FLW's home, so one visit can give two reasons."
                        : 'No home GPS mismatch reasons recorded in the current filter.'}
                    </p>
                    {homeGpsMismatchReasonStats.length > 0 && (
                      <div
                        style={{
                          height:
                            Math.max(
                              120,
                              homeGpsMismatchReasonStats.length * 40,
                            ) + 'px',
                        }}
                      >
                        <canvas ref={homeGpsMismatchReasonChartRef}></canvas>
                      </div>
                    )}
                  </div>
                  <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                    <h4 className="mb-1 text-sm font-medium text-gray-800">
                      Failed GPS visits per day
                    </h4>
                    <p className="mb-2 text-xs text-gray-500">
                      One bar per day. The full bar is every visit whose GPS
                      check failed that day; the orange part is the visits where
                      the FLW reported an app or GPS issue.
                    </p>
                    {gpsFailsByDay.length > 0 ? (
                      <div style={{ height: '300px' }}>
                        <canvas ref={gpsFailsByDayChartRef}></canvas>
                      </div>
                    ) : (
                      <p className="text-xs text-gray-400">
                        No failed GPS visits in the current filter.
                      </p>
                    )}
                  </div>
                  <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                    <h4 className="mb-1 text-sm font-medium text-gray-800">
                      Failed GPS visits per day, by reason
                    </h4>
                    <p className="mb-2 text-xs text-gray-500">
                      Why the GPS check failed: the mother's home was not within
                      200m, the visit was within 20m of the FLW's own home, or
                      both. Visits from older app versions, and health facility
                      checks, don't record this and show as "Not classified".
                    </p>
                    {gpsFailsByDay.length > 0 ? (
                      <div style={{ height: '300px' }}>
                        <canvas ref={gpsFailReasonByDayChartRef}></canvas>
                      </div>
                    ) : (
                      <p className="text-xs text-gray-400">
                        No failed GPS visits in the current filter.
                      </p>
                    )}
                  </div>
                  <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                    <h4 className="mb-1 text-sm font-medium text-gray-800">
                      FLW results: overall, GPS and calibration
                    </h4>
                    <p className="mb-2 text-xs text-gray-500">
                      Click any column header to sort. Visits and overall fail
                      rate are of all this FLW's visits in the filter; the
                      "Share of all ..." columns are this FLW's fails divided by
                      every FLW's fails in the table. Most common mismatch
                      reason is the FLW's own explanation on failed GPS visits.
                      Calibration readings shows the first and last calibration
                      dates; GPS and photo relearn show when the relearn task
                      was assigned in Connect and whether it is done. FLWs below
                      "Min visits per FLW" are left out. One row per FLW. The
                      unverifiable and failed percentages are of that FLW's GPS
                      checks (visits where the form recorded a GPS result: pass,
                      fail or unverifiable). The three reason columns are
                      percentages of that FLW's failed checks: too far from the
                      mother's home location (not within 200m), too close to the
                      FLW's own home (within 20m), or both. Failures from older
                      app versions, and health facility checks, don't record a
                      reason, so the three can add up to less than 100%.
                      Calibration turns on for an FLW after 3 app or GPS issue
                      reports. "Calibration on" is Yes once the FLW has
                      submitted a calibration reading, or any of their visits
                      carries a calibration status. Calibration forms counts the
                      FLW Home GPS Calibration submissions that are calibration
                      readings (not the initial home-location capture).
                      Calibration area is the diagonal, in meters, of the
                      smallest box around those readings' GPS points (needs 2 or
                      more).
                    </p>
                    {gpsFlwTable.rows.length > 0 && (
                      <p className="mb-2 text-sm font-medium text-gray-900">
                        {'Top 5 FLWs = ' +
                          (gpsFlwTable.totals.gpsFails
                            ? shareTxt(
                                gpsFlwTable.top5GpsFails /
                                  gpsFlwTable.totals.gpsFails,
                              )
                            : '--') +
                          ' of GPS fails (' +
                          gpsFlwTable.top5GpsFails +
                          ' of ' +
                          gpsFlwTable.totals.gpsFails +
                          ').'}
                      </p>
                    )}
                    {gpsFlwTable.rows.length > 0 ? (
                      <div className="overflow-x-auto">
                        <table className="min-w-full divide-y divide-gray-200 text-sm">
                          <thead className="bg-gray-50">
                            <tr>
                              {GPS_FLW_COLUMNS.map(function (col) {
                                var active = gpsSort.key === col[1];
                                return (
                                  <th
                                    key={col[1]}
                                    onClick={function () {
                                      setGpsSort({
                                        key: col[1],
                                        dir: active ? -gpsSort.dir : -1,
                                      });
                                    }}
                                    className="cursor-pointer select-none whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700 hover:bg-gray-100"
                                    title="Click to sort"
                                  >
                                    {col[0] +
                                      (active
                                        ? gpsSort.dir < 0
                                          ? ' ▼'
                                          : ' ▲'
                                        : '')}
                                  </th>
                                );
                              })}
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-gray-100 bg-white">
                            {gpsFlwTable.rows.map(function (r) {
                              return (
                                <tr key={r.username}>
                                  {GPS_FLW_COLUMNS.map(function (col) {
                                    return (
                                      <td
                                        key={col[1]}
                                        className="whitespace-nowrap px-3 py-2 text-gray-800"
                                      >
                                        {col[2](r)}
                                      </td>
                                    );
                                  })}
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    ) : (
                      <p className="text-xs text-gray-400">
                        No GPS checks in the current filter.
                      </p>
                    )}
                  </div>
                  <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                    <h4 className="mb-1 text-sm font-medium text-gray-800">
                      Failed GPS visits by distance
                    </h4>
                    <p className="mb-2 text-xs text-gray-500">
                      Every visit whose GPS check failed (more than 200 m from
                      the saved point), by how far away it was. "Also failed
                      overall" = the visit's final outcome was Fail too (it was
                      not saved by another method).
                    </p>
                    {(function () {
                      var tot = gpsFailDistanceBands.reduce(function (s, b) {
                        return s + b.gpsFails;
                      }, 0);
                      return (
                        <div className="overflow-x-auto">
                          <table className="min-w-full divide-y divide-gray-200 text-sm">
                            <thead className="bg-gray-50">
                              <tr>
                                {[
                                  'Distance',
                                  'Failed GPS visits',
                                  '% of failed GPS visits',
                                  'Also failed overall',
                                  'App/GPS issue reported',
                                ].map(function (h) {
                                  return (
                                    <th
                                      key={h}
                                      className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700"
                                    >
                                      {h}
                                    </th>
                                  );
                                })}
                              </tr>
                            </thead>
                            <tbody className="divide-y divide-gray-100 bg-white">
                              {gpsFailDistanceBands.map(function (b) {
                                return (
                                  <tr key={b.label}>
                                    <td className="whitespace-nowrap px-3 py-2 text-gray-800">
                                      {b.label}
                                    </td>
                                    <td className="px-3 py-2 text-gray-800">
                                      {b.gpsFails}
                                    </td>
                                    <td className="px-3 py-2 text-gray-800">
                                      {tot ? shareTxt(b.gpsFails / tot) : '--'}
                                    </td>
                                    <td className="px-3 py-2 text-gray-800">
                                      {pctWithN(b.overallFails, b.gpsFails)}
                                    </td>
                                    <td className="px-3 py-2 text-gray-800">
                                      {pctWithN(b.issue, b.gpsFails)}
                                    </td>
                                  </tr>
                                );
                              })}
                            </tbody>
                          </table>
                        </div>
                      );
                    })()}
                  </div>
                  <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
                    <h4 className="mb-1 text-sm font-medium text-gray-800">
                      Document photos by FLW
                    </h4>
                    <p className="mb-2 text-xs text-gray-500">
                      Per FLW: visits with and without a document, and the photo
                      check results (after Labs audits). Photo fail rate is of
                      decided photos (pass + fail); pending is shown separately.
                      Highest photo fail rate first.
                    </p>
                    {docPhotosByFlw.length === 0 ? (
                      <p className="text-xs text-gray-400">
                        No visits in the current filter.
                      </p>
                    ) : (
                      <div className="overflow-x-auto">
                        <table className="min-w-full divide-y divide-gray-200 text-sm">
                          <thead className="bg-gray-50">
                            <tr>
                              {[
                                'FLW',
                                'Cohort',
                                'Visits',
                                'Document provided',
                                'No document',
                                'Photo pass',
                                'Photo fail rate',
                                'Photo pending',
                                'Photo relearn',
                              ].map(function (h) {
                                return (
                                  <th
                                    key={h}
                                    className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700"
                                  >
                                    {h}
                                  </th>
                                );
                              })}
                            </tr>
                          </thead>
                          <tbody className="divide-y divide-gray-100 bg-white">
                            {docPhotosByFlw.map(function (r) {
                              return (
                                <tr key={r.username}>
                                  <td className="whitespace-nowrap px-3 py-2 text-gray-800">
                                    {r.username}
                                  </td>
                                  <td className="px-3 py-2 text-gray-800">
                                    {flwCohort(r.username)}
                                  </td>
                                  <td className="px-3 py-2 text-gray-800">
                                    {r.visits}
                                  </td>
                                  <td className="whitespace-nowrap px-3 py-2 text-gray-800">
                                    {pctWithN(r.docYes, r.visits)}
                                  </td>
                                  <td className="whitespace-nowrap px-3 py-2 text-gray-800">
                                    {pctWithN(r.docNo, r.visits)}
                                  </td>
                                  <td className="px-3 py-2 text-gray-800">
                                    {r.pass}
                                  </td>
                                  <td className="whitespace-nowrap px-3 py-2 font-medium text-gray-900">
                                    {pctWithN(r.fail, r.pass + r.fail)}
                                  </td>
                                  <td className="px-3 py-2 text-gray-800">
                                    {r.pending}
                                  </td>
                                  <td className="whitespace-nowrap px-3 py-2 text-gray-800">
                                    {relearnLabel(r.username, 'photo')}
                                  </td>
                                </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                  <div className="hidden">
                    <h4 className="mb-1 text-sm font-medium text-gray-800">
                      Final verification pass rate by GPS distance
                    </h4>
                    <p className="mb-2 text-xs text-gray-500">
                      Does a visit farther from the reference point end up
                      failing overall, or does it often still pass via another
                      method? Bars are the visit's{' '}
                      <strong>Final verification outcome</strong>, not the GPS
                      check alone -- bucketed by GPS distance (home or health
                      facility, 200m bins out to 6,000m, then 6,000-10,000m and
                      10,000m+), plus two non-distance categories: "Other
                      location" (no GPS reference point applies) and "No prior
                      GPS (first visit)" (nothing to compare against yet). Hover
                      a bar for the exact counts.
                    </p>
                    {gpsDistancePassRateStats.length > 0 ? (
                      <div style={{ height: '360px' }}>
                        <canvas ref={gpsDistancePassRateChartRef}></canvas>
                      </div>
                    ) : (
                      <p className="text-xs text-gray-400">
                        No visits with a Final verification outcome in the
                        current filter.
                      </p>
                    )}
                  </div>
                </div>
              );
            })()}
          </div>

          <div className="space-y-4">
            <div>
              <h3 className="text-base font-semibold text-gray-900">
                Mother question fail rate
              </h3>
              <p className="text-xs text-gray-500">
                Every question from the 14-question spot-check bank that's been
                asked at least once, most-failed first. A question only counts
                for a visit when it was actually one of that visit's 4 random
                picks -- not just "ever asked" at some earlier visit -- so
                right/wrong/not-asked-this-visit stays unambiguous. Each bar's
                label shows the fail rate and the number of responses it's based
                on. Hover a question name on the left to see its exact wording
                from the form. Respects the eligibility filters above, plus this
                tab's own FLW filter if set.
              </p>
            </div>
            <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
              {motherQuestionFailRateStats.length > 0 ? (
                <div
                  style={{
                    height:
                      Math.max(240, motherQuestionFailRateStats.length * 32) +
                      'px',
                  }}
                >
                  <canvas
                    ref={motherQChartRef}
                    onMouseLeave={function () {
                      if (motherQChartRef.current)
                        motherQChartRef.current.title = '';
                    }}
                  ></canvas>
                </div>
              ) : (
                <p className="text-sm text-gray-500">
                  No answered spot-check questions in the current filter.
                </p>
              )}
            </div>
          </div>
        </div>
      )}

      {activeTab === 'gps_map' && (
        <div className="space-y-4">
          <div>
            <h3 className="text-base font-semibold text-gray-900">GPS Map</h3>
            <p className="text-xs text-gray-500">
              One chain per mother: her registration GPS point (circle) fanned
              out with a line to each of her visit GPS points still in the
              current filter (square). Colored per FLW -- the same FLW's
              activity across different mothers reads as one color, making it
              easy to spot visits to different mothers happening suspiciously
              close together in space. Hover a point for details, including how
              the FLW categorized that visit's location (Home / Health facility
              / Other). "Hide visits not at mother's home" (off by default)
              drops just the non-home visit points from the map, keeping each
              mother's registration point and home visits. Respects the
              eligibility and exclude-registration-visits filters above, same
              row set as every other tab. A house marks an FLW's own home GPS
              capture (with its accuracy ring): the initial home-location
              capture and each calibration reading. "Hide FLW home calibration
              results" drops the calibration readings but always keeps the
              initial capture.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3 rounded-lg border border-gray-200 bg-white p-3 shadow-sm">
            <span className="text-sm font-medium text-gray-700">FLW:</span>
            {renderFlwFilterDropdown(
              gpsMapFlwFilter,
              setGpsMapFlwFilter,
              toggleGpsMapFlwFilter,
              gpsMapFlwSearch,
              setGpsMapFlwSearch,
              gpsMapFlwDropdownOpen,
              setGpsMapFlwDropdownOpen,
            )}
            {gpsMapFlwFilter.length > 0 && (
              <span className="text-xs text-gray-500">
                Showing {filteredMotherGpsChains.length} of{' '}
                {motherGpsChains.length} mother chains
              </span>
            )}
            <label className="ml-4 flex cursor-pointer items-center gap-2 text-sm font-medium text-gray-700">
              <input
                type="checkbox"
                checked={gpsMapHomeOnlyFilter}
                onChange={function (e) {
                  setGpsMapHomeOnlyFilter(e.target.checked);
                }}
              />
              Hide visits not at mother's home
            </label>
            <label className="ml-4 flex cursor-pointer items-center gap-2 text-sm font-medium text-gray-700">
              <input
                type="checkbox"
                checked={gpsMapHideCalibration}
                onChange={function (e) {
                  setGpsMapHideCalibration(e.target.checked);
                }}
              />
              Hide FLW home calibration results
            </label>
          </div>

          {filteredMotherGpsChains.length > 0 ||
          filteredHomePoints.length > 0 ? (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-3 rounded-lg border border-gray-200 bg-white p-3 shadow-sm">
                <span className="text-sm font-medium text-gray-700">
                  FLW colors:
                </span>
                {(function () {
                  var seen = {};
                  var swatches = [];
                  filteredMotherGpsChains.forEach(function (chain) {
                    var name = chain.flwUsername || 'unknown';
                    if (seen[name]) return;
                    seen[name] = true;
                    swatches.push({ name: name, color: chain.color });
                  });
                  swatches.sort(function (a, b) {
                    return a.name.localeCompare(b.name);
                  });
                  return swatches.map(function (s) {
                    return (
                      <span
                        key={s.name}
                        className="flex items-center gap-1 text-xs text-gray-700"
                      >
                        <span
                          style={{
                            display: 'inline-block',
                            width: '10px',
                            height: '10px',
                            borderRadius: '9999px',
                            backgroundColor: s.color,
                          }}
                        ></span>
                        {s.name}
                      </span>
                    );
                  });
                })()}
              </div>
              <div
                className="overflow-hidden rounded-lg border border-gray-200 shadow-sm"
                style={{ height: '600px' }}
              >
                <div
                  ref={gpsMapDivRef}
                  style={{ height: '100%', width: '100%' }}
                ></div>
              </div>
            </div>
          ) : (
            <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
              <p className="text-sm text-gray-500">
                No GPS points to plot in the current filter.
              </p>
            </div>
          )}
        </div>
      )}

      {activeTab === 'uat_comparison' && (
        <div className="space-y-4">
          <div>
            <h3 className="text-base font-semibold text-gray-900">
              UAT Comparison
            </h3>
            <p className="text-xs text-gray-500">
              Per FLW, two independent GPS metrics during the UAT pilot (visits
              with the verification block) against her own history before it --
              sample-size-matched rather than naively comparing a short UAT
              window to however many months of pre-UAT history happen to exist.{' '}
              <strong>Revisit Dist</strong> is the mean distance between a
              mother's visit and her previous point (registration counts as a
              point), matched on her number of distinct revisited mothers.{' '}
              <strong>Metres/Visit</strong> is the median distance between
              consecutive visits on a day she saw 2+ mothers, matched on her
              number of visits that fall on such a day -- a direct read on
              whether she's really traveling between visits, or clustering them
              suspiciously close together (the same question the GPS Map tab
              answers visually). "Prior window" is the closest-matching amount
              of pre-UAT history immediately before her UAT start; "20-sample
              avg" draws 20 random same-size pre-UAT samples and averages their
              metric. "UAT active days" is reference only -- how many calendar
              days she's been active in UAT -- and is no longer the basis for
              either metric. Respects FLW eligibility above, same population as
              every other tab -- NOT the exclude-registration-visits toggle,
              which these two series deliberately ignore (see Definitions).
            </p>
            <p className="text-xs font-medium text-amber-700">
              Visit data on this dashboard only covers the last 3 months
              (rolling). A FLW whose pre-UAT history started more than 3 months
              ago will show a shorter, more recent "Pre-UAT" window than her
              true full history -- the comparison below is against what's
              loaded, not against everything that ever happened.
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-3 rounded-lg border border-gray-200 bg-white p-3 shadow-sm">
            <label className="flex cursor-pointer items-center gap-2 text-sm font-medium text-gray-700">
              <input
                type="checkbox"
                checked={uatHomeOnlyFilter}
                onChange={function (e) {
                  setUatHomeOnlyFilter(e.target.checked);
                }}
              />
              Exclude visits not at mother's home from both metrics
            </label>
          </div>

          {uatComparisonStats.length > 0 ? (
            <div className="space-y-2">
              <div className="overflow-x-auto rounded border border-gray-200">
                <table className="min-w-full divide-y divide-gray-200 text-sm">
                  <thead className="bg-gray-50">
                    <tr>
                      <th
                        rowSpan={2}
                        className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-left font-medium text-gray-700"
                      >
                        FLW
                      </th>
                      <th
                        rowSpan={2}
                        className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right font-medium text-gray-700"
                      >
                        UAT active days
                      </th>
                      <th
                        colSpan={3}
                        className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-center font-medium text-gray-700"
                      >
                        Revisit Dist (m) -- mean, by mother
                      </th>
                      <th
                        colSpan={3}
                        className="whitespace-nowrap px-3 py-2 text-center font-medium text-gray-700"
                      >
                        Metres/Visit -- median, multi-mother days
                      </th>
                    </tr>
                    <tr>
                      <th className="whitespace-nowrap px-3 py-1 text-right font-medium text-gray-600">
                        UAT
                      </th>
                      <th className="whitespace-nowrap px-3 py-1 text-right font-medium text-gray-600">
                        Pre-UAT (prior window)
                      </th>
                      <th className="whitespace-nowrap border-r border-gray-200 px-3 py-1 text-right font-medium text-gray-600">
                        Pre-UAT (20-sample avg)
                      </th>
                      <th className="whitespace-nowrap px-3 py-1 text-right font-medium text-gray-600">
                        UAT
                      </th>
                      <th className="whitespace-nowrap px-3 py-1 text-right font-medium text-gray-600">
                        Pre-UAT (prior window)
                      </th>
                      <th className="whitespace-nowrap px-3 py-1 text-right font-medium text-gray-600">
                        Pre-UAT (20-sample avg)
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-100 bg-white">
                    {uatComparisonStats.map(function (s) {
                      // Matched-window n is an exact count (mothers, or
                      // achieved visit-count -- can slightly overshoot its
                      // target since a day is never split); the 20-sample n
                      // is an AVERAGE across the 20 draws, so it's rounded
                      // and marked with "≈" to signal that.
                      function fmtMN(v, n, insufficient) {
                        if (v === null || v === undefined) return 'N/A';
                        return (
                          fmtNum(v) +
                          ' m (n=' +
                          n +
                          ')' +
                          (insufficient ? ' *' : '')
                        );
                      }
                      function fmtMRandomN(v, n, insufficient) {
                        if (v === null || v === undefined) return 'N/A';
                        return (
                          fmtNum(v) +
                          ' m (n≈' +
                          Math.round(n) +
                          ')' +
                          (insufficient ? ' *' : '')
                        );
                      }
                      var revisitVerdict = uatVerdict(
                        s.revisitUatMean,
                        s.revisitMatchedMean,
                        s.revisitRandomMean,
                        true,
                      );
                      var visitVerdict = uatVerdict(
                        s.visitUatMedian,
                        s.visitMatchedMedian,
                        s.visitRandomMedian,
                        false,
                      );
                      return (
                        <tr key={s.username}>
                          <td className="whitespace-nowrap border-r border-gray-200 px-3 py-2 font-medium text-gray-900">
                            {s.username}
                          </td>
                          <td className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right text-gray-700">
                            {uatActiveDaysByFlw[s.username] || 0}
                          </td>
                          <td
                            className={
                              'whitespace-nowrap px-3 py-2 text-right ' +
                              (revisitVerdict.className || 'text-gray-800')
                            }
                          >
                            {s.revisitUatMean === null
                              ? 'N/A'
                              : fmtM(s.revisitUatMean) +
                                ' (n=' +
                                s.revisitUatN +
                                ')'}
                            {revisitVerdict.arrow && (
                              <span className="ml-1">
                                {revisitVerdict.arrow}
                              </span>
                            )}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-right text-gray-800">
                            {fmtMN(
                              s.revisitMatchedMean,
                              s.revisitMatchedN,
                              s.revisitInsufficientHistory,
                            )}
                          </td>
                          <td className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right text-gray-800">
                            {fmtMRandomN(
                              s.revisitRandomMean,
                              s.revisitRandomN,
                              s.revisitInsufficientHistory,
                            )}
                          </td>
                          <td
                            className={
                              'whitespace-nowrap px-3 py-2 text-right ' +
                              (visitVerdict.className || 'text-gray-800')
                            }
                          >
                            {s.visitUatMedian === null
                              ? 'N/A'
                              : fmtM(s.visitUatMedian) +
                                ' (n=' +
                                s.visitUatN +
                                ')'}
                            {visitVerdict.arrow && (
                              <span className="ml-1">{visitVerdict.arrow}</span>
                            )}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-right text-gray-800">
                            {fmtMN(
                              s.visitMatchedMedian,
                              s.visitMatchedN,
                              s.visitInsufficientHistory,
                            )}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-right text-gray-800">
                            {fmtMRandomN(
                              s.visitRandomMedian,
                              s.visitRandomN,
                              s.visitInsufficientHistory,
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
              {uatComparisonStats.some(function (s) {
                return (
                  s.revisitInsufficientHistory || s.visitInsufficientHistory
                );
              }) && (
                <p className="text-xs text-amber-600">
                  * Fewer pre-UAT mothers (Revisit Dist) or pre-UAT
                  multi-mother-day visits (Metres/Visit) than this FLW's own UAT
                  count -- that cell shows all available pre-UAT data instead of
                  a size-matched sample.
                </p>
              )}
            </div>
          ) : (
            <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
              <p className="text-sm text-gray-500">
                No FLWs with revisit-distance or multi-mother-day data in the
                current filter.
              </p>
            </div>
          )}

          <div>
            <h3 className="text-base font-semibold text-gray-900">
              Per-FLW Method Pass Rates
            </h3>
            <p className="text-xs text-gray-500">
              One row per FLW, one column per verification method -- pass rate
              is Pass / (Pass + Fail + Pending) among that FLW's attempted
              visits for that method (NA / Not available / blank don't count
              toward the rate, same "attempted" definition the Final
              verification method(s) column uses). Sorted worst Overall pass
              rate first, so an FLW who's weak straight across every column
              (persistently suspicious) stands out from one who's weak in just
              one (likely a sporadic, isolated issue). Hover any cell for detail
              pulled from elsewhere on this dashboard. Same eligibility +
              exclude-registration-visits population as the Verification Summary
              and Table tabs (displayRows).
            </p>
          </div>
          {perFlwMethodStats.length > 0 ? (
            <div className="overflow-x-auto rounded border border-gray-200">
              <table className="min-w-full divide-y divide-gray-200 text-sm">
                <thead className="bg-gray-50">
                  <tr>
                    <th className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-left font-medium text-gray-700">
                      FLW
                    </th>
                    <th className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-left font-medium text-gray-700">
                      Cohort
                    </th>
                    <th className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right font-medium text-gray-700">
                      Visits
                    </th>
                    <th className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right font-medium text-gray-700">
                      Overall
                    </th>
                    <th className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right font-medium text-gray-700">
                      Overall pending
                    </th>
                    <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                      GPS
                    </th>
                    <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                      Revisit Dist
                    </th>
                    <th className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right font-medium text-gray-700">
                      Metres/Visit
                    </th>
                    {METHODS.slice(1)
                      .filter(function (m) {
                        return uatMethodShown(m.label);
                      })
                      .map(function (m) {
                        return (
                          <th
                            key={m.label}
                            className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700"
                          >
                            {m.label}
                          </th>
                        );
                      })}
                  </tr>
                </thead>
                <tbody className="divide-y divide-gray-200">
                  {perFlwMethodStats
                    .filter(function (f) {
                      return meetsMinVisits(f.username);
                    })
                    .map(function (f) {
                      var u = f.uatStats;
                      return (
                        <tr key={f.username}>
                          <td className="whitespace-nowrap border-r border-gray-200 px-3 py-2 font-medium text-gray-900">
                            {f.username}
                          </td>
                          <td className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-gray-700">
                            {flwCohort(f.username)}
                          </td>
                          <td className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right text-gray-700">
                            {f.visitCount}
                          </td>
                          <td
                            className={
                              'whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right ' +
                              rateColorClass(f.overall.rate)
                            }
                            title={buildOverallTooltip(f)}
                          >
                            {f.overall.rate === null
                              ? 'NA'
                              : f.overall.rate + '%'}
                          </td>
                          <td className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right text-gray-700">
                            {f.overall.pending}
                          </td>
                          <td
                            className={
                              'whitespace-nowrap px-3 py-2 text-right ' +
                              rateColorClass(f.methodTallies[0].rate)
                            }
                            title={buildMethodCellTooltip(
                              f,
                              f.methodTallies[0].label,
                              f.methodTallies[0],
                            )}
                          >
                            {f.methodTallies[0].rate === null
                              ? 'NA'
                              : f.methodTallies[0].rate + '%'}
                          </td>
                          <td
                            className={
                              'whitespace-nowrap px-3 py-2 text-right ' +
                              revisitDistColorClass(u ? u.revisitUatMean : null)
                            }
                            title={buildRevisitDistTooltip(f)}
                          >
                            {u && u.revisitUatMean !== null
                              ? fmtM(u.revisitUatMean)
                              : 'N/A'}
                          </td>
                          <td
                            className={
                              'whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right ' +
                              metresPerVisitColorClass(
                                u ? u.visitUatMedian : null,
                              )
                            }
                            title={buildMetresPerVisitTooltip(f)}
                          >
                            {u && u.visitUatMedian !== null
                              ? fmtM(u.visitUatMedian)
                              : 'N/A'}
                          </td>
                          {f.methodTallies
                            .slice(1)
                            .filter(function (mt) {
                              return uatMethodShown(mt.label);
                            })
                            .map(function (mt) {
                              return (
                                <td
                                  key={mt.label}
                                  className={
                                    'whitespace-nowrap px-3 py-2 text-right ' +
                                    rateColorClass(mt.rate)
                                  }
                                  title={buildMethodCellTooltip(
                                    f,
                                    mt.label,
                                    mt,
                                  )}
                                >
                                  {mt.rate === null
                                    ? 'NA'
                                    : mt.rate +
                                      '% (n=' +
                                      mt.decided +
                                      ')' +
                                      (mt.pending
                                        ? ', ' + mt.pending + ' pending'
                                        : '')}
                                </td>
                              );
                            })}
                        </tr>
                      );
                    })}
                </tbody>
              </table>
            </div>
          ) : (
            <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
              <p className="text-sm text-gray-500">
                No visits in the current filter.
              </p>
            </div>
          )}
        </div>
      )}

      {activeTab === 'audit_queue' && (
        <div className="space-y-6">
          <div>
            <h3 className="text-base font-semibold text-gray-900">
              Audit Queue
            </h3>
            <p className="text-xs text-gray-500">
              Visits still at Pending Audit after Labs photo audit results are
              applied, oldest first -- the reviewer backlog. A visit pending on
              its document photo leaves this list once every photo has a
              reviewer decision in Labs; one pending on another method (e.g.
              Signature) won't be cleared by a photo audit. Same visit
              population as the Verification Summary tab. Days waiting is
              counted from the visit date; only the last 90 days of visits are
              loaded.
            </p>
          </div>

          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <h4 className="mb-1 text-sm font-medium text-gray-800">
              Audit document photos
            </h4>
            <p className="mb-2 text-xs text-gray-500">
              Creates a Labs photo audit of every document photo (ANC card,
              immunization card, birth certificate, other document) that is not
              yet in a Labs audit. "Audit this week" makes one audit with every
              FLW's photos from that week (only weeks with photos left are
              listed); the per-FLW buttons make one audit for that FLW. Building
              can take a while -- click once and wait. Photos already in an
              earlier Labs audit are skipped. Reviewers pass or fail each photo
              under Audits.
            </p>
            {!canAuditPhotos ? (
              <p className="text-sm text-gray-500">
                Audit creation is not available on this page.
              </p>
            ) : (
              <div className="space-y-3">
                <p className="text-sm text-gray-700">
                  {photoAuditTotals.notInAudit +
                    ' photos not in an audit yet, ' +
                    photoAuditTotals.notReviewed +
                    ' in an audit but not reviewed, ' +
                    photoAuditTotals.pendingVisits +
                    ' visits Pending Audit.'}
                </p>
                <div>
                  <h5 className="mb-1 text-sm font-medium text-gray-800">
                    By week
                  </h5>
                  {photoAuditWeekRows.length === 0 ? (
                    <p className="text-sm text-gray-500">
                      No week has photos left to audit.
                    </p>
                  ) : (
                    <div className="overflow-x-auto rounded border border-gray-200">
                      <table className="min-w-full divide-y divide-gray-200 text-sm">
                        <thead className="bg-gray-50">
                          <tr>
                            <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                              Week (visit dates)
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                              Photos not in an audit
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                              FLWs
                            </th>
                            <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                              Photo audit
                            </th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-gray-200">
                          {photoAuditWeekRows.map(function (w) {
                            var wk = 'week:' + w.start;
                            var b = photoAuditButton(wk);
                            var existing =
                              weekAuditFor(w.start) ||
                              weekAuditFor(w.weekStart);
                            var liveSt =
                              photoAuditState[wk] && photoAuditState[wk].status;
                            var busyNow =
                              liveSt === 'running' || liveSt === 'building';
                            if (existing && !busyNow) {
                              return (
                                <tr key={w.weekStart}>
                                  <td className="whitespace-nowrap px-3 py-2 font-medium text-gray-900">
                                    {w.start + ' to ' + w.end}
                                  </td>
                                  <td className="whitespace-nowrap px-3 py-2 text-right font-semibold text-gray-900">
                                    {w.photos}
                                    {photoNotInConnectByWeek[w.weekStart] >
                                      0 && (
                                      <div
                                        className="text-xs font-normal text-amber-700"
                                        title="Document photos in CommCare HQ with no Connect visit. Labs audits are built from Connect visits, so these cannot go into an audit."
                                      >
                                        {'+' +
                                          photoNotInConnectByWeek[w.weekStart] +
                                          ' not in Connect'}
                                      </div>
                                    )}
                                  </td>
                                  <td className="whitespace-nowrap px-3 py-2 text-right text-gray-700">
                                    {w.nFlws || '—'}
                                  </td>
                                  <td className="px-3 py-2">
                                    <div className="flex flex-wrap items-center gap-3 text-sm">
                                      <a
                                        href={existing.url}
                                        className="text-blue-600 hover:underline"
                                        title="Every photo in this week's audit, reviewed or not"
                                      >
                                        {'Full audit' +
                                          (existing.photos
                                            ? ' (' +
                                              existing.photos +
                                              ' photos)'
                                            : '')}
                                      </a>
                                      {(function () {
                                        // "Unaudited photos" = photos with no verdict yet: photos in an
                                        // audit but not reviewed, plus photos not in any audit. Labs'
                                        // review page has no unreviewed-only filter, so photos not in
                                        // any audit are first put in a new audit holding only them
                                        // (exclude_prior_audited); the link then opens that audit.
                                        var oppId =
                                          Number(
                                            instance && instance.opportunity_id,
                                          ) || 765;
                                        function bulkUrl(sid) {
                                          return (
                                            '/audit/' +
                                            sid +
                                            '/bulk/?opportunity_id=' +
                                            oppId +
                                            (instance && instance.id
                                              ? '&workflow_run_id=' +
                                                instance.id
                                              : '')
                                          );
                                        }
                                        var st = photoAuditState[wk];
                                        var pend =
                                          Number(existing.pending) || 0;
                                        var n = (Number(w.photos) || 0) + pend;
                                        var cls =
                                          'text-blue-600 hover:underline';
                                        // Three states, each with its own wording:
                                        //   no audit yet  -> button "Create audit: N unaudited photos"
                                        //   being built   -> "Creating audit..." (disabled)
                                        //   audit exists  -> link "Open unaudited photos (N)"
                                        // The audit just created from this row: link to it only
                                        // while it still has unreviewed photos. Once its photos are
                                        // in the audit data with no pending ones, it is done, so
                                        // fall through to the other states.
                                        var stSid =
                                          st && st.session_id
                                            ? String(st.session_id)
                                            : null;
                                        var stLoaded =
                                          stSid &&
                                          (existing.sessionIds || []).indexOf(
                                            stSid,
                                          ) !== -1;
                                        var stDone =
                                          stLoaded &&
                                          !(
                                            (existing.pendingSessions || {})[
                                              stSid
                                            ] > 0
                                          );
                                        if (
                                          st &&
                                          st.status === 'ready' &&
                                          stSid &&
                                          !stDone
                                        ) {
                                          return (
                                            <a
                                              href={bulkUrl(st.session_id)}
                                              className={cls}
                                              title="The new audit with only this week's unaudited photos"
                                            >
                                              {'Open unaudited photos (' +
                                                (st.photos || n) +
                                                ')'}
                                            </a>
                                          );
                                        }
                                        if (
                                          st &&
                                          (st.status === 'running' ||
                                            st.status === 'building')
                                        ) {
                                          return (
                                            <span className="text-gray-600">
                                              Creating audit...
                                            </span>
                                          );
                                        }
                                        if (st && st.status === 'empty') {
                                          return (
                                            <span
                                              className="text-gray-600"
                                              title="Labs found no photo from this week that is not already in an audit. The count on the left comes from CommCare HQ forms; Labs audits Connect visits."
                                            >
                                              Labs: no new photos to audit
                                            </span>
                                          );
                                        }
                                        if (st && st.status === 'created') {
                                          return (
                                            <span className="text-gray-600">
                                              Audit created: refresh the page to
                                              open it
                                            </span>
                                          );
                                        }
                                        if (w.photos > 0) {
                                          return (
                                            <button
                                              disabled={!canAuditPhotos}
                                              onClick={function () {
                                                startPhotoAudit(null, {
                                                  start: w.start,
                                                  end: w.end,
                                                });
                                              }}
                                              className="rounded border border-gray-300 bg-white px-2 py-0.5 text-sm text-gray-800 hover:bg-gray-50"
                                              title="Puts the photos not in any audit into a new audit of their own"
                                            >
                                              {'Create audit: ' +
                                                w.photos +
                                                ' unaudited photo' +
                                                (w.photos === 1 ? '' : 's')}
                                            </button>
                                          );
                                        }
                                        if (pend > 0 && existing.pendingUrl) {
                                          return (
                                            <a
                                              href={existing.pendingUrl}
                                              className={cls}
                                              title="The audit that still has photos without a verdict"
                                            >
                                              {'Open unaudited photos (' +
                                                pend +
                                                ')'}
                                            </a>
                                          );
                                        }
                                        return (
                                          <span className="text-gray-500">
                                            No unaudited photos
                                          </span>
                                        );
                                      })()}
                                    </div>
                                  </td>
                                </tr>
                              );
                            }
                            return (
                              <tr key={w.weekStart}>
                                <td className="whitespace-nowrap px-3 py-2 font-medium text-gray-900">
                                  {w.start + ' to ' + w.end}
                                </td>
                                <td className="whitespace-nowrap px-3 py-2 text-right font-semibold text-gray-900">
                                  {w.photos}
                                  {photoNotInConnectByWeek[w.weekStart] > 0 && (
                                    <div
                                      className="text-xs font-normal text-amber-700"
                                      title="Document photos in CommCare HQ with no Connect visit. Labs audits are built from Connect visits, so these cannot go into an audit."
                                    >
                                      {'+' +
                                        photoNotInConnectByWeek[w.weekStart] +
                                        ' not in Connect'}
                                    </div>
                                  )}
                                </td>
                                <td className="whitespace-nowrap px-3 py-2 text-right text-gray-700">
                                  {w.nFlws}
                                </td>
                                <td className="px-3 py-2">
                                  <div className="flex flex-wrap items-center gap-3">
                                    <button
                                      disabled={b.disabled}
                                      onClick={function () {
                                        startPhotoAudit(null, {
                                          start: w.start,
                                          end: w.end,
                                        });
                                      }}
                                      className={
                                        'rounded border px-3 py-1 text-sm font-medium ' +
                                        (b.disabled
                                          ? 'border-gray-300 bg-gray-100 text-gray-600'
                                          : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50')
                                      }
                                    >
                                      {b.label === 'Audit document photos'
                                        ? 'Audit this week'
                                        : b.label}
                                    </button>
                                    <span className="text-xs">
                                      {photoAuditNote(wk)}
                                    </span>
                                  </div>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
                {photoAuditFlws.length > 0 && (
                  <div className="overflow-x-auto rounded border border-gray-200">
                    <table className="min-w-full divide-y divide-gray-200 text-sm">
                      <thead className="bg-gray-50">
                        <tr>
                          <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                            FLW
                          </th>
                          <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                            Photos not in an audit
                          </th>
                          <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                            In audit, not reviewed
                          </th>
                          <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                            Pending Audit visits
                          </th>
                          <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                            Photo audit
                          </th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-gray-200">
                        {photoAuditFlws.map(function (f) {
                          var b = photoAuditButton(f.username);
                          return (
                            <tr key={f.username}>
                              <td className="whitespace-nowrap px-3 py-2 font-medium text-gray-900">
                                {f.username}
                              </td>
                              <td
                                className={
                                  'whitespace-nowrap px-3 py-2 text-right ' +
                                  (f.notInAudit > 0
                                    ? 'font-semibold text-gray-900'
                                    : 'text-gray-500')
                                }
                              >
                                {f.notInAudit}
                              </td>
                              <td className="whitespace-nowrap px-3 py-2 text-right text-gray-700">
                                {f.notReviewed}
                              </td>
                              <td className="whitespace-nowrap px-3 py-2 text-right text-gray-700">
                                {f.pendingVisits}
                              </td>
                              <td className="px-3 py-2">
                                <div className="flex flex-wrap items-center gap-3">
                                  <button
                                    disabled={b.disabled || f.notInAudit === 0}
                                    onClick={function () {
                                      startPhotoAudit(f.username);
                                    }}
                                    className={
                                      'rounded border px-3 py-1 text-sm font-medium ' +
                                      (b.disabled || f.notInAudit === 0
                                        ? 'border-gray-300 bg-gray-100 text-gray-600'
                                        : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50')
                                    }
                                  >
                                    {b.label}
                                  </button>
                                  <span className="text-xs">
                                    {photoAuditNote(f.username)}
                                  </span>
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}
          </div>

          <div
            style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))',
              gap: 16,
            }}
          >
            {[
              {
                label: 'Pending Audit visits',
                value: auditQueue.total,
                sub:
                  auditQueue.verifiedTotal > 0
                    ? Math.round(
                        (auditQueue.total / auditQueue.verifiedTotal) * 100,
                      ) +
                      '% of ' +
                      auditQueue.verifiedTotal +
                      ' visits with an outcome'
                    : '',
              },
              {
                label: 'Oldest wait',
                value:
                  auditQueue.oldest === null
                    ? 'NA'
                    : auditQueue.oldest + ' days',
                sub: '',
              },
              {
                label: 'Waiting more than 7 days',
                value: auditQueue.over7,
                sub: '',
              },
              {
                label: 'Photo not audited yet',
                value: auditQueue.notAudited,
                sub: 'document photo pending, no Labs photo audit',
              },
              {
                label: 'Pending on something other than a photo',
                value: auditQueue.notPhoto,
                sub: 'e.g. Signature -- a photo audit will not clear these',
              },
            ].map(function (c) {
              return (
                <div
                  key={c.label}
                  className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm"
                >
                  <div className="text-xs font-medium text-gray-500">
                    {c.label}
                  </div>
                  <div className="text-2xl font-semibold text-gray-900">
                    {c.value}
                  </div>
                  {c.sub && (
                    <div className="text-xs text-gray-500">{c.sub}</div>
                  )}
                </div>
              );
            })}
          </div>

          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <h4 className="mb-1 text-sm font-medium text-gray-800">
              How long visits have been waiting
            </h4>
            <p className="mb-2 text-xs text-gray-500">
              Click a bucket to show only those visits in the list below.
            </p>
            {auditQueue.total > 0 ? (
              <div>
                <div
                  style={{
                    display: 'flex',
                    height: 24,
                    borderRadius: 4,
                    overflow: 'hidden',
                  }}
                >
                  {AUDIT_AGE_BUCKETS.map(function (b) {
                    var n = auditQueue.bucketCounts[b.key];
                    if (!n) return null;
                    return (
                      <div
                        key={b.key}
                        title={b.label + ': ' + n}
                        style={{
                          width: (n / auditQueue.total) * 100 + '%',
                          background: b.color,
                          opacity:
                            auditBucketFilter && auditBucketFilter !== b.key
                              ? 0.35
                              : 1,
                          cursor: 'pointer',
                        }}
                        onClick={function () {
                          setAuditBucketFilter(
                            auditBucketFilter === b.key ? null : b.key,
                          );
                        }}
                      />
                    );
                  })}
                </div>
                <div className="mt-2 flex flex-wrap gap-3">
                  {AUDIT_AGE_BUCKETS.map(function (b) {
                    var isActive = auditBucketFilter === b.key;
                    return (
                      <button
                        key={b.key}
                        onClick={function () {
                          setAuditBucketFilter(isActive ? null : b.key);
                        }}
                        className={
                          'rounded border px-3 py-1 text-sm font-medium ' +
                          (isActive
                            ? 'border-blue-600 bg-blue-600 text-white'
                            : 'border-gray-300 bg-white text-gray-700 hover:bg-gray-50')
                        }
                      >
                        <span
                          style={{
                            display: 'inline-block',
                            width: 10,
                            height: 10,
                            borderRadius: 2,
                            background: b.color,
                            marginRight: 6,
                          }}
                        />
                        {b.label}: {auditQueue.bucketCounts[b.key]}
                      </button>
                    );
                  })}
                </div>
              </div>
            ) : (
              <p className="text-sm text-gray-500">
                No visits are waiting for audit.
              </p>
            )}
          </div>

          {auditQueue.flws.length > 0 && (
            <div>
              <h4 className="mb-1 text-sm font-medium text-gray-800">By FLW</h4>
              <p className="mb-2 text-xs text-gray-500">
                One row per FLW with a pending visit, longest wait first.
              </p>
              <div className="overflow-x-auto rounded border border-gray-200">
                <table className="min-w-full divide-y divide-gray-200 text-sm">
                  <thead className="bg-gray-50">
                    <tr>
                      <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                        FLW
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                        Pending
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                        Oldest (days)
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                        Over 7 days
                      </th>
                      <th className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right font-medium text-gray-700">
                        Photo not audited
                      </th>
                      {auditQueue.visitTypes.map(function (vt) {
                        return (
                          <th
                            key={vt}
                            className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700"
                          >
                            {vt}
                          </th>
                        );
                      })}
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-200">
                    {auditQueue.flws.map(function (f) {
                      return (
                        <tr key={f.username}>
                          <td className="whitespace-nowrap px-3 py-2 font-medium text-gray-900">
                            {f.username}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-right text-gray-700">
                            {f.count}
                          </td>
                          <td
                            className={
                              'whitespace-nowrap px-3 py-2 text-right ' +
                              (f.oldest !== null && f.oldest > 7
                                ? 'bg-red-100 text-red-800'
                                : 'text-gray-700')
                            }
                          >
                            {f.oldest === null ? 'NA' : f.oldest}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-right text-gray-700">
                            {f.over7}
                          </td>
                          <td className="whitespace-nowrap border-r border-gray-200 px-3 py-2 text-right text-gray-700">
                            {f.notAudited}
                          </td>
                          {auditQueue.visitTypes.map(function (vt) {
                            return (
                              <td
                                key={vt}
                                className="whitespace-nowrap px-3 py-2 text-right text-gray-700"
                              >
                                {f.byType[vt] || ''}
                              </td>
                            );
                          })}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {auditListRows.length > 0 && (
            <div>
              <h4 className="mb-1 text-sm font-medium text-gray-800">
                Pending visits
                {auditBucketFilter
                  ? ' (' +
                    AUDIT_AGE_BUCKETS.filter(function (b) {
                      return b.key === auditBucketFilter;
                    })[0].label +
                    ')'
                  : ''}
              </h4>
              <p className="mb-2 text-xs text-gray-500">
                Oldest first.
                {auditListRows.length > AUDIT_LIST_LIMIT
                  ? ' Showing the oldest ' +
                    AUDIT_LIST_LIMIT +
                    ' of ' +
                    auditListRows.length +
                    '.'
                  : ''}
              </p>
              <div className="overflow-x-auto rounded border border-gray-200">
                <table className="min-w-full divide-y divide-gray-200 text-sm">
                  <thead className="bg-gray-50">
                    <tr>
                      <th className="whitespace-nowrap px-3 py-2 text-right font-medium text-gray-700">
                        Days waiting
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                        Visit date
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                        FLW
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                        Visit type
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                        Mother ID
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                        Visit ID
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                        Pending method(s)
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                        Document type
                      </th>
                      <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                        Photo audit status
                      </th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-gray-200">
                    {auditListRows.slice(0, AUDIT_LIST_LIMIT).map(function (r) {
                      return (
                        <tr key={r.form_instance_id || r.id}>
                          <td
                            className={
                              'whitespace-nowrap px-3 py-2 text-right ' +
                              (r.age_days !== null && r.age_days > 7
                                ? 'bg-red-100 text-red-800'
                                : 'text-gray-700')
                            }
                          >
                            {r.age_days === null ? 'NA' : r.age_days}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-gray-700">
                            {formatVisitDateTime(r.visit_datetime)}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-gray-900">
                            {r.username}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-gray-700">
                            {visitTypeLabel(r)}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 font-mono text-xs text-gray-600">
                            {r.mother_case_id}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 font-mono text-xs text-gray-600">
                            {r.form_instance_id}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-gray-700">
                            {r.pending_methods}
                          </td>
                          <td className="whitespace-nowrap px-3 py-2 text-gray-700">
                            {documentType(r)}
                          </td>
                          <td
                            className={
                              'whitespace-nowrap px-3 py-2 ' +
                              (r.has_audit
                                ? 'bg-yellow-100 text-yellow-800'
                                : r.photo_needs_audit
                                  ? 'bg-red-100 text-red-800'
                                  : 'bg-gray-100 text-gray-600')
                            }
                          >
                            {r.audit_status}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}
          <div className="rounded-lg border border-gray-200 bg-white p-4 shadow-sm">
            <h4 className="mb-1 text-sm font-medium text-gray-800">
              Photo fail reasons
            </h4>
            <p className="mb-2 text-xs text-gray-500">
              Visits with a document photo marked Fail in a Labs audit. Pick why
              it failed; "Other" needs a note. Reasons are saved on this run as
              soon as you pick one. Open the audit to see the photo again.
            </p>
            {photoFailList.length === 0 ? (
              <p className="text-sm text-gray-500">No failed photos yet.</p>
            ) : (
              <div className="space-y-2">
                <p className="text-sm text-gray-700">
                  {photoFailList.length -
                    photoFailReasonCounts._missing +
                    ' of ' +
                    photoFailList.length +
                    ' failed photos have a reason (' +
                    Math.round(
                      ((photoFailList.length - photoFailReasonCounts._missing) *
                        100) /
                        photoFailList.length,
                    ) +
                    '%). ' +
                    PHOTO_FAIL_REASONS.filter(function (r) {
                      return photoFailReasonCounts[r];
                    })
                      .map(function (r) {
                        return r + ': ' + photoFailReasonCounts[r];
                      })
                      .join(' · ')}
                </p>
                <div className="flex items-center gap-4 text-sm">
                  <label className="flex items-center gap-1 text-gray-700">
                    <input
                      type="checkbox"
                      checked={pfrOnlyMissing}
                      onChange={function (e) {
                        setPfrOnlyMissing(e.target.checked);
                      }}
                    />
                    Only photos without a reason
                  </label>
                  <button
                    type="button"
                    className="rounded border border-gray-300 px-2 py-1 text-xs text-gray-700 hover:bg-gray-50"
                    onClick={downloadPhotoFailReasons}
                  >
                    Download CSV
                  </button>
                </div>
                <div className="max-h-96 overflow-auto rounded border border-gray-200">
                  <table className="min-w-full divide-y divide-gray-200 text-sm">
                    <thead className="sticky top-0 bg-gray-50">
                      <tr>
                        <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                          Visit date
                        </th>
                        <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                          FLW
                        </th>
                        <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                          Photo
                        </th>
                        <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                          Reason
                        </th>
                        <th className="whitespace-nowrap px-3 py-2 text-left font-medium text-gray-700">
                          Note
                        </th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-gray-100">
                      {photoFailList
                        .filter(function (p) {
                          var e = photoFailReasons[p.xform];
                          return (
                            !pfrOnlyMissing ||
                            !(e && e.reason) ||
                            (e.reason === 'Other' && !e.note)
                          );
                        })
                        .slice(0, 300)
                        .map(function (p) {
                          var e = photoFailReasons[p.xform] || {};
                          var needsNote = e.reason === 'Other' && !e.note;
                          return (
                            <tr key={p.xform}>
                              <td className="whitespace-nowrap px-3 py-1.5 text-gray-800">
                                {p.visit_date}
                              </td>
                              <td className="whitespace-nowrap px-3 py-1.5 text-gray-800">
                                {p.username}
                              </td>
                              <td className="whitespace-nowrap px-3 py-1.5">
                                {p.url ? (
                                  <a
                                    href={p.url}
                                    target="_blank"
                                    rel="noopener noreferrer"
                                    className="text-blue-600 hover:underline"
                                  >
                                    Open audit
                                  </a>
                                ) : (
                                  <span className="text-gray-400">
                                    No audit link
                                  </span>
                                )}
                              </td>
                              <td className="px-3 py-1.5">
                                <select
                                  className={
                                    'rounded border px-2 py-1 text-sm ' +
                                    (e.reason
                                      ? 'border-gray-300'
                                      : 'border-red-400')
                                  }
                                  value={e.reason || ''}
                                  onChange={function (ev) {
                                    savePhotoFailReason(p.xform, {
                                      reason: ev.target.value,
                                    });
                                  }}
                                >
                                  <option value="">Pick a reason...</option>
                                  {PHOTO_FAIL_REASONS.map(function (r) {
                                    return (
                                      <option key={r} value={r}>
                                        {r}
                                      </option>
                                    );
                                  })}
                                </select>
                              </td>
                              <td className="px-3 py-1.5">
                                {e.reason === 'Other' ? (
                                  <input
                                    type="text"
                                    defaultValue={e.note || ''}
                                    placeholder="Note required"
                                    className={
                                      'w-56 rounded border px-2 py-1 text-sm ' +
                                      (needsNote
                                        ? 'border-red-400'
                                        : 'border-gray-300')
                                    }
                                    onBlur={function (ev) {
                                      if (ev.target.value !== (e.note || ''))
                                        savePhotoFailReason(p.xform, {
                                          note: ev.target.value.trim(),
                                        });
                                    }}
                                  />
                                ) : (
                                  <span className="text-gray-400">-</span>
                                )}
                              </td>
                            </tr>
                          );
                        })}
                    </tbody>
                  </table>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
      {activeTab === 'limits' && (
        <div className="space-y-4">
          <div className="rounded-lg border border-gray-200 bg-white p-4 text-sm text-gray-600 shadow-sm">
            <p>
              <span className="font-medium text-gray-800">Visits</span>: MBW
              visit limit from Connect (payment unit 994). Used = every MBW
              visit except over-limit ones (approved, pending, rejected and
              duplicate all count), which is how Connect counts against the
              limit.
            </p>
            <p className="mt-1">
              <span className="font-medium text-gray-800">Registrations</span>:
              mother registration limit and registrations counted from the FLW
              user case in HQ.
              {!hasRegSource && (
                <span className="text-amber-700">
                  {' '}
                  Not connected yet: these columns show a dash until the HQ data
                  source is added.
                </span>
              )}
            </p>
          </div>
          <div className="flex items-center gap-3">
            <input
              type="text"
              value={limSearch}
              onChange={function (e) {
                setLimSearch(e.target.value);
              }}
              placeholder="Search Connect ID"
              className="w-64 rounded border border-gray-300 px-2 py-1 text-sm"
            />
            <span className="text-sm text-gray-500">
              {limitRows.length} FLWs
            </span>
            <span className="text-xs text-gray-400">{regStatus}</span>
          </div>
          <div className="overflow-x-auto rounded-lg border border-gray-200 bg-white shadow-sm">
            <table className="min-w-full divide-y divide-gray-200 text-sm">
              <thead className="bg-gray-50">
                <tr>
                  {[
                    'Connect ID',
                    'Visit limit',
                    'Visits used',
                    'Visit limit used',
                    'Visits remaining',
                    'Reg limit',
                    'Registrations',
                    'Reg limit used',
                    'Registrations remaining',
                  ].map(function (h) {
                    return (
                      <th
                        key={h}
                        className="px-3 py-2 text-left font-medium text-gray-700"
                      >
                        {h}
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {limitRows
                  .filter(function (r) {
                    return (
                      !limSearch || r.username.indexOf(limSearch.trim()) !== -1
                    );
                  })
                  .map(function (r) {
                    var dash = function (v) {
                      return v === null || v === undefined
                        ? '—'
                        : v.toLocaleString();
                    };
                    var pct = function (p) {
                      if (p === null || p === undefined) return '—';
                      return Math.round(p * 100) + '%';
                    };
                    var pctClass = function (p) {
                      if (p === null || p === undefined) return 'text-gray-400';
                      if (p >= 1) return 'font-medium text-red-700';
                      if (p >= 0.9) return 'font-medium text-amber-700';
                      return 'text-gray-800';
                    };
                    return (
                      <tr key={r.username}>
                        <td className="px-3 py-2 font-mono text-xs">
                          {r.username}
                        </td>
                        <td className="px-3 py-2">{dash(r.visit_limit)}</td>
                        <td className="px-3 py-2">{dash(r.visits_used)}</td>
                        <td className={'px-3 py-2 ' + pctClass(r.visit_pct)}>
                          {pct(r.visit_pct)}
                        </td>
                        <td className="px-3 py-2">
                          {dash(r.visits_remaining)}
                        </td>
                        <td className="px-3 py-2">{dash(r.reg_limit)}</td>
                        <td className="px-3 py-2">{dash(r.regs_used)}</td>
                        <td className={'px-3 py-2 ' + pctClass(r.reg_pct)}>
                          {pct(r.reg_pct)}
                        </td>
                        <td className="px-3 py-2">{dash(r.regs_remaining)}</td>
                      </tr>
                    );
                  })}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {activeTab === 'definitions' && (
        <div className="max-w-3xl space-y-6">
          {DEFINITION_SECTIONS.map(function (section, i) {
            return (
              <div
                key={i}
                className="rounded-lg border border-gray-200 bg-white p-6 shadow-sm"
              >
                <h3 className="mb-3 text-lg font-semibold text-gray-900">
                  {section.title}
                </h3>
                {section.body && (
                  <p className="whitespace-pre-line text-sm text-gray-700">
                    {section.body}
                  </p>
                )}
                {section.items && (
                  <dl className={section.body ? 'mt-3 space-y-2' : 'space-y-2'}>
                    {section.items.map(function (item, j) {
                      return (
                        <div key={j}>
                          <dt className="text-sm font-medium text-gray-900">
                            {item.name}
                          </dt>
                          {item.def && (
                            <dd className="ml-4 text-sm text-gray-600">
                              {item.def}
                            </dd>
                          )}
                          {item.field && (
                            <dd className="ml-4 font-mono text-xs text-gray-500">
                              {item.field}
                            </dd>
                          )}
                        </div>
                      );
                    })}
                  </dl>
                )}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
