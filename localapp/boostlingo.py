"""Boostlingo client for IRCO's scheduling system.

Uses the same API as the web app at https://irco.interpretmanager.com (see
the Boostlingo API Reference doc). Signs in with your own login; the token is
kept in memory only.

These methods write: save_appointment (create), update_appointment (edit),
broadcast (invite interpreters), update_invoice_rate (billing) and, for a visit
entered afterwards, complete, set_tags and upload_signature. All of them go
through _write, and nothing else does. Everything else reads, including the
searches that are sent as POST.

Dry run: with IRCO_TOOLS_DRY_RUN set (or dry_run=True), _write sends nothing.
It keeps what would have been sent and answers as Boostlingo answers a success,
so a development copy can go through a save without creating anything.
"""

import collections
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests

from core.ids import ADD_INTERPRETERS, MARK_COMPLETED, SIGNATURE_FILE

TIMEOUT = 30  # seconds
DICTIONARY_MAX_AGE = 6 * 3600  # re-read lookup lists (languages etc.) every 6 hours
ACCOUNT_MAX_AGE = 5 * 60       # an account's form, settings and requesters, while the New appointment page is in use


class BoostlingoError(Exception):
    pass


def dry_run_asked() -> bool:
    """Whether IRCO_TOOLS_DRY_RUN asks for a dry run: any value except none, 0, no, false or off."""
    return (os.environ.get("IRCO_TOOLS_DRY_RUN") or "").strip().lower() not in ("", "0", "no", "false", "off")


