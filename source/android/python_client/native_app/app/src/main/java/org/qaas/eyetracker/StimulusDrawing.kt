package org.qaas.eyetracker

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.RectF
import android.media.ExifInterface
import android.net.Uri
import android.view.MotionEvent
import android.view.View
import java.io.File
import java.io.InputStream
import kotlin.math.min

/** Shared rendering for point annotation and formal capture: fit, centered, with the same matte. */
class StimulusDrawing(private val context: Context, color: String, uri: String) {
    private var matte = Color.WHITE
    private var bitmap: Bitmap? = null
    var errorMessage: String? = null; private set
    private var released = false
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG)

    init {
        try {
            matte = Color.parseColor(color)
            if (uri.isNotBlank()) bitmap = decode(context, Uri.parse(uri))
        } catch (cause: Exception) {
            errorMessage = cause.message ?: "背景图片无法读取，请重新选择"
        }
    }

    /** A missing image is visible in preview and blocks formal capture. */
    fun requireReady() {
        check(!released) { "背景预览已经关闭" }
        require(errorMessage == null) { errorMessage ?: "背景无法显示" }
    }

    fun draw(canvas: Canvas, width: Int, height: Int) {
        if (errorMessage != null) {
            canvas.drawColor(Color.WHITE)
            paint.color = Color.rgb(181,38,66)
            paint.textAlign = Paint.Align.CENTER
            paint.textSize = 18f * context.resources.displayMetrics.density
            val message = "背景图片无法读取，请重新选择"
            if (paint.measureText(message) > width*.9f) paint.textSize *= width*.9f/paint.measureText(message)
            canvas.drawText(message,width/2f,height/2f,paint)
            return
        }
        canvas.drawColor(Color.WHITE)
        canvas.drawColor(matte)
        bitmap?.let { image ->
            if (image.isRecycled) return@let
            val scale = min(width.toFloat() / image.width, height.toFloat() / image.height)
            val w = image.width * scale; val h = image.height * scale
            canvas.drawBitmap(image, null, RectF((width - w) / 2, (height - h) / 2,
                (width + w) / 2, (height + h) / 2), paint)
        }
    }

    /** Match the centered, fitted image and its matte at the number's position. */
    fun countdownColor(x: Float, y: Float, width: Int, height: Int): Int {
        if (errorMessage != null) return Color.BLACK
        var background = CountdownContrast.over(matte)
        bitmap?.let { image ->
            if (!image.isRecycled && width > 0 && height > 0) {
                val scale = min(width.toFloat() / image.width, height.toFloat() / image.height)
                val imageX = (x - (width - image.width * scale) / 2) / scale
                val imageY = (y - (height - image.height * scale) / 2) / scale
                if (imageX >= 0 && imageX < image.width && imageY >= 0 && imageY < image.height)
                    background = CountdownContrast.over(image.getPixel(imageX.toInt(), imageY.toInt()), background)
            }
        }
        return CountdownContrast.textColor(background)
    }

    fun release() { bitmap?.recycle(); bitmap = null; released = true }

    companion object {
        private fun open(context: Context, uri: Uri): InputStream {
            return when (uri.scheme?.lowercase()) {
                null, "" -> File(uri.toString()).inputStream()
                "file" -> File(requireNotNull(uri.path) { "背景图片路径无效" }).inputStream()
                "content", "android.resource" -> context.contentResolver.openInputStream(uri)
                    ?: throw IllegalArgumentException("背景图片无法打开，请重新选择")
                else -> throw IllegalArgumentException("不支持此背景图片位置，请重新选择")
            }
        }
        private fun decode(context: Context, uri: Uri): Bitmap {
            val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
            open(context,uri).use { BitmapFactory.decodeStream(it, null, bounds) }
            require(bounds.outWidth > 0 && bounds.outHeight > 0) { "背景文件不是有效图片，请重新选择" }
            val options = BitmapFactory.Options().apply { inSampleSize = 1 }
            while (maxOf(bounds.outWidth,bounds.outHeight)/options.inSampleSize > 6400 ||
                bounds.outWidth.toLong()*bounds.outHeight/options.inSampleSize/options.inSampleSize > 24_000_000L) options.inSampleSize *= 2
            val raw = try {
                open(context,uri).use { BitmapFactory.decodeStream(it,null,options) }
                    ?: throw IllegalArgumentException("背景图片解码失败，请重新选择")
            } catch (cause: OutOfMemoryError) {
                throw IllegalArgumentException("背景图片过大，请缩小图片后重试",cause)
            }
            val orientation = try {
                open(context,uri).use {
                    ExifInterface(it).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL)
                }
            } catch (_: Exception) { ExifInterface.ORIENTATION_NORMAL }
            val transform = Matrix()
            when (orientation) {
                ExifInterface.ORIENTATION_FLIP_HORIZONTAL -> transform.setScale(-1f, 1f)
                ExifInterface.ORIENTATION_ROTATE_180 -> transform.setRotate(180f)
                ExifInterface.ORIENTATION_FLIP_VERTICAL -> transform.setScale(1f, -1f)
                ExifInterface.ORIENTATION_TRANSPOSE -> { transform.setRotate(90f); transform.postScale(-1f, 1f) }
                ExifInterface.ORIENTATION_ROTATE_90 -> transform.setRotate(90f)
                ExifInterface.ORIENTATION_TRANSVERSE -> { transform.setRotate(-90f); transform.postScale(-1f, 1f) }
                ExifInterface.ORIENTATION_ROTATE_270 -> transform.setRotate(-90f)
            }
            if (transform.isIdentity) return raw
            return try {
                Bitmap.createBitmap(raw,0,0,raw.width,raw.height,transform,true).also { if (it !== raw) raw.recycle() }
            } catch (cause: OutOfMemoryError) {
                raw.recycle()
                throw IllegalArgumentException("背景图片过大，请缩小图片后重试",cause)
            }
        }

        /** Normalize imported orientation to PNG, so desktop replay sees the exact same source. */
        fun importImage(context: Context, source: Uri): Uri {
            val bitmap = decode(context, source)
            val folder = File(context.filesDir, "stimuli").apply { mkdirs() }
            val file = File(folder, "stimulus_${System.currentTimeMillis()}.png")
            try {
                file.outputStream().use { output -> check(bitmap.compress(Bitmap.CompressFormat.PNG, 100, output)) }
            } finally { bitmap.recycle() }
            return Uri.fromFile(file)
        }
    }
}

