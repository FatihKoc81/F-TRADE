package com.ftrade.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.net.URL
import java.text.NumberFormat
import java.util.Locale

private val Bg = Color(0xFF07110E)
private val Panel = Color(0xFF10221B)
private val Green = Color(0xFF32D583)
private val Muted = Color(0xFF9BB5A8)
private val White = Color(0xFFF3FFF8)
private val pairs = listOf("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { FTradeScreen() }
    }
}

@Composable
fun FTradeScreen() {
    val context = androidx.compose.ui.platform.LocalContext.current
    val prefs = remember { context.getSharedPreferences("ftrade_paper", 0) }
    var cash by remember { mutableDoubleStateOf(prefs.getFloat("cash", 1000f).toDouble()) }
    var holdings by remember {
        mutableStateOf(pairs.associateWith { prefs.getFloat(it, 0f).toDouble() })
    }
    var prices by remember { mutableStateOf<Map<String, Double>>(emptyMap()) }
    var status by remember { mutableStateOf("Piyasa verileri bekleniyor…") }
    var orderAmount by remember { mutableStateOf("100") }
    var busy by remember { mutableStateOf(false) }

    LaunchedEffect(Unit) {
        while (true) {
            try {
                val fresh = withContext(Dispatchers.IO) {
                    pairs.associateWith { symbol ->
                        val body = URL("https://api.binance.com/api/v3/ticker/price?symbol=$symbol")
                            .openConnection().apply { connectTimeout = 8000; readTimeout = 8000 }
                            .getInputStream().bufferedReader().use { it.readText() }
                        JSONObject(body).getString("price").toDouble()
                    }
                }
                prices = fresh
                status = "Binance verisi güncel"
            } catch (_: Exception) {
                status = "Piyasa verisi alınamadı. Bağlantınızı kontrol edin."
            }
            delay(20_000)
        }
    }

    val portfolioValue = cash + holdings.entries.sumOf { (symbol, qty) -> qty * (prices[symbol] ?: 0.0) }
    val fmt = remember { NumberFormat.getNumberInstance(Locale.US).apply { minimumFractionDigits = 2; maximumFractionDigits = 2 } }

    MaterialTheme(colorScheme = darkColorScheme(
        primary = Green, background = Bg, surface = Panel,
        onPrimary = Bg, onBackground = White, onSurface = White
    )) {
        Surface(Modifier.fillMaxSize(), color = Bg) {
            LazyColumn(
                modifier = Modifier.fillMaxSize().padding(horizontal = 18.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
                contentPadding = PaddingValues(top = 22.dp, bottom = 28.dp)
            ) {
                item {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text("F-TRADE", color = Green, fontSize = 27.sp, fontWeight = FontWeight.Black)
                            Text("KRİPTO • PAPER TRADING", color = Muted, fontSize = 11.sp, letterSpacing = 1.5.sp)
                        }
                        Surface(color = Color(0xFF173B2B), shape = RoundedCornerShape(50)) {
                            Text("●  SİMÜLASYON", Modifier.padding(horizontal = 12.dp, vertical = 8.dp), color = Green, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                        }
                    }
                }
                item {
                    Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(22.dp)) {
                        Column(Modifier.fillMaxWidth().padding(18.dp)) {
                            Text("TOPLAM SANAL PORTFÖY", color = Muted, fontSize = 11.sp, letterSpacing = 1.sp)
                            Spacer(Modifier.height(6.dp))
                            Text("$" + fmt.format(portfolioValue), color = White, fontSize = 32.sp, fontWeight = FontWeight.Bold)
                            Spacer(Modifier.height(12.dp))
                            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                                Column {
                                    Text("Kullanılabilir USDT", color = Muted, fontSize = 11.sp)
                                    Text(fmt.format(cash), color = Green, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
                                }
                                Column(horizontalAlignment = Alignment.End) {
                                    Text("Başlangıç", color = Muted, fontSize = 11.sp)
                                    Text("1.000,00 USDT", color = White, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
                                }
                            }
                        }
                    }
                }
                item {
                    Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                        Text("STRATEJİ", color = Muted, fontSize = 11.sp, letterSpacing = 1.sp)
                        Text("DENGELİ", color = Green, fontWeight = FontWeight.Bold, fontSize = 12.sp)
                    }
                    Text("İşlemler yalnızca sanal cüzdanda gerçekleşir. Gerçek emir gönderilmez.", color = Muted, fontSize = 11.sp)
                }
                item { Text("PİYASA", color = White, fontWeight = FontWeight.Bold, fontSize = 16.sp) }
                items(pairs) { symbol ->
                    Card(colors = CardDefaults.cardColors(containerColor = Panel), shape = RoundedCornerShape(16.dp)) {
                        Column(Modifier.fillMaxWidth().padding(14.dp)) {
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text(symbol.replace("USDT", ""), color = White, fontWeight = FontWeight.Bold, fontSize = 16.sp, modifier = Modifier.weight(1f))
                                Text(prices[symbol]?.let { "$" + fmt.format(it) } ?: "—", color = Green, fontWeight = FontWeight.SemiBold)
                            }
                            Spacer(Modifier.height(10.dp))
                            Row(verticalAlignment = Alignment.CenterVertically) {
                                Text("Sanal miktar: " + fmt.format(holdings[symbol] ?: 0.0), color = Muted, fontSize = 11.sp, modifier = Modifier.weight(1f))
                                Button(
                                    onClick = {
                                        val amount = orderAmount.toDoubleOrNull() ?: 0.0
                                        val price = prices[symbol] ?: 0.0
                                        if (!busy && amount > 0 && price > 0 && amount <= cash) {
                                            busy = true
                                            val fee = amount * 0.001
                                            val qty = (amount - fee) / (price * 1.0005)
                                            cash -= amount
                                            holdings = holdings.toMutableMap().also { it[symbol] = (it[symbol] ?: 0.0) + qty }
                                            prefs.edit().putFloat("cash", cash.toFloat()).putFloat(symbol, holdings[symbol]!!.toFloat()).apply()
                                            status = "$symbol sanal alım yapıldı"
                                            busy = false
                                        } else status = "Yetersiz bakiye veya geçersiz tutar"
                                    },
                                    contentPadding = PaddingValues(horizontal = 14.dp, vertical = 4.dp),
                                    colors = ButtonDefaults.buttonColors(containerColor = Green, contentColor = Bg)
                                ) { Text("AL") }
                                Spacer(Modifier.width(8.dp))
                                OutlinedButton(
                                    onClick = {
                                        val amount = orderAmount.toDoubleOrNull() ?: 0.0
                                        val price = prices[symbol] ?: 0.0
                                        val qty = holdings[symbol] ?: 0.0
                                        if (amount > 0 && price > 0 && qty > 0) {
                                            val sellQty = minOf(qty, amount / (price * 0.9995))
                                            val proceeds = sellQty * price * 0.999 * 0.9995
                                            holdings = holdings.toMutableMap().also { it[symbol] = qty - sellQty }
                                            cash += proceeds
                                            prefs.edit().putFloat("cash", cash.toFloat()).putFloat(symbol, holdings[symbol]!!.toFloat()).apply()
                                            status = "$symbol sanal satış yapıldı"
                                        } else status = "Satılabilir miktar yok"
                                    },
                                    contentPadding = PaddingValues(horizontal = 14.dp, vertical = 4.dp)
                                ) { Text("SAT", color = White) }
                            }
                        }
                    }
                }
                item {
                    Text("İŞLEM TUTARI (USDT)", color = Muted, fontSize = 11.sp)
                    OutlinedTextField(
                        value = orderAmount, onValueChange = { orderAmount = it.filter { c -> c.isDigit() || c == '.' }.take(9) },
                        modifier = Modifier.fillMaxWidth(), singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Decimal),
                        colors = OutlinedTextFieldDefaults.colors(
                            focusedTextColor = White, unfocusedTextColor = White,
                            focusedBorderColor = Green, unfocusedBorderColor = Muted,
                            cursorColor = Green
                        )
                    )
                    Text("Simülasyon komisyonu %0,1 • Kayma 5 bps", color = Muted, fontSize = 10.sp)
                }
                item {
                    Surface(color = Panel, shape = RoundedCornerShape(12.dp), modifier = Modifier.fillMaxWidth()) {
                        Column(Modifier.padding(14.dp)) {
                            Text("SİSTEM DURUMU", color = Green, fontWeight = FontWeight.Bold, fontSize = 11.sp)
                            Text(status, color = White, fontSize = 12.sp)
                            Text("Canlı işlem: KAPALI", color = Muted, fontSize = 10.sp)
                        }
                    }
                }
            }
        }
    }
}
