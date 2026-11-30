"""One disposable delivery check, run outside the shipping executable."""
from contextlib import contextmanager, ExitStack
from pathlib import Path
import os
import subprocess
import sys
import time

# Build tools use the sources while the server runs from the frozen executable.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import kalista_desktop as desktop
import kalista_engine as engine
import kalista_scenarios as scenarios
import kalista_storage as storage
from kalista_auth import Identity, require_character
from kalista_demo import GM, install
from tempfile import TemporaryDirectory
from unittest.mock import patch


@contextmanager
def online(data, executable, *, lan=False):
    with patch.object(desktop, "executable_args", lambda *args: [str(executable), *args]):
        server = desktop.LocalServer(data, lan)
    try:
        until = time.monotonic() + 40
        while not server.ready():
            if time.monotonic() >= until:
                raise RuntimeError("Frozen Streamlit server did not start")
            time.sleep(.15)
        yield server
    except Exception:
        print((data / "logs" / "server.log").read_text(encoding="utf-8", errors="replace"), file=sys.stderr)
        raise
    finally:
        server.stop()
    assert server.process.returncode == 0


def contender(path, entered):
    with storage.locked(Path(path), timeout=1):
        Path(entered).touch()
        time.sleep(20)


def verify_lock(data, path):
    script = Path(__file__).resolve()
    entered = data / "lock-entered"
    worker = subprocess.Popen([sys.executable, str(script), "--contender", str(path), str(entered)])
    try:
        deadline = time.monotonic() + 10
        while not entered.exists():
            if worker.poll() is not None or time.monotonic() >= deadline:
                raise RuntimeError("Lock contender failed to acquire the lock")
            time.sleep(.05)
        try:
            with storage.locked(path, timeout=.2):
                raise AssertionError("Two processes acquired the same lock")
        except storage.LockBusy:
            pass
    finally:
        if worker.poll() is None:
            worker.kill()
        worker.wait()
    with storage.locked(path, timeout=1):
        assert entered.exists()


def browser_check(browser, url):
    host = browser.new_page()
    player = browser.new_page()
    host.goto(url)
    host.get_by_text("Ключ доступа", exact=True).wait_for(timeout=20000)
    host.get_by_label("Ключ доступа", exact=True).fill("QA-host-temporary")
    host.get_by_role("button", name="Войти", exact=True).click()
    host.get_by_text("Панель мастера", exact=True).wait_for(timeout=25000)
    player.goto(url)
    player.get_by_role("combobox").first.click()
    player.get_by_text("Игрок · Шеогарат", exact=True).click()
    player.get_by_label("Ключ доступа", exact=True).fill("QA-player-temporary")
    player.get_by_role("button", name="Войти", exact=True).click()
    player.get_by_role("button", name="Выйти", exact=True).wait_for(timeout=25000)
    assert not player.get_by_text("Панель мастера", exact=True).count()
    host.close()
    player.close()


@contextmanager
def relocated(executable):
    """Use a different application path with the same user data."""
    if sys.platform == "darwin":
        package = executable.parents[2]
    else:
        package = executable.parent
    new_path = package.with_name("QA " + package.name)
    package.rename(new_path)
    try:
        yield new_path / executable.relative_to(package), package, new_path
    finally:
        new_path.rename(package)


def verify(executable, browser_check_enabled=False):
    with TemporaryDirectory(prefix="atlas-release-check-") as directory, ExitStack() as stack:
        runtime = next((base for base in (executable.parent / "_internal",
                        executable.parent.parent / "Frameworks", executable.parent.parent / "Resources")
                        if (base / "components/tactical_map/maps/catalog.json").is_file()), None)
        assert runtime is not None, "Packed tactical map not found"
        packed_maps = runtime / "components/tactical_map/maps"
        assert {file.name for file in packed_maps.glob("*.webp")} == {"atlas-crossing.webp"}
        assert not (runtime / "assets/kalista-portrait.png").exists()
        stack.enter_context(patch("kalista_map_background.ROOT", packed_maps))
        data = Path(directory)
        desktop.setup_paths(data)
        desktop.configure_access(data, "QA-host-temporary", "QA-player-temporary")
        campaign = install(data)
        active = desktop.select_campaign(data, campaign)
        path = desktop.selections(data).save_path(active.campaign_id)
        verify_lock(data, path)
        browser = None
        if browser_check_enabled:
            from playwright.sync_api import sync_playwright

            browser = stack.enter_context(sync_playwright()).chromium.launch(
                executable_path=os.environ.get("ATLAS_BROWSER_EXECUTABLE"))
            stack.callback(browser.close)

        with online(data, executable) as server:
            if browser:
                browser_check(browser, server.url)
            state, revision = storage.load_current_state(path)
            player = Identity("player", "player")
            require_character(state, player, "lina")
            try:
                require_character(state, player, "oren")
            except ValueError:
                pass
            else:
                raise AssertionError("Player accessed another sheet")
            snapshot = storage.create_snapshot(path, expected_revision=revision)
            scene = state["scenario"]["scenes"][state["active_scene_id"]]
            scenarios.transition(state, GM, scene["transitions"][0]["to"])
            scenarios.start_encounter(state, GM)
            source = engine.actor_token(engine.get_current_actor(state))
            target = next(token for token, _ in engine.participants(state)
                          if engine.combat_side(state, token) != engine.combat_side(state, source)
                          and token.startswith(("character:", "enemy:")))
            action = engine.participant(state, source)["actions"][0]
            assert engine.perform_action(state, source, action["id"], [target])
            engine.advance_turn(state)
            updated = storage.write_state(path, state, revision, engine.migrate_save)
            try:
                storage.write_state(path, state, revision, engine.migrate_save)
            except storage.StaleState:
                pass
            else:
                raise AssertionError("Stale write succeeded")

        # A relocated bundle opens the user profile created by the original.
        with relocated(executable) as (moved, old_folder, new_folder):
            moved_maps = new_folder / packed_maps.relative_to(old_folder)
            with patch("kalista_map_background.ROOT", moved_maps), online(data, moved, lan=True) as server:
                recovered, current = storage.load_current_state(path)
                assert current == updated and recovered["combat_active"] and recovered["turn_serial"] > 0
                storage.restore_snapshot(path, snapshot, current, engine.migrate_save)
                assert not storage.load_current_state(path)[0]["combat_active"]
                assert desktop.selections(data).read().campaign_id == campaign
        print("Startup, demo, roles, persistence, revision conflict, process lock and restore passed")


if __name__ == "__main__":
    if sys.argv[1] == "--contender":
        contender(*sys.argv[2:])
    else:
        verify(Path(sys.argv[1]).resolve(), "--browser" in sys.argv[2:])
