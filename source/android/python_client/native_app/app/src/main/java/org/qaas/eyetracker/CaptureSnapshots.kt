package org.qaas.eyetracker

import org.json.JSONObject
import org.json.JSONArray
import java.math.BigInteger

/** Keep Python UI options losslessly while retaining the typed capture units.
 * Existing readers still consume metadata.scheme and config. The two original
 * snapshots are additive provenance; they do not alter any storage directory,
 * frame column, video index, calibration binding or timestamp representation.
 */
object CaptureSnapshots {
    private val seedKeys = setOf("seed", "random_seed", "randomSeed")
    private val maxSeed = BigInteger("18446744073709551615")

    /** PyJNI wire seeds above signed Long travel as decimal strings. Decode
     * them before metadata is formed, retaining PC's complete unsigned range.
     */
    @JvmStatic fun restoreSeedNumbers(value: Any?) {
        when (value) {
            is JSONObject -> value.keys().forEach { key ->
                val child = value.get(key)
                if (key in seedKeys && child is String) {
                    require(child.matches(Regex("[0-9]+"))) { "随机种子必须是非负整数" }
                    val number = BigInteger(child)
                    require(number <= maxSeed) { "随机种子超出64位无符号整数范围" }
                    value.put(key, number)
                } else restoreSeedNumbers(child)
            }
            is JSONArray -> for (index in 0 until value.length()) restoreSeedNumbers(value.get(index))
        }
    }

    /** Avoid a stringify/parse round-trip: Android org.json reparses U64 as
     * Double and irreversibly rounds an otherwise exact frozen plan seed.
     */
    @JvmStatic fun copy(value: JSONObject): JSONObject = JSONObject().apply {
        value.keys().forEach { key -> put(key, copyValue(value.get(key))) }
    }

    private fun copyValue(value: Any?): Any? = when (value) {
        is JSONObject -> copy(value)
        is JSONArray -> JSONArray().apply {
            for (index in 0 until value.length()) put(copyValue(value.get(index)))
        }
        else -> value
    }

    private val captureDerived = setOf("mode", "duration_minutes", "origin", "points",
        "calibration_points", "calibration_dwell_s")

    @JvmStatic fun effectiveScheme(generated: JSONObject, python: JSONObject?): JSONObject {
        val result = copy(generated)
        if (python != null) python.keys().forEach { key ->
            if (key !in captureDerived) result.put(key, copyValue(python.get(key)))
        }
        val raw = python ?: JSONObject()
        result.put("fixation_shape", raw.optString("fixation_shape",
            raw.optString("target_shape", generated.optString("fixation_shape", "cross"))))
        result.put("fixation_color", raw.optString("fixation_color",
            raw.optString("target_color", generated.optString("fixation_color", "#000000"))))
        val mode = raw.optString("background_mode", generated.optString("background_mode", "solid"))
        require(mode in listOf("solid", "image")) { "实验背景模式无效" }
        result.put("background_mode", mode)
        val scale = result.optDouble("display_scale", 1.0)
        if (!result.has("fixation_diameter_px")) result.put("fixation_diameter_px",
            result.optDouble("fixation_size_px", result.optDouble("target_size_px", result.optDouble("point_size", 20.0))) * scale)
        if (!result.has("target_diameter_px")) result.put("target_diameter_px",
            result.optDouble("target_size_px", result.optDouble("point_size", 20.0)) * scale)
        result.put("fixation_style", result.optString("fixation_shape", "cross"))
        result.put("target_style", result.optString("target_shape", "cross"))
        if (!result.has("target_color")) result.put("target_color", "#000000")
        return result
    }

    @JvmStatic fun attach(metadata: JSONObject, scheme: JSONObject?, settings: JSONObject?) {
        if (scheme != null) metadata.put("acquisition_scheme", copy(scheme))
        if (settings != null) metadata.put("acquisition_settings", copy(settings))
        val effective = metadata.getJSONObject("scheme")
        for (key in listOf("fixation_shape", "fixation_style", "fixation_color", "display_scale", "fixation_diameter_px",
            "target_style", "target_color", "target_diameter_px"))
            if (effective.has(key)) metadata.put(key, effective.get(key))
        metadata.put("fixation_enabled", effective.optBoolean("fixation_enabled", true))
        metadata.put("background_image_matte", effective.optString("background_image_matte",
            effective.optString("background_color", "#FFFFFF")))
    }

