"""Targeted coverage for the schema-34 ability extension and GM operations."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main

import kalista_abilities as a
import kalista_engine as e
from kalista_auth import Identity
from kalista_characters import HERO_ID, COMPANION_ID
from kalista_storage import (
    StaleState, create_snapshot, load_current_state, restore_snapshot, revision, write_state,
)

GM = Identity("gm", "gm")
PLAYER = Identity("player", "player")


def definition(name, activation, trigger, effects, **fields):
    return dict(name=name, description="", activation=activation, trigger=trigger, effects=effects,
                conditions=None, targets=["owner"], chance=1, costs={}, cooldown=0,
                charges=0, limits={}, enabled=True) | fields


def condition(field, op, value, **fields):
    return dict(field=field, op=op, value=value) | fields


def fixture():
    data = e.migrate_save(e.DEFAULT)
    a.put_resource(data, GM, dict(name="Ярость", description="", maximum=5, initial=2,
                                 restore={"turn_start": 1}, reset={"rest": "initial"}), resource_id="rage")
    melee = condition("attack_type", "eq", "melee")
    a.put_ability(data, GM, definition("Яростный удар", "active", "manual", [
        dict(id="power", kind="outgoing_multiplier", value=1.2,
             duration=dict(unit="until_event", event="attack_attempt", actor="owner", conditions=melee),
             stacking=dict(mode="refresh", limit=1)),
        dict(id="guard", kind="shield", value=3, duration=dict(unit="personal_turns", count=1)),
    ], costs={"rage": 1}, cooldown=2, charges=3, limits={"combat": 3}), ability_id="rage_strike")
    a.put_ability(data, GM, definition("Ответный удар", "reactive", "attack_attempt", [
        dict(id="return", kind="counterattack", value=20, damage_type="Физический", target="source"),
    ], conditions={"all": [melee, condition("distance", "le", 5)]}, targets=["source"],
       trigger_actor="target"), ability_id="riposte")
    a.put_ability(data, GM, definition("Последний резерв", "passive", "hp_changed", [
        dict(id="armor", kind="stat_modifier", stat="armor", value=2,
             scaling=dict(mode="linear", rate=1, max=300),
             duration=dict(unit="rounds", count=1), stacking=dict(mode="stack", limit=2)),
    ], conditions={"any": [condition("hp_percent", "le", 25, actor="owner"),
                           condition("hp", "le", 5, actor="owner")]}), ability_id="low_hp")
    return data


class AbilitiesTests(TestCase):
    def setUp(self):
        self.data = fixture()
        self.hero = e.participant(self.data, "player")
        self.ally = e.participant(self.data, "ally")

    def test_definitions_assignments_and_preserved_progress(self):
        for character in (HERO_ID, COMPANION_ID):
            a.assign_ability(self.data, GM, character, "rage_strike")
        hero = self.hero[a.OWNER_STATE]["abilities"]["rage_strike"]
        ally = self.ally[a.OWNER_STATE]["abilities"]["rage_strike"]
        hero.update(cooldown_left=2, charges_left=2)
        hero["uses"]["combat"] = 1
        a.configure_ability(self.data, GM, COMPANION_ID, "rage_strike", enabled=False)
        self.assertEqual(ally["charges_left"], 3)
        self.assertTrue(hero["enabled"])
        self.assertFalse(self.ally[a.OWNER_STATE]["abilities"]["rage_strike"]["enabled"])

        definitions = a.list_definitions(self.data, GM)["abilities"]
        first = definitions["rage_strike"]
        self.assertEqual(len(first["effects"]), 2)
        first.update(name="Новое имя", enabled=False)
        a.put_ability(self.data, GM, first, ability_id="rage_strike", update=True)
        self.assertEqual(self.hero[a.OWNER_STATE]["abilities"]["rage_strike"], hero)
        before = deepcopy(self.data)
        first["charges"] = 1
        with self.assertRaisesRegex(ValueError, "зарядов"):
            a.put_ability(self.data, GM, first, ability_id="rage_strike", update=True)
        self.assertEqual(self.data, before)

        first["charges"] = 3
        first["conditions"] = condition("uses", "lt", 3, actor="owner", scope="combat", ref="rage_strike")
        a.put_ability(self.data, GM, first, ability_id="rage_strike", update=True)
        clone_id = a.copy_ability(self.data, GM, "rage_strike", name="Копия")
        clone = a.list_definitions(self.data, GM)["abilities"][clone_id]
        self.assertEqual(clone["conditions"]["ref"], clone_id)
        self.assertNotIn(clone_id, self.hero[a.OWNER_STATE]["abilities"])
        a.revoke_ability(self.data, GM, HERO_ID, "rage_strike")
        self.assertNotIn("rage_strike", self.hero[a.OWNER_STATE]["abilities"])
        self.assertIn("rage_strike", self.ally[a.OWNER_STATE]["abilities"])

    def test_invalid_references_conditions_and_context(self):
        before = deepcopy(self.data)
        base = a.list_definitions(self.data, GM)["abilities"]["riposte"]
        for patch in (dict(conditions=condition("custom_expression", "eq", True)),
                      dict(conditions=condition("has_ability", "eq", True, actor="owner", ref="missing")),
                      dict(conditions=condition("hp", "lt", True, actor="owner")),
                      dict(conditions=condition("attack_type", "gt", "melee")),
                      dict(costs={"missing": 2}), dict(chance=float("nan")),
                      dict(effects=[dict(id="x", kind="python", value=0)])):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                a.put_ability(self.data, GM, base | patch)
        self.assertEqual(self.data, before)
        for event in ("attack_attempt", "hit", "damage_received"):
            a.validate_event_context(dict(trigger=event, origin="attack", source="ally", target="player",
                                          attack_type="melee", damage_type="Физический", distance=2,
                                          hp_before=10, hp_after=10, hp_lost=0))
        with self.assertRaisesRegex(ValueError, "потеря HP"):
            a.validate_event_context(dict(trigger="damage_received", origin="attack", hp_before=10,
                                          hp_after=9, hp_lost=2))

    def test_independent_resource_and_atomic_failures(self):
        for character in (HERO_ID, COMPANION_ID):
            a.assign_resource(self.data, GM, character, "rage")
        self.assertEqual(a.gain_resource(self.data, GM, HERO_ID, "rage", 3), 5)
        self.assertEqual(a.spend_resource(self.data, GM, HERO_ID, "rage", 1), 4)
        self.assertEqual(self.ally[a.OWNER_STATE]["resources"]["rage"]["current"], 2)
        before = deepcopy(self.data)
        for operation, amount in ((a.gain_resource, 2), (a.spend_resource, 5), (a.gain_resource, -1)):
            with self.assertRaises(ValueError):
                operation(self.data, GM, HERO_ID, "rage", amount)
            self.assertEqual(self.data, before)
        with self.assertRaises(ValueError):
            a.set_resource(self.data, GM, HERO_ID, "rage", maximum=3)
        self.assertEqual(self.data, before)
        a.set_resource(self.data, GM, HERO_ID, "rage", maximum=8, current=7)
        self.assertEqual(a.spend_resource(self.data, GM, HERO_ID, "rage", 2), 5)
        a.set_resource(self.data, GM, HERO_ID, "rage", use_definition_maximum=True)
        self.assertEqual(self.hero[a.OWNER_STATE]["resources"]["rage"], {"current": 5})

    def test_scaling_from_base(self):
        levels = [1, 100, 500, 1000, 1650]
        rules = [
            (None, [100]*5),
            (dict(mode="fixed", min=110), [110]*5),
            (dict(mode="linear", rate=2, max=1000), [100, 298, 1000, 1000, 1000]),
            (dict(mode="percent", rate=1), [100, 199, 599, 1099, 1749]),
            (dict(mode="step", rate=5, levels=100), [100, 100, 120, 145, 180]),
            (dict(mode="threshold", thresholds=[dict(level=500, value=120), dict(level=1000, value=200)]),
             [100, 100, 120, 200, 200]),
        ]
        for rule, answers in rules:
            self.assertEqual([a.preview_value(100, level, rule) for level in levels], answers)
        self.assertEqual(a.preview_value(100, 1650, dict(mode="fixed", max=400), override=450), 400)
        with self.assertRaises(ValueError):
            a.preview_value(100, 1651)
        a.assign_ability(self.data, GM, HERO_ID, "low_hp")
        a.configure_ability(self.data, GM, HERO_ID, "low_hp", overrides={"armor": 42})
        before = deepcopy(self.data)
        for _ in range(2):
            self.assertEqual(a.preview_ability(self.data, GM, "low_hp", 500), {"armor": 300})
            self.assertEqual(a.preview_ability(self.data, GM, "low_hp", 500, character_id=HERO_ID), {"armor": 42})
        self.assertEqual(self.data, before)

    def test_storage_round_trip_and_rejections(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "kalista_save.json"
            legacy = e.migrate_save(e.DEFAULT)
            current = write_state(path, legacy, revision(""), e.migrate_save)
            raw = path.read_bytes()
            self.assertEqual(load_current_state(path), (legacy, current))
            self.assertEqual(path.read_bytes(), raw)
            current = write_state(path, self.data, current, e.migrate_save)
            snapshot = create_snapshot(path)
            _, current = a.write_ability_operation(path, GM, current, a.assign_ability, HERO_ID, "riposte")
            candidate, cold = load_current_state(path)
            self.assertEqual(cold, current)
            self.assertIn("riposte", e.participant(candidate, "player")[a.OWNER_STATE]["abilities"])
            self.assertEqual(e.migrate_save(json.loads(json.dumps(candidate))), candidate)
            exported = Path(folder) / "export.json"
            write_state(exported, e.migrate_save(json.loads(path.read_text())), revision(""), e.migrate_save)
            self.assertEqual(load_current_state(exported)[0], candidate)
            before = path.read_bytes()
            with self.assertRaises(ValueError):
                a.write_ability_operation(path, PLAYER, current, a.assign_resource, HERO_ID, "rage")
            with self.assertRaises(ValueError):
                a.write_ability_operation(path, Identity("gm", "player"), current, a.assign_resource,
                                          HERO_ID, "rage")
            with self.assertRaises(StaleState):
                a.write_ability_operation(path, GM, revision(""), a.assign_resource, HERO_ID, "rage")
            damaged = deepcopy(candidate)
            del damaged[a.COMPONENT]["abilities"]["riposte"]
            with self.assertRaisesRegex(ValueError, "неизвестная ссылка"):
                write_state(path, damaged, current, e.migrate_save)
            self.assertEqual(path.read_bytes(), before)
            exported.write_text(json.dumps(damaged))
            bad_bytes = exported.read_bytes()
            with self.assertRaisesRegex(ValueError, "неизвестная ссылка"):
                load_current_state(exported)
            self.assertEqual(exported.read_bytes(), bad_bytes)
            self.assertEqual(restore_snapshot(path, snapshot, current, e.migrate_save), self.data)
            self.data["combat_active"] = True
            with self.assertRaisesRegex(ValueError, "вне боя"):
                a.assign_resource(self.data, GM, HERO_ID, "rage")


if __name__ == "__main__":
    main()
