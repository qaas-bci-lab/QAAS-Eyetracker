package org.qaas.eyetracker

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.text.Editable
import android.text.InputType
import android.text.TextWatcher
import android.view.Gravity
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.SeekBar
import java.math.BigDecimal
import kotlin.math.ceil
import kotlin.math.roundToInt

/** Size values are physical screen pixels. Density only sizes the surrounding controls. */
object MarkerSizePolicy {
    data class FoldedSizes(val target: Double, val fixation: Double)
    data class Preview(val x: Float, val y: Float, val diameter: Float, val stroke: Float)

    fun stroke(size: Float, fixation: Boolean): Float =
        (size * if (fixation) 5.5f / 40f else 6f / 44f).coerceIn(.5f, 40f)

    fun parse(text: String): Float? = text.trim().toDoubleOrNull()?.let {
        val pixels = it.toFloat()
        pixels.takeIf { value -> it.isFinite() && value.isFinite() && value > 0f }
    }

    fun format(size: Double): String = if (size.isFinite()) {
        val asFloat = size.toFloat()
        val decimal = if (asFloat.isFinite() && asFloat.toDouble() == size) BigDecimal(asFloat.toString()) else BigDecimal.valueOf(size)
        decimal.stripTrailingZeros().toPlainString()
    } else size.toString()

    /** Run on an editor-owned clone only. This matches NativeMarkerLayout's Float multiply. */
    fun foldDisplayScale(scheme: CaptureScheme): FoldedSizes {
        val scale = scheme.displayScale.toFloat()
        val target = (scheme.targetSizePx * scale).toDouble()
        val fixation = (scheme.fixationSizePx * scale).toDouble()
        // Keep the draft serializable even if an old scale overflows Float. Its input
        // retains the invalid value so the user can correct it before saving.
        parse(target.toString())?.let { scheme.targetSizePx = it }
        parse(fixation.toString())?.let { scheme.fixationSizePx = it }
        scheme.displayScale = 1.0
        scheme.targetStrokePx = stroke(scheme.targetSizePx, false)
        scheme.fixationStrokePx = stroke(scheme.fixationSizePx, true)
        return FoldedSizes(target, fixation)
    }

    fun preview(size: Float, fixation: Boolean, width: Int, height: Int) =
        Preview(width / 2f, height / 2f, size, stroke(size, fixation))
}

