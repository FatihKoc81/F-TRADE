package com.ftrade.app

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONObject
import java.io.File
import java.net.HttpURLConnection
import java.net.URL

/**
 * In-app updater. CI publishes every signed release APK from `main` as a GitHub Release
 * (tag v<versionName>); this downloads the newest one and hands it to the system installer.
 * Android only installs it when it is signed with the same key as the installed app.
 */
object Updater {
    private const val LATEST = "https://api.github.com/repos/FatihKoc81/F-TRADE/releases/latest"

    data class Release(val version: String, val apkUrl: String, val sizeBytes: Long, val notes: String)

    fun installedVersion(context: Context): String =
        context.packageManager.getPackageInfo(context.packageName, 0).versionName ?: "0"

    fun isNewer(candidate: String, installed: String): Boolean {
        val a = candidate.removePrefix("v").split(".").map { it.toIntOrNull() ?: 0 }
        val b = installed.removePrefix("v").split(".").map { it.toIntOrNull() ?: 0 }
        for (i in 0 until maxOf(a.size, b.size)) {
            val x = a.getOrElse(i) { 0 }; val y = b.getOrElse(i) { 0 }
            if (x != y) return x > y
        }
        return false
    }

    suspend fun latest(): Release = withContext(Dispatchers.IO) {
        val connection = (URL(LATEST).openConnection() as HttpURLConnection).apply {
            connectTimeout = 15000; readTimeout = 20000
            setRequestProperty("Accept", "application/vnd.github+json")
        }
        try {
            when (connection.responseCode) {
                200 -> Unit
                404 -> error("Henüz yayınlanmış sürüm yok")
                else -> error("GitHub HTTP ${connection.responseCode}")
            }
            val json = JSONObject(connection.inputStream.bufferedReader().use { it.readText() })
            val assets = json.optJSONArray("assets")
            val apk = (0 until (assets?.length() ?: 0)).map { assets!!.getJSONObject(it) }
                .firstOrNull { it.optString("name").endsWith(".apk") }
                ?: error("Sürümde APK dosyası bulunamadı")
            Release(json.optString("tag_name").removePrefix("v"), apk.optString("browser_download_url"),
                apk.optLong("size"), json.optString("body"))
        } finally {
            connection.disconnect()
        }
    }

    /** Downloads the APK into the app cache, reporting progress 0..1 (or -1 when size is unknown). */
    suspend fun download(context: Context, release: Release, onProgress: (Float) -> Unit): File =
        withContext(Dispatchers.IO) {
            val dir = File(context.cacheDir, "updates").apply { mkdirs() }
            dir.listFiles()?.forEach { it.delete() }
            val target = File(dir, "F-TRADE-${release.version}.apk")
            val partial = File(dir, target.name + ".part")
            val connection = (URL(release.apkUrl).openConnection() as HttpURLConnection).apply {
                connectTimeout = 20000; readTimeout = 60000; instanceFollowRedirects = true
            }
            try {
                if (connection.responseCode !in 200..299) error("İndirme HTTP ${connection.responseCode}")
                val total = connection.contentLengthLong.takeIf { it > 0 } ?: release.sizeBytes
                var done = 0L
                var lastReported = -1
                connection.inputStream.use { input ->
                    partial.outputStream().use { output ->
                        val buffer = ByteArray(64 * 1024)
                        while (true) {
                            val read = input.read(buffer)
                            if (read < 0) break
                            output.write(buffer, 0, read)
                            done += read
                            val percent = if (total > 0) (done * 100 / total).toInt() else -1
                            if (percent != lastReported) {
                                lastReported = percent
                                withContext(Dispatchers.Main) { onProgress(if (total > 0) percent / 100f else -1f) }
                            }
                        }
                    }
                }
                if (total > 0 && done != total) error("İndirme yarım kaldı ($done/$total bayt)")
                if (!partial.renameTo(target)) error("APK kaydedilemedi")
                target
            } finally {
                connection.disconnect()
            }
        }

    /** True when the system needs the "install unknown apps" permission first (settings were opened). */
    fun needsInstallPermission(context: Context): Boolean {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && !context.packageManager.canRequestPackageInstalls()) {
            context.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:${context.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            return true
        }
        return false
    }

    fun install(context: Context, apk: File) {
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.updates", apk)
        context.startActivity(Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK))
    }
}
