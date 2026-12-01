package org.qaas.eyetracker

import android.graphics.*
import android.graphics.drawable.Drawable

/** Small vector icons use the same stroke and optical size throughout the workbench. */
class NativeLineIcon(private val name:String, color:Int):Drawable() {
    private val pen=Paint(Paint.ANTI_ALIAS_FLAG).apply{this.color=color;style=Paint.Style.STROKE;strokeWidth=1.7f;strokeCap=Paint.Cap.ROUND;strokeJoin=Paint.Join.ROUND}
    override fun draw(canvas:Canvas) {
        canvas.save();canvas.translate(bounds.left.toFloat(),bounds.top.toFloat());canvas.scale(bounds.width()/24f,bounds.height()/24f)
        fun line(x:Float,y:Float,a:Float,b:Float)=canvas.drawLine(x,y,a,b,pen)
        fun path(vararg xy:Float){val p=Path();p.moveTo(xy[0],xy[1]);for(i in 2 until xy.size step 2)p.lineTo(xy[i],xy[i+1]);canvas.drawPath(p,pen)}
        fun box(l:Float,t:Float,r:Float,b:Float)=canvas.drawRoundRect(l,t,r,b,2f,2f,pen)
        when(name){
            "eye","logo"->{val p=Path();p.moveTo(2f,12f);p.cubicTo(7f,3f,17f,3f,22f,12f);p.cubicTo(17f,21f,7f,21f,2f,12f);canvas.drawPath(p,pen);canvas.drawCircle(12f,12f,4f,pen);canvas.drawCircle(12f,12f,1f,pen);canvas.drawArc(3f,1f,21f,17f,219f,103f,false,pen);canvas.drawArc(3f,7f,21f,23f,39f,103f,false,pen)}
            "person"->{canvas.drawCircle(12f,7f,4f,pen);canvas.drawArc(5f,13f,19f,29f,180f,180f,false,pen)}
            "camera"->{path(3f,7f,7f,7f,9f,4f,15f,4f,17f,7f,21f,7f,21f,20f,3f,20f,3f,7f);canvas.drawCircle(12f,13f,4f,pen)}
            "screen"->{box(2f,3f,22f,17f);line(12f,17f,12f,21f);line(8f,21f,16f,21f)}
            "storage"->{path(3f,10f,6f,4f,18f,4f,21f,10f);box(3f,10f,21f,20f);line(6f,15f,6.1f,15f);line(10f,15f,10.1f,15f)}
            "network"->{box(9f,2f,15f,8f);box(2f,16f,8f,22f);box(16f,16f,22f,22f);line(12f,8f,12f,12f);path(5f,16f,5f,12f,19f,12f,19f,16f)}
            "check"->{canvas.drawCircle(12f,12f,9f,pen);path(8f,12f,11f,15f,16f,9f)}
            "save"->path(4f,12f,9f,17f,20f,6f)
            "clock","history"->{canvas.drawArc(3f,3f,21f,21f,205f,325f,false,pen);path(3f,3f,3f,8f,8f,8f);path(12f,6f,12f,12f,16f,14f)}
            "alert"->{path(12f,3f,22f,21f,2f,21f,12f,3f);line(12f,9f,12f,14f);line(12f,18f,12.1f,18f)}
            "folder"->{path(2f,7f,2f,4f,9f,4f,12f,7f,22f,7f,18f,21f,2f,21f,5f,10f,21f,10f)}
            "experiment","pencil"->{path(4f,17f,17f,4f,21f,8f,8f,21f,3f,22f,4f,17f);line(13f,8f,17f,12f);line(16f,3f,22f,9f)}
            "test"->{path(3f,3f,3f,21f,22f,21f);line(8f,17f,8f,11f);line(13f,17f,13f,6f);line(18f,17f,18f,12f)}
            "settings","edit","manage"->{line(3f,6f,8f,6f);line(12f,6f,21f,6f);box(8f,4f,12f,8f);line(3f,17f,14f,17f);line(18f,17f,21f,17f);box(14f,15f,18f,19f)}
            "upload","download"->{line(12f,3f,12f,16f);if(name=="upload")path(7f,8f,12f,3f,17f,8f) else path(7f,11f,12f,16f,17f,11f);path(4f,16f,4f,21f,20f,21f,20f,16f)}
            "trash"->{line(3f,6f,21f,6f);path(8f,6f,8f,3f,16f,3f,16f,6f);path(5f,6f,6f,22f,18f,22f,19f,6f);line(10f,10f,10f,18f);line(14f,10f,14f,18f)}
            "video"->{box(2f,5f,16f,19f);path(16f,9f,22f,6f,22f,18f,16f,15f)}
            "play"->{path(6f,3f,21f,12f,6f,21f,6f,3f)}
            "shield"->{val p=Path();p.moveTo(12f,2f);p.lineTo(21f,6f);p.lineTo(20f,14f);p.quadTo(18f,20f,12f,23f);p.quadTo(6f,20f,4f,14f);p.lineTo(3f,6f);p.close();canvas.drawPath(p,pen);path(8f,12f,11f,15f,16f,9f)}
            "plus","add"->{line(12f,4f,12f,20f);line(4f,12f,20f,12f)}
            "search"->{canvas.drawCircle(10f,10f,6f,pen);line(15f,15f,21f,21f)}
            "close"->{line(5f,5f,19f,19f);line(19f,5f,5f,19f)}
            "refresh","reset"->{canvas.drawArc(3f,3f,21f,21f,215f,315f,false,pen);path(2f,3f,2f,9f,8f,9f)}
            "gauge"->{canvas.drawArc(2f,3f,22f,23f,150f,240f,false,pen);line(12f,13f,17f,7f)}
            "scan"->{path(3f,8f,3f,3f,8f,3f);path(16f,3f,21f,3f,21f,8f);path(21f,16f,21f,21f,16f,21f);path(8f,21f,3f,21f,3f,16f)}
            "chevron"->path(9f,5f,16f,12f,9f,19f)
            "down","chevron-down"->path(6f,9f,12f,15f,18f,9f)
            "usb"->{line(12f,3f,12f,20f);path(9f,6f,12f,3f,15f,6f);path(12f,15f,5f,11f,5f,8f);path(12f,12f,19f,9f,19f,6f);canvas.drawCircle(12f,21f,1f,pen)}
            else->canvas.drawCircle(12f,12f,7f,pen)
        }
        canvas.restore()
    }
    override fun setAlpha(alpha:Int){pen.alpha=alpha}
    override fun setColorFilter(colorFilter:ColorFilter?){pen.colorFilter=colorFilter}
    @Deprecated("Drawable API") override fun getOpacity()=PixelFormat.TRANSLUCENT
}
