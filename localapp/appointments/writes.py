"""Everything that writes an appointment to Boostlingo: creating, broadcasting (inviting interpreters) and editing.

The client calls that write (save_appointment, broadcast, update_appointment, update_invoice_rate, and for a visit entered
afterwards complete, set_tags and upload_signature) are made from here, and from groups.py for a group's one-interpreter
offer. Each goes through Boostlingo._write, which a dry run stops.
"""

import json
from datetime import datetime, timedelta, timezone

from appointments.queue import schedule_broadcast
from appointments.saved import record_saved, saved_entries
from appointments.view import name_of, names
from appointments.watches import add_watch, odds_watch
from boostlingo import BoostlingoError
from core.audit import log_lookup
from core.ids import (ARCHIVED, COMPLETED, CONFIRMED_ON_IT, GENDER_ONLY, GENDER_PREFERRED, NEEDS_ATTENTION, NOT_BROADCAST, RATE_FIXED, RATE_PER_HOUR,
                      RATE_PER_MINUTE, ROUND_1_HR, ROUND_15_MIN, ROUND_30_MIN, SCHEDULED, SIGNATURE_FILE)
from core.text import SCHEDULING_CALL_MINUTES, is_scheduling_call, name_tokens, plural, text
from core.timefmt import DAY_TZ, fmt_time, parse_utc, zone
import checks
import interpreter_names
import newform
import services
from settings import appointment_url


def _id_in(body):
    """The new appointment's id, wherever Boostlingo's save response puts it."""
    if isinstance(body, bool):
        return None
    if isinstance(body, int):
        return body
    if isinstance(body, str) and body.strip().isdigit():
        return int(body.strip())
    if isinstance(body, list) and body:
        return _id_in(body[0])
    if isinstance(body, dict):
        for key in ("id", "appointmentId", "appointmentID", "Id"):
            if isinstance(body.get(key), int) and not isinstance(body.get(key), bool):
                return body[key]
        for key in ("appointment", "result", "data", "item", "model", "value", "appointments"):
            found = _id_in(body.get(key))
            if found:
                return found
    return None


def _find_saved(payload: dict) -> dict | None:
    """The appointment just created, found by its start time and account when the response gave no id."""
    start = parse_utc(payload.get("startTime"))
    if not start:
        return None
    try:
        rows = services.client.appointments_between((start - timedelta(minutes=1)).isoformat(), (start + timedelta(minutes=1)).isoformat())
    except BoostlingoError:
        return None
    wanted_start = start.strftime("%Y-%m-%dT%H:%M")
    # list rows name the client account companyId/companyName and the subject title
    hits = [r for r in rows if str(r.get("startTime") or "")[:16] == wanted_start
            and (r.get("companyId") == payload.get("clientCompanyId")
                 or text(r.get("companyName")) == text(payload.get("clientCompanyName")))]
    if payload.get("subject"):
        narrower = [r for r in hits if text(r.get("title")) == text(payload.get("subject"))]
        hits = narrower or hits
    hits.sort(key=lambda r: r.get("id") or 0, reverse=True)  # the newest first
    return hits[0] if hits else None


def refusal_text(body) -> str:
    """Boostlingo's validation messages as a sentence, from the shapes it uses:
    {"global": ["..."]}, {"errors": {"field": ["..."]}}, {"message": "..."} or plain text."""
    def lines(d: dict) -> list[str]:
        out = []
        for key, val in d.items():
            label = "" if key in ("global", "errors", "message", "title", "error", "detail") else f"{key}: "
            if isinstance(val, list):
                out.append(label + "; ".join(str(x) for x in val))
            elif isinstance(val, dict):
                out.extend(lines(val))
            elif isinstance(val, str) and val.strip():
                out.append(label + val.strip())
        return out
    if isinstance(body, dict):
        return " ".join(lines(body)) or str(body)[:300]
    if isinstance(body, list):
        return "; ".join(str(x) for x in body)[:300]
    return str(body or "")[:300]


def match_interpreters(items: list[dict], requested: str, ids=None) -> tuple[list[dict], list[str], list[str]]:
    """(roster entries, names nobody matched, names matched by a near spelling) for the requested interpreters.

    ids: the interpreters picked on the New appointment page, by Boostlingo id: exactly those, and a picked one who
    isn't on this appointment's eligible list is named as not matched. Without ids, by name: every word of the name is
    a word of theirs, or starts one ("Shayma" finds "Shayma Al-Rashid", "J. Lopez" finds "Jose Lopez"); a name that
    finds nobody that way gets the one interpreter whose name is clearly closest ("Shaima" finds "Shayma Example"),
    as interpreter_names decides. A placeholder (interpreter_names.PLACEHOLDERS) is found only when a name is its own
    in full, by id or by name."""
    if ids:
        wanted = set(interpreter_names.ids_of(ids))
        found = [i for i in items if i.get("id") in wanted and (not _placeholder(i) or _asked(requested, i))]
        missing = wanted - {i.get("id") for i in found}
        known = {i["id"]: text(i.get("requiredName")) for i in items if i.get("id") in missing}   # a placeholder not asked for in full
        if missing - set(known):
            try:
                known = {**{p["id"]: p["name"] for p in services.client.interpreters()}, **known}
            except BoostlingoError:
                pass
        return found, [known.get(m) or f"interpreter {m}" for m in sorted(missing)], []
    found, unmatched, guessed = [], [], []
    for name in interpreter_names.split_names(requested):
        want = name_tokens(name)
        pool = [i for i in items if not _placeholder(i) or _asked(name, i)]
        hits = [i for i in pool if want and all(any(h == w or h.startswith(w) and len(w) >= 3 for h in name_tokens(i.get("requiredName"))) for w in want)]
        if not hits:
            near, = interpreter_names.match(name, [{"id": i.get("id"), "name": text(i.get("requiredName"))} for i in pool])
            hits = [i for i in pool if near["picked"] and i.get("id") == near["picked"]]
            guessed += [f"{name} → {text(i.get('requiredName'))}" for i in hits]
        if not hits:
            unmatched.append(name)
        for i in hits:
            if i not in found:
                found.append(i)
    return found, unmatched, guessed


def excluded_for(appointment_id) -> tuple[str, list[int]]:
    """The interpreters never to invite to an appointment created from here ("Don't invite" on the New appointment
    page): (the names as written, the Boostlingo ids picked for them), as kept with its record in saved.jsonl."""
    entry = next((e for e in saved_entries() if str(e.get("id")) == str(appointment_id)), None) if appointment_id else None
    return (text(entry.get("excluded")), interpreter_names.ids_of(entry.get("excluded_ids"))) if entry else ("", [])


def _left_out(items: list[dict], excluded: str, excluded_ids) -> tuple[list[dict], list[str]]:
    """(the roster without the interpreters not to invite, their names): those picked by id, and those the names find
    as a requested name would (a close spelling included: better one too few invited than the wrong one)."""
    if not excluded and not excluded_ids:
        return items, []
    ids = set(interpreter_names.ids_of(excluded_ids or []))
    if excluded:
        ids |= {i["id"] for i in match_interpreters(items, excluded)[0]}
    out = [i for i in items if i.get("id") in ids]
    return [i for i in items if i.get("id") not in ids], sorted(text(i.get("requiredName")) for i in out)


def _resolve_excluded(appointment_id, excluded, excluded_ids) -> tuple[str, list[int]]:
    """The given Don't invite list, or (None for both) the one saved with the appointment."""
    if excluded is None and excluded_ids is None:
        return excluded_for(appointment_id)
    return text(excluded), interpreter_names.ids_of(excluded_ids or [])


def _placeholder(i: dict) -> bool:
    return interpreter_names.is_placeholder(i.get("requiredName"), i.get("id"))


def _asked(requested: str, i: dict) -> bool:
    """Whether the Requested interpreter entry (or one name of it) asks for this placeholder."""
    return interpreter_names.asks_for(requested, i.get("requiredName"), i.get("id"))


def _eligible(items: list[dict], skip: set | None = None) -> tuple[list[dict], list[dict], bool]:
    """(eligible, banned, broadcast_only): banned interpreters (blacklisted for the account) left out; when the account
    has broadcast-only rules (whitelisted interpreters), only those, as the rule intends. skip: ids already invited."""
    banned = [i for i in items if i.get("blacklisted")]
    allowed = [i for i in items if not i.get("blacklisted")]
    only = [i for i in allowed if i.get("whitelisted")]
    return [i for i in (only or allowed) if i.get("id") not in (skip or set())], banned, bool(only)


