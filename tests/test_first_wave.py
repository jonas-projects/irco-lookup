"""The Day view flags a broadcast that went to a first group only (the requested interpreter, or the preferred gender),
when nobody in it has accepted for longer than the app would wait before inviting everyone else, fewer than half the
eligible interpreters have it, and nothing is queued."""

import json

import fakes

START, END = "2030-01-07T17:00:00Z", "2030-01-07T18:00:00Z"   # far ahead: the wait before the rest is 24 hours


def broadcast_row(in_state="P2D", **changes):
    return fakes.list_row(800001, 1000000000001, START, END, state=3, timeInAppointmentState=in_state, **changes)


def answer_record(boostlingo, invited_ids, gender=5):
    boostlingo.answer("GET", "/api/web/appointment/appointment", {
        "id": 800001, "genderPreferenceId": gender,
        "interpreters": [{"id": i, "name": None, "status": {"id": 2, "name": "Invited"}} for i in invited_ids]})


def answer_roster(boostlingo, ids):
    boostlingo.answer("GET", "/api/web/appointment/interpreters", {
        "items": [{"id": i, "requiredName": f"Interpreter {i}", "blacklisted": False, "whitelisted": False} for i in ids],
        "totalItems": len(ids)})


def test_a_requested_interpreter_who_never_answered_is_flagged(web, boostlingo):
    boostlingo.day = [broadcast_row()]
    answer_record(boostlingo, [1])
    answer_roster(boostlingo, [2, 3])
    page = web.get("/day?date=2030-01-07").get_data(as_text=True)
    assert ("Only 1 interpreter was invited, 2 days ago, and nobody has accepted. 2 other eligible interpreters haven&#39;t been invited."
            in page)
    assert ">Not sent to all<" in page
    assert boostlingo.writes == []


def test_a_preferred_gender_that_nobody_took_is_flagged(web, boostlingo):
    boostlingo.day = [broadcast_row()]
    answer_record(boostlingo, [1, 2, 3], gender=4)   # female preferred
    answer_roster(boostlingo, [4, 5, 6, 7])
    page = web.get("/day?date=2030-01-07").get_data(as_text=True)
    assert "Only female interpreters were invited (3), 2 days ago, and nobody has accepted. 4 other eligible interpreters" in page


def test_no_flag_when_everyone_else_is_queued(web, boostlingo, home):
    (home / "broadcasts.json").write_text(json.dumps([{"id": "800001-1", "appointment_id": 800001, "status": "pending",
                                                        "due": "2030-01-06T17:00:00Z", "kind": "rest"}]), encoding="utf-8")
    boostlingo.day = [broadcast_row()]
    page = web.get("/day?date=2030-01-07").get_data(as_text=True)
    assert "Not sent to all" not in page
    assert "/api/web/appointment/interpreters" not in boostlingo.paths_asked()


def test_no_flag_when_everyone_eligible_has_it(web, boostlingo):
    boostlingo.day = [broadcast_row()]
    answer_record(boostlingo, [1, 2])
    answer_roster(boostlingo, [1, 2])   # the roster lists the ones on it too: nobody is left
    assert "Not sent to all" not in web.get("/day?date=2030-01-07").get_data(as_text=True)


def test_no_flag_when_half_the_team_or_more_was_invited(web, boostlingo):
    boostlingo.day = [broadcast_row()]
    answer_record(boostlingo, list(range(1, 14)))    # 13 invited
    answer_roster(boostlingo, [14, 15, 16])          # 3 not: most of the team has seen it
    assert "Not sent to all" not in web.get("/day?date=2030-01-07").get_data(as_text=True)


def test_nothing_is_read_before_the_wait_is_over(web, boostlingo):
    boostlingo.day = [broadcast_row(in_state="PT5H")]   # five hours of a 24-hour wait
    page = web.get("/day?date=2030-01-07").get_data(as_text=True)
    assert "Not sent to all" not in page
    assert "/api/web/appointment/appointment" not in boostlingo.paths_asked()
