package com.ftrade.app

import android.content.Context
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
    private const val LATEST = "https://api.github.com/repos/FatihKoc81/F-TRADE/releases?per_page=100"

    data class Release(val version: String, val apkUrl: String, val sizeBytes: Long, val notes: String, val digest: String?)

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
            instanceFollowRedirects = false
            setRequestProperty("Accept", "application/vnd.github+json")
            setRequestProperty("User-Agent", "F-TRADE-Android")
        }
        try {
            when (connection.responseCode) {
                200 -> Unit
                404 -> error("Henüz yayınlanmış sürüm yok")
                else -> error("GitHub HTTP ${connection.responseCode}")
            }
            val releases = org.json.JSONArray(connection.inputStream.bufferedReader().use { it.readText() })
            var best: Release? = null
            for (i in 0 until releases.length()) {
                val json = releases.optJSONObject(i) ?: continue
                if (json.optBoolean("draft") || !json.optBoolean("prerelease")) continue
                val tag = json.optString("tag_name")
                if (!tag.matches(Regex("ftrade-test-v[0-9]+\\.[0-9]+\\.[0-9]+"))) continue
                val version = tag.removePrefix("ftrade-test-v")
                val name = "F-TRADE-$version-Test.apk"
                val assets = json.optJSONArray("assets") ?: continue
                val apk = (0 until assets.length()).mapNotNull { assets.optJSONObject(it) }
                    .singleOrNull { it.optString("name") == name && UpdatePolicy.assetUrl(tag, name, it.optString("browser_download_url"))
                        && UpdatePolicy.safeSize(it.optLong("size")) } ?: continue
                val candidate = Release(version, apk.optString("browser_download_url"), apk.optLong("size"), json.optString("body"),
                    apk.optString("digest").takeUnless { apk.isNull("digest") || it.isBlank() })
                if (best == null || isNewer(version, best.version)) best = candidate
            }
            best ?: error("Henüz Test APK sürümü yok")

        } finally {
            connection.disconnect()
        }
    }

    /** Downloads and verifies a release APK before Android displays its own installer. */
    suspend fun download(context: Context, release: Release, onProgress: (Float) -> Unit): File =
        UpdatePolicy.download(context, "ftrade-test-v${release.version}", "F-TRADE-${release.version}-Test.apk",
            release.apkUrl, release.sizeBytes, release.digest, null, release.version, onProgress)

    fun installedFromPlay(context: Context) = UpdatePolicy.installedFromPlay(context)
    fun openPlay(context: Context) = UpdatePolicy.openPlay(context)
    fun hasInstallPermission(context: Context) = UpdatePolicy.hasInstallPermission(context)
    fun permissionIntent(context: Context) = UpdatePolicy.permissionIntent(context)
    fun install(context: Context, apk: File) = UpdatePolicy.install(context, apk)
}