def _everyone(items: list[dict], skip: set | None = None) -> tuple[list[dict], list[dict], bool]:
    """(chosen, banned, broadcast_only): everyone on the roster a broadcast goes to (_eligible), placeholders
    (interpreter_names.PLACEHOLDERS) left out: they are invited only when requested by name."""
    eligible, banned, broadcast_only = _eligible(items, skip)
    return [i for i in eligible if not _placeholder(i)], banned, broadcast_only


def held_back(items: list[dict], skip: set | None = None) -> list[str]:
    """The names of the placeholders a broadcast to everyone eligible leaves out."""
    return sorted({text(i.get("requiredName")) or interpreter_names.PLACEHOLDERS[0] for i in _eligible(items, skip)[0] if _placeholder(i)})


def only_placeholder(held: list[str], others: bool = False) -> str:
    """The sentence for a broadcast that found nobody eligible but a placeholder."""
    return (f"Nobody {'else ' if others else ''}is eligible but {' and '.join(held)}, a placeholder that is never broadcast to without your say, "
            f"so nobody {'else ' if others else ''}was invited. If this is one of its special cases, invite it in Boostlingo "
            "(or name it in Requested interpreter when saving); otherwise check the booking's language and type.")


def _gender_split(items: list[dict], gender: str) -> tuple[list[dict], list[dict], list[dict]] | None:
    """(of that gender, of the other, not known) by each interpreter's Boostlingo profile; None when the profiles
    couldn't be read."""
    try:
        genders = services.client.interpreter_genders([i["id"] for i in items])
    except BoostlingoError:
        return None
    same = [i for i in items if genders.get(i["id"]) == gender]
    other = [i for i in items if genders.get(i["id"]) and genders.get(i["id"]) != gender]
    return same, other, [i for i in items if not genders.get(i["id"])]


def _only_gender(items: list[dict], a: dict | None) -> tuple[list[dict], int]:
    """For a Male Only or Female Only appointment: the interpreters left once those whose profile names the other
    gender are taken out, and how many were. One whose profile names none stays: Boostlingo listed them as eligible."""
    gender = GENDER_ONLY.get((a or {}).get("genderPreferenceId"))
    split = _gender_split(items, gender) if gender and items else None
    if split is None:
        return items, 0
    other = {i["id"] for i in split[1]}
    return [i for i in items if i["id"] not in other], len(other)


def _label_of(a: dict) -> str:
    """An appointment as the Broadcasts page lists it: when, and the language."""
    start = parse_utc(a.get("startTime"))
    try:
        language = name_of(names(services.client.dictionaries(), "languages"), a.get("languageToId"))
    except BoostlingoError:
        language = ""
    return " · ".join(t for t in (fmt_time(start, zone(a.get("timezone"))) if start else "", language) if t)


def _after_that(res: dict) -> str:
    """When everyone else follows a queued first broadcast: "everyone else eligible 3 hours after that"."""
    return ("everyone else eligible "
            + (f"{newform.hours_text(res['rest_hours'])} after that" if res.get("rest_hours") else "some hours after that, the sooner the sooner it starts")
            + (f", held to {newform.BROADCAST_HOUR}:00 AM since that falls at night" if res.get("rest_morning") else ""))


def broadcast_words(res: dict) -> str:
    """What a broadcast came to, in a sentence or two, the same on every page that shows one."""
    rest = res.get("rest") or {}
    later = ""
    if rest.get("scheduled"):
        later = f" Everyone else eligible is invited at {rest['due']}, unless someone takes it first or you cancel that on Broadcasts."
    elif rest.get("now"):
        later = (f" It starts within {newform.hours_text(rest.get('hours') or newform.requested_first_hours(None))}, so everyone else eligible was invited at once: "
                 f"{plural(rest.get('sent', 0), 'interpreter')}." if rest.get("ok") else f" Everyone else was not invited: {rest.get('error', 'Boostlingo refused it.')}")
    if not res.get("ok"):
        return (res.get("error") or "Boostlingo refused it.") + later
    if res.get("scheduled"):
        who = ""
        if res.get("kind") == "rest":
            who = ", to everyone else eligible"
        elif res.get("requested"):
            who = f", only to {res['requested']}" if res.get("mode") == "only" else f", first to {res['requested']}; {_after_that(res)}"
        elif res.get("gender_first"):
            who = f", first to {res['gender_first']} interpreters; {_after_that(res)}"
        return f"Broadcast scheduled for {res['due']}{who} (see Broadcasts in the header)."
    if res.get("requested"):
        said = f"Broadcast {'only' if res.get('mode') == 'only' else 'first'} to {', '.join(res.get('names') or [])}"
        notes = []
        if res.get("unmatched"):
            notes.append("not found: " + ", ".join(res["unmatched"]))
        if res.get("guessed"):
            notes.append("matched by a close spelling: " + ", ".join(res["guessed"]))
        if res.get("banned_invited"):
            notes.append("banned for this account, invited because requested: " + ", ".join(res["banned_invited"]))
        if res.get("banned_refused"):
            notes.append("banned for this account, and Boostlingo would not invite: " + ", ".join(res["banned_refused"]))
        if res.get("left_out"):
            notes.append("not invited, as Don't invite says: " + ", ".join(res["left_out"]))
        return said + (f" ({'; '.join(notes)})" if notes else "") + "." + later
    extra = []
    if res.get("banned"):
        extra.append(f"{res['banned']} banned skipped")
    if res.get("broadcast_only"):
        extra.append("broadcast-only rule applied")
    if res.get("conflicts"):
        extra.append(f"{res['conflicts']} with a conflict at that time")
    if res.get("other_gender"):
        extra.append(f"{res['other_gender']} of the other gender left out, as it is {res['gender_only']} only")
    if res.get("left_out"):
        extra.append("not invited, as Don't invite says: " + " and ".join(res["left_out"]))
    if res.get("gender_note"):
        extra.append(res["gender_note"])
    extras = f" ({'; '.join(extra) if res.get('gender_note') else ', '.join(extra)})" if extra else ""
    if res.get("gender_first"):
        return f"Broadcast first to {plural(res.get('sent', 0), res['gender_first'] + ' interpreter')}" + extras + "." + later
    who = "the rest: " if res.get("rest_of") else ""
    return f"Broadcast to {who}{plural(res.get('sent', 0), 'interpreter')}" + extras + "." + later


def send_broadcast(appointment_id: int, requested: str = "", mode: str = "", label: str = "", requested_ids=None,
                   excluded: str | None = None, excluded_ids=None) -> dict:
    """Invite interpreters to an appointment. Returns what happened, for the page ("said" is the sentence).

    Nobody requested: everyone Boostlingo lists as eligible, except the banned ones (blacklisted for the account).
    When the account has broadcast-only rules (whitelisted interpreters), only those are invited, as the rule
    intends. Interpreters with a conflict at that time are invited like Boostlingo's own "select all" does; they can
    decline.

    A requested interpreter (a name or several): the ones whose Boostlingo name matches are invited, banned for the
    account or not, because the requester asked for them. mode says what the others get:
      "only"   nobody else is invited;
      "first"  everyone else eligible is invited later (a queued broadcast, shown on the Broadcasts page, which is
               dropped if the appointment has been taken by then): newform.requested_first_hours, from 1 hour for a
               same-day appointment to a day for one a week or more ahead; at once when it starts before that;
      ""       the appointment's language decides (newform.requested_mode_for).
    A name nobody matches invites nobody now, so it can be sorted out in Boostlingo rather than broadcast to the
    wrong people; with "first" the others still follow at their time. requested_ids: the interpreters picked for those
    names on the New appointment page, invited by id rather than by name (match_interpreters).

    excluded, excluded_ids: the Don't invite list (names, picked ids), never invited in any step, requested or not;
    both None (the usual) reads the one saved with the appointment (excluded_for)."""
    excluded, excluded_ids = _resolve_excluded(appointment_id, excluded, excluded_ids)
    res = _broadcast(appointment_id, text(requested), mode, label, interpreter_names.ids_of(requested_ids or []), excluded, excluded_ids)
    return {**res, "said": broadcast_words(res)}


