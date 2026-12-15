"""Which Boostlingo language to book when a name fits several entries.

Boostlingo lists the same language more than once (Cantonese and Chinese (Cantonese); Mandarin and Chinese
(Mandarin); Arabic and its regional entries; many more), and interpreters are registered under one of them.
A booking under the wrong entry finds nobody. languages.json records, once, which entry to use for each
name: the one with the most distinct interpreters assigned to it over the last year of IRCO's appointments
(ties: the most appointments, then the plainer name). Every place that turns a language name into a
Boostlingo id (the New appointment paste, the intake page, the MCHD batch) asks here first.

    python localapp/languages.py --refresh      rebuild languages.json from Boostlingo (a year of appointments)
    python localapp/languages.py --show         the duplicate groups and the entry chosen for each
    python localapp/languages.py Cantonese      what "Cantonese" resolves to

languages.json: {"built": ..., "languages": [{"id", "name", "appointments", "interpreters"}],
                 "preferred": {"<name, lowercase>": id}}, where preferred holds every enabled language's own
name plus the base and bracketed words of the duplicated ones, each pointing at the chosen entry.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILE = HERE / "languages.json"
_cache: dict | None = None


def load() -> dict:
    global _cache
    if _cache is None:
        try:
            _cache = json.loads(FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _cache = {"languages": [], "preferred": {}}
    return _cache


def norm(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


# Words that, beside "spanish", mean Latin American Spanish ("Latin American Spanish", "Spanish (Latin America)",
# "Spanish Latino", "LatAm Spanish").
LATIN_AMERICAN = {"latin", "latino", "latina", "latinx", "latam", "american", "america", "latinoamericano"}


def booked_as(name: str) -> str:
    """The name, lowercase, that IRCO books a language under. Latin American Spanish, however it is written, is
    booked as Spanish: Boostlingo's "Latin American Spanish" and "Spanish Latin American" entries have no
    interpreters, and IRCO's Spanish interpreters are all registered under Spanish. Anything else: the name."""
    n = norm(name)
    words = set(re.split(r"[\s,/()-]+", n))
    if "spanish" in words and words & LATIN_AMERICAN and "sign" not in words:
        return "spanish"
    return n


def preferred_id(name: str) -> int | None:
    """The Boostlingo language id to book for a name, or None when the list has no opinion. A name written
    another way round ("Chinese Mandarin", "Cantonese Chinese") is tried word by word: one entry for all the
    words, or the entry whose own name carries all of them (Chinese (Cantonese) for "chinese cantonese").
    Latin American Spanish is Spanish (see booked_as)."""
    pref = load().get("preferred", {})
    n = booked_as(name)
    if n in pref:
        return pref[n]
    words = [w for w in re.split(r"[\s,/()-]+", n) if len(w) > 2]
    if len(words) < 2:
        return None
    if any(w not in pref for w in words):   # an unknown word may be a language of its own (Somali Maay): no opinion
        return None
    ids = {pref[w] for w in words}
    if len(ids) == 1:
        return ids.pop()
    for i in ids:
        if all(w in norm(name_of(i)) for w in words):
            return i
    return None


def name_of(language_id: int) -> str:
    return next((l["name"] for l in load().get("languages", []) if l["id"] == language_id), "")


def entry(language_id: int) -> dict:
    return next((l for l in load().get("languages", []) if l["id"] == language_id), {})


def language_check(language_id) -> dict | None:
    """When a booking's language entry isn't the one IRCO books that language under (the entry with the most
    interpreters), the better entry: {"booked", "booked_id", "booked_interpreters", "preferred", "preferred_id",
    "preferred_interpreters"}. None when the entry is the preferred one, or the list has no opinion."""
    booked = entry(language_id) if language_id else {}
    if not booked:
        return None
    pref = preferred_id(booked["name"])
    if not pref or pref == language_id:
        return None
    better = entry(pref)
    return {"booked": booked["name"], "booked_id": language_id, "booked_interpreters": booked.get("interpreters", 0),
            "preferred": better.get("name", ""), "preferred_id": pref, "preferred_interpreters": better.get("interpreters", 0)}


# --- Building the list ----------------------------------------------------------------------------------

def keys_for(name: str) -> set[str]:
    """The words a request might use for a language entry: "Chinese (Cantonese)" -> {chinese (cantonese),
    chinese, cantonese}; "Arabic - Egyptian" -> {arabic - egyptian, arabic, egyptian}."""
    n = norm(name)
    keys = {n}
    base = re.sub(r"\s*\(.*?\)|\s*-.*$", "", n).strip()
    if base:
        keys.add(base)
    keys |= {x.strip() for x in re.findall(r"\((.*?)\)", n) if x.strip()}
    keys |= {x.strip() for x in re.findall(r"-\s*(.+)$", n) if x.strip()}
    return keys


