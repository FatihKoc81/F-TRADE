package com.ftrade.app

import android.Manifest
import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder
import java.text.NumberFormat
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import kotlin.math.abs

private const val API = "http://127.0.0.1:8000"
private const val START_BALANCE = 1000.0
/** Real-money bot on Render (Binance TR, 100 TRY budget). Read-only from the app. */
private const val LIVE_API = "https://f-trade-binance-tr-test.onrender.com"

private class LiveState {
    var loaded by mutableStateOf(false)
    var error by mutableStateOf("")
    var tryBalance by mutableStateOf(0.0)
    var coins by mutableStateOf("")
    var running by mutableStateOf(false)
    var live by mutableStateOf(false)
    var status by mutableStateOf("")
    var position by mutableStateOf("")
    var tradesToday by mutableStateOf(0)
    var lastTick by mutableStateOf("")
    var balances by mutableStateOf<List<Pair<String, Double>>>(emptyList())
    var log by mutableStateOf<List<String>>(emptyList())
    var budget by mutableStateOf("")
    /** day / week / month: (percent, TL) or null when there is no history yet. */
    var pnl by mutableStateOf<List<Pair<Double, Double>?>>(listOf(null, null, null))
    var equity by mutableStateOf(Double.NaN)
    var holdings by mutableStateOf<List<HoldingView>>(emptyList())
    var trades by mutableStateOf<List<LiveTrade>>(emptyList())
    var realized by mutableStateOf(Double.NaN)
}

/** One real-account round trip (open = not sold yet; sell price is then the current price). */
private data class LiveTrade(val symbol: String, val qty: Double, val buy: Double, val sell: Double?,
                             val pnl: Double?, val pct: Double?, val ts: Double, val open: Boolean)

private fun parseLiveTrades(res: JSONObject, live: LiveState) {
    live.trades = res.optJSONArray("trades").mapObjects {
        LiveTrade(it.optString("symbol"), it.optDouble("qty"), it.optDouble("buy_price"),
            it.optDoubleOrNull("sell_price"), it.optDoubleOrNull("pnl_try"), it.optDoubleOrNull("pnl_pct"),
            if (it.isNull("sell_ts")) it.optDouble("buy_ts") else it.optDouble("sell_ts"), it.optBoolean("open"))
    }
    live.realized = res.optDouble("realized_pnl_try", Double.NaN)
}

private suspend fun refreshTrades(live: LiveState, prefs: android.content.SharedPreferences) {
    val raw = runCatching { getUrl("$LIVE_API/trader/trades") }.getOrNull()
    val res = raw?.let { runCatching { JSONObject(it) }.getOrNull() }?.takeIf { it.has("trades") }
    if (res != null) prefs.edit().putString("live_trades", raw).apply()
    (res ?: runCatching { JSONObject(prefs.getString("live_trades", "{}")!!) }.getOrNull())?.let { parseLiveTrades(it, live) }
}

/** One balance of the real account: amount, last TRY price and value (null when there is no TRY pair). */
private data class HoldingView(val asset: String, val qty: Double, val price: Double?, val value: Double?, val locked: Boolean)

private val TrZone = java.util.TimeZone.getTimeZone("GMT+03:00")

/** Period P&L from value snapshots (ts seconds → TL); same rule as the server's equity.periods. */
private fun pnlPeriods(points: List<Pair<Long, Double>>, current: Double, nowMs: Long): List<Pair<Double, Double>?> {
    val pts = points.filter { it.second > 0 }.sortedBy { it.first }
    val cal = java.util.Calendar.getInstance(TrZone).apply {
        timeInMillis = nowMs; set(java.util.Calendar.HOUR_OF_DAY, 0); set(java.util.Calendar.MINUTE, 0)
        set(java.util.Calendar.SECOND, 0); set(java.util.Calendar.MILLISECOND, 0)
    }
    val day = cal.timeInMillis / 1000
    val week = day - ((cal.get(java.util.Calendar.DAY_OF_WEEK) + 5) % 7) * 86400L
    val month = day - (cal.get(java.util.Calendar.DAY_OF_MONTH) - 1) * 86400L
    return listOf(day, week, month).map { start ->
        val base = pts.firstOrNull { it.first >= start } ?: pts.lastOrNull()
        base?.let { (current - it.second) / it.second * 100 to (current - it.second) }
    }
}

private suspend fun refreshPnl(live: LiveState, prefs: android.content.SharedPreferences) {
    val res = JSONObject(getUrl("$LIVE_API/trader/pnl"))
    val eq = res.optString("equity_try").toDoubleOrNull() ?: return
    // Render's disk is wiped on deploys: keep the history on the phone too (one value per 15 min).
    val merged = sortedMapOf<Long, Double>()
    runCatching { JSONArray(prefs.getString("pnl_snaps", "[]")) }.getOrNull()?.let { a ->
        for (i in 0 until a.length()) a.optJSONArray(i)?.let { merged[it.optLong(0) / 900 * 900] = it.optDouble(1) }
    }
    res.optJSONArray("snapshots")?.let { a ->
        for (i in 0 until a.length()) a.optJSONArray(i)?.let { merged.putIfAbsent(it.optLong(0) / 900 * 900, it.optDouble(1)) }
    }
    val now = System.currentTimeMillis()
    merged.putIfAbsent(now / 1000 / 900 * 900, eq)
    val keep = merged.filterKeys { it > now / 1000 - 40 * 86400L }
    prefs.edit().putString("pnl_snaps", JSONArray(keep.map { JSONArray().put(it.key).put(it.value) }).toString()).apply()
    live.pnl = pnlPeriods(keep.map { it.key to it.value }, eq, now)
    live.holdings = res.optJSONArray("holdings").mapObjects {
        HoldingView(it.optString("asset"), it.optString("quantity").toDoubleOrNull() ?: 0.0,
            it.optString("price_try").toDoubleOrNull(), it.optString("value_try").toDoubleOrNull(),
            (it.optString("locked").toDoubleOrNull() ?: 0.0) > 0)
    }
    live.equity = eq
}

private suspend fun refreshLive(live: LiveState, prefs: android.content.SharedPreferences) {
    runCatching { refreshPnl(live, prefs) }
    runCatching { refreshTrades(live, prefs) }
    try {
        val st = JSONObject(getUrl("$LIVE_API/trader/auto/status"))
        live.running = st.optBoolean("running") && st.optBoolean("enabled")
        live.live = st.optBoolean("live_trading_enabled")
        val tick = st.optJSONObject("last_tick")
        live.status = tick?.optString("reason").orEmpty()
        live.lastTick = tick?.optString("t").orEmpty().let { if (it.length >= 16) it.substring(11, 16) + " UTC" else it }
        live.tradesToday = st.optJSONObject("risk")?.optInt("trades_today") ?: 0
        val lg = st.optJSONArray("log")
        live.log = if (lg == null) emptyList() else (lg.length() - 1 downTo maxOf(0, lg.length() - 6)).map { i ->
            val e = lg.getJSONObject(i); val t = e.optString("t")
            val hm = runCatching { val h = t.substring(11, 13).toInt(); "%02d:%s".format((h + 3) % 24, t.substring(14, 16)) }.getOrDefault("")
            hm + "|" + e.optString("event") + "|" + e.optString("detail").ifEmpty { e.optString("symbol") }
        }
        val ps = st.optJSONArray("positions")
        live.position = if (ps != null) (0 until ps.length()).joinToString(" ") { ps.getJSONObject(it).optString("symbol").substringBefore("_") }
            else st.optJSONObject("position")?.optString("symbol")?.substringBefore("_").orEmpty()
        val acc = JSONObject(getUrl("$LIVE_API/binance-tr/account"))
        val bal = acc.optJSONArray("balances")
        var tl = 0.0; val other = mutableListOf<String>()
        if (bal != null) for (i in 0 until bal.length()) {
            val b = bal.getJSONObject(i); val t = b.optString("total").toDoubleOrNull() ?: 0.0
            if (b.optString("asset") == "TRY") tl = t else if (t > 0) other += b.optString("asset")
        }
        live.balances = if (bal == null) emptyList() else (0 until bal.length()).map { bal.getJSONObject(it) }
            .map { it.optString("asset") to (it.optString("total").toDoubleOrNull() ?: 0.0) }.filter { it.second > 0 }
        live.budget = runCatching { JSONObject(getUrl("$LIVE_API/trader/config")).optString("budget_try") }.getOrDefault("")
        live.tryBalance = tl; live.coins = other.joinToString(", ")
        live.error = ""; live.loaded = true
    } catch (e: Exception) {
        live.error = "Canlı bot sunucusuna ulaşılamadı"
    }
}

// Palette taken from the approved F-TRADE logo and portfolio mockup.
private val Bg = Color(0xFF02060D)
private val BgTop = Color(0xFF061428)
private val Panel = Color(0xFF07111F)
private val PanelHi = Color(0xFF0B1A2E)
private val Line = Color(0xFF16345A)
private val Neon = Color(0xFF1E90FF)
private val NeonSoft = Color(0xFF5DB3FF)
private val Up = Color(0xFF2BE36F)
private val Down = Color(0xFFFF4D5E)
private val Warn = Color(0xFFFFB86B)
private val Muted = Color(0xFF8FA3BF)
private val White = Color(0xFFF2F6FB)

private data class PositionView(
    val symbol: String, val qty: Double, val entry: Double, val current: Double,
    val value: Double, val pnl: Double, val pnlPct: Double, val strategies: String
)
private data class TradeView(val side: String, val symbol: String, val qty: Double, val price: Double,
                             val pnl: Double, val ts: Double, val reason: String)
private data class CoinView(val symbol: String, val price: Double, val volume: Double, val change: Double)
private data class AgentView(val name: String, val state: String, val detail: String)
private data class BotView(val bot: String, val label: String, val weight: Double, val trades: Int,
                           val winRate: Double?, val suspended: Boolean, val votes: Int)
private data class DecisionView(val ts: Double, val by: String, val action: String, val symbol: String, val reason: String)
private data class StrategyView(val name: String, val label: String, val weight: Double, val trades: Int,
                                val winRate: Double?, val expectancy: Double?, val btTrades: Int)

private class UiState {
    var online by mutableStateOf(false)
    /** Learning engine / agents reachable (local server or the live bot on Render). */
    var brainOnline by mutableStateOf(false)
    var status by mutableStateOf("Sunucuya bağlanılıyor…")
    var autoEnabled by mutableStateOf(false)
    var cash by mutableDoubleStateOf(START_BALANCE)
    var equity by mutableDoubleStateOf(START_BALANCE)
    var realized by mutableDoubleStateOf(0.0)
    var fees by mutableDoubleStateOf(0.0)
    var winRate by mutableStateOf<Double?>(null)
    var closedTrades by mutableIntStateOf(0)
    var tradeCount by mutableIntStateOf(0)
    var bought by mutableDoubleStateOf(Double.NaN)
    var halted by mutableStateOf(false)
    var haltReason by mutableStateOf("")
    var regime by mutableStateOf("neutral")
    var riskMult by mutableDoubleStateOf(1.0)
    var positions by mutableStateOf<List<PositionView>>(emptyList())
    var trades by mutableStateOf<List<TradeView>>(emptyList())
    var coins by mutableStateOf<List<CoinView>>(emptyList())
    var agents by mutableStateOf<List<AgentView>>(emptyList())
    var ceo by mutableStateOf<AgentView?>(null)
    var managers by mutableStateOf<List<AgentView>>(emptyList())
    var bots by mutableStateOf<List<BotView>>(emptyList())
    var decisions by mutableStateOf<List<DecisionView>>(emptyList())
    var spreads by mutableStateOf<JSONObject?>(null)
    var dex by mutableStateOf<JSONObject?>(null)
    var candidates by mutableStateOf<List<String>>(emptyList())
    var diagnostics by mutableStateOf<List<String>>(emptyList())
    var equityCurve by mutableStateOf<List<Double>>(emptyList())
    var strategies by mutableStateOf<List<StrategyView>>(emptyList())
    var generation by mutableIntStateOf(0)
    var params by mutableStateOf("—")
    var optimizerNote by mutableStateOf("Henüz optimizasyon yapılmadı")
    var optimizing by mutableStateOf(false)
    var lastCycle by mutableStateOf("—")
    var lastError by mutableStateOf("")
    var actionError by mutableStateOf("")
    var busy by mutableStateOf(false)
    var serverOutdated by mutableStateOf(false)
    var pricesLive by mutableStateOf(true)
    var marketError by mutableStateOf("")

    val positionsValue get() = positions.sumOf { it.value }
    val openPnl get() = positions.sumOf { it.pnl }
    val totalPnl get() = equity - START_BALANCE
}

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { FTradeApp() }
    }
}

/** Learning engine + agents: the phone's own server if it runs, else the live bot on Render. */
private fun brainApi(ui: UiState) = if (ui.online) API else LIVE_API