def _broadcast(appointment_id: int, requested: str, mode: str, label: str, requested_ids: list[int], excluded: str = "",
               excluded_ids=None) -> dict:
    try:
        roster = services.client.eligible_interpreters(appointment_id)
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read the eligible interpreters: {exc}"}
    items, left_out = _left_out(roster.get("items") or [], excluded, excluded_ids)
    if left_out:
        log_lookup(f"broadcast:{appointment_id}", f"{len(left_out)} left out as Don't invite says")
    if not requested:
        try:
            a = services.client.appointment(int(appointment_id))
        except BoostlingoError:
            a = {}   # its gender preference unknown: everyone eligible, as Boostlingo lists them
        chosen, banned, broadcast_only = _everyone(items)
        chosen, other_gender = _only_gender(chosen, a)
        # A preferred gender is invited first, and everyone else later, as for a requested interpreter
        preferred, first, gender_note = GENDER_PREFERRED.get(a.get("genderPreferenceId")), chosen, ""
        if preferred and chosen:
            split = _gender_split(chosen, preferred)
            if split is None:
                gender_note = f"couldn't read the interpreters' genders, so everyone was invited at once, {preferred} preferred or not"
            elif not split[0]:
                gender_note = f"no {preferred} interpreter is eligible, so everyone was invited at once"
            elif len(split[0]) < len(chosen):
                first = split[0]
        result = {"sent": len(first), "banned": len(banned), "conflicts": sum(1 for i in first if i.get("unavailable")),
                  "broadcast_only": broadcast_only, "names": sorted(text(i.get("requiredName")) for i in first),
                  "other_gender": other_gender, "gender_only": GENDER_ONLY.get(a.get("genderPreferenceId"), ""), "gender_note": gender_note,
                  "left_out": left_out, **({"gender_first": preferred} if first is not chosen else {})}
        chosen = first
        if not chosen:
            held = held_back(items)
            if held and not other_gender:   # the placeholder is all there is: flagged, not broadcast to
                log_lookup(f"broadcast:{appointment_id}", "only a placeholder eligible")
                return {**result, "ok": False, "only_placeholder": held, "error": only_placeholder(held)}
            log_lookup(f"broadcast:{appointment_id}", "nobody eligible")
            return {**result, "ok": False, "error": "Boostlingo lists no eligible interpreter to broadcast to"
                    + (f" ({len(banned)} banned)" if banned else "") + "."}
        try:
            status, body = services.client.broadcast(appointment_id, [i["id"] for i in chosen])
        except BoostlingoError as exc:
            return {**result, "ok": False, "error": str(exc)}
        if status != 200:
            log_lookup(f"broadcast:{appointment_id}", f"HTTP {status}")
            return {**result, "ok": False, "error": f"Boostlingo answered HTTP {status}. {refusal_text(body)}".strip()}
        log_lookup(f"broadcast:{appointment_id}", f"sent to {len(chosen)}" + (f" {preferred}, first" if result.get("gender_first") else "")
                   + f"; {len(banned)} banned skipped" + (f"; {other_gender} of the other gender left out" if other_gender else ""))
        if result.get("gender_first"):
            result["rest"] = _rest_after(appointment_id, a, f"{preferred.capitalize()} interpreters", label, {i["id"] for i in chosen}, excluded, excluded_ids)
        return {**result, "ok": True}

    # A requested interpreter
    try:
        a = services.client.appointment(int(appointment_id))
    except BoostlingoError as exc:
        return {"ok": False, "requested": requested, "error": f"Couldn't read the appointment in Boostlingo: {exc}"}
    if mode not in newform.REQUESTED_MODES:
        try:
            language = name_of(names(services.client.dictionaries(), "languages"), a.get("languageToId"))
        except BoostlingoError:
            language = ""
        mode = newform.requested_mode_for(language)
    wanted, unmatched, guessed = match_interpreters(items, requested, requested_ids)
    banned = [i for i in wanted if i.get("blacklisted")]
    result = {"sent": len(wanted), "banned": 0, "conflicts": sum(1 for i in wanted if i.get("unavailable")), "broadcast_only": False,
              "names": sorted(text(i.get("requiredName")) for i in wanted), "requested": requested, "mode": mode, "unmatched": unmatched,
              "guessed": guessed, "left_out": left_out,
              "banned_invited": sorted(text(i.get("requiredName")) for i in banned)}
    if not wanted:
        log_lookup(f"broadcast:{appointment_id}", f"nobody eligible for requested {requested!r}")
        error = f"Requested interpreter: {', '.join(unmatched) or requested} isn't in Boostlingo's eligible list for this appointment; "
        if mode == "only":
            return {**result, "ok": False, "error": error + "nobody was invited. Check the name, or broadcast from Boostlingo."}
        return {**result, "ok": False, "error": error + "nobody was invited yet. Check the name, or invite them in Boostlingo.",
                "rest": _rest_after(appointment_id, a, requested, label, set(), excluded, excluded_ids)}
    try:
        status, body = services.client.broadcast(appointment_id, [i["id"] for i in wanted])
        if status != 200 and banned and len(banned) < len(wanted):
            # Boostlingo would not take a list with a banned interpreter on it: the others requested still get it
            kept = [i for i in wanted if not i.get("blacklisted")]
            status, body = services.client.broadcast(appointment_id, [i["id"] for i in kept])
            if status == 200:
                result.update(sent=len(kept), names=sorted(text(i.get("requiredName")) for i in kept), banned_invited=[],
                              banned_refused=sorted(text(i.get("requiredName")) for i in banned),
                              conflicts=sum(1 for i in kept if i.get("unavailable")))
                wanted = kept
    except BoostlingoError as exc:
        return {**result, "ok": False, "error": str(exc)}
    if status != 200:
        log_lookup(f"broadcast:{appointment_id}", f"HTTP {status} for requested {requested!r}")
        why = " The requested interpreter is banned for this account, and Boostlingo would not invite them." if banned else ""
        return {**result, "ok": False, "error": f"Boostlingo answered HTTP {status}. {refusal_text(body)}".strip() + why}
    log_lookup(f"broadcast:{appointment_id}", f"sent {mode} to {len(wanted)}; requested {requested!r}"
               + (f"; {len(result['banned_invited'])} of them banned for the account" if result["banned_invited"] else ""))
    if mode == "first":
        result["rest"] = _rest_after(appointment_id, a, requested, label, {i["id"] for i in wanted}, excluded, excluded_ids)
    return {**result, "ok": True}


def _rest_after(appointment_id: int, a: dict, first: str, label: str, invited: set, excluded: str = "", excluded_ids=None) -> dict:
    """After a requested interpreter was invited first: queue everyone else for later, the further ahead the
    appointment the later, and not at night (newform.rest_due). An appointment that starts before then can't wait, so
    the others are invited at once. A queued one reads the Don't invite list saved with the appointment when it goes."""
    start = parse_utc(a.get("startTime"))
    rest = newform.rest_due(start, datetime.now(timezone.utc), text(a.get("timezone")))
    hours, due = rest["hours"], rest["due"]
    if start and start <= due:
        return {**send_rest(appointment_id, a, invited, excluded, excluded_ids or []), "now": True, "hours": hours}
    return {**schedule_broadcast(appointment_id, text(a.get("accountUniqueId")), label or _label_of(a), text(a.get("clientCompanyName")),
                                 due.strftime("%Y-%m-%dT%H:%M:%SZ"), kind="rest", first=first), "hours": hours, "morning": rest["morning"]}


def still_to_invite(appointment: dict, roster: dict, invited: set | None = None, excluded: str | None = None,
                    excluded_ids=None) -> tuple[list[dict], list[dict], bool, int]:
    """Who "everyone else eligible" is for an appointment: (chosen, banned, broadcast_only, other_gender). Everyone on its
    eligible roster that is not on the appointment already nor in `invited`, banned ones left out, a broadcast-only rule
    kept, the Don't invite list left out (both None: the one saved with it), and the other gender left out when one is
    required. Reads nothing but interpreters' genders, when it must."""
    already = {i.get("id") for i in appointment.get("interpreters") or [] if isinstance(i, dict)} | (invited or set())
    excluded, excluded_ids = _resolve_excluded(appointment.get("id"), excluded, excluded_ids)
    chosen, banned, broadcast_only = _everyone(_left_out(roster.get("items") or [], excluded, excluded_ids)[0], already)
    chosen, other_gender = _only_gender(chosen, appointment)
    return chosen, banned, broadcast_only, other_gender


