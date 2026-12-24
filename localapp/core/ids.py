"""Boostlingo's own numbers, by name: appointment states, history events, and the ways an interpreter joins.

Other modules use these names and never a bare number.
"""

# --- Appointment states (appointmentStateId on a record, state on a list row) -----------------------
DRAFT_APPROVAL, NEW, BROADCASTED, CONFIRM, SCHEDULED, IN_PROGRESS, COMPLETED, CANCELED, ARCHIVED = range(1, 10)

NOT_BROADCAST = {DRAFT_APPROVAL, NEW}                              # nobody has been invited yet
OPEN = {BROADCASTED, CONFIRM}                                      # invited, nobody confirmed
NEEDS_ATTENTION = {DRAFT_APPROVAL, NEW, BROADCASTED, CONFIRM}      # no interpreter is set yet
COVERED = {SCHEDULED, IN_PROGRESS, COMPLETED}

# --- Gender preference (genderPreferenceId on an appointment) ------------------------------------------
MALE_ONLY, FEMALE_ONLY, MALE_PREFERRED, FEMALE_PREFERRED, NO_GENDER_PREFERENCE = 1, 2, 3, 4, 5
GENDER_ONLY = {MALE_ONLY: "male", FEMALE_ONLY: "female"}                   # nobody else may have it
GENDER_PREFERRED = {MALE_PREFERRED: "male", FEMALE_PREFERRED: "female"}    # they are invited first, everyone else later

# --- History events (eventId in an appointment's history; Boostlingo's AppointmentEventEnum) ---------
CREATED, CREATED_AS_CLONE = 1, 35
CREATED_EVENTS = {CREATED, CREATED_AS_CLONE}
INVITED, ACCEPTED, SCHEDULED_WITH, SCHEDULED_WITH_ALSO, ACCEPTED_ON_BEHALF = 11, 3, 4, 47, 56
DECLINED, PARTICIPATION_CANCELED, UNASSIGNED, REMOVED, TRIED_TO_CANCEL = 17, 16, 27, 24, 63
CANCELED_EVENT, LABEL_ADDED, STATUS_CHANGED, ARCHIVED_BY_SYSTEM, AUTO_CANCELED = 10, 66, 65, 36, 73
APPOINTMENT_CHANGED, OPPORTUNITY_LOST = 51, 52
FILLED_EVENTS = {ACCEPTED, SCHEDULED_WITH, SCHEDULED_WITH_ALSO, ACCEPTED_ON_BEHALF}   # an interpreter is on it
DROPPED_EVENTS = {PARTICIPATION_CANCELED, UNASSIGNED, REMOVED}                         # an interpreter came off it

# --- What is done to an appointment (action in POST appointment/action; the record's own actions list names them) ---
ADD_INTERPRETERS, MARK_COMPLETED = 2, 38     # "Add": offered to them, or on a past appointment put on it at once; "Completed"
CONFIRMED_ON_IT = 5                          # an interpreter's status.id on an appointment once they are confirmed

# --- An appointment's files (fileType in POST appointment/file) and what its history says of them --------
SIGNATURE_FILE = 2                           # the signed sheet: it is listed as "Signature" and sets the record's signed
SIGNATURE_UPLOADED = 55                      # history event: "... has uploaded the signature."

# --- Translation types (translationTypeId): how the interpreter joins --------------------------------
ONSITE_CONSECUTIVE, VIDEO, PHONE, ONSITE_SIMULTANEOUS, ONSITE_WHISPER = 1, 2, 3, 4, 5
VIDEO_ON_DEMAND, PHONE_ON_DEMAND, ONSITE, THIRD_PARTY, AI_ON_DEMAND = 6, 7, 8, 9, 10

ONSITE_TYPES = {ONSITE_CONSECUTIVE, ONSITE_SIMULTANEOUS, ONSITE_WHISPER, ONSITE}
VIDEO_TYPES = {VIDEO, VIDEO_ON_DEMAND}             # Boostlingo's own video room: no outside link needed
PHONE_TYPES = {PHONE, PHONE_ON_DEMAND}

# --- Rates on an appointment's invoices (a rate's rateTimeUnitId and rateRoundingRuleId) ----------------
RATE_PER_MINUTE, RATE_PER_HOUR, RATE_FIXED = 1, 2, 3
ROUND_PRO_RATA, ROUND_1_MIN, ROUND_5_MIN, ROUND_15_MIN, ROUND_30_MIN, ROUND_1_HR = range(1, 7)
