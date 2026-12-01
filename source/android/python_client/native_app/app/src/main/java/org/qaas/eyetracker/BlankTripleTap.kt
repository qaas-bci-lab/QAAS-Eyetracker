package org.qaas.eyetracker

/** Recognize three completed, single-pointer taps in a noninteractive region.
 * Android button/mouse routing stays in the View; this class has no UI clock or
 * camera dependency and never delays an ordinary action to disambiguate taps.
 */
class BlankTripleTap(
    private val touchSlopPx: Float,
    private val maxGapMs: Long = 350,
    private val maxSpanMs: Long = 800,
    private val maxHoldMs: Long = 350
) {
    private data class Press(val id: Int, val x: Float, val y: Float, val timeMs: Long)
    private var press: Press? = null
    private var count = 0
    private var firstUpMs = 0L
    private var lastUpMs = 0L

    init { require(touchSlopPx.isFinite() && touchSlopPx >= 0 && maxGapMs > 0 && maxSpanMs > 0 && maxHoldMs > 0) }

    fun reset() { press = null; count = 0; firstUpMs = 0; lastUpMs = 0 }

    fun down(id: Int, x: Float, y: Float, timeMs: Long, eligible: Boolean, pointerCount: Int = 1) {
        if (!eligible || pointerCount != 1 || !x.isFinite() || !y.isFinite()) { reset(); return }
        if (press != null) reset()
        press = Press(id, x, y, timeMs)
    }

    fun move(id: Int, x: Float, y: Float, timeMs: Long, pointerCount: Int = 1) {
        val current = press ?: return
        if (pointerCount != 1 || id != current.id || !within(current, x, y) ||
            timeMs < current.timeMs || timeMs - current.timeMs > maxHoldMs) reset()
    }

    fun up(id: Int, x: Float, y: Float, timeMs: Long, eligible: Boolean, pointerCount: Int = 1): Boolean {
        val current = press
        press = null
        if (current == null || !eligible || pointerCount != 1 || id != current.id ||
            !within(current, x, y) || timeMs < current.timeMs || timeMs - current.timeMs > maxHoldMs) {
            reset(); return false
        }
        if (count == 0 || timeMs < lastUpMs || timeMs - lastUpMs > maxGapMs || timeMs - firstUpMs > maxSpanMs) {
            count = 1; firstUpMs = timeMs
        } else count++
        lastUpMs = timeMs
        if (count < 3) return false
        reset()
        return true
    }

    private fun within(current: Press, x: Float, y: Float): Boolean {
        if (!x.isFinite() || !y.isFinite()) return false
        val dx = x - current.x; val dy = y - current.y
        return dx * dx + dy * dy <= touchSlopPx * touchSlopPx
    }
}
