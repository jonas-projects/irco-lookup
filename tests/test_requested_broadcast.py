"""A broadcast with a requested interpreter (appointments.writes.send_broadcast, the queue and the timer's step).

The interpreter the request asks for by name is invited whether or not they are banned for the account. What the
others get depends on the mode: "only" invites nobody else; "first" invites everyone else eligible later, through
the queue, unless the appointment has been taken by then: 1 hour later for a same-day appointment, 3 hours for the
next day, up to a day for one a week or more ahead. The appointment's language decides the mode when
nobody chose. Every interpreter below is made up.
"""

from datetime import datetime, timedelta, timezone

import pytest

import fakes

ACTION = "/api/web/appointment/action"
ROSTER = [
    {"id": 11, "requiredName": "Sam Sample", "blacklisted": False, "whitelisted": False, "unavailable": False},
    {"id": 12, "requiredName": "Alex Example", "blacklisted": False, "whitelisted": False, "unavailable": True},
    {"id": 13, "requiredName": "Pat Example", "blacklisted": True, "whitelisted": False, "unavailable": False},      # banned for the account
    {"id": 14, "requiredName": "Robin Example", "blacklisted": False, "whitelisted": False, "unavailable": False},
]


def future(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture(autouse=True)
def no_night(monkeypatch):
    """No night hours, so a follow-up's time does not depend on when the tests run; the night tests set their own."""
    import settings
    monkeypatch.setattr(settings, "BROADCAST_EVENING_HOUR", 24)
    monkeypatch.setattr("newform.BROADCAST_HOUR", 0)


@pytest.fixture
def appointment(web, boostlingo):
    """One appointment in the fake, a day ahead, in Spanish, with the roster above. Change the dict to change it."""
    a = {"id": 800001, "accountUniqueId": 1000000000001, "appointmentStateId": 2, "appointmentStateName": "New", "startTime": future(24),
         "timezone": "America/Los_Angeles", "languageToId": 35, "clientCompanyName": fakes.ACCOUNT_NAME, "interpreters": []}
    boostlingo.answer("GET", "/api/web/appointment/appointment", lambda q, body: dict(a))
    boostlingo.answer("GET", "/api/web/appointment/interpreters", lambda q, body: {"items": [dict(i) for i in ROSTER]})
    return a


def invited(boostlingo) -> list[list[int]]:
    return [payload["actionInterpreterIds"] for path, payload in boostlingo.writes if path == ACTION]


def queue():
    from appointments.queue import queued_broadcasts
    return queued_broadcasts()


# --- nobody requested: as before ---------------------------------------------------------------------

def test_without_a_request_everyone_but_the_banned_is_invited(appointment, boostlingo):
    from appointments.writes import send_broadcast
    res = send_broadcast(800001)
    assert res["ok"] and invited(boostlingo) == [[11, 12, 14]]
    assert (res["sent"], res["banned"], res["conflicts"]) == (3, 1, 1)
    assert res["said"] == "Broadcast to 3 interpreters (1 banned skipped, 1 with a conflict at that time)." and queue() == []


# --- a requested interpreter who is banned for the account ----------------------------------------------

def test_a_requested_interpreter_is_invited_even_when_banned(appointment, boostlingo):
    from appointments.writes import send_broadcast
    res = send_broadcast(800001, "Pat Example", "only")
    assert res["ok"] and invited(boostlingo) == [[13]]
    assert res["banned_invited"] == ["Pat Example"] and "banned for this account, invited because requested: Pat Example" in res["said"]
    assert queue() == [], "only: nobody else is ever invited"


def test_when_boostlingo_refuses_the_banned_one_the_others_requested_still_get_it(appointment, boostlingo):
    from appointments.writes import send_broadcast
    boostlingo.write_answers = [(400, {"message": "Interpreter is blocked for this client."}), (200, None)]
    res = send_broadcast(800001, "Pat Example or Sam Sample", "only")
    assert invited(boostlingo) == [[13, 11], [11]], "both asked for, in the order they were named; then again without the banned one"
    assert res["ok"] and res["names"] == ["Sam Sample"] and res["banned_refused"] == ["Pat Example"] and res["banned_invited"] == []
    assert "Boostlingo would not invite: Pat Example" in res["said"]


def test_a_refusal_for_a_banned_interpreter_alone_is_said(appointment, boostlingo):
    from appointments.writes import send_broadcast
    boostlingo.write_answers = [(400, {"message": "Interpreter is blocked for this client."})]
    res = send_broadcast(800001, "Pat Example", "only")
    assert not res["ok"] and "blocked for this client" in res["said"] and "banned for this account" in res["said"]


# --- first, then everyone else ---------------------------------------------------------------------------

PACIFIC = "America/Los_Angeles"


def pacific(day: int, hour: int) -> datetime:
    """A moment in December 2026, Pacific time, as UTC."""
    from zoneinfo import ZoneInfo
    return datetime(2026, 12, day, hour, tzinfo=ZoneInfo(PACIFIC)).astimezone(timezone.utc)


@pytest.mark.parametrize("start, hours", [
    (pacific(14, 16), 1),     # the same day
    (pacific(15, 8), 3),      # the next day
    (pacific(16, 8), 6),      # two days ahead
    (pacific(17, 8), 6),      # three
    (pacific(18, 8), 12),     # four
    (pacific(20, 8), 12),     # six
    (pacific(21, 8), 24),     # a week
    (pacific(31, 8), 24),     # further still: a day is enough
])
def test_the_wait_grows_with_how_far_ahead_the_appointment_is(start, hours):
    from newform import requested_first_hours
    assert requested_first_hours(start, pacific(14, 10), PACIFIC) == hours


def test_days_ahead_are_counted_in_the_appointments_own_zone():
    from newform import requested_first_hours
    evening = pacific(14, 17)              # Monday 5 PM Pacific is already Tuesday in UTC
    assert requested_first_hours(pacific(15, 9), evening, PACIFIC) == 3, "Tuesday morning is the next day where it happens"
    assert requested_first_hours(None, evening, PACIFIC) == 1, "no start known: the shortest wait"


def test_the_waits_come_from_the_setting(monkeypatch):
    import newform
    import settings
    assert settings._steps("7:24, 0:1, junk, 1:3") == [(0, 1.0), (1, 3.0), (7, 24.0)]
    assert settings._steps("") == [(0, 2.0)]
    monkeypatch.setattr(settings, "REQUESTED_FIRST_STEPS", [(0, 0.5), (3, 8.0)])
    assert newform.requested_first_hours(pacific(16, 8), pacific(14, 10), PACIFIC) == 0.5
    assert newform.requested_first_hours(pacific(17, 8), pacific(14, 10), PACIFIC) == 8
    assert newform.requested_first_rule() == "30 minutes 0–2 days ahead, 8 hours 3 or more days ahead"
    monkeypatch.setattr(settings, "REQUESTED_FIRST_STEPS", settings._steps("0:1, 1:3, 2:6, 4:12, 7:24"))
    assert newform.requested_first_rule() == ("1 hour the same day, 3 hours the next day, 6 hours 2–3 days ahead, "
                                              "12 hours 4–6 days ahead, 24 hours 7 or more days ahead")
    assert newform.hours_span([3, 24, 3]) == "3 to 24 hours" and newform.hours_span([3, 3]) == "3 hours"


def test_a_week_ahead_the_requested_interpreter_has_it_for_a_day(appointment, boostlingo):
    from appointments.writes import send_broadcast
    appointment["startTime"] = future(24 * 8)
    before = datetime.now(timezone.utc)
    res = send_broadcast(800001, "Sam Sample", "first")
    item, = queue()
    due = datetime.strptime(item["due"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert timedelta(hours=24) - timedelta(seconds=5) <= due - before <= timedelta(hours=24) + timedelta(seconds=5)
    assert res["rest"]["hours"] == 24 and invited(boostlingo) == [[11]]


@pytest.mark.parametrize("at, start, due, morning", [
    (pacific(14, 17), pacific(15, 10), pacific(15, 8), True),     # next day at 5 PM: 8 PM is night, so 8 AM
    (pacific(14, 17), pacific(15, 9), pacific(14, 20), False),    # ... but 8 AM is too close to a 9 AM start
    (pacific(14, 11), pacific(17, 8), pacific(14, 17), False),    # three days ahead at 11 AM: 5 PM, still day
    (pacific(14, 19), pacific(28, 8), pacific(16, 8), True),      # two weeks ahead at 7 PM: a day later is 7 PM, so 8 AM after
    (pacific(15, 6), pacific(15, 14), pacific(15, 8), True),      # same day at 6 AM: 7 AM is night too
    (pacific(14, 23), None, pacific(15, 8), True),                # no start known
])
def test_a_follow_up_that_would_fall_at_night_waits_for_the_morning(monkeypatch, at, start, due, morning):
    import newform
    import settings
    monkeypatch.setattr(settings, "BROADCAST_EVENING_HOUR", 18)
    monkeypatch.setattr(newform, "BROADCAST_HOUR", 8)
    got = newform.rest_due(start, at, PACIFIC)
    assert (got["due"], got["morning"]) == (due, morning)


def test_a_follow_up_held_to_the_morning_is_queued_for_then_and_says_so(appointment, boostlingo, monkeypatch):
    from zoneinfo import ZoneInfo
    import newform
    import settings
    from appointments.writes import broadcast_words, send_broadcast
    monkeypatch.setattr(settings, "BROADCAST_EVENING_HOUR", 0)    # every hour is night here
    monkeypatch.setattr(newform, "BROADCAST_HOUR", 8)
    appointment["startTime"] = future(24 * 8)
    res = send_broadcast(800001, "Sam Sample", "first")
    item, = queue()
    due = datetime.strptime(item["due"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(ZoneInfo(PACIFIC))
    assert res["rest"]["morning"] and (due.hour, due.minute) == (8, 0) and "Everyone else eligible is invited at" in res["said"]
    said = broadcast_words({"ok": True, "scheduled": True, "due": "Wed, Dec 16 · 6:00 PM", "requested": "Sam Sample", "mode": "first",
                            "rest_hours": 3, "rest_morning": True})
    assert "everyone else eligible 3 hours after that, held to 8:00 AM since that falls at night" in said


def test_a_broadcast_set_for_later_says_how_long_the_requested_interpreter_will_have_it():
    from appointments.writes import broadcast_words
    said = broadcast_words({"ok": True, "scheduled": True, "due": "Wed, Dec 16 · 8:00 AM", "requested": "Sam Sample", "mode": "first", "rest_hours": 6})
    assert said == ("Broadcast scheduled for Wed, Dec 16 · 8:00 AM, first to Sam Sample; everyone else eligible 6 hours after that "
                    "(see Broadcasts in the header).")

def test_first_invites_the_requested_and_queues_everyone_else_three_hours_later_for_tomorrow(appointment, boostlingo):
    from appointments.writes import send_broadcast
    before = datetime.now(timezone.utc)
    res = send_broadcast(800001, "Sam Sample", "first", "Mon Jan 7 · Spanish")
    assert res["ok"] and res["mode"] == "first" and invited(boostlingo) == [[11]]
    item, = queue()
    assert (item["kind"], item["first"], item["requested"], item["status"], item["appointment_id"]) == ("rest", "Sam Sample", "", "pending", 800001)
    assert item["label"] == "Mon Jan 7 · Spanish" and item["number"] == "1000000000001" and item["account"] == fakes.ACCOUNT_NAME
    due = datetime.strptime(item["due"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert timedelta(hours=3) - timedelta(seconds=5) <= due - before <= timedelta(hours=3) + timedelta(seconds=5), "a day ahead: 3 hours"
    assert res["rest"]["hours"] == 3
    assert res["rest"]["scheduled"] and "Broadcast first to Sam Sample." in res["said"] and "Everyone else eligible is invited at" in res["said"]


def test_the_rest_goes_out_when_nobody_has_taken_it(appointment, boostlingo):
    from appointments.jobs import run_due_broadcasts
    from appointments.writes import send_broadcast
    send_broadcast(800001, "Sam Sample", "first")
    assert run_due_broadcasts() == [], "not before its time"
    appointment.update(appointmentStateId=3, appointmentStateName="Broadcasted", interpreters=[{"id": 11}])   # Sam was invited, no answer yet
    done, = run_due_broadcasts(now=datetime.now(timezone.utc) + timedelta(hours=3, minutes=1))
    assert done["status"] == "sent" and invited(boostlingo) == [[11], [12, 14]], "everyone else eligible: not Sam again, not the banned one"
    assert done["result"]["said"] == "Broadcast to the rest: 2 interpreters (1 banned skipped, 1 with a conflict at that time)."


@pytest.mark.parametrize("state, name", [(4, "Confirm Interpreters"), (5, "Scheduled"), (8, "Canceled")])
def test_the_rest_is_dropped_once_the_appointment_is_settled(appointment, boostlingo, state, name):
    from appointments.jobs import run_due_broadcasts
    from appointments.writes import send_broadcast
    send_broadcast(800001, "Sam Sample", "first")
    appointment.update(appointmentStateId=state, appointmentStateName=name)
    done, = run_due_broadcasts(now=datetime.now(timezone.utc) + timedelta(hours=3, minutes=1))
    assert done["status"] == "skipped" and name in done["result"]["error"] and invited(boostlingo) == [[11]]


def test_the_rest_still_goes_when_the_requested_interpreter_turned_it_down(appointment, boostlingo):
    from appointments.jobs import run_due_broadcasts
    from appointments.writes import send_broadcast
    send_broadcast(800001, "Sam Sample", "first")
    appointment.update(appointmentStateId=2, appointmentStateName="New", interpreters=[])      # back to New
    done, = run_due_broadcasts(now=datetime.now(timezone.utc) + timedelta(hours=3, minutes=1))
    assert done["status"] == "sent" and invited(boostlingo)[-1] == [11, 12, 14]


def test_an_appointment_that_starts_before_its_wait_is_over_cannot_wait(appointment, boostlingo):
    from appointments.writes import send_broadcast
    appointment["startTime"] = future(1)
    res = send_broadcast(800001, "Sam Sample", "first")
    assert invited(boostlingo) == [[11], [12, 14]] and queue() == []
    assert res["rest"]["now"] and "everyone else eligible was invited at once: 2 interpreters" in res["said"]


def test_a_name_nobody_matches(appointment, boostlingo):
    from appointments.writes import send_broadcast
    only = send_broadcast(800001, "Nobody Here", "only")
    assert not only["ok"] and "nobody was invited" in only["said"] and invited(boostlingo) == [] and queue() == []
    first = send_broadcast(800001, "Nobody Here", "first")
    assert not first["ok"] and invited(boostlingo) == [], "nobody is invited now"
    assert len(queue()) == 1 and "Everyone else eligible is invited at" in first["said"], "the others still follow, and it says when"


# --- the language decides when nobody chose -----------------------------------------------------------------

def test_the_language_decides_first_or_only(appointment, boostlingo, monkeypatch):
    import newform
    import settings
    from appointments.writes import send_broadcast
    assert newform.requested_mode_for("Spanish - español") == "first", "first is the usual"
    assert send_broadcast(800001, "Sam Sample")["mode"] == "first" and len(queue()) == 1
    monkeypatch.setattr(settings, "REQUESTED_ONLY_LANGUAGES", ["spanish", "chinese (cantonese) - 廣東話"])
    assert newform.requested_mode_for("Spanish - español") == "only" and newform.requested_mode_for("Chinese (Cantonese) - 廣東話") == "only"
    assert newform.requested_mode_for("Vietnamese - Tiếng Việt") == "first" and newform.requested_mode_for("") == "first"
    res = send_broadcast(800001, "Sam Sample")
    assert res["mode"] == "only" and len(queue()) == 1, "nothing more is queued"
    assert send_broadcast(800001, "Sam Sample", "first")["mode"] == "first", "a choice made on the form stands"


# --- saved from the form ------------------------------------------------------------------------------------

def test_a_broadcast_scheduled_for_later_keeps_its_mode_and_then_runs_both_steps(appointment, boostlingo):
    from appointments.jobs import run_due_broadcasts
    from appointments.queue import schedule_broadcast
    sent = schedule_broadcast(800001, "1000000000001", "Mon Jan 7 · Spanish", fakes.ACCOUNT_NAME, future(5), "Sam Sample", mode="first")
    assert sent["mode"] == "first" and queue()[0]["mode"] == "first"
    done, = run_due_broadcasts(now=datetime.now(timezone.utc) + timedelta(hours=5, minutes=1))
    assert done["status"] == "sent" and invited(boostlingo) == [[11]]
    kinds = [(i.get("kind"), i["status"]) for i in queue()]
    assert kinds == [(None, "sent"), ("rest", "pending")], "the first step went out; everyone else waits two more hours"


def test_the_saved_page_honours_the_requested_interpreter(appointment, boostlingo, web):
    from appointments.saved import record_saved
    record_saved({"id": 800001, "number": "1000000000001", "account": fakes.ACCOUNT_NAME, "start": appointment["startTime"],
                  "subject": "Zoom for a meeting | Requested: Sam | Reminder Call Needed", "requested": "Sam Sample", "requested_mode": "only"})
    answer = web.post("/saved/broadcast", data={"id": "800001"}, headers={"Accept": "application/json"}).get_json()
    assert answer["ok"] and answer["mode"] == "only" and invited(boostlingo) == [[11]] and queue() == []


def test_an_older_saved_entry_goes_by_the_name_in_its_subject(appointment, boostlingo, web):
    from appointments.saved import record_saved
    record_saved({"id": 800001, "number": "1000000000001", "account": fakes.ACCOUNT_NAME, "start": appointment["startTime"],
                  "subject": "Zoom for a meeting | Requested: Robin Example | Reminder Call Needed"})
    answer = web.post("/saved/broadcast", data={"id": "800001"}, headers={"Accept": "application/json"}).get_json()
    assert answer["ok"] and answer["requested"] == "Robin Example" and answer["mode"] == "first" and invited(boostlingo) == [[14]]


def test_the_broadcasts_page_says_who_each_one_goes_to(appointment, boostlingo, web):
    from appointments.queue import schedule_broadcast
    from appointments.writes import send_broadcast
    send_broadcast(800001, "Sam Sample", "first", "Mon Jan 7 · Spanish")
    schedule_broadcast(800001, "1000000000001", "Tue Jan 8 · Spanish", fakes.ACCOUNT_NAME, future(5), "Robin Example", mode="only")
    schedule_broadcast(800001, "1000000000001", "Wed Jan 9 · Spanish", fakes.ACCOUNT_NAME, future(6))
    page = web.get("/broadcasts").get_data(as_text=True)
    assert "everyone else eligible, banned skipped (Sam Sample had it first)" in page
    assert "only Robin Example" in page and "everyone eligible, banned skipped" in page


# --- gender: a preferred gender first, a required one only ---------------------------------------------

def genders(boostlingo, **by_id):
    """Each interpreter's gender in their (made-up) profile: genders(boostlingo, i11="Female", i12="Male")."""
    for key, name in by_id.items():
        boostlingo.answer("GET", f"/api/web/profile/profile-details/{key[1:]}", {"requiredName": "Someone", "gender": {"id": 0, "name": name} if name else None})


def test_a_preferred_gender_is_invited_first_and_everyone_else_after_the_wait(appointment, boostlingo):
    from appointments.jobs import run_due_broadcasts
    from appointments.writes import send_broadcast
    from core.ids import FEMALE_PREFERRED
    appointment["genderPreferenceId"] = FEMALE_PREFERRED
    genders(boostlingo, i11="Female", i12="Male", i14="Female")
    before = datetime.now(timezone.utc)

    res = send_broadcast(800001)

    assert res["ok"] and invited(boostlingo) == [[11, 14]] and res["gender_first"] == "female"
    assert res["said"].startswith("Broadcast first to 2 female interpreters (1 banned skipped).") and "Everyone else eligible is invited at" in res["said"]
    item, = queue()
    assert (item["kind"], item["first"]) == ("rest", "Female interpreters")
    due = datetime.strptime(item["due"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    assert timedelta(hours=3) - timedelta(seconds=5) <= due - before <= timedelta(hours=3) + timedelta(seconds=5), "the same wait as a requested interpreter's"
    appointment.update(appointmentStateId=3, appointmentStateName="Broadcasted", interpreters=[{"id": 11}, {"id": 14}])
    done, = run_due_broadcasts(now=datetime.now(timezone.utc) + timedelta(hours=3, minutes=1))
    assert done["status"] == "sent" and invited(boostlingo)[-1] == [12]


def test_genders_are_read_once(appointment, boostlingo):
    from appointments.writes import send_broadcast
    from core.ids import MALE_PREFERRED
    appointment["genderPreferenceId"] = MALE_PREFERRED
    genders(boostlingo, i11="Female", i12="Male", i14="Female")
    send_broadcast(800001)
    send_broadcast(800001)
    reads = [path for method, path, q, body in boostlingo.asked if "profile-details" in path]
    assert sorted(reads) == ["/api/web/profile/profile-details/11", "/api/web/profile/profile-details/12", "/api/web/profile/profile-details/14"]


@pytest.mark.parametrize("by_id, sent, note", [
    (dict(i11="Male", i12="Male", i14="Male"), [11, 12, 14], ""),                                       # all of that gender: everyone at once
    (dict(i11="Male", i12="", i14="Male"), [11, 12, 14], "no female interpreter is eligible, so everyone was invited at once"),
])
def test_a_preferred_gender_nobody_or_everybody_has_goes_to_everyone_at_once(appointment, boostlingo, by_id, sent, note):
    from appointments.writes import send_broadcast
    from core.ids import FEMALE_PREFERRED
    appointment["genderPreferenceId"] = FEMALE_PREFERRED if note else 3
    genders(boostlingo, **by_id)
    res = send_broadcast(800001)
    assert invited(boostlingo) == [sent] and queue() == [] and "gender_first" not in res
    assert (note in res["said"]) if note else res["said"] == "Broadcast to 3 interpreters (1 banned skipped, 1 with a conflict at that time)."


def test_a_required_gender_leaves_the_other_one_out_now_and_after_a_requested_interpreter(appointment, boostlingo):
    from appointments.jobs import run_due_broadcasts
    from appointments.writes import send_broadcast
    from core.ids import MALE_ONLY
    appointment["genderPreferenceId"] = MALE_ONLY
    genders(boostlingo, i11="Female", i12="Male", i14="")
    res = send_broadcast(800001)
    assert invited(boostlingo) == [[12, 14]] and queue() == [], "a profile that names no gender stays: Boostlingo listed them"
    assert "1 of the other gender left out, as it is male only" in res["said"]

    send_broadcast(800001, "Sam Sample", "first")                        # requested by name: invited, whatever the gender
    assert invited(boostlingo)[-1] == [11]
    appointment.update(appointmentStateId=3, appointmentStateName="Broadcasted", interpreters=[{"id": 11}])
    done, = run_due_broadcasts(now=datetime.now(timezone.utc) + timedelta(hours=3, minutes=1))
    assert invited(boostlingo)[-1] == [12, 14] and "of the other gender left out" not in done["result"]["said"]


def test_a_queued_broadcast_with_a_preferred_gender_says_who_has_it_first():
    from appointments.writes import broadcast_words
    said = broadcast_words({"ok": True, "scheduled": True, "due": "Wed, Dec 16 · 8:00 AM", "requested": "", "gender_first": "male", "rest_hours": 6})
    assert said == ("Broadcast scheduled for Wed, Dec 16 · 8:00 AM, first to male interpreters; everyone else eligible 6 hours after that "
                    "(see Broadcasts in the header).")


# --- a requested interpreter picked in Boostlingo, spelling slips and all ------------------------------

PEOPLE = [{"id": 11, "requiredName": "Sam Sample", "isLocked": False}, {"id": 12, "requiredName": "Alex Example", "isLocked": False},
          {"id": 14, "requiredName": "Robin Example", "isLocked": False}, {"id": 15, "requiredName": "Robin Sample", "isLocked": False},
          {"id": 16, "requiredName": "Sam Old", "isLocked": True}, {"id": 17, "requiredName": "Pat Elsewhere", "isLocked": False}]


@pytest.fixture
def people(boostlingo):
    """IRCO's interpreters in the fake: everyone above, and Robin Example alone listed for language 35."""
    boostlingo.answer("GET", "/api/web/account/data", {"companyAccountId": 9100, "userAccountId": 1})
    boostlingo.answer("GET", "/api/web/company-users/users/9100",
                      lambda q, body: {"items": [p for p in PEOPLE if not q.get("language") or p["id"] == 14], "totalPages": 1})


def test_a_misspelled_name_finds_the_interpreter_by_id_and_the_broadcast_invites_exactly_them(appointment, boostlingo, people, web):
    from appointments.writes import send_broadcast
    found = web.get("/new/interpreters.json", query_string={"requested": "Sam Sampel or Robin", "lang_to": "35"}).get_json()
    assert found["ids"] == "11,14", "the close spelling is picked; of two Robins, the one listed for the language"
    assert "Sam Sample" in found["html"] and "Picked" in found["html"] and "Robin Example · Spanish" in found["html"]
    assert "Sam Old" not in found["html"], "a locked account is never offered"

    res = send_broadcast(800001, "Sam Sampel or Robin", "only", requested_ids=found["ids"])
    assert invited(boostlingo) == [[11, 14]] and res["names"] == ["Robin Example", "Sam Sample"] and res["unmatched"] == []


def test_a_pick_the_scheduler_made_stays_and_a_name_nobody_has_says_so(boostlingo, people, web):
    kept = web.get("/new/interpreters.json", query_string={"requested": "Robin", "ids": "15"}).get_json()
    assert kept["ids"] == "15" and "Picked" in kept["html"]
    unclear = web.get("/new/interpreters.json", query_string={"requested": "Robin"}).get_json()
    assert unclear["ids"] == "" and "Choose one" in unclear["html"] and "Choose who this is" in unclear["html"]
    nobody = web.get("/new/interpreters.json", query_string={"requested": "Zzyzx Qwerty"}).get_json()
    assert nobody["ids"] == "" and "Not in Boostlingo" in nobody["html"]
    assert web.get("/new/interpreters.json", query_string={"requested": ""}).get_json() == {"html": "", "ids": ""}


def test_a_picked_interpreter_not_eligible_for_the_appointment_is_named(appointment, boostlingo, people):
    from appointments.writes import send_broadcast
    res = send_broadcast(800001, "Pat Elsewhere", "only", requested_ids="17")
    assert not res["ok"] and invited(boostlingo) == [] and "Pat Elsewhere" in res["said"]


def test_without_picks_a_close_spelling_still_finds_one_on_the_eligible_list(appointment, boostlingo):
    from appointments.writes import send_broadcast
    res = send_broadcast(800001, "Robbin Exampel", "only")
    assert res["ok"] and invited(boostlingo) == [[14]]
    assert "matched by a close spelling: Robbin Exampel → Robin Example" in res["said"]


def test_picks_travel_with_a_queued_broadcast_and_a_saved_record(appointment, boostlingo, web):
    from appointments.jobs import run_due_broadcasts
    from appointments.queue import schedule_broadcast
    from appointments.saved import record_saved
    schedule_broadcast(800001, "1000000000001", "label", fakes.ACCOUNT_NAME, "2020-01-01T00:00:00Z", "Sammy", mode="only", requested_ids=[11])
    done, = run_due_broadcasts()
    assert done["status"] == "sent" and invited(boostlingo) == [[11]], "Sammy matches nobody by name; the pick is what counts"
    appointment.update(appointmentStateId=2, interpreters=[])
    record_saved({"id": 800001, "number": "1000000000001", "account": fakes.ACCOUNT_NAME, "start": appointment["startTime"],
                  "subject": "Zoom | Requested: Robin", "requested": "Robin", "requested_mode": "only", "requested_ids": "14"})
    answer = web.post("/saved/broadcast", data={"id": "800001"}, headers={"Accept": "application/json"}).get_json()
    assert answer["ok"] and invited(boostlingo)[-1] == [14]


def test_the_skill_can_ask_who_a_name_means(boostlingo, people, capsys):
    import intake
    assert intake.interpreter_info("Sam Sampel", "", boostlingo) == 0
    out = capsys.readouterr().out
    assert out.startswith("Sam Sampel: Sam Sample (picked)") and "Sam Old" not in out
    assert intake.interpreter_info("Robin", "", boostlingo) == 1
    assert "Robin: choose one below" in capsys.readouterr().out
