# ==================================================================================================
# HAUSA STRINGS NEED NATIVE-SPEAKER REVIEW.
#
# The Hausa (ha) column below is a careful first draft, not a reviewed translation. Lily Olson's
# team has been asked who writes the Hausa for Aiki; until a native speaker (ideally from Kano,
# where the first workers are) has read every line, treat it as provisional. Choices a reviewer
# should check:
#   * "you" is the polite plural (ku / kun / kuna / -ku), so no line assumes the worker's gender;
#     commands use the plain imperative (Fara, Duba, Koma), which is the same for everyone.
#   * Proper nouns, numbers, money ("NGN 1,500") and product names (Connect, Aiki) stay as they
#     are; a number follows the noun ("ziyara 3"), and nouns stay singular after a number.
#   * Words chosen where several are possible: ziyara (visit), iyali (family), darasi (lesson),
#     jarrabawa (test), takardar shaida (certificate), ƙungiya (organisation), mai kula da ku
#     (supervisor), an amince (approved), ana jiran dubawa (waiting for review).
# Missing or empty Hausa falls back to the English line, so a line can be left blank until it has
# a good translation. Edit this file, then regenerate the browser's copy:
#     python -m connect_labs.connect_web.aiki_strings > connect_labs/static/connect_web/aiki/strings.json
# (tests/test_aiki_strings.py fails while the two differ).
# ==================================================================================================
"""Aiki's own interface words, in English and Hausa (the Aiki surface only; connect-default is the
Android app's English and is never translated here, and an app's questions keep the app's own
languages).

``STRINGS`` is the single source: one row per key, English first, Hausa beside it, so a reviewer
reads them side by side. Placeholders are ``{name}``; a value may carry the small markup the page
already used (``<b>``), and the values put into it are always escaped. A count picks ``<key>.one``
(English only, for 1) else ``<key>.other``; Hausa needs only ``.other`` (a noun after a number does
not change).

The pages read it through ``templatetags/aiki_tags.py`` (``{% ak "key" name=value %}``,
``{% akn "key" count %}``); the browser through ``static/connect_web/aiki/strings.json`` (generated
from this file, see the banner) and ``strings.ts``. Which language a request gets: `language_for`.
"""

from __future__ import annotations

import json
from datetime import date

from django.utils.html import conditional_escape
from django.utils.safestring import SafeString, mark_safe

DEFAULT = "en"
#: Each language, named in its own words (the switch shows the other one).
LANGUAGES = {"en": "English", "ha": "Hausa"}
PARAM = "lang"
SESSION_KEY = "connect_web_aiki_lang"

