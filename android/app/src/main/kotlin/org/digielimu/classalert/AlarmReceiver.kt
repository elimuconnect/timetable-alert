package org.digielimu.classalert

import android.app.AlarmManager
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/** Compatibility receiver for alarms created by older app builds. */
class AlarmReceiver : BroadcastReceiver() {
    companion object {
        const val ACTION_PREFIX = "org.digielimu.classalert.CLASS_ALERT_ALARM_"
        private val LEGACY_ACTION_PREFIXES = arrayOf(
            "com.zaimtech.CLASS_ALERT_ALARM_V2_",
            "com.zaimtech.CLASS_ALERT_ALARM_",
        )
        const val EXTRA_ALARM_ID = "alarm_id"
        const val EXTRA_NOTIFICATION_ID = "notification_id"
        const val EXTRA_NOTIFICATION_TITLE = "notification_title"
        const val EXTRA_NOTIFICATION_BODY = "notification_body"
        const val EXTRA_SCHEDULED_AT_MS = "scheduled_at_ms"
        const val EXTRA_REPEAT_WEEKLY = "repeat_weekly"
        private const val TAG = "ClassAlertAlarm"
        private const val CHANNEL_ID = "class_alert_alarms_v3"
        private const val CHANNEL_NAME = "Class Alert Alarms"
        private const val WEEK_MS = 7L * 24L * 60L * 60L * 1000L
    }

    override fun onReceive(context: Context, intent: Intent) {
        NativeLog.init(context)
        val action = intent.action.orEmpty()
        if (!action.startsWith(ACTION_PREFIX) && LEGACY_ACTION_PREFIXES.none(action::startsWith)) {
            NativeLog.w(TAG, "ALARM_IGNORED: unexpected action=$action")
            return
        }

        val alarmId = intent.getIntExtra(
            EXTRA_ALARM_ID,
            action.substringAfterLast("_").toIntOrNull() ?: 0,
        )
        if (alarmId <= 0) {
            NativeLog.e(TAG, "ALARM_ERROR: invalid alarm ID")
            return
        }

        val notificationId = intent.getIntExtra(EXTRA_NOTIFICATION_ID, alarmId)
        val title = intent.getStringExtra(EXTRA_NOTIFICATION_TITLE) ?: "Class reminder"
        val body = intent.getStringExtra(EXTRA_NOTIFICATION_BODY) ?: "Your lesson is starting."
        val scheduledAt = intent.getStringExtra(EXTRA_SCHEDULED_AT_MS)
            ?.toLongOrNull()
            ?: intent.getLongExtra(EXTRA_SCHEDULED_AT_MS, 0L)
        NativeLog.i(TAG, "ALARM_TRIGGERED: id=$alarmId, scheduledAt=$scheduledAt")

        if (intent.getBooleanExtra(EXTRA_REPEAT_WEEKLY, false)) {
            scheduleNextWeek(context, intent, alarmId, scheduledAt)
        }
        showNotification(context, intent, notificationId, title, body)
    }