def send_rest(appointment_id: int, appointment: dict | None = None, invited: set | None = None, excluded: str | None = None,
              excluded_ids=None) -> dict:
    """The second step of "requested first": invite everyone eligible who has not been invited yet (banned ones left
    out, a broadcast-only rule kept, the Don't invite list left out). appointment: its record, when the caller has just
    read it; invited: ids to leave out besides the interpreters already on the appointment; excluded, excluded_ids:
    as send_broadcast."""
    excluded, excluded_ids = _resolve_excluded(appointment_id, excluded, excluded_ids)
    try:
        a = appointment if appointment is not None else services.client.appointment(int(appointment_id))
        roster = services.client.eligible_interpreters(appointment_id)
    except BoostlingoError as exc:
        res = {"ok": False, "rest_of": True, "error": f"Couldn't read the appointment or its eligible interpreters: {exc}"}
        return {**res, "said": broadcast_words(res)}
    chosen, banned, broadcast_only, other_gender = still_to_invite(a, roster, invited, excluded, excluded_ids)
    left_out = _left_out(roster.get("items") or [], excluded, excluded_ids)[1]
    res = {"sent": len(chosen), "banned": len(banned), "conflicts": sum(1 for i in chosen if i.get("unavailable")), "broadcast_only": broadcast_only,
           "names": sorted(text(i.get("requiredName")) for i in chosen), "rest_of": True, "left_out": left_out,
           "other_gender": other_gender, "gender_only": GENDER_ONLY.get(a.get("genderPreferenceId"), "")}
    if not chosen:
        already = {i.get("id") for i in a.get("interpreters") or [] if isinstance(i, dict)} | (invited or set())
        held = held_back(roster.get("items") or [], already)
        if held and not other_gender:
            res.update(ok=False, only_placeholder=held, error=only_placeholder(held, others=True))
            log_lookup(f"broadcast:{appointment_id}", "the rest: only a placeholder eligible")
            return {**res, "said": broadcast_words(res)}
        res.update(ok=False, error="Nobody else is eligible for it: everyone Boostlingo lists has been invited already" + (f" ({len(banned)} banned)" if banned else "") + ".")
        log_lookup(f"broadcast:{appointment_id}", "the rest: nobody else eligible")
        return {**res, "said": broadcast_words(res)}
    try:
        status, body = services.client.broadcast(appointment_id, [i["id"] for i in chosen])
    except BoostlingoError as exc:
        res.update(ok=False, error=str(exc))
        return {**res, "said": broadcast_words(res)}
    if status != 200:
        log_lookup(f"broadcast:{appointment_id}", f"the rest: HTTP {status}")
        res.update(ok=False, error=f"Boostlingo answered HTTP {status}. {refusal_text(body)}".strip())
        return {**res, "said": broadcast_words(res)}
    log_lookup(f"broadcast:{appointment_id}", f"the rest: sent to {len(chosen)}; {len(banned)} banned skipped")
    res["ok"] = True
    return {**res, "said": broadcast_words(res)}


# --- Before saving: who a broadcast would go to -------------------------------------------------------------------
# Boostlingo lists who is eligible only for an appointment that exists (its own form shows nobody before saving). The
# latest booking on the same account, in the same language and way (onsite, video, phone), stands in for it: its
# eligible list leaves out whoever is on it already, so they are added back, as invited (not banned).

SIMILAR_DAYS = 14   # the bookings looked at: this many days either side of today, so the interpreters are today's


def similar_booking(payload: dict) -> tuple[dict | None, bool]:
    """(a list row, whether it is on the payload's account): of the bookings within SIMILAR_DAYS of today in the
    payload's language and translation type, the latest on its account, else the latest on any; else (None, False)."""
    now = datetime.now(timezone.utc)
    rows = [r for r in services.client.appointments_between((now - timedelta(days=SIMILAR_DAYS)).isoformat(), (now + timedelta(days=SIMILAR_DAYS)).isoformat())
            if r.get("id") and r.get("languageToId") == payload.get("languageToId") and r.get("translationTypeId") == payload.get("translationTypeId")]
    own = [r for r in rows if r.get("companyId") == payload.get("clientCompanyId")]
    pick = own or rows
    return (max(pick, key=lambda r: str(r.get("startTime") or "")) if pick else None), bool(own)


def eligible_pool(appointment_id: int, own_account: bool = True) -> list[dict]:
    """Everyone eligible for an existing appointment, those already on it included, as roster entries. own_account
    False: it stands in for another account's booking, so its account's bans and broadcast-only rule are dropped."""
    roster = services.client.eligible_interpreters(appointment_id)
    items = list(roster.get("items") or [])
    listed = {i.get("id") for i in items}
    rule = bool(roster.get("whitelisted"))   # under a broadcast-only rule, those invited were its interpreters
    on_it = services.client.appointment(int(appointment_id)).get("interpreters") or []
    items += [{"id": i["id"], "requiredName": text(i.get("name")), "blacklisted": False, "whitelisted": rule, "unavailable": False}
              for i in on_it if isinstance(i, dict) and i.get("id") and i["id"] not in listed]
    return items if own_account else [{**i, "blacklisted": False, "whitelisted": False} for i in items]


def preview_broadcast(payload: dict, requested: str = "", mode: str = "", requested_ids=None, excluded: str = "", excluded_ids=None) -> dict:
    """How many interpreters a broadcast of this payload would invite, worked out like send_broadcast does, from a
    similar booking's eligible list (similar_booking), the Don't invite list left out. Reads only. Returns {"ok",
    "level": "" or "warn", "said", "now", "later", "basis": the booking's number or ""}."""
    try:
        row, own_account = similar_booking(payload)
        items = eligible_pool(row["id"], own_account) if row else None
    except BoostlingoError as exc:
        return {"ok": False, "level": "warn", "said": f"Couldn't work out who it would go to: {exc}", "now": None, "later": None, "basis": ""}
    if items is None:
        try:
            lang = name_of(names(services.client.dictionaries(), "languages"), payload.get("languageToId")).split(" - ")[0]
            listed = [p for p in services.client.interpreters(payload.get("languageToId")) if not interpreter_names.is_placeholder(p["name"], p["id"])]
        except BoostlingoError:
            lang, listed = "", []
        return {"ok": True, "level": "", "now": None, "later": None, "basis": "",
                "said": ("Boostlingo lists who is eligible only once an appointment exists, and there is no booking in this language "
                         "and type to go by. " + (f"{plural(len(listed), 'interpreter')} {'is' if len(listed) == 1 else 'are'} "
                         f"listed for {lang}; it goes to those of them Boostlingo allows for this account and type." if listed else ""))}
    items, left_out = _left_out(items, excluded, excluded_ids)
    never = f"; never {' or '.join(left_out)}, as Don't invite says" if left_out else ""
    basis = text(row.get("accountUniqueId"))
    going_by = (f"going by {basis}, the latest booking on this account in this language and type" if own_account
                else f"going by {basis}, the latest booking in this language and type, on another account: this account's banned "
                     "interpreters and broadcast-only rule aren't known, so it may be fewer")
    if requested:
        wanted, unmatched, _ = match_interpreters(items, requested, interpreter_names.ids_of(requested_ids or []))
        rest = []
        if mode != "only":
            rest, _, _ = _everyone(items, {i["id"] for i in wanted})
            rest, _ = _only_gender(rest, payload)
        who = ", ".join(sorted(text(i.get("requiredName")) for i in wanted))
        if not wanted:
            said = (f"{', '.join(unmatched) or requested} isn't on the eligible list ({going_by}), so nobody would be invited"
                    + ("." if mode == "only" else f" at first; about {plural(len(rest), 'more interpreter')} later."))
            return {"ok": True, "level": "warn", "said": said, "now": 0, "later": len(rest), "basis": basis}
        said = f"{'Only ' if mode == 'only' else ''}{who}" + ("" if mode == "only" else f" first, then about {plural(len(rest), 'more interpreter')} later")
        return {"ok": True, "level": "warn" if unmatched else "", "now": len(wanted), "later": len(rest), "basis": basis,
                "said": said + (f"; not found: {', '.join(unmatched)}" if unmatched else "") + f"{never} ({going_by})."}
    chosen, banned, broadcast_only = _everyone(items)
    chosen, other_gender = _only_gender(chosen, payload)
    held = held_back(items)
    if not chosen:
        said = (f"Nobody is eligible but {' and '.join(held)}, a placeholder that is never broadcast to without your say, so nobody would be invited"
                if held and not other_gender else "Nobody would be invited: no interpreter is eligible")
        return {"ok": True, "level": "warn", "said": f"{said}{never} ({going_by}).", "now": 0, "later": 0, "basis": basis}
    preferred, first = GENDER_PREFERRED.get(payload.get("genderPreferenceId")), chosen
    if preferred:
        split = _gender_split(chosen, preferred)
        if split and split[0] and len(split[0]) < len(chosen):
            first = split[0]
    extra = [f"{len(banned)} banned left out"] if banned else []
    if broadcast_only:
        extra.append("broadcast-only rule")
    if other_gender:
        extra.append(f"{other_gender} of the other gender left out")
    if held:
        extra.append(f"{' and '.join(held)} left out")
    if left_out:
        extra.append(f"never {' or '.join(left_out)}, as Don't invite says")
    said = (f"About {plural(len(first), preferred + ' interpreter')} first, then {len(chosen) - len(first)} more later"
            if first is not chosen else f"About {plural(len(chosen), 'interpreter')}")
    return {"ok": True, "level": "", "now": len(first), "later": len(chosen) - len(first), "basis": basis,
            "said": said + (f" ({', '.join(extra)})" if extra else "") + f", {going_by}."}