# fmt: off
STRINGS: list[tuple[str, str, str]] = [
    # key, English, Hausa
    # -- The shell: navigation, status, greetings ----------------------------------------------
    ("nav.today", "Today", "Yau"),
    ("nav.visits", "Visits", "Ziyarori"),
    ("nav.earnings", "Earnings", "Kuɗi"),
    ("nav.messages", "Messages", "Saƙonni"),
    ("top.updates", "Updates", "Sanarwa"),
    ("status.online", "Up to date", "An sabunta"),
    ("status.offline", "Offline: showing what was saved", "Babu intanet: ana nuna abin da aka ajiye"),
    ("status.refresh", "Refresh", "Sabunta"),
    ("greet.hello", "Hello", "Sannu"),
    ("greet.morning", "Good morning", "Barka da safiya"),
    ("greet.afternoon", "Good afternoon", "Barka da rana"),
    ("greet.evening", "Good evening", "Barka da yamma"),
    ("lang.switch", "Show Aiki in {language}", "Nuna Aiki da {language}"),
    ("action.try_again", "Try again", "Sake gwadawa"),
    ("action.cancel", "Cancel", "Soke"),
    ("action.close", "Close", "Rufe"),
    ("action.back", "Back", "Koma baya"),
    ("action.back_today", "Back to Today", "Koma Yau"),
    ("action.go_today", "Go to Today", "Je zuwa Yau"),
    # -- Today ----------------------------------------------------------------------------------
    ("job.label", "Job", "Aiki"),
    ("job.change", "Change", "Canza"),
    ("job.visits_of", "{done} of {total} visits", "ziyara {done} cikin {total}"),
    ("job.active", "active {when}", "an yi aiki {when}"),
    ("job.per_day", "up to {n} per day", "har zuwa {n} a rana"),
    ("job.days_left", "days left", "kwanakin da suka rage"),
    ("job.ends", "ends {date}", "zai ƙare {date}"),
    ("job.visits", "visits", "ziyarori"),
    ("home.more_work", "More work for you", "Ƙarin aiki a gare ku"),
    ("home.also", "Also for you", "Har ila yau a gare ku"),
    ("home.no_work", "No work yet", "Babu aiki tukuna"),
    ("home.no_work_text", "When an organisation offers you a job, it will appear here.",
     "Idan wata ƙungiya ta ba ku aiki, zai bayyana a nan."),
    ("home.finished", "Finished jobs ({n})", "Ayyukan da suka ƙare ({n})"),
    ("home.completed", "Completed", "An kammala"),
    ("home.ended", "Ended", "Ya ƙare"),
    ("help.title", "Ask for help", "Nemi taimako"),
    ("help.sub", "Message your supervisor or the assistant", "Aika saƙo ga mai kula da ku ko mataimaki"),
    ("hero.ring_today", "{done} of {total} visits today", "ziyara {done} cikin {total} yau"),
    ("hero.ring_done", "{done} of {total} visits done", "an yi ziyara {done} cikin {total}"),
    ("hero.of", "of {total}", "cikin {total}"),
    ("hero.done.one", "<b>{n} visit</b> done", ""),
    ("hero.done.other", "<b>{n} visits</b> done", "An yi <b>ziyara {n}</b>"),
    ("hero.limit_reached", "You have reached today’s limit", "Kun kai iyakar yau"),
    ("hero.up_to", "Up to {n} a day", "Har zuwa {n} a rana"),
    ("hero.job_total", "<b>{done}</b> of {total} visits for this job", "<b>{done}</b> cikin ziyara {total} na wannan aiki"),
    ("hero.days_left.one", "{n} day left", ""),
    ("hero.days_left.other", "{n} days left", "Saura kwana {n}"),
    ("hero.bar", "Visits for this job", "Ziyarorin wannan aiki"),
    ("hero.ended", "This job has ended. New visits will not be paid.",
     "Wannan aiki ya ƙare. Ba za a biya sabbin ziyarori ba."),
    ("hero.max", "You have done every visit this job pays for. New visits will not be paid.",
     "Kun yi duk ziyarorin da wannan aiki ke biya. Ba za a biya sabbin ziyarori ba."),
    ("hero.daily", "Today’s limit is reached. More visits today may not be paid.",
     "An kai iyakar yau. Wataƙila ba za a biya ƙarin ziyarori yau ba."),
    ("hero.suspended", "You are suspended in this job. Ask your supervisor.",
     "An dakatar da ku a wannan aiki. Ku tambayi mai kula da ku."),
    ("hero.start", "Start a visit", "Fara ziyara"),
    ("next.title", "Next visits", "Ziyarori na gaba"),
    ("next.all", "All {n} families", "Duk iyalai {n}"),
    ("next.last", "Last visit {when}", "Ziyarar ƙarshe {when}"),
    ("next.waiting", "{n} waiting for review", "{n} na jiran dubawa"),
    ("next.next_visit", "next visit", "ziyara ta gaba"),
    ("next.start_for", "Start visit {n} for {name}", "Fara ziyara ta {n} ga {name}"),
    ("next.start", "Start visit {n}", "Fara ziyara ta {n}"),
    ("next.none", "No families yet", "Babu iyali tukuna"),
    ("next.none_text", "Register your first family. They will appear here with their next visit.",
     "Yi rajistar iyali na farko. Zai bayyana a nan tare da ziyararsa ta gaba."),
    ("next.register", "Register a family", "Yi rajistar iyali"),
    ("fix.title.one", "{n} visit needs fixing", ""),
    ("fix.title.other", "{n} visits need fixing", "Ziyara {n} na buƙatar gyara"),
    ("fix.see_all", "See all visits", "Duba duk ziyarori"),
    ("pay.title", "Your pay", "Biyan kuɗinku"),
    ("pay.statement", "Statement", "Cikakken bayani"),
    ("pay.earned", "Earned so far", "Abin da kuka samu zuwa yanzu"),
    ("pay.split", "{paid} paid of {earned} earned", "An biya {paid} cikin {earned} da aka samu"),
    ("pay.paid", "Paid to you", "An biya ku"),
    ("pay.not_paid", "Not paid yet", "Ba a biya ba tukuna"),
    ("offer.new", "New job offer", "Sabon tayin aiki"),
    ("offer.earn_up_to", "Earn up to <b>{amount}</b>", "Ku samu har zuwa <b>{amount}</b>"),
    ("step.visits_learn", "{n} visits · learn first, then start", "Ziyara {n} · ku fara koyo, sannan ku fara aiki"),
    ("step.see_offer", "See the offer", "Duba tayin"),
    ("step.keep_learning", "Keep learning", "Ci gaba da koyo"),
    ("step.lesson_next", "Lesson {n} next", "Darasi na {n} ne na gaba"),
    ("step.test_next", "Test next", "Jarrabawa ce ta gaba"),
    ("step.bar", "Lessons done", "Darussan da aka gama"),
    ("step.continue", "Continue learning", "Ci gaba da koyo"),
    ("step.see_lessons", "See your lessons", "Duba darussanku"),
    ("work.continue", "Continue", "Ci gaba"),
    ("work.visits", "{n} visits", "ziyara {n}"),
    ("work.see_offer", "See offer", "Duba tayin"),
    ("nojob.visits", "No visits yet", "Babu ziyara tukuna"),
    ("nojob.earnings", "No earnings yet", "Babu kuɗin da aka samu tukuna"),
    ("nojob.visits_text", "Finish learning for a job and take it. Your visits will show here.",
     "Ku gama koyo don wani aiki, ku karɓe shi. Ziyarorinku za su bayyana a nan."),
    ("nojob.earnings_text", "Finish learning for a job and take it. Your earnings will show here.",
     "Ku gama koyo don wani aiki, ku karɓe shi. Kuɗin da kuka samu zai bayyana a nan."),
    # -- Visits ---------------------------------------------------------------------------------
    ("state.approved", "Approved", "An amince"),
    ("state.pending", "Waiting for review", "Ana jiran dubawa"),
    ("state.rejected", "Needs fixing", "Na buƙatar gyara"),
    ("state.over_limit", "Over the limit", "Ya wuce iyaka"),
    ("state.duplicate", "Duplicate", "An maimaita"),
    ("visits.new", "New visit", "Sabuwar ziyara"),
    ("visits.add_family", "Add family", "Ƙara iyali"),
    ("visits.families", "Families", "Iyalai"),
    ("visits.fam_meta", "Visit {n} next · last visit {when}", "Ziyara ta {n} ce ta gaba · ziyarar ƙarshe {when}"),
    ("visits.none_text", "Your visits will appear here after you send them, with whether they were approved.",
     "Ziyarorinku za su bayyana a nan bayan kun aika su, tare da ko an amince da su."),
    ("visit.numbered", "Visit {n}", "Ziyara ta {n}"),
    ("visit.next", "Visit {n} next", "Ziyara ta {n} ce ta gaba"),
    ("visit.default", "Visit", "Ziyara"),
    ("visit.unnamed", "Unnamed", "Babu suna"),
    # -- Dates ----------------------------------------------------------------------------------
    ("day.today", "today", "yau"),
    ("day.yesterday", "yesterday", "jiya"),
    ("day.days_ago", "{n} days ago", "kwana {n} da suka wuce"),
    ("day.on", "on {day} {month}", "a ranar {day} ga {month}"),
    # -- Earnings -------------------------------------------------------------------------------
    ("earn.owed", "Earned, not paid yet", "An samu, ba a biya ba tukuna"),
    ("earn.pending", "Visits waiting for review", "Ziyarorin da ke jiran dubawa"),
    ("earn.payments", "Payments", "Biyan kuɗi"),
    ("earn.sent", "Sent {when}", "An aika {when}"),
    ("earn.received", "Received", "An karɓa"),
    ("earn.not_received_q", "Not received?", "Ba ku karɓa ba?"),
    ("earn.not_received", "Not received", "Ba a karɓa ba"),
    ("earn.waiting_you", "Waiting for you", "Yana jiran ku"),
    ("earn.no_payments", "No payments yet. Your organisation sends money for approved visits; each payment will appear here.",
     "Babu biyan kuɗi tukuna. Ƙungiyarku tana aika kuɗi don ziyarorin da aka amince da su; kowane biya zai bayyana a nan."),
    ("earn.by_visit", "Visit by visit", "Ziyara bayan ziyara"),
    ("earn.earned", "Earned", "An samu"),
    ("earn.not_paid", "Not paid", "Ba a biya ba"),
    ("earn.waiting", "Waiting", "Ana jira"),
    ("confirm.sent", "<b>{amount}</b> was sent to you {when}", "An aika muku <b>{amount}</b> {when}"),
    ("confirm.reach", "Did it reach you?", "Ya iso gare ku?"),
    ("confirm.button", "Confirm you received {amount}", "Tabbatar cewa kun karɓi {amount}"),
    ("dlg.not_reached", "The money did not reach you?", "Kuɗin bai iso gare ku ba?"),
    ("dlg.dispute_text", "Sent {when}. Your organisation will be told it has not arrived.",
     "An aika {when}. Za a sanar da ƙungiyarku cewa bai iso ba."),
    ("dlg.dispute", "It did not arrive", "Bai iso ba"),
    ("dlg.received_q", "Did you receive this money?", "Kun karɓi wannan kuɗin?"),
    ("dlg.confirm_text", "Sent {when}. Say yes only when it has reached you.",
     "An aika {when}. Ku ce eh kawai idan ya iso gare ku."),
    ("dlg.yes", "Yes, I received it", "Eh, na karɓa"),
    ("dlg.not_yet", "Not yet", "Ba tukuna"),
    ("rules.title", "How pay works", "Yadda ake biya"),
    ("rules.see_all", "See all {n} kinds of visit", "Duba duk nau'in ziyara {n}"),
    ("rules.step1", "You send a visit. It waits for review.", "Kuna aika ziyara. Tana jiran dubawa."),
    ("rules.step2", "An approved visit is added to what you earned.",
     "Ana ƙara ziyarar da aka amince da ita a kan abin da kuka samu."),
    ("rules.step3", "Your organisation sends the money. Tell us when it arrives.",
     "Ƙungiyarku tana aika kuɗin. Ku sanar da mu idan ya iso."),
    ("rules.each", "for each <b>{name}</b>", "kan kowace <b>{name}</b>"),
    ("rules.up_to_all", "up to {n} in all", "har zuwa {n} gaba ɗaya"),
    ("rules.a_day", "{n} a day", "{n} a rana"),
    ("sent.title", "Sent — waiting for review", "An aika — ana jiran dubawa"),
    ("sent.visit", "Your visit is saved. Checking for it…", "An ajiye ziyararku. Ana dubawa…"),
    ("sent.lesson", "Your lesson is saved. Checking for it…", "An ajiye darasinku. Ana dubawa…"),
    # -- A job: offer, learning, claim, about ---------------------------------------------------
    ("opp.offer", "Job offer", "Tayin aiki"),
    ("opp.learn_complete", "Learning complete", "An kammala koyo"),
    ("opp.take", "Take the job", "Karɓi aikin"),
    ("about.title", "About this job", "Game da wannan aiki"),
    ("about.visits_all", "visits in all", "ziyarori gaba ɗaya"),
    ("about.most", "the most this job can pay you", "mafi yawan abin da wannan aiki zai biya ku"),
    ("about.review", "Review the lessons", "Sake duba darussan"),
    ("cta.test_again", "Take the test again", "Sake yin jarrabawa"),
    ("cta.test", "Take the test", "Yi jarrabawa"),
    ("cta.continue_lesson", "Continue lesson {n}", "Ci gaba da darasi na {n}"),
    ("cta.start_learning", "Start learning", "Fara koyo"),
    ("cta.claim", "Take the job and start visits", "Karɓi aikin, ku fara ziyarori"),
    ("cta.back_learning", "Back to learning", "Koma ga koyo"),
    ("cert.title", "Certificate", "Takardar shaida"),
    ("cert.for", "completed the training for", "an kammala horo don"),
    ("cert.score", "<b>{n}</b> score", "maki <b>{n}</b>"),
    ("cert.score_inline", "score {n}", "maki {n}"),
    ("claim.in", "You’re in", "Kun shiga"),
    ("claim.passed", "You passed!", "Kun ci jarrabawa!"),
    ("claim.in_text", "This job is yours. Go to Today to start your visits.",
     "Wannan aiki naku ne. Ku je Yau don fara ziyarorinku."),
    ("claim.passed_text", "You finished every lesson and passed the test. The job is ready for you.",
     "Kun gama duk darussa kuma kun ci jarrabawa. Aikin yana jiran ku."),
    ("claim.almost", "Almost there", "Kun kusa"),
    ("claim.almost_text", "You can take this job once every lesson is done and the test is passed.",
     "Kuna iya karɓar wannan aiki da zarar an gama duk darussa kuma an ci jarrabawa."),
    ("claim.lessons", "Lessons: {done} of {total}", "Darussa: {done} cikin {total}"),
    ("claim.test_passed", "Test passed", "An ci jarrabawa"),
    ("claim.claimed", "Claimed.", "An karɓa."),
    ("claim.claimed_on", "Claimed on {date}.", "An karɓa a ranar {date}."),
    ("claim.up_to", "Up to {n} visits.", "Har zuwa ziyara {n}."),
    ("claim.up_to_until", "Up to {n} visits, until {date}.", "Har zuwa ziyara {n}, kafin {date}."),
    ("claim.your_job", "Your job", "Aikinku"),
    ("claim.most", "the most you can earn", "mafi yawan abin da za ku iya samu"),
    ("offer.pay", "Pay", "Biya"),
    ("offer.earn_label", "Earn up to", "Ku samu har zuwa"),
    ("offer.for_visits", "for {n} visits", "don ziyara {n}"),
    ("offer.days", "days to do the work", "kwanakin yin aikin"),
    ("offer.lessons_first", "lessons first", "darussa da farko"),
    ("offer.how", "How it works", "Yadda yake aiki"),
    ("offer.step1", "Learn", "Koyo"),
    ("offer.step1_sub", "{n} short lessons on your phone", "Gajerun darussa {n} a wayarku"),
    ("offer.step2", "Pass the test", "Ci jarrabawa"),
    ("offer.step2_sub", "and get your certificate", "ku sami takardar shaida"),
    ("offer.step3", "Visit families, get paid", "Ziyarci iyalai, a biya ku"),
    ("offer.step3_sub", "for every approved visit", "kan kowace ziyarar da aka amince da ita"),
    ("offer.see_lessons", "See the {n} lessons", "Duba darussa {n}"),
    ("learn.kicker", "Learning", "Koyo"),
    ("learn.done", "{done} of {total} lessons done", "an gama darasi {done} cikin {total}"),
    ("learn.done_bold", "<b>{done}</b> of {total} lessons done", "An gama darasi <b>{done}</b> cikin {total}"),
    ("learn.done_ink", "<b class=\"ak-ink\">{done} of {total}</b> lessons done",
     "An gama darasi <b class=\"ak-ink\">{done} cikin {total}</b>"),
    ("learn.n_done.one", "{n} lesson done", ""),
    ("learn.n_done.other", "{n} lessons done", "An gama darasi {n}"),
    ("learn.up_next", "Up next · lesson {n} of {total}", "Na gaba · darasi na {n} cikin {total}"),
    ("learn.about_hours.one", "About {n} hour", ""),
    ("learn.about_hours.other", "About {n} hours", "Kusan awa {n}"),
    ("learn.test", "Test", "Jarrabawa"),
    ("learn.passed", "Passed", "An ci"),
    ("learn.failed", "Score {score} — you need {need}. You can try again.",
     "Maki {score} — kuna buƙatar {need}. Kuna iya sake gwadawa."),
    ("learn.ready", "Ready for you now", "Yana jiran ku yanzu"),
    ("learn.opens_after", "Opens after the last lesson", "Zai buɗe bayan darasi na ƙarshe"),
    ("learn.pass_mark", "pass mark {n}%", "makin cin jarrabawa {n}%"),
    ("learn.then", "Then you can start visits and get paid", "Sannan za ku iya fara ziyarori, a biya ku"),
    ("learn.ended", "This job has ended. Lessons still open, but new work will not be paid.",
     "Wannan aiki ya ƙare. Darussa suna nan a buɗe, amma ba za a biya sabon aiki ba."),
    # -- The form player and messages (pages) ---------------------------------------------------
    ("form.learn", "Learn", "Koyo"),
    ("form.visit", "Visit", "Ziyara"),
    ("form.cant_open", "This can't open right now", "Ba za a iya buɗe wannan yanzu ba"),
    ("inbox.conversation", "Conversation", "Tattaunawa"),
    # -- The form player (AikiPlayerShell.tsx) ---------------------------------------------------
    ("p.loading", "Loading", "Ana lodawa"),
    ("p.loading_dots", "Loading…", "Ana lodawa…"),
    ("p.nothing", "There's nothing here yet.", "Babu komai a nan tukuna."),
    ("p.people", "people", "mutane"),
    ("p.search", "Search {noun}", "Bincika {noun}"),
    ("p.search_by_name", "Search {noun} by name", "Bincika {noun} da suna"),
    ("p.clear_search", "Clear the search", "Goge binciken"),
    ("p.show_as", "Show {noun} as", "Nuna {noun} a"),
    ("p.multi", "Choosing several at once isn't possible on the web yet; pick one.",
     "Ba za a iya zaɓar da yawa lokaci ɗaya a yanar gizo ba tukuna; zaɓi ɗaya."),
    ("p.results", "Results for “{search}”", "Sakamakon “{search}”"),
    ("p.no_match", "Nobody matches that name.", "Babu wanda ke da wannan suna."),
    ("p.nobody", "Nobody here yet.", "Babu kowa a nan tukuna."),
    ("p.no_name", "No name", "Babu suna"),
    ("p.not_visited", "Not visited yet", "Ba a ziyarta ba tukuna"),
    ("p.last_visit", "Last visit: {when}", "Ziyarar ƙarshe: {when}"),
    ("p.page", "Page {page} of {pages}", "Shafi {page} cikin {pages}"),
    ("p.more", "More", "Ƙari"),
    ("p.register_new", "Register someone new", "Yi rajistar sabon mutum"),
    ("p.shown", "{n} shown.", "An nuna {n}."),
    ("p.shown_page", "{n} shown, page {page} of {pages}.", "An nuna {n}, shafi {page} cikin {pages}."),
    ("p.this_person", "This person", "Wannan mutum"),
    ("p.no_details", "No details for this person.", "Babu bayani game da wannan mutum."),
    ("p.start_visit", "Start visit", "Fara ziyara"),
    ("p.visit_sent", "Visit sent!", "An aika ziyara!"),
    ("p.lesson_done", "Lesson done!", "An gama darasi!"),
    ("p.for", "for {person}", "ga {person}"),
    ("p.check", "Check {check} of {total}", "Dubawa {check} cikin {total}"),
    ("p.another", "Start another visit", "Fara wata ziyara"),
    ("p.open_lessons", "Open the lessons", "Buɗe darussan"),
    ("p.no_engine", "Forms can't open on this server yet", "Fom ba za su buɗe a wannan sabar ba tukuna"),
    ("p.no_connection", "No connection", "Babu intanet"),
    ("p.didnt_work", "That didn't work", "Hakan bai yi aiki ba"),
    ("p.go_back", "Go back", "Koma baya"),
    ("p.offline", "You're offline. Answers can't be saved until the connection is back.",
     "Babu intanet. Ba za a iya ajiye amsoshi ba sai intanet ya dawo."),
    ("p.sync", "Get the latest from the server", "Karɓo sabbin bayanai daga sabar"),
    ("p.choose_one", "Choose one", "Zaɓi ɗaya"),
    ("p.what_do", "What do you want to do?", "Me kuke so ku yi?"),
    ("p.details", "Details", "Bayani"),
    ("p.earns", "Earns {amount} once it is approved", "Za ta kawo {amount} idan an amince da ita"),
    ("rel.today", "Today", "Yau"),
    ("rel.yesterday", "Yesterday", "Jiya"),
    ("rel.days_ago.other", "{n} days ago", "Kwana {n} da suka wuce"),
    ("rel.weeks_ago.one", "1 week ago", ""),
    ("rel.weeks_ago.other", "{n} weeks ago", "Mako {n} da suka wuce"),
    ("v.checking", "Sent — checking with Connect", "An aika — ana dubawa da Connect"),
    ("v.checking.visit_body", "Your visit is saved. Checking that Connect has it…",
     "An ajiye ziyararku. Ana dubawa ko Connect ya karɓa…"),
    ("v.checking.lesson_body", "Your lesson is saved. Checking that Connect has it…",
     "An ajiye darasinku. Ana dubawa ko Connect ya karɓa…"),
    ("v.processed.visit", "Recorded — waiting for review", "An rubuta — ana jiran dubawa"),
    ("v.processed.lesson", "Recorded", "An rubuta"),
    ("v.processed.visit_body", "Connect has your visit. Someone checks it next; it shows in Visits.",
     "Connect ya karɓi ziyararku. Za a duba ta nan gaba; tana bayyana a Ziyarori."),
    ("v.processed.lesson_body", "Connect has counted this lesson.", "Connect ya ƙirga wannan darasi."),
    ("v.waiting", "Sent — not counted yet", "An aika — ba a ƙirga ba tukuna"),
    ("v.waiting.visit_body", "Connect can take a few minutes to count a visit. You don't need to send it again.",
     "Connect na iya ɗaukar 'yan mintuna kafin ya ƙirga ziyara. Ba sai kun sake aika ta ba."),
    ("v.waiting.lesson_body", "Connect can take a few minutes to count a lesson. You don't need to send it again.",
     "Connect na iya ɗaukar 'yan mintuna kafin ya ƙirga darasi. Ba sai kun sake aika shi ba."),
    ("v.unknown", "Sent", "An aika"),
    ("v.unknown.visit_body", "Your visit is saved. It shows in Visits once Connect has it.",
     "An ajiye ziyararku. Za ta bayyana a Ziyarori da zarar Connect ya karɓe ta."),
    ("v.unknown.lesson_body", "Your lesson is saved. It shows in Visits once Connect has it.",
     "An ajiye darasinku. Zai bayyana a Ziyarori da zarar Connect ya karɓe shi."),
    # -- The form (AikiForm.tsx) ----------------------------------------------------------------
    ("f.step", "Step {n} of {total}", "Mataki {n} cikin {total}"),
    ("f.required", "Please answer this before you go on.", "Don Allah ku amsa wannan kafin ku ci gaba."),
    ("f.clear", "Clear the answer", "Goge amsar"),
    ("f.choose_all", "Choose all that apply", "Zaɓi duk waɗanda suka dace"),
    ("f.listen", "Listen", "Saurara"),
    ("f.stop", "Stop", "Tsaya"),
    ("f.photo_take", "Take a photo", "Ɗauki hoto"),
    ("f.photo_saving", "Saving the photo…", "Ana ajiye hoton…"),
    ("f.photo_camera", "Opens the camera", "Yana buɗe kyamara"),
    ("f.photo_alt", "The photo you took", "Hoton da kuka ɗauka"),
    ("f.photo_saving_new", "Saving the new photo…", "Ana ajiye sabon hoton…"),
    ("f.photo_saved", "Photo saved", "An ajiye hoto"),
    ("f.photo_again", "Take it again", "Sake ɗauka"),
    ("f.photo_added", "Photo added", "An ƙara hoto"),
    ("f.added", "Added", "An ƙara"),
    ("f.location_recorded", "Location recorded", "An ɗauki wurin"),
    ("f.remove", "Remove", "Cire"),
    ("f.lang", "Language", "Harshe"),
    ("f.lang_questions", "Language of the questions", "Harshen tambayoyin"),
    ("f.check_answers", "Check your answers", "Duba amsoshinku"),
    ("f.review_lead", "Tap an answer to change it. When it looks right, press <b>Send</b>.",
     "Taɓa amsa don canza ta. Idan komai ya yi daidai, danna <b>Aika</b>."),
    ("f.answers_fix.one", "1 answer needs fixing", ""),
    ("f.answers_fix.other", "{n} answers need fixing", "Amsa {n} na buƙatar gyara"),
    ("f.question", "Question", "Tambaya"),
    ("f.not_answered", "Not answered", "Ba a amsa ba"),
    ("f.adds_location", "Sending adds this phone's location, as the app does.",
     "Aikawa na ƙara wurin da wannan waya take, kamar yadda manhajar ke yi."),
    ("f.leave.visit", "Leave this visit", "Fita daga wannan ziyara"),
    ("f.leave.lesson", "Leave this lesson", "Fita daga wannan darasi"),
    ("f.leave_q.visit", "Leave this visit?", "Fita daga wannan ziyara?"),
    ("f.leave_q.lesson", "Leave this lesson?", "Fita daga wannan darasi?"),
    ("f.saving", "Saving…", "Ana ajiyewa…"),
    ("f.saved", "Saved", "An ajiye"),
    ("f.check_send", "Check and send", "Duba ku aika"),
    ("f.progress", "Progress through the form", "Ci gaban fom"),
    ("f.restart.visit", "Start the visit again", "Sake fara ziyarar"),
    ("f.restart.lesson", "Start the lesson again", "Sake fara darasin"),
    ("f.blocking.visit",
     "This visit needs something the web can't record yet ({what}), so it can't be sent from here. Use the CommCare app on a phone for it.",
     "Wannan ziyara tana buƙatar wani abu da yanar gizo ba za ta iya ɗauka ba tukuna ({what}), don haka ba za a iya aika ta daga nan ba. Yi amfani da manhajar CommCare a waya don ita."),
    ("f.blocking.lesson",
     "This lesson needs something the web can't record yet ({what}), so it can't be sent from here. Use the CommCare app on a phone for it.",
     "Wannan darasi yana buƙatar wani abu da yanar gizo ba za ta iya ɗauka ba tukuna ({what}), don haka ba za a iya aika shi daga nan ba. Yi amfani da manhajar CommCare a waya don shi."),
    ("f.nav", "Form navigation", "Kewayawar fom"),
    ("f.leave", "Leave", "Fita"),
    ("f.sending", "Sending…", "Ana aikawa…"),
    ("f.send.visit", "Send visit", "Aika ziyara"),
    ("f.send.lesson", "Send lesson", "Aika darasi"),
    ("f.check_short", "Check answers", "Duba amsoshi"),
    ("f.next", "Next", "Na gaba"),
    ("f.leave_text", "Your answers are not sent yet. If you leave now, they will be lost.",
     "Ba a aika amsoshinku ba tukuna. Idan kun fita yanzu, za su ɓace."),
    ("f.keep_going", "Keep going", "Ci gaba"),
    ("f.leave_unsent", "Leave without sending", "Fita ba tare da aikawa ba"),
    ("f.no_location", "No location for this visit", "Babu wurin wannan ziyara"),
    ("f.no_location_text",
     "Without it, the visit may be marked “location missing”. Allow location for this site and try again, or send without it.",
     "Idan babu shi, ana iya yi wa ziyarar alamar “babu wuri”. Ba wannan shafi izinin wuri ku sake gwadawa, ko ku aika ba tare da shi ba."),
    ("f.send_no_location", "Send without location", "Aika ba tare da wuri ba"),
    # -- Location (AikiForm.tsx GeoMoment, AikiMaps.tsx) -----------------------------------------
    ("g.unsupported", "This phone's browser can't share its location.",
     "Burauzar wannan waya ba za ta iya bayar da wurinta ba."),
    ("g.denied", "The phone did not allow its location. Allow location for this site in the browser to see where you are.",
     "Wayar ba ta ba da izinin wurinta ba. Ba wannan shafi izinin wuri a cikin burauza don ganin inda kuke."),
    ("g.denied_retry", "The phone did not allow its location. Allow location for this site in the browser, then try again.",
     "Wayar ba ta ba da izinin wurinta ba. Ba wannan shafi izinin wuri a cikin burauza, sannan ku sake gwadawa."),
    ("g.not_found", "The location couldn't be found. Step outside, away from walls, and try again.",
     "Ba a sami wurin ba. Fita waje, nesa da bango, ku sake gwadawa."),
    ("g.not_yet", "Your location couldn't be found yet.", "Ba a sami wurinku ba tukuna."),
    ("g.pick_map", "Pick on the map", "Zaɓa a taswira"),
    ("g.finding", "Finding where you are…", "Ana neman inda kuke…"),
    ("g.record", "Record the location", "Ɗauki wurin"),
    ("g.hold_still", "Hold the phone still", "Riƙe wayar kar ta motsa"),
    ("g.stand", "Stand at the house, outside if you can", "Tsaya a gidan, a waje idan za ku iya"),
    ("g.within", "Within {m} m", "Cikin mita {m}"),
    ("g.finding_short", "Finding…", "Ana nema…"),
    ("g.again", "Record again", "Sake ɗauka"),
    # -- Maps (AikiMaps.tsx) --------------------------------------------------------------------
    ("map.loading", "Loading the map…", "Ana buɗe taswira…"),
    ("map.failed", "The map couldn't load. Check the connection and open this page again.",
     "Taswira ba ta buɗe ba. Duba intanet, sannan ku sake buɗe wannan shafi."),
    ("map.my_location", "My location", "Wurina"),
    ("map.map", "Map", "Taswira"),
    ("map.list", "List", "Jeri"),
    ("map.people_here", "{n} people here: zoom in", "Mutane {n} a nan: ƙara girma"),
    ("map.people", "{n} people", "Mutane {n}"),
    ("map.on_map", "{n} of {total} on the map", "{n} cikin {total} a taswira"),
    ("map.first", "(the first {n}: search to see others)", "(na farko {n}: yi bincike don ganin wasu)"),
    ("map.finding_people", "Finding people…", "Ana neman mutane…"),
    ("map.open", "Open", "Buɗe"),
    ("map.pick_hint", "Tap the map to place the point, or drag the red pin.",
     "Taɓa taswira don sanya wurin, ko ja jan fil ɗin."),
    ("map.pin_title", "The point: drag it to move it", "Wurin: ja shi don motsa shi"),
    ("map.pin_alt", "The chosen point", "Wurin da aka zaɓa"),
    ("map.gps", "Your GPS: within {m} m.", "GPS ɗinku: cikin mita {m}."),
    ("map.finding_gps", "Finding your GPS…", "Ana neman GPS ɗinku…"),
    ("map.point", "Point: {lat}, {lon}.", "Wuri: {lat}, {lon}."),
    ("map.use_point", "Use this point", "Yi amfani da wannan wurin"),
    ("map.move_gps", "Move to my GPS", "Koma GPS ɗina"),
    ("map.areas", "My work areas", "Wuraren aikina"),
    ("map.areas_show", "Show work areas as", "Nuna wuraren aiki a"),
    ("map.areas_by_status", "Work areas by status", "Wuraren aiki bisa matsayi"),
    ("map.areas_failed", "Your work areas couldn't be loaded.", "Ba a iya buɗe wuraren aikinku ba."),
    ("map.areas_looking", "Looking for your work areas…", "Ana neman wuraren aikinku…"),
    ("map.areas_here", "{n} areas here: zoom in", "Wurare {n} a nan: ƙara girma"),
    ("map.areas_n", "{n} areas", "Wurare {n}"),
    ("map.expected", "Expected visits", "Ziyarorin da ake sa ran yi"),
    ("map.buildings", "Buildings", "Gine-gine"),
    ("map.open_app", "Open in the app", "Buɗe a manhaja"),
    ("wa.not_visited", "Not visited", "Ba a ziyarta ba"),
    ("wa.visited", "Visited", "An ziyarta"),
    ("wa.expected_visit_reached", "Visits complete", "Ziyarori sun cika"),
    ("wa.request_for_inaccessible", "Inaccessible (requested)", "Ba za a iya isa ba (an nema)"),
    ("wa.inaccessible", "Inaccessible", "Ba za a iya isa ba"),
    ("wa.excluded", "Excluded", "An cire"),
    ("wa.unassigned", "Unassigned", "Ba a ba kowa ba"),
    ("wa.unknown", "Unknown", "Ba a sani ba"),
    # -- Messages (AikiInbox.tsx, logic.ts) -----------------------------------------------------
    ("m.wrong", "Something went wrong. Please try again.", "Wani abu ya faru ba daidai ba. Don Allah ku sake gwadawa."),
    ("m.chats", "Chats", "Hira"),
    ("m.check_new", "Check for new messages", "Duba sabbin saƙonni"),
    ("m.sent_card", "Sent you a card", "Ya aiko muku da kati"),
    ("m.sent_file", "Sent a file", "Ya aiko da fayil"),
    ("m.no_messages", "No messages yet", "Babu saƙo tukuna"),
    ("m.you", "You:", "Ku:"),
    ("m.off", "Messages turned off", "An kashe saƙonni"),
    ("m.on", "Messages on", "Saƙonni a kunne"),
    ("m.unread", "{n} unread", "{n} ba a karanta ba"),
    ("m.need_help", "Need help with your work?", "Kuna buƙatar taimako a aikinku?"),
    ("m.ask_helper", "Ask {name}. They answer here.", "Ku tambayi {name}. Za a amsa muku a nan."),
    ("m.no_convos", "No conversations yet", "Babu tattaunawa tukuna"),
    ("m.no_convos_text", "When your program adds you to a conversation, it shows here.",
     "Idan shirinku ya saka ku a wata tattaunawa, za ta bayyana a nan."),
    ("m.new", "New", "Sabo"),
    ("m.no_updates", "No updates yet", "Babu sanarwa tukuna"),
    ("m.no_updates_text", "News about your visits, payments and learning shows here.",
     "Labarai game da ziyarorinku, biyan kuɗi da koyo suna bayyana a nan."),
    ("m.unreadable", "This message couldn't be opened.", "Ba a iya buɗe wannan saƙo ba."),
    ("m.sent", "Sent", "An aika"),
    ("m.not_sent", "Not sent", "Ba a aika ba"),
    ("m.on_q", "Turn on messages from {name}?", "A kunna saƙonni daga {name}?"),
    ("m.off_q", "Turn off messages from {name}?", "A kashe saƙonni daga {name}?"),
    ("m.on_text", "You will get messages from {name} again, and can write to them.",
     "Za ku sake samun saƙonni daga {name}, kuma za ku iya rubuta musu."),
    ("m.off_text", "You will no longer get messages from this program, and can’t write to them until you turn messages back on.",
     "Ba za ku ƙara samun saƙonni daga wannan shiri ba, kuma ba za ku iya rubuta musu ba sai kun sake kunna saƙonni."),
    ("m.turn_on", "Turn on messages", "Kunna saƙonni"),
    ("m.turn_off", "Turn off messages", "Kashe saƙonni"),
    ("m.turn_back_on", "Turn messages back on", "Sake kunna saƙonni"),
    ("m.more", "More options", "Ƙarin zaɓuɓɓuka"),
    ("m.back", "Back to Messages", "Koma Saƙonni"),
    ("m.unavailable", "This conversation isn't available", "Babu wannan tattaunawa"),
    ("m.see_all", "See all messages", "Duba duk saƙonni"),
    ("m.hello", "Say hello", "Ku gaisa"),
    ("m.hello_text", "Ask {name} anything about your work. Tap a question below or type your own.",
     "Ku tambayi {name} komai game da aikinku. Taɓa tambaya a ƙasa ko ku rubuta taku."),
    ("m.no_key", "Messages here can't be read or sent yet: labs is still getting this conversation's key.",
     "Ba za a iya karanta ko aika saƙonni a nan ba tukuna: ana jiran makullin wannan tattaunawa."),
    ("m.you_off", "You turned off messages from {name}.", "Kun kashe saƙonni daga {name}."),
    ("m.quick", "Quick questions", "Tambayoyi masu sauri"),
    ("m.message", "Message", "Saƙo"),
    ("m.write", "Write a message", "Rubuta saƙo"),
    ("m.send", "Send", "Aika"),
    ("m.ask_paid", "When will I be paid?", "Yaushe za a biya ni?"),
    ("m.ask_record", "How do I record a visit?", "Yaya zan ɗauki bayanan ziyara?"),
    ("m.ask_family", "I need help with a family", "Ina buƙatar taimako game da wani iyali"),
    ("m.ask_app", "The app is not working", "Manhajar ba ta aiki"),
    ("m.stock_item", "How much {item} do I have left?", "{item} nawa ya rage mini?"),
    ("m.stock", "How much stock do I have left?", "Kaya nawa suka rage mini?"),
    ("ask.check_visit", "What should I check on {name}'s visit {n}?", "Me zan duba a ziyara ta {n} ta {name}?"),
    ("ask.how_is", "How is {name} doing?", "Yaya lafiyar {name}?"),
    ("ask.when_arrive", "When will my {amount} arrive?", "Yaushe {amount} ɗina zai iso?"),
    ("ask.when_owed", "When will I get the {amount} I'm owed?", "Yaushe zan karɓi {amount} da ake bina?"),
    ("ask.why_fix", "Why does {name}'s {visit} need fixing?", "Me yasa {visit} ta {name} ke buƙatar gyara?"),
    ("ask.start_learning", "How do I start the {name} learning?", "Yaya zan fara koyon {name}?"),
    ("ask.left_learn", "What is left to learn for {name}?", "Me ya rage in koya a {name}?"),
]
# fmt: on

