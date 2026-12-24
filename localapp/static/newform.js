/* New appointment (mirror): live preview and search.
   Progressive enhancement for the GET form on /new. Every change asks /new.json for the
   same form state the server would render, and updates the dependent parts in place:
   what Boostlingo shows or hides (named rules on data-show attributes), service
   classification, consumer and saved-location matches, consumer details, the end time,
   what's missing, the summary and the payload. Without this script the page still
   works with the Update preview button. Nothing here sends anything to Boostlingo. */
(function () {
  "use strict";
  var form = document.getElementById("nf");
  if (!form || !window.fetch || !window.URLSearchParams) return;
  document.documentElement.classList.add("js");

  var jsonUrl = form.getAttribute("data-json");
  var status = document.getElementById("status");
  var byId = function (id) { return document.getElementById(id); };
  var controller = null;
  var timer = null;
  var lastEdited = null;
  var invalidFields = {};   // field name -> true while the server says its value can't be saved

  function setStatus(text, isError) {
    if (!status) return;
    status.textContent = text || "";
    status.classList.toggle("error-text", !!isError);
  }

  function query() {
    var params = new URLSearchParams();
    new FormData(form).forEach(function (value, key) {
      // empty fields add nothing, except row fields (bookings, invitees), whose empty slots keep rows aligned
      if (String(value).trim() !== "" || /^(b_|inv_|cf_)/.test(key) || key === "consumer_type") params.append(key, value);
    });
    // "Can Contact?" is on unless unticked, so an unticked box has to say so (a checkbox alone sends nothing)
    var canContact = form.elements.c_can_contact;
    if (canContact && !canContact.checked) params.append("c_can_contact", "0");
    return params.toString();
  }

  // Keep the address bar in step so the current state can be bookmarked or shared as a template.
  function syncUrl(qs) {
    if (window.history && window.history.replaceState) {
      window.history.replaceState(null, "", form.getAttribute("action") + "?" + qs);
    }
  }

  function fillSelect(select, options, value, placeholder) {
    if (!select) return;
    var current = value == null ? "" : String(value);
    select.innerHTML = "";
    if (placeholder !== undefined) {
      var blank = document.createElement("option");
      blank.value = "";
      blank.textContent = placeholder;
      select.appendChild(blank);
    }
    options.forEach(function (pair) {
      var opt = document.createElement("option");
      opt.value = String(pair[0]);
      opt.textContent = pair[1];
      if (opt.value === current) opt.selected = true;
      select.appendChild(opt);
    });
  }

  // The fields the scheduler always fills in: amber until filled, then green
  function updateAttention() {
    Array.prototype.forEach.call(form.querySelectorAll("[data-attn]"), function (el) {
      var key = el.getAttribute("data-attn"), filled;
      var val = function (name) { var f = form.elements[name]; return f && f.value ? String(f.value).trim() : ""; };
      if (key === "consumer") filled = !!(val("consumer_type") && val("c_first"));
      else if (key === "place") filled = !!val("place");
      else if (key === "start" || key === "end") filled = !!(val(key) && (val(key) !== "other" || val(key + "_custom")));
      else {
        var controls = el.querySelectorAll("input[name], select[name], textarea[name]");
        filled = Array.prototype.some.call(controls, function (c) { return c.type !== "hidden" || c.classList.contains("dates-value") ? !!String(c.value).trim() : false; });
        if (invalidFields[key]) filled = false;   // something is typed, but the server won't take it (a phone box holding other text)
      }
      el.classList.toggle("attn-filled", filled);
      el.classList.toggle("attn-empty", !filled);
    });
  }

  // A time dropdown plus its "Other time" box: show a value in whichever fits
  function setTimeField(name, hhmm) {
    var select = form.elements[name], custom = form.elements[name + "_custom"];
    if (!select || !hhmm || select.tagName !== "SELECT") return;
    var focused = document.activeElement;
    if (focused === custom || (select.previousElementSibling && select.previousElementSibling.contains(focused))) return;
    var has = Array.prototype.some.call(select.options, function (o) { return o.value === hhmm; });
    if (has) {
      select.value = hhmm;
      if (custom) custom.value = "";
    } else {
      select.value = "other";
      if (custom) custom.value = hhmm;
    }
    select.dispatchEvent(new Event("change", {bubbles: true, cancelable: true}));
  }

  function textNode(tag, cls, text) {
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    el.textContent = text;
    return el;
  }

  // Show or hide every element whose data-show names a rule, exactly as the server does.
  function applyRules(rules) {
    if (!rules) return;
    Array.prototype.forEach.call(form.querySelectorAll("[data-show]"), function (el) {
      var on = !!rules[el.getAttribute("data-show")];
      el.hidden = !on;
      // Inputs that share a name (the "Every" boxes) only submit from the visible one
      Array.prototype.forEach.call(el.querySelectorAll("input[name=rec_every]"), function (input) { input.disabled = !on; });
      if (el.tagName === "INPUT" && el.name === "rec_every") el.disabled = !on;
    });
  }

  function apply(data) {
    applyRules(data.rules);

    // Service classification follows the service type
    var sub = byId("sub_type");
    if (sub && document.activeElement !== sub) {
      var hasSubs = data.sub_types && data.sub_types.length;
      fillSelect(sub, data.sub_types || [], data.sub_type, hasSubs ? "Select an Option" : "None for this service type");
      sub.disabled = !hasSubs;
    }

    // Consumer matches, and the details of the chosen consumer
    var consumer = byId("consumer"), consumerHint = byId("consumer_hint"), consumerQ = byId("consumer_q");
    if (consumer) {
      var found = data.consumer_options || [];
      fillSelect(consumer, found, data.consumer, "Choose a match to fill in the details");
      consumer.hidden = !found.length;
      if (consumerHint) {
        consumerHint.hidden = !!found.length;
        var cq = consumerQ ? consumerQ.value.trim() : "";
        consumerHint.textContent = cq.length >= 2 ? "No consumer in this account matches “" + cq + "”; type the details below."
          : "Search to fill the details from an existing consumer, or type them below.";
      }
      if (lastEdited === "consumer" && data.consumer_fill) {
        Object.keys(data.consumer_fill).forEach(function (name) {
          var input = form.elements[name];
          if (!input) return;
          if (input.type === "checkbox") input.checked = !!data.consumer_fill[name];
          else input.value = data.consumer_fill[name] || "";
        });
      }
    }

    // The location wording for this communication type, and the picked address
    var locLabel = byId("loc_label"), placeWhere = byId("place_where");
    if (locLabel && data.loc_label) locLabel.textContent = data.loc_label;
    if (placeWhere) placeWhere.textContent = data.where || "";
    // A unit the server took out of the address text belongs in the box, so the box shows what will be saved
    var suiteBox = byId("suite");
    if (suiteBox && data.suite && !suiteBox.value.trim() && document.activeElement !== suiteBox) {
      suiteBox.value = data.suite;
      noteSuite("“" + data.suite + "” was taken from the address. Check it.");
    }

    // A requested interpreter: what is usual for the language, and what will happen
    if (data.requested_mode) requestedMode = data.requested_mode;
    var usual = byId("requested_default");
    if (usual && data.requested_default) usual.textContent = data.requested_default === "only" ? "only them" : "them first";
    // How long the requested interpreter has it to themselves: by how far ahead the booking is
    var waits = byId("requested_hours");
    if (data.requested_hours) {
      if (waits) waits.textContent = data.requested_hours;
      if (saveBcWho) saveBcWho.setAttribute("data-hours", data.requested_hours);
    }
    if (data.broadcast_all && saveBcWho) saveBcWho.setAttribute("data-all", data.broadcast_all);   // a gender required or preferred
    syncBroadcastNote();

    // What the subject and description still lack (the requester's phone, who calls whom on a telephonic job): offer it
    form.setAttribute("data-fix-subject", data.fix_subject || "");
    form.setAttribute("data-fix-description", data.fix_description || "");
    var toDescription = byId("phone_to_description"), fixNote = byId("fix_note");
    if (toDescription) toDescription.hidden = !(data.fix_subject || data.fix_description);
    if (fixNote) fixNote.textContent = data.fix_note || "";

    // Answers the server won't save as they are (the phone question holding something else)
    invalidFields = {};
    (data.invalid || []).forEach(function (name) { invalidFields[name] = true; });
    Array.prototype.forEach.call(form.querySelectorAll("input[data-phone]"), function (input) {
      var error = byId(input.id + "_error");
      if (error) error.hidden = !invalidFields[input.name];
      input.setAttribute("aria-invalid", invalidFields[input.name] ? "true" : "false");
    });

    // Duration and end time follow each other: whichever was edited last wins, the other is refilled
    setTimeField("end", data.end);
    var duration = byId("duration");
    if (duration && document.activeElement !== duration && data.duration) duration.value = data.duration;
    var mode = byId("time_mode");
    if (mode && data.time_mode) mode.value = data.time_mode;

    // Weekly recurrence defaults "Repeat On" to the start date's weekday
    if (data.rec_days && lastEdited !== "rec_days") {
      Array.prototype.forEach.call(form.querySelectorAll("input[name=rec_days]"), function (box) {
        box.checked = data.rec_days.indexOf(parseInt(box.value, 10)) !== -1;
      });
    }

    // Preview
    var missing = byId("missing");
    if (missing) {
      missing.innerHTML = "";
      if (data.missing && data.missing.length) {
        data.missing.forEach(function (m) {
          var b = textNode("button", "pill need jump", "Needs: " + m);
          b.type = "button";
          b.title = "Go to this field";
          b.setAttribute("data-target", (data.missing_targets || {})[m] || "#missing");
          missing.appendChild(b);
        });
      } else {
        missing.appendChild(textNode("span", "pill ok", "Everything required is filled in"));
      }
    }
    var warnings = byId("warnings");
    if (warnings) {
      warnings.innerHTML = "";
      (data.warnings || []).forEach(function (w) { var p = textNode("p", "warn", w); p.setAttribute("role", "alert"); warnings.appendChild(p); });
      var shortNote = byId("save_short_note");
      if (shortNote) shortNote.hidden = !(data.warnings || []).length;
    }
    var notices = byId("notices");
    if (notices) {
      notices.innerHTML = "";
      (data.notes_list || []).forEach(function (n) { notices.appendChild(textNode("p", "notice", n)); });
    }
    var summary = byId("summary");
    if (summary) {
      summary.innerHTML = "";
      (data.summary || []).forEach(function (pair) {
        summary.appendChild(textNode("dt", "", pair[0]));
        summary.appendChild(textNode("dd", "", pair[1]));
      });
    }
    var payload = byId("payload");
    if (payload && data.payload_json) payload.value = data.payload_json;
    updateAttention();
    updateSaveBox(data.missing, (data.bookings || []).reduce(function (n, b) { return n + (b.copies || 1); }, 0) || 1);

    // Several bookings: one line each
    var list = byId("bookings");
    if (list) {
      var items = data.bookings || [];
      var total = items.reduce(function (n, b) { return n + (b.copies || 1); }, 0);
      list.innerHTML = "";
      list.hidden = total < 2;
      items.forEach(function (b) {
        var li = document.createElement("li");
        li.className = (b.ok ? "ok" : "bad") + (b.short ? " short" : "");
        li.appendChild(textNode("strong", "", b.when + (b.copies > 1 ? " × " + b.copies : "")));
        li.appendChild(textNode("span", "", b.language + " · " + b.duration + (b.short ? " · under 1 hour" : "") + (b.copies > 1 ? " · " + b.copies + " identical appointments" : "")));
        list.appendChild(li);
      });
    }
  }

  // Possible duplicates: the account's other appointments on the same day, re-checked in Boostlingo
  // whenever the account, dates or times change (a slower lookup than the preview, so it runs on its own)
  var dupesBox = byId("dupes"), dupesKey = null, dupesTimer = null, dupesController = null, lastDupes = [];
  function dupesSignature(qs) {
    var p = new URLSearchParams(qs), keep = new URLSearchParams();
    ["account", "dates", "start", "start_custom", "end", "end_custom", "duration", "time_mode", "tz", "copies", "b_dates", "b_start", "b_end", "b_duration", "b_copies", "recurrence"].forEach(function (k) {
      p.getAll(k).forEach(function (v) { keep.append(k, v); });
    });
    return keep.toString();
  }
  function renderDupes(groups) {
    lastDupes = groups || [];
    if (!dupesBox) return;
    dupesBox.innerHTML = "";
    dupesBox.hidden = lastDupes.length === 0;
    var note = byId("save_dupes_note");
    if (note) note.hidden = lastDupes.length === 0;
    if (!lastDupes.length) return;
    var p = document.createElement("p");
    p.appendChild(textNode("strong", "", "Possible duplicates in Boostlingo. "));
    p.appendChild(document.createTextNode("This account already has these appointments that day; check with the requester before saving a second one."));
    dupesBox.appendChild(p);
    function matchItem(m) {
        var li = document.createElement("li");
        li.className = m.likely ? "likely" : "";
        li.appendChild(textNode("strong", "", m.time + (m.end_time ? " – " + m.end_time : "")));
        li.appendChild(document.createTextNode(" "));
        li.appendChild(textNode("span", "tag", m.overlap ? "overlaps" : m.gap === 0 ? "same time" : m.gap + " min apart"));
        if (m.same_requester) li.appendChild(textNode("span", "tag", "same requester"));
        li.appendChild(document.createTextNode(" " + [m.language, m.requester, m.status, (m.assigned || []).join(", ")].filter(Boolean).join(" · ") + " "));
        if (m.subject) { li.appendChild(document.createElement("br")); li.appendChild(textNode("span", "muted small", m.subject + " ")); }
        var a = textNode("a", "", "Open in Boostlingo"); a.href = m.boostlingo_url; a.target = "_blank"; a.rel = "noopener noreferrer";
        li.appendChild(a);
        return li;
    }
    lastDupes.forEach(function (g) {
      dupesBox.appendChild(textNode("p", "dupes-for", "For " + g.label + (g.copies > 1 ? " (and " + (g.copies - 1) + " identical copies)" : "") + ":"));
      var likely = g.matches.filter(function (m) { return m.likely; }), rest = g.matches.filter(function (m) { return !m.likely; });
      if (likely.length) { var ul = document.createElement("ul"); likely.forEach(function (m) { ul.appendChild(matchItem(m)); }); dupesBox.appendChild(ul); }
      if (rest.length) {  // same day but hours apart: there for the record, folded away
        var det = document.createElement("details"), ul2 = document.createElement("ul");
        det.appendChild(textNode("summary", "", rest.length + " other appointment" + (rest.length === 1 ? "" : "s") + " for this account that day" + (likely.length ? "" : " (none near this time)")));
        rest.forEach(function (m) { ul2.appendChild(matchItem(m)); });
        det.appendChild(ul2);
        dupesBox.appendChild(det);
      }
    });
  }
  function checkDuplicates(qs) {
    if (!dupesBox) return;
    var sig = dupesSignature(qs);
    if (sig === dupesKey) return;
    dupesKey = sig;
    clearTimeout(dupesTimer);
    dupesTimer = setTimeout(function () {
      if (dupesController) dupesController.abort();
      dupesController = window.AbortController ? new AbortController() : null;
      fetch(form.getAttribute("data-duplicates") + "?" + qs, {signal: dupesController ? dupesController.signal : undefined, credentials: "same-origin"})
        .then(function (r) { return r.json(); })
        .then(function (data) { renderDupes(data.groups || []); })
        .catch(function (err) { if (!err || err.name !== "AbortError") renderDupes([]); });
    }, 700);
  }

  function refresh() {
    if (controller) controller.abort();
    controller = window.AbortController ? new AbortController() : null;
    var qs = query();
    setStatus("Updating…");
    fetch(jsonUrl + "?" + qs, {signal: controller ? controller.signal : undefined, credentials: "same-origin"})
      .then(function (r) { return r.json().then(function (data) { return {ok: r.ok, data: data}; }); })
      .then(function (res) {
        if (!res.ok || res.data.error) {
          setStatus(res.data.error || "Couldn't update the preview.", true);
          return;
        }
        apply(res.data);
        syncUrl(query());
        setStatus("");
        checkDuplicates(qs);
      })
      .catch(function (err) {
        if (err && err.name === "AbortError") return;
        setStatus("Couldn't reach IRCO lookup; press Update preview in the page instead.", true);
      });
  }

  function schedule(delay) {
    clearTimeout(timer);
    timer = setTimeout(refresh, delay);
  }

  function noteTimeEdit(name) {
    var mode = byId("time_mode");
    if (!mode) return;
    if (name === "end" || name === "end_custom") mode.value = "end";
    if (name === "duration") mode.value = "duration";
  }
  form.addEventListener("input", function (e) {
    var el = e.target;
    if (!el || !el.name) return;
    lastEdited = el.name;
    noteTimeEdit(el.name);
    updateAttention();
    var typing = el.tagName === "INPUT" && (el.type === "text" || el.type === "search" || el.type === "number" || el.type === "tel") || el.tagName === "TEXTAREA";
    if (el.name === "suite" && e.isTrusted) noteSuite("");   // typed by hand: the note about where it came from no longer applies
    schedule(typing ? 350 : 60);
  });
  form.addEventListener("change", function (e) {
    var el = e.target;
    if (!el || !el.name) return;
    if (!e.cancelable) {  // a change the user made, not one the script dispatched while filling a value
      lastEdited = el.name;
      noteTimeEdit(el.name);
      schedule(60);
    }
    if (el.name === "requester") loadPastPhones();
    updateAttention();
  });

  // "Add it": the subject and description as the server wrote them, with what they lacked (the requester's phone on
  // the Requester line; on a telephonic job, the line saying who calls whom)
  var toDescriptionBtn = byId("phone_to_description_btn");
  if (toDescriptionBtn) {
    toDescriptionBtn.addEventListener("click", function () {
      [["data-fix-subject", "subject"], ["data-fix-description", "description"]].forEach(function (pair) {
        var text = form.getAttribute(pair[0]), box = byId(pair[1]);
        if (!text || !box) return;
        box.value = text;
        box.dispatchEvent(new Event("input", {bubbles: true}));
      });
    });
  }

  // Apt/Suite/Room #: say where a value came from when the page filled it in
  function noteSuite(text) {
    var note = byId("suite_note");
    if (!note) return;
    note.textContent = text || "";
    note.hidden = !text;
  }

  // The requester's phone question: the numbers they gave on their latest appointments, one click each.
  // Looked up when the requester is chosen (a few reads in Boostlingo), never while typing.
  var pastPhones = byId("past_phones"), pastController = null;
  function loadPastPhones() {
    if (!pastPhones) return;
    var input = byId(pastPhones.getAttribute("data-for"));
    var requester = form.elements.requester ? form.elements.requester.value : "";
    if (pastController) pastController.abort();
    pastPhones.innerHTML = "";
    pastPhones.hidden = !requester;
    if (!requester || !input) return;
    pastController = window.AbortController ? new AbortController() : null;
    pastPhones.appendChild(textNode("span", "muted small", "Looking up the numbers this requester gave before…"));
    var url = form.getAttribute("data-requester-phones") + "?account=" + encodeURIComponent(form.elements.account.value) + "&requester=" + encodeURIComponent(requester);
    fetch(url, {signal: pastController ? pastController.signal : undefined, credentials: "same-origin"})
      .then(function (r) { return r.json(); })
      .then(function (data) {
        pastPhones.innerHTML = "";
        if (data.error) { pastPhones.appendChild(textNode("span", "muted small", "Couldn't look up earlier numbers: " + data.error)); return; }
        var list = data.phones || [], seen = data.looked_at || 0;
        if (!list.length) {
          pastPhones.appendChild(textNode("span", "muted small", seen ? "No phone number on this requester's last " + seen + (seen === 1 ? " appointment." : " appointments.")
            : "This requester has no earlier appointments in this account."));
          return;
        }
        pastPhones.appendChild(textNode("span", "muted small", "Given before:"));
        list.forEach(function (p) {
          var item = textNode("span", "past-value", "");
          var b = textNode("button", "btn quiet small", p.number);
          b.type = "button";
          b.title = "Use this number";
          b.addEventListener("click", function () {
            input.value = p.number;
            input.dispatchEvent(new Event("input", {bubbles: true}));
            input.focus();
          });
          item.appendChild(b);
          item.appendChild(textNode("span", "muted small", "on " + p.times + " of the last " + seen + (p.last ? ", latest " + p.last : "")));
          pastPhones.appendChild(item);
        });
      })
      .catch(function (err) {
        if (err && err.name === "AbortError") return;
        pastPhones.innerHTML = "";
        pastPhones.appendChild(textNode("span", "muted small", "Couldn't reach IRCO lookup for the earlier numbers."));
      });
  }
  loadPastPhones();
  form.addEventListener("submit", function (e) {
    // Enter in a text box: update in place instead of reloading
    if (document.activeElement && document.activeElement.tagName === "INPUT") {
      e.preventDefault();
      refresh();
    }
  });

  // Invite list: "Add" another row (scheduled calls)
  var inviteAdd = byId("invite_add"), inviteRows = byId("invite_rows");
  if (inviteAdd && inviteRows) {
    inviteAdd.hidden = false;
    inviteAdd.addEventListener("click", function () {
      var first = inviteRows.querySelector(".invite-row");
      if (!first) return;
      var row = first.cloneNode(true);
      Array.prototype.forEach.call(row.querySelectorAll("input"), function (i) { i.value = ""; });
      inviteRows.appendChild(row);
      row.querySelector("input").focus();
    });
  }

  // Requestor: re-read the account's requesters (someone may have just been added in Boostlingo)
  var requesterRefresh = byId("requester_refresh"), requesterStatus = byId("requester_status");
  if (requesterRefresh) {
    requesterRefresh.addEventListener("click", function (e) {
      e.preventDefault();
      var select = byId("requester");
      var current = select.value;
      requesterRefresh.disabled = true;
      requesterStatus.textContent = "Refreshing…";
      fetch(form.getAttribute("data-requesters") + "?account=" + encodeURIComponent(form.elements.account.value), {credentials: "same-origin"})
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (data.error) { requesterStatus.textContent = data.error; return; }
          var before = select.options.length - 1;
          fillSelect(select, data.requesters || [], current, "Not specified");
          select.dispatchEvent(new Event("change", {bubbles: true, cancelable: true}));  // the combobox shows the label again
          var added = select.options.length - 1 - before;
          requesterStatus.textContent = (select.options.length - 1) + " requesters" + (added > 0 ? ", " + added + " new" : added < 0 ? ", " + (-added) + " removed" : ", no change");
          if (!select.value && current) requesterStatus.textContent += "; the one chosen before is gone";
          updateAttention();
        })
        .catch(function () { requesterStatus.textContent = "Couldn't reach IRCO lookup."; })
        .then(function () { requesterRefresh.disabled = false; });
    });
  }

  // "Needs: ..." pills jump to the field: scroll, focus, flash
  var missingBox = byId("missing");
  function jumpTo(selector) {
    var el = null;
    try { el = form.querySelector(selector); } catch (e) { el = null; }
    if (!el) return;
    var block = el.closest(".field-grid > *, .booking-row, .invite-row, section") || el;
    var visible = block;
    while (visible && visible !== form && (visible.hidden || getComputedStyle(visible).display === "none")) visible = visible.parentElement;
    (visible || block).scrollIntoView({block: "center", behavior: "smooth"});
    var shown = function (c) { return c && !c.hidden && c.offsetParent !== null; };
    var focusable = el.matches("input, select, textarea, button") ? el : null;
    if (!focusable) {
      var candidates = Array.prototype.slice.call(el.querySelectorAll("input:not([type=hidden]), select, textarea"));
      focusable = candidates.filter(shown)[0] || candidates.filter(function (c) {  // a hidden select behind a combobox
        return c.tagName === "SELECT" && c.previousElementSibling && c.previousElementSibling.classList.contains("combo-ui");
      })[0] || null;
    }
    if (focusable && focusable.tagName === "SELECT" && !shown(focusable) && focusable.previousElementSibling && focusable.previousElementSibling.classList.contains("combo-ui")) {
      focusable = focusable.previousElementSibling.querySelector("input");
    }
    if (focusable && focusable.type === "radio") focusable = form.querySelector("input[name=" + focusable.name + "]:checked") || focusable;
    setTimeout(function () { if (focusable) focusable.focus({preventScroll: true}); }, 350);
    block.classList.remove("flash");
    void block.offsetWidth;
    block.classList.add("flash");
    setTimeout(function () { block.classList.remove("flash"); }, 1800);
  }
  if (missingBox) {
    missingBox.addEventListener("click", function (e) {
      var b = e.target.closest("button[data-target]");
      if (b) jumpTo(b.getAttribute("data-target"));
    });
  }

  // Save to Boostlingo: ask, confirm, post the form's state, show what was created
  var saveBtn = byId("save_btn"), saveHint = byId("save_hint"), saveConfirm = byId("save_confirm"), saveResults = byId("save_results");
  var saveCopy = byId("save_copy"), saveCopyText = byId("save_copy_text"), saveCopyBtn = byId("save_copy_btn");

  // "NUMBER MM/DD/YYYY" per created appointment, ready to paste out
  function showCopyLines(results) {
    if (!saveCopy) return;
    var lines = results.filter(function (r) { return r.ok && r.number; })
      .map(function (r) { return r.number + (r.date ? " " + r.date : ""); });
    saveCopy.hidden = lines.length === 0;
    if (!lines.length) return;
    saveCopyText.value = lines.join("\n");
    saveCopyText.rows = Math.max(2, lines.length);
    saveCopyBtn.textContent = "Copy";
  }
  if (saveCopyBtn) {
    saveCopyBtn.addEventListener("click", function () {
      var done = function () { saveCopyBtn.textContent = "Copied"; setTimeout(function () { saveCopyBtn.textContent = "Copy"; }, 2000); };
      var fallback = function () { saveCopyText.focus(); saveCopyText.select(); try { document.execCommand("copy"); done(); } catch (e) { saveCopyBtn.textContent = "Select and copy"; } };
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(saveCopyText.value).then(done, fallback);
      else fallback();
    });
    saveCopyText.addEventListener("focus", function () { saveCopyText.select(); });
  }
  // Add to Watches: follow what was just created until an interpreter confirms, it is still unfilled, or it is canceled
  var saveWatch = byId("save_watch"), saveWatchBtn = byId("save_watch_btn"), saveWatchStatus = byId("save_watch_status");
  var watchNumbers = [];
  function showWatch(results) {
    if (!saveWatch) return;
    watchNumbers = results.filter(function (r) { return r.ok && r.number; }).map(function (r) { return String(r.number); });
    saveWatch.hidden = watchNumbers.length === 0;
    if (!watchNumbers.length) return;
    byId("save_watch_what").textContent = watchNumbers.length === 1 ? "appointment " + watchNumbers[0] : "the " + watchNumbers.length + " created appointments";
    saveWatchBtn.textContent = watchNumbers.length === 1 ? "Add to Watches" : "Add all " + watchNumbers.length + " to Watches";
    saveWatchBtn.disabled = false;
    saveWatchStatus.textContent = "";
    saveWatchStatus.className = "small";
  }
  function syncWatchHours() {
    var hours = byId("save_watch_hours");
    if (hours) hours.disabled = byId("save_watch_kind").value !== "unfilled";
  }
  if (saveWatchBtn) {
    byId("save_watch_kind").addEventListener("change", syncWatchHours);
    syncWatchHours();
    saveWatchBtn.addEventListener("click", function () {
      if (!watchNumbers.length) return;
      saveWatchBtn.disabled = true;
      saveWatchStatus.className = "small muted";
      saveWatchStatus.textContent = "Adding…";
      fetch(saveWatch.getAttribute("data-url"), {method: "POST", credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-Requested-With": "fetch"},
        body: JSON.stringify({numbers: watchNumbers, kind: byId("save_watch_kind").value,
                              hours: byId("save_watch_hours").value, note: byId("save_watch_note").value})})
        .then(function (r) { return r.json().then(function (d) { return {ok: r.ok && d.ok, data: d}; }); })
        .then(function (res) {
          saveWatchStatus.className = "small " + (res.ok ? "ok-text" : "error-text");
          saveWatchStatus.textContent = res.ok ? res.data.said + " " : (res.data.error || "Couldn't add the watch.");
          if (res.ok) {
            var a = textNode("a", "", "Open Watches");
            a.href = saveWatch.getAttribute("data-page");
            saveWatchStatus.appendChild(a);
          } else saveWatchBtn.disabled = false;
        })
        .catch(function () { saveWatchStatus.className = "small error-text"; saveWatchStatus.textContent = "Couldn't reach IRCO lookup."; saveWatchBtn.disabled = false; });
    });
  }
  var lastMissing = null, lastCount = null, savedQuery = null;
  function updateSaveBox(missing, count) {
    if (!saveBtn) return;
    lastMissing = missing || [];
    lastCount = count || 1;
    var changed = savedQuery !== null && savedQuery !== query();
    saveBtn.textContent = "Save " + lastCount + " to Boostlingo";
    var blocked = lastMissing.length > 0;
    saveBtn.disabled = blocked || (savedQuery !== null && !changed);
    byId("save_count").textContent = lastCount;
    if (blocked) saveHint.textContent = "Fill in what's still needed first.";
    else if (savedQuery !== null && !changed) saveHint.textContent = "Saved. Change something to save again, or start a new booking.";
    else saveHint.textContent = "Creates the appointment" + (lastCount === 1 ? "" : "s") + " in Boostlingo after you confirm.";
  }
  var broadcastBox = byId("broadcast"), saveBc = byId("save_bc"), requestedBox = byId("requested"), saveBcWho = byId("save_bc_who");
  // what the others get when someone is requested: "first" or "only", as the server last worked it out
  var requestedMode = saveBcWho && saveBcWho.getAttribute("data-mode") || "first";
  var saveBcWhen = byId("save_bc_when"), broadcastAt = byId("broadcast_at");
  function broadcastLater() { var r = form.querySelector("[name=broadcast_when]:checked"); return !!(r && r.value === "later"); }
  function syncBroadcastNote() {
    if (saveBc) saveBc.hidden = !(broadcastBox && broadcastBox.checked);
    if (saveBcWho) {
      var name = requestedBox ? requestedBox.value.trim() : "";
      saveBcWho.textContent = !name ? (saveBcWho.getAttribute("data-all") || "all eligible interpreters (banned ones skipped)")
        : requestedMode === "only" ? "only " + name : name + " first, and everyone else eligible " + saveBcWho.getAttribute("data-hours") + " later";
    }
    if (saveBcWhen) saveBcWhen.textContent = broadcastLater() && broadcastAt && broadcastAt.value ? " at " + broadcastAt.value.replace("T", " ") : "";
    if (broadcastAt) broadcastAt.disabled = false;
  }
  if (broadcastBox) broadcastBox.addEventListener("change", syncBroadcastNote);
  if (requestedBox) requestedBox.addEventListener("input", syncBroadcastNote);
  Array.prototype.forEach.call(form.querySelectorAll("[name=broadcast_when]"), function (r) { r.addEventListener("change", syncBroadcastNote); });
  if (broadcastAt) broadcastAt.addEventListener("input", function () { var later = form.querySelector("[name=broadcast_when][value=later]"); if (later) later.checked = true; syncBroadcastNote(); });

  // The Requested interpreter box, matched to Boostlingo's interpreters: under it, each name with the closest ones and
  // the one picked when that is clear. The picks (ids) go with the form, so the broadcast invites exactly them.
  // The same for the Don't invite box: whoever is picked there is left out of the broadcast.
  // byRequester: an "Ana" that fits several is settled by who has worked for the form's requester before.
  function namePicker(box, picks, pickedIds, byRequester) {
    if (!box || !picks || !pickedIds) return;
    var timer = null, asked = null;
    function load() {
      var name = box.value.trim(), lang = form.elements.lang_to ? form.elements.lang_to.value : "";
      var params = {requested: name, lang_to: lang, ids: pickedIds.value};
      if (byRequester && form.elements.requester && form.elements.requester.value) {
        params.account = form.elements.account ? form.elements.account.value : "";
        params.requester = form.elements.requester.value;
      }
      var key = name + "|" + lang + "|" + (params.requester || "");
      if (key === asked) return;
      asked = key;
      if (!name) { picks.innerHTML = ""; pickedIds.value = ""; return; }
      picks.textContent = "Looking for them in Boostlingo…";
      var url = form.getAttribute("data-interpreters") + "?" + new URLSearchParams(params).toString();
      fetch(url, {credentials: "same-origin"})
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (key !== asked) return;   // the box has changed since
          if (data.error) { picks.textContent = data.error + " The broadcast will go by the name as written."; return; }
          picks.innerHTML = data.html || "";
          pickedIds.value = data.ids || "";
        })
        .catch(function () { if (key === asked) picks.textContent = "Couldn't look the names up; the broadcast will go by the name as written."; });
    }
    picks.addEventListener("change", function (e) {
      if (!e.target.classList.contains("pick-select")) return;
      pickedIds.value = Array.prototype.map.call(picks.querySelectorAll(".pick-select"), function (s) { return s.value; })
        .filter(function (v) { return v; }).join(",");
      var pill = e.target.parentNode.querySelector(".pill");
      if (pill) {
        pill.textContent = e.target.value ? "Picked" : "Choose one";
        pill.className = "pill " + (e.target.value ? "ok" : "warn");
      }
    });
    box.addEventListener("input", function () { clearTimeout(timer); timer = setTimeout(load, 700); });
    if (form.elements.lang_to) form.elements.lang_to.addEventListener("change", load);
    if (byRequester && form.elements.requester) form.elements.requester.addEventListener("change", load);
    load();
  }
  namePicker(requestedBox, byId("requested_picks"), byId("requested_ids"), true);
  namePicker(byId("excluded"), byId("excluded_picks"), byId("excluded_ids"));
  function broadcastText(bc) {
    if (!bc) return "";
    if (bc.said) return (bc.ok ? " " : " Created, but not broadcast: ") + bc.said;   // the server's own sentence
    if (!bc.ok) return " Created, but not broadcast: " + (bc.error || "Boostlingo refused it.");
    if (bc.scheduled) return " Broadcast scheduled for " + bc.due + (bc.requested ? ", only to " + bc.requested : "") + " (see Broadcasts in the header).";
    if (bc.requested) {
      var who = " Broadcast only to " + (bc.names || []).join(", ");
      if (bc.unmatched && bc.unmatched.length) who += " (not found: " + bc.unmatched.join(", ") + ")";
      if (bc.banned_names && bc.banned_names.length) who += " (banned, not invited: " + bc.banned_names.join(", ") + ")";
      return who + ".";
    }
    var t = " Broadcast to " + bc.sent + " interpreter" + (bc.sent === 1 ? "" : "s");
    var extra = [];
    if (bc.banned) extra.push(bc.banned + " banned skipped");
    if (bc.broadcast_only) extra.push("broadcast-only rule applied");
    if (bc.conflicts) extra.push(bc.conflicts + " with a conflict at that time");
    return t + (extra.length ? " (" + extra.join(", ") + ")" : "") + ".";
  }
  // In the save step, before anything is created: about how many interpreters the broadcast would invite, worked out
  // by the server from a similar booking (Boostlingo lists who is eligible only once an appointment exists).
  var bcPreview = byId("save_bc_preview"), previewAsked = 0;
  function loadBroadcastPreview() {
    if (!bcPreview) return;
    var asked = ++previewAsked;
    bcPreview.innerHTML = "";
    bcPreview.hidden = !(broadcastBox && broadcastBox.checked);
    if (bcPreview.hidden) return;
    bcPreview.appendChild(textNode("p", "hint", "Counting who the broadcast would go to…"));
    fetch(form.getAttribute("data-broadcast-preview") + "?" + query(), {credentials: "same-origin"})
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (asked !== previewAsked) return;   // closed or asked again since
        bcPreview.innerHTML = data.html || "";
        if (data.error) bcPreview.appendChild(textNode("p", "hint", "Couldn't count who it would go to: " + data.error));
        bcPreview.hidden = !bcPreview.firstChild;
      })
      .catch(function () { if (asked === previewAsked) { bcPreview.innerHTML = ""; bcPreview.appendChild(textNode("p", "hint", "Couldn't count who it would go to.")); } });
  }
  if (saveBtn) {
    // The preview scrolls on its own: bring what just appeared in it into view
    var reveal = function (node) { if (node && node.scrollIntoView) node.scrollIntoView({block: "nearest"}); };
    saveBtn.addEventListener("click", function () {
      syncBroadcastNote();
      var billingNote = byId("save_billing_note"), subjectBox = form.querySelector("[name=subject]");
      if (billingNote) billingNote.hidden = !(subjectBox && /\breq\.?\s*scheduling\s+call\b/i.test(subjectBox.value));   // core.text.is_scheduling_call
      saveConfirm.hidden = false; saveBtn.disabled = true; reveal(saveConfirm);
      loadBroadcastPreview();
    });
    byId("save_no").addEventListener("click", function () { previewAsked++; saveConfirm.hidden = true; updateSaveBox(lastMissing, lastCount); });
    byId("save_yes").addEventListener("click", function () {
      previewAsked++;
      saveConfirm.hidden = true;
      saveHint.textContent = "Saving…";
      var qs = query();
      // the scheduler has seen the duplicates list if it was showing; otherwise the server re-checks and asks
      var acknowledge = lastDupes.length > 0;
      fetch(form.getAttribute("data-save"), {method: "POST", credentials: "same-origin",
        headers: {"Content-Type": "application/json", "X-Requested-With": "fetch"}, body: JSON.stringify({query: qs, acknowledge: acknowledge})})
        .then(function (r) { return r.json().then(function (d) { return {ok: r.ok, data: d}; }); })
        .then(function (res) {
          saveResults.innerHTML = "";
          saveResults.hidden = false;
          if (saveCopy) saveCopy.hidden = true;
          if (saveWatch) saveWatch.hidden = true;
          if (res.ok && res.data.needs_ack) {  // duplicates found that weren't on screen yet: show them and ask again
            renderDupes(res.data.duplicates || []);
            dupesKey = dupesSignature(qs);
            saveResults.hidden = true;
            saveHint.textContent = "Not saved yet: possible duplicates found. Check them, then save again.";
            saveBtn.disabled = false;
            if (dupesBox) dupesBox.scrollIntoView({behavior: "smooth", block: "center"});
            return;
          }
          if (!res.ok || res.data.error) {
            saveResults.appendChild(textNode("li", "bad", res.data.error || "Boostlingo refused the save."));
            saveHint.textContent = "";
            saveBtn.disabled = false;
            reveal(saveResults);
            return;
          }
          var allOk = true;
          (res.data.results || []).forEach(function (r) {
            var li = document.createElement("li");
            li.className = r.ok ? "ok" : "bad";
            li.appendChild(textNode("strong", "", r.label));
            if (r.ok) {
              var span = textNode("span", "", "Created" + (r.number ? " as appointment " + r.number + ". " : ". " + (r.note || "")));
              if (r.boostlingo_url) { var a = textNode("a", "", "Open in Boostlingo"); a.href = r.boostlingo_url; a.target = "_blank"; a.rel = "noopener noreferrer"; span.appendChild(a); }
              if (r.number) { span.appendChild(document.createTextNode(" · ")); var b = textNode("a", "", "Open in IRCO lookup"); b.href = "/lookup?n=" + encodeURIComponent(r.number); span.appendChild(b); }
              li.appendChild(span);
              if (r.broadcast) {
                var bc = textNode("span", r.broadcast.ok ? "muted" : "error-text", broadcastText(r.broadcast));
                if (r.broadcast.ok && r.broadcast.names && r.broadcast.names.length) bc.title = r.broadcast.names.join(", ");
                li.appendChild(bc);
              }
              if (r.billing) li.appendChild(textNode("span", r.billing.ok ? "muted" : "error-text", " " + r.billing.said));
              if (r.follow_up) li.appendChild(textNode("span", r.follow_up.ok ? "muted" : "error-text", " " + r.follow_up.said));
            } else {
              allOk = false;
              li.appendChild(textNode("span", "error-text", "Not saved: " + (r.error || "")));
            }
            saveResults.appendChild(li);
          });
          showCopyLines(res.data.results || []);
          showWatch(res.data.results || []);
          savedQuery = allOk ? qs : null;
          updateSaveBox(lastMissing, lastCount);
          if (!allOk) saveHint.textContent = "Some appointments weren't created; fix what Boostlingo reported and save again.";
          reveal(saveCopy && !saveCopy.hidden ? saveCopy : saveResults);
        })
        .catch(function () { saveHint.textContent = "Couldn't reach IRCO lookup to save."; saveBtn.disabled = false; });
    });
  }

  // Location: type, pick a suggestion (saved location or real place); typed text alone is never an address
  var placeQ = byId("place_q"), placeKey = byId("place"), placeList = byId("place_list"), placeClear = byId("place_clear");
  var placeTimer = null, placeController = null, activeIndex = -1;
  var typedUnit = "";   // an apartment or unit in the text being typed ("... Apt 12"), as the server read it; a place has none
  function hideSuggestions() {
    if (!placeList) return;
    placeList.hidden = true;
    placeList.innerHTML = "";
    activeIndex = -1;
    if (placeQ) placeQ.setAttribute("aria-expanded", "false");
  }
  function pickSuggestion(li) {
    placeKey.value = li.getAttribute("data-key");
    placeQ.value = li.getAttribute("data-text");
    // The picked place replaces the typed text, and with it a unit that was typed there: keep it in its own box
    var suiteBox = byId("suite");
    if (typedUnit && suiteBox && !suiteBox.value.trim()) {
      suiteBox.value = typedUnit;
      noteSuite("“" + typedUnit + "” was taken from the address you typed. Check it.");
    }
    typedUnit = "";
    hideSuggestions();
    lastEdited = "place";
    schedule(60);
  }
  function showSuggestions(items) {
    placeList.innerHTML = "";
    var group = null;
    items.forEach(function (it) {
      if (!it.key) { var err = textNode("li", "note", it.detail); placeList.appendChild(err); return; }
      var g = it.saved ? "Saved locations" : "Addresses";
      if (g !== group) { placeList.appendChild(textNode("li", "group", g)); group = g; }
      var li = document.createElement("li");
      li.setAttribute("role", "option");
      li.setAttribute("data-key", it.key);
      li.setAttribute("data-text", it.label + (it.detail ? ", " + it.detail : ""));
      li.appendChild(textNode("span", "", it.label));
      if (it.detail) li.appendChild(textNode("small", "", it.detail));
      li.addEventListener("mousedown", function (e) { e.preventDefault(); pickSuggestion(li); });
      placeList.appendChild(li);
    });
    if (!items.length) placeList.appendChild(textNode("li", "note", "No match yet. Keep typing the street number, street and city."));
    placeList.hidden = false;
    placeQ.setAttribute("aria-expanded", "true");
  }
  function lookupPlaces() {
    var text = placeQ.value.trim();
    if (text.length < 3) { hideSuggestions(); return; }
    if (placeController) placeController.abort();
    placeController = window.AbortController ? new AbortController() : null;
    var onsite = form.querySelector("input[name=comm]:checked") && form.querySelector("input[name=comm]:checked").value === "onsite";
    var url = form.getAttribute("data-places") + "?q=" + encodeURIComponent(text) + "&account=" + encodeURIComponent(form.elements.account.value) + "&onsite=" + (onsite ? "1" : "0");
    fetch(url, {signal: placeController ? placeController.signal : undefined, credentials: "same-origin"})
      .then(function (r) { return r.json(); })
      .then(function (data) {
        typedUnit = data.unit || "";
        if (data.error) showSuggestions([{key: "", detail: data.error}]); else showSuggestions(data.suggestions || []);
      })
      .catch(function (err) { if (!err || err.name !== "AbortError") showSuggestions([{key: "", detail: "Couldn't look up addresses right now."}]); });
  }
  if (placeQ && placeKey && placeList) {
    placeQ.addEventListener("input", function () {
      placeKey.value = "";                      // the text changed: whatever was picked no longer applies
      clearTimeout(placeTimer);
      placeTimer = setTimeout(lookupPlaces, 250);
    });
    placeQ.addEventListener("keydown", function (e) {
      var options = placeList.querySelectorAll("li[role=option]");
      if (placeList.hidden || !options.length) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        activeIndex = e.key === "ArrowDown" ? Math.min(activeIndex + 1, options.length - 1) : Math.max(activeIndex - 1, 0);
        Array.prototype.forEach.call(options, function (o, i) { o.classList.toggle("active", i === activeIndex); });
      } else if (e.key === "Enter" && activeIndex >= 0) {
        e.preventDefault();
        pickSuggestion(options[activeIndex]);
      } else if (e.key === "Escape") {
        hideSuggestions();
      }
    });
    placeQ.addEventListener("blur", function () { setTimeout(hideSuggestions, 150); });
    placeQ.addEventListener("focus", function () { if (!placeKey.value && placeQ.value.trim().length >= 3) lookupPlaces(); });
    if (placeClear) {
      placeClear.hidden = false;
      placeClear.addEventListener("click", function () {
        placeKey.value = "";
        placeQ.value = "";
        placeQ.focus();
        lastEdited = "place";
        schedule(60);
      });
    }
  }

  // Dates: one or more per block, shown as chips; the text box holds them as "YYYY-MM-DD,YYYY-MM-DD"
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
  function parseDates(text) {
    return (text || "").split(/[,;\s]+/).filter(function (d) { return /^\d{4}-\d{2}-\d{2}$/.test(d); })
      .filter(function (d, i, all) { return all.indexOf(d) === i; }).sort();
  }
  function dateLabel(iso) {
    var d = new Date(iso + "T12:00:00");
    if (isNaN(d.getTime())) return iso;
    var now = new Date();
    return DAYS[d.getDay()] + ", " + MONTHS[d.getMonth()] + " " + d.getDate() + (d.getFullYear() !== now.getFullYear() ? ", " + d.getFullYear() : "");
  }
  function plusDays(iso, n) {
    var d = new Date(iso + "T12:00:00");
    d.setDate(d.getDate() + n);
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }
  function enhanceDates(ctrl) {
    if (ctrl.getAttribute("data-dates-ready")) return;
    ctrl.setAttribute("data-dates-ready", "1");
    var value = ctrl.querySelector(".dates-value"), chips = ctrl.querySelector(".chips");
    var tools = ctrl.querySelector(".search-row"), picker = ctrl.querySelector(".date-add");
    value.hidden = true;
    tools.hidden = false;
    function dates() { return parseDates(value.value); }
    function set(list) {
      value.value = list.join(",");
      render();
      lastEdited = value.name;
      value.dispatchEvent(new Event("input", {bubbles: true}));
    }
    function render() {
      chips.innerHTML = "";
      var list = dates();
      list.forEach(function (iso) {
        var chip = textNode("span", "chip", dateLabel(iso));
        var x = textNode("button", "", "×");
        x.type = "button";
        x.setAttribute("aria-label", "Remove " + dateLabel(iso));
        x.addEventListener("click", function () { set(list.filter(function (d) { return d !== iso; })); });
        chip.appendChild(x);
        chips.appendChild(chip);
      });
      if (!list.length) chips.appendChild(textNode("span", "hint", ctrl.closest(".booking-row") ? "No dates yet: same dates as the first booking" : "No date yet"));
    }
    function add(iso) {
      if (!iso) return;
      var list = dates();
      if (list.indexOf(iso) === -1) list.push(iso);
      set(list.sort());
      picker.value = "";
    }
    picker.addEventListener("change", function () { add(picker.value); });
    picker.addEventListener("keydown", function (e) { if (e.key === "Enter") { e.preventDefault(); add(picker.value); } });
    ctrl.querySelector("[data-add-date]").addEventListener("click", function () { add(picker.value); picker.focus(); });
    ctrl.querySelector("[data-add-week]").addEventListener("click", function () {
      var list = dates();
      var base = list.length ? list[list.length - 1] : (ctrl.closest(".booking-row") ? parseDates((form.elements.dates || {}).value).slice(-1)[0] : "");
      if (!base) { setStatus("Add a first date, then +1 week adds the following week.", true); picker.focus(); return; }
      add(plusDays(base, 7));
    });
    ctrl.querySelector(".dates-value").addEventListener("input", function (e) { if (e.isTrusted) render(); });
    render();
  }
  Array.prototype.forEach.call(form.querySelectorAll("[data-dates]"), enhanceDates);

  // More bookings: add, copy or remove rows; "Copy" keeps times and language and clears the dates
  var bookingRows = byId("booking_rows"), bookingAdd = byId("booking_add"), copyMain = byId("copy_main");
  function rowValues(row) {
    var get = function (name) { var el = row.querySelector("[name=" + name + "]"); return el ? el.value : ""; };
    return {dates: get("b_dates"), start: get("b_start"), end: get("b_end"), duration: get("b_duration"), lang: get("b_lang_to"), copies: get("b_copies")};
  }
  function blankRow() {
    return Array.prototype.slice.call(bookingRows.querySelectorAll(".booking-row")).filter(function (r) {
      var v = rowValues(r); return !v.dates && !v.start && !v.end && !v.duration && !v.lang;
    })[0];
  }
  function addRow(values) {
    var rows = bookingRows.querySelectorAll(".booking-row");
    var row = rows[rows.length - 1].cloneNode(true);
    Array.prototype.forEach.call(row.querySelectorAll(".combo-ui"), function (ui) { ui.remove(); });
    Array.prototype.forEach.call(row.querySelectorAll("input"), function (i) { i.value = ""; i.hidden = false; });
    Array.prototype.forEach.call(row.querySelectorAll("select"), function (sel) { sel.selectedIndex = 0; sel.hidden = false; sel.removeAttribute("data-combo"); });
    var dc = row.querySelector("[data-dates]");
    dc.removeAttribute("data-dates-ready");
    dc.querySelector(".chips").innerHTML = "";
    dc.querySelector(".search-row").hidden = true;
    if (values) {
      row.querySelector("[name=b_dates]").value = values.dates || "";
      row.querySelector("[name=b_start]").value = values.start || "";
      row.querySelector("[name=b_end]").value = values.end || "";
      row.querySelector("[name=b_duration]").value = values.duration || "";
      row.querySelector("[name=b_lang_to]").value = values.lang || "";
      row.querySelector("[name=b_copies]").value = values.copies || "";
    }
    bookingRows.appendChild(row);
    wireRow(row);
    Array.prototype.forEach.call(row.querySelectorAll("select.combo"), enhanceCombo);
    enhanceDates(dc);
    return row;
  }
  function wireRow(row) {
    var remove = row.querySelector("[data-remove]"), copy = row.querySelector("[data-copy]");
    if (remove) {
      remove.hidden = false;
      remove.addEventListener("click", function () {
        if (bookingRows.querySelectorAll(".booking-row").length > 1) row.remove();
        else {
          Array.prototype.forEach.call(row.querySelectorAll("input"), function (i) { i.value = ""; });
          Array.prototype.forEach.call(row.querySelectorAll("select"), function (s) { s.selectedIndex = 0; s.dispatchEvent(new Event("change", {bubbles: true, cancelable: true})); });
          row.querySelector(".dates-value").dispatchEvent(new Event("input", {bubbles: true}));
        }
        schedule(60);
      });
    }
    if (copy) {
      copy.hidden = false;
      copy.addEventListener("click", function () {
        var v = rowValues(row);
        v.dates = "";
        var target = blankRow();
        if (target) {
          target.querySelector("[name=b_start]").value = v.start;
          target.querySelector("[name=b_end]").value = v.end;
          target.querySelector("[name=b_duration]").value = v.duration;
          target.querySelector("[name=b_lang_to]").value = v.lang;
          target.querySelector("[name=b_copies]").value = v.copies || "";
          Array.prototype.forEach.call(target.querySelectorAll("select"), function (s) { s.dispatchEvent(new Event("change", {bubbles: true, cancelable: true})); });
        } else {
          target = addRow(v);
        }
        target.querySelector(".date-add").focus();
        schedule(60);
      });
    }
  }
  if (bookingRows && bookingAdd) {
    Array.prototype.forEach.call(bookingRows.querySelectorAll(".booking-row"), wireRow);
    bookingAdd.hidden = false;
    bookingAdd.addEventListener("click", function () { addRow().querySelector(".date-add").focus(); });
    if (copyMain) {
      byId("copy_main_wrap").hidden = false;
      copyMain.addEventListener("click", function () {
        // the first block's times and language, without its dates
        var mode = byId("time_mode") ? byId("time_mode").value : "duration";
        var startSel = form.elements.start, endSel = form.elements.end;
        var startVal = startSel && startSel.value === "other" ? "" : (startSel ? startSel.value : "");
        var endVal = endSel && endSel.value === "other" ? "" : (endSel ? endSel.value : "");
        var v = {dates: "", start: startVal, end: mode === "end" ? endVal : "", duration: mode === "duration" || !endVal ? (byId("duration") ? byId("duration").value : "") : "",
                 lang: form.elements.lang_to ? form.elements.lang_to.value : "", copies: byId("copies") && byId("copies").value !== "1" ? byId("copies").value : ""};
        var target = blankRow();
        if (target) {
          target.querySelector("[name=b_start]").value = v.start;
          target.querySelector("[name=b_end]").value = v.end;
          target.querySelector("[name=b_duration]").value = v.duration;
          target.querySelector("[name=b_lang_to]").value = v.lang;
          target.querySelector("[name=b_copies]").value = v.copies || "";
          Array.prototype.forEach.call(target.querySelectorAll("select"), function (s) { s.dispatchEvent(new Event("change", {bubbles: true, cancelable: true})); });
        } else {
          target = addRow(v);
        }
        target.scrollIntoView({block: "center", behavior: "smooth"});
        target.querySelector(".date-add").focus();
        schedule(60);
      });
    }
  }

  // Long dropdowns (languages, timezones, requesters): one field to type in, with the matching
  // options listed beneath it. The native <select> stays in the form (hidden) and holds the value.
  function enhanceCombo(select) {
    if (select.getAttribute("data-combo")) return;
    select.setAttribute("data-combo", "1");
    var blank = select.options[0] && select.options[0].value === "" ? select.options[0].textContent : "";
    var wrap = document.createElement("div");
    wrap.className = "combo-ui";
    var input = document.createElement("input");
    input.type = "text";
    input.className = "combo-input";
    input.autocomplete = "off";
    input.placeholder = blank || "Type to search…";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-label", select.getAttribute("aria-label") || select.id || select.name);
    var list = document.createElement("ul");
    list.className = "suggestions";
    list.setAttribute("role", "listbox");
    list.hidden = true;
    select.parentNode.insertBefore(wrap, select);
    wrap.appendChild(input);
    wrap.appendChild(list);
    select.hidden = true;

    var active = -1, shown = [];
    function allOptions() {
      return Array.prototype.filter.call(select.options, function (o) { return o.value !== ""; }).map(function (o) {
        return {value: o.value, label: o.textContent, group: o.parentElement.tagName === "OPTGROUP" ? o.parentElement.label : ""};
      });
    }
    function currentLabel() {
      var o = select.options[select.selectedIndex];
      return o && o.value !== "" ? o.textContent : "";
    }
    function close() {
      list.hidden = true;
      list.innerHTML = "";
      active = -1;
      input.setAttribute("aria-expanded", "false");
    }
    function highlight() {
      var opts = list.querySelectorAll("li[role=option]");
      Array.prototype.forEach.call(opts, function (o, i) { o.classList.toggle("active", i === active); });
      if (active >= 0 && opts[active] && opts[active].scrollIntoView) opts[active].scrollIntoView({block: "nearest"});
    }
    function render(text) {
      var q = text.trim().toLowerCase();
      var all = allOptions();
      shown = q ? all.filter(function (o) { return o.label.toLowerCase().indexOf(q) !== -1; }) : all;
      if (q) {
        shown.sort(function (x, y) {  // names that start with what was typed come first
          return (y.label.toLowerCase().indexOf(q) === 0) - (x.label.toLowerCase().indexOf(q) === 0);
        });
      }
      shown = shown.slice(0, 80);
      list.innerHTML = "";
      if (!shown.length) list.appendChild(textNode("li", "note", "No match for “" + text.trim() + "”"));
      var group = null;
      shown.forEach(function (o) {
        if (!q && o.group && o.group !== group) { list.appendChild(textNode("li", "group", o.group)); group = o.group; }
        var li = textNode("li", o.value === select.value ? "selected" : "", o.label);
        li.setAttribute("role", "option");
        li.setAttribute("data-value", o.value);
        li.addEventListener("mousedown", function (e) { e.preventDefault(); choose(o.value); });
        list.appendChild(li);
      });
      active = -1;
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      var sel = list.querySelector("li.selected");
      if (sel && sel.scrollIntoView) sel.scrollIntoView({block: "nearest"});
    }
    function choose(value) {
      select.value = value;
      input.value = currentLabel();
      close();
      lastEdited = select.name;
      select.dispatchEvent(new Event("change", {bubbles: true}));
    }
    input.value = currentLabel();
    input.addEventListener("focus", function () { input.select(); render(""); });
    input.addEventListener("click", function () { if (list.hidden) render(input.value === currentLabel() ? "" : input.value); });
    input.addEventListener("input", function () {
      render(input.value);
      if (input.value.trim() === "" && blank !== "" && select.value !== "") {
        select.value = "";
        lastEdited = select.name;
        select.dispatchEvent(new Event("change", {bubbles: true}));
      }
    });
    input.addEventListener("keydown", function (e) {
      var opts = list.querySelectorAll("li[role=option]");
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        if (list.hidden) { render(input.value); opts = list.querySelectorAll("li[role=option]"); }
        active = e.key === "ArrowDown" ? Math.min(active + 1, opts.length - 1) : Math.max(active - 1, 0);
        highlight();
      } else if (e.key === "Enter") {
        e.preventDefault();
        if (active >= 0 && opts[active]) choose(opts[active].getAttribute("data-value"));
        else if (shown.length === 1) choose(shown[0].value);
        else if (!list.hidden && shown.length && input.value.trim()) choose(shown[0].value);
      } else if (e.key === "Escape") {
        close();
        input.value = currentLabel();
      } else if (e.key === "Tab") {
        close();
        if (input.value.trim() && input.value !== currentLabel() && shown.length === 1) choose(shown[0].value);
        else input.value = currentLabel();
      }
    });
    input.addEventListener("blur", function () {
      setTimeout(function () { close(); input.value = currentLabel(); }, 120);
    });
    select.addEventListener("change", function () { input.value = currentLabel(); });
  }
  Array.prototype.forEach.call(form.querySelectorAll("select.combo"), enhanceCombo);
  checkDuplicates(query());  // the page may open already filled (a template link or a pasted request)
})();
