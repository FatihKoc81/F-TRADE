package com.ftrade.app

import android.os.Bundle
import android.content.Intent
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.res.painterResource
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.text.NumberFormat
import java.util.Locale

private const val API = "http://127.0.0.1:8000"
private val Bg = Color(0xFF090C12)
private val Panel = Color(0xFF151B24)
private val Green = Color(0xFF86A9D8)
private val Muted = Color(0xFF9AA7B8)
private val White = Color(0xFFF1F3F6)

private data class PositionView(val symbol: String, val qty: Double, val entry: Double, val currentPrice: Double, val marketValue: Double, val unrealizedPnl: Double)

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { FTradeScreen() }
    }
}

private suspend fun api(path: String, method: String = "GET"): JSONObject = withContext(Dispatchers.IO) {
    val connection = (URL(API + path).openConnection() as HttpURLConnection).apply {
        requestMethod = method
        connectTimeout = 45000
        readTimeout = 45000
        setRequestProperty("Accept", "application/json")
    }
    try {
        val stream = if (connection.responseCode in 200..299) connection.inputStream else connection.errorStream
        val body = stream.bufferedReader().use { it.readText() }
        if (connection.responseCode !in 200..299) error("Sunucu HTTP ${connection.responseCode}: $body")
        JSONObject(body)
    } finally {
        connection.disconnect()
    }
}