private suspend fun api(path: String, method: String = "GET", base: String = API): JSONObject = withContext(Dispatchers.IO) {
    val connection = (URL(base + path).openConnection() as HttpURLConnection).apply {
        requestMethod = method
        connectTimeout = 15000
        readTimeout = if (method == "POST") 180000 else 60000
        setRequestProperty("Accept", "application/json")
    }
    try {
        val code = connection.responseCode
        val stream = if (code in 200..299) connection.inputStream else connection.errorStream
        val body = stream?.bufferedReader()?.use { it.readText() } ?: ""
        if (code !in 200..299) {
            val detail = runCatching { JSONObject(body).optString("detail") }.getOrNull()
            error(detail?.takeIf { it.isNotBlank() } ?: "Sunucu HTTP $code")
        }
        JSONObject(body)
    } finally {
        connection.disconnect()
    }
}

private inline fun <T> JSONArray?.mapObjects(block: (JSONObject) -> T): List<T> =
    if (this == null) emptyList() else (0 until length()).map { block(getJSONObject(it)) }

private fun JSONObject.optDoubleOrNull(key: String): Double? =
    if (isNull(key) || !has(key)) null else optDouble(key).takeUnless { it.isNaN() }

private const val BINANCE = "https://api.binance.com"
private const val REQUIRED_SERVER = "1.8.0"
private val STABLE_BASES = setOf("USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "USDS", "EUR",
    "AEUR", "EURI", "XUSD", "USD1", "BFUSD", "PAXG")

private suspend fun getUrl(url: String): String = withContext(Dispatchers.IO) {
    val connection = (URL(url).openConnection() as HttpURLConnection).apply {
        connectTimeout = 15000; readTimeout = 30000; setRequestProperty("Accept", "application/json")
    }
    try {
        if (connection.responseCode !in 200..299) error("HTTP ${connection.responseCode}")
        connection.inputStream.bufferedReader().use { it.readText() }
    } finally { connection.disconnect() }
}

/** Market list straight from Binance, used when the local server cannot provide it. */
private suspend fun binanceTop(): List<CoinView> {
    val rows = JSONArray(getUrl("$BINANCE/api/v3/ticker/24hr"))
    return (0 until rows.length()).mapNotNull { i ->
        val r = rows.getJSONObject(i)
        val symbol = r.optString("symbol")
        val base = symbol.removeSuffix("USDT")
        val price = r.optString("lastPrice").toDoubleOrNull() ?: 0.0
        val volume = r.optString("quoteVolume").toDoubleOrNull() ?: 0.0
        if (!symbol.endsWith("USDT") || base in STABLE_BASES || price <= 0 || volume <= 0 ||
            base.endsWith("UP") || base.endsWith("DOWN") || base.endsWith("BULL") || base.endsWith("BEAR")) null
        else CoinView(base, price, volume, r.optString("priceChangePercent").toDoubleOrNull() ?: 0.0)
    }.sortedByDescending { it.volume }.take(100)
}

private suspend fun binancePrices(symbols: List<String>): Map<String, Double> {
    val query = URLEncoder.encode(JSONArray(symbols).toString(), "UTF-8")
    val rows = JSONArray(getUrl("$BINANCE/api/v3/ticker/price?symbols=$query"))
    return (0 until rows.length()).associate { i ->
        val r = rows.getJSONObject(i)
        r.optString("symbol") to (r.optString("price").toDoubleOrNull() ?: 0.0)
    }
}

private fun versionAtLeast(version: String, required: String): Boolean {
    val a = version.split(".").map { it.toIntOrNull() ?: 0 }
    val b = required.split(".").map { it.toIntOrNull() ?: 0 }
    for (i in 0 until maxOf(a.size, b.size)) {
        val x = a.getOrElse(i) { 0 }; val y = b.getOrElse(i) { 0 }
        if (x != y) return x > y
    }
    return true
}

/**
 * Each section loads independently: one failing endpoint (for example an older Termux server
 * without /learning/status) must not blank the whole app or mark it offline.
 */
private suspend fun refresh(ui: UiState) {
    val health = runCatching { api("/health") }.getOrNull()
    ui.online = health?.optString("status") == "ok"
    val serverVersion = health?.optString("version").orEmpty()
    ui.serverOutdated = ui.online && !versionAtLeast(serverVersion.ifBlank { "0" }, REQUIRED_SERVER)

    val paper = if (ui.online) runCatching { api("/paper/status") }.getOrNull() else null
    if (paper != null) {
        ui.autoEnabled = paper.optBoolean("auto_enabled")
        ui.cash = paper.optDouble("cash_usdt", START_BALANCE)
        ui.fees = paper.optDouble("fees_paid_usdt", 0.0)
        ui.halted = paper.optBoolean("halted")
        ui.haltReason = paper.optString("halt_reason").takeUnless { it == "null" } ?: ""
        ui.regime = paper.optString("regime").takeUnless { it.isBlank() || it == "null" } ?: "neutral"
        ui.riskMult = paper.optJSONObject("risk")?.optDouble("risk_multiplier", 1.0) ?: 1.0
        ui.lastError = paper.optString("last_error").takeUnless { it == "null" } ?: ""
        val cycleTs = paper.optDouble("last_cycle", 0.0)
        ui.lastCycle = if (cycleTs > 0) clock(cycleTs) else "—"
        ui.trades = paper.optJSONArray("recent_trades").mapObjects {
            TradeView(it.optString("side"), it.optString("symbol").removeSuffix("USDT"),
                it.optDouble("qty"), it.optDouble("price"), it.optDouble("pnl"),
                it.optDouble("ts"), it.optString("reason"))
        }
        // Totals are computed from the trade list too, so older servers still show them.
        val sells = ui.trades.filter { it.side == "SELL" }
        ui.tradeCount = if (paper.has("trade_count")) paper.optInt("trade_count") else ui.trades.size
        ui.bought = paper.optDouble("bought_usdt", Double.NaN)
        ui.closedTrades = if (paper.has("closed_trades")) paper.optInt("closed_trades") else sells.size
        ui.realized = if (paper.has("realized_pnl_usdt")) paper.optDouble("realized_pnl_usdt") else sells.sumOf { it.pnl }
        ui.winRate = paper.optDoubleOrNull("win_rate")
            ?: if (sells.isNotEmpty()) sells.count { it.pnl > 0 }.toDouble() / sells.size else null

        val raw = paper.optJSONArray("positions").mapObjects {
            listOf(it.optString("symbol"), it.optDouble("qty"), it.optDouble("entry"),
                   it.optDouble("mark"), it.optString("strategies"))
        }
        val symbols = raw.map { it[0] as String }
        var live: Map<String, Double> = emptyMap()
        if (symbols.isNotEmpty()) {
            live = runCatching {
                val query = URLEncoder.encode(symbols.joinToString(","), "UTF-8")
                api("/market/prices?symbols=$query").optJSONArray("items")
                    .mapObjects { it.optString("symbol") to it.optDouble("price") }.toMap()
            }.getOrDefault(emptyMap())
            if (live.isEmpty()) live = runCatching { binancePrices(symbols) }.getOrDefault(emptyMap())
        }
        ui.pricesLive = symbols.isEmpty() || live.isNotEmpty()
        ui.positions = raw.map { r ->
            val symbol = r[0] as String
            val qty = r[1] as Double
            val entry = r[2] as Double
            val mark = (r[3] as Double).takeIf { it > 0 } ?: entry
            val current = live[symbol]?.takeIf { it > 0 } ?: mark
            val pnl = qty * current * 0.999 - qty * entry * 1.001
            PositionView(symbol.removeSuffix("USDT"), qty, entry, current, qty * current, pnl,
                if (entry > 0) pnl / (qty * entry) * 100 else 0.0, r[4] as String)
        }
        ui.equity = ui.cash + ui.positionsValue
    }

    val brain = brainApi(ui)
    val agentsJson = runCatching { api("/agents/status", base = brain) }.getOrNull()
    ui.brainOnline = agentsJson != null
    agentsJson?.let { agents ->
        ui.ceo = agents.optJSONObject("ceo")?.let { AgentView(it.optString("name"), it.optString("state"), it.optString("detail")) }
        ui.managers = agents.optJSONArray("managers").mapObjects {
            AgentView(it.optString("name"), it.optString("state"), it.optString("detail"))
        }
        ui.bots = agents.optJSONArray("bots").mapObjects {
            BotView(it.optString("bot"), it.optString("label"), it.optDouble("weight", 1.0), it.optInt("trades"),
                it.optDoubleOrNull("win_rate"), it.optBoolean("suspended"), it.optInt("votes_now"))
        }
        ui.decisions = agents.optJSONArray("decisions").mapObjects {
            DecisionView(it.optDouble("ts"), it.optString("by"), it.optString("action"),
                it.optString("symbol").removeSuffix("USDT").removeSuffix("TRY"), it.optString("reason"))
        }
        ui.agents = agents.optJSONArray("agents").mapObjects {
            AgentView(it.optString("name"), it.optString("state"), it.optString("detail"))
        }
        val cand = agents.optJSONArray("candidates")
        ui.candidates = (0 until (cand?.length() ?: 0)).map { cand!!.optString(it).removeSuffix("USDT").removeSuffix("TRY") }
        val diag = agents.optJSONObject("diagnostics")
        ui.diagnostics = diag?.keys()?.asSequence()?.map { s ->
            val d = diag.optJSONObject(s) ?: JSONObject()
            "${s.removeSuffix("USDT").removeSuffix("TRY")}  ${fmt2(d.optDouble("score"))}/${fmt2(d.optDouble("out_of"))}  ·  ${reasonTr(d.optString("reason"))}"
        }?.toList() ?: emptyList()
    }

    runCatching { api("/learning/status", base = brain) }.getOrNull()?.let { learning ->
        ui.generation = learning.optInt("generation")
        ui.optimizing = learning.optBoolean("optimizing")
        learning.optJSONObject("params")?.let {
            ui.params = "Eşik ${fmt2(it.optDouble("threshold"))} · Stop ${fmt2(it.optDouble("stop_atr"))} ATR · Hedef ${fmt2(it.optDouble("tp_r"))}R"
        }
        ui.strategies = learning.optJSONArray("strategies").mapObjects {
            StrategyView(it.optString("name"), it.optString("label"), it.optDouble("weight", 1.0),
                it.optInt("trades"), it.optDoubleOrNull("win_rate"), it.optDoubleOrNull("expectancy_r"),
                it.optInt("backtest_trades"))
        }
        val runs = learning.optJSONArray("runs")
        ui.optimizerNote = if (runs == null || runs.length() == 0) "Henüz optimizasyon yapılmadı" else {
            val r = runs.getJSONObject(0)
            val test = r.optJSONObject("test")
            val testText = if (test != null) " · test: ${test.optInt("trades")} işlem, ${fmt2(test.optDouble("expectancy_r"))}R/işlem" else ""
            "${clock(r.optDouble("ts"))} · ${r.optString("note")}$testText"
        }
    }

    if (ui.online) runCatching { api("/paper/equity") }.getOrNull()?.let { eq ->
        ui.equityCurve = eq.optJSONArray("points").mapObjects { it.optDouble("equity") }
    }
    if (ui.online) {
        ui.spreads = runCatching { api("/market/spreads") }.getOrNull()
        ui.dex = runCatching { api("/dex/status") }.getOrNull()
    }

    val serverCoins = if (ui.online) runCatching {
        api("/market/top").optJSONArray("items").mapObjects {
            CoinView(it.optString("symbol").removeSuffix("USDT"), it.optDouble("price"),
                it.optDouble("quote_volume_usdt"), it.optDouble("change_24h_pct", 0.0))
        }
    }.getOrNull() else null
    val coins = serverCoins?.takeIf { it.isNotEmpty() } ?: runCatching { binanceTop() }.getOrNull()
    if (coins != null) ui.coins = coins
    // The server's /market/top before v1.5.0 has no 24h change; take it from Binance directly.
    if (serverCoins != null && serverCoins.all { it.change == 0.0 }) {
        runCatching { binanceTop() }.getOrNull()?.associateBy { it.symbol }?.let { direct ->
            ui.coins = serverCoins.map { c -> direct[c.symbol]?.let { c.copy(change = it.change) } ?: c }
        }
    }
    ui.marketError = if (coins == null) "Piyasa verisi alınamadı: internet bağlantısını kontrol et." else ""

    ui.status = when {
        !ui.online -> "Yerel sunucuya ulaşılamıyor. Termux'ta: cd ~/F-TRADE && bash scripts/start-termux.sh"
        ui.serverOutdated -> "Termux sunucusu eski sürüm. Güncellemek için: cd ~/F-TRADE && git pull && bash scripts/start-termux.sh"
        else -> "Yerel F-TRADE motoru bağlı · Binance verisi güncel"
    }
}

