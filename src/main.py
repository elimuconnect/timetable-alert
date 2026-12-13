import asyncio
import base64
import json
import os
import pathlib
import re
import faulthandler
import traceback
from datetime import datetime, time, timedelta

import flet as ft
import flet_webview_all as fwa
import flet_notifications as ftn
import flet_audio as fta


# ============================================================
# PATHS / STORAGE
# ============================================================

BASE_DIR = pathlib.Path(__file__).resolve().parent

STORAGE_DIR = pathlib.Path(
    os.environ.get(
        "FLET_APP_STORAGE_DATA",
        str(BASE_DIR),
    )
)

STORAGE_DIR.mkdir(parents=True, exist_ok=True)

ALERTS_FILE = STORAGE_DIR / "alerts.txt"
LOG_FILE = STORAGE_DIR / "debug.log"
SETTINGS_FILE = STORAGE_DIR / "settings.json"


# ============================================================
# DEBUG LOGGING
# ============================================================

def _log(message):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as stream:
            stream.write(
                f"{datetime.now():%Y-%m-%d %H:%M:%S} "
                f"{message}\n"
            )
            stream.flush()
    except Exception:
        pass


try:
    _FAULT_FILE = open(LOG_FILE, "a", encoding="utf-8")
    faulthandler.enable(_FAULT_FILE)
except Exception:
    _FAULT_FILE = None


# ============================================================
# MAIN APP
# ============================================================

