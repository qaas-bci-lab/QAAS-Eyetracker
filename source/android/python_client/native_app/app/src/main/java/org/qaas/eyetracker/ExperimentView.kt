package org.qaas.eyetracker

import android.app.Activity
import android.app.AlertDialog
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.os.SystemClock
import android.view.KeyEvent
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import kotlin.math.ceil
import kotlin.math.max
import kotlin.math.min

/** Canvas and metadata both use actual acquisition-window pixels. Configured
 * screen resolution is provenance, not a scale factor for marker geometry. */
object NativeMarkerLayout {
    data class Pixels(val x:Float,val y:Float,val diameter:Float,val stroke:Float)
    fun measure(scheme:CaptureScheme,x:Double,y:Double,width:Int,height:Int,fixation:Boolean):Pixels {
        val scale=scheme.displayScale.toFloat()
        return Pixels((x*width).toFloat(),(y*height).toFloat(),
            (if(fixation)scheme.fixationSizePx else scheme.targetSizePx)*scale,
            (if(fixation)scheme.fixationStrokePx else scheme.targetStrokePx)*scale)
    }
}

/** A frozen acquisition surface cannot be resumed after any resize, even if
 * its original size is restored. Kept independent of Android for flow tests. */
class NativeCaptureViewport(private val onChanged:()->Unit) {
    private var frozen:Pair<Int,Int>?=null
    var blocked=false;private set
    fun freeze(width:Int,height:Int) {
        require(width>0 && height>0 && frozen==null){"采集显示尺寸无法冻结"}
        frozen=width to height
    }
    fun verify(width:Int,height:Int):Boolean {
        val original=frozen ?: return true // Initial layout is not a resize.
        if(!blocked && original!=(width to height)){blocked=true;onChanged()}
        return !blocked
    }
}