// ------------------------------------------------------------------ formatting
private val us2 = NumberFormat.getNumberInstance(Locale.US).apply { minimumFractionDigits = 2; maximumFractionDigits = 2 }
private fun fmt2(v: Double) = if (v.isNaN()) "—" else us2.format(v)
private val subscripts = "₀₁₂₃₄₅₆₇₈₉"
private fun price(v: Double): String {
    if (v > 0 && v < 0.001) {
        // 0.000004521 -> 0.0₅4521 (crypto-style zero count) so tiny prices fit in a table cell.
        val plain = java.math.BigDecimal(v).round(java.math.MathContext(4)).toPlainString()
        val decimals = plain.substringAfter(".")
        val zeros = decimals.takeWhile { it == '0' }.length
        val digits = decimals.drop(zeros).trimEnd('0').ifEmpty { "0" }
        return "0.0" + zeros.toString().map { subscripts[it - '0'] }.joinToString("") + digits
    }
    val digits = when { v >= 1000 -> 2; v >= 1 -> 4; else -> 5 }
    return NumberFormat.getNumberInstance(Locale.US).apply { minimumFractionDigits = digits; maximumFractionDigits = digits }.format(v)
}
private fun qty(v: Double): String = when {
    v >= 1_000_000_000 -> fmt2(v / 1_000_000_000) + "B"
    v >= 1_000_000 -> fmt2(v / 1_000_000) + "M"
    v >= 10_000 -> fmt2(v / 1_000) + "K"
    else -> NumberFormat.getNumberInstance(Locale.US).apply {
        minimumFractionDigits = 2; maximumFractionDigits = when { v >= 100 -> 2; v >= 1 -> 3; else -> 5 }
    }.format(v)
}
private fun signed(v: Double) = (if (v > 0) "+" else "") + fmt2(v)
private fun clock(ts: Double) = SimpleDateFormat("HH:mm:ss", Locale("tr", "TR")).format(Date((ts * 1000).toLong()))
private fun pnlColor(v: Double) = if (v >= 0) Up else Down
private fun reasonTr(reason: String) = when {
    reason == "bear_market_filter" -> "düşüş trendi filtresi"
    reason == "volatility_filter" -> "oynaklık filtresi"
    reason == "fee_filter" -> "hedef komisyonu karşılamıyor"
    reason == "no_setup" -> "kurulum yok"
    reason == "insufficient_history" -> "yetersiz geçmiş"
    reason == "risk_off_regime" -> "BTC düşüşte, alım yok"
    reason == "weak_vs_btc" -> "BTC'den zayıf"
    reason.startsWith("solo:") -> "tek bot: " + reason.removePrefix("solo:")
    reason.startsWith("weak:") -> "zayıf: " + reason.removePrefix("weak:")
    else -> reason
}
private fun exitTr(reason: String) = when (reason) {
    "stop_loss" -> "zarar kes"; "take_profit" -> "kâr al"; "trail_stop" -> "iz süren stop"
    "breakeven" -> "başa baş"; "time_exit" -> "süre doldu"; "trend_exit" -> "trend döndü"
    else -> reason
}

// ------------------------------------------------------------------ app shell
@Composable
fun FTradeApp() {
    var splash by remember { mutableStateOf(true) }
    LaunchedEffect(Unit) { delay(1400); splash = false }
    // The terminal is a fixed dashboard: keep text at design size even when the phone's
    // font-size setting is enlarged, otherwise values get cut off.
    val density = androidx.compose.ui.platform.LocalDensity.current
    CompositionLocalProvider(androidx.compose.ui.platform.LocalDensity provides
            androidx.compose.ui.unit.Density(density.density, fontScale = 1f)) {
    MaterialTheme(colorScheme = darkColorScheme(primary = Neon, background = Bg, surface = Panel,
        onPrimary = White, onBackground = White, onSurface = White)) {
        Box(Modifier.fillMaxSize().background(Bg)) {
            FTradeScreen()
            AnimatedVisibility(visible = splash, enter = fadeIn(), exit = fadeOut()) {
                Box(Modifier.fillMaxSize().background(Color.Black), contentAlignment = Alignment.Center) {
                    Image(painterResource(R.drawable.ftrade_logo_full), contentDescription = "F-TRADE",
                        modifier = Modifier.fillMaxWidth(0.92f), contentScale = ContentScale.FillWidth)
                }
            }
        }
    }
    }
}

@Composable
private fun FTradeScreen() {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val ui = remember { UiState() }
    var tab by remember { mutableIntStateOf(0) }
    var confirmReset by remember { mutableStateOf(false) }
    val notificationPermission = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { }

    val update = remember { UpdateState() }
    val installedVersion = remember { Updater.installedVersion(context) }
    val live = remember { LiveState() }
    val livePrefs = remember { context.getSharedPreferences("ftrade_live", android.content.Context.MODE_PRIVATE) }
    var updateDialog by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { while (true) { refreshLive(live, livePrefs); delay(30000) } }

    LaunchedEffect(Unit) {
        while (true) { refresh(ui); delay(15000) }
    }
    LaunchedEffect(Unit) {
        if (!Updater.installedFromPlay(context)) while (true) { checkForUpdate(update, installedVersion); delay(30 * 60 * 1000L) }
    }

    val installPermission = rememberLauncherForActivityResult(ActivityResultContracts.StartActivityForResult()) {
        val file = update.file
        if (file != null && Updater.hasInstallPermission(context)) {
            try {
                Updater.install(context, file)
                update.message = "Kurulum ekranı açıldı. Android'de Güncelle'ye dokun."
            } catch (e: Exception) {
                update.message = "Kurulum başlatılamadı: ${e.message ?: "hata"}"
            }
        } else update.message = "Android kurulum izni verilmedi. Yeniden denemek için KUR'a dokun."
    }

    fun installReady(file: java.io.File) {
        if (!Updater.hasInstallPermission(context)) {
            update.message = "Android'de bu kaynaktan yüklemeye izin ver ve geri dön."
            installPermission.launch(Updater.permissionIntent(context))
        } else {
            Updater.install(context, file)
            update.message = "Kurulum ekranı açıldı. Android'de Güncelle'ye dokun."
        }
    }

    fun startUpdate() {
        if (update.downloading || update.userUpdate) return
        if (Updater.installedFromPlay(context)) {
            try { Updater.openPlay(context) }
            catch (e: Exception) { update.message = "Google Play açılamadı." }
            return
        }
        update.userUpdate = true
        scope.launch {
            try {
                val cached = update.file?.takeIf { it.exists() }
                if (cached != null) {
                    installReady(cached)
                    return@launch
                }
                // A manual request must finish even if the periodic check was already running.
                while (update.checking) delay(100)
                if (!checkForUpdate(update, installedVersion) || !update.available) {
                    if (update.release != null && !update.available) update.message = "F-TRADE güncel."
                    return@launch
                }
                val release = update.release ?: return@launch
                update.downloading = true
                update.progress = 0f
                update.message = ""
                val file = Updater.download(context, release) { update.progress = it }
                update.file = file
                installReady(file)
            } catch (e: kotlinx.coroutines.CancellationException) { throw e }
            catch (e: Exception) {
                update.message = "Güncelleme başarısız: ${e.message ?: "bilinmeyen hata"}"
            } finally {
                update.downloading = false
                update.userUpdate = false
            }
        }
    }
    fun updateServer() {
        ui.busy = true; update.serverMessage = "Sunucu güncelleniyor…"
        scope.launch {
            update.serverMessage = try {
                val result = api("/system/update", "POST")
                delay(20000)  // the server restarts itself after pulling
                refresh(ui)
                if (ui.online && !ui.serverOutdated) "Sunucu güncellendi: ${result.optString("summary")}"
                else "Güncelleme indirildi, sunucu yeniden başlıyor. Biraz sonra tekrar bak."
            } catch (e: Exception) {
                "Uygulamadan güncellenemedi (${e.message}). Termux'ta bir kez çalıştır: cd ~/F-TRADE && git pull && bash scripts/start-termux.sh"
            }
            ui.busy = false
        }
    }

    fun action(path: String, base: String = API, after: () -> Unit = {}) {
        ui.busy = true; ui.actionError = ""
        scope.launch {
            try { api(path, "POST", base); after(); refresh(ui) }
            catch (e: Exception) { ui.actionError = e.message ?: "İşlem başarısız" }
            ui.busy = false
        }
    }
    val onStart = {
        if (Build.VERSION.SDK_INT >= 33) notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        action("/paper/auto/start") { context.startForegroundService(Intent(context, FTradeKeepAliveService::class.java)) }
    }
    val onStop = { action("/paper/auto/stop") { context.stopService(Intent(context, FTradeKeepAliveService::class.java)) } }

    if (updateDialog) UpdateDialog(update, installedVersion, { startUpdate() }) { updateDialog = false }

    if (confirmReset) {
        AlertDialog(
            onDismissRequest = { confirmReset = false },
            containerColor = PanelHi,
            title = { Text("Sanal hesabı sıfırla", color = White) },
            text = { Text("Cüzdan 1.000 USDT'ye döner, açık pozisyonlar ve işlem geçmişi silinir. Öğrenme motorunun bildikleri (strateji ağırlıkları ve parametreler) korunur.", color = Muted) },
            confirmButton = { TextButton(onClick = { confirmReset = false; action("/paper/reset") }) { Text("SIFIRLA", color = Down) } },
            dismissButton = { TextButton(onClick = { confirmReset = false }) { Text("VAZGEÇ", color = NeonSoft) } }
        )
    }

    Scaffold(
        modifier = Modifier.fillMaxSize(),
        containerColor = Color.Transparent,
        bottomBar = { BottomNav(tab) { tab = it } }
    ) { inner ->
        Column(
            Modifier.fillMaxSize().background(Brush.verticalGradient(listOf(BgTop, Bg, Bg))).padding(inner)
                .padding(horizontal = 12.dp).padding(top = 8.dp, bottom = 4.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Header(ui.online || (live.loaded && live.error.isEmpty())) { updateDialog = true; startUpdate() }
            if (tab == 0) {
                // Compact notices so the portfolio page keeps its fixed layout.
                if (update.available) NoticePill("Yeni sürüm v${update.release?.version} · İNDİR VE KUR", Neon) { tab = 3; startUpdate() }
                LivePage(live, Modifier.weight(1f))
            } else {
                LazyColumn(
                    Modifier.weight(1f).fillMaxWidth(),
                    verticalArrangement = Arrangement.spacedBy(12.dp),
                    contentPadding = PaddingValues(bottom = 16.dp)
                ) {
                    if (!ui.online || ui.serverOutdated) item { ServerBanner(ui) }
                    if (tab == 3 || update.available) item {
                        UpdateCard(update, installedVersion, ui, { startUpdate() }, { updateServer() }) {
                            startUpdate()
                        }
                    }
                    when (tab) {
                        1 -> analysisTab(ui, live) { action("/learning/optimize", brainApi(ui)) }
                        2 -> marketTab(ui) { path -> action(path) }
                        else -> summaryTab(ui, onStart, onStop) { confirmReset = true }
                    }
                }
            }
        }
    }
}

@Composable
private fun NoticePill(text: String, color: Color, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(color.copy(alpha = 0.14f))
            .border(1.dp, color.copy(alpha = 0.6f), RoundedCornerShape(10.dp)).clickable(onClick = onClick)
            .padding(horizontal = 12.dp, vertical = 7.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Box(Modifier.size(7.dp).clip(CircleShape).background(color))
        Spacer(Modifier.width(8.dp))
        Text(text, color = White, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun Header(online: Boolean, onLogo: () -> Unit = {}) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Image(painterResource(R.drawable.ftrade_icon), contentDescription = "F-TRADE logosu · güncelleme",
            modifier = Modifier.size(60.dp).clip(RoundedCornerShape(14.dp)).clickable(onClick = onLogo))
        Spacer(Modifier.width(8.dp))
        Column(Modifier.weight(1f)) {
            Text("F-TRADE", fontSize = 30.sp, fontWeight = FontWeight.Black, fontStyle = FontStyle.Italic,
                letterSpacing = 0.5.sp, maxLines = 1,
                style = TextStyle(brush = Brush.linearGradient(listOf(Color(0xFF2E9BFF), Color(0xFFE8EEF5), Color(0xFFB8C4D2), Color(0xFFF4F7FA)))))
            Text("DIGITAL ASSET / LIVE TERMINAL", color = White.copy(alpha = 0.85f), fontSize = 9.sp, letterSpacing = 0.3.sp,
                maxLines = 1, softWrap = false, overflow = TextOverflow.Clip)
        }
        val tint = if (online) Up else Warn
        Row(
            Modifier.shadow(6.dp, RoundedCornerShape(50), ambientColor = tint, spotColor = tint)
                .clip(RoundedCornerShape(50)).background(Color(0xFF06231C).copy(alpha = if (online) 1f else 0.35f))
                .border(1.5.dp, tint.copy(alpha = 0.7f), RoundedCornerShape(50))
                .padding(horizontal = 12.dp, vertical = 9.dp),
            verticalAlignment = Alignment.CenterVertically
        ) {
            Box(Modifier.size(9.dp).clip(CircleShape).background(tint))
            Spacer(Modifier.width(7.dp))
            Text(if (online) "BAĞLI" else "ÇEVRİMDIŞI", color = White, fontSize = 12.sp, fontWeight = FontWeight.Black)
        }
    }
}

private class UpdateState {
    var release by mutableStateOf<Updater.Release?>(null)
    var available by mutableStateOf(false)
    var checking by mutableStateOf(false)
    var userUpdate by mutableStateOf(false)
    var downloading by mutableStateOf(false)
    var progress by mutableFloatStateOf(0f)
    var file by mutableStateOf<java.io.File?>(null)
    var message by mutableStateOf("")
    var serverMessage by mutableStateOf("")
    var lastCheck by mutableStateOf("")
}

private suspend fun checkForUpdate(update: UpdateState, installed: String): Boolean {
    if (update.checking || update.downloading) return false
    update.checking = true
    return try {
        val release = Updater.latest()
        if (update.release != release) update.file = null
        update.release = release
        update.available = Updater.isNewer(release.version, installed)
        if (!update.available) update.file = null
        update.lastCheck = clock(System.currentTimeMillis() / 1000.0)
        if (update.message.startsWith("Kontrol")) update.message = ""
        true
    } catch (e: kotlinx.coroutines.CancellationException) { throw e }
    catch (e: Exception) {
        update.release = null
        update.available = false
        update.message = "Kontrol edilemedi: ${e.message ?: "bağlantı hatası"}"
        false
    } finally { update.checking = false }
}

@Composable
private fun UpdateCard(update: UpdateState, installed: String, ui: UiState, onDownload: () -> Unit,
                       onServerUpdate: () -> Unit, onCheck: () -> Unit) {
    GlowCard {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("GÜNCELLEME", color = White, fontSize = 14.sp, fontWeight = FontWeight.Black, modifier = Modifier.weight(1f))
            Text(if (update.available) "● YENİ SÜRÜM" else "● GÜNCEL", color = if (update.available) Warn else Up,
                fontSize = 11.sp, fontWeight = FontWeight.Bold)
        }
        Spacer(Modifier.height(4.dp))
        val latest = update.release?.version
        Text("Yüklü: v$installed" + (latest?.let { "  ·  Son sürüm: v$it" } ?: "") +
                (if (update.lastCheck.isNotBlank()) "  ·  kontrol ${update.lastCheck}" else ""),
            color = Muted, fontSize = 11.sp)
        if (update.downloading) {
            Spacer(Modifier.height(8.dp))
            if (update.progress >= 0f) {
                LinearProgressIndicator(progress = { update.progress }, modifier = Modifier.fillMaxWidth().height(6.dp),
                    color = Neon, trackColor = Line)
                Text("İndiriliyor… %${(update.progress * 100).toInt()}", color = NeonSoft, fontSize = 11.sp)
            } else {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth().height(6.dp), color = Neon, trackColor = Line)
                Text("İndiriliyor…", color = NeonSoft, fontSize = 11.sp)
            }
        }
        Spacer(Modifier.height(8.dp))
        if (update.available) {
            val ready = update.file?.exists() == true
            Button(onClick = onDownload, enabled = !update.downloading, modifier = Modifier.fillMaxWidth().height(46.dp),
                shape = RoundedCornerShape(12.dp), colors = ButtonDefaults.buttonColors(containerColor = Neon, contentColor = White)) {
                Text(if (ready) "KUR  ·  v$latest" else "İNDİR VE KUR  ·  v$latest", fontWeight = FontWeight.Black)
            }
        } else {
            OutlinedButton(onClick = onCheck, enabled = !update.checking && !update.userUpdate, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(12.dp)) {
                Text(if (update.checking) "KONTROL EDİLİYOR…" else "GÜNCELLE VE KUR", color = NeonSoft, fontWeight = FontWeight.Black, fontSize = 12.sp)
            }
        }
        if (update.message.isNotBlank()) Text(update.message, color = Warn, fontSize = 10.sp, lineHeight = 14.sp)
        if (ui.online) {
            Spacer(Modifier.height(6.dp))
            OutlinedButton(onClick = onServerUpdate, enabled = !ui.busy, modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(12.dp)) {
                Text(if (ui.serverOutdated) "TERMUX SUNUCUSUNU GÜNCELLE (ESKİ)" else "TERMUX SUNUCUSUNU GÜNCELLE",
                    color = if (ui.serverOutdated) Warn else Muted, fontWeight = FontWeight.Black, fontSize = 12.sp)
            }
        }
        if (update.serverMessage.isNotBlank()) Text(update.serverMessage, color = Muted, fontSize = 10.sp, lineHeight = 14.sp)
    }
}