class StimulusPointView(context: Context, color: String, uri: String,
    var targetX: Double, var targetY: Double, private val changed: (Double, Double) -> Unit) : View(context) {
    private val drawing = StimulusDrawing(context, color, uri)
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply { this.color = Color.BLACK; strokeWidth = 3f }
    val errorMessage: String? get() = drawing.errorMessage
    override fun onDraw(canvas: Canvas) {
        drawing.draw(canvas, width, height)
        if (drawing.errorMessage != null) return
        val x = (targetX * width).toFloat(); val y = (targetY * height).toFloat()
        canvas.drawLine(x - 12, y, x + 12, y, paint); canvas.drawLine(x, y - 12, x, y + 12, paint)
    }
    override fun onTouchEvent(event: MotionEvent): Boolean {
        if (event.action == MotionEvent.ACTION_DOWN || event.action == MotionEvent.ACTION_MOVE) {
            if (width > 0 && height > 0) {
                targetX = (event.x / width).toDouble().coerceIn(0.0, 1.0)
                targetY = (event.y / height).toDouble().coerceIn(0.0, 1.0)
                changed(targetX, targetY); invalidate()
            }
        }
        return true
    }
    override fun onDetachedFromWindow() { drawing.release(); super.onDetachedFromWindow() }
}
