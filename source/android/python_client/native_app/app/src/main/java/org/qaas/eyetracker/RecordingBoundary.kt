package org.qaas.eyetracker

/** One endpoint for the encoded interval and its authoritative metadata.
 * This never rewrites camera timestamps or invents encoded frames. */
object RecordingBoundary {
    private fun ceilMicros(nanos:Long)=nanos/1_000L+if(nanos%1_000L==0L)0L else 1L

    fun finalEndUs(requestedStopNs:Long,lastElapsedNs:Long?,lastPtsUs:Long,limitNs:Long):Long {
        require(requestedStopNs>=0 && limitNs>0 && requestedStopNs<=limitNs)
        require(lastPtsUs>=-1L && (lastElapsedNs==null || lastElapsedNs in 0 until limitNs))
        var end=ceilMicros(requestedStopNs)
        if(lastElapsedNs!=null)end=maxOf(end,lastElapsedNs/1_000L+1L)
        // Android's MP4 video track uses a 90 kHz scale. A 1 us EOS extension
        // can round to a zero-duration last sample. Hold that existing image
        // for at least 1 ms at a dynamic stop, without adding another frame.
        if(lastPtsUs>=0)end=maxOf(end,lastPtsUs+1_000L)
        // Formal experiments must still end at their planned boundary. The
        // only possible excess here is the container's sub-microsecond round-up.
        return minOf(end,ceilMicros(limitNs))
    }
}