@Composable
private fun ServerBanner(ui: UiState) {
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Warn.copy(alpha = 0.12f))
            .border(1.dp, Warn.copy(alpha = 0.6f), RoundedCornerShape(12.dp)).padding(12.dp)
    ) {
        Text(if (ui.online) "SUNUCU GÜNCELLENMELİ" else "MOTOR ÇEVRİMDIŞI", color = Warn, fontSize = 12.sp, fontWeight = FontWeight.Black)
        Spacer(Modifier.height(4.dp))
        Text(ui.status, color = White, fontSize = 11.sp, lineHeight = 15.sp)
        if (!ui.online) Text("Piyasa ve anlık fiyatlar Binance'ten doğrudan gösterilir; otomatik işlem için sunucu gerekir.",
            color = Muted, fontSize = 10.sp, lineHeight = 14.sp)
    }
}

@Composable
private fun BottomNav(selected: Int, onSelect: (Int) -> Unit) {
    val items = listOf("PORTFÖY" to R.drawable.ic_nav_portfolio, "ANALİZ" to R.drawable.ic_nav_pulse,
                       "PİYASA" to R.drawable.ic_nav_market, "ÖZET" to R.drawable.ic_nav_home)
    Box(Modifier.fillMaxWidth().background(Bg).navigationBarsPadding().padding(horizontal = 10.dp, vertical = 8.dp)) {
        Row(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(22.dp)).background(Panel)
                .border(1.dp, Line, RoundedCornerShape(22.dp)).padding(6.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            items.forEachIndexed { index, (label, icon) ->
                val active = index == selected
                Column(
                    Modifier.weight(1f).clip(RoundedCornerShape(16.dp))
                        .then(if (active) Modifier.background(Brush.verticalGradient(listOf(Color(0xFF0D2E57), Color(0xFF081A33))))
                            .border(1.5.dp, Neon, RoundedCornerShape(16.dp)) else Modifier)
                        .clickable { onSelect(index) }.padding(vertical = 9.dp),
                    horizontalAlignment = Alignment.CenterHorizontally
                ) {
                    Icon(painterResource(icon), contentDescription = label, tint = if (active) NeonSoft else Muted,
                        modifier = Modifier.size(24.dp))
                    Spacer(Modifier.height(4.dp))
                    Text(label, color = if (active) NeonSoft else Muted, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                }
            }
        }
    }
}

// ------------------------------------------------------------------ shared pieces
@Composable
private fun GlowCard(modifier: Modifier = Modifier, padding: Dp = 14.dp, content: @Composable ColumnScope.() -> Unit) {
    Column(
        modifier.shadow(10.dp, RoundedCornerShape(16.dp), ambientColor = Neon, spotColor = Neon)
            .clip(RoundedCornerShape(16.dp))
            .background(Brush.verticalGradient(listOf(PanelHi, Panel)))
            .border(1.dp, Brush.linearGradient(listOf(Neon.copy(alpha = 0.7f), Line, Neon.copy(alpha = 0.35f))), RoundedCornerShape(16.dp))
            .padding(padding),
        content = content
    )
}

@Composable
private fun SectionTitle(text: String, icon: Int) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Icon(painterResource(icon), contentDescription = null, tint = NeonSoft, modifier = Modifier.size(22.dp))
        Spacer(Modifier.width(9.dp))
        Text(text, color = White, fontSize = 16.sp, fontWeight = FontWeight.Black, maxLines = 1)
    }
}

@Composable
private fun TotalBar(label: String, value: String, icon: Int) {
    Row(
        Modifier.fillMaxWidth().shadow(6.dp, RoundedCornerShape(10.dp), ambientColor = Neon, spotColor = Neon)
            .clip(RoundedCornerShape(10.dp))
            .background(Brush.horizontalGradient(listOf(Color(0xFF0A2243), Color(0xFF07152A))))
            .border(1.dp, Neon.copy(alpha = 0.85f), RoundedCornerShape(10.dp))
            .padding(horizontal = 12.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        Icon(painterResource(icon), contentDescription = null, tint = NeonSoft, modifier = Modifier.size(20.dp))
        Spacer(Modifier.width(10.dp))
        Text(label, color = White, fontSize = 12.sp, modifier = Modifier.weight(1f), maxLines = 1)
        Text(value, color = NeonSoft, fontSize = 16.sp, fontWeight = FontWeight.Black, maxLines = 1)
    }
}

@Composable
private fun LetterBadge(symbol: String, size: Dp) {
    val palette = listOf(Color(0xFF2F6BFF), Color(0xFF11B5C8), Color(0xFF76B900), Color(0xFF7B5CFF),
                         Color(0xFFF0B90B), Color(0xFFE8418C), Color(0xFF00A3FF), Color(0xFFFF7A1A))
    val color = palette[abs(symbol.hashCode()) % palette.size]
    Box(Modifier.size(size).clip(CircleShape).background(Brush.radialGradient(listOf(color, color.copy(alpha = 0.55f)))),
        contentAlignment = Alignment.Center) {
        Text(symbol.take(1), color = Color.White, fontSize = (size.value * 0.45f).sp, fontWeight = FontWeight.Black)
    }
}

/** Coin logo from the public cryptocurrency-icons set; unknown coins fall back to a letter badge. */
@Composable
private fun CoinBadge(symbol: String, size: Dp = 30.dp) {
    coil.compose.SubcomposeAsyncImage(
        model = "https://cdn.jsdelivr.net/gh/spothq/cryptocurrency-icons@master/128/color/${symbol.lowercase()}.png",
        contentDescription = symbol,
        modifier = Modifier.size(size).clip(CircleShape),
        loading = { LetterBadge(symbol, size) },
        error = { LetterBadge(symbol, size) }
    )
}

@Composable
private fun PnlChip(value: Double, pct: Double) {
    val c = pnlColor(value)
    Column(
        Modifier.clip(RoundedCornerShape(8.dp)).background(c.copy(alpha = 0.16f))
            .border(1.dp, c.copy(alpha = 0.55f), RoundedCornerShape(6.dp)).padding(horizontal = 5.dp, vertical = 1.dp),
        horizontalAlignment = Alignment.CenterHorizontally
    ) {
        Text(signed(value), color = c, fontSize = 10.sp, fontWeight = FontWeight.Black, maxLines = 1, lineHeight = 11.sp)
        Text(signed(pct) + "%", color = c.copy(alpha = 0.9f), fontSize = 8.sp, maxLines = 1, lineHeight = 9.sp)
    }
}

@Composable
private fun SideChip(side: String) {
    val c = if (side == "BUY") Up else Down
    Box(Modifier.width(44.dp).clip(RoundedCornerShape(7.dp)).background(c.copy(alpha = 0.14f))
        .border(1.dp, c.copy(alpha = 0.6f), RoundedCornerShape(7.dp)).padding(vertical = 2.dp),
        contentAlignment = Alignment.Center) {
        Text(side, color = c, fontSize = 10.sp, fontWeight = FontWeight.Black, lineHeight = 12.sp)
    }
}

@Composable
private fun KeyValue(label: String, value: String, color: Color = White) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, color = Muted, fontSize = 11.sp, modifier = Modifier.weight(1f), maxLines = 1)
        Text(value, color = color, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1)
    }
}

@Composable
private fun Sparkline(points: List<Double>, modifier: Modifier) {
    if (points.size < 2) {
        Box(modifier, contentAlignment = Alignment.Center) {
            Text("Bakiye eğrisi ilk döngülerden sonra çizilir", color = Muted, fontSize = 10.sp)
        }
        return
    }
    val min = points.min(); val max = points.max(); val span = (max - min).takeIf { it > 1e-9 } ?: 1.0
    val color = pnlColor(points.last() - START_BALANCE)
    Canvas(modifier) {
        val path = Path()
        points.forEachIndexed { i, v ->
            val x = size.width * i / (points.size - 1)
            val y = size.height - ((v - min) / span * size.height).toFloat()
            if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
        }
        val fill = Path().apply { addPath(path); lineTo(size.width, size.height); lineTo(0f, size.height); close() }
        drawPath(fill, Brush.verticalGradient(listOf(color.copy(alpha = 0.35f), Color.Transparent)))
        drawPath(path, color, style = Stroke(width = 2.5.dp.toPx()))
        val baseY = size.height - ((START_BALANCE - min) / span * size.height).toFloat()
        if (baseY in 0f..size.height) drawLine(Muted.copy(alpha = 0.4f), Offset(0f, baseY), Offset(size.width, baseY), 1f)
    }
}

