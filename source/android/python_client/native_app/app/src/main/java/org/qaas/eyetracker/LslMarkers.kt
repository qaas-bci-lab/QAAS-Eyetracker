package org.qaas.eyetracker

import android.content.Context
import android.net.wifi.WifiManager
import android.os.Build
import android.os.SystemClock

/** The same native Lab Streaming Layer string marker outlet as the desktop app. */
class LslMarkers(context: Context) : AutoCloseable {
    private val wifi = context.applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager
    private var multicast: WifiManager.MulticastLock? = null
    private var handle = 0L
    var error: String? = null; private set
    val ready: Boolean get() = handle != 0L
    fun open() {
        if (ready) return
        try {
            System.loadLibrary("qaas_lsl")
            multicast = wifi.createMulticastLock("qaas-lsl").apply { setReferenceCounted(false); acquire() }
            handle = nativeCreate("eyetracker:${Build.MODEL}:android")
            check(ready) { "LSL出口创建失败" }
            error = null
        } catch (e: Throwable) { error = e.message ?: e.javaClass.simpleName; close() }
    }
    fun emit(code: String, elapsedRealtimeNs: Long): Boolean {
        if (!ready) return false
        return nativePush(handle, code, (SystemClock.elapsedRealtimeNanos() - elapsedRealtimeNs) / 1e9)
    }
    override fun close() {
        if (handle != 0L) nativeClose(handle)
        handle = 0L
        multicast?.let { if (it.isHeld) it.release() }; multicast = null
    }
    private external fun nativeCreate(source: String): Long
    private external fun nativePush(handle: Long, code: String, ageSeconds: Double): Boolean
    private external fun nativeClose(handle: Long)
}
