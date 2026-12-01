package org.qaas.eyetracker

/** Clockwise upright rotation of unmirrored raw pixels after producer-transform
 * normalization. GL geometry uses the opposite signed angle. Both the encoder
 * and calibration readback share that geometry, so saved JPEGs and video have
 * the same anatomical orientation without a second container rotation.
 */
object CameraOrientation {
    /** Preview-guide relative delta, retained for callers that need that API.
     * It is not the clockwise raw-image rotation used by our capture renderer.
     */
    @JvmStatic fun relativeDegrees(sensorDegrees: Int, displayDegrees: Int, front: Boolean): Int {
        require(sensorDegrees % 90 == 0 && displayDegrees % 90 == 0)
        val sign = if (front) 1 else -1
        return ((sensorDegrees - displayDegrees * sign) % 360 + 360) % 360
    }

    @JvmStatic fun clockwiseDegrees(sensorDegrees: Int, displayDegrees: Int, front: Boolean): Int {
        return rawUprightClockwiseDegrees(sensorDegrees, displayDegrees, front)
    }

    /** Clockwise upright rotation for unmirrored raw sensor pixels, as used by
     * AndroidX Camera2CameraInfoImpl + CameraOrientationUtil. The preview guide's
     * relative-buffer convention must not be used after rawCropTransform.
     * https://android.googlesource.com/platform/frameworks/support/+/f2e05c341382db64d127118a13451dcaa554b702/camera/camera-core/src/main/java/androidx/camera/core/impl/utils/CameraOrientationUtil.java
     * https://android.googlesource.com/platform/frameworks/support/+/f2e05c341382db64d127118a13451dcaa554b702/camera/camera-camera2/src/main/java/androidx/camera/camera2/internal/Camera2CameraInfoImpl.java
     */
    @JvmStatic fun rawUprightClockwiseDegrees(sensorDegrees: Int, displayDegrees: Int, front: Boolean): Int {
        require(sensorDegrees % 90 == 0 && displayDegrees % 90 == 0)
        return ((sensorDegrees + if (front) displayDegrees else -displayDegrees) % 360 + 360) % 360
    }

    /** Correct only the displayed preview relative to pixels already emitted by
     * the capture renderer. This does not change stored video/calibration data.
     */
    @JvmStatic fun previewCorrectionDegrees(sensorDegrees: Int, displayDegrees: Int,
        front: Boolean, appliedClockwiseDegrees: Int): Int {
        require(appliedClockwiseDegrees % 90 == 0)
        return ((rawUprightClockwiseDegrees(sensorDegrees, displayDegrees, front) -
            appliedClockwiseDegrees) % 360 + 360) % 360
    }

    /** CameraService can attach rotation/mirroring to preview buffers before
     * SurfaceTexture sampling. Applying the producer's full matrix plus our
     * sensor/display geometry rotates the image twice. Preserve its crop, then
     * normalize to an unmirrored raw buffer with GL's normal Y inversion.
     * Camera2 preview buffer transforms are axis-aligned quarter turns/flips.
     * The output can be the same array as the input.
     */
    @JvmStatic fun rawCropTransform(producer: FloatArray, output: FloatArray = FloatArray(16)): FloatArray {
        require(producer.size == 16 && output.size == 16)
        require(kotlin.math.abs(producer[3]) < .0001f && kotlin.math.abs(producer[7]) < .0001f &&
            kotlin.math.abs(producer[15] - 1f) < .0001f) { "Unsupported camera texture perspective" }
        val xs = floatArrayOf(producer[12], producer[12] + producer[0],
            producer[12] + producer[4], producer[12] + producer[0] + producer[4])
        val ys = floatArrayOf(producer[13], producer[13] + producer[1],
            producer[13] + producer[5], producer[13] + producer[1] + producer[5])
        val x0 = xs.minOrNull()!!; val x1 = xs.maxOrNull()!!
        val y0 = ys.minOrNull()!!; val y1 = ys.maxOrNull()!!
        require(x1 > x0 && y1 > y0) { "Camera texture crop is empty" }
        output.fill(0f)
        output[0] = x1 - x0; output[5] = -(y1 - y0)
        output[10] = 1f; output[12] = x0; output[13] = y1; output[15] = 1f
        return output
    }
}

/** A display-only transform in bitmap coordinates (x right, y down).
 * Rotation is clockwise; mirroring is horizontal in the final displayed image.
 * Kept independent of Android so corner placement and aspect fit can be verified.
 */
class CameraPreviewTransform private constructor(val rotationDegrees: Int, val mirrored: Boolean) {
    fun matrixValues(sourceWidth: Int, sourceHeight: Int, viewWidth: Int, viewHeight: Int): FloatArray {
        require(sourceWidth > 0 && sourceHeight > 0 && viewWidth > 0 && viewHeight > 0)
        val (a, b, c, d) = when (rotationDegrees) {
            90 -> listOf(0.0, -1.0, 1.0, 0.0)
            180 -> listOf(-1.0, 0.0, 0.0, -1.0)
            270 -> listOf(0.0, 1.0, -1.0, 0.0)
            else -> listOf(1.0, 0.0, 0.0, 1.0)
        }
        val quarterTurn = rotationDegrees == 90 || rotationDegrees == 270
        val rotatedWidth = if (quarterTurn) sourceHeight else sourceWidth
        val rotatedHeight = if (quarterTurn) sourceWidth else sourceHeight
        val scale = minOf(viewWidth.toDouble() / rotatedWidth, viewHeight.toDouble() / rotatedHeight)
        val mirror = if (mirrored) -1.0 else 1.0
        val sx = mirror * scale
        val centerX = sourceWidth / 2.0; val centerY = sourceHeight / 2.0
        return floatArrayOf((sx*a).toFloat(), (sx*b).toFloat(),
            (viewWidth/2.0-sx*(a*centerX+b*centerY)).toFloat(),
            (scale*c).toFloat(), (scale*d).toFloat(),
            (viewHeight/2.0-scale*(c*centerX+d*centerY)).toFloat(), 0f, 0f, 1f)
    }

    companion object {
        fun create(rotation: Int, mirrored: Boolean): CameraPreviewTransform {
            require(rotation % 90 == 0) { "预览旋转角度必须为90度的倍数" }
            return CameraPreviewTransform(((rotation % 360) + 360) % 360, mirrored)
        }
    }
}
