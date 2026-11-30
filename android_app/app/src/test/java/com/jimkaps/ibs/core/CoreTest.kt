package com.jimkaps.ibs.core

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId

class FakeMarket : Market {
    var sig = Signal("2026-01-05", 0.1, 0.2, 50.0, false, true, true)
    var level = 25000.0
    val closes = mutableMapOf("2026-01-05" to 25000.0, "2026-01-06" to 25100.0, "2026-01-07" to 25300.0, "2026-01-08" to 25000.0, "2026-01-09" to 25050.0)
    override fun signal() = sig
    override fun levels() = level to 1.25
    override fun officialClose(date: String) = closes[date]
    var mom = mapOf("QQQ" to 0.065, "TLT" to -0.061, "GLD" to -0.127)
    override fun momentum(asOf: LocalDate) = mom
}

class CoreTest {
    private fun res(name: String) = javaClass.classLoader!!.getResource(name)!!.readText()
    private val m = FakeMarket()
    private val notes = mutableListOf<String>()
    private var now = Instant.parse("2026-01-05T20:50:00Z")
    private val e = Engine(m, { t, _, _ -> notes += t }, { now }, ZoneId.of("Europe/London"))

    private fun day(date: String, signal: Boolean, s: JSONObject) {
        m.sig = Signal(date, 0.1, 0.2, 50.0, LocalDate.parse(date).dayOfWeek.value == 5, signal, signal)
        m.level = m.closes[date]!!
        now = Nyse.close(LocalDate.parse(date)).minusSeconds(600)
        e.dailyJob(s)
    }

    @Test fun calendarMatchesExchangeCalendars() {
        val expected = res("nyse_closes.txt").lines().filter { it.isNotBlank() }.associate {
            val (d, c) = it.split(" "); LocalDate.parse(d) to Instant.parse(c.replace("+00:00", "Z"))
        }
        var d = LocalDate.of(2019, 1, 2)
        while (d <= LocalDate.of(2030, 12, 31)) {
            val exp = expected[d]
            assertEquals("session? $d", exp != null, Nyse.isSession(d))
            if (exp != null) assertEquals("close $d", exp, Nyse.close(d))
            d = d.plusDays(1)
        }
    }

    @Test fun yahooSignalMatchesPython() {
        val exp = JSONObject(res("expected_signal.json"))
        val ym = YahooMarket { url -> if ("QQQ" in url) res("yahoo_qqq_6mo.json") else res("yahoo_ndx_3mo.json") }
        val g = ym.signal()
        assertEquals(exp.getString("today"), g.date)
        assertEquals(exp.getDouble("ibs_today"), g.ibsToday, 0.0006)
        assertEquals(exp.getDouble("ibs_yesterday"), g.ibsYesterday, 0.0006)
        assertEquals(exp.getDouble("rsi2"), g.rsi2, 0.06)
        assertEquals(27740.7890625, ym.officialClose("2026-11-10")!!, 0.01)
    }

    @Test fun rsiAndFridayRules() {
        val start = LocalDate.of(2025, 10, 1)
        val hist = (0 until 60).map { Bar(start.plusDays(it.toLong()), 401.0 + it, 399.0 + it, 400.0 + it) } +
            Bar(start.plusDays(60), 441.0, 439.0, 440.0) + Bar(start.plusDays(61), 431.0, 429.0, 430.0)
        val thu = Rules.compute(hist, LocalDate.of(2026, 1, 8), 429.0, 420.0, 428.0)
        assertTrue(thu.ibsToday > 0.8 && thu.rsi2 < 10 && thu.signal && !thu.friday)
        val fri = Rules.compute(hist, LocalDate.of(2026, 1, 9), 429.0, 420.0, 428.0)
        assertTrue(fri.raw && fri.friday && !fri.signal)
        val up = (0 until 62).map { Bar(start.plusDays(it.toLong()), 401.0 + it, 399.0 + it, 400.0 + it) }
        val none = Rules.compute(up, LocalDate.of(2026, 1, 8), 470.0, 460.0, 469.0)
        assertTrue(none.rsi2 > 50 && !none.raw)
        val dbl = Rules.compute(up.dropLast(1) + Bar(start.plusDays(61), 470.0, 455.0, 456.0), LocalDate.of(2026, 1, 8), 470.0, 460.0, 462.0)
        assertTrue(dbl.ibsToday < 0.3 && dbl.ibsYesterday < 0.3 && dbl.signal)
    }