#: English month and weekday names, and Hausa's, for dates written out in words.
MONTHS = {
    "en": ["January", "February", "March", "April", "May", "June", "July", "August", "September",
           "October", "November", "December"],
    "ha": ["Janairu", "Fabrairu", "Maris", "Afrilu", "Mayu", "Yuni", "Yuli", "Agusta", "Satumba",
           "Oktoba", "Nuwamba", "Disamba"],
}  # fmt: skip
#: Monday first (``date.weekday()``).
WEEKDAYS = {
    "en": ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
    "ha": ["Litinin", "Talata", "Laraba", "Alhamis", "Jumma'a", "Asabar", "Lahadi"],
}


def _tables() -> dict[str, dict[str, str]]:
    tables: dict[str, dict[str, str]] = {code: {} for code in LANGUAGES}
    for key, en, ha in STRINGS:
        tables["en"][key] = en
        if ha:
            tables["ha"][key] = ha
    return tables


#: ``{"en": {key: text}, "ha": {key: text}}``; Hausa holds only the lines it has.
TABLES = _tables()


def tables_json() -> str:
    """The browser's copy (``static/connect_web/aiki/strings.json``), byte for byte."""
    return json.dumps(TABLES, ensure_ascii=False, indent=1, sort_keys=True) + "\n"


