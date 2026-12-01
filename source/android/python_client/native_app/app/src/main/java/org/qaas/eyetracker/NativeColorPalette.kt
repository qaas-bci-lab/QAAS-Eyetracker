package org.qaas.eyetracker

import android.app.Activity
import android.app.Dialog
import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.drawable.RippleDrawable
import android.os.Bundle
import android.view.Gravity
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.Window
import android.view.accessibility.AccessibilityNodeInfo
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import java.util.Locale

/** Pure colour conversion/state: opening or changing alpha never rounds RGB. */
object PaletteColorSpace {
    data class Hsv(val hue: Double, val saturation: Double, val value: Double)
    data class Basic(val key: String, val label: String, val rgb: Int)
    val basics = listOf(
        Basic("black", "黑色", 0x000000), Basic("white", "白色", 0xffffff), Basic("gray", "灰色", 0x808080),
        Basic("red", "红色", 0xff0000), Basic("orange", "橙色", 0xff8000), Basic("yellow", "黄色", 0xffff00),
        Basic("green", "绿色", 0x00ff00), Basic("cyan", "青色", 0x00ffff), Basic("blue", "蓝色", 0x0000ff),
        Basic("purple", "紫色", 0x8000ff), Basic("pink", "品红", 0xff00ff), Basic("brown", "棕色", 0x804000)
    )
    fun fromArgb(argb: Int): Hsv {
        val r = (argb ushr 16 and 255) / 255.0
        val g = (argb ushr 8 and 255) / 255.0
        val b = (argb and 255) / 255.0
        val top = max(r, max(g, b)); val low = min(r, min(g, b)); val delta = top - low
        var hue = when {
            delta == 0.0 -> 0.0
            top == r -> 60.0 * ((g - b) / delta % 6.0)
            top == g -> 60.0 * ((b - r) / delta + 2.0)
            else -> 60.0 * ((r - g) / delta + 4.0)
        }
        if (hue < 0.0) hue += 360.0
        return Hsv(hue, if (top == 0.0) 0.0 else delta / top, top)
    }
    fun toArgb(hue: Double, saturation: Double, value: Double, alpha: Int = 255): Int {
        require(hue.isFinite() && saturation.isFinite() && value.isFinite())
        val h = ((hue % 360.0 + 360.0) % 360.0) / 60.0
        val s = saturation.coerceIn(0.0, 1.0); val v = value.coerceIn(0.0, 1.0)
        val chroma = v * s; val x = chroma * (1.0 - kotlin.math.abs(h % 2.0 - 1.0)); val m = v - chroma
        val rgb = when (floor(h).toInt()) {
            0 -> doubleArrayOf(chroma, x, 0.0); 1 -> doubleArrayOf(x, chroma, 0.0)
            2 -> doubleArrayOf(0.0, chroma, x); 3 -> doubleArrayOf(0.0, x, chroma)
            4 -> doubleArrayOf(x, 0.0, chroma); else -> doubleArrayOf(chroma, 0.0, x)
        }
        fun channel(index: Int) = ((rgb[index] + m) * 255).roundToInt().coerceIn(0, 255)
        return (alpha.coerceIn(0, 255) shl 24) or (channel(0) shl 16) or (channel(1) shl 8) or channel(2)
    }
    fun format(argb: Int): String = if (argb ushr 24 == 255)
        String.format(Locale.ROOT, "#%06X", argb and 0xffffff)
    else String.format(Locale.ROOT, "#%08X", argb)
}