@Composable
fun FTradeScreen() {
    val context = LocalContext.current
    var status by remember { mutableStateOf("Sunucuya bağlanılıyor…") }
    var serverOnline by remember { mutableStateOf(false) }
    var autoEnabled by remember { mutableStateOf(false) }
    var cash by remember { mutableStateOf("1.000,00") }
    var positions by remember { mutableStateOf<List<PositionView>>(emptyList()) }
    var positionsTotal by remember { mutableDoubleStateOf(0.0) }
    var accountTotal by remember { mutableDoubleStateOf(1000.0) }
    var trades by remember { mutableStateOf<List<String>>(emptyList()) }
    var prices by remember { mutableStateOf<List<Triple<String, String, String>>>(emptyList()) }
    var agentCards by remember { mutableStateOf<List<Pair<String, String>>>(emptyList()) }
    var lastCycle by remember { mutableStateOf("Henüz döngü yok") }
    var tradeCount by remember { mutableStateOf("0") }
    var lastError by remember { mutableStateOf("") }
    var candidates by remember { mutableStateOf("Henüz sinyal yok") }
    var signalDetails by remember { mutableStateOf("Sinyal puanları yükleniyor…") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    val fmt = remember { NumberFormat.getNumberInstance(Locale.US).apply { minimumFractionDigits = 2; maximumFractionDigits = 2 } }

    suspend fun refresh() {
        try {
            val health = api("/health")
            serverOnline = health.optString("status") == "ok"
            val paper = api("/paper/status")
            autoEnabled = paper.optBoolean("auto_enabled")
            val cashValue = paper.optDouble("cash_usdt", 1000.0)
            cash = fmt.format(cashValue)
            val pos = paper.optJSONArray("positions")
            val rawPositions = (0 until (pos?.length() ?: 0)).map { i ->
                val p = pos!!.getJSONObject(i)
                Triple(p.optString("symbol"), p.optDouble("qty"), p.optDouble("entry"))
            }
            val livePriceMap = try {
                if (rawPositions.isEmpty()) emptyMap() else {
                    val query = java.net.URLEncoder.encode(rawPositions.joinToString(",") { it.first }, "UTF-8")
                    val live = api("/market/prices?symbols=$query").optJSONArray("items")
                    (0 until (live?.length() ?: 0)).associate { i ->
                        val item = live!!.getJSONObject(i)
                        item.optString("symbol") to item.optDouble("price")
                    }
                }
            } catch (_: Exception) { emptyMap() }
            positions = rawPositions.map { (symbol, qty, entry) ->
                val current = livePriceMap[symbol]?.takeIf { it > 0 } ?: entry
                PositionView(symbol.removeSuffix("USDT"), qty, entry, current, qty * current, qty * (current - entry))
            }
            positionsTotal = positions.sumOf { it.marketValue }
            accountTotal = cashValue + positionsTotal
            val hist = paper.optJSONArray("recent_trades")
            trades = (0 until (hist?.length() ?: 0)).map { i ->
                val t = hist!!.getJSONObject(i)
                "${t.optString("side")} ${t.optString("symbol").removeSuffix("USDT")} • ${fmt.format(t.optDouble("pnl"))} USDT"
            }.reversed()
            error = ""
            lastError = paper.optString("last_error").takeUnless { it == "null" } ?: ""
            val cycleTs = paper.optDouble("last_cycle", 0.0)
            lastCycle = if (cycleTs > 0) java.text.SimpleDateFormat("HH:mm:ss", Locale("tr", "TR")).format(java.util.Date((cycleTs * 1000).toLong())) else "Henüz döngü yok"
            tradeCount = (paper.optJSONArray("recent_trades")?.length() ?: 0).toString()
            val agentData = api("/agents/status")
            val agentArray = agentData.optJSONArray("agents")
            agentCards = (0 until (agentArray?.length() ?: 0)).map { i ->
                val a = agentArray!!.getJSONObject(i)
                a.optString("name") to "${a.optString("state")} • ${a.optString("detail")}"
            }
            val candidateArray = agentData.optJSONArray("candidates")
            candidates = if (candidateArray == null || candidateArray.length() == 0) "Şu anda onaylı alım adayı yok" else
                (0 until candidateArray.length()).joinToString(" • ") { candidateArray.optString(it).removeSuffix("USDT") }
            val diagnostics = agentData.optJSONObject("diagnostics")
            signalDetails = if (diagnostics == null || diagnostics.length() == 0) "Parite analizi bekleniyor" else {
                diagnostics.keys().asSequence().map { symbol ->
                    val d = diagnostics.optJSONObject(symbol) ?: JSONObject()
                    "${symbol.removeSuffix("USDT")}: ${d.optInt("score")}/7 • ${d.optString("reason")}"
                }.joinToString("\n")
            }
            val market = api("/market/top")
            val items = market.optJSONArray("items")
            prices = (0 until (items?.length() ?: 0)).map { i ->
                val item = items!!.getJSONObject(i)
                val symbol = item.optString("symbol").removeSuffix("USDT")
                val price = item.optDouble("price")
                val volume = item.optDouble("quote_volume_usdt")
                Triple(symbol, "$" + fmt.format(price), "$" + fmt.format(volume / 1_000_000.0) + "M")
            }
            status = if (serverOnline) "Render sunucusu bağlı • Binance verisi güncel" else "Sunucu yanıtı geçersiz"
        } catch (e: Exception) {
            serverOnline = false
            status = "Bağlantı kurulamadı: ${e.message ?: "bilinmeyen hata"}"
        }
    }

    LaunchedEffect(Unit) {
        while (true) {
            refresh()
            delay(20000)
        }
    }

    var selectedTab by remember { mutableIntStateOf(0) }

    MaterialTheme(colorScheme = darkColorScheme(primary = Green, background = Bg, surface = Panel, onPrimary = Bg, onBackground = White, onSurface = White)) {
        Scaffold(
            modifier = Modifier.fillMaxSize(),
            containerColor = Bg,
            bottomBar = {
                NavigationBar(containerColor = Color(0xFF101620), tonalElevation = 0.dp) {
                    listOf("ÖZET", "ANALİZ", "PORTFÖY", "PİYASA").forEachIndexed { index, label ->
                        NavigationBarItem(
                            selected = selectedTab == index,
                            onClick = { selectedTab = index },
                            icon = { Text(listOf("⌂", "⌁", "▤", "↗")[index], fontSize = 18.sp) },
                            label = { Text(label, fontSize = 9.sp, fontWeight = FontWeight.Bold) },
                            colors = NavigationBarItemDefaults.colors(
                                selectedIconColor = Green,
                                selectedTextColor = Green,
                                indicatorColor = Color(0xFF202A38),
                                unselectedIconColor = Muted,
                                unselectedTextColor = Muted
                            )
                        )
                    }
                }
            }
        ) { inner ->
            Column(
                Modifier.fillMaxSize().padding(inner).padding(horizontal = 14.dp, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Image(painter = painterResource(id = R.drawable.ic_ftrade_mark), contentDescription = "F-TRADE logosu", modifier = Modifier.size(43.dp))
                    Spacer(Modifier.width(8.dp))
                    Column(Modifier.weight(1f)) {
                        Text("F-TRADE", color = White, fontSize = 23.sp, fontWeight = FontWeight.Black, letterSpacing = 1.2.sp)
                        Text("DIGITAL ASSET  /  PAPER TERMINAL", color = Muted, fontSize = 8.sp, letterSpacing = 1.sp)
                    }
                    Surface(color = Color(0xFF202A38), shape = RoundedCornerShape(50)) {
                        Text(if (serverOnline) "● BAĞLI" else "● ÇEVRİMDIŞI", Modifier.padding(horizontal = 11.dp, vertical = 8.dp), color = if (serverOnline) Green else Color(0xFFFFB86B), fontSize = 9.sp, fontWeight = FontWeight.Bold)
                    }
                }
                when (selectedTab) {
                    0 -> {
                        Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(16.dp)) {
                            Column(Modifier.fillMaxWidth().padding(14.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                Text("SANAL CÜZDAN  ·  USDT", color = Muted, fontSize = 10.sp)
                                Text(cash, color = White, fontSize = 31.sp, fontWeight = FontWeight.Bold)
                                Row(verticalAlignment = Alignment.CenterVertically) {
                                    Text("Başlangıç 1.000 USDT", color = Muted, fontSize = 10.sp, modifier = Modifier.weight(1f))
                                    Text("PAPER / SIM", color = Green, fontSize = 9.sp, fontWeight = FontWeight.Bold)
                                }
                            }
                        }
                        Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(16.dp)) {
                            Column(Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                                Text("STRATEJİ KONTROLÜ", color = White, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                                Text(if (autoEnabled) "Otomatik sanal strateji aktif" else "Otomatik strateji kapalı", color = if (autoEnabled) Green else Muted, fontSize = 10.sp)
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    Button(
                                        modifier = Modifier.weight(1f).height(42.dp),
                                        enabled = serverOnline && !busy && !autoEnabled,
                                        onClick = {
                                            busy = true; error = ""
                                            kotlinx.coroutines.MainScope().launch {
                                                try { api("/paper/auto/start", "POST"); context.startForegroundService(Intent(context, FTradeKeepAliveService::class.java)); refresh() }
                                                catch (e: Exception) { error = e.message ?: "Başlatılamadı" }
                                                busy = false
                                            }
                                        },
                                        colors = ButtonDefaults.buttonColors(containerColor = Green, contentColor = Bg),
                                        contentPadding = PaddingValues(4.dp)
                                    ) { Text("BAŞLAT", fontSize = 11.sp) }
                                    OutlinedButton(
                                        modifier = Modifier.weight(1f).height(42.dp),
                                        enabled = serverOnline && !busy && autoEnabled,
                                        onClick = {
                                            busy = true
                                            kotlinx.coroutines.MainScope().launch {
                                                try { api("/paper/auto/stop", "POST"); context.stopService(Intent(context, FTradeKeepAliveService::class.java)); refresh() }
                                                catch (e: Exception) { error = e.message ?: "Durdurulamadı" }
                                                busy = false
                                            }
                                        },
                                        contentPadding = PaddingValues(4.dp)
                                    ) { Text("DURDUR", color = White, fontSize = 11.sp) }
                                }
                                Text(status, color = Muted, fontSize = 9.sp, maxLines = 2)
                                if (error.isNotBlank() && error != "null") Text(error, color = Color(0xFFFFB86B), fontSize = 9.sp, maxLines = 2)
                            }
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp), modifier = Modifier.fillMaxWidth()) {
                            MiniStat("SON TARAMA", lastCycle, Modifier.weight(1f))
                            MiniStat("KAYITLI İŞLEM", tradeCount, Modifier.weight(1f))
                            MiniStat("AÇIK POZİSYON", positions.size.toString(), Modifier.weight(1f))
                        }
                        Card(Modifier.weight(1f).fillMaxWidth(), colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(16.dp)) {
                            Column(Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(7.dp)) {
                                Text("SİNYAL ADAYLARI", color = White, fontSize = 13.sp, fontWeight = FontWeight.Bold)
                                Text(candidates, color = Green, fontSize = 11.sp, maxLines = 3)
                                Divider(color = Color(0xFF293241))
                                Text("STRATEJİ", color = Muted, fontSize = 9.sp, fontWeight = FontWeight.Bold)
                                Text("EMA 20/50/200  ·  MACD  ·  RSI 14  ·  ATR  ·  Hacim teyidi", color = White, fontSize = 10.sp, lineHeight = 15.sp)
                                Spacer(Modifier.weight(1f))
                                Text("Güvenlik: Yalnızca sanal işlem. Gerçek Binance emri gönderilmez.", color = Muted, fontSize = 9.sp, maxLines = 2)
                            }
                        }
                    }
                    1 -> {
                        Text("ANALİZ MASASI  ·  8 MODÜL", color = White, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                        val cards = agentCards.ifEmpty { listOf("SCANNER" to "Veri bekleniyor", "MARKET CHECK" to "Veri bekleniyor", "SIGNAL ANALYST" to "Veri bekleniyor", "MOMENTUM" to "Veri bekleniyor", "VOLUME RADAR" to "Veri bekleniyor", "RISK SIZER" to "Veri bekleniyor", "PAPER EXECUTOR" to "Sanal işlem", "EQUITY / LOGGER" to "Bakiye kaydı") }
                        cards.take(8).chunked(2).forEach { pair ->
                            Row(Modifier.weight(1f).fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                pair.forEach { agent ->
                                    Card(Modifier.weight(1f).fillMaxHeight(), colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(13.dp)) {
                                        Column(Modifier.fillMaxSize().padding(10.dp), verticalArrangement = Arrangement.Center) {
                                            Text(agent.first, color = Green, fontWeight = FontWeight.Bold, fontSize = 10.sp, maxLines = 1)
                                            Spacer(Modifier.height(5.dp))
                                            Text(agent.second, color = Muted, fontSize = 9.sp, lineHeight = 12.sp, maxLines = 4)
                                        }
                                    }
                                }
                                if (pair.size == 1) Spacer(Modifier.weight(1f))
                            }
                        }
                        Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(12.dp)) {
                            Column(Modifier.fillMaxWidth().padding(10.dp)) {
                                Text("PARİTE TEŞHİSİ", color = White, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                                Text(signalDetails, color = Muted, fontSize = 9.sp, maxLines = 3)
                            }
                        }
                    }
                    2 -> {
                        Text("PORTFÖY  ·  SANAL HESAP", color = White, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                        Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(14.dp)) {
                            Column(Modifier.fillMaxWidth().padding(13.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                                Text("TOPLAM NAKİT", color = Muted, fontSize = 9.sp)
                                Text("$cash USDT", color = White, fontSize = 24.sp, fontWeight = FontWeight.Bold)
                                Text("Açık pozisyonların anlık değeri: ${fmt.format(positionsTotal)} USDT", color = Green, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                                Text("TOPLAM PORTFÖY: ${fmt.format(accountTotal)} USDT", color = White, fontSize = 13.sp, fontWeight = FontWeight.Bold)
                                Text("Açık pozisyon: ${positions.size}  ·  Son işlem: $tradeCount", color = Muted, fontSize = 10.sp)
                            }
                        }
                        Text("AÇIK POZİSYONLAR  ·  ANLIK DEĞER", color = White, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                        Card(Modifier.weight(1.15f).fillMaxWidth(), colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(14.dp)) {
                            Column(Modifier.fillMaxSize().padding(10.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                if (positions.isEmpty()) {
                                    Text("Henüz açık sanal pozisyon yok.", color = Muted, fontSize = 10.sp)
                                } else {
                                    positions.take(5).forEach { p ->
                                        Row(Modifier.fillMaxWidth().padding(vertical = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                                            Column(Modifier.weight(1f)) {
                                                Text(p.symbol, color = White, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                                                Text("Adet ${fmt.format(p.qty)}  ·  Fiyat ${fmt.format(p.currentPrice)}", color = Muted, fontSize = 9.sp)
                                            }
                                            Column(horizontalAlignment = Alignment.End) {
                                                Text("${fmt.format(p.marketValue)} USDT", color = Green, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                                                Text("P/L ${if (p.unrealizedPnl >= 0) "+" else ""}${fmt.format(p.unrealizedPnl)}", color = if (p.unrealizedPnl >= 0) Green else Color(0xFFFF8B8B), fontSize = 9.sp)
                                            }
                                        }
                                        Divider(color = Color(0xFF293241))
                                    }
                                    Row(Modifier.fillMaxWidth().padding(top = 5.dp), verticalAlignment = Alignment.CenterVertically) {
                                        Text("AÇIK POZİSYON TOPLAMI", color = White, fontSize = 10.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                                        Text("${fmt.format(positionsTotal)} USDT", color = Green, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                                    }
                                }
                            }
                        }
                        Text("SON İŞLEMLER", color = White, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                        Card(Modifier.weight(0.85f).fillMaxWidth(), colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(14.dp)) {
                            Column(Modifier.fillMaxSize().padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                if (trades.isEmpty()) Text("Henüz işlem gerçekleşmedi.", color = Muted, fontSize = 10.sp)
                                else trades.take(5).forEach { Text(it, color = Muted, fontSize = 10.sp, maxLines = 1) }
                            }
                        }
                        if (lastError.isNotBlank()) Text("SON HATA: $lastError", color = Color(0xFFFFB86B), fontSize = 9.sp, maxLines = 2)
                    }
                    else -> {
                        Text("EN ÇOK İŞLEM GÖREN 100 COIN", color = White, fontSize = 14.sp, fontWeight = FontWeight.Bold)
                        Text("BINANCE SPOT  ·  24 SAATLİK HACME GÖRE  ·  ${prices.size}/100 YÜKLENDİ", color = Muted, fontSize = 8.sp, fontWeight = FontWeight.Bold)
                        LazyColumn(
                            modifier = Modifier.weight(1f).fillMaxWidth(),
                            verticalArrangement = Arrangement.spacedBy(6.dp)
                        ) {
                            items(prices.take(100)) { coin ->
                                Card(
                                    Modifier.fillMaxWidth().height(72.dp),
                                    colors = CardDefaults.cardColors(containerColor = Panel),
                                    shape = RoundedCornerShape(10.dp)
                                ) {
                                    Row(
                                        Modifier.fillMaxSize().padding(horizontal = 14.dp, vertical = 7.dp),
                                        verticalAlignment = Alignment.CenterVertically
                                    ) {
                                        Text(coin.first, color = White, fontSize = 13.sp, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                                        Column(horizontalAlignment = Alignment.End) {
                                            Text(coin.second, color = Green, fontSize = 13.sp, fontWeight = FontWeight.Bold)
                                            Text("24s hacim  " + coin.third, color = Color(0xFFB7C3D3), fontSize = 9.sp, fontWeight = FontWeight.Medium)
                                        }
                                    }
                                }
                            }
                        }
                        Text("Binance Spot · 24 saatlik USDT hacmine göre ilk 100 · Otomatik yenilenir", color = Muted, fontSize = 8.sp, maxLines = 1)
                    }

                }
            }
        }
    }
}

@Composable
private fun MiniStat(title: String, value: String, modifier: Modifier = Modifier) {
    Card(modifier, colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(12.dp)) {
        Column(Modifier.fillMaxWidth().padding(9.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(title, color = Muted, fontSize = 8.sp, maxLines = 1)
            Text(value, color = White, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1)
        }
    }
}
