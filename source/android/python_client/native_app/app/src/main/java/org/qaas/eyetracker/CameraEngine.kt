package org.qaas.eyetracker

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.SurfaceTexture
import android.hardware.camera2.*
import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.media.MediaMuxer
import android.opengl.*
import android.os.Build
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Range
import android.util.Size
import android.view.Surface
import java.io.ByteArrayOutputStream
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.FloatBuffer
import java.util.TreeMap
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

/** Camera2 RGB acquisition, with one capture row for each muxed video image.
 *
 * All listener calls are on background threads. UI callers must post to the main
 * looper. SENSOR_TIMESTAMP is always retained unchanged. REALTIME sensors use
 * the exposure start timestamp for timing; UNKNOWN sensors explicitly use host
 * arrival time and are never described as having a synchronized sensor clock.
 */
class CameraEngine(context: Context, private val listener: Listener) {
    data class CameraInfo(
        val id: String, val name: String, val front: Boolean,
        val sizes: List<Size>, val fpsRanges: List<Range<Int>>,
        val sensorOrientation: Int, val timestampSource: String,
        val videoWidth: Int = 1280, val videoHeight: Int = 720,
        val requestedFps: Int = 30, val appliedFpsRange: String = "",
        val pixelRotationDegrees: Int = 0
    )

    data class Target(
        val id: Int = -1, val xPhysical: Double = 0.0, val yPhysical: Double = 0.0,
        val labelValid: Boolean = true, val changedAtNs: Long = SystemClock.elapsedRealtimeNanos()
    )

    data class FrameMetadata(
        val sensorTimestampNs: Long, val cameraFrameNumber: Long,
        val hostMonotonicNs: Long, val hostUnixNs: Long,
        val captureTimeNs: Long, val elapsedNs: Long, val target: Target,
        val timestampSource: String, val exposureTimeNs: Long? = null,
        val sensorFrameDurationNs: Long? = null, val sensorSensitivity: Int? = null,
        val videoPresentationTimeUs: Long? = null
    ) {
        val targetElapsedNs: Long get() = captureTimeNs - target.changedAtNs
        val elapsedSeconds: Double get() = elapsedNs / 1_000_000_000.0
        val utcTimestampNs: Long get() = hostUnixNs - (hostMonotonicNs - captureTimeNs)
    }

    data class RecordingResult(
        val file: File, val frameCount: Int, val durationNs: Long,
        val firstElapsedNs: Long?, val lastElapsedNs: Long?,
        val submittedFrames: Int, val encoderDroppedFrames: Int,
        val cameraTimestampSource: String, val muxerFinalized: Boolean = true,
        val error: String? = null,
        val requestedDurationNs: Long = durationNs
    )

    interface Listener {
        fun onEncodedFrame(videoIndex: Int, metadata: FrameMetadata) {}
        fun onCalibrationFrame(jpeg: ByteArray, metadata: FrameMetadata) {}
        fun onPreview(jpeg: ByteArray) {}
        fun onRecordingLimitReached() {}
        fun onError(message: String, error: Throwable? = null) {}
    }

    private data class SensorMetadata(
        val frame: Long, val exposure: Long?, val duration: Long?, val sensitivity: Int?
    )
    private val appContext = context.applicationContext
    private val manager = appContext.getSystemService(Context.CAMERA_SERVICE) as CameraManager
    private val cameraThread = HandlerThread("qaas-camera2").apply { start() }
    private val glThread = HandlerThread("qaas-camera-gl").apply { start() }
    private val cameraHandler = Handler(cameraThread.looper)
    private val glHandler = Handler(glThread.looper)
    private val jpegWorker = Executors.newSingleThreadExecutor()
    private val jpegBusy = AtomicBoolean(false)
    private val failureReported = AtomicBoolean(false)
    private val sensorMetadata = ConcurrentHashMap<Long, SensorMetadata>()
    private val targetHistory = TreeMap<Long, Target>()
    @Volatile private var currentTarget = Target()
    @Volatile private var calibrationEnabled = false
    @Volatile private var calibrationAcceptFromNs = Long.MAX_VALUE
    @Volatile private var closed = false
    private var closeComplete = false
    private val closeListeners = mutableListOf<() -> Unit>()
    @Volatile var isReady = false; private set
    @Volatile var isPrepared = false; private set
    @Volatile var isRecording = false; private set
    @Volatile var info: CameraInfo? = null; private set
    var calibrationFps: Int = 15
    var previewFps: Int = 3
    private var camera: CameraDevice? = null
    private var deviceCloseCompletion: (() -> Unit)? = null
    @Volatile private var deviceOpening = false
    private var session: CameraCaptureSession? = null
    private var renderer: CameraGlRenderer? = null
    private var encoder: MediaCodec? = null
    private var encoderInput: Surface? = null
    private var muxer: MediaMuxer? = null
    private var trackIndex = -1
    private var muxerStarted = false
    private var recordFile: File? = null
    private var recordStartNs = 0L
    private var recordAcceptFromNs = 0L
    private var durationLimitNs = 480_000_000_000L
    private var pausedNs = 0L
    private var pauseBeganNs: Long? = null
    private var stopEndNs = 0L
    private var stopDeadlineNs = 0L
    private var stopping = false
    private var encoderEos = false
    private var stopCallback: ((RecordingResult) -> Unit)? = null
    private var frameCount = 0
    private var submittedCount = 0
    private var firstElapsed: Long? = null
    private var lastElapsed: Long? = null
    private var lastSubmittedPts = -1L
    private var lastMuxedPts = -1L
    private var lastSensorTimestamp = -1L
    private var lastPreviewNs = Long.MIN_VALUE
    private var lastCalibrationNs = Long.MIN_VALUE
    private var inputMetadata = TreeMap<Long, FrameMetadata>()
    private var limitReported = false
    @Volatile private var recordingError: String? = null
    private val drainRunnable = object : Runnable {
        override fun run() {
            try { drainEncoder() } catch (error: Throwable) {
                reportError(error.message ?: "视频编码失败", error)
                // A broken encoder can never produce EOS. Complete a pending
                // stop rather than leave the UI waiting forever.
                if (stopping && encoder != null) finishEncoder()
            }
            if (encoder != null && !closed) glHandler.postDelayed(this, 5)
        }
    }

