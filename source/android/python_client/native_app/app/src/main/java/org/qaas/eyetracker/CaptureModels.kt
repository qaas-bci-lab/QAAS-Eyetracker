package org.qaas.eyetracker

import org.json.JSONArray
import org.json.JSONObject
import org.json.JSONTokener
import java.math.BigInteger
import java.security.SecureRandom
import java.util.UUID
import java.util.Locale

/** Preserve JSON provenance, including unsigned PC seeds Android would round. */
object CaptureJson {
    private val seedKeys = setOf("seed", "random_seed", "randomSeed")
    fun parse(text: String): JSONObject {
        val protected = StringBuilder()
        var cursor = 0
        var copied = 0
        while (cursor < text.length) {
            if (text[cursor] != '"') { cursor++; continue }
            val begin = cursor++
            while (cursor < text.length) {
                if (text[cursor] == '\\') { cursor += 2; continue }
                if (text[cursor++] == '"') break
            }
            val end = cursor
            val key = JSONTokener(text.substring(begin, end)).nextValue() as? String
            var next = end
            while (next < text.length && text[next].isWhitespace()) next++
            if (key !in seedKeys || next >= text.length || text[next] != ':') continue
            next++
            while (next < text.length && text[next].isWhitespace()) next++
            val numberStart = next
            while (next < text.length && text[next] in '0'..'9') next++
            if (next > numberStart && (next == text.length || text[next].isWhitespace() || text[next] in ",}]")) {
                protected.append(text, copied, numberStart).append('"')
                    .append(text, numberStart, next).append('"')
                copied = next; cursor = next
            }
        }
        protected.append(text, copied, text.length)
        val tokener=JSONTokener(protected.toString())
        val result=tokener.nextValue()
        require(result is JSONObject && tokener.nextClean()=='\u0000') { "配置JSON格式无效" }
        return result.also { restoreSeeds(it) }
    }
    private fun restoreSeeds(value: Any?) {
        when (value) {
            is JSONObject -> value.keys().forEach { key ->
                val child = value.get(key)
                if (key in seedKeys && child is String && child.matches(Regex("[0-9]+"))) {
                    value.put(key, BigInteger(child))
                } else restoreSeeds(child)
            }
            is JSONArray -> for (i in 0 until value.length()) restoreSeeds(value.get(i))
        }
    }
    fun copy(value: JSONObject): JSONObject = JSONObject().also { result ->
        value.keys().forEach { key -> result.put(key, copyValue(value.get(key))) }
    }
    private fun copyValue(value: Any?): Any? = when (value) {
        is JSONObject -> copy(value)
        is JSONArray -> JSONArray().also { out -> for (i in 0 until value.length()) out.put(copyValue(value.get(i))) }
        else -> value
    }
    fun value(obj: JSONObject, vararg keys: String): Any? = keys.firstOrNull { obj.has(it) && !obj.isNull(it) }?.let { obj.get(it) }
    fun string(obj: JSONObject, fallback: String, vararg keys: String) = value(obj, *keys)?.toString() ?: fallback
    fun number(obj: JSONObject, fallback: Double, vararg keys: String): Double =
        value(obj, *keys)?.toString()?.toDoubleOrNull()?.takeIf { it.isFinite() } ?: fallback
    fun bool(obj: JSONObject, fallback: Boolean, vararg keys: String): Boolean = when (val value = value(obj, *keys)) {
        is Boolean -> value
        else -> value?.toString()?.toBooleanStrictOrNull() ?: fallback
    }
    fun apply(base: JSONObject, vararg values: Pair<String, Any?>): JSONObject = copy(base).also { result ->
        values.forEach { (key, value) -> result.put(key, value ?: JSONObject.NULL) }
    }
}

