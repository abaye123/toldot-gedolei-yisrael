"""Link people mentioned in entries (teachers, students, family) to their own entries.

Usage:
    python scripts/link_refs.py [--dry-run] [--entry ID]...

For every person-valued claim it sets `"ref": "<person id>"` (an id from
data/people.json) when the mentioned person can be identified:
  1. Wikidata: the entry's Wikidata snapshot names the relative/teacher/student
     as an item (P22 father, P1066 student of, P802 student, ...), and that
     item is a person in the registry whose names match the claim. Family
     properties must match the exact relation, never a pool of relatives.
  2. Registry: exactly one registry person has a matching name and an era
     compatible with this entry. Direct family relations also require matching
     Wikidata evidence (in either direction); names and eras do not prove kinship.
     For other family relations, a known direct relation blocks this fallback.
Anything else is left without `ref` and listed in data/review/refs-unresolved.csv.
Manual decisions: data/review/ref-overrides.json
    {"<entry id>|<field>|<claim value or family name>": "<person id>" | null}
Family-specific decisions take precedence over that legacy key:
    {"<entry id>|family|<relation>|<name>": "<person id>" | null}
Re-runnable: refs are recomputed every time (overrides win).
--entry may be repeated to regenerate only reviewed entries. --dry-run leaves
entries unchanged; the unresolved review CSV is still written. Scoped runs write
refs-unresolved-selected.csv so the full-corpus review report is preserved.
"""

import argparse
import csv
import json
import re
import sys
from functools import cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import names  # noqa: E402
from resolve import eras_compatible  # noqa: E402
from sources import wikidata  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
ENTRIES = ROOT / "data" / "entries"
PEOPLE = ROOT / "data" / "people.json"
REVIEW = ROOT / "data" / "review"
OVERRIDES = REVIEW / "ref-overrides.json"

# Fields whose claims name a person, and the Wikidata properties that back them.
PERSON_FIELDS = {
    "teachers": ("student_of",),
    "students": ("student",),
    "family": (),
}
# Match complete relation labels. In particular, "אביו החורג", "בן אחיו",
# and compound/uncertain relations must not be treated as a plain father/child.
FAMILY_PROPERTIES = {
    "אביו": "father", "אביה": "father",
    "אמו": "mother", "אמה": "mother",
    "בנו": "child", "בנה": "child", "בניו": "child",
    "בתו": "child", "בתה": "child", "בנותיו": "child",
    "אחיו": "sibling", "אחיה": "sibling",
    "אחותו": "sibling", "אחותה": "sibling",
    "אשתו": "spouse", "רעייתו": "spouse", "בעלה": "spouse",
}
INVERSE_FAMILY_PROPERTIES = {
    "father": ("child",), "mother": ("child",),
    "child": ("father", "mother"),
    "sibling": ("sibling",), "spouse": ("spouse",),
}
# Leading relation words in values like "אביו רבי מימון הדיין" / "בנו רבי אברהם".
RELATION_WORDS = re.compile(
    r"^(אביו|אמו|בנו|בניו|בתו|אחיו|אחותו|חמיו|חותנו|חתנו|גיסו|דודו|נכדו|אשתו|רעייתו|רבו|תלמידו|בן אחיו|בן אחותו)\s+")


def mentioned_name(text):
    """The person's name inside a claim value: no relation word, no description."""
    text = re.sub(r"\([^)]*\)", " ", names.fold(text))
    text = RELATION_WORDS.sub("", text.strip())
    text = re.split(r",|\s-\s|;|\sשמילא\s|\sבעל\s", text)[0]
    return text.strip()


def claim_texts(field, claim):
    value = claim["value"]
    if field == "family":
        return value["name"], [value["name"], value["relation"] + " " + value["name"]]
    return value, [value]


def linked_ids(facts, properties):
    return {v["id"] for prop in properties for v in facts.get(prop, []) if "id" in v}