// ------------------------------------------------------------------ PORTFÖY
private val POS_ROW = 34.dp
private val TRADE_ROW = 30.dp

/** Fixed-height portfolio page: only the positions and trade lists scroll, inside their cards. */
@Composable
private fun PortfolioScreen(ui: UiState, modifier: Modifier = Modifier) {
    Column(modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(6.dp)) {
        SectionTitle("SANAL MOTOR  ·  DENEME HESABI", R.drawable.ic_nav_portfolio)
        Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            GlowCard(Modifier.weight(1.35f).fillMaxHeight(), padding = 10.dp) {
                Row(verticalAlignment = Alignment.Bottom) {
                    Column(Modifier.weight(1f)) {
                        Text("TOPLAM VARLIK", color = White.copy(alpha = 0.85f), fontSize = 9.sp, fontWeight = FontWeight.SemiBold, lineHeight = 11.sp)
                        Spacer(Modifier.height(2.dp))
                        Text("${fmt2(ui.equity)} USDT", color = White, fontSize = 21.sp, fontWeight = FontWeight.Black, maxLines = 1,
                            lineHeight = 24.sp, softWrap = false, overflow = TextOverflow.Clip)
                        Spacer(Modifier.height(2.dp))
                        Text("Başlangıç: ${fmt2(START_BALANCE)} USDT", color = White.copy(alpha = 0.8f), fontSize = 9.sp, lineHeight = 11.sp)
                        Spacer(Modifier.height(4.dp))
                        val pct = ui.totalPnl / START_BALANCE * 100
                        Text("${if (ui.totalPnl >= 0) "↑" else "↓"} ${signed(ui.totalPnl)} USDT  (${signed(pct)}%)",
                            color = pnlColor(ui.totalPnl), fontSize = 12.sp, fontWeight = FontWeight.Black, maxLines = 1, lineHeight = 14.sp)
                    }
                    // Decoration sits beside the numbers, never behind them.
                    CandleDecoration(Modifier.padding(start = 4.dp).width(28.dp).height(44.dp))
                }
            }
            GlowCard(Modifier.weight(1f).fillMaxHeight(), padding = 8.dp) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Icon(painterResource(R.drawable.ic_coins), null, tint = NeonSoft, modifier = Modifier.size(18.dp))
                    Spacer(Modifier.width(6.dp))
                    Column {
                        Text("KULLANILABİLİR NAKİT", color = White.copy(alpha = 0.85f), fontSize = 8.sp, fontWeight = FontWeight.SemiBold, maxLines = 1, lineHeight = 10.sp)
                        Text("${fmt2(ui.cash)} USDT", color = NeonSoft, fontSize = 14.sp, fontWeight = FontWeight.Black, maxLines = 1, lineHeight = 16.sp)
                    }
                }
                HorizontalDivider(Modifier.padding(vertical = 3.dp), color = Line)
                InlineStat("Açık Pozisyon:", ui.positions.size.toString())
                InlineStat("İşlem Sayısı:", ui.tradeCount.toString())
                InlineStat("Gerçekleşen P/L:", "${fmt2(ui.realized)} USDT", if (ui.realized < 0) Down else White)
                InlineStat("Açık P/L:", "${signed(ui.openPnl)} USDT", if (ui.openPnl < 0) Down else Up)
                // Açık P/L already deducts the selling fee; the total above is at market value.
                InlineStat("Satış ücr. dahil:", "${signed(ui.realized + ui.openPnl)} USDT", pnlColor(ui.realized + ui.openPnl))
            }
        }

        SectionTitle("AÇIK POZİSYONLAR (${ui.positions.size})", R.drawable.ic_target)
        GlowCard(Modifier.weight(1.35f).fillMaxWidth(), padding = 0.dp) {
            Row(Modifier.fillMaxWidth().background(Color(0xFF0C1C33)).padding(horizontal = 8.dp, vertical = 7.dp)) {
                listOf("COIN" to 1.3f, "ADET" to 0.9f, "ALIŞ FİYATI" to 1f, "ANLIK FİYAT" to 1f, "DEĞER (USDT)" to 1f, "P/L" to 1.05f).forEach { (t, w) ->
                    Text(t, color = Muted, fontSize = 8.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.weight(w), maxLines = 1,
                        textAlign = if (t == "COIN") TextAlign.Start else TextAlign.Center)
                }
            }
            HorizontalDivider(color = Line)
            Box(Modifier.weight(1f).fillMaxWidth()) {
                if (ui.positions.isEmpty()) {
                    Text("Henüz açık sanal pozisyon yok. Motor yalnızca strateji konseyi onay verince alım yapar.",
                        color = Muted, fontSize = 11.sp, modifier = Modifier.padding(12.dp))
                }
                LazyColumn(Modifier.fillMaxSize()) {
                    items(ui.positions) { p ->
                        Row(Modifier.fillMaxWidth().height(POS_ROW).padding(horizontal = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                            Row(Modifier.weight(1.3f), verticalAlignment = Alignment.CenterVertically) {
                                CoinBadge(p.symbol, 22.dp)
                                Spacer(Modifier.width(6.dp))
                                Text(p.symbol, color = White, fontSize = 12.sp, fontWeight = FontWeight.Black, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            }
                            Cell(qty(p.qty), 0.9f)
                            Cell(price(p.entry), 1f)
                            Cell(price(p.current), 1f, if (p.current >= p.entry) Up else Down)
                            Cell(fmt2(p.value), 1f, White, FontWeight.Bold)
                            Box(Modifier.weight(1.05f), contentAlignment = Alignment.CenterEnd) { PnlChip(p.pnl, p.pnlPct) }
                        }
                        HorizontalDivider(color = Line.copy(alpha = 0.5f))
                    }
                }
            }
            Box(Modifier.padding(6.dp)) {
                TotalBar("Açık Pozisyon Toplam Değeri", "${fmt2(ui.positionsValue)} USDT", R.drawable.ic_coins)
            }
        }

        SectionTitle(if (ui.tradeCount > ui.trades.size) "SON İŞLEMLER (${ui.trades.size} / ${ui.tradeCount})"
            else "SON İŞLEMLER (${ui.trades.size})", R.drawable.ic_history)
        // Takes the remaining height so "Alım Toplamı" sits just above the bottom navigation.
        GlowCard(Modifier.weight(1f).fillMaxWidth(), padding = 0.dp) {
            Box(Modifier.weight(1f).fillMaxWidth()) {
                if (ui.trades.isEmpty()) Text("Henüz işlem gerçekleşmedi.", color = Muted, fontSize = 11.sp, modifier = Modifier.padding(12.dp))
                LazyColumn(Modifier.fillMaxSize()) {
                    items(ui.trades) { t ->
                        Row(Modifier.fillMaxWidth().height(TRADE_ROW).padding(horizontal = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                            SideChip(t.side)
                            Spacer(Modifier.width(10.dp))
                            Text(t.symbol, color = White, fontSize = 12.sp, fontWeight = FontWeight.Black, maxLines = 1,
                                overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                            Text(qty(t.qty), color = White, fontSize = 12.sp, fontWeight = FontWeight.Black,
                                modifier = Modifier.width(64.dp), textAlign = TextAlign.End, maxLines = 1)
                            Text("@ ${price(t.price)} USDT", color = White.copy(alpha = 0.85f), fontSize = 11.sp,
                                modifier = Modifier.weight(1.6f).padding(start = 8.dp), maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(clock(t.ts), color = Muted, fontSize = 10.sp, modifier = Modifier.width(54.dp), textAlign = TextAlign.End)
                        }
                        HorizontalDivider(color = Line.copy(alpha = 0.5f))
                    }
                }
            }
            Box(Modifier.padding(6.dp)) {
                // All buys since the start (server total), not only the 50 rows listed above.
                val bought = ui.bought.takeUnless { it.isNaN() } ?: ui.trades.filter { it.side == "BUY" }.sumOf { it.qty * it.price }
                TotalBar("Toplam Alım Hacmi", "${fmt2(bought)} USDT", R.drawable.ic_sigma)
            }
        }
    }
}

@Composable
private fun InlineStat(label: String, value: String, color: Color = White) {
    Row(verticalAlignment = Alignment.CenterVertically) {
        Text(label, color = White.copy(alpha = 0.85f), fontSize = 9.sp, maxLines = 1, lineHeight = 13.sp)
        Spacer(Modifier.width(4.dp))
        Text(value, color = color, fontSize = 9.sp, fontWeight = FontWeight.Bold, maxLines = 1, lineHeight = 13.sp)
    }
}

/** Faint candlesticks behind the cash card, as in the approved mockup. */
@Composable
private fun CandleDecoration(modifier: Modifier) {
    val candles = remember { listOf(0.30f to true, 0.36f to false, 0.42f to true, 0.40f to true, 0.52f to false,
        0.55f to true, 0.62f to true, 0.70f to true, 0.66f to false, 0.80f to true) }
    Canvas(modifier) {
        val step = size.width / candles.size
        candles.forEachIndexed { i, (level, up) ->
            val color = (if (up) Up else Down).copy(alpha = 0.35f)
            val x = step * i + step / 2
            val top = size.height * (1 - level)
            val bodyH = size.height * 0.14f
            drawLine(color, Offset(x, top - bodyH * 0.4f), Offset(x, top + bodyH * 1.4f), 1.5f)
            drawRect(color, Offset(x - step * 0.28f, top), androidx.compose.ui.geometry.Size(step * 0.56f, bodyH))
        }
    }
}

@Composable
private fun RowScope.Cell(text: String, weight: Float, color: Color = White, weightFont: FontWeight = FontWeight.Medium) {
    Text(text, color = color, fontSize = 11.sp, fontWeight = weightFont, modifier = Modifier.weight(weight),
        textAlign = TextAlign.Center, maxLines = 1, overflow = TextOverflow.Ellipsis)
}

// ------------------------------------------------------------------ ÖZET
private fun androidx.compose.foundation.lazy.LazyListScope.summaryTab(ui: UiState, onStart: () -> Unit, onStop: () -> Unit, onReset: () -> Unit) {
    item { SectionTitle("ÖZET  ·  KOMUTA MERKEZİ", R.drawable.ic_nav_home) }
    item {
        GlowCard {
            Text("TOPLAM PORTFÖY DEĞERİ", color = Muted, fontSize = 10.sp, fontWeight = FontWeight.Bold)
            Text("${fmt2(ui.equity)} USDT", color = White, fontSize = 30.sp, fontWeight = FontWeight.Black)
            Text("${signed(ui.totalPnl)} USDT  (${signed(ui.totalPnl / START_BALANCE * 100)}%)  ·  başlangıç 1,000 USDT",
                color = pnlColor(ui.totalPnl), fontSize = 12.sp, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(8.dp))
            Sparkline(ui.equityCurve, Modifier.fillMaxWidth().height(70.dp))
        }
    }
    item {
        GlowCard {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text("OTONOM MOTOR", color = White, fontSize = 14.sp, fontWeight = FontWeight.Black, modifier = Modifier.weight(1f))
                Text(if (ui.autoEnabled) "● ÇALIŞIYOR" else "● DURDU", color = if (ui.autoEnabled) Up else Muted, fontSize = 11.sp, fontWeight = FontWeight.Bold)
            }
            Spacer(Modifier.height(4.dp))
            Text("Her 60 sn'de 100 pariteyi 15 dk mumlarla tarar, 8 bot oylar, en az 2 bot onaylamadan alım yapılmaz; 6 saatte bir kendini yeniden optimize eder.",
                color = Muted, fontSize = 11.sp, lineHeight = 15.sp)
            if (ui.halted) {
                Spacer(Modifier.height(6.dp))
                Text(if (ui.haltReason == "drawdown") "Koruma modu: %10 düşüş sonrası 6 saat yeni alım yok" else "Koruma modu: günlük %3 zarar sınırı doldu, yarın devam",
                    color = Warn, fontSize = 11.sp, fontWeight = FontWeight.Bold)
            }
            Spacer(Modifier.height(10.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Button(onClick = onStart, enabled = ui.online && !ui.busy && !ui.autoEnabled,
                    modifier = Modifier.weight(1f).height(44.dp), shape = RoundedCornerShape(12.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = Neon, contentColor = White)) { Text("BAŞLAT", fontWeight = FontWeight.Black) }
                OutlinedButton(onClick = onStop, enabled = ui.online && !ui.busy && ui.autoEnabled,
                    modifier = Modifier.weight(1f).height(44.dp), shape = RoundedCornerShape(12.dp)) { Text("DURDUR", color = White, fontWeight = FontWeight.Black) }
            }
            TextButton(onClick = onReset, enabled = ui.online && !ui.busy) { Text("Sanal hesabı sıfırla (öğrenme korunur)", color = Muted, fontSize = 11.sp) }
            Text(ui.status, color = Muted, fontSize = 10.sp, maxLines = 3)
            if (ui.actionError.isNotBlank()) Text(ui.actionError, color = Warn, fontSize = 10.sp, maxLines = 3)
        }
    }
    item {
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            MiniStat("SON TARAMA", ui.lastCycle, Modifier.weight(1f))
            MiniStat("KAZANMA", ui.winRate?.let { "%" + fmt2(it * 100) } ?: "—", Modifier.weight(1f))
            MiniStat("KAPANAN", ui.closedTrades.toString(), Modifier.weight(1f))
            MiniStat("RİSK ÇARPANI", "x" + fmt2(ui.riskMult), Modifier.weight(1f))
        }
    }
    item {
        GlowCard {
            Text("SİNYAL ADAYLARI", color = White, fontSize = 14.sp, fontWeight = FontWeight.Black)
            Spacer(Modifier.height(4.dp))
            Text(if (ui.candidates.isEmpty()) "Şu anda onaylı alım adayı yok — motor zorla işlem açmaz." else ui.candidates.joinToString("  ·  "),
                color = if (ui.candidates.isEmpty()) Muted else Up, fontSize = 12.sp, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(6.dp))
            Text("Piyasa rejimi: " + when (ui.regime) { "risk_on" -> "Risk iştahı yüksek"; "risk_off" -> "Riskten kaçış (BTC zayıf, yeni alım yok)"; else -> "Nötr" },
                color = NeonSoft, fontSize = 11.sp)
            Text("Komisyon ödenen: ${fmt2(ui.fees)} USDT", color = Muted, fontSize = 10.sp)
            Spacer(Modifier.height(6.dp))
            Text("Güvenlik: yalnızca sanal işlem. Gerçek Binance emri gönderilmez, API anahtarı istenmez.", color = Muted, fontSize = 10.sp)
        }
    }
}

private val Mono = androidx.compose.ui.text.font.FontFamily.Monospace

private fun actionTag(action: String) = when (action) {
    "BUY" -> "GİR" to Up
    "SELL" -> "ÇIK" to NeonSoft
    "SKIP" -> "ATLA" to Muted
    "VETO" -> "VETO" to Warn
    "HALT" -> "DUR" to Warn
    "KILL" -> "İPTAL" to Down
    else -> action to Muted
}

@Composable
private fun TerminalLog(rows: List<DecisionView>) {
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Color(0xFF03070D))
            .border(1.dp, Line, RoundedCornerShape(12.dp)).padding(10.dp)
    ) {
        if (rows.isEmpty()) Text("$ bekleniyor… motor çalışınca her karar nedeniyle buraya yazılır", color = Muted, fontSize = 10.sp, fontFamily = Mono)
        rows.forEach { d ->
            val (tag, color) = actionTag(d.action)
            Row(Modifier.padding(vertical = 3.dp), verticalAlignment = Alignment.Top) {
                Text(clock(d.ts).take(5), color = Muted, fontSize = 10.sp, fontFamily = Mono, modifier = Modifier.width(42.dp))
                Box(Modifier.width(48.dp).clip(RoundedCornerShape(4.dp)).background(color.copy(alpha = 0.15f))
                    .border(1.dp, color.copy(alpha = 0.5f), RoundedCornerShape(4.dp)).padding(vertical = 1.dp),
                    contentAlignment = Alignment.Center) {
                    Text(tag, color = color, fontSize = 9.sp, fontFamily = Mono, fontWeight = FontWeight.Black, lineHeight = 11.sp)
                }
                Spacer(Modifier.width(8.dp))
                Column(Modifier.weight(1f)) {
                    Text("${if (d.symbol == "-") "" else "$" + d.symbol + "  "}${d.by}", color = White, fontSize = 10.sp,
                        fontFamily = Mono, fontWeight = FontWeight.Bold, lineHeight = 12.sp)
                    Text("reason: " + d.reason, color = Muted, fontSize = 9.sp, fontFamily = Mono, lineHeight = 12.sp)
                }
            }
        }
    }
}

