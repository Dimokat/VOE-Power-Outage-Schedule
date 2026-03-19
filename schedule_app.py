from __future__ import annotations

import csv
import json
import os
import platform
import queue
import threading
import time
from datetime import datetime
from typing import Optional
from urllib.parse import urljoin

import customtkinter as ctk
import requests
from bs4 import BeautifulSoup
from tkinter import simpledialog, messagebox, filedialog
import tkinter as tk

try:
    from DrissionPage import ChromiumPage, ChromiumOptions

    DRISSION_AVAILABLE = True
except ImportError:
    DRISSION_AVAILABLE = False

ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

STATUS_META: dict[int, dict] = {
    0: {"label": "Відключень не заплановано", "icon": "⚡", "dark": "#2B5C2B", "light": "#C8F0C8"},
    1: {"label": "Відключення (підтверджено)",  "icon": "❌", "dark": "#7A1E1E", "light": "#FF9999"},
    2: {"label": "Відключення (можливо)",        "icon": "⚠️", "dark": "#7A5A1E", "light": "#FFD080"},
    3: {"label": "Світло було (минула година)",  "icon": "🕓", "dark": "#1E3D5A", "light": "#B0D4F0"},
    4: {"label": "Відключення було (минула год)","icon": "🕓", "dark": "#4A1E1E", "light": "#E8A0A0"},
    5: {"label": "Могло бути відкл. (мин. год)","icon": "🕓", "dark": "#4A3A1E", "light": "#E8C880"},
}

HOUR_KEYS = [f"{h:02d}:00" for h in range(24)]
PRESETS_FILE = "presets.json"
BASE_URL = "https://voe.com.ua/disconnection/detailed/"