class SmartAlert:

    DEFAULT_REMINDER_MINUTES = 5

    DAYS = [
        "Monday", "Tuesday", "Wednesday", "Thursday",
        "Friday", "Saturday", "Sunday",
    ]

    TIME_FORMATS = (
        "%H:%M",
        "%H.%M",
        "%I:%M %p",
        "%I:%M%p",
        "%I %p",
    )

    def __init__(self, page: ft.Page):
        self.page = page
        self._fallback_notifications = {}
        self._android_alarm = None
        self._android_alarm_retry_after = 0.0
        self._last_handled_alarm_signature = None
        self.settings = self._load_settings()
        self.use_custom_sound = bool(self.settings.get("custom_sound", True))
        self.theme_mode_name = self.settings.get("theme_mode", "system")
        self.custom_sound_path = self.settings.get("custom_sound_path")
        page.theme_mode = {
            "dark": ft.ThemeMode.DARK,
            "light": ft.ThemeMode.LIGHT,
        }.get(self.theme_mode_name, ft.ThemeMode.SYSTEM)
        self._showing_settings = False
        self.notifications = ftn.Notifications(on_tap=self._on_notification_tap)
        self.custom_audio = fta.Audio(
            context=fta.AudioContext(
                focus=fta.AudioFocus.GAIN,
                respect_silence=False,
            )
        )
        page.services.append(self.custom_audio)
        self.permission_handler = None
        if (
            self.page.web
            or self.page.platform
            in (
                ft.PagePlatform.ANDROID,
                ft.PagePlatform.IOS,
                ft.PagePlatform.WINDOWS,
            )
        ):
            try:
                import flet_permission_handler as fph

                self.permission_handler = fph.PermissionHandler()
                page.services.append(self.permission_handler)
            except Exception as exc:
                _log(f"PERMISSION: could not register Android handler: {exc!r}")

        # ----------------------------------------------------
        # LOAD HTML
        # ----------------------------------------------------

        try:
            html = (BASE_DIR / "index.html").read_text(
                encoding="utf-8"
            )
        except Exception as exc:
            _log(f"STARTUP: index.html ERROR: {exc!r}")

            html = """
            <!DOCTYPE html>
            <html>
            <head>
                <meta name="viewport"
                      content="width=device-width, initial-scale=1">
            </head>
            <body>
                <h2>Timetable Lesson Alert</h2>
                <p>index.html could not be loaded.</p>
            </body>
            </html>
            """

        # ----------------------------------------------------
        # WEBVIEW
        # ----------------------------------------------------

        try:
            self.webview = fwa.FletWebviewAll(
                html=html,
                expand=True,
                allow_webview_permissions=True,
                background_color=ft.Colors.BLACK,
            )

            self.webview.javascript_channels = ["FletBridge"]
            self.webview.on_javascript_message = self.on_message
            self.webview.on_page_finished = self._on_webview_page_finished

        except Exception as exc:
            _log(
                "STARTUP: WebView creation ERROR:\n"
                + traceback.format_exc()
            )
            raise RuntimeError(
                f"Could not create timetable WebView: {exc}"
            ) from exc

        # ----------------------------------------------------
        # FILE PICKER
        # ----------------------------------------------------

        self.picker = ft.FilePicker()

        try:
            page.services.append(self.picker)
        except (AttributeError, TypeError):
            page.overlay.append(self.picker)

        # ----------------------------------------------------
        # APP BAR
        # ----------------------------------------------------

        self.app_title = ft.Text(
            "Timetable Lesson Alert",
            font_family="Roboto",
            size=20,
            weight=ft.FontWeight.BOLD,
        )
        self.settings_button = ft.IconButton(
            icon=ft.Icons.SETTINGS,
            tooltip="Settings",
            on_click=self._toggle_settings,
        )
        page.appbar = ft.AppBar(
            leading=ft.Image(
                src="splash_android.png",
                width=40,
                height=40,
                border_radius=ft.BorderRadius.all(30)
            ),
            title=self.app_title,
            center_title=True,
            bgcolor=ft.Colors.BLUE,
            actions=[self.settings_button],
        )
        self.settings_view = self._build_settings_view()
        self.settings_view.visible = False

        page.add(self.webview, self.settings_view)

        _log("STARTUP: UI created successfully")

        page.on_app_lifecycle_state_change = self._on_lifecycle_change

        if self.page.platform == ft.PagePlatform.ANDROID:
            self._start_task(self._android_startup, "android_startup")
            self._start_task(self.monitor_alarm_intents, "alarm_intent_monitor")
        else:
            if self.page.platform == ft.PagePlatform.IOS:
                self._start_task(self.request_permission, "permissions")
            self._start_task(self.restore_alarms, "restore_alarms")

        _log("STARTUP: SmartAlert initialized successfully")

    # ========================================================
    # TASK MANAGEMENT
    # ========================================================

    def _start_task(self, coroutine_function, task_name):
        try:
            task = asyncio.create_task(coroutine_function())
            task.add_done_callback(
                lambda completed: self._task_done(
                    completed,
                    task_name,
                )
            )
            return task
        except Exception:
            _log(
                f"TASK: Could not start {task_name}:\n"
                + traceback.format_exc()
            )
            return None

    @staticmethod
    def _task_done(task, task_name):
        try:
            task.result()
        except asyncio.CancelledError:
            _log(f"TASK: {task_name} cancelled")
        except Exception as exc:
            _log(
                f"TASK: {task_name} FAILED: {exc!r}\n"
                + "".join(
                    traceback.format_exception(
                        type(exc), exc, exc.__traceback__
                    )
                )
            )

    def _on_test_clicked(self, _):
        self._start_task(
            self.test_notification,
            "test_notification",
        )

    def _on_permissions_clicked(self, _):
        self._start_task(
            lambda: self.request_permission(from_user=True),
            "manual_permissions",
        )

    def _load_settings(self):
        for path in (SETTINGS_FILE, STORAGE_DIR / "notification_settings.json"):
            try:
                value = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(value, dict):
                    return value
            except (OSError, ValueError, TypeError):
                continue
        return {}

    def _save_settings(self):
        try:
            SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
            temporary = SETTINGS_FILE.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(self.settings, indent=2), encoding="utf-8"
            )
            temporary.replace(SETTINGS_FILE)
        except OSError as exc:
            _log(f"SETTINGS: save failed: {exc!r}")

    def _toggle_settings(self, _):
        self._showing_settings = not self._showing_settings
        self.app_title.value = (
            "Settings" if self._showing_settings else "Timetable Lesson Alert"
        )
        self.settings_button.icon = (
            ft.Icons.ARROW_BACK if self._showing_settings else ft.Icons.SETTINGS
        )
        self.settings_button.tooltip = "Back" if self._showing_settings else "Settings"
        self.webview.visible = not self._showing_settings
        self.settings_view.visible = self._showing_settings
        if self._showing_settings:
            self._refresh_alarm_list()
        self.page.update()

    def _build_settings_view(self):
        self.theme_dropdown = ft.Dropdown(
            label="Appearance",
            value=self.theme_mode_name,
            options=[
                ft.DropdownOption(key="system", text="System default"),
                ft.DropdownOption(key="light", text="Light"),
                ft.DropdownOption(key="dark", text="Dark"),
            ],
            on_select=self._on_theme_changed,
        )
        self.sound_switch = ft.Switch(
            label="Play bundled notification sound (Android)",
            value=self.use_custom_sound,
            disabled=self.page.platform != ft.PagePlatform.ANDROID,
            on_change=self._on_custom_sound_changed,
        )
        self.custom_sound_label = ft.Text(
            pathlib.Path(self.custom_sound_path).name
            if self.custom_sound_path
            else "No custom sound uploaded"
        )
        return ft.Container(
            expand=True,
            padding=24,
            content=ft.Column(
                controls=[
                    ft.Text("Notification settings", size=22, weight=ft.FontWeight.BOLD),
                    ft.Text(
                        "Test alerts and manage the permissions needed for class reminders."
                    ),
                    self.theme_dropdown,
                    ft.FilledButton(
                        "Test notification",
                        icon=ft.Icons.NOTIFICATIONS_ACTIVE,
                        on_click=self._on_test_clicked,
                    ),
                    ft.OutlinedButton(
                        "Request permissions",
                        icon=ft.Icons.SECURITY,
                        on_click=self._on_permissions_clicked,
                    ),
                    ft.Divider(),
                    ft.Text("Custom sound", size=18, weight=ft.FontWeight.BOLD),
                    ft.OutlinedButton(
                        "Upload sound file",
                        icon=ft.Icons.UPLOAD_FILE,
                        on_click=self._upload_custom_sound,
                    ),
                    self.custom_sound_label,
                    ft.OutlinedButton(
                        "Preview uploaded sound",
                        icon=ft.Icons.PLAY_ARROW,
                        on_click=self._preview_custom_sound,
                    ),
                   
                    ft.Divider(),
                    self.sound_switch,
                    
                    ft.Divider(),
                    ft.Text("Manage alarms", size=18, weight=ft.FontWeight.BOLD),
                    ft.Text("Choose individual alarms to clear, or remove them all."),
                    self._build_alarm_list(),
                    ft.OutlinedButton(
                        "Clear selected alarms",
                        icon=ft.Icons.DELETE_OUTLINE,
                        on_click=self._on_clear_selected_clicked,
                    ),
                    ft.FilledButton(
                        "Clear all alarms",
                        icon=ft.Icons.DELETE_FOREVER,
                        style=ft.ButtonStyle(bgcolor=ft.Colors.RED_700),
                        on_click=self._on_clear_all_clicked,
                    ),
                ],
                spacing=18,
                scroll=ft.ScrollMode.AUTO,
            ),
        )

    def _build_alarm_list(self):
        self.alarm_checks = {}
        self.alarm_list = ft.Column(spacing=4)
        self._refresh_alarm_list()
        return self.alarm_list

    def _refresh_alarm_list(self):
        if not hasattr(self, "alarm_list"):
            return
        records = self._load_records()
        self.alarm_checks = {}
        controls = []
        for record in records:
            when = record["class_time"].strftime("%a, %b %d at %H:%M")
            label = f"{record['subject']} - {record.get('grade') or 'Class'} - {when}"
            checkbox = ft.Checkbox(label=label, value=False)
            self.alarm_checks[int(record["id"])] = checkbox
            controls.append(checkbox)
        if not controls:
            controls.append(ft.Text("No scheduled alarms."))
        self.alarm_list.controls = controls

    def _on_clear_selected_clicked(self, _):
        self._start_task(self._clear_selected_alarms, "clear_selected_alarms")

    def _on_clear_all_clicked(self, _):
        self._start_task(self._clear_all_alarms, "clear_all_alarms")

    async def _clear_selected_alarms(self):
        selected_ids = {
            alarm_id for alarm_id, checkbox in self.alarm_checks.items()
            if checkbox.value
        }
        if not selected_ids:
            self._toast("Select one or more alarms first.", ok=False)
            return
        records = self._load_records()
        remaining = []
        removed = 0
        for record in records:
            if int(record["id"]) in selected_ids:
                removed += 1
            else:
                remaining.append(record)
        if not self._save_records(remaining):
            self._toast("Could not save the alarm changes.", ok=False)
            return
        for record in records:
            if int(record["id"]) in selected_ids:
                await self._cancel_alarm(record["id"])
        self._refresh_alarm_list()
        self.page.update()
        self._toast(f"Cleared {removed} alarm(s).")

    async def _clear_all_alarms(self):
        records = self._load_records()
        if not self._save_records([]):
            self._toast("Could not save the alarm changes.", ok=False)
            return
        for record in records:
            await self._cancel_alarm(record["id"])
        self._refresh_alarm_list()
        self.page.update()
        self._toast(f"Cleared all alarms ({len(records)} removed).")

    def _on_custom_sound_changed(self, event):
        self.use_custom_sound = bool(event.control.value)
        self.settings["custom_sound"] = self.use_custom_sound
        self._save_settings()
        self._toast(
            "Bundled Android notification sound enabled."
            if self.use_custom_sound
            else "Android default notification sound enabled."
        )

    def _on_theme_changed(self, event):
        self.theme_mode_name = event.control.value or "system"
        self.settings["theme_mode"] = self.theme_mode_name
        self.page.theme_mode = {
            "dark": ft.ThemeMode.DARK,
            "light": ft.ThemeMode.LIGHT,
        }.get(self.theme_mode_name, ft.ThemeMode.SYSTEM)
        self._save_settings()
        self.page.update()
        self._start_task(self._apply_webview_theme, "apply_webview_theme")

    async def _apply_webview_theme(self):
        try:
            await self.webview.run_javascript(
                "(()=>{const mode=" + json.dumps(self.theme_mode_name) + ";"
                "document.documentElement.dataset.theme=mode==='system'"
                "?(matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light'):mode;})()"
            )
        except Exception as exc:
            _log(f"SETTINGS: WebView theme update failed: {exc!r}")

    def _on_webview_page_finished(self, _):
        self._start_task(self._apply_webview_theme, "apply_webview_theme")

    async def _upload_custom_sound(self, _):
        try:
            files = await self.picker.pick_files(
                dialog_title="Choose an alarm sound",
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["mp3", "wav", "ogg", "m4a"],
                allow_multiple=False,
                with_data=True,
            )
            if not files:
                return
            selected = files[0]
            data = getattr(selected, "bytes", None)
            if not data and getattr(selected, "path", None):
                data = pathlib.Path(selected.path).read_bytes()
            if not data:
                self._toast("Could not read the selected sound file.", ok=False)
                return
            if len(data) > 10 * 1024 * 1024:
                self._toast("Choose a sound file smaller than 10 MB.", ok=False)
                return
            suffix = pathlib.Path(selected.name).suffix.lower()
            if suffix not in (".mp3", ".wav", ".ogg", ".m4a"):
                self._toast("Choose an MP3, WAV, OGG, or M4A sound file.", ok=False)
                return
            destination = STORAGE_DIR / f"custom_alarm{suffix}"
            destination.write_bytes(data)
            self.custom_sound_path = str(destination)
            self.settings["custom_sound_path"] = self.custom_sound_path
            self._save_settings()
            self.custom_sound_label.value = selected.name
            self.page.update()
            self._toast("Custom sound uploaded and saved.")
        except Exception as exc:
            _log(f"SETTINGS: sound upload failed: {exc!r}\n{traceback.format_exc()}")
            self._toast("Sound upload failed. Check debug.log.", ok=False)

    def _preview_custom_sound(self, _):
        self._start_task(self._play_custom_sound, "preview_custom_sound")

    async def _play_custom_sound(self):
        if not self.custom_sound_path:
            self._toast("Upload a sound file first.", ok=False)
            return False
        try:
            self.custom_audio.src = pathlib.Path(self.custom_sound_path).read_bytes()
            await self.custom_audio.play()
            return True
        except Exception as exc:
            _log(f"SETTINGS: sound preview failed: {exc!r}")
            return False

    async def _android_startup(self):
        # Handle an alarm launch before opening permission settings so the
        # lesson dialog is not delayed or hidden.
        await self.check_for_alarm_intent()
        await self.request_permission()
        await self.restore_alarms()

    async def monitor_alarm_intents(self):
        while True:
            await self.check_for_alarm_intent()
            await asyncio.sleep(1)

    def _get_android_alarm(self):
        now = asyncio.get_running_loop().time()
        if self._android_alarm is None or (
            not getattr(self._android_alarm, "ready", False)
            and now >= self._android_alarm_retry_after
        ):
            from flet_alarm import FletAlarm

            self._android_alarm = FletAlarm()
            self._android_alarm_retry_after = now + 5.0
        return self._android_alarm

    async def check_for_alarm_intent(self):
        if self.page.platform != ft.PagePlatform.ANDROID:
            return

        try:
            alarm = self._get_android_alarm()
            intent = alarm.current_intent()
            if intent is None or not intent.getBooleanExtra(
                "is_alarm_trigger", False
            ):
                return

            alarm_id = int(intent.getIntExtra("alarm_id", 0))
            scheduled_at = intent.getStringExtra("scheduled_at_ms") or ""
            signature = (alarm_id, str(scheduled_at))
            if alarm_id <= 0 or signature == self._last_handled_alarm_signature:
                return

            self._last_handled_alarm_signature = signature
            records = self._load_records()
            record = next(
                (item for item in records if int(item["id"]) == alarm_id),
                None,
            )

            title = intent.getStringExtra("notification_title") or "Class reminder"
            body = intent.getStringExtra("notification_body") or "Your lesson is starting."
            subject = record.get("subject", title) if record else title
            grade = record.get("grade", "") if record else ""

            self.page.show_dialog(
                ft.AlertDialog(
                    modal=True,
                    title=ft.Text("Time for class!"),
                    content=ft.Text(
                        f"{subject}"
                        + (f"\nGrade: {grade}" if grade else "")
                        + f"\n\n{body}"
                    ),
                    actions=[
                        ft.TextButton(
                            "Dismiss",
                            on_click=lambda _: self.close_dialog(),
                        )
                    ],
                )
            )

            if self.custom_sound_path:
                await self._play_custom_sound()

            try:
                await self.notifications.show(
                    id=alarm_id,
                    title=title,
                    body=body,
                    options=self._alarm_notification_options(),
                )
            except Exception as exc:
                _log(f"ALARM: notification display failed: {exc!r}")

            alarm.clear_current_intent()

            if record:
                next_class = record["class_time"] + timedelta(days=7)
                while next_class <= datetime.now():
                    next_class += timedelta(days=7)
                record["class_time"] = next_class
                record["time"] = self._alarm_time(
                    next_class,
                    record["reminder_before"],
                )
                self._save_records(records)
                await self._schedule_alarm(
                    record["id"],
                    record["time"],
                    record["subject"],
                    record["grade"],
                    record.get("announcement", ""),
                )

            _log(f"ALARM: handled activity intent id={alarm_id}")

        except Exception as exc:
            _log(
                f"ALARM: activity intent ERROR: {exc!r}\n"
                + traceback.format_exc()
            )

    # ========================================================
    # WEBVIEW -> PYTHON
    # ========================================================

    def on_message(self, event):
        try:
            body = event.message_body

            if isinstance(body, (str, bytes, bytearray)):
                data = json.loads(body)
            else:
                data = body

            if isinstance(data, dict) and data.get("action") == "pick_docx":
                self._start_task(self.pick_docx, "pick_docx")
                return

            lessons = self._parse_payload(data)
            self._start_task(lambda: self._sync_and_report(lessons), "sync_timetable")
            return

        except (ValueError, TypeError) as exc:
            _log(f"WEBVIEW: invalid message: {exc!r}")
            self._toast(
                "Could not read the timetable data.",
                ok=False,
            )

        except Exception as exc:
            _log(
                f"TIMETABLE: processing ERROR: {exc!r}\n"
                + traceback.format_exc()
            )
            self._toast(
                "Timetable processing failed. Check debug.log.",
                ok=False,
            )

    @staticmethod
    def _parse_payload(data):
        if isinstance(data, dict):
            for key in ("lessons", "timetable", "table", "data"):
                if isinstance(data.get(key), list):
                    return data[key]
            return [data]

        if isinstance(data, list):
            return data

        raise TypeError(
            f"Unsupported payload type: {type(data).__name__}"
        )

    # ========================================================
    # DOCX PICKER
    # ========================================================

    async def pick_docx(self):
        try:
            files = await self.picker.pick_files(
                allow_multiple=False,
                allowed_extensions=["docx"],
                with_data=True,
            )

            if not files:
                return

            selected = files[0]
            data = getattr(selected, "bytes", None)

            if not data and getattr(selected, "path", None):
                try:
                    data = pathlib.Path(selected.path).read_bytes()
                except Exception as exc:
                    _log(f"FILE: path read ERROR: {exc!r}")

            if not data:
                self._toast(
                    "Could not read the selected DOCX file.",
                    ok=False,
                )
                return

            encoded = base64.b64encode(data).decode("ascii")

            await self.webview.run_javascript(
                "receiveDocx("
                f"{json.dumps(selected.name)}, "
                f"{json.dumps(encoded)}"
                ")"
            )

            _log(f"FILE: DOCX delivered: {selected.name}")

        except Exception as exc:
            _log(
                f"FILE: picker ERROR: {exc!r}\n"
                + traceback.format_exc()
            )
            self._toast(
                "File selection failed. Check debug.log.",
                ok=False,
            )

    # ========================================================
    # TIMETABLE VALIDATION AND REGISTRATION
    # ========================================================

    async def _sync_and_report(self, lessons):
        had_old_alarms = bool(self._load_records())
        scheduled, skipped = await self.sync_timetable(lessons)
        if scheduled == 0:
            self._toast("No new timetable alarms were registered. Check debug.log.", ok=False)
        elif skipped:
            message = f"{scheduled} lesson alerts set; {skipped} lesson(s) skipped."
            if had_old_alarms:
                message += " Previous timetable alerts were replaced."
            self._toast(message)
        else:
            message = f"{scheduled} lesson alerts set."
            if had_old_alarms:
                message += " Previous timetable alerts were replaced."
            self._toast(message)

    async def sync_timetable(self, lessons):
        if not isinstance(lessons, list) or not lessons:
            _log("TIMETABLE: empty or invalid timetable rejected")
            return 0, 1

        old_records = self._load_records()
        records = []
        skipped = 0

        for lesson in lessons:
            try:
                record = self._build_record(lesson, len(records) + 1)
                if record is None:
                    skipped += 1
                else:
                    records.append(record)
            except Exception as exc:
                skipped += 1
                _log(
                    f"TIMETABLE: invalid lesson: {exc!r}\n"
                    + traceback.format_exc()
                )

        if not records:
            _log("TIMETABLE: no valid lessons; old alarms retained")
            return 0, skipped

        existing_ids = {
            int(record["id"])
            for record in old_records
        }

        base_id = int(datetime.now().timestamp()) % 1_000_000_000

        for index, record in enumerate(records):
            candidate = (base_id + index + 1) % 2_000_000_000

            if candidate <= 0:
                candidate = index + 1

            while candidate in existing_ids:
                candidate = (candidate + 1) % 2_000_000_000
                if candidate <= 0:
                    candidate = 1

            record["id"] = candidate
            existing_ids.add(candidate)

        scheduled_records = []

        for record in records:
            try:
                await self._schedule_alarm(
                    record["id"],
                    record["time"],
                    record["subject"],
                    record["grade"],
                    record.get("announcement", ""),
                )
                scheduled_records.append(record)

            except Exception as exc:
                _log(
                    f"TIMETABLE: scheduling failed for "
                    f"{record['id']}: {exc!r}\n"
                    + traceback.format_exc()
                )
                break

        if len(scheduled_records) != len(records):
            for record in scheduled_records:
                await self._cancel_alarm(record["id"])

            _log(
                "TIMETABLE: registration failed; "
                "old saved records retained"
            )
            return 0, skipped + 1

        if not self._save_records(records):
            for record in scheduled_records:
                await self._cancel_alarm(record["id"])

            _log("TIMETABLE: save failed; new alarms cancelled")
            return 0, skipped + 1

        new_ids = {int(record["id"]) for record in records}

        for old in old_records:
            if int(old["id"]) not in new_ids:
                await self._cancel_alarm(old["id"])

        _log(
            f"TIMETABLE: replacement complete; "
            f"scheduled={len(records)}, skipped={skipped}"
        )
        self._refresh_alarm_list()

        return len(records), skipped

    def _build_record(self, lesson, nt_id):
        if not isinstance(lesson, dict):
            return None

        row = {
            str(key).lower().strip(): value
            for key, value in lesson.items()
        }

        day = self._parse_day(row.get("day"))
        start = self._parse_start_time(row.get("time"))
        subject = self._clean(
            row.get("lesson") or row.get("subject")
        )

        if day is None or start is None or not subject:
            _log(f"TIMETABLE: skipping invalid lesson: {lesson!r}")
            return None

        grade = self._clean(row.get("class") or row.get("grade"))
        announcement = self._clean(
            row.get("announcement") or row.get("speech")
        )

        reminder = self._to_int(
            row.get("reminder"),
            self.DEFAULT_REMINDER_MINUTES,
        )
        reminder = max(0, min(reminder, 1440))

        class_time = self._next_weekday(day, start)
        alarm_time = self._alarm_time(class_time, reminder)

        return {
            "id": nt_id,
            "time": alarm_time,
            "class_time": class_time,
            "reminder_before": reminder,
            "subject": subject,
            "grade": grade,
            "announcement": announcement,
        }

    # ========================================================
    # DATE AND TIME HELPERS
    # ========================================================

    @staticmethod
    def _clean(value):
        return (
            str(value or "")
            .replace("|", " ")
            .replace("\n", " ")
            .replace("\r", " ")
            .strip()
        )

    @staticmethod
    def _to_int(value, default):
        try:
            number = int(str(value).strip().split()[0])
            return number if number >= 0 else default
        except (ValueError, IndexError, TypeError):
            return default

    def _parse_day(self, value):
        text = re.sub(r"[^a-z]", "", str(value or "").lower())

        if len(text) < 2:
            return None

        for index, name in enumerate(self.DAYS):
            if name.lower().startswith(text) or text == name[:3].lower():
                return index

        return None

    def _parse_start_time(self, value):
        text = str(value or "").strip()

        if not text:
            return None

        start = re.split(
            r"\s*[-\u2013\u2014]\s*|\s+to\s+",
            text,
            maxsplit=1,
            flags=re.I,
        )[0].strip()

        start = re.sub(r"\s+", " ", start)

        for fmt in self.TIME_FORMATS:
            try:
                return datetime.strptime(start.upper(), fmt).time()
            except ValueError:
                continue

        match = re.fullmatch(r"(\d{1,2})[:.](\d{2})", start)

        if match:
            hour, minute = map(int, match.groups())
            if 0 <= hour <= 23 and 0 <= minute <= 59:
                return time(hour, minute)

        return None

    @staticmethod
    def _next_weekday(day_index, start):
        now = datetime.now()
        days_ahead = (day_index - now.weekday()) % 7

        candidate = datetime.combine(
            now.date() + timedelta(days=days_ahead),
            start,
        )

        if candidate <= now:
            candidate += timedelta(days=7)

        return candidate

    @staticmethod
    def _alarm_time(class_time, reminder):
        candidate = class_time - timedelta(minutes=reminder)

        # Never send a past time to Android AlarmManager.
        # If the reminder time has passed, alert at class time.
        return candidate if candidate > datetime.now() else class_time

    @staticmethod
    def _next_future(value):
        now = datetime.now()
        while value <= now:
            value += timedelta(days=7)
        return value

    # ========================================================
    # STORAGE
    # ========================================================

    def _load_records(self):
        if not ALERTS_FILE.exists():
            return []

        records = []

        try:
            lines = ALERTS_FILE.read_text(
                encoding="utf-8"
            ).splitlines()
        except Exception as exc:
            _log(f"STORAGE: read ERROR: {exc!r}")
            return []

        for line in lines:
            if not line.strip():
                continue

            try:
                parts = line.split("|")

                if len(parts) == 6:
                    parts.append("")

                if len(parts) != 7:
                    _log(f"STORAGE: malformed record: {line!r}")
                    continue

                alarm_id, alarm, klass, reminder, subject, grade, announcement = parts

                records.append({
                    "id": int(alarm_id),
                    "time": datetime.fromisoformat(alarm),
                    "class_time": datetime.fromisoformat(klass),
                    "reminder_before": int(reminder),
                    "subject": subject,
                    "grade": grade,
                    "announcement": announcement,
                })

            except (ValueError, TypeError) as exc:
                _log(f"STORAGE: invalid record: {exc!r}")

        return records

    def _save_records(self, records):
        temp_file = ALERTS_FILE.with_suffix(".tmp")

        try:
            ALERTS_FILE.parent.mkdir(parents=True, exist_ok=True)

            with open(temp_file, "w", encoding="utf-8") as stream:
                for record in records:
                    stream.write(
                        f"{record['id']}|"
                        f"{record['time'].isoformat()}|"
                        f"{record['class_time'].isoformat()}|"
                        f"{record['reminder_before']}|"
                        f"{record['subject']}|"
                        f"{record['grade']}|"
                        f"{record.get('announcement', '')}\n"
                    )

                stream.flush()
                os.fsync(stream.fileno())

            temp_file.replace(ALERTS_FILE)
            _log(f"STORAGE: saved {len(records)} records")
            return True

        except Exception as exc:
            _log(
                f"STORAGE: write ERROR: {exc!r}\n"
                + traceback.format_exc()
            )

            try:
                temp_file.unlink(missing_ok=True)
            except Exception:
                pass

            return False

    # ========================================================
    # ANDROID ALARMS
    # ========================================================

    async def _schedule_alarm(
        self,
        nt_id,
        when,
        subject,
        grade,
        announcement="",
    ):
        if not isinstance(when, datetime):
            raise TypeError("Alarm time must be datetime")

        if when <= datetime.now():
            raise ValueError(
                f"Refusing to schedule past alarm: {when.isoformat()}"
            )

        grade_text = f" for {grade}" if grade else ""

        announcement_text = str(announcement or "").strip()
        if not announcement_text:
            announcement_text = f"Your {subject} class{grade_text} is starting now."

        title = f"Class Starting: {subject}"
        if grade:
            title += f", grade {grade}"

        message = f"Your {subject} class{grade_text} is ready."

        _log(
            f"ALARM: registering id={nt_id}; "
            f"time={when.isoformat()}; "
            f"announcement={announcement_text!r}"
        )

        options = (
            self._alarm_notification_options()
            if self.page.platform == ft.PagePlatform.ANDROID
            else None
        )
        if self.page.web or self.page.platform == ft.PagePlatform.LINUX:
            old_task = self._fallback_notifications.pop(int(nt_id), None)
            if old_task:
                old_task.cancel()
            self._fallback_notifications[int(nt_id)] = asyncio.create_task(
                self._run_foreground_reminder(
                    int(nt_id), when, title, message, announcement_text
                )
            )
        elif self.page.platform == ft.PagePlatform.ANDROID:
            alarm_set = self._get_android_alarm().set_alarm(
                scheduled_time=when,
                alarm_id=int(nt_id),
                title=title,
                message=message,
                repeat_weekly=False,
            )
            if not alarm_set:
                raise RuntimeError("Android alarm bridge could not schedule the alarm")
        else:
            weekly = self.page.platform in (
                ft.PagePlatform.IOS,
                ft.PagePlatform.MACOS,
            )
            await self.notifications.schedule(
                id=int(nt_id), when=when, title=title, body=message,
                payload=announcement_text, options=options,
                match_components=(
                    ftn.DateTimeComponents.DAY_OF_WEEK_AND_TIME if weekly else None
                ),
                schedule_mode=ftn.AndroidScheduleMode.EXACT_ALLOW_WHILE_IDLE,
            )

        _log(f"ALARM: registered id={nt_id}")

    async def _cancel_alarm(self, nt_id):
        task = self._fallback_notifications.pop(int(nt_id), None)
        if task:
            task.cancel()
        if self.page.platform == ft.PagePlatform.ANDROID:
            try:
                self._get_android_alarm().cancel_alarm(int(nt_id))
            except Exception as exc:
                _log(f"ALARM: Android cancel failed id={nt_id}: {exc!r}")
        try:
            await self.notifications.cancel(int(nt_id))
            _log(f"NOTIFICATION: cancelled id={nt_id}")
        except Exception as exc:
            _log(
                f"ALARM: cancel ERROR id={nt_id}: {exc!r}"
            )

    async def _run_foreground_reminder(self, nt_id, when, title, body, announcement):
        """Linux and web cannot persist scheduled notifications; notify while app runs."""
        try:
            while True:
                delay = (when - datetime.now()).total_seconds()
                if delay > 0:
                    await asyncio.sleep(delay)
                self.page.show_dialog(
                    ft.AlertDialog(
                        modal=True,
                        title=ft.Text(title),
                        content=ft.Text(body),
                        actions=[
                            ft.TextButton("Dismiss", on_click=lambda _: self.close_dialog())
                        ],
                    )
                )
                if self.custom_sound_path:
                    await self._play_custom_sound()
                await self.notifications.show(
                    id=nt_id, title=title, body=body, payload=announcement
                )
                when += timedelta(days=7)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            _log(f"FOREGROUND REMINDER failed id={nt_id}: {exc!r}")

    def _alarm_notification_options(self):
        channel_id = (
            "class_alerts_custom_sound_v2"
            if self.use_custom_sound
            else "class_alerts_default_sound_v2"
        )
        return ftn.NotificationOptions(
            android=ftn.AndroidOptions(
                full_screen_intent=True,
                category=ftn.AndroidCategory.ALARM,
                channel=ftn.NotificationChannel(
                    id=channel_id,
                    name="Class alerts",
                    description="Scheduled timetable reminders",
                    importance=ftn.AndroidImportance.MAX,
                    sound="alarmsound" if self.use_custom_sound else None,
                    play_sound=True,
                    enable_vibration=True,
                    audio_attributes_usage=ftn.AndroidAudioAttributesUsage.ALARM,
                ),
            )
        )


    # ========================================================
    # NOTIFICATIONS
    # ========================================================

    async def _send_notification(self, nt_id, title, body):
        try:
            await self.notifications.show(
                id=nt_id, title=title, body=body,
                options=(
                    self._alarm_notification_options()
                    if self.page.platform == ft.PagePlatform.ANDROID
                    else None
                ),
            )
            return True

        except Exception as exc:
            _log(
                f"NOTIFICATION: send ERROR: {exc!r}\n"
                + traceback.format_exc()
            )
            return False

    # ========================================================
    # UI FEEDBACK
    # ========================================================

    def _toast(self, message, ok=True):
        try:
            self.page.show_dialog(
                ft.SnackBar(
                    content=ft.Text(message),
                    bgcolor=(
                        ft.Colors.GREEN_400
                        if ok
                        else ft.Colors.RED_400
                    ),
                )
            )
        except Exception as exc:
            _log(f"UI: toast ERROR: {exc!r}")

    def close_dialog(self):
        try:
            self.page.pop_dialog()
        except Exception:
            pass

        try:
            self.page.update()
        except Exception:
            pass

    # ========================================================
    # RESTORE SAVED ALARMS
    # ========================================================

    async def restore_alarms(self):
        records = self._load_records()

        if not records:
            _log("RESTORE: no saved alarms")
            return

        changed = False

        for record in records:
            try:
                class_time = self._next_future(record["class_time"])
                alarm_time = self._alarm_time(
                    class_time,
                    record["reminder_before"],
                )

                if (
                    class_time != record["class_time"]
                    or alarm_time != record["time"]
                ):
                    record["class_time"] = class_time
                    record["time"] = alarm_time
                    changed = True

                await self._schedule_alarm(
                    record["id"],
                    alarm_time,
                    record["subject"],
                    record["grade"],
                    record.get("announcement", ""),
                )

            except Exception as exc:
                _log(
                    f"RESTORE: alarm {record.get('id')} failed: "
                    f"{exc!r}\n"
                    + traceback.format_exc()
                )

        if changed:
            self._save_records(records)

        _log(f"RESTORE: processed {len(records)} saved alarms")

    # ========================================================
    # PREVIOUS LOG
    # ========================================================

    async def show_last_log(self):
        await asyncio.sleep(2)

        try:
            text = (
                LOG_FILE.read_text(
                    encoding="utf-8",
                    errors="replace",
                )
                if LOG_FILE.exists()
                else ""
            )

            if text.strip():
                self.page.show_dialog(
                    ft.AlertDialog(
                        title=ft.Text("Previous run log"),
                        content=ft.Column(
                            [
                                ft.Text(
                                    text[-5000:],
                                    selectable=True,
                                    size=11,
                                )
                            ],
                            scroll=ft.ScrollMode.AUTO,
                            height=400,
                        ),
                        actions=[
                            ft.TextButton(
                                "OK",
                                on_click=lambda _: self.close_dialog(),
                            )
                        ],
                    )
                )

            _log("STARTUP: app started")

        except Exception as exc:
            _log(
                f"LOG DISPLAY: ERROR: {exc!r}\n"
                + traceback.format_exc()
            )

    async def test_notification(self):
        body = "If you see this, notifications are working!"
        if self.page.web:
            try:
                await self.notifications.request_permissions()
            except Exception as exc:
                _log(f"PERMISSION: browser notification request failed: {exc!r}")

        sent = await self._send_notification(999, "Test Notification", body)

        if sent and self.custom_sound_path:
            await self._play_custom_sound()

        self._toast(
            "Test notification sent."
            if sent
            else "Test notification failed. Check permissions.",
            ok=sent,
        )

    # ========================================================
    # PERMISSIONS
    # ========================================================

    async def request_permission(self, from_user=False):
        handler_platform = (
            self.page.web
            or self.page.platform
            in (
                ft.PagePlatform.ANDROID,
                ft.PagePlatform.IOS,
                ft.PagePlatform.WINDOWS,
            )
        )

        if handler_platform and self.permission_handler is not None:
            try:
                import flet_permission_handler as fph

                notification_status = await self.permission_handler.request(
                    fph.Permission.NOTIFICATION
                )
                granted = (
                    notification_status is not None
                    and notification_status.name in ("GRANTED", "PROVISIONAL")
                )
                _log(f"PERMISSION: notifications={notification_status}")
                if from_user and not granted and not self.page.web:
                    await self.permission_handler.open_app_settings()
                elif from_user and not granted and self.page.web:
                    self._toast(
                        "Allow notifications for this site in your browser settings.",
                        ok=False,
                    )
            except Exception as exc:
                _log(f"PERMISSION: handler notification request failed: {exc!r}")
        elif not self.page.web or from_user:
            # macOS and Linux are not supported by flet-permission-handler.
            try:
                granted = await self.notifications.request_permissions()
                _log(f"PERMISSION: notifications: {granted}")
                if from_user and not granted:
                    await self.notifications.open_settings()
            except Exception as exc:
                _log(f"PERMISSION: notification request failed: {exc!r}")

        if self.page.platform == ft.PagePlatform.ANDROID:
            import flet_permission_handler as fph

            permission_handler = self.permission_handler
            if permission_handler is None:
                _log("PERMISSION: Android PermissionHandler service is unavailable")
            else:
                for permission in (
                    fph.Permission.SCHEDULE_EXACT_ALARM,
                    fph.Permission.SYSTEM_ALERT_WINDOW,
                    fph.Permission.IGNORE_BATTERY_OPTIMIZATIONS,
                ):
                    try:
                        status = await permission_handler.request(permission)
                        _log(
                            f"PERMISSION: {permission.name}="
                            f"{getattr(status, 'name', status)}"
                        )
                    except Exception as permission_error:
                        _log(
                            f"PERMISSION: {permission.name} request failed: "
                            f"{permission_error!r}"
                        )

            try:
                full_screen = await self.notifications.request_full_screen_intent_permission()
                _log(f"PERMISSION: full-screen intent={full_screen}")
            except Exception as exc:
                _log(f"PERMISSION: full-screen intent request failed: {exc!r}")

    async def _on_notification_tap(self, event):
        text = (event.payload or "").strip()
        if text:
            self.page.show_dialog(
                ft.AlertDialog(
                    modal=True,
                    title=ft.Text("Time for class!"),
                    content=ft.Text(text),
                    actions=[
                        ft.TextButton(
                            "Dismiss",
                            on_click=lambda _: self.close_dialog(),
                        )
                    ],
                )
            )
            if (
                self.custom_sound_path
                and self.page.platform != ft.PagePlatform.ANDROID
            ):
                await self._play_custom_sound()
        if self.page.platform == ft.PagePlatform.WINDOWS:
            # Windows delivers recurring calendar schedules only once.
            await self.restore_alarms()

    async def _on_lifecycle_change(self, event):
        if event.state == ft.AppLifecycleState.RESUME:
            if self.page.platform == ft.PagePlatform.ANDROID:
                await self.check_for_alarm_intent()
            await self.restore_alarms()


# ============================================================
# FLET ENTRY POINT
# ============================================================

def main(page: ft.Page):
    try:
        page.title = "Smart Timetable Lesson Alert"
        SmartAlert(page)
    except Exception as exc:
        _log(
            f"FATAL: main() failed: {exc!r}\n"
            + traceback.format_exc()
        )
        raise


ft.run(main, assets_dir="assets")