class PaletteSelection(val originalArgb: Int) {
    var argb: Int = originalArgb; private set
    var hue = 0.0; private set
    var saturation = 0.0; private set
    var value = 0.0; private set
    val alpha get() = argb ushr 24
    init { readRgb(originalArgb) }
    private fun readRgb(color: Int) {
        val hsv = PaletteColorSpace.fromArgb(color)
        if (hsv.saturation > 0.0) hue = hsv.hue
        saturation = hsv.saturation; value = hsv.value
    }
    fun selectArgb(color: Int) { argb = color; readRgb(color) }
    fun selectBasic(rgb: Int) { argb = (alpha shl 24) or (rgb and 0xffffff); readRgb(argb) }
    fun selectSv(saturation: Double, value: Double) {
        require(saturation.isFinite() && value.isFinite())
        this.saturation = saturation.coerceIn(0.0, 1.0); this.value = value.coerceIn(0.0, 1.0)
        argb = PaletteColorSpace.toArgb(hue, this.saturation, this.value, alpha)
    }
    fun selectHue(hue: Double) {
        require(hue.isFinite()); this.hue = hue.coerceIn(0.0, 360.0)
        argb = PaletteColorSpace.toArgb(this.hue, saturation, value, alpha)
    }
    fun selectAlpha(alpha: Int) { argb = (alpha.coerceIn(0, 255) shl 24) or (argb and 0xffffff) }
}