class CloudflareSolver:
    """Opens a real browser to bypass Cloudflare challenges."""

    @staticmethod
    def _browser_path() -> Optional[str]:
        system = platform.system()
        candidates: list[str] = []

        if system == "Windows":
            candidates = [
                r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
                r"C:\Program Files (x86)\BraveSoftware\Brave-Browser\Application\brave.exe",
                os.path.expanduser(r"~\AppData\Local\BraveSoftware\Brave-Browser\Application\brave.exe"),
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            ]
        elif system == "Linux":
            candidates = [
                "/usr/bin/brave", "/usr/bin/brave-browser",
                "/usr/bin/google-chrome-stable", "/usr/bin/google-chrome",
                "/usr/bin/chromium", "/usr/bin/chromium-browser",
            ]
        elif system == "Darwin":
            candidates = [
                "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            ]

        return next((p for p in candidates if os.path.exists(p)), None)

    @staticmethod
    def _open_browser(url: str):
        if not DRISSION_AVAILABLE:
            return None
        path = CloudflareSolver._browser_path()
        if not path:
            return None
        co = ChromiumOptions()
        co.set_paths(browser_path=path)
        co.mute(True)
        co.set_argument(f"--app={url}")
        co.set_argument("--window-size=500,600")
        try:
            page = ChromiumPage(addr_or_opts=co)
            try:
                page.get(url)
            except Exception:
                pass
            try:
                page.set.window.size(500, 600)
                page.set.window.minimized()
                time.sleep(0.1)
                page.set.window.normal()
                page.run_js("window.focus()")
            except Exception:
                pass
            return page
        except Exception:
            return None

    @staticmethod
    def _wait_for_cf(page, status_cb=None) -> bool:
        """Wait up to 60 s for the Cloudflare challenge to clear."""
        for _ in range(60):
            try:
                title = page.title.lower()
                if not any(kw in title for kw in ("just a moment", "attention", "security", "зачекайте")):
                    if status_cb:
                        status_cb("✅ Cloudflare пройдено!")
                    return True
            except Exception:
                pass
            time.sleep(1)
        return False

    @staticmethod
    def get_cookies_and_ua(url: str, status_cb=None) -> tuple[Optional[dict], Optional[str]]:
        if status_cb:
            status_cb("🕒 Відкриваю браузер для Cloudflare…")
        page = CloudflareSolver._open_browser(url)
        if not page:
            return None, None
        CloudflareSolver._wait_for_cf(page, status_cb)
        cookies = {c["name"]: c["value"] for c in page.cookies()}
        ua = page.user_agent
        page.quit()
        return cookies, ua

    @staticmethod
    def fetch_json_via_browser(url: str, session=None, headers=None, status_cb=None) -> Optional[list | dict]:
        if status_cb:
            status_cb("🕒 Отримую автокомпліт через браузер…")
        page = CloudflareSolver._open_browser(url)
        if not page:
            return None
        data = None
        for _ in range(60):
            try:
                title = page.title.lower()
                is_challenge = any(kw in title for kw in ("just a moment", "security", "challenge"))
                body = page.ele("tag:body").text
                if not is_challenge and body.strip().startswith(("[", "{")):
                    raw = page.ele("tag:pre").text if page.ele("tag:pre") else body
                    data = json.loads(raw)
                    break
            except Exception:
                pass
            time.sleep(1)
        if data:
            if session:
                session.cookies.update({c["name"]: c["value"] for c in page.cookies()})
            if headers is not None:
                headers["User-Agent"] = page.user_agent
        try:
            page.quit()
        except Exception:
            pass
        return data


class Tooltip:
    def __init__(self, widget: tk.Widget, text: str) -> None:
        self._widget = widget
        self._text = text
        self._win: Optional[tk.Toplevel] = None
        widget.bind("<Enter>", self._show)
        widget.bind("<Leave>", self._hide)

    def _show(self, event) -> None:
        self._hide()
        x, y = event.x_root + 16, event.y_root - 10
        self._win = tk.Toplevel(self._widget)
        self._win.wm_overrideredirect(True)
        self._win.wm_geometry(f"+{x}+{y}")
        bg = "#1E1E2E" if ctk.get_appearance_mode() == "Dark" else "#F5F5F5"
        fg = "#CDD6F4" if ctk.get_appearance_mode() == "Dark" else "#1E1E2E"
        tk.Label(
            self._win, text=self._text, justify="left",
            background=bg, foreground=fg, relief="flat",
            font=("Segoe UI", 10), padx=8, pady=4,
        ).pack()

    def _hide(self, _event=None) -> None:
        if self._win:
            self._win.destroy()
        self._win = None


def parse_autocomplete(raw: list) -> list[dict]:
    """Clean and normalise autocomplete response items."""
    result = []
    for item in raw:
        soup = BeautifulSoup(item["label"], "html.parser")
        label = " ".join(soup.get_text().split()).replace("..", ".")
        el = soup.find(attrs={"data-id": True})
        id_val = el["data-id"] if el else item["value"]
        if not id_val:
            continue
        result.append({"id": id_val, "label": label})
    return result


def sort_key_from_day(day_name: str) -> str:
    parts = day_name.split(" ")
    if len(parts) < 2:
        return day_name
    dp = parts[1].split(".")
    return f"{dp[1]}.{dp[0]}" if len(dp) >= 2 else day_name

def get_cell_status(element) -> int:
    """
    Extract outage status from a disconnection-detailed-table-cell (or sub-) div.

    Class semantics (new site layout):
        no_disconnection              → 0  no outage planned
        has_disconnection + confirm_1 → 1  confirmed outage
        has_disconnection + confirm_2 → 2  possible outage
        has_disconnection + confirm_3 → 3  had power  (past hour, returned by API)
        has_disconnection + confirm_4 → 4  outage was (past hour, returned by API)
        has_disconnection + confirm_5 → 5  possible past outage
    """
    if not element:
        return 0
    classes = element.get("class", [])
    if "no_disconnection" in classes:
        return 0
    if "has_disconnection" in classes:
        for cls in classes:
            if cls.startswith("confirm_"):
                try:
                    return int(cls.split("_", 1)[1])
                except (ValueError, IndexError):
                    pass
        return 1
    return 0


def find_next_outage(schedule: dict, now: datetime) -> Optional[str]:
    """Return a human-readable string for the next confirmed outage from now."""
    today_str = now.strftime("%d.%m")
    for day_name in sorted(schedule.keys(), key=sort_key_from_day):
        date_part = day_name.split(" ")[-1]
        for hour_key, (sl, sr) in schedule[day_name].items():
            h = int(hour_key.split(":")[0])
            if date_part == today_str:
                if h < now.hour:
                    continue
                if h == now.hour and now.minute >= 30 and sl in (3, 4, 5):
                    continue
            if sl == 1 or sr == 1:
                half = "00" if sl == 1 else "30"
                return f"{day_name}  {h:02d}:{half}"
    return None


class VOEClient:
    """Handles all HTTP communication with voe.com.ua."""

    MAIN_URL = "https://voe.com.ua/disconnection/detailed"
    AJAX_URL = f"{MAIN_URL}?ajax_form=1&_wrapper_format=drupal_ajax"
    AC_BASE = f"{MAIN_URL}/"
    LIBRARIES_TOKEN = (
        "eJyFUVuOwzAIvJAbH8kiDnVpiPEae1Xv6dd5bfpRab9ghhGDGPCeJozFUbyLG1n8bOHkNuieauB_"
        "lZbG2JVPeLm75EXtAhSNZ1BtdgTFs19QFULXeslop1wT8AC1iJclMRbcBxQL5thHz6-KuQ3r0n0S"
        "ewdMP11Ytchi92L2VS5Kae40sZ9Ig6_CFOfT_IDmTtw9rYdUSKJJkCFkSI9zy3AxQ42pjkz6wMkk"
        "zCr9VBtYRuDb-guK4eK1kJ_bhYuEwLh9841sCV2Ebwqw2rsaqZgkzH_uvb-th6pRhOwfRxLvYDhy"
        "OE7YonCYs2S1HzijTQsuWz6_GLDO_w"
    )

    def __init__(self) -> None:
        self.session = requests.Session()
        self.headers: dict[str, str] = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Referer": self.MAIN_URL,
            "X-Requested-With": "XMLHttpRequest",
        }

    def is_blocked(self, resp: requests.Response) -> bool:
        return resp.status_code in (403, 503) or "just a moment" in resp.text.lower()

    def fetch_autocomplete(self, kind: str, parent_id: str, query: str) -> list[dict] | str | None:
        """Returns parsed list, 'BLOCKED', or None on error."""
        suffix_map = {
            "city":   "autocomplete/read_city",
            "street": f"autocomplete/read_street/{parent_id}",
            "house":  f"autocomplete/read_house/{parent_id}",
        }
        url = urljoin(self.AC_BASE, suffix_map[kind]) + f"?q={query}"
        try:
            resp = self.session.get(url, headers=self.headers, timeout=10)
            if self.is_blocked(resp):
                return "BLOCKED"
            resp.raise_for_status()
            return parse_autocomplete(resp.json())
        except Exception:
            return None

    def fetch_schedule(self, city: dict, street: dict, house: dict) -> Optional[dict]:
        """Returns {day_name: {hour_key: (left, right)}} or None."""
        try:
            resp = self.session.get(self.MAIN_URL, headers=self.headers, timeout=15)
            if self.is_blocked(resp):
                return None
            soup = BeautifulSoup(resp.text, "html.parser")
            fbi = soup.find("input", {"name": "form_build_id"})
            if not fbi:
                return None

            payload = {
                "search_type": "0",
                "city": city["label"], "city_id": city["id"],
                "street": street["label"], "street_id": street["id"],
                "house": house["label"], "house_id": house["id"],
                "form_build_id": fbi["value"],
                "form_id": "disconnection_detailed_search_form",
                "_triggering_element_name": "search",
                "_triggering_element_value": "Показати",
                "_drupal_ajax": "1",
                "ajax_page_state[theme]": "personal",
                "ajax_page_state[libraries]": self.LIBRARIES_TOKEN,
            }
            ajax = self.session.post(self.AJAX_URL, data=payload, headers=self.headers, timeout=15)
            if self.is_blocked(ajax):
                return None

            html_fragment = ""
            for cmd in ajax.json():
                if cmd.get("command") == "insert" and cmd.get("data"):
                    html_fragment = cmd["data"]
                    break
            if not html_fragment:
                return None
            return self._parse_schedule_html(html_fragment)
        except Exception as e:
            print(f"[VOEClient] fetch_schedule error: {e}")
            return None

    def _parse_schedule_html(self, html: str) -> dict:
        soup = BeautifulSoup(html, "html.parser")
        result: dict[str, dict] = {}

        container = soup.find("div", class_="disconnection-detailed-table-container")
        if not container:
            return result

        all_divs = container.find_all(
            "div", class_="disconnection-detailed-table-cell", recursive=False
        )

        current_day: Optional[str] = None
        current_cells: list = []

        def flush_day() -> None:
            nonlocal current_day, current_cells
            if current_day is None or len(current_cells) != 24:
                current_day = None
                current_cells = []
                return
            day_sched: dict[str, tuple[int, int]] = {}
            for hour_key, cell in zip(HOUR_KEYS, current_cells):
                classes = cell.get("class", [])
                if "no_disconnection" in classes:
                    day_sched[hour_key] = (0, 0)
                elif "has_disconnection" in classes:
                    if "full_hour" in classes:
                        s = get_cell_status(cell)
                        day_sched[hour_key] = (s, s)
                    else:
                        blocks = cell.find_all("div", class_="hour_block")
                        if len(blocks) >= 2:
                            sl = get_cell_status(blocks[0])
                            sr = get_cell_status(blocks[1])
                        else:
                            s = get_cell_status(cell)
                            sl = sr = s
                        day_sched[hour_key] = (sl, sr)
                else:
                    day_sched[hour_key] = (0, 0)
            result[current_day] = day_sched
            current_day = None
            current_cells = []

        for div in all_divs:
            classes = div.get("class", [])
            if "head" in classes:
                continue
            if "legend" in classes and "day_col" in classes:
                flush_day()
                current_day = " ".join(div.text.split())
                current_cells = []
            elif "cell" in classes and current_day is not None:
                current_cells.append(div)

        flush_day()
        return result