    fun listCameras(): List<CameraInfo> = manager.cameraIdList.mapNotNull { id ->
        val c = manager.getCameraCharacteristics(id)
        // Do not offer depth-only or monochrome/IR devices as RGB cameras.
        val color = c.get(CameraCharacteristics.SENSOR_INFO_COLOR_FILTER_ARRANGEMENT)
        if (color == CameraCharacteristics.SENSOR_INFO_COLOR_FILTER_ARRANGEMENT_MONO ||
            color == CameraCharacteristics.SENSOR_INFO_COLOR_FILTER_ARRANGEMENT_NIR) return@mapNotNull null
        val sizes = c.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            ?.getOutputSizes(SurfaceTexture::class.java)?.toList() ?: return@mapNotNull null
        val front = c.get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_FRONT
        CameraInfo(id, if (front) "前置 RGB 相机 $id" else "后置 RGB 相机 $id", front, sizes,
            c.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES)?.toList() ?: emptyList(),
            c.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 0,
            if (c.get(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE) ==
                CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE_REALTIME) "sensor_realtime_ns" else "sensor_unknown_ns_host_arrival")
    }

    /** Open asynchronously. onReady means real RGB frames are arriving. */
    fun open(cameraId: String, fps: Int = 30, displayRotationDegrees: Int = 0,
             onReady: (CameraInfo) -> Unit) {
        require(fps > 0)
        check(!closed) { "相机已关闭" }
        if (appContext.checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
            listener.onError("请允许相机权限")
            return
        }
        cameraHandler.post {
            guarded {
                check(camera == null) { "请先关闭之前的相机" }
                val selected = listCameras().first { it.id == cameraId }
                val size = selected.sizes.filter { it.width <= 1920 && it.height <= 1080 }
                    .minByOrNull { abs(it.width - 1280) + abs(it.height - 720) }
                    ?: selected.sizes.minByOrNull { it.width.toLong() * it.height }!!
                val range = selected.fpsRanges.filter { it.contains(fps) }
                    .minByOrNull { abs(it.lower - fps) + abs(it.upper - fps) }
                    ?: throw IllegalArgumentException("相机不支持请求的 ${fps} Hz，请选择可用帧率")
                val rotation = CameraOrientation.clockwiseDegrees(
                    selected.sensorOrientation, displayRotationDegrees, selected.front)
                val rotated = rotation == 90 || rotation == 270
                val selectedInfo = selected.copy(videoWidth = if (rotated) size.height else size.width,
                    videoHeight = if (rotated) size.width else size.height, requestedFps = fps,
                    appliedFpsRange = "${range.lower}-${range.upper}", pixelRotationDegrees = rotation)
                info = selectedInfo
                glHandler.post {
                    guarded {
                        renderer = CameraGlRenderer(size.width, size.height, rotation)
                        val texture = renderer!!.cameraTexture
                        var notified = false
                        texture.setOnFrameAvailableListener({
                            guarded {
                                onCameraFrame()
                                if (!notified) {
                                    notified = true
                                    isReady = true
                                    onReady(selectedInfo)
                                }
                            }
                        }, glHandler)
                        cameraHandler.post { openDevice(selectedInfo, range) }
                    }
                }
            }
        }
        cameraHandler.postDelayed({
            if (!isReady && !closed) reportError("相机在15秒内没有输出RGB帧，请重新选择相机或帧率")
        }, 15_000)
    }

    @Suppress("MissingPermission", "DEPRECATION")
    private fun openDevice(selected: CameraInfo, fpsRange: Range<Int>) {
        guarded {
            deviceOpening = true
            manager.openCamera(selected.id, object : CameraDevice.StateCallback() {
                override fun onOpened(device: CameraDevice) {
                    deviceOpening = false
                    if (closed) { device.close(); return }
                    camera = device
                    val surface = renderer!!.cameraSurface
                    device.createCaptureSession(listOf(surface), object : CameraCaptureSession.StateCallback() {
                        override fun onConfigured(s: CameraCaptureSession) {
                            if (closed) { s.close(); return }
                            session = s
                            guarded {
                                val request = device.createCaptureRequest(CameraDevice.TEMPLATE_RECORD).apply {
                                    addTarget(surface)
                                    set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO)
                                    set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, fpsRange)
                                    set(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF)
                                    if (Build.VERSION.SDK_INT >= 31)
                                        set(CaptureRequest.SCALER_ROTATE_AND_CROP, CaptureRequest.SCALER_ROTATE_AND_CROP_NONE)
                                }.build()
                                s.setRepeatingRequest(request, object : CameraCaptureSession.CaptureCallback() {
                                    override fun onCaptureCompleted(s: CameraCaptureSession, req: CaptureRequest, result: TotalCaptureResult) {
                                        val timestamp = result.get(CaptureResult.SENSOR_TIMESTAMP) ?: return
                                        sensorMetadata[timestamp] = SensorMetadata(result.frameNumber,
                                            result.get(CaptureResult.SENSOR_EXPOSURE_TIME),
                                            result.get(CaptureResult.SENSOR_FRAME_DURATION),
                                            result.get(CaptureResult.SENSOR_SENSITIVITY))
                                        if (sensorMetadata.size > 600) {
                                            val cutoff = timestamp - 10_000_000_000L
                                            sensorMetadata.keys.removeAll { it < cutoff }
                                        }
                                    }
                                }, cameraHandler)
                            }
                        }
                        override fun onConfigureFailed(s: CameraCaptureSession) {
                            reportError("相机配置失败，请选择较低帧率或其他RGB相机")
                        }
                    }, cameraHandler)
                }
                override fun onDisconnected(device: CameraDevice) {
                    deviceOpening = false
                    isReady = false
                    device.close(); reportError("相机连接已断开，已写入的帧将保留")
                }
                override fun onError(device: CameraDevice, error: Int) {
                    deviceOpening = false
                    isReady = false
                    device.close(); reportError("相机错误 $error，已写入的帧将保留")
                }
                override fun onClosed(device: CameraDevice) {
                    deviceOpening = false
                    if (camera === device) camera = null
                    val callback = synchronized(this@CameraEngine) {
                        deviceCloseCompletion.also { deviceCloseCompletion = null }
                    }
                    callback?.invoke()
                }
            }, cameraHandler)
        }
    }

    fun setTarget(target: Target) {
        synchronized(targetHistory) {
            targetHistory[target.changedAtNs] = target
            while (targetHistory.size > 512) targetHistory.pollFirstEntry()
        }
        currentTarget = target
    }

    fun setCalibrationEnabled(enabled: Boolean, fromNs: Long = SystemClock.elapsedRealtimeNanos()) {
        // A frame exposed during a pause must not be accepted merely because
        // its GL/readback callback happens after the user resumes.
        calibrationAcceptFromNs = if (enabled) fromNs else Long.MAX_VALUE
        calibrationEnabled = enabled
    }

    /** Stop accepting JPEGs and finish every already queued JPEG callback.
     * Keep the destination archive open until onDrained runs. Closing the ZIP
     * before this barrier loses the last point's valid in-flight image.
     */
    fun finishCalibrationCapture(onDrained: () -> Unit) {
        setCalibrationEnabled(false)
        glHandler.post { jpegWorker.execute(onDrained) }
    }

    /** Creates and starts the encoder before entering the calibration/task UI. */
    fun prepareRecording(file: File, width: Int = info?.videoWidth ?: 1280,
                         height: Int = info?.videoHeight ?: 720, fps: Int = info?.requestedFps ?: 30,
                         onPrepared: () -> Unit = {}) {
        glHandler.post {
            guarded {
                check(isReady) { "相机尚未输出有效帧" }
                check(encoder == null) { "上一段编码器尚未关闭" }
                require(width > 0 && height > 0 && fps > 0)
                file.parentFile?.mkdirs()
                check(!file.exists()) { "输出视频已存在，拒绝覆盖" }
                recordFile = file
                frameCount = 0; submittedCount = 0; firstElapsed = null; lastElapsed = null
                lastSubmittedPts = -1; lastMuxedPts = -1; encoderEos = false; stopping = false
                recordingError = null
                trackIndex = -1; muxerStarted = false; inputMetadata.clear()
                muxer = MediaMuxer(file.absolutePath, MediaMuxer.OutputFormat.MUXER_OUTPUT_MPEG_4)
                val format = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, width, height).apply {
                    setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface)
                    setInteger(MediaFormat.KEY_BIT_RATE, max(2_000_000, width * height * fps / 5))
                    setInteger(MediaFormat.KEY_FRAME_RATE, fps)
                    setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
                    if (Build.VERSION.SDK_INT >= 29) setInteger(MediaFormat.KEY_MAX_B_FRAMES, 0)
                }
                encoder = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC).apply {
                    configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
                    encoderInput = createInputSurface()
                    start()
                }
                renderer!!.prepareEncoder(encoderInput!!, width, height)
                isPrepared = true
                glHandler.post(drainRunnable)
                onPrepared()
            }
        }
    }

    /** Fast trigger path: no device, file, or codec initialization here. */
    fun startRecording(durationNs: Long = 480_000_000_000L,
                       startNs: Long = SystemClock.elapsedRealtimeNanos()) {
        check(isPrepared && !isRecording) { "视频编码器尚未准备好" }
        require(durationNs > 0)
        synchronized(this) {
            recordStartNs = startNs; recordAcceptFromNs = startNs
            durationLimitNs = durationNs; pausedNs = 0
            pauseBeganNs = null; limitReported = false; isRecording = true
        }
    }

    fun pauseRecording(atNs: Long = SystemClock.elapsedRealtimeNanos()) {
        synchronized(this) { if (isRecording && pauseBeganNs == null) pauseBeganNs = atNs }
    }

    fun resumeRecording(atNs: Long = SystemClock.elapsedRealtimeNanos()) {
        synchronized(this) {
            pauseBeganNs?.let { pausedNs += max(0L, atNs - it) }
            recordAcceptFromNs = atNs
            pauseBeganNs = null
        }
    }

    fun stopRecording(endNs: Long = SystemClock.elapsedRealtimeNanos(), onFinished: (RecordingResult) -> Unit) {
        synchronized(this) {
            if (!isPrepared) { listener.onError("没有准备中的视频"); return }
            if (stopping) return
            val effectiveEnd = pauseBeganNs ?: endNs
            stopEndNs = if (isRecording) min(durationLimitNs, max(0L, effectiveEnd - recordStartNs - pausedNs)) else 0L
            isRecording = false
            isPrepared = false
            stopping = true
            stopCallback = onFinished
            stopDeadlineNs = SystemClock.elapsedRealtimeNanos() + 10_000_000_000L
        }
        glHandler.post {
            try {
                encoder?.signalEndOfInputStream()
                drainEncoder()
            } catch (error: Throwable) {
                reportError(error.message ?: "视频编码器不能正常结束", error)
                if (encoder != null) finishEncoder()
            }
        }
    }

    private fun onCameraFrame() {
        val gl = renderer ?: return
        gl.update()
        val sensorNs = gl.cameraTexture.timestamp
        if (sensorNs <= 0 || sensorNs <= lastSensorTimestamp) return
        lastSensorTimestamp = sensorNs
        val mono = SystemClock.elapsedRealtimeNanos()
        val unix = System.currentTimeMillis() * 1_000_000L
        val source = info!!.timestampSource
        val captureNs = if (source == "sensor_realtime_ns") sensorNs else mono
        val target = synchronized(targetHistory) {
            targetHistory.floorEntry(captureNs)?.value ?: Target(changedAtNs = captureNs)
        }
        val native = sensorMetadata[sensorNs]
        var frame = FrameMetadata(sensorNs, native?.frame ?: -1, mono, unix, captureNs,
            -1L, target, source, native?.exposure, native?.duration, native?.sensitivity)
        var recordFrame = false
        synchronized(this) {
            if (isRecording && pauseBeganNs == null && captureNs >= recordAcceptFromNs) {
                val elapsed = captureNs - recordStartNs - pausedNs
                if (elapsed >= durationLimitNs) {
                    if (!limitReported) { limitReported = true; listener.onRecordingLimitReached() }
                } else if (elapsed >= 0) {
                    frame = frame.copy(elapsedNs = elapsed)
                    recordFrame = true
                }
            }
        }
        if (recordFrame) {
            // The first image covers only the initial trigger-to-frame gap.
            val ptsUs = if (submittedCount == 0) 0L else frame.elapsedNs / 1_000L
            if (ptsUs <= lastSubmittedPts) throw IllegalStateException("视频帧时间戳不递增")
            if (inputMetadata.size > max(120, (info?.requestedFps ?: 30) * 4))
                throw IllegalStateException("视频编码速度不足，未写入帧不会伪造为已保存")
            frame = frame.copy(videoPresentationTimeUs = ptsUs)
            inputMetadata[ptsUs] = frame
            gl.drawEncoder(ptsUs * 1_000L)
            lastSubmittedPts = ptsUs
            submittedCount++
            drainEncoder()
        }
        val calibrationDue = calibrationEnabled && captureNs >= calibrationAcceptFromNs && target.id >= 0 &&
            (lastCalibrationNs == Long.MIN_VALUE || mono - lastCalibrationNs >= 1_000_000_000L / max(1, calibrationFps))
        val previewDue = previewFps > 0 && (lastPreviewNs == Long.MIN_VALUE ||
            mono - lastPreviewNs >= 1_000_000_000L / max(1, previewFps))
        if ((calibrationDue || previewDue) && jpegBusy.compareAndSet(false, true)) {
            try {
                val bitmap = gl.readBitmap()
                if (calibrationDue) lastCalibrationNs = mono
                if (previewDue) lastPreviewNs = mono
                val metadata = frame
                jpegWorker.execute {
                    try {
                        val bytes = ByteArrayOutputStream().use { stream ->
                            check(bitmap.compress(Bitmap.CompressFormat.JPEG, 90, stream))
                            stream.toByteArray()
                        }
                        val enriched = enrich(metadata)
                        if (calibrationDue) listener.onCalibrationFrame(bytes, enriched)
                        if (previewDue) listener.onPreview(bytes)
                    } catch (error: Throwable) { reportError("相机图像保存失败", error) }
                    finally { bitmap.recycle(); jpegBusy.set(false) }
                }
            } catch (error: Throwable) { jpegBusy.set(false); throw error }
        }
    }

    private fun enrich(frame: FrameMetadata): FrameMetadata {
        val native = sensorMetadata[frame.sensorTimestampNs] ?: return frame
        return frame.copy(cameraFrameNumber = native.frame, exposureTimeNs = native.exposure,
            sensorFrameDurationNs = native.duration, sensorSensitivity = native.sensitivity)
    }

    private fun drainEncoder() {
        val codec = encoder ?: return
        val bufferInfo = MediaCodec.BufferInfo()
        while (true) {
            val index = codec.dequeueOutputBuffer(bufferInfo, 0)
            when {
                index == MediaCodec.INFO_TRY_AGAIN_LATER -> break
                index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                    check(!muxerStarted) { "编码器在录制中改变了格式" }
                    trackIndex = muxer!!.addTrack(codec.outputFormat)
                    muxer!!.start(); muxerStarted = true
                }
                index >= 0 -> {
                    try {
                        if (bufferInfo.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) bufferInfo.size = 0
                        if (bufferInfo.size > 0) {
                            check(muxerStarted)
                            val metadata = inputMetadata.remove(bufferInfo.presentationTimeUs)
                                ?: throw IllegalStateException("编码帧缺少匹配的相机原生时间戳，拒绝输出错配CSV")
                            check(bufferInfo.presentationTimeUs > lastMuxedPts)
                            val buffer = codec.getOutputBuffer(index)!!
                            buffer.position(bufferInfo.offset); buffer.limit(bufferInfo.offset + bufferInfo.size)
                            muxer!!.writeSampleData(trackIndex, buffer, bufferInfo)
                            listener.onEncodedFrame(frameCount, enrich(metadata))
                            frameCount++
                            if (firstElapsed == null) firstElapsed = metadata.elapsedNs
                            lastElapsed = metadata.elapsedNs
                            lastMuxedPts = bufferInfo.presentationTimeUs
                        }
                        if (bufferInfo.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) encoderEos = true
                    } finally { codec.releaseOutputBuffer(index, false) }
                }
            }
        }
        if (stopping && (encoderEos || SystemClock.elapsedRealtimeNanos() > stopDeadlineNs)) {
            if (!encoderEos) reportError("编码器结束超时，已写入的视频帧会保留")
            finishEncoder()
        }
    }

    private fun finishEncoder() {
        val file = recordFile!!
        var failure: Throwable? = null
        var finalized = false
        var finalEndUs = stopEndNs / 1_000L
        try {
            if (muxerStarted && frameCount > 0) {
                // Android MediaMuxer explicitly supports an empty EOS sample to
                // specify the final image duration. This is not an extra frame.
                finalEndUs = RecordingBoundary.finalEndUs(stopEndNs,lastElapsed,lastMuxedPts,durationLimitNs)
                val end = MediaCodec.BufferInfo().apply {
                    set(0, 0, finalEndUs, MediaCodec.BUFFER_FLAG_END_OF_STREAM)
                }
                muxer!!.writeSampleData(trackIndex, ByteBuffer.allocateDirect(0), end)
                muxer!!.stop()
                finalized = true
            }
        } catch (error: Throwable) { failure = error }
        finally {
            renderer?.releaseEncoder()
            try { encoder?.stop() } catch (_: Exception) {}
            try { encoder?.release() } catch (_: Exception) {}
            try { encoderInput?.release() } catch (_: Exception) {}
            try { muxer?.release() } catch (_: Exception) {}
            encoder = null; encoderInput = null; muxer = null; muxerStarted = false
            isPrepared = false; stopping = false
            glHandler.removeCallbacks(drainRunnable)
        }
        if (frameCount == 0) file.delete()
        val result = RecordingResult(file, frameCount, finalEndUs * 1_000L, firstElapsed, lastElapsed,
            submittedCount, inputMetadata.size, info?.timestampSource ?: "unavailable",
            finalized, failure?.message ?: recordingError,stopEndNs)
        inputMetadata.clear()
        val callback = stopCallback
        stopCallback = null
        if (failure != null) reportError("视频封装未能完成，已保存文件保留以便恢复", failure)
        callback?.invoke(result)
    }

    /** onClosed runs only after both Camera2 and GL/codec resources are released.
     * Wait for it before opening a replacement camera during calibration retry.
     */
    fun close(onClosed: () -> Unit = {}) {
        synchronized(this) {
            if (closeComplete) { onClosed(); return }
            closeListeners.add(onClosed)
            if (closed) return
            closed = true
        }
        isReady = false; calibrationEnabled = false
        val remaining = AtomicInteger(2)
        fun partClosed() {
            if (remaining.decrementAndGet() != 0) return
            val listeners = synchronized(this) {
                closeComplete = true
                closeListeners.toList().also { closeListeners.clear() }
            }
            listeners.forEach { callback -> runCatching(callback) }
        }
        cameraHandler.post {
            try { session?.stopRepeating() } catch (_: Exception) {}
            try { session?.close() } catch (_: Exception) {}
            session = null
            val device = camera
            if (device == null && !deviceOpening) {
                cameraThread.quitSafely(); partClosed()
            } else {
                // CameraDevice.close() is asynchronous. Opening a replacement
                // before StateCallback.onClosed can keep displaying the old
                // camera or fail with CAMERA_IN_USE on tablet HALs.
                synchronized(this) {
                    deviceCloseCompletion = { cameraThread.quitSafely(); partClosed() }
                }
                try { device?.close() } catch (_: Exception) {
                    val callback = synchronized(this) {
                        deviceCloseCompletion.also { deviceCloseCompletion = null }
                    }
                    callback?.invoke()
                }
                cameraHandler.postDelayed({
                    val callback = synchronized(this) {
                        deviceCloseCompletion.also { deviceCloseCompletion = null }
                    }
                    callback?.invoke()
                }, 5_000)
            }
        }
        glHandler.post {
            try {
                if (encoder != null) {
                    if (isRecording) {
                        val end = pauseBeganNs ?: SystemClock.elapsedRealtimeNanos()
                        stopEndNs = min(durationLimitNs, max(0L, end - recordStartNs - pausedNs))
                    }
                    isRecording = false
                    try { encoder?.signalEndOfInputStream() } catch (_: Exception) {}
                    stopping = true
                    stopDeadlineNs = SystemClock.elapsedRealtimeNanos() + 2_000_000_000L
                    while (!encoderEos && SystemClock.elapsedRealtimeNanos() < stopDeadlineNs) {
                        try { drainEncoder() } catch (_: Exception) { break }
                        if (encoder == null) break
                        Thread.sleep(2)
                    }
                    if (encoder != null) finishEncoder()
                }
            } finally {
                try { renderer?.close() } catch (_: Exception) {}
                renderer = null
                // Do not announce closure while a JPEG callback still refers
                // to the old participant/archive. A replacement session may
                // safely bind its store only after this barrier completes.
                try { jpegWorker.execute { partClosed() } }
                catch (_: java.util.concurrent.RejectedExecutionException) { partClosed() }
                jpegWorker.shutdown()
                glThread.quitSafely()
            }
        }
    }

    private inline fun guarded(block: () -> Unit) {
        try { block() } catch (error: Throwable) {
            reportError(error.message ?: "相机处理失败", error)
        }
    }

    private fun reportError(message: String, error: Throwable? = null) {
        isReady = false
        if (recordingError == null) recordingError = message
        if (closed) return
        if (failureReported.compareAndSet(false, true)) listener.onError(message, error)
    }
}

