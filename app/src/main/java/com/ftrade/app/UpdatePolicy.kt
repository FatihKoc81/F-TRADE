package com.ftrade.app

import android.content.Context
import android.content.Intent
import android.content.pm.PackageInfo
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import androidx.core.content.FileProvider
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.withContext
import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

/** Only the app's release asset is accepted; Android itself always asks for installation approval. */
internal object UpdatePolicy {
    private val cdnHosts = setOf("release-assets.githubusercontent.com", "objects.githubusercontent.com", "github-releases.githubusercontent.com")
    private const val MAX_SIZE = 300L * 1024 * 1024
    private const val ROOT = "https://github.com/FatihKoc81/F-TRADE/releases/download/"
    fun assetUrl(tag: String, asset: String, url: String): Boolean =
        url == ROOT + tag + "/" + asset
    fun trustedDownload(address: URL): Boolean = address.protocol == "https" &&
        address.userInfo == null && (address.port == -1 || address.port == 443) &&
        (address.host.equals("github.com", true) || address.host.lowercase(java.util.Locale.ROOT) in cdnHosts)
    fun safeSize(size: Long): Boolean = size in 1..MAX_SIZE
    fun acceptsVersion(installed: Long, candidate: Long, expected: Long? = null): Boolean =
        candidate > installed && (expected == null || candidate == expected)
    fun validDigest(declared: String?, actual: String): Boolean =
        declared.isNullOrEmpty() || declared.matches(Regex("sha256:[a-fA-F0-9]{64}")) &&
            declared.removePrefix("sha256:").equals(actual, true)
    private fun connect(address: String): HttpURLConnection {
        var url = URL(address)
        repeat(6) {
            check(trustedDownload(url)) { "Güvenli olmayan güncelleme yönlendirmesi" }
            val connection = (url.openConnection() as HttpURLConnection).apply {
                connectTimeout = 20000
                readTimeout = 60000
                instanceFollowRedirects = false
                setRequestProperty("User-Agent", "F-TRADE-Android")
            }
            val status = try { connection.responseCode } catch (e: Exception) {
                connection.disconnect()
                throw e
            }
            if (status in 200..299) return connection
            val next = if (status in 300..399) connection.getHeaderField("Location") else null
            connection.disconnect()
            if (next.isNullOrBlank()) error("İndirme HTTP $status")
            url = URL(url, next)
        }
        error("Çok fazla güncelleme yönlendirmesi")
    }

    @Suppress("DEPRECATION")
    fun installedFromPlay(context: Context): Boolean {
        val installer = try {
            if (Build.VERSION.SDK_INT >= 30) context.packageManager.getInstallSourceInfo(context.packageName).installingPackageName
            else context.packageManager.getInstallerPackageName(context.packageName)
        } catch (_: Exception) { null }
        return installer == "com.android.vending"
    }
    fun openPlay(context: Context) {
        val market = Intent(Intent.ACTION_VIEW, Uri.parse("market://details?id=${context.packageName}"))
            .setPackage("com.android.vending").addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        try { context.startActivity(market) }
        catch (_: Exception) {
            context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://play.google.com/store/apps/details?id=${context.packageName}"))
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        }
    }
    @Suppress("DEPRECATION")
    private fun signerSet(info: PackageInfo): Set<String> {
        val signatures = if (Build.VERSION.SDK_INT >= 28) info.signingInfo?.apkContentsSigners else info.signatures
        return signatures?.map { sig ->
            MessageDigest.getInstance("SHA-256").digest(sig.toByteArray()).joinToString("") { "%02x".format(it.toInt() and 0xff) }
        }?.toSet().orEmpty()
    }
    @Suppress("DEPRECATION")
    fun code(info: PackageInfo): Long = if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else info.versionCode.toLong()
    @Suppress("DEPRECATION")
    fun verify(context: Context, apk: File, expectedCode: Long? = null, expectedName: String? = null) {
        check(!installedFromPlay(context)) { "Google Play sürümü yalnız Google Play ile güncellenir" }
        val flags = if (Build.VERSION.SDK_INT >= 28) PackageManager.GET_SIGNING_CERTIFICATES else PackageManager.GET_SIGNATURES
        val installed = context.packageManager.getPackageInfo(context.packageName, flags)
        val candidate = context.packageManager.getPackageArchiveInfo(apk.absolutePath, flags)
            ?: error("APK okunamadı")
        check(candidate.packageName == installed.packageName) { "Yanlış uygulama paketi" }
        check(acceptsVersion(code(installed), code(candidate), expectedCode)) { "APK sürümü uyumsuz veya eski" }
        check(expectedName == null || candidate.versionName == expectedName) { "APK sürüm adı uyumsuz" }
        val signers = signerSet(installed)
        check(signers.isNotEmpty() && signers == signerSet(candidate)) { "APK imzası mevcut kurulumla eşleşmiyor" }
    }

    suspend fun download(
        context: Context, tag: String, asset: String, url: String, size: Long,
        digest: String?, expectedCode: Long?, expectedName: String?, onProgress: (Float) -> Unit
    ): File = withContext(Dispatchers.IO) {
        check(!installedFromPlay(context)) { "Google Play sürümü yalnız Google Play ile güncellenir" }
        check(assetUrl(tag, asset, url) && safeSize(size)) { "Güvenli olmayan APK adresi veya boyutu" }
        val dir = File(context.cacheDir, "updates").apply { check(isDirectory || mkdirs()) }
        val partial = File(dir, "update-partial.apk")
        val target = File(dir, "update-ready.apk")
        partial.delete()
        target.delete()
        try {
            val connection = connect(url)
            val md = MessageDigest.getInstance("SHA-256")
            var done = 0L
            try {
                check(connection.contentLengthLong <= 0 || connection.contentLengthLong == size) { "APK boyutu eşleşmiyor" }
                connection.inputStream.use { input ->
                    partial.outputStream().use { output ->
                        val buffer = ByteArray(65536)
                        var last = -1
                        while (true) {
                            ensureActive()
                            val n = input.read(buffer)
                            if (n < 0) break
                            done += n
                            check(done <= size) { "APK boyutu eşleşmiyor" }
                            output.write(buffer, 0, n)
                            md.update(buffer, 0, n)
                            val progress = (done * 100 / size).toInt()
                            if (progress != last) {
                                last = progress
                                withContext(Dispatchers.Main) { onProgress(progress / 100f) }
                            }
                        }
                    }
                }
            } finally { connection.disconnect() }
            check(done == size) { "İndirme tamamlanmadı" }
            val hash = md.digest().joinToString("") { "%02x".format(it.toInt() and 0xff) }
            check(validDigest(digest, hash)) { "APK SHA-256 doğrulaması başarısız" }
            verify(context, partial, expectedCode, expectedName)
            check(partial.renameTo(target)) { "APK kaydedilemedi" }
            target
        } finally { partial.delete() }
    }
    fun hasInstallPermission(context: Context): Boolean =
        Build.VERSION.SDK_INT < 26 || context.packageManager.canRequestPackageInstalls()
    fun permissionIntent(context: Context) =
        Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}"))
    fun install(context: Context, apk: File) {
        check(hasInstallPermission(context)) { "Android kurulum izni gerekiyor" }
        verify(context, apk)
        val uri = FileProvider.getUriForFile(context, "${context.packageName}.updates", apk)
        context.startActivity(Intent(Intent.ACTION_VIEW)
            .setDataAndType(uri, "application/vnd.android.package-archive")
            .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_ACTIVITY_NEW_TASK))
    }
}
