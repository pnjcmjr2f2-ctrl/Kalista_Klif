from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
from uuid import UUID

from kalista_campaigns import campaign_save_path, create_campaign, list_campaigns
from kalista_engine import DEFAULT, migrate, participant
from kalista_storage import list_snapshots, read_state, restore_snapshot, write_state


class CampaignTests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / "campaigns"

    def test_unique_ids_and_discovery(self):
        self.assertEqual(list_campaigns(self.root), [])
        self.assertFalse(self.root.exists())
        first = create_campaign(self.root, DEFAULT)
        other_id = UUID("00000000-0000-4000-8000-000000000000")
        with patch("kalista_campaigns.uuid4", side_effect=[UUID(first), other_id]):
            second = create_campaign(self.root, DEFAULT)
        self.assertEqual(second, other_id.hex)
        self.assertEqual(UUID(first).version, 4)
        self.assertEqual(list_campaigns(self.root), sorted([first, second]))
        self.assertEqual(campaign_save_path(self.root, first).parent, self.root / first)

    def test_invalid_ids(self):
        for invalid in ("", "..", "../outside", "/tmp", r"..\outside", "a/b", "A" * 32, None):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                campaign_save_path(self.root, invalid)
        self.assertFalse(self.root.exists())

    def test_symlink_escape(self):
        first = create_campaign(self.root, DEFAULT)
        path = campaign_save_path(self.root, first)
        outside = self.base / "kalista_save.json"
        path.rename(outside)
        path.symlink_to(outside)
        with self.assertRaises(ValueError):
            campaign_save_path(self.root, first)
        path.unlink()
        path.parent.rename(self.base / "outside")
        path.parent.symlink_to(self.base / "outside", target_is_directory=True)
        with self.assertRaises(ValueError):
            campaign_save_path(self.root, first)
        self.assertEqual(list_campaigns(self.root), [])

    def test_save_and_restore_are_isolated(self):
        first = campaign_save_path(self.root, create_campaign(self.root, DEFAULT))
        second = campaign_save_path(self.root, create_campaign(self.root, DEFAULT))
        state, original_revision = read_state(first)
        original_gold = participant(state, "player")["gold"]
        participant(state, "player")["gold"] += 1
        updated_revision = write_state(first, state, original_revision, migrate)
        self.assertEqual(participant(read_state(second)[0], "player")["gold"], original_gold)
        self.assertEqual(list_snapshots(second), [])
        snapshot, = list_snapshots(first)
        restore_snapshot(first, snapshot.name, updated_revision, migrate)
        self.assertEqual(participant(read_state(first)[0], "player")["gold"], original_gold)

    def test_legacy_save_is_untouched(self):
        legacy = self.base / "kalista_save.json"
        legacy.write_bytes(b'{"schema_version": 31}')
        original = legacy.stat()
        self.assertEqual(list_campaigns(self.base), [])
        campaign = create_campaign(self.base, DEFAULT)
        self.assertEqual(list_campaigns(self.base), [campaign])
        self.assertEqual(legacy.read_bytes(), b'{"schema_version": 31}')
        self.assertEqual(legacy.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertFalse(legacy.with_suffix(".json.lock").exists())


if __name__ == "__main__":
    main()