    @Test fun buyHoldSellCycle() {
        val s = e.newState()
        day("2026-01-05", true, s)
        assertEquals("BUY", s.getJSONObject("alert").getString("action"))
        assertEquals(0.03, s.getJSONObject("pending").getDouble("units"), 1e-9)
        e.filled(s, 25005.0)
        day("2026-01-06", true, s)
        assertEquals("HOLD", s.getJSONObject("alert").getString("action")); assertTrue(s.isNull("pending"))
        day("2026-01-07", false, s)
        assertEquals("SELL", s.getJSONObject("alert").getString("action"))
        e.fee(s, 0.40); e.filled(s, 25295.0)
        val t = s.getJSONArray("trades").getJSONObject(0)
        assertEquals((25295 - 25005) * 0.03 / 1.25 - 0.40, t.getDouble("pnl_gbp"), 0.01)
        e.fillCloses(s); val r = e.report(s)
        assertEquals(1, r.getInt("n")); assertEquals(7.20, r.getDouble("model"), 1e-9)
        assertEquals(7.20 - t.getDouble("pnl_gbp"), r.getDouble("cost_per"), 0.01)
        assertEquals(10 * 0.024, r.getDouble("slip"), 0.01)
        e.trialCheck(s); assertEquals("trial", s.getString("phase"))
    }

    @Test fun skipAndUnconfirmed() {
        val s = e.newState(); day("2026-01-08", true, s); e.skip(s)
        assertTrue(s.isNull("pending")); assertEquals(1, e.report(s).getInt("missed"))
        val s2 = e.newState(); day("2026-01-08", true, s2); day("2026-01-09", false, s2)
        assertEquals(1, e.report(s2).getInt("missed")); assertTrue(s2.isNull("position"))
        assertEquals("NONE", s2.getJSONObject("alert").getString("action"))
    }

    @Test fun trialUpgrade() {
        val s = e.newState()
        for ((d1, d2) in listOf("2026-01-05" to "2026-01-06", "2026-01-07" to "2026-01-08", "2026-01-08" to "2026-01-09")) {
            s.put("last_run", JSONObject.NULL); day(d1, true, s); e.filled(s, m.closes[d1]!!)
            s.put("last_run", JSONObject.NULL); day(d2, false, s); e.filled(s, m.closes[d2]!!)
        }
        now = Instant.parse("2026-03-01T21:00:00Z"); s.put("started", "2026-01-01")
        e.trialCheck(s)
        assertEquals("full", s.getString("phase")); assertEquals(2000.0, s.getDouble("exposure"), 0.0)
    }

    @Test fun checkNowIsPreviewMidday() {
        val s = e.newState(); now = Instant.parse("2026-01-05T15:00:00Z")
        m.sig = Signal("2026-01-05", 0.05, 0.2, 50.0, false, true, true)
        e.dailyJob(s, force = true)
        assertTrue(s.isNull("pending") && s.isNull("alert"))
        assertEquals("preview", s.getJSONArray("events").getJSONObject(0).getString("kind"))
    }

    @Test fun exitRemindersAndOverdue() {
        val s = e.newState(); day("2026-01-05", true, s)
        val txt = s.getJSONObject("alert").getString("text")
        assertTrue(txt, "Exit plan" in txt && "Tue 06 Jan" in txt && "20:50" in txt)
        e.lastCallJob(s); assertTrue(s.getJSONObject("alert").getBoolean("last_call"))
        assertNull(e.overdue(s, Instant.parse("2026-01-05T20:59:00Z")))
        assertTrue("skipped" in e.overdue(s, Instant.parse("2026-01-05T21:05:00Z"))!!)
        e.filled(s, 25000.0)
        e.headsupJob(s, LocalDate.parse("2026-01-06")); assertTrue("20:50" in s.getJSONObject("reminder").getString("text"))
        day("2026-01-06", false, s); assertEquals("SELL", s.getJSONObject("alert").getString("action")); assertTrue(s.isNull("reminder"))
        now = Instant.parse("2026-01-06T21:05:00Z"); notes.clear(); e.overdueJob(s)
        assertEquals(listOf("IBS: SELL not confirmed"), notes)
        e.filled(s, 25100.0); assertNull(e.overdue(s))
        val s2 = e.newState(); e.headsupJob(s2, LocalDate.parse("2026-01-06")); assertTrue(s2.isNull("reminder"))
    }

