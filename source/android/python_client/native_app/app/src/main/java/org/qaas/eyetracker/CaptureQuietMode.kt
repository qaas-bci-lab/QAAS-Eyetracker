package org.qaas.eyetracker

import android.app.AutomaticZenRule
import android.app.NotificationManager
import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.os.Build
import android.os.Parcel
import android.service.notification.Condition
import android.service.notification.ZenPolicy
import android.util.Base64

/** Keeps the foreground app quiet and restores the user's DND state on background. */
class CaptureQuietMode(private val context: Context) {
    private val manager = context.getSystemService(NotificationManager::class.java)
    private val saved = context.getSharedPreferences("capture_quiet_mode", Context.MODE_PRIVATE)
    private val condition = Uri.parse("condition://${context.packageName}/capture")
    val granted get() = manager.isNotificationPolicyAccessGranted

    fun enter() {
        check(granted) { "请先允许免打扰访问，再开始采集" }
        if (Build.VERSION.SDK_INT >= 35) {
            val policy = ZenPolicy.Builder().disallowAllSounds().hideAllVisualEffects()
                .allowPriorityChannels(false).build()
            val rule = AutomaticZenRule("QAAS 采集免打扰", null,
                ComponentName(context, MainActivity::class.java), condition, policy,
                NotificationManager.INTERRUPTION_FILTER_PRIORITY, true)
            var id = saved.getString("rule", null)
            if (id == null || manager.getAutomaticZenRule(id) == null) {
                id = manager.addAutomaticZenRule(rule)
                check(saved.edit().putString("rule", id).commit()) { "无法保存免打扰配置" }
            } else check(manager.updateAutomaticZenRule(id, rule)) { "无法启用采集免打扰" }
            manager.setAutomaticZenRuleState(id, Condition(condition, "正在采集", Condition.STATE_TRUE))
        } else {
            if (saved.getBoolean("active", false)) return
            check(saved.edit().putString("previous_policy", encode(manager.notificationPolicy))
                .putInt("previous_filter", manager.currentInterruptionFilter).putBoolean("active", true).commit()) {
                "无法保存原免打扰设置"
            }
            val visual = if (Build.VERSION.SDK_INT >= 28)
                NotificationManager.Policy.SUPPRESSED_EFFECT_SCREEN_OFF or NotificationManager.Policy.SUPPRESSED_EFFECT_SCREEN_ON or
                NotificationManager.Policy.SUPPRESSED_EFFECT_FULL_SCREEN_INTENT or NotificationManager.Policy.SUPPRESSED_EFFECT_LIGHTS or
                NotificationManager.Policy.SUPPRESSED_EFFECT_PEEK or NotificationManager.Policy.SUPPRESSED_EFFECT_STATUS_BAR or
                NotificationManager.Policy.SUPPRESSED_EFFECT_BADGE or NotificationManager.Policy.SUPPRESSED_EFFECT_AMBIENT or
                NotificationManager.Policy.SUPPRESSED_EFFECT_NOTIFICATION_LIST
            else NotificationManager.Policy.SUPPRESSED_EFFECT_SCREEN_OFF or NotificationManager.Policy.SUPPRESSED_EFFECT_SCREEN_ON
            try {
                manager.notificationPolicy = NotificationManager.Policy(0, 0, 0, visual)
                saved.edit().putString("applied_policy", encode(manager.notificationPolicy)).commit()
                manager.setInterruptionFilter(NotificationManager.INTERRUPTION_FILTER_NONE)
            } catch (cause: Exception) { leave(); throw cause }
        }
    }

    fun leave() {
        if (!granted) return
        if (Build.VERSION.SDK_INT >= 35) {
            saved.getString("rule", null)?.let { id ->
                if (manager.getAutomaticZenRule(id) != null)
                    manager.setAutomaticZenRuleState(id, Condition(condition, "采集已退出", Condition.STATE_FALSE))
            }
        } else if (saved.getBoolean("active", false)) {
            val previous = saved.getString("previous_policy", null)?.let(::decode)
            val applied = saved.getString("applied_policy", null)?.let(::decode)
            if (previous != null && (applied == null || manager.notificationPolicy == applied))
                manager.notificationPolicy = previous
            if (manager.currentInterruptionFilter == NotificationManager.INTERRUPTION_FILTER_NONE)
                manager.setInterruptionFilter(saved.getInt("previous_filter", NotificationManager.INTERRUPTION_FILTER_ALL))
            saved.edit().clear().commit()
        }
    }

    private fun encode(policy: NotificationManager.Policy): String = Parcel.obtain().let { parcel ->
        try { policy.writeToParcel(parcel, 0); Base64.encodeToString(parcel.marshall(), Base64.NO_WRAP) }
        finally { parcel.recycle() }
    }
    private fun decode(value: String): NotificationManager.Policy = Parcel.obtain().let { parcel ->
        try { val data = Base64.decode(value, Base64.NO_WRAP); parcel.unmarshall(data, 0, data.size)
            parcel.setDataPosition(0); NotificationManager.Policy.CREATOR.createFromParcel(parcel) }
        finally { parcel.recycle() }
    }
}