@Composable
private fun SpreadRadar(spreads: JSONObject?) {
    GlowCard(padding = 10.dp) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("BORSA RADARI  ·  BTC", color = White, fontSize = 13.sp, fontWeight = FontWeight.Black, modifier = Modifier.weight(1f))
            Text("Binance / Bybit / Coinbase", color = Muted, fontSize = 9.sp)
        }
        Spacer(Modifier.height(6.dp))
        if (spreads == null || spreads.optDoubleOrNull("binance") == null) {
            Text("Sunucu v1.8.0 ve motor çalışınca görünür.", color = Muted, fontSize = 10.sp)
        } else {
            listOf(Triple("Binance", spreads.optDoubleOrNull("binance"), null as Double?),
                   Triple("Bybit", spreads.optDoubleOrNull("bybit"), spreads.optDoubleOrNull("bybit_pct")),
                   Triple("Coinbase", spreads.optDoubleOrNull("coinbase"), spreads.optDoubleOrNull("coinbase_premium_pct"))
            ).forEach { (name, value, pct) ->
                Row(Modifier.padding(vertical = 2.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(name, color = NeonSoft, fontSize = 11.sp, fontFamily = Mono, fontWeight = FontWeight.Bold, modifier = Modifier.width(80.dp))
                    Text(value?.let { "$" + fmt2(it) } ?: "—", color = White, fontSize = 11.sp, fontFamily = Mono, modifier = Modifier.weight(1f))
                    Text(pct?.let { (if (it >= 0) "+" else "") + String.format(Locale.US, "%.3f", it) + "%" } ?: if (name == "Binance") "ref" else "—",
                        color = pct?.let { pnlColor(it) } ?: Muted, fontSize = 11.sp, fontFamily = Mono)
                }
            }
            val premium = spreads.optDoubleOrNull("coinbase_premium_pct")
            Spacer(Modifier.height(4.dp))
            Text(when {
                premium == null -> "Coinbase primi hesaplanamadı"
                premium >= 0.05 -> "Coinbase primi pozitif: ABD alıcıları istekli → Piyasa Müdürü eşiği gevşetti"
                premium <= -0.10 -> "Coinbase primi negatif: ABD satış baskısı → eşik sıkılaştırıldı"
                else -> "Fark komisyonun altında: arbitraj yok, yalnızca duygu sinyali olarak izleniyor"
            }, color = Muted, fontSize = 9.sp, lineHeight = 12.sp)
        }
    }
}