    @Test fun fridayAlwaysSells() {
        val s = e.newState(); day("2026-01-08", true, s); e.filled(s, 25000.0)
        assertTrue("Fri 09 Jan" in s.getJSONObject("position").getString("exit_plan"))
        m.sig = Signal("2026-01-09", 0.05, 0.2, 3.0, true, true, false); m.level = 25050.0
        e.dailyJob(s)
        val a = s.getJSONObject("alert")
        assertEquals("SELL", a.getString("action")); assertTrue("Friday" in a.getString("text"))
        val s2 = e.newState(); e.dailyJob(s2)
        assertEquals("NONE", s2.getJSONObject("alert").getString("action")); assertTrue("Friday" in s2.getJSONObject("alert").getString("text"))
    }

    @Test fun triggerAndVolatility() {
        val up = (0 until 62).map { 400.0 + it }
        assertEquals(461.0, Rules.trigger(up, 0.5, 470.0, 460.0), 0.01)
        assertEquals(463.0, Rules.trigger(up, 0.2, 470.0, 460.0), 0.01)
        val down = (0 until 60).map { 400.0 + it } + 440.0 + 430.0
        val t = Rules.trigger(down, 0.5, 470.0, 420.0)
        assertTrue(t > 425.0); assertEquals(10.0, Rules.rsi2(down + (t - 0.01)), 0.1)
        val v = Rules.volStats(List(260) { if (it % 2 == 0) 100.0 else 101.0 })!!
        assertEquals(v.first, v.second, 0.05); assertNull(Rules.volStats(listOf(1.0, 2.0)))
    }

    @Test fun watchAndSwing() {
        val s = e.newState()
        val base = Signal("2026-01-06", 0.4, 0.2, 30.0, false, false, false, 500.0, 496.0, 2.6, 1.3)
        val w = e.watchInfo(s, base, "at 20:50 UK")
        assertEquals("possible", w.getString("status"))
        val txt = w.getString("text")
        assertTrue(txt, "496.00" in txt && "0.8%" in txt && "20:50" in txt && "±£13" in txt && "±£26" in txt && "2.0×" in txt)
        assertEquals("unlikely", e.watchInfo(s, base.copy(trigger = 480.0)).getString("status"))
        assertEquals("likely", e.watchInfo(s, base.copy(raw = true, signal = true, trigger = 505.0)).getString("status"))
        assertEquals("friday", e.watchInfo(s, base.copy(friday = true)).getString("status"))
        assertTrue("normal level" in e.swingText(500.0, base.copy(vol20 = 1.3)))
        m.sig = base; notes.clear(); e.watchJob(s, LocalDate.parse("2026-01-06"))
        assertEquals(listOf("IBS: buy possible tonight"), notes)
        m.sig = base.copy(trigger = 480.0); notes.clear(); e.watchJob(s, LocalDate.parse("2026-01-06"))
        assertTrue(notes.isEmpty()); assertEquals("unlikely", s.getJSONObject("watch").getString("status"))
        m.sig = base.copy(ibsToday = 0.05, raw = true, signal = true); m.level = 25000.0; m.closes["2026-01-06"] = 25000.0
        now = Instant.parse("2026-01-06T20:50:00Z"); e.dailyJob(s)
        assertTrue(s.isNull("watch")); assertEquals("BUY", s.getJSONObject("alert").getString("action"))
        assertTrue("±£13" in s.getJSONObject("alert").getString("text"))
        val s3 = e.newState(); now = Instant.parse("2026-01-06T15:00:00Z"); m.sig = base; e.dailyJob(s3, force = true)
        assertEquals("possible", s3.getJSONObject("watch").getString("status")); assertTrue(s3.isNull("alert"))
    }

    @Test fun scheduleOrder() {
        var t = Instant.parse("2026-01-06T12:00:00Z"); val got = mutableListOf<String>()
        repeat(5) { val j = e.nextJob(t); got += "${j.kind}@${j.time}"; t = j.time }
        assertEquals(listOf("headsup@2026-01-06T18:00:00Z", "watch@2026-01-06T19:00:00Z", "decide@2026-01-06T20:50:00Z",
            "lastcall@2026-01-06T20:56:00Z", "overdue@2026-01-06T21:05:00Z"), got)
        assertEquals(Instant.parse("2026-01-12T20:50:00Z"), e.nextDecision(Instant.parse("2026-01-09T21:00:00Z")))   // Fri -> Mon
        assertEquals(Instant.parse("2026-11-27T17:50:00Z"), e.nextDecision(Instant.parse("2026-11-26T12:00:00Z")))   // half-day after Thanksgiving
        assertNotNull(e.unitsFor(500.0, 27000.0, 1.3))
        assertFalse(Nyse.isSession(LocalDate.of(2026, 7, 3)))
    }

