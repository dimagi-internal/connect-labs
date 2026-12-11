"""FLW NPS & feedback survey report — Open Chat Studio survey bots, by program and round.

Every Connect opportunity shares one standard worker feedback survey (6 core
questions about Connect, up to 2 about the program), run by an OCS bot. This
report is the main record of its results: NPS with counts, CSAT, response rate,
the program questions, and the workers' own words, per survey round, and a
comparison across rounds/programs once there are two or more.

Data path. The bots save each answer with OCS's update-user-data tool, so the
answers live in OCS *participant data* (keys q1..q8, interview_status,
preferred_language, flag). The session list API leaves participant data out,
so the pipeline sets ``session_detail`` (one detail read per session; OCS's
snapshot of participant data as of that session's latest trace, so a later
round does not overwrite an earlier one). The bots live on their own OCS team,
named by ``ocs_team``; its key comes from settings.OCS_TEAM_API_KEYS, never
from the schema. Nothing about the bot changes.

No key? ``EXPORT_SCHEMA`` reads OCS Participants exports from a Drive folder
instead (one CSV per round; ``surveys[].file`` picks the round's file). The
render reads either source.

One survey = one pipeline + one entry in ``config.surveys`` naming its alias.
Add a program or round by adding a pipeline source (same schema, its own
experiment_id) and a ``surveys`` entry.

Reporting rules (from the survey design):
  * counts always shown beside a score ("18 promoters, 12 passives, 10
    detractors of 40; NPS +20");
  * no breakdown of fewer than ``minGroupSize`` (10) workers;
  * a score needs ``minToReport`` (30) responses, a ranking ``minToRank`` (100);
  * one response per worker per round: the first complete one, else the most
    advanced partial one;
  * individual answers never carry a worker's identity here — the report shows
    aggregates and the workers' words, not who said them.
"""

#: The OCS team the FLW feedback survey bots live on. Each instance's pipeline
#: names its bot (experiment_id); this is only the template's default team.
DEFAULT_OCS_TEAM = "feedback-connect-flws"

DEFINITION = {
    "name": "FLW NPS & Feedback Survey",
    "description": (
        "NPS, CSAT, response rate and the workers' own words from the Connect FLW feedback survey "
        "bots (Open Chat Studio), per program and round."
    ),
    "version": 1,
    "templateType": "flw_nps_survey",
    "statuses": [
        {"id": "in_progress", "label": "In Progress", "color": "blue"},
        {"id": "completed", "label": "Completed", "color": "green"},
    ],
    "config": {
        "auth_requires": ["connect"],
        # One entry per survey round. `alias` names its pipeline source.
        # invited: workers sent the survey this round (the response-rate denominator).
        #   Leave it null to count it from Connect (see ELIGIBILITY_SCHEMA): workers
        #   who delivered on minDeliveryDays+ days, not suspended, with a phone number.
        # excluded: workers left out by the eligibility rules, with why.
        # start / end (YYYY-MM-DD, optional): only sessions created in the window.
        # file (optional, for the Drive export source): only rows from files whose
        # name contains it, e.g. "round-1".
        # eligibilityAlias / opportunityIds (optional): when one report holds several
        # programs, each survey's invited count reads its own eligibility source and
        # only its program's opportunities' workers. Rounds of one program share them.
        "surveys": [
            {
                "alias": "responses",
                "program": "CHC",
                "round": "Endline",
                "invited": None,
                "excluded": None,
                "exclusionNote": "",
                "paymentStatus": "",
                "start": "",
                "end": "",
                "file": "",
            }
        ],
        # The Drive folder the exports go in: the report's "Upload CSV" button points
        # here and "Sync" re-reads it.
        "uploadFolderUrl": "",
        # The bot's name in Open Chat Studio, for the upload steps.
        "botName": "",
        # OCS participant identifiers to leave out (test and demo accounts).
        "excludeParticipants": [],
        # Email domains whose participants are internal (staff testing the bot):
        # left out of every figure.
        "excludeDomains": ["dimagi.com"],
        # The survey design's invite rule: delivered on at least this many separate
        # days across the program's opportunities.
        "minDeliveryDays": 3,
        "minGroupSize": 10,
        "minToReport": 30,
        "minToRank": 100,
        # Where "high" starts, for the NPS x CSAT reading. Programme decisions,
        # not facts: change them here.
        "npsHighAt": 30,
        "csatHighAt": 4.0,
    },
    "pipeline_sources": [],
}

PARTICIPANT_DATA_KEYS = [
    "q1",
    "q2",
    "q3",
    "q4",
    "q5",
    "q6",
    "q7",
    "q8",
    "interview_status",
    "preferred_language",
    "flag",
    "interview_start_time",
]

RESPONSES_SCHEMA = {
    # One row per OCS session (terminal_stage visit_level). The fetcher puts the
    # whole session under form_json["session"]; session_detail adds
    # session.participant_data and session.message_count.
    "data_source": {
        "type": "ocs_sessions",
        "experiment_id": "",  # the survey bot's public id, set per instance
        "ocs_team": DEFAULT_OCS_TEAM,
        "session_detail": True,
    },
    "grouping_key": "username",  # participant.identifier, set by the fetcher
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "session_id", "path": "session.id", "aggregation": "first"},
        {"name": "participant", "path": "session.participant.identifier", "aggregation": "first"},
        {"name": "session_status", "path": "session.status", "aggregation": "first"},
        {"name": "created_at", "path": "session.created_at", "aggregation": "first"},
        {"name": "updated_at", "path": "session.updated_at", "aggregation": "first"},
        {"name": "message_count", "path": "session.message_count", "aggregation": "first"},
    ]
    + [
        {"name": key, "path": f"session.participant_data.{key}", "aggregation": "first"}
        for key in PARTICIPANT_DATA_KEYS
    ],
}

#: The no-key alternative: OCS Participants exports (one CSV per round, exported
#: from the OCS Participants page filtered to the survey bot) dropped in a Drive
#: folder under the workflow-data root. The export has one row per participant:
#: identifier, channel, name, and a "data.<key>" column per participant-data key.
#: Field paths split on dots, so a "data.q1" column cannot be read by path; the
#: `row` field takes the whole kept row (JSON) and the render unpacks it.
#: `columns` drops the worker's name. Export each round before the next starts:
#: participant data holds only the latest answers.
#:
#: The same folder may instead hold the bot's Chat export (Chatbots -> the bot ->
#: Sessions -> Export): one row per MESSAGE, each carrying "Participant Data" as it
#: stood at that message. That is better -- each session keeps its own answers, so
#: a later round does not overwrite an earlier one, and it shows everyone the bot
#: messaged, replied or not. The render collapses it to one row per session (the
#: latest message's participant data). The message text and the participant's
#: name are left out.
CHAT_EXPORT_COLUMNS = [
    "Session ID",
    "Participant Identifier",
    "Participant Data",
    "Message Date",
    "Message Type",
    "Chatbot Name",
    "Platform",
]
EXPORT_SCHEMA = {
    "data_source": {
        "type": "gdrive",
        "folder_id": "",  # set per instance; a Drive folder under the workflow-data root
        "file_pattern": "*.csv",
        "username_column": "identifier",
        "columns": ["identifier"] + [f"data.{key}" for key in PARTICIPANT_DATA_KEYS] + CHAT_EXPORT_COLUMNS,
    },
    "grouping_key": "username",
    "terminal_stage": "visit_level",
    "fields": [
        {"name": "row", "path": "row", "aggregation": "first"},
        {"name": "file_name", "path": "file.name", "aggregation": "first"},
        {"name": "file_modified", "path": "file.modified", "aggregation": "first"},
    ],
}

#: Who was invited, from Connect: one row per worker per opportunity with
#: days_active (distinct days with a delivered visit: approved, rejected or
#: over_limit). Attach as alias "eligibility" and set the workflow's
#: opportunity_ids to every opportunity of the program (revisit rounds included);
#: the render sums days across them and takes suspension and phone number from
#: Connect's worker list. Two known limits, both only at the 3-day line:
#:  * a worker who delivered for two opportunities on the same date counts that
#:    date twice (a list of dates can't be aggregated over pre_aggregate_by, so the
#:    union of dates isn't available from an aggregated pipeline);
#:  * the aggregated stage doesn't apply `filters` to days_active
#:    (build_flw_aggregation_query), so a day with only pending or duplicate visits
#:    counts too. Program 217 has only approved, rejected and over_limit visits, so
#:    there it changes nothing.
ELIGIBILITY_SCHEMA = {
    "data_source": {"type": "connect_csv"},
    "filters": {"status": ["approved", "rejected", "over_limit"]},
    "grouping_key": "username",
    "terminal_stage": "aggregated",
    "fields": [],
}