class PresetManager:
    def __init__(self, path: str = PRESETS_FILE) -> None:
        self.path = path
        self.presets: list[dict] = []
        self.last_used_index: int = -1

    def load(self, session: requests.Session, headers: dict) -> None:
        if not os.path.exists(self.path):
            return
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self.presets = data.get("items", [])
            self.last_used_index = data.get("last_used_index", -1)
            if ck := data.get("cookies"):
                session.cookies.update(ck)
            if ua := data.get("user_agent"):
                headers["User-Agent"] = ua
        except Exception as e:
            messagebox.showerror("Помилка", f"Помилка читання пресетів: {e}")

    def save(self, session: requests.Session, headers: dict, last_index: int = -1) -> None:
        self.last_used_index = last_index
        data = {
            "last_used_index": last_index,
            "items": self.presets,
            "cookies": session.cookies.get_dict(),
            "user_agent": headers.get("User-Agent", ""),
        }
        try:
            with open(self.path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=4)
        except Exception as e:
            messagebox.showerror("Помилка", f"Не вдалося зберегти файл: {e}")

    def names(self) -> list[str]:
        return [p["name"] for p in self.presets]

    def add(self, name: str, city: dict, street: dict, house: dict) -> None:
        self.presets.append({"name": name, "city": city, "street": street, "house": house})

    def delete(self, index: int) -> None:
        del self.presets[index]


