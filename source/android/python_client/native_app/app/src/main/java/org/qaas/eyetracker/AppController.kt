package org.qaas.eyetracker

import android.app.Activity
import android.content.Context
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Matrix
import android.net.Uri
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.Surface
import android.view.TextureView
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.time.Instant
import java.util.UUID
import java.util.concurrent.Executors

/** Captures to the existing app-owned SessionStore. ZIP export is a separate user action. */
class AppController(private val activity: Activity) : CaptureHost {
    private val main = Handler(Looper.getMainLooper())
    private val io = Executors.newSingleThreadExecutor()
    @Volatile private var preview: TextureView? = null
    @Volatile private var previewTransform = CameraPreviewTransform.create(0, false)
    @Volatile private var previewBaseRotationDegrees = 0
    @Volatile private var previewCameraId = ""
    private val previewPreferences = activity.getSharedPreferences("qaas_camera_preview", Context.MODE_PRIVATE)
    val previewRotationDegrees: Int get() = previewTransform.rotationDegrees
    val previewMirrored: Boolean get() = previewTransform.mirrored
    @Volatile private var previewConsumer: ((ByteArray) -> Unit)? = null
    @Volatile private var externalPreviewEnabled = false
    @Volatile private var store: SessionStore? = null
    @Volatile private var settings = CaptureSettings()
    private var scheme = CaptureScheme()
    private var mode = "experiment"
    private var group = UUID.randomUUID().toString()
    private var engine: CameraEngine? = null
    @Volatile private var preparing: ((Result<Unit>) -> Unit)? = null
    @Volatile private var opening: ((Result<String>) -> Unit)? = null
    @Volatile private var calibrationActive = false
    @Volatile private var pausedAt: Long? = null
    @Volatile private var errorListener: ((String) -> Unit)? = null
    @Volatile private var finishingRecording = false
    private var target: CameraEngine.Target? = null
    private var triggerNs = 0L
    private var cumulativePausedNs = 0L
    private var trials = JSONArray()
    private var testPlan = JSONObject()
    private var lsl = LslMarkers(activity)
    private val errors = mutableListOf<String>()
    private var pendingPythonScheme: JSONObject? = null
    private var pendingPythonSettings: JSONObject? = null

    override fun setSessionSnapshots(scheme: JSONObject, settings: JSONObject) = setPythonSessionSnapshots(scheme, settings)

    @Synchronized fun setPythonSessionSnapshots(scheme: JSONObject, settings: JSONObject) {
        pendingPythonScheme = CaptureSnapshots.copy(scheme)
        // The state retains its remembered ZIP destination. A new acquisition
        // must not describe that destination as an automatic shared record root.
        pendingPythonSettings = CaptureSnapshots.copy(settings).apply {
            put("zip_export_root", optString("storage_root", ""))
            put("storage_root", "")
            put("storage_policy", "app_local_zip")
        }
    }