/** One EGL context renders each Camera2 texture to an encoder or readback target.
 * No TextureView/ImageAnalysis callbacks are used to invent encoded frame rows.
 */
private class CameraGlRenderer(inputWidth: Int, inputHeight: Int, rotation: Int) {
    private val display = EGL14.eglGetDisplay(EGL14.EGL_DEFAULT_DISPLAY)
    private val config: EGLConfig
    private val context: EGLContext
    private val pbuffer: EGLSurface
    private var encoderSurface: EGLSurface = EGL14.EGL_NO_SURFACE
    private var encoderWidth = 0
    private var encoderHeight = 0
    private val width = if (rotation == 90 || rotation == 270) inputHeight else inputWidth
    private val height = if (rotation == 90 || rotation == 270) inputWidth else inputHeight
    private val texture: Int
    val cameraTexture: SurfaceTexture
    val cameraSurface: Surface
    private val program: Int
    private val transform = FloatArray(16)
    private val geometry = FloatArray(16)
    private val vertices: FloatBuffer = ByteBuffer.allocateDirect(16 * 4).order(ByteOrder.nativeOrder())
        .asFloatBuffer().apply { put(floatArrayOf(-1f,-1f,0f,0f, 1f,-1f,1f,0f, -1f,1f,0f,1f, 1f,1f,1f,1f)); position(0) }