class ScheduleApp(ctk.CTk):
    SIDEBAR_WIDTH = 340
    DEBOUNCE_MS   = 400
    AUTO_REFRESH_OPTIONS = {"Вимкнено": 0, "5 хв": 5, "10 хв": 10, "30 хв": 30}

    def __init__(self) -> None:
        super().__init__()

        self.title("Графік відключень — voe.com.ua")
        self.geometry("1600x1000")
        self.minsize(900, 800)

        self.client = VOEClient()
        self.presets = PresetManager()
        self.cf_lock = threading.Lock()
        self.q: queue.Queue = queue.Queue()

        self.selected_city:   Optional[dict] = None
        self.selected_street: Optional[dict] = None
        self.selected_house:  Optional[dict] = None

        self.city_options:   list[dict] = []
        self.street_options: list[dict] = []
        self.house_options:  list[dict] = []

        self._debounce_ids:    dict[str, Optional[str]] = {"city": None, "street": None, "house": None}
        self._request_tokens:  dict[str, int]           = {"city": 0, "street": 0, "house": 0}
        self._current_schedule: Optional[dict] = None
        self._auto_refresh_job: Optional[str]  = None

        self._build_layout()
        self._bind_keys()

        self.presets.load(self.client.session, self.client.headers)
        self._refresh_preset_dropdown()
        if self.presets.presets and 0 <= self.presets.last_used_index < len(self.presets.presets):
            self.preset_combo.set(self.presets.names()[self.presets.last_used_index])
            self.after(600, lambda: self._load_preset(self.presets.last_used_index))
        else:
            self._set_status("Введіть назву міста або оберіть пресет")

        self.after(100, self._drain_queue)

    def _bind_keys(self) -> None:
        self.bind("<F5>",          lambda _: self._trigger_refresh())
        self.bind("<Control-s>",   lambda _: self._save_preset())
        self.bind("<Control-e>",   lambda _: self._export_csv())
        self.bind("<Control-r>",   lambda _: self._reset_search())

    def _build_layout(self) -> None:
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        self._build_sidebar()
        self._build_main_panel()

    def _build_sidebar(self) -> None:
        self.sidebar = ctk.CTkFrame(self, width=self.SIDEBAR_WIDTH, corner_radius=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_propagate(False)
        self.sidebar.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            self.sidebar, text="⚡ Графік відключень",
            font=ctk.CTkFont(size=17, weight="bold"),
        ).grid(row=0, column=0, padx=16, pady=(18, 6), sticky="w")

        ctk.CTkLabel(
            self.sidebar, text="інформація з: voe.com.ua  |  Вінницяобленерго",
            font=ctk.CTkFont(size=11), text_color="gray",
        ).grid(row=1, column=0, padx=16, pady=(0, 14), sticky="w")

        self._section_label(self.sidebar, "💾  Збережені адреси", row=2)

        self.preset_combo = ctk.CTkComboBox(
            self.sidebar, width=self.SIDEBAR_WIDTH - 32,
            command=self._on_preset_selected,
            state="readonly",
        )
        self.preset_combo.grid(row=3, column=0, padx=16, pady=(4, 4), sticky="ew")
        self.preset_combo.set("— оберіть пресет —")

        preset_btn_row = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        preset_btn_row.grid(row=4, column=0, padx=16, pady=(0, 14), sticky="ew")
        preset_btn_row.grid_columnconfigure((0, 1), weight=1)

        ctk.CTkButton(
            preset_btn_row, text="Зберегти", width=120,
            command=self._save_preset,
        ).grid(row=0, column=0, padx=(0, 4), sticky="ew")
        ctk.CTkButton(
            preset_btn_row, text="Видалити", width=120,
            fg_color="#8B1A1A", hover_color="#C02020",
            command=self._delete_preset,
        ).grid(row=0, column=1, padx=(4, 0), sticky="ew")

        self._section_label(self.sidebar, "🔍  Пошук адреси", row=5)

        self.city_entry   = self._labeled_entry(self.sidebar, "Місто",   row=6)
        self.city_list    = self._listbox(self.sidebar, row=7)
        self.street_entry = self._labeled_entry(self.sidebar, "Вулиця", row=8,  disabled=True)
        self.street_list  = self._listbox(self.sidebar, row=9,  disabled=True)
        self.house_entry  = self._labeled_entry(self.sidebar, "Будинок",row=10, disabled=True)
        self.house_list   = self._listbox(self.sidebar, row=11, disabled=True)

        ctk.CTkButton(
            self.sidebar, text="↺  Скинути пошук", fg_color="gray40",
            hover_color="gray50", command=self._reset_search,
        ).grid(row=12, column=0, padx=16, pady=(8, 4), sticky="ew")

        self._section_label(self.sidebar, "⚙️  Налаштування", row=13)

        theme_row = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        theme_row.grid(row=14, column=0, padx=16, pady=(4, 4), sticky="ew")
        theme_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(theme_row, text="Тема:", width=70, anchor="w").grid(row=0, column=0)
        self.theme_combo = ctk.CTkComboBox(
            theme_row, values=["Dark", "Light", "System"],
            command=self._change_theme, width=160,
        )
        self.theme_combo.set(ctk.get_appearance_mode())
        self.theme_combo.grid(row=0, column=1, sticky="ew", padx=(8, 0))

        ar_row = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        ar_row.grid(row=15, column=0, padx=16, pady=(4, 14), sticky="ew")
        ar_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(ar_row, text="Авто-оновл:", width=70, anchor="w").grid(row=0, column=0)
        self.auto_refresh_combo = ctk.CTkComboBox(
            ar_row, values=list(self.AUTO_REFRESH_OPTIONS.keys()),
            command=self._update_auto_refresh, width=160,
        )
        self.auto_refresh_combo.set("Вимкнено")
        self.auto_refresh_combo.grid(row=0, column=1, sticky="ew", padx=(8, 0))

        self._section_label(self.sidebar, "🛠️  Дії", row=16)

        actions = ctk.CTkFrame(self.sidebar, fg_color="transparent")
        actions.grid(row=17, column=0, padx=16, pady=(4, 14), sticky="ew")
        actions.grid_columnconfigure((0, 1), weight=1)

        ctk.CTkButton(
            actions, text="🔄 Оновити (F5)",
            command=self._trigger_refresh,
        ).grid(row=0, column=0, padx=(0, 4), pady=2, sticky="ew")

        ctk.CTkButton(
            actions, text="📥 Експорт CSV",
            command=self._export_csv,
        ).grid(row=0, column=1, padx=(4, 0), pady=2, sticky="ew")

        ctk.CTkButton(
            actions, text="🍪 Оновити сесію",
            fg_color="#4A4A00", hover_color="#6A6A00",
            command=lambda: self._run_thread(self._threaded_solve_cf),
        ).grid(row=1, column=0, columnspan=2, pady=2, sticky="ew")

        self.cf_badge = ctk.CTkLabel(
            self.sidebar, text="🔒 Cloudflare: невідомо",
            font=ctk.CTkFont(size=11), text_color="gray",
        )
        self.cf_badge.grid(row=18, column=0, padx=16, pady=(0, 10), sticky="w")

        self.city_entry.bind("<KeyRelease>", lambda e: self._debounce("city", self.city_entry.get()))
        self.city_list.bind("<<ListboxSelect>>", self._on_city_select)
        self.street_entry.bind("<KeyRelease>", lambda e: self._debounce("street", self.street_entry.get()))
        self.street_list.bind("<<ListboxSelect>>", self._on_street_select)
        self.house_entry.bind("<KeyRelease>", lambda e: self._debounce("house", self.house_entry.get()))
        self.house_list.bind("<<ListboxSelect>>", self._on_house_select)

    def _section_label(self, parent, text: str, row: int) -> None:
        ctk.CTkLabel(
            parent, text=text,
            font=ctk.CTkFont(size=12, weight="bold"),
            text_color=("gray40", "gray70"),
        ).grid(row=row, column=0, padx=16, pady=(12, 2), sticky="w")

    def _labeled_entry(self, parent, label: str, row: int, disabled=False) -> ctk.CTkEntry:
        ctk.CTkLabel(parent, text=label, font=ctk.CTkFont(size=12), anchor="w").grid(
            row=row, column=0, padx=16, pady=(4, 0), sticky="w")
        e = ctk.CTkEntry(parent, width=self.SIDEBAR_WIDTH - 32,
                         state="disabled" if disabled else "normal")
        e.grid(row=row, column=0, padx=16, pady=(22, 0), sticky="ew")
        return e

    def _listbox(self, parent, row: int, disabled=False) -> tk.Listbox:
        frame = ctk.CTkFrame(parent, corner_radius=6, border_width=1,
                              border_color=("gray70", "gray30"))
        frame.grid(row=row, column=0, padx=16, pady=(2, 4), sticky="ew")
        lb = tk.Listbox(
            frame, height=3, exportselection=False,
            selectmode=tk.SINGLE, activestyle="none",
            relief="flat", bd=0, highlightthickness=0,
            bg="#2B2B2B" if ctk.get_appearance_mode() == "Dark" else "#F9F9F9",
            fg="#DEDEDE" if ctk.get_appearance_mode() == "Dark" else "#1E1E1E",
            selectbackground="#1F6AA5", selectforeground="white",
            font=("Segoe UI", 11),
        )
        lb.pack(fill="both", expand=True, padx=4, pady=4)
        if disabled:
            lb.config(state="disabled")
        return lb

    def _build_main_panel(self) -> None:
        self.main = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        self.main.grid(row=0, column=1, sticky="nsew", padx=0)
        self.main.grid_columnconfigure(0, weight=1)
        self.main.grid_rowconfigure(2, weight=1)

        toolbar = ctk.CTkFrame(self.main, height=44, corner_radius=0,
                                fg_color=("gray90", "gray15"))
        toolbar.grid(row=0, column=0, sticky="ew")
        toolbar.grid_columnconfigure(1, weight=1)

        self.address_label = ctk.CTkLabel(
            toolbar, text="  ⚡ Адреса не обрана",
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.address_label.grid(row=0, column=0, padx=12, pady=8, sticky="w")

        self.next_outage_label = ctk.CTkLabel(
            toolbar, text="", font=ctk.CTkFont(size=12),
            text_color=("#CC3300", "#FF7755"),
        )
        self.next_outage_label.grid(row=0, column=1, padx=12, pady=8, sticky="e")

        self.refresh_indicator = ctk.CTkLabel(
            toolbar, text="", font=ctk.CTkFont(size=11), text_color="gray",
        )
        self.refresh_indicator.grid(row=0, column=2, padx=12, pady=8, sticky="e")

        self.legend_visible = tk.BooleanVar(value=True)
        legend_toggle = ctk.CTkButton(
            self.main, text="▾ Легенда", height=24, width=100,
            fg_color="transparent", hover_color=("gray85", "gray25"),
            command=self._toggle_legend,
            font=ctk.CTkFont(size=12),
        )
        legend_toggle.grid(row=1, column=0, padx=12, pady=(6, 0), sticky="w")

        self.legend_frame = ctk.CTkFrame(self.main, corner_radius=8)
        self.legend_frame.grid(row=1, column=0, padx=12, pady=(28, 0), sticky="ew")
        self._build_legend()

        sched_container = ctk.CTkFrame(self.main, corner_radius=8)
        sched_container.grid(row=2, column=0, padx=12, pady=(8, 0), sticky="nsew")
        sched_container.grid_columnconfigure(0, weight=1)
        sched_container.grid_rowconfigure(0, weight=1)

        self.canvas = tk.Canvas(sched_container, bg=self._canvas_bg(), highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")

        v_scroll = ctk.CTkScrollbar(sched_container, command=self.canvas.yview)
        v_scroll.grid(row=0, column=1, sticky="ns")
        h_scroll = ctk.CTkScrollbar(sched_container, orientation="horizontal",
                                     command=self.canvas.xview)
        h_scroll.grid(row=1, column=0, sticky="ew")

        self.canvas.configure(yscrollcommand=v_scroll.set, xscrollcommand=h_scroll.set)

        self.sched_inner = ctk.CTkFrame(self.canvas, fg_color="transparent")
        self._canvas_window = self.canvas.create_window((0, 0), window=self.sched_inner, anchor="nw")
        self.sched_inner.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")),
        )
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind_all("<MouseWheel>", self._on_mousewheel)

        self.status_var = tk.StringVar(value="Готово")
        status_bar = ctk.CTkFrame(self.main, height=28, corner_radius=0,
                                   fg_color=("gray85", "gray18"))
        status_bar.grid(row=3, column=0, sticky="ew")
        ctk.CTkLabel(
            status_bar, textvariable=self.status_var,
            font=ctk.CTkFont(size=11), anchor="w",
        ).pack(side="left", padx=10)

        self.clock_label = ctk.CTkLabel(
            status_bar, text="", font=ctk.CTkFont(size=11), text_color="gray",
        )
        self.clock_label.pack(side="right", padx=10)
        self._tick_clock()

    def _build_legend(self) -> None:
        for w in self.legend_frame.winfo_children():
            w.destroy()
        for col, (code, meta) in enumerate(STATUS_META.items()):
            colour = meta["dark"] if ctk.get_appearance_mode() == "Dark" else meta["light"]
            ctk.CTkLabel(
                self.legend_frame, text=f"  {meta['icon']}  ",
                width=32, height=24, corner_radius=4,
                fg_color=colour, text_color="white",
            ).grid(row=0, column=col * 2, padx=(10, 2), pady=6)
            ctk.CTkLabel(
                self.legend_frame, text=meta["label"],
                font=ctk.CTkFont(size=11),
            ).grid(row=0, column=col * 2 + 1, padx=(0, 14), pady=6, sticky="w")

    def _canvas_bg(self) -> str:
        return "#1E1E2E" if ctk.get_appearance_mode() == "Dark" else "#F0F4F8"

    def _set_status(self, text: str) -> None:
        self.status_var.set(text)

    def _entry_set(self, entry: ctk.CTkEntry, text: str, disabled=True) -> None:
        entry.configure(state="normal")
        entry.delete(0, "end")
        entry.insert(0, text)
        if disabled:
            entry.configure(state="disabled")

    def _listbox_clear(self, lb: tk.Listbox) -> None:
        lb.config(state="normal")
        lb.delete(0, tk.END)

    def _run_thread(self, target, *args) -> None:
        threading.Thread(target=target, args=args, daemon=True).start()

    def _on_canvas_resize(self, event) -> None:
        self.canvas.itemconfig(self._canvas_window, width=event.width)

    def _on_mousewheel(self, event) -> None:
        self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _tick_clock(self) -> None:
        self.clock_label.configure(text=datetime.now().strftime("🕒  %d.%m.%Y  %H:%M:%S"))
        self.after(1000, self._tick_clock)

    def _change_theme(self, value: str) -> None:
        ctk.set_appearance_mode(value)
        self.canvas.configure(bg=self._canvas_bg())
        self._build_legend()

    def _toggle_legend(self) -> None:
        self.legend_visible.set(not self.legend_visible.get())
        if self.legend_visible.get():
            self.legend_frame.grid()
        else:
            self.legend_frame.grid_remove()

    def _refresh_preset_dropdown(self) -> None:
        names = self.presets.names()
        self.preset_combo.configure(values=names if names else ["— порожньо —"])

    def _on_preset_selected(self, value: str) -> None:
        names = self.presets.names()
        if value in names:
            idx = names.index(value)
            self._load_preset(idx)
            self.presets.save(self.client.session, self.client.headers, last_index=idx)

    def _load_preset(self, index: int) -> None:
        p = self.presets.presets[index]
        self.selected_city   = p["city"]
        self.selected_street = p["street"]
        self.selected_house  = p["house"]

        self._entry_set(self.city_entry,   self.selected_city["label"])
        self._entry_set(self.street_entry, self.selected_street["label"])
        self._entry_set(self.house_entry,  self.selected_house["label"])

        for lb in (self.city_list, self.street_list, self.house_list):
            self._listbox_clear(lb)
            lb.config(state="disabled")

        self._set_status(f"Завантаження графіку для: {p['name']}…")
        self._run_thread(self._threaded_get_schedule)

    def _save_preset(self) -> None:
        if not all((self.selected_city, self.selected_street, self.selected_house)):
            messagebox.showwarning("Увага", "Оберіть повну адресу перед збереженням.")
            return
        default = f"{self.selected_street['label']}, {self.selected_house['label']}"
        name = simpledialog.askstring("Збереження пресету", "Назва:", initialvalue=default)
        if not name:
            return
        self.presets.add(name, self.selected_city, self.selected_street, self.selected_house)
        self.presets.save(self.client.session, self.client.headers,
                          last_index=len(self.presets.presets) - 1)
        self._refresh_preset_dropdown()
        self.preset_combo.set(name)
        self._set_status(f"💾 Пресет '{name}' збережено.")

    def _delete_preset(self) -> None:
        name = self.preset_combo.get()
        if name not in self.presets.names():
            return
        if not messagebox.askyesno("Підтвердження", f"Видалити пресет '{name}'?"):
            return
        idx = self.presets.names().index(name)
        self.presets.delete(idx)
        self.presets.save(self.client.session, self.client.headers, last_index=-1)
        self._refresh_preset_dropdown()
        self.preset_combo.set("— оберіть пресет —")
        self._reset_search()

    def _debounce(self, kind: str, word: str) -> None:
        if self._debounce_ids[kind]:
            self.after_cancel(self._debounce_ids[kind])
        self._debounce_ids[kind] = self.after(
            self.DEBOUNCE_MS, lambda: self._fire_autocomplete(kind, word)
        )

    def _fire_autocomplete(self, kind: str, word: str) -> None:
        self._debounce_ids[kind] = None
        entry_map = {"city": self.city_entry, "street": self.street_entry, "house": self.house_entry}
        if not word or entry_map[kind].get() != word:
            return
        parent_id = ""
        if kind == "street":
            if not self.selected_city:
                return
            parent_id = self.selected_city["id"]
        elif kind == "house":
            if not self.selected_street:
                return
            parent_id = self.selected_street["id"]
        self._request_tokens[kind] += 1
        token = self._request_tokens[kind]
        self._set_status(f"🔍 Пошук {kind}: '{word}'…")
        self._run_thread(self._threaded_autocomplete, kind, parent_id, word, token)

    def _threaded_autocomplete(self, kind: str, parent_id: str, query: str, token: int) -> None:
        options = self.client.fetch_autocomplete(kind, parent_id, query)

        if options == "BLOCKED":
            with self.cf_lock:
                options = self.client.fetch_autocomplete(kind, parent_id, query)
                if options == "BLOCKED":
                    self.q.put({"type": "info", "msg": "Cloudflare: відкриваю браузер…"})
                    url = urljoin(BASE_URL, {
                        "city":   "autocomplete/read_city",
                        "street": f"autocomplete/read_street/{parent_id}",
                        "house":  f"autocomplete/read_house/{parent_id}",
                    }[kind]) + f"?q={query}"
                    raw = CloudflareSolver.fetch_json_via_browser(
                        url, self.client.session, self.client.headers,
                        status_cb=lambda m: self.q.put({"type": "info", "msg": m}),
                    )
                    if raw:
                        options = parse_autocomplete(raw)
                        self.after(0, lambda: self.presets.save(
                            self.client.session, self.client.headers,
                            last_index=self.preset_combo.current() if hasattr(self.preset_combo, "current") else -1
                        ))
                    else:
                        options = None

        if options == "BLOCKED":
            options = None

        self.q.put({"type": "autocomplete", "kind": kind, "token": token, "data": options})

    def _on_city_select(self, _event) -> None:
        sel = self.city_list.curselection()
        if not sel or sel[0] >= len(self.city_options):
            return
        self.selected_city = self.city_options[sel[0]]
        self._entry_set(self.city_entry, self.selected_city["label"])
        self._listbox_clear(self.city_list)
        self.city_list.config(state="disabled")
        self.street_entry.configure(state="normal")
        self.street_list.config(state="normal")
        self._set_status("Місто обрано. Введіть вулицю.")
        self.street_entry.focus()

    def _on_street_select(self, _event) -> None:
        sel = self.street_list.curselection()
        if not sel or sel[0] >= len(self.street_options):
            return
        self.selected_street = self.street_options[sel[0]]
        self._entry_set(self.street_entry, self.selected_street["label"])
        self._listbox_clear(self.street_list)
        self.street_list.config(state="disabled")
        self.house_entry.configure(state="normal")
        self.house_list.config(state="normal")
        self._set_status("Вулицю обрано. Введіть будинок.")
        self.house_entry.focus()

    def _on_house_select(self, _event) -> None:
        sel = self.house_list.curselection()
        if not sel or sel[0] >= len(self.house_options):
            return
        self.selected_house = self.house_options[sel[0]]
        self._entry_set(self.house_entry, self.selected_house["label"])
        self._listbox_clear(self.house_list)
        self.house_list.config(state="disabled")
        self._set_status("Завантаження графіку…")
        self._run_thread(self._threaded_get_schedule)

    def _reset_search(self) -> None:
        self.selected_city = self.selected_street = self.selected_house = None
        for e in (self.city_entry, self.street_entry, self.house_entry):
            e.configure(state="normal")
            e.delete(0, "end")
        self.street_entry.configure(state="disabled")
        self.house_entry.configure(state="disabled")
        for lb in (self.city_list, self.street_list, self.house_list):
            self._listbox_clear(lb)
            lb.config(state="disabled")
        self.city_list.config(state="normal")
        self.preset_combo.set("— оберіть пресет —")
        for w in self.sched_inner.winfo_children():
            w.destroy()
        self.address_label.configure(text="  ⚡ Адреса не обрана")
        self.next_outage_label.configure(text="")
        self._set_status("Введіть назву міста")

    def _trigger_refresh(self) -> None:
        if self.selected_city and self.selected_street and self.selected_house:
            self._set_status("🔄 Оновлення…")
            self._run_thread(self._threaded_get_schedule)

    def _threaded_get_schedule(self) -> None:
        sched = self.client.fetch_schedule(
            self.selected_city, self.selected_street, self.selected_house
        )
        if sched is None:
            solved = self._threaded_solve_cf()
            if solved:
                sched = self.client.fetch_schedule(
                    self.selected_city, self.selected_street, self.selected_house
                )
        self.q.put({"type": "schedule", "data": sched})

    def _threaded_solve_cf(self) -> bool:
        self.q.put({"type": "info", "msg": "🌐 Оновлення сесії через браузер…"})
        cookies, ua = CloudflareSolver.get_cookies_and_ua(
            BASE_URL,
            status_cb=lambda m: self.q.put({"type": "info", "msg": m}),
        )
        if cookies and ua:
            self.client.session.cookies.update(cookies)
            self.client.headers["User-Agent"] = ua
            self.q.put({"type": "cf_ok"})
            self.after(0, lambda: self.presets.save(self.client.session, self.client.headers))
            return True
        self.q.put({"type": "cf_fail"})
        return False

    def _update_auto_refresh(self, value: str) -> None:
        if self._auto_refresh_job:
            self.after_cancel(self._auto_refresh_job)
            self._auto_refresh_job = None
        minutes = self.AUTO_REFRESH_OPTIONS.get(value, 0)
        if minutes > 0:
            self._schedule_auto_refresh(minutes * 60 * 1000)
            self._set_status(f"⏰ Авто-оновлення кожні {minutes} хв увімкнено.")

    def _schedule_auto_refresh(self, ms: int) -> None:
        self._auto_refresh_job = self.after(ms, self._auto_refresh_callback)

    def _auto_refresh_callback(self) -> None:
        self._trigger_refresh()
        minutes = self.AUTO_REFRESH_OPTIONS.get(self.auto_refresh_combo.get(), 0)
        if minutes:
            self._schedule_auto_refresh(minutes * 60 * 1000)
        self.refresh_indicator.configure(
            text=f"Оновлено: {datetime.now().strftime('%H:%M')}"
        )

    def _export_csv(self) -> None:
        if not self._current_schedule:
            messagebox.showinfo("Немає даних", "Спочатку завантажте графік.")
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            filetypes=[("CSV файл", "*.csv")],
            title="Зберегти як CSV",
        )
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["День"] + HOUR_KEYS)
            for day in sorted(self._current_schedule, key=sort_key_from_day):
                row = [day]
                for h in HOUR_KEYS:
                    sl, sr = self._current_schedule[day][h]
                    row.append(f"{STATUS_META[sl]['icon']}/{STATUS_META[sr]['icon']}")
                writer.writerow(row)
        self._set_status(f"📥 Збережено: {path}")

    def _render_schedule(self, schedule: dict) -> None:
        for w in self.sched_inner.winfo_children():
            w.destroy()

        if not schedule:
            ctk.CTkLabel(
                self.sched_inner,
                text="❌ Не вдалося отримати графік.\nМожливо, Cloudflare заблокував запит.",
                font=ctk.CTkFont(size=14), text_color="#FF6666",
            ).pack(pady=40)
            self._set_status("❌ Помилка завантаження графіку.")
            return

        self._current_schedule = schedule
        now = datetime.now()
        today_str = now.strftime("%d.%m")

        addr = (
            f"  ⚡  {self.selected_city['label']}, "
            f"{self.selected_street['label']}, "
            f"буд. {self.selected_house['label']}"
        )
        self.address_label.configure(text=addr)

        next_out = find_next_outage(schedule, now)
        self.next_outage_label.configure(
            text=f"🔴 Наступне відключення: {next_out}" if next_out else "✅ Заплановані відключення відсутні",
        )

        is_dark = ctk.get_appearance_mode() == "Dark"
        header_bg  = "#2A2A3A" if is_dark else "#D8E4F0"
        header_fg  = "#A0B4D0" if is_dark else "#3A5A7A"
        today_bg   = "#1A3A1A" if is_dark else "#DFFFD8"
        cell_border= "#3A3A4A" if is_dark else "#C0C8D4"

        cols = len(HOUR_KEYS) + 1

        ctk.CTkLabel(
            self.sched_inner, text="День", width=110, height=32,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=header_bg, text_color=header_fg, corner_radius=4,
        ).grid(row=0, column=0, padx=1, pady=1, sticky="nsew")

        for c, hour in enumerate(HOUR_KEYS, 1):
            ctk.CTkLabel(
                self.sched_inner, text=hour, width=52, height=32,
                font=ctk.CTkFont(size=10, weight="bold"),
                fg_color=header_bg, text_color=header_fg, corner_radius=4,
            ).grid(row=0, column=c, padx=1, pady=1, sticky="nsew")

        for r, day_name in enumerate(sorted(schedule.keys(), key=sort_key_from_day), 1):
            date_part = day_name.split(" ")[-1]
            is_today  = date_part == today_str
            row_bg    = today_bg if is_today else "transparent"

            day_label = ctk.CTkLabel(
                self.sched_inner, text=day_name, width=110, height=36,
                font=ctk.CTkFont(size=11, weight="bold" if is_today else "normal"),
                fg_color=row_bg, corner_radius=4, anchor="w",
            )
            day_label.grid(row=r, column=0, padx=1, pady=1, sticky="nsew")
            if is_today:
                Tooltip(day_label, "📅 Сьогодні")

            day_data = schedule[day_name]

            for c, hour_key in enumerate(HOUR_KEYS, 1):
                sl, sr = day_data[hour_key]
                h_int  = int(hour_key.split(":")[0])

                # Adjust past hours for today (only if the API hasn't already
                # returned a past-status code, i.e. status < 3).
                if is_today:
                    if h_int < now.hour:
                        sl = sl + 3 if sl < 3 else sl
                        sr = sr + 3 if sr < 3 else sr
                    elif h_int == now.hour and now.minute >= 30:
                        sl = sl + 3 if sl < 3 else sl

                cell_frame = ctk.CTkFrame(
                    self.sched_inner, width=52, height=36,
                    fg_color=cell_border, corner_radius=3,
                )
                cell_frame.grid(row=r, column=c, padx=1, pady=1, sticky="nsew")
                cell_frame.grid_propagate(False)
                cell_frame.grid_columnconfigure((0, 1), weight=1)

                lc = STATUS_META[sl]["dark" if is_dark else "light"]
                rc = STATUS_META[sr]["dark" if is_dark else "light"]

                lbl_l = tk.Label(cell_frame, bg=lc, cursor="hand2", relief="flat")
                lbl_l.grid(row=0, column=0, sticky="nsew", padx=(1, 0), pady=1)
                Tooltip(lbl_l, f"{STATUS_META[sl]['icon']} {h_int:02d}:00–{h_int:02d}:30\n{STATUS_META[sl]['label']}")
                self._bind_hover(lbl_l, lc)

                lbl_r = tk.Label(cell_frame, bg=rc, cursor="hand2", relief="flat")
                lbl_r.grid(row=0, column=1, sticky="nsew", padx=(0, 1), pady=1)
                Tooltip(lbl_r, f"{STATUS_META[sr]['icon']} {h_int:02d}:30–{h_int+1:02d}:00\n{STATUS_META[sr]['label']}")
                self._bind_hover(lbl_r, rc)

        self.sched_inner.columnconfigure(0, weight=2)
        for i in range(1, cols):
            self.sched_inner.columnconfigure(i, weight=1)

        self._set_status(
            f"✅ Графік отримано о {datetime.now().strftime('%H:%M:%S')} | "
            f"{len(schedule)} дні(в)"
        )

    def _bind_hover(self, widget: tk.Label, base_color: str) -> None:
        """Lighten the cell on hover for a subtle interactive feel."""
        def _on_enter(_e):
            try:
                r = int(base_color[1:3], 16)
                g = int(base_color[3:5], 16)
                b = int(base_color[5:7], 16)
                lighter = f"#{min(r+40,255):02x}{min(g+40,255):02x}{min(b+40,255):02x}"
                widget.config(bg=lighter)
            except Exception:
                pass

        def _on_leave(_e):
            widget.config(bg=base_color)

        widget.bind("<Enter>", _on_enter)
        widget.bind("<Leave>", _on_leave)

    def _drain_queue(self) -> None:
        try:
            while True:
                msg = self.q.get_nowait()
                self._handle_message(msg)
        except queue.Empty:
            pass
        finally:
            self.after(100, self._drain_queue)

    def _handle_message(self, msg: dict) -> None:
        t = msg["type"]

        if t == "info":
            self._set_status(msg["msg"])

        elif t == "autocomplete":
            self._apply_autocomplete(msg["kind"], msg["data"], msg.get("token"))

        elif t == "schedule":
            self._render_schedule(msg["data"])

        elif t == "cf_ok":
            self.cf_badge.configure(text="🔓 Cloudflare: сесію оновлено", text_color="#55CC55")

        elif t == "cf_fail":
            self.cf_badge.configure(text="🔒 Cloudflare: помилка", text_color="#CC5555")
            messagebox.showerror("Cloudflare", "Не вдалося пройти Cloudflare перевірку.")

        elif t == "error":
            messagebox.showerror("Помилка", msg.get("msg", "Невідома помилка"))

    def _apply_autocomplete(self, kind: str, data: Optional[list], token: Optional[int]) -> None:
        if token is not None and token != self._request_tokens.get(kind):
            return
        lb_map = {"city": self.city_list, "street": self.street_list, "house": self.house_list}
        opt_map = {"city": "city_options", "street": "street_options", "house": "house_options"}
        lb = lb_map[kind]
        lb.config(state="normal")
        lb.delete(0, tk.END)
        if not data:
            self._set_status("Нічого не знайдено.")
            return
        setattr(self, opt_map[kind], data)
        for item in data:
            lb.insert(tk.END, item["label"])
        self._set_status(f"Знайдено: {len(data)} варіантів. Оберіть зі списку.")

if __name__ == "__main__":
    app = ScheduleApp()
    app.mainloop()