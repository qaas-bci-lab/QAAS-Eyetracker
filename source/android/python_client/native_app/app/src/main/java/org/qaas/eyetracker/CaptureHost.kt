package org.qaas.eyetracker

import android.view.TextureView
import org.json.JSONObject

data class CameraOption(val id: String, val label: String, val supportedFps: List<Int>)
data class CalibrationQuality(val valid: Boolean, val message: String = "", val counts: List<Int> = emptyList())
data class CaptureHistory(val participantName: String, val participantId: String,
    val mode: String, val number: Int, val startedAt: String, val path: String,
    val personKey: String = "", val groupId: String = "", val segmentCount: Int = 1,
    val stopReason: String = "", val acquisitionState: String = "")

/** Android UI boundary. Native frames and the Python-compatible disk schema belong to AppController. */
interface CaptureHost {
    fun setErrorListener(listener: ((String) -> Unit)?) {}
    fun setSessionSnapshots(scheme: JSONObject, settings: JSONObject) {}
    fun listCameras(callback: (Result<List<CameraOption>>) -> Unit)
    fun bindPreview(preview: TextureView?)
    fun applyCamera(cameraId: String, fps: Int, callback: (Result<String>) -> Unit)
    fun prepareSession(participant: CaptureParticipant, scheme: CaptureScheme,
        settings: CaptureSettings, segmentIndex: Int, mode: String, callback: (Result<Unit>) -> Unit)
    fun beginCalibration(stage: Int, pointCount: Int)
    fun calibrationTarget(id: Int, x: Double, y: Double, eligible: Boolean)
    fun finishCalibration(callback: (Result<CalibrationQuality>) -> Unit)
    fun startRecording(triggerElapsedRealtimeNs: Long, callback: (Result<Unit>) -> Unit)
    fun recordTarget(id: Int, x: Double, y: Double, eligible: Boolean)
    fun finishRecording(reason: String, actualDurationS: Double, callback: (Result<Unit>) -> Unit)
    fun pauseRecording()
    fun resumeRecording()
    fun appendTestTrial(trial: JSONObject)
    fun marker(code: String, segmentIndex: Int, calibrationStage: Int, timestampNs: Long)
    fun closeSession(reason: String)
    fun closeSession(reason: String, callback: (Result<Unit>) -> Unit) {
        callback(runCatching { closeSession(reason) })
    }
    fun history(): List<CaptureHistory>
    fun release()
}