def family_candidate_supported(pid, prop, source_qid, facts, people, facts_for):
    """Do not let the name fallback undo relation-specific Wikidata matching.

    Direct relations need positive evidence. More distant/compound relations
    retain the registry fallback only when no known direct relation contradicts
    it. Ambiguous cases can be resolved explicitly with a scoped override.
    """
    qid = people[pid]["links"].get("wikidata")
    forward = {p for p in INVERSE_FAMILY_PROPERTIES if qid in linked_ids(facts, (p,))}
    if prop in forward:
        return True
    if forward:
        return False
    # An inverse child fact proves parenthood, not whether this is the father
    # or mother. It must not override a different explicitly identified parent.
    if prop in ("father", "mother") and linked_ids(facts, (prop,)):
        return False
    candidate_facts = facts_for(pid) if source_qid and qid else {}
    inverse = {p for p in INVERSE_FAMILY_PROPERTIES
               if source_qid in linked_ids(candidate_facts, (p,))}
    if prop:
        return bool(inverse.intersection(INVERSE_FAMILY_PROPERTIES[prop]))
    return not inverse


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--entry", action="append", metavar="ID", help="only process this entry (repeatable)")
    args = ap.parse_args(argv)

    paths = sorted(ENTRIES.glob("*.json"))
    if args.entry:
        requested = set(args.entry)
        missing = requested - {p.stem for p in paths}
        if missing:
            ap.error("unknown entry IDs: " + ", ".join(sorted(missing)))
        paths = [p for p in paths if p.stem in requested]

    people = json.loads(PEOPLE.read_text(encoding="utf-8"))
    by_qid = {p["links"]["wikidata"]: pid for pid, p in people.items() if p["links"].get("wikidata")}
    by_key, by_loose = {}, {}
    for pid, p in people.items():
        for k in names.keys(p["names"]):
            by_key.setdefault(k, set()).add(pid)
        for k in names.loose_keys(p["names"]):
            by_loose.setdefault(k, set()).add(pid)
    overrides = json.loads(OVERRIDES.read_text(encoding="utf-8")) if OVERRIDES.exists() else {}

    @cache
    def facts_for(pid):
        raw = wikidata.load(pid)
        return wikidata.facts(raw)["facts"] if raw else {}

    unresolved, stats = [], {"wikidata": 0, "registry": 0, "override": 0, "unresolved": 0}
    for path in paths:
        entry = json.loads(path.read_text(encoding="utf-8"))
        eid, era = entry["id"], entry["era"]["value"]
        wd_id = entry["sources"].get("wikidata", {}).get("id")
        facts = facts_for(eid) if wd_id else {}
        changed = False
        for field, props in PERSON_FIELDS.items():
            for claim in entry["fields"][field]:
                display, texts = claim_texts(field, claim)
                override_keys = [f"{eid}|{field}|{display}"]
                family_prop = None
                claim_props = props
                if field == "family":
                    relation = claim["value"]["relation"]
                    override_keys.insert(0, f"{eid}|family|{relation}|{display}")
                    family_prop = FAMILY_PROPERTIES.get(names.fold(relation))
                    claim_props = (family_prop,) if family_prop else ()
                override_key = next((k for k in override_keys if k in overrides), None)
                linked_qids = linked_ids(facts, claim_props)
                key_set = names.keys([mentioned_name(t) for t in texts])
                ref, how = None, None
                if override_key is not None:
                    ref, how = overrides[override_key], "override"
                else:
                    wd_hits = {by_qid[q] for q in linked_qids if q in by_qid and by_qid[q] != eid
                               and key_set & names.keys(people[by_qid[q]]["names"])}
                    if len(wd_hits) == 1:
                        ref, how = wd_hits.pop(), "wikidata"
                    else:
                        def candidates(index, keys):
                            return {pid for k in keys for pid in index.get(k, ())
                                    if pid != eid and eras_compatible(people[pid]["era"], era)}

                        def supported(hits):
                            if field != "family":
                                return hits
                            return {pid for pid in hits if family_candidate_supported(
                                pid, family_prop, wd_id, facts, people, facts_for)}

                        name_hits = candidates(by_key, key_set)
                        reg_hits = supported(name_hits)
                        # An unmodelled relation cannot distinguish a known
                        # relative from a same-named stranger. Do not invent
                        # uniqueness by discarding that relative.
                        blocked_family = field == "family" and family_prop is None and reg_hits != name_hits
                        if not reg_hits and not blocked_family:  # spelling variants, e.g. trailing "מפוניבז'"
                            loose = names.loose_keys([mentioned_name(t) for t in texts])
                            loose_hits = candidates(by_loose, loose)
                            name_hits |= loose_hits
                            reg_hits = supported(loose_hits)
                            blocked_family = (field == "family" and family_prop is None
                                              and reg_hits != loose_hits)
                        # Era filtering must not break a tie between explicitly
                        # linked, same-named relatives.
                        if (len(reg_hits) == 1 and not blocked_family
                                and not (field == "family" and len(wd_hits) > 1)):
                            ref, how = reg_hits.pop(), "registry"
                        else:
                            unresolved.append([eid, field, display, mentioned_name(texts[0]),
                                               " | ".join(f"{p}: {people[p]['name']} ({people[p]['era']})"
                                                          for p in sorted(name_hits | wd_hits)[:6])])
                if ref and how:
                    stats[how] += 1
                else:
                    stats["unresolved"] += 1
                if claim.get("ref") != ref:
                    changed = True
                    if ref:
                        claim["ref"] = ref
                    else:
                        claim.pop("ref", None)
        if changed and not args.dry_run:
            path.write_text(json.dumps(entry, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    REVIEW.mkdir(parents=True, exist_ok=True)
    report_name = "refs-unresolved-selected.csv" if args.entry else "refs-unresolved.csv"
    with open(REVIEW / report_name, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["entry", "field", "value", "name_used", "candidates"])
        w.writerows(unresolved)
    print(f"refs: {stats}; unresolved -> data/review/{report_name}")


if __name__ == "__main__":
    main()
