"""Desktop setup, browser launcher and owner-controlled local server."""
import asyncio
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import tomllib
from urllib.error import URLError
from urllib.request import urlopen
import webbrowser

from kalista_paths import TITLE, VERSION, data_directory
from kalista_storage import LockBusy, atomic_text, locked

ROOT = Path(__file__).resolve().parent


def setup_paths(data):
    for folder in (data, data / ".streamlit", data / "logs"):
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    theme = data / ".streamlit" / "config.toml"
    if not theme.exists():
        atomic_text(theme, (ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))


def configure_access(data, gm, player):
    target = data / ".streamlit" / "secrets.toml"
    if target.exists():
        raise ValueError("Ключи уже настроены")
    if len(gm) < 8 or (player and (len(player) < 8 or gm == player)):
        raise ValueError("Задайте разные ключи длиной от 8 символов")
    if any(len(value.encode("utf-8")) > 1024 for value in (gm, player)):
        raise ValueError("Ключ не может быть длиннее 1024 байт")
    config = "[access]\ngm_password = " + json.dumps(gm, ensure_ascii=False) + "\n"
    if player:
        config += "player_password = " + json.dumps(player, ensure_ascii=False) + "\n"
    atomic_text(target, config)
    target.chmod(0o600)


def add_player(data, gm, ident, password):
    import re
    from secrets import token_bytes
    from kalista_auth import accounts, authenticate, password_key

    target = data / ".streamlit" / "secrets.toml"
    original = target.read_text(encoding="utf-8")
    config = tomllib.loads(original)["access"]
    if authenticate(accounts(config), "Ведущий", gm) is None:
        raise ValueError("Ключ ведущего не подошёл")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", ident) or ident in {"gm", "player"}:
        raise ValueError("Нужен уникальный ID латиницей: буквы, цифры, дефис или подчёркивание")
    if len(password) < 12 or len(password.encode("utf-8")) > 1024:
        raise ValueError("Ключ игрока должен содержать от 12 символов и до 1024 байт")
    salt = token_bytes(16)
    candidate = (original.rstrip() + f'\n\n[[access.players]]\nid = "{ident}"\n'
                 f'salt = "{salt.hex()}"\nhash = "{password_key(password, salt).hex()}"\n')
    accounts(tomllib.loads(candidate)["access"])
    atomic_text(target, candidate)
    target.chmod(0o600)


def import_campaign(data, source):
    from kalista_campaigns import create_campaign

    source = Path(source)
    raw = json.loads(source.read_text(encoding="utf-8-sig"))
    return create_campaign(data / "campaigns", raw, name=f"Импорт · {source.stem[:68]}",
                           description="Копия существующего сохранения")


def selections(data):
    from kalista_campaigns import CampaignSelection

    return CampaignSelection(data / "kalista_save.json", data / "campaigns")


def select_campaign(data, campaign):
    selection = selections(data)
    active = selection.read()
    return selection.switch(active, campaign) if active.campaign_id != campaign else active


def lan_address():
    try:
        # UDP connect obtains the local route without transmitting a datagram.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 80))
            address = probe.getsockname()[0]
            return None if address.startswith("127.") else address
    except OSError:
        return None


def choose_port(host):
    for port in (8501, 0):
        with socket.socket() as probe:
            try:
                probe.bind((host, port))
            except OSError:
                continue
            return probe.getsockname()[1]
    raise OSError("Не удалось выбрать свободный порт")


def executable_args(*args):
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, str(Path(__file__).resolve()), *args]


class LocalServer:
    def __init__(self, data, lan=False):
        self.data = data
        self.host = "0.0.0.0" if lan else "127.0.0.1"
        self.port = choose_port(self.host)
        self.url = f"http://127.0.0.1:{self.port}"
        self.started = time.monotonic()
        self.process = None
        self.control = None
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.listener.setblocking(False)
        endpoint = self.listener.getsockname()[1]
        log = data / "logs" / "server.log"
        previous = log.with_name("server.previous.log")
        try:
            if log.exists():
                os.replace(log, previous)
            with log.open("wb") as stream:
                self.process = subprocess.Popen(
                    executable_args("--serve", str(self.port), self.host, str(endpoint)),
                    cwd=data, env={**os.environ, "ATLAS_DATA_DIR": str(data)}, stdin=subprocess.DEVNULL,
                    stdout=stream, stderr=subprocess.STDOUT)
        except BaseException:
            self.listener.close()
            raise

    def ready(self):
        if self.process.poll() is not None:
            raise OSError("Сервер завершился при запуске. Подробности в logs/server.log")
        if self.control is None:
            try:
                self.control, _ = self.listener.accept()
                self.listener.close()
            except BlockingIOError:
                return False
        try:
            with urlopen(self.url + "/_stcore/health", timeout=.2) as response:
                return response.status == 200 and response.read().strip() == b"ok"
        except (URLError, TimeoutError):
            return False

    def stop(self):
        self.listener.close()
        if self.control is not None:
            self.control.close()
        if self.process.poll() is None:
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()


