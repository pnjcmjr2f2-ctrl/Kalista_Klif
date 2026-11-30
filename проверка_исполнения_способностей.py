"""Targeted tests of the execution paths and storage for 7Б."""
from copy import deepcopy
from pathlib import Path
import random
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import kalista_abilities as a
import kalista_ability_runtime as r
import kalista_engine as e
from kalista_characters import COMPANION_ID, HERO_ID
from kalista_storage import StaleState, create_snapshot, load_current_state, restore_snapshot, revision, undo_state, write_state
from проверка_пользовательских_способностей import GM, PLAYER, condition, definition, fixture


def item_template(name, slot="", **changes):
    return dict(name=name, description="", category="Артефакт", slot=slot, rarity="Обычный",
                bonuses={}, price=0, min_level=1, stackable=False, abilities=[], resources=[],
                use_ability=None, charges=0, scaling={}) | changes


class RuntimeTests(TestCase):
    def setUp(self):
        self.game = fixture()
        enemy = e.gen_enemy(1, "Обычный", False)
        enemy.update(id=1, name="Дозорный", effects=[], armor=0, hp=200, hp_max=200, agility=0, critical_chance=0)
        enemy["actions"] = [e.action_template("Удар", amount=20, reach="Ближняя")]
        self.game["enemies"] = [enemy]
        self.game["next_enemy_id"] = 2
        self.game["distances"] = {"ally|enemy:1": "Ближняя", "enemy:1|player": "Ближняя", "ally|player": "Ближняя"}
        ally = self.actor("ally")
        ally["armor"] = 0
        ally["counterattack_enabled"] = False
        ally["actions"] = [e.action_template("Проба", amount=20, reach="Ближняя")]
        e.validate_action_state(self.game)

    def actor(self, token):
        return e.participant(self.game, token)

    def hp(self, token):
        actor = self.actor(token)
        return actor[e.hp_fields(actor)[0]]

    def strike(self, source, *targets):
        return e.perform_action(self.game, source, self.actor(source)["actions"][0]["id"], list(targets))

    def record(self, token, key):
        return self.actor(token)[a.OWNER_STATE]["abilities"][key]

    def balance(self, token):
        return self.actor(token)[a.OWNER_STATE]["resources"]["rage"]["current"]

    def put(self, ident, activation, trigger, effects, **options):
        a.put_ability(self.game, GM, definition(ident, activation, trigger, effects, **options), ability_id=ident)

    def test_manual_buff_preview_expiry_rest_and_limits(self):
        before = deepcopy(self.game)
        with self.assertRaisesRegex(ValueError, "не назначена"):
            r.activate(self.game, PLAYER, COMPANION_ID, "rage_strike")
        self.assertEqual(self.game, before)
        a.assign_resource(self.game, GM, COMPANION_ID, "rage")
        a.assign_ability(self.game, GM, COMPANION_ID, "rage_strike")
        self.assertTrue(r.activate(self.game, PLAYER, COMPANION_ID, "rage_strike"))
        self.assertEqual(self.balance("ally"), 1)
        self.assertEqual(self.record("ally", "rage_strike")["charges_left"], 2)
        self.assertEqual(len(self.actor("ally")[r.TIMED]), 2)
        before = deepcopy(self.game)
        rng = random.getstate()
        preview = e.preview_action(self.game, "ally", self.actor("ally")["actions"][0], "enemy:1")
        self.assertEqual(preview["hp_max"], 24)
        self.assertEqual(self.game, before)
        self.assertEqual(rng, random.getstate())
        with self.assertRaises(ValueError):
            r.activate(self.game, PLAYER, COMPANION_ID, "rage_strike")
        with patch.object(e.random, "random", return_value=.99):
            self.strike("ally", "enemy:1")
            self.assertEqual(self.hp("enemy:1"), 176)
            self.strike("ally", "enemy:1")
            self.assertEqual(self.hp("enemy:1"), 156)
        self.assertFalse(any(row["effect"] == "power" for row in self.actor("ally").get(r.TIMED, ())))
        e.set_initiative(self.game, "ally", 999)
        e.start_combat(self.game)
        self.assertEqual(self.record("ally", "rage_strike")["cooldown_left"], 1)
        self.assertEqual(self.balance("ally"), 2)
        e.end_combat(self.game)
        self.assertNotIn(r.TIMED, self.actor("ally"))
        r.notify_change(self.game, "ally", self.hp("ally"), self.actor("ally").get("mana_current", 0), rest=True)
        self.assertEqual(self.record("ally", "rage_strike")["charges_left"], 3)
        self.assertEqual(self.record("ally", "rage_strike")["cooldown_left"], 0)
        a.set_resource(self.game, GM, COMPANION_ID, "rage", current=0)
        before = deepcopy(self.game)
        with self.assertRaises(ValueError):
            r.activate(self.game, PLAYER, COMPANION_ID, "rage_strike")
        self.assertEqual(self.game, before)

    def test_reaction_before_hit_dodge_and_shield(self):
        a.assign_ability(self.game, GM, COMPANION_ID, "riposte")
        e.add_effect(self.actor("ally"), dict(kind="shield", name="Щит", value=100))
        before_hp = self.hp("ally")
        with patch.object(e.random, "random", return_value=.99):
            self.strike("enemy:1", "ally")
        self.assertEqual(self.hp("ally"), before_hp)
        self.assertEqual(self.hp("enemy:1"), 180)
        with patch.object(e, "ranged_miss_chance", return_value=1), patch.object(e.random, "random", return_value=0):
            self.strike("enemy:1", "ally")
        self.assertEqual(self.hp("enemy:1"), 160)
        with patch.object(e, "ranged_miss_chance", return_value=0), patch.object(e, "evasion_chance", return_value=1), patch.object(e.random, "random", return_value=0):
            self.strike("enemy:1", "ally")
        self.assertEqual(self.hp("enemy:1"), 140)
        self.actor("enemy:1")["actions"][0]["reach"] = "Дальняя"
        with patch.object(e.random, "random", return_value=.99):
            self.strike("enemy:1", "ally")
        self.assertEqual(self.hp("enemy:1"), 140)

    def test_passive_threshold_and_recalculation(self):
        a.assign_ability(self.game, GM, COMPANION_ID, "low_hp")
        entry = a.list_definitions(self.game, GM)["abilities"]["low_hp"]
        for field in ("duration", "stacking"):
            del entry["effects"][0][field]
        a.put_ability(self.game, GM, entry, ability_id="low_hp", update=True)
        self.actor("ally")["hp"] = 4
        event = r.attack_context(self.game, "enemy:1", "ally", "Физический", "melee")
        baseline = deepcopy(self.actor("ally"))
        _, target, _ = r.prepare_damage(self.game, event, 20)
        self.assertGreater(e.effective_defense(target, "Физический"), self.actor("ally")["armor"])
        self.assertEqual(self.actor("ally"), baseline)
        e.apply_healing(self.actor("ally"), self.actor("ally")["hp_max"])
        _, target, _ = r.prepare_damage(self.game, event, 20)
        self.assertEqual(e.effective_defense(target, "Физический"), self.actor("ally")["armor"])
        for level, value in ((1, 2), (500, 300), (1650, 300)):
            self.assertEqual(a.preview_ability(self.game, GM, "low_hp", level)["armor"], value)

    def test_reaction_chain_caps_and_rolls_back_a_late_error(self):
        a.assign_ability(self.game, GM, HERO_ID, "riposte")
        a.assign_ability(self.game, GM, COMPANION_ID, "riposte")
        with patch.object(e.random, "random", return_value=.99):
            messages = self.strike("ally", "player")
        self.assertTrue(messages)
        self.assertEqual(self.record("player", "riposte")["uses"]["lifetime"], 1)
        self.assertEqual(self.record("ally", "riposte")["uses"]["lifetime"], 1)
        with patch.object(r, "LIMIT", 2):
            before = deepcopy(self.game)
            with self.assertRaisesRegex(ValueError, "предел"):
                self.strike("ally", "player")
            self.assertEqual(self.game, before)
        # Healing happens first, then an invalid resource change fails the whole activation.
        self.put("broken", "active", "manual", [dict(id="heal", kind="heal", value=10),
                 dict(id="resource", kind="resource_change", value=2, resource="rage")])
        a.assign_ability(self.game, GM, COMPANION_ID, "broken")
        before = deepcopy(self.game)
        with self.assertRaisesRegex(ValueError, "не назначен"):
            r.activate(self.game, PLAYER, COMPANION_ID, "broken")
        self.assertEqual(self.game, before)

    def test_death_reaction_observes_the_fallen_owner(self):
        self.put("last_breath", "reactive", "death", [
            dict(id="retaliation", kind="damage", damage_type="Физический", value=12, target="source")
        ], trigger_actor="target")
        a.assign_ability(self.game, GM, COMPANION_ID, "last_breath")
        self.actor("ally")["hp"] = 1
        with patch.object(e.random, "random", return_value=.99):
            self.strike("enemy:1", "ally")
        self.assertEqual(self.hp("ally"), 0)
        self.assertEqual(self.hp("enemy:1"), 188)
        self.assertEqual(self.record("ally", "last_breath")["uses"]["lifetime"], 1)

    def test_resource_events_rounds_scaling_and_stack_cap(self):
        e.recalc(self.game)
        resource = a.list_definitions(self.game, GM)["resources"]["rage"]
        resource.update(maximum_scaling=dict(mode="step", levels=100, rate=1))
        a.put_resource(self.game, GM, resource, resource_id="rage", update=True)
        a.assign_resource(self.game, GM, COMPANION_ID, "rage")
        self.put("refill", "reactive", "resource_restored", [
            dict(id="refill", kind="resource_change", resource="rage", value=1)
        ])
        self.put("casts", "passive", "round_end", [
            dict(id="charge", kind="outgoing_multiplier", value=1.5,
                 duration=dict(unit="rounds", count=2), stacking=dict(mode="stack", limit=2)),
        ])
        for ident in ("refill", "casts"):
            a.assign_ability(self.game, GM, COMPANION_ID, ident)
        e.set_initiative(self.game, "ally", 999)
        e.start_combat(self.game)
        self.assertEqual(self.balance("ally"), 4)
        self.assertEqual(self.record("ally", "refill")["uses"]["lifetime"], 1)
        self.actor("ally")[a.OWNER_STATE]["abilities"]["refill"]["enabled"] = False
        for _ in range(3):
            e.finish_round(self.game)
        self.assertEqual(len(self.actor("ally")[r.TIMED]), 2)
        e.end_combat(self.game)
        self.assertNotIn(r.TIMED, self.actor("ally"))
        self.actor("ally")["level"] = 500
        self.assertEqual(a.gain_resource(self.game, GM, COMPANION_ID, "rage",
                                         9 - self.balance("ally")), 9)

    def test_area_emits_one_cast_and_an_attempt_for_each_target(self):
        from kalista_area import cast_area_spell

        extra = deepcopy(self.actor("enemy:1"))
        extra.update(id=2, name="Вторая цель")
        self.game["enemies"].append(extra)
        self.game["next_enemy_id"] = 3
        self.game["distance_mode"] = "meters"
        self.game["positions"] = {"player": [0., 0.], "ally": [0., 15.],
                                  "enemy:1": [20., 0.], "enemy:2": [22., 0.]}
        caster = self.actor("player")
        caster["mana_current"] = caster["mana_max"]
        spell = caster["spells"][0]
        spell.update(reach="Любая", area_shape="circle", area_radius_m=3., range_m=30.)
        e.validate_action_state(self.game)
        with patch.object(r, "emit", wraps=r.emit) as observed, patch.object(e.random, "random", return_value=.99):
            a.assign_resource(self.game, GM, HERO_ID, "rage")
            cast_area_spell(self.game, spell, [21., 0.], final_damage=5)
        events = [(call.args[1], call.kwargs.get("target")) for call in observed.call_args_list]
        self.assertEqual([target for event, target in events if event == "spell_cast"], [None])
        self.assertEqual([target for event, target in events if event == "attack_attempt"], ["enemy:1", "enemy:2"])
        self.assertEqual([target for event, target in events if event == "damage_received"], ["enemy:1", "enemy:2"])
        self.assertTrue(all(isinstance(call.kwargs["ability_id"], str) for call in observed.call_args_list
                            if "ability_id" in call.kwargs))

    def test_runtime_persistence_revision_snapshot_and_undo(self):
        for owner in (HERO_ID, COMPANION_ID):
            a.assign_resource(self.game, GM, owner, "rage")
            a.assign_ability(self.game, GM, owner, "rage_strike")
        e.set_initiative(self.game, "ally", 999)
        e.start_combat(self.game)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            initial = write_state(path, self.game, revision(""), e.migrate_save)
            before = path.read_bytes()
            snapshot = create_snapshot(path)
            with self.assertRaises(ValueError):
                r.activate_saved(path, PLAYER, initial, HERO_ID, "rage_strike")
            self.assertEqual(path.read_bytes(), before)
            applied, actual = r.activate_saved(path, PLAYER, initial, COMPANION_ID, "rage_strike")
            self.assertTrue(applied)
            cold, cold_rev = load_current_state(path)
            self.assertEqual(actual, cold_rev)
            self.assertEqual(len(e.participant(cold, "ally")[r.TIMED]), 2)
            self.assertNotIn(r.TIMED, e.participant(cold, "player"))
            with self.assertRaises(StaleState):
                r.activate_saved(path, PLAYER, initial, COMPANION_ID, "rage_strike")
            restored, restored_rev = undo_state(path, actual, e.migrate_save)
            self.assertEqual(restored, self.game)
            write_state(path, cold, restored_rev, e.migrate_save)
            self.assertEqual(restore_snapshot(path, snapshot, load_current_state(path)[1], e.migrate_save), self.game)


    def register_test_actor(self, data, suffix, *, attack=20, mana_max=0, controller="player"):
        from kalista_characters import register_character
        from kalista_player_model import create_character_sheet

        ident, token = f"sample-{suffix}", f"character:sample-{suffix}"
        actor = create_character_sheet(f"Испытатель {suffix}", level=5, mana_max=mana_max,
                                       formula_adjustments={"attack": attack})
        register_character(data, ident, actor, combat_token=token, controller_role="player",
                           controller_id=controller)
        return ident, token

    def test_ash_reference_and_configurable_spell_chain(self):
        record = "embers"
        native = deepcopy(self.game)
        del native[a.COMPONENT]
        generic = deepcopy(native)
        ident, token = self.register_test_actor(generic, "embers")
        for data in (native, generic):
            target = e.participant(data, "enemy:1")
            target.update(hp=100000, hp_max=100000)
            target["resists"].update(Огонь=50, Тьма=50)
        e.recalc(native)
        caster = e.participant(native, "player")
        caster["mana_current"] = caster["mana_max"]
        fire = caster["spells"][0]
        fire.update(reach="Любая", area_radius_m=0)
        raw = e.spell_attack_raw(native, fire, "enemy:1")
        rank = caster["passives"]["ash_lady"].get("skill_rank", 1)
        fire_filter = {"all": [condition("attack_type", "eq", "spell"), condition("element", "eq", "Огонь")]}
        a.put_resource(generic, GM, dict(name="Угли", description="", initial=0, maximum=5,
                       restore={}, reset={"rest": "empty"}), resource_id=record)
        for ident_ability, spec in (
            ("focus", definition("Раскрыть жар", "active", "manual", [
                dict(id="penetration", kind="ignore_defense", value=30+rank-1, element="Огонь",
                     conditions=fire_filter, duration=dict(unit="until_event", event="action_resolved",
                     actor="owner", conditions=fire_filter, keep_after_combat=True, end_on_rest=True))
             ], costs={record: 5}, counts_action=False)),
            ("spark", definition("Искра", "active", "manual", [
                dict(id="fire", kind="damage", value=raw, damage_type="Огонь", attack_type="spell", target="selected"),
                dict(id="fuel", kind="resource_change", resource=record, value=1, clamp=True)])),
            ("shadow", definition("Тёмный заряд", "active", "manual", [
                dict(id="dark", kind="damage", value=raw, damage_type="Тьма", attack_type="spell", target="selected")])),
        ):
            a.put_ability(generic, GM, spec, ability_id=ident_ability)
            a.assign_ability(generic, GM, ident, ident_ability)
        a.assign_resource(generic, GM, ident, record)
        with self.assertRaisesRegex(ValueError, "ресурса"):
            r.activate(generic, PLAYER, ident, "focus")
        with patch.object(e.random, "random", return_value=.99):
            for _ in range(5):
                e.cast_spell(native, fire, "enemy:1")
                r.activate(generic, PLAYER, ident, "spark", target="enemy:1")
        self.assertEqual(e.participant(native, "player")["pepel"], 5)
        self.assertEqual(e.participant(generic, token)[a.OWNER_STATE]["resources"][record]["current"], 5)
        e.activate_pepel(native)
        r.activate(generic, PLAYER, ident, "focus")
        for data in (native, generic):
            e.start_combat(data)
            e.end_combat(data)
        self.assertTrue(e.participant(native, "player")["pepel_empower"])
        self.assertTrue(e.participant(generic, token)[r.TIMED])
        dark = next(spell for spell in e.participant(native, "player")["spells"] if spell["school"] == "Тьма")
        dark.update(reach="Любая", area_radius_m=0)
        with patch.object(e.random, "random", return_value=.99):
            e.cast_spell(native, dark, "enemy:1")
            r.activate(generic, PLAYER, ident, "shadow", target="enemy:1")
        self.assertTrue(e.participant(native, "player")["pepel_empower"])
        self.assertTrue(e.participant(generic, token)[r.TIMED])
        hp = [e.participant(data, "enemy:1")["hp"] for data in (native, generic)]
        with patch.object(e.random, "random", return_value=.99):
            # Equalize the old last-school bonus before comparing fire resistance.
            e.participant(native, "player")["last_school"] = "Огонь"
            e.cast_spell(native, fire, "enemy:1")
            r.activate(generic, PLAYER, ident, "spark", target="enemy:1")
        self.assertEqual(hp[0]-e.participant(native, "enemy:1")["hp"],
                         hp[1]-e.participant(generic, "enemy:1")["hp"])
        self.assertFalse(e.participant(native, "player")["pepel_empower"])
        self.assertNotIn(r.TIMED, e.participant(generic, token))
        a.set_resource(generic, GM, ident, record, current=5)
        e.participant(native, "player")["pepel"] = 5
        e.activate_pepel(native)
        r.activate(generic, PLAYER, ident, "focus")
        before = [e.participant(data, "enemy:1")["hp"] for data in (native, generic)]
        for data, actor in ((native, "player"), (generic, token)):
            e.add_effect(e.participant(data, actor), dict(kind="blind", name="Туман", value=50, duration=1))
        with patch.object(e.random, "random", return_value=0):
            e.cast_spell(native, fire, "enemy:1")
            r.activate(generic, PLAYER, ident, "spark", target="enemy:1")
        self.assertEqual([e.participant(data, "enemy:1")["hp"] for data in (native, generic)], before)
        self.assertFalse(e.participant(native, "player")["pepel_empower"])
        self.assertNotIn(r.TIMED, e.participant(generic, token))
        a.set_resource(generic, GM, ident, record, current=5)
        r.activate(generic, PLAYER, ident, "focus")
        from kalista_player_model import edit_player_sheet, sheet_snapshot

        rested = edit_player_sheet(generic, "rest", {}, sheet_snapshot(generic, "rest", character_id=ident),
                                   character_id=ident)
        self.assertNotIn(r.TIMED, e.participant(rested, token))
        self.assertEqual(e.participant(rested, token)[a.OWNER_STATE]["resources"][record]["current"], 0)

    def test_weapon_counter_reference_across_attack_outcomes(self):
        from kalista_engine import imported_friend

        native = deepcopy(self.game)
        del native[a.COMPONENT]
        original = imported_friend()
        native["characters"][COMPANION_ID] = original
        original["actions"] = [e.action_template("Проверочное оружие", shared_attack=True)]
        original["counterattack_enabled"] = True
        damage = e.weapon_attack_amount(original)
        generic = deepcopy(self.game)
        ident, token = self.register_test_actor(generic, "counter", attack=damage)
        a.put_ability(generic, GM, definition("Ответ оружием", "reactive", "attack_attempt", [
            dict(id="answer", kind="counterattack", damage_type="Физический", value=0,
                 weapon=True, target="source")], chance=.65, trigger_actor="target",
            reaction_timing="after_attack", conditions={"all": [
                condition("distance", "le", 5), condition("origin", "ne", "counterattack")
            ]}), ability_id="answer")
        a.assign_ability(generic, GM, ident, "answer")
        for miss, dodge, shield, roll, retaliation_dodge, distance in (
                (0, 0, 0, .64, 0, "Ближняя"), (1, 0, 0, .64, 0, "Ближняя"),
                (0, 1, 0, .64, 0, "Ближняя"), (0, 0, 100, .64, 0, "Ближняя"),
                (0, 0, 0, .65, 0, "Ближняя"), (0, 0, 0, .64, 1, "Ближняя"),
                (0, 0, 0, .64, 0, "Дальняя")):
            losses = []
            for base, victim in ((native, "ally"), (generic, token)):
                data = deepcopy(base)
                attacker = e.participant(data, "enemy:1")
                attacker.update(hp=1000, hp_max=1000)
                action = attacker["actions"][0]
                action["reach"] = "Любая"
                defender = e.participant(data, victim)
                data["distances"]["|".join(sorted((victim, "enemy:1")))] = distance
                if shield:
                    e.add_effect(defender, dict(kind="shield", name="Щит", value=shield))
                rolls = [0, roll, .5] if miss else [.5, roll, .5]
                with patch.object(e, "ranged_miss_chance", return_value=miss), patch.object(
                        e, "evasion_chance", side_effect=lambda target: retaliation_dodge if target["name"] == attacker["name"] else dodge), patch.object(
                        e.random, "random", side_effect=rolls):
                    e.perform_action(data, "enemy:1", action["id"], [victim])
                losses.append(1000-e.participant(data, "enemy:1")["hp"])
            self.assertEqual(losses, [round(damage), round(damage)] if roll < .65 and not retaliation_dodge
                             and distance == "Ближняя" else [0, 0])

    def test_enemy_generation_budget_locks_and_level(self):
        from kalista_enemy_generation import generate
        import kalista_enemy_templates as core
        import kalista_items as items

        self.put("guard", "active", "manual", [dict(id="guard", kind="shield", value=3)],
                 metadata={"archetype": "guardian", "power_cost": 2, "tags": ["defense"]})
        self.put("bolt", "active", "manual", [dict(id="bolt", kind="shield", value=2)],
                 metadata={"archetype": "mage", "power_cost": 2, "tags": ["magic"]})
        item = items.put_template(self.game, GM, item_template("Стража", "Кольцо 1", abilities=["guard"],
                                 metadata={"power_cost": 4}))
        no_metadata = items.put_template(self.game, GM, item_template("Недоступен", "Оружие 1"))
        config = dict(level=500, difficulty="Элитный", budget=2, max_abilities=1, max_properties=2)
        baseline = random.getstate()
        guardian, cost = generate(self.game, GM, **config, archetype="guardian", seed=2)
        mage, _ = generate(self.game, GM, **config, archetype="mage", seed=2)
        self.assertEqual(random.getstate(), baseline)
        self.assertEqual((guardian["abilities"], mage["abilities"], cost), (["guard"], ["bolt"], 2))
        self.assertNotEqual(guardian["actions"][0]["reach"], mage["actions"][0]["reach"])
        self.assertNotEqual(guardian["stats"]["armor"], mage["stats"]["armor"])
        self.assertFalse({item, no_metadata}.intersection(guardian["equipment"]))
        changed, _ = generate(self.game, GM, **config, archetype="guardian", seed=3, previous=guardian,
                              locked=["stats.hp_max", "properties"], group="stats")
        self.assertEqual(changed["stats"]["hp_max"], guardian["stats"]["hp_max"])
        self.assertNotEqual(changed["stats"]["armor"], guardian["stats"]["armor"])
        self.assertEqual(changed["abilities"], guardian["abilities"])
        empty = [generate(self.game, GM, level=level, difficulty="Обычный", archetype="mage", budget=0,
                          seed=3)[0] for level in (1, 500, 1650)]
        self.assertTrue(all(not record["abilities"] for record in empty))
        self.assertEqual([record["level"] for record in empty], [1, 500, 1650])
        tokens = core.add_group(self.game, GM, [guardian, mage])
        self.assertEqual(len(set(tokens)), 2)
        self.assertNotEqual(self.actor(tokens[0])["actions"], self.actor(tokens[1])["actions"])
        with self.assertRaises(ValueError):
            generate(self.game, PLAYER, **config, seed=1)

    def test_enemy_catalog_streamlit_constructor_and_battle(self):
        from shutil import copyfile
        from streamlit.testing.v1 import AppTest
        from проверка_авторизации import access
        import kalista_enemy_templates as core
        import kalista_items as items

        into = items.put_template(self.game, GM, item_template("Печать дозора", "Кольцо 1"))
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            script = path.with_name("kalista_app.py")
            copyfile(Path(__file__).with_name(script.name), script)
            write_state(path, self.game, revision(""), e.migrate_save)
            app = AppTest.from_file(str(script), default_timeout=25)
            app.secrets["access"] = access()

            def run():
                app.run()
                self.assertFalse(list(app.exception), list(app.exception))
                self.assertFalse(list(app.error), [entry.value for entry in app.error])

            def find(kind, label):
                return next(row for row in getattr(app, kind) if row.label == label)

            def click(label):
                find("button", label).click()
                run()

            run()
            app.selectbox(key="account_login").set_value("Ведущий")
            app.text_input(key="account_password").set_value("gm-test")
            click("Войти")
            app.radio(key="page").set_value("Противники")
            run()
            find("selectbox", "Раздел противников").set_value("generation")
            run()
            click("Сгенерировать")
            generated_name = find("text_input", "Название противника").value
            self.assertTrue(generated_name)
            run()
            self.assertEqual(find("text_input", "Название противника").value, generated_name)
            find("selectbox", "Раздел противников").set_value("manual")
            run()
            find("text_input", "Название противника").set_value("Собиратель")
            find("multiselect", "Способности противника").set_value(["rage_strike"])
            find("multiselect", "Ресурсы противника").set_value(["rage"])
            find("multiselect", "Экипировка и расходники противника").set_value([into])
            find("multiselect", "Переопределяемые характеристики").set_value(["initiative"])
            find("number_input", "Количество фаз").set_value(1)
            run()
            find("number_input", "Инициатива").set_value(9999.)
            click("Сохранить шаблон противника")
            click("Добавить противника в бой")
            app.radio(key="page").set_value("Бой")
            run()
            app.button(key="battle_start").click()
            run()
            app.radio(key="page").set_value("Противники")
            run()
            find("selectbox", "Раздел противников").set_value("battle")
            run()
            click("Активировать · Яростный удар")
            click("Запустить фазу · phase-1")
            saved, _ = load_current_state(path)
            actor = saved["enemies"][-1]
            self.assertEqual(actor[core.INSTANCE]["current"], "phase-1")
            self.assertEqual(actor[a.OWNER_STATE]["abilities"]["rage_strike"]["charges_left"], 2)

    def test_enemy_actual_equipment_loot(self):
        import kalista_enemy_drops as drops
        import kalista_enemy_templates as core
        import kalista_item_loot as loot
        import kalista_items as items

        gear = [items.put_template(self.game, GM, item_template(name, slot, rarity=rarity,
                                  bonuses={"Броня": 10}, abilities=["rage_strike"] if index == 0 else []))
                for index, (name, slot, rarity) in enumerate((
                    ("Реликвия", "Кольцо 1", "Легендарный"), ("Щит", "Оружие 2", "Обычный"),
                    ("Знак", "Шлем", "Обычный"), ("Печать", "Серьга 1", "Необычный")))]
        template = core.put_template(self.game, GM, dict(name="Носитель реликвий", level=20, equipment=gear))
        token = core.add_enemy(self.game, GM, template)
        rows = self.actor(token)[core.GEAR]["equipment"]
        identifiers = [row["id"] for row in rows]
        for row, rule in zip(rows, [dict(mode="always", improvement=2), dict(mode="never", improvement=0),
                                    dict(mode="custom", percent=50, improvement=1), dict(mode="standard", improvement=2)]):
            drops.configure(self.game, GM, token, row["id"], rule)
        self.assertAlmostEqual(drops.chance(self.game, rows[3]), 35*.8**2)
        config = deepcopy(drops.DEFAULT)
        config["luck"] = 2
        drops.put_settings(self.game, GM, config)
        self.assertEqual([drops.chance(self.game, row) for row in rows[:3]], [100, 0, 50])
        rng = random.Random(1)
        with patch.object(rng, "random", side_effect=[.99, .01, .40, .90]) as rolls:
            self.assertEqual(drops.roll(self.game, self.actor(token), "test", rng=rng),
                             [identifiers[0], identifiers[2]])
        self.assertEqual(rolls.call_count, 4)
        rows[0][items.INSTANCE]["overrides"]["Броня"] = 17
        rows[0][items.INSTANCE]["states"]["rage_strike"].update(charges_left=1, cooldown_left=4)
        e.start_combat(self.game)
        reinforcement, = core.summon(self.game, GM, token, {"template": template})
        self.assertFalse(drops.roll(self.game, self.actor(reinforcement), "test", rng=rng))
        for unit in (token, reinforcement):
            r.gm_damage(self.game, unit, self.hp(unit), "Физический", final=True)
        with patch("kalista_enemy_drops.Random") as source:
            source.return_value.random.side_effect = [.99, .01, .40, .90]
            e.end_combat(self.game)
        source, = loot.catalog(self.game)["drafts"]
        expected = deepcopy(drops.pending_items(self.game, loot.catalog(self.game)["drafts"][source])[identifiers[0]][items.INSTANCE])
        draft = loot.catalog(self.game)["drafts"][source]
        self.assertEqual(draft["equipment"]["ids"], [identifiers[0], identifiers[2]])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            rev = write_state(path, self.game, revision(""), e.migrate_save)
            cold, _ = load_current_state(path)
            self.assertEqual(loot.catalog(cold)["drafts"][source], draft)
            with self.assertRaises(ValueError):
                items.write_item_operation(path, PLAYER, rev, loot.resolve, source, recipient=HERO_ID)
            with self.assertRaises(StaleState):
                items.write_item_operation(path, GM, revision(""), loot.resolve, source, recipient=HERO_ID)
            _, issued = items.write_item_operation(path, GM, rev, loot.resolve, source, recipient=HERO_ID,
                                                   equipment=[identifiers[0]])
            cold, _ = load_current_state(path)
            received = items._find(e.participant(cold, "player"), identifiers[0], "equipment")
            self.assertEqual(received[items.INSTANCE], expected)
            self.assertEqual(received["improvement_level"], 2)
            self.assertEqual(received["growth"]["owner"], "player")
            self.assertNotIn(identifiers[0], [row["id"] for row in drops.source_enemy(cold, int(token.split(":")[1]))[core.GEAR]["equipment"]])
            with self.assertRaises(ValueError):
                items.write_item_operation(path, GM, issued, loot.resolve, source, recipient=HERO_ID)

    def test_template_enemies_have_independent_gear_and_abilities(self):
        import kalista_enemy_templates as enemies
        import kalista_items as items

        self.put("enemy_reply", "reactive", "attack_attempt",
                 [dict(id="reply", kind="damage", value=5, damage_type="Физический", target="source")],
                 targets=["source"], trigger_actor="target", charges=2, cooldown=3)
        seal = items.put_template(self.game, GM, item_template("Печать стража", "Кольцо 1",
                                  bonuses={"Броня": 4}, abilities=["enemy_reply"], resources=["rage"],
                                  metadata={"tags": ["guard"], "power_cost": 2}))
        shield = items.put_template(self.game, GM, item_template("Щит стража", "Оружие 2"))
        items.put_set(self.game, GM, dict(name="Дозор", parts=[seal, shield], tiers=[
            dict(count=2, bonuses={"Броня": 5}, scaling={}, abilities=[], resources=[])]))
        spec = dict(name="Страж", level=500, stats={"armor": 1, "hp_max": 200}, equipment=[seal, shield],
                    abilities=["rage_strike"], scaling={"armor": {"mode": "linear", "rate": 1}},
                    metadata={"min_level": 1, "max_level": 1650, "archetype": "Страж"})
        ident = enemies.put_template(self.game, GM, spec)
        self.assertFalse(enemies.fits_budget([{"metadata": {"power_cost": 2}}], max_count=1, max_power=1))
        self.assertEqual([enemies.preview(self.game, GM, ident, level)["armor"] for level in (1, 500, 1650)],
                         [10, 509, 1659])
        one = enemies.add_enemy(self.game, GM, ident)
        two = enemies.add_enemy(self.game, GM, ident)
        enemies.put_template(self.game, GM, {**spec, "name": "Новый страж"}, template_id=ident, update=True)
        self.assertEqual(self.actor(one)["name"], "Страж")
        self.assertNotEqual(self.actor(one)[enemies.GEAR]["equipment"][0]["id"],
                            self.actor(two)[enemies.GEAR]["equipment"][0]["id"])
        e.set_initiative(self.game, one, 9999)
        e.start_combat(self.game)
        self.assertTrue(enemies.activate(self.game, GM, one, "rage_strike"))
        self.assertEqual(self.actor(one)[a.OWNER_STATE]["resources"]["rage"]["current"], 2)
        self.assertEqual(self.actor(two)[a.OWNER_STATE]["resources"]["rage"]["current"], 2)
        with patch.object(e.random, "random", return_value=.99):
            self.strike("enemy:1", one)
        entry = lambda token: next(state for _, key, state in r._sources(self.game, self.actor(token))
                                   if key == "enemy_reply")
        self.assertEqual((entry(one)["charges_left"], entry(one)["cooldown_left"]), (1, 3))
        self.assertEqual((entry(two)["charges_left"], entry(two)["cooldown_left"]), (2, 0))
        self.assertEqual(self.actor(two)["hp"], 200)

    def test_template_boss_phases_summons_and_cold_load(self):
        import kalista_enemy_templates as enemies

        minion = enemies.put_template(self.game, GM, dict(name="Прислужник", level=1))
        ident = enemies.put_template(self.game, GM, dict(name="Владыка", difficulty="Босс", level=500,
            stats={"hp_max": 100}, abilities=["rage_strike"], resources=["rage"], phases={
                "anger": dict(trigger="hp_changed", conditions=condition("hp_percent", "le", 50, actor="owner"),
                              disable=["rage_strike"], stats={"armor": 70},
                              summon=dict(template=minion, count=2, limit=2, positions=[[1, 1], [2, 2]])),
                "guard": dict(trigger="manual", **{"from": "anger"}, resists={"Огонь": 20}, tactics="Оборона")}))
        token = enemies.add_enemy(self.game, GM, ident)
        e.start_combat(self.game)
        current = e.actor_token(e.get_current_actor(self.game))
        r.gm_damage(self.game, token, 51, "Физический", final=True)
        self.assertEqual(e.actor_token(e.get_current_actor(self.game)), current)
        self.assertEqual(self.actor(token)[enemies.INSTANCE]["current"], "anger")
        self.assertFalse(self.actor(token)[a.OWNER_STATE]["abilities"]["rage_strike"]["enabled"])
        self.assertEqual(self.actor(token)["armor"], 70)
        self.assertEqual(self.hp(token), 49)
        summons = self.game["enemies"][-2:]
        self.assertTrue(all(row["level"] == 500 and row["id"] not in self.game["battle_rewards"]["eligible"]
                            for row in summons))
        self.assertEqual(self.game["positions"][f"enemy:{summons[0]['id']}"], [1, 1])
        with self.assertRaisesRegex(ValueError, "лимит"):
            enemies.summon(self.game, GM, token, {"template": minion, "limit": 2})
        r.gm_damage(self.game, token, 1, "Физический", final=True)
        self.assertEqual(self.actor(token)[enemies.INSTANCE]["uses"], {"anger": 1})
        enemies.switch_phase(self.game, GM, token, "guard")
        self.assertEqual(self.actor(token)["resists"]["Огонь"], 20)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            write_state(path, self.game, revision(""), e.migrate_save)
            cold, _ = load_current_state(path)
            self.assertEqual(e.participant(cold, token)[enemies.INSTANCE], self.actor(token)[enemies.INSTANCE])
            self.assertEqual(cold["turn_order"], self.game["turn_order"])

    def test_template_rewards_permissions_and_restore(self):
        import kalista_enemy_templates as enemies
        import kalista_item_loot as loot
        import kalista_items as items

        legacy = deepcopy(self.game["enemies"][0])
        reward = items.put_template(self.game, GM, item_template("Ключ"))
        table = loot.put_table(self.game, GM, dict(name="Ключница", rolls=0, empty_weight=0, entries=[
            dict(item=reward, minimum=1, maximum=1, weight=0, guaranteed=True)]))
        ident = enemies.put_template(self.game, GM, dict(name="Смотритель", level=25, loot_table=table,
                                                       xp=100, currency={"gold": 3}))
        token = enemies.add_enemy(self.game, GM, ident)
        self.assertEqual(self.game["enemies"][0], legacy)
        e.start_combat(self.game)
        with self.assertRaises(ValueError):
            enemies.activate(self.game, PLAYER, token, "rage_strike")
        r.gm_damage(self.game, token, self.hp(token), "Физический", final=True)
        e.end_combat(self.game)
        source, = loot.catalog(self.game)["drafts"]
        self.assertEqual(loot.catalog(self.game)["drafts"][source]["rows"], {reward: 1})
        gold = self.actor("player")["gold"]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            rev = write_state(path, self.game, revision(""), e.migrate_save)
            snapshot = create_snapshot(path)
            with self.assertRaises(ValueError):
                enemies.write_operation(path, PLAYER, rev, enemies.add_enemy, ident)
            with self.assertRaises(StaleState):
                enemies.write_operation(path, GM, revision(""), enemies.add_enemy, ident)
            _, issued = items.write_item_operation(path, GM, rev, loot.resolve, source, recipient=HERO_ID,
                                                   currency={"gold": 4})
            cold, _ = load_current_state(path)
            self.assertEqual(e.participant(cold, "player")["gold"], gold + 4)
            with self.assertRaisesRegex(ValueError, "уже обработан"):
                items.write_item_operation(path, GM, issued, loot.resolve, source, recipient=HERO_ID)
            undo_state(path, issued, e.migrate_save)
            undone, rev = load_current_state(path)
            self.assertEqual(undone, self.game)
            restore_snapshot(path, snapshot, rev, e.migrate_save)
            restored, _ = load_current_state(path)
            self.assertEqual(e.participant(restored, "player")["gold"], gold)
            self.assertEqual(loot.catalog(restored)["drafts"][source]["status"], "pending")

        import kalista_scenarios as scenarios

        campaign = e.migrate_save(e.DEFAULT)
        catalog_id = enemies.put_template(campaign, GM, dict(name="Страж сцены", level=3))
        definition = scenarios.new_scenario(GM, "Пограничье")
        scenarios.put_enemy(definition, GM, "guard", dict(name="Страж", catalog_template=catalog_id))
        scene = scenarios.create_scene(definition, GM, "Бой", opponents=[dict(template="guard", level=7)])
        scenarios.set_initial_scene(definition, GM, scene)
        scenarios.install_scenario(campaign, GM, definition)
        scenarios.start_encounter(campaign, GM)
        guard, = campaign["enemies"]
        self.assertEqual(guard[enemies.INSTANCE]["template"], catalog_id)
        self.assertEqual(guard["level"], 7)

    def test_kalista_catalog_equipment_and_cold_load(self):
        from shutil import copyfile
        from streamlit.testing.v1 import AppTest
        from проверка_авторизации import access

        import kalista_item_loot as loot
        import kalista_items as items

        e.recalc(self.game)
        original = deepcopy(self.actor("player"))
        self.put("answer", "reactive", "attack_attempt", [
            dict(id="hit", kind="damage", damage_type="Физический", value=5, target="source")
        ], targets=["source"], trigger_actor="target", cooldown=3, charges=2)
        self.put("draught", "active", "manual", [dict(id="aid", kind="heal", value=8, target="selected")],
                 targets=["selected"], counts_action=False)
        ring = items.put_template(self.game, GM, item_template("Печать", "Кольцо 1",
                                  rarity="Легендарный", bonuses={"Броня": 8},
                                  scaling={"Броня": {"mode": "linear", "rate": 1}},
                                  abilities=["rage_strike", "answer"], resources=["rage"]))
        amulet = items.put_template(self.game, GM, item_template("Знак", "Ожерелье"))
        potion = items.put_template(self.game, GM, item_template("Настой", use_ability="draught", charges=2))
        items.put_set(self.game, GM, dict(name="Дозор", parts=[ring, amulet], tiers=[
            dict(count=2, bonuses={"Броня": 5}, scaling={}, abilities=["low_hp"], resources=[])]))
        table = loot.put_table(self.game, GM, dict(name="Награда", rolls=0, empty_weight=0, entries=[
            dict(item=potion, minimum=1, maximum=1, weight=0, guaranteed=True)]))
        loot.resolve(self.game, GM, loot.roll_table(self.game, GM, table), recipient=HERO_ID)
        drink, = [row for row in self.actor("player")["inventory"] if items.INSTANCE in row]
        seal = items.grant_item(self.game, GM, HERO_ID, ring)
        sign = items.grant_item(self.game, GM, HERO_ID, amulet)
        bad = items.put_template(self.game, GM, item_template("Недопустимый", "Кольцо 2",
                                                            bonuses={"Шанс крита": 1}))
        before = deepcopy(self.game)
        with self.assertRaisesRegex(ValueError, "не поддерживает"):
            items.grant_item(self.game, GM, HERO_ID, bad)
        with self.assertRaisesRegex(ValueError, "другому контроллеру"):
            items.equip_item(self.game, PLAYER, HERO_ID, seal)
        self.assertEqual(self.game, before)
        items.configure_instance(self.game, GM, HERO_ID, seal, overrides={"Броня": 12})
        preview = items.preview_instance(self.game, GM, HERO_ID, seal, original["level"])
        self.assertEqual(preview["Броня"], 12)
        slots = ("Кольцо 1", "Ожерелье")
        displaced = sum(e.effective_item(original["equipment"][slot], True, original["level"]).get("armor", 0)
                        for slot in slots)
        items.equip_item(self.game, GM, HERO_ID, seal)
        items.equip_item(self.game, GM, HERO_ID, sign)
        for _ in range(2):
            e.recalc(self.game)
            self.assertEqual(self.actor("player")["armor"], original["armor"] - displaced + 17)
        e.set_initiative(self.game, "player", 999)
        e.start_combat(self.game)
        self.assertTrue(r.activate(self.game, GM, HERO_ID, "rage_strike"))
        self.actor("player")["hp_current"] -= 12
        self.assertTrue(items.use_item(self.game, GM, HERO_ID, drink["id"], target="player"))
        self.assertEqual(items._find(self.actor("player"), drink["id"], "inventory")[items.INSTANCE]["charges_left"], 1)
        with patch.object(e.random, "random", return_value=.99):
            self.strike("enemy:1", "player")
        self.assertEqual(self.hp("enemy:1"), 194)
        e.end_combat(self.game)
        original_instance = deepcopy(self.actor("player")["equipment"]["Кольцо 1"])
        self.assertEqual(original_instance[items.INSTANCE]["states"]["answer"]["charges_left"], 1)
        self.assertEqual(original_instance[items.INSTANCE]["states"]["answer"]["cooldown_left"], 3)
        items.equip_item(self.game, GM, HERO_ID, seal, equipped=False)
        self.assertFalse(list(items.set_bonuses(self.game, self.actor("player"))))
        items.equip_item(self.game, GM, HERO_ID, seal)
        self.assertEqual(self.actor("player")["equipment"]["Кольцо 1"], original_instance)
        self.assertEqual(self.actor("player")["passives"], original["passives"])
        self.assertEqual(self.actor("player")["skill_ranks"], original["skill_ranks"])
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            saved = write_state(path, self.game, revision(""), e.migrate_save)
            cold, rev = load_current_state(path)
            self.assertEqual(rev, saved)
            self.assertEqual(e.participant(cold, "player")["equipment"]["Кольцо 1"], original_instance)
            self.assertEqual(items._find(e.participant(cold, "player"), drink["id"], "inventory"),
                             items._find(self.actor("player"), drink["id"], "inventory"))
            script = path.with_name("kalista_app.py")
            copyfile(Path(__file__).with_name(script.name), script)
            app = AppTest.from_file(str(script), default_timeout=25)
            app.secrets["access"] = access()
            app.run()
            app.selectbox(key="account_login").set_value("Ведущий")
            app.text_input(key="account_password").set_value("gm-test")
            next(row for row in app.button if row.label == "Войти").click().run()
            app.radio(key="page").set_value("Экипировка").run()
            self.assertFalse(list(app.exception))
            self.assertTrue(any("Активен" in row.value for row in app.markdown))
            next(row for row in app.button if row.label == "Снять" and row.key.endswith(seal)).click().run()
            self.assertFalse(list(app.exception))
            self.assertFalse(list(app.error))
            cold, _ = load_current_state(path)
            self.assertEqual(items._find(e.participant(cold, "player"), seal, "equipment")[items.INSTANCE],
                             original_instance[items.INSTANCE])
            app.radio(key="page").set_value("Инвентарь").run()
            self.assertFalse(list(app.exception))
            target = next(row for row in app.selectbox if row.label == "Цель расходника")
            target.set_value("player").run()
            next(row for row in app.button if row.key and row.key.startswith("hero-use:")).click().run()
            self.assertFalse(list(app.exception))
            self.assertFalse(list(app.error))
            cold, _ = load_current_state(path)
            self.assertEqual(items._find(e.participant(cold, "player"), drink["id"], "inventory")["qty"], 0)

    def test_item_artifact_sources_survive_reequip(self):
        import kalista_items as items

        hero, token = self.register_test_actor(self.game, "artifact")
        self.put("ward", "passive", "hp_changed", [dict(id="ward", kind="stat_modifier", stat="armor", value=20)])
        self.put("answer", "reactive", "attack_attempt", [
            dict(id="answer", kind="damage", value=5, damage_type="Физический", target="source")
        ], targets=["source"], trigger_actor="target", charges=2, cooldown=3)
        self.put("glow", "active", "manual", [
            dict(id="glow", kind="stat_modifier", stat="armor", value=2)
        ])
        first = items.put_template(self.game, GM, item_template("Печать", "Кольцо 1",
                     abilities=["ward", "answer", "glow"], resources=["rage"]))
        second = items.put_template(self.game, GM, item_template("Другая печать", "Кольцо 2",
                      abilities=["answer"]))
        instance = items.grant_item(self.game, GM, hero, first)
        other = items.grant_item(self.game, GM, hero, second)
        items.equip_item(self.game, PLAYER, hero, instance)
        items.equip_item(self.game, PLAYER, hero, other)
        candidate = e.participant(self.game, token)
        self.assertEqual(candidate[a.OWNER_STATE]["resources"]["rage"]["current"], 2)
        r._resource(self.game, token, "rage", -1)
        event = dict(source="enemy:1", target=token, damage_type="Физический", origin="attack")
        _, target, _ = r.prepare_damage(self.game, event, 20)
        self.assertEqual(e.effective_defense(target, "Физический"), candidate["armor"] + 20)
        a.assign_ability(self.game, GM, hero, "ward")
        _, target, _ = r.prepare_damage(self.game, event, 20)
        self.assertEqual(e.effective_defense(target, "Физический"), candidate["armor"] + 20)
        a.revoke_ability(self.game, GM, hero, "ward")
        e.start_combat(self.game)
        with patch.object(e.random, "random", return_value=.99):
            self.strike("enemy:1", token)
        with self.assertRaisesRegex(ValueError, "вне боя"):
            items.equip_item(self.game, PLAYER, hero, instance, equipped=False)
        state = e.participant(self.game, token)["sheet_profile"]["equipment"]
        counters = {row["id"]: row[items.INSTANCE]["states"]["answer"] for row in state}
        winner, = [key for key, value in counters.items() if value["charges_left"] == 1]
        self.assertEqual(counters[winner]["cooldown_left"], 3)
        self.assertEqual(self.hp("enemy:1"), 195)
        e.end_combat(self.game)
        items.equip_item(self.game, PLAYER, hero, winner, equipped=False)
        alternative, = [entry for source, key, entry in r._sources(self.game, self.actor(token)) if key == "answer"]
        self.assertEqual(alternative["charges_left"], 2)
        self.assertEqual(r._source_limit(self.game, self.actor(token), "answer",
                                        self.game[a.COMPONENT]["abilities"]["answer"], alternative, f"item:{other}"),
                         "Способность на перезарядке")
        items.equip_item(self.game, PLAYER, hero, winner)
        items.equip_item(self.game, PLAYER, hero, instance, equipped=False)
        with self.assertRaisesRegex(ValueError, "не назначен"):
            r._resource(self.game, token, "rage", 1)
        _, target, _ = r.prepare_damage(self.game, event, 20)
        self.assertEqual(e.effective_defense(target, "Физический"), e.participant(self.game, token)["armor"])
        items.equip_item(self.game, PLAYER, hero, instance)
        actor = e.participant(self.game, token)
        self.assertEqual(actor[a.OWNER_STATE]["resources"]["rage"]["current"], 1)
        state = actor["sheet_profile"]["equipment"]
        self.assertEqual(next(row for row in state if row["id"] == winner)[items.INSTANCE]["states"]["answer"],
                         counters[winner])
        self.assertTrue(r.activate(self.game, PLAYER, hero, "glow"))
        self.assertEqual(self.actor(token)[r.TIMED][0]["item_source"], f"item:{instance}")
        items.equip_item(self.game, PLAYER, hero, instance, equipped=False)
        self.assertFalse(self.actor(token).get(r.TIMED))
        with self.assertRaises(ValueError):
            items.equip_item(self.game, PLAYER, HERO_ID, instance, equipped=False)

    def test_item_consumable_is_atomic_and_preserves_quantity(self):
        import kalista_items as items
        from kalista_player_model import sheet_snapshot, use_player_item

        hero, token = self.register_test_actor(self.game, "tonic")
        a.assign_resource(self.game, GM, hero, "rage")
        self.put("tonic", "active", "manual", [
            dict(id="heal", kind="heal", value=25),
            dict(id="fuel", kind="resource_change", value=2, resource="rage"),
            dict(id="shield", kind="shield", value=7, duration=dict(unit="rounds", count=1)),
        ], conditions=condition("hp_percent", "lt", 100, actor="owner"))
        key = items.put_template(self.game, GM, item_template("Тоник", category="Расходник",
                                                                  stackable=True, use_ability="tonic"))
        ident = items.grant_item(self.game, GM, hero, key)
        duplicate = items.grant_item(self.game, GM, hero, key)
        items.merge_stacks(self.game, GM, hero, ident, duplicate)
        with self.assertRaisesRegex(ValueError, "Условия"):
            items.use_item(self.game, PLAYER, hero, ident)
        self.actor(token)["hp"] = 10
        self.game = use_player_item(self.game, ident, sheet_snapshot(self.game, "inventory", character_id=hero),
                                    character_id=hero, identity=PLAYER)
        current = self.actor(token)
        self.assertEqual(current["hp"], 35)
        self.assertEqual(current[a.OWNER_STATE]["resources"]["rage"]["current"], 4)
        self.assertEqual(current["effects"][0]["value"], 7)
        self.assertEqual(current["sheet_profile"]["inventory"][0]["qty"], 1)
        before = deepcopy(self.game)
        with self.assertRaisesRegex(ValueError, "границ"):
            items.use_item(self.game, PLAYER, hero, ident)
        self.assertEqual(self.game, before)
        with self.assertRaises(ValueError):
            items.use_item(self.game, PLAYER, HERO_ID, ident)
        with self.assertRaises(ValueError):
            items.grant_item(self.game, PLAYER, hero, key)
        a.set_resource(self.game, GM, hero, "rage", current=0)
        charged = items.put_template(self.game, GM, item_template(
            "Флакон", category="Расходник", use_ability="tonic", charges=2))
        flask = items.grant_item(self.game, GM, hero, charged)
        for remaining in (1, 0):
            self.assertTrue(items.use_item(self.game, PLAYER, hero, flask))
            row = next(row for row in self.actor(token)["sheet_profile"]["inventory"] if row["id"] == flask)
            self.assertEqual(row[items.INSTANCE]["charges_left"], remaining)
            self.assertEqual(row["qty"], int(bool(remaining)))
        before = deepcopy(self.game)
        with self.assertRaises(ValueError):
            items.use_item(self.game, PLAYER, hero, flask)
        self.assertEqual(self.game, before)

    def test_item_sets_snapshots_scaling_and_storage(self):
        import kalista_items as items
        from kalista_player_model import recalc_player
        from kalista_characters import equipment_owner

        hero, token = self.register_test_actor(self.game, "set")
        first_row = item_template("Плащ", "Нагрудник", bonuses={"Броня": 5},
                                  scaling={"Броня": {"mode": "linear", "rate": 1}})
        first = items.put_template(self.game, GM, first_row)
        second = items.put_template(self.game, GM, item_template("Браслет", "Кольцо 1"))
        items.put_set(self.game, GM, dict(name="Дозор", parts=[first, second], tiers=[
             dict(count=2, bonuses={"Броня": 9}, scaling={}, abilities=["low_hp"], resources=[])
        ]))
        coat, duplicate, ring = [items.grant_item(self.game, GM, hero, key)
                                  for key in (first, first, second)]
        self.assertEqual([items.preview_template(self.game, GM, first, level)["Броня"]
                          for level in (1, 100, 500, 1000, 1650)], [5, 104, 504, 1004, 1654])
        items.put_template(self.game, GM, {**first_row, "bonuses": {"Броня": 30}},
                           template_id=first, update=True)
        items.configure_instance(self.game, GM, hero, coat, overrides={"Броня": 15})
        items.equip_item(self.game, PLAYER, hero, duplicate)
        self.assertEqual(self.actor(token)["armor"], 19)
        items.equip_item(self.game, PLAYER, hero, coat)
        self.assertEqual(self.actor(token)["armor"], 25)
        self.assertFalse(list(items.ability_sources(self.game, self.actor(token))))
        items.equip_item(self.game, PLAYER, hero, ring)
        self.assertEqual(self.actor(token)["armor"], 34)
        self.assertEqual([ident for _, ident, _ in items.ability_sources(self.game, self.actor(token))], ["low_hp"])
        for _ in range(2):
            recalc_player(self.actor(token), owner=equipment_owner(self.game, token), data=self.game)
        self.assertEqual(self.actor(token)["armor"], 34)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "kalista_save.json"
            saved = write_state(path, self.game, revision(""), e.migrate_save)
            cold, rev = load_current_state(path)
            self.assertEqual((cold, rev), (self.game, saved))
            exported = Path(directory) / "export.json"
            exported.write_bytes(path.read_bytes())
            self.assertEqual(load_current_state(exported)[0], self.game)
            snap = create_snapshot(path)
            with self.assertRaises(StaleState):
                items.write_item_operation(path, PLAYER, revision(""), items.equip_item, hero, ring, equipped=False)
            _, current = items.write_item_operation(path, PLAYER, rev, items.equip_item, hero, ring, equipped=False)
            cold, _ = load_current_state(path)
            self.assertEqual(e.participant(cold, token)["armor"], 25)
            self.assertFalse(list(items.ability_sources(cold, e.participant(cold, token))))
            self.assertEqual(restore_snapshot(path, snap, current, e.migrate_save), self.game)

    def test_item_catalog_streamlit_and_rewards(self):
        from shutil import copyfile
        from streamlit.testing.v1 import AppTest
        import kalista_item_loot as loot
        import kalista_items as items
        from проверка_авторизации import access

        hero, token = self.register_test_actor(self.game, "catalog")
        self.put("draught", "active", "manual",
                 [dict(id="aid", kind="heal", value=8, target="selected")],
                 targets=["selected"], counts_action=False)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / "kalista_app.py"
            save = root / "kalista_save.json"
            copyfile(Path(__file__).with_name(script.name), script)
            write_state(save, self.game, revision(""), e.migrate_save)

            def run(app):
                app.run()
                self.assertFalse(list(app.exception), list(app.exception))

            def widget(app, kind, label):
                return next(row for row in getattr(app, kind) if row.label == label)

            def click(app, label):
                button = widget(app, "button", label)
                self.assertFalse(button.disabled, label)
                button.click()
                run(app)
                self.assertFalse(list(app.error), [row.value for row in app.error])

            def client(login, password):
                app = AppTest.from_file(str(script), default_timeout=25)
                app.secrets["access"] = access()
                run(app)
                app.selectbox(key="account_login").set_value(login)
                app.text_input(key="account_password").set_value(password)
                click(app, "Войти")
                return app

            def gm_field(kind, label):
                return widget(gm, kind, label)

            def view(value):
                gm_field("selectbox", "Каталог").set_value(value)
                run(gm)

            gm = client("Ведущий", "gm-test")
            gm.radio(key="page").set_value("Предметы")
            run(gm)
            gm_field("text_input", "Название предмета").set_value("Перстень испытаний")
            gm_field("selectbox", "Категория").set_value("Артефакт")
            run(gm)
            gm_field("selectbox", "Ячейка экипировки").set_value("Кольцо 1")
            run(gm)
            gm_field("multiselect", "Особые свойства").set_value(["draught"])
            gm_field("multiselect", "Характеристики").set_value(["Броня"])
            run(gm)
            gm_field("number_input", "Броня").set_value(2.)
            gm_field("selectbox", "Масштабирование").set_value("linear")
            run(gm)
            gm_field("number_input", "Прибавка за шаг").set_value(1.)
            click(gm, "Сохранить шаблон")
            state, _ = load_current_state(save)
            ring, = state[items.CATALOG]["templates"]
            self.assertEqual(items.preview_template(state, GM, ring, 10)["Броня"], 11)
            gm_field("multiselect", "Получатели").set_value([hero])
            run(gm)
            click(gm, "Выдать предмет")
            gm_field("selectbox", "Шаблон предмета").set_value("")
            run(gm)
            gm_field("text_input", "Название предмета").set_value("Настой")
            gm_field("selectbox", "Категория").set_value("Расходник")
            run(gm)
            gm_field("selectbox", "Способность расходника").set_value("draught")
            click(gm, "Сохранить шаблон")
            state, _ = load_current_state(save)
            potion, = set(state[items.CATALOG]["templates"]) - {ring}
            view("sets")
            gm_field("text_input", "Название комплекта").set_value("Печати")
            gm_field("multiselect", "Части комплекта").set_value([ring])
            run(gm)
            gm_field("multiselect", "Пороги надетых частей").set_value([1])
            click(gm, "Сохранить комплект")

            view("loot")
            gm_field("text_input", "Название таблицы").set_value("Добыча дозорного")
            gm_field("selectbox", "Предмет добычи").set_value(potion)
            click(gm, "Сохранить таблицу")
            state, _ = load_current_state(save)
            table, = loot.catalog(state)["tables"]
            gm_field("selectbox", "Таблица добычи").set_value(table)
            run(gm)
            click(gm, "Бросить добычу")
            gm_field("selectbox", "Получатель добычи").set_value(hero)
            click(gm, "Подтвердить добычу")
            state, rev = load_current_state(save)
            actor = e.participant(state, token)
            item, = actor["sheet_profile"]["inventory"]
            source, = loot.catalog(state)["drafts"]
            self.assertEqual(loot.catalog(state)["drafts"][source]["status"], "issued")
            with self.assertRaises(ValueError):
                items.write_item_operation(save, GM, rev, loot.resolve, source, recipient=hero)
            with self.assertRaises(ValueError):
                items.write_item_operation(save, PLAYER, rev, loot.roll_table, table)
            self.assertEqual(load_current_state(save)[1], rev)
            loot.bind_table(state, GM, "enemies", "1", table)
            e.set_initiative(state, token, 999)
            new_revision = write_state(save, state, rev, e.migrate_save)
            with self.assertRaises(StaleState):
                items.write_item_operation(save, GM, rev, loot.roll_table, table)
            self.assertEqual(load_current_state(save)[1], new_revision)
            player = client("Игрок · Шеогарат", "old-test")
            self.assertNotIn("Предметы", player.radio(key="player_section").options)
            player.radio(key="player_section").set_value("Снаряжение")
            run(player)
            player.selectbox(key="player_controlled_token").set_value(token)
            run(player)
            click(player, "Надеть")
            self.assertTrue(any("Активен" in row.value for row in player.markdown))
            state, rev = load_current_state(save)
            self.assertEqual(len(list(items.set_bonuses(state, e.participant(state, token)))), 1)
            e.start_combat(state)
            actor = e.participant(state, token)
            actor["hp"] -= 12
            previous = actor["hp"]
            write_state(save, state, rev, e.migrate_save)
            player.radio(key="player_section").set_value("Инвентарь")
            run(player)
            player.selectbox(key="player_controlled_token").set_value(token)
            run(player)
            self.assertTrue(widget(player, "button", "Применить").disabled)
            widget(player, "selectbox", "Цель расходника").set_value(token)
            run(player)
            click(player, "Применить")
            state, rev = load_current_state(save)
            actor = e.participant(state, token)
            self.assertEqual(actor["hp"], previous + 8)
            self.assertEqual(actor["sheet_profile"]["inventory"][0]["qty"], 0)
            state["enemies"][0]["hp"] = 0
            e.end_combat(state)
            self.assertEqual(sum(row["status"] == "pending" for row in loot.catalog(state)["drafts"].values()), 1)
            write_state(save, state, rev, e.migrate_save)
            cold = client("Ведущий", "gm-test")
            cold.radio(key="page").set_value("Предметы")
            run(cold)
            self.assertEqual(load_current_state(save)[0][loot.KEY], state[loot.KEY])
            exported = root / "export.json"
            exported.write_bytes(save.read_bytes())
            self.assertEqual(load_current_state(exported)[0][loot.KEY], state[loot.KEY])
            snapshot = create_snapshot(save)
            pending, = [key for key, draw in loot.catalog(state)["drafts"].items() if draw["status"] == "pending"]
            _, rev = load_current_state(save)
            _, discarded = items.write_item_operation(save, GM, rev, loot.resolve, pending)
            self.assertEqual(loot.catalog(load_current_state(save)[0])["drafts"][pending]["status"], "discarded")
            restore_snapshot(save, snapshot, discarded, e.migrate_save)
            self.assertEqual(load_current_state(save)[0][loot.KEY], state[loot.KEY])

    def test_streamlit_constructor_and_player_activation(self):
        from shutil import copyfile

        from streamlit.testing.v1 import AppTest
        from kalista_characters import assign_controller
        from проверка_авторизации import access

        with TemporaryDirectory() as directory:
            root = Path(directory)
            script = root / "kalista_app.py"
            copyfile(Path(__file__).with_name(script.name), script)
            save = root / "kalista_save.json"
            del self.game[a.COMPONENT]
            e.recalc(self.game)
            owner_id, owner_token = self.register_test_actor(self.game, "forms")
            other_id, _ = self.register_test_actor(self.game, "other", controller="boris")
            assign_controller(self.game, COMPANION_ID, "gm")
            actor = e.participant(self.game, owner_token)
            actor["actions"].insert(0, e.action_template("Проверочное оружие", shared_attack=True))
            e.validate_action_state(self.game)
            e.set_initiative(self.game, owner_token, 999)
            e.set_initiative(self.game, "enemy:1", 998)
            write_state(save, self.game, revision(""), e.migrate_save)

            def run(app):
                app.run()
                self.assertFalse(list(app.exception), list(app.exception))

            def widget(app, kind, label):
                return next(row for row in getattr(app, kind) if row.label == label)

            def click(app, label):
                button = widget(app, "button", label)
                self.assertFalse(button.disabled, label)
                button.click()
                run(app)

            def client(login, password):
                app = AppTest.from_file(str(script), default_timeout=25)
                app.secrets["access"] = access()
                run(app)
                app.selectbox(key="account_login").set_value(login)
                app.text_input(key="account_password").set_value(password)
                click(app, "Войти")
                return app

            def section(app, section):
                widget(app, "radio", "Раздел конструктора").set_value(section)
                run(app)

            gm = client("Ведущий", "gm-test")
            gm.radio(key="page").set_value("Способности")
            run(gm)
            section(gm, "Ресурсы")
            widget(gm, "text_input", "Название ресурса").set_value("Жар")
            widget(gm, "number_input", "Максимальный запас").set_value(5)
            widget(gm, "number_input", "Начальный запас").set_value(3)
            click(gm, "Сохранить ресурс")
            state, _ = load_current_state(save)
            resource, = state[a.COMPONENT]["resources"]

            section(gm, "Способности")
            if any(row.label == "Перезагрузить форму" for row in gm.button):
                click(gm, "Перезагрузить форму")
            before = save.read_bytes()
            click(gm, "Сохранить способность")
            self.assertTrue(any("Название способности" in row.value for row in gm.error))
            self.assertEqual(before, save.read_bytes())
            widget(gm, "text_input", "Название способности").set_value("Горячая защита")
            widget(gm, "number_input", "Количество эффектов").set_value(3)
            run(gm)
            effects = [row for row in gm.selectbox if row.label == "Вид эффекта"]
            effects[0].set_value("shield")
            effects[1].set_value("stat_modifier")
            effects[2].set_value("resource_max")
            run(gm)
            widget(gm, "selectbox", "Характеристика").set_value("attack")
            gm.selectbox(key="abilityedit:None:definition:new:effect:1:stat_modifier:duration").set_value("personal_turns")
            gm.number_input(key="abilityedit:None:definition:new:effect:2:resource_max:value").set_value(2.)
            gm.selectbox(key="abilityedit:None:definition:new:effect:2:resource_max:duration").set_value("personal_turns")
            widget(gm, "multiselect", "Какие лимиты применять").set_value(["combat"])
            gm.selectbox(key="abilityedit:None:definition:new:condition:mode").set_value("leaf")
            run(gm)
            widget(gm, "selectbox", "Что сравнить").set_value("level")
            run(gm)
            widget(gm, "selectbox", "Сравнение").set_value("ge")
            st_name = "abilityedit:None:definition:new:effect:0:shield:"
            gm.number_input(key=st_name+"value").set_value(40.)
            gm.selectbox(key=st_name+"scaling:mode").set_value("linear")
            widget(gm, "number_input", "Перезарядка в личных ходах").set_value(2)
            widget(gm, "multiselect", "Какие ресурсы расходуются").set_value([resource])
            run(gm)
            gm.number_input(key=st_name+"scaling:linear:rate").set_value(1.)
            widget(gm, "number_input", "Уровень предпросмотра").set_value(50)
            run(gm)
            self.assertTrue(any("Щит" in row.value and "89" in row.value for row in gm.markdown))
            click(gm, "Проверить способность")
            self.assertTrue(any("прошло проверку" in row.value for row in gm.success))
            click(gm, "Сохранить способность")
            active, = load_current_state(save)[0][a.COMPONENT]["abilities"]
            click(gm, "Скопировать способность")
            records = load_current_state(save)[0][a.COMPONENT]["abilities"]
            clone, = set(records)-{active}
            self.assertEqual(records[active]["effects"], records[clone]["effects"])
            gm.selectbox(key=f"abilityedit:None:definition:{clone}:effect:0:shield:scaling:mode").set_value("")
            click(gm, "Сохранить способность")
            self.assertNotIn("scaling", load_current_state(save)[0][a.COMPONENT]["abilities"][clone]["effects"][0])

            widget(gm, "selectbox", "Определение").set_value("")
            run(gm)
            widget(gm, "text_input", "Название способности").set_value("Резкий ответ")
            widget(gm, "selectbox", "Тип способности").set_value("reactive")
            widget(gm, "selectbox", "Вид эффекта").set_value("counterattack")
            run(gm)
            widget(gm, "selectbox", "Когда срабатывает").set_value("attack_attempt")
            widget(gm, "selectbox", "Роль владельца в событии").set_value("target")
            widget(gm, "multiselect", "Цели способности").set_value(["source"])
            widget(gm, "checkbox", "Использовать атаку оружием и проверку попадания").set_value(True)
            widget(gm, "slider", "Вероятность, %").set_value(65.)
            run(gm)
            widget(gm, "checkbox", "Реагировать после результата попытки").set_value(True)
            click(gm, "Сохранить способность")
            state, rev = load_current_state(save)
            reaction, = set(state[a.COMPONENT]["abilities"])-{active, clone}

            # A stale definition form must not overwrite an intervening revision.
            widget(gm, "text_area", "Описание способности").set_value("Из другой ревизии")
            state["combat_log"].append("Изменение в другой сессии")
            write_state(save, state, rev, e.migrate_save)
            before = save.read_bytes()
            click(gm, "Сохранить способность")
            self.assertTrue(any("Кампания изменилась" in row.value for row in gm.error))
            self.assertEqual(save.read_bytes(), before)
            self.assertEqual(widget(gm, "text_area", "Описание способности").value, "Из другой ревизии")
            click(gm, "Обновить игру")
            click(gm, "Перезагрузить форму")
            widget(gm, "selectbox", "Определение").set_value("")
            run(gm)
            widget(gm, "text_input", "Название способности").set_value("Раскрыть жар")
            widget(gm, "selectbox", "Вид эффекта").set_value("ignore_defense")
            run(gm)
            widget(gm, "selectbox", "Область пробития").set_value("Огонь")
            widget(gm, "number_input", "Величина эффекта").set_value(30.)
            widget(gm, "selectbox", "Длительность").set_value("until_event")
            widget(gm, "checkbox", "Расходовать действие хода").set_value(False)
            widget(gm, "multiselect", "Какие ресурсы расходуются").set_value([resource])
            run(gm)
            widget(gm, "selectbox", "Событие окончания").set_value("action_resolved")
            widget(gm, "checkbox", "Сохранять после боя").set_value(True)
            widget(gm, "checkbox", "Снять при отдыхе").set_value(True)
            widget(gm, "number_input", "Стоимость · Жар").set_value(5)
            ash_effect = "abilityedit:None:definition:new:effect:0:ignore_defense:"
            gm.selectbox(key=ash_effect+"expiry:mode").set_value("leaf")
            gm.selectbox(key=ash_effect+"filter:mode").set_value("leaf")
            run(gm)
            gm.selectbox(key=ash_effect+"filter:leaf:field").set_value("attack_type")
            gm.selectbox(key="abilityedit:None:definition:new:effect:0:ignore_defense:expiry:leaf:field").set_value("element")
            run(gm)
            gm.selectbox(key=ash_effect+"expiry:leaf:element:value").set_value("Огонь")
            gm.selectbox(key=ash_effect+"filter:leaf:attack_type:value").set_value("spell")
            click(gm, "Сохранить способность")
            models = load_current_state(save)[0][a.COMPONENT]["abilities"]
            ash, = set(models)-{active, clone, reaction}
            self.assertEqual(models[ash]["effects"][0]["duration"]["conditions"]["value"], "Огонь")
            self.assertFalse(models[ash]["counts_action"])
            self.assertEqual(models[ash]["effects"][0]["conditions"]["value"], "spell")

            section(gm, "Назначения")
            widget(gm, "selectbox", "Способность для назначения").set_value(active)
            widget(gm, "selectbox", "Персонаж").set_value(owner_id)
            run(gm)
            widget(gm, "multiselect", "Кому назначить").set_value([owner_id, other_id])
            run(gm)
            click(gm, "Назначить выбранным")
            widget(gm, "selectbox", "Способность для назначения").set_value(reaction)
            run(gm)
            widget(gm, "multiselect", "Кому назначить").set_value([owner_id])
            run(gm)
            click(gm, "Назначить выбранным")
            widget(gm, "selectbox", "Способность для назначения").set_value(ash)
            run(gm)
            widget(gm, "multiselect", "Кому назначить").set_value([owner_id])
            run(gm)
            click(gm, "Назначить выбранным")
            click(gm, "Назначить ресурс")
            widget(gm, "checkbox", "Переопределить эффект 2").set_value(True)
            run(gm)
            widget(gm, "number_input", "Значение эффекта 2").set_value(5.)
            button = next(row for row in gm.button if row.label == "Сохранить параметры персонажа"
                          and f":ability:{active}:" in row.key)
            button.click()
            run(gm)
            widget(gm, "number_input", "Текущий запас").set_value(2)
            with patch.object(r, "emit", wraps=r.emit) as events:
                click(gm, "Скорректировать без событий")
            events.assert_not_called()
            widget(gm, "number_input", "Игровое изменение запаса").set_value(1)
            run(gm)
            with patch.object(r, "emit", wraps=r.emit) as events:
                click(gm, "Применить игровое изменение")
            self.assertEqual([event.args[1] for event in events.call_args_list], ["resource_restored"])
            self.assertEqual(events.call_args.kwargs["origin"], "manual")

            gm.radio(key="page").set_value("Бой")
            run(gm)
            gm.button(key="battle_start").click()
            run(gm)
            player = client("Игрок · Шеогарат", "old-test")
            self.assertNotIn("Способности", player.radio(key="player_section").options)
            player.radio(key="player_section").set_value("Мои способности")
            run(player)
            self.assertFalse(any("Раздел конструктора" == row.label for row in player.radio))
            state, rev = load_current_state(save)
            with self.assertRaises(ValueError):
                a.write_ability_operation(save, PLAYER, rev, a.assign_resource, other_id, resource)
            with self.assertRaises(ValueError):
                r.activate_saved(save, PLAYER, rev, other_id, active)
            self.assertEqual(load_current_state(save)[1], rev)
            click(player, "Активировать · Горячая защита")
            spent, rev = load_current_state(save)
            owner = e.participant(spent, owner_token)
            self.assertEqual(owner[a.OWNER_STATE]["resources"][resource]["current"], 2)
            self.assertEqual(owner[a.OWNER_STATE]["abilities"][active]["cooldown_left"], 2)
            self.assertEqual(len(owner[r.TIMED]), 3)
            self.assertTrue(any("Жар · 2/7" in row.value for row in player.markdown))
            self.assertTrue(widget(player, "button", "Активировать · Горячая защита").disabled)

            player.radio(key="player_section").set_value("Бой")
            run(player)
            self.assertEqual(e.participant(spent, owner_token)["sheet_profile"]["attack"], 20)
            preview = e.preview_action(spent, owner_token, owner["actions"][0], "enemy:1")
            self.assertEqual(preview["hp_max"], 25)
            with patch.object(e.random, "random", return_value=.99):
                click(player, "Применить действие")
            after_hit, _ = load_current_state(save)
            self.assertEqual(e.participant(after_hit, "enemy:1")["hp"], 175)
            click(player, "Конец моего хода")
            click(gm, "Обновить игру")
            widget(gm, "selectbox", "Цель действия").set_value(owner_token)
            run(gm)
            with patch.object(e.random, "random", side_effect=[.99, .64, .99]):
                click(gm, "Применить действие")
            result, _ = load_current_state(save)
            self.assertEqual(e.participant(result, "enemy:1")["hp"], 150)
            self.assertEqual(e.participant(result, owner_token)[a.OWNER_STATE]["abilities"][reaction]["uses"]["combat"], 1)
            cold = client("Игрок · Шеогарат", "old-test")
            cold.radio(key="player_section").set_value("Мои способности")
            run(cold)
            self.assertTrue(any("Жар · 2/7" in row.value for row in cold.markdown))
            self.assertTrue(widget(cold, "button", "Активировать · Горячая защита").disabled)
            r.change_resource_saved(save, GM, load_current_state(save)[1], owner_id, resource, 5)
            check, _ = load_current_state(save)
            self.assertEqual(e.participant(check, owner_token)[a.OWNER_STATE]["resources"][resource]["current"], 7)
            e.end_combat(check)
            self.assertEqual(e.participant(check, owner_token)[a.OWNER_STATE]["resources"][resource]["current"], 5)
            self.assertEqual(e.preview_action(check, owner_token,
                             e.participant(check, owner_token)["actions"][0], "enemy:1")["hp_max"], 20)
            e.start_combat(check)
            e.advance_turn(check)
            self.assertEqual(a.effective_resource_maximum(
                check[a.COMPONENT]["resources"][resource],
                e.participant(check, owner_token)[a.OWNER_STATE]["resources"][resource],
                5, e.participant(check, owner_token), resource), 5)


if __name__ == "__main__":
    main()