/** Colour is local until Apply; cancellation does not invoke the callback. */
class NativeColorPalette(private val activity: Activity, initialArgb: Int,
                         private val key: String, private val onApply: (Int) -> Unit) {
    private val selection = PaletteSelection(initialArgb)
    private val prefix = "scheme.$key"
    private val presets = mutableListOf<Pair<PaletteColorSpace.Basic, PaletteSwatchView>>()
    private fun dp(value: Int) = NativeStyle.dp(activity, value)

    fun show() {
        val dialog = Dialog(activity).apply { requestWindowFeature(Window.FEATURE_NO_TITLE) }
        val card = NativeStyle.column(activity, 24).apply { background = NativeStyle.shape(activity, radius = 22) }
        val header = NativeStyle.row(activity)
        header.addView(NativeStyle.text(activity, "调色板", 22f, true), LinearLayout.LayoutParams(0, dp(48), 1f))
        header.addView(NativeStyle.closeButton(activity) { dialog.dismiss() }.apply { contentDescription = "$prefix.close" }, LinearLayout.LayoutParams(dp(48), dp(48)))
        card.addView(header); card.addView(NativeStyle.gap(activity, size = 16))
        val body = NativeStyle.column(activity)
        val scroll = ScrollView(activity).apply { contentDescription = "$prefix.controls"; addView(body) }
        card.addView(scroll, LinearLayout.LayoutParams(-1, 0, 1f))
        val original = PaletteSwatchView(activity).apply { colorValue = selection.originalArgb; contentDescription = "$prefix.original" }
        val current = PaletteSwatchView(activity).apply { colorValue = selection.argb; contentDescription = "$prefix.preview" }
        val alphaValue = NativeStyle.text(activity, "", 15f).apply { gravity = Gravity.END }
        lateinit var sv: SvArea
        lateinit var hue: ColourStrip
        lateinit var alpha: ColourStrip
        fun sync() {
            current.colorValue = selection.argb
            alphaValue.text = "${(selection.alpha * 100.0 / 255).roundToInt()}%"
            for ((basic, view) in presets) { view.isSelected = selection.argb and 0xffffff == basic.rgb; view.invalidate() }
            sv.invalidate(); hue.invalidate(); alpha.invalidate()
        }
        sv = SvArea(activity, selection) { sync() }.apply { contentDescription = "$prefix.sv" }
        hue = ColourStrip(activity, selection, true) { sync() }.apply { contentDescription = "$prefix.hue" }
        alpha = ColourStrip(activity, selection, false) { sync() }.apply { contentDescription = "$prefix.alpha" }
        changed = { sync() }

        val availableDp = activity.resources.configuration.screenWidthDp - 2 * NativeStyle.screenGutter(activity)
        val wide = availableDp >= 680
        if (wide) {
            val top = NativeStyle.row(activity)
            top.addView(sv, LinearLayout.LayoutParams(0, dp(260), 1f))
            top.addView(NativeStyle.gap(activity, vertical = false, size = 24))
            top.addView(basicGrid(3), LinearLayout.LayoutParams(dp(224), -2))
            body.addView(top)
        } else {
            body.addView(sv, LinearLayout.LayoutParams(-1, dp(200)))
            body.addView(NativeStyle.gap(activity, size = 12))
            body.addView(basicGrid(if (availableDp - 48 >= 328) 6 else 4))
        }
        body.addView(NativeStyle.gap(activity, size = 16))
        body.addView(NativeStyle.text(activity, "色相", 15f), LinearLayout.LayoutParams(-1, dp(28)))
        body.addView(hue, LinearLayout.LayoutParams(-1, dp(48)))
        body.addView(NativeStyle.gap(activity, size = 8))
        val opacityLabel = NativeStyle.row(activity)
        opacityLabel.addView(NativeStyle.text(activity, "透明度", 15f), LinearLayout.LayoutParams(0, dp(28), 1f))
        opacityLabel.addView(alphaValue, LinearLayout.LayoutParams(dp(64), dp(28))); body.addView(opacityLabel)
        body.addView(alpha, LinearLayout.LayoutParams(-1, dp(48)))
        body.addView(NativeStyle.gap(activity, size = 16))
        val samples = NativeStyle.row(activity)
        fun sample(label: String, swatch: View) = NativeStyle.column(activity).apply {
            addView(NativeStyle.text(activity, label, 14f), LinearLayout.LayoutParams(-1, dp(28)))
            addView(swatch, LinearLayout.LayoutParams(-1, dp(48)))
        }
        samples.addView(sample("原色", original), LinearLayout.LayoutParams(0, -2, 1f))
        samples.addView(NativeStyle.gap(activity, vertical = false, size = 16))
        samples.addView(sample("当前颜色", current), LinearLayout.LayoutParams(0, -2, 1f)); body.addView(samples)
        original.setOnClickListener { selection.selectArgb(selection.originalArgb); sync() }
        val footer = NativeStyle.row(activity).apply { gravity = Gravity.END; setPadding(0, dp(20), 0, 0) }
        footer.addView(NativeStyle.button(activity, "取消").apply { contentDescription = "$prefix.cancel"; setOnClickListener { dialog.dismiss() } }, LinearLayout.LayoutParams(dp(112), dp(48)))
        footer.addView(NativeStyle.gap(activity, vertical = false, size = 12))
        footer.addView(NativeStyle.button(activity, "应用", true).apply {
            contentDescription = "$prefix.apply"; setOnClickListener { onApply(selection.argb); dialog.dismiss() }
        }, LinearLayout.LayoutParams(dp(112), dp(48)))
        card.addView(footer); dialog.setContentView(card); dialog.setCanceledOnTouchOutside(false)
        dialog.window?.setBackgroundDrawableResource(android.R.color.transparent)
        sync(); dialog.show()
        dialog.window?.setLayout(min(activity.resources.displayMetrics.widthPixels - dp(2 * NativeStyle.screenGutter(activity)), dp(760)),
            min(activity.resources.displayMetrics.heightPixels - dp(64), dp(760)))
    }

    private fun basicGrid(columns: Int): LinearLayout {
        val grid = NativeStyle.column(activity)
        grid.addView(NativeStyle.text(activity, "基础颜色", 16f, true), LinearLayout.LayoutParams(-1, dp(32)))
        for (group in PaletteColorSpace.basics.chunked(columns)) {
            val row = NativeStyle.row(activity)
            for ((index, basic) in group.withIndex()) {
                if (index > 0) row.addView(NativeStyle.gap(activity, vertical = false, size = 8))
                val tile = PaletteSwatchView(activity, true).apply {
                    colorValue = 0xff000000.toInt() or basic.rgb
                    contentDescription = "$prefix.preset.${basic.key}"; tooltipText = basic.label
                    setOnClickListener {
                        selection.selectBasic(basic.rgb)
                        // The single source of truth notifies every visible control.
                        changed?.invoke()
                    }
                }
                presets.add(basic to tile); row.addView(tile, LinearLayout.LayoutParams(0, dp(48), 1f))
            }
            grid.addView(row); grid.addView(NativeStyle.gap(activity, size = 8))
        }
        return grid
    }
    private var changed: (() -> Unit)? = null

    private class SvArea(context: Context, private val selection: PaletteSelection, private val changed: () -> Unit) : View(context) {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val path = Path()
        private fun dp(value: Int) = NativeStyle.dp(context, value).toFloat()
        private fun area() = RectF(dp(12), dp(12), width - dp(12), height - dp(12))
        init { isClickable = true; isFocusable = true }
        override fun onDraw(canvas: Canvas) {
            val rect = area(); if (rect.width() <= 0 || rect.height() <= 0) return
            path.reset(); path.addRoundRect(rect, dp(10), dp(10), Path.Direction.CW)
            canvas.save(); canvas.clipPath(path)
            paint.style = Paint.Style.FILL
            paint.shader = LinearGradient(rect.left, rect.top, rect.right, rect.top,
                Color.WHITE, PaletteColorSpace.toArgb(selection.hue, 1.0, 1.0), Shader.TileMode.CLAMP)
            canvas.drawRect(rect, paint)
            paint.shader = LinearGradient(rect.left, rect.top, rect.left, rect.bottom, Color.TRANSPARENT, Color.BLACK, Shader.TileMode.CLAMP)
            canvas.drawRect(rect, paint); paint.shader = null; canvas.restore()
            paint.style = Paint.Style.STROKE; paint.strokeWidth = dp(1); paint.color = NativeStyle.border
            canvas.drawRoundRect(rect, dp(10), dp(10), paint)
            drawThumb(canvas, paint, rect.left + rect.width() * selection.saturation.toFloat(), rect.bottom - rect.height() * selection.value.toFloat(), dp(8), dp(2))
        }
        override fun onTouchEvent(event: MotionEvent): Boolean {
            if (event.pointerCount != 1 || event.actionMasked == MotionEvent.ACTION_CANCEL) { parent?.requestDisallowInterceptTouchEvent(false); return true }
            if (event.actionMasked in listOf(MotionEvent.ACTION_DOWN, MotionEvent.ACTION_MOVE, MotionEvent.ACTION_UP)) {
                parent?.requestDisallowInterceptTouchEvent(event.actionMasked != MotionEvent.ACTION_UP)
                val rect = area()
                if (rect.width() > 0 && rect.height() > 0) {
                    selection.selectSv(((event.x - rect.left) / rect.width()).toDouble(), ((rect.bottom - event.y) / rect.height()).toDouble()); changed()
                }
                if (event.actionMasked == MotionEvent.ACTION_UP) performClick()
                return true
            }
            return super.onTouchEvent(event)
        }
        override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
            when (keyCode) {
                KeyEvent.KEYCODE_DPAD_LEFT -> selection.selectSv(selection.saturation - .01, selection.value)
                KeyEvent.KEYCODE_DPAD_RIGHT -> selection.selectSv(selection.saturation + .01, selection.value)
                KeyEvent.KEYCODE_DPAD_UP -> selection.selectSv(selection.saturation, selection.value + .01)
                KeyEvent.KEYCODE_DPAD_DOWN -> selection.selectSv(selection.saturation, selection.value - .01)
                else -> return super.onKeyDown(keyCode, event)
            }
            changed(); return true
        }
        override fun performClick(): Boolean { super.performClick(); return true }
    }

    private class ColourStrip(context: Context, private val selection: PaletteSelection, private val hue: Boolean,
                              private val changed: () -> Unit) : View(context) {
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        private val path = Path()
        private fun dp(value: Int) = NativeStyle.dp(context, value).toFloat()
        private fun area() = RectF(dp(12), dp(12), width - dp(12), height - dp(12))
        private val maximum get() = if (hue) 360.0 else 255.0
        init { isClickable = true; isFocusable = true; minimumHeight = NativeStyle.dp(context, 48) }
        private fun select(value: Double) { if (hue) selection.selectHue(value) else selection.selectAlpha(value.roundToInt()); changed() }
        override fun onDraw(canvas: Canvas) {
            val rect = area(); if (rect.width() <= 0) return
            path.reset(); path.addRoundRect(rect, dp(8), dp(8), Path.Direction.CW)
            canvas.save(); canvas.clipPath(path); paint.style = Paint.Style.FILL
            if (hue) paint.shader = LinearGradient(rect.left, rect.top, rect.right, rect.top,
                intArrayOf(Color.RED, Color.YELLOW, Color.GREEN, Color.CYAN, Color.BLUE, Color.MAGENTA, Color.RED), null, Shader.TileMode.CLAMP)
            else {
                drawChecker(canvas, paint, rect, dp(8))
                paint.shader = LinearGradient(rect.left, rect.top, rect.right, rect.top,
                    selection.argb and 0xffffff, selection.argb or 0xff000000.toInt(), Shader.TileMode.CLAMP)
            }
            canvas.drawRect(rect, paint); paint.shader = null; canvas.restore()
            paint.style = Paint.Style.STROKE; paint.color = NativeStyle.border; paint.strokeWidth = dp(1)
            canvas.drawRoundRect(rect, dp(8), dp(8), paint)
            val value = if (hue) selection.hue else selection.alpha.toDouble()
            drawThumb(canvas, paint, rect.left + (value / maximum).toFloat() * rect.width(), rect.centerY(), dp(8), dp(2))
        }
        override fun onTouchEvent(event: MotionEvent): Boolean {
            if (event.pointerCount != 1 || event.actionMasked == MotionEvent.ACTION_CANCEL) { parent?.requestDisallowInterceptTouchEvent(false); return true }
            if (event.actionMasked in listOf(MotionEvent.ACTION_DOWN, MotionEvent.ACTION_MOVE, MotionEvent.ACTION_UP)) {
                parent?.requestDisallowInterceptTouchEvent(event.actionMasked != MotionEvent.ACTION_UP)
                val rect = area(); if (rect.width() > 0) select(((event.x - rect.left) / rect.width()).coerceIn(0f, 1f) * maximum)
                if (event.actionMasked == MotionEvent.ACTION_UP) performClick()
                return true
            }
            return super.onTouchEvent(event)
        }
        override fun onKeyDown(keyCode: Int, event: KeyEvent): Boolean {
            val value = if (hue) selection.hue else selection.alpha.toDouble()
            when (keyCode) {
                KeyEvent.KEYCODE_DPAD_LEFT, KeyEvent.KEYCODE_DPAD_DOWN -> select(value - 1)
                KeyEvent.KEYCODE_DPAD_RIGHT, KeyEvent.KEYCODE_DPAD_UP -> select(value + 1)
                else -> return super.onKeyDown(keyCode, event)
            }
            return true
        }
        override fun onInitializeAccessibilityNodeInfo(info: AccessibilityNodeInfo) {
            super.onInitializeAccessibilityNodeInfo(info); info.className = SeekBarClass
            info.rangeInfo = AccessibilityNodeInfo.RangeInfo.obtain(AccessibilityNodeInfo.RangeInfo.RANGE_TYPE_FLOAT, 0f, maximum.toFloat(), (if (hue) selection.hue else selection.alpha.toDouble()).toFloat())
            info.addAction(AccessibilityNodeInfo.AccessibilityAction.ACTION_SET_PROGRESS)
        }
        override fun performAccessibilityAction(action: Int, arguments: Bundle?): Boolean {
            if (action == android.R.id.accessibilityActionSetProgress && arguments != null) {
                val value = arguments.getFloat(AccessibilityNodeInfo.ACTION_ARGUMENT_PROGRESS_VALUE).toDouble()
                if (value.isFinite()) { select(value.coerceIn(0.0, maximum)); return true }
            }
            return super.performAccessibilityAction(action, arguments)
        }
        override fun performClick(): Boolean { super.performClick(); return true }
        companion object { private const val SeekBarClass = "android.widget.SeekBar" }
    }

    companion object {
        private fun drawThumb(canvas: Canvas, paint: Paint, x: Float, y: Float, radius: Float, stroke: Float) {
            paint.shader = null; paint.style = Paint.Style.STROKE; paint.strokeWidth = stroke * 2
            paint.color = 0xcc172d48.toInt(); canvas.drawCircle(x, y, radius, paint)
            paint.strokeWidth = stroke; paint.color = Color.WHITE; canvas.drawCircle(x, y, radius, paint)
        }
        internal fun drawChecker(canvas: Canvas, paint: Paint, rect: RectF, tile: Float) {
            paint.shader = null; paint.style = Paint.Style.FILL; paint.color = Color.WHITE; canvas.drawRect(rect, paint)
            paint.color = 0xffdce3ec.toInt()
            var row = 0; var y = rect.top
            while (y < rect.bottom) {
                var column = 0; var x = rect.left
                while (x < rect.right) { if ((row + column) % 2 == 0) canvas.drawRect(x, y, min(x + tile, rect.right), min(y + tile, rect.bottom), paint); x += tile; column++ }
                y += tile; row++
            }
        }
    }
}