    /** Only the same actual acquisition may replace an exported record. */
    @JvmStatic fun sameExportRecord(left: JSONObject?, right: JSONObject): Boolean {
        if (left == null || left.optString("mode") != right.optString("mode")) return false
        val mode = right.optString("mode")
        val key = if (mode == "test") "test_session_id" else "experiment_session_id"
        val group = right.optString(key)
        if (group.isBlank() || left.optString(key) != group) return false
        val person = right.optJSONObject("participant")?.optString("participant_id")
        if (person.isNullOrBlank() || left.optJSONObject("participant")?.optString("participant_id") != person) return false
        return mode == "test" || (mode == "experiment" && left.optInt("segment_index") == right.optInt("segment_index"))
    }

    /** Existing unreadable/partial records count as occupied, never reusable. */
    @JvmStatic fun exportFolderName(metadata: JSONObject, preferred: String,
                                    existing: Map<String, JSONObject?>): String {
        require(existing.size <= 10000) { "共享人员目录记录过多，请选择新的保存位置" }
        val matches = existing.filterValues { sameExportRecord(it, metadata) }.keys
        require(matches.size <= 1) { "共享目录中存在重复会话，请先检查保存位置" }
        if (matches.isNotEmpty()) return matches.first()
        val occupied = existing.keys.map { it.lowercase(java.util.Locale.ROOT) }.toSet()
        if (preferred.lowercase(java.util.Locale.ROOT) !in occupied) return preferred
        if (metadata.optString("mode") == "test") {
            val pattern = Regex("test([1-9][0-9]*)", RegexOption.IGNORE_CASE)
            val largest = existing.keys.mapNotNull { pattern.matchEntire(it)?.groupValues?.get(1)?.toLongOrNull() }.maxOrNull() ?: 0L
            require(largest < Int.MAX_VALUE) { "测试编号已超出范围，请选择新的保存位置" }
            for (next in largest + 1..minOf(Int.MAX_VALUE.toLong(), largest + 10000)) {
                val candidate = "test$next"
                if (candidate !in occupied) return candidate
            }
        } else {
            val group = metadata.optString("experiment_session_id")
            require(group.isNotBlank()) { "实验会话编号缺失，不能覆盖共享记录" }
            val hash = java.security.MessageDigest.getInstance("SHA-256").digest(group.toByteArray(Charsets.UTF_8))
                .joinToString("") { "%02x".format(it.toInt() and 255) }.take(12)
            val base = "experiment_${metadata.getInt("segment_index")}_$hash"
            for (attempt in 0 until 10000) {
                val candidate = base + if (attempt == 0) "" else "_${attempt + 1}"
                if (candidate !in occupied) return candidate
            }
        }
        error("共享目录名称分配失败，请选择新的保存位置")
    }

    /** Test folders and their public metadata must use the same PC test index. */
    @JvmStatic fun exportedMetadata(metadata: JSONObject, folderName: String, complete: Boolean = true): JSONObject {
        val result = copy(metadata)
        if (metadata.optString("mode") == "test") {
            val match = Regex("test([1-9][0-9]*)", RegexOption.IGNORE_CASE).matchEntire(folderName)
                ?: error("共享测试目录名称无效")
            val index = match.groupValues[1].toIntOrNull() ?: error("共享测试编号超出范围")
            result.put("source_test_index", metadata.getInt("test_index")).put("test_index", index)
        }
        if (!complete) {
            result.put("actual_duration_s", 0).put("acquisition_state", "calibration_only")
            if (metadata.optString("mode") == "test") {
                val pending = copy(result.optJSONObject("test_protocol") ?: JSONObject())
                pending.put("trials", JSONArray()).put("completed", false).put("collected_valid_s", 0)
                result.put("test_protocol", pending)
            }
        }
        return result
    }
}