data class CaptureParticipant(val name: String, val id: String, val age: Int? = null, val sex: String = "",
                              val personKey: String = "", private val source: JSONObject = JSONObject()) {
    /** UI fallback only; an absent name remains absent in the saved record. */
    val displayName: String get() = name.ifBlank { id }
    fun toJson(): JSONObject = CaptureJson.apply(source, "name" to name, "participant_id" to id,
        "age" to age, "sex" to sex).also { if (personKey.isNotBlank()) it.put("person_key", personKey) }
    fun validate() {
        require(id.isNotBlank()) { "请填写人员编号" }
        require(age == null || age in 0..120) { "年龄请填写0–120的整数，或留空" }
        require(sex.isBlank() || sex in listOf("男", "女")) { "性别请选择男、女，或留空" }
    }
    companion object {
        fun fromJson(value: JSONObject): CaptureParticipant = CaptureParticipant(
            CaptureJson.string(value, "", "name"), CaptureJson.string(value, "", "participant_id", "id"),
            CaptureJson.value(value, "age")?.toString()?.toIntOrNull(),
            CaptureJson.string(value, "", "sex", "gender"), CaptureJson.string(value, "", "person_key", "personKey"), CaptureJson.copy(value))
    }
}

data class CaptureSettings(
    var cameraId: String = "", var cameraFps: Int = 30,
    var screenWidthMm: Double = 236.61, var screenHeightMm: Double = 157.94,
    var screenWidthPx: Int = 3200, var screenHeightPx: Int = 2136,
    var storageRoot: String = "", var startControl: String = "button", var startKeyCode: Int = 47,
    var lslEnabled: Boolean = false, private val source: JSONObject = JSONObject()
) {
    fun toJson(): JSONObject = CaptureJson.apply(source, "camera_id" to cameraId, "camera_fps" to cameraFps,
        "screen_width_mm" to screenWidthMm, "screen_height_mm" to screenHeightMm,
        "screen_width_px" to screenWidthPx, "screen_height_px" to screenHeightPx,
        "storage_root" to storageRoot, "start_control" to normalizeStart(startControl), "lsl_enabled" to lslEnabled)
    fun validate() {
        require(cameraFps in 1..240) { "相机帧率无效" }
        require(screenWidthMm.isFinite() && screenHeightMm.isFinite() && screenWidthMm > 0 && screenHeightMm > 0 && screenWidthPx > 0 && screenHeightPx > 0) { "屏幕参数必须大于0" }
        require(startControl in listOf("button", "touch")) { "开始方式无效" }
    }
    companion object {
        fun normalizeStart(value: String) = if (value.lowercase(Locale.ROOT) in listOf("touch", "left_click", "right_click", "any_click")) "touch" else "button"
        fun fromJson(value: JSONObject): CaptureSettings = CaptureSettings(
            CaptureJson.string(value, "", "camera_id", "cameraId"), CaptureJson.number(value, 30.0, "camera_fps", "cameraFps", "fps").toInt(),
            CaptureJson.number(value, 236.61, "screen_width_mm", "screenWidthMm", "widthMm"), CaptureJson.number(value, 157.94, "screen_height_mm", "screenHeightMm", "heightMm"),
            CaptureJson.number(value, 3200.0, "screen_width_px", "screenWidthPx", "widthPx").toInt(), CaptureJson.number(value, 2136.0, "screen_height_px", "screenHeightPx", "heightPx").toInt(),
            CaptureJson.string(value, "", "storage_root", "storageRoot", "storage"), normalizeStart(CaptureJson.string(value, "button", "start_control", "startControl", "start")),
            CaptureJson.number(value, 47.0, "start_key_code", "startKeyCode", "key").toInt(), CaptureJson.bool(value, false, "lsl_enabled", "lslEnabled", "lsl"), CaptureJson.copy(value))
    }
}