/** Shared large swatch; checkerboard preserves alpha and white retains a border. */
class PaletteSwatchView(context: Context, private val selectionMark: Boolean = false) : View(context) {
    var colorValue: Int = Color.BLACK; set(value) { field = value; invalidate() }
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val path = Path()
    private fun dp(value: Int) = NativeStyle.dp(context, value).toFloat()
    init {
        minimumWidth = NativeStyle.dp(context, 48); minimumHeight = NativeStyle.dp(context, 48)
        isFocusable = true
        foreground = RippleDrawable(ColorStateList.valueOf(0x331d62cf), null, NativeStyle.shape(context, Color.WHITE, 10))
    }
    override fun onDraw(canvas: Canvas) {
        val inset = if (selectionMark) dp(5) else dp(1)
        val rect = RectF(inset, inset, width - inset, height - inset)
        path.reset(); path.addRoundRect(rect, dp(8), dp(8), Path.Direction.CW)
        canvas.save(); canvas.clipPath(path); NativeColorPalette.drawChecker(canvas, paint, rect, dp(8))
        paint.color = colorValue; canvas.drawRect(rect, paint); canvas.restore()
        paint.style = Paint.Style.STROKE; paint.color = NativeStyle.border; paint.strokeWidth = dp(1)
        canvas.drawRoundRect(rect, dp(8), dp(8), paint)
        if (selectionMark && isSelected) {
            paint.color = NativeStyle.blue; paint.strokeWidth = dp(3)
            canvas.drawRoundRect(RectF(dp(2), dp(2), width - dp(2), height - dp(2)), dp(11), dp(11), paint)
            paint.color = if ((colorValue ushr 16 and 255) * .299 + (colorValue ushr 8 and 255) * .587 + (colorValue and 255) * .114 > 150) NativeStyle.ink else Color.WHITE
            paint.strokeCap = Paint.Cap.ROUND; paint.strokeWidth = dp(3)
            val x = width / 2f; val y = height / 2f
            canvas.drawLine(x - dp(7), y, x - dp(2), y + dp(5), paint); canvas.drawLine(x - dp(2), y + dp(5), x + dp(8), y - dp(6), paint)
        }
        paint.style = Paint.Style.FILL
    }
    override fun onInitializeAccessibilityNodeInfo(info: AccessibilityNodeInfo) {
        super.onInitializeAccessibilityNodeInfo(info)
        info.className = if (isClickable) Button::class.java.name else "android.widget.ImageView"
    }
}
