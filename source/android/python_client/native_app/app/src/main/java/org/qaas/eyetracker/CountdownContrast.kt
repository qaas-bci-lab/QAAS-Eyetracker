package org.qaas.eyetracker

import android.graphics.Color

/** Pick the more legible of opaque black and white against the rendered background. */
object CountdownContrast {
    fun over(foreground: Int, background: Int = Color.WHITE): Int {
        val alpha = Color.alpha(foreground)
        fun channel(front: Int, back: Int) = (front * alpha + back * (255 - alpha) + 127) / 255
        return Color.rgb(channel(Color.red(foreground), Color.red(background)),
            channel(Color.green(foreground), Color.green(background)),
            channel(Color.blue(foreground), Color.blue(background)))
    }

    fun textColor(background: Int): Int {
        val luminance = Color.luminance(over(background))
        val blackContrast = (luminance + .05f) / .05f
        val whiteContrast = 1.05f / (luminance + .05f)
        return if (blackContrast >= whiteContrast) Color.BLACK else Color.WHITE
    }
}