def _saved_result(n: int, label: str, status: int, body, payload: dict | None = None, broadcast: bool = False, requested: str = "",
                  broadcast_at: str | None = None, mode: str = "", requested_ids=None, local_notes: str = "", excluded: str = "",
                  excluded_ids=None) -> dict:
    """What one save attempt came to, for the page. With broadcast, the new appointment is also
    broadcast to its eligible interpreters, and the result says to how many. requested, mode, requested_ids, excluded,
    excluded_ids: see send_broadcast; the Don't invite list is kept with the saved record, so every later broadcast of it
    leaves them out too. local_notes: the form's Local notes, kept in the saved record only (never sent)."""
    ids = interpreter_names.ids_of(requested_ids or []) if requested else []
    excluded = text(excluded).strip()
    not_ids = interpreter_names.ids_of(excluded_ids or []) if excluded else []
    if status == 200:
        shape = sorted(body.keys())[:12] if isinstance(body, dict) else type(body).__name__
        saved_id = _id_in(body)
        number = str(body.get("accountUniqueId") or "") if isinstance(body, dict) else ""
        if not saved_id and payload:  # the response didn't say: look the new appointment up
            found = _find_saved(payload)
            if found:
                saved_id = found.get("id")
                number = str(found.get("accountUniqueId") or "")
        if saved_id and not number:
            try:
                full = services.client.appointment(saved_id)
                number = str(full.get("accountUniqueId") or "")
            except BoostlingoError:
                pass
        url = appointment_url(number)
        log_lookup(f"save:{saved_id or '?'}", f"saved; response {json.dumps(shape)}")
        p = payload or {}
        start = parse_utc(p.get("startTime"))
        date = start.astimezone(zone(p.get("timezone"))).strftime("%m/%d/%Y") if start else ""
        try:
            language = name_of(names(services.client.dictionaries(), "languages"), p.get("languageToId"))
        except BoostlingoError:
            language = ""
        if requested and mode not in newform.REQUESTED_MODES:   # the language decides, here, so the page and the queue can say which
            mode = newform.requested_mode_for(language)
        sent = None
        if broadcast and not saved_id:
            sent = {"ok": False, "error": "Boostlingo didn't say which id it got, so it wasn't broadcast; broadcast it there."}
        elif broadcast and broadcast_at:
            sent = schedule_broadcast(saved_id, number, label, text(p.get("clientCompanyName")), broadcast_at, requested, mode=mode if requested else "",
                                      requested_ids=ids)
            preferred = None if requested else GENDER_PREFERRED.get(p.get("genderPreferenceId"))
            if (requested and mode == "first") or preferred:   # how long the first ones will have it, counted from that broadcast
                rest = newform.rest_due(parse_utc(p.get("startTime")), parse_utc(broadcast_at), text(p.get("timezone")))
                sent.update(rest_hours=rest["hours"], rest_morning=rest["morning"], **({"gender_first": preferred} if preferred else {}))
            sent["said"] = broadcast_words(sent)
        elif broadcast:   # the saved record isn't written yet: the Don't invite list goes along by hand
            sent = send_broadcast(saved_id, requested, mode, label, ids, excluded, not_ids)
        billing = None
        if is_scheduling_call(p.get("subject")):   # billed and paid for 15 minutes: the account's side now, the interpreter's once someone accepts
            if not saved_id:
                billing = {"ok": False, "said": "Boostlingo didn't say which id it got, so the 15-minute billing wasn't set; set it from the appointment's Details page."}
            elif int(saved_id) < 0:
                billing = {"ok": True, "said": f"Billing would be set to {SCHEDULING_CALL_MINUTES} min for the account (dry run: not sent)."}
            else:
                billing = short_call_billing(int(saved_id))
                # the interpreter who takes it gets the call's details by email, and their pay set to 15 minutes: the Watches page says when
                add_watch({"id": saved_id, "accountUniqueId": number, "subject": p.get("subject"), "clientCompanyName": p.get("clientCompanyName"),
                           "startTime": p.get("startTime"), "endTime": p.get("endTime"), "timezone": p.get("timezone")},
                          "confirmed", purpose="scheduling_call")
                billing["said"] += " Watched until an interpreter confirms (see Watches)."
        follow_up = None
        if checks.is_odds_account(p.get("clientCompanyName")):   # the ODDS form goes to the interpreter the business day before
            if not saved_id:
                follow_up = {"ok": False, "said": "ODHS ODDS: Boostlingo didn't say which id it got, so no ODDS form reminder was added; add one on Watches."}
            elif int(saved_id) < 0:
                follow_up = {"ok": True, "said": "ODHS ODDS: an ODDS form reminder would be added on Watches (dry run: not added)."}
            else:
                w = odds_watch({"id": saved_id, "accountUniqueId": number, "subject": p.get("subject"), "clientCompanyName": p.get("clientCompanyName"),
                                "startTime": p.get("startTime"), "endTime": p.get("endTime"), "timezone": p.get("timezone")})
                at = parse_utc(w.get("remind_at"))
                follow_up = {"ok": True, "said": "ODHS ODDS: on Watches " + (f"from {fmt_time(at, DAY_TZ)}" if at else "the business day before")
                                                 + ", to email the ODDS form to the interpreter who confirmed."}
        record_saved({"saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "id": saved_id, "number": number,
                      "account": text(p.get("clientCompanyName")), "start": p.get("startTime"), "end": p.get("endTime"),
                      "timezone": p.get("timezone"), "subject": text(p.get("subject")), "language": language,
                      "boostlingo_url": url,
                      **({"local_notes": local_notes.strip()} if local_notes.strip() else {}),
                      **({"requested": requested, "requested_mode": mode} if requested else {}),
                      **({"requested_ids": interpreter_names.ids_text(ids)} if ids else {}),
                      **({"excluded": excluded, **({"excluded_ids": interpreter_names.ids_text(not_ids)} if not_ids else {})} if excluded else {}),
                      **({"broadcast": sent.get("sent", 0) if sent.get("ok") and not sent.get("scheduled") else 0, "broadcast_error": sent.get("error", ""),
                          **({"broadcast_scheduled": sent["due_iso"]} if sent.get("scheduled") else {})} if sent else {})})
        return {"n": n, "label": label, "ok": True, "id": saved_id, "number": number, "date": date, "boostlingo_url": url,
                "note": "" if number else "Created, but Boostlingo didn't say which number it got; find it in Day view.",
                **({"broadcast": sent} if sent else {}), **({"billing": billing} if billing else {}), **({"follow_up": follow_up} if follow_up else {})}
    detail = refusal_text(body)
    log_lookup(f"save:{n}", f"HTTP {status} {detail[:120]} payload={json.dumps(payload or {}, ensure_ascii=False)}")
    return {"n": n, "label": label, "ok": False, "status": status, "error": f"Boostlingo answered HTTP {status}. {detail}".strip()}


