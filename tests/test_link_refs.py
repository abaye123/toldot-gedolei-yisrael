"""Regressions for relation-aware links (Otzaria/otzaria#5593)."""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import link_refs


def person(pid, name, era="acharonei_zmanenu", **extra):
    return {"id": pid, "name": name, "names": [name], "era": era,
            "born_ce": None, "died_ce": None, "links": {"wikidata": pid}, **extra}


def family(relation, name="אברהם מרדכי אלתר", ref=None):
    claim = {"value": {"relation": relation, "name": name}, "src": ["wikipedia"]}
    if ref:
        claim["ref"] = ref
    return claim


def entry(pid="Q1", family_claims=(), **fields):
    return {"id": pid, "era": {"value": "acharonei_zmanenu"},
            "sources": {"wikidata": {"id": pid}},
            "fields": {"teachers": [], "students": [], "family": list(family_claims), **fields}}


def snapshot(pid, **relations):
    properties = {v: k for k, v in link_refs.wikidata.PROPS.items()}
    return {"id": pid, "linked_labels": {}, "entity": {
        "claims": {properties[prop]: [
            {"mainsnak": {"snaktype": "value", "datavalue": {
                "type": "wikibase-entityid", "value": {"id": qid}}}}
            for qid in qids] for prop, qids in relations.items()}}}


class LinkRefsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.entries = self.root / "entries"
        self.entries.mkdir()
        self.review = self.root / "review"
        self.review.mkdir()
        self.people_file = self.root / "people.json"
        self.overrides_file = self.review / "ref-overrides.json"
        self.people = {"Q1": person("Q1", "יהודה אריה ליב אלתר"),
                       "Q2": person("Q2", "אברהם מרדכי אלתר")}
        self.raw = {}
        for name, value in (("ENTRIES", self.entries), ("PEOPLE", self.people_file),
                            ("REVIEW", self.review), ("OVERRIDES", self.overrides_file)):
            patcher = mock.patch.object(link_refs, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(link_refs.wikidata, "load", side_effect=lambda pid: self.raw.get(pid))
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_entry(self, value):
        path = self.entries / (value["id"] + ".json")
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return path

    def run_linker(self, *args, overrides=None):
        self.people_file.write_text(json.dumps(self.people, ensure_ascii=False), encoding="utf-8")
        if overrides is not None:
            self.overrides_file.write_text(json.dumps(overrides, ensure_ascii=False), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            link_refs.main(list(args))

    def claims(self, pid="Q1", field="family"):
        return json.loads((self.entries / (pid + ".json")).read_text(encoding="utf-8"))["fields"][field]

    def test_same_named_father_and_son_do_not_share_child_link(self):
        self.write_entry(entry(family_claims=[family("אביו", ref="Q2"), family("בנו", ref="Q2")]))
        self.raw["Q1"] = snapshot("Q1", child=["Q2"])
        self.raw["Q2"] = snapshot("Q2", father=["Q1"])
        self.run_linker()
        father, son = self.claims()
        self.assertNotIn("ref", father)
        self.assertEqual(son["ref"], "Q2")

    def test_name_era_and_plausible_years_do_not_prove_parentage(self):
        self.people["Q1"]["born_ce"] = 1847
        self.people["Q2"].update(era="acharonim", born_ce=1810, died_ce=1870)
        self.write_entry(entry(family_claims=[family("אביו", ref="Q2")]))
        self.run_linker()
        self.assertNotIn("ref", self.claims()[0])
        self.assertIn("Q2:", (self.review / "refs-unresolved.csv").read_text(encoding="utf-8-sig"))

    def test_only_correct_forward_property_disambiguates(self):
        self.people["Q3"] = person("Q3", "אברהם מרדכי אלתר")
        self.write_entry(entry(family_claims=[family("אביו"), family("בנו")]))
        self.raw["Q1"] = snapshot("Q1", father=["Q3"], child=["Q2"])
        self.run_linker()
        self.assertEqual([c["ref"] for c in self.claims()], ["Q3", "Q2"])

    def test_inverse_relation_supports_direct_family(self):
        cases = [("אביו", "child"), ("אמו", "child"), ("בנו", "father"),
                 ("בתו", "mother"), ("אחיו", "sibling"), ("אשתו", "spouse")]
        for relation, inverse_prop in cases:
            with self.subTest(relation=relation):
                self.write_entry(entry(family_claims=[family(relation)]))
                self.raw["Q2"] = snapshot("Q2", **{inverse_prop: ["Q1"]})
                self.run_linker()
                self.assertEqual(self.claims()[0]["ref"], "Q2")

    def test_conflicting_forward_relation_cannot_be_bypassed_by_inverse(self):
        self.write_entry(entry(family_claims=[family("אביו")]))
        self.raw["Q1"] = snapshot("Q1", child=["Q2"])
        self.raw["Q2"] = snapshot("Q2", child=["Q1"])
        self.run_linker()
        self.assertNotIn("ref", self.claims()[0])

    def test_inverse_parenthood_does_not_override_different_explicit_parent(self):
        for relation, prop in (("אביו", "father"), ("אמו", "mother")):
            with self.subTest(relation=relation):
                self.write_entry(entry(family_claims=[family(relation)]))
                self.raw["Q1"] = snapshot("Q1", **{prop: ["Q3"]})
                self.raw["Q2"] = snapshot("Q2", child=["Q1"])
                self.run_linker()
                self.assertNotIn("ref", self.claims()[0])

    def test_compound_and_extended_relations_do_not_borrow_direct_property(self):
        for relation in ("בן אחיו", "בנו החורג", "אבי אמו", "חתן נכדתו", "אביו (או מאבותיו)", "קרובו"):
            with self.subTest(relation=relation):
                self.write_entry(entry(family_claims=[family(relation, ref="Q2")]))
                self.raw["Q1"] = snapshot("Q1", child=["Q2"])
                self.run_linker()
                self.assertNotIn("ref", self.claims()[0])

    def test_extended_relation_cannot_bypass_known_inverse_direct_relation(self):
        self.write_entry(entry(family_claims=[family("נכדו", ref="Q2")]))
        self.raw["Q2"] = snapshot("Q2", father=["Q1"])
        self.run_linker()
        self.assertNotIn("ref", self.claims()[0])

    def test_compound_relation_does_not_choose_stranger_after_rejecting_relative(self):
        self.people["Q3"] = person("Q3", "אברהם מרדכי אלתר")
        self.write_entry(entry(family_claims=[family("אחיו הגדול", ref="Q2")]))
        self.raw["Q1"] = snapshot("Q1", sibling=["Q2"])
        self.run_linker()
        self.assertNotIn("ref", self.claims()[0])

    def test_extended_registry_fallback_preserved_without_conflicting_evidence(self):
        self.write_entry(entry(family_claims=[family("חותנו")]))
        self.run_linker()
        self.assertEqual(self.claims()[0]["ref"], "Q2")

    def test_ambiguous_wikidata_relatives_are_not_disambiguated_by_era(self):
        self.people["Q3"] = person("Q3", "אברהם מרדכי אלתר", era="rishonim")
        self.write_entry(entry(family_claims=[family("בנו")]))
        self.raw["Q1"] = snapshot("Q1", child=["Q2", "Q3"])
        self.run_linker()
        self.assertNotIn("ref", self.claims()[0])

    def test_same_named_parents_with_inverse_evidence_remain_ambiguous(self):
        self.people["Q3"] = person("Q3", "אברהם מרדכי אלתר")
        self.write_entry(entry(family_claims=[family("אביו")]))
        self.raw["Q2"] = snapshot("Q2", child=["Q1"])
        self.raw["Q3"] = snapshot("Q3", child=["Q1"])
        self.run_linker()
        self.assertNotIn("ref", self.claims()[0])

    def test_loose_name_fallback_also_needs_relation_evidence(self):
        self.people["Q2"] = person("Q2", "חיים סולובייצ'יק")
        self.write_entry(entry(family_claims=[family("אביו", "חיים סולוביצ'ק", ref="Q2")]))
        self.run_linker()
        self.assertNotIn("ref", self.claims()[0])
        self.raw["Q1"] = snapshot("Q1", father=["Q2"])
        self.run_linker()
        self.assertEqual(self.claims()[0]["ref"], "Q2")

    def test_scoped_null_overrides_legacy_link_without_affecting_same_named_son(self):
        self.write_entry(entry(family_claims=[family("אביו", ref="Q2"), family("בנו")]))
        self.raw["Q1"] = snapshot("Q1", child=["Q2"])
        self.run_linker(overrides={"Q1|family|אברהם מרדכי אלתר": "Q2",
                                   "Q1|family|אביו|אברהם מרדכי אלתר": None})
        father, son = self.claims()
        self.assertNotIn("ref", father)
        self.assertEqual(son["ref"], "Q2")

    def test_scoped_positive_override_precedes_legacy_null(self):
        self.write_entry(entry(family_claims=[family("אביו"), family("בנו")]))
        self.run_linker(overrides={"Q1|family|אברהם מרדכי אלתר": None,
                                   "Q1|family|בנו|אברהם מרדכי אלתר": "Q2"})
        father, son = self.claims()
        self.assertNotIn("ref", father)
        self.assertEqual(son["ref"], "Q2")

    def test_legacy_family_and_teacher_overrides_still_work(self):
        self.write_entry(entry(family_claims=[family("אביו")], teachers=[{"value": "הרב החסר", "src": []}]))
        self.run_linker(overrides={"Q1|family|אברהם מרדכי אלתר": "Q2",
                                   "Q1|teachers|הרב החסר": "Q2"})
        self.assertEqual(self.claims()[0]["ref"], "Q2")
        self.assertEqual(self.claims(field="teachers")[0]["ref"], "Q2")

    def test_explicit_override_can_resolve_compound_relationship(self):
        self.write_entry(entry(family_claims=[family("אחיו וחותנו")]))
        self.raw["Q1"] = snapshot("Q1", sibling=["Q2"])
        self.run_linker(overrides={"Q1|family|אחיו וחותנו|אברהם מרדכי אלתר": "Q2"})
        self.assertEqual(self.claims()[0]["ref"], "Q2")

    def test_self_links_are_not_created(self):
        self.write_entry(entry(family_claims=[family("אביו", "יהודה אריה ליב אלתר")]))
        self.raw["Q1"] = snapshot("Q1", father=["Q1"])
        self.run_linker()
        self.assertNotIn("ref", self.claims()[0])

    def test_teacher_and_student_registry_matching_is_preserved(self):
        self.write_entry(entry(teachers=[{"value": "רבי אברהם מרדכי אלתר", "src": []}],
                               students=[{"value": "אברהם מרדכי אלתר", "src": []}]))
        self.run_linker()
        self.assertEqual(self.claims(field="teachers")[0]["ref"], "Q2")
        self.assertEqual(self.claims(field="students")[0]["ref"], "Q2")

    def test_entry_selection_and_dry_run_leave_other_entries_unchanged(self):
        first = self.write_entry(entry(family_claims=[family("אביו", ref="Q2")]))
        second = self.write_entry(entry("Q3", family_claims=[family("אביו", ref="Q2")]))
        before_first, before_second = first.read_bytes(), second.read_bytes()
        full_report = self.review / "refs-unresolved.csv"
        full_report.write_text("existing full report", encoding="utf-8")
        self.run_linker("--entry", "Q1", "--dry-run")
        self.assertEqual(first.read_bytes(), before_first)
        self.assertEqual(second.read_bytes(), before_second)
        self.assertEqual(full_report.read_text(encoding="utf-8"), "existing full report")
        self.assertTrue((self.review / "refs-unresolved-selected.csv").exists())
        self.run_linker("--entry", "Q1", "--entry", "Q1")
        self.assertNotIn("ref", self.claims()[0])
        self.assertEqual(second.read_bytes(), before_second)

    def test_unknown_entry_id_fails_before_writes(self):
        path = self.write_entry(entry(family_claims=[family("אביו", ref="Q2")]))
        before = path.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            self.run_linker("--entry", "missing")
        self.assertEqual(raised.exception.code, 2)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.review / "refs-unresolved.csv").exists())


if __name__ == "__main__":
    unittest.main()
