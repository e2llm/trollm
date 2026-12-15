package com.trollm.app.ui

import org.junit.Assert.*
import org.junit.Test
import java.util.Locale

class RunTimelineTest {
    @Test fun overlappingSpansAndPartialWorkersKeepTheirOriginalTimes() {
        val worker = readTimelines("""[{
            "clockSegment":2,"startedNs":9000000000000001,"displayStartNs":5,"observedNs":120,"footer":false,
            "firstTokenNs":45,"separateClock":true,"legacy":false,"droppedEvents":2,"droppedPolls":1,
            "longPollGaps":1,"incomplete":1,"intervals":2,
            "spans":[{"title":"Decode","group":"model phase","offsetNs":4,"durationNs":95},
                     {"title":"node write","group":"node","offsetNs":7,"durationNs":41,"attempt":2}],
            "unfinished":[{"title":"Load","offsetNs":12}],
            "readings":{"battery_temperature":{"unit":"0.1 degC","minimum":271,"maximum":289,"peakAtNs":88,"count":2}}
        }]""", Locale.US).single()
        assertEquals(9000000000000001L, worker.start)
        assertEquals(120L, worker.observed)
        assertEquals(45L, worker.firstToken)
        assertTrue(worker.warnings.any { it.contains("Interrupted capture") })
        assertTrue(worker.warnings.any { it.contains("clock") })
        assertTrue(worker.warnings.any { it.contains("Load started at +12 ns") })
        assertEquals(41L, worker.ordered(true).first().duration)
        assertEquals(2L, worker.ordered(true).first().attempt)
        assertEquals("Decode", worker.ordered(false).first().title)
        assertTrue(worker.readings.single().contains("27.1 to 28.9 °C · peak at +88 ns"))
    }

    @Test fun distinguishesNanosecondsAndLargerUnits() {
        assertEquals("999 ns", elapsed(999, Locale.US))
        assertEquals("1.123 µs", elapsed(1123, Locale.US))
        assertEquals("14.255 ms", elapsed(14255260, Locale.US))
        assertEquals("1.5 s", elapsed(1500000000, Locale.US))
    }
}