    private fun <T> complete(callback: (Result<T>) -> Unit, value: Result<T>) {
        main.post { callback(value) }
    }
    private fun work(callback: (Result<Unit>) -> Unit, body: () -> Unit) {
        io.execute { complete(callback, runCatching(body)) }
    }
    private fun createEngine(): CameraEngine = CameraEngine(activity, object : CameraEngine.Listener {
        override fun onEncodedFrame(videoIndex: Int, metadata: CameraEngine.FrameMetadata) {
            store?.appendEncodedFrame(videoIndex, metadata.sensorTimestampNs, metadata.captureTimeNs,
                metadata.utcTimestampNs, metadata.elapsedNs, metadata.target.id,
                metadata.target.xPhysical, metadata.target.yPhysical, metadata.target.labelValid)
        }
        override fun onCalibrationFrame(jpeg: ByteArray, metadata: CameraEngine.FrameMetadata) {
            if (pausedAt == null && calibrationActive) store?.appendCalibrationFrame(jpeg,
                metadata.sensorTimestampNs, metadata.captureTimeNs, metadata.utcTimestampNs,
                metadata.target.id, metadata.target.xPhysical, metadata.target.yPhysical,
                metadata.target.changedAtNs)
        }
        override fun onPreview(jpeg: ByteArray) {
            if (externalPreviewEnabled) runCatching { previewConsumer?.invoke(jpeg) }
            val view = preview ?: return
            if (!view.isAvailable || view.width <= 0 || view.height <= 0) return
            val bitmap = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size) ?: return
            try {
                val canvas = view.lockCanvas() ?: return
                try {
                    canvas.drawColor(Color.BLACK)
                    val adjustment = previewTransform
                    val displayed = CameraPreviewTransform.create(
                        previewBaseRotationDegrees + adjustment.rotationDegrees, adjustment.mirrored)
                    val matrix = Matrix().apply { setValues(displayed.matrixValues(
                        bitmap.width, bitmap.height, view.width, view.height)) }
                    canvas.drawBitmap(bitmap, matrix, null)
                } finally { view.unlockCanvasAndPost(canvas) }
            } finally { bitmap.recycle() }
        }
        override fun onError(message: String, error: Throwable?) {
            synchronized(errors) { errors.add(message) }
            val starting = preparing != null || opening != null
            preparing?.also { preparing = null; complete(it, Result.failure(error ?: IllegalStateException(message))) }
            opening?.also { opening = null; complete(it, Result.failure(error ?: IllegalStateException(message))) }
            if (!starting) main.post { errorListener?.invoke(message) }
        }
    })

    override fun listCameras(callback: (Result<List<CameraOption>>) -> Unit) {
        io.execute {
            val camera = engine ?: createEngine().also { engine = it }
            complete(callback, runCatching { camera.listCameras().sortedBy { !it.front }.map { info ->
                CameraOption(info.id, info.name, listOf(15, 24, 25, 30, 60).filter { fps -> info.fpsRanges.any { it.contains(fps) } })
            } })
        }
    }
    override fun bindPreview(preview: TextureView?) {
        this.preview = preview
        updatePreviewRate()
    }
    /** Display correction only. Original JPEG/video pixels and capture metadata are unchanged. */
    @Synchronized fun setPreviewTransform(rotation: Int, mirrored: Boolean, persist: Boolean = false) {
        val next = CameraPreviewTransform.create(rotation, mirrored)
        if (persist) {
            check(previewCameraId.isNotBlank()) { "请先打开相机预览" }
            previewPreferences.edit().putInt("rotation:$previewCameraId", next.rotationDegrees)
                .putBoolean("mirrored:$previewCameraId", next.mirrored).apply()
        }
        previewTransform = next
    }
    @Synchronized private fun restorePreviewTransform(cameraId: String) {
        previewCameraId = cameraId
        previewTransform = runCatching { CameraPreviewTransform.create(
            previewPreferences.getInt("rotation:$cameraId", 0),
            previewPreferences.getBoolean("mirrored:$cameraId", false))
        }.getOrDefault(CameraPreviewTransform.create(0, false))
    }
    fun setPreviewConsumer(consumer: ((ByteArray) -> Unit)?) { previewConsumer = consumer; updatePreviewRate() }
    fun setPreviewEnabled(enabled: Boolean) { externalPreviewEnabled = enabled; updatePreviewRate() }
    private fun updatePreviewRate() { engine?.previewFps = if (preview != null || (externalPreviewEnabled && previewConsumer != null)) 3 else 0 }
    fun cameraSnapshot(): JSONObject {
        val info = engine?.info ?: return JSONObject()
        return JSONObject().put("camera_id", info.id).put("name", info.name).put("front", info.front)
            .put("requested_fps", info.requestedFps).put("applied_fps_range", info.appliedFpsRange)
            .put("video_width", info.videoWidth).put("video_height", info.videoHeight)
            .put("sensor_orientation_degrees", info.sensorOrientation).put("display_rotation_degrees", rotation())
            .put("pixel_rotation_clockwise_degrees", info.pixelRotationDegrees)
            .put("preview_auto_correction_degrees", previewBaseRotationDegrees)
            .put("preview_extra_rotation_degrees", previewRotationDegrees).put("preview_mirrored", previewMirrored)
            .put("orientation_method", "unmirrored raw crop; sensor/display rotation applied once")
            .put("timestamp_source", info.timestampSource).put("ready", engine?.isReady == true)
    }
    fun sessionSnapshot(): JSONObject {
        val captured = store ?: return JSONObject()
        return synchronized(captured) {
            JSONObject().put("record_folder", captured.recordFolder.absolutePath)
                .put("metadata", CaptureSnapshots.copy(captured.metadata)).put("camera", cameraSnapshot())
        }
    }
    private fun rotation(): Int = when (activity.window.decorView.display?.rotation) {
        Surface.ROTATION_90 -> 90; Surface.ROTATION_180 -> 180; Surface.ROTATION_270 -> 270; else -> 0
    }
    private fun openCamera(id: String, fps: Int, ready: (CameraEngine) -> Unit) {
        val old = engine ?: createEngine().also { engine = it }
        val resolvedId = id.ifBlank { old.info?.id ?: old.listCameras().sortedBy { !it.front }.first().id }
        // Each preview opening restores its saved camera-specific correction;
        // changes made in a cancelled settings dialog are not carried forward.
        restorePreviewTransform(resolvedId)
        val oldInfo = old.info
        val uprightRotation = oldInfo?.let { CameraOrientation.clockwiseDegrees(it.sensorOrientation, rotation(), it.front) }
        val readyWithPreview = { camera: CameraEngine ->
            val info = camera.info!!
            previewBaseRotationDegrees = CameraOrientation.previewCorrectionDegrees(
                info.sensorOrientation, rotation(), info.front, info.pixelRotationDegrees)
            ready(camera)
        }
        if (old.isReady && oldInfo?.id == resolvedId && oldInfo.requestedFps == fps && oldInfo.pixelRotationDegrees == uprightRotation) { readyWithPreview(old); return }
        val next = {
            val camera = createEngine().also { engine = it; updatePreviewRate() }
            camera.open(resolvedId, fps, rotation()) { readyWithPreview(camera) }
        }
        old.close { next() }
    }
    override fun applyCamera(cameraId: String, fps: Int, callback: (Result<String>) -> Unit) {
        if (opening != null || preparing != null) {
            complete(callback, Result.failure(IllegalStateException("相机正在切换，请稍候")))
            return
        }
        opening = callback
        io.execute {
            try {
                openCamera(cameraId, fps) { camera ->
                    val done = {
                        opening = null
                        settings.cameraId = camera.info!!.id
                        settings.cameraFps = fps
                        updatePreviewRate()
                        complete(callback, Result.success("${camera.info?.name}  ${camera.info?.appliedFpsRange} Hz"))
                    }
                    val active = store
                    if (active != null && triggerNs == 0L && !camera.isPrepared) {
                        camera.prepareRecording(File(active.recordFolder, "camera.mp4"), onPrepared = done)
                    } else done()
                }
            } catch (e: Throwable) { opening = null; complete(callback, Result.failure(e)) }
        }
    }

    override fun prepareSession(participant: CaptureParticipant, scheme: CaptureScheme, settings: CaptureSettings,
        segmentIndex: Int, mode: String, callback: (Result<Unit>) -> Unit) {
        val originalScheme: JSONObject?
        val originalSettings: JSONObject?
        synchronized(this) {
            originalScheme = pendingPythonScheme; originalSettings = pendingPythonSettings
            pendingPythonScheme = null; pendingPythonSettings = null
        }
        this.settings = settings.copy(); this.scheme = scheme.copy(); this.mode = mode
        preview = null; externalPreviewEnabled = false; calibrationActive = false; pausedAt = null; cumulativePausedNs = 0L; triggerNs = 0L
        if (segmentIndex == 1) group = UUID.randomUUID().toString()
        trials = JSONArray(); testPlan = JSONObject()
        preparing = callback
        io.execute {
            try {
                participant.validate()
                val temporary = engine ?: createEngine().also { engine = it }
                val id = settings.cameraId.ifBlank { temporary.listCameras().sortedBy { !it.front }.first().id }
                openCamera(id, settings.cameraFps) { camera ->
                    try {
                        camera.previewFps = 0
                        val info = camera.info!!
                        val config = makeConfig(settings, scheme, info)
                        val person = participant.toJson()
                        val effectiveScheme = CaptureSnapshots.effectiveScheme(makeScheme(scheme, segmentIndex, mode), originalScheme)
                        val s = SessionStore(activity, person, effectiveScheme, config,
                            segmentIndex, if (mode == "experiment" && scheme.secondEnabled) 2 else 1, mode, group)
                        store = s
                        CaptureSnapshots.attach(s.metadata, originalScheme, originalSettings)
                        if (effectiveScheme.getString("background_mode") == "image") {
                            require(scheme.backgroundImageUri.isNotBlank()) { "请选择实验背景图片" }
                            val imageUri = Uri.parse(scheme.backgroundImageUri)
                            val image = when (imageUri.scheme) {
                                "content", "android.resource" -> activity.contentResolver.openInputStream(imageUri)
                                    ?.use { it.readBytes() } ?: error("不能读取实验图片")
                                "file" -> File(requireNotNull(imageUri.path) { "实验图片路径无效" }).readBytes()
                                null, "" -> File(scheme.backgroundImageUri).readBytes()
                                else -> error("实验图片路径无效，请重新导入")
                            }
                            s.setBackgroundImage(image)
                        }
                        s.saveState()
                        if (settings.lslEnabled) { lsl.open(); check(lsl.ready) { "LSL未能启动：${lsl.error}" } }
                        else lsl.close()
                        camera.prepareRecording(File(s.recordFolder, "camera.mp4")) {
                            preparing = null; complete(callback, Result.success(Unit))
                        }
                    } catch (e: Throwable) { preparing = null; complete(callback, Result.failure(e)) }
                }
            } catch (e: Throwable) { preparing = null; complete(callback, Result.failure(e)) }
        }
    }

    private fun makeConfig(s: CaptureSettings, p: CaptureScheme, camera: CameraEngine.CameraInfo): JSONObject {
        val metrics = activity.resources.displayMetrics
        val width = activity.window.decorView.width.takeIf { it > 0 } ?: metrics.widthPixels
        val height = activity.window.decorView.height.takeIf { it > 0 } ?: metrics.heightPixels
        val config = JSONObject().put("physical_width", width).put("physical_height", height)
            .put("logical_width", width / metrics.density.toDouble()).put("logical_height", height / metrics.density.toDouble())
            .put("dpr", metrics.density.toDouble()).put("screen_name", "${Build.MANUFACTURER} ${Build.MODEL}")
            .put("screen_width_mm", s.screenWidthMm).put("screen_height_mm", s.screenHeightMm)
            .put("camera_x_mm", 0).put("camera_y_mm", 10).put("fov_degrees", 60)
            .put("camera_index", camera.id.toIntOrNull() ?: 0).put("camera_device_id", camera.id)
            .put("camera_name", camera.name).put("camera_backend", "android_camera2")
            .put("camera_width", camera.videoWidth).put("camera_height", camera.videoHeight)
            .put("camera_fps", s.cameraFps).put("sampling_hz", s.cameraFps).put("sampling_schema_version", 2)
            .put("max_fps", true).put("calibration_range_px", 100).put("record_video", true).put("use_maml", true)
            .put("calibration_points", p.calibrationPoints).put("calibration_dwell_s", p.calibrationDwellS)
            .put("calibration_exclude_start_ms", p.calibrationExcludeStartMs).put("calibration_exclude_end_ms", p.calibrationExcludeEndMs)
            .put("view_distance_cm", 55).put("distance_mode", "estimated").put("camera_top_center", true)
            .put("screen_diagonal_in", 11.2).put("screen_resolution_source", "android_actual_window")
            .put("screen_physical_size_source", "Xiaomi Pad 8 official 11.2 inch diagonal; estimated rectangle")
            .put("configured_screen_resolution_px", JSONArray().put(s.screenWidthPx).put(s.screenHeightPx))
            .put("camera_timestamp_source", camera.timestampSource).put("camera_pixel_rotation_degrees", camera.pixelRotationDegrees)
            .put("camera_orientation_source", "unmirrored raw crop; sensor/display rotation applied once")
            .put("start_trigger", JSONObject().put("kind", s.startControl).put("key", s.startKeyCode))
        config.put("display_snapshot", JSONObject().put("name", "${Build.MANUFACTURER} ${Build.MODEL}")
            .put("manufacturer", Build.MANUFACTURER).put("model", Build.MODEL)
            .put("physical_resolution_px", JSONArray().put(width).put(height))
            .put("logical_resolution_px", JSONArray().put(width / metrics.density.toDouble()).put(height / metrics.density.toDouble()))
            .put("device_pixel_ratio", metrics.density.toDouble())
            .put("configured_size_mm", JSONArray().put(s.screenWidthMm).put(s.screenHeightMm))
            .put("configured_resolution_px", JSONArray().put(s.screenWidthPx).put(s.screenHeightPx)))
        return config
    }
    private fun makeScheme(p: CaptureScheme, segment: Int, mode: String): JSONObject = JSONObject()
        .put("id", if (mode == "test") "android-arrow" else "android-default").put("name", p.name)
        .put("mode", mode).put("duration_minutes", if (mode == "test") p.testMinutes else p.segmentSeconds(segment) / 60)
        .put("rest_minutes", p.restMinutes).put("experiment_protocol", if (p.secondEnabled) "two_part" else "single")
        .put("calibration_points", p.calibrationPoints).put("calibration_dwell_s", p.calibrationDwellS)
        .put("background_mode", if (p.backgroundImageUri.isBlank()) "solid" else "image").put("background_color", p.backgroundColor)
        .put("fixation_shape", "cross").put("fixation_color", "#000000").put("point_size", p.targetSizePx.toDouble())
        .put("origin", JSONObject().put("x", p.targetX).put("y", p.targetY))
        .put("points", JSONArray().put(JSONObject().put("x", p.targetX).put("y", p.targetY).put("seconds", p.segmentSeconds(segment))))

    override fun beginCalibration(stage: Int, pointCount: Int) {
        store!!.prepareCalibration(if (stage == 2 || stage == 4) "post" else "pre", pointCount)
        calibrationActive = true; target = null
        engine!!.setCalibrationEnabled(true)
    }
    override fun calibrationTarget(id: Int, x: Double, y: Double, eligible: Boolean) {
        val cfg = store!!.metadata.getJSONObject("config")
        val px = x * cfg.getInt("physical_width"); val py = y * cfg.getInt("physical_height")
        val previous = target
        val changed = previous == null || previous.id != id
        val at = if (changed) SystemClock.elapsedRealtimeNanos() else previous!!.changedAtNs
        target = CameraEngine.Target(id, px, py, eligible, at)
        if (changed && id >= 0) store!!.setCalibrationTarget(id, px, py, at)
        engine!!.setTarget(target!!)
    }
    override fun finishCalibration(callback: (Result<CalibrationQuality>) -> Unit) {
        engine!!.finishCalibrationCapture {
            calibrationActive = false
            io.execute {
                try {
                    val quality = store!!.finishCalibration()
                    complete(callback, Result.success(quality))
                } catch (e: Throwable) { complete(callback, Result.failure(e)) }
            }
        }
    }
    override fun startRecording(triggerElapsedRealtimeNs: Long, callback: (Result<Unit>) -> Unit) {
        runCatching {
            triggerNs = triggerElapsedRealtimeNs; cumulativePausedNs = 0L
            val unix = System.currentTimeMillis() * 1_000_000L - (SystemClock.elapsedRealtimeNanos() - triggerNs)
            val planned = if (mode == "test") 86_400.0 else scheme.segmentSeconds(store!!.segmentIndex)
            store!!.startRecording(triggerNs, unix, if (mode == "test") scheme.testMinutes * 60 else planned)
            engine!!.startRecording((planned * 1e9).toLong(), triggerNs)
        }.also { complete(callback, it) }
    }
    override fun recordTarget(id: Int, x: Double, y: Double, eligible: Boolean) {
        val cfg = store!!.metadata.getJSONObject("config")
        val px = x * cfg.getInt("physical_width"); val py = y * cfg.getInt("physical_height")
        store!!.setRecordTarget(id, px, py, eligible)
        val current = CameraEngine.Target(id, px, py, eligible)
        target = current
        engine!!.setTarget(current)
    }
    override fun finishRecording(reason: String, actualDurationS: Double, callback: (Result<Unit>) -> Unit) {
        val camera = engine ?: return complete(callback, Result.failure(IllegalStateException("相机未打开")))
        finishingRecording = true
        val end = pausedAt ?: SystemClock.elapsedRealtimeNanos()
        camera.stopRecording(end) { result ->
            io.execute {
                val saved = runCatching {
                    updateTestProtocol()
                    store!!.metadata.put("camera_timestamp_source", result.cameraTimestampSource)
                    store!!.metadata.put("recording_end_timing", JSONObject()
                        .put("requested_active_duration_ns",result.requestedDurationNs.toString())
                        .put("encoded_interval_end_ns",result.durationNs.toString())
                        .put("last_frame_elapsed_ns",result.lastElapsedNs?.toString() ?: JSONObject.NULL)
                        .put("container_end_extension_ns",(result.durationNs-result.requestedDurationNs).coerceAtLeast(0).toString())
                        .put("method","one EOS endpoint; original camera/frame timestamps unchanged"))
                    result.error?.let { store!!.metadata.put("video_write_error", it) }
                    store!!.metadata.put("recording_coverage", JSONObject().put("written_frames", result.frameCount)
                        .put("encoder_dropped_frames", result.encoderDroppedFrames).put("submitted_frames", result.submittedFrames))
                    val info = camera.info!!
                    store!!.setPausedDuration(cumulativePausedNs / 1e9)
                    store!!.finishRecording(reason, result.durationNs / 1e9, info.videoWidth, info.videoHeight)
                    if (!result.muxerFinalized || result.error != null) {
                        store!!.metadata.put("acquisition_state", "recording_failed")
                        store!!.saveState("recording_failed")
                        error(result.error ?: "视频封装未完成，已保留原始记录")
                    }
                }
                finishingRecording = false
                complete(callback, saved)
            }
        }
    }
    override fun pauseRecording() {
        if (pausedAt != null) return
        pausedAt = SystemClock.elapsedRealtimeNanos()
        engine?.setCalibrationEnabled(false)
        engine?.pauseRecording(pausedAt!!)
    }
    override fun resumeRecording() {
        val before = pausedAt ?: return
        val at = SystemClock.elapsedRealtimeNanos(); val delta = at - before
        cumulativePausedNs += delta
        target?.let { old ->
            val shifted = old.copy(changedAtNs = old.changedAtNs + delta)
            target = shifted; engine?.setTarget(shifted)
            if (calibrationActive && shifted.id >= 0) store?.setCalibrationTarget(shifted.id, shifted.xPhysical, shifted.yPhysical, shifted.changedAtNs)
        }
        engine?.resumeRecording(at); pausedAt = null
        engine?.setCalibrationEnabled(calibrationActive)
    }
    override fun appendTestTrial(trial: JSONObject) {
        if (trial.optString("kind") == "plan") testPlan = CaptureSnapshots.copy(trial)
        else {
            val t = CaptureSnapshots.copy(trial)
            t.put("start_s", t.optDouble("start_elapsed_s", 0.0)).put("end_s", t.optDouble("end_elapsed_s", 0.0))
                .put("answer", if (t.optString("response") == "space") "unseen" else t.optString("response"))
                .put("response_s", t.optDouble("response_elapsed_s", 0.0))
            if (t.optBoolean("correct")) {
                t.put("accepted_start_s", t.optDouble("label_start_elapsed_s", t.optDouble("start_s")))
                t.put("accepted_end_s", t.optDouble("label_end_elapsed_s", t.optDouble("end_s")))
            } else t.put("accepted_start_s", JSONObject.NULL).put("accepted_end_s", JSONObject.NULL)
            trials.put(t)
        }
        updateTestProtocol()
    }
    private fun updateTestProtocol() {
        if (mode != "test" || store == null) return
        var accepted = 0.0; var correct = 0
        val completedPlans = mutableSetOf<Int>()
        for (i in 0 until trials.length()) if (trials.getJSONObject(i).optBoolean("correct")) {
            val t = trials.getJSONObject(i)
            accepted += t.optDouble("label_end_elapsed_s", t.optDouble("end_s")) - t.optDouble("label_start_elapsed_s", t.optDouble("start_s"))
            correct++
            completedPlans.add(t.optInt("plan_index", i))
        }
        val fraction = if (accepted > 0) minOf(1.0, scheme.testMinutes * 60 / accepted) else 1.0
        val actualTrials = JSONArray()
        for (i in 0 until trials.length()) {
            val t = CaptureSnapshots.copy(trials.getJSONObject(i))
            if (t.optBoolean("correct")) {
                val start = t.optDouble("label_start_elapsed_s", t.optDouble("start_s"))
                val end = t.optDouble("label_end_elapsed_s", t.optDouble("end_s"))
                t.put("accepted_start_s", start).put("accepted_end_s", start + (end-start)*fraction)
            }
            actualTrials.put(t)
        }
        val planned = testPlan.optJSONArray("points") ?: JSONArray()
        val positions = JSONArray(); val pointIds = mutableSetOf<Int>()
        for (i in 0 until planned.length()) {
            val t = planned.getJSONObject(i); val id = t.optInt("point_id", t.optInt("target_id"))
            if (pointIds.add(id)) positions.put(JSONObject().put("point_id",id).put("x",t.getDouble("x")).put("y",t.getDouble("y")))
        }
        // The Python UI supplies the frozen PC-compatible plan. Preserve its
        // settings, including custom random-point/probe counts and flash time.
        val protocolSettings = CaptureSnapshots.copy(testPlan.optJSONObject("settings") ?: JSONObject())
        if (!protocolSettings.has("seed") && testPlan.has("seed")) protocolSettings.put("seed", testPlan.get("seed"))
        val fallbacks = JSONObject().put("version", 1).put("duration_s", scheme.testMinutes * 60).put("layout", scheme.testLayout)
            .put("calibration_points", scheme.calibrationPoints).put("random_points", 9).put("probe_min", 0).put("probe_max", 0)
            .put("seed", scheme.randomSeed).put("fixation_min_s", scheme.fixationMinS).put("fixation_max_s", scheme.fixationMaxS)
            .put("arrow_visible_s", scheme.arrowFlashS)
        fallbacks.keys().forEach { key -> if (!protocolSettings.has(key)) protocolSettings.put(key, fallbacks.get(key)) }
        protocolSettings.remove("arrow_lead_s")
        protocolSettings.put("transition_exclusion_s", scheme.testPointExcludeStartS)
        val payload = CaptureSnapshots.copy(testPlan).put("version", 1).put("layout", protocolSettings.getString("layout"))
            .put("coordinate_system", "screen_normalized_top_left").put("trials", actualTrials)
            .put("requested_valid_s", scheme.testMinutes * 60).put("collected_valid_s", minOf(accepted, scheme.testMinutes * 60))
            .put("correct_count", correct).put("attempted_count", trials.length())
            .put("completed", accepted + 1e-7 >= scheme.testMinutes * 60 && (0 until planned.length()).all { it in completedPlans })
            .put("arrow_visible_s", protocolSettings.getDouble("arrow_visible_s"))
            .put("arrow_lead_range_s", testPlan.optJSONArray("arrow_lead_range_s") ?: JSONArray().put(3.0).put(5.0))
            .put("planned_schedule", planned).put("positions", positions).put("point_count", positions.length())
            .put("seed", protocolSettings.get("seed")).put("required_correct_count", planned.length()).put("correct_fixation_s", accepted)
            .put("arrow_timing", "during_fixation").put("start_preview_s", scheme.nextPointPreviewS).put("between_trial_preview_s", scheme.nextPointPreviewS)
            .put("settings", protocolSettings)
        store!!.setTestProtocol(payload)
    }
    override fun marker(code: String, segmentIndex: Int, calibrationStage: Int, timestampNs: Long) {
        store?.recordEvent(code, timestampNs)
        if (settings.lslEnabled && !lsl.emit(code, timestampNs)) synchronized(errors) { errors.add("LSL发送失败：$code") }
    }
    override fun closeSession(reason: String) {
        closeSession(reason) { }
    }
    override fun closeSession(reason: String, callback: (Result<Unit>) -> Unit) {
        if (finishingRecording) {
            // The codec callback still owns the frame journal. Do not close its
            // writer before the last muxed frame and compact JSON are committed.
            main.postDelayed({ closeSession(reason, callback) }, 20)
            return
        }
        if (engine?.isRecording == true) {
            finishRecording(reason, 0.0) { recordingResult ->
                closeSession(reason) { closingResult ->
                    complete(callback, if (recordingResult.isFailure) recordingResult else closingResult)
                }
            }
            return
        }
        val captured = store
        val camera = engine
        calibrationActive = false; engine?.setCalibrationEnabled(false)
        externalPreviewEnabled = false; updatePreviewRate()
        io.execute {
            val result = runCatching<Unit> { captured?.cancelCalibration(); captured?.saveState(reason); captured?.closeOpenFiles() }
            val finished = {
                // A failed local save remains retryable; keep the original
                // attached until its persistent state is committed.
                if (result.isSuccess && store === captured) store = null
                lsl.close()
                complete(callback, result)
            }
            if (camera == null) finished() else camera.close { finished() }
        }
    }
    override fun setErrorListener(listener: ((String) -> Unit)?) { errorListener = listener }
    override fun history(): List<CaptureHistory> {
        val roots = (activity.getExternalFilesDirs(null).filterNotNull() + activity.filesDir)
            .map { File(it, "QAAS-Eyetracker") }.distinctBy { it.canonicalPath }
        return roots.asSequence().flatMap { it.walkTopDown() }
            .filter { it.name == "session.json" && it.parentFile?.name == "record" }.mapNotNull { file ->
            runCatching {
                val m = CaptureJson.parse(file.readText()); val p = m.getJSONObject("participant")
                val id = p.optString("participant_id").ifBlank { p.optString("id") }
                val key = p.optString("person_key").ifBlank { p.optString("personKey") }
                fun compatible(a:String,b:String) = a.isBlank() || b.isBlank() || a == b
                val group = if (compatible(p.optString("participant_id"),p.optString("id")) &&
                    compatible(p.optString("person_key"),p.optString("personKey")) &&
                    compatible(m.optString("experiment_session_id"),m.optString("session_group_id")))
                    m.optString("experiment_session_id").ifBlank { m.optString("session_group_id") } else ""
                CaptureHistory(p.optString("name"), id, m.optString("mode"),
                    if (m.optString("mode") == "test") m.optInt("test_index", 1) else m.optInt("segment_index", 1),
                    m.optString("created_local"), file.parentFile!!.absolutePath,
                    key, group, m.optInt("segment_count",1), m.optString("stop_reason"), m.optString("acquisition_state"))
            }.getOrNull()
        }.toList().sortedByDescending { it.startedAt }
    }
    override fun release() {
        preview = null; previewConsumer = null; externalPreviewEnabled = false; errorListener = null
        engine?.close(); lsl.close(); store?.closeOpenFiles(); io.shutdown()
    }
}