def save_all(payloads: list[dict], labels: list[str], broadcast: bool = False, requested: str = "", broadcast_at: str | None = None,
             mode: str = "", requested_ids=None, local_notes: str = "", excluded: str = "", excluded_ids=None) -> list[dict]:
    """Create each appointment and, with broadcast, invite interpreters to it (now, or queued for broadcast_at).
    requested: the interpreter(s) asked for by name; mode: "first", "only" or "" for the language's usual; requested_ids:
    the Boostlingo interpreters picked for those names (send_broadcast); local_notes: kept with each saved record;
    excluded, excluded_ids: the Don't invite list, left out of the broadcast and kept with each saved record."""
    results = []
    for n, (payload, label) in enumerate(zip(payloads, labels), start=1):
        try:
            status, body = services.client.save_appointment(payload)
        except BoostlingoError as exc:
            results.append({"n": n, "label": label, "ok": False, "error": str(exc)})
            continue
        results.append(_saved_result(n, label, status, body, payload, broadcast, requested, broadcast_at, mode, requested_ids, local_notes,
                                     excluded, excluded_ids))
    return results


def edit_fields(appointment_id: int, _initials: bool = False, **changes) -> tuple[dict, int]:
    """Change fields of an appointment (subject=..., description=...) the way Boostlingo's Update Appointment
    form does: read the form's model, post it back with the changes, read the appointment again and say what
    Boostlingo now shows, flagging anything else that moved. Interpreters and invitees are untouched by that
    payload; a confirmed interpreter may get Boostlingo's usual change notice. Only an appointment that is
    still Draft, New, Broadcasted, Confirm Interpreters or Scheduled is changed. Returns (answer, HTTP code)."""
    try:
        before = services.client.appointment(int(appointment_id))
        model = services.client.edit_model(int(appointment_id))
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read the appointment in Boostlingo: {exc}"}, 502
    if before.get("appointmentStateId") not in NEEDS_ATTENTION | {SCHEDULED}:
        return {"ok": False, "error": f"It is {text(before.get('appointmentStateName')) or 'past'} in Boostlingo; change it there if it still should be."}, 200
    wanted = {k: v for k, v in changes.items() if text(v).strip() != text(model.get(k)).strip()}   # ids compare as text too
    custom: dict = {}
    if _initials:   # the account's "Scheduler's Initial" question gets this scheduler's initials, as the New appointment form does
        fid = services.client.custom_field_id(model.get("clientCompanyId"), "scheduler") if model.get("clientCompanyId") else None
        current = next((f.get("value") for f in model.get("fieldData") or [] if isinstance(f, dict) and f.get("fieldId") == fid), None)
        if fid and text(current).strip() != newform.SCHEDULER_INITIALS:
            custom[fid] = newform.SCHEDULER_INITIALS
    if not wanted and not custom:
        return {"ok": True, "unchanged": True, **{k: text(model.get(k)) for k in changes}}, 200
    try:
        status, body = services.client.update_appointment(services.client.edit_payload(model, fields=custom, **wanted))
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc)}, 502
    if status != 200:
        log_lookup(f"edit:{appointment_id}", f"{', '.join(wanted)} edit HTTP {status}")
        return {"ok": False, "error": f"Boostlingo answered HTTP {status}. {refusal_text(body)}".strip()}, 502
    try:
        after = services.client.appointment(int(appointment_id))
    except BoostlingoError:
        after = {}
    skip = {"edited", "isRevised", "revisedByAdmin", "appointmentStateUpdatedDate", "timeInAppointmentState", "actions",
            "actionLink", "validationMessage", "hiddenFieldIds", "customForm"} | set(changes)
    moved = sorted(k for k in set(before) | set(after) if k not in skip and before.get(k) != after.get(k)) if after else []
    log_lookup(f"edit:{appointment_id}", f"changed {', '.join(list(wanted) + (['initials'] if custom else []))}" + (f"; also moved: {', '.join(moved)}" if moved else ""))
    return {"ok": True, "initials": bool(custom), **{k: (text(after.get(k)) if after else wanted.get(k, text(model.get(k)))) for k in changes},
            "state": text(after.get("appointmentStateName")), "interpreters": len(after.get("interpreters") or []), "moved": moved,
            **({"warning": "Boostlingo also changed: " + ", ".join(moved)} if moved else {})}, 200


def _short_rate(rate: dict, minutes: int) -> dict | None:
    """The rate with a minimum of `minutes` (in the rate's own unit) and rounding no coarser than 15 minutes, or
    None when it already is so, or is a fixed fee that has no minimum to change."""
    unit = rate.get("rateTimeUnitId")
    if unit not in (RATE_PER_HOUR, RATE_PER_MINUTE):
        return None
    minimum = minutes / 60 if unit == RATE_PER_HOUR else minutes
    rounding = ROUND_15_MIN if rate.get("rateRoundingRuleId") in (ROUND_30_MIN, ROUND_1_HR) else rate.get("rateRoundingRuleId")
    if rate.get("minimum") == minimum and rounding == rate.get("rateRoundingRuleId"):
        return None
    return {**rate, "minimum": minimum, "rateRoundingRuleId": rounding}


def short_call_billing(appointment_id: int, minutes: int = SCHEDULING_CALL_MINUTES) -> dict:
    """Bill the account and pay each interpreter on the appointment for `minutes` (a scheduling call's 15): on each
    of its invoice rates the minimum becomes 15 minutes and rounding of 30 minutes or an hour becomes 15 minutes, the
    rate itself unchanged, as the Invoice tab's rate dialog does it. An interpreter's invoice exists only once
    someone is on the appointment, so before that only the account's is changed and `waiting` says so. The invoice
    is read again afterwards and each change checked. Returns {"ok", "changed", "unchanged", "errors", "waiting", "said"}."""
    client = services.client
    try:
        inv = client.invoice(int(appointment_id))
    except BoostlingoError as exc:
        return {"ok": False, "changed": [], "unchanged": [], "errors": [f"Couldn't read the invoice: {exc}"], "waiting": False,
                "said": f"Billing not changed: couldn't read the invoice ({exc})."}
    options = inv.get("expenseSettings") or {}
    parties = [("account", None, (inv["clientInvoice"].get("rate") or {}))]
    parties += [(text(i.get("requiredName")) or "interpreter", i.get("appointmentInterpreterId"), i.get("rate") or {})
                for i in inv.get("interpreterInvoices") or [] if isinstance(i, dict) and i.get("appointmentInterpreterId")]
    changed, unchanged, errors, wanted = [], [], [], {}
    for who, aiid, rate in parties:
        new = _short_rate(rate, minutes)
        if new is None:
            (errors if rate.get("rateTimeUnitId") == RATE_FIXED else unchanged).append(
                f"{who}: a fixed fee, change it in Boostlingo" if rate.get("rateTimeUnitId") == RATE_FIXED else who)
            continue
        try:
            status, body = client.update_invoice_rate(int(appointment_id), new, options.get("scheduledCallClientPaymentOption"),
                                                      options.get("scheduledCallInterpreterPaymentOption"), aiid)
        except BoostlingoError as exc:
            errors.append(f"{who}: {exc}")
            continue
        if status != 200:
            errors.append(f"{who}: Boostlingo answered HTTP {status}. {refusal_text(body)}".strip())
            continue
        changed.append(who)
        wanted[aiid] = (who, new["minimum"], new["rateRoundingRuleId"])
    if wanted and not getattr(client, "dry_run", False):   # read it back: a write Boostlingo took but didn't apply is caught here
        try:
            after = client.invoice(int(appointment_id))
            now = {None: after["clientInvoice"].get("rate") or {}}
            now.update({i.get("appointmentInterpreterId"): i.get("rate") or {} for i in after.get("interpreterInvoices") or [] if isinstance(i, dict)})
            for aiid, (who, minimum, rounding) in wanted.items():
                got = now.get(aiid) or {}
                if got.get("minimum") != minimum or got.get("rateRoundingRuleId") != rounding:
                    changed.remove(who)
                    errors.append(f"{who}: Boostlingo took the change but the invoice still shows minimum {got.get('minimum')}")
        except BoostlingoError as exc:
            errors.append(f"Changed, but couldn't read the invoice again to check: {exc}")
    waiting = not inv.get("interpreterInvoices")
    log_lookup(f"billing:{appointment_id}", f"{minutes} min: changed {', '.join(changed) or 'nothing'}"
               + (f"; already so: {', '.join(unchanged)}" if unchanged else "") + (f"; errors: {'; '.join(errors)}" if errors else ""))
    said = []
    if changed:
        said.append(f"Billing set to {minutes} min for " + " and ".join(changed) + ("" if not getattr(client, "dry_run", False) else " (dry run: not sent)"))
    if unchanged:
        said.append(" and ".join(unchanged).capitalize() + f" already at {minutes} min")
    if waiting:
        said.append(f"the interpreter's pay is set to {minutes} min once someone accepts")
    if errors:
        said.append("not changed: " + "; ".join(errors))
    return {"ok": not errors, "changed": changed, "unchanged": unchanged, "errors": errors, "waiting": waiting,
            "said": ". ".join(s[0].upper() + s[1:] for s in said) + "."}


