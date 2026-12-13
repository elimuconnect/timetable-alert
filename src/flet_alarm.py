"""Android alarm bridge for the Flet activity.

Pyjnius is loaded lazily so importing this module never requires Android on
desktop or web. Initialization errors are logged and leave the app usable.
"""

import datetime
import os
import time
import traceback


ACTION_PREFIX = "org.digielimu.classalert.CLASS_ALERT_ALARM_"


def _log(message):
    try:
        print(f"[FletAlarm] {message}", flush=True)
    except Exception:
        pass


def _log_exception(label, error):
    _log(f"{label}: {type(error).__name__}: {error}")
    try:
        _log(traceback.format_exc())
    except Exception:
        pass


class FletAlarm:
    def __init__(self):
        self.ready = False
        self.activity = None
        self.alarm_manager = None
        self.notification_manager = None
        self.Intent = None
        self.PendingIntent = None
        self.AlarmManager = None
        self.sdk = 0

        try:
            from jnius import autoclass, cast

            _log("Pyjnius import succeeded")
            self.Intent = autoclass("android.content.Intent")
            self.PendingIntent = autoclass("android.app.PendingIntent")
            self.AlarmManager = autoclass("android.app.AlarmManager")
            self.sdk = int(autoclass("android.os.Build$VERSION").SDK_INT)
            _log(f"Loaded Android alarm classes; sdk={self.sdk}")
            self.activity = self._get_activity(autoclass)
            if self.activity is None:
                raise RuntimeError("Flet Android Activity is not available")
            _log("Flet Activity host resolved")

            # Use service-name strings instead of loading Context as a Java
            # class; Context lookup caused ClassNotFoundException in this APK.
            alarm_service = self.activity.getSystemService("alarm")
            if alarm_service is None:
                raise RuntimeError("Android AlarmManager service is unavailable")
            self.alarm_manager = cast("android.app.AlarmManager", alarm_service)

            notification_service = self.activity.getSystemService("notification")
            if notification_service is not None:
                self.notification_manager = cast(
                    "android.app.NotificationManager", notification_service
                )

            self.package_name = str(self.activity.getPackageName())
            self.ready = True
            _log(f"Android alarm bridge ready; sdk={self.sdk}; package={self.package_name}")
        except Exception as error:
            _log_exception("Android initialization unavailable", error)

    @staticmethod
    def _get_activity(autoclass):
        configured_host = os.environ.get("MAIN_ACTIVITY_HOST_CLASS_NAME")
        candidates = (
            configured_host,
            "org.flet.app.FletActivity",
            "org.kivy.android.PythonActivity",
            "org.renpy.android.PythonActivity",
        )
        seen = set()
        for class_name in candidates:
            if not class_name or class_name in seen:
                continue
            seen.add(class_name)
            try:
                host = autoclass(class_name)
                raw_activity = host.mActivity
                if raw_activity is not None:
                    # Preserve the Activity proxy supplied by Flet's host.
                    return raw_activity
            except Exception as error:
                _log(f"Activity host {class_name!r} unavailable: {error}")
        return None

    def _pending_flags(self, update=False, no_create=False):
        flags = 0
        if self.sdk >= 23:
            flags |= int(self.PendingIntent.FLAG_IMMUTABLE)
        if update:
            flags |= int(self.PendingIntent.FLAG_UPDATE_CURRENT)
        if no_create:
            flags |= int(self.PendingIntent.FLAG_NO_CREATE)
        return flags

    def _build_intent(
        self,
        alarm_id,
        title=None,
        message=None,
        scheduled_at_ms=None,
        repeat_weekly=False,
    ):
        intent = self.Intent(self.activity, self.activity.getClass())
        intent.addFlags(int(self.Intent.FLAG_ACTIVITY_NEW_TASK))
        intent.addFlags(int(self.Intent.FLAG_ACTIVITY_CLEAR_TOP))
        intent.addFlags(int(self.Intent.FLAG_ACTIVITY_SINGLE_TOP))
        intent.setPackage(self.package_name)
        intent.setAction(f"{ACTION_PREFIX}{int(alarm_id)}")
        intent.putExtra("alarm_id", int(alarm_id))
        intent.putExtra("notification_id", int(alarm_id))
        intent.putExtra("is_alarm_trigger", True)
        intent.putExtra("repeat_weekly", bool(repeat_weekly))
        if title is not None:
            intent.putExtra("notification_title", str(title))
        if message is not None:
            intent.putExtra("notification_body", str(message))
        if scheduled_at_ms is not None:
            # A string avoids Pyjnius selecting an overflowing int overload.
            intent.putExtra("scheduled_at_ms", str(int(scheduled_at_ms)))
        return intent

    def _get_pending_intent(
        self,
        alarm_id,
        update=False,
        no_create=False,
        title=None,
        message=None,
        scheduled_at_ms=None,
        repeat_weekly=False,
    ):
        intent = self._build_intent(
            alarm_id=alarm_id,
            title=title,
            message=message,
            scheduled_at_ms=scheduled_at_ms,
            repeat_weekly=repeat_weekly,
        )
        return self.PendingIntent.getActivity(
            self.activity,
            int(alarm_id),
            intent,
            self._pending_flags(update=update, no_create=no_create),
        )

    def current_intent(self):
        if not self.ready:
            return None
        try:
            return self.activity.getIntent()
        except Exception as error:
            _log_exception("Could not read Activity intent", error)
            return None

    def clear_current_intent(self):
        intent = self.current_intent()
        if intent is None:
            return
        for extra in (
            "is_alarm_trigger",
            "alarm_id",
            "notification_id",
            "notification_title",
            "notification_body",
            "scheduled_at_ms",
            "repeat_weekly",
        ):
            try:
                intent.removeExtra(extra)
            except Exception:
                pass

    def can_schedule_exact_alarms(self):
        if not self.ready:
            return False
        if self.sdk < 31:
            return True
        try:
            return bool(self.alarm_manager.canScheduleExactAlarms())
        except Exception as error:
            _log_exception("Exact alarm permission check failed", error)
            return False

    def set_alarm(
        self,
        scheduled_time: datetime.datetime,
        alarm_id: int,
        title="Class Reminder",
        message="Check your timetable.",
        repeat_weekly=False,
    ):
        if not isinstance(scheduled_time, datetime.datetime):
            raise TypeError("scheduled_time must be datetime.datetime")
        if not self.ready:
            _log(f"Cannot schedule alarm {alarm_id}: Android bridge is unavailable")
            return False

        alarm_id = int(alarm_id)
        if alarm_id <= 0:
            raise ValueError("alarm_id must be greater than zero")
        trigger_ms = int(scheduled_time.timestamp() * 1000)
        if trigger_ms <= int(time.time() * 1000):
            raise ValueError(f"Alarm time is in the past: {scheduled_time.isoformat()}")
        if not self.can_schedule_exact_alarms():
            raise PermissionError("Exact alarm access is not enabled")

        pending = self._get_pending_intent(
            alarm_id=alarm_id,
            update=True,
            title=title,
            message=message,
            scheduled_at_ms=trigger_ms,
            repeat_weekly=repeat_weekly,
        )
        if pending is None:
            raise RuntimeError("Android failed to create the alarm PendingIntent")

        try:
            self.alarm_manager.cancel(pending)
            if repeat_weekly:
                self.alarm_manager.setRepeating(
                    self.AlarmManager.RTC_WAKEUP,
                    trigger_ms,
                    7 * 24 * 60 * 60 * 1000,
                    pending,
                )
            elif self.sdk >= 23:
                self.alarm_manager.setExactAndAllowWhileIdle(
                    self.AlarmManager.RTC_WAKEUP, trigger_ms, pending
                )
            else:
                self.alarm_manager.setExact(
                    self.AlarmManager.RTC_WAKEUP, trigger_ms, pending
                )
            _log(f"Scheduled alarm id={alarm_id} at {scheduled_time.isoformat()}")
            return True
        except Exception as error:
            _log_exception(f"Could not schedule alarm {alarm_id}", error)
            raise

    def cancel_alarm(self, alarm_id: int):
        if not self.ready:
            _log(f"Cannot cancel alarm {alarm_id}: Android bridge is unavailable")
            return False
        try:
            alarm_id = int(alarm_id)
            pending = self._get_pending_intent(alarm_id, no_create=True)
            if pending is not None:
                self.alarm_manager.cancel(pending)
                pending.cancel()
            if self.notification_manager is not None:
                self.notification_manager.cancel(alarm_id)
            _log(f"Cancelled alarm id={alarm_id}")
            return True
        except Exception as error:
            _log_exception(f"Could not cancel alarm {alarm_id}", error)
            return False

    def cancel_all(self, alarm_ids):
        return all(self.cancel_alarm(alarm_id) for alarm_id in alarm_ids)