@Composable
private fun DexRadarCard(ui: UiState, onDex: (String) -> Unit) {
    val d = ui.dex
    GlowCard(padding = 10.dp) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("DEX RADARI  ·  SOLANA  ·  SANAL", color = White, fontSize = 13.sp, fontWeight = FontWeight.Black, modifier = Modifier.weight(1f))
            val label = when { d == null -> "—"; d.optBoolean("cancelled") -> "İPTAL"; d.optBoolean("enabled") -> "ÇALIŞIYOR"; else -> "DURDU" }
            Text("● $label", color = when (label) { "ÇALIŞIYOR" -> Up; "İPTAL" -> Down; else -> Muted }, fontSize = 11.sp, fontWeight = FontWeight.Black)
        }
        if (d == null) {
            Text("Termux sunucusu v1.8.0 gerekiyor (ÖZET > GÜNCELLEME).", color = Warn, fontSize = 10.sp)
            return@GlowCard
        }
        Spacer(Modifier.height(6.dp))
        val equity = d.optDouble("equity_usdt"); val pnl = d.optDouble("pnl_usdt")
        Row {
            Column(Modifier.weight(1f)) {
                Text("DEX CÜZDANI", color = Muted, fontSize = 9.sp)
                Text("${fmt2(equity)} USDT", color = White, fontSize = 18.sp, fontWeight = FontWeight.Black)
                Text("${signed(pnl)} USDT (${signed(d.optDouble("pnl_pct"))}%)", color = pnlColor(pnl), fontSize = 11.sp, fontWeight = FontWeight.Bold)
            }
            Column(horizontalAlignment = Alignment.End) {
                Text("${d.optInt("wins")} kazanç · ${d.optInt("losses")} kayıp", color = White, fontSize = 10.sp)
                Text("İptal sınırı: ${fmt2(d.optDouble("kill_at_usdt"))} USDT", color = Warn, fontSize = 10.sp)
                Text("Cüzdan yok · çekim 0 · kayma ≤%2", color = Muted, fontSize = 9.sp)
            }
        }
        if (d.optBoolean("cancelled")) {
            Spacer(Modifier.height(6.dp))
            Text(d.optString("cancel_reason"), color = Down, fontSize = 10.sp, lineHeight = 13.sp)
        }
        Spacer(Modifier.height(8.dp))
        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            when {
                d.optBoolean("cancelled") -> OutlinedButton(onClick = { onDex("/dex/reset") }, enabled = !ui.busy,
                    modifier = Modifier.weight(1f), shape = RoundedCornerShape(10.dp)) {
                    Text("YENİ 1.000 USDT İLE YENİDEN KUR", color = Warn, fontSize = 11.sp, fontWeight = FontWeight.Black)
                }
                d.optBoolean("enabled") -> OutlinedButton(onClick = { onDex("/dex/stop") }, enabled = !ui.busy,
                    modifier = Modifier.weight(1f), shape = RoundedCornerShape(10.dp)) {
                    Text("DEX RADARINI DURDUR", color = White, fontSize = 11.sp, fontWeight = FontWeight.Black)
                }
                else -> Button(onClick = { onDex("/dex/start") }, enabled = !ui.busy && ui.online,
                    modifier = Modifier.weight(1f), shape = RoundedCornerShape(10.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = Neon, contentColor = White)) {
                    Text("DEX RADARINI BAŞLAT", fontSize = 11.sp, fontWeight = FontWeight.Black)
                }
            }
        }
        val positions = d.optJSONArray("positions").mapObjects { it }
        if (positions.isNotEmpty()) {
            Spacer(Modifier.height(8.dp))
            Text("AÇIK DEX POZİSYONLARI", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold)
            positions.forEach { p ->
                Row(Modifier.padding(vertical = 3.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("$" + p.optString("symbol"), color = White, fontSize = 11.sp, fontFamily = Mono, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                    Text("${fmt2(p.optDouble("value"))} USDT", color = White, fontSize = 10.sp, fontFamily = Mono)
                    Spacer(Modifier.width(8.dp))
                    PnlChip(p.optDouble("pnl"), p.optDouble("pnl_pct"))
                }
            }
        }
        val candidates = d.optJSONArray("candidates").mapObjects { it }
        Spacer(Modifier.height(8.dp))
        Text("TARAYICI · KONTROL · BOYUT · İŞLEM", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold)
        if (candidates.isEmpty()) Text("Filtreleri geçen token yok (likidite, yaş, hacim, alım baskısı).", color = Muted, fontSize = 10.sp)
        candidates.take(6).forEach { c ->
            Column(Modifier.padding(vertical = 3.dp)) {
                Text("$" + c.optString("symbol") + "  ·  " + c.optString("verdict", "inceleniyor"), color =
                    if (c.optString("verdict") == "ALINDI") Up else if (c.optString("verdict").startsWith("REDDEDİLDİ")) Warn else White,
                    fontSize = 10.sp, fontFamily = Mono, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                Text(c.optString("why"), color = Muted, fontSize = 9.sp, fontFamily = Mono, maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
        }
        if (d.optString("last_error").let { it.isNotBlank() && it != "null" }) Text("Son hata: " + d.optString("last_error"), color = Warn, fontSize = 9.sp, maxLines = 2)
    }
}

@Composable
private fun StateTag(state: String) {
    Box(Modifier.clip(RoundedCornerShape(6.dp)).background(Up.copy(alpha = 0.12f))
        .border(1.dp, Up.copy(alpha = 0.5f), RoundedCornerShape(6.dp)).padding(horizontal = 6.dp, vertical = 1.dp)) {
        Text(state, color = Up, fontSize = 9.sp, fontWeight = FontWeight.Black, maxLines = 1, lineHeight = 11.sp)
    }
}

@Composable
private fun MiniStat(title: String, value: String, modifier: Modifier = Modifier) {
    GlowCard(modifier, padding = 9.dp) {
        Text(title, color = Muted, fontSize = 8.sp, maxLines = 1, fontWeight = FontWeight.Bold)
        Spacer(Modifier.height(3.dp))
        Text(value, color = White, fontSize = 12.sp, fontWeight = FontWeight.Black, maxLines = 1)
    }
}

// ------------------------------------------------------------------ ANALİZ
private fun androidx.compose.foundation.lazy.LazyListScope.analysisTab(ui: UiState, live: LiveState, onOptimize: () -> Unit) {
    item { LiveRiskCard(live) }
    item { SectionTitle("ÖĞRENME MOTORU  ·  NESİL ${ui.generation}", R.drawable.ic_brain) }
    item {
        GlowCard {
            Text(ui.params, color = NeonSoft, fontSize = 12.sp, fontWeight = FontWeight.Bold)
            Spacer(Modifier.height(8.dp))
            ui.strategies.forEach { s ->
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text(s.label, color = White, fontSize = 11.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f), maxLines = 1, overflow = TextOverflow.Ellipsis)
                    Text("ağırlık " + fmt2(s.weight), color = if (s.weight >= 1) Up else Warn, fontSize = 11.sp, fontWeight = FontWeight.Black)
                }
                Box(Modifier.fillMaxWidth().padding(vertical = 4.dp).height(6.dp).clip(RoundedCornerShape(3.dp)).background(Line)) {
                    Box(Modifier.fillMaxWidth((s.weight / 2.5).toFloat().coerceIn(0.02f, 1f)).fillMaxHeight()
                        .background(Brush.horizontalGradient(listOf(Neon, if (s.weight >= 1) Up else Warn))))
                }
                Text("Canlı: ${s.trades} işlem" + (s.winRate?.let { " · kazanma %${fmt2(it * 100)}" } ?: "") +
                        (s.expectancy?.let { " · ${fmt2(it)}R/işlem" } ?: "") + " · backtest: ${s.btTrades} işlem",
                    color = Muted, fontSize = 9.sp)
                Spacer(Modifier.height(8.dp))
            }
            HorizontalDivider(color = Line)
            Spacer(Modifier.height(6.dp))
            Text("Son optimizasyon", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold)
            Text(ui.optimizerNote, color = White, fontSize = 10.sp, lineHeight = 14.sp)
            Spacer(Modifier.height(8.dp))
            OutlinedButton(onClick = onOptimize, enabled = ui.brainOnline && !ui.busy && !ui.optimizing,
                modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(12.dp)) {
                Text(if (ui.optimizing) "OPTİMİZE EDİLİYOR…" else "ŞİMDİ KENDİNİ OPTİMİZE ET", color = NeonSoft, fontWeight = FontWeight.Black, fontSize = 12.sp)
            }
            if (ui.actionError.isNotBlank()) Text(ui.actionError, color = Warn, fontSize = 10.sp, maxLines = 3)
        }
    }
    item { SectionTitle("KOMUTA ZİNCİRİ", R.drawable.ic_nav_pulse) }
    if (ui.ceo == null) {
        item { Text("Ekip bilgisi için Termux sunucusu v1.6.0 gerekiyor (ÖZET > GÜNCELLEME > TERMUX SUNUCUSUNU GÜNCELLE).", color = Warn, fontSize = 11.sp) }
    }
    ui.ceo?.let { ceo ->
        item {
            Column(
                Modifier.fillMaxWidth().shadow(10.dp, RoundedCornerShape(16.dp), ambientColor = Neon, spotColor = Neon)
                    .clip(RoundedCornerShape(16.dp))
                    .background(Brush.horizontalGradient(listOf(Color(0xFF0E2D57), Color(0xFF081A33))))
                    .border(1.5.dp, Neon, RoundedCornerShape(16.dp)).padding(12.dp)
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("👑  " + ceo.name, color = White, fontSize = 14.sp, fontWeight = FontWeight.Black, modifier = Modifier.weight(1f))
                    StateTag(ceo.state)
                }
                Spacer(Modifier.height(4.dp))
                Text(ceo.detail, color = White.copy(alpha = 0.85f), fontSize = 11.sp, lineHeight = 15.sp)
            }
        }
    }
    items(ui.managers.chunked(2)) { pair ->
        Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            pair.forEach { m ->
                GlowCard(Modifier.weight(1f).fillMaxHeight(), padding = 10.dp) {
                    Text(m.name, color = NeonSoft, fontWeight = FontWeight.Black, fontSize = 11.sp, maxLines = 1)
                    Spacer(Modifier.height(3.dp))
                    StateTag(m.state)
                    Spacer(Modifier.height(4.dp))
                    Text(m.detail, color = Muted, fontSize = 10.sp, lineHeight = 13.sp)
                }
            }
            if (pair.size == 1) Spacer(Modifier.weight(1f))
        }
    }
    if (ui.bots.isNotEmpty()) {
        item { SectionTitle("ALT AJANLAR  ·  ${ui.bots.size} BOT", R.drawable.ic_brain) }
        item {
            GlowCard(padding = 10.dp) {
                ui.bots.forEachIndexed { index, b ->
                    if (index > 0) HorizontalDivider(Modifier.padding(vertical = 5.dp), color = Line.copy(alpha = 0.6f))
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(b.bot, color = if (b.suspended) Muted else White, fontSize = 12.sp, fontWeight = FontWeight.Black)
                            Text(b.label, color = Muted, fontSize = 9.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                        Column(horizontalAlignment = Alignment.End) {
                            Text(if (b.suspended) "ASKIDA" else "ağırlık ${fmt2(b.weight)}",
                                color = when { b.suspended -> Down; b.weight >= 1 -> Up; else -> Warn },
                                fontSize = 11.sp, fontWeight = FontWeight.Black)
                            Text("${b.votes} oy · ${b.trades} işlem" + (b.winRate?.let { " · %${fmt2(it * 100)}" } ?: ""),
                                color = Muted, fontSize = 9.sp)
                        }
                    }
                    Box(Modifier.fillMaxWidth().padding(top = 4.dp).height(4.dp).clip(RoundedCornerShape(2.dp)).background(Line)) {
                        Box(Modifier.fillMaxWidth((b.weight / 2.5).toFloat().coerceIn(0.02f, 1f)).fillMaxHeight()
                            .background(Brush.horizontalGradient(listOf(Neon, if (b.suspended) Down else if (b.weight >= 1) Up else Warn))))
                    }
                }
            }
        }
    }
    item { SectionTitle("KARAR GÜNLÜĞÜ  ·  tail -f desk.log", R.drawable.ic_history) }
    item { TerminalLog(ui.decisions.take(25)) }
    item {
        GlowCard {
            Text("EN YÜKSEK PUANLI PARİTELER", color = White, fontSize = 12.sp, fontWeight = FontWeight.Black)
            Spacer(Modifier.height(4.dp))
            if (ui.diagnostics.isEmpty()) Text("Motor başlatıldığında ilk taramadan sonra görünür.", color = Muted, fontSize = 10.sp)
            ui.diagnostics.forEach { Text(it, color = Muted, fontSize = 10.sp, maxLines = 1, overflow = TextOverflow.Ellipsis) }
        }
    }
}

// ------------------------------------------------------------------ PİYASA
private fun androidx.compose.foundation.lazy.LazyListScope.marketTab(ui: UiState, onDex: (String) -> Unit) {
    item { SpreadRadar(ui.spreads) }
    item { DexRadarCard(ui, onDex) }
    item { PortfolioScreen(ui, Modifier.height(560.dp)) }
    item { SectionTitle("PİYASA  ·  EN HACİMLİ ${ui.coins.size}", R.drawable.ic_nav_market) }
    item { Text("BINANCE SPOT · 24 SAATLİK USDT HACMİNE GÖRE · OTOMATİK YENİLENİR", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold) }
    if (ui.coins.isEmpty()) item {
        Text(ui.marketError.ifBlank { "Piyasa verisi yükleniyor…" }, color = if (ui.marketError.isBlank()) Muted else Warn, fontSize = 11.sp)
    }
    items(ui.coins) { coin ->
        GlowCard(padding = 10.dp) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                CoinBadge(coin.symbol)
                Spacer(Modifier.width(10.dp))
                Column(Modifier.weight(1f)) {
                    Text(coin.symbol, color = White, fontSize = 14.sp, fontWeight = FontWeight.Black)
                    Text("24s hacim $" + fmt2(coin.volume / 1_000_000.0) + "M", color = Muted, fontSize = 10.sp)
                }
                Column(horizontalAlignment = Alignment.End) {
                    Text("$" + price(coin.price), color = White, fontSize = 13.sp, fontWeight = FontWeight.Bold)
                    Text(signed(coin.change) + "%", color = pnlColor(coin.change), fontSize = 11.sp, fontWeight = FontWeight.Bold)
                }
            }
        }
    }
}

/** APEX/ARENA-style update card opened from the logo: download inside the card, then install. */
@Composable
private fun UpdateDialog(update: UpdateState, installed: String, onDownload: () -> Unit, onClose: () -> Unit) {
    val blue = Color(0xFF4A8CFF)
    androidx.compose.ui.window.Dialog(onDismissRequest = { if (!update.downloading) onClose() }) {
        Column(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(24.dp)).background(Color(0xFF0B1730))
                .border(1.5.dp, blue.copy(alpha = 0.8f), RoundedCornerShape(24.dp)).padding(22.dp),
            horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(12.dp)
        ) {
            Image(painterResource(R.drawable.ftrade_icon), null, modifier = Modifier.size(64.dp))
            val rel = update.release
            Text(when {
                update.checking && rel == null -> "Güncelleme denetleniyor…"
                update.available -> "Yeni sürüm hazır: v${rel?.version}"
                rel != null -> "Uygulama güncel"
                else -> "Güncelleme bilgisi alınamadı"
            }, color = White, fontSize = 18.sp, fontWeight = FontWeight.Black, textAlign = androidx.compose.ui.text.style.TextAlign.Center)
            Text("Yüklü sürüm: v$installed", color = Muted, fontSize = 12.sp)
            if (update.downloading) {
                Text("İNDİRİLİYOR %${(update.progress * 100).toInt()}", color = blue, fontSize = 13.sp, fontWeight = FontWeight.Black)
                androidx.compose.material3.LinearProgressIndicator(progress = { update.progress },
                    modifier = Modifier.fillMaxWidth().height(6.dp).clip(RoundedCornerShape(3.dp)), color = blue, trackColor = Line)
            }
            if (update.message.isNotEmpty()) Text(update.message, color = Muted, fontSize = 11.sp,
                textAlign = androidx.compose.ui.text.style.TextAlign.Center)
            if (update.available) androidx.compose.material3.OutlinedButton(
                onClick = { if (!update.downloading) onDownload() }, enabled = !update.downloading,
                border = androidx.compose.foundation.BorderStroke(1.5.dp, blue), shape = RoundedCornerShape(14.dp),
                modifier = Modifier.fillMaxWidth().height(48.dp)
            ) { Text(if (update.file?.exists() == true) "KUR" else "İNDİR VE KUR", color = blue, fontWeight = FontWeight.Black) }
            androidx.compose.material3.OutlinedButton(
                onClick = onClose, enabled = !update.downloading,
                border = androidx.compose.foundation.BorderStroke(1.5.dp, Muted.copy(alpha = 0.6f)), shape = RoundedCornerShape(14.dp),
                modifier = Modifier.fillMaxWidth().height(48.dp)
            ) { Text(if (update.available) "ŞİMDİ DEĞİL" else "KAPAT", color = Muted, fontWeight = FontWeight.Black) }
        }
    }
}

private fun liveEvent(e: String) = when (e) {
    "error" -> "Uyarı"; "buy" -> "Alım emri"; "bought" -> "Alındı"; "buy_unconfirmed" -> "Alım doğrulanamadı"
    "oco_placed" -> "Kâr al / zarar kes kuruldu"; "position_closed" -> "Satıldı"; "stop_already_hit_sell" -> "Stop satışı"
    "account_cannot_trade" -> "Hesap işleme kapalı"; else -> e
}

/** Plain-Turkish one-liner for a raw bot log detail (no URLs on screen). */
private fun liveDetail(event: String, d: String): String {
    if (event == "error" && d.contains("mum verisi")) {
        val m = Regex("""ban until (\d{10})""").find(d) ?: Regex("""(\d{2}:\d{2}) UTC'ye kadar""").find(d)
        val until = m?.groupValues?.get(1)?.let { v ->
            if (v.length == 10) SimpleDateFormat("HH:mm", Locale("tr", "TR")).apply { timeZone = java.util.TimeZone.getTimeZone("Europe/Istanbul") }.format(Date(v.toLong() * 1000))
            else runCatching { "%02d:%s".format((v.substring(0, 2).toInt() + 3) % 24, v.substring(3, 5)) }.getOrNull()
        }
        return "Binance fiyat verisini geçici kesti" + (until?.let { " · $it'e kadar" } ?: "") + ". Bot bekledi, para güvende."
    }
    return d.take(90)
}