/** Native task surface. The flow owns state; the camera owns acquisition time. */
class ExperimentView(
    private val activity: Activity,
    host: CaptureHost,
    participant: CaptureParticipant,
    scheme: CaptureScheme,
    settings: CaptureSettings,
    test: Boolean,
    completed: (String) -> Unit
) : View(activity) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val blue = Color.rgb(29,98,207)
    private val ink = Color.rgb(23,45,72)
    private val pale = Color.rgb(245,248,255)
    private val border = Color.rgb(148,173,205)
    private val buttons = linkedMapOf<String,RectF>()
    private val exitTaps = BlankTripleTap(ViewConfiguration.get(activity).scaledTouchSlop.toFloat())
    private val stimulus = StimulusDrawing(activity, scheme.backgroundColor,
        if (scheme.backgroundMode == "image") scheme.backgroundImageUri else "")
    private var started = false
    private var disposed = false
    private var backgroundPaused = false
    private var errorDialog: AlertDialog? = null
    private var errorQueued = false
    private val captureViewport=NativeCaptureViewport {
        exitTaps.reset();backgroundPaused=false
        flow.error("采集显示区域尺寸已改变，请结束并保存后重新开始")
    }
    val flow = NativeFlow(host, participant, scheme, settings, test,
        clock = { SystemClock.elapsedRealtimeNanos() },
        dispatch = { action -> activity.runOnUiThread { action() } },
        changed = { if (!disposed) { postInvalidateOnAnimation(); queueError() } },
        completed = { message -> completed(message) },
        planner = { task -> NativeArrowProtocol.plan(task,testViewport(task)) })
    private val ticker = object : Runnable {
        override fun run() {
            if (disposed || flow.done) return
            if(verifyViewport())flow.tick()
            invalidate(); queueError(); postDelayed(this,16)
        }
    }

    init { isFocusableInTouchMode = true; keepScreenOn = true; setBackgroundColor(Color.WHITE) }

    fun begin() {
        if (started || disposed) return
        started = true; requestFocus()
        post(object:Runnable {
            override fun run() {
                if(disposed)return
                // A posted begin can run before the first layout traversal.
                // Freeze full-screen coordinates only once actual pixels exist.
                if(width<=0 || height<=0){postOnAnimation(this);return}
                try {
                    stimulus.requireReady()
                    if (flow.scheme.backgroundMode == "image") require(flow.scheme.backgroundImageUri.isNotBlank()) { "请选择背景图片" }
                    Color.parseColor(flow.scheme.targetColor); Color.parseColor(flow.scheme.fixationColor)
                    captureViewport.freeze(width,height)
                    flow.begin()
                } catch (cause: Exception) { flow.error(cause.message ?: "方案无法开始，请检查背景和标注设置") }
                removeCallbacks(ticker); post(ticker)
            }
        })
    }
    private fun dp(value: Float) = value*resources.displayMetrics.density
    private fun color(value: String) = runCatching { Color.parseColor(value) }.getOrDefault(Color.BLACK)

    private fun verifyViewport():Boolean = disposed || flow.done || flow.closing || captureViewport.verify(width,height)

    override fun onSizeChanged(w:Int,h:Int,oldw:Int,oldh:Int) {
        super.onSizeChanged(w,h,oldw,oldh)
        if(!disposed && !flow.done && !flow.closing)captureViewport.verify(w,h)
    }

    private fun testViewport(task:CaptureScheme):NativeArrowProtocol.Viewport {
        var halfWidth=0.0;var halfHeight=0.0
        if(task.targetShape=="countdown") {
            val markerPaint=Paint(Paint.ANTI_ALIAS_FLAG)
            markerPaint.textSize=task.targetSizePx*task.displayScale.toFloat()
            // Use the actual renderer font, including three-digit long dwells.
            for(value in 1..ceil(task.fixationMaxS).toInt())
                halfWidth=maxOf(halfWidth,markerPaint.measureText(value.toString()).toDouble()/2)
            halfHeight=(markerPaint.descent()-markerPaint.ascent()).toDouble()/2
        }
        return NativeArrowProtocol.Viewport(width,height,halfWidth,halfHeight)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        buttons.clear()
        if(!verifyViewport()){canvas.drawColor(Color.WHITE);return}
        val phase = flow.phase
        if (!flow.paused && phase in listOf(NativeFlow.Phase.CALIBRATE,NativeFlow.Phase.RECORD,
                NativeFlow.Phase.END_NOTICE,NativeFlow.Phase.TEST_PREVIEW,NativeFlow.Phase.TEST_FIXATION,
                NativeFlow.Phase.COUNT_CAL,NativeFlow.Phase.COUNT_START))
            stimulus.draw(canvas,width,height) else canvas.drawColor(Color.WHITE)
        if (flow.closing || phase == NativeFlow.Phase.CLOSING) { progress(canvas,"正在保存并导出数据"); return }
        if (phase == NativeFlow.Phase.CLOSE_FAILED) {
            text(canvas,"保存或导出未完成",.42f,28f)
            text(canvas,"原始记录仍保留，请重试保存",.51f,20f)
            button(canvas,"retry-close","重试保存",centerBox(dp(220f),dp(56f),.65f),true)
            return
        }
        if (flow.ending) { progress(canvas,"正在保存中断前的数据"); return }
        if (flow.paused) {
            val remaining = flow.resumeRemainingS
            text(canvas,remaining?.let { ceil(it).toInt().coerceAtLeast(1).toString() } ?: "已暂停",.43f,if(remaining==null)36f else 72f,
                foreground=if(remaining==null)ink else Color.BLACK)
            if (remaining == null) {
                button(canvas,"resume","继续",centerBox(dp(220f),dp(56f),.60f),true)
            }
            return
        }
        when (phase) {
            NativeFlow.Phase.PREPARE -> progress(canvas,"")
            NativeFlow.Phase.UPDATE -> progress(canvas,"正在保存校准")
            NativeFlow.Phase.COUNT_CAL,NativeFlow.Phase.COUNT_START -> {
                val duration = if(phase==NativeFlow.Phase.COUNT_START)flow.startCountdownS else flow.scheme.countdownS
                countdownText(canvas,ceil(duration-flow.elapsed(flow.phaseNs)).toInt().coerceAtLeast(1).toString(),.52f,74f)
            }
            NativeFlow.Phase.CALIBRATE -> flow.calibrationTargets.getOrNull(flow.calibrationIndex)?.let {
                marker(canvas,it.x,it.y,false,ceil(flow.scheme.calibrationDwellS-flow.elapsed(flow.phaseNs)).toInt())
            }
            NativeFlow.Phase.WAIT_RECORD,NativeFlow.Phase.WAIT_NEXT,NativeFlow.Phase.CAL_RETRY -> {
                val next = phase==NativeFlow.Phase.WAIT_NEXT
                val retry = phase==NativeFlow.Phase.CAL_RETRY
                val title = if(retry)flow.failure else if(next)"休息结束" else ""
                if(title.isNotBlank())text(canvas,title,.42f,if(retry)24f else 32f)
                val caption = if(retry)"重新校准" else if(next)"开始下一段" else "开始"
                if (flow.settings.startControl=="touch") text(canvas,"触摸任意位置开始",.60f,24f)
                else button(canvas,"start",caption,centerBox(dp(240f),dp(60f),.57f),true)
            }
            NativeFlow.Phase.RECORD -> if(flow.scheme.fixationEnabled)
                marker(canvas,flow.scheme.targetX,flow.scheme.targetY,true,
                    ceil(flow.scheme.segmentSeconds(flow.segment)-flow.elapsed(flow.recordNs)).toInt())
            NativeFlow.Phase.END_NOTICE -> {
                text(canvas,"注视结束",.49f,36f)
                if(flow.finishPending)progress(canvas,"正在保存原始数据")
            }
            NativeFlow.Phase.REST -> {
                text(canvas,"请休息",.40f,32f)
                text(canvas,timeText((flow.scheme.restMinutes*60-flow.elapsed(flow.phaseNs)).coerceAtLeast(0.0)),.53f,48f,foreground=Color.BLACK)
            }
            NativeFlow.Phase.TEST_PREVIEW,NativeFlow.Phase.TEST_FIXATION -> flow.activeTrial?.let { trial ->
                val x=trial.getDouble("x"); val y=trial.getDouble("y")
                val timestamp=SystemClock.elapsedRealtimeNanos()
                if(phase==NativeFlow.Phase.TEST_FIXATION && flow.arrowVisible(timestamp)) {
                    arrow(canvas,x,y,trial.getString("direction")); flow.noteRenderedArrow(timestamp)
                } else marker(canvas,x,y,false,
                    ceil(trial.getDouble("planned_fixation_s")-flow.elapsed(flow.phaseNs)).toInt())
                if(phase==NativeFlow.Phase.TEST_PREVIEW) {
                    val left=ceil(flow.scheme.nextPointPreviewS-flow.elapsed(flow.phaseNs)).toInt().coerceAtLeast(1)
                    val marker=NativeMarkerLayout.measure(flow.scheme,x,y,width,height,false)
                    val gap=(marker.diameter/2+dp(36f))/max(1,height)
                    val labelY=if(y+gap<.95)y+gap else y-gap
                    countdownText(canvas,left.toString(),labelY.toFloat(),28f,x.toFloat())
                }
            }
            NativeFlow.Phase.TEST_RESPONSE -> answers(canvas)
            else -> Unit
        }
    }

    private fun centerBox(w:Float,h:Float,y:Float)=RectF((width-w)/2,height*y,(width+w)/2,height*y+h)
    private fun countdownText(canvas:Canvas,value:String,y:Float,size:Float,x:Float=.5f) {
        text(canvas,value,y,size,x,stimulus.countdownColor(width*x,height*y,width,height))
    }
    private fun text(canvas:Canvas,value:String,y:Float,size:Float,x:Float=.5f,foreground:Int=ink) {
        paint.style=Paint.Style.FILL; paint.color=foreground; paint.textAlign=Paint.Align.CENTER
        paint.textSize=dp(size)
        value.split('\n').forEachIndexed { index,line ->
            val measured=paint.measureText(line)
            if(measured>width*.90f)paint.textSize*=width*.90f/measured
            canvas.drawText(line,width*x,height*y+index*paint.textSize*1.5f-(paint.ascent()+paint.descent())/2,paint)
        }
    }
    private fun button(canvas:Canvas,key:String,label:String,rect:RectF,filled:Boolean,size:Float=20f) {
        buttons[key]=rect
        paint.style=Paint.Style.FILL; paint.color=if(filled)blue else pale
        canvas.drawRoundRect(rect,dp(12f),dp(12f),paint)
        if(!filled){paint.style=Paint.Style.STROKE;paint.strokeWidth=dp(1f);paint.color=border;canvas.drawRoundRect(rect,dp(12f),dp(12f),paint)}
        paint.style=Paint.Style.FILL;paint.color=if(filled)Color.WHITE else ink;paint.textAlign=Paint.Align.CENTER;paint.textSize=dp(size)
        canvas.drawText(label,rect.centerX(),rect.centerY()-(paint.ascent()+paint.descent())/2,paint)
    }
    private fun marker(canvas:Canvas,x:Double,y:Double,fixation:Boolean,count:Int) {
        val s=flow.scheme
        val pixels=NativeMarkerLayout.measure(s,x,y,width,height,fixation)
        val diameter=pixels.diameter;val stroke=pixels.stroke
        val shape=if(fixation)s.fixationShape else s.targetShape
        val cx=pixels.x;val cy=pixels.y;val r=diameter/2
        paint.color=color(if(fixation)s.fixationColor else s.targetColor)
        paint.strokeWidth=stroke.coerceAtLeast(.25f);paint.style=Paint.Style.FILL
        when(shape){
            "dot" -> canvas.drawCircle(cx,cy,r,paint)
            "countdown" -> {paint.color=stimulus.countdownColor(cx,cy,width,height);paint.textAlign=Paint.Align.CENTER;paint.textSize=diameter;canvas.drawText(count.coerceAtLeast(1).toString(),cx,cy-(paint.ascent()+paint.descent())/2,paint)}
            else -> {canvas.drawLine(cx-r,cy,cx+r,cy,paint);canvas.drawLine(cx,cy-r,cx,cy+r,paint)}
        }
    }
    private fun arrow(canvas:Canvas,x:Double,y:Double,direction:String) {
        val pixels=NativeMarkerLayout.measure(flow.scheme,x,y,width,height,false)
        val r=pixels.diameter/2
        canvas.save();canvas.translate(pixels.x,pixels.y)
        canvas.rotate(when(direction){"up"->0f;"right"->90f;"down"->180f;else->270f})
        paint.color=color(flow.scheme.targetColor);paint.style=Paint.Style.STROKE
        paint.strokeWidth=pixels.stroke.coerceAtLeast(.25f)
        canvas.drawLine(0f,r,0f,-r,paint);canvas.drawLine(-r,0f,0f,-r,paint);canvas.drawLine(0f,-r,r,0f,paint)
        paint.style=Paint.Style.FILL;canvas.restore()
    }
    private fun answers(canvas:Canvas) {
        text(canvas,"刚才的箭头指向哪里？",.22f,26f)
        val size=min(dp(72f),width/5f).coerceAtLeast(dp(48f));val gap=dp(12f);val cx=width/2f;val cy=height*.45f
        button(canvas,"up","↑",RectF(cx-size/2,cy-size-gap,cx+size/2,cy-gap),false,34f)
        button(canvas,"left","←",RectF(cx-size*1.5f-gap,cy,cx-size/2-gap,cy+size),false,34f)
        button(canvas,"down","↓",RectF(cx-size/2,cy,cx+size/2,cy+size),false,34f)
        button(canvas,"right","→",RectF(cx+size/2+gap,cy,cx+size*1.5f+gap,cy+size),false,34f)
        button(canvas,"unseen","未看到",RectF(cx-size*1.5f-gap,cy+size+gap*2,cx+size*1.5f+gap,cy+size+gap*2+dp(54f)),false)
    }
    private fun progress(canvas:Canvas,label:String) {
        if(label.isNotBlank())text(canvas,label,.88f,22f)
        val w=width*.6f;val left=(width-w)/2;val y=height*(if(label.isBlank()).5f else .94f);val h=dp(5f)
        paint.style=Paint.Style.FILL;paint.color=pale;canvas.drawRoundRect(left,y,left+w,y+h,h,h,paint)
        val offset=(SystemClock.uptimeMillis()%1600)/1600f*(w-w/5)
        paint.color=blue;canvas.drawRoundRect(left+offset,y,left+offset+w/5,y+h,h,h,paint)
    }
    private fun timeText(value:Double):String {val s=ceil(value).toInt();return "%d:%02d".format(s/60,s%60)}

    private fun controlAt(x:Float,y:Float) = buttons.entries.firstOrNull { it.value.contains(x,y) }?.key
    private fun gestureAvailable() = !disposed && !flow.done && !flow.closing && !flow.ending &&
        errorDialog == null && flow.phase != NativeFlow.Phase.CLOSE_FAILED
    private fun startsOnBlank() = flow.settings.startControl=="touch" && !flow.paused &&
        flow.phase in listOf(NativeFlow.Phase.WAIT_RECORD,NativeFlow.Phase.WAIT_NEXT,NativeFlow.Phase.CAL_RETRY)

    private fun input(x:Float,y:Float) {
        if(disposed || flow.done || flow.closing || errorDialog!=null)return
        if(!verifyViewport())return
        val key=controlAt(x,y)
        when(key){
            "retry-close"->flow.retryClose()
            "resume"->flow.continueAfterPause()
            "start"->flow.startInput()
            "up","down","left","right","unseen"->flow.answer(key)
            else->if(flow.settings.startControl=="touch" && !flow.paused)flow.startInput()
        }
        invalidate()
    }
    override fun onTouchEvent(event:MotionEvent):Boolean {
        when(event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                requestFocus()
                // Capture the role at DOWN, before start/answer changes phase.
                // Controls run immediately and their subsequent UP is excluded.
                val action=controlAt(event.x,event.y)!=null || startsOnBlank()
                exitTaps.down(event.getPointerId(0),event.x,event.y,event.eventTime,
                    gestureAvailable() && !action,event.pointerCount)
                if(event.pointerCount==1 && action){exitTaps.reset();input(event.x,event.y)}
            }
            MotionEvent.ACTION_MOVE -> {
                if(event.pointerCount!=1)exitTaps.reset() else {
                    for(index in 0 until event.historySize)
                        exitTaps.move(event.getPointerId(0),event.getHistoricalX(0,index),event.getHistoricalY(0,index),event.getHistoricalEventTime(index))
                    exitTaps.move(event.getPointerId(0),event.x,event.y,event.eventTime)
                }
            }
            MotionEvent.ACTION_UP -> {
                for(index in 0 until event.historySize)
                    exitTaps.move(event.getPointerId(0),event.getHistoricalX(0,index),event.getHistoricalY(0,index),event.getHistoricalEventTime(index),event.pointerCount)
                if(exitTaps.up(event.getPointerId(0),event.x,event.y,event.eventTime,
                    gestureAvailable() && controlAt(event.x,event.y)==null,event.pointerCount)) requestExit()
            }
            MotionEvent.ACTION_POINTER_DOWN,MotionEvent.ACTION_POINTER_UP,MotionEvent.ACTION_CANCEL -> exitTaps.reset()
        }
        return true
    }
    override fun onGenericMotionEvent(event:MotionEvent):Boolean {
        // A primary mouse click already produces DOWN/UP. Its additional
        // BUTTON_PRESS/RELEASE events must neither act nor count another tap.
        if(event.actionMasked==MotionEvent.ACTION_BUTTON_PRESS || event.actionMasked==MotionEvent.ACTION_BUTTON_RELEASE)return true
        if(event.actionMasked==MotionEvent.ACTION_SCROLL){exitTaps.reset();return true}
        return super.onGenericMotionEvent(event)
    }
    override fun onKeyDown(keyCode:Int,event:KeyEvent):Boolean {
        if(keyCode==KeyEvent.KEYCODE_BACK || keyCode==KeyEvent.KEYCODE_ESCAPE){requestExit();return true}
        if(!verifyViewport())return true
        if(event.repeatCount>0)return true
        val direction=when(keyCode){KeyEvent.KEYCODE_DPAD_UP->"up";KeyEvent.KEYCODE_DPAD_DOWN->"down";KeyEvent.KEYCODE_DPAD_LEFT->"left";KeyEvent.KEYCODE_DPAD_RIGHT->"right";KeyEvent.KEYCODE_SPACE->"unseen";else->null}
        if(direction!=null && flow.phase==NativeFlow.Phase.TEST_RESPONSE){exitTaps.reset();flow.answer(direction);return true}
        return super.onKeyDown(keyCode,event) // A keyboard never becomes a third start control.
    }

    fun requestExit() {
        exitTaps.reset()
        if(disposed || flow.done || flow.closing)return
        errorDialog?.dismiss();errorDialog=null
        if(flow.phase==NativeFlow.Phase.CLOSE_FAILED){flow.retryClose();return}
        flow.interrupt()
    }
    private fun queueError() {
        if(disposed || errorQueued || errorDialog!=null || flow.failure.isBlank())return
        if(!flow.paused && flow.phase!=NativeFlow.Phase.CLOSE_FAILED)return
        errorQueued=true
        post {
            errorQueued=false
            if(disposed || activity.isFinishing || activity.isDestroyed || flow.done || flow.closing || errorDialog!=null)return@post
            exitTaps.reset()
            val retry=flow.phase==NativeFlow.Phase.CLOSE_FAILED
            errorDialog=AlertDialog.Builder(activity).setTitle(if(retry)"保存或导出未完成" else "采集未完成")
                .setMessage(flow.failure+"\n原始资料不会被删除。")
                .setPositiveButton(if(retry)"重试保存" else "结束并保存"){_,_->errorDialog=null;requestExit()}
                .setCancelable(false).create().also { it.show() }
        }
    }
    fun pauseForBackground() {
        exitTaps.reset()
        if(!disposed && !flow.done && !flow.closing && !flow.paused){backgroundPaused=true;flow.pause()}
    }
    fun resumeFromBackground() {
        exitTaps.reset()
        if(!verifyViewport()){backgroundPaused=false;queueError();return}
        if(backgroundPaused && !disposed && !flow.done){backgroundPaused=false;if(errorDialog==null)flow.continueAfterPause()}
    }
    fun dispose() {
        if(!disposed){
            disposed=true;removeCallbacks(ticker)
            exitTaps.reset();errorDialog?.dismiss();errorDialog=null
            stimulus.release()
        }
        flow.dispose() // Active disposal still completes finish->close for Activity cleanup.
    }
    override fun onDetachedFromWindow(){exitTaps.reset();removeCallbacks(ticker);super.onDetachedFromWindow()}
    override fun onAttachedToWindow(){super.onAttachedToWindow();if(started && !disposed && !flow.done){removeCallbacks(ticker);post(ticker)}}
}
