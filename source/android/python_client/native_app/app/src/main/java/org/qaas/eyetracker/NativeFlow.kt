package org.qaas.eyetracker

import org.json.JSONArray
import org.json.JSONObject
import java.util.ArrayDeque

/** Capture-clock state machine. No Android graphics, filesystem, or wall clock. */
class NativeFlow(
    private val host: CaptureHost,
    participant: CaptureParticipant,
    scheme: CaptureScheme,
    settings: CaptureSettings,
    val test: Boolean,
    private val clock: () -> Long,
    private val dispatch: (() -> Unit) -> Unit = { it() },
    private val changed: () -> Unit = {},
    private val completed: (String) -> Unit = {},
    private val planner: (CaptureScheme) -> JSONObject = { NativeArrowProtocol.plan(it) }
) {
    enum class Phase { PREPARE, COUNT_CAL, CALIBRATE, UPDATE, WAIT_RECORD, COUNT_START,
        RECORD, END_NOTICE, REST, WAIT_NEXT, CAL_RETRY, TEST_PREVIEW, TEST_FIXATION,
        TEST_RESPONSE, CLOSING, CLOSE_FAILED, FINISHED }
    data class Point(val x: Double, val y: Double)
    val participant = participant.copy()
    val scheme = scheme.copy()
    val settings = settings.copy(startControl = CaptureSettings.normalizeStart(settings.startControl))
    var phase = Phase.PREPARE; private set
    var phaseNs = clock(); private set
    var recordNs: Long? = null; private set
    var segment = 1; private set
    var stage = 1; private set
    var pauseNs: Long? = null; private set
    var resumeDeadlineNs: Long? = null; private set
    var failure = ""; private set
    var saved = false; private set
    var done = false; private set
    var closing = false; private set
    var finishPending = false; private set
    var recordActive = false; private set
    var prepared = false; private set
    var acceptedS = 0.0; private set
    var activeTrial: JSONObject? = null; private set
    var calibrationIndex = 0; private set
    val calibrationTargets: List<Point> = when (scheme.calibrationPoints) {
        0 -> emptyList()
        5 -> listOf(Point(.5,.5), Point(.15,.15), Point(.85,.15), Point(.15,.85), Point(.85,.85))
        else -> listOf(.15,.5,.85).flatMap { y -> listOf(.15,.5,.85).map { x -> Point(x,y) } }
    }
    private var postCalibration = false
    private var calibrationEligible = false
    private var targetEligible = false
    private var pendingStart: Phase? = null
    private var generation = 0
    private var begun = false
    private var disposed = false
    private var terminating = false
    private var closeReason = "completed"
    private var closeMessage = "已保存"
    private var plan: JSONObject? = null
    private val pendingPlans = ArrayDeque<Int>()
    private val trials = mutableListOf<JSONObject>()
    private val successfulPlans = mutableSetOf<Int>()
    val startCountdownS get() = scheme.countdownS.takeIf { it > 0 } ?: 3.0
    val paused get() = pauseNs != null
    val ending get() = terminating
    val attemptedCount get() = trials.size
    val requestedValidS get() = scheme.testMinutes * 60
    val requiredCount get() = plan?.optJSONArray("planned_schedule")?.length() ?: 0
    val resumeRemainingS get() = resumeDeadlineNs?.let { ((it-clock()).coerceAtLeast(0) / 1e9) }

    fun elapsed(start: Long?, at: Long = pauseNs ?: clock()): Double =
        if (start == null) 0.0 else (at-start).coerceAtLeast(0) / 1e9
    private fun at() = pauseNs ?: clock()
    private fun notifyChanged() { if (!disposed) changed() }
    private fun enter(next: Phase, timestamp: Long = at()) { phase = next; phaseNs = timestamp; notifyChanged() }
    private fun valid(token: Int) = token == generation && !done && !closing && !disposed
    private fun mark(code: String, timestamp: Long = at()) = host.marker(code, segment, stage, timestamp)
    private inline fun guard(body: () -> Unit) {
        try { body() } catch (cause: Exception) { error(cause.message ?: "采集操作失败") }
    }

    fun begin() = guard {
        if (begun || done || disposed) return@guard
        begun = true
        participant.validate(); scheme.validate(); settings.validate()
        if (test) {
            plan = CaptureJson.copy(planner(scheme))
            require(requiredCount > 0) { "测试计划没有注视点" }
            repeat(requiredCount) { pendingPlans.addLast(it) }
        }
        host.setErrorListener { message -> dispatch { if (!disposed && !done && !closing) error(message) } }
        prepareSegment(false)
    }

    private fun prepareSegment(afterStart: Boolean) {
        prepared = false; recordNs = null; recordActive = false
        val token = ++generation
        host.setSessionSnapshots(scheme.toJson(), settings.toJson())
        enter(Phase.PREPARE)
        var answered = false
        host.prepareSession(participant, scheme, settings, segment, if (test) "test" else "experiment") { result -> dispatch {
            if (!valid(token) || answered) return@dispatch
            answered = true
            guard {
                result.fold(onSuccess = {
                    prepared = true
                    plan?.let { original ->
                        val frozen = CaptureJson.copy(original)
                        frozen.put("kind", "plan").put("points", frozen.getJSONArray("planned_schedule"))
                            .put("target_duration_s", frozen.getDouble("requested_valid_s"))
                        host.appendTestTrial(frozen)
                    }
                    if (afterStart) beginCalibrationOrSkip() else calibrationCountdown()
                }, onFailure = { error(it.message ?: "相机准备失败") })
            }
        } }
    }

    private fun calibrationCountdown() {
        if (calibrationTargets.isEmpty()) calibrationFinished()
        else if (scheme.countdownS <= 0) beginCalibration()
        else enter(Phase.COUNT_CAL)
    }
    private fun beginCalibrationOrSkip() {
        if (calibrationTargets.isEmpty()) calibrationFinished() else beginCalibration()
    }
    private fun beginCalibration() {
        calibrationIndex = 0; calibrationEligible = false
        host.beginCalibration(stage, calibrationTargets.size)
        mark("CALIBRATION_${stage}_START")
        enter(Phase.CALIBRATE)
        selectCalibrationTarget()
    }
    private fun selectCalibrationTarget() {
        calibrationEligible = false
        val point = calibrationTargets[calibrationIndex]
        host.calibrationTarget(calibrationIndex, point.x, point.y, false)
        if (test) mark("CALIBRATION_POINT_${calibrationIndex+1}_START")
    }
    private fun endCalibration() {
        host.calibrationTarget(-1, .5, .5, false)
        mark("CALIBRATION_${stage}_END")
        enter(Phase.UPDATE)
        val token = generation
        var answered = false
        host.finishCalibration { result -> dispatch {
            if (!valid(token) || answered) return@dispatch
            answered = true
            guard {
                if (result.isSuccess && result.getOrThrow().valid) calibrationFinished()
                else {
                    failure = result.getOrNull()?.message?.takeIf { it.isNotBlank() }
                        ?: result.exceptionOrNull()?.message ?: "校准帧不足"
                    var checkedOnce = false
                    host.applyCamera(settings.cameraId, settings.cameraFps) { checked -> dispatch {
                        if (!valid(token) || checkedOnce) return@dispatch
                        checkedOnce = true
                        failure = if (checked.isSuccess) "相机检查通过，请重新校准"
                            else checked.exceptionOrNull()?.message ?: "相机检查失败，请结束后检查相机"
                        enter(Phase.CAL_RETRY)
                    } }
                }
            }
        } }
    }
    private fun calibrationFinished() {
        failure = ""
        if (!postCalibration) enter(Phase.WAIT_RECORD)
        else if (segment == 1 && scheme.secondEnabled && !test) { prepared = false; enter(Phase.REST) }
        else close("completed", "已保存")
    }

    fun startInput(): Boolean {
        if (done || disposed || closing || terminating || paused ||
            phase !in listOf(Phase.WAIT_RECORD, Phase.WAIT_NEXT, Phase.CAL_RETRY)) return false
        if (phase == Phase.WAIT_RECORD && !prepared) return false
        pendingStart = phase
        enter(Phase.COUNT_START)
        return true
    }
    private fun finishStartCountdown() {
        val action = pendingStart; pendingStart = null
        when (action) {
            Phase.WAIT_RECORD -> startRecording()
            Phase.WAIT_NEXT -> {
                segment = 2; stage = 3; postCalibration = false
                mark("S_2")
                prepareSegment(true)
            }
            Phase.CAL_RETRY -> beginCalibrationOrSkip()
            else -> Unit
        }
    }
    private fun startRecording() {
        if (recordActive || !prepared || finishPending) return
        val timestamp = clock()
        recordNs = timestamp; recordActive = true
        if (test) startPreview() else {
            host.recordTarget(if (scheme.fixationEnabled) 0 else -1, scheme.targetX, scheme.targetY, scheme.fixationEnabled)
            enter(Phase.RECORD, timestamp)
        }
        val token = generation
        var answered = false
        host.startRecording(timestamp) { result -> dispatch {
            if (!valid(token) || answered) return@dispatch
            answered = true
            if (result.isFailure) {
                recordActive = false
                error(result.exceptionOrNull()?.message ?: "录制启动失败")
            }
        } }
        mark(if (segment == 1) "S_1" else "S_3", timestamp)
    }
    private fun finishRecording(reason: String, actual: Double) {
        if (!recordActive || finishPending) return
        recordActive = false; finishPending = true; saved = false
        runCatching { mark("FIXATION_${segment}_END") }
        runCatching { host.recordTarget(-1, .5, .5, false) }
        enter(Phase.END_NOTICE)
        val token = generation
        val savedCallback: (Result<Unit>) -> Unit = { result -> dispatch {
            if (token != generation || done || !finishPending) return@dispatch
            finishPending = false
            if (terminating || disposed) {
                close(closeReason, if (result.isSuccess) closeMessage else result.exceptionOrNull()?.message ?: "录制保存失败")
            } else if (result.isSuccess) { saved = true; notifyChanged() }
            else error(result.exceptionOrNull()?.message ?: "录制保存失败")
        } }
        try { host.finishRecording(reason, actual, savedCallback) }
        catch (cause: Exception) { savedCallback(Result.failure(cause)) }
    }

    private fun startPreview() {
        val schedule = plan!!.getJSONArray("planned_schedule")
        if (pendingPlans.isEmpty()) repeat(schedule.length()) { pendingPlans.addLast(it) }
        val index = pendingPlans.removeFirst()
        activeTrial = CaptureJson.copy(schedule.getJSONObject(index)).put("plan_index", index)
            .put("target_id", trials.size).put("trial_index", trials.size)
        for (key in listOf("start_s","end_s","arrow_onset_s","arrow_offset_s","response_open_s",
                "response_s","response_closed_s","accepted_start_s","accepted_end_s","answer")) {
            activeTrial!!.put(key, JSONObject.NULL)
        }
        activeTrial!!.put("correct", false)
        targetEligible = false; setTestTarget(false); enter(Phase.TEST_PREVIEW)
    }
    private fun setTestTarget(eligible: Boolean) {
        val t = activeTrial!!
        host.recordTarget(t.getInt("target_id"), t.getDouble("x"), t.getDouble("y"), eligible)
    }
    private fun startTrial() {
        val timestamp = clock()
        activeTrial!!.put("start_s", elapsed(recordNs, timestamp))
        targetEligible = scheme.testPointExcludeStartS <= 0
        setTestTarget(targetEligible); enter(Phase.TEST_FIXATION, timestamp)
        mark("POINT_${activeTrial!!.getInt("target_id")+1}_START", timestamp)
    }
    fun arrowVisible(timestamp: Long = clock()): Boolean {
        if (phase != Phase.TEST_FIXATION || paused) return false
        val offset = activeTrial!!.getDouble("planned_arrow_offset_s")
        return elapsed(phaseNs, timestamp) >= offset && elapsed(phaseNs, timestamp) < offset + scheme.arrowFlashS
    }
    /** Renderer calls only after it actually draws a visible arrow. */
    fun noteRenderedArrow(timestamp: Long = clock()) {
        if (arrowVisible(timestamp) && activeTrial!!.isNull("arrow_onset_s"))
            activeTrial!!.put("arrow_onset_s", elapsed(recordNs, timestamp))
    }
    private fun openResponse() {
        val t = activeTrial!!; val elapsed = elapsed(recordNs)
        t.put("end_s", elapsed).put("response_open_s", elapsed)
        if (!t.isNull("arrow_onset_s") && t.isNull("arrow_offset_s")) t.put("arrow_offset_s", elapsed)
        setTestTarget(false); mark("POINT_${t.getInt("target_id")+1}_END"); enter(Phase.TEST_RESPONSE)
    }
    fun answer(direction: String): Boolean {
        if (done || disposed || closing || terminating || paused || phase != Phase.TEST_RESPONSE ||
            direction !in listOf("up","down","left","right","space","unseen")) return false
        var correct = false
        guard {
            val t = activeTrial!!
            val response = if (direction == "space") "unseen" else direction
            correct = response == t.getString("direction") && !t.isNull("arrow_onset_s")
            val start = t.getDouble("start_s") + scheme.testPointExcludeStartS
            val end = t.getDouble("end_s"); val answered = elapsed(recordNs)
            t.put("kind", "trial").put("answer", response).put("response", response)
                .put("correct", correct).put("label_valid", correct)
                .put("start_elapsed_s", t.getDouble("start_s")).put("end_elapsed_s", end)
                .put("label_start_elapsed_s", start).put("label_end_elapsed_s", end)
                .put("response_s", answered).put("response_elapsed_s", answered).put("response_closed_s", answered)
            if (correct) {
                acceptedS += (end-start).coerceAtLeast(0.0)
                successfulPlans.add(t.getInt("plan_index"))
            } else pendingPlans.addLast(t.getInt("plan_index"))
            trials.add(CaptureJson.copy(t))
            host.appendTestTrial(CaptureJson.copy(t).put("accepted_duration_s", acceptedS))
            if (acceptedS + 1e-7 >= requestedValidS && pendingPlans.isEmpty() && successfulPlans.size == requiredCount)
                finishRecording("completed", elapsed(recordNs))
            else startPreview()
        }
        return correct
    }

    fun tick() = guard {
        if (done || disposed || closing || terminating) return@guard
        val timestamp = clock()
        if (paused) {
            if (resumeDeadlineNs?.let { timestamp >= it } == true) resumeNow()
            return@guard
        }
        val elapsed = elapsed(phaseNs, timestamp)
        when (phase) {
            Phase.COUNT_START -> if (elapsed >= startCountdownS) finishStartCountdown()
            Phase.COUNT_CAL -> if (elapsed >= scheme.countdownS) beginCalibration()
            Phase.CALIBRATE -> {
                if (elapsed >= scheme.calibrationDwellS) {
                    if (test) mark("CALIBRATION_POINT_${calibrationIndex+1}_END")
                    calibrationIndex++
                    if (calibrationIndex >= calibrationTargets.size) endCalibration()
                    else { phaseNs = timestamp; selectCalibrationTarget() }
                } else {
                    val eligible = elapsed >= scheme.calibrationExcludeStartMs / 1000.0 &&
                        elapsed < scheme.calibrationDwellS - scheme.calibrationExcludeEndMs / 1000.0
                    if (eligible != calibrationEligible) {
                        calibrationEligible = eligible
                        val p = calibrationTargets[calibrationIndex]
                        host.calibrationTarget(calibrationIndex, p.x, p.y, eligible)
                    }
                }
            }
            Phase.RECORD -> if (elapsed(recordNs, timestamp) >= scheme.segmentSeconds(segment))
                finishRecording("completed", elapsed(recordNs, timestamp))
            Phase.END_NOTICE -> if (elapsed >= 2.0 && saved) {
                if (test) close("completed", "已保存") else {
                    postCalibration = true; stage = if (segment == 1) 2 else 4
                    calibrationCountdown()
                }
            }
            Phase.REST -> if (elapsed >= scheme.restMinutes*60) enter(Phase.WAIT_NEXT)
            Phase.TEST_PREVIEW -> if (elapsed >= scheme.nextPointPreviewS) startTrial()
            Phase.TEST_FIXATION -> {
                val t = activeTrial!!
                // A frozen new-policy slot waits from the observed flash end.
                // In particular a late UI tick must not collapse the one-second
                // interval. A cue never rendered is still an invalid attempt.
                val delay=t.optDouble("planned_response_delay_s",Double.NaN)
                val delayed=delay.isFinite() && delay>=0
                if(delayed && !arrowVisible(timestamp) && !t.isNull("arrow_onset_s") && t.isNull("arrow_offset_s"))
                    t.put("arrow_offset_s",elapsed(recordNs,timestamp))
                val responseReady=if(delayed && !t.isNull("arrow_offset_s"))
                    elapsed(recordNs,timestamp)>=t.getDouble("arrow_offset_s")+delay
                    else elapsed>=t.getDouble("planned_fixation_s")
                if (responseReady) openResponse()
                else {
                    if (!targetEligible && elapsed >= scheme.testPointExcludeStartS) { targetEligible = true; setTestTarget(true) }
                    if (!arrowVisible(timestamp) && !t.isNull("arrow_onset_s") && t.isNull("arrow_offset_s"))
                        t.put("arrow_offset_s", elapsed(recordNs, timestamp))
                }
            }
            else -> Unit
        }
        notifyChanged()
    }

    fun pause() {
        if (done || closing || disposed) return
        if (pauseNs == null) {
            pauseNs = clock()
            runCatching { host.pauseRecording() }.onFailure { failure = it.message ?: "暂停失败" }
        }
        notifyChanged()
    }
    fun continueAfterPause() {
        if (!paused || done || closing || disposed || terminating) return
        failure = ""
        if (phase in listOf(Phase.REST,Phase.WAIT_RECORD,Phase.WAIT_NEXT,Phase.CAL_RETRY,
                Phase.COUNT_START,Phase.COUNT_CAL,Phase.PREPARE,Phase.UPDATE)) resumeNow()
        else { resumeDeadlineNs = clock() + 3_000_000_000L; notifyChanged() }
    }
    private fun resumeNow() {
        val paused = pauseNs ?: return
        val delta = clock()-paused
        phaseNs += delta; recordNs = recordNs?.plus(delta)
        pauseNs = null; resumeDeadlineNs = null
        runCatching { host.resumeRecording() }.onFailure { error(it.message ?: "恢复失败") }
        notifyChanged()
    }
    fun error(message: String) {
        if (done || closing || disposed) return
        failure = message; pause(); notifyChanged()
    }

    fun interrupt() = guard {
        if (done || closing || terminating) return@guard
        terminating = true; closeReason = "user_stopped"; closeMessage = "已保留已采集的数据"
        failure = ""; resumeDeadlineNs = null
        if (phase == Phase.CALIBRATE) {
            if (test) mark("CALIBRATION_POINT_${calibrationIndex+1}_END")
            mark("CALIBRATION_${stage}_END"); host.calibrationTarget(-1,.5,.5,false)
        }
        if (recordActive) {
            val t = activeTrial
            if (test && t != null && !t.isNull("start_s") && t.isNull("response_closed_s")) {
                val end = if (t.isNull("end_s")) elapsed(recordNs) else t.getDouble("end_s")
                if (t.isNull("end_s")) mark("POINT_${t.getInt("target_id")+1}_END")
                host.appendTestTrial(CaptureJson.copy(t).put("kind","trial").put("start_elapsed_s",t.getDouble("start_s"))
                    .put("end_elapsed_s",end).put("correct",false).put("label_valid",false).put("response","interrupted"))
            }
            finishRecording("user_stopped", elapsed(recordNs))
        } else if (!finishPending) close(closeReason, closeMessage)
        // finishPending owns the finish->close chain. A second exit is ignored.
    }
    private fun close(reason: String, message: String) {
        if (done || closing) return
        closing = true; terminating = true; closeReason = reason; closeMessage = message
        failure = ""; enter(Phase.CLOSING)
        val token = ++generation
        val closedCallback: (Result<Unit>) -> Unit = { result -> dispatch {
            if (token != generation || done || !closing) return@dispatch
            closing = false
            if (result.isSuccess) {
                done = true; phase = Phase.FINISHED
                host.setErrorListener(null)
                notifyChanged()
                completed(message)
            } else {
                failure = result.exceptionOrNull()?.message ?: "保存或导出失败，请重试"
                if (disposed) {
                    done = true; phase = Phase.FINISHED
                    host.setErrorListener(null)
                    completed("保存未完成，已保留本地记录：$failure")
                } else enter(Phase.CLOSE_FAILED)
            }
        } }
        try { host.closeSession(reason, closedCallback) }
        catch (cause: Exception) { closedCallback(Result.failure(cause)) }
    }
    fun retryClose() = guard {
        if (phase == Phase.CLOSE_FAILED && !closing && !done) close(closeReason, closeMessage)
    }
    fun dispose() {
        if (disposed) return
        disposed = true
        runCatching { host.setErrorListener(null) }
        if (phase == Phase.CLOSE_FAILED && !done) retryClose()
        else if (!done && !closing && !terminating) interrupt()
        // Even an unexpected synchronous host failure while cancelling a target
        // must not leave Activity.onDestroy waiting for a callback forever.
        if (!done && !closing && !finishPending) close(closeReason, closeMessage)
    }
}