/** A compact 1:1 preview, a wide slider, and an editable pixel value. */
class NativeMarkerSizeControl(
    context: Context,
    key: String,
    initialSize: Double,
    private val fixation: Boolean,
    shape: String,
    color: Int,
    backgroundColor: Int
) : LinearLayout(context) {
    val numberInput: EditText = NativeStyle.input(context, MarkerSizePolicy.format(initialSize))
    private val slider = SeekBar(context)
    private val preview = PixelPreview(context, fixation)
    private var sliderUpper = 256.0
    private var synchronizing = false
    private fun dp(value: Int) = NativeStyle.dp(context, value)

    init {
        orientation = HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        contentDescription = "scheme.$key.control"
        preview.contentDescription = "scheme.$key.preview"
        preview.shape = shape; preview.markerColor = color; preview.matte = backgroundColor
        preview.size = MarkerSizePolicy.parse(numberInput.text.toString()) ?: 0f
        addView(preview, LayoutParams(dp(112), dp(96)))
        addView(NativeStyle.gap(context, vertical = false, size = 16))

        slider.apply {
            contentDescription = "scheme.$key.slider"
            minimumHeight = dp(48)
            progressTintList = ColorStateList.valueOf(NativeStyle.blue)
            thumbTintList = ColorStateList.valueOf(NativeStyle.blue)
        }
        addView(slider, LayoutParams(0, dp(48), 1f))
        addView(NativeStyle.gap(context, vertical = false, size = 12))
        val value = NativeStyle.row(context)
        numberInput.apply {
            contentDescription = "scheme.$key"
            inputType = InputType.TYPE_CLASS_NUMBER or InputType.TYPE_NUMBER_FLAG_DECIMAL
            gravity = Gravity.CENTER
            setSelectAllOnFocus(true)
        }
        value.addView(numberInput, LayoutParams(0, dp(48), 1f))
        value.addView(NativeStyle.text(context, "px").apply { gravity = Gravity.CENTER }, LayoutParams(dp(32), dp(48)))
        addView(value, LayoutParams(dp(144), dp(48)))

        numberInput.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, start: Int, count: Int, after: Int) {}
            override fun afterTextChanged(s: Editable?) {}
            override fun onTextChanged(s: CharSequence?, start: Int, before: Int, count: Int) {
                numberInput.error = null
                if (!synchronizing) syncFromInput()
            }
        })
        slider.setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
            override fun onStartTrackingTouch(seekBar: SeekBar?) { parent?.requestDisallowInterceptTouchEvent(true) }
            override fun onStopTrackingTouch(seekBar: SeekBar?) { parent?.requestDisallowInterceptTouchEvent(false) }
            override fun onProgressChanged(seekBar: SeekBar?, progress: Int, fromUser: Boolean) {
                if (!fromUser || synchronizing) return
                val size = 1.0 + (sliderUpper - 1.0) * progress / slider.max.coerceAtLeast(1)
                numberInput.setText(MarkerSizePolicy.format(size.toFloat().toDouble()))
            }
        })
        syncFromInput()
    }

    fun readSize(): Float? = MarkerSizePolicy.parse(numberInput.text.toString())

    fun setMarkerStyle(shape: String? = null, color: Int? = null, backgroundColor: Int? = null) {
        shape?.let { preview.shape = it }
        color?.let { preview.markerColor = it }
        backgroundColor?.let { preview.matte = it }
        preview.invalidate()
    }

    private fun syncFromInput() {
        val size = readSize() ?: return // Keep invalid/unfinished text untouched until Save.
        preview.size = size
        preview.invalidate()
        sliderUpper = maxOf(sliderUpper, ceil(size.toDouble()))
        synchronizing = true
        slider.max = if (sliderUpper <= 10001.0) (sliderUpper - 1).toInt() else 10000
        slider.progress = (((size.toDouble() - 1.0) / (sliderUpper - 1.0)) * slider.max)
            .roundToInt().coerceIn(0, slider.max)
        synchronizing = false
    }

    private class PixelPreview(context: Context, private val fixation: Boolean) : View(context) {
        var shape = "cross"
        var markerColor = Color.WHITE
        var matte = Color.BLACK
        var size = 0f
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
        init { importantForAccessibility = IMPORTANT_FOR_ACCESSIBILITY_YES }
        override fun onDraw(canvas: Canvas) {
            // Canvas coordinates already are physical pixels. Oversized markers clip
            // here; they are never reduced to fit this preview's dp-sized bounds.
            canvas.clipRect(0, 0, width, height)
            canvas.drawColor(Color.WHITE)
            canvas.drawColor(matte)
            if (size <= 0f || !size.isFinite()) return
            val pixels = MarkerSizePolicy.preview(size, fixation, width, height)
            paint.color = markerColor
            paint.style = Paint.Style.FILL
            paint.strokeCap = Paint.Cap.BUTT
            paint.strokeWidth = pixels.stroke
            when (shape) {
                "dot" -> canvas.drawCircle(pixels.x, pixels.y, pixels.diameter / 2, paint)
                "countdown" -> {
                    paint.color = CountdownContrast.textColor(matte)
                    paint.textAlign = Paint.Align.CENTER; paint.textSize = pixels.diameter
                    canvas.drawText("3", pixels.x, pixels.y - (paint.ascent() + paint.descent()) / 2, paint)
                }
                else -> {
                    val radius = pixels.diameter / 2
                    canvas.drawLine(pixels.x - radius, pixels.y, pixels.x + radius, pixels.y, paint)
                    canvas.drawLine(pixels.x, pixels.y - radius, pixels.x, pixels.y + radius, paint)
                }
            }
        }
    }
}