# ---------------------------------------------------------------------------
# Which language
# ---------------------------------------------------------------------------


def _accepted(header: str) -> list[str]:
    """The languages of an Accept-Language header, most wanted first (by q, then order)."""
    ranked = []
    for i, part in enumerate((header or "").split(",")):
        bits = part.strip().split(";")
        tag = bits[0].strip().lower()
        if not tag:
            continue
        q = 1.0
        for bit in bits[1:]:
            name, _, value = bit.strip().partition("=")
            if name == "q":
                try:
                    q = float(value)
                except ValueError:
                    q = 0.0
        if q > 0:
            ranked.append((-q, i, tag.split("-")[0]))
    return [tag for _, _, tag in sorted(ranked)]


def remember(request) -> None:
    """Apply ``?lang=`` to the browser's session (called on every Connect Web page)."""
    session = getattr(request, "session", None)
    wanted = request.GET.get(PARAM)
    if session is None or wanted is None:
        return
    if wanted in LANGUAGES:
        session[SESSION_KEY] = wanted
    else:
        session.pop(SESSION_KEY, None)


def language_for(request) -> str:
    """The language Aiki speaks to this request: ``?lang=``, else the one chosen earlier in this
    browser's session, else the phone's own language (its Accept-Language: the first of English
    or Hausa it lists), else English."""
    if request is None:
        return DEFAULT
    cached = getattr(request, "_aiki_lang", None)
    if cached:
        return cached
    lang = request.GET.get(PARAM)
    if lang not in LANGUAGES:
        session = getattr(request, "session", None)
        lang = session.get(SESSION_KEY) if session is not None else None
    if lang not in LANGUAGES:
        lang = next((t for t in _accepted(request.headers.get("accept-language", "")) if t in LANGUAGES), DEFAULT)
    request._aiki_lang = lang
    return lang