def build(client, months: int = 12) -> dict:
    """Count, per language entry, the appointments and distinct assigned interpreters over the last months."""
    langs = [l for l in client.dictionaries().get("languages") or [] if l.get("enabled") and l.get("id")]
    names = {l["id"]: (l.get("englishName") or l.get("name") or "") for l in langs}
    appts: Counter = Counter()
    terps: defaultdict[int, set] = defaultdict(set)
    end = datetime.now(timezone.utc)
    for k in range(months):
        b = end - timedelta(days=30 * (k + 1))
        e = end - timedelta(days=30 * k)
        for r in client.appointments_between(b.strftime("%Y-%m-%dT00:00:00Z"), e.strftime("%Y-%m-%dT23:59:59Z")):
            lid = r.get("languageToId")
            if not lid:
                continue
            appts[lid] += 1
            for i in r.get("interpreters") or []:
                if isinstance(i, dict) and i.get("id"):
                    terps[lid].add(i["id"])
    languages = [{"id": i, "name": n, "appointments": appts.get(i, 0), "interpreters": len(terps.get(i, ()))} for i, n in names.items()]
    # every key -> the candidate entries that claim it; the winner has the most interpreters
    claims: defaultdict[str, list] = defaultdict(list)
    for l in languages:
        for k in keys_for(l["name"]):
            claims[k].append(l)
    preferred = {}
    groups = {}
    for k, cands in claims.items():
        if len(cands) == 1:
            preferred[k] = cands[0]["id"]
            continue
        own = [l for l in cands if norm(l["name"]) == k]   # an entry named exactly this: it wins unless another has interpreters and it has none
        best = max(cands, key=lambda l: (l["interpreters"], l["appointments"], -len(l["name"])))
        if own and not (best["interpreters"] > own[0]["interpreters"] or (best["interpreters"] == own[0]["interpreters"] and best["appointments"] > own[0]["appointments"])):
            best = own[0]
        preferred[k] = best["id"]
        groups[k] = {"chosen": best["id"], "candidates": sorted(({"id": l["id"], "name": l["name"], "interpreters": l["interpreters"], "appointments": l["appointments"]} for l in cands), key=lambda c: -c["interpreters"])}
    return {"built": end.isoformat(timespec="seconds"), "months": months, "languages": sorted(languages, key=lambda l: l["name"]),
            "preferred": dict(sorted(preferred.items())), "groups": dict(sorted(groups.items()))}


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description="Which Boostlingo language entry to book for a name.")
    ap.add_argument("--refresh", action="store_true", help="rebuild languages.json from Boostlingo")
    ap.add_argument("--months", type=int, default=12)
    ap.add_argument("--show", action="store_true", help="the duplicate groups and what was chosen")
    ap.add_argument("name", nargs="?", help="a language name to resolve")
    a = ap.parse_args()
    if a.refresh:
        import os
        from dotenv import load_dotenv
        load_dotenv(HERE.parent / ".env")
        sys.path.insert(0, str(HERE))
        from boostlingo import Boostlingo
        client = Boostlingo(os.environ.get("BOOSTLINGO_BASE_URL") or "https://irco.interpretmanager.com",
                            os.environ.get("BOOSTLINGO_EMAIL", ""), os.environ.get("BOOSTLINGO_PASSWORD", ""))
        data = build(client, a.months)
        FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        global _cache
        _cache = data
        used = sum(1 for l in data["languages"] if l["appointments"])
        print(f"{len(data['languages'])} languages, {used} used in the last {a.months} months, {len(data['groups'])} names with more than one entry. Wrote {FILE}")
    if a.show or a.refresh:
        d = load()
        for k, g in d.get("groups", {}).items():
            chosen = next(c for c in g["candidates"] if c["id"] == g["chosen"])
            if any(c["interpreters"] or c["appointments"] for c in g["candidates"]):
                print(f"{k}: -> {chosen['name']} ({chosen['interpreters']} interpreters, {chosen['appointments']} appts)"
                      + "".join(f"\n    {c['name']}: {c['interpreters']} interpreters, {c['appointments']} appts" for c in g["candidates"] if c["id"] != g["chosen"]))
    if a.name:
        lid = preferred_id(a.name)
        print(f"{a.name!r} -> {lid} {name_of(lid) if lid else '(no match)'}")


if __name__ == "__main__":
    main()