def edit_unit(appointment_id: int, unit: str) -> tuple[dict, int]:
    """Write an apartment, unit, suite or room into the second line of an appointment's address, the way Boostlingo's
    Update Appointment form does (edit_fields says how such an edit is posted and what it leaves alone). That line is
    the only place Boostlingo keeps a unit. Only an appointment with an address and nothing in the line yet is
    changed: one that already has something there is left as it is, and the answer says what it holds. The
    appointment is read again afterwards: the answer is what Boostlingo now shows, it fails when the line did not
    take, and it flags anything else that moved. Returns (answer, HTTP code)."""
    unit = " ".join(str(unit or "").split())
    if not unit:
        return {"ok": False, "error": "Type the apartment, unit, suite or room first."}, 400
    try:
        before = services.client.appointment(int(appointment_id))
        model = services.client.edit_model(int(appointment_id))
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read the appointment in Boostlingo: {exc}"}, 502
    if before.get("appointmentStateId") not in NEEDS_ATTENTION | {SCHEDULED}:
        return {"ok": False, "error": f"It is {text(before.get('appointmentStateName')) or 'past'} in Boostlingo; change it there if it still should be."}, 200
    location = model.get("location") or {}
    if not location:
        return {"ok": False, "error": "It has no address in Boostlingo, so there is no second line to fill."}, 200
    current = text(location.get("addressLine2"))
    if current:   # someone has put a unit in since: theirs stands
        same = current.lower() == unit.lower()
        return {"ok": True, "unchanged": True, "unit": current,
                **({} if same else {"warning": f"Boostlingo already has “{current}” in that line; left as it is."})}, 200
    try:
        status, body = services.client.update_appointment(services.client.edit_payload(model, location={**location, "addressLine2": unit}))
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc)}, 502
    if status != 200:
        log_lookup(f"edit:{appointment_id}", f"address second line edit HTTP {status}")
        return {"ok": False, "error": f"Boostlingo answered HTTP {status}. {refusal_text(body)}".strip()}, 502
    try:
        after = services.client.appointment(int(appointment_id))
    except BoostlingoError:
        after = {}
    skip = {"edited", "isRevised", "revisedByAdmin", "appointmentStateUpdatedDate", "timeInAppointmentState", "actions",
            "actionLink", "validationMessage", "hiddenFieldIds", "customForm", "location"}
    moved = sorted(k for k in set(before) | set(after) if k not in skip and before.get(k) != after.get(k)) if after else []
    was, now = before.get("location") or {}, after.get("location") or {}
    # the place itself must be the same one; the display texts change, because Boostlingo writes the unit into them
    moved += [f"location.{k}" for k in ("addressLine1", "city", "state", "zipCode", "placeId", "latitude", "longitude", "companyAccountLocationId")
              if after and was.get(k) != now.get(k)]
    log_lookup(f"edit:{appointment_id}", "changed the address's second line" + (f"; also moved: {', '.join(moved)}" if moved else ""))
    saved = text(now.get("addressLine2")) if after else unit
    if after and saved.lower() != unit.lower():
        return {"ok": False, "moved": moved,
                "error": "Boostlingo took the change, but its address " + (f"shows “{saved}” in the second line" if saved else "still has no second line")
                         + ". Put the unit in there by hand."}, 502
    return {"ok": True, "unit": saved, "state": text(after.get("appointmentStateName")), "interpreters": len(after.get("interpreters") or []),
            "moved": moved, **({"warning": "Boostlingo also changed: " + ", ".join(moved)} if moved else {})}, 200


def broadcast_if_new(appointment_id: int, where: str, requested: str = "", mode: str = "", requested_ids=None) -> tuple[dict, int]:
    """Read the appointment in Boostlingo and broadcast it only when it is still New (or Draft approval) with
    nobody invited and a start in the future; otherwise say what Boostlingo shows ("already": True). With
    requested (the name given when it was saved, or the names in the subject's "Requested: ..."), the matching
    interpreters are invited first or only, as send_broadcast says. Returns (answer, HTTP code)."""
    try:
        a = services.client.appointment(int(appointment_id))
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read the appointment in Boostlingo: {exc}"}, 502
    state_name = text(a.get("appointmentStateName")) or "unknown"
    invited = [i for i in a.get("interpreters") or [] if isinstance(i, dict)]
    start = parse_utc(a.get("startTime"))
    if a.get("appointmentStateId") not in NOT_BROADCAST or invited:
        who = f"{len(invited)} interpreter{'' if len(invited) == 1 else 's'} on it" if invited else "nobody invited"
        log_lookup(f"broadcast:{appointment_id}", f"not sent from {where}: {state_name}, {who}")
        return {"ok": False, "already": True, "state": state_name, "invited": len(invited),
                "error": f"Already handled in Boostlingo: it is {state_name} with {who}. Nothing was sent."}, 200
    if start and start <= datetime.now(timezone.utc):
        return {"ok": False, "already": True, "state": state_name, "invited": 0, "error": "That appointment has already started. Nothing was sent."}, 200
    res = send_broadcast(int(appointment_id), requested, mode, requested_ids=requested_ids if requested else None)
    return {**res, "state": state_name}, 200 if res.get("ok") else 502


# --- A visit entered afterwards (walk-in forms) -------------------------------------------------------------
# Five steps, each one write and then the read that shows Boostlingo took it: a step counts only when the appointment
# reads back as it should. Each step first looks at what is already there, so doing one again changes nothing. The
# order, and stopping at the first step that fails, is appointments/walkins.py's. Every answer is {"ok": True, "said"}
# or {"ok": False, "error"}; "dry" marks a step of a dry run, where nothing was sent and nothing could be read back.

def _made_up(appointment_id) -> bool:
    """An appointment only a dry run made (an id below zero): Boostlingo knows nothing of it."""
    return isinstance(appointment_id, int) and not isinstance(appointment_id, bool) and appointment_id < 0


def _refused(status: int, body) -> dict:
    return {"ok": False, "error": f"Boostlingo answered HTTP {status}. {refusal_text(body)}".strip()}


def _on_it(record: dict) -> list[dict]:
    return [i for i in record.get("interpreters") or [] if isinstance(i, dict) and i.get("id")]


def _confirmed(i: dict) -> bool:
    return isinstance(i.get("status"), dict) and i["status"].get("id") == CONFIRMED_ON_IT


def filed_as_past(appointment_id: int) -> dict:
    """Whether Boostlingo holds the appointment as Archived, which is how it files one created for a time gone by."""
    if _made_up(appointment_id):
        return {"ok": True, "dry": True, "said": "Would be filed as Archived (dry run: nothing to read)."}
    try:
        record = services.client.appointment(int(appointment_id))
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Couldn't read it back from Boostlingo: {exc}"}
    if record.get("appointmentStateId") == ARCHIVED:
        return {"ok": True, "said": "Boostlingo filed it as Archived."}
    return {"ok": False, "error": f"Boostlingo filed it as {text(record.get('appointmentStateName')) or 'something else'}, not Archived, so nothing "
                                  "more was done to it. Look at it in Boostlingo."}


def create_past(payload: dict, label: str = "") -> dict:
    """Create the appointment for a visit that has happened (the same request New appointment sends) and find it by the
    number Boostlingo answers with, never by time and account, which two walk-ins can share. It must read back as
    Archived. The answer carries "id" and "number" as soon as they are known, also when a later check fails, and
    "unsure" when the request may or may not have reached Boostlingo."""
    try:
        status, body = services.client.save_appointment(payload)
    except BoostlingoError as exc:
        return {"ok": False, "unsure": True, "error": f"{exc} It may or may not have been created: look for it in Boostlingo before trying again."}
    if status != 200:
        log_lookup("walk-in:create", f"HTTP {status} {refusal_text(body)[:120]}")
        return _refused(status, body)
    number = str(body.get("accountUniqueId") or "") if isinstance(body, dict) else ""
    saved_id = _id_in(body)
    start = parse_utc(payload.get("startTime"))
    date = start.astimezone(zone(payload.get("timezone"))).strftime("%m/%d/%Y") if start else ""
    if _made_up(saved_id):
        return {"ok": True, "dry": True, "id": saved_id, "number": number, "date": date, "said": f"Would be created ({number}; dry run: not sent)."}
    if not number:
        return {"ok": False, "unsure": True, "error": "Boostlingo created it but didn't say which number it got. Find it in Boostlingo and finish it there."}
    found = adopt(number)
    if found.get("id"):
        record_saved({"saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "id": found["id"], "number": number,
                      "account": text(payload.get("clientCompanyName")), "start": payload.get("startTime"), "end": payload.get("endTime"),
                      "timezone": payload.get("timezone"), "subject": text(payload.get("subject")), "language": "",
                      "boostlingo_url": appointment_url(number)})
    log_lookup(f"walk-in:{found.get('id') or '?'}", f"created {number}{'' if found.get('ok') else ': ' + found.get('error', '')[:80]}")
    return {**found, "number": number, "date": date, "boostlingo_url": appointment_url(number),
            **({"said": f"Created as {number}. {found['said']}"} if found.get("ok") else {})}