private fun liveReason(r: String) = when {
    r.contains("risk_off") -> "Piyasa düşüşte (BTC zayıf) · alım yapılmıyor"
    r.contains("mum taraması") -> "Sinyal bekleniyor · her 15 dakikada tarama"
    r.contains("BUY sinyali yok") -> "Uygun alım fırsatı yok · bekleniyor"
    r.isBlank() -> "—"
    else -> r
}

private val TrMoney = NumberFormat.getNumberInstance(Locale("tr", "TR")).apply { minimumFractionDigits = 2; maximumFractionDigits = 2 }

@Composable
private fun StatChip(label: String, value: String, color: Color, modifier: Modifier = Modifier) {
    Column(modifier.clip(RoundedCornerShape(14.dp)).background(Color(0xFF0A1A30)).border(1.dp, Line, RoundedCornerShape(14.dp))
        .padding(horizontal = 10.dp, vertical = 9.dp)) {
        Text(label, color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold, maxLines = 1)
        Spacer(Modifier.height(3.dp))
        Text(value, color = color, fontSize = 15.sp, fontWeight = FontWeight.Black, maxLines = 1, overflow = TextOverflow.Ellipsis)
    }
}

@Composable
private fun LiveRiskCard(live: LiveState) {
    GlowCard(Modifier.fillMaxWidth(), padding = 14.dp) {
        Text("RİSK KURALLARI", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Black, letterSpacing = 0.8.sp)
        Spacer(Modifier.height(8.dp))
        listOf("Bütçe" to "${live.budget.ifEmpty { "100" }} ₺", "Coin başına en fazla" to "18 ₺", "Yedek" to "10 ₺",
            "Günlük zarar sınırı" to "3 ₺", "Aynı anda" to "5 coin").forEach { (k, v) ->
            Row(Modifier.fillMaxWidth().padding(vertical = 3.dp)) {
                Text(k, color = White.copy(alpha = 0.8f), fontSize = 12.sp, modifier = Modifier.weight(1f))
                Text(v, color = White, fontSize = 12.sp, fontWeight = FontWeight.Bold)
            }
        }
        if (live.position.contains(" ")) {
            Spacer(Modifier.height(6.dp))
            Text("Açık coinler: " + live.position.replace(" ", "  ·  "), color = Up, fontSize = 11.sp, fontWeight = FontWeight.Bold)
        }
    }
}

private val TradeTime = SimpleDateFormat("dd.MM HH:mm", Locale("tr", "TR")).apply { timeZone = TrZone }

/** Real trades: coin, quantity, buy price → sell price and the P/L of that trade. */
@Composable
private fun LiveTradesCard(live: LiveState) {
    GlowCard(Modifier.fillMaxWidth(), padding = 14.dp) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text("İŞLEMLER", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Black, letterSpacing = 0.8.sp, modifier = Modifier.weight(1f))
            if (!live.realized.isNaN()) Text("Gerçekleşen: " + (if (live.realized > 0) "+" else "") + TrMoney.format(live.realized) + " ₺",
                color = pnlColor(live.realized), fontSize = 11.sp, fontWeight = FontWeight.Black)
        }
        Spacer(Modifier.height(6.dp))
        if (live.trades.isEmpty()) Text("Henüz işlem yok", color = Muted, fontSize = 11.sp)
        live.trades.forEachIndexed { i, t ->
            if (i > 0) Box(Modifier.fillMaxWidth().height(1.dp).background(Line.copy(alpha = 0.5f)))
            Row(Modifier.fillMaxWidth().padding(vertical = 6.dp), verticalAlignment = Alignment.CenterVertically) {
                CoinBadge(t.symbol, 26.dp)
                Spacer(Modifier.width(10.dp))
                Column(Modifier.weight(1f)) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Text(t.symbol, color = White, fontSize = 13.sp, fontWeight = FontWeight.Bold)
                        Text(if (t.open) "  · açık" else "  · satıldı", color = if (t.open) NeonSoft else Muted, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                        Spacer(Modifier.weight(1f))
                        Text(if (t.ts > 0) TradeTime.format(Date((t.ts * 1000).toLong())) else "", color = Muted, fontSize = 10.sp)
                    }
                    Text(qty(t.qty) + " adet  ·  Alış " + price(t.buy) + " ₺ (" + TrMoney.format(t.qty * t.buy) + " ₺)",
                        color = White.copy(alpha = 0.8f), fontSize = 10.sp, maxLines = 1)
                    Text((if (t.open) "Şu an " else "Satış ") + (t.sell?.let { price(it) + " ₺ (" + TrMoney.format(t.qty * it) + " ₺)" } ?: "—"),
                        color = White.copy(alpha = 0.8f), fontSize = 10.sp, maxLines = 1)
                }
                Spacer(Modifier.width(8.dp))
                Column(horizontalAlignment = Alignment.End) {
                    Text(t.pnl?.let { (if (it > 0) "+" else "") + TrMoney.format(it) + " ₺" } ?: "—",
                        color = t.pnl?.let { pnlColor(it) } ?: White, fontSize = 13.sp, fontWeight = FontWeight.Black)
                    t.pct?.let { Text((if (it > 0) "+" else "") + "%" + TrMoney.format(it), color = pnlColor(it), fontSize = 10.sp, fontWeight = FontWeight.Bold) }
                }
            }
        }
    }
}

/** Home page: the real Binance TR account only (the paper engine lives under PİYASA). */
@Composable
private fun LivePage(live: LiveState, modifier: Modifier = Modifier) {
    val ok = live.loaded && live.running && live.live
    val tint = if (ok) Up else Warn
    LazyColumn(modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(10.dp), contentPadding = PaddingValues(bottom = 12.dp)) {
        item {
            Column(
                Modifier.fillMaxWidth().shadow(14.dp, RoundedCornerShape(22.dp), ambientColor = tint, spotColor = tint)
                    .clip(RoundedCornerShape(22.dp))
                    .background(Brush.linearGradient(listOf(Color(0xFF0E3A66), Color(0xFF07182E), Color(0xFF041F1A))))
                    .border(1.dp, Brush.linearGradient(listOf(Neon.copy(alpha = 0.9f), Line, tint.copy(alpha = 0.7f))), RoundedCornerShape(22.dp))
                    .padding(18.dp)
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Text("BINANCE TR  ·  GERÇEK HESAP", color = White.copy(alpha = 0.8f), fontSize = 10.sp,
                        fontWeight = FontWeight.Black, letterSpacing = 1.sp, modifier = Modifier.weight(1f))
                    Row(Modifier.clip(RoundedCornerShape(50)).background(tint.copy(alpha = 0.16f))
                        .border(1.dp, tint.copy(alpha = 0.7f), RoundedCornerShape(50)).padding(horizontal = 9.dp, vertical = 4.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Box(Modifier.size(7.dp).clip(CircleShape).background(tint))
                        Spacer(Modifier.width(5.dp))
                        Text(when { !live.loaded -> if (live.error.isNotEmpty()) "BAĞLANTI YOK" else "BAĞLANIYOR"; ok -> "BOT AKTİF"; else -> "BOT DURDU" },
                            color = tint, fontSize = 10.sp, fontWeight = FontWeight.Black)
                    }
                }
                Spacer(Modifier.height(10.dp))
                Text("Toplam bakiye", color = Muted, fontSize = 11.sp)
                Row(verticalAlignment = Alignment.Bottom) {
                    Text(if (live.loaded) TrMoney.format(if (live.equity.isNaN()) live.tryBalance else live.equity) else "—", color = White, fontSize = 40.sp,
                        fontWeight = FontWeight.Black, lineHeight = 44.sp)
                    Spacer(Modifier.width(6.dp))
                    Text("₺", color = NeonSoft, fontSize = 24.sp, fontWeight = FontWeight.Black, modifier = Modifier.padding(bottom = 5.dp))
                }
                Spacer(Modifier.height(10.dp))
                Row(Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Color.Black.copy(alpha = 0.25f))
                    .padding(horizontal = 10.dp, vertical = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                    Icon(painterResource(R.drawable.ic_nav_pulse), null, tint = tint, modifier = Modifier.size(16.dp))
                    Spacer(Modifier.width(8.dp))
                    Text(if (live.loaded) liveReason(live.status) else live.error.ifEmpty { "Sunucuya bağlanılıyor…" },
                        color = White, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, maxLines = 2)
                }
            }
        }
        item {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                listOf("GÜNLÜK", "HAFTALIK", "AYLIK").forEachIndexed { i, label ->
                    val p = live.pnl.getOrNull(i)
                    Column(Modifier.weight(1f).clip(RoundedCornerShape(14.dp)).background(Color(0xFF0A1A30))
                        .border(1.dp, if (p == null) Line else pnlColor(p.first).copy(alpha = 0.6f), RoundedCornerShape(14.dp))
                        .padding(horizontal = 10.dp, vertical = 9.dp)) {
                        Text("$label K/Z", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold, maxLines = 1)
                        Spacer(Modifier.height(3.dp))
                        Text(if (p == null) "—" else (if (p.first > 0) "+" else "") + "%" + TrMoney.format(p.first),
                            color = if (p == null) White else pnlColor(p.first), fontSize = 16.sp, fontWeight = FontWeight.Black, maxLines = 1)
                        if (p != null) Text((if (p.second > 0) "+" else "") + TrMoney.format(p.second) + " ₺",
                            color = Muted, fontSize = 10.sp, maxLines = 1)
                    }
                }
            }
        }
        if (live.holdings.isNotEmpty()) item {
            // No title or total (owner 2026-12-05): compact rows so five fit on the first screen; the page scrolls for more.
            GlowCard(Modifier.fillMaxWidth(), padding = 12.dp) {
                live.holdings.forEachIndexed { i, h ->
                    if (i > 0) Box(Modifier.fillMaxWidth().height(1.dp).background(Line.copy(alpha = 0.5f)))
                    Row(Modifier.fillMaxWidth().padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                        CoinBadge(h.asset, 26.dp)
                        Spacer(Modifier.width(10.dp))
                        Column(Modifier.weight(1f)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(if (h.asset == "TRY") "Türk lirası" else h.asset, color = White, fontSize = 13.sp, fontWeight = FontWeight.Bold)
                                if (h.locked && h.asset != "TRY") Text("  · emirde", color = Up, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                            }
                            Text(if (h.asset == "TRY") "Nakit" else qty(h.qty) + " adet" + (h.price?.let { "  ·  " + price(it) + " ₺" } ?: ""),
                                color = Muted, fontSize = 10.sp, maxLines = 1)
                        }
                        Text(h.value?.let { (if (it < 0.01) "<0,01" else TrMoney.format(it)) + " ₺" } ?: "—",
                            color = White, fontSize = 13.sp, fontWeight = FontWeight.Black)
                    }
                }
            }
        }
        item {
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                StatChip("POZİSYON", if (live.position.isEmpty()) "Yok" else live.position.split(" ").let { if (it.size == 1) it[0] else "${it.size} / 5" },
                    if (live.position.isEmpty()) White else Up, Modifier.weight(1f))
                StatChip("BUGÜN İŞLEM", "${live.tradesToday} / 10", White, Modifier.weight(1f))
                StatChip("SON TARAMA", live.lastTick.removeSuffix(" UTC").let { t ->
                    runCatching { val (h, m) = t.split(":").map { it.toInt() }; "%02d:%02d".format((h + 3) % 24, m) }.getOrDefault("—") },
                    NeonSoft, Modifier.weight(1f))
            }
        }
        item { LiveTradesCard(live) }
        item {
            GlowCard(Modifier.fillMaxWidth(), padding = 14.dp) {
                Text("SON OLAYLAR", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Black, letterSpacing = 0.8.sp)
                Spacer(Modifier.height(6.dp))
                if (live.log.isEmpty()) Text("Henüz olay yok", color = Muted, fontSize = 11.sp)
                live.log.forEach { line ->
                    val parts = line.split("|", limit = 3)
                    val (time, ev, det) = if (parts.size == 3) Triple(parts[0], parts[1], parts[2]) else Triple("", "", line)
                    val c = when (ev) { "error" -> Warn; "bought", "buy" -> Up; "position_closed" -> NeonSoft; else -> White }
                    Row(Modifier.fillMaxWidth().padding(vertical = 5.dp)) {
                        Box(Modifier.padding(top = 4.dp).size(8.dp).clip(CircleShape).background(c))
                        Spacer(Modifier.width(9.dp))
                        Column(Modifier.weight(1f)) {
                            Row {
                                Text(liveEvent(ev), color = c, fontSize = 12.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                                Text(time, color = Muted, fontSize = 11.sp)
                            }
                            Text(liveDetail(ev, det), color = White.copy(alpha = 0.75f), fontSize = 11.sp, lineHeight = 14.sp)
                        }
                    }
                }
            }
        }
    }
}
