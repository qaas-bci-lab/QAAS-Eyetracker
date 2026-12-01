package org.qaas.eyetracker

/** A display/export group, never a replacement for the captured metadata. */
data class CaptureHistoryGroup(val records: List<CaptureHistory>, val experimentGroupId: String = "") {
    val first: CaptureHistory get() = records.first()
    val groupedExperiment: Boolean get() = first.mode == "experiment" && experimentGroupId.isNotBlank()
    val expectedSegments: Int get() = if (groupedExperiment)
        records.map { it.segmentCount }.filter { it in 1..2 }.maxOrNull() ?: 1 else 1
    val observedSegments: Int get() = records.map { it.number }.distinct().size
    val startedAt: String get() = records.map { it.startedAt }.filter { it.isNotBlank() }.minOrNull() ?: ""
}

/** Only an explicit run ID and proven participant identity can join segments.
 * Test records and legacy experiments without a run ID always remain separate.
 */
object HistoryGrouping {
    private data class Key(val group: String, val personKey: String, val legacyId: String, val singlePath: String)

    fun group(records: List<CaptureHistory>): List<CaptureHistoryGroup> = records.groupBy { record ->
        if (record.mode == "experiment" && record.groupId.isNotBlank() && record.participantId.isNotBlank()) {
            if (record.personKey.isNotBlank()) Key(record.groupId, record.personKey, "", "")
            else Key(record.groupId, "", record.participantId, "")
        } else Key("", "", "", record.path)
    }.map { (key, rows) ->
        CaptureHistoryGroup(rows.sortedWith(compareBy<CaptureHistory> { it.number }.thenBy { it.path }), key.group)
    }.sortedByDescending { group -> group.records.maxOf { it.startedAt } }

    fun status(record: CaptureHistory): String = when {
        record.acquisitionState == "recording_failed" -> "录制失败"
        record.acquisitionState == "recording" -> "未完成保存"
        record.acquisitionState == "calibration_only" -> "仅校准"
        record.stopReason == "completed" -> "已完成"
        record.stopReason == "user_stopped" -> "提前结束"
        record.stopReason.isNotBlank() -> "已结束"
        else -> "保存状态未知"
    }
}