class Boostlingo:
    def __init__(self, base_url: str, email: str, password: str, dry_run: bool | None = None, dry_log: str | Path | None = None):
        """dry_run: send no write (see _write); left out, IRCO_TOOLS_DRY_RUN decides, so every client made in a
        development copy is dry however it was made. dry_log: a file that gets one line per write not sent."""
        self.dry_run = dry_run_asked() if dry_run is None else bool(dry_run)
        self.dry_log = Path(dry_log) if dry_log else None
        self.dry_writes: collections.deque[dict] = collections.deque(maxlen=200)   # the latest writes not sent
        self._dry_count = 0
        self._dry_lock = threading.Lock()
        if self.dry_run and self.dry_log:   # carry on counting where this folder's file ends, so a made-up id isn't given twice
            try:
                with self.dry_log.open(encoding="utf-8") as f:
                    self._dry_count = sum(1 for _ in f)
            except OSError:
                pass
        self.base_url = base_url.rstrip("/")
        self.email = email
        self.password = password
        self._token = None
        self._token_expires = 0.0
        self._dicts = None
        self._dicts_at = 0.0
        self._cache: dict[str, tuple[float, object]] = {}  # other slow-changing lookups, by name
        self._genders: dict[int, str] = {}                  # interpreters' genders by id, read once each
        self._lock = threading.Lock()

    # --- sign-in and requests -----------------------------------------------------

    def _sign_in(self) -> None:
        if not self.email or not self.password:
            raise BoostlingoError("Add BOOSTLINGO_EMAIL and BOOSTLINGO_PASSWORD to the project's .env file.")
        try:
            resp = requests.post(f"{self.base_url}/api/web/account/signin",
                                 json={"email": self.email, "password": self.password}, timeout=TIMEOUT)
        except requests.RequestException as exc:
            raise BoostlingoError(f"Couldn't reach Boostlingo ({type(exc).__name__}). Check the internet connection.")
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if not isinstance(data, dict):
            data = {}
        if resp.status_code != 200 or not data.get("token"):
            raise BoostlingoError(f"Boostlingo sign-in failed (HTTP {resp.status_code}). Check the login in .env.")
        self._token = data["token"]
        try:
            expires = datetime.fromisoformat(data["expiresAt"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError, AttributeError):
            expires = time.time() + 3600
        self._token_expires = expires - 300  # renew 5 minutes early

    def _token_now(self) -> str:
        with self._lock:
            if not self._token or time.time() > self._token_expires:
                self._sign_in()
            return self._token

    def _request(self, method: str, path: str, q: dict | None = None, body: dict | None = None):
        if self.dry_run and self._dry_id(q, body):
            raise BoostlingoError("That appointment exists only in this dry run; nothing was sent to Boostlingo.")
        for attempt in (1, 2):
            params = {"q": json.dumps(q, separators=(",", ":"))} if q is not None else None
            try:
                resp = requests.request(method, f"{self.base_url}{path}", params=params, json=body,
                                        headers={"Authorization": f"Bearer {self._token_now()}"}, timeout=TIMEOUT)
            except requests.RequestException as exc:
                raise BoostlingoError(f"Couldn't reach Boostlingo ({type(exc).__name__}).")
            if resp.status_code == 401 and attempt == 1:
                self._token = None  # expired early; sign in again once
                continue
            if resp.status_code != 200:
                raise BoostlingoError(f"Boostlingo answered HTTP {resp.status_code} for {path}.")
            return resp.json() if resp.content else None
        raise BoostlingoError("Boostlingo kept refusing the sign-in token.")

    # --- lookups --------------------------------------------------------------------

    def dictionaries(self) -> dict:
        """Lookup lists that turn ids into names, cached for a few hours."""
        if self._dicts is None or time.time() - self._dicts_at > DICTIONARY_MAX_AGE:
            general = self._request("GET", "/api/web/dictionary/dictionaries") or {}
            appointment = self._request("GET", "/api/web/dictionary/appointment-dictionaries") or {}
            self._dicts = {**general, **appointment}
            self._dicts_at = time.time()
        return self._dicts

    def find_accounts(self, term: str, limit: int = 10) -> list[dict]:
        """Client accounts matching a name, or an email address of one of their users."""
        found = self._request("GET", "/api/web/clients/client",
                              q={"pageIndex": 1, "pageSize": limit, "searchString": term}) or {}
        return [i for i in found.get("items") or [] if isinstance(i, dict)]

    def find_requesters(self, account_id: int, term: str, limit: int = 20) -> list[dict]:
        """People in one client account who can request appointments, matching a name or email
        (an empty search string is refused by Boostlingo, so none is sent for an empty term)."""
        found = self._request("GET", "/api/web/appointment/clients",
                              q={"pageIndex": 1, "pageSize": limit, "id": account_id, "searchString": term or None}) or {}
        return [i for i in found.get("items") or [] if isinstance(i, dict)]

    def find_account_users(self, account_id: int, term: str, limit: int = 20) -> list[dict]:
        """Users of one client account (with contact details and invitation status) matching a name or email."""
        found = self._request("GET", "/api/web/clients/users-list",
                              q={"pageIndex": 1, "pageSize": limit, "companyAccountId": account_id, "searchString": term}) or {}
        return [i for i in found.get("items") or [] if isinstance(i, dict)]

    def find_saved_locations(self, term: str, limit: int = 30) -> list[dict]:
        """Saved locations (any account) whose name or address matches `term`.
        Each has name, companyAccountId, companyAccountName and location (the address)."""
        found = self._request("GET", "/api/web/zones/locations",
                              q={"pageIndex": 1, "pageSize": limit, "searchString": term}) or {}
        items = found.get("items") if isinstance(found, dict) else found
        items = [i for i in items or [] if isinstance(i, dict)]
        with self._lock:  # remember each by id, so a picked suggestion can be resolved without a second search
            for i in items:
                if i.get("id"):
                    self._cache[f"saved_loc:{i['id']}"] = (time.time(), i)
        return items

    def saved_location(self, location_id: int, hints: list[str]) -> dict | None:
        """One saved location by id: from the ones listed recently, else by searching the hints (names)."""
        with self._lock:
            hit = self._cache.get(f"saved_loc:{int(location_id)}")
        if hit and time.time() - hit[0] < DICTIONARY_MAX_AGE:
            return hit[1]
        for hint in hints:
            hint = (hint or "").strip()
            if not hint:
                continue
            for i in self.find_saved_locations(hint, limit=30):
                if i.get("id") == location_id:
                    return i
        return None

    def search_appointments(self, term: str) -> list[dict]:
        """Appointments whose number, requester, account or other details match `term`, newest first."""
        # Without tabularMode the search is ~10x faster, isn't capped at 200 and lists only
        # assigned interpreters (not everyone invited).
        found = self._request("POST", "/api/web/appointment/appointments", body={"search": term}) or {}
        rows = [r for r in found.get("appointments") or [] if isinstance(r, dict)]
        extra = [i for i in found.get("appointmentIds") or [] if i not in {r.get("id") for r in rows}]
        if extra:
            more = self._request("POST", "/api/web/appointment/appointments", body={"appointmentIds": extra}) or {}
            rows += [r for r in more.get("appointments") or [] if isinstance(r, dict)]
        return sorted(rows, key=lambda r: str(r.get("startTime") or ""), reverse=True)

    def appointments_between(self, start_iso: str, end_iso: str) -> list[dict]:
        """Every appointment in a date range, with its assigned interpreters (not everyone invited).
        Boostlingo matches whole dates, so the result can include the next day; filter by start time."""
        found = self._request("POST", "/api/web/appointment/appointments",
                              body={"start": start_iso, "end": end_iso}) or {}
        rows = [r for r in found.get("appointments") or [] if isinstance(r, dict)]
        extra = [i for i in found.get("appointmentIds") or [] if i not in {r.get("id") for r in rows}]
        if extra:  # more than one response holds; fetch the rest by id
            more = self._request("POST", "/api/web/appointment/appointments", body={"appointmentIds": extra}) or {}
            rows += [r for r in more.get("appointments") or [] if isinstance(r, dict)]
        return rows

    def history(self, appointment_id: int) -> list[dict]:
        """The appointment's event history (created, changed, interpreter added, ...), oldest first.
        Each entry has eventId, dateOccured, userFullName and userAccountId."""
        found = self._request("GET", f"/api/web/appointment/history/{int(appointment_id)}") or {}
        items = [h for h in (found.get("history") if isinstance(found, dict) else found) or [] if isinstance(h, dict)]
        return sorted(items, key=lambda h: str(h.get("dateOccured") or ""))

    def appointment(self, appointment_id: int) -> dict:
        """The full record of one appointment by its Boostlingo id ({} when Boostlingo answers with nothing)."""
        return self._request("GET", "/api/web/appointment/appointment", q={"appointmentId": appointment_id}) or {}

    def appointments_by_id(self, ids: list[int]) -> list[dict]:
        """The appointment list's rows (state, times, assigned interpreters) for these ids."""
        found = self._request("POST", "/api/web/appointment/appointments", body={"appointmentIds": ids}) or {}
        return [r for r in found.get("appointments") or [] if isinstance(r, dict)]

    def own_company_id(self) -> int | None:
        """IRCO's own company account in Boostlingo (the signed-in user's), which its user lists are read by."""
        def fetch():
            found = self._request("GET", "/api/web/account/data") or {}
            return found.get("companyAccountId") if isinstance(found, dict) else None
        return self._cached("own-company", fetch, DICTIONARY_MAX_AGE)

    def interpreters(self, language_id: int | None = None) -> list[dict]:
        """IRCO's active interpreters as [{"id", "name"}] (the id an eligible list and a broadcast use; the name as
        Boostlingo shows it), every one or those listed for a language. Locked accounts are left out: they are never
        eligible. GET company-users/users/{company} in pages of 1000, kept for a few hours."""
        def fetch():
            company = self.own_company_id()
            if not company:
                return []
            people, page = [], 1
            while True:
                q = {"pageSize": 1000, "pageIndex": page, **({"language": [int(language_id)]} if language_id else {})}
                found = self._request("GET", f"/api/web/company-users/users/{int(company)}", q=q) or {}
                items = found.get("items") or [] if isinstance(found, dict) else []
                people += [{"id": i["id"], "name": str(i.get("requiredName") or i.get("fullName") or "").strip()}
                           for i in items if isinstance(i, dict) and i.get("id") and not i.get("isLocked")]
                if page >= int(found.get("totalPages") or 1) or not items:
                    return [p for p in people if p["name"]]
                page += 1
        return self._cached(f"interpreters:{language_id or 'all'}", fetch, DICTIONARY_MAX_AGE)

    def interpreter_genders(self, ids) -> dict[int, str]:
        """Each interpreter's gender as their profile gives it ("male", "female"; "" when it gives none), by the id an
        eligible list or appointment row carries. The eligible list doesn't say, so each profile is read
        (GET profile/profile-details/{id}, a few at a time) and kept in memory for as long as the app runs."""
        wanted = [int(i) for i in dict.fromkeys(ids)]
        with self._lock:
            missing = [i for i in wanted if i not in self._genders]

        def one(interpreter_id: int) -> tuple[int, str]:
            found = self._request("GET", f"/api/web/profile/profile-details/{interpreter_id}") or {}
            gender = found.get("gender") if isinstance(found, dict) else None
            return interpreter_id, str((gender or {}).get("name") or "").strip().lower() if isinstance(gender, dict) else ""

        if missing:
            with ThreadPoolExecutor(max_workers=6) as pool:
                got = list(pool.map(one, missing))
            with self._lock:
                self._genders.update(got)
        with self._lock:
            return {i: self._genders.get(i, "") for i in wanted}

    def interpreter_contact(self, interpreter_id: int) -> dict:
        """An interpreter's name, email and mobile phone from their profile ({} when Boostlingo has none). The id is the
        one an appointment row's `interpreters` carry."""
        found = self._request("GET", f"/api/web/profile/profile-details/{int(interpreter_id)}") or {}
        if not isinstance(found, dict):
            return {}
        return {"name": str(found.get("requiredName") or ""), "email": str(found.get("email") or ""), "phone": str(found.get("phoneMobile") or "")}

    def find_appointment(self, number: str) -> dict | None:
        """The full appointment record for an appointment number (accountUniqueId), or None."""
        found = self._request("POST", "/api/web/appointment/appointments",
                              body={"search": number, "tabularMode": True}) or {}
        rows = [r for r in found.get("appointments") or [] if str(r.get("accountUniqueId")) == number]
        if not rows:
            return None
        record = self._request("GET", "/api/web/appointment/appointment", q={"appointmentId": rows[0]["id"]})
        # The record leaves invited interpreters unnamed; the list row names everyone, so fill them in by id.
        named = {i.get("id"): i.get("name") for i in rows[0].get("interpreters") or [] if isinstance(i, dict) and i.get("name")}
        for i in (record.get("interpreters") if isinstance(record, dict) else None) or []:
            if isinstance(i, dict) and not i.get("name") and named.get(i.get("id")):
                i["name"] = named[i["id"]]
        return record

    # --- what the New Appointment form reads (all GET; nothing is saved) ---------------

    def _cached(self, name: str, fetch, max_age: float = DICTIONARY_MAX_AGE):
        with self._lock:
            hit = self._cache.get(name)
            if hit and time.time() - hit[0] < max_age:
                return hit[1]
        value = fetch()
        with self._lock:
            self._cache[name] = (time.time(), value)
            if len(self._cache) > 200:  # forget the oldest entries; nothing here is precious
                for key, _ in sorted(self._cache.items(), key=lambda kv: kv[1][0])[:50]:
                    self._cache.pop(key, None)
        return value

    def new_appointment_defaults(self) -> dict:
        """The empty AppointmentSaveModel Boostlingo's New Appointment form starts from."""
        return dict(self._cached("new_defaults", lambda: self._request(
            "GET", "/api/web/appointment/appointment-edit", q={"appointmentId": None, "series": False}) or {}))

    def list_policy(self, policy_type: int) -> dict[int, list[int]]:
        """Per-account restrictions by list-policy type (1 = service types, 2 = communication/translation
        types): account id -> the allowed ids. Accounts not listed may use everything."""
        def fetch():
            found = self._request("GET", f"/api/web/list-policy/company-policy/{int(policy_type)}") or {}
            return {p.get("companyAccountId"): list(p.get("listPolicyItemIds") or [])
                    for p in found.get("policies") or [] if isinstance(p, dict)}
        return self._cached(f"policy{policy_type}", fetch)

    def find_client_companies(self, term: str, limit: int = 15) -> list[dict]:
        """Client accounts as the New Appointment form lists them (id, name, timezone, nativeLanguageId,
        defaultServiceTypeId, disabled), matching a name."""
        found = self._request("GET", "/api/web/appointment/client-companies",
                              q={"pageIndex": 1, "pageSize": limit, "searchString": term or None}) or {}
        return [i for i in found.get("items") or [] if isinstance(i, dict)]

    def client_company(self, account_id: int) -> dict | None:
        """One client account with its booking settings: timezone, nativeLanguageId, defaultServiceTypeId,
        roleAccessTo* flags, autoBroadcastingSettings. None if Boostlingo has nothing for the id."""
        def fetch():
            found = self._request("GET", f"/api/web/appointment/client-company/{int(account_id)}")
            return found if isinstance(found, dict) and found.get("id") else None
        return self._cached(f"client_company:{int(account_id)}", fetch, ACCOUNT_MAX_AGE)

    def account_form(self, account_id: int) -> dict:
        """The appointment form definition for one account: fieldPolicyId and fields (fieldId, label,
        required, fieldTypeId, fieldFormatTypeId, options). Format 3 fields are the account's custom
        questions, saved as fieldData; the others are Boostlingo's built-in sections."""
        return self._cached(f"account_form:{int(account_id)}", lambda: self._request(
            "GET", f"/api/web/forms/form/appointment/{int(account_id)}") or {"fields": []}, ACCOUNT_MAX_AGE)

    def custom_field_id(self, account_id: int, label_word: str) -> int | None:
        """The id of the account's custom question whose label carries the word (e.g. "scheduler" for
        "Scheduler's Initial"), or None when the form has none."""
        for f in self.account_form(account_id).get("fields") or []:
            if f.get("fieldFormatTypeId") == 3 and label_word.lower() in str(f.get("label") or "").lower():
                return f.get("fieldId")
        return None

    def account_notes(self, account_id: int) -> str:
        """The free-text notes IRCO keeps on a client account (rates agreed, travel fee, who may book...)."""
        def fetch():
            found = self._request("GET", f"/api/web/company-account/notes/{int(account_id)}")
            return (found.get("notes") if isinstance(found, dict) else found) or ""
        return self._cached(f"account_notes:{int(account_id)}", fetch, ACCOUNT_MAX_AGE)

    def requesters(self, account_id: int, fresh: bool = False) -> list[dict]:
        """Everyone who can request appointments in one account (id, name, email, phoneNumber, disabled).
        `fresh` re-reads from Boostlingo instead of the short cache (after someone was just added)."""
        if fresh:
            with self._lock:
                self._cache.pop(f"requesters:{int(account_id)}", None)

        def fetch():
            items: list[dict] = []
            for page in range(1, 11):  # 100 per page; stop when a page comes back short
                found = self._request("GET", "/api/web/appointment/clients",
                                      q={"pageIndex": page, "pageSize": 100, "id": int(account_id)}) or {}
                batch = [i for i in found.get("items") or [] if isinstance(i, dict)]
                items += batch
                if len(batch) < 100 or page >= int(found.get("totalPages") or 1):
                    break
            return items
        return self._cached(f"requesters:{int(account_id)}", fetch, ACCOUNT_MAX_AGE)

    def find_consumers(self, account_id: int, term: str, limit: int = 20) -> list[dict]:
        """People receiving services in one account whose name matches `term` (at least 2 characters)."""
        if len((term or "").strip()) < 2:
            return []
        found = self._request("GET", "/api/web/consumers/consumer",
                              q={"pageIndex": 1, "pageSize": limit, "companyAccountId": int(account_id),
                                 "searchString": term.strip()}) or {}
        return [i for i in found.get("items") or [] if isinstance(i, dict)]

    def consumer(self, consumer_id: int) -> dict | None:
        found = self._request("GET", f"/api/web/consumers/consumer/{int(consumer_id)}")
        return found if isinstance(found, dict) and found.get("id") else None

    SAVE_PATH = "/api/web/appointment/appointment-edit"   # creating and editing post to the same address

    def save_appointment(self, payload: dict) -> tuple[int, object]:
        """Create an appointment: POST the AppointmentSaveModel exactly as Boostlingo's New Appointment
        form does. Returns (HTTP status, response body as JSON or text); nothing is raised for a refusal,
        so the caller can show Boostlingo's own message."""
        return self._write(self.SAVE_PATH, payload)

    def eligible_interpreters(self, appointment_id: int) -> dict:
        """The roster Boostlingo's Add interpreter dialog lists for an appointment, in one page: every
        interpreter it allows for the language and type. Each item carries blacklisted (banned for this
        account), whitelisted (broadcast-only rule), prioritized, unavailable and unavailableStatus
        ("Conflict" when they have something else at that time). The same request the dialog's
        "select all" makes: GET appointment/interpreters with no page size."""
        q = {"pageSize": None, "pageIndex": 1, "sortBy": None, "sortDirection": 1, "searchString": None,
             "availabilities": None, "roles": None, "adminRoles": None, "appointmentId": int(appointment_id)}
        found = self._request("GET", "/api/web/appointment/interpreters", q=q) or {}
        if not isinstance(found, dict):
            found = {}
        found["items"] = [i for i in found.get("items") or [] if isinstance(i, dict) and i.get("id")]
        return found

    # --- editing an existing appointment ------------------------------------------------
    # Boostlingo's Update Appointment form loads GET appointment-edit?appointmentId=… and posts a trimmed
    # copy of it back (posting the loaded object as it is gets a bare HTTP 500). The shape below is the
    # form's, taken from captured saves (checked again 2026-12-17 against the form's own Update on test bookings:
    # output/edit-capture). Interpreters are untouched by it; the invite list is sent back as it stands.

    EDIT_TOP = ["id", "parentAppointmentId", "appointmentStateId", "clientAccountId", "clientCompanyId", "suggestedClientPriorityId",
                "suggestedInterpreterPriorityId", "fieldData", "subject", "description", "notes", "recordId", "genderPreferenceId",
                "translationTypeId", "numberOfInterpreters", "numberOfTrainers", "bookingChannel", "invoiceBillablePartyId",
                "appointmentTypeId", "trainingFieldPolicyId", "languageFromId", "languageToId", "serviceTypeId", "serviceSubTypeId",
                "otherServiceSubType", "priorityId", "specialPriority", "interpreterPriorityId", "interpreterSpecialPriority",
                "clientPriorityChangedManually", "interpreterPriorityChangedManually", "assignmentDate", "timezone", "startTime",
                "duration", "autoBroadcastingEnabled", "autoConfirmEnabled", "autoConfirmConflictedEnabled", "location", "consumer",
                "recurrenceSettings", "rateSettings", "overrideWorkflow", "invitees", "qualificationRequirements",
                "qualificationRequirementsBaseRevision", "changedProperties", "changedCustomFieldIds"]
    EDIT_LOCATION = ["name", "placeId", "latitude", "longitude", "addressLine1", "addressLine2", "city", "state", "zipCode", "countryId",
                     "obfuscatedLatitude", "obfuscatedLongitude", "saveCompanyLocation", "companyAccountLocationId", "companyAccountLocationName"]
    EDIT_CONSUMER = ["id", "isPublic", "fileId", "consumerTypeId", "firstName", "lastName", "phone", "birthDate", "genderId", "mobilePhone",
                     "mrn", "pmi", "employer", "canContact", "incidentDate", "legalGuardian", "contactPhone", "location", "email"]
    EDIT_RATES = ["id", "clientRateInvoiceTypeId", "interpreterRateInvoiceTypeId", "scheduledCallClientPaymentOption",
                  "scheduledCallInterpreterPaymentOption", "clientOverrideRateInvoice", "interpreterOverrideRateInvoice"]
    RECORDED_FIELD = 3300          # custom field "Will this meeting be recorded?", required by the form
    NOT_RECORDED = 6444            # its option "No this meeting is not recorded"
    EDIT_FIELDS = (1307, 1309, 3300, 8868, 9230)   # the custom fields the form always lists (nulls included)

    def edit_model(self, appointment_id: int) -> dict:
        """What the Update Appointment form loads for an existing appointment."""
        found = self._request("GET", "/api/web/appointment/appointment-edit", q={"appointmentId": int(appointment_id), "series": False})
        if not isinstance(found, dict) or not found.get("id"):
            raise BoostlingoError("Boostlingo didn't return the appointment to edit.")
        return found

    def edit_payload(self, model: dict, fields: dict | None = None, **changes) -> dict:
        """The body the form posts for this model, with the given properties (e.g. subject=...) changed and the
        given custom fields ({fieldId: value}) set."""
        def ms(value):
            return value.replace("Z", ".000Z") if isinstance(value, str) and value.endswith("Z") and "." not in value else value
        m = {**model, **changes}
        custom = fields or {}
        fields = {f.get("fieldId"): f.get("value") for f in m.get("fieldData") or [] if isinstance(f, dict) and f.get("fieldId")}
        fields.update({int(k): v for k, v in custom.items()})
        for k in self.EDIT_FIELDS:
            fields.setdefault(k, None)
        if fields.get(self.RECORDED_FIELD) is None:
            fields[self.RECORDED_FIELD] = self.NOT_RECORDED
        loc = m.get("location") or {}
        cons = m.get("consumer") or {}
        rates = m.get("rateSettings") or {}
        suggested = self._request("POST", "/api/web/appointment/matching-priority", body={
            "appointmentId": m.get("id"), "companyAccountLocationId": loc.get("companyAccountLocationId"),
            "clientCompanyId": m.get("clientCompanyId"), "serviceTypeId": m.get("serviceTypeId"),
            "translationTypeId": m.get("translationTypeId"), "fromLanguageId": m.get("languageFromId"),
            "toLanguageId": m.get("languageToId"), "timezone": m.get("timezone"), "startTime": ms(m.get("startTime"))}) or {}
        body = {k: m.get(k) for k in self.EDIT_TOP}
        body.update({
            "fieldData": [{"fieldId": k, "value": fields[k]} for k in sorted(fields)],
            "invoiceBillablePartyId": m.get("invoiceBillablePartyId") if m.get("invoiceBillablePartyId") is not None else 0,
            "suggestedClientPriorityId": suggested.get("item1"), "suggestedInterpreterPriorityId": suggested.get("item2"),
            "clientPriorityChangedManually": False, "interpreterPriorityChangedManually": False,
            # assignmentDate is the start the appointment was loaded with, even when the start changes (as the form sends it)
            "assignmentDate": model.get("startTime"), "startTime": ms(m.get("startTime")),
            "location": {**{k: loc.get(k) for k in self.EDIT_LOCATION}, "saveCompanyLocation": False,
                         "companyAccountLocationName": loc.get("companyAccountLocationName") or ""} if loc else None,
            "consumer": {**{k: cons.get(k) for k in self.EDIT_CONSUMER}, "birthDate": ms(cons.get("birthDate"))} if cons else None,
            "recurrenceSettings": m.get("recurrenceSettings") or {"recurrenceId": 5, "recurrenceInterval": None, "recurrenceUntil": None,
                                                                  "recurrenceAppointmentsNumber": 1, "daysOfWeek": None, "dayOfMonth": None,
                                                                  "weekOfMonth": None},
            "rateSettings": {k: rates.get(k) for k in self.EDIT_RATES} if rates else None,
            # the invite list goes back as it stands (posting none would empty it), each invitee as the form sends one
            "overrideWorkflow": False, "invitees": [{"id": i.get("id"), "name": i.get("name"), "email": i.get("email") or "", "phone": i.get("phone"),
                                                     "invitedDate": None, "attended": bool(i.get("attended"))}
                                                    for i in m.get("invitees") or [] if isinstance(i, dict)],
            "qualificationRequirementsBaseRevision": None,
            "changedProperties": None, "changedCustomFieldIds": None,
        })
        return body

    # --- an appointment's billing: the rate on the account's invoice and on each interpreter's ---------------

    def invoice(self, appointment_id: int) -> dict:
        """The appointment's Invoice tab: clientInvoice (the account's rate and amount), interpreterInvoices (one per
        interpreter on it, each with appointmentInterpreterId and its rate), and expenseSettings."""
        if int(appointment_id) < 0:
            raise BoostlingoError("That appointment exists only in this dry run; nothing was sent to Boostlingo.")
        found = self._request("GET", f"/api/web/appointment/invoice/{int(appointment_id)}")
        if not isinstance(found, dict) or not isinstance(found.get("clientInvoice"), dict):
            raise BoostlingoError("Boostlingo didn't return the appointment's invoice.")
        return found

    def update_invoice_rate(self, appointment_id: int, rate: dict, client_option, interpreter_option,
                            appointment_interpreter_id: int | None = None) -> tuple[int, object]:
        """Save a changed rate the way the Invoice tab's rate dialog does: the account's with no interpreter id, an
        interpreter's with their appointmentInterpreterId. `rate` is the one invoice() returned, changed; the two
        options are the scheduled-call payment options from its expenseSettings, sent back as they were."""
        path = f"/api/web/appointment/invoice/{int(appointment_id)}" + (f"/{int(appointment_interpreter_id)}" if appointment_interpreter_id else "")
        return self._write(path + "?q=null", {"rateInvoice": rate, "scheduledCallClientPaymentOption": client_option,
                                              "scheduledCallInterpreterPaymentOption": interpreter_option})

    def update_appointment(self, payload: dict) -> tuple[int, object]:
        """Save an edit_payload the way the form's Update button does. Returns (HTTP status, body)."""
        return self._write(self.SAVE_PATH, payload)

    def broadcast(self, appointment_id: int, interpreter_ids: list[int]) -> tuple[int, object]:
        """Invite interpreters to an appointment, exactly as the dialog's Broadcast button does:
        POST appointment/action with action 2 (InterpretersAssigned) and the interpreter ids.
        Returns (HTTP status, body) like save_appointment."""
        return self._write("/api/web/appointment/action", {
            "appointmentId": int(appointment_id), "action": ADD_INTERPRETERS, "actionInterpreterIds": [int(i) for i in interpreter_ids]})

    # --- a visit entered afterwards (walk-in forms): Completed, its tags, the signed sheet -------------------
    # What Boostlingo's own pages send, recorded 2026-12-22. On an appointment in the past, broadcast() above puts the
    # interpreter on it at once (Confirmed), so that step needs no method of its own.

    def tags(self, account_id: int | None = None) -> list[dict]:
        """The tags an appointment may carry, as Boostlingo's tag picker lists them: [{"id", "name", ...}]. With an
        account, the ones offered on that account's appointments."""
        q = {"includeDeleted": False, "isTraining": False}
        if account_id:
            q = {"companyAccountId": int(account_id), **q}
        found = self._request("GET", "/api/web/appointment/tags", q=q) or {}
        return [t for t in (found.get("items") if isinstance(found, dict) else None) or [] if isinstance(t, dict) and t.get("id")]

    def files(self, appointment_id: int) -> list[dict]:
        """The files on an appointment: [{"id", "name", "filename", "fileType", "dateCreated", ...}]."""
        found = self._request("GET", f"/api/web/appointment/files/{int(appointment_id)}") or {}
        return [f for f in (found.get("files") if isinstance(found, dict) else None) or [] if isinstance(f, dict)]

    def complete(self, appointment_id: int) -> tuple[int, object]:
        """Mark an appointment Completed, as its page's Completed action does: POST appointment/action with action 38
        and no interpreters. Returns (HTTP status, body)."""
        return self._write("/api/web/appointment/action", {
            "appointmentId": int(appointment_id), "action": MARK_COMPLETED, "actionInterpreterIds": None})

    def set_tags(self, appointment_id: int, tag_ids: list[int]) -> tuple[int, object]:
        """Give an appointment these tags, as its tag picker does: POST appointment/tags with the whole list it should
        carry (send the ones it already has along). Returns (HTTP status, body)."""
        return self._write("/api/web/appointment/tags", {
            "appointmentId": int(appointment_id), "appointmentTagIds": [int(i) for i in tag_ids], "isTraining": False})

    def upload_signature(self, appointment_id: int, filename: str, data: bytes, content_type: str = "") -> tuple[int, object]:
        """Put a signed sheet on an appointment, as its Signature upload does: POST appointment/file, a form with the
        file, the appointment's id and file type 2. The file keeps the name given here. Returns (HTTP status, body)."""
        return self._write("/api/web/appointment/file", {"appointmentId": int(appointment_id), "fileType": SIGNATURE_FILE},
                           file=(str(filename), bytes(data), content_type or "application/octet-stream"))

    def _write(self, path: str, payload: dict, file: tuple[str, bytes, str] | None = None) -> tuple[int, object]:
        """The one place a write to Boostlingo is sent from. Returns (HTTP status, body). With `file` (name, bytes,
        content type) the payload goes as a form beside the file, as a browser's upload does; otherwise as JSON."""
        if self.dry_run:
            return self._dry_write(path, payload, file)
        for attempt in (1, 2):
            try:
                if file:
                    resp = requests.post(f"{self.base_url}{path}", data={k: str(v) for k, v in (payload or {}).items()},
                                         files={"file": file}, headers={"Authorization": f"Bearer {self._token_now()}"}, timeout=180)
                else:
                    resp = requests.post(f"{self.base_url}{path}", json=payload,
                                         headers={"Authorization": f"Bearer {self._token_now()}"}, timeout=60)
            except requests.RequestException as exc:
                raise BoostlingoError(f"Couldn't reach Boostlingo ({type(exc).__name__}).")
            if resp.status_code == 401 and attempt == 1:
                self._token = None
                continue
            try:
                body = resp.json() if resp.content else None
            except ValueError:
                body = resp.text
            return resp.status_code, body
        raise BoostlingoError("Boostlingo kept refusing the sign-in token.")

    def _dry_write(self, path: str, payload: dict, file: tuple[str, bytes, str] | None = None) -> tuple[int, object]:
        """A write in a dry run: nothing is sent and nobody is signed in. The write is kept in dry_writes, and
        in the dry_log file when there is one, and answered as Boostlingo answers a success. A new appointment
        gets an id below zero and a number starting with DRY, which no real appointment has, so nothing done
        with it afterwards can land on a real one (_request refuses to ask Boostlingo about such an id). Of a file,
        only its name, size and type are kept, never what is in it."""
        with self._dry_lock:
            self._dry_count += 1
            n = self._dry_count
            entry = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "n": n, "path": path, "payload": payload}
            if file:
                entry["file"] = {"name": file[0], "size": len(file[1]), "type": file[2]}
            self.dry_writes.append(entry)
            if self.dry_log:
                try:
                    self.dry_log.parent.mkdir(parents=True, exist_ok=True)
                    with self.dry_log.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
                except OSError:
                    pass   # the file is a convenience; dry_writes has the write either way
        print(f"dry run: POST {path} not sent (write {n} of this run)", flush=True)
        if path == self.SAVE_PATH and not (payload or {}).get("id"):   # a create: the edit of an existing one carries its id
            return 200, {"id": -n, "accountUniqueId": f"DRY-{n}", "dryRun": True}
        return 200, {"dryRun": True}

    @staticmethod
    def _dry_id(*sources) -> bool:
        """Whether a request names an appointment that only a dry run made (an appointmentId below zero)."""
        for source in sources:
            value = source.get("appointmentId") if isinstance(source, dict) else None
            if isinstance(value, int) and not isinstance(value, bool) and value < 0:
                return True
        return False

    def timezones(self) -> list[dict]:
        """The IANA time zones Boostlingo offers (ianaTimezone, windowsTimezoneDisplayName), cached."""
        def fetch():
            found = self._request("GET", "/api/web/dictionary/timezones") or {}
            return [t for t in found.get("ianaToWindowsTimezones") or [] if isinstance(t, dict)]
        return self._cached("timezones", fetch)
