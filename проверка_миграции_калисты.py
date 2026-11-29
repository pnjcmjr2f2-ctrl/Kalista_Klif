import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch

import kalista_storage as storage
from kalista_campaigns import CampaignSelection, create_campaign
from kalista_character_fields import KALISTA_ROOT_FIELDS
from kalista_characters import COMPANION_ID, HERO_ID, demote_companion, demote_kalista, promote_kalista
import kalista_engine as engine
from kalista_engine import DEFAULT, imported_friend, migrate, migrate_save, participant, start_combat


def fixture():
    source = deepcopy(DEFAULT)
    source["ally"] = imported_friend()
    return migrate(source)


class SchemaMigrationTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "kalista_save.json"

    def install(self, state):
        raw = json.dumps(state, ensure_ascii=False, indent=2).replace("\n", "\r\n").encode()
        self.path.write_bytes(raw)
        return raw

    def test_lossless_old_idle_and_active_battle(self):
        for combat in (False, True):
            with self.subTest(combat=combat):
                original = fixture()
                original["spells"][0]["extension"] = {"custom": [True, {"value": 3}]}
                if combat:
                    start_combat(original)
                before = deepcopy(original)
                current = migrate_save(original)
                self.assertEqual(original, before)
                self.assertEqual(current["schema_version"], 34)
                self.assertEqual(demote_kalista(demote_companion(current)), before)
                self.assertEqual(migrate_save(current), current)
                extended = deepcopy(current)
                extended["characters"][HERO_ID]["extension"] = {"retained": [1, 2]}
                self.assertEqual(migrate_save(extended), extended)
                with self.assertRaises(ValueError):
                    demote_kalista(demote_companion(extended))
                self.assertEqual(current["characters"][COMPANION_ID], original["ally"])
                self.assertFalse(current.keys() & KALISTA_ROOT_FIELDS["character"])
                self.assertIs(participant(current, "player"), current["characters"][HERO_ID])
                self.assertNotIn("ally", current)
                previous = promote_kalista(original)
                self.assertEqual(migrate_save(previous), current)
                self.assertEqual(demote_companion(current), previous)
                self.assertEqual(current["turn_order"], original["turn_order"])
                raw = self.install(original)
                loaded, revision = storage.load_current_state(self.path)
                self.assertEqual(loaded, current)
                self.assertEqual(storage.load_current_state(self.path), (loaded, revision))
                backups = self.path.parent.glob("kalista_save.pre-v33*.json")
                self.assertIn(raw, [backup.read_bytes() for backup in backups])

    def test_write_failure_cas_and_exact_backup(self):
        old = fixture()
        original = self.install(old)
        self.assertFalse(storage.migration_backup_path(self.path, 34).exists())
        with self.assertRaises(storage.StaleState):
            storage.write_state(self.path, migrate_save(old), "stale", migrate_save)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertFalse(storage.migration_backup_path(self.path).exists())

        replace = storage.os.replace

        def fail_save(source, destination):
            if Path(destination) == self.path:
                raise OSError("не записалось")
            return replace(source, destination)

        with patch.object(storage.os, "replace", side_effect=fail_save):
            with self.assertRaisesRegex(OSError, "не записалось"):
                storage.load_current_state(self.path)
        self.assertEqual(self.path.read_bytes(), original)
        backup = storage.migration_backup_path(self.path)
        self.assertEqual(backup.read_bytes(), original)
        written_versions = []
        atomic_text = storage.atomic_text

        def trace_main_write(path, payload):
            if path == self.path:
                written_versions.append(json.loads(payload)["schema_version"])
            return atomic_text(path, payload)

        with patch.object(storage, "atomic_text", side_effect=trace_main_write):
            current, current_revision = storage.load_current_state(self.path)
        self.assertEqual(written_versions, [34])
        previous = self.path.read_bytes()
        self.assertNotEqual(storage.revision(original.decode()), current_revision)
        with patch.object(storage, "write_state", side_effect=AssertionError("Unexpected write")):
            self.assertEqual(storage.load_current_state(self.path), (current, current_revision))
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertEqual(backup.read_bytes(), original)
        storage.restore_migration_backup(self.path, current_revision)
        self.assertEqual(self.path.read_bytes(), original)
        storage.load_current_state(self.path)
        self.assertEqual(backup.read_bytes(), original)

    def test_schema_33_backup_is_separate_and_exact(self):
        original32 = self.install(fixture())
        current, _ = storage.load_current_state(self.path)
        original33 = self.install(demote_companion(current))
        old_snapshot = storage.create_snapshot(self.path)
        saved, revision = storage.load_current_state(self.path)
        self.assertEqual(saved, current)
        backup32 = storage.migration_backup_path(self.path)
        backup33 = storage.migration_backup_path(self.path, 34)
        self.assertEqual(backup32.read_bytes(), original32)
        self.assertEqual(backup33.read_bytes(), original33)
        self.assertEqual(storage.restore_snapshot(self.path, old_snapshot, revision, migrate_save), saved)
        _, revision = storage.read_state(self.path)
        storage.restore_migration_backup(self.path, revision, target_version=34)
        self.assertEqual(self.path.read_bytes(), original33)
        reloaded, revision = storage.load_current_state(self.path)
        self.assertEqual(reloaded, current)
        storage.restore_migration_backup(self.path, revision, target_version=33)
        self.assertEqual(self.path.read_bytes(), original32)
        self.assertEqual(backup33.read_bytes(), original33)

    def test_joint_battle_after_cold_load_matches_schema_33(self):
        from kalista_loot import settings
        from проверка_боевых_циклов_калисты import fixture as battle_fixture

        legacy = battle_fixture()
        legacy["loot_settings"] = settings(legacy)
        legacy["loot_settings"]["chances"] = dict.fromkeys(("Обычный", "Элитный", "Босс"), 0)
        companion = participant(legacy, "ally")
        companion["extension"] = {"custom": ["keep", {"active": True}]}
        engine.add_effect(companion, dict(kind="shield", name="Щит", value=20, duration=2), 0)
        engine.start_combat(legacy)
        engine.validate_action_state(legacy)
        previous = promote_kalista(legacy)
        self.install(previous)
        current, revision = storage.load_current_state(self.path)
        self.assertEqual(demote_companion(current), previous)
        self.assertIs(participant(current, "ally"), current["characters"][COMPANION_ID])
        for state in (previous, current):
            hero = participant(state, "player")
            self.assertIsNot(hero, participant(state, "ally"))
            spell = hero["spells"][0]
            spell.update(reach="Любая", base=1, cd_left=0)
            participant(state, "enemy:1")["hp"] = 1000
            participant(state, "enemy:1")["hp_max"] = 1000
            hero["mana_current"] = hero["mana_max"]
            hero["crit_chance"] = 0
            hero["crit_boost_active"] = False
            with patch.object(engine.random, "random", return_value=0.99):
                engine.cast_spell(state, spell, "enemy:1")
                for _ in state["turn_order"]:
                    if engine.actor_token(engine.get_current_actor(state)) == "ally":
                        break
                    engine.advance_turn(state)
                self.assertEqual(engine.actor_token(engine.get_current_actor(state)), "ally")
                action = next(row for row in participant(state, "ally")["actions"]
                              if row["name"] == "Удар оружием")
                action["reach"] = "Любая"
                engine.perform_action(state, "ally", action["id"], ["enemy:1"], manual_amount=2000)
            self.assertEqual(participant(state, "enemy:1")["hp"], 0)
            engine.advance_turn(state)
            engine.end_combat(state)
            self.assertEqual({row["token"] for row in state["last_battle_reward"]["heroes"]}, {"player", "ally"})
        self.assertEqual(demote_companion(current), previous)
        storage.write_state(self.path, current, revision, migrate_save)
        self.assertEqual(storage.load_current_state(self.path)[0], current)

    def test_default_companion_and_damaged_roster(self):
        previous = promote_kalista(migrate(DEFAULT))
        current = migrate_save(previous)
        self.assertFalse(participant(current, "ally").get("sheet_profile"))
        self.assertEqual(participant(current, "ally"), previous["ally"])
        for change in ("missing", "conflict", "binding", "profile", "actions"):
            with self.subTest(change=change):
                damaged = deepcopy(current)
                if change == "missing":
                    del damaged["characters"][COMPANION_ID]
                elif change == "conflict":
                    damaged["ally"] = deepcopy(previous["ally"])
                elif change == "binding":
                    damaged["character_registry"][1]["legacy_slot"] = ["ally"]
                elif change == "profile":
                    damaged["characters"][COMPANION_ID]["sheet_profile"] = "повреждён"
                else:
                    damaged["characters"][COMPANION_ID]["actions"] = [{}]
                original = self.install(damaged)
                with self.assertRaises(ValueError):
                    storage.load_current_state(self.path)
                self.assertEqual(self.path.read_bytes(), original)

    def test_corruption_and_ambiguous_ownership_leave_file_intact(self):
        old = fixture()
        bad = migrate_save(old)
        bad["character_registry"][0]["legacy_slot"] = []
        missing = migrate_save(old)
        del missing["characters"][HERO_ID]
        for state in (dict(old, custom_root_field={"keep": True}), dict(old, buffs="неясно"),
                      dict(migrate_save(old), hp_current=54), bad, missing,
                      dict(migrate_save(old), schema_version=50)):
            with self.subTest(schema=state["schema_version"]):
                original = self.install(state)
                with self.assertRaises(ValueError):
                    storage.load_current_state(self.path)
                self.assertEqual(self.path.read_bytes(), original)
                self.assertFalse(storage.migration_backup_path(self.path).exists())

    def test_old_snapshots_undo_export_and_new_campaigns(self):
        old = fixture()
        initial = self.install(old)
        first = storage.create_snapshot(self.path)
        changed = deepcopy(old)
        changed["name"] = "Другая Калиста"
        _, revision = storage.read_state(self.path)
        storage.write_state(self.path, changed, revision, migrate)
        current, revision = storage.load_current_state(self.path)
        self.assertEqual(participant(current, "player")["name"], changed["name"])
        restored, revision = storage.undo_state(self.path, revision, migrate_save)
        self.assertEqual(restored, migrate_save(old))
        new_snapshot = storage.create_snapshot(self.path)
        restored = storage.restore_snapshot(self.path, first, revision, migrate_save)
        self.assertEqual(restored, migrate_save(old))
        _, revision = storage.read_state(self.path)
        self.assertEqual(storage.restore_snapshot(self.path, new_snapshot, revision, migrate_save), restored)
        self.assertEqual(migrate_save(json.loads(self.path.read_bytes())), restored)
        self.assertNotEqual(storage.migration_backup_path(self.path).read_bytes(), initial)
        self.path.with_suffix(".json.bak").write_bytes(initial)
        _, revision = storage.read_state(self.path)
        self.assertEqual(storage.restore_backup(self.path, revision, migrate_save), restored)
        self.assertEqual(storage.read_state(self.path)[0]["schema_version"], 34)

        root = self.path.parent / "campaigns"
        campaign_id = create_campaign(root, DEFAULT)
        selection = CampaignSelection(self.path, root)
        other = selection.save_path(campaign_id)
        untouched = other.read_bytes()
        self.assertEqual(storage.read_state(other)[0]["schema_version"], 34)
        storage.load_current_state(self.path)
        self.assertEqual(other.read_bytes(), untouched)
        self.assertFalse(storage.migration_backup_path(other).exists())


if __name__ == "__main__":
    main()
