import json
from copy import deepcopy
from unittest import TestCase, main
from uuid import uuid4

from kalista_characters import ally_from_record, export_ally, get_ally_state, list_characters
from kalista_engine import DEFAULT, imported_friend, migrate

ALLY_ID = "legacy:companion"


class AllyTransferTests(TestCase):
    def setUp(self):
        data = deepcopy(DEFAULT)
        data["ally"] = imported_friend()
        self.data = migrate(data)
        self.campaign_id = uuid4().hex
        ally = self.data["ally"]
        ally["effects"].append({"kind": "shield", "name": "Щит", "value": 8, "duration": 2})
        ally["sheet_profile"]["inventory"].append({"future": {"nested": [1, None, False]}})
        ally["sheet_profile"]["stats"]["Сила"] += 4
        ally["future_field"] = {"additional": [{"key": "value"}]}

    def export(self):
        return export_ally(self.data, ALLY_ID, campaign_id=self.campaign_id)

    def test_complete_json_round_trip(self):
        original = deepcopy(self.data)
        record = self.export()
        self.assertEqual(record["character_id"], ALLY_ID)
        self.assertEqual(record["campaign_id"], self.campaign_id)
        self.assertEqual(record["state"], original["ally"])
        decoded = json.loads(json.dumps(record, ensure_ascii=False, allow_nan=False))
        restored = ally_from_record(self.data, decoded, campaign_id=self.campaign_id)
        self.assertEqual(restored, original["ally"])
        self.assertEqual(self.data, original)

    def test_nested_fields_are_detached_at_each_step(self):
        original = deepcopy(self.data)
        copy = get_ally_state(self.data, ALLY_ID)
        record = self.export()
        restored = ally_from_record(self.data, record, campaign_id=self.campaign_id)
        restored["sheet_profile"]["inventory"][-1]["future"]["nested"].clear()
        copy["sheet_profile"]["stats"]["Сила"] = 0
        record["state"]["effects"][0]["value"] = 0
        record["state"]["future_field"]["additional"][0]["key"] = "changed"
        self.assertEqual(self.data, original)
        self.assertEqual(record["state"]["sheet_profile"]["inventory"],
                         original["ally"]["sheet_profile"]["inventory"])
        self.assertEqual(restored["effects"], original["ally"]["effects"])
        self.assertEqual(restored["future_field"], original["ally"]["future_field"])

    def test_rename_keeps_id(self):
        self.data["ally"]["name"] = "Новое имя"
        record = self.export()
        registered = next(item for item in list_characters(self.data) if item.combat_token == "ally")
        self.assertEqual(record["character_id"], registered.character_id)
        self.assertEqual(ally_from_record(self.data, record, campaign_id=self.campaign_id)["name"],
                         "Новое имя")

    def test_reject_other_campaign_despite_matching_character_id(self):
        target = deepcopy(self.data)
        with self.assertRaisesRegex(ValueError, "другой кампании"):
            ally_from_record(target, self.export(), campaign_id=uuid4().hex)
        self.assertEqual(target, self.data)
        with self.assertRaisesRegex(ValueError, "другой кампании"):
            ally_from_record(target, self.export(), campaign_id=None)

    def test_original_campaign_scope(self):
        record = export_ally(self.data, ALLY_ID, campaign_id=None)
        self.assertEqual(ally_from_record(self.data, record, campaign_id=None), self.data["ally"])

    def test_corrupt_record_or_source_rejected_without_mutation(self):
        original = deepcopy(self.data)
        record = self.export()
        broken_state = deepcopy(record["state"])
        del broken_state["hp"]
        for broken in (
            dict(record, character_id="legacy:hero"),
            dict(record, state=broken_state),
            dict(record, state=dict(record["state"], actions=[None])),
            dict(record, state=dict(record["state"], extra=(1, 2))),
            dict(record, state=dict(record["state"], extra=float("nan"))),
            dict(record, extra="unexpected"),
        ):
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                ally_from_record(self.data, broken, campaign_id=self.campaign_id)
        with self.assertRaisesRegex(ValueError, "реестр"):
            export_ally({"ally": record["state"]}, ALLY_ID, campaign_id=self.campaign_id)
        with self.assertRaises(ValueError):
            export_ally(dict(self.data, ally=None), ALLY_ID, campaign_id=self.campaign_id)
        with self.assertRaises(ValueError):
            export_ally(self.data, ALLY_ID, campaign_id="../outside")
        self.assertEqual(self.data, original)


if __name__ == "__main__":
    main()