async def _run_server(port, host, channel):
    from streamlit import config
    from streamlit.web import bootstrap
    from streamlit.web.server import Server

    script = str(ROOT / "kalista_app.py")
    bootstrap.load_config_options({
        "global.developmentMode": False,
        "server.address": host, "server.port": port, "server.headless": True,
        "server.fileWatcherType": "none", "server.showEmailPrompt": False,
        "browser.gatherUsageStats": False,
    })
    bootstrap._fix_sys_path(script)
    bootstrap._fix_sys_argv(script, [])
    config._server_mode = "starlette-managed"
    server = Server(script, False)
    await server.start()
    loop = asyncio.get_running_loop()
    try:
        await loop.sock_recv(channel, 1)
    finally:
        server.stop()
        await server.stopped


def serve(port, host, control_port):
    data = data_directory()
    with ExitStack() as stack:
        # In a windowed frozen process Python may not expose standard streams.
        if sys.stdout is None or sys.stderr is None:
            stream = stack.enter_context((data / "logs" / "server.log").open("a", encoding="utf-8"))
            sys.stdout = sys.stderr = stream
        stack.enter_context(locked(data / "server.lease", timeout=0))
        channel = stack.enter_context(socket.create_connection(("127.0.0.1", control_port), timeout=5))
        channel.setblocking(False)
        asyncio.run(_run_server(port, host, channel))