    private fun scheduleNextWeek(
        context: Context,
        source: Intent,
        alarmId: Int,
        scheduledAt: Long,
    ) {
        try {
            val manager = context.getSystemService(Context.ALARM_SERVICE) as AlarmManager
            var nextAt = (if (scheduledAt > 0L) scheduledAt else System.currentTimeMillis()) + WEEK_MS
            while (nextAt <= System.currentTimeMillis()) nextAt += WEEK_MS

            val nextIntent = Intent(context, AlarmReceiver::class.java).apply {
                action = "$ACTION_PREFIX$alarmId"
                putExtras(source.extras ?: android.os.Bundle())
                putExtra(EXTRA_ALARM_ID, alarmId)
                putExtra(EXTRA_SCHEDULED_AT_MS, nextAt.toString())
                putExtra(EXTRA_REPEAT_WEEKLY, true)
            }
            val immutableFlag = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                PendingIntent.FLAG_IMMUTABLE
            } else {
                0
            }
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or immutableFlag
            val pending = PendingIntent.getBroadcast(context, alarmId, nextIntent, flags)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S && !manager.canScheduleExactAlarms()) {
                NativeLog.w(TAG, "WEEKLY_ALARM_SKIPPED: exact alarm permission unavailable")
                return
            }
            val show = context.packageManager.getLaunchIntentForPackage(context.packageName)?.let {
                PendingIntent.getActivity(context, alarmId, it, flags)
            }
            manager.setAlarmClock(AlarmManager.AlarmClockInfo(nextAt, show), pending)
            NativeLog.i(TAG, "WEEKLY_ALARM_SCHEDULED: id=$alarmId, nextAt=$nextAt")
        } catch (error: Exception) {
            NativeLog.e(TAG, "WEEKLY_ALARM_ERROR", error)
        }
    }

    private fun showNotification(
        context: Context,
        source: Intent,
        notificationId: Int,
        title: String,
        body: String,
    ) {
        try {
            val manager = context.getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                manager.createNotificationChannel(
                    NotificationChannel(CHANNEL_ID, CHANNEL_NAME, NotificationManager.IMPORTANCE_HIGH),
                )
            }

            val immutableFlag = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                PendingIntent.FLAG_IMMUTABLE
            } else {
                0
            }
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or immutableFlag
            val launch = context.packageManager.getLaunchIntentForPackage(context.packageName)
            val openApp = launch?.apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP)
                putExtras(source.extras ?: android.os.Bundle())
                putExtra("is_alarm_trigger", true)
            }?.let { PendingIntent.getActivity(context, notificationId, it, flags) }

            val builder = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                Notification.Builder(context, CHANNEL_ID)
            } else {
                @Suppress("DEPRECATION")
                Notification.Builder(context)
            }
            val notification = builder
                .setSmallIcon(android.R.drawable.ic_lock_idle_alarm)
                .setContentTitle(title)
                .setContentText(body)
                .setStyle(Notification.BigTextStyle().bigText(body))
                .setCategory(Notification.CATEGORY_ALARM)
                .setPriority(Notification.PRIORITY_MAX)
                .setAutoCancel(true)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setContentIntent(openApp)
                .apply { if (openApp != null) setFullScreenIntent(openApp, true) }
                .build()

            manager.notify(notificationId, notification)
            NativeLog.i(TAG, "NOTIFICATION_DISPLAYED: id=$notificationId, title=$title")
        } catch (error: Exception) {
            NativeLog.e(TAG, "NOTIFICATION_DISPLAY_ERROR", error)
        }
    }
}

/** Writes native alarm diagnostics to logcat and app-private storage. */
object NativeLog {
    private const val FILE_NAME = "native_alarm.log"
    private const val MAX_BYTES = 100_000L
    private val lock = Any()
    @Volatile private var logFile: File? = null

    fun init(context: Context) {
        try {
            logFile = File(context.applicationContext.filesDir, FILE_NAME)
        } catch (error: Exception) {
            Log.e("ClassAlertAlarm", "NativeLog init failed", error)
        }
    }

    private fun write(level: String, message: String, error: Throwable?) {
        val file = logFile ?: return
        try {
            synchronized(lock) {
                if (file.exists() && file.length() > MAX_BYTES) file.delete()
                val stamp = SimpleDateFormat("yyyy-MM-dd HH:mm:ss.SSS", Locale.getDefault()).format(Date())
                val detail = if (error != null) " | ${error.javaClass.simpleName}: ${error.message}" else ""
                file.appendText("$stamp $level $message$detail\n")
            }
        } catch (writeError: Exception) {
            Log.e("ClassAlertAlarm", "NativeLog write failed", writeError)
        }
    }

    fun i(tag: String, message: String) {
        Log.i(tag, message)
        write("I", message, null)
    }

    fun w(tag: String, message: String, error: Throwable? = null) {
        if (error != null) Log.w(tag, message, error) else Log.w(tag, message)
        write("W", message, error)
    }

    fun e(tag: String, message: String, error: Throwable? = null) {
        if (error != null) Log.e(tag, message, error) else Log.e(tag, message)
        write("E", message, error)
    }
}
