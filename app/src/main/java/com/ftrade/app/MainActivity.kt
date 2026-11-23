package com.ftrade.app

import android.os.Bundle
import android.content.Intent
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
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

private const val API = "https://f-trade-api.onrender.com"
private val Bg = Color(0xFF090C12)
private val Panel = Color(0xFF151B24)
private val Green = Color(0xFF86A9D8)
private val Muted = Color(0xFF9AA7B8)
private val White = Color(0xFFF1F3F6)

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
    var positions by remember { mutableStateOf<List<String>>(emptyList()) }
    var trades by remember { mutableStateOf<List<String>>(emptyList()) }
    var prices by remember { mutableStateOf<Map<String, String>>(emptyMap()) }
    var agentCards by remember { mutableStateOf<List<Pair<String, String>>>(emptyList()) }
    var lastCycle by remember { mutableStateOf("Henüz döngü yok") }
    var tradeCount by remember { mutableStateOf("0") }
    var lastError by remember { mutableStateOf("") }
    var candidates by remember { mutableStateOf("Henüz sinyal yok") }
    var signalDetails by remember { mutableStateOf("Sinyal puanları yükleniyor…") }
    var busy by remember { mutableStateOf(false) }
    var error by remember { mutableStateOf("") }
    val symbols = listOf("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
    val fmt = remember { NumberFormat.getNumberInstance(Locale.US).apply { minimumFractionDigits = 2; maximumFractionDigits = 2 } }

    suspend fun refresh() {
        try {
            val health = api("/health")
            serverOnline = health.optString("status") == "ok"
            val paper = api("/paper/status")
            autoEnabled = paper.optBoolean("auto_enabled")
            cash = fmt.format(paper.optDouble("cash_usdt", 1000.0))
            val pos = paper.optJSONArray("positions")
            positions = (0 until (pos?.length() ?: 0)).map { i ->
                val p = pos!!.getJSONObject(i)
                "${p.optString("symbol").removeSuffix("USDT")} • ${fmt.format(p.optDouble("qty"))}"
            }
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
            val fresh = coroutineScope {
                symbols.map { symbol ->
                    async {
                        val tick = api("/market/ticker/$symbol")
                        symbol to ("$" + fmt.format(tick.optString("price").toDoubleOrNull() ?: tick.optDouble("price")))
                    }
                }.awaitAll().toMap()
            }
            prices = fresh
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

    MaterialTheme(colorScheme = darkColorScheme(primary = Green, background = Bg, surface = Panel, onPrimary = Bg, onBackground = White, onSurface = White)) {
        Surface(Modifier.fillMaxSize(), color = Bg) {
            LazyColumn(
                modifier = Modifier.fillMaxSize().padding(horizontal = 18.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
                contentPadding = PaddingValues(top = 22.dp, bottom = 30.dp)
            ) {
                item {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text("F-TRADE", color = White, fontSize = 27.sp, fontWeight = FontWeight.Black, letterSpacing = 1.4.sp)
                            Text("DIGITAL ASSET  /  PAPER TERMINAL", color = Muted, fontSize = 9.sp, letterSpacing = 1.5.sp)
                        }
                        Surface(color = Color(0xFF202A38), shape = RoundedCornerShape(50)) {
                            Text("PAPER  /  SIM", Modifier.padding(horizontal = 14.dp, vertical = 10.dp), color = Green, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                        }
                    }
                }
                item {
                    Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(18.dp)) {
                        Column(Modifier.fillMaxWidth().padding(18.dp)) {
                            Text("SANAL CÜZDAN • USDT", color = Muted, fontSize = 11.sp)
                            Text(cash, color = White, fontSize = 34.sp, fontWeight = FontWeight.Bold)
                            Text("Başlangıç: 1.000,00 USDT", color = Muted, fontSize = 12.sp)
                            Spacer(Modifier.height(8.dp))
                            Text("DENGELİ STRATEJİ  ·  EMA / MACD / RSI / ATR / HACİM", color = Muted, fontWeight = FontWeight.SemiBold, fontSize = 12.sp)
                        }
                    }
                }
                item {
                    Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(18.dp)) {
                        Column(Modifier.fillMaxWidth().padding(16.dp)) {
                            Text("STRATEJİ KONTROLÜ", color = White, fontWeight = FontWeight.Bold, fontSize = 16.sp)
                            Text(if (autoEnabled) "Otomatik sanal strateji aktif" else "Otomatik strateji kapalı", color = if (autoEnabled) Green else Muted, fontSize = 12.sp)
                            Spacer(Modifier.height(10.dp))
                            Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                Button(
                                    enabled = serverOnline && !busy && !autoEnabled,
                                    onClick = {
                                        busy = true
                                        error = ""
                                        kotlinx.coroutines.MainScope().launch {
                                            try { api("/paper/auto/start", "POST"); context.startForegroundService(Intent(context, FTradeKeepAliveService::class.java)); refresh() }
                                            catch (e: Exception) { error = e.message ?: "Başlatılamadı" }
                                            busy = false
                                        }
                                    },
                                    colors = ButtonDefaults.buttonColors(containerColor = Green, contentColor = Bg)
                                ) { Text("BAŞLAT") }
                                OutlinedButton(
                                    enabled = serverOnline && !busy && autoEnabled,
                                    onClick = {
                                        busy = true
                                        kotlinx.coroutines.MainScope().launch {
                                            try { api("/paper/auto/stop", "POST"); context.stopService(Intent(context, FTradeKeepAliveService::class.java)); refresh() }
                                            catch (e: Exception) { error = e.message ?: "Durdurulamadı" }
                                            busy = false
                                        }
                                    }
                                ) { Text("DURDUR", color = White) }
                            }
                            Text(status, color = Muted, fontSize = 11.sp)
                            if (error.isNotBlank() && error != "null") Text("Uyarı: $error", color = Color(0xFFFFB86B), fontSize = 11.sp)
                        }
                    }
                }
                item {
                    Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(18.dp)) {
                        Column(Modifier.fillMaxWidth().padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                            Text("ANALİZ MASASI", color = White, fontWeight = FontWeight.Black, fontSize = 18.sp)
                            Text("BINANCE SPOT     •     8 MODÜL", color = Muted, fontSize = 10.sp, letterSpacing = 1.sp)
                            agentCards.chunked(2).forEach { pair ->
                                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                    pair.forEach { agent ->
                                        Card(Modifier.weight(1f), colors = CardDefaults.cardColors(containerColor = Color(0xFF0E141D)), shape = RoundedCornerShape(12.dp)) {
                                            Column(Modifier.fillMaxWidth().padding(10.dp), verticalArrangement = Arrangement.spacedBy(5.dp)) {
                                                Text(agent.first, color = Green, fontWeight = FontWeight.Bold, fontSize = 10.sp)
                                                Text(agent.second, color = Muted, fontSize = 9.sp, lineHeight = 13.sp)
                                            }
                                        }
                                    }
                                    if (pair.size == 1) Spacer(Modifier.weight(1f))
                                }
                            }
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Surface(color = Color(0xFF111925), shape = RoundedCornerShape(10.dp)) {
                                    Column(Modifier.weight(1f).padding(10.dp)) {
                                        Text("SON TARAMA", color = Muted, fontSize = 9.sp)
                                        Text(lastCycle, color = White, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                                    }
                                }
                                Surface(color = Color(0xFF0A1914), shape = RoundedCornerShape(10.dp)) {
                                    Column(Modifier.weight(1f).padding(10.dp)) {
                                        Text("KAYITLI İŞLEM", color = Muted, fontSize = 9.sp)
                                        Text(tradeCount, color = White, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                                    }
                                }
                            }
                            Text("SİNYAL ADAYLARI: $candidates", color = White, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
                            Text("PARİTE TEŞHİSİ\n$signalDetails", color = Muted, fontSize = 10.sp, lineHeight = 15.sp)
                            if (lastError.isNotBlank()) Text("SON HATA: $lastError", color = Color(0xFFFFB86B), fontSize = 10.sp)
                            Text("Zincir üstü balina cüzdan verisi yerine Binance hacim radarı kullanılır.", color = Muted, fontSize = 9.sp)
                        }
                    }
                }
                item { Text("PİYASA VERİSİ", color = White, fontWeight = FontWeight.Bold, fontSize = 16.sp) }
                items(symbols) { symbol ->
                    Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(15.dp)) {
                        Row(Modifier.fillMaxWidth().padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                            Text(symbol.removeSuffix("USDT"), color = White, fontWeight = FontWeight.Bold, modifier = Modifier.weight(1f))
                            Text(prices[symbol] ?: "—", color = Green, fontWeight = FontWeight.Bold)
                        }
                    }
                }
                item {
                    Text("AÇIK POZİSYONLAR", color = White, fontWeight = FontWeight.Bold)
                    if (positions.isEmpty()) Text("Henüz açık sanal pozisyon yok.", color = Muted, fontSize = 12.sp)
                }
                items(positions) { Text(it, color = Green, modifier = Modifier.padding(start = 8.dp)) }
                item {
                    Text("SON İŞLEMLER", color = White, fontWeight = FontWeight.Bold)
                    if (trades.isEmpty()) Text("Henüz işlem gerçekleşmedi.", color = Muted, fontSize = 12.sp)
                }
                items(trades.take(15)) { Text(it, color = Muted, fontSize = 12.sp, modifier = Modifier.padding(start = 8.dp)) }
                item {
                    Text("Güvenlik: Gerçek Binance emirleri gönderilmez. Ücretsiz sunucu uykuya geçerse otomatik tarama durabilir.", color = Muted, fontSize = 10.sp)
                }
            }
        }
    }
}