# ---------------------------------------------------------------------------
# Words
# ---------------------------------------------------------------------------


def raw(lang: str, key: str, count: int | None = None) -> str:
    """The line for `key` in `lang`, falling back to English (then to the key itself, so a missing
    line shows as a key a reviewer can find, never as an error). With a `count`, the ``.one`` line
    for 1 (if that language has one), else ``.other``."""
    names = [key] if count is None else ([f"{key}.one"] if count == 1 else []) + [f"{key}.other"]
    for code in (lang if lang in TABLES else DEFAULT, DEFAULT):
        table = TABLES[code]
        for name in names:
            if table.get(name):
                return table[name]
    return key


def text(lang: str, key: str, count: int | None = None, **values) -> str:
    """A plain-text line with its ``{placeholders}`` filled (for data built in Python)."""
    if count is not None:
        values.setdefault("n", count)
    return raw(lang, key, count).format_map(_Values(values))


def html(lang: str, key: str, count: int | None = None, **values) -> SafeString:
    """A line for a page: its own markup kept, every value put into it escaped."""
    if count is not None:
        values.setdefault("n", count)
    escaped = {k: conditional_escape("" if v is None else v) for k, v in values.items()}
    return mark_safe(raw(lang, key, count).format_map(_Values(escaped)))  # our own lines; values escaped


class _Values(dict):
    """A missing placeholder stays as written rather than failing the page."""

    def __missing__(self, key):
        return "{" + key + "}"


def written_date(day: date | None, lang: str, form: str = "long") -> str:
    """A date in words: ``long`` "4 December 2026" / "4 ga Disamba, 2026"; ``day`` the weekday too
    ("Friday 4 December" / "Jumma'a, 4 ga Disamba"); ``short`` "4 Dec" / "4 ga Disamba"."""
    if day is None:
        return ""
    lang = lang if lang in MONTHS else DEFAULT
    month = MONTHS[lang][day.month - 1]
    weekday = WEEKDAYS[lang][day.weekday()]
    if lang == "ha":
        if form == "day":
            return f"{weekday}, {day.day} ga {month}"
        if form == "short":
            return f"{day.day} ga {month}"
        return f"{day.day} ga {month}, {day.year}"
    if form == "day":
        return f"{weekday} {day.day} {month}"
    if form == "short":
        return f"{day.day} {month[:3]}"
    return f"{month} {day.day}, {day.year}"


if __name__ == "__main__":  # python -m connect_labs.connect_web.aiki_strings > .../aiki/strings.json
    import sys

    sys.stdout.write(tables_json())