data class CaptureScheme(
    var name: String = "默认方案-白", var firstMinutes: Double = 8.0, var secondEnabled: Boolean = true,
    var sameDurations: Boolean = true, var secondMinutes: Double = 8.0, var restMinutes: Double = 15.0,
    var calibrationPoints: Int = 9, var calibrationDwellS: Double = 2.0,
    var calibrationExcludeStartMs: Int = 500, var calibrationExcludeEndMs: Int = 0,
    var countdownS: Double = 3.0, var targetSizePx: Float = 44f,
    var testMinutes: Double = 5.0, var testLayout: String = "full_screen", var fixationMinS: Double = 12.0,
    var fixationMaxS: Double = 15.0, var arrowFlashS: Double = .3,
    var arrowLeadMinS: Double = 3.0, var arrowLeadMaxS: Double = 5.0,
    var nextPointPreviewS: Double = 2.0, var testPointExcludeStartS: Double = 0.0,
    var randomSeed: Long = (SecureRandom().nextInt(9000) + 1000).toLong(), var backgroundColor: String = "#FFFFFF",
    var backgroundImageUri: String = "", var targetX: Double = .5, var targetY: Double = .5,
    var id: String = UUID.randomUUID().toString(), var targetShape: String = "cross", var targetColor: String = "#000000",
    var targetStrokePx: Float = 6f, var fixationEnabled: Boolean = true, var fixationShape: String = "cross",
    var fixationColor: String = "#000000", var fixationSizePx: Float = 40f, var fixationStrokePx: Float = 5.5f,
    var backgroundMode: String = "solid", var displayScale: Double = 1.0, var randomPoints: Int = 9,
    var probeMin: Int = 0, var probeMax: Int = 0, var markerStyleVersion: Int = 1,
    var unsignedSeedDecimal: String = "", var testResponseDelayS: Double? = 1.0,
    private val source: JSONObject = JSONObject()
) {
    fun segmentSeconds(segment: Int) = 60 * if (segment == 1 || sameDurations) firstMinutes else secondMinutes
    fun seedNumber(): BigInteger {
        val saved = unsignedSeedDecimal.toBigIntegerOrNull()
        return if (saved != null && saved.toLong() == randomSeed) saved
            else BigInteger(java.lang.Long.toUnsignedString(randomSeed))
    }
    fun displayName(mode: String = "experiment"): String {
        if (mode != "test") return name
        val suffix = " · 种子 ${seedNumber()}"
        return if (name.endsWith(suffix)) name else name + suffix
    }
    fun minimumTestWindowS(): Double = testResponseDelayS?.let { maxOf(0.0, fixationMinS - 5.0) + arrowFlashS + it } ?: fixationMinS
    fun maximumTestWindowS(): Double = testResponseDelayS?.let { maxOf(0.0, fixationMaxS - 3.0) + arrowFlashS + it } ?: fixationMaxS
    fun toJson(): JSONObject = CaptureJson.apply(source,
        "id" to id, "name" to name, "first_minutes" to firstMinutes, "second_enabled" to secondEnabled,
        "same_durations" to sameDurations, "second_minutes" to secondMinutes, "rest_minutes" to restMinutes,
        "calibration_points" to calibrationPoints, "calibration_dwell_s" to calibrationDwellS,
        "calibration_exclude_start_ms" to calibrationExcludeStartMs, "calibration_exclude_end_ms" to calibrationExcludeEndMs,
        "countdown_s" to countdownS, "target_size_px" to targetSizePx.toDouble(), "target_stroke_px" to targetStrokePx.toDouble(),
        "test_minutes" to testMinutes, "test_layout" to testLayout, "fixation_min_s" to fixationMinS, "fixation_max_s" to fixationMaxS,
        "arrow_flash_s" to arrowFlashS, "test_response_delay_s" to testResponseDelayS,
        "next_point_preview_s" to nextPointPreviewS, "test_point_exclude_start_s" to testPointExcludeStartS,
        "random_seed" to seedNumber(), "background_color" to backgroundColor, "background_image_uri" to backgroundImageUri,
        "target_x" to targetX, "target_y" to targetY, "target_shape" to targetShape, "target_color" to targetColor,
        "fixation_enabled" to fixationEnabled, "fixation_shape" to fixationShape, "fixation_color" to fixationColor,
        "fixation_size_px" to fixationSizePx.toDouble(), "fixation_stroke_px" to fixationStrokePx.toDouble(),
        "background_mode" to backgroundMode, "display_scale" to displayScale, "random_points" to randomPoints,
        "probe_min" to probeMin, "probe_max" to probeMax, "marker_style_version" to markerStyleVersion)
    fun validate() {
        require(name.isNotBlank() && id.isNotBlank()) { "请填写方案名称" }
        require(listOf(firstMinutes, secondMinutes, testMinutes, calibrationDwellS, targetSizePx.toDouble(), fixationSizePx.toDouble(), displayScale).all { it.isFinite() && it > 0 }) { "时长、尺寸与缩放必须大于0" }
        require(listOf(restMinutes, countdownS, nextPointPreviewS, testPointExcludeStartS).all { it.isFinite() && it >= 0 }) { "时间不能小于0" }
        require(calibrationPoints in listOf(0, 5, 9)) { "校准点数请选择0、5或9" }
        require(calibrationExcludeStartMs >= 0 && calibrationExcludeEndMs >= 0 && calibrationExcludeStartMs.toLong() + calibrationExcludeEndMs < calibrationDwellS * 1000) { "校准排除时间必须小于每点持续时间" }
        require(arrowFlashS in .01..2.9 && fixationMinS >= 5 && fixationMaxS in fixationMinS..300.0) { "测试点时长或箭头时长无效" }
        require(testResponseDelayS == null || (testResponseDelayS!!.isFinite() && testResponseDelayS!! >= 0)) { "箭头结束后的等待时长必须为非负数" }
        require(testPointExcludeStartS < minimumTestWindowS()) { "新点开始后排除时长必须小于有效注视时长" }
        require(targetStrokePx in .5f..40f && fixationStrokePx in .5f..40f) { "准星线宽须在0.5–40像素之间" }
        require(targetX in 0.0..1.0 && targetY in 0.0..1.0 && testLayout in listOf("full_screen", "1", "5", "9", "27", "random") && randomPoints in 1..99) { "标注位置或点布局无效" }
        require(probeMin in 0..10000 && probeMax in 0..10000) { "箭头次数无效" }
        val requiredPositions = when(testLayout) { "full_screen" -> 1; "random" -> randomPoints; else -> testLayout.toInt() }
        val maximumAccepted = maximumTestWindowS() - if (testResponseDelayS != null) testPointExcludeStartS else 0.0
        if (probeMin != 0 || probeMax != 0) require(probeMin > 0 && probeMax >= probeMin && probeMax >= requiredPositions && probeMax * maximumAccepted >= testMinutes * 60) { "箭头次数范围不足以覆盖全部位置或有效时长" }
        require(seedNumber().signum() >= 0 && seedNumber().bitLength() <= 64) { "随机种子须在64位无符号整数范围内" }
        require(backgroundMode in listOf("solid", "image")) { "背景模式无效" }
        require(targetShape in listOf("cross", "dot", "countdown") && fixationShape in listOf("cross", "dot", "countdown")) { "标注样式无效" }
    }
    companion object {
        fun builtInId(mode: String = "experiment", dark: Boolean = false) =
            (if(mode=="test")"default-test" else "default") + if(dark)"-black" else "-white"
        fun isBuiltIn(mode: String, id: String) = id == builtInId(mode) || id == builtInId(mode,true)
        fun isLegacyBuiltIn(id: String) = id in listOf("default","default-test")
        fun factory(mode: String = "experiment", dark: Boolean = false): CaptureScheme {
            val scheme = if (mode == "test") CaptureScheme(secondEnabled=false, fixationEnabled=false,
                targetShape="dot", randomSeed=101L, unsignedSeedDecimal="101", arrowFlashS=.15,
                testResponseDelayS=1.0) else CaptureScheme()
            return scheme.apply {
                id=builtInId(mode,dark);name=if(dark)"默认方案-黑" else "默认方案-白"
                backgroundColor=if(dark)"#000000" else "#FFFFFF"
                targetColor=if(dark)"#FFFFFF" else "#000000";fixationColor=targetColor
            }
        }
        fun builtIns(mode: String = "experiment") = mutableListOf(factory(mode),factory(mode,true))
        fun fromJson(value: JSONObject, mode: String = "experiment"): CaptureScheme {
            val result = factory(mode, CaptureJson.string(value,"","id")==builtInId(mode,true))
            fun s(fallback: String, vararg keys: String) = CaptureJson.string(value, fallback, *keys)
            fun n(fallback: Double, vararg keys: String) = CaptureJson.number(value, fallback, *keys)
            fun b(fallback: Boolean, vararg keys: String) = CaptureJson.bool(value, fallback, *keys)
            result.id=s(result.id,"id"); result.name=s(result.name,"name")
            result.firstMinutes=n(8.0,"first_minutes","firstMinutes","first"); result.secondMinutes=n(8.0,"second_minutes","secondMinutes","second")
            result.secondEnabled=b(result.secondEnabled,"second_enabled","secondEnabled","two"); result.sameDurations=b(true,"same_durations","sameDurations","same")
            result.restMinutes=n(15.0,"rest_minutes","restMinutes","rest"); result.calibrationPoints=n(9.0,"calibration_points","calibrationPoints","cal").toInt()
            result.calibrationDwellS=n(2.0,"calibration_dwell_s","calibrationDwellS","dwell")
            result.calibrationExcludeStartMs=n(500.0,"calibration_exclude_start_ms","calibrationExcludeStartMs","before").toInt()
            result.calibrationExcludeEndMs=n(0.0,"calibration_exclude_end_ms","calibrationExcludeEndMs","after").toInt()
            result.countdownS=n(3.0,"countdown_s","countdownS","countdown")
            result.targetSizePx=n(44.0,"target_size_px","targetSizePx","size").toFloat()
            val oldFactory = result.id in listOf("default","default-test") || result.name in listOf("默认方案","默认测试方案")
            if (oldFactory && !value.has("marker_style_version") && result.targetSizePx in listOf(20f,22f)) result.targetSizePx=44f
            result.fixationSizePx=n(if (oldFactory)40.0 else result.targetSizePx.toDouble(),"fixation_size_px","fixationSizePx").toFloat()
            if (oldFactory && !value.has("marker_style_version") && result.fixationSizePx in listOf(20f,22f)) result.fixationSizePx=40f
            fun stroke(size: Float, standard: Float, default: Float) = if(size==standard)default.toDouble() else (size*.135).coerceIn(2.5,40.0)
            result.targetStrokePx=n(stroke(result.targetSizePx,44f,6f),"target_stroke_px","targetStrokePx").toFloat()
            result.fixationStrokePx=n(stroke(result.fixationSizePx,40f,5.5f),"fixation_stroke_px","fixationStrokePx").toFloat()
            // Inherit new defaults only for missing fields. A saved default ID
            // cannot tell us whether its explicit values were user-selected.
            result.testMinutes=n(result.testMinutes,"test_minutes","testMinutes","test"); result.testLayout=s(result.testLayout,"test_layout","testLayout","layout")
            result.fixationMinS=n(12.0,"fixation_min_s","fixationMinS","min"); result.fixationMaxS=n(15.0,"fixation_max_s","fixationMaxS","max")
            result.arrowFlashS=n(.3,"arrow_flash_s","arrowFlashS","flash"); result.nextPointPreviewS=n(2.0,"next_point_preview_s","nextPointPreviewS","preview")
            // Absent/null means the original saved timing, never a new default.
            val responseDelayKey = listOf("test_response_delay_s","testResponseDelayS").firstOrNull { value.has(it) }
            val responseDelay = responseDelayKey?.takeUnless { value.isNull(it) }?.let { value.get(it) }
            result.testResponseDelayS = if(responseDelay == null) null else responseDelay.toString().toDoubleOrNull() ?: Double.NaN
            result.testPointExcludeStartS=n(0.0,"test_point_exclude_start_s","testPointExcludeStartS","exclude")
            result.backgroundColor=s(result.backgroundColor,"background_color","backgroundColor"); result.backgroundImageUri=s("","background_image_uri","backgroundImageUri")
            result.backgroundMode=s(if(result.backgroundImageUri.isBlank())"solid" else "image","background_mode","backgroundMode")
            result.targetX=n(.5,"target_x","targetX"); result.targetY=n(.5,"target_y","targetY")
            result.targetShape=s(result.targetShape,"target_shape","targetShape"); result.targetColor=s(result.targetColor,"target_color","targetColor")
            result.fixationEnabled=b(result.fixationEnabled,"fixation_enabled","fixationEnabled"); result.fixationShape=s("cross","fixation_shape","fixationShape")
            result.fixationColor=s(result.fixationColor,"fixation_color","fixationColor"); result.displayScale=n(1.0,"display_scale","displayScale")
            result.randomPoints=n(9.0,"random_points","randomPoints").toInt(); result.probeMin=n(0.0,"probe_min","probeMin").toInt(); result.probeMax=n(0.0,"probe_max","probeMax").toInt()
            val seed = CaptureJson.value(value,"random_seed","randomSeed")?.toString()?.toBigIntegerOrNull()
            if(seed != null){ result.randomSeed=seed.toLong();result.unsignedSeedDecimal=seed.toString() }
            return result.copy(source=CaptureJson.copy(value))
        }
    }
}
