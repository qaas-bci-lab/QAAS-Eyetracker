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
import android.widget.ScrollView
import android.widget.Spinner
import android.widget.ArrayAdapter
import android.view.ViewGroup
import android.graphics.drawable.LayerDrawable

/** Shared native surfaces: touch feedback never changes the control's bounds. */
object NativeStyle {
    val background = Color.rgb(242, 246, 252)
    val surface = Color.WHITE
    val ink = Color.rgb(20, 45, 78)
    val muted = Color.rgb(104, 131, 165)
    val border = Color.rgb(205, 221, 245)
    val blue = Color.rgb(40, 103, 238)
    val lightBlue = Color.rgb(237, 244, 255)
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
    fun text(context: Context, value: String, size: Float = 14f, bold: Boolean = false) = TextView(context).apply {
        text = value; textSize = size; setTextColor(ink); gravity = Gravity.CENTER_VERTICAL
        if (bold) typeface = Typeface.create("sans-serif", Typeface.BOLD)
    }
    fun button(context: Context, caption: String, primary: Boolean = false) = Button(context).apply {
        text = caption; textSize = 14f; isAllCaps = false; gravity = Gravity.CENTER;setSingleLine(true)
        minHeight = dp(context, 48); minimumHeight = dp(context, 48)
        setPadding(dp(context, 10), dp(context, 4), dp(context, 10), dp(context, 4))
        setTextColor(ColorStateList(arrayOf(intArrayOf(-android.R.attr.state_enabled), intArrayOf()),
            intArrayOf(Color.rgb(131, 147, 167), if (primary) Color.WHITE else ink)))
        background = RippleDrawable(ColorStateList.valueOf(Color.argb(30, 40, 103, 238)),
            buttonSurface(context, if(primary)"primary" else "outline"), null)
        typeface=Typeface.create("sans-serif-medium",Typeface.NORMAL)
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
                shape(context, fill, 8).apply { setStroke(dp(context, 1), if(destructive)Color.rgb(255,205,205) else border) }, null)
            stateListAnimator = null
            alpha = if (isEnabled) 1f else .5f
        }
    }
    fun input(context: Context, value: String) = EditText(context).apply {
        setText(value); textSize = 15f; setTextColor(ink); setHintTextColor(muted)
        setSingleLine(true); minHeight = dp(context, 48)
        setPadding(dp(context, 12), dp(context, 8), dp(context, 12), dp(context, 8))
        background = shape(context, Color.rgb(248, 251, 255), 8)
    }
    fun spinner(context:Context,values:List<String>,position:Int=0)=Spinner(context).apply{
        minimumHeight=dp(context,44)
        adapter=object:ArrayAdapter<String>(context,android.R.layout.simple_spinner_dropdown_item,values){
            override fun getView(position:Int,convertView:View?,parent:ViewGroup):View =
                (super.getView(position,convertView,parent) as TextView).apply{
                    textSize=15f;setTextColor(ink);gravity=Gravity.CENTER_VERTICAL
                    setSingleLine(true);ellipsize=android.text.TextUtils.TruncateAt.END
                    setPadding(dp(context,12),0,dp(context,8),0)
                }
            override fun getDropDownView(position:Int,convertView:View?,parent:ViewGroup):View =
                (super.getDropDownView(position,convertView,parent) as TextView).apply{
                    textSize=15f;setTextColor(ink);minHeight=dp(context,48)
                    setPadding(dp(context,16),dp(context,8),dp(context,16),dp(context,8))
                }
        }
        background=LayerDrawable(arrayOf(shape(context,Color.rgb(248,251,255),8),NativeLineIcon("down",muted))).apply{
            setLayerSize(1,dp(context,14),dp(context,14));setLayerGravity(1,Gravity.END or Gravity.CENTER_VERTICAL)
            setLayerInsetRelative(1,0,0,dp(context,12),0)
        }
        setPadding(0,0,dp(context,32),0)
        setSelection(position.coerceIn(0,(values.size-1).coerceAtLeast(0)),false)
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
    private fun buttonSurface(context:Context,tone:String):GradientDrawable = if(tone=="primary")
        GradientDrawable(GradientDrawable.Orientation.LEFT_RIGHT,intArrayOf(Color.rgb(49,117,250),Color.rgb(31,89,215))).apply{
            cornerRadius=dp(context,8).toFloat();setStroke(dp(context,1),blue)
        } else shape(context,when(tone){"soft"->lightBlue;"danger"->Color.rgb(255,242,241);else->surface},8).apply{
            if(tone=="danger")setStroke(dp(context,1),Color.rgb(255,205,201))
        }
    fun decorateButton(button:Button,iconName:String,tone:String="outline") {
        val color=when(tone){"primary"->Color.WHITE;"danger"->danger;"soft"->blue;else->ink}
        button.apply{
            textSize=14f;typeface=Typeface.create("sans-serif-medium",Typeface.NORMAL)
            backgroundTintList=null
            background=RippleDrawable(ColorStateList.valueOf(Color.argb(24,40,103,238)),buttonSurface(context,tone),null)
            setTextColor(ColorStateList(arrayOf(intArrayOf(-android.R.attr.state_enabled),intArrayOf()),intArrayOf(muted,color)))
            if(iconName.isNotBlank()){
                val caption=text.toString().trim();val styled=android.text.SpannableString("  $caption")
                val drawable=NativeLineIcon(iconName,if(tone=="outline")blue else color).apply{setBounds(0,0,dp(context,14),dp(context,14))}
                styled.setSpan(android.text.style.ImageSpan(drawable),0,1,android.text.Spanned.SPAN_EXCLUSIVE_EXCLUSIVE);text=styled
            }
            elevation=if(tone=="primary")dp(context,2).toFloat() else 0f
            alpha=if(isEnabled)1f else .45f
        }
    }
    fun icon(context:Context,name:String,size:Int=18,tint:Int=blue)=ImageView(context).apply{
        setImageDrawable(NativeLineIcon(name,tint));scaleType=ImageView.ScaleType.FIT_CENTER
        minimumWidth=dp(context,size);minimumHeight=dp(context,size)
        importantForAccessibility=View.IMPORTANT_FOR_ACCESSIBILITY_NO
    }
    fun badge(context:Context,value:String,positive:Boolean=false)=text(context,value,11f,true).apply{
        setTextColor(if(positive)Color.rgb(12,119,90) else blue)
        background=shape(context,if(positive)Color.rgb(229,247,239) else lightBlue,6).apply{setStroke(0,0)}
        setPadding(dp(context,8),dp(context,4),dp(context,8),dp(context,4));gravity=Gravity.CENTER
    }
    /** Reserve a separate gutter so the scrollbar never covers fields or actions. */
    fun scroll(context: Context, content: View, fillViewport: Boolean = false) = ScrollView(context).apply {
        isFillViewport = fillViewport
        scrollBarStyle = View.SCROLLBARS_OUTSIDE_INSET
        scrollBarSize = dp(context, 4)
        setPaddingRelative(0, 0, dp(context, 12), dp(context, 4))
        addView(content, android.view.ViewGroup.LayoutParams(-1, -2))
    }
    fun divider(context: Context) = View(context).apply {
        setBackgroundColor(Color.rgb(205, 219, 237))
        layoutParams = LinearLayout.LayoutParams(-1, dp(context, 1))
        importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
    }
    fun gap(context: Context, vertical: Boolean = true, size: Int = 12) = View(context).apply {
        layoutParams = LinearLayout.LayoutParams(if (vertical) 1 else dp(context, size), if (vertical) dp(context, size) else 1)
        importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO
    }
}
