package org.qaas.eyetracker

import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.ceil
import kotlin.math.floor

/** Legacy layouts remain byte-for-value equivalent to PC arrow_protocol.arrow_plan.
 * Coordinates use screen_normalized_top_left. The player consumes this frozen
 * schedule; response retries reuse its slots without generating another plan.
 */
object NativeArrowProtocol {
    /** Actual task-window pixels, never the user-entered screen provenance.
     * Optional half extents account for the renderer's measured countdown text.
     */
    data class Viewport(val widthPx:Int,val heightPx:Int,
        val markerHalfWidthPx:Double=0.0,val markerHalfHeightPx:Double=0.0)

    fun positions(layout:String,rng:PythonRandom?=null,randomPoints:Int=9):List<JSONObject> {
        val points=when(layout) {
            "0" -> emptyList()
            "1" -> listOf(.5 to .5)
            "5" -> listOf(.5 to .5,.15 to .15,.85 to .15,.15 to .85,.85 to .85)
            "27" -> listOf(.15,.5,.85).flatMap{y->(0..8).map{column->(.15+column*.7/8) to y}}
            "random" -> List(randomPoints){requireNotNull(rng).uniform(.12,.88) to rng.uniform(.12,.88)}
            "full_screen" -> error("全屏随机点需要实际显示尺寸和计划次数")
            else -> listOf(.15,.5,.85).flatMap{y->listOf(.15,.5,.85).map{x->x to y}}
        }
        return points.mapIndexed{index,(x,y)->JSONObject().put("point_id",index).put("x",x).put("y",y)}
    }
    private fun array(values:Iterable<Any?>)=JSONArray().also{out->values.forEach{out.put(it)}}
    fun plan(scheme:CaptureScheme,viewport:Viewport?=null):JSONObject {
        scheme.validate()
        val seed=scheme.seedNumber()
        val rng=PythonRandom(seed)
        val fullScreen=scheme.testLayout=="full_screen"
        // A continuous layout has no fixed point pool to cover. Each frozen
        // plan slot receives its own draw after the duration/count are chosen.
        val fixedPoints=if(fullScreen)emptyList() else positions(scheme.testLayout,rng,scheme.randomPoints)
        var bounds:JSONObject?=null
        if(fullScreen) {
            val view=requireNotNull(viewport){"全屏随机测试需要实际显示尺寸"}
            require(view.widthPx>0 && view.heightPx>0 && view.markerHalfWidthPx.isFinite() &&
                view.markerHalfHeightPx.isFinite() && view.markerHalfWidthPx>=0 && view.markerHalfHeightPx>=0){"实际显示尺寸或标记范围无效"}
            // Cross/arrow endpoints extend to diameter/2; half the stroke and
            // one antialias pixel must also stay inside the task surface.
            val radius=(scheme.targetSizePx.toDouble()+scheme.targetStrokePx.toDouble())*scheme.displayScale/2+1.0
            val marginX=maxOf(radius,view.markerHalfWidthPx+1.0)
            val marginY=maxOf(radius,view.markerHalfHeightPx+1.0)
            require(view.widthPx>2*marginX && view.heightPx>2*marginY){"标记或箭头尺寸超出实际显示区域，请缩小标记"}
            bounds=JSONObject().put("width_px",view.widthPx).put("height_px",view.heightPx)
                .put("margin_x_px",marginX).put("margin_y_px",marginY)
                .put("min_x",marginX/view.widthPx).put("max_x",1-marginX/view.widthPx)
                .put("min_y",marginY/view.heightPx).put("max_y",1-marginY/view.heightPx)
        }
        val requested=scheme.testMinutes*60
        val responseDelay=scheme.testResponseDelayS
        val tail=responseDelay?.let{scheme.arrowFlashS+it}
        // New timing keeps the original variable pre-flash waiting range, but
        // ends this fixation after flash + response delay, not the old 3-5s tail.
        // Null is the frozen legacy timing policy, including PRNG consumption.
        val durationMin=tail?.let{maxOf(0.0,scheme.fixationMinS-5.0)+it} ?: scheme.fixationMinS
        val durationMax=tail?.let{maxOf(0.0,scheme.fixationMaxS-3.0)+it} ?: scheme.fixationMaxS
        val exclude=if(responseDelay!=null)scheme.testPointExcludeStartS else 0.0
        val validMin=durationMin-exclude;val validMax=durationMax-exclude
        require(validMin>0){"箭头后等待模式的有效注视时长必须大于开始排除时长"}
        var minimum=maxOf(if(fullScreen)1 else fixedPoints.size,ceil(requested/validMax-1e-10).toInt())
        var maximum=maxOf(minimum,floor(requested/validMin+1e-10).toInt())
        if(scheme.probeMin>0) {
            minimum=maxOf(minimum,scheme.probeMin)
            require(minimum<=scheme.probeMax){"箭头次数上限不足以覆盖全部注视位置或有效时长"}
            maximum=maxOf(minimum,minOf(maximum,scheme.probeMax))
        }
        val count=rng.randint(minimum,maximum)
        var remaining=maxOf(requested+count*exclude,count*durationMin)
        val timings=mutableListOf<Double>()
        for(index in 0 until count) {
            val left=count-index-1
            val low=minOf(durationMax,maxOf(durationMin,remaining-left*durationMax))
            val high=minOf(durationMax,remaining-left*durationMin)
            val duration=rng.uniform(low,maxOf(low,high))
            timings.add(duration);remaining-=duration
        }
        rng.shuffle(timings)
        val points=if(fullScreen)List(count){index->
            JSONObject().put("point_id",index)
                .put("x",rng.uniform(bounds!!.getDouble("min_x"),bounds.getDouble("max_x")))
                .put("y",rng.uniform(bounds.getDouble("min_y"),bounds.getDouble("max_y")))
        } else fixedPoints
        val order=mutableListOf<JSONObject>()
        if(fullScreen)order.addAll(points)
        else while(order.size<count) {
            val cycle=rng.sampleAll(points)
            if(order.isNotEmpty() && cycle.size>1 && cycle[0].getInt("point_id")==order.last().getInt("point_id"))cycle.add(cycle.removeAt(0))
            order.addAll(cycle)
        }
        val arrows=PythonRandom("$seed:arrow-offset")
        val schedule=(0 until count).map{index->
            val slot=CaptureJson.copy(order[index]).put("plan_index",index)
            if(tail==null) {
                slot.put("planned_fixation_s",timings[index])
                    .put("planned_arrow_offset_s",maxOf(0.0,timings[index]-arrows.uniform(3.0,5.0)))
            } else {
                val offset=maxOf(0.0,timings[index]-tail)
                // This base dwell is provenance only: it demonstrates the
                // unchanged pre-flash range, and is never played in full.
                val leadLow=maxOf(3.0,scheme.fixationMinS-offset)
                val leadHigh=minOf(5.0,scheme.fixationMaxS-offset)
                val base=offset+arrows.uniform(leadLow,maxOf(leadLow,leadHigh))
                slot.put("planned_fixation_s",offset+tail).put("planned_arrow_offset_s",offset)
                    .put("planned_response_delay_s",responseDelay).put("planned_base_fixation_s",base)
                    .put("timing_policy","arrow_end_delay")
            }
            slot.put("direction",rng.choice(listOf("up","down","left","right")))
        }
        val settings=JSONObject().put("version",1).put("seed",seed).put("layout",scheme.testLayout)
            .put("duration_s",requested).put("random_points",scheme.randomPoints).put("calibration_points",scheme.calibrationPoints)
            .put("fixation_min_s",scheme.fixationMinS).put("fixation_max_s",scheme.fixationMaxS).put("arrow_visible_s",scheme.arrowFlashS)
            .put("probe_min",scheme.probeMin).put("probe_max",scheme.probeMax)
        val result=JSONObject().put("version",1).put("seed",seed).put("layout",scheme.testLayout).put("positions",array(points))
            .put("point_count",points.size).put("requested_valid_s",requested).put("planned_schedule",array(schedule))
            .put("point_count_min",minimum).put("point_count_max",maximum).put("planned_point_count",count)
            .put("arrow_timing","during_fixation").put("arrow_visible_s",scheme.arrowFlashS).put("arrow_lead_range_s",array(listOf(3.0,5.0)))
            .put("start_preview_s",scheme.nextPointPreviewS).put("between_trial_preview_s",scheme.nextPointPreviewS).put("settings",settings)
        if(fullScreen) {
            settings.put("position_generation","uniform_per_plan_slot").put("viewport_bounds",CaptureJson.copy(bounds!!))
            result.put("position_generation","uniform_per_plan_slot").put("viewport_bounds",CaptureJson.copy(bounds))
        }
        if(responseDelay!=null) {
            settings.put("timing_policy","arrow_end_delay").put("response_delay_s",responseDelay)
                .put("effective_fixation_min_s",durationMin).put("effective_fixation_max_s",durationMax)
                .put("effective_valid_min_s",validMin).put("effective_valid_max_s",validMax)
            result.put("timing_policy","arrow_end_delay").put("response_delay_s",responseDelay)
                .put("base_arrow_lead_range_s",array(listOf(3.0,5.0)))
                .put("arrow_lead_range_s",array(listOf(tail,tail)))
        }
        return result
    }
}
