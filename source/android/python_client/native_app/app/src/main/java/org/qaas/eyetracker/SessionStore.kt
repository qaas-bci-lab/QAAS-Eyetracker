package org.qaas.eyetracker

import android.content.Context
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.BufferedWriter
import java.math.BigDecimal
import java.security.MessageDigest
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.nio.file.AtomicMoveNotSupportedException
import java.time.OffsetDateTime
import java.util.Locale
import java.util.UUID
import java.util.zip.CRC32
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** Disk adapter for the existing Python compact_v1/deferred_rgb_v1 formats.
 * No inference, resampling or invented camera timestamps belong in acquisition.
 */
class SessionStore(
    context: Context,
    participant: JSONObject,
    scheme: JSONObject,
    config: JSONObject,
    val segmentIndex: Int,
    val segmentCount: Int,
    val mode: String,
    val sessionGroupId: String,
) {
    companion object {
        const val MODEL_ID = "affnet_mixed"
        const val MODEL_SHA = "0a909a1ce6d37a24509f273a8e3cfd062b98237d53fcbb125b5554cf445258f4"
        const val RUNTIME_SHA = "7b81c75dd11b9c6716f644e847687281636b9b8995dfbf324bf2c48613ca4946"
        val CAPTURE_COLUMNS = listOf(
            "capture_id", "timestamp_unix_ns", "monotonic_ns", "elapsed_s", "video_index",
            "target_id", "origin_x_physical", "origin_y_physical", "label_valid",
            "camera_timestamp", "camera_timestamp_source", "camera_timestamp_end", "camera_timestamp_unit",
        )

        private fun sha(bytes: ByteArray): String = MessageDigest.getInstance("SHA-256")
            .digest(bytes).joinToString("") { "%02x".format(it.toInt() and 255) }

        /** Match Python canonical JSON, including its float exponent spelling.
         * Integral-valued floating numbers are normalized to JSON integers in
         * BOTH saved JSON and hashed JSON, so round-tripping cannot change SHA.
         */
        fun canonical(value: Any?): String = when (value) {
            null, JSONObject.NULL -> "null"
            is JSONObject -> value.keys().asSequence().toList().sorted().joinToString(",", "{", "}") {
                jsonQuote(it) + ":" + canonical(value.get(it))
            }
            is JSONArray -> (0 until value.length()).joinToString(",", "[", "]") { canonical(value.get(it)) }
            is Boolean -> value.toString()
            is Number -> canonicalNumber(value)
            is String -> jsonQuote(value)
            else -> error("Unsupported JSON value: ${value.javaClass.name}")
        }

        private fun jsonQuote(value: String): String = buildString {
            append('"')
            for (character in value) when (character) {
                '"' -> append("\\\"")
                '\\' -> append("\\\\")
                '\b' -> append("\\b")
                '\u000C' -> append("\\f")
                '\n' -> append("\\n")
                '\r' -> append("\\r")
                '\t' -> append("\\t")
                else -> if (character.code < 0x20) append("\\u%04x".format(Locale.US, character.code))
                    else append(character)
            }
            append('"')
        }

        private fun canonicalNumber(value: Number): String {
            if (value is Byte || value is Short || value is Int || value is Long) return value.toString()
            val number = value.toDouble()
            require(number.isFinite()) { "Non-finite values cannot be saved as JSON" }
            if (number == 0.0) return "0"
            val decimal = BigDecimal(value.toString()).stripTrailingZeros()
            if (decimal.scale() <= 0) return decimal.toPlainString()
            val magnitude = kotlin.math.abs(number)
            if (magnitude >= 0.0001 && magnitude < 1.0e16) return decimal.toPlainString()
            val exponent = decimal.precision() - decimal.scale() - 1
            val mantissa = decimal.movePointLeft(exponent).stripTrailingZeros().toPlainString()
            return mantissa + "e" + (if (exponent >= 0) "+" else "-") +
                kotlin.math.abs(exponent).toString().padStart(2, '0')
        }

        // Keep this helper local so the standalone store JVM verifier remains
        // independent of Android's UI bridge and its snapshot helper.
        private fun copy(value: JSONObject): JSONObject = JSONObject().apply {
            value.keys().forEach { key -> put(key, copyValue(value.get(key))) }
        }

        private fun copyValue(value: Any?): Any? = when (value) {
            is JSONObject -> copy(value)
            is JSONArray -> JSONArray().apply {
                for (index in 0 until value.length()) put(copyValue(value.get(index)))
            }
            else -> value
        }

        private fun jsonArray(values: Iterable<Any?>): JSONArray = JSONArray().apply {
            values.forEach { put(it ?: JSONObject.NULL) }
        }

        private fun atomicJson(path: File, value: JSONObject) {
            path.parentFile?.mkdirs()
            val pending = File(path.parentFile, path.name + ".partial")
            FileOutputStream(pending).use { stream ->
                stream.write(canonical(value).toByteArray(Charsets.UTF_8))
                stream.fd.sync()
            }
            val written = pending.readText()
            // A raw read-back comparison also verifies U64 seed tokens exactly;
            // Android's JSON parser alone would round them through Double.
            require(written == canonical(value) && runCatching { JSONObject(written) }.isSuccess) {
                "Metadata verification failed"
            }
            replaceFile(pending, path)
        }

        private fun replaceFile(source: File, destination: File) {
            try {
                Files.move(source.toPath(), destination.toPath(),
                    StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
            } catch (_: AtomicMoveNotSupportedException) {
                Files.move(source.toPath(), destination.toPath(), StandardCopyOption.REPLACE_EXISTING)
            }
        }

        private fun safeParticipant(value: String): String {
            require(value.isNotBlank()) { "请填写人员编号" }
            val cleaned = value.replace(Regex("[<>:\"/\\\\|?*\\x00-\\x1f]"), "_").trimEnd(' ', '.')
            val reserved = Regex("(?i)^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])$")
            val safe = if (reserved.matches(cleaned)) "_$cleaned" else cleaned
            return if (safe.isBlank() || safe != value || safe.length > 100)
                (safe.take(80).ifBlank { "participant" }) + "_" + sha(value.toByteArray()).take(10)
            else safe
        }
    }

    private val person = copy(participant)
    private val capturedConfig = copy(config)
    private val capturedScheme = copy(scheme)
    val rootDirectory = File(context.getExternalFilesDir(null) ?: context.filesDir, "QAAS-Eyetracker")
    val participantDirectory: File
    val experimentDirectory: File
    val recordFolder: File
    val testIndex: Int?
    val metadata: JSONObject
    private var activeCalibration: CalibrationArchive? = null
    private val timeline = JSONArray()
    private var triggerMonoNs = 0L
    private var triggerUnixNs = 0L
    private var recordStarted = false
    private var recordFinished = false
    private var triggerCheckpointSaved = false
    private var captureCsv: BufferedWriter? = null
    private var targetId = -1
    private var targetX = Double.NaN
    private var targetY = Double.NaN
    private var targetEligible = false
    private var firstFrameMono: Long? = null
    private var lastFrameMono: Long? = null
    private var firstFrameElapsed: Double? = null
    private var lastFrameElapsed: Double? = null
    private var lastSensorNs = -1L
    private var lastFrameHostNs = -1L

    init {
        require(mode in listOf("experiment", "test"))
        require(segmentCount in 1..2 && segmentIndex in 1..segmentCount)
        require(sessionGroupId.isNotBlank())
        require(capturedConfig.optInt("camera_fps", 30) in 1..240)
        for (key in listOf("physical_width", "physical_height", "screen_width_mm", "screen_height_mm")) {
            require(capturedConfig.optDouble(key).let { it.isFinite() && it > 0 }) { "屏幕参数无效: $key" }
        }
        val identifier = person.optString("participant_id").ifBlank { person.optString("id") }
        require(identifier.isNotBlank()) { "请填写人员编号" }
        person.put("participant_id", identifier)
        participantDirectory = File(rootDirectory, safeParticipant(identifier)).apply { mkdirs() }
        val run = sha(sessionGroupId.toByteArray()).take(12)
        if (mode == "experiment") {
            val primary = File(participantDirectory, "experiment_1")
            if (segmentIndex == 1 && primary.mkdir()) File(primary, ".run_id").writeText(run, Charsets.US_ASCII)
            val marker = File(primary, ".run_id")
            val suffix = if (marker.isFile && marker.readText(Charsets.US_ASCII) == run) "" else "_$run"
            experimentDirectory = File(participantDirectory, "experiment_$segmentIndex$suffix").apply { mkdirs() }
            testIndex = null
            File(experimentDirectory, "processed").mkdirs()
        } else {
            val regex = Regex("test([1-9][0-9]*)", RegexOption.IGNORE_CASE)
            var next = (participantDirectory.listFiles()?.mapNotNull {
                regex.matchEntire(it.name)?.groupValues?.get(1)?.toIntOrNull()
            }?.maxOrNull() ?: 0) + 1
            var chosen: File
            while (true) {
                chosen = File(participantDirectory, "test$next")
                if (chosen.mkdir()) break
                next++
            }
            experimentDirectory = chosen
            testIndex = next
        }
        recordFolder = File(experimentDirectory, "record")
        check(recordFolder.mkdir()) { "记录目录已存在，不能覆盖已有数据" }
        // Header/open costs belong to preparation, never the formal trigger.
        captureCsv = File(recordFolder, "capture.csv").bufferedWriter(Charsets.UTF_8).apply {
            write("\uFEFF" + CAPTURE_COLUMNS.joinToString(",") + "\r\n")
            flush()
        }
        val calibrationId = UUID.randomUUID().toString().replace("-", "")
        val origin = capturedScheme.optJSONObject("origin") ?: JSONObject().put("x", .5).put("y", .5)
        val planned = capturedScheme.optDouble("duration_minutes", 8.0) * 60.0
        val background = capturedScheme.optString("background_color", "#FFFFFF")
        metadata = JSONObject()
            .put("version", 2).put("scheme", capturedScheme).put("schemeid", capturedScheme.optString("id", "default"))
            .put("sampling_schema_version", 2).put("sampling_hz", capturedConfig.optInt("camera_fps", 30))
            .put("participant", person).put("config", capturedConfig)
            .put("model_id", MODEL_ID).put("model_sha256", MODEL_SHA)
            .put("calibration_id", calibrationId).put("created_local", OffsetDateTime.now().toString())
            .put("mode", mode).put("protocol_version", 3).put("recording_protocol_version", 3)
            .put("image_path", "").put("stimulus_sha256", JSONObject.NULL)
            .put("planned_duration_s", planned).put("actual_duration_s", 0)
            .put("acquisition_state", "calibration_only").put("origin", copy(origin))
            .put("points", capturedScheme.optJSONArray("points") ?: JSONArray().put(copy(origin).put("seconds", planned)))
            .put("background_mode", capturedScheme.optString("background_mode", "solid"))
            .put("background_color", background).put("background_image_matte", "#151515")
            .put("fixation_enabled", true).put("assume_fixation", mode == "test")
            .put("transition_exclusion_s", capturedScheme.optDouble("transition_exclusion_s", 0.0))
            .put("direction_task_enabled", false).put("delete_raw_after_analysis", false)
            .put("processing", JSONObject().put("mode", "deferred").put("retain_raw_rgb", true))
            .put("coordinates", "Acquisition-display local pixels; logical=physical/DPR; delta=prediction-reference, signed")
            .put("inference_mode", "offline after acquisition; raw RGB only")
            .put("events", JSONArray())
            .put("calibration", JSONObject.NULL)
        val environment = JSONObject().put("version", 1)
            .put("display", copy(capturedConfig.optJSONObject("display_snapshot") ?: JSONObject()))
            .put("camera", JSONObject()
                .put("name", capturedConfig.optString("camera_name", "Android camera"))
                .put("device_id", capturedConfig.optString("camera_device_id", ""))
                .put("requested_fps", capturedConfig.optInt("camera_fps", 30))
                .put("camera_top_center", capturedConfig.optBoolean("camera_top_center", true))
                .put("camera_x_mm", capturedConfig.optDouble("camera_x_mm", 0.0))
                .put("camera_y_mm", capturedConfig.optDouble("camera_y_mm", 10.0))
                .put("distance_mode", capturedConfig.optString("distance_mode", "estimated"))
                .put("view_distance_cm", capturedConfig.optDouble("view_distance_cm", 55.0)))
        metadata.put("acquisition_environment", environment)
        if (mode == "experiment") metadata.put("storage_layout", "compact_v1")
            .put("directory_layout", "participant_v2").put("experiment_layout", "paired_v1")
            .put("experiment_session_id", sessionGroupId).put("segment_index", segmentIndex)
            .put("segment_count", segmentCount)
            .put("rest_duration_s", capturedScheme.optDouble("rest_minutes", 15.0) * 60.0)
        else metadata.put("directory_layout", "participant_test_v1").put("test_index", testIndex)
            .put("test_session_id", sessionGroupId)
        atomicJson(File(recordFolder, "session.json"), metadata)
    }

    /** Positions passed to this adapter are always acquisition physical pixels. */
    @Synchronized fun setRecordTarget(id: Int, xPx: Double, yPx: Double, eligible: Boolean) {
        targetId = id
        targetX = xPx
        targetY = yPx
        targetEligible = eligible
    }

    @Synchronized fun prepareCalibration(role: String, pointCount: Int = capturedConfig.optInt("calibration_points", 9)) {
        require(role == "pre" || role == "post")
        require(pointCount == 5 || pointCount == 9)
        check(activeCalibration == null) { "已有校准正在采集" }
        val folder: File
        val bound: JSONObject
        if (role == "post") {
            folder = File(recordFolder, "post_calibration").apply { mkdirs() }
            bound = JSONObject().put("mode", "calibration").put("model_id", MODEL_ID)
                .put("participant", copy(person)).put("config", copy(capturedConfig))
                .put("calibration_id", metadata.getString("calibration_id") + "_post_" + UUID.randomUUID().toString())
                .put("calibration_role", "post").put("segment_folder", recordFolder.name)
                .put("experiment_session_id", sessionGroupId).put("segment_index", segmentIndex)
                .put("segment_count", segmentCount)
        } else {
            folder = recordFolder
            bound = metadata
        }
        val raw = File(folder, "calibration_raw").apply { mkdirs() }
        val pending = File(raw, "frames.zip.partial")
        activeCalibration = CalibrationArchive(role, folder, bound, pointCount,
            pending, ZipOutputStream(FileOutputStream(pending)))
    }

    @Synchronized fun setCalibrationTarget(id: Int, xPx: Double, yPx: Double, startedMonoNs: Long) {
        val archive = activeCalibration ?: error("校准尚未开始")
        require(id in 0 until archive.count && xPx.isFinite() && yPx.isFinite())
        archive.currentId = id
        archive.currentTarget = JSONArray().put(xPx).put(yPx)
        archive.targetStartedNs = startedMonoNs
        archive.targets[id] = JSONObject().put("target_id", id).put("target", archive.currentTarget)
    }

    @Synchronized fun appendCalibrationFrame(jpeg: ByteArray, sensorNs: Long,
        hostMonoNs: Long, hostUnixNs: Long, frameTargetId: Int? = null,
        frameTargetX: Double? = null, frameTargetY: Double? = null,
        frameTargetStartedNs: Long? = null): Boolean {
        val archive = activeCalibration ?: return false
        val id = frameTargetId ?: archive.currentId
        val point = if (frameTargetX != null && frameTargetY != null)
            JSONArray().put(frameTargetX).put(frameTargetY) else archive.currentTarget
        val startedNs = frameTargetStartedNs ?: archive.targetStartedNs
        if (id !in 0 until archive.count || hostMonoNs <= archive.lastMonoNs) return false
        val dwell = capturedConfig.optDouble("calibration_dwell_s", 2.0)
        val begin = capturedConfig.optDouble("calibration_exclude_start_ms", 500.0) / 1000.0
        val end = dwell - capturedConfig.optDouble("calibration_exclude_end_ms", 0.0) / 1000.0
        val age = (hostMonoNs - startedNs) / 1e9
        if (age < begin || age >= end) return false
        require(jpeg.isNotEmpty() && jpeg.size <= 16 * 1024 * 1024) { "校准图像大小无效" }
        require(archive.frames.length() < 20_000 && archive.bytes + jpeg.size <= 512L * 1024 * 1024) {
            "校准素材超出容量限制"
        }
        require(jpeg.size > 3 && (jpeg[0].toInt() and 255) == 255 && (jpeg[1].toInt() and 255) == 216) {
            "校准图片必须为JPEG"
        }
        val filename = "frames/%06d.jpg".format(Locale.US, archive.frames.length())
        val crc = CRC32().apply { update(jpeg) }
        val entry = ZipEntry(filename).apply {
            method = ZipEntry.STORED; size = jpeg.size.toLong(); compressedSize = size; this.crc = crc.value
        }
        archive.zip.putNextEntry(entry)
        archive.zip.write(jpeg)
        archive.zip.closeEntry()
        archive.frames.put(JSONObject().put("name", filename).put("sha256", sha(jpeg))
            .put("byte_size", jpeg.size).put("monotonic_ns", hostMonoNs.toString())
            .put("timestamp_unix_ns", hostUnixNs.toString()).put("target_id", id)
            .put("target", point).put("target_started_monotonic_s", startedNs / 1e9)
            .put("captured_offset_s", age).put("camera_timestamp", sensorNs.toString())
            .put("camera_timestamp_source", "android_camera2_sensor_timestamp")
            .put("camera_timestamp_end", "").put("camera_timestamp_unit", "ns"))
        archive.bytes += jpeg.size
        archive.lastMonoNs = hostMonoNs
        archive.counts[id]++
        return true
    }

    @Synchronized fun finishCalibration(): CalibrationQuality {
        val archive = activeCalibration ?: error("校准尚未开始")
        activeCalibration = null
        archive.zip.close()
        val enough = archive.targets.size == archive.count && archive.counts.all { it >= 5 }
        val dwell = capturedConfig.optDouble("calibration_dwell_s", 2.0)
        val begin = capturedConfig.optDouble("calibration_exclude_start_ms", 500.0) / 1000.0
        val end = dwell - capturedConfig.optDouble("calibration_exclude_end_ms", 0.0) / 1000.0
        val counts = JSONObject().apply { archive.counts.forEachIndexed { index, count -> put(index.toString(), count) } }
        val manifest = JSONObject().put("protocol", "deferred_rgb_v1").put("version", 1)
            .put("status", if (enough) "captured" else "interrupted")
            .put("binding_sha256", bindingHash(archive.boundMetadata)).put("model_id", MODEL_ID)
            .put("model_sha256", MODEL_SHA).put("runtime_sha256", RUNTIME_SHA)
            .put("target_count", archive.count).put("targets", jsonArray(archive.targets.toSortedMap().values))
            .put("target_dwell_s", dwell).put("capture_window_s", JSONArray().put(begin).put(end))
            .put("frame_interval_ns", kotlin.math.round(1e9 / capturedConfig.optInt("camera_fps", 30)).toLong())
            .put("frame_count", archive.frames.length()).put("frame_bytes", archive.bytes).put("counts", counts)
            .put("archive", "frames.zip").put("frames", archive.frames).put("stop_reason", JSONObject.NULL)
        val finalArchive = File(archive.folder, "calibration_raw/frames.zip")
        replaceFile(archive.pending, finalArchive)
        val summary = JSONObject().put("protocol", "deferred_rgb_v1")
            .put("status", if (enough) "pending" else "incomplete")
            .put("target_count", archive.count).put("valid_frames", JSONObject.NULL)
            .put("captured_frames", archive.frames.length()).put("model_sha256", MODEL_SHA)
            .put("runtime_sha256", RUNTIME_SHA).put("affine", JSONObject.NULL).put("head_adapted", false)
            .put("capture_window_s", JSONArray().put(begin).put(end)).put("target_dwell_s", dwell)
            .put("exclude_start_ms", begin * 1000).put("exclude_end_ms", (dwell - end) * 1000)
            .put("raw_manifest", manifest)
            .put("raw_manifest_sha256", sha(canonical(manifest).toByteArray(Charsets.UTF_8)))
        archive.boundMetadata.put("calibration", summary)
        archive.boundMetadata.put("acquisition_state", if (enough) "awaiting_start" else "calibration_only")
        atomicJson(File(archive.folder, "session.json"), archive.boundMetadata)
        if (archive.role == "post") {
            metadata.put("post_calibration", copy(summary).put("material_folder", "post_calibration"))
            atomicJson(File(recordFolder, "session.json"), metadata)
        }
        return CalibrationQuality(enough,
            if (enough) "" else "部分校准点有效图像不足，请检查摄像头后重新校准", archive.counts.toList())
    }

    @Synchronized fun cancelCalibration() {
        activeCalibration?.let { archive ->
            runCatching { archive.zip.close() }
            archive.pending.delete()
        }
        activeCalibration = null
    }

    @Synchronized fun startRecording(triggerMonoNs: Long, triggerUnixNs: Long, plannedDurationS: Double) {
        require(triggerMonoNs > 0 && triggerUnixNs > 0 && plannedDurationS > 0 && plannedDurationS.isFinite())
        check(!recordStarted && activeCalibration == null)
        if (capturedConfig.optInt("calibration_points", 9) > 0) check(
            metadata.optJSONObject("calibration")?.optString("status") == "pending") {
            "请先完成校准"
        }
        this.triggerMonoNs = triggerMonoNs
        this.triggerUnixNs = triggerUnixNs
        metadata.put("formal_trigger_monotonic_ns", triggerMonoNs.toString())
            .put("formal_trigger_unix_ns", triggerUnixNs.toString())
            .put("planned_duration_s", plannedDurationS).put("acquisition_state", "recording")
        if (mode == "experiment") metadata.put("formal_timing_version", 1)
        recordStarted = true
    }

    @Synchronized fun appendEncodedFrame(index: Int, sensorNs: Long, hostMonoNs: Long,
        hostUnixNs: Long, elapsedNs: Long, frameTargetId: Int? = null,
        frameTargetX: Double? = null, frameTargetY: Double? = null,
        frameLabelEligible: Boolean? = null) {
        check(recordStarted && !recordFinished)
        require(index == timeline.length()) { "视频帧索引不连续，拒绝保存错误时间映射" }
        require(sensorNs > lastSensorNs && hostMonoNs > lastFrameHostNs && elapsedNs >= 0) {
            "相机帧时间不连续"
        }
        val elapsed = elapsedNs / 1e9
        require(mode != "experiment" || elapsed < metadata.getDouble("planned_duration_s")) {
            "编码帧超出正式实验区间"
        }
        val id = frameTargetId ?: targetId
        val x = frameTargetX ?: targetX
        val y = frameTargetY ?: targetY
        val valid = metadata.optBoolean("assume_fixation", false) && (frameLabelEligible ?: targetEligible) && id >= 0
        val row = listOf(sensorNs.toString(), hostUnixNs.toString(), hostMonoNs.toString(),
            elapsed.toString(), index.toString(), id.toString(),
            if (x.isFinite()) x.toString() else "NaN",
            if (y.isFinite()) y.toString() else "NaN", if (valid) "1" else "0",
            sensorNs.toString(), "android_camera2_sensor_timestamp", "", "ns")
        timeline.put(jsonArray(row))
        captureCsv?.apply {
            write(row.joinToString(",") { cell ->
                if (cell.any { it == ',' || it == '"' || it == '\r' || it == '\n' })
                    "\"" + cell.replace("\"", "\"\"") + "\"" else cell
            } + "\r\n")
            if (timeline.length() % capturedConfig.optInt("camera_fps", 30).coerceAtLeast(1) == 0) flush()
        }
        if (!triggerCheckpointSaved && timeline.length() >= capturedConfig.optInt("camera_fps", 30)) {
            atomicJson(File(recordFolder, "session.json"), metadata)
            triggerCheckpointSaved = true
        }
        if (firstFrameMono == null) { firstFrameMono = hostMonoNs; firstFrameElapsed = elapsed }
        lastFrameMono = hostMonoNs
        lastFrameElapsed = elapsed
        lastSensorNs = sensorNs
        lastFrameHostNs = hostMonoNs
    }

    @Synchronized fun setTestProtocol(payload: JSONObject) {
        check(mode == "test")
        metadata.put("test_protocol", copy(payload))
    }

    @Synchronized fun setBackgroundImage(bytes: ByteArray, filename: String = "stimulus.png") {
        require(filename == File(filename).name && !filename.contains(".."))
        check(!recordStarted)
        File(recordFolder, filename).writeBytes(bytes)
        metadata.put("image_path", filename).put("stimulus_sha256", sha(bytes)).put("background_mode", "image")
        atomicJson(File(recordFolder, "session.json"), metadata)
    }

    @Synchronized fun recordEvent(code: String, monoNs: Long) {
        metadata.getJSONArray("events").put(JSONObject().put("code", code)
            .put("monotonic_ns", monoNs.toString()).put("segment_index", segmentIndex))
    }

    @Synchronized fun finishRecording(reason: String, actualDurationS: Double,
        videoWidth: Int, videoHeight: Int) {
        check(recordStarted && !recordFinished && activeCalibration == null)
        require(actualDurationS.isFinite() && actualDurationS >= 0)
        val duration = if (mode == "experiment") minOf(actualDurationS,
            metadata.getDouble("planned_duration_s")) else actualDurationS
        check(timeline.length() > 0 && File(recordFolder, "camera.mp4").isFile) { "没有保存有效视频帧" }
        check((lastFrameElapsed ?: 0.0) < duration) { "视频末帧超出实际实验时间" }
        captureCsv?.close()
        captureCsv = null
        if (mode == "test") finalizeArrowLabels()
        metadata.put("capture_timeline", JSONObject().put("columns", jsonArray(CAPTURE_COLUMNS)).put("rows", timeline))
            .put("actual_duration_s", duration).put("stop_reason", reason)
            .put("recorded_frames", timeline.length()).put("acquisition_state", "recorded")
            .put("recording_coverage", JSONObject().put("formal_frames", timeline.length())
                .put("written_frames", timeline.length()).put("first_elapsed_s", firstFrameElapsed)
                .put("last_elapsed_s", lastFrameElapsed))
            .put("camera_recording", JSONObject().put("width", videoWidth).put("height", videoHeight)
                .put("video_frames", timeline.length()).put("video_duration_s", duration)
                .put("container_fps", capturedConfig.optInt("camera_fps", 30))
                .put("timing", "Native encoded PTS; session.json:capture_timeline is authoritative"))
            .put("camera_video_timing", "Native encoder presentation timestamps; original camera sensor nanoseconds retained in session.json:capture_timeline")
        metadata.getJSONObject("acquisition_environment").getJSONObject("camera")
            .put("actual_width", videoWidth).put("actual_height", videoHeight)
            .put("timing", JSONObject().put("retained_frame_count", timeline.length())
                .put("retained_first_monotonic_ns", firstFrameMono?.toString())
                .put("retained_last_monotonic_ns", lastFrameMono?.toString())
                .put("native_timestamp_source", "android_camera2_sensor_timestamp")
                .put("native_timestamp_unit", "ns")
                .put("authoritative_timestamps", "session.json:capture_timeline"))
        atomicJson(File(recordFolder, "session.json"), metadata)
        // The compact timeline takes precedence in Python. Delete the journal
        // only after its replacement has been written and read back safely.
        File(recordFolder, "capture.csv").delete()
        recordFinished = true
    }

    @Synchronized fun setPausedDuration(seconds: Double) {
        require(seconds >= 0 && seconds.isFinite())
        metadata.put("paused_duration_s", seconds)
    }

    @Synchronized fun saveState(reason: String? = null) {
        if (reason != null) metadata.put("stop_reason", reason)
        captureCsv?.flush()
        atomicJson(File(recordFolder, "session.json"), metadata)
    }

    @Synchronized fun closeOpenFiles() {
        captureCsv?.close()
        captureCsv = null
        cancelCalibration()
    }

    private fun bindingHash(bound: JSONObject): String {
        val value = JSONObject().put("model_id", bound.opt("model_id"))
            .put("config", bound.optJSONObject("acquisition_config") ?: bound.optJSONObject("config"))
            .put("participant", bound.optJSONObject("participant"))
            .put("calibration_id", bound.opt("calibration_id"))
        return sha(canonical(value).toByteArray(Charsets.UTF_8))
    }

    private fun finalizeArrowLabels() {
        val protocol = metadata.optJSONObject("test_protocol") ?: return
        val trials = protocol.optJSONArray("trials") ?: return
        val accepted = mutableMapOf<Int, Pair<Double, Double>>()
        for (i in 0 until trials.length()) {
            val trial = trials.getJSONObject(i)
            if (trial.optBoolean("correct") && !trial.isNull("accepted_start_s") && !trial.isNull("accepted_end_s"))
                accepted[trial.getInt("target_id")] = trial.getDouble("accepted_start_s") to trial.getDouble("accepted_end_s")
        }
        for (i in 0 until timeline.length()) {
            val row = timeline.getJSONArray(i)
            val bounds = accepted[row.getString(5).toInt()]
            val elapsed = row.getString(3).toDouble()
            if (row.getString(8) != "1" || bounds == null || elapsed < bounds.first || elapsed >= bounds.second)
                row.put(8, "0")
        }
    }

    private class CalibrationArchive(val role: String, val folder: File,
        val boundMetadata: JSONObject, val count: Int, val pending: File, val zip: ZipOutputStream) {
        val frames = JSONArray()
        val targets = sortedMapOf<Int, JSONObject>()
        val counts = IntArray(count)
        var currentId = -1
        var currentTarget = JSONArray()
        var targetStartedNs = 0L
        var lastMonoNs = -1L
        var bytes = 0L
    }
}