def adopt(number: str) -> dict:
    """Find an appointment by its number and check it is filed as Archived: after a create, and when a sheet's
    appointment was created earlier (or by hand) and only its number is known."""
    try:
        record = services.client.find_appointment(str(number))
    except BoostlingoError as exc:
        return {"ok": False, "error": f"Created as {number}, but couldn't read it back from Boostlingo: {exc}"}
    if not record or not record.get("id"):
        return {"ok": False, "error": f"Boostlingo has no appointment {number} to read back."}
    return {**filed_as_past(int(record["id"])), "id": int(record["id"])}


def put_on(appointment_id: int, interpreter_id: int, name: str = "") -> dict:
    """Put one interpreter on a past appointment: the request that offers a booking, which Boostlingo confirms at once
    when the time has gone by. Only someone Boostlingo lists for the appointment as it stands (its language and service
    type); "not_listed" says they are not. Nobody else is ever put on it. Read back: they are on it, Confirmed."""
    who = name or "The interpreter"
    if _made_up(appointment_id):
        try:
            services.client.broadcast(appointment_id, [int(interpreter_id)])
        except BoostlingoError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "dry": True, "said": f"{who} would be put on it (dry run: not sent, and the list they must be on was not read)."}
    try:
        record = services.client.appointment(int(appointment_id))
        others = [i for i in _on_it(record) if i["id"] != int(interpreter_id)]
        mine = next((i for i in _on_it(record) if i["id"] == int(interpreter_id)), None)
        if others:
            return {"ok": False, "error": f"Someone else is already on it ({plural(len(others), 'interpreter')}). Look at it in Boostlingo."}
        if mine and _confirmed(mine):
            return {"ok": True, "said": f"{who} is on it, Confirmed."}
        if not mine:
            roster = services.client.eligible_interpreters(int(appointment_id))
            listed = next((i for i in roster["items"] if i.get("id") == int(interpreter_id)), None)
            if not listed:
                return {"ok": False, "not_listed": True, "error": f"{who} is not on Boostlingo's list for this appointment as it stands."}
            if listed.get("blacklisted"):
                return {"ok": False, "error": f"{who} is marked as not to be used for this account, so they were not put on it."}
            status, body = services.client.broadcast(int(appointment_id), [int(interpreter_id)])
            if status != 200:
                return _refused(status, body)
            mine = next((i for i in _on_it(services.client.appointment(int(appointment_id))) if i["id"] == int(interpreter_id)), None)
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc)}
    if not mine:
        return {"ok": False, "error": f"Boostlingo took the request, but {who} is not on the appointment. Look at it in Boostlingo."}
    if not _confirmed(mine):
        status_name = text((mine.get("status") or {}).get("name")) or "not confirmed"
        return {"ok": False, "error": f"{who} is on it as {status_name}, not Confirmed. Confirm them in Boostlingo, then continue."}
    log_lookup(f"walk-in:{appointment_id}", "interpreter put on it")
    return {"ok": True, "said": f"{who} is on it, Confirmed."}


def mark_completed(appointment_id: int) -> dict:
    """Move a past appointment from Archived to Completed, once an interpreter is confirmed on it. Read back: Completed."""
    if _made_up(appointment_id):
        try:
            services.client.complete(appointment_id)
        except BoostlingoError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "dry": True, "said": "Would be marked Completed (dry run: not sent)."}
    try:
        record = services.client.appointment(int(appointment_id))
        if record.get("appointmentStateId") != COMPLETED:
            if record.get("appointmentStateId") != ARCHIVED:
                return {"ok": False, "error": f"It is {text(record.get('appointmentStateName')) or 'in another state'} in Boostlingo, not Archived, "
                                              "so it was not marked Completed. Look at it there."}
            if not any(_confirmed(i) for i in _on_it(record)):
                return {"ok": False, "error": "No interpreter is confirmed on it yet, so it was not marked Completed."}
            status, body = services.client.complete(int(appointment_id))
            if status != 200:
                return _refused(status, body)
            record = services.client.appointment(int(appointment_id))
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc)}
    if record.get("appointmentStateId") != COMPLETED:
        return {"ok": False, "error": f"Boostlingo took the request, but the appointment is still {text(record.get('appointmentStateName')) or 'not Completed'}."}
    log_lookup(f"walk-in:{appointment_id}", "completed")
    return {"ok": True, "said": "Completed."}


def attach_signature(appointment_id: int, filename: str, data: bytes, content_type: str = "") -> dict:
    """Upload the signed sheet to the appointment's Signature section under `filename`. An appointment that already
    has a signature file is left alone: the same name counts as done, another name stops the step. Read back: the file
    is listed."""
    if _made_up(appointment_id):
        try:
            services.client.upload_signature(appointment_id, filename, data, content_type)
        except BoostlingoError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "dry": True, "file": filename, "said": f"{filename} would be uploaded as its signature (dry run: not sent)."}

    def signatures() -> list[dict]:
        return [f for f in services.client.files(int(appointment_id)) if f.get("fileType") == SIGNATURE_FILE]
    try:
        have = signatures()
        if not have:
            if not data:
                return {"ok": False, "error": "The sheet's file is no longer here to upload."}
            status, body = services.client.upload_signature(int(appointment_id), filename, data, content_type)
            if status != 200:
                return _refused(status, body)
            have = signatures()
        elif not any(text(f.get("filename")) == filename for f in have):
            return {"ok": False, "error": f"It already has a signature file ({text(have[0].get('filename')) or 'unnamed'}), so {filename} was not uploaded. "
                                          "Look at it in Boostlingo."}
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc)}
    if not any(text(f.get("filename")) == filename for f in have):
        return {"ok": False, "error": f"Boostlingo took the upload, but {filename} is not among the appointment's files."}
    log_lookup(f"walk-in:{appointment_id}", "signature uploaded")
    return {"ok": True, "file": filename, "said": f"{filename} is on it as its signature."}


def add_tag(appointment_id: int, tag_name: str, account_id: int | None = None) -> dict:
    """Give the appointment the tag of this name, found in Boostlingo's own list, beside any tags it already has.
    Read back: the appointment carries it."""
    wanted = text(tag_name).strip().lower()

    def carries(record: dict) -> bool:
        return any(isinstance(t, dict) and text(t.get("name")).strip().lower() == wanted for t in record.get("tags") or [])
    try:
        tag = next((t for t in services.client.tags(account_id) if text(t.get("name")).strip().lower() == wanted), None)
        if not tag:
            return {"ok": False, "error": f"Boostlingo has no tag named {tag_name} for this account."}
        if _made_up(appointment_id):
            services.client.set_tags(appointment_id, [tag["id"]])
            return {"ok": True, "dry": True, "said": f"The {tag_name} tag would be added (dry run: not sent)."}
        record = services.client.appointment(int(appointment_id))
        if not carries(record):
            have = [t["id"] for t in record.get("tags") or [] if isinstance(t, dict) and t.get("id")]
            status, body = services.client.set_tags(int(appointment_id), have + [tag["id"]])
            if status != 200:
                return _refused(status, body)
            record = services.client.appointment(int(appointment_id))
    except BoostlingoError as exc:
        return {"ok": False, "error": str(exc)}
    if not carries(record):
        return {"ok": False, "error": f"Boostlingo took the request, but the appointment does not carry the {tag_name} tag."}
    log_lookup(f"walk-in:{appointment_id}", f"tag {tag_name}")
    return {"ok": True, "said": f"Tagged {tag_name}."}