    @Test fun trendCalendar() {
        assertTrue(e.isMonthEnd(LocalDate.of(2026, 11, 30)))
        assertFalse(e.isMonthEnd(LocalDate.of(2026, 11, 27)))
        assertEquals(LocalDate.of(2026, 12, 31), e.monthEndOnOrAfter(LocalDate.of(2026, 12, 1)))
        assertEquals(LocalDate.of(2026, 10, 30), e.lastMonthEndDue(Instant.parse("2026-11-30T21:19:00Z")))
        assertEquals(LocalDate.of(2026, 11, 30), e.lastMonthEndDue(Instant.parse("2026-11-30T21:21:00Z")))
        assertEquals(LocalDate.of(2026, 11, 30), e.nextMonthEnd(Instant.parse("2026-11-15T12:00:00Z")))
        assertEquals(LocalDate.of(2026, 12, 31), e.nextMonthEnd(Instant.parse("2026-11-30T21:21:00Z")))
        assertEquals(Instant.parse("2027-01-04T08:30:00Z"), e.trendMorningTime(LocalDate.of(2026, 12, 31)))   // 1 Jan is a holiday
    }

    @Test fun trendMomentumFromYahoo() {
        val ym = YahooMarket { res("yahoo_qqq_2y.json") }
        val series = ym.adjusted("QQQ")
        assertEquals(0.065, Rules.momentum(series, LocalDate.of(2026, 11, 27)), 0.001)   // matches the research script
        // month-end 30 Jan 2026 compares with month-end 31 Jan 2025 (not 30 Jan)
        val pts = listOf(LocalDate.of(2025, 1, 30) to 8.0, LocalDate.of(2025, 1, 31) to 10.0, LocalDate.of(2026, 1, 30) to 20.0)
        assertEquals(1.0, Rules.momentum(pts, LocalDate.of(2026, 1, 30)), 1e-9)
    }

    @Test fun trendMonthlyFlow() {
        val s = e.newState()
        now = Instant.parse("2026-11-30T21:25:00Z")
        assertTrue(e.trendCatchup(s))
        var plan = s.getJSONObject("trend").getJSONObject("plan")
        assertTrue(plan.getBoolean("pending"))
        val acts = plan.getJSONArray("actions")
        assertEquals(1, acts.length()); assertEquals("BUY", acts.getJSONObject(0).getString("action")); assertEquals("QQQ", acts.getJSONObject(0).getString("sym"))
        assertTrue(plan.getString("text"), "£667" in plan.getString("text") && "Tue 01 Dec" in plan.getString("text"))
        assertEquals("Trend: 1 order to place", notes.last())
        assertFalse(e.trendCatchup(s))                                   // already done for this month-end
        val j = e.trendNextJob(now, s); assertEquals("trendam", j.kind); assertEquals(Instant.parse("2026-12-01T08:30:00Z"), j.time)
        now = j.time; e.runJob(s, j); assertEquals("Trend: place your orders today", notes.last())
        e.trendSetCapital(s, 1000.0)
        assertTrue("£333" in s.getJSONObject("trend").getJSONObject("plan").getString("text"))
        e.trendDone(s)
        plan = s.getJSONObject("trend").getJSONObject("plan")
        assertFalse(plan.getBoolean("pending")); assertTrue(s.getJSONObject("trend").getJSONObject("holds").getBoolean("QQQ"))
        assertEquals("trend", e.trendNextJob(now, s).kind)
        // next month: Nasdaq turns down, bonds turn up -> sell one, buy the other
        m.mom = mapOf("QQQ" to -0.01, "TLT" to 0.02, "GLD" to -0.03)
        now = Instant.parse("2026-12-31T21:25:00Z")
        assertTrue(e.trendCatchup(s))
        val a2 = s.getJSONObject("trend").getJSONObject("plan").getJSONArray("actions")
        assertEquals(listOf("SELL QQQ", "BUY TLT"), (0 until a2.length()).map { a2.getJSONObject(it).let { x -> x.getString("action") + " " + x.getString("sym") } })
        assertEquals("Trend: 2 orders to place", notes.last())
        // user corrects holdings by hand instead of tapping done
        e.trendSetHold(s, "QQQ", false); e.trendSetHold(s, "TLT", true)
        assertFalse(s.getJSONObject("trend").getJSONObject("plan").getBoolean("pending"))
    }
}
