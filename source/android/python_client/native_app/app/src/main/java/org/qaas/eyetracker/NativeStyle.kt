package org.qaas.eyetracker

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Color
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Typeface
import android.graphics.drawable.Drawable
import android.graphics.drawable.GradientDrawable
import android.graphics.drawable.RippleDrawable
import android.view.Gravity
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.ImageButton
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView

/** Shared native surfaces: touch feedback never changes the control's bounds. */
object NativeStyle {
    val background = Color.rgb(238, 245, 255)
    val surface = Color.WHITE
    val ink = Color.rgb(23, 45, 72)
    val muted = Color.rgb(78, 100, 127)
    val border = Color.rgb(112, 141, 179)
    val blue = Color.rgb(29, 98, 207)
    val lightBlue = Color.rgb(227, 239, 255)
    val danger = Color.rgb(174, 41, 55)
    val dangerSurface = Color.rgb(255, 239, 242)
    fun screenGutter(context:Context) = when {
        context.resources.configuration.screenWidthDp >= 1000 -> 48
        context.resources.configuration.screenWidthDp >= 600 -> 32
        else -> 24
    }
    fun dp(context: Context, number: Int) = (number * context.resources.displayMetrics.density + .5f).toInt()
    fun shape(context: Context, fill: Int = surface, radius: Int = 16) = GradientDrawable().apply {
        setColor(fill); cornerRadius = dp(context, radius).toFloat()
        setStroke(dp(context, 1), border)
    }
    fun text(context: Context, value: String, size: Float = 16f, bold: Boolean = false) = TextView(context).apply {
        text = value; textSize = size; setTextColor(ink); gravity = Gravity.CENTER_VERTICAL
        if (bold) typeface = Typeface.create("sans-serif", Typeface.BOLD)
    }
    fun button(context: Context, caption: String, primary: Boolean = false) = Button(context).apply {
        text = caption; textSize = 16f; isAllCaps = false; gravity = Gravity.CENTER
        minHeight = dp(context, 48); minimumHeight = dp(context, 48)
        setPadding(dp(context, 16), dp(context, 6), dp(context, 16), dp(context, 6))
        setTextColor(ColorStateList(arrayOf(intArrayOf(-android.R.attr.state_enabled), intArrayOf()),
            intArrayOf(Color.rgb(131, 147, 167), if (primary) Color.WHITE else ink)))
        background = RippleDrawable(ColorStateList.valueOf(Color.argb(38, 29, 98, 207)),
            shape(context, if (primary) blue else surface, 24), null)
        stateListAnimator = null
    }
    /** Give choices and destructive confirmations a persistent, touchable surface. */
    fun styleActionButton(button: Button, destructive: Boolean = false, filled: Boolean = false) {
        val context = button.context
        val accent = if (destructive) danger else blue
        val fill = if (filled) accent else if (destructive) dangerSurface else lightBlue
        button.apply {
            isAllCaps = false; gravity = Gravity.CENTER; textSize = 16f
            minHeight = dp(context, 48); minimumHeight = dp(context, 48)
            setPadding(dp(context, 16), dp(context, 10), dp(context, 16), dp(context, 10))
            setTextColor(ColorStateList(arrayOf(intArrayOf(-android.R.attr.state_enabled), intArrayOf()),
                intArrayOf(muted, if (filled) Color.WHITE else if (destructive) danger else ink)))
            backgroundTintList = null
            background = RippleDrawable(ColorStateList.valueOf(Color.argb(38, Color.red(accent), Color.green(accent), Color.blue(accent))),
                shape(context, fill, 12).apply { setStroke(dp(context, 1), accent) }, null)
            stateListAnimator = null
            alpha = if (isEnabled) 1f else .5f
        }
    }
    fun input(context: Context, value: String) = EditText(context).apply {
        setText(value); textSize = 16f; setTextColor(ink); setHintTextColor(muted)
        setSingleLine(true); minHeight = dp(context, 48)
        setPadding(dp(context, 12), dp(context, 8), dp(context, 12), dp(context, 8))
        background = shape(context, Color.rgb(247, 250, 255), 10)
    }
    fun closeButton(context: Context, close: () -> Unit) = ImageButton(context).apply {
        contentDescription = "dialog.close"
        background = RippleDrawable(ColorStateList.valueOf(Color.argb(38,29,98,207)), shape(context, lightBlue, 24), null)
        setPadding(0,0,0,0); scaleType=ImageView.ScaleType.CENTER
        setImageDrawable(object:Drawable(){
            private val pen=Paint(Paint.ANTI_ALIAS_FLAG).apply{color=ink;strokeWidth=dp(context,2).toFloat();strokeCap=Paint.Cap.ROUND}
            override fun draw(canvas:Canvas){val x=bounds.exactCenterX();val y=bounds.exactCenterY();val r=dp(context,6).toFloat();canvas.drawLine(x-r,y-r,x+r,y+r,pen);canvas.drawLine(x-r,y+r,x+r,y-r,pen)}
            override fun setAlpha(alpha:Int){pen.alpha=alpha}
            override fun setColorFilter(filter:android.graphics.ColorFilter?){pen.colorFilter=filter}
            @Deprecated("Drawable API") override fun getOpacity()=android.graphics.PixelFormat.TRANSLUCENT
            override fun getIntrinsicWidth()=dp(context,24)
            override fun getIntrinsicHeight()=dp(context,24)
        })
        setOnClickListener{close()}
    }
    fun column(context: Context, padding: Int = 0) = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(context, padding), dp(context, padding), dp(context, padding), dp(context, padding))
    }
    fun row(context: Context) = LinearLayout(context).apply {
        orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
    }
    fun gap(context: Context, vertical: Boolean = true, size: Int = 12) = View(context).apply {
        layoutParams = LinearLayout.LayoutParams(if (vertical) 1 else dp(context, size), if (vertical) dp(context, size) else 1)
        importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
    }
}