    init {
        require(display != EGL14.EGL_NO_DISPLAY)
        check(EGL14.eglInitialize(display, IntArray(2), 0, IntArray(2), 0))
        val configs = arrayOfNulls<EGLConfig>(1)
        val count = IntArray(1)
        check(EGL14.eglChooseConfig(display, intArrayOf(
            EGL14.EGL_RED_SIZE,8,EGL14.EGL_GREEN_SIZE,8,EGL14.EGL_BLUE_SIZE,8,EGL14.EGL_ALPHA_SIZE,8,
            EGL14.EGL_RENDERABLE_TYPE,EGL14.EGL_OPENGL_ES2_BIT,EGL14.EGL_SURFACE_TYPE,
            EGL14.EGL_PBUFFER_BIT or EGL14.EGL_WINDOW_BIT,0x3142,1,EGL14.EGL_NONE),0,configs,0,1,count,0) && count[0] > 0)
        config = configs[0]!!
        context = EGL14.eglCreateContext(display, config, EGL14.EGL_NO_CONTEXT,
            intArrayOf(EGL14.EGL_CONTEXT_CLIENT_VERSION,2,EGL14.EGL_NONE),0)
        check(context != EGL14.EGL_NO_CONTEXT)
        pbuffer = EGL14.eglCreatePbufferSurface(display,config,intArrayOf(EGL14.EGL_WIDTH,width,EGL14.EGL_HEIGHT,height,EGL14.EGL_NONE),0)
        current(pbuffer)
        val ids = IntArray(1); GLES20.glGenTextures(1,ids,0); texture = ids[0]
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,texture)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,GLES20.GL_TEXTURE_MIN_FILTER,GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,GLES20.GL_TEXTURE_MAG_FILTER,GLES20.GL_LINEAR)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,GLES20.GL_TEXTURE_WRAP_S,GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,GLES20.GL_TEXTURE_WRAP_T,GLES20.GL_CLAMP_TO_EDGE)
        cameraTexture = SurfaceTexture(texture).apply { setDefaultBufferSize(inputWidth,inputHeight) }
        cameraSurface = Surface(cameraTexture)
        val vertex = shader(GLES20.GL_VERTEX_SHADER,"attribute vec4 position; attribute vec4 texcoord; uniform mat4 transform; uniform mat4 geometry; varying vec2 tc; void main(){gl_Position=geometry*position;tc=(transform*texcoord).xy;}")
        val fragment = shader(GLES20.GL_FRAGMENT_SHADER,"#extension GL_OES_EGL_image_external : require\nprecision mediump float; varying vec2 tc; uniform samplerExternalOES image; void main(){gl_FragColor=texture2D(image,tc);}")
        program = GLES20.glCreateProgram().also { GLES20.glAttachShader(it,vertex);GLES20.glAttachShader(it,fragment);GLES20.glLinkProgram(it) }
        val linked=IntArray(1);GLES20.glGetProgramiv(program,GLES20.GL_LINK_STATUS,linked,0)
        check(linked[0] != 0) { GLES20.glGetProgramInfoLog(program) }
        GLES20.glDeleteShader(vertex);GLES20.glDeleteShader(fragment)
        Matrix.setIdentityM(geometry,0)
        Matrix.rotateM(geometry,0,-rotation.toFloat(),0f,0f,1f)
    }

    fun update() {
        current(pbuffer)
        cameraTexture.updateTexImage()
        cameraTexture.getTransformMatrix(transform)
        CameraOrientation.rawCropTransform(transform, transform)
    }

    fun prepareEncoder(surface: Surface, width: Int, height: Int) {
        check(encoderSurface == EGL14.EGL_NO_SURFACE)
        encoderWidth=width;encoderHeight=height
        encoderSurface=EGL14.eglCreateWindowSurface(display,config,surface,intArrayOf(EGL14.EGL_NONE),0)
        check(encoderSurface != EGL14.EGL_NO_SURFACE)
    }

    fun drawEncoder(timeNs: Long) {
        current(encoderSurface);draw(encoderWidth,encoderHeight)
        check(EGLExt.eglPresentationTimeANDROID(display,encoderSurface,timeNs))
        check(EGL14.eglSwapBuffers(display,encoderSurface))
    }

    fun readBitmap(): Bitmap {
        current(pbuffer);draw(width,height)
        val pixels=ByteBuffer.allocateDirect(width*height*4).order(ByteOrder.nativeOrder())
        GLES20.glReadPixels(0,0,width,height,GLES20.GL_RGBA,GLES20.GL_UNSIGNED_BYTE,pixels)
        check(GLES20.glGetError() == GLES20.GL_NO_ERROR) { "相机帧回读失败" }
        // Android RGBA_8888 bitmap memory accepts GL_RGBA bytes directly.
        // Reverse whole rows rather than converting every channel in Kotlin.
        val rgba=ByteArray(width*height*4)
        val stride=width*4
        for(y in 0 until height) {
            pixels.position((height-1-y)*stride)
            pixels.get(rgba,y*stride,stride)
        }
        return Bitmap.createBitmap(width,height,Bitmap.Config.ARGB_8888).apply {
            copyPixelsFromBuffer(ByteBuffer.wrap(rgba))
        }
    }

    private fun draw(w: Int,h: Int) {
        GLES20.glViewport(0,0,w,h);GLES20.glUseProgram(program)
        GLES20.glClearColor(0f,0f,0f,1f);GLES20.glClear(GLES20.GL_COLOR_BUFFER_BIT)
        GLES20.glActiveTexture(GLES20.GL_TEXTURE0)
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES,texture)
        GLES20.glUniform1i(GLES20.glGetUniformLocation(program,"image"),0)
        GLES20.glUniformMatrix4fv(GLES20.glGetUniformLocation(program,"transform"),1,false,transform,0)
        GLES20.glUniformMatrix4fv(GLES20.glGetUniformLocation(program,"geometry"),1,false,geometry,0)
        val position=GLES20.glGetAttribLocation(program,"position")
        val coord=GLES20.glGetAttribLocation(program,"texcoord")
        vertices.position(0);GLES20.glVertexAttribPointer(position,2,GLES20.GL_FLOAT,false,16,vertices)
        vertices.position(2);GLES20.glVertexAttribPointer(coord,2,GLES20.GL_FLOAT,false,16,vertices)
        GLES20.glEnableVertexAttribArray(position);GLES20.glEnableVertexAttribArray(coord)
        GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP,0,4)
        GLES20.glDisableVertexAttribArray(position);GLES20.glDisableVertexAttribArray(coord)
    }

    private fun current(surface:EGLSurface) {
        check(EGL14.eglMakeCurrent(display,surface,surface,context)) { "无法切换相机图像处理上下文" }
    }

    fun releaseEncoder() {
        current(pbuffer)
        if(encoderSurface!=EGL14.EGL_NO_SURFACE) EGL14.eglDestroySurface(display,encoderSurface)
        encoderSurface=EGL14.EGL_NO_SURFACE
    }

    fun close() {
        releaseEncoder();cameraSurface.release();cameraTexture.release()
        GLES20.glDeleteProgram(program);GLES20.glDeleteTextures(1,intArrayOf(texture),0)
        EGL14.eglMakeCurrent(display,EGL14.EGL_NO_SURFACE,EGL14.EGL_NO_SURFACE,EGL14.EGL_NO_CONTEXT)
        EGL14.eglDestroySurface(display,pbuffer);EGL14.eglDestroyContext(display,context)
        EGL14.eglReleaseThread()
        // EGL_DEFAULT_DISPLAY is process-wide. HWUI/TextureView and Kivy's SDL
        // window can own other contexts on this display. eglTerminate() here
        // invalidates those contexts when changing cameras. Release only the
        // camera's surfaces/context; the Activity/SDL owns display lifetime.
    }

    private fun shader(kind:Int,code:String):Int {
        val shader=GLES20.glCreateShader(kind)
        GLES20.glShaderSource(shader,code);GLES20.glCompileShader(shader)
        val result=IntArray(1);GLES20.glGetShaderiv(shader,GLES20.GL_COMPILE_STATUS,result,0)
        check(result[0]!=0) { GLES20.glGetShaderInfoLog(shader) }
        return shader
    }
}