def launch_gui(data):
    import tkinter as tk
    from tkinter import filedialog, messagebox, simpledialog, ttk

    from kalista_campaigns import campaign_catalog, create_named_campaign
    from uuid import uuid4

    root = tk.Tk()
    root.title(f"{TITLE} {VERSION}")
    root.minsize(470, 340)
    frame = ttk.Frame(root, padding=18)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=f"{TITLE} {VERSION}", font=("", 17)).pack(anchor="w", pady=(0, 10))
    status = tk.StringVar(value="Выберите кампанию и режим запуска.")
    selection = tk.StringVar()
    lan = tk.BooleanVar(value=False)
    names = {}
    server = None
    opened = False

    campaign = ttk.Combobox(frame, textvariable=selection, state="readonly")
    campaign.pack(fill="x", pady=5)

    def refresh(preferred=None):
        rows = campaign_catalog(data / "campaigns")
        names.clear()
        names["Исходная кампания"] = None
        for row in rows:
            if not row.archived:
                names[f"{row.name} · {row.campaign_id[:8]}"] = row.campaign_id
        active = selections(data).read().campaign_id if preferred is None else preferred
        campaign.configure(values=list(names))
        selection.set(next((label for label, key in names.items() if key == active), next(iter(names))))

    def create():
        name = simpledialog.askstring(TITLE, "Название новой кампании", parent=root)
        if name:
            refresh(create_named_campaign(data / "campaigns", uuid4().hex, name))

    def import_save():
        source = filedialog.askopenfilename(parent=root, filetypes=[("Сохранение Atlas", "*.json")])
        if source:
            refresh(import_campaign(data, source))

    def demo():
        from kalista_demo import NAME, install

        rows = campaign_catalog(data / "campaigns")
        previous = next((row.campaign_id for row in rows if row.name == NAME and not row.archived
                         and row.description == "Учебный отряд, торговец, столкновение, квест и библиотека."), None)
        refresh(previous or install(data))

    def new_player():
        if not (data / ".streamlit" / "secrets.toml").is_file():
            raise ValueError("Сначала настройте ключ ведущего при запуске игры")
        gm = simpledialog.askstring(TITLE, "Ключ ведущего", show="*", parent=root)
        if gm is None:
            return
        ident = simpledialog.askstring(TITLE, "Уникальный ID игрока", parent=root)
        if ident is None:
            return
        password = simpledialog.askstring(TITLE, "Ключ игрока (от 12 символов)", show="*", parent=root)
        if password is None:
            return
        add_player(data, gm, ident, password)
        status.set(f"Добавлен игрок {ident}. Назначьте его контроллером в разделе «Отряд».")

    def report(operation):
        try:
            operation()
        except (OSError, ValueError, KeyError) as exc:
            messagebox.showerror(TITLE, str(exc), parent=root)

    commands = ttk.Frame(frame)
    commands.pack(fill="x", pady=5)
    buttons = []
    for label, callback in (("Учебная кампания", demo), ("Новая кампания", create), ("Импорт JSON", import_save)):
        button = ttk.Button(commands, text=label, command=lambda callback=callback: report(callback))
        button.pack(side="left")
        buttons.append(button)
    access_button = ttk.Button(frame, text="Добавить индивидуального игрока", command=lambda: report(new_player))
    access_button.pack(anchor="w", pady=5)
    buttons.append(access_button)
    network = ttk.Checkbutton(frame, text="Разрешить подключение в локальной сети", variable=lan)
    network.pack(anchor="w", pady=8)
    ttk.Label(frame, textvariable=status, wraplength=430).pack(anchor="w", pady=6)
    controls = ttk.Frame(frame)
    controls.pack(anchor="w", pady=8)

    def edit_enabled(enabled):
        campaign.configure(state="readonly" if enabled else "disabled")
        for button in buttons:
            button.configure(state="normal" if enabled else "disabled")
        network.configure(state="normal" if enabled else "disabled")

    def stop():
        nonlocal server, opened
        if server is not None:
            server.stop()
            server = None
        opened = False
        edit_enabled(True)
        start.configure(text="Запустить игру", state="normal")
        stop_button.configure(state="disabled")
        status.set("Сервер остановлен.")

    def check():
        nonlocal opened
        if server is None:
            return
        try:
            if not opened and server.ready():
                opened = True
                start.configure(text="Открыть в браузере", state="normal")
                address = lan_address() if lan.get() else None
                local = f"Игроки в сети: http://{address}:{server.port}" if address else (
                    "Адрес в локальной сети не определён." if lan.get() else "Локальный режим.")
                status.set(f"{server.url}\n{local}")
                root.clipboard_clear()
                if address:
                    root.clipboard_append(f"http://{address}:{server.port}")
                webbrowser.open(server.url)
            elif not opened and time.monotonic() - server.started > 35:
                raise OSError("Сервер не ответил вовремя. Подробности в logs/server.log")
            elif opened and server.process.poll() is not None:
                raise OSError("Сервер завершился. Подробности в logs/server.log")
        except OSError as exc:
            stop()
            messagebox.showerror(TITLE, str(exc), parent=root)
        else:
            root.after(350, check)

    def start_game():
        nonlocal server
        if server is not None:
            webbrowser.open(server.url)
            return
        if not (data / ".streamlit" / "secrets.toml").exists():
            gm = simpledialog.askstring(TITLE, "Придумайте ключ ведущего (от 8 символов)", show="*", parent=root)
            if gm is None:
                return
            player = simpledialog.askstring(TITLE, "Ключ игрока (от 8 символов или пустой для игры одному)",
                                            show="*", parent=root)
            if player is None:
                return
            configure_access(data, gm, player)
        select_campaign(data, names[selection.get()])
        server = LocalServer(data, lan.get())
        edit_enabled(False)
        start.configure(state="disabled")
        stop_button.configure(state="normal")
        status.set("Запускается локальный сервер…")
        root.after(100, check)

    start = ttk.Button(controls, text="Запустить игру", command=lambda: report(start_game))
    start.pack(side="left")
    stop_button = ttk.Button(controls, text="Остановить сервер", command=stop, state="disabled")
    stop_button.pack(side="left", padx=8)

    def close():
        stop()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    refresh()
    try:
        root.mainloop()
    finally:
        if server is not None:
            server.stop()


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--serve":
        serve(int(sys.argv[2]), sys.argv[3], int(sys.argv[4]))
        return
    data = data_directory()
    try:
        setup_paths(data)
        with locked(data / "launcher.lease", timeout=0):
            launch_gui(data)
    except (LockBusy, OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        from tkinter import messagebox

        messagebox.showerror(TITLE, "Atlas уже открыт на этом компьютере." if isinstance(exc, LockBusy) else str(exc))


if __name__ == "__main__":
    main()
