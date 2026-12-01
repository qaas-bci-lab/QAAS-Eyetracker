package org.qaas.eyetracker

import java.util.Locale
import kotlin.math.min
import kotlin.math.roundToInt

/** Physical-pixel contain geometry and bounded seek conversion for history playback. */
object VideoPlaybackLayout {
    data class Size(val width: Int, val height: Int)

    fun contain(viewWidth: Int, viewHeight: Int, videoWidth: Int, videoHeight: Int): Size {
        if (viewWidth <= 0 || viewHeight <= 0 || videoWidth <= 0 || videoHeight <= 0) return Size(0, 0)
        val scale = min(viewWidth.toDouble() / videoWidth, viewHeight.toDouble() / videoHeight)
        return Size((videoWidth * scale).roundToInt().coerceIn(1, viewWidth),
            (videoHeight * scale).roundToInt().coerceIn(1, viewHeight))
    }

    fun seekMillis(progress: Int, durationMs: Int, maximum: Int = 1000): Int {
        if (durationMs <= 0 || maximum <= 0) return 0
        return (durationMs.toLong() * progress.coerceIn(0, maximum) / maximum).toInt()
    }

    fun progress(positionMs: Int, durationMs: Int, maximum: Int = 1000): Int {
        if (durationMs <= 0 || maximum <= 0) return 0
        return (positionMs.coerceIn(0, durationMs).toLong() * maximum / durationMs).toInt()
    }

    fun time(milliseconds: Int): String {
        val seconds = milliseconds.coerceAtLeast(0) / 1000
        return if (seconds >= 3600) String.format(Locale.ROOT, "%d:%02d:%02d", seconds / 3600, seconds / 60 % 60, seconds % 60)
            else String.format(Locale.ROOT, "%d:%02d", seconds / 60, seconds % 60)
    }
}