PIPELINE_SCHEMAS = [
    {
        "alias": "responses",
        "name": "FLW survey sessions (OCS)",
        "description": "One row per survey bot session, with the answers the bot saved (participant data).",
        "schema": RESPONSES_SCHEMA,
    },
]

RENDER_CODE = r"""
function WorkflowUI({ definition, instance, workers, pipelines, links, actions, onUpdateState, view }) {
  var config = (definition && definition.config) || {};
  var surveys = (config.surveys && config.surveys.length) ? config.surveys : [{ alias: "responses", program: "", round: "" }];
  var MIN_GROUP = config.minGroupSize || 10;
  var MIN_REPORT = config.minToReport || 30;
  var MIN_RANK = config.minToRank || 100;
  var NPS_HIGH = (config.npsHighAt === undefined || config.npsHighAt === null) ? 30 : config.npsHighAt;
  var CSAT_HIGH = config.csatHighAt || 4.0;
  var excluded = new Set((config.excludeParticipants || []).map(String));
  // Internal (staff / test) accounts, by email domain: never counted.
  var internalDomains = (config.excludeDomains || ["dimagi.com"]).map(function (d) { return String(d).toLowerCase().replace(/^@/, ""); });
  function isInternal(who) {
    var w = who.toLowerCase();
    return excluded.has(who) || internalDomains.some(function (d) { return w.slice(-(d.length + 1)) === "@" + d; });
  }

  // ---- who was invited, from Connect (the survey design's "Who gets the survey") ----
  // Invited = delivered on MIN_DAYS+ separate days across the program's
  // opportunities (revisit rounds included), not suspended, with a phone number.
  // Delivery days come from the `eligibility` pipeline (one row per worker per
  // opportunity, days_active = distinct delivery days there), summed across
  // opportunities; suspension and phone come from Connect's worker list.
  // A config surveys[].invited overrides it for that round.
  var MIN_DAYS = config.minDeliveryDays || 3;
  // Each survey can name its own eligibility source (surveys[].eligibilityAlias) and
  // the opportunities its workers come from (surveys[].opportunityIds), so programs
  // in one report never share a denominator. Rounds of one program share them.
  var invitedCache = {};
  function connectInvited(s) {
    var alias = (s && s.eligibilityAlias) || config.eligibilityAlias || "eligibility";
    var oppIds = (s && s.opportunityIds && s.opportunityIds.length) ? new Set(s.opportunityIds.map(String)) : null;
    var key = alias + "|" + (oppIds ? Array.from(oppIds).sort().join(",") : "*");
    if (invitedCache[key] !== undefined) return invitedCache[key];
    return (invitedCache[key] = countInvited(alias, oppIds));
  }
  function countInvited(alias, oppIds) {
    var src = pipelineSource(alias);
    if (sourceError(src)) return null; // a failed read is "not known", never a count
    var rows = (src && src.rows) || [];
    if (!rows.length) return null;
    // Without Connect's worker list, suspension and phone can't be checked:
    // the number invited is not known rather than everyone who delivered.
    if (!workers || !workers.length) return null;
    var inScope = function (o) { return !oppIds || (o !== null && o !== undefined && oppIds.has(String(o))); };
    var days = {}, opps = new Set();
    rows.forEach(function (r) {
      var u = r.username === null || r.username === undefined ? "" : String(r.username);
      if (!u || isInternal(u) || !inScope(r.opportunity_id)) return;
      if (r.opportunity_id !== null && r.opportunity_id !== undefined) opps.add(String(r.opportunity_id));
      days[u] = (days[u] || 0) + (parseInt(r.days_active, 10) || 0);
    });
    var info = {};
    var phoneKnown = false;
    workers.forEach(function (w) {
      var u = w && w.username ? String(w.username) : "";
      if (!u || isInternal(u)) return;
      if (oppIds && w.opportunity_id !== undefined && w.opportunity_id !== null && !oppIds.has(String(w.opportunity_id))) return;
      var i = info[u] || (info[u] = { suspended: false, phone: false });
      if (w.suspended === true || w.suspended === "true" || w.suspended === "True") i.suspended = true;
      if (w.phone_number !== undefined) phoneKnown = true;
      if (w.phone_number && String(w.phone_number).trim()) i.phone = true;
    });
    var out = { invited: 0, fewDays: 0, neverDelivered: 0, suspended: 0, noPhone: 0, phoneKnown: phoneKnown, nOpps: opps.size };
    new Set(Object.keys(info).concat(Object.keys(days))).forEach(function (u) {
      var d = days[u] || 0, i = info[u] || {};
      if (d === 0) { out.neverDelivered++; return; }
      if (d < MIN_DAYS) { out.fewDays++; return; }
      if (i.suspended) { out.suspended++; return; }
      if (phoneKnown && !i.phone) { out.noPhone++; return; }
      out.invited++;
    });
    return out;
  }

  var selectedState = React.useState(0);
  var selected = selectedState[0], setSelected = selectedState[1];
  var noteState = React.useState("");
  var note = noteState[0], setNote = noteState[1];
  var UPLOAD_URL = text(config.uploadFolderUrl);
  // Rows of a live Open Chat Studio source (`ocs_participants`) carry this file name.
  var LIVE_FILE = "ocs-participants-live";
  var stepsState = React.useState(false);
  var showSteps = stepsState[0], setShowSteps = stepsState[1];
  var BOT = text(config.botName) || "the survey bot";
  function copyLink() {
    var copy = actions && actions.copyText ? actions.copyText(UPLOAD_URL)
      : (navigator.clipboard ? navigator.clipboard.writeText(UPLOAD_URL) : Promise.reject(new Error("no clipboard")));
    return Promise.resolve(copy).then(
      function () { setNote("copied"); },
      function () { setNote("show"); }
    );
  }
  function openUpload() {
    // Labs pages may only open Labs addresses, so a Drive link is usually refused:
    // then the link is copied, to paste into a new tab.
    if (!UPLOAD_URL) { setNote("nourl"); return; }
    var go = actions && actions.navigate ? actions.navigate(UPLOAD_URL, { newTab: true }) : Promise.reject(new Error("no navigate"));
    Promise.resolve(go).then(function () { setNote(""); }, copyLink);
  }
  function sync() {
    // Labs re-reads the Drive folder whenever its files have changed, so loading
    // the page again picks up a newly uploaded export.
    setNote("syncing");
    if (actions && actions.reload) {
      Promise.resolve(actions.reload()).catch(function () { setNote("syncfailed"); });
    } else {
      setNote("syncfailed");
    }
  }

  function pipelineSource(alias) {
    return (view && view.pipelines && view.pipelines[alias]) || (pipelines && pipelines[alias]);
  }
  // A read that failed is reported, not shown as zero responses: the pipeline's own
  // error, or any opportunity's (a multi-opportunity read keeps those per opportunity).
  function sourceError(src) {
    var m = src && src.metadata;
    if (!m) return "";
    if (m.error) return text(m.error);
    if (m.auth_error) return text(m.auth_error);
    var per = m.per_opp || {};
    for (var k in per) {
      if (per[k] && per[k].error) return text(per[k].error);
    }
    return "";
  }
  function rowsFor(s) {
    var src = pipelineSource(s.alias);
    // A survey read from a Drive folder of exports can name its round's file. Pick
    // the files first, so a Chat session is collapsed from this round's files only.
    var rows = ((src && src.rows) || []).filter(function (r) {
      return !s.file || text(r.file_name).toLowerCase().indexOf(String(s.file).toLowerCase()) >= 0;
    }).map(fromExport);
    // A Chat export has one row per message: keep one row per session, with the
    // participant data of its latest message (the same message in two exports is
    // the same message, so a newer export simply supersedes an older one).
    var bySession = {}, order = [], out = [];
    rows.forEach(function (r) {
      if (!r.__chat) { out.push(r); return; }
      var sid = r.session_id;
      if (!sid) return;
      var c = bySession[sid];
      if (!c) { c = bySession[sid] = { first: r.message_date, last: "", data: {}, replied: false, row: r }; order.push(sid); }
      if (r.message_date && (!c.first || r.message_date < c.first)) c.first = r.message_date;
      if (r.message_type === "human") c.replied = true;
      if (r.message_date >= c.last) { c.last = r.message_date; c.data = r.__data || {}; c.row = r; }
    });
    order.forEach(function (sid) {
      var c = bySession[sid];
      var row = Object.assign({}, c.data, {
        id: sid, session_id: sid, participant: c.row.participant, platform: c.row.platform,
        file_name: c.row.file_name, file_modified: c.row.file_modified,
        created_at: c.first, updated_at: c.last, replied: c.replied, chat: true,
      });
      out.push(row);
    });
    return out;
  }
  // The files the report read, newest first (shown under the Upload / Sync buttons).
  function filesRead() {
    var seen = {};
    surveys.forEach(function (s) {
      var src = (view && view.pipelines && view.pipelines[s.alias]) || (pipelines && pipelines[s.alias]);
      ((src && src.rows) || []).forEach(function (r) {
        var n = r.file_name;
        if (n && !seen[n]) seen[n] = text(r.file_modified);
      });
    });
    return Object.keys(seen).map(function (n) { return { name: n, modified: seen[n] }; })
      .sort(function (a, b) { return a.modified < b.modified ? 1 : -1; });
  }
  // A row of an OCS Participants export (read from Drive) carries the whole CSV
  // row in `row`, as JSON text: identifier plus data.<key> cells. Unpack it into
  // the same shape a session row has, so everything below reads either source.
  function fromExport(row) {
    var cells = row && row.row;
    if (typeof cells === "string") {
      try { cells = JSON.parse(cells); } catch (e) { cells = null; }
    }
    if (!cells || typeof cells !== "object") return row;
    if (cells["Session ID"] !== undefined && cells["Session ID"] !== null) {
      var data = cells["Participant Data"];
      if (typeof data === "string") {
        try { data = JSON.parse(data); } catch (e) { data = {}; }
      }
      return {
        __chat: true, __data: (data && typeof data === "object") ? data : {},
        session_id: text(cells["Session ID"]), participant: text(cells["Participant Identifier"]),
        message_date: text(cells["Message Date"]), message_type: text(cells["Message Type"]),
        platform: text(cells["Platform"]), file_name: row.file_name, file_modified: row.file_modified,
      };
    }
    var out = Object.assign({}, row);
    Object.keys(cells).forEach(function (k) {
      var key = k.indexOf("data.") === 0 ? k.slice(5) : k;
      if (out[key] === undefined || out[key] === null || out[key] === "") out[key] = cells[k];
    });
    if (!out.participant) out.participant = cells.identifier;
    if (!out.created_at) out.created_at = isoDate(out.interview_start_time);
    return out;
  }

  // The bot writes interview_start_time itself: usually ISO, sometimes as text
  // ("Thursday, 10 December 2026 16:49:45 UTC"). A round's date window needs ISO, so
  // text is read as UTC; anything unreadable is kept as it is (no window applies).
  var MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
  function isoDate(v) {
    var t = text(v);
    if (!t || /^\d{4}-\d{2}-\d{2}/.test(t)) return t;
    function month(name) { return name.length >= 3 ? MONTHS.indexOf(name.slice(0, 3).toLowerCase()) + 1 : 0; }
    function pad(n) { return (n < 10 ? "0" : "") + n; }
    var d = 0, mo = 0, y = 0;
    var a = t.match(/(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]+),?\s+(\d{4})/);
    var b = t.match(/([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})/);
    if (a && month(a[2])) { d = +a[1]; mo = month(a[2]); y = +a[3]; }
    else if (b && month(b[1])) { d = +b[2]; mo = month(b[1]); y = +b[3]; }
    if (!mo || d < 1 || d > 31) return t;
    var tm = t.match(/(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(am|pm)?/i);
    var h = tm ? +tm[1] % (tm[4] ? 12 : 24) + (tm[4] && tm[4].toLowerCase() === "pm" ? 12 : 0) : 0;
    return y + "-" + pad(mo) + "-" + pad(d) + (tm ? "T" + pad(h) + ":" + tm[2] + ":" + (tm[3] || "00") + "Z" : "");
  }

  // ---- parsing the bot's saved answers -------------------------------------
  function text(v) {
    if (v === null || v === undefined) return "";
    return String(v).trim();
  }
  function english(v) {
    // Open answers in another language are saved as "<original> [EN: <translation>]".
    var t = text(v);
    var m = t.match(/\[EN:\s*([\s\S]*?)\]\s*$/i);
    return m ? m[1].trim() : t;
  }
  function isSkipped(v) {
    return /^skip/i.test(text(v));
  }
  function answered(v) {
    return text(v) !== "" && !isSkipped(v);
  }
  var WORD_NUMBERS = { zero: 0, one: 1, two: 2, three: 3, four: 4, five: 5, six: 6, seven: 7, eight: 8, nine: 9, ten: 10 };
  function scale(v, lo, hi) {
    var t = english(v).toLowerCase();
    if (!t || isSkipped(t)) return null;
    var m = t.match(/-?\d+(\.\d+)?/);
    var n = m ? Math.round(parseFloat(m[0])) : null;
    if (n === null) {
      var w = t.match(/\b(zero|one|two|three|four|five|six|seven|eight|nine|ten)\b/);
      n = w ? WORD_NUMBERS[w[1]] : null;
    }
    return (n !== null && n >= lo && n <= hi) ? n : null;
  }
  var PAY_OPTIONS = ["much lower", "lower", "about the same", "higher", "much higher"];
  function payComparison(v) {
    var t = english(v).toLowerCase();
    if (!t || isSkipped(t)) return null;
    if (/much\s+lower/.test(t)) return "much lower";
    if (/much\s+higher/.test(t)) return "much higher";
    if (/same/.test(t)) return "about the same";
    if (/lower/.test(t)) return "lower";
    if (/higher/.test(t)) return "higher";
    var n = scale(t, 1, 5);
    return n ? PAY_OPTIONS[n - 1] : null;
  }

  // ---- one response per worker per round -----------------------------------
  function inWindow(row, s) {
    var d = text(row.created_at).slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(d)) d = ""; // no usable date: the window can't apply
    if (s.start && d && d < s.start) return false;
    if (s.end && d && d > s.end) return false;
    return true;
  }
  var STATUS_RANK = { interview_complete: 4, interview_partial: 3, interview_ongoing: 2, interview_later: 1 };
  function answeredCount(r) {
    var n = 0;
    for (var i = 1; i <= 8; i++) if (text(r["q" + i])) n++;
    return n;
  }
  function better(a, b) {
    // Prefer the first complete response; otherwise the most advanced one.
    var ra = STATUS_RANK[text(a.interview_status)] || 0, rb = STATUS_RANK[text(b.interview_status)] || 0;
    if (ra === 4 && rb === 4) return text(a.created_at) <= text(b.created_at) ? a : b;
    if (ra !== rb) return ra > rb ? a : b;
    var na = answeredCount(a), nb = answeredCount(b);
    if (na !== nb) return na > nb ? a : b;
    return text(a.updated_at) >= text(b.updated_at) ? a : b;
  }
  function responsesFor(s) {
    var seenSessions = new Set();
    var byWorker = {};
    var sessions = 0;
    var internal = new Set();
    var messaged = new Set(), replied = new Set();
    var live = false;
    rowsFor(s).forEach(function (row) {
      // The same session can be read more than once (once per opportunity): it is
      // counted once, and the copies are resolved by better() below, not read order.
      var sid = text(row.session_id) || text(row.id);
      var who = text(row.participant) || text(row.username);
      if (!who || !inWindow(row, s)) return;
      if (isInternal(who)) { internal.add(who); return; }
      if (!sid || !seenSessions.has(sid)) sessions++;
      if (sid) seenSessions.add(sid);
      if (row.chat) { messaged.add(who); if (row.replied) replied.add(who); }
      if (text(row.file_name) === LIVE_FILE) live = true;
      byWorker[who] = byWorker[who] ? better(byWorker[who], row) : row;
    });
    return { list: Object.keys(byWorker).map(function (k) { return byWorker[k]; }), sessions: sessions, internal: internal.size, messaged: messaged.size, replied: replied.size, live: live };
  }

  // ---- figures ---------------------------------------------------------------
  function summarise(s) {
    var error = sourceError(pipelineSource(s.alias));
    var fromConnect = s.invited ? null : connectInvited(s);
    var got = responsesFor(s);
    var list = got.list;
    var status = { interview_complete: 0, interview_partial: 0, interview_ongoing: 0, interview_later: 0, none: 0 };
    list.forEach(function (r) {
      var st = text(r.interview_status);
      if (status[st] !== undefined) status[st]++; else status.none++;
    });
    var scored = list.filter(function (r) { return scale(r.q1, 0, 10) !== null; });
    var p = 0, pa = 0, d = 0;
    scored.forEach(function (r) {
      var n = scale(r.q1, 0, 10);
      if (n >= 9) p++; else if (n >= 7) pa++; else d++;
    });
    var n = scored.length;
    var nps = n ? Math.round(((p - d) / n) * 100) : null;
    var moe = null;
    if (n) {
      var pp = p / n, pd = d / n;
      moe = Math.round(1.96 * Math.sqrt(Math.max(0, pp + pd - Math.pow(pp - pd, 2)) / n) * 100);
    }
    function dist(key, lo, hi) {
      var counts = {}, total = 0, sum = 0, unclear = 0, skipped = 0;
      for (var i = lo; i <= hi; i++) counts[i] = 0;
      list.forEach(function (r) {
        var v = r[key];
        if (!text(v)) return;
        if (isSkipped(v)) { skipped++; return; }
        var x = scale(v, lo, hi);
        if (x === null) { unclear++; return; }
        counts[x]++; total++; sum += x;
      });
      return { counts: counts, total: total, mean: total ? sum / total : null, unclear: unclear, skipped: skipped };
    }
    var pay = { counts: {}, total: 0, unclear: 0, skipped: 0 };
    PAY_OPTIONS.forEach(function (o) { pay.counts[o] = 0; });
    list.forEach(function (r) {
      if (!text(r.q6)) return;
      if (isSkipped(r.q6)) { pay.skipped++; return; }
      var o = payComparison(r.q6);
      if (o) { pay.counts[o]++; pay.total++; } else pay.unclear++;
    });
    var csat = dist("q8", 1, 5);
    var cross = { promoter: { hi: 0, lo: 0 }, passive: { hi: 0, lo: 0 }, detractor: { hi: 0, lo: 0 } };
    var crossN = 0;
    list.forEach(function (r) {
      var a = scale(r.q1, 0, 10), c = scale(r.q8, 1, 5);
      if (a === null || c === null) return;
      var cat = a >= 9 ? "promoter" : a >= 7 ? "passive" : "detractor";
      cross[cat][c >= 4 ? "hi" : "lo"]++;
      crossN++;
    });
    var languages = {};
    list.forEach(function (r) {
      var l = text(r.preferred_language).toLowerCase() || "not chosen";
      languages[l] = (languages[l] || 0) + 1;
    });
    function words(key) {
      return list
        .filter(function (r) { return answered(r[key]); })
        .map(function (r) {
          var a = scale(r.q1, 0, 10);
          return { text: english(r[key]), original: text(r[key]), cat: a === null ? "" : a >= 9 ? "promoter" : a >= 7 ? "passive" : "detractor" };
        })
        .sort(function (x, y) { return x.text.localeCompare(y.text); });
    }
    var flags = list.filter(function (r) { return answered(r.flag); }).map(function (r) { return text(r.flag); });

    function bucket(a) { return a >= 9 ? "promoter" : a >= 7 ? "passive" : "detractor"; }
    // When the responses came: one per worker (the response kept above), by the
    // day it started (a chat's first message, or the bot's interview_start_time).
    var byDay = {}, noDate = 0;
    scored.forEach(function (r) {
      var day = text(r.created_at).slice(0, 10);
      if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) { noDate++; return; }
      byDay[day] = (byDay[day] || 0) + 1;
    });
    var days = [];
    var known = Object.keys(byDay).sort();
    if (known.length) {
      var t = Date.parse(known[0] + "T00:00:00Z"), last = Date.parse(known[known.length - 1] + "T00:00:00Z");
      for (; t <= last && days.length < 400; t += 86400000) {
        var key = new Date(t).toISOString().slice(0, 10);
        days.push({ day: key, n: byDay[key] || 0 });
      }
    }
    // The full 0–10 spread behind the NPS.
    var scores = [];
    for (var sc = 0; sc <= 10; sc++) scores.push(0);
    scored.forEach(function (r) { scores[scale(r.q1, 0, 10)]++; });
    // CSAT by NPS group.
    var csatBy = {};
    ["promoter", "passive", "detractor"].forEach(function (k) { csatBy[k] = { n: 0, sum: 0, sat: 0 }; });
    list.forEach(function (r) {
      var a = scale(r.q1, 0, 10), c = scale(r.q8, 1, 5);
      if (a === null || c === null) return;
      var g = csatBy[bucket(a)];
      g.n++; g.sum += c; if (c >= 4) g.sat++;
    });
    // How each rated answer moves with Q1 (Pearson r).
    function pearson(get) {
      var xs = [], ys = [];
      list.forEach(function (r) {
        var a = scale(r.q1, 0, 10), b = get(r);
        if (a === null || b === null || b === undefined) return;
        xs.push(b); ys.push(a);
      });
      var m = xs.length;
      if (m < 2) return { n: m, r: null };
      var mx = xs.reduce(function (u, v) { return u + v; }, 0) / m, my = ys.reduce(function (u, v) { return u + v; }, 0) / m;
      var sxy = 0, sxx = 0, syy = 0;
      for (var i = 0; i < m; i++) { sxy += (xs[i] - mx) * (ys[i] - my); sxx += Math.pow(xs[i] - mx, 2); syy += Math.pow(ys[i] - my, 2); }
      return { n: m, r: sxx && syy ? sxy / Math.sqrt(sxx * syy) : null };
    }
    var corr = [
      ["Q5 · Getting paid on time", pearson(function (r) { return scale(r.q5, 1, 5); })],
      ["Q6 · Pay vs other local work", pearson(function (r) { var o = payComparison(r.q6); return o ? PAY_OPTIONS.indexOf(o) + 1 : null; })],
      ["Q7 · Clarity of the LLO's instructions", pearson(function (r) { return scale(r.q7, 1, 5); })],
      ["Q8 · Satisfaction (CSAT)", pearson(function (r) { return scale(r.q8, 1, 5); })],
    ];
    // NPS and CSAT by the language the worker chose.
    var byLang = {};
    scored.forEach(function (r) {
      var l = text(r.preferred_language).toLowerCase() || "not chosen";
      var g = byLang[l] || (byLang[l] = { n: 0, p: 0, pa: 0, d: 0, cn: 0, csum: 0, sat: 0 });
      var a = scale(r.q1, 0, 10), c = scale(r.q8, 1, 5);
      g.n++; if (a >= 9) g.p++; else if (a >= 7) g.pa++; else g.d++;
      if (c !== null) { g.cn++; g.csum += c; if (c >= 4) g.sat++; }
    });
    var langs = Object.keys(byLang).sort().map(function (k) {
      var g = byLang[k];
      return { label: k, n: g.n, p: g.p, pa: g.pa, d: g.d, nps: Math.round(((g.p - g.d) / g.n) * 100), csat: { total: g.cn, mean: g.cn ? g.csum / g.cn : null, sat: g.sat } };
    });
    // Who leaves the open questions (Q2–Q4) blank, and how much they write.
    var blanks = {};
    ["promoter", "passive", "detractor"].forEach(function (k) { blanks[k] = { n: 0, blank: { q2: 0, q3: 0, q4: 0 }, words: { q2: 0, q3: 0, q4: 0 } }; });
    scored.forEach(function (r) {
      var g = blanks[bucket(scale(r.q1, 0, 10))];
      g.n++;
      ["q2", "q3", "q4"].forEach(function (q) {
        if (!answered(r[q])) { g.blank[q]++; return; }
        g.words[q] += english(r[q]).split(/\s+/).filter(Boolean).length;
      });
    });
    return {
      survey: s,
      internal: got.internal,
      workers: list.length,
      sessions: got.sessions,
      status: status,
      n: n, p: p, pa: pa, d: d, nps: nps, moe: moe,
      payEase: dist("q5", 1, 5),
      pay: pay,
      llo: dist("q7", 1, 5),
      csat: csat,
      cross: cross, crossN: crossN,
      languages: languages,
      reasons: words("q2"), valuable: words("q3"), improve: words("q4"),
      flags: flags,
      days: days, noDate: noDate, scores: scores, csatBy: csatBy, corr: corr, langs: langs, blanks: blanks,
      messaged: got.messaged, replied: got.replied, live: got.live,
      error: error,
      fromConnect: fromConnect,
      invited: s.invited || (fromConnect && fromConnect.invited) || null,
      invitedFrom: s.invited ? "config" : (fromConnect && fromConnect.invited) ? "connect" : null,
      rate: (s.invited || (fromConnect && fromConnect.invited)) ? n / (s.invited || fromConnect.invited) : null,
    };
  }
  var all = surveys.map(summarise);
  var cur = all[Math.min(selected, all.length - 1)];

  // ---- formatting ------------------------------------------------------------
  function signed(x) { return x === null ? "—" : (x > 0 ? "+" : "") + x; }
  function pct(x) { return x === null || x === undefined ? "—" : Math.round(x * 100) + "%"; }
  function one(x) { return x === null || x === undefined ? "—" : x.toFixed(1); }
  function countsLine(r) {
    // The score only beside counts that can carry it (minToReport answers).
    var c = r.p + " promoters, " + r.pa + " passives, " + r.d + " detractors of " + r.n;
    return r.n >= MIN_REPORT ? c + "; NPS " + signed(r.nps) : c;
  }
  // A mean (CSAT, Q5, Q7) needs minToReport answers to that question; below it
  // only the counts are shown (from minGroupSize).
  function hasScore(d) { return d.total >= MIN_REPORT && d.mean !== null; }
  function label(s) { return [s.program, s.round].filter(Boolean).join(" · ") || s.alias; }
  function scoreState(r) {
    if (r.n < MIN_GROUP) return "hidden";
    if (r.n < MIN_REPORT) return "counts";
    return "score";
  }
  function reading(r) {
    if (scoreState(r) !== "score" || !hasScore(r.csat)) return null;
    // Compare the CSAT people see (one decimal), so "4.0" is never read as low.
    var nh = r.nps >= NPS_HIGH, ch = Math.round(r.csat.mean * 10) / 10 >= CSAT_HIGH;
    if (nh && ch) return { tone: "green", head: "High NPS, high CSAT: healthy", act: "Keep going; quote promoters." };
    if (nh && !ch) return { tone: "amber", head: "High NPS, low CSAT: the income is valued but the day-to-day is painful", act: "Fix the experience (payments, the app, support) before workers find alternatives." };
    if (!nh && ch) return { tone: "amber", head: "Low NPS, high CSAT: the experience is fine but workers won't recommend it", act: "Read the reasons for the score (too little work, low pay, competing for slots); don't treat it as a product failure." };
    return { tone: "red", head: "Low NPS, low CSAT: a real problem", act: "Escalate to the PM and LLO within one week." };
  }

  var card = "bg-white rounded-lg shadow-sm p-5";
  var h2 = "text-base font-semibold text-gray-900 mb-3";
  var muted = "text-xs text-gray-500";
  var th = "px-3 py-2 text-left text-xs font-medium text-gray-500 uppercase tracking-wider";
  var td = "px-3 py-2 text-sm text-gray-900";
  var tones = { green: "bg-green-50 border-green-200 text-green-900", amber: "bg-amber-50 border-amber-200 text-amber-900", red: "bg-red-50 border-red-200 text-red-900" };

  function Bars(props) {
    var entries = props.entries, total = props.total;
    if (total < MIN_GROUP) {
      return <p className={muted}>{total} answers — fewer than {MIN_GROUP}, so not broken down.</p>;
    }
    return (
      <div className="space-y-1">
        {entries.map(function (e) {
          var w = total ? Math.round((e[1] / total) * 100) : 0;
          return (
            <div key={e[0]} className="flex items-center gap-2 text-sm">
              <div className="w-40 shrink-0 text-gray-700">{e[0]}</div>
              <div className="flex-1 bg-gray-100 rounded h-4"><div className="bg-indigo-500 h-4 rounded" style={{ width: w + "%" }}></div></div>
              <div className="w-20 text-right tabular-nums text-gray-700">{e[1]} ({w}%)</div>
            </div>
          );
        })}
      </div>
    );
  }
  function scaleEntries(dist, labels) {
    return Object.keys(dist.counts).map(function (k) { return [labels ? labels[k] : k, dist.counts[k]]; });
  }
  function Extra(props) {
    var d = props.d;
    var bits = [];
    if (d.skipped) bits.push(d.skipped + " skipped");
    if (d.unclear) bits.push(d.unclear + " unclear");
    return bits.length ? <p className={muted + " mt-1"}>{bits.join(", ")}</p> : null;
  }
  function shortDay(d) {
    var dt = new Date(d + "T00:00:00Z");
    return dt.toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });
  }
  function longDay(d) {
    var dt = new Date(d + "T00:00:00Z");
    return dt.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  }
  // Responses per day: one bar a day, no gaps skipped, hover for the count.
  function Timeline(props) {
    var r = props.r;
    var hoverState = React.useState(-1);
    var hover = hoverState[0], setHover = hoverState[1];
    var tableState = React.useState(false);
    var asTable = tableState[0], setAsTable = tableState[1];
    var days = r.days;
    var dated = days.reduce(function (u, d) { return u + d.n; }, 0);
    if (r.n < MIN_GROUP) return <p className={muted}>{r.n} responses — fewer than {MIN_GROUP}, so not shown by day.</p>;
    if (!days.length) return <p className={muted}>None of the responses has a date the report can read.</p>;
    var max = Math.max.apply(null, days.map(function (d) { return d.n; }));
    var peak = days.filter(function (d) { return d.n === max; })[0];
    var sorted = days.map(function (d) { return d.n; }).sort(function (a, b) { return b - a; });
    var busiest3 = sorted.slice(0, 3).reduce(function (u, v) { return u + v; }, 0);
    var h = hover >= 0 ? days[hover] : null;
    return (
      <div>
        <p className="text-sm text-gray-800 mb-1">
          <span className="font-medium">{shortDay(days[0].day)} – {longDay(days[days.length - 1].day)}</span> ({days.length} {days.length === 1 ? "day" : "days"}).
          {" "}Busiest day: <span className="font-medium">{longDay(peak.day)}</span>, {peak.n} responses ({pct(peak.n / dated)}).
          {days.length > 3 ? " The 3 busiest days hold " + pct(busiest3 / dated) + " of responses." : ""}
        </p>
        <div className="flex items-center justify-between">
          <div className={muted + " h-4"}>{h ? longDay(h.day) + ": " + h.n + (h.n === 1 ? " response" : " responses") : "Hover a bar for its count."}</div>
          <button type="button" onClick={function () { setAsTable(!asTable); }} className="text-xs text-indigo-700 hover:underline">{asTable ? "Show chart" : "Show as table"}</button>
        </div>
        {asTable ? (
          <div className="max-h-64 overflow-y-auto mt-2">
            <table className="min-w-full">
              <thead><tr><th className={th}>Day</th><th className={th + " text-right"}>Responses</th><th className={th + " text-right"}>Share</th></tr></thead>
              <tbody className="divide-y divide-gray-100">
                {days.map(function (d) { return <tr key={d.day}><td className={td}>{longDay(d.day)}</td><td className={td + " text-right tabular-nums"}>{d.n}</td><td className={td + " text-right tabular-nums"}>{pct(d.n / dated)}</td></tr>; })}
              </tbody>
            </table>
          </div>
        ) : (
          <div className="mt-2">
            <div className="flex">
              <div className="w-8 shrink-0 flex flex-col justify-between text-right pr-1 text-[10px] text-gray-400 tabular-nums" style={{ height: 160 }}><span>{max}</span><span>0</span></div>
              <div className="flex-1 flex items-end border-b border-gray-300" style={{ height: 160, gap: 2 }} onMouseLeave={function () { setHover(-1); }}>
                {days.map(function (d, i) {
                  return (
                    <div key={d.day} className="flex-1 h-full flex items-end cursor-default" onMouseEnter={function () { setHover(i); }} title={longDay(d.day) + ": " + d.n}>
                      <div className={"w-full " + (hover === i ? "bg-indigo-700" : "bg-indigo-500")} style={{ height: d.n ? Math.max(2, Math.round((d.n / max) * 100)) + "%" : 0, borderRadius: "4px 4px 0 0" }}></div>
                    </div>
                  );
                })}
              </div>
            </div>
            <div className="flex justify-between pl-8 mt-1 text-[10px] text-gray-400">
              <span>{shortDay(days[0].day)}</span>
              {days.length > 2 ? <span>{shortDay(days[Math.floor((days.length - 1) / 2)].day)}</span> : null}
              {days.length > 1 ? <span>{shortDay(days[days.length - 1].day)}</span> : null}
            </div>
          </div>
        )}
        <p className={muted + " mt-2"}>Each worker's kept response, by the day it started{r.live ? " (the bot's saved start time)" : " (the chat's first message)"}, in UTC.{r.noDate ? " " + r.noDate + " without a readable date are left out of the chart." : ""}</p>
      </div>
    );
  }
  // A group's NPS cell: the score from minToReport answers, counts below it.
  function npsCell(g) {
    if (g.n < MIN_GROUP) return "fewer than " + MIN_GROUP;
    var c = g.p + " / " + g.pa + " / " + g.d;
    return g.n >= MIN_REPORT ? signed(g.nps) + " (" + c + ")" : c + " (not scored)";
  }
  function csatCell(c) {
    if (c.total < MIN_GROUP) return c.total ? "fewer than " + MIN_GROUP : "—";
    return (c.total >= MIN_REPORT ? one(c.mean) + " · " : "") + c.sat + " of " + c.total + " satisfied";
  }
  function Words(props) {
    var items = props.items;
    var filterState = React.useState("all");
    var f = filterState[0], setF = filterState[1];
    var counts = { promoter: 0, passive: 0, detractor: 0 };
    items.forEach(function (i) { if (counts[i.cat] !== undefined) counts[i.cat]++; });
    var shown = items.filter(function (i) { return f === "all" || i.cat === f; });
    return (
      <div className={card}>
        <div className="flex items-baseline justify-between mb-2">
          <h3 className="text-sm font-semibold text-gray-900">{props.title} <span className={muted}>({items.length})</span></h3>
          <div className="flex gap-1 text-xs">
            {["all", "promoter", "passive", "detractor"].map(function (k) {
              var ok = k === "all" || counts[k] >= MIN_GROUP;
              return (
                <button key={k} disabled={!ok} onClick={function () { setF(k); }}
                  className={"px-2 py-0.5 rounded border " + (f === k ? "bg-indigo-600 text-white border-indigo-600" : ok ? "bg-white text-gray-700 border-gray-300" : "bg-gray-50 text-gray-300 border-gray-200 cursor-not-allowed")}
                  title={ok ? "" : "Fewer than " + MIN_GROUP + " answers in this group"}>
                  {k === "all" ? "All" : k + "s"}
                </button>
              );
            })}
          </div>
        </div>
        {shown.length === 0 ? <p className={muted}>No answers yet.</p> : (
          <ul className="space-y-1 max-h-72 overflow-y-auto">
            {shown.map(function (i, idx) {
              return (
                <li key={idx} className="text-sm text-gray-800 border-l-2 border-gray-200 pl-2">
                  {i.text}
                  {i.original !== i.text ? <div className={muted}>{i.original.replace(/\s*\[EN:[\s\S]*\]\s*$/i, "")}</div> : null}
                </li>
              );
            })}
          </ul>
        )}
      </div>
    );
  }

  var st = scoreState(cur);
  var read = reading(cur);
  var s = cur.survey;

  var files = filesRead();
  var liveRead = files.filter(function (f) { return f.name === LIVE_FILE; })[0];
  files = files.filter(function (f) { return f.name !== LIVE_FILE; });
  var liveOnly = !!liveRead && !files.length;
  return (
    <div className="space-y-5">
      <div className={card}>
        <div className="flex flex-wrap items-center gap-2">
          {liveOnly ? null : (
          <button type="button" onClick={openUpload} className="inline-flex items-center gap-1 rounded bg-indigo-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-indigo-700">
            Upload CSV
          </button>
          )}
          <button type="button" onClick={sync} disabled={note === "syncing"} className="inline-flex items-center gap-1 rounded border border-indigo-300 bg-white px-3 py-1.5 text-sm font-medium text-indigo-700 hover:bg-indigo-50 disabled:opacity-50">
            {note === "syncing" ? "Syncing…" : "Sync"}
          </button>
          {liveOnly ? null : (
          <button type="button" onClick={function () { setShowSteps(!showSteps); }} aria-expanded={showSteps} aria-label="How to upload a CSV" title="How to upload a CSV" className={"inline-flex h-7 w-7 items-center justify-center rounded-full border text-sm font-semibold italic " + (showSteps ? "border-indigo-600 bg-indigo-600 text-white" : "border-indigo-300 bg-white text-indigo-700 hover:bg-indigo-50")}>
            i
          </button>
          )}
          {liveOnly
            ? <span className="text-xs text-gray-500">Answers are read live from Open Chat Studio: no export or upload needed.</span>
            : <span className="text-xs text-gray-500">Upload the bot's export to the Drive folder, then Sync to read the latest file.</span>}
        </div>
        {showSteps && !liveOnly ? (
          <div className="mt-3 rounded border border-indigo-200 bg-indigo-50 p-3 text-sm text-indigo-950">
            <div className="font-semibold mb-1">How to upload the survey answers</div>
            <ol className="list-decimal pl-5 space-y-1">
              <li>In Open Chat Studio, open <span className="font-medium">Chatbots → {BOT} → Sessions</span> and click <span className="font-medium">Export</span>. This downloads a CSV of the bot's chats.</li>
              <li>Click <span className="font-medium">Upload CSV</span> above. The Drive folder opens in a new tab (or its link is copied: paste it into a new tab).</li>
              <li>In Drive, click <span className="font-medium">+ New → File upload</span> and choose the CSV. Upload it as it is: any file name, no edits to the columns.</li>
              <li>Come back here and click <span className="font-medium">Sync</span>. Within a minute the new file shows in the list below the buttons.</li>
            </ol>
            <div className="mt-2 text-xs text-indigo-800">
              Older exports can stay in the folder: the same chat in two exports is counted once, from the newest. The Participants export also works, but it keeps only each worker's latest answers. You need edit access to the folder to upload.
            </div>
          </div>
        ) : null}
        {note === "copied" || note === "show" ? (
          <div className="mt-2 rounded border border-indigo-200 bg-indigo-50 p-2 text-xs text-indigo-900">
            {note === "copied" ? "Drive folder link copied. Paste it into a new browser tab to upload: " : "Open this Drive folder in a new browser tab to upload: "}
            <span className="font-mono break-all select-all">{UPLOAD_URL}</span>
          </div>
        ) : null}
        {note === "nourl" ? <div className="mt-2 text-xs text-amber-800">No upload folder is set (config.uploadFolderUrl).</div> : null}
        {note === "syncfailed" ? <div className="mt-2 text-xs text-amber-800">Couldn't reload from here: reload the browser page to sync.</div> : null}
        <div className="mt-2 text-xs text-gray-500">
          {liveRead
            ? <div>Read live from Open Chat Studio{liveRead.modified ? " at " + liveRead.modified.slice(0, 16).replace("T", " ") + " UTC" : ""}. Labs keeps a read for up to an hour, so the newest answers can take that long to show. Open Chat Studio keeps only each worker's latest answers.</div>
            : null}
          {files.length
            ? <span>Reading {files.length === 1 ? "1 file" : files.length + " files"}: {files.map(function (f) { return f.name + (f.modified ? " (uploaded " + f.modified.slice(0, 16).replace("T", " ") + " UTC)" : ""); }).join("; ")}. A new upload shows within a minute of Sync.</span>
            : liveRead ? null : <span>No export read yet: upload one, then Sync.</span>}
        </div>
      </div>

      <div className={card}>
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h1 className="text-lg font-semibold text-gray-900">FLW NPS &amp; Feedback Survey</h1>
            <p className={muted}>Answers saved by the survey bot in Open Chat Studio. One response per worker per round. Individual answers are shown without names.</p>
          </div>
          {all.length > 1 ? (
            <select className="border border-gray-300 rounded px-2 py-1 text-sm" value={selected} onChange={function (e) { setSelected(parseInt(e.target.value, 10)); }}>
              {all.map(function (r, i) { return <option key={i} value={i}>{label(r.survey)}</option>; })}
            </select>
          ) : <div className="text-sm font-medium text-gray-700">{label(s)}</div>}
        </div>
        {s.paymentStatus ? <p className="text-xs text-gray-600 mt-2">Payment status at the time of the survey: {s.paymentStatus}</p> : null}
        <div className={"mt-3 rounded border p-3 text-sm " + (cur.invited && !cur.error ? "bg-indigo-50 border-indigo-200 text-indigo-900" : "bg-amber-50 border-amber-200 text-amber-900")}>
          {cur.error
            ? <span><span className="font-semibold">Response rate not known</span>: this survey's answers couldn't be read (see below).</span>
            : cur.invited
            ? <span><span className="font-semibold">Response rate {pct(cur.rate)}</span>: {cur.n} of {cur.invited} invited workers answered.</span>
            : <span><span className="font-semibold">Response rate not known yet</span>: {cur.n} workers answered, but the number invited isn't known: Connect's delivery or worker data didn't load, and surveys[].invited isn't set.</span>}
          {cur.invitedFrom === "connect" ? (
            <div className="text-xs opacity-75 mt-1">
              Invited, from Connect: workers who delivered on {MIN_DAYS}+ separate days across the program's {cur.fromConnect.nOpps} opportunities{cur.fromConnect.phoneKnown ? " and have a phone number" : ""}, not suspended.
              {" "}Left out: {cur.fromConnect.fewDays} delivered on fewer than {MIN_DAYS} days, {cur.fromConnect.neverDelivered} enrolled but never delivered, {cur.fromConnect.suspended} suspended{cur.fromConnect.phoneKnown ? ", " + cur.fromConnect.noPhone + " without a phone number" : ""}.
              {" "}Counted from Connect today, not as of the survey date.
            </div>
          ) : cur.invitedFrom === "config" ? <div className="text-xs opacity-75 mt-1">Invited: entered for this round (surveys[].invited).</div> : null}
          {cur.messaged ? <div className="text-xs opacity-75 mt-1">The bot messaged {cur.messaged} {cur.messaged === 1 ? "person" : "people"} in this round's export; {cur.replied} replied at least once.</div> : null}
          {cur.internal ? <div className="text-xs opacity-75 mt-1">{cur.internal} internal {cur.internal === 1 ? "account" : "accounts"} (dimagi.com, or listed in excludeParticipants) left out of every figure.</div> : null}
        </div>
      </div>

      {cur.error ? (
        <div className="bg-red-50 border border-red-200 rounded-lg p-5 text-sm text-red-900">
          <div className="font-semibold">Couldn't read this survey's answers</div>
          <div className="mt-1">{cur.error}</div>
          <div className="text-xs opacity-75 mt-2">No figures are shown for it until the read works: zero responses would be wrong. Try Sync; if it keeps failing, check the pipeline's source.</div>
        </div>
      ) : null}
      {cur.error ? null : (<React.Fragment>
      <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
        <div className={card}>
          <div className={muted}>NPS</div>
          {st === "score" ? (
            <div>
              <div className="text-3xl font-semibold text-gray-900">{signed(cur.nps)}</div>
              <div className={muted}>±{cur.moe} points (95%)</div>
            </div>
          ) : st === "counts" ? (
            <div className="text-sm text-gray-700 mt-1">Not scored: {cur.n} responses, a score needs {MIN_REPORT}.</div>
          ) : (
            <div className="text-sm text-gray-700 mt-1">{cur.n} responses: fewer than {MIN_GROUP}.</div>
          )}
        </div>
        <div className={card}>
          <div className={muted}>Responses (Q1 answered)</div>
          <div className="text-3xl font-semibold text-gray-900">{cur.n}</div>
          <div className={muted}>{cur.messaged ? cur.replied + " of " + cur.messaged + " messaged workers replied · " + cur.sessions + " sessions" : cur.live ? cur.workers + " workers the bot has saved data for" : cur.workers + " workers started · " + cur.sessions + " sessions"}</div>
        </div>
        <div className={card}>
          <div className={muted}>Response rate</div>
          <div className="text-3xl font-semibold text-gray-900">{pct(cur.rate)}</div>
          <div className={muted}>{cur.invited ? cur.n + " of " + cur.invited + " invited" : "Number invited not known"}{s.excluded ? " · " + s.excluded + " excluded" + (s.exclusionNote ? " (" + s.exclusionNote + ")" : "") : ""}</div>
        </div>
        <div className={card}>
          <div className={muted}>CSAT (Q8, 1–5)</div>
          <div className="text-3xl font-semibold text-gray-900">{hasScore(cur.csat) ? one(cur.csat.mean) : "—"}</div>
          <div className={muted}>{cur.csat.total >= MIN_GROUP ? (cur.csat.counts[4] + cur.csat.counts[5]) + " of " + cur.csat.total + " satisfied (4–5)" + (hasScore(cur.csat) ? "" : "; a score needs " + MIN_REPORT) : cur.csat.total + " answers"}</div>
        </div>
      </div>

      <div className={card}>
        <h2 className={h2}>When responses came in</h2>
        <Timeline r={cur} />
      </div>

      <div className={card}>
        <h2 className={h2}>Q1 · How likely to recommend Connect (0–10)</h2>
        {cur.n >= MIN_GROUP ? (
          <div>
            <p className="text-sm text-gray-800 mb-3 font-medium">{countsLine(cur)}{st === "score" ? "" : " (not a reportable score below " + MIN_REPORT + ")"}</p>
            <Bars total={cur.n} entries={[["Promoters (9–10)", cur.p], ["Passives (7–8)", cur.pa], ["Detractors (0–6)", cur.d]]} />
            <table className="min-w-full mt-4">
              <thead><tr><th className={th}>Group</th><th className={th + " text-right"}>Count</th><th className={th + " text-right"}>%</th></tr></thead>
              <tbody className="divide-y divide-gray-100">
                {[["Promoters (9–10)", cur.p], ["Passives (7–8)", cur.pa], ["Detractors (0–6)", cur.d]].map(function (e) {
                  return <tr key={e[0]}><td className={td}>{e[0]}</td><td className={td + " text-right tabular-nums"}>{e[1]}</td><td className={td + " text-right tabular-nums"}>{(e[1] / cur.n * 100).toFixed(1)}%</td></tr>;
                })}
              </tbody>
            </table>
            <h3 className="text-sm font-semibold text-gray-900 mt-4 mb-1">Full score distribution</h3>
            <div className="overflow-x-auto">
              <table className="min-w-full border border-gray-200">
                <tbody>
                  <tr className="bg-gray-50"><th className={th}>Score</th>{cur.scores.map(function (c, i) { return <th key={i} className={th + " text-right"}>{i}</th>; })}</tr>
                  <tr className="border-t border-gray-200"><td className={td + " font-medium"}>Count</td>{cur.scores.map(function (c, i) { return <td key={i} className={td + " text-right tabular-nums"}>{c}</td>; })}</tr>
                  <tr className="border-t border-gray-200"><td className={td + " font-medium"}>%</td>{cur.scores.map(function (c, i) { return <td key={i} className={td + " text-right tabular-nums text-gray-600"}>{Math.round(c / cur.n * 100)}%</td>; })}</tr>
                </tbody>
              </table>
            </div>
          </div>
        ) : <p className={muted}>{cur.n} responses so far — fewer than {MIN_GROUP}, so nothing is broken down yet.</p>}
        {read ? (
          <div className={"mt-4 border rounded p-3 text-sm " + tones[read.tone]}>
            <div className="font-medium">{read.head}</div>
            <div>{read.act}</div>
            <div className="text-xs opacity-75 mt-1">"High" means NPS at least {signed(NPS_HIGH)} and CSAT at least {CSAT_HIGH} (config npsHighAt / csatHighAt).</div>
          </div>
        ) : null}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className={card}>
          <h2 className={h2}>Q5 · Getting paid on time (1 very difficult – 5 very easy)</h2>
          <Bars total={cur.payEase.total} entries={scaleEntries(cur.payEase)} />
          {hasScore(cur.payEase) ? <p className={muted + " mt-1"}>Mean {one(cur.payEase.mean)}</p> : null}
          <Extra d={cur.payEase} />
        </div>
        <div className={card}>
          <h2 className={h2}>Q6 · Pay per visit vs other local paid work</h2>
          <Bars total={cur.pay.total} entries={PAY_OPTIONS.map(function (o) { return [o, cur.pay.counts[o]]; })} />
          <Extra d={cur.pay} />
        </div>
        <div className={card}>
          <h2 className={h2}>Q7 · Clarity of the LLO's instructions (1 very unclear – 5 very clear)</h2>
          <Bars total={cur.llo.total} entries={scaleEntries(cur.llo)} />
          {hasScore(cur.llo) ? <p className={muted + " mt-1"}>Mean {one(cur.llo.mean)}</p> : null}
          <Extra d={cur.llo} />
        </div>
        <div className={card}>
          <h2 className={h2}>Q8 · Satisfaction with Connect (CSAT, 1–5)</h2>
          <Bars total={cur.csat.total} entries={scaleEntries(cur.csat)} />
          <Extra d={cur.csat} />
        </div>
      </div>

      <div className={card}>
        <h2 className={h2}>NPS and CSAT together</h2>
        {cur.crossN >= MIN_GROUP ? (
          <div>
            <table className="min-w-full">
              <thead><tr><th className={th}></th><th className={th + " text-right"}>CSAT 4–5</th><th className={th + " text-right"}>CSAT 1–3</th></tr></thead>
              <tbody className="divide-y divide-gray-100">
                {["promoter", "passive", "detractor"].map(function (k) {
                  return <tr key={k}><td className={td + " capitalize"}>{k}s</td><td className={td + " text-right tabular-nums"}>{cur.cross[k].hi}</td><td className={td + " text-right tabular-nums"}>{cur.cross[k].lo}</td></tr>;
                })}
              </tbody>
            </table>
            <p className={muted + " mt-2"}>If promoters are nearly all satisfied and detractors nearly all not, NPS and CSAT are moving together: after two rounds, consider dropping CSAT.</p>
            <h3 className="text-sm font-semibold text-gray-900 mt-4 mb-1">Mean CSAT by NPS group</h3>
            <table className="min-w-full">
              <thead><tr><th className={th}>NPS group</th><th className={th + " text-right"}>Mean CSAT</th><th className={th + " text-right"}>Satisfied (4–5)</th><th className={th + " text-right"}>n</th></tr></thead>
              <tbody className="divide-y divide-gray-100">
                {[["promoter", "Promoters (9–10)"], ["passive", "Passives (7–8)"], ["detractor", "Detractors (0–6)"]].map(function (e) {
                  var g = cur.csatBy[e[0]];
                  var shown = g.n >= MIN_GROUP;
                  return (
                    <tr key={e[0]}>
                      <td className={td}>{e[1]}</td>
                      <td className={td + " text-right tabular-nums"}>{g.n >= MIN_REPORT ? (g.sum / g.n).toFixed(2) : "—"}</td>
                      <td className={td + " text-right tabular-nums"}>{shown ? g.sat + " (" + pct(g.sat / g.n) + ")" : "—"}</td>
                      <td className={td + " text-right tabular-nums"}>{shown ? g.n : "fewer than " + MIN_GROUP}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <p className={muted + " mt-1"}>A mean needs {MIN_REPORT} answers in the group; below that only the counts are shown, and no group under {MIN_GROUP}.</p>
          </div>
        ) : <p className={muted}>{cur.crossN} workers answered both — fewer than {MIN_GROUP}.</p>}
      </div>

      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        <Words title="Q2 · Main reason for the score" items={cur.reasons} />
        <Words title="Q3 · Most valuable about Connect" items={cur.valuable} />
        <Words title="Q4 · One thing to improve" items={cur.improve} />
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className={card}>
          <h2 className={h2}>What moves with the NPS score</h2>
          <table className="min-w-full">
            <thead><tr><th className={th}>Question</th><th className={th + " text-right"}>n</th><th className={th + " text-right"}>Correlation with Q1 (r)</th></tr></thead>
            <tbody className="divide-y divide-gray-100">
              {cur.corr.map(function (e) {
                var c = e[1];
                return <tr key={e[0]}><td className={td}>{e[0]}</td><td className={td + " text-right tabular-nums"}>{c.n}</td><td className={td + " text-right tabular-nums"}>{c.n >= MIN_REPORT && c.r !== null ? (c.r > 0 ? "+" : "") + c.r.toFixed(2) : "—"}</td></tr>;
              })}
            </tbody>
          </table>
          <p className={muted + " mt-2"}>Pearson r between the answer and the 0–10 score, for workers who gave both (Q6 read as 1 much lower – 5 much higher). Near 0 means no link; around ±0.3 or more is worth a look. Shown from {MIN_REPORT} answers. Most scores sit at 9–10, which keeps r small.</p>
        </div>
        <div className={card}>
          <h2 className={h2}>By language</h2>
          <table className="min-w-full">
            <thead><tr><th className={th}>Language</th><th className={th + " text-right"}>n</th><th className={th}>NPS (P / Pa / D)</th><th className={th}>CSAT</th></tr></thead>
            <tbody className="divide-y divide-gray-100">
              {cur.langs.map(function (g) {
                return <tr key={g.label}><td className={td + " capitalize"}>{g.label}</td><td className={td + " text-right tabular-nums"}>{g.n >= MIN_GROUP ? g.n : "—"}</td><td className={td}>{npsCell(g)}</td><td className={td}>{g.n >= MIN_GROUP ? csatCell(g.csat) : "—"}</td></tr>;
              })}
            </tbody>
          </table>
          <p className={muted + " mt-2"}>Workers who answered Q1, by the language they chose with the bot.</p>
        </div>
      </div>

      <div className={card}>
        <h2 className={h2}>Who leaves the open questions blank</h2>
        <table className="min-w-full">
          <thead>
            <tr>
              <th className={th}>NPS group</th><th className={th + " text-right"}>n</th><th className={th + " text-right"}>Blank (Q2–Q4)</th>
              <th className={th + " text-right"}>Q2 blank</th><th className={th + " text-right"}>Q3 blank</th><th className={th + " text-right"}>Q4 blank</th>
              <th className={th + " text-right"}>Words per answer (Q2 / Q3 / Q4)</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-gray-100">
            {[["promoter", "Promoters"], ["passive", "Passives"], ["detractor", "Detractors"]].map(function (e) {
              var g = cur.blanks[e[0]];
              if (g.n < MIN_GROUP) return <tr key={e[0]}><td className={td}>{e[1]}</td><td className={td + " text-right"} colSpan={6}>fewer than {MIN_GROUP}</td></tr>;
              var all3 = g.blank.q2 + g.blank.q3 + g.blank.q4;
              var avg = function (q) { var a = g.n - g.blank[q]; return a ? (g.words[q] / a).toFixed(1) : "—"; };
              return (
                <tr key={e[0]}>
                  <td className={td}>{e[1]}</td>
                  <td className={td + " text-right tabular-nums"}>{g.n}</td>
                  <td className={td + " text-right tabular-nums"}>{(all3 / (3 * g.n) * 100).toFixed(1)}%</td>
                  <td className={td + " text-right tabular-nums"}>{pct(g.blank.q2 / g.n)}</td>
                  <td className={td + " text-right tabular-nums"}>{pct(g.blank.q3 / g.n)}</td>
                  <td className={td + " text-right tabular-nums"}>{pct(g.blank.q4 / g.n)}</td>
                  <td className={td + " text-right tabular-nums"}>{avg("q2")} / {avg("q3")} / {avg("q4")}</td>
                </tr>
              );
            })}
          </tbody>
        </table>
        <p className={muted + " mt-2"}>Blank means empty or skipped. Words are counted in the English text (the bot's translation where there is one). If one group skips more, the quotes above under-represent it.</p>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className={card}>
          <h2 className={h2}>Where workers are <span className={muted}>({cur.workers})</span></h2>
          {cur.workers < MIN_GROUP ? <p className={muted}>{cur.workers} workers — fewer than {MIN_GROUP}, so not broken down.</p> : (<React.Fragment>
          <table className="min-w-full">
            <tbody className="divide-y divide-gray-100">
              {[["Completed", cur.status.interview_complete], ["Stopped early", cur.status.interview_partial], ["In progress", cur.status.interview_ongoing], ["Said LATER", cur.status.interview_later], [cur.messaged ? "Not started (messaged, no answers saved)" : "Not started", cur.status.none]].map(function (e) {
                return <tr key={e[0]}><td className={td}>{e[0]}</td><td className={td + " text-right tabular-nums"}>{e[1]}</td></tr>;
              })}
            </tbody>
          </table>
          <p className={muted + " mt-2"}>Language: {Object.keys(cur.languages).map(function (k) { return k + " " + cur.languages[k]; }).join(", ") || "—"}</p>
          </React.Fragment>)}
        </div>
        <div className={card}>
          <h2 className={h2}>Serious issues raised <span className={muted}>({cur.flags.length})</span></h2>
          {cur.flags.length === 0 ? <p className={muted}>None flagged by the bot.</p> : (
            <ul className="space-y-1">
              {cur.flags.map(function (f, i) { return <li key={i} className="text-sm text-red-800">{f}</li>; })}
            </ul>
          )}
          <p className={muted + " mt-2"}>Raise each with the PM within 5 working days, without the worker's identity unless they agree.</p>
        </div>
      </div>
      </React.Fragment>)}

      {all.length > 1 ? (
        <div className={card}>
          <h2 className={h2}>Comparison across programs and rounds</h2>
          <table className="min-w-full">
            <thead>
              <tr>
                <th className={th}>Survey</th><th className={th + " text-right"}>Responses</th><th className={th + " text-right"}>Response rate</th>
                <th className={th}>NPS (counts)</th><th className={th + " text-right"}>CSAT</th><th className={th}>Payment status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-gray-100">
              {all.map(function (r, i) {
                var state = scoreState(r);
                return (
                  <tr key={i}>
                    <td className={td}>{label(r.survey)}</td>
                    <td className={td + " text-right tabular-nums"}>{r.n}</td>
                    <td className={td + " text-right tabular-nums"}>{pct(r.rate)}</td>
                    <td className={td}>{r.error ? "couldn't read" : state === "hidden" ? "fewer than " + MIN_GROUP : state === "counts" ? countsLine(r) + " (not scored)" : countsLine(r) + " ±" + r.moe}</td>
                    <td className={td + " text-right tabular-nums"}>{!r.error && hasScore(r.csat) ? one(r.csat.mean) : "—"}</td>
                    <td className={td}>{r.survey.paymentStatus || "—"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {(function () {
            var notes = [];
            var rates = all.filter(function (r) { return r.rate !== null; }).map(function (r) { return r.rate; });
            if (rates.length > 1 && Math.max.apply(null, rates) - Math.min.apply(null, rates) > 0.15) notes.push("Response rates differ by more than 15 points: compare with care.");
            if (all.some(function (r) { return r.n < MIN_RANK; })) notes.push("Some surveys have fewer than " + MIN_RANK + " responses: report counts and the workers' words, don't rank programs.");
            if (all.some(function (r) { return !r.invited; })) notes.push("Some surveys have no invited count, so their response rates can't be compared.");
            return notes.length ? <ul className="mt-3 list-disc pl-5 text-xs text-amber-800 space-y-0.5">{notes.map(function (n, i) { return <li key={i}>{n}</li>; })}</ul> : null;
          })()}
        </div>
      ) : null}
    </div>
  );
}
"""

TEMPLATE = {
    "key": "flw_nps_survey",
    "name": "FLW NPS & Feedback Survey",
    "description": (
        "Results of the Connect FLW feedback survey bots (Open Chat Studio): NPS with counts, CSAT, "
        "response rate, the program questions and the workers' own words, per program and round."
    ),
    "icon": "fa-face-smile",
    "color": "indigo",
    "supports_saved_runs": False,
    "definition": DEFINITION,
    "render_code": RENDER_CODE,
    "pipeline_schemas": PIPELINE_SCHEMAS,
}
