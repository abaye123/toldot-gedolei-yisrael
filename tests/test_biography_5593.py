"""Acceptance regressions for the actual cards reported in otzaria#5593.

These exercise the compact data consumed by Otzaria, using the checked-in
entries rather than a second set of test biographies. The source snapshots
pin the genealogy: Q2899009's descendant list nests Menachem Mendel under
Yuta and Moshe Prywes; Q7216658's family section identifies both marriages.

Run with: python -m unittest discover -s tests
"""

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from app_bundle import compact  # noqa: E402


def card(eid):
    entry = json.loads((ROOT / "data" / "entries" / f"{eid}.json").read_text(encoding="utf-8"))
    return compact(entry)


class Biography5593Tests(unittest.TestCase):
    def test_sfat_emet_father_is_not_linked_to_his_namesake_son(self):
        family = card("Q2891454")["family"]
        father = next(person for person in family if person["relation"] == "אביו")
        self.assertEqual(father["name"], "רבי אברהם מרדכי אלתר")
        self.assertNotIn("ref", father)

        sons = {person["ref"] for person in family if person["relation"] == "בנו"}
        self.assertEqual(sons, {"Q2623065", "Q7216658"})

    def test_nested_descendant_keeps_the_correct_generation_and_link(self):
        family = card("Q2899009")["family"]
        relative = next(person for person in family if person.get("ref") == "Q7216658")
        self.assertEqual(relative["relation"], "בעל נכדתו")
        self.assertEqual(relative["name"], card("Q7216658")["name"])

        # The other, direct son-in-law must stay direct and clickable.
        son_in_law = next(person for person in family if person.get("ref") == "Q11728331")
        self.assertEqual(son_in_law["relation"], "חתנו")

    def test_menachem_mendel_preserves_both_marriages(self):
        family = card("Q7216658")["family"]
        in_laws = {person["relation"]: person for person in family if person["relation"].startswith("חותנו")}
        self.assertEqual(set(in_laws), {"חותנו (בזיווג ראשון)", "חותנו (בזיווג שני)"})
        self.assertEqual(in_laws["חותנו (בזיווג ראשון)"]["ref"], "Q2899498")
        self.assertEqual(in_laws["חותנו (בזיווג שני)"]["name"], "הרב משה פריוויס")
        self.assertNotIn("ref", in_laws["חותנו (בזיווג שני)"])

    def test_menachem_mendel_preserves_father_and_brother_links(self):
        # The source article names both relationships explicitly. Wikidata has
        # their common father, but no direct sibling statement in these snapshots.
        family = {person["relation"]: person for person in card("Q7216658")["family"]}
        self.assertEqual(family["אביו"]["ref"], "Q2891454")
        self.assertEqual(family["אחיו"]["ref"], "Q2623065")


if __name__ == "__main__":
    unittest.main()
